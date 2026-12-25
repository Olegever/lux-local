"""First run: the setup page, the one-time code and the https listener for the home network."""
import asyncio, datetime as dt, json, socket, ssl, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import aiohttp
from aiohttp import web

from luxlocal import auth as au, config, lan, notify, wizard
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.link import DongleLink
from luxlocal.server import make_app
from luxlocal.store import Store

PW = "чотири випадкові слова 7"
PAGE = {"X-Lux-Page": "1"}
FAST = {"n": 2 ** 4, "r": 8, "p": 1}
GOOD = {"dongle_host": "192.168.1.50", "dongle_serial": "XX00000000", "inverter_serial": "0000A00000"}


def home(n):
    """A made-up address of a home network."""
    return f"192.168.1.{n}"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeDongle(DongleLink):
    """One slot, as the real one: a second connection while one is open is refused."""
    open_now, most, answer, ident = 0, 0, "0000A00000", {7: 0x4247, 8: 0x4161, 19: 1}

    async def connect(self):
        cls = type(self)
        if cls.open_now:
            raise ConnectionError("busy")
        cls.open_now += 1
        cls.most = max(cls.most, cls.open_now)
        self.dev = True
        if self.cfg.inverter_serial != cls.answer:
            raise RuntimeError("inverter serial mismatch")

    async def close(self):
        if self.dev:
            type(self).open_now -= 1
        self.dev = None

    async def read(self, space, addr, count):
        await asyncio.sleep(0)
        sn = {2 + i: int.from_bytes(self.answer.encode()[2 * i:2 * i + 2], "little") for i in range(5)}
        words = {**self.ident, **sn, 67: 80, 225: 4321} if space == "holding" else {a + 113: w for a, w in sn.items()}
        return [words.get(a, 0) for a in range(addr, addr + count)]


class Case(unittest.TestCase):
    def run_app(self, body, lan_on=True, run_gateway=False, **settings):
        async def go(d):
            d = Path(d)
            FakeDongle.open_now = FakeDongle.most = 0
            cfg = Config(db_path=str(d / "t.db"), lan_port=free_port(), **settings)
            st = Store(cfg.db_path)
            self.gw = gw = Gateway(cfg, FakeDongle(cfg), st)
            gw.notifier = notify.Notifier(d / "n.json", d / "s.json")
            self.auth = au.Auth(d / "auth.json", code_file=d / "setup.code")
            self.site = lan.LanSite(cfg.lan_port, d / "secrets", host="127.0.0.1")
            self.wiz = wizard.Wizard(gw, self.site, d / "config.json", link_factory=FakeDongle)
            self.dir = d
            runner = web.AppRunner(make_app(gw, lambda: Store(cfg.db_path, readonly=True), self.auth, self.wiz), shutdown_timeout=1)
            await runner.setup()
            plain = free_port()
            await web.TCPSite(runner, "127.0.0.1", plain).start()
            self.site.runner = runner
            if lan_on:
                self.assertTrue(await self.site.start())
            self.http, self.https = f"http://127.0.0.1:{plain}", f"https://127.0.0.1:{cfg.lan_port}"
            job = asyncio.create_task(gw.run()) if run_gateway else None
            no_check = aiohttp.TCPConnector(ssl=False)
            try:
                async with aiohttp.ClientSession(connector=no_check, cookie_jar=aiohttp.DummyCookieJar()) as c:
                    await body(c)
            finally:
                gw.stop()
                if job:
                    await asyncio.wait_for(job, 5)
                await runner.cleanup()
                st.db.close()
        with mock.patch.object(au, "SCRYPT", FAST), tempfile.TemporaryDirectory() as d:
            asyncio.run(go(d))

    async def post(self, c, url, b, **h):
        return await c.post(url, json=b, headers={**PAGE, **h})

    async def login(self, c, base=None):
        if not self.auth.configured:
            await self.auth.setup(PW, "local")
        r = await self.post(c, (base or self.http) + "/api/auth/login", {"password": PW})
        self.assertEqual(r.status, 200)
        return {"Cookie": f"{au.COOKIE}={r.cookies[au.COOKIE].value}"}


class CodeTest(Case):
    def test_first_password_from_the_home_network_needs_the_code(self):
        async def body(c):
            s = await (await c.get(self.https + "/api/auth/status")).json()
            self.assertEqual((s["can_setup"], s["code"]), (True, True))
            code = (self.dir / "setup.code").read_text().strip()
            setup = self.https + "/api/auth/setup"
            for bad in ({}, {"code": ""}, {"code": "AAAA-AAAA"}, {"code": None}):
                self.assertEqual((await self.post(c, setup, {"password": PW, **bad})).status, 403, bad)
            # headers of a proxy change nothing on this listener
            forged = {"Tailscale-User-Login": "me@example.com", "X-Forwarded-For": "100.77.1.2"}
            self.assertEqual((await self.post(c, setup, {"password": PW}, **forged)).status, 403)
            self.assertFalse(self.auth.configured)
            self.auth.limiter.fails.clear()
            r = await self.post(c, setup, {"password": PW, "code": code.lower().replace("-", " ")})
            self.assertEqual(r.status, 200)
            self.assertFalse((self.dir / "setup.code").exists())
            self.assertEqual((await self.post(c, setup, {"password": PW + "2", "code": code})).status, 409)
        self.run_app(body)

    def test_guessing_the_code_is_limited_and_changes_it(self):
        async def body(c):
            self.auth.ensure_code()
            first = self.auth._code
            for i in range(au.FREE_TRIES):
                with self.assertRaises(au.AuthError):
                    await self.auth.setup(PW, "lan", "WRONG", "lan:" + home(9))
            with self.assertRaises(au.AuthError) as e:
                await self.auth.setup(PW, "lan", first, "lan:" + home(9))
            self.assertEqual(e.exception.status, 429)
            for i in range(au.CODE_TRIES):
                with self.assertRaises(au.AuthError):
                    await self.auth.setup(PW, "lan", "WRONG", f"lan:{home(i + 10)}")
            self.assertNotEqual(self.auth._code, first)
            self.assertFalse(self.auth.configured)
        self.run_app(body)

    def test_this_pc_needs_no_code(self):
        async def body(c):
            self.assertNotIn("code", await (await c.get(self.http + "/api/auth/status")).json())
            self.assertEqual((await self.post(c, self.http + "/api/auth/setup", {"password": PW})).status, 200)
        self.run_app(body)


class LanTest(Case):
    def test_home_network_needs_a_login_and_a_known_name(self):
        async def body(c):
            await self.auth.setup(PW, "local")
            self.assertEqual((await c.get(self.https + "/api/state")).status, 401)
            token = {"X-Lux-Token": (self.dir / "local.token").read_text().strip()}
            self.assertEqual((await c.get(self.https + "/api/state", headers=token)).status, 401)
            self.assertEqual((await self.post(c, self.https + "/api/control/write", {}, **token)).status, 403)
            me = await self.login(c, self.https)
            self.assertEqual((await c.get(self.https + "/api/state", headers=me)).status, 200)
            for host, want in (("evil.test", 403), (home(20) + ":48891", 200), (socket.gethostname().split(".")[0] + ".local", 200),
                               (socket.gethostname().split(".")[0] + ".evil.test", 403)):
                self.assertEqual((await c.get(self.https + "/api/state", headers={**me, "Host": host})).status, want, host)
        self.run_app(body, **GOOD)

    def test_public_address_behind_a_forwarded_port_is_the_internet(self):
        class Tr:
            def __init__(self, ip): self.ip = ip
            def get_extra_info(self, k): return {"sslcontext": object(), "peername": (self.ip, 5)}.get(k)
        for ip, want in ((home(7), "lan"), ("10.0.0." + "7", "lan"), ("203.0.114.7", "public"), ("100.77.1.2", "public")):
            req = mock.Mock(transport=Tr(ip), headers={"Host": "127.0.0.1", "Tailscale-User-Login": "x", "X-Forwarded-For": "100.77.1.2"})
            self.assertEqual((au.origin_of(req), au.client_key(req)), (want, f"{want}:{ip}"))

    def test_switch(self):
        async def body(c):
            me = await self.login(c)
            r = await self.post(c, self.http + "/api/setup/lan", {"on": True}, **me)
            self.assertEqual((r.status, (await r.json())["lan"]["on"]), (200, True))
            self.assertTrue(json.loads((self.dir / "config.json").read_text())["lan_enabled"])
            live = await c.get(self.https + "/api/live", headers=me)
            await live.content.readline()
            r = await self.post(c, self.https + "/api/setup/lan", {"on": False}, **me)
            self.assertEqual(r.status, 400)                              # not from the network itself
            r = await self.post(c, self.http + "/api/setup/lan", {"on": False}, **me)
            self.assertEqual((await r.json())["lan"]["on"], False)
            self.gw._notify()
            await asyncio.wait_for(live.content.read(), 3)               # an open page is cut off as well
            with self.assertRaises(aiohttp.ClientConnectorError):
                async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False)) as other:
                    await other.get(self.https + "/login")
            self.wiz.lan_forced = True
            self.assertEqual((await self.post(c, self.http + "/api/setup/lan", {"on": False}, **me)).status, 400)
        self.run_app(body, lan_on=False)

    def test_taken_port_leaves_the_page_on_this_pc_working(self):
        async def body(c):
            me = await self.login(c)
            with socket.socket() as s:
                s.bind(("127.0.0.1", self.site.port))
                s.listen()
                r = await self.post(c, self.http + "/api/setup/lan", {"on": True}, **me)
                self.assertEqual(r.status, 400)
            self.assertFalse(self.gw.cfg.lan_enabled)
            self.assertEqual((await c.get(self.http + "/api/setup", headers=me)).status, 200)
        self.run_app(body, lan_on=False)

    def test_certificate_is_kept_and_renewed_with_the_same_key(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cert, key, pin = lan.certificate(d, [home(20)])
            ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(cert, key)
            first = cert.read_bytes()
            self.assertEqual(lan.certificate(d, [home(20), "172.17.0." + "1"])[2], pin)
            self.assertEqual(cert.read_bytes(), first)
            later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=lan.DAYS - 10)
            self.assertEqual(lan.certificate(d, [home(20)], later)[2], pin)
            second = cert.read_bytes()
            self.assertNotEqual(second, first)
            self.assertEqual(lan.certificate(d, [home(21)], later)[2], pin)
            self.assertNotEqual(cert.read_bytes(), second)
            if sys.platform != "win32":
                self.assertEqual(key.stat().st_mode & 0o077, 0)


class WizardTest(Case):
    def test_first_run_opens_the_setup_page_and_ends_with_data(self):
        async def body(c):
            me = await self.login(c)
            r = await c.get(self.http + "/", headers=me, allow_redirects=False)
            self.assertEqual((r.status, r.headers["Location"]), (302, "/setup"))
            self.assertEqual((await c.get(self.http + "/setup", headers=me)).status, 200)
            self.assertEqual((await c.get(self.http + "/setup")).status, 401)
            self.assertEqual(self.gw.status["link"], "setup")
            (self.dir / "config.json").write_text('{"http_port": 48890, "later": 1}')
            r = await self.post(c, self.http + "/api/setup/connect", {**GOOD, "dongle_serial": " xx00000000 "}, **me)
            self.assertEqual(await r.json(), {"ok": True, "checked": True, "model_known": True})
            self.assertEqual(json.loads((self.dir / "config.json").read_text()), {"http_port": 48890, "later": 1, **GOOD, "language": "en"})      # whoever sets it up chooses the language
            for _ in range(100):
                if self.gw.status["cycles"]:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual((self.gw.status["link"], FakeDongle.open_now, FakeDongle.most), ("online", 1, 1))
            self.assertEqual((await c.get(self.http + "/", headers=me)).status, 200)
        self.run_app(body, run_gateway=True)

    def test_failed_check_saves_nothing_and_the_old_link_comes_back(self):
        async def body(c):
            me = await self.login(c)
            for _ in range(100):
                if self.gw.status["cycles"]:
                    break
                await asyncio.sleep(0.05)
            r = await self.post(c, self.http + "/api/setup/connect", {**GOOD, "inverter_serial": "0000B00000"}, **me)
            j = await r.json()
            self.assertFalse(j["ok"])
            self.assertIn("another serial number", j["error"])
            self.assertFalse((self.dir / "config.json").exists())
            self.assertEqual(self.gw.cfg.inverter_serial, GOOD["inverter_serial"])
            n = self.gw.status["cycles"]
            for _ in range(100):
                if self.gw.status["cycles"] > n:
                    break
                await asyncio.sleep(0.1)
            self.assertEqual((self.gw.link.connected, FakeDongle.open_now, FakeDongle.most), (True, 1, 1))
        self.run_app(body, run_gateway=True, fast_period=0.2, **GOOD)

    def test_save_without_a_check(self):
        async def body(c):
            me = await self.login(c)
            FakeDongle.open_now = 1                                      # does not answer
            r = await self.post(c, self.http + "/api/setup/connect", GOOD, **me)
            self.assertFalse((await r.json())["ok"])
            r = await self.post(c, self.http + "/api/setup/connect", {**GOOD, "force": True}, **me)
            self.assertEqual(await r.json(), {"ok": True, "checked": False})
            self.assertFalse(self.gw.needs_setup)
        self.run_app(body)

    def test_bad_values_and_the_internet_are_refused(self):
        async def body(c):
            me = await self.login(c)
            url = self.http + "/api/setup/connect"
            for bad in ({"dongle_host": "8.8.8.8"}, {"dongle_host": "127.0.0.1"}, {"dongle_host": "192.168.1"}, {"dongle_host": "http://x/"},
                        {"dongle_host": ""}, {"dongle_serial": "123"}, {"inverter_serial": "АБВГ000000"}, {"inverter_serial": None}):
                self.assertEqual((await self.post(c, url, {**GOOD, **bad}, **me)).status, 400, bad)
            funnel = {"Host": "pc.example.ts.net:8443", "X-Forwarded-For": "203.0.113.7", "Tailscale-Funnel-Request": "?1"}
            for path in ("connect", "scan", "lan"):
                self.assertEqual((await self.post(c, f"{self.http}/api/setup/{path}", GOOD, **me, **funnel)).status, 403)
                self.assertEqual((await self.post(c, f"{self.http}/api/setup/{path}", GOOD)).status, 401)
            self.assertFalse((self.dir / "config.json").exists())
        self.run_app(body)

    def test_scan(self):
        async def body(c):
            self.gw.cfg.dongle_port = 8000
            seen = []

            async def fake(host, port, timeout):
                seen.append(host)
                return host == home(50)
            with mock.patch.object(lan, "addresses", lambda: [home(20)]), mock.patch.object(wizard, "open_port", fake):
                self.assertEqual(await self.wiz.scan(), {"found": [home(50)], "nets": [home(0) + "/24"]})
                self.assertEqual((len(seen), home(20) in seen), (253, False))
                seen.clear()
                self.gw.cfg.dongle_host, self.gw.link.dev = home(50), True
                self.assertEqual((await self.wiz.scan())["found"], [home(50)])
                self.assertNotIn(home(50), seen)                   # the dongle in use is left alone
                self.gw.link.dev = None
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                s.listen()
                self.assertTrue(await wizard.open_port("127.0.0.1", s.getsockname()[1], 1))
            self.assertFalse(await wizard.open_port("127.0.0.1", free_port(), 1))
        self.run_app(body)


class MovedTest(Case):
    """The router gave the dongle another address."""
    OLD, NEW, OTHER_HOST = home(50), home(77), home(60)

    def network(self, open_hosts):
        """The dongle answers at NEW only; open_hosts have its port open."""
        case, seen = self, []

        class Dongle(FakeDongle):
            async def connect(self):
                seen.append(self.cfg.dongle_host)
                if self.cfg.dongle_host != case.NEW:
                    raise ConnectionError("nobody there")
                await super().connect()

        async def fake(host, port, timeout):
            return host in open_hosts
        return Dongle, seen, mock.patch.object(lan, "addresses", lambda: [home(20)]), mock.patch.object(wizard, "open_port", fake)

    def moved(self, open_hosts, check, **settings):
        dongle, seen, *patches = self.network(open_hosts)

        async def body(c):
            self.wiz.link_factory = dongle
            self.gw.link = dongle(self.gw.cfg)
            await check(seen)
        with patches[0], patches[1]:
            self.run_app(body, **{**GOOD, "dongle_host": self.OLD, **settings})

    def saved(self):
        p = self.dir / "config.json"
        return json.loads(p.read_text()).get("dongle_host") if p.exists() else None

    def test_gateway_finds_the_dongle_and_reads_again(self):
        async def check(seen):
            async def no_pause(gw, s):
                await asyncio.sleep(0.01)
            with mock.patch.object(Gateway, "_sleep", no_pause):
                self.gw.finder = self.wiz.follow
                job = asyncio.create_task(self.gw.run())
                for _ in range(300):
                    if self.gw.status["cycles"]:
                        break
                    await asyncio.sleep(0.02)
                self.gw.stop()
                await asyncio.wait_for(job, 5)
            self.assertEqual((self.gw.cfg.dongle_host, self.saved()), (self.NEW, self.NEW))
            self.assertEqual(seen[:wizard.SEARCH_AFTER], [self.OLD] * wizard.SEARCH_AFTER)
            self.assertEqual(type(self.gw.link).most, 1)
            self.assertIn("dongle_moved", [e["code"] for e in self.gw.store.events(0, 9e9)])
        self.moved({self.OTHER_HOST, self.NEW}, check)

    def test_another_inverter_is_never_taken_and_searches_are_apart(self):
        async def check(seen):
            self.assertFalse(await self.wiz.follow(wizard.SEARCH_AFTER - 1))
            self.assertEqual(seen, [])
            self.assertFalse(await self.wiz.follow(wizard.SEARCH_AFTER))
            self.assertEqual(seen, [self.NEW])                   # it answers, but with another serial number
            self.assertFalse(await self.wiz.follow(wizard.SEARCH_AFTER + 1))
            self.assertEqual(len(seen), 1)                       # not again before the pause is over
            self.assertEqual((self.gw.cfg.dongle_host, self.saved(), FakeDongle.open_now), (self.OLD, None, 0))
        self.moved({self.NEW}, check, inverter_serial="0000B00000")

    def test_a_name_instead_of_an_address_is_left_alone(self):
        async def check(seen):
            self.assertFalse(await self.wiz.follow(wizard.SEARCH_AFTER))
            self.assertEqual(seen, [])
        self.moved({self.NEW}, check, dongle_host="dongle.lan")

    def test_settings_saved_during_the_search_win(self):
        async def check(seen):
            scan = self.wiz.scan

            async def scan_and_save():
                got = await scan()
                self.gw.cfg.dongle_host = self.OTHER_HOST
                return got
            self.wiz.scan = scan_and_save
            self.assertFalse(await self.wiz.follow(wizard.SEARCH_AFTER))
            self.assertEqual((seen, self.saved()), ([], None))
        self.moved({self.NEW}, check)

    def test_scan_looks_in_the_network_of_the_old_address(self):
        async def check(seen):
            with mock.patch.object(lan, "addresses", lambda: ["172.17.0." + "2"]):      # inside Docker's own network
                self.assertEqual((await self.wiz.scan())["found"], [self.NEW])
        self.moved({self.NEW}, check)


class ModelTest(Case):
    OTHER = {7: 0x4142, 8: 0x4344, 19: 12}

    async def cycles(self, n=1):
        for _ in range(200):
            if self.gw.status["cycles"] >= n:
                return
            await asyncio.sleep(0.05)
        self.fail("no data")

    def test_inverter_without_a_map_shows_raw_registers_only(self):
        async def body(c):
            me = await self.login(c)
            r = await self.post(c, self.http + "/api/setup/connect", GOOD, **me)
            self.assertIs((await r.json())["model_known"], False)
            await self.cycles(6)
            s = await (await c.get(self.http + "/api/state", headers=me)).json()
            self.assertEqual((s["profile"], s["recognised"], s["values"], s["settings"], s["alarms"]), ("raw", False, {}, {}, []))
            self.assertEqual((await (await c.get(self.http + "/api/fields", headers=me)).json())["fields"], [])
            self.assertIn("raw.js", await (await c.get(self.http + "/", headers=me)).text())
            self.assertEqual({e["kind"] for e in self.gw.store.events(0, 9e9)} - {"link"}, set())
            self.assertTrue(self.gw.store.latest_frames("input"))        # kept for a later map
            rep = await (await c.get(self.http + "/api/report", headers=me)).json()
            self.assertEqual(rep["type_code"], 12)
            self.assertIn("67", rep["holding"])
            for a in ("2", "3", "4", "5", "6", "225"):
                self.assertNotIn(a, rep["holding"])
            for a in range(115, 120):
                self.assertNotIn(str(a), rep["input"])
        with mock.patch.object(FakeDongle, "ident", self.OTHER):
            self.run_app(body, run_gateway=True, fast_period=0.05)

    def test_owner_may_look_through_another_map_but_never_write(self):
        from luxlocal import control

        async def body(c):
            me = await self.login(c)
            await self.cycles()
            self.assertEqual((await self.post(c, self.http + "/api/setup/model", {"model": "nope"}, **me)).status, 400)
            r = await self.post(c, self.http + "/api/setup/model", {"model": "trip2"}, **me)
            self.assertEqual(await r.json(), {"profile": "trip2", "recognised": False})
            self.assertIn("app.js", await (await c.get(self.http + "/", headers=me)).text())
            self.assertTrue(self.gw.map.fields)
            with self.assertRaises(control.WriteRefused) as e:
                await control.write_register(self.gw, 67, 90, 80, (), "test")
            self.assertIn("моделі", str(e.exception))
            await self.post(c, self.http + "/api/setup/model", {"model": "auto"}, **me)
            self.assertEqual(self.gw.profile, "raw")
        with mock.patch.object(FakeDongle, "ident", self.OTHER):
            self.run_app(body, run_gateway=True, writes_enabled=True, write_allow=[67], **GOOD)

    def test_known_inverter_is_recognised_before_the_first_connection_too(self):
        async def body(c):
            self.assertEqual((self.gw.profile, self.gw.recognised), (None, False))
            self.gw.store.update_settings(1.0, FakeDongle.ident)
            again = Gateway(self.gw.cfg, FakeDongle(self.gw.cfg), self.gw.store)
            self.assertEqual((again.profile, again.recognised), ("trip2", True))
            again.words["holding"][19] = 12
            again.set_model()
            self.assertEqual(again.profile, "raw")
        self.run_app(body, **GOOD)


if __name__ == "__main__":
    unittest.main()
