"""Tests of the memory check before every click (helper/memcheck.py) through the pretend agent (helper/fakeagent.py):
armed in the town, in harvest mode and for the summary; a wrong state or another town stops the job before the click;
a game it cannot read leaves the screen checks to decide. The C# side (BxpAgent.MemExpect, ExpFails) is compile-checked
with ~/bin/bxp-cs-check and was run live (notes/aim-write.md "Memory check")."""
import json
import struct
import unittest

from . import memcheck
from .fixeddt_test import FixedDtBase


class TownTests(unittest.TestCase):
    def test_town_of_the_save(self):
        import os
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import save_layout as sl
        from . import selftest as st
        root = sl.parse(open(os.path.join(st.PINNED_SAVE, "meta1.yankai"), "rb").read())
        t = memcheck.town_of(root)
        b = sl.buildings(root)
        self.assertEqual(len(t), len(b))
        self.assertEqual(t[0][0], b[0]["Id"])
        self.assertEqual(struct.unpack("<f", struct.pack("<i", t[0][1]))[0], struct.unpack("<f", struct.pack("<f", b[0]["X"]))[0])

    def test_not_armed_without_an_agent(self):
        class H:
            agent = False
        self.assertEqual(memcheck.arm(H(), memcheck.TOWN), (False, "no job agent", None))


class MemCheckHarvestTests(FixedDtBase):
    def go(self):
        return self.run_job(self.game.start_harvest(self.hplan(), {"record": False}, fixed_dt=self.DT))

    def test_armed_before_every_click_and_cleared(self):
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        where = [(m["where"], m["states"], m["armed"]) for m in j["result"]["memory_check"]]
        self.assertEqual(where, [("the town", [0, 4, 12, 15], True), ("the town", [0, 12], True),
                                 ("the town", [0, 4, 12, 15], True), ("harvest mode", [4], True),
                                 ("the summary", [0, 12], True)])
        self.assertEqual(self.agent.exp_stops, [])
        self.assertIsNone(self.agent.exp, "cleared at the end")
        self.assertEqual([x["detail"][:3] for x in j["steps"] if x["name"] == "memory check"], ["on:"])

    def test_another_town_stops_before_the_harvest_click(self):
        self.agent.exp_moved = self.first_id()
        j = self.go()
        self.assertEqual(j["status"], "failed")
        self.assertEqual(j["steps"][-1]["name"], "the town")
        self.assertIn("another tile", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)
        self.assertNotIn("harvest", self.fake.screen, "the Harvest button was never clicked")

    def first_id(self):
        import os
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import save_layout as sl
        return sl.buildings(sl.parse(open(self.fake.meta(), "rb").read()))[0]["Id"]

    def test_a_wrong_state_at_the_launch_is_not_clicked(self):
        def hook(op):   # the game leaves harvest mode (a menu) between the aim and the launch click
            if op == "capture_dt" and self.fake.screen == "harvest":
                self.agent.exp_state = 1
        self.agent.hook = hook
        j = self.go()
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["steps"][-1]["name"], "launch")
        self.assertIn("CurState is 1", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)
        self.assertEqual(self.agent.cap["count"], 0, "the frame time is back")
        self.assertEqual([s[0] for s in self.agent.exp_stops], ["click_here"])

    def test_while_you_were_gone_after_the_load_is_closed(self):
        # 5 Dec 22:15: the game opened While You Were Gone (BaseMgr.CurState 15, kBaseReturn) over the town it had just
        # loaded, and the check stopped the job before close_notices could press its Cool button
        self.fake.screen = "away"
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.exp_stops, [])
        self.assertIn("away", [n["kind"] for n in j["result"]["notices"]])
        self.assertIsNotNone(self.fake.launched_aim)

    def test_a_start_in_harvest_mode(self):
        self.fake.screen = "harvest"   # left open (a dry run, a player who opened it)
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.exp_stops, [])

    def test_unreadable_after_it_was_read_stops(self):
        def hook(op):   # the game stops being readable once harvest mode is open (a crash, a restart)
            if op == "mem_expect" and self.fake.screen == "harvest":
                self.agent.exp_unreadable = "read failed at 0x1234"
        self.agent.hook = hook
        j = self.go()
        self.assertEqual(j["status"], "failed")
        self.assertIn("could not be read for the check any more", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)

    def test_a_stop_at_the_wheel_is_a_refusal(self):
        def hook(op):   # a menu opens in harvest mode before the camera's wheel
            if op == "steps" and self.fake.screen == "harvest" and self.agent.exp and self.agent.exp[0] == [4]:
                self.agent.exp_state = 1
        self.agent.hook = hook
        j = self.go()
        self.assertEqual(j["status"], "failed")
        self.assertIn("CurState is 1", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)
        self.assertNotIn("Traceback", "\n".join(j["log"]))

    def test_unreadable_leaves_the_screen_checks(self):
        self.agent.exp_unreadable = "this game build is not the one this helper knows"
        j = self.go()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        st = [x for x in j["steps"] if x["name"] == "memory check"]
        self.assertEqual(len(st), 1)
        self.assertTrue(st[0]["detail"].startswith("off for this harvest (this game build"), st[0]["detail"])
        self.assertFalse(any(m["armed"] for m in j["result"]["memory_check"]))


if __name__ == "__main__":
    unittest.main()
