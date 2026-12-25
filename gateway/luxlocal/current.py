"""Watches the current drawn from the grid on each phase against the rating of the main breaker.

Amps are calculated from active power and voltage, so the real current is a little higher when the power factor
is below 1. A short spike (a motor starting) is not an event: the breaker itself does not mind it either.
"""
from __future__ import annotations

PHASES = ("r", "s", "t")
WARN = 0.9          # of the rating: time to act
CLEAR = 0.8         # back to normal below this
HOLD_S = 45         # must last this long; the power registers are read every 30 s, so at least two readings


def phase_amps(v: dict) -> dict[str, float | None]:
    out = {}
    for p in PHASES:
        volts = v.get(f"grid_v_{p}")
        w = max(v.get(f"import_w_{p}") or 0, v.get(f"export_w_{p}") or 0)
        out[p] = w / volts if isinstance(volts, (int, float)) and volts > 50 else None
    return out


def level(amps: float | None, rating: float, before: str) -> str:
    """'over' | 'high' | 'ok', with hysteresis between WARN and CLEAR."""
    if amps is None:
        return "ok"
    if amps > rating:
        return "over"
    if amps >= rating * WARN:
        return "high"
    return "ok" if before == "ok" or amps < rating * CLEAR else "high"


class CurrentWatch:
    def __init__(self):
        self.state = {p: "ok" for p in PHASES}      # what has been reported
        self.pending: dict[str, tuple[str, float]] = {}

    def update(self, t: float, v: dict, rating: float | None) -> list[tuple[str, str, str, dict]]:
        """New events [(kind, code, text, data)] for one reading."""
        if not rating:
            self.__init__()
            return []
        ev = []
        for p, a in phase_amps(v).items():
            now, was = level(a, rating, self.state[p]), self.state[p]
            if now == was:
                self.pending.pop(p, None)
                continue
            want, since = self.pending.get(p, (None, t))
            if want != now:
                self.pending[p] = (now, t)
                continue
            if t - since < HOLD_S:
                continue
            self.pending.pop(p, None)
            self.state[p] = now
            name = p.upper()
            data = {"phase": name, "amps": round(a, 1) if a is not None else None, "rating": rating,
                    "state": "off" if now == "ok" else "on"}
            shown = f"{a:.1f}".replace(".", ",") if a is not None else "0"
            text = {"over": f"Фаза {name}: струм {shown} А, більше за автомат {rating:g} А",
                    "high": f"Фаза {name}: струм {shown} А, близько до автомата {rating:g} А",
                    "ok": f"Фаза {name}: струм знову в нормі ({shown} А)"}[now]
            ev.append(("current", f"current_{name}_{now}", text, data))
        return ev
