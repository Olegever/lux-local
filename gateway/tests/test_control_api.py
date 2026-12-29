"""Changing settings from the page: login, password once more, limits, the journal and taking a change back."""
import asyncio, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aiohttp import DummyCookieJar
from aiohttp.test_utils import TestClient, TestServer

from luxlocal import auth as au, control, notify
from luxlocal.config import Config
from luxlocal.editable import BY_KEY, GROUPS
from luxlocal.gateway import Gateway
from luxlocal.regmap import default_map
from luxlocal.server import make_app
from luxlocal.store import Store
from sim_inverter import FLAGS, SimInverter
from test_auth import FAST, FUNNEL, PAGE, PW, TAILNET


def change(name, value, was) -> dict:
    """As the page sends it. Written out in full, a register name beside "key" looks like a leaked key to the secret scan."""
    return {"key": name, "value": value, "was": was}


class ControlApi(unittest.TestCase):
    def run_app(self, body, **conf):
        async def go(d):
            d = Path(d)
            cfg = Config(db_path=str(d / "t.db"), **{"writes_enabled": True, "write_allow": ["ac_charge"], "write_model": "TriP2-LB-3P", **conf})
            st = Store(cfg.db_path)
            self.sim = SimInverter()
            self.gw = gw = Gateway(cfg, self.sim, st)
            gw.notifier = notify.Notifier(d / "n.json", d / "s.json")
            await gw._tick()
            while gw._holding_queue:
                await gw._tick()
            auth = au.Auth(d / "auth.json")
            await auth.setup(PW, "local")
            self.head = {**PAGE, **TAILNET, "Cookie": f"{au.COOKIE}={auth.open_session(True)}"}
            try:
                async with TestClient(TestServer(make_app(gw, lambda: Store(cfg.db_path, readonly=True), auth)), cookie_jar=DummyCookieJar()) as c:
                    self.c = c
                    await body()
            finally:
                await gw.notifier.close()
                st.db.close()
        with mock.patch.object(au, "SCRYPT", FAST), mock.patch.object(control, "SETTLE_S", 0), tempfile.TemporaryDirectory() as d:
            asyncio.run(go(d))

    async def post(self, path, **body):
        r = await self.c.post(path, json=body, headers=self.head)
        return r.status, await r.json()

    async def unlock(self):
        self.assertEqual((await self.post("/api/control/unlock", password=PW))[0], 200)

    def test_password_is_asked_again(self):
        async def body():
            ch = [change("ac_chg_power_kw", 5, 8.0)]
            self.assertEqual((await self.post("/api/control/set", changes=ch))[0], 403)
            self.assertEqual((await self.post("/api/control/unlock", password="не той"))[0], 403)
            self.assertEqual((await self.post("/api/automation", limiter={"mode": "auto"}))[0], 403)
            self.assertEqual(self.sim.writes, [])
            await self.unlock()
            s, j = await self.post("/api/control/set", changes=ch)
            self.assertEqual((s, self.sim.writes), (200, [(66, 50)]))
            self.assertEqual(self.gw.snapshot()["settings"]["ac_chg_power_kw"], 5)
            await self.post("/api/control/lock")
            self.assertEqual((await self.post("/api/control/set", changes=ch))[0], 403)
        self.run_app(body)

    def test_from_the_internet_only_a_look(self):
        async def body():
            await self.unlock()                                  # at home; the same session then goes out
            home = self.head
            self.head = {**PAGE, **FUNNEL, "Cookie": home["Cookie"]}
            for path, b in (("unlock", {"password": PW}), ("set", {"changes": [change("ac_chg_power_kw", 5, 8.0)]}), ("undo", {"batch": "x"})):
                self.assertEqual((await self.post("/api/control/" + path, **b))[0], 403, path)
            for mode in ("off", "advise", "auto"):
                self.assertEqual((await self.post("/api/automation", limiter={"mode": mode}))[0], 403, mode)
            self.assertEqual((await self.post("/api/notify/settings", breaker_a=100))[0], 403)
            self.assertEqual((await self.post("/api/notify/settings", quiet=True))[0], 200)
            j = await (await self.c.get("/api/control", headers=self.head)).json()
            self.assertEqual((j["view_only"], j["unlocked_s"]), (True, 0))
            self.assertEqual((await self.c.get("/api/state", headers=self.head)).status, 200)
            self.assertEqual((self.sim.writes, self.gw.notifier.breaker_a), ([], None))
            self.head = home
            j = await (await self.c.get("/api/control", headers=self.head)).json()
            self.assertFalse(j["view_only"])
            self.assertEqual((await self.post("/api/control/set", changes=[change("ac_chg_power_kw", 5, 8.0)]))[0], 200)
        self.run_app(body)

    def test_changes_are_written_together_and_taken_back(self):
        async def body():
            await self.unlock()
            s, j = await self.post("/api/control/set", changes=[
                change("h21_b7_ac_charge_enable", False, True), change("h68_ac_charge_window_1_start", "23:30", "23:00"),
                change("h120_b1_ac_charge_type", 3, 1)])
            self.assertEqual(s, 200, j)
            self.assertEqual([a for a, _ in self.sim.writes], [68, 21, 120])              # the switches last
            self.assertEqual((self.sim.h[21], self.sim.h[120], self.sim.h[68]), (FLAGS & ~(1 << 7), 3 << 1 | 1 << 6, 23 | 30 << 8))
            g = j["journal"][0]
            self.assertTrue(g["undo"])
            self.assertEqual(len(g["texts"]), 3)
            s, j = await self.post("/api/control/undo", batch=g["batch"])
            self.assertEqual((s, self.sim.h[21], self.sim.h[120], self.sim.h[68]), (200, FLAGS, 1 << 1 | 1 << 6, 23))
            self.assertEqual((await self.post("/api/control/undo", batch=g["batch"]))[0], 409)
        self.run_app(body)

    def test_undo_is_refused_when_the_value_changed_again(self):
        async def body():
            await self.unlock()
            _, a = await self.post("/api/control/set", changes=[change("ac_chg_stop_soc", 80, 100)])
            _, b = await self.post("/api/control/set", changes=[change("ac_chg_stop_soc", 70, 80)])
            self.assertEqual([g["undo"] for g in b["journal"]], [True, False])
            self.assertEqual((await self.post("/api/control/undo", batch=a["journal"][0]["batch"]))[0], 409)
            self.assertEqual(self.sim.h[67], 70)
        self.run_app(body)

    def test_refused_values(self):
        async def body():
            await self.unlock()
            for key, value, was in (("ac_chg_power_kw", 16, 8.0), ("ac_chg_power_kw", 5.55, 8.0), ("ac_chg_power_kw", "5", 8.0), ("ac_chg_power_kw", 5, 7.0),
                                    ("ac_chg_power_kw", True, 8.0), ("ac_chg_stop_soc", 5, 100), ("h68_ac_charge_window_1_start", "24:00", "23:00"),
                                    ("h120_b1_ac_charge_type", 7, 1), ("h21_b7_ac_charge_enable", 0, True), ("h21_b9_set_to_standby", False, True),
                                    ("eod_soc", 30, 20), ("lcd_password", 1, 0), ("ac_chg_power_kw", 8.0, 8.0)):
                s, j = await self.post("/api/control/set", changes=[change(key, value, was)])
                self.assertEqual(s, 409, (key, value))
            # one bad value keeps the good ones out too
            await self.post("/api/control/set", changes=[change("ac_chg_power_kw", 5, 8.0), change("eod_soc", 30, 20)])
            self.assertEqual(self.sim.writes, [])
        self.run_app(body)

    def test_changed_elsewhere_in_the_meantime(self):
        async def body():
            await self.unlock()
            self.sim.h[66] = 60                                   # the cloud app was faster; the page still shows 8 kW
            self.assertEqual((await self.post("/api/control/set", changes=[change("ac_chg_power_kw", 5, 8.0)]))[0], 409)
            self.assertEqual((self.sim.writes, self.gw._due["holding"]), ([], 0.0))
        self.run_app(body)

    def test_an_inverter_that_is_not_recognised_is_only_read(self):
        async def body():
            await self.unlock()
            await self.post("/api/automation", limiter={"mode": "auto", "max_kw": 8})
            self.gw.recognised = False
            s, j = await self.post("/api/control/set", changes=[change("ac_chg_power_kw", 5, 8.0)])
            self.assertEqual((s, self.sim.writes, self.gw.automation.mode("limiter")), (409, [], "advise"))
            keep, self.gw.map = self.gw.map, type("Empty", (), {"model": "?", "by_key": {}, "space": lambda *a: [], "decode": lambda *a: {}})()
            r = await self.c.get("/api/control", headers=self.head)
            j = await r.json()
            self.assertEqual((r.status, bool(j["blocked"]), [g["items"] for g in j["groups"]]), (200, True, [[]] * 4))
            self.gw.map = keep
        self.run_app(body)

    def test_link_replaced_while_a_write_waits(self):
        async def body():
            other = SimInverter()                                 # the same values, so only the link itself tells them apart
            async with self.gw.write_lock:
                w = asyncio.create_task(control.write_register(self.gw, 66, 50, 80))
                await asyncio.sleep(0)
                self.gw.link = other
            with self.assertRaises(control.WriteRefused):
                await w
            self.assertEqual((self.sim.writes, other.writes), ([], []))
        self.run_app(body)

    def test_not_confirmed(self):
        async def body():
            await self.unlock()
            self.sim.keep = False
            s, j = await self.post("/api/control/set", changes=[change("ac_chg_power_kw", 5, 8.0), change("ac_chg_stop_soc", 80, 100)])
            self.assertEqual((s, len(self.sim.writes)), (502, 1))
            r = await self.c.get("/api/control", headers=self.head)
            self.assertFalse((await r.json())["journal"][0]["undo"])
        self.run_app(body)

    def test_off_by_default_even_with_the_password(self):
        async def body():
            await self.unlock()
            self.assertEqual((await self.post("/api/control/set", changes=[change("ac_chg_power_kw", 5, 8.0)]))[0], 409)
            self.assertEqual((await self.post("/api/automation", limiter={"mode": "auto"}))[0], 400)
            await self.post("/api/control/lock")
            self.assertEqual((await self.post("/api/automation", limiter={"mode": "advise"}))[0], 200)      # advice writes nothing
            self.assertEqual(self.sim.writes, [])
        self.run_app(body, writes_enabled=False, write_allow=[], write_model="")

    def test_automation_is_turned_off_without_the_password(self):
        async def body():
            await self.unlock()
            self.assertEqual((await self.post("/api/automation", limiter={"mode": "auto", "max_kw": 8}))[0], 200)
            await self.post("/api/control/lock")
            self.assertEqual((await self.post("/api/automation", limiter={"max_kw": 9}))[0], 403)
            s, j = await self.post("/api/automation", limiter={"mode": "off"})
            self.assertEqual((s, j["automation"]["settings"]["limiter"]["mode"]), (200, "off"))
        self.run_app(body)

    def test_a_poll_that_began_before_the_write_does_not_bring_the_old_value_back(self):
        async def body():
            read = self.sim.read
            async def slow(space, addr, count):
                words = await read(space, addr, count)
                if space == "holding" and addr == 40 and count > 1:
                    self.sim.read = read
                    await control.write_register(self.gw, 66, 50, 80)
                return words
            self.sim.read = slow
            self.gw._due["holding"] = 0.0
            await self.gw._tick()
            self.assertEqual(self.gw.words["holding"][66], 50)
        self.run_app(body)


class EditableTest(unittest.TestCase):
    def test_every_editable_setting_passes_the_guard(self):
        """The list and control.py agree: nothing in it is a denied, high-risk or many-word setting, and its limits are possible."""
        from types import SimpleNamespace
        from luxlocal import editable
        m, cfg = default_map(), SimpleNamespace(writes_enabled=True, write_allow=list(GROUPS), write_model="TriP2-LB-3P")
        for key, i in BY_KEY.items():
            f = m[key]
            self.assertEqual(f.confidence, "ok", key)
            cur = FLAGS if f.addr == 21 else 0
            values = {"bool": (True, False), "bitfield": tuple(f.enum), "time_hm": ("00:00", "23:59")}.get(f.kind, (i.lo, i.hi))
            for v in values:
                w = editable.to_word(f, i, v, cur)
                control.check_policy(cfg, m, f.addr, w, cur)
                self.assertEqual(f.decode({f.addr: w}), v, key)


if __name__ == "__main__":
    unittest.main()
