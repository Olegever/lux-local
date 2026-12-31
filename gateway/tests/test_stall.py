"""The gateway tells its own pauses from a silent dongle."""
import asyncio
import time
import unittest

from luxlocal.stall import StallWatch


class StallTest(unittest.TestCase):
    def test_held_loop_is_reported_with_the_place(self):
        async def go():
            task = asyncio.create_task(StallWatch(step=0.05, limit=0.3).run())
            await asyncio.sleep(0.2)
            time.sleep(0.8)                               # what a slow disk or a long count does to the loop
            await asyncio.sleep(0.3)
            task.cancel()
        with self.assertLogs("luxlocal.stall", "WARNING") as logs:
            asyncio.run(go())
        self.assertEqual(len(logs.output), 1)
        self.assertIn("only its main loop", logs.output[0])
        self.assertIn("test_stall.py", logs.output[0])

    def test_quiet_while_the_loop_runs(self):
        async def go():
            task = asyncio.create_task(StallWatch(step=0.05, limit=1.0).run())
            await asyncio.sleep(0.5)
            task.cancel()
        with self.assertNoLogs("luxlocal.stall", "WARNING"):
            asyncio.run(go())

    def test_frozen_program_is_told_apart(self):
        with self.assertLogs("luxlocal.stall", "WARNING") as logs:
            StallWatch()._report(12.0, 11.5, 0.1, None)
        self.assertIn("whole program", logs.output[0])


if __name__ == "__main__":
    unittest.main()
