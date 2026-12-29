"""Daily copy of the database (events and settings history are kept forever and exist nowhere else).

Runs in a worker thread with its own read-only connection, so polling and the web server keep going.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path

from . import files
from .store import Store, check_mark, is_damage

log = logging.getLogger("luxlocal.backup")

KEEP = 3          # newest daily copies kept
AFTER_HOUR = 3    # local hour after which the day's copy is made (quiet time)
CHECK_PERIOD = 600
SPARE = 200 * 2 ** 20      # free space that a copy must leave: the gateway goes on recording


def due(folder: Path, now: float | None = None) -> Path | None:
    """Path of today's copy if it should be made now, else None."""
    lt = time.localtime(now)
    if lt.tm_hour < AFTER_HOUR:
        return None
    target = folder / f"luxlocal-{time.strftime('%Y-%m-%d', lt)}.db"
    return None if target.exists() else target


class NoRoom(Exception):
    pass


def make(db_path: Path, target: Path, keep: int = KEEP) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".part")
    tmp.unlink(missing_ok=True)
    size, free = db_path.stat().st_size, shutil.disk_usage(target.parent).free
    if free < size + SPARE:
        raise NoRoom(f"{free / 1e6:.0f} MB free, a copy needs {size / 1e6:.0f} MB and {SPARE / 1e6:.0f} MB to spare")
    src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst, pages=4096, sleep=0.05)   # chunks: the gateway can keep writing meanwhile
        ok = dst.execute("pragma quick_check").fetchone()[0]
        if ok != "ok":
            raise RuntimeError(f"copy failed quick_check: {ok}")
    except BaseException:
        dst.close()
        tmp.unlink(missing_ok=True)               # half a copy must not fill the disk
        raise
    finally:
        dst.close()
        src.close()
    tmp.replace(target)
    for old in sorted(target.parent.glob("luxlocal-*.db"))[:-keep]:
        old.unlink(missing_ok=True)
    log.info("backup %s (%.1f MB)", target.name, target.stat().st_size / 1e6)
    return target


async def run(db_path: Path, stop: asyncio.Event):
    """Check the local date independently of the inverter connection."""
    folder = db_path.parent / "backup"
    while not stop.is_set():
        try:
            target = due(folder)
            if target is not None:
                await asyncio.to_thread(make, db_path, target)
        except NoRoom as e:
            log.warning("no backup today: %s", e)
        except Exception:
            log.exception("backup failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=CHECK_PERIOD)
        except asyncio.TimeoutError:
            pass


# ---- a damaged database at start ---------------------------------------------------------
def _sound(path: Path) -> bool:
    try:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            return db.execute("pragma quick_check(1)").fetchone()[0] == "ok"
        finally:
            db.close()
    except sqlite3.DatabaseError as e:
        if is_damage(e):
            return False
        raise


def _open(path: Path, copies: list[Path]) -> Store:
    """The database as it is. Raises sqlite3.DatabaseError or Damaged when it is broken."""
    if copies and path.exists() and path.stat().st_size == 0:      # SQLite would take it for a new one and lose the history silently
        raise files.Damaged("empty file")
    mark = check_mark(path)
    if mark.exists():
        log.warning("damage was met in %s: checking all of it", path.name)
        if path.exists() and not _sound(path):
            raise files.Damaged("quick_check failed")
        mark.unlink(missing_ok=True)
    store = Store(path)
    try:
        store.probe()
    except BaseException:
        store.db.close()
        raise
    return store


def open_store(path: Path, restore: bool = True) -> tuple[Store, str | None]:
    """The database and, when it was damaged, a text for the journal.

    A damaged one is set aside, never deleted, and the newest sound daily copy takes its place, or an empty database.
    restore=False: the copies belong to another database (the simulator).
    """
    path = Path(path)
    copies = sorted((path.parent / "backup").glob("luxlocal-*.db"), reverse=True) if restore else []
    try:
        return _open(path, copies), None
    except (sqlite3.DatabaseError, files.Damaged) as e:
        if not isinstance(e, files.Damaged) and not is_damage(e):
            raise                                 # locked, no rights, a full disk: the data is whole
        why = e
    log.error("%s is damaged: %s", path.name, why)
    part, used = path.with_name(path.name + ".part"), None
    for copy in copies:                           # the damaged file stays in its place until a sound copy is ready
        shutil.copyfile(copy, part)
        if _sound(part):
            used = copy
        for suffix in ("-wal", "-shm"):           # what the check may have left
            part.with_name(part.name + suffix).unlink(missing_ok=True)
        if used:
            break
        log.error("copy %s is damaged too", copy.name)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    kept = files.set_aside(path, stamp)
    for suffix in ("-wal", "-shm"):               # must not be applied to the copy
        side = path.with_name(path.name + suffix)
        if side.exists():
            os.replace(side, kept.with_name(kept.name + suffix))
    if used:
        os.replace(part, path)
    else:
        part.unlink(missing_ok=True)
    check_mark(path).unlink(missing_ok=True)
    store = Store(path)
    log.warning("%s: %s; the damaged file is kept as %s", path.name, f"restored from {used.name}" if used else "started empty", kept.name)
    if not used:
        return store, f"Базу даних було пошкоджено, а справної копії немає. Історія починається заново; старий файл: {kept.name}"
    _advice_only(store)
    return store, f"Базу даних було пошкоджено. Відновлено копію {used.name}, новіших записів немає; старий файл: {kept.name}"


def _advice_only(store: Store):
    """The copy may be older than the owner's decision to stop the automation, so it only advises until switched on again."""
    saved = store.meta_get("automation")
    if not isinstance(saved, dict):
        return
    for part in saved.values():
        if isinstance(part, dict) and part.get("mode") == "auto":
            part["mode"] = "advise"
    store.meta_set("automation", saved)
