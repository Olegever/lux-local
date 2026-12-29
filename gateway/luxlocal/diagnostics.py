"""The problem report: what an owner sends to the developers. Plain text, so that they can read all of it first.

Built from a list of allowed facts, never from whole files or settings. The only free text is the gateway's own
warnings and errors, and every such line goes through Scrubber: serial numbers, addresses, names of the computer
and its user, paths, passwords, keys and the location are taken out.
"""
from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import os
import platform
import re
import socket
import sys
from collections import deque
from pathlib import Path

from . import __version__, control, models

PACKAGE = Path(__file__).resolve().parent
LOG_LINES, LINE_CHARS = 80, 300
LINK_EVENTS = 20
KEEP_ADDRESSES = {"127.0.0.1", "0.0.0.0"}
# names that say nothing about anybody and would blank out ordinary words
COMMON_NAMES = {"lux", "luxlocal", "root", "user", "admin", "administrator", "app", "localhost", "system", "local service"}

LINE_START = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ (\w+) ")
RULES = [
    # a traceback keeps the file's name, never the folders above it
    (re.compile(r'File "(?:[^"\n]*[\\/])?([^"\\/\n]*)"'), r'File "\1"'),
    (re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.I), "<url>"),
    # a path goes to the end of the line or the closing quote: folder names may hold spaces
    (re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/][^'\"\n]*"), "<path>"),
    (re.compile(r"\\\\[^'\"\n]+"), "<path>"),
    (re.compile(r"(?<![\w.<])/(?:home|Users|root|var|etc|opt|usr|data|app|srv|mnt|media|tmp|run|volume\d*|share)(?=/)[^'\"\n]*"), "<path>"),
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "<email>"),
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"), "<mac>"),
    (re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)"), lambda m: m[0] if m[0] in KEEP_ADDRESSES else "<ip>"),
    (re.compile(r"(?<![\w:])(?=[0-9a-f:]*::|(?:[0-9a-f]{1,4}:){4})(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?:%\w+)?(?![\w:])", re.I), "<ip>"),
    (re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.(?:ts\.net|local|lan|home|duckdns\.org)\b", re.I), "<host>"),
    (re.compile(r"(?i)\b(password|passwd|token|secret|key|code|cookie|authorization|lat|lon|latitude|longitude)\b(['\"]?\s*[=:]\s*)(['\"]?)[^\s,;'\"}]+"), r"\1\2\3<hidden>"),
    (re.compile(r"(?<!\d)-?\d{1,3}\.\d{2,}\s*,\s*-?\d{1,3}\.\d{2,}(?!\d)"), "<place>"),
    # serial numbers: 8 or more capitals and digits with at least four digits; any run of 10 digits
    (re.compile(r"(?<![A-Za-z0-9])(?=[A-Z]*(?:\d[A-Z]*){4})[A-Z0-9]{8,}(?![A-Za-z0-9])"), "<serial>"),
    # keys and tokens: long runs of mixed characters
    (re.compile(r"(?<![\w+/=-])(?=[A-Za-z_+/=-]*\d)[A-Za-z0-9_+/=-]{24,}(?![\w+/=-])"), "<hidden>"),
]


class Scrubber:
    """Takes private details out of a line: first the values this gateway knows, then anything shaped like one."""

    def __init__(self, known: dict[str, list]):
        pairs = []
        for label, values in known.items():
            for v in values:
                v = str(v or "").strip()
                if len(v) >= 3 and v.lower() not in COMMON_NAMES and v not in KEEP_ADDRESSES:
                    pairs.append((v, f"<{label}>"))
        pairs.sort(key=lambda p: -len(p[0]))
        self.known = [(re.compile(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])", re.I), label) for v, label in pairs]

    def __call__(self, text: str) -> str:
        for rx, label in self.known:
            text = rx.sub(label, text)
        for rx, to in RULES:
            text = rx.sub(to, text)
        return text


def scrubber(cfg, night: dict) -> Scrubber:
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    host = socket.gethostname()
    return Scrubber({
        "serial": [cfg.dongle_serial, cfg.inverter_serial],
        "host": [cfg.dongle_host, host, host.split(".")[0]],
        "user": [user, Path.home().name],
        "place": [night.get("lat"), night.get("lon")],
    })


def build_id() -> str:
    """Tells apart two copies with the same version number. Line endings do not count."""
    h = hashlib.sha256()
    for p in sorted([*PACKAGE.rglob("*.py"), *PACKAGE.rglob("*.json"), *(PACKAGE.parent / "web").rglob("*.js")]):
        h.update(p.name.encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:8]


def install_kind() -> str:
    home = os.environ.get("LUXLOCAL_HOME", "")
    if Path("/.dockerenv").exists():
        return "docker"
    if sys.platform == "win32" and "programdata" in home.lower():
        return "windows installer"
    return "from source"


def log_tail(path: Path, lines: int = LOG_LINES) -> list[str]:
    """The last warnings and errors of the log, with the traceback lines that follow them."""
    out: deque[str] = deque(maxlen=lines)
    keep = False
    for p in (path.with_name(path.name + ".1"), path):      # the one before the last rotation first
        if not p.is_file():
            continue
        with p.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if m := LINE_START.match(line):
                    keep = m[1] in ("WARNING", "ERROR", "CRITICAL")
                if keep and line.strip():
                    out.append(line.rstrip("\n"))
    return list(out)


def when(t) -> str:
    return dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else "never"


def build(gw, links: list) -> str:
    """The report. `links` are rows of the link log, newest first."""
    cfg, st = gw.cfg, gw.status
    night = gw.automation.cfg.get("night", {})
    scrub = scrubber(cfg, night)

    def clean(x) -> str:
        return scrub(" ".join(str(x).split()))[:LINE_CHARS]

    holding = gw.words["holding"]
    ident = all(a in holding for a in models.IDENT)
    values = gw.map.decode("input", gw.words["input"]) if gw.profile in models.PROFILES else {}
    alarms = gw.map.alarms(gw.words["input"]) if gw.profile in models.PROFILES else []
    out = [
        "lux-local problem report",
        "Read it before you send it. Serial numbers, network addresses, passwords, keys and the location are left out.",
        "",
        "[gateway]",
        f"version: {__version__} (build {build_id()})",
        f"installed: {install_kind()}{', DEMO (invented inverter)' if getattr(gw.link, 'demo', False) else ''}",
        f"system: {platform.system()} {platform.release()} {platform.machine()}, Python {platform.python_version()}",
        f"history: {'not recorded, ' + clean(gw.storage['error']) if gw.storage else 'recorded'}",
        f"report made: {when(dt.datetime.now().timestamp())}",
        "",
        "[inverter]",
        f"profile: {gw.profile or 'not known yet'}{'' if gw.recognised else ' (not recognised)'}",
        f"model chosen in settings: {cfg.model}",
        f"device type: {holding[19] if ident else 'not read'}",
        f"firmware code: {clean(models.firmware(holding)) if ident else 'not read'}",
        f"battery modules seen: {values.get('bat_count', 'not known')}",
        f"active alarm codes: {', '.join(a['code'] for a in alarms) or 'none'}",
        "",
        "[dongle link]",
        f"set up: {'no' if gw.needs_setup else 'yes'}",
        f"state: {st.get('link')} since {when(st.get('since'))}",
        f"last reading: {when(st.get('last_ok'))}",
        f"readings since start: {st.get('cycles', 0)}, failures in a row: {st.get('errors', 0)}",
        f"last error: {clean(st.get('detail') or 'none')}",
        "",
        "[settings]",
        f"writing to the inverter allowed: {'yes' if control.allowed(cfg, gw.map) else 'no'}",
        "charge automation: " + ", ".join(f"{k} = {v.get('mode')}" for k, v in gw.automation.cfg.items()),
        f"sun for the night advice: {night.get('sun', 'not set')}",
        "",
        f"[link log, last {LINK_EVENTS}]",
        *([f"{when(t)} {e} {clean(d or '')}".rstrip() for t, e, d in links[:LINK_EVENTS]] or ["empty"]),
        "",
        f"[warnings and errors, last {LOG_LINES} lines]",
        *([scrub(x)[:LINE_CHARS] for x in log_tail(Path(cfg.db_path).with_name("luxlocal.log"))] or ["none"]),
        "",
    ]
    return "\n".join(out)
