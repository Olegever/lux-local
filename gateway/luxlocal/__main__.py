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
import sqlite3
import sys
import time
from logging.handlers import MemoryHandler, RotatingFileHandler
from pathlib import Path

from aiohttp import web

from . import backup, config, demo, i18n, notify, priority
from .auth import Auth, DemoAuth
from .gateway import Gateway
from .notify import Notifier
from .ping import PingWatch
from .lan import LanSite
from .link import DongleLink, ReplayLink
from .server import make_app
from .stall import StallWatch
from .store import Store
from .wizard import Wizard


def setup_logging(path: Path):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    handlers, trouble = [sh], None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        handlers.insert(0, fh)
    except OSError as e:                      # a log that cannot be written is no reason not to run
        trouble = e
    logging.basicConfig(level=logging.INFO, handlers=handlers)
    if trouble:
        logging.error("no log file: %s", trouble)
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


def crashed(e: Exception):
    """An error nobody expected. Without this it would go to a console that a service does not have, and the log would stay empty."""
    if not logging.getLogger().handlers:
        setup_logging(config.APP / "data" / "luxlocal.log")
    logging.critical("stopped by an error: %s: %s", type(e).__name__, e, exc_info=e)
    sys.exit(1)


def tell_damage(gw, texts: list[str]):
    """Damaged files the start got over: the owner learns of them from the journal and the phone, not only from the log."""
    for text in texts:
        gw.journal(gw.store.clock.now(), "system", "damaged_file", text)
    if texts:
        gw.notifier.push(notify.Message("alarms", "Шлюз знайшов пошкоджений файл", ". ".join(texts) + ".", "damage"), time.time())


async def main(args):
    early = MemoryHandler(100, flushLevel=logging.CRITICAL + 1)      # config.json says where the log is, so what it has to say waits
    logging.getLogger("luxlocal").addHandler(early)
    try:
        cfg, note = config.load_or_recover()
    except (ValueError, OSError) as e:        # a wrong value, or no right to read it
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
    logging.getLogger("luxlocal").removeHandler(early)
    for record in early.buffer:
        logging.getLogger().handle(record)
    try:
        priority.normal()
    except Exception as e:                # only a wish: the gateway works without it too
        logging.warning("priority: %s: %s", type(e).__name__, e)
    # before anything is touched: another gateway may be running on the same files, with the dongle's only connection
    if port_taken(cfg.http_host, cfg.http_port):
        refuse(ValueError(f"port {cfg.http_port} is taken: another copy of the gateway or another program is using it"))
    stop = stop_file(cfg.db_path)
    if stop.exists():                     # left over from a stop that found no gateway: must not stop this one
        stop.unlink()
        logging.info("old %s removed", stop.name)
    notes = [note]
    if args.demo:
        store, link = demo_store(cfg)
    else:
        try:
            store, damaged = backup.open_store(cfg.db_path, restore=not args.sim)
        except (sqlite3.Error, OSError) as e:
            refuse(ValueError(f"database {Path(cfg.db_path).name}: {type(e).__name__}: {e}"))
        notes.append(damaged)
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
    if not args.demo:
        tell_damage(gw, [x for x in (*notes, *gw.notifier.damage) if x])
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
    stalls = asyncio.create_task(StallWatch().run())
    try:
        await gw.run()
    finally:
        stalls.cancel()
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
    except Exception as e:
        crashed(e)
