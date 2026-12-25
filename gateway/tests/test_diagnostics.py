"""The problem report may be posted in public: nothing that points at a person or a home may be in it."""
import asyncio, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import TestClient, TestServer

from luxlocal import demo, diagnostics, models
from luxlocal.auth import Auth, DemoAuth
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.notify import Notifier
from luxlocal.server import make_app
from luxlocal.store import Store

# put together here so that no scanner takes them for real ones
DONGLE, INVERTER, MODULE = "BA" + "12345678", "12345" + "E6789", "BATT" + "00112233"
HOST = ".".join(("192", "168", "7", "23"))
LAT, LON = 50.4321, 30.9876
MAC = ":".join(("aa", "bb", "cc", "dd", "ee", "ff"))
TAILNET = ".".join(("pc", "tail1234", "ts", "net"))
SECRET = "s3cr3tT0ken" + "A1b2C3d4E5f6G7h8"


def private_lines():
    home = "/ho" + "me/ivan petrenko/lux"
    win = "C:\\Us" + "ers\\Ivan Petrenko\\lux\\config.json"
    return [
        f"inverter serial mismatch: '{INVERTER}'",
        f"dongle {DONGLE.lower()} at {HOST}:8000 refused, mac {MAC}, also fe80::1c2d:3e4f:5a6b:7c8d",
        f"cannot open {home}/config.json",
        f"PermissionError: [Errno 13] Permission denied: '{win}'",
        f'  File "{home}/gateway/luxlocal/gateway.py", line 12, in run',
        f"GET https://api.open-meteo.com/v1/forecast?latitude={LAT}&longitude={LON} failed",
        f"token={SECRET} password: hunter22 sent to me@example.com from {TAILNET}",
        f"place {LAT}, {LON}; lat={LAT}",
        f"module {MODULE} answered",
        "one-time code for the first password: TVWG-D98Y",
        "wrong password from tailnet:" + ".".join(("100", "77", "1", "2")),
        f"session {SECRET} expired",
    ]


FORBIDDEN = [DONGLE, DONGLE.lower(), INVERTER, MODULE, HOST, str(LAT), str(LON), SECRET, "hunter22", "example.com",
             "petrenko", "Petrenko", "tail1234", "aa:bb:cc", "1c2d:3e4f", "D98Y", "100.77"]


class Scrub(unittest.TestCase):
    def test_nothing_private_is_left(self):
        scrub = diagnostics.Scrubber({"serial": [DONGLE, INVERTER], "host": [HOST]})
        out = "\n".join(scrub(x) for x in private_lines())
        for x in FORBIDDEN:
            self.assertNotIn(x, out)

    def test_what_helps_stays(self):
        scrub = diagnostics.Scrubber({"user": ["lux", "root"]})
        for line in ("2026-12-25 10:11:12,345 WARNING luxlocal.gateway: TransportResponseMismatchError on input40",
                     "model not read, keeping trip2: TimeoutError", "LuxPower Local on http-port 127.0.0.1:48890",
                     "bad block holding320+47: 40 words", "version 3.13.18"):
            self.assertEqual(scrub(line), line)
        self.assertIn('File "gateway.py", line 12', scrub(private_lines()[4]))


class Report(unittest.TestCase):
    def test_the_whole_report(self):
        async def go(d):
            cfg = demo.configure(Config(db_path=str(Path(d) / "t.db")))
            store = Store(cfg.db_path)
            gw = Gateway(cfg, demo.DemoLink(demo.DemoInverter(time.time())), store)
            gw.notifier = Notifier(Path(d) / "n.json", Path(d) / "p.json", enabled=False)
            cfg.dongle_serial, cfg.inverter_serial, cfg.dongle_host = DONGLE, INVERTER, HOST
            gw.automation.cfg["night"].update(lat=LAT, lon=LON, sun="forecast")
            gw.status.update(link="error", detail=private_lines()[0], errors=3)
            store.link_event(time.time(), "error", private_lines()[1])
            log = "".join(f"2026-12-25 10:00:00,000 ERROR luxlocal: {x}\n" for x in private_lines())
            log += f"2026-12-25 10:00:01,000 INFO luxlocal: quiet line with {HOST}\nTraceback after info\n"
            (Path(d) / "luxlocal.log").write_text(log, encoding="utf-8")
            app = make_app(gw, lambda: Store(cfg.db_path, readonly=True), DemoAuth())
            async with TestClient(TestServer(app)) as c:
                r = await c.get("/api/diagnostics")
                text = await r.text()
                self.assertEqual(r.content_type, "text/plain")
                self.assertNotIn("Content-Disposition", r.headers)
                saved = await c.get("/api/diagnostics?download=1")
                self.assertIn("lux-local-report.txt", saved.headers["Content-Disposition"])
            store.db.close()
            for x in FORBIDDEN:
                self.assertNotIn(x, text)
            for x in ("build ", "[inverter]", "state: error", "serial mismatch", "DEMO", "sun for the night advice: forecast"):
                self.assertIn(x, text)
            self.assertNotIn("quiet line", text)
            self.assertNotIn("after info", text)
        with tempfile.TemporaryDirectory() as d:
            asyncio.run(go(d))

    def test_needs_a_login(self):
        async def go(d):
            cfg = Config(db_path=str(Path(d) / "t.db"))
            store = Store(cfg.db_path)
            gw = Gateway(cfg, demo.DemoLink(demo.DemoInverter(time.time())), store)
            gw.notifier = Notifier(Path(d) / "n.json", Path(d) / "p.json", enabled=False)
            app = make_app(gw, lambda: Store(cfg.db_path, readonly=True), Auth(Path(d) / "auth.json", code_file=Path(d) / "c"))
            async with TestClient(TestServer(app)) as c:
                self.assertEqual((await c.get("/api/diagnostics")).status, 401)
            store.db.close()
        with tempfile.TemporaryDirectory() as d:
            asyncio.run(go(d))


class ModelFile(unittest.TestCase):
    """The register file of an unknown model goes to GitHub too."""

    def test_no_serial_numbers(self):
        words = lambda s: {i: w for i, w in enumerate(demo.ascii_words(s))}
        inp = {0: 4, 1: 530, 2: 2300}
        inp.update({5019 + i: w for i, w in words(MODULE + "0000").items()})
        inp.update({200 + i: w for i, w in words(DONGLE).items()})
        swapped = {300 + i: (w >> 8) | ((w & 255) << 8) for i, w in words(MODULE).items()}
        out = models.report({"input": inp, "holding": {7: 0x4142, **swapped, 19: 6}}, "", set())
        self.assertEqual(out, {"input": {"0": 4, "1": 530, "2": 2300}, "holding": {"7": 0x4142, "19": 6}})


if __name__ == "__main__":
    unittest.main()
