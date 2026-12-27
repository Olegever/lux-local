"""Event detection: compare each new decoded state with the previous *successful* state.

Never compares against a failed read, so a link drop can't hide a mode change or an alarm clearing.
"""
from __future__ import annotations

OFF_GRID_MODES = {64, 96, 128, 136, 192}
PHASES = (("R", "grid_v_r"), ("S", "grid_v_s"), ("T", "grid_v_t"))
LOW_V, HIGH_V, DEAD_V = 195.0, 253.0, 50.0     # fallbacks when the inverter's own limits are unknown
SOC_TH = (30, 20, 10)
SOC_REARM = 3                                   # a threshold fires again only after SOC rose this much above it


def limits(settings: dict) -> dict:
    """Phase voltage limits: the inverter's own grid-connect window (H25/H26), so 'low' means what it means
    to the inverter (below it, it refuses or drops the grid), not an arbitrary number."""
    lo = settings.get("h25_grid_connect_voltage_low_limit")
    hi = settings.get("h26_grid_connect_voltage_high_limit")
    rc = settings.get("h24_grid_reconnect_time")
    return {"low": float(lo) if isinstance(lo, (int, float)) and 150 <= lo <= 230 else LOW_V,
            "high": float(hi) if isinstance(hi, (int, float)) and 240 <= hi <= 290 else HIGH_V,
            "dead": DEAD_V, "hyst": HYST_V,
            "reconnect_s": rc if isinstance(rc, (int, float)) else None}


def mode_group(v) -> str:
    """Coarse operating state. Changes inside a group (sun comes and goes on grid) are not journal events."""
    if v is None:
        return "?"
    if v in OFF_GRID_MODES or v >= 64:
        return "backup"
    if v in (0, 1, 2):
        return f"m{v}"
    return "gridcharge" if v & 32 else "grid"


def mode_text(m, value):
    f = m["mode"]
    return f.enum.get(value, f"код {value}")


def grid_status(v: dict) -> str | None:
    vals = [v.get(k) for _, k in PHASES]
    if any(x is None for x in vals):
        return None
    if all(x < DEAD_V for x in vals):
        return "lost"
    return "ok"


HYST_V = 5.0


def classify(x: float, before: str | None = None, lim: dict | None = None) -> str:
    """'dead' | 'low' | 'high' | 'ok' with hysteresis around the low/high limits."""
    lo, hi = (lim["low"], lim["high"]) if lim else (LOW_V, HIGH_V)
    if x < DEAD_V:
        return "dead"
    low = lo + HYST_V if before == "low" else lo
    high = hi - HYST_V if before == "high" else hi
    return "low" if x < low else "high" if x > high else "ok"


def phase_flags(v: dict, before: dict | None = None, lim: dict | None = None) -> dict[str, str]:
    """Per phase class; `before` (previous classes) applies hysteresis."""
    out = {}
    for name, k in PHASES:
        x = v.get(k)
        if x is not None:
            out[name] = classify(x, (before or {}).get(name), lim)
    return out


def detect(m, prev: dict | None, cur: dict, prev_alarms: set, cur_alarms: list[dict],
           lim: dict | None = None) -> list[tuple[str, str, str, dict]]:
    """Return [(kind, code, text, data)]. `prev`/`cur` are decoded input dicts; `lim` from limits()."""
    ev = []
    if prev is None:
        ev.append(("info", "start", "Початок спостереження", {"mode": cur.get("mode"), "soc": cur.get("soc")}))
        prev = {}
    # operating mode
    if "mode" in cur and "mode" in prev and cur["mode"] != prev["mode"]:
        if mode_group(cur["mode"]) != mode_group(prev["mode"]):
            ev.append(("mode", f"mode_{cur['mode']}",
                       f"Режим: {mode_text(m, prev['mode'])} → {mode_text(m, cur['mode'])}",
                       {"from": prev["mode"], "to": cur["mode"]}))
        was, now = prev["mode"] in OFF_GRID_MODES, cur["mode"] in OFF_GRID_MODES
        if now and not was:
            ev.append(("backup", "backup_on", "Перехід на резервне живлення (off-grid)", {"soc": cur.get("soc")}))
        elif was and not now:
            ev.append(("backup", "backup_off", "Повернення до роботи з мережею", {"soc": cur.get("soc")}))
    # whole grid
    g0, g1 = grid_status(prev), grid_status(cur)
    if g0 and g1 and g0 != g1:
        if g1 == "lost":
            ev.append(("grid", "grid_lost", "Мережа зникла на всіх фазах", _volts(cur)))
        else:
            ev.append(("grid", "grid_back", "Мережа повернулася", _volts(cur)))
    # Partial restoration starts new phase intervals, even for phases still dead.
    if g1 != "lost" and (g1 == "ok" or g0 == "ok"):
        f0 = prev.get("_phase_cls") or phase_flags(prev, None, lim)
        f1 = phase_flags(cur, f0, lim)
        cur["_phase_cls"] = f1
        restoring = g0 == "lost" and g1 == "ok"
        for ph in f1:
            a, b = f0.get(ph), f1[ph]
            if restoring:
                if b == "ok":                        # already covered by "grid back"
                    continue
            elif a is None or a == b:
                continue
            v = cur.get(dict(PHASES)[ph])
            if b == "dead":
                ev.append(("phase", f"phase_{ph}_lost", f"Фаза {ph} зникла ({v} В)", _volts(cur)))
            elif b == "low":
                ev.append(("phase", f"phase_{ph}_low", f"Фаза {ph}: низька напруга {v} В", _volts(cur)))
            elif b == "high":
                ev.append(("phase", f"phase_{ph}_high", f"Фаза {ph}: висока напруга {v} В", _volts(cur)))
            elif b == "ok":
                ev.append(("phase", f"phase_{ph}_ok", f"Фаза {ph} в нормі ({v} В)", _volts(cur)))
    # alarms (fault/warning bits)
    now_codes = {a["code"]: a for a in cur_alarms}
    for code in sorted(set(now_codes) - prev_alarms):
        a = now_codes[code]
        ev.append((a["kind"], code, f"{code} {a['text']}", {"state": "on"}))
    for code in sorted(prev_alarms - set(now_codes)):
        ev.append(("fault" if code.startswith("E") else "warning", code, f"{code} знято", {"state": "off"}))
    # BMS codes
    for key, name in (("bms_fault", "Аварія BMS"), ("bms_warning", "Попередження BMS")):
        if key in cur and key in prev and cur[key] != prev[key]:
            ev.append(("bms", key, f"{name}: {prev[key]} → {cur[key]}", {"from": prev[key], "to": cur[key]}))
    # SOC thresholds (falling), each armed again only after SOC rose clearly above it
    s0, s1 = prev.get("soc"), cur.get("soc")
    if s1 is not None:
        armed = prev.get("_soc_armed")
        armed = set(armed) if armed is not None else {th for th in SOC_TH if s0 is not None and s0 > th}
        for th in SOC_TH:
            if th in armed and s1 <= th:
                ev.append(("soc", f"soc_below_{th}", f"Заряд батареї впав до {s1}%", {"soc": s1}))
                armed.discard(th)
            elif th not in armed and s1 >= th + SOC_REARM:
                armed.add(th)
        cur["_soc_armed"] = armed
    return ev


def _volts(v):
    return {k: v.get(k) for k in ("grid_v_r", "grid_v_s", "grid_v_t", "grid_hz", "eps_v_r", "eps_v_s", "eps_v_t")}
