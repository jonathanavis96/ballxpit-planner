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
        # the write was checked read-only first, so the launch is quick: the cursor's own aim (wherever it is parked) is
        # read once, not searched for near the plan, and not scored (it does not decide a launch at the plan's bits)
        self.assertEqual(self.agent.aim_write_actions[0], "get")
        ar = j["result"]["aim_read"]
        self.assertTrue(ar["for_write"] and ar["quick"])
        self.assertFalse(ar["score"]["scored"])

    def test_the_clock_phase_is_the_launch_frames_own(self):
        """The agent watches the launch frame by frame (launch_frames); the forecast's clock phase is the world clock as
        of the launch's own frame, not a read some frames after it (7 Dec 21:26: read 0.0201, the launch's frame had
        0.9001; the forecast missed by 468, from 0.9001 it is exact)."""
        from . import phaselock_test as pt
        ph, d = pt.f32(0.9001), pt.f32(self.DT)
        late = pt.f32(ph + 3 * d)
        self.agent.aim_write_extra = {"launch_frames": pt.game_frames(40.0, ph, self.DT), "clock_before_up_bits": pt.bits(40.0),
                                      "world_progress_bits": pt.bits(late), "world_torn": False, "lock_hit": True,
                                      "lock_wait_ms": 12.0, "lock_progress_bits": pt.bits(pt.f32(ph - d))}
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        aw = j["result"]["aim_write"]
        self.assertEqual((aw["launch_phase"]["phase"], aw["launch_phase"]["frames_after"], aw["launch_phase"]["read_frames_late"]),
                         (ph, 0, 3))
        self.assertEqual(aw["world_progress"], late, "the read at the launch is kept")
        self.assertEqual(len(aw["launch_frames"]), 3)
        pl = j["result"]["phase_lock"]
        self.assertEqual((pl["got"], pl["got_from"]), (ph, "the launch's own frame, as read"))
        self.assertTrue(any("the read at the launch was +3 frames from it" in ln for ln in j["log"]), j["log"])

    def test_screen_aim_with_the_write_reads_only_near_the_plan(self):
        # not quick (here: no launcher read for it): the cursor's aim is searched only to within NEAR_DEG of the plan
        def no_launcher(r):
            r["launcher"], r["launcher_why"] = None, "BasePlayer not found"
        self.agent.aim_hook = no_launcher
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        ar = j["result"]["aim_read"]
        self.assertTrue(ar["for_write"])
        self.assertLessEqual(abs(j["result"]["aim_write"]["cursor_deg"] - j["result"]["plan_launch"]["angle_deg"]),
                             aimread.NEAR_DEG)
        self.assertFalse(ar["score"]["scored"])

    # job 20261204-143646-harvest-9ca03b (4 Dec 14:37, helper v0.2.21): the aim write was ready, the screen's preview
    # check found 0 dots near a 1.6-tile first leg and refused, so the written aim never launched
    NO_DOTS = "only 0 preview dots within 0.3 tile of the plan's predicted preview (need 3 to fit)"

    def no_dots(self):
        d = {"method": "bent", "n_dots": 0, "dots_px": [], "few": False}
        for p in (mock.patch("helper.harvest.ha.read_bent", return_value=dict(d)),
                  mock.patch("helper.harvest.ha.check_bent", return_value=(False, self.NO_DOTS, {})),
                  mock.patch("helper.harvest.ha.detect", return_value=dict(d, method="straight")),
                  mock.patch("helper.harvest.ha.check", return_value=(False, self.NO_DOTS, {}))):
            p.start()
            self.addCleanup(p.stop)

    def no_quick(self):
        def no_launcher(r):   # the quick launch not taken (as with a helper before #208)
            r["launcher"], r["launcher_why"] = None, "BasePlayer not found"
        self.agent.aim_hook = no_launcher

    def test_job_1436_a_written_aim_is_not_blocked_by_the_preview_dots(self):
        # as the 4 Dec job: no quick launch (that helper had none: here switched off), the launcher read from memory
        self.no_dots()
        j = self.go(quick=False)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("camera", self.names(j))   # the screen's aim, as the 4 Dec job
        bits = [aimread.bits_of(v) for v in j["result"]["plan_launch"]["aim"]]
        self.assertEqual(self.agent.aim_written, [bits])
        self.assertEqual(self.clicks(), [], "no launch click")
        aim = [s for s in j["steps"] if s["name"] == "aim"]
        self.assertEqual(len(aim), 1)
        self.assertTrue(aim[0]["ok"])
        self.assertIn("no preview check", aim[0]["detail"])
        self.assertEqual(j["result"]["check"]["method"], "none")
        frames = j["result"].get("frames") or []
        self.assertFalse([f for f in frames if f.startswith("aim")], frames)
        self.assertTrue(j["result"]["aim_match"]["recorded_equal"])

    def test_no_launcher_read_keeps_the_preview_check(self):
        # the write sets only the direction: with the launcher's x not read from memory, the preview frame checks it
        self.no_quick()
        self.no_dots()
        j = self.go()
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        self.assertEqual((j["steps"][-1]["name"], j["steps"][-1]["ok"]), ("aim", False))
        self.assertIn("the launcher is not read from the game", "\n".join(j["log"]))
        self.assertEqual((self.agent.aim_written, self.clicks()), ([], []))

    def test_the_click_fallback_still_checks_the_preview(self):
        # the write refused at the launch (a build the helper does not know): the mouse click launches the cursor's
        # own aim, so the screen's preview check decides, and 0 dots refuse it
        self.no_dots()
        self.agent.aim_write_error = (self.agent.AimUnconfirmed, "this game build (1, 2) is not the one this helper knows")
        j = self.go(quick=False)
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["steps"][-1]["name"], "launch")
        self.assertIn("preview check", j["steps"][-1]["detail"])
        self.assertEqual((self.agent.aim_written, self.clicks()), ([], []))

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
        # the read-only check answered (the pretend agent refuses only the launch), so the launch was quick: the screen's
        # aim, read to the click's tolerance and checked, before the click
        self.assertIn("no quick launch; the camera, the cursor's aim to the click's tolerance", "\n".join(j["log"]))
        self.assertIn("camera", [s["name"] for s in j["steps"]])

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

    # the quick launch (asked 4 Dec: the launch within 10 s of pressing Harvest)
    def names(self, j):
        return [s["name"] for s in j["steps"]]

    def test_quick_launch_needs_no_screen_aim(self):
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = self.names(j)
        for n in ("camera", "aim"):   # no wheel, no cursor search, no preview frame before the Shoot key
            self.assertNotIn(n, names)
        self.assertLess(names.index("harvest mode"), names.index("aim read"))
        self.assertLess(names.index("aim read"), names.index("launch"))
        frames = j["result"].get("frames") or []
        self.assertFalse([f for f in frames if f.startswith(("view", "aim"))], frames)
        self.assertEqual([e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "wheel")], [])
        ar = j["result"]["aim_read"]
        self.assertTrue(ar["quick"] and ar["for_write"] and ar["launched"])
        self.assertEqual(ar["pixels"], 0)
        self.assertLess(abs(j["result"]["check"]["launcher_dx_tiles"]), 0.1)
        bits = [aimread.bits_of(v) for v in j["result"]["plan_launch"]["aim"]]
        self.assertEqual(self.agent.aim_written, [bits])   # the plan's bits, written; checked after as always
        self.assertTrue(j["result"]["aim_match"]["recorded_equal"])
        self.assertEqual(self.agent.aim_write_actions, ["get", "launch"])
        self.assertLess(self.fake.events.index("capture_dt set"), self.fake.events.index("aim_write launch"))
        self.assertEqual(self.agent.cap["count"], 0, "the frame time is back")

    def test_quick_launch_waits_for_the_view_to_settle(self):
        calls = []

        def unsettled(r):   # harvest mode just opened: the first read is not yet an aim the game launches
            calls.append(1)
            if len(calls) == 1:
                r["aim_bits"] = [aimread.bits_of(0.5), aimread.bits_of(0.5)]
        self.agent.aim_hook = unsettled
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("camera", self.names(j))
        self.assertGreaterEqual(len(calls), 2)

    def test_no_launcher_read_aims_on_the_screen(self):
        def no_launcher(r):
            r["launcher"], r["launcher_why"] = None, "BasePlayer not found"
        self.agent.aim_hook = no_launcher
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("camera", self.names(j))   # the screen's aim, as before
        self.assertIn("quick launch: not taken", "\n".join(j["log"]))
        self.assertFalse(j["result"]["aim_read"].get("quick"))
        self.assertEqual(len(self.agent.aim_written), 1)

    def test_quick_launch_in_the_packaged_helper(self):
        # the .exe keeps no calibration pairs: its log line must not need the cursor pixel's angle (Codex, #208)
        with mock.patch("helper.harvest.FROZEN", True):
            j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertTrue(j["result"]["aim_read"]["quick"])
        self.assertIn("exact pair not logged: the aim was written into the game", "\n".join(j["log"]))

    def test_the_fallback_click_hides_the_panel_again(self):
        # a quick launch's write refused: the screen's aim shows the panel ("aim"), so it goes off again before the click
        from . import jobs
        seen = []
        self.agent.aim_write_error = (self.agent.AimUnconfirmed, "this game build (1, 2) is not the one this helper knows")
        with mock.patch.object(jobs.Job, "listener", staticmethod(seen.append)):
            j = self.clicked(self.go())
        self.assertIn("camera", self.names(j))
        last_aim = max(i for i, s in enumerate(seen) if s == "aim")
        self.assertIn("harvest", seen[last_aim:])

    def test_a_dry_run_is_never_quick(self):
        # (a dry run sets no fixed frame time: --fixed-dt is refused with it)
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "dry_run": True}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("camera", self.names(j))
        self.assertIn("dry run", self.names(j))

    def test_the_save_is_read_at_the_cool_click(self):
        j = self.go()
        log = "\n".join(j["log"])
        self.assertIn("after the Cool click: gathered", log)
        at_click = next(i for i, ln in enumerate(j["log"]) if "after the Cool click" in ln)
        restored = next(i for i, ln in enumerate(j["log"]) if "fixed frame time restored" in ln)
        self.assertLess(restored, at_click, "the game's own frame time back before anything else")
        self.assertIsNotNone(j["result"].get("gathered"))


if __name__ == "__main__":
    unittest.main()
