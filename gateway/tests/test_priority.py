"""A gateway started by Task Scheduler gets the normal priority."""
import subprocess
import sys
import unittest
from pathlib import Path

from luxlocal import priority

CODE = "from luxlocal import priority as p; print(p.normal(), p.normal())"


class PriorityTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_low_priority_is_raised_once(self):
        out = subprocess.run([sys.executable, "-c", CODE], cwd=Path(__file__).parents[1], capture_output=True, text=True,
                             creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        self.assertEqual(out.stdout.split(), ["True", "None"], out.stderr)

    @unittest.skipIf(sys.platform == "win32", "not on Windows")
    def test_other_systems_are_left_alone(self):
        self.assertIsNone(priority.normal())


if __name__ == "__main__":
    unittest.main()
