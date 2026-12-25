"""Runtime configuration. Defaults live here; overrides in config.json (see config.example.json)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

# config.json, data/ and secrets/ live here. Installed copies (Docker, Windows) keep them apart from the code.
APP = Path(os.environ.get("LUXLOCAL_HOME") or Path(__file__).resolve().parents[1])
SECRETS = APP / "secrets"             # login hash and notification keys, created at run time, never in git
CONFIG_PATH = APP / "config.json"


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


def load(path: Path = CONFIG_PATH) -> Config:
    cfg = Config()
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        names = {f.name for f in fields(Config)}
        for k, v in data.items():
            if k in names:
                setattr(cfg, k, v)
        if cfg.dongle_serial and "language" not in data:
            cfg.language = "uk"               # set up before there was a choice: the dashboard stays as its owner knows it
    return cfg


def save(changes: dict, path: Path = CONFIG_PATH):
    """Changes some values in config.json and keeps the rest, also names this version does not know."""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**data, **changes}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
