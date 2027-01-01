"""The link never holds two TCP connections to the dongle, also when the dongle goes silent."""
import asyncio
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from fake_dongle import DONGLE, INVERTER, FakeDongle
from luxlocal.config import Config
from luxlocal.gateway import HUNG_AFTER, Gateway
from luxlocal.link import DongleLink
from luxlocal.notify import Notifier
from luxlocal.store import Store


class SilentLine:
    """Sits before the fake dongle. A silenced connection stays open, but nothing passes: no answers, no TLS goodbye."""

    def __init__(self):
        self.count, self.open, self.most, self.silent, self.writers = 0, set(), 0, set(), []

    async def start(self) -> int:
        self.dongle = FakeDongle()
        self.dongle_port = await self.dongle.start()
        self.server = await asyncio.start_server(self.client, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def client(self, reader, writer):
        self.count += 1
        self.writers.append(writer)
        n = self.count
        self.open.add(n)
        self.most = max(self.most, len(self.open))
        back, forth = await asyncio.open_connection("127.0.0.1", self.dongle_port)
        down = asyncio.create_task(self.pump(n, back, writer))
        await self.pump(n, reader, forth)
        self.open.discard(n)                              # the gateway closed its side
        forth.close()
        await down
        writer.close()

    async def pump(self, n, reader, writer):
        with contextlib.suppress(OSError):
            while data := await reader.read(4096):
                if n not in self.silent:
                    writer.write(data)


class OneSessionTest(unittest.TestCase):
    def run_with(self, body):
        async def go():
            line = SilentLine()
            cfg = Config(dongle_host="127.0.0.1", dongle_port=await line.start(), dongle_serial=DONGLE,
                         inverter_serial=INVERTER, io_timeout=1.5)
            link = DongleLink(cfg)
            try:
                await link.connect()
                await body(line, link)
            finally:
                await link.close()
                line.server.close()
                line.dongle.server.close()
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(go())

    def test_silent_dongle_is_hung_up_before_the_next_call(self):
        async def body(line, link):
            line.silent.add(1)
            with self.assertRaises(Exception):
                await link.read("input", 0, 40)
            await link.close()
            await asyncio.sleep(0.2)
            self.assertEqual(line.open, set())            # without the fix it stays open for 30 s
            await link.connect()
            self.assertEqual(await link.read("input", 0, 3), [0, 0, 0])
            self.assertEqual(line.most, 1)
        self.run_with(body)

    def test_library_reconnect_drops_the_old_connection(self):
        async def body(line, link):
            line.silent.add(1)
            channel = link.dev.channel
            async with channel.connect_lock:              # what the library does after a broken frame
                await link.dev._dial(channel)
            self.assertEqual((line.count, line.most), (2, 1))
            self.assertEqual(await link.read("input", 0, 3), [0, 0, 0])
        self.run_with(body)

    def test_healthy_close_leaves_nothing_open(self):
        async def body(line, link):
            await link.close()
            await asyncio.sleep(0.2)
            self.assertEqual((line.open, line.dongle.busy), (set(), False))
        self.run_with(body)

    def test_late_answer_keeps_the_connection(self):
        async def body(line, link):
            async def late():
                await asyncio.sleep(2)                    # more than io_timeout, less than the patience
                return [7]
            self.assertEqual(await link._answer(late()), [7])
            link.hurry.set()                              # the gateway stops: no long wait
            with self.assertRaises(TimeoutError):
                await link._answer(asyncio.sleep(60))
            self.assertTrue(link.connected)
        self.run_with(body)

    def test_library_does_not_dial_again_by_itself(self):
        async def body(line, link):
            for w in line.writers:
                w.transport.abort()
            await asyncio.sleep(0.1)
            with self.assertRaises(Exception):
                await link.read("input", 0, 3)
            await asyncio.sleep(1)
            self.assertEqual(line.count, 1)
        self.run_with(body)


class HungDongleTest(unittest.TestCase):
    def dial(self, client, times=3):
        async def go():
            server = await asyncio.start_server(client, "127.0.0.1", 0)
            link = DongleLink(Config(dongle_host="127.0.0.1", dongle_port=server.sockets[0].getsockname()[1],
                                     dongle_serial=DONGLE, inverter_serial=INVERTER, io_timeout=0.3))
            for _ in range(times):
                with self.assertRaises(Exception):
                    await link.connect()
            server.close()
            return link.closed
        return asyncio.run(go())

    def test_closing_every_connection_is_counted(self):
        async def close(reader, writer):
            await reader.read(1)
            writer.close()
        self.assertEqual(self.dial(close), 3)

    def test_silence_is_not_a_hang(self):
        async def silent(reader, writer):
            await reader.read()
            writer.close()
        self.assertEqual(self.dial(silent, 1), 0)

    def test_gateway_tells_what_to_do(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "t.db")
            gw = Gateway(Config(inverter_serial=INVERTER), DongleLink(Config()), store)
            gw.owner = INVERTER
            gw.link.closed = HUNG_AFTER - 1
            gw._watch_hang()
            self.assertNotIn("hung", gw.status)
            gw.link.closed = HUNG_AFTER
            gw._watch_hang()
            gw._watch_hang()
            self.assertEqual([e["code"] for e in store.events(0, 9e9)], ["dongle_hung"])
            n, sent = Notifier(Path(d) / "n.json", Path(d) / "p.json"), []
            n.push = lambda m, t: sent.append(m.title)
            for t, last, hung in ((100, 50, True), (900, 50, True), (1000, 999, False)):
                n.check_link(last, 0, t, hung)
            self.assertEqual(sent, ["Донгл завис", "Зв'язок з інвертором відновлено"])
            store.db.close()


if __name__ == "__main__":
    unittest.main()
