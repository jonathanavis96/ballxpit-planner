#!/usr/bin/env python3
"""BALL x PIT harvests for the Python tools, on engine-rs (`bxp sim`): the town a harvest is played in, who is sent, how a
launch spreads, and what the harvests gave. No harvest is simulated in Python (the maintainer, 3 and 4 Dec: Rust only; the old
simulator is in git history; tools/no_python_sim.py keeps it out).

    import harvest_sim as hs
    field = hs.Field(layout, tiles, save, stage_mask=None, opts=None)   # static geometry + per-building rules
    crew  = hs.crew_from_save(save, field)                              # who is launched, in which order
    P     = hs.pack(field, crew, stock)                                 # one harvest's definition
    runs  = hs.run_many(P, [(x, ax, ay, seed, held), ...])              # engine-rs's harvests

Everything below is read from the game's compiled code (data/raw/cpp2il, 2 December build); addresses are
GameAssembly.dll virtual addresses.

Launch (BaseMgr.InitWorkerMode 0x180487000.., BaseMgr._LaunchWorkers MoveNext 0x18048F8xx, SetUpActiveWorkers,
CreateWorker, BallObj.InitWorker 0x1806BC360)
  - Workers: MetaSaveData.CharWorkerOrder in order; a character is sent when unlocked, CanBeSentToWork, included in the
    game, and not working in a Gold Mine (26), Gatherer's Hut (46) or Crystal Cavern (119).
  - Harvest clock = BuildingMgr.HarvestLength (5 s + the Watch Tower's bonus) + 1 s per worker sent + each worker's
    Time Keeper bonus (2 s per level). It counts down from the first launch, in game time.
  - One worker every 0.3 s from the player's position (x = the launch x, y = PlayerY), all along the same aim.
  - Speed = BuildingMgr.WorkerMoveSpeed (5 x (1 + Road Keeper % / 100)) x (1 + Sprinter 20 % per level), world units
    per second (a tile is 1.125). Pickup radius 0.125 + 0.5 per Long Sickle level.
Frame time (TimeMgr.MyUpdate 0x1803EF210, RunFixedUpdate 0x1803EF540; Awake sets Time.fixedDeltaTime = 1 / min(the
FPS setting, 60))
  - MoveBalls runs as one of TimeMgr's FixedUpdaters and moves each worker speed x TimeMgr._gameFixedDeltaTime. A
    frame shorter than the fixed step (the game runs at ~230 fps; the counter shows 4.2-4.8 ms) runs exactly ONE
    fixed update whose delta is that frame's own Time.deltaTime x game speed; a longer frame is split into
    floor(debt / step) updates, at most 3. So the step is the render frame time, not 1/60.
  - The harvest clock: RemainingHarvestSecs -= TimeMgr._gameDeltaTime once a frame (<_LaunchWorkers>d__52, clamped
    at 0); the launch gap is Timing.WaitForSeconds(0.3). Both in frame-time steps too.
  - Gold Mine rolls are UnityEngine.Random.Range (0x1824140B0), the global generator: the game never calls
    Random.InitState (no call in the code), so Unity seeds it at start-up, and Random.get_value is drawn
    elsewhere between harvests too (housing upgrades, Crystal Cavern, launch). The rolls cannot be reproduced from
    the save; the simulator draws them from splitmix64 per run seed and forecasts give ranges.
Movement (BaseMgr.MoveBalls 0x180488000..)
  - Each frame a worker moves speed x dt along its aim by Physics2D.Raycast (a ray, the worker is a point), at most
    10 sub-steps a frame. On a hit with the bounce mask (environment walls and buildings; ColMgr.kLayerMaskBounce)
    the aim is mirrored about the surface normal, the worker is put 0.001 past the hit point along the new aim,
    and Speed += 0.2 (BallObj.Acceleration), at most 100. Every bounce counts, walls included.
  - The bottom of the town is a wall: the scene object BottomCollider (level2: box 106.6 x 7 centred at y -4.0, top
    face y -0.5) sits under row 0. Workers start inside it (PlayerY -0.84), a ray that starts inside it ignores it,
    so they leave upwards; when they come back down they bounce off its top and stay in the town. MoveBalls also
    removes a worker moving down below PlayerY, but that cannot happen behind the wall. Recordings of 2 December
    agree: at clock 4.3 six of seven workers are still bouncing in the town, and none leave before the clock ends.
  - When the clock reaches 0 every worker still out is removed.
Colliders (BuildingObj.RefreshCollider 0x1804BD330, RefreshLayers 0x1804BD680)
  - Box buildings: the footprint rectangle (tile size x 1.125). Shaped buildings: a polygon that is exactly the union
    of their footprint cells (checked against BuildingInfo.PolyColPoints for all 59 shaped types). Circle buildings
    (Boulder, ...): radius tile width x 0.5625 around the centre of the tile_size box, whatever the footprint: the
    Guild Hall's and the Ball House's circles cover their empty corner cells too (circle_overlay_cells), where
    another building may stand; both colliders count. The collider does not depend on the state (a scaffold has
    the finished building's collider).
  - The bottom wall is the plane y = -0.5 (the BottomCollider's top face, BOTTOM_Y), not a grid row.
  - Wheat fields and roads are on the pickup layer: they do not bounce; a box of tile size x 0.9 world units is
    collected from when the pickup circle overlaps it.
  - A resource tile that holds nothing moves to the default layer: workers pass through an empty forest or boulder.
  - The town's walls: every cell outside the purchased chunks (unbought chunks and the cliffs around), except below
    row 0 where the workers come in.
What a bounce does (BaseGridMgr.WorkerHitBuilding 0x180482DC0, BuildingInst.GetHitByWorker 0x1804B0610,
WorkerHarvestResource 0x180482540, BuildingInst.Harvest)
  - Forest / boulder that holds something: takes min(1 + Forester/Demolitionist level, held). Wheat: the same when
    the pickup circle starts touching the field (or touches it again after any bounce). Wood/Stone/Wheat Master:
    + 0.2 s x level to the clock per take, at most 20 times per character and resource.
  - Scaffold or upgrade in progress: + 1 build point (+ Builder level). A scaffold has no other effect. Target:
    NumScaffoldBounces, or 5 when the asset says 0 (GetUpgradeTgt 0x1804B26C0).
  - Completion (BuildingInst.AddUpgradePts 0x1804AF1B0): at the target the points reset (the rest of that hit's are
    lost), an upgrade gains a level, SetState(kNormal) and BuildingMgr.CalculateBonuses run. The collider and layer
    do not depend on the state (RefreshCollider 0x1804BD310, RefreshLayers), so it bounces as before; it takes no more
    points and has its effect from the next hit (an upgrade: from the completing hit, at its new level). A Road
    Keeper's new WorkerMoveSpeed reaches the workers launched after it (InitWorker reads it at launch); a Watch
    Tower's HarvestLength only counts at the next harvest.
  - Gold Mine (staffed): Random.Range(1, bonus + 1) gold + Gold Digger level, for the mine's first 100 bounces.
  - Haunted House (ability active): the worker's speed x (1 + bonus %), for the house's first N bounces (2/3/4).
  - Monastery (ability active): clock + bonus / 100 s, first 100 bounces.
  - Iron Fortress (kBrickHouse, ability active): + bonus build points to every other scaffold or upgrade in its range
    on every bounce, no bounce limit (the branch never reads NumBouncesThisHarvest, unlike the Monastery's and the
    Haunted House's); bonus = InfoStatBonusAmt[UpgradeLvl], the house's level = housing tier - 1
    (BaseGridMgr.OnHousingBuilt), +1 with an upgraded Captain's Quarters in range (not modelled). Checked 2 Dec.
  - Pass-through upgrades (Woodpecker, Stonepiercer): the tile is harvested and the worker does not bounce.
"""
import hashlib
import json
import math
import os
import random
import sys
from statistics import NormalDist

sys.path.insert(0, os.path.dirname(__file__))
import fdlibm  # noqa: E402  (portable sin/cos/atan2: web/engine computes bit-identical launches)

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = json.load(open(os.path.join(ROOT, "data/buildings.json")))
TILE = 1.125
HALF = TILE / 2

# constants from the code (see the module docstring)
BASE_CLOCK = 5.0            # BuildingMgr.CalculateBonuses: HarvestLength = 5 (+ Watch Tower bonus)
CLOCK_PER_WORKER = 1.0      # InitWorkerMode: + 1 s per worker sent
BASE_SPEED = 5.0            # CalculateBonuses: WorkerMoveSpeed = 5 x WorkerMoveSpeedMult
PICKUP = 0.125              # InitWorker: PickupRange (+ 0.5 per Long Sickle level)
SKIN = 0.001                # MoveBalls: put 0.001 past the hit point along the new aim
WHEAT_BOX = 0.9             # RefreshCollider: wheat (resource type 1) box = tile size x 0.9
ROAD_KEEPER = "kCobbler"    # the Road Keeper's BuildingType (58); CalculateBonuses: WorkerMoveSpeedMult += bonus x 0.01
WATCH_TOWER = "kWatchTower"  # BuildingType 57; CalculateBonuses: HarvestLength += bonus
# SetUpActiveWorkers: type 26, 46, 119. 46 is kIdleLauncher, the live Gatherer's Hut (kGatherersHut, 49, is an unused
# old type); until 3 December this said "kGathererHut", a name no type has, so a hut's worker was still launched.
EXCLUDED_WORKSTATIONS = ("kGoldMine", "kIdleLauncher", "kCrystalCavern")
HUT = "kIdleLauncher"       # the Gatherer's Hut (notes/gatherer-hut.md)
RES_OF = {"kWheatField": "kWheat", "kForest": "kWood", "kBoulder": "kStone", "kCrystalMonolith": "kGem"}
FASTER = {"kWheat": "kFasterWheat", "kWood": "kFasterWood", "kStone": "kFasterStone", "kGem": "kFasterCrystal"}
MASTER = {"kWheat": "kWheatTime", "kWood": "kWoodTime", "kStone": "kStoneTime"}
PIERCE = {"kWood": "kPierceWood", "kStone": "kPierceStone"}
WALL = -1
BOTTOM = -2   # ColBaseBottom: the plane y = BOTTOM_Y under the town; a ray that starts inside it ignores it
BOTTOM_Y = -0.5  # scene object BottomCollider (level2, path id 962): box 106.6 x 7 centred at (22.15, -4.0): top face

DEFAULT_OPTS = {
    "player_y": None,       # PlayerY; default (min row - 1) x 1.125 + 0.28125 (BaseGridMgr.RefreshBoardValues)
}


def _nat(t):
    return B[t].get("native") or {}


def _at(v, i):
    if isinstance(v, list):
        return v[min(max(i, 0), len(v) - 1)]
    return v


def _hu_bonus(name, lvl):
    """HarvestUpgradeInfo.GetBonusAmt(lvl) (jump table at 0x1804C8548)."""
    if not lvl:
        return 0
    if name in ("kFasterWheat", "kFasterWood", "kFasterStone", "kFasterCrystal"):
        return lvl + 1
    if name == "kExtraHarvestLength":
        return 2 * lvl
    if name in ("kHarvestSpeed", "kFarmSpeed", "kLumberyardSpeed", "kStoneMineSpeed"):
        return 20 * lvl
    if name in ("kWheatTime", "kWoodTime", "kStoneTime", "kMoreBuildPts", "kExtraGoldMined", "kExtraCrystalMined"):
        return lvl
    return 0


# ---------------------------------------------------------------- the field


def circle_overlay_cells(b, circ):
    """Cells outside b's footprint that its circle collider reaches into (BuildingObj.RefreshCollider: the circle is
    centred on the tile_size box, radius tile width x 0.5625, whatever the footprint). Only the Guild Hall (3 cells
    of 2 x 2) and the Ball House (5 of 3 x 3) have any: their circles cover their empty corner cells, where another
    building may stand; both colliders are there in the game."""
    cx, cy, r = circ
    own = set(b.cells())
    out = []
    for x in range(math.floor((cx - r) / TILE + 0.5), math.floor((cx + r) / TILE + 0.5) + 1):
        for y in range(math.floor((cy - r) / TILE + 0.5), math.floor((cy + r) / TILE + 0.5) + 1):
            if (x, y) in own:
                continue
            qx = min(max(cx, (x - 0.5) * TILE), (x + 0.5) * TILE)
            qy = min(max(cy, (y - 0.5) * TILE), (y + 0.5) * TILE)
            if (qx - cx) ** 2 + (qy - cy) ** 2 < r * r - 1e-9:
                out.append((x, y))
    return out


class Field:
    """Static geometry and per-building rules of one stage of a layout.

    layout: list of objects with .id .type .x .y .rot .lvl .state .planned and .cells() .centre() .size()
            (layout.Bld); tiles: set of owned (x, y) cells; save: decoded save (data/save.json shape).
    stage_mask: bitmask of layout indices that exist in this stage (default: all not planned).
    opts: DEFAULT_OPTS keys, plus 'staff' {building id: char type} for planned workstations (Gold Mine).
    """

    def __init__(self, layout, tiles, save, stage_mask=None, opts=None):
        import economy
        self.opts = dict(DEFAULT_OPTS, **(opts or {}))
        self.L = layout
        self.tiles = tiles
        n = len(layout)
        if stage_mask is None:
            stage_mask = sum(1 << i for i, b in enumerate(layout) if not b.planned)
        self.stage = stage_mask
        self.save = save
        ys = [y for _, y in tiles]
        xs = [x for x, _ in tiles]
        self.minx, self.maxx, self.miny, self.maxy = min(xs), max(xs), min(ys), max(ys)
        # BaseGridMgr.RefreshBoardValues (min/max over the board's columns and rows)
        py = self.opts["player_y"]
        self.player_y = (self.miny - 1) * TILE + 0.28125 if py is None else py
        self.oob_top = self.maxy * TILE + 1.0
        self.oob_left = (self.minx - 1) * TILE - 1.0
        self.oob_right = self.maxx * TILE + 1.0
        self.cells = {}          # (x, y) -> shape index (WALL for walls)
        # Walls: every cell around and between the purchased chunks, and the row under row 0 (ColBaseBottom). The
        # workers start inside that row (PlayerY) and a ray ignores the cell it starts in, so they leave it upwards
        # and bounce on its top face when they come back down (a 12:35 sketch from play and the 2 Dec recordings:
        # workers bounce along the bottom edge and stay out until the clock ends).
        for x in range(self.minx - 1, self.maxx + 2):
            for y in range(self.miny - 1, self.maxy + 2):
                if (x, y) not in tiles:
                    self.cells[(x, y)] = WALL
        # The bottom wall is the BottomCollider's top face, y = -0.5 (not the grid line -0.5625 under row 0: until
        # 2 December the simulator used that, and a circle in row 0 such as the Guild Hall, whose edge reaches
        # -0.5625, was exactly tangent to it, so workers squeezed out under it; in the game the box overlaps the
        # circle by 0.0625 and the pocket holds them). The raycast tests it as a plane (raycast_pack).
        self.bottom_top = -1e300 if self.opts.get("open_bottom") else BOTTOM_Y
        for x in range(self.minx - 1, self.maxx + 2):
            if (x, self.miny) in tiles:
                del self.cells[(x, self.miny - 1)]
        self.ov = {}             # cell -> a circle building whose circle reaches into it from outside its footprint
        self.kind = [None] * n   # 'sq' box/shaped, 'circ', 'wheat', None (not in stage)
        self.circ = [None] * n   # (cx, cy, r)
        self.box = [None] * n    # wheat pickup box (x0, y0, x1, y1)
        self.res = [None] * n    # resource of a resource tile
        self.cap = [0] * n
        self.name = [f"{b.type}#{b.id}" for b in layout]
        self.wheat = []          # indices of wheat fields
        self.wheat_cells = {}    # cell -> [wheat index] whose pickup box is within reach of the cell
        workers = {sb["id"]: sb.get("worker_char") for sb in save["buildings"]}
        staff = dict(self.opts.get("staff") or {})
        house_on = {}
        eopts = economy.opts_with({"lookahead_levels": 0})
        self.effect = [None] * n  # ('mine', bonus, gdig_char) / ('haunt', bonus, limit) / ('monk', secs, limit) /
        #                            ('fort', bonus, [targets])
        self.effect1 = [None] * n  # the effect once the scaffold / upgrade in progress completes (see complete())
        self.rk1 = [0.0] * n       # change of the town's worker speed multiplier when it completes (Road Keeper)
        self.bp_need = [0] * n    # build points still needed (scaffold / upgrade in progress)
        self.bp_state = [0] * n   # 1 scaffold, 2 upgrading
        by_id = {sb["id"]: sb for sb in save["buildings"]}

        def effect_at(b, lvl):
            """The bounce effect of b as a built building at level lvl (None when it has none)."""
            n_ = _nat(b.type)
            if b.type == "kGoldMine":
                who = workers.get(b.id) or staff.get(b.id)
                if not who:
                    return None
                ch = [c for c in save["chars"] if c["type"] == who]
                gdig = _hu_bonus("kExtraGoldMined", ((ch[0].get("harvest_upgrades") or {}) if ch else {})
                                 .get("kExtraGoldMined", 0))
                return ("mine", _at(n_.get("InstStatBonusAmt"), lvl), who,
                        _at(n_.get("GetBabyWorkerBounceLimit"), lvl) or 100, gdig)
            if B[b.type].get("houses_char"):
                if b.type not in house_on:
                    w_, tier, _ = economy.house_ability(b.type, save, eopts)
                    house_on[b.type] = tier if w_ >= 1 else 0
                tier = house_on[b.type]
                if not tier:
                    return None
                bonus = _at(n_.get("InstStatBonusAmt"), tier - 1)
                limit = _at(n_.get("GetBabyWorkerBounceLimit"), tier - 1)
                if b.type == "kHauntedHouse":
                    return ("haunt", bonus, limit)
                if b.type == "kMonastery":
                    return ("monk", bonus / 100.0, limit)
                if b.type == "kBrickHouse":
                    return ("fort", bonus, None)
            return None
        for i, b in enumerate(layout):
            if not stage_mask >> i & 1:
                continue
            rec = B[b.type]
            n_ = _nat(b.type)
            res = RES_OF.get(b.type) or (n_.get("GetResourceType") if "IsResource" in (n_.get("flags") or []) else None)
            if res:
                self.res[i] = res
                self.cap[i] = _at(n_.get("GetResourceCapacity"), b.lvl) or 0
            cx, cy = b.centre()
            w, h = b.size()
            if res == "kWheat":
                self.kind[i] = "wheat"
                hx, hy = w * WHEAT_BOX / 2, h * WHEAT_BOX / 2
                self.box[i] = (cx - hx, cy - hy, cx + hx, cy + hy)
                self.wheat.append(i)
                continue
            if rec["collider_type"] == 2:
                self.kind[i] = "circ"
                self.circ[i] = (cx, cy, rec["tile_size"][0] * HALF)
                for c in circle_overlay_cells(b, self.circ[i]):
                    self.ov.setdefault(c, i)
            else:
                self.kind[i] = "sq"
            for c in b.cells():
                self.cells[c] = i
            st = b.state
            if st in ("kScaffold", "kUpgrading"):
                import economy as _e
                self.bp_need[i] = _e.bp_left(b, by_id.get(b.id))
                self.bp_state[i] = 1 if st == "kScaffold" else 2
                # BuildingInst.AddUpgradePts 0x1804AF1B0: on completion the state becomes kNormal (an upgrade also
                # raises UpgradeLvl), so later hits get the building's effect at its new level, and
                # BuildingMgr.CalculateBonuses runs at once (a Road Keeper speeds up the workers launched after it).
                lvl1 = b.lvl + (1 if st == "kUpgrading" else 0)
                self.effect1[i] = effect_at(b, lvl1)
                if b.type == ROAD_KEEPER:
                    b0 = 0 if st == "kScaffold" else _at(n_.get("InstStatBonusAmt"), b.lvl)
                    self.rk1[i] = (_at(n_.get("InstStatBonusAmt"), lvl1) - b0) / 100.0
            if st == "kScaffold":
                continue
            self.effect[i] = effect_at(b, b.lvl)
        # Iron Fortress targets: scaffolds / upgrades in range (BuildingInst.IsInRange)
        import layout as lay
        for eff in (self.effect, self.effect1):
            for i, e in enumerate(eff):
                if e and e[0] == "fort":
                    tg = [j for j in range(n) if j != i and self.bp_state[j] and lay.in_range(layout[i], layout[j])]
                    eff[i] = ("fort", e[1], tg)
        for i in self.wheat:
            x0, y0, x1, y1 = self.box[i]
            r = 0.125 + 2.0  # generous: covers any pickup radius up to 2 world units
            for x in range(math.floor((x0 - r) / TILE + 0.5), math.floor((x1 + r) / TILE + 0.5) + 1):
                for y in range(math.floor((y0 - r) / TILE + 0.5), math.floor((y1 + r) / TILE + 0.5) + 1):
                    self.wheat_cells.setdefault((x, y), []).append(i)
        self.n = n

    def wall_at(self, c):
        return self.cells.get(c) == WALL


# ---------------------------------------------------------------- crew


def crew_from_save(save, field=None, exclude=(), order=None):
    """The workers a harvest sends, in launch order: [{char, speed_mult, pickup, upg {name: lvl}, clock_bonus}].
    exclude: char types kept home (e.g. the one planned to staff a new Gold Mine). order: char types in launch
    order (default: the save's CharWorkerOrder)."""
    chars = {c["type"]: c for c in save["chars"]}
    bl = {b["id"]: b for b in save["buildings"]}
    out = []
    for ct in (order or save.get("char_worker_order") or []):
        c = chars.get(ct)
        if not c or not c.get("unlocked") or ct in exclude:
            continue
        wb = bl.get(c.get("worker_building_id")) if c.get("state") == "kWorking" else None
        if wb and wb["type"] in EXCLUDED_WORKSTATIONS:
            continue
        up = c.get("harvest_upgrades") or {}
        out.append({
            "char": ct,
            "speed_mult": 1 + _hu_bonus("kHarvestSpeed", up.get("kHarvestSpeed", 0)) / 100.0,
            "pickup": PICKUP + 0.5 * up.get("kWheatRange", 0),
            "upg": dict(up),
            "clock_bonus": _hu_bonus("kExtraHarvestLength", up.get("kExtraHarvestLength", 0)),
        })
    return out


def town_bonuses(layout, stage_mask=None):
    """(extra clock seconds from Watch Towers, worker speed multiplier from Road Keepers): BuildingMgr
    .CalculateBonuses 0x1804B67F0 adds every one's GetStatBonusAmt that is not a scaffold (upgrades in progress count
    at their current level). The Road Keeper's type is kCobbler (jump table at RVA 0x4B7470: type 0x3A ->
    WorkerMoveSpeedMult, 0x39 kWatchTower -> HarvestLength); until 2 December this looked for a 'kRoadKeeper' type
    that does not exist, so a built Road Keeper never sped the workers up."""
    clock, mult = 0.0, 1.0
    for i, b in enumerate(layout):
        if stage_mask is not None and not stage_mask >> i & 1:
            continue
        if b.state == "kScaffold":
            continue
        if b.type == WATCH_TOWER:
            clock += _at(_nat(b.type).get("InstStatBonusAmt"), b.lvl)
        elif b.type == ROAD_KEEPER:
            mult += _at(_nat(b.type).get("InstStatBonusAmt"), b.lvl) / 100.0
    return clock, mult


# ---------------------------------------------------------------- packed harvest
#
# pack() turns a Field, a crew and a stock into flat arrays: what the ray casts here read, and the numbers the results are
# read with (engine-rs packs the same harvest itself, from P.src). Shape codes in the grid: >= 0 layout index, WALL -1,
# BOTTOM -2, EMPTY -9.

EMPTY = -9
RCODE = {"kWheat": 1, "kWood": 2, "kStone": 3, "kGem": 4}
RNAME = {v: k for k, v in RCODE.items()}
EFF = {"mine": 1, "haunt": 2, "monk": 3, "fort": 4}


class Pack:
    __slots__ = ("gx0", "gy0", "gw", "gh", "grid", "n", "kind", "cx", "cy", "cr", "bx0", "by0", "bx1", "by1",
                 "res", "held", "bps", "need", "eff", "ea", "el", "ex", "eff1", "ea1", "el1", "ex1", "rk1",
                 "f_off", "f_tg", "w_off", "w_idx", "ov", "nw", "w_speed", "w_mult", "town_mult", "w_pick", "w_fast", "w_mast", "w_build", "w_pierce", "clock0",
                 "bottom_top", "player_y", "top", "left", "right", "chars", "_cargs",
                 "ly", "own", "mini", "b0", "src", "def_key")


def pack(field, crew, stock=None, clock_extra=0.0, speed_mult=1.0):
    """The town's geometry and the harvest's numbers as flat arrays (ray casts here; engine-rs packs its own from P.src). stock: {layout index: units} (default: full)."""
    P = Pack()
    P._cargs = None
    P.def_key = None
    P.src = (field, [w["char"] for w in crew], clock_extra, speed_mult)  # what engine-rs packs the same harvest from (run_many)
    P.gx0, P.gy0 = field.minx - 1, field.miny - 1
    P.gw, P.gh = field.maxx - field.minx + 3, field.maxy - field.miny + 3
    grid = [EMPTY] * (P.gw * P.gh)
    for (x, y), s in field.cells.items():
        gx, gy = x - P.gx0, y - P.gy0
        if 0 <= gx < P.gw and 0 <= gy < P.gh:
            grid[gy * P.gw + gx] = s
    P.grid = grid
    ov = [-1] * (P.gw * P.gh)
    for (x, y), i in field.ov.items():
        gx, gy = x - P.gx0, y - P.gy0
        if 0 <= gx < P.gw and 0 <= gy < P.gh:
            ov[gy * P.gw + gx] = i
    P.ov = ov
    n = P.n = field.n
    P.kind = [0] * n
    P.cx, P.cy, P.cr = [0.0] * n, [0.0] * n, [0.0] * n
    P.bx0, P.by0, P.bx1, P.by1 = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n
    P.res, P.held, P.bps, P.need = [0] * n, [0] * n, [0] * n, [0] * n
    P.eff, P.ea, P.el, P.ex = [0] * n, [0.0] * n, [0] * n, [0] * n
    P.eff1, P.ea1, P.el1, P.ex1 = [0] * n, [0.0] * n, [0] * n, [0] * n
    P.rk1 = list(field.rk1)
    f_off, f_tg = [0], []

    def put(e, eff, ea, el, ex, i):
        """One effect into the effect arrays; returns its Iron Fortress targets (else None)."""
        eff[i] = EFF[e[0]]
        if e[0] == "mine":
            ea[i], el[i], ex[i] = float(e[1]), int(e[3]), int(e[4])
        elif e[0] == "haunt":
            ea[i], el[i] = 1 + e[1] / 100.0, int(e[2])
        elif e[0] == "monk":
            ea[i], el[i] = float(e[1]), int(e[2])
        else:
            ea[i] = float(e[1])
            return list(e[2])
        return None
    for i in range(n):
        k = field.kind[i]
        P.kind[i] = {None: 0, "sq": 1, "circ": 2, "wheat": 3}[k]
        if k == "circ":
            P.cx[i], P.cy[i], P.cr[i] = field.circ[i]
        if k == "wheat":
            P.bx0[i], P.by0[i], P.bx1[i], P.by1[i] = field.box[i]
        if field.res[i]:
            P.res[i] = RCODE.get(field.res[i], 0)
            P.held[i] = field.cap[i] if stock is None or i not in stock else max(0, int(stock[i]))
        P.bps[i], P.need[i] = field.bp_state[i], field.bp_need[i]
        tg = None
        if field.effect[i]:
            tg = put(field.effect[i], P.eff, P.ea, P.el, P.ex, i)
        if field.effect1[i]:
            tg1 = put(field.effect1[i], P.eff1, P.ea1, P.el1, P.ex1, i)
            tg = tg if tg is not None else tg1   # a fort's targets do not depend on its level
        if tg:
            f_tg += tg
        f_off.append(len(f_tg))
    P.f_off, P.f_tg = f_off, f_tg
    w_off, w_idx = [0], []
    for gy in range(P.gh):
        for gx in range(P.gw):
            w_idx += sorted(field.wheat_cells.get((gx + P.gx0, gy + P.gy0), ()))
            w_off.append(len(w_idx))
    P.w_off, P.w_idx = w_off, w_idx
    P.nw = len(crew)
    P.w_speed, P.w_pick, P.w_fast, P.w_mast, P.w_build, P.w_pierce = [], [], [], [], [], []
    P.w_mult, P.town_mult = [], speed_mult
    for w in crew:
        up = w["upg"]
        P.w_speed.append(BASE_SPEED * speed_mult * w["speed_mult"])
        P.w_mult.append(w["speed_mult"])
        P.w_pick.append(w["pickup"])
        P.w_fast += [0] + [(_hu_bonus(FASTER[RNAME[c]], up.get(FASTER[RNAME[c]], 0)) or 1) for c in (1, 2, 3, 4)]
        P.w_mast += [0] + [up.get(MASTER.get(RNAME[c], ""), 0) for c in (1, 2, 3, 4)]
        P.w_build.append(1 + up.get("kMoreBuildPts", 0))
        P.w_pierce += [0, 0] + [1 if up.get(PIERCE[RNAME[c]]) else 0 for c in (2, 3)] + [0]
    P.chars = [w["char"] for w in crew]
    P.clock0 = BASE_CLOCK + clock_extra + sum(CLOCK_PER_WORKER + w["clock_bonus"] for w in crew)
    P.bottom_top, P.player_y = field.bottom_top, field.player_y
    P.top, P.left, P.right = field.oob_top, field.oob_left, field.oob_right
    # a main harvest: launched from PlayerY, no own building, every bounce count from 0 (mini_pack changes these)
    P.ly, P.own, P.mini, P.b0 = field.player_y, -1, 0, [0] * n
    return P



# The harvest simulator is engine-rs (`bxp sim`), the only one there is: Python's own (run_py, the C core, the layout search)
# was deleted on 4 Dec (tools/no_python_sim.py keeps it out). What stays here is what Python needs around it: the town's
# geometry (Field, pack: the aim preview's ray casts), who is sent, how a launch spreads, the tiles' stock.
BXP = os.environ.get("BXP") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine-rs/target/release/bxp")
FRAME_KEYS = ("fps", "frame_dt", "frame_jitter", "frame_double", "frame_triple")
RUST = {"bin": BXP, "save": None, "obj": None, "frame": {}, "proc": None, "pid": None, "seen": None}


def _rust_proc():
    """This process's own `bxp sim` (a forked pool worker starts its own, on one thread)."""
    import subprocess
    if RUST["proc"] is None or RUST["pid"] != os.getpid():
        if not os.access(RUST["bin"], os.X_OK):
            raise RuntimeError(f"{RUST['bin']} is not built (tools/build_engine.sh): engine-rs runs every harvest and score")
        env = dict(os.environ)
        if RUST["pid"] is None:
            RUST["main"] = os.getpid()
        if RUST.get("main") != os.getpid() or multiprocessing_child():
            env["RAYON_NUM_THREADS"] = "1"
        RUST.update(proc=subprocess.Popen([RUST["bin"], "sim"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                          cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), env=env), pid=os.getpid(), seen=set())
    return RUST["proc"]


def multiprocessing_child():
    import multiprocessing
    return multiprocessing.parent_process() is not None


def rust_def(P):
    """`bxp sim`'s definition of a Pack: the buildings, tiles and crew it was packed from."""
    field, chars, ce, sm = P.src
    save = RUST["save"] if RUST["save"] and field.save is RUST["obj"] else field.save
    return dict({"save": save, "save_stamp": _stamp(save), "tiles": sorted(list(t) for t in field.tiles), "chars": chars, "clock_extra": ce,
                 "speed_mult": sm, "stage": [bool(field.stage >> i & 1) for i in range(field.n)],
                 "staff": {str(k): v for k, v in (field.opts.get("staff") or {}).items()},
                 "buildings": [{"id": b.id, "type": b.type, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state,
                                "planned": bool(b.planned)} for b in field.L]},
                **{**RUST["frame"], **{k: field.opts[k] for k in FRAME_KEYS if field.opts.get(k) is not None}})


def _stamp(save):
    """A save file's modified time and size (part of a definition's key: a file rewritten in place is another town)."""
    try:
        st = os.stat(save)
        return [st.st_mtime_ns, st.st_size]
    except (OSError, TypeError):
        return None


def held_of(stock, base):
    """Units per building at a harvest's start: `stock` ({index: units}) where it names one, else `base`."""
    return [max(0, int(stock[i])) if i in stock else base[i] for i in range(len(base))]


def _rust_ask(rq, again=True):
    p = _rust_proc()
    try:
        p.stdin.write(json.dumps(rq, separators=(",", ":"), default=str) + "\n")
        p.stdin.flush()
        line = p.stdout.readline()
    except (BrokenPipeError, OSError):  # it was gone before the request (killed while idle)
        line = ""
    if not line:
        code = p.wait()
        RUST.update(proc=None, pid=None, seen=None)
        if again and "def" in rq or again and "score" in rq:  # a fresh bxp sim, once (it knows no definitions yet)
            return _rust_ask(rq, False)
        raise RuntimeError(f"bxp sim ended (exit {code})")
    return json.loads(line)


def rust_score(req):
    """engine-rs's answer to a score request (`bxp sim`: req["what"] score, total, relations, values, ...)."""
    ans = _rust_ask({"score": req})
    if "error" in ans:
        raise RuntimeError(f"bxp sim: {ans['error']}")
    return ans


def run_many(P, jobs, log=False):
    """[(result, log or None)] of the harvests jobs = [(x, ax, ay, seed, held units per building)] on one Pack, on engine-rs."""
    if P.def_key is None:
        P.def_key = hashlib.sha1(json.dumps(rust_def(P), separators=(",", ":"), default=str).encode()).hexdigest()
    key = P.def_key
    rq = {"key": key, "runs": [{"x": x, "aim": [ax, ay], "seed": s, "held": h, "log": log} for x, ax, ay, s, h in jobs]}
    _rust_proc()
    if key not in RUST["seen"]:
        rq["def"] = rust_def(P)
    ans = _rust_ask(rq)
    if ans.get("error") == "unknown key":  # (a definition the server has dropped since is sent again)
        ans = _rust_ask(dict(rq, **{"def": rust_def(P)}))
    if "runs" not in ans:
        raise RuntimeError(f"bxp sim: {ans.get('error')}")
    RUST["seen"].add(key)
    return [((*r[:7], None, r[7], r[8]), None if r[9] is None else [tuple(e) for e in r[9]]) for r in ans["runs"]]




# Aim modes (2 December): how far a launch lands from the aim the layout was planned for.
#  scripted: the helper sets the worker order, puts the mouse on the exact aim and launches. What is left is mouse
#            pixel precision and the game's own float32 / frame-rate drift, which make one exact path unreliable
#            after a few bounces: +-0.5 degrees, +-0.1 world units.
#  human:    a player aiming by eye: +-6 degrees, +-half a tile (0.5625 world units), uniform. dist 'normal' takes
#            deg as the standard deviation instead (e.g. 3).
# The game remembers the last launch: LaunchWorkers(aimDir) stores MetaSaveData.LastHarvestAim and the launch
# coroutine LastHarvestX; InitWorkerMode puts the player back at LastHarvestX (the first chunk's centre when it is 0)
# and RunEnterWorkerMode sets the aim preview to LastHarvestAim (BallPreview.SetAimDirWorker). Both are in the save.
AIM_MODES = {
    # engine-rs's (harvest.rs SCRIPTED_AIM_DEG / SCRIPTED_AIM_X_TILES; layout.py selftest compares them)
    "scripted": {"deg": 0.05, "x": 0.0, "dist": "uniform"},
    "human": {"deg": 6.0, "x": 0.5 * TILE, "dist": "uniform"},
}


def aim_spec(aim):
    """A spec dict {deg, x, dist} from a mode name or a spec (missing keys from 'human')."""
    if isinstance(aim, str):
        return dict(AIM_MODES[aim])
    out = dict(AIM_MODES["human"])
    out.update(aim or {})
    return out


def aim_launches(launch, runs, aim="human", seed=0, stratified=True):
    """runs launches spread around `launch` = (x, aim vector) as the aim mode says. stratified (the search): angle
    offsets at the mid-points of runs equal strata of the distribution and x offsets in a shuffled set of strata
    (a Latin hypercube, fixed by the seed), so the score is a deterministic, low-noise function of the launch.
    Otherwise independent random draws (the independent check)."""
    s = aim_spec(aim)
    rnd = random.Random(seed * 7919 + 29)
    x, (ax, ay) = launch[0], launch[1]
    a0 = fdlibm.atan2(ay, ax)
    if stratified:
        us = [(k + 0.5) / runs for k in range(runs)]
        vs = list(us)
        rnd.shuffle(vs)
    else:
        us = [rnd.random() for _ in range(runs)]
        vs = [rnd.random() for _ in range(runs)]
    nd = NormalDist() if s["dist"] == "normal" else None
    out = []
    for u, v in zip(us, vs):
        off = s["deg"] * nd.inv_cdf(min(max(u, 1e-9), 1 - 1e-9)) if nd else s["deg"] * (2 * u - 1)
        a = a0 + fdlibm.radians(off)
        out.append((x + s["x"] * (2 * v - 1), (fdlibm.cos(a), fdlibm.sin(a))))
    return out


def ensemble_stock(field, crew, launch, stock_params, runs=8, seed=0, clock_extra=0.0, speed_mult=1.0, launches=None):
    """The mean of `runs` engine-rs harvests, each with the tiles' stock sampled from stock_params ({index: (cap, regrow/h,
    takes/h or 0)}, stock_model) and its own launch of `launches` (default: the launch itself every time).
    Returns means: collected {res: units}, bp (total build points), gold, bounces [n], took [n], bp_by [n]."""
    launches = launches or [launch] * runs
    P = pack(field, crew, None, clock_extra, speed_mult)
    jobs = [(lx, ax, ay, seed * 1000 + k, held_of(sample_stock(stock_params, random.Random(seed * 1000 + k + 1)), P.held))
            for k, (lx, (ax, ay)) in enumerate(launches)]
    return aggregate_runs(field.res, field.n, [r for r, _ in run_many(P, jobs)])


FORECAST_KEYS = ("gold", "wheat", "wood", "stone", "gem", "bp", "completed")


def quantile(vals, p):
    """The p-quantile of vals by linear interpolation between order statistics (numpy's default)."""
    v = sorted(vals)
    if not v:
        return 0.0
    h = (len(v) - 1) * p
    lo = int(h)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (h - lo)


def run_metrics(field, P, r):
    """One run's totals: gold, units per resource, build points, buildings completed (indices)."""
    out = {"gold": r[3], "bp": sum(r[2]), "wheat": 0, "wood": 0, "stone": 0, "gem": 0}
    for i in range(field.n):
        if r[1][i] and field.res[i]:
            k = field.res[i][1:].lower()
            out[k] = out.get(k, 0) + r[1][i]
    done = [i for i in range(field.n) if P.need[i] > 0 and P.bps[i] and r[2][i] >= P.need[i]]
    out["completed"] = len(done)
    out["done"] = done
    return out


def forecast(field, crew, launch, stock=None, runs=64, seed=0, clock_extra=0.0, speed_mult=1.0, launches=None):
    """What one harvest gives, as ranges: `runs` harvests at `launch` (or at each of `launches`) with the tiles'
    stock `stock` ({index: units}, e.g. project_stock), each run with its own seed (Gold Mine rolls and frame times:
    the game's Random.Range is never seeded from the save and its frame time varies). Returns {key: {median, p10,
    p90, mean}} for FORECAST_KEYS plus 'done_share' {index: share of runs that completed it} and 'runs'."""
    P = pack(field, crew, stock, clock_extra, speed_mult)
    ls = launches or [launch] * runs
    rows = [run_metrics(field, P, r) for r, _ in run_many(P, [(lx, ax, ay, seed * 100003 + k, list(P.held))
                                                              for k, (lx, (ax, ay)) in enumerate(ls)])]
    out = {"runs": len(rows)}
    for key in FORECAST_KEYS:
        vals = [r[key] for r in rows]
        out[key] = {"median": quantile(vals, 0.5), "p10": quantile(vals, 0.1), "p90": quantile(vals, 0.9),
                    "mean": sum(vals) / len(vals)}
    share = {}
    for r in rows:
        for i in r["done"]:
            share[i] = share.get(i, 0) + 1 / len(rows)
    out["done_share"] = share
    return out


def fmt_range(q, nd=0):
    """'median [p10-p90]' of a forecast entry."""
    f = f"{{:.{nd}f}}"
    if abs(q["p90"] - q["p10"]) < 10 ** -nd / 2:
        return f.format(q["median"])
    return f"{f.format(q['median'])} [{f.format(q['p10'])}-{f.format(q['p90'])}]"


def aggregate_runs(res, n, results):
    """ensemble_stock's means over the runs' results (bounces, took, bp, gold, ...) in the order given: the same
    float operations in the same order, so a mean assembled from reused runs equals a fresh ensemble bit for bit.
    hit: per building, the share of the runs that bounced on it (wheat: touched it) at least once."""
    acc_b, acc_t, acc_p, acc_h = [0.0] * n, [0.0] * n, [0.0] * n, [0] * n
    gold = 0.0
    for r in results:
        for i in range(n):
            acc_b[i] += r[0][i]
            acc_t[i] += r[1][i]
            acc_p[i] += r[2][i]
            if r[0][i] > 0:
                acc_h[i] += 1
        gold += r[3]
    m = len(results)
    coll = {}
    for i in range(n):
        if acc_t[i]:
            coll[res[i]] = coll.get(res[i], 0.0) + acc_t[i] / m
    return {"collected": coll, "bp": sum(acc_p) / m, "gold": gold / m, "bounces": [v / m for v in acc_b],
            "took": [v / m for v in acc_t], "bp_by": [v / m for v in acc_p], "runs": m,
            "hit": [v / m for v in acc_h]}


def first_hits(field, crew, launch, stock=None, count=3):
    """Names of the first `count` things the first worker bounces on ('wall', 'bottom' or a layout name), in an engine-rs
    harvest."""
    P = pack(field, crew[:1], stock)
    _, log = run_many(P, [(launch[0], launch[1][0], launch[1][1], 0, list(P.held))], log=True)[0]
    hits = [e[3] for e in log if e[0] == "at"][:count]
    return ["bottom" if s == BOTTOM else "wall" if s < 0 else field.name[s] for s in hits]


PREVIEW_RANGE = 99.0    # BallPreview.GetRCHit: Physics2D.RaycastNonAlloc over 99 world units
PREVIEW_NO_HIT = 2.0    # no second hit: the BounceLine is 2 units of the reflected direction
PREVIEW_RED_STUB = 1.0  # a red preview's BounceLine: 1 unit of the reflected direction
PREVIEW_RED_Y = -0.5    # a first hit below this (on a face looking straight down) makes the preview red


def preview_polyline(P, x, aim, alive=None):
    """The game's aim preview for a launch from x (world) along aim (a vector or an angle in degrees), as
    BallPreview.SetAimDirWorker (data/raw/cpp2il, BallPreview.txt) draws it: StartLine from the launcher to the first
    raycast hit; BounceLine from that hit along the reflected direction to the second hit (none: 2 units). When the
    first hit is below y -0.5 (the bottom wall's face: right at the launcher) on a face that looks straight down
    (normal y < 0, |normal x| <= 0.1) the preview turns red (0.9, 0.3, 0.3), input is disabled, and the BounceLine is
    a 1-unit stub. (A flat bottom face higher up is an ordinary white preview: 15:30 on 2 Dec hit one and launched.) Uses raycast_pack (the
    harvest's own raycast, the first worker of P). Returns {"pts": [(x, y) world, ...], "shapes": [shape per hit],
    "normals": [...], "red": bool}."""
    if not isinstance(aim, (tuple, list)):
        aim = (math.cos(math.radians(aim)), math.sin(math.radians(aim)))
    if alive is None:
        alive = [1 if (P.kind[i] in (1, 2)) and (P.res[i] == 0 or P.held[i] > 0) else 0 for i in range(P.n)]
    an = math.hypot(aim[0], aim[1])
    dx, dy = aim[0] / an, aim[1] / an
    X, Y = x, P.player_y
    out = {"pts": [(X, Y)], "shapes": [], "normals": [], "red": False}
    h = raycast_pack(P, alive, X, Y, dx, dy, PREVIEW_RANGE)
    if h is None:
        out["pts"].append((X + dx * PREVIEW_RANGE, Y + dy * PREVIEW_RANGE))
        return out
    th, nx, ny, s = h
    hx, hy = X + dx * th, Y + dy * th
    out["pts"].append((hx, hy))
    out["shapes"].append(s)
    out["normals"].append((nx, ny))
    d2 = dx * nx + dy * ny
    rx, ry = dx - 2 * d2 * nx, dy - 2 * d2 * ny
    rn = math.hypot(rx, ry)
    rx, ry = rx / rn, ry / rn
    if hy < PREVIEW_RED_Y and ny < 0 and abs(nx) <= 0.1:
        out["red"] = True
        out["pts"].append((hx + rx * PREVIEW_RED_STUB, hy + ry * PREVIEW_RED_STUB))
        return out
    h2 = raycast_pack(P, alive, hx + rx * SKIN, hy + ry * SKIN, rx, ry, PREVIEW_RANGE)
    if h2 is None:
        out["pts"].append((hx + rx * PREVIEW_NO_HIT, hy + ry * PREVIEW_NO_HIT))
    else:
        ex, ey = hx + rx * (h2[0] + SKIN), hy + ry * (h2[0] + SKIN)
        out["pts"].append((ex, ey))
        out["shapes"].append(h2[3])
        out["normals"].append((h2[1], h2[2]))
        # A BounceLine that runs below the bottom face (inside the BottomCollider, which a ray started there ignores)
        # ends on the simulator's grid edge, which the game has no collider for: its line goes on into the pit until
        # the pit's cliffs or props stop it (3 Dec 07:00: 2 units farther; 07:22: 0.5 unit short of the grid edge, at
        # the left cliff). Where it ends is not known, only its direction (read_bent treats it as open).
        out["open_end"] = h2[3] == WALL and ey < BOTTOM_Y
    return out


POCKET_BOX = 2 * TILE   # a worker whose bounces stay inside a box this size is trapped in a pocket
POCKET_SECS = 4.0       # ... for longer than this (seconds of harvest clock)


def pocket_spans(log, nw, box=POCKET_BOX):
    """Per worker (seconds, t0, t1, shapes): the longest stretch of a harvest (run_many log) in which every bounce of
    that worker stays inside a box x box square, and the shapes it bounced on then. A worker trapped in a pocket
    (harvest 6, 2 December: the Guild Hall's circle, Boulder #8, the Diplomacy Hall and the bottom wall) bounces
    dozens of times a second in one spot until the clock ends."""
    from collections import deque
    pts = [[] for _ in range(nw)]
    for ev in log:
        if ev[0] == "at":
            pts[ev[2]].append((ev[1], ev[4], ev[5], ev[3]))
    out = []
    for p in pts:
        best = (0.0, 0.0, 0.0, ())
        qs = [(deque(), 1, True), (deque(), 1, False), (deque(), 2, True), (deque(), 2, False)]
        i = 0
        for j in range(len(p)):
            for q, key, low in qs:
                while q and ((p[q[-1]][key] >= p[j][key]) if low else (p[q[-1]][key] <= p[j][key])):
                    q.pop()
                q.append(j)
            while (p[qs[1][0][0]][1] - p[qs[0][0][0]][1] > box or p[qs[3][0][0]][2] - p[qs[2][0][0]][2] > box):
                i += 1
                for q, _, _ in qs:
                    while q and q[0] < i:
                        q.popleft()
            if p[j][0] - p[i][0] > best[0]:
                best = (p[j][0] - p[i][0], p[i][0], p[j][0], tuple(sorted({e[3] for e in p[i:j + 1]})))
        out.append(best)
    return out


def raycast_pack(P, alive, x, y, dx, dy, dist):
    """One ray cast in the town: (t, nx, ny, shape) or None."""
    h = _dda(P, alive, x, y, dx, dy, dist)
    # (from exactly on the floor's face the floor does not stop the ray: engine-rs harvest.rs raycast_pack, Box2D)
    if y > P.bottom_top and dy < 0:
        tb = (P.bottom_top - y) / dy
        if tb <= dist and (h is None or tb < h[0]):
            return tb, 0.0, 1.0, BOTTOM
    return h


def _dda(P, alive, x, y, dx, dy, dist):
    """The grid part of raycast_pack (buildings, circles reaching into other cells, walls)."""
    cx = math.floor(x / TILE + 0.5)
    cy = math.floor(y / TILE + 0.5)
    sx = 1 if dx > 0 else -1 if dx < 0 else 0
    sy = 1 if dy > 0 else -1 if dy < 0 else 0
    tmx = ((cx + 0.5 * sx) * TILE - x) / dx if sx else 1e300
    tmy = ((cy + 0.5 * sy) * TILE - y) / dy if sy else 1e300
    tdx = TILE / abs(dx) if sx else 1e300
    tdy = TILE / abs(dy) if sy else 1e300
    t_in, axis, first = 0.0, 0, True

    def circ(s, t_in, t_out):
        ox, oy, r = x - P.cx[s], y - P.cy[s], P.cr[s]
        bq = ox * dx + oy * dy
        disc = bq * bq - (ox * ox + oy * oy - r * r)
        if disc >= 0:
            tt = -bq - math.sqrt(disc)
            if 0 <= tt and t_in - 1e-9 <= tt <= min(t_out, dist):
                return tt, (x + dx * tt - P.cx[s]) / r, (y + dy * tt - P.cy[s]) / r, s
        return None
    while t_in <= dist:
        gx, gy = cx - P.gx0, cy - P.gy0
        inside = 0 <= gx < P.gw and 0 <= gy < P.gh
        s = P.grid[gy * P.gw + gx] if inside else WALL
        o = P.ov[gy * P.gw + gx] if inside else -1
        t_out = min(tmx, tmy)
        h = None
        if s != EMPTY and (s < 0 or alive[s]):
            if s >= 0 and P.kind[s] == 2:
                h = circ(s, t_in, t_out)
            elif not first:
                h = (t_in, -sx, 0.0, s) if axis == 1 else (t_in, 0.0, -sy, s)
        if o >= 0 and o != s and alive[o]:
            h2 = circ(o, t_in, t_out)
            if h2 is not None and (h is None or h2[0] < h[0]):
                h = h2
        if h is not None:
            return h
        first = False
        if tmx < tmy:
            t_in, tmx, cx, axis = tmx, tmx + tdx, cx + sx, 1
        else:
            t_in, tmy, cy, axis = tmy, tmy + tdy, cy + sy, 2
    return None


H5_FIXTURE = "data/fixtures/save-2dec-pre-harvest5.json"   # the town as written before harvest 5 (2 Dec 15:54)
H5_LAUNCH = (24.28359603881836, (0.29433849453926086, 0.9557012915611267))  # harvest 5 as the game recorded it


# ---------------------------------------------------------------- CLI


def stock_model(L, tiles, stage_mask=None):
    """{layout index: (cap, regrow per hour, takes per hour by idle harvesters)} for every resource tile, from the
    economy model (economy.evaluate); stage_mask: count planned buildings as built when given."""
    import layout as lay
    rel = lay.relations(L, tiles, lay.launch_params(), build_all=stage_mask is not None, V=False)
    out = {}
    for p in rel["economy"]["per_tile"]:
        i = p["i"]
        if stage_mask is not None and not stage_mask >> i & 1:
            continue
        drained = p["draw_h"] >= p["regrow_h"] and p.get("freq_h")
        out[i] = (p["stock_cap"], p["regrow_h"], p["freq_h"] if drained else 0.0)
    return out


def sample_stock(model, rnd=None):
    """{index: units} at a harvest start. A tile no idle harvester drains holds its stock cap: full, or what it
    regrew since the previous harvest. That regrowth can be fractional (Villa wheat at 25/h under a home drawing 24/h:
    0.535 units at 1.87 harvests/h), so a fractional cap c is rounded stochastically, floor(c + u) with u uniform in
    [0, 1): c's integer part, plus one with probability c's fraction, so the mean over runs stays c (truncating it gave
    0 in every run). A drained tile was last emptied a uniform random fraction u of the gap between takes ago and holds
    floor(regrowth x u x gap) units, at most its capacity. Each random tile takes the next rnd.random() in model
    order (rnd None: u = 1/2, the mean phase)."""
    out = {}
    for i, (cap, g, f) in model.items():
        if not f:
            out[i] = cap if int(cap) == cap else int(cap + (0.5 if rnd is None else rnd.random()))
        else:
            u = 0.5 if rnd is None else rnd.random()
            out[i] = min(cap, int(g * u / f))
    return out


def steady_stock(L, tiles, stage_mask=None):
    """sample_stock at the mean phase."""
    return sample_stock(stock_model(L, tiles, stage_mask))


def stock_from_save(L, save):
    """{layout index: units} the save records (BuildingInst.HeldResources): what the tiles hold right now."""
    held = {b["id"]: b.get("held_resources") or {} for b in save["buildings"]}
    out = {}
    for i, b in enumerate(L):
        r = RES_OF.get(b.type)
        if r and b.id in held:
            out[i] = held[b.id].get(r, 0)
    return out


def idle_plan(L, save, stage_mask=None):
    """The town's idle tick, per building index of L: tiles {i: [res, timer target s, capacity]} (regrowth timer
    with the booster in range: BuildingInst.GetTaskTgtSecs = RoundToInt(base / (1 + speed))) and harvesters
    [(i, res, units per visit, timer target s, [tile indices in range])] (Farm / Lumberyard / Stone Mine with a
    worker, houses whose resident has the ability; economy.py's rules, only what is active now)."""
    import layout as lay
    src = lay.sources(L)
    M = lay.model(L, src)
    bm = M["b"]
    built = [stage_mask is None or stage_mask >> i & 1 for i in range(len(L))]
    tiles, harv, boost = {}, [], {}
    for i, m in enumerate(bm):
        if "tile" in m and built[i]:
            res, tts0, cap = m["tile"]
            tiles[i] = [res, tts0, cap]
    for i, kind, cand, _ in src:
        if not built[i]:
            continue
        hit = [j for j in range(len(L)) if cand >> j & 1 and built[j] and lay.in_range(L[i], L[j])]
        if kind in ("ws", "house"):
            res, s, secs, w = bm[i]["harv"]
            if w >= 1.0 and secs:
                harv.append((i, res, s, int(secs), [j for j in hit if j in tiles]))
        elif kind == "regrow":
            res, bonus, w = bm[i]["boost"]
            if w >= 1.0 and bonus > 0 and L[i].state != "kScaffold":   # a scaffold boosts nothing until built
                for j in hit:
                    if j in tiles and tiles[j][0] == res:
                        boost[j] = max(boost.get(j, 0.0), bonus)
    for j, bonus in boost.items():
        tiles[j][1] = max(round(tiles[j][1] / (1.0 + bonus)), 1)
    return tiles, harv


def project_stock(L, save, secs, offline=0, stage_mask=None, detail=False):
    """{layout index: units} the resource tiles hold `secs` town seconds after the save was written, `offline`
    seconds of which (at the start) the game was closed. Exact under the game's idle rules (notes/economy-model.md):
    WorldTimeMgr gives every building AddTaskSecs(1) each second, in the town's building order. A tile below its
    capacity runs its timer (the save's CurTaskSecs) and gains 1 unit at its target, the timer back at 0; a full tile's
    timer stands still. A harvester's timer runs too; at its target it takes min(units, held) from every tile of its
    resource in range that holds at least 1. Offline (game closed): tiles regrow, harvesters stand still.
    The save is written only after a MarkMetaDirty (building, moving, assigning, the end of a harvest, a new day)
    or on quitting, at most every 5 s (SaveMgr.LateUpdate), so its stock is from that moment, not from the launch."""
    tiles, harv = idle_plan(L, save, stage_mask)
    by_id = {b["id"]: b for b in save["buildings"]}
    held, timer = {}, {}
    for i, (res, _, cap) in tiles.items():
        sb = by_id.get(L[i].id) or {}
        held[i] = min(cap, (sb.get("held_resources") or {}).get(res, cap) if sb else cap)
        timer[i] = int(sb.get("cur_task_secs") or 0)
    htimer = {h[0]: int((by_id.get(L[h[0]].id) or {}).get("cur_task_secs") or 0) for h in harv}
    took = {h[0]: 0 for h in harv}
    # a scaffold has no active task (BuildingInst.HasActiveTask is false for CurState kScaffold): no regrowth, no visits
    order = sorted(i for i in set(tiles) | set(htimer) if L[i].state != "kScaffold")
    hmap = {h[0]: h for h in harv}
    for sec in range(int(secs)):
        town = sec >= offline
        for i in order:
            if i in tiles:
                res, tgt, cap = tiles[i]
                if held[i] < cap:
                    timer[i] += 1
                    if timer[i] >= tgt:
                        held[i] += 1
                        timer[i] = 0
            if town and i in hmap:
                _, res, s, tgt, reach = hmap[i]
                htimer[i] += 1
                if htimer[i] >= tgt:
                    htimer[i] = 0
                    for j in reach:
                        if tiles[j][0] == res and held[j] >= 1:
                            a = s if s < held[j] else held[j]
                            held[j] -= a
                            took[i] += a
    if detail:
        return held, {"tiles": tiles, "harvesters": harv, "timer": timer, "htimer": htimer, "took": took}
    return held
