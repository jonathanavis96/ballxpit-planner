"""overlaywatch: gaps where the panel should be up and is not; meant gaps apart (python3 -m unittest helper.overlaywatch_test)."""
import unittest

from . import overlaywatch


class FakeJob:
    def __init__(self):
        self.result, self.lines, self.saved = {}, [], 0

    def log(self, m):
        self.lines.append(m)

    def save(self):
        self.saved += 1


def run(seq, poll=0.25):
    """seq: [(should, step, why_off, look)] one per poll; returns (watch, job)."""
    job = FakeJob()
    t = [0.0]
    cur = [None]
    w = overlaywatch.Watch(job, lambda: cur[0][:3], look=lambda: cur[0][3], clock=lambda: t[0], poll=poll)
    for item in seq:
        cur[0] = item
        w.sample()
        t[0] += poll
    w.stop()
    return w, job


UP = {"windows": 1, "visible": True, "topmost": True, "above_game": True}
DOWN = {"windows": 1, "visible": False, "topmost": False, "above_game": None}
UNDER = {"windows": 1, "visible": True, "topmost": True, "above_game": False}


class WatchTests(unittest.TestCase):
    def test_always_up_is_never_gone(self):
        w, job = run([(True, "harvest", None, UP)] * 40)
        s = job.result["overlay_watch"]
        self.assertTrue(s["never_gone"])
        self.assertEqual((s["looks"], s["should"], s["up_when_should"]), (40, 40, 40))
        self.assertEqual(s["gaps"], [])

    def test_a_real_gap_is_logged(self):
        seq = [(True, "view", None, UP)] * 4 + [(True, "harvest", None, DOWN)] * 6 + [(True, "harvest", None, UP)] * 4
        w, job = run(seq)
        s = job.result["overlay_watch"]
        self.assertFalse(s["never_gone"])
        self.assertEqual(len(s["gaps"]), 1)
        g = s["gaps"][0]
        self.assertEqual((g["from"], g["step"], g["how"], g["secs"]), (1.0, "harvest", "not visible", 1.5))
        self.assertTrue(any("GAP 1.50 s" in m for m in job.lines))

    def test_one_late_look_is_not_a_gap(self):
        seq = [(True, "view", None, UP)] * 4 + [(True, "aim", None, DOWN)] + [(True, "aim", None, UP)] * 4
        w, job = run(seq)
        self.assertEqual(job.result["overlay_watch"]["gaps"], [])
        self.assertTrue(job.result["overlay_watch"]["never_gone"])

    def test_below_the_game_counts(self):
        seq = [(True, "harvest", None, UNDER)] * 4
        w, job = run(seq)
        self.assertEqual(job.result["overlay_watch"]["gaps"][0]["how"], "below the game")

    def test_off_on_purpose_is_apart(self):
        seq = ([(True, "view", None, UP)] * 2 + [(False, "view", "a capture", DOWN)] * 5 + [(True, "view", None, UP)] * 2)
        w, job = run(seq)
        s = job.result["overlay_watch"]
        self.assertEqual(s["gaps"], [])
        self.assertEqual([(m["why"], m["secs"]) for m in s["meant_off"]], [("a capture", 1.25)])

    def test_a_long_capture_is_a_gap(self):
        """Job 20261205-120009: wait_cool held the gate for the whole 44 s flight, filed as "on purpose". A capture
        longer than LONG_CAPTURE in a step the panel shows for is a gap; a short one (a shot's blink) is not."""
        n = int(overlaywatch.LONG_CAPTURE / 0.25) + 4
        seq = ([(True, "launch", None, UP)] * 2 + [(False, "summary", "a capture", DOWN)] * n
               + [(True, "summary", None, UP)] * 2 + [(False, "save", "a capture", DOWN)] * 2 + [(True, "save", None, UP)])
        w, job = run(seq)
        s = job.result["overlay_watch"]
        self.assertFalse(s["never_gone"])
        self.assertEqual([(g["step"], g["how"], g["secs"]) for g in s["gaps"]],
                         [("summary", "kept off by a capture", n * 0.25)])
        self.assertEqual([m.get("gap", False) for m in s["meant_off"]], [True, False])
        self.assertTrue(any("kept off by a capture" in m for m in job.lines))

    def test_a_long_step_it_hides_for_is_not_a_gap(self):
        w, job = run([(False, "harvest", "a step it hides for", DOWN)] * 40)
        self.assertEqual(job.result["overlay_watch"]["gaps"], [])

    def test_a_gap_open_at_the_end_is_closed(self):
        w, job = run([(True, "read", None, UP)] * 2 + [(True, "read", None, DOWN)] * 4)
        self.assertEqual(len(job.result["overlay_watch"]["gaps"]), 1)

    def test_a_failing_look_is_counted_not_raised(self):
        job = FakeJob()

        def bad():
            raise OSError("no user32")
        w = overlaywatch.Watch(job, lambda: (True, "x", None), look=bad, clock=lambda: 0.0)
        w.sample()
        w.sample()
        s = w.stop()
        self.assertEqual(s["errors"], 2)
        self.assertFalse(s["never_gone"])
        self.assertEqual(sum("a look failed" in m for m in job.lines), 1)

    def test_up(self):
        self.assertTrue(overlaywatch.up(UP))
        self.assertTrue(overlaywatch.up(dict(UP, above_game=None)))   # the game closed: on top of everything
        self.assertFalse(overlaywatch.up(UNDER))
        self.assertFalse(overlaywatch.up(dict(UP, topmost=False)))


class OverlayHookTests(unittest.TestCase):
    def test_watch_follows_the_job(self):
        from . import overlay

        class J:
            kind, status = "harvest", "running"
            result = {}
            fixed_choice = {"dt": 0.04}

            def __init__(self):
                self.lines = []

            def now_json(self):
                return {"id": "harvest", "text": "Harvesting", "n": 11, "of": 12, "left": 9}

            def log(self, m):
                self.lines.append(m)

            def save(self):
                pass

        class G:
            current = None

        class B:
            def hide(self):
                pass

            def show(self, im):
                pass

            def scale(self):
                return 1.0

            def chime(self, k):
                pass

        g = G()
        o = overlay.Overlay(g, {"overlay": True}, backend=B())
        o.look = lambda: dict(UP)
        j = J()
        g.current = j
        o.watching()
        self.assertIsNotNone(o.watch)
        self.assertEqual(o.expected(j), (True, "harvest", None))   # a fixed frame time: up through the flight
        j.status = "done"
        o.watching()
        self.assertIsNone(o.watch)
        self.assertIn("overlay_watch", j.result)


if __name__ == "__main__":
    unittest.main()
