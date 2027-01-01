"""Phone notifications: which events are worth one, how they are worded, and their delivery through Web Push.

Settings are in data/notify.json. The sending key and the phones' subscriptions are secrets: secrets/push.json.
An outage often takes the internet down as well, so a message is retried for an hour before it is given up.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

import aiohttp

from . import codes, files, i18n, webpush

log = logging.getLogger("luxlocal.notify")

RULES = ("grid", "switching", "battery", "alarms", "current", "link")
DEFAULTS = {"breaker_a": None, "quiet": False, "rules": {r: True for r in RULES}}
QUIET_FROM, QUIET_TO = 23, 7          # local hours; urgent messages come through anyway
COOLDOWN_S = {"switching": 1800, "current": 600, "phase": 600}
LINK_LOST_S = 600                     # the dongle drops out for seconds many times a day: only a long loss counts
KEEP_TRYING_S = 3600
RETRY_S = (5, 15, 30, 60, 120, 300)
MAX_PHONES = 10


@dataclass
class Message:
    rule: str
    title: str
    body: str
    tag: str                          # a newer message with the same tag replaces the older one on the phone
    urgent: bool = False
    cool: str = ""


def dur(sec: float) -> str:
    m = max(1, round(sec / 60))
    return f"{m} хв" if m < 60 else f"{m // 60} год" + (f" {m % 60} хв" if m % 60 else "")


def watts(w: float) -> str:
    return f"{w / 1000:.1f} кВт".replace(".", ",") if w >= 1000 else f"{w:.0f} Вт"


def runway(v: dict, settings: dict) -> str:
    """'Батарея 54 %, при 760 Вт вистачить приблизно на 19 год' (as much of it as is known)."""
    soc = v.get("soc")
    if soc is None:
        return ""
    text = f"Батарея {soc:.0f} %"
    load = sum(v.get(f"eps_w_{p}") or 0 for p in "rst")
    floor = settings.get("eps_eod_soc")
    floor = floor if isinstance(floor, (int, float)) else 10
    wh = (v.get("bat_capacity_ah") or 0) * (v.get("bat_v") or 0) * max(0, soc - floor) / 100
    if load > 50 and wh > 0:
        hours = wh / load
        text += f", при {watts(load)} вистачить приблизно на {dur(hours * 3600) if hours < 10 else f'{hours:.0f} год'}"
    return text + "."


_SEVERITY = {c["code"]: c for c in codes.catalogue()}


def compose(kind: str, code: str, text: str, data: dict | None, v: dict, settings: dict, since: dict, t: float) -> Message | None:
    """The message for a journal event, or None when it is not worth one. `since` remembers when outages began."""
    data = data or {}
    if code == "grid_lost":
        since["grid"] = t
        return Message("grid", "Мережі немає", runway(v, settings) or "Дім живиться від резерву.", "grid", True)
    if code == "grid_back":
        began = since.pop("grid", None)
        for p in "RST":
            since.pop("phase_" + p, None)
        return Message("grid", "Мережа повернулася", (f"Не було {dur(t - began)}. " if began else "") + (f"Батарея {v['soc']:.0f} %." if v.get("soc") is not None else ""), "grid", True)
    m = re.fullmatch(r"phase_([RST])_(\w+)", code)
    if m:
        ph, what = m.groups()
        if what == "lost":
            since["phase_" + ph] = t
            return Message("grid", f"Зникла фаза {ph}", "Інші фази є. " + runway(v, settings), "phase_" + ph, True, "phase")
        began = since.pop("phase_" + ph, None)
        return Message("grid", f"Фаза {ph} повернулася", f"Не було {dur(t - began)}.", "phase_" + ph) if began else None
    if code == "switching_on":
        return Message("switching", "Мережа нестабільна", f"{text}. Допоможе менша потужність заряду від мережі.", "switching", cool="switching")
    if code == "switching_off":
        return Message("switching", "Перемикання вщухли", "Мережа знову стабільна.", "switching")
    if code in ("soc_below_20", "soc_below_10"):
        return Message("battery", f"Батарея {data.get('soc', v.get('soc', 0)):.0f} %", "Заряд низький. " + runway(v, settings), "soc", code == "soc_below_10")
    if kind == "current":
        over = code.endswith("_over")
        if data.get("state") == "off":
            return Message("current", f"Фаза {data['phase']}: струм у нормі", text, "current_" + data["phase"])
        return Message("current", f"Фаза {data['phase']}: {'перевантаження' if over else 'великий струм'}",
                       f"{text}. Вимкніть щось потужне на цій фазі або зменште заряд батареї.", "current_" + data["phase"], over,
                       cool="current")
    if kind in ("fault", "warning"):
        c = _SEVERITY.get(code)
        if not c or c["severity"] == "grid":         # "no grid" and the like are told in plain words above
            return None
        if data.get("state") == "off":
            return Message("alarms", f"Знято: {c['title']}", code, "alarm_" + code)
        fault = kind == "fault"
        return Message("alarms", f"{'Аварія' if fault else 'Попередження'}: {c['title']}", f"{code}. {c.get('action') or ''}".strip(), "alarm_" + code, fault)
    if kind == "auto" and code in ("stopped", "manual"):
        return Message("alarms", "Автоматику заряду зупинено", text, "auto", bool(data.get("urgent")))
    if kind == "auto" and code == "not_returned":
        return Message("alarms", "Перевірте налаштування заряду", text, "auto", True)
    if kind == "bms" and data.get("to"):
        return Message("alarms", "Батарея повідомляє про проблему", text, "alarm_" + code, code == "bms_fault")
    return None


def is_quiet(t: float) -> bool:
    h = time.localtime(t).tm_hour
    return h >= QUIET_FROM or h < QUIET_TO


def _write(path: Path, obj):
    files.write(path, json.dumps(obj, ensure_ascii=False, indent=1))


def _read(path: Path) -> dict:
    try:
        return files.read_object(path)
    except FileNotFoundError:
        return {}


def _settings(saved: dict) -> dict:
    rules = saved.get("rules") or {}
    a = saved.get("breaker_a")
    if not isinstance(rules, dict) or not (a is None or type(a) in (int, float)):
        raise files.Damaged("unexpected contents")
    return {"breaker_a": a, "quiet": bool(saved.get("quiet", False)),
            "rules": {**DEFAULTS["rules"], **{k: bool(x) for k, x in rules.items() if k in RULES}}}


def _phone_ok(p) -> bool:
    try:
        webpush.check_subscription({"endpoint": p["endpoint"], "keys": {"p256dh": p["p256dh"], "auth": p["auth"]}})
        return isinstance(p["name"], str) and type(p["added"]) in (int, float)
    except (KeyError, TypeError, ValueError):
        return False


def sub_id(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode()).hexdigest()[:16]


class Notifier:
    def __init__(self, settings_path: Path, secrets_path: Path, enabled: bool = True):
        self.settings_path, self.secrets_path, self.enabled = Path(settings_path), Path(secrets_path), enabled
        self.damage: list[str] = []                   # texts for the journal: which files were damaged and what that means
        self.settings = self._load_settings()
        self._sec, self.key = self._load_secrets()
        self.phones: dict[str, dict] = self._sec["phones"]
        self._since: dict[str, float] = {}
        self._sent: dict[str, float] = {}
        self._last_on: dict[str, str] = {}
        self._muted: set[str] = set()                 # tags whose "on" was held back: their "off" is not sent either
        self._tasks: set[asyncio.Task] = set()
        self._link_told = self._hang_told = False

    # ---- files: notifications are not worth a gateway that does not start ----------
    def _load_settings(self) -> dict:
        try:
            return _settings(_read(self.settings_path))
        except files.Damaged as e:
            if self.enabled:
                files.try_set_aside(self.settings_path, e)
            self.damage.append(f"Файл {self.settings_path.name} був пошкоджений. Перевірте налаштування сповіщень: вони повернулися до початкових")
        except OSError as e:
            log.error("%s cannot be read: %s", self.settings_path.name, e)
        return _settings({})

    def _load_secrets(self) -> tuple[dict, object]:
        save = self.enabled
        try:
            sec = _read(self.secrets_path)
            if sec.get("key"):
                try:
                    key = webpush.load_key(sec["key"])
                    webpush.public_bytes(key)
                except Exception as e:                # the library has many ways to say that this is no key
                    raise files.Damaged(f"key: {type(e).__name__}") from e
                phones = sec.get("phones") or {}
                good = {i: p for i, p in phones.items() if _phone_ok(p)} if isinstance(phones, dict) else {}
                if len(good) != len(phones):
                    log.error("%s: %d damaged phones left out", self.secrets_path.name, len(phones) - len(good))
                    self.damage.append(f"Файл {self.secrets_path.name} був пошкоджений. Увімкніть сповіщення на телефоні знову")
                return {**sec, "phones": good}, key
        except files.Damaged as e:
            if self.enabled:
                files.try_set_aside(self.secrets_path, e)
            self.damage.append(f"Файл {self.secrets_path.name} був пошкоджений. Увімкніть сповіщення на телефоні знову")
        except OSError as e:                          # maybe only for now: the file stays as it is
            log.error("%s cannot be read, no phone gets notifications: %s", self.secrets_path.name, e)
            save = False
        sec = {"key": webpush.new_key_pem(), "phones": {}}
        if save:
            try:
                _write(self.secrets_path, sec)
            except OSError as e:
                log.error("%s not saved: %s", self.secrets_path.name, e)
        return sec, webpush.load_key(sec["key"])

    # ---- settings and phones ---------------------------------------------------
    @property
    def breaker_a(self):
        return self.settings["breaker_a"]

    def public(self) -> dict:
        """For the page: no keys, no endpoints."""
        return {"public_key": webpush.b64(webpush.public_bytes(self.key)), "settings": self.settings, "enabled": self.enabled,
                "phones": [{"id": i, "name": p["name"], "added": p["added"], "ok": p.get("ok"), "error": p.get("error")}
                           for i, p in self.phones.items()]}

    def update_settings(self, new: dict):
        s = json.loads(json.dumps(self.settings))
        if "breaker_a" in new:
            a = new["breaker_a"]
            if a is not None and (isinstance(a, bool) or not isinstance(a, (int, float)) or not 6 <= a <= 125):
                raise ValueError("breaker_a: 6..125")
            s["breaker_a"] = a
        if "quiet" in new:
            if not isinstance(new["quiet"], bool):
                raise ValueError("quiet")
            s["quiet"] = new["quiet"]
        for k, x in (new.get("rules") or {}).items():
            if k not in RULES or not isinstance(x, bool):
                raise ValueError(f"rule {k}")
            s["rules"][k] = x
        _write(self.settings_path, s)
        self.settings = s

    def add_phone(self, sub: dict, name: str, lang: str = i18n.SOURCE) -> str:
        s = webpush.check_subscription(sub)
        i = sub_id(s["endpoint"])
        if i not in self.phones and len(self.phones) >= MAX_PHONES:
            raise ValueError("too many phones")
        self.phones[i] = {**s, "name": (name or "Телефон")[:60], "lang": lang, "added": self.phones.get(i, {}).get("added") or time.time()}
        self._save_phones()
        return i

    def set_lang(self, i: str, lang: str):
        if i in self.phones:
            self.phones[i]["lang"] = lang
            self._save_phones()

    def remove_phone(self, i: str) -> bool:
        gone = self.phones.pop(i, None) is not None
        if gone:
            self._note_phones()
        return gone

    def _save_phones(self):
        if self.enabled:
            _write(self.secrets_path, self._sec)

    def _note_phones(self):
        """After a delivery: how it went is worth a line in the file, but not a failure when the disk is full."""
        try:
            self._save_phones()
        except OSError as e:
            log.warning("%s not saved: %s", self.secrets_path.name, e)

    # ---- events ------------------------------------------------------------------
    def on_event(self, t: float, kind: str, code: str, text: str, data: dict | None, v: dict, settings: dict):
        m = compose(kind, code, text, data, v, settings, self._since, t)
        if m:
            self.push(m, t)

    def push(self, m: Message, t: float) -> bool:
        closing = m.tag in self._muted and not m.urgent and not m.cool
        if closing:
            self._muted.discard(m.tag)
            return False
        held = not self.settings["rules"].get(m.rule, True) or (self.settings["quiet"] and not m.urgent and is_quiet(t))
        if not held and m.cool:
            last = self._sent.get(m.tag, 0)
            # "over the rating" after "close to it" is news; the same thing again within minutes is not
            held = t - last < COOLDOWN_S[m.cool] and not (m.urgent and self._last_on.get(m.tag) != m.title)
        if held:
            if m.cool:
                self._muted.add(m.tag)
            return False
        self._muted.discard(m.tag)
        self._sent[m.tag] = t
        if m.cool:
            self._last_on[m.tag] = m.title
        for i in list(self.phones):
            self._spawn(self._deliver(i, m, t))
        return True

    def _spawn(self, coro):
        if not self.enabled:
            coro.close()
            return
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ---- delivery ------------------------------------------------------------------
    async def _post(self, url: str, body: bytes, headers: dict) -> int:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.post(url, data=body, headers=headers, allow_redirects=False) as r:
                return r.status

    async def _once(self, p: dict, m: Message, t: float) -> int:
        if not self.enabled:
            return 403
        lang = p.get("lang", i18n.SOURCE)
        payload = json.dumps({"title": i18n.tr(m.title, lang), "body": i18n.tr(m.body, lang), "tag": m.tag, "t": int(t), "urgent": m.urgent,
                              "lang": lang, "at": i18n.tr("О {0}.", lang)}, ensure_ascii=False).encode()
        return await self._post(p["endpoint"], webpush.encrypt(payload, p["p256dh"], p["auth"]), {
            "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(KEEP_TRYING_S),
            "Urgency": "high" if m.urgent else "normal", "Authorization": webpush.vapid_header(p["endpoint"], self.key)})

    async def _deliver(self, i: str, m: Message, t: float) -> bool:
        started, n = time.monotonic(), 0
        while True:
            p = self.phones.get(i)
            if p is None or self._sent.get(m.tag, t) > t:      # removed, or a newer message already says more
                return False
            try:
                status = await self._once(p, m, t)
                error = None if 200 <= status < 300 else f"HTTP {status}"
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                status, error = 0, type(e).__name__
            if error is None:
                p.update(ok=time.time(), error=None)
                self._note_phones()
                return True
            if status in (404, 410):                           # the phone cancelled: its address no longer exists
                log.info("phone %s unsubscribed", i)
                self.remove_phone(i)
                return False
            p["error"] = error
            retry = status == 0 or status == 429 or status >= 500
            if not retry or time.monotonic() - started > KEEP_TRYING_S:
                log.warning("notification not delivered to %s: %s", i, error)
                self._note_phones()
                return False
            await asyncio.sleep(RETRY_S[min(n, len(RETRY_S) - 1)])
            n += 1

    async def test(self, i: str) -> str | None:
        """One immediate try. None when the push service accepted it, else the reason."""
        if not self.enabled:
            return "Web Push disabled"
        p = self.phones.get(i)
        if p is None:
            return "phone not found"
        try:
            status = await self._once(p, Message("test", "Сповіщення працюють", "Так виглядатимуть повідомлення від інвертора.", "test", True), time.time())
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            return type(e).__name__
        if status in (404, 410):
            self.remove_phone(i)
        elif 200 <= status < 300:
            p.update(ok=time.time(), error=None)
            self._note_phones()
        return None if 200 <= status < 300 else f"HTTP {status}"

    # ---- the link to the dongle: silence makes no events, so it is watched by the clock ------------
    def check_link(self, last_ok: float | None, started: float, t: float, hung: bool = False):
        quiet_for = t - (last_ok or started)
        if hung and not self._hang_told:
            self._hang_told = self._link_told = True
            self._since.setdefault("link", t - quiet_for)
            self.push(Message("link", "Донгл завис", "Він відхиляє кожне підключення. Вийміть донгл з інвертора на 10 секунд і вставте знову, шлюз підключиться сам.", "link"), t)
        if not self._link_told and quiet_for > LINK_LOST_S:
            self._link_told = True
            self._since["link"] = t - quiet_for
            self.push(Message("link", "Немає зв'язку з інвертором", f"Шлюз не отримує даних уже {dur(quiet_for)}. Інші сповіщення не надходитимуть, доки зв'язок не відновиться.", "link"), t)
        elif self._link_told and quiet_for < 60 and not hung:
            self._link_told = self._hang_told = False
            self.push(Message("link", "Зв'язок з інвертором відновлено", f"Даних не було {dur(t - self._since.pop('link', t))}.", "link"), t)

    async def run(self, gw):
        started = time.time()
        while True:
            await asyncio.sleep(15)
            try:
                self.check_link(gw.status.get("last_ok"), started, time.time(), bool(gw.status.get("hung")))
            except Exception:
                log.exception("link watch")

    async def close(self):
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
