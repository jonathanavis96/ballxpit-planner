"""overlaywatch: gaps where the panel should be up and is not; meant gaps apart (python3 -m unittest helper.overlaywatch_test)."""
import types
import unittest
import unittest.mock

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


MON = {"name": "\\\\.\\DISPLAY1", "rect": (0, 0, 2560, 1440), "primary": True, "scale": 100}
MON2 = {"name": "\\\\.\\DISPLAY2", "rect": (2560, 0, 4480, 1080), "primary": False, "scale": 150}
GAME = {"rect": (0, 0, 2560, 1440), "mon": MON, "mode": "borderless fullscreen", "front": True, "minimized": False}
SEEN_LOOK = dict(UP, rect=(886, 28, 1673, 204), panel_mon=MON, game=GAME, covered_by=[], cloaked=False, quns=5,
                 dpi="per monitor")


class WhatThePlayerSeesTests(unittest.TestCase):
    """Players' jobs (20261208-204007, -204647, -210653) said up 194 of 194 while the player saw no panel: visible,
    topmost and above the game in the Z order are not enough. judge() also wants it uncloaked, sized, on a monitor, on the
    game's monitor, over the game's window and not covered; the proof reads its pixels back from the screen."""

    def test_where_the_player_sees_it(self):
        self.assertEqual(overlaywatch.judge(SEEN_LOOK), (True, None))

    def test_each_way_it_can_be_unseen(self):
        cases = [
            (dict(SEEN_LOOK, cloaked=True), "cloaked by Windows (another virtual desktop?)"),
            (dict(SEEN_LOOK, rect=(886, 28, 886, 204)), "no size"),
            (dict(SEEN_LOOK, rect=(886, -400, 1673, -224)), "off the screen"),
            (dict(SEEN_LOOK, rect=(3000, 28, 3787, 204), panel_mon=MON2), "on \\\\.\\DISPLAY2, the game on \\\\.\\DISPLAY1"),
            (dict(SEEN_LOOK, game=dict(GAME, rect=(1700, 600, 2560, 1440))), "not over the game's window"),
            (dict(SEEN_LOOK, covered_by=[{"what": "Chrome_WidgetWin_1 (chrome.exe)"}]),
             "covered by Chrome_WidgetWin_1 (chrome.exe)"),
        ]
        for look, how in cases:
            self.assertEqual(overlaywatch.judge(look), (False, how), how)

    def test_a_minimized_or_closed_game_asks_only_for_the_screen(self):
        self.assertTrue(overlaywatch.up(dict(SEEN_LOOK, game=dict(GAME, rect=(-32000, -32000, -31840, -31972),
                                                                       minimized=True))))
        self.assertTrue(overlaywatch.up(dict(SEEN_LOOK, game=None, above_game=None)))

    def test_the_gap_names_why(self):
        seq = [(True, "aim", None, SEEN_LOOK)] * 2 + [(True, "aim", None, dict(SEEN_LOOK, cloaked=True))] * 4
        w, job = run(seq)
        self.assertEqual(job.result["overlay_watch"]["gaps"][0]["how"], "cloaked by Windows (another virtual desktop?)")

    def test_the_log_names_the_games_monitor_size_and_scaling_in_one_line(self):
        look = dict(SEEN_LOOK, panel_mon=dict(MON, scale=125), game=dict(GAME, mon=dict(MON, scale=125)))
        w, job = run([(True, "aim", None, look)] * 3)
        lines = [m for m in job.lines if "game window:" in m]
        self.assertEqual(len(lines), 1)   # once, not every look
        self.assertEqual(lines[0], "overlay watch: game window: 2560 x 1440 at 0,0 on \\\\.\\DISPLAY1 (main monitor, "
                                   "2560 x 1440 at 0,0, 125 % scaling), borderless fullscreen, in front; Windows says "
                                   "normal; panel 787 x 176 at 886,28 on the same monitor (helper DPI per monitor)")
        self.assertEqual(job.result["overlay_watch"]["where"], lines[0][len("overlay watch: "):])

    def test_a_change_of_monitor_is_logged_again(self):
        moved = dict(SEEN_LOOK, game=dict(GAME, rect=(2560, 0, 4480, 1080), mon=MON2), rect=(3000, 28, 3787, 204),
                     panel_mon=MON2)
        w, job = run([(True, "aim", None, SEEN_LOOK)] * 2 + [(True, "aim", None, moved)] * 2)
        self.assertEqual(sum("game window:" in m for m in job.lines), 2)

    def test_no_game_window(self):
        line = overlaywatch.describe(dict(SEEN_LOOK, game=None))
        self.assertTrue(line.startswith("game window: none"), line)
        self.assertIn("on \\\\.\\DISPLAY1 (main monitor, 2560 x 1440 at 0,0, 100 % scaling)", line)

    def test_proofs(self):
        job = FakeJob()
        t = [0.0]
        w = overlaywatch.Watch(job, lambda: (True, "aim", None), look=lambda: dict(SEEN_LOOK), clock=lambda: t[0])
        w.sample()
        w.proof({"match": 0.97, "dark": 0.0, "step": "aim"})
        t[0] = 15.0
        w.proof({"match": 0.97, "dark": 0.0, "step": "aim"})
        t[0] = 30.0
        w.proof({"match": 0.04, "dark": 0.93, "step": "view"})
        w.proof({"error": "BitBlt 5"})
        s = w.stop()
        self.assertEqual((s["proofs"]["n"], s["proofs"]["seen"], s["proofs"]["errors"]), (3, 2, 1))
        self.assertFalse(s["never_gone"])
        self.assertEqual([(g["how"], g["step"], g["from"]) for g in s["gaps"]], [("not on the screen (proof)", "view", 30.0)])
        said = [m for m in job.lines if m.startswith("overlay proof")]
        self.assertEqual(len(said), 2)   # the first, then the change; the error after a first proof is not repeated
        self.assertIn("is on the screen (97 %", said[0])
        self.assertIn("is NOT on the screen where it stands: 4 % of its pixels read back, 93 % black there (game window:",
                      said[1])
        self.assertTrue(job.lines[-1].endswith("seen on the screen in 2 of 3 proofs"), job.lines[-1])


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


class ProofTests(unittest.TestCase):
    def test_compare(self):
        from PIL import Image

        from . import overlay
        im = Image.new("RGBA", (40, 10), (200, 55, 45, 255))
        im.paste((0, 0, 0, 0), (0, 0, 10, 10))   # a transparent strip: not counted
        self.assertEqual(overlay.compare(im, Image.new("RGB", (40, 10), (210, 60, 40))), {"match": 1.0, "dark": 0.0})
        half = Image.new("RGB", (40, 10), (200, 55, 45))
        half.paste((0, 0, 0), (25, 0, 40, 10))   # the right half black: a game in exclusive fullscreen, say
        self.assertEqual(overlay.compare(im, half), {"match": 0.5, "dark": 0.5})
        self.assertEqual(overlay.compare(Image.new("RGBA", (4, 4), (0, 0, 0, 0)), half.crop((0, 0, 4, 4))),
                         {"match": None, "dark": None})

    def test_proof_schedule(self):
        """The first proof PROOF_FIRST s after the watch began, then every PROOF_EVERY s; none in the workers' run, none
        for a finished job's green panel; an exception in the proof is a result, never raised."""
        from . import overlay
        calls = []

        class B:
            def proof(self, im):
                calls.append(im)
                if len(calls) == 3:
                    raise OSError("no screen")
                return {"match": 0.99, "dark": 0.0}

        o = overlay.Overlay(types.SimpleNamespace(current=None), {"overlay": True}, backend=B())
        job = FakeJob()
        o.watch = overlaywatch.Watch(job, lambda: (True, "aim", None), look=lambda: dict(SEEN_LOOK))
        t = [1000.0]
        running = {"kind": "running", "step": "aim"}
        with unittest.mock.patch.object(overlay.time, "monotonic", lambda: t[0]):
            o.prove("im", running)                      # starts the clock
            t[0] += overlay.PROOF_FIRST - 0.01
            o.prove("im", running)
            self.assertEqual(len(calls), 0)
            t[0] += 0.02
            o.prove("im", running)
            self.assertEqual(len(calls), 1)
            t[0] += overlay.PROOF_EVERY - 1
            o.prove("im", running)
            o.prove("im", dict(running, step="harvest"))
            o.prove("im", {"kind": "done", "step": "done"})
            self.assertEqual(len(calls), 1)
            t[0] += 2
            o.prove("im", running)
            t[0] += overlay.PROOF_EVERY
            o.prove("im", running)
        self.assertEqual(len(calls), 3)
        self.assertEqual([p.get("error") for p in o.watch.proofs], [None, None, "OSError: no screen"])
        self.assertEqual([p["step"] for p in o.watch.proofs], ["aim"] * 3)


    def test_no_proof_while_a_screen_copy_or_a_recording_runs(self):
        """Review of PR #421: the proof lets the panel into captures for two frames; a screen copy that trusts Windows to
        leave it out (no-agent shots, the agent's screen_ok path, panel_check) or a recording must never meet it."""
        from . import capturegate, overlay
        calls = []

        class B:
            def proof(self, im):
                calls.append(im)
                return {"match": 1.0, "dark": 0.0}

        t = [1000.0]
        gate = capturegate.Gate(clock=lambda: t[0])
        o = overlay.Overlay(types.SimpleNamespace(current=None), {"overlay": True}, backend=B(), gate=gate)
        o.watch = overlaywatch.Watch(FakeJob(), lambda: (True, "aim", None), look=lambda: dict(SEEN_LOOK))
        running = {"kind": "running", "step": "aim"}
        with unittest.mock.patch.object(overlay.time, "monotonic", lambda: t[0]):
            o.prove("im", running)
            t[0] += overlay.PROOF_FIRST
            with gate.copy():
                self.assertFalse(gate.quiet())
                o.prove("im", running)
            self.assertEqual(calls, [])
            gate.recording(60)
            o.prove("im", running)
            self.assertEqual(calls, [])
            t[0] += 61   # a recording whose stop never came ends by its own time
            o.prove("im", running)
            self.assertEqual(len(calls), 1)
            gate.recording(60)
            gate.recording(0)   # rec_stop
            t[0] += overlay.PROOF_EVERY
            with gate.hold():
                self.assertFalse(gate.quiet())
            o.prove("im", running)   # LINGER after the picture
            self.assertEqual(len(calls), 1)
            t[0] += capturegate.LINGER
            o.prove("im", running)
        self.assertEqual(len(calls), 2)

    def test_a_copy_waits_for_a_proof_under_way(self):
        from . import capturegate
        gate = capturegate.Gate()
        began = []
        with gate.lock:   # a proof holds the lock
            th = __import__("threading").Thread(target=lambda: gate.copy().__enter__() or began.append(1))
            th.start()
            th.join(0.2)
            self.assertEqual(began, [])
        th.join(2)
        self.assertEqual(began, [1])


class PlacementTests(unittest.TestCase):
    """Review of PR #421: a windowed game got the panel at the top of its monitor, above the game's window, and the
    watch then said 'not over the game's window' for a panel the player saw."""

    def backend(self, area, mon):
        from . import overlay
        b = object.__new__(overlay.Win32Overlay)
        b.area, b.monitor = (lambda: area), (lambda: mon)
        return b

    def test_top_centre_of_a_windowed_game(self):
        b = self.backend((320, 260, 2240, 1340), (0, 0, 2560, 1440))   # 1920 x 1080 client area, centred
        self.assertEqual(b.place(590, 132), (985, 281))
        look = dict(SEEN_LOOK, rect=(985, 281, 1575, 413), game=dict(GAME, rect=(312, 229, 2248, 1348), mode="windowed"))
        self.assertEqual(overlaywatch.judge(look), (True, None))

    def test_kept_on_the_monitor(self):
        b = self.backend((2300, -50, 2800, 400), (0, 0, 2560, 1440))   # a window hanging off the right and top
        self.assertEqual(b.place(590, 132), (1970, 0))

    def test_fullscreen_as_before(self):
        b = self.backend((0, 0, 2560, 1440), (0, 0, 2560, 1440))
        self.assertEqual(b.place(787, 176), (886, 28))


if __name__ == "__main__":
    unittest.main()
