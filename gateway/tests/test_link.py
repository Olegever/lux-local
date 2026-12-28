"""The link never holds two TCP connections to the dongle, also when the dongle goes silent."""
import asyncio
import contextlib
import io
import unittest

from fake_dongle import DONGLE, INVERTER, FakeDongle
from luxlocal.config import Config
from luxlocal.link import DongleLink


class SilentLine:
    """Sits before the fake dongle. A silenced connection stays open, but nothing passes: no answers, no TLS goodbye."""

    def __init__(self):
        self.count, self.open, self.most, self.silent = 0, set(), 0, set()

    async def start(self) -> int:
        self.dongle = FakeDongle()
        self.dongle_port = await self.dongle.start()
        self.server = await asyncio.start_server(self.client, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def client(self, reader, writer):
        self.count += 1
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


if __name__ == "__main__":
    unittest.main()
