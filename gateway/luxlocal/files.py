"""Small files that must survive a power cut: written whole or not at all, and a damaged one never stops the gateway."""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("luxlocal.files")


class Damaged(ValueError):
    """The file is there, but what is in it cannot be used."""


def write(path: Path, text: str):
    """The old file stays until the new one is really on the disk: without fsync a power cut can leave zeros under the new name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_object(path: Path) -> dict:
    """A JSON object. Damaged when it is anything else; OSError when the file cannot be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))      # Notepad may put a mark in front
    except ValueError as e:                                          # also bytes that are not UTF-8
        raise Damaged(f"{path.name}: {e}") from e
    if not isinstance(data, dict):
        raise Damaged(f"{path.name}: not a JSON object")
    return data


def set_aside(path: Path, stamp: str | None = None) -> Path:
    """Keeps a damaged file under another name: something may still be saved from it by hand."""
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    to = path.with_name(f"{path.name}.damaged-{stamp}")
    os.replace(path, to)
    return to


def try_set_aside(path: Path, why) -> None:
    """The same for a file the gateway can do without: a rename that fails is only told."""
    try:
        log.error("%s is damaged (%s), kept as %s", path.name, why, set_aside(path).name)
    except OSError as e:
        log.error("%s is damaged (%s) and cannot be set aside: %s", path.name, why, e)
