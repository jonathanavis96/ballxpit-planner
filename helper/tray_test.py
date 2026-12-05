"""The icon by the clock (helper/tray.py), Start with Windows (helper/autostart.py), the .exe's output without a console
(packaging/helper_exe.py), the page connecting (update check) and the engine (helper/engine.py)."""
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock

from . import autostart, engine, tray, update
from .config import ROOT
from .server import Activity


class _Key:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None


class FakeReg:
    """winreg's few functions on a dict."""
    HKEY_CURRENT_USER, REG_SZ, KEY_SET_VALUE = "HKCU", 1, 2

    def __init__(self, deny=False):
        self.values, self.deny, self.keys = {}, deny, []

    def OpenKey(self, root, key):
        self.keys.append((root, key))
        return _Key()

    def CreateKeyEx(self, root, key, reserved, access):
        if self.deny:
            raise PermissionError("no")
        self.keys.append((root, key))
        return _Key()

    def QueryValueEx(self, k, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], 1

    def SetValueEx(self, k, name, z, kind, value):
        self.values[name] = value

    def DeleteValue(self, k, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


class AutostartTests(unittest.TestCase):
    def test_on_off(self):
        reg = FakeReg()
        a = autostart.Autostart(r"C:\x y\ballxpit-helper.exe", reg=reg)
        self.assertFalse(a.is_on())
        a.set(True)
        self.assertEqual(reg.values[autostart.NAME], r'"C:\x y\ballxpit-helper.exe" --window')  # the tray, no web page
        self.assertTrue(a.is_on())
        a.set(False)
        self.assertEqual(reg.values, {})
        a.set(False)  # off twice: no error
        self.assertEqual(set(reg.keys), {("HKCU", autostart.RUN_KEY)})  # this user's key only

    def test_follows_a_moved_program(self):
        reg = FakeReg()
        autostart.Autostart("/gone/ballxpit-helper.exe", reg=reg).set(True)
        a = autostart.Autostart("/here/ballxpit-helper.exe", reg=reg)
        a.follow_move()
        self.assertTrue(a.is_on())
        autostart.Autostart(os.path.abspath(__file__), reg=reg).set(True)  # another copy that exists keeps its entry
        a.follow_move()
        self.assertFalse(a.is_on())


class FakeBackend:
    def __init__(self, yes=True):
        self.notes, self.yes, self.asked, self.copied = [], yes, [], None

    def notify(self, title, text):
        self.notes.append(text)

    def ask(self, text):
        self.asked.append(text)
        return self.yes

    def copy(self, text):
        self.copied = text
        return True

    def run(self):
        pass


class FakeUpdater:
    active, auto, phase, error = True, True, "idle", None

    def __init__(self):
        self.state, self.wake, self.av, self.updated, self.installs = {"checked_at": 1}, threading.Event(), None, None, 0

    def available(self):
        return self.av

    def check_now(self):
        self.error = None
        self.wake.set()
        return 1

    def install_now(self):
        self.installs += 1
        return True

    def status(self):
        return {"version": "0.2.9", "active": True, "auto": self.auto, "phase": self.phase, "latest": None,
                "available": self.av["version"] if self.av else None, "staged": False, "failed": None,
                "error": self.error, "checked_at": self.state["checked_at"], "updated": self.updated}


class TrayTests(unittest.TestCase):
    def make(self, **kw):
        game = types.SimpleNamespace(current=None, game_lock=threading.Lock())
        srv = types.SimpleNamespace(activity=Activity(), pairing=types.SimpleNamespace(new_code=lambda: "c0de"))
        self.opened = []
        kw.setdefault("autostart", autostart.Autostart(r"C:\h.exe", reg=FakeReg()))
        return tray.TrayApp(game, srv, kw.pop("cfg", {"token": "t0k3n", "tray_hint": True}), 8766, "https://x.test/",
                            opener=lambda u: self.opened.append(u) or True, updater=kw.pop("updater", FakeUpdater()),
                            backend=kw.pop("backend", FakeBackend()), **kw)

    def item(self, app, text):
        return next(i for i in app.menu() if i.text and i.text.startswith(text))

    def test_status(self):
        app = self.make()
        self.assertEqual(app.status_text(), "Waiting for the planner")
        app.srv.activity.seen("https://x.test")
        self.assertEqual(app.status_text(), "Connected to the planner")
        app.game.current = types.SimpleNamespace(kind="harvest", status="running")
        app.game.game_lock.acquire()
        self.assertEqual(app.status_text(), "Harvesting")
        app.updater.phase = "restarting"
        self.assertEqual(app.status_text(), "Updating the helper (restarting)")
        self.assertLessEqual(len(app.tooltip()), 127)
        self.assertNotIn("t0k3n", app.tooltip())

    def test_icon_state(self):
        app = self.make()
        self.assertEqual(app.icon_state(), "waiting")
        app.srv.activity.seen("https://x.test")
        self.assertEqual(app.icon_state(), "connected")
        app.game.current = types.SimpleNamespace(kind="harvest", status="running")
        app.game.game_lock.acquire()
        self.assertEqual(app.icon_state(), "busy")

    def test_finished_job_is_not_running(self):
        app = self.make()
        app.game.current = types.SimpleNamespace(kind="harvest", status="done")
        self.assertIsNone(app.job_text())

    def test_a_failed_job_says_stopped_at_once(self):
        """Job 20261205-150142: the summary step failed and the tray said "Harvesting" through the tidying up after it."""
        import tempfile
        from .jobs import Job
        app = self.make()
        with tempfile.TemporaryDirectory() as d:
            j = Job("harvest", jobs_dir=d)
            app.game.current = j
            app.game.game_lock.acquire()
            j.doing("harvest")
            self.assertEqual(app.status_text(), "Harvesting")
            j.steps.append({"name": "summary", "ok": False, "detail": "wait_cool: GameNotFront"})
            j.stopped_now()
            self.assertEqual(app.status_text(), "Stopped: finishing up")
            j.end("failed")
            app.game.game_lock.release()
            self.assertEqual(app.status_text(), "Stopped at: summary")
            self.assertEqual(app.icon_state(), "waiting")
            j.finished -= tray.STOPPED_SECS + 1
            self.assertEqual(app.status_text(), "Waiting for the planner")

    def test_menu_stays_above_the_taskbar(self):
        """5 Dec: the menu opened at the cursor on the taskbar and its bottom lines were behind it."""
        work = (0, 0, 2560, 1392)   # a 2560 x 1440 monitor, its taskbar 48 px at the bottom
        x, y, f = tray.menu_anchor(2400, 1420, work)   # a click on the icon, bottom right
        self.assertEqual((x, y), (2400, 1392))
        self.assertTrue(f & tray.TPM_BOTTOMALIGN and f & tray.TPM_RIGHTALIGN)
        x, y, f = tray.menu_anchor(100, 20, (0, 48, 1920, 1080))   # a taskbar at the top, the icon at the left
        self.assertEqual((x, y, f), (100, 48, 0))
        x, y, f = tray.menu_anchor(-1900, 1050, (-1920, 0, -1000, 1040))   # a second monitor on the left
        self.assertEqual((x, y), (-1900, 1040))
        self.assertEqual(f, tray.TPM_BOTTOMALIGN)

    def test_menu(self):
        app = self.make()
        texts = [i.text for i in app.menu()]
        for t in ("Open the planner", "Check for updates", "Start with Windows", "Quit"):
            self.assertIn(t, texts)
        self.item(app, "Open the planner").action()
        self.assertEqual(self.opened, ["https://x.test/#pair=c0de"])
        i = self.item(app, "Start with Windows")
        self.assertFalse(i.checked)
        i.action()
        self.assertTrue(self.item(app, "Start with Windows").checked)
        self.item(app, "Copy the token").action()
        self.assertEqual(app.backend.copied, "t0k3n")

    def test_start_with_windows_refused(self):
        app = self.make(autostart=autostart.Autostart("h.exe", reg=FakeReg(deny=True)))
        self.item(app, "Start with Windows").action()
        self.assertIn("did not allow", app.backend.notes[-1])
        self.assertFalse(self.item(app, "Start with Windows").checked)

    def test_check_for_updates_says_how_it_ended(self):
        app = self.make()
        u = app.updater
        u.checks = 1
        self.item(app, "Check for updates").action()
        self.assertTrue(u.wake.is_set())
        app.tick()
        self.assertEqual(app.backend.notes, [])     # not checked yet
        u.checks = 2
        app.tick()
        self.assertIn("is the newest", app.backend.notes[-1])
        app.tick()
        self.assertEqual(len(app.backend.notes), 1)  # said once
        u.checks = 1
        self.item(app, "Check for updates").action()
        u.checks, u.error = 2, "check: no answer"
        app.tick()
        self.assertIn("Could not check", app.backend.notes[-1])

    def test_install_when_automatic_updates_are_off(self):
        app = self.make()
        app.updater.auto, app.updater.av = False, {"version": "0.3.0"}
        self.item(app, "Install version 0.3.0").action()
        self.assertEqual(app.updater.installs, 1)

    def test_quit(self):
        app = self.make()
        self.item(app, "Quit").action()
        self.assertTrue(app.quit and app.stop.is_set())
        self.assertEqual(app.backend.asked, [])

    def test_quit_mid_harvest_asks(self):
        for yes in (False, True):
            app = self.make(backend=FakeBackend(yes))
            app.game.current = types.SimpleNamespace(kind="harvest", status="running")
            app.game.game_lock.acquire()
            self.item(app, "Quit").action()
            self.assertEqual(len(app.backend.asked), 1)
            self.assertEqual((app.quit, app.stop.is_set()), (yes, yes))

    def test_greeting(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "config.json")
            app = self.make(cfg={"token": "t"}, cfg_path=p)
            app.updater.updated = {"from": "0.2.8", "to": "0.2.9", "at": time.time()}
            self.assertRegex(app.greeting(), r"^Helper updated to v0\.2\.9\. The helper runs here")
            with open(p) as f:
                self.assertTrue(json.load(f)["tray_hint"])  # said once
            self.assertEqual(app.greeting(), "Helper updated to v0.2.9.")
            app.updater.updated["at"] -= 3600
            self.assertIsNone(app.greeting())

    def test_no_icon_still_serves(self):
        class Broken(FakeBackend):
            def run(self):
                raise OSError("no taskbar")
        app = self.make(backend=Broken())
        threading.Timer(0.2, app.stop.set).start()
        err = io.StringIO()
        with unittest.mock.patch("sys.stderr", err):
            self.assertEqual(app.run(open_first=False), 0)   # waited for the stop, then returned
        self.assertIn("no icon", err.getvalue())
        self.assertFalse(app.quit)                           # the updater's stop, not the player's

    def test_windows_gets_the_icon_source_gets_the_window(self):
        from . import window
        args = (None, types.SimpleNamespace(activity=Activity()), {}, 8766, "https://x.test/")
        self.assertIs(type(window.make_window(*args)), window.StatusWindow)
        with unittest.mock.patch.object(window.config, "FROZEN", True), \
                unittest.mock.patch.object(window.os, "name", "nt"), \
                unittest.mock.patch.object(tray.TrayApp, "__init__", lambda self, *a, **k: None):
            self.assertIs(type(window.make_window(*args)), tray.TrayApp)

    def test_icon_file(self):
        for path in tray.ICONS.values():  # every state's icon is a Windows .ico the .exe carries
            with open(path, "rb") as f:
                self.assertEqual(f.read(4), b"\0\0\1\0", path)


class ConnectTests(unittest.TestCase):
    def test_page_connecting_asks_for_an_update_check(self):
        calls = []
        a = Activity()
        a.on_connect = lambda: calls.append(1)
        a.seen("https://x.test")
        a.seen("https://x.test")
        self.assertEqual(len(calls), 1)       # a page that keeps asking is one connection
        a.last_seen -= 1000
        a.seen("https://x.test")
        self.assertEqual(len(calls), 2)       # it came back

    def updater(self, clock):
        d = tempfile.mkdtemp(prefix="bxp-connect-")
        self.addCleanup(shutil.rmtree, d, True)
        return update.Updater({}, None, os.path.join(d, update.EXE), threading.Lock(), active=True, clock=clock)

    def test_checks_at_most_every_few_minutes(self):
        now = [10000.0]
        u = self.updater(lambda: now[0])
        u.state["checked_at"] = now[0] - 10
        u.site_connected()
        self.assertFalse(u.wake.is_set())
        now[0] += update.CONNECT_EVERY
        u.phase = "downloading"
        u.site_connected()
        self.assertFalse(u.wake.is_set())
        u.phase = "idle"
        u.site_connected()
        self.assertTrue(u.wake.is_set())
        self.assertLessEqual(update.CHECK_EVERY, 30 * 60)

    def test_check_now_names_the_check_to_wait_for(self):
        u = self.updater(time.time)

        def fails(url, etag=None):
            raise update.UpdateError("offline")
        u.get = fails
        n = u.check_now()
        self.assertTrue(u.wake.is_set())
        self.assertFalse(u.checks > n)
        with self.assertRaises(update.UpdateError):
            u.check()
        self.assertTrue(u.checks > n)  # it ended, also when it failed


class ExeOutputTests(unittest.TestCase):
    """packaging/helper_exe.py: the windowed .exe's log, console and quiet child programs."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("helper_exe", os.path.join(ROOT, "packaging", "helper_exe.py"))
        cls.exe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.exe)

    def test_which_starts_are_in_the_tray(self):
        for args in ([], ["--window"], ["--window", "--updated-from", "0.2.8"], ["--open", "--window"]):
            self.assertTrue(self.exe.in_tray(args), args)
        for args in (["status"], ["--setup"], ["serve", "--port", "1"], ["harvest-check"]):
            self.assertFalse(self.exe.in_tray(args), args)

    def test_log(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, self.exe.LOG)
            with open(p, "wb") as f:
                f.write(b"x" * (self.exe.LOG_MAX + 1))
            with unittest.mock.patch.object(self.exe.config, "HOME_DIR", d), \
                    unittest.mock.patch.object(sys, "stdout", None), unittest.mock.patch.object(sys, "stderr", None):
                self.assertFalse(self.exe.set_up_output(["--window"]))
                print("hello")
                sys.stderr.write("trouble\n")
                sys.stdout.close()
            with open(p) as f:
                self.assertEqual(f.read(), "hello\ntrouble\n")
            self.assertTrue(os.path.exists(p + ".old"))

    def test_redirected_output_is_left_alone(self):
        before = (sys.stdout, sys.stderr)
        self.assertFalse(self.exe.set_up_output(["status"]))
        self.assertEqual((sys.stdout, sys.stderr), before)

    def test_one_redirected_stream_keeps_its_place(self):
        """`ballxpit-helper.exe status > out.txt`: stdout is the file, stderr is nowhere; no console, no lost output."""
        out = io.StringIO()
        with unittest.mock.patch.object(sys, "stdout", out), unittest.mock.patch.object(sys, "stderr", None):
            self.assertFalse(self.exe.set_up_output(["status"]))
            self.assertIs(sys.stdout, out)
            self.assertIs(sys.stderr, out)

    def test_nothing_holds_a_program_that_was_swapped(self):
        def never(*a):
            self.fail("waited for a key")
        with unittest.mock.patch("builtins.input", never):
            with unittest.mock.patch.object(self.exe.config, "UPDATED", True):
                self.exe.trouble(0, True)
            with unittest.mock.patch.object(sys, "argv", ["x", "serve", "--updated-from", "0.2.9"]):
                self.exe.trouble(3, True)
        with unittest.mock.patch("builtins.input") as key, unittest.mock.patch.object(sys, "argv", ["x", "status"]):
            self.exe.trouble(0, True)
        key.assert_called_once()

    def test_quiet_children(self):
        sp, seen = self.exe.subprocess, []
        with unittest.mock.patch.object(sp.Popen, "__init__",
                                        lambda self, *a, **k: seen.append(k.get("creationflags"))), \
                unittest.mock.patch.multiple(sp, create=True, CREATE_NO_WINDOW=8, CREATE_NEW_CONSOLE=16,
                                             DETACHED_PROCESS=32):
            self.exe.quiet_children()
            for flags in ({}, {"creationflags": 16}, {"creationflags": 512}):
                sp.Popen.__init__(sp.Popen.__new__(sp.Popen), ["x"], **flags)
        self.assertEqual(seen, [8, 16, 520])  # quiet, its own console as asked, quiet with its own flag kept


@unittest.skipIf(os.name == "nt", "stands in for bxp with a script")
class EngineTests(unittest.TestCase):
    CAPS = "if sys.argv[1] == 'caps':\n    print(json.dumps({'preview': 1, 'rules': []})); sys.exit()\n"

    def use(self, body):
        """A script in bxp's place."""
        d = tempfile.mkdtemp(prefix="bxp-engine-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "bxp")
        with open(p, "w") as f:
            f.write(f"#!{sys.executable}\nimport sys, json\n" + body)
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
        for name, value in (("path", lambda: p), ("_caps", {}), ("GAMEDATA", __file__)):
            m = unittest.mock.patch.object(engine, name, value)
            m.start()
            self.addCleanup(m.stop)

    def test_missing(self):
        with unittest.mock.patch.object(engine, "path", lambda: "/nowhere/bxp"):
            self.assertIn("is missing", engine.problem())

    def test_old_build(self):
        self.use("print(json.dumps({'protocol': 2}))")
        self.assertIn("older build", engine.problem())

    def test_build_that_does_not_run(self):
        self.use("sys.exit(3)")
        self.assertIn("does not run", engine.problem())

    def test_preview(self):
        self.use(self.CAPS + "print(json.dumps({'ready': True, 'cells': [[1, 2]], 'names': ['a#1']}), flush=True)\n"
                 "for line in sys.stdin:\n    x, a = map(float, line.split())\n"
                 "    print(json.dumps({'error': 'bad'} if a < 0 else {'pts': [[x, a]], 'red': a > 90}), flush=True)\n")
        with engine.Preview(__file__) as p:
            self.assertEqual(p.cells, {(1, 2)})
            self.assertEqual(p(1.5, 91)["red"], True)
            self.assertEqual(p(1.5, 45), {"pts": [[1.5, 45.0]], "red": False})
            with self.assertRaisesRegex(engine.EngineError, "bad"):
                p(1, -1)
        self.assertIsNotNone(p.proc.poll())  # ended with the job

    def test_preview_too_slow_is_dropped(self):
        self.use(self.CAPS + "import time\nprint(json.dumps({'ready': True, 'cells': [], 'names': []}), flush=True)\n"
                 "for line in sys.stdin:\n    time.sleep(1)\n    print(json.dumps({'pts': []}), flush=True)\n")
        with engine.Preview(__file__) as p:
            with unittest.mock.patch.object(engine, "TIMEOUT", 0.1):
                with self.assertRaisesRegex(engine.EngineError, "no answer"):
                    p(1, 2)
            with self.assertRaisesRegex(engine.EngineError, "was stopped"):  # never the late answer
                p(3, 4)

    def test_preview_that_dies(self):
        self.use(self.CAPS + "sys.stderr.write('panicked'); sys.exit(1)")
        with self.assertRaisesRegex(engine.EngineError, "panicked"):
            engine.Preview(__file__)

    def test_preview_that_cannot_build_the_town(self):
        self.use(self.CAPS + "print(json.dumps({'error': 'no town'}), flush=True)")
        with self.assertRaisesRegex(engine.EngineError, "no town"):
            engine.Preview(__file__)

    def test_failed_run_says_why(self):
        self.use(self.CAPS + "sys.stderr.write('no such save'); sys.exit(2)")
        with self.assertRaisesRegex(engine.EngineError, "no such save"):
            engine.run(["forecast"], 10)

    def test_a_harvest_without_the_engine_is_refused(self):
        try:
            from . import harvest
        except ImportError:
            self.skipTest("no NumPy/SciPy/Pillow")
        from .jobs import save_layout
        with unittest.mock.patch.object(engine, "problem", lambda: "the Rust engine (bxp) is missing"):
            with self.assertRaisesRegex(save_layout.SaveError, "cannot harvest: the Rust engine"):
                harvest.validate({"launch_exact": {"x": 17.0, "aim": [0.0, 1.0]}}, harvest.options({}))

    def test_the_helper_never_imports_the_python_simulator(self):
        for f in ("harvest.py", "now.py", "harvest_check.py", "engine.py", "jobs.py", "server.py"):
            with open(os.path.join(ROOT, "helper", f), encoding="utf-8") as fh:
                self.assertNotRegex(fh.read(), r"(?m)^\s*(import|from) .*\b(harvest_sim|layout|economy|gatherer_hut)\b")


BENT_FRAMES = os.path.join(ROOT, "data", "fixtures", "harvest", "bent-frames.json")


@unittest.skipUnless(os.path.exists(BENT_FRAMES), "no harvest fixture frames (the public export leaves them out)")
class EngineFrameTests(unittest.TestCase):
    """Live aim frames (3 Dec) whose launch the game recorded, read against the engine's predicted preview as the harvest
    job does. 0649 and 0700: the bounce line runs on into the pit; with the line cut at 2 units they read +0.3."""

    def test_reads_the_recorded_launch(self):
        from . import harvest  # noqa: F401  (tools/ on the path)
        import harvest_aim as ha
        import harvest_model as hm
        with open(BENT_FRAMES) as f:
            frames = {x["name"]: x for x in json.load(f)["frames"]}
        for name in ("0446", "0649", "0700"):
            f = frames[name]
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "save.json")
                with open(p, "w") as fh:
                    json.dump(ha.fixture_town(f["town"]), fh)
                with engine.Preview(p) as predict:
                    read = ha.read_bent(os.path.join(ha.FIX_DIR, f["frame"]), hm.view_calib(hm.load_model(),
                                        f["zoom_dist"]), predict, f["x_world"], f["angle"])
            ok, msg, _ = ha.check_bent(read, f["x_world"], f["angle"])
            self.assertTrue(ok, f"{name}: {msg}")
            if name != "0446":  # 2 + 2 dots: read only to its own sigma (0.7)
                self.assertLess(abs(read["dangle"]), 0.15, f"{name}: {msg}")


if __name__ == "__main__":
    unittest.main()
