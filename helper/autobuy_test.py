"""The website's Buy / Upgrade / Buy all (4 Dec 2026): POST /api/buy/check and /api/buy, helper/jobs.py check_buy,
start_buy and step_bought, on the pretend game PC (helper/fakehost.py) with the pinned test save."""
import json
import os
import struct
import sys
import unittest
import urllib.request

from .config import ROOT
from .selftest import Base

sys.path.insert(0, os.path.join(ROOT, "tools"))
import save_buy  # noqa: E402
import save_layout  # noqa: E402
from enums import BUILDING_TYPE  # noqa: E402


def upgradable(data, rich=False):
    """Buildings the save could upgrade now: [(id, type, cost)] (rich: whatever the stock)."""
    root, _ = save_buy.parse(data)
    stock = save_layout.arr(root["NumResources"])
    out = []
    for b in save_layout.buildings(root):
        t = BUILDING_TYPE[b["Type"]]
        if b["CurState"] != 0 or save_buy.can_upgrade(save_buy.bdef(t), b["UpgradeLvl"]) is not True:
            continue
        c = save_buy.cost_of(save_buy.next_cost(save_buy.bdef(t), b["UpgradeLvl"]))
        if rich or all(stock[save_buy.RES5.index(k)] >= v for k, v in c.items()):
            out.append((b["Id"], t, c))
    return out


def rd(path):
    with open(path, "rb") as f:
        return f.read()


def set_stock(path, stock):
    data = rd(path)
    root, _ = save_buy.parse(data)
    b = bytearray(data)
    p, n, _ = root["NumResources"]["$poff"]
    struct.pack_into("<" + "i" * n, b, p, *stock[:n])
    with open(path, "wb") as f:
        f.write(bytes(b))


class BuyTests(Base):
    def setUp(self):
        super().setUp()
        # the pinned save is poor: give the pretend game PC's save (and so the game's own save on quitting) stock
        set_stock(self.fake.meta(), [50000, 50000, 50000, 50000, 0])
        self.data = rd(self.fake.meta())

    def test_check_lists_the_purchases_and_their_price(self):
        bid, t, c = upgradable(self.data)[0]
        r = self.game.check_buy([{"kind": "upgrade", "id": bid, "cost": c}])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["cost"], c)
        self.assertEqual(r["steps"][0]["id"], bid)
        self.assertIn("upgrade", r["steps"][0]["label"].lower())
        self.assertEqual({k: r["stock_before"][k] - r["stock_after"][k] for k in c}, c)

    def test_check_refuses_with_the_reason(self):
        r = self.game.check_buy([{"kind": "upgrade", "id": 987654}])
        self.assertFalse(r["ok"])
        self.assertIn("no building", r["refused"])
        self.assertFalse(self.game.check_buy([{"kind": "sell", "id": 1}])["ok"])
        self.assertFalse(self.game.check_buy([])["ok"])

    def test_buy_upgrades_in_one_cycle(self):
        # buildings (not resource tiles, whose upgrades are instant and keep state 0): they go into kUpgrading
        ups = [u for u in upgradable(self.data) if not save_buy.is_resource(save_buy.bdef(u[1]))][:2]
        j = self.run_job(self.game.start_buy([{"kind": "upgrade", "id": i, "cost": c} for i, _, c in ups]))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertIn("build the new save", names)
        self.assertEqual(names[-1], "purchases in the game")
        self.assertEqual(names.count("write the save"), 1)  # one close / write / reopen for every purchase
        new = rd(self.fake.meta())
        root = save_layout.parse(new)
        by = {b["Id"]: b for b in save_layout.buildings(root)}
        for i, _, _ in ups:
            self.assertEqual(by[i]["CurState"], 2)
        self.assertEqual([s["id"] for s in j["result"]["bought"]], [i for i, _, _ in ups])
        b = os.path.join(self.cfg["backup_dir"], j["result"]["backup"])
        self.assertEqual(json.loads(rd(os.path.join(b, "buys.json")))[0]["id"], ups[0][0])

    def test_buy_with_moves_and_a_new_building(self):
        """A new building with a building moved aside for it (Buy next's moves) in the same write."""
        plan, bid, pos = self.plan, self.bid, self.pos
        root = save_layout.parse(self.data)
        old = save_layout.current_layout(root)[bid]
        # put a Gold Mine (2x2) where the moved building was, if the four cells are free after the move
        lay = save_layout.current_layout(root)
        lay[bid] = tuple(pos)
        occ = set()
        for b in save_layout.buildings(root):
            x, y, r = lay[b["Id"]]
            occ |= set(save_layout.cells_of(BUILDING_TYPE[b["Type"]], x, y, r))
        owned = save_layout.purchased_tiles(root)
        spot = next(((x, y) for x in range(40) for y in range(30)
                     if all((x + dx, y + dy) in owned and (x + dx, y + dy) not in occ for dx in (0, 1) for dy in (0, 1))
                     and (old[0], old[1]) in {(x + dx, y + dy) for dx in (0, 1) for dy in (0, 1)}), None)
        if spot is None:
            spot = next((x, y) for x in range(40) for y in range(30)
                        if all((x + dx, y + dy) in owned and (x + dx, y + dy) not in occ for dx in (0, 1) for dy in (0, 1)))
        buys = [{"kind": "build", "type": "kGoldMine", "place": [spot[0], spot[1], 0], "cost": {"kWood": 10, "kStone": 12}}]
        j = self.run_job(self.game.start_buy(buys, plan))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        new = rd(self.fake.meta())
        lay2 = save_layout.current_layout(save_layout.parse(new))
        self.assertEqual(lay2[bid], tuple(pos))
        nid = j["result"]["bought"][0]["id"]
        self.assertEqual(lay2[nid], (spot[0], spot[1], 0))

    def test_replace_a_tile_in_one_cycle(self):
        """A Buy next "replace": take a resource tile down and build another on its cells, straight to level 2."""
        root = save_layout.parse(self.data)
        have = {b["TgtBuilding"] for b in save_layout.arr(root["Blueprints"]) if b["HasBlueprint"]}
        old = next(b for b in save_layout.buildings(root) if save_buy.is_resource(save_buy.bdef(BUILDING_TYPE[b["Type"]]))
                   and b["WorkerChar"] == -1)
        t_old = BUILDING_TYPE[old["Type"]]
        t_new = next(t for t in ("kForest", "kBoulder", "kWheatField", "kDenseWheat") if t != t_old
                     and save_buy.B[t]["type_id"] in have and save_buy.B[t]["tile_size"] == save_buy.B[t_old]["tile_size"])
        x, y, r = save_layout.grid_pos(old)
        j = self.run_job(self.game.start_buy([{"kind": "dismantle", "id": old["Id"]},
                                              {"kind": "build", "type": t_new, "place": [x, y, r], "to_level": 2}]))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        lay = save_layout.current_layout(save_layout.parse(rd(self.fake.meta())))
        self.assertNotIn(old["Id"], lay)
        nid = [s for s in j["result"]["bought"] if s["kind"] == "build"][0]["id"]
        self.assertEqual(lay[nid], (x, y, r))

    def test_unaffordable_writes_nothing(self):
        set_stock(self.fake.meta(), [0, 0, 0, 0, 0])
        ups = upgradable(rd(self.fake.meta()), rich=True)
        before = rd(self.fake.meta())
        j = self.run_job(self.game.start_buy([{"kind": "upgrade", "id": ups[0][0]}]))
        self.assertEqual(j["status"], "failed")
        self.assertEqual(self.failed_at(j), "build the new save")
        self.assertIn("short of", [s for s in j["steps"] if not s["ok"]][0]["detail"])
        after = rd(self.fake.meta())
        self.assertEqual(save_layout.parse(after)["NumResources"], save_layout.parse(before)["NumResources"])
        self.assertFalse(j["result"].get("written"))
        # nothing was written, so the game was started again rather than left closed
        self.assertIn("launch", self.fake.events)
        self.assertIn("started again", [s for s in j["steps"] if not s["ok"]][-1]["detail"])

    def test_bad_requests_are_refused_before_anything_runs(self):
        for bad in (None, [], [{"kind": "steal"}], "x", [{"kind": "upgrade", "id": [1]}], [{"kind": "upgrade", "id": True}],
                    [{"kind": "build", "type": "kFarm"}], [{"kind": "land", "chunk": "2,1"}], [{"kind": "move", "id": 3}],
                    [{"kind": "upgrade", "id": 3, "cost": {"kGold": "lots"}}], [{"kind": "sell", "res": "kStone"}],
                    [{"kind": "sell", "res": 3, "qty": 5}], [{"kind": "sell", "res": "kStone", "qty": "all"}]):
            with self.assertRaises(save_layout.SaveError):
                self.game.start_buy(bad)

    def test_a_bulk_basket_passes_the_size_guard(self):
        # 5 Dec: his basket of 210 (Replace all 25 Forests with 100 Grand Trees + all 41 Boulders + 3 Grand Trees) was
        # refused at the old cap of 200; the guard is now 5,000, a bound against a malformed request only
        from helper import jobs
        many = [{"kind": "upgrade", "id": 3}] * 1000
        self.assertEqual(len(jobs.validate_buys(many)), 1000)
        with self.assertRaises(save_layout.SaveError):
            jobs.validate_buys([{"kind": "upgrade", "id": 3}] * (jobs.MAX_BUYS + 1))

    def test_check_a_market_sale(self):
        # a sale (5 Dec, "sell all Stone"): priced by save_buy on the save, refused without a built Market
        root, _ = save_buy.parse(self.data)
        market = any(BUILDING_TYPE[b["Type"]] == "kMarket" and b["CurState"] != 1 for b in save_layout.buildings(root))
        r = self.game.check_buy([{"kind": "sell", "res": "kStone", "qty": 1}])
        if market:
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["steps"][0]["kind"], "sell")
            self.assertLess(r["cost"]["kGold"], 0)
        else:
            self.assertFalse(r["ok"])
            self.assertIn("Market", r["refused"])

    def test_http_routes(self):
        from .server import make_server
        import threading
        srv = make_server(self.game, self.cfg["token"], port=0, quiet=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        bid, _, c = upgradable(self.data)[0]

        def post(path, body):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-Helper-Token": "t0k3n"},
                                         method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        st, body = post("/api/buy/check", {"buys": [{"kind": "upgrade", "id": bid}]})
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"], body)
        st, body = post("/api/buy", {"buys": [{"kind": "upgrade", "id": bid}]})
        self.assertEqual(st, 202)
        j = self.run_job(self.game.jobs[body["job"]])
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))


class StepBoughtTests(unittest.TestCase):
    """The memory check after the game loads the written save (read-only: helper/memtrace.probe)."""

    def run_step(self, info, final, gone=()):
        from . import jobs, memtrace

        class H:
            agent = True

        class G:
            host = H()

        class J:
            def __init__(self):
                self.steps, self.result = [], {}

            def ok(self, name, detail=""):
                self.steps.append((name, True, detail))

            def fail(self, name, detail):
                self.steps.append((name, False, detail))
                raise jobs.Refused(detail)
        j = J()
        orig = memtrace.probe
        memtrace.probe = lambda h: {"building_info": info}
        try:
            jobs.Game.step_bought(G(), j, {"steps": [], "final": final, "gone_ids": list(gone)})
        except jobs.Refused:
            pass
        finally:
            memtrace.probe = orig
        return j

    def test_new_scaffold_and_upgrade_found(self):
        j = self.run_step(["12,17,2,2", "70,26,0,1", "1,11,3,0"], {12: [17, 2, 2], 70: [26, 0, 1], 1: [11, 3, 0]}, [5])
        self.assertEqual(j.steps[-1][:2], ("purchases in the game", True), j.steps)
        self.assertTrue(j.result["bought_in_game"])

    def test_missing_building_fails(self):
        j = self.run_step(["1,11,2,0"], {70: [26, 0, 1]})
        self.assertEqual(j.steps[-1][:2], ("purchases in the game", False))

    def test_upgrade_not_upgrading_fails(self):
        j = self.run_step(["12,17,2,0"], {12: [17, 2, 2]})
        self.assertFalse(j.steps[-1][1])

    def test_taken_down_tile_still_there_fails(self):
        j = self.run_step(["5,40,2,0"], {}, [5])
        self.assertFalse(j.steps[-1][1])


if __name__ == "__main__":
    unittest.main()
