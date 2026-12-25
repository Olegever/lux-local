"""Register map for TriP2 and decoding of raw register words.

Words are plain dicts {address: uint16}. Decoding never invents values: a field is
returned only when all of its words are present.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import codes

MAP_FILE = Path(__file__).with_name("maps") / "trip2.json"


@dataclass(frozen=True)
class Field:
    key: str
    space: str              # "input" | "holding"
    addr: int
    count: int
    kind: str               # u16 s16 u32 bool bitfield time_hm ascii block
    name_uk: str
    name_en: str
    unit: str = ""
    scale: float = 1
    rw: str = "R"
    bits: tuple[int, int] | None = None
    min: float | None = None
    max: float | None = None
    enum: dict = field(default_factory=dict, hash=False, compare=False)
    risk: str = "none"
    confidence: str = "unknown"
    group: str = "system"
    module: int | None = None
    note: str = ""

    @property
    def addresses(self) -> range:
        return range(self.addr, self.addr + self.count)

    def raw(self, words: dict[int, int]):
        """Raw integer (before scaling), or None if words are missing."""
        if any(a not in words for a in self.addresses):
            return None
        w = words[self.addr]
        if self.kind == "u32":
            return w | (words[self.addr + 1] << 16)
        if self.kind == "s16":
            return w - 0x10000 if w & 0x8000 else w
        if self.kind in ("bool", "bitfield"):
            lo, hi = self.bits
            return (w >> lo) & ((1 << (hi - lo + 1)) - 1)
        if self.kind in ("block", "ascii"):
            return [words[a] for a in self.addresses]
        return w

    def decode(self, words: dict[int, int]):
        r = self.raw(words)
        if r is None:
            return None
        if self.kind == "bool":
            return bool(r)
        if self.kind == "time_hm":
            return f"{r & 0xFF:02d}:{r >> 8:02d}"
        if self.kind == "version":
            return f"{r >> 8}.{r & 0xFF}"
        if self.kind == "ascii":
            b = b"".join(x.to_bytes(2, "little") for x in r)
            return "".join(c for c in b.split(b"\0")[0].decode("ascii", "replace") if " " <= c <= "~").strip()
        if self.kind == "block":
            return r
        if self.scale != 1:
            return round(r * self.scale, 6)
        return r

    def encode(self, value) -> int:
        """Physical value -> raw word for a whole-word writable field (no bit fields)."""
        if self.kind == "time_hm":
            hh, mm = (int(x) for x in str(value).split(":"))
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                raise ValueError("time out of range")
            return hh | (mm << 8)
        if self.kind not in ("u16", "s16"):
            raise ValueError(f"{self.key}: kind {self.kind} is not directly writable")
        r = round(float(value) / self.scale)
        if self.kind == "s16":
            if not -0x8000 <= r <= 0x7FFF:
                raise ValueError("out of s16 range")
            return r & 0xFFFF
        if not 0 <= r <= 0xFFFF:
            raise ValueError("out of u16 range")
        return r


class RegisterMap:
    def __init__(self, path: Path = MAP_FILE):
        data = json.loads(path.read_text(encoding="utf-8"))
        self.model = data["model"]
        self.codes = {k: {int(c): t for c, t in v.items()} for k, v in data["codes"].items()}
        self.fields: list[Field] = []
        for f in data["fields"]:
            f = dict(f)
            f.pop("signed", None)
            if f.get("bits"):
                f["bits"] = tuple(f["bits"])
            if f.get("enum"):
                f["enum"] = {int(k): v for k, v in f["enum"].items()}
            self.fields.append(Field(**f))
        self.by_key = {f.key: f for f in self.fields}

    @classmethod
    def empty(cls) -> "RegisterMap":
        """For an inverter without a checked map: decodes nothing, so nothing can be shown wrong or written."""
        m = cls.__new__(cls)
        m.model, m.codes, m.fields, m.by_key = "", {"fault": {}, "warning": {}}, [], {}
        return m

    def __getitem__(self, key: str) -> Field:
        return self.by_key[key]

    def space(self, space: str) -> list[Field]:
        return [f for f in self.fields if f.space == space]

    def decode(self, space: str, words: dict[int, int], include_unknown: bool = True) -> dict:
        out = {}
        for f in self.space(space):
            if f.confidence == "n/a" or (not include_unknown and f.confidence == "unknown"):
                continue
            v = f.decode(words)
            if v is not None:
                out[f.key] = v
        return out

    def alarms(self, words: dict[int, int]) -> list[dict]:
        """Active fault/warning bits from I60-I63 with their text."""
        out = []
        for kind, key in (("fault", "fault_bits"), ("warning", "warning_bits")):
            v = self[key].raw(words) if key in self.by_key else None
            if not v:
                continue
            for bit in range(32):
                if v >> bit & 1:
                    code = ("E" if kind == "fault" else "W") + f"{bit:03d}"
                    d = codes.info(kind, bit)
                    out.append({**d, "text": d["title"], "text_en": self.codes[kind].get(bit, "")})
        return out


@lru_cache(maxsize=1)
def default_map() -> RegisterMap:
    return RegisterMap()
