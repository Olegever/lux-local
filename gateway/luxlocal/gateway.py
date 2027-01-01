"""The gateway: sole owner of the dongle connection. Polls, stores, detects events, serves live state.

Never exits on errors: every cycle is guarded, the link reconnects with backoff.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import sqlite3
import time
from collections import deque

from . import backup, events, models
from .automation import Automation
from .current import CurrentWatch
from .switches import SwitchTracker
from .link import ReplayLink, is_link_failure
from .notify import Message, dur
from .store import Store, check_mark, is_damage, is_failure

log = logging.getLogger("luxlocal.gateway")


STORAGE_TELL_S = 60.0                 # a lock of a few seconds is not worth a message
HUNG_AFTER = 3                        # dials in a row that the dongle closed at once
STORAGE_RETRY_S = 4.0                 # one attempt per cycle while the database cannot be written


def storage_trouble(e: sqlite3.Error, folder) -> str:
    """Why nothing is recorded, for the page and the journal."""
    if is_damage(e):
        return "базу даних пошкоджено, перезапустіть шлюз"
    code = (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "базу даних зайняла інша програма"
    try:
        full = shutil.disk_usage(folder).free < 20 * 2 ** 20
    except OSError:
        full = False
    return "диск заповнений" if full or code == sqlite3.SQLITE_FULL else "помилка диска"


class Gateway:
    def __init__(self, cfg, link, store: Store):
        self.cfg, self.link, self.store = cfg, link, store
        # A database is one device's history, including the undo log and automation.
        self.owner = store.meta_get("inverter_serial")
        self.storage = None             # {"since", "error"} while the database cannot be written: the readings go on without it
        self._storage_retry, self._storage_told = 0.0, False
        self._unsaved: deque = deque(maxlen=1000)      # events that wait for the database
        # No serial yet (config.json lost or made anew): start, and the setup page accepts only the owner's inverter.
        if self.owner and cfg.inverter_serial and self.owner != cfg.inverter_serial:
            raise ValueError("Database belongs to another inverter. Use a separate LUXLOCAL_HOME.")
        # Adopt an existing installation before the wizard can change its settings.
        if not self.owner and cfg.inverter_serial and store.db.execute(
                "SELECT EXISTS(SELECT 1 FROM frames) OR EXISTS(SELECT 1 FROM settings) "
                "OR EXISTS(SELECT 1 FROM events)").fetchone()[0]:
            self._bind_device(cfg.inverter_serial)
        self.words = {"input": {}, "holding": dict(store.settings_image())}
        self.word_time = {"input": {}, "holding": {}}
        self.prev_state = None          # last successful decoded input state (for events)
        self.prev_alarms = set()
        self.recognised, self.profile, self.map = False, None, None
        self.proven = not getattr(link, "identify", False)     # the inverter named its model on this very connection (control.py)
        self._clock_addrs = None
        self._snap = (None, None)       # (cycles, snapshot): decoded once per poll, shared by all clients
        self.set_model()
        self._restore_prev()
        self.switches = self._restore_switches()
        self.current = CurrentWatch()
        self.notifier = None            # phone notifications (set by __main__); the gateway works without it
        self.finder = None              # looks for a dongle that got another address (wizard.follow, set by __main__)
        self._lost = 0                  # failed connections in a row
        self.status = {"link": "starting", "since": time.time(), "last_ok": None, "errors": 0, "cycles": 0}
        self._stable_link = None        # last of online/error: "link restored" needs error -> (connecting) -> online
        self.listeners: set[asyncio.Queue] = set()
        self._due = {"fast": 0.0, "full": 0.0, "modules": 0.0, "holding": 0.0}
        self._holding_queue: list = []
        self._skip_until: dict = {}     # (space,addr) -> time: blocks the device refuses
        self._fails: dict = {}
        self._last_purge = 0.0
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()    # ends a pause early: stop, or new connection settings
        self._link_use = asyncio.Lock() # held while a cycle uses the link; the setup page takes it to try another one
        self.write_lock = asyncio.Lock()
        self.written: dict[int, float] = {}   # holding address -> monotonic time of our last write to it
        self.automation = Automation(self)
        self._fresh_t = None                  # a new fast reading that the automation has not seen yet

    # ---- public state ------------------------------------------------------
    def limits(self) -> dict:
        return events.limits(self.map.decode("holding", self.words["holding"]))

    def _freshness(self, now):
        """A fresh fast poll must not renew an older PV, load, BMS or settings block."""
        cfg = self.cfg
        ages, stale, expired = {}, [], set()
        for space, blocks, period in (("input", cfg.input_blocks, cfg.full_period),
                                      ("input", cfg.module_blocks, cfg.modules_period),
                                      ("holding", cfg.holding_blocks, cfg.holding_period)):
            for addr, count in blocks:
                label = space[0].upper() + str(addr)
                # A single setting read back after a write cannot refresh its whole block.
                times = self.word_time[space]
                stamp = min((times.get(i, 0) for i in range(addr, addr + count)), default=0)
                age = now - stamp if stamp else None
                ages[label] = round(age, 1) if age is not None else None
                interval = cfg.fast_period if space == "input" and addr == cfg.input_blocks[0][0] else period
                if age is not None and (age < -5 or age > max(2 * interval, 45)):
                    stale.append(label)
                    if space == "input":
                        expired.update(range(addr, addr + count))
        return ages, stale, expired

    def power_stale(self, t) -> bool:
        """The power of the phases comes from a slower block than their voltage and may be much older."""
        expired = self._freshness(t)[2]
        return any(a in expired for p in "rst" for k in (f"import_w_{p}", f"export_w_{p}") if k in self.map.by_key
                   for a in self.map[k].addresses)

    def snapshot(self) -> dict:
        now = time.time()
        ages, stale, expired = self._freshness(now)
        key = (self.status["cycles"], self.status["link"], tuple(stale))
        if self._snap[0] != key:
            m = self.map
            settings = m.decode("holding", self.words["holding"])
            inputs = self.words["input"]
            if expired and self.status["link"] == "online":
                inputs = {a: v for a, v in inputs.items() if a not in expired}
            self._snap = (key, {
                "t": self.word_time["input"].get(self.cfg.input_blocks[0][0]),
                "status": dict(self.status),
                "profile": self.profile,
                "recognised": self.recognised,
                "values": m.decode("input", inputs),
                "alarms": m.alarms(self.words["input"]),
                "settings": settings,
                "settings_t": max(self.word_time["holding"].values(), default=None),
                "limits": events.limits(settings),
            })
        return {**self._snap[1], "now": now, "block_age_s": ages, "stale_blocks": stale,
                "switches": self.switches.counts(now),
                "breaker_a": self.notifier.breaker_a if self.notifier else None,
                "demo": getattr(self.link, "demo", False)}         # the page says that the data is invented

    def reread_settings(self):
        """What we remember is out of date: read all settings again now instead of in five minutes."""
        self._due["holding"] = 0.0

    def settings_changed(self):
        """After a write: pages get the new value at once, not with the next poll."""
        self._snap = (None, None)
        self._notify()

    def subscribe(self) -> asyncio.Queue:
        q = asyncio.Queue(maxsize=5)
        self.listeners.add(q)
        return q

    def unsubscribe(self, q):
        self.listeners.discard(q)

    def _notify(self, kind="state"):
        for q in list(self.listeners):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(kind)

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if hurry := getattr(self.link, "hurry", None):
            hurry.set()
        self._notify("stop")            # wake the live streams so they end and the web server can shut down

    # ---- the database may fail while the dongle is fine ----------------------
    def _keep(self, save, *args):
        """One write to the database. (True, result), or (False, None) when it cannot be written now.

        A full disk must neither stop the readings nor look like a lost dongle.
        """
        if self.storage and time.monotonic() < self._storage_retry:
            return False, None
        try:
            result = save(*args)
        except sqlite3.Error as e:
            if not is_failure(e):
                raise
            self._storage_failed(e)
            return False, None
        if self.storage:
            self._storage_works()
        return True, result

    def _storage_failed(self, e):
        now, text = time.time(), storage_trouble(e, self.store.path.parent)
        self._storage_retry = time.monotonic() + STORAGE_RETRY_S
        if self.storage is None or self.storage["error"] != text:
            log.error("the database cannot be written, the readings go on without a record: %s: %s", type(e).__name__, e)
            self.storage = {"since": self.storage["since"] if self.storage else now, "error": text}
            self.status["storage"] = self.storage
            if is_damage(e):
                with contextlib.suppress(OSError):
                    check_mark(self.store.path).touch()
        if not self._storage_told and now - self.storage["since"] >= STORAGE_TELL_S:
            self._storage_told = True
            self._tell("Шлюз не записує історію", f"Причина: {text}. Поточні показники працюють.")

    def _storage_works(self):
        was, told = self.storage, self._storage_told
        self.storage, self._storage_told = None, False
        self.status["storage"] = None
        lasted = time.time() - was["since"]
        log.warning("the database is written again after %.0f s", lasted)
        if lasted >= STORAGE_TELL_S:
            self._unsaved.append((time.time(), "system", "storage_back", f"Історія не записувалася {dur(lasted)}: {was['error']}", None))
        if told:
            self._tell("Шлюз знову записує історію", f"Записів не було {dur(lasted)}.")

    def _tell(self, title, body):
        if self.notifier:
            try:
                self.notifier.push(Message("alarms", title, body, "storage"), time.time())
            except Exception:
                log.exception("notification")

    def journal(self, t, kind, code, text, data=None):
        """An event for the journal. It waits in memory while the database cannot be written."""
        self._unsaved.append((t, kind, code, text, data))
        self._flush()

    def _flush(self):
        while self._unsaved:
            event = self._unsaved.popleft()
            if not self._keep(self.store.add_event, *event)[0]:
                self._unsaved.appendleft(event)
                return

    # ---- model of the inverter (models.py) ---------------------------------
    def set_model(self, ident: dict | None = None):
        """Pick the register map. profile: a name from models.PROFILES, "raw", or None until the inverter has answered."""
        if ident:
            self.words["holding"].update(ident)
        found = models.recognise(self.words["holding"]) if getattr(self.link, "identify", False) else "trip2"
        # chosen by the owner for a similar inverter: numbers are shown, but nothing is written (control.py)
        name = self.cfg.model if self.cfg.model in models.PROFILES and found else found
        self.recognised = found == name and name in models.PROFILES
        if name != self.profile or self.map is None:
            if self.map is not None:
                log.info("register map: %s", name)
            self.profile, self.map = name, models.register_map(name)
            self.prev_state, self.prev_alarms, self._clock_addrs = None, set(), None
        self._snap = (None, None)

    # ---- connection settings (wizard.py) -----------------------------------
    def _bind_device(self, serial):
        if not serial or self.owner == serial:
            return
        if self.owner:
            raise ValueError("Use a separate LUXLOCAL_HOME for another inverter")
        self.owner = serial
        self._keep(self.store.meta_set, "inverter_serial", serial)      # not saved: adopted at the next start, see __init__

    @property
    def needs_setup(self) -> bool:
        """The dongle's address or a serial number is missing. Never so for a replay or a demo link."""
        return getattr(self.link, "needs_setup", False)

    @contextlib.asynccontextmanager
    async def link_free(self, wake: bool = True):
        """No poll and no write runs inside, and the dongle's only connection is released. wake: poll again right after."""
        async with self.write_lock, self._link_use:
            await self.link.close()
            try:
                yield
            finally:
                if wake:
                    self._wake.set()

    async def use_link(self, link, settings: dict, ident: dict | None = None, held: bool = False):
        """Take new connection settings; link = one already connected with them, or None to connect in the next cycle."""
        if not held:
            async with self.link_free():
                return await self.use_link(link, settings, ident, held=True)
        if self.owner and self.owner != settings["inverter_serial"]:
            raise ValueError("Use a separate LUXLOCAL_HOME for another inverter")
        if link is not None:
            self._bind_device(settings["inverter_serial"])
        if settings["inverter_serial"] != self.cfg.inverter_serial and self.cfg.inverter_serial:
            self.prev_state, self.prev_alarms = None, set()      # another inverter: no events from comparing the two
            for space in ("input", "holding"):
                self.words[space].clear()
                self.word_time[space].clear()
        for k, v in settings.items():
            setattr(self.cfg, k, v)
        if link is not None:
            link.cfg, self.link = self.cfg, link
            self._skip_until.clear()
            self._fails.clear()
            self._set_link("online")
        self.set_model(ident)
        self.proven = ident is not None or not getattr(self.link, "identify", False)
        self._due = dict.fromkeys(self._due, 0.0)
        self._holding_queue = []

    # ---- main loop ---------------------------------------------------------
    async def run(self):
        if isinstance(self.link, ReplayLink) or getattr(self.link, "demo", False):
            await self._poll()
            return
        backup_stop = asyncio.Event()
        backup_task = asyncio.create_task(backup.run(self.store.path, backup_stop))
        try:
            await self._poll()
        finally:
            backup_stop.set()
            await backup_task

    async def _poll(self):
        backoff = 5.0
        while not self._stop.is_set():
            try:
                if self.needs_setup:
                    self._set_link("setup")
                    await self._sleep(60)
                    continue
                async with self._link_use:
                    if self._stop.is_set():
                        break
                    if not self.link.connected:
                        await self._connect()
                        backoff = 5.0
                    await self._tick()
                # outside of _link_use: a write takes write_lock, and link_free takes the two in the other order
                t, self._fresh_t = self._fresh_t, None
                if t is not None:
                    await self.automation.tick(t)
                await self._sleep_until_due()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # never die
                log.warning("cycle error: %s: %s", type(e).__name__, e)
                try:
                    self._set_link("error", f"{type(e).__name__}: {e}")
                except Exception:
                    log.exception("recording link error")
                await self.link.close()
                self._watch_hang()
                self._notify()
                if await self._find_moved():
                    backoff = 5.0
                    continue
                await self._sleep(backoff)
                backoff = min(backoff * 2, 120.0)
        await self.automation.close()
        await self.link.close()

    async def _find_moved(self) -> bool:
        if not self.finder or not self._lost or self._stop.is_set() or self.status.get("hung"):
            return False                      # a hung dongle is where it was, and a search would only knock on it once more
        try:
            return await self.finder(self._lost)
        except Exception as e:                # never die
            log.warning("search for the dongle: %s: %s", type(e).__name__, e)
            return False

    def _watch_hang(self):
        """A dongle that served us before and now closes every connection comes back only after it is pulled out."""
        if self.owner and getattr(self.link, "closed", 0) >= HUNG_AFTER and not self.status.get("hung"):
            t = self.store.clock.now()
            self.status["hung"] = t
            log.warning("the dongle hangs: it closes every connection")
            self.journal(t, "link", "dongle_hung", "Донгл завис: він у мережі, але відхиляє кожне підключення")

    async def _connect(self):
        self._set_link("connecting")
        self.proven = not getattr(self.link, "identify", False)
        try:
            await self.link.connect()
            self._bind_device(self.cfg.inverter_serial)
        except Exception:
            self._lost += 1
            raise
        self._lost = 0
        if getattr(self.link, "identify", False):
            try:
                self.set_model(await models.read_ident(self.link))
                self.proven = True
            except Exception as e:
                if is_link_failure(e) or self.profile is None:
                    raise
                log.warning("model not read, keeping %s: %s: %s", self.profile, type(e).__name__, e)
        self.status.pop("hung", None)
        self._skip_until.clear()                      # a fresh link gets every block retried
        self._fails.clear()
        self._set_link("online")

    def _set_link(self, state, detail=""):
        if self.status["link"] == state:
            return
        t = self.store.clock.now()
        self.status.update(link=state, since=t, detail=detail)
        self._keep(self.store.link_event, t, state, detail)
        if state in ("online", "error"):
            prev, self._stable_link = self._stable_link, state
            if state == "error" and prev != "error":
                self.journal(t, "link", "link_error", f"Зв'язок з донглом втрачено ({detail[:160]})")
            elif state == "online" and prev == "error":
                self.journal(t, "link", "link_online", "Зв'язок з донглом відновлено")

    async def _sleep(self, s):
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=s)
        except asyncio.TimeoutError:
            pass
        if not self._stop.is_set():
            self._wake.clear()

    async def _sleep_until_due(self):
        nxt = min(self._due.values())
        await self._sleep(max(0.2, nxt - time.monotonic()))

    # ---- one cycle -----------------------------------------------------------
    async def _read_blocks(self, space, blocks) -> dict[int, list[int]]:
        got = {}
        for addr, count in blocks:
            key = (space, addr)
            if self._skip_until.get(key, 0) > time.monotonic():
                continue
            try:
                words = await self.link.read(space, addr, count)
                if space == "holding" and self._looks_like_input(words):
                    raise ValueError(f"holding {addr} answered with input-register data (cross-talk)")
                got[addr] = words
                self._fails.pop(key, None)
            except Exception as e:
                if is_link_failure(e) or (space == "input" and addr == self.cfg.input_blocks[0][0]):
                    raise                             # the link is broken (or the vital block fails): reconnect
                n = self._fails[key] = self._fails.get(key, 0) + 1
                log.info("block %s%d refused (%s: %s), %d in a row", space, addr, type(e).__name__, str(e)[:160], n)
                if n >= 3:                            # device doesn't serve it: retry hourly
                    self._skip_until[key] = time.monotonic() + 3600
                    self._keep(self.store.link_event, self.store.clock.now(), "block_skipped", f"{space}{addr}+{count}: {e}")
                if self.link.connected is False:
                    raise
        return got

    def _looks_like_input(self, words) -> bool:
        """The dongle sometimes answers an unsupported holding read with its cached I0.. frame."""
        inp = self.words["input"]
        pairs = [(w, inp.get(i)) for i, w in enumerate(words[:24]) if inp.get(i) not in (None, 0)]
        if len(pairs) < 8:
            return False
        close = sum(1 for w, x in pairs if abs(w - x) <= max(30, x * 0.05))
        return close >= 0.8 * len(pairs)

    async def _tick(self):
        now = time.monotonic()
        cfg = self.cfg
        input_blocks = {}
        if now >= self._due["full"]:
            input_blocks = await self._read_blocks("input", cfg.input_blocks)
            self._due["full"] = now + cfg.full_period
            self._due["fast"] = now + cfg.fast_period
        elif now >= self._due["fast"]:
            input_blocks = await self._read_blocks("input", [cfg.input_blocks[0]])
            self._due["fast"] = now + cfg.fast_period
        if now >= self._due["modules"]:
            input_blocks.update(await self._read_blocks("input", cfg.module_blocks))
            self._due["modules"] = now + cfg.modules_period
        holding_blocks = {}
        if now >= self._due["holding"] and not self._holding_queue:
            self._holding_queue = list(cfg.holding_blocks)
            self._due["holding"] = now + cfg.holding_period
        if self._holding_queue:                       # spread holding reads over cycles: 3 blocks per tick
            batch, self._holding_queue = self._holding_queue[:3], self._holding_queue[3:]
            holding_blocks = await self._read_blocks("holding", batch)

        if not input_blocks and not holding_blocks:
            return
        t = self.store.clock.now()
        if self.store.clock.jump:
            exp, act = self.store.clock.jump
            self.store.clock.jump = None
            self.store.no_purge_until = t + 86400
            self.journal(t, "system", "clock_jump", f"Годинник ПК стрибнув на {act - exp:+.0f} с; очищення історії призупинено на добу")
        if input_blocks:
            self._keep(self.store.add_frames, t, "input", input_blocks)
            for a, ws in input_blocks.items():
                for i, w in enumerate(ws):
                    self.words["input"][a + i] = w
                    self.word_time["input"][a + i] = t
            self._detect(t)
        if holding_blocks:
            flat = {a + i: w for a, ws in holding_blocks.items() for i, w in enumerate(ws)
                    if self.written.get(a + i, -1.0) < now}
            if self._clock_addrs is None:
                self._clock_addrs = {a for f in self.map.space("holding") if f.group == "clock" for a in f.addresses}
            # the inverter clock ticks every read: kept live in memory, not written to the settings history
            # not saved now: the difference is found again at the next reading of the settings
            changed = self._keep(self.store.update_settings, t, {a: w for a, w in flat.items() if a not in self._clock_addrs})[1] or {}
            self.words["holding"].update(flat)
            for a in flat:
                self.word_time["holding"][a] = t
            self._settings_events(t, changed)
        self.status.update(last_ok=t, cycles=self.status["cycles"] + 1)
        if t - self._last_purge > 3600:
            self._last_purge = t
            self._keep(self.store.purge, t, cfg.retention_days)
        self._flush()
        self._notify()
        if cfg.input_blocks[0][0] in input_blocks:
            self._fresh_t = t

    def _event(self, t, kind, code, text, data=None):
        """Journal first; a notification must never get in the way of recording."""
        self.journal(t, kind, code, text, data)
        if self.notifier:
            try:
                self.notifier.on_event(t, kind, code, text, data, self.map.decode("input", self.words["input"]),
                                       self.map.decode("holding", self.words["holding"]))
            except Exception:
                log.exception("notification")

    def _detect(self, t):
        if self.profile not in models.PROFILES:
            return
        cur = self.map.decode("input", self.words["input"])
        alarms = self.map.alarms(self.words["input"]) if all(a in self.words["input"] for a in range(60, 64)) else None
        for kind, code, text, data in events.detect(self.map, self.prev_state, cur, self.prev_alarms,
                                                    alarms if alarms is not None else [
                                                        {"code": c, "kind": "", "text": ""} for c in self.prev_alarms],
                                                    self.limits()):
            self._event(t, kind, code, text, data)
            if code in ("backup_on", "backup_off"):
                self.switches.add(t)
        ev = self.switches.update(t)
        if ev:
            self._event(t, *ev)
        if not self.power_stale(t):                   # old power says nothing about the current now
            for ev in self.current.update(t, cur, self.notifier.breaker_a if self.notifier else None):
                self._event(t, *ev)
        self.prev_state = cur
        if alarms is not None:
            self.prev_alarms = {a["code"] for a in alarms}

    def _restore_prev(self):
        """Continue event detection across restarts: compare the first new read with the last stored one."""
        try:
            words = {}
            for a, (_t, ws) in self.store.latest_frames("input").items():
                words.update({a + i: w for i, w in enumerate(ws)})
            if 0 in words and 60 in words:
                self.prev_state = self.map.decode("input", words)
                self.prev_alarms = {a["code"] for a in self.map.alarms(words)}
        except Exception:
            log.exception("restore previous state")

    def _restore_switches(self) -> SwitchTracker:
        """Grid <-> backup switch times of the last day, and whether the 'frequent switching' warning is on."""
        try:
            now = time.time()
            evs = self.store.events(now - 26 * 3600, now, ["backup", "grid"])
            times = [e["t"] for e in evs if e["code"] in ("backup_on", "backup_off")]
            last = next((e["code"] for e in evs if e["code"] in ("switching_on", "switching_off")), None)
            return SwitchTracker(times, flapping=last == "switching_on")
        except Exception:
            log.exception("restore switches")
            return SwitchTracker()

    def _settings_events(self, t, changed):
        if self.profile not in models.PROFILES:       # which registers are a clock is not known: no events from ticking
            return
        # the inverter clock (H12-14) ticks every read: not a settings change
        clock = {a for f in self.map.space("holding") if f.group == "clock" for a in f.addresses}
        changed = {a: v for a, v in changed.items() if a not in clock or v[0] is None}
        if not changed:
            return
        first = all(old is None for old, _ in changed.values())
        if first:   # registers seen for the first time ever: one summary event, not one per block
            if not getattr(self, "_baseline_logged", False):
                self._baseline_logged = True
                self.journal(t, "setting", "baseline", "Перше зчитування налаштувань інвертора")
            return
        by_addr = {}
        for f in self.map.space("holding"):
            for a in f.addresses:
                by_addr.setdefault(a, []).append(f)
        for a, (old, new) in sorted(changed.items()):
            if old is None:
                continue
            names = []
            for f in by_addr.get(a, []):
                if f.key == "lcd_password":
                    names.append("пароль LCD (змінено)")
                    continue
                before = f.decode({**self.words["holding"], a: old})
                after = f.decode({**self.words["holding"], a: new})
                if before != after:
                    names.append(f"{f.name_uk}: {before} → {after}")
            text = "; ".join(names) or f"H{a}: {old} → {new}"
            self.journal(t, "setting", f"H{a}", text, {"addr": a, "old": old, "new": new})
