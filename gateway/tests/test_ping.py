"""Pings during a silence of the dongle: when they run and what the log says."""
import asyncio
import time
import types
import unittest

from luxlocal import ping as ping_module
from luxlocal.ping import PingWatch, answer_ms


def gateway(link="online", asked=None):
    return types.SimpleNamespace(cfg=types.SimpleNamespace(dongle_host="192.168.1.50"), status={"link": link},
                                 link=types.SimpleNamespace(asked=asked))


class PingTest(unittest.TestCase):
    def watch(self, gw, results):
        self.asked, left = [], iter(results)

        async def fake(host):
            self.asked.append(host)
            return next(left)
        return PingWatch(gw, fake)

    def ticks(self, w, n=1):
        async def go():
            for _ in range(n):
                await w.tick()
        asyncio.run(go())

    def test_output_of_ping(self):
        for out, ms in ((b"Reply from 192.168.1.50: bytes=32 time=7ms TTL=255", 7), (b"Reply from 192.168.1.50: bytes=32 time<1ms TTL=64", 1),
                        ("Відповідь від 192.168.1.50: число байт=32 час=12мс TTL=255".encode("cp866", "replace"), 12),
                        (b"64 bytes from 192.168.1.50: icmp_seq=1 ttl=64 time=3.25 ms", 3.25),
                        (b"Reply from 10.0.2.2: Destination host unreachable.", None), (b"Request timed out.", None), (b"", None)):
            self.assertEqual(answer_ms(out), ms, out)

    def test_loss_is_pinged_and_reported_once(self):
        gw = gateway()
        w = self.watch(gw, [5, None, 9, None, 6])
        self.ticks(w)                                     # calm: one for comparison
        gw.link.asked = time.monotonic() - 2              # the read is late: ping before it is given up
        self.ticks(w)
        gw.link.asked, gw.status["link"] = None, "error"
        self.ticks(w)
        gw.status["link"] = "connecting"
        self.ticks(w)
        gw.status["link"] = "online"
        with self.assertLogs("luxlocal.ping", "INFO") as logs:
            self.ticks(w, 3)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("1 of 3 answered, 9-9 ms; before the loss: 1 of 1 answered, 5-5 ms", logs.output[0])

    def test_late_answer_without_a_loss_is_not_reported(self):
        gw = gateway(asked=time.monotonic() - 2)
        w = self.watch(gw, [5, 5])
        self.ticks(w)
        gw.link.asked = None
        with self.assertNoLogs("luxlocal.ping", "INFO"):
            self.ticks(w)

    def test_calm_and_long_loss_are_pinged_rarely(self):
        gw = gateway()
        w = self.watch(gw, [5] * 100)
        self.ticks(w, 20)
        self.assertEqual(len(self.asked), 1)
        gw.status["link"] = "error"
        with self.assertLogs("luxlocal.ping", "INFO") as logs:
            self.ticks(w, 200)
        self.assertEqual((len(self.asked), len(logs.output)), (1 + ping_module.BATCH, 1))

    def test_no_ping_on_this_computer(self):
        async def missing(host):
            raise FileNotFoundError("ping")
        with self.assertLogs("luxlocal.ping", "INFO"):
            asyncio.run(asyncio.wait_for(PingWatch(gateway(), missing).run(), 5))


if __name__ == "__main__":
    unittest.main()
