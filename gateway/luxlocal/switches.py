"""Counts grid <-> backup switches (each one is a relay transfer and a short gap on the EPS output)
and raises a 'frequent switching' warning with hysteresis.
"""
from __future__ import annotations

import time
from collections import deque

WARN_PER_HOUR = 6     # 3 full cycles grid -> backup -> grid within an hour
CLEAR_PER_HOUR = 2    # warning clears when the last hour has at most one cycle


def local_midnight(t: float) -> float:
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


class SwitchTracker:
    def __init__(self, times=(), flapping: bool = False):
        self.times: deque[float] = deque(sorted(times))
        self.flapping = flapping

    def add(self, t: float):
        self.times.append(t)

    def _trim(self, now: float):
        keep = min(now - 3600, local_midnight(now))
        while self.times and self.times[0] < keep:
            self.times.popleft()

    def counts(self, now: float) -> dict:
        self._trim(now)
        hour = sum(1 for x in self.times if x >= now - 3600)
        today = sum(1 for x in self.times if x >= local_midnight(now))
        return {"hour": hour, "today": today, "last": self.times[-1] if self.times else None,
                "flapping": self.flapping, "warn_at": WARN_PER_HOUR}

    def update(self, now: float):
        """Return an event tuple (kind, code, text, data) when the warning starts or ends, else None."""
        hour = self.counts(now)["hour"]
        if not self.flapping and hour >= WARN_PER_HOUR:
            self.flapping = True
            return ("grid", "switching_on", f"Часті перемикання мережа ↔ резерв: {hour} за годину",
                    {"state": "on", "hour": hour})
        if self.flapping and hour <= CLEAR_PER_HOUR:
            self.flapping = False
            return ("grid", "switching_off", "Перемикання мережа ↔ резерв вщухли", {"state": "off", "hour": hour})
        return None
