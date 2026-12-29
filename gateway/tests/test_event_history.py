import asyncio
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from luxlocal import demo, events
from luxlocal.auth import DemoAuth
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.server import make_app
from luxlocal.store import Store


class PartialGridRestoration(unittest.TestCase):
    def test_reopens_only_missing_phases_when_the_grid_returns(self):
        for missing in ("R", "S", "T", "RS", "ST", "RT"):
            with self.subTest(missing=missing):
                def volts(dead=""):
                    return {f"grid_v_{p.lower()}": 0.0 if p in dead else 230.0 for p in "RST"}

                prev = volts(missing)
                full_outage = volts("RST")
                self.assertEqual(self.codes(prev, full_outage), ["grid_lost"])
                restored = volts(missing)
                self.assertEqual(self.codes(full_outage, restored),
                                 ["grid_back", *(f"phase_{p}_lost" for p in missing)])
                same = volts(missing)
                self.assertEqual(self.codes(restored, same), [])
                self.assertEqual(self.codes(same, volts()), [f"phase_{p}_ok" for p in missing])

    @staticmethod
    def codes(prev, cur):
        return [code for _, code, _, _ in events.detect(None, prev, cur, set(), [])]


class HistoryApi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cfg = demo.configure(Config(db_path=str(Path(directory.name) / "history.db")))
        self.store = Store(cfg.db_path)
        self.addCleanup(self.store.db.close)
        gw = Gateway(cfg, demo.DemoLink(demo.DemoInverter(1_700_000_000)), self.store)
        app = make_app(gw, lambda: Store(cfg.db_path, readonly=True), DemoAuth())
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    async def get(self, path, **params):
        resp = await self.client.get(path, params=params)
        self.assertEqual(resp.status, 200, await resp.text())
        return await resp.json()

    async def test_summary_and_cursor_cover_every_event_at_the_same_timestamp(self):
        with self.store.db:
            self.store.db.executemany(
                "insert into events(t,kind,code,text) values (?,?,?,?)",
                [(200, "warning", "W019", "warning")] * 5001,
            )
        self.store.add_event(100, "warning", "W019", "older")
        self.store.add_event(300, "grid", "grid_lost", "other kind")
        params = {"from": 100, "to": 400, "kinds": "warning", "limit": 5000}
        first = await self.get("/api/events", **params)
        last = first[-1]
        next_page = await self.get("/api/events", **params, before_t=last["t"], before_id=last["id"])
        self.assertEqual([row["id"] for row in first + next_page], list(range(5001, 0, -1)) + [5002])
        self.assertEqual(len(first), 5000)

        summary = await self.get("/api/events/summary", **{"from": 100, "to": 400, "days": "200,300"})
        self.assertEqual({(row["kind"], row["day"]): row["count"] for row in summary},
                         {("warning", None): 1, ("warning", 0): 5001, ("grid", 1): 1})

    async def test_outages_the_inverter_reports_as_warnings_are_not_counted_as_alarms(self):
        for code in ("W016", "W017", "W019"):
            self.store.add_event(100, "warning", code, code)
        span = {"from": 0, "to": 200}
        alarms = await self.get("/api/events", **span, kinds="fault,warning,bms")
        self.assertEqual([row["code"] for row in alarms], ["W019"])
        grid = await self.get("/api/events", **span, kinds="grid,gridcode")
        self.assertEqual(sorted((row["code"], row["kind"]) for row in grid), [("W016", "gridcode"), ("W017", "gridcode")])
        summary = await self.get("/api/events/summary", **span)
        self.assertEqual({row["kind"]: row["count"] for row in summary}, {"gridcode": 2, "warning": 1})

    async def test_text_and_the_live_stream_go_out_gzipped(self):
        for path in ("/", "/api/fields", "/static/app.js", "/static/app.css"):
            resp = await self.client.get(path, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(resp.headers.get("Content-Encoding"), "gzip", path)
            self.assertGreater(len(await resp.read()), 1000, path)          # read() unpacks it
            plain = await self.client.get(path, headers={"Accept-Encoding": "identity"})
            self.assertNotIn("Content-Encoding", plain.headers, path)
        async with self.client.get("/api/live", headers={"Accept-Encoding": "gzip"}) as live:
            self.assertEqual(live.headers.get("Content-Encoding"), "gzip")
            self.assertTrue((await asyncio.wait_for(live.content.readline(), 5)).startswith(b"data: {"))   # not held back

    async def test_seed_includes_outage_that_started_before_the_old_lookback(self):
        day = 86400
        end = 1_700_000_000
        start = end - 7 * day
        lost_at = end - 12 * day
        back_at = end - day
        self.store.add_event(lost_at - 10, "phase", "phase_R_low", "old low phase")
        self.store.add_event(lost_at, "grid", "grid_lost", "grid lost")
        self.store.add_event(lost_at, "backup", "backup_on", "backup on")
        self.store.add_event(back_at, "grid", "grid_back", "grid back")
        self.store.add_event(back_at, "backup", "backup_off", "backup off")
        self.store.add_event(start, "phase", "phase_T_ok", "on the boundary")

        seed = await self.get("/api/events/outage-start", before=start)
        self.assertEqual([(row["code"], row["t"]) for row in seed],
                         [("grid_lost", lost_at), ("backup_on", lost_at)])
        window = await self.get("/api/events", **{"from": start, "to": end, "kinds": "grid,backup"})
        self.assertEqual([(row["code"], row["t"]) for row in reversed(window)],
                         [("grid_back", back_at), ("backup_off", back_at)])

    async def test_seed_preserves_restoration_voltages_and_later_phase_transitions(self):
        for t, kind, code, data in (
            (95, "phase", "phase_R_low", None),
            (100, "grid", "grid_lost", None),
            (110, "grid", "grid_back", {"grid_v_r": 230, "grid_v_s": 0, "grid_v_t": 0}),
            (110, "phase", "phase_S_lost", None),
            (120, "phase", "phase_T_ok", None),
        ):
            self.store.add_event(t, kind, code, code, data)
        seed = await self.get("/api/events/outage-start", before=125)
        self.assertEqual([row["code"] for row in seed], ["grid_back", "phase_S_lost", "phase_T_ok"])
        self.assertEqual(seed[0]["data"], {"grid_v_r": 230, "grid_v_s": 0, "grid_v_t": 0})
