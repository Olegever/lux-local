"""Login for the web page. The page is reachable from the internet through Tailscale Funnel, so nothing is served without it.

One password for the house. secrets/auth.json holds only a salted scrypt hash of it and SHA-256 hashes of the
session tokens: the file lets nobody in. Reset: delete the file on this PC.

Every request comes from 127.0.0.1, because Tailscale is a proxy on this PC. So the address of the connection proves nothing;
where a request really comes from is told by the headers Tailscale sets itself (it drops the same headers sent by a client):
  Tailscale-Funnel-Request  the internet
  Tailscale-User-Login      a device of our own tailnet
Anything unclear counts as the internet.

The home network has its own https listener (lan.py). It is told by the connection itself: only that listener speaks TLS here,
Tailscale ends TLS before us. The first password from there needs the one-time code from data/setup.code.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from . import files

log = logging.getLogger("luxlocal.auth")

COOKIE = "__Host-lux"                 # the prefix makes the browser refuse it without Secure, with Domain or another path
TRUSTED_S = 180 * 86400               # a remembered device: this long after its last visit
SHORT_S = 12 * 3600                   # any other device
RENEW_S = 86400                       # how often a visit moves the end of a remembered session
MAX_SESSIONS = 40
MIN_LEN, MAX_LEN = 12, 200
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 3}
WINDOW_S = 900
FREE_TRIES = 5                        # per client in the window, then each next try waits longer
PUBLIC_TRIES = 60                     # wrong passwords from the whole internet in the window
MAX_WAITING = 4                       # password checks queued at once (each costs 32 MB and a fraction of a second)
TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
CODE_ABC = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"        # no 0 O 1 I L: the code is typed by hand
CODE_TRIES = 20                       # wrong codes from everybody together, then a new code
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP", "Forwarded", "Via")


class AuthError(Exception):
    def __init__(self, text: str, status: int = 400, wait: int = 0):
        super().__init__(text)
        self.status, self.wait = status, wait


# ---- where a request comes from -------------------------------------------------
def host_name(req) -> str:
    try:
        return (urlsplit("//" + (req.headers.get("Host") or "")).hostname or "").lower()
    except ValueError:
        return ""


def peer(req) -> str | None:
    """Address of the other end for the home-network listener; None on the plain listener, where it says nothing."""
    tr = req.transport
    if tr is None or tr.get_extra_info("sslcontext") is None:
        return None
    return (tr.get_extra_info("peername") or ("",))[0]


def from_here(req) -> bool:
    """The plain listener serves this computer only, also when http_host opens it wider: there anybody could claim to be local."""
    name = req.transport.get_extra_info("peername") if req.transport else None
    if not isinstance(name, tuple):                       # already gone, or not a network connection
        return True
    ip = ipaddress.ip_address(name[0].split("%")[0])
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def host_ok(req) -> bool:
    """Stops a foreign name that was pointed at this PC (DNS rebinding)."""
    h = host_name(req)
    if peer(req) is not None:                             # an address, or this computer's own name in the home network
        try:
            return bool(ipaddress.ip_address(h))
        except ValueError:
            me = socket.gethostname().lower().split(".")[0]
            return h == "localhost" or h.split(".")[0] == me and (h.count(".") == 0 or h.endswith((".local", ".lan", ".home", ".home.arpa")))
    return from_here(req) and (h in ("127.0.0.1", "localhost") or h.endswith(".ts.net"))


def client_ip(req):
    p = peer(req)
    try:
        return ipaddress.ip_address(req.headers.get("X-Forwarded-For", "").strip() if p is None else p)
    except ValueError:
        return None


def origin_of(req) -> str:
    """'local' (a program on this PC, no proxy), 'lan', 'tailnet' or 'public'."""
    h = req.headers
    if peer(req) is not None:                             # headers prove nothing here; a forwarded router port shows a public address
        ip = client_ip(req)
        return "lan" if ip and ip.version == 4 and ip.is_private else "public"
    if any(k.lower().replace("_", "-") == "tailscale-funnel-request" for k in h):
        return "public"
    proxied = any(k in h for k in PROXY_HEADERS) or any(k.lower().startswith("tailscale") for k in h)
    if not proxied:
        return "local" if host_name(req) in ("127.0.0.1", "localhost") else "public"
    ip = client_ip(req)
    if h.get("Tailscale-User-Login") and ip and any(ip in n for n in TAILNET if n.version == ip.version):
        return "tailnet"
    return "public"


def client_key(req) -> str:
    where, ip = origin_of(req), client_ip(req)
    if where == "local":
        return "local"
    if ip is None:
        return where + ":?"
    if ip.version == 6:                                   # one home gets a whole /64: count it as one client
        return f"{where}:{ipaddress.ip_network((ip, 64), strict=False)}"
    return f"{where}:{ip}"


def same_page(req) -> bool:
    """A changing request must come from our own page: another site can send neither this header nor our Origin."""
    if req.headers.get("X-Lux-Page") != "1":
        return False
    if req.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        return False
    o = req.headers.get("Origin")
    return o is None or urlsplit(o).netloc.lower() == (req.headers.get("Host") or "").lower()


def local_token(path: Path) -> str:
    """The token for programs on this PC. An empty or damaged file gets a new one: an empty token would let any program in."""
    try:
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 16 and token.isascii() and token.isprintable():
            return token
        log.error("%s is damaged: a new token was made", path.name)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log.error("%s cannot be read, a new token was made: %s", path.name, e)
    token = secrets.token_urlsafe(24)
    try:
        files.write(path, token)
    except OSError as e:
        log.error("%s not saved, programs on this computer cannot use it: %s", path.name, e)
    return token


# ---- wrong passwords --------------------------------------------------------------
class Limiter:
    def __init__(self, clock=time.monotonic):
        self.clock, self.fails = clock, {}

    def _recent(self, key) -> list:
        now = self.clock()
        got = [t for t in self.fails.get(key, ()) if now - t < WINDOW_S]
        if got:
            self.fails[key] = got
        else:
            self.fails.pop(key, None)
        return got

    def wait(self, key: str) -> int:
        """Seconds until this client may try again; 0 = now."""
        now, f = self.clock(), self._recent(key)
        w = 0.0
        if len(f) >= FREE_TRIES:
            w = f[-1] + min(WINDOW_S, 30 * 2 ** (len(f) - FREE_TRIES)) - now
        if key.startswith("public:"):                     # many addresses, one attacker; tailnet and this PC stay open
            g = self._recent("*")
            if len(g) >= PUBLIC_TRIES:
                w = max(w, g[-PUBLIC_TRIES] + WINDOW_S - now)
        return max(0, int(w + 0.999))

    def add(self, key: str) -> float:
        now = self.clock()
        for k in (key, "*") if key.startswith("public:") else (key,):
            self.fails.setdefault(k, []).append(now)
        if len(self.fails) > 2000:
            for k in list(self.fails):
                self._recent(k)
        return now

    def clear(self, key: str, t: float):
        self.fails.pop(key, None)
        if t in self.fails.get("*", ()):
            self.fails["*"].remove(t)


# ---- password and sessions ----------------------------------------------------------
def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _digest(password: str, salt: bytes, p: dict) -> bytes:
    pw = unicodedata.normalize("NFKC", password).encode("utf-8")
    return hashlib.scrypt(pw, salt=salt, n=p["n"], r=p["r"], p=p["p"], maxmem=256 * 1024 * 1024, dklen=32)


def _sid(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def check_new_password(pw) -> str:
    if not isinstance(pw, str) or not pw.strip():
        raise AuthError("Введіть пароль.")
    if len(pw) < MIN_LEN:
        raise AuthError(f"Пароль закороткий: потрібно щонайменше {MIN_LEN} символів.")
    if len(pw) > MAX_LEN:
        raise AuthError(f"Пароль задовгий: не більше {MAX_LEN} символів.")
    low = pw.lower()
    if len(set(low)) < 5 or low in "01234567890123456789" or low in "qwertyuiopasdfghjklzxcvbnm" or \
            any(w in low for w in ("password", "luxpower", "пароль", "qwerty", "йцукен", "123456")):
        raise AuthError("Такий пароль легко вгадати. Візьміть кілька випадкових слів.")
    return pw


class Auth:
    def __init__(self, path: Path, clock=time.time, code_file: Path | None = None):
        self.path, self.clock = Path(path), clock
        self.code_file = code_file                        # None: no first password from the home network
        self._code, self._code_fails = None, 0
        self.limiter = Limiter()
        self._lock, self._waiting = asyncio.Lock(), 0
        self._mark, self._data = object(), {}
        self._load()

    # The file is read again when it changes on disk: the reset script only removes it.
    def _stat(self):
        try:
            s = self.path.stat()
            return s.st_mtime_ns, s.st_size
        except FileNotFoundError:
            return None

    def _load(self):
        mark = self._stat()
        if mark == self._mark:
            return
        self._mark = mark
        if mark is None:
            self._data = {}
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            base64.b64decode(d["password"]["hash"]), base64.b64decode(d["password"]["salt"]), dict(d["sessions"])
            self._data = d
        except Exception:
            # a damaged file must not open the setup page to anyone: locked until the reset script is run
            log.error("%s cannot be read: nobody can log in, delete the file to set a new password", self.path.name)
            self._data = {"password": None, "sessions": {}}

    def _save(self):
        files.write(self.path, json.dumps(self._data, indent=1))
        self._mark = self._stat()

    def _save_session(self):
        """A full disk must not lock the owner out: the session then lives in memory, until the gateway restarts."""
        try:
            self._save()
        except OSError as e:
            log.error("%s not saved: %s", self.path.name, e)

    @property
    def configured(self) -> bool:
        self._load()
        return "password" in self._data

    async def _hash(self, pw: str, salt: bytes, p: dict) -> bytes:
        if self._waiting >= MAX_WAITING:
            raise AuthError("Забагато спроб одночасно. Спробуйте за хвилину.", 429, 60)
        self._waiting += 1
        try:
            async with self._lock:
                return await asyncio.to_thread(_digest, pw, salt, p)
        finally:
            self._waiting -= 1

    # ---- one-time code: proves that whoever sets the first password can read this computer's files or log ----
    def ensure_code(self):
        if self.configured or self._code or not self.code_file:
            return
        c = "".join(secrets.choice(CODE_ABC) for _ in range(8))
        self._code, self._code_fails = c, 0
        self.code_file.parent.mkdir(parents=True, exist_ok=True)
        self.code_file.write_text(f"{c[:4]}-{c[4:]}\n", encoding="utf-8")
        log.warning("one-time code for the first password: %s-%s", c[:4], c[4:])

    def drop_code(self):
        self._code = None
        if self.code_file:
            self.code_file.unlink(missing_ok=True)

    def _check_code(self, code, key: str):
        self.ensure_code()
        wait = self.limiter.wait(key)
        if wait:
            raise AuthError("Забагато невдалих спроб.", 429, wait)
        got = "".join(ch for ch in str(code or "").upper() if ch.isalnum())
        if self._code and hmac.compare_digest(got.encode(), self._code.encode()):
            return
        self.limiter.add(key)
        self._code_fails += 1
        if self._code_fails >= CODE_TRIES:
            self.drop_code()
            self.ensure_code()
        raise AuthError("Невірний код.", 403, self.limiter.wait(key))

    async def setup(self, pw, where: str, code=None, key: str = "lan:?"):
        """The first password. Never from the internet: whoever came first would own the page."""
        if where == "lan" and self.code_file and not self.configured:
            self._check_code(code, key)
        elif where not in ("local", "tailnet") and not (where == "lan" and self.configured):
            raise AuthError("Пароль можна створити лише з цього ПК або через Tailscale.", 403)
        if self.configured:
            raise AuthError("Пароль уже створено.", 409)
        check_new_password(pw)
        salt = secrets.token_bytes(16)
        h = await self._hash(pw, salt, SCRYPT)
        if self.configured:                               # someone was faster while the hash was computed
            raise AuthError("Пароль уже створено.", 409)
        self._data = {"password": {**SCRYPT, "salt": _b64(salt), "hash": _b64(h)}, "sessions": {}}
        self._save()
        self.drop_code()
        log.info("password created (%s)", where)

    async def login(self, pw, key: str):
        wait = self.limiter.wait(key)
        if wait:
            raise AuthError("Забагато невдалих спроб.", 429, wait)
        if not self.configured:
            raise AuthError("Вхід ще не налаштовано.", 409)
        rec = self._data["password"]
        if not isinstance(pw, str) or not 0 < len(pw) <= MAX_LEN or not rec:
            raise AuthError("Невірний пароль.", 401)
        t = self.limiter.add(key)                         # counted before the slow check, so parallel tries count too
        h = await self._hash(pw, base64.b64decode(rec["salt"]), rec)
        if not hmac.compare_digest(h, base64.b64decode(rec["hash"])) or self._data.get("password") is not rec:
            log.warning("wrong password from %s", key)
            raise AuthError("Невірний пароль.", 401, self.limiter.wait(key))
        self.limiter.clear(key, t)
        log.info("login from %s", key)

    def open_session(self, trusted: bool) -> str:
        token, now = secrets.token_urlsafe(32), self.clock()
        s = {k: v for k, v in self._data["sessions"].items() if v["until"] > now}
        while len(s) >= MAX_SESSIONS:
            s.pop(min(s, key=lambda k: s[k]["until"]))
        s[_sid(token)] = {"since": int(now), "until": int(now + (TRUSTED_S if trusted else SHORT_S)), "trusted": bool(trusted)}
        self._data["sessions"] = s
        self._save_session()
        return token

    def session(self, token: str | None) -> dict | None:
        self._load()
        s = (self._data.get("sessions") or {}).get(_sid(token)) if token else None
        return s if s and s["until"] > self.clock() else None

    def renew(self, token: str) -> bool:
        """Moves the end of a remembered session, at most once a day. True = send the cookie again."""
        s = self.session(token)
        if not s or not s["trusted"] or s["until"] - self.clock() > TRUSTED_S - RENEW_S:
            return False
        s["until"] = int(self.clock() + TRUSTED_S)
        self._save_session()
        return True

    def close(self, token: str | None, everywhere: bool = False):
        s = self._data.get("sessions") or {}
        if everywhere:
            s.clear()
        elif token:
            s.pop(_sid(token), None)
        self._save()

    def count(self) -> int:
        now = self.clock()
        return sum(1 for v in (self._data.get("sessions") or {}).values() if v["until"] > now)


class DemoAuth(Auth):
    """No login: a demo run has only invented data to show. Never used with a real inverter (see __main__).

    It opens no sessions and sets no cookie: browsers share cookies between ports, so one of ours would log the
    visitor out of the real gateway on the same computer.
    """

    configured = True

    def __init__(self):
        pass

    def session(self, token):
        return {"trusted": False}

    def renew(self, token) -> bool:
        return False

    def close(self, token, everywhere: bool = False):
        pass

    def count(self) -> int:
        return 0

    def ensure_code(self):
        pass

    def drop_code(self):
        pass

    async def setup(self, pw, where: str, code=None, key: str = ""):
        raise AuthError("У демо-режимі пароль не потрібен.", 409)

    async def login(self, pw, key: str):
        raise AuthError("У демо-режимі пароль не потрібен.", 409)
