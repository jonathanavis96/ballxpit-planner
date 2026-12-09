"""Selftest of the job agent's client and the one command (python3 -m helper selftest runs these too).

The apply and harvest suites run again through FakeAgentHost: the same pretend game PC, reached through the agent's
wire protocol (helper/fakeagent.py), so every job path that uses the agent (local waits, the recorder, one
connection) is checked against the same expectations. The C# agent itself is checked live with
`python3 -m helper agent-check` (read-only)."""
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

from . import selftest as st
from .agent import AgentHost, Conn, pack, read_msg
from . import aimread
from .fakeagent import FakeAgent, FakeAgentHost
from .host import HostError


class AgentBase:
    """The tests through the pretend agent. The read aim is not scored: the plan's launch is arbitrary in these towns, at
    its exact angle a dud in some (the scoring's own tests: AimReadHarvestTests)."""
    score_aim = False

    def setUp(self):
        super().setUp()
        if not self.score_aim:
            from . import harvest as hv
            self.addCleanup(setattr, hv._AimScorer, "_bases", hv._AimScorer._bases)
            hv._AimScorer._bases = lambda self_: None
        self.game.host = FakeAgentHost(self.fake)

    def tearDown(self):
        try:
            self.game.host.close()
        finally:
            super().tearDown()


class AgentApplyTests(AgentBase, st.ApplyTests):
    """Every apply/restore test, through the agent."""

    def test_restore_fails_part_way(self):
        """As the base test, with its failing write on the agent's host: through the agent the job uses the host's own
        write_file_atomic (the base test only uses self.fake for that patch)."""
        fake, self.fake = self.fake, self.game.host
        try:
            st.ApplyTests.test_restore_fails_part_way(self)
        finally:
            self.fake = fake


class AgentPauseTests(AgentBase, st.PauseTests):
    """Every pause-menu test, through the agent (looks again instead of fixed waits)."""

    test_a_blocked_game_reader_is_said_in_the_result = None   # about the agent failing to start: here it is the host

    def test_click_that_does_not_take_is_not_repeated(self):
        """The Return to Main Menu click does not take (the pause menu stays): looked at again for pause.SETTLE_S,
        never clicked again, then the step stops; the game is not closed."""
        self.fake.pause_flow = "stuck"
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"))
        self.assertIn("did not take", j["steps"][-1]["detail"])
        clicks = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")]
        self.assertEqual(len(clicks), 1, clicks)
        self.assertNotIn("quit", self.fake.events)

    def _player_in_the_menu(self, flag):
        """A job whose player uses the PC (flag "touched") or brings another window in front (flag "fg") once the pause
        menu shows (job 20261208-211100: the menu up, the click lost, then GameNotFront). The job, and each op the agent
        served with the guard's state and the pretend game's screen at that moment."""
        ag, seen = self.game.host.server, []

        def hook(op):
            seen.append((op, ag.guard, self.fake.screen))
            if op == "steps" and self.fake.screen == "pause":
                if flag == "touched":
                    ag.touched = True
                else:
                    ag.fg_is_game = False
        ag.hook = hook
        return self.apply(), seen

    def assert_stopped_in_the_menu(self, j, seen, words):
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "save through the pause menu"),
                         json.dumps(j["steps"], indent=1))
        self.assertIn(words, j["steps"][-1]["detail"])
        self.assertEqual([e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "click")], [],
                         "never clicked")
        self.assertNotIn("quit", self.fake.events)
        keys = [e for e in self.fake.events if isinstance(e, tuple) and e[:2] == ("step", "key")]
        self.assertEqual(len(keys), 1, f"the one Esc that opened the menu, none at the job's end: {keys}")
        self.assertFalse(self.game.host.server.guard, "the guard disarmed at the end of the step")
        guards = [i for i, (op, _, _) in enumerate(seen) if op == "guard"]
        self.assertEqual(len(guards), 2, "armed for the step, disarmed after it")
        self.assertTrue(all(g for op, g, _ in seen[guards[0] + 1:guards[1]] if op == "steps"),
                        "every steps call of the step under the guard")

    def test_mouse_used_in_the_pause_menu_stops_before_its_click(self):
        """Job 20261208-211100 (0.2.79): the pause menu up, the player's cursor on Settings, the agent's click lost and
        the game out of the front. With the guard armed for the step, input that is not the agent's own stops it before
        the click: said as such, nothing clicked, no Esc at the end, the game not closed."""
        j, seen = self._player_in_the_menu("touched")
        self.assert_stopped_in_the_menu(j, seen, "someone used the mouse, keyboard or a controller")
        self.assertIn("UserActive", j["steps"][-1]["detail"])
        self.assertTrue(j["steps"][-1]["plain"].startswith("The mouse or keyboard was used while the helper was saving"))

    def test_another_window_in_front_in_the_pause_menu_stops_before_its_click(self):
        """As above with another window taking the front (no input): stopped before the click, said as such."""
        j, seen = self._player_in_the_menu("fg")
        self.assert_stopped_in_the_menu(j, seen, "another window came in front of the game")
        self.assertIn("GameNotFront", j["steps"][-1]["detail"])
        self.assertTrue(j["steps"][-1]["plain"].startswith("Another window came in front of the game"))

    def test_the_guard_is_armed_after_the_first_look_and_before_the_esc(self):
        """The step's guard comes after its look (the agent's one bring-to-front, which the guard holds back, has had
        its turn) and before its first key; a normal save is unchanged and leaves it disarmed."""
        ag, seen = self.game.host.server, []
        ag.hook = lambda op: seen.append((op, ag.guard, self.fake.screen))
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("pause -> confirm -> menu", j["steps"][0]["detail"])
        ops = [op for op, _, _ in seen]
        first = ops.index("guard")
        second = ops.index("guard", first + 1)
        self.assertIn("steps", ops[:first], "the look before the guard")
        self.assertEqual(seen[first][2], "town", "armed before the Esc")
        self.assertEqual(seen[second][2], "menu", "disarmed once the game is at its main menu")
        self.assertTrue(all(g for op, g, _ in seen[first + 1:second] if op == "steps"), "the step's input under it")
        self.assertEqual(ops.count("guard") % 2, 0, "every arming disarmed (the job's end arms its own)")
        self.assertFalse(ag.guard)

    def test_an_armed_auto_harvest_guard_is_left_alone(self):
        """An auto-harvest arms the guard for its whole job (host.guard_armed): the step neither arms nor disarms it."""
        self.game.host.guard_armed = True
        ag = self.game.host.server
        ag.guard = True
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("guard", ag.ops)
        self.assertTrue(ag.guard)

    def test_every_picture_is_taken_with_the_panel_off(self):
        """helper/capturegate.py: each agent call that captures the screen holds the gate (the panel off the screen,
        job 20261204-154913); the others do not."""
        from . import capturegate
        conn, seen = self.game.host.conn, []
        real = conn.call

        def call(op, payload=b"", **args):
            seen.append((op, capturegate.captures(op, args, payload), capturegate.GATE.n > 0))
            return real(op, payload, **args)
        conn.call = call
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        shots = [s for s in seen if s[1]]
        self.assertTrue(shots)
        self.assertEqual([s for s in seen if s[1] != s[2]], [], "held exactly while a picture is taken")


class DoneRunningMixin:
    """The end of a site job (done_escape): the game left running in its town, never paused (4 Dec 16:1x: job
    15:27:33 ended 'done signal: paused', and an AFK town earns nothing paused). Run as part of AgentHarvestTests: a
    TestCase of its own would run the whole harvest suite again."""

    def end_of_job(self, screen=None, **opts):
        """The job, with (screen) the pretend game on that screen when the done signal begins; the keys pressed from
        then on."""
        from . import pause
        real, at = pause.done_signal, []

        def signal(game, job):
            if screen:
                self.fake.screen = screen
            at.append(len(self.fake.events))
            return real(game, job)
        with unittest.mock.patch.object(pause, "done_signal", signal):
            j = self.harvest(done_escape=True, **opts)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(len(at), 1, "the done signal runs once, at the end")
        keys = [e[2] for e in self.fake.events[at[0]:] if isinstance(e, tuple) and e[:2] == ("step", "key")]
        return j, keys

    def test_a_harvest_ends_with_the_game_running(self):
        probes = len([o for o in self.game.host.server.ops if o == "mem_probe"])
        j, keys = self.end_of_job()
        self.assertEqual((j["result"]["done_signal"], keys), ("running", []))
        self.assertNotEqual(self.fake.screen, "pause")
        self.assertGreaterEqual(len([o for o in self.game.host.server.ops if o == "mem_probe"]) - probes, 2)

    def test_a_pause_menu_left_open_is_closed(self):
        """The game paused at the end of the run (as the old done signal left it): Esc closes the menu, through the
        guard, and the memory shows its clock moving again."""
        j, keys = self.end_of_job("pause")
        self.assertEqual((j["result"]["done_signal"], keys), ("running", ["ESCAPE"]))
        self.assertEqual(self.fake.screen, "town")
        self.assertTrue(any("Esc closed it" in ln for ln in j["log"]))

    def test_a_clock_that_stands_still_is_reported(self):
        j, keys = self.end_of_job("pause-unknown")   # a screen no step knows, the clock stopped: no key, said so
        self.assertEqual(keys, [])
        self.assertIn("not running as usual", j["result"]["done_signal"])


class AgentHarvestTests(DoneRunningMixin, AgentBase, st.HarvestTests):
    """Every harvest test, through the agent (the summary found by wait_cool, the save by wait_change)."""

    def test_splash_skipped_only_after_a_launch(self):
        """The plumbing only: Continue after the job's own launch asks the agent to skip the splash and logs what it
        reports; the Continue after the pause-menu save (the menu already up, no splash) does not ask. The agent's own
        gates (black screen, the game the window under the point, cursor re-checks, 8 clicks) are BxpAgent.cs and checked
        live (3 Dec)."""
        j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        skips = [o.get("skip_splash") for o in self.fake.menu_opts]
        self.assertEqual(len(skips), 1, skips)  # the launch's Continue (the pause save quits the game: no Continue)
        self.assertTrue(skips[0])
        self.assertTrue(any("splash: 2 click(s)" in ln and "from 3.1 s" in ln for ln in j["log"]), j["log"])
        self.fake.menu_opts.clear()
        self.fake.screen = "town"  # the dry run left harvest mode open: back in the town
        j = self.harvest(dry_run=True)  # the launch is in the save now: no write, the save through the pause menu, then
        # Continue on the menu it leads to
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertTrue(self.fake.menu_opts, "a Continue after the pause-menu save")
        self.assertEqual([o.get("skip_splash") for o in self.fake.menu_opts], [None] * len(self.fake.menu_opts))

    def test_harvest_counter_read_at_the_summary(self):
        """The harvest's own gains: the game's counter (BaseMgr.ResourcesGathered) read when the summary closes, which
        the website compares the forecast with. Not the saves' difference, which holds the load's idle earnings too (job
        20261205-235215: 2,148 wheat in the saves, 564 from the harvest)."""
        self.game.host.server.gathered = [1454, 564, 1180, 1635, 0]
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["harvest_gathered"],
                         {"kGold": 1454, "kWheat": 564, "kWood": 1180, "kStone": 1635, "kGem": 0})
        self.assertIn("gathered", j["result"])   # the saves' difference stays, for the record

    def test_harvest_counter_read_once_the_last_units_landed(self):
        """The units the workers took in the harvest's last ~1.7 s are still flying to the store at the Cool click and land
        after it (7 Dec 04:40, traced: stone 4,195 at the click, 4,197 a second later, the forecast's 4,197): the counter
        is read again until it has not moved for COUNTER_STEADY_S of the game's time, and the click's read is kept."""
        srv = self.game.host.server
        after_click = []

        def counter():
            if "wait_cool" not in srv.ops:
                return [0, 0, 0, 0, 0]
            after_click.append(1)
            return [1113, 2395, 1824, 4195 if len(after_click) <= 2 else 4197, 0]
        srv.gathered = counter
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["harvest_gathered"]["kStone"], 4197)
        self.assertEqual(j["result"]["harvest_gathered_at_click"]["kStone"], 4195)
        self.assertTrue(any("after the units still flying" in ln for ln in j["log"]), j["log"])

    def test_harvest_counter_at_its_first_standstill_after_the_clock(self):
        """The agent follows the counter from the frame the harvest clock reads 0 (op counter_follow). The harvest's number
        is the counter at its first standstill of COUNTER_STANDSTILL_S game seconds after that (the workers' last units
        have landed); what the town's idle harvesters send while the summary is open lands later and is no part of the
        forecast: reported apart (8 Dec 05:02: the workers' last unit at +2.6 s, wood 1,644; the Lumberyard's 38 wood at
        +8.1 to +8.6 s, which the read at the summary had taken into the harvest's 1,682)."""
        from . import harvest as hv
        srv = self.game.host.server
        srv.gathered = [9, 9, 9, 9, 9]   # the probe's read: not used while the follower answers
        gets = []

        def follow(action):
            gets.append(action)
            d = {"following": action != "stop", "ended": True, "error": None, "end_game_time": 78.0,
                 "at_end": [1211, 2440, 1630, 4090, 0], "changes": [[0.4, 1211, 2444, 1640, 4100, 0], [2.6, 1213, 2447, 1644, 4106, 0]],
                 "last": [1213, 2447, 1644, 4106, 0], "last_after_s": 2.6, "now_after_s": 3.0}
            if len(gets) >= 2:   # the standstill is reached, then the Lumberyard's units land
                d.update(settled=[1213, 2447, 1644, 4106, 0], settled_after_s=2.6, last=[1213, 2447, 1682, 4106, 0],
                         last_after_s=8.6, now_after_s=9.0 if len(gets) == 2 else 11.0)
                d["changes"] = d["changes"] + [[8.1, 1213, 2447, 1671, 4106, 0], [8.6, 1213, 2447, 1682, 4106, 0]]
            return d
        srv.counter_follow = follow
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(srv.counter_follow_actions[0], "start")
        self.assertEqual(srv.counter_follow_actions[-1], "stop")
        self.assertEqual(j["result"]["harvest_gathered"],
                         {"kGold": 1213, "kWheat": 2447, "kWood": 1644, "kStone": 4106, "kGem": 0})
        self.assertEqual(j["result"]["harvest_gathered_later"], {"kWood": 38})
        hc = j["result"]["harvest_counter"]
        self.assertEqual((hc["how"], hc["standstill_s"], hc["settled_after_s"], hc["last_after_s"]),
                         ("standstill", hv.COUNTER_STANDSTILL_S, 2.6, 8.6))
        self.assertEqual(hc["total"]["kWood"], 1682)
        self.assertNotIn("harvest_gathered_at_click", j["result"])
        self.assertTrue(any("town harvesters after the harvest" in ln for ln in j["log"]), j["log"])

    def test_harvest_counter_nothing_lands_after_the_standstill(self):
        srv = self.game.host.server
        srv.counter_follow = lambda action: {
            "following": action != "stop", "ended": True, "error": None, "at_end": [5, 60, 70, 80, 0],
            "last": [5, 64, 70, 81, 0], "settled": [5, 64, 70, 81, 0], "settled_after_s": 1.9, "last_after_s": 1.9,
            "now_after_s": 4.2, "changes": [[1.9, 5, 64, 70, 81, 0]]}
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["harvest_gathered"], {"kGold": 5, "kWheat": 64, "kWood": 70, "kStone": 81, "kGem": 0})
        self.assertNotIn("harvest_gathered_later", j["result"])
        self.assertEqual(srv.counter_follow_actions, ["start", "get", "stop"])

    def test_harvest_counter_follower_that_fails_is_stopped_and_the_counter_read_as_before(self):
        srv = self.game.host.server
        srv.gathered = [1454, 564, 1180, 1635, 0]

        def follow(action):
            if action == "get":
                raise RuntimeError("the counter is not readable")
            return {"following": False, "ended": True, "error": "the counter is not readable"}
        srv.counter_follow = follow
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(srv.counter_follow_actions, ["start", "get", "stop"])
        self.assertEqual(j["result"]["harvest_gathered"]["kWheat"], 564)
        self.assertNotIn("harvest_counter", j["result"])

    def test_harvest_counter_later_holds_only_what_came_in(self):
        """A counter that reads lower after the standstill (a town reloaded under the follower) is no harvester's unit."""
        srv = self.game.host.server
        srv.counter_follow = lambda action: {
            "following": action != "stop", "ended": True, "error": None, "at_end": [5, 60, 70, 80, 0],
            "last": [5, 60, 75, 81, 0], "settled": [5, 64, 70, 81, 0], "settled_after_s": 1.9, "last_after_s": 6.0,
            "now_after_s": 9.0, "changes": []}
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["harvest_gathered_later"], {"kWood": 5})

    def test_harvest_counter_follower_without_a_standstill_reads_as_before(self):
        """A follower that never saw the clock run out (or a counter that never stood still) gives no number: the counter
        is read as the summary closes, as an agent without the follower does."""
        srv = self.game.host.server
        srv.gathered = [1454, 564, 1180, 1635, 0]
        srv.counter_follow = lambda action: {"following": False, "ended": False, "error": None}
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["harvest_gathered"],
                         {"kGold": 1454, "kWheat": 564, "kWood": 1180, "kStone": 1635, "kGem": 0})
        self.assertNotIn("harvest_counter", j["result"])
        self.assertTrue(any("no standstill after the clock's end" in ln for ln in j["log"]), j["log"])

    def test_harvest_counter_from_an_older_agent(self):
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("harvest_gathered", j["result"])
        self.assertTrue(any("harvest counter not read" in ln for ln in j["log"]), j["log"])

    def test_harvest_mode_shows_late(self):
        """Harvest mode shows only on the third look after the click: the agent's looks wait for it, one click."""
        self.fake.harvest_click = 3
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))

    def test_agent_paths_used(self):
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        ops = self.game.host.server.ops
        for op in ("menu_continue", "wait_text", "wait_cool", "wait_change", "steps"):
            self.assertIn(op, ops)
        self.assertIn("agent_calls", j["result"])
        self.assertTrue(all("secs" in s and "at" in s for s in j["steps"]), "every step is timed")
        self.assertEqual([t["step"] for t in j["result"]["timings"]], [s["name"] for s in j["steps"]])

    def test_recording_through_the_agent(self):
        j = self.harvest(record=True, trim=False)
        rec = j.get("result", {}).get("recording")
        if rec:  # recordings/harvest-<job id>.mp4, the pretend video copied into the checkout: removed again
            self.addCleanup(lambda: os.path.exists(os.path.join(st.ROOT, rec)) and os.remove(os.path.join(st.ROOT, rec)))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("rec_start", self.fake.events)
        self.assertIn("rec_stop", self.fake.events)
        # started once harvest mode was open, before the launch click; stopped when the summary showed
        ev = [e if isinstance(e, str) else e[1] for e in self.fake.events]
        self.assertLess(ev.index("rec_start"), ev.index("click_here"))
        # copied after the result is read (4 Dec: a ~200 MB copy stood in front of the result for 13-29 s)
        log = [ln.split(" ", 1)[1] for ln in j["log"]]
        saved = next(i for i, ln in enumerate(log) if ln.lstrip().startswith("ok   save after the harvest"))
        copied = next(i for i, ln in enumerate(log) if ln.startswith("recording copied"))
        self.assertLess(saved, copied, "the result first, then the recording")

    def test_recording_stopped_when_the_job_fails(self):
        j = self.harvest(self.hplan(ang=self.ANG + 2.0), record=True)
        self.assertEqual(j["status"], "failed")
        self.assertIn("rec_stop", self.fake.events)
        self.assertFalse(os.path.exists(self.game.host.server.recording), "the stray recording is deleted")


    def test_stop_after_the_launch_keeps_trace_recording_and_save(self):
        """Live 3 Dec 05:53: a summary the job did not know stopped it after a good launch, and the memory trace and
        the recording were lost with it. A stop after the launch keeps both, and the save the launch started from."""
        self.harvest(dry_run=True)
        self.fake.events.clear()
        self.fake.after_launch = "unknown"
        job = self.game.start_harvest(self.hplan(), {"record": True, "trim": False, "mem_trace": True})
        j, jd = self.run_job(job), job.dir
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "summary"), json.dumps(j["steps"], indent=1))
        self.assertIn("mem_trace_stop", self.fake.events)
        self.assertTrue(os.path.exists(os.path.join(jd, "memtrace.csv")), "the trace is kept")
        self.assertEqual(j["result"]["mem_trace"]["frames"], 2)
        self.assertEqual(j["result"].get("recording"), f"recordings/harvest-{j['id']}.mp4", "the recording is kept")
        self.assertTrue(os.path.exists(os.path.join(st.ROOT, j["result"]["recording"])))
        self.assertTrue(os.path.exists(os.path.join(jd, "save-before.yankai")), "the save before is kept")
        self.assertNotIn("recording stopped and deleted", json.dumps(j))

    def test_stop_before_the_launch_keeps_nothing(self):
        """A stop before the launch click still deletes its recording and never starts the trace."""
        j = self.harvest(self.hplan(ang=self.ANG + 2.0), record=True, mem_trace=True)
        self.assertEqual(j["status"], "failed")
        self.assertNotIn("mem_trace_start", self.fake.events)
        self.assertIsNone(j["result"].get("recording"))
        self.assertFalse(os.path.exists(self.game.host.server.recording), "the stray recording is deleted")


    # with the game's aim read, a camera the job cannot confirm is no reason to stop (it only suggests the first pixel):
    # the base class's refusals of a view, through the agent, launch at the plan's angle or never click

    def launched_exact(self, j):
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        r = j["result"]
        self.assertLessEqual(abs(r["aim_read"]["error_deg"]), aimread.TOL_DEG)
        self.assertTrue(r["aim_match"]["recorded_equal"])
        ev = [e for e in self.fake.events if isinstance(e, tuple) and e[0] == "step" and e[1] in ("aim_is", "click_here")]
        self.assertEqual([e[1] for e in ev], ["aim_is", "click_here"])
        return r

    def aimed_exact(self, j):
        """The aim read within the tolerance; launched at it, or refused by the preview check only (the pretend game's
        warped frames show no readable preview in some towns), then never clicked."""
        if j["status"] == "done":
            return self.launched_exact(j)
        self.assertEqual(self.failed_at(j), "aim", json.dumps(j["steps"], indent=1))
        self.assertRegex(j["steps"][-1]["detail"], "preview")
        self.assertNotIn("camera moved", j["steps"][-1]["detail"])
        self.assertLessEqual(abs(j["result"]["cursor"]["read_error"]), aimread.TOL_DEG)
        self.assertIsNone(self.fake.launched_aim)
        return j["result"]

    def test_panned_view_stops(self):
        """Panned off the harvest line: refused by the guard, launched through the game's own map (through the model's
        camera of the view this pan is 2 degrees off)."""
        self.fake.pan, self.fake.preview_follows_cursor = (0.4, 0.3, 0.0), True
        r = self.launched_exact(self.harvest())
        self.assertEqual(r["camera"]["by"], "read")
        self.assertFalse(r["camera"]["tries"][-1]["view_ok"])
        self.assertEqual(len(r["camera"]["tries"]), 1, "no second wheel: the map was read")
        self.assertLess(r["camera"]["read_map"]["max_px"], 0.1)
        self.assertLessEqual(len(r["aim_reads"]), 5 + aimread.ROUNDS + aimread.SPIRAL_MAX)

    def test_a_panned_view_without_the_read_aim_stops(self):
        for why, opts in (("--no-read-aim", {"read_aim": False}),):
            self.fake.pan = (0.4, 0.3, 0.0)
            j = self.harvest(**opts)
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"), json.dumps(j["steps"], indent=1))
            self.assertIn("not the standard view", j["steps"][-1]["detail"])
            self.assertIn(why, j["steps"][-1]["detail"])
            self.assertIsNone(self.fake.launched_aim)

    def test_a_panned_view_with_an_unusable_read_stops(self):
        """The memory read there but not this cursor's aim (a gamepad, a layout off), or failing: the view still gates."""
        ag = self.game.host.server
        for why, kw in (("did not follow the mouse", {"aim_stuck": True}), ("points at class Foo", {"aim_error": "x points at class Foo"}),
                        ("not kAimWorkers", {"aim_error": "BaseMgr.CurState is 5, not kAimWorkers (4)"})):
            ag.aim_stuck, ag.aim_held, ag.aim_error = False, None, None
            for k, v in kw.items():
                setattr(ag, k, v)
            self.fake.pan, self.fake.zoom, self.fake.screen = (0.4, 0.3, 0.0), None, "town"
            j = self.harvest()
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"), json.dumps(j["steps"], indent=1))
            self.assertIn(why, j["steps"][-1]["detail"])
            self.assertIsNone(self.fake.launched_aim)

    def test_the_view_turning_during_the_reads_stops(self):
        """The camera drifts all through the hovers: five reads of no one view, twice each wheel: not launched."""
        self.fake.pan = (0.4, 0.3, 0.0)

        def drift(r):
            self.fake.pan = (self.fake.pan[0] + 0.2, self.fake.pan[1], 0.0)
        self.game.host.server.aim_hook = drift
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"), json.dumps(j["steps"], indent=1))
        self.assertIn("not one view", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)

    def test_harvest_mode_left_before_the_click_is_not_clicked(self):
        """Through the game's own map too: the last thing before the click asks the game for its state and the aim."""
        self.fake.pan, self.fake.preview_follows_cursor = (0.4, 0.3, 0.0), True

        def op(name):
            if name == "mem_trace_start":
                self.game.host.server.aim_error = "BaseMgr.CurState is 0, not kAimWorkers (4)"
                self.fake.screen = "town"
        self.game.host.server.hook = op
        j = self.harvest(mem_trace=True)
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        self.assertIsNone(self.fake.launched_aim)

    def test_wheel_turns_lost_then_slow(self):
        """The wheel turn is ignored whole: no second, slow wheel, the game's own map is read in the view there is."""
        self.fake.lost_wheels, self.fake.preview_follows_cursor = 1, True
        r = self.aimed_exact(self.harvest())
        self.assertEqual([(t["view_ok"], t["read_map"]) for t in r["camera"]["tries"]], [(False, None)])

    def test_wheel_never_taken_stops(self):
        self.fake.lost_wheels, self.fake.preview_follows_cursor = 2, True
        r = self.aimed_exact(self.harvest())
        self.assertEqual(len(r["camera"]["tries"]), 1)

    def test_town_fit_error_stops_cleanly(self):
        """An error inside the pit fit is a refused view: the game's own map is read; without the read, stopped (the base
        test's refusal)."""
        from . import harvest as harvestmod
        fit, sc = harvestmod.hc.pit_fit, harvestmod.hm.scenery_check
        self.addCleanup(setattr, harvestmod.hc, "pit_fit", fit)
        self.addCleanup(setattr, harvestmod.hm, "scenery_check", sc)

        def boom(*a, **k):
            raise FileNotFoundError("data/ref/town/kX.png")
        harvestmod.hc.pit_fit = boom
        harvestmod.hm.scenery_check = lambda *a, **k: (None, "no scenery reference (test)", {})
        j = self.harvest(read_aim=False)
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "camera"))
        self.assertIn("the pit fit failed: FileNotFoundError", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)
        self.fake.zoom, self.fake.screen, self.fake.preview_follows_cursor = None, "town", True
        self.assertEqual(self.aimed_exact(self.harvest())["camera"]["by"], "read")

    def test_outlier_pair_quarantined(self):
        """The game aims 1 degree off the camera model's pixel (0.35 tile): the first hover shows it, the game's own map is
        read and the launch is the plan's; no pair of that view is logged. (Without the read: the base test's quarantine.)"""
        import harvest_aim as ha
        restore, log0 = self.on_copies()
        try:
            self.fake.log_pairs, self.fake.launch_bias_deg = True, 1.0
            r = self.aimed_exact(self.harvest())   # (the pretend town is not turned with the aim: its preview may differ)
            self.assertEqual(r["camera"]["by"], "read")
            self.assertEqual(open(ha.AIM_LOG_PATH, "rb").read(), log0)
            self.assertNotIn("quarantined", r)
        finally:
            restore()

    def test_a_view_off_by_less_is_read_and_its_pair_kept(self):
        """Confirmed view, its model 0.15 tile off: aimed through the map, and the pair (with the view model's own error)
        is logged as that view's."""
        import harvest_aim as ha
        import harvest_model as hm
        restore, log0 = self.on_copies()
        try:
            self.fake.log_pairs, self.fake.launch_bias_deg = True, 0.5
            j = self.harvest()
            r = self.launched_exact(j)
            self.assertEqual(r["camera"]["by"], "read")
            new = open(ha.AIM_LOG_PATH, "rb").read()[len(log0):] + (open(hm.quarantine_path(), "rb").read()
                                                                    if os.path.exists(hm.quarantine_path()) else b"")
            rec = [json.loads(x) for x in new.splitlines() if x.strip()]
            self.assertEqual(len(rec), 1)
            self.assertAlmostEqual(rec[0]["aim_error_deg"], 0.5, places=2)
        finally:
            restore()

    def test_camera_moved_before_the_aim(self):
        """The camera moves after the view was confirmed, before the aim is read: the model is off, the game's aim is not."""
        self.fake.camera_after_fit = self.moved_camera(zoom_out=2.0, pan=(0.0, 0.0))
        self.fake.preview_follows_cursor = True
        self.aimed_exact(self.harvest())

    def test_no_wheat_in_view_stops(self):
        """Panned to an empty corner: no pixel aims the plan there, or no preview is on the screen. Not clicked."""
        self.fake.pan = (14.0, 10.0, 0.0)
        j = self.harvest()
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        self.assertIn(self.failed_at(j), ("camera", "aim"))
        self.assertIsNone(self.fake.launched_aim)


class AnyWindowTests(AgentBase, st.HarvestTests):
    """The harvest on a window that is not 2560 x 1440, at an offset on the desktop (helper/fakeagent.py client mode): the
    pretend game's frames are drawn as that window shows them (its picture scaled by height, its panels at their own
    whole scale and anchors), and every click must land on them. The launch it records must be the plan's.

    Always on the pinned town: such a frame has no pixels where the 2560 x 1440 panels stood, so a 30-row town's lip there
    is not in it (measured 4 Dec: every lip point missing at these windows was under a panel)."""
    save_src = st.DEFAULT_SAVE

    def run_window(self, w, h, render_h=None):
        gv = __import__("game_view")
        gv.set_current(None)
        gv._UI_HEIGHT.clear()
        self.addCleanup(gv.set_current, None)
        self.game.host.close()
        self.game.host = FakeAgentHost(self.fake, view=gv.View(w, h, render_h))
        self.fake.preview_follows_cursor = True
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        rec = j["result"]["recorded_launch"]
        self.assertLess(abs(rec["dangle"]), 0.05, f"{w} x {h}: launched {rec['dangle']:+.4f} off the plan")
        self.assertLess(abs(rec["dx_tiles"]), 0.01)
        kinds = [n["kind"] for n in j["result"]["notices"]]
        self.assertIn("summary", kinds)
        return j

    def test_window_1920x1080(self):
        self.run_window(1920, 1080)

    def test_window_2560x1080(self):
        self.run_window(2560, 1080)

    def test_window_1920x1200(self):
        self.run_window(1920, 1200)

    def test_window_1600x900(self):
        self.run_window(1600, 900)

    def test_window_3840x2160(self):
        self.run_window(3840, 2160)

    def gate_seen(self, fail_after=None, fail_calls=(), panel_seen=None, panel_up=False):
        """A windowed harvest; each agent call: (op, a picture, the gate held)."""
        from . import capturegate
        gv = __import__("game_view")
        self.game.host.close()
        self.game.host = h = FakeAgentHost(self.fake, view=gv.View(1920, 1080))
        h.server.wincap_fail_after = fail_after
        h.server.wincap_fail_calls = tuple(fail_calls)
        h.server.panel_seen = panel_seen
        if panel_up:
            p = unittest.mock.patch.object(capturegate, "showing", lambda: True)
            p.start()
            self.addCleanup(p.stop)
        conn, seen = h.conn, []
        real = conn.call

        def call(op, payload=b"", **args):
            seen.append((op, capturegate.captures(op, args, payload), capturegate.GATE.n > 0))
            return real(op, payload, **args)
        conn.call = call
        self.fake.preview_follows_cursor = True
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        return j, seen

    def test_window_pictures_keep_the_panel_up(self):
        """Job 20261205-120009: the panel was off for 55 of 58 s, the gate held for every picture. The agent's pictures
        are the game window's own (BxpAgent.cs Grab: PrintWindow), so no call holds the gate."""
        j, seen = self.gate_seen()
        self.assertTrue([s for s in seen if s[1]])
        self.assertEqual([s for s in seen if s[2]], [], "no picture took the panel off the screen")
        cap = j["result"]["capture"]
        self.assertEqual((cap["window"], cap["failed"]), (True, 0))
        self.assertGreater(cap["window_pictures"], 0)

    def test_a_failed_window_picture_is_that_picture_only(self):
        """Job 20261205-125945: one window picture came back blank while the game started (menu_continue) and the gate
        held every picture after it, the panel off for the whole 40 s harvest. A failure is now that picture's only:
        the pictures after it are the window's own again, with no gate."""
        j, seen = self.gate_seen(fail_calls=(2,))
        pics = [s for s in seen if s[1]]
        held = [k for k, s in enumerate(pics) if s[2]]
        self.assertTrue(held, pics)   # the picture after the failed one is protected (Codex #297: a steps shot)
        self.assertLessEqual(len(held), 2, pics)   # until a window picture comes through again
        self.assertFalse(any(s[2] for s in pics[4:]), pics)
        cap = j["result"]["capture"]
        self.assertEqual((cap["window"], cap["failed"]), (True, 1))
        self.assertIn("blank", cap["last_failed"])
        self.assertGreater(cap["window_pictures"], 5)

    def test_every_window_picture_failing_holds_the_gate_per_picture(self):
        """A PC where no window picture can be had: each picture falls back on its own (a shot or a match under the gate,
        a wait or a list of steps keeps the screen's); the job still runs to the end."""
        j, seen = self.gate_seen(fail_after=0)
        cap = j["result"]["capture"]
        self.assertEqual(cap["window_pictures"], 0)
        self.assertGreater(cap["failed"], 3)
        pics = [s for s in seen if s[1]]
        self.assertTrue(all(s[2] for s in pics[1:]), pics)   # after the first failure, every picture under the gate

    def test_screen_copies_that_leave_the_panel_out_need_no_gate(self):
        """panel_check: on a PC whose screen copies leave the panel out (WDA_EXCLUDEFROMCAPTURE holds), the job turns
        window pictures off and takes plain screen copies, never holding the gate: nothing to fail, nothing to hide."""
        j, seen = self.gate_seen(fail_after=0, panel_seen="out", panel_up=True)
        self.assertEqual([s for s in seen if s[2]], [], "no picture took the panel off the screen")
        # one check in the job; the done signal after its report may start the next job's
        self.assertIn([s[0] for s in seen].count("panel_check"), (1, 2))
        cap = j["result"]["capture"]
        self.assertIs(cap["screen_leaves_panel_out"], True)
        self.assertEqual((cap["window"], cap["failed"], cap["window_pictures"]), (False, 0, 0))
        self.assertLessEqual(cap["screen_check"]["differs"], 0.08)
        h = self.game.host
        h.capture()   # a job's report: window pictures on again until the next job's check
        self.assertTrue(h.wincap)
        self.assertIsNone(h.screen_ok)

    def test_screen_copies_that_show_the_panel_keep_window_pictures(self):
        for seen_as in ("shown", "black"):
            with self.subTest(seen_as):
                j, seen = self.gate_seen(panel_seen=seen_as, panel_up=True)
                self.assertEqual([s for s in seen if s[2]], [])
                cap = j["result"]["capture"]
                self.assertIs(cap["screen_leaves_panel_out"], False)
                self.assertEqual((cap["window"], cap["failed"]), (True, 0))
                self.assertGreater(cap["window_pictures"], 0)

    def test_no_panel_on_the_screen_no_check(self):
        """The panel not up (no overlay, switched off): no panel_check; window pictures as before."""
        j, seen = self.gate_seen(panel_seen="out")
        self.assertNotIn("panel_check", [s[0] for s in seen])
        self.assertIsNone(j["result"]["capture"]["screen_leaves_panel_out"])

    def test_no_window_pictures_from_an_old_agent(self):
        """An agent that does not know "wincap" (or a PC that cannot): the gate as before."""
        from . import fakeagent
        with unittest.mock.patch.object(fakeagent.FakeAgent, "wincap_ok", False):
            gv = __import__("game_view")
            self.game.host.close()
            self.game.host = h = FakeAgentHost(self.fake, view=gv.View(1920, 1080))
        self.assertFalse(h.wincap)

    def test_steps_off_the_window_refused(self):
        gv = __import__("game_view")
        self.game.host.close()
        self.game.host = h = FakeAgentHost(self.fake, view=gv.View(1920, 1080))
        for x, y in ((-5, 700), (2600, 700), (1280, 40), (1280, 1520)):
            with self.assertRaises(HostError) as e:
                h.desktop_steps([["move", 1280, 700, 0], ["click", x, y, 0]])
            self.assertIn("outside the game window 1920 x 1080", str(e.exception))
        self.assertFalse([ev for ev in self.fake.events if isinstance(ev, tuple) and ev[:2] == ("step", "click")])

    def player_host(self):
        """The game on a player's own PC (local mode) with its own agent; restored by cleanups."""
        gv = __import__("game_view")
        self.game.host.close()
        self.fake.preview_follows_cursor = True
        h = FakeAgentHost(self.fake, view=gv.View(1920, 1080))
        h.player = True
        self.game.host = self.fake
        self.fake.mode, was = "local", self.fake.mode
        self.addCleanup(setattr, self.fake, "mode", was)
        self.game.local_agent = lambda: h
        return h

    def test_local_harvest_never_records(self):
        """A player's own PC (local mode): the job runs through its own agent, without recording, trace or evidence,
        unless the request asks for the recording (record true); the agent host refuses both until then."""
        h = self.player_host()
        for op in ("rec_start", "mem_trace_start"):
            with self.assertRaises(HostError):
                h.call(op)
        j = self.harvest(record=None, mem_trace=True, evidence=True)
        self.game.host = h  # closed by the job; tearDown closes it again (nothing to do)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("rec_start", self.fake.events)
        self.assertNotIn("mem_trace_start", self.fake.events)
        self.assertNotIn("recording", j["result"])
        self.assertNotIn("replay", j["result"])
        self.assertTrue(h.conn.closed, "the job's agent ends with it")

    def test_local_harvest_recorded_when_asked(self):
        """The website's Record this harvest (record true) on a player's own PC: the game's monitor recorded and the
        memory trace kept by its own agent, the cut kept in the helper's recordings folder, the replay check made
        (here on a pretend trace: it says why it could not replay), no evidence files."""
        h = self.player_host()
        made = []
        real = __import__("helper.replaycheck", fromlist=["check"]).check

        def check(d, i, res, bxp=None):
            made.append(sorted(os.listdir(d)))
            return real(d, i, res, bxp)
        from unittest import mock
        with mock.patch("helper.replaycheck.check", check):
            j = self.harvest(record=True)
        self.game.host = h
        rec = j["result"].get("recording")
        if rec:
            self.addCleanup(lambda: os.path.exists(os.path.join(st.ROOT, rec)) and os.remove(os.path.join(st.ROOT, rec)))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("rec_start", self.fake.events)
        self.assertIn("mem_trace_start", self.fake.events)
        self.assertTrue(rec and rec.startswith("recordings/harvest-"), rec)
        self.assertIn("memtrace.csv", made[0])
        self.assertIn("save-before.yankai", made[0])
        self.assertIn("no bounce", j["result"]["replay"].get("error", ""), "a two-frame pretend trace has none to compare")
        self.assertTrue(h.conn.closed)

    def test_window_too_small_refused(self):
        gv = __import__("game_view")
        self.game.host.close()
        self.game.host = h = FakeAgentHost(self.fake, view=gv.View(640, 480))
        with self.assertRaises(HostError) as e:
            h.desktop_steps([["shot", "x"]])
        self.assertIn("smaller than", str(e.exception))


# the base class's own tests run once, in AgentHarvestTests
for _n in [n for n in dir(st.HarvestTests) if n.startswith("test_")]:
    setattr(AnyWindowTests, _n, None)


class NowTests(AgentBase, st.Base):
    """The one command (helper/now.py) with a given plan, the game open or closed. The town is pinned
    (st.PINNED_SAVE): the plan launches from aim127's x and angle, which another town may draw red."""
    X, ANG = st.HarvestTests.X, st.HarvestTests.ANG
    save_src = st.PINNED_SAVE

    def nplan(self):
        """The launch of the harvest fixtures plus st.Base's free move (one building moved)."""
        p = st.HarvestTests.hplan(self)
        p.update(self.plan)
        return p

    def test_a_harvest_not_ready_leaves_the_game_running(self):
        """Job 20261209-143522: not ready by the save's clocks, so the game is neither saved, quit nor searched for."""
        st.HarvestTests.not_ready(self)
        j = self.now()
        self.assertEqual((j["status"], [s["name"] for s in j["steps"]]), ("failed", ["harvest ready"]),
                         json.dumps(j["steps"], indent=1))
        self.assertTrue(j["steps"][-1]["plain"].startswith("The harvest is not ready yet: the next one is in 7:57."))
        self.assertNotIn("quit", self.fake.events)

    def now(self, plan=None, **opts):
        from . import harvest, now
        o = harvest.options(dict({"record": False, "apply_layout": True, "launch_if_closed": True}, **opts))
        job = self.game.start("now", lambda j: now.run(self.game, j, plan or self.nplan(), o), {})
        return self.run_job(job)

    def test_game_open(self):
        j = self.now()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[:5], ["harvest ready", "game window", "save through the pause menu", "quit the game",
                                     "copy the save"])
        self.assertEqual(names.count("harvest ready"), 1)   # checked once, before the game is touched
        self.assertIn("launch", names)
        self.assertEqual(names[-1], "save after the harvest")
        self.assertIn("forecast_vs_actual", j["result"])
        # the copy is the save the game wrote on the way out (the pause-menu save), not an older one
        self.assertTrue(os.path.exists(os.path.join(st.ROOT, j["result"]["save_copy"])))

    def test_not_acceptable_plan_refused(self):
        """fort-hub, 3 Dec: a plan its search marked not acceptable is never written without --force: the job fails
        at "plan" before anything is written; with force it goes ahead and says so."""
        from . import now
        bad = dict(self.nplan(), acceptable=False, sites_short=10, sites_unreached=3, pocket_text="0 of 12 ...",
                   fortress={"text": "Iron Fortress #51: 0 of the 13 build sites are in its range"})
        self.fake.running = False
        j = self.now(bad)
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[-1], "plan")
        self.assertIn("NOT ACCEPTABLE", j["steps"][-1]["detail"])
        self.assertIn("10 build sites below target", j["steps"][-1]["detail"])
        self.assertNotIn("write the save", names)
        self.assertIsNone(now.plan_refusal(self.nplan()), "a plan without the field passes")
        self.assertIsNone(now.plan_refusal(dict(self.nplan(), acceptable=True)))
        # 3 Dec 17:47: a bare --force no longer writes a build-first failure (3 sites unreached); naming it does
        j = self.now(bad, force=True)
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        self.assertIn("BUILD-FIRST FAILED", j["steps"][-1]["detail"])
        self.assertIn("--force build-first", j["steps"][-1]["detail"])
        self.assertNotIn("write the save", [s["name"] for s in j["steps"]])
        j = self.now(bad, force="build-first")
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("--force build-first", next(s["detail"] for s in j["steps"] if s["name"] == "plan"))
        # the 17:47 plan's shape: Farm #95 never built, an open unlock and dead tiles: every hard rule must be named
        p1747 = dict(self.nplan(), acceptable=False, sites_unreached=1, unlock_open=1, dead_tiles=[{"id": 53}],
                     sites=[{"id": 95, "name": "Farm", "bp": 0.0, "left": 15, "harvests": None, "unlock": None},
                            {"id": 139, "name": "Hidden Temple", "bp": 27.5, "left": 30, "harvests": 2,
                             "unlock": "kTiptoer"}])
        why = now.plan_refusal(p1747, "build-first")
        self.assertIn("UNLOCK-FIRST FAILED", why)
        self.assertNotIn("BUILD-FIRST FAILED", why, "the refusal leads with the rules not yet named")
        self.assertIn("--force build-first,unlock-first,tile-rule", why)
        self.assertIn("Farm #95 gets 0.0 build points", now.plan_refusal(p1747))
        self.assertIsNone(now.plan_refusal(p1747, "build-first,unlock-first,tile-rule"))
        self.assertIsNone(now.plan_refusal(dict(self.nplan(), acceptable=False, dead_tiles=[{"id": 1}]), True),
                          "a bare force still passes a tile-rule-only plan (the page's run anyway)")

    def test_game_closed(self):
        self.fake.running = False
        j = self.now()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[:3], ["harvest ready", "game window", "copy the save"])
        self.assertNotIn("save through the pause menu", names)
        self.assertIn("launch the game", names)

    def test_plan_already_in_the_save_game_closed(self):
        """Nothing to write and the game closed: it is started (launch_if_closed), never saved/closed again."""
        self.fake.running = False
        self.now(dry_run=True)
        self.fake.events.clear()
        self.fake.running = False
        j = self.now(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("nothing to write", " ".join(s["detail"] for s in j["steps"]))
        self.assertIn("launch", self.fake.events)
        self.assertNotIn("quit", self.fake.events)

    def test_window_off_the_game_monitor_stops(self):
        self.fake.window_rect = [2700, 0, 1600, 900]
        j = self.now()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "game window"))
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual([e for e in self.fake.events if isinstance(e, tuple)], [], "nothing pressed")

    def tearDown(self):
        for r in (getattr(self, "_copies", None) or []):
            shutil.rmtree(r, ignore_errors=True)
        super().tearDown()

    def run_job(self, job):
        j = super().run_job(job)
        sc = j.get("result", {}).get("save_copy")
        if sc:  # data/now/<ts>/ made by the test: removed again
            self._copies = getattr(self, "_copies", []) + [os.path.dirname(os.path.join(st.ROOT, sc))]
        return j


class NowWithoutAgentTests(NowTests):
    """The one command on the old one-ssh-per-call path (--no-agent, or local mode): the same window check."""

    def setUp(self):
        st.Base.setUp(self)  # FakeHost itself, no agent

    def tearDown(self):
        for r in (getattr(self, "_copies", None) or []):
            shutil.rmtree(r, ignore_errors=True)
        st.Base.tearDown(self)

    def test_game_open(self):
        j = self.now()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([s["name"] for s in j["steps"]][:4], ["harvest ready", "game window", "save through the pause menu",
                                                                "quit the game"])

    test_game_closed = test_plan_already_in_the_save_game_closed = None


class WireTests(unittest.TestCase):
    def test_pack_and_read(self):
        b = pack({"op": "x", "id": 1}, b"\x00\x01\xff") + pack({"op": "y"})
        f = io.BytesIO(b)
        self.assertEqual(read_msg(f), ({"op": "x", "id": 1}, b"\x00\x01\xff"))
        self.assertEqual(read_msg(f), ({"op": "y"}, b""))
        self.assertIsNone(read_msg(f))

    def test_wrong_token_refused(self):
        fake = st.FakeHost(st.selftest_save(), running=False)
        try:
            srv = FakeAgent(fake, token="right")
            with self.assertRaises(HostError):
                AgentHost("fake", "w", conn=srv.conn(), token="wrong")
        finally:
            shutil.rmtree(fake.root, ignore_errors=True)

    def test_writes_outside_the_profile_refused_before_sending(self):
        fake = st.FakeHost(st.selftest_save(), running=False)
        try:
            h = FakeAgentHost(fake)
            n = len(h.server.ops)
            for fn in (lambda: h.write_file("/etc/x", b"1"), lambda: h.remove("/tmp/x"),
                       lambda: h.makedirs("/tmp/y"), lambda: h.replace(fake.meta(), "/tmp/z")):
                with self.assertRaises(HostError):
                    fn()
            self.assertEqual(len(h.server.ops), n, "nothing sent")
            h.close()
        finally:
            shutil.rmtree(fake.root, ignore_errors=True)

    def test_large_file_in_chunks(self):
        from . import agent
        fake = st.FakeHost(st.selftest_save(), running=False)
        old = agent.READ_CHUNK
        agent.READ_CHUNK = 1000
        try:
            h = FakeAgentHost(fake)
            data = open(fake.meta(), "rb").read()
            self.assertEqual(h.read_file(fake.meta()), data)
            self.assertGreater(h.server.ops.count("read"), 2)
            h.close()
        finally:
            agent.READ_CHUNK = old
            shutil.rmtree(fake.root, ignore_errors=True)

    def test_connection_end_is_an_error_not_a_hang(self):
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        c = Conn(os.fdopen(r2, "rb", 0), os.fdopen(w1, "wb", 0))
        os.close(w2)  # the agent side goes away
        with self.assertRaises(HostError):
            c.call("now", timeout=5)
        os.close(r1)


    def test_close_waits_for_the_reader(self):
        """close() does not close the descriptor its reader thread may be about to read: its number is reused by the
        next connection's pipe, and that thread took the new connection's hello answer (4 Dec, a busy PC)."""
        class Slow:  # the end of the stream comes 0.3 s after "bye"
            def __init__(self):
                self.end, self.reading, self.closed_mid_read = threading.Event(), False, False

            def read(self, n):
                self.reading = True
                self.end.wait(10)
                self.reading = False
                return b""

            def close(self):
                self.closed_mid_read |= self.reading

        class Bye(io.BytesIO):
            def write(self, b):
                threading.Timer(0.3, r.end.set).start()
                return super().write(b)
        r = Slow()
        c = Conn(r, Bye())
        while not r.reading:
            time.sleep(0.01)
        c.close()
        self.assertFalse(r.closed_mid_read)
        self.assertFalse(c.reader.is_alive())


class RecordingTests(unittest.TestCase):
    def test_window_from_times(self):
        from .recording import window_from_times
        self.assertEqual(window_from_times(1_000_000, 1_010_000, 1_040_000), (9.0, 41.0))
        self.assertEqual(window_from_times(1_000_000, 1_000_500, 1_040_000), (0.0, 41.0))
        self.assertIsNone(window_from_times(None, 1, 2))
        self.assertIsNone(window_from_times(1_000_000, 1_040_000, 1_010_000))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
    def test_trim_and_freezedetect(self):
        """A pretend recording: 3 s still, 4 s moving (the harvest), 3 s still. freezedetect finds the launch and
        the end; the stream copy keeps [launch - 1, end + 1] to within one keyframe (0.5 s)."""
        from . import recording
        d = tempfile.mkdtemp(prefix="bxp-rec-")
        try:
            src = os.path.join(d, "rec.mp4")
            f = ("color=c=gray:s=320x240:r=30:d=3[a];testsrc=s=320x240:r=30:d=4[b];"
                 "color=c=gray:s=320x240:r=30:d=3[c];[a][b][c]concat=n=3:v=1:a=0[v]")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-filter_complex", f, "-map", "[v]", "-c:v",
                            "libx264", "-g", "15", "-pix_fmt", "yuv420p", src], check=True, timeout=120)
            w = recording.window_from_freeze(src)
            self.assertIsNotNone(w)
            self.assertAlmostEqual(w[0], 2.0, delta=0.2)
            self.assertAlmostEqual(w[1], 8.0, delta=0.2)
            dst = recording.trim(src, os.path.join(d, "t.mp4"), *w)
            self.assertAlmostEqual(recording.duration(dst), w[1] - w[0], delta=0.6)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class CliTests(unittest.TestCase):
    def test_options_before_or_after_the_plan(self):
        import argparse
        from . import __main__ as m
        seen = []
        real = m.run_harvest_cli
        m.run_harvest_cli = lambda a: seen.append((a.cmd, a.plan, a.dry_run, a.no_record)) or 0
        try:
            for argv in (["harvest", "--dry-run", "p.json", "--no-record"], ["harvest", "p.json", "--dry-run",
                                                                              "--no-record"],
                         ["--dry-run", "--no-record", "harvest", "p.json"]):
                m.main(argv)
        finally:
            m.run_harvest_cli = real
        self.assertEqual(seen, [("harvest", "p.json", True, True)] * 3)
        self.assertTrue(argparse)


class AutoHarvestTests(AgentBase, st.Base):
    """helper/autoharvest.py on the pretend game PC through the pretend agent: every refusal sends no input, a dry run
    makes the plan and presses nothing, a harvest runs with the input guard armed, and input from someone else
    during the job stops it before the next input."""

    def setUp(self):
        super().setUp()
        from unittest import mock
        from . import autoharvest as ah
        self.ah = ah
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(self.root, "data", "now"))
        env = mock.patch.dict(os.environ, {"BXP_AUTOHARVEST_STATE": os.path.join(self.tmp, "state")})
        for p in (env, mock.patch.object(ah, "ROOT", self.root), mock.patch.object(ah, "loops_running", lambda: []),
                  mock.patch.object(ah, "OFF_FILE", os.path.join(self.tmp, "autoharvest-off")),
                  mock.patch.object(ah, "plan_dirs", lambda: [os.path.join(self.root, "data", "now")])):
            p.start()
            self.addCleanup(p.stop)
        self.agent = self.game.host.server
        self.due = mock.patch.object(ah, "due_in", lambda c, age: 0)
        self.due.start()
        self.addCleanup(self.due.stop)

    INPUT = {"steps", "click", "menu_continue", "quit", "launch", "wait_cool"}

    def pressed(self):
        return [op for op in self.agent.ops if op in self.INPUT]

    def state(self):
        return self.ah.load_state()

    def white_plan(self):
        x = st.HarvestTests.white_launch_x(self.fake.meta())
        if x is None:
            self.skipTest("no white launch at aim127's angle in this town")
        a = math.radians(st.HarvestTests.ANG)
        return {"kind": "asis", "launch_exact": {"x_world": x, "aim": [math.cos(a), math.sin(a)]},
                "launch": {"x_tile": 0, "angle_deg": st.HarvestTests.ANG}}

    def test_refusals_press_nothing(self):
        ag = self.agent
        cases = [("he is there", dict(idle_ms=120000)), ("not in front", dict(fg_is_game=False)),
                 ("not in town", dict(base_state=4)), ("not in town", dict(base_state=None))]
        for reason, knobs in cases:
            for k, v in {"idle_ms": 10 ** 7, "fg_is_game": True, "base_state": 0, **knobs}.items():
                setattr(ag, k, v)
            self.assertEqual(self.ah.job_main(game=self.game), 3, reason)
            self.assertEqual(self.state()["last_check"]["reason"], reason)
        self.assertEqual(self.pressed(), [], "a refusal sends no input")
        # he was there 120 s ago: the next look waits until he could have been away 10 minutes (480 s more)
        ag.idle_ms, ag.fg_is_game, ag.base_state = 120000, True, 0
        self.ah.job_main(game=self.game)
        self.assertAlmostEqual(self.state()["next_ask_at"] - time.time(), 485, delta=5)

    def test_not_due_presses_nothing(self):
        self.due.stop()
        from unittest import mock
        with mock.patch.object(self.ah, "due_in", lambda c, age: 300):
            self.assertEqual(self.ah.job_main(game=self.game), 3)
        self.assertEqual(self.state()["last_check"]["reason"], "not due")
        self.assertEqual(self.pressed(), [])

    def test_job_refuses_without_the_game_lock(self):
        import fcntl
        from unittest import mock
        lock = os.path.join(self.tmp, "game.lock")
        with mock.patch.object(self.ah, "LOCK_FILE", lock):
            self.assertEqual(self.ah.job_main(), 3)  # nobody holds the lock: refused before any agent starts
            self.assertEqual(self.state()["last_check"]["reason"], "no game lock")
            self.assertFalse(self.ah.lock_inherited())
            r, w = os.pipe()
            pid = os.fork()
            if pid == 0:  # someone else holds it: still not this job's lock
                with open(lock, "a") as f:
                    fcntl.flock(f, fcntl.LOCK_EX)
                    os.write(w, b"x")
                    time.sleep(3)
                os._exit(0)
            os.read(r, 1)
            try:
                self.assertFalse(self.ah.lock_free())
                self.assertFalse(self.ah.lock_inherited(), "held by another process: not ours")
                self.assertEqual(self.ah.job_main(), 3)
            finally:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
            with open(lock, "a") as f:  # held on an fd of this process (as bxp-game's fd 9 is inherited)
                fcntl.flock(f, fcntl.LOCK_EX)
                self.assertTrue(self.ah.lock_inherited())

    def test_kill_switch(self):
        open(self.ah.OFF_FILE, "w").close()
        self.assertEqual(self.ah.job_main(game=self.game), 3)
        self.assertEqual(self.state()["last_check"]["reason"], "off")
        self.assertEqual(self.agent.ops, ["hello"], "nothing asked of the game PC")

    def test_dry_run_makes_the_plan_and_presses_nothing(self):
        self.assertEqual(self.ah.job_main(dry_run=True, game=self.game), 0)
        self.assertEqual(self.pressed(), [])
        self.assertEqual(self.agent.ops.count("guard"), 2, "armed for the checks, disarmed at the end")
        d = [n for n in os.listdir(os.path.join(self.root, "data", "now")) if n.endswith("-auto")]
        self.assertEqual(len(d), 1)
        plan = json.load(open(os.path.join(self.root, "data", "now", d[0], "plan.json")))
        self.assertEqual(plan["kind"], "asis")
        root = st.save_layout.parse(open(self.fake.meta(), "rb").read())
        x, _ = st.save_layout.current_launch(root)
        self.assertAlmostEqual(plan["launch_exact"]["x_world"], x, places=4, msg="the save's own last launch")
        self.assertEqual(self.state()["last_check"]["reason"], "dry run")

    def _harvest(self, **knobs):
        from unittest import mock
        for k, v in knobs.items():
            setattr(self.agent, k, v)
        plan = self.white_plan()
        sys.path.insert(0, os.path.join(st.ROOT, "tools"))
        import cycle_plan
        with mock.patch.object(cycle_plan, "make", lambda kind, data: plan), \
                mock.patch.dict(os.environ, {"BXP_AUTOHARVEST_RECORD": "0"}):
            rc = self.ah.job_main(game=self.game)
        log = open(os.path.join(self.tmp, "state", "harvests.log")).read().splitlines()
        return rc, log

    def test_harvest_with_the_guard_armed(self):
        rc, log = self._harvest()
        self.assertEqual(rc, 0, log)
        ops = self.agent.ops
        self.assertLess(ops.index("guard"), ops.index("steps"), "the guard is armed before the first input")
        self.assertEqual(ops.count("guard"), 2, "armed, then disarmed at the end")
        self.assertEqual(len(log), 1)
        self.assertIn(" done ", log[0])
        self.assertIn("as is", log[0])
        self.assertIn("gold ", log[0], "forecast vs actual in the log line")
        self.assertEqual(self.state()["last_check"]["reason"], "harvested")
        self.assertAlmostEqual(self.state()["next_ask_at"] - time.time(), self.ah.REFRESH_LEN - 30, delta=5)

    def test_someone_touches_the_pc_mid_job(self):
        rc, log = self._harvest(touch_at_op=3)
        self.assertEqual(rc, 1)
        self.assertNotIn("click_here", [e if isinstance(e, str) else e[1] for e in self.fake.events],
                         "never launched")
        self.assertIn("UserActive", log[0])
        self.assertEqual(self.state()["last_check"]["reason"], "he is there")


    def test_touch_during_the_checks(self):
        """Input after the guard was armed but before the first press (while the plan is made): nothing pressed."""
        def hook(op):
            if op == "mem_probe":
                self.agent.touched = True
        rc, log = self._harvest(hook=hook)
        self.assertEqual(rc, 1)
        self.assertNotIn("click_here", [e if isinstance(e, str) else e[1] for e in self.fake.events])
        self.assertEqual(self.pressed(), [], "not even a mouse move")
        self.assertEqual(self.state()["last_check"]["reason"], "he is there")

    def test_switched_off_mid_job(self):
        def hook(op):
            if op == "mem_probe":
                open(self.ah.OFF_FILE, "w").close()
        rc, log = self._harvest(hook=hook)
        self.assertEqual(rc, 1)
        self.assertEqual(self.pressed(), [])
        self.assertEqual(self.state()["last_check"]["reason"], "off")

    def test_game_leaves_the_front_mid_job(self):
        seen = []

        def hook(op):
            seen.append(op)
            if op == "read" and len(seen) > 6:  # after the checks: a popup takes the focus
                self.agent.fg_is_game = False
        self.agent.hook = hook
        self.assertEqual(self.ah.job_main(game=self.game), 1)
        st = self.state()
        self.assertEqual(st["last_check"]["reason"], "not in front")
        self.assertEqual(st.get("fail_streak", 0), 0, "no failure streak")
        self.assertNotIn("click_here", [e if isinstance(e, str) else e[1] for e in self.fake.events], "never launched")

    def test_controller_in_use(self):
        self.agent.pads_connected, self.agent.pads_moving = 1, True
        self.assertEqual(self.ah.job_main(game=self.game), 3)
        self.assertEqual(self.state()["last_check"]["reason"], "controller")
        self.assertEqual(self.pressed(), [])
        self.assertIn("pads_watch", self.agent.ops)

    def test_unforeseen_error_backs_off(self):
        from unittest import mock
        with mock.patch.object(self.ah, "gated_plan_today", side_effect=OSError("disk gone")):
            self.assertEqual(self.ah.job_main(game=self.game), 1)
        st_ = self.state()
        self.assertEqual(st_["last_check"]["reason"], "harvest failed")
        self.assertEqual(st_["fail_streak"], 1)
        self.assertGreater(st_["next_ask_at"] - time.time(), 250)
        self.assertEqual(self.agent.ops.count("guard"), 2, "the guard is disarmed again")


class AutoHarvestUnitTests(unittest.TestCase):
    """The parts of helper/autoharvest.py that need no game PC."""

    def setUp(self):
        from unittest import mock
        from . import autoharvest as ah
        self.ah = ah
        self.tmp = tempfile.mkdtemp(prefix="bxp-ah-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for p in (mock.patch.dict(os.environ, {"BXP_AUTOHARVEST_STATE": os.path.join(self.tmp, "state")}),
                  mock.patch.object(ah, "OFF_FILE", os.path.join(self.tmp, "off")),
                  mock.patch.object(ah, "LOCK_FILE", os.path.join(self.tmp, "game.lock")),
                  mock.patch.object(ah, "loops_running", lambda: [])):
            p.start()
            self.addCleanup(p.stop)

    def test_due_in(self):
        due = self.ah.due_in
        self.assertEqual(due({"harvested": False}, 0), 0)
        self.assertEqual(due({"harvested": True, "world": 1000, "last_harvest": 900}, 0), 500)
        self.assertEqual(due({"harvested": True, "world": 1000, "last_harvest": 900}, 200), 310)  # 0.95 of the age
        self.assertEqual(due({"harvested": True, "world": 1000, "last_harvest": 300}, 0), 0)
        self.assertIsNone(due({"harvested": True, "world": None, "last_harvest": 300}, 0))

    def test_tick_stages(self):
        from unittest import mock
        import fcntl
        ah = self.ah
        calls = []
        peek = {"running": True, "mtime_ms": 1000, "size": 1, "now_ms": 0}

        def fake_peek(host):
            calls.append("peek")
            return dict(peek, now_ms=int(time.time() * 1000), mtime_ms=int(time.time() * 1000) - 100000)

        def fake_copy(host, dst):
            calls.append("scp")
            open(dst, "wb").close()
        jobs = []
        clk = {"harvested": True, "world": 1000, "last_harvest": 400}
        with mock.patch.object(ah, "peek", fake_peek), mock.patch.object(ah, "copy_save", fake_copy), \
                mock.patch.object(ah, "clocks", lambda data: dict(clk)):
            run = lambda dry: (jobs.append(dry), (0, None))[1]  # noqa: E731
            open(ah.OFF_FILE, "w").close()
            self.assertEqual(ah.tick(run_job=run), "off")
            os.remove(ah.OFF_FILE)
            with mock.patch.object(ah, "loops_running", lambda: ["loop2"]):
                self.assertEqual(ah.tick(run_job=run), "loop running")
            with open(ah.LOCK_FILE, "a") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                self.assertEqual(ah.tick(run_job=run), "game lock held")
            self.assertEqual(calls, [], "no ssh before the local checks pass")
            # 600 world s since the last harvest: due -> one ssh, the save copied, the job runs
            ah.tick(run_job=run)
            self.assertEqual(calls, ["peek", "scp"])
            self.assertEqual(jobs, [False])
            # the save just written by a harvest: not due for ~600 s; the next ticks wait without any ssh
            clk.update(world=1000, last_harvest=1000)
            calls.clear()
            ah.save_state(dict(ah.load_state(), save={}))
            self.assertEqual(ah.tick(run_job=run), "not due")
            self.assertEqual(calls, ["peek", "scp"])
            calls.clear()
            self.assertEqual(ah.tick(run_job=run), "waiting")
            self.assertEqual(calls, [], "no ssh while waiting")
            self.assertEqual(jobs, [False])
            peek["running"] = False
            self.assertEqual(ah.tick(run_job=run, force=True), "game closed")
            self.assertEqual(ah.load_state()["last_check"]["reason"], "game closed")
            self.assertEqual(ah.tick(run_job=run), "waiting")
            self.assertEqual(ah.load_state()["last_check"]["reason"], "game closed", "waiting keeps the reason")
            # the job: the lock taken meanwhile (bxp-game NOWAIT exit 75), or a job that died without a word
            peek["running"] = True
            clk.update(world=1000, last_harvest=0)
            self.assertEqual(ah.tick(run_job=lambda dry: (75, None), force=True), "game lock held")
            self.assertEqual(ah.tick(run_job=lambda dry: (1, None), force=True), "job failed")
            self.assertGreater(ah.load_state()["next_ask_at"] - time.time(), 250)

    def test_status_json(self):
        from unittest import mock
        ah = self.ah
        with mock.patch.object(ah, "timer_active", lambda: True):
            s = ah.status_dict()
            self.assertTrue(s["on"] and s["active"])
            open(ah.OFF_FILE, "w").close()  # the phone switch writes the kill switch file: the only on/off
            s = ah.status_dict()
            self.assertFalse(s["on"] or s["active"])
            self.assertEqual(s["why_not"], "switched off")
            os.remove(ah.OFF_FILE)
            st = {"last_check": {"at": "x", "reason": "he is there", "detail": "last input 30 s ago"},
                  "next_ask_at": time.time() + 570,
                  "save": {"clocks": {"harvested": True, "world": 1000, "last_harvest": 900},
                           "mtime_ms": int(time.time() * 1000), "clock_offset_ms": 0}}
            ah.save_state(st)
            s = ah.status_dict()
            self.assertEqual(s["why_not"], "last input 30 s ago")
            self.assertFalse(s["harvest_due_now"])
            self.assertIsNotNone(s["next_look_at"])
            json.dumps(s)

    def test_prune_videos(self):
        from unittest import mock
        d = os.path.join(self.tmp, "recordings")
        os.makedirs(d)
        names = []
        for i in range(25):
            jid = f"20261203-{i:06d}-autoharvest-abc{i:03d}"
            for n in (f"harvest-{jid}.mp4", f"harvest-{jid}-trimmed.mp4"):
                open(os.path.join(d, n), "w").close()
                names.append(n)
        open(os.path.join(d, "harvest-20261203-000001-now-zzz.mp4"), "w").close()  # not an auto-harvest: kept
        with mock.patch.object(self.ah, "ROOT", self.tmp):
            self.ah.prune_videos(keep=20)
        left = sorted(os.listdir(d))
        self.assertIn("harvest-20261203-000001-now-zzz.mp4", left)
        auto = [n for n in left if "-autoharvest-" in n]
        self.assertEqual(len(auto), 20)
        self.assertTrue(all(n.endswith("-trimmed.mp4") for n in auto), "the untrimmed copy goes once trimmed")
        self.assertIn("harvest-20261203-000024-autoharvest-abc024-trimmed.mp4", auto)
        self.assertNotIn("harvest-20261203-000004-autoharvest-abc004-trimmed.mp4", auto)

    def test_gated_plan_today(self):
        from unittest import mock
        st.need("tools/cycle_gate.py")
        import datetime
        now_dir = os.path.join(self.tmp, "now")
        today = datetime.date.today().strftime("%Y%m%d")
        good = {"pocket": {"proposed": {"trapped": 0}}, "sites_unreached": 0, "aim_mode": "scripted",
                "launch_exact": {"x_world": 1, "aim": [0, 1]}}
        for name, plan in ((f"{today}-100000", good), (f"{today}-110000", dict(good, sites_unreached=1)),
                           (f"{today}-113000", dict(good, acceptable=False)),  # harvest.validate would refuse it
                           (f"{today}-120000-auto", dict(good)), ("20200101-100000", good),
                           (f"{today}-090000", dict(good, kind="asis"))):
            os.makedirs(os.path.join(now_dir, name))
            with open(os.path.join(now_dir, name, "plan.json"), "w") as f:
                json.dump(plan, f)
        with mock.patch.object(self.ah, "plan_dirs", lambda: [now_dir]):
            got = self.ah.gated_plan_today(0)
            self.assertEqual(os.path.basename(os.path.dirname(got[0])), f"{today}-100000")
            self.assertIsNone(self.ah.gated_plan_today(time.time() + 10), "made before the last harvest: not used")
            self.assertIsNone(self.ah.gated_plan_today(0, used=[os.path.realpath(got[0])]), "used once already")


class AutoHarvestImportsOnWindowsTests(unittest.TestCase):
    def test_no_fcntl_needed(self):
        """A player's Windows helper imports helper.autoharvest (clocks, due_in, Skip, guard_host): no fcntl there.
        In a child process, so this process's modules stay as they are."""
        code = ("import sys; sys.modules['fcntl'] = None\n"
                "import helper.autoharvest, helper.autoharvest_player\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=st.ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


class PlayerAutoHarvestTests(AgentBase, st.Base):
    """helper/autoharvest_player.py: the switch in the helper (OFF by default), the minute look, and the harvest on
    the pretend game PC through a pretend local agent, with the same guard as the maintainer's own auto-harvest."""

    def setUp(self):
        super().setUp()
        from unittest import mock
        from . import autoharvest as ah
        from .autoharvest_player import PlayerAutoHarvest
        self.probe = {"fg_is_game": True, "idle_s": 10 ** 4}
        self.agents = []

        def start_agent():
            h = FakeAgentHost(self.fake)
            for k, v in self.knobs.items():
                setattr(h.server, k, v)
            self.agents.append(h.server)
            return h
        self.knobs = {}
        self.now = [time.time()]
        self.cfg_path = os.path.join(self.tmp, "config.json")
        self.auto = PlayerAutoHarvest(self.game, self.cfg, self.cfg_path, probe=lambda: dict(self.probe),
                                      start_agent=start_agent, clock=lambda: self.now[0], unsupported=False)
        self.due = mock.patch.object(ah, "due_in", lambda c, age: 0)
        self.due.start()
        self.addCleanup(self.due.stop)

    def plan_patch(self):
        from unittest import mock
        x = st.HarvestTests.white_launch_x(self.fake.meta())
        if x is None:
            self.skipTest("no white launch at aim127's angle in this town")
        a = math.radians(st.HarvestTests.ANG)
        plan = {"kind": "asis", "launch_exact": {"x_world": x, "aim": [math.cos(a), math.sin(a)]},
                "launch": {"x_tile": 0, "angle_deg": st.HarvestTests.ANG}}
        from . import autoharvest_player
        return mock.patch.object(autoharvest_player, "asis_plan", lambda data: plan)

    def pressed(self):
        return [op for a in self.agents for op in a.ops if op in AutoHarvestTests.INPUT]

    def test_off_by_default_and_does_nothing(self):
        self.assertFalse(self.auto.on)
        self.assertFalse(st.DEFAULTS["auto_harvest"])
        self.assertEqual(self.auto.tick(), "off")
        self.assertEqual(self.agents, [], "no agent while off")
        self.assertEqual(self.auto.status()["on"], False)

    def test_switch_is_kept_in_the_config(self):
        from . import config
        self.auto.set(True)
        self.assertTrue(config.load(self.cfg_path)["auto_harvest"])
        self.auto.set(False)
        self.assertFalse(config.load(self.cfg_path)["auto_harvest"])
        from .autoharvest_player import PlayerAutoHarvest
        nope = PlayerAutoHarvest(self.game, dict(self.cfg), unsupported="no screen-reading packages")
        with self.assertRaises(ValueError):
            nope.set(True)
        self.assertFalse(nope.status()["supported"])

    def test_refusals_press_nothing(self):
        self.auto.set(True)
        self.probe["fg_is_game"] = False
        self.assertEqual(self.auto.tick(), "not in front")
        self.assertEqual(self.auto.tick(), "waiting")
        self.now[0] += 1000
        self.probe.update(fg_is_game=True, idle_s=100)
        self.assertEqual(self.auto.tick(), "you are here")
        self.assertAlmostEqual(self.auto.state["next_look_at"] - self.now[0], 505, delta=1)
        self.now[0] += 1000
        self.probe["idle_s"] = 10 ** 4
        self.due.stop()
        from unittest import mock
        from . import autoharvest as ah
        with mock.patch.object(ah, "due_in", lambda c, age: 200):
            self.assertEqual(self.auto.tick(), "not ready")
        self.due.start()
        self.assertEqual(self.agents, [], "no agent until everything holds")

    def test_harvest(self):
        self.auto.set(True)
        with self.plan_patch():
            self.assertEqual(self.auto.tick(), "harvested", json.dumps(self.auto.status(), indent=1))
        ops = self.agents[0].ops
        self.assertLess(ops.index("guard"), ops.index("steps"))
        self.assertNotIn("mem_probe", ops, "no memory reads for players")
        self.assertNotIn("mem_trace_start", ops)
        self.assertNotIn("rec_start", ops, "no recording for players")
        s = self.auto.status()
        self.assertEqual(s["last_harvest"]["status"], "done")
        self.assertIn("gold", s["last_harvest"]["forecast_vs_actual"])

    def test_player_touches_mid_harvest(self):
        self.auto.set(True)
        self.knobs = {"touch_at_op": 3}
        with self.plan_patch():
            self.assertEqual(self.auto.tick(), "you are here")
        self.assertNotIn("click_here", [e if isinstance(e, str) else e[1] for e in self.fake.events])

    def test_switched_off_mid_harvest(self):
        self.auto.set(True)

        def hook(op):
            if op == "read":
                self.auto.cfg["auto_harvest"] = False
        self.knobs = {"hook": hook}
        with self.plan_patch():
            self.assertEqual(self.auto.tick(), "off")
        self.assertEqual(self.pressed(), [])

    def test_endpoints(self):
        from .server import make_server
        import threading
        import urllib.request
        self.game.auto = self.auto
        srv = make_server(self.game, self.cfg["token"], port=0, quiet=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def req(method, body=None, token="t0k3n"):
            r = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/autoharvest",
                                       data=json.dumps(body).encode() if body is not None else None, method=method,
                                       headers={"X-Helper-Token": token, "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r, timeout=10) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read() or b"null")
        self.assertEqual(req("GET")[1]["on"], False)
        self.assertEqual(req("GET", token="wrong")[0], 401)
        self.assertEqual(req("POST", {"on": "yes"})[0], 400)
        code, s = req("POST", {"on": True})
        self.assertEqual((code, s["on"]), (200, True))
        self.assertEqual(req("GET")[1]["on"], True)
        self.assertEqual(req("POST", {"on": False})[1]["on"], False)
        self.auto._unsupported = "the screen reading needs NumPy, SciPy and Pillow"
        code, s = req("POST", {"on": True})
        self.assertEqual(code, 409)

    def test_asis_plan_matches_cycle_plan(self):
        """The player's plan is tools/cycle_plan.py's asis plan, without its red-preview subprocess (the harvest job
        checks the preview itself)."""
        from unittest import mock
        from .autoharvest_player import asis_plan
        sys.path.insert(0, os.path.join(st.ROOT, "tools"))
        import cycle_plan
        with open(self.fake.meta(), "rb") as f:
            raw = f.read()
        with mock.patch.object(cycle_plan, "preview_red", lambda *a: False):
            self.assertEqual(asis_plan(raw), cycle_plan.make("asis", raw))

    def test_devpc_switch_runs_the_timer_tick(self):
        """Remote mode with ~/bin/bxp-game (the maintainer's helper on the dev PC): the site's switch runs
        helper/autoharvest.py's tick, holding the helper's one-job lock; its status comes from that tick's state."""
        from unittest import mock
        from . import autoharvest as ah
        from .autoharvest_player import PlayerAutoHarvest
        cfg = dict(self.cfg, mode="remote", ssh_host="gamepc")
        bxp = os.path.join(self.tmp, "bxp-game")
        open(bxp, "w").close()
        auto = PlayerAutoHarvest(self.game, cfg)
        held = []

        def tick():
            held.append(self.game.game_lock.locked())
            return "he is there"
        off = os.path.join(self.tmp, "autoharvest-off")
        with mock.patch.object(ah, "BXP_GAME", bxp), mock.patch.object(ah, "tick", tick), \
                mock.patch.object(ah, "OFF_FILE", off), \
                mock.patch.object(ah, "status_dict", lambda: {"on": True, "reason": "he is there", "detail": "x",
                                                              "last_tick": "2026-12-03 14:00:00", "fail_streak": 0,
                                                              "last_harvest": {"at": "2026-12-03 13:00:00",
                                                                               "job": "j1"}}):
            self.assertIsNone(auto.unsupported())
            self.assertEqual(auto.tick(), "off", "off by default")
            open(off, "w").close()
            auto.set(True)
            self.assertFalse(os.path.exists(off), "on: the kill-switch file is removed")
            self.assertEqual(auto.tick(), "he is there")
            self.assertEqual(held, [True], "under the helper's own job lock")
            self.assertFalse(self.game.game_lock.locked())
            self.assertEqual(os.environ.get("BALLXPIT_SSH_HOST"), "gamepc")
            s = auto.status()
            self.assertEqual((s["on"], s["reason"], s["where"]), (True, "you are here", "devpc"))
            self.assertEqual(s["last_tick"], "2026-12-03T14:00:00")
            self.assertEqual(s["last_harvest"]["at"], "2026-12-03T13:00:00")
            with self.game.game_lock:
                self.assertEqual(auto.tick(), "busy")
            self.assertEqual(len(held), 1)
            auto.set(False)  # off writes the file the running job's guard and the timer watch
            self.assertTrue(os.path.exists(off))
            self.assertEqual(auto.tick(), "off")
            self.assertEqual(len(held), 1)
        os.environ.pop("BALLXPIT_SSH_HOST", None)
        auto2 = PlayerAutoHarvest(self.game, cfg)  # remote mode without bxp-game: a player's helper, not supported
        with mock.patch.object(ah, "BXP_GAME", os.path.join(self.tmp, "none")):
            self.assertIn("local mode", auto2.unsupported())

    def test_job_folders_are_pruned(self):
        from .autoharvest_player import KEEP_JOBS
        for i in range(KEEP_JOBS + 3):
            os.makedirs(os.path.join(self.game.jobs_dir, f"20261203-0000{i:02d}-autoharvest-aaaaa{i}"))
        os.makedirs(os.path.join(self.game.jobs_dir, "20261203-000000-harvest-bbbbbb"))
        self.auto._prune_jobs()
        left = sorted(os.listdir(self.game.jobs_dir))
        self.assertEqual(len([d for d in left if "-autoharvest-" in d]), KEEP_JOBS)
        self.assertIn("20261203-000000-harvest-bbbbbb", left, "other jobs untouched")
        self.assertIn(f"20261203-0000{KEEP_JOBS + 2:02d}-autoharvest-aaaaa{KEEP_JOBS + 2}", left, "the newest kept")

    def test_refused_attempt_keeps_no_folder(self):
        self.auto.set(True)
        self.knobs = {"idle_ms": 1000}  # the agent sees input a second ago
        with self.plan_patch():
            self.assertEqual(self.auto.tick(), "you are here")
        self.assertEqual([d for d in os.listdir(self.game.jobs_dir) if "-autoharvest-" in d], [])

    def test_player_harvest_writes_no_evidence(self):
        from unittest import mock
        from . import harvest
        self.auto.set(True)
        with self.plan_patch(), mock.patch.object(harvest, "_log_evidence") as ev, \
                mock.patch.object(harvest, "_refit") as rf:
            self.assertEqual(self.auto.tick(), "harvested", json.dumps(self.auto.status(), indent=1))
        ev.assert_not_called()
        rf.assert_not_called()

    def test_small_screen_is_supported(self):
        """Any screen size starts the agent now (it was refused below 2560 x 1509); its own checks come next: here the
        agent sees input a second ago, so nothing is pressed."""
        self.auto.set(True)
        self.probe["screen"] = [1920, 1080]
        self.knobs = {"idle_ms": 1000}
        with self.plan_patch():
            self.assertEqual(self.auto.tick(), "you are here")
        self.assertEqual(len(self.agents), 1)
        self.assertEqual(self.pressed(), [])

    def test_devpc_status_says_the_timer_still_runs(self):
        from unittest import mock
        from . import autoharvest as ah
        from .autoharvest_player import PlayerAutoHarvest
        bxp = os.path.join(self.tmp, "bxp-game")
        open(bxp, "w").close()
        auto = PlayerAutoHarvest(self.game, dict(self.cfg, mode="remote"))
        d = {"on": True, "timer_active": True, "reason": "not due", "detail": "", "fail_streak": 0}
        with mock.patch.object(ah, "BXP_GAME", bxp), mock.patch.object(ah, "status_dict", lambda: dict(d)):
            self.assertEqual(auto.status()["reason"], "timer")
            d["timer_active"] = False
            self.assertEqual(auto.status()["reason"], "off")

    def test_data_now_prune_touches_only_its_own_folders(self):
        from .autoharvest_player import PlayerAutoHarvest
        now = os.path.join(self.tmp, "now[1]")  # a [ in the path: escaped, still pruned
        names = [f"20261203-12{i:02d}00-auto" for i in range(22)] + ["my-plan-auto", "20261203-120000"]
        for n in names:
            os.makedirs(os.path.join(now, n))
        gone = PlayerAutoHarvest._prune_dirs(now, "*-auto", 20, name_re=r"\d{8}-\d{6}-auto")
        self.assertEqual(sorted(os.path.basename(d) for d in gone), names[:2])
        left = os.listdir(now)
        self.assertIn("my-plan-auto", left)
        self.assertIn("20261203-120000", left)
        self.assertEqual(len(left), 22)


class AimReadHarvestTests(AgentBase, st.Base):
    """The harvest job reading the pretend game's aim (its camera model launch_bias_deg off)."""
    save_src, score_aim = st.PINNED_SAVE, True
    X, ANG, hplan = st.HarvestTests.X, st.HarvestTests.ANG, st.HarvestTests.hplan

    def setUp(self):
        super().setUp()
        self.X = st.HarvestTests.white_launch_x(self.fake.meta())
        if self.X is None:
            self.skipTest("no white launch at aim127's angle in this town")
        self.agent = self.game.host.server

    def harvest(self, **opts):
        opts.setdefault("record", False)
        return self.run_job(self.game.start_harvest(self.hplan(), opts))

    def steps_of(self, *ops):
        return [e for e in self.fake.events if isinstance(e, tuple) and e[0] == "step" and e[1] in ops]

    def not_launched(self, j, at, text):
        self.assertEqual((j["status"], st.HarvestTests.failed_at(self, j)), ("failed", at),
                         json.dumps(j["steps"], indent=1))
        self.assertIn(text, j["steps"][-1]["detail"])
        self.assertEqual(self.steps_of("click_here"), [])
        self.assertIsNone(self.fake.launched_aim)

    def test_launch_is_the_read_aim_to_the_bit(self):
        self.fake.launch_bias_deg = 0.037
        j = self.harvest(mem_trace=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        r = j["result"]
        ar, m = r["aim_read"], r["aim_match"]
        self.assertLessEqual(abs(ar["error_deg"]), 0.01)            # the model's 0.037 is gone
        self.assertAlmostEqual(ar["model_error_deg"], 0.037, places=3)
        self.assertEqual(ar["bits"], m["recorded_bits"])
        self.assertTrue(m["recorded_equal"])
        self.assertEqual([aimread.bits_of(v) for v in self.fake.launched_aim], ar["bits"])
        self.assertGreaterEqual(len(r["aim_reads"]), 2)
        self.assertLess(self.agent.ops.index("mem_aim"), self.agent.ops.index("mem_trace_start"))
        hold = self.steps_of("aim_is", "click_here")
        self.assertEqual([e[1] for e in hold], ["aim_is", "click_here"])
        self.assertEqual([int(v) for v in hold[0][2:4]], ar["bits"])
        self.assertIn("aim read", [s["name"] for s in j["steps"]])

    def model_aimed(self, j, why):
        """Launched on the camera model, loudly."""
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        detail = next(s["detail"] for s in j["steps"] if s["name"] == "aim")
        self.assertIn("CAMERA MODEL AIM (the game's aim is not read:", detail)
        self.assertIn(why, detail)
        self.assertIn(why, j["result"]["aim_by"])
        self.assertTrue(any("CAMERA MODEL AIM" in ln for ln in j["log"]))
        self.assertNotIn("aim_read", j["result"])
        self.assertNotIn("aim_match", j["result"])
        self.assertEqual(self.steps_of("aim_is"), [])
        self.assertEqual(len(self.steps_of("click_here")), 1)

    def test_off_is_labelled(self):
        self.model_aimed(self.harvest(read_aim=False), "--no-read-aim")
        self.assertNotIn("mem_aim", self.agent.ops)

    def test_unreadable_falls_back_to_the_model(self):
        self.agent.aim_error = "Exception: slot_BaseMgr points at class Foo"
        self.model_aimed(self.harvest(), "points at class Foo")

    def test_aim_not_following_the_mouse_falls_back(self):
        self.agent.aim_stuck = True
        self.model_aimed(self.harvest(), "did not follow the mouse")

    def test_wrong_fields_fall_back(self):
        def other(r):
            r["aim_bits"] = [aimread.bits_of(math.cos(1.0)), aimread.bits_of(math.sin(1.0))]
        self.agent.aim_hook = other
        self.model_aimed(self.harvest(), "not the direction to the game's cursor position")

    def test_a_wrong_aim_needs_the_full_preview_fit(self):
        """Read but not this cursor's aim (a gamepad?): the few-dots launch and --model-aim are off."""
        from . import harvest as hv
        self.agent.aim_stuck = True
        real = hv.ha.check_bent

        def few(d, *a, **k):
            d.update(few=True)
            return False, "only 2 preview dots", {}
        try:
            hv.ha.check_bent = few
            self.not_launched(self.harvest(model_aim=True), "aim", "only a full preview fit may launch")
        finally:
            hv.ha.check_bent = real

    def test_a_wrong_aim_needs_the_bent_fit(self):
        """No engine town: the straight check alone does not launch an aim known not to be this cursor's."""
        from . import harvest as hv
        self.agent.aim_stuck = True
        real = hv._preview_predictor
        self.addCleanup(setattr, hv, "_preview_predictor", real)
        hv._preview_predictor = lambda job, data: (None, real(job, data)[1])
        real_check = hv.ha.check
        self.addCleanup(setattr, hv.ha, "check", real_check)
        hv.ha.check = lambda *a: (True, "straight", {})
        self.not_launched(self.harvest(), "aim", "only a full preview fit may launch")

    def test_unscored_is_no_way_out_of_a_poor_score(self):
        from . import harvest as hv
        real = hv._AimScorer._one
        self.addCleanup(setattr, hv._AimScorer, "_one", real)
        n = [0]

        def one(self_, aim, deg=0.0):   # the plan, its spread, the first aim (poor), then no forecast answers
            n[0] += 1
            if n[0] > 3:
                raise RuntimeError("slow PC")
            return {"gold": 10.0 if n[0] == 3 else 100.0}
        hv._AimScorer._one = one
        self.not_launched(self.harvest(), "aim", "scores clearly worse than the plan's")

    def test_unsettled_aim_is_not_launched(self):
        self.agent.aim_error = "Exception: the game's aim did not settle in 1500 ms (360 frames seen, the same aim in ...)"
        self.not_launched(self.harvest(), "aim", "the mouse or the camera is moving")

    def test_a_read_failing_after_others_worked_is_not_launched(self):
        n = [0]

        def later(r):
            n[0] += 1
            if n[0] >= 3:
                raise RuntimeError("Exception: read failed at 0x10")
        self.fake.launch_bias_deg = 0.037   # a second pixel is hovered
        self.agent.aim_hook = later
        self.not_launched(self.harvest(), "aim", "read failed")

    def test_far_and_unscored_is_not_launched(self):
        from . import harvest as hv
        real, hv.aimread.NEAR_DEG = hv.aimread.NEAR_DEG, 1e-9
        score, hv._AimScorer._bases = hv._AimScorer._bases, lambda self: None
        try:
            self.not_launched(self.harvest(), "aim", "it is not scored")
        finally:
            hv.aimread.NEAR_DEG, hv._AimScorer._bases = real, score

    def test_moved_mouse_is_not_launched(self):
        def moved(r):
            r["cursor"] = [r["cursor"][0] + 1, r["cursor"][1]]
        self.agent.aim_hook = moved
        self.not_launched(self.harvest(), "aim", "someone moved the mouse")

    def test_options(self):
        from . import harvest as hv
        self.assertTrue(hv.options({})["read_aim"])   # on in every helper

    def test_aim_changed_at_the_click_is_not_launched(self):
        """The camera moves between the read and the click: the game holds other floats, so no click."""
        def op(name):
            if name == "mem_trace_start":   # after the preview check, just before the click
                self.fake.launch_bias_deg = 0.02
        self.agent.hook = op
        self.not_launched(self.harvest(mem_trace=True), "launch", "no longer the one read")

    def test_worse_scores_are_refused_or_a_neighbour_taken(self):
        from . import harvest as hv
        real = hv._AimScorer._score
        calls = []

        def first_bad(self_, tg):
            calls.append(tg["px"])
            return {"rate": "bad" if len(calls) == 1 else "good", "scored": True, "index": {}, "why": "clearly worse"}

        def all_bad(self_, tg):
            return {"rate": "bad", "scored": True, "index": {}, "why": "forecasts clearly worse: 0.50 of the plan's"}

        def weak(self_, tg):   # the last one tried the best
            calls.append(tuple(tg["px"]))
            return {"rate": "weak", "scored": True, "index": {"plan spread": 0.1 + 0.01 * len(calls)}, "why": "weak"}
        try:
            hv._AimScorer._score = first_bad
            j = self.harvest(dry_run=True)
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            self.assertNotEqual(tuple(j["result"]["aim_read"]["px"]), tuple(calls[0]))
            self.assertLessEqual(abs(j["result"]["aim_read"]["error_deg"]), aimread.NEAR_DEG)
            hv._AimScorer._score = weak
            calls.clear()
            self.fake.screen = "town"
            j = self.harvest(dry_run=True)
            self.assertEqual(tuple(j["result"]["aim_read"]["px"]), calls[-1])
            hv._AimScorer._score = all_bad
            self.fake.screen = "town"
            self.not_launched(self.harvest(), "aim", "scores clearly worse than the plan's")
        finally:
            hv._AimScorer._score = real

    def test_scored_at_the_read_aim(self):
        j = self.harvest(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        sc = j["result"]["aim_read"]["score"]
        self.assertTrue(sc["scored"], sc)
        self.assertEqual(set(sc["base"]), {"plan", "plan spread"})
