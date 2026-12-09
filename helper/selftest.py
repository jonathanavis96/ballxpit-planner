"""`python3 -m helper selftest`: the write path and the HTTP service against FakeHost, never a real game PC.

Uses a copy of a real save (selftest_save(): a pinned one) in a temporary folder.
"""
import json
import math
import os
import contextlib
import io
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request

from . import host as hostmod
from .config import DEFAULTS, ROOT
from .fakehost import ACCOUNT, FakeHost, fake_sha
from .host import TMP_SUFFIX, HostError
from .jobs import Busy, Game, cloud_sha, parse_vdf, save_layout
from . import server as servermod
from . import window as windowmod
from .server import make_server

SAVE_FILES = ("meta1.yankai", "meta1_backup.yankai", "saveslotinfo.balls")


EXPORTED = not os.path.exists(os.path.join(ROOT, "publish", "export.sh"))  # the public copy (publish/export.sh made it)


def need(*paths):
    """Skip a test whose file the public export leaves out on purpose (a real save, a private tool). In the private
    repository they are tracked: one that is missing there is an error, never a quiet skip."""
    missing = [p for p in paths if not os.path.exists(os.path.join(ROOT, p))]
    if missing and EXPORTED:
        raise unittest.SkipTest(f"{', '.join(missing)}: the public export leaves it out")
    if missing:
        raise FileNotFoundError(f"{', '.join(missing)}: tracked in this repository, but missing")


def find_save_src():
    """The newest real save on this PC (data/raw/save, else data/backups): the pretend PC of `helper serve --fake`."""
    cands = [os.path.join(ROOT, "data", "raw", "save")]
    bdir = os.path.join(ROOT, "data", "backups")
    if os.path.isdir(bdir):
        cands += [os.path.join(bdir, d) for d in sorted(os.listdir(bdir), reverse=True)]
    for c in cands:
        if all(os.path.isfile(os.path.join(c, f)) for f in SAVE_FILES):
            return c
    raise unittest.SkipTest("no save to test with (data/raw/save or data/backups/*)")


def selftest_save():
    """The save folder the tests run on: BXP_SELFTEST_SAVE (any other town), else the pinned save, so a run gives the
    same on every PC and checkout (a checkout without data/raw/save used to skip half the suite, and one with it
    tested whatever town was newest); in the public export, which has no pinned save, the PC's own save."""
    src = os.environ.get("BXP_SELFTEST_SAVE")
    if src:
        return src
    if EXPORTED and not os.path.isdir(DEFAULT_SAVE):
        return find_save_src()
    return DEFAULT_SAVE


# A fixed save folder (the backup of 2 Dec 15:54, written after the 15:30 launch from x 22.1809 at 126.496: the
# launch the harvest fixtures show, drawn white in this town) for the tests that need that very launch to draw white.
# The newest data/backups save changes with every live job, and three of the nine on 3 Dec draw it red.
PINNED_SAVE = os.path.join(ROOT, "data", "fixtures", "save-2dec-1554")
DEFAULT_SAVE = os.path.join(ROOT, "data", "fixtures", "save-3dec-grown")  # the other tests' save: selftest_save()


_FREE_MOVES = {}


def free_move_plan(data):
    """A plan moving one building to a free place in the save's town: (plan, building id, position). Found once per
    save per process (every test of the pretend PC starts from one of the same two saves); a fresh plan each call."""
    key = hostmod.sha1_bytes(data)
    if key not in _FREE_MOVES:
        root = save_layout.parse(data)
        _FREE_MOVES[key] = save_layout.find_free_move(root, save_layout.current_layout(root))
    bid, pos = _FREE_MOVES[key]
    return {"final": [{"id": bid, "pos": list(pos)}]}, bid, pos



def stems(frames):
    """The kept frames' names without extension (a look is kept as .jpg, a frame read for dots as .png; the pretend
    game's own frames are partly JPEG)."""
    return {os.path.splitext(f)[0] for f in frames}

# seconds a test waits for a job before calling it hung (BXP_SELFTEST_HANG_S overrides)
JOB_HANG_S = float(os.environ.get("BXP_SELFTEST_HANG_S", "600"))


class Base(unittest.TestCase):
    game_side = False
    save_src = None  # a save folder to test with; None: selftest_save()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-selftest-")
        # the job's scenery references: a folder of the test's own (data/ref's are real frames; the pretend frames are
        # drawn, and a reference that disagrees refuses the view)
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        try:
            import harvest_model as hm
        except ImportError:  # a plain Python without numpy (BarePythonTests): no harvest camera there
            hm = None
        if hm is not None:
            self.addCleanup(setattr, hm, "SCENERY_DIR", hm.SCENERY_DIR)
            hm.SCENERY_DIR = os.path.join(self.tmp, "standard-view")
            os.makedirs(hm.SCENERY_DIR)
        from . import framerate   # the held frame rate: the test's own file, never the helper's (helper/held-rate.json)
        self.addCleanup(setattr, framerate, "HELD_STORE", framerate.HELD_STORE)
        framerate.HELD_STORE = os.path.join(self.tmp, "held-rate.json")
        from . import steptimes   # the countdown's measured step times: the test's own file (helper/step-times.json)
        self.addCleanup(setattr, steptimes, "STORE", steptimes.STORE)
        steptimes.STORE = os.path.join(self.tmp, "step-times.json")
        if self.save_src:
            need(self.save_src)
        self.fake = FakeHost(self.save_src or selftest_save(), root=os.path.join(self.tmp, "pc"), game_side_backups=self.game_side,
                             running=True)
        # write_aim off: these suites test the mouse click, which is the fallback; aimwrite_test has the default on
        self.cfg = dict(DEFAULTS, mode="fake", write_aim=False, token="t0k3n", cloud_wait=0.3, confirm_wait=0,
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
        # hang detection only: the slowest harvest tests take ~40 s alone, and over 120 s with 8 test processes on a loaded
        # machine (4 Dec: three "job hung" failures that pass alone); a hung job still fails, after JOB_HANG_S
        job.thread.join(JOB_HANG_S)
        self.assertFalse(job.thread.is_alive(), "job hung")
        return job.to_json()

    def step_cpu(self):
        """Processor seconds of each step of the jobs from here on, by name: how long it takes whatever else the PC
        runs (its wall seconds grew past a 10 s budget on a loaded PC, 4 Dec)."""
        from . import jobs
        cpu, last, ok = {}, [time.process_time()], jobs.Job.ok

        def timed(job, name, detail=""):
            now = time.process_time()
            cpu[name], last[0] = now - last[0], now
            return ok(job, name, detail)
        self.addCleanup(setattr, jobs.Job, "ok", ok)
        jobs.Job.ok = timed
        return cpu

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
        esc = next(i for i, e in enumerate(self.fake.events) if isinstance(e, tuple) and e[:3] == ("step", "key", "ESCAPE"))
        self.assertLess(esc, self.fake.events.index("quit"))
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

    def test_cloud_cache_busy_while_steam_syncs(self):
        """Steam holds remotecache.vdf open while it syncs (3 Dec 10:20: IOException "being used by another
        process"): that read is a look too early, not an error; the wait goes on and the apply goes through."""
        self.fake.sync_on_exit = False
        self.fake.write_cache({"meta1.yankai": "f" * 40})

        def hook(n):
            if n == 2:
                raise HostError("read: IOException: The process cannot access the file 'remotecache.vdf' because it "
                                "is being used by another process.")
            if n == 4:
                self.fake.sync_cache()
        self.fake.cache_read_hook = hook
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
    def test_memtrace_bounce_lines(self):
        """The B lines account for NumBounces (0.3 s): n-20261203-0917 (the first trace after #64) has 2,891 worker
        bounces in 1,167 B lines (969 that add a bounce outside the wedge) because one worker was wedged (+10 bounces a frame at speed 100), not because lines
        were lost; the same trace with every third B line dropped is flagged."""
        from . import memtrace
        d = os.path.join(ROOT, "data", "fixtures", "harvests", "n-20261203-0917", "memtrace.csv")
        if not os.path.isfile(d):
            self.skipTest("no fixture n-20261203-0917")
        text = open(d).read()
        s = memtrace.summary(memtrace.parse(text))
        self.assertEqual(s["worker_bounces"], 2891)
        self.assertFalse(s["bounce_lines_lost"])
        self.assertLess(s["bounce_extra_share"], 0.05)
        self.assertEqual([w["char"] for w in s["wedges"]], [5])
        self.assertGreater(s["wedge_bounces"], 1800)
        self.assertEqual(max(w["speed"] for w in s["wedges"]), 100)
        out, nb = [], 0
        for ln in text.splitlines():
            if ln.startswith("B,"):
                nb += 1
                if nb % 3 == 0:
                    continue
            out.append(ln)
        s = memtrace.summary(memtrace.parse("\n".join(out)))
        self.assertTrue(s["bounce_lines_lost"], s["bounce_extra_share"])
        self.assertEqual(len(s["wedges"]), 1, s["wedges"])   # dropped lines make no wedge of their own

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

    def test_remote_stamp(self):
        """One PowerShell (the ssh default shell); anything else answering falls back to run_ps; no file is None."""
        import types
        h = hostmod.RemoteHost("nowhere")
        sent, ps = [], []
        answers = iter([(0, b"441728:639319840418560419\r\n"), (0, b"none\r\n"), (1, b"'$i' is not recognized")])
        h._ssh = lambda args, timeout, input_bytes=None: (sent.append(args), types.SimpleNamespace(
            returncode=(a := next(answers))[0], stdout=a[1], stderr=b""))[1]
        h.run_ps = lambda script, timeout=120: (ps.append(script), "12:34")[1]
        p = r"C:\Users\p\AppData\LocalLow\Kenny Sun\it's\meta1.yankai"
        self.assertEqual(h.stamp(p), "441728:639319840418560419")
        self.assertIn("'C:\\Users\\p\\AppData\\LocalLow\\Kenny Sun\\it''s\\meta1.yankai'", sent[0][0])
        self.assertIsNone(h.stamp(p))
        self.assertEqual((h.stamp(p), len(ps)), ("12:34", 1))  # a shell that is not PowerShell: run_ps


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
        self.assertEqual((secs, off), (1417, 375))  # harvest 4's writer estimate: 407 s away credit 3 steps of 125 s
        self.assertIn("offline", how)
        self.assertEqual(forecast_secs(before, after, 12.0, saved + datetime.timedelta(hours=2))[1], 1417)  # capped
        self.assertEqual(forecast_secs(before, after, 12.0, saved + datetime.timedelta(days=3))[1], 0.0)  # clocks off

    def test_idle_credit(self):
        """BuildingMgr.OnSaveLoaded's offline credit: at most 125 steps of max(1, gap // 125) s, the gap capped at a day
        (memory ballxpit-harvest-cadence: 244 s -> 125, ~620 s -> 500)."""
        try:
            from .harvest import idle_credit
        except ImportError as e:
            self.skipTest(f"harvest job not available here: {e}")
        for gap, want in ((0, 0), (-5, 0), (100, 100), (125, 125), (244, 125), (250, 250), (407, 375), (620, 500),
                          (7200, 7125), (86400, 86375), (10 ** 6, 86375)):
            self.assertEqual(idle_credit(gap), want, gap)


class HarvestTests(Base):
    """The harvest job against the pretend screen (real frames from data/fixtures/harvest). The frame in harvest
    mode is aim127: the preview of a launch from x 22.1809 at 126.496 degrees (what the game recorded)."""
    X, ANG = 22.1809024810791, 126.49593189633657

    def setUp(self):
        super().setUp()
        # never the launch the save holds already (the backup of 2 Dec 15:54 has this very one): the job has one to write
        self.X = self.white_launch_x(self.fake.meta(), not_x=self.launch_in_save()[0])
        if self.X is None:
            self.skipTest("no white launch at aim127's angle in this town")

    @classmethod
    def white_launch_x(cls, meta, not_x=None):
        """A launcher x for ANG that the game would draw white in the town of the save at meta (the fake's save:
        any town, with BXP_SELFTEST_SAVE), nearest aim127's 22.1809: the first hit not the red case (a flat
        face looking down right at the launcher, engine.Preview) and at least 1.2 units away, so the
        dots show. None when there is none."""
        from .fakehost import preview_of
        pred = preview_of(meta)
        for k in range(0, 60):
            for x in {HarvestTests.X + 0.28125 * k, HarvestTests.X - 0.28125 * k}:
                if not 2.0 < x < 30.0 or (not_x is not None and abs(x - not_x) < 1e-3):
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

    def not_ready(self, since=123, age=0.0):
        """The save's clocks as job 20261209-143522's (the last harvest 123 world s before the save was written), the
        save written `age` s ago."""
        from . import autoharvest, harvest as hv
        c = {"harvested": True, "world": 621144, "last_harvest": 621144 - since, "harvests": 98}
        for p in (unittest.mock.patch.object(autoharvest, "clocks", lambda data: dict(c)),
                  unittest.mock.patch.object(hv, "save_age", lambda game, root: age)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_harvest_not_ready_changes_nothing(self):
        """Job 20261209-143522 (the maintainer's 0.2.91): the game started and the Harvest button clicked with the harvest 477 s
        away, then "stopped at Opening the harvest". Read from the save's clocks before anything else: nothing written,
        quit, started, pressed or clicked, and the first line says when."""
        self.fake.running = True
        self.not_ready()
        before = list(self.fake.events)
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "harvest ready"), json.dumps(j["steps"], indent=1))
        self.assertEqual(j["steps"][-1]["plain"],
                         "The harvest is not ready yet: the next one is in 7:57. Nothing was changed. Try again then.")
        self.assertIn("next harvest in about 477 s", j["steps"][-1]["detail"])
        self.assertEqual([e for e in self.fake.events[len(before):]
                          if isinstance(e, tuple) and e[:2] in (("step", "key"), ("step", "click"))], [])
        self.assertNotIn("quit", self.fake.events)
        self.assert_untouched()

    def test_a_harvest_due_soon_or_within_the_wait_goes_on(self):
        from . import harvest as hv
        self.not_ready(since=600 - hv.READY_GRACE_S)   # due in READY_GRACE_S
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertTrue(next(s for s in j["steps"] if s["name"] == "harvest ready")["ok"])
        self.not_ready(since=400)                       # 200 s away, with a request that waits 240 s for the button
        j = self.harvest(harvest_wait=240)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))

    def test_a_save_written_long_ago_is_ready(self):
        """The game closed for a while: the world clock is credited for the closed time on load (0.95 of the save's age)."""
        self.not_ready(age=500)   # 477 s left when written, 475 s credited: 2 s, within the grace
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))

    def test_a_harvest_let_through_early_waits_for_the_button(self):
        """Due within the grace: the job goes on, and the Harvest button is looked at until it lights (not failed at once
        on a dimmed button)."""
        from . import harvest as hv
        self.not_ready(since=600 - 20)
        o = hv.options({})
        job = unittest.mock.Mock(spec=["ok", "fail", "log", "result"])   # no ready_checked: checked here
        job.result = {}
        self.assertEqual(hv.harvest_ready(self.game, job, open(self.fake.meta(), "rb").read(), o), 20)
        self.assertEqual(o["harvest_wait"], 35.0)
        self.assertIn("up to 35 s", job.ok.call_args[0][1])

    def test_the_saves_age_is_the_games_own_timestamp_when_older(self):
        """The helper's own writes (Apply, Buy) renew the file's write time but not SecondsSince2040, from which the game
        credits the closed time: the larger age counts. A timestamp far off (another clock) is not used."""
        import datetime
        from . import harvest as hv

        def s2040(ago):
            return (datetime.datetime.now() - datetime.datetime(2040, 1, 1)).total_seconds() + hv.GAME_CLOCK_AHEAD - ago
        with unittest.mock.patch.object(self.game.host, "list_dir", lambda d: [{"name": "meta1.yankai",
                                                                               "mtime": time.time() - 30}]):
            self.assertAlmostEqual(hv.save_age(self.game, {"SecondsSince2040": s2040(3600)}), 3600, delta=2)
            self.assertAlmostEqual(hv.save_age(self.game, {"SecondsSince2040": s2040(5)}), 30, delta=2)
            self.assertAlmostEqual(hv.save_age(self.game, {"SecondsSince2040": s2040(-86400)}), 30, delta=2)
            self.assertAlmostEqual(hv.save_age(self.game, {}), 30, delta=2)
        with unittest.mock.patch.object(self.game.host, "list_dir", side_effect=OSError("gone")):
            self.assertIsNone(hv.save_age(self.game, {}))

    def test_fmt_wait(self):
        from .harvest import fmt_wait
        self.assertEqual([fmt_wait(v) for v in (0, 59.6, 61, 477, 3725)], ["0:00", "1:00", "1:01", "7:57", "1:02:05"])

    def test_harvest_happy_path(self):
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"] if s["name"] != "aim read"]  # the agent reads the game's aim first
        self.assertEqual(names[:5], ["read the save", "harvest ready", "crew check", "save through the pause menu",
                                     "quit the game"])  # the launch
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
            self.assertIn(f[:-4], stems(r["frames"]))
        self.assertIn("aim.png", r["frames"])  # the aim look reads the preview dots and the scenery: lossless, never JPEG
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
        self.assertIn("nothing to write", next(s for s in j["steps"] if s["name"] == "write the launch")["detail"])
        self.assertEqual(j["steps"][-1]["name"], "dry run")
        self.assertIsNone(self.fake.launched_aim)
        from . import steptimes   # a dry run is not a harvest: none of its seconds feed the countdown (Codex, #283)
        self.assertEqual(steptimes.load(), {})
        self.assertNotIn("step_secs", j["result"])

    def test_a_build_menu_left_open_is_closed_before_the_harvest(self):
        self.harvest(dry_run=True)
        self.fake.events.clear()
        self.fake.screen = "build"
        j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("quit", self.fake.events)
        clicks = [e[2:4] for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertLess(max(abs(a - b) for a, b in zip(clicks[0], FakeHost.BUILD_X)), 3, clicks)
        self.assertTrue(any("closing it with its X" in ln for ln in j["log"]))

    def test_red_launch_refused_before_any_write(self):
        """A launch the game would draw red (the first hit a face looking straight down right at the launcher) is
        refused at step 1b, before the job quits the game or writes the save: 3 Dec 09:27 a red launch was refused only
        at the aim, after the write, and stayed in the save as its last launch."""
        from .fakehost import preview_of
        pred = preview_of(self.fake.meta())
        lo, hi = save_layout.launch_range(save_layout.parse(open(self.fake.meta(), "rb").read()))
        red = None  # inside the launcher's range: a launch the writer would take (check_launch) and write but for 1b
        for ang in (self.ANG, 117.11, 97.11, 90.0, 60.0, 135.0):
            for k in range(1, 200):
                x = lo + (hi - lo) * k / 200
                if pred(x, ang)["red"]:
                    red = (x, ang)
                    break
            if red:
                break
        if red is None:
            self.skipTest("no red launch in this town")
        self.X = red[0]
        save_layout.check_launch(save_layout.parse(open(self.fake.meta(), "rb").read()),
                                 (red[0], (math.cos(math.radians(red[1])), math.sin(math.radians(red[1])))))
        launch0 = self.launch_in_save()
        sha0 = fake_sha(self.fake.meta())
        j = self.harvest(self.hplan(ang=red[1]))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "aim preview"), json.dumps(j["steps"], indent=1))
        self.assertIn("red", j["steps"][-1]["detail"])
        self.assertIn("before writing anything", j["steps"][-1]["detail"])
        self.assertEqual([s["name"] for s in j["steps"]], ["read the save", "harvest ready", "aim preview"])
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual(fake_sha(self.fake.meta()), sha0, "the save must be untouched")
        self.assertEqual(self.launch_in_save(), launch0, "the save's last launch must be the one it had")
        self.assertIsNone(self.fake.launched_aim)

    def test_red_check_unavailable_refuses_before_a_write(self):
        """In mode save, a town the simulator cannot build for step 1b is refused before anything is written: the check
        cannot vouch for the launch."""
        from unittest import mock
        from . import harvest as hv
        real = hv._preview

        def broken(job, data, name):
            if name == "save-red":
                raise RuntimeError("no town")
            return real(job, data, name)
        sha0 = fake_sha(self.fake.meta())
        with mock.patch.object(hv, "_preview", broken):
            j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "aim preview"), json.dumps(j["steps"], indent=1))
        self.assertIn("nothing written", j["steps"][-1]["detail"])
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual(fake_sha(self.fake.meta()), sha0, "the save must be untouched")

    def test_white_launch_passes_the_red_check(self):
        """The plan's own (white) launch passes step 1b: logged, and the job goes on to write it."""
        j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertTrue(any("aim preview: the plan's launch draws white" in line for line in j.get("log", [])),
                        json.dumps(j.get("log", [])[:12]))

    def test_aim_off_is_not_launched(self):
        j = self.harvest(self.hplan(ang=self.ANG + 2.0))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "aim"))
        self.assertIsNone(self.fake.launched_aim)
        self.assertFalse(any(e[:2] == ("step", "click_here") for e in self.fake.events if isinstance(e, tuple)))

    def test_too_few_dots_retries_from_the_next_pixel(self):
        """A hover card at the cursor hides the preview but for 2 dots (cycle 7, 3 Dec 07:33): the job looks once more
        from the next candidate pixel, a tile or more nearer the launcher, and launches from there."""
        j0 = self.harvest(dry_run=True)
        self.assertEqual(j0["status"], "done", json.dumps(j0["steps"], indent=1))
        first = j0["result"]["cursor"]
        self.assertTrue(first["alternates"], "no next pixel to retry from")
        self.fake.events.clear()
        self.fake.screen = "harvest"
        self.fake.cover_beyond = first["dist_tiles"] - 0.5
        j = self.harvest()
        r = j["result"]
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(r["cursor_first"]["px"], first["px"])
        self.assertFalse(r["check_first"]["ok"])
        self.assertEqual(r["cursor"]["retry_of"], first["px"])
        self.assertLessEqual(r["cursor"]["dist_tiles"], first["dist_tiles"] - 1.0)
        self.assertTrue(r["check"]["ok"])
        self.assertIn("aim-retry.png", r["frames"])  # read for preview dots: lossless
        self.assertLess(abs(r["recorded_launch"]["dangle"]), 0.05)

    def test_too_few_dots_twice_aims_by_the_model(self):
        """The card hides all but 2 dots from either pixel, and those 2 lie on the plan's preview: the camera model
        aims (3 Dec: too few dots is never a reason to refuse a launch)."""
        self.fake.cover_beyond = 0.5  # every cursor pixel: the card hides the preview from either
        j = self.harvest()
        r = j["result"]
        self.assertEqual(j["status"], "done", json.dumps(j["steps"][-1:], indent=1) + json.dumps(r.get("check")))
        self.assertIn("aim-retry.png", r["frames"])  # a long predicted preview: looked once more first
        src = "read aim" if getattr(self.game.host, "agent", False) else "model"  # the agent reads the game's aim
        self.assertEqual(r["check"]["aimed_by"], f"{src}, 2 dots agree")
        self.assertTrue(r["check"]["few_dots"]["ok"])
        self.assertIn(f"{src.upper().replace('MODEL', 'MODEL AIM')} ({src}, 2 dots agree)", json.dumps(j["steps"]))
        self.assertLess(abs(r["recorded_launch"]["dangle"]), 0.05)

    def test_too_few_dots_that_disagree_are_not_launched(self):
        """2 dots seen, off the plan's preview (the pretend game draws aim127's preview, the plan is 8 degrees off):
        refused, with or without --model-aim."""
        self.fake.cover_beyond = 0.5
        for model_aim in (False, True):
            self.fake.events.clear()
            self.fake.screen = "harvest"
            j = self.harvest(self.hplan(ang=self.ANG + 8.0), model_aim=model_aim)
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "aim"), json.dumps(j["steps"], indent=1))
            self.assertIn("DISAGREE", j["steps"][-1]["detail"])
            self.assertIsNone(self.fake.launched_aim)

    def test_clear_bent_fit_says_so(self):
        j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["check"]["aimed_by"], "bent fit")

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
        self.assertIn("nothing to write", next(s for s in j["steps"] if s["name"] == "write the launch")["detail"])

    def test_worker_order_that_cannot_be_written(self):
        """A character the save's worker list does not hold (or no character at all): refused before the game is
        closed, nothing written, nothing launched."""
        with open(os.path.join(ROOT, "data", "characters.json")) as f:
            real = json.load(f)
        absent = [c for c in sorted(real) if c not in self.save_order()]  # real characters this save has not got
        self.assertTrue(absent, "the save holds every character")
        for bad in (["kNotACharacter"], absent[:1]):
            self.fake.events.clear()
            j = self.harvest(self.hplan(order=bad))
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "write the launch"), bad)
            self.assertIn("cannot be written", j["steps"][-1]["detail"])
            self.assertNotIn("quit", self.fake.events)
            self.assert_untouched()
            self.assertIsNone(self.fake.launched_aim)

    def save_staff(self):
        from enums import CHAR_TYPE
        root = save_layout.parse(open(self.fake.meta(), "rb").read())
        return {b["Id"]: CHAR_TYPE[b["WorkerChar"]] for b in save_layout.buildings(root) if b["WorkerChar"] >= 0}

    def swapped(self):
        own = self.save_staff()
        if len(own) < 2:
            self.skipTest("the save has fewer than two worked buildings")
        a, b = sorted(own)[:2]
        return {str(a): own[b], str(b): own[a]}

    def test_staffing_written_with_the_launch(self):
        """The plan's staffing goes into the save with the launch, and is checked on the save the game loaded."""
        want = self.swapped()
        j = self.harvest(dict(self.hplan(), staffing=want))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual({str(c["id"]): c["to"] for c in j["result"]["staff_written"]}, want)
        got = self.save_staff()
        self.assertEqual({k: got[int(k)] for k in want}, want)
        wk = [s for s in j["steps"] if s["name"] == "workers"][0]
        self.assertIn("written into the save", wk["detail"])
        self.assertIsNotNone(self.fake.launched_aim)

    def test_staffing_already_in_save_or_absent_writes_nothing(self):
        self.harvest(dry_run=True)  # the launch is in the save now
        own = {str(k): v for k, v in self.save_staff().items()}
        for plan in (dict(self.hplan(), staffing=own), dict(self.hplan(), staffing={}), self.hplan()):
            self.fake.events.clear()
            self.fake.screen = "harvest"
            j = self.harvest(plan, dry_run=True)
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            self.assertNotIn("quit", self.fake.events)
            self.assertIn("nothing to write", next(s for s in j["steps"] if s["name"] == "write the launch")["detail"])
            self.assertEqual({str(k): v for k, v in self.save_staff().items()}, own)
            self.assertEqual(any(s["name"] == "workers" for s in j["steps"]), bool(plan.get("staffing")))

    def test_staffing_that_cannot_be_written(self):
        """Refused before the game is closed, nothing written, nothing launched."""
        bid = next(iter(self.swapped()))
        for bad in ({bid: "kNotACharacter"}, {bid: "kInfluencer"}, {"99999": "kRecaller"}):
            self.fake.events.clear()
            j = self.harvest(dict(self.hplan(), staffing=bad))
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "write the launch"), bad)
            self.assertIn("workers cannot be written", j["steps"][-1]["detail"])
            self.assertNotIn("quit", self.fake.events)
            self.assert_untouched()
            self.assertIsNone(self.fake.launched_aim)
        with self.assertRaises(save_layout.SaveError):  # malformed: refused before a job starts
            self.game.start_harvest(dict(self.hplan(), staffing=[1]), {"record": False})

    # ---- a Gatherer's Hut's direction (the plan's hut_aim: a search's pick; approved 2026-12-03 10:10) ----
    def hut_save(self):
        """The fake game's save with one building turned into a Gatherer's Hut (save_layout.with_hut: a test copy, its
        direction (0, 0) as for any building the game never aimed). (hut id, another building's id)."""
        data = open(self.fake.meta(), "rb").read()
        hdata, hid, oid = save_layout.with_hut(data, save_layout.parse(data))
        with open(self.fake.meta(), "wb") as f:
            f.write(hdata)
        self.fake.own_sha = fake_sha(self.fake.meta())  # the save as the game itself last wrote it
        self.fake.sync_cache()
        return hid, oid

    def save_hut_dir(self, bid):
        root = save_layout.parse(open(self.fake.meta(), "rb").read())
        return tuple(float(x) for x in next(b for b in save_layout.buildings(root) if b["Id"] == bid)["LauncherAimDir"]["$items"])

    def test_hut_aim_written_with_the_launch(self):
        """The plan's hut_aim goes into the hut's LauncherAimDir in the same save write as the launch, the launcher flag
        is set, the job says so, and the save the game loaded is checked for it."""
        hid, _ = self.hut_save()
        self.assertEqual(self.save_hut_dir(hid), (0.0, 0.0))
        j = self.harvest(dict(self.hplan(), hut_aim={str(hid): 44.0}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        w = j["result"]["hut_aim_written"]
        self.assertEqual([(x["id"], x["from_deg"]) for x in w], [(hid, None)])
        self.assertAlmostEqual(w[0]["to_deg"], 44.0, places=4)
        ax, ay = self.save_hut_dir(hid)
        self.assertAlmostEqual(math.degrees(math.atan2(ay, ax)), 44.0, places=4)
        root = save_layout.parse(open(self.fake.meta(), "rb").read())
        self.assertTrue(root["ShouldRecalculateLaunchers"])
        built = [s for s in j["steps"] if s["name"] == "build the new save"][0]
        self.assertIn("Gatherer's Hut direction", built["detail"])
        hs = [s for s in j["steps"] if s["name"] == "huts"][0]
        self.assertTrue(hs["ok"])
        self.assertIn("written into the save", hs["detail"])
        self.assertIsNotNone(self.fake.launched_aim)

    def test_no_hut_aim_writes_no_hut_direction(self):
        """A plan without hut_aim (or an empty one) writes nothing more than before, in a save that has a hut."""
        hid, _ = self.hut_save()
        for plan in (self.hplan(), dict(self.hplan(), hut_aim={})):
            self.fake.events.clear()
            self.fake.screen = "harvest"
            j = self.harvest(plan, dry_run=True)
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            self.assertEqual(self.save_hut_dir(hid), (0.0, 0.0))
            self.assertNotIn("hut_aim_written", j["result"])
            self.assertFalse(any(s["name"] == "huts" for s in j["steps"]))
            self.assertNotIn("Gatherer", " ".join(s.get("detail") or "" for s in j["steps"]))

    def test_hut_aim_already_in_save_writes_nothing(self):
        hid, _ = self.hut_save()
        plan = dict(self.hplan(), hut_aim={str(hid): 44.0})
        self.harvest(plan, dry_run=True)  # the launch and the direction are in the save now
        held = self.save_hut_dir(hid)
        self.fake.events.clear()
        self.fake.screen = "harvest"
        j = self.harvest(plan, dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("quit", self.fake.events)
        self.assertIn("nothing to write", next(s for s in j["steps"] if s["name"] == "write the launch")["detail"])
        self.assertIn("Gatherer's Hut directions", next(s for s in j["steps"] if s["name"] == "write the launch")["detail"])
        self.assertEqual(self.save_hut_dir(hid), held)
        self.assertNotIn("hut_aim_written", j["result"])
        hs = [s for s in j["steps"] if s["name"] == "huts"][0]
        self.assertNotIn("written into the save", hs["detail"])

    def test_hut_aim_that_cannot_be_written(self):
        """Refused before the game is closed, nothing written, nothing launched: a direction outside the game's 20-160
        degrees, a building that is no Gatherer's Hut, one the save does not hold."""
        hid, oid = self.hut_save()
        for bad in ({str(hid): 10.0}, {str(oid): 90.0}, {"99999": 90.0}):
            self.fake.events.clear()
            j = self.harvest(dict(self.hplan(), hut_aim=bad))
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "write the launch"), bad)
            self.assertIn("Gatherer's Hut directions cannot be written", j["steps"][-1]["detail"])
            self.assertNotIn("quit", self.fake.events)
            self.assert_untouched()
            self.assertIsNone(self.fake.launched_aim)
        for malformed in ([1], {"x": 90.0}, {str(hid): "up"}):  # refused before a job starts
            with self.assertRaises(save_layout.SaveError, msg=malformed):
                self.game.start_harvest(dict(self.hplan(), hut_aim=malformed), {"record": False})

    def test_hut_aim_checked_on_the_loaded_save(self):
        """Without a save write (--keys) a different direction stops the job before the launch, like the workers;
        --any-order goes on and says so."""
        from . import harvest
        hid, _ = self.hut_save()
        root = save_layout.parse(open(self.fake.meta(), "rb").read())
        want, planned = harvest.plan_hut_aim({"hut_aim": {str(hid): 44.0}})
        for mode, any_order in (("keys", False), ("save", False), ("keys", True)):
            job = self.game.start("harvest", lambda j: harvest._check_hut_aim(
                j, root, want, planned, {"mode": mode, "any_order": any_order}), {})
            j = self.run_job(job)
            self.assertEqual(j["status"], "done" if any_order else "failed")
            self.assertIn("directions differ", j["steps"][-1]["detail"])
            self.assertEqual("Run without --keys" in j["steps"][-1]["detail"], mode == "keys" and not any_order)
        # the check after the load allows a last-bit change of the stored vector (0.001 degrees), the write none
        b = next(b for b in save_layout.buildings(root) if b["Id"] == hid)
        ax, ay = save_layout.check_hut_aim(root, want, planned)[hid]
        b["LauncherAimDir"]["$items"] = [ax * (1 + 1e-7), ay]
        self.assertEqual(set(harvest.hut_dirs_differ(root, want, planned)), {hid})
        self.assertEqual(harvest.hut_dirs_differ(root, want, planned, harvest.HUT_CHECK_TOL_DEG), {})
        b["LauncherAimDir"]["$items"] = [ax * 1.001, ay]  # about 0.03 degrees off: a miss
        self.assertEqual(set(harvest.hut_dirs_differ(root, want, planned, harvest.HUT_CHECK_TOL_DEG)), {hid})

    def test_staffing_checked_on_the_loaded_save(self):
        """Without a save write (--keys) a different staffing stops the job before the launch, like a different worker
        order; --any-order goes on and says so."""
        from . import harvest
        root = save_layout.parse(open(self.fake.meta(), "rb").read())
        want, planned = save_layout.load_staffing({"staffing": self.swapped()})
        for mode, any_order in (("keys", False), ("save", False), ("keys", True)):
            job = self.game.start("harvest", lambda j: harvest._check_staffing(
                j, root, want, planned, {"mode": mode, "any_order": any_order}), {})
            j = self.run_job(job)
            self.assertEqual(j["status"], "done" if any_order else "failed")
            self.assertIn("workers differ", j["steps"][-1]["detail"])
            self.assertEqual("Run without --keys" in j["steps"][-1]["detail"], mode == "keys" and not any_order)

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
        self.assertIn("notice1-away", stems(j["result"]["frames"]))

    def test_unknown_dialog_stops(self):
        self.harvest(dry_run=True)
        self.fake.events.clear()
        self.fake.screen = "unknown"
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "harvest mode"))
        self.assertIn("does not know", j["steps"][-1]["detail"])
        self.assertEqual(self.clicks(), [], "an unknown dialog is never clicked")
        self.assertIn("unknown-dialog", stems(j["result"]["frames"]))

    def test_unlock_over_summary_after_launch(self):
        self.fake.after_launch = "unlock"
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([n["kind"] for n in j["result"]["notices"]], ["unlock", "summary"])
        self.assertIn("summary", stems(j["result"]["frames"]))
        self.assertEqual(self.clicks()[-2:], [(1278, 862), (1278, 1142)])

    def test_short_summary_after_launch(self):
        """The summary without its buildings row (no building finished: 320 px shorter, title and Cool elsewhere) is the
        summary, not an unknown dialog (job 20261203-184412 stopped on it; frame sum1844)."""
        self.fake.after_launch = "dialog-short"
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([n["kind"] for n in j["result"]["notices"]], ["summary"])
        self.assertEqual(j["result"]["notices"][0]["how"], "title")
        self.assertEqual(self.clicks()[-1], (1278, 982))

    def test_summary_step_failure_keeps_trace_and_recording(self):
        """After the launch, a failed summary step (here a dialog the job does not know) still keeps the memory trace
        and the recording: _keep_harvest_evidence runs once, then the job stops at 'summary'."""
        from . import harvest as hv
        self.fake.after_launch = "unknown"
        with unittest.mock.patch.object(hv, "_keep_harvest_evidence") as kept:
            j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "summary"))
        self.assertIn("does not know", j["steps"][-1]["detail"])
        self.assertEqual(kept.call_count, 1)
        self.assertNotIn((1278, 1002), self.clicks(), "the unknown dialog is never clicked")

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
        camera model (on copies). A view with no pair is said loudly (UNCALIBRATED); the job aims only because the
        camera guard passed."""
        import harvest_aim as ha
        import harvest_model as hm
        restore, log0 = self.on_copies()
        try:
            self.fake.log_pairs = True
            view = self.std_view()
            z = view["zoom_dist"]
            j = self.harvest()
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            # the standard view got its first exact pair on 3 Dec 06:10 (data/harvest-aim-log.jsonl), so whether it is
            # still "uncalibrated" depends on the log: the job's word for it must match its log line either way
            unc = j["result"]["view"]["uncalibrated"]
            self.assertTrue(j["result"]["camera"]["guard"]["ok"])
            self.assertEqual(any("UNCALIBRATED VIEW" in x for x in j["log"]), bool(unc), j["log"])
            lines = [json.loads(x) for x in open(ha.AIM_LOG_PATH) if x.strip()]
            self.assertEqual(len(lines), len(log0.splitlines()) + 1)
            last = lines[-1]
            self.assertEqual(tuple(last["cursor"]), tuple(j["result"]["cursor"]["px"]))
            self.assertAlmostEqual(last["view"]["zoom_dist"], z, places=6)
            self.assertLess(abs(last["aim_error_deg"]), 0.01, last)
            self.assertNotIn("quarantined", j["result"])
            self.assertFalse(os.path.exists(hm.quarantine_path()))
            cal = j["result"]["calibration"]
            self.assertTrue(cal["written"], cal)
            self.assertIsNone(cal["refused"])
            self.assertEqual(cal["pairs"], len(lines))
            n0 = sum(1 for x in log0.decode().splitlines() if x.strip()
                     and hm._at_view(json.loads(x), z, view["rows"]))
            self.assertEqual(cal["views"][view["key"]]["pairs"], n0 + 1)
            self.assertTrue(all(v["status"] == "ok" for v in cal["views"].values()), cal["views"])
            self.assertEqual(cal["write_guard"]["view"], view["key"])  # the guard checked this town's view
            self.assertEqual(tuple(last["view"]["bounds"]), tuple(view["bounds"]))
            self.assertEqual(hm.last_view()["key"], view["key"])
            e = hm.current_aim_error(view=view)
            self.assertEqual(e, hm.current_aim_error())  # the last harvested town's, when none is given
            self.assertIn(last["aim_error_deg"], e["measured"])
            self.assertEqual(len(e["measured"]), min(n0 + 1, 5))  # the last `recent` (5) harvests at the view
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
            view = self.std_view()
            e = hm.current_aim_error(view=view)
            self.assertEqual((e["deg"], e["known"], e["quarantined_recent"]), (None, False, 1), e)
            self.assertEqual(hm.search_aim_error(view=view)[0], hm.SEARCH_WORST_DEG)
        finally:
            restore()

    def test_refit_guard_gets_the_harvested_towns_view(self):
        """The refit's write guard checks the view of the town the job harvested: 18, 30 and 12 rows alike
        (4 Dec: it checked a stored view, still the 18-row town's, while the town had 30 rows)."""
        import types
        import harvest_aim as ha
        from . import harvest as harvestmod
        hm = harvestmod.hm

        def pit(name):
            with open(os.path.join(ROOT, "data", "fixtures", name, "meta1.yankai"), "rb") as f:
                return ha.town_bounds(save_layout.parse(f.read()))
        # the 18-row pit as bounds (no raw save of that day is tracked)
        for bounds, want in (((8, 0, 24, 18), "Z59.05"), (pit("save-3dec-30rows"), "Z92.99-R30"),
                             (pit("save-2dec-1554"), "Z47.83-R12")):
            v = hm.standard_view(hm.load_model(), bounds)
            restore, _ = self.on_copies()
            try:
                job = types.SimpleNamespace(log=lambda msg: None, result={"view": {
                    k: v[k] for k in ("notches_in", "zoom_dist", "rows", "bounds", "key")}})
                harvestmod._refit(job)
                cal = job.result["calibration"]
            finally:
                restore()
            self.assertEqual((cal["write_guard"]["view"], cal["refused"]), (want, None))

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

    def std_view(self):
        """The view the job wheels to in this save's town (its notches in follow the pit's rows and columns)."""
        import harvest_aim as ha
        import harvest_model as hm
        with open(self.fake.meta(), "rb") as f:
            return hm.standard_view(hm.load_model(), ha.town_bounds(save_layout.parse(f.read())))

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
        r, view = j["result"], self.std_view()
        self.assertAlmostEqual(self.fake.zoom, view["zoom_dist"], places=9)
        # every notch out to the limit, then the view's notches in, 180 ms apart
        self.assertEqual((r["view"]["notches_out"], r["view"]["notches_in"]), (hm.NOTCHES_OUT, view["notches_in"]))
        wheel = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "wheel")]
        self.assertEqual([e[4] for e in wheel], [-120] * hm.NOTCHES_OUT + [120] * view["notches_in"])
        self.assertEqual({e[5] for e in wheel}, {hm.WHEEL_GAP_MS})
        self.assertTrue(r["camera"]["ok"] and r["camera"]["guard"]["ok"], r["camera"])
        self.assertTrue(r["check"]["ok"])
        self.assertLess(abs(r["recorded_launch"]["dangle"]), 0.01)

    def test_harvest_wait_for_the_clock(self):
        """--harvest-wait: the town loads with the Harvest button dimmed (the clock not run out yet); the job looks
        again until it lights, then harvests. Without it the job stops at harvest mode, nothing clicked."""
        from unittest import mock
        from . import harvest as hv
        self.fake.dim_looks = 5  # lit on the 5th look; no fade-in looks (TOWN_FADE_S 0), so only the wait looks again
        with mock.patch.object(hv, "TOWN_FADE_S", 0):
            j = self.harvest(harvest_wait=60)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertTrue(any("looking again until it lights" in ln for ln in j["log"]), j["log"])
        self.assertTrue(any("Harvest button after" in ln and ": lit" in ln for ln in j["log"]), j["log"])

    def test_harvest_wait_runs_out(self):
        """--harvest-wait that runs out: the job stops at harvest mode with the button still dimmed, nothing clicked
        on it."""
        from unittest import mock
        from . import harvest as hv
        self.fake.dim_looks = 100000
        with mock.patch.object(hv, "TOWN_FADE_S", 0):
            j = self.harvest(harvest_wait=2)
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "harvest mode"))
        self.assertIn("dimmed", j["steps"][-1]["detail"])
        self.assertTrue(any("not lit" in ln for ln in j["log"]), j["log"])
        self.assertIsNone(self.fake.launched_aim)

    def test_harvest_wait_not_a_number_refused(self):
        with self.assertRaises(save_layout.SaveError):
            self.game.start_harvest(self.hplan(), {"harvest_wait": "soon"})
        from . import harvest as hv
        self.assertEqual(hv.options({"harvest_wait": float("inf")})["harvest_wait"], hv.HARVEST_WAIT_MAX)

    def test_town_fading_in_after_a_notice(self):
        """While You Were Gone closed, the town behind it still fading in (Harvest button not lit for a few looks):
        looked at again, never clicked meanwhile, then harvested."""
        self.harvest(dry_run=True)  # the launch is in the save now: the next job finds the game open, no reload
        self.fake.events.clear()
        self.fake.screen, self.fake.after_away, self.fake.dim_looks = "away", "town-done", 3
        from unittest import mock
        from . import pause
        with mock.patch.object(pause, "ready", lambda: False):  # no save first: the notice is met at harvest mode
            j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertTrue(any("a notice closed and the Harvest button is not lit yet" in ln for ln in j["log"]), j["log"])
        self.assertEqual([n["kind"] for n in j["result"]["notices"]][:1], ["away"])

    def test_harvest_dimmed_stops_without_wait(self):
        self.fake.dim_looks = 1000
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "harvest mode"))
        self.assertIn("dimmed", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)

    def test_town_still_fading_in_is_looked_at_again(self):
        """Just after the load the Harvest button is not lit yet for a few looks (the fade-in): looked at again,
        never clicked meanwhile, then harvested, no --harvest-wait needed."""
        import harvest_aim as ha
        self.fake.dim_looks = 3
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        harvest_clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")
                          and abs(int(e[2]) - ha.HARVEST_BUTTON[0]) < 30 and abs(int(e[3]) - ha.HARVEST_BUTTON[1]) < 30]
        self.assertEqual(len(harvest_clicks), 1, harvest_clicks)

    def test_late_notice_takes_the_harvest_click(self):
        """While You Were Gone comes up just as the Harvest button is clicked and takes the click: it is closed and
        the Harvest button clicked once more (the only second click)."""
        import harvest_aim as ha
        self.fake.harvest_click = "late-notice"
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        harvest_clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")
                          and abs(int(e[2]) - ha.HARVEST_BUTTON[0]) < 30 and abs(int(e[3]) - ha.HARVEST_BUTTON[1]) < 30]
        self.assertEqual(len(harvest_clicks), 2, harvest_clicks)
        self.assertEqual([n["kind"] for n in j["result"]["notices"]][:1], ["away"])

    def test_zoomed_in_to_the_limit(self):
        """Zoomed in to the limit (not the default zoom after a load): the quick wheel's NOTCHES_OUT notches reach the
        zoom-out limit from there, and the first try finds the view."""
        import harvest_model as hm
        self.fake.zoom = hm.ZOOM_MIN
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        tries = j["result"]["camera"]["tries"]
        self.assertEqual([(t["notches_out"], t["gap_ms"], t["view_ok"]) for t in tries],
                         [(hm.NOTCHES_OUT, hm.WHEEL_GAP_MS, True)])
        self.assertAlmostEqual(self.fake.zoom, hm.ladder_zoom(self.std_view()["notches_in"]), places=9)  # from the limit
        self.assertTrue(j["result"]["check"]["ok"])

    def test_wheel_turns_lost_then_slow(self):
        """The first wheel turn is ignored whole (harvest mode not yet taking input): the quick try is refused, the slow
        one finds the view."""
        import harvest_model as hm
        self.fake.lost_wheels = 1
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        tries = j["result"]["camera"]["tries"]
        self.assertEqual([(t["notches_out"], t["gap_ms"], t["view_ok"]) for t in tries],
                         [(hm.NOTCHES_OUT, hm.WHEEL_GAP_MS, False), (hm.NOTCHES_OUT, hm.WHEEL_SLOW_GAP_MS, True)])

    def test_wheel_never_taken_stops(self):
        self.fake.lost_wheels = 2
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"))
        self.assertEqual(len(j["result"]["camera"]["tries"]), 2)
        self.assertIsNone(self.fake.launched_aim)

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

    def test_town_fit_error_stops_cleanly(self):
        """An error inside the pit fit (which decides the view) is a refusal: the job stops at its camera step, nothing
        launched. An error inside the town fit (only a cross-check) is no refusal: the job goes on, saying so."""
        from . import harvest as harvestmod

        def boom(*a, **k):
            raise FileNotFoundError("data/ref/town/kX.png")
        orig, orig_sc = harvestmod.hc.town_fit, harvestmod.hm.scenery_check
        harvestmod.hc.town_fit = boom
        harvestmod.hm.scenery_check = lambda *a, **k: (None, "no scenery reference (test)", {})  # the fits decide
        self.addCleanup(setattr, harvestmod.hm, "scenery_check", orig_sc)
        try:
            j = self.harvest(dry_run=True)
        finally:
            harvestmod.hc.town_fit = orig
        self.assertNotEqual(self.failed_at(j), "camera", json.dumps(j["steps"], indent=1))
        self.assertIn("town cross-check skipped (the town fit failed (FileNotFoundError", json.dumps(j.get("log", [])))
        self.fake.screen = "harvest"
        orig = harvestmod.hc.pit_fit
        harvestmod.hc.pit_fit = boom
        try:
            j = self.harvest()
        finally:
            harvestmod.hc.pit_fit = orig
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"))
        self.assertIn("the pit fit failed: FileNotFoundError", j["steps"][-1]["detail"])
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


class GrownViewTests(Base):
    """The grown town of 3 Dec (a 16 x 24 pit: its standard view Z72.90-R24, the camera panned 3 tiles by its rows):
    the camera step and the aim frame's check by the same view key. 3 Dec 15:28 the real harvest passed the camera
    step on the stored scenery and stopped at the aim: the aim frame's scenery was looked up as "Z72.90", without
    the rows."""
    save_src = os.path.join(ROOT, "data", "fixtures", "save-3dec-grown")

    def setUp(self):
        super().setUp()
        import harvest_model as hm
        self.hm = hm  # Base gave the test its own scenery folder
        x, aim = save_layout.current_launch(save_layout.parse(open(self.fake.meta(), "rb").read()))
        self.hplan = {"launch_exact": {"x_world": x, "aim": list(aim)}}  # the save's own launch: nothing written

    def harvest(self):
        self.fake.screen = "harvest"
        return self.run_job(self.game.start_harvest(self.hplan, {"record": False, "dry_run": True}))

    def test_grown_view_camera_and_aim_check(self):
        hm = self.hm
        self.assertEqual(self.fake.rows(), 24)
        cpu = self.step_cpu()
        j = self.harvest()  # no reference for the view yet: the pit's rim decides, then the aim frame's pit fit
        cam = j["result"].get("camera") or {}
        self.assertEqual(cam.get("by"), "pit", json.dumps(j["steps"], indent=1))
        self.assertTrue(cam["guard"]["ok"], json.dumps(cam, default=str)[:2000])
        at = j["result"].get("camera_at_aim") or {}
        self.assertEqual((at.get("by"), at.get("ok")), ("pit", True), json.dumps(at, default=str))
        self.assertLess(at["moved_tiles"], 0.25)
        steps = [s for s in j["steps"] if s["name"] == "camera"]
        self.assertTrue(steps and steps[0]["ok"] and "ZoomDist 72.90" in steps[0]["detail"], steps)
        self.assertLess(min(steps[0]["secs"], cpu["camera"]), 10.0)
        self.assertLess(steps[0]["secs"], 60.0)  # wall: a step that waits uses no processor time  # the camera step's budget
        # the scenery reference the real job stores from that frame (a pretend frame is never stored by the job), by
        # the view's key with its rows
        view = os.path.join(self.tmp, "jobs", j["id"], "view.png")
        self.assertTrue(os.path.exists(view), os.listdir(os.path.dirname(view)))
        hm.scenery_write(view, hm.ladder_zoom(1), 24)
        self.assertTrue(all(f.startswith("Z72.90-R24-") for f in os.listdir(hm.SCENERY_DIR)))
        j = self.harvest()  # now the scenery decides the view, and the aim frame is checked on the same reference
        cam = j["result"].get("camera") or {}
        self.assertEqual(cam.get("by"), "scenery", json.dumps(cam, default=str)[:2000])
        at = j["result"].get("camera_at_aim") or {}
        self.assertEqual((at.get("by"), at.get("ok")), ("scenery", True), json.dumps(at, default=str))
        self.assertIn("Z72.90-R24", at["message"])
        self.assertNotIn("the camera moved", json.dumps(j["steps"]))
        # a pan of 0.065 tile towards the launcher (3 px): the pit fit and the town fit both accept a real frame panned
        # so (3 Dec 15:40), the scenery reference does not. The pretend frame's desert is not tied to the world, so the
        # mismatch is given: the pit fit accepts this frame, the job still refuses, keeps the reference, never launches
        from . import harvest as harvestmod
        refs = {f: open(os.path.join(hm.SCENERY_DIR, f), "rb").read() for f in os.listdir(hm.SCENERY_DIR)}
        orig = harvestmod.hm.scenery_check
        harvestmod.hm.scenery_check = lambda *a, **k: (False, "scenery does not match (test: shift [0, 3] px)", {})
        self.addCleanup(setattr, harvestmod.hm, "scenery_check", orig)
        j = self.harvest()
        harvestmod.hm.scenery_check = orig
        self.assertTrue(j["result"]["camera"].get("ok"), "the pit fit should accept: " + json.dumps(j["steps"][-1]))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"), json.dumps(j["steps"], indent=1))
        self.assertIn("differs from this view's reference", j["steps"][-1]["detail"])
        self.assertEqual(refs, {f: open(os.path.join(hm.SCENERY_DIR, f), "rb").read() for f in refs})


    def test_crew_check_takes_the_town_as_is_only_when_nothing_is_written(self):
        """Step 1c's lenient rule (refused only when every worker drops out) is for the town exactly as the save holds
        it; the save's own launch with another worker order is a write, and gets the plan's rule (half the crew)."""
        from unittest import mock
        from . import harvest as harvestmod
        seen = []
        real = harvestmod._refuse_lost_crew

        def spy(*a, **k):
            seen.append(a[7] if len(a) > 7 else k.get("in_save", False))
            return real(*a, **k)
        base = self.hplan
        with mock.patch.object(harvestmod, "_refuse_lost_crew", side_effect=spy):
            self.harvest()
            s0 = harvestmod.save_facts(open(self.fake.meta(), "rb").read())
            swapped = [s0["order"][1], s0["order"][0]]
            self.hplan = {"launch_exact": dict(base["launch_exact"], order=swapped)}
            try:
                self.harvest()
            finally:
                self.hplan = base
        self.assertEqual(seen, [True, False])


class ThirtyRowViewTests(Base):
    """The 30-row town of 3 Dec 19:05-19:08 (a 16 x 30 L-shaped pit, 9 plots; the save the 19:08 job aimed in): harvest mode opens it at its default zoom
    92.99 (GetDefaultZoomDistForBase, unclamped), past the zoom-out limit 90, and the wheel out cannot leave that zoom.
    The 19:05 job expected 90 and refused the view twice (2.34 and 2.37 tile along the view axis)."""
    save_src = os.path.join(ROOT, "data", "fixtures", "save-3dec-30rows")

    def setUp(self):
        super().setUp()
        import harvest_model as hm
        self.hm = hm
        x, aim = save_layout.current_launch(save_layout.parse(open(self.fake.meta(), "rb").read()))
        self.hplan = {"launch_exact": {"x_world": x, "aim": list(aim)}}  # the save's own launch: nothing written
        # the pretend game draws its preview towards the cursor through its own camera, so the aim check fails when the
        # job aimed through another camera (the fake's default is aim127's fixed angle, which tests no camera)
        self.fake.preview_follows_cursor = True

    def harvest(self):
        self.fake.screen = "harvest"
        return self.run_job(self.game.start_harvest(self.hplan, {"record": False, "dry_run": True}))

    def test_opens_past_the_zoom_out_limit(self):
        hm = self.hm
        self.assertEqual(self.fake.rows(), 30)
        D = hm.default_zoom(30, 16)
        cpu = self.step_cpu()
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertAlmostEqual(self.fake.zoom, D, places=9)  # 12 notches out left it where harvest mode opened it
        v = j["result"]["view"]
        self.assertEqual((v["key"], v["notches_in"], v.get("also_view")), ("Z92.99-R30", 0, None))
        self.assertEqual(tuple(v["bounds"]), (8, 0, 24, 30))  # what the refit's guard checks the view over
        cam = j["result"]["camera"]
        self.assertEqual(cam["by"], "pit")
        self.assertEqual((cam["guard"]["ok"], cam["guard"]["view"]), (True, "Z92.99-R30"))
        self.assertEqual(len(cam["tries"]), 1)
        steps = [s_ for s_ in j["steps"] if s_["name"] == "camera"]
        self.assertTrue(steps[0]["ok"] and "ZoomDist 92.99" in steps[0]["detail"], steps)
        self.assertLess(min(steps[0]["secs"], cpu["camera"]), 10.0)
        self.assertLess(steps[0]["secs"], 60.0)  # wall: a step that waits uses no processor time
        self.assertTrue(any("past the zoom-out limit" in line for line in j["log"]), j["log"])
        at = j["result"].get("camera_at_aim") or {}
        self.assertEqual((at.get("by"), at.get("ok")), ("pit", True), json.dumps(at, default=str))
        self.assertTrue(j["result"]["check"]["ok"], json.dumps(j["result"]["check"], default=str)[:1500])

    def test_already_turned_in_ends_at_the_limit(self):
        """Harvest mode already zoomed in (the wheel turned in since it opened): out stops at 90. The job takes that
        frame as the view it is (Z90.00-R30, accepted for this pit) and aims in it."""
        hm = self.hm
        self.fake.zoom = hm.ZOOM_MAX * hm.NOTCH
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertAlmostEqual(self.fake.zoom, hm.ZOOM_MAX, places=9)
        v = j["result"]["view"]
        self.assertEqual((v["key"], v["zoom_dist"], v.get("also_view")), ("Z90.00-R30", hm.ZOOM_MAX, True))
        self.assertEqual(j["result"]["camera"]["guard"]["view"], "Z90.00-R30")
        self.assertTrue(any("not Z92.99-R30" in line for line in j["log"]), j["log"])
        steps = [s_ for s_ in j["steps"] if s_["name"] == "camera"]
        self.assertIn("ZoomDist 90.00", steps[0]["detail"])
        self.assertTrue(j["result"]["check"]["ok"])

    def test_uncalibrated_view_aims_from_the_fitted_camera(self):
        """3 Dec 19:08 exactly: the job expected the view at 90 (before the game's rule was known), the guard relaxed
        to 3 tiles let the frame pass 2.3 tiles along the axis from it, and the aim used the view's camera: the preview
        dots were 0.16-0.20 tile off the plan's. On a view without pairs, a pit fit that far from the view is aimed
        from (harvest_model.fitted_zoom). Why the any-town tests passed then: the pretend game zoomed by the job's own
        rule (out to 90) and drew its pit and preview through the model's camera of its zoom, so it was never at a zoom
        the job did not expect; the guard refused any other before the aim. Checked both ways: with the fitted-camera
        aim switched off, the same run stops at the aim."""
        hm = self.hm
        from . import harvest as harvestmod
        orig_sv, orig_g, orig_f = hm.standard_view, hm.GUARD_ZOOM, hm.FIT_AIM_ALONG

        def at_90(model, bounds):  # the view as the 19:08 job had it
            v = orig_sv(model, bounds)
            return {**v, "zoom_dist": hm.ZOOM_MAX, "key": hm.zkey(hm.ZOOM_MAX, v["rows"]), "also": [],
                    "guard_camera": hm.guard_camera(model, hm.ZOOM_MAX, v["rows"]).tolist()}

        def restore():
            harvestmod.hm.standard_view, harvestmod.hm.GUARD_ZOOM, harvestmod.hm.FIT_AIM_ALONG = orig_sv, orig_g, orig_f
        self.addCleanup(restore)
        harvestmod.hm.standard_view, harvestmod.hm.GUARD_ZOOM = at_90, 3.0
        runs = {}
        for name, fit_aim in (("fitted", orig_f), ("view", 99.0)):
            harvestmod.hm.FIT_AIM_ALONG = fit_aim
            self.fake.zoom, self.fake.launched_aim = None, None
            runs[name] = self.harvest()
        restore()
        j = runs["fitted"]
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertLess(abs(self.fake.zoom - hm.default_zoom(30, 16)), 1e-9)
        v = j["result"]["view"]
        self.assertEqual((v["key"], v["uncalibrated"]), ("Z90.00-R30", True))
        self.assertLess(abs(v["aim_zoom"] - hm.default_zoom(30, 16)), 0.3, v)  # the zoom the pit fit measured
        self.assertTrue(any("aiming from the fitted camera" in line for line in j["log"]), j["log"])
        self.assertTrue(j["result"]["check"]["ok"], json.dumps(j["result"]["check"], default=str)[:1500])
        j = runs["view"]  # the 19:08 behaviour: the view's camera, 2.3 tiles off
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "aim"), json.dumps(j["steps"], indent=1))
        self.assertIsNone(self.fake.launched_aim)

    def test_reference_stored_for_the_wrong_view(self):
        """3 Dec 19:51: a 92.99 frame stored as the Z90.00-R30 reference (by the 19:08 run with the guard relaxed to 3
        tiles) matched, the job took the frame for 90 and aimed with 90's camera: dots 0.18-0.19 tile off. On a view
        without pairs the pit fit runs after a scenery match, and says Z92.99-R30: the job aims there. And a frame
        that far from its view never becomes a reference, whatever the guard's limits are set to."""
        hm = self.hm
        from . import harvest as harvestmod
        j = self.harvest()  # a frame at 92.99 (no reference: the pit decides)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        view = os.path.join(self.tmp, "jobs", j["id"], "view.png")
        hm.scenery_write(view, hm.ZOOM_MAX, 30)  # stored under the wrong view, as 19:08 did
        self.fake.zoom = None
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["view"]["key"], "Z92.99-R30", json.dumps(j["result"]["camera"], default=str)[:1500])
        self.assertTrue(any("SUSPECT SCENERY REFERENCE" in line for line in j["log"]), j["log"])
        self.assertTrue(j["result"]["check"]["ok"])
        # the reference guard: the 19:08 frame (2.34 tile along from 90) never; the 19:05 frames at 92.99 (+0.40) do
        self.assertFalse(harvestmod._reference_guard({"across": 0.0, "along": -2.34}))
        self.assertTrue(harvestmod._reference_guard({"across": 0.0, "along": 0.40}))
        self.assertFalse(harvestmod._reference_guard({}))

    def test_wrong_views_still_refused(self):
        """A pan (0.4 tile across) and a view a notch in from where the pit opens are neither accepted view."""
        hm = self.hm
        self.fake.pan = (0.4, 0.0, 0.0)
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"), json.dumps(j["steps"], indent=1))
        self.assertIsNone(self.fake.launched_aim)
        self.fake.pan = (0.0, 0.0, 0.0)
        self.fake.lost_wheels = 0
        self.fake.zoom = None
        self.fake.opened_zoom = hm.default_zoom(30, 16)
        orig = hm.standard_view

        def one_in(model, bounds):  # the job told to wheel one notch in: from 92.99 that is 75.33, never accepted
            v = orig(model, bounds)
            return {**v, "notches_in": 1}
        from . import harvest as harvestmod
        harvestmod.hm.standard_view = one_in
        self.addCleanup(setattr, harvestmod.hm, "standard_view", orig)
        j = self.harvest()
        harvestmod.hm.standard_view = orig
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"), json.dumps(j["steps"], indent=1))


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

    def test_title_under_a_black_box_is_told_by_its_buttons(self):
        """Job 20261204-154913: the helper's own panel showed in the capture as a black box over the menu's title (NCC
        0.29), and the step stopped. The menu is told by its three buttons, lit where recorded, and saved as usual."""
        self.fake.pause_flow = "covered"
        cfg = self.pause.load_config()
        st, scores = self.pause.classify(self.fake.pause_frame(1), cfg)
        self.assertEqual((st, scores["pause"].get("by")), ("pause", "buttons"), scores)
        self.assertLess(scores["pause"]["ncc"], self.pause.MATCH_MIN)
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("pause -> confirm -> menu", j["steps"][0]["detail"])
        clicks = [e[2:4] for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(len(clicks), 2)
        self.assertLess(max(abs(a - b) for a, b in zip(clicks[0], FakeHost.PAUSE_CLICK)), 5)

    def test_the_job_frame_reads_as_the_pause_menu(self):
        """The frame pause0 of job 20261204-154913 itself (2560x1440, JPEG): the pause menu, its title under the black
        box, a Steam toast bottom right. Told by its buttons, Return to Main Menu where it was recorded; the dimmed menu
        behind the confirm is still not the pause menu (its buttons are not lit)."""
        from .config import ROOT
        cfg = self.pause.load_config()
        with open(os.path.join(ROOT, "data", "fixtures", "harvest", "pause-covered-1549.jpg"), "rb") as f:
            png = f.read()
        st, scores = self.pause.classify(png, cfg)
        self.assertEqual((st, scores["pause"].get("by")), ("pause", "buttons"), scores)
        found, ok = self.pause.find_buttons(png, cfg, "pause")
        self.assertTrue(ok, found)
        self.assertLess(max(abs(a - b) for a, b in zip(found["main_menu"]["centre"], FakeHost.PAUSE_CLICK)), 5)
        found, _ = self.pause.find_buttons(self.fake.pause_frame(3), cfg, "pause")
        self.assertLess(max(v["p95"] for v in found.values()), self.pause.BRIGHT_MIN, found)
        self.assertEqual(self.pause.classify(self.fake.pause_frame(3), cfg)[0], "confirm")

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
        """A ballxpit-helper.exe built without the pause templates (packaging/helper.spec, a tree without data/ref):
        it asks for a manual save instead of pointing at python3 -m helper.pause cut, and leaves the game running."""
        from . import config as hconfig
        frozen = hconfig.FROZEN
        hconfig.FROZEN = True
        self.pause.CONFIG = os.path.join(self.tmp, "nothing.json")
        try:
            j = self.apply()
        finally:
            hconfig.FROZEN = frozen
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("this ballxpit-helper.exe cannot save it", j["steps"][-1]["detail"])
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual(self.keys(), [])
        self.assert_untouched()

    def test_packaged_exe_with_the_templates_saves_through_the_pause_menu(self):
        """A ballxpit-helper.exe built with the harvest's files carries the templates: it saves like python does."""
        from . import config as hconfig
        frozen = hconfig.FROZEN
        hconfig.FROZEN = True
        try:
            j = self.apply()
        finally:
            hconfig.FROZEN = frozen
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([s["name"] for s in j["steps"]][:2], ["save through the pause menu", "quit the game"])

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
        self.assertEqual(len(self.keys()), 1, "no second Esc on a screen it does not know")
        self.assert_untouched()

    def test_swallowed_esc_is_pressed_once_more(self):
        """A player's job (8 December): the first Esc only cleared a hovered plot and the town stayed. One more Esc opens
        the pause menu and the save goes on as usual."""
        self.fake.swallow_esc = 1
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(len(self.keys()), 2)
        self.assertIn("pause -> confirm -> menu", j["steps"][0]["detail"])
        self.assertTrue(any("pressing Esc once more" in ln for ln in j["log"]))

    def test_no_second_esc_when_the_memory_says_not_running(self):
        """The screen still looks like the town but the game's clock stopped (a menu coming up): no second Esc."""
        from . import pause
        self.fake.swallow_esc = 1
        with unittest.mock.patch.object(pause, "_running", return_value=(False, "gameTime stopped")):
            j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertEqual(len(self.keys()), 1)
        self.assert_untouched()

    def test_two_swallowed_escs_stop_without_a_click(self):
        self.fake.swallow_esc = 2
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("pressed twice", j["steps"][-1]["detail"])
        self.assertEqual(len(self.keys()), 2, "never a third Esc")
        clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(clicks, [])
        self.assert_untouched()

    def test_cursor_is_parked_off_the_town_before_the_esc(self):
        """A player (8 December): the cursor rested over a plot for sale, which took the Esc. It is parked below the town
        before the look and the Esc, and again after Continue."""
        from . import pause
        self.fake.hover_box = (1500, 100, 2100, 600)
        self.fake.cursor = (2000, 400)
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(len(self.keys()), 1)
        ev = [e if isinstance(e, str) else tuple(e[:4]) for e in self.fake.events]
        park = ("step", "move", *pause.game_park())
        self.assertLess(ev.index(park), next(i for i, e in enumerate(ev) if e[:3] == ("step", "key", "ESCAPE")))
        quit_at = ev.index("quit")
        self.assertIn(park, ev[quit_at:], "parked again after Continue")

    def test_read_only_agent_files_are_replaced(self):
        """A player (8 December): the bundle's read-only bit went with the copy, and the next start could not write
        BxpAgent.cs. Read-only sources and a read-only old copy: written, and writable afterwards."""
        from . import agent
        src, work = os.path.join(self.tmp, "bundle"), os.path.join(self.tmp, "work")
        os.makedirs(src)
        os.makedirs(os.path.join(work, "bxp-agent"))
        for f in agent.AGENT_FILES:
            for p, text in ((os.path.join(src, f), "new"), (os.path.join(work, "bxp-agent", f), "old")):
                with open(p, "w") as out:
                    out.write(text)
                os.chmod(p, 0o444)
        with unittest.mock.patch.object(agent, "AGENT_DIR", src):
            for _ in range(2):
                d = agent.put_agent_files(work)
                self.assertEqual(d, os.path.join(work, "bxp-agent"))
                for f in agent.AGENT_FILES:
                    with open(os.path.join(d, f)) as got:
                        self.assertEqual(got.read(), "new")
                    self.assertTrue(os.stat(os.path.join(d, f)).st_mode & 0o200, f)

    def test_a_locked_agent_file_goes_to_a_fresh_folder(self):
        from . import agent
        work = os.path.join(self.tmp, "work")
        first = agent.put_agent_files(work)
        real = shutil.copyfile

        def locked(src, dst):  # something holds bxp-agent's BxpAgent.cs
            if dst == os.path.join(first, "BxpAgent.cs"):
                raise PermissionError(13, "Permission denied", dst)
            return real(src, dst)
        with unittest.mock.patch.object(agent.shutil, "copyfile", locked), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            d = agent.put_agent_files(work)
        self.assertEqual(d, os.path.join(work, "bxp-agent-2"))
        self.assertEqual(sorted(os.listdir(d)), sorted(agent.AGENT_FILES))
        self.assertIn("Permission denied", said.getvalue())
        local, temp = os.path.join(self.tmp, "localappdata"), os.path.join(self.tmp, "temp")
        os.makedirs(temp)

        def blocked(*allowed):   # an antivirus: BxpAgent.cs refused everywhere but under these folders
            def copy(src, dst):
                if not dst.startswith(allowed):
                    raise PermissionError(13, "Permission denied", dst)
                return real(src, dst)
            return unittest.mock.patch.object(agent.shutil, "copyfile", copy)
        env = unittest.mock.patch.dict(os.environ, {"LOCALAPPDATA": local})
        tmpdir = unittest.mock.patch.object(agent.tempfile, "tempdir", temp)
        with env, tmpdir, contextlib.redirect_stderr(io.StringIO()):
            notes = []
            with open(os.path.join(first, "BxpAgent.cs"), "w") as f:   # an old copy there, as on the player's PC
                f.write("old")
            with blocked(local + os.sep):
                d = agent.put_agent_files(work, notes)
            self.assertEqual(d, os.path.join(local, "ballxpit-helper", "bxp-agent"))
            self.assertEqual(len(notes), 4, notes)   # the three folders under work_dir, then the one used
            self.assertIn("errno 13", notes[0])
            self.assertIn(os.path.join(first, "BxpAgent.cs"), notes[0])
            self.assertIn("before, the file was there and its folder there", notes[0])
            with blocked(temp + os.sep):
                d = agent.put_agent_files(work, [])
            self.assertTrue(d.startswith(os.path.join(temp, "ballxpit-agent-")), d)
            self.assertEqual(sorted(os.listdir(d)), sorted(agent.AGENT_FILES))
            with blocked(temp + os.sep):
                again = agent.put_agent_files(work, [])
            self.assertEqual(os.listdir(temp), [os.path.basename(again)], "an earlier start's folder is removed")
            with blocked(os.path.join(self.tmp, "nowhere")):
                with self.assertRaises(PermissionError) as failed:
                    agent.put_agent_files(work)
            self.assertEqual(len(failed.exception.agent_notes), 5)

    def test_a_cursor_that_cannot_be_parked_does_not_fail_the_apply(self):
        """The move after Continue is only tidiness: the save is written by then."""
        from . import pause
        real = self.fake.desktop_steps

        def steps(s, timeout=300):
            if s == [["move", *pause.game_park(), 0]]:
                raise RuntimeError("outside the game window")
            return real(s, timeout)
        self.fake.desktop_steps = steps
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertTrue(any("cursor was not moved" in ln for ln in j["log"]))

    def test_the_park_point_is_inside_every_window_shape(self):
        """A point outside the game window refuses the whole step list: 5:4 is the narrowest common shape."""
        import game_view as gv
        from . import pause
        for w, h in ((1280, 1024), (1600, 1200), (1920, 1200), (1920, 1080), (2560, 1440), (3440, 1440)):
            view = gv.make_view(w, h)
            self.assertTrue(view.inside(*view.to_native(*pause.game_park())), f"{w} x {h}")

    def test_without_the_agent_a_players_window_is_read(self):
        """A player (8 December), the job agent blocked: a 2560 x 1440 window at the top of the screen read as unknown,
        since the plain host's pictures expect it 69 px down. Mapped into the window: the town reads, clicks land in it."""
        import harvest_aim as ha
        from PIL import Image
        from .host import Host
        town = Image.open(os.path.join(ROOT, "data", "fixtures", "harvest", FakeHost.FRAMES["town"])).convert("RGB")
        town = town.crop((0, 69, 2560, 1509))  # the maintainer's capture: the game window alone
        for w, h, park, button in ((2560, 1440, (2200, 981), (137, 1016)), (1920, 1080, (1650, 736), (103, 762))):
            grab = Image.new("RGB", (2560, 1509))
            grab.paste(town.resize((w, h), Image.LANCZOS), (0, 0))
            buf = io.BytesIO()
            grab.save(buf, "PNG", compress_level=1)
            self.assertNotEqual(ha.screen_state(buf.getvalue())[0], "town", "the grab as it is does not read")
            ran = []

            class Plain(Host):
                def window_state(self):
                    return {"window": [0, 0, w, h], "on_game_monitor": True, "origin": [0, 0]}

            def run(steps):
                ran.extend(steps)
                return {"shots": {"s": buf.getvalue()}, "cursor": list(park)}
            res = Plain.__new__(Plain)._in_window([["click", *ha.HARVEST_BUTTON, 0], ["move", 2200, 1050, 0],
                                                   ["shot", "s"]], run)
            self.assertEqual(ha.screen_state(res["shots"]["s"])[0], "town", f"{w} x {h}")
            self.assertLessEqual(max(abs(a - b) for a, b in zip(ran[0][1:3], button)), 1, ran[0])
            self.assertEqual(tuple(ran[1][1:3]), park)
            self.assertLessEqual(max(abs(a - b) for a, b in zip(res["cursor"], (2200, 1050))), 1)

    def test_a_key_only_goes_to_the_game_in_front(self):
        """Without the agent's guard, PowerShell checks the front window before every key; a stop is said and raised."""
        from . import host
        key = host.PS_STEPS[host.PS_STEPS.index("$op -eq 'key'"):]
        self.assertLess(key.index("GetForegroundWindow() -ne $gw.h"), key.index("KEv $s[1] $false"))
        h = host.Host.__new__(host.Host)
        with self.assertRaisesRegex(host.HostError, "not in front"):
            h._steps_result('{"stopped": "game-not-in-front", "shots": []}', None, lambda: None)

    def test_a_blocked_game_reader_is_said_in_the_result(self):
        def blocked():
            raise PermissionError(13, "Permission denied", "BxpAgent.cs")
        self.game.local_agent = blocked
        self.game.host.mode = "local"  # a player's own PC
        local = os.path.join(self.tmp, "AppData", "Local")
        patch = unittest.mock.patch.dict(os.environ, {"LOCALAPPDATA": local})
        patch.start()
        self.addCleanup(patch.stop)
        job = self.game.start("harvest", lambda job: self.game.on_screen(job, lambda g: None, remote=True), {})
        for _ in range(500):
            j = self.game.job(job.id)
            if j["status"] != "running":
                break
            time.sleep(0.01)
        said = j["result"]["game_reader"]
        self.assertIn("Your antivirus blocked the helper's game reader: allow ballxpit-helper.exe in it and add the "
                      "folders", said)
        # every folder the reader's files may go in (helper/agent.py _agent_places), never all of %TEMP%
        self.assertIn(os.path.join(os.path.expanduser("~"), "ballxpit-helper") + " and "
                      + os.path.join(local, "ballxpit-helper") + " to its exceptions", said)

    def test_build_menu_is_closed_with_its_x_before_the_esc(self):
        """A player's Buy job (8 December), their frame: the Build menu was open and the step stopped. It is closed with
        its X, then the pause-menu save goes on as usual."""
        self.fake.screen = "build"
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        clicks = [e[2:4] for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(len(clicks), 3, clicks)   # the X, Return to Main Menu, Yes
        self.assertLess(max(abs(a - b) for a, b in zip(clicks[0], FakeHost.BUILD_X)), 3)
        ev = [e if isinstance(e, str) else tuple(e[:3]) for e in self.fake.events]
        self.assertLess(next(i for i, e in enumerate(ev) if e[:2] == ("step", "click")),
                        ev.index(("step", "key", "ESCAPE")), "no key while the Build menu is open")

    def test_while_you_were_gone_is_closed_and_the_save_goes_on(self):
        """Job 20261209-132358 (the maintainer's 0.2.91): While You Were Gone was open and the step stopped ("a notice is open
        ... close it and run this again"). It is closed with its Cool button, as harvest mode does, before any key; the
        save goes on, and the step says so in plain words first."""
        self.fake.screen = "away"
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([n["kind"] for n in j["result"]["notices"]], ["away"])
        ev = [e if isinstance(e, str) else tuple(e[:4]) for e in self.fake.events]
        clicks = [i for i, e in enumerate(ev) if e[:2] == ("step", "click")]
        self.assertEqual(ev[clicks[0]][2:4], tuple(FakeHost.COOLS["away"]), "its Cool button first")
        self.assertLess(clicks[0], next(i for i, e in enumerate(ev) if e[:3] == ("step", "key", "ESCAPE")),
                        "no key while the notice is open")
        step = j["steps"][0]
        self.assertEqual(step["name"], "save through the pause menu")
        self.assertEqual(step["plain"], "The game saved, after the helper closed a While You Were Gone message.")
        self.assertIn("The game showed a While You Were Gone message; the helper closed it and carried on",
                      "\n".join(j["log"]))

    def test_a_dialog_it_does_not_know_stops_unclicked_in_plain_words(self):
        self.fake.screen = "unknown"
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertTrue(j["steps"][-1]["plain"].startswith("A message the helper does not know was open in the game"))
        self.assertEqual(self.keys(), [])
        self.assertEqual([e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")], [])
        self.assert_untouched()

    def test_every_stop_of_the_step_has_plain_words_first(self):
        """9 Dec: every failure's first line in words a player understands, the detail below it. Each
        job.fail of the pause step (and of the notices it closes) carries plain words."""
        import ast
        import inspect
        from . import harvest
        for mod, funcs in ((self.pause, None), (harvest, ("close_notices",))):
            tree = ast.parse(inspect.getsource(mod))
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef) or (funcs and fn.name not in funcs):
                    continue
                for c in ast.walk(fn):
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "fail" \
                            and isinstance(c.func.value, ast.Name) and c.func.value.id == "job":
                        plain = [k for k in c.keywords if k.arg == "plain"]
                        starred = any(isinstance(a, ast.Starred) for a in c.args)   # (words, plain) from _player_stop
                        self.assertTrue(plain or starred, f"{mod.__name__}.{fn.name} line {c.lineno}: no plain words")

    def test_build_menu_that_stays_open_stops(self):
        self.fake.screen, self.fake.build_stuck = "build", True
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("Build menu did not close", j["steps"][-1]["detail"])
        self.assertEqual(len(self.keys()), 0)
        clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(len(clicks), 1, "its X once, never again")
        self.assert_untouched()

    def test_harvest_mode_left_open_goes_to_the_town_first(self):
        """A game left in harvest mode (a dry run stopped at its aim): one Esc back to the town, a look that confirms the
        town, then the pause-menu save as usual."""
        self.fake.screen = "harvest"
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(len(self.keys()), 2)   # harvest mode -> town, town -> pause menu
        self.assertIn("pause -> confirm -> menu", j["steps"][0]["detail"])
        self.assertTrue(any("harvest mode is open" in ln for ln in j["log"]))

    def test_unknown_screen_before_esc_presses_nothing(self):
        """Job 20261203-195738: an Esc while the game was entering a level started the battle ("Layer 7, The Heavenly
        Gates", frame battle1957). A screen the step does not know gets no key at all."""
        self.fake.screen = "entering"
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("does not know", j["steps"][-1]["detail"])
        self.assertIn("no key pressed", j["steps"][-1]["detail"])
        self.assertEqual(self.keys(), [])
        self.assertEqual(self.fake.screen, "entering")
        self.assert_untouched()

    def test_no_save_written_stops(self):
        self.fake.pause_flow = "no-save"
        self.cfg["menu_save_timeout"] = 0.2
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("did not change", j["steps"][-1]["detail"])
        self.assertNotIn("quit", self.fake.events)
        self.assert_untouched()

    def test_idle_on_main_menu_skips_the_pause_save(self):
        """3 Dec 18:18: the game idle on its main menu has nothing unsaved; the job quits it without a pause-menu save
        (it waited 30 s for a write that never comes and failed)."""
        self.fake.screen = "menu"
        self.cfg["menu_save_timeout"] = 120
        t0 = time.monotonic()
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        step = next(s for s in j["steps"] if s["name"] == "save through the pause menu")
        self.assertIn("idle on its main menu", step["detail"])
        self.assertLess(time.monotonic() - t0, 100, "no wait for a save write")
        keys = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "key")]
        clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual((keys, clicks), ([], []), "nothing pressed on the main menu")
        self.assertIn("quit", self.fake.events)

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
        self.assertEqual(names[:8], ["read the save", "harvest ready", "crew check", "write the launch",
                                     "save through the pause menu", "main menu", "click Continue", "town loaded"])
        self.assertIn("harvest mode", names)


class HttpTests(Base):
    # the harvest endpoint launches HarvestTests' fixed 22.1809 / 126.496: drawn white in the pinned town, but red (refused
    # before any write, helper/harvest.py step 1b) in some newest backups (3 Dec 13:19 onward)
    save_src = PINNED_SAVE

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

    def test_save_stamp(self):
        """GET /api/save/stamp: offered in the status, changes when the game writes the save, shared for STAMP_TTL."""
        st = self.req("GET", "/api/status")[2]
        self.assertTrue(st["save_stamp"])
        code, _, a = self.req("GET", "/api/save/stamp")
        self.assertEqual(code, 200)
        self.assertTrue(a["stamp"])
        self.assertEqual(self.req("GET", "/api/save/stamp", token=None)[0], 401)
        meta = self.fake.meta()
        with open(meta, "ab") as f:  # the game writes the save (a run ended): size and time change
            f.write(b"\0")
        self.assertEqual(self.req("GET", "/api/save/stamp")[2]["stamp"], a["stamp"])  # within STAMP_TTL: the same answer
        self.game._stamp["at"] -= self.game.STAMP_TTL + 1
        b = self.req("GET", "/api/save/stamp")[2]
        self.assertNotEqual(b["stamp"], a["stamp"])
        os.remove(meta)
        self.game._stamp["at"] -= self.game.STAMP_TTL + 1
        self.assertIsNone(self.req("GET", "/api/save/stamp")[2]["stamp"])
        self.assertEqual(self.fake.events, [])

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
        # fort-hub, 3 Dec: a plan its search marked NOT ACCEPTABLE is refused on the website's path too (400, refused
        # "not_acceptable", the reason in error) before any job starts; the page's "run anyway" sends force
        a0 = math.radians(126.49593189633657)
        bad = {"launch_exact": {"x_world": 22.1809024810791, "aim": [math.cos(a0), math.sin(a0)]}, "acceptable": False,
               "sites_short": 2, "dead_tiles": [{"id": 111}, {"id": 126}]}
        code, _, r = self.req("POST", "/api/harvest", {"plan": bad, "options": {"dry_run": True}})
        self.assertEqual((code, r.get("refused")), (400, "not_acceptable"), r)
        self.assertIn("NOT ACCEPTABLE", r["error"])
        self.assertIn("2 resource tiles breaking the rule (this search found no spot for them)", r["error"])
        self.assertNotIn("impossible", r["error"].lower())  # 3 Dec 16:25: a search's failure is not a proof
        self.assertFalse(any(j.kind == "harvest" for j in self.game.jobs.values()), "no harvest job was started")
        from . import harvest as hv_
        with self.assertRaises(hv_.PlanRefused):  # the command line's `helper harvest` (start_harvest) refuses too
            self.game.start_harvest(bad, {"dry_run": True})
        # 17:47, 3 Dec: a build-first failure answers refused "hard_rule" (no run anyway), even with force true
        hard = dict(bad, sites_unreached=1, sites=[{"id": 95, "name": "Farm", "bp": 0.0, "left": 15, "harvests": None}])
        code, _, r = self.req("POST", "/api/harvest", {"plan": hard, "options": {"dry_run": True, "force": True}})
        self.assertEqual((code, r.get("refused")), (400, "hard_rule"), r)
        self.assertIn("BUILD-FIRST FAILED", r["error"])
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
        src = selftest_save()  # first: it can skip
        real_input, builtins.input = builtins.input, lambda *a: self.fail("setup asked a question")
        orig_make_host = configmod.make_host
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


class DoubleClickTests(unittest.TestCase):
    """ballxpit-helper.exe double-clicked (packaging/helper_exe.py run() with no arguments), end to end on a pretend
    game PC: the first start writes config.json next to the program with no question and no token on screen, serves,
    and opens the web app with a one-time pairing link; the page swaps the code for the token and reads /api/status; a
    second double-click while it runs only opens the web app again, with a fresh code. What this cannot cover (needs
    the real .exe on Windows): PyInstaller's frozen paths, the console window itself, Windows' default browser."""

    def test_double_click(self):
        import builtins
        import contextlib
        import io
        import socket
        import sys
        sys.path.insert(0, os.path.join(ROOT, "packaging"))
        try:
            import helper_exe
        finally:
            sys.path.pop(0)
        from . import config as configmod
        tmp = tempfile.mkdtemp(prefix="bxp-dclick-")
        path = os.path.join(tmp, "config.json")
        with socket.socket() as so:
            so.bind(("127.0.0.1", 0))
            port = so.getsockname()[1]
        opened, windows = [], []

        stop_all = threading.Event()  # set at the end: stops a window made after a failed wait too

        class Window(windowmod.StatusWindow):  # the real status window, with the browser and its screen stood in
            def __init__(self, *a, **kw):
                kw.update(opener=lambda u: opened.append(u) or True, out=io.StringIO())
                super().__init__(*a, **kw)
                self.stop = stop_all
                windows.append(self)

        saved = (configmod.CONFIG_PATH, configmod.make_host, dict(configmod.DEFAULTS), windowmod.StatusWindow,
                 windowmod.webbrowser.open, builtins.input)
        first, th = {}, None
        try:
            fake = FakeHost(selftest_save(), root=os.path.join(tmp, "pc"))  # one pretend game PC for setup and serving
            configmod.CONFIG_PATH = path
            configmod.make_host = lambda cfg: fake
            configmod.DEFAULTS["port"] = port
            windowmod.StatusWindow = Window
            windowmod.webbrowser.open = lambda u, *a, **k: opened.append(u) or True
            builtins.input = lambda *a: self.fail("the double-click asked a question")
            out = io.StringIO()

            def start():
                with contextlib.redirect_stdout(out):
                    first["rc"] = helper_exe.run()
            t0 = time.time()
            th = threading.Thread(target=start, daemon=True)
            with unittest.mock.patch.object(sys, "argv", ["ballxpit-helper.exe"]):
                th.start()
                while not opened and th.is_alive() and time.time() - t0 < 30:
                    time.sleep(0.05)
            self.assertTrue(opened, f"no browser opened: {first} {out.getvalue()[-500:]}")
            first_secs = time.time() - t0
            cfg = configmod.load(path)
            self.assertEqual((cfg["mode"], cfg["port"]), ("local", port))
            self.assertTrue(cfg["token"])
            self.assertNotIn(cfg["token"], out.getvalue())          # never on screen
            self.assertNotIn(cfg["token"], opened[0])               # nor in the link
            site = DEFAULTS["site_url"].split("#")[0]
            self.assertTrue(opened[0].startswith(site + "#pair="), opened[0])
            self.assertIn(f"&port={port}", opened[0])

            def call(method, url, body=None, token=None, origin="https://ballxpit.alldonesites.com"):
                h = {"Content-Type": "application/json"}
                if origin:
                    h["Origin"] = origin
                if token:
                    h["X-Helper-Token"] = token
                r = urllib.request.Request(f"http://127.0.0.1:{port}{url}", method=method, headers=h,
                                           data=json.dumps(body).encode() if body is not None else None)
                with urllib.request.urlopen(r, timeout=10) as resp:
                    return json.loads(resp.read())
            code = opened[0].split("#pair=")[1].split("&")[0]
            token = call("POST", "/api/pair", {"code": code})["token"]   # what the page does with the link
            self.assertEqual(token, cfg["token"])
            st = call("GET", "/api/status", token=token)
            self.assertIn("save", json.dumps(st).lower())
            self.assertIn("connected", "\n".join(windows[0].lines()))

            # the second double-click: the helper is running, so it only opens the web app again (a new code)
            out2 = io.StringIO()
            with unittest.mock.patch.object(sys, "argv", ["ballxpit-helper.exe"]), contextlib.redirect_stdout(out2):
                self.assertEqual(helper_exe.run(), 0)
            self.assertEqual(len(opened), 2)
            self.assertIn("already running", out2.getvalue())
            code2 = opened[1].split("#pair=")[1].split("&")[0]
            self.assertNotEqual(code2, code)
            self.assertEqual(call("POST", "/api/pair", {"code": code2})["token"], token)
            self.assertEqual(len(windows), 1)                       # no second server, no second window
            print(f"\n  double-click: first start to the browser link {first_secs:.2f} s", file=sys.stderr)
        finally:
            stop_all.set()
            for w in windows:
                w.stop.set()
            if th is not None:
                th.join(10)
            (configmod.CONFIG_PATH, configmod.make_host, defaults, windowmod.StatusWindow, windowmod.webbrowser.open,
             builtins.input) = saved
            configmod.DEFAULTS.clear()
            configmod.DEFAULTS.update(defaults)
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertFalse(th is not None and th.is_alive(), "the helper did not stop with its window")
        self.assertEqual(first.get("rc"), 0)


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


class ForecastActualTests(unittest.TestCase):
    """Forecast vs actual compares with the harvest's own counters (memtrace F lines, reset to 0 at the launch), not
    the save difference, which adds the idle earnings the load credits (director, 3 Dec; n-20261203-0628: wheat 36)."""

    TRACE = "\n".join([
        "# header",
        "F,0,31.39,0.004,0.02,4,0,0,7,36,7,0,0",     # before the launch: the load's idle earnings
        "F,4,31.49,0.004,0.02,5,25,1,0,0,0,0,0",     # the launch resets them
        "F,8,40.00,0.004,0.02,5,16,3,500,10,1,30,0",
        "F,12,57.35,0.004,0.02,0,0,0,964,17,1,51,0",
    ])

    def test_counters_and_report(self):
        from . import memtrace, now
        c = memtrace.counters(memtrace.parse(self.TRACE))
        self.assertEqual({k: c[k] for k in ("gold", "wheat", "wood", "stone")},
                         {"gold": 964, "wheat": 17, "wood": 1, "stone": 51})
        self.assertEqual(c["before_launch"]["wheat"], 36)
        self.assertIsNone(memtrace.counters(memtrace.parse("F,0,1.0,0.004,0.02,5,25,1")))  # an old trace: no counters
        fc = {"gold": {"median": 917.5, "p10": 806, "p90": 953}, "wheat": {"median": 20, "p10": 10, "p90": 30}}
        saves = {"kGold": 971, "kWheat": 53}
        r = now.forecast_vs_actual(fc, {"mem_trace": {"gathered": c}, "gathered": saves})
        self.assertEqual((r["wheat"]["actual"], r["wheat"]["source"], r["wheat"]["saves"]), (17, "counters", 53))
        r = now.forecast_vs_actual(fc, {"gathered": saves})  # no memory trace: the save difference, marked
        self.assertEqual((r["gold"]["actual"], r["gold"]["source"]), (971, "saves"))
        # the job's own read of the counter (at its first standstill after the clock) comes first, with what the
        # town's harvesters sent after it beside it
        r = now.forecast_vs_actual(fc, {"harvest_gathered": {"kGold": 1075, "kStone": 2855, "kWheat": 1889, "kWood": 1278},
                                        "harvest_gathered_later": {"kGold": 21}, "mem_trace": {"gathered": c},
                                        "gathered": saves})
        self.assertEqual((r["gold"]["actual"], r["gold"]["later"], r["gold"]["source"]), (1075, 21, "counters"))
        self.assertEqual((r["wheat"]["actual"], r["wheat"]["saves"]), (1889, 53))
        self.assertNotIn("later", r["wheat"])


class MemTracePositionTests(unittest.TestCase):
    """v2 memory traces: a worker's world position on each B line and the buildings' on P lines (helper/memtrace.py).
    NumWallBounces and LastHitCol stay 0 in a harvest (the game sets them only in battles), so what a worker hit is
    told apart by where it was. Old (v1) traces still parse."""

    V1 = "\n".join([
        "# bxp mem trace v1 t0_unix_ms=1796314808789.5354",
        "F,7.048,22.7906857,0.004172201,0.004172201,4,23,0,0,0,0,0,0",
        "B,100.197,22.8865051,0x1C1533F3C00,15,0,0,0,7.8,0.128931329,0.9916535,0x0,1",
        "B,287.291,23.0739975,0x1C1533F3C00,15,0,1,0,8,0.128931463,-0.9916535,0x0,1",
    ])

    # two workers bounce in one frame, on two buildings that both stepped in it: only the positions tell which is which
    V2 = "\n".join([
        "# bxp mem trace v2 t0_unix_ms=1796314808789.5",
        "P,10,4,6,0,0",
        "P,20,9,6,5,0",
        "P,30,4,1,0,5",
        "F,0,1,0.004,0.004,5,20,2",
        "B,0,1,0xA,15,0,0,0,8,0.1,0.99,0x0,1,0.1,-2",
        "B,0,1,0xB,16,0,0,0,8,0.1,0.99,0x0,1,4.9,-2",
        "K,0,1,10,3,0,0,0,0,0",
        "K,0,1,20,3,0,0,0,0,0",
        "F,4,1.004,0.004,0.004,5,20,2",
        "F,8,1.008,0.004,0.004,5,20,2",
        "K,8,1.008,10,3,1,0,0,0,0",
        "K,8,1.008,20,3,1,0,0,0,0",
        "B,8,1.008,0xA,15,0,1,0,8.2,0.1,-0.99,0x0,1,4.7,0.2",
        "B,8,1.008,0xB,16,0,1,0,8.2,0.1,-0.99,0x0,1,NaN,NaN",
    ])

    def test_v1_still_parses(self):
        from . import memtrace
        p = memtrace.parse(self.V1)
        evs = p["balls"][0x1C1533F3C00]
        self.assertEqual([e["bounces"] for e in evs], [0, 1])
        self.assertEqual([e["pos"] for e in evs], [None, None])
        self.assertEqual(evs[1]["wall_bounces"], 0)
        self.assertNotIn("building_pos", p)
        s = memtrace.summary(p)
        self.assertEqual((s["worker_bounces"], s["worker_lines_with_position"]), (1, 0))

    def test_v2_positions(self):
        from . import memtrace
        p = memtrace.parse(self.V2)
        self.assertEqual(p["balls"][0xA][1]["pos"], (4.7, 0.2))
        self.assertIsNone(p["balls"][0xB][1]["pos"])   # NaN: not read
        self.assertEqual(p["building_pos"][20], {"tile": (9, 6), "pos": (5, 0)})
        self.assertEqual(memtrace.summary(p)["worker_lines_with_position"], 3)

    def test_tile_map(self):
        """An affine world -> tile map (here: 0.5 tile per unit, y flipped, offset) is fitted back from the buildings."""
        from . import memtrace
        rows = [(0.5 * wx + 3, -0.5 * wy + 7, wx, wy) for wx, wy in [(0, 0), (4, 0), (0, 6), (10, 2), (-3, 5)]]
        rows.append((1, 1, float("nan"), float("nan")))   # a building whose position was not read
        m = memtrace.tile_map(rows)
        self.assertEqual(m["n"], 5)
        self.assertLess(m["max_residual"], 1e-6)
        tx, ty = memtrace.to_tile(m, (2.0, 4.0))
        self.assertAlmostEqual(tx, 4.0, places=5)
        self.assertAlmostEqual(ty, 5.0, places=5)
        self.assertIsNone(memtrace.tile_map(rows[:2]))
        r = memtrace.probe_positions(["10,3,7,0,0", "11,5,7,4,0", "12,3,4,0,6", "13,1,1,NaN,NaN"])
        self.assertEqual(r["building_positions_read"], "3/4")
        self.assertLess(r["tile_map"]["max_residual"], 1e-6)

    def test_trace_check_uses_positions(self):
        """Two bounces in one frame, two buildings stepped: the worker with a position takes the nearer building and the
        other worker the one left; with no positions at all both stay unknown (as before)."""
        import sys
        need("tools/trace_check.py")
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import trace_check
        from . import memtrace
        _, _, seqs, hits = trace_check.game_sequences(memtrace.parse(self.V2))
        self.assertEqual(hits, {10: 1, 20: 1})
        self.assertEqual([b[1] for s in seqs for b in s["bounces"]], [20, 10])   # A at (4.7, 0.2): 20; B: what is left
        old = "\n".join(ln for ln in self.V2.splitlines() if not ln.startswith("P,"))
        _, _, seqs, _ = trace_check.game_sequences(memtrace.parse(old))
        self.assertEqual([b[1] for s in seqs for b in s["bounces"]], ["?", "?"])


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


from .update_test import (ApiTests as UpdateApiTests, Ed25519Tests, ManifestTests, UpdaterTests,  # noqa: E402,F401
                          WindowLineTests as UpdateWindowLineTests)  # the self-update (helper/update.py)
from .tray_test import (AutostartTests, ConnectTests, EngineFrameTests, EngineTests, ExeOutputTests,  # noqa: E402,F401
                        TrayTests)  # the icon by the clock, Start with Windows, the engine
from .overlay_test import DoneSignalTests, OverlayTests, StepsTests  # noqa: E402,F401  (the panel on top of the game)
from .gameart_test import GameArtTests  # noqa: E402,F401  (the art reader, on a Unity file built in the test)
from .gamemodels_test import LiveTests, ModelTests, RemoteTests  # noqa: E402,F401  (building models, the game PC, the live view)
from .gamescene_test import CoverTests, EffectTests, SceneTests  # noqa: E402,F401  (town scene, covers, effects)
from .control_test import CapabilityTests, ControlRecordingTests, ControlServerTests, SharedLockTests  # noqa: E402,F401  (site controls)
from .search_test import RouteTests as SearchRouteTests, SearchTests  # noqa: E402,F401  (the site's search on this PC)
from .searchlog_test import Moves as SearchLogMoves, OneCappedFile, PickRule  # noqa: E402,F401  (searches.jsonl)
try:  # the site's Buy / Upgrade / Buy all; helper.autobuy_test run on its own imports this module first
    from .autobuy_test import BuyTests, StepBoughtTests  # noqa: E402,F401
except ImportError as e:
    if "partially initialized" not in str(e):
        raise
from .aimread_test import ReadTests as AimReadTests, ScoreTests as AimScoreTests, SearchTests as AimSearchTests  # noqa: E402,F401
from .aimread_test import TraceAimTests  # noqa: E402,F401  (the aim read from the game before the click)
from .harvest_check_test import FrozenPathsTests, HarvestCheckTests, ToolScriptTests  # noqa: E402,F401  (what a helper .exe build carries for the harvest)
from .overlay_fixed_test import FixedFramePanelTests  # noqa: E402,F401  (the panel and its countdown at a fixed frame time)
from .crewcheck_test import CrewCheckTests  # noqa: E402,F401  (step 1c: a plan whose crew drops out at the launch)


class IdleCreditTests(unittest.TestCase):
    """A reload credits the world at most 125 steps of max(1, gap // 125) s (BuildingMgr.OnSaveLoaded)."""

    def test_idle_credit(self):
        from . import harvest as hv
        self.assertEqual([hv.idle_credit(g) for g in (-5, 0, 41, 124, 125, 244, 250, 300, 100000)],
                         [0, 0, 41, 124, 125, 125, 250, 250, 86375])

    def test_idle_credit_long_gap_with_guild(self):
        """From 7500 s with a built Worker's Guild the load runs its idle-harvest pass and credits the whole gap (7 Dec
        12:56: Earning 43997 seconds, WorldTime +43997, where the 125 steps give 43875)."""
        from . import harvest as hv
        self.assertEqual([hv.idle_credit(g, True) for g in (300, 7499, 7500, 43997, 100000)],
                         [250, 7375, 7500, 43997, 86400])
        self.assertEqual(hv.idle_credit(43997), 43875)
        guild = {"Buildings": {"$array": [{"Type": 78, "CurState": 0}, {"Type": hv.IDLE_MANAGEMENT, "CurState": 0}]}}
        scaffold = {"Buildings": {"$array": [{"Type": hv.IDLE_MANAGEMENT, "CurState": hv.SCAFFOLD}]}}
        self.assertTrue(hv.has_guild(guild))
        self.assertFalse(hv.has_guild(scaffold) or hv.has_guild({}) or hv.has_guild(None))
        before = dict(guild, WorldTime=0, SecondsSince2040=1000)
        self.assertEqual(hv.forecast_secs(before, {"LastHarvestWorldTime": 44006}, 0, None, earning=43997)[1], 43997.0)
        self.assertEqual(hv.offline_range(44006, 43997, False, True), [43994, 44000])

    def test_forecast_offline_is_the_credit(self):
        import datetime
        from . import harvest as hv
        reload_at = datetime.datetime(2040, 1, 1) + datetime.timedelta(seconds=1000 + 244 - hv.GAME_CLOCK_AHEAD)
        secs, off, how = hv.forecast_secs({"WorldTime": 0, "SecondsSince2040": 1000}, {"LastHarvestWorldTime": 144},
                                          0, reload_at)
        self.assertEqual((secs, off), (144, 125.0), how)

    def test_forecast_offline_from_player_log(self):
        """The game's own "Earning <gap> seconds" line (read at the load, job.result load_earning_secs) wins over the
        two-clock estimate: 3 Dec 15:34 the clocks said 13 s, the Farms' ticks in the memory trace 11."""
        import datetime
        from . import harvest as hv
        reload_at = datetime.datetime(2040, 1, 1) + datetime.timedelta(seconds=1000 + 13 - hv.GAME_CLOCK_AHEAD)
        before, after = {"WorldTime": 0, "SecondsSince2040": 1000}, {"LastHarvestWorldTime": 20}
        self.assertEqual(hv.forecast_secs(before, after, 0, reload_at)[1], 13.0)
        secs, off, how = hv.forecast_secs(before, after, 0, reload_at, earning=11)
        self.assertEqual((secs, off), (20, 11.0), how)
        self.assertIn("Earning 11 seconds", how)
        self.assertEqual(hv.forecast_secs(before, after, 0, None, earning=300)[1], 20.0)   # kept within the town seconds


class LoadEarningTests(unittest.TestCase):
    """jobs.load_earning: this load's "Earning <gap> seconds" line, never an older load's (sim-exact review)."""

    def test_this_loads_line(self):
        from .jobs import load_earning
        log = "boot\nEarning 300 seconds of resources\nBuildingMgr:OnSaveLoaded()\nplay\n"
        self.assertEqual(load_earning(log), 300)
        self.assertEqual(load_earning(log, 1), 300)
        two = log + "Earning 11 seconds of resources\nBuildingMgr:OnSaveLoaded()\n"
        self.assertEqual(load_earning(two), 11)
        self.assertEqual(load_earning(two, 2), 11)
        self.assertEqual(load_earning(two, 1), 300)
        # this (second) load logged no Earning line: the first load's 300 is not taken for it
        self.assertIsNone(load_earning(log + "BuildingMgr:OnSaveLoaded()\n", 2))
        self.assertIsNone(load_earning(log + "BuildingMgr:OnSaveLoaded()\n"))
        self.assertIsNone(load_earning("Earning 5 seconds\n"))          # the load is not logged yet
        self.assertIsNone(load_earning(log, 2))                         # nor the second one
        self.assertIsNone(load_earning(""))

    # one message of Player.log as Unity writes it: the text, its stack trace, an empty line
    OFF = ("kWheelwright (33: 43.3125, 14.625) is off screen 5, 2\nUnityEngine.DebugLogHandler:Internal_Log(LogType, LogOption, String, Object)\n"
           "UnityEngine.Logger:Log(LogType, Object)\nUnityEngine.Debug:Log(Object)\nBaseChunkInst:RegisterBuilding(BuildingInst, Boolean, Boolean)\n"
           "BuildingMgr:RegisterBuildingToChunk(BuildingInst, Boolean)\nBuildingMgr:OnSaveLoaded()\nSaveMgr:OnSaveSlotChanged()\n"
           "PlayerPrefsMgr:SetSaveSlot(Int32)\nMainMenuUIMgr:LoadSaveSlot(Int32)\n\n")
    EARN = ("Earning %d seconds of resources (3 hours)\nUnityEngine.DebugLogHandler:Internal_Log(LogType, LogOption, String, Object)\n"
            "UnityEngine.Logger:Log(LogType, Object)\nUnityEngine.Debug:Log(Object)\nBuildingMgr:OnSaveLoaded()\n"
            "SaveMgr:OnSaveSlotChanged()\nPlayerPrefsMgr:SetSaveSlot(Int32)\nMainMenuUIMgr:LoadSaveSlot(Int32)\n\n")

    def test_other_messages_inside_the_load_are_not_loads(self):
        """8 Dec 05:02 (his Player.log after that job, read back from the game PC): the load logs five "is off screen"
        messages from inside OnSaveLoaded before "Earning 11221 seconds", and hundreds after; each stack trace names
        OnSaveLoaded. The line was not found (the job's forecast used the estimate, 11223) from 7 Dec 16:49 on."""
        from .jobs import load_earning
        log = "boot\n\n" + self.OFF * 5 + self.EARN % 11221 + self.OFF * 40 + "play\n"
        self.assertEqual(log.count("OnSaveLoaded"), 46)
        self.assertEqual(load_earning(log, 1), 11221)      # the fast path: no OnSaveLoaded before the click
        self.assertEqual(load_earning(log), 11221)         # the last load of the log
        # read at the load's first line (the fast path reacts at once): the Earning line is not written yet
        early = "boot\n\n" + self.OFF * 2
        self.assertIsNone(load_earning(early, 1))
        self.assertIsNone(load_earning(early))
        # a second load in the same log: its own line, not the first load's (46 OnSaveLoaded before its click)
        two = log + self.OFF * 3 + self.EARN % 7 + self.OFF * 2
        self.assertEqual(load_earning(two, 47), 7)
        self.assertEqual(load_earning(two), 7)
        self.assertEqual(load_earning(two, 1), 11221)
        # the second load's first messages only: not the first load's 11221
        self.assertIsNone(load_earning(log + self.OFF * 3, 47))

    def test_offline_range(self):
        from . import harvest as hv
        self.assertIsNone(hv.offline_range(20, 11, True))
        self.assertEqual(hv.offline_range(20, 13, False), [10, 16])
        self.assertEqual(hv.offline_range(19, 18, False), [15, 19])     # within the town seconds
        self.assertEqual(hv.offline_range(400, 375, False), [371, 379])  # a long gap: at least one credit step


class ModelAimTests(unittest.TestCase):
    """--model-aim launches only on a frame with no readable preview line (helper.harvest)."""

    def test_no_preview_line(self):
        from . import harvest as hv
        few = hv.ha.BENT_MIN_DOTS - 1
        self.assertTrue(hv._no_preview_line({"ok": False, "n_dots_seen": 0}), "straight read, no line")
        self.assertTrue(hv._no_preview_line({"ok": False, "n_dots_seen": 0, "n_red_dots": 5}), "red dots refuse nothing")
        self.assertFalse(hv._no_preview_line({"ok": True}), "a line was read")
        self.assertTrue(hv._no_preview_line({"ok": False, "method": "bent", "n_dots_seen": few}),
                        "bent read, too few dots")
        self.assertFalse(hv._no_preview_line({"ok": False, "method": "bent", "n_dots_seen": few + 5}),
                         "dots seen off the predicted bent line refuse")
        self.assertFalse(hv._no_preview_line({"ok": False, "method": "bent", "plan_red": True, "n_dots_seen": 0}),
                         "the plan's own preview is red")
        self.assertFalse(hv._no_preview_line({"ok": False, "method": "bent", "n_dots_seen": 1, "few": [{}]}),
                         "dots near the plan's preview were checked: they decide, not --model-aim")


class FewDotsTests(unittest.TestCase):
    """The camera model aims a preview with 1-2 dots near the plan's when they agree (helper.harvest._few_dots_agree,
    tools/harvest_aim.check_few)."""

    @staticmethod
    def read(off=0.005, along=0.2, **kw):
        return {"ok": False, "method": "bent", "reason": "only 2 preview dots ...",
                "few": [{"px": [0, 0], "off_tiles": off, "along_tiles": along, "leg": 0, "sigma_tiles": 0.015}], **kw}

    def test_agree(self):
        from . import harvest as hv
        o = hv.options({})
        ok, msg, info = hv._few_dots_agree(self.read(), o)
        self.assertTrue(ok, msg)
        self.assertEqual(info["few_dots"], 1)
        # red dots on screen refuse nothing (4 Dec 04:07: 5 "red dots" of orange scenery; the click fired)
        self.assertTrue(hv._few_dots_agree(self.read(few_red=5), o)[0])

    def test_refused(self):
        from . import harvest as hv
        o = hv.options({})
        for d, why in ((self.read(off=0.05), "off the plan's preview by more than 3 sigma"),
                       (self.read(off=0.05, along=4.0), "off by more than 4 tiles x tan 0.5 degree"),
                       (self.read(plan_red=True), "the plan's preview is red"),
                       ({"ok": False, "method": "bent", "reason": "no preview dots on screen"}, "no dots"),
                       ({"ok": False, "method": "straight"}, "a straight read")):
            self.assertFalse(hv._few_dots_agree(d, o)[0], why)
        self.assertFalse(hv._few_dots_agree(self.read(), hv.options({"mode": "keys"}))[0],
                         "keys mode: the launcher x is not the save's")
        self.assertTrue(hv._few_dots_agree(self.read(off=0.05, along=8.0), o)[0], "far out the angle tolerance rules")

    def test_no_dots_near(self):
        from . import harvest as hv
        only = "only 1 preview dots within 0.3 tile of the plan's predicted preview (need 3 to fit)"
        self.assertTrue(hv._no_dots_near({"ok": False, "method": "bent", "reason": "no preview dots on screen"}))
        self.assertTrue(hv._no_dots_near({"ok": False, "method": "bent", "reason": only}),
                        "1 dot near, but on the launcher sprite (no 'few'): nothing near the preview")
        self.assertFalse(hv._no_dots_near({**self.read(), "reason": only}), "1 dot near the preview, checked")
        self.assertFalse(hv._no_dots_near({"ok": False, "method": "bent", "reason": "only 2 dots within 0.06 tile "
                                           "of the best-fitting predicted preview (of 4 near it)"}), "a failed fit")


def all_tests():
    suite = unittest.defaultTestLoader.loadTestsFromModule(__import__(__name__, fromlist=["x"]))
    from . import selftest_agent  # the same suites through the job agent, the one command, recordings, the CLI
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(selftest_agent))
    from . import fixeddt_test  # the fixed frame time (helper/fixeddt.py), its harvest path through the agent
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(fixeddt_test))
    from . import aimwrite_test  # the launch at an exact aim (helper/aimwrite.py), the same way
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(aimwrite_test))
    from . import memcheck_test  # the game's state and town read before every click (helper/memcheck.py)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(memcheck_test))
    return list(_flat(suite))


def _flat(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from _flat(t)
        else:
            yield t


TIMES_PATH = os.path.join(os.path.expanduser("~"), ".cache", "bxp-selftest-times.json")  # seconds by test id


def _guess_secs(t):
    """A test's seconds before any run was timed: a harvest or the one command ~10, the other jobs on the pretend
    PC ~2.5, the rest a fraction of a second."""
    from . import selftest_agent as sa
    if isinstance(t, (HarvestTests, sa.NowTests)):
        return 10.0
    return 2.5 if isinstance(t, Base) else 0.05


def _batches(tests, times):
    """The run split into batches for the worker processes, longest first: a test of the pretend PC (st.Base) is a
    batch of its own; the quick ones go a class to a batch."""
    by_class, out = {}, []
    for t in tests:
        secs = times.get(t.id(), _guess_secs(t))
        if isinstance(t, Base):
            out.append((secs, [t.id()]))
        else:
            b = by_class.setdefault(type(t), [0.0, []])
            b[0] += secs
            b[1].append(t.id())
    out += [tuple(b) for b in by_class.values()]
    out.sort(key=lambda b: -b[0])
    return [ids for _, ids in out]


class _Collect(unittest.TextTestResult):
    """A worker's result: each test as (id, description, outcome, traceback or "", seconds), as TextTestRunner
    with verbosity 2 would print it."""
    def __init__(self):
        import io
        super().__init__(io.StringIO(), True, 0)
        self.rows = []
        self._t0 = time.perf_counter()  # a class or module fixture can report before any startTest

    def startTest(self, test):
        self._t0 = time.perf_counter()
        super().startTest(test)

    def _row(self, test, outcome, detail=""):
        self.rows.append((test.id(), self.getDescription(test), outcome, detail, time.perf_counter() - self._t0))

    def addSuccess(self, test):
        super().addSuccess(test)
        self._row(test, "ok")

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._row(test, "FAIL", self.failures[-1][1])

    def addError(self, test, err):
        super().addError(test, err)
        self._row(test, "ERROR", self.errors[-1][1])

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self._row(test, f"skipped {reason!r}")

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        self._row(test, "expected failure")

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        self._row(test, "unexpected success")

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)  # a failed subtest: its own row (unittest then reports no success)
        if err is not None:
            kind = "FAIL" if issubclass(err[0], test.failureException) else "ERROR"
            self._row(subtest, kind, (self.failures if kind == "FAIL" else self.errors)[-1][1])


def _worker_init():
    """One thread a worker process: the workers are the parallelism. NumPy's BLAS reads OPENBLAS_NUM_THREADS (set
    before the fork); SciPy's FFT takes workers=-1 (harvest_camera's coarse fit) as one thread per CPU from a count
    it keeps at import, so that count is set to 1 here (the same numbers, without 12 x 12 threads on 12 CPUs)."""
    import importlib
    for m in ("scipy.fft._duccfft.helper", "scipy.fft._pocketfft.helper"):
        try:
            mod = importlib.import_module(m)
        except ImportError:
            continue
        if hasattr(mod, "_cpu_count"):
            mod._cpu_count = 1


def _run_batch(ids):
    """In a worker process: run the tests named, return their rows (_Collect)."""
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(i) for i in ids)
    res = _Collect()
    suite(res)
    return res.rows


def run_parallel(tests, jobs, stream):
    """Run the tests in `jobs` worker processes (a fork of this one where the OS has fork), longest first, and print
    as unittest's TextTestRunner(verbosity=2) does: a line per test as it finishes, the failures and errors, then
    "Ran N tests in S" and OK / FAILED (...). Returns True when every test passed."""
    import concurrent.futures as cf
    import multiprocessing as mp
    try:
        with open(TIMES_PATH) as f:
            times = json.load(f)
    except (OSError, ValueError):
        times = {}
    batches = _batches(tests, times)
    for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):  # one thread a worker (_worker_init);
        os.environ.setdefault(k, "1")  # NumPy is first imported in the workers, after the fork
    ctx = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else "spawn")
    t0 = time.perf_counter()
    rows, lost = [], []
    with cf.ProcessPoolExecutor(max_workers=jobs, mp_context=ctx, initializer=_worker_init) as ex:
        futs = {ex.submit(_run_batch, ids): ids for ids in batches}
        for fut in cf.as_completed(futs):
            try:
                got = fut.result()
            except Exception as e:  # the worker died (a crash, out of memory): its tests count as errors
                import traceback
                tb = "".join(traceback.format_exception(e))
                got = [(i, i, "ERROR", f"worker process failed: {tb}", 0.0) for i in futs[fut]]
                lost += futs[fut]
            for r in got:
                stream.write(f"{r[1]} ... {r[2]}\n")
                stream.flush()
            rows += got
    taken = time.perf_counter() - t0
    reported = {r[0] for r in rows}
    for t in tests:  # a test that never reported (its batch lost, a runner bug): an error, never a silent OK
        tid = t.id()
        if tid not in reported and not any(r[0].startswith(tid + " ") for r in rows):
            rows.append((tid, tid, "ERROR", "no result reported for this test", 0.0))
            stream.write(f"{tid} ... ERROR\n")
            lost.append(tid)
    if not lost:
        try:
            os.makedirs(os.path.dirname(TIMES_PATH), exist_ok=True)
            with open(TIMES_PATH, "w") as f:
                json.dump({r[0]: round(r[4], 3) for r in rows}, f, indent=0, sort_keys=True)
        except OSError:
            pass
    sep1, sep2 = "=" * 70, "-" * 70
    bad = [r for r in rows if r[2] in ("ERROR", "FAIL")]
    stream.write("\n")
    for kind in ("ERROR", "FAIL"):
        for r in rows:
            if r[2] == kind:
                stream.write(f"{sep1}\n{kind}: {r[1]}\n{sep2}\n{r[3]}\n")
    unexpected = [r for r in rows if r[2] == "unexpected success"]
    for r in unexpected:
        stream.write(f"{sep1}\nUNEXPECTED SUCCESS: {r[1]}\n")
    slow = sorted(rows, key=lambda r: -r[4])[:10]
    stream.write(f"{jobs} processes; slowest: " + ", ".join(f"{r[0].split('.', 2)[-1]} {r[4]:.1f}s" for r in slow)
                 + "\n")
    stream.write(f"{sep2}\nRan {len(tests)} test{'s' if len(tests) != 1 else ''} in {taken:.3f}s\n\n")
    infos = []
    nf, ne = sum(r[2] == "FAIL" for r in rows), sum(r[2] == "ERROR" for r in rows)
    ok = not bad and not unexpected
    if nf:
        infos.append(f"failures={nf}")
    if ne:
        infos.append(f"errors={ne}")
    ns = sum(r[2].startswith("skipped") for r in rows)
    nx = sum(r[2] == "expected failure" for r in rows)
    infos += [f"skipped={ns}"] * bool(ns) + [f"expected failures={nx}"] * bool(nx)
    infos += [f"unexpected successes={len(unexpected)}"] * bool(unexpected)
    stream.write(("OK" if ok else "FAILED") + (f" ({', '.join(infos)})" if infos else "") + "\n")
    stream.flush()
    return ok


WORKER_MB = 1100  # a worker's peak memory (a harvest test peaks near 1 GB: full-size frames as float arrays)
RESERVE_MB = 2048  # left free for everything else on the PC


def default_jobs():
    """One worker per CPU core (half the CPU threads: the tests are NumPy work, which a core's second thread barely
    speeds up), and no more than the memory available now holds (Linux: MemAvailable less RESERVE_MB). Measured 3 Dec
    on the dev PC (6 cores, 12 threads, 22 GB): 6 workers 82 s, 8 workers 80 s with twice the CPU, 12 workers 111 s
    (memory reclaim: 4 x the page faults, 6 x the system time)."""
    n = max(1, (os.cpu_count() or 2) // 2)
    try:
        with open("/proc/meminfo") as f:
            avail = next(int(ln.split()[1]) for ln in f if ln.startswith("MemAvailable:")) // 1024
        n = min(n, max(1, (avail - RESERVE_MB) // WORKER_MB))
    except (OSError, StopIteration, ValueError):
        pass
    return n


def counting_off():
    """No anonymous usage counts from the tests (helper/usage.py why_off): BXP_USAGE=off in this process's environment,
    which every worker and every helper a test starts inherits. On 8 Dec the suites' served helpers counted as about
    twenty installs with dozens of harvests each."""
    os.environ["BXP_USAGE"] = "off"


def main(argv=None, jobs=None):
    """Every test, in worker processes (default_jobs(); jobs=1: all in this process, as unittest runs them)."""
    import sys
    counting_off()
    tests = all_tests()
    jobs = jobs or default_jobs()
    if jobs <= 1:
        res = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(tests))
        return 0 if res.wasSuccessful() else 1
    return 0 if run_parallel(tests, min(jobs, len(tests)), sys.stderr) else 1
