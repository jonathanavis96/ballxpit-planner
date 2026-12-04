#!/usr/bin/env python3
"""BALL x PIT harvest simulator: where the launched workers go, what they bounce on, what they collect and build.

    python3 tools/harvest_sim.py                       # the save's town, its last launch, one harvest, summary
    python3 tools/harvest_sim.py --runs 16 --json      # ensemble over launch jitter, machine-readable
    python3 tools/harvest_sim.py --png data/harvest-sim.png   # the paths drawn on the town map

API (deterministic for a given seed; see harvest_api() below for the shapes):

    import harvest_sim as hs
    field = hs.Field(layout, tiles, save, stage_mask=None, opts=None)   # static geometry + per-building rules
    crew  = hs.crew_from_save(save, field)                              # who is launched, in which order
    res   = hs.simulate(field, crew, launch=(x, (ax, ay)), stock=None, seed=0)
    ens   = hs.ensemble(field, crew, launch, runs=8, seed=0)            # mean over jittered launches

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
  - The simulator: dt = 1 / fps per frame, each frame x (1 + frame_jitter x u), u from a splitmix64 stream seeded
    with (run seed XOR FRAME_SALT) (DEFAULT_OPTS: 230 fps, +-10 %). The raycast movement does not depend on the
    frame length, only the launch spacing and the clock's end are quantised by it, so a harvest that does not
    trap the workers gives nearly the same totals at 60 or 230 fps; a pocket (harvest 6) is chaotic and frame times
    spread its result (tools/replay.py --frames).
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
import argparse
import hashlib
import itertools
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
LAUNCH_GAP = 0.3            # _LaunchWorkers: one worker every 0.3 s
BASE_SPEED = 5.0            # CalculateBonuses: WorkerMoveSpeed = 5 x WorkerMoveSpeedMult
ACCEL = 0.2                 # InitWorker: Acceleration, added per bounce
MAX_SPEED = 100.0           # MoveBalls: speed cap
PICKUP = 0.125              # InitWorker: PickupRange (+ 0.5 per Long Sickle level)
SKIN = 0.001                # MoveBalls: put 0.001 past the hit point along the new aim
MAX_SUBSTEPS = 10           # MoveBalls: at most 10 raycasts per worker per frame
WHEAT_BOX = 0.9             # RefreshCollider: wheat (resource type 1) box = tile size x 0.9
MASTER_SECS = 0.2           # WorkerHarvestResource: + 0.2 s x Master level per take
MASTER_MAX = 20             # IncreaseHarvestClock: at most 20 adds per character and resource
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

FRAME_SALT = 0xD1B54A32D192ED03  # frame-time stream: splitmix64 seeded with (run seed XOR this), apart from the gold rolls

DEFAULT_OPTS = {
    "fps": 230,             # frames per second: the game moves the workers by each frame's own delta (see the header)
    "frame_jitter": 0.1,    # each frame lasts (1 / fps) x (1 + this x u), u uniform in [-1, 1) from the run's seed
    "player_y": None,       # PlayerY; default (min row - 1) x 1.125 + 0.28125 (BaseGridMgr.RefreshBoardValues)
    "jitter_x": 0.15,       # ensemble(): launch x spread (world units, uniform +-)
    "jitter_deg": 1.0,      # ensemble(): aim spread (degrees, uniform +-)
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


def partial_circle(t):
    """A circle building whose footprint does not fill its tile_size box (its circle reaches other cells)."""
    rec = B[t]
    ts = rec.get("tile_size") or [1, 1]
    return rec.get("collider_type") == 2 and len(_footprint_n(t)) < ts[0] * ts[1]


def _footprint_n(t):
    import layout as lay
    return lay.footprint(t, 0)[0]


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
        # circle by 0.0625 and the pocket holds them). The raycast tests it as a plane (run_py, raycast_pack).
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


# ---------------------------------------------------------------- packed harvest (shared by Python and C)
#
# pack() turns a Field, a crew and a stock into flat arrays; run_py() and the C core (harvest_core.c) run the same
# loop on them with the same floating-point operations in the same order, so they return identical results
# (selftest checks it). Shape codes in the grid: >= 0 layout index, WALL -1, BOTTOM -2, EMPTY -9.

EMPTY = -9
RCODE = {"kWheat": 1, "kWood": 2, "kStone": 3, "kGem": 4}
RNAME = {v: k for k, v in RCODE.items()}
EFF = {"mine": 1, "haunt": 2, "monk": 3, "fort": 4}


class Pack:
    __slots__ = ("gx0", "gy0", "gw", "gh", "grid", "n", "kind", "cx", "cy", "cr", "bx0", "by0", "bx1", "by1",
                 "res", "held", "bps", "need", "eff", "ea", "el", "ex", "eff1", "ea1", "el1", "ex1", "rk1",
                 "f_off", "f_tg", "w_off", "w_idx", "ov", "nw", "w_speed", "w_mult", "town_mult", "w_pick", "w_fast", "w_mast", "w_build", "w_pierce", "clock0", "dt", "jit",
                 "bottom_top", "player_y", "top", "left", "right", "chars", "_cargs",
                 "ly", "own", "mini", "b0", "src", "def_key")


def pack(field, crew, stock=None, clock_extra=0.0, speed_mult=1.0):
    """Flat arrays for run_py / the C core. stock: {layout index: units} (default: full)."""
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
    P.dt = 1.0 / field.opts["fps"]
    P.jit = float(field.opts.get("frame_jitter") or 0.0)
    P.bottom_top, P.player_y = field.bottom_top, field.player_y
    P.top, P.left, P.right = field.oob_top, field.oob_left, field.oob_right
    # a main harvest: launched from PlayerY, no own building, every bounce count from 0 (mini_pack changes these)
    P.ly, P.own, P.mini, P.b0 = field.player_y, -1, 0, [0] * n
    return P



def wheat_region(box, gx0, gy0, gw, gh):
    """Grid indices (pack frame) whose pickup lookup lists a wheat field with this pickup box (Field.wheat_cells)."""
    x0, y0, x1, y1 = box
    r = 0.125 + 2.0
    out = []
    for x in range(math.floor((x0 - r) / TILE + 0.5), math.floor((x1 + r) / TILE + 0.5) + 1):
        for y in range(math.floor((y0 - r) / TILE + 0.5), math.floor((y1 + r) / TILE + 0.5) + 1):
            gx, gy = x - gx0, y - gy0
            if 0 <= gx < gw and 0 <= gy < gh:
                out.append(gy * gw + gx)
    return out


class PackBuilder:
    """pack(Field(L, ...), crew, None, clock_extra, speed_mult) for the same buildings at other positions, without
    rebuilding the Field: everything that does not depend on positions (walls, kinds, resources, effects, crew) is
    kept, the grid, circle centres, wheat boxes and lists and Iron Fortress targets are redone. build(L) equals a fresh
    pack field for field (selftest), and its ctypes arrays of the fixed parts are shared."""

    def __init__(self, field, crew, clock_extra=0.0, speed_mult=1.0):
        P0 = pack(field, crew, None, clock_extra, speed_mult)
        self.P0, self.field = P0, field
        gw, gh = P0.gw, P0.gh
        self.base_grid = [EMPTY] * (gw * gh)
        for (x, y), sh in field.cells.items():
            gx, gy = x - P0.gx0, y - P0.gy0
            if sh < 0 and 0 <= gx < gw and 0 <= gy < gh:
                self.base_grid[gy * gw + gx] = sh
        self.solid = [i for i in range(field.n) if field.kind[i] in ("sq", "circ")]
        self.circ = [i for i in range(field.n) if field.kind[i] == "circ"]
        self.ovb = [i for i in self.circ if partial_circle(field.L[i].type)]
        self._ovmemo = {}
        self.wheat = list(field.wheat)
        self.forts = [i for i in range(field.n) if any(e and e[0] == "fort" for e in (field.effect[i],
                                                                                         field.effect1[i]))]
        self.bp_targets = [j for j in range(field.n) if field.bp_state[j]]
        self._static = None
        self._wreg = {}

    def wheat_cells_of(self, b):
        """Pack grid indices whose pickup lookup lists wheat field b (memoised by type and position)."""
        k = (b.type, b.x, b.y, b.rot)
        r = self._wreg.get(k)
        if r is None:
            cx, cy = b.centre()
            w, h = b.size()
            hx, hy = w * WHEAT_BOX / 2, h * WHEAT_BOX / 2
            r = self._wreg[k] = wheat_region((cx - hx, cy - hy, cx + hx, cy + hy), self.P0.gx0, self.P0.gy0,
                                             self.P0.gw, self.P0.gh)
        return r

    def overlay_of(self, b):
        """Pack grid indices of circle_overlay_cells(b) (memoised by type and position)."""
        k = (b.type, b.x, b.y, b.rot)
        r = self._ovmemo.get(k)
        if r is None:
            P0 = self.P0
            cx, cy = b.centre()
            r = self._ovmemo[k] = [(y - P0.gy0) * P0.gw + (x - P0.gx0) for (x, y) in
                                   circle_overlay_cells(b, (cx, cy, B[b.type]["tile_size"][0] * HALF))
                                   if 0 <= x - P0.gx0 < P0.gw and 0 <= y - P0.gy0 < P0.gh]
        return r

    def _cells(self, b):
        """Pack grid indices of b's cells (memoised by type and position)."""
        k = (b.type, b.x, b.y, b.rot)
        r = self._cell_memo.get(k)
        if r is None:
            P0 = self.P0
            r = self._cell_memo[k] = [(y - P0.gy0) * P0.gw + (x - P0.gx0) for (x, y) in b.cells()
                                      if 0 <= x - P0.gx0 < P0.gw and 0 <= y - P0.gy0 < P0.gh]
        return r

    def build(self, L):
        import array
        import ctypes
        import layout as lay
        P0 = self.P0
        if not hasattr(self, "_cell_memo"):
            self._cell_memo = {}
            self._static = _c_args(P0)
        P = Pack()
        for k in Pack.__slots__:
            setattr(P, k, getattr(P0, k))
        P.src = P.def_key = None  # (another layout than P0's: run_many needs a Pack of pack())
        gw, gh = P0.gw, P0.gh
        grid = list(self.base_grid)
        for i in self.solid:
            for c in self._cells(L[i]):
                grid[c] = i
        P.grid = grid
        c = dict(self._static)

        def ints(v):
            a = array.array("i", v) if v else array.array("i", [0])
            return (ctypes.c_int * len(a)).from_buffer(a)

        def dbls(v):
            a = array.array("d", v) if v else array.array("d", [0.0])
            return (ctypes.c_double * len(a)).from_buffer(a)
        c["grid"] = ints(grid)
        if self.ovb:
            ov = [-1] * (gw * gh)
            for i in self.ovb:
                for q in self.overlay_of(L[i]):
                    if ov[q] < 0:
                        ov[q] = i
            P.ov = ov
            c["ov"] = ints(ov)
        if self.circ:
            P.cx, P.cy = list(P0.cx), list(P0.cy)
            for i in self.circ:
                P.cx[i], P.cy[i] = L[i].centre()
            c["cx"], c["cy"] = dbls(P.cx), dbls(P.cy)
        if self.wheat:
            P.bx0, P.by0, P.bx1, P.by1 = list(P0.bx0), list(P0.by0), list(P0.bx1), list(P0.by1)
            lists = {}
            for i in self.wheat:
                b = L[i]
                cx, cy = b.centre()
                w, h = b.size()
                hx, hy = w * WHEAT_BOX / 2, h * WHEAT_BOX / 2
                P.bx0[i], P.by0[i], P.bx1[i], P.by1[i] = (cx - hx, cy - hy, cx + hx, cy + hy)
                for q in self.wheat_cells_of(b):
                    lists.setdefault(q, []).append(i)
            counts = [0] * (gw * gh)
            w_idx = []
            for q in sorted(lists):
                counts[q] = len(lists[q])
                w_idx += lists[q]
            P.w_off = [0] + list(itertools.accumulate(counts))
            P.w_idx = w_idx
            for k in ("bx0", "by0", "bx1", "by1"):
                c[k] = dbls(getattr(P, k))
            c["w_off"], c["w_idx"] = ints(P.w_off), ints(P.w_idx)
        if self.forts:
            f_off, f_tg = [0], []
            for i in range(P0.n):
                if i in self.forts:
                    f_tg += [j for j in self.bp_targets if j != i and lay.in_range(L[i], L[j])]
                f_off.append(len(f_tg))
            P.f_off, P.f_tg = f_off, f_tg
            c["f_off"], c["f_tg"] = ints(f_off), ints(f_tg)
        P._cargs = c
        return P


class StockDraws:
    """sample_stock(stock_params, random.Random(seed * 1000 + k + 1)) for run k without seeding a generator per run:
    the j-th drained tile of run k takes the j-th random() of that seed, drawn once and kept. held(params, k, base)
    is P.held as ensemble_stock sets it (bit-identical: the same operations on the same numbers)."""

    def __init__(self, seed=0):
        self.seed = seed
        self.u = {}

    def draws(self, k, need):
        u = self.u.get(k)
        if u is None or len(u) < need:
            rnd = random.Random(self.seed * 1000 + k + 1)
            u = self.u[k] = [rnd.random() for _ in range(max(need, 64))]
        return u

    def held(self, params, k, base_held):
        out = list(base_held)
        u = self.draws(k, len(params))
        j = 0
        for i, (cap, g, f) in params.items():
            if not f:
                v = int(cap)
                if v != cap:  # fractional regrowth since the last harvest: stochastic rounding (sample_stock)
                    v = int(cap + u[j])
                    j += 1
            else:
                v = min(cap, int(g * u[j] / f))
                j += 1
            out[i] = max(0, int(v))
        return out

M64 = (1 << 64) - 1


def _splitmix(state):
    """(new state, 64-bit output): splitmix64, the same in the C core."""
    state = (state + 0x9E3779B97F4A7C15) & M64
    z = state
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return state, z ^ (z >> 31)


def run_py(P, lx, ax, ay, seed=0, trace=False, seen=None, log=None, frames=None):
    """The harvest loop on a Pack (reference implementation of harvest_core.c). Returns
    (bounces, took, bp, gold, wall_bounces, duration, ends, paths). seen: a list that receives [ray cells, pickup
    cells, shapes] as bit sets (Python ints) of what the harvest read (see run_seen). log: a list that receives
    ('launch', t, worker, speed), ('hit', t, worker, shape), ('at', t, worker, shape, x, y) (every bounce, walls
    included, with the position after it), ('complete', t, shape), ('fort', t, worker, fortress, target, points)
    (build points an Iron Fortress bounce gave a site in its range) and ('take', t, worker, shape, units, bounces)
    (resource units taken, by a bounce or a wheat pickup, with the worker's bounce count so far) events (tests, pocket
    check, fortress_check, tools/trace_check.py). frames: the game's own frame times (seconds, from the first launch's
    frame on: a memory trace, helper/memtrace.py) used in place of 1 / fps and its jitter while they last (Python
    only; the C core and Rust do not take them yet)."""
    if RUST["bin"]:
        raise RuntimeError("Python's frozen simulator in an engine-rs run (3 Dec: Rust only)")
    n = P.n
    s_ray = s_pick = s_shape = 0
    gx0, gy0, gw, gh, grid, ovl = P.gx0, P.gy0, P.gw, P.gh, P.grid, P.ov
    kind, res, held = P.kind, P.res, list(P.held)
    alive = [1 if (kind[i] == 1 or kind[i] == 2) and (res[i] == 0 or held[i] > 0) else 0 for i in range(n)]
    need = list(P.need)
    bst = list(P.bps)      # scaffold / upgrade state now (0 once complete)
    done = [0] * n         # completed during this harvest: its effect is now eff1 / ea1 / el1 / ex1
    town_mult = P.town_mult
    rk_on = False          # a Road Keeper completed: later launches use BASE_SPEED x town_mult x w_mult

    def complete(j):
        """BuildingInst.AddUpgradePts reached GetUpgradeTgt: SetState(kNormal) (same collider, same layer), points
        past the target are lost, an upgrade's level goes up, CalculateBonuses runs."""
        nonlocal town_mult, rk_on
        bst[j] = 0
        done[j] = 1
        if log is not None:
            log.append(("complete", t, j))
        if P.rk1[j] != 0.0:
            town_mult = town_mult + P.rk1[j]
            rk_on = True
    bounces, took, bp = list(P.b0), [0] * n, [0] * n
    gold = 0
    wallb = 0
    rng = seed & M64
    frs = (seed ^ FRAME_SALT) & M64   # frame-time stream (P.jit > 0)
    jit = P.jit
    clock = P.clock0
    dt0 = P.dt
    an = math.sqrt(ax * ax + ay * ay)
    ax, ay = ax / an, ay / an
    nw = P.nw
    mast_n = [0] * (nw * 5)
    # balls: x, y, dx, dy, speed, flag77, touching(list), worker
    bx, by, bdx, bdy, bsp, bflag, btouch, bw = [], [], [], [], [], [], [], []
    ends = [0.0] * nw
    wb = [0] * nw          # bounces per worker
    wt = [0] * (nw * 5)    # units taken per worker and resource code
    paths = [[] for _ in range(nw)] if trace else None
    t = 0.0
    nxt = 0
    last = -999.0
    bt = P.bottom_top
    own, mini = P.own, P.mini
    nf = len(frames) if frames else 0
    fi = 0
    while True:
        # TimeMgr.MyUpdate 0x1803EF210: a frame shorter than the fixed step (1/60) runs ONE fixed update with that
        # frame's own delta, so MoveBalls (speed x TimeMgr._gameFixedDeltaTime) and the harvest clock
        # (RemainingHarvestSecs -= TimeMgr._gameDeltaTime, <_LaunchWorkers>d__52) both advance by the frame time
        if fi < nf:
            dt = frames[fi]
            fi += 1
        elif jit > 0.0:
            frs, z = _splitmix(frs)
            dt = dt0 * (1.0 + jit * ((z >> 11) * 1.1102230246251565e-16 * 2.0 - 1.0))
        else:
            dt = dt0
        if nxt < nw and t - last >= LAUNCH_GAP:
            bx.append(lx)
            by.append(P.ly)
            bdx.append(ax)
            bdy.append(ay)
            # BaseMgr.CreateWorker -> BallObj.InitWorker 0x1806BC5CF: Speed = BuildingMgr.WorkerMoveSpeed, read at
            # launch, so a Road Keeper completed earlier in this harvest speeds up the workers launched after it
            bsp.append(BASE_SPEED * town_mult * P.w_mult[nxt] if rk_on else P.w_speed[nxt])
            if log is not None:
                log.append(("launch", t, nxt, bsp[-1]))
            bflag.append(0)
            btouch.append([])
            bw.append(nxt)
            if trace:
                paths[nxt].append((lx, P.ly, t))
            last = t
            nxt += 1
        k = 0
        while k < len(bx):
            wi = bw[k]
            dist = bsp[k] * dt
            sub = 0
            removed = False
            while dist > 0 and sub < MAX_SUBSTEPS:
                x, y, dx, dy = bx[k], by[k], bdx[k], bdy[k]
                tx = x + dx * dist
                ty = y + dy * dist
                # ---- raycast (grid DDA)
                hit_s = EMPTY
                home = False
                th = hnx = hny = 0.0
                cx = math.floor(x / TILE + 0.5)
                cy = math.floor(y / TILE + 0.5)
                if dx > 0:
                    sx, tmx, tdx = 1, ((cx + 0.5) * TILE - x) / dx, TILE / dx
                elif dx < 0:
                    sx, tmx, tdx = -1, ((cx - 0.5) * TILE - x) / dx, -TILE / dx
                else:
                    sx, tmx, tdx = 0, 1e300, 1e300
                if dy > 0:
                    sy, tmy, tdy = 1, ((cy + 0.5) * TILE - y) / dy, TILE / dy
                elif dy < 0:
                    sy, tmy, tdy = -1, ((cy - 0.5) * TILE - y) / dy, -TILE / dy
                else:
                    sy, tmy, tdy = 0, 1e300, 1e300
                t_in = 0.0
                axis = 0
                first = True
                skipb = y < bt
                while t_in <= dist:
                    gx, gy = cx - gx0, cy - gy0
                    o = -1
                    if 0 <= gx < gw and 0 <= gy < gh:
                        s = grid[gy * gw + gx]
                        o = ovl[gy * gw + gx]
                        if seen is not None:
                            s_ray |= 1 << (gy * gw + gx)
                            if s >= 0:
                                s_shape |= 1 << s
                            if o >= 0:
                                s_shape |= 1 << o
                    else:
                        s = WALL
                    found = False
                    t_out = tmx if tmx < tmy else tmy
                    if s != EMPTY and (s < 0 or alive[s]):
                        if s >= 0 and kind[s] == 2:
                            ox = x - P.cx[s]
                            oy = y - P.cy[s]
                            r = P.cr[s]
                            bq = ox * dx + oy * dy
                            cq = ox * ox + oy * oy - r * r
                            disc = bq * bq - cq
                            if disc >= 0:
                                tt = -bq - math.sqrt(disc)
                                if tt >= 0 and tt >= t_in - 1e-9 and tt <= t_out and tt <= dist:
                                    hit_s, th = s, tt
                                    hnx = (x + dx * tt - P.cx[s]) / r
                                    hny = (y + dy * tt - P.cy[s]) / r
                                    found = True
                        elif not first:
                            hit_s, th = s, t_in
                            if axis == 1:
                                hnx, hny = -sx, 0.0
                            else:
                                hnx, hny = 0.0, -sy
                            found = True
                    if o >= 0 and o != s and alive[o]:
                        # a circle reaching into this cell from outside its footprint (circle_overlay_cells)
                        ox = x - P.cx[o]
                        oy = y - P.cy[o]
                        r = P.cr[o]
                        bq = ox * dx + oy * dy
                        cq = ox * ox + oy * oy - r * r
                        disc = bq * bq - cq
                        if disc >= 0:
                            tt = -bq - math.sqrt(disc)
                            if tt >= 0 and tt >= t_in - 1e-9 and tt <= t_out and tt <= dist and (not found or tt < th):
                                hit_s, th = o, tt
                                hnx = (x + dx * tt - P.cx[o]) / r
                                hny = (y + dy * tt - P.cy[o]) / r
                                found = True
                    if found:
                        break
                    first = False
                    if tmx < tmy:
                        t_in = tmx
                        tmx += tdx
                        cx += sx
                        axis = 1
                    else:
                        t_in = tmy
                        tmy += tdy
                        cy += sy
                        axis = 2
                # ---- the bottom wall: the plane y = bt, unless the ray starts below it (inside the collider)
                if not skipb and dy < 0:
                    tb = (bt - y) / dy
                    if tb <= dist and (hit_s == EMPTY or tb < th):
                        hit_s, th, hnx, hny = BOTTOM, tb, 0.0, 1.0
                # ---- hit handling
                if hit_s == EMPTY:
                    nx_, ny_ = tx, ty
                    dist = 0.0
                else:
                    s = hit_s
                    bounce = True
                    wb[wi] += 1
                    if s < 0:
                        wallb += 1
                    else:
                        if log is not None:
                            log.append(("hit", t, wi, s))
                        rc = res[s]
                        if rc:
                            if held[s] > 0:
                                amt = P.w_fast[wi * 5 + rc]
                                if amt > held[s]:
                                    amt = held[s]
                                held[s] -= amt
                                took[s] += amt
                                wt[wi * 5 + rc] += amt
                                if log is not None:
                                    log.append(("take", t, wi, s, amt, wb[wi]))
                                ml = P.w_mast[wi * 5 + rc]
                                if ml and not mini and mast_n[wi * 5 + rc] < MASTER_MAX:
                                    mast_n[wi * 5 + rc] += 1
                                    clock += MASTER_SECS * ml
                                if held[s] <= 0:
                                    alive[s] = 0
                            if P.w_pierce[wi * 5 + rc]:
                                bounce = False
                        else:
                            # BuildingInst.GetHitByWorker 0x1804B0610: an upgrade in progress takes its points and then
                            # its effect (at the new level if those points completed it); a scaffold only takes its
                            # points, and a completed one is an ordinary building from the next hit on.
                            st = bst[s]
                            if st:
                                add = P.w_build[wi]
                                if add > need[s]:
                                    add = need[s]
                                need[s] -= add
                                bp[s] += add
                                if need[s] <= 0:
                                    complete(s)
                            if done[s]:
                                e, ea_, el_, ex_ = P.eff1[s], P.ea1[s], P.el1[s], P.ex1[s]
                            else:
                                e, ea_, el_, ex_ = P.eff[s], P.ea[s], P.el[s], P.ex[s]
                            if e and st != 1:
                                if e == 1:
                                    if bounces[s] < el_:
                                        rng, z = _splitmix(rng)
                                        gold += 1 + z % int(ea_) + ex_
                                elif e == 2:
                                    if bounces[s] < el_:
                                        bsp[k] = bsp[k] * ea_
                                elif e == 3:
                                    if bounces[s] < el_ and not mini:
                                        clock += ea_
                                else:
                                    a_ = int(ea_)
                                    for j in P.f_tg[P.f_off[s]:P.f_off[s + 1]]:
                                        if bst[j]:
                                            add = a_ if a_ < need[j] else need[j]
                                            need[j] -= add
                                            bp[j] += add
                                            if log is not None:
                                                log.append(("fort", t, wi, s, j, add))
                                            if need[j] <= 0:
                                                complete(j)
                        bounces[s] += 1
                        if s == own:
                            home = True
                    if not bounce:
                        nx_, ny_ = tx, ty
                        dist = 0.0
                    else:
                        hx = x + dx * th
                        hy = y + dy * th
                        d2 = dx * hnx + dy * hny
                        rx = dx - 2 * d2 * hnx
                        ry = dy - 2 * d2 * hny
                        rn = math.sqrt(rx * rx + ry * ry)
                        rx, ry = rx / rn, ry / rn
                        bdx[k], bdy[k] = rx, ry
                        nx_ = hx + rx * SKIN
                        ny_ = hy + ry * SKIN
                        ex_, ey_ = nx_ - x, ny_ - y
                        dist -= math.sqrt(ex_ * ex_ + ey_ * ey_)
                        sp = bsp[k] + ACCEL
                        bsp[k] = sp if sp < MAX_SPEED else MAX_SPEED
                        bflag[k] = 1
                # ---- a mini-harvest worker that bounces on its own hut is removed (WorkerHitBuilding -> RemoveWorker)
                if home:
                    removed = True
                    ends[wi] = -t - 1e-9
                    if trace:
                        paths[wi].append((nx_, ny_, t))
                    break
                # ---- bounds (only while moving down)
                if bdy[k] < 0 and (ny_ < P.player_y or ny_ > P.top or nx_ < P.left or nx_ > P.right):
                    removed = True
                    ends[wi] = -t - 1e-9  # negative: returned before the clock ended
                    if trace:
                        paths[wi].append((nx_, ny_, t))
                    break
                # ---- wheat pickup at the position before this sub-step
                gx = math.floor(x / TILE + 0.5) - gx0
                gy = math.floor(y / TILE + 0.5) - gy0
                ci = gy * gw + gx if 0 <= gx < gw and 0 <= gy < gh else -1
                lo = P.w_off[ci] if ci >= 0 else 0
                hi = P.w_off[ci + 1] if ci >= 0 else 0
                if seen is not None and ci >= 0:
                    s_pick |= 1 << ci
                    for q in range(lo, hi):
                        s_shape |= 1 << P.w_idx[q]
                if lo < hi or btouch[k]:
                    pr = P.w_pick[wi]
                    now = []
                    for q in range(lo, hi):
                        i = P.w_idx[q]
                        qx = P.bx0[i] if x < P.bx0[i] else P.bx1[i] if x > P.bx1[i] else x
                        qy = P.by0[i] if y < P.by0[i] else P.by1[i] if y > P.by1[i] else y
                        if (x - qx) * (x - qx) + (y - qy) * (y - qy) <= pr * pr:
                            now.append(i)
                    old = btouch[k]
                    for i in now:
                        if i not in old or bflag[k]:
                            bounces[i] += 1  # wheat: pickup touches (counted even when the field is empty)
                            if held[i] > 0:
                                amt = P.w_fast[wi * 5 + 1]
                                if amt > held[i]:
                                    amt = held[i]
                                held[i] -= amt
                                took[i] += amt
                                wt[wi * 5 + 1] += amt
                                if log is not None:
                                    log.append(("take", t, wi, i, amt, wb[wi]))
                                ml = P.w_mast[wi * 5 + 1]
                                if ml and not mini and mast_n[wi * 5 + 1] < MASTER_MAX:
                                    mast_n[wi * 5 + 1] += 1
                                    clock += MASTER_SECS * ml
                            bflag[k] = 0
                    btouch[k] = now
                bx[k], by[k] = nx_, ny_
                if trace and hit_s != EMPTY:
                    paths[wi].append((nx_, ny_, t))
                if log is not None and hit_s != EMPTY:
                    log.append(("at", t, wi, hit_s, nx_, ny_))
                sub += 1
            if removed:
                for arr in (bx, by, bdx, bdy, bsp, bflag, btouch, bw):
                    arr.pop(k)
            else:
                k += 1
        t += dt
        clock -= dt
        if clock <= 0:
            for k in range(len(bx)):
                ends[bw[k]] = t
                if trace:
                    paths[bw[k]].append((bx[k], by[k], t))
            break
        if nxt >= nw and not bx:
            break
    if seen is not None:
        seen[:] = [s_ray, s_pick, s_shape]
    return bounces, took, bp, gold, wallb, t, ends, paths, wb, wt


_C = {"lib": None, "tried": False}


def _core():
    """The C core (tools/harvest_core.c), built on first use into tools/build/ with the system C compiler; None when
    it cannot be built (the Python loop is used then)."""
    if _C["tried"]:
        return _C["lib"]
    _C["tried"] = True
    if os.environ.get("HARVEST_PY") or getattr(sys, "frozen", False):  # the helper .exe has no C compiler (and no
        return None                                                     # harvest_core.c): the Python loop, same results
    import ctypes
    import subprocess
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "harvest_core.c")
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build")
    so = os.path.join(out_dir, "harvest_core.so")
    try:
        if not os.path.exists(so) or os.path.getmtime(so) < os.path.getmtime(src):
            os.makedirs(out_dir, exist_ok=True)
            # into a file of this process's own, then renamed: processes started together (parity_check --jobs) once
            # loaded each other's half-written .so ("file too short") and fell back to the Python loop
            tmp = f"{so}.{os.getpid()}.tmp"
            subprocess.run(["cc", "-O2", "-ffp-contract=off", "-fno-fast-math", "-shared", "-fPIC", "-o", tmp, src,
                            "-lm"], check=True, capture_output=True)
            os.replace(tmp, so)
        lib = ctypes.CDLL(so)
        lib.hs_run.restype = ctypes.c_int
        _C["lib"] = lib
    except Exception as e:  # no compiler: stay in Python
        print(f"note: harvest_core.c not built ({e}); using the Python loop", file=sys.stderr)
        _C["lib"] = None
    return _C["lib"]


def _carr(ct, vals):
    return (ct * len(vals))(*vals) if vals else (ct * 1)()


_STATIC_INT = ("grid", "kind", "res", "bps", "need", "eff", "el", "ex", "eff1", "el1", "ex1", "f_off", "f_tg",
               "w_off", "w_idx", "ov", "w_fast", "w_mast", "w_build", "w_pierce", "b0")
_STATIC_DBL = ("cx", "cy", "cr", "bx0", "by0", "bx1", "by1", "ea", "ea1", "rk1", "w_speed", "w_mult", "w_pick")


def _c_args(P):
    """ctypes arrays of a Pack, built once per Pack (held is converted per run: ensemble() changes it)."""
    import ctypes
    c = getattr(P, "_cargs", None)
    if c is None:
        c = {k: _carr(ctypes.c_int, getattr(P, k)) for k in _STATIC_INT}
        c.update({k: _carr(ctypes.c_double, getattr(P, k)) for k in _STATIC_DBL})
        P._cargs = c
    return c


def run_c(P, lx, ax, ay, seed=0, seen=None, held=None):
    """harvest_core.c on a Pack: the same results as run_py (without paths). seen: as run_py. held: the tiles' stock
    (default P.held)."""
    if RUST["bin"]:
        raise RuntimeError("Python's frozen simulator (its C core) in an engine-rs run (3 Dec: Rust only)")
    import ctypes
    ci, cd = ctypes.c_int, ctypes.c_double
    lib = _core()
    a = _c_args(P)
    n, nw = P.n, P.nw
    out_b, out_t, out_p = (ci * max(n, 1))(), (ci * max(n, 1))(), (ci * max(n, 1))()
    out_e = (cd * max(nw, 1))()
    out_wb, out_wt = (ci * max(nw, 1))(), (ci * max(nw * 5, 1))()
    out_g, out_w, out_d = ci(), ci(), cd()
    if seen is not None:
        u64 = ctypes.c_uint64
        ng, ns = (P.gw * P.gh + 63) // 64, (n + 63) // 64
        sr, sp_, ss = (u64 * ng)(), (u64 * ng)(), (u64 * max(ns, 1))()
    else:
        sr = sp_ = ss = None
    lib.hs_run(ci(P.gx0), ci(P.gy0), ci(P.gw), ci(P.gh), a["grid"], a["ov"], ci(n), a["kind"], a["cx"], a["cy"], a["cr"],
               a["bx0"], a["by0"], a["bx1"], a["by1"], a["res"], _carr(ci, P.held if held is None else held),
               a["bps"], a["need"], a["eff"], a["ea"], a["el"], a["ex"], a["eff1"], a["ea1"], a["el1"], a["ex1"],
               a["rk1"], a["f_off"], a["f_tg"], a["w_off"], a["w_idx"], ci(nw), a["w_speed"], a["w_mult"],
               cd(P.town_mult), cd(BASE_SPEED), a["w_pick"], a["w_fast"], a["w_mast"], a["w_build"], a["w_pierce"], cd(P.clock0), cd(P.dt), cd(P.jit),
               cd(P.bottom_top), cd(P.player_y), cd(P.top), cd(P.left), cd(P.right),
               cd(P.ly), ci(P.own), ci(P.mini), a["b0"], cd(lx), cd(ax), cd(ay),
               ctypes.c_uint64(seed & M64), cd(TILE), cd(LAUNCH_GAP), cd(SKIN), cd(ACCEL), cd(MAX_SPEED),
               cd(MASTER_SECS), ci(MASTER_MAX), ci(MAX_SUBSTEPS),
               out_b, out_t, out_p, ctypes.byref(out_g), ctypes.byref(out_w), ctypes.byref(out_d), out_e, out_wb,
               out_wt, sr, sp_, ss)
    if seen is not None:
        seen[:] = [int.from_bytes(bytes(sr), "little"), int.from_bytes(bytes(sp_), "little"),
                   int.from_bytes(bytes(ss), "little")]
    return (list(out_b)[:n], list(out_t)[:n], list(out_p)[:n], out_g.value, out_w.value, out_d.value,
            list(out_e)[:nw], None, list(out_wb)[:nw], list(out_wt)[:nw * 5])


def run(P, lx, ax, ay, seed=0, trace=False):
    """run_c when the C core is available (and no trace is asked for), else run_py; engine-rs's run with use_rust."""
    if RUST["bin"] and not trace:
        return run_many(P, [(lx, ax, ay, seed, list(P.held))])[0][0]
    if not trace and _core() is not None:
        return run_c(P, lx, ax, ay, seed)
    return run_py(P, lx, ax, ay, seed, trace)


# engine-rs as the simulator of run_many (layout.py's check, pocket check, Fortress check, reports): use_rust.
RUST = {"bin": None, "save": None, "obj": None, "frame": {}, "proc": None, "pid": None, "seen": None}


def use_rust(binary, save_path=None, frame=None, save=None):
    """Run every run_many harvest (and ensemble_stock's) on engine-rs (`bxp sim`) instead of this module's frozen simulator, so a
    plan's check is scored by the engine its search ran on. binary None: back to this module. frame: fps, frame_dt, frame_jitter,
    frame_double, frame_triple as the search's (engine-rs's own defaults for what is left out)."""
    p = RUST["proc"]
    if p is not None and RUST["pid"] == os.getpid():
        p.stdin.close()
        p.wait()
    RUST.update(bin=binary, save=save_path, obj=save, frame=dict(frame or {}), proc=None, pid=None, seen=None)


def _rust_proc():
    """This process's own `bxp sim` (a forked pool worker starts its own, on one thread)."""
    import subprocess
    if RUST["proc"] is None or RUST["pid"] != os.getpid():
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
    return dict({"save": RUST["save"] if RUST["save"] and field.save is RUST["obj"] else field.save, "tiles": sorted(list(t) for t in field.tiles), "chars": chars, "clock_extra": ce,
                 "speed_mult": sm, "stage": [bool(field.stage >> i & 1) for i in range(field.n)],
                 "staff": {str(k): v for k, v in (field.opts.get("staff") or {}).items()},
                 "buildings": [{"id": b.id, "type": b.type, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state,
                                "planned": bool(b.planned)} for b in field.L],
                 "mini": {"hut": P.own, "clock": P.clock0} if P.mini else None}, **RUST["frame"])


def held_of(stock, base):
    """Units per building at a harvest's start: `stock` ({index: units}) where it names one, else `base`."""
    return [max(0, int(stock[i])) if i in stock else base[i] for i in range(len(base))]


def _rust_ask(rq):
    p = _rust_proc()
    p.stdin.write(json.dumps(rq, separators=(",", ":"), default=str) + "\n")
    p.stdin.flush()
    line = p.stdout.readline()
    if not line:
        raise RuntimeError(f"bxp sim ended (exit {p.wait()})")
    return json.loads(line)


def rust_score(req):
    """engine-rs's score of req["layout"] (`bxp sim`'s score request)."""
    ans = _rust_ask({"score": req})
    if "score" not in ans:
        raise RuntimeError(f"bxp sim: {ans.get('error')}")
    return ans["score"]


def run_many(P, jobs, log=False):
    """[(result, log or None)] of the harvests jobs = [(x, ax, ay, seed, held units per building)] on one Pack: engine-rs's when
    use_rust chose it, else run (run_py with a log). Results and logs are run_py's shape."""
    if RUST["bin"]:
        if P.def_key is None:
            P.def_key = hashlib.sha1(json.dumps(rust_def(P), separators=(",", ":"), default=str).encode()).hexdigest()
        key = P.def_key
        rq = {"key": key, "runs": [{"x": x, "aim": [ax, ay], "seed": s, "held": h, "log": log} for x, ax, ay, s, h in jobs]}
        if P.mini:  # (the hut's bounce counters so far: they change from run to run, so they are no part of the definition)
            rq["b0"] = list(P.b0)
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
    out = []
    keep = P.held
    for x, ax, ay, s, h in jobs:
        P.held = h
        lg = [] if log else None
        out.append((run_py(P, x, ax, ay, s, log=lg) if log else run(P, x, ax, ay, s), lg))
    P.held = keep
    return out


def simulate(field, crew, launch, stock=None, seed=0, trace=False, clock_extra=0.0, speed_mult=1.0, engine=None):
    """One harvest. launch: (x, (ax, ay)) world launch x and aim; stock: {layout index: units held} for resource
    tiles (default: full). clock_extra / speed_mult: Watch Tower seconds and Road Keeper multiplier (town_bonuses).
    engine: None (C when available), 'py' or 'c'. Returns a dict (see harvest_api)."""
    P = pack(field, crew, stock, clock_extra, speed_mult)
    lx, (ax, ay) = launch
    if engine == "py" or trace:
        r = run_py(P, lx, ax, ay, seed, trace)
    elif engine == "c":
        r = run_c(P, lx, ax, ay, seed)
    else:
        r = run(P, lx, ax, ay, seed)
    return result_dict(field, crew, P, r)


# ---------------------------------------------------------------- Gatherer's Hut: the mini-harvest
#
# notes/gatherer-hut.md has the code references. In short: every TaskTgtSecs[lvl] (600/540/480 s) the hut's
# BuildingInst.AddTaskSecs (0x1804B2xxx, type 46 branch) calls BaseMgr.LaunchIdleLauncher while the town scene is up
# (not while placing or rearranging): ONE worker, its character's own harvest upgrades, launched from the hut's
# position (BuildingInst X / Y = the footprint's centre) along BuildingInst.LauncherAimDir, at the town's worker speed.
# It moves and bounces exactly like a harvest worker (same MoveBalls, WorkerHitBuilding, GetHitByWorker), and stops
# when its age reaches GetHarvestLength[lvl] (10/15/20 s; BallObj.IsWorkerAtHarvestLength) or when it bounces on its
# own hut (WorkerHitBuilding -> RemoveWorker). The hut is a circle (collider_type 2, radius 1.125) around the launch
# point, so the worker leaves it without a hit, as Physics2D ignores a collider the ray starts in.


def hut_timing(lvl):
    """(seconds between runs, seconds a run lasts) of a Gatherer's Hut at stored level lvl (TaskTgtSecs,
    GetHarvestLength)."""
    n_ = _nat(HUT)
    return int(_at(n_.get("TaskTgtSecs"), lvl)), float(_at(n_.get("GetHarvestLength"), lvl))


def worker_of(save, char):
    """The crew entry (crew_from_save's shape) of one character, for a hut's run."""
    c = next((c for c in save["chars"] if c["type"] == char), None)
    up = (c or {}).get("harvest_upgrades") or {}
    return {"char": char, "speed_mult": 1 + _hu_bonus("kHarvestSpeed", up.get("kHarvestSpeed", 0)) / 100.0,
            "pickup": PICKUP + 0.5 * up.get("kWheatRange", 0), "upg": dict(up),
            "clock_bonus": 0.0}  # Time Keeper: IsWorkerAtHarvestLength reads only the hut's GetHarvestLength


def mini_pack(field, hut_i, worker, stock=None, speed_mult=1.0, b0=None, length=None):
    """A Pack for one run of the hut at layout index hut_i with `worker` (worker_of): launched from the hut's centre,
    clock = its harvest length (or `length`), ended by a bounce on the hut itself. b0: {index: bounces} each building
    already had since the last main harvest (Gold Mine 100, Haunted House 2-4, Monastery 100 limits)."""
    P = pack(field, [worker], stock, 0.0, speed_mult)
    b = field.L[hut_i]
    P.clock0 = hut_timing(b.lvl)[1] if length is None else float(length)
    P.ly = b.centre()[1]
    P.own = hut_i
    P.mini = 1
    P.b0 = [0] * field.n
    for i, v in (b0 or {}).items():
        P.b0[i] = int(v)
    return P


def mini_harvest(field, hut_i, worker, aim, stock=None, seed=0, speed_mult=1.0, b0=None, trace=False, engine=None,
                 length=None):
    """One run of a Gatherer's Hut: result_dict's shape (bounces include b0). aim: (ax, ay)."""
    P = mini_pack(field, hut_i, worker, stock, speed_mult, b0, length)
    lx = field.L[hut_i].centre()[0]
    if engine == "py" or trace:
        r = run_py(P, lx, aim[0], aim[1], seed, trace)
    elif engine == "c":
        r = run_c(P, lx, aim[0], aim[1], seed)
    else:
        r = run(P, lx, aim[0], aim[1], seed)
    return result_dict(field, [worker], P, r)


def result_dict(field, crew, P, r):
    bounces, took, bp, gold, wallb, dur, ends, paths, wb, wt = r
    collected, per_tile = {}, {}
    for i in range(field.n):
        if took[i]:
            collected[field.res[i]] = collected.get(field.res[i], 0) + took[i]
            per_tile[i] = took[i]
    workers = []
    for k, w in enumerate(crew):
        e = ends[k]
        workers.append({"char": w["char"], "end": "returned" if e < 0 else "clock", "t_end": abs(e),
                        "bounces": wb[k], "took": {RNAME[c]: wt[k * 5 + c] for c in (1, 2, 3, 4) if wt[k * 5 + c]},
                        "path": paths[k] if paths else None})
    return {"bounces": bounces, "wall_bounces": wallb, "took": took, "collected": collected, "per_tile": per_tile,
            "gold": gold, "bp": bp, "clock_start": P.clock0, "duration": dur, "workers": workers}


def jitter_launches(launch, runs, seed=0, jx=None, jdeg=None):
    """runs launches around `launch`: the first is the launch itself, the rest uniform within +-jx world units and
    +-jdeg degrees (deterministic for the seed)."""
    jx = DEFAULT_OPTS["jitter_x"] if jx is None else jx
    jdeg = DEFAULT_OPTS["jitter_deg"] if jdeg is None else jdeg
    rnd = random.Random(seed * 7919 + 17)
    x, (ax, ay) = launch
    a0 = fdlibm.atan2(ay, ax)
    out = [launch]
    for _ in range(runs - 1):
        a = a0 + fdlibm.radians(rnd.uniform(-jdeg, jdeg))
        out.append((x + rnd.uniform(-jx, jx), (fdlibm.cos(a), fdlibm.sin(a))))
    return out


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
    # the helper's measured error: the first live scripted harvest (2 Dec) landed 0.000 tile and 0.24 degrees off
    "scripted": {"deg": 0.3, "x": 0.03 * TILE, "dist": "uniform"},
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


def ensemble(field, crew, launch, runs=8, seed=0, stock=None, clock_extra=0.0, speed_mult=1.0, launches=None,
             stock_model=None):
    """Mean of `runs` harvests over jittered launches: per building bounces, per tile units taken, build points, gold
    (floats). The game itself runs at a varying frame rate in float32, so one exact path is not a prediction; the
    mean over nearby launches is. stock_model (stock_model()): each run samples the tiles' stock (sample_stock)
    with its own seed; otherwise every run uses `stock`."""
    launches = launches or jitter_launches(launch, runs, seed)
    n = field.n
    acc = {"bounces": [0.0] * n, "took": [0.0] * n, "bp": [0.0] * n, "gold": 0.0, "duration": 0.0,
           "wall_bounces": 0.0, "collected": {}}
    for k, ln in enumerate(launches):
        st = stock if stock_model is None else sample_stock(stock_model, random.Random(seed * 1000 + k + 1))
        r = simulate(field, crew, ln, stock=st, seed=seed * 1000 + k, clock_extra=clock_extra,
                     speed_mult=speed_mult)
        for key in ("bounces", "took", "bp"):
            a = acc[key]
            for i, v in enumerate(r[key]):
                a[i] += v
        acc["gold"] += r["gold"]
        acc["duration"] += r["duration"]
        acc["wall_bounces"] += r["wall_bounces"]
        for res, v in r["collected"].items():
            acc["collected"][res] = acc["collected"].get(res, 0) + v
    m = len(launches)
    for key in ("bounces", "took", "bp"):
        acc[key] = [v / m for v in acc[key]]
    for key in ("gold", "duration", "wall_bounces"):
        acc[key] /= m
    acc["collected"] = {k: v / m for k, v in acc["collected"].items()}
    acc["runs"] = m
    return acc


def ensemble_stock(field, crew, launch, stock_params, runs=8, seed=0, clock_extra=0.0, speed_mult=1.0,
                   launches=None, engine=None):
    """ensemble() for the layout search: packs once, then each run samples the tiles' stock from stock_params
    ({index: (cap, regrow/h, takes/h or 0)}, economy.evaluate) with its own seed and launches a jittered launch.
    Returns means: collected {res: units}, bp (total build points), gold, bounces [n], took [n], bp_by [n]."""
    launches = launches or jitter_launches(launch, runs, seed)
    P = pack(field, crew, None, clock_extra, speed_mult)
    base_held = list(P.held)
    n = field.n
    results = []
    if RUST["bin"] and engine is None:
        results = [r for r, _ in run_many(P, [(lx, ax, ay, seed * 1000 + k, held_of(sample_stock(stock_params, random.Random(
            seed * 1000 + k + 1)), base_held)) for k, (lx, (ax, ay)) in enumerate(launches)])]
        return aggregate_runs(field.res, n, results)
    for k, (lx, (ax, ay)) in enumerate(launches):
        P.held = held_of(sample_stock(stock_params, random.Random(seed * 1000 + k + 1)), base_held)
        r = run_py(P, lx, ax, ay, seed * 1000 + k) if engine == "py" else run(P, lx, ax, ay, seed * 1000 + k)
        results.append(r)
    return aggregate_runs(field.res, n, results)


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
    rows = []
    for k, (lx, (ax, ay)) in enumerate(ls):
        rows.append(run_metrics(field, P, run(P, lx, ax, ay, seed * 100003 + k)))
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
    """Names of the first `count` things the first worker bounces on ('wall', 'bottom' or a layout name)."""
    P = pack(field, crew[:1], stock)
    # ray casts only (no harvest is simulated): walk the first worker's path until `count` hits
    alive = [1 if (P.kind[i] in (1, 2)) and (P.res[i] == 0 or P.held[i] > 0) else 0 for i in range(P.n)]
    x, y = launch[0], P.player_y
    an = math.sqrt(launch[1][0] ** 2 + launch[1][1] ** 2)
    dx, dy = launch[1][0] / an, launch[1][1] / an
    out = []
    for _ in range(count):
        h = raycast_pack(P, alive, x, y, dx, dy, 1e9)
        if h is None:
            break
        th, nx, ny, s = h
        out.append("bottom" if s == BOTTOM else "wall" if s < 0 else field.name[s])
        if s >= 0 and P.res[s] and P.held[s] <= 1:
            alive[s] = 0
        hx, hy = x + dx * th, y + dy * th
        d2 = dx * nx + dy * ny
        dx, dy = dx - 2 * d2 * nx, dy - 2 * d2 * ny
        rn = math.sqrt(dx * dx + dy * dy)
        dx, dy = dx / rn, dy / rn
        x, y = hx + dx * SKIN, hy + dy * SKIN
    return out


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
    """Per worker (seconds, t0, t1, shapes): the longest stretch of a harvest (run_py log) in which every bounce of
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
    """The raycast of run_py on its own: (t, nx, ny, shape) or None."""
    h = _dda(P, alive, x, y, dx, dy, dist)
    if not y < P.bottom_top and dy < 0:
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


def selftest(verbose=True):
    """C core == Python loop on the saves at hand, and the checks against what was seen in the game; launch_params
    pinned (a save without its own last launch gets layout.DEFAULT_LAUNCH, never data/raw/save's)."""
    import layout as lay
    with lay.pinned_launch():
        return _selftest(verbose)


def _selftest(verbose=True):
    import layout as lay
    ok = True

    def say(good, msg):
        nonlocal ok
        ok &= bool(good)
        if verbose:
            print(("OK   " if good else "FAIL ") + msg)
    ln = (10.0, (0.0, 1.0))
    for mode, deg, xs in (("human", 6.0, 0.5 * TILE), ("scripted", 0.3, 0.03 * TILE)):
        la = aim_launches(ln, 12, mode, seed=0)
        offs = [fdlibm.degrees(fdlibm.atan2(a[1], a[0])) - 90 for _, a in la]
        dxs = [x - 10.0 for x, _ in la]
        say(la == aim_launches(ln, 12, mode, seed=0) and max(map(abs, offs)) <= deg and max(map(abs, dxs)) <= xs
            and abs(sum(offs)) < 1e-6 and abs(sum(dxs)) < 1e-6 and max(offs) > 0.8 * deg,
            f"{mode} aim: 12 stratified launches within +-{deg} degrees and +-{xs:.2f} units, symmetric, repeatable")
    # Codex P2 on PR #7: Villa-boosted wheat (25/h) under a Single Family Home drawing 24/h regrows 0.535 units
    # between harvests (1.87/h). That fractional stock cap was truncated to 0 in every run, so the tile never held
    # anything; it is rounded stochastically now, so the mean over the ensemble's runs stays 0.535.
    frac = (25.0 - 24.0) / 1.87
    sm_ = {5: (frac, 25.0, 0.0), 6: (3.0, 10.0, 0.0), 7: (9.0, 40.0, 20.0)}
    dr = StockDraws(0)
    hl = [dr.held(sm_, k, [0] * 9) for k in range(64)]
    ss = [sample_stock(sm_, random.Random(k + 1)) for k in range(64)]
    mean5 = sum(h[5] for h in hl) / 64
    say(abs(mean5 - frac) < 0.1 and {h[5] for h in hl} == {0, 1} and all(h[6] == 3 for h in hl)
        and all(hl[k][i] == max(0, int(ss[k][i])) for k in range(64) for i in sm_)
        and sample_stock(sm_) == {5: 1, 6: 3.0, 7: 1},
        f"fractional stock cap {frac:.3f}: 64 sampled harvests hold {mean5:.3f} on average (0 or 1, not always 0); "
        "an integral cap is kept; StockDraws == sample_stock")
    # data/save.json follows the live game, so the checks against what was seen use pinned copies: the morning
    # (harvest 3) town in data/fixtures/save-2dec-morning.json and the 12:35 town with the launch it recorded
    # (data/launch-1235.json; launch_params() reads the live raw save, which moves on).
    saves = [p for p in ("data/save.json", "data/save-reference.json", "data/save-now.json",
                         "data/fixtures/save-2dec-morning.json") if os.path.exists(os.path.join(ROOT, p))]
    for sv in saves:
        lay.load_save(os.path.join(ROOT, sv))
        L, tiles = lay.town_from_save(), lay.owned_tiles()
        f = Field(L, tiles, lay.SAVE)
        crew = crew_from_save(lay.SAVE, f)
        st = stock_from_save(L, lay.SAVE)
        P = pack(f, crew, st)
        if _core() is not None:
            bad = 0
            for k, ln in enumerate(jitter_launches(lay.launch_params(), 6, seed=5)):
                sa, sb = [], []
                a = run_py(P, ln[0], ln[1][0], ln[1][1], k, seen=sa)
                b = run_c(P, ln[0], ln[1][0], ln[1][1], k, seen=sb)
                bad += a[:7] != b[:7] or a[8:] != b[8:] or sa != sb
            say(not bad, f"C core == Python loop, 6 harvests on {sv} (results and seen sets)")
        # the 2 Dec launch these recordings were made with (launch_params() falls back to it; for a save without
        # last_harvest it reads the live raw save, which moves on: on 3 Dec its x 17.24 sent workers home early)
        r = simulate(f, crew, (18.98130226135254, (0.9053872227668762, 0.42458686232566833)), stock=st)
        say(all(w["end"] == "clock" for w in r["workers"]),
            f"{sv}: every worker stays out until the clock ends (the bottom is a wall; recordings of 2 Dec)")
        l1235 = os.path.join(ROOT, "data/launch-1235.json")
        if sv == "data/save-reference.json" and os.path.exists(l1235):
            a1235 = json.load(open(l1235))["as_saved"]
            ln1235 = (a1235["x_world"], tuple(a1235["aim"]))
            fh = first_hits(f, crew, ln1235, st, 3)
            say(fh[:3] == ["kHauntedHouse#10", "kVilla#28", "bottom"],
                f"the 12:35 reference layout: launch hits Haunted House, Villa, then the bottom edge (got {fh})")
            e = ensemble(f, crew, ln1235, runs=16, stock=st)
            far = [i for i, b in enumerate(L) if b.id in (8, 35)]
            # 0.8, not 0.9, since the bottom wall's face moved to the game's y -0.5 (2 Dec): the row-0 boulders now
            # sink 0.0625 into it, and 16 jittered runs give 0.81 / 0.94 (64 runs: 0.88 / 0.95)
            say(all(e["took"][i] >= 0.8 for i in far),
                f"the reference layout: the far bottom-left boulders (#8, #35) are hit in nearly every harvest "
                f"({', '.join(format(e['took'][i], '.2f') for i in far)})")
        if sv == "data/fixtures/save-2dec-morning.json":
            fh = first_hits(f, crew, (18.98130226135254, (0.9053872227668762, 0.42458686232566833)), None, 1)
            say(fh[:1] == ["kConsulate#17"], "harvest3 layout: first bounce on the Consulate's left face, as the "
                "game's aim preview shows (video, 2 Dec 10:50)")
    if os.path.exists(os.path.join(ROOT, H5_FIXTURE)):
        selftest_complete(say)
    if os.path.exists(os.path.join(ROOT, H6_FIXTURE)) and os.path.exists(os.path.join(ROOT, H5_FIXTURE)):
        selftest_games(say)
    selftest_mini(say)
    return ok


def selftest_mini(say):
    """The Gatherer's Hut mini-harvest: hand-computed runs in a bare town, the clock, the bounce limits carried from
    the main harvest, the C core against the Python loop, and the hut's character kept home from the harvest."""
    import layout as lay
    tiles = {(x, y) for x in range(16) for y in range(12)}
    save = {"buildings": [], "chars": [{"type": "kDefault", "unlocked": True, "harvest_upgrades": {"kStoneTime": 2}}]}
    hut = lay.Bld(1, HUT, 5, 2)
    rock = lay.Bld(2, "kBoulder", 5, 8)       # circle r 0.5625 at (5.625, 9.0)
    L = [hut, rock]
    f = Field(L, tiles, save, opts={"frame_jitter": 0.0})
    w = worker_of(save, "kDefault")
    hx, hy = hut.centre()
    v = (5.625 - hx, 9.0 - hy)
    dv = math.hypot(*v)
    aim = (v[0] / dv, v[1] / dv)
    # straight at the boulder's centre: out at 5 units/s to its face, back along the same line at 5.2 to the hut's
    # circle (radius 1.125), where the run ends
    expect = (dv - 0.5625) / 5.0 + (dv - 0.5625 - 1.125) / 5.2
    r = mini_harvest(f, 0, w, aim, engine="py")
    wk = r["workers"][0]
    say(wk["end"] == "returned" and abs(wk["t_end"] - expect) < 2.0 / 230 and r["took"][1] == 1
        and r["bounces"] == [1, 1],
        f"hut run straight at a boulder: takes its 1 stone, comes back and ends on the hut at {wk['t_end']:.3f} s "
        f"(by hand {expect:.3f} s)")
    # the same run with no catcher: it lasts the hut's harvest length, 10 s at level 1; the Stone Master's +0.4 s per
    # take is the main harvest's clock, not the hut worker's age
    P = mini_pack(f, 0, w)
    P.own = -1
    rr = run_py(P, hx, aim[0], aim[1], 0)
    say(hut_timing(0) == (600, 10.0) and hut_timing(2) == (480, 20.0) and 10.0 <= rr[5] < 10.0 + 1.5 / 230
        and rr[1][1] == 1, f"without the catcher the run lasts the hut's 10 s (got {rr[5]:.3f} s; level 3: "
        f"{hut_timing(2)}), Stone Master adds nothing to it")
    # Gold Mine bounce limit carried from the main harvest (NumBouncesThisHarvest resets only at a main launch)
    mine = lay.Bld(3, "kGoldMine", 4, 8)
    L2 = [hut, mine]
    f2 = Field(L2, tiles, save, opts={"frame_jitter": 0.0, "staff": {3: "kDefault"}})
    mx, my = mine.centre()
    v2 = (mx - hx, my - hy)
    d2 = math.hypot(*v2)
    a2 = (v2[0] / d2, v2[1] / d2)
    g0 = mini_harvest(f2, 0, w, a2, engine="py")
    g1 = mini_harvest(f2, 0, w, a2, engine="py", b0={1: 99})
    g2 = mini_harvest(f2, 0, w, a2, engine="py", b0={1: 100})
    say(g0["gold"] >= 1 and g1["gold"] >= 1 and g2["gold"] == 0 and g2["bounces"][1] == 101,
        f"hut run into a Gold Mine: gold {g0['gold']} with a fresh mine, {g1['gold']} at 99 of its 100 bounces, "
        f"0 once the main harvest used all 100")
    # C core == Python loop, on the live-ish town with a hut put on a free spot, 24 aims and seeds
    path = next((os.path.join(ROOT, p) for p in ("data/save-now.json", "data/save.json")
                 if os.path.exists(os.path.join(ROOT, p))), None)
    if path and _core() is not None:
        sv = lay.load_save(path)
        L3, t3 = lay.town_from_save(), lay.owned_tiles()
        occ = {c for b in L3 for c in b.cells()}
        spot = next(((x, y) for y in range(max(y for _, y in t3), -1, -1) for x in range(min(x for x, _ in t3),
                     max(x for x, _ in t3)) if all(c in t3 and c not in occ for c in
                                                   ((x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)))), None)
        if spot:
            L3.append(lay.Bld(9999, HUT, spot[0], spot[1]))
            f3 = Field(L3, t3, sv)
            st = stock_from_save(L3, sv)
            wk3 = worker_of(sv, next(c["type"] for c in sv["chars"] if c.get("unlocked")))
            bad = 0
            hi = len(L3) - 1
            for k in range(24):
                a = fdlibm.radians(20 + k * 140 / 23)
                P3 = mini_pack(f3, hi, wk3, st, b0={i: k % 3 for i in range(0, f3.n, 5)})
                sa, sb = [], []
                cx3 = L3[hi].centre()[0]
                ra = run_py(P3, cx3, fdlibm.cos(a), fdlibm.sin(a), k, seen=sa)
                rb = run_c(P3, cx3, fdlibm.cos(a), fdlibm.sin(a), k, seen=sb)
                bad += ra[:7] != rb[:7] or ra[8:] != rb[8:] or sa != sb
            say(not bad, f"hut runs: C core == Python loop, 24 aims 20-160 degrees on {os.path.basename(path)} "
                f"with a hut at {spot} (results and seen sets)")
    sv = {"char_worker_order": ["kA", "kB"], "buildings": [{"id": 7, "type": HUT}],
          "chars": [{"type": "kA", "unlocked": True, "state": "kWorking", "worker_building_id": 7},
                    {"type": "kB", "unlocked": True, "state": "kIdle"}]}
    say([w_["char"] for w_ in crew_from_save(sv)] == ["kB"],
        "a character working in a Gatherer's Hut (kIdleLauncher, type 46) stays home from the harvest")


H5_FIXTURE = "data/fixtures/save-2dec-pre-harvest5.json"   # the town as written before harvest 5 (2 Dec 15:54)
H5_LAUNCH = (24.28359603881836, (0.29433849453926086, 0.9557012915611267))  # harvest 5 as the game recorded it


H6_FIXTURE = "data/fixtures/save-2dec-pre-harvest6.json"   # the town before harvest 6 (2 Dec 16:27)
H6_LAUNCH = (21.130403518676758, (0.8923011422157288, 0.4514405131340027))  # harvest 6 as the game recorded it


def selftest_games(say):
    """Harvests 5 and 6 of 2 December against what the game did (recordings and saves), at the launches the game
    recorded, the saves' stock and worker order, over 16 seeds (Gold Mine rolls and frame times; one exact path is
    not what the game does, so medians are judged). Harvest 6: the Guild Hall's circle (its empty corner cell holds
    Boulder #8) and the bottom wall (the game's y -0.5) close a pocket the workers are launched into; the game gave
    gold 0, stone 25, wood 3 and completed only the Guild Hall and the Alchemist upgrade. Harvest 5: gold 152,
    stone 43, Rocky Hill and Diplomacy Hall completed, the Road Keeper not. Then the replay suite (tools/replay.py:
    harvests 4 to 7 with the stock at launch)."""
    import layout as lay
    import replay
    for path, launch, tag in ((H6_FIXTURE, H6_LAUNCH, "harvest 6"), (H5_FIXTURE, H5_LAUNCH, "harvest 5")):
        save = lay.load_save(os.path.join(ROOT, path))
        L, tiles = lay.town_from_save(), lay.owned_tiles()
        f = Field(L, tiles, save)
        st = stock_from_save(L, save)
        ce, sm = town_bonuses(L)
        crew = crew_from_save(save, f)
        P = pack(f, crew, st, ce, sm)
        golds, stones, stucks, lefts, dones = [], [], [], [], []
        for k in range(16):
            log = []
            r = run_py(P, launch[0], launch[1][0], launch[1][1], k, log=log)
            dones.append(tuple(sorted({L[e[2]].type for e in log if e[0] == "complete"})))
            stucks.append(sum(1 for v in pocket_spans(log, P.nw) if v[0] > POCKET_SECS))
            stones.append(sum(r[1][i] for i in range(f.n) if f.res[i] == "kStone"))
            golds.append(r[3])
            lefts.append(sum(1 for e in r[6] if e < 0))
        g, s_, stk = quantile(golds, 0.5), quantile(stones, 0.5), quantile(stucks, 0.5)
        common = max(set(dones), key=dones.count)
        if tag == "harvest 6":
            # stone here is with the save's stock (26 in the tiles, 46 at launch): the replay suite judges stone
            inside = sum(set(d) <= {"kAlchemist", "kGuildHall"} for d in dones)
            ok_set = all("kGuildHall" in d for d in dones) and inside >= 12
            say(g <= 10 and ok_set and stk >= 6,
                f"harvest 6 at its recorded launch, 16 seeds: gold median {g:g} (game 0), stone median {s_:g} "
                f"[{quantile(stones, 0.1):g}-{quantile(stones, 0.9):g}] with the save's stock (game 25 with the stock at "
                f"launch: replay), completed the Guild Hall in every run and the Alchemist in "
                f"{sum('kAlchemist' in d for d in dones)} of 16, nothing else in {inside} of 16 (game: Guild Hall, Alchemist; "
                f"the others escape the pocket), median "
                f"{stk:g} of {P.nw} workers trapped in the Guild Hall pocket, {sum(lefts)} of {16 * P.nw} workers slip "
                f"out where the Guild Hall's circle meets the bottom wall")
        else:
            say(140 <= g <= 165 and 38 <= s_ <= 46 and all("kRockyHill" in d for d in dones)
                and not any("kCobbler" in d for d in dones) and not any(lefts),
                f"harvest 5 at its recorded launch, 16 seeds: gold median {g:g} (game 152), stone median {s_:g} "
                f"(game 43), completed {list(common)} (game: Rocky Hill, Diplomacy Hall; not the Road Keeper)")
    replay.selftest(say)


def selftest_complete(say):
    """Scaffolds and upgrades that complete during a harvest (BuildingInst.AddUpgradePts / GetHitByWorker), on the
    pre-harvest-5 town at the launch harvest 5 used. Gold Mine rolls are checked against the splitmix sequence
    itself: the mine is the only consumer of the generator, and its path does not depend on its state."""
    import copy
    import layout as lay
    save = lay.load_save(os.path.join(ROOT, H5_FIXTURE))
    L, tiles = lay.town_from_save(), lay.owned_tiles()
    ix = {b.id: i for i, b in enumerate(L)}
    gm, rk = ix[41], ix[42]
    st = stock_from_save(L, save)
    lx, (ax, ay) = H5_LAUNCH
    f0 = Field(L, tiles, save)
    say(f0.bp_state[rk] == 1 and f0.bp_need[rk] == 1,
        f"Road Keeper scaffold (4 of 5 points; asset NumScaffoldBounces 0 -> GetUpgradeTgt 5) needs 1 more point "
        f"(got {f0.bp_need[rk]})")
    Lb = copy.deepcopy(L)
    Lb[rk].state = "kNormal"
    sm = town_bonuses(Lb)[1]
    say(abs(sm - 1.1) < 1e-12, f"a built Road Keeper (kCobbler) gives the town +10 % worker speed (got {sm})")

    def rolls(count, bonus, ex):
        rng, out = 0, 0
        for _ in range(count):
            rng, z = _splitmix(rng)
            out += 1 + z % int(bonus) + ex
        return out

    def both(P, tag):
        sa, sb = [], []
        a = run_py(P, lx, ax, ay, 0, seen=sa)
        if _core() is not None:
            b = run_c(P, lx, ax, ay, 0, seen=sb)
            say(a[:7] == b[:7] and a[8:] == b[8:] and sa == sb, f"{tag}: C core == Python loop (results, seen)")
        return a
    built = both(pack(f0, crew_from_save(save, f0), st), "built Gold Mine")
    m = built[0][gm]
    e0 = f0.effect[gm]
    say(e0 and e0[0] == "mine" and built[3] == rolls(min(m, e0[3]), e0[1], e0[4]),
        f"built Gold Mine: {m} bounces, gold {built[3]} = its first {min(m, e0[3])} rolls")
    # a staffed Gold Mine scaffold one point short: the completing hit only builds; it mines from the next hit on,
    # and its 100-bounce limit counts the scaffold's bounces too (NumBouncesThisHarvest counts every hit)
    Ls = copy.deepcopy(L)
    Ls[gm].state = "kScaffold"
    fs = Field(Ls, tiles, save)
    fs.bp_need[gm] = 1
    r = both(pack(fs, crew_from_save(save, fs), st), "Gold Mine scaffold completing")
    say(r[0][gm] == m and r[2][gm] == 1 and r[3] == rolls(min(m, e0[3]) - 1, e0[1], e0[4]),
        f"Gold Mine scaffold that completes on its first hit: same {m} bounces, 1 build point (the rest of the hit's "
        f"points lost), gold = {min(m, e0[3]) - 1} rolls (got {r[3]})")
    # an upgrade one point short: the completing hit takes the point, then mines at the new level
    Lu = copy.deepcopy(L)
    Lu[gm].state = "kUpgrading"
    fu = Field(Lu, tiles, save)
    fu.bp_need[gm] = 1
    e1 = fu.effect1[gm]
    r = both(pack(fu, crew_from_save(save, fu), st), "Gold Mine upgrade completing")
    say(e1 and e1[1] == _at(_nat("kGoldMine").get("InstStatBonusAmt"), Lu[gm].lvl + 1) and r[0][gm] == m
        and r[3] == rolls(min(m, e1[3]), e1[1], e1[4]),
        f"Gold Mine upgrade that completes on its first hit: every roll at level {Lu[gm].lvl + 1} (bonus {e1[1]}), "
        f"gold {r[3]}")
    fu.bp_need[gm] = 10 ** 6
    r = both(pack(fu, crew_from_save(save, fu), st), "Gold Mine upgrade not completing")
    say(r[3] == built[3], "Gold Mine upgrade that does not complete mines at its current level, as built")
    # a Road Keeper scaffold in the launch lane (in the Gold Mine's place): it completes on the first worker's first
    # hit, and every worker launched after that starts at 5 x 1.1 x its own multiplier (InitWorker reads
    # BuildingMgr.WorkerMoveSpeed at launch); workers already out keep their speed
    Lr = copy.deepcopy(L)
    Lr[rk].x, Lr[rk].y, Lr[rk].rot = 22, 1, 2
    mask = sum(1 << i for i, b in enumerate(Lr) if not b.planned) & ~(1 << gm)
    fr = Field(Lr, tiles, save, stage_mask=mask)
    crew = crew_from_save(save, fr)
    ce, sm = town_bonuses(Lr, mask)
    P = pack(fr, crew, st, ce, sm)
    log = []
    a = run_py(P, lx, ax, ay, 0, log=log)
    done_t = [ev[1] for ev in log if ev[0] == "complete" and ev[2] == rk]
    first_hit = [ev for ev in log if ev[0] == "hit" and ev[3] == rk][:1]
    launches = [ev for ev in log if ev[0] == "launch"]
    late = [ev for ev in launches if done_t and ev[1] > done_t[0]]
    ok = (len(done_t) == 1 and first_hit and first_hit[0][1] == done_t[0] and a[2][rk] == 1 and len(late) >= 5
          and all(ev[3] == BASE_SPEED * (sm + fr.rk1[rk]) * P.w_mult[ev[2]] for ev in late)
          and all(ev[3] == P.w_speed[ev[2]] for ev in launches if ev not in late))
    say(ok, f"Road Keeper scaffold in the lane completes on its first hit (t {done_t[0] if done_t else -1:.3f} s); "
        f"the {len(late)} workers launched after it start 10 % faster")
    both(P, "Road Keeper completing")
    P0 = pack(fr, crew, st, ce, sm)
    P0.rk1 = [0.0] * P0.n
    say(run_py(P0, lx, ax, ay, 0)[:7] != a[:7],
        "...and that changes the harvest (the same pack without the Road Keeper's speed-up differs)")
    # completing changes nothing else: the scaffold keeps its collider and layer (RefreshCollider / RefreshLayers do
    # not read the state), so a scaffold bounces exactly as the built building
    fs.bp_need[gm] = 10 ** 6
    r2 = run_py(pack(fs, crew_from_save(save, fs), st), lx, ax, ay, 0)
    say(r2[0] == built[0] and r2[4] == built[4], "a scaffold bounces exactly like the built building (same collider)")


def harvest_api():
    """Shapes, for the TypeScript port and the designer worker."""
    return {
        "simulate(field, crew, launch, stock=None, seed=0, trace=False, clock_extra=0, speed_mult=1)": {
            "bounces": "[n] bounces per layout index (resource tiles, buildings, scaffolds); for a wheat field the "
                       "pickup touches (counted even when it is empty)",
            "wall_bounces": "bounces on the town walls",
            "took": "[n] units taken per resource tile", "collected": "{resource: units}",
            "per_tile": "{index: units}", "gold": "gold mined (Gold Mines)", "bp": "[n] build points added",
            "clock_start": "harvest clock at launch (s)", "duration": "seconds until the last worker left",
            "workers": "[{char, bounces, took {res: n}, end 'returned'|'clock', t_end, path [(x, y, t)] when trace}]",
        },
        "ensemble(...)": "same keys as floats, averaged over jitter_launches(launch, runs, seed)",
    }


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


def steady_stock(L, tiles, stage_mask=None):
    """sample_stock at the mean phase."""
    return sample_stock(stock_model(L, tiles, stage_mask))


def summary(field, res, crew):
    out = [f"clock {res['clock_start']:.2f} s, harvest lasted {res['duration']:.2f} s, "
           f"{len(crew)} workers, wall bounces {res['wall_bounces']:.1f}"]
    out.append("collected " + ", ".join(f"{k[1:].lower()} {v:g}" for k, v in sorted(res["collected"].items()))
               + (f", gold {res['gold']:g}" if res["gold"] else ""))
    rows = sorted(((res["bounces"][i], i) for i in range(field.n) if res["bounces"][i] and field.kind[i] != "wheat"),
                  reverse=True)
    out.append("bounces per building:")
    for v, i in rows:
        extra = []
        if res["took"][i]:
            extra.append(f"took {res['took'][i]:g}")
        if res["bp"][i]:
            extra.append(f"+{res['bp'][i]:g} build points")
        out.append(f"  {field.name[i]:<26} {v:6.1f}  {' '.join(extra)}")
    for i in field.wheat:
        out.append(f"  {field.name[i]:<26} {res['bounces'][i]:6.1f}  pickup touches, took {res['took'][i]:g} wheat")
    if "workers" in res:
        for w in res["workers"]:
            out.append(f"  worker {w['char']:<14} bounces {w.get('bounces', 0):4d}  took {w.get('took')}  end {w['end']} "
                       f"at {w['t_end']:.2f} s" if w["t_end"] is not None else f"  worker {w['char']} not launched")
    return "\n".join(out)


def draw(field, res, path, tiles, title=""):
    import layout as lay
    from PIL import Image, ImageDraw
    S = 40
    W = (field.maxx - field.minx + 3) * S
    H = (field.maxy - field.miny + 4) * S
    img = Image.new("RGB", (W, H), (30, 30, 30))
    d = ImageDraw.Draw(img)

    def px(x, y):
        return ((x / TILE - field.minx + 1.5) * S, H - (y / TILE - field.miny + 2.5) * S)
    for (x, y) in tiles:
        a, b = px((x - 0.5) * TILE, (y + 0.5) * TILE)
        d.rectangle([a, b, a + S - 1, b + S - 1], fill=(70, 60, 45))
    col = {"wheat": (200, 170, 40), "circ": (130, 130, 150), "sq": (120, 80, 60)}
    for i, b in enumerate(field.L):
        k = field.kind[i]
        if k is None:
            continue
        c = col[k]
        if field.res[i] == "kWood":
            c = (40, 120, 50)
        for (x, y) in b.cells():
            a, bb = px((x - 0.5) * TILE, (y + 0.5) * TILE)
            d.rectangle([a + 1, bb + 1, a + S - 2, bb + S - 2], fill=c)
        cx, cy = px(*b.centre())
        d.text((cx - 12, cy - 6), f"{res['bounces'][i]:.0f}", fill=(255, 255, 255))
    palette = [(255, 80, 80), (80, 200, 255), (255, 220, 80), (160, 255, 120), (230, 120, 255), (255, 160, 60),
               (120, 255, 230), (255, 255, 255)]
    for k, w in enumerate(res.get("workers") or []):
        pts = [px(x, y) for x, y, _ in (w["path"] or [])]
        if len(pts) > 1:
            d.line(pts, fill=palette[k % len(palette)], width=1)
    d.text((5, 5), title, fill=(255, 255, 255))
    img.save(path)
    _ = lay


def main():
    import layout as lay
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", choices=["selftest"])
    ap.add_argument("--save", default=os.path.join(ROOT, "data/save.json"))
    ap.add_argument("--layout", default="", help="layout-moves*.json whose final positions to simulate")
    ap.add_argument("--launch-x", type=float, default=None)
    ap.add_argument("--aim", default="", help="ax,ay")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--fps", type=float, default=DEFAULT_OPTS["fps"])
    ap.add_argument("--frame-jitter", type=float, default=DEFAULT_OPTS["frame_jitter"])
    ap.add_argument("--stock", choices=["save", "model", "full"], default="save",
                    help="tile stock at launch: what the save records (default), the economy model (sampled per "
                         "run), or full")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--png", default="")
    a = ap.parse_args()
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    save = lay.load_save(a.save)
    L, tiles = lay.town_from_save(), lay.owned_tiles()
    if a.layout:
        fin = {f["id"]: f for f in json.load(open(a.layout))["final"]}
        for b in L:
            if b.id in fin:
                b.x, b.y, b.rot = fin[b.id]["pos"]
    x, aim = lay.launch_params()
    if a.launch_x is not None:
        x = a.launch_x
    if a.aim:
        aim = tuple(float(v) for v in a.aim.split(","))
    field = Field(L, tiles, save, opts={"fps": a.fps, "frame_jitter": a.frame_jitter})
    crew = crew_from_save(save, field)
    ce, sm = town_bonuses(L)
    sm_ = stock_model(L, tiles) if a.stock == "model" else None
    stock = {"full": None, "save": stock_from_save(L, save), "model": sample_stock(sm_) if sm_ else None}[a.stock]
    if a.runs > 1:
        res = ensemble(field, crew, (x, aim), runs=a.runs, seed=a.seed, stock=stock, clock_extra=ce, speed_mult=sm,
                       stock_model=sm_)
        res["clock_start"] = BASE_CLOCK + ce + sum(1 + w["clock_bonus"] for w in crew)
    else:
        res = simulate(field, crew, (x, aim), stock=stock, seed=a.seed, trace=bool(a.png), clock_extra=ce,
                       speed_mult=sm)
    if a.json:
        print(json.dumps({k: v for k, v in res.items() if k != "workers"} | {"names": field.name}, default=str))
    else:
        print(f"launch x {x:.3f}, aim ({aim[0]:.4f}, {aim[1]:.4f}), {a.runs} run(s), {a.fps:g} fps")
        print(summary(field, res, crew))
    if a.png:
        draw(field, res, a.png, tiles, f"launch x {x:.2f}")
        print("wrote", a.png)


if __name__ == "__main__":
    main()
