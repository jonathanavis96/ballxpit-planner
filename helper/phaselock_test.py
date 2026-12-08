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


def bits(x):
    return struct.unpack("<i", struct.pack("<f", x))[0]


def game_frames(full, phase, dt, before=1, after=1, skip=0):
    """The game's frames around a launch as the agent's watch reads them (a frame: one step of the world clock to the
    next), in f32 as the game adds them: [_gameTime, world clock, harvest clock (bits), CurState, reads]. `before` frames still aiming (the harvest clock full), the
    launch's frame (state 5, the clock's first step, the world clock at `phase`) and `after` frames after it. skip: the
    watch missed the launch's frame and skip - 1 frames after it (the agent's thread lost the processor)."""
    d = f32(dt)
    wp = f32(phase)
    for _ in range(before):   # back from the launch's frame
        wp = f32(wp - d)
        wp = f32(wp + 1.0) if wp < 0 else wp
    rows, gt, rem = [], f32(100.0), f32(full)
    for n in range(-before, after + skip + 1):   # n: frames after the launch's own (0)
        if n >= 0:
            rem = f32(rem - d)
        if not (skip and 0 <= n < skip):
            rows.append([bits(gt), bits(wp), bits(rem), 5 if n >= 0 else 4, 300])
        gt, wp = f32(gt + d), f32(wp + d)
        wp = f32(wp - 1.0) if wp >= 1.0 else wp
    return rows


FRAMES_1202 = [[1106469814, 1063301526, 1109917696, 4, 505], [1106490786, 1063972615, 1109907210, 5, 965], [1106511758, 1064643704, 1109896724, 5, 470]]
FULL_1202, READ_1202 = 1109917696, 0.9177097678184509


FRAMES_1232 = [[1107140149, 1063918179, 1109917696, 4, 401], [1107161121, 1063918179, 1109907210, 5, 1421], [1107182093, 1064589268, 1109896724, 5, 180]]
FULL_1232, READ_1232 = 1109917696, 0.9144651293754578


class LaunchPhase(unittest.TestCase):
    """helper/harvest.py launch_phase: the world clock of the launch's own frame, from the agent's watch."""
    D = 0.03999999910593033   # 25 Hz, the Fast harvest's frame time

    def test_live_8_dec_12_02(self):
        # the frames as the agent read them (job 20261208-120255-now-412727, Fast; that agent keyed them on _gameTime,
        # here each held its own world clock): the last aiming frame at 0.87771, the
        # launch's at 0.91771 with the harvest clock's first step. The forecast from 0.91771: wheat 2,011, wood 1,268,
        # stone 3,001; the game's counter 2,010 / 1,268 / 3,001; from 0.87771 it is 591 off
        fr = FRAMES_1202
        lp = harvest.launch_phase(fr, FULL_1202, self.D, read=READ_1202)
        self.assertEqual((lp["phase"], lp["frames_after"], lp["read_frames_late"]), (0.9177097678184509, 0, 0))
        self.assertEqual(lp["how"], "the launch's own frame, as read")

    def test_the_launchs_own_frame_as_read(self):
        ph = f32(0.9143)
        fr = game_frames(42.0, ph, self.D, before=2)
        self.assertEqual([r[3] for r in fr], [4, 4, 5, 5])
        lp = harvest.launch_phase(fr, bits(42.0), self.D, read=f32(ph + 3 * f32(self.D) - 1.0))
        self.assertEqual((lp["phase"], lp["frames_after"], lp["how"]), (ph, 0, "the launch's own frame, as read"))
        self.assertEqual(lp["read_frames_late"], 3)

    def test_7_dec_21_26_a_read_four_frames_after_the_release(self):
        # released at 0.8601, launched in the next frame (0.9001), read at 0.0201: three frames on.
        # Forecast from the read: 2,368 / 1,684 / 4,449; from 0.9001: 2,235 / 1,573 / 4,225, the game's counter
        ph = f32(0.8600604534149170 + f32(self.D))
        lp = harvest.launch_phase(game_frames(40.0, ph, self.D), bits(40.0), self.D, read=0.02006053924560547)
        self.assertEqual((lp["phase"], lp["frames_after"], lp["read_frames_late"]), (ph, 0, 3))

    def test_across_the_seconds_wrap(self):
        ph = f32(0.01)   # a tick in the launch's own frame: the frame before ended at 0.97
        fr = game_frames(42.0, ph, self.D)
        val = lambda b: struct.unpack("<f", struct.pack("<i", b))[0]   # noqa: E731
        self.assertGreater(val(fr[0][1]), 0.95)
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertEqual(lp["phase"], val(fr[1][1]), "as read, not counted")
        self.assertAlmostEqual(lp["phase"], ph, places=6)
        lp = harvest.launch_phase(game_frames(42.0, f32(0.99), self.D, skip=2), bits(42.0), self.D)   # counted back over it
        self.assertAlmostEqual(lp["phase"], f32(0.99), places=6)

    def test_counted_back_by_the_harvest_clock_when_the_launchs_frame_was_not_seen(self):
        for full, ph, skip in ((42.0, 0.9001, 3), (40.0, 0.5, 1), (34.0, 0.999, 7)):
            fr = game_frames(full, f32(ph), self.D, skip=skip)
            self.assertEqual([r[3] for r in fr], [4, 5, 5], fr)
            lp = harvest.launch_phase(fr, bits(full), self.D)
            self.assertEqual(lp["frames_after"], skip, lp)
            self.assertAlmostEqual(lp["phase"], f32(ph), places=6)
            self.assertEqual(lp["how"], f"counted back {skip} frames by the harvest clock")

    def test_live_8_dec_12_32_frames_keyed_on_game_time_are_refused(self):
        # the agent of that run keyed its frames on _gameTime, and the last read of the frame before the launch's fell
        # between the world clock's step and _gameTime's: it holds the launch frame's world clock (0.91447 twice). The
        # frame before does not lead to the launch's, so no phase; the read at the launch (0.91447) was used and the
        # forecast was the game's counter (1,793 / 1,061 / 2,618). Keyed on the world clock this cannot be read.
        lp = harvest.launch_phase(FRAMES_1232, FULL_1232, self.D, read=READ_1232)
        self.assertIsNone(lp["phase"])
        self.assertIn("does not lead to it", lp["why"])
        # the same launch as the agent reads it now: the frame before with its own world clock
        fr = [list(r) for r in FRAMES_1232]
        fr[0][1] = bits(f32(READ_1232 - f32(self.D)))
        lp = harvest.launch_phase(fr, FULL_1232, self.D, read=READ_1232)
        self.assertEqual((lp["phase"], lp["frames_after"], lp["read_frames_late"]), (READ_1232, 0, 0))

    def test_the_launchs_frame_last_read_before_the_launch(self):
        # the watch's last read of the launch's frame came before the harvest clock's step (its reads at the launch or a
        # lost time slice ran to the frame's end): the clock still full, the next frame has lost two frame times. That frame's world clock is
        # the phase, and counting back from the next agrees
        val = lambda b: struct.unpack("<f", struct.pack("<i", b))[0]   # noqa: E731
        fr = game_frames(42.0, f32(0.5), self.D, before=0)
        fr[0][2], fr[0][3] = bits(42.0), 4
        fr = fr[:2]
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertEqual(lp["frames_after"], 1, lp)
        self.assertAlmostEqual(lp["phase"], f32(0.5), places=6)
        # a frame before that is not the launch's is refused
        bad = [list(r) for r in fr]
        bad[0][1] = bits(f32(0.5 - f32(self.D)))
        lp = harvest.launch_phase(bad, bits(42.0), self.D)
        self.assertIsNone(lp["phase"])
        self.assertIn("is not the launch's", lp["why"])
        # and a full clock one frame before one that has lost three frame times is not the game's
        bad = [list(r) for r in fr]
        bad[1][2] = bits(f32(val(bad[1][2]) - f32(self.D)))
        lp = harvest.launch_phase(bad, bits(42.0), self.D)
        self.assertIsNone(lp["phase"])
        self.assertIn("more than two frame times", lp["why"])

    def test_counting_back_never_gives_one(self):
        fr = game_frames(42.0, f32(1e-9), self.D, skip=1)
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertTrue(lp["phase"] is not None and 0.0 <= lp["phase"] < 1.0, lp)

    def test_one_frame_alone_is_not_taken(self):
        # the watch stopped after the launch's frame and had lost the frame before it: no second read to check it
        fr = game_frames(42.0, f32(0.5), self.D, after=0)[1:]
        self.assertEqual(len(fr), 1)
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertIsNone(lp["phase"])
        self.assertIn("only one frame", lp["why"])
        # with the frame before it, the two agree
        self.assertEqual(harvest.launch_phase(game_frames(42.0, f32(0.5), self.D, after=0), bits(42.0), self.D)["phase"], f32(0.5))

    def test_a_frame_before_that_does_not_lead_to_the_launchs_is_refused(self):
        fr = game_frames(42.0, f32(0.5), self.D, after=0)
        fr[0][1] = bits(f32(0.5 - 3 * self.D))   # a world clock three frames back in the frame just before
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertIsNone(lp["phase"])
        self.assertIn("does not lead to it", lp["why"])

    def test_a_clock_something_else_changed_is_not_counted(self):
        val = lambda b: struct.unpack("<f", struct.pack("<i", b))[0]   # noqa: E731
        fr = game_frames(42.0, 0.5, self.D)
        for r in fr[1:]:   # seconds added to the clock in the launch's frame: it never reads less than full
            r[2] = bits(f32(val(r[2]) + 0.5))
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertIsNone(lp["phase"])
        self.assertIn("no frame after the launch", lp["why"])
        fr = game_frames(42.0, 0.5, self.D)
        for r in fr[1:]:
            r[2] = bits(f32(val(r[2]) - 0.015))
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertIsNone(lp["phase"])
        self.assertIn("not a whole number of frames", lp["why"])

    def test_two_frames_must_agree(self):
        fr = game_frames(42.0, 0.5, self.D)
        fr[2][1] = bits(f32(0.5 + 4 * self.D))   # the frame after the launch's reads a world clock three frames on
        lp = harvest.launch_phase(fr, bits(42.0), self.D)
        self.assertIsNone(lp["phase"])
        self.assertIn("disagree", lp["why"])

    def test_nothing_to_go_by(self):
        full = bits(42.0)
        for fr, fb, dt in (([], full, self.D), (None, full, self.D), (game_frames(42.0, 0.5, self.D), None, self.D),
                           (game_frames(42.0, 0.5, self.D), full, None), (game_frames(42.0, 0.5, self.D)[:1], full, self.D),
                           ([[1, 2], "x", [True, 1, 2, 5]], full, self.D), (game_frames(42.0, 0.5, self.D), bits(float("nan")), self.D)):
            self.assertIsNone(harvest.launch_phase(fr, fb, dt)["phase"], (fr, fb, dt))

    def test_the_forecast_runs_from_it(self):
        ph, d = f32(0.9001), f32(self.D)
        late = f32(ph + 3 * d - 1.0)
        aw = {"world_progress": late, "world_torn": False,
              "launch_phase": harvest.launch_phase(game_frames(42.0, ph, self.D), bits(42.0), self.D, read=late)}
        j = job_with({"fixed_dt": {"dt": self.D}, "aim_write": aw}, 0.9)
        self.assertEqual(harvest.world_phase(j, self.D), ph)
        j.result["phase_lock"] = harvest._phase_lock_result(j, {"lock_hit": True})
        harvest.phase_lock_landed(j)
        pl = j.result["phase_lock"]
        self.assertEqual((pl["got"], pl["got_from"]), (ph, "the launch's own frame, as read"))
        self.assertAlmostEqual(pl["frames_off"], 0, places=1)
        # not confirmed: the read at the launch, as before
        aw["launch_phase"] = {"phase": None, "why": "two frames' reads disagree"}
        self.assertEqual(harvest.world_phase(j, self.D), late)
        harvest.phase_lock_landed(j)
        self.assertEqual(j.result["phase_lock"]["got_from"], "the read at the launch")
        # a phase counted at another frame time is not this harvest's
        aw["launch_phase"] = {"phase": 0.25, "dt": 0.005, "how": "the launch's own frame, as read"}
        self.assertEqual(harvest.world_phase(j, self.D), late)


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
