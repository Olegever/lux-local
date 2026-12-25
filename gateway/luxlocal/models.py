"""Which register map fits the inverter that answered.

Every model needs its own checked map. For a model without one the gateway stores and shows raw registers:
a wrong number that looks right is worse than none. Stored raw words can be decoded later, once a map exists.

A new profile = a map file in maps/ plus an entry in PROFILES with what the inverter says about itself.
"""
from __future__ import annotations

import re

from .regmap import RegisterMap, default_map

IDENT = (7, 8, 19)                    # holding registers: firmware code (4 letters), device type code
RAW = "raw"
MODULE_SERIAL, MODULE_WORDS, MODULES = 5019, 30, 4    # where a battery module's serial number is (maps/catalog.csv)
SERIAL_TEXT = re.compile(r"(?=[A-Z]*(?:\d[A-Z]*){4})[A-Z0-9]{8,}")
PROFILES = {                          # name: (H19, firmware code, map)
    "trip2": (1, "GBaA", default_map),                       # checked on a TriP2-LB-3P 15K
}


def firmware(words: dict[int, int]) -> str:
    return b"".join(words[a].to_bytes(2, "little") for a in (7, 8)).decode("ascii", "replace")


def recognise(words: dict[int, int]) -> str | None:
    """Name of the profile, RAW for an inverter without one, None while the registers are not known."""
    if any(a not in words for a in IDENT):
        return None
    for name, (code, fw, _) in PROFILES.items():
        if words[19] == code and firmware(words) == fw:
            return name
    return RAW


def register_map(name: str | None) -> RegisterMap:
    return PROFILES[name][2]() if name in PROFILES else RegisterMap.empty()


async def read_ident(link) -> dict[int, int]:
    a, b = await link.read("holding", 7, 2)
    return {7: a, 8: b, 19: (await link.read("holding", 19, 1))[0]}


def serial_like(ws: dict[int, int]) -> set[int]:
    """Addresses that spell something like a serial number, wherever an unknown model keeps it: 8 or more
    capitals and digits in a row, four of them digits, in either byte order."""
    out: set[int] = set()
    for order in ("little", "big"):
        text, at = "", []
        for a in sorted(ws):
            if at and a != at[-1][0] + 1:
                text, at = text + " ", at + [(at[-1][0], False)]
            for b in ws[a].to_bytes(2, order):
                text += chr(b) if 32 < b < 127 else " "
                at.append((a, True))
        for m in SERIAL_TEXT.finditer(text):
            out |= {a for a, real in at[m.start():m.end()] if real}
    return out


def report(words: dict[str, dict[int, int]], serial: str, hidden: set) -> dict:
    """Registers to send to the developers for a new map, without serial numbers and the LCD password."""
    out = {}
    for space, ws in words.items():
        skip = {a for s, a in hidden if s == space}
        if len(serial) == 10 and serial.isascii():
            want = [int.from_bytes(serial.encode()[i:i + 2], "little") for i in range(0, 10, 2)]
            for a in ws:
                if [ws.get(a + i) for i in range(5)] == want:
                    skip |= set(range(a, a + 5))
        if space == "input":                                  # battery modules have serial numbers of their own
            skip |= {a for n in range(MODULES) for a in range(MODULE_SERIAL + n * MODULE_WORDS, MODULE_SERIAL + n * MODULE_WORDS + 8)}
        skip |= serial_like(ws)
        out[space] = {str(a): w for a, w in sorted(ws.items()) if a not in skip}
    return out
