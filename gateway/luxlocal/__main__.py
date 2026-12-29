"""Run the gateway + web server.

    python -m luxlocal            # real dongle
    python -m luxlocal --demo     # an invented inverter: no dongle, no config.json, no password; http://127.0.0.1:48892
    python -m luxlocal --lan      # also open https for the home network, whatever config.json says (or LUXLOCAL_LAN=1)
    python -m luxlocal --sim      # replay history from data/lan.db (no dongle)
"""
import argparse
import asyncio
import logging
import os
import signal
import socket
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiohttp import web

from . import config, demo, i18n
from .auth import Auth, DemoAuth
from .gateway import Gateway
from .notify import Notifier
from .ping import PingWatch
from .lan import LanSite
from .link import DongleLink, ReplayLink
from .server import make_app
from .store import Store
from .wizard import Wizard


def setup_logging(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=[fh, sh])
    logging.getLogger("pylxpweb").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def keep_private(*folders: Path):
    """Passwords, keys, tokens and history are for this user only. Windows has no such bits: there the installer sets the rights."""
    if os.name != "posix":
        return
    os.umask(0o077)
    for d in folders:
        d.mkdir(parents=True, exist_ok=True)
        try:
            d.chmod(0o700)
        except OSError as e:                  # a mounted folder of another owner: the gateway can still work there
            print(f"{d.name} stays readable for others: {e}", file=sys.stderr)      # logging is not set up yet


DEMO_PORT = 48892                     # next to the real gateway, so both can run on one computer


def port_taken(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1" if host == "0.0.0.0" else "::1" if host == "::" else host, port)) == 0


def demo_store(cfg) -> tuple[Store, demo.DemoLink]:
    """A fresh database with a week of invented history, and the model that continues it."""
    for suffix in ("", "-wal", "-shm"):
        Path(cfg.db_path + suffix).unlink(missing_ok=True)
    store = Store(cfg.db_path)
    logging.info("demo: preparing %d days of invented history", demo.HISTORY_DAYS)
    return store, demo.DemoLink(demo.fill_history(store, cfg, time.time()))


def stop_file(db_path) -> Path:
    """A clean-stop request: create it to stop the gateway, the gateway closes the dongle link and exits.

    Killing the process can leave the dongle holding the dead session in its only
    slot; it then refuses every new connection until it is power-cycled. A file, not an HTTP call:
    the web server is reachable from the phone through Tailscale, the data folder only on this PC.
    """
    return Path(db_path).with_name("stop.request")


async def watch_stop(path: Path, gw, poll: float = 1.0):
    while True:
        await asyncio.sleep(poll)
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass
            logging.info("stop requested (%s): closing the dongle link and exiting", path.name)
            gw.stop()
            return


def refuse(e: Exception):
    """Does not start. The reason goes to the log: the scheduled task has no console to show it in."""
    logging.critical("not started: %s", e)
    sys.exit(1)


async def main(args):
    try:
        cfg = config.load()
    except (ValueError, OSError) as e:        # also broken JSON
        setup_logging(config.APP / "data" / "luxlocal.log")
        refuse(ValueError(f"config.json: {e}"))
    if args.sim:
        cfg.db_path = str(config.APP / "data" / "sim.db")
    if args.demo:
        demo.configure(cfg)
        cfg.db_path, cfg.http_port = str(config.APP / "data" / "demo" / "luxlocal.db"), DEMO_PORT
    if args.port:
        cfg.http_port = args.port
    if args.demo and port_taken(cfg.http_host, cfg.http_port):      # maybe another demo: its database must stay whole
        sys.exit(i18n.tr(f"Порт {cfg.http_port} уже зайнятий. Можливо, демо вже працює; інший порт задає --port.", cfg.language or "en"))
    keep_private(Path(cfg.db_path).parent, config.SECRETS)
    setup_logging(Path(cfg.db_path).with_name("luxlocal.log"))
    stop = stop_file(cfg.db_path)
    if stop.exists():                     # left over from a stop that found no gateway: must not stop this one
        stop.unlink()
        logging.info("old %s removed", stop.name)
    if args.demo:
        store, link = demo_store(cfg)
    else:
        store = Store(cfg.db_path)
        link = ReplayLink(cfg, config.APP / "data" / "lan.db", speed=args.speed) if args.sim else DongleLink(cfg)
    try:
        gw = Gateway(cfg, link, store)
    except ValueError as e:                   # the database of another inverter
        refuse(e)
    if sys.platform != "win32":           # docker stop, systemd: leave as cleanly as on Ctrl+C
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, gw.stop)
    # the simulator and the demo never message a phone and never touch the real keys
    sim = args.sim or args.demo
    data = Path(cfg.db_path).parent
    gw.notifier = Notifier(data / ("notify-sim.json" if sim else "notify.json"),
                           data / "push-sim.json" if sim else config.SECRETS / "push.json", enabled=not sim)
    auth = DemoAuth() if args.demo else Auth(data / "auth-sim.json" if args.sim else config.SECRETS / "auth.json", code_file=data / "setup.code")
    auth.drop_code()                      # a code is good for one run
    forced = args.lan or os.environ.get("LUXLOCAL_LAN", "").strip().lower() in ("1", "true", "yes", "on")
    site = LanSite(cfg.lan_port, config.SECRETS)
    wizard = None if sim else Wizard(gw, site, lan_forced=forced)
    gw.finder = wizard.follow if wizard else None      # the dongle may get another address from the router
    app = make_app(gw, lambda: Store(cfg.db_path, readonly=True), auth, wizard)
    runner = web.AppRunner(app, shutdown_timeout=5)    # live streams end on stop; this bounds anything else
    await runner.setup()
    await web.TCPSite(runner, cfg.http_host, cfg.http_port).start()
    logging.info("lux-local on http://%s:%d (%s)", cfg.http_host, cfg.http_port, "DEMO" if args.demo else "SIM" if args.sim else cfg.dongle_host)
    site.runner = runner
    if (forced or cfg.lan_enabled) and not sim and await site.start():
        auth.ensure_code()
    watcher = asyncio.create_task(watch_stop(stop, gw))
    link_watch = asyncio.create_task(gw.notifier.run(gw))
    pings = None if sim else asyncio.create_task(PingWatch(gw).run())
    try:
        await gw.run()
    finally:
        watcher.cancel()
        link_watch.cancel()
        if pings:
            pings.cancel()
        await gw.link.close()             # also on Ctrl+C in a console run; a no-op when already closed
        logging.info("dongle link closed")
        await gw.notifier.close()
        await runner.cleanup()
        logging.info("stopped")


if __name__ == "__main__":
    p = argparse.ArgumentParser(prog="luxlocal")
    kind = p.add_mutually_exclusive_group()
    kind.add_argument("--demo", action="store_true", help="an invented inverter with invented data")
    kind.add_argument("--sim", action="store_true", help="replay data/lan.db instead of the dongle")
    p.add_argument("--speed", type=float, default=1.0, help="replay speed factor")
    p.add_argument("--port", type=int)
    p.add_argument("--lan", action="store_true", help="open https for the home network")
    a = p.parse_args()
    try:
        asyncio.run(main(a))
    except KeyboardInterrupt:
        pass
