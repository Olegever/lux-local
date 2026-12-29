"""One damaged file must not keep the gateway from starting, and a full disk must not look like a lost dongle."""
import asyncio
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_dongle import DONGLE, INVERTER, FakeDongle
from test_installed import GATEWAY, free_port

from luxlocal import auth, backup, config, control, files, gateway as gwmod
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.notify import Notifier
from luxlocal.store import Store, check_mark

ZEROS = b"\0" * 4096                  # what a power cut leaves


def fill(path, n=1):
    with closing(Store(path).db) as db, db:
        db.executemany("insert into events(t,kind,code,text) values(?,'grid','grid_lost','x')", [(i,) for i in range(n)])


def count(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("select count(*) from events where kind='grid'").fetchone()[0]


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def kept(self, name):
        return list(self.dir.rglob(name + ".damaged-*"))


class Settings(Folder):
    def setUp(self):
        super().setUp()
        self.path = self.dir / "config.json"

    def test_last_good_copy_without_permission_to_write(self):
        self.path.write_text('{"dongle_host": "h", "writes_enabled": true, "later": 1}', encoding="utf-8")
        self.assertEqual(config.load_or_recover(self.path)[1], None)
        config.save({"dongle_host": "h2"}, self.path)               # the copy follows
        for bad in (ZEROS, b"", b"[1]", b'{"dongle_host": "x"', b"\xff\xfe"):
            self.path.write_bytes(bad)
            cfg, note = config.load_or_recover(self.path)
            self.assertEqual((cfg.dongle_host, cfg.writes_enabled), ("h2", False), bad)
            self.assertIn("config.json", note)
            self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["later"], 1)
        self.assertTrue(self.kept("config.json"))
        self.assertIsNone(config.load_or_recover(self.path)[1])

    def test_no_copy_starts_the_setup(self):
        self.path.write_bytes(ZEROS)
        cfg, note = config.load_or_recover(self.path)
        self.assertEqual(cfg.dongle_host, "")
        self.assertTrue(note)

    def test_a_wrong_value_is_the_owners_to_see(self):
        self.path.write_text('{"http_port": "x"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            config.load_or_recover(self.path)
        self.assertFalse(self.kept("config.json"))

    def test_notepad_mark(self):
        self.path.write_text('{"dongle_host": "h"}', encoding="utf-8-sig")
        self.assertEqual(config.load(self.path).dongle_host, "h")


class Notifications(Folder):
    def make(self):
        return Notifier(self.dir / "notify.json", self.dir / "push.json")

    def test_damaged_files(self):
        first = self.make()
        self.assertEqual(first.damage, [])
        for name in ("notify.json", "push.json"):
            for bad in (ZEROS, b"", b"[]", b'{"rules": [1], "key": "x"}', b'{"breaker_a": "x", "key": 5}'):
                (self.dir / name).write_bytes(bad)
                n = self.make()
                self.assertEqual(len(n.damage), 1, (name, bad))
                n.public()
                self.assertEqual(self.make().damage, [])
        self.assertTrue(self.kept("push.json"))

    def test_one_bad_phone_leaves_the_key(self):
        self.make()
        p = self.dir / "push.json"
        sec = json.loads(p.read_text(encoding="utf-8"))
        p.write_text(json.dumps({**sec, "phones": {"a": {"endpoint": 1}}}), encoding="utf-8")
        n = self.make()
        self.assertEqual((n.phones, n._sec["key"], len(n.damage)), ({}, sec["key"], 1))

    def test_a_file_that_cannot_be_read_now_is_not_replaced(self):
        self.make()
        before = (self.dir / "push.json").read_bytes()
        with mock.patch.object(files, "read_object", side_effect=PermissionError("busy")):
            self.make()
        self.assertEqual((self.dir / "push.json").read_bytes(), before)


class Token(Folder):
    def test_never_empty(self):
        p = self.dir / "local.token"
        for bad in (b"", b" \n", ZEROS, b"\xff\xfe", b"short"):
            p.write_bytes(bad)
            token = auth.local_token(p)
            self.assertGreater(len(token), 20)
            self.assertEqual(auth.local_token(p), token)
        p.unlink()
        with mock.patch.object(files, "write", side_effect=OSError("full")):
            self.assertGreater(len(auth.local_token(p)), 20)


class Database(Folder):
    def setUp(self):
        super().setUp()
        self.db = self.dir / "luxlocal.db"

    def open(self, **kw):
        store, note = backup.open_store(self.db, **kw)
        store.db.close()
        return note

    def copies(self):
        fill(self.db, 3)
        with closing(Store(self.db).db):
            backup.make(self.db, self.dir / "backup" / "luxlocal-2026-12-27.db")
            backup.make(self.db, self.dir / "backup" / "luxlocal-2026-12-28.db")

    def break_header(self):
        with open(self.db, "r+b") as f:
            f.write(b"\0" * 100)

    def test_sound_one_is_left_alone(self):
        self.copies()
        self.assertIsNone(self.open())
        self.assertEqual((count(self.db), self.kept("luxlocal.db")), (3, []))

    def test_newest_sound_copy(self):
        self.copies()
        (self.dir / "backup" / "luxlocal-2026-12-28.db").write_bytes(b"\1" * 8192)
        self.break_header()
        (self.dir / "luxlocal.db-wal").write_bytes(b"old")
        self.assertIn("2026-12-27", self.open())
        self.assertEqual(count(self.db), 3)
        self.assertTrue(self.kept("luxlocal.db"))
        self.assertEqual([p.name for p in self.dir.glob("*.part*")], [])
        self.assertIsNone(self.open())

    def test_no_copy_starts_empty_and_keeps_the_old_file(self):
        fill(self.db, 3)
        self.break_header()
        self.assertTrue(self.open())
        self.assertEqual((count(self.db), len(self.kept("luxlocal.db"))), (0, 1))

    def test_empty_file_with_copies(self):
        self.copies()
        self.db.write_bytes(b"")
        self.assertTrue(self.open())
        self.assertEqual(count(self.db), 3)

    def test_the_simulator_never_takes_the_real_copies(self):
        self.copies()
        self.break_header()
        self.open(restore=False)
        self.assertEqual(count(self.db), 0)

    def test_restored_automation_only_advises(self):
        with closing((st := Store(self.db)).db):
            st.meta_set("automation", {"limiter": {"mode": "auto"}, "night": {"mode": "off"}})
        self.copies()
        self.break_header()
        store, _ = backup.open_store(self.db)
        with closing(store.db):
            self.assertEqual(store.meta_get("automation"), {"limiter": {"mode": "advise"}, "night": {"mode": "off"}})

    def test_damage_in_the_middle_is_found_after_a_mark(self):
        fill(self.db, 20000)
        self.copies()
        with open(self.db, "r+b") as f:
            for page in range(20, 60):
                f.seek(page * 4096)
                f.write(b"\xee" * 4096)
        self.assertIsNone(self.open())                 # not seen at an ordinary start
        check_mark(self.db).touch()
        self.assertTrue(self.open())
        self.assertEqual(count(self.db), 20003)
        self.assertFalse(check_mark(self.db).exists())

    def test_locked_or_unreadable_is_not_damage(self):
        fill(self.db)
        with mock.patch.object(backup, "Store", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                backup.open_store(self.db)
        self.assertEqual(self.kept("luxlocal.db"), [])

    def test_a_copy_that_does_not_fit_leaves_nothing(self):
        fill(self.db)
        target = self.dir / "backup" / "luxlocal-2026-12-28.db"
        with mock.patch.object(backup.shutil, "disk_usage", return_value=mock.Mock(free=1000)), self.assertRaises(backup.NoRoom):
            backup.make(self.db, target)
        self.assertEqual(list(target.parent.iterdir()), [])


class Link:
    connected = False

    async def connect(self):
        self.connected = True

    async def close(self):
        self.connected = False

    async def read(self, space, addr, count):
        return [time.monotonic_ns() % 50000] * count


class FullDisk(Folder):
    def setUp(self):
        super().setUp()
        cfg = Config(db_path=str(self.dir / "t.db"), input_blocks=[[0, 40]], module_blocks=[], holding_blocks=[[0, 40]], inverter_serial="X")
        self.store = Store(cfg.db_path)
        self.addCleanup(self.store.db.close)
        self.gw = Gateway(cfg, Link(), self.store)
        self.gw.notifier = mock.Mock(breaker_a=None)
        self.enterContext(mock.patch.object(gwmod, "STORAGE_RETRY_S", 0))

    def disk(self, full):
        pages = self.store.db.execute("pragma page_count").fetchone()[0]
        self.store.db.execute(f"pragma max_page_count={pages if full else 1000000}")

    async def tick(self):
        self.gw._due = dict.fromkeys(self.gw._due, 0.0)
        await self.gw._tick()

    def test_readings_go_on_and_events_are_not_lost(self):
        async def go():
            gw = self.gw
            await gw._connect()
            await self.tick()
            self.disk(True)
            for _ in range(100):
                await self.tick()
                gw._event(5.0, "grid", "test", "x" * 500)
            s = gw.snapshot()
            self.assertEqual((s["status"]["link"], s["status"]["storage"]["error"]), ("online", "диск заповнений"))
            self.assertLess(time.time() - s["status"]["last_ok"], 5)
            self.assertIn("журнал", control.blocked_on(gw))
            gw.notifier.push.assert_not_called()                       # too short for a message
            gw.storage["since"] -= 120
            await self.tick()
            self.assertEqual(gw.notifier.push.call_count, 1)
            self.assertTrue(gw._unsaved)
            # a lost dongle during that time is still told apart
            gw._set_link("error", "x")
            self.assertEqual(gw.status["link"], "error")
            gw._set_link("online")

            self.disk(False)
            await self.tick()
            self.assertIsNone(gw.storage)
            self.assertIsNone(gw.snapshot()["status"]["storage"])
            self.assertFalse(gw._unsaved)
            self.assertEqual(gw.notifier.push.call_count, 2)
            codes = [e["code"] for e in self.store.events(0, 9e9)]
            self.assertEqual((codes.count("test"), codes.count("storage_back"), codes.count("link_error")), (100, 1, 1))
        asyncio.run(go())

    def test_damage_at_work_marks_the_file_for_the_next_start(self):
        e = sqlite3.DatabaseError("malformed")
        e.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        self.gw._keep(mock.Mock(side_effect=e))
        self.assertTrue(check_mark(self.store.path).exists())

    def test_our_own_mistake_is_not_hidden(self):
        with self.assertRaises(sqlite3.ProgrammingError):
            self.gw._keep(mock.Mock(side_effect=sqlite3.ProgrammingError("closed")))


class Started(unittest.IsolatedAsyncioTestCase):
    """The whole program with damaged files."""

    async def test_everything_damaged_at_once(self):
        dongle = FakeDongle()
        port = await dongle.start()
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "data" / "backup").mkdir(parents=True)
            (home / "secrets").mkdir()
            conf = {"dongle_host": "127.0.0.1", "dongle_port": port, "dongle_serial": DONGLE, "inverter_serial": INVERTER, "http_port": free_port()}
            (home / "data" / "config.good.json").write_text(json.dumps(conf), encoding="utf-8")
            fill(home / "data" / "backup" / "luxlocal-2026-12-28.db", 2)
            for name in ("config.json", "data/luxlocal.db", "data/notify.json", "data/local.token", "secrets/push.json", "secrets/auth.json"):
                (home / name).write_bytes(ZEROS)
            p = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "luxlocal", cwd=GATEWAY, env={**os.environ, "LUXLOCAL_HOME": str(home)}, stderr=asyncio.subprocess.DEVNULL)
            try:
                async with asyncio.timeout(40):
                    while dongle.reads < 3:
                        self.assertIsNone(p.returncode, "the gateway exited")
                        await asyncio.sleep(0.1)
                    if sys.platform == "win32":
                        (home / "data" / "stop.request").touch()
                    else:
                        p.send_signal(signal.SIGTERM)
                    self.assertEqual(await p.wait(), 0)
            finally:
                if p.returncode is None:
                    p.kill()
                    await p.wait()
            self.assertEqual(count(home / "data" / "luxlocal.db"), 2)
            log = (home / "data" / "luxlocal.log").read_text(encoding="utf-8")
            for name in ("config.json", "luxlocal.db", "notify.json", "push.json", "local.token"):
                self.assertIn(name + " is damaged", log)
            with closing(Store(home / "data" / "luxlocal.db", readonly=True).db) as db:
                self.assertEqual(db.execute("select count(*) from events where code='damaged_file'").fetchone()[0], 4)
        dongle.server.close()

    def run_once(self, home):
        return subprocess.run([sys.executable, "-m", "luxlocal"], cwd=GATEWAY, env={**os.environ, "LUXLOCAL_HOME": str(home)},
                              stderr=subprocess.DEVNULL, timeout=40).returncode

    async def test_the_log_says_why(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            log = home / "data" / "luxlocal.log"
            server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            (home / "config.json").write_text(json.dumps({"http_port": port}), encoding="utf-8")
            (home / "data").mkdir()
            (home / "data" / "stop.request").touch()
            self.assertEqual(await asyncio.to_thread(self.run_once, home), 1)
            self.assertIn(f"port {port} is taken", log.read_text(encoding="utf-8"))
            self.assertTrue((home / "data" / "stop.request").exists())       # meant for the one that runs
            server.close()
            # something nobody thought of: a folder in the place of a file
            (home / "data" / "stop.request").unlink()
            (home / "config.json").write_text(json.dumps({"http_port": free_port()}), encoding="utf-8")
            (home / "data" / "setup.code").mkdir()
            self.assertEqual(await asyncio.to_thread(self.run_once, home), 1)
            self.assertIn("stopped by an error", log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
