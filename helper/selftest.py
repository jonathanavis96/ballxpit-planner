"""`python3 -m helper selftest`: the write path and the HTTP service against FakeHost, never a real game PC.

Uses a copy of a real save (data/raw/save, else the newest data/backups/*/) in a temporary folder.
"""
import json
import math
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from . import host as hostmod
from .config import DEFAULTS, ROOT
from .fakehost import ACCOUNT, FakeHost, fake_sha
from .host import TMP_SUFFIX
from .jobs import Busy, Game, cloud_sha, parse_vdf, save_layout
from . import server as servermod
from . import window as windowmod
from .server import make_server

SAVE_FILES = ("meta1.yankai", "meta1_backup.yankai", "saveslotinfo.balls")


def find_save_src():
    cands = [os.path.join(ROOT, "data", "raw", "save")]
    bdir = os.path.join(ROOT, "data", "backups")
    if os.path.isdir(bdir):
        cands += [os.path.join(bdir, d) for d in sorted(os.listdir(bdir), reverse=True)]
    for c in cands:
        if all(os.path.isfile(os.path.join(c, f)) for f in SAVE_FILES):
            return c
    raise unittest.SkipTest("no save to test with (data/raw/save or data/backups/*)")


# A fixed save folder (the backup of 2 Dec 15:54, written after the 15:30 launch from x 22.1809 at 126.496: the
# launch the harvest fixtures show, drawn white in this town) for the tests that need that very launch to draw white.
# The newest data/backups save changes with every live job, and three of the nine on 3 Dec draw it red.
PINNED_SAVE = os.path.join(ROOT, "data", "fixtures", "save-2dec-1554")


def free_move_plan(data):
    root = save_layout.parse(data)
    cur = save_layout.current_layout(root)
    bid, pos = save_layout.find_free_move(root, cur)
    return {"final": [{"id": bid, "pos": list(pos)}]}, bid, pos


class Base(unittest.TestCase):
    game_side = False
    save_src = None  # a save folder to test with; None: find_save_src() (data/raw/save, else the newest backup)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-selftest-")
        self.fake = FakeHost(self.save_src or find_save_src(), root=os.path.join(self.tmp, "pc"), game_side_backups=self.game_side,
                             running=True)
        self.cfg = dict(DEFAULTS, mode="fake", token="t0k3n", cloud_wait=0.3, confirm_wait=0,
                        backup_dir=os.path.join(self.tmp, "backups"))
        self.game = Game(self.cfg, self.fake, sleep=lambda s: time.sleep(0.01),
                         jobs_dir=os.path.join(self.tmp, "jobs"))
        with open(self.fake.meta(), "rb") as f:
            self.orig = f.read()
        self.orig_sha = hostmod.sha1_bytes(self.orig)
        self.backup_sha = fake_sha(os.path.join(self.fake.save_dir, "meta1_backup.yankai"))
        self.plan, self.bid, self.pos = free_move_plan(self.orig)
        # every job that quits a running game saves through the pause menu first (data/ref templates, the pretend
        # game's pause menu and confirm are the live captures of 2 Dec 19:27-19:28)
        from . import pause
        self._pause_config = pause.CONFIG

    def tearDown(self):
        from . import pause
        pause.CONFIG = self._pause_config
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_job(self, job):
        job.thread.join(120)  # hang detection only: the refit test takes ~25 s alone, more on a busy machine
        self.assertFalse(job.thread.is_alive(), "job hung")
        return job.to_json()

    def apply(self, plan=None, relaunch=True):
        return self.run_job(self.game.start_apply(plan or self.plan, relaunch))

    def failed_at(self, j):
        bad = [s for s in j["steps"] if not s["ok"]]
        return bad[0]["name"] if bad else None

    def assert_untouched(self):
        # untouched by the helper: as the game itself last wrote it (the pretend game saves on the way to the menu)
        self.assertEqual(fake_sha(self.fake.meta()), self.fake.own_sha, "meta1.yankai must be untouched")
        self.assertFalse([f for f in os.listdir(self.fake.save_dir) if f.endswith(TMP_SUFFIX)], "temp file left")


class ApplyTests(Base):
    def test_apply_happy_path(self):
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([s["name"] for s in j["steps"]],
                         ["save through the pause menu", "quit the game", "game closed", "Steam Auto-Cloud in sync",
                          "back up the save folder",
                          "build the new save", "re-check before replacing", "write the save", "launch the game",
                          "main menu", "click Continue", "town loaded"])
        with open(self.fake.meta(), "rb") as f:
            new = f.read()
        self.assertEqual(save_layout.current_layout(save_layout.parse(new))[self.bid], tuple(self.pos))
        self.assertEqual(len(new), len(self.orig) + 1)  # the game's own save on the way out (+1 byte in the fake)
        self.assertEqual(fake_sha(os.path.join(self.fake.save_dir, "meta1_backup.yankai")), self.backup_sha,
                         "meta1_backup.yankai must stay as the game wrote it")
        b = os.path.join(self.cfg["backup_dir"], j["result"]["backup"])
        sums = dict(ln.split() for ln in open(os.path.join(b, "SHA1SUMS.txt")))
        self.assertEqual(sums["meta1.yankai"], self.fake.own_sha)  # the backup holds the game's own fresh save
        for name, sha in sums.items():
            self.assertEqual(fake_sha(os.path.join(b, name)), sha)
        self.assertTrue(os.path.exists(os.path.join(b, "plan.json")))
        self.assertTrue(j["screenshot"])
        self.assertTrue(j["result"]["written"])
        self.assertEqual([e for e in self.fake.events if isinstance(e, str)][:1], ["quit"])
        self.assertLess(self.fake.events.index(("step", "key", "ESCAPE", 600)), self.fake.events.index("quit"))
        self.assertTrue(self.fake.running, "game relaunched")
        self.assertFalse([f for f in os.listdir(self.fake.save_dir) if f.endswith(TMP_SUFFIX)])
        if self.game_side:
            gb = os.path.join(self.fake.game_backup_root(), j["result"]["backup"])
            self.assertEqual(fake_sha(os.path.join(gb, "meta1.yankai")), self.fake.own_sha)

    def test_no_relaunch(self):
        j = self.apply(relaunch=False)
        self.assertEqual(j["status"], "done")
        self.assertNotIn("launch", self.fake.events)

    def test_game_will_not_quit(self):
        self.fake.quit_works = False
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "quit the game"))
        self.assert_untouched()
        self.assertFalse(os.path.isdir(self.cfg["backup_dir"]) and os.listdir(self.cfg["backup_dir"]))

    def test_cloud_out_of_sync(self):
        self.fake.running = False
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "Steam Auto-Cloud in sync"))
        self.assert_untouched()

    def test_cloud_syncs_after_a_wait(self):
        self.fake.sync_on_exit = False
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        self.fake.cache_read_hook = lambda n: self.fake.sync_cache() if n == 4 else None
        j = self.apply()
        self.assertEqual(j["status"], "done", j["steps"])

    def test_cloud_check_off(self):
        self.cfg["cloud_check"] = False
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        j = self.apply()
        self.assertEqual(j["status"], "done", j["steps"])

    def test_two_caches_pick_the_save_account(self):
        self.fake.write_cache({"meta1.yankai": "e" * 40}, account="999")
        j = self.apply()
        self.assertEqual(j["status"], "done", j["steps"])

    def test_two_caches_no_account_refused(self):
        self.fake.write_cache({"meta1.yankai": "e" * 40}, account="999")
        os.remove(os.path.join(self.fake.save_dir, "steam_autocloud.vdf"))
        j = self.apply()
        self.assertEqual(self.failed_at(j), "Steam Auto-Cloud in sync")
        self.assert_untouched()

    def test_upload_hash_mismatch(self):
        self.fake.corrupt_upload = True
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "write the save"))
        self.assertIn("upload hash mismatch", j["steps"][-1]["detail"])
        self.assert_untouched()
        self.assertNotIn("launch", self.fake.events)

    def test_writer_refuses_overlap(self):
        root = save_layout.parse(self.orig)
        cur = save_layout.current_layout(root)
        a, b = sorted(cur)[:2]
        j = self.apply({"final": [{"id": a, "pos": list(cur[b])}]})
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "build the new save"))
        self.assertIn("overlaps", j["steps"][-1]["detail"])
        self.assert_untouched()

    def test_game_started_meanwhile(self):
        # game_running calls: 1 quit check, 2 closed check, 3 re-check before replacing
        self.fake.running_hook = lambda n: True if n == 3 else None
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "re-check before replacing"))
        self.assert_untouched()

    def test_save_changed_meanwhile(self):
        def hook(n):
            if n == 3:
                with open(self.fake.meta(), "r+b") as f:
                    f.seek(100)
                    b = f.read(1)
                    f.seek(100)
                    f.write(bytes([b[0] ^ 1]))
        self.fake.running_hook = hook
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "re-check before replacing"))

    def test_menu_never_shows(self):
        self.fake.menu_shows = False
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "main menu"))
        self.assertTrue(j["result"]["written"])
        self.assertTrue(j["result"]["save_changed"])
        self.assertTrue(j["screenshot"])

    def test_load_error_in_player_log(self):
        self.fake.load_error = True
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "town loaded"))

    def test_game_fell_back_to_backup(self):
        self.fake.loads_backup = True
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "town loaded"))

    def test_bad_plans_rejected_before_anything(self):
        for plan in ({}, {"final": "x"}, {"final": [{"id": "3", "pos": [1, 2, 0]}]},
                     {"final": [{"id": True, "pos": [1, 2, 0]}]}, {"final": [{"id": 3, "pos": [1, 2]}]},
                     {"final": [{"id": 3, "pos": [1.5, 2, 0]}]}, [1, 2]):
            with self.assertRaises(save_layout.SaveError, msg=str(plan)):
                self.game.start_apply(plan)
        self.assertEqual(self.fake.events, [])

    def test_busy(self):
        gate = threading.Event()
        self.fake.running_hook = lambda n: gate.wait(10) and None
        job = self.game.start_apply(self.plan)
        with self.assertRaises(Busy):
            self.game.start_apply(self.plan)
        gate.set()
        self.assertEqual(self.run_job(job)["status"], "done")

    def test_restore(self):
        j = self.apply()
        bid = j["result"]["backup"]
        self.assertNotEqual(fake_sha(self.fake.meta()), self.orig_sha)
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual(r["status"], "done", r["steps"])
        for f in SAVE_FILES:
            self.assertEqual(fake_sha(os.path.join(self.fake.save_dir, f)),
                             fake_sha(os.path.join(self.cfg["backup_dir"], bid, f)))
        self.assertLess(time.time() - os.path.getmtime(self.fake.meta()), 60, "restored files stamped now")
        snap = r["result"]["pre_restore_backup"]
        self.assertTrue(snap.endswith("-pre-restore"))
        self.assertEqual(fake_sha(os.path.join(self.cfg["backup_dir"], snap, "meta1.yankai")),
                         j["result"]["new_sha1"])

    def test_restore_tampered_backup_refused(self):
        bid = self.apply(relaunch=False)["result"]["backup"]
        with open(os.path.join(self.cfg["backup_dir"], bid, "meta1.yankai"), "r+b") as f:
            f.write(b"X")
        before = fake_sha(self.fake.meta())
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual((r["status"], self.failed_at(r)), ("failed", "check the backup"))
        self.assertEqual(fake_sha(self.fake.meta()), before)
        self.assertFalse(r["result"].get("save_changed"))

    def test_restore_relaunch_fails_after_the_save_is_back(self):
        # the backup is back in place when the menu check fails: the page must not say "nothing was written"
        bid = self.apply(relaunch=False)["result"]["backup"]
        self.fake.menu_shows = False
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual((r["status"], self.failed_at(r)), ("failed", "main menu"))
        self.assertEqual(r["result"]["restored"], bid)
        self.assertTrue(r["result"]["save_changed"])
        self.assertEqual(fake_sha(self.fake.meta()), self.fake.own_sha)

    def test_restore_fails_part_way(self):
        bid = self.apply(relaunch=False)["result"]["backup"]
        real, calls = self.fake.write_file_atomic, []

        def flaky(p, data, log=None):
            calls.append(p)
            if len(calls) == 2:
                raise hostmod.HostError("disk full")
            return real(p, data, log=log)
        self.fake.write_file_atomic = flaky
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual((r["status"], self.failed_at(r)), ("failed", "restore"))
        self.assertNotIn("restored", r["result"])
        self.assertTrue(r["result"]["save_changed"])
        self.assertEqual(len(r["result"]["restored_files"]), 1)

    def test_restore_unknown_id(self):
        for bad in ("nope", "../x", ""):
            with self.assertRaises(save_layout.SaveError):
                self.game.start_restore(bad)

    def test_check(self):
        self.fake.running = False
        r = self.game.check(self.plan)
        self.assertTrue(r["ok"])
        self.assertEqual([m["id"] for m in r["moved"]], [self.bid])
        r = self.game.check({"final": [{"id": 99999, "pos": [1, 1, 0]}]})
        self.assertFalse(r["ok"])
        self.assertIn("not in the save", r["refused"])
        self.assert_untouched()

    def test_status(self):
        s = self.game.status()
        for k in ("version", "mode", "game_running", "save_path", "save_mtime", "cloud_synced", "backups"):
            self.assertIn(k, s)
        self.assertTrue(s["game_running"])
        self.assertTrue(s["cloud_synced"])
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        self.assertFalse(self.game.status()["cloud_synced"])


class ApplyTestsGameSideBackup(ApplyTests):
    """The same, with a backup copy on the game PC too (what remote mode does)."""
    game_side = True


class UnitTests(unittest.TestCase):
    def test_vdf(self):
        from .fakehost import remotecache_text
        t = remotecache_text({"meta1_backup.yankai": "b" * 40, "meta1.yankai": "a" * 40})
        self.assertEqual(cloud_sha(t), "a" * 40)
        self.assertEqual(cloud_sha(t, "meta1_backup.yankai"), "b" * 40)
        self.assertEqual(parse_vdf('"steam_autocloud.vdf"\n{\n\t"accountid"\t\t"%s"\n}\n' % ACCOUNT),
                         {"steam_autocloud.vdf": {"accountid": ACCOUNT}})

    def test_psq_and_encode(self):
        self.assertEqual(hostmod.psq("it's"), "'it''s'")
        import base64
        s = base64.b64decode(hostmod.encode_ps("Write-Output 1")).decode("utf-16-le")
        self.assertIn("Write-Output 1", s)
        self.assertIn("ErrorActionPreference='Stop'", s)

    def test_remote_refuses_paths_outside_profile(self):
        h = hostmod.RemoteHost("nowhere")
        h._profile = r"C:\Users\p"
        self.assertEqual(h._rel_home(r"C:\Users\p\ballxpit-helper\x"), "ballxpit-helper/x")
        with self.assertRaises(hostmod.HostError):
            h._rel_home(r"C:\Windows\x")
        with self.assertRaises(hostmod.HostError):
            h._rel_home(r"C:\Users\pp\x")


EXTRAS = ("numpy", "scipy", "PIL")  # the image work (harvest job, pause menu); helper/README.md: plain Python otherwise


class BarePythonTests(Base):
    """Apply and restore on a PC with only Python installed (helper/README.md's setup): no NumPy, SciPy or Pillow.
    Run by BarePythonRunner in a child process with those imports blocked; skipped in this process."""
    def setUp(self):
        if not os.environ.get("BXP_BARE_PYTHON"):
            raise unittest.SkipTest("run by BarePythonRunner in a child process without NumPy, SciPy and Pillow")
        super().setUp()

    def test_extras_blocked(self):
        for m in EXTRAS:
            with self.assertRaises(ImportError):
                __import__(m)

    def test_apply_and_restore_with_the_game_closed(self):
        self.fake.running = False
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual((j["steps"][0]["name"], j["steps"][0]["detail"]), ("quit the game", "not running"))
        self.assertEqual(save_layout.current_layout(save_layout.parse(open(self.fake.meta(), "rb").read()))[self.bid],
                         tuple(self.pos))
        self.assertTrue(self.fake.running, "relaunched: the restore quits it (no save first)")
        r = self.run_job(self.game.start_restore(j["result"]["backup"], False))
        self.assertEqual(r["status"], "done", json.dumps(r["steps"], indent=1))
        self.assertEqual(fake_sha(self.fake.meta()), fake_sha(os.path.join(self.cfg["backup_dir"],
                                                                            j["result"]["backup"], "meta1.yankai")))

    def test_running_game_needs_the_image_packages(self):
        """The save through the pause menu reads the screen (NumPy, SciPy, Pillow). Without them the job stops before
        any key or quit, says what to install, and the save is untouched."""
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"),
                         json.dumps(j["steps"], indent=1))
        self.assertIn("pip install numpy scipy pillow", j["steps"][-1]["detail"])
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual([e for e in self.fake.events if isinstance(e, tuple) and e[:1] == ("step",)], [])
        self.assert_untouched()


class BarePythonRunner(unittest.TestCase):
    def test_bare_python(self):
        """BarePythonTests in a child process where `import numpy` (scipy, PIL) fails, as on a plain Python install."""
        import subprocess
        import sys
        code = ("import importlib.abc, sys\n"
                "class Block(importlib.abc.MetaPathFinder):\n"
                "    def find_spec(self, name, path=None, target=None):\n"
                f"        if name.split('.')[0] in {EXTRAS!r}:\n"
                "            raise ModuleNotFoundError(f'No module named {name!r}', name=name)\n"
                "sys.meta_path.insert(0, Block())\n"
                "import unittest\n"
                "from helper import selftest\n"
                "s = unittest.defaultTestLoader.loadTestsFromTestCase(selftest.BarePythonTests)\n"
                "r = unittest.TextTestRunner(verbosity=2).run(s)\n"
                "sys.exit(0 if r.wasSuccessful() and not r.skipped else 3 if r.skipped else 1)\n")
        p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=dict(os.environ, BXP_BARE_PYTHON="1"),
                           capture_output=True, text=True, timeout=300)
        if p.returncode == 3:
            raise unittest.SkipTest("BarePythonTests skipped in the child: " + p.stderr[-300:])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class ForecastTimingTests(unittest.TestCase):
    """helper.harvest.forecast_secs: the town seconds from the save before to the launch come from the game's own
    clock when both saves carry it, and a reload's gap since the game's own save counts as offline time."""
    def test_forecast_secs(self):
        import datetime
        try:
            from .harvest import GAME_CLOCK_AHEAD, forecast_secs
        except ImportError as e:  # the harvest job needs tools/harvest_aim.py and NumPy (absent from the public copy)
            self.skipTest(f"harvest job not available here: {e}")
        saved = datetime.datetime(2026, 12, 2, 15, 5, 37)
        s2040 = (saved - datetime.datetime(2040, 1, 1)).total_seconds() + GAME_CLOCK_AHEAD
        before = {"WorldTime": 68012, "SecondsSince2040": s2040}
        after = {"LastHarvestWorldTime": 69429}
        secs, off, how = forecast_secs(before, after, 12.0)
        self.assertEqual((secs, off), (1417, 0.0))  # the game's clock, not the 12 s of wall clock
        self.assertIn("game clock", how)
        secs, off, how = forecast_secs(before, {}, 12.0)
        self.assertEqual((secs, off), (12.0, 0.0))
        self.assertIn("wall clock", how)
        secs, off, _ = forecast_secs(before, {"LastHarvestWorldTime": 60000}, 7.0)  # an older clock: not plausible
        self.assertEqual(secs, 7.0)
        secs, off, how = forecast_secs(before, after, 12.0, saved + datetime.timedelta(seconds=407))
        self.assertEqual((secs, off), (1417, 407))  # harvest 4's writer estimate
        self.assertIn("offline", how)
        self.assertEqual(forecast_secs(before, after, 12.0, saved + datetime.timedelta(hours=2))[1], 1417)  # capped
        self.assertEqual(forecast_secs(before, after, 12.0, saved + datetime.timedelta(days=3))[1], 0.0)  # clocks off


class HarvestTests(Base):
    """The harvest job against the pretend screen (real frames from data/fixtures/harvest). The frame in harvest
    mode is aim127: the preview of a launch from x 22.1809 at 126.496 degrees (what the game recorded)."""
    X, ANG = 22.1809024810791, 126.49593189633657

    def setUp(self):
        super().setUp()
        self.X = self.white_launch_x(self.fake.meta())
        if self.X is None:
            self.skipTest("no white launch at aim127's angle in this town")

    @classmethod
    def white_launch_x(cls, meta):
        """A launcher x for ANG that the game would draw white in the town of the save at meta (the fake's save is
        the newest backup: its buildings change), nearest aim127's 22.1809: the first hit not the red case (a flat
        face looking down right at the launcher, harvest_sim.preview_polyline) and at least 1.2 units away, so the
        dots show. None when there is none."""
        from .fakehost import preview_of
        pred = preview_of(meta)
        for k in range(0, 60):
            for x in {HarvestTests.X + 0.28125 * k, HarvestTests.X - 0.28125 * k}:
                if not 2.0 < x < 30.0:
                    continue
                pr = pred(x, cls.ANG)
                (x0, y0), (x1, y1) = pr["pts"][:2]
                if not pr["red"] and math.hypot(x1 - x0, y1 - y0) >= 1.2:
                    return x
        return None

    def hplan(self, ang=None, order=None):
        a = math.radians(self.ANG if ang is None else ang)
        le = {"x_world": self.X, "aim": [math.cos(a), math.sin(a)]}
        if order:
            le["order"] = order
        return {"launch_exact": le}

    def harvest(self, plan=None, **opts):
        opts.setdefault("record", False)
        return self.run_job(self.game.start_harvest(plan or self.hplan(), opts))

    def launch_in_save(self):
        root = save_layout.parse(open(self.fake.meta(), "rb").read())
        return save_layout.current_launch(root)

    def test_harvest_happy_path(self):
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[:3], ["read the save", "save through the pause menu", "quit the game"])  # the launch
        # was written through the save, after the game's own save through the pause menu
        self.assertEqual(names[-7:], ["harvest mode", "camera", "worker order", "aim", "launch", "summary",
                                      "save after the harvest"])
        r = j["result"]
        self.assertTrue(r["check"]["ok"])
        self.assertLess(abs(r["check"]["dangle"]), 0.5)
        self.assertLess(abs(r["check"]["dx_tiles"]), 0.1)
        # the pretend game aimed from the written x towards the cursor: the plan's angle within 0.05 degrees
        self.assertAlmostEqual(r["recorded_launch"]["x_world"], self.X, places=4)
        self.assertLess(abs(r["recorded_launch"]["dangle"]), 0.05)
        for f in ("start.png", "harvest-open.png", "aim.png", "launched.png", "summary.png"):
            self.assertIn(f, r["frames"])
        self.assertTrue(j["screenshot"])
        # the simulator's forecast from the save before, at the launch the game recorded (harvest_sim.project_stock
        # + forecast): made, with its ranges and how its timing was found
        fc = r.get("forecast")
        self.assertIsNotNone(fc, "forecast not made: " + json.dumps(j.get("log", [])[-5:]))
        for k in ("gold", "stone", "wheat", "wood", "completed"):
            self.assertLessEqual(fc[k]["p10"], fc[k]["median"])
            self.assertLessEqual(fc[k]["median"], fc[k]["p90"])
        self.assertIn("clock", fc["timing"])
        self.assertIn("forecast from the save before", j["steps"][-1]["detail"])

    def test_launch_already_in_save(self):
        self.harvest(dry_run=True)
        self.fake.events.clear()
        self.fake.screen = "harvest"
        j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("quit", self.fake.events)
        self.assertIn("nothing to write", j["steps"][1]["detail"])
        self.assertEqual(j["steps"][-1]["name"], "dry run")
        self.assertIsNone(self.fake.launched_aim)

    def test_aim_off_is_not_launched(self):
        j = self.harvest(self.hplan(ang=self.ANG + 2.0))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "aim"))
        self.assertIsNone(self.fake.launched_aim)
        self.assertFalse(any(e[:2] == ("step", "click_here") for e in self.fake.events if isinstance(e, tuple)))

    def test_cursor_moved_before_click(self):
        self.fake.move_before_click = True
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "launch"))
        self.assertIsNone(self.fake.launched_aim)

    def save_order(self):
        from enums import CHAR_TYPE
        root = save_layout.parse(open(self.fake.meta(), "rb").read())
        return [CHAR_TYPE[c] for c in save_layout.arr(root["CharWorkerOrder"])]

    def test_worker_order_written_with_the_launch(self):
        """A plan whose worker order differs from the save's: the order goes into CharWorkerOrder in the same save
        write as the launch (approved 2026-12-02 18:40), and the job launches with it."""
        before = self.save_order()
        want = before[::-1][:3]
        j = self.harvest(self.hplan(order=want))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["order_written"]["to"], want + [c for c in before if c not in want])
        self.assertEqual(self.save_order()[:3], want)
        wo = [s for s in j["steps"] if s["name"] == "worker order"][0]
        self.assertIn("written into the save", wo["detail"])
        self.assertIsNotNone(self.fake.launched_aim)

    def test_worker_order_already_in_save_writes_nothing(self):
        self.harvest(dry_run=True)  # the launch is in the save now
        self.fake.events.clear()
        self.fake.screen = "harvest"
        j = self.harvest(self.hplan(order=self.save_order()[:2]), dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("quit", self.fake.events)
        self.assertIn("nothing to write", j["steps"][1]["detail"])

    def test_worker_order_that_cannot_be_written(self):
        """A character the save's worker list does not hold (or no character at all): refused before the game is
        closed, nothing written, nothing launched."""
        for bad in (["kNotACharacter"], ["kTunneller"] if "kTunneller" not in self.save_order() else ["kWimp"]):
            self.fake.events.clear()
            j = self.harvest(self.hplan(order=bad))
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "write the launch"), bad)
            self.assertIn("cannot be written", j["steps"][-1]["detail"])
            self.assertNotIn("quit", self.fake.events)
            self.assert_untouched()
            self.assertIsNone(self.fake.launched_aim)

    def test_main_menu_did_not_respond(self):
        self.harvest(dry_run=True)  # the launch is in the save now
        self.fake.events.clear()
        self.fake.screen = "menu"
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "harvest mode"))
        self.assertIn("Mouse Without Borders", j["steps"][-1]["detail"])
        clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] in (("step", "click"),
                                                                                    ("step", "click_here"))]
        self.assertEqual(clicks, [], "nothing clicked on the menu: no retry loop")

    def clicks(self):
        return [e[2:4] for e in self.fake.events if isinstance(e, tuple) and e[:2] in (("step", "click"),
                                                                                      ("step", "click_here"))]

    def test_notice_closed_before_harvest_mode(self):
        """The 16:43 job stopped on While You Were Gone (its own frame): now it is closed and the job goes on."""
        self.harvest(dry_run=True)  # the launch is in the save now
        self.fake.events.clear()
        self.fake.screen = "away"
        j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([n["kind"] for n in j["result"]["notices"]], ["away"])
        self.assertEqual(self.clicks()[0], (1278, 1002))
        self.assertIn("notice1-away.png", j["result"]["frames"])

    def test_unknown_dialog_stops(self):
        self.harvest(dry_run=True)
        self.fake.events.clear()
        self.fake.screen = "unknown"
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "harvest mode"))
        self.assertIn("does not know", j["steps"][-1]["detail"])
        self.assertEqual(self.clicks(), [], "an unknown dialog is never clicked")
        self.assertIn("unknown-dialog.png", j["result"]["frames"])

    def test_unlock_over_summary_after_launch(self):
        self.fake.after_launch = "unlock"
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([n["kind"] for n in j["result"]["notices"]], ["unlock", "summary"])
        self.assertIn("summary.png", j["result"]["frames"])
        self.assertEqual(self.clicks()[-2:], [(1278, 862), (1278, 1142)])

    def on_copies(self):
        """The aim log and the camera model swapped for copies in self.tmp (the real data/harvest-aim-log.jsonl and
        data/harvest-model.json are never touched by the selftest); returns (restore, real bytes by path)."""
        import harvest_aim as ha
        import harvest_model as hm
        real = {p: open(p, "rb").read() for p in (ha.AIM_LOG_PATH, hm.MODEL_PATH)}
        old = ha.AIM_LOG_PATH, hm.MODEL_PATH
        ha.AIM_LOG_PATH = os.path.join(self.tmp, "aim-log.jsonl")
        hm.MODEL_PATH = os.path.join(self.tmp, "model.json")
        with open(ha.AIM_LOG_PATH, "wb") as f:
            f.write(real[old[0]])
        with open(hm.MODEL_PATH, "wb") as f:
            f.write(real[old[1]])

        def restore():
            ha.AIM_LOG_PATH, hm.MODEL_PATH = old
            for p, data in real.items():
                self.assertEqual(open(p, "rb").read(), data, f"{p} changed by the selftest")
        return restore, real[old[0]]

    def test_exact_pair_logged_and_refitted(self):
        """After the launch the job appends the exact pair (with its view and measured aim error) and refits the
        camera model (on copies). The standard view had no pair: the job says so loudly (UNCALIBRATED) and aims only
        because the camera guard passed."""
        import harvest_aim as ha
        import harvest_model as hm
        restore, log0 = self.on_copies()
        try:
            self.fake.log_pairs = True
            j = self.harvest()
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            self.assertTrue(j["result"]["view"]["uncalibrated"])
            self.assertTrue(j["result"]["camera"]["guard"]["ok"])
            self.assertTrue(any("UNCALIBRATED VIEW" in x for x in j["log"]), j["log"])
            lines = [json.loads(x) for x in open(ha.AIM_LOG_PATH) if x.strip()]
            self.assertEqual(len(lines), len(log0.splitlines()) + 1)
            last = lines[-1]
            self.assertEqual(tuple(last["cursor"]), tuple(j["result"]["cursor"]["px"]))
            self.assertAlmostEqual(last["view"]["zoom_dist"], hm.ladder_zoom(2), places=6)
            self.assertLess(abs(last["aim_error_deg"]), 0.01, last)
            self.assertNotIn("quarantined", j["result"])
            self.assertFalse(os.path.exists(hm.quarantine_path()))
            cal = j["result"]["calibration"]
            self.assertTrue(cal["written"], cal)
            self.assertIsNone(cal["refused"])
            self.assertEqual(cal["pairs"], len(lines))
            self.assertEqual(cal["views"][hm.zkey(hm.ladder_zoom(2))]["pairs"], 1)
            self.assertTrue(all(v["status"] == "ok" for v in cal["views"].values()), cal["views"])
            e = hm.current_aim_error()
            self.assertEqual(e["measured"], [last["aim_error_deg"]])
            self.assertTrue(e["known"] and not e["uncalibrated"], e)
            # a second harvest at the view, now calibrated: no UNCALIBRATED line
            self.fake.events.clear()
            self.fake.screen = "town"  # back in the town after the summary
            j = self.harvest()
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            self.assertFalse(j["result"]["view"]["uncalibrated"])
            self.assertFalse(any("UNCALIBRATED" in x for x in j["log"]), j["log"])
        finally:
            restore()

    def test_outlier_pair_quarantined(self):
        """The game launched 1 degree off the cursor's aim (a mis-click, a missed notch): the pair is far over its
        view's limit, so it goes to the quarantine log with the reason, not the aim log; the model is not changed by
        it, and the current aim error is unknown (worst case for the search), never 0."""
        import harvest_aim as ha
        import harvest_model as hm
        restore, log0 = self.on_copies()
        try:
            model0 = open(hm.MODEL_PATH, "rb").read()
            self.fake.log_pairs = True
            self.fake.launch_bias_deg = 1.0
            j = self.harvest()
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            self.assertIn("over the limit", j["result"]["quarantined"])
            self.assertTrue(any("PAIR QUARANTINED" in x for x in j["log"]), j["log"])
            self.assertEqual(open(ha.AIM_LOG_PATH, "rb").read(), log0, "the outlier stayed out of the aim log")
            q = [json.loads(x) for x in open(hm.quarantine_path()) if x.strip()]
            self.assertEqual(len(q), 1)
            self.assertGreater(abs(q[0]["aim_error_deg"]), 0.9)
            self.assertIn("kept out of the model", q[0]["quarantined"]["reason"])
            m1 = json.loads(open(hm.MODEL_PATH, "rb").read())
            m0 = json.loads(model0)
            self.assertEqual((m1["pairs"], sorted(m1["views"])), (m0["pairs"], sorted(m0["views"])),
                             "the refit saw only the old pairs")
            e = hm.current_aim_error()
            self.assertEqual((e["deg"], e["known"], e["quarantined_recent"]), (None, False, 1), e)
            self.assertEqual(hm.search_aim_error()[0], hm.SEARCH_WORST_DEG)
        finally:
            restore()

    def test_steps_off_the_game_monitor_refused(self):
        """A pointer step outside the game monitor (2560 x 1509) refuses the whole list before anything runs: the
        right monitor is his work desktop."""
        from .host import HostError, check_steps
        for bad in (["wheel", 2560, 700, -120, 60], ["wheel", 1280, 1509, 120, 60], ["wheel", -1, 700, 120, 60],
                    ["move", 3000, 400, 200], ["click", 100, -5, 200], ["click_here", 2700, 10, 100]):
            self.fake.events.clear()
            self.fake.screen, self.fake.zoom = "harvest", None
            with self.assertRaises(HostError, msg=bad):
                self.fake.desktop_steps([["move", 1280, 700, 200], ["wheel", 1280, 700, -120, 60], bad])
            self.assertEqual(self.fake.events, [], f"nothing ran before {bad} was refused")
            self.assertIsNone(self.fake.zoom)
        check_steps([["move", 0, 0, 1], ["wheel", 2559, 1508, 120, 1], ["key", "ESCAPE", 50], ["wait", 10]])

    def moved_camera(self, zoom_out=6.0, pan=(0.4, 0.3)):
        import harvest_camera as hc
        cam = hc.load_camera()
        return [float(v) for v in cam["C_base"] - zoom_out * hc.axis(cam) + [pan[0], pan[1], 0.0]]

    def test_harvest_at_another_zoom(self):
        """The game opened harvest mode at another zoom (as at 17:29): the wheel takes it out to the limit and then
        to the standard view; the guard's fit finds that view, the job aims with the model's camera of it and
        launches the plan's angle."""
        import harvest_model as hm
        self.fake.camera = self.moved_camera(zoom_out=6.0, pan=(0.0, 0.0))
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        r = j["result"]
        self.assertAlmostEqual(self.fake.zoom, hm.ladder_zoom(2), places=9)
        self.assertEqual((r["view"]["notches_out"], r["view"]["notches_in"]), (hm.NOTCHES_OUT, 2))
        wheel = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "wheel")]
        self.assertEqual([e[4] for e in wheel], [-120] * hm.NOTCHES_OUT + [120] * 2)
        self.assertTrue(r["camera"]["ok"] and r["camera"]["guard"]["ok"], r["camera"])
        self.assertTrue(r["check"]["ok"])
        self.assertLess(abs(r["recorded_launch"]["dangle"]), 0.01)

    def test_panned_view_stops(self):
        """The view is panned off the harvest line (an edge pan): after the wheel the guard finds the camera off
        the standard view and the job stops before aiming."""
        self.fake.pan = (0.4, 0.3, 0.0)
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"), json.dumps(j["steps"], indent=1))
        self.assertIn("not the standard view", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)

    def test_camera_moved_before_the_aim(self):
        self.fake.camera_after_fit = self.moved_camera(zoom_out=2.0, pan=(0.0, 0.0))
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "aim"))
        self.assertIn("camera moved", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)

    def test_no_wheat_in_view_stops(self):
        self.fake.pan = (14.0, 10.0, 0.0)  # panned to an empty corner: no wheat field in the standard view
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"))
        self.assertIsNone(self.fake.launched_aim)

    def stale_plan(self):
        """The plan's launch, one building where the save has it, and an id the save does not hold."""
        cur = save_layout.current_layout(save_layout.parse(self.orig))
        bid = sorted(cur)[0]
        missing = max(cur) + 1000
        return dict(self.hplan(), final=[{"id": bid, "pos": list(cur[bid])}, {"id": missing, "pos": [0, 0, 0]}]), missing

    def test_plan_with_ids_not_in_the_save_refused(self):
        """A stale plan (a building the save does not hold) is refused before anything is touched, with and without
        --apply-layout, in both modes: the layout writer's strict resolution (save_layout.resolve)."""
        plan, missing = self.stale_plan()
        for opts in ({}, {"apply_layout": True}, {"mode": "keys"}):
            self.fake.events.clear()
            j = self.harvest(plan, **opts)
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "town matches the plan"), opts)
            self.assertIn(str(missing), j["steps"][-1]["detail"])
            self.assertNotIn("quit", self.fake.events)
            self.assertEqual([e for e in self.fake.events if isinstance(e, tuple) and e[:1] == ("step",)], [], opts)
            self.assert_untouched()
            self.assertIsNone(self.fake.launched_aim)

    def test_keys_with_apply_layout_refused_up_front(self):
        """--keys never writes the save, so it cannot apply a layout: the pair is refused before the job starts."""
        with self.assertRaises(save_layout.SaveError) as e:
            self.game.start_harvest(dict(self.hplan(), **self.plan), {"mode": "keys", "apply_layout": True})
        self.assertIn("--apply-layout", str(e.exception))
        self.assertEqual(self.fake.events, [])

    def test_bad_plans_rejected_up_front(self):
        for plan in ({"final": []}, self.hplan(ang=15.0), {"launch_exact": {"x_world": 1}}):
            with self.assertRaises(save_layout.SaveError):
                self.game.start_harvest(plan, {})
        self.assertEqual(self.fake.events, [])


class PauseTests(Base):
    """Saving through the pause menu (helper/pause.py) with the templates in data/ref against the pretend game, whose
    pause menu and confirm are the live captures of 2 Dec 19:27-19:28."""
    def setUp(self):
        super().setUp()
        from . import pause
        self.pause = pause

    def test_templates_ready_and_marked_unverified(self):
        cfg = self.pause.load_config()
        self.assertIsNotNone(cfg, "data/ref/pause_menu.json or a template is missing (python3 -m helper.pause cut)")
        self.assertIs(cfg["verified_live"], True)
        self.assertEqual(list(cfg["screens"]), ["confirm", "pause"])  # the confirm first: the menu stays behind it
        self.assertEqual(sorted(cfg["screens"]["pause"]["buttons"]), ["main_menu", "quit", "resume"])
        self.assertEqual(sorted(cfg["screens"]["confirm"]["buttons"]), ["no", "yes"])
        conf = self.fake.pause_frame(3)
        self.assertEqual(self.pause.classify(conf, cfg)[0], "confirm")
        found, ok = self.pause.find_buttons(conf, cfg, "confirm")
        self.assertTrue(ok, found)
        self.assertLess(max(abs(a - b) for a, b in zip(found["yes"]["centre"], FakeHost.CONFIRM_YES)), 3)
        png = self.fake.pause_frame(1)
        self.assertEqual(self.pause.classify(png, cfg)[0], "pause")
        found, ok = self.pause.find_buttons(png, cfg, "pause")
        self.assertTrue(ok, found)
        self.assertLess(max(abs(a - b) for a, b in zip(found["main_menu"]["centre"], FakeHost.PAUSE_CLICK)), 3)
        self.assertIsNone(self.pause.classify(self.fake.pause_frame(2), cfg)[0])  # not the pause menu

    def test_menu_without_its_button_stops(self):
        self.fake.pause_flow = "moved"
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("does not look as recorded", j["steps"][-1]["detail"])
        clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(clicks, [], "nothing clicked on a pause menu that does not look as recorded")
        self.assert_untouched()

    def keys(self):
        return [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "key")]

    def test_missing_templates_stop_before_the_quit(self):
        """The save through the pause menu is required: without templates the game is not closed at all (closing it
        without its own save loses changes such as a queued upgrade)."""
        self.pause.CONFIG = os.path.join(self.tmp, "nothing.json")
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("templates are missing", j["steps"][-1]["detail"])
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual(self.keys(), [])
        self.assert_untouched()

    def test_packaged_exe_stops_before_the_quit(self):
        """ballxpit-helper.exe bundles no pause templates and no NumPy/Pillow: it asks for a manual save instead of
        pointing at python3 -m helper.pause cut, and leaves the game running."""
        from . import config as hconfig
        frozen = hconfig.FROZEN
        hconfig.FROZEN = True
        try:
            j = self.apply()
        finally:
            hconfig.FROZEN = frozen
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("ballxpit-helper.exe cannot save it", j["steps"][-1]["detail"])
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual(self.keys(), [])
        self.assert_untouched()

    def test_apply_saves_through_the_pause_menu_first(self):
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[:3], ["save through the pause menu", "quit the game", "game closed"])
        self.assertIn("pause -> confirm -> menu", j["steps"][0]["detail"])
        clicks = [e[2:4] for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(len(clicks), 2)  # Return to Main Menu, then Yes, each where its template was found
        self.assertLess(max(abs(a - b) for a, b in zip(clicks[0], FakeHost.PAUSE_CLICK)), 5)
        self.assertLess(max(abs(a - b) for a, b in zip(clicks[1], FakeHost.CONFIRM_YES)), 5)
        ev = [e if isinstance(e, str) else e[:3] for e in self.fake.events]
        self.assertLess(ev.index(("step", "key", "ESCAPE")), ev.index("quit"))
        # the backup holds the save the game wrote on the way out, not the older one
        with open(os.path.join(self.tmp, "backups", j["result"]["backup"], "meta1.yankai"), "rb") as f:
            self.assertEqual(f.read(), self.orig + b"\0")

    def test_unknown_screen_after_esc_stops(self):
        self.fake.pause_flow = "unknown"
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("not one the pause-menu step knows", j["steps"][-1]["detail"])
        clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(clicks, [], "nothing clicked on a screen it does not know")
        self.assert_untouched()

    def test_no_save_written_stops(self):
        self.fake.pause_flow = "no-save"
        self.cfg["menu_save_timeout"] = 0.2
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("did not change", j["steps"][-1]["detail"])
        self.assertNotIn("quit", self.fake.events)
        self.assert_untouched()

    def test_harvest_takes_a_fresh_save_before_the_launch(self):
        h = HarvestTests("test_harvest_happy_path")
        h.X = HarvestTests.white_launch_x(self.fake.meta()) or h.X  # a launch the game draws white in this town
        plan = h.hplan()
        self.run_job(self.game.start_harvest(plan, {"record": False, "dry_run": True}))  # the launch is in the save
        self.fake.events.clear()
        self.fake.screen = "town"
        j = self.run_job(self.game.start_harvest(plan, {"record": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[:6], ["read the save", "write the launch", "save through the pause menu", "main menu",
                                     "click Continue", "town loaded"])
        self.assertIn("harvest mode", names)


class HttpTests(Base):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.game, self.cfg["token"], port=0, quiet=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method, path, body=None, token="t0k3n", origin=None, raw=False):
        h = {}
        if token:
            h["X-Helper-Token"] = token
        if origin:
            h["Origin"] = origin
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                b = resp.read()
                return resp.status, dict(resp.headers), (b if raw else json.loads(b or b"null"))
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, dict(e.headers), (json.loads(b) if b else None)

    def test_bound_to_loopback(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_token(self):
        self.assertEqual(self.req("GET", "/api/status", token=None)[0], 401)
        self.assertEqual(self.req("GET", "/api/status", token="wrong")[0], 401)
        self.assertEqual(self.req("POST", "/api/apply", {"plan": self.plan}, token=None)[0], 401)
        self.assertEqual(self.req("GET", "/api/status")[0], 200)
        self.assertEqual(self.fake.events, [])

    def test_cors(self):
        for origin in ("https://ballxpit.alldonesites.com", "http://localhost:5173", "http://127.0.0.1:8080"):
            code, h, _ = self.req("OPTIONS", "/api/apply", token=None, origin=origin)
            self.assertEqual(code, 204)
            self.assertEqual(h.get("Access-Control-Allow-Origin"), origin)
            self.assertEqual(h.get("Access-Control-Allow-Private-Network"), "true")
            self.assertIn("X-Helper-Token", h.get("Access-Control-Allow-Headers"))
            code, h, _ = self.req("GET", "/api/status", origin=origin)
            self.assertEqual((code, h.get("Access-Control-Allow-Origin")), (200, origin))
        for origin in ("https://evil.example", "http://localhost.evil.example", "https://ballxpit.alldonesites.com.x"):
            code, h, _ = self.req("OPTIONS", "/api/apply", token=None, origin=origin)
            self.assertEqual(code, 403)
            self.assertNotIn("Access-Control-Allow-Origin", h)
            self.assertEqual(self.req("GET", "/api/status", origin=origin)[0], 403)

    def test_endpoints(self):
        code, _, st = self.req("GET", "/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(st["mode"], "fake")
        code, h, data = self.req("GET", "/api/save", raw=True)
        self.assertEqual((code, data), (200, self.orig))
        self.assertEqual(h["X-Save-Sha1"], self.orig_sha)
        code, _, chk = self.req("POST", "/api/check", {"plan": self.plan})
        self.assertTrue(chk["ok"])
        self.assertEqual(self.req("POST", "/api/apply", {"save": "AAAA"})[0], 400)  # no plan: refused
        code, _, r = self.req("POST", "/api/apply", {"plan": self.plan, "relaunch": True})
        self.assertEqual(code, 202)
        jid = r["job"]
        self.run_job(self.game.jobs[jid])
        code, _, j = self.req("GET", f"/api/job/{jid}")
        self.assertEqual((code, j["status"]), (200, "done"))
        code, h, png = self.req("GET", f"/api/job/{jid}/screenshot", raw=True)
        self.assertEqual((code, png[:4]), (200, b"\x89PNG"))
        code, _, bl = self.req("GET", "/api/backups")
        self.assertEqual(bl[0]["id"], j["result"]["backup"])
        code, _, r = self.req("POST", "/api/restore", {"id": bl[0]["id"], "relaunch": False})
        self.assertEqual(code, 202)
        self.assertEqual(self.run_job(self.game.jobs[r["job"]])["status"], "done")
        self.assertEqual(fake_sha(self.fake.meta()), self.fake.own_sha)
        self.assertEqual(self.req("GET", "/api/job/nope")[0], 404)
        self.assertEqual(self.req("POST", "/api/restore", {"id": "../../etc"})[0], 400)
        self.assertEqual(self.req("POST", "/api/check", {"plan": {"final": [{"id": "x"}]}})[2]["ok"], False)
        self.assertEqual(self.req("POST", "/api/harvest", {"plan": {"final": []}})[0], 400)  # no launch_exact
        self.fake.running = True  # after the restore above: the game open again, Steam in sync
        self.fake.sync_cache()
        a = math.radians(126.49593189633657)
        code, _, r = self.req("POST", "/api/harvest", {"plan": {"launch_exact": {
            "x_world": 22.1809024810791, "aim": [math.cos(a), math.sin(a)]}}, "options": {"dry_run": True}})
        self.assertEqual(code, 202)
        j = self.run_job(self.game.jobs[r["job"]])
        self.assertEqual((j["status"], j["steps"][-1]["name"]), ("done", "dry run"), json.dumps(j["steps"], indent=1))

    def pair(self, code, origin="https://ballxpit.alldonesites.com"):
        return self.req("POST", "/api/pair", {"code": code}, token=None, origin=origin)

    def test_pair_once(self):
        code = self.srv.pairing.new_code()
        st, h, r = self.pair(code)
        self.assertEqual((st, r["token"]), (200, "t0k3n"))
        self.assertEqual(h.get("Access-Control-Allow-Origin"), "https://ballxpit.alldonesites.com")
        self.assertEqual(self.pair(code)[0], 401)  # one use only
        self.assertEqual(self.srv.activity.paired, 1)
        self.assertIsNotNone(self.srv.activity.last_seen)

    def test_pair_refused(self):
        code = self.srv.pairing.new_code()
        self.assertEqual(self.pair("not-a-code")[0], 401)
        self.assertEqual(self.pair("")[0], 401)
        self.assertEqual(self.pair(code, origin="https://evil.example")[0], 403)    # another site
        self.assertEqual(self.pair(code, origin=None)[0], 403)                       # no Origin: not a page
        # the refused tries did not use the code up
        self.assertEqual(self.pair(code)[0], 200)
        self.assertEqual(self.fake.events, [])

    def test_pair_expires_and_guessing_clears(self):
        now = [1000.0]
        p = servermod.Pairing(clock=lambda: now[0])
        c = p.new_code()
        now[0] += servermod.PAIR_TTL + 1
        self.assertFalse(p.redeem(c))
        c = p.new_code()
        for _ in range(servermod.PAIR_MAX_FAILS):
            p.redeem("guess")
        self.assertFalse(p.redeem(c))   # thrown away after too many wrong codes

    def test_second_start_handshake(self):
        # the right token: a code that pairs
        code = windowmod.ask_running(self.port, "t0k3n")
        self.assertEqual(self.pair(code)[2]["token"], "t0k3n")
        # a wrong token: the listener's proof does not match, nothing more is sent
        self.assertIsNone(windowmod.ask_running(self.port, "wrong"))
        # no proof, a made-up nonce, a reused nonce: refused
        self.assertEqual(self.req("POST", "/api/pair/new", {}, token=None)[0], 401)
        st, _, h = self.req("POST", "/api/hello", {"challenge": "c" * 20}, token=None)
        self.assertEqual(st, 200)
        self.assertEqual(h["proof"], servermod.prove("t0k3n", "helper", "c" * 20))
        bad = {"nonce": h["nonce"], "proof": servermod.prove("wrong", "client", h["nonce"])}
        self.assertEqual(self.req("POST", "/api/pair/new", bad, token=None)[0], 401)
        good = {"nonce": h["nonce"], "proof": servermod.prove("t0k3n", "client", h["nonce"])}
        self.assertEqual(self.req("POST", "/api/pair/new", good, token=None)[0], 401)  # the bad try used it up
        # pages cannot use the handshake
        self.assertEqual(self.req("POST", "/api/hello", {"challenge": "c" * 20}, token=None,
                                  origin="https://ballxpit.alldonesites.com")[0], 403)
        self.assertEqual(self.req("POST", "/api/hello", {"challenge": "short"}, token=None)[0], 400)

    def test_second_start_against_a_squatter(self):
        # something else holds the port and answers anything: the token must never reach it
        import http.server
        seen = []

        class Squat(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                seen.append((self.path, dict(self.headers), self.rfile.read(n)))
                body = json.dumps({"nonce": "n" * 20, "proof": "0" * 64, "code": "x" * 20}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        sq = http.server.HTTPServer(("127.0.0.1", 0), Squat)
        threading.Thread(target=sq.serve_forever, daemon=True).start()
        try:
            self.assertIsNone(windowmod.ask_running(sq.server_address[1], "t0k3n"))
        finally:
            sq.shutdown()
            sq.server_close()
        self.assertEqual([p for p, _, _ in seen], ["/api/hello"])
        for _, h, b in seen:
            self.assertNotIn(b"t0k3n", b)
            self.assertNotIn("t0k3n", json.dumps(h))

    def test_preflight_pair(self):
        code, h, _ = self.req("OPTIONS", "/api/pair", token=None, origin="https://ballxpit.alldonesites.com")
        self.assertEqual(code, 204)
        self.assertIn("Content-Type", h.get("Access-Control-Allow-Headers"))

    def test_port_taken(self):
        with self.assertRaises(OSError):
            make_server(self.game, "other", port=self.port, quiet=True)

    def test_status_window(self):
        import io
        opened = []
        w = windowmod.StatusWindow(self.game, self.srv, self.cfg, self.port, "https://example.test/app#/town",
                                   opener=lambda u: opened.append(u) or True, out=io.StringIO())
        w.poll()
        w.open_planner()
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("https://example.test/app#pair="))
        self.assertIn(f"&port={self.port}", opened[0])
        code = opened[0].split("#pair=")[1].split("&")[0]
        text = "\n".join(w.lines())
        self.assertIn("Game      running", text)
        self.assertIn("waiting for the page", text)
        self.assertNotIn("t0k3n", text)              # the token shows only when asked for
        self.assertEqual(self.pair(code)[0], 200)
        self.assertIn("connected, last asked", "\n".join(w.lines()))
        w.show_token = True
        self.assertIn("t0k3n", "\n".join(w.lines()))
        self.assertIn("T  hide the token", "\n".join(w.lines()))
        job = self.apply()
        self.assertRegex(w.job_line(job["id"]), r"^writing the new layout, \d+ done: ")
        self.assertEqual(w.job_line(None), "none")


class LinkTests(unittest.TestCase):
    def test_site_link(self):
        self.assertEqual(windowmod.site_link("https://x.test/", "abc"), "https://x.test/#pair=abc")
        self.assertEqual(windowmod.site_link("https://x.test/#/town", "abc", 9000), "https://x.test/#pair=abc&port=9000")

    def test_setup_auto_asks_nothing(self):
        import builtins
        import contextlib
        import io
        from . import config as configmod
        tmp = tempfile.mkdtemp(prefix="bxp-setup-")
        path = os.path.join(tmp, "config.json")
        real_input, builtins.input = builtins.input, lambda *a: self.fail("setup asked a question")
        orig_make_host = configmod.make_host
        src = find_save_src()
        configmod.make_host = lambda cfg: FakeHost(src, root=os.path.join(tmp, "pc"))
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cfg = configmod.setup(path, {"mode": "local", "auto": True})
        finally:
            builtins.input = real_input
            configmod.make_host = orig_make_host
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(cfg["mode"], "local")
        self.assertTrue(cfg["token"])
        self.assertNotIn(cfg["token"], out.getvalue())


class RecordHostTests(unittest.TestCase):
    """Codex, PR #6: the harvest recorder must run on the configured game PC, not a hard-coded one."""

    def test_recording_uses_the_configured_host(self):
        try:
            from . import harvest as hv
        except ImportError as e:  # the public copy has no tools/harvest_aim.py
            self.skipTest(f"helper.harvest unavailable: {e}")
        seen = []
        real_run = hv.subprocess.run
        hv.subprocess.run = lambda args, **kw: seen.append((args, kw.get("env") or {}))
        try:
            class H:
                mode, ssh_host, work_name = "remote", "otherpc", "scratchdir"

            class G:
                host = H()

            class J:
                id = "t1"

                def log(self, msg):
                    pass

            name = hv._record_start(G(), J(), {"record": True})
            hv._record_fetch(G(), J(), name)
        finally:
            hv.subprocess.run = real_run
        self.assertEqual([a[1] for a, _ in seen], ["start", "fetch"])
        for _, env in seen:
            self.assertEqual(env.get("BALLXPIT_SSH_HOST"), "otherpc")
            self.assertEqual(env.get("BALLXPIT_REMOTE_DIR"), "scratchdir")

    def test_recorder_script_has_no_hard_coded_pc(self):
        rec = os.path.join(ROOT, "scripts", "br-rec.sh")
        if not os.path.exists(rec):
            self.skipTest("scripts/br-rec.sh is not in this tree (the public export leaves out scripts/)")
        with open(rec) as f:
            body = [ln for ln in f if not ln.lstrip().startswith("#") and "BALLXPIT_" not in ln]
        remote = [ln for ln in body if "ssh " in ln or "scp " in ln]
        self.assertTrue(remote)
        # every remote call names the configured host and folder, never a fixed one
        self.assertFalse([ln for ln in remote if '"$HOST' not in ln])
        self.assertFalse([ln for ln in remote if "USERPROFILE" in ln and "$WD" not in ln])
        # and the Windows side writes its video, log and done files beside itself (the folder br-rec.sh copied it to)
        with open(os.path.join(ROOT, "scripts", "rec.ps1")) as f:
            ps = f.read()
        self.assertNotIn("$env:USERPROFILE\\", ps)
        self.assertEqual(ps.count("$PSScriptRoot\\"), 3)


class CliArgsTests(unittest.TestCase):
    """`scripts/br-harvest.sh --apply-layout PLAN.json` once failed: 'unrecognized arguments: PLAN.json'."""

    def test_harvest_options_before_or_after_the_plan(self):
        from .__main__ import parse
        for argv in (["harvest", "--apply-layout", "--dry-run", "PLAN.json"],
                     ["harvest", "PLAN.json", "--apply-layout", "--dry-run"],
                     ["--apply-layout", "harvest", "--dry-run", "PLAN.json"]):
            a = parse(argv)
            self.assertEqual((a.cmd, a.plan, a.apply_layout, a.dry_run), ("harvest", "PLAN.json", True, True), argv)

    def test_no_positionals_still_serves(self):
        from .__main__ import parse
        a = parse(["--port", "9000"])
        self.assertEqual((a.cmd, a.plan, a.port), ("serve", None, 9000))


from .gameart_test import GameArtTests  # noqa: E402,F401  (the art reader, on a Unity file built in the test)
from .gamemodels_test import LiveTests, ModelTests  # noqa: E402,F401  (building models and the live view)


class ModelAimTests(unittest.TestCase):
    """--model-aim launches only on a frame with no readable preview line and no red one (helper.harvest)."""

    def test_no_preview_line(self):
        from . import harvest as hv
        white, red = (lambda: {"ok": False}), (lambda: {"ok": False, "red": True})
        few = hv.ha.BENT_MIN_DOTS - 1
        self.assertTrue(hv._no_preview_line({"ok": False, "n_dots_seen": 0}, white), "straight read, no line")
        self.assertFalse(hv._no_preview_line({"ok": False, "red": True}, white), "straight read, red line")
        self.assertFalse(hv._no_preview_line({"ok": True}, white), "a line was read")
        self.assertTrue(hv._no_preview_line({"ok": False, "method": "bent", "n_dots_seen": few}, white),
                        "bent read, too few dots, nothing red on screen")
        self.assertFalse(hv._no_preview_line({"ok": False, "method": "bent", "n_dots_seen": 0}, red),
                         "bent read sees no white dots but the game drew a red preview: never launch")
        self.assertFalse(hv._no_preview_line({"ok": False, "method": "bent", "n_dots_seen": few + 5}, white),
                         "dots seen off the predicted bent line refuse")
        self.assertFalse(hv._no_preview_line({"ok": False, "method": "bent", "plan_red": True, "n_dots_seen": 0},
                                             white), "the plan's own preview is red")


def main(argv=None):
    suite = unittest.defaultTestLoader.loadTestsFromModule(__import__(__name__, fromlist=["x"]))
    from . import selftest_agent  # the same suites through the job agent, the one command, recordings, the CLI
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(selftest_agent))
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if res.wasSuccessful() else 1
