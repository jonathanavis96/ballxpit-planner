"""The panel's countdown through the flight follows the game's own harvest clock (helper/harvest.py ClockFollow), read
through the pretend agent (helper/fakeagent.py: a pretend clock that runs at a pace the test sets)."""
import tempfile
import unittest
import unittest.mock

from . import fixeddt, overlay
from . import selftest as st
from .jobs import Job
from .selftest_agent import AgentBase


class ClockFollowTests(AgentBase, st.Base):
    def setUp(self):
        super().setUp()
        try:
            from . import harvest
        except ImportError as e:
            self.skipTest(f"needs {e.name or e}")
        self.hv = harvest
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.j = Job("harvest", jobs_dir=self.tmp.name)
        self.j.fixed_choice = fixeddt.fast_choice()   # 1/25 s a frame
        self.j.doing("harvest")
        self.agent = self.game.host.server
        self.t = [1000.0]
        # the pretend game: 20 game seconds on the clock at t0, falling at `pace` game seconds a real second
        self.flight = {"t0": 1000.0, "rem0": 20.0, "pace": 8.0}
        self.agent.harvest_clock = lambda: max(0.0, self.flight["rem0"] - self.flight["pace"] * (self.t[0] - self.flight["t0"]))
        self.agent.harvest_dt = 0.04
        p = unittest.mock.patch("helper.framerate.held", return_value={"fps": 200.0, "n": 3})
        p.start()
        self.addCleanup(p.stop)

    def follow(self, ratio=3.0):
        """A follow started from the launch's read, with a stored pace (ratio) that is wrong for this flight."""
        return self.hv.ClockFollow(self.game, self.j, 20.0, ratio, clock=lambda: self.t[0])

    def advance(self, secs):
        self.t[0] += secs

    def harvest_secs(self):
        return next(e["secs"] for e in self.j.plan if e["id"] == "harvest")

    def test_countdown_follows_the_games_clock(self):
        cf = self.follow()
        self.assertTrue(self.j.clock_live)
        self.advance(0.5)                    # 16 game s left: the frame time x the frame rate (0.04 x 200 = 8x)
        left = cf.tick()
        self.assertAlmostEqual(left, (16 + self.hv.FLIGHT_TAIL_SECS) / 8.0, places=3)
        self.assertEqual(self.j.result["harvest_clock"]["pace_from"], "frame time x frame rate")
        self.assertIsNone(cf.tick(), "not read again before CLOCK_TICK")
        self.advance(1.0)                    # 8 left, the clock's own pace measured over 1.5 s
        self.assertAlmostEqual(cf.tick(), (8 + 1.0) / 8.0, places=3)
        self.assertEqual(self.j.result["harvest_clock"]["pace_from"], "clock pace")
        # the game slows down (many balls on the screen): 2 game s in the next real second, and the countdown says so
        self.flight.update(t0=self.t[0], rem0=8.0, pace=2.0)
        self.advance(1.0)
        left = cf.tick()                     # the pace over the last 1-2 s of reads, (16 - 6) / 2 = 5, with the pace
        # since the launch, (20 - 6) / 2.5 = 5.6: a window's swing shows at half its size (job 20261205-172339)
        self.assertAlmostEqual(self.j.result["harvest_clock"]["pace"], 5.3, places=3)
        self.assertAlmostEqual(left, (6 + 1.0) / 5.3, places=3)
        self.assertGreater(left, (6 + 1.0) / 8.0, "a slower game is more real seconds left")
        self.assertAlmostEqual(self.harvest_secs(), left, delta=0.6)   # Job.expect: what the panel counts down
        self.flight.update(t0=self.t[0], rem0=6.0, pace=8.0)
        self.advance(1.0)                    # the clock ran out: the tail alone, and the follow ends
        cf.tick()
        self.assertTrue(cf.done)
        self.assertFalse(self.j.clock_live)
        self.assertEqual(self.j.result["harvest_clock"]["last"], 0.0)
        self.assertEqual(self.agent.clock_reads, 4)

    def test_a_failed_read_keeps_the_estimate(self):
        cf = self.follow()
        before = self.harvest_secs()
        self.agent.harvest_clock = None      # an unknown build: no number
        self.advance(0.5)
        self.assertIsNone(cf.tick())
        self.assertTrue(cf.done)
        self.assertEqual(self.harvest_secs(), before)
        self.assertIn("clock not readable", self.j.result["harvest_clock"]["stopped"])
        self.assertTrue(any("harvest countdown" in ln for ln in self.j.log_lines))


# Job 20261205-172339-harvest-7b10de (the game PC, 240 Hz, frames of 1/172 s): 41.1 game s on the clock at the launch, the
# stored flight pace 0.857, a flight of ~57 real s (an average pace of 0.74 against the expected 240 / 172 = 1.395) that
# ended at the clock's own pace 1.393. The panel read "1:30, then 30 s, then 1:20, then 6 minutes". The pretend flight:
# a slow start under load, a moment where the clock stands still, then the fast end. (real seconds, pace) pieces:
FLIGHT_1205 = [(20.0, 0.50), (1.5, 0.0), (25.0, 0.60), (12.0, 1.393)]
READ_SECS = 1.3   # the "read" step after the flight (the job's plan)


def clock_1205(t):
    """Game seconds left on the pretend clock `t` real seconds after the launch."""
    rem = 41.1
    for secs, pace in FLIGHT_1205:
        step = min(t, secs)
        rem -= step * pace
        t -= step
        if t <= 0:
            break
    return max(0.0, rem)


class Flight1205Tests(AgentBase, st.Base):
    """The countdown through job 20261205-172339's flight: ClockFollow's estimate and the panel's number, at the panel's
    0.25 s polls."""

    def setUp(self):
        super().setUp()
        try:
            from . import harvest
        except ImportError as e:
            self.skipTest(f"needs {e.name or e}")
        self.hv = harvest
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.j = Job("harvest", jobs_dir=self.tmp.name)
        self.j.fixed_choice = {"dt": 1 / 172, "hz": 172.0, "count": 820465, "source": "site"}
        self.j.doing("harvest")
        self.agent = self.game.host.server
        self.t = [0.0]
        self.agent.harvest_clock = lambda: clock_1205(self.t[0])
        self.agent.harvest_dt = 1 / 172
        p = unittest.mock.patch("helper.framerate.held", return_value={"fps": 240.0, "n": 3})
        p.start()
        self.addCleanup(p.stop)

    def fly(self):
        """[(t, estimate, shown)] every 0.25 s from the launch until 3 s after the clock ran out."""
        cf = self.hv.ClockFollow(self.game, self.j, clock_1205(0), 0.857, clock=lambda: self.t[0],
                                 expected=self.hv.harvest_ratio(self.j))
        self.launch_est = (41.1 + self.hv.FLIGHT_TAIL_SECS) / cf.ratio
        panel = overlay.Panel(None, clock=lambda: self.t[0])
        est, at, out = cf.capped(self.launch_est), 0.0, []
        end = sum(s for s, _ in FLIGHT_1205)
        while self.t[0] < end + 3:
            left = cf.tick()
            if left is not None:
                est, at = left, self.t[0]
            e = max(0.0, est - (self.t[0] - at)) + READ_SECS      # what Job.now_json says: the flight, then "read"
            shown = panel.left(self.j, e, slack=0.5 if self.j.clock_live else 4)
            out.append((self.t[0], e, shown))
            self.t[0] = round(self.t[0] + 0.25, 2)
        return cf, out

    def test_the_number_only_counts_down_smoothly(self):
        cf, out = self.fly()
        shown = [s for _, _, s in out]
        rises = [b - a for a, b in zip(shown, shown[1:])]
        self.assertLessEqual(max(rises), overlay.RISE_PER_SEC * 0.25 + 1e-6, "never climbs faster than gently")
        self.assertGreaterEqual(min(rises), -(1 + overlay.FALL_MAX) * 0.25 - 1e-6, "never drops in a jump")
        self.assertLessEqual(max(shown), self.hv.FLIGHT_CAP_X * self.launch_est + READ_SECS + 1e-6)
        self.assertLessEqual(max(e for _, e, _ in out), self.hv.FLIGHT_CAP_X * self.launch_est + READ_SECS + 1e-6,
                             "the estimate itself is capped too (the website shows it)")
        self.assertLess(max(shown), 120, "never minutes for a one-minute flight")

    def test_it_still_ends_when_the_games_clock_does(self):
        cf, out = self.fly()
        zero = next(t for t in (x / 100 for x in range(0, 10000)) if clock_1205(t) <= 0)
        self.assertTrue(cf.done, "the clock ran out: the follow ended")
        at_zero = next(s for t, _, s in out if t >= zero)
        self.assertLess(at_zero, READ_SECS + 2.5, "about the tail and the read step left when the clock reads 0")
        self.assertLess(out[-1][2], 0.5)

    def test_a_clock_that_stands_still_is_never_minutes(self):
        """The window over the stand-still alone gave 0.05 game s a second before: (17 + 1) / 0.05 = 6 minutes."""
        cf, out = self.fly()
        lo, hi = cf.band
        self.assertAlmostEqual(lo, 0.25 * 240 / 172, places=6)
        self.assertLessEqual(max(e for t, e, _ in out if 20 <= t <= 25), (41.1 + 1) / lo + READ_SECS)


if __name__ == "__main__":
    unittest.main()
