"""Tests of the launch at an exact aim (helper/aimwrite.py): the direction's floats, who may write, and the harvest job
through the pretend agent (helper/fakeagent.py). The C# side (BxpAgent.AimWrite) is compile-checked with
~/bin/bxp-cs-check and was run live (notes/aim-write.md)."""
import json
import math
import unittest
from unittest import mock

from . import aimread, aimwrite
from .fixeddt_test import FixedDtBase
from .host import HostError


class AimTests(unittest.TestCase):
    def test_direction(self):
        for deg in (20.5, 63.1, 90.0, 110.0, 132.0, 159.9):
            x, y = aimwrite.aim_for(deg)
            self.assertEqual((x, y), (aimwrite.f32(x), aimwrite.f32(y)), "float32 numbers")
            self.assertLess(abs(math.hypot(x, y) - 1), 1e-6, "the agent's own check")
            self.assertLess(abs(aimread.angle((x, y)) - deg), 5e-6)
            self.assertEqual([aimread.f32(b) for b in aimwrite.bits_for(deg)], [x, y])

    def test_the_plans_own_vector(self):
        x, y = aimwrite.f32(-0.34202015), aimwrite.f32(0.9396926)
        self.assertEqual(aimwrite.aim_of((x, y)), (x, y), "the plan's floats, bit for bit")
        near = (-0.342, 0.9397)   # length 1 within 5e-8: the floats the save writer and the engine use, as they are
        self.assertEqual(aimwrite.aim_of(near), (aimwrite.f32(near[0]), aimwrite.f32(near[1])))
        self.assertEqual(aimwrite.aim_of((-0.34, 0.94)), aimwrite.aim_for(aimread.angle((-0.34, 0.94))),
                         "no direction (length 0.9996): the direction of its angle")

    def test_outside_the_clamp(self):
        for deg in (20.0, 160.0, 0, 180, -110, float("nan")):
            with self.assertRaises(aimwrite.AimWriteError, msg=deg):
                aimwrite.aim_for(deg)

    def test_layout(self):
        from . import memtrace
        lay = memtrace.layout()
        self.assertEqual((lay["InputMgr_LastControlType"], lay["BasePlayer_lastAimDir"], lay["InputMgr_kbBtnMapping"],
                          lay["BallPreview_isEnabled"]), (0x28, 0x3C, 0x70, 0x48))


class AllowedTests(unittest.TestCase):
    def test_only_through_the_agent(self):
        calls = []
        for kw in ({"mode": "local"}, {"agent": False}, {"ssh_host": None}):
            h = mock.Mock(**{"agent": True, "mode": "remote", "ssh_host": "game-pc", "player": False, **kw})
            h.call = lambda *a, **k: calls.append(a)
            with self.assertRaises(aimwrite.Unconfirmed):
                aimwrite.launch(h, aimwrite.bits_for(110), (1, 1))
        self.assertEqual(calls, [], "nothing asked of the agent")
        h = mock.Mock(agent=True, mode="local", ssh_host=None, player=True)
        self.assertIsNone(aimwrite.allowed(h), "a player's own PC, through the agent")

    def test_on_by_default_everywhere_off_when_asked(self):
        from . import harvest
        from .agent import AgentHost
        self.assertEqual(harvest.options({})["aim_write"], aimwrite.DEFAULT)
        self.assertEqual(harvest.player_options(harvest.options({}))["aim_write"], aimwrite.DEFAULT)
        self.assertNotIn("aim_write", AgentHost.PLAYER_REFUSED)
        for o in ({"write_aim": False}, {"dry_run": True}, {"mode": "keys"}, {"read_aim": False}):
            self.assertIsNone(harvest.options(o)["aim_write"], o)
        self.assertIsNone(harvest.options({"aim_write": "asked", "write_aim": False})["aim_write"])
        with self.assertRaises(harvest.save_layout.SaveError):
            harvest.options({"write_aim": "yes"})
        o = harvest.options({})
        self.assertIs(harvest.with_write_aim(o, None), o)
        self.assertEqual(harvest.with_write_aim(o, True)["aim_write"], "asked")
        self.assertIsNone(harvest.with_write_aim(o, False)["aim_write"])
        for q in ({"dry_run": True}, {"mode": "keys"}, {"read_aim": False}):
            with self.assertRaises(harvest.save_layout.SaveError, msg=q):
                harvest.with_write_aim(harvest.options(q), True)

    def test_command_line(self):
        from .__main__ import parse
        self.assertIsNone(parse(["harvest", "p.json"]).write_aim)
        self.assertTrue(parse(["harvest", "p.json", "--write-aim"]).write_aim)
        self.assertIs(parse(["harvest", "p.json", "--no-write-aim"]).write_aim, False)

    def test_the_layout_names_the_build(self):
        from . import memtrace
        lay = memtrace.layout()
        self.assertGreater(lay["ga_timestamp"], 1.6e9)
        self.assertGreater(lay["ga_image"], 1 << 25)

    def test_what_the_agent_refuses(self):
        self.assertTrue(aimwrite.before_the_key(HostError("game PC: aim_write: AimStop: someone moved the mouse")))
        self.assertTrue(aimwrite.before_the_key(HostError("game PC: aim_write: GameNotFront: no key sent")))
        self.assertFalse(aimwrite.before_the_key(HostError("game PC: aim_write: AimPressed: someone moved the mouse")))
        self.assertFalse(aimwrite.before_the_key(HostError("the game-PC agent did not answer aim_write within 60 s")))


class AimWriteHarvestTests(FixedDtBase):
    def setUp(self):
        super().setUp()
        self.game.cfg["write_aim"] = True   # the default (the base suites switch it off)

    def go(self, write_aim=None, **opts):
        return self.run_job(self.game.start_harvest(self.hplan(), {"record": False, **opts}, fixed_dt=self.DT,
                                                    write_aim=write_aim))

    def clicks(self):
        return [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click_here")]

    def test_launches_at_the_plans_exact_bits(self):
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        bits = [aimread.bits_of(v) for v in j["result"]["plan_launch"]["aim"]]
        self.assertEqual(self.agent.aim_written, [bits])
        self.assertEqual(self.clicks(), [], "no launch click")
        self.assertEqual([aimread.bits_of(v) for v in self.fake.launched_aim], bits)
        m = j["result"]["aim_match"]
        self.assertEqual((m["read_bits"], m["recorded_bits"], m["recorded_equal"]), (bits, bits, True))
        self.assertEqual(j["result"]["aim_read"]["bits"], bits)
        self.assertNotEqual(j["result"]["aim_write"]["cursor_bits"], bits, "what the cursor aimed at is kept")
        log = "\n".join(j["log"])
        self.assertIn("the aim was written into the game", log, "not a calibration pair of the cursor's pixel")
        self.assertNotIn("exact pair logged", log)
        self.assertTrue(j["result"]["aim_write"]["restored"])
        self.assertEqual(j["result"]["aim_write"]["control_type_end"], 0)
        self.assertLess(self.fake.events.index("capture_dt set"), self.fake.events.index("aim_write launch"))
        self.assertEqual(self.agent.cap["count"], 0)
        # the write was checked read-only before the aim was read, so the cursor's aim was read only near the plan and
        # not scored (its forecast does not decide a launch at the plan's exact bits)
        self.assertEqual(self.agent.aim_write_actions[0], "get")
        ar = j["result"]["aim_read"]
        self.assertTrue(ar["for_write"])
        self.assertLessEqual(abs(j["result"]["aim_write"]["cursor_deg"] - j["result"]["plan_launch"]["angle_deg"]),
                             aimread.NEAR_DEG)
        self.assertFalse(ar["score"]["scored"])

    def test_off_by_the_switch(self):
        self.game.cfg["write_aim"] = False
        self.clicked(self.go())

    def test_off_by_the_request(self):
        self.clicked(self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "write_aim": False},
                                                          fixed_dt=self.DT)))

    def test_off_by_the_command_line(self):
        self.clicked(self.go(write_aim=False))

    def clicked(self, j):
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual((self.agent.aim_written, len(self.clicks())), ([], 1))
        self.assertNotIn("aim_write", j["result"])
        # a click launches the cursor's own aim: read to the click's tolerance and scored as always
        self.assertFalse(j["result"]["aim_read"]["for_write"])
        self.assertLessEqual(abs(j["result"]["aim_read"]["error_deg"]), aimread.TOL_DEG)
        return j

    def test_a_build_that_cannot_be_confirmed_is_clicked(self):
        self.agent.aim_write_error = (self.agent.AimUnconfirmed, "this game build (1, 2) is not the one this helper knows")
        j = self.clicked(self.go())
        self.assertIn("build", j["result"]["aim_write_skipped"])
        # the read-only check answered (the pretend agent refuses only the launch), so the aim was first read only near
        # the plan: read again to the click's tolerance before the click
        self.assertIn("read again to the click's tolerance", "\n".join(j["log"]))

    def test_an_agent_without_the_op_is_clicked(self):
        self.agent.aim_write_error = (ValueError, "unknown op aim_write")
        self.clicked(self.go())

    def test_asked_for_and_not_confirmed_is_not_launched(self):
        self.agent.aim_write_error = (self.agent.AimUnconfirmed, "InputMgr.I is a Foo")
        self.not_launched(self.go(write_aim=True))

    def not_launched(self, j):
        self.assertEqual(j["status"], "failed")
        self.assertEqual(j["steps"][-1]["name"], "launch")
        self.assertIsNone(self.fake.launched_aim)
        self.assertEqual(self.clicks(), [])
        self.assertEqual(self.agent.cap["count"], 0, "the frame time is back")

    def test_a_stop_is_never_clicked_through(self):
        for e in ("someone moved the mouse", "the game is not in harvest mode"):
            self.agent.aim_write_error = (self.agent.AimStop, e)
            self.not_launched(self.go())
            self.assertEqual(self.agent.aim_written, [])
            self.fake.screen = "town"

    def test_a_gamepad_in_use_is_not_clicked_through(self):
        self.agent.control_type = 1
        self.not_launched(self.go())

    def test_a_failure_after_the_key_is_not_launched_when_the_game_still_aims(self):
        self.agent.aim_write_error = (self.agent.AimPressed, "someone moved the mouse")
        self.not_launched(self.go())

    def test_a_failure_after_the_key_keeps_the_harvest_when_it_ran(self):
        self.agent.aim_write_error = (self.agent.AimPressed, "someone moved the mouse")
        self.agent.aim_write_launch_anyway = True   # the release launched (the answer failed after it)
        j = self.go()
        self.assertEqual(j["status"], "failed")
        self.assertEqual(j["steps"][-1]["name"], "launch")
        self.assertIsNotNone(self.fake.launched_aim)
        self.assertEqual(self.agent.cap["count"], 0, "the frame time is back")
        self.assertNotIn("launched", [s["name"] for s in j["steps"] if not s["ok"]][:-1])

    def test_unconfirmed_with_the_type_still_written_is_not_clicked(self):
        self.agent.aim_write_error = (self.agent.AimUnconfirmed, "only 1 of 4 game frames in 1.5 s")
        self.agent.aim_write_wrote, self.agent.restore_leaves = True, 1   # LastControlType still reads 1 after it
        self.not_launched(self.go())
        self.assertIn("restore", self.agent.aim_write_actions)

    def test_unconfirmed_after_a_write_put_back_is_clicked(self):
        self.agent.aim_write_error = (self.agent.AimUnconfirmed, "only 1 of 4 game frames in 1.5 s")
        self.agent.aim_write_wrote = True
        self.clicked(self.go())

    def test_unconfirmed_checks_the_type_before_the_click(self):
        self.agent.aim_write_error = (self.agent.AimUnconfirmed, "InputMgr.I is a Foo")
        self.clicked(self.go())
        self.assertEqual(self.agent.aim_write_actions, ["get", "launch", "restore"])

    def test_the_key_did_not_launch(self):
        self.agent.aim_write_stays = True
        self.not_launched(self.go())


if __name__ == "__main__":
    unittest.main()
