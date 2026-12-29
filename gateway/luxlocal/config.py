"""Runtime configuration. Defaults live here; overrides in config.json (see config.example.json)."""
from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

from . import files

# config.json, data/ and secrets/ live here. Installed copies (Docker, Windows) keep them apart from the code.
APP = Path(os.environ.get("LUXLOCAL_HOME") or Path(__file__).resolve().parents[1])
SECRETS = APP / "secrets"             # login hash and notification keys, created at run time, never in git
CONFIG_PATH = APP / "config.json"

log = logging.getLogger("luxlocal.config")


@dataclass
class Config:
    dongle_host: str = ""                     # address of the Wi-Fi dongle in the home network
    dongle_port: int = 8000
    dongle_serial: str = ""
    inverter_serial: str = ""                 # checked on every connection
    db_path: str = str(APP / "data" / "luxlocal.db")
    http_host: str = "127.0.0.1"              # phones and the internet reach it through Tailscale (:8443 -> 127.0.0.1:48890);
                                              # every request needs a login (auth.py), plain http is never opened to the LAN
    http_port: int = 48890
    lan_enabled: bool = False                 # https for the home network (lan.py); the setup page switches it
    lan_port: int = 48891
    fast_period: float = 5.0                  # input 0..39 (phases, power, SOC)
    full_period: float = 30.0                 # all input blocks
    modules_period: float = 60.0              # BMS module area 5000..5121
    holding_period: float = 300.0             # full holding image
    io_timeout: float = 5.0
    language: str = ""                        # "uk" or "en" for browsers where nobody chose one; empty: what the browser asks for
    model: str = "auto"                       # or the name of a profile in models.py, chosen by the owner for a similar inverter
    retention_days: int = 120                 # raw frames; events and settings history are kept forever
    writes_enabled: bool = False              # changing the inverter is off until the owner turns it on
    write_allow: list = field(default_factory=list)   # what may be written: holding addresses and groups of editable.py (never control.DENY)
    write_model: str = ""                     # the owner confirms the model; writing works only for the one the map was checked on
    input_blocks: list = field(default_factory=lambda: [[0, 40], [40, 40], [80, 40], [120, 40], [160, 40], [200, 33]])
    module_blocks: list = field(default_factory=lambda: [[5000, 40], [5040, 40], [5080, 40], [5120, 7]])
    holding_blocks: list = field(default_factory=lambda: [[0, 40], [40, 40], [80, 40], [120, 40], [160, 40], [200, 40],
                                                          [240, 40], [280, 40], [320, 47]])
    # H500-723 (weekly schedules) are NOT served by TriP2: the dongle answers with a copy of I0-39.


def validate(cfg: Config) -> None:
    for key in ("writes_enabled", "lan_enabled"):          # "false" in quotes would count as true
        if type(getattr(cfg, key)) is not bool:
            raise ValueError(f"{key} must be a JSON boolean")
    if not isinstance(cfg.write_model, str) or not isinstance(cfg.write_allow, list) or any(
            not isinstance(x, str) and not (type(x) is int and 0 <= x <= 65535) for x in cfg.write_allow):
        raise ValueError("invalid write_model or write_allow")
    for key in ("fast_period", "full_period", "modules_period", "holding_period", "io_timeout"):
        n = getattr(cfg, key)
        if type(n) not in (int, float) or not math.isfinite(n) or n <= 0:
            raise ValueError(f"{key} must be positive and finite")
    for key in ("http_port", "lan_port", "dongle_port"):
        port = getattr(cfg, key)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError(f"invalid {key}")
    if type(cfg.retention_days) is not int or cfg.retention_days < 1:
        raise ValueError("invalid retention_days")
    for key in ("input_blocks", "holding_blocks", "module_blocks"):
        blocks = getattr(cfg, key)
        if not isinstance(blocks, list) or (key == "input_blocks" and not blocks):
            raise ValueError(f"invalid {key}")
        for pair in blocks:
            if not (isinstance(pair, list) and len(pair) == 2 and all(type(x) is int for x in pair)
                    and pair[0] >= 0 and 1 <= pair[1] <= 125 and sum(pair) <= 65536):
                raise ValueError(f"invalid {key} range")


def load(path: Path = CONFIG_PATH) -> Config:
    cfg = Config()
    if path.exists():
        data = files.read_object(path)
        names = {f.name for f in fields(Config)}
        for k, v in data.items():
            if k in names:
                setattr(cfg, k, v)
        if cfg.dongle_serial and "language" not in data:
            cfg.language = "uk"               # set up before there was a choice: the dashboard stays as its owner knows it
    validate(cfg)
    return cfg


def save(changes: dict, path: Path = CONFIG_PATH):
    """Changes some values in config.json and keeps the rest, also names this version does not know."""
    data = files.read_object(path) if path.exists() else {}
    files.write(path, json.dumps({**data, **changes}, indent=2, ensure_ascii=False) + "\n")
    keep_good(path)


def good_copy(path: Path) -> Path:
    return path.parent / "data" / "config.good.json"


def keep_good(path: Path = CONFIG_PATH):
    """A copy of settings that work, for the day config.json is damaged. Never a reason to fail."""
    try:
        text, copy = path.read_text(encoding="utf-8-sig"), good_copy(path)
        if not copy.exists() or copy.read_text(encoding="utf-8", errors="replace") != text:
            files.write(copy, text)
    except (OSError, ValueError) as e:
        log.warning("no copy of %s was made: %s", path.name, e)


def load_or_recover(path: Path = CONFIG_PATH) -> tuple[Config, str | None]:
    """The settings and, when config.json was damaged, a text for the journal.

    Only a file that is not JSON counts as damaged. A wrong value was typed by the owner, who has to see it: ValueError.
    """
    try:
        cfg = load(path)
    except files.Damaged as e:
        files.try_set_aside(path, e)
    else:
        if path.exists():
            keep_good(path)
        return cfg, None
    try:
        old = files.read_object(good_copy(path))
        # the copy may be older than the owner's last word on this, so changing the inverter waits for a new permission
        old["writes_enabled"] = False
        text = json.dumps(old, indent=2, ensure_ascii=False) + "\n"
        files.write(good_copy(path), text)
        cfg = load(good_copy(path))
    except (OSError, ValueError) as e:
        log.error("no usable copy of %s (%s): starting without settings", path.name, e)
        return Config(), f"Файл {path.name} був пошкоджений, а справної копії немає. Підключіть інвертор знову на сторінці налаштування"
    try:
        files.write(path, text)
    except OSError as e:
        log.error("%s could not be written again: %s", path.name, e)
    log.warning("%s taken from its last good copy, writing to the inverter is off", path.name)
    return cfg, f"Файл {path.name} був пошкоджений. Шлюз узяв останню справну копію; запис в інвертор вимкнено"
