"""Compute values that BALL x PIT hardcodes in native code, by emulating GameAssembly.dll functions.

Writes data/native_values.json, merged into data/buildings.json by tools/extract_gamedata.py.
Level index `lvl` is BuildingInst.UpgradeLvl: 0 = a freshly built building (shown as level 1).

Run with the venv that has unicorn + pefile:  <venv>/bin/python tools/native_values.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from native_emu import Emu, EmuError  # noqa: E402
from enums import BUILDING_TYPE, RESOURCES, STAT, CHAR_TYPE, LEVEL_TYPE, BASE_TILE  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LVLS = range(0, 10)
# BuildingInst.GetUpgradeTgt (0x1804B26C0) is base x (2 x min(level, 10) + 1): it still grows from level 9 to 10 and is
# constant from there (emulated for levels 0-21 on every type, 8 Dec). A statue (the only upgrade without a last level)
# at level 10 or more needs 1,050 points, not level 9's 950: the game's memory trace of 7 Dec 12:56 shows a level-10
# statue completing at 1,050. So this table goes one level further than the others, and a reader that takes its last
# entry for any higher level (economy `at`) is exact.
UPGRADE_TGT_LVLS = range(0, 11)

BOOL_FNS = ["CanAim", "HasHousingUpgrade", "IsBabyWorker", "IsBounceHarvester", "IsFertilizer", "IsIdleHarvester",
            "IsInfiniteUpgrade", "IsLevelCompletionBonus", "IsRegrowthBonus", "IsResource", "IsResourceHousing",
            "IsRoad", "IsStarterBlueprint", "IsStorage", "IsWorkstation", "ShouldDisplayRange"]
ENUM_FNS = {  # fn -> enum table for result
    "GetFertilizerTgt": BUILDING_TYPE, "GetHousingChar": CHAR_TYPE, "GetHousingUpgradeStat": STAT,
    "GetRegrowthBonusResource": RESOURCES, "GetResourceType": RESOURCES, "GetStatScalingBonus": STAT,
    "GetStorageResource": RESOURCES, "GetStoredResource": RESOURCES, "GetWorkstationResource": RESOURCES,
    "GetTgtLvl": LEVEL_TYPE, "GetTgtTileType": BASE_TILE,
}
LVL_FNS = ["GetResourceCapacity", "GetHarvestTime", "GetHarvestLength", "GetBabyWorkerBounceLimit"]


def name(tbl, v):
    if not isinstance(v, int):
        return v
    return tbl[v] if 0 <= v < len(tbl) else None  # kNum = "none"


def series(vals):
    """Compact a per-level list: a single value if constant."""
    return vals[0] if len(set(map(str, vals))) == 1 else vals


class Game:
    def __init__(self):
        self.e = Emu()
        self.B = json.load(open(os.path.join(ROOT, "data/buildings.json")))
        self.infos = {}
        e = self.e
        for t, b in self.B.items():
            o = e.alloc(0x160)
            e.w32(o + 0x58, b["type_id"])
            e.w32(o + 0x5C, ["kEconomy", "kWarfare", "kHousing"].index(b["cat"]) if isinstance(b["cat"], str) else 0)
            e.w32(o + 0x94, b["tile_size"][0])
            e.w32(o + 0x98, b["tile_size"][1])
            e.wf(o + 0xA8, b["num_tiles"])
            e.w64(o + 0xC0, self.cost_obj(b["build_cost"]))
            e.w64(o + 0xC8, self.cost_obj(b["base_upgrade_cost"]))
            e.w32(o + 0xF0, b["num_scaffold_bounces"])
            e.uc.mem_write(o + 0x100, bytes([1 if b["in_game"] else 0]))
            e.w32(o + 0x104, b["min_version"])
            e.w32(o + 0x108, b["dlc_version"])
            self.infos[b["type_id"]] = o
            e.w32(o + 0x90, b["collider_type"])
            if b.get("inner_grid"):
                e.w64(o + 0xA0, self.bool2d(b["inner_grid"]))
        e.stub("BuildingInst::GetInfo", lambda e: self.infos.get(e.r32(e.arg(0) + 0x14), 0))
        # Cost.op_Multiply overloads (addresses from the Cpp2IL map; float one is what GetUpgradeCost jumps to)
        e.stub_addr(0x1804C7150, self.cost_mul_float)
        e.stub_addr(0x1804C7350, self.cost_mul_int)
        self.fake_infodb()
        self.fake_town()

    def fake_town(self, char_lvl=1):
        """Empty-town singletons: BuildingMgr.I.BuildingsByType (empty lists), MetaSaveData.I.Chars."""
        e = self.e
        lists = []
        for _ in BUILDING_TYPE:
            lst = e.alloc(0x20)
            e.w64(lst + 0x10, self.ptr_array([]))
            lists.append(lst)
        bm = e.alloc(0x200)
        e.w64(bm + 0x90, self.ptr_array(lists))
        self.singleton(0x18324CF28, bm)
        chars = []
        for i in range(len(CHAR_TYPE)):
            c = e.alloc(0x60)
            e.w32(c + 0x10, i)
            e.w32(c + 0x28, char_lvl)
            chars.append(c)
        msd = e.alloc(0x200)
        e.w64(msd + 0xA8, self.ptr_array(chars))
        self.singleton(0x183233FE8, msd)
        self.singleton(0x18321D1B0, e.alloc(0x400))

    def singleton(self, slot, inst):
        e = self.e
        statics = e.alloc(0x40)
        e.w64(statics, inst)
        klass = e.alloc(0x200)
        e.w64(klass + 0xB8, statics)
        e.w32(klass + 0xE4, 1)
        e.w64(slot, klass)

    def fake_infodb(self):
        """InfoDB.I singleton: TypeInfo slot 0x18321E180 -> class{+0xB8 statics -> [I]}, I.Buildings/Chars."""
        e = self.e
        C = json.load(open(os.path.join(ROOT, "data/characters.json")))
        chars = [0] * len(CHAR_TYPE)
        for t, c in C.items():
            o = e.alloc(0x120)
            e.w32(o + 0x58, c["type_id"])
            e.uc.mem_write(o + 0x5C, bytes([1 if c["in_game"] else 0]))
            e.w32(o + 0x60, c["min_version"])
            e.w32(o + 0x64, c["dlc_version"])
            chars[c["type_id"]] = o
        inst = e.alloc(0x200)
        e.w64(inst + 0x90, self.ptr_array([self.infos.get(i, 0) for i in range(len(BUILDING_TYPE))]))
        e.w64(inst + 0xD8, self.ptr_array(chars))
        statics = e.alloc(0x40)
        e.w64(statics, inst)
        klass = e.alloc(0x200)
        e.w64(klass + 0xB8, statics)
        e.w32(klass + 0xE4, 1)
        e.w64(0x18321E180, klass)

    def ptr_array(self, ptrs):
        e = self.e
        a = e.alloc(0x20 + 8 * len(ptrs))
        e.w64(a + 0x18, len(ptrs))
        for i, p in enumerate(ptrs):
            e.w64(a + 0x20 + 8 * i, p)
        return a

    def bool2d(self, grid):
        """il2cpp bool[,]: +0x10 bounds* ({len,lower} per dim), +0x18 total, data +0x20 row-major."""
        e = self.e
        w, h = len(grid), len(grid[0])
        bounds = e.alloc(0x20)
        e.w64(bounds, w)
        e.w64(bounds + 0x10, h)
        a = e.alloc(0x20 + w * h)
        e.w64(a + 0x10, bounds)
        e.w64(a + 0x18, w * h)
        e.uc.mem_write(a + 0x20, bytes(1 if grid[x][y] else 0 for x in range(w) for y in range(h)))
        return a

    def _cost_vals(self, c):
        return self.e.read_int_array(self.e.r64(c + 0x10)) or []

    def cost_mul_int(self, e):
        vals = self._cost_vals(e.arg(0))
        n = e.arg(1) & 0xFFFFFFFF
        n = n - (1 << 32) if n >= 1 << 31 else n
        return self.cost_obj_list([v * n for v in vals])

    def cost_mul_float(self, e):
        import struct as _s
        f = e.farg(1)
        out = []
        for v in self._cost_vals(e.arg(0)):
            x = _s.unpack("<f", _s.pack("<f", v * f))[0]  # float32 multiply, then Math.Round (half-to-even)
            out.append(int(round(x)))
        return self.cost_obj_list(out)

    def cost_obj_list(self, vals):
        e = self.e
        o = e.alloc(0x20)
        e.w64(o + 0x10, e.int_array(vals))
        return o

    def cost_obj(self, c):
        e = self.e
        o = e.alloc(0x20)
        e.w64(o + 0x10, e.int_array([c.get(r, 0) for r in RESOURCES[:4]] + ([c["kGem"]] if c.get("kGem") else [])))
        return o

    def inst(self, t, lvl, x=0.0, y=0.0, rot=0):
        e = self.e
        o = e.alloc(0x80)
        e.w32(o + 0x10, 1)  # Id
        e.w32(o + 0x14, t)
        e.wf(o + 0x18, x)
        e.wf(o + 0x1C, y)
        e.w32(o + 0x20, rot)
        e.w32(o + 0x28, lvl)
        e.w32(o + 0x2C, -1)  # _upgradeTgt
        e.w32(o + 0x48, -1)  # WorkerChar
        return o

    def safe(self, fn, *a, **k):
        try:
            return self.e.call(fn, *a, **k)
        except (EmuError, KeyError) as ex:
            return f"ERR {ex}"[:160]


TILE = 1.125


def world(gx, gy, w, h):
    return (gx + w / 2 - 0.5) * TILE, (gy + h / 2 - 0.5) * TILE


def range_shapes(g, tid, lvls=(0, 1, 2, 3, 4)):
    """For source building tid (rotation 0, bottom-left at tile 0,0), list target bottom-left tile offsets
    that BuildingInst.IsInRange accepts, for a 1x1 target (Boulder) and a 2x2 target (Wheat Field)."""
    B = g.B
    src = B[BUILDING_TYPE[tid]]
    sw, sh = src["tile_size"]
    out = {}
    for lv in lvls:
        sx, sy = world(0, 0, sw, sh)
        s = g.inst(tid, lv, sx, sy)
        rng = g.safe("BuildingInst::GetRange", s, ret="float")
        if not isinstance(rng, float):
            out[lv] = {"error": rng}
            continue
        shapes = {"range_world": rng, "range_tiles": rng / TILE}
        for tname, ttype in (("1x1_point_target(kBoulder)", "kBoulder"), ("2x2_box_target(kWheatField)", "kWheatField")):
            tw, th = B[ttype]["tile_size"]
            hits = []
            for dx in range(-8, 9):
                for dy in range(-8, 9):
                    tx, ty = world(dx, dy, tw, th)
                    t = g.inst(B[ttype]["type_id"], 0, tx, ty)
                    if g.safe("BuildingUtl::IsInRange", 0, 0, 0, t, fargs=((0, sx), (1, sy), (2, rng)),
                              ret="bool") is True:
                        hits.append([dx, dy])
            xs = [h[0] for h in hits]
            ys = [h[1] for h in hits]
            full = hits and len(hits) == (max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1)
            shapes[tname] = ({"bl_dx": [min(xs), max(xs)], "bl_dy": [min(ys), max(ys)], "rectangle": True}
                             if full else hits)
        out[lv] = shapes
    # compact: drop levels identical to previous
    comp, prev = {}, None
    for lv, sh_ in out.items():
        if sh_ != prev:
            comp[lv] = sh_
        prev = sh_
    return comp


def main():
    g = Game()
    e = g.e
    out = {"buildings": {}, "chars": {}, "globals": {}, "notes": []}
    for t in g.B:
        tid = g.B[t]["type_id"]
        rec = {}
        flags = [f for f in BOOL_FNS if g.safe("BuildingUtl::" + f, tid, ret="bool") is True]
        rec["flags"] = flags
        for f, tbl in ENUM_FNS.items():
            v = g.safe("BuildingUtl::" + f, tid)
            rec[f] = name(tbl, v) if isinstance(v, int) else v
        for f in LVL_FNS:
            rec[f] = series([g.safe("BuildingUtl::" + f, tid, lv) for lv in LVLS])
        info = g.infos[tid]
        rec["StatBonus"] = name(STAT, g.safe("BuildingInfo::GetStatBonus", info)) \
            if isinstance(g.safe("BuildingInfo::GetStatBonus", info), int) else None
        rec["InfoStatBonusAmt"] = series([g.safe("BuildingInfo::GetStatBonusAmt", info, lv) for lv in LVLS])
        rec["MaxBuildingInst"] = g.safe("BuildingInfo::GetMaxBuildingInst", info)
        per = {k: [] for k in ["CanBeUpgraded", "Range", "InstStatBonusAmt", "HarvestStrength", "TaskTgtSecs", "UpgradeTgt",
                               "InstBabyWorkerBounceLimit", "UpgradeCost", "ResourceCapacityInst"]}
        for lv in LVLS:
            bi = g.inst(tid, lv)
            per["CanBeUpgraded"].append(g.safe("BuildingInst::CanBeUpgraded", bi, ret="bool"))
            per["Range"].append(g.safe("BuildingInst::GetRange", bi, ret="float"))
            per["InstStatBonusAmt"].append(g.safe("BuildingInst::GetStatBonusAmt", bi))
            per["HarvestStrength"].append(g.safe("BuildingInst::GetHarvestStrength", bi))
            per["TaskTgtSecs"].append(g.safe("BuildingInst::GetTaskTgtSecs", bi))
            per["InstBabyWorkerBounceLimit"].append(g.safe("BuildingInst::GetBabyWorkerBounceLimit", bi))
            per["ResourceCapacityInst"].append(g.safe("BuildingInst::GetResourceCapacity", bi))
            c = g.safe("BuildingInst::GetUpgradeCost", bi, ret="ptr")
            if isinstance(c, int) and c:
                arr = e.read_int_array(e.r64(c + 0x10)) if c > 0x10000 else None
                per["UpgradeCost"].append({RESOURCES[i]: v for i, v in enumerate(arr or []) if v} if arr else None)
            else:
                per["UpgradeCost"].append(c)
        per["UpgradeTgt"] = [g.safe("BuildingInst::GetUpgradeTgt", g.inst(tid, lv)) for lv in UPGRADE_TGT_LVLS]
        for k, v in per.items():
            rec[k] = series(v)
        if "ShouldDisplayRange" in flags or "IsFertilizer" in flags or "IsStorage" in flags or rec.get("GetHousingChar"):
            rec["range_tiles"] = range_shapes(g, tid)
        out["buildings"][t] = rec
    # characters
    for ci, ct in enumerate(CHAR_TYPE):
        o = e.alloc(0x60)
        e.w32(o + 0x10, ci)
        xp = [g.safe("CharMetaInst::GetTgtXP", o, lv) for lv in range(0, 99)]
        hv = [lv for lv in range(1, 100) if g.safe("CharMetaInst::ShouldGainHarvestUpgrade", o, lv, ret="bool") is True]
        hs_err = g.safe("CharMetaInst::ShouldGainHousingUpgrade", o, 3, ret="bool")
        out["chars"][ct] = {"xp_to_next_by_stored_lvl": dict(zip(range(0, 99), xp)), "harvest_upgrade_stored_lvls": hv}
        hs = [lv for lv in range(1, 100) if g.safe("CharMetaInst::ShouldGainHousingUpgrade", o, lv, ret="bool") is True]
        out["chars"][ct]["housing_upgrade_stored_lvls"] = hs if not isinstance(hs_err, str) else hs_err
    out["globals"]["elevator_gears_by_lvl"] = [g.safe("BuildingUtl::GetNumGearsRequiredToUgpradeElevator", lv, 0)
                                               for lv in range(0, 12)]
    out["globals"]["elevator_dlc_gears_by_lvl"] = [g.safe("BuildingUtl::GetNumGearsRequiredToUgpradeElevator", lv, 1)
                                                   for lv in range(0, 12)]
    out["globals"]["market_buy_cost"] = {r: g.safe("BuildingUtl::GetBuyCost", i) for i, r in enumerate(RESOURCES)}
    out["globals"]["market_sell_cost"] = {r: g.safe("BuildingUtl::GetSellCost", i) for i, r in enumerate(RESOURCES)}
    out["globals"]["completion_bld_by_level"] = {lt: name(BUILDING_TYPE, g.safe("BuildingUtl::GetCompletionBld", i))
                                                 for i, lt in enumerate(LEVEL_TYPE)}
    out["globals"]["completion_idol_by_level"] = {lt: name(BUILDING_TYPE, g.safe("BuildingUtl::GetCompletionIdol", i))
                                                  for i, lt in enumerate(LEVEL_TYPE)}
    out["globals"]["next_level_unlocked_bld"] = {lt: name(BUILDING_TYPE, g.safe("BuildingUtl::GetNextLevelUnlockedBld", i))
                                                 for i, lt in enumerate(LEVEL_TYPE)}
    json.dump(out, open(os.path.join(ROOT, "data/native_values.json"), "w"), indent=1)
    errs = sum(1 for b in out["buildings"].values() for v in b.values()
               if (isinstance(v, str) and v.startswith("ERR")) or (isinstance(v, list) and any(isinstance(x, str) and x.startswith("ERR") for x in v)))
    print("buildings", len(out["buildings"]), "fields with errors:", errs, "extra pages", e.extra_pages)


if __name__ == "__main__":
    main()
