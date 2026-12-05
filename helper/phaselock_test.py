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
    def test_one_step_off_in_f32(self):
        j = job_with({"aim_write": {"world_progress": f32(0.5), "world_torn": False}})
        self.assertEqual(harvest.world_phase(j, DT), f32(f32(0.5) - f32(DT)))

    def test_wraps_at_zero(self):
        # a tick in the launch's own frame: the progress read is below one step
        j = job_with({"aim_write": {"world_progress": f32(0.002), "world_torn": False}})
        p = harvest.world_phase(j, DT)
        assert p is not None
        self.assertTrue(0.99 < p < 1.0, p)

    def test_none_when_torn_missing_or_no_dt(self):
        self.assertIsNone(harvest.world_phase(job_with({"aim_write": {"world_progress": 0.5, "world_torn": True}}), DT))
        self.assertIsNone(harvest.world_phase(job_with({"aim_write": {}}), DT))
        self.assertIsNone(harvest.world_phase(job_with({"aim_write": {"world_progress": 0.5}}), None))


class PhaseLock(unittest.TestCase):
    def test_lock_needs_a_plan_phase_and_a_fixed_frame_time(self):
        self.assertIsNone(harvest._lock_of(job_with({}, 0.9)))   # no fixed frame time
        self.assertIsNone(harvest._lock_of(job_with({"fixed_dt": {"dt": DT}}, None)))   # a plan without tick_phase
        self.assertIsNone(harvest._lock_of(job_with({"fixed_dt": {"dt": DT}}, 1.5)))
        self.assertEqual(harvest._lock_of(job_with({"fixed_dt": {"dt": DT}}, 0.9)), (0.9, DT))

    def test_landed_frames_off(self):
        plan = 0.8998490578119728
        for frames in (0, 1, -2):
            got = f32(plan + frames * DT)
            j = job_with({"fixed_dt": {"dt": DT}, "aim_write": {"world_progress": f32(got + DT), "world_torn": False}}, plan)
            j.result["phase_lock"] = harvest._phase_lock_result(j, {"lock_hit": True, "lock_wait_ms": 412.0})
            harvest.phase_lock_landed(j)
            pl = j.result["phase_lock"]
            self.assertAlmostEqual(pl["frames_off"], frames, places=1)
            self.assertEqual((pl["plan_phase"], pl["hit"], pl["wait_ms"]), (plan, True, 412.0))

    def test_landed_across_the_wrap(self):
        # plan just after a whole second, the launch just before it: one frame early, not a whole second
        plan = 0.001
        got = f32(1.0 - DT + plan)
        j = job_with({"fixed_dt": {"dt": DT}, "aim_write": {"world_progress": f32(got + DT - 1.0), "world_torn": False}}, plan)
        j.result["phase_lock"] = harvest._phase_lock_result(j, {"lock_hit": True})
        harvest.phase_lock_landed(j)
        self.assertAlmostEqual(j.result["phase_lock"]["frames_off"], -1, places=1)


if __name__ == "__main__":
    unittest.main()
