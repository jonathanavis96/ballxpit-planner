"""The panel on top of the game (helper/overlay.py) and the names of what a job does (helper/steps.py, Job.doing)."""
import json
import os
import tempfile
import threading
import time
import types
import unittest
import unittest.mock

from . import config, overlay, pause, steps
from .jobs import Job


def job(kind="harvest", now="aim", status="running", finished=None, left=36, done=()):
    n = {"id": now, "text": steps.STEPS[now][0], "n": 9, "of": 12, "left": left} if status == "running" else None
    return types.SimpleNamespace(kind=kind, status=status, plan=steps.plan(kind), steps=list(done), finished=finished, result={},
                                 now_json=lambda: n)


class StepsTests(unittest.TestCase):
    def test_every_plan_has_names_and_pictures(self):
        for kind in steps.PLANS:
            for s in steps.plan(kind):
                self.assertTrue(s["text"] and s["secs"] > 0, s)

    def test_listener_errors_stay_out_of_the_job(self):
        with tempfile.TemporaryDirectory() as d:
            j = Job("harvest", jobs_dir=d)
            with unittest.mock.patch.object(Job, "listener", lambda step: 1 / 0):
                j.doing("aim")
            self.assertEqual(j.now["id"], "aim")

    def test_progress(self):
        p = [{"id": "a", "secs": 10}, {"id": "b", "secs": 5}]
        self.assertEqual(steps.progress(p, "a", 4), (1, 2, 11))
        self.assertEqual(steps.progress(p, "b", 99), (2, 2, 0))     # longer than usual: never negative
        self.assertEqual(steps.progress(p, "x", 1), (None, 2, None))

    def test_job_says_what_it_is_doing(self):
        with tempfile.TemporaryDirectory() as d:
            j = Job("harvest", jobs_dir=d)
            self.assertIsNone(j.to_json()["now"])
            j.doing("position")
            now = j.to_json()["now"]
            self.assertEqual((now["id"], now["text"]), ("position", "Moving your character into position"))
            self.assertEqual((now["n"], now["of"]), (5, 12))
            self.assertEqual([s["id"] for s in j.to_json()["plan"]], steps.PLANS["harvest"])
            since = now["since"]
            j.doing("position")                                     # the same activity again: not a new one
            self.assertEqual(j.now["since"], since)
            j.thread = threading.Thread()           # work beside the job (a backup during a search)
            j.doing("backup")
            self.assertEqual(j.now["id"], "position")
            j.end("done")
            self.assertIsNone(j.to_json()["now"])
            self.assertEqual(Job("newday", jobs_dir=d).to_json()["plan"], [])


class FakeBackend:
    def __init__(self):
        self.shown, self.hidden, self.chimes = [], 0, []

    def scale(self):
        return 1.0

    def show(self, im):
        self.shown.append(im)

    def hide(self):
        self.hidden += 1

    def chime(self, kind):
        self.chimes.append(kind)


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.game = types.SimpleNamespace(current=None)
        self.back = FakeBackend()
        self.cfg = {}
        self.ov = overlay.Overlay(self.game, self.cfg, backend=self.back, clock=lambda: self.now[0])

    def state(self):
        return self.ov.panel.state()

    def test_words(self):
        self.assertIsNone(self.state())
        self.game.current = job()
        st = self.state()
        self.assertEqual((st["title"], st["line"]), ("Aiming", "Step 9 of 12"))
        self.assertEqual((st["count"], st["unit"]), ("36", "seconds left"))
        self.assertIn("don't touch", st["note"])
        self.game.current = job(now="launch", left=30)
        self.assertIn("hides", self.state()["line"])

    def test_off_the_screen_while_the_workers_run(self):
        self.game.current = job(now="harvest")
        self.assertEqual(self.ov.step(), overlay.FRAME)  # still looking closely: it comes back at once
        self.assertEqual((self.back.shown, self.back.hidden), ([], 1))

    def test_the_job_waits_until_the_panel_is_off(self):
        self.ov.gone.clear()
        threading.Timer(0.1, self.ov.gone.set).start()
        t0 = time.monotonic()
        self.ov.begins("harvest")
        self.assertGreater(time.monotonic() - t0, 0.05)
        self.assertTrue(self.ov.gone.is_set())
        self.ov.gone.clear()
        t0 = time.monotonic()
        self.ov.begins("aim")                       # only for the activities it hides for
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_other_jobs_show_nothing(self):
        self.game.current = job(now="aim")
        self.game.current.kind = "newday"
        self.assertIsNone(self.state())

    def test_switched_off(self):
        self.cfg["overlay"] = False
        self.game.current = job()
        self.ov.step()
        self.assertEqual(self.back.shown, [])

    def test_done_sounds_once_and_goes_away(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("no Pillow")
        self.game.current = job()
        self.ov.step()
        self.game.current.status, self.game.current.finished = "done", self.now[0]
        self.ov.step()
        self.ov.step()
        self.assertEqual(self.back.chimes, ["done"])
        self.assertIn("again", self.state()["line"])
        self.now[0] += overlay.DONE_SECS + 1
        self.ov.step()
        self.assertEqual(len(self.back.shown), 3)
        self.assertEqual(self.back.hidden, 1)

    def test_done_after_the_hidden_harvest_sounds(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("no Pillow")
        self.game.current = job(now="harvest")
        self.ov.step()
        self.game.current = job(status="failed", finished=self.now[0], done=[{"name": "summary", "ok": False}])
        self.ov.step()
        self.assertEqual(self.back.chimes, ["failed"])
        self.assertIn("summary", self.state()["line"])

    def test_every_picture_draws(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("no Pillow")
        for step in list(steps.STEPS) + ["done", "failed"]:
            for t in (0.0, 0.3, 1.7):
                st = {"kind": "running", "step": step, "title": "Moving your character into position", "line": "x",
                      "note": "y", "frac": 0.5}
                self.assertEqual(overlay.draw(st, t, 1.0).size, (overlay.W, overlay.H), step)

    def test_every_step_has_its_own_picture(self):
        # each step a job names (helper/steps.py) draws something in its square, never an empty one
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest("no Pillow")
        for step in steps.STEPS:
            for t in (0.0, 1.3, 2.9):
                im = Image.new("RGB", (100, 100), (0, 0, 0))
                overlay.art(ImageDraw.Draw(im), step, t)
                self.assertIsNotNone(im.getbbox(), (step, t))

    def test_a_drawing_error_never_stops_it(self):
        self.ov.panel.state = lambda: 1 / 0
        waits = []
        self.back.pump = lambda w: waits.append(w) or False
        with unittest.mock.patch("sys.stderr"):
            th = threading.Thread(target=self.ov.run)
            th.start()
            th.join(5)
        self.assertEqual(waits, [30])
        self.assertEqual(self.back.hidden, 1)       # and takes the panel off the screen
        self.assertTrue(self.ov.gone.is_set())

    def test_countdown(self):
        self.assertEqual([overlay.countdown(v) for v in (0, 4.2, 59, 72)], ["0", "5", "59", "1:12"])
        self.game.current = job(left=36)
        seen = []
        for _ in range(4):
            seen.append(self.state()["count"])
            self.now[0] += 1
            self.game.current.now_json = lambda left=36 - len(seen): {"id": "aim", "text": "Aiming", "n": 9, "of": 12,
                                                                      "left": left}
        self.assertEqual(seen, ["36", "35", "34", "33"])
        set_left = lambda v: setattr(self.game.current, "now_json", lambda: {  # noqa: E731
            "id": "view", "text": "x", "n": 8, "of": 12, "left": v})
        set_left(34)                       # a step that takes a little longer: the number does not jump up
        self.assertEqual(self.state()["count"], "32")
        set_left(20)                       # faster than usual: down at once
        self.assertEqual(self.state()["count"], "20")
        set_left(60)                       # far out: it says so
        self.assertEqual(self.state()["count"], "1:00")

    def test_the_switch_never_puts_an_old_token_back(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.ov.cfg_path = d + "/config.json"
            self.cfg["token"] = "old"
            config.save({"token": "old"}, p)
            config.save({"token": "new"}, p)     # ballxpit-helper.exe --setup --new-token, meanwhile
            self.ov.set(False)
            with open(p) as f:
                stored = json.load(f)
            self.assertEqual((stored["token"], stored["overlay"]), ("new", False))
            self.assertEqual(os.listdir(d), ["config.json"])

    def test_a_failed_write_leaves_no_copy_of_the_token(self):
        with tempfile.TemporaryDirectory() as d:
            with unittest.mock.patch("os.replace", side_effect=OSError("in use")):
                self.assertRaises(OSError, config.save, {"token": "t"}, d + "/config.json")
            self.assertEqual(os.listdir(d), [])

    def test_switch(self):
        with tempfile.TemporaryDirectory() as d:
            self.ov.cfg_path = d + "/config.json"
            self.ov.set(False)
            self.assertFalse(self.ov.on)
            with open(self.ov.cfg_path) as f:
                self.assertIn('"overlay": false', f.read())


class DoneSignalTests(unittest.TestCase):
    """Esc when a run is finished: only the town, lit and at rest, only through the guarded agent (helper/pause.py)."""

    def make(self, screens, auto=None, agent=True, cfg=None, key_error=None):
        """screens: what each look reads, 'town' lit, 'dim' the town dimmed behind something (the last one repeats)."""
        self.keys, self.guards, left = [], [], list(screens)

        def desktop_steps(steps_):
            if key_error and any(s[0] == "key" for s in steps_):
                raise RuntimeError(key_error)
            self.keys += [s[1] for s in steps_ if s[0] == "key"]
            return {"shots": {}}

        def look(g):
            s = left.pop(0) if len(left) > 1 else left[0]
            return ("town" if s == "dim" else s), s == "town"
        host = types.SimpleNamespace(desktop_steps=desktop_steps, agent=agent,
                                     call=lambda op, on: self.guards.append((op, on)))
        game = types.SimpleNamespace(host=host, sleep=lambda s: None, auto=auto, cfg=cfg or {})
        j = types.SimpleNamespace(result={}, log=lambda m: None)
        for k, v in {"ready": lambda: True, "missing_extras": lambda: [], "SETTLE_S": 0, "STEADY_WAIT": 0.05,
                     "_lit_town": look, "_screen": lambda g: (look(g)[0], b"")}.items():
            p = unittest.mock.patch.object(pause, k, v)
            p.start()
            self.addCleanup(p.stop)
        return game, j

    def test_in_the_town_at_rest(self):
        game, j = self.make(["dim", "town", "town", "dim", "town", "town", "town", "pause"])
        pause.done_signal(game, j)
        self.assertEqual((self.keys, j.result["done_signal"]), (["ESCAPE"], "paused"))
        self.assertEqual(self.guards, [("guard", True), ("guard", False)])

    def test_no_key_on_any_other_screen(self):
        for screen in ("dim", "harvest", "dialog", "unknown", "menu", "pause", "confirm"):
            game, j = self.make([screen])
            pause.done_signal(game, j)
            self.assertEqual(self.keys, [], screen)
            self.assertIn("no Esc", j.result["done_signal"])
            self.assertEqual(self.guards[-1], ("guard", False))

    def test_no_key_without_the_agent(self):
        game, j = self.make(["town"], agent=False)
        self.assertFalse(pause.can_signal(game))
        pause.done_signal(game, j)
        self.assertEqual((self.keys, self.guards), ([], []))

    def test_no_key_when_the_player_is_there(self):
        game, j = self.make(["town"], key_error="UserActive: someone used the PC")
        pause.done_signal(game, j)
        self.assertEqual(self.keys, [])
        self.assertIn("UserActive", j.result["done_signal"])
        self.assertEqual(self.guards[-1], ("guard", False))

    def test_not_with_the_auto_harvest_on(self):
        for kw in ({"auto": types.SimpleNamespace(status=lambda: {"on": True})}, {"cfg": {"auto_harvest": True}},
                   {"auto": types.SimpleNamespace(status=lambda: {"on": False, "timer_active": True})}):
            game, j = self.make(["town"], **kw)
            pause.done_signal(game, j)
            self.assertEqual(self.keys, [], kw)

    def test_resume_only_from_the_pause_menu(self):
        game, j = self.make(["pause", "town"])
        self.assertTrue(pause.resume(game, j, "x"))
        self.assertEqual(self.keys, ["ESCAPE"])
        for other in ("town", "confirm", "unknown", "menu"):
            game, j = self.make([other])
            self.assertFalse(pause.resume(game, j, "x"))
            self.assertEqual(self.keys, [])

    def test_a_paused_town_is_not_lit(self):
        """The live pause menu and confirm: the town's sidebar matches behind them, dimmed."""
        try:
            import numpy  # noqa: F401
            import PIL  # noqa: F401
            import scipy  # noqa: F401
        except ImportError:
            self.skipTest("no NumPy, SciPy or Pillow")
        ref = os.path.join(config.ROOT, "data", "ref", "user")
        frames = [os.path.join(ref, f) for f in ("pause-menu-live-1927.webp", "pause-confirm-live-1928.webp")]
        if not all(os.path.exists(f) for f in frames):
            self.skipTest("no live frames here")
        for f, want in zip(frames, ("pause", "confirm")):
            with open(f, "rb") as fh:
                png = fh.read()
            game = types.SimpleNamespace(host=types.SimpleNamespace(
                desktop_steps=lambda s, png=png: {"shots": {"pause-look": png}}))
            self.assertEqual(pause._lit_town(game), (want, False))
            with unittest.mock.patch.object(pause, "classify", lambda *a: (None, {})):  # its template missed
                self.assertFalse(pause._lit_town(game)[1])


if __name__ == "__main__":
    unittest.main()
