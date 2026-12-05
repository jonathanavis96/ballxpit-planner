"""The replay check's tools in the helper .exe (`python3 -m unittest helper.replay_frozen_test`): PyInstaller unpacks
data/ into sys._MEIPASS and runs trace_check / rng_trace from its archive, so their ROOT must be sys._MEIPASS, not two
folders above their own file (v0.2.51, job 20261205-221605: "No such file ... Temp\\data\\buildings.json")."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from .config import ROOT

PROBE = r"""
import os, sys
sys.frozen = True
sys._MEIPASS = sys.argv[1]
sys.path.insert(0, sys.argv[2])   # the archive: the tools modules, nowhere near data/
sys.path.insert(1, sys.argv[3])   # the helper package (rng_trace imports helper.memtrace)
import trace_check, rng_trace
assert trace_check.ROOT == sys._MEIPASS, trace_check.ROOT
assert rng_trace.ROOT == sys._MEIPASS, rng_trace.ROOT
open(os.path.join(trace_check.ROOT, "data", "buildings.json")).close()
print("ok")
"""


class FrozenRoot(unittest.TestCase):
    def test_tools_read_data_from_meipass(self):
        with tempfile.TemporaryDirectory() as d:
            mei, pyz = os.path.join(d, "meipass"), os.path.join(d, "archive", "pyz")
            os.makedirs(os.path.join(mei, "data"))
            os.makedirs(pyz)
            shutil.copy(os.path.join(ROOT, "data", "buildings.json"), os.path.join(mei, "data"))
            for f in os.listdir(os.path.join(ROOT, "tools")):
                if f.endswith(".py"):
                    shutil.copy(os.path.join(ROOT, "tools", f), pyz)
            r = subprocess.run([sys.executable, "-I", "-c", PROBE, mei, pyz, ROOT], capture_output=True, text=True,
                               cwd=d, timeout=120)
            self.assertEqual(r.stdout.strip(), "ok", r.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
