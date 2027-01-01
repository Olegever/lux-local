"""Connection to the inverter: the real dongle (TLS-PSK via pylxpweb) or a replay of stored history.

Only this module talks to pylxpweb. All access is serialized by one lock, so reads and
writes never interleave on the dongle's single connection. Only control.py may call write_single.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
import zlib
from pathlib import Path

log = logging.getLogger("luxlocal.link")


class LinkError(Exception):
    pass


def is_link_failure(e: BaseException) -> bool:
    """True when the connection itself is broken (reconnect), False when one block was refused or garbled."""
    if isinstance(e, (asyncio.TimeoutError, OSError, ConnectionError)):
        return True
    try:
        from pylxpweb.transports.exceptions import (TransportConnectionError, TransportReadError,
                                                    TransportResponseMismatchError, TransportTimeoutError)
    except Exception:
        return False
    if isinstance(e, (TransportConnectionError, TransportTimeoutError)):
        return True
    if isinstance(e, TransportReadError) and not isinstance(e, TransportResponseMismatchError):
        return isinstance(e.__cause__, OSError) or "socket" in str(e).lower()
    return False


CLOSE_WAIT = 2.0                      # s for a polite TLS goodbye; a healthy dongle answers at once


def one_session(base):
    """The library's transport, but never with two TCP connections to the dongle's single slot.

    A dongle that went silent does not answer the TLS goodbye. asyncio then keeps the old TCP connection open for
    30 s, while the library has already forgotten it and the gateway dials again after 5 s.

    Every new session is a risk: the E-WiFi ENC dongle (V3.02) sometimes stops to accept local connections after one and
    stays so until it is pulled out. So the library does not dial again by itself either: one dial, and the gateway waits.
    """
    class OneSession(base):
        _opened = None
        _used = False

        async def connect(self):
            if self._used and not self.is_connected:
                from pylxpweb.transports.exceptions import TransportConnectionError
                raise TransportConnectionError("the dongle closed the connection")
            await super().connect()
            self._used = True

        def drop(self):
            """Close the TCP connection now, whether or not the dongle has said goodbye."""
            transport, self._opened = self._opened, None
            if transport is not None:
                transport.abort()

        async def _open_connection(self, ssl_context):
            if self._opened is not None:          # the library reconnects by itself after a broken frame
                self.drop()
                await asyncio.sleep(0.1)          # let the old connection really close first
            # the library allows 3 s for the handshake: over weak Wi-Fi it hangs up on a dongle that is still at work
            tls = {"ssl": ssl_context, "ssl_handshake_timeout": self._timeout} if ssl_context is not None else {}
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self._host, self._port, **tls), self._timeout)
            self._opened = writer.transport
            return reader, writer
    return OneSession


def closed_by_dongle(e: BaseException | None) -> bool:
    """The dongle took the call and closed it: it is in the network, but does not serve. Not a timeout, not a closed port."""
    while e is not None:
        if isinstance(e, (TimeoutError, ConnectionRefusedError)):
            return False
        if isinstance(e, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)) or getattr(e, "winerror", None) == 64:
            return True
        e = e.__cause__
    return False


async def hang_up(dev):
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(dev.disconnect(), CLOSE_WAIT)
    except Exception:
        pass
    finally:
        dev.drop()
        log.info("hung up in %.2f s", time.monotonic() - t0)


class DongleLink:
    def __init__(self, cfg):
        self.cfg = cfg
        self.dev = None
        self.lock = asyncio.Lock()
        self.verified = False
        self.hurry = asyncio.Event()  # the gateway is stopping: do not wait long for a late answer
        self.closed = 0               # dials in a row that the dongle took and closed at once

    asked = None                      # when the read that is still waiting was sent (ping.py)
    identify = True                   # a real inverter: ask which model it is (models.py)

    @property
    def needs_setup(self) -> bool:
        return not (self.cfg.dongle_host and self.cfg.dongle_serial and self.cfg.inverter_serial)

    async def connect(self):
        if self.needs_setup:
            raise LinkError("not configured (see config.example.json)")
        from pylxpweb.devices.inverters._features import InverterFamily
        from pylxpweb.transports.dongle import DongleTransport
        await self.close()
        dev = one_session(DongleTransport)(host=self.cfg.dongle_host, port=self.cfg.dongle_port,
                                           dongle_serial=self.cfg.dongle_serial, inverter_serial=self.cfg.inverter_serial,
                                           inverter_family=InverterFamily.LXP, use_ssl=True,
                                           timeout=self.patience, connection_retries=1)
        dev.split_phase = False
        t0 = time.monotonic()
        try:
            async with asyncio.timeout(self.cfg.io_timeout * 3):
                await dev.connect()
                sn = await dev.read_serial_number()
            if sn != self.cfg.inverter_serial:
                raise LinkError(f"inverter serial mismatch: {sn!r}")
        except BaseException as e:
            self.closed = self.closed + 1 if closed_by_dongle(e) else 0
            log.info("dial failed after %.2f s: %r", time.monotonic() - t0, e.__cause__ or e)
            # release the half-open connection, or the library keeps sharing the stale socket
            await hang_up(dev)
            raise
        self.dev, self.verified, self.closed = dev, True, 0
        log.info("connected to %s, serial verified", self.cfg.dongle_host)

    async def close(self):
        dev, self.dev, self.verified = self.dev, None, False
        if dev is not None:
            await hang_up(dev)

    @property
    def connected(self) -> bool:
        return self.dev is not None

    @property
    def patience(self) -> float:
        return self.cfg.io_timeout * 3

    async def _answer(self, coro):
        """A late answer is better than a new session: TCP sends lost packets again, over weak Wi-Fi that takes seconds."""
        t0, task, hurry = time.monotonic(), asyncio.ensure_future(coro), asyncio.ensure_future(self.hurry.wait())
        try:
            await asyncio.wait({task}, timeout=self.cfg.io_timeout)
            if not task.done():
                await asyncio.wait({task, hurry}, timeout=self.patience - self.cfg.io_timeout, return_when=asyncio.FIRST_COMPLETED)
                if not task.done():
                    raise TimeoutError(f"no answer in {time.monotonic() - t0:.0f} s")
                if not task.exception():
                    log.info("late answer after %.1f s, the connection is kept", time.monotonic() - t0)
            return task.result()
        finally:
            hurry.cancel()
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=CLOSE_WAIT)

    async def read(self, space: str, addr: int, count: int) -> list[int]:
        if self.dev is None:
            raise LinkError("not connected")
        async with self.lock:
            fn = self.dev._read_input_registers if space == "input" else self.dev._read_holding_registers
            self.asked = time.monotonic()
            try:
                words = await self._answer(fn(addr, count))
            finally:
                self.asked = None
        words = list(words)
        if len(words) > count and space == "input":
            # The dongle's own periodic poll (I0..126 for the cloud) can arrive as our answer:
            # same start address, more words. The prefix is a valid, fresh read.
            words = words[:count]
        if len(words) != count or not all(isinstance(w, int) and 0 <= w <= 0xFFFF for w in words):
            raise LinkError(f"bad block {space}{addr}+{count}: {len(words)} words")
        return words

    guarded_send = True

    async def write_single(self, addr: int, value: int, *, before_send=None) -> None:
        """One FC6 write. The library verifies that the ACK echoes our value; no resend on failure."""
        if self.dev is None:
            raise LinkError("not connected")
        async with self.lock:
            if before_send:
                before_send()
            async with asyncio.timeout(self.cfg.io_timeout * 2):
                await self.dev._write_holding_registers(addr, [value])


class ReplayLink:
    """Plays back stored raw words (data/lan.db) in a loop, at real speed or faster.

    Lets the gateway, storage, events and UI run end-to-end without touching the dongle.
    """

    def __init__(self, cfg, source: Path, speed: float = 1.0):
        self.cfg, self.speed = cfg, speed
        db = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
        self.frames = []
        for t, p in db.execute("select t,payload from samples where ok=1 order by t"):
            d = json.loads(zlib.decompress(p))
            words = {int(s) + i: w for s, ws in (d.get("input_blocks") or {}).items() for i, w in enumerate(ws)}
            for m in d.get("modules") or []:
                pass  # module words are not in this format; replay leaves them absent
            if words:
                self.frames.append((t, words))
        self.holding = {}
        for addr, words in db.execute(
                "select addr,words from config c where error is null and t=(select max(t) from config c2 where c2.addr=c.addr)"):
            for i, w in enumerate(json.loads(words)):
                self.holding[addr + i] = w
        db.close()
        if not self.frames:
            raise LinkError("no raw frames to replay")
        self.t0_wall = time.monotonic()
        self.lock = asyncio.Lock()
        self.dev = None

    @property
    def connected(self):
        return self.dev is not None

    async def connect(self):
        self.dev = True

    async def close(self):
        self.dev = None

    def _frame(self):
        span = self.frames[-1][0] - self.frames[0][0] or 1
        offset = ((time.monotonic() - self.t0_wall) * self.speed) % span
        target = self.frames[0][0] + offset
        lo, hi = 0, len(self.frames) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.frames[mid][0] <= target:
                lo = mid
            else:
                hi = mid - 1
        return self.frames[lo][1]

    async def read(self, space, addr, count):
        if self.dev is None:
            raise LinkError("not connected")
        await asyncio.sleep(0.05)
        src = self._frame() if space == "input" else self.holding
        if not any(a in src for a in range(addr, addr + count)):
            raise LinkError(f"no data for {space}{addr}")
        return [src.get(a, 0) for a in range(addr, addr + count)]
