"""Changing the inverter has one path with every check in it (control.py), and it is off by default."""
import ast, asyncio, json, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from luxlocal import control, editable
from luxlocal.config import Config, load
from luxlocal.gateway import Gateway
from luxlocal.regmap import default_map
from luxlocal.store import Store


class FakeLink:
    """An inverter in memory. 'stuck' accepts a write and does not keep it."""
    connected = True

    def __init__(self, regs, stuck=False):
        self.regs, self.stuck, self.writes = dict(regs), stuck, []

    async def read(self, space, addr, count):
        return [self.regs[a] for a in range(addr, addr + count)]

    async def write_single(self, addr, value):
        self.writes.append((addr, value))
        if not self.stuck:
            self.regs[addr] = value


class GuardedWritesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def write(self, link, addr, value, expect, enabled=True, allow=(67,), pre=(), model="TriP2-LB-3P"):
        cfg = Config(db_path=str(Path(self.dir.name) / "t.db"), writes_enabled=enabled, write_allow=list(allow), write_model=model)
        st = Store(cfg.db_path)
        self.addCleanup(st.db.close)
        gw = Gateway(cfg, link, st)
        gw.words["holding"].update(link.regs)
        return asyncio.run(control.write_register(gw, addr, value, expect, pre, "test"))

    def test_off_by_default(self):
        self.assertFalse(Config().writes_enabled)
        self.assertEqual(Config().write_allow, [])
        self.assertFalse(load(Path(self.dir.name) / "missing.json").writes_enabled)
        example = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertFalse(example.get("writes_enabled", False))
        link = FakeLink({67: 80})
        with self.assertRaises(control.WriteRefused):
            self.write(link, 67, 90, 80, enabled=False)
        self.assertEqual(link.writes, [])

    def test_other_models_only_read(self):
        for model in ("", "SNA 6000"):
            link = FakeLink({67: 80})
            with self.assertRaises(control.WriteRefused):
                self.write(link, 67, 90, 80, model=model)
            self.assertEqual(link.writes, [])

    def test_flag_registers_change_only_harmless_bits(self):
        for addr, bit, ok in ((21, 7, True), (21, 10, True), (21, 0, False), (21, 4, False), (21, 9, False), (21, 15, False), (120, 1, True), (120, 6, False)):
            now = 0b1000_0011_0001_0001 if addr == 21 else 0
            link = FakeLink({addr: now})
            if ok:
                self.write(link, addr, now ^ 1 << bit, now, allow=(addr,))
                self.assertEqual(link.regs[addr], now ^ 1 << bit)
            else:
                with self.assertRaises(control.WriteRefused):
                    self.write(link, addr, now ^ 1 << bit, now, allow=(addr,))
                self.assertEqual(link.writes, [])

    def test_write_is_confirmed_by_reading_back(self):
        link = FakeLink({67: 80})
        r = self.write(link, 67, 90, 80)
        self.assertTrue(r["ok"])
        self.assertEqual((r["before"], r["readback"], link.writes), (80, 90, [(67, 90)]))

    def test_unconfirmed_write_fails_and_is_not_repeated(self):
        link = FakeLink({67: 80}, stuck=True)
        with self.assertRaises(control.WriteFailed):
            self.write(link, 67, 90, 80)
        self.assertEqual(len(link.writes), 1)

    def test_nothing_is_written_when_the_view_is_stale_or_a_condition_fails(self):
        for kw in ({"expect": 70}, {"expect": 80, "pre": [(21, 1, 1)]}):
            link = FakeLink({67: 80, 21: 0})
            with self.assertRaises(control.WriteRefused):
                self.write(link, 67, 90, **kw)
            self.assertEqual(link.writes, [])

    def test_denied_registers_stay_denied(self):
        for addr in sorted(control.DENY)[:12]:
            link = FakeLink({addr: 0})
            with self.assertRaises(control.WriteRefused):
                self.write(link, addr, 1, 0, allow=(addr,))
            self.assertEqual(link.writes, [])

    def test_a_number_opens_only_what_the_short_list_has(self):
        listed = {default_map()[k].addr for k in editable.BY_KEY}
        for addr in range(700):
            if addr not in listed:
                with self.assertRaises(control.WriteRefused):
                    control.check_policy(Config(writes_enabled=True, write_allow=[addr], write_model="TriP2-LB-3P"), default_map(), addr, 1, 1)
        link = FakeLink({66: 50})
        with self.assertRaises(control.WriteRefused):              # 200 kW: the map would allow it, the short list does not
            self.write(link, 66, 2000, 50, allow=(66,))
        self.assertEqual(link.writes, [])

    def test_a_group_opens_only_its_own_bits(self):
        for group, bit, ok in (("ac_charge", 7, True), ("ac_charge", 10, False), ("ac_charge", 11, False), ("forced_discharge", 10, True), ("forced_discharge", 7, False)):
            link = FakeLink({21: 0})
            if ok:
                self.write(link, 21, 1 << bit, 0, allow=(group,))
            else:
                with self.assertRaises(control.WriteRefused):
                    self.write(link, 21, 1 << bit, 0, allow=(group,))
            self.assertEqual(len(link.writes), int(ok))

    def test_undo_may_bring_back_a_value_outside_the_short_list(self):
        cfg = Config(writes_enabled=True, write_allow=[66], write_model="TriP2-LB-3P")
        with self.assertRaises(control.WriteRefused):
            control.check_policy(cfg, default_map(), 66, 200, 50)
        control.check_policy(cfg, default_map(), 66, 200, 50, limits=False)

    def test_not_written_until_the_inverter_has_named_its_model(self):
        """A remembered model proves nothing: the inverter behind the dongle may have been changed."""
        class Real(FakeLink):
            identify, connected, answers = True, False, False

            async def connect(self):
                self.connected = True

            async def read(self, space, addr, count):
                if addr in (7, 19) and not self.answers:
                    raise ValueError("refused")
                return await super().read(space, addr, count)

        link = Real({7: int.from_bytes(b"GB", "little"), 8: int.from_bytes(b"aA", "little"), 19: 1, 67: 80})
        cfg = Config(db_path=str(Path(self.dir.name) / "t.db"), writes_enabled=True, write_allow=[67], write_model="TriP2-LB-3P")
        st = Store(cfg.db_path)
        self.addCleanup(st.db.close)
        st.update_settings(1.0, link.regs)
        gw = Gateway(cfg, link, st)
        self.assertTrue(gw.recognised)

        async def body():
            await gw._connect()
            with self.assertRaises(control.WriteRefused):
                await control.write_register(gw, 67, 90, 80)
            self.assertEqual(link.writes, [])
            link.answers = True
            await gw._connect()
            await control.write_register(gw, 67, 90, 80)
        asyncio.run(body())
        self.assertEqual(link.writes, [(67, 90)])

    def test_one_path_to_the_inverter(self):
        callers = {"write_single": set(), "_write_holding_registers": set()}
        for f in (ROOT / "luxlocal").rglob("*.py"):
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                    if n.func.attr in callers:
                        callers[n.func.attr].add(f.name)
                    self.assertNotIn(n.func.attr, ("write_parameters", "write_named_parameters", "_write_registers"), f.name)
        self.assertEqual(callers, {"write_single": {"control.py"}, "_write_holding_registers": {"link.py"}})


if __name__ == "__main__":
    unittest.main()
