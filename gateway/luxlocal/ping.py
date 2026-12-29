"""Pings the dongle while it is silent, to tell a lost radio link from a dongle that is on the network but does not serve.

Ping does not use the dongle's only connection. The result goes to the log, nothing else depends on it.
"""
from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import sys
import time
from collections import deque

log = logging.getLogger("luxlocal.ping")

SLOW_READ = 1.5         # s without an answer to a read: start to ping before the read is given up
CALM_PERIOD = 60.0      # s between pings while all is well, for comparison
BATCH = 60              # a long loss: one line in the log per so many pings ...
LONG_PERIOD = 30.0      # ... and after the first batch only one ping per 30 s


async def ping(host: str) -> float | None:
    """Milliseconds to the answer, None without one. FileNotFoundError: this computer has no ping."""
    win = sys.platform == "win32"
    args = ["-n", "1", "-w", "1000"] if win else ["-c", "1", "-W", "1"]
    quiet = {"creationflags": subprocess.CREATE_NO_WINDOW} if win else {}
    p = await asyncio.create_subprocess_exec("ping", *args, host, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, **quiet)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), 5)
    except BaseException as e:
        if p.returncode is None:
            p.kill()
        if isinstance(e, asyncio.TimeoutError):
            return None
        raise
    return answer_ms(out)


def answer_ms(out: bytes) -> float | None:
    """The words depend on the language of Windows, TTL does not. "Host unreachable" has no TTL but exit code 0 there."""
    line = next((x for x in out.splitlines() if b"ttl=" in x.lower()), None)
    if line is None:
        return None
    ms = re.search(rb"[=<]\s*([\d.]+)\s*[^\s\d.=]{1,6}\s+TTL=|time[=<]([\d.]+)", line, re.I)
    return float(ms[1] or ms[2]) if ms else 0.0


def summary(results) -> str:
    ok = [r for r in results if r is not None]
    text = f"{len(ok)} of {len(results)} answered"
    return text + (f", {min(ok):.0f}-{max(ok):.0f} ms" if ok else "")


class PingWatch:
    def __init__(self, gw, ping=ping, step: float = 1.0):
        self.gw, self.ping, self.step = gw, ping, step
        self.calm = deque(maxlen=60)          # pings of about the last hour without trouble
        self.lost, self.failed, self.batches = [], False, 0
        self._next = 0.0

    def trouble(self) -> bool:
        asked = getattr(self.gw.link, "asked", None)
        return self.gw.status["link"] in ("error", "connecting") or asked is not None and time.monotonic() - asked > SLOW_READ

    def report(self, what: str):
        log.info("ping %s: %s; before the loss: %s", what, summary(self.lost), summary(self.calm))
        self.lost = []

    async def tick(self):
        host, now = self.gw.cfg.dongle_host, time.monotonic()
        if not host or host.startswith("-") or self.gw.status["link"] in ("setup", "starting"):
            return
        if self.trouble():
            self.failed = self.failed or self.gw.status["link"] == "error"
            if self.batches and now < self._next:
                return
            self._next = now + LONG_PERIOD
            self.lost.append(await self.ping(host))
            if len(self.lost) >= BATCH:
                self.batches += 1
                self.report("during a long loss")
            return
        if self.failed and self.lost:
            self.report("while the dongle was silent")
        if self.lost or self.failed or self.batches:      # a slow answer without a loss is not worth a line
            self.lost, self.failed, self.batches, self._next = [], False, 0, 0.0
        if now >= self._next:
            self._next = now + CALM_PERIOD
            result = await self.ping(host)
            if not self.trouble():
                self.calm.append(result)

    async def run(self):
        while True:
            try:
                await self.tick()
            except FileNotFoundError:
                log.info("no ping on this computer: losses are recorded without it")
                return
            except Exception as e:            # only a diagnosis: must never get in the way
                log.warning("ping: %s: %s", type(e).__name__, e)
                await asyncio.sleep(60)
            await asyncio.sleep(self.step)
