"""Notices when the gateway itself stands still, so that its own pause is not taken for a silent dongle.

A thread looks at a beat that the event loop gives twice a second. The thread late too: Windows gave the whole program no
time (a busy or sleeping computer). Only the beat late: something in the gateway holds the loop, and the log says where.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import traceback

log = logging.getLogger("luxlocal.stall")

STEP = 0.5              # s between beats
LIMIT = 2.0             # s without a beat that are worth a line in the log


def place(frame, depth: int = 4) -> str:
    """Where a thread is now, innermost call first."""
    stack = traceback.extract_stack(frame)[-depth:]
    return " < ".join(f"{f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.lineno} {f.name}" for f in reversed(stack))


class StallWatch:
    def __init__(self, step: float = STEP, limit: float = LIMIT):
        self.step, self.limit = step, limit
        self._beat, self._cpu, self._loop_thread = 0.0, 0.0, 0
        self._end = threading.Event()

    def _look(self):
        where, frozen, seen = None, 0.0, time.monotonic()
        beat, cpu = self._beat, self._cpu
        while not self._end.wait(self.step):
            now = time.monotonic()
            frozen = max(frozen, now - seen - self.step)
            seen = now
            if self._beat != beat:                          # the loop goes on: how long was it away?
                gap = self._beat - beat - self.step
                if gap > self.limit:
                    self._report(gap, frozen, self._cpu - cpu, where)
                beat, cpu, where, frozen = self._beat, self._cpu, None, 0.0
            elif where is None and now - beat > self.limit:
                frame = sys._current_frames().get(self._loop_thread)
                where = place(frame) if frame else None

    def _report(self, gap: float, frozen: float, cpu: float, where: str | None):
        if frozen > gap / 2:
            log.warning("the gateway stood still for %.1f s: the whole program got no time from the computer (CPU used %.1f s)", gap, cpu)
        else:
            log.warning("the gateway stood still for %.1f s: only its main loop (CPU used %.1f s), at %s", gap, cpu, where or "?")

    async def run(self):
        self._loop_thread = threading.get_ident()
        self._beat, self._cpu = time.monotonic(), time.process_time()
        threading.Thread(target=self._look, name="stall", daemon=True).start()
        try:
            while True:
                await asyncio.sleep(self.step)
                self._cpu = time.process_time()
                self._beat = time.monotonic()
        finally:
            self._end.set()
