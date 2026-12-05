"""The harvest log (helper/harvestlog.py): save stamps to wall time, points kept once, backups backfilled, and the
helper's GET /api/harvests answer.  python3 -m unittest helper.harvestlog_test"""
import os
import shutil
import tempfile
import time
import unittest

from . import harvestlog
from .harvestlog import HarvestLog, harvests_of, stamp_time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAVE = os.path.join(ROOT, "data", "fixtures", "save-2dec-1554", "meta1.yankai")
NOW = 1796470000.0  # 5 Dec 2026


class StampTime(unittest.TestCase):
    def test_this_pc_ns(self):
        self.assertAlmostEqual(stamp_time("347144:1796299908733000000", NOW), 1796299908.733, places=3)

    def test_game_pc_ticks(self):
        # 2026-12-05 11:18:02.4106273 UTC as .NET ticks
        ticks = harvestlog.TICKS_1970 + int(1796469482.4106273 * 1e7)
        self.assertAlmostEqual(stamp_time(f"351000:{ticks}", NOW), 1796469482.41, places=2)

    def test_no_time(self):
        for s in (None, "", "abc", "da39a3ee5e6b4b0d3255bfef95601890afd80709", "12:x", "12:5", f"1:{int((NOW + 86400) * 1e9)}"):
            self.assertIsNone(stamp_time(s, NOW), s)


class Log(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.log = HarvestLog(self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_keeps_a_point_when_the_count_changes(self):
        self.assertTrue(self.log.note(100.0, 5))
        self.assertFalse(self.log.note(160.0, 5))  # the same count later: nothing new
        self.assertTrue(self.log.note(200.0, 6))
        self.assertTrue(self.log.note(50.0, 4))     # an older point (a backup) goes in its place
        self.assertFalse(self.log.note(None, 7))
        self.assertFalse(self.log.note(300.0, None))
        self.assertEqual(self.log.points(), [[50.0, 4], [100.0, 5], [200.0, 6]])
        self.assertEqual(HarvestLog(self.dir).points(), [[50.0, 4], [100.0, 5], [200.0, 6]])  # on disk

    def test_makes_its_folder(self):
        # a fresh helper: no jobs folder until its first job (Codex, PR #303)
        log = HarvestLog(os.path.join(self.dir, "jobs"))
        self.assertTrue(log.note(100.0, 5))
        self.assertEqual(log.points(), [[100.0, 5]])

    def test_two_logs_on_one_file_lose_no_point(self):
        # two Games on one jobs folder (Codex, PR #303): every point from both kept
        import threading
        a, b = HarvestLog(self.dir), HarvestLog(self.dir)
        self.assertIs(a.lock, b.lock)
        ts = [threading.Thread(target=(a if i % 2 else b).note, args=(100.0 + i, i)) for i in range(40)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual([h for _, h in a.points()], list(range(40)))
        self.assertEqual([f for f in os.listdir(self.dir) if f.endswith(".tmp")], [])

    def test_keeps_the_last_points_only(self):
        old = harvestlog.POINTS_KEPT
        harvestlog.POINTS_KEPT = 3
        try:
            for i in range(5):
                self.log.note(100.0 + i, i)
        finally:
            harvestlog.POINTS_KEPT = old
        self.assertEqual([h for _, h in self.log.points()], [2, 3, 4])

    def test_a_broken_line_is_skipped(self):
        with open(self.log.path, "w") as f:
            f.write('[1, 2]\nnot json\n[3, "x"]\n[4, 5]\n')
        self.assertEqual(self.log.points(), [[1, 2], [4, 5]])

    def test_reads_harvests_from_a_save(self):
        with open(SAVE, "rb") as f:
            data = f.read()
        h = harvests_of(data)
        self.assertIsInstance(h, int)
        self.assertIsNone(harvests_of(b"not a save"))
        self.assertTrue(self.log.note_save(data, 1000.0))
        self.assertEqual(self.log.points(), [[1000.0, h]])

    def test_backfills_from_backups_once(self):
        b = os.path.join(self.dir, "backups")
        for name in ("20261202-155453", "20261203-014843-pre-restore", "notatime"):
            os.makedirs(os.path.join(b, name))
            shutil.copy(SAVE, os.path.join(b, name, "meta1.yankai"))
        os.makedirs(os.path.join(b, "20261204-010101"))  # no save in it
        self.assertEqual(self.log.backfill(b), 1)  # the same count twice: the earlier time only
        self.assertEqual(self.log.backfill(b), 0)
        pts = self.log.points()
        self.assertEqual(len(pts), 1)
        self.assertEqual(pts[0][0], time.mktime(time.strptime("20261202-155453", "%Y%m%d-%H%M%S")))
        self.assertEqual(HarvestLog(self.dir).backfill(os.path.join(self.dir, "missing")), 0)


class Endpoint(unittest.TestCase):
    def test_game_answers_harvests(self):
        from .jobs import Game

        d = tempfile.mkdtemp()
        try:
            class Host:
                mode = "local"

                def read_file(self, p):
                    with open(SAVE, "rb") as f:
                        return f.read()

            g = Game({"backup_dir": os.path.join(d, "none")}, Host(), jobs_dir=d)
            g.save_path = lambda: SAVE
            g._stamp = {"stamp": "1:1796299908733000000", "at": time.time()}
            data = g.read_save()
            for _ in range(100):  # the point is kept off the request's thread
                if g.harvest_log.points():
                    break
                time.sleep(0.02)
            self.assertEqual(g.harvests(), {"points": [[1796299908.733, harvests_of(data)]]})
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
