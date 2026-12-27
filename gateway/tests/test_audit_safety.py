"""Offline regressions for safety and data freshness. All databases and settings are temporary."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from luxlocal import config, control
from luxlocal.gateway import Gateway
from luxlocal.link import DongleLink
from luxlocal.notify import Notifier
from luxlocal.store import Store
from luxlocal.wizard import Wizard


class Safety(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = Store(self.root / "test.db")
        self.addCleanup(self.db.db.close)
        self.cfg = config.Config(db_path=str(self.db.path), inverter_serial="0000A00000")

    def test_invalid_config_is_rejected(self):
        path = self.root / "config.json"
        for bad in ({"writes_enabled": "false"}, {"writes_enabled": 1}, {"lan_enabled": "false"}, {"write_allow": [True]},
                    {"fast_period": 0}, {"http_port": 65536}, {"retention_days": -1},
                    {"input_blocks": []}, {"holding_blocks": [[65535, 2]]}):
            with self.subTest(bad=bad):
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    config.load(path)
        example = config.load(Path(__file__).resolve().parents[1] / "config.example.json")
        self.assertIs(example.writes_enabled, False)
        self.assertEqual(example.write_allow, [])

    async def test_other_device_cannot_inherit_history_even_with_force(self):
        self.db.update_settings(1, {67: 70})
        gw = Gateway(self.cfg, object(), self.db)
        path = self.root / "config.json"
        w = Wizard(gw, None, path=path, link_factory=Mock(side_effect=AssertionError))
        for force in (True, False):
            response = await w.connect(dict(dongle_host="192.168.1.50", dongle_serial="XX00000000",
                                            inverter_serial="0000B00000", force=force))
            self.assertFalse(response["ok"])
        self.assertFalse(path.exists())
        self.assertEqual(gw.owner, "0000A00000")
        with self.assertRaisesRegex(ValueError, "LUXLOCAL_HOME"):
            Gateway(config.Config(inverter_serial="0000B00000"), object(), self.db)

    async def test_lost_config_still_opens_the_setup_for_the_same_inverter_only(self):
        self.db.meta_set("inverter_serial", "0000A00000")
        gw = Gateway(config.Config(), DongleLink(config.Config()), self.db)
        self.assertTrue(gw.needs_setup)
        w = Wizard(gw, None, path=self.root / "config.json", link_factory=Mock(side_effect=AssertionError))
        with patch.object(gw, "use_link", AsyncMock()) as use:
            for serial, ok in (("0000B00000", False), ("0000A00000", True)):
                r = await w.connect(dict(dongle_host="192.168.1.50", dongle_serial="XX00000000", inverter_serial=serial, force=True))
                self.assertEqual(r["ok"], ok)
            use.assert_awaited_once()

    def test_reason_for_not_starting_is_in_the_log(self):
        (self.root / "config.json").write_text('{"writes_enabled": "false"}', encoding="utf-8")
        p = subprocess.run([sys.executable, "-m", "luxlocal"], cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=60,
                           env={**os.environ, "LUXLOCAL_HOME": str(self.root)})
        self.assertEqual(p.returncode, 1)
        self.assertIn("writes_enabled must be a JSON boolean", (self.root / "data" / "luxlocal.log").read_text(encoding="utf-8"))

    def test_old_phase_power_raises_no_current_event(self):
        gw = Gateway(self.cfg, object(), self.db)
        gw.notifier = Mock(breaker_a=25)
        gw.current = Mock()
        gw.current.update.return_value = []
        start_time = 1_800_000_000
        for a in range(233):
            gw.words["input"][a], gw.word_time["input"][a] = 1, start_time
        gw._detect(start_time)
        self.assertEqual(gw.current.update.call_count, 1)
        for a in range(40):
            gw.word_time["input"][a] = start_time + 130
        self.assertTrue(gw.power_stale(start_time + 130))
        gw._detect(start_time + 130)
        self.assertEqual(gw.current.update.call_count, 1)

    def test_expired_load_not_refreshed_by_fast_poll(self):
        gw = Gateway(self.cfg, object(), self.db)
        gw.status["link"] = "online"
        start_time = 1_800_000_000
        for start in (0, 160, 5000):
            for a in range(start, start + 40):
                gw.words["input"][a] = 1
                gw.word_time["input"][a] = start_time
        with patch("luxlocal.gateway.time.time", return_value=start_time):
            first = gw.snapshot()
        for i in range(40):
            gw.word_time["input"][i] = start_time + 130
        gw.status["cycles"] += 1
        with patch("luxlocal.gateway.time.time", return_value=start_time + 130):
            snap = gw.snapshot()
        self.assertEqual(snap["stale_blocks"], ["I160", "I5000"])
        self.assertEqual(snap["block_age_s"]["I160"], 130)
        self.assertEqual(snap["t"], start_time + 130)
        self.assertIn("soc", snap["values"])
        self.assertGreater(len(first["values"]), len(snap["values"]))
        for a in range(160, 200):
            gw.word_time["input"][a] = start_time + 131
        gw.status["cycles"] += 1
        with patch("luxlocal.gateway.time.time", return_value=start_time + 131):
            self.assertEqual(gw.snapshot()["stale_blocks"], ["I5000"])

    def test_undo_is_not_complete_after_one_success_and_one_uncertain_result(self):
        gw = Gateway(self.cfg, object(), self.db)
        for addr in (66, 67, 68):
            self.db.add_event(1, "setting", f"write_H{addr}", "set",
                              dict(addr=addr, old=10, new=20, batch="set", ok=True))
            gw.words["holding"][addr] = 20
        for addr, ok in ((68, True), (67, False)):
            self.db.add_event(2, "setting", f"write_H{addr}", "undo",
                              dict(addr=addr, old=20, new=10, batch="back", undo_of="set", ok=ok))
        row = next(r for r in control.journal(gw) if r["batch"] == "set")
        self.assertFalse(row["undone"] or row["undo"])
        self.assertTrue(row["partial"])
        self.assertEqual(row["remaining"], [66, 67])

    async def test_cancel_at_transport_lock(self):
        link = DongleLink(self.cfg)
        link.dev = Mock()
        link.dev._write_holding_registers = AsyncMock()
        def check():
            raise control.WriteRefused("cancelled")
        async with link.lock:
            pending = asyncio.create_task(link.write_single(67, 75, before_send=check))
            await asyncio.sleep(0)
        with self.assertRaises(control.WriteRefused):
            await pending
        link.dev._write_holding_registers.assert_not_awaited()

    async def test_push_disabled_also_for_manual_delivery(self):
        n = Notifier(self.root / "settings.json", self.root / "push.json", enabled=False)
        n.phones["test"] = {}
        n._post = AsyncMock()
        self.assertIsNotNone(await n.test("test"))
        self.assertEqual(await n._once({}, None, time.time()), 403)
        n._post.assert_not_awaited()
        await n.close()
