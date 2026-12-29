"""SQLite storage: raw register frames, settings history, events, link log.

Raw words are stored as-is (little-endian uint16 arrays), so a corrected register map
re-decodes the whole history. One writer (the gateway process); readers use WAL.
"""
from __future__ import annotations

import json
import sqlite3
import time
from array import array
from pathlib import Path

from .codes import WARNINGS

# The inverter reports "no grid" and "grid out of limits" as warnings. They are outages, not faults of anything, so they are
# read as their own kind. Decided on reading: events written before count the same way.
GRID_WARNINGS = ",".join(f"'W{bit:03d}'" for bit, x in WARNINGS.items() if x[3] == "grid")
KIND = f"(case when kind='warning' and code in ({GRID_WARNINGS}) then 'gridcode' else kind end)"

SCHEMA = """
pragma journal_mode=wal;
pragma synchronous=normal;
create table if not exists frames(t real not null, space text not null, addr integer not null, words blob not null);
create index if not exists frames_idx on frames(space, addr, t);
create index if not exists frames_t on frames(t);
create table if not exists settings(t real not null, addr integer not null, word integer not null);
create index if not exists settings_idx on settings(addr, t);
create table if not exists events(id integer primary key, t real not null, kind text not null, code text, text text, data text);
create index if not exists events_t on events(t);
create index if not exists events_code_t on events(code,t);
create table if not exists linklog(t real not null, event text not null, detail text);
create index if not exists linklog_t on linklog(t);
create table if not exists hours(t integer primary key, data text);
create table if not exists promised(day text primary key, t real not null, kwh real not null, low real, high real);
create table if not exists watched(day text not null, model text not null, t real not null, data text not null, primary key(day, model));
create table if not exists meta(key text primary key, value text);
"""


def is_damage(e: BaseException) -> bool:
    """The file itself is broken (not a database, malformed), as opposed to a full disk or a lock."""
    return isinstance(e, sqlite3.DatabaseError) and (getattr(e, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def is_failure(e: BaseException) -> bool:
    """The database cannot be used now: a full disk, a disk error, a lock or damage. Not a mistake in our own query."""
    return isinstance(e, sqlite3.OperationalError) or is_damage(e)


def check_mark(path: Path) -> Path:
    """Left beside the database when damage was met at work: the next start then checks the whole file (backup.open_store)."""
    return path.with_name(path.name + ".check")


def pack(words) -> bytes:
    return array("H", words).tobytes()


def unpack(blob: bytes) -> list[int]:
    a = array("H")
    a.frombytes(blob)
    return a.tolist()


class Clock:
    """Wall clock for timestamps. Reports jumps of the PC clock while this process runs.

    Small backward steps (time sync nudging the clock) are clamped so timestamps stay ordered;
    a big correction is accepted as is: real time matters more than strict order.
    Jumps are measured only within one run: a restart after downtime is not a jump.
    """

    BIG = 120.0

    def __init__(self):
        self.last = 0.0
        self.last_mono = None
        self.jump = None          # (expected, actual) of the most recent jump

    def now(self) -> float:
        wall, mono = time.time(), time.monotonic()
        t = wall
        if self.last_mono is not None:
            expected = self.last + (mono - self.last_mono)
            if abs(wall - expected) > self.BIG:
                self.jump = (expected, wall)
            elif wall <= self.last:
                t = self.last + 0.001
        self.last, self.last_mono = t, mono
        return t


class Store:
    def __init__(self, path: str | Path, readonly: bool = False):
        self.path = Path(path)
        if readonly:
            self.db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10,
                                      check_same_thread=False)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            try:
                self.db.executescript(SCHEMA)
            except BaseException:
                self.db.close()               # Windows does not let anyone rename a file that is open
                raise
        self.clock = Clock()
        self.no_purge_until = 0.0

    def probe(self):
        """Touches what every start needs. Raises when the database is damaged there; the rest of the file is not read."""
        for table in ("frames", "settings", "events", "linklog", "hours", "promised", "watched", "meta"):
            self.db.execute(f"select * from {table} order by rowid desc limit 1").fetchall()
        self.db.execute("select * from meta").fetchall()
        self.settings_image()

    # ---- writes -------------------------------------------------------------
    def add_frames(self, t: float, space: str, blocks: dict[int, list[int]]):
        with self.db:
            self.db.executemany("insert into frames values(?,?,?,?)",
                                [(t, space, a, pack(w)) for a, w in blocks.items()])

    def update_settings(self, t: float, words: dict[int, int]) -> dict[int, tuple[int | None, int]]:
        """Store only holding words that changed. Returns {addr: (old, new)} (old None on first sight)."""
        current = self.settings_image()
        changed = {a: (current.get(a), w) for a, w in words.items() if current.get(a) != w}
        if changed:
            with self.db:
                self.db.executemany("insert into settings values(?,?,?)", [(t, a, n) for a, (_, n) in changed.items()])
        return changed

    def add_event(self, t: float, kind: str, code: str, text: str, data: dict | None = None):
        with self.db:
            self.db.execute("insert into events(t,kind,code,text,data) values(?,?,?,?,?)",
                            (t, kind, code, text, json.dumps(data, ensure_ascii=False) if data else None))

    def link_event(self, t: float, event: str, detail: str = ""):
        with self.db:
            self.db.execute("insert into linklog values(?,?,?)", (t, event, detail))

    def purge(self, now: float, days: int):
        """Delete old raw frames and link log. Skipped for a day after a clock jump."""
        if now < self.no_purge_until:
            return 0
        cutoff = now - days * 86400
        with self.db:
            n = self.db.execute("delete from frames where t<?", (cutoff,)).rowcount
            self.db.execute("delete from linklog where t<?", (cutoff,))
        return n

    def put_hour(self, t: int, h: dict | None):
        """Means of one hour for the solar forecast; None: nothing usable was recorded. Kept forever, about 1 MB a year."""
        with self.db:
            self.db.execute("insert or replace into hours values(?,?)", (t, json.dumps(h) if h else None))

    # ---- reads --------------------------------------------------------------
    def settings_image(self, at: float | None = None) -> dict[int, int]:
        if at is None:     # newest row per register by insertion order: right even after a clock correction
            rows = self.db.execute("select addr, word from settings where rowid in (select max(rowid) from settings group by addr)")
        else:
            rows = self.db.execute("select addr, word from settings s where t=(select max(t) from settings s2 "
                                   "where s2.addr=s.addr and s2.t<=?)", (at,))
        return dict(rows)

    def settings_history(self, since: float = 0, limit: int = 2000):
        return self.db.execute("select t, addr, word from settings where t>=? order by t desc limit ?",
                               (since, limit)).fetchall()

    def frames(self, space: str, addr: int, t0: float, t1: float):
        for t, blob in self.db.execute("select t, words from frames where space=? and addr=? and t between ? and ? order by t",
                                       (space, addr, t0, t1)):
            yield t, unpack(blob)

    def first_frame(self, space: str, addr: int) -> float | None:
        return self.db.execute("select min(t) from frames where space=? and addr=?", (space, addr)).fetchone()[0]

    def latest_frames(self, space: str) -> dict[int, tuple[float, list[int]]]:
        out = {}
        for (a,) in self.db.execute("select distinct addr from frames indexed by frames_idx where space=?", (space,)).fetchall():
            r = self.db.execute("select t, words from frames where space=? and addr=? order by t desc limit 1", (space, a)).fetchone()
            if r:
                out[a] = (r[0], unpack(r[1]))
        return out

    def events(self, t0: float, t1: float, kinds: list[str] | None = None, limit: int = 5000,
               before: tuple[float, int] | None = None):
        q, args = f"select id,t,{KIND},code,text,data from events where t between ? and ?", [t0, t1]
        if kinds:
            q += f" and {KIND} in (%s)" % ",".join("?" * len(kinds))
            args += kinds
        if before is not None:
            q += " and (t,id) < (?,?)"
            args.extend(before)
        q += " order by t desc, id desc limit ?"
        args.append(max(1, min(int(limit), 5000)))
        return [dict(id=i, t=t, kind=k, code=c, text=x, data=json.loads(d) if d else None)
                for i, t, k, c, x, d in self.db.execute(q, args)]

    def event_summary(self, t0: float, t1: float, days: list[float]):
        """Count by kind and browser-local day; older events share a single bucket."""
        bucket = "null"
        if days:
            bucket = "case " + " ".join("when t >= ? then ?" for _ in days) + " end"
        params = [value for i, day in reversed(list(enumerate(days))) for value in (day, i)]
        return [dict(kind=kind, day=day, count=count) for kind, day, count in self.db.execute(
            f"select {KIND} as k, {bucket} as day, count(*) from events where t between ? and ? group by k,day",
            (*params, t0, t1))]

    def outage_start(self, before: float):
        """Latest grid, backup and per-phase transitions strictly before the window."""
        groups = [("grid_lost", "grid_back"), ("backup_on", "backup_off"),
                  *(tuple(f"phase_{ph}_{state}" for state in ("lost", "low", "high", "ok")) for ph in "RST")]
        codes = [code for group in groups for code in group]
        values = ",".join("(?)" for _ in codes)
        rows = {code: dict(id=i, t=t, code=code, data=json.loads(data) if data else None)
                for i, t, code, data in self.db.execute(f"""
                    with codes(code) as (values {values})
                    select e.id, e.t, e.code, e.data from codes c join events e on e.id = (
                        select id from events where code=c.code and t<? order by t desc, id desc limit 1
                    )""", (*codes, before))}
        key = lambda e: (e["t"], e["id"])
        latest = [max((rows[c] for c in group if c in rows), key=key, default=None) for group in groups]
        grid = latest[0]
        # A whole-grid transition resets all earlier phase intervals.
        return sorted((e for i, e in enumerate(latest)
                       if e is not None and (i < 2 or grid is None or key(e) > key(grid))), key=key)

    def write_events(self, limit: int) -> list[dict]:
        """The newest writes to the inverter, whatever their age."""
        return [dict(id=i, t=t, text=x, data=json.loads(d) if d else None) for i, t, x, d in self.db.execute(
            "select id,t,text,data from events where kind='setting' and code glob 'write_H*' order by id desc limit ?", (limit,))]

    def hours(self, t0: float) -> dict[int, dict | None]:
        return {t: json.loads(d) if d else None for t, d in self.db.execute("select t, data from hours where t>=? order by t", (t0,))}

    def promise(self, day: str, t: float, kwh: float, span):
        """What was forecast for a day the evening before. The first word counts: it is not improved afterwards."""
        with self.db:
            self.db.execute("insert or ignore into promised values(?,?,?,?,?)", (day, t, kwh, *(span or (None, None))))

    def watch(self, day: str, t: float, models: dict[str, dict[int, float]]):
        """Tomorrow's sunlight by hour as each weather model saw it that evening, to compare the models later."""
        with self.db:
            self.db.executemany("insert or ignore into watched values(?,?,?,?)", [(day, m, t, json.dumps(x)) for m, x in models.items()])

    def promised(self, since: str) -> dict[str, float]:
        return dict(self.db.execute("select day, kwh from promised where day>=? order by day", (since,)))

    def link_log(self, t0: float, limit: int = 500):
        return self.db.execute("select t,event,detail from linklog where t>=? order by t desc limit ?", (t0, limit)).fetchall()

    def meta_get(self, key, default=None):
        r = self.db.execute("select value from meta where key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def meta_set(self, key, value):
        with self.db:
            self.db.execute("insert or replace into meta values(?,?)", (key, json.dumps(value)))
