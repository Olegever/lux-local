"""HTTP API + static UI (aiohttp). Runs in the gateway process: live state comes from memory."""
from __future__ import annotations

import asyncio
import hmac
import json
import math
import time
import zlib
from pathlib import Path

from aiohttp import web

from . import auth as au
from . import codes, control, diagnostics, editable, i18n, models
from .automation import MODES

WEB = Path(__file__).resolve().parents[1] / "web"
# all that a visitor without a session gets: the login page itself and the icon for a phone's home screen
OPEN_GET = {"/login", "/lang.js", "/static/i18n.js", "/static/login.js", "/static/login.css", "/static/icon.svg", "/static/icon-180.png",
            "/static/manifest.json", "/api/auth/status"}
OPEN_POST = {"/api/auth/login", "/api/auth/setup", "/api/lang"}
UNLOCK_S = 15 * 60                    # changing the inverter asks for the password again, then stays open this long
LCD_PASSWORD_REG = 225                # H225: never leaves this PC, not even to a logged-in page
HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
           "X-Robots-Tag": "noindex, nofollow", "Server": "web",
           "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
                                      "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"}
FIELD_ATTRS = ("key", "space", "addr", "count", "kind", "name_uk", "name_en", "unit", "scale", "rw", "bits",
               "min", "max", "enum", "risk", "confidence", "group", "module")


def dumps(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"), default=str)


def jres(o, status=200):
    return web.Response(text=dumps(i18n.localize(o)), status=status, content_type="application/json",
                        headers={"Cache-Control": "no-store"})


def html(path: Path):
    # no-store: the browser keeps no copy to show offline or restore from its back/forward cache with old numbers
    return web.Response(text=i18n.page(path), content_type="text/html", headers={"Cache-Control": "no-store"})


PACKED_TYPES = {"text/html", "text/javascript", "text/css", "text/plain", "application/json", "application/manifest+json", "image/svg+xml"}
PACKED_FILES = (".js", ".css", ".svg", ".json")


def takes_gzip(req) -> bool:
    return "gzip" in req.headers.get("Accept-Encoding", "")


@web.middleware
async def compress(req, handler):
    """Text goes out gzipped: the first opening of the page on a phone is a quarter of the size. The live stream packs itself."""
    resp = await handler(req)
    if resp.prepared or resp.status != 200 or not takes_gzip(req):
        return resp
    if isinstance(resp, web.FileResponse):             # a file's type is known only when it is sent
        text = req.path.endswith(PACKED_FILES)
    else:
        text = isinstance(resp, web.Response) and resp.content_type in PACKED_TYPES and len(resp.body or b"") > 1000
    if text:
        resp.enable_compression(web.ContentCoding.gzip)
        resp.headers.add("Vary", "Accept-Encoding")
    return resp


class BadRequest(Exception):
    pass


def num(q, name, default):
    """Finite float query parameter, or 400."""
    raw = q.get(name)
    if raw in (None, ""):
        return default
    try:
        v = float(raw)
    except ValueError:
        raise BadRequest(f"{name}: not a number")
    if not math.isfinite(v):
        raise BadRequest(f"{name}: not finite")
    return v


@web.middleware
async def bad_request(req, handler):
    try:
        return await handler(req)
    except BadRequest as e:
        return jres({"error": f"bad request: {e}"}, 400)


def block_of(cfg, field):
    blocks = cfg.input_blocks + cfg.module_blocks if field.space == "input" else cfg.holding_blocks
    for a, n in blocks:
        if a <= field.addr and field.addr + field.count <= a + n:
            return a
    return None


VIEW_ONLY = "З інтернету доступний лише перегляд. Змінювати можна вдома або через Tailscale"


def make_app(gw, store_ro_factory, auth: au.Auth, wizard=None):
    cfg = gw.cfg                        # gw.map is asked for each time: it changes when the inverter turns out to be another model

    lang_cookie = f"lux_lang_{cfg.http_port}"       # by port: a demo beside the gateway has a choice of its own

    # ---- the guard: every request passes here first, also those for addresses that do not exist ----
    @web.middleware
    async def guard(req, handler):
        if not au.host_ok(req):
            return jres({"error": "forbidden"}, 403)
        i18n.CURRENT.set(i18n.choose(req.cookies.get(lang_cookie), cfg.language, req.headers.get("Accept-Language", "")))
        cookie = req.cookies.get(au.COOKIE)
        req["where"], req["session"] = au.origin_of(req), auth.session(cookie)
        req["token"] = cookie if req["session"] else None
        # scripts on this PC may read the API with the token from data/local.token; never through a proxy
        script = req["where"] == "local" and hmac.compare_digest(
            req.headers.get("X-Lux-Token", "").encode("utf-8", "replace"), token.encode())
        if au.peer(req) is not None and not lan_on():      # switched off: connections that are still open end here
            return jres({"error": "forbidden"}, 403)
        read = req.method in ("GET", "HEAD")
        if req.path == "/api/control/write":
            if not script:
                return jres({"error": "forbidden"}, 403)
        elif not read and not au.same_page(req):
            return jres({"error": "forbidden"}, 403)
        elif not (req["session"] or (script and read) or req.path in (OPEN_GET if read else OPEN_POST)):
            if read and req.path == "/":
                raise web.HTTPFound("/login", headers={"Cache-Control": "no-store"})
            return jres({"error": "login"}, 401)
        resp = await handler(req)
        if req.path == "/" and req["token"] and auth.renew(req["token"]):
            set_cookie(resp, req["token"], True)
        return resp

    def view_only(req) -> bool:
        """From the internet the inverter is only looked at: a password that leaked must not reach the settings of a house."""
        return req["where"] == "public" and not getattr(gw.link, "demo", False)

    def lan_on() -> bool:
        return wizard is None or wizard.site.on

    def set_cookie(resp, value: str, trusted: bool):
        resp.set_cookie(au.COOKIE, value, path="/", secure=True, httponly=True, samesite="Lax",
                        max_age=au.TRUSTED_S if trusted else None)

    app = web.Application(middlewares=[compress, guard, bad_request], client_max_size=64 * 1024)
    heavy = asyncio.Semaphore(2)        # database queries run in threads; at most two at a time
    one_history = asyncio.Lock()        # decoding history holds the interpreter: two at once take longer than one after the other

    async def ro(fn, *a):
        """Run a read-only DB query in a worker thread with its own connection (never blocks polling)."""
        def run():
            st = store_ro_factory()
            try:
                return fn(st, *a)
            finally:
                st.db.close()
        async with heavy:
            return await asyncio.to_thread(run)

    async def no_stale_static(req, resp):
        if req.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"      # revalidate: phones pick up UI updates at once
        resp.headers.update(HEADERS)
    app.on_response_prepare.append(no_stale_static)

    def snapshot():
        snap = gw.snapshot()
        clock = gw.automation.inverter_now()
        snap["inverter_min"] = clock.hour * 60 + clock.minute
        if snap["settings"].get("lcd_password") is not None:
            snap["settings"] = {**snap["settings"], "lcd_password": "••••"}
        return snap

    async def state(_):
        return jres(snapshot())

    async def fields(_):
        return jres({"model": gw.map.model, "profile": gw.profile,
                     "fields": [{k: getattr(f, k) for k in FIELD_ATTRS} for f in gw.map.fields if f.confidence != "n/a"]})

    async def codes_(_):
        return jres({"codes": codes.catalogue()})

    def _history(st, keys, t0, t1, points):
        out = {}
        step = max(1.0, (t1 - t0) / max(points, 10))
        by_block = {}
        for k in keys:
            f = gw.map.by_key.get(k)
            if f is None or f.space != "input":
                continue
            b = block_of(cfg, f)
            if b is not None:
                by_block.setdefault(b, []).append(f)
        for b, fl in by_block.items():
            buckets = {f.key: {} for f in fl}
            for t, words in st.frames("input", b, t0, t1):
                w = {b + i: x for i, x in enumerate(words)}
                slot = int((t - t0) // step)
                for f in fl:
                    v = f.decode(w)
                    if isinstance(v, bool):
                        v = int(v)
                    if not isinstance(v, (int, float)):
                        continue
                    s = buckets[f.key].get(slot)
                    if s is None:
                        buckets[f.key][slot] = [t, v, v, v, 1]
                    else:
                        s[1] += v; s[2] = min(s[2], v); s[3] = max(s[3], v); s[4] += 1; s[0] = t
            for k, bk in buckets.items():
                out[k] = [[round(t0 + (i + 0.5) * step, 1), round(s[1] / s[4], 4), s[2], s[3]]
                          for i, s in sorted(bk.items())]
        return {"t0": t0, "t1": t1, "step": step, "series": out}

    async def history(req):
        q = req.query
        keys = [k for k in q.get("keys", "").split(",") if k][:24]
        t1 = num(q, "to", time.time())
        t0 = num(q, "from", t1 - 6 * 3600)
        if not keys or t1 <= t0 or t1 - t0 > (cfg.retention_days + 1) * 86400:
            raise BadRequest("keys, from < to, range within retention")
        points = int(max(10, min(num(q, "points", 600), 3000)))
        async with one_history:
            return jres(await ro(_history, keys, t0, t1, points))

    async def events_(req):
        q = req.query
        t1 = num(q, "to", time.time() + 60)
        t0 = num(q, "from", t1 - 7 * 86400)
        kinds = [k for k in q.get("kinds", "").split(",") if k][:20] or None
        limit = int(max(1, min(num(q, "limit", 5000), 5000)))
        before = None
        if "before_t" in q or "before_id" in q:
            stamp = num(q, "before_t", None)
            try:
                event_id = int(q.get("before_id", ""))
            except ValueError:
                raise BadRequest("before_id: not an integer")
            if stamp is None or not 0 < event_id < 2**63:
                raise BadRequest("before_t and a positive before_id are required")
            before = stamp, event_id
        rows = await ro(lambda st: st.events(t0, t1, kinds, limit, before))
        return jres([{**r, "data": None} if (r.get("data") or {}).get("addr") == LCD_PASSWORD_REG else r for r in rows])

    async def event_summary(req):
        q = req.query
        t1 = num(q, "to", time.time())
        t0 = num(q, "from", t1 - 30 * 86400)
        raw_days = q.get("days", "").split(",") if q.get("days") else []
        if len(raw_days) > 31 or any(not day for day in raw_days):
            raise BadRequest("days: expected up to 31 day boundaries")
        days = [num({"days": day}, "days", None) for day in raw_days]
        if (not t0 < t1 or (days and (days != sorted(set(days)) or days[0] < t0 or days[-1] > t1))):
            raise BadRequest("days: expected increasing boundaries within from and to")
        return jres(await ro(lambda st: st.event_summary(t0, t1, days)))

    async def outage_start(req):
        before = num(req.query, "before", None)
        if before is None:
            raise BadRequest("before is required")
        return jres(await ro(lambda st: st.outage_start(before)))

    async def settings_history(req):
        since = num(req.query, "from", 0)
        rows = await ro(lambda st: st.settings_history(since))
        return jres([{"t": t, "addr": a, "word": w} for t, a, w in rows if a != LCD_PASSWORD_REG])

    async def linklog(req):
        since = num(req.query, "from", time.time() - 7 * 86400)
        rows = await ro(lambda st: st.link_log(since))
        return jres([{"t": t, "event": e, "detail": d} for t, e, d in rows])

    async def raw(_):
        return jres({s: {str(a): w for a, w in sorted(gw.words[s].items())
                         if (s, a) != ("holding", LCD_PASSWORD_REG)} for s in ("input", "holding")})

    async def report(_):
        """For a model without a map: a file the owner can send to the developers."""
        body = {"format": 1, "type_code": gw.words["holding"].get(19), "t": max(gw.word_time["input"].values(), default=None),
                **models.report(gw.words, cfg.inverter_serial, {("holding", LCD_PASSWORD_REG)})}
        r = jres(body)
        r.headers["Content-Disposition"] = 'attachment; filename="inverter-registers.json"'
        return r

    async def problem_report(req):
        """Text that the owner reads and then sends. diagnostics.py says what is in it."""
        links = await ro(lambda st: st.link_log(time.time() - 7 * 86400))
        r = web.Response(text=diagnostics.build(gw, links), content_type="text/plain", charset="utf-8",
                         headers={"Cache-Control": "no-store"})
        if "download" in req.query:
            r.headers["Content-Disposition"] = 'attachment; filename="lux-local-report.txt"'
        return r

    async def live(req):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store",
                                           "X-Accel-Buffering": "no"})
        # one gzip stream for the whole connection: a reading differs little from the one before and costs a few hundred bytes
        gz = zlib.compressobj(6, zlib.DEFLATED, 31) if takes_gzip(req) else None
        if gz:
            resp.headers["Content-Encoding"] = "gzip"
        await resp.prepare(req)
        qu = gw.subscribe()
        sent_settings = None

        def msg():
            # settings (half the payload) only when they changed: the page keeps the last ones it got
            nonlocal sent_settings
            snap = snapshot()
            if snap.get("settings_t") == sent_settings:
                snap = {k: v for k, v in snap.items() if k != "settings"}
            else:
                sent_settings = snap.get("settings_t")
            data = f"data: {dumps(i18n.localize(snap))}\n\n".encode()
            return gz.compress(data) + gz.flush(zlib.Z_SYNC_FLUSH) if gz else data
        try:
            await resp.write(msg())
            while not gw.stopping:
                try:
                    await asyncio.wait_for(qu.get(), 20)
                except asyncio.TimeoutError:
                    pass                      # no new reading (link down?): still send the state, the page checks age
                if gw.stopping:
                    break                     # the gateway is shutting down: end the stream, the page reconnects
                if req["token"] and not auth.session(req["token"]):
                    break                     # logged out elsewhere, or the password was reset
                if au.peer(req) is not None and not lan_on():
                    break
                await resp.write(msg())
        except ConnectionResetError:
            pass                              # the page went away
        # CancelledError is not swallowed: the server cancels open handlers on shutdown and waits for them
        finally:
            gw.unsubscribe(qu)
        return resp

    # ---- phone notifications: settings of this app only, nothing here reaches the inverter ----
    async def body_of(req) -> dict:
        """A JSON object. That it comes from our own page is checked in the guard."""
        try:
            b = await req.json()
        except ValueError:
            raise BadRequest("json")
        if not isinstance(b, dict):
            raise BadRequest("json object")
        return b

    async def notify_get(_):
        return jres(gw.notifier.public())

    async def notify_settings(req):
        b = await body_of(req)
        try:
            if "breaker_a" in b and view_only(req) and b["breaker_a"] != gw.notifier.breaker_a:       # the charge limiter goes by it
                return jres({"error": VIEW_ONLY}, 403)
            gw.notifier.update_settings(b)
        except (ValueError, AttributeError) as e:
            raise BadRequest(str(e))
        return jres(gw.notifier.public())

    async def notify_subscribe(req):
        b = await body_of(req)
        try:
            i = gw.notifier.add_phone(b.get("subscription"), str(b.get("name") or ""), i18n.CURRENT.get())
        except ValueError as e:
            raise BadRequest(str(e))
        return jres({"id": i, **gw.notifier.public()})

    async def notify_unsubscribe(req):
        b = await body_of(req)
        gw.notifier.remove_phone(str(b.get("id")))
        return jres(gw.notifier.public())

    async def notify_test(req):
        b = await body_of(req)
        error = await gw.notifier.test(str(b.get("id")))
        return jres({"ok": error is None, "error": error, **gw.notifier.public()})

    # ---- login ----
    def failed(e: au.AuthError):
        r = jres({"error": str(e), "wait": e.wait}, e.status)
        if e.wait:
            r.headers["Retry-After"] = str(e.wait)
        return r

    async def auth_status(req):
        inside = req["session"] is not None
        by_code = not auth.configured and req["where"] == "lan"
        if by_code:
            auth.ensure_code()
        return jres({"configured": auth.configured, "inside": inside, "can_setup": not auth.configured and req["where"] != "public",
                     **({"code": True} if by_code else {}),
                     **({"devices": auth.count()} if inside else {})})

    async def enter(req, setup: bool):
        b = await body_of(req)
        try:
            if setup:
                await auth.setup(b.get("password"), req["where"], b.get("code"), au.client_key(req))
            else:
                await auth.login(b.get("password"), au.client_key(req))
        except au.AuthError as e:
            return failed(e)
        trusted = b.get("remember") is True
        if req["token"]:
            auth.close(req["token"])
            unlocked.pop(req["token"], None)
        resp = jres({"ok": True})
        set_cookie(resp, auth.open_session(trusted), trusted)
        return resp

    async def auth_login(req):
        return await enter(req, False)

    async def auth_setup(req):
        return await enter(req, True)

    async def auth_logout(req):
        everywhere = (await body_of(req)).get("everywhere") is True
        auth.close(req["token"], everywhere)
        resp = jres({"ok": True})
        resp.del_cookie(au.COOKIE, path="/", secure=True, httponly=True, samesite="Lax")
        resp.headers["Clear-Site-Data"] = '"cache"'
        return resp

    async def login_page(req):
        if req["session"]:
            raise web.HTTPFound("/", headers={"Cache-Control": "no-store"})
        return html(WEB / "login.html")

    # ---- language ----
    async def lang_js(req):
        body, tag = i18n.script(i18n.CURRENT.get())
        known = any(t.value == tag for t in req.if_none_match or ())
        r = web.Response(status=304) if known else web.Response(body=body, content_type="text/javascript", charset="utf-8")
        r.etag = tag
        r.headers.update({"Cache-Control": "no-cache", "Vary": "Cookie, Accept-Language"})
        return r

    async def lang_set(req):
        b = await body_of(req)
        lang = b.get("lang")
        if lang not in i18n.LANGS:
            raise BadRequest("lang")
        if req["session"] and gw.notifier:
            gw.notifier.set_lang(str(b.get("phone")), lang)
        resp = jres({"ok": True})
        resp.set_cookie(lang_cookie, lang, path="/", max_age=5 * 365 * 86400, httponly=True, samesite="Lax")
        return resp

    async def manifest(_):
        m = json.loads((WEB / "manifest.json").read_text(encoding="utf-8"))
        r = jres({**m, "lang": i18n.CURRENT.get()})
        r.content_type = "application/manifest+json"
        r.headers.update({"Cache-Control": "no-cache", "Vary": "Cookie, Accept-Language"})
        return r

    app.router.add_get("/lang.js", lang_js)
    app.router.add_post("/api/lang", lang_set)
    app.router.add_get("/static/manifest.json", manifest)

    app.router.add_get("/login", login_page)
    app.router.add_get("/api/auth/status", auth_status)
    app.router.add_post("/api/auth/login", auth_login)
    app.router.add_post("/api/auth/setup", auth_setup)
    app.router.add_post("/api/auth/logout", auth_logout)

    if gw.notifier:
        app.router.add_get("/api/notify", notify_get)
        app.router.add_post("/api/notify/settings", notify_settings)
        app.router.add_post("/api/notify/subscribe", notify_subscribe)
        app.router.add_post("/api/notify/unsubscribe", notify_unsubscribe)
        app.router.add_post("/api/notify/test", notify_test)

    async def service_worker(_):
        # served from the root so that it covers the whole page
        return web.FileResponse(WEB / "sw.js", headers={"Cache-Control": "no-cache", "Content-Type": "text/javascript; charset=utf-8"})
    app.router.add_get("/sw.js", service_worker)

    # ---- token for programs on this PC (reading, and writes when enabled); never through a proxy, logged in or not ----
    token = au.local_token(Path(cfg.db_path).with_name("local.token"))

    async def control_write(req):
        try:                                  # the guard let only a script on this PC with the token come here
            b = await req.json()
            ints = [b["addr"], b["value"], b["expect"], *(x for p in b.get("preconditions", []) for x in p)]
            if not all(type(x) is int for x in ints):           # 12.7 or "12" is a mistake, never rounded
                raise ValueError("integers only")
            addr, value, expect = b["addr"], b["value"], b["expect"]
            pre = [tuple(p) for p in b.get("preconditions", [])]
            if any(len(p) != 3 for p in pre):
                raise ValueError("precondition = [addr, mask, required]")
        except Exception:
            return jres({"error": "bad request: addr, value, expect"}, 400)
        try:
            res = await control.write_register(gw, addr, value, expect, pre, str(b.get("reason", ""))[:200])
            return jres(res)
        except control.WriteRefused as e:
            return jres({"ok": False, "refused": str(e)}, 409)
        except control.WriteFailed as e:
            return jres(e.args[0], 502)

    app.router.add_post("/api/control/write", control_write)

    # ---- changing the inverter from the page: login, our own page (both checked in the guard), then the password once more ----
    unlocked: dict[str, float] = {}           # session token -> monotonic time until which it may write; gone after a restart

    def open_for(req) -> int:
        if view_only(req):                    # also a session that was unlocked at home and went out
            return 0
        if getattr(gw.link, "demo", False):   # an invented inverter: there is no password and nothing to protect
            return UNLOCK_S
        left = unlocked.get(req["token"], 0) - time.monotonic()
        if left <= 0:
            unlocked.pop(req["token"], None)
        return max(0, int(left))

    def control_state(req) -> dict:
        m = gw.map                            # it can change once the inverter has answered
        groups = [{"id": gid, "title": title, "items": [{"key": i.key, "label": i.label, "lo": i.lo, "hi": i.hi, "step": i.step, "allowed": control.item_allowed(cfg, m, i.key)} for i in items if i.key in m.by_key]}
                  for gid, (title, items) in editable.GROUPS.items()]
        return {"blocked": control.blocked_on(gw), "view_only": view_only(req), "unlocked_s": open_for(req), "groups": groups,
                "journal": [{k: x for k, x in g.items() if k != "regs"} for g in control.journal(gw)], "automation": gw.automation.public()}

    async def control_get(req):
        return jres(control_state(req))

    async def control_unlock(req):
        if view_only(req):
            return jres({"error": VIEW_ONLY}, 403)
        b = await body_of(req)
        try:
            await auth.login(b.get("password"), au.client_key(req))
        except au.AuthError as e:
            # not 401: the session is fine, and the page would leave for the login screen
            return jres({"error": str(e), "wait": e.wait}, 403 if e.status == 401 else e.status)
        now = time.monotonic()
        for k in [k for k, until in unlocked.items() if until <= now]:
            del unlocked[k]
        unlocked[req["token"]] = now + UNLOCK_S
        return jres(control_state(req))

    async def control_lock(req):
        unlocked.pop(req["token"], None)
        return jres(control_state(req))

    async def writing(req, coro) -> web.Response:
        """Runs a write to its end even when the page goes away, and tells its result."""
        try:
            await asyncio.shield(asyncio.ensure_future(coro))
        except control.WriteRefused as e:
            return jres({"error": f"Не записано: {e}"}, 409)
        except control.WriteFailed as e:
            r = e.args[0]
            return jres({"error": r["error"] if r.get("done") else "Інвертор не підтвердив запис. Перевірте значення, перш ніж пробувати знову"}, 502)
        return jres(control_state(req))

    async def control_set(req):
        if view_only(req):
            return jres({"error": VIEW_ONLY}, 403)
        b = await body_of(req)
        changes = b.get("changes")
        if not isinstance(changes, list) or not 0 < len(changes) <= 40 or not all(isinstance(c, dict) for c in changes):
            raise BadRequest("changes")
        if not open_for(req):
            return jres({"error": "Введіть пароль, щоб змінювати налаштування"}, 403)
        return await writing(req, control.set_settings(gw, changes))

    async def control_undo(req):
        if view_only(req):
            return jres({"error": VIEW_ONLY}, 403)
        b = await body_of(req)
        if not open_for(req):
            return jres({"error": "Введіть пароль, щоб змінювати налаштування"}, 403)
        return await writing(req, control.undo(gw, str(b.get("batch"))))

    async def automation_set(req):
        if view_only(req):
            return jres({"error": VIEW_ONLY}, 403)
        b = await body_of(req)
        # off and advice write nothing to the inverter, so they never wait for a password; "auto" does, and so does changing its numbers
        auto = [p for p, x in b.items() if p in gw.automation.cfg and isinstance(x, dict)
                and x.get("mode", gw.automation.cfg[p]["mode"]) not in MODES[:2]]
        if auto and not open_for(req):
            return jres({"error": "Введіть пароль, щоб змінювати налаштування"}, 403)
        try:
            gw.automation.update_settings(b)
        except ValueError as e:
            return jres({"error": str(e)}, 400)
        return jres(control_state(req))

    async def outlook(_):
        return jres({"plan": await gw.automation.preview()})

    async def forecast(_):
        a = gw.automation
        plan = await a.preview() if a.cfg["night"]["sun"] == "forecast" else None
        return jres({"sun": await a.forecast(), "night": plan and {k: plan[k] for k in ("target", "from", "to", "sun_kwh")}, "mode": a.mode("night")})

    app.router.add_get("/api/forecast", forecast)
    app.router.add_get("/api/automation/outlook", outlook)
    app.router.add_get("/api/control", control_get)
    app.router.add_post("/api/control/unlock", control_unlock)
    app.router.add_post("/api/control/lock", control_lock)
    app.router.add_post("/api/control/set", control_set)
    app.router.add_post("/api/control/undo", control_undo)
    app.router.add_post("/api/automation", automation_set)

    # ---- first-run setup and home-network access (wizard.py) ----
    async def setup_page(_):
        return html(WEB / "setup.html")

    async def setup_get(req):
        return jres({**wizard.public(), "can_change": req["where"] != "public"})

    def setup_post(action):
        async def handler(req):
            from .wizard import SetupError
            if req["where"] == "public":                   # a stolen session on the internet must not reach into the house
                return jres({"error": "Ці налаштування змінюються лише вдома або через Tailscale."}, 403)
            try:
                return jres(await action(req, await body_of(req)))
            except SetupError as e:
                return jres({"error": str(e)}, 400)
        return handler

    if wizard:
        app.router.add_get("/setup", setup_page)
        app.router.add_get("/api/setup", setup_get)
        app.router.add_post("/api/setup/scan", setup_post(lambda req, b: wizard.scan()))
        app.router.add_post("/api/setup/connect", setup_post(lambda req, b: wizard.connect(b)))
        app.router.add_post("/api/setup/model", setup_post(lambda req, b: wizard.set_model(b.get("model"))))
        app.router.add_post("/api/setup/lan", setup_post(lambda req, b: wizard.set_lan(b.get("on") is True, req["where"])))

    async def index(_):
        if wizard and gw.needs_setup:
            raise web.HTTPFound("/setup", headers={"Cache-Control": "no-store"})
        page = "index.html" if gw.profile in models.PROFILES else "raw.html"
        return html(WEB / page)

    app.router.add_get("/", index)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/fields", fields)
    app.router.add_get("/api/codes", codes_)
    app.router.add_get("/api/history", history)
    app.router.add_get("/api/events", events_)
    app.router.add_get("/api/events/summary", event_summary)
    app.router.add_get("/api/events/outage-start", outage_start)
    app.router.add_get("/api/settings/history", settings_history)
    app.router.add_get("/api/link", linklog)
    app.router.add_get("/api/raw", raw)
    app.router.add_get("/api/report", report)
    app.router.add_get("/api/diagnostics", problem_report)
    app.router.add_get("/api/live", live)
    if WEB.exists():
        app.router.add_static("/static/", WEB, show_index=False)
    return app
