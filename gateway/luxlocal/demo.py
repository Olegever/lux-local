"""An invented home with an inverter, so that the gateway and the dashboard run without a dongle.

DemoInverter is the model: sun, loads, a grid with outages, a battery, energy counters and holding registers. It speaks
raw register words, so everything above the link works exactly as with a real device. A write to a holding register is
kept and, for the registers in EFFECTIVE, changes what the inverter does. DemoLink puts the model in the place of
DongleLink. fill_history() writes the days before the start, so the charts are not empty.

Every number here is made up. Nothing is taken from a real installation.
"""
from __future__ import annotations

import asyncio
import math
import random
import time
import zlib
from functools import lru_cache

from . import events
from .link import LinkError
from .regmap import default_map

SERIAL = "DEMO000001"
RATED_W = 15000
PV_WP = (4200, 3400)                  # two strings, south and west; the third input is empty
MODULES, MODULE_AH, CELLS = 3, 100, 16
CAPACITY_AH = MODULES * MODULE_AH
CAPACITY_WH = CAPACITY_AH * CELLS * 3.2
PV_EFF, BAT_EFF = 0.97, 0.95
GRID_OHM = 0.45                       # of the line to the house: the voltage sags with the power drawn from the grid
BMS_MAX_A = 200
MAX_STEP_S = 60.0
HISTORY_DAYS = 8                      # the longest range of the charts is a week

# Holding registers the model obeys. The others are stored and read back, and change nothing.
# H21 is obeyed too (bit 7: charge from the grid, bit 15: export), but control.py refuses to write it as a whole.
EFFECTIVE = (64, 65, 66, 67, 68, 69, 70, 71, 72, 73, 101, 102, 103, 105, 125, 168, 227)


def hm(hour: int, minute: int = 0) -> int:
    """A time of day as the inverter keeps it: the hour in the low byte, the minute in the high one."""
    return hour | minute << 8


def ascii_words(text: str) -> list[int]:
    b = text.encode("ascii")
    return [int.from_bytes(b[i:i + 2], "little") for i in range(0, len(b), 2)]


def default_holding() -> dict[int, int]:
    h = dict.fromkeys(range(367), 0)
    h.update({2 + i: w for i, w in enumerate(ascii_words(SERIAL))})
    h.update({
        7: ascii_words("DE")[0], 8: ascii_words("MO")[0], 9: 0x0101, 10: 0x0101, 15: 1, 20: 4,
        21: 1 << 0 | 1 << 7 | 1 << 8 | 1 << 9 | 1 << 15,           # EPS, charge from the grid, seamless, on, export
        22: 1400, 23: 60, 24: 60, 25: 1950, 26: 2530, 27: 4900, 28: 5100,
        60: 100, 62: 1000, 63: 1000,
        64: 100, 65: 100, 66: 30, 67: 80, 68: hm(23), 69: hm(6),    # night charge at 3 kW up to 80 %
        74: 50, 75: 100, 82: 50, 83: 20, 90: 230, 91: 50, 99: 560, 100: 480, 101: 140, 102: 140, 103: 100,
        105: 20, 116: 50, 118: 480, 120: 1 << 1 | 1 << 4, 124: 5150, 125: 10, 144: 540, 147: CAPACITY_AH, 148: 512,
        158: 500, 159: 560, 160: 40, 162: 480, 163: 500, 164: 15, 165: 25, 166: 490, 167: 15, 168: 100, 169: 480,
        176: 150, 177: 50, 194: 500, 195: 560, 196: 30, 197: 90, 198: 60, 201: 560, 202: 480, 205: 3, 206: 100,
        207: 50, 208: 520, 227: 100, 228: 565, 253: 5, 254: 20, 260: 560, 261: 15})
    return h


# ---- the invented home: functions of time alone, so the same moment always looks the same ----
def _hash(name: str, slot: int) -> float:
    return zlib.crc32(f"{name}:{slot}".encode()) / 0xFFFFFFFF


def wave(name: str, t: float, period: float) -> float:
    """Smooth noise, 0..1."""
    slot, part = divmod(t / period, 1)
    part = part * part * (3 - 2 * part)
    return _hash(name, int(slot)) * (1 - part) + _hash(name, int(slot) + 1) * part


@lru_cache(maxsize=16)
def day_plan(year: int, yday: int) -> dict:
    """What the grid and the sky do on this day. Hours are local."""
    n = year * 366 + yday
    rnd = random.Random(n)
    plan = {"sky": rnd.uniform(0.6, 1.0), "outage": None, "low": None, "phase": None, "washing": n % 2 == 0}
    if n % 3 != 1:
        start = rnd.uniform(9, 20)
        plan["outage"] = (start, start + rnd.uniform(0.7, 2.5))
    else:
        start = rnd.uniform(18, 21)
        plan["low"] = (start, start + rnd.uniform(0.05, 0.1))       # one phase sags for a few minutes
    if n % 5 == 2:
        start = rnd.uniform(6.8, 8)
        plan["phase"] = (start, start + rnd.uniform(0.2, 0.5))      # one phase disappears
    return plan


def local(t: float) -> tuple[time.struct_time, float]:
    lt = time.localtime(t)
    return lt, lt.tm_hour + lt.tm_min / 60 + lt.tm_sec / 3600


def sun(t: float, lt, hour: float) -> list[float]:
    """Watts the two strings could give."""
    sky = day_plan(lt.tm_year, lt.tm_yday)["sky"] * (0.75 + 0.25 * wave("cloud", t, 1100)) * (0.94 + 0.06 * wave("haze", t, 130))
    out = []
    for wp, shift in zip(PV_WP, (0, 1.2)):
        x = (hour - 6.3 - shift) / 12.4
        out.append(wp * 0.9 * sky * math.sin(math.pi * x) ** 1.4 if 0 < x < 1 else 0.0)
    return out


def loads(t: float, lt, hour: float) -> tuple[list[float], list[float]]:
    """Watts per phase: on the backup output, and on the grid side, which an outage switches off."""
    evening = max(0.0, 1 - abs(hour - 20.5) / 3.5)
    fridge = 95 if t % 2700 < 1000 else 0
    pump = 620 if t % 5400 < 420 and 6 < hour < 23 else 0
    meal = 7 <= hour < 8.5 or 12.5 <= hour < 13.5 or 18 <= hour < 20
    kettle = 1750 if meal and _hash("kettle", int(t // 300)) < 0.22 else 0
    eps = [130 + fridge + 260 * evening + 40 * wave("r", t, 300),
           90 + kettle + 190 * evening + 50 * wave("s", t, 420),
           70 + pump + 90 * evening + 30 * wave("t", t, 360)]
    boiler = 1900 if 5.5 <= hour < 6.5 or 14 <= hour < 15.2 else 0
    oven = 2100 if 18.5 <= hour < 19.4 and t % 600 < 380 else 0
    washing = (1900 if hour < 11 else 280) if day_plan(lt.tm_year, lt.tm_yday)["washing"] and 10.6 <= hour < 12 else 0
    climate = 250 + 650 * wave("climate", t, 2400)
    return eps, [boiler + 15, oven + 25, washing + climate]


def grid(t: float, lt, hour: float) -> list[float]:
    """Volts on the three phases before any load of the house."""
    plan = day_plan(lt.tm_year, lt.tm_yday)

    def during(k):
        return plan[k] and plan[k][0] <= hour < plan[k][1]
    if during("outage"):
        return [0.0, 0.0, 0.0]
    evening = max(0.0, 1 - abs(hour - 20) / 4)
    v = [base - drop * evening + 5 * wave(p, t, 900) + 1.5 * wave(p + "2", t, 60)
         for p, base, drop in (("gr", 228, 5), ("gs", 225, 11), ("gt", 230, 4))]
    if during("low"):
        v[1] = 184 + 3 * wave("low", t, 60)
    if during("phase"):
        v[2] = 0.0
    return v


def cell_v(soc: float) -> float:
    """Resting voltage of an LFP cell."""
    pts = ((0, 2.95), (5, 3.12), (10, 3.2), (20, 3.25), (50, 3.29), (90, 3.33), (97, 3.36), (100, 3.45))
    for (a, x), (b, y) in zip(pts, pts[1:]):
        if soc <= b:
            return x + (y - x) * (soc - a) / (b - a)
    return pts[-1][1]


class DemoInverter:
    """Time moves only in advance(t), so tests and the history run as fast as they are computed.

    grid_v: set it to three voltages to take the grid into your own hands (an outage, a sag); None = the invented grid.
    """

    def __init__(self, t: float, soc: float = 55.0):
        self.t = t
        self.soc = soc
        self.holding = default_holding()
        self.grid_v: list[float] | None = None
        self.on_grid = True
        self.map = default_map()
        self._grid_ok_since = t
        self._ac_charging = False
        self._may_discharge = True
        self._eps_dead = False
        self._day = None
        self._run_s = 3.1e7
        self.total = {"pv1": 5210.0, "pv2": 4080.0, "pv3": 0.0, "inv": 7900.0, "acchg": 1460.0, "chg": 5120.0, "dischg": 4730.0,
                      "eps_r": 1480.0, "eps_s": 1390.0, "eps_t": 990.0, "export": 2350.0, "import": 3280.0, "load": 9150.0}
        self.today = dict.fromkeys(self.total, 0.0)
        self.input = dict.fromkeys([*range(233), *range(5000, 5127)], 0)
        self._step(0.0)

    # ---- time ------------------------------------------------------------------
    def advance(self, t: float):
        if t < self.t:                       # the clock of the PC was set back
            self._grid_ok_since = min(self._grid_ok_since, t)
            self.t = t
        while self.t < t:
            dt = min(MAX_STEP_S, t - self.t)
            self.t += dt
            self._step(dt)

    def write(self, addr: int, value: int):
        if addr not in self.holding or not 0 <= value <= 0xFFFF:
            raise LinkError(f"demo inverter: H{addr} = {value} not accepted")
        self.holding[addr] = value

    def holding_word(self, addr: int) -> int:
        lt = time.localtime(self.t)
        clock = {12: lt.tm_year - 2000 | lt.tm_mon << 8, 13: lt.tm_mday | lt.tm_hour << 8, 14: lt.tm_min | min(lt.tm_sec, 59) << 8}
        return clock[addr] if addr in clock else self.holding[addr]

    # ---- the model ---------------------------------------------------------------
    def _in_charge_window(self, lt) -> bool:
        now = lt.tm_hour * 60 + lt.tm_min
        for a in (68, 70, 72):
            start, end = ((w & 0xFF) * 60 + (w >> 8) for w in (self.holding[a], self.holding[a + 1]))
            if start <= now < end or (start > end and (now >= start or now < end)):
                return True
        return False

    def _flows(self, lt, pv_max: float, eps: list[float], side: list[float], bat_v: float) -> dict:
        """Watts everywhere for this moment, with the grid or without it."""
        h, soc = self.holding, self.soc
        chg_max = min(h[64] * 100, h[101] * bat_v, BMS_MAX_A * bat_v, RATED_W) if soc < min(h[227], 100) else 0.0
        chg_max *= min(1.0, max(0.08, (100 - soc) / 6))              # the last percents go slowly
        dis_max = min(h[65] * 100, h[102] * bat_v, BMS_MAX_A * bat_v, RATED_W)
        load = [a + b for a, b in zip(eps, side)] if self.on_grid else list(eps)
        need, sun_ac = sum(load), pv_max * PV_EFF
        chg = dis = rect = export = 0.0
        if sun_ac >= need:
            spare = (sun_ac - need) / PV_EFF
            chg = min(spare, chg_max)
            if self.on_grid and h[21] >> 15 & 1:
                export = min((spare - chg) * PV_EFF, RATED_W * min(h[103], 100) / 100)
        pv = min(pv_max, (need + export) / PV_EFF + chg)              # what nobody takes, the panels do not give
        short = max(0.0, need - sun_ac)

        window = self.on_grid and h[21] >> 7 & 1 and self._in_charge_window(lt)
        self._ac_charging = bool(window and soc < h[67] - (0 if self._ac_charging else 3))
        if self._ac_charging:
            rect = max(0.0, min(h[66] * 100, h[168] * bat_v, (chg_max - chg) / BAT_EFF))
            chg += rect * BAT_EFF
        elif not self.on_grid:
            dis = min(short / BAT_EFF, dis_max)
        elif not window:                                              # in the charge window the battery is kept for later
            self._may_discharge = soc > h[105] + (0 if self._may_discharge else 5)
            if self._may_discharge:
                dis = min(short / BAT_EFF, dis_max)
        inv = min(sun_ac, need + export) + dis * BAT_EFF
        share = [x / need if need else 1 / 3 for x in load]
        return {"load": load, "pv": pv, "chg": chg, "dis": dis, "rect": [rect / 3] * 3,
                "inv": [(inv - export) * s + export / 3 for s in share]}

    def _step(self, dt: float):
        lt, hour = local(self.t)
        if self._day != (lt.tm_year, lt.tm_yday):
            self._day = (lt.tm_year, lt.tm_yday)
            self.today = dict.fromkeys(self.total, 0.0)
        strings, (eps, side) = sun(self.t, lt, hour), loads(self.t, lt, hour)
        open_v = [float(x) for x in self.grid_v] if self.grid_v is not None else grid(self.t, lt, hour)
        low, high = self.holding[25] / 10, self.holding[26] / 10
        bat_v = cell_v(self.soc) * CELLS

        if not all(low <= v <= high for v in open_v):
            self._grid_ok_since = None
            self.on_grid = False
        elif self._grid_ok_since is None:
            self._grid_ok_since = self.t
        if not self.on_grid and self._grid_ok_since is not None and self.t - self._grid_ok_since >= self.holding[24]:
            self.on_grid = True
        volts = open_v
        for _ in range(2):                                            # the second pass: the load itself pulled the grid too low
            self._eps_dead = not self.on_grid and self.soc <= self.holding[125] + (3 if self._eps_dead else 0)
            f = self._flows(lt, sum(strings), [0.0] * 3 if self._eps_dead else eps, side, bat_v)
            if not self.on_grid:
                break
            net = [a + r - i for a, r, i in zip(f["load"], f["rect"], f["inv"])]
            volts = [v - GRID_OHM * w / v for v, w in zip(open_v, net)]
            if all(low <= v <= high for v in volts):
                break
            self.on_grid, self._grid_ok_since, volts = False, None, open_v
        self._account(f, strings, eps, dt)
        self._publish(f, strings, eps, volts, hour)

    def _account(self, f: dict, strings, eps, dt: float):
        self.soc = min(100.0, max(0.0, self.soc + (f["chg"] - f["dis"]) * dt / 3600 / CAPACITY_WH * 100))
        self._run_s += dt
        part = f["pv"] / (sum(strings) or 1)
        net = [a + r - i for a, r, i in zip(f["load"], f["rect"], f["inv"])] if self.on_grid else [0.0] * 3
        power = {"pv1": strings[0] * part, "pv2": strings[1] * part, "pv3": 0.0, "inv": sum(f["inv"]), "acchg": sum(f["rect"]),
                 "chg": f["chg"], "dischg": f["dis"], "export": sum(max(0.0, -x) for x in net),
                 "import": sum(max(0.0, x) for x in net), "load": sum(f["load"]),
                 **{"eps_" + p: 0.0 if self._eps_dead else w for p, w in zip("rst", eps)}}
        for k, w in power.items():
            self.today[k] += w * dt / 3.6e6
            self.total[k] += w * dt / 3.6e6

    def _mode(self, f: dict) -> int:
        pv, chg, dis = f["pv"] > 20, f["chg"] > 20, f["dis"] > 20
        if not self.on_grid:
            return 0 if self._eps_dead else 192 if pv and dis else 136 if pv and chg else 128 if pv else 64
        if self._ac_charging:
            return 40 if pv else 32
        if pv:
            return 20 if dis else 12 if chg else 4
        return 16 if dis else 0

    # ---- registers -----------------------------------------------------------------
    def _set(self, key: str, value: float):
        f = self.map[key]
        raw = max(0, round(value / f.scale)) if f.kind != "s16" else round(value / f.scale) & 0xFFFF
        self.input[f.addr] = raw & 0xFFFF
        if f.kind == "u32":
            self.input[f.addr + 1] = raw >> 16

    def _publish(self, f: dict, strings, eps, volts, hour: float):
        put, w = self._set, self.input
        on, phases = self.on_grid, "rst"
        grid_alive = any(v > 50 for v in volts)
        amps = (f["chg"] - f["dis"]) / (cell_v(self.soc) * CELLS)
        cell = cell_v(self.soc) + amps * 0.0002
        bat_v, soc = cell * CELLS, round(self.soc)
        put("mode", self._mode(f))
        part = f["pv"] / (sum(strings) or 1)
        for i, (p, wp) in enumerate(zip(strings, PV_WP), 1):
            put(f"pv{i}_w", p * part)
            put(f"pv{i}_v", 0 if p < 5 else 330 + 60 * (1 - p / wp))
        put("bat_v", bat_v)
        w[5] = soc | 99 << 8
        put("bat_charge_w", f["chg"]); put("bat_discharge_w", f["dis"])
        put("grid_hz", 49.96 + 0.08 * wave("hz", self.t, 240) if grid_alive else 0)
        put("eps_hz", 0 if self._eps_dead else 50)
        load = [round(x) for x in f["load"]]
        w[19] = w[192] = w[205] = 1000
        for i, p in enumerate(phases):
            put("grid_v_" + p, volts[i])
            eps_v = 0 if self._eps_dead else volts[i] if on else 230
            eps_w = 0 if self._eps_dead else eps[i]
            put("eps_v_" + p, eps_v); put("eps_w_" + p, eps_w)
            # The dashboard adds these four up to the load of a phase, so they are rounded together.
            # Without grid the real inverter shows them all as 0.
            inv, rect = (round(f["inv"][i]), round(f["rect"][i])) if on else (0, 0)
            net = load[i] + rect - inv if on else 0
            put("inv_w_" + p, inv); put("rect_w_" + p, rect)
            put("import_w_" + p, max(0, net)); put("export_w_" + p, max(0, -net))
            w[(25, 131, 132)[i]] = round(eps_w * 1.05)
            w[(18, 190, 191)[i]] = round(max(inv, rect) / (volts[i] or 230) * 100)
            w[(114, 208, 209)[i]] = load[i] if on else 0
        put("load_w", sum(load))
        for store, suffix in ((self.today, "day"), (self.total, "total")):
            for k in ("pv1", "pv2", "pv3", "inv", "acchg", "chg", "dischg", "export", "import", "load"):
                put(f"e_{k}_{suffix}", store[k])
            put("e_eps_" + suffix, store["eps_r"])
        put("i133_eps_energy_today_phase_s", self.today["eps_s"]); put("i134_eps_energy_today_phase_t", self.today["eps_t"])
        put("i135_eps_energy_total_phase_s", self.total["eps_s"]); put("i137_eps_energy_total_phase_t", self.total["eps_t"])
        w[38], w[39], w[120] = 3800, round(bat_v * 80), 1900
        w[60] = w[61] = w[62] = 0
        w[63] = 0 if on else 0b10 if grid_alive else 0b01             # W017 grid out of limits, W016 no grid
        heat = (sum(f["inv"]) + f["chg"] + f["dis"]) / 1000
        room = 21 + 3 * math.sin(math.pi * (hour - 9) / 12)
        w[64], w[65], w[66], w[67] = (round(x) for x in (room + 9 + heat, room + 7 + 1.6 * heat, room + 6 + 1.5 * heat, room + 2))
        w[108] = round(room * 10)
        put("run_time", self._run_s)
        # the battery as its BMS reports it
        full, empty = self.soc >= min(100, self.holding[227]), self.soc <= 5
        w[81] = w[111] = 0 if full else BMS_MAX_A * 10
        w[82] = w[112] = 0 if empty else BMS_MAX_A * 10
        w[83], w[84], w[90], w[95], w[96], w[97] = 560, 480, (not empty) << 6 | (not full) << 7, 2 if full else 3, MODULES, CAPACITY_AH
        w[98] = round(amps * 10) & 0xFFFF
        spread = 0.004 + 0.012 * max(0.0, (self.soc - 92) / 8)
        warm = room + abs(amps) * 0.03
        w[101], w[102], w[103], w[104] = round((cell + spread / 2) * 1000), round((cell - spread / 2) * 1000), round((warm + 1.4) * 10), round(warm * 10)
        w[106], w[107], w[113] = 212, round(bat_v * 10), 3 | 1 << 2 | 1 << 8
        for i, x in enumerate(ascii_words(SERIAL)):
            w[115 + i] = x
        for m in range(MODULES):
            a, k = 5002 + 30 * m, (1.0, 1.03, 0.97)[m]
            w[a] = 1
            w[a + 1], w[a + 2], w[a + 3], w[a + 4], w[a + 5] = MODULE_AH, 560, w[81] // MODULES, w[82] // MODULES, 480
            w[a + 6], w[a + 7] = round(bat_v * 100) + m, round(amps * k / MODULES * 10) & 0xFFFF
            w[a + 8], w[a + 9] = max(0, min(100, soc + (0, 1, -1)[m] * (3 < soc < 97))) | 99 << 8, 212 - 3 * m
            w[a + 10], w[a + 11] = round((warm + 1.4 - 0.3 * m) * 10), round((warm + 0.3 * (2 - m)) * 10)
            w[a + 12], w[a + 13] = w[101] - m, w[102] + (2 - m) // 2
            w[a + 14], w[a + 15], w[a + 16] = 4 + m | 11 << 8, 7 + m | 14 << 8, 0x0105
            for i, x in enumerate(ascii_words(f"DEMOBAT{m + 1:03d}")):
                w[a + 17 + i] = x


class DemoLink:
    """Stands where DongleLink stands: the same calls, answered by the model in memory."""

    demo = True

    def __init__(self, inverter: DemoInverter, clock=time.time):
        self.inverter, self.clock = inverter, clock
        self.connected = False

    async def connect(self):
        self.connected = True

    async def close(self):
        self.connected = False

    async def _reach(self):
        if not self.connected:
            raise LinkError("not connected")
        await asyncio.sleep(0.02)
        self.inverter.advance(self.clock())

    async def read(self, space: str, addr: int, count: int) -> list[int]:
        await self._reach()
        inv = self.inverter
        try:
            return [inv.input[a] if space == "input" else inv.holding_word(a) for a in range(addr, addr + count)]
        except KeyError:
            raise LinkError(f"no data for {space}{addr}+{count}") from None

    async def write_single(self, addr: int, value: int) -> None:
        await self._reach()
        self.inverter.write(addr, value)


def configure(cfg):
    """Settings of a demo run: nothing of the real dongle, and writes allowed, since they only reach the model."""
    cfg.dongle_host = cfg.dongle_serial = ""
    cfg.inverter_serial, cfg.model = SERIAL, "auto"
    cfg.writes_enabled, cfg.write_model = True, default_map().model
    # the names are the groups of the settings page; "charge_first" and "forced_discharge" are kept but not obeyed
    cfg.write_allow = [*EFFECTIVE, "ac_charge", "limits", "charge_first", "forced_discharge"]
    return cfg


def fill_history(store, cfg, now: float, days: float = HISTORY_DAYS, step: float = MAX_STEP_S) -> DemoInverter:
    """Runs the model over the last days into an empty store. Returns it at the moment `now`, ready to go on live."""
    inv = DemoInverter(now - days * 86400)
    m = inv.map
    keys = {"mode", "soc", "bms_fault", "bms_warning", "grid_hz", *(f"{x}_v_{p}" for x in ("grid", "eps") for p in "rst")}
    fields = [f for f in m.space("input") if f.key in keys]
    clock = {a for f in m.space("holding") if f.group == "clock" for a in f.addresses}
    lim = events.limits(m.decode("holding", inv.holding))
    blocks = cfg.input_blocks + cfg.module_blocks
    prev, alarms = None, []
    store.update_settings(inv.t, {a: v for a, v in inv.holding.items() if a not in clock})
    while inv.t < now:
        store.add_frames(inv.t, "input", {a: [inv.input[x] for x in range(a, a + n)] for a, n in blocks})
        cur, active = {f.key: f.decode(inv.input) for f in fields}, m.alarms(inv.input)
        for ev in events.detect(m, prev, cur, {a["code"] for a in alarms}, active, lim):
            store.add_event(inv.t, *ev)
        prev, alarms = cur, active
        inv.advance(min(now, inv.t + step))
    return inv
