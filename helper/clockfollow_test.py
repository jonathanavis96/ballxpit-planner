"""The panel's countdown through the flight follows the game's own harvest clock (helper/harvest.py ClockFollow), read
through the pretend agent (helper/fakeagent.py: a pretend clock that runs at a pace the test sets)."""
import tempfile
import unittest
import unittest.mock

from . import fixeddt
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
        left = cf.tick()                     # the pace over the last 1-2 s of reads: (16 - 6) / 2
        self.assertAlmostEqual(self.j.result["harvest_clock"]["pace"], 5.0, places=3)
        self.assertAlmostEqual(left, (6 + 1.0) / 5.0, places=3)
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


if __name__ == "__main__":
    unittest.main()
