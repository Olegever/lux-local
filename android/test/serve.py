"""A gateway for the test of the app: invented data, a real password, https with its own certificate, as in a home network.

    python android/test/serve.py FOLDER PASSWORD      # keys and data go to FOLDER; prints the key's fingerprint
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gateway"))

from aiohttp import web  # noqa: E402

from luxlocal import config, demo  # noqa: E402
from luxlocal.__main__ import demo_store  # noqa: E402
from luxlocal.auth import Auth  # noqa: E402
from luxlocal.gateway import Gateway  # noqa: E402
from luxlocal.lan import LanSite  # noqa: E402
from luxlocal.notify import Notifier  # noqa: E402
from luxlocal.server import make_app  # noqa: E402
from luxlocal.store import Store  # noqa: E402


async def main(folder: Path, password: str):
    folder.mkdir(parents=True, exist_ok=True)
    cfg = config.load(folder / "no-config.json")
    demo.configure(cfg)
    cfg.db_path = str(folder / "demo.db")
    store, link = demo_store(cfg)
    gw = Gateway(cfg, link, store)
    gw.notifier = Notifier(folder / "notify.json", folder / "push.json", enabled=False)
    auth = Auth(folder / "auth.json", code_file=None)
    if not auth.configured:
        await auth.setup(password, "local")
    runner = web.AppRunner(make_app(gw, lambda: Store(cfg.db_path, readonly=True), auth, None), shutdown_timeout=1)
    await runner.setup()
    site = LanSite(48891, folder / "keys")
    site.runner = runner
    if not await site.start():
        sys.exit(site.error)
    print(site.fingerprint, flush=True)
    await gw.run()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve(), sys.argv[2]))
