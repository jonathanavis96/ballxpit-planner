#!/usr/bin/env python3
"""Make purchases in a BALL x PIT save (meta1.yankai) with the game closed, writing exactly what the game writes when
the player buys the same thing (4 Dec 2026: the website's Buy / Upgrade / Buy all buttons; option 2, "the save
write with the game closed", is the route; the click is his ask to spend). notes/save-writing.md "Purchases" has the
evidence.

Usage:
    python3 tools/save_buy.py check --save IN.yankai --buy BUY.json            # validate + list, write nothing
    python3 tools/save_buy.py write --save IN.yankai --buy BUY.json --out OUT.yankai
    python3 tools/save_buy.py rows --save IN.yankai --buy-next BUYNEXT.json      # every row of Buy next, written
    python3 tools/save_buy.py selftest [--save PATH ...]                         # the proofs below, on real saves

BUY.json: a list (or {"buys": [...]}) of purchases, made in that order:
    {"kind": "upgrade", "id": 12}                          a building's next level (its id in the save)
    {"kind": "build", "type": "kGoldMine", "place": [x, y, rot]}   a new building, bottom-left tile and rotation
    {"kind": "land", "chunk": [cx, cy]}                    a plot (chunk) next to owned land
    {"kind": "dismantle", "id": 12}                        take down a resource tile (a Buy next "replace" row)
    {"kind": "sell", "res": "kStone", "qty": 434}          sell at the Market (MarketUI.SelectItem), in the game's
                                                           orders (10000, 2500, 1000, 500, 100, 25, 10, 5, 1: the
                                                           biggest first), each at the price before it
    {"kind": "move", "id": 7, "to": [x, y, rot]}           move a building (Buy next's moves and its re-laid town:
                                                           the positions and ShouldRecalculateLaunchers, as the
                                                           game's Rearrange); only the final town is checked
A build may carry "to_level" (shown level, resource tiles only: their upgrades are instant). Each may carry "cost"
({"kGold": n, ...}, what the page showed; a build with to_level: build plus its upgrades; a dismantle: minus the
refund): the write is refused when it differs from the game's own price computed here. "type" / "level" (stored) on
an upgrade or dismantle are checked against the save the same way.

What the game writes (read from its code, GameAssembly.dll via Cpp2IL, and matched on real before/after saves):
  upgrade  UpgradeBuildingUI.OnUpgradeClicked: Cost.Spend (NumResources[r] -= cost[r]; TotalResources is lifetime
           income and only rises), ResourcesSpent += cost, BaseGridMgr.UpgradeBuilding: a building -> SetState
           (kUpgrading), CurState 0 -> 2 (UpgradeLvl rises when the upgrade completes); a resource tile -> UpgradeLvl
           += 1 at once and NumResourcesUpgraded += 1, CurState stays 0. Cost: BuildingInst.GetUpgradeCost
           (tools/upgrades_available.next_cost, equal on all 25 building upgrades and 52 resource upgrades in the saves
           of 2-4 Dec).
  dismantle BaseGridMgr.DismantleHoverBuilding: Cost.Refund of GetRefundAmt (= ResourcesSpent) into NumResources
           (TotalResources unchanged), the BuildingInst removed from Buildings (List.Remove). A workstation also loses
           its worker and a house locks its character: refused here (resource tiles only).
  build    BaseGridMgr.BuildBuilding: Cost.Spend; ShouldRecalculateLaunchers = true; new BuildingInst(type, x, y) added
           at the END of Buildings with
           Id = NumBuildingsBuilt, then NumBuildingsBuilt += 1; Rotation; ResourcesSpent = a copy of the build cost;
           UpgradePts 0, UpgradeLvl 0, HeldResources 0s, WorkerChar -1, LauncherAimDir (0, 0), LauncherHitBuildings
           null, CurTaskSecs 0; CurState 1 (scaffold), except resources and roads (CurState 0 and
           NumResourcesConstructed += 1). Refused here: roads (the game also changes the tile under them) and a house
           with no scaffold bounces (finished at once: a character unlock).
  land     BaseGridMgr.ConfirmExpansion: SaveMgr.SpendGold((purchased chunks + 1) x 100), BaseChunks[x][y].IsPurchased.
  sell     MarketUI.SelectItem (5 Dec: "sell all Stone"), per order of qty units, when NumResources[r] >= qty:
           SaveMgr.SpendResources(r, qty) (NumResources[r] -= qty); price = BuildingUtl.GetSellCost(r) (round((MarketLvl
           x 0.05 + 0.1) x SellCosts[r]) less 1% per log1.1 of MarketResources[r], at least 1: economy.market_price,
           MarketLvl = the Market's UpgradeLvl); SaveMgr.AddMetaGold(price x qty) (NumResources[gold] and
           TotalResources[gold] += it); MetaSaveData.MarketResources[r] += qty. Needs a built Market (not a scaffold).
The Odin file numbers its reference nodes 0..N-1 in file order and the game's saves hold no internal references, so a
new building is its node block (a copy of one of the save's own buildings, values replaced) put before the Buildings
array's end, the array's declared length raised, and every later node's id moved up: the result is numbered 0..N-1
again, as the game's own next save would be.

Every write is verified before it is returned: the output re-read with the plain reader must equal the input's tree with
exactly the purchases applied (computed separately, on the parsed tree), every id must run 0..N-1, every byte outside
the written values, ids and the inserted blocks must be the input's, the decoded town must hold the new buildings where
asked with no overlap and every cell on owned land, and no resource may go below zero.
"""
import argparse
import copy
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import odin  # noqa: E402
import save_layout as sl  # noqa: E402
from enums import BUILDING_TYPE, RESOURCES  # noqa: E402
from upgrades_available import can_upgrade, next_cost  # noqa: E402
from economy import MARKET_SELLABLE, market_price  # noqa: E402

B = sl.B
SaveError = sl.SaveError
MARKET_ORDERS = [10000, 2500, 1000, 500, 100, 25, 10, 5, 1]  # MarketUI's order sizes (1, 5, 10, 25, 100; x100 with Shift)
RES5 = list(RESOURCES[:5])  # the save's resource arrays: kGold, kWheat, kWood, kStone, kGem
NODES_PER_BUILDING = 5  # BuildingInst, ResourcesSpent (Cost), its Num (Int32[]), HeldResources (Cost), its Num

# Every save field a purchase may change (the maintainer 2026-12-04 06:4x: "it will upgrade and build what's recommended
# based off of their resources"; director's decision 4 Dec: the save write with the game closed). AGENTS.md
# ("Game files") names the same fields.
AUTHORIZED_FIELDS = {
    "NumResources": "lowered by exactly the purchases' costs",
    "Buildings[].ResourcesSpent": "an upgrade adds its cost, as the game does",
    "Buildings[].CurState": "a building's upgrade: kNormal -> kUpgrading",
    "Buildings (new entries)": "a new building appended with the game's own fields",
    "NumBuildingsBuilt": "+1 per new building (its Id)",
    "NumResourcesConstructed": "+1 per new resource tile",
    "NumResourcesUpgraded": "+1 per resource tile level bought",
    "Buildings[].UpgradeLvl": "a resource tile's upgrade (instant in the game)",
    "Buildings (removed entries)": "a resource tile taken down (refund = its ResourcesSpent)",
    "BaseChunks[][].IsPurchased": "a bought plot",
    "ShouldRecalculateLaunchers": "true after a new building or a move, as BuildBuilding and Rearrange set it",
    "TotalResources": "a Market sale adds its gold (AddMetaGold counts it as income, as the game does)",
    "MarketResources": "a Market sale adds the units sold (they set the next sale's price, as the game does)",
    "$id": "reference ids renumbered 0..N-1 in file order after buildings are added or removed, as the game saves",
}


def f32(v):
    return struct.unpack("<f", struct.pack("<f", v))[0]


# ------------------------------------------------------------------------------------------------ reading with offsets
class SpanReader(sl.OffsetReader):
    """save_layout.OffsetReader that also records each reference node's byte span ("$span": (start, end)) and the
    offset of its id ("$idoff"), every id offset in file order (self.ids: [(offset, id)]), a primitive array's raw
    bytes ("$poff": (offset, count, size)), an inner array's declared length and end ("$alen", "$aend"), and whether a
    type name was defined (self.type_names: offsets of TypeName entries)."""

    def __init__(self, data, types=None):
        super().__init__(data)
        self.ids = []
        self.type_names = []
        self.type_defs = []  # (start, end, type id) of each TypeName entry
        self.type_uses = []  # (start, type id) of each TypeID entry (5 bytes)
        if types:
            self.types = dict(types)

    def type_entry(self):
        start, t = self.p, self.d[self.p]
        out = super().type_entry()
        if t == 47:  # TypeName: id and name defined here, at the type's first use
            self.type_names.append(start)
            self.type_defs.append((start, self.p, struct.unpack_from("<i", self.d, start + 1)[0]))
        elif t == 48:  # TypeID: a type defined earlier
            self.type_uses.append((start, struct.unpack_from("<i", self.d, start + 1)[0]))
        return out

    def read_value(self, t):
        start = self.p - 1
        if t in (1, 2):
            name = self.string() if t == 1 else None
            typ = self.type_entry()
            idoff = self.p
            node = {"$type": typ, "$id": self.unpack("<i")}
            self.ids.append((idoff, node["$id"]))
            self.read_node_body(node)
            node["$span"] = (start, self.p)
            node["$idoff"] = idoff
            return name, node
        if t == 6:
            alen = self.p
            name, val = super().read_value(t)
            self._last_arr = (alen, self.p - 1)
            return name, val
        return super().read_value(t)

    def read_node_body(self, node):
        while True:
            t = self.u8()
            if t == 5:
                return
            if t == 49:
                raise ValueError("EndOfStream inside node")
            name, val = self.read_value(t)
            if t in sl.SCALAR_SIZE and name is not None:
                node.setdefault("$off", {})[name] = (self.p - sl.SCALAR_SIZE[t], t)
            if t <= 44 and t % 2 == 0 and (t - 1) in sl.SCALAR_SIZE and name is None:
                node.setdefault("$ioff", {})[len(node.get("$items", []))] = (self.p - sl.SCALAR_SIZE[t - 1], t)
            if isinstance(val, tuple) and val and val[0] == "$prim":
                node["$array"] = self.decode_prim(node.get("$type"), val)
                node["$poff"] = self._last_prim
            elif t == 6:
                node["$array"] = val
                node["$alen"], node["$aend"] = self._last_arr
                if self._elem_off:
                    node["$eoff"] = self._elem_off
            elif name is None:
                node.setdefault("$items", []).append(val)
            else:
                node[name] = val


def parse(data):
    r = SpanReader(data)
    root = r.read_root()
    return root, r


def plain(node):
    """The plain reader's tree (odin.OdinReader) of a SpanReader tree: bookkeeping keys dropped."""
    if isinstance(node, dict):
        return {k: plain(v) for k, v in node.items()
                if k not in ("$off", "$ioff", "$eoff", "$span", "$idoff", "$poff", "$alen", "$aend")}
    if isinstance(node, list):
        return [plain(v) for v in node]
    return node


# ------------------------------------------------------------------------------------------------ the game's rules
def bdef(btype):
    d = B.get(btype)
    if d is None:
        raise SaveError(f"unknown building type {btype!r}")
    return d


def cost_of(c):
    """{res: n} with zeros dropped, ints."""
    return {k: int(v) for k, v in (c or {}).items() if v}


def res_list(c):
    return [int(c.get(k, 0)) for k in RES5]


def is_resource(d):
    return "IsResource" in ((d.get("native") or {}).get("flags") or [])


def is_road(btype):
    return btype == "kStoneRoad"


def housing_instant(d):
    return bool(d.get("houses_char") or (d.get("native") or {}).get("GetHousingChar")) and \
        int(d.get("num_scaffold_bounces") or 0) <= 0


def purchased_count(root):
    return sum(1 for row in sl.arr(root["BaseChunks"]) for c in sl.arr(row) if c["IsPurchased"])


def chunk_at(root, cx, cy):
    for row in sl.arr(root["BaseChunks"]):
        for c in sl.arr(row):
            if c["X"] == cx and c["Y"] == cy:
                return c
    return None


def plan(root, buys):
    """Check the purchases in order against the save and the game's rules; return the steps with their costs (a
    dismantle's cost is the refund, negative). Raises SaveError with the first reason one cannot be made."""
    if not isinstance(buys, list) or not buys:
        raise SaveError("nothing to buy")
    stock = list(sl.arr(root["NumResources"]))[:5]
    blds = {b["Id"]: b for b in sl.buildings(root)}
    # each building as the purchases leave it: type, stored level, state, ResourcesSpent (5 numbers), new or not
    cur = {i: {"type": BUILDING_TYPE[b["Type"]], "lvl": b["UpgradeLvl"], "state": b["CurState"],
               "spent": list(b["ResourcesSpent"]["Num"]["$array"]), "new": False, "worker": b["WorkerChar"]}
           for i, b in blds.items()}
    next_id = root["NumBuildingsBuilt"]
    owned_chunks = purchased_count(root)
    bought_chunks = set()
    counts = {}
    for c in cur.values():
        counts[c["type"]] = counts.get(c["type"], 0) + 1
    blueprints = {x["TgtBuilding"]: x["HasBlueprint"] for x in sl.arr(root["Blueprints"])}
    layout = sl.current_layout(root)
    sold = list(sl.arr(root["MarketResources"]))[:5] if "MarketResources" in root else None
    new_ids = set()
    moved_ids = set()
    steps = []

    def upgrade_step(n, bid, it):
        c = cur[bid]
        t = c["type"]
        d = bdef(t)
        if c["state"] != 0:
            raise SaveError(f"purchase {n}: building {bid} ({t}) is "
                            f"{'under construction' if c['state'] == 1 else 'upgrading'}")
        if it is not None and it.get("level") not in (None, c["lvl"]):
            raise SaveError(f"purchase {n}: building {bid} is at stored level {c['lvl']}, not {it['level']}")
        if can_upgrade(d, c["lvl"]) is not True:
            raise SaveError(f"purchase {n}: building {bid} ({t}) cannot be upgraded from level {c['lvl'] + 1}")
        cost = cost_of(next_cost(d, c["lvl"]))
        res = is_resource(d)
        st = {"kind": "upgrade", "id": bid, "type": t, "level": c["lvl"], "cost": cost, "resource": res,
              "new": c["new"]}
        c["spent"] = [v + w for v, w in zip(c["spent"], res_list(cost))]
        if res:  # BaseGridMgr.UpgradeBuilding: a resource tile goes up a level at once (NumResourcesUpgraded += 1)
            c["lvl"] += 1
        else:  # SetState(kUpgrading): the level comes when the build points do
            c["state"] = 2
        return st

    for n, it in enumerate(buys, 1):
        if not isinstance(it, dict):
            raise SaveError(f"purchase {n}: not an object")
        kind = it.get("kind")
        group = []
        if kind == "upgrade":
            bid = it.get("id")
            if bid not in cur:
                raise SaveError(f"purchase {n}: no building {bid!r} in the save")
            if it.get("type") not in (None, cur[bid]["type"]):
                raise SaveError(f"purchase {n}: building {bid} is a {cur[bid]['type']}, not a {it['type']}")
            group.append(upgrade_step(n, bid, it))
        elif kind == "dismantle":
            bid = it.get("id")
            if bid not in cur:
                raise SaveError(f"purchase {n}: no building {bid!r} to take down")
            c = cur[bid]
            t = c["type"]
            if it.get("type") not in (None, t):
                raise SaveError(f"purchase {n}: building {bid} is a {t}, not a {it['type']}")
            if not is_resource(bdef(t)):
                raise SaveError(f"purchase {n}: only resource tiles are taken down this way ({t} is not one)")
            if c["worker"] not in (-1, None):
                raise SaveError(f"purchase {n}: building {bid} has a worker")
            refund = dict(zip(RES5, c["spent"]))
            group.append({"kind": "dismantle", "id": bid, "type": t, "level": c["lvl"],
                          "cost": {k: -v for k, v in refund.items() if v}, "new": c["new"]})
            del cur[bid]
            layout.pop(bid, None)
            counts[t] -= 1
            new_ids.discard(bid)
        elif kind == "build":
            t = it.get("type")
            d = bdef(t)
            place = it.get("place")
            if not (isinstance(place, (list, tuple)) and len(place) == 3 and all(isinstance(v, int) for v in place)):
                raise SaveError(f"purchase {n}: build needs place [x, y, rot] integers, got {place!r}")
            x, y, rot = place
            if not 0 <= rot <= 3:
                raise SaveError(f"purchase {n}: rotation {rot} is not 0..3")
            if is_road(t):
                raise SaveError(f"purchase {n}: roads are not bought this way (the game also changes the tile)")
            if housing_instant(d):
                raise SaveError(f"purchase {n}: {t} is finished at once with a character unlock; buy it in the game")
            if not blueprints.get(d["type_id"]):
                raise SaveError(f"purchase {n}: no blueprint for {t} yet")
            cap = (d.get("native") or {}).get("MaxBuildingInst")
            if cap is not None and counts.get(t, 0) >= cap:
                raise SaveError(f"purchase {n}: the town already has {counts.get(t, 0)} {t} (the most allowed: {cap})")
            if d.get("tile_size") is None:
                raise SaveError(f"purchase {n}: {t} has no footprint in data/buildings.json")
            to = it.get("to_level", 1)
            if not isinstance(to, int) or to < 1 or (to > 1 and not is_resource(d)):
                raise SaveError(f"purchase {n}: to_level {to!r}: only a resource tile is built straight to a higher "
                                "level (its upgrades are instant)")
            cost = cost_of(d.get("build_cost"))
            res = is_resource(d)
            group.append({"kind": "build", "type": t, "place": [x, y, rot], "id": next_id, "cost": cost,
                          "state": 0 if res else 1, "resource": res})
            cur[next_id] = {"type": t, "lvl": 0, "state": 0 if res else 1, "spent": res_list(cost), "new": True,
                            "worker": -1}
            layout[next_id] = (x, y, rot)
            new_ids.add(next_id)
            counts[t] = counts.get(t, 0) + 1
            nid = next_id
            next_id += 1
            for _ in range(to - 1):
                group.append(upgrade_step(n, nid, None))
        elif kind == "move":
            bid = it.get("id")
            to = it.get("to")
            if bid not in cur or cur[bid]["new"]:
                raise SaveError(f"purchase {n}: no building {bid!r} to move")
            if not (isinstance(to, (list, tuple)) and len(to) == 3 and all(isinstance(v, int) for v in to)
                    and 0 <= to[2] <= 3):
                raise SaveError(f"purchase {n}: move needs to [x, y, rot] integers, got {to!r}")
            layout[bid] = tuple(to)
            moved_ids.add(bid)
            group.append({"kind": "move", "id": bid, "type": cur[bid]["type"], "to": list(to), "cost": {}})
        elif kind == "sell":
            r, qty = it.get("res"), it.get("qty")
            if r not in MARKET_SELLABLE:
                raise SaveError(f"purchase {n}: the Market sells {', '.join(MARKET_SELLABLE)}, not {r!r}")
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 1:
                raise SaveError(f"purchase {n}: qty must be a whole number of at least 1")
            mk = [c for c in cur.values() if c["type"] == "kMarket" and c["state"] != 1 and not c["new"]]
            if not mk:
                raise SaveError(f"purchase {n}: no built Market to sell at")
            if sold is None:
                raise SaveError("the save has no MarketResources")
            lvl, ri = max(c["lvl"] for c in mk), RES5.index(r)
            left, gold, orders = qty, 0, []
            for q in MARKET_ORDERS:
                while left >= q:
                    p = market_price(r, lvl + 1, sold[ri])  # the price before the order (SelectItem)
                    gold += p * q
                    sold[ri] += q
                    left -= q
                    orders.append([q, p])
            group.append({"kind": "sell", "res": r, "qty": qty, "orders": orders, "gold": gold, "lvl": lvl,
                          "cost": {r: qty, "kGold": -gold}})
        elif kind == "land":
            ch = it.get("chunk")
            if not (isinstance(ch, (list, tuple)) and len(ch) == 2 and all(isinstance(v, int) for v in ch)):
                raise SaveError(f"purchase {n}: land needs chunk [cx, cy] integers, got {ch!r}")
            cx, cy = ch
            c0 = chunk_at(root, cx, cy)
            if c0 is None:
                raise SaveError(f"purchase {n}: no chunk {cx},{cy}")
            if c0["IsPurchased"] or (cx, cy) in bought_chunks:
                raise SaveError(f"purchase {n}: chunk {cx},{cy} is already owned")
            nb = [(cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)]
            if not any((q in bought_chunks) or ((cc := chunk_at(root, *q)) is not None and cc["IsPurchased"]) for q in nb):
                raise SaveError(f"purchase {n}: chunk {cx},{cy} is not next to owned land")
            group.append({"kind": "land", "chunk": [cx, cy], "cost": {"kGold": (owned_chunks + 1) * 100}})
            owned_chunks += 1
            bought_chunks.add((cx, cy))
        else:
            raise SaveError(f"purchase {n}: kind {kind!r} is not bought this way (upgrade, build, land, dismantle, move or sell)")
        if "cost" in it:
            got = {}
            for st in group:
                for k, v in st["cost"].items():
                    got[k] = got.get(k, 0) + v
            if cost_of(it["cost"]) != cost_of(got):
                raise SaveError(f"purchase {n}: the page's price {cost_of(it['cost'])} is not the game's {cost_of(got)}")
        for st in group:
            need = res_list(st["cost"])
            short = {RES5[i]: need[i] - stock[i] for i in range(5) if need[i] > stock[i]}
            if short:
                raise SaveError(f"purchase {n} ({describe(st)}): short of "
                                + ", ".join(f"{v} {k[1:].lower()}" for k, v in short.items()))
            stock = [stock[i] - need[i] for i in range(5)]
            st["stock_after"] = dict(zip(RES5, stock))
            st["item"] = n
            steps.append(st)
    # the town as the purchases leave it: every new or moved building on the grid and on owned land (with the plots
    # bought here), and no two buildings on one cell
    if new_ids or moved_ids:
        owned = sl.purchased_tiles(root) | {(cx * sl.CHUNK_W + i, cy * sl.CHUNK_H + j) for cx, cy in bought_chunks
                                            for i in range(sl.CHUNK_W) for j in range(sl.CHUNK_H)}
        occ = {}
        for bid, (x, y, rot) in layout.items():
            t = cur[bid]["type"]
            for cell in sl.cells_of(t, x, y, rot):
                what = "new" if bid in new_ids else "moved" if bid in moved_ids else None
                if what:
                    if not (0 <= cell[0] < sl.GRID_W and 0 <= cell[1] < sl.GRID_H):
                        raise SaveError(f"{what} {t} {bid} at {x},{y} r{rot}: cell {cell} is off the grid")
                    if cell not in owned:
                        raise SaveError(f"{what} {t} {bid} at {x},{y} r{rot}: cell {cell} is not on owned land")
                if cell in occ:
                    a, b2 = (bid, occ[cell]) if what else (occ[cell], bid)
                    raise SaveError(f"{'new' if a in new_ids else 'moved' if a in moved_ids else ''} {cur[a]['type']} {a} "
                                    f"overlaps building {b2} at {cell}".strip())
                occ[cell] = bid
    for bid in moved_ids:
        if bid in cur:
            cur[bid]["pos"] = layout[bid]
    return steps, cur


def describe(step):
    name = B.get(step.get("type"), {}).get("name", step.get("type"))
    if step["kind"] == "upgrade":
        return f"upgrade {'the new ' if step.get('new') else ''}{name} {step['id']} to level {step['level'] + 2}"
    if step["kind"] == "build":
        return f"build {name} at {step['place'][0]},{step['place'][1]}"
    if step["kind"] == "move":
        return f"move {name} {step['id']} to {step['to'][0]},{step['to'][1]}"
    if step["kind"] == "dismantle":
        return f"take down {name} {step['id']} (level {step['level'] + 1})"
    if step["kind"] == "sell":
        return (f"sell {step['qty']} {step['res'][1:].lower()} at the Market for {step['gold']} gold"
                f" ({', '.join(f'{q} at {p}' for q, p in step['orders'])})")
    return f"buy the plot {step['chunk'][0]},{step['chunk'][1]}"


def total_cost(steps):
    out = {}
    for s in steps:
        for k, v in s["cost"].items():
            out[k] = out.get(k, 0) + v
    return {k: v for k, v in out.items() if v}


def moved(steps, cur):
    """Whether the game would set ShouldRecalculateLaunchers (the Gatherer's Huts find their targets again at load): its
    Rearrange does when a building moves (BaseGridMgr.ClickRearrange), and BaseGridMgr.BuildBuilding does after every
    new building (`mov byte ptr [MetaSaveData+0C4h], 1` at its end). Take-downs, upgrades and plots do not."""
    return [s["id"] for s in steps if s["kind"] in ("move", "build") and s["id"] in cur]


def counters(steps):
    """The MetaSaveData counters the purchases raise, as the game raises them."""
    return {"NumBuildingsBuilt": sum(1 for s in steps if s["kind"] == "build"),
            "NumResourcesConstructed": sum(1 for s in steps if s["kind"] == "build" and s["resource"]),
            "NumResourcesUpgraded": sum(1 for s in steps if s["kind"] == "upgrade" and s["resource"])}


# ------------------------------------------------------------------------------------------------ the expected tree
def renumber(tree):
    """Reference ids 0..N-1 in file order (the plain reader's dicts keep the file's order)."""
    n = [0]

    def walk(x):
        if isinstance(x, dict):
            if "$id" in x:
                x["$id"] = n[0]
                n[0] += 1
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(tree)
    return tree


def new_building_tree(tmpl, t, place, bid, c):
    """The plain tree of a new BuildingInst as the game makes it (template: a plain tree of one of the save's own;
    c: the building as the purchases leave it). Ids are set by renumber()."""
    x, y, rot = place
    wx, wy = sl.world_pos(t, x, y, rot)
    b = copy.deepcopy(tmpl)
    b["Id"] = bid
    b["Type"] = B[t]["type_id"]
    b["X"], b["Y"], b["Rotation"] = wx, wy, rot
    b["UpgradePts"] = 0
    b["UpgradeLvl"] = c["lvl"]
    b["ResourcesSpent"]["Num"]["$array"] = list(c["spent"])
    b["CurState"] = c["state"]
    b["HeldResources"]["Num"]["$array"] = [0] * 5
    b["WorkerChar"] = -1
    b["LauncherAimDir"]["$items"] = [0.0, 0.0]
    b["LauncherHitBuildings"] = None
    b["CurTaskSecs"] = 0
    return b


def expected_tree(old_plain, steps, cur, tmpl_plain):
    """The input's plain tree with the purchases applied, the way the game would hold and save them."""
    a = copy.deepcopy(old_plain)
    stock = a["NumResources"]["$array"]
    for s in steps:
        for i, v in enumerate(res_list(s["cost"])):
            stock[i] -= v
    for s in steps:
        if s["kind"] == "sell":  # AddMetaGold counts the gold as income; the units sold set the next price
            a["TotalResources"]["$array"][0] += s["gold"]
            a["MarketResources"]["$array"][RES5.index(s["res"])] += s["qty"]
    lst = a["Buildings"]["$array"]
    gone = {s["id"] for s in steps if s["kind"] == "dismantle"}
    keep = []
    for b in lst:
        if b["Id"] in gone:
            continue
        c = cur[b["Id"]]
        b["ResourcesSpent"]["Num"]["$array"] = list(c["spent"])
        b["CurState"] = c["state"]
        b["UpgradeLvl"] = c["lvl"]
        if "pos" in c:
            t = BUILDING_TYPE[b["Type"]]
            b["X"], b["Y"] = sl.world_pos(t, *c["pos"])
            b["Rotation"] = c["pos"][2]
        keep.append(b)
    for s in steps:
        if s["kind"] == "build" and s["id"] in cur:
            keep.append(new_building_tree(tmpl_plain, s["type"], s["place"], s["id"], cur[s["id"]]))
    a["Buildings"]["$array"] = keep
    for k, v in counters(steps).items():
        a[k] += v
    if moved(steps, cur):
        a["ShouldRecalculateLaunchers"] = True
    for s in steps:
        if s["kind"] == "land":
            for row in a["BaseChunks"]["$array"]:
                for c in row["$array"]:
                    if [c["X"], c["Y"]] == s["chunk"]:
                        c["IsPurchased"] = True
    return renumber(a)


# ------------------------------------------------------------------------------------------------ writing
def pick_template(root):
    """A building of the save to copy as a new one's node block: not the first (that one defines the type names), with
    no LauncherHitBuildings list, and its ResourcesSpent / HeldResources holding 5 numbers each."""
    for b in sl.buildings(root)[1:]:
        if (b.get("LauncherHitBuildings") is None and len(b["ResourcesSpent"]["Num"]["$array"]) == 5
                and len(b["HeldResources"]["Num"]["$array"]) == 5 and "$ioff" in b["LauncherAimDir"]):
            return b
    raise SaveError("no building in the save to copy a new one from")


def put(buf, off_entry, fmt_by_entry, val):
    p, entry = off_entry
    fmt = fmt_by_entry.get(entry)
    if fmt is None:
        raise SaveError(f"unexpected entry type {entry} at {p}")
    struct.pack_into(fmt, buf, p, val)
    return p, struct.calcsize(fmt)


INT_FMT = {23: "<i", 29: "<Q", 27: "<q", 25: "<I"}
FLOAT_FMT = {31: "<f"}


def put_prim(buf, node, values, patched):
    p, n, size = node["$poff"]
    if n != len(values) or size != 4:
        raise SaveError(f"array of {n} x {size} bytes, expected {len(values)} x 4")
    struct.pack_into("<" + "i" * n, buf, p, *values)
    patched.append((p, 4 * n))


def building_block(data, reader, tmpl, t, place, bid, c):
    """The bytes of a new building: the template's node block with its values replaced (ids: renumbered later)."""
    s0, e0 = tmpl["$span"]
    blk = bytearray(data[s0:e0])
    r = SpanReader(bytes(blk), reader.types)
    e = r.u8()
    if e != 2:
        raise SaveError(f"template building starts with entry {e}, expected an unnamed reference node")
    _, b = r.read_value(e)
    if r.type_names:
        raise SaveError("template building defines a type name; another one is needed")
    if r.p != len(blk) or len(r.ids) != NODES_PER_BUILDING:
        raise SaveError("template building block did not parse as one building of 5 nodes")
    o = b["$off"]
    x, y, rot = place
    wx, wy = sl.world_pos(t, x, y, rot)
    for key, val in (("Id", bid), ("Type", B[t]["type_id"]), ("Rotation", rot), ("UpgradePts", 0),
                     ("UpgradeLvl", c["lvl"]), ("CurState", c["state"]), ("WorkerChar", -1), ("CurTaskSecs", 0)):
        put(blk, o[key], INT_FMT, val)
    put(blk, o["X"], FLOAT_FMT, wx)
    put(blk, o["Y"], FLOAT_FMT, wy)
    junk = []
    put_prim(blk, b["ResourcesSpent"]["Num"], list(c["spent"]), junk)
    put_prim(blk, b["HeldResources"]["Num"], [0] * 5, junk)
    for i in (0, 1):
        put(blk, b["LauncherAimDir"]["$ioff"][i], {32: "<f"}, 0.0)
    return bytes(blk)


def build(data, buys):
    """Return (new_bytes, report). Raises SaveError when a purchase cannot be made or the result fails verification."""
    root, reader = parse(data)
    steps, cur = plan(root, buys)
    out = bytearray(data)
    patched = []
    lst = root["Buildings"]
    gone = {s["id"] for s in steps if s["kind"] == "dismantle"}
    # 1. values in place: existing buildings as the purchases leave them, plots, stock, counters, the list's length
    for b in sl.buildings(root):
        if b["Id"] in gone or b["Id"] not in cur:
            continue
        c = cur[b["Id"]]
        if c["spent"] != list(b["ResourcesSpent"]["Num"]["$array"]):
            put_prim(out, b["ResourcesSpent"]["Num"], list(c["spent"]), patched)
        if c["state"] != b["CurState"]:
            patched.append(put(out, b["$off"]["CurState"], INT_FMT, c["state"]))
        if c["lvl"] != b["UpgradeLvl"]:
            patched.append(put(out, b["$off"]["UpgradeLvl"], INT_FMT, c["lvl"]))
        if "pos" in c:
            wx, wy = sl.world_pos(c["type"], *c["pos"])
            patched.append(put(out, b["$off"]["X"], FLOAT_FMT, wx))
            patched.append(put(out, b["$off"]["Y"], FLOAT_FMT, wy))
            patched.append(put(out, b["$off"]["Rotation"], INT_FMT, c["pos"][2]))
    if moved(steps, cur):
        p, entry = root["$off"]["ShouldRecalculateLaunchers"]
        if entry != 43:
            raise SaveError("ShouldRecalculateLaunchers is not a boolean entry")
        out[p] = 1
        patched.append((p, 1))
    for s in steps:
        if s["kind"] == "land":
            ch = chunk_at(root, *s["chunk"])
            p, entry = ch["$off"]["IsPurchased"]
            if entry != 43:
                raise SaveError("IsPurchased is not a boolean entry")
            out[p] = 1
            patched.append((p, 1))
    stock = list(root["NumResources"]["$array"])
    for s in steps:
        stock[:5] = [v - c for v, c in zip(stock[:5], res_list(s["cost"]))]
    if any(v < 0 for v in stock[:5]):
        raise SaveError("a resource would go below zero")
    put_prim(out, root["NumResources"], stock, patched)
    sells = [s for s in steps if s["kind"] == "sell"]
    if sells:
        total = list(root["TotalResources"]["$array"])
        market = list(root["MarketResources"]["$array"])
        for s in sells:
            total[0] += s["gold"]
            market[RES5.index(s["res"])] += s["qty"]
        if max(total[0], *market) > 2**31 - 1:
            raise SaveError("a sale would overflow the save's whole numbers")
        put_prim(out, root["TotalResources"], total, patched)
        put_prim(out, root["MarketResources"], market, patched)
    for k, v in counters(steps).items():
        if v:
            patched.append(put(out, root["$off"][k], INT_FMT, root[k] + v))
    builds = [s for s in steps if s["kind"] == "build" and s["id"] in cur]
    n_old = struct.unpack_from("<q", data, lst["$alen"])[0]
    if n_old != len(lst["$array"]):
        raise SaveError("the Buildings array's declared length is not its count")
    if builds or gone:
        struct.pack_into("<q", out, lst["$alen"], n_old - len(gone) + len(builds))
        patched.append((lst["$alen"], 8))
    # 2. new buildings' blocks, copied from one of the save's own buildings
    tmpl = pick_template(root) if builds else None
    inserted = b"".join(building_block(data, reader, tmpl, s["type"], s["place"], s["id"], cur[s["id"]])
                        for s in builds)
    # 3. splice: taken-down buildings out, new ones in before the array's end. A type name defined inside a building
    #    taken down (Odin writes it at the type's first use: the list's first building) moves to the type's next use.
    cuts = sorted(b["$span"] for b in sl.buildings(root) if b["Id"] in gone)
    at = lst["$aend"]
    edits = [(s0, e0, b"") for s0, e0 in cuts]
    for ds, de, tid in reader.type_defs:
        if not any(s0 <= ds < e0 for s0, e0 in cuts):
            continue
        use = next((u for u, i in reader.type_uses if i == tid and u >= ds
                    and not any(s0 <= u < e0 for s0, e0 in cuts)), None)
        if use is None:
            continue  # the type is not used again: its name goes with the building
        edits.append((use, use + 5, bytes(data[ds:de])))
    edits.append((at, at, inserted))
    edits.sort(key=lambda e: (e[0], e[1]))
    pieces, last = [], 0
    for s0, e0, rep_ in edits:
        if s0 < last:
            raise SaveError("overlapping edits")
        pieces.append(bytes(out[last:s0]))
        pieces.append(rep_)
        last = e0
    pieces.append(bytes(out[last:]))
    new = bytearray(b"".join(pieces))
    # 4. reference ids 0..N-1 in file order, as the game numbers them when it saves
    _, r2 = parse(bytes(new))
    for k, (off, _) in enumerate(r2.ids):
        struct.pack_into("<i", new, off, k)
    new = bytes(new)
    tmpl_plain = plain(tmpl) if builds else None
    verify(data, new, reader, steps, cur, patched, edits, tmpl_plain)
    return new, {"steps": steps, "cost": total_cost(steps),
                 "stock_before": dict(zip(RES5, list(root["NumResources"]["$array"])[:5])),
                 "stock_after": dict(zip(RES5, stock[:5])),
                 "new_ids": [s["id"] for s in builds], "gone_ids": sorted(gone), "inserted_bytes": len(inserted),
                 # every building the purchases touched, as the game must hold it after loading: [type id, lvl, state]
                 "final": {i: [B[cur[i]["type"]]["type_id"], cur[i]["lvl"], cur[i]["state"]]
                           for i in sorted({s["id"] for s in steps if s["kind"] in ("upgrade", "build")} - gone)}}


def verify(old, new, reader, steps, cur, patched, edits, tmpl_plain):
    """Independent checks of the output (see the module docstring). edits: the spliced ranges (start, end, bytes)."""
    allowed = set()
    for p, n in patched:
        allowed.update(range(p, p + n))
    for off, _ in reader.ids:
        allowed.update(range(off, off + 4))
    if len(new) != len(old) + sum(len(r) - (e - s) for s, e, r in edits):
        raise SaveError("output size is not the input's with the buildings taken down and added")
    # every byte of the input outside the written values, the ids and the spliced ranges is in the output, in order
    stray, shift, p = [], 0, 0
    for s0, e0, r in edits + [(len(old), len(old), b"")]:
        while p < s0:
            if p not in allowed and old[p] != new[p + shift]:
                stray.append(p)
                break
            p += 1
        if stray:
            break
        if r and e0 - s0 == 5 and new[s0 + shift:s0 + shift + len(r)] != r:  # a type name moved to its next use
            raise SaveError("a moved type name is not the one taken out")
        shift += len(r) - (e0 - s0)
        p = max(p, e0)
    if stray:
        raise SaveError(f"bytes changed outside the written values, first at {stray[0]}")
    try:
        a = odin.OdinReader(old).read_root()
        b = odin.OdinReader(new).read_root()
    except Exception as e:
        raise SaveError(f"output does not parse: {e}")
    want = expected_tree(a, steps, cur, tmpl_plain)
    bad = sl.tree_diff(want, b)
    if bad:
        raise SaveError(f"the output is not the input with exactly these purchases: {bad[:5]}")
    ids = []

    def walk(n):
        if isinstance(n, dict):
            if "$id" in n:
                ids.append(n["$id"])
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(b)
    if ids != list(range(len(ids))):
        raise SaveError("reference ids do not run 0..N-1 in file order")
    if any(v < 0 for v in sl.arr(b["NumResources"])[:5]):
        raise SaveError("a resource is below zero")
    got = {x["Id"]: sl.grid_pos(x) for x in sl.arr(b["Buildings"])}
    for s in steps:
        if s["kind"] == "build" and s["id"] in cur and list(got.get(s["id"], ())) != s["place"]:
            raise SaveError(f"new building {s['id']} reads back at {got.get(s['id'])}, not {s['place']}")
    if len(got) != len(sl.arr(b["Buildings"])):
        raise SaveError("two buildings share an Id")
    sl.check_layout(b, got)


# ------------------------------------------------------------------------------------------------ self test
def row_items(row):
    """A Buy next row (engine-rs buynext.rs BuyRow, as JSON) as purchases, or None when it is not bought this way (a
    character level, a take-down of a building that is not a resource tile, a rough row). Its moves come first (they
    are measured on the town with its take-downs done: only the final town is checked)."""
    if row.get("rough"):
        return None
    k, key = row.get("kind"), row.get("key", "")
    mv = [{"kind": "move", "id": m["id"], "to": list(m["to"])} for m in (row.get("moves") or [])]
    if k == "replace":  # "replace:<old>:<lvl>:<new>:<lvl>" or "swap:<harvester>:<old>:<lvl>:<new>:<lvl>"
        parts = key.split(":")
        new_t, lvl = parts[-2], int(parts[-1])
        builds = [] if new_t == "none" else [{"kind": "build", "type": new_t, "place": list(p[1:4]), "to_level": lvl}
                                             for p in row.get("places") or []]
        return [{"kind": "dismantle", "id": i} for i in row.get("dismantles") or []] + mv + builds
    if k == "upgrade" and key.startswith("upgrade:"):
        return [{"kind": "upgrade", "id": row["id"]}]
    if k == "upgrade" and key.startswith("upgrade-all:"):  # every one of a type and level: each upgraded in turn
        return [{"kind": "upgrade", "id": i} for i in row.get("ids") or []] or None
    if k == "upgrade" and key.startswith("upgrade-these:"):  # these tiles, all of them
        return [{"kind": "upgrade", "id": i} for i in row.get("upgraded") or []] or None
    if k == "upgrade" and row.get("ids"):
        return [{"kind": "upgrade", "id": row["ids"][0]}]
    if k == "stack":  # "Buy N" of one resource tile kind: the first `count` of its spots
        n = row.get("count") or 0
        spots = (row.get("places") or [])[:n]
        return [{"kind": "build", "type": row["type"], "place": list(p[1:4])} for p in spots] if n and len(spots) == n else None
    if k == "build" and not key.endswith(":dismantle") and not row.get("dismantled") and row.get("place"):
        return mv + [{"kind": "build", "type": row["type"], "place": list(row["place"])}]
    if k == "land":
        fill = [{"kind": "build", "type": f["type"], "place": list(f["at"])} for f in row.get("fill") or []]
        if not fill and row.get("type") and row.get("place"):  # a plot with one building on it ("Buy land + Forest")
            fill = [{"kind": "build", "type": row["type"], "place": list(row["place"])}]
        return [{"kind": "land", "chunk": list(row["chunk"])}] + mv + fill
    return None


def check_rows(buy_next, data):
    """Every row of a Buy next output written on the save it was run on (with its re-laid town's moves when it used
    one): written and verified at Buy next's own price, refused (why), or not bought this way."""
    rl = buy_next.get("relayout") or {}
    base = [{"kind": "move", "id": m["id"], "to": list(m["to"])} for m in rl.get("moves") or []] if rl.get("used") else []
    out = []
    for r in buy_next.get("rows") or []:
        items = row_items(r)
        if items is None:
            out.append((r.get("key"), "not bought this way", None))
            continue
        try:
            _, rep = build(data, base + items)
        except SaveError as e:
            out.append((r.get("key"), "refused", str(e)))
            continue
        want = {k: int(round(v)) for k, v in (r.get("cost") or {}).items() if v}
        out.append((r.get("key"), "ok" if rep["cost"] == want else "price differs",
                    None if rep["cost"] == want else f"written {rep['cost']}, Buy next {want}"))
    return len(base), out


def check_order(buy_next, data):
    """Buy next's order (each step re-scored on the town after the ones before it) as one Buy all: the steps in order,
    each with its own place, moves and take-downs, written in one go. Returns (steps written, refusal or None)."""
    rl = buy_next.get("relayout") or {}
    items = [{"kind": "move", "id": m["id"], "to": list(m["to"])} for m in rl.get("moves") or []] if rl.get("used") else []
    rows = {r["key"]: r for r in buy_next.get("rows") or []}
    n = 0
    for st in buy_next.get("order") or []:
        r = dict(rows.get(st["key"]) or {})
        if not r:
            return n, f"step {st['step']}: {st['key']} is not in the rows"
        for k in ("place", "places", "moves", "chunk", "dismantles"):
            if st.get(k) is not None:
                r[k] = st[k]
        its = row_items(r)
        if its is None:
            return n, f"step {st['step']}: {st['key']} is not bought this way"
        try:
            build(data, items + its)
        except SaveError as e:
            return n, f"step {st['step']} ({st['key']}): {e}"
        items += its
        n += 1
    return n, None


def load_buys(path_or_obj):
    obj = path_or_obj if not isinstance(path_or_obj, str) else json.load(open(path_or_obj))
    if isinstance(obj, dict):
        obj = obj.get("buys")
    return obj


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "write"):
        p = sub.add_parser(name)
        p.add_argument("--save", required=True)
        p.add_argument("--buy", required=True)
        if name == "write":
            p.add_argument("--out", required=True)
    p = sub.add_parser("rows", help="every row of a Buy next output written on its save (nothing kept)")
    p.add_argument("--save", required=True)
    p.add_argument("--buy-next", required=True)
    p = sub.add_parser("selftest")
    p.add_argument("--save", action="append")
    a = ap.parse_args()
    if a.cmd == "selftest":
        import save_buy_test
        return save_buy_test.main(a.save)
    if a.cmd == "rows":
        nbase, res = check_rows(json.load(open(a.buy_next)), open(a.save, "rb").read())
        print(f"re-laid town: {nbase} moves written with every row")
        for key, what, why in res:
            print(f"  {what:20s} {key}" + (f": {why}" if why else ""))
        ok = sum(1 for _, w, _ in res if w == "ok")
        print(f"{ok} of {len(res)} rows written and verified at Buy next's price")
        bn = json.load(open(a.buy_next))
        n, why = check_order(bn, open(a.save, "rb").read())
        print(f"order: {n} of {len(bn.get('order') or [])} steps written together as one Buy all" + (f"; then {why}" if why else ""))
        return 0 if all(w in ("ok", "not bought this way") for _, w, _ in res) else 1
    data = open(a.save, "rb").read()
    try:
        new, rep = build(data, load_buys(a.buy))
    except SaveError as e:
        print(f"REFUSED: {e}")
        return 2
    for s in rep["steps"]:
        print(f"  {describe(s)}: {s['cost']}")
    print(f"total {rep['cost']}; stock {rep['stock_before']} -> {rep['stock_after']}")
    if a.cmd == "write":
        with open(a.out, "wb") as f:
            f.write(new)
        print(f"wrote {a.out} ({len(new)} bytes, verified)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
