"""New layout + harvest pressed before the harvest is due (helper/now.py _early): the search runs on a read-only copy of
the live save while the game runs, the frame time is chosen then, the job waits until due, saves and quits, and writes
that plan when the town it saved is the one searched; otherwise it searches again on that save."""
import json
import os
import shutil
import subprocess
import unittest
from unittest import mock

from . import harvest, now
from . import selftest as st
from .fixeddt_test import FixedDtBase


class EarlySearchTests(FixedDtBase):
    def setUp(self):
        super().setUp()
        self.agent.measure_trace = self.trace_at(143.8)
        self.cmds = []
        for p in (mock.patch.object(now, "EARLY_MIN_S", 1), mock.patch.object(now, "WAIT_TICK_S", 0.05)):
            p.start()
            self.addCleanup(p.stop)

    def go(self, lefts, search=None, sigs=None):
        """Run the now job with a faked search; lefts: the due times the live save says, in turn (then 0)."""
        nplan = dict(self.hplan(), **self.plan)
        real_run = subprocess.run
        it = iter(lefts)

        def fake_search(cmd, *a, **kw):
            if not any(str(x).endswith("layout_now.py") for x in cmd):
                return real_run(cmd, *a, **kw)
            self.cmds.append(cmd)
            d = cmd[cmd.index("--dir") + 1]
            with open(os.path.join(d, "plan.json"), "w") as f:
                json.dump(dict(nplan, frame_dt=float(cmd[cmd.index("--frame-dt") + 1])), f)

            class R:
                returncode = 0
            return R()

        def fake_due(game):
            return game.read_save(), next(it, 0)
        o = harvest.with_fixed_dt(harvest.options({"record": False, "apply_layout": True, "launch_if_closed": True}),
                                  "auto")
        patches = [mock.patch("helper.now.subprocess.run", side_effect=fake_search),
                   mock.patch.object(now, "due_left", side_effect=fake_due)]
        if sigs is not None:
            patches.append(mock.patch.object(now, "layout_signature", side_effect=sigs))
        for p in patches:
            p.start()
        try:
            job = self.game.start("now", lambda j: now.run(self.game, j, None, o, dict({"seconds": 1}, **(search or {}))),
                                  {})
            j = self.run_job(job)
        finally:
            for p in patches:
                p.stop()
        r = j.get("result") or {}
        for rel in (r.get("save_copy"), (r.get("early_search") or {}).get("save_copy")):
            if rel:   # data/now/<ts>[-early]/ made by the job: removed again
                shutil.rmtree(os.path.dirname(os.path.join(st.ROOT, rel)), ignore_errors=True)
        return j

    def names(self, j):
        return [s["name"] for s in j["steps"]]

    def test_searched_while_he_plays_and_reused(self):
        j = self.go([2])
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(len(self.cmds), 1, "one search, before the save")
        raw = self.cmds[0][self.cmds[0].index("--raw") + 1]
        self.assertTrue(os.path.basename(os.path.dirname(raw)).endswith("-early"), raw)
        n = self.names(j)
        self.assertLess(n.index("frame time chosen"), n.index("search"), "the frame time read during the wait")
        self.assertLess(n.index("search"), n.index("wait"))
        self.assertLess(n.index("wait"), n.index("save through the pause menu"))
        self.assertLess(n.index("copy the save"), n.index("same town"))
        self.assertEqual(n.count("search"), 1)
        self.assertEqual(n.count("frame time chosen"), 1, "measured once")
        es = j["result"]["early_search"]
        self.assertTrue(es["same_town"])
        self.assertEqual(j["result"]["plan"], es["plan"])
        # the measured 144 Hz monitor harvests at its highest exact rate (fixeddt.exact_rate: 129 fps), not at 144
        from . import fixeddt
        self.assertEqual(self.agent.cap_events[0], ("set", fixeddt.count_for_rate(fixeddt.exact_rate(144))),
                         "the measured 144 Hz harvests it, at the exact rate below")
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertEqual([s["id"] for s in j["plan"]][:3], ["presearch", "wait", "save"])
        from . import overlay
        self.assertTrue({"presearch", "wait"} <= set(overlay.HIDDEN), "no panel over his game while he plays")

    def test_pressed_early_is_not_refused_as_not_ready(self):
        """The save's clocks say the harvest is 5 minutes away (the reason for the early search): the readiness check
        leaves it to the early path's wait, which is not refused up front (PR #422 review)."""
        from . import autoharvest
        c = {"harvested": True, "world": 621144, "last_harvest": 621144 - 300, "harvests": 98}
        with mock.patch.object(autoharvest, "clocks", lambda data: dict(c)), \
                mock.patch.object(harvest, "save_age", lambda game, root: 0.0):
            j = self.go([2])
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("harvest ready", self.names(j), "checked by the wait, not twice")

    def test_not_early_a_search_first_gives_the_harvest_its_time(self):
        """Early off, the harvest 100 s away, a 120 s search before the launch: goes on."""
        from . import autoharvest
        c = {"harvested": True, "world": 621144, "last_harvest": 621144 - 500, "harvests": 98}
        with mock.patch.object(autoharvest, "clocks", lambda data: dict(c)), \
                mock.patch.object(harvest, "save_age", lambda game, root: 0.0):
            j = self.go([2], search={"early": False, "seconds": 120})
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.names(j)[0], "harvest ready")

    def test_town_changed_during_the_wait_searches_again(self):
        j = self.go([2], sigs=[{"buildings": [[1]]}, {"buildings": [[2]]}])
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(len(self.cmds), 2, "the second on the save written on the way out")
        raw2 = self.cmds[1][self.cmds[1].index("--raw") + 1]
        self.assertFalse(os.path.basename(os.path.dirname(raw2)).endswith("-early"))
        self.assertNotIn("same town", self.names(j))
        self.assertFalse(j["result"]["early_search"]["same_town"])
        self.assertIn("the town changed while the job waited", "\n".join(j["log"]))

    def test_due_soon_searches_after_the_save(self):
        with mock.patch.object(now, "EARLY_MIN_S", 60):
            j = self.go([30])
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(len(self.cmds), 1)
        n = self.names(j)
        self.assertNotIn("wait", n)
        self.assertLess(n.index("quit the game"), n.index("search"))
        self.assertNotIn("early_search", j["result"])

    def test_off(self):
        j = self.go([2], search={"early": False})
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        n = self.names(j)
        self.assertNotIn("wait", n)
        self.assertLess(n.index("quit the game"), n.index("search"))

    def test_due_left_counts_the_saves_age_on_any_host(self):
        """Codex #196: the save's age comes from the hosts' common snapshot(), so a save 100 s old is 100 s nearer."""
        import time
        from . import autoharvest
        data = self.game.read_save()
        c = dict(autoharvest.clocks(data), harvested=True, world=1000, last_harvest=1000)
        with mock.patch.object(autoharvest, "clocks", return_value=c), \
                mock.patch.object(self.game.host, "snapshot", return_value={"save": {"mtime": time.time() - 100}}):
            _, left = now.due_left(self.game)
        self.assertAlmostEqual(left, autoharvest.REFRESH_LEN - 95, delta=1)
        with mock.patch.object(autoharvest, "clocks", return_value=c), \
                mock.patch.object(self.game.host, "snapshot", side_effect=RuntimeError("no host")):
            _, left = now.due_left(self.game)
        self.assertEqual(left, autoharvest.REFRESH_LEN, "no age: late, never early")

    def test_signature_ignores_stock_and_clocks(self):
        import save_layout as sl
        data = self.game.read_save()
        a = sl.parse(data)
        b = sl.parse(data)
        b["WorldTime"] = (b.get("WorldTime") or 0) + 500
        b["TotalResources"] = {"changed": True}
        sl.buildings(b)[0]["HeldResources"] = None
        sl.buildings(b)[0]["CurTaskSecs"] = 99.0
        self.assertEqual(now.signature_diff(now.layout_signature(a), now.layout_signature(b)), [])
        sl.buildings(b)[0]["X"] = float(sl.buildings(b)[0]["X"]) + 1.0
        self.assertEqual(now.signature_diff(now.layout_signature(a), now.layout_signature(b)),
                         ["buildings: 2 entries differ"])


if __name__ == "__main__":
    unittest.main()
