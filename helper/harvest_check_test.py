"""harvest-check and the harvest request on a helper built without the harvest files (packaging/helper.spec)."""
import builtins
import io
import json
import os
import unittest
import unittest.mock

from . import harvest_check
from .config import ROOT

FRAME = os.path.join(ROOT, "data", "fixtures", "harvest", "aim127.png")
PINNED_SAVE_FILE = os.path.join(ROOT, "data", "fixtures", "save-2dec-1554", "meta1.yankai")


def _no(name):
    """An __import__ that fails for NAME, as a build without it does."""
    real = builtins.__import__

    def imp(n, *a, **k):
        if n == name or n.startswith(name + "."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return real(n, *a, **k)
    return imp


class HarvestCheckTests(unittest.TestCase):
    def run_check(self, frame=None):
        out = io.StringIO()
        code = harvest_check.main(frame, out=out)
        return code, json.loads(out.getvalue())

    @unittest.skipUnless(os.path.exists(FRAME), "no harvest fixture frame")
    def test_reads_a_frame(self):
        code, rep = self.run_check(FRAME)
        self.assertEqual(code, 0, rep)
        self.assertTrue(rep["camera_check"]["ok"], rep)
        self.assertGreater(rep["templates"], 0)
        self.assertEqual(set(rep["versions"]), {"numpy", "scipy", "pillow"})

    @unittest.skipUnless(os.path.exists(FRAME), "no harvest fixture frame")
    def test_a_missing_template_or_calibration_fails_the_check(self):
        import shutil
        import tempfile
        ref = os.path.join(ROOT, "data", "ref")
        with tempfile.TemporaryDirectory() as d:
            copy = os.path.join(d, "ref")
            shutil.copytree(ref, copy, ignore=shutil.ignore_patterns("user", "run", "rearrange_view.png"))
            self.assertEqual(harvest_check.missing_files(copy, ()), [])
            for n in ("harvest_clock.png", "pause_title.png", os.path.join("town", "free.png")):
                os.remove(os.path.join(copy, n))
            shutil.rmtree(os.path.join(copy, "standard-view"))
            self.assertEqual(harvest_check.missing_files(copy, (os.path.join(d, "harvest-model.json"),)),
                             ["harvest-model.json", "standard-view/", "harvest_clock.png", "pause_title.png",
                              "town/free.png"])

    def test_small_build_says_what_is_missing(self):
        # numpy is the first import, so this holds with or without the packages installed (the public CI has none)
        with unittest.mock.patch("builtins.__import__", _no("numpy")):
            code, rep = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("built without the harvest's screen reading: numpy", rep["error"])

    def test_harvest_request_on_a_small_build_is_a_400_not_a_500(self):
        """start_harvest turns a missing package into SaveError (the server's 400 with the message)."""
        import sys
        import helper
        from .jobs import Game, save_layout
        # as on a fresh start: helper.harvest not loaded yet (the package attribute too, or `from . import` finds it)
        saved = sys.modules.pop("helper.harvest", None)
        attr = helper.__dict__.pop("harvest", None)
        try:
            with unittest.mock.patch("builtins.__import__", _no("numpy")):
                with self.assertRaises(save_layout.SaveError) as cm:
                    Game.start_harvest(unittest.mock.Mock(), {"launch_exact": {}})
        finally:
            sys.modules.pop("helper.harvest", None)
            if saved is not None:
                sys.modules["helper.harvest"] = saved
            if attr is not None:
                helper.harvest = attr
        self.assertIn("cannot run the harvest", str(cm.exception))
        self.assertIn("pip install", str(cm.exception))  # plain Python: what to install
        self.assertIn("numpy", str(cm.exception))


class ToolScriptTests(unittest.TestCase):
    """packaging/helper_exe.py: in the .exe, `[sys.executable, ROOT/tools/X.py, ...]` runs the bundled tool X."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("helper_exe", os.path.join(ROOT, "packaging", "helper_exe.py"))
        cls.exe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.exe)

    def test_which_arguments_name_a_tool(self):
        t = self.exe.tool_script
        self.assertEqual(t([os.path.join("C:\\x\\_MEI1", "tools", "decode_save.py"), "a"]), "decode_save")
        self.assertEqual(t([os.path.join("X", "TOOLS", "decode_save.py")]), "decode_save")  # any case (Windows)
        self.assertIsNone(t([os.path.join("tools", "layout_now.py")]))  # the .exe does not search (helper/now.py)
        self.assertIsNone(t([os.path.join("elsewhere", "decode_save.py")]))          # not a tools folder
        self.assertIsNone(t([os.path.join("tools", "harvest_aim.py")]))               # not a script the helper runs
        self.assertIsNone(t([os.path.join("tools", "evil.py")]))
        self.assertIsNone(t(["harvest", "plan.json"]))
        self.assertIsNone(t([]))

    @unittest.skipUnless(os.path.exists(PINNED_SAVE_FILE), "no pinned save fixture (the public export leaves it out)")
    def test_decode_save_runs_through_the_entry_point(self):
        import sys
        import tempfile
        save = PINNED_SAVE_FILE
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "save.json")
            argv = sys.argv[:]
            try:
                code = self.exe.run_tool("decode_save", [os.path.join(ROOT, "tools", "decode_save.py"), save,
                                                         "--out", out])
            finally:
                sys.argv = argv
            self.assertIn(code, (0, None))
            with open(out) as f:
                self.assertTrue(json.load(f)["buildings"])

    def test_tool_exit_code_passes_through(self):
        import sys
        argv = sys.argv[:]
        try:
            code = self.exe.run_tool("decode_save", [os.path.join(ROOT, "tools", "decode_save.py"), "--no-such-flag"])
        finally:
            sys.argv = argv
        self.assertEqual(code, 2)

    def test_tool_exit_message_is_printed(self):
        """SystemExit("NO PLAN: ...") from a tool: Python prints the text and exits 1, and so does the .exe."""
        import contextlib
        import sys
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "bxp_exit_probe.py"), "w") as f:
                f.write('raise SystemExit("NO PLAN: probe")\n')
            sys.path.insert(0, d)
            argv, err = sys.argv[:], io.StringIO()
            try:
                with contextlib.redirect_stderr(err):
                    code = self.exe.run_tool("bxp_exit_probe", [os.path.join(d, "tools", "bxp_exit_probe.py")])
            finally:
                sys.argv = argv
                sys.path.remove(d)
                sys.modules.pop("bxp_exit_probe", None)
        self.assertEqual(code, 1)
        self.assertIn("NO PLAN: probe", err.getvalue())


class FrozenPathsTests(unittest.TestCase):
    def test_now_records_go_beside_the_exe(self):
        """In the .exe, ROOT is the unpacked bundle (deleted on exit): Harvest now keeps its records beside it."""
        import importlib
        from . import config, now
        frozen = config.FROZEN
        try:
            config.FROZEN = True
            importlib.reload(now)
            self.assertEqual(now.NOW_DIR, os.path.join(config.HOME_DIR, "now"))
        finally:
            config.FROZEN = frozen
            importlib.reload(now)
        self.assertEqual(now.NOW_DIR, os.path.join(ROOT, "data", "now"))

    def test_rel_inside_outside_and_another_drive(self):
        import sys
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import ntpath
        import paths
        self.assertEqual(paths.rel(os.path.join(ROOT, "data", "now", "x"), ROOT), os.path.join("data", "now", "x"))
        outside = os.path.join(os.path.dirname(ROOT), "elsewhere", "now")
        self.assertEqual(paths.rel(outside, ROOT), outside)
        with unittest.mock.patch.object(paths, "os", unittest.mock.Mock(path=ntpath, pardir="..", sep="\\")):
            self.assertEqual(paths.rel("D:\\helper\\now\\x", "C:\\Temp\\_MEI1"), "D:\\helper\\now\\x")  # raised before
            self.assertEqual(paths.rel("C:\\Temp\\_MEI1\\data\\x", "C:\\Temp\\_MEI1"), "data\\x")

    def test_exe_refuses_the_search_before_touching_the_game(self):
        """ballxpit-helper.exe does not search (layout.py's process pools need fork): `now` without a plan stops first."""
        from . import config, now

        class Stop(Exception):
            pass
        job = unittest.mock.Mock()
        job.fail.side_effect = Stop
        game = unittest.mock.Mock()
        frozen = config.FROZEN
        try:
            now.FROZEN = True
            with self.assertRaises(Stop):
                now.run(game, job, None, {}, search={"seconds": 1})
        finally:
            now.FROZEN = frozen
        self.assertEqual(job.fail.call_args[0][0], "search")
        self.assertIn("does not search", job.fail.call_args[0][1])
        self.assertEqual(game.mock_calls, [], "the game was not touched")
