"""The panel at a fixed frame time (helper/overlay.py stays_up) and the harvest's countdown in real seconds
(helper/harvest.py _harvest_eta, Job.expect): a fake job at the Fast harvest's 1/25 s."""
import tempfile
import time
import types
import unittest
import unittest.mock

from . import fixeddt, overlay
from .jobs import Job


def _harvest():
    """helper.harvest (it needs NumPy, through tools/harvest_aim.py): imported only by the tests that use it, which are
    skipped on a plain Python (selftest's BarePythonRunner, publish/ci.yml)."""
    try:
        from . import harvest
    except ImportError as e:
        raise unittest.SkipTest(f"needs {e.name or e}")
    return harvest


class FixedFramePanelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.j = Job("harvest", jobs_dir=self.tmp.name)

    def panel(self):
        return overlay.Panel(types.SimpleNamespace(current=self.j)).state()

    def test_hidden_for_the_workers_without_a_fixed_frame_time(self):
        self.j.doing("launch")
        self.assertEqual(self.panel()["line"], "This panel hides while your workers run")
        self.j.doing("harvest")
        self.assertIsNone(self.panel())

    def test_stays_up_at_a_fixed_frame_time(self):
        self.j.fixed_choice = fixeddt.fast_choice()   # 1/25 s
        self.j.doing("launch")
        self.assertNotIn("hides", self.panel()["line"])
        self.j.doing("harvest")
        st = self.panel()
        self.assertIsNotNone(st, "the panel goes off for the Fast harvest's flight")
        self.assertEqual((st["step"], st["title"]), ("harvest", "Harvesting"))
        # the job does not wait for the panel to go off before the click either
        o = overlay.Overlay(types.SimpleNamespace(current=self.j), {}, backend=object())
        t0 = time.monotonic()
        o.begins("harvest")
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_countdown_in_real_seconds_at_1_25(self):
        """48 game seconds of flight at 1/25 s on a PC drawing 240 frames: 48 / (0.04 x 240) = 5 s, not the usual 25 s."""
        harvest = _harvest()
        self.j.fixed_choice = fixeddt.fast_choice()
        self.j.doing("harvest")
        with unittest.mock.patch("helper.framerate.held", return_value={"fps": 240.0, "n": 3}):
            ratio = harvest.harvest_ratio(self.j)
            self.assertAlmostEqual(ratio, fixeddt.fast_choice()["dt"] * 240, places=6)
            harvest._harvest_eta(None, self.j)                     # before the launch: a usual flight
            usual = next(e["secs"] for e in self.j.plan if e["id"] == "harvest")
            self.assertAlmostEqual(usual, (harvest.HARVEST_GAME_SECS + harvest.FLIGHT_TAIL_SECS) / ratio, delta=0.2)
            game = types.SimpleNamespace(host=object())
            with unittest.mock.patch("helper.memtrace.probe", return_value={"remaining_secs": 47.0}):
                harvest._harvest_eta(game, self.j)                 # after it: the game's own harvest clock
        left = self.j.now_json()["left"] - sum(e["secs"] for e in self.j.plan if e["id"] == "read")
        self.assertAlmostEqual(left, 48.0 / ratio, delta=1.0)
        self.assertEqual([e["from"] for e in self.j.result["harvest_eta"]], ["usual", "clock"])
        self.assertTrue(self.panel()["count"])

    def test_a_new_helper_with_nothing_measured_uses_the_monitors_rate(self):
        """4 Dec 18:16 (v0.2.30, a fresh .exe: no held or stored rate): the countdown ran at ratio 1.0, 26 s for a ~3 s
        Fast harvest. The monitor's refresh rate from the registry is the frames the PC draws; without it, 60."""
        harvest = _harvest()
        self.j.fixed_choice = fixeddt.fast_choice()
        box = {"s": {"vsync": 1, "native_num": 240, "native_den": 1}}
        done = types.SimpleNamespace(join=lambda *a: None)
        self.j.frame_settings = (done, box)
        with unittest.mock.patch("helper.framerate.held", return_value=None), \
                unittest.mock.patch("helper.framerate.load", return_value=None):
            self.assertAlmostEqual(harvest.harvest_ratio(self.j), fixeddt.fast_choice()["dt"] * 240, places=6)
            box["s"] = None
            self.assertAlmostEqual(harvest.harvest_ratio(self.j), fixeddt.fast_choice()["dt"] * 60, places=6)

    def test_no_fixed_frame_time_keeps_the_usual_seconds(self):
        harvest = _harvest()
        self.j.doing("harvest")
        harvest._harvest_eta(None, self.j)
        self.assertEqual(next(e["secs"] for e in self.j.plan if e["id"] == "harvest"), 25)
        self.assertNotIn("harvest_eta", self.j.result)


if __name__ == "__main__":
    unittest.main()
