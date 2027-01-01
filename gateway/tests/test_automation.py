"""The charge automation against an inverter in memory (sim_inverter.py)."""
import asyncio, math, sqlite3, sys, tempfile, unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from luxlocal import solar, automation as am, control
from luxlocal.automation import Automation, Limiter, check_settings, window
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.store import Store
from sim_inverter import SimInverter

LIM = {**am.DEFAULTS["limiter"], "max_kw": 8.0}


class Bench(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        p = mock.patch.object(control, "SETTLE_S", 0)
        p.start()
        self.addCleanup(p.stop)
        self.dir = Path(d.name)

    def gateway(self, sim, allow=("ac_charge",), enabled=True, db_name="t.db"):
        cfg = Config(db_path=str(self.dir / db_name), writes_enabled=enabled, write_allow=list(allow), write_model="TriP2-LB-3P")
        st = Store(cfg.db_path)
        self.addCleanup(st.db.close)
        gw = Gateway(cfg, sim, st)
        gw.notifier = SimpleNamespace(breaker_a=None, on_event=lambda *a: None)
        return gw

    async def read(self, gw, sim):
        """What the gateway's poll does, at the simulated time."""
        t = sim.now.timestamp()
        gw.store.clock.last = t
        for space, blocks in (("input", gw.cfg.input_blocks), ("holding", gw.cfg.holding_blocks)):
            for a, n in blocks:
                for i, w in enumerate(await sim.read(space, a, n)):
                    gw.words[space][a + i], gw.word_time[space][a + i] = w, t
        return t

    async def run_for(self, gw, sim, minutes, each=None, step=5):
        for _ in range(round(minutes * 60 / step)):
            sim.now += timedelta(seconds=step)
            if each:
                each(sim)
            t = await self.read(gw, sim)
            with mock.patch.object(gw.store.clock, "now", lambda: t):
                await gw.automation.tick(t)
            if gw.automation._sun:
                await asyncio.wait([gw.automation._sun[1]])

    def codes(self, gw):
        return [e["code"] for e in gw.store.events(0, 4e9, ["auto"])]


class LimiterTest(Bench):
    def go(self, sim, body, **kw):
        async def run():
            gw = self.gateway(sim, **kw)
            await self.read(gw, sim)
            await body(gw)
        asyncio.run(run())

    def on(self, gw, mode="auto", **kw):
        gw.automation.update_settings({"limiter": {**LIM, "mode": mode, **kw}})

    def test_power_goes_down_until_the_voltage_is_fine_and_settles(self):
        sim = SimInverter(volts=222, sag=3)                     # 8 kW: 198 V; 5 kW: 207 V; 2 kW: 216 V
        async def body(gw):
            self.on(gw)
            await self.run_for(gw, sim, 10)
            self.assertGreaterEqual(sim.grid_v, 205)
            self.assertEqual(sim.h[66], 50)
            self.assertEqual({a for a, _ in sim.writes}, {66})
            n = len(sim.writes)
            await self.run_for(gw, sim, 120)                    # between the two limits: no hunting
            self.assertEqual(len(sim.writes), n)
        self.go(sim, body)

    def test_power_returns_when_the_grid_recovers(self):
        sim = SimInverter(volts=215, sag=3)
        async def body(gw):
            self.on(gw)
            await self.run_for(gw, sim, 15)
            low = sim.h[66]
            self.assertLess(low, 50)
            sim.volts = 240
            await self.run_for(gw, sim, 8)
            self.assertEqual(sim.h[66], low)                    # not in a hurry
            await self.run_for(gw, sim, 120)
            self.assertEqual(sim.h[66], 80)
        self.go(sim, body)

    def test_a_step_up_that_failed_is_not_repeated_for_an_hour(self):
        sim = SimInverter(volts=230, sag=13, power_kw=2)        # 1 kW: 217 V, good; 2 kW: 204 V, low
        async def body(gw):
            self.on(gw, max_kw=2)
            await self.run_for(gw, sim, 180)
            ups = [v for _, v in sim.writes if v == 20]
            self.assertIn(len(ups), (2, 3))
        self.go(sim, body)

    def test_deep_sag_goes_straight_to_the_minimum_and_spikes_do_nothing(self):
        sim = SimInverter(volts=212, sag=3)                     # 8 kW: 188 V
        async def body(gw):
            self.on(gw)
            await self.run_for(gw, sim, 2)
            self.assertEqual(sim.writes, [(66, 10)])
        self.go(sim, body)
        calm = SimInverter(volts=240, sag=1)
        def spikes(s):
            s.volts = 190 if s.now.second < 5 else 240
        async def body2(gw):
            self.on(gw)
            await self.run_for(gw, calm, 30, spikes)
            self.assertEqual(calm.writes, [])
        self.go(calm, body2)

    def test_breaker_near_its_rating_lowers_the_charge_too(self):
        sim = SimInverter(volts=235, sag=1, load_w=21000)       # 7 kW of home + 2.7 kW of charge on a phase
        async def body(gw):
            gw.notifier.breaker_a = 40
            self.on(gw)
            await self.run_for(gw, sim, 15)
            self.assertLess(sim.h[66], 80)
            self.assertLess((sim.charge_kw * 1000 + sim.load_w) / 3 / sim.grid_v, 0.9 * 40)
        self.go(sim, body)

    def test_nothing_happens_without_grid_or_without_charge(self):
        for change in ({"volts": 0, "sag": 0}, {"volts": 195, "charging": False}):
            sim = SimInverter()
            async def body(gw):
                self.on(gw)
                for k, x in change.items():
                    setattr(sim, k, x)
                await self.run_for(gw, sim, 30)
                self.assertEqual(sim.writes, [])
            self.go(sim, body)

    def test_advice_writes_nothing_and_does_not_flood(self):
        sim = SimInverter(volts=222, sag=3)
        async def body(gw):
            self.on(gw, "advise")
            await self.run_for(gw, sim, 60)
            self.assertEqual(sim.writes, [])
            self.assertIn(self.codes(gw).count("advice_power"), (1, 2))
        self.go(sim, body, enabled=False)                       # advice works while writing is off

    def test_power_above_the_usual_is_the_owners_choice_until_the_grid_is_weak(self):
        sim = SimInverter(volts=250, sag=1, power_kw=9)
        async def body(gw):
            self.on(gw, "advise", max_kw=6)
            texts = lambda: [e["text"] for e in gw.store.events(0, 4e9, ["auto"]) if e["code"] == "advice_power"]
            await self.run_for(gw, sim, 120)
            self.assertEqual(texts(), [])                       # a good grid: nothing to say
            sim.volts = 210                                     # 9 kW: 201 V
            await self.run_for(gw, sim, 5)
            self.assertEqual(sum("фаза" in x and "з 9 до 5" in x for x in texts()), 1)
            sim.volts = 190                                     # 181 V
            await self.run_for(gw, sim, 40)
            self.assertEqual(sum("фаза" in x and "з 9 до 1" in x for x in texts()), 1)
            self.assertFalse([x for x in texts() if "звичайну" in x])
            self.assertEqual(sim.writes, [])
        self.go(sim, body)

    def test_auto_brings_a_higher_power_down_to_the_usual_one(self):
        sim = SimInverter(volts=250, sag=1, power_kw=9)
        async def body(gw):
            self.on(gw, max_kw=6)
            await self.run_for(gw, sim, 2)
            self.assertEqual(sim.writes, [(66, 60)])
        self.go(sim, body)

    def test_auto_needs_the_owners_config(self):
        async def body(gw):
            with self.assertRaises(ValueError):
                self.on(gw)
            self.assertEqual(gw.automation.cfg["limiter"]["mode"], "off")
        self.go(SimInverter(), body, enabled=False)
        self.go(SimInverter(), body, allow=("limits",))

    def test_a_hand_on_the_same_setting_wins(self):
        sim = SimInverter(volts=222, sag=3)
        async def body(gw):
            self.on(gw)
            await self.run_for(gw, sim, 10)
            sim.h[66], n = 70, len(sim.writes)
            await self.run_for(gw, sim, 30)
            self.assertEqual((sim.h[66], len(sim.writes)), (70, n))
            self.assertEqual(gw.automation.cfg["limiter"]["mode"], "advise")
            self.assertIn("manual", self.codes(gw))
        self.go(sim, body)

    def test_unconfirmed_write_stops_the_automation(self):
        sim = SimInverter(volts=222, sag=3)
        sim.keep = False
        async def body(gw):
            self.on(gw)
            await self.run_for(gw, sim, 30)
            self.assertEqual(len(sim.writes), 1)
            self.assertIn("stopped", self.codes(gw))
            self.assertEqual(gw.automation.cfg["limiter"]["mode"], "advise")
        self.go(sim, body)

    def test_disabling_while_waiting_for_the_write_lock_cancels_the_command(self):
        sim = SimInverter(volts=240)
        async def body(gw):
            self.on(gw, max_kw=5)
            started = asyncio.Event()
            write_register = control.write_register

            async def entering_write(*args, **kwargs):
                started.set()
                return await write_register(*args, **kwargs)

            t = sim.now.timestamp()
            values = gw.map.decode("input", gw.words["input"])
            with mock.patch.object(control, "write_register", entering_write):
                async with gw.write_lock:
                    task = asyncio.create_task(gw.automation._limit(t, values))
                    await asyncio.wait_for(started.wait(), 1)
                    self.on(gw, "off", max_kw=5)
                await task
            self.assertEqual(sim.writes, [])
            self.assertEqual(gw.automation.st["writes"], 0)
        self.go(sim, body)

    def test_disabling_during_a_fresh_read_cancels_even_after_reenabling(self):
        for reenable in (False, True):
            with self.subTest(reenable=reenable):
                sim = SimInverter(volts=240)
                async def body(gw):
                    self.on(gw, max_kw=5)
                    entered, proceed = asyncio.Event(), asyncio.Event()
                    read = sim.read

                    async def blocked_read(space, addr, count):
                        if (space, addr, count) == ("holding", 66, 1):
                            entered.set()
                            await proceed.wait()
                        return await read(space, addr, count)

                    sim.read = blocked_read
                    values = gw.map.decode("input", gw.words["input"])
                    task = asyncio.create_task(gw.automation._limit(sim.now.timestamp(), values))
                    await asyncio.wait_for(entered.wait(), 1)
                    self.on(gw, "off", max_kw=5)
                    if reenable:
                        self.on(gw, max_kw=5)
                    proceed.set()
                    await task
                    self.assertEqual(sim.writes, [])
                    self.assertEqual(gw.automation.st["writes"], 0)
                self.go(sim, body)

    def test_number_of_writes_a_day_is_limited(self):
        sim = SimInverter(volts=240, sag=0)
        async def body(gw):
            self.on(gw)
            def swing(s):                                       # half an hour good, a quarter of an hour bad, all day
                s.volts = 190 if s.now.timestamp() % 2700 < 900 else 240
            sim.now = sim.now.replace(hour=0, minute=1)
            await self.run_for(gw, sim, 23 * 60, swing, step=20)
            self.assertLessEqual(len(sim.writes), Automation.MAX_WRITES)
            self.assertLessEqual(gw.automation.st["raises"], Automation.MAX_RAISES)
        self.go(sim, body)

    def test_state_survives_a_restart(self):
        sim = SimInverter(volts=222, sag=3)
        sim.now = sim.now.replace(hour=12, minute=0)              # the count of writes starts anew at midnight
        async def body(gw):
            self.on(gw)
            await self.run_for(gw, sim, 10)
            again = Automation(gw)
            self.assertEqual((again.cfg, again.st["hold"]["limiter"]["set"], again.st["writes"]), (gw.automation.cfg, sim.h[66], len(sim.writes)))
        self.go(sim, body)


class GivingBackTest(Bench):
    """What the owner had in H66 and H67 comes back, whatever happens in between; what somebody else sets is left alone."""

    def go(self, body, sim=None, **kw):
        sim = sim or SimInverter(volts=222, sag=3)
        async def run():
            gw = self.gateway(sim, **kw)
            await self.read(gw, sim)
            await body(gw, sim)
        asyncio.run(run())

    def on(self, gw, mode="auto", **kw):
        gw.automation.update_settings({"limiter": {**LIM, "mode": mode, **kw}})

    def again(self, gw, sim):
        """The gateway after a crash: only the database is left, nothing has been read yet."""
        new = Gateway(gw.cfg, sim, gw.store)
        new.notifier = gw.notifier
        return new

    def test_switched_off_or_to_advice(self):
        for mode in ("off", "advise"):
            with self.subTest(mode=mode):
                async def body(gw, sim):
                    self.on(gw)
                    await self.run_for(gw, sim, 10)
                    self.assertEqual((sim.h[66], gw.automation.public()["usual"]), (50, {"limiter": 8.0}))
                    self.on(gw, mode)
                    await self.run_for(gw, sim, 1)
                    self.assertEqual((sim.h[66], gw.automation.st["hold"]), (80, {}))
                    n = len(sim.writes)
                    await self.run_for(gw, sim, 30)
                    self.assertEqual(len(sim.writes), n)
                    self.assertNotIn("manual", self.codes(gw))
                self.go(body, db_name=f"{mode}.db")

    def test_the_owners_value_is_the_one_from_before_the_automation(self):
        async def body(gw, sim):
            self.on(gw, max_kw=6)                               # 8 kW in the inverter, 6 kW allowed: lowered at once, then by the voltage
            await self.run_for(gw, sim, 10)
            self.assertLessEqual(sim.h[66], 50)
            self.on(gw, max_kw=7)                               # other numbers do not make our value the owner's
            await self.run_for(gw, sim, 5)
            self.on(gw, "off")
            await self.run_for(gw, sim, 1)
            self.assertEqual(sim.h[66], 80)
        self.go(body)

    def test_lost_answer_is_a_success_when_the_value_is_there(self):
        async def body(gw, sim):
            sim.lose = "ack"
            self.on(gw)
            await self.run_for(gw, sim, 10)
            self.assertEqual((gw.automation.cfg["limiter"]["mode"], sim.h[66], self.codes(gw)), ("auto", 50, ["mode_limiter"]))
            self.on(gw, "off")
            await self.run_for(gw, sim, 1)
            self.assertEqual(sim.h[66], 80)
        self.go(body)

    def test_nothing_read_back_is_settled_by_the_next_reading(self):
        async def body(gw, sim):
            self.on(gw)
            sim.lose = "link"
            while not sim.writes:
                await self.run_for(gw, sim, 1 / 12)
            sim.lose = None
            await self.run_for(gw, sim, 10)
            self.assertEqual((gw.automation.cfg["limiter"]["mode"], sim.h[66]), ("auto", 50))
            self.assertIn("confirmed", self.codes(gw))
            self.assertNotIn("manual", self.codes(gw))
            self.assertEqual(gw.automation.st["hold"]["limiter"]["usual"], 80)
        self.go(body)

    def test_three_unknown_results_in_a_row_stop_it_and_the_value_still_comes_back(self):
        async def body(gw, sim):
            self.on(gw)
            await self.run_for(gw, sim, 1)
            self.assertEqual(sim.h[66], 70)
            sim.keep, sim.lose = False, "link"                  # writes do not arrive and nobody answers
            await self.run_for(gw, sim, 10)
            self.assertEqual((gw.automation.cfg["limiter"]["mode"], sim.h[66]), ("advise", 70))
            self.assertIn("stopped", self.codes(gw))
            sim.keep, sim.lose = True, None
            await self.run_for(gw, sim, 70)
            self.assertEqual((sim.h[66], gw.automation.st["hold"]), (80, {}))
        self.go(body)

    def test_an_inverter_that_refuses_is_not_bothered_all_day_and_the_owner_is_told(self):
        async def body(gw, sim):
            self.on(gw)
            await self.run_for(gw, sim, 1)
            n, sim.keep = len(sim.writes), False
            self.on(gw, "off")
            await self.run_for(gw, sim, 6 * 60)
            self.assertLess(len(sim.writes) - n, 13)
            told = [e for e in gw.store.events(0, 4e9, ["auto"]) if e["code"] == "not_returned"]
            self.assertEqual(len(told), 1)
            self.assertIn("8 кВт", told[0]["text"])
        self.go(body)

    def test_crash_right_after_the_write(self):
        """The inverter has the new value, the gateway fell before it could note that."""
        async def body(gw, sim):
            self.on(gw)
            class Crash(BaseException):
                pass
            write = sim.write_single
            async def fall(addr, value):
                await write(addr, value)
                raise Crash
            sim.write_single = fall
            with self.assertRaises(Crash):
                await self.run_for(gw, sim, 5)
            sim.write_single = write
            new = self.again(gw, sim)
            await self.run_for(new, sim, 10)
            self.assertEqual((new.automation.cfg["limiter"]["mode"], sim.h[66]), ("auto", 50))
            self.assertNotIn("manual", self.codes(new))
            self.on(new, "off")
            await self.run_for(new, sim, 1)
            self.assertEqual(sim.h[66], 80)
        self.go(body)

    def test_crash_right_before_the_write(self):
        async def body(gw, sim):
            self.on(gw)
            class Crash(BaseException):
                pass
            async def fall(addr, value):
                raise Crash
            with mock.patch.object(sim, "write_single", fall), self.assertRaises(Crash):
                await self.run_for(gw, sim, 5)
            sim.volts = 240
            new = self.again(gw, sim)
            await self.run_for(new, sim, 20)
            self.assertEqual((sim.writes, sim.h[66], new.automation.st["hold"]), ([], 80, {}))
            self.assertNotIn("manual", self.codes(new))
        self.go(body)

    def test_database_that_cannot_be_written(self):
        """Nothing is sent without the note of what was there; when it fails after the write, the value still comes back."""
        async def body(gw, sim):
            self.on(gw)
            full = mock.Mock(side_effect=sqlite3.OperationalError("database or disk is full"))
            with mock.patch.object(gw.store, "meta_set", full):
                await self.run_for(gw, sim, 3)
            self.assertEqual((sim.writes, gw.automation.st["hold"]), ([], {}))
            write, broken = sim.write_single, []
            async def fails_later(addr, value):
                await write(addr, value)
                for name in ("meta_set", "add_event", "update_settings"):
                    broken.append(mock.patch.object(gw.store, name, full))
                    broken[-1].start()
            with mock.patch.object(sim, "write_single", fails_later):
                while not sim.writes:
                    await self.run_for(gw, sim, 1 / 12)
            for p in broken:
                p.stop()
            await self.run_for(gw, sim, 10)
            self.assertEqual((sim.h[66], gw.automation.cfg["limiter"]["mode"]), (50, "auto"))
            new = self.again(gw, sim)
            self.on(new, "off")
            await self.run_for(new, sim, 1)
            self.assertEqual(sim.h[66], 80)
        self.go(body)

    def test_a_hand_in_the_meantime_is_not_overwritten(self):
        async def body(gw, sim):
            self.on(gw)
            await self.run_for(gw, sim, 10)
            sim.h[66] = 35
            self.on(gw, "off")
            await self.run_for(gw, sim, 30)
            self.assertEqual((sim.h[66], gw.automation.st["hold"]), (35, {}))
            self.assertIn("kept", self.codes(gw))
        self.go(body)

    def test_permission_taken_away_in_the_config(self):
        async def body(gw, sim):
            self.on(gw)
            await self.run_for(gw, sim, 10)
            n, gw.cfg.writes_enabled = len(sim.writes), False
            new = self.again(gw, sim)
            await self.run_for(new, sim, 20)
            self.assertEqual(len(sim.writes), n)                # never past the owner's ban, but they are told
            self.assertIn("not_returned", self.codes(new))
        self.go(body)

    def test_clean_stop(self):
        async def body(gw, sim):
            self.on(gw)
            await self.run_for(gw, sim, 10)
            gw.stop()
            await gw.run()
            self.assertEqual((sim.h[66], sim.connected, gw.automation.st["hold"]), (80, False, {}))
            self.assertEqual(gw.automation.cfg["limiter"]["mode"], "auto")          # it goes on after the start
        self.go(body)

    def test_clean_stop_with_a_dead_link_ends_in_time_and_the_next_start_gives_back(self):
        async def body(gw, sim):
            self.on(gw)
            await self.run_for(gw, sim, 10)
            read = sim.read
            async def never(*a):
                await asyncio.sleep(3600)
            sim.read = never
            gw.stop()
            with mock.patch.object(Automation, "CLOSE_S", 0.05):
                await asyncio.wait_for(gw.run(), 5)
            sim.read, sim.connected = read, True
            new = self.again(gw, sim)
            self.assertEqual(new.automation.st["hold"]["limiter"]["usual"], 80)
            new.automation.update_settings({"limiter": {"mode": "off"}})
            await self.run_for(new, sim, 1)
            self.assertEqual(sim.h[66], 80)
        self.go(body)

    def test_day_limit_is_told_and_does_not_hold_the_usual_value_back(self):
        async def body(gw, sim):
            a = gw.automation
            self.on(gw)
            await self.run_for(gw, sim, 1)
            a.st["writes"] = a.MAX_WRITES - a.FOR_NIGHT
            n = len(sim.writes)
            await self.run_for(gw, sim, 10)
            self.assertEqual((len(sim.writes), self.codes(gw).count("day_limit")), (n, 1))
            a.st["writes"] = a.MAX_WRITES
            self.on(gw, "off")
            await self.run_for(gw, sim, 1)
            self.assertEqual(sim.h[66], 80)
        sim = SimInverter(volts=222, sag=3)
        sim.now = sim.now.replace(hour=12, minute=0)
        self.go(body, sim)

    def test_pc_clock_set_back_does_not_silence_the_limiter(self):
        async def body(gw, sim):
            self.on(gw)
            await self.run_for(gw, sim, 1)
            self.assertEqual(sim.h[66], 70)
            sim.now -= timedelta(hours=5)
            await self.run_for(gw, sim, 6)
            self.assertEqual(sim.h[66], 50)
        self.go(body)

    def test_night_level_comes_back_after_the_window(self):
        for how in ("on", "restart", "hand", "off", "stop"):
            with self.subTest(how=how):
                sim = SimInverter(volts=240)
                sim.now = datetime(2026, 12, 25, 22, 20)
                async def body(gw, sim):
                    gw.automation.update_settings({"night": {"mode": "auto", "sun": "none", "max_soc": 80}})
                    await self.run_for(gw, sim, 20, step=20)
                    self.assertEqual((sim.h[67], gw.automation.public()["usual"]), (80, {"night": 100}))
                    if how == "stop":
                        gw.stop()
                        await gw.run()
                        self.assertEqual(sim.h[67], 100)
                        sim.connected = True
                    if how in ("restart", "stop"):
                        gw = self.again(gw, sim)
                    if how == "hand":
                        sim.h[67] = 90
                    if how == "off":
                        gw.automation.update_settings({"night": {"mode": "off"}})
                        await self.run_for(gw, sim, 1)
                        self.assertEqual(sim.h[67], 100)
                        return
                    await self.run_for(gw, sim, 8 * 60, step=30)                      # 06:40
                    self.assertEqual(sim.h[67], 90 if how == "hand" else 80)
                    await self.run_for(gw, sim, 40, step=30)                          # 07:20
                    self.assertEqual((sim.h[67], gw.automation.st["hold"]), (90 if how == "hand" else 100, {}))
                    await self.run_for(gw, sim, 16 * 60, step=30)                     # the next night starts from the owner's value again
                    self.assertEqual((sim.h[67], gw.automation.st["hold"]["night"]["usual"]), (80, 90 if how == "hand" else 100))
                self.go(body, sim, db_name=f"n-{how}.db")

    def test_gateway_down_over_the_end_of_the_window(self):
        sim = SimInverter(volts=240)
        sim.now = datetime(2026, 12, 25, 22, 20)
        async def body(gw, sim):
            gw.automation.update_settings({"night": {"mode": "auto", "sun": "none", "max_soc": 80}})
            await self.run_for(gw, sim, 20, step=20)
            sim.now += timedelta(hours=14)
            new = self.again(gw, sim)
            await self.run_for(new, sim, 1)
            self.assertEqual(sim.h[67], 100)
        self.go(body, sim)


class GatewayLoopTest(Bench):
    def test_setup_page_and_automation_do_not_lock_each_other(self):
        """The setup page asks for the link in the middle of a poll, right before the automation wants to write."""
        sim = SimInverter(volts=212, sag=3)
        sim.now = datetime.now()
        async def run():
            gw = self.gateway(sim)
            gw.cfg.fast_period, gw.cfg.full_period = 0.05, 0.05
            read, freed = sim.read, []
            async def free():
                async with gw.link_free():
                    freed.append(len(sim.writes))
            async def hooked(space, addr, count):
                if space == "input" and addr == 0 and 66 in gw.words["holding"] and not tasks:
                    tasks.append(asyncio.create_task(free()))
                    await asyncio.sleep(0.02)
                return await read(space, addr, count)
            tasks, sim.read = [], hooked
            await self.read(gw, sim)
            gw.automation.update_settings({"limiter": {**LIM, "mode": "auto"}})
            loop = asyncio.create_task(gw.run())
            for _ in range(100):
                await asyncio.sleep(0.05)
                if freed:
                    gw.automation.retry_at = -1e9          # refused while the link was away: do not wait the usual minute here
                    if sim.writes:
                        break
            self.assertTrue(freed and sim.writes, (freed, sim.writes))
            gw.stop()
            await asyncio.wait_for(loop, 5)
        with mock.patch.object(Limiter, "LOW_S", 0):
            asyncio.run(run())


class NightTest(Bench):
    def test_window(self):
        n = datetime(2026, 12, 25, 22, 40)
        self.assertEqual(window("23:00", "07:00", n), (datetime(2026, 12, 25, 23), datetime(2026, 12, 26, 7)))
        self.assertEqual(window("23:00", "07:00", datetime(2026, 12, 26, 3))[0], datetime(2026, 12, 25, 23))
        self.assertEqual(window("01:00", "05:30", n), (datetime(2026, 12, 26, 1), datetime(2026, 12, 26, 5, 30)))
        for bad in (("00:00", "00:00"), (None, "07:00"), ("30:07", "07:00")):
            self.assertIsNone(window(*bad, n))

    def night(self, mode, sky=160.0, fail=False, minutes=90, start=(22, 0), days=12, **kw):
        """A home that takes 500 W all day, 3 kWp of panels and a battery of 15.6 kWh. sky: W/m2 at noon tomorrow."""
        sim = SimInverter(volts=240)
        sim.now = datetime(2026, 12, 25, *start)
        now, asked = sim.now.timestamp(), []
        shape = lambda t, top: max(0.0, top * math.sin(math.pi * ((t / 3600) % 24 - 4) / 12)) if 4 <= (t / 3600) % 24 < 16 else 0.0
        async def fetch(lat, lon):
            asked.append((lat, lon))
            if fail:
                raise OSError("no internet")
            h0 = int(now // 3600) * 3600
            return {"snow": {}, "models": {"": {"past": {t: shape(t, 300) for t in range(h0 - days * 86400, h0, 3600)},
                                                "next": {t: shape(t, sky) for t in range(h0 - 86400, h0 + 60 * 3600, 3600)}}}}
        async def run():
            gw = self.gateway(sim)
            for t in range(int(now // 3600) * 3600 - days * 86400, int(now) - 3600, 3600):
                light = solar.on_panels(shape(t, 300), t, 50, 30)
                gw.store.put_hour(t, {"pv": round(light * 3 * 0.8), "load": 500, "chg": 0, "dis": 100, "soc": 60, "export": 0})
            await self.read(gw, sim)
            gw.automation.update_settings({"night": {"mode": mode, "sun": "forecast", "lat": 50, "lon": 30, "min_soc": 40, **kw}})
            with mock.patch.object(solar, "fetch_weather", fetch), mock.patch.object(Automation, "RETRY_S", 0):
                await self.run_for(gw, sim, 25)
                self.assertEqual((sim.writes, asked), ([], []))   # not before half an hour to the window
                await self.run_for(gw, sim, minutes)
            return gw
        return sim, asyncio.run(run()), asked

    def test_auto_writes_the_target_once(self):
        sim, gw, asked = self.night("auto", sky=230)
        plan = gw.automation.st["plan"]
        self.assertEqual(sim.writes, [(67, plan["target"])])
        self.assertTrue(40 < plan["target"] < 90, plan)
        self.assertEqual(asked, [(50, 30)])
        self.assertGreater(plan["over_kwh"], 1)

    def test_night_write_checks_the_charge_mode_and_window_on_the_device(self):
        changes = ((21, lambda word: word & ~(1 << 7)), (120, lambda word: word ^ (3 << 1)),
                   (68, lambda word: word + 1), (69, lambda word: word + 1))

        async def run():
            for addr, change in changes:
                with self.subTest(addr=addr):
                    sim = SimInverter(volts=240)
                    sim.now = datetime(2026, 12, 25, 22, 40)
                    gw = self.gateway(sim, db_name=f"h{addr}.db")
                    a = gw.automation
                    a.update_settings({"night": {"mode": "auto", "sun": "none", "max_soc": 80}})
                    # Saving settings reads the host clock. Poll again at the simulated time.
                    t = await self.read(gw, sim)
                    await a._night(t)
                    await a._sun[1]
                    sim.h[addr] = change(sim.h[addr])
                    await a._night(t)
                    self.assertEqual(sim.writes, [])
                    self.assertFalse(a.st["plan"]["done"])
                    self.assertEqual(a.st["writes"], 0)
        asyncio.run(run())

    def test_advice_and_preview_stay_when_the_inverter_does_not_charge_by_time(self):
        for mode in ("advise", "auto"):
            with self.subTest(mode=mode):
                sim = SimInverter(volts=240)
                sim.now = datetime(2026, 12, 25, 22, 40)
                sim.h[120] = sim.h[120] & ~(0b111 << 1) | 3 << 1  # AC charge type: by the charge of the battery

                async def run():
                    gw = self.gateway(sim, db_name=f"{mode}.db")
                    a = gw.automation
                    a.update_settings({"night": {"mode": mode, "sun": "none", "max_soc": 80}})
                    t = await self.read(gw, sim)
                    await a._night(t)
                    await a._sun[1]
                    await a._night(t)
                    self.assertEqual(a.st["plan"]["target"], 80)
                    self.assertEqual((await a.preview())["target"], 80)
                    self.assertEqual(self.codes(gw).count("advice_night"), mode == "advise")
                    self.assertEqual(sim.writes, [])             # a target is written only for a charge by time
                asyncio.run(run())

    def test_charge_type_without_a_condition_follows_the_window(self):
        sim = SimInverter(volts=240)
        sim.now = datetime(2026, 12, 25, 22, 40)
        sim.h[120] &= ~(0b111 << 1)

        async def run():
            gw = self.gateway(sim)
            a = gw.automation
            a.update_settings({"night": {"mode": "auto", "sun": "none", "max_soc": 80}})
            t = await self.read(gw, sim)
            self.assertTrue(a.public()["by_time"])
            await a._night(t)
            await a._sun[1]
            sim.h[120] |= 3 << 1                                 # changed on the device after the plan: no write
            await a._night(t)
            self.assertEqual(sim.writes, [])
            sim.h[120] &= ~(0b111 << 1)
            t = await self.read(gw, sim)
            await a._night(t + 3600)
            self.assertEqual(sim.writes, [(67, 80)])
        asyncio.run(run())

    def test_plan_and_preview_recalculate_for_a_new_end_or_inverter(self):
        sim = SimInverter(volts=240)
        sim.now = datetime(2026, 12, 25, 22, 40)

        async def run():
            gw = self.gateway(sim)
            t = await self.read(gw, sim)
            a = gw.automation
            a.update_settings({"night": {"mode": "advise", "sun": "none"}})
            with mock.patch.object(a, "look_ahead", wraps=a.look_ahead) as look_ahead:
                keys = []
                for serial, end in (("TEST000001", 7), ("TEST000001", 8), ("TEST000002", 8)):
                    gw.cfg.inverter_serial, sim.h[69] = serial, end
                    await self.read(gw, sim)
                    await a._night(t)
                    await a._sun[1]
                    await a._night(t)
                    keys.append(a.st["plan"]["key"])
                    self.assertEqual(a.st["plan"]["to"], f"{end:02d}:00")
                    self.assertEqual((await a.preview())["to"], f"{end:02d}:00")
                    await a.preview()
                self.assertEqual(len(set(keys)), 3)
                self.assertEqual(look_ahead.await_count, 6)
        asyncio.run(run())

    def test_little_sun_charges_full(self):
        self.assertEqual(self.night("advise", sky=15)[1].automation.st["plan"]["target"], 100)

    def test_much_sun_charges_to_the_reserve(self):
        self.assertEqual(self.night("advise", sky=800)[1].automation.st["plan"]["target"], 40)

    def test_forecast_for_the_main_page(self):
        sim, gw, asked = self.night("advise", minutes=20)
        async def look():
            gw.automation._asking = asyncio.Lock()
            return await gw.automation.forecast()
        f = asyncio.run(look())
        self.assertEqual(len(asked), 1)                         # the night plan's answer is used again
        self.assertEqual((len(f["today_h"]), len(f["tomorrow_h"]), f["left"]), (24, 24, 0))
        self.assertAlmostEqual(f["tomorrow"], gw.automation.st["plan"]["sun_kwh"], delta=0.1)
        self.assertIsNone(f["promised"])                        # nothing was written down the evening before
        gw.store.promise(gw.automation.inverter_now().strftime("%Y-%m-%d"), 0, 7.5, None)
        self.assertEqual(asyncio.run(look())["promised"], 7.5)
        gw.automation.cfg["night"]["sun"] = "history"
        self.assertIsNone(asyncio.run(look()))                  # nobody asked for the weather: nothing is sent

    def test_evening_forecast_is_written_down_once(self):
        sim, gw, _ = self.night("advise", minutes=20)
        day = (sim.now + timedelta(days=1)).strftime("%Y-%m-%d")
        self.assertEqual(gw.store.promised(day), {})                        # too late in the evening
        evening = sim.now.replace(hour=18, minute=5)
        async def look():
            gw.automation._asking = asyncio.Lock()
            async def watched(lat, lon):
                return {"other": {int(sim.now.timestamp()) // 3600 * 3600 + 12 * 3600: 50.0}}
            with mock.patch.object(gw.automation, "inverter_now", lambda: evening), mock.patch.object(solar, "fetch_watched", watched):
                await gw.automation._promise()
                first = gw.store.promised(day)
                gw.store.promise(day, 0, 99, None)
            return first
        first = asyncio.run(look())
        self.assertGreater(first[day], 0)
        self.assertEqual(gw.store.promised(day), first)
        self.assertEqual([m for m, in gw.store.db.execute("select model from watched order by model")], ["best_match", "other"])

    def test_advice_only_says(self):
        sim, gw, _ = self.night("advise")
        self.assertEqual(sim.writes, [])
        self.assertEqual(self.codes(gw).count("advice_night"), 1)

    def test_without_a_forecast_it_goes_by_the_last_days(self):
        sim, gw, asked = self.night("advise", fail=True)
        plan = gw.automation.st["plan"]
        self.assertEqual(len(asked), 3)
        self.assertIn("прогноз погоди недоступний", plan["note"])
        self.assertGreater(plan["sun_kwh"], 5)

    def test_with_nothing_known_it_charges_full(self):
        sim, gw, _ = self.night("auto", fail=True, days=0)
        self.assertEqual((sim.writes, gw.automation.st["plan"]["target"]), ([], 100))      # 100 % is there already

    def test_hours_are_collected_from_the_frames(self):
        sim = SimInverter()
        sim.now = sim.now.replace(hour=12, minute=10, second=0, microsecond=0)
        async def run():
            gw = self.gateway(sim)
            await self.read(gw, sim)
            t0 = int(sim.now.timestamp()) // 3600 * 3600 - 3600
            for m in range(60):
                w = [0] * 40
                w[5], w[7], w[8], w[11] = 80 - m // 30, 1000 + (m % 2) * 200, 100, 300
                gw.store.add_frames(t0 + m * 60 + 1, "input", {0: w})
                gw.store.add_frames(t0 - 3600 + m * 60, "input", {0: w} if m < 30 else {40: [0] * 40})    # half an hour is missing
                w = [0] * 40
                w[10] = 700
                gw.store.add_frames(t0 + m * 60 + 2, "input", {160: w})
            await am.collect_hours(gw, days=1)
            got = gw.store.hours(0)
            self.assertEqual(got[t0], {"pv": 1200, "chg": 0, "dis": 300, "soc": 80, "export": 0, "load": 700})
            self.assertIsNone(got[t0 - 3600])
            self.assertEqual(len(got), 2)
        asyncio.run(run())


class SettingsTest(unittest.TestCase):
    def test_refused(self):
        for part, bad in (("limiter", {"low_v": 100}), ("limiter", {"low_v": 210, "ok_v": 212}), ("limiter", {"min_kw": 6, "max_kw": 5}),
                          ("limiter", {"max_kw": 16}), ("limiter", {"mode": "on"}), ("limiter", {"low_v": True}), ("limiter", {"x": 1}),
                          ("limiter", {"low_v": float("nan")}), ("night", {"min_soc": 80, "max_soc": 70}), ("night", {"min_soc": 50.5}),
                          ("night", {"mode": "advise", "sun": "forecast"}), ("other", {})):
            with self.assertRaises(ValueError, msg=(part, bad)):
                check_settings(am.DEFAULTS, {part: bad})

    def test_off_by_default(self):
        self.assertEqual([p["mode"] for p in am.DEFAULTS.values()], ["off", "off"])


if __name__ == "__main__":
    unittest.main()
