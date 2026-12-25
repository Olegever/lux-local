"""The gateway as the packages run it: data apart from the code, a clean stop that frees the dongle's only slot."""
import asyncio
import json
import os
import signal
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_dongle import DONGLE, INVERTER, FakeDongle

GATEWAY = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Installed(unittest.IsolatedAsyncioTestCase):
    async def test_home_folder_and_clean_stop(self):
        dongle = FakeDongle()
        port = await dongle.start()
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / "config.json").write_text(json.dumps({
                "dongle_host": "127.0.0.1", "dongle_port": port, "dongle_serial": DONGLE, "inverter_serial": INVERTER,
                "http_port": free_port()}), encoding="utf-8")
            p = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "luxlocal", cwd=GATEWAY, env={**os.environ, "LUXLOCAL_HOME": str(home)},
                stderr=asyncio.subprocess.DEVNULL)
            try:
                async with asyncio.timeout(40):
                    while dongle.reads < 3:
                        self.assertIsNone(p.returncode, "the gateway exited")
                        await asyncio.sleep(0.1)
                    if sys.platform == "win32":
                        (home / "data" / "stop.request").touch()
                    else:
                        p.send_signal(signal.SIGTERM)
                    self.assertEqual(await p.wait(), 0)
            finally:
                if p.returncode is None:
                    p.kill()
                    await p.wait()
            log = (home / "data" / "luxlocal.log").read_text(encoding="utf-8")
            self.assertIn("dongle link closed", log)
            self.assertTrue((home / "data" / "luxlocal.db").exists())
        self.assertEqual(dongle.log[-2:], ["open", "closed"])
        dongle.server.close()


if __name__ == "__main__":
    unittest.main()
