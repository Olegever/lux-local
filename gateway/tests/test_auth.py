import asyncio, json, os, sys, tempfile, types, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aiohttp import DummyCookieJar
from aiohttp.test_utils import TestClient, TestServer

from luxlocal import auth as au, notify
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.server import OPEN_GET, OPEN_POST, make_app
from luxlocal.store import Store

PW = "чотири випадкові слова 7"
PAGE = {"X-Lux-Page": "1"}
HOST = "pc.example.ts.net:8443"
FUNNEL = {"Host": HOST, "X-Forwarded-For": "203.0.113.7", "X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https", "Tailscale-Funnel-Request": "?1"}
TAILNET = {"Host": HOST, "X-Forwarded-For": "100.77.1.2", "X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https", "Tailscale-User-Login": "me@example.com"}
FAST = {"n": 2 ** 4, "r": 8, "p": 1}


class Case(unittest.TestCase):
    def run_app(self, body):
        async def go(d):
            d = Path(d)
            cfg = Config(db_path=str(d / "t.db"))
            st = Store(cfg.db_path)
            gw = Gateway(cfg, types.SimpleNamespace(connected=False), st)
            gw.words["holding"].update({225: 4321, 83: 1})
            gw.notifier = notify.Notifier(d / "n.json", d / "s.json")
            auth = au.Auth(d / "auth.json")
            app = make_app(gw, lambda: Store(cfg.db_path, readonly=True), auth)
            self.gw, self.auth, self.app, self.dir = gw, auth, app, d
            try:
                async with TestClient(TestServer(app), cookie_jar=DummyCookieJar()) as c:     # each request says who it is
                    await body(c)
            finally:
                st.db.close()
        with mock.patch.object(au, "SCRYPT", FAST), tempfile.TemporaryDirectory() as d:
            asyncio.run(go(d))

    async def enter(self, c, path="/api/auth/login", pw=PW, where=TAILNET, **b):
        r = await c.post(path, json={"password": pw, **b}, headers={**PAGE, **where})
        m = r.cookies.get(au.COOKIE)
        return r, ({"Cookie": f"{au.COOKIE}={m.value}"} if m and m.value else {})


class GuardTest(Case):
    def test_every_address_refuses_without_login(self):
        async def body(c):
            seen = 0
            for configured in (False, True):
                if configured:
                    await self.auth.setup(PW, "local")
                routes = {(r.method, r.resource.canonical) for r in self.app.router.routes()}
                self.assertGreater(len(routes), 30)
                for method, path in routes | {("GET", "/nothing"), ("GET", "/api/nothing"), ("PUT", "/api/state"), ("DELETE", "/"), ("OPTIONS", "/api/state"),
                                              ("GET", "/static/app.js"), ("GET", "/static/index.html"), ("GET", "/static/login.html"), 
                                              ("GET", "/API/state"), ("GET", "/api/state/"), ("GET", "/api%2Fstate")}:
                    if path in (OPEN_GET if method in ("GET", "HEAD") else OPEN_POST):
                        continue
                    for where in ({}, FUNNEL, TAILNET):
                        for extra in ({}, PAGE, {"Cookie": au.COOKIE + "=made-up"}, {"X-Lux-Token": "made-up"}):
                            r = await c.request(method, path, headers={**where, **extra}, allow_redirects=False)
                            if path == "/" and method in ("GET", "HEAD"):
                                self.assertEqual((r.status, r.headers["Location"]), (302, "/login"))
                            else:
                                self.assertIn(r.status, (401, 403), (method, path, where, extra))
                                if method != "HEAD":
                                    self.assertIn((await r.json())["error"], ("login", "forbidden"))
                            seen += 1
            self.assertGreater(seen, 500)
        self.run_app(body)

    def test_open_pages_tell_nothing(self):
        async def body(c):
            await self.auth.setup(PW, "local")
            for p in OPEN_GET:
                r = await c.get(p, headers=FUNNEL)
                self.assertEqual(r.status, 200, p)
                self.assertEqual((r.headers["X-Frame-Options"], r.headers["Server"]), ("DENY", "web"))
                self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
            self.assertEqual(await (await c.get("/api/auth/status", headers=FUNNEL)).json(), {"configured": True, "inside": False, "can_setup": False})
        self.run_app(body)

    def test_logged_in_page_works(self):
        async def body(c):
            _, me = await self.enter(c, "/api/auth/setup")
            h = {**FUNNEL, **me}
            for p in ("/", "/sw.js", "/static/app.js", "/api/state", "/api/fields", "/api/codes", "/api/events", "/api/link", "/api/raw", "/api/settings/history", "/api/notify", "/api/history?keys=soc"):
                self.assertEqual((await c.get(p, headers=h)).status, 200, p)
            self.assertEqual((await c.get("/login", headers=h, allow_redirects=False)).status, 302)
            self.assertEqual((await c.get("/api/nothing", headers=h)).status, 404)
        self.run_app(body)

    def test_changes_need_our_page(self):
        async def body(c):
            _, me = await self.enter(c, "/api/auth/setup")
            url, ok = "/api/notify/settings", {**TAILNET, **me, **PAGE}
            for bad in ({**TAILNET, **me}, {**ok, "Origin": "https://evil.test"}, {**ok, "Origin": "null"}, {**ok, "Sec-Fetch-Site": "cross-site"}, {**ok, "Sec-Fetch-Site": "same-site"},
                        {**ok, "Host": "evil.test"}):
                self.assertEqual((await c.post(url, json={"breaker_a": 50}, headers=bad)).status, 403, bad)
            self.assertEqual((await c.post(url, json={"breaker_a": 9999}, headers=ok)).status, 400)
            r = await c.post(url, json={"breaker_a": 50}, headers={**ok, "Origin": "https://" + HOST, "Sec-Fetch-Site": "same-origin"})
            self.assertEqual((r.status, (await r.json())["settings"]["breaker_a"]), (200, 50))
            self.assertEqual((await c.post("/api/notify/subscribe", json={"subscription": {"endpoint": "https://192.168.1.50/", "keys": {}}}, headers=ok)).status, 400)
        self.run_app(body)

    def test_script_token_and_inverter_writes_only_on_this_pc(self):
        async def body(c):
            _, me = await self.enter(c, "/api/auth/setup")
            tok = {"X-Lux-Token": (self.dir / "local.token").read_text().strip()}
            self.assertEqual((await c.get("/api/state", headers=tok)).status, 200)
            self.assertEqual((await c.post("/api/notify/settings", json={}, headers={**tok, **PAGE})).status, 401)     # reads only
            w = {"addr": 83, "value": 2, "expect": 1}
            for where in (FUNNEL, TAILNET, {"X-Forwarded-For": "127.0.0.1"}, {"Forwarded": "for=127.0.0.1"}, {"Host": HOST}):
                self.assertEqual((await c.get("/api/state", headers={**tok, **where})).status, 401, where)
                for login in ({}, me):
                    self.assertEqual((await c.post("/api/control/write", json=w, headers={**tok, **where, **login, **PAGE})).status, 403, where)
            self.assertEqual((await c.post("/api/control/write", json=w, headers={**me, **PAGE})).status, 403)
            self.assertEqual((await c.post("/api/control/write", json=w, headers=tok)).status, 409)                     # writes_enabled=false
        self.run_app(body)

    def test_inverter_password_never_leaves(self):
        async def body(c):
            _, me = await self.enter(c, "/api/auth/setup")
            self.gw.store.update_settings(1.0, {225: 4321})
            self.gw.store.add_event(1.0, "setting", "H225", "пароль LCD (змінено)", {"addr": 225, "old": 1, "new": 4321})
            for p in ("/api/state", "/api/raw", "/api/settings/history", "/api/events?from=0"):
                self.assertNotIn("4321", await (await c.get(p, headers={**TAILNET, **me})).text(), p)
        self.run_app(body)


class LoginTest(Case):
    def test_first_password_never_from_the_internet(self):
        async def body(c):
            for where in (FUNNEL, {**FUNNEL, "Tailscale-User-Login": "me@example.com"}, {"Host": HOST}, {"X-Forwarded-For": "203.0.113.7", "Host": "localhost"},
                          {**TAILNET, "X-Forwarded-For": "203.0.113.7"}):
                self.assertFalse((await (await c.get("/api/auth/status", headers=where)).json())["can_setup"], where)
                self.assertEqual((await self.enter(c, "/api/auth/setup", where=where))[0].status, 403, where)
            self.assertFalse(self.auth.configured)
            for weak in ("", "short", "aaaaaaaaaaaaaaaa", "password12345", 123456789012, None, "x" * 500):
                self.assertEqual((await self.enter(c, "/api/auth/setup", pw=weak))[0].status, 400, weak)
            r, me = await self.enter(c, "/api/auth/setup", where={})
            self.assertEqual(r.status, 200)
            self.assertEqual((await self.enter(c, "/api/auth/setup", pw=PW + "2"))[0].status, 409)
        self.run_app(body)

    def test_cookie_and_file(self):
        async def body(c):
            r, _ = await self.enter(c, "/api/auth/setup", remember=True)
            m = r.cookies[au.COOKIE]
            self.assertTrue(m["httponly"] and m["secure"])
            self.assertEqual((m["samesite"], m["path"], m["domain"], m["max-age"]), ("Lax", "/", "", str(au.TRUSTED_S)))
            r2, _ = await self.enter(c)
            self.assertEqual(r2.cookies[au.COOKIE]["max-age"], "")
            text = (self.dir / "auth.json").read_text(encoding="utf-8")
            for secret in (PW, m.value, r2.cookies[au.COOKIE].value):
                self.assertNotIn(secret, text)
        self.run_app(body)

    def test_wrong_password_and_limit(self):
        async def body(c):
            await self.auth.setup(PW, "local")
            now = [0.0]
            self.auth.limiter.clock = lambda: now[0]
            for _ in range(au.FREE_TRIES):
                r, me = await self.enter(c, pw="wrong password!", where=FUNNEL)
                self.assertEqual((r.status, me), (401, {}))
            r, me = await self.enter(c, where=FUNNEL)                      # even the right one has to wait now
            self.assertEqual((r.status, me), (429, {}))
            self.assertGreater(int(r.headers["Retry-After"]), 0)
            self.assertEqual((await self.enter(c, where={**FUNNEL, "X-Forwarded-For": "198.51.100.1"}))[0].status, 200)
            self.assertEqual((await self.enter(c, where=TAILNET))[0].status, 200)
            now[0] += 31
            self.assertEqual((await self.enter(c, where=FUNNEL))[0].status, 200)
            for i in range(au.PUBLIC_TRIES):                               # many addresses: the internet waits, the house does not
                self.auth.limiter.add(f"public:198.51.100.{i}")
            self.assertEqual((await self.enter(c, where={**FUNNEL, "X-Forwarded-For": "192.0.2.1"}))[0].status, 429)
            self.assertEqual((await self.enter(c, where=TAILNET))[0].status, 200)
        self.run_app(body)

    def test_parallel_guesses_are_counted(self):
        async def body(c):
            await self.auth.setup(PW, "local")
            rs = await asyncio.gather(*(self.enter(c, pw=f"wrong password {i}", where=FUNNEL) for i in range(30)))
            self.assertLessEqual(sum(r.status == 401 for r, _ in rs), au.FREE_TRIES)
        self.run_app(body)

    def test_logout_here_and_everywhere(self):
        async def body(c):
            _, a = await self.enter(c, "/api/auth/setup")
            _, b = await self.enter(c)
            _, d = await self.enter(c)
            get = lambda who: c.get("/api/state", headers={**TAILNET, **who})
            r = await c.post("/api/auth/logout", json={}, headers={**TAILNET, **PAGE, **a})
            self.assertEqual((r.status, r.cookies[au.COOKIE].value), (200, ""))
            self.assertEqual([(await get(x)).status for x in (a, b, d)], [401, 200, 200])
            await c.post("/api/auth/logout", json={"everywhere": True}, headers={**TAILNET, **PAGE, **b})
            self.assertEqual([(await get(x)).status for x in (a, b, d)], [401, 401, 401])
        self.run_app(body)

    def test_live_stream_ends_with_the_session(self):
        async def body(c):
            _, me = await self.enter(c, "/api/auth/setup")
            r = await c.get("/api/live", headers={**FUNNEL, **me})
            self.assertTrue((await r.content.readline()).startswith(b"data: "))
            self.auth.close(None, True)
            self.gw._notify()
            self.assertEqual((await asyncio.wait_for(r.content.read(), 3)).strip(), b"")
        self.run_app(body)

    def test_reset_and_damaged_file(self):
        async def body(c):
            _, me = await self.enter(c, "/api/auth/setup")
            (self.dir / "auth.json").unlink()                              # the documented password reset
            self.assertEqual((await c.get("/api/state", headers={**TAILNET, **me})).status, 401)
            self.assertFalse((await (await c.get("/api/auth/status", headers=FUNNEL)).json())["can_setup"])
            self.assertEqual((await self.enter(c, "/api/auth/setup", pw="зовсім інші слова 9"))[0].status, 200)
            self.assertEqual((await self.enter(c))[0].status, 401)
            (self.dir / "auth.json").write_text("{broken")
            self.assertEqual((await self.enter(c, "/api/auth/setup"))[0].status, 409)
            self.assertEqual((await self.enter(c, pw="зовсім інші слова 9"))[0].status, 401)
        self.run_app(body)

    def test_sessions_end_and_survive_a_restart(self):
        with mock.patch.object(au, "SCRYPT", FAST), tempfile.TemporaryDirectory() as d:
            now = [1e9]
            a = au.Auth(Path(d) / "a.json", clock=lambda: now[0])
            asyncio.run(a.setup(PW, "local"))
            short, long = a.open_session(False), a.open_session(True)
            b = au.Auth(Path(d) / "a.json", clock=lambda: now[0])
            self.assertTrue(b.session(short) and b.session(long))
            self.assertFalse(b.renew(long))
            now[0] += au.SHORT_S + 1
            self.assertIsNone(b.session(short))
            now[0] += 100 * 86400
            self.assertTrue(b.renew(long))
            now[0] += 100 * 86400
            self.assertTrue(b.session(long))
            now[0] += 100 * 86400
            self.assertIsNone(b.session(long))
            for _ in range(au.MAX_SESSIONS + 5):
                b.open_session(True)
            self.assertEqual(b.count(), au.MAX_SESSIONS)

    def test_real_hash_cost(self):
        import time
        t = time.perf_counter()
        au._digest(PW, b"0" * 16, au.SCRYPT)
        self.assertGreater(time.perf_counter() - t, 0.05)



class PlainListenerTest(unittest.TestCase):
    """Port 48890 has no encryption: also when somebody opens it wider, only this computer is served."""

    def test_only_this_computer(self):
        from unittest import mock

        class Tr:
            def __init__(self, ip):
                self.ip = ip

            def get_extra_info(self, name):
                return (self.ip, 5) if name == "peername" else None
        for ip, ok in (("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True), ("192.0.2.1", False), ("fe80::1%eth0", False)):
            self.assertEqual(au.host_ok(mock.Mock(transport=Tr(ip), headers={"Host": "127.0.0.1:48890"})), ok, ip)

    @unittest.skipIf(os.name != "posix", "rights of files are set by the installer on Windows")
    def test_files_are_for_the_owner_only(self):
        from luxlocal.__main__ import keep_private
        old = os.umask(0o022)
        try:
            with tempfile.TemporaryDirectory() as d:
                keep_private(Path(d) / "secrets")
                (Path(d) / "secrets" / "x").write_text("x")
                self.assertEqual([oct(p.stat().st_mode & 0o777) for p in (Path(d) / "secrets", Path(d) / "secrets" / "x")], ["0o700", "0o600"])
        finally:
            os.umask(old)


if __name__ == "__main__":
    unittest.main()
