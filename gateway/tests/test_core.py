import sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luxlocal import events
from luxlocal.regmap import default_map
from luxlocal.store import Clock, Store

M = default_map()
BASE = {"mode": 16, "soc": 50, "grid_v_r": 230.0, "grid_v_s": 229.0, "grid_v_t": 231.0, "grid_hz": 50.0}


def det(prev, cur, *a):
    """detect() keeps per-state memory in the dicts it gets (as the gateway wants): give it copies."""
    return events.detect(M, dict(prev) if prev is not None else None, dict(cur), *a)


def codes(ev):
    return [c for _, c, _, _ in ev]


class Events(unittest.TestCase):
    def test_phase_lost_and_back(self):
        lost = dict(BASE, grid_v_s=0.0)
        self.assertEqual(codes(det(BASE, lost, set(), [])), ["phase_S_lost"])
        self.assertEqual(codes(det(lost, BASE, set(), [])), ["phase_S_ok"])

    def test_grid_lost_and_backup(self):
        out = dict(BASE, mode=64, grid_v_r=0.0, grid_v_s=0.0, grid_v_t=0.0)
        c = codes(det(BASE, out, set(), []))
        self.assertIn("mode_64", c)
        self.assertIn("backup_on", c)
        self.assertIn("grid_lost", c)
        self.assertNotIn("phase_S_lost", c)      # whole grid, not single phases

    def test_alarm_on_off(self):
        on = [{"kind": "warning", "code": "W018", "text": "AC frequency"}]
        self.assertEqual(codes(det(BASE, BASE, set(), on)), ["W018"])
        ev = det(BASE, BASE, {"W018"}, [])
        self.assertEqual(codes(ev), ["W018"])
        self.assertEqual(ev[0][3]["state"], "off")

    def test_soc_hysteresis_and_limits(self):
        a = dict(BASE, soc=21)
        b = dict(BASE, soc=20)
        self.assertEqual(codes(events.detect(M, a, b, set(), [])), ["soc_below_20"])
        c = dict(BASE, soc=21)
        self.assertEqual(codes(events.detect(M, b, c, set(), [])), [])   # 20 -> 21: not re-armed
        d = dict(BASE, soc=20)
        self.assertEqual(codes(events.detect(M, c, d, set(), [])), [])   # ... so no repeat at 20
        lim = events.limits({"h25_grid_connect_voltage_low_limit": 185, "h26_grid_connect_voltage_high_limit": 260})
        self.assertEqual((lim["low"], lim["high"]), (185.0, 260.0))
        self.assertEqual(codes(det(BASE, dict(BASE, grid_v_t=190.0), set(), [], lim)), [])
        self.assertEqual(codes(det(BASE, dict(BASE, grid_v_t=180.0), set(), [], lim)), ["phase_T_low"])

    def test_mode_groups_and_grid_back(self):
        self.assertEqual(codes(det(dict(BASE, mode=20), dict(BASE, mode=12), set(), [])), [])   # sun on grid
        self.assertEqual(codes(det(dict(BASE, mode=16), dict(BASE, mode=32), set(), [])), ["mode_32"])
        out = dict(BASE, mode=64, grid_v_r=0.0, grid_v_s=0.0, grid_v_t=0.0)
        c = codes(det(out, dict(BASE, mode=16), set(), []))
        self.assertIn("grid_back", c)
        self.assertFalse([x for x in c if x.endswith("_ok")])

    def test_soc_threshold_once(self):
        self.assertEqual(codes(det(dict(BASE, soc=21), dict(BASE, soc=19), set(), [])), ["soc_below_20"])
        self.assertEqual(codes(det(dict(BASE, soc=19), dict(BASE, soc=18), set(), [])), [])


class ClockAndStore(unittest.TestCase):
    def test_clock_jumps(self):
        c = Clock()
        with mock.patch("time.time", return_value=1000.0), mock.patch("time.monotonic", return_value=50.0):
            a = c.now()
        self.assertIsNone(c.jump)                                # first reading: never a jump (restart after downtime)
        with mock.patch("time.time", return_value=999.0), mock.patch("time.monotonic", return_value=55.0):
            b = c.now()                                          # small backward nudge: clamped, still ordered
        self.assertGreater(b, a)
        self.assertIsNone(c.jump)
        with mock.patch("time.time", return_value=500.0), mock.patch("time.monotonic", return_value=60.0):
            x = c.now()                                          # big correction: real time kept, jump reported
        self.assertEqual(x, 500.0)
        self.assertIsNotNone(c.jump)
        with mock.patch("time.time", return_value=505.0), mock.patch("time.monotonic", return_value=65.0):
            self.assertEqual(c.now(), 505.0)                     # time moves on after the correction

    def test_settings_store_only_changes_and_purge_guard(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store(Path(d) / "x.db")
            self.assertEqual(len(s.update_settings(1.0, {66: 90, 67: 100})), 2)
            self.assertEqual(s.update_settings(2.0, {66: 90, 67: 100}), {})
            self.assertEqual(s.update_settings(3.0, {66: 80}), {66: (90, 80)})
            self.assertEqual(s.settings_image(), {66: 80, 67: 100})
            self.assertEqual(s.settings_image(at=2.5), {66: 90, 67: 100})
            s.add_frames(10.0, "input", {0: [1, 2, 3]})
            s.no_purge_until = time.time() + 100
            self.assertEqual(s.purge(time.time(), 1), 0)          # guarded after a clock jump
            s.no_purge_until = 0
            self.assertEqual(s.purge(time.time(), 1), 1)
            s.db.close()


class SwitchTrackerTest(unittest.TestCase):
    def test_warning_with_hysteresis(self):
        from luxlocal.switches import SwitchTracker
        now = 1_800_000_000.0
        tr = SwitchTracker()
        for i in range(5):
            tr.add(now - 3000 + i * 60)
        self.assertIsNone(tr.update(now))
        tr.add(now)
        ev = tr.update(now)
        self.assertEqual(ev[1], "switching_on")
        self.assertEqual(tr.counts(now)["hour"], 6)
        self.assertIsNone(tr.update(now + 600))            # still 6 within the hour: stays on, no repeat
        ev = tr.update(now + 3600 - 1)                     # only the last switch remains in the hour
        self.assertEqual(ev[1], "switching_off")
        self.assertFalse(tr.counts(now + 3600)["flapping"])

    def test_counts_old_switches_drop_out(self):
        from luxlocal.switches import SwitchTracker
        now = 1_800_000_000.0
        tr = SwitchTracker([now - 5 * 86400, now - 10])
        c = tr.counts(now)
        self.assertEqual(c["hour"], 1)
        self.assertLessEqual(c["today"], 1)


class BackupTest(unittest.TestCase):
    def test_copy_and_rotation(self):
        import tempfile, sqlite3, time
        from pathlib import Path
        from luxlocal import backup
        from luxlocal.store import Store
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            st = Store(d / "luxlocal.db")
            st.add_event(1.0, "grid", "grid_lost", "x")
            folder = d / "backup"
            for day in ("2026-12-01", "2026-12-02", "2026-12-03"):
                backup.make(d / "luxlocal.db", folder / f"luxlocal-{day}.db")
            backup.make(d / "luxlocal.db", folder / "luxlocal-2026-12-04.db")
            names = sorted(p.name for p in folder.iterdir())
            self.assertEqual(names, ["luxlocal-2026-12-02.db", "luxlocal-2026-12-03.db", "luxlocal-2026-12-04.db"])
            db = sqlite3.connect(folder / "luxlocal-2026-12-04.db")
            self.assertEqual(db.execute("select code from events").fetchone()[0], "grid_lost")
            db.close()
            st.db.close()
            noon = time.mktime((2026, 12, 4, 12, 0, 0, 0, 0, -1))
            self.assertIsNone(backup.due(folder, noon))                     # today's copy exists
            self.assertIsNotNone(backup.due(folder, noon + 86400))          # tomorrow's doesn't
            self.assertIsNone(backup.due(folder, time.mktime((2026, 12, 5, 1, 0, 0, 0, 0, -1))))  # before 03:00


class ControlPolicyTest(unittest.TestCase):
    def cfg(self, allow):
        from types import SimpleNamespace
        return SimpleNamespace(writes_enabled=True, write_allow=allow, write_model=M.model)

    def test_policy(self):
        from luxlocal import control
        R = control.WriteRefused
        from types import SimpleNamespace
        with self.assertRaises(R):
            control.check_policy(SimpleNamespace(writes_enabled=False, write_allow=[67], write_model=M.model), M, 67, 90)
        with self.assertRaises(R):
            control.check_policy(self.cfg([]), M, 67, 90)                  # not allowed in config
        with self.assertRaises(R):
            control.check_policy(self.cfg([12]), M, 12, 1)                 # clock: denied whatever the config
        control.check_policy(self.cfg([67]), M, 67, 90)                    # SOC 90 %: fine
        with self.assertRaises(R):
            control.check_policy(self.cfg([67]), M, 67, 101)               # out of range
        with self.assertRaises(R):
            control.check_policy(self.cfg([68]), M, 68, 30 | (7 << 8))     # 30:07 is not a time

    def test_bit_register_only_mapped_bits(self):
        from luxlocal import control
        mask = 0
        for f in M.space("holding"):
            if f.addr == 21 and f.bits:
                mask |= ((1 << (f.bits[1] - f.bits[0] + 1)) - 1) << f.bits[0]
        free = [b for b in range(16) if not mask >> b & 1]
        cfg = self.cfg([21])
        with self.assertRaises(control.WriteRefused):
            control.check_policy(cfg, M, 21, 1 << 7)                       # no current value given
        if free:
            with self.assertRaises(control.WriteRefused):
                control.check_policy(cfg, M, 21, 1 << free[0], expect=0)


class GatewayLinkTest(unittest.TestCase):
    def make(self, exc):
        import asyncio
        from types import SimpleNamespace
        from luxlocal.config import Config
        from luxlocal.gateway import Gateway

        class Link:
            connected = True
            async def read(self, space, addr, count):
                raise exc

        d = tempfile.mkdtemp()
        cfg = Config(db_path=str(Path(d) / "x.db"))
        gw = Gateway(cfg, Link(), Store(cfg.db_path))
        return gw, asyncio

    def test_transport_errors_reconnect_not_skip(self):
        from pylxpweb.transports.exceptions import TransportConnectionError, TransportReadError
        for exc in (TransportConnectionError("gone"), TransportReadError("Socket error: reset")):
            gw, asyncio = self.make(exc)
            with self.assertRaises(type(exc)):
                asyncio.run(gw._read_blocks("input", [[40, 40]]))
            self.assertEqual(gw._skip_until, {})
            gw.store.db.close()

    def test_refused_block_is_skipped_but_vital_block_reconnects(self):
        from luxlocal.link import LinkError
        gw, asyncio = self.make(LinkError("bad block"))
        for _ in range(3):
            asyncio.run(gw._read_blocks("input", [[40, 40]]))
        self.assertIn(("input", 40), gw._skip_until)
        with self.assertRaises(LinkError):
            asyncio.run(gw._read_blocks("input", [[0, 40]]))         # I0-39 is never given up on
        gw.store.db.close()

    def test_link_events_error_then_restored(self):
        gw, _ = self.make(Exception())
        for st in ("connecting", "online", "error", "connecting", "error", "connecting", "online"):
            gw._set_link(st)
        evs = [e["code"] for e in gw.store.events(0, time.time() + 10, ["link"])]
        self.assertEqual(sorted(evs), ["link_error", "link_online"])
        gw.store.db.close()


class CleanStopTest(unittest.TestCase):
    def test_stop_file_closes_link_and_ends_run(self):
        import asyncio
        from luxlocal.config import Config
        from luxlocal.gateway import Gateway
        from luxlocal.__main__ import stop_file, watch_stop

        class Link:                                   # the dongle refuses: the gateway sits in its backoff sleep
            connected = False
            closes = 0
            async def connect(self):
                raise ConnectionError("refused")
            async def close(self):
                Link.closes += 1

        d = tempfile.mkdtemp()
        cfg = Config(db_path=str(Path(d) / "x.db"))
        gw = Gateway(cfg, Link(), Store(cfg.db_path))
        path = stop_file(cfg.db_path)
        self.assertEqual(path.parent, Path(d))

        async def scenario():
            run = asyncio.create_task(gw.run())
            watcher = asyncio.create_task(watch_stop(path, gw, poll=0.05))
            await asyncio.sleep(0.3)
            self.assertFalse(run.done())
            n = Link.closes
            path.write_text("stop")
            await asyncio.wait_for(run, 3)            # well before the 5 s backoff would end
            await watcher
            return n
        before = asyncio.run(scenario())
        self.assertGreater(Link.closes, before)      # the link is closed on the way out
        self.assertFalse(path.exists())
        gw.store.db.close()

    def test_stop_wakes_live_streams(self):
        from luxlocal.config import Config
        from luxlocal.gateway import Gateway
        d = tempfile.mkdtemp()
        cfg = Config(db_path=str(Path(d) / "x.db"))
        gw = Gateway(cfg, object(), Store(cfg.db_path))
        q = gw.subscribe()
        self.assertFalse(gw.stopping)
        gw.stop()
        self.assertTrue(gw.stopping)
        self.assertEqual(q.get_nowait(), "stop")
        gw.store.db.close()


if __name__ == "__main__":
    unittest.main()
