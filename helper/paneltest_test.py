import tempfile
import unittest

from . import displayinfo, jobs, paneltest


class FakePanel:
    def __init__(self, env, v):
        self.env, self.v = env, v
        self.shown = None

    def scale(self):
        return 1.25

    def show(self, im):
        self.shown = im.size
        self.env.events.append(("show", self.v["n"], im.size))

    def pump(self, secs):
        self.env.t += secs

    def proof(self, im):
        if self.v["n"] == 3:
            raise OSError("BitBlt 5")
        return {"match": 0.97, "dark": 0.0, "rect": (10, 20, 10 + im.size[0], 20 + im.size[1]), "excluded": 0.02}

    def close(self):
        self.env.events.append(("close", self.v["n"]))


class FakeEnv:
    def __init__(self, front_after=0.0, game=True, broken=()):
        self.t, self.front_after, self.has_game, self.broken = 0.0, front_after, game, broken
        self.events = []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def game(self):
        if not self.has_game:
            return None, None
        return 1, {"rect": (0, 0, 2560, 1440), "mode": "borderless fullscreen", "minimized": False,
                   "mon": {"name": "\\\\.\\DISPLAY2", "scale": 125, "rect": (0, 0, 2560, 1440), "primary": True}}

    def front(self, g):
        return bool(g) and self.t >= self.front_after

    def panel(self, v):
        if v["n"] in self.broken:
            raise OSError("this Windows cannot keep the panel out of screen captures")
        p = FakePanel(self, v)

        def look():
            return {"visible": True, "topmost": True, "above_game": True, "cloaked": False, "rect": (10, 20, 460, 270),
                    "panel_mon": {"name": "\\\\.\\DISPLAY2", "rect": (0, 0, 2560, 1440), "scale": 125},
                    "game": {"rect": (0, 0, 2560, 1440), "mon": {"name": "\\\\.\\DISPLAY2"}, "front": True},
                    "covered_by": []}
        return p, look


class PanelTestTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.job = jobs.Job("paneltest", {}, self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def run_test(self, env):
        paneltest.run(self.job, env=env, clock=env.clock, sleep=env.sleep)
        return self.job.result["panel_test"]

    def test_every_number_in_turn_then_closed(self):
        env = FakeEnv()
        out = self.run_test(env)
        self.assertEqual([r["n"] for r in out["variants"]], [1, 2, 3, 4, 5, 6])
        shows = [e for e in env.events if e[0] == "show"]
        self.assertEqual([e[1] for e in shows], [1, 2, 3, 4, 5, 6])
        self.assertEqual(shows[0][2], (450, 250))   # 360 x 200 at 125 %
        self.assertEqual([e[1] for e in env.events if e[0] == "close"], [1, 2, 3, 4, 5, 6])
        self.assertTrue(out["game_front"])
        self.assertEqual(out["game"]["monitor_scale"], 125)
        self.assertEqual(out["variants"][0]["judge"], "on the screen")
        self.assertEqual(out["variants"][0]["proof"]["match"], 0.97)
        self.assertIn("BitBlt", out["variants"][2]["proof"]["error"])   # a proof that fails is said, the test goes on
        self.assertTrue(all(s["ok"] for s in self.job.steps))
        self.assertGreaterEqual(env.t, 6 * paneltest.SHOW_SECS)

    def test_waits_for_the_game_in_front(self):
        env = FakeEnv(front_after=3.0)
        out = self.run_test(env)
        self.assertTrue(out["game_front"])
        self.assertEqual(env.events[0][0], "show")
        self.assertIn("in front", self.job.steps[0]["detail"])

    def test_game_never_in_front_still_runs(self):
        env = FakeEnv(front_after=1e9)
        out = self.run_test(env)
        self.assertFalse(out["game_front"])
        self.assertIn("not in front", self.job.steps[0]["detail"])
        self.assertEqual(len(out["variants"]), 6)

    def test_no_game(self):
        out = self.run_test(FakeEnv(game=False))
        self.assertIsNone(out["game"])
        self.assertIn("not running", self.job.steps[0]["detail"])

    def test_a_window_that_cannot_be_made_is_said(self):
        out = self.run_test(FakeEnv(broken=(2,)))
        self.assertIn("cannot keep", out["variants"][1]["error"])
        self.assertEqual(len(out["variants"]), 6)

    def test_answer_kept_in_the_record(self):
        self.run_test(FakeEnv())
        rec = paneltest.answer(self.job, [2, 3, 3, 9, "1", True])
        self.assertEqual(rec["saw"], [2, 3])
        self.assertEqual(self.job.result["panel_test"]["answer"]["saw"], [2, 3])
        self.assertIn("left out of screen captures", self.job.log_lines[-1])
        none = paneltest.answer(self.job, [], none=True)
        self.assertTrue(none["none"])

    def test_verdicts(self):
        self.assertEqual(paneltest.verdict([1, 2]), "the panel reaches the screen")
        self.assertIn("nothing", paneltest.verdict([]))
        self.assertIn("placement", paneltest.verdict([5]))

    def test_picture(self):
        im = paneltest.picture(3, 6, 1.0)
        self.assertEqual(im.size, (360, 200))
        self.assertEqual(im.getpixel((0, 0))[3], 0)   # see-through corner
        self.assertEqual(im.getpixel((180, 100))[3] > 200, True)


class DisplayInfoTests(unittest.TestCase):
    def test_connection_names(self):
        self.assertEqual(displayinfo.tech_name(5), "HDMI")
        self.assertTrue(displayinfo.is_indirect(16))
        self.assertTrue(displayinfo.is_indirect(15))
        self.assertFalse(displayinfo.is_indirect(10))
        self.assertEqual(displayinfo.tech_name(0x80000000), "built-in")
        self.assertEqual(displayinfo.tech_name(-1), "other")
        self.assertIn("unknown", displayinfo.tech_name(99))

    def test_lines(self):
        rep = {"displays": [{"gdi": "\\\\.\\DISPLAY1", "monitor": "LG", "connection": "HDMI", "hz": 120.0, "hdr": "off",
                             "adapter": "NVIDIA"}], "adapters": ["NVIDIA", "Intel"], "windows": 26100}
        ls = displayinfo.lines(rep)
        self.assertIn("HDMI, 120.0 Hz", ls[0])
        self.assertIn("26100", ls[-1])
        self.assertIn("unknown", displayinfo.lines({"error": "x"})[0])

    def test_report_off_windows(self):
        import sys
        if sys.platform != "win32":
            self.assertEqual(displayinfo.report(), {"error": "not Windows"})


if __name__ == "__main__":
    unittest.main()
