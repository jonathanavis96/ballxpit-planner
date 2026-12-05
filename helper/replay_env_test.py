"""The replay check's bxp is told where this helper's game data is, whatever the process inherited
(`python3 -m unittest helper.replay_env_test`).

v0.2.52, job 20261205-235215-harvest-df4bf4: "bxp.exe trace ... returned non-zero exit status 101". v0.2.51's replay
check had put BXP_REPO (its own unpacked folder) into os.environ with setdefault; the helper then updated itself and
started v0.2.52 with that environment (update.spawn_exe), so v0.2.52's setdefault kept the old value and its bxp
panicked on "gamedata.json: NotFound" in a folder deleted when v0.2.51 closed. The forecast never saw it: engine.run
passes BXP_REPO explicitly.
"""
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from . import replaycheck, update
from .config import ROOT

STALE = os.path.join(tempfile.gettempdir(), "_MEI_closed_helper_gone")
BXP = os.path.join(ROOT, "engine-rs", "target", "release", "bxp" + (".exe" if os.name == "nt" else ""))


class StaleRepo(unittest.TestCase):
    def setUp(self):
        self.saved = os.environ.get("BXP_REPO")

    def tearDown(self):
        if self.saved is None:
            os.environ.pop("BXP_REPO", None)
        else:
            os.environ["BXP_REPO"] = self.saved

    def test_bxp_gets_this_helpers_game_data(self):
        os.environ["BXP_REPO"] = STALE
        with mock.patch.object(replaycheck.subprocess, "run") as run:
            replaycheck._NoWindow().run(["bxp", "trace", "--request", "r.json"], check=True, cwd=ROOT)
        k = run.call_args.kwargs
        self.assertEqual(k["env"]["BXP_REPO"], ROOT)
        self.assertEqual(k["stderr"], subprocess.PIPE)   # a failure keeps bxp's own message
        self.assertEqual(os.environ["BXP_REPO"], STALE)  # the process's own environment is not touched

    def test_the_check_sets_nothing_in_the_environment(self):
        os.environ.pop("BXP_REPO", None)
        tc = replaycheck._tools()
        with mock.patch.object(tc, "exact_workers", return_value={}), \
                mock.patch.object(tc, "replay_gold", return_value=None), mock.patch.object(tc, "load", return_value={}):
            replaycheck.exact("x", ROOT, bxp=BXP)
            replaycheck.gold("x", ROOT, bxp=BXP)
        self.assertNotIn("BXP_REPO", os.environ)   # an updated helper would inherit it

    def test_error_says_what_bxp_said(self):
        e = subprocess.CalledProcessError(101, [BXP, "trace", "--request", "r.json"],
                                          stderr=b"thread 'main' panicked at cli\\src\\main.rs:70:67:\r\n"
                                                 b"gamedata.json: Os { code: 3, kind: NotFound }\r\n")
        why = replaycheck._why(e)
        self.assertTrue(why.startswith("bxp trace failed (101): "), why)
        self.assertIn("gamedata.json: Os { code: 3, kind: NotFound }", why)
        self.assertEqual(replaycheck._why(ValueError("x")), "ValueError: x")

    @unittest.skipUnless(os.access(BXP, os.X_OK), "engine-rs is not built (cargo build --release -p bxp-cli)")
    def test_real_bxp_with_a_stale_variable(self):
        os.environ["BXP_REPO"] = STALE
        with tempfile.TemporaryDirectory() as d:
            req, out = os.path.join(d, "req.json"), os.path.join(d, "out.json")
            with open(req, "w") as f:
                f.write('{"cases": []}')   # bxp trace reads gamedata.json before any case
            replaycheck._NoWindow().run([BXP, "trace", "--request", req, "--out", out], check=True, cwd=d, timeout=60)
            with open(out) as f:
                self.assertEqual(f.read().strip(), '{"cases":[]}')


class UpdateEnv(unittest.TestCase):
    def test_new_helper_does_not_inherit_bxp_repo(self):
        with mock.patch.object(update.subprocess, "Popen") as popen:
            update.spawn_exe(os.path.join(ROOT, "helper.exe"), ["serve"], {"BXP_REPO": STALE, "KEEP": "1"})
        env = popen.call_args.kwargs["env"]
        self.assertNotIn("BXP_REPO", env)
        self.assertEqual(env["KEEP"], "1")
        self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")


if __name__ == "__main__":
    unittest.main()
