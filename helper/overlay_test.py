"""The panel on top of the game (helper/overlay.py) and the names of what a job does (helper/steps.py, Job.doing)."""
import json
import os
import tempfile
import threading
import time
import types
import unittest
import unittest.mock

from . import capturegate, config, overlay, pause, steps
from .jobs import Job


def job(kind="harvest", now="aim", status="running", finished=None, left=36, done=()):
    n = {"id": now, "text": steps.STEPS[now][0], "n": 9, "of": 12, "left": left} if status == "running" else None
    return types.SimpleNamespace(kind=kind, status=status, plan=steps.plan(kind), steps=list(done), finished=finished, result={},
                                 now_json=lambda: n)


class StoppedAndClockTests(unittest.TestCase):
    def test_failed_job_is_stopped_on_the_panel_at_once(self):
        """Job 20261205-150142: the summary step failed and the panel said "Harvesting" while the job tidied up."""
        with tempfile.TemporaryDirectory() as d:
            j = Job("harvest", jobs_dir=d)
            p = overlay.Panel(types.SimpleNamespace(current=j))
            j.doing("read")
            self.assertEqual(p.state()["kind"], "running")
            j.steps.append({"name": "summary", "ok": False, "detail": "x"})
            j.stopped_now()
            st = p.state()
            self.assertEqual((st["kind"], st["title"]), ("failed", "Stopped"))
            self.assertIn("At: summary", st["line"])
            j.end("failed")
            self.assertEqual(p.state()["note"], "You can use the mouse and keyboard again")

    def test_countdown_follows_the_games_clock_up_too(self):
        """The usual countdown goes up only when 4 s out; following the game's clock it goes up at half a second, and
        gently: RISE_PER_SEC a second, RISE_MAX at once."""
        t = [100.0]
        p = overlay.Panel(None, clock=lambda: t[0])
        j = types.SimpleNamespace()
        self.assertEqual(p.left(j, 2.0), 2.0)
        t[0] += 1
        self.assertEqual(p.left(j, 5.0), 1.0)            # 4 s out: the usual countdown holds
        t[0] += 1
        self.assertAlmostEqual(p.left(j, 5.0, slack=0.5), 0.0 + 1 + overlay.RISE_PER_SEC)  # the game's clock: followed
        t[0] += 100                                      # a panel not drawn for a while: RISE_MAX at once at most
        self.assertAlmostEqual(p.left(j, 200.0, slack=0.5), 1.5 - 100 + 100 + overlay.RISE_MAX)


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
        # what comes next, in words: never "Step 9 of 12"
        self.assertEqual((st["title"], st["line"]), ("Aiming", "Next: Launching"))
        self.assertNotRegex(st["line"], r"\d")
        self.assertEqual((st["count"], st["unit"]), ("36", "seconds left"))
        self.assertIn("Hands off", st["note"])
        self.assertEqual(overlay.next_words(steps.plan("harvest"), 12, 12), "Last step")
        self.assertEqual(overlay.next_words([], 0, 0), "")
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

    def test_off_the_screen_while_the_helper_takes_a_picture(self):
        """Job 20261204-154913: the agent's capture showed the panel as a black box over the pause menu's title. While a
        capture is held, and LINGER after it, the panel is off the screen; then it comes back."""
        mono = [50.0]
        ov = overlay.Overlay(self.game, self.cfg, backend=self.back, clock=lambda: self.now[0],
                             gate=capturegate.Gate(clock=lambda: mono[0], sleep=lambda s: None))
        ov.gate.gone = ov.gone
        self.game.current = job()
        ov.step()
        self.assertEqual((len(self.back.shown), self.back.hidden, ov.gone.is_set()), (1, 0, False))
        threading.Timer(0.05, ov.step).start()      # the overlay's thread takes it off while the capture waits
        with ov.gate.hold():
            self.assertTrue(ov.gone.is_set())
            self.assertEqual(self.back.hidden, 1)
            ov.step()                               # never back while the capture runs
            self.assertEqual(len(self.back.shown), 1)
        mono[0] += capturegate.LINGER / 2
        ov.step()                                   # nor just after it (the next look is a few tenths away)
        self.assertEqual(len(self.back.shown), 1)
        mono[0] += capturegate.LINGER
        ov.step()
        self.assertEqual((len(self.back.shown), ov.gone.is_set()), (2, False))

    def test_a_capture_never_waits_for_a_panel_that_is_not_there(self):
        g = capturegate.Gate()
        t0 = time.monotonic()
        with g.hold():                              # no overlay at all
            pass
        g.gone = threading.Event()
        g.gone.set()                                # an overlay with nothing on the screen
        with g.hold():
            pass
        g.gone.clear()                              # a panel that never goes: HIDE_WAIT at most
        with g.hold():
            pass
        self.assertLess(time.monotonic() - t0, capturegate.HIDE_WAIT + 0.5)

    def test_which_agent_calls_take_a_picture(self):
        c = capturegate.captures
        self.assertTrue(c("shot", {}))
        self.assertTrue(c("steps", {"steps": [["key", "ESCAPE", 60], ["shot", "pause0", "jpg"]]}))
        self.assertFalse(c("steps", {"steps": [["key", "ESCAPE", 60], ["wait", 100]]}))
        self.assertTrue(c("wait_cool", {}) and c("screens_wait", {}) and c("live", {}) and c("menu_continue", {}))
        self.assertTrue(c("match", {"region": [0, 0, 9, 9]}))
        self.assertFalse(c("match", {"region": [0, 0, 9, 9]}, b"png"))   # a picture sent with it
        self.assertFalse(c("click", {}) or c("mem_probe", {}) or c("sha1", {}))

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
        set_left(20)                       # faster than usual: it counts faster to get there, never in a jump
        shown = []
        for _ in range(16):                # there in ~4 s at most, at the panel's 0.25 s polls
            self.now[0] += 0.25
            shown.append(float(self.state()["count"]))
        self.assertTrue(all(a >= b for a, b in zip(shown, shown[1:])), shown)
        self.assertLessEqual(shown[0] - shown[1], 3.5, shown)
        self.assertIn(20, shown)           # there (an estimate that stands still while time runs then counts down)
        self.assertGreaterEqual(min(shown), 19, shown)
        set_left(60)                       # far out: it climbs gently, never minutes at once (5 Dec 17:3x)
        before = float(self.state()["count"])
        for _ in range(16):                # 4 s at the panel's polls: up by RISE_PER_SEC a second
            self.now[0] += 0.25
            after = float(self.state()["count"])
        self.assertGreater(after, before)
        self.assertLessEqual(after - before, 4 * overlay.RISE_PER_SEC + 1, (before, after))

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
    """The end of a job: the game left running in its town, never paused (4 Dec 16:1x; helper/pause.py)."""

    def make(self, screens, agent=True, key_error=None, mem=None):
        """screens: what each look reads, 'town' lit, 'dim' the town dimmed behind something (the last one repeats;
        'pause' stays until an Esc). mem: the memory reads [(base_state, game_time), ...] (the last one repeats); None:
        no memory read."""
        self.keys, self.guards, left = [], [], list(screens)
        mem_left = list(mem or [])

        def desktop_steps(steps_):
            if key_error and any(s[0] == "key" for s in steps_):
                raise RuntimeError(key_error)
            self.keys += [s[1] for s in steps_ if s[0] == "key"]
            if any(s[0] == "key" for s in steps_) and len(left) > 1 and left[0] == "pause":
                left.pop(0)                         # Esc closed the pause menu
            return {"shots": {}}

        def look(g):
            s = left[0]
            if len(left) > 1 and s != "pause":
                left.pop(0)
            return ("town" if s == "dim" else s), s == "town"

        def probe(h):
            if mem is None:
                raise RuntimeError("no memory layout for this game build")
            st, t = mem_left.pop(0) if len(mem_left) > 1 else mem_left[0]
            return {"base_state": st, "game_time": t}
        host = types.SimpleNamespace(desktop_steps=desktop_steps, agent=agent,
                                     call=lambda op, on: self.guards.append((op, on)))
        game = types.SimpleNamespace(host=host, sleep=lambda s: None, cfg={})
        j = types.SimpleNamespace(result={}, log=lambda m: None)
        from . import memtrace
        for obj, k, v in ((pause, "ready", lambda: True), (pause, "missing_extras", lambda: []), (pause, "SETTLE_S", 0),
                          (pause, "_lit_town", look), (pause, "_screen", lambda g: (look(g)[0], b"")),
                          (memtrace, "probe", probe)):
            p = unittest.mock.patch.object(obj, k, v)
            p.start()
            self.addCleanup(p.stop)
        return game, j

    def test_a_running_town_gets_no_key(self):
        game, j = self.make(["town"], mem=[(0, 10.0), (0, 10.5)])
        pause.done_signal(game, j)
        self.assertEqual((self.keys, j.result["done_signal"]), ([], "running"))
        self.assertEqual(self.guards, [("guard", True), ("guard", False)])   # armed before the look, disarmed after

    def test_a_pause_menu_left_open_is_closed(self):
        """Job 15:27:33 ended 'done signal: paused': an AFK player's town earned nothing. Esc closes the menu (through
        the guard), and the memory confirms the clock runs again."""
        game, j = self.make(["pause", "town"], mem=[(0, 10.0), (0, 10.5)])
        pause.done_signal(game, j)
        self.assertEqual((self.keys, j.result["done_signal"]), (["ESCAPE"], "running"))
        self.assertEqual(self.guards, [("guard", True), ("guard", False)])

    def test_a_stopped_clock_is_reported(self):
        game, j = self.make(["town"], mem=[(0, 10.0)])         # the clock stands still: paused under something
        pause.done_signal(game, j)
        self.assertEqual(self.keys, [])
        self.assertIn("not running as usual", j.result["done_signal"])
        self.assertIn("10.00 -> 10.00", j.result["done_signal"])
        game, j = self.make(["town"], mem=[(4, 10.0), (4, 11.0)])  # harvest mode still open
        pause.done_signal(game, j)
        self.assertIn("CurState 4", j.result["done_signal"])

    def test_no_key_on_any_other_screen(self):
        for screen in ("dim", "harvest", "dialog", "unknown", "menu", "confirm"):
            game, j = self.make([screen], mem=[(0, 1.0), (0, 2.0)])
            pause.done_signal(game, j)
            self.assertEqual(self.keys, [], screen)
            self.assertEqual(self.guards[-1], ("guard", False), screen)

    def test_without_a_memory_read_the_screen_decides(self):
        game, j = self.make(["town"])
        pause.done_signal(game, j)
        self.assertEqual(j.result["done_signal"], "running")
        game, j = self.make(["dim"])
        pause.done_signal(game, j)
        self.assertIn("not lit", j.result["done_signal"])

    def test_the_auto_harvests_guard_is_left_to_it(self):
        """An auto-harvest arms the guard for its whole job (host.guard_armed) and disarms it itself: the end check
        neither arms it again nor disarms it early."""
        game, j = self.make(["pause", "town"], mem=[(0, 10.0), (0, 10.5)])
        game.host.guard_armed = True
        pause.done_signal(game, j)
        self.assertEqual((self.keys, self.guards, j.result["done_signal"]), (["ESCAPE"], [], "running"))

    def test_a_failed_job_that_pressed_nothing_is_left_alone(self):
        game, j = self.make(["pause"], mem=[(0, 1.0)])
        game.host.game_running = lambda: True
        game.host.presses = 3                                  # an earlier job's presses on the same host
        pause.mark_start(game, j)
        pause.end_check(game, j, failed=Exception("refused"))  # refused before it touched anything: not even a look
        self.assertNotIn("done_signal", j.result)
        game.host.presses = 4                                  # it pressed Esc, then stopped for the player: left alone
        pause.end_check(game, j, failed=RuntimeError("UserActive: someone used the PC 5 ms ago"))
        self.assertNotIn("done_signal", j.result)
        pause.end_check(game, j, failed=Exception("unknown screen"))   # it pressed Esc (job 20261204-154913), failed
        self.assertEqual(self.keys, ["ESCAPE"])

    def test_no_key_without_the_agent(self):
        game, j = self.make(["pause"], agent=False, mem=[(0, 1.0), (0, 2.0)])
        self.assertFalse(pause.can_signal(game))
        pause.done_signal(game, j)
        self.assertEqual((self.keys, self.guards), ([], []))

    def test_no_key_when_the_player_is_there(self):
        game, j = self.make(["pause"], key_error="UserActive: someone used the PC", mem=[(0, 1.0)])
        pause.done_signal(game, j)
        self.assertEqual(self.keys, [])
        self.assertIn("UserActive", j.result["done_signal"])
        self.assertEqual(self.guards[-1], ("guard", False))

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
