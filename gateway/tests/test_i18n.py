"""No text may reach an English page in Ukrainian, and Ukrainian must stay exactly as it is in the code."""
import ast, asyncio, json, re, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aiohttp.test_utils import TestClient, TestServer

from luxlocal import codes, config, demo, i18n
from luxlocal.auth import DemoAuth
from luxlocal.config import Config
from luxlocal.gateway import Gateway
from luxlocal.notify import Notifier
from luxlocal.regmap import default_map
from luxlocal.server import make_app
from luxlocal.store import Store

UK = i18n.CYRILLIC
WEB = ROOT / "web"
PAGES = ("index.html", "login.html", "setup.html", "raw.html")
SCRIPTS = ("app.js", "login.js", "setup.js", "raw.js")
# compared with what a person typed, never shown
NOT_SHOWN = {"пароль", "йцукен"}


def python_texts():
    """Every Ukrainian text in the Python code; the parts of an f-string become 7."""
    for path in sorted((ROOT / "luxlocal").glob("*.py")):
        if path.name == "codes.py":
            continue                                   # whole sentences are put together there, see test_codes
        tree = ast.parse(path.read_text(encoding="utf-8"))
        inside = {id(x) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for x in n.values}
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and isinstance(n.body[0], ast.Expr)}
        for n in ast.walk(tree):
            if isinstance(n, ast.JoinedStr):
                text = "".join(x.value if isinstance(x, ast.Constant) else "7" for x in n.values)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in inside | docs:
                text = n.value
            else:
                continue
            if UK.search(text) and text not in NOT_SHOWN and path.name != "i18n.py":
                yield path.name, n.lineno, text


def script_texts(js: str) -> tuple[set[str], str]:
    """Keys of T("...") and T`...`, and the script without them, comments and regular expressions."""
    keys, rest, i = set(), [], 0
    stack = []                                         # of open templates: [key so far, number of parts, is it T`, depth of braces]
    word = ""
    while i < len(js):
        c, tagged = js[i], word == "T"
        if js.startswith("//", i) and not js[i - 1:i] == ":":
            i = js.find("\n", i) if "\n" in js[i:] else len(js)
        elif c in "\"'" or (c == "/" and re.search(r"[(,=:?&|!]\s*$", js[max(0, i - 6):i])):
            j, cls = i + 1, False
            while js[j] != c or cls:
                cls = c == "/" and (js[j] == "[" or (cls and js[j] != "]"))
                j += 2 if js[j] == "\\" else 1
            if c != "/":
                text = json.loads(js[i:j + 1]) if c == '"' else js[i + 1:j]
                called = re.search(r"\bT\($", js[max(0, i - 4):i])
                keys.add(text) if called else rest.append(text)
            i, word = j + 1, ""
        elif c == "`" or (c == "}" and stack and stack[-1][3] == 0):
            if c == "`":
                stack.append(["", 0, tagged, 0])
            t, j = stack[-1], i + 1
            while js[j] != "`" and not js.startswith("${", j):
                j += 2 if js[j] == "\\" else 1
            t[0] += js[i + 1:j].replace("\\n", "\n")
            if js[j] == "`":
                stack.pop()
                keys.add(t[0]) if t[2] else rest.append(t[0])
                i = j + 1
            else:
                t[0] += f"{{{t[1]}}}"
                t[1] += 1
                i = j + 2
            word = ""
        else:
            if stack and c in "{}":
                stack[-1][3] += 1 if c == "{" else -1
            word = word + c if c.isalnum() or c in "_$" else ""
            i += 1
    return keys, rest


class Complete(unittest.TestCase):
    """Fails when a new text has no translation: add it to web/lang/en.json."""

    def setUp(self):
        self.en = i18n.translation("en")

    def test_python(self):
        missing = [x for x in python_texts() if UK.search(i18n.tr(x[2], "en"))]
        self.assertEqual(missing, [])
        self.assertGreater(len(list(python_texts())), 150)

    def test_codes_and_map(self):
        m = default_map()
        texts = [t for c in codes.catalogue() + [codes.info("fault", 30), codes.info("warning", 40)] for t in (c["title"], c["meaning"], c["action"])]
        texts += [f"{f.name_uk}: 7 → 8" for f in m.fields] + [str(v) for f in m.fields for v in f.enum.values()]
        self.assertEqual([t for t in texts if UK.search(i18n.tr(t, "en"))], [])

    def test_scripts(self):
        for name in SCRIPTS:
            keys, rest = script_texts((WEB / name).read_text(encoding="utf-8"))
            self.assertGreater(len(keys), 5, name)
            self.assertEqual([k for k in keys if UK.search(k) and k not in self.en.text], [], name)
            presets = {"Потужність", "Фази мережі", "Частота", "Заряд батареї", "Струм батареї", "Комірки", "Температури", "Вихід EPS"}
            loose = [t for t in rest if UK.search(t) and t not in presets and not t.endswith(" по фазах")]     # keys of PRESETS, translated when shown
            self.assertEqual(loose, [], name)

    def test_pages(self):
        for name in PAGES:
            mark = i18n.CURRENT.set("en")
            try:
                html = i18n.page(WEB / name)
            finally:
                i18n.CURRENT.reset(mark)
            self.assertEqual([x for x in html.split("\n") if UK.search(x)], [], name)
            self.assertIn('<html lang="en">', html)
            self.assertEqual(i18n.page(WEB / name), (WEB / name).read_text(encoding="utf-8"))     # Ukrainian: as it is

    def test_the_parts_fit(self):
        for table in (self.en.text, json.loads((i18n.DIR / "en.json").read_text(encoding="utf-8"))["gateway"]):
            for uk, en in table.items():
                parts = lambda s: sorted(re.findall(r"\{\d+\}", s))
                self.assertEqual(parts(uk), parts(en), uk)
                self.assertFalse(UK.search(en), en)

    def test_nothing_left_over(self):
        used = set().union(*(script_texts((WEB / n).read_text(encoding="utf-8"))[0] for n in SCRIPTS))
        html = " ".join(" ".join((WEB / n).read_text(encoding="utf-8").split()) for n in PAGES)
        presets = (WEB / "app.js").read_text(encoding="utf-8")
        self.assertEqual([k for k in self.en.text if k not in used and k not in html and f'"{k}"' not in presets], [])


class Words(unittest.TestCase):
    def test_put_together(self):
        for uk, en in {
            "Фаза S: низька напруга 194.3 В": "Phase S: low voltage 194.3 V",
            "Не було 1 год 2 хв. Батарея 54 %.": "It was down for 1 h 2 min. Battery 54 %.",
            "Батарея 54 %, при 1,2 кВт вистачить приблизно на 19 год.": "Battery 54 %, will last about 19 h at 1.2 kW.",
            "Порада на ніч: заряджати від мережі до 60 % (сонце дасть близько 2,1 кВт·год, імовірно від 1,2 до 4; усе вміститься)":
                "Advice for the night: charge from the grid to 60 % (solar will give about 2.1 kWh, likely from 1.2 to 4; all of it will fit)",
            "Записано з застосунку: Заряд від мережі, вікно 1, кінець: 05:00 → 07:00 (перевірено зчитуванням)":
                "Written from the app: AC charge window 1 end: 05:00 → 07:00 (checked by reading back)",
            "W017 Напруга мережі поза допуском": "W017 Grid voltage out of range",
            "Режим: очікування → резерв від батареї": "Mode: standby → backup from battery",
            "Зовсім незнайомий текст": "Зовсім незнайомий текст",
        }.items():
            self.assertEqual(i18n.tr(uk, "en"), en)
            self.assertEqual(i18n.tr(uk, "uk"), uk)

    def test_choice(self):
        for args, lang in {(None, "", "uk-UA,uk;q=0.9,en;q=0.8"): "uk", (None, "", "de-DE,de;q=0.9"): "en", (None, "", ""): "en",
                           (None, "", "de, en;q=0.5, uk;q=0.7"): "uk", (None, "uk", "en-US"): "uk", ("en", "uk", "uk"): "en",
                           ("xx", "yy", "uk;q=oops, en"): "en"}.items():
            self.assertEqual(i18n.choose(*args), lang, args)

    def test_a_gateway_from_before_stays_ukrainian(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            self.assertEqual(config.load(p).language, "")
            p.write_text('{"dongle_serial": "XX00000000"}', encoding="utf-8")
            self.assertEqual(config.load(p).language, "uk")
            p.write_text('{"dongle_serial": "XX00000000", "language": "en"}', encoding="utf-8")
            self.assertEqual(config.load(p).language, "en")


class Served(unittest.TestCase):
    def test_each_browser_has_its_language(self):
        async def go(d):
            cfg = demo.configure(Config(db_path=str(Path(d) / "t.db")))
            store = Store(cfg.db_path)
            gw = Gateway(cfg, demo.DemoLink(demo.DemoInverter(time.time())), store)
            gw.notifier = Notifier(Path(d) / "n.json", Path(d) / "p.json", enabled=False)
            store.add_event(time.time(), "grid", "grid_lost", "Мережа зникла на всіх фазах")
            async with TestClient(TestServer(make_app(gw, lambda: Store(cfg.db_path, readonly=True), DemoAuth()))) as c:
                async def get(path, accept, **h):
                    r = await c.get(path, headers={"Accept-Language": accept, **h})
                    return r, await r.text()
                for accept, lang, text in (("uk", "uk", "Мережа зникла на всіх фазах"), ("en", "en", "Grid went down on all phases")):
                    self.assertIn(f'<html lang="{lang}">', (await get("/login", accept))[1])
                    self.assertEqual(json.loads((await get("/api/events", accept))[1])[0]["text"], text)
                    self.assertEqual(json.loads((await get("/static/manifest.json", accept))[1])["lang"], lang)
                for path in ("/api/control", "/api/codes", "/api/state", "/api/notify"):
                    body = json.loads((await get(path, "en"))[1])
                    self.assertFalse(UK.search(json.dumps(body, ensure_ascii=False)), path)
                r, body = await get("/lang.js", "en")
                self.assertIn("Grid", body)
                self.assertEqual((await get("/lang.js", "en", **{"If-None-Match": r.headers["ETag"]}))[0].status, 304)
                self.assertEqual((await get("/lang.js", "uk"))[1], "const TR = {};\n")
                # the choice on the page is stronger than the browser's language
                mine = {"X-Lux-Page": "1"}
                self.assertEqual((await c.post("/api/lang", json={"lang": "de"}, headers=mine)).status, 400)
                self.assertEqual((await c.post("/api/lang", json={"lang": "en"})).status, 403)
                self.assertEqual((await c.post("/api/lang", json={"lang": "en"}, headers=mine)).status, 200)
                self.assertIn('<html lang="en">', (await get("/login", "uk"))[1])
            store.db.close()
        with tempfile.TemporaryDirectory() as d:
            asyncio.run(go(d))


if __name__ == "__main__":
    unittest.main()
