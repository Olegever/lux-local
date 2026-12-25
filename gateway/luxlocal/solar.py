"""How much the panels will give tomorrow and how much room in the battery that needs.

The weather service only gives sunlight on level ground. What this roof makes of it (size, slope, direction, shade, losses) is
learned from the hours the panels have already worked: the forecast made a day ahead for each past hour is put beside what the
inverter measured. So the usual error of the forecast for this place is corrected too, and the owner has to enter only the place.

Times are epoch seconds of the start of an hour. Power averaged over an hour in W equals energy in Wh.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections import defaultdict

import aiohttp

log = logging.getLogger(__name__)
HOUR, DAY = 3600, 86400
LEARN_DAYS, LOAD_DAYS = 30, 14
TILT = 35                              # degrees, facing south, unless the owner says otherwise; the learned factor of each hour corrects it
EFF = 0.95                             # one way through the battery
FORECAST = "https://api.open-meteo.com/v1/forecast"
PREVIOUS = "https://previous-runs-api.open-meteo.com/v1/forecast"      # what the forecast said a day earlier


# ---- the sun ----------------------------------------------------------------------
def sun_position(t: float, lat: float, lon: float, tilt: float = TILT) -> tuple[float, float]:
    """(sine of the height, cosine of the angle to panels sloped to the south)."""
    d = t / DAY - 10957.5                                                   # days from 2000-01-01 12:00 UTC
    g = math.radians(357.529 + 0.98560028 * d)
    lam = math.radians(280.459 + 0.98564736 * d + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    ha = math.radians((280.46062 + 360.98564737 * d + lon) % 360) - ra
    phi = math.radians(lat)

    def height(p):                      # panels sloped to the south see the sun as level ground does further south
        return math.sin(p) * math.sin(dec) + math.cos(p) * math.cos(dec) * math.cos(ha)
    slope = math.radians(tilt if lat >= 0 else -tilt)
    return height(phi), height(phi - slope)


def on_panels(ghi: float, t: float, lat: float, lon: float, tilt: float | None = None) -> float:
    """W/m2 on the slope from W/m2 on level ground, averaged over the hour from t (Erbs' split into beam and diffuse)."""
    tilt = TILT if tilt is None else tilt
    pos = [sun_position(t + m * 60, lat, lon, tilt) for m in (5, 15, 25, 35, 45, 55)]
    level = sum(max(0.0, h) for h, _ in pos) / 6
    if ghi <= 0 or level < 0.01:
        return max(0.0, ghi)
    k = min(1.0, ghi / (1361 * level))
    part = 1 - 0.09 * k if k <= 0.22 else 0.165 if k > 0.8 else 0.9511 - 0.1604 * k + 4.388 * k ** 2 - 16.638 * k ** 3 + 12.336 * k ** 4
    slope = sum(max(0.0, c) for h, c in pos if h > 0) / 6
    beam = ghi * (1 - part) * min(4.0, slope / level)                       # near the horizon the ratio means nothing
    return beam + ghi * part * (1 + math.cos(math.radians(tilt))) / 2 + ghi * 0.2 * (1 - math.cos(math.radians(tilt))) / 2


# ---- the weather -------------------------------------------------------------------
def by_hour(answer: dict, name: str) -> dict[int, float]:
    """The service stamps the mean of an hour with its end."""
    h = answer.get("hourly") or {}
    return {int(t) - HOUR: float(x) for t, x in zip(h.get("time") or [], h.get(name) or []) if isinstance(x, (int, float))}


# The service's own choice for the place, the European global model and its machine-learning twin. Their mean was closer to eight
# months of satellite measurements at a place in Europe than any of them alone, in winter no worse than the best one.
MODELS = ("", "ecmwf_ifs025", "ecmwf_aifs025_single")


async def fetch_weather(lat: float, lon: float) -> dict:
    """{"models": {name: {"next": sunlight ahead, "past": as that model forecast it a day before}}, "snow": metres on the ground}, by hour.
    The place is rounded to 0.1 degree (about 10 km); nothing else is sent."""
    place = {"latitude": f"{lat:.1f}", "longitude": f"{lon:.1f}", "timeformat": "unixtime", "timezone": "GMT", "past_days": str(LEARN_DAYS)}

    async def get(s, url, model, **q):
        async with s.get(url, params={**place, **q, **({"models": model} if model else {})}) as r:
            r.raise_for_status()
            return await r.json()
    out = {"models": {}, "snow": {}}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        for model in MODELS:
            try:
                now = await get(s, FORECAST, model, hourly="shortwave_radiation" + ("" if model else ",snow_depth"), forecast_days="3")
                sun = by_hour(now, "shortwave_radiation")
                if not sun:
                    raise ValueError("no sunlight in the answer")
                if not model:
                    out["snow"] = by_hour(now, "snow_depth")
                try:
                    past = by_hour(await get(s, PREVIOUS, model, hourly="shortwave_radiation_previous_day1", forecast_days="1"), "shortwave_radiation_previous_day1")
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    past = {}
                out["models"][model] = {"next": sun, "past": {**sun, **past}}
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                log.warning("weather model %s left out: %s", model or "of the service's choice", type(e).__name__)
                if model == MODELS[-1] and not out["models"]:
                    raise
    return out


# Models that may deserve a place in the mean one day. Only written down each evening, never used for advice: their past forecasts are
# not archived anywhere or did not settle the question.
ENSEMBLE = "https://ensemble-api.open-meteo.com/v1/ensemble"
WATCHED = {"google_weathernext3_ensemble_mean": ENSEMBLE, "gem_global": FORECAST, "ukmo_global_deterministic_10km": FORECAST,
           "meteofrance_arpege_europe": FORECAST}


async def fetch_watched(lat: float, lon: float) -> dict[str, dict[int, float]]:
    """{model: W/m2 on level ground by hour}; a model that does not answer is missing. The place is rounded as in fetch_weather."""
    q = {"latitude": f"{lat:.1f}", "longitude": f"{lon:.1f}", "timeformat": "unixtime", "timezone": "GMT", "hourly": "shortwave_radiation", "forecast_days": "3"}
    out = {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        for model, url in WATCHED.items():
            try:
                async with s.get(url, params={**q, "models": model}) as r:
                    r.raise_for_status()
                    if sun := by_hour(await r.json(), "shortwave_radiation"):
                        out[model] = sun
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                log.info("weather model %s: %s", model, type(e).__name__)
    return out


# ---- what this roof makes of it --------------------------------------------------------
def free(h: dict) -> bool:
    """False when the panels could have given more: a full battery holds them back."""
    return h["soc"] < 97 or h["export"] > 100


class Roof:
    """kW per kW/m2 for the whole roof, and a factor for each hour of the day (UTC, so that summer time changes nothing)."""

    def __init__(self, scale: float, factor: dict[int, float]):
        self.scale, self.factor = scale, factor

    @classmethod
    def learn(cls, light: dict[int, float], hours: dict[int, dict], kwp: float | None = None) -> "Roof | None":
        """light: W/m2 on the assumed slope. None when there is too little to learn from and the size is not known."""
        a, m, days = defaultdict(float), defaultdict(float), set()
        for t, x in light.items():
            h = hours.get(t)
            if h and x > 5 and free(h):
                a[t % DAY // HOUR] += h["pv"]
                m[t % DAY // HOUR] += x
                days.add(t // DAY)
        prior = 2000.0 if kwp else 0.0                                # Wh/m2: a few winter days, half a summer one
        A, M = sum(a.values()), sum(m.values())
        if not kwp and (len(days) < 3 or M < 1000 or A <= 0):
            return None
        scale = (A + prior * (kwp or 0) * 0.8) / (M + prior)
        w = 0.5 * M / max(1, len(m))                                   # an hour seen rarely stays near the whole roof
        return cls(scale, {k: min(3.0, max(0.2, (a[k] + scale * w) / (scale * (m[k] + w)))) for k in m} if scale > 0 else {})

    def watts(self, t: int, light: float) -> float:
        return light * self.scale * self.factor.get(t % DAY // HOUR, 1.0)


def check(light: dict[int, float], hours: dict[int, dict], kwp: float | None, off: float) -> list[dict]:
    """Past days as they would have been forecast: each is predicted without having learned from it. off: local time minus UTC, s.
    "least": the battery was full, so the panels could have given even more than they did."""
    days = defaultdict(list)
    for t, x in light.items():
        if x > 5:
            days[int((t + off) // DAY)].append(t)
    out = []
    for d, ts in sorted(days.items()):
        if d * DAY - off < min(light) or (d + 1) * DAY - off > max(light) + HOUR or any(t not in hours for t in ts):
            continue                                                       # an unfinished day or a gap
        roof = Roof.learn({t: x for t, x in light.items() if t not in ts}, hours, kwp)
        if not roof:
            continue
        said, gave = (round(sum(x) / 1000, 1) for x in ((roof.watts(t, light[t]) for t in ts), (hours[t]["pv"] for t in ts)))
        if all(free(hours[t]) for t in ts):
            out.append({"day": d * DAY, "said": said, "gave": gave})
        elif gave > said:                            # held back and still more than forecast: a miss; otherwise nobody knows
            out.append({"day": d * DAY, "said": said, "gave": gave, "least": True})
    return out


def mix(models: list[dict]) -> dict:
    """The mean of the weather models, {"next", "past"}. A model with much less of a past than the others is left out: the roof
    must be learned from the same mix that is then used for the days ahead."""
    full = max((len(m["past"]) for m in models), default=0)
    models = [m for m in models if len(m["past"]) >= 0.9 * full]
    return {k: {t: sum(m[k][t] for m in models) / len(models) for t in models[0][k] if all(t in m[k] for m in models)} if models else {}
            for k in ("next", "past")}


# What came of a day-ahead forecast, as a part of it: ten equal steps from the worst day to the best, 125 days of satellite
# measurements at a place in Europe. Few days of one's own say little about the rare misses, and these fill in.
USUAL = (0.4, 0.75, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15, 1.3, 1.9)


def spread(kwh: float, checked: list[dict]) -> tuple[float, float] | None:
    """Where the real number will be about four times out of five, by how past days turned out here and elsewhere."""
    if len(checked) < 3:
        return None
    r = sorted([(c["gave"] + 0.5) / (c["said"] + 0.5) for c in checked] + list(USUAL))

    def part(p):
        x = p * (len(r) + 1) - 1
        i = min(len(r) - 2, max(0, int(x)))
        return r[i] + (x - i) * (r[i + 1] - r[i])
    return round(max(0.0, (kwh + 0.5) * min(1, part(0.1)) - 0.5), 1), round((kwh + 0.5) * max(1, part(0.9)) - 0.5, 1)


def follow(sun: dict[int, float], hours: dict[int, dict], t: float, scale: float) -> dict[int, float]:
    """The forecast (W by hour) corrected by the last full hour: a sky clearer or darker than forecast stays so for a while.
    The correction fades by 0.7 an hour. On 125 days of satellite measurements this took about a fifth off the error of the rest of the
    day in November and December and a tenth from May to October."""
    last = int(t // HOUR - 1) * HOUR
    h, said = hours.get(last), sun.get(last)
    if not h or said is None or (not free(h) and h["pv"] < said):          # a full battery held the panels back
        return sun
    calm = 60 * scale                                                       # W: near sunrise a ratio means little
    more = min(3.0, max(1 / 3, (h["pv"] + calm) / (said + calm))) - 1
    return {k: x * (1 + more * 0.7 ** ((k - last) / HOUR)) if last < k < last + DAY / 2 else x for k, x in sun.items()}


# ---- the home ---------------------------------------------------------------------
def usual_load(hours: dict[int, dict], now: float, off: float) -> dict[int, float] | None:
    """Mean W by hour of the local day over the last two weeks; None without three days of history."""
    got = defaultdict(list)
    for t, h in hours.items():
        if now - LOAD_DAYS * DAY <= t < now:
            got[int((t + off) % DAY // HOUR)].append(h["load"])
    if len(got) < 24 or sum(map(len, got.values())) < 3 * 24:
        return None
    return {k: sum(x) / len(x) for k, x in got.items()}


def battery_share(hours: dict[int, dict], floor: float) -> float:
    """What part of the need that the sun does not cover comes from the battery while the grid is there; the rest is the grid's."""
    need = got = 0.0
    for h in hours.values():
        lack = h["load"] - h["pv"]
        if lack > 50 and h["soc"] > floor + 5 and h["chg"] < 50 and h["dis"] > 0:
            need, got = need + lack, got + min(lack, h["dis"])
    idle = sum(h["load"] > h["pv"] + 50 and h["soc"] > floor + 5 and h["chg"] < 50 and not h["dis"] for h in hours.values())
    if need <= 0:
        return 0.0 if idle >= 24 else 1.0
    return got / need


def mean_day(hours: dict[int, dict], now: float, days: int = 3) -> dict[int, float] | None:
    """W of the sun by hour of the day (UTC), mean of the last days: for those who do not want to ask a weather service."""
    got = defaultdict(list)
    for t, h in hours.items():
        if now - days * DAY <= t < now:
            got[t % DAY // HOUR].append(h["pv"])
    return {k: sum(x) / len(x) for k, x in got.items()} if len(got) == 24 else None


# ---- the battery --------------------------------------------------------------------
def wasted(soc: float, plan: list[tuple[float, float, bool]], kwh: float, share: float, floor: float) -> float:
    """kWh of sun that find no room if the grid charges the battery to soc. plan: (sun W, load W, inside the charging window)."""
    cap, e, lost = kwh * 1000, soc / 100 * kwh * 1000, 0.0
    bottom = floor / 100 * cap
    for pv, load, inside in plan:
        net = pv - load
        if net > 0:
            e += net * EFF
            lost += max(0.0, e - cap)
            e = min(e, cap)
        elif not inside:                                               # in the window the grid carries the home
            e = max(min(e, bottom), e + net * share / EFF)
    return lost / EFF / 1000


def night_target(lo: int, hi: int, plan: list[tuple[float, float, bool]], kwh: float, share: float, floor: float) -> int:
    """The highest charge that still leaves room for all the sun of the day, within the owner's limits."""
    for soc in range(int(hi), int(lo), -1):
        if wasted(soc, plan, kwh, share, floor) <= 0.01 * kwh:
            return soc
    return int(lo)
