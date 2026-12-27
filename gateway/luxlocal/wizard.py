"""First-run setup: find the dongle, check the connection, save it; switch the home-network access on and off.

The dongle serves one client only, so the check goes through the gateway: it lets go of its own link first,
and a link that passed the check becomes the gateway's link instead of being dialled a second time.

The router may give the dongle another address later. After a few failed connections the gateway looks for it (follow) and moves
only to a host where the TLS handshake with the dongle's serial number and then the inverter's serial number both pass.
"""
from __future__ import annotations

import asyncio
import dataclasses
import ipaddress
import logging
import re
import time
from pathlib import Path

from . import config, i18n, lan, models
from .link import DongleLink

log = logging.getLogger("luxlocal.wizard")

SERIAL = re.compile(r"[A-Z0-9]{10}")
HOST = re.compile(r"(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*")
KEYS = ("dongle_host", "dongle_serial", "inverter_serial")
MAX_NETS = 3
SEARCH_AFTER = 4                      # failed connections in a row before the search; a short break of the Wi-Fi ends sooner
SEARCH_PAUSE = 600.0                  # seconds between searches, doubled while nothing is found
SEARCH_PAUSE_MAX = 3600.0
MAX_TRIES = 16                        # hosts with the dongle's port open that one search asks for the serial numbers


class SetupError(Exception):
    pass


def clean(body: dict) -> dict:
    v = {k: str(body.get(k) or "").strip() for k in KEYS}
    v["dongle_serial"], v["inverter_serial"] = v["dongle_serial"].upper(), v["inverter_serial"].upper()
    if not HOST.fullmatch(v["dongle_host"]):
        raise SetupError("Адреса донгла має вигляд 192.168.1.50.")
    try:
        ip = ipaddress.ip_address(v["dongle_host"])
    except ValueError:
        if re.fullmatch(r"[\d.]+", v["dongle_host"]):
            raise SetupError("Адреса донгла має вигляд 192.168.1.50.")
    else:
        if not lan.home_ip(str(ip)):
            raise SetupError("Це не адреса домашньої мережі.")
    if not SERIAL.fullmatch(v["dongle_serial"]):
        raise SetupError("Серійний номер донгла має 10 латинських літер і цифр.")
    if not SERIAL.fullmatch(v["inverter_serial"]):
        raise SetupError("Серійний номер інвертора має 10 латинських літер і цифр.")
    return v


def explain(e: BaseException) -> str:
    """What the owner can do about it; the technical text goes to the log."""
    text = str(e).lower()
    if "mismatch" in text and "serial" in text:
        return "Донгл відповів, але за ним інвертор з іншим серійним номером. Перевірте номер інвертора."
    if "tls" in text or "ssl" in text:
        return "Донгл не прийняв шифроване з'єднання. Перевірте серійний номер донгла. Старі донгли без шифрування поки не підтримуються."
    return ("Донгл не відповів. Перевірте адресу й обидва номери. Закрийте інші програми, що читають інвертор у домашній мережі: "
            "донгл приймає лише одне з'єднання.")


async def open_port(host: str, port: int, timeout: float) -> bool:
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    try:
        await asyncio.wait_for(w.wait_closed(), 1)
    except (OSError, asyncio.TimeoutError):
        pass
    return True


class Wizard:
    def __init__(self, gw, site: lan.LanSite, path: Path = config.CONFIG_PATH, lan_forced: bool = False,
                 link_factory=DongleLink, scan_timeout: float = 1.5):
        self.gw, self.site, self.path, self.lan_forced = gw, site, Path(path), lan_forced
        self.link_factory, self.scan_timeout = link_factory, scan_timeout
        self._scan, self._connect = asyncio.Lock(), asyncio.Lock()
        self._next_search, self._pause = 0.0, SEARCH_PAUSE

    def public(self) -> dict:
        c = self.gw.cfg
        return {**{k: getattr(c, k) for k in KEYS}, "needed": self.gw.needs_setup, "link": self.gw.status["link"],
                "lan": {"on": self.site.on, "forced": self.lan_forced, "error": self.site.error,
                        "urls": self.site.urls() if self.site.on else [], "fingerprint": self.site.fingerprint}}

    async def scan(self) -> dict:
        """Addresses in the home network with the dongle's port open. Only opens and closes a connection, sends nothing."""
        if self._scan.locked():
            raise SetupError("Пошук уже триває.")
        async with self._scan:
            mine, port = lan.addresses(), self.gw.cfg.dongle_port
            # the network of the address the dongle had comes first: it is reached also from Docker's own network
            old = [self.gw.cfg.dongle_host] if lan.home_ip(self.gw.cfg.dongle_host) else []
            nets = list(dict.fromkeys(ipaddress.ip_network(a + "/24", strict=False) for a in old + mine))[:MAX_NETS]
            # the dongle in use is not touched: a second connection could cost the gateway its only one
            used = self.gw.cfg.dongle_host if self.gw.link.connected else None
            hosts = [str(h) for n in nets for h in n.hosts() if str(h) not in mine and str(h) != used]
            many = asyncio.Semaphore(128)

            async def probe(h):
                async with many:
                    return h if await open_port(h, port, self.scan_timeout) else None
            found = [h for h in await asyncio.gather(*map(probe, hosts)) if h]
            return {"found": ([used] if used else []) + found, "nets": [str(n) for n in nets]}

    async def follow(self, failures: int) -> bool:
        """The gateway could not connect `failures` times in a row. True: the dongle was found at another address."""
        if failures <= 1:
            self._pause = SEARCH_PAUSE                        # a new outage; the time of the next search stays
        old = self.gw.cfg.dongle_host
        # a name instead of an address was typed on purpose and follows the dongle by itself
        if failures < SEARCH_AFTER or time.monotonic() < self._next_search or not lan.home_ip(old) or self._scan.locked():
            return False
        self._next_search = time.monotonic() + self._pause
        self._pause = min(self._pause * 2, SEARCH_PAUSE_MAX)
        wanted = {k: getattr(self.gw.cfg, k) for k in KEYS}
        hosts = [h for h in (await self.scan())["found"] if h != old]
        for host in hosts[:MAX_TRIES]:
            v = {**wanted, "dongle_host": host}
            trial = self.link_factory(dataclasses.replace(self.gw.cfg, **v))
            async with self.gw.link_free(wake=False):
                if self.gw.stopping or any(getattr(self.gw.cfg, k) != wanted[k] for k in KEYS):
                    return False                              # stopping, or the owner saved other settings meanwhile
                try:
                    await trial.connect()                     # both serial numbers are checked here
                    ident = await models.read_ident(trial)
                except BaseException as e:
                    await trial.close()
                    if not isinstance(e, Exception):
                        raise
                    log.info("%s is not the dongle: %s: %s", host, type(e).__name__, e)
                    continue
                try:
                    config.save({"dongle_host": host}, self.path)
                except (OSError, ValueError) as e:            # data still flows; after a restart it is searched again
                    log.warning("the new address was not saved: %s", e)
                await self.gw.use_link(trial, v, ident, held=True)
            self._next_search, self._pause = 0.0, SEARCH_PAUSE
            log.info("the dongle moved from %s to %s", old, host)
            self.gw.store.add_event(self.gw.store.clock.now(), "link", "dongle_moved", f"Донгл знайдено за новою адресою {host}")
            return True
        return False

    def _save(self, v: dict):
        """Whoever sets the gateway up also chooses the language that other browsers and phones start with."""
        cfg = self.gw.cfg
        cfg.language = cfg.language or i18n.CURRENT.get()
        config.save({**v, "language": cfg.language}, self.path)

    async def connect(self, body: dict) -> dict:
        """Check the connection and keep it. With "force" the settings are saved without a check (the inverter is off now)."""
        v = clean(body)
        if self._connect.locked():
            raise SetupError("Перевірка вже триває.")
        async with self._connect:
            if self.gw.owner and self.gw.owner != v["inverter_serial"]:
                return {"ok": False, "error": "Для іншого серійного номера потрібен окремий каталог LUXLOCAL_HOME."}
            if body.get("force") is True:
                async with self.gw.link_free():
                    if self.gw.owner and self.gw.owner != v["inverter_serial"]:
                        return {"ok": False, "error": "Для іншого серійного номера потрібен окремий каталог LUXLOCAL_HOME."}
                    self._save(v)
                    await self.gw.use_link(None, v, held=True)
                return {"ok": True, "checked": False}
            trial = self.link_factory(dataclasses.replace(self.gw.cfg, **v))
            async with self.gw.link_free():
                if self.gw.owner and self.gw.owner != v["inverter_serial"]:
                    return {"ok": False, "error": "Для іншого серійного номера потрібен окремий каталог LUXLOCAL_HOME."}
                try:
                    await trial.connect()
                    ident = await models.read_ident(trial)
                    self._save(v)
                except BaseException as e:
                    await trial.close()               # the dongle must not be left with a dead session
                    if not isinstance(e, Exception):
                        raise
                    log.warning("connection check failed: %s: %s", type(e).__name__, e)
                    if isinstance(e, OSError) and e.filename:       # config.json could not be written
                        raise SetupError("З'єднання є, але налаштування не вдалося зберегти: немає доступу до config.json.")
                    return {"ok": False, "error": explain(e)}
                await self.gw.use_link(trial, v, ident, held=True)
            log.info("inverter type %d, firmware %r: %s", ident[19], models.firmware(ident), self.gw.profile)
            return {"ok": True, "checked": True, "model_known": self.gw.recognised}

    async def set_model(self, name) -> dict:
        """The owner of an inverter without a map may look at it through the map of a similar model. Never allows writing."""
        if name != "auto" and name not in models.PROFILES:
            raise SetupError("Такої моделі немає.")
        config.save({"model": name}, self.path)
        self.gw.cfg.model = name
        self.gw.set_model()
        return {"profile": self.gw.profile, "recognised": self.gw.recognised}

    async def set_lan(self, on: bool, where: str) -> dict:
        if not on:
            if self.lan_forced:
                raise SetupError("Доступ увімкнено параметром запуску, тут його не вимкнути.")
            if where == "lan":
                raise SetupError("Ви зайшли саме через домашню мережу. Вимкнути цей доступ можна на комп'ютері зі шлюзом.")
        if on:
            if not await self.site.start():
                raise SetupError(f"Не вдалося відкрити порт {self.site.port}: можливо, його зайняла інша програма.")
        else:
            await self.site.stop()
        config.save({"lan_enabled": on}, self.path)
        self.gw.cfg.lan_enabled = on
        return self.public()
