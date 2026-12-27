import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
import zlib
from contextlib import closing
from pathlib import Path
from unittest import mock

from luxlocal import backup
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.link import ReplayLink
from luxlocal.store import Store


BLOCKS = [[0, 1], [60, 1]]
LOCAL_NOON = time.mktime((2026, 12, 27, 12, 0, 0, 0, 0, -1))


def make_history(path):
    payload = zlib.compress(json.dumps({"input_blocks": {"0": [16], "60": [0]}}).encode())
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("create table samples(t real, payload blob, ok integer)")
        db.executemany("insert into samples values(?,?,1)", [(t, payload) for t in (10, 20, 30)])
        db.execute("create table config(t real, addr integer, words text, error text)")


class FailingLink:
    connected = False

    async def connect(self):
        raise OSError("dongle is offline")

    async def close(self):
        pass


class DailyBackup(unittest.IsolatedAsyncioTestCase):
    async def test_one_daily_copy_while_connect_always_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "backup"
            store = Store(Path(tmp) / "luxlocal.db")
            with closing(store.db):
                store.add_frames(1, "input", {0: [42]})
                gateway = Gateway(Config(), FailingLink(), store)
                due_at = backup.due
                target = due_at(folder, LOCAL_NOON)
                checked_again = asyncio.Event()

                def check(f):
                    if target.exists():
                        checked_again.set()
                    return due_at(f, LOCAL_NOON)

                with (mock.patch.object(backup, "CHECK_PERIOD", 0.01),
                      mock.patch.object(backup, "due", side_effect=check),
                      mock.patch.object(backup, "make", wraps=backup.make) as make):
                    task = asyncio.create_task(gateway.run())
                    try:
                        await asyncio.wait_for(checked_again.wait(), timeout=5)
                    finally:
                        gateway.stop()
                        await task
                    make.assert_called_once_with(store.path, target)
                self.assertEqual(gateway.status["link"], "error")
                self.assertEqual(gateway.status["cycles"], 0)
                self.assertEqual(list(folder.iterdir()), [target])
                with closing(Store(target, readonly=True).db) as copy:
                    self.assertEqual(copy.execute("select t from frames").fetchall(), [(1.0,)])

    async def test_replay_with_shared_data_directory_leaves_real_copies_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            source = data / "lan.db"
            make_history(source)
            folder = data / "backup"
            folder.mkdir()
            before = {f"luxlocal-2026-12-{day}.db": bytes([day]) for day in (24, 25, 26)}
            for name, content in before.items():
                (folder / name).write_bytes(content)

            cfg = Config(input_blocks=BLOCKS, module_blocks=[], holding_blocks=[])
            store = Store(data / "sim.db")
            with closing(store.db):
                gateway = Gateway(cfg, ReplayLink(cfg, source), store)
                target = backup.due(folder, LOCAL_NOON)

                async def stop_after_cycle():
                    gateway.stop()

                with (mock.patch.object(gateway, "_sleep_until_due", side_effect=stop_after_cycle),
                      mock.patch.object(backup, "due", return_value=target) as due):
                    await asyncio.wait_for(gateway.run(), timeout=5)
                    if gateway.automation._hours is not None:
                        await gateway.automation._hours
                    due.assert_not_called()
                self.assertGreaterEqual(gateway.status["cycles"], 1)
                self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
