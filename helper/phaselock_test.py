"""The world clock's phase at the launch and the phase-locked launch (helper/harvest.py world_phase, _lock_of,
phase_lock_landed): `python3 -m helper.phaselock_test`."""
import struct
import types
import unittest

from . import harvest

DT = 0.005813952535390854   # 172 fps (helper/fixeddt.py)


def f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def job_with(result, lock_phase=None):
    return types.SimpleNamespace(result=result, lock_phase=lock_phase, fixed_choice=None)


class WorldPhase(unittest.TestCase):
    def test_the_read_as_it_is_in_f32(self):
        j = job_with({"aim_write": {"world_progress": f32(0.5), "world_torn": False}})
        self.assertEqual(harvest.world_phase(j, DT), f32(0.5))

    def test_n_20261205_2216_read_lies_in_the_trace_fit(self):
        # the first memory trace with the read: every one of its 14 regrowths falls on a tick for phases 0.012-0.017
        # (trace_check tick_phase, one frame wide) and on none one frame below, where the old one-frame offset put it
        j = job_with({"aim_write": {"world_progress": 0.013308756053447723, "world_torn": False}})
        p = harvest.world_phase(j, DT)
        self.assertTrue(0.0117 <= p < 0.0174, p)

    def test_none_when_torn_missing_or_no_dt(self):
        self.assertIsNone(harvest.world_phase(job_with({"aim_write": {"world_progress": 0.5, "world_torn": True}}), DT))
        self.assertIsNone(harvest.world_phase(job_with({"aim_write": {}}), DT))
        self.assertIsNone(harvest.world_phase(job_with({"aim_write": {"world_progress": 0.5}}), None))

    def test_garbage_read_ends(self):
        p = harvest.world_phase(job_with({"aim_write": {"world_progress": -1e10, "world_torn": False}}), DT)
        self.assertTrue(p is None or 0.0 <= p < 1.0, p)


class PhaseLock(unittest.TestCase):
    def test_lock_needs_a_plan_phase_and_a_fixed_frame_time(self):
        self.assertIsNone(harvest._lock_of(job_with({}, 0.9)))   # no fixed frame time
        self.assertIsNone(harvest._lock_of(job_with({"fixed_dt": {"dt": DT}}, None)))   # a plan without tick_phase
        self.assertIsNone(harvest._lock_of(job_with({"fixed_dt": {"dt": DT}}, 1.5)))
        # the key goes up one frame before the plan's phase: the launch's frame adds that frame
        self.assertEqual(harvest._lock_of(job_with({"fixed_dt": {"dt": DT}}, 0.9)), ((0.9 - DT) % 1.0, DT))
        t, _ = harvest._lock_of(job_with({"fixed_dt": {"dt": DT}}, 0.001))   # across the wrap
        self.assertAlmostEqual(t, 1.0 + 0.001 - DT)

    def test_landed_frames_off(self):
        plan = 0.8998490578119728
        for frames in (0, 1, -2):
            got = f32(plan + frames * DT)
            j = job_with({"fixed_dt": {"dt": DT}, "aim_write": {"world_progress": got, "world_torn": False}}, plan)
            j.result["phase_lock"] = harvest._phase_lock_result(j, {"lock_hit": True, "lock_wait_ms": 412.0})
            harvest.phase_lock_landed(j)
            pl = j.result["phase_lock"]
            self.assertAlmostEqual(pl["frames_off"], frames, places=1)
            self.assertEqual((pl["plan_phase"], pl["hit"], pl["wait_ms"]), (plan, True, 412.0))
            self.assertAlmostEqual(pl["target"], plan - DT)

    def test_landed_across_the_wrap(self):
        # plan just after a whole second, the launch just before it: one frame early, not a whole second
        plan = 0.001
        got = f32(1.0 - DT + plan)
        j = job_with({"fixed_dt": {"dt": DT}, "aim_write": {"world_progress": got, "world_torn": False}}, plan)
        j.result["phase_lock"] = harvest._phase_lock_result(j, {"lock_hit": True})
        harvest.phase_lock_landed(j)
        self.assertAlmostEqual(j.result["phase_lock"]["frames_off"], -1, places=1)


class PlanPhase(unittest.TestCase):
    """Every plan the helper harvests has a phase to lock to: its own, else the engine's (website plans, Harvest now)."""
    def test_the_plans_own(self):
        self.assertEqual(harvest.plan_phase({"tick_phase": 0.25}), (0.25, "the plan"))

    def test_the_engines_when_the_plan_has_none(self):
        real = harvest.engine.caps
        try:
            harvest.engine.caps = lambda: {"plan_tick_phase": 0.8998490578119728}
            for plan in ({}, {"tick_phase": None}, {"tick_phase": 1.5}, {"tick_phase": True}):
                ph, src = harvest.plan_phase(plan)
                self.assertEqual(ph, 0.8998490578119728)
                self.assertIn("the engine", src)
            harvest.engine.caps = lambda: {}   # an engine older than the lock
            ph, src = harvest.plan_phase({})
            self.assertIsNone(ph)
            self.assertIn("older", src)

            def gone():
                raise harvest.engine.EngineError("missing")
            harvest.engine.caps = gone
            self.assertEqual(harvest.plan_phase({}), (None, "the plan carries no phase and the engine gives none (missing)"))
        finally:
            harvest.engine.caps = real

    def test_skip_reasons(self):
        j = job_with({}, None)
        j.lock_phase_from = "the plan carries no phase and the engine gives none (missing)"
        self.assertEqual(harvest._lock_skip(j), j.lock_phase_from)
        self.assertIn("no fixed frame time", harvest._lock_skip(job_with({}, 0.9)))
        self.assertIsNone(harvest._lock_skip(job_with({"fixed_dt": {"dt": DT}}, 0.9)))


if __name__ == "__main__":
    unittest.main()
