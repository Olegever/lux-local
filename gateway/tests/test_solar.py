"""The solar forecast: geometry, learning from what the panels gave, and the room left in the battery. No network."""
import asyncio
import random
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestServer

from luxlocal import solar as s

T0 = 1798156800                        # 2026-12-25 00:00 UTC
LAT, LON = 50.5, 30.5


def sky(day: int, rnd=None) -> dict:
    """W/m2 on level ground: a winter day, clear or overcast."""
    top = (30, 60, 240, 45, 120, 200)[day % 6]
    return {T0 + day * s.DAY + h * s.HOUR: top * x for h, x in ((6, .15), (7, .45), (8, .8), (9, 1), (10, .95), (11, .7), (12, .35), (13, .1))}


def hour(pv=0.0, load=500, soc=60, export=0, chg=0, dis=0):
    return {"pv": pv, "load": load, "soc": soc, "export": export, "chg": chg, "dis": dis}


class Sun(unittest.TestCase):
    def test_height_at_noon(self):
        for day, top in ((-4, 0.277), (178, 0.890)):                   # 21 December: 16.1 degrees; 21 June: 62.9
            self.assertAlmostEqual(max(s.sun_position(T0 + day * s.DAY + m * 60, LAT, LON)[0] for m in range(1440)), top, delta=0.005)

    def test_slope_gains_in_winter_and_night_is_dark(self):
        noon = T0 + 9 * s.HOUR
        self.assertGreater(s.on_panels(240, noon, LAT, LON), 400)
        self.assertLess(s.on_panels(30, noon, LAT, LON), 32)            # overcast: no direction to gain from
        self.assertEqual(s.on_panels(0, T0, LAT, LON), 0)
        self.assertGreater(s.on_panels(240, noon, LAT, LON, 60), s.on_panels(240, noon, LAT, LON))       # a low sun likes steep panels
        self.assertAlmostEqual(s.on_panels(240, noon, LAT, LON, 0), 240, delta=1)

    def test_the_stamp_is_the_end_of_the_hour(self):
        a = {"hourly": {"time": [T0 + s.HOUR, T0 + 2 * s.HOUR], "x": [7, None]}}
        self.assertEqual(s.by_hour(a, "x"), {T0: 7.0})
        self.assertEqual(s.by_hour({"error": True}, "x"), {})


class Asking(unittest.TestCase):
    def test_requests(self):
        """What leaves the house: a rounded place and nothing about the home. One model failing leaves the other."""
        seen = []

        async def answer(req):
            seen.append(dict(req.query))
            if req.query.get("models"):
                return web.Response(status=400)
            k = req.query["hourly"].split(",")
            return web.json_response({"hourly": {"time": [T0 + s.HOUR], **{x: [5] for x in k}}})

        async def run():
            app = web.Application()
            app.router.add_get("/", answer)
            async with TestServer(app) as srv:
                with mock.patch.object(s, "FORECAST", str(srv.make_url("/"))), mock.patch.object(s, "PREVIOUS", str(srv.make_url("/"))):
                    return await s.fetch_weather(12.3456, -7.6543)
        w = asyncio.run(run())
        async def other():
            app = web.Application()
            app.router.add_get("/", answer)
            async with TestServer(app) as srv:
                u = str(srv.make_url("/"))
                with mock.patch.object(s, "WATCHED", {"a": u, "b": "http://127.0.0.1:1/"}):
                    return await s.fetch_watched(12.3456, -7.6543)
        self.assertEqual(asyncio.run(other()), {})                          # both fail: nothing breaks
        self.assertEqual(w, {"models": {"": {"next": {T0: 5.0}, "past": {T0: 5.0}}}, "snow": {T0: 5.0}})
        self.assertEqual({(q["latitude"], q["longitude"]) for q in seen}, {("12.3", "-7.7")})
        self.assertEqual({k for q in seen for k in q}, {"latitude", "longitude", "timeformat", "timezone", "past_days", "forecast_days", "hourly", "models"})


class Learning(unittest.TestCase):
    def data(self, days=18, shade=True, noise=0.0, full=()):
        """A roof of 6 kW per kW/m2 with a tree that takes the afternoon."""
        rnd, light, hours = random.Random(1), {T0 + h * s.HOUR: 0.0 for h in range(-2, days * 24)}, {}
        for d in range(days):
            k = 1 + rnd.uniform(-noise, noise)
            for t, g in sky(d).items():
                light[t] = s.on_panels(g, t, LAT, LON)
                pv = light[t] * 6 * (0.4 if shade and t % s.DAY >= 11 * s.HOUR else 1) * k
                hours[t] = hour(pv * 0.2, soc=100) if d in full else hour(pv)
        return light, hours

    def test_finds_the_roof_and_the_shade(self):
        light, hours = self.data()
        roof = s.Roof.learn(light, hours)
        for h, want in ((9, 6.0), (11, 2.4)):
            self.assertAlmostEqual(roof.watts(T0 + h * s.HOUR, 1.0), want, delta=0.9)

    def test_a_full_battery_teaches_nothing(self):
        light, hours = self.data(shade=False, full=(2, 5, 8))
        self.assertAlmostEqual(s.Roof.learn(light, hours).scale, 6, delta=0.01)
        self.assertEqual(len(s.check(light, hours, None, 7200)), 15)

    def test_mean_of_the_models(self):
        a, b = {"next": {T0: 100.0}, "past": {T0 - 3600 * i: 10.0 for i in range(20)}}, {"next": {T0: 200.0}, "past": {T0 - 3600 * i: 30.0 for i in range(20)}}
        young = {"next": {T0: 900.0}, "past": {T0: 900.0}}
        m = s.mix([a, b, young])                                            # too short a past: left out of both
        self.assertEqual((m["next"], set(m["past"].values()), len(m["past"])), ({T0: 150.0}, {20.0}, 20))
        self.assertEqual(s.mix([a]), a)
        self.assertEqual(s.mix([]), {"next": {}, "past": {}})

    def test_today_is_not_judged_before_it_ends(self):
        light, hours = self.data()
        noon = T0 + 17 * s.DAY + 10 * s.HOUR
        self.assertEqual(len(s.check({t: x for t, x in light.items() if t < noon}, hours, None, 7200)), 17)

    def test_too_little_history(self):
        light, hours = self.data(days=2)
        self.assertIsNone(s.Roof.learn(light, hours))
        self.assertAlmostEqual(s.Roof.learn({}, {}, kwp=8).scale, 6.4)

    def test_past_days_show_the_error(self):
        c = s.check(*self.data(noise=0.3), None, 7200)
        self.assertEqual(len(c), 18)
        lo, hi = s.spread(10, c)
        self.assertTrue(6 < lo < 10 < hi < 14, (lo, hi))
        few = s.spread(10, [{"day": 0, "said": 5, "gave": 5}] * 7)
        self.assertTrue(few[0] < 9 and few[1] > 11, few)                    # a lucky week does not promise a sure thing
        self.assertIsNone(s.spread(10, c[:2]))

    def test_full_battery_day_counts_only_when_it_gave_more(self):
        light, hours = self.data()
        d = 86400 * 5
        ts = [t for t in hours if T0 + d <= t < T0 + d + 86400]
        before = s.check(light, hours, None, 7200)
        for f, least in ((3.0, 1), (0.3, 0)):
            h = {t: {**x, **({"pv": x["pv"] * f, "soc": 100, "export": 0} if t in ts else {})} for t, x in hours.items()}
            c = s.check(light, h, None, 7200)
            self.assertEqual((sum("least" in x for x in c), len(c)), (least, len(before) - 1 + least))


class Today(unittest.TestCase):
    SUN = {T0 + h * 3600: 1000.0 for h in range(6, 16)}

    def go(self, pv, **kw):
        return s.follow(self.SUN, {T0 + 9 * 3600: hour(pv, **kw)}, T0 + 10 * 3600 + 600, 6)

    def test_follows_the_last_hour_and_fades(self):
        f = self.go(2180)                                                   # (2180 + 180) / (1000 + 180) = 2 times the forecast
        self.assertAlmostEqual(f[T0 + 10 * 3600], 1700)
        self.assertAlmostEqual(f[T0 + 11 * 3600], 1490)
        self.assertEqual(f[T0 + 9 * 3600], 1000)
        self.assertLess(self.go(100)[T0 + 10 * 3600], 1000)
        self.assertAlmostEqual(self.go(90000)[T0 + 10 * 3600], 1000 * (1 + 2 * 0.7))     # not without a limit

    def test_full_battery_says_nothing_about_the_sky(self):
        self.assertEqual(self.go(100, soc=100), self.SUN)
        self.assertGreater(self.go(2000, soc=100)[T0 + 10 * 3600], 1000)

    def test_without_the_last_hour(self):
        self.assertEqual(s.follow(self.SUN, {}, T0 + 10 * 3600, 6), self.SUN)


class Battery(unittest.TestCase):
    NIGHT = [(0, 500, True)] * 8

    def target(self, day, share=1.0, lo=30, hi=100):
        return s.night_target(lo, hi, self.NIGHT + day, 20, share, 20)

    def test_dark_day_full(self):
        self.assertEqual(self.target([(100, 500, False)] * 8), 100)

    def test_room_for_what_the_home_does_not_take(self):
        self.assertAlmostEqual(self.target([(2500, 500, False)] * 4), 62, delta=2)         # 8 kWh over in 20 kWh

    def test_the_morning_makes_room_by_itself(self):
        morning = [(0, 1000, False)] * 4
        self.assertAlmostEqual(self.target(morning + [(2500, 500, False)] * 4), 84, delta=2)
        self.assertAlmostEqual(self.target(morning + [(2500, 500, False)] * 4, share=0), 62, delta=2)    # the battery only waits

    def test_never_below_the_reserve(self):
        self.assertEqual(self.target([(9000, 500, False)] * 8, lo=55), 55)

    def test_habits_of_the_home(self):
        now = T0 + 5 * s.DAY
        hours = {T0 + h * s.HOUR: hour(load=2000 if (h + 2) % 24 == 18 else 300, dis=150) for h in range(5 * 24)}
        self.assertEqual(s.usual_load(hours, now, 7200)[18], 2000)
        self.assertIsNone(s.usual_load(dict(list(hours.items())[:48]), now, 7200))
        self.assertAlmostEqual(s.battery_share({t: h for t, h in hours.items() if h["load"] == 300}, 20), 0.5)
        self.assertEqual(s.battery_share({T0 + h * s.HOUR: hour() for h in range(48)}, 20), 0.0)       # it only waits for an outage
        self.assertEqual(s.battery_share({}, 20), 1.0)

    def test_battery_share_includes_hours_supplied_by_the_grid(self):
        hours = {h: hour(load=1000, soc=80, dis=1000 if h == 0 else 0) for h in range(24)}
        self.assertAlmostEqual(s.battery_share(hours, 20), 1 / 24)

    def test_battery_share_needs_evidence_the_battery_only_provides_backup(self):
        hours = {h: hour(load=1000, soc=80) for h in range(23)}
        hours[23] = hour(load=1000, soc=25)  # at the reserve, the battery cannot cover the load
        self.assertEqual(s.battery_share(hours, 20), 1.0)
        hours[23] = hour(load=1000, soc=80)
        self.assertEqual(s.battery_share(hours, 20), 0.0)


if __name__ == "__main__":
    unittest.main()
