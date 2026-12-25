"""Languages of the pages, the API and the phone notifications.

The texts in the code are Ukrainian, and so is everything the journal keeps. They are translated on the way out, when a page asks:
a switch of the language therefore also changes what was written before. One file per language, web/lang/<code>.json:
  "text"     what the pages and web/*.js say; the page's own T() looks it up
  "gateway"  what the Python code says; "Фаза {0} зникла ({1} В)" fits every text of that form, its parts are translated too
Tests check that no text of the code is missing there.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import re
from functools import cached_property, lru_cache
from pathlib import Path

from .regmap import MAP_FILE

DIR = Path(__file__).resolve().parents[1] / "web" / "lang"
SOURCE = "uk"
OTHERS = ("en",)
LANGS = (SOURCE, *OTHERS)
CYRILLIC = re.compile("[А-Яа-яІіЇїЄєҐґ]")
CURRENT = contextvars.ContextVar("lang", default=SOURCE)      # of the request that is being answered


class Translation:
    def __init__(self, code: str):
        data = json.loads((DIR / f"{code}.json").read_text(encoding="utf-8"))
        self.text: dict[str, str] = data["text"]
        self.locale: str = data["locale"]
        # names of settings are part of journal texts; the map has them in English only
        names = {f["name_uk"]: f["name_en"] for f in json.loads(MAP_FILE.read_text(encoding="utf-8"))["fields"]}
        self.known = {**names, **{k: v for k, v in data["gateway"].items() if "{" not in k}}
        self.forms = [(k.split("{")[0], re.compile(re.sub(r"\\\{\d+\\\}", "(.+?)", re.escape(k)), re.DOTALL),
                       [int(n) for n in re.findall(r"\{(\d+)\}", k)], v)
                      for k, v in sorted(data["gateway"].items(), key=lambda x: -len(re.sub(r"\{\d+\}", "", x[0]))) if "{" in k]
        self.tr = lru_cache(maxsize=20000)(self._tr)

    @cached_property
    def script(self) -> bytes:
        return ("const TR = " + json.dumps({"locale": self.locale, "text": self.text}, ensure_ascii=False) + ";\n").encode()

    def _tr(self, s: str) -> str:
        if s in self.known:
            return self.known[s]
        if not CYRILLIC.search(s):
            return re.sub(r"(?<=\d),(?=\d)", ".", s)              # a number written the Ukrainian way
        if m := re.fullmatch(r"([EW]\d{3}) (.+)", s):              # an alarm in the journal: its code and title
            return f"{m[1]} {self.tr(m[2])}"
        at = -1
        while (at := s.find(": ", at + 1)) > 0:                  # "name of a setting: value", also when the name has a comma or a colon
            if s[:at] in self.known:
                return f"{self.known[s[:at]]}: {self.tr(s[at + 2:])}"
        for start, rx, order, out in self.forms:
            if s.startswith(start) and (m := rx.fullmatch(s)):
                parts = {n: self.tr(x) for n, x in zip(order, m.groups())}
                return re.sub(r"\{(\d+)\}", lambda g: parts[int(g[1])], out)
        # several texts put together
        if s != s.strip():
            a = s.strip()
            return s.replace(a, self.tr(a), 1)
        for sep in (". ", "; ", ", ", " → ", ": "):
            if sep in s:
                a, b = s.split(sep, 1)
                return self.tr(a) + sep + self.tr(b)
        return self.tr(s[:-1]) + "." if s.endswith(".") else s


@lru_cache(maxsize=None)
def translation(code: str) -> Translation:
    return Translation(code)


def tr(s: str, lang: str | None = None) -> str:
    """A text of the code in another language. What is not known stays as it is."""
    lang = lang or CURRENT.get()
    return s if lang not in OTHERS or not CYRILLIC.search(s) else translation(lang).tr(s)


def localize(o):
    """The same for every text inside an answer of the API."""
    if CURRENT.get() == SOURCE:
        return o
    if isinstance(o, str):
        return tr(o)
    if isinstance(o, dict):
        return {k: x if k == "name_uk" else localize(x) for k, x in o.items()}
    if isinstance(o, (list, tuple)):
        return [localize(x) for x in o]
    return o


def script(lang: str) -> tuple[bytes, str]:
    """/lang.js and its ETag: the translations for the page, empty for Ukrainian."""
    body = b"const TR = {};\n" if lang == SOURCE else translation(lang).script
    return body, hashlib.sha256(body).hexdigest()[:16]


@lru_cache(maxsize=16)
def _page(path: Path, lang: str, changed: int) -> str:
    html = path.read_text(encoding="utf-8")
    if lang == SOURCE:
        return html
    text = translation(lang).text

    def put(m):
        a = " ".join(m[2].split())
        return m[1] + m[2].replace(m[2].strip(), text.get(a, a)) + m[3] if CYRILLIC.search(a) else m[0]
    html = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    html = re.sub(r"(>)([^<>]+)(<)", put, html)
    html = re.sub(r'((?:aria-label|title|placeholder|alt)=")([^"]+)(")', put, html)
    return html.replace('<html lang="uk">', f'<html lang="{lang}">')


def page(path: Path) -> str:
    """An HTML page in the language of the request."""
    return _page(path, CURRENT.get(), path.stat().st_mtime_ns)


def choose(chosen: str | None, preset: str, accept: str) -> str:
    """The language for a request: chosen on the page, else the one in config.json, else what the browser asks for."""
    for x in (chosen, preset):
        if x in LANGS:
            return x
    wanted = []
    for i, part in enumerate(accept.split(",")[:20]):
        name, _, q = part.partition(";")
        try:
            wanted.append((-float(q.strip().removeprefix("q=") or 1), i, name.strip().lower()[:2]))
        except ValueError:
            continue
    return next((x for *_, x in sorted(wanted) if x in LANGS), "en")
