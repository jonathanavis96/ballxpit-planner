"""helper/searchlog.py: the page's pick rule, the moves, and the one capped file.  python3 -m unittest helper.searchlog_test"""
import json
import os
import tempfile
import unittest

from . import searchlog


def res(check, nxt=None, rank01=(0, 0)):
    r = {"rank": [rank01[0], rank01[1], -check], "score": {"total": check}}
    if nxt is not None:
        r["nextMean"] = nxt
    return r


class PickRule(unittest.TestCase):
    """The page's pick rule, the engine's (`bxp pick`, engine-rs keep::pick_json): needs a built bxp."""

    def test_best_check(self):
        self.assertEqual(searchlog.pick_index([res(100), res(120), res(90)]), 1)

    def test_build_first_beats_any_check(self):
        self.assertEqual(searchlog.pick_index([res(500, rank01=(1, 0)), res(100)]), 1)

    def test_near_tie_goes_to_the_next_harvests(self):
        # 1000 and 996 are within 0.5 %: the better next harvests win
        self.assertEqual(searchlog.pick_index([res(1000, nxt=10), res(996, nxt=20), res(900, nxt=99)]), 1)

    def test_fewer_ring_violations_beat_any_check(self):
        # THE RING RULE FIRST (ringzero): the count ranks before the check, under build first; off: not counted
        r1 = {**res(1000), "ringRule": {"on": True, "violations": 1}}
        r0 = {**res(900), "ringRule": {"on": True, "violations": 0}}
        self.assertEqual(searchlog.pick_index([r1, r0]), 1)
        self.assertEqual(searchlog.pick_index([{**r1, "ringRule": {"on": False, "violations": 1}}, r0]), 0)
        self.assertEqual(searchlog.pick_index([r1, {**r0, "rank": [1, 0, -900]}]), 0)

    def test_fewer_inside_the_cluster_first(self):
        # the enclosed rule (enclosed2): fewer resource tiles inside the cluster wins over any score; off: not ranked
        a, b = res(500), res(100)
        a["enclosedRule"], b["enclosedRule"] = {"on": True, "inside": 4}, {"on": True, "inside": 0}
        self.assertEqual(searchlog.pick_index([a, b]), 1)
        a["enclosedRule"]["on"] = b["enclosedRule"]["on"] = False
        self.assertEqual(searchlog.pick_index([a, b]), 0)

    def test_none_answered(self):
        self.assertIsNone(searchlog.pick_index([None, None]))
        self.assertEqual(searchlog.pick_index([None, res(1)]), 1)


class Moves(unittest.TestCase):
    def test_only_what_moves(self):
        town = {"buildings": [{"id": 1, "x": 0, "y": 0, "rotation": 4}, {"id": 2, "x": 3, "y": 3, "rotation": 1}]}
        r = {"layout": {"1": {"x": 0, "y": 0, "rot": 0}, "2": {"x": 4, "y": 3, "rot": 1}}}
        self.assertEqual(searchlog.moves_of(town, r), {"2": [4, 3, 1]})


class RuleCounts(unittest.TestCase):
    def test_ring_rule_count(self):
        self.assertEqual(searchlog._ring({"ringRule": {"on": True, "violations": 0, "pairs": []}}), 0)
        self.assertEqual(searchlog._ring({"ringRule": {"violations": 3}}), 3)
        self.assertIsNone(searchlog._ring({}))

    def test_ring_spacing_count(self):
        self.assertEqual(searchlog._shared({"ringRule": {"violations": 1, "shared": 0, "sharedPairs": []}}), 0)
        self.assertEqual(searchlog._shared({"ringRule": {"shared": 13}}), 13)
        self.assertIsNone(searchlog._shared({"ringRule": {"violations": 2}}))
        self.assertIsNone(searchlog._shared({}))


class OneCappedFile(unittest.TestCase):
    def test_last_lines_kept(self):
        d = tempfile.mkdtemp()
        for k in range(searchlog.LINES_KEPT + 7):
            p = searchlog.append(d, {"n": k})
        with open(p) as f:
            lines = [json.loads(x) for x in f]
        self.assertEqual([x["n"] for x in lines], list(range(7, searchlog.LINES_KEPT + 7)))
        self.assertEqual(os.listdir(d), ["searches.jsonl"])

    def test_under_max_bytes(self):
        d = tempfile.mkdtemp()
        big = "x" * (searchlog.MAX_BYTES // 5)
        for k in range(12):
            p = searchlog.append(d, {"n": k, "pad": big})
        self.assertLessEqual(os.path.getsize(p), searchlog.MAX_BYTES)
        with open(p) as f:
            self.assertEqual(json.loads(f.read().splitlines()[-1])["n"], 11)

    def test_entry_of_a_real_shape(self):
        town = {"buildings": [{"id": 309, "x": 27, "y": 0, "rotation": 1}]}
        runs = [{"seed": 1, "aim": "scripted", "launchSecs": 180.0}, {"seed": 2}]
        wedge = {"locked": True, "launchLocked": True, "limit": 5.0, "first": 1.0399999767541885, "all": 6.239999860525131,
                 "crew": 17, "atTopSpeed": 17, "each": [1.04], "seconds": 20.0}
        seeds = [{"result": dict(res(519299.5), seedOrigin="current layout", keptCurrent=True, wedge=wedge,
                                 launchExact={"x_world": -0.16875000000000007, "angle_deg": 90.0},
                                 layout={"309": {"x": 27, "y": 0, "rot": 1}}), "current_rank": [0, 0, -519299.5]},
                 {"result": dict(res(419850.2), seedOrigin="zoned", keptCurrent=False,
                                 layout={"309": {"x": 31, "y": 0, "rot": 0}})}]
        e = searchlog.entry(town, runs, seeds, started=0.0, now=120.0)
        self.assertEqual(e["pick"]["seed"], 1)
        self.assertEqual(e["pick"]["moves"], {})
        self.assertEqual(e["current"], [0, 0, -519299.5])
        self.assertEqual(e["seeds"][1]["from"], "zoned")
        self.assertEqual(e["opts"], {"aim": "scripted", "launchSecs": 180.0})
        # the engine's wedge report, per seed and on the pick (an engine without it: None)
        short = {"locked": True, "in": True, "first": 1.04, "all": 6.24, "at": 17, "crew": 17, "x": -0.169, "deg": 90.0}
        self.assertEqual(e["seeds"][0]["wedge"], short)
        self.assertEqual(e["pick"]["wedge"], short)
        self.assertIsNone(e["seeds"][1]["wedge"])
        # an engine that says who never came out of the wedge: their count is kept
        self.assertEqual(searchlog._wedge({"wedge": dict(wedge, lost=[0, 5, 6, 11])})["lost"], 4)
        self.assertEqual(searchlog._wedge({"wedge": dict(wedge, lost=[])})["lost"], 0)

    def test_pick_keeps_a_huts_direction(self):
        """The logged pick keeps hutAim and hutChoice (a Gatherer's Hut's direction as the search chose it), so a logged
        search reproduces the pick; a pick without them has neither key."""
        town = {"buildings": [{"id": 309, "x": 27, "y": 0, "rotation": 1}]}
        choice = [{"id": 309, "char": "kRecaller", "from": 31.5, "to": 44.0, "fromPick": 10.0, "toPick": 12.0,
                   "screened": 5, "tried": 3}]
        with_hut = dict(res(500.0), layout={"309": {"x": 27, "y": 0, "rot": 1}}, hutAim={"309": 44.0}, hutChoice=choice)
        e = searchlog.entry(town, [{"seed": 1}], [{"result": with_hut}], started=0.0, now=10.0)
        self.assertEqual(e["pick"]["hutAim"], {"309": 44.0})
        self.assertEqual(e["pick"]["hutChoice"], choice)
        json.dumps(e)
        without = dict(res(500.0), layout={"309": {"x": 27, "y": 0, "rot": 1}})
        e = searchlog.entry(town, [{"seed": 1}], [{"result": without}], started=0.0, now=10.0)
        self.assertNotIn("hutAim", e["pick"])
        self.assertNotIn("hutChoice", e["pick"])


if __name__ == "__main__":
    unittest.main()
