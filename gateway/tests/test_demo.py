"""The invented inverter: it must behave like one, answer in the same register words, and never look like a real home."""
import asyncio, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import TestClient, TestServer

from luxlocal import control, demo
from luxlocal.auth import COOKIE, DemoAuth
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.notify import Notifier
from luxlocal.server import make_app
from luxlocal.store import Store

GOOD = [230.0, 230.0, 230.0]


def at(hour, minute=0):
    return time.mktime((2026, 6, 10, hour, minute, 0, 0, 0, -1))


class ModelTest(unittest.TestCase):
    def inverter(self, hour, soc=55.0, grid=GOOD):
        inv = demo.DemoInverter(at(hour), soc)
        inv.grid_v = list(grid)
        inv.advance(inv.t + 120)
        return inv

    def values(self, inv):
        return inv.map.decode("input", inv.input)

    def test_a_week_is_plausible_and_balanced(self):
        inv = demo.DemoInverter(at(0))
        modes, before = set(), dict(inv.total)
        soc0 = inv.soc
        for _ in range(7 * 24 * 12):
            inv.advance(inv.t + 300)
            v = self.values(inv)
            modes.add(v["mode"])
            self.assertTrue(all(0 <= w <= 0xFFFF for w in inv.input.values()))
            self.assertTrue(0 < v["soc"] <= 100)
            self.assertTrue(48 < v["bat_v"] < 57.5)
            self.assertFalse(v["bat_charge_w"] and v["bat_discharge_w"])
            if inv.on_grid:
                for p in "rst":
                    carried = v["inv_w_" + p] + v["import_w_" + p] - v["export_w_" + p] - v["rect_w_" + p]
                    self.assertGreaterEqual(carried, v["eps_w_" + p] - 1)
        e = {k: inv.total[k] - before[k] for k in before}
        came = e["pv1"] + e["pv2"] + e["import"] + e["dischg"]
        went = e["load"] + e["chg"] + e["export"]
        self.assertTrue(0.9 * came < went < came, (came, went))           # the rest is lost in conversion
        stored = (inv.soc - soc0) / 100 * demo.CAPACITY_WH / 1000
        self.assertAlmostEqual(e["chg"] - e["dischg"], stored, delta=0.1)
        self.assertTrue({4, 12, 16, 20, 32} <= modes and modes & {64, 128, 136, 192}, modes)

    def test_outage_and_return(self):
        inv = self.inverter(21, grid=GOOD)
        self.assertEqual(self.values(inv)["mode"], 16)
        inv.grid_v = [0, 0, 0]
        inv.advance(inv.t + 5)
        v = self.values(inv)
        self.assertEqual((v["mode"], v["import_w_r"], v["grid_hz"]), (64, 0, 0))
        self.assertGreater(v["eps_w_r"], 0)
        self.assertEqual([a["code"] for a in inv.map.alarms(inv.input)], ["W016"])
        inv.grid_v = GOOD
        inv.advance(inv.t + 30)
        self.assertFalse(inv.on_grid)                                    # H24: the grid has to be good for a minute
        inv.advance(inv.t + 90)
        self.assertTrue(inv.on_grid)
        self.assertEqual(inv.map.alarms(inv.input), [])

    def test_less_charge_power_raises_the_grid_voltage(self):
        inv = self.inverter(1, soc=30, grid=[210.0] * 3)
        v = self.values(inv)
        self.assertEqual(v["mode"], 32)
        self.assertAlmostEqual(sum(v["rect_w_" + p] for p in "rst"), 3000, delta=3)
        inv.write(66, 5)
        inv.advance(inv.t + 5)
        w = self.values(inv)
        self.assertAlmostEqual(sum(w["rect_w_" + p] for p in "rst"), 500, delta=3)
        self.assertGreater(w["grid_v_r"], v["grid_v_r"] + 1)

    def test_too_much_charge_power_on_a_weak_grid_drops_it(self):
        # A steady house: its usual load moves with UTC, so the outcome would depend on the computer's time zone.
        with mock.patch.object(demo, "loads", return_value=([150.0] * 3, [700.0] * 3)):
            inv = self.inverter(1, soc=30, grid=[200.0] * 3)
            self.assertTrue(inv.on_grid)
            inv.write(66, 100)
            inv.advance(inv.t + 5)
        self.assertFalse(inv.on_grid)

    def test_charge_stops_at_the_limit_and_outside_the_window(self):
        for addr, value in ((67, 30), (69, demo.hm(0, 30))):
            inv = self.inverter(1, soc=40)
            self.assertEqual(self.values(inv)["mode"], 32)
            inv.write(addr, value)
            inv.advance(inv.t + 5)
            self.assertEqual(self.values(inv)["rect_w_r"], 0, addr)

    def test_battery_is_not_drained_below_the_floor(self):
        inv = self.inverter(20, soc=12, grid=[0, 0, 0])
        inv.advance(inv.t + 9 * 3600)
        self.assertTrue(9 < inv.soc <= 10.1, inv.soc)
        self.assertEqual(self.values(inv)["eps_v_r"], 0)

    def test_clock_set_back_does_not_stop_it(self):
        inv = self.inverter(12)
        inv.advance(inv.t - 7200)
        inv.advance(inv.t + 60)
        self.assertTrue(inv.on_grid)


class GatewayTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.cfg = demo.configure(Config(db_path=str(self.dir / "demo.db"), dongle_host="real", dongle_serial="real"))
        self.store = Store(self.cfg.db_path)
        self.addCleanup(self.store.db.close)
        self.gw = Gateway(self.cfg, demo.DemoLink(demo.fill_history(self.store, self.cfg, time.time(), days=1.5)), self.store)
        self.gw.notifier = Notifier(self.dir / "n.json", self.dir / "p.json", enabled=False)

    async def poll(self):
        await self.gw._connect()
        for _ in range(4):
            self.gw._due.update(fast=0, full=0, modules=0)
            await self.gw._tick()

    def test_nothing_of_the_real_dongle_is_kept(self):
        self.assertEqual((self.cfg.dongle_host, self.cfg.dongle_serial, self.cfg.inverter_serial), ("", "", demo.SERIAL))

    async def test_live_data_continues_the_history(self):
        await self.poll()
        s = self.gw.snapshot()
        self.assertTrue(s["demo"])
        self.assertEqual((s["values"]["serial"], s["settings"]["h2_serial_number"]), (demo.SERIAL,) * 2)
        self.assertEqual(s["values"]["i5010_module_1_soh"], 99)
        now = time.time()
        times = [t for t, _ in self.store.frames("input", 0, now - 86400, now)]
        self.assertGreater(len(times), 1400)
        self.assertLess(max(b - a for a, b in zip(times, times[1:])), 90)   # the charts draw a longer pause as a gap
        codes = {e["code"] for e in self.store.events(0, now + 1)}
        self.assertFalse(codes & {"baseline", "clock_jump", "link_error"}, codes)

    async def test_write_goes_through_the_guards_and_works(self):
        await self.poll()
        r = await control.write_register(self.gw, 66, 12, 30, reason="test")
        self.assertTrue(r["ok"])
        self.assertEqual(self.gw.snapshot()["settings"]["ac_chg_power_kw"], 1.2)
        with self.assertRaises(control.WriteRefused):
            await control.write_register(self.gw, 25, 1800, 1950)

    def test_effective_registers_of_the_short_list_may_be_written(self):
        hold = demo.default_holding()
        for a in demo.EFFECTIVE:
            if a in (103, 168):                   # the model reacts to them, but editable.py does not list them
                with self.assertRaises(control.WriteRefused):
                    control.check_policy(self.cfg, self.gw.map, a, hold[a], hold[a])
            else:
                control.check_policy(self.cfg, self.gw.map, a, hold[a], hold[a])

    async def test_dashboard_opens_without_a_password_and_sets_no_cookie(self):
        await self.poll()
        app = make_app(self.gw, lambda: Store(self.cfg.db_path, readonly=True), DemoAuth())
        async with TestClient(TestServer(app)) as c:
            r = await c.get("/", headers={"Cookie": f"{COOKIE}=of-the-real-gateway"})
            self.assertEqual((r.status, r.headers.get("Set-Cookie")), (200, None))
            r = await c.get("/api/state")
            self.assertTrue((await r.json())["demo"])
            r = await c.post("/api/auth/setup", json={"password": "x"}, headers={"X-Lux-Page": "1"})
            self.assertNotEqual(r.status, 200)
            r = await c.post("/api/control/write", json={"addr": 66, "value": 1, "expect": 30})
            self.assertEqual(r.status, 403)                                # still only with the token of this computer


if __name__ == "__main__":
    unittest.main()
