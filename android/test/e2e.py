"""The app on an emulator against the test gateway. Native screens are read with uiautomator, the page over the
WebView's debugging socket. Needs a debuggable build (DEBUG=1 android/build.sh), adb, and gateway/requirements.txt.

    python android/test/e2e.py
"""
import asyncio
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import aiohttp

HERE = Path(__file__).resolve().parent
PACKAGE = "app.luxlocal"
ADDRESS = "10.0.2.2:48891"          # the computer, seen from the emulator
PASSWORD = "correct horse battery staple 27"
SHOTS = HERE.parent / "build" / "shots"


def adb(*args, check=True) -> str:
    r = subprocess.run(["adb", *args], capture_output=True, text=True, errors="replace")
    if check and r.returncode:
        raise RuntimeError(f"adb {' '.join(args)}: {r.stderr or r.stdout}")
    return r.stdout


def shell(cmd: str, check=True) -> str:
    return adb("shell", cmd, check=check)


def screen() -> list[dict]:
    for _ in range(5):
        shell("uiautomator dump /sdcard/ui.xml", check=False)
        text = shell("cat /sdcard/ui.xml", check=False)
        try:
            return [n.attrib for n in ET.fromstring(text).iter("node")]
        except ET.ParseError:
            time.sleep(1)
    return []


def wait_node(test, what: str, seconds=60) -> dict:
    end, seen = time.time() + seconds, []
    while time.time() < end:
        seen = screen()
        for n in seen:
            if test(n):
                return n
        # a slow emulator may offer to close "System UI isn't responding": wait instead
        for n in seen:
            if n.get("resource-id") == "android:id/aerr_wait":
                tap(n)
        time.sleep(1)
    raise AssertionError(f"not on the screen: {what}; there is: {[n.get('text') for n in seen if n.get('text')]}")


def tap(node: dict):
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", node["bounds"]))
    shell(f"input tap {(x1 + x2) // 2} {(y1 + y2) // 2}")


def by_id(name):
    return lambda n: n.get("resource-id") == name


def text_has(part):
    return lambda n: part.lower() in n.get("text", "").lower()


def start():
    shell(f"am start -W -n {PACKAGE}/.MainActivity")


def stop():
    shell(f"am force-stop {PACKAGE}")


def shot(name: str):
    SHOTS.mkdir(parents=True, exist_ok=True)
    (SHOTS / f"{name}.png").write_bytes(subprocess.run(["adb", "exec-out", "screencap", "-p"], capture_output=True, check=True).stdout)


async def js(expression: str, seconds=60):
    """Waits until the expression gives something in the page of the app, and returns it."""
    end, last = time.time() + seconds, None
    while time.time() < end:
        try:
            pid = shell(f"pidof {PACKAGE}").strip()       # other apps have pages of their own
            adb("forward", "tcp:9222", f"localabstract:webview_devtools_remote_{pid}")
            async with aiohttp.ClientSession() as s:
                async with s.get("http://127.0.0.1:9222/json") as r:
                    pages = [p for p in await r.json(content_type=None) if p.get("type") == "page"]
                async with s.ws_connect(pages[0]["webSocketDebuggerUrl"], max_msg_size=0) as ws:
                    await ws.send_json({"id": 1, "method": "Runtime.evaluate", "params": {
                        "expression": expression, "returnByValue": True, "awaitPromise": True, "userGesture": True}})
                    while True:
                        m = await ws.receive_json(timeout=15)
                        if m.get("id") == 1:
                            break
            got = m.get("result", {})
            value = got.get("result", {}).get("value")
            if value:
                return value
            last = json.dumps(got.get("exceptionDetails", {}).get("exception", {}).get("description") or got or m)[:600]
        except Exception as e:      # the page is loading, or the app is just starting
            last = repr(e)
        await asyncio.sleep(1)
    raise AssertionError(f"the page never gave: {expression} (last: {last})")


class Gateway:
    def __init__(self, folder: Path):
        self.p = subprocess.Popen([sys.executable, str(HERE / "serve.py"), str(folder), PASSWORD],
                                  stdout=subprocess.PIPE, text=True)
        self.fingerprint = self.p.stdout.readline().strip()
        assert len(self.fingerprint) == 44, "the test gateway did not start"

    def close(self):
        self.p.kill()
        self.p.wait()


def done(what):
    print("OK  ", what, flush=True)


SIGNED_IN = "location.pathname === '/' && document.querySelector('#finding')?.textContent.length > 2 && document.querySelector('#finding').textContent"


async def main():
    tmp = Path(tempfile.mkdtemp())
    gw = Gateway(tmp / "a")
    try:
        shell("settings put global hide_error_dialogs 1")     # a slow emulator blames its own launcher
        shell("settings put secure immersive_mode_confirmations confirmed")   # "Viewing full screen", once per phone
        adb("install", "-r", str(HERE.parent / "build" / "lux-local.apk"))
        start()
        field = wait_node(by_id(f"{PACKAGE}:id/url"), "the address field")
        shot("1-address")
        for _ in range(3):              # a busy emulator can drop letters
            tap(field)
            shell("input keyevent 123 " + "67 " * 40)          # to the end, erase
            shell(f"input text '{ADDRESS}'")
            time.sleep(1)
            field = wait_node(by_id(f"{PACKAGE}:id/url"), "the address field")
            if field["text"] == ADDRESS:
                break
        assert field["text"] == ADDRESS, f"typed {field['text']!r}"
        shell("input keyevent 66")
        message = wait_node(by_id("android:id/message"), "the question about the key")["text"]
        assert gw.fingerprint in message, f"the app shows another fingerprint than the gateway: {message!r}"
        shot("2-trust")
        done("the fingerprint in the app is the one the gateway shows")
        tap(wait_node(by_id("android:id/button1"), "the button that trusts"))

        await js("location.pathname === '/login' && !document.querySelector('#form').hidden")
        await js(f"(document.querySelector('#pw').value = {json.dumps(PASSWORD)}, document.querySelector('#form').requestSubmit(), true)")
        done("signed in: " + await js(SIGNED_IN))
        assert await js("/ lux-local-app$/.test(navigator.userAgent)")
        await asyncio.sleep(4)
        shot("3-dashboard")

        await js("(location.hash = 'notify', true)")
        await js("document.querySelector('#nPhone')?.textContent.length > 20")
        stop()
        start()
        done("still signed in after the app was closed: " + await js(SIGNED_IN))

        shell("input keyevent 4")
        await asyncio.sleep(2)
        assert PACKAGE not in (re.search(r"topResumedActivity.*", shell("dumpsys activity activities")) or [""])[0], \
            "'back' on the first page did not leave the app"
        done("'back' leaves the app and does not show the sign-in form")

        start()
        await js(SIGNED_IN)
        await js("(location.hash = 'charts', true)")
        await asyncio.sleep(2)
        await js("(document.querySelector('#zFull').click(), true)")
        await js("document.fullscreenElement && innerWidth > innerHeight")
        await asyncio.sleep(2)
        shot("4-chart")
        done("the big chart fills the screen sideways")
        shell("input keyevent 4")
        await js("!document.fullscreenElement && innerHeight > innerWidth")
        done("'back' returns from the big chart")

        shell("rm -f /sdcard/Download/*", check=False)
        await js("(location.href = '/api/diagnostics?download', true)")
        tap(wait_node(lambda n: n.get("text", "").upper() == "SAVE", "the Save button of the system"))
        end, name, size = time.time() + 60, "", 0
        while time.time() < end and size <= 200:          # the system creates the file empty, the app fills it
            await asyncio.sleep(1)
            name = (shell("ls /sdcard/Download", check=False).strip().splitlines() or [""])[0]
            size = int(shell(f"stat -c %s '/sdcard/Download/{name}'", check=False).strip() or 0) if name else 0
        assert size > 200, f"the report was not saved: {name!r}, {size} bytes"
        done(f"a file downloads with the session and the pinned key: {name}")

        gw.close()
        stop()
        start()
        wait_node(by_id(f"{PACKAGE}:id/retry"), "the 'no answer' screen")
        shot("5-no-answer")
        done("says so when the gateway does not answer")

        gw = Gateway(tmp / "b")                 # the same address, another key
        stop()
        start()
        why = wait_node(lambda n: n.get("resource-id") == f"{PACKAGE}:id/why", "the warning")["text"]
        assert "not the one you confirmed" in why, why
        done("refuses a key that changed")
    except BaseException:
        import os, traceback
        if os.environ.get("GITHUB_ACTIONS"):      # readable on the run's page without opening the log
            print("::error title=app test::" + traceback.format_exc()[-3500:].replace("%", "%25").replace("\n", "%0A"))
        shot("failure")
        # the whole log: why the app went away stands a minute above the end, where the waiting for its page gave up
        log = adb("logcat", "-d", "AndroidRuntime:E", "chromium:W", "DEBUG:F", "ActivityManager:I", "lmkd:I", "*:S", check=False)
        print("\n".join([x for x in log.splitlines() if PACKAGE in x or re.search(r" (AndroidRuntime|chromium|DEBUG|lmkd) *:", x) or "WebView" in x][-80:]))
        raise
    finally:
        gw.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
