"""Daily copy of the database (events and settings history are kept forever and exist nowhere else).

Runs in a worker thread with its own read-only connection, so polling and the web server keep going.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from pathlib import Path

log = logging.getLogger("luxlocal.backup")

KEEP = 3          # newest daily copies kept
AFTER_HOUR = 3    # local hour after which the day's copy is made (quiet time)
CHECK_PERIOD = 600


def due(folder: Path, now: float | None = None) -> Path | None:
    """Path of today's copy if it should be made now, else None."""
    lt = time.localtime(now)
    if lt.tm_hour < AFTER_HOUR:
        return None
    target = folder / f"luxlocal-{time.strftime('%Y-%m-%d', lt)}.db"
    return None if target.exists() else target


def make(db_path: Path, target: Path, keep: int = KEEP) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".part")
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst, pages=4096, sleep=0.05)   # chunks: the gateway can keep writing meanwhile
        ok = dst.execute("pragma quick_check").fetchone()[0]
        if ok != "ok":
            raise RuntimeError(f"copy failed quick_check: {ok}")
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
        except Exception:
            log.exception("backup failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=CHECK_PERIOD)
        except asyncio.TimeoutError:
            pass
