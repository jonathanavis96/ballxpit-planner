"""steptimes: the countdown's seconds from measured steps (python3 -m unittest helper.steptimes_test)."""
import os
import tempfile
import time
import unittest

from . import jobs, steps, steptimes


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-steptimes-")
        self.addCleanup(setattr, steptimes, "STORE", steptimes.STORE)
        steptimes.STORE = os.path.join(self.tmp, "step-times.json")

    def test_defaults(self):
        n = steptimes.step_secs("normal")
        self.assertEqual(n, {k: v[1] for k, v in steps.STEPS.items()})
        f = steptimes.step_secs("fast")
        self.assertEqual(f["start"], steptimes.FAST_DEFAULTS["start"])
        self.assertEqual(f["save"], steps.STEPS["save"][1])
        self.assertIsNone(steptimes.flight_ratio("fast"))

    def test_medians_of_the_last_keep(self):
        for v in (1, 2, 3, 100, 4, 5, 6, 7, 8):
            steptimes.record("fast", {"view": v, "bogus": 3, "load": -1})
        d = steptimes.load()
        self.assertEqual(d["fast"]["steps"]["view"], [3, 100, 4, 5, 6, 7, 8])
        self.assertNotIn("bogus", d["fast"]["steps"])
        self.assertNotIn("load", d["fast"]["steps"])
        self.assertEqual(steptimes.step_secs("fast")["view"], 6)
        self.assertEqual(steptimes.step_secs("normal")["view"], steps.STEPS["view"][1])  # modes apart

    def test_flight_ratio(self):
        steptimes.record("fast", {}, flight={"game_s": 22.9, "real_s": 8.5})
        steptimes.record("fast", {}, flight={"game_s": 30.0, "real_s": 10.0})
        steptimes.record("fast", {}, flight={"game_s": 5.0, "real_s": 0.1})   # not a measurement
        self.assertAlmostEqual(steptimes.flight_ratio("fast"), (22.9 / 8.5 + 3.0) / 2, places=3)

    def test_mode_of(self):
        self.assertEqual(steptimes.mode_of(True, True), "fast")
        self.assertEqual(steptimes.mode_of(True, False), "normal")
        self.assertEqual(steptimes.mode_of(False, True), "normal")


class JobTimingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-steptimes-")
        self.addCleanup(setattr, steptimes, "STORE", steptimes.STORE)
        steptimes.STORE = os.path.join(self.tmp, "step-times.json")

    def job(self):
        return jobs.Job("harvest", jobs_dir=self.tmp)

    def test_a_job_keeps_its_steps_and_passed_over_ones(self):
        j = self.job()
        j.set_mode("fast")
        self.assertEqual([e["secs"] for e in j.plan if e["id"] == "start"], [steptimes.FAST_DEFAULTS["start"]])
        clock = [1000.0]
        orig = time.time
        time.time = lambda: clock[0]
        try:
            for step, secs in (("start", 7.5), ("view", 2.0), ("harvest", 8.5), ("read", 0.5)):
                j.doing(step)
                clock[0] += secs
            j.result["harvest_flight"] = {"game_s": 22.9, "real_s": 8.4}
            j.end("done")
            j.end("done")   # twice: kept once
        finally:
            time.time = orig
        got = steptimes.load()["fast"]
        self.assertEqual(got["steps"]["start"], [7.5])
        self.assertEqual(got["steps"]["read"], [0.5])
        self.assertEqual(got["steps"]["load"], [0.0])     # passed over after the first step
        self.assertEqual(got["steps"]["aim"], [0.0])
        self.assertNotIn("save", got["steps"])            # before the first step: unknown
        self.assertEqual(len(got["flight"]), 1)
        self.assertEqual(j.result["step_secs"]["mode"], "fast")
        # the next job's countdown at "start": what really followed
        k = self.job()
        k.set_mode("fast")
        k.doing("start")
        n, of, left = steps.progress(k.plan, "start", 0.0)
        self.assertAlmostEqual(left, 7.5 + 2.0 + 8.5 + 0.5, places=1)

    def test_a_failed_job_keeps_nothing(self):
        j = self.job()
        j.set_mode("fast")
        j.doing("start")
        j.end("failed")
        self.assertEqual(steptimes.load(), {})

    def test_no_mode_keeps_nothing(self):
        j = self.job()
        j.doing("start")
        j.end("done")
        self.assertEqual(steptimes.load(), {})


if __name__ == "__main__":
    unittest.main()
