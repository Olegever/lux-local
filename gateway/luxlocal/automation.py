"""Charging from the grid that looks after itself: less power when the voltage sags, and a night charge that leaves room for the sun.

Both parts have three modes: "off", "advise" (only writes to the journal what it would do) and "auto". Every write goes through
control.write_register, so the owner's config decides whether "auto" is possible at all. Two registers are ever touched:
H66 (AC charge power) by the limiter and H67 (AC charge stop SOC) by the night plan. The window, the switch and the way the charge
starts stay as the owner set them.

Both registers are borrowed: what the owner had there is remembered on disk before the first write is sent, and goes back when the
part is switched off, stops by itself, when the night window ends and when the gateway is stopped. A value that somebody else has set
in the meantime is the owner's own and is left alone. While the gateway does not run nothing can be given back, only after its start.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import math
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from . import control, solar
from .current import phase_amps
from .events import OFF_GRID_MODES
from .editable import MAX_KW

log = logging.getLogger("luxlocal.automation")

POWER, STOP_SOC = 66, 67
MODES = ("off", "advise", "auto")
DEFAULTS = {
    "limiter": {"mode": "off", "low_v": 205, "ok_v": 215, "min_kw": 1.0, "max_kw": 5.0, "step_kw": 1.0},
    "night": {"mode": "off", "min_soc": 60, "max_soc": 100, "sun": "history", "battery_kwh": None,
              "kwp": None, "tilt": None, "lat": None, "lon": None},
}
# name -> (lowest, highest, whole numbers only, may be empty)
RANGES = {
    "limiter": {"low_v": (180, 225, False, False), "ok_v": (185, 240, False, False), "min_kw": (0.5, MAX_KW, False, False),
                "max_kw": (0.5, MAX_KW, False, False), "step_kw": (0.5, 5, False, False)},
    "night": {"min_soc": (20, 100, True, False), "max_soc": (20, 100, True, False), "battery_kwh": (1, 200, False, True),
              "kwp": (0.1, 100, False, True), "tilt": (0, 90, False, True), "lat": (-66, 66, False, True), "lon": (-180, 180, False, True)},
}
SUN = ("none", "history", "forecast")


def check_settings(old: dict, new: dict) -> dict:
    """Settings with the changes applied. ValueError with a text for the page."""
    out = {p: dict(old[p]) for p in DEFAULTS}
    for part, changes in new.items():
        if part not in DEFAULTS or not isinstance(changes, dict):
            raise ValueError(f"невідомий розділ {part}")
        for k, x in changes.items():
            if k == "mode":
                ok = x in MODES
            elif k == "sun" and part == "night":
                ok = x in SUN
            elif k in RANGES[part]:
                lo, hi, whole, empty = RANGES[part][k]
                ok = (x is None and empty) or (type(x) in (int, float) and math.isfinite(x) and lo <= x <= hi and not (whole and x != int(x)))
                if not ok:
                    raise ValueError(f"{NAMES[k]}: від {lo:g} до {hi:g}".replace(".", ","))
            else:
                ok = False
            if not ok:
                raise ValueError(f"неприпустиме значення {k}")
            out[part][k] = x
    lim, n = out["limiter"], out["night"]
    if lim["ok_v"] < lim["low_v"] + 5:
        raise ValueError("Напруга, від якої потужність повертається, має бути хоча б на 5 В вищою за нижню")
    if lim["min_kw"] > lim["max_kw"]:
        raise ValueError("Найменша потужність більша за звичайну")
    if n["min_soc"] > n["max_soc"]:
        raise ValueError("Найменший заряд більший за найбільший")
    if n["mode"] != "off" and n["sun"] == "forecast" and None in (n["lat"], n["lon"]):
        raise ValueError("Для прогнозу погоди вкажіть місце: широту й довготу")
    return out


NAMES = {"low_v": "Зменшувати нижче", "ok_v": "Повертати від", "min_kw": "Найменша потужність", "max_kw": "Звичайна потужність", "step_kw": "Крок",
         "min_soc": "Заряджати щонайменше до", "max_soc": "Заряджати щонайбільше до", "battery_kwh": "Ємність батареї",
         "kwp": "Потужність панелей", "tilt": "Нахил панелей", "lat": "Широта", "lon": "Довгота"}


def num(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".").replace(".", ",")


# ---- charge power by grid voltage -------------------------------------------------
class Limiter:
    """Decides, does not write. Fed with every fast reading (5 s); says what the AC charge power should become."""

    SMOOTH_S = 15.0        # a motor starting is not a weak grid
    LOW_S = 30.0           # low for this long: less power
    SETTLE_S = 60.0        # time for the grid to show what the last step has given
    GOOD_S = 600.0         # good for this long: one step back up
    DEEP_V = 10.0          # this far below the limit: straight to the minimum
    HOLD_S = 3600.0        # after a step up that failed, the power that failed is not tried again for this long
    GAP_S = 60.0           # readings stopped for longer: start over

    def __init__(self):
        self.volts: dict[str, float] = {}
        self.t = self.low_since = self.good_since = None
        self.changed = self.raised = -1e9
        self.ceiling, self.ceiling_until = None, 0.0
        self.why = ""
        self.over = False      # the last answer only brings the power down to the usual one: the grid itself is fine

    def shift(self, d: float):
        """The PC clock was set back by d seconds: the pauses must not grow by that much."""
        self.changed, self.raised, self.ceiling_until = self.changed - d, self.raised - d, self.ceiling_until - d

    def _restart(self):
        self.volts, self.low_since, self.good_since = {}, None, None

    def update(self, t: float, v: dict, power: float, cfg: dict, breaker: float | None) -> float | None:
        """New power in kW, or None to leave it. Call done(t, old, new) once it is really changed."""
        if self.t is not None and not 0 <= t - self.t <= self.GAP_S:
            self._restart()
        dt, self.t = (t - self.t if self.t is not None else 0), t
        now = {p: v.get("grid_v_" + p) for p in "rst"}
        if any(not isinstance(x, (int, float)) or x < 50 for x in now.values()) or v.get("mode") in OFF_GRID_MODES:
            self._restart()                       # no grid or no phase: it does not charge now
            return None
        k = 1 - math.exp(-max(dt, 0) / self.SMOOTH_S)
        self.volts = {p: self.volts.get(p, x) + k * (x - self.volts.get(p, x)) for p, x in now.items()}
        phase = min(self.volts, key=self.volts.get)
        worst = self.volts[phase]
        amps = {p: a for p, a in phase_amps(v).items() if a is not None}
        load = max(amps.values(), default=0) / breaker if breaker else 0
        low, good = worst < cfg["low_v"] or load >= 0.9, worst >= cfg["ok_v"] and load < 0.75
        self.low_since = (self.low_since or t) if low else None
        self.good_since = (self.good_since or t) if good else None
        if worst < cfg["low_v"]:
            self.why = f"фаза {phase.upper()}: {worst:.0f} В"
        elif low:
            top = max(amps, key=amps.get)
            self.why = f"фаза {top.upper()}: {amps[top]:.0f} А з {breaker:.0f} А автомата"
        charging = sum(v.get("rect_w_" + p) or 0 for p in "rst") > 200

        self.over = False
        if low and charging and power > cfg["min_kw"] and t - self.low_since >= self.LOW_S and t - self.changed >= self.SETTLE_S:
            if worst < cfg["low_v"] - self.DEEP_V:
                return cfg["min_kw"]
            return max(cfg["min_kw"], round(min(power, cfg["max_kw"]) - cfg["step_kw"], 1))
        if power > cfg["max_kw"]:                 # the owner's own upper limit does not wait for anything
            self.over, self.why = True, "більше за звичайну потужність"
            return cfg["max_kw"]
        if good and power < cfg["max_kw"] and t - self.good_since >= self.GOOD_S and t - self.changed >= self.GOOD_S:
            self.why = f"напруга добра, найнижча {worst:.0f} В"
            up = cfg["max_kw"] if not charging else min(cfg["max_kw"], round(power + cfg["step_kw"], 1))
            if charging and t < self.ceiling_until and up >= self.ceiling:
                return None
            return up
        return None

    def done(self, t: float, old: float, new: float):
        if new > old:
            self.raised = t
        elif t - self.raised < 1.5 * self.GOOD_S:           # the last step up was too much for this grid
            self.ceiling, self.ceiling_until = old, t + self.HOLD_S
        self.changed, self.low_since = t, None


# ---- the night charge -------------------------------------------------------------
LEAD = timedelta(minutes=30)
AC_ENABLE, AC_TYPE = (21, 1 << 7, 1 << 7), (120, 0b111 << 1)
# 1 is "by time"; 0 sets no condition, and the inverter then charges in its window all the same (seen on a TriP2 night after night)
BY_WINDOW = (0, 1)
NIGHT_START, NIGHT_END = 68, 69


def window(start: str | None, end: str | None, now: datetime) -> tuple[datetime, datetime] | None:
    """The charging window that is open now or opens next."""
    if not start or not end or start == end:
        return None
    try:
        (h0, m0), (h1, m1) = (map(int, x.split(":")) for x in (start, end))
        for back in (1, 0, -1):
            a = (now - timedelta(days=back)).replace(hour=h0, minute=m0, second=0, microsecond=0)
            b = a.replace(hour=h1, minute=m1)
            b += timedelta(days=1) if b <= a else timedelta(0)
            if now < b:
                return a, b
    except ValueError:                            # the register holds something that is not a time
        return None
    return None


async def collect_hours(gw, days: int = solar.LEARN_DAYS + 1):
    """Brings the table of hourly means up to date from the raw frames, one hour at a time so that the gateway is never held up."""
    m = gw.map.by_key
    if any(k not in m for k in ("pv1_w", "load_w", "soc")):
        return                                    # a model without a checked map
    now = int(gw.store.clock.last or gw.store.clock.now())
    newest = now // solar.HOUR * solar.HOUR - solar.HOUR
    first = gw.store.first_frame("input", gw.cfg.input_blocks[0][0])
    if first is None:
        return
    oldest = max(newest - days * solar.DAY, int(first) // solar.HOUR * solar.HOUR - solar.HOUR)
    known = gw.store.hours(oldest)
    for t in range(newest, oldest, -solar.HOUR):
        if t in known or gw.stopping:
            continue
        gw.store.put_hour(t, await asyncio.to_thread(read_hour, gw.store.path, gw.cfg.input_blocks, m, t))
        await asyncio.sleep(0.05)


def read_hour(path, blocks, m, t: int) -> dict | None:
    """Means of the hour from t in W, the highest state of charge in %. None when more than a quarter of the hour is missing."""
    from .store import Store
    st = Store(path, readonly=True)
    try:
        def mean(keys) -> tuple[list[float], int]:
            fields = [m[k] for k in keys if k in m]
            minutes: dict[int, list[float]] = {}
            for start, count in blocks:
                part = [f for f in fields if start <= f.addr < start + count]
                if not part:
                    continue
                seen = set()
                for ft, words in st.frames("input", start, t, t + solar.HOUR - 0.001):
                    minute = int(ft - t) // 60
                    if minute in seen:            # one reading a minute is enough for a mean of an hour
                        continue
                    seen.add(minute)
                    image = dict(enumerate(words, start))
                    minutes.setdefault(minute, []).append([f.decode(image) or 0 for f in part])
            whole = max((len(x) for x in minutes.values()), default=0)
            full = [[sum(b) for b in x] for x in minutes.values() if len(x) == whole]
            return [sum(x) for x in full], len(full)
        out = {}
        for name, keys in HOUR_KEYS.items():
            got, n = mean(keys)
            if n < 45:
                return None
            out[name] = max(0, round(max(got) if name == "soc" else sum(got) / n))
        return out
    finally:
        st.db.close()


HOUR_KEYS = {"pv": ("pv1_w", "pv2_w", "pv3_w"), "chg": ("bat_charge_w",), "dis": ("bat_discharge_w",), "soc": ("soc",),
             "export": ("export_w_r", "export_w_s", "export_w_t"), "load": ("load_w",)}


ADDR = {"limiter": POWER, "night": STOP_SOC}


class Automation:
    MAX_WRITES = 60        # a day, both parts together; settings live in the inverter's flash memory, which wears out
    FOR_NIGHT = 10         # of them the limiter leaves to the night charge. Giving back is counted, but never refused
    MAX_RAISES = 25
    MAX_UNCLEAR = 3        # writes in a row of which nothing is known: then a person has to look
    LATE_S = 600.0         # an unconfirmed value may still show up within this time
    CLOSE_S = 15.0         # for giving back at a stop; tools that stop the gateway wait 30 s
    ADVICE_S = 1800.0
    RETRY_S = 240.0        # between attempts to get the weather, inside the half hour before the window

    def __init__(self, gw):
        self.gw = gw
        saved = gw.store.meta_get("automation") or {}
        try:
            self.cfg = check_settings(DEFAULTS, {p: {k: x for k, x in (saved.get(p) or {}).items() if k in DEFAULTS[p]} for p in DEFAULTS})
        except (ValueError, AttributeError):
            log.warning("saved automation settings are not valid: automation is off")
            self.cfg = check_settings(DEFAULTS, {})
        # day/writes/raises: today's count; full: what of it has run out; plan: last night plan. hold: what we have borrowed, by part:
        #   usual: the owner's word, set: the word we know to be there, next: sent but not seen there yet (at: when), until: end of the window
        self.st = {"day": "", "writes": 0, "raises": 0, "full": [], "plan": None, "hold": {}, **(gw.store.meta_get("automation_state") or {})}
        self.limiter = Limiter()
        self._revision = dict.fromkeys(DEFAULTS, 0)
        self.retry_at = self.advised = -1e9
        self.advised_over = None              # the power above the usual one that the advice has already named
        self.refused = 0
        self._unclear = dict.fromkeys(DEFAULTS, 0)
        self._back = {p: (-1e9, 0) for p in DEFAULTS}       # giving back: not before, failed tries so far
        self._t, self._unsaved = 0.0, False
        self._sun: tuple[str, asyncio.Task] | None = None
        self._weather: tuple[float, tuple, dict] | None = None
        self._asking = asyncio.Lock()
        self._hours: asyncio.Task | None = None
        self._hours_at = -1e9
        self._seen: tuple[float, str, asyncio.Task] | None = None   # the last look ahead for the page

    # ---- settings ------------------------------------------------------------
    def update_settings(self, new: dict):
        cfg = check_settings(self.cfg, new)
        lim = cfg["limiter"]
        if lim["mode"] != "off" and lim["low_v"] < self.gw.limits()["low"] + 3:
            raise ValueError(f"Інвертор сам від'єднується від мережі нижче {num(self.gw.limits()['low'])} В. Нижня напруга має бути хоча б на 3 В вищою")
        for part, addr in (("limiter", POWER), ("night", STOP_SOC)):
            if cfg[part]["mode"] == "auto" and self.cfg[part]["mode"] != "auto":
                why = control.blocked_on(self.gw, addr)
                if why:
                    raise ValueError(f"Автоматично не можна: {why}")
        t = self.gw.store.clock.now()
        for part, name in (("limiter", "Обмеження заряду за напругою"), ("night", "Нічний заряд")):
            if cfg[part]["mode"] != self.cfg[part]["mode"]:
                self._event(t, "mode_" + part, f"{name}: {MODE_UK[cfg[part]['mode']]}")
            if cfg[part] != self.cfg[part]:
                self._revision[part] += 1
        if cfg["limiter"] != self.cfg["limiter"]:
            self.limiter = Limiter()
        if cfg["night"] != self.cfg["night"]:
            self.st["plan"] = self._sun = self._seen = None
        self.cfg = cfg
        self.gw.store.meta_set("automation", cfg)
        self._save()

    def _save(self) -> bool:
        """What is not saved now is tried again with the next reading."""
        try:
            self.gw.store.meta_set("automation_state", self.st)
            self._unsaved = False
        except sqlite3.Error as e:
            self._unsaved = True
            log.warning("automation state not saved: %s", e)
        return not self._unsaved

    def mode(self, part: str) -> str:
        """What it really does: "auto" falls back to advice when the config no longer permits writing."""
        m = self.cfg[part]["mode"]
        addr = POWER if part == "limiter" else STOP_SOC
        return "advise" if m == "auto" and control.blocked_on(self.gw, addr) else m

    def public(self) -> dict:
        st, v = self.gw.map.decode("holding", self.gw.words["holding"]), self.limiter.volts
        win = window(st.get("h68_ac_charge_window_1_start"), st.get("h69_ac_charge_window_1_end"), self.inverter_now())
        plan = self.st["plan"]
        return {"settings": self.cfg, "power_kw": st.get("ac_chg_power_kw"), "stop_soc": st.get("ac_chg_stop_soc"),
                "volts": round(min(v.values()), 1) if v else None, "writes_today": self.st["writes"] if self.st["day"] == self._day() else 0,
                "usual": {p: h["usual"] / 10 if p == "limiter" else h["usual"] for p, h in self.st["hold"].items()},
                "limiter_mode": self.mode("limiter"), "night_mode": self.mode("night"),
                "plan": {k: v for k, v in plan.items() if k != "key"} if plan else None,
                "window": [x.strftime("%H:%M") for x in win] if win else None, "charge_on": st.get("h21_b7_ac_charge_enable"),
                "by_time": st.get("h120_b1_ac_charge_type") in BY_WINDOW, "battery_kwh": self._battery_kwh()}

    # ---- helpers ---------------------------------------------------------------
    def _event(self, t, code, text, data=None):
        self.gw._event(t, "auto", code, text, data)

    def inverter_now(self) -> datetime:
        """The inverter's own clock: its windows follow it, and a container may run in another time zone."""
        t = self.gw.store.clock.last or self.gw.store.clock.now()
        w, seen = self.gw.words["holding"], self.gw.word_time["holding"].get(13)
        if seen is not None and all(a in w for a in (12, 13, 14)):
            try:
                clock = datetime(2000 + (w[12] & 0xFF), w[12] >> 8, w[13] & 0xFF, w[13] >> 8, w[14] & 0xFF, w[14] >> 8)
                clock += timedelta(seconds=t - seen)
                if abs((clock - datetime.fromtimestamp(t)).total_seconds()) < 15 * 3600:       # else it was never set
                    return clock
            except (ValueError, OverflowError):
                pass
        return datetime.fromtimestamp(t)

    def _day(self) -> str:
        return self.inverter_now().strftime("%Y-%m-%d")

    def _battery_kwh(self) -> float | None:
        if self.cfg["night"]["battery_kwh"]:
            return self.cfg["night"]["battery_kwh"]
        v = self.gw.map.decode("input", self.gw.words["input"])
        kwh = (v.get("bat_capacity_ah") or 0) * (v.get("bat_v") or 0) / 1000
        return round(kwh, 1) if kwh >= 1 else None

    def _advise(self, part: str):
        """This part stops writing by itself. What it has borrowed goes back with the next reading."""
        self.cfg[part]["mode"] = "advise"
        self._revision[part] += 1
        self.gw.store.meta_set("automation", self.cfg)

    def _run_out(self, t: float, what: str, text: str) -> bool:
        if what not in self.st["full"]:            # once a day in the journal
            self.st["full"] = [*self.st["full"], what]
            self._save()
            self._event(t, "day_limit", text)
        return False

    def _new_day(self):
        day = self._day()
        if self.st["day"] != day:
            self.st.update(day=day, writes=0, raises=0, full=[])

    async def _write(self, t: float, addr: int, word: int, reason: str, up: bool = False, *, until: str | None = None,
                     preconditions=(), plan_current: Callable[[], bool] | None = None) -> bool:
        """One write of a plan or a step, at most. One that did not work switches this part back to advice: a person has to look first."""
        if t < self.retry_at:
            return False
        self._new_day()
        part = "limiter" if addr == POWER else "night"
        now = num((self.gw.words["holding"].get(addr) or 0) / 10)
        if self.st["writes"] >= self.MAX_WRITES - (self.FOR_NIGHT if part == "limiter" else 0):
            return self._run_out(t, part, f"Автоматика вичерпала денний запас змін потужності. До завтра вона лишається {now} кВт" if part == "limiter"
                                 else "Автоматика вичерпала денний запас змін, нічний рівень заряду сьогодні не змінено")
        if up and self.st["raises"] >= self.MAX_RAISES:
            return self._run_out(t, "raises", f"Автоматика вичерпала денний запас підвищень потужності. До завтра вона не підніметься вище {now} кВт")
        revision = self._revision[part]
        serial = self.gw.cfg.inverter_serial

        def current() -> bool:
            return (self._revision[part] == revision and self.cfg[part]["mode"] == "auto"
                    and self.gw.cfg.inverter_serial == serial and (plan_current is None or plan_current()))

        result, why = await self._send(t, part, word, reason, current, up=up, until=until, preconditions=preconditions)
        if result == "refused":
            if not current():
                return False                       # superseded while waiting, no send or failed attempt to count
            self.retry_at, self.refused = t + 60, self.refused + 1
            log.info("automatic write refused: %s", why)
            if self.refused == 5:
                self._event(t, "refused", f"Автоматика не може змінити H{addr}: {why}")
            return False
        self.refused = 0
        if result == "unclear" and self._unclear[part] < self.MAX_UNCLEAR:
            self.retry_at = t + 60                 # the next reading shows what the inverter really holds
            return False
        if result != "ok":
            if self.cfg[part]["mode"] == "auto":
                self._advise(part)
            self._event(t, "stopped", "Інвертор не підтвердив автоматичну зміну. Перевірте налаштування заряду", {"urgent": True})
            return False
        return True

    async def _send(self, t: float, part: str, word: int, reason: str, guard, *, up=False, until=None, preconditions=(), back=False) -> tuple[str, str]:
        """The only place that writes. ("ok" / "refused": not sent / "unclear": sent, nothing read back / "wrong": another value is there, why).

        What is being borrowed is saved before the write is sent: neither a lost answer nor a crash in the middle may turn our value into the owner's."""
        addr, hold = ADDR[part], self.st["hold"]
        cur, was = self.gw.words["holding"].get(addr), copy.deepcopy(hold.get(part))
        h = hold[part] = {"usual": cur, "until": None, **(was or {}), "set": cur, "next": word, "at": t}
        if until:
            h["until"] = until

        def not_sent():
            if was:
                hold[part] = was
            else:
                del hold[part]

        if not self._save():                       # without the note a crash would make our value the owner's
            not_sent()
            return "refused", "шлюз зараз не може вести журнал, запис заборонено"
        try:
            await control.write_register(self.gw, addr, word, cur, preconditions, reason=reason, source="auto", guard=guard, undo_of="usual" if back else None)
        except control.WriteRefused as e:
            not_sent()
            self._save()
            return "refused", str(e)
        except control.WriteFailed as e:
            self._unclear[part] += 1
            self.gw.word_time["holding"].pop(addr, None)       # not known until it is read again
            self.gw.reread_settings()
            self._count(up)
            return ("unclear" if e.args[0]["readback"] is None else "wrong"), ""
        self._unclear[part] = 0
        self._landed(part)
        self._count(up)
        return "ok", ""

    def _landed(self, part: str):
        """The value we sent is there."""
        h = self.st["hold"][part]
        h["set"], h["next"] = h["next"], None
        if h["set"] == h["usual"]:
            del self.st["hold"][part]
            self._back[part] = (-1e9, 0)
        self._save()

    # ---- giving back -------------------------------------------------------------
    def _settle(self, t: float, part: str):
        """Compares what the inverter holds now with what we have put there."""
        h, addr = self.st["hold"].get(part), ADDR[part]
        if not h or addr not in self.gw.word_time["holding"]:
            return
        word = self.gw.words["holding"].get(addr)
        if h["next"] is not None and word == h["next"]:         # its confirmation was lost, or the gateway fell in the middle
            old = h["set"]
            self._unclear[part] = 0
            self._landed(part)
            if part == "limiter":
                self.limiter.done(t, old / 10, word / 10)
            self._event(t, "confirmed", f"Зміну автоматики H{addr} підтверджено повторним зчитуванням")
        elif word == h["set"]:
            if h["next"] is not None and abs(t - h["at"]) > self.LATE_S:         # it has never arrived
                h["next"] = None
                self._save()
            if h["next"] is None and word == h["usual"]:
                del self.st["hold"][part]
                self._save()
        else:                                                   # somebody's own choice: it is the usual value from now on
            del self.st["hold"][part]
            self._back[part] = (-1e9, 0)
            if part == "limiter" and self.cfg[part]["mode"] == "auto":
                self._advise(part)
                self._event(t, "manual", f"Потужність заряду змінили без автоматики ({num(word / 10)} кВт), тому вона не втручається. Далі лише поради")
            elif part == "limiter":
                self._event(t, "kept", f"Потужність заряду змінили без автоматики ({num(word / 10)} кВт), так і лишається")
            else:
                self._event(t, "kept", f"Рівень заряду змінили без автоматики ({word} %), так і лишається")
            self._save()

    def _night_over(self) -> bool:
        """The window this target was for has ended, and the next one is not being prepared yet."""
        until, now = self.st["hold"]["night"]["until"], self.inverter_now()
        if until and now < datetime.fromisoformat(until):
            return False
        schedule = self._night_schedule(now)
        return schedule is None or now < schedule[1][0] - LEAD or not self._charges_by_time()

    async def _give_back(self, t: float, part: str, stop: bool = False):
        h, addr = self.st["hold"].get(part), ADDR[part]
        if not h or addr not in self.gw.word_time["holding"]:
            return
        if self.gw.words["holding"][addr] == h["usual"]:        # it is there; only a late write of ours is still waited for
            return
        after, tries = self._back[part]
        if t < after and not stop:
            return
        revision, serial = self._revision[part], self.gw.cfg.inverter_serial
        why = control.blocked(self.gw.cfg, self.gw.map, addr)
        if why is None:
            if control.blocked_on(self.gw, addr):               # just connected: the inverter has not named itself yet
                return
            result, why = await self._send(t, part, h["usual"], "звичайне значення", back=True,
                                           guard=lambda: self._revision[part] == revision and self.gw.cfg.inverter_serial == serial)
            if result == "ok" or self._revision[part] != revision:
                return
        self._back[part] = t + min(3600, 60 * 2 ** tries), tries + 1
        log.warning("H%d is not given back (try %d): %s", addr, tries + 1, why or "not confirmed")
        if tries == 2:
            usual = f"потужність заряду {num(h['usual'] / 10)} кВт" if part == "limiter" else f"рівень заряду {h['usual']} %"
            self._event(t, "not_returned", f"Не вдається повернути звичайне значення: {usual}. Перевірте його в інверторі", {"urgent": True})

    async def close(self):
        """A clean stop, with the link still open and no more polling: nobody will look after the borrowed values now."""
        if not self.st["hold"]:
            return
        if not self.gw.link.connected:
            log.warning("no link to the dongle: usual values not given back before the stop")
            return
        t = self.gw.store.clock.now()
        try:
            async with asyncio.timeout(self.CLOSE_S):
                for part in list(self.st["hold"]):
                    addr = ADDR[part]
                    self.gw.words["holding"][addr] = (await self.gw.link.read("holding", addr, 1))[0]
                    self.gw.word_time["holding"][addr] = t
                    self._settle(t, part)
                    await self._give_back(t, part, stop=True)
                    if part == "night" and part not in self.st["hold"] and self.st["plan"] and self.cfg[part]["mode"] == "auto":
                        self.st["plan"]["done"] = False         # started again in the same night: the target is set once more
                        self._save()
        except Exception as e:                                  # it is remembered: the next start gives it back
            log.warning("usual values not given back before the stop: %s: %s", type(e).__name__, e)

    def _count(self, up: bool):
        self.st["writes"] += 1
        self.st["raises"] += up
        self._save()

    # ---- called by the gateway after every fast reading ---------------------------
    async def tick(self, t: float):
        try:
            if t < self._t:                        # the PC clock was set back
                d = self._t - t
                self.limiter.shift(d)
                self.retry_at, self.advised, self._hours_at = self.retry_at - d, self.advised - d, self._hours_at - d
                self._back = {p: (after - d, n) for p, (after, n) in self._back.items()}
            self._t = t
            if self._unsaved:
                self._save()
            for part in DEFAULTS:
                self._settle(t, part)
                if part in self.st["hold"] and (self.cfg[part]["mode"] != "auto" or control.blocked(self.gw.cfg, self.gw.map, ADDR[part])
                                                or part == "night" and self._night_over()):
                    await self._give_back(t, part)
            v = self.gw.map.decode("input", self.gw.words["input"])
            if t - self._hours_at >= 600 and (self._hours is None or self._hours.done()):
                self._hours_at, self._hours = t, asyncio.create_task(self._collect())
            if self.cfg["limiter"]["mode"] != "off":
                await self._limit(t, v)
            if self.cfg["night"]["mode"] != "off":
                await self._night(t)
        except asyncio.CancelledError:
            raise
        except Exception:                          # reading must go on whatever happens here
            log.exception("automation")

    async def _limit(self, t: float, v: dict):
        word = self.gw.words["holding"].get(POWER)
        if word is None or POWER not in self.gw.word_time["holding"]:      # only what was read since the start counts
            return
        auto = self.mode("limiter") == "auto"
        now = word / 10
        if now <= self.cfg["limiter"]["max_kw"]:
            self.advised_over = None
        limiter = self.limiter
        want = limiter.update(t, v, now, self.cfg["limiter"], self.gw.notifier.breaker_a if self.gw.notifier else None)
        if want is None or round(want * 10) == word:
            return
        if want > now and self.gw.power_stale(t):      # the phase load is not known now: never charge harder on old numbers
            return
        if not auto:
            # advice changes nothing on the grid, so only the first step of an episode makes sense.
            # A setting above the usual power is no event: said once, and it never holds back the advice about a weak grid
            if limiter.over:
                say, self.advised_over = self.advised_over != word, word
            else:
                say = want < now and t - self.advised > self.ADVICE_S
                self.advised = t if say else self.advised
            if say:
                self._event(t, "advice_power", f"Порада: зменшити заряд від мережі з {num(now)} до {num(want)} кВт ({self.limiter.why})")
            return
        if await self._write(t, POWER, round(want * 10), limiter.why, up=want > now) and self.limiter is limiter:
            limiter.done(t, now, want)

    def _night_schedule(self, now: datetime):
        words, seen = self.gw.words["holding"], self.gw.word_time["holding"]
        if any(a not in words or a not in seen for a in (NIGHT_START, NIGHT_END)):
            return None
        st = self.gw.map.decode("holding", {a: words[a] for a in (NIGHT_START, NIGHT_END)})
        win = window(st.get("h68_ac_charge_window_1_start"), st.get("h69_ac_charge_window_1_end"), now)
        if win is None:
            return None
        start, end = win
        key = f"{self.gw.cfg.inverter_serial}/{self.gw.profile}/{start.isoformat()}/{end.isoformat()}"
        # the type must still be the one the plan was made for
        kind = (*AC_TYPE, words.get(AC_TYPE[0], 0) & AC_TYPE[1])
        return key, win, (AC_ENABLE, kind, (NIGHT_START, 0xFFFF, words[NIGHT_START]), (NIGHT_END, 0xFFFF, words[NIGHT_END]))

    def _charges_by_time(self) -> bool:
        """Only then a target may be written. Advice and the look ahead do not need it: the page says what to switch on."""
        words, seen = self.gw.words["holding"], self.gw.word_time["holding"]
        if any(a not in words or a not in seen for a in (AC_ENABLE[0], AC_TYPE[0])):
            return False
        return words[AC_ENABLE[0]] & AC_ENABLE[1] == AC_ENABLE[2] and (words[AC_TYPE[0]] & AC_TYPE[1]) >> 1 in BY_WINDOW

    async def _night(self, t: float):
        cfg, words, now = self.cfg["night"], self.gw.words["holding"], self.inverter_now()
        if STOP_SOC not in words or STOP_SOC not in self.gw.word_time["holding"]:
            return
        schedule = self._night_schedule(now)
        if schedule is None:
            return
        key, win, preconditions = schedule
        if now < win[0] - LEAD:
            return
        plan = self.st["plan"]
        if not plan or plan["key"] != key:
            if self._sun is None or self._sun[0] != key:
                self._sun = key, asyncio.create_task(self.look_ahead(dict(cfg), t, now, win))
            if not self._sun[1].done():
                return                             # the forecast may take seconds; reading the inverter does not wait for it
            plan = self.st["plan"] = {"key": key, **(p := self._sun[1].result()), "about": self.about(p), "done": self.mode("night") != "auto"}
            self._save()
            if plan["done"]:
                self._event(t, "advice_night", f"Порада на ніч: заряджати від мережі до {plan['target']} % ({plan['about']})", {"target": plan["target"]})
        if plan["done"] or self.mode("night") != "auto" or not self._charges_by_time():
            return

        def plan_current() -> bool:
            now = self.inverter_now()
            return self._charges_by_time() and self._night_schedule(now) == schedule and now >= win[0] - LEAD

        if words[STOP_SOC] == plan["target"] or await self._write(t, STOP_SOC, plan["target"], "план на ніч", until=win[1].isoformat(),
                                                                 preconditions=preconditions, plan_current=plan_current):
            plan["done"] = True
            if "night" in self.st["hold"]:         # also when last night's target is already there
                self.st["hold"]["night"]["until"] = win[1].isoformat()
            self._save()

    async def _collect(self):
        try:
            await collect_hours(self.gw)
            await self._promise()
        except Exception as e:                    # also a database that is just being closed
            log.warning("hourly means: %s: %s", type(e).__name__, e)

    async def _promise(self):
        """Once an evening writes down what is forecast for tomorrow, so that it can be compared honestly later, also with other services."""
        now = self.inverter_now()
        day = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        if self.cfg["night"]["sun"] != "forecast" or not 18 <= now.hour < 21 or day in self.gw.store.promised(day):
            return
        f = await self.forecast()
        if f and f.get("tomorrow") is not None and not f["note"]:
            t = self.gw.store.clock.last or self.gw.store.clock.now()
            self.gw.store.promise(day, t, f["tomorrow"], f["range"])
            hours = {h for h, *_ in f["tomorrow_h"]}
            used = {m or "best_match": x["next"] for m, x in self._weather[2]["models"].items()}
            seen = {**used, **await solar.fetch_watched(round(self.cfg["night"]["lat"], 1), round(self.cfg["night"]["lon"], 1))}
            self.gw.store.watch(day, t, {m: {h: x for h, x in sun.items() if h in hours} for m, sun in seen.items()})

    @staticmethod
    def about(plan: dict) -> str:
        """The reason for the target, in words."""
        if plan["sun_kwh"] is None:
            return plan["note"]
        s = f"сонце дасть близько {num(plan['sun_kwh'])} кВт·год"
        if plan["range"]:
            s += f", імовірно від {num(plan['range'][0])} до {num(plan['range'][1])}"
        if plan["over_kwh"] is not None:
            s += f"; якщо зарядити до {plan['max_soc']} %, не вмістилося б {num(plan['over_kwh'])}" if plan["over_kwh"] >= 0.1 else "; усе вміститься"
        return s + (f"; {plan['note']}" if plan["note"] else "")

    async def preview(self) -> dict | None:
        """The same look ahead for the page, at any time of the day. Asks the weather service at most twice an hour."""
        t, now = self.gw.store.clock.last or self.gw.store.clock.now(), self.inverter_now()
        schedule = self._night_schedule(now)
        if schedule is None or self.cfg["night"]["mode"] == "off":
            return None
        key, win, _ = schedule
        revision = self._revision["night"]
        if self._seen is None or self._seen[1] != key or not 0 <= t - self._seen[0] < 1800:
            self._seen = t, key, asyncio.create_task(self.look_ahead(dict(self.cfg["night"]), t, now, win, tries=1))
        plan = await asyncio.shield(self._seen[2])
        if self._revision["night"] != revision or self._night_schedule(self.inverter_now()) != schedule:
            return None
        return {**plan, "about": self.about(plan), "promised": self.gw.store.promised((now - timedelta(days=8)).strftime("%Y-%m-%d"))}

    async def look_ahead(self, cfg: dict, t: float, now: datetime, win: tuple[datetime, datetime], tries: int = 3) -> dict:
        """What the day after the window brings and how full to charge before it. Never raises: without data the answer is the maximum."""
        plan = {"from": win[0].strftime("%H:%M"), "to": win[1].strftime("%H:%M"), "day": win[1].strftime("%Y-%m-%d"), "max_soc": int(cfg["max_soc"]),
                "target": int(cfg["max_soc"]), "sun_kwh": None, "range": None, "load_kwh": None, "over_kwh": None, "note": "", "checked": []}
        try:
            if cfg["sun"] == "none":
                return {**plan, "note": "сонце не враховується"}
            if self._hours and not self._hours.done():
                await asyncio.wait({self._hours}, timeout=300)       # the first start reads a month of history
            off = round((now - datetime.fromtimestamp(t, timezone.utc).replace(tzinfo=None)).total_seconds() / 900) * 900
            hours = {h: x for h, x in self.gw.store.hours(t - (solar.LEARN_DAYS + 1) * solar.DAY).items() if x}
            start = int((t + (win[0] - now).total_seconds()) // solar.HOUR * solar.HOUR)
            end = start + max(1, round((win[1] - win[0]).total_seconds() / solar.HOUR)) * solar.HOUR
            ahead = [start + i * solar.HOUR for i in range(24)]
            day = [h for h in range(int((end + off) // solar.DAY * solar.DAY - off) // solar.HOUR * solar.HOUR, ahead[-1] + 1, solar.HOUR)
                   if (h + off) // solar.DAY == (end + off) // solar.DAY]
            note, sun = "", None
            if cfg["sun"] == "forecast":
                sun, plan["checked"], note = await self._by_weather(cfg, t, hours, off, sorted({*ahead, *day}), tries)
            if sun is None:
                mean = solar.mean_day(hours, t)
                if mean is None:
                    return {**plan, "note": note or "історії сонця ще немає"}
                sun = {h: mean[h % solar.DAY // solar.HOUR] for h in {*ahead, *day}}
                note += (", " if note else "") + "узято середнє за останні 3 дні"
            plan["sun_kwh"], plan["note"] = round(sum(sun[h] for h in day) / 1000, 1), note
            if (r := solar.spread(plan["sun_kwh"], plan["checked"])) and not note:
                plan["range"] = list(r)
            load, kwh = solar.usual_load(hours, t, off), self._battery_kwh()
            if load is None or not kwh:
                plan["note"] = "ємність батареї невідома" if not kwh else "для споживання дому треба хоча б 3 дні історії"
                return plan
            floor = min(90, self.gw.words["holding"].get(105) or 20)
            course = [(sun[h], load[int((h + off) % solar.DAY // solar.HOUR)], h < end) for h in ahead]
            share = solar.battery_share(hours, floor)
            plan["load_kwh"] = round(sum(x[1] for x in course if not x[2]) / 1000, 1)
            plan["over_kwh"] = round(solar.wasted(cfg["max_soc"], course, kwh, share, floor), 1)
            plan["target"] = solar.night_target(cfg["min_soc"], cfg["max_soc"], course, kwh, share, floor)
            if plan["target"] == plan["max_soc"]:
                plan["over_kwh"] = 0.0
            return plan
        except Exception as e:
            log.warning("look ahead: %s: %s", type(e).__name__, e, exc_info=True)
            return {**plan, "target": int(cfg["max_soc"]), "note": "прогноз не вдалося порахувати"}

    async def _get_weather(self, cfg: dict, t: float, tries: int) -> dict | None:
        """The page, the look ahead and the night plan share one answer for half an hour."""
        key = cfg["lat"], cfg["lon"]
        async with self._asking:
            if self._weather and self._weather[1] == key and 0 <= t - self._weather[0] < 1800:
                return self._weather[2]
            for i in range(tries):
                try:
                    self._weather = t, key, await solar.fetch_weather(*key)
                    return self._weather[2]
                except Exception as e:
                    log.warning("weather forecast: %s: %s", type(e).__name__, e)
                    if i + 1 < tries:
                        await asyncio.sleep(self.RETRY_S)
        return None

    async def forecast(self) -> dict | None:
        """Today and tomorrow by the hour, for the main page. None until the owner has chosen the weather forecast and named the place."""
        cfg, t = dict(self.cfg["night"]), self.gw.store.clock.last or self.gw.store.clock.now()
        if cfg["sun"] != "forecast" or None in (cfg["lat"], cfg["lon"]):
            return None
        off = round((self.inverter_now() - datetime.fromtimestamp(t, timezone.utc).replace(tzinfo=None)).total_seconds() / 900) * 900
        first = int(((t + off) // solar.DAY * solar.DAY - off) // solar.HOUR * solar.HOUR)
        days = [[first + (d * 24 + h) * solar.HOUR for h in range(24)] for d in (0, 1)]
        hours = {h: x for h, x in self.gw.store.hours(t - (solar.LEARN_DAYS + 1) * solar.DAY).items() if x}
        sun, checked, note = await self._by_weather(cfg, t, hours, off, sum(days, []), 1)
        if sun is None:
            return {"note": note}
        left = sum(sun[h] * min(1.0, max(0.0, (h + solar.HOUR - t) / solar.HOUR)) for h in days[0]) / 1000
        tomorrow = round(sum(sun[h] for h in days[1]) / 1000, 1)
        today = self.inverter_now().strftime("%Y-%m-%d")
        return {"note": note, "left": round(left, 1), "promised": self.gw.store.promised(today).get(today), "tomorrow": tomorrow, "range": None if note else solar.spread(tomorrow, checked), "offset": off,
                "today_h": [[h, round(sun[h]), hours[h]["pv"] if h in hours else None] for h in days[0]],
                "tomorrow_h": [[h, round(sun[h]), None] for h in days[1]]}

    async def _by_weather(self, cfg: dict, t: float, hours: dict, off: float, ahead: list[int], tries: int) -> tuple[dict | None, list, str]:
        """(W of the sun by hour, or None; how past days came out; why it is missing or changed)."""
        w = await self._get_weather(cfg, t, tries)
        models = [m for m in w["models"].values() if all(h in m["next"] for h in ahead)] if w else []
        if not models:
            return None, [], "прогноз погоди недоступний"

        def count():
            sky = solar.mix(models)
            light = {h: solar.on_panels(x, h, cfg["lat"], cfg["lon"], cfg["tilt"]) for h, x in sky["past"].items() if h + solar.HOUR <= t}
            roof = solar.Roof.learn(light, hours, cfg["kwp"])
            return roof, solar.check(light, hours, cfg["kwp"], off) if roof else [], sky["next"]
        roof, checked, sky = await asyncio.to_thread(count)
        if roof is None:
            return None, [], "панелі ще мало працювали, щоб навчитися на них"
        last_h = int(t // solar.HOUR - 1) * solar.HOUR
        sun = {h: roof.watts(h, solar.on_panels(sky[h], h, cfg["lat"], cfg["lon"], cfg["tilt"])) for h in {*ahead, last_h} if h in sky}
        sun = solar.follow(sun, hours, t, roof.scale)
        last = checked[-1] if checked and t + off - checked[-1]["day"] < 3 * solar.DAY else None
        if last and last["said"] >= 2 and last["gave"] < 0.35 * last["said"] and any(w["snow"].get(h, 0) >= 0.01 for h in ahead):
            part = last["gave"] / last["said"]
            return {h: x * part for h, x in sun.items()}, checked, "панелі, схоже, під снігом"
        return sun, checked, ""


MODE_UK = {"off": "вимкнено", "advise": "лише поради", "auto": "автоматично"}
