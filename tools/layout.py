#!/usr/bin/env python3
"""BALL x PIT town layout optimiser: data-driven, re-runnable for whatever the save owns.

One-line use (after copying a fresh save and running tools/decode_save.py):
    python3 tools/layout.py --save data/save.json --out data/layout-moves.json

Other commands:
    python3 tools/layout.py selftest      # range rule vs emulator-measured reach + the save's relations
    python3 tools/layout.py --report      # score the save's layout as it is, no search

Score: the town's value in gold equivalents per hour from tools/economy.py (resources per hour from the
steady-state production model x per-resource values derived from the save, XP/h of active XP auras, build points on
exposed scaffolds), plus small structural terms (W) and MOVE_COST per moved building. House abilities count only
while their resident is at the level that turns them on (--lookahead N values those N levels away, discounted).

Options: --seconds N (search budget per restart, default 100; always used in full), --seed S, --restarts K,
--jobs J (parallel searches, default half the cores; --restarts 1 then searches seeds S..S+J-1), --iters N
(stop after N trial moves instead: repeatable), --bench (print trial moves/s and the best score, write nothing),
--scaffold ID,ID (treat as scaffolds when the save lags the game), --plan TYPE,TYPE (reserve room for buildings
you intend to build, e.g. kIdleLumberyard,kForest,kForest), --no-reserve (do not reserve owned-but-unbuilt house
blueprints), --extra-chunk CX,CY (plan as if that chunk were bought), --name NAME (data/layout-NAME.{txt,png}), --lookahead N,
--harvests-per-hour H, --value RES=V (e.g. kStone=20, xp=0.2; see tools/economy.py), --aim human|scripted (scripted
scores ONE simulated harvest at the exact launch; human averages 12 over the aim spread), --staff kGoldMine=CHAR (any
Gold Mine without a worker, built or planned; default: the cheapest available idle character), --out-dir DIR,
--no-screen / --no-reuse / --screen-z Z (search speed-ups, notes/search-speed.md), --px-per-tile N (aim report).

Everything is derived from data/buildings.json (category, footprint, collider, Range, flags, ability text) and the
save: no building ids or positions are hardcoded. Roles:
  resource tile      flag IsResource, GetResourceType (wheat tiles do not bounce workers, the rest do)
  workstation        flag IsIdleHarvester + GetWorkstationResource: harvests resource tiles of that resource in range
  harvesting house   housing with GetWorkstationResource and "Harvest ... from adjacent/nearby ..." text
  regrowth booster   "Nearby <tiles> regrow ...% faster" text, or flag IsFertilizer (GetFertilizerTgt)
  aura               "Residents of nearby houses" (houses), "Nearby Stat Bonus buildings" (stat buildings),
                     "For each nearby building" (all), "... build points to all nearby scaffolds" (scaffolds)
  launch-lane house  ability text about workers bouncing on it ("workers that bounce on this building",
                     "harvest clock")
  wall               everything else (stat buildings, trophies, houses without a positional ability)
  scaffold           state kScaffold (or --scaffold): wants a side on the harvest area

Range rule (BuildingUtl.IsInRange, read from the IL2CPP disassembly, constants read from GameAssembly.dll, and
cross-checked against the emulated function: 58,500 cases, 0 mismatches): the source covers the square
[sx-r, sx+r] x [sy-r, sy+r] around its world centre, r = GetRange() (3 tiles = 3.375 world units). A target is in
range when (comparisons inclusive):
  collider 0 (box):    its centre +- (w*0.5, h*0.5) WORLD units (rotated tile size, not x1.125) overlaps the square;
  collider 1 (shaped): any occupied footprint cell, centre +- 0.3125 world units, overlaps it;
  collider 2 (point):  its centre lies inside it.
Tile (x, y) has its centre at world (x*1.125, y*1.125); a building's centre is that of its rotated bounding box.
"""
import argparse
import contextlib
import json
import math
import os
import random
import re
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
import paths  # noqa: E402  (tools/paths.py)
if __name__ == "__main__":  # one module, not two: harvest_sim imports `layout` and must see the loaded save
    sys.modules.setdefault("layout", sys.modules["__main__"])
from decode_save import footprint_cells  # noqa: E402
import economy  # noqa: E402
import fdlibm  # noqa: E402
import harvest_sim  # noqa: E402

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TILE = 1.125
CELL_HALF = 0.3125  # shaped-collider cell half extent (float at 0x18288B0F4)
B = json.load(open(os.path.join(ROOT, "data/buildings.json")))
SAVE = None  # set by load_save()
SAVE_PATH = None  # the decoded save load_save() read (the Rust engine reads the same file)

NOUN_RES = {"wheat field": "kWheat", "forest": "kWood", "boulder": "kStone", "crystal monolith": "kGem"}
PARK_ROWS = (11, 10, 9)  # preferred temporary parking rows (top of the town, away from the harvest area)


def load_save(path):
    global SAVE, SAVE_PATH
    SAVE = json.load(open(path))
    SAVE_PATH = os.path.abspath(path)
    return SAVE


DEFAULT_LAUNCH = (18.98130226135254, (0.9053872227668762, 0.42458686232566833))  # the 2026-12-02 morning launch
RAW_SAVE_LAUNCH = True  # launch_params may fall back to data/raw/save; the selftests switch it off (pinned_launch)


@contextlib.contextmanager
def pinned_launch():
    """For selftests: launch_params never reads data/raw/save (the live save, whose last launch moves on every
    harvest), so a save without its own last_harvest gets DEFAULT_LAUNCH whether or not a raw save is present."""
    global RAW_SAVE_LAUNCH
    old, RAW_SAVE_LAUNCH = RAW_SAVE_LAUNCH, False
    try:
        yield
    finally:
        RAW_SAVE_LAUNCH = old


def launch_params():
    """The save's last launch (LastHarvestX in world units, LastHarvestAim unit vector, y = away from the lift).
    decode_save does not export them, so read them from the raw save when present (not in selftests: pinned_launch);
    else the 2026-12-02 values."""
    lh = (SAVE or {}).get("last_harvest")
    if lh:
        return lh["x"], tuple(lh["aim"])
    if not RAW_SAVE_LAUNCH:
        return DEFAULT_LAUNCH
    try:
        import odin
        r = odin.load(os.path.join(ROOT, "data/raw/save/meta1.yankai"))
        x, aim = float(r["LastHarvestX"]), tuple(r["LastHarvestAim"]["$items"])
        if x:
            return x, aim
    except Exception:
        pass
    return DEFAULT_LAUNCH


# ---------------------------------------------------------------- building roles (data-driven)

_ROLES = {}


def roles(t):
    if t in _ROLES:
        return _ROLES[t]
    rec = B[t]
    n = rec.get("native") or {}
    flags = n.get("flags") or []
    txt = " ".join(str(v) for v in (rec.get("extra_loc") or {}).values()).lower()
    r = {"cat": rec.get("cat")}
    if "IsResource" in flags:
        r["resource"] = n.get("GetResourceType")
    ws = n.get("GetWorkstationResource")
    if "IsIdleHarvester" in flags and ws:
        r["harvest"] = (ws, "workstation")
    elif rec.get("cat") == "kHousing" and ws and re.search(r"harvest .*from (adjacent|nearby)", txt):
        r["harvest"] = (ws, "house")
    m = re.search(r"nearby (wheat field|forest|boulder|crystal monolith)s? regrow", txt)
    if m:
        r["regrow"] = NOUN_RES[m.group(1)]
    if "IsFertilizer" in flags and n.get("GetFertilizerTgt"):
        r["regrow"] = (B.get(n["GetFertilizerTgt"], {}).get("native") or {}).get("GetResourceType")
    if "residents of nearby houses" in txt:
        r["aura"] = "house"
    elif "nearby stat bonus buildings" in txt:
        r["aura"] = "stat"
    elif "for each nearby building" in txt:
        r["aura"] = "any"
    elif "nearby scaffolds" in txt:
        r["aura"] = "scaffold"
    if re.search(r"workers that bounce on this building|harvest clock", txt):
        r["launch"] = True
    r["stat"] = bool(n.get("StatBonus") or n.get("GetStatScalingBonus"))
    _ROLES[t] = r
    return r


def bounces(t):
    """Wheat tiles do not bounce workers; everything else does."""
    return roles(t).get("resource") != "kWheat"


# ---------------------------------------------------------------- footprints and buildings

_FP = {}


def footprint(t, rot):
    """(local cells, w, h) after rotation; bottom-left origin."""
    k = (t, rot % 4)
    if k not in _FP:
        w0, h0 = B[t]["tile_size"]
        cells = footprint_cells(B[t].get("inner_grid"), w0, h0, rot % 4)
        w, h = (h0, w0) if rot % 2 else (w0, h0)
        _FP[k] = (tuple(cells), w, h)
    return _FP[k]


def rotate_local(t, cell0, rot):
    """Where local cell cell0 (rotation-0 frame) ends up after rot clockwise steps (same rule as footprint_cells)."""
    w, h = B[t]["tile_size"]
    x, y = cell0
    for _ in range(rot % 4):
        x, y = y, w - 1 - x
        w, h = h, w
    return x, y


def distinct_rots(t):
    seen, out = set(), []
    for r in range(4):
        c = footprint(t, r)[0]
        if c not in seen:
            seen.add(c)
            out.append(r)
    return out


class Bld:
    __slots__ = ("id", "type", "x", "y", "rot", "lvl", "state", "planned")

    def __init__(self, id, type, x, y, rot=0, lvl=0, state="kNormal", planned=False):
        self.id, self.type, self.x, self.y, self.rot = id, type, x, y, rot
        self.lvl, self.state, self.planned = lvl, state, planned

    def copy(self):
        return Bld(self.id, self.type, self.x, self.y, self.rot, self.lvl, self.state, self.planned)

    @property
    def name(self):
        return B[self.type]["name"]

    def cells(self):
        cs, _, _ = footprint(self.type, self.rot)
        return [(self.x + a, self.y + b) for a, b in cs]

    def size(self):
        _, w, h = footprint(self.type, self.rot)
        return w, h

    def centre(self):
        w, h = self.size()
        return (self.x + (w - 1) / 2) * TILE, (self.y + (h - 1) / 2) * TILE

    def range_world(self):
        r = B[self.type]["native"]["Range"]
        if isinstance(r, list):
            r = r[min(self.lvl, len(r) - 1)]
        return r

    def pos(self):
        return (self.x, self.y, self.rot)


def in_range(src, tgt, r=None):
    """BuildingUtl.IsInRange(src centre, src range, tgt)."""
    if r is None:
        r = src.range_world()
    sx, sy = src.centre()
    x0, x1, y0, y1 = sx - r, sx + r, sy - r, sy + r
    ct = B[tgt.type]["collider_type"]
    if ct == 0:
        tx, ty = tgt.centre()
        w, h = tgt.size()
        return x1 >= tx - w * 0.5 and tx + w * 0.5 >= x0 and y1 >= ty - h * 0.5 and ty + h * 0.5 >= y0
    if ct == 1:
        for cx, cy in tgt.cells():
            wx, wy = cx * TILE, cy * TILE
            if x1 >= wx - CELL_HALF and wx + CELL_HALF >= x0 and y1 >= wy - CELL_HALF and wy + CELL_HALF >= y0:
                return True
        return False
    tx, ty = tgt.centre()
    return abs(tx - sx) <= r and abs(ty - sy) <= r


def owned_tiles(extra_chunks=()):
    tiles = set()
    chunks = [(c["cx"], c["cy"]) for c in SAVE["chunks"] if c["purchased"]] + list(extra_chunks)
    for cx, cy in chunks:
        for x in range(cx * 8, cx * 8 + 8):
            for y in range(cy * 6, cy * 6 + 6):
                tiles.add((x, y))
    return tiles


def town_from_save(scaffold_ids=()):
    out = []
    for b in SAVE["buildings"]:
        st = "kScaffold" if b["id"] in scaffold_ids else b["state"]
        out.append(Bld(b["id"], b["type"], b["x"], b["y"], b["rotation"], b["upgrade_lvl"], st))
    return out


def validate(layout, tiles):
    probs, occ = [], {}
    for b in layout:
        for c in b.cells():
            if c not in tiles:
                probs.append(f"{b.name} #{b.id} cell {c} outside owned tiles")
            if c in occ:
                probs.append(f"{b.name} #{b.id} overlaps {occ[c].name} #{occ[c].id} at {c}")
            occ[c] = b
    return probs


# ---------------------------------------------------------------- harvest-area geometry


def occupancy(layout, build_all=False):
    occ = {}
    for b in layout:
        if b.planned and not build_all:
            continue
        for c in b.cells():
            occ[c] = b
    return occ


def first_hit(occ, tiles, x0, aim, step=0.1, max_len=40.0):
    """March a ray (ball radius 0) from just below row 0 along aim: (first bouncing building, cells passed);
    'edge' when it leaves the owned tiles first. Tile (x, y) spans x*1.125 +- 0.5625."""
    x, y = x0, -0.5 * TILE - 0.01
    n = math.hypot(*aim)
    dx, dy = aim[0] / n * step, aim[1] / n * step
    path = []
    for _ in range(int(max_len / step)):
        x += dx
        y += dy
        c = (round(x / TILE), round(y / TILE))
        if c[1] < 0:
            continue
        if c not in tiles:
            return "edge", path
        b = occ.get(c)
        if b is not None and bounces(b.type):
            return b, path
        if not path or path[-1] != c:
            path.append(c)
    return None, path


def playfield(occ, tiles):
    """Cells a launched worker can reach: non-bouncing cells (wheat, empty) connected to row 0."""
    y0 = min(y for _, y in tiles)
    free = {c for c in tiles if c not in occ or not bounces(occ[c].type)}
    entry = {c for c in free if c[1] == y0}
    seen, stack = set(entry), list(entry)
    while stack:
        cx, cy = stack.pop()
        for n in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
            if n in free and n not in seen:
                seen.add(n)
                stack.append(n)
    return seen, entry


def exposed(b, field):
    return sum(1 for cx, cy in b.cells()
               if any(n in field for n in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1))))


# ---------------------------------------------------------------- relations and score
#
# The score is the town's value in gold equivalents per hour (tools/economy.py): resources per hour from the
# steady-state production model (tiles regrow, harvesters share what regrows, a harvest collects what the tiles
# the workers reach hold), XP per hour from active XP auras, build points per hour on exposed scaffolds, each times
# its value; plus smaller structural terms in the same unit (W, gold equivalents per hour) and a cost per moved
# building. House abilities count only while their resident is at the level that turns them on (economy.py
# lookahead_levels values the ones a few levels away, discounted).

W = {                       # structural terms, gold equivalents per hour
    "has_entry": 5.0,       # the harvest area touches the launch edge (without it there is no harvest at all)
    "launch_reach": 2.0,    # some launch x on an open column, at the save's aim, hits the launch-lane house first
    "launch_first": 1.5,    # ... at the save's own launch x (both only while that house's ability is active)
    "launch_row0": 0.5,
    "wall_exposed": 0.2,    # bouncing resource tile with a side on the harvest area (momentum; its stock is counted
                            # in the harvest burst)
    "empty_in_field": -0.05,  # empty tile inside the harvest area (workers wander)
}
MOVE_COST = 0.2             # per building moved (gold equivalents per hour a move must earn)
STAGE2_WEIGHT = 0.5         # the same value counted again with planned buildings built
CONF = {"opts": {}, "values": {}}
RES_KEY = {"kWheat": "wheat", "kWood": "wood", "kStone": "stone", "kGem": "crystal", "kGold": "gold"}
_CACHE = {}


def configure(lookahead_levels=None, harvests_per_hour=None, values=None, **opts):
    """Set economy options (economy.DEFAULT_OPTS keys) and value overrides for every later score."""
    if lookahead_levels is not None:
        opts["lookahead_levels"] = lookahead_levels
    if harvests_per_hour is not None:
        opts["harvests_per_hour"] = harvests_per_hour
    CONF["opts"] = {**CONF["opts"], **opts}
    if values is not None:
        CONF["values"] = dict(values)
    _CACHE.clear()


def needs_bp(b):
    return economy.needs_bp(b)


def sources(L):
    """[(i, kind, candidate target mask, filtered by built)] for every source of an in-range relation, in index
    order. kind: ws / house (harvesters), regrow, aura_house / aura_stat / aura_any / aura_scaffold."""
    ro = [roles(b.type) for b in L]
    n = len(L)
    out = []
    for i, r in enumerate(ro):
        if "harvest" in r:
            res, kind = r["harvest"]
            cand = sum(1 << j for j in range(n) if ro[j].get("resource") == res)
            out.append((i, "ws" if kind == "workstation" else "house", cand, True))
        if "regrow" in r:
            cand = sum(1 << j for j in range(n) if ro[j].get("resource") == r["regrow"])
            out.append((i, "regrow", cand, True))
        if "aura" in r:
            kind = r["aura"]
            if kind == "house":
                cand, filt = sum(1 << j for j in range(n) if ro[j]["cat"] == "kHousing" and j != i), False
            elif kind == "stat":
                cand, filt = sum(1 << j for j in range(n) if ro[j]["stat"]), False
            elif kind == "any":
                cand, filt = sum(1 << j for j in range(n) if j != i and "resource" not in ro[j]), True
            else:
                cand, filt = sum(1 << j for j in range(n) if needs_bp(L[j])), True
            out.append((i, "aura_" + kind, cand, filt))
    return out


def model(L, src=None):
    """economy.build_model for layout L (cached on the buildings' identity, level and state)."""
    key = ("m", id(SAVE), tuple((b.id, b.type, b.lvl, b.state, b.planned) for b in L))
    M = _CACHE.get(key)
    if M is None:
        if src is None:
            src = sources(L)
        M = _CACHE[key] = economy.build_model(L, SAVE, CONF["opts"], roles, [(i, k) for i, k, _, _ in src])
        if len(_CACHE) > 64:
            _CACHE.clear()
            _CACHE[key] = M
    return M


def lane_weight(L, built_mask):
    """Weight of the launch-lane ability: the best launch-lane house built in this stage (0 when none is active)."""
    w = 0.0
    for i, b in enumerate(L):
        if built_mask >> i & 1 and roles(b.type).get("launch"):
            w = max(w, model_b(L, i).get("launch_w", 0.0))
    return w


def model_b(L, i):
    return model(L)["b"][i]


def sim_mode():
    return economy.opts_with(CONF["opts"]).get("harvest_model", "sim") == "sim"


def structure_value(entry, reach, first, row0, walls, empty, lane_w):
    """Structural terms of the reach proxy (harvest_model 'reach'). With the simulated harvest (the default) they are
    0: the simulation already counts what the workers reach, the launch lane and the field's shape."""
    if sim_mode():
        return 0.0
    return (W["has_entry"] * entry + lane_w * (W["launch_reach"] * reach + W["launch_first"] * first
                                               + W["launch_row0"] * row0)
            + W["wall_exposed"] * walls + W["empty_in_field"] * empty)


_HCACHE = {}


def crew_order(launch):
    """Worker launch order carried in a launch tuple (x, aim[, order]); None: the save's CharWorkerOrder."""
    return tuple(launch[2]) if len(launch) > 2 and launch[2] else None


def aim_mode():
    """'human' (default: a player aiming by eye) or 'scripted' (the helper aims): which aim the score assumes."""
    return CONF["opts"].get("aim") or "human"


def aim_spec_of(mode=None):
    """The aim spread of a mode (harvest_sim.AIM_MODES); --aim-deg/--aim-x-tiles/--aim-dist change 'human'."""
    mode = mode or aim_mode()
    sp = harvest_sim.aim_spec(mode)
    if mode == "human":
        o = CONF["opts"]
        for ck, k in (("aim_deg", "deg"), ("aim_x", "x"), ("aim_dist", "dist")):
            if o.get(ck) is not None:
                sp[k] = o[ck]
    return sp


def aim_set(launch, runs, mode=None, seed=0, stratified=True):
    """The launches one evaluation simulates: `runs` launches spread around `launch` as the aim mode says."""
    return harvest_sim.aim_launches((launch[0], launch[1]), runs, aim_spec_of(mode), seed, stratified)


def exact_aim():
    """Helper aim with one-run scoring and the aim written into the game (4 Dec): every score, the check, the pick,
    staffing and benchmarks use the ONE exact run at the planned aim; several runs only for hand aim."""
    return bool(ONE_RUN.get("on") and ONE_RUN.get("written", True))


def score_runs():
    """Simulated harvests per evaluation of the score: harvest_runs (12) launches spread by the human aim (+-6
    degrees), scripted_runs (8) by the helper's measured error in scripted aim (engine-rs's +-0.05 degrees, x exact; it was
    ONE exact harvest until 2 Dec evening, which tuned layouts to a knife edge of a chaotic path). Inside checking():
    CHECK_RUNS in both modes."""
    if exact_aim() and aim_mode() == "scripted":
        return 1
    if CONF["opts"].get("check_runs"):
        return CONF["opts"]["check_runs"]
    o = economy.opts_with(CONF["opts"])
    return o["scripted_runs"] if aim_mode() == "scripted" else o["harvest_runs"]


def score_launches(launch, runs=None):
    """The launches the score simulates: aim_set(launch, runs), stratified over the aim mode's spread. Inside
    checking(): harvest_check's launches (the aim mode's spread, seed CHECK_SEED, not stratified)."""
    if CONF["opts"].get("check_runs"):
        return aim_set(launch, runs or score_runs(), seed=CHECK_SEED, stratified=False)
    return aim_set(launch, runs or score_runs())


CHECK_RUNS = 64   # simulated harvests of the independent check (harvest_check, check_score)
CHECK_SEED = 7    # its seed: other launches, stock draws and Gold Mine rolls than the search's (seed 0)


class checking:
    """with checking(): every score is the independent check's: CHECK_RUNS simulated harvests over the aim mode's
    spread (scripted: +-0.5 degrees; human: +-6 degrees) with seed CHECK_SEED, the same launches, stock draws and run
    seeds as harvest_check. The search's own score in scripted aim is ONE exact harvest, and a layout can be tuned to a
    knife edge there (2 Dec 16:18: 165 build points at the exact launch, 63 on average within +-0.5 degrees); the
    check score is how layouts from different searches and earlier plans are compared (pick_final)."""

    def __enter__(self):
        self.saved = CONF["opts"]
        CONF["opts"] = {**self.saved, "check_runs": CHECK_RUNS}

    def __exit__(self, *exc):
        CONF["opts"] = self.saved


def check_score(L, tiles, base, launch):
    """total_score(...)[0] with the independent check's harvests (checking())."""
    with checking():
        return total_score(L, tiles, base, launch)[0]


class aim_as:
    """with aim_as('scripted'): score in that aim mode for a while (reports show both modes)."""

    def __init__(self, mode, **spec):
        self.mode, self.spec = mode, spec

    def __enter__(self):
        self.saved = CONF["opts"]
        CONF["opts"] = {**self.saved, "aim": self.mode, **self.spec}

    def __exit__(self, *exc):
        CONF["opts"] = self.saved


def stage_crew(L, bmask, launch):
    """The crew a harvest of this stage sends: the save's (or the launch's) order, minus the characters staffing
    a Gold Mine built in this stage (CONF opts 'staff' {building id: char type} for planned mines)."""
    staff = CONF["opts"].get("staff") or {}
    excl = {c for bid, c in staff.items() for i, b in enumerate(L) if b.id == bid and bmask >> i & 1}
    return harvest_sim.crew_from_save(SAVE, exclude=excl, order=crew_order(launch))


def harvest_fn(L, tiles, bmask, launch):
    """economy.evaluate()'s harvest callback for the stage bmask of L: the mean of harvest_runs simulated harvests
    (tools/harvest_sim.ensemble_stock: launches spread around `launch` by the aim mode (aim_set), tile stock sampled
    from the idle model,
    seed 0, so the same layout and launch always give the same number). Cached on everything it depends on."""
    if not sim_mode():
        return None

    def ident():
        """What fn's result depends on beyond the stage and stock_params: the main launch (position, direction,
        worker order), its aim spread and run count (also in gatherer_hut.wrap_harvest's cache key), and the
        simulator's frame rate and frame time spread (harvest_sim.DEFAULT_OPTS, --fps / --frame-jitter)."""
        return (tuple(sorted(aim_spec_of().items())), launch[0], tuple(launch[1]), crew_order(launch), score_runs(),
                harvest_sim.DEFAULT_OPTS["fps"], harvest_sim.DEFAULT_OPTS["frame_jitter"])

    def fn(stock_params):
        runs = score_runs()
        key = (ident(), id(SAVE), bmask, tuple((b.id, b.type, b.x, b.y, b.rot, b.lvl, b.state) for i, b in enumerate(L)
                                               if bmask >> i & 1),
               tuple(sorted(stock_params.items())), tuple(sorted((CONF["opts"].get("staff") or {}).items())),
               bool(CONF["opts"].get("check_runs")))
        r = _HCACHE.get(key)
        if r is None:
            field = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
            crew = stage_crew(L, bmask, launch)
            ce, sm = harvest_sim.town_bonuses(L, bmask)
            r = harvest_sim.ensemble_stock(field, crew, (launch[0], launch[1]), stock_params,
                                           runs=runs, clock_extra=ce, speed_mult=sm,
                                           launches=score_launches(launch, runs),
                                           seed=CHECK_SEED if CONF["opts"].get("check_runs") else 0)
            if len(_HCACHE) > 20000:
                _HCACHE.clear()
            _HCACHE[key] = r
        return r
    if any(b.type == harvest_sim.HUT for b in L):
        import gatherer_hut  # a staffed Gatherer's Hut's runs join the harvest's income (tools/gatherer_hut.py)
        return gatherer_hut.wrap_harvest(L, tiles, bmask, fn, SAVE, ident)
    return fn


def wheat_untouched(L, bmask, hv):
    """Wheat fields built in stage bmask that none of the simulated harvests touched (hv: harvest_fn's result)."""
    if not hv:
        return 0
    return sum(1 for i, b in enumerate(L) if bmask >> i & 1 and b.type == "kWheatField" and hv["bounces"][i] == 0)


def site_penalty(M, bmask, hv):
    """Build first: site_penalty x economy.site_shortfall (0 unless opts site_min_bp > 0)."""
    o = M["opts"]
    if not o["site_min_bp"]:
        return 0.0
    return o["site_penalty"] * economy.site_shortfall(M, bmask, hv)[0]


def frag_cells(occ, tiles):
    """COMPACT (3 Dec: resource tiles in the smallest area round their harvesters and the bounce path, free
    land outside it in usable blocks): the free owned tiles (not in occ) that no all-free 2 x 2 block covers."""
    free = {c for c in tiles if c not in occ}
    cov = set()
    for x, y in free:
        sq = ((x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1))
        if all(c in free for c in sq):
            cov.update(sq)
    return len(free - cov)


RULE_KEYS = ("fort_site_penalty", "fort_hub_weight", "inert_bounce_penalty", "frag_penalty")
# layout.py's command-line defaults for the rules of 3 Dec (economy's are 0, so a bare configure() and the
# engines' parity fixtures score as before): fortress hub at the tile rule's strength (400 per site out of range,
# the potential at its full build-point value), 1 gold equivalent per inert bounce (a staffed Gold Mine bounce mines
# 1..bonus gold: about half of one), 30 per free cell no 2 x 2 building fits
# 0 since 4 Dec (Director's decision): the score is real income per hour; these terms stand for no loss the harvest
# itself does not already show (an inert bounce's time is missing from production; a dead tile produces nothing)
RULE_DEFAULTS = {"fort_site_penalty": 0.0, "fort_hub_weight": 0.0, "inert_bounce_penalty": 0.0, "frag_penalty": 0.0}


def rule_terms(M, active, built, hv, frag, V):
    """(penalty, parts) of the reference layout rules of 3 Dec for one stage, in gold equivalents per hour: fortress hub
    (fort_site_penalty per site out of the Fortress's range, minus fort_hub_weight x the value of its potential build
    points: economy.fortress_hub), walls that earn (inert_bounce_penalty per inert bounce per harvest:
    economy.inert_bounces) and compact (frag_penalty per free cell no 2 x 2 block covers: frag_cells). 0 when every
    weight is 0 (the default outside the command line)."""
    o = M["opts"]
    if not any(o.get(k) for k in RULE_KEYS):
        return 0.0, None
    hph = o["harvests_per_hour"]
    pot, out = economy.fortress_hub(M, active, built, hv)
    inert = economy.inert_bounces(M, built, hv, active)
    parts = {"fort_out": o.get("fort_site_penalty", 0.0) * len(out),
             "fort_hub": o.get("fort_hub_weight", 0.0) * V["bp"] * pot * hph,
             "inert": o.get("inert_bounce_penalty", 0.0) * inert * hph,
             "frag": o.get("frag_penalty", 0.0) * frag,
             "fort_potential": pot, "fort_sites_out": out, "inert_bounces": inert, "frag_cells": frag}
    return parts["fort_out"] - parts["fort_hub"] + parts["inert"] + parts["frag"], parts


def wheat_penalty(L, bmask, hv):
    """--wheat-touch W: W gold equivalents per hour off the score for each wheat field the harvest never touches
    (0, the default: no penalty; the score alone decides whether harvest wheat is worth the room)."""
    w = CONF["opts"].get("wheat_touch") or 0.0
    return w * wheat_untouched(L, bmask, hv) if w else 0.0


def values():
    """(values, explanation): gold-equivalent value per unit, derived from the save's own town (economy
    .derive_values) with CONF overrides applied. Cached per save and configuration."""
    key = ("v", id(SAVE))
    v = _CACHE.get(key)
    if v is None:
        base, tiles, launch = town_from_save(), owned_tiles(), launch_params()
        with aim_as("human", aim_deg=None, aim_x=None, aim_dist=None, check_runs=None):  # one value scale for both aim modes
            r = relations(base, tiles, launch, V=False)
        M = r["model"]
        rates = economy.rates_per_hour(r["economy"], M["opts"]["harvests_per_hour"])
        v = _CACHE[key] = economy.derive_values(SAVE, rates, M["opts"], CONF["values"])
    return v


def relations(layout, tiles, launch, build_all=False, V=None):
    """Everything the score and the overlays need about one stage of a layout. V: values to score with (None: the
    derived ones; False: rates only, no value)."""
    built = [b for b in layout if build_all or not b.planned]
    bmask = sum(1 << i for i, b in enumerate(layout) if build_all or not b.planned)
    occ = occupancy(layout, build_all)
    res_tiles = [b for b in built if "resource" in roles(b.type)]
    houses = [b for b in layout if roles(b.type)["cat"] == "kHousing"]
    rel = {"reach": {}, "metrics": {}}
    ws_cov, house_cov, regrow_cov = set(), set(), set()
    m = {k: 0 for k in ("aura_house", "aura_stat", "aura_any", "aura_scaffold")}
    src = sources(layout)
    M = model(layout, src)
    active = []
    for k, (i, kind, cand, filt) in enumerate(src):
        if not bmask >> i & 1:
            continue
        s = layout[i]
        h = 0
        for j in range(len(layout)):
            if cand >> j & 1 and in_range(s, layout[j]):
                h |= 1 << j
        if filt:
            h &= bmask
        active.append((k, h))
        hit = [layout[j].id for j in range(len(layout)) if h >> j & 1]
        seen = rel["reach"].setdefault(s.id, [])
        seen += [x for x in hit if x not in seen]
        if kind in ("ws", "house"):
            (ws_cov if kind == "ws" else house_cov).update(hit)
        elif kind == "regrow":
            regrow_cov.update(hit)
        else:
            m[kind] = max(m[kind], len(hit))
    harvested = ws_cov | house_cov
    m["ws_cover"] = len(ws_cov)
    m["house_cover"] = len(house_cov)
    m["house_extra"] = len(house_cov - ws_cov)
    m["regrow_cover"] = len(regrow_cov & harvested)
    field, entry = playfield(occ, tiles)
    m["has_entry"] = int(bool(entry))
    m["entry_cols"] = sorted(c[0] for c in entry)
    lane = [b for b in layout if roles(b.type).get("launch") and (build_all or not b.planned)]
    lx, aim = launch[0], launch[1]
    hit, _ = first_hit(occ, tiles, lx, aim)
    m["first_hit"] = f"{hit.name}#{hit.id}" if isinstance(hit, Bld) else hit
    m["launch_first"] = int(any(hit is b for b in lane))
    m["launch_x"] = None
    if lane:
        xs = sorted({round((c + f) * TILE, 3) for c in m["entry_cols"] for f in (-0.3, 0.0, 0.3)},
                    key=lambda x: abs(x - lx))
        for x in xs:
            h, _ = first_hit(occ, tiles, x, aim)
            if any(h is b for b in lane):
                m["launch_x"] = x
                break
    m["launch_reach"] = int(m["launch_x"] is not None)
    m["launch_row0"] = int(any(c[1] == 0 for b in lane for c in b.cells()))
    walls = [b for b in res_tiles if bounces(b.type)]
    scaff = [b for b in built if needs_bp(b)]
    m["wall_exposed"] = sum(1 for b in walls if exposed(b, field))
    m["n_walls"] = len(walls)
    m["scaffold_exposed"] = sum(1 for b in scaff if exposed(b, field))
    m["n_scaffolds"] = len(scaff)
    m["empty_in_field"] = sum(1 for c in field if c not in occ)
    m["field_cells"] = len(field)
    m["empty_total"] = len(tiles) - len(occ)
    rs = sorted({roles(t.type)["resource"] for t in res_tiles})
    m["n_res"] = {r: sum(1 for t in res_tiles if roles(t.type)["resource"] == r) for r in rs}
    m["ws_cover_by_res"] = {r: sum(1 for t in res_tiles if t.id in ws_cov and roles(t.type)["resource"] == r)
                            for r in rs}
    m["n_houses"] = len(houses) - 1 if any(roles(h.type).get("aura") == "house" for h in houses) else 0
    reached = 0
    for i, b in enumerate(layout):
        if bmask >> i & 1 and any(c in field or (c[0] + 1, c[1]) in field or (c[0] - 1, c[1]) in field
                                  or (c[0], c[1] + 1) in field or (c[0], c[1] - 1) in field for c in b.cells()):
            reached |= 1 << i
    lane_w = lane_weight(layout, bmask)
    if V is None:
        V = values()[0]
    val, info = economy.evaluate(M, active, reached, bmask, V or None, detail=True,
                                 harvest=harvest_fn(layout, tiles, bmask, launch))
    hv = info.get("harvest")
    if hv:
        m["wheat_untouched"] = wheat_untouched(layout, bmask, hv)
        m["harvest"] = {RES_KEY.get(r, r): round(u, 2) for r, u in sorted(hv["collected"].items())}
        m["harvest"]["gold"] = round(hv["gold"], 2)
        m["harvest"]["build_pts"] = round(hv["bp"], 2)
        m["launch_used"] = [round(launch[0], 3), [round(launch[1][0], 4), round(launch[1][1], 4)]]
        rel["harvest"] = hv
    hph = M["opts"]["harvests_per_hour"]
    rates = economy.rates_per_hour(info, hph)
    for r, key in (("kWheat", "wheat_h"), ("kWood", "wood_h"), ("kStone", "stone_h"), ("kGold", "gold_h")):
        m[key] = round(rates[r], 2)
    m["xp_h"] = round(info["xp_h"], 2)
    m["bp_h"] = round(info["bp_h"], 2)
    m["site_future_h"] = {RES_KEY.get(r, r): round(u, 2) for r, u in info["site_h"].items() if u}
    m["lane_weight"] = lane_w
    if val is not None:
        sv = structure_value(m["has_entry"], m["launch_reach"], m["launch_first"], m["launch_row0"],
                             m["wall_exposed"], m["empty_in_field"], lane_w)
        prod = sum(V.get(r, 0.0) * rates[r] for r in economy.RES)
        m["v_production"] = round(prod, 3)
        m["v_xp"] = round(V["xp"] * info["xp_h"], 3)
        m["v_bp"] = round(V["bp"] * info["bp_h"] + V["stat"] * info["stat"], 3)
        m["v_site_future"] = round(sum(V.get(r, 0.0) * u for r, u in info["site_h"].items()), 3)
        m["v_structure"] = round(sv, 3)
        pen = wheat_penalty(layout, bmask, hv)
        m["v_wheat_penalty"] = round(-pen, 3)
        if M["opts"]["site_min_bp"]:
            sp = site_penalty(M, bmask, hv)
            m["sites_short"] = economy.site_shortfall(M, bmask, hv)[1]
            m["v_site_penalty"] = round(-sp, 3)
            pen += sp
        if M["opts"]["dead_penalty"]:
            dead = economy.dead_tiles(M, active, bmask, hv, reached)
            dp = economy.dead_penalty(M, active, bmask, hv, reached)
            m["dead_tiles"] = len(dead)
            m["dead"] = [layout[t].id for t, _ in dead]
            m["v_dead_penalty"] = round(-dp, 3)
            pen += dp
        if M["opts"].get("site_job_penalty"):
            jp = economy.site_job_penalty(M, active, bmask, info, reached)
            m["sites_jobless"] = [layout[i].id for i in economy.site_jobless(M, active, bmask, info, reached)]
            m["v_site_job_penalty"] = round(-jp, 3)
            pen += jp
        rp, parts = rule_terms(M, active, bmask, hv, frag_cells(occ, tiles), V)
        if parts is not None:
            m["fort_potential"] = round(parts["fort_potential"], 2)
            m["fort_sites_out"] = [layout[i].id for i in parts["fort_sites_out"]]
            m["inert_bounces"] = round(parts["inert_bounces"], 2)
            m["frag_cells"] = parts["frag_cells"]
            m["v_rules"] = {k: round(parts[k], 3) for k in ("fort_out", "fort_hub", "inert", "frag")}
            pen += rp
        m["value"] = val + sv - pen
    rel["metrics"] = m
    rel["economy"] = info
    rel["model"] = M
    rel["active"], rel["reached"] = active, reached
    return rel


def raw_score(m):
    return m["value"]


def moved(layout, base):
    bp = {b.id: set(b.cells()) for b in base}
    return [b for b in layout if not b.planned and b.id in bp and bp[b.id] != set(b.cells())]


def rust_total(L, tiles, base, launch):
    """engine-rs's score of one layout under CONF's options (inside checking(): its 64-harvest check)."""
    req = _rust_request(tiles, base, launch, 0, 0)
    for k in ("seconds", "iters", "movable", "tune_launch", "keep_bests", "keep_clean", "jobs", "progress_s", "seeds"):
        req.pop(k)
    req["opts"].update(deterministic=exact_aim(), reuse=False)  # helper aim: the check too is the one exact run
    req["layout"] = _blds_json(L)
    if SAVE_PATH is None or SAVE is not harvest_sim.RUST["obj"]:  # an in-memory save is not the file's
        req["save"] = SAVE
    return harvest_sim.rust_score(req)


def total_score(L, tiles, base, launch):
    """(score, relations, the planned stage's relations or None). In an engine-rs run (use_rust_checks) the score is engine-rs's
    and the relations' harvests are its too."""
    r1 = relations(L, tiles, launch)
    if harvest_sim.RUST["bin"] and sim_mode():
        return rust_total(L, tiles, base, launch), r1, relations(L, tiles, launch, True) if any(b.planned for b in L) else None
    s = raw_score(r1["metrics"]) - MOVE_COST * len(moved(L, base))
    r2 = None
    if any(b.planned for b in L):
        r2 = relations(L, tiles, launch, True)
        s += STAGE2_WEIGHT * raw_score(r2["metrics"])
    return s, r1, r2


# ---------------------------------------------------------------- simulated harvests reused run by run
#
# The search changes one or two buildings per trial, and most of a harvest's runs never come near them. A run's
# result depends only on what the run reads: the grid cells its raycasts examine, the grid cells its wheat pickup
# looks up, and the state of the buildings found there (stock held, Iron Fortress targets). The C core and run_py
# record those sets (harvest_sim run_c/run_py `seen`). A run of an earlier evaluation is reused as it is when
#   - the launch, worker order, aim spread, staff and run count are the same (then the run's launch and seed are),
#   - no building whose cells changed (old or new cells; for a wheat field the cells whose pickup lookup lists it)
#     is in the cells the run examined or looked up,
#   - every building the run read holds the same stock at the start of this run (sample_stock of this evaluation),
#   - and, if a scaffold or upgrade moved, the run bounced on no Iron Fortress (its targets are in-range based).
# Then every operation of the run is the same: each raycast reads the same cells with the same contents, so by
# induction the path, takes, build points and Gold Mine rolls are identical. Runs that fail the test are simulated
# again. The means are assembled by harvest_sim.aggregate_runs in run order, so the result is bit-identical to a
# fresh ensemble_stock (selftest_reuse checks it on thousands of random moves).

SCREEN_RUNS = 3      # runs of the screen (a subset of the score's runs: common random numbers)
SCREEN_Z = 2.0       # full evaluation when the screen estimate is within SCREEN_Z x RMS screen error of acceptance
SCREEN_CAL = 30      # full evaluations of changed harvests before the screen may reject anything
KEEP_BESTS = 40      # best states a search keeps for the final pick (the last ones it found)
KEEP_CLEAN = 20      # ... and the last best ones with no tile breaking the resource-tile rule
FEASIBLE_PER_SEARCH = 1  # acceptable ones (build sites reached, no pocket) each search hands back: its bests are
                         # assessed in check-score order, so the first acceptable one is that search's best acceptable
SCREEN_MAX_ASSESS = 8    # assessments (12 harvests each) per search when none is acceptable: the final screen of 12
                         # searches x 40 bests took 244 s of a 120 s search's 364 s (3 Dec, nothing acceptable)
REPAIR_P = 0.3       # share of building moves that repair a tile out of its harvesters' range, while one is
REPAIR_WIN = 7       # the repair move looks for slots within this many tiles of the harvester's origin


def repair_pairs(L):
    """[(t, [h, ...])] for the search's repair move: every wheat field, forest and boulder built in this stage (not
    planned) whose resource has a harvester in the stage (a workstation or a house that harvests it, harvest weight
    > 0: economy.tile_rule's range rule; a Farm or Lumberyard scaffold too, which harvests once built: harv_built),
    with the indices of those harvesters, both ascending. A tile breaks the range rule when none of its harvesters
    has it in range (in_range)."""
    M = model(L)
    bm = M["b"]
    harv = {}
    for i, b in enumerate(L):
        h = bm[i].get("harv")
        if not b.planned and "harvest" in roles(b.type) and h and h[2] and (h[3] > 0 or "harv_built" in bm[i]):
            harv.setdefault(h[0], []).append(i)
    out = []
    for t, b in enumerate(L):
        res = roles(b.type).get("resource")
        if not b.planned and res in economy.DEAD_RES and res in harv:
            out.append((t, harv[res]))
    return out


REPAIR_MAX_DISPLACED = 2  # the repair move may push at most this many buildings out of a tile's new spot


def repair_spots(tl, a, h, hk, rots, occupants, movable):
    """(x, y, rot) where tile building `a` would be in range of harvester `h` (layout index hk): over tl (the owned
    tiles, sorted) within REPAIR_WIN tiles of h's origin, each rotation in `rots` order, where a's cells are owned
    tiles holding at most REPAIR_MAX_DISPLACED other buildings, all movable and none of them h. occupants(x, y, rot):
    the ascending indices of the other buildings on those cells, or None when a cell is not an owned tile."""
    out = []
    for x, y in tl:
        if abs(x - h.x) > REPAIR_WIN or abs(y - h.y) > REPAIR_WIN:
            continue
        for rot in rots:
            occ_ = occupants(x, y, rot)
            if occ_ is None or len(occ_) > REPAIR_MAX_DISPLACED or hk in occ_ or not all(movable[o] for o in occ_):
                continue
            if in_range(h, Bld(0, a.type, x, y, rot)):
                out.append((x, y, rot))
    return out


def nearest_free(tl, d, rots, free):
    """The free spot (x, y, rot) for displaced building d nearest its current origin (squared origin distance, then
    tl order, then `rots` order): over the owned tiles, free(x, y, rot) says whether d fits; None when none does."""
    best, bd = None, None
    for x, y in tl:
        dd = (x - d.x) ** 2 + (y - d.y) ** 2
        if bd is not None and dd >= bd:
            continue
        for rot in rots:
            if free(x, y, rot):
                best, bd = (x, y, rot), dd
                break
    return best


def bounce_tiles(L):
    """The tiles the search's bounce repair watches: wheat fields, forests and boulders built in this stage whose
    resource has no harvester in the stage (so only the harvest's bounces take from them), ascending."""
    hb = harvesters_by_res(L)
    return [t for t, b in enumerate(L) if not b.planned and roles(b.type).get("resource") in economy.DEAD_RES
            and roles(b.type).get("resource") not in hb]


def new_best_traps(L, tiles, launch):
    """The search's pocket guard (3 Dec: scripted searches climbed into pockets the score does not see, e.g. a worker
    looping between the Iron Fortress and the bottom wall for 756 bounces, and every screened best trapped one): with
    CONF opts pocket_guard (layout.py's command line: off unless --pocket-guard), a new best gets pocket_check (the aim mode's spread,
    stopping at the first trapped run; a Fortress pocket the worker leaves is allowed), and one that traps a worker is
    not recorded as a best (the walk goes on: undoing such moves froze the climb on the 02:30 save of 3 Dec, where
    most improving states trap someone somewhere)."""
    # opt-in since 3 Dec (--pocket-guard; no trap veto by default): frequent traps only, more than 2 of the 12 runs
    # (engine-rs pocket::GUARD_MAX_TRAPPED)
    n = 2
    return bool(CONF["opts"].get("pocket_guard")) and pocket_check(L, tiles, launch, stop_at=n + 1)["trapped"] > n


BOUNCE_PATH_P = 0.5  # repairs of a tile out of its harvesters' range that try the bounce path (engine-rs search.rs)


def repair_lists(cur, pairs, btiles, mov_t, hv, thr_hit, thr_b=0.0):
    """(broken, weak, hot) for the search's repair move: broken = movable tiles of repair_pairs out of all their
    harvesters' range and, with a simulated harvest, not bounced reliably (thr_b bounces and thr_hit of the runs: the
    tile rule's bounce path passes them, fort-hub 3 Dec); weak = movable bounce_tiles hit in fewer than thr_hit of the accepted state's simulated
    harvests (hv: its stage-0 means, None without a simulated harvest); hot = buildings built in the stage that bounce
    workers and get at least 1 bounce in at least thr_hit of those harvests (where a weak tile goes next to)."""
    sim = hv is not None and thr_hit and "hit" in hv and len(hv["hit"]) > 0
    hit, bn = (hv["hit"], hv["bounces"]) if sim else (None, None)
    broken = [t for t, hs in pairs if mov_t[t] and not any(in_range(cur[h], cur[t]) for h in hs)
              and not (sim and bn[t] >= thr_b and hit[t] >= thr_hit)] if pairs else []
    weak, hot = [], []
    if sim:
        weak = [t for t in btiles if mov_t[t] and hit[t] < thr_hit]
        if weak or broken:
            hot = [k for k, b in enumerate(cur) if not b.planned and bounces(b.type) and bn[k] >= 1
                   and hit[k] >= thr_hit]
    return broken, weak, hot


def screen_set(runs, k=SCREEN_RUNS):
    """Indices of the screen's runs among `runs` stratified ones: spread over the aim strata."""
    return tuple(sorted({(runs * (2 * j + 1)) // (2 * k) for j in range(k)}))


class _Rec:
    __slots__ = ("key", "cm", "inst", "wpos", "ovc", "held", "runs", "complete")


class StageHarvest:
    """The simulated harvest of one stage (built mask) of a FastScore layout, reused run by run (see above).
    evaluate(launch, stock_params, subset) returns what harvest_fn's callback returns (the mean over `subset` of the
    score's runs, default all). The last evaluation and the last accepted one are kept (accept())."""

    def __init__(self, fs, bmask):
        self.fs, self.bmask = fs, bmask
        L = fs.L
        self.idx = [i for i in range(len(L)) if bmask >> i & 1]
        self.n = len(L)
        self.ce, self.sm = harvest_sim.town_bonuses(L, bmask)
        self.builders = {}
        self.wmask = {}
        self.peers = []
        self.wheat_all = {i for i, b in enumerate(L) if not bounces(b.type)}  # wheat fields, in this stage or not
        self.ref = self.last = None
        self.draws = harvest_sim.StockDraws(0)
        self.launch_cache = {}
        self.stats = {"runs": 0, "reused": 0, "evals": 0}
        self._setup(None)

    def _setup(self, staff_key):
        """Field, crew-independent facts and a PackBuilder per (staff, crew order)."""
        staff = dict(staff_key) if staff_key else (CONF["opts"].get("staff") or {})
        f = harvest_sim.Field(self.fs.L, self.fs.tiles, SAVE, stage_mask=self.bmask, opts={"staff": staff})
        self.field = f
        self.res = f.res
        self.wheat = set(f.wheat)
        self.res_idx = [i for i in range(self.n) if f.res[i]]
        self.forts = [i for i in range(self.n) if any(e and e[0] == "fort" for e in (f.effect[i], f.effect1[i]))]
        self.has_bp = [bool(f.bp_state[i]) for i in range(self.n)]
        self.staff_key = staff_key

    def builder(self, launch):
        staff = tuple(sorted((CONF["opts"].get("staff") or {}).items()))
        key = (staff, crew_order(launch))
        b = self.builders.get(key)
        if b is None:
            if staff != self.staff_key:
                self._setup(staff)
            crew = stage_crew(self.fs.L, self.bmask, launch)
            b = self.builders[key] = harvest_sim.PackBuilder(self.field, crew, self.ce, self.sm)
        return b

    def _wreg(self, b, t, x, y, rot):
        k = (t, x, y, rot)
        r = self.wmask.get(k)
        if r is None:
            r = 0
            for c in b.wheat_cells_of(Bld(-1, t, x, y, rot)):
                r |= 1 << c
            self.wmask[k] = r
        return r

    def evaluate(self, launch, params, subset=None):
        L, cm = self.fs.L, self.fs.cm
        runs = score_runs()
        spec = tuple(sorted(aim_spec_of().items())) if aim_mode() != "scripted" else ("exact",)
        staff = tuple(sorted((CONF["opts"].get("staff") or {}).items()))
        key = (launch[0], tuple(launch[1]), crew_order(launch), spec, staff, runs, aim_mode())
        lk = self.launch_cache.get(key)
        if lk is None:
            if len(self.launch_cache) > 256:
                self.launch_cache.clear()
            lk = self.launch_cache[key] = score_launches(launch, runs)
        bld = self.builder(launch)
        key = key + (tuple(bld.P0.chars), bld.P0.clock0, tuple(bld.P0.w_speed))
        base_held = bld.P0.held
        ks = range(runs) if subset is None else [k for k in subset if k < runs]
        new = _Rec()
        new.key, new.cm, new.inst = key, list(cm), self.bmask
        new.wpos = {i: (L[i].type, L[i].x, L[i].y, L[i].rot) for i in self.idx if i in self.wheat}
        # cells the Guild Hall's / Ball House's circle reaches outside their footprints (PackBuilder.overlay_of)
        new.ovc = {}
        for i in bld.ovb:
            if self.bmask >> i & 1:
                m_ = 0
                for q in bld.overlay_of(L[i]):
                    m_ |= 1 << q
                new.ovc[i] = m_
        new.held, new.runs = [None] * runs, [None] * runs
        cands = []
        # this stage's last and accepted evaluations, then the other stage's last one (the same state: the stages
        # differ only by the planned buildings, whose cells count as changed)
        for rec in (self.last, self.ref) + tuple(h.last for h in self.peers):
            if rec is None or rec.key != key or any(c is rec for c, _, _, _ in cands):
                continue
            ray = pick = 0
            moved_bp = False
            for i in range(self.n):
                a, b = self.bmask >> i & 1, rec.inst >> i & 1
                if not (a or b) or (a and b and cm[i] == rec.cm[i]):
                    continue
                if i in self.wheat_all:
                    if a:
                        pick |= self._wreg(bld, L[i].type, L[i].x, L[i].y, L[i].rot)
                    if b:
                        pick |= self._wreg(bld, *rec.wpos[i])
                else:
                    ray |= (cm[i] | new.ovc.get(i, 0) if a else 0) | (rec.cm[i] | rec.ovc.get(i, 0) if b else 0)
                moved_bp |= self.has_bp[i] or bool(self.fs.bp_any[i])
            cands.append((rec, ray, pick, bool(moved_bp and self.forts)))
        P = None
        results = []
        st = self.stats
        st["evals"] += 1
        for k in ks:
            held = self.draws.held(params, k, base_held)
            got = None
            for rec, ray, pick, fort in cands:
                e = rec.runs[k]
                if e is None:
                    continue
                r, (sr, sp, ss) = e
                if sr & ray or sp & pick:
                    continue
                if fort and any(r[0][f] for f in self.forts):
                    continue
                hd = rec.held[k]
                if hd != held:
                    dm = 0
                    for i in self.res_idx:
                        if hd[i] != held[i]:
                            dm |= 1 << i
                    if dm & ss:
                        continue
                got = e
                break
            st["runs"] += 1
            if got is None:
                if P is None:
                    P = bld.build(L)
                lx, (ax, ay) = lk[k]
                seen = []
                if harvest_sim._core() is not None:
                    r = harvest_sim.run_c(P, lx, ax, ay, k, seen=seen, held=held)
                else:
                    P.held = held
                    r = harvest_sim.run_py(P, lx, ax, ay, k, seen=seen)
                got = ((r[0], r[1], r[2], r[3]), tuple(seen))
            else:
                st["reused"] += 1
            new.runs[k], new.held[k] = got, held
            results.append(got[0])
        new.complete = all(e is not None for e in new.runs)
        self.last = new
        self.last_hv = harvest_sim.aggregate_runs(self.res, self.n, results)
        return self.last_hv

    def accept(self):
        """The last evaluation is the search's current state now: keep it as the reference."""
        if self.last is not None and self.last.complete:
            self.ref = self.last


# ---------------------------------------------------------------- incremental scoring for the search


class FastScore:
    """total_score(L, tiles, base, launch)[0], kept up to date move by move (selftest checks it equals the full
    score exactly). The town is a bit grid (one Python int per cell set); per building and objective:
      in-range pairs   one bitmask of building indices per source (sources(L): harvesters, regrowth boosters,
                       auras); a move recomputes only the pairs involving the moved buildings, through a memo of
                       in_range keyed by (source kind, target kind, offset): every coordinate is a dyadic float
                       (tiles 1.125, ranges multiples of 1/64) so the rule is exactly translation-invariant
      harvest area     flood fill by bit shifts, memoised on the bouncing-cell mask
      launch rays      each ray's cell order does not depend on the layout (first_hit with nothing placed), so the
                       first hit is the first ray cell inside the bouncing mask
      economy          economy.evaluate on the same per-source masks, reached mask and built mask as relations()
      moved            per-building flag, refreshed for moved buildings only
    `supported` is False (use total_score) when the layout has overlapping cells, cells outside the owned tiles
    or repeated ids."""

    def __init__(self, L, tiles, base, launch):
        self.L, self.tiles = L, tiles
        n = len(L)
        self.n = n
        self._hv0 = self.hv_acc = None  # stage 0's simulated harvest: last full evaluation / last accepted state
        self._dead0 = self.dead_acc = None  # ... and its tiles breaking the resource-tile rule (count)
        ids = [b.id for b in L]
        cells = [c for b in L for c in b.cells()]
        self.supported = len(set(ids)) == n and len(set(cells)) == len(cells) and all(c in tiles for c in cells)
        if not self.supported:
            return
        xs = [x for x, _ in tiles]
        ys = [y for _, y in tiles]
        self.gx0, self.gy0 = min(xs) - 1, min(ys) - 1
        self.Wd = max(xs) - self.gx0 + 2
        self.tiles_mask = 0
        for c in tiles:
            self.tiles_mask |= 1 << self._bit(*c)
        ymin = min(ys)
        self.entry_row = [(x, self._bit(x, ymin)) for x in range(min(xs), max(xs) + 1) if (x, ymin) in tiles]
        self.row_y0 = 0  # cells with y == 0 (launch_row0)
        for (x, y) in tiles:
            if y == 0:
                self.row_y0 |= 1 << self._bit(x, y)
        self._masks = {}
        self.launch = launch
        lx = launch[0]
        self._ray_lx = self._ray(lx)
        self._col_rays = {}
        self._geo = {}
        # static per-building facts
        ro = [roles(b.type) for b in L]
        self.planned = [b.planned for b in L]
        self.has2 = any(self.planned)
        self.bounce = [bounces(b.type) for b in L]
        self.lane = [bool(r.get("launch")) for r in ro]
        self.wall = [("resource" in r) and bo for r, bo in zip(ro, self.bounce)]
        self.built = [sum(1 << i for i in range(n) if not self.planned[i]), (1 << n) - 1]
        self.src = sources(L)
        self.M = model(L, self.src)
        self.V = values()[0]
        self.lane_w = [lane_weight(L, self.built[st]) for st in (0, 1)]
        self.own_src = [[] for _ in range(n)]
        self.dep_src = [[] for _ in range(n)]
        for k, (i, _, cand, _) in enumerate(self.src):
            self.own_src[i].append(k)
            for j in range(n):
                if j != i and cand >> j & 1:
                    self.dep_src[j].append(k)
        # in_range memo: exact under translation only when every coordinate is a small dyadic number
        self.dyadic = all((b.range_world() * 64).is_integer() for b in L)
        kind_of = {}
        for b in L:
            kind_of.setdefault((b.type, b.lvl), len(kind_of))
        self.kind = [kind_of[(b.type, b.lvl)] for b in L]
        self._pair = {}
        self.base_cells = {b.id: frozenset(b.cells()) for b in base}
        # per-stage lists (stage 0: planned buildings left out, stage 1: everything)
        self.stages_of = [[st for st in (0, 1) if self.built[st] >> i & 1] for i in range(n)]
        self.walls_of = [[i for i in range(n) if self.wall[i] and self.built[st] >> i & 1] for st in (0, 1)]
        bpm = self.M["bp_mask"]
        self.reach_of = [[i for i in range(n) if self.built[st] >> i & 1 and ("tile" in self.M["b"][i] or bpm >> i & 1)]
                         for st in (0, 1)]
        self.src_of = [[(k, filt) for k, (i, _, _, filt) in enumerate(self.src) if self.built[st] >> i & 1]
                       for st in (0, 1)]
        # dynamic state
        self.cm = [0] * n
        self.mv = [False] * n
        self.n_moved = 0
        self.om, self.bm, self.lm = [0, 0], [0, 0], [0, 0]
        self.hit = [0] * len(self.src)
        self.update(range(n))
        self.sh = None
        # StageHarvest reuses main-harvest runs; a Gatherer's Hut's income comes from harvest_fn (gatherer_hut)
        if sim_mode() and CONF["opts"].get("reuse", True) and not any(b.type == harvest_sim.HUT for b in L):
            self.bp_any = [needs_bp(b) for b in L]
            self.sh = [StageHarvest(self, self.built[st]) for st in ((0, 1) if self.has2 else (0,))]
            if self.has2:
                self.sh[1].peers = [self.sh[0]]

    def accept(self):
        """The search accepted the last scored state (StageHarvest keeps its runs as the reference; hv_acc: its stage-0
        harvest means, for the search's bounce repair)."""
        self.hv_acc, self.dead_acc = self._hv0, self._dead0
        for h in self.sh or ():
            h.accept()

    def harvest_stats(self):
        """{runs, reused, evals} over both stages: harvest runs asked for, of which reused, evaluations."""
        out = {"runs": 0, "reused": 0, "evals": 0}
        for h in self.sh or ():
            for k in out:
                out[k] += h.stats[k]
        return out

    def _bit(self, x, y):
        return (y - self.gy0) * self.Wd + (x - self.gx0)

    def mask(self, t, x, y, rot):
        """Cell mask of type t at (x, y, rot), or None when a cell is outside the owned tiles."""
        k = (t, x, y, rot)
        m = self._masks.get(k, -1)
        if m == -1:
            m = 0
            for a, c in footprint(t, rot)[0]:
                if (x + a, y + c) not in self.tiles:
                    m = None
                    break
                m |= 1 << self._bit(x + a, y + c)
            self._masks[k] = m
        return m

    def _ray(self, x0):
        """Bit positions a ray from x0 passes, in order, until it leaves the owned tiles."""
        _, path = first_hit({}, self.tiles, x0, self.launch[1])
        bits = [self._bit(*c) for c in path]
        return bits, sum(1 << p for p in set(bits))

    def _col_ray(self, col):
        r = self._col_rays.get(col)
        if r is None:
            r = self._col_rays[col] = [self._ray(round((col + f) * TILE, 3)) for f in (-0.3, 0.0, 0.3)]
        return r

    @staticmethod
    def _hits_lane(ray, bm, lane):
        bits, rm = ray
        if not rm & lane:
            return False
        for p in bits:
            if bm >> p & 1:
                return bool(lane >> p & 1)
        return False

    def _in_range(self, i, j):
        s, t = self.L[i], self.L[j]
        if self.dyadic:
            key = (self.kind[i], s.rot, self.kind[j], t.rot, t.x - s.x, t.y - s.y)
        else:
            key = (i, j, s.x, s.y, s.rot, t.x, t.y, t.rot)
        v = self._pair.get(key)
        if v is None:
            v = self._pair[key] = in_range(s, t)
        return v

    def update(self, idxs):
        """Refresh after the buildings at these indices moved (their Bld objects already hold the new position)."""
        L, cm = self.L, self.cm
        for sign in (0, 1):  # clear every old footprint first, then set the new ones (a swap trades cells)
            for i in idxs:
                if sign:
                    b = L[i]
                    cm[i] = self.mask(b.type, b.x, b.y, b.rot)
                c = cm[i]
                for st in self.stages_of[i]:
                    self.om[st] = self.om[st] | c if sign else self.om[st] & ~c
                    if self.bounce[i]:
                        self.bm[st] = self.bm[st] | c if sign else self.bm[st] & ~c
                    if self.lane[i]:
                        self.lm[st] = self.lm[st] | c if sign else self.lm[st] & ~c
        for i in idxs:
            b = L[i]
            if not self.planned[i]:
                mv = b.id in self.base_cells and self.base_cells[b.id] != frozenset(b.cells())
                self.n_moved += mv - self.mv[i]
                self.mv[i] = mv
        for i in idxs:
            for k in self.own_src[i]:
                cand = self.src[k][2]
                h, j = 0, 0
                while cand:
                    if cand & 1 and self._in_range(i, j):
                        h |= 1 << j
                    cand >>= 1
                    j += 1
                self.hit[k] = h
            for k in self.dep_src[i]:
                if self._in_range(self.src[k][0], i):
                    self.hit[k] |= 1 << i
                else:
                    self.hit[k] &= ~(1 << i)

    def _geometry(self, bm, lane):
        """(field mask, field-neighbour mask, has_entry, launch_first, launch_reach) for a bouncing mask."""
        key = (bm, lane)
        g = self._geo.get(key)
        if g is not None:
            return g
        free = self.tiles_mask & ~bm
        cols = [x for x, p in self.entry_row if free >> p & 1]
        f = sum(1 << p for x, p in self.entry_row if free >> p & 1)
        Wd = self.Wd
        while True:
            g2 = (f | f << 1 | f >> 1 | f << Wd | f >> Wd) & free
            if g2 == f:
                break
            f = g2
        dil = f << 1 | f >> 1 | f << Wd | f >> Wd
        first = reach = False
        if lane:
            first = self._hits_lane(self._ray_lx, bm, lane)
            reach = any(self._hits_lane(r, bm, lane) for c in cols for r in self._col_ray(c))
        g = (f, dil, bool(cols), first, reach)
        if len(self._geo) > 200000:
            self._geo.clear()
        self._geo[key] = g
        return g

    def _harvest(self, stage, built, subset):
        if self.sh is None:
            return harvest_fn(self.L, self.tiles, built, self.launch)
        h = self.sh[stage]
        return lambda params: h.evaluate(self.launch, params, subset)

    def _raw(self, stage, subset=None):
        """raw_score of one stage (0: built buildings only, 1: planned ones built too); subset: the score's runs to
        average (the search's screen), default all."""
        bm, lane, cm = self.bm[stage], self.lm[stage], self.cm
        field, dil, entry, first, reach = self._geometry(bm, lane)
        walls = sum(1 for i in self.walls_of[stage] if cm[i] & dil)
        near = field | dil
        reached = 0
        for i in self.reach_of[stage]:
            if cm[i] & near:
                reached |= 1 << i
        built, hit = self.built[stage], self.hit
        active = [(k, hit[k] & built if filt else hit[k]) for k, filt in self.src_of[stage]]
        val, info = economy.evaluate(self.M, active, reached, built, self.V,
                                     harvest=self._harvest(stage, built, subset))
        hv = info.get("harvest")
        if stage == 0 and subset is None:
            self._hv0 = hv
            self._dead0 = len(economy.dead_tiles(self.M, active, built, hv, reached))
        sv = structure_value(int(entry), int(reach), int(first), int(bool(lane & self.row_y0)), walls,
                             (field & ~self.om[stage]).bit_count(), self.lane_w[stage])
        # the same operations in the same order as relations(): value = val + sv - pen
        pen = wheat_penalty(self.L, built, hv)
        pen += site_penalty(self.M, built, hv)
        pen += economy.dead_penalty(self.M, active, built, hv, reached)
        if self.M["opts"].get("site_job_penalty"):
            pen += economy.site_job_penalty(self.M, active, built, info, reached)
        if any(self.M["opts"].get(k) for k in RULE_KEYS):
            pen += rule_terms(self.M, active, built, hv, self._frag(self.om[stage]), self.V)[0]
        return val + sv - pen

    def _frag(self, om):
        """frag_cells on the bit grid: free owned tiles no all-free 2 x 2 block covers (the grid's edge columns are
        padding, so a block never wraps a row)."""
        free = self.tiles_mask & ~om
        Wd = self.Wd
        a = free & free >> 1 & free >> Wd & free >> (Wd + 1)
        cov = a | a << 1 | a << Wd | a << (Wd + 1)
        return (free & ~cov).bit_count()

    def total(self, subset=None):
        s = self._raw(0, subset) - MOVE_COST * self.n_moved
        if self.has2:
            s += STAGE2_WEIGHT * self._raw(1, subset)
        return s


# ---------------------------------------------------------------- search (simulated annealing, time-boxed)


def overlaps(L):
    seen, k = set(), 0
    for b in L:
        for c in b.cells():
            k += c in seen
            seen.add(c)
    return k


def partners(b, L):
    """Buildings b wants to be near (targets for the 'move next to a partner' step)."""
    ro = roles(b.type)
    out = []
    for o in L:
        if o is b:
            continue
        rr = roles(o.type)
        if ("harvest" in ro and rr.get("resource") == ro["harvest"][0]) or \
           ("regrow" in ro and rr.get("resource") == ro["regrow"]) or \
           ("resource" in ro and (("harvest" in rr and rr["harvest"][0] == ro["resource"])
                                  or rr.get("regrow") == ro["resource"])) or \
           (ro.get("aura") == "house" and rr["cat"] == "kHousing") or \
           (ro["cat"] == "kHousing" and rr.get("aura") == "house"):
            out.append(o)
    return out


P_LAUNCH = 0.08   # share of search trials that move the launch (x, angle) or swap two workers in the order


def launch_range(tiles):
    """Launch x range (world units): over the bottom row's columns."""
    y0 = min(y for _, y in tiles)
    cols = [x for x, y in tiles if y == y0]
    return (min(cols) - 0.45) * TILE, (max(cols) + 0.45) * TILE


# World x a player can walk the launcher to in harvest mode (BasePlayer.ClampPlayerPos: one tile inside chunk 2,
# whatever land is owned; notes/harvest-aim.md "What a player can reach"). A launch the helper writes into the save may
# stand anywhere on the bottom row.
WALK_X = (18.5625, 25.3125)


def aim_launch_range(tiles):
    """The launch x a plan may use in the aim mode scored: by hand only where the player can walk the launcher (WALK_X),
    with the helper aiming the whole bottom row (launch_range)."""
    lo, hi = launch_range(tiles)
    if aim_mode() != "human":
        return lo, hi
    a, b = max(lo, WALK_X[0]), min(hi, WALK_X[1])
    return (a, b) if a <= b else (lo, hi)


def reachable_launch(launch, xr):
    """`launch` (x, aim, order) with its x inside xr and its aim inside the game's 20-160 degrees."""
    a = fdlibm.atan2(launch[1][1], launch[1][0])
    c = min(max(a, fdlibm.radians(AIM_MIN_DEG)), fdlibm.radians(AIM_MAX_DEG))
    aim = launch[1] if c == a else (fdlibm.cos(c), fdlibm.sin(c))
    return (min(max(launch[0], xr[0]), xr[1]), tuple(aim), *launch[2:])


def full_launch(launch):
    """(x, aim, order) with the save's worker order filled in."""
    order = crew_order(launch) or tuple((SAVE or {}).get("char_worker_order") or ())
    return (launch[0], tuple(launch[1]), order)


AIM_MIN_DEG, AIM_MAX_DEG = 20.0, 160.0  # the game clamps the harvest aim to 20-160 degrees (0 = right, 90 = up)


def launch_move(rnd, launch, xr):
    """A trial move of the launch, or None (most trials): nudge x, turn the aim, jump anywhere, or swap two workers in
    the launch order. Draws from rnd the same way in both search loops."""
    if rnd.random() >= P_LAUNCH:
        return None
    v = rnd.random()
    x, (ax, ay), order = launch
    a = fdlibm.atan2(ay, ax)
    if v < 0.4:
        x = min(max(x + rnd.uniform(-1.2, 1.2), xr[0]), xr[1])
    elif v < 0.8:
        a = min(max(a + fdlibm.radians(rnd.uniform(-6, 6)), fdlibm.radians(AIM_MIN_DEG)), fdlibm.radians(AIM_MAX_DEG))
    elif v < 0.9:
        x, a = rnd.uniform(*xr), fdlibm.radians(rnd.uniform(AIM_MIN_DEG, AIM_MAX_DEG))
    else:
        if len(order) < 2:
            return None
        i, j = rnd.sample(range(len(order)), 2)
        o = list(order)
        o[i], o[j] = o[j], o[i]
        order = tuple(o)
    return (x, (fdlibm.cos(a), fdlibm.sin(a)), order)


def available_char(save, c):
    """A character the player can send to work: unlocked and in the harvest order, or levelled, or played. The save marks
    kInfluencer ('The False Messiah', the Twitch-streaming character) unlocked at level 0, but it cannot be selected
    (2 Dec)."""
    return bool(c.get("unlocked")) and (c["type"] in (save.get("char_worker_order") or ()) or (c.get("lvl") or 0) > 0
                                        or (c.get("num_battles") or 0) > 0)


def unstaffed_mines(L, save=None):
    """Gold Mines (built or planned) with no worker in the save: the ones assign_staff staffs."""
    save = save or SAVE
    workers = {b["id"]: b.get("worker_char") for b in save["buildings"]}
    return [b for b in L if b.type == "kGoldMine" and b.state != "kScaffold" and not workers.get(b.id)]


def pick_staff(L, tiles, launch, taken=()):
    """The idle character (not working a workstation, not in `taken`) whose absence from the harvest costs least in
    gold equivalents, by simulating the current stage's harvest without each candidate. Returns (char, table)."""
    V = values()[0]
    bmask = sum(1 << i for i, b in enumerate(L) if not b.planned)
    field = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
    sm = harvest_sim.stock_model(L, tiles)
    ce, mult = harvest_sim.town_bonuses(L, bmask)
    runs = score_runs()

    def val(excl):
        crew = harvest_sim.crew_from_save(SAVE, exclude=excl, order=crew_order(launch))
        r = harvest_sim.ensemble_stock(field, crew, (launch[0], launch[1]), sm, runs=runs, clock_extra=ce,
                                       speed_mult=mult, launches=score_launches(launch, runs))
        return sum(V.get(k, 0.0) * u for k, u in r["collected"].items()) + V["bp"] * r["bp"]
    v0 = val(())
    rows = []
    for c in SAVE["chars"]:
        if not available_char(SAVE, c) or c.get("state") != "kIdle" or c["type"] in taken:
            continue
        gd = (c.get("harvest_upgrades") or {}).get("kExtraGoldMined", 0)
        rows.append((v0 - val((c["type"],)), -gd, c["type"]))
    rows.sort()
    return (rows[0][2] if rows else None), rows


def assign_staff(L, tiles, launch, want=""):
    """Staff every Gold Mine in L, built or planned, that has no worker in the save (CONF opts 'staff'): the character
    named in want ("kGoldMine=kRecaller"), else pick_staff(). The character then stays home from the harvest
    (stage_crew). Returns the decisions as text lines (also printed), so a mine left at 0 gold is visible."""
    want = dict(kv.split("=") for kv in want.split(",") if kv) if want else {}
    staff = dict(CONF["opts"].get("staff") or {})
    taken = set(staff.values())
    lines = []
    for b in unstaffed_mines(L):
        if b.id in staff:
            continue
        what = "planned" if b.planned else "built, no worker in the save"
        ch = want.get(b.type)
        if ch:
            cs = [c for c in SAVE["chars"] if c["type"] == ch]
            if not cs or not available_char(SAVE, cs[0]):
                lines.append(f"{b.name} #{b.id} ({what}): --staff {ch} is not an available character; picking instead")
                ch = None
            else:
                lines.append(f"{b.name} #{b.id} ({what}) staffed by {ch} (--staff); {ch} stays home from the harvest")
        if not ch:
            ch, rows = pick_staff([x for x in L if not x.planned], tiles, launch, taken)
            lines.append(f"{b.name} #{b.id} ({what}) staffed by {ch} (harvest value each idle character's absence "
                         "costs, gold equivalents per harvest: " + ", ".join(f"{t} {loss:.1f}" for loss, _, t in rows)
                         + ")" if ch else f"{b.name} #{b.id} ({what}): no idle character to staff it: it mines 0 gold")
        if ch:
            staff[b.id] = ch
            taken.add(ch)
    for line in lines:
        print(line, flush=True)
    if staff != (CONF["opts"].get("staff") or {}):
        configure(staff=staff)
    if any(b.type == harvest_sim.HUT for b in L):
        import gatherer_hut  # Gatherer's Huts: a worker and a direction each (tools/gatherer_hut.py)
        lines += gatherer_hut.assign_huts(L, tiles, launch, log=lambda m: print(m, flush=True))
    return lines


# ---------------------------------------------------------------- a forced first hit (--first-hit TYPE)
#
# 2 December: does launching into the Haunted House first (its first 2 bounces give a worker +25 % speed)
# beat the Gold Mine first? --first-hit TYPE keeps the search to launches whose exact aim first bounces on a building
# of that type (the first worker, the simulator's own raycast, every resource tile full), and the layout search moves
# buildings under the same rule. The score's launch spread (human aim) is not constrained: it is the same plan aimed
# by a person.


def first_hit_target():
    """The building type every searched launch must hit first (--first-hit), or None."""
    return CONF["opts"].get("first_hit") or None


def min_first_leg():
    """The shortest first leg (tiles from the launcher to the first collision) a launch may have (--min-first-leg),
    0 when off (the default since the call of 3 Dec: a tight first leg is better, since the preview line bends
    at the first hit and the job's aim check can measure both segments). Made for a checkable launch (3 Dec: the 02:30 plan's first hit, Boulder #58, sat next to the launcher, so the
    game's aim preview, drawn only up to the first collision, was too short for the harvest job's aim check, which
    refused to launch it twice)."""
    return CONF["opts"].get("min_first_leg") or 0.0


def launch_rules_on():
    """Whether launches are constrained (--first-hit or --min-first-leg): the search, best_launch and the final pick
    then check every launch with FirstBounce.ok."""
    return bool(first_hit_target() or min_first_leg())


class FirstBounce:
    """What the first worker bounces on first at a launch's exact aim, for layouts of the same buildings at other
    positions: harvest_sim.raycast_pack on the stage's grid (walls, the bottom edge, circles as circles), with every
    resource tile holding something. of(L, launch) -> layout index, harvest_sim.WALL / BOTTOM, or None."""

    def __init__(self, L, tiles, bmask=None):
        bmask = sum(1 << i for i, b in enumerate(L) if not b.planned) if bmask is None else bmask
        f = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
        self.pb = pb = harvest_sim.PackBuilder(f, [], 0.0, 1.0)
        if not hasattr(pb, "_cell_memo"):
            pb._cell_memo = {}
        P0 = pb.P0
        self.alive = [1 if P0.kind[i] in (1, 2) and (P0.res[i] == 0 or P0.held[i] > 0) else 0 for i in range(P0.n)]

    def of(self, L, launch):
        import types
        pb, P0 = self.pb, self.pb.P0
        grid = list(pb.base_grid)
        for i in pb.solid:
            for c in pb._cells(L[i]):
                grid[c] = i
        cx, cy = P0.cx, P0.cy
        if pb.circ:
            cx, cy = list(cx), list(cy)
            for i in pb.circ:
                cx[i], cy[i] = L[i].centre()
        ov = P0.ov
        if pb.ovb:
            ov = [-1] * (P0.gw * P0.gh)
            for i in pb.ovb:
                for q in pb.overlay_of(L[i]):
                    if ov[q] < 0:
                        ov[q] = i
        P = types.SimpleNamespace(grid=grid, gx0=P0.gx0, gy0=P0.gy0, gw=P0.gw, gh=P0.gh, kind=P0.kind, cx=cx, cy=cy,
                                  cr=P0.cr, bottom_top=P0.bottom_top, ov=ov)
        ax, ay = launch[1]
        an = math.sqrt(ax * ax + ay * ay)
        h = harvest_sim.raycast_pack(P, self.alive, launch[0], P0.player_y, ax / an, ay / an, 1e9)
        self.last_leg = math.inf if h is None else h[0] / TILE
        return None if h is None else h[3]

    def leg(self, L, launch):
        """Tiles from the launcher to the first collision at the exact launch (inf when there is none)."""
        self.of(L, launch)
        return self.last_leg

    def ok(self, L, launch, target=None):
        """True when the first bounce at the exact launch is a building of the target type (or there is no target) and
        the first leg is at least min_first_leg tiles (or there is no minimum). A red aim preview refuses nothing
        (4 Dec)."""
        target = target or first_hit_target()
        leg_min = min_first_leg()
        if not target and not leg_min:
            return True
        s = self.of(L, launch)
        if leg_min and self.last_leg < leg_min - 1e-9:
            return False
        return not target or (s is not None and s >= 0 and L[s].type == target)


def first_hit_launches(fb, L, tiles, launch, step_tiles=0.25, step_deg=1.0, target=None, xr=None):
    """Every launch on a grid (launch x every step_tiles, aim AIM_MIN_DEG-AIM_MAX_DEG every step_deg: the game
    clamps the aim to 20-160 degrees, so nothing outside can be launched; the launch's worker order) whose first bounce
    is a building of the target type. xr: the launch x range (default: the whole bottom row)."""
    xr = xr or launch_range(tiles)
    order = launch[2] if len(launch) > 2 else ()
    out = []
    x = xr[0]
    while x <= xr[1] + 1e-9:
        for k in range(int((AIM_MAX_DEG - AIM_MIN_DEG) / step_deg + 1e-9) + 1):
            a = fdlibm.radians(AIM_MIN_DEG + k * step_deg)
            ln = (x, (fdlibm.cos(a), fdlibm.sin(a)), order)
            if fb.ok(L, ln, target):
                out.append(ln)
        x += step_tiles * TILE
    return out


def force_first_hit(cur, tiles, launch, fb, fs, movable=None, log=print, max_scored=40):
    """A start that meets --first-hit: the best-scoring launch (fs, the search's FastScore) among the grid's launches
    that first hit the target; when there is none, the target building moves to the free spot (fs.update) whose best
    such launch scores most. Returns the launch (cur and fs are updated in place); SystemExit when nothing works."""
    target = first_hit_target()

    def best_of(cands):
        if len(cands) > max_scored:
            cands = [cands[round(k * (len(cands) - 1) / (max_scored - 1))] for k in range(max_scored)]
        best, bs = None, -math.inf
        for ln in cands:
            fs.launch = ln
            s_ = fs.total()
            if s_ > bs:
                best, bs = ln, s_
        return best, bs
    cands = first_hit_launches(fb, cur, tiles, launch)
    if cands:
        best, bs = best_of(cands)
        fs.launch = best
        log(f"  first hit {target}: {len(cands)} grid launches hit it first; start from x {best[0]:.2f}, "
            f"{fdlibm.degrees(fdlibm.atan2(best[1][1], best[1][0])):.1f} deg (score {bs:.1f})")
        return best
    # nothing reaches it: move a target building (to a free spot in the bottom rows, or by swapping places with
    # another building, as the search's own moves do) to where its best first-hit launch scores most
    occ = 0
    for c in fs.cm:
        occ |= c
    xs = sorted({x for x, _ in tiles})
    ys = sorted({y for _, y in tiles})
    tried = []   # (moves [(index, (x, y, rot))], launches)

    def probe(moves):
        old = [(k, cur[k].pos()) for k, _ in moves]
        for k, p_ in moves:
            cur[k].x, cur[k].y, cur[k].rot = p_
        c_ = first_hit_launches(fb, cur, tiles, launch, step_tiles=0.5, step_deg=3.0)
        for k, p_ in old:
            cur[k].x, cur[k].y, cur[k].rot = p_
        if c_:
            tried.append((moves, c_))
    for i, b in enumerate(cur):
        if b.type != target or (movable is not None and b.id not in movable):
            continue
        for rot in distinct_rots(b.type):
            for y in ys[:6]:
                for x in xs:
                    m = fs.mask(b.type, x, y, rot)
                    if m is not None and not m & occ & ~fs.cm[i]:
                        probe([(i, (x, y, rot))])
        for j, o in enumerate(cur):
            if j == i or (movable is not None and o.id not in movable):
                continue
            free = occ & ~fs.cm[i] & ~fs.cm[j]
            done = False
            for ra in [b.rot] + distinct_rots(b.type):
                ma = fs.mask(b.type, o.x, o.y, ra)
                if ma is None or ma & free:
                    continue
                for rb in [o.rot] + distinct_rots(o.type):
                    mb = fs.mask(o.type, b.x, b.y, rb)
                    if mb is not None and not mb & (free | ma):
                        probe([(i, (o.x, o.y, ra)), (j, (b.x, b.y, rb))])
                        done = True
                        break
                if done:
                    break
    if not tried:
        if not target:
            raise SystemExit(f"no launch on this start has a first leg of {min_first_leg():g} tiles or more "
                             "(--min-first-leg), and there is no first-hit building to move")
        raise SystemExit(f"--first-hit {target}: no launch hits a {target} first, and no free spot in the bottom six "
                         "rows or swap with another building changes that")
    best = None
    for moves, c_ in tried[:max_scored]:
        old = [(k, cur[k].pos()) for k, _ in moves]
        for k, p_ in moves:
            cur[k].x, cur[k].y, cur[k].rot = p_
        fs.update(tuple(k for k, _ in moves))
        ln, s_ = best_of(c_)
        if best is None or s_ > best[0]:
            best = (s_, moves)
        for k, p_ in old:
            cur[k].x, cur[k].y, cur[k].rot = p_
        fs.update(tuple(k for k, _ in moves))
    s_, moves = best
    for k, p_ in moves:
        cur[k].x, cur[k].y, cur[k].rot = p_
    fs.update(tuple(k for k, _ in moves))
    log(f"  first hit {target}: no launch reached it; moved " + ", ".join(
        f"{cur[k].name} #{cur[k].id} to {p_}" for k, p_ in moves) + f" ({len(tried)} candidate moves)")
    return force_first_hit(cur, tiles, launch, fb, fs, movable, log, max_scored)


def fortress_of(L, bmask=None):
    """Index of the Iron Fortress (kBrickHouse) built in this stage whose ability is active (its resident at the
    housing level that turns it on), else None."""
    for i, b in enumerate(L):
        if b.type == "kBrickHouse" and b.state != "kScaffold" and (bmask is None and not b.planned
                                                                     or bmask is not None and bmask >> i & 1):
            w, _, _ = economy.house_ability(b.type, SAVE, economy.opts_with({"lookahead_levels": 0}))
            if w >= 1:
                return i
    return None


def fortress_check(L, tiles, launch, runs=16, mode=None, seed=CHECK_SEED, build_all=False):
    """What the Iron Fortress gives one harvest of this stage: `runs` simulated harvests (run_py with its event log:
    the aim mode's spread around the launch, seed CHECK_SEED, tile stock sampled as harvest_check). The game's rule
    (BuildingInst.GetHitByWorker 0x1804B0610, kBrickHouse branch, read 2 Dec): when the Shieldbearer has his housing
    upgrade, every bounce on the Fortress adds GetStatBonusAmt (InfoStatBonusAmt[UpgradeLvl], the house's level =
    housing tier - 1, BaseGridMgr.OnHousingBuilt) to every other building in its range that is a scaffold or an
    upgrade in progress, no bounce limit. Returns {fort (id), bonus, bounces (mean per harvest), bp (mean per harvest,
    all sites), per_site {id: mean bp}, in_range [ids of build sites in its range], sites [ids of all build sites],
    text}; None when there is no active Fortress."""
    bmask = sum(1 << i for i, b in enumerate(L) if build_all or not b.planned)
    f = fortress_of(L, bmask)
    if f is None:
        return None
    field = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
    launch = full_launch(launch)
    crew = stage_crew(L, bmask, launch)
    ce, sm = harvest_sim.town_bonuses(L, bmask)
    model_ = harvest_sim.stock_model(L, tiles, bmask if build_all else None)
    P = harvest_sim.pack(field, crew, None, ce, sm)
    base_held = list(P.held)
    n = field.n
    stock = CONF["opts"].get("launch_stock")
    per = [0.0] * n
    direct = [0.0] * n  # build points from the site's own bounces (all its points minus the Fortress's)
    wasted = 0  # Fortress hits that gave no point (no site in range needing one: the hits after they all finished)
    nb = 0
    done_at = {}  # site -> [the Fortress bounce (count in that run) at which it completed, per run that completed it]
    jobs = []
    for k, (lx, (ax, ay)) in enumerate(aim_set(launch, runs, mode, seed, stratified=False)):
        st = harvest_sim.sample_stock(model_, random.Random(seed * 1000 + k + 1))
        if stock:
            st.update({i: u for i, u in stock.items() if i < n})
        jobs.append((lx, ax, ay, seed * 1000 + k, harvest_sim.held_of(st, base_held)))
    for r, log in harvest_sim.run_many(P, jobs, log=True):
        nb += r[0][f]
        fb = 0
        gave = {(ev[1], ev[2]) for ev in log if ev[0] == "fort" and ev[5] > 0}
        wasted += sum(1 for ev in log if ev[0] == "hit" and ev[3] == f and (ev[1], ev[2]) not in gave)
        run_fort = [0.0] * n
        for ev in log:
            if ev[0] == "fort":
                run_fort[ev[4]] += ev[5]
        for i in range(n):
            per[i] += run_fort[i]
            direct[i] += max(0.0, r[2][i] - run_fort[i])
        for ev in log:
            if ev[0] == "at" and ev[3] == f:
                fb += 1
            elif ev[0] == "complete":
                done_at.setdefault(ev[2], []).append(fb)
    e = field.effect[f] or field.effect1[f]
    sites = [i for i in range(n) if field.bp_state[i] and bmask >> i & 1]
    inr = [i for i in sites if i != f and in_range(L[f], L[i])]
    out = {"fort": L[f].id, "bonus": e[1] if e else 0, "bounces": nb / runs, "bp": sum(per) / runs,
           "per_site": {L[i].id: per[i] / runs for i in sites if per[i]}, "in_range": [L[i].id for i in inr],
           "sites": [L[i].id for i in sites], "runs": runs,
           "done_at": {L[i].id: v for i, v in done_at.items() if i in inr},
           "direct": {L[i].id: direct[i] / runs for i in sites if direct[i]}, "wasted_hits": wasted / runs,
           "site_rows": [{"id": L[i].id, "name": L[i].name, "in_range": i in inr,
                          "left": economy.bp_left(L[i], next((sb for sb in SAVE["buildings"] if sb["id"] == L[i].id), None)),
                          "from_fortress": per[i] / runs, "direct": direct[i] / runs} for i in sites]}
    out["text"] = (f"Iron Fortress #{L[f].id} (+{out['bonus']:g} per bounce): {out['bounces']:.1f} bounces, gives "
                   f"{out['bp']:.1f} build points per harvest; {len(inr)} of the {len(sites)} build sites are in its range"
                   + (" (" + ", ".join(f"{L[i].name} #{L[i].id} {per[i] / runs:.1f}" for i in inr) + ")" if inr else
                      " (it can only give build points to a scaffold or upgrade in its range)")
                   + f"; {wasted / runs:.1f} of its {nb / runs:.1f} hits a harvest give nothing (no site in range still "
                     f"needing points)"
                   + f"; {runs} harvests, {mode or aim_mode()} aim"
                   + "".join(f"; {L[i].name} #{L[i].id} ({economy.bp_left(L[i], next((sb for sb in SAVE['buildings'] if sb['id'] == L[i].id), None))} "
                             f"points) completes in {len(done_at.get(i, []))} of {runs} runs"
                             + (f", at Fortress bounce {sorted(done_at[i])[len(done_at[i]) // 2]} (median)"
                                if done_at.get(i) else "") for i in inr))
    return out


def pocket_check(L, tiles, launch, runs=12, mode=None, secs=None, build_all=False, stop_at=None):
    """Does a worker get trapped in a pocket? runs simulated harvests (the aim mode's spread around the launch, the
    tiles' mean stock), each worker's longest stretch inside a 2 x 2 tile box (harvest_sim.pocket_spans). Returns
    {runs, trapped (runs with a worker stuck longer than secs), worst {secs, char, shapes}, text}."""
    secs = harvest_sim.POCKET_SECS if secs is None else secs
    bmask = sum(1 << i for i, b in enumerate(L) if build_all or not b.planned)
    f = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
    ce, sm = harvest_sim.town_bonuses(L, bmask)
    launch = full_launch(launch)
    crew = stage_crew(L, bmask, launch)
    stock = harvest_sim.steady_stock(L, tiles, bmask if build_all else None)
    P = harvest_sim.pack(f, crew, stock, ce, sm)
    mode = mode or aim_mode()
    trapped, worst, earning = 0, None, 0
    involved = set()
    V = values()[0]
    vals, held = [], []  # each run's harvest value (gold equivalents) and whether it trapped a worker
    held_s, work_s = [], []  # each run's worker-seconds held in a failing pocket, and every worker's seconds in play
    detail = []  # the trapped runs: {run, value, workers [{char, secs, until_end, shapes}]}
    # a Fortress pocket the worker LEAVES is allowed (3 Dec: "one worker's path goes into the Fortress pocket,
    # bounces there just long enough to finish every scaffold and upgrade in range, then leaves the pocket and carries
    # on harvesting"): a stretch whose walls include the active Iron Fortress, with a build site in its range, that
    # ends before the worker's last bounce. The score counts the whole harvest (the time in the pocket costs that
    # worker's harvesting). A worker still held at the end fails, on the Fortress too; pockets elsewhere fail.
    fi = fortress_of(L, bmask)
    earn = fi is not None and any(needs_bp(L[j]) and bmask >> j & 1 and j != fi and in_range(L[fi], L[j])
                                  for j in range(len(L)))
    # the mode's spread with --aim-deg / --aim-x-tiles / --aim-dist for human aim, as the score (engine-rs pocket.rs too)
    jobs = [(lx, ax, ay, k, list(P.held)) for k, (lx, (ax, ay)) in
            enumerate(harvest_sim.aim_launches(launch[:2], runs, aim_spec_of(mode), seed=11))]
    for k, (r_, log) in enumerate(harvest_sim.run_many(P, jobs, log=True)):
        m_ = harvest_sim.run_metrics(f, P, r_)
        vals.append(sum(V.get("k" + u.capitalize(), 0.0) * m_.get(u, 0) for u in ("wheat", "wood", "stone", "gem"))
                    + V["bp"] * m_["bp"] + V.get("kGold", 1.0) * m_["gold"])
        sp = harvest_sim.pocket_spans(log, P.nw)
        last = [0.0] * P.nw
        for ev in log:
            if ev[0] == "at":
                last[ev[2]] = ev[1]
        left = [earn and fi in v[3] and v[2] < last[w] - 1e-9 for w, v in enumerate(sp)]
        bad = [v for w, v in enumerate(sp) if v[0] > secs and not left[w]]
        earning += any(v[0] > secs for v in sp) and not bad
        trapped += bool(bad)
        held.append(bool(bad))
        first = {}
        for ev in log:
            if ev[0] == "at" and ev[2] not in first:
                first[ev[2]] = ev[1]
        held_s.append(sum(v[0] for v in bad))
        work_s.append(sum(last[w] - t0 for w, t0 in first.items()))
        if bad:  # 3 Dec: per trapped run, who, how long, until the end or not, where, what it lost
            detail.append({"run": k, "value": vals[-1], "workers": [
                {"char": crew[w]["char"], "secs": round(v[0], 1), "until_end": v[2] >= last[w] - 1e-9,
                 "shapes": [("the bottom wall" if s_ == harvest_sim.BOTTOM else "the town wall") if s_ < 0
                            else f"{L[s_].name} #{L[s_].id}" for s_ in v[3]]}
                for w, v in enumerate(sp) if v[0] > secs and not left[w]]})
        for v in bad:
            involved.update(s_ for s_ in v[3] if s_ >= 0)
        if stop_at is not None and trapped >= stop_at:  # the caller only wants to know it is no better
            break
        for w, v in enumerate(sp):
            if v[0] > secs and left[w]:
                continue
            if worst is None or v[0] > worst["secs"]:
                worst = {"secs": v[0], "char": crew[w]["char"], "run": k,
                         "shapes": [("the bottom wall" if s_ == harvest_sim.BOTTOM else "the town wall") if s_ < 0
                                    else f"{L[s_].name} #{L[s_].id}" for s_ in v[3]]}
    # what the trapped runs cost: the clean runs' mean value minus the mean of all, per hour (the check's mean prices
    # this in; it is printed so the trade is visible)
    clean = [v for v, h in zip(vals, held) if not h]
    held_v = [v for v, h in zip(vals, held) if h]
    mean = sum(vals) / len(vals) if vals else 0.0
    mean_clean = sum(clean) / len(clean) if clean else mean
    hph = economy.opts_with(CONF["opts"])["harvests_per_hour"]
    cost_h = max(0.0, mean_clean - mean) * hph
    done_runs = len(vals)
    # every run trapped (17:47 plan, 3 Dec: 11 workers held ~5.5 s each between the bottom wall and Gold Mine #70 in
    # 12 of 12 runs): no clean run to compare, so "the traps cost 0/h" hid the cost. Then the held time is priced at
    # the trapped runs' own mean rate per worker-second: an upper bound when the held worker still earns (bouncing on
    # a Gold Mine mines gold), and the comparison the director asked for is a launch or layout without the hold
    hold_est_h = None
    if held_v and not clean and sum(work_s) > 0:
        hold_est_h = mean * sum(held_s) / sum(work_s) * hph
    for d_ in detail:
        d_["lost"] = mean_clean - d_["value"]  # against the untrapped runs' mean (gold equivalents a harvest)
    text = (f"{trapped} of {runs} simulated harvests ({mode} aim) trap a worker in a pocket for more than {secs:g} s"
            + (f" ({trapped / done_runs:.0%}; a trapped run harvests {sum(held_v) / len(held_v):.0f} against "
               f"{mean_clean:.0f} for a clean one: the traps cost {cost_h:.0f}/h"
               + ")" if held_v and clean and done_runs == runs else "")
            + (f" ({trapped / done_runs:.0%}: EVERY run traps, so no clean run to compare; workers held "
               f"{sum(held_s) / len(held_s):.0f} of {sum(work_s) / len(work_s):.0f} worker-seconds a run "
               f"({sum(held_s) / max(sum(work_s), 1e-9):.0%}); at the runs' mean rate that time is worth up to "
               f"{hold_est_h:.0f}/h (an upper bound: a worker held on a Gold Mine still mines gold))"
               if hold_est_h is not None and done_runs == runs else "")
            + "".join(f"; run {d_['run']}: {len(d_['workers'])} worker{'s' if len(d_['workers']) > 1 else ''} held ("
                      + ", ".join(f"{w_['char']} {w_['secs']:g} s{' to the end' if w_['until_end'] else ''} against "
                                  f"{', '.join(w_['shapes'][:3])}" for w_ in d_["workers"][:4])
                      + f"), lost {d_['lost']:.0f} of {mean_clean:.0f} a harvest" for d_ in detail[:4])
            + (f"; worst: {worst['char']} for {worst['secs']:.1f} s against {', '.join(worst['shapes'])}"
               if worst and worst["secs"] > secs else "")
            + (f"; in {earning} more a worker bounces on Iron Fortress #{L[fi].id} (build sites in its range) for more "
               f"than {secs:g} s and then leaves: allowed" if earning else ""))
    return {"runs": runs, "trapped": trapped, "secs": secs, "worst": worst, "text": text,
            "involved": sorted(involved), "earning": earning, "cost_h": cost_h, "value_h": mean_clean * hph,
            "held_s": sum(held_s) / len(held_s) if held_s else 0.0, "work_s": sum(work_s) / len(work_s) if work_s else 0.0,
            "hold_est_h": hold_est_h,
            "detail": detail}


POCKET_REPAIR_SECONDS = 90  # the final pick's pocket repair stops trying new moves after this long
# 3 Dec: NO trap veto ("Even if a worker gets trapped and it scores much higher, that layout is better
# surely?"): the final pick ranks by the check score (64 harvests over the measured spread), which already prices what
# trapped runs lose. Only a trap that LIFTS the score (a worker stuck on an uncapped earner) is ranked without that
# lift (assess: trap_runs -> check_pick, #63). The pocket check's trap rate, workers held, seconds and their cost are
# printed per candidate so the trade is visible.


def _pocket_trial(args):
    L, tiles, launch, moves, stop_at, deadline = args
    if time.time() >= deadline:
        return None
    L = [b.copy() for b in L]
    for i, x, y, rot in moves:
        L[i].x, L[i].y, L[i].rot = x, y, rot
    tr = pocket_check(L, tiles, launch, stop_at=stop_at)["trapped"]
    return (tr, moves) if tr < stop_at else None


def _pocket_trials(L, tiles, launch, trials, stop_at, deadline):
    """_pocket_trial over trials (each a tuple of (index, x, y, rot) placements), default_jobs() processes at a time
    (in this process with one)."""
    args = [(L, tiles, launch, moves, stop_at, deadline) for moves in trials]
    n = default_jobs()
    if n <= 1 or len(args) < 2:
        return [_pocket_trial(a) for a in args]
    import multiprocessing as mp
    ctx = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else None)
    with ctx.Pool(min(n, len(args)), initializer=_worker_init) as pool:
        return pool.map(_pocket_trial, args, chunksize=1)


POCKET_REPAIR_ROWS = 3      # ... on at most this many candidates


SITE_SWAP_SECONDS = 90  # the final pick's site swap stops scoring new swaps after this long
SITE_SWAP_ASSESS = 3    # ... and fully assesses at most this many of the best-scoring ones


def site_yields(L, tiles, launch):
    """{layout index: units per hour it would harvest once built} for the scaffold harvesters of stage 1
    (economy.site_future, unweighted), on the score's own harvests."""
    r = relations(L, tiles, launch)
    built = sum(1 << i for i, b in enumerate(L) if not b.planned)
    per = {}
    economy.site_future(r["model"], r["active"], built, r["economy"]["tile_gd"], r.get("harvest"), r["reached"], per)
    return per


def _fit_onto(b, x, y, cells):
    """Put b at (x, y) in the first of its distinct rotations whose cells are exactly `cells`; False if none is."""
    for rot in distinct_rots(b.type):
        b.x, b.y, b.rot = x, y, rot
        if set(b.cells()) == cells:
            return True
    return False


def site_swap(L, tiles, base, launch, deadline, log=print):
    """Build sites for their job (3 Dec: Farm #95 finished in a corner with no wheat round it): the search
    seldom moves a 2x2 scaffold across the town, so the final pick tries every swap of each scaffold harvester (a Farm
    or Lumberyard scaffold) with a built building of the same footprint that gives it more to harvest once built
    (site_yields), screens them by the score, and fully assesses the best SITE_SWAP_ASSESS. Returns [(layout, assess
    row, text)] of those that keep every rule (assess ok); the final pick then compares them by the check score."""
    y0 = site_yields(L, tiles, launch)
    if not y0:
        return []
    trials = []
    for i in y0:
        ci = set(L[i].cells())
        for j, b in enumerate(L):
            if j == i or b.planned or needs_bp(b) or len(b.cells()) != len(ci):
                continue
            if time.time() >= deadline:
                break
            L2 = [x.copy() for x in L]
            if not (_fit_onto(L2[i], b.x, b.y, set(b.cells())) and _fit_onto(L2[j], L[i].x, L[i].y, ci)) \
                    or validate(L2, tiles):
                continue
            y2 = site_yields(L2, tiles, launch)
            if y2.get(i, 0.0) <= y0[i] + 1e-9:
                continue
            trials.append((total_score(L2, tiles, base, launch)[0], i, j, y2[i], L2))
    trials.sort(key=lambda t: -t[0])
    log(f"  site swap: {len(trials)} swaps give a scaffold harvester more to harvest once built; assessing the best "
        f"{min(len(trials), SITE_SWAP_ASSESS)}")
    out = []
    for sc, i, j, y, L2 in trials[:SITE_SWAP_ASSESS]:
        a = assess(L2, tiles, base, launch)
        txt = (f"{L[i].name} #{L[i].id} swapped with {L[j].name} #{L[j].id}: {y:.1f} {RES_KEY[model(L)['b'][i]['harv_built'][0]]}"
               f"/h once built (was {y0[i]:.1f}); check {a['check']:.1f}, {'acceptable' if a['ok'] else 'NOT acceptable'}")
        log("   " + txt)
        if a["ok"]:
            out.append((L2, a, txt))
    return out


def pocket_repair(L, tiles, base, launch, deadline, log=print):
    """Free the workers a candidate traps (3 Dec: a layout must pass for a real town; the search score has
    no pocket term). Greedy: each round tries every building that forms a pocket (pocket_check's `involved`, the
    shapes of every trapped span) at each spot within 1 tile of where it is, in every rotation, on free cells; a
    trial (tried in parallel, _pocket_trials) counts when pocket_check traps fewer runs, and of those the one with the fewest trapped runs, then the best
    check score, that still keeps every other rule (assess: no tile breaking the resource-tile rule, every build site
    reached, unlocks done) is applied. Stops when nothing traps, a round finds nothing, or at `deadline` (time.time()).
    Returns (layout, assess row) of the last state applied, or None when no round helped."""
    cur = [b.copy() for b in L]
    pk = pocket_check(cur, tiles, launch)
    out = None
    rnd_ = 0
    while pk["trapped"] and time.time() < deadline:
        rnd_ += 1
        occ = {c: i for i, b in enumerate(cur) for c in b.cells()}
        trials = []
        for i in pk["involved"]:
            b = cur[i]
            if b.planned:
                continue
            for dy in range(-1, 2):
                for dx in range(-1, 2):
                    for rot in distinct_rots(b.type):
                        if (dx, dy, rot) == (0, 0, b.rot):
                            continue
                        q = Bld(0, b.type, b.x + dx, b.y + dy, rot)
                        if all(c in tiles and occ.get(c, i) == i for c in q.cells()):
                            trials.append(((i, b.x + dx, b.y + dy, rot),))
            # swaps with any built building of the same size (3 Dec: on the 02:30 save no free cell was next to a
            # pocket, so the 1-tile moves above found nothing to try)
            ci = set(b.cells())
            for j, o in enumerate(cur):
                if j == i or o.planned or len(o.cells()) != len(ci):
                    continue
                L2 = [cur[i].copy(), cur[j].copy()]
                if _fit_onto(L2[0], o.x, o.y, set(o.cells())) and _fit_onto(L2[1], b.x, b.y, ci):
                    trials.append(((i, L2[0].x, L2[0].y, L2[0].rot), (j, L2[1].x, L2[1].y, L2[1].rot)))
        better = [r for r in _pocket_trials(cur, tiles, launch, trials, pk["trapped"], deadline) if r is not None]
        best = None
        for tr, moves in sorted(better, key=lambda r: r[0])[:6]:  # the most promising few get the full assessment
            old = [(i, cur[i].pos()) for i, _, _, _ in moves]
            for i, x, y, rot in moves:
                cur[i].x, cur[i].y, cur[i].rot = x, y, rot
            r = assess(cur, tiles, base, launch)
            if r["n_dead"] == 0 and r["sites_unreached"] == 0 and r["unlock_open"] == 0 and \
                    (best is None or (r["trapped"], -r["check"]) < (best[0]["trapped"], -best[0]["check"])):
                best = (r, moves)
            for i, p_ in old:
                cur[i].x, cur[i].y, cur[i].rot = p_
        if best is None:
            log(f"  pocket repair round {rnd_}: {len(trials)} trial moves, none frees a worker and keeps the rules")
            break
        r, moves = best
        log(f"  pocket repair round {rnd_}: " + ", ".join(f"{cur[i].name} #{cur[i].id} {cur[i].pos()} -> {(x, y, rot)}"
                                                           for i, x, y, rot in moves)
            + f": pocket runs {pk['trapped']} -> {r['trapped']}, check {r['check']:.1f}")
        for i, x, y, rot in moves:
            cur[i].x, cur[i].y, cur[i].rot = x, y, rot
        out = ([b.copy() for b in cur], r)
        pk = {"trapped": r["trapped"], "involved": pocket_check(cur, tiles, launch)["involved"]} if r["trapped"] else r
    return out


def best_launch(L, tiles, launch, step_tiles=0.25, step_deg=5.0, runs=None, log=print):
    """Launch x, aim and worker order that give the most harvest value on layout L as it stands: a grid over the
    bottom row's x (step_tiles) and aim angles 20-160 degrees (step_deg; the game's clamp), then local refinement and pairwise order
    swaps. Value = gold equivalents of one harvest (units x values, build points, gold) from harvest_runs simulated
    harvests. Returns (launch, value, value of the given launch)."""
    V = values()[0]
    runs = runs or score_runs()
    bmask = sum(1 << i for i, b in enumerate(L) if not b.planned)
    field = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
    ce, sm = harvest_sim.town_bonuses(L, bmask)
    model_ = harvest_sim.stock_model(L, tiles)
    fb = FirstBounce(L, tiles, bmask) if launch_rules_on() else None

    def val(ln):
        if fb is not None and not fb.ok(L, ln):
            return -math.inf
        crew = stage_crew(L, bmask, ln)
        r = harvest_sim.ensemble_stock(field, crew, (ln[0], ln[1]), model_, runs=runs, clock_extra=ce, speed_mult=sm,
                                       launches=score_launches(ln, runs))
        return sum(V.get(k, 0.0) * u for k, u in r["collected"].items()) + V["bp"] * r["bp"] + r["gold"]
    xr = aim_launch_range(tiles)
    given = full_launch(launch)
    v_given = val(given)  # the launch as it is: a player who does not move keeps it
    cur = reachable_launch(given, xr)
    best, bv = cur, v_given if cur == given else val(cur)
    if launch_rules_on() and v_given == -math.inf:  # the given launch misses the target: start from one that hits it
        for ln in first_hit_launches(fb, L, tiles, cur, step_tiles, min(step_deg, 1.0), xr=xr):
            v = val(ln)
            if v > bv:
                best, bv = ln, v
        if bv == -math.inf:
            raise SystemExit(f"--first-hit {first_hit_target()}: no launch on this layout first hits one (search the "
                             "layout instead of --launch-only)")
    x = xr[0]
    while x <= xr[1]:
        for k in range(int((AIM_MAX_DEG - AIM_MIN_DEG) / step_deg) + 1):
            a = fdlibm.radians(AIM_MIN_DEG + k * step_deg)
            ln = (x, (fdlibm.cos(a), fdlibm.sin(a)), cur[2])
            v = val(ln)
            if v > bv:
                best, bv = ln, v
        x += step_tiles * TILE
    log(f"  grid: best {bv:.1f} at x {best[0]:.2f}, {fdlibm.degrees(fdlibm.atan2(best[1][1], best[1][0])):.1f} deg")
    for dx_, dd in ((0.1, 2.0), (0.04, 0.7)):
        for _ in range(3):
            a0 = fdlibm.atan2(best[1][1], best[1][0])
            for ddx in (-dx_, 0, dx_):
                for dda in (-dd, 0, dd):
                    a = min(max(a0 + fdlibm.radians(dda), fdlibm.radians(AIM_MIN_DEG)), fdlibm.radians(AIM_MAX_DEG))
                    xx = min(max(best[0] + ddx, xr[0]), xr[1])
                    ln = (xx, (fdlibm.cos(a), fdlibm.sin(a)), best[2])
                    v = val(ln)
                    if v > bv:
                        best, bv = ln, v
    order = list(best[2])
    improved = True
    while improved and len(order) > 1:
        improved = False
        for i in range(len(order)):
            for j in range(i + 1, len(order)):
                o = list(order)
                o[i], o[j] = o[j], o[i]
                ln = (best[0], best[1], tuple(o))
                v = val(ln)
                if v > bv:
                    best, bv, order, improved = ln, v, o, True
    return best, bv, v_given


HELPER_DX_TILES = (-0.5, -0.25, 0.0, 0.25, 0.5)  # helper_launch's grid: x offsets (tiles) around the launch
HELPER_DEG = tuple(range(-8, 9))                 # and aim offsets (degrees), as wide as the aim chart


def helper_launch(L, tiles, base, launch, human=None):
    """The best launch for the helper (scripted aim) near `launch`: the search tunes the launch for the aim it was asked
    for, and a launch tuned for a person aiming by eye can sit on a dip of the exact-aim score (the aim chart). A grid
    of x offsets HELPER_DX_TILES x aim offsets HELPER_DEG, then two passes of +-0.1 tile / +-0.5 degrees around the
    best; when that is still below `human` (the by-hand total score), the launches the by-hand score averages over are
    tried too, so the helper is never scored below a person. Value = total_score in scripted aim; worker order kept.
    Returns {"launch", "score", "given"} (given: the scripted score at `launch` itself)."""
    def val(ln):
        with aim_as("scripted"):
            return total_score(L, tiles, base, ln)[0]
    cur = full_launch(launch)
    given = val(cur)
    best, bv = cur, given
    xr = launch_range(tiles)
    a0 = fdlibm.atan2(cur[1][1], cur[1][0])

    def at(x, a):
        # the game clamps the aim to 20-160 degrees, and the save writer refuses anything outside
        a = min(max(a, fdlibm.radians(AIM_MIN_DEG)), fdlibm.radians(AIM_MAX_DEG))
        return (min(max(x, xr[0]), xr[1]), (fdlibm.cos(a), fdlibm.sin(a)), cur[2])
    for dx in HELPER_DX_TILES:
        for dd in HELPER_DEG:
            if dx == 0 and dd == 0:
                continue
            ln = at(cur[0] + dx * TILE, a0 + fdlibm.radians(dd))
            v = val(ln)
            if v > bv:
                best, bv = ln, v
    for _ in range(2):
        b0 = best
        ab = fdlibm.atan2(b0[1][1], b0[1][0])
        for dx in (-0.1, 0.0, 0.1):
            for dd in (-0.5, 0.0, 0.5):
                if dx == 0 and dd == 0:
                    continue
                ln = at(b0[0] + dx * TILE, ab + fdlibm.radians(dd))
                v = val(ln)
                if v > bv:
                    best, bv = ln, v
    if human is not None and bv < human:
        with aim_as("human"):
            hs = aim_set(cur, score_runs(), "human")
        for x, aim in hs:
            ln = at(x, fdlibm.atan2(aim[1], aim[0]))
            v = val(ln)
            if v > bv:
                best, bv = ln, v
    return {"launch": best, "score": bv, "given": given}


# ---------------------------------------------------------------- the Rust search engine (engine-rs, `bxp anneal`)

RUST_BIN = os.path.join(ROOT, "engine-rs", "target", "release", "bxp")
# The search engine: "rust" runs every seed's whole search in engine-rs (one `bxp anneal` process for all the seeds of a
# run, `--jobs` rayon threads; the same moves, PRNG stream, temperature rule and score as search(), so a seed and
# --iters give the same plan: tools/parity_check.py search --engines rust), "python" in this process (Python + the C
# harvest core). main() sets it from --engine; the default is DEFAULT_ENGINE. --engine rust falls back to Python and
# says why when target/release/bxp is not built, the run needs a Python-only option, or a scoring rule of RUST_RULES the
# run needs is not in engine-rs yet (`bxp caps`). The final pick, the pocket check, the earlier plans, every report and
# the save writer stay in Python. main() prints the engine at the start ("search engine: ...") and the end ("search
# engine used: ..."), and writes it in the plan JSON ("engine"). Build bxp with one line: tools/build_engine.sh.
# Director, 3 Dec: Rust is the only engine (Python's simulator and rules are frozen); the Python search is a fallback
# that prints loudly (FALLBACK, on stdout and stderr) until engine-rs has every rule a run needs (`bxp caps`).
DEFAULT_ENGINE = "rust"
ENGINE = "python"
# The engines the searches of this run actually ran on ("rust", "python"): main() prints them and writes them in the plan.
ENGINES_RAN = set()
RUST_PROTOCOL = 2  # bxp anneal's request / event protocol layout.py speaks (engine-rs/engine/src/caps.rs PROTOCOL)
# Benchmarks only: LAYOUT_RUST_RULES_GAP=1 lets --engine rust search although engine-rs lacks rules the run needs
# (it then searches a different score: the plan says so in "engine_rules_gap"). Never for a plan the maintainer uses.
RUST_GAP_ENV = "LAYOUT_RUST_RULES_GAP"
RUST_GAP = []  # the rules a run with RUST_GAP_ENV searched without (main() reports them)
# --strategy-seeds: engine-rs's seed source (engine-rs/engine/src/seeds.rs via seed_hook.rs) picks each seed's start
# and launch instead of mixed_starts (main() sets it; needs a bxp built with the strategy-seeds feature: `bxp caps`)
STRATEGY_SEEDS = False
# {seed: strategy name} the engine-rs seed source builds the start of (bxp anneal's per-seed "strategy", caps
# named_seeds): main() asks for Iron Fortress hubs (seeds.rs swap_hub: as many build sites in the Fortress's range as
# fit) on two of the seeds mixed_starts gave the save, when the Fortress is active and the town has build sites
# (fort-hub, 3 Dec: the Python fortress start needs every site in range and never ran on the 14:48 save's 13 sites)
HUB_SEEDS = {}
# {seed: "zone"}: seeds whose start engine-rs builds from scratch, zoned (engine-rs/engine/src/zones.rs zone_start: a
# launch lane with the Fortress as first hit and its sites round it, a field per harvester, every inert building in
# one block; variant k for the k-th; caps zone_seeds). main() adds --zone-seeds N of them after the usual seeds (branch
# zones2, 3 Dec: replacing the save seeds lost two towns; notes/search-research-zones.md).
ZONE_SEEDS = {}
# Ruin-and-recreate moves in the engine-rs search (zones.rs ruin_move / block_move; caps ruin): the share of the zoned
# seeds' trial moves that lift every building touching a random rectangle and put them back by role, and the share
# that move a group of inert buildings as one piece (the other seeds never: their search stays the old mix's).
# (0, 0): no such moves. main() sets it from --ruin / --block-move.
RUIN = {"ruin_p": 0.0, "block_p": 0.0}
# The defaults (zones2, 3 Dec: tools/bench_towns.py --iters 2000 --jobs 6 --seed 1, every town at or above the old seed
# mix, big gains on most; notes/search-research-zones.md "zones2"): 3 zoned seeds on top of the usual ones, with ruin
# and recreate on 5 % and block moves on 2 % of their trial moves. --zone-seeds 0 runs the old mix alone.
ZONE_SEEDS_DEFAULT = 3
# funnel starts (zones.rs funnel_start; the maintainer's idea, 4 Dec): extra seeds on top of all the others, like the zoned ones
FUNNEL_SEEDS_DEFAULT = 2
# top-block starts (zones.rs topfree_start; the maintainer's idea, 4 Dec): the empty cells along the top, the buildings packed below
TOPFREE_SEEDS_DEFAULT = 2
RUIN_DEFAULT = {"ruin_p": 0.05, "block_p": 0.02}
# {seed: (t0, t1)}: polish seeds (director 21:4x, 3 Dec: on the 21:29 save every seed was a restart, the hub and district
# seeds had taken every seed that started from the save, and 120 s of annealing from a restart never got back to the
# save, so the run kept the save). Extra seeds that start from the save's own layout and launch and anneal at a low
# temperature (bxp opts t0 / t1, caps seed_temp): local moves that keep what the player built and fix what is wrong
# with it (the repair move takes dead tiles toward a harvester or the bounce path). main() adds --polish-seeds of them.
POLISH_SEEDS = {}
POLISH_SEEDS_DEFAULT = 2
SAVE_STARTS_MIN = 2  # seeds that always search from the save's own layout (polish seeds included)
SAVE_EXTRA = set()  # seeds added to reach SAVE_STARTS_MIN when the mix holds too few save starts
POLISH_TEMP = (5.0, 0.3)  # the other seeds anneal from 30 down to 0.3 (search.rs AnnealOpts)
# With --iters, the seed source's piece table runs this many trial moves (bxp anneal strategy_table_trials) instead of
# its 3 s, so a seeded run gives the same starts on the dev PC and the game PC (the dev PC scores 130-280 in its 3 s).
STRATEGY_TABLE_TRIALS = 120
# The player's frame rate (director, 3 Dec: the harvest takes one step per rendered frame and VSync is on by default, so
# it runs at the monitor's refresh rate, 60..240; notes/frame-rate.md). main() sets it from --fps / --frame-jitter (the
# player's answer) or --frame-rate (the helper's /api/status frame_rate); every harvest of the run uses it, in
# engine-rs (the request's opts fps / frame_jitter) and in Python (harvest_sim.DEFAULT_OPTS). fps None: unknown, each
# engine keeps its own default (engine-rs DEFAULT_FPS), and main() says so.
FRAME = {"fps": None, "jitter": None, "source": None, "dt": None}   # dt: a fixed frame time (--frame-dt)


# One-run scoring (--one-run, notes/deterministic-mode.md): ONE_RUN["on"]: the search and the final pick score each
# candidate on one exact harvest (engine-rs opts deterministic: the game's f32 physics, every frame the fixed frame time,
# the Gold Mine's paying hits at their mean), instead of 8 over the scripted aim's spread. Only in scripted aim with a
# fixed frame time, where a harvest from a known launch is one harvest. ONE_RUN["check"]: the safety net, the final pick
# scored by the 64-harvest check too, both printed (--no-one-run-check switches it off).
# the coming harvest's time (--launch-secs / --offline-secs): one-run scoring with the aim written scores every layout on
# the stock projected for it (engine-rs opts launch_secs: towntick project, equal to the game's on 122 of 122 tiles;
# Director's decision, 4 Dec); without it, the idle model's median stock
LAUNCH_AT = {}
ONE_RUN = {"on": False, "check": True, "report": None, "written": True}
ONE_RUN_DRAWS = 16       # one-run scores at the planned aim on this many other stocks (later harvests find the tiles otherwise)
ONE_RUN_EPOCH = 500      # moves a search walks on one exact run before its best is confirmed as launched against the incumbent
ONE_RUN_ROWS = 24        # at most this many candidates of the final pick are scored that way (the best by check)
ONE_RUN_AUTO = True      # --one-run auto: on for scripted aim with a fixed frame time


def set_one_run(mode, check=True, written=True):
    """Decide one-run scoring: mode "on" or "auto" (scripted aim and a fixed frame time, --frame-dt; "on" without them is
    refused), "off". Returns the reason printed."""
    can = aim_mode() == "scripted" and FRAME["dt"] is not None
    if mode == "on" and not can:
        raise SystemExit("--one-run on needs --aim scripted and --frame-dt: any other harvest is not one exact run")
    if can and mode != "off" and not rust_caps().get("one_run"):
        if mode == "on":
            raise SystemExit("--one-run on: this bxp has no one-run scoring (bxp caps one_run; rebuild it: "
                             "tools/build_engine.sh)")
        print("note: one-run scoring off: this bxp has none (caps one_run; rebuild it: tools/build_engine.sh)", flush=True)
        can = False
    on = can and mode != "off" and (mode == "on" or ONE_RUN_AUTO)
    # the helper writes the planned aim into the game (#173, live 4 Dec 06:03: 2,160 of 2,160 bounces): then the one run at the
    # planned aim is the harvest, and the search neither confirms on other stocks nor the pick checks on 64 runs
    ONE_RUN.update(on=on, check=check and not written, report=None, written=written)
    return on


# The tile rule's settings engine-rs scored with before 3 Dec (EconOpts::default()): any other value set with
# --dead-penalty / --dead-min-bounces keeps the search in Python unless engine-rs has the rule "tile-rule-opts".
RUST_DEAD_DEFAULTS = {"dead_penalty": 0.0, "dead_min_bounces": 0.25}


def _rules_needed(L=None):
    """[rule name]: the scoring rules beyond engine-rs's proven score (parity_check) this run's search needs, by the
    names engine-rs/engine/src/caps.rs lists the ported ones under. L: the search's start layout, when known."""
    o = CONF["opts"]
    need = ["economy-3dec", "tile-rule-3dec"]  # always: economy.DEFAULT_OPTS and tile_rule as of 3 Dec
    if sim_mode():
        need.append("no-red-filter")  # a bxp from before 4 Dec excludes launches with a red aim preview: rebuild it
    if o.get("site_job_penalty"):
        need.append("site-jobs")
    if o.get("fort_site_penalty") or o.get("fort_hub_weight"):
        need.append("fortress-hub")
    if o.get("inert_bounce_penalty"):
        need.append("walls-earn")
    if o.get("frag_penalty"):
        need.append("compact")
    if o.get("pocket_guard"):
        need.append("pocket-guard")
    if o.get("trap_bounces") or o.get("cover_slot_share"):
        need.append("cover-traps")
    if any(k in o and o[k] != v for k, v in RUST_DEAD_DEFAULTS.items()):
        need.append("tile-rule-opts")
    if SAVE is not None and economy.market_level(SAVE, o) is not None:
        need.append("market-floor")
    if L is not None and sim_mode() and any(b.type == harvest_sim.HUT for b in L):
        need.append("gatherer-hut")
    return need


RULE_WHY = {"economy-3dec": "the economy of 3 Dec", "tile-rule-3dec": "the bounce-path tile rule",
            "no-red-filter": "launches with a red aim preview (an old bxp excludes them: rebuild it)",
            "site-jobs": "sites for their job", "fortress-hub": "fortress hub",
            "walls-earn": "walls that earn", "compact": "compact", "pocket-guard": "the pocket guard",
            "tile-rule-opts": "--dead-penalty / --dead-min-bounces", "market-floor": "the Market value floor",
            "cover-traps": "the trap check and cover slots in the search's score",
            "gatherer-hut": "a Gatherer's Hut's mini-harvest"}
_RUST_CAPS = {}
RUST_CAPS_OVERRIDE = None  # selftest: stands in for `bxp caps`


def rust_caps():
    """`bxp caps` of the built engine ({"protocol", "rules", "multi_seed"}), {} when bxp has no caps (an old build);
    cached per binary (path, mtime)."""
    import subprocess
    if RUST_CAPS_OVERRIDE is not None:
        return RUST_CAPS_OVERRIDE
    try:
        key = (RUST_BIN, os.path.getmtime(RUST_BIN))
    except OSError:
        return {}
    if key not in _RUST_CAPS:
        try:
            r = subprocess.run([RUST_BIN, "caps"], cwd=ROOT, capture_output=True, text=True, timeout=30)
            _RUST_CAPS[key] = json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 else {}
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            _RUST_CAPS[key] = {}
    return _RUST_CAPS[key]


def frame_rate_of(path):
    """(fps, jitter, source) from the helper's /api/status JSON (its "frame_rate") or that object alone; fps None when
    the helper does not know (source "unknown")."""
    with open(path) as fh:
        d = json.load(fh)
    fr = d.get("frame_rate", d) if isinstance(d, dict) else {}
    fps = fr.get("fps")
    jit = fr.get("jitter")
    return (float(fps) if fps else None, float(jit) if jit is not None and fps else None,
            fr.get("source") or "helper")


def set_frame_dt(dt):
    """A fixed frame time (--frame-dt): FRAME and harvest_sim.DEFAULT_OPTS at 1 / dt, no jitter (the Python engine
    steps 1 / fps, the reference; engine-rs takes dt itself as opts frame_dt)."""
    if not (dt > 0 and math.isfinite(dt)):
        raise SystemExit(f"--frame-dt must be a positive number of seconds, not {dt!r}")
    FRAME.update(dt=float(dt), fps=1.0 / dt, jitter=0.0, source="--frame-dt")
    harvest_sim.DEFAULT_OPTS["fps"] = 1.0 / dt
    harvest_sim.DEFAULT_OPTS["frame_jitter"] = 0.0
    print(f"frame time: fixed, {dt!r} s ({1.0 / dt:.3f} fps; --frame-dt)", flush=True)


def set_frame_rate(fps=None, jitter=None, status=""):
    """FRAME and harvest_sim.DEFAULT_OPTS from the player's answer (--fps / --frame-jitter) over the helper's
    (--frame-rate FILE); prints the frame rate the run's harvests use."""
    src = "--fps" if fps is not None else None
    if status:
        h_fps, h_jit, h_src = frame_rate_of(status)
        if fps is None and h_fps is not None:
            fps, src = h_fps, f"helper: {h_src}"
            jitter = h_jit if jitter is None else jitter
    FRAME.update(fps=fps, jitter=jitter, source=src)
    if fps is not None:
        harvest_sim.DEFAULT_OPTS["fps"] = fps
    if jitter is not None:
        harvest_sim.DEFAULT_OPTS["frame_jitter"] = jitter
    if fps is None:
        print("frame rate: unknown (no --fps, and the helper's frame_rate has none); each engine's default "
              "(engine-rs 240 fps; the Python fallback 230)", flush=True)
    else:
        print(f"frame rate: {fps:g} fps" + (f", jitter {jitter:g}" if jitter is not None else "") + f" ({src})",
              flush=True)


def rust_engine_problem(L=None):
    """Why the Rust engine cannot run this search (None when it can). L: the search's start layout, when known."""
    if not os.access(RUST_BIN, os.X_OK):
        return f"{paths.rel(RUST_BIN, ROOT)} is not built (build it: tools/build_engine.sh)"
    if first_hit_target():
        return "--first-hit is Python only"
    if min_first_leg():
        return "--min-first-leg is Python only"
    if FRAME["dt"] is not None and not rust_caps().get("frame_dt"):
        return (f"{paths.rel(RUST_BIN, ROOT)} has no fixed frame time input (bxp caps frame_dt; rebuild it: "
                "tools/build_engine.sh)")
    if (FRAME["fps"] is not None or FRAME["jitter"] is not None) and not rust_caps().get("frame_rate"):
        return (f"{paths.rel(RUST_BIN, ROOT)} has no frame-rate input (bxp caps frame_rate; the fps-input change, "
                "then rebuild: tools/build_engine.sh)")
    if SAVE_PATH is None:
        return "no decoded save file"
    caps = rust_caps()
    if caps.get("protocol", 1) < RUST_PROTOCOL:
        return (f"{paths.rel(RUST_BIN, ROOT)} is an older build (bxp anneal protocol {caps.get('protocol', 1)}, "
                f"layout.py needs {RUST_PROTOCOL}; rebuild it: tools/build_engine.sh)")
    # engine policy: Python first, Rust follows in a scheduled port (caps.rs RULES), never silently
    missing = [r for r in _rules_needed(L) if r not in set(caps.get("rules") or [])]
    if missing and os.environ.get(RUST_GAP_ENV) == "1":
        RUST_GAP[:] = sorted(set(RUST_GAP) | set(missing))
        return None
    if missing:
        why = "rules not in engine-rs yet: " + ", ".join(f"{RULE_WHY.get(r, r)} ({r})" for r in missing)
        if not (set(missing) - _caps_source_rules()):  # ported in this checkout: bxp itself is the old part
            why = (f"{paths.rel(RUST_BIN, ROOT)} is an older build than this checkout (no "
                   f"{', '.join(missing)}): rebuild it: tools/build_engine.sh. " + why)
        return why
    return None


def _caps_source_rules():
    """The rules engine-rs/engine/src/caps.rs of this checkout lists (an empty set when it is not there, as in the
    packaged helper)."""
    import re
    try:
        with open(os.path.join(ROOT, "engine-rs", "engine", "src", "caps.rs")) as fh:
            s = fh.read()
    except OSError:
        return set()
    return set(re.findall(r'^ {4}"([\w-]+)",$', s, re.M))


def rust_scripted_spread():
    """Scripted aim's launch spread as engine-rs scores it (harvest.rs SCRIPTED_AIM_DEG / SCRIPTED_AIM_X_TILES: on the
    memory traces of 3 Dec, save-written launches land with x exact and the angle within 0.046 degrees), as a
    harvest_sim AIM_MODES spec, read from the Rust source so the numbers are never copied. None when the source is not
    there. Python's harvest_sim keeps the older +-0.3 degrees / +-0.03 tile (Python's scoring is frozen since 3 Dec)."""
    import re
    try:
        src = open(os.path.join(ROOT, "engine-rs", "engine", "src", "harvest.rs")).read()
    except OSError:
        return None
    num = {}
    for k in ("SCRIPTED_AIM_DEG", "SCRIPTED_AIM_X_TILES"):
        m = re.search(rf"pub const {k}: f64 = ([0-9.eE+-]+);", src)
        if m is None:
            return None
        num[k] = float(m.group(1))
    return {"deg": num["SCRIPTED_AIM_DEG"], "x": num["SCRIPTED_AIM_X_TILES"] * harvest_sim.TILE, "dist": "uniform"}


def use_rust_spread(log=print):
    """A run on the Rust engine scores scripted aim at engine-rs's spread in Python too (the final pick, the pocket
    check, the reports), so they agree with its search. Returns the spread it set, or None (unchanged)."""
    sp = rust_scripted_spread()
    if sp is None or harvest_sim.AIM_MODES["scripted"] == sp:
        return None
    log(f"scripted aim at engine-rs's spread: +-{sp['deg']:g} degrees, x +-{sp['x']:g} world units (Python's "
        f"harvest_sim has +-{harvest_sim.AIM_MODES['scripted']['deg']:g} degrees)")
    harvest_sim.AIM_MODES["scripted"] = sp
    _HCACHE.clear()
    return sp


def rust_frame():
    """The frame settings of an engine-rs request (CtxOpts; its own defaults for what is left out)."""
    o = {}
    if FRAME["fps"] is not None:  # the player's frame rate (engine-rs ScoreCtx.fps; its default only when unknown)
        o["fps"] = FRAME["fps"]
    if FRAME["jitter"] is not None:
        o["frame_jitter"] = FRAME["jitter"]
    if FRAME["dt"] is not None:  # a fixed frame time: every frame this long, no jitter, no missed vsyncs
        o.update(frame_dt=FRAME["dt"], fps=1.0 / FRAME["dt"], frame_jitter=0.0, frame_double=0.0, frame_triple=0.0)
    return o


def use_rust_checks():
    """The checks and reports of an engine-rs run on engine-rs too (harvest_sim.use_rust): until 4 Dec they ran on Python's
    frozen simulator, which scored one layout 7,262 where the search's own engine scored it 5,338."""
    if not rust_caps().get("sim"):
        raise SystemExit(f"NO PLAN: {paths.rel(RUST_BIN, ROOT)} cannot run the checks (bxp sim; rebuild it: tools/build_engine.sh)")
    harvest_sim.use_rust(RUST_BIN, SAVE_PATH, rust_frame(), SAVE)
    _HCACHE.clear()
    if "gatherer_hut" in sys.modules:
        sys.modules["gatherer_hut"]._WRAP_CACHE.clear()


def pick_engine(requested=None):
    """(engine, why it fell back or None): `requested` (--engine) or DEFAULT_ENGINE, with "rust" falling back to
    "python" when the Rust engine cannot run (rust_engine_problem: bxp not built, a Python-only option, a rule not
    ported)."""
    eng = requested or DEFAULT_ENGINE
    if eng == "rust":
        why = rust_engine_problem()
        if why:
            return "python", why
    return eng, None


def engines_ran():
    """The engines this run's searches ran on: "rust", "python" or "rust+python" (ENGINE when none ran)."""
    return "+".join(sorted(ENGINES_RAN, reverse=True)) or ENGINE


def _launch_json(ln):
    return None if ln is None else [ln[0], list(ln[1])] + ([list(ln[2])] if len(ln) > 2 and ln[2] else [])


def _launch_of(v):
    return None if v is None else (v[0], tuple(v[1])) + ((tuple(v[2]),) if len(v) > 2 and v[2] else ())


def _blds_json(L):
    return [{"id": b.id, "type": b.type, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state,
             "planned": bool(b.planned)} for b in L]


def _rust_request(tiles, base, launch, seconds, iters, movable=None, tune_launch=True, screen=None, jobs=1):
    """The common part of a `bxp anneal` request (protocol 2): CONF's scoring options, the base, tiles and budget."""
    opts = {k: v for k, v in CONF["opts"].items() if k not in ("launch_stock",)}
    opts["screen_z"] = SCREEN_Z
    opts.update(rust_frame())
    if ONE_RUN["on"]:  # engine-rs applies it to scripted-aim seeds only (a human-aim seed keeps its runs)
        opts.update(deterministic=True, draw_every=0 if ONE_RUN["written"] else ONE_RUN_EPOCH, draw_runs=ONE_RUN_DRAWS)
        if ONE_RUN["written"] and LAUNCH_AT and rust_caps().get("launch_stock"):
            opts.update(launch_secs=LAUNCH_AT["secs"], offline_secs=LAUNCH_AT["offline"])
    if screen is False:
        opts["screen"] = False
    return {"save": SAVE_PATH, "opts": opts, "values": CONF["values"], "launch": _launch_json(launch),
            "save_launch": _launch_json(launch_params()), "base": _blds_json(base),
            "tiles": sorted([list(t) for t in tiles]), "seconds": seconds, "iters": iters or 0,
            "movable": sorted(movable) if movable is not None else None, "tune_launch": tune_launch,
            "keep_bests": KEEP_BESTS, "keep_clean": KEEP_CLEAN, "jobs": max(1, jobs), "progress_s": 10, "seeds": []}


def _rust_stats(r, start, launch):
    """(best layout, score, stats like search()'s) from one seed's `bxp anneal` result."""
    by_id = {b.id: b for b in start}
    ids = r.get("ids") or [b.id for b in start]  # the seed source's start may list the buildings in another order
    if sorted(ids) != sorted(by_id):
        raise RuntimeError(f"bxp anneal: seed {r.get('seed')}'s layout has other buildings than the start")

    def placed(pos):
        L = []
        for i, (x, y, rot) in zip(ids, pos):
            b = by_id[i].copy()
            b.x, b.y, b.rot = x, y, rot
            L.append(b)
        return L
    st = {"iters": r["iters"], "seconds": r["seconds"], "launch": _launch_of(r["launch"]), "harvest": r["harvest"],
          "screened": r["screened"], "full_evals": r["full_evals"], "clean": r.get("clean", 0), "engine": "rust",
          "bests": [(placed(q["pos"]), q["score"], _launch_of(q["launch"]) or launch) for q in r["bests"]]}
    return placed(r["layout"]), r["score"], st


def _rust_run(req, log=print, timeout=None, nice=False):
    """Run `bxp anneal` on a protocol-2 request: its events are logged as layout.search logs (one "[seed N]" line per
    progress tick and seed) while it runs. Returns ({seed: result}, {seed: error}); a seed with neither did not finish
    (timeout: the process is killed after `timeout` seconds, the seeds already done are kept). nice: run it at
    WORKER_NICE, as the Python pool's workers."""
    import subprocess
    import tempfile
    import threading
    tag = len(req["seeds"]) > 1
    results, errors = {}, {}
    with tempfile.TemporaryDirectory(prefix="bxp-", dir=os.path.join(ROOT, "data", "raw") if os.path.isdir(
            os.path.join(ROOT, "data", "raw")) else None) as td:
        rq = os.path.join(td, "request.json")
        with open(rq, "w") as fh:
            json.dump(req, fh, default=str)
        if os.environ.get("BXP_KEEP_REQUEST"):  # debugging: keep a copy of the request (bxp anneal --request FILE)
            with open(os.environ["BXP_KEEP_REQUEST"], "w") as fh:
                json.dump(req, fh, default=str)
        p = subprocess.Popen([RUST_BIN, "anneal", "--request", rq], cwd=ROOT, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, preexec_fn=_worker_init if nice and os.name == "posix" else None)
        err = []
        te = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
        te.start()
        killed = threading.Event()

        def kill():
            killed.set()
            p.kill()
        timer = threading.Timer(timeout, kill) if timeout else None
        if timer:
            timer.daemon = True
            timer.start()
        try:
            for line in p.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    log(line.rstrip("\n"))
                    continue
                sd, k = ev.get("seed"), ev.get("ev")
                pre = f"[seed {sd}]" if tag else ""
                if k == "log":
                    log(ev["text"])
                elif k == "progress":
                    log(f"{pre}  {ev['elapsed_s']:5.0f}s iter {ev['iters']:6d} T={ev['temperature']:6.2f} "
                        f"current={ev['current']:9.1f} best={ev['best']:9.1f}")
                elif k == "done":
                    log(pre + ev["text"])
                elif k == "result":
                    results[sd] = ev["result"]
                elif k == "error":
                    errors[sd] = ev["error"]
                    log(f"{pre}  FAILED in engine-rs: {ev['error']}")
        finally:
            rc = p.wait()
            if timer:
                timer.cancel()
            te.join(5)
    if killed.is_set():
        log(f"bxp anneal TIMED OUT after {timeout:.0f}s: {len(results)} of {len(req['seeds'])} seeds finished")
    elif rc != 0 and not errors:
        raise SystemExit(f"bxp anneal failed ({rc}): {''.join(err)[-2000:]}")
    return results, errors


def _search_rust(start, tiles, base, launch, seconds=100, seed=1, log=print, movable=None, iters=None, stats=None,
                 tune_launch=True, screen=None):
    """layout.search in engine-rs (one seed, `bxp anneal`): the same moves, PRNG stream, score (FastScore with run
    reuse), screen and launch tuning. Returns (best layout, score) and fills stats like search()."""
    req = _rust_request(tiles, base, launch, seconds, iters, movable, tune_launch, screen)
    req["seeds"] = [{"seed": seed, "start": _blds_json(start)}]
    res, errs = _rust_run(req, log)
    if seed not in res:
        raise RuntimeError(f"bxp anneal: {errs.get(seed, 'no result')}")
    best, s, st = _rust_stats(res[seed], start, launch)
    if stats is not None:
        stats.update(st)
    return best, s


def _rust_fallback(why):
    """3 Dec: "We should just be using Rust. The older Python is just there to look at, never to be used."
    A run on engine-rs that cannot go on there stops with the reason (it used to search on in Python)."""
    raise SystemExit(f"NO PLAN: engine-rs cannot run this search ({why}); the Python search is no fallback (Rust "
                     f"only, the maintainer 3 Dec). Fix the cause, or run --engine python by hand to look at it")


@contextlib.contextmanager
def _engine(name):
    """ENGINE = name inside the block (a seed engine-rs failed on searches in Python)."""
    global ENGINE
    saved, ENGINE = ENGINE, name
    try:
        yield
    finally:
        ENGINE = saved


def _run_searches_rust(start, tiles, base, launch, seconds, seeds, jobs, iters, starts, aims, timeout):
    """run_searches on engine-rs: every seed's whole search in one `bxp anneal` (jobs rayon threads), streamed; then,
    in Python, a seed that failed there falls back as _search_job does (run_searches screens the bests after: screen_seeds).
    None when a seed cannot search on Rust (rust_engine_problem of its start and aim): the caller
    runs them all in Python, where each search says why."""
    for s in seeds:
        with _aim_for(aims.get(s)):
            why = rust_engine_problem(starts.get(s, (start, launch))[0])
            if why is not None:
                _rust_fallback(f"seed {s}: {why}")
    req = _rust_request(tiles, base, launch, seconds, iters, jobs=jobs)
    strat = STRATEGY_SEEDS and rust_caps().get("strategy_seeds")
    if STRATEGY_SEEDS and not strat:
        print("note: --strategy-seeds: this bxp has no seed source (an older build or --no-default-features; "
              "rebuild it: tools/build_engine.sh); the seeds start as layout.py chose", flush=True)
    if strat:  # the seed source chooses every seed's start (from the save's layout) and launch
        req["strategy_seeds"] = True
        req["start"] = _blds_json(start)
        starts = {}
    named = {} if strat or not rust_caps().get("named_seeds") else dict(HUB_SEEDS)
    if not strat and rust_caps().get("zone_seeds"):
        named.update(ZONE_SEEDS)
    # ruin-and-recreate on the zoned seeds only (zones2, 3 Dec: on every seed it changed the old seeds' random streams
    # and town-1819 lost -4,360 -> -5,090); a seed's opts override the request's (anneal.rs run_seed)
    ruin = {k: v for k, v in RUIN.items() if v} if rust_caps().get("ruin") else {}
    if named:
        req["start"] = _blds_json(start)  # a named seed whose strategy does not fit searches from the save
    if (named or strat) and iters:  # the piece table by count, not time: the same starts on any machine
        req["strategy_table_trials"] = STRATEGY_TABLE_TRIALS
    for s in seeds:
        s0, l0 = starts.get(s, (start, launch))
        spec = ({"seed": s} if strat else {"seed": s, "strategy": named[s]} if s in named
                else {"seed": s, "start": _blds_json(s0), "launch": _launch_json(l0)})
        if aims.get(s):
            spec["opts"] = {"aim": aims[s]}
        if ruin and s in named and named[s] in ("zone", "funnel", "topfree"):
            spec.setdefault("opts", {}).update(ruin)
        if s in POLISH_SEEDS and rust_caps().get("seed_temp") and not strat:
            spec.setdefault("opts", {}).update(t0=POLISH_SEEDS[s][0], t1=POLISH_SEEDS[s][1])
        req["seeds"].append(spec)
    # the zoned and polish seeds are extra seeds: a thread each on top of --jobs, so a timed search keeps its wall time
    n = min(max(1, jobs) + sum(1 for s in seeds if named.get(s) in ("zone", "funnel", "topfree") or s in POLISH_SEEDS or s in SAVE_EXTRA),
            len(seeds))
    req["jobs"] = n  # bxp sizes its thread pool from the request (review, 3 Dec: the extra threads never reached it)
    budget = f"{iters} moves" if iters else f"{seconds:.0f}s"
    print(f"search: {len(seeds)} seeds ({seeds[0]}..{seeds[-1]}), {budget} each, engine-rs (bxp anneal) on {n} "
          f"threads at nice +{WORKER_NICE}", flush=True)
    wait = seed_timeout(seconds, iters) if timeout is None else timeout
    try:
        res, errs = _rust_run(req, lambda m: print(m, flush=True), timeout=-(-len(seeds) // n) * wait,
                              nice=True)
    except SystemExit as e:  # the whole bxp anneal failed (a panic outside a seed, killed by a signal): Python, loudly
        _rust_fallback(f"bxp anneal failed for the whole run: {e}")
        return None
    ENGINES_RAN.add("rust")
    out = []
    for s in seeds:
        s0, l0 = starts.get(s, (start, launch))
        if s in res:
            out.append(_rust_stats(res[s], s0, l0))
            if res[s].get("origin"):
                out[-1][2]["origin"] = res[s]["origin"]
        elif s in errs:  # Rust only (3 Dec): no Python search for a seed engine-rs failed on
            _rust_fallback(f"seed {s} failed in bxp anneal: {errs[s]}")
        else:
            print(f"[seed {s}]  TIMED OUT; this seed returns its start unscored", flush=True)
            out.append(([b.copy() for b in s0], -math.inf, {"error": "timeout", "screened": []}))
    return out


def search(start, tiles, base, launch, seconds=100, seed=1, t0=30.0, t1=0.3, log=print, movable=None,
           iters=None, stats=None, full=False, tune_launch=True, screen=None):
    """Simulated annealing over valid layouts only (a step that would overlap or leave the owned tiles is
    rejected). Moves: relocate (anywhere, next to a partner, nudge, back home) or swap two buildings; while a tile
    breaks the resource-tile rule, REPAIR_P of the building moves repair one (repair_lists): a tile out of all its
    harvesters' range goes onto a spot in range of one (repair_spots), pushing up to REPAIR_MAX_DISPLACED buildings to
    the free spot nearest each (displace); a tile no harvester takes from that the accepted state's harvest hits in
    fewer than dead_min_hit of its runs goes next to a building the harvest hits (hot). movable: ids allowed to move
    (default all). It always runs the whole budget (no early stop).
    iters: stop after that many trial moves instead of after `seconds`; the temperature then follows the move
    count, so a run is reproducible on any machine. stats: a dict that receives {"iters", "seconds"}.
    full: score every trial with total_score (the original loop, _search_reference); the default scores
    incrementally with FastScore and gives the same moves, scores and result for the same seed.
    screen (default: on when the score averages at least 2 x SCREEN_RUNS simulated harvests, i.e. human aim): judge
    each trial first on SCREEN_RUNS of the score's runs (screen_set, the same launches and stock draws for the
    current layout and the trial: common random numbers). The trial's full score is estimated as
    current + (screen(trial) - screen(current)); the acceptance threshold current + T ln(u) is drawn first, and the
    trial is rejected without its full score when the estimate is more than SCREEN_Z x the RMS screen error below it
    (the error is measured on every full evaluation of a changed harvest; nothing is rejected before SCREEN_CAL of
    them). Every accepted state and every best score is a full score. With screen off the loop draws exactly as
    before (selftest compares it with _search_reference)."""
    if ENGINE == "rust" and not full and (t0, t1) == (30.0, 0.3):
        why = rust_engine_problem(start)
        if why is None:
            ENGINES_RAN.add("rust")
            return _search_rust(start, tiles, base, launch, seconds, seed, log, movable, iters, stats, tune_launch,
                                screen)
        _rust_fallback(why)  # Rust only (3 Dec): no Python search behind engine-rs's back
    ENGINES_RAN.add("python")
    cur = [b.copy() for b in start]
    if movable is not None and not any(b.id in movable for b in cur):  # nothing may move: nothing to search
        if stats is not None:
            stats.update(iters=0, seconds=0.0, launch=launch)
        return cur, total_score(cur, tiles, base, launch)[0]
    fs = None if full else FastScore(cur, tiles, base, launch)
    if (fs is None or not fs.supported) and first_hit_target():
        raise SystemExit("--first-hit needs the incremental search (a valid start layout, not --full)")
    if fs is None or not fs.supported:
        return _search_reference(start, tiles, base, launch, seconds, seed, t0, t1, log, movable, iters, stats,
                                 tune_launch)
    rnd = random.Random(seed)
    tl = sorted(tiles)
    mov = [b for b in cur if movable is None or b.id in movable]
    part = {b.id: partners(b, cur) for b in cur}
    home = {b.id: b.pos() for b in base}
    idx = {b.id: k for k, b in enumerate(cur)}
    drot = {}
    for b in cur:
        drot.setdefault(b.type, distinct_rots(b.type))
    fb = FirstBounce(cur, tiles) if launch_rules_on() else None
    if fb is not None:  # --first-hit: start from a state that meets it; every trial below must meet it too
        if sim_mode() and tune_launch:
            launch = full_launch(launch)
        if not fb.ok(cur, launch):
            launch = force_first_hit(cur, tiles, launch, fb, fs, movable, log)
        fs.launch = launch
    cm, mask = fs.cm, fs.mask
    occ = 0
    for c in cm:
        occ |= c
    pairs = repair_pairs(cur)  # the repair move's tiles and their harvesters
    hs_of = dict(pairs)
    btiles = bounce_tiles(cur) if sim_mode() else []
    thr_hit = economy.opts_with(CONF["opts"])["dead_min_hit"]
    thr_b = economy.opts_with(CONF["opts"])["dead_min_bounces"]
    mov_t = [movable is None or b.id in movable for b in cur]

    def swap_fit(a, b):
        """(ra, rb): the first rotations (each's own first, then the distinct ones) in which a and b trade places, or
        None."""
        ia, ib = idx[a.id], idx[b.id]
        free = occ & ~cm[ia] & ~cm[ib]
        for ra in [a.rot] + drot[a.type]:
            ma = mask(a.type, b.x, b.y, ra)
            if ma is None or ma & free:
                continue
            for rb in [b.rot] + drot[b.type]:
                mb = mask(b.type, a.x, a.y, rb)
                if mb is not None and not mb & (free | ma):
                    return ra, rb
        return None

    def occupants(k, typ, x, y, rot):
        """Ascending indices of the buildings other than k on building type typ's cells at (x, y, rot); None when a
        cell is not an owned tile."""
        m = mask(typ, x, y, rot)
        if m is None:
            return None
        if not m & occ & ~cm[k]:
            return []
        return [j for j in range(len(cur)) if j != k and cm[j] & m]

    def displace(t, x, y, rot, dsp):
        """[(k, x, y, rot)]: tile t to (x, y, rot) and every building of dsp (its occupants there) to the free spot
        nearest where it was; None when one has no room."""
        taken = occ & ~cm[t]
        for j in dsp:
            taken &= ~cm[j]
        taken |= mask(cur[t].type, x, y, rot)
        out = [(t, x, y, rot)]
        for j in dsp:
            d = cur[j]

            def free(x_, y_, r_, d=d):
                m_ = mask(d.type, x_, y_, r_)
                return m_ is not None and not m_ & taken
            p_ = nearest_free(tl, d, drot[d.type], free)
            if p_ is None:
                return None
            taken |= mask(d.type, *p_)
            out.append((j,) + p_)
        return out

    tune = sim_mode() and tune_launch
    xr = aim_launch_range(tiles)
    if tune:
        launch = fs.launch = reachable_launch(full_launch(launch), xr)
    cur_s = fs.total()
    fs.accept()
    best, best_s, best_l = [b.copy() for b in cur], cur_s, launch
    bests = [(best, best_s, best_l)]  # the last KEEP_BESTS best states (pick_final compares them on the check)
    clean, clean_s = [], -math.inf  # the last KEEP_CLEAN best states with no tile breaking the rule

    def keep_clean(s):
        nonlocal clean, clean_s
        if fs.dead_acc == 0 and s > clean_s:
            clean_s = s
            clean = (clean + [([b.copy() for b in cur], s, launch)])[-KEEP_CLEAN:]

    keep_clean(cur_s)
    if screen is None:
        screen = (CONF["opts"].get("screen", True) and sim_mode() and score_runs() >= 2 * SCREEN_RUNS
                  and fs.sh is not None)
    S = screen_set(score_runs()) if screen else None
    cur_scr = fs.total(S) if screen else None
    errs = []
    n_scr = n_full = 0

    def judge(T):
        """Score the trial state: (accept, s, s_screen). With the screen a trial may be rejected on its screen."""
        nonlocal n_scr, n_full
        if not screen:
            s = fs.total()
            return s >= cur_s or rnd.random() < math.exp((s - cur_s) / T), s, None
        u = rnd.random()
        thr = cur_s + T * math.log(u) if u > 0 else -math.inf
        before = fs.harvest_stats()["runs"] - fs.harvest_stats()["reused"]
        s3 = fs.total(S)
        changed = fs.harvest_stats()["runs"] - fs.harvest_stats()["reused"] > before or s3 != cur_scr
        if len(errs) >= SCREEN_CAL:
            w = errs[-400:]
            margin = SCREEN_Z * math.sqrt(sum(e * e for e in w) / len(w))
            if cur_s + (s3 - cur_scr) < min(thr, cur_s) - margin:
                n_scr += 1
                return False, None, s3
        s = fs.total()
        n_full += 1
        if changed:
            errs.append((s - cur_s) - (s3 - cur_scr))
        return s >= cur_s or s >= thr, s, s3

    t_start = time.time()
    i, last_log = 0, 0.0
    while True:
        el = time.time() - t_start
        if iters is not None:
            if i >= iters:
                break
            frac = i / iters
        elif el > seconds:
            break
        else:
            frac = el / seconds
        T = t0 * (t1 / t0) ** frac
        i += 1
        nl = launch_move(rnd, launch, xr) if tune else None
        if nl is not None and fb is not None and not fb.ok(cur, nl):
            continue
        if nl is not None:
            old_l, launch = launch, nl
            fs.launch = launch
            ok, s, s3 = judge(T)
            if ok:
                cur_s, cur_scr = s, s3
                fs.accept()
                keep_clean(s)
                if s > best_s and not new_best_traps(cur, tiles, launch):
                    best_s, best, best_l = s, [b.copy() for b in cur], launch
                    bests = (bests + [(best, best_s, best_l)])[-KEEP_BESTS:]
            else:
                launch = fs.launch = old_l
            continue
        broken, weak, hot = repair_lists(cur, pairs, btiles, mov_t, fs.hv_acc, thr_hit, thr_b)
        mv = None
        if (broken or weak) and rnd.random() < REPAIR_P:  # repair: a tile breaking the rule
            t = rnd.choice(broken + weak)
            a = cur[t]
            # too few bounces, or (BOUNCE_PATH_P) out of range with a hot building: next to one the harvest bounces on
            if t not in hs_of or (hot and rnd.random() < BOUNCE_PATH_P):
                if not hot:
                    continue
                q = cur[rnd.choice(hot)]
                qw, qh = q.size()
                mv = ("rel", a, q.x + rnd.randint(-1, qw), q.y + rnd.randint(-1, qh), rnd.choice(drot[a.type]))
            else:  # out of range: onto a spot in range of one of its harvesters, displacing up to 2 buildings
                hk = rnd.choice(hs_of[t])
                h = cur[hk]
                spots = repair_spots(tl, a, h, hk, drot[a.type],
                                     lambda x_, y_, r_: occupants(t, a.type, x_, y_, r_), mov_t)
                if not spots:
                    continue
                x, y, rot = rnd.choice(spots)
                dsp = occupants(t, a.type, x, y, rot)
                if not dsp:
                    mv = ("rel", a, x, y, rot)
                else:
                    mv = ("multi", displace(t, x, y, rot, dsp))
                    if mv[1] is None:
                        continue
        else:
            a = rnd.choice(mov)
            kind = rnd.random()
            if kind < 0.55:  # relocate: anywhere, next to a partner, nudge, or back home
                if kind < 0.15:
                    x, y = rnd.choice(tl)
                elif kind < 0.35 and part[a.id]:
                    p = rnd.choice(part[a.id])
                    x, y = p.x + rnd.randint(-4, 4), p.y + rnd.randint(-4, 4)
                elif kind < 0.50:
                    x, y = a.x + rnd.choice((-1, 0, 1)), a.y + rnd.choice((-1, 0, 1))
                elif a.id in home:
                    x, y = home[a.id][:2]
                else:
                    continue
                rots = drot[a.type]
                rot = a.rot if rnd.random() < 0.5 and a.rot in rots else rnd.choice(rots)
                mv = ("rel", a, x, y, rot)
            else:  # swap places with another movable building (each keeps or picks a rotation that fits)
                b = rnd.choice(mov)
                if b is a:
                    continue
                mv = ("swap", a, b, None)
        if mv[0] == "rel":
            _, a, x, y, rot = mv
            ia = idx[a.id]
            m = mask(a.type, x, y, rot)
            if m is None or m & occ & ~cm[ia]:
                continue
            changed = [(a, a.pos())]
            moved_idx = (ia,)
            a.x, a.y, a.rot = x, y, rot
        elif mv[0] == "multi":
            changed = [(cur[k], cur[k].pos()) for k, _, _, _ in mv[1]]
            moved_idx = tuple(k for k, _, _, _ in mv[1])
            for k, x, y, rot in mv[1]:
                cur[k].x, cur[k].y, cur[k].rot = x, y, rot
        else:
            _, a, b, h = mv
            ia, ib = idx[a.id], idx[b.id]
            f = swap_fit(a, b)
            if f is None:
                continue
            ra, rb = f
            changed = [(a, a.pos()), (b, b.pos())]
            moved_idx = (ia, ib)
            ax, ay = a.x, a.y
            a.x, a.y, a.rot = b.x, b.y, ra
            b.x, b.y, b.rot = ax, ay, rb
        if fb is not None and not fb.ok(cur, launch):
            for b, p in changed:
                b.x, b.y, b.rot = p
            continue
        for k in moved_idx:
            occ &= ~cm[k]
        fs.update(moved_idx)
        for k in moved_idx:
            occ |= cm[k]
        ok, s, s3 = judge(T)
        if ok:
            cur_s, cur_scr = s, s3
            fs.accept()
            keep_clean(s)
            if s > best_s and not new_best_traps(cur, tiles, launch):
                best_s, best, best_l = s, [b.copy() for b in cur], launch
                bests = (bests + [(best, best_s, best_l)])[-KEEP_BESTS:]
        else:
            for k in moved_idx:
                occ &= ~cm[k]
            for b, p in changed:
                b.x, b.y, b.rot = p
            fs.update(moved_idx)
            for k in moved_idx:
                occ |= cm[k]
        if el - last_log >= 10:
            last_log = el
            log(f"  {el:5.0f}s iter {i:6d} T={T:6.2f} current={cur_s:9.1f} best={best_s:9.1f}")
    elapsed = time.time() - t_start
    hs = fs.harvest_stats()
    extra = ""
    if hs["runs"]:
        extra = (f"; harvest runs {hs['runs']}, {hs['reused'] / hs['runs']:.0%} reused" +
                 (f"; screen rejected {n_scr} of {n_scr + n_full} scored trials" if screen else ""))
    log(f"  done: {i} iterations, best {best_s:.1f} ({i / max(elapsed, 1e-9):.0f} trial moves/s{extra})")
    if stats is not None:
        stats.update(iters=i, seconds=elapsed, launch=best_l, harvest=hs, screened=n_scr, full_evals=n_full,
                     bests=bests + clean, clean=len(clean), engine="python")
    return best, best_s


def _search_reference(start, tiles, base, launch, seconds=100, seed=1, t0=30.0, t1=0.3, log=print, movable=None,
                      iters=None, stats=None, tune_launch=True):
    """The original search loop, scoring every trial with total_score (slow). search() falls back to it when
    FastScore cannot model the layout, and selftest checks that search() reproduces it move for move."""
    rnd = random.Random(seed)
    cur = [b.copy() for b in start]
    tl = sorted(tiles)
    mov = [b for b in cur if movable is None or b.id in movable]
    part = {b.id: partners(b, cur) for b in cur}
    home = {b.id: b.pos() for b in base}
    pairs = repair_pairs(cur)
    hs_of = dict(pairs)
    btiles = bounce_tiles(cur) if sim_mode() else []
    thr_hit = economy.opts_with(CONF["opts"])["dead_min_hit"]
    thr_b = economy.opts_with(CONF["opts"])["dead_min_bounces"]
    mov_t = [movable is None or b.id in movable for b in cur]
    idx = {b.id: k for k, b in enumerate(cur)}
    occ = {}
    for b in cur:
        for c in b.cells():
            occ[c] = b.id

    def fits(b, x, y, rot, ignore=()):
        for a_, c_ in footprint(b.type, rot)[0]:
            c = (x + a_, y + c_)
            if c not in tiles:
                return False
            o = occ.get(c)
            if o is not None and o != b.id and o not in ignore:
                return False
        return True

    def lift(b):
        for c in b.cells():
            del occ[c]

    def occupants(a, x, y, rot):
        """As search()'s occupants (by layout index), from the cell map."""
        ids = set()
        for u, v in footprint(a.type, rot)[0]:
            c = (x + u, y + v)
            if c not in tiles:
                return None
            o = occ.get(c)
            if o is not None and o != a.id:
                ids.add(o)
        return sorted(idx[o] for o in ids)

    def displace(a, x, y, rot, dsp):
        """As search()'s displace, on the cell map (nothing is moved)."""
        taken = {c for c, o in occ.items() if o != a.id and idx[o] not in dsp}
        taken |= {(x + u, y + v) for u, v in footprint(a.type, rot)[0]}
        out = [(idx[a.id], x, y, rot)]
        for j in dsp:
            d = cur[j]

            def free(x_, y_, r_, d=d):
                return all((x_ + u, y_ + v) in tiles and (x_ + u, y_ + v) not in taken
                           for u, v in footprint(d.type, r_)[0])
            p_ = nearest_free(tl, d, distinct_rots(d.type), free)
            if p_ is None:
                return None
            taken |= {(p_[0] + u, p_[1] + v) for u, v in footprint(d.type, p_[2])[0]}
            out.append((j,) + p_)
        return out

    def drop(b):
        for c in b.cells():
            occ[c] = b.id

    tune = sim_mode() and tune_launch
    xr = aim_launch_range(tiles)
    if tune:
        launch = reachable_launch(full_launch(launch), xr)
    cur_s, r1_, _ = total_score(cur, tiles, base, launch)
    hv_cur = r1_.get("harvest")  # the accepted state's stage-0 harvest (the bounce repair)
    best, best_s, best_l = [b.copy() for b in cur], cur_s, launch
    t_start = time.time()
    i, last_log = 0, 0.0
    while True:
        el = time.time() - t_start
        if iters is not None:
            if i >= iters:
                break
            frac = i / iters
        elif el > seconds:
            break
        else:
            frac = el / seconds
        T = t0 * (t1 / t0) ** frac
        i += 1
        nl = launch_move(rnd, launch, xr) if tune else None
        if nl is not None:
            old_l, launch = launch, nl
            s, r1_, _ = total_score(cur, tiles, base, launch)
            if s >= cur_s or rnd.random() < math.exp((s - cur_s) / T):
                cur_s, hv_cur = s, r1_.get("harvest")
                if s > best_s:
                    best_s, best, best_l = s, [b.copy() for b in cur], launch
            else:
                launch = old_l
            continue
        broken, weak, hot = repair_lists(cur, pairs, btiles, mov_t, hv_cur, thr_hit, thr_b)
        mv = None
        if (broken or weak) and rnd.random() < REPAIR_P:  # repair (as search())
            t = rnd.choice(broken + weak)
            a = cur[t]
            if t not in hs_of or (hot and rnd.random() < BOUNCE_PATH_P):
                if not hot:
                    continue
                q = cur[rnd.choice(hot)]
                qw, qh = q.size()
                mv = ("rel", a, q.x + rnd.randint(-1, qw), q.y + rnd.randint(-1, qh),
                      rnd.choice(distinct_rots(a.type)))
            else:
                hk = rnd.choice(hs_of[t])
                h = cur[hk]
                spots = repair_spots(tl, a, h, hk, distinct_rots(a.type),
                                     lambda x_, y_, r_, a=a: occupants(a, x_, y_, r_), mov_t)
                if not spots:
                    continue
                x, y, rot = rnd.choice(spots)
                dsp = occupants(a, x, y, rot)
                if not dsp:
                    mv = ("rel", a, x, y, rot)
                else:
                    mv = ("multi", displace(a, x, y, rot, dsp))
                    if mv[1] is None:
                        continue
        else:
            a = rnd.choice(mov)
            kind = rnd.random()
            if kind < 0.55:  # relocate: anywhere, next to a partner, nudge, or back home
                if kind < 0.15:
                    x, y = rnd.choice(tl)
                elif kind < 0.35 and part[a.id]:
                    p = rnd.choice(part[a.id])
                    x, y = p.x + rnd.randint(-4, 4), p.y + rnd.randint(-4, 4)
                elif kind < 0.50:
                    x, y = a.x + rnd.choice((-1, 0, 1)), a.y + rnd.choice((-1, 0, 1))
                elif a.id in home:
                    x, y = home[a.id][:2]
                else:
                    continue
                rots = distinct_rots(a.type)
                rot = a.rot if rnd.random() < 0.5 and a.rot in rots else rnd.choice(rots)
                mv = ("rel", a, x, y, rot)
            else:  # swap places with another movable building (each keeps or picks a rotation that fits)
                b = rnd.choice(mov)
                if b is a:
                    continue
                mv = ("swap", a, b, None)
        changed = []  # (building, old pos)
        if mv[0] == "multi":
            for k, _, _, _ in mv[1]:
                changed.append((cur[k], cur[k].pos()))
                lift(cur[k])
            for k, x, y, rot in mv[1]:
                cur[k].x, cur[k].y, cur[k].rot = x, y, rot
                drop(cur[k])
        elif mv[0] == "rel":
            _, a, x, y, rot = mv
            if not fits(a, x, y, rot):
                continue
            changed.append((a, a.pos()))
            lift(a)
            a.x, a.y, a.rot = x, y, rot
            drop(a)
        else:  # swap places with another movable building (each keeps or picks a rotation that fits)
            _, a, b, h = mv
            ax, ay, bx, by = a.x, a.y, b.x, b.y
            lift(a)
            lift(b)
            ok = False
            for ra in [a.rot] + distinct_rots(a.type):
                if not fits(a, bx, by, ra):
                    continue
                pa = a.pos()
                a.x, a.y, a.rot = bx, by, ra
                drop(a)
                for rb in [b.rot] + distinct_rots(b.type):
                    if fits(b, ax, ay, rb):
                        changed = [(a, pa), (b, b.pos())]
                        b.x, b.y, b.rot = ax, ay, rb
                        ok = True
                        break
                if ok:
                    break
                lift(a)
                a.x, a.y, a.rot = pa
            if not ok:
                drop(a)
                drop(b)
                continue
            drop(b)
        s, r1_, _ = total_score(cur, tiles, base, launch)
        if s >= cur_s or rnd.random() < math.exp((s - cur_s) / T):
            cur_s, hv_cur = s, r1_.get("harvest")
            if s > best_s:
                best_s, best, best_l = s, [b.copy() for b in cur], launch
        else:
            for b, _ in changed:
                lift(b)
            for b, p in changed:
                b.x, b.y, b.rot = p
                drop(b)
        if el - last_log >= 10:
            last_log = el
            log(f"  {el:5.0f}s iter {i:6d} T={T:6.2f} current={cur_s:9.1f} best={best_s:9.1f}")
    elapsed = time.time() - t_start
    log(f"  done: {i} iterations, best {best_s:.1f} ({i / max(elapsed, 1e-9):.0f} trial moves/s)")
    if stats is not None:
        stats.update(iters=i, seconds=elapsed, launch=best_l, engine="python")
    return best, best_s


def place_free(L, tiles, t, bid):
    """Add a planned building of type t at the first spot free of other buildings; None if no room."""
    occ = {c for b in L for c in b.cells()}
    for (x, y) in sorted(tiles, key=lambda c: (-c[1], c[0])):
        for r in distinct_rots(t):
            b = Bld(bid, t, x, y, r, 0, "kNormal", True)
            if all(c in tiles and c not in occ for c in b.cells()):
                return b
    return None


# ---------------------------------------------------------------- move sequencing (executable in order)


def min_presses_rot(t, cells_rel, from_rot):
    """Rotation giving the target footprint with the fewest clockwise R presses from from_rot."""
    opts = [r for r in range(4) if footprint(t, r)[0] == cells_rel]
    return min(opts, key=lambda r: (r - from_rot) % 4)


# The move sequencer is a report (the save writer applies final positions directly): its randomised orders stop after
# this many seconds (3 Dec: on h13's save 400 tries took 3.5 min and ended "could not sequence moves").
SEQUENCE_SECONDS = 10.0


def sequence(base, final, tiles, tries=400, seconds=None):
    """Order the moves so each placement lands on owned tiles free at that moment (a building's own old cells
    count as free: it is picked up first); park blockers in the top rows when stuck. Returns the steps.
    The deterministic order is tried first; when it gets stuck in a parking cycle (a tightly packed town), up
    to `tries` seeded randomised orders (random blocker, random parking spot) are tried, for at most `seconds`
    (None: no limit), and the shortest sequence found wins."""
    try:
        return _sequence_once(base, final, tiles)
    except RuntimeError as e:
        err = e
    best = None
    found = 0
    t_end = None if seconds is None else time.time() + seconds
    for k in range(tries):
        if t_end is not None and time.time() >= t_end:
            tries = f"{k} (stopped at {seconds:g} s)"
            break
        try:
            steps = _sequence_once(base, final, tiles, random.Random(k))
        except RuntimeError:
            continue
        found += 1
        if best is None or len(steps) < len(best):
            best = steps
        if found >= 40:
            break
    if best is None:
        raise RuntimeError(f"{err} (also after {tries} randomised orders)")
    return best


def _sequence_once(base, final, tiles, rnd=None):
    """One attempt of sequence(): rnd None is the deterministic order, else blocker and parking spot are drawn
    at random (strict spots, off every pending target, preferred)."""
    cur = {b.id: b.copy() for b in base}
    goal = {b.id: b for b in final if not b.planned and b.id in cur}
    todo = [i for i in goal if set(cur[i].cells()) != set(goal[i].cells())]
    occ = {}
    for b in cur.values():
        for c in b.cells():
            occ[c] = b.id
    steps = []

    def place(bid, x, y, rot, parked=False):
        b = cur[bid]
        cell0 = footprint(b.type, 0)[0][0]
        fx, fy = rotate_local(b.type, cell0, b.rot)
        tx, ty = rotate_local(b.type, cell0, rot)
        steps.append({"step": len(steps) + 1, "id": bid, "name": b.name,
                      "from": [b.x, b.y, b.rot], "to": [x, y, rot], "r_presses": (rot - b.rot) % 4,
                      "cell": [b.x + fx, b.y + fy], "to_cell": [x + tx, y + ty], "parking": parked})
        for c in b.cells():
            del occ[c]
        b.x, b.y, b.rot = x, y, rot
        for c in b.cells():
            occ[c] = bid

    def fits(bid, x, y, rot):
        for a, c_ in footprint(cur[bid].type, rot)[0]:
            c = (x + a, y + c_)
            if c not in tiles or occ.get(c, bid) != bid:
                return False
        return True

    guard = 0
    while todo and guard < 500:
        guard += 1
        progress = False
        for bid in list(todo):
            g = goal[bid]
            rot = min_presses_rot(g.type, footprint(g.type, g.rot)[0], cur[bid].rot)
            if fits(bid, g.x, g.y, rot):
                place(bid, g.x, g.y, rot)
                todo.remove(bid)
                progress = True
        if progress:
            continue
        # stuck (a cycle): park the building blocking the most pending targets
        need = {}
        for bid in todo:
            for c in goal[bid].cells():
                o = occ.get(c)
                if o is not None and o != bid:
                    need[o] = need.get(o, 0) + 1
        if rnd is None:
            blocker = max(need, key=lambda o: (o in todo, need[o]))
        else:
            blocker = rnd.choice(sorted(need))
        b = cur[blocker]
        reserved = {c for i in todo for c in goal[i].cells()}
        ys = sorted({y for _, y in tiles}, reverse=True)
        cand = [(x, y) for y in PARK_ROWS for x in sorted({x for x, _ in tiles})] + \
               [(x, y) for y in ys for x in sorted({x for x, _ in tiles})]
        spot = None
        if rnd is not None:
            for strict in (True, False):
                opts = [(x, y, rot) for (x, y) in dict.fromkeys(cand) for rot in range(4)
                        if fits(blocker, x, y, rot) and not (strict and any(
                            (x + a, y + c_) in reserved for a, c_ in footprint(b.type, rot)[0]))]
                if opts:
                    spot = rnd.choice(opts)
                    break
            cand = []
        for strict in (True, False):
            for (x, y) in cand:
                for rot in [b.rot] + [r for r in range(4) if r != b.rot]:
                    if fits(blocker, x, y, rot) and not (strict and any(
                            (x + a, y + c_) in reserved for a, c_ in footprint(b.type, rot)[0])):
                        spot = (x, y, rot)
                        break
                if spot:
                    break
            if spot:
                break
        if spot is None:
            raise RuntimeError("no free parking spot; cannot sequence the moves")
        place(blocker, *spot, parked=True)
        if blocker not in todo:
            todo.append(blocker)
    if todo:
        raise RuntimeError(f"could not sequence moves for {todo}")
    return steps


def replay_check(base, steps, final, tiles):
    """Every step picks the building up where it is, lands on free owned tiles; the end state equals final."""
    cur = {b.id: b.copy() for b in base}
    for st in steps:
        b = cur[st["id"]]
        assert [b.x, b.y, b.rot] == st["from"], st
        assert tuple(st["cell"]) in set(b.cells()), st
        others = {c for i, o in cur.items() if i != b.id for c in o.cells()}
        b.x, b.y, b.rot = st["to"]
        assert all(c in tiles and c not in others for c in b.cells()), st
        assert tuple(st["to_cell"]) in set(b.cells()), st
    for b in final:
        if not b.planned:
            assert set(cur[b.id].cells()) == set(b.cells()), b.id
    return True


# ---------------------------------------------------------------- rendering


SYM = {"kWheatField": "w", "kForest": "f", "kBoulder": "o", "kIdleFarm": "M", "kIdleLumberyard": "N",
       "kIdleStoneMine": "X", "kVeteranHut": "T", "kVilla": "U", "kCozyHome": "G", "kSingleFamilyHome": "S",
       "kHauntedHouse": "L", "kSheriffOffice": "Q", "kMausoleum": "Z", "kAdventurersGuild": "Y", "kAlchemist": "A",
       "kBarracks": "B", "kBattlefieldIdol": "C", "kClinic": "D", "kConsulate": "E", "kDesertIdol": "I",
       "kGraveyardIdol": "J", "kGunsmith": "K", "kSchoolhouse": "P", "kShoemaker": "R", "kWheelwright": "V",
       "kDenseWheat": "w", "kGrandTree": "f", "kGraniteSlab": "o"}  # the top-level tiles share their tile's letter


def _more_symbols():
    """One-character symbols after the ASCII ones: a town with every building type (the pro towns,
    notes/pro-layouts.md) has more types than letters and digits."""
    yield from "abcdeghijklmnpqrstuvxyzHOW0123456789"
    used = set(SYM.values())
    for c in range(0x100, 0x250):  # Latin Extended: left-to-right letters only
        ch = chr(c)
        if ch.isalpha() and ch not in used:
            yield ch


def symbols(layout):
    free = _more_symbols()
    out = {}
    for b in layout:
        if b.type not in out:  # a town with more types than symbols shares "?" (pro-apo-zarcos raised StopIteration)
            out[b.type] = SYM.get(b.type) or next(free, "?")
    return out


def png_label(sym, t):
    """The symbol as the picture writes it: Pillow's default font has ASCII only, so a symbol past the ASCII ones
    is written as '#n' (n: its place among them, the same in the text legend's order)."""
    s = sym[t]
    if s.isascii():
        return s
    return "#" + str(sorted(v for v in sym.values() if not v.isascii()).index(s) + 1)


def render_txt(layout, tiles, launch, title=""):
    sym = symbols(layout)
    xs = [x for x, _ in tiles]
    ys = [y for _, y in tiles]
    x0, x1, y0, y1 = min(xs) - 1, max(xs) + 1, max(min(ys) - 1, 0), max(ys) + 1
    grid = {}
    for b in layout:
        s = sym[b.type]
        if b.planned:
            s = s.lower() if s.isupper() else s.upper()
        for c in b.cells():
            grid[c] = "*" if c in grid else s
    lines = [title, "y up (top row = far from the lift). Planned (not yet built) buildings in swapped case.", ""]
    lines.append("     " + "".join(str((x // 10) % 10) for x in range(x0, x1 + 1)))
    lines.append("     " + "".join(str(x % 10) for x in range(x0, x1 + 1)))
    for y in range(y1, y0 - 1, -1):
        lines.append(f"{y:>3}  " + "".join(grid.get((x, y), "." if (x, y) in tiles else "#")
                                          for x in range(x0, x1 + 1)))
    lines.append("     " + "".join("^" if abs(x * TILE - launch[0]) < TILE / 2 else " " for x in range(x0, x1 + 1))
                 + "  ^ = launch x")
    lines.append("")
    seen = {}
    for b in layout:
        k = (sym[b.type], b.name + (" (planned)" if b.planned else "") + (" [scaffold]" if b.state == "kScaffold" else ""))
        seen[k] = seen.get(k, 0) + 1
    lbl = {v: png_label(sym, t) for t, v in sym.items()}
    for (s, n), k in sorted(seen.items()):
        lines.append(f"  {s} = {n} x{k}" + ("" if s.isascii() else f"  ({lbl[s]} in the picture)"))
    return "\n".join(lines) + "\n"


def render_png(layout, tiles, path, launch, title=""):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return
    S = 32
    xs = [x for x, _ in tiles]
    ys = [y for _, y in tiles]
    x0, x1, y0, y1 = min(xs) - 1, max(xs) + 1, max(min(ys) - 1, 0) - 1, max(ys) + 1
    img = Image.new("RGB", ((x1 - x0 + 1) * S, (y1 - y0 + 1) * S + 24), (30, 30, 30))
    d = ImageDraw.Draw(img, "RGBA")

    def px(x, y):
        return (x - x0) * S, 24 + (y1 - y) * S

    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            a, b_ = px(x, y)
            d.rectangle([a, b_, a + S - 1, b_ + S - 1], fill=(95, 85, 62) if (x, y) in tiles else (22, 22, 22),
                        outline=(60, 60, 60))
    cat_col = {"kEconomy": (120, 170, 90), "kWarfare": (200, 110, 90), "kHousing": (110, 140, 210)}
    res_col = {"kWheat": (230, 200, 80), "kWood": (40, 120, 50), "kStone": (150, 150, 150), "kGem": (180, 90, 200)}
    sym = symbols(layout)
    for b in layout:
        col = res_col.get(roles(b.type).get("resource")) or cat_col.get(B[b.type]["cat"], (180, 180, 180))
        if b.state == "kScaffold":
            col = tuple(c // 2 for c in col)
        cs = set(b.cells())
        for cx, cy in cs:
            a, b_ = px(cx, cy)
            if b.planned:
                d.rectangle([a + 3, b_ + 3, a + S - 4, b_ + S - 4], outline=col, width=2)
                continue
            d.rectangle([a + 1, b_ + 1, a + S - 2, b_ + S - 2], fill=col)
            if (cx + 1, cy) in cs:
                d.rectangle([a + S - 2, b_ + 1, a + S + 1, b_ + S - 2], fill=col)
            if (cx, cy + 1) in cs:
                d.rectangle([a + 1, b_ - 2, a + S - 2, b_ + 1], fill=col)
        cx, cy = min(cs, key=lambda c: (-c[1], c[0]))
        a, b_ = px(cx, cy)
        d.text((a + 4, b_ + 3), png_label(sym, b.type) + ("?" if b.planned else "") + ("s" if b.state == "kScaffold" else ""),
               fill=(0, 0, 0) if not b.planned else (230, 230, 230))
    for b in layout:
        if roles(b.type).get("aura") == "house" and not b.planned:
            sx, sy = b.centre()
            r = b.range_world()

            def wpx(wx, wy):
                return ((wx / TILE + 0.5) - x0) * S, 24 + (y1 + 0.5 - wy / TILE) * S
            a1, b1 = wpx(sx - r, sy + r)
            a2, b2 = wpx(sx + r, sy - r)
            d.rectangle([a1, b1, a2, b2], outline=(120, 200, 255, 255), width=2)
    lx = (launch[0] / TILE + 0.5 - x0) * S
    ly = 24 + (y1 + 0.5) * S
    n = math.hypot(*launch[1])
    d.line([lx, ly, lx + launch[1][0] / n * 4 * S, ly - launch[1][1] / n * 4 * S], fill=(255, 80, 80, 255), width=3)
    d.text((4, 4), title, fill=(230, 230, 230))
    img.save(path)


def report(L, tiles, base, launch, name=""):
    probs = validate(L, tiles)
    sc, r1, r2 = total_score(L, tiles, base, launch)
    mv = moved(L, base)
    nm = {b.id: f"{b.name}#{b.id}" + ("(planned)" if b.planned else "") for b in L}
    out = [f"== {name}: {'VALID' if not probs else 'INVALID'}"] + [f"  ! {p}" for p in probs]
    for stage, r in (("now", r1), ("with planned buildings", r2)):
        if r is None:
            continue
        out.append(f"  -- {stage}")
        for s, ts in r["reach"].items():
            out.append(f"  {nm[s]:<34} reaches {len(ts)}: " + ", ".join(nm[t] for t in ts))
    out.append(f"  {'metric':<18} {'now':<30} with planned")
    for k in r1["metrics"]:
        out.append(f"  {k:<18} {str(r1['metrics'][k]):<30} {'' if r2 is None else r2['metrics'][k]}")
    out.append(f"  moved buildings    {len(mv)}" + (": " + ", ".join(nm[b.id] for b in mv) if mv else ""))
    workers = {sb["id"]: sb.get("worker_char") for sb in SAVE["buildings"]}
    staff = CONF["opts"].get("staff") or {}
    for b in L:
        if b.type == "kGoldMine":
            who = workers.get(b.id) or staff.get(b.id)
            src = "save" if workers.get(b.id) else "assigned for this plan" if who else ""
            out.append(f"  staff              {nm[b.id]}: " + (f"{who} ({src})" if who else "NOBODY: it mines 0 gold"))
    out.append(f"  score              {sc:.1f}")
    return "\n".join(out), r1, r2


# ---------------------------------------------------------------- self-test


def selftest():
    """The layout checks, with launch_params pinned (never the raw save's launch: pinned_launch)."""
    with pinned_launch():
        raw = os.path.join(ROOT, "data/raw/save/meta1.yankai")
        ok = launch_params() == DEFAULT_LAUNCH or bool((SAVE or {}).get("last_harvest"))
        print(("OK   " if ok else "FAIL ") + "launch_params in a selftest: the save's own launch or DEFAULT_LAUNCH, "
              f"never data/raw/save ({'present' if os.path.exists(raw) else 'absent'} here)")
        return _selftest() and ok


def _selftest():
    ok = True
    for t, rec in B.items():
        rt = (rec.get("native") or {}).get("range_tiles")
        if not rt:
            continue
        for lv, shapes in rt.items():
            if "error" in shapes:
                continue
            src = Bld(-1, t, 0, 0, 0, int(lv))
            for key, tt in (("1x1_point_target(kBoulder)", "kBoulder"),
                            ("2x2_box_target(kWheatField)", "kWheatField")):
                exp = shapes[key]
                hits = [[dx, dy] for dx in range(-8, 9) for dy in range(-8, 9)
                        if in_range(src, Bld(-2, tt, dx, dy, 0))]
                if isinstance(exp, dict):
                    xs = [h[0] for h in hits]
                    ys = [h[1] for h in hits]
                    good = {"bl_dx": [min(xs), max(xs)], "bl_dy": [min(ys), max(ys)], "rectangle":
                            len(hits) == (max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1)} == exp
                else:
                    good = sorted(hits) == sorted(exp)
                if not good:
                    ok = False
                    print(f"FAIL range_tiles {t} lvl {lv} {key}")
    print(("OK   " if ok else "FAIL ") + "range_tiles (emulator-measured reach) reproduced")
    L, tiles = town_from_save(), owned_tiles()
    bad = [b.id for b, sb in zip(L, SAVE["buildings"])
           if any(abs(p - q) > 1e-4 for p, q in zip(b.centre(), sb["world"]))]
    print(("OK   " if not bad else f"FAIL {bad} ") + "building world centres match the save")
    ok &= not bad
    probs = validate(L, tiles)
    print(("OK   " if not probs else "FAIL ") + "save layout valid (owned tiles, no overlapping cells)")
    ok &= not probs
    # sanity checks against the 2026-12-02 town; skipped automatically once the town has changed
    rel = relations(L, tiles, launch_params())
    byt = {}
    for b in L:
        byt.setdefault(b.type, []).append(b)
    if byt.get("kIdleFarm") and byt["kIdleFarm"][0].pos() == (18, 2, 0) and byt.get("kVeteranHut") \
            and byt["kVeteranHut"][0].pos() == (10, 0, 3):
        chk = [("Farm reaches all 6 wheat fields", len(rel["reach"][byt["kIdleFarm"][0].id]) == 6),
               ("Lumberyard reaches all 4 forests", len(rel["reach"][byt["kIdleLumberyard"][0].id]) == 4),
               ("Veteran's Hut reaches only the Cozy Home",
                rel["reach"][byt["kVeteranHut"][0].id] == [byt["kCozyHome"][0].id])]
        for n, g in chk:
            print(("OK   " if g else "FAIL ") + n)
            ok &= g
    ok &= selftest_engine()
    ok &= selftest_screen_seeds()
    ok &= selftest_pick_build_first()
    ok &= selftest_pick_1741()
    ok &= selftest_gold_band()
    ok &= selftest_forecast_spec()
    ok &= selftest_shortfall_wording()
    ok &= selftest_trap_pick()
    ok &= selftest_one_run()
    ok &= harvest_sim.selftest()
    ok &= selftest_fast()
    ok &= selftest_reuse()
    ok &= selftest_staff()
    ok &= selftest_first_hit()
    ok &= selftest_pack()
    ok &= selftest_site_rules()
    ok &= selftest_pick_untrapped()
    ok &= selftest_stuck_seeds()
    ok &= selftest_red_launch()
    ok &= selftest_rules_3dec()
    return ok


def selftest_rules_3dec(path=os.path.join(ROOT, "data/fixtures/save-3dec-0122.json")):
    """the rules of 3 Dec on the 01:22 save with a stand-in harvest: compact (frag_cells on a 4 x 2 patch and
    FastScore's bit-grid version on the save), walls that earn (inert: the Guild Hall yes; a staffed Gold Mine, a
    boulder, a scaffold, the active Iron Fortress no) and fortress hub (a site moved into the Fortress's range leaves
    the out list and adds min(bounces x bonus, 30) - its points to the potential)."""
    if not os.path.exists(path):
        print("note: data/fixtures/save-3dec-0122.json missing; rules of 3 Dec skipped")
        return True
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    ok = True

    def chk(g, text):
        nonlocal ok
        print(("OK   " if g else "FAIL ") + text)
        ok &= bool(g)

    try:
        patch = {(x, y) for x in range(4) for y in range(2)}
        chk(frag_cells({(1, 0)}, patch) == 3, f"frag_cells: a 4 x 2 patch with (1, 0) taken leaves 3 free cells no "
            f"2 x 2 block covers (got {frag_cells({(1, 0)}, patch)})")
        load_save(path)
        configure(staff={}, aim="scripted", goal="build", site_min_bp=8, harvests_per_hour=2.0, **RULE_DEFAULTS)
        _CACHE.clear()
        L, tiles = town_from_save(), owned_tiles()
        fs = FastScore(L, tiles, L, full_launch(launch_params()))
        f1, f2 = frag_cells(occupancy(L, False), tiles), fs._frag(fs.om[0])
        chk(f1 == f2, f"frag_cells on the save == FastScore's bit-grid count ({f1} vs {f2})")
        M = model(L)
        by = {b.id: i for i, b in enumerate(L)}
        inert = {nm: M["b"][by[i]].get("inert") for nm, i in (("Guild Hall", 50), ("Gold Mine #41 (staffed)", 41),
                                                                ("Boulder #5", 5), ("Farm #95 (scaffold)", 95),
                                                                ("Iron Fortress", 51))}
        chk(inert == {"Guild Hall": True, "Gold Mine #41 (staffed)": False, "Boulder #5": False,
                      "Farm #95 (scaffold)": False, "Iron Fortress": False}, f"walls that earn: inert flags {inert}")
        n = len(L)
        f = fortress_of(L)
        bonus = M["b"][f].get("fort_bonus")
        hv = {"bounces": [1.0] * n, "bp_by": [0.0] * n}
        hv["bounces"][f] = 20.0
        built = sum(1 << i for i in range(n) if not L[i].planned)
        chk(abs(economy.inert_bounces(M, built, hv) - sum(1 for m in M["b"] if m.get("inert"))) < 1e-9,
            "inert_bounces: one bounce on every building sums to the number of inert ones")

        def hub(L_):
            src = sources(L_)
            act = []
            for k, (i, _, cand, filt) in enumerate(src):
                if built >> i & 1:
                    h = sum(1 << j for j in range(n) if cand >> j & 1 and in_range(L_[i], L_[j]))
                    act.append((k, h & built if filt else h))
            return economy.fortress_hub(model(L_, src), act, built, hv)

        def idle(L_):
            src = sources(L_)
            act = [(k, sum(1 << j for j in range(n) if cand >> j & 1 and in_range(L_[i], L_[j])) & (built if filt else -1))
                   for k, (i, _, cand, filt) in enumerate(src) if built >> i & 1]
            M_ = model(L_, src)
            return economy.fortress_idle(M_, act, built, hv), economy.inert_bounces(M_, built, hv, act), M_

        p0, out0 = hub(L)
        L2 = [b.copy() for b in L]
        j = next(i for i in out0)
        spot = next(((x, y) for d in range(1, 8) for x in range(L[f].x - d, L[f].x + d + 1)
                     for y in range(L[f].y - d, L[f].y + d + 1)
                     if in_range(L[f], Bld(0, L[j].type, x, y, L[j].rot, L[j].lvl))), None)
        L2[j].x, L2[j].y = spot
        p1, out1 = hub(L2)
        left_j = M["bp_left"][j]
        chk(bonus and j in out0 and j not in out1 and abs(p1 - p0 - min(20.0 * bonus, left_j)) < 1e-9,
            f"fortress hub (+{bonus} a bounce, 20 bounces): {L[j].name} #{L[j].id} moved into the Fortress's range leaves "
            f"the out list ({[L[i].id for i in out0]} -> {[L[i].id for i in out1]}) and adds {p1 - p0:g} potential "
            f"points a harvest (min(20 bounces x {bonus}, the {left_j:g} points it still needs))")
        # 3 Dec: the Fortress is an inert wall but for the bounces that finish the sites in its range
        (fi0, idle0), inert0, M0 = idle(L)
        (fi1, idle1), inert1, M1 = idle(L2)
        inr0 = [k for k in range(n) if M0["bp_left"][k] > 0 and k != f and in_range(L[f], L[k])]
        use0 = max([M0["bp_left"][k] / bonus for k in inr0], default=0.0)
        chk(fi0 == f and abs(idle0 - max(0.0, 20.0 - use0)) < 1e-9 and abs(idle1 - max(0.0, 20.0 - max(use0, left_j / bonus))) < 1e-9
            and abs(inert0 - economy.inert_bounces(M0, built, hv) - idle0) < 1e-9,
            f"fortress idle (20 bounces, +{bonus}): {idle0:g} idle with {len(inr0)} sites in range, {idle1:g} with "
            f"{L[j].name} #{L[j].id} ({left_j:g} points left) moved in; the idle ones count as inert bounces")
        # three sites needing 8 each: every bounce after the 8/3-th is idle
        M3 = {"b": [{"fort_bonus": 3.0}, {}, {}, {}], "src": [(0, "aura_scaffold")], "bp_left": [0.0, 8.0, 8.0, 8.0]}
        i3, id3 = economy.fortress_idle(M3, [(0, 0b1110)], 0b1111, {"bounces": [10.0, 0, 0, 0]})
        i4, id4 = economy.fortress_idle(M3, [(0, 0)], 0b1111, {"bounces": [10.0, 0, 0, 0]})
        chk(i3 == 0 and abs(id3 - (10.0 - 8.0 / 3.0)) < 1e-9 and abs(id4 - 10.0) < 1e-9,
            f"fortress idle: 3 sites needing 8 each, +3 a bounce, 10 bounces -> {id3:.3f} idle (10 - 8/3); none in "
            f"range -> {id4:g} (every bounce)")
    except Exception as e:
        chk(False, f"rules of 3 Dec raised {type(e).__name__}: {e}")
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


def selftest_pick_untrapped():
    """pick_final (3 Dec): no trap veto. With no acceptable row, the best check wins whatever its pocket
    runs (6 of 12 with check 9000 over a clean 100); build-first/unlock-first still rank first; among acceptable rows
    too the best check wins. The 14:50 run's rows (seed 6 clean, check 2169; seed 3 1 of 12, check 8476, 1 site
    unreached; seed 2 3 of 12, check 17106, 2 unreached) pick seed 3 (fewest sites unreached), and with equal
    unreached seed 2's 17106."""
    row = {"ok": False, "unlock_open": 0, "sites_unreached": 0, "sites_short": 0, "n_dead": 0, "layout": [],
           "launch": None}
    rows = [{**row, "trapped": 6, "check": 9000.0, "label": "often trapped"},
            {**row, "trapped": 1, "check": 800.0, "label": "rare"},
            {**row, "trapped": 0, "check": 100.0, "label": "clean"},
            {**row, "trapped": 0, "check": 99999.0, "unlock_open": 1, "label": "unlock open"}]
    p1, a1 = pick_final(rows, log=lambda m: None)
    run1450 = [{**row, "trapped": 0, "check": 2168.7, "n_dead": 21, "sites_unreached": 3, "label": "seed 6"},
               {**row, "trapped": 3, "check": 17106.1, "n_dead": 4, "sites_unreached": 2, "label": "seed 2"},
               {**row, "trapped": 1, "check": 8476.4, "n_dead": 22, "sites_unreached": 1, "label": "seed 3"}]
    p3, _ = pick_final(run1450, log=lambda m: None)
    p5, _ = pick_final([{**r, "sites_unreached": 2} for r in run1450], log=lambda m: None)
    p4, a4 = pick_final([{**r, "ok": True} for r in rows[:3]], log=lambda m: None)
    g = (p1["label"] == "often trapped" and not a1 and p3["label"] == "seed 3" and p5["label"] == "seed 2"
         and p4["label"] == "often trapped" and a4)
    print(("OK   " if g else "FAIL ") + f"pick_final: no trap veto, best check: no acceptable row -> {p1['label']!r} "
          f"(6 of 12 trapped, check 9000; an open unlock with 99999 ranks after); the 14:50 run -> {p3['label']!r}, "
          f"with equal sites unreached -> {p5['label']!r}; acceptable rows -> {p4['label']!r}")
    return g


def selftest_pick_build_first():
    """pick_final, build first over unlock first (17:41 save, 3 Dec): with no acceptable row, a candidate that reaches
    every build site beats one that leaves a site at 0 build points, whatever its unlocks; among candidates that reach
    every site, fewer unlocks open first, then the check. The 17:41 rows: seed 9 (Farm #95 never built, unlocks open 0,
    check -18244.6), seed 1 (every site reached, unlock open 1, check -12032.9), the save (1 unreached, -21156.7)."""
    row = {"ok": False, "trapped": 0, "sites_short": 0, "n_dead": 17, "layout": [], "launch": None}
    r1741 = [{**row, "unlock_open": 0, "sites_unreached": 1, "check": -18244.6, "label": "seed 9"},
             {**row, "unlock_open": 1, "sites_unreached": 0, "check": -12032.9, "label": "seed 1"},
             {**row, "unlock_open": 0, "sites_unreached": 1, "check": -21156.7, "label": "save"}]
    p1, a1 = pick_final(r1741, log=lambda m: None)
    # seed 1 with the worse check still wins over seed 9: exclusion, not a penalty
    p2, _ = pick_final([{**r1741[0], "check": 50000.0}, r1741[1]], log=lambda m: None)
    # among rows that reach every site, the unlock finished in one harvest first, then the check
    p3, _ = pick_final([{**row, "unlock_open": 1, "sites_unreached": 0, "check": 900.0, "label": "unlock late"},
                        {**row, "unlock_open": 0, "sites_unreached": 0, "check": 100.0, "label": "unlock done"}],
                       log=lambda m: None)
    g = p1["label"] == "seed 1" and not a1 and p2["label"] == "seed 1" and p3["label"] == "unlock done"
    print(("OK   " if g else "FAIL ") + f"pick_final build first: the 17:41 rows -> {p1['label']!r} (every site "
          f"reached); against a site never built with a far better check -> {p2['label']!r}; every site reached, "
          f"unlock first -> {p3['label']!r}")
    return g


def selftest_pick_1741(path=os.path.join(ROOT, "data/fixtures/save-3dec-1741.json"),
                       cands=os.path.join(ROOT, "data/fixtures/pick-1741.json")):
    """Regression (17:41 save, 3 Dec): the final pick never returns a plan with a build site at 0 build points when a
    seed had a candidate that reaches every site. On the real save, with the plan written at 17:47 (Farm #95 never
    built, the better check) and the re-run's best all-sites candidate (worse check) as the same seed's bests: the
    screen (one round, its deadline already past, as on the game PC) assesses the all-sites one, and pick_final takes it
    over the 17:47 plan when both are assessed."""
    if not (os.path.exists(path) and os.path.exists(cands)):
        print("note: data/fixtures/save-3dec-1741.json or pick-1741.json missing; the 17:41 pick check skipped")
        return True
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    ok = True
    try:
        load_save(path)
        configure(staff={}, aim="scripted", goal="build", site_min_bp=8, harvests_per_hour=1.6, **RULE_DEFAULTS)
        _CACHE.clear()
        base = town_from_save()
        tiles = owned_tiles([])
        launch = launch_params()
        fx = json.load(open(cands))
        lay = {}
        for k in ("plan_1747", "all_reached"):
            L, why = plan_layout(base, fx[k], tiles)
            if L is None:
                print(f"FAIL pick 17:41: {k} does not fit the save ({why})")
                return False
            lay[k] = (L, plan_launch(fx[k], launch))
        c47, u47 = check_reach(lay["plan_1747"][0], tiles, base, lay["plan_1747"][1])
        cal, ual = check_reach(lay["all_reached"][0], tiles, base, lay["all_reached"][1])
        pre = u47 >= 1 and ual == 0 and c47 > cal  # the trap: the site-never-built plan has the better check
        bests = [(lay["plan_1747"][0], 0.0, lay["plan_1747"][1]), (lay["all_reached"][0], 0.0, lay["all_reached"][1])]
        scr = screen_seeds([bests], tiles, base, jobs=1, deadline=time.time() - 1, want=1, log=lambda m: None)[0]
        first = scr[0] if scr else None
        rows = [dict(first, label="screened")] if first else []
        a47 = assess(lay["plan_1747"][0], tiles, base, lay["plan_1747"][1])
        rows.append({**a47, "layout": lay["plan_1747"][0], "launch": lay["plan_1747"][1], "label": "17:47 plan"})
        pick, _ = pick_final(rows, log=lambda m: None)
        g = (pre and first is not None and first["sites_unreached"] == 0 and pick is not None
             and pick["sites_unreached"] == 0 and a47["sites_unreached"] >= 1)
        print(("OK   " if g else "FAIL ") + f"pick 17:41: the 17:47 plan (check {c47:.0f}, {u47} site(s) at 0 points) "
              f"against an all-sites candidate (check {cal:.0f}, {ual} unreached): the one-round screen assessed "
              f"{'the all-sites one' if first and first['sites_unreached'] == 0 else 'the 17:47 plan'}, the pick took "
              f"{pick['label'] if pick else None!r} ({pick['sites_unreached'] if pick else '-'} unreached)")
        ok &= g
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


def selftest_stuck_seeds():
    """run_searches never waits for ever (director, 3 Dec: random starts with no checkable launch killed their pool
    workers and the final pick waited for them): a seed whose start raises (even SystemExit) falls back to the save,
    and a seed stuck past its timeout returns its start unscored, while the others return their results."""
    global search
    real = search
    marker = [Bld(-7, "kBoulder", 0, 0, 0)]

    def fake(start, tiles, base, launch, seconds, seed, iters=None, stats=None, log=print):
        if start and start[0].id == -7:  # args are pickled to the worker, so match by id, not identity
            raise SystemExit("no launch on this start")
        if seed == 3:
            import time as _t
            _t.sleep(60)
        return [b.copy() for b in start], float(seed)

    save_start = [Bld(-8, "kBoulder", 1, 1, 0)]
    search = fake
    try:
        out = run_searches(save_start, set(), None, None, 1, [1, 2, 3], jobs=3,
                           starts={2: (marker, None)}, timeout=3)
        out1 = run_searches(save_start, set(), None, None, 1, [1, 2], jobs=1, starts={2: (marker, None)})
    finally:
        search = real
    g1 = [r[1] for r in out1] == [1.0, 2.0] and out1[1][0][0].id == -8
    print(("OK   " if g1 else "FAIL ") + "stuck seeds in this process (--jobs 1): a start that raises SystemExit falls "
          f"back to the save too ({[r[1] for r in out1]})")
    scores = [r[1] for r in out]
    g = (scores[0] == 1.0 and scores[1] == 2.0 and out[1][0][0].id == -8 and scores[2] == -math.inf
         and out[2][2].get("error") == "timeout") and g1
    print(("OK   " if g else "FAIL ") + f"stuck seeds: a start that raises SystemExit falls back to the save (seed 2 "
          f"-> {scores[1]}, from building {out[1][0][0].id}), a seed stuck past its timeout returns unscored "
          f"(seed 3 -> {scores[2]}, {out[2][2].get('error')}), the others return (seed 1 -> {scores[0]})")
    return g


def selftest_red_launch(path=os.path.join(ROOT, harvest_sim.H5_FIXTURE)):
    """No launch is refused for a red aim preview (4 Dec): on the pre-harvest-5 town, x 16.93 at 20 degrees
    (first hit a row-0 bottom face; the rule of 3 Dec called it red and dropped it) is a candidate in FirstBounce.ok, is
    valued by best_launch, and wins pick_final when its check is the best."""
    if not os.path.exists(path):
        print(f"note: {harvest_sim.H5_FIXTURE} missing; red-launch checks skipped")
        return True
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    try:
        load_save(path)
        configure(staff={}, aim="scripted", first_hit=None)
        L, tiles = town_from_save(), owned_tiles()
        own = full_launch(harvest_sim.H5_LAUNCH)
        red = (16.93125, (fdlibm.cos(fdlibm.radians(20)), fdlibm.sin(fdlibm.radians(20))), own[2])
        field = harvest_sim.Field(L, tiles, SAVE, opts={"staff": CONF["opts"].get("staff")})
        P = harvest_sim.pack(field, [], harvest_sim.stock_from_save(L, SAVE))
        g0 = bool(harvest_sim.preview_polyline(P, red[0], 20.0).get("red"))
        fb = FirstBounce(L, tiles)
        g1 = fb.ok(L, own) and fb.ok(L, red)
        row = {"ok": True, "trapped": 0, "unlock_open": 0, "n_dead": 0, "sites_unreached": 0, "sites_short": 0,
               "layout": L}
        rows = [{**row, "launch": red, "check": 9000.0, "label": "red"},
                {**row, "launch": own, "check": 100.0, "label": "white"}]
        p, acc = pick_final(rows, tiles, log=lambda m: None)
        g2 = p is not None and acc and p["label"] == "red"
        v = best_launch(L, tiles, red, step_tiles=8.0, step_deg=70.0, runs=2, log=lambda m: None)[2]
        g3 = math.isfinite(v)
    finally:
        SAVE = saved
        CONF["opts"].clear()
        CONF["opts"].update(conf)
    print(("OK   " if g0 else "FAIL ") + "x 16.93, 20 deg is drawn red (preview_polyline)")
    print(("OK   " if g1 else "FAIL ") + "FirstBounce.ok refuses no launch for a red preview")
    print(("OK   " if g2 else "FAIL ") + f"pick_final: a red-preview row (check 9000) wins over a white one (check 100): "
          f"{p and p['label']!r}")
    print(("OK   " if g3 else "FAIL ") + f"best_launch values the red launch ({v:.1f}; it was minus infinity)")
    return g0 and g1 and g2 and g3


def selftest_site_rules(path=os.path.join(ROOT, "data/fixtures/save-3dec-0122.json")):
    """The two rules of 3 Dec on the 01:22 save of 3 Dec (18 Dense Wheat, Farm #95 a scaffold with 5 points to go), with
    a fixed stand-in harvest so only the rules decide:
      - bounce path: a Dense Wheat out of every harvester's range passes economy.tile_rule when the harvest bounces it
        2.0 times on average in every run, and breaks it when it is hit in only half the runs;
      - sites for their job: Farm #95 placed with that wheat in its range scores more than in its saved corner
        (economy.site_future: what it harvests once built, x the share of its points the harvest gives: all of it at
        5 of 5, half at 2.5, nothing at 0), and the wheat counts as in range for the tile rule when the harvest
        finishes the Farm within site_range_harvests (2) harvests (2.5 a harvest), not at 1 a harvest (5 harvests)."""
    if not os.path.exists(path):
        print("note: data/fixtures/save-3dec-0122.json missing; site rule checks skipped")
        return True
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    ok = True

    def chk(g, text):
        nonlocal ok
        print(("OK   " if g else "FAIL ") + text)
        ok &= bool(g)

    def stage(L):
        built = sum(1 << i for i, b in enumerate(L) if not b.planned)
        active = []
        for k, (i, _, cand, filt) in enumerate(sources(L)):
            if built >> i & 1:
                h = sum(1 << j for j in range(len(L)) if cand >> j & 1 and in_range(L[i], L[j]))
                active.append((k, h & built if filt else h))
        return model(L), active, built

    try:
        load_save(path)
        configure(staff={}, aim="scripted", goal="build", site_min_bp=8, harvests_per_hour=2.0)
        _CACHE.clear()
        L = town_from_save()
        n = len(L)
        i95 = next(i for i, b in enumerate(L) if b.id == 95)
        M, active, built = stage(L)
        chk("harv_built" in M["b"][i95] and M["b"][i95]["harv"][3] == 0 and M["bp_left"][i95] == 5,
            "Farm #95 (scaffold, no worker) harvests nothing now and wheat once built; 5 build points to go")
        hs = [i for i, b in enumerate(L) if not b.planned and "harvest" in roles(b.type)
              and roles(b.type)["harvest"][0] == "kWheat"]
        free = [t for t, b in enumerate(L) if b.type == "kDenseWheat" and not any(in_range(L[h], b) for h in hs)]
        chk(bool(free), f"Dense Wheat out of every wheat harvester's range in the save: {[L[t].id for t in free]}")
        if not free:
            return ok
        t = free[0]

        def hv(bp95=0.0, bounces=0.0, hit=1.0):
            bp_by = [0.0] * n
            bp_by[i95] = bp95
            return {"collected": {}, "took": None, "gold": 0.0, "bp": bp95, "bp_by": bp_by,
                    "bounces": [bounces] * n, "hit": [hit] * n}

        def row(M, active, built, h):
            return next(r for r in economy.tile_rule(M, active, built, h) if r[0] == t)

        r = row(M, active, built, hv(bounces=2.0, hit=1.0))
        chk(r[1] and r[4] == 0, f"bounce path: Dense Wheat #{L[t].id}, in no harvester's range, bounced 2.0 times in "
            f"every run passes the tile rule (range_ok {r[1]}, share {r[4]:.3f})")
        r = row(M, active, built, hv(bounces=2.0, hit=0.5))
        chk(not r[1] and r[4] > 1, f"bounce path: the same tile hit in half the runs breaks it (share {r[4]:.3f})")
        # Farm #95 moved next to that wheat (the model only reads ranges, so overlaps do not matter here)
        L2 = [b.copy() for b in L]
        spot = next(((x, y) for d in range(1, 6) for x in range(L[t].x - d, L[t].x + d + 1)
                     for y in range(L[t].y - d, L[t].y + d + 1)
                     if in_range(Bld(0, L[i95].type, x, y, L[i95].rot, L[i95].lvl), L[t])), None)
        L2[i95].x, L2[i95].y = spot
        M2, active2, built2 = stage(L2)
        V = values()[0]
        got = {}
        for bp in (5.0, 2.5, 0.0):
            v1 = economy.evaluate(M, active, 0, built, V, harvest=lambda p, bp=bp: hv(bp))
            v2 = economy.evaluate(M2, active2, 0, built2, V, harvest=lambda p, bp=bp: hv(bp))
            got[bp] = (v2[0] - v1[0], v2[1]["site_h"]["kWheat"], v1[1]["site_h"]["kWheat"])
        gain = got[5.0][0] - got[0.0][0]  # the move alone also changes auras that reach the Farm (the Mansion's)
        more = got[5.0][1] - got[5.0][2]  # wheat/h once built there, less what it has in range in the saved corner
        chk(gain > 0 and more > 0 and abs(got[2.5][1] - got[5.0][1] / 2) < 1e-9 and got[0.0][1] == 0
            and abs(gain - V["kWheat"] * more) < 1e-6,
            f"site for its job: Farm #95 at {spot} (Dense Wheat #{L[t].id} in range) gains {gain:.1f} over its saved "
            f"corner when the harvest finishes it ({got[5.0][1]:.2f} wheat/h once built against {got[5.0][2]:.2f}, x the "
            f"wheat value; half at 2.5 of 5 points; nothing unbuilt)")
        r25 = row(M2, active2, built2, hv(bp95=2.5))
        r10 = row(M2, active2, built2, hv(bp95=1.0))
        chk(r25[1] and not r10[1], f"tile rule: Dense Wheat #{L[t].id} in the scaffold Farm's range counts as in range "
            f"when the harvest finishes it within 2 harvests ({r25[1]}), not in 5 ({r10[1]})")
        L3 = [b.copy() for b in L]  # Farm #95 where no wheat is in its range: nothing to harvest once built
        wheat = [b for b in L if roles(b.type).get("resource") == "kWheat"]
        spot3 = next(((x, y) for y in range(40) for x in range(40)
                      if not any(in_range(Bld(0, L[i95].type, x, y, L[i95].rot, L[i95].lvl), w) for w in wheat)), None)
        L3[i95].x, L3[i95].y = spot3
        M3, active3, built3 = stage(L3)
        jl = {}
        for bp in (5.0, 1.0):
            info3 = economy.evaluate(M3, active3, 0, built3, V, harvest=lambda p, bp=bp: hv(bp))[1]
            info2 = economy.evaluate(M2, active2, 0, built2, V, harvest=lambda p, bp=bp: hv(bp))[1]
            jl[bp] = (economy.site_jobless(M3, active3, built3, info3), economy.site_jobless(M2, active2, built2, info2))
        chk(jl[5.0] == ([i95], []) and jl[1.0] == ([], []),
            f"site_jobless (opt-in --site-job-penalty): Farm #95 at {spot3}, no wheat in range, finished in a harvest "
            f"-> jobless {jl[5.0][0] == [i95]}; next to Dense Wheat #{L[t].id} -> {jl[5.0][1] == [i95]}; finished in 5 "
            f"harvests -> not counted ({jl[1.0]})")
        hb = dict(repair_pairs(L2)).get(t, [])
        chk(i95 in hb, "repair_pairs lists the scaffold Farm #95 as a wheat harvester (the repair move packs round it)")
    except Exception as e:  # an older economy.py has no site_h / harv_built: report, do not crash the selftest
        chk(False, f"site rules raised {type(e).__name__}: {e}")
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


def selftest_pack(path=os.path.join(ROOT, "data/fixtures/save-2dec-2342.json"), iters=300):
    """On the 23:42 save of 2 Dec (day 31: the town whose layout-now run found no acceptable layout, Wheat Fields out
    of every harvester's range), scripted aim, goal build:
      - the save breaks the range rule (Wheat Fields #0, #25, #31) and repair_pairs / bounce_tiles see its wheat
        fields and forests (2 harvesters each) and its 21 boulders (no stone harvester);
      - pack_layout on the save, both modes and both spot orders, puts every wheat field and forest in a harvester's
        range (a valid layout);
      - stone_stock: the boulders hold 73 full (3 at level 1, 10 at level 2, 8 at level 3), 51 in the save;
      - the hit rule: a boulder bounced 2.0 times on average but in only 25 % of the runs breaks it; hit in every run
        it passes;
      - fortress_check on an Iron Fortress cluster start gives > 0 build points to the build sites in its range;
      - a search from the save (`iters` moves, the repair move on) ends with no tile out of its harvesters' range, and
        search() == _search_reference move for move on it (the repair move in both)."""
    if not os.path.exists(path):
        print("note: data/fixtures/save-2dec-2342.json missing; pack checks skipped")
        return True
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    ok = True

    def chk(g, msg):
        nonlocal ok
        print(("OK   " if g else "FAIL ") + msg)
        ok &= bool(g)

    def out_of_range(L):
        return [L[t].id for t, hs in repair_pairs(L) if not any(in_range(L[h], L[t]) for h in hs)]

    try:
        load_save(path)
        configure(staff={}, aim="scripted", goal="build", site_min_bp=8, harvests_per_hour=2.0)
        _CACHE.clear()
        L, tiles, launch = town_from_save(), owned_tiles(), full_launch(launch_params())
        pairs = repair_pairs(L)
        res_of = {t: roles(L[t].type)["resource"] for t, _ in pairs}
        chk(sorted(out_of_range(L)) == [0, 25, 31] and sorted(set(res_of.values())) == ["kWheat", "kWood"]
            and all(len(hs) == 2 for _, hs in pairs) and len(bounce_tiles(L)) == 21,
            f"23:42 save: Wheat Fields #0, #25, #31 out of range (got {sorted(out_of_range(L))}); "
            f"{len(pairs)} wheat/forest tiles with 2 harvesters each, {len(bounce_tiles(L))} boulders to bounce")
        for mode in ("broken", "all"):
            for order in ("near", "rows"):
                r = pack_layout(L, tiles, mode, order)
                chk(r is not None and not r[2] and not out_of_range(r[0]) and not validate(r[0], tiles),
                    f"pack_layout({mode}, {order}) on the save: every wheat field and forest in a harvester's range"
                    + (f" ({r[1]} moved)" if r else " (no room)"))
        cap, held, _ = stone_stock(L)
        chk((cap, held) == (73, 51), f"stone_stock: boulders hold {cap} full, {held} in the save (73, 51)")
        M = model(L)
        t = bounce_tiles(L)[0]
        n = len(L)
        built = sum(1 << i for i in range(n))
        for share, want in ((0.25, True), (1.0, False)):
            hv = {"bounces": [2.0] * n, "hit": [share] * n, "bp_by": [0.0] * n}
            row = next(r for r in economy.tile_rule(M, [], built, hv) if r[0] == t)
            chk((row[4] > 0) == want, f"hit rule: {L[t].name} #{L[t].id} bounced 2.0 times on average, hit in "
                f"{share:.0%} of the runs -> {'breaks' if row[4] > 0 else 'passes'} (share {row[4]:.3f})")
        fs_ = fortress_start(L, tiles, L, launch, log=lambda m: None)
        if fs_ is None:
            chk(False, "fortress_start found an Iron Fortress cluster on the 23:42 save")
        else:
            fc = fortress_check(fs_[0], tiles, fs_[1])
            chk(fc["in_range"] and fc["bp"] > 0, f"fortress_check on the cluster start: {fc['text']}")
        st = {}
        best, _ = search(L, tiles, L, launch, iters=iters, seed=3, stats=st, log=lambda m: None, screen=False)
        m_, oor = relations(best, tiles, launch)["metrics"], out_of_range(best)
        chk(not set(oor) & set(m_.get("dead") or ()), f"search from the save ({iters} moves, repair on): every tile "
            f"left out of its harvesters' range is in the bounce path (out of range: {oor}; breaking the rule: "
            f"{m_.get('dead')}, a bounce shortfall the short search leaves is not this check's)")
        bf, sf = search(L, tiles, L, launch, iters=60, seed=5, log=lambda m: None, tune_launch=False, screen=False)
        br, sr = _search_reference(L, tiles, L, launch, iters=60, seed=5, log=lambda m: None, tune_launch=False)
        chk(sf == sr and [b.pos() for b in bf] == [b.pos() for b in br],
            f"fast search == reference search over 60 moves on the 23:42 save (repair on): {sf:.1f} vs {sr:.1f}")
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


def selftest_engine():
    """The default search engine is Rust; it runs on Rust when `bxp caps` has every rule the run needs,
    or falls back to Python with the reason (bxp not built or too old, a Python-only option, a rule not ported).
    With bxp built: the multi-seed loop (one bxp anneal, rayon threads) gives each seed the same result on 1 thread
    and 2, and the same as the one-seed call."""
    global RUST_BIN, RUST_CAPS_OVERRIDE
    ok = DEFAULT_ENGINE == "rust" and pick_engine("python") == ("python", None)
    eng, why = pick_engine(None)
    ok &= eng == "rust" or bool(why)
    print(("OK   " if ok else "FAIL ") + f"default search engine {DEFAULT_ENGINE!r} (this run: {eng}"
          + (f", {why}" if why else "") + "); --engine python is python")
    saved_bin, saved_opts, saved_caps = RUST_BIN, CONF["opts"], RUST_CAPS_OVERRIDE
    saved_env = os.environ.pop(RUST_GAP_ENV, None)

    def check(g, text):
        print(("OK   " if g else "FAIL ") + text)
        return g
    try:
        RUST_BIN = os.path.join(ROOT, "engine-rs", "target", "release", "bxp-missing-for-selftest")
        eng, why = pick_engine("rust")
        ok &= check(eng == "python" and "is not built" in (why or ""), f"--engine rust, no bxp: falls back to python ({why})")
        RUST_BIN = sys.executable  # an executable stands in for bxp; RUST_CAPS_OVERRIDE for its `bxp caps`
        RUST_CAPS_OVERRIDE = {"protocol": 1}
        why = rust_engine_problem([])
        ok &= check("older build" in (why or ""), f"--engine rust, a bxp without caps / protocol 2: Python ({why})")
        RUST_CAPS_OVERRIDE = {"protocol": RUST_PROTOCOL, "rules": sorted(RULE_WHY)}
        saved_frame = dict(FRAME)
        FRAME.update(fps=144.0, jitter=0.002, source="test")
        why = rust_engine_problem([])
        RUST_CAPS_OVERRIDE = {"protocol": RUST_PROTOCOL, "rules": sorted(RULE_WHY), "frame_rate": True}
        why2 = rust_engine_problem([])
        req = _rust_request(set(), [], launch_params() if SAVE is not None else (0.0, (0.0, 1.0)), 1, 1)
        FRAME.clear()
        FRAME.update(saved_frame)
        ok &= check("frame-rate input" in (why or "") and why2 is None and rust_engine_problem([]) is None
                    and (req["opts"].get("fps"), req["opts"].get("frame_jitter")) == (144.0, 0.002),
                    f"--engine rust: a frame rate goes to bxp as opts fps / frame_jitter, Rust with any fps when bxp "
                    f"takes one (caps frame_rate), else Python ({why})")
        saved_frame = dict(FRAME)
        FRAME.update(dt=1 / 165, fps=165.0, jitter=0.0, source="test")
        RUST_CAPS_OVERRIDE = {"protocol": RUST_PROTOCOL, "rules": sorted(RULE_WHY), "frame_rate": True}
        why_dt = rust_engine_problem([])
        RUST_CAPS_OVERRIDE = {"protocol": RUST_PROTOCOL, "rules": sorted(RULE_WHY), "frame_rate": True, "frame_dt": True}
        req = _rust_request(set(), [], launch_params() if SAVE is not None else (0.0, (0.0, 1.0)), 1, 1)
        FRAME.clear()
        FRAME.update(saved_frame)
        o_ = req["opts"]
        ok &= check("fixed frame time" in (why_dt or "") and o_.get("frame_dt") == 1 / 165
                    and (o_.get("frame_jitter"), o_.get("frame_double"), o_.get("frame_triple")) == (0.0, 0.0, 0.0),
                    f"--frame-dt: bxp gets opts frame_dt with no jitter or missed vsyncs; a bxp without it is refused ({why_dt})")
        RUST_CAPS_OVERRIDE = {"protocol": RUST_PROTOCOL, "rules": []}
        for k, v in (("dead_penalty", 200.0), ("dead_min_bounces", 1.0)):
            CONF["opts"] = {**saved_opts, k: v}
            why = rust_engine_problem()
            ok &= check("--dead-penalty" in (why or ""), f"--engine rust, {k} {v}: Python until tile-rule-opts ({why})")
        CONF["opts"] = {**saved_opts, **RUST_DEAD_DEFAULTS}
        ok &= check("tile-rule-opts" not in (rust_engine_problem() or ""),
                    "--engine rust, the pre-3-Dec dead_penalty / dead_min_bounces: no tile-rule-opts needed")
        CONF["opts"] = {**saved_opts, "market": 2}
        why = rust_engine_problem()
        ok &= check("Market" in (why or ""), f"--engine rust, a Market (value floor): Python until market-floor ({why})")
        CONF["opts"] = {**saved_opts, "fort_site_penalty": 400.0, "frag_penalty": 30.0, "pocket_guard": True}
        why = rust_engine_problem([])
        ok &= check(all(r in (why or "") for r in ("fortress-hub", "compact", "pocket-guard")),
                    f"--engine rust, the rules of 3 Dec on: each named ({why})")
        CONF["opts"] = saved_opts
        hut = None
        if sim_mode():
            from types import SimpleNamespace
            hut = [SimpleNamespace(type=harvest_sim.HUT)]
            why = rust_engine_problem(hut)
            ok &= check("Gatherer's Hut" in (why or "") and "Gatherer's Hut" not in (rust_engine_problem([]) or ""),
                        f"--engine rust, a Gatherer's Hut in the layout: Python until gatherer-hut ({why})")
        why = rust_engine_problem([])
        ok &= check("not in engine-rs yet" in (why or ""), f"--engine rust, every option at its default, no rule ported: "
                                                           f"Python ({why})")
        os.environ[RUST_GAP_ENV] = "1"
        RUST_GAP[:] = []
        why = rust_engine_problem([])
        ok &= check(why is None and "economy-3dec" in RUST_GAP, f"{RUST_GAP_ENV}=1 (benchmarks): Rust, the gap kept "
                                                                f"for the plan ({', '.join(RUST_GAP)})")
        os.environ.pop(RUST_GAP_ENV)
        RUST_GAP[:] = []
        RUST_CAPS_OVERRIDE = {"protocol": RUST_PROTOCOL, "rules": sorted(RULE_WHY)}
        CONF["opts"] = {**saved_opts, "market": 2, "dead_penalty": 0.0, "fort_site_penalty": 400.0, "frag_penalty": 30.0,
                        "inert_bounce_penalty": 1.0, "site_job_penalty": 100.0, "pocket_guard": True}
        why = rust_engine_problem(hut)
        ok &= check(why is None, f"--engine rust, every rule in bxp caps: Rust (the switch is DEFAULT_ENGINE) ({why})")
    finally:
        CONF["opts"], RUST_BIN, RUST_CAPS_OVERRIDE = saved_opts, saved_bin, saved_caps
        if saved_env is not None:
            os.environ[RUST_GAP_ENV] = saved_env
        RUST_GAP[:] = []
    if not os.access(RUST_BIN, os.X_OK):
        print(f"note: {paths.rel(RUST_BIN, ROOT)} not built; the Rust loop checks are skipped")
        return ok
    caps = rust_caps()
    ok &= check(caps.get("protocol", 0) >= RUST_PROTOCOL and caps.get("multi_seed"), f"bxp caps: {caps}")
    unported = sorted(set(RULE_WHY) - set(caps.get("rules") or []))
    ok &= check(unported == [], f"bxp caps: every rule is in engine-rs (the Gatherer's Hut since rust-search-2; not "
                                f"ported: {', '.join(unported) or 'none'})")
    if SAVE_PATH is None or not sim_mode():
        return ok
    return ok & selftest_rust_loop() & selftest_rust_checks()


def selftest_trap_pick():
    """pick_final ranks by the check score without a trapped worker's lift (assess: trap_runs -> check_pick): a row
    whose check leads only because of a trap outlier is not the pick, and the log names it."""
    lines = []
    row = {"layout": None, "launch": None, "ok": True, "unlock_open": 0, "trapped": 0, "n_dead": 0, "sites_unreached": 0,
           "sites_short": 0}
    a = dict(row, label="trap", check=1000.0, check_pick=700.0, trap_runs=2, trap_outlier=True)
    b = dict(row, label="clean", check=900.0, check_pick=900.0, trap_runs=0, trap_outlier=False)
    c = dict(row, label="old row without trap fields", check=800.0)
    pick, acc = pick_final([a, b, c], log=lines.append)
    g = pick is b and acc and any("TRAP OUTLIER" in ln and "trap" in ln for ln in lines)
    # cover_slots: a building on (8, 2) and (9, 2) in chunk (1, 0) beside unbought chunk (0, 0): its column-8 cell
    from types import SimpleNamespace as NS
    bld = NS(planned=False, cells=lambda: [(8, 2), (9, 2)])
    own = {(x, y) for x in range(8, 16) for y in range(6)}
    s1 = cover_slots([bld], own)
    s2 = cover_slots([bld], own | {(x, y) for x in range(8) for y in range(6)})  # chunk (0, 0) bought: no cover
    g &= s1 == [(8, 2)] and s2 == []
    # director, 3 Dec: the current layout (a row of known_plans) is kept when it passes and no passing row beats it,
    # however high a failing row's check is
    cur = dict(row, label="earlier: current (save)", check=100.0)
    bad = dict(row, label="seed 1", check=5000.0, ok=False, n_dead=3)
    worse = dict(row, label="seed 2", check=90.0)
    pk, ac = pick_final([bad, worse, cur], log=lambda m: None)
    g &= pk is cur and ac
    print(("OK   " if g else "FAIL ") + f"final pick: a check lifted by a trapped worker (1000, 700 without it) loses to "
          f"900 (picked: {pick and pick['label']}); TRAP_BOUNCES {TRAP_BOUNCES}, MIN_SCORE_RUNS {MIN_SCORE_RUNS}; "
          f"cover_slots beside an unbought chunk {s1}, none once it is bought")
    return g


def selftest_one_run():
    """One-run scoring: on only for scripted aim with a fixed frame time and a bxp that has it; the pick ranks by the
    one-run score over the stocks, and the 64-harvest net speaks up only past its own noise."""
    global RUST_CAPS_OVERRIDE
    saved = (dict(ONE_RUN), dict(FRAME), CONF["opts"], RUST_CAPS_OVERRIDE)
    g = True
    try:
        for aim, dt, cap, mode, want in (("scripted", 1 / 240, True, "on", True), ("scripted", 1 / 240, True, "off", False),
                                         ("scripted", 1 / 240, True, "auto", ONE_RUN_AUTO), ("scripted", 1 / 240, False, "auto", False),
                                         ("scripted", None, True, "auto", False), ("human", 1 / 240, True, "auto", False)):
            CONF["opts"] = {**saved[2], "aim": aim}
            FRAME["dt"] = dt
            RUST_CAPS_OVERRIDE = {"one_run": True} if cap else {}
            g &= set_one_run(mode) == want
        for aim, dt in (("human", 1 / 240), ("scripted", None)):
            CONF["opts"] = {**saved[2], "aim": aim}
            FRAME["dt"] = dt
            try:
                set_one_run("on")
                g = False
            except SystemExit:
                pass
        ln0 = launch_params() if SAVE is not None else (0.0, (0.0, 1.0))
        # the aim written into the game (the default): one run is the harvest, no confirmations, the pick by the one run
        ONE_RUN.update(on=True, check=True, report=None, written=True)
        o = _rust_request(set(), [], ln0, 1, 1)["opts"]
        g &= o.get("deterministic") is True and o.get("draw_every") == 0
        row0 = {"layout": None, "launch": None, "ok": True, "unlock_open": 0, "trapped": 0, "n_dead": 0, "sites_unreached": 0,
                "sites_short": 0, "check": 0.0}
        lucky = dict(row0, label="lucky", one_run=1600.0, launched=900.0)
        steady = dict(row0, label="steady", one_run=1500.0, launched=1200.0)
        g &= pick_final([lucky, steady], log=lambda m: None)[0] is lucky
        # a near tie: the one that stays best on the next harvests (next_harvest_scores) wins
        lasting = dict(row0, label="lasting", one_run=1595.0, next_mean=1500.0, tie_top=1600.0)
        g &= pick_final([dict(lucky, next_mean=1000.0, tie_top=1600.0), lasting], log=lambda m: None)[0] is lasting
        CONF["opts"], FRAME["dt"], RUST_CAPS_OVERRIDE = {**saved[2], "aim": "scripted"}, 1 / 240, {"one_run": True}
        g &= set_one_run("on") and not ONE_RUN["check"]
        # the aim clicked (--aim-not-written): confirmations, the pick by the mean over other stocks, the 64-run net
        ONE_RUN.update(on=True, check=True, report=None, written=False)
        o = _rust_request(set(), [], ln0, 1, 1)["opts"]
        g &= o.get("deterministic") is True and o.get("draw_every") == ONE_RUN_EPOCH
        g &= pick_final([lucky, steady], log=lambda m: None)[0] is steady
        row = {"layout": None, "launch": None, "ok": True, "unlock_open": 0, "trapped": 0, "n_dead": 0, "sites_unreached": 0,
               "sites_short": 0}
        a = dict(row, label="one-run", check=700.0, check_se=40.0, one_run=1500.0, launched=1200.0)
        b = dict(row, label="check", check=900.0, check_se=40.0, one_run=1000.0, launched=800.0)
        c = dict(row, label="no one-run score", check=5000.0, ok=True, check_se=40.0)
        pick, _ = pick_final([a, b, c], log=lambda m: None)
        g &= pick is a
        for ck, loud in ((900.0, True), (800.0, False), (600.0, False)):  # noise 2 x sqrt(40^2 + 40^2) = 113
            lines = []
            r = one_run_net(a, [a, dict(b, check=ck)], log=lines.append)
            g &= any("DISAGREE" in x for x in lines) == loud and r["agree"] != loud
        ONE_RUN["check"] = False
        lines = []
        g &= "agree" not in one_run_net(a, [a, b], log=lines.append) and not any("DISAGREE" in x for x in lines)
    finally:
        ONE_RUN.clear()
        ONE_RUN.update(saved[0])
        FRAME.clear()
        FRAME.update(saved[1])
        CONF["opts"], RUST_CAPS_OVERRIDE = saved[2], saved[3]
    print(("OK   " if g else "FAIL ") + "one-run scoring: scripted aim with a fixed frame time only; the pick ranks by the one-run "
          "score (its own run when the aim is written, else its mean over other stocks); the 64-harvest net, without a written "
          "aim, is loud only past its noise")
    return g


def scripted_aim_label(engine="rust"):
    """The scripted aim spread behind a plan's scores on the engine that searched it, for report lines: "+-0.05 deg" (x
    exact) on Rust; "+-0.3 deg, x +-0.03 tile" on Python, whose scores keep harvest_sim's frozen spread."""
    sp = aim_spec_of("scripted") if engine == "python" else forecast_spec("scripted")
    tiles = sp["x"] / harvest_sim.TILE
    return f"+-{sp['deg']:g} deg" + (f", x +-{tiles:g} tile" if tiles else "")


def selftest_shortfall_wording():
    """tile_shortfall never words a dead tile as impossible (3 Dec 16:25: "don't say it's impossible"): the
    text says THIS search found no spot for N tiles, and that a longer run or another start may find one."""
    def row(i, ok, hs, hit):
        return {"id": i, "name": "Boulder", "res": "kStone", "x": i, "y": 3, "ok": ok, "harvesters": hs, "hit": hit}
    rows = ([row(1, True, ["Theater #86"], 1.0), row(2, True, [], 0.95)]
            + [row(i, False, [], 0.6) for i in (3, 4, 5)])
    sf = tile_shortfall(rows)
    txt = sf[0]["text"] if len(sf) == 1 else ""
    low = txt.lower()
    ok = (len(sf) == 1 and "this search found no spot for 3 (" in txt and "not a proof" in low
          and not any(w in low for w in ("no such spot", "impossible", "cannot be", "would fix"))
          and len(sf[0]["dead"]) == 3 and tile_shortfall(rows[:2]) == [])
    print(("OK   " if ok else "FAIL ") + f"tile_shortfall wording: no claim of impossibility ({txt[:90]}...)")
    return ok


def selftest_forecast_spec():
    """forecast_spec: scripted aim at engine-rs's measured spread whatever harvest_sim.AIM_MODES holds (a Python run),
    human aim as aim_spec_of."""
    saved = dict(harvest_sim.AIM_MODES["scripted"])
    try:
        harvest_sim.AIM_MODES["scripted"] = {"deg": 0.3, "x": 0.03 * harvest_sim.TILE, "dist": "uniform"}
        sp, rs = forecast_spec("scripted"), rust_scripted_spread()
        g = rs is not None and sp == rs and sp["deg"] < 0.3 and forecast_spec("human") == aim_spec_of("human")
        g = g and "0.3" not in scripted_aim_label() and scripted_aim_label().startswith(f"+-{rs['deg']:g} deg")
        g = g and scripted_aim_label("python") == "+-0.3 deg, x +-0.03 tile"  # the spread its scores were made with
    finally:
        harvest_sim.AIM_MODES["scripted"] = saved
    print(("OK   " if g else "FAIL ") + f"forecast_spec: scripted at engine-rs's measured spread ({sp}) on a Python run "
          f"too; human as aim_spec_of")
    return g


def selftest_gold_band():
    """gold_band: GOLD_SPREAD_FACTOR x sd around the median, wider than the simulator's p10-p90, never below 0, shown
    "calibrated"; the same factor and quantile as engine-rs/engine/src/calib.rs."""
    import re
    b = gold_band([10.0, 12.0, 14.0, 16.0, 18.0])
    sd = math.sqrt(8.0)
    g = (b["median"] == 14.0 and abs(b["sd"] - sd) < 1e-12 and abs(b["p90"] - (14 + Z90 * GOLD_SPREAD_FACTOR * sd)) < 1e-9
         and b["p90"] - b["p10"] > b["sim_p90"] - b["sim_p10"] and gold_band([0.0, 0.0, 30.0])["p10"] == 0.0
         and fmt_range(b).endswith(" calibrated") and not fmt_range({"median": 1, "p10": 0, "p90": 2}).endswith("calibrated"))
    src = open(os.path.join(ROOT, "engine-rs", "engine", "src", "calib.rs")).read()
    num = lambda name: float(re.search(rf"pub const {name}: f64 = ([0-9.]+);", src).group(1))  # noqa: E731
    g2 = num("GOLD_SPREAD_FACTOR") == GOLD_SPREAD_FACTOR and num("Z90") == Z90
    print(("OK   " if g and g2 else "FAIL ") + f"gold_band: x{GOLD_SPREAD_FACTOR:g} sd around the median, marked calibrated "
          f"({fmt_range(b)} vs the simulator's {b['sim_p10']:.0f}-{b['sim_p90']:.0f}); calib.rs agrees: {g2}")
    return g and g2


class _StubB:
    """selftest_screen_seeds: a one-building layout that pickles (the pool's tasks)."""

    def __init__(self, id_):
        self.id = id_

    def pos(self):
        return (self.id, 0, 0)


def selftest_screen_seeds(trials=200):
    """screen_seeds (every seed at once, a seed stops at its first acceptable best) picks what the serial screen
    (screen_bests, 4 acceptable each, no cap) picks, on random check scores and acceptability (assess and check_score
    stubbed); with screen_bests' want and cap (FEASIBLE_PER_SEARCH, SCREEN_MAX_ASSESS) its rows are the serial
    screen's, row for row."""
    g = globals()
    saved = {k: g[k] for k in ("assess", "check_reach", "FirstBounce")}
    rnd = random.Random(5)
    table = {}

    class FB:
        def __init__(self, L, tiles):
            pass

        def ok(self, L, ln, target=None):
            return table[L[0].id]["launch_ok"]
    g["FirstBounce"] = FB
    g["check_reach"] = lambda L, tiles, base, ln: (table[L[0].id]["check"], table[L[0].id]["a"]["sites_unreached"])
    g["assess"] = lambda L, tiles, base, ln: dict(table[L[0].id]["a"])
    ok = True
    try:
        for t in range(trials):
            table.clear()
            per = []
            for k in range(rnd.randint(1, 5)):
                bests = []
                for i in range(rnd.randint(0, 12)):
                    uid = len(table)
                    good = rnd.random() < 0.25
                    table[uid] = {"check": float(rnd.randint(0, 30)), "launch_ok": t % 2 == 0 or rnd.random() < 0.85,
                                  "a": {"check": None, "ok": good, "trapped": 0 if good or rnd.random() < 0.5 else 1,
                                        "unlock_open": 0, "n_dead": 0 if good else rnd.randint(0, 2),
                                        "sites_unreached": 0 if good or rnd.random() < 0.6 else 1,
                                        "sites_short": 0}}
                    table[uid]["a"]["check"] = table[uid]["check"]
                    bests.append(([_StubB(uid)], 0.0, (1.0, (1.0, 0.0))))
                per.append(bests)
            # the pick: a seed stopping at its first acceptable best picks what the serial screen with 4 picks (no
            # assessment cap on either side); the rows: with the same want and cap, screen_seeds' rows are the serial
            # screen's (screen_bests' defaults: FEASIBLE_PER_SEARCH, SCREEN_MAX_ASSESS)
            ser_pick = [screen_bests(b, None, None, want=4, max_assess=10 ** 9) for b in per]
            par = screen_seeds(per, None, None, jobs=1 + t % 3, want=1, log=lambda m: None, max_assess=10 ** 9)
            ser = [screen_bests(b, None, None) for b in per]
            par4 = screen_seeds(per, None, None, jobs=1 + t % 4, want=FEASIBLE_PER_SEARCH, log=lambda m: None)
            ids = lambda xs: [[r["layout"][0].id for r in o] for o in xs]  # noqa: E731
            lab = lambda xs: [dict(r, label=f"seed {k}") for k, o in enumerate(xs) for r in o]  # noqa: E731
            def pick(xs):
                try:
                    return pick_final(lab(xs), tiles=set(), log=lambda m: None) if any(xs) else (None, False)
                except SystemExit:  # no candidate's launch passes
                    return None, False
            pa, aa = pick(ser_pick)
            pb, ab = pick(par)
            same = (pa is None and pb is None) or (pa is not None and pb is not None and
                                                   pa["layout"][0].id == pb["layout"][0].id)
            # rows: screen_bests counts acceptable rows whatever their launch, screen_seeds those pick_final keeps,
            # so the rows agree when every launch passes (even trials)
            if not (same and aa == ab and (t % 2 or ids(par4) == ids(ser))):
                ok = False
                print(f"FAIL screen_seeds trial {t}: pick {pa and pa['layout'][0].id} vs {pb and pb['layout'][0].id}")
                break
        # a deadline already past when the screen starts (slow check scores): the first round still runs
        late = screen_seeds(per, None, None, jobs=2, deadline=time.time() - 1, want=1, log=lambda m: None)
        g_late = all(bool(o) == bool(b) for o, b in zip(late, per))
        print(("OK   " if g_late else "FAIL ") + "screen_seeds, a deadline past before the first round: every seed "
              "with bests still has rows")
        ok &= g_late
    finally:
        g.update(saved)
    print(("OK   " if ok else "FAIL ") + f"screen_seeds: {trials} random screens, the pick == the serial screen's "
          "(want 1), the rows == its rows (same want and cap, every launch allowed)")
    return ok


def selftest_rust_loop(iters=120, seeds=(3, 4, 5)):
    """One bxp anneal for 3 seeds on 1 thread and on 2 == each seed alone (_search_rust): the same best score, layout,
    launch, bests and move count, so --jobs never changes a seed's plan. Runs whatever rules bxp has (RUST_GAP_ENV)."""
    global ENGINE
    saved_env, saved_engine = os.environ.get(RUST_GAP_ENV), ENGINE
    os.environ[RUST_GAP_ENV] = "1"
    ok = True
    try:
        ENGINE = "rust"
        launch = launch_params()
        base, start, tiles, _ = build_start(argparse.Namespace(scaffold="", start_from="", extra_chunk=[],
                                                               no_reserve=False, plan=""))
        quiet = lambda m: None  # noqa: E731
        key = lambda r: (r[1], [b.pos() for b in r[0]], r[2]["launch"], r[2]["iters"],  # noqa: E731
                         [(s, [b.pos() for b in L]) for L, s, _ in r[2]["bests"]])
        runs = {}
        for jobs in (1, 2):
            req = _rust_request(tiles, base, launch, 0, iters, jobs=jobs)
            req["seeds"] = [{"seed": s, "start": _blds_json(start)} for s in seeds]
            res, errs = _rust_run(req, quiet)
            runs[jobs] = {s: key(_rust_stats(res[s], start, launch)) for s in seeds if s in res}
        alone = {}
        for s in seeds:
            st = {}
            L, sc = _search_rust(start, tiles, base, launch, 0, s, quiet, iters=iters, stats=st)
            alone[s] = key((L, sc, st))
        g = len(runs[1]) == len(seeds) and runs[1] == runs[2] == alone
        ok &= g
        print(("OK   " if g else "FAIL ") + f"bxp anneal, seeds {list(seeds)} x {iters} moves: 1 thread == 2 threads == "
              f"each seed alone (best {', '.join(f'{runs[1][s][0]:.1f}' for s in seeds if s in runs[1])})")
    finally:
        ENGINE = saved_engine
        RUST_GAP[:] = []
        if saved_env is None:
            os.environ.pop(RUST_GAP_ENV, None)
        else:
            os.environ[RUST_GAP_ENV] = saved_env
    return ok


def selftest_rust_checks():
    """An engine-rs run's checks are engine-rs's (use_rust_checks): the score and the 64-harvest check == bxp anneal's own
    score of the start layout (one move), `bxp sim`'s harvests == `bxp trace`'s, and Python's simulator refuses to run."""
    import subprocess
    import tempfile
    saved, ok = CONF["opts"], True
    saved_env = os.environ.get(RUST_GAP_ENV)
    os.environ[RUST_GAP_ENV] = "1"
    try:
        try:
            use_rust_checks()
        except SystemExit as e:
            print(f"FAIL {e}")
            return False
        tiles, L, launch = owned_tiles(), town_from_save(), full_launch(launch_params())
        for aim in ("human", "scripted"):
            for check in (None, CHECK_RUNS):
                CONF["opts"] = {**saved, "aim": aim, "check_runs": check}
                req = _rust_request(tiles, L, launch, 0, 1, tune_launch=False)
                req["opts"]["reuse"] = False
                req["seeds"] = [{"seed": 1, "start": _blds_json(L)}]
                res, errs = _rust_run(req, lambda m: None)
                a, b = res[1].get("start_score", res[1]["score"]), total_score(L, tiles, L, launch)[0]
                # (one move can only raise the best: equal, unless that move improved the start)
                g = not errs and (a == b or (a > b and [tuple(p) for p in res[1]["layout"]] != [(x.x, x.y, x.rot) for x in L]))
                ok &= g
                print(("OK   " if g else "FAIL ") + f"engine-rs's score in layout.py, {aim} aim, "
                      f"{'the check' if check else 'the search score'}: {b:.3f} (bxp anneal {a:.3f})")
        CONF["opts"] = saved
        bmask = sum(1 << i for i, b in enumerate(L) if not b.planned)
        field = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
        crew = stage_crew(L, bmask, launch)
        ce, sm = harvest_sim.town_bonuses(L, bmask)
        P = harvest_sim.pack(field, crew, None, ce, sm)
        got = harvest_sim.run_many(P, [(launch[0], launch[1][0], launch[1][1], k, list(P.held)) for k in range(3)], log=True)
        d = harvest_sim.rust_def(P)
        case = {**{k: d[k] for k in ("save", "buildings", "tiles", "stage", "staff")}, **rust_frame(), "order": d["chars"],
                "stock": [[i, u] for i, u in enumerate(P.held)], "launch": _launch_json(launch), "seeds": [0, 1, 2]}
        with tempfile.TemporaryDirectory(prefix="bxp-") as td:
            p = os.path.join(td, "t.json")
            with open(p, "w") as fh:
                json.dump({"cases": [case]}, fh, default=str)
            q = subprocess.run([RUST_BIN, "trace", "--request", p], cwd=ROOT, capture_output=True, text=True, check=True)
        want = json.loads(q.stdout)["cases"][0]["runs"]
        g = all((r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[8]) == (w["bounces"], w["took"], w["bp"], w["gold"], w["wall_bounces"],
                w["duration"], w["ends"], w["wb"]) and [list(e) for e in lg] == w["log"] for (r, lg), w in zip(got, want))
        ok &= g
        print(("OK   " if g else "FAIL ") + f"bxp sim's harvests == bxp trace's, {len(want)} with their logs")
        # a Gatherer's Hut's pack: its bounce counters change from run to run (P.b0), the definition does not
        Pm = harvest_sim.mini_pack(field, 0, crew[0])
        mine = next((i for i in range(field.n) if field.effect[i] and field.effect[i][0] == "mine"), 0)
        job = [(L[0].centre()[0], *launch[1], 5, list(Pm.held))]
        r0 = harvest_sim.run_many(Pm, job)[0][0]
        Pm.b0 = [7 if i == mine else 0 for i in range(field.n)]
        r1 = harvest_sim.run_many(Pm, job)[0][0]
        g = r1[0][mine] >= 7 + (r0[0][mine] > 0) and len(r0[0]) == field.n
        ok &= g
        print(("OK   " if g else "FAIL ") + "a hut's run on engine-rs, its bounce counters sent run by run")
        st = None
        if fortress_of(L) is not None:
            try:
                st = fortress_start(L, tiles, L, launch, log=lambda m: None)
            except RuntimeError as e:
                ok = False
                print(f"FAIL the Fortress start needs Python's simulator: {e}")
        print(f"note: Fortress start: {st[2] if st else 'none on this save'}")
        n = 0
        for fn in (harvest_sim.run_py, harvest_sim.run_c):
            try:
                fn(P, launch[0], launch[1][0], launch[1][1], 0)
            except RuntimeError:
                n += 1
        ok &= n == 2
        print(("OK   " if n == 2 else "FAIL ") + "Python's simulator refuses to run in an engine-rs run")
    finally:
        CONF["opts"] = saved
        harvest_sim.use_rust(None)
        _HCACHE.clear()
        if "gatherer_hut" in sys.modules:
            sys.modules["gatherer_hut"]._WRAP_CACHE.clear()
        RUST_GAP[:] = []
        if saved_env is None:
            os.environ.pop(RUST_GAP_ENV, None)
        else:
            os.environ[RUST_GAP_ENV] = saved_env
    return ok


def selftest_reuse(moves=1000, seed=11, verbose=True):
    """The run-by-run reuse (StageHarvest) against fresh simulation: after each of `moves` seeded random moves
    (relocations, nudges, swaps, launch moves; 30 % undone, accepted states kept as the reference as the search
    does), FastScore's total and each stage's simulated harvest (per-building bounces, units, build points, gold)
    must equal total_score's fresh ensemble_stock exactly, with the score's 12 runs in human aim. Configurations: the
    save; 3 scaffolds + a planned forest, lumberyard and wheat field; a planned staffed Gold Mine + 2 boulders. Also
    PackBuilder.build == pack(Field(...)) on every layout. Prints how many runs were reused (the test is not empty)."""
    ok = True
    launch0 = full_launch(launch_params())
    conf = dict(CONF["opts"])
    sc_ids = ",".join(str(b["id"]) for b in SAVE["buildings"][:3])
    cases = [("save", "", ()), ("3 scaffolds + planned forest/lumberyard/wheat", sc_ids,
                                ("kForest", "kIdleLumberyard", "kWheatField")),
             ("planned Gold Mine (staffed) + 2 boulders", "", ("kGoldMine", "kBoulder", "kBoulder"))]
    xr = None
    for cfg, scaff, plan in cases:
        configure(harvest_runs=12, staff={}, aim="human", reuse=True)
        args = argparse.Namespace(scaffold=scaff, start_from="", extra_chunk=[], no_reserve=False, plan=",".join(plan))
        base, L, tiles, _ = build_start(args)
        xr = launch_range(tiles)
        if "kGoldMine" in plan:
            mine = [b for b in L if b.type == "kGoldMine" and b.planned]
            idle = [c["type"] for c in SAVE["chars"] if available_char(SAVE, c) and c.get("state") == "kIdle"]
            if mine and idle:
                configure(staff={mine[0].id: idle[-1]})
        fs = FastScore(L, tiles, base, launch0)
        fs.launch = launch0
        rnd = random.Random(seed)
        tl = sorted(tiles)
        bad = bad_hv = bad_pack = checked = 0
        launch = launch0
        fs.total()
        fs.accept()
        while checked < moves:
            v = rnd.random()
            old_l = launch
            grp = []
            if v < 0.1:
                nl = (min(max(launch[0] + rnd.uniform(-0.5, 0.5), xr[0]), xr[1]), launch[1], launch[2])
                launch = fs.launch = nl
            else:
                a = rnd.choice(L)
                if v < 0.45:
                    grp = [(a, (a.x + rnd.choice((-1, 0, 1)), a.y + rnd.choice((-1, 0, 1)), a.rot))]
                elif v < 0.7:
                    grp = [(a, rnd.choice(tl) + (rnd.randrange(4),))]
                else:
                    b = rnd.choice(L)
                    grp = [(a, b.pos()), (b, a.pos())] if b is not a else [(a, a.pos())]
                old = [(b, b.pos()) for b, _ in grp]
                for b, p in grp:
                    b.x, b.y, b.rot = p
                if validate(L, tiles):
                    for b, p in old:
                        b.x, b.y, b.rot = p
                    continue
                fs.update([L.index(b) for b, _ in grp])
            s_fast = fs.total()
            s_full, r1, r2 = total_score(L, tiles, base, launch)
            bad += s_fast != s_full
            for h, r in zip(fs.sh, (r1, r2)):
                want = r and r.get("harvest")
                bad_hv += want is not None and h.last_hv != want
            if checked % 25 == 0:
                for h in fs.sh:
                    bld = h.builder(launch)
                    P1 = bld.build(L)
                    P2 = harvest_sim.pack(harvest_sim.Field(L, tiles, SAVE, stage_mask=h.bmask,
                                                            opts={"staff": CONF["opts"].get("staff")}),
                                          stage_crew(L, h.bmask, launch), None, h.ce, h.sm)
                    bad_pack += any(getattr(P1, k) != getattr(P2, k) for k in harvest_sim.Pack.__slots__
                                    if k not in ("_cargs", "src", "def_key"))
            checked += 1
            if rnd.random() < 0.3:  # undo, as a rejected search step does
                if grp:
                    for b, p in old:
                        b.x, b.y, b.rot = p
                    fs.update([L.index(b) for b, _ in grp])
                launch = fs.launch = old_l
                bad += fs.total() != total_score(L, tiles, base, launch)[0]
            else:
                fs.accept()
        st = fs.harvest_stats()
        good = not bad and not bad_hv and not bad_pack and st["reused"] > 0
        if verbose:
            print(("OK   " if good else f"FAIL {bad} scores / {bad_hv} harvests / {bad_pack} packs differ: ") +
                  f"reused runs == fresh simulation after each of {moves} random moves ({cfg}): {st['runs']} runs "
                  f"asked, {st['reused']} reused ({st['reused'] / max(st['runs'], 1):.0%}); PackBuilder == pack")
        ok &= good
    CONF["opts"] = conf
    _CACHE.clear()
    return ok


def selftest_staff(path=os.path.join(ROOT, "data/fixtures/save-2dec-1531.json")):
    """On the 15:31 save of 2 Dec (Gold Mine #41 built, no worker): kInfluencer (unlocked at level 0 in the save, not
    selectable in the game) is never available, kShade (in the harvest order) is; --staff kGoldMine=kShade staffs the
    built mine, the mine mines (Field effect), kShade leaves the crew; without --staff the pick is an available
    character; the report names the staff."""
    if not os.path.exists(path):
        print("note: data/fixtures/save-2dec-1531.json missing; staff checks skipped")
        return True
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    ok = True
    try:
        load_save(path)
        configure(staff={}, aim="human", harvest_runs=4)
        chars = {c["type"]: c for c in SAVE["chars"]}
        g = not available_char(SAVE, chars["kInfluencer"]) and available_char(SAVE, chars["kShade"])
        print(("OK   " if g else "FAIL ") + "kInfluencer (the False Messiah) is not an available character, kShade is")
        ok &= g
        L, tiles, launch = town_from_save(), owned_tiles(), full_launch(launch_params())
        mines = unstaffed_mines(L)
        g = [b.id for b in mines] == [41]
        print(("OK   " if g else f"FAIL {[b.id for b in mines]} ") + "the built Gold Mine #41 has no worker in the save")
        ok &= g
        lines = assign_staff(L, tiles, launch, "kGoldMine=kShade")
        f = harvest_sim.Field(L, tiles, SAVE, opts={"staff": CONF["opts"].get("staff")})
        i41 = next(i for i, b in enumerate(L) if b.id == 41)
        crew = [w["char"] for w in stage_crew(L, sum(1 << i for i in range(len(L))), launch)]
        txt = report(L, tiles, L, launch, "staff")[0]
        g = (CONF["opts"]["staff"] == {41: "kShade"} and (f.effect[i41] or ("",))[0] == "mine"
             and "kShade" not in crew and "Gold Mine#41: kShade" in txt)
        print(("OK   " if g else f"FAIL {lines} {crew} ") + "--staff kGoldMine=kShade staffs the built mine #41: it "
              "mines, kShade stays home from the harvest, the report names the staff")
        ok &= g
        configure(staff={})
        ch, rows = pick_staff(L, tiles, launch)
        g = ch is not None and ch != "kInfluencer" and all(t != "kInfluencer" for _, _, t in rows)
        print(("OK   " if g else f"FAIL {ch} {rows} ") + f"pick_staff never offers kInfluencer (picked {ch})")
        ok &= g
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


def selftest_first_hit(path=os.path.join(ROOT, harvest_sim.H5_FIXTURE), iters=300):
    """--first-hit on the pre-harvest-5 town: FirstBounce (the search's cheap check) names the same first bounce as
    harvest_sim.first_hits (a fresh Field and pack) on random launches and layouts; a search with --first-hit
    kHauntedHouse that starts from a launch hitting the Gold Mine first ends on a launch whose first bounce is the
    Haunted House (checked with first_hits), and so does best_launch; without the option nothing changes."""
    if not os.path.exists(path):
        print(f"note: {harvest_sim.H5_FIXTURE} missing; --first-hit checks skipped")
        return True
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    ok = True

    def say(g, msg):
        nonlocal ok
        print(("OK   " if g else "FAIL ") + msg)
        ok &= bool(g)
    try:
        load_save(path)
        configure(staff={}, aim="scripted", first_hit=None)
        L, tiles = town_from_save(), owned_tiles()
        launch = full_launch(harvest_sim.H5_LAUNCH)
        fb = FirstBounce(L, tiles)
        rnd = random.Random(5)
        xr = launch_range(tiles)
        bad = 0
        layouts = [L] + [scr for scr in (_shuffle_some(L, tiles, rnd) for _ in range(4)) if scr]
        n = 0
        for LL in layouts:
            fb_ = FirstBounce(LL, tiles)
            f = harvest_sim.Field(LL, tiles, SAVE)
            for _ in range(40):
                a = fdlibm.radians(rnd.uniform(15, 165))
                ln = (rnd.uniform(*xr), (fdlibm.cos(a), fdlibm.sin(a)))
                s_ = fb_.of(LL, ln)
                name = "bottom" if s_ == harvest_sim.BOTTOM else "wall" if s_ is not None and s_ < 0 else \
                    f.name[s_] if s_ is not None else None
                got = harvest_sim.first_hits(f, [{"char": "x", "speed_mult": 1.0, "pickup": 0.125, "upg": {},
                                                   "clock_bonus": 0}], ln, None, 1)
                bad += (got[:1] or [None])[0] != name
                n += 1
        say(not bad, f"FirstBounce == harvest_sim.first_hits on {n} random launches over {len(layouts)} layouts")
        out_n, all_n = 0, 0
        for t_ in sorted({b.type for b in L}):
            for _, (ax_, ay_), _ in first_hit_launches(fb, L, tiles, launch, step_tiles=1.0, target=t_):
                d_ = math.degrees(math.atan2(ay_, ax_))
                all_n += 1
                out_n += not AIM_MIN_DEG - 1e-9 <= d_ <= AIM_MAX_DEG + 1e-9
        say(all_n and not out_n, f"first_hit_launches stays within the game's aim limits ({AIM_MIN_DEG:.0f}-"
                                 f"{AIM_MAX_DEG:.0f} degrees): {out_n} of {all_n} replacement launches outside")
        f = harvest_sim.Field(L, tiles, SAVE)
        crew1 = stage_crew(L, sum(1 << i for i in range(len(L))), launch)[:1]
        say(harvest_sim.first_hits(f, crew1, launch, None, 1) == ["kGoldMine#41"] and not fb.ok(L, launch,
                                                                                                 "kHauntedHouse"),
            "harvest 5's launch first hits Gold Mine #41, not the Haunted House")
        configure(first_hit="kHauntedHouse")
        st = {}
        best, sc = search(L, tiles, L, launch, iters=iters, seed=3, stats=st, log=lambda m: None)
        bl = st.get("launch")
        f = harvest_sim.Field(best, tiles, SAVE)
        fh = harvest_sim.first_hits(f, crew1, bl, None, 1)
        say(bl is not None and fh and fh[0].startswith("kHauntedHouse#"),
            f"search with --first-hit kHauntedHouse ({iters} moves) ends on a launch whose first bounce is {fh}")
        row = {"ok": True, "unlock_open": 0, "trapped": 0, "sites_unreached": 0, "sites_short": 0, "n_dead": 0}
        missing = sorted(set(PICK_KEYS) - set(row) - {"layout", "launch", "check", "label"})
        say(not missing, f"the pick_final fixture row carries every field pick_final reads (missing: {missing})")
        rows = [{**row, "layout": L, "launch": launch, "check": 1e9, "label": "earlier: the save (hits the Gold Mine)"},
                {**row, "layout": best, "launch": bl, "check": 0.0, "label": "searched (hits the Haunted House)"}]
        pick, _ = pick_final(rows, tiles=tiles, log=lambda m: None)
        say(pick["launch"] is bl, "--first-hit with --known: an earlier plan whose launch misses the target is not "
                                  f"picked, however high its check ({pick['label']})")
        try:
            best_launch(L, tiles, launch, step_tiles=1.0, step_deg=10.0, runs=1, log=lambda m: None)
            refused = False
        except SystemExit:
            refused = True
        say(refused, "best_launch with --first-hit kHauntedHouse refuses the saved layout (no launch reaches the "
                     "Haunted House there: it sits behind other buildings)")
        bl2, bv, _ = best_launch(best, tiles, launch, step_tiles=1.0, step_deg=10.0, runs=1, log=lambda m: None)
        fh2 = harvest_sim.first_hits(harvest_sim.Field(best, tiles, SAVE), crew1, bl2, None, 1)
        say(fh2 and fh2[0].startswith("kHauntedHouse#") and bv > -math.inf,
            f"best_launch with --first-hit kHauntedHouse on the searched layout picks a launch that first hits {fh2}")
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


def _shuffle_some(L, tiles, rnd, moves=30):
    """L with up to `moves` random valid relocations (for tests)."""
    out = [b.copy() for b in L]
    occ = {c: b.id for b in out for c in b.cells()}
    tl = sorted(tiles)
    for _ in range(moves * 20):
        if moves <= 0:
            break
        b = rnd.choice(out)
        x, y = rnd.choice(tl)
        rot = rnd.choice(distinct_rots(b.type))
        old = b.pos()
        b.x, b.y, b.rot = x, y, rot
        cs = b.cells()
        if all(c in tiles and occ.get(c, b.id) == b.id for c in cs):
            for c in [c for c, v in occ.items() if v == b.id]:
                del occ[c]
            for c in cs:
                occ[c] = b.id
            moves -= 1
        else:
            b.x, b.y, b.rot = old
    return out


def selftest_fast(moves=3000, iters=1500):
    """FastScore against total_score after each of `moves` seeded random valid moves (relocations and swaps of
    built, reserved and planned buildings, accepted and undone), on the save with and without scaffolds and with
    planned buildings; then search() against _search_reference() for `iters` trial moves."""
    ok = True
    launch = launch_params()
    sc_ids = ",".join(str(b["id"]) for b in SAVE["buildings"][:3])  # any three buildings as scaffolds
    conf = dict(CONF["opts"])
    cases = [("save", "", 0, ()), ("3 scaffolds (build first, 8 points) + planned forest/lumberyard", sc_ids, 0,
                                   ("kForest", "kIdleLumberyard", "kWheatField")),
             ("lookahead 3: inactive auras valued", "", 3, ()),
             ("planned Gold Mine (staffed) + 2 boulders, --wheat-touch 25", "", 0,
              ("kGoldMine", "kBoulder", "kBoulder")),
             ("rules of 3 Dec on (fortress hub, walls that earn, compact) + 3 scaffolds", sc_ids, 0, ())]
    for cfg, scaff, look, plan in cases:
        rules = RULE_DEFAULTS if "rules of 3 Dec" in cfg else dict.fromkeys(RULE_KEYS, 0.0)
        configure(lookahead_levels=look, harvest_runs=2, staff={}, wheat_touch=25.0 if "wheat-touch" in cfg else 0.0,
                  site_min_bp=8 if "build first" in cfg else 0, **rules)
        args = argparse.Namespace(scaffold=scaff, start_from="", extra_chunk=[], no_reserve=False, plan=",".join(plan))
        base, L, tiles, late = build_start(args)  # planned buildings first, as main() places them
        if plan and len(late) == len(plan):
            print(f"FAIL {cfg}: no room for any planned building {late}")
            ok = False
        elif late:
            print(f"note {cfg}: no room at the start for {late} (the town is full); the rest is tested")
        if "kGoldMine" in plan:
            mine = [b for b in L if b.type == "kGoldMine" and b.planned]
            idle = [c["type"] for c in SAVE["chars"] if available_char(SAVE, c) and c.get("state") == "kIdle"]
            if mine and idle:
                configure(staff={mine[0].id: idle[-1]})
            r2 = total_score(L, tiles, base, launch)[2]
            ok_m = bool(mine) and r2 is not None and "harvest" in r2["metrics"]
            print(("OK   " if ok_m else "FAIL ") + f"planned Gold Mine is simulated in stage 2 "
                  f"(harvest with plan: {r2['metrics'].get('harvest') if r2 else None})")
            ok &= ok_m
        fs = FastScore(L, tiles, base, launch)
        if not fs.supported:
            print(f"FAIL FastScore does not support the {cfg} layout")
            ok = False
            continue
        rnd = random.Random(7)
        tl = sorted(tiles)
        bad = checked = 0
        while checked < moves:
            a = rnd.choice(L)
            if rnd.random() < 0.6:
                grp = [(a, rnd.choice(tl) + (rnd.randrange(4),))]
            else:
                b = rnd.choice(L)
                grp = [(a, b.pos()), (b, a.pos())] if b is not a else [(a, a.pos())]
            old = [(b, b.pos()) for b, _ in grp]
            for b, p in grp:
                b.x, b.y, b.rot = p
            if validate(L, tiles):
                for b, p in old:
                    b.x, b.y, b.rot = p
                continue
            fs.update([L.index(b) for b, _ in grp])
            bad += fs.total() != total_score(L, tiles, base, launch)[0]
            checked += 1
            if rnd.random() < 0.3:  # undo, as a rejected search step does
                for b, p in old:
                    b.x, b.y, b.rot = p
                fs.update([L.index(b) for b, _ in grp])
                bad += fs.total() != total_score(L, tiles, base, launch)[0]
        print(("OK   " if not bad else f"FAIL {bad} mismatches: ") +
              f"incremental score == total_score after each of {moves} random valid moves ({cfg})")
        ok &= not bad
        quiet = lambda m: None  # noqa: E731
        st1, st2 = {}, {}
        r1 = search(L, tiles, base, launch, seed=3, log=quiet, iters=iters, stats=st1)
        r2 = search(L, tiles, base, launch, seed=3, log=quiet, iters=iters, stats=st2, full=True)
        same = r1[1] == r2[1] and [b.pos() for b in r1[0]] == [b.pos() for b in r2[0]]
        print(("OK   " if same else "FAIL ") + f"fast search == reference search over {iters} moves ({cfg}): "
              f"score {r1[1]:.1f}, {st2['seconds'] / max(st1['seconds'], 1e-9):.0f}x faster")
        ok &= same
        try:  # the search result moves most buildings of a packed town: it must still sequence and replay
            steps = sequence(base, r1[0], tiles)
            seq_ok = replay_check(base, steps, r1[0], tiles)
            note = f"{len(moved(r1[0], base))} moved, {len(steps)} steps"
        except (RuntimeError, AssertionError) as e:
            seq_ok, note = False, str(e)[:120]
        print(("OK   " if seq_ok else "FAIL ") + f"move sequence replays ({cfg}): {note}")
        ok &= seq_ok
    CONF["opts"] = conf
    _CACHE.clear()
    return ok


# ---------------------------------------------------------------- CLI


def build_start(args):
    """(base town, start layout = base + planned buildings (--plan, placed first) + reserved house blueprints, tiles,
    planned types that found no room yet)."""
    scaff = {int(x) for x in args.scaffold.split(",") if x} if args.scaffold else set()
    base = town_from_save(scaff)
    if args.start_from:  # plan on top of an earlier proposal: its final positions become the starting town
        fin = {f["id"]: f for f in json.load(open(args.start_from))["final"] if not f["planned"]}
        for b in base:
            if b.id in fin:
                b.x, b.y, b.rot = fin[b.id]["pos"]
    tiles = owned_tiles([tuple(int(v) for v in c.split(",")) for c in args.extra_chunk])
    L = [b.copy() for b in base]
    plan = [t for t in (args.plan.split(",") if args.plan else []) if t]
    for t in plan:
        if t not in B:
            raise SystemExit(f"unknown building type {t}")
    late = []
    for k, t in enumerate(plan):  # planned buildings first: they are what the run is for
        b = place_free(L, tiles, t, 2000 + k)
        if b is None:
            late.append(t)
        else:
            L.append(b)
    nid = 1000
    if not args.no_reserve:
        built = {b.type for b in base}
        for bp in SAVE["blueprints"]:
            t = bp["type"]
            if bp.get("has") and t in B and t not in built and B[t]["cat"] == "kHousing" and footprint(t, 0)[0]:
                b = place_free(L, tiles, t, nid)
                nid += 1
                if b is None:
                    print(f"note: no free room to reserve {B[t]['name']}")
                else:
                    L.append(b)
    return base, L, tiles, late


LABELS = [("wheat_h", "Wheat per hour (idle harvesters + harvests, tools/economy.py)"),
          ("wood_h", "Wood per hour"),
          ("stone_h", "Stone per hour"),
          ("gold_h", "Gold per hour from the town"),
          ("xp_h", "Bonus XP per hour from active XP auras"),
          ("bp_h", "Build points per hour on scaffolds the workers reach"),
          ("harvest", "Per simulated harvest (tools/harvest_sim.py): units collected, gold, build points"),
          ("launch_used", "Launch used: x (world), aim"),
          ("ws_cover", "Resource tiles reached by a workstation (Farm, Lumberyard, ...)"),
          ("ws_cover_by_res", "... by resource"),
          ("aura_house", "Houses in range of the house-XP aura (Veteran's Hut)"),
          ("n_houses", "... out of (other houses, incl. reserved)"),
          ("regrow_cover", "Harvested tiles under a regrowth booster (Villa)"),
          ("house_cover", "Tiles reached by harvesting houses (Cozy Home, Single Family Home)"),
          ("house_extra", "... of which no workstation reaches (extra yield)"),
          ("first_hit", "First building hit at the save's launch x and aim"),
          ("launch_x", "Launch x (world) closest to the save's that hits the launch-lane house first"),
          ("scaffold_exposed", "Scaffolds with a side on the harvest area"),
          ("n_scaffolds", "... out of"),
          ("wall_exposed", "Bouncing resource tiles with a side on the harvest area"),
          ("n_walls", "... out of"),
          ("empty_in_field", "Empty tiles inside the harvest area"),
          ("dead_tiles", "Resource tiles breaking the rule (out of their harvester's range, or not drained and "
                         "bounced below the threshold)"),
          ("field_cells", "Harvest-area cells (wheat + empty, reachable from row 0)")]


def launch_exact(launch):
    """The launch at full precision for the helper: player x and aim in world units and degrees."""
    x, (ax, ay) = launch[0], launch[1]
    return {"x_world": x, "aim": [ax, ay], "angle_deg": fdlibm.degrees(fdlibm.atan2(ay, ax)),
            "player_y_world": (min(y for _, y in owned_tiles()) - 1) * TILE + 0.28125,
            "order": launch_info(launch)["order"]}


def launch_info(launch):
    """The launch as the player sets it in the game: player x (world and tile column), aim angle and the E order."""
    x, (ax, ay) = launch[0], launch[1]
    return {"x_world": round(x, 3), "x_tile": round(x / TILE, 2), "aim": [round(ax, 4), round(ay, 4)],
            "angle_deg": round(fdlibm.degrees(fdlibm.atan2(ay, ax)), 1),
            "order": list(crew_order(launch) or (SAVE or {}).get("char_worker_order") or [])}


# Director, 3 Dec (sim-trace): over five memory-traced harvests the game's gold had z-scores -2.88, +0.89, -0.67, +0.34,
# +4.37 against 64-seed simulated ensembles; the simulator's p10-p90 band covered 2 of 5 (stone, wood and wheat match).
# Until the bit-exact f32 work closes it, every gold forecast shown uses a band GOLD_SPREAD_FACTOR x the ensemble's sd
# around its median (normal p10 / p90, never below 0), labelled "calibrated". The same number and band:
# engine-rs/engine/src/calib.rs (for the website and Buy next; selftest_gold_band checks both agree).
GOLD_SPREAD_FACTOR = 2.7
Z90 = 1.2815515655446004  # the standard normal's 90 % quantile


def gold_band(runs):
    """The calibrated gold band of per-run gold: {median, p10, p90, mean, sd, sim_p10, sim_p90, calibrated}."""
    v = sorted(runs)
    n = max(1, len(v))
    mean = sum(v) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in v) / n)
    med = harvest_sim.quantile(v, 0.5)
    w = Z90 * GOLD_SPREAD_FACTOR * sd
    return {"median": med, "p10": max(0.0, med - w), "p90": med + w, "mean": mean, "sd": sd,
            "sim_p10": harvest_sim.quantile(v, 0.1), "sim_p90": harvest_sim.quantile(v, 0.9),
            "calibrated": f"x{GOLD_SPREAD_FACTOR:g} sd (sim-trace, 5 traced harvests)"}


def fmt_range(q, nd=0):
    """harvest_sim.fmt_range, with "calibrated" after a calibrated band (gold_band)."""
    return harvest_sim.fmt_range(q, nd) + (" calibrated" if q.get("calibrated") else "")


def forecast_spec(mode=None):
    """The launch spread of a forecast (harvest_check: the plan summary, layout_now's per-harvest lines): scripted aim
    (a launch the helper writes into the save) at the measured spread engine-rs scores with (rust_scripted_spread:
    x exact, +-0.05 degrees; sim-trace's 8 memory-traced harvests of 3 Dec measured x ~1e-5 and the angle ~0.01
    degree off), on either engine and in any process, so a Python fallback or layout_now's own process does not
    forecast at frozen harvest_sim's +-0.3 degrees; human aim keeps its wide spread (aim_spec_of)."""
    mode = mode or aim_mode()
    if mode == "scripted":
        sp = rust_scripted_spread()
        if sp is not None:
            return sp
        if not _SPREAD_NOTED:
            _SPREAD_NOTED.append(1)
            print("note: engine-rs/engine/src/harvest.rs not found: the forecast takes harvest_sim's scripted spread "
                  f"({harvest_sim.AIM_MODES['scripted']}), not the measured one", flush=True)
    return aim_spec_of(mode)


_SPREAD_NOTED = []  # forecast_spec said once that the measured spread is not available


def harvest_check(L, tiles, launch, build_all=False, runs=64, seed=7, mode=None, stock=None):
    """An independent look at one stage's harvest: `runs` simulated harvests with another seed than the search
    used (launch jitter, tile stock, Gold Mine rolls, frame times), so a layout the search tuned to its own runs is
    judged fairly. stock: the tiles' stock at launch {index: units} (harvest_sim.project_stock; default
    CONF opts 'launch_stock', else sampled per run from the idle model). Returns {collected, bp, gold (means),
    ranges: {wheat, wood, stone, gold, bp, completed: {median, p10, p90, mean}} (gold: the calibrated band, gold_band), hit: {building label: share of
    runs it was bounced on (wheat: touched)}, unreached wheat fields, per-building mean bounces}."""
    if stock is None:
        stock = CONF["opts"].get("launch_stock")
    bmask = sum(1 << i for i, b in enumerate(L) if build_all or not b.planned)
    field = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
    crew = stage_crew(L, bmask, launch)
    ce, sm = harvest_sim.town_bonuses(L, bmask)
    model_ = harvest_sim.stock_model(L, tiles, bmask if build_all else None)
    launches = harvest_sim.aim_launches((launch[0], launch[1]), runs, forecast_spec(mode), seed, False)
    P = harvest_sim.pack(field, crew, None, ce, sm)
    base_held = list(P.held)
    n = field.n
    hit = [0] * n
    acc = {"collected": {}, "bp": 0.0, "gold": 0.0, "bounces": [0.0] * n, "took": [0.0] * n}
    per_run = []
    jobs = []
    for k, (lx, (ax, ay)) in enumerate(launches):
        st = harvest_sim.sample_stock(model_, random.Random(seed * 1000 + k + 1))
        if stock:
            st.update({i: u for i, u in stock.items() if i < n})
        jobs.append((lx, ax, ay, seed * 1000 + k, harvest_sim.held_of(st, base_held)))
    for r, _ in harvest_sim.run_many(P, jobs):
        per_run.append(harvest_sim.run_metrics(field, P, r))
        for i in range(n):
            hit[i] += r[0][i] > 0
            acc["bounces"][i] += r[0][i] / runs
            if r[1][i]:
                acc["took"][i] += r[1][i] / runs
                rr = RES_KEY.get(field.res[i], field.res[i])
                acc["collected"][rr] = acc["collected"].get(rr, 0.0) + r[1][i] / runs
        acc["bp"] += sum(r[2]) / runs
        acc["gold"] += r[3] / runs
    lab = {i: f"{b.name}#{b.id}" for i, b in enumerate(L)}
    acc["hit"] = {lab[i]: round(hit[i] / runs, 2) for i in range(n) if field.kind[i] is not None and
                  (field.res[i] or field.bp_state[i] or field.effect[i])}
    acc["unreached_wheat"] = [lab[i] for i in field.wheat if hit[i] == 0]
    acc["planned"] = [f"{lab[i]}: {acc['bounces'][i]:.1f} bounces, "
                      + (f"{acc['gold']:.1f} gold" if b.type == "kGoldMine" else
                         f"{acc['took'][i]:.2f} {RES_KEY.get(field.res[i], field.res[i])} taken" if field.res[i] else "no yield")
                      for i, b in enumerate(L) if b.planned and (bmask >> i & 1)]
    acc["runs"] = runs
    acc["ranges"] = {key: {"median": harvest_sim.quantile([m[key] for m in per_run], 0.5),
                           "p10": harvest_sim.quantile([m[key] for m in per_run], 0.1),
                           "p90": harvest_sim.quantile([m[key] for m in per_run], 0.9),
                           "mean": sum(m[key] for m in per_run) / runs}
                     for key in ("wheat", "wood", "stone", "bp", "completed")}
    acc["ranges"]["gold"] = gold_band([m["gold"] for m in per_run])  # calibrated (GOLD_SPREAD_FACTOR)
    acc["stock"] = "at launch (projected from the save)" if stock else "sampled from the idle model"
    return acc


def fmt_ranges(h, keys=("wheat", "wood", "stone", "gold", "bp", "completed")):
    """'median [10-90 %]' per key of a harvest_check, joined with ' / '."""
    return " / ".join(fmt_range(h["ranges"][k]) for k in keys)


def _stage_sim(L, tiles, build_all):
    """(field, crew factory, clock extra, speed mult, stock model, bmask) for one stage of L."""
    bmask = sum(1 << i for i, b in enumerate(L) if build_all or not b.planned)
    field = harvest_sim.Field(L, tiles, SAVE, stage_mask=bmask, opts={"staff": CONF["opts"].get("staff")})
    ce, sm = harvest_sim.town_bonuses(L, bmask)
    return field, ce, sm, harvest_sim.stock_model(L, tiles, bmask if build_all else None), bmask


def harvest_value(L, tiles, launch, launches, build_all=False):
    """Gold equivalents of one harvest (units x values + build points + gold), mean over the given launches."""
    V = values()[0]
    field, ce, sm, model_, bmask = _stage_sim(L, tiles, build_all)
    r = harvest_sim.ensemble_stock(field, stage_crew(L, bmask, launch), (launch[0], launch[1]), model_,
                                   runs=len(launches), clock_extra=ce, speed_mult=sm, launches=launches, seed=5)
    return sum(V.get(k, 0.0) * u for k, u in r["collected"].items()) + V["bp"] * r["bp"] + r["gold"]


def turned(launch, deg):
    a = fdlibm.atan2(launch[1][1], launch[1][0]) + fdlibm.radians(deg)
    return (launch[0], (fdlibm.cos(a), fdlibm.sin(a))) + tuple(launch[2:])


def aim_sensitivity(L, tiles, launch, build_all=False, runs=24):
    """Value of one harvest (gold equivalents) when the aim is off by a fixed angle (scripted precision around it),
    and under a uniform human spread of +-w degrees (x +-half a tile)."""
    off = [(d, harvest_value(L, tiles, launch, aim_set(turned(launch, d), runs, "scripted", seed=3), build_all))
           for d in (-8, -6, -4, -2, 0, 2, 4, 6, 8)]
    spread = [(w, harvest_value(L, tiles, launch, harvest_sim.aim_launches(
        (launch[0], launch[1]), runs, {"deg": w, "x": 0.5 * TILE, "dist": "uniform"}, seed=3), build_all))
        for w in (2, 4, 6, 8)]
    return off, spread


def _bbox(b):
    cs = b.cells()
    return min(c[0] for c in cs), min(c[1] for c in cs), max(c[0] for c in cs), max(c[1] for c in cs)


def aim_landmark(L, tiles, launch, build_all=False):
    """Where to stand and what the game's aim preview line must touch, in buildings the player can see, plus the angle
    window that hits the same face first. Returns (text, data)."""
    field, ce, sm, model_, bmask = _stage_sim(L, tiles, build_all)
    crew = stage_crew(L, bmask, launch)
    P = harvest_sim.pack(field, crew[:1], None)
    alive0 = [1 if (P.kind[i] in (1, 2)) and (P.res[i] == 0 or P.held[i] > 0) else 0 for i in range(P.n)]
    x, y = launch[0], P.player_y

    def first(aim_deg):
        a = fdlibm.radians(aim_deg)
        h = harvest_sim.raycast_pack(P, list(alive0), x, y, fdlibm.cos(a), fdlibm.sin(a), 1e9)
        if h is None:
            return None
        th, nx, ny, sh = h
        face = "bottom" if ny < -0.5 else "top" if ny > 0.5 else "left" if nx < 0 else "right"
        return sh, face, x + fdlibm.cos(a) * th, y + fdlibm.sin(a) * th
    ang = fdlibm.degrees(fdlibm.atan2(launch[1][1], launch[1][0]))
    f0 = first(ang)
    y0 = min(yy for _, yy in tiles)
    col = x / TILE
    under = [b for i, b in enumerate(L) if bmask >> i & 1 and (math.floor(col + 0.5), y0) in b.cells()]
    if under:
        bx0, _, bx1, _ = _bbox(under[0])
        stand = (f"under {under[0].name} #{under[0].id}, {(col - (bx0 - 0.5)) / (bx1 - bx0 + 1):.0%} of the way from its "
                 f"left edge to its right edge")
    else:
        stand = "under an empty bottom-row tile"
    lo = hi = 0.0
    if f0:
        key = f0[:2]
        while lo > -15 and (r := first(ang + lo - 0.1)) and r[:2] == key:
            lo -= 0.1
        while hi < 15 and (r := first(ang + hi + 0.1)) and r[:2] == key:
            hi += 0.1
        sh, face, hx, hy = f0
        if sh >= 0:
            b = L[sh]
            bx0, by0, bx1, by1 = _bbox(b)
            if face in ("bottom", "top"):
                frac, end = (hx / TILE - (bx0 - 0.5)) / (bx1 - bx0 + 1), "left"
            else:
                frac, end = (hy / TILE - (by0 - 0.5)) / (by1 - by0 + 1), "bottom"
            target = f"{b.name} #{b.id} on its {face} face, {frac:.0%} of the way from its {end} end"
        else:
            target = "the town wall" if sh != harvest_sim.BOTTOM else "the bottom edge"
    else:
        target = "nothing"
    names = {f"{b.type}#{b.id}": f"{b.name} #{b.id}" for b in L}
    nxt = [names.get(h, "the " + h if h in ("wall", "bottom") else h)
           for h in harvest_sim.first_hits(field, crew, (launch[0], launch[1]), count=3)]
    wlo = "more than 15 degrees" if lo <= -15 else f"{-lo:.1f} degrees"
    whi = "more than 15 degrees" if hi >= 15 else f"{hi:.1f} degrees"
    far = aim_far_point(L, tiles, launch, bmask, y, f0[2:] if f0 else None)
    text = (f"Stand at x {x:.2f} world units (tile column {col:.2f}), {stand}. Aim {ang:.1f} degrees (0 = right, "
            f"90 = straight up): the aim preview line first touches {target}. The first worker then hits "
            f"{', then '.join(nxt[1:]) or 'nothing more'}. The aim can be off by {wlo} clockwise and {whi} "
            f"anticlockwise and still first touch that same face.")
    if far:
        text += (f" Put the cursor far along the line, at tile ({far['tile'][0]:.1f}, {far['tile'][1]:.1f}), "
                 f"{far['landmark']}: {far['dist_tiles']:.1f} tiles from the player, where a 10-pixel cursor slip "
                 f"turns the aim {far['deg_per_10px']:.2f} degrees"
                 + (f" (at the first-hit point {far['first_deg_per_10px']:.2f} degrees)."
                    if far["first_deg_per_10px"] is not None else "."))
    return text, {"stand": stand, "target": target, "angle_deg": ang, "window_deg": [round(lo, 1), round(hi, 1)],
                  "then": nxt[1:], "far": far}


PX_PER_TILE = 78.0  # screen pixels per tile in the harvest view (2560 x 1509 game monitor; a 12:35 sketch from play,
#                     a 2 x 2 wheat field spans about 155 px). Change with --px-per-tile.


def _bld_label(b, cx, cy):
    """'on <name> #id', or '<d> tiles <side> (of) <name> #id', for the point at tile coordinates (cx, cy)."""
    if (math.floor(cx + 0.5), math.floor(cy + 0.5)) in set(b.cells()):
        return f"on {b.name} #{b.id}"
    bx0, by0, bx1, by1 = _bbox(b)
    dx = 0.0 if bx0 - 0.5 <= cx <= bx1 + 0.5 else (cx - bx1 - 0.5 if cx > bx1 else cx - bx0 + 0.5)
    dy = 0.0 if by0 - 0.5 <= cy <= by1 + 0.5 else (cy - by1 - 0.5 if cy > by1 else cy - by0 + 0.5)
    v = "above" if dy > 0 else "below" if dy < 0 else ""
    h = "right" if dx > 0 else "left" if dx < 0 else ""
    side = (v + " " + h).strip()
    return f"{math.hypot(dx, dy):.1f} tiles {side}{' of' if h else ''} {b.name} #{b.id}"


def aim_far_point(L, tiles, launch, bmask, player_y, first_pt=None, step=0.01):
    """Where to put the cursor (2 Dec): the game aims from the player towards the cursor, so a point far
    along the aim line turns a given cursor error into a smaller angle. The farthest point of the line (from the
    player) that lies on an owned tile before the line leaves the town's bounding box, with its world and tile
    coordinates, the building it is on or nearest to, and the angle a 1-tile and a 10-pixel cursor error (PX_PER_TILE)
    cause there and at the first-hit point. None when the line never crosses an owned tile."""
    x0, (ax, ay) = launch[0], launch[1]
    nrm = math.sqrt(ax * ax + ay * ay)
    dx, dy = ax / nrm, ay / nrm
    xs = [c[0] for c in tiles]
    ys = [c[1] for c in tiles]
    wx0, wx1 = (min(xs) - 0.5) * TILE, (max(xs) + 0.5) * TILE
    wy1 = (max(ys) + 0.5) * TILE
    best = None
    k = 0
    while True:
        t = k * step
        px, py = x0 + dx * t, player_y + dy * t
        if px < wx0 or px > wx1 or py > wy1 or (py < player_y - 1e-9):
            break
        if (math.floor(px / TILE + 0.5), math.floor(py / TILE + 0.5)) in tiles:
            best = (t, px, py)
        k += 1
    if best is None:
        return None
    t, px, py = best
    cx, cy = px / TILE, py / TILE
    built = [b for i, b in enumerate(L) if bmask >> i & 1]
    if built:
        def dist(b):
            return min(math.hypot(c[0] - cx, c[1] - cy) for c in b.cells())  # to the nearest cell centre
        lm = _bld_label(min(built, key=lambda b: (dist(b), b.id)), cx, cy)
    else:
        lm = "on an empty tile"
    ppt = CONF["opts"].get("px_per_tile") or PX_PER_TILE

    def deg(off, d):
        return fdlibm.degrees(fdlibm.atan2(off, d)) if d > 0 else 90.0
    d1 = math.hypot(first_pt[0] - x0, first_pt[1] - player_y) if first_pt else None
    return {"world": [round(px, 3), round(py, 3)], "tile": [round(cx, 2), round(cy, 2)], "landmark": lm,
            "dist_world": round(t, 3), "dist_tiles": round(t / TILE, 2),
            "deg_per_tile": round(deg(TILE, t), 3), "deg_per_10px": round(deg(10 * TILE / ppt, t), 3),
            "first_dist_tiles": round(d1 / TILE, 2) if d1 is not None else None,
            "first_deg_per_tile": round(deg(TILE, d1), 3) if d1 is not None else None,
            "first_deg_per_10px": round(deg(10 * TILE / ppt, d1), 3) if d1 is not None else None,
            "px_per_tile": ppt}


def aim_report(L, tiles, launch, build_all=False):
    """Markdown: the exact launch (for the helper), the landmark instruction (for a person) and the sensitivity."""
    text, data = aim_landmark(L, tiles, launch, build_all)
    off, spread = aim_sensitivity(L, tiles, launch, build_all)
    v0 = dict(off)[0]
    lines = ["", "## Aim", "",
             f"Exact launch (scripted, for the helper): x {launch[0]:.4f} world units, angle "
             f"{fdlibm.degrees(fdlibm.atan2(launch[1][1], launch[1][0])):.3f} degrees, aim vector "
             f"({launch[1][0]:.5f}, {launch[1][1]:.5f}), worker order {launch_info(launch)['order']}. The game keeps it "
             "for the next harvest (MetaSaveData.LastHarvestX / LastHarvestAim).", "",
             "By eye: " + text, ""] + ([
                 f"Cursor target: tile ({fp['tile'][0]:.1f}, {fp['tile'][1]:.1f}), world ({fp['world'][0]:.2f}, "
                 f"{fp['world'][1]:.2f}), {fp['landmark']}, {fp['dist_tiles']:.1f} tiles along the line. A cursor "
                 f"error of 1 tile turns the aim {fp['deg_per_tile']:.2f} degrees there and "
                 f"{fp['first_deg_per_tile']:.2f} at the first-hit point ({fp['first_dist_tiles']:.1f} tiles); 10 "
                 f"pixels (at {fp['px_per_tile']:g} px per tile): {fp['deg_per_10px']:.2f} against "
                 f"{fp['first_deg_per_10px']:.2f} degrees.", ""] if (fp := data.get("far")) and fp["first_dist_tiles"] is not None else []) + [
             "| aim off by (degrees) | " + " | ".join(f"{d:+d}" for d, _ in off) + " |",
             "|---|" + "---|" * len(off),
             "| value of one harvest (gold equivalents) | " + " | ".join(f"{v:.0f}" for _, v in off) + " |",
             "| share of the exact aim | " + " | ".join(f"{v / v0:.0%}" if v0 else "-" for _, v in off) + " |", "",
             "| human spread, uniform +- (degrees; x +- half a tile) | " + " | ".join(f"{w}" for w, _ in spread) + " |",
             "|---|" + "---|" * len(spread),
             "| mean value of one harvest | " + " | ".join(f"{v:.0f}" for _, v in spread) + " |"]
    return "\n".join(lines) + "\n", {"landmark": data, "text": text, "offset_value": off, "spread_value": spread}


def summary_md(base, best, tiles, launch, steps, launch_best=None, aim_md=""):
    launch_best = launch_best or launch
    s0, c, _ = total_score(base, tiles, base, launch)
    s1, p, p2 = total_score(best, tiles, base, launch_best)
    out = ["| objective | current | proposed |" + (" proposed + planned |" if p2 else ""),
           "|---|---|---|" + ("---|" if p2 else "")]
    for k, lab in LABELS:
        out.append(f"| {lab} | {c['metrics'].get(k, '')} | {p['metrics'].get(k, '')} |"
                   + (f" {p2['metrics'].get(k, '')} |" if p2 else ""))
    out.append(f"| Buildings moved | 0 | {len(moved(best, base))} |" + (" |" if p2 else ""))
    if sim_mode():
        for mode in ("human", "scripted"):
            hc = [harvest_check(base, tiles, launch, mode=mode), harvest_check(best, tiles, launch_best, mode=mode)]
            if p2:
                hc.append(harvest_check(best, tiles, launch_best, build_all=True, mode=mode))
            out.append(f"| Per harvest, 64 independent harvests, {mode} aim, median [10-90 %] (tile stock "
                       f"{hc[0]['stock']}): wheat / wood / stone / gold / build points / completions | "
                       + " | ".join(fmt_ranges(h) for h in hc) + " |")
            out.append(f"| Wheat fields never touched in those harvests ({mode} aim) | "
                       + " | ".join(", ".join(h["unreached_wheat"]) or "none" for h in hc) + " |")
        if p2:
            out.append("| Planned buildings, per harvest (64 runs) | | | " + "; ".join(hc[2]["planned"]) + " |")
        out.append(f"| Launch | {launch_info(launch)} | {launch_info(launch_best)} |" + (" |" if p2 else ""))
    out.append(f"| Score (gold equivalents per hour, tools/layout.py), {aim_mode()} aim: the one searched | {s0:.1f} | "
               f"{s1:.1f} |" + (" |" if p2 else ""))
    if sim_mode():
        for mode in ("human", "scripted"):
            with aim_as(mode):
                t0, t1 = total_score(base, tiles, base, launch)[0], total_score(best, tiles, base, launch_best)[0]
            lab = ("human aim (+-6 degrees, +-half a tile)" if mode == "human" else
                   "scripted aim (the helper aims exactly)")
            out.append(f"| Score with {lab} | {t0:.1f} | {t1:.1f} |" + (" |" if p2 else ""))
    if aim_md:
        out.append(aim_md)
    out += ["", "| step | id | name | from (x,y,rot) | to (x,y,rot) | R presses | note |", "|---|---|---|---|---|---|---|"]
    for st in steps:
        out.append(f"| {st['step']} | {st['id']} | {st['name']} | {tuple(st['from'])} | {tuple(st['to'])} | "
                   f"{st['r_presses']} | {'parking (moves again later)' if st['parking'] else ''} |")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- earlier plans, final pick, harvest cadence

KNOWN_AUTO = ("data/now/*/plan*.json", "data/layout-moves*.json")


def scrambled(start, tiles, seed, tries=50):
    """A random valid layout of start's buildings (each at a random free spot and rotation, in random order), for a
    search that starts fresh away from both the save and the earlier plans; None if the town is too packed."""
    rnd = random.Random(seed)
    tl = sorted(tiles)
    for _ in range(tries):
        new = [b.copy() for b in start]
        occ = set()
        ok = True
        for b in rnd.sample(new, len(new)):
            for _ in range(400):
                b.x, b.y = rnd.choice(tl)
                b.rot = rnd.choice(distinct_rots(b.type))
                cs = b.cells()
                if all(c in tiles and c not in occ for c in cs):
                    occ.update(cs)
                    break
            else:
                ok = False
                break
        if ok and not validate(new, tiles):
            return new
    return None


def shuffled(start, tiles, seed, swaps=3000):
    """A random valid layout reached from start by `swaps` random tries to swap two buildings' places (each in any
    rotation that fits) or move one to a random free spot: for a town too packed for scrambled()."""
    rnd = random.Random(seed)
    L = [b.copy() for b in start]
    tl = sorted(tiles)
    occ = {c: b.id for b in L for c in b.cells()}
    for _ in range(swaps):
        a = rnd.choice(L)
        if rnd.random() < 0.3:
            x, y = rnd.choice(tl)
            old = (a.x, a.y, a.rot)
            for c in a.cells():
                del occ[c]
            a.x, a.y, a.rot = x, y, rnd.choice(distinct_rots(a.type))
            if not all(c in tiles and c not in occ for c in a.cells()):
                a.x, a.y, a.rot = old
            for c in a.cells():
                occ[c] = a.id
            continue
        b = rnd.choice(L)
        if a is b:
            continue
        pa, pb = (a.x, a.y, a.rot), (b.x, b.y, b.rot)
        for c in a.cells() + b.cells():
            del occ[c]
        a.x, a.y, a.rot = pb[0], pb[1], rnd.choice(distinct_rots(a.type))
        b.x, b.y, b.rot = pa[0], pa[1], rnd.choice(distinct_rots(b.type))
        ca, cb = a.cells(), b.cells()
        if not (all(c in tiles and c not in occ for c in ca) and all(c in tiles and c not in occ for c in cb)
                and not set(ca) & set(cb)):
            a.x, a.y, a.rot = pa
            b.x, b.y, b.rot = pb
        for c in a.cells():
            occ[c] = a.id
        for c in b.cells():
            occ[c] = b.id
    return L if not validate(L, tiles) else None


START_ROTATION = ("pack", "plan", "pack", "random", "save", "pack")  # mixed_starts' kinds, seed k -> [k % 6]


def mixed_starts(seeds, known, start, tiles, launch, base=None, log=print):
    """{seed: (start layout, launch, origin)}: the searches mix their starting points so a far-away layout can still
    win (2 Dec). Seed k takes START_ROTATION[k % 6]: "pack" a harvester-pack start (pack_start, variant 0,
    1, ... for its 1st, 2nd, ... pack seed: the resource tiles packed round their harvesters, on an Iron Fortress
    cluster with every build site in its range when the Fortress's ability is active and the town has build sites,
    or on the save; 3 Dec: a layout must pass for a real town), "plan" an earlier plan that beats the save
    (the best first, then the next best, ...), "random" a random layout (scrambled), "save" the save. So every seed
    set starts with a pack start. A pack variant that cannot be built falls back to the next ones, then to an Iron
    Fortress cluster, then to the save; with no earlier plan better than the save, "plan" starts from the save."""
    cur = full_launch(launch)
    save_check = next((r["check"] for r in known if r["path"] == "current (save)"), -math.inf)
    plans = [r for r in known if not r["path"].startswith("current (save)") and r["check"] > save_check]
    out = {}
    forts = {}
    fort_ok = base is not None and fortress_of(start) is not None and any(needs_bp(b) and not b.planned
                                                                          for b in start)
    np_ = nplan = 0
    tried = set()
    for k, sd in enumerate(seeds):
        kind = START_ROTATION[k % len(START_ROTATION)]
        if kind == "pack":
            r = None
            while r is None and np_ < 2 * len(PACK_RECIPES):
                v = np_ % len(PACK_RECIPES)
                np_ += 1
                if v in tried or (PACK_RECIPES[v][0] != "save" and not fort_ok):
                    continue
                tried.add(v)
                r = pack_start(start, tiles, base, launch, variant=v, forts=forts, log=log)
            if r is None and fort_ok:
                v = len(forts) % 2
                if v not in forts:
                    forts[v] = fortress_start(start, tiles, base, launch, variant=v, log=log)
                r = forts[v]
            out[sd] = r if r is not None else (start, cur, "the save")
        elif kind == "plan" and plans:
            r = plans[nplan % len(plans)]
            nplan += 1
            out[sd] = (r["layout"], r["launch"], f"earlier plan {r['path']}")
        elif kind == "random":
            L = scrambled(start, tiles, 7919 * sd, tries=10)
            what = "random layout"
            if L is None:
                L, what = shuffled(start, tiles, 7919 * sd), "random layout (3000 random swaps of the save)"
            out[sd] = (L, cur, what) if L else (start, cur, "the save (no room for a random layout)")
        else:
            out[sd] = (start, cur, "the save")
    return out


# Start kinds (Director, 4 Dec): every search records per kind of start its best and which kind won, and adds one line to a
# tally kept across searches and benchmark towns (tools/start_tally.py reads it and names the kinds that never win).
START_TALLY = os.environ.get("BXP_START_TALLY") or os.path.expanduser("~/.local/state/bxp/start-kinds.jsonl")
START_KINDS = (("funnel", "funnel"), ("top block", "top block"), ("zoned", "zoned"), ("polished", "polish"), ("district", "district"),
               ("Iron Fortress", "fortress"), ("harvester-pack", "pack"), ("pack", "pack"), ("earlier plan", "earlier plan"),
               ("random", "fresh (random)"), ("strategy", "strategy"), ("the save", "current layout"))


def start_kind(origin):
    """The kind of a seed's start, from its origin text (mixed_starts, main's extra seeds, engine-rs's strategy starts)."""
    o = origin or ""
    for key, kind in START_KINDS:
        if key in o:
            return kind
    return "other"


INCOME = {}  # income_report's result, kept in the plan
MINE_CAP = 100  # a Gold Mine pays for its first 100 hits a harvest


def income_report(pick, rows, log=print):
    """The pick's and the current layout's income from the one exact run (bxp rescore "one"): production per hour (gold,
    stone, wood, wheat) and each Gold Mine's paying hits (capped at MINE_CAP) and hits. Returns {label: {...}} for the plan."""
    out = {}
    cur = next((r for r in rows if r.get("label", "").startswith("earlier: current (save)")), None)
    for name, r in (("current", cur), ("pick", pick)):
        d = (r or {}).get("one_detail") or {}
        m, bn = d.get("metrics") or {}, d.get("bounces")
        if not m:
            continue
        mines = []
        if bn:
            for b, n in zip(r["layout"], bn):
                if b.type == "kGoldMine" and not b.planned:
                    mines.append((b.id, min(n, MINE_CAP), n))
        e = {k: m.get(k) for k in ("v_production", "gold_h", "stone_h", "wood_h", "wheat_h", "bp_h", "v_bp", "xp_h", "v_xp", "value")}
        e["mines"] = [{"id": i, "paying": p, "hits": h} for i, p, h in mines]
        out[name] = e
        log(f"income ({name}, the one exact run): production {e['v_production'] or 0:,.0f}/h (gold {e['gold_h'] or 0:,.0f}, stone "
            f"{e['stone_h'] or 0:,.0f}, wood {e['wood_h'] or 0:,.0f}, wheat {e['wheat_h'] or 0:,.0f}, build points {e['bp_h'] or 0:,.1f} "
            f"(worth {e['v_bp'] or 0:,.0f}), XP {e['xp_h'] or 0:,.1f} (worth {e['v_xp'] or 0:,.0f}) per hour; total {e['value'] or 0:,.0f}); Gold Mines' paying "
            f"hits (cap {MINE_CAP}): " + (", ".join(f"#{i} {p:g}" + (f" ({h:g} hits)" if h > p else "") for i, p, h in mines)
                                         + f" = {sum(p for _, p, _ in mines):g} of {MINE_CAP * len(mines)}" if mines else "none"))
    return out


def start_kind_report(rows, pick, town=None, log=print):
    """Per start kind: its best row by the final pick's rank, how close it came to the pick, and the winner's kind. Prints a
    table and appends one line to START_TALLY. Returns {kind: best value}."""
    best = {}
    for r in rows:
        k = r.get("start_kind")
        if k is None or not r.get("ok", True):
            continue
        v = _pick_rank(r)
        v = (v[0], r["one_run"]) if v[0] == 1 and r.get("one_run") is not None and ONE_RUN["written"] else v[:2]
        if k not in best or v > best[k]:
            best[k] = v
    win = pick.get("start_kind") if pick else None
    ptop = _pick_rank(pick)[:2] if pick else None
    if ptop and ptop[0] == 1 and pick.get("one_run") is not None and ONE_RUN["written"]:
        ptop = (1, pick["one_run"])
    # values on the pick's own measure only (a row the one-run scoring did not reach is ranked by its check: no gap)
    best = {k: v[1] for k, v in best.items() if ptop is None or v[0] == ptop[0]}
    top = ptop[1] if ptop else None
    log("start kinds (best candidate of each kind by the final pick's measure; * the pick's):")
    for k, v in sorted(best.items(), key=lambda kv: -kv[1]):
        gap = "" if top is None else f", {v - top:+,.1f} against the pick"
        log(f"  {'*' if k == win else ' '} {k}: {v:,.1f}{gap}")
    try:
        os.makedirs(os.path.dirname(START_TALLY), exist_ok=True)
        with open(START_TALLY, "a") as fh:
            fh.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "town": town or (paths.rel(SAVE_PATH, ROOT) if SAVE_PATH else None),
                                 "measure": "one_run" if ONE_RUN["on"] and ONE_RUN.get("written", True) else
                                 "launched" if ONE_RUN["on"] else "check",
                                 "winner": win, "pick": top, "kinds": best}) + "\n")
    except OSError as e:
        log(f"note: start-kind tally not written ({e})")
    return best


def plan_layout(start, plan, tiles):
    """The layout of an earlier plan (layout-moves.json / plan.json) on this town: start (base + planned buildings)
    with the plan's final positions. (layout, None) when the plan's built buildings are exactly this save's (same ids
    and types) and it fits the owned tiles; planned buildings the plan does not place keep their spot or are placed
    again where free. Else (None, reason)."""
    fin = {f["id"]: f for f in plan.get("final") or []}
    have = {(b.id, b.type) for b in start if not b.planned}
    want = {(f["id"], f["type"]) for f in fin.values() if not f.get("planned")}
    if have != want:
        miss, extra = len(have - want), len(want - have)
        return None, f"other buildings ({miss} of this town's not in it, {extra} of its not in this town)"
    L = []
    loose = []
    for b in start:
        f = fin.get(b.id)
        c = b.copy()
        if f and f["type"] == b.type:
            c.x, c.y, c.rot = f["pos"]
            L.append(c)
        else:
            loose.append(c)
    occ = {cell for b in L for cell in b.cells()}
    for c in loose:  # planned buildings this plan does not know: keep their spot if free, else the first free one
        if all(cell in tiles and cell not in occ for cell in c.cells()):
            L.append(c)
        else:
            p = place_free(L, tiles, c.type, c.id)
            if p is None:
                return None, f"no room for planned {c.name}"
            L.append(p)
        occ |= set(L[-1].cells())
    L.sort(key=lambda b: [x.id for x in start].index(b.id))
    probs = validate(L, tiles)
    if probs:
        return None, "does not fit: " + probs[0]
    return L, None


def plan_launch(plan, launch):
    """(x, aim, order) of an earlier plan: launch_exact, else its rounded launch, else the given one. The order keeps
    the plan's characters that are in this save's worker order, then the save's others."""
    le = plan.get("launch_exact") or plan.get("launch") or {}
    x, aim = le.get("x_world"), le.get("aim")
    if x is None or not aim:
        x, aim = launch[0], launch[1]
    save_order = list((SAVE or {}).get("char_worker_order") or [])
    order = [c for c in (le.get("order") or []) if c in save_order]
    order += [c for c in save_order if c not in order]
    a = fdlibm.atan2(float(aim[1]), float(aim[0]))
    if not fdlibm.radians(AIM_MIN_DEG) <= a <= fdlibm.radians(AIM_MAX_DEG):  # older plans could aim at 8-172 degrees
        a = min(max(a, fdlibm.radians(AIM_MIN_DEG)), fdlibm.radians(AIM_MAX_DEG))
        aim = (fdlibm.cos(a), fdlibm.sin(a))
    return (float(x), (float(aim[0]), float(aim[1])), tuple(order))


def known_paths(specs, exclude=()):
    """The plan files named by --known (globs; 'auto' = KNOWN_AUTO under the repo), newest first, minus `exclude`."""
    import glob
    out = []
    for sp in specs:
        pats = [os.path.join(ROOT, p) for p in KNOWN_AUTO] if sp == "auto" else [sp]
        for pat in pats:
            out += glob.glob(pat)
    ex = {os.path.abspath(p) for p in exclude if p}
    seen, res = set(), []
    for p in sorted(out, key=lambda q: -os.path.getmtime(q)):
        a = os.path.abspath(p)
        if a not in seen and a not in ex:
            seen.add(a)
            res.append(a)
    return res


def _known_row(L, ln, tiles, base):
    return total_score(L, tiles, base, ln)[0], assess(L, tiles, base, ln)


def _retune_row(start, tiles, base, cur):
    """start_retune's job: the current layout at its re-tuned launch, scored and assessed ({path, launch, score, ...}),
    None when the re-tune keeps the save's launch, or the reason there is no allowed launch (a string)."""
    bl = _retune_current(start, tiles, cur)
    if isinstance(bl, str) or _launch_json(bl) == _launch_json(cur):
        return None if not isinstance(bl, str) else bl
    sc, a_ = _known_row(start, bl, tiles, base)
    return {"path": "current (save), re-tuned launch", "launch": bl, "score": sc, **a_}


def start_retune(start, tiles, base, launch):
    """The current layout's re-tuned launch row (_retune_row) in a process of its own while the search runs (3 Dec,
    the game PC: the launch grid took most of the 23 s before the search). (pool, async result); finish_retune ends it."""
    import multiprocessing as mp
    pool = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else None).Pool(1, initializer=_worker_init)
    return pool, pool.apply_async(_retune_row, (start, tiles, base, full_launch(launch)))


def finish_retune(job, known, start, log=print, timeout=None):
    """Add start_retune's row to the earlier plans `known` (kept sorted as known_plans sorts them). With timeout, a
    re-tune not finished by then is left out (the save's own row is always a candidate; the searches tune the launch
    from the save's own too)."""
    import multiprocessing as mp
    pool, res = job
    try:
        r = res.get(timeout)
    except mp.TimeoutError:
        log(f"note: the current layout's re-tuned launch was not ready by the final pick ({timeout:.0f} s); left out")
        return
    finally:
        pool.terminate()
    if isinstance(r, str):
        log(f"note: the current layout's re-tuned launch: {r}")
    elif r is not None:
        known.append({**r, "layout": [b.copy() for b in start]})
        known.sort(key=lambda q: (not q["ok"], -q["check"]))
        log(f"  {'OK ' if r['ok'] else 'NO '} check {r['check']:8.1f}  score {r['score']:8.1f}  sites unreached "
            f"{r['sites_unreached']}, pocket runs {r['trapped']}, dead tiles {r['n_dead']}  {r['path']} (scored "
            f"during the search)")


def _retune_current(start, tiles, cur):
    """known_plans: the current layout's best launch (best_launch), or the reason there is none (a string)."""
    try:
        return full_launch(best_launch(start, tiles, cur, log=lambda m: None)[0])
    except (Exception, SystemExit) as e:
        return str(e) or type(e).__name__


def _map_rows(fn, args, jobs=None):
    """[fn(*a) for a in args] on `jobs` forked processes (default every core; the workers inherit the configured
    save and options), in this process when there is one row or one job. Each row is independent, so the results are
    the serial loop's (3 Dec: 21 earlier plans scored one after another took 35 s of a 120 s search on the game PC)."""
    jobs = jobs or os.cpu_count() or 1
    if jobs <= 1 or len(args) <= 1:
        return [fn(*a) for a in args]
    import multiprocessing as mp
    ctx = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else None)
    with ctx.Pool(min(jobs, len(args)), initializer=_worker_init) as pool:
        return pool.starmap(fn, args, chunksize=1)


def known_plans(start, tiles, base, launch, specs, exclude=(), log=print, jobs=None, retune=True):
    """Every earlier plan that still fits this town, scored on this save: [{path, layout, launch, score, check}],
    best check score first. The save's own layout and launch is one of them (path 'current (save)'); with retune, the
    current layout at its re-tuned launch too (else the caller adds it: start_retune / finish_retune)."""
    cur = full_launch(launch)
    rows = [{"path": "current (save)", "layout": [b.copy() for b in start], "launch": cur}]
    t0 = time.time()
    jobs = jobs or os.cpu_count() or 1
    pool = None
    if jobs > 1:
        import multiprocessing as mp
        pool = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else None).Pool(jobs, initializer=_worker_init)
    if not retune:
        retune = None
    elif sim_mode():  # director, 3 Dec: the current layout is always a candidate, with its own and a re-tuned launch
        # the re-tune (a launch grid) runs in the pool beside the rows' assessments, not before them
        retune = pool.apply_async(_retune_current, (start, tiles, cur)) if pool else _retune_current(start, tiles, cur)
    else:
        retune = None
    skipped = []
    try:
        for p in known_paths(specs, exclude):
            try:
                plan = json.load(open(p))
            except (OSError, ValueError) as e:
                skipped.append((p, f"unreadable ({e})"))
                continue
            L, why = plan_layout(start, plan, tiles)
            if L is None:
                skipped.append((p, why))
                continue
            rows.append({"path": paths.rel(p, ROOT), "layout": L, "launch": plan_launch(plan, cur)})
        args_ = [(r["layout"], r["launch"], tiles, base) for r in rows]
        res = pool.starmap(_known_row, args_, chunksize=1) if pool else [_known_row(*x) for x in args_]
        for r, (sc, a_) in zip(rows, res):
            r["score"] = sc
            r.update(a_)
        if retune is not None:
            bl = retune.get() if pool else retune
            if isinstance(bl, str):  # no launch the rules allow: the save's own row stays
                log(f"note: the current layout's re-tuned launch: {bl}")
            elif _launch_json(bl) != _launch_json(cur):
                r = {"path": "current (save), re-tuned launch", "layout": [b.copy() for b in start], "launch": bl}
                r["score"], a_ = _known_row(r["layout"], bl, tiles, base)
                r.update(a_)
                rows.insert(1, r)
    finally:
        if pool:
            pool.terminate()
    log(f"earlier plans: {len(rows)} rows scored in {time.time() - t0:.1f}s on {jobs if pool else 1} process(es)")
    rows.sort(key=lambda r: (not r["ok"], -r["check"]))
    log(f"earlier plans: {sum(not r['path'].startswith('current (save)') for r in rows)} fit this town, {len(skipped)} do not (other buildings or no room); "
        f"scored on this save ({aim_mode()} aim; check = {CHECK_RUNS} harvests over the aim spread):")
    for r in rows[:8]:
        log(f"  {'OK ' if r['ok'] else 'NO '} check {r['check']:8.1f}  score {r['score']:8.1f}  sites unreached "
            f"{r['sites_unreached']}, pocket runs {r['trapped']}, dead tiles {r['n_dead']}  {r['path']}")
    return rows


def site_rows(L, hv, M):
    """Per build site of stage 1: {id, name, req, bp (per harvest, the harvest hv), left (points still needed),
    harvests (to completion at that rate, None if it gets none)}."""
    out = []
    by_id = {sb["id"]: sb for sb in SAVE["buildings"]}
    for i, b in enumerate(L):
        if b.planned or not needs_bp(b):
            continue
        left = economy.bp_left(b, by_id.get(b.id))
        got = hv["bp_by"][i] if hv else 0.0
        out.append({"id": b.id, "name": b.name, "state": b.state, "req": M["site_req"][i], "bp": got, "left": left,
                    "harvests": math.ceil(left / got - 1e-9) if got > 1e-9 else None,
                    "unlock": B[b.type].get("houses_char") if economy.unlocks_char(b) else None})
    return out


SITE_REACH_BP = 1.0  # a build site counts as reached when it gets at least min(this, points left) per harvest


# A worker past this many bounces (walls included) in one simulated harvest is trapped, e.g. in the 0.0075-wide slot
# between an unbought chunk's cover (x = 8.43) and column 8's cells (8.4375): the game has the slot and no anti-stuck
# rule (sim-trace, 3 Dec: about 1 in 81 worker-runs; one trapped ball put 2684 hits into one building), while
# the most any traced game worker made is 594. Real but rare, so a check score lifted by a trapped worker is an outlier.
# Director, 3 Dec: the first trap seen in the game (n-20261203-0917, worker 5 wedged between a cover and Schoolhouse
# #15 in column 8) made 1,910 bounces in its last 188 frames, so a trap that starts late stays under 2000: 1500 sits
# above every untrapped simulated worker seen (0740: max 1016 in 400 runs; 0610: 99th percentile 1111).
TRAP_BOUNCES = 1500
# The fewest simulated harvests a layout's score is ever taken on (director, 3 Dec: one trapped worker in a few runs
# swings a score; the defaults are 12 human / 8 scripted). layout.py's --harvest-runs is raised to it.
MIN_SCORE_RUNS = 8


# The penalty per cover slot (cover_slots), as a share of one hour of the layout's harvests (the mean value of one
# harvest x harvests per hour), in the final pick and in the search's own score (engine-rs opts cover_slot_share,
# rules.rs cover_slot_penalty). Measured (bxp traps, 3 Dec): the 10 traced harvests h04-h13 and n-20261203-0917, 400
# runs each at the recorded launch, scripted aim: 98 runs of 4,400 wedged a worker in a cover slot, over 135 slot
# cells, 0.0018 trapped runs per run per cell. Each trapped run is weighed as a whole lost harvest (a judgment: the
# wedged worker's own share of the rest of the harvest is about 10x less, the director's earlier 2 % per empty-cell
# slot about 10x more); 10-17 slot cells, typical of the traced towns, cost 2-3 % of an hour.
SLOT_PENALTY_SHARE = 0.0018


def cover_slots(L, tiles):
    """The building cells flush with an unbought chunk's cover: column 8i (a chunk's first column, i >= 1) whose left
    neighbour chunk is not bought (and is not the start chunk (2, 0), which has no cover). The cover's right face
    (9i - 0.57, harvest.rs COVER) is 0.0075 left of the column's cells (9i - 0.5625), and a worker sliding up from the
    bottom row can be wedged there against ANY building of the column for the rest of the harvest: the game's trap at
    n-20261203-0917 was beside Schoolhouse #15 at (8, 16) in a fully built column, and every slot trap of bxp traps on
    the traced harvests pinched a worker against a column-8 building, none in an empty cell. Chunks are 8 x 6 cells.
    The layout as built now (planned buildings not yet). Same rule as engine-rs rules::cover_slots."""
    out = []
    for b in L:
        if b.planned:
            continue
        for x, y in b.cells():
            if x >= 8 and x % 8 == 0 and (x - 1, y) not in tiles and (x // 8 - 1, y // 6) != (2, 0):
                out.append((x, y))
    return sorted(out)


def trap_runs(L, tiles, launch, runs=CHECK_RUNS, seed=CHECK_SEED):
    """The check's harvests (its launches: score_launches inside checking(); the tiles' stock sampled per run) one by
    one: {"runs", "trapped": runs where a worker bounced more than TRAP_BOUNCES times, "mean", "mean_clean": the mean
    value of one harvest (gold equivalents: units x values, build points, gold) over every run and over the runs
    without a trapped worker, "gain": how much the trapped runs lift the check score (mean - mean_clean, per hour at
    the configured harvests per hour; 0 when they do not lift it)}. An estimate of the check's own lift: the same
    launches and run seeds, but the built stage only (not total_score's STAGE2_WEIGHT share of the planned stage),
    the stock from stock_model, and without what a trapped run changes in the score's penalties."""
    V = values()[0]
    field, ce, sm, model_, bmask = _stage_sim(L, tiles, False)  # the layout as built now (planned ones not yet)
    crew = stage_crew(L, bmask, launch)
    with checking():
        launches = score_launches(launch, runs)
    P = harvest_sim.pack(field, crew, None, ce, sm)
    base_held = list(P.held)
    vals, trapped = [], []
    jobs = [(lx, ax, ay, seed * 1000 + k, harvest_sim.held_of(harvest_sim.sample_stock(model_, random.Random(seed * 1000 + k + 1)),
                                                              base_held)) for k, (lx, (ax, ay)) in enumerate(launches)]
    for r, _ in harvest_sim.run_many(P, jobs):
        m = harvest_sim.run_metrics(field, P, r)
        vals.append(sum(V.get("k" + u.capitalize(), 0.0) * m.get(u, 0) for u in ("wheat", "wood", "stone", "gem"))
                    + V["bp"] * m["bp"] + V.get("kGold", 1.0) * m["gold"])
        trapped.append(max(r[8] or [0]) > TRAP_BOUNCES)
    clean = [v for v, t in zip(vals, trapped) if not t]
    mean = sum(vals) / len(vals) if vals else 0.0
    mean_clean = sum(clean) / len(clean) if clean else mean
    hph = economy.opts_with(CONF["opts"])["harvests_per_hour"]
    var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1) if len(vals) > 1 else 0.0
    return {"runs": len(vals), "trapped": sum(trapped), "mean": mean, "mean_clean": mean_clean,
            "gain": max(0.0, mean - mean_clean) * hph,
            "se": (var / len(vals)) ** 0.5 * hph if vals else 0.0}   # the check score's standard error, per hour


def assess(L, tiles, base, launch):
    """Is a finished layout acceptable? Its check score (checking()), its build sites on the check's harvests, and
    pocket_check (no worker trapped in any of its 12 harvests). ok = every build site reached (at least
    min(SITE_REACH_BP, points left) build points per harvest on average: it gets bounces; a standing rule)
    and no pocket. sites_short counts the sites below the goal's softer target (site_min_bp: 8 for build), which the
    score presses on but does not reject."""
    with checking():
        s, r1, _ = total_score(L, tiles, base, launch)
    M, hv = r1["model"], r1.get("harvest")
    built = sum(1 << i for i, b in enumerate(L) if not b.planned)
    short = economy.site_shortfall(M, built, hv)[1] if M["opts"]["site_min_bp"] else 0
    sites = site_rows(L, hv, M)
    unreached = sites_unreached_of(L, r1)
    # character unlocks: every point it needs on the mean of the CHECK's harvests (the same 64 as the sites). The
    # search's own 8 score runs are kept for the record (bp_score_runs) but no longer decide it: 17:41 save, 3 Dec,
    # Hidden Temple #139 (kTiptoer, 30 left) got 30.0 on seed 9's 8 score runs and 27.5 on its 64 check runs, and that
    # noise ranked seed 9 (a site never built) over seed 1 (every site reached, check 6,212/h better)
    hs = relations(L, tiles, launch).get("harvest")
    unlock_open = []
    for r in sites:
        if r["unlock"]:
            i = next(k for k, b in enumerate(L) if b.id == r["id"])
            r["bp_score_runs"] = hs["bp_by"][i] if hs else 0.0
            if r["bp"] < r["left"] - 1e-6:
                unlock_open.append(r["id"])
    pk = (pocket_check(L, tiles, launch) if sim_mode() and not exact_aim() else
          {"trapped": 0, "runs": 0, "text": "one exact run at the planned aim: no pocket runs" if exact_aim() else "no simulated harvest"})
    dead = dead_rows(L, r1)
    # a check score lifted by a trapped worker (TRAP_BOUNCES) is an outlier: the pick ranks the row without that lift
    # helper aim (4 Dec): nothing uses several runs; the one exact run is what it is (no trap lift, no pocket runs)
    tr = trap_runs(L, tiles, launch) if sim_mode() and not exact_aim() else {"trapped": 0, "gain": 0.0, "mean_clean": 0.0, "se": 0.0}
    # and a layout that leaves a cover slot's entry open pays SLOT_PENALTY_SHARE of an hour's harvests per slot
    slots = cover_slots(L, tiles)
    # (engine-rs's check has that penalty in it already)
    slot_pen = 0.0 if harvest_sim.RUST["bin"] or not CONF["opts"].get("cover_slot_share") else len(slots) * SLOT_PENALTY_SHARE * max(0.0, tr["mean_clean"]) * \
        economy.opts_with(CONF["opts"])["harvests_per_hour"]
    return {"check": s, "sites_short": short, "sites_unreached": unreached, "unlock_open": len(unlock_open),
            "sites": sites, "trapped": pk["trapped"], "trap_cost_h": pk.get("cost_h", 0.0),
            "trap_hold_h": pk.get("hold_est_h"), "trap_held_s": pk.get("held_s", 0.0),
            "pocket": pk["text"], "trap_detail": pk.get("detail", []), "dead": dead,
            "n_dead": len(dead),
            "trap_runs": tr["trapped"], "trap_outlier": tr["gain"] > 0, "cover_slots": slots,
            "check_pick": s - tr["gain"] - slot_pen, "check_se": tr["se"],
            "ok": unreached == 0 and not unlock_open}  # build first, unlock first: the only exclusions (4 Dec)


def tile_rows(L, r1):
    """The resource-tile rule (economy.tile_rule) per wheat field, forest and boulder of stage 1 of relations() result
    r1: [{id, name, x, y, bounces (mean, the harvest's runs; wheat: touches), range_ok, needs_bounce, ok, harvesters
    (the ones of its resource with it in range), text}], e.g. 'Wheat Field #18: 0.0 bounces, in Farm #24 range
    (drains it: no bounce needed)'."""
    hv = r1.get("harvest")
    M = r1["model"]
    bm, src = M["b"], M["src"]
    built = sum(1 << i for i, b in enumerate(L) if not b.planned)
    out = []
    for t, rok, need, bn, share in economy.tile_rule(M, r1["active"], built, hv, r1["reached"]):
        res = bm[t]["tile"][0]
        hs = []
        for k, h in r1["active"]:
            if src[k][1] in ("ws", "house") and h >> t & 1:
                hres, _, secs, hw = bm[src[k][0]]["harv"]
                if hres == res and hw > 0 and secs:
                    hb = L[src[k][0]]
                    hs.append(f"{hb.name} #{hb.id}")
        for k, h, fw in economy.site_harvesters(M, r1["active"], hv, r1["reached"]):
            if h >> t & 1 and bm[src[k][0]]["harv_built"][0] == res:
                hb = L[src[k][0]]
                hs.append(f"{hb.name} #{hb.id} (scaffold, {fw:.0%} of it built a harvest)")
        b = L[t]
        hit = hv["hit"][t] if hv is not None and "hit" in hv else None
        txt = f"{b.name} #{b.id}: " + (f"{bn:.1f} bounces" + (f" (hit in {hit:.0%} of harvests)" if hit is not None
                                                             and hit < 1 else "") if bn is not None else
                                       ("reached" if r1["reached"] >> t & 1 else "not reached"))
        if hs:
            txt += ", in " + " + ".join(hs) + " range" + ("" if need else " (drains it: no bounce needed)")
        elif not rok:
            txt += ", in NO harvester's range"
        elif any(src[k][1] in ("ws", "house") and bm[src[k][0]]["harv"][0] == res and bm[src[k][0]]["harv"][3] > 0
                 for k, _ in r1["active"]):
            txt += ", in no harvester's range but in the bounce path (bounced reliably)"
        else:
            txt += ", no harvester of its kind in the town"
        if share > 0:
            txt += " -> BREAKS the rule (" + ", ".join(
                (["out of range"] if not rok else []) + (["bounced too little"] if share - (0 if rok else 1) > 0 else [])) + ")"
        out.append({"id": b.id, "name": b.name, "res": res, "x": b.x, "y": b.y,
                    "bounces": None if bn is None else round(bn, 3), "hit": None if hit is None else round(hit, 3),
                    "range_ok": rok, "needs_bounce": need, "ok": share == 0, "harvesters": hs, "text": txt})
    return out


RES_WORD = {"kStone": "stone", "kWood": "wood", "kWheat": "wheat"}
HARVESTER_HINT = {"kStone": "a stone harvester (a Stone Mine or another Theater)",
                  "kWood": "a wood harvester (a Lumberyard or another Cozy Home)",
                  "kWheat": "a wheat harvester (a Farm or another Single Family Home)"}


def tile_shortfall(rows):
    """Per resource with tiles breaking the rule (tile_rows' rows): how many tiles it has, how many sit in a harvester's
    range, how many pass on the bounce path, which break it, and what might fix it. The search's repair move tries
    both a harvester's range and the bounce path for every such tile (fort-hub, 3 Dec), so a dead tile left here had
    no spot THIS search found: that is the search failing in this run, not a proof that no layout harvests it
    (3 Dec 16:25: his own column layout bounces every boulder). Never word it as impossible. Another
    harvester or fewer such tiles may help (Buy next reads `need`). [] when none breaks the rule."""
    out = []
    for res in ("kStone", "kWood", "kWheat"):
        rr = [r for r in rows if r.get("res") == res]
        dead = [r for r in rr if not r["ok"]]
        if not dead:
            continue
        inr = [r for r in rr if r["harvesters"]]
        bp = [r for r in rr if r["ok"] and not r["harvesters"]]
        hs = sorted({h for r in inr for h in r["harvesters"]})
        name = dead[0]["name"] if len({r["name"] for r in dead}) == 1 else RES_WORD[res] + " tiles"
        need = HARVESTER_HINT[res]
        txt = (f"{RES_WORD[res]}: {len(rr)} tiles, {len(inr)} in range of " + (" + ".join(hs) or "no harvester")
               + f", {len(bp)} bounced reliably; this search found no spot for {len(dead)} ("
               + ", ".join(f"{r['name']} #{r['id']} at ({r['x']},{r['y']}), hit in {r['hit']:.0%}" if r.get("hit")
                           is not None else f"{r['name']} #{r['id']} at ({r['x']},{r['y']})" for r in dead)
               + f"): this run found no free cell in a harvester's range and no spot hit in enough harvests for them "
               f"(the search's failure, not a proof: a longer run or another start may find one); {need} or fewer "
               f"{name.lower()}s may also help")
        out.append({"res": res, "tiles": len(rr), "in_range": len(inr), "bounce_path": len(bp), "harvesters": hs,
                    "dead": [{"id": r["id"], "name": r["name"], "x": r["x"], "y": r["y"], "hit": r.get("hit")}
                             for r in dead], "need": need, "text": txt})
    return out


def stone_stock(L, stock=None):
    """(capacity, held in the save, held at the launch or None) of the boulders built in this stage: capacity = what
    they hold full (level 1: 1, level 2: 3, level 3: 5), the save's held_resources (a boulder just upgraded restarts
    low), and the sum of `stock` ({layout index: units}, harvest_sim.project_stock) when given. Stone per harvest is
    measured against these (3 Dec: steer stone toward full capacity)."""
    bm = model(L)["b"]
    by_id = {b["id"]: b for b in SAVE["buildings"]}
    cap = held = 0
    at = 0 if stock is not None else None
    for i, b in enumerate(L):
        if b.planned or roles(b.type).get("resource") != "kStone":
            continue
        c = bm[i]["tile"][2] or 0
        cap += c
        sb = by_id.get(b.id)
        held += min(c, (sb.get("held_resources") or {}).get("kStone", c)) if sb else c
        if stock is not None:
            at += stock.get(i, 0)
    return cap, held, at


def stone_text(L, stone, stock=None):
    """'66.5 stone per harvest of 73 the boulders hold full (91 %); the save holds 51; at the launch 60'."""
    cap, held, at = stone_stock(L, stock)
    if not cap:
        return "no boulders"
    return (f"{stone:.1f} stone per harvest of {cap} the boulders hold full ({stone / cap:.0%}); the save holds {held}"
            + (f"; at the launch {at}" if at is not None else ""))


def free_space(L, tiles):
    """How usable the town's free land is for new buildings (3 Dec: layouts should leave room, but only
    outside the bounce zone: inside it a gap is a wall fewer to bounce off, so that area should be packed solid). The
    bounce zone is playfield(): the cells a launched worker can reach (free cells and wheat connected to row 0). Free
    owned cells inside it are counted; outside it: free cells, the largest free rectangle (w, h), how many 2x2 and 3x3
    squares fit (overlapping slots counted), the biggest edge-connected free area and the free cells with no free
    neighbour. Returns a dict with `text`: 'free space: inside the bounce zone 30 free cells; outside: 49 cells,
    largest free block 4x3, 12 free 2x2 / 2 free 3x3 slots, biggest free area 20 cells, 9 single cells'."""
    oc = occupancy(L)
    field, _ = playfield(oc, tiles)
    occ = set(oc)
    inside = sum(1 for c in tiles if c not in occ and c in field)
    free = {c for c in tiles if c not in occ and c not in field}

    def sq(k):
        return sum(1 for x, y in free if all((x + i, y + j) in free for i in range(k) for j in range(k)))

    xs = sorted({x for x, _ in tiles})
    ys = sorted({y for _, y in tiles})
    best = (0, 0, 0)
    hgt = {x: 0 for x in xs}
    for y in ys:  # largest rectangle: histogram per row
        for x in xs:
            hgt[x] = hgt[x] + 1 if (x, y) in free else 0
        for i, x in enumerate(xs):
            h = hgt[x]
            if not h:
                continue
            w = 0
            for x2 in xs[i:]:
                if x2 != x + w or hgt[x2] < 1:
                    break
                h = min(h, hgt[x2])
                w += 1
                if w * h > best[0]:
                    best = (w * h, w, h)
    seen, big = set(), 0
    for c in sorted(free):
        if c in seen:
            continue
        stack, n = [c], 0
        seen.add(c)
        while stack:
            x, y = stack.pop()
            n += 1
            for d in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if d in free and d not in seen:
                    seen.add(d)
                    stack.append(d)
        big = max(big, n)
    single = sum(1 for x, y in free if not any(d in free for d in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1))))
    out = {"inside": inside, "cells": len(free), "block": best[1:], "sq2": sq(2), "sq3": sq(3), "area": big,
           "single": single}
    out["text"] = (f"free space: inside the bounce zone {inside} free cells; outside: {out['cells']} cells, largest "
                   f"free block {best[1]}x{best[2]}, {out['sq2']} free 2x2 / {out['sq3']} free 3x3 slots, biggest "
                   f"free area {big} cells, {single} single cells")
    return out


def dead_rows(L, r1):
    """The tiles of stage 1 that break the resource-tile rule (tile_rows with ok False)."""
    return [r for r in tile_rows(L, r1) if not r["ok"]]


def tiles_text(rows):
    """Every wheat field and forest, and the boulders that break the rule (the rest counted)."""
    show = [r for r in rows if r["name"] != "Boulder" or not r["ok"]]
    rest = len(rows) - len(show)
    return "; ".join(r["text"] for r in show) + (f"; {rest} other boulders bounced enough" if rest else "")


def screen_bests(bests, tiles, base, want=FEASIBLE_PER_SEARCH, max_assess=SCREEN_MAX_ASSESS):
    """A search's last best states (layout, score, launch), assessed best-check-first until `want` acceptable ones
    are found, or `max_assess` were assessed and none was acceptable (each assess runs 12 Python harvests for the
    pocket check, so not all of them): [row] with the search score, the check score and the assessment."""
    rows, seen = [], set()
    for L, s, ln in bests:
        key = (tuple(b.pos() for b in L), ln[0], tuple(ln[1]), tuple(ln[2]) if len(ln) > 2 else ())
        if key not in seen:
            seen.add(key)
            c, nu = check_reach(L, tiles, base, ln)
            rows.append({"layout": L, "launch": ln, "score": s, "check": c, "unreached0": nu})
    rows.sort(key=lambda r: (r["unreached0"], -r["check"]))  # build first, as screen_seeds
    out, n_ok = [], 0
    for r in rows:
        r.update(assess(r["layout"], tiles, base, r["launch"]))
        out.append(r)
        n_ok += r["ok"]
        if n_ok >= want or (not n_ok and len(out) >= max_assess):
            break
    return out


SCREEN_WANT = 1        # screen_seeds: a seed's screen stops at its first acceptable best (see screen_seeds)
PICK_SLACK = 15.0      # seconds past the search budget the final pick's screen, pocket repair and site swap may take
PICK_MIN_REPAIR = 5.0  # ... though a pocket repair or site swap that runs gets at least this long
RETUNE_WAIT_MAX = 600.0  # finish_retune's wait when nothing else bounds it
REPORT_RESERVE = 8.0   # ... and this much the reports after the pick take (the game PC, 3 Dec: 5.5-10 s)
SCREEN_RESERVE = 12.0  # --seconds is the wall budget to the final pick: this much of it is the screen's (rust-search-2)


def _assess_row(L, ln, tiles, base):
    return assess(L, tiles, base, ln)


def check_reach(L, tiles, base, ln):
    """(check score, build sites unreached on the check's harvests): the screens' order key, from one checked score
    (assess counts unreached the same way)."""
    with checking():
        s, r1, _ = total_score(L, tiles, base, ln)
    return s, sites_unreached_of(L, r1)


def _check_row(L, ln, tiles, base):
    return check_reach(L, tiles, base, ln)


def sites_unreached_of(L, r1):
    """Build sites that get less than min(SITE_REACH_BP, points left) on stage 1's harvest (relations result r1): the
    build-first count of assess(); 0 when the goal has no site target."""
    M, hv = r1["model"], r1.get("harvest")
    if not M["opts"]["site_min_bp"]:
        return 0
    return sum(1 for r in site_rows(L, hv, M) if r["bp"] < min(SITE_REACH_BP, r["left"]) - 1e-9)


def screen_seeds(per_seed, tiles, base, jobs=None, deadline=None, want=SCREEN_WANT, log=print,
                 max_assess=SCREEN_MAX_ASSESS):
    """screen_bests for every seed at once, on `jobs` processes (default every core), until `deadline` (time.time();
    None: no limit). per_seed: [bests or None] (bests: [(layout, score, launch)]); returns [[row] or None] alike.

    Each seed's candidates are deduplicated and ordered by check score as screen_bests does (check scores computed in
    parallel), then assessed in that order, several per seed per round (the free processes shared among the seeds
    still screening), until the seed has `want` acceptable rows whose launch pick_final keeps (--first-hit,
    --min-first-leg), or `max_assess` rows and none acceptable. Rows assessed past that point in a round are dropped, so a seed's rows are exactly the serial
    screen's. With want 1 the final pick is the serial screen's (FEASIBLE_PER_SEARCH 4): pick_final takes the best
    check among acceptable rows, and a seed's first acceptable row in check order is its best. What changes: the
    plan's per-seed counts (screened, acceptable) and, past the deadline, the rows of the seeds not finished (logged).
    The first round runs whatever the deadline, so every seed has its best-checked rows assessed.
    Director, 3 Dec: 12 seeds x 40 candidates screened one after another took a 120 s search to 364 s."""
    import multiprocessing as mp
    jobs = jobs or os.cpu_count() or 1
    target = first_hit_target()
    rows_of = []
    for bests in per_seed:
        if bests is None:
            rows_of.append(None)
            continue
        rows, seen = [], set()
        for L, sc, ln in bests:
            key = (tuple(b.pos() for b in L), ln[0], tuple(ln[1]), tuple(ln[2]) if len(ln) > 2 else ())
            if key not in seen:
                seen.add(key)
                rows.append({"layout": L, "launch": ln, "score": sc})
        rows_of.append(rows)
    flat = [r for rows in rows_of if rows for r in rows]
    ctx = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else None)
    pool = ctx.Pool(max(1, min(jobs, len(flat))), initializer=_worker_init) if jobs > 1 and len(flat) > 1 else None
    try:
        def run(fn, rs):
            args_ = [(r["layout"], r["launch"], tiles, base) for r in rs]
            return pool.starmap(fn, args_, chunksize=1) if pool else [fn(*x) for x in args_]
        t_chk = time.time()
        for r, (c, nu) in zip(flat, run(_check_row, flat)):
            r["check"], r["unreached0"] = c, nu
        log(f"final pick: check scores of {len(flat)} candidates in {time.time() - t_chk:.1f}s")
        # build first (17:41 save, 3 Dec): a seed's candidates that reach every build site are assessed before the
        # ones that leave a site at 0 points, whatever their check: the screen's deadline often allows one or two
        # per seed, and the best-checked one was a site-never-built plan while the same seed held others
        for rows in rows_of:
            if rows:
                rows.sort(key=lambda r: (r["unreached0"], -r["check"]))
        out = [None if rows is None else [] for rows in rows_of]
        nxt = [0] * len(rows_of)
        n_ok = [0] * len(rows_of)
        rounds = n_assessed = 0
        while True:
            # a seed stops at `want` acceptable rows, or after max_assess rows with none acceptable (as screen_bests)
            live = [k for k, rows in enumerate(rows_of) if rows and n_ok[k] < want and nxt[k] < len(rows)
                    and (n_ok[k] or len(out[k]) < max_assess)]
            if not live:
                break
            # the first round always runs: the check scores above take their time before it, and a deadline that
            # passed during them must not leave every seed unscreened (the pick would keep the current layout)
            if deadline is not None and rounds > 0 and time.time() >= deadline:
                log(f"final pick: screen DEADLINE reached after {rounds} rounds, {n_assessed} candidates assessed; "
                    f"{len(live)} seed(s) not finished: " + ", ".join(f"#{k + 1} ({nxt[k]} of {len(rows_of[k])} "
                                                                      f"assessed)" for k in live))
                break
            per = max(1, -(-jobs // len(live)))
            batch = [(k, rows_of[k][i]) for k in live for i in range(nxt[k], min(nxt[k] + per, len(rows_of[k])))]
            for (k, r), a_ in zip(batch, run(_assess_row, [r for _, r in batch])):
                r.update(a_)
            rounds += 1
            n_assessed += len(batch)
            for k, r in batch:
                if n_ok[k] >= want or (not n_ok[k] and len(out[k]) >= max_assess):  # this seed already has its
                    continue  # rows (or gave up as screen_bests does): speculative work, dropped
                out[k].append(r)
                nxt[k] += 1
                if r["ok"] and (not launch_rules_on() and not target
                                or FirstBounce(r["layout"], tiles).ok(r["layout"], r["launch"], target)):
                    n_ok[k] += 1
    finally:
        if pool:
            pool.terminate()
    return out


# the fields of a candidate row pick_final reads: assess() sets all but layout, launch and label
PICK_KEYS = ("layout", "launch", "check", "label", "ok", "unlock_open", "trapped", "n_dead", "sites_unreached",
             "sites_short")  # pick_final also reads trap_outlier / trap_runs / check_pick when a row has them (assess)


def _pick_check(r):
    """The check score the final pick ranks a row by: without the lift of a trapped worker (assess: check_pick)."""
    return r.get("check_pick", r["check"])


def _pick_rank(r):
    """What the final pick ranks a row by (greater is better): the check (_pick_check), or with one-run scoring the mean of
    its one-run scores on the stocks it may meet (one_run_scores; the rows without any come last, by check)."""
    if not ONE_RUN["on"]:
        return (0, _pick_check(r))
    v = r.get("one_run" if ONE_RUN["written"] else "launched")
    if v is None:
        return (0, _pick_check(r))
    # a near tie at the top (TIE_SHARE) is broken by the next harvests (next_harvest_scores): the pick that stays best
    return (1, r["tie_top"], r["next_mean"]) if r.get("next_mean") is not None else (1, v, -math.inf)


def one_run_scores(rows, tiles, base, log=print):
    """With one-run scoring on, give every candidate row that has none (at most ONE_RUN_ROWS, the acceptable ones first and
    then the best checks) row["one_run"] (one exact harvest at the planned aim, which the helper launches to the bit, on
    the tiles' median stock) and row["launched"] (its mean on ONE_RUN_DRAWS other stocks: each harvest finds the tiles
    with what they hold then, which is another path; notes/deterministic-mode.md), both by `bxp rescore`."""
    import subprocess
    import tempfile
    if not ONE_RUN["on"]:
        return
    todo = [r for r in rows if "launched" not in r and r.get("layout")]
    todo = sorted(todo, key=lambda r: (not r["ok"], -_pick_check(r)))[:ONE_RUN_ROWS]
    if not todo:
        return
    req = _rust_request(tiles, base, todo[0]["launch"], 0, 0, jobs=max(1, os.cpu_count() or 1))
    req.update(aim_err_deg=[], stock_draws=0 if ONE_RUN["written"] else ONE_RUN_DRAWS, items=[{"layout": _blds_json(r["layout"]), "launch": _launch_json(r["launch"])} for r in todo])
    with tempfile.TemporaryDirectory(prefix="bxp-") as td:
        p = os.path.join(td, "rescore.json")
        with open(p, "w") as fh:
            json.dump(req, fh, default=str)
        q = subprocess.run([RUST_BIN, "rescore", "--request", p], cwd=ROOT, capture_output=True, text=True)
    if q.returncode:
        raise SystemExit(f"bxp rescore failed ({q.returncode}): {q.stderr[-800:]}")
    for r, o in zip(todo, json.loads(q.stdout)["rows"]):
        r.update(one_run=o["one_run"], launched=sum(o["stock"]) / len(o["stock"]) if o["stock"] else o["one_run"],
                 one_detail=o.get("one"))
    log(f"one-run scoring: {len(todo)} candidates scored on one exact harvest at the planned aim"
        + ("" if ONE_RUN["written"] else f", and on {ONE_RUN_DRAWS} other stocks"))


TIE_SHARE = 0.005   # candidates within 0.5 % of the best one-run score are a near tie (Director, 4 Dec)
NEXT_HARVESTS = 3   # broken by their scores on the next 3 harvests' stock, one exact run each


def next_harvest_scores(rows, tiles, base, log=print):
    """Helper aim (exact_aim): the acceptable candidates within TIE_SHARE of the best one-run score get row["next_mean"], the
    mean of their one exact run on each of the NEXT_HARVESTS harvests after the coming one (bxp rescore next_harvests: the stock
    the harvest before leaves, projected 600 world s on), and row["tie_top"], the best score; _pick_rank then orders them by
    next_mean ahead of the rest. So the pick is the one that stays best, not a 0.1 % winner of one harvest."""
    import subprocess
    import tempfile
    for r in rows:
        r.pop("next_mean", None)
        r.pop("tie_top", None)
    if not exact_aim() or not LAUNCH_AT:
        return
    sc = [r for r in rows if r.get("ok", True) and r.get("one_run") is not None and r.get("layout")]
    target = first_hit_target()
    if target or min_first_leg():  # the rows pick_final keeps (review of #182)
        sc = [r for r in sc if FirstBounce(r["layout"], tiles).ok(r["layout"], r["launch"], target)]
    if len(sc) < 2:
        return
    top = max(r["one_run"] for r in sc)
    tied = [r for r in sc if r["one_run"] >= top - TIE_SHARE * abs(top)]
    if len(tied) < 2:
        return
    req = _rust_request(tiles, base, tied[0]["launch"], 0, 0, jobs=max(1, os.cpu_count() or 1))
    req.update(aim_err_deg=[], stock_draws=0, next_harvests=NEXT_HARVESTS,
               items=[{"layout": _blds_json(r["layout"]), "launch": _launch_json(r["launch"])} for r in tied])
    with tempfile.TemporaryDirectory(prefix="bxp-") as td:
        p = os.path.join(td, "rescore.json")
        with open(p, "w") as fh:
            json.dump(req, fh, default=str)
        q = subprocess.run([RUST_BIN, "rescore", "--request", p], cwd=ROOT, capture_output=True, text=True)
    if q.returncode:
        raise SystemExit(f"bxp rescore failed ({q.returncode}): {q.stderr[-800:]}")
    for r, o in zip(tied, json.loads(q.stdout)["rows"]):
        nx = o.get("next") or []
        if nx:
            r.update(next_mean=sum(nx) / len(nx), tie_top=top)
    log(f"near tie: {len(tied)} candidates within {TIE_SHARE:.1%} of the best one run ({top:,.1f}); ranked by their next "
        f"{NEXT_HARVESTS} harvests: " + ", ".join(f"{r['label'][:40]} {r['one_run']:,.1f} -> {r['next_mean']:,.1f}"
                                                 for r in sorted(tied, key=lambda r: -(r["next_mean"] if r.get("next_mean") is not None else -math.inf))
                                                 if r.get("next_mean") is not None))


def one_run_net(pick, rows, log=print, tiles=None):
    """The safety net (ONE_RUN["check"]): the pick's one-run score, its mean on other stocks and its 64-harvest check, and the
    candidate the check would have picked. Said loudly when the two winners differ by more than the check's own noise
    (2 standard errors of the difference of their two 64-harvest means). Returns the dict kept in the plan (one_run_check), or None."""
    if not ONE_RUN["on"] or pick is None:
        return None
    out = {"one_run": pick.get("one_run"), "launched": pick.get("launched"), "check": pick["check"]}
    ONE_RUN["report"] = out
    if pick.get("one_run") is None:
        log("one-run scoring: the pick has no one-run score (nothing to compare)")
        return out
    if not ONE_RUN["check"]:
        log(f"one-run pick: one run at the plan's aim {pick['one_run']:.1f}, on other stocks {pick['launched']:.1f} "
            "(64-harvest check off: --no-one-run-check)")
        return out
    if tiles is not None:  # only rows the pick could take: a launch the game allows
        target = first_hit_target()
        rows = [r for r in rows if r is pick or FirstBounce(r["layout"], tiles).ok(r["layout"], r["launch"], target)]
    same = [r for r in rows if r["ok"] == pick["ok"] and
            (pick["ok"] or (r["sites_unreached"], r["unlock_open"]) == (pick["sites_unreached"], pick["unlock_open"]))]
    other = max(same or [pick], key=_pick_check)
    log(f"one-run pick: one run at the plan's aim {pick['one_run']:.1f}, on other stocks {pick['launched']:.1f}, "
        f"64-harvest check {_pick_check(pick):.1f}  ({pick['label']})")
    se = (pick.get("check_se", 0.0) ** 2 + other.get("check_se", 0.0) ** 2) ** 0.5
    d = _pick_check(other) - _pick_check(pick)
    out.update(check_winner=other["label"], check_winner_check=other["check"], check_winner_launched=other.get("launched"),
               check_gap=d, check_noise=2 * se, agree=other is pick or d <= 2 * se)
    if other is pick:
        log("  the 64-harvest check picks the same layout")
    elif d <= 2 * se:
        log(f"  the 64-harvest check prefers {other['label']} by {d:.1f}, within its noise ({2 * se:.1f})")
    else:
        bar = "!" * 100
        log(f"{bar}\n!! ONE-RUN AND 64-HARVEST CHECK DISAGREE: the check prefers {other['label']} "
            f"(check {_pick_check(other):.1f}, on other stocks {other.get('launched', float('nan')):.1f}) by {d:.1f}, more than its noise "
            f"{2 * se:.1f}.\n!! The one-run pick was kept; --one-run off searches and picks on several runs.\n{bar}")
    return out


def write_candidates(rows, pick, out):
    """candidates.json beside the plan: every row the final pick saw (each seed's screened bests, the earlier plans),
    with its final positions, launch and assessment, so a runner-up can be scored again, compared or kept as a test
    fixture (17:41 save, 3 Dec: the seed the pick wrongly dropped was not on disk). Small: ~40 rows x ~160 buildings."""
    keys = ("label", "check", "check_pick", "score", "ok", "unlock_open", "sites_unreached", "sites_short", "n_dead",
            "trapped", "trap_runs", "trap_cost_h", "trap_hold_h", "trap_held_s", "one_run", "launched")
    out_rows = []
    for r in rows:
        if not r.get("layout"):
            continue
        d = {k: r.get(k) for k in keys}
        d["picked"] = pick is not None and r is pick
        d["sites"] = [{k: v for k, v in x.items() if k != "text"} for x in r.get("sites") or []]
        d["dead"] = [x.get("id") for x in r.get("dead") or []]
        d["launch_exact"] = launch_exact(r["launch"])
        d["final"] = [{"id": b.id, "type": b.type, "pos": [b.x, b.y, b.rot], "planned": b.planned} for b in r["layout"]]
        out_rows.append(d)
    path = os.path.join(os.path.dirname(os.path.abspath(out)), "candidates.json")
    with open(path, "w") as f:
        json.dump({"rows": out_rows}, f, default=float)
    print(f"candidates: {len(out_rows)} rows of the final pick -> {path}", flush=True)


def pick_final(rows, tiles=None, log=print):
    """The final layout among assessed rows (each search's screened bests and the earlier plans, the save's own
    included): the best check score among the acceptable ones (every build site reached, every character unlock
    finished in one harvest, no resource tile breaking the rule). Since the earlier plans are rows, the result is never
    below an acceptable earlier plan. If none is acceptable: the fewest sites unreached (build first: a site that gets
    no build points is never built, so a plan with one is excluded whenever another candidate reaches every site), then
    the fewest unlocks open (unlock first: among plans that build every site, the one finishing the unlock in one
    harvest), then the best check, and acceptable = False. 17:41 save, 3 Dec: ranked unlocks first, the pick took seed 9
    (Farm #95 never built, check -18245) over seed 1 (every site reached, check -12033). 3 Dec: no trap veto; the check's 64 harvests already
    count what a trapped worker loses, and a check lifted by a stuck worker is ranked without that lift (check_pick).
    Each candidate's trap rate, workers held, seconds and cost are printed.
    With `tiles` and --first-hit / --min-first-leg, a row whose launch breaks them is no candidate (the searches' rows
    always meet them: the search keeps such a launch; earlier plans and the save may not). A red aim preview drops
    nothing (4 Dec)."""
    target = first_hit_target()
    if tiles is not None and (target or min_first_leg()):
        keep = [r for r in rows if FirstBounce(r["layout"], tiles).ok(r["layout"], r["launch"], target)]
        why = " and ".join(([f"first hit {target}"] if target else [])
                           + ([f"first leg {min_first_leg():g} tiles"] if min_first_leg() else []))
        for r in rows:
            if not any(r is k for k in keep):
                log(f"  dropped (its launch breaks the launch rules: {why}): {r['label']}")
        if not keep:
            raise SystemExit(f"NO PLAN: no candidate's launch meets the launch rules ({why})")
        rows = keep
    ok = [r for r in rows if r["ok"]]
    acc = bool(ok)
    # ranked by the check score without the lift of a trapped worker (check_pick, assess: trap_runs), so a trap
    # outlier is never chosen for that lift (sim-trace, 3 Dec: cover slots trap a worker about 1 in 81 runs)
    pool = sorted(ok or rows, key=lambda r: ((0, 0) if acc else (r["sites_unreached"], r["unlock_open"]))
                  + tuple(-x for x in _pick_rank(r)))
    by = ("the one exact run's score" if exact_aim() else "the one-run score over the stocks") if ONE_RUN["on"] else "the check score"
    order = (by if acc else "fewest build sites unreached (build first: a site never built excludes "
             "the plan while another reaches every site), then character unlocks open, then " + by)
    log(f"final pick (first line; the runners-up after it): {len(ok)} of {len(rows)} candidates acceptable (character "
        f"unlocks finish in one harvest, every build site reached, every resource tile in its harvester's range or "
        f"bounced); ranked by {order} ({'the one exact run' if exact_aim() else f'{CHECK_RUNS} harvests over the {aim_mode()} aim spread, seed {CHECK_SEED}'}; "
        f"what trapped runs lose is in it: no trap veto):")
    for r in ([pool[0]] if pool else []) + sorted([r for r in rows if not (pool and r is pool[0])],
                                                  key=lambda r: (not r["ok"], *((-x for x in _pick_rank(r)) if ONE_RUN["on"] else (-r["check"],))))[:8]:
        tc = r.get("trap_cost_h")
        log(f"  {'OK ' if r['ok'] else 'NO '} "
            + ((f"one run {r['one_run']:8.1f} " if exact_aim() else f"one-run {r['one_run']:8.1f} (on other stocks {r.get('launched', r['one_run']):8.1f}) ")
               + (f"(next {NEXT_HARVESTS} harvests {r['next_mean']:8.1f}) " if r.get("next_mean") is not None else "")
               if r.get("one_run") is not None else "")
            + f"check {r['check']:8.1f}  unlocks open {r['unlock_open']}, sites "
            f"unreached {r['sites_unreached']}, below target {r['sites_short']}, pocket runs {r['trapped']} of 12"
            + (f" ({r['trapped'] / 12:.0%}, every run held: {r.get('trap_held_s', 0):.0f} worker-s a run, worth up "
               f"to {r['trap_hold_h']:.0f}/h)" if r["trapped"] and r.get("trap_hold_h") is not None else
               f" ({r['trapped'] / 12:.0%}, costing {tc:.0f}/h)" if r["trapped"] and tc is not None else "")
            + "".join(f" [run {d_['run']}: {len(d_['workers'])} held, "
                      + "/".join(f"{w_['secs']:g}s{'*' if w_['until_end'] else ''}" for w_ in d_["workers"])
                      + f" at {', '.join(sorted({sh for w_ in d_['workers'] for sh in w_['shapes'][:2]}))[:80]}, lost "
                      f"{d_.get('lost', 0):.0f}]" for d_ in (r.get("trap_detail") or [])[:3])
            + f", dead tiles {r['n_dead']}  {r['label']}"
            + (f"  TRAP OUTLIER: {r['trap_runs']} of {CHECK_RUNS} check harvests trap a worker (over {TRAP_BOUNCES} "
               f"bounces); ranked at check {_pick_check(r):.1f} without their lift" if r.get("trap_outlier") else "")
            + (f"  COVER SLOTS {len(r['cover_slots'])} (building cells in column 8i flush with an unbought chunk's "
               f"cover, {r['cover_slots'][:4]}...): ranked at {_pick_check(r):.1f}" if r.get("cover_slots")
               else ""))
    if not pool:
        log("  NO PLAN: no candidate")
        return None, False
    if not ok:
        log("  NO ACCEPTABLE LAYOUT: every candidate leaves a build site unreached, a character unlock open or a "
            "resource tile breaking the rule; the least bad is proposed (marked not acceptable)")
    return pool[0], bool(ok)


def _save_hist_paths():
    import glob
    pats = ("data/now/*/save.json", "data/save*.json", "data/fixtures/save-*.json")
    return [p for pat in pats for p in glob.glob(os.path.join(ROOT, pat))]


def harvest_cadence(save, history=None, window_h=6.0, min_gap_h=1.0):
    """(harvests per hour of play, how it was estimated). From the save's history: the oldest other decoded save of
    the same game (fewer or equal harvests, less play time) at least min_gap_h and at most window_h hours of play
    before this one, if the harvests between them are at least 2 (the recent pace); else the save's own lifetime
    average (num_harvests / PlayTime) when it has at least 3 harvests; else economy's default 0.5."""
    st = save.get("stats") or {}
    h = (st.get("PlayTime") or 0) / 3600.0
    n = save.get("num_harvests") or 0
    best = None
    for p in (history if history is not None else _save_hist_paths()):
        try:
            o = json.load(open(p))
        except (OSError, ValueError):
            continue
        oh = ((o.get("stats") or {}).get("PlayTime") or 0) / 3600.0
        on = o.get("num_harvests")
        if on is None or not oh or on > n or not min_gap_h <= h - oh <= window_h or n - on < 2:
            continue
        if best is None or oh < best[1]:
            best = (on, oh, p)
    if best:
        on, oh, p = best
        r = (n - on) / (h - oh)
        return r, (f"{n - on} harvests in the last {h - oh:.1f} h of play ({paths.rel(p, ROOT)}: {on} harvests at "
                   f"{oh:.1f} h; this save: {n} at {h:.1f} h)")
    if n >= 3 and h > 0:
        return n / h, f"this save's lifetime average: {n} harvests in {h:.1f} h of play"
    d = economy.DEFAULT_OPTS["harvests_per_hour"]
    return d, f"default {d} (the save's history is too short to estimate)"


def _free_spots(b, tiles, occ, ok=None):
    """(x, y, rot) where building b fits on free owned tiles (occ: cell -> index), optionally only where ok(b) holds
    (b is moved there to test; its position is restored)."""
    old = b.pos()
    out = []
    xs = sorted({x for x, _ in tiles})
    ys = sorted({y for _, y in tiles})
    for rot in distinct_rots(b.type):
        for y in ys:
            for x in xs:
                b.x, b.y, b.rot = x, y, rot
                cs = b.cells()
                if all(c in tiles and c not in occ for c in cs) and (ok is None or ok(b)):
                    out.append((x, y, rot))
    b.x, b.y, b.rot = old
    return out


def _place_in_range(L, occ, s, members, tiles, fixed, displaced, key=None):
    """Bring every building of `members` (layout indices, in that order) into range of L[s] (_fortress_arrange,
    pack_start): one already in range stays; another goes to the free spot in range with the smallest key(Bld there)
    (default: nearest L[s]'s centre), or, when none is free, to the spot in range whose cells hold the fewest
    buildings outside `fixed` (those are displaced: added to `displaced`, their cells freed). occ (cell -> index),
    fixed and displaced are updated in place; each member placed joins `fixed`. Returns False, with the failing
    member back where it was (or still displaced), when a member has no spot in range."""
    src = L[s]
    fx, fy = src.centre()

    def near(b):
        cx, cy = b.centre()
        return (cx - fx) ** 2 + (cy - fy) ** 2

    key = key or near
    for i in members:
        b = L[i]
        if i not in displaced and in_range(src, b):
            fixed.add(i)
            continue
        was = i in displaced
        if not was:
            for c in b.cells():
                occ.pop(c, None)
        else:
            displaced.remove(i)
        spots = _free_spots(b, tiles, occ, lambda q: in_range(src, q))
        if spots:
            best = min(spots, key=lambda p_: (key(Bld(0, b.type, *p_)), p_))
            hit = []
        else:   # displace others: the spot in range whose cells hold the fewest movable buildings
            best, hit = None, None
            free_of_fixed = {c: j for c, j in occ.items() if j in fixed}
            for p_ in _free_spots(b, tiles, free_of_fixed, lambda q: in_range(src, q)):
                q = Bld(0, b.type, *p_)
                hs = sorted({occ[c] for c in q.cells() if c in occ})
                k_ = (len(hs), key(q), p_)
                if hit is None or k_ < (len(hit), key(Bld(0, b.type, *best)), best):
                    best, hit = p_, hs
            if best is None:
                if was:
                    displaced.append(i)
                else:
                    for c in b.cells():
                        occ[c] = i
                return False
        for j in hit:
            for c in L[j].cells():
                occ.pop(c, None)
            displaced.append(j)
        b.x, b.y, b.rot = best
        for c in b.cells():
            occ[c] = i
        fixed.add(i)
    return True


def _replace_displaced(L, occ, displaced, tiles):
    """Every displaced building (largest first) to the free spot nearest where it was; False when one does not fit."""
    for j in sorted(displaced, key=lambda k: -len(L[k].cells())):
        b = L[j]
        ox, oy = b.centre()
        spots = _free_spots(b, tiles, occ)
        if not spots:
            return False
        p_ = min(spots, key=lambda p_: (sum((u - v) ** 2 for u, v in zip(Bld(0, b.type, *p_).centre(), (ox, oy))), p_))
        b.x, b.y, b.rot = p_
        for c in b.cells():
            occ[c] = j
    displaced.clear()
    return True


def _fortress_arrange(L, f, pos, sites, tiles):
    """L with the Iron Fortress L[f] at pos and every build site in `sites` inside its range: a site already in range
    stays; another goes to the free spot in range nearest the Fortress, or, when none is free, to the spot in range
    that displaces the fewest other buildings (never the Fortress or a placed site). Displaced buildings then go to
    the free spot nearest where they were. Returns (layout, sites in range) or None when something does not fit."""
    L = [b.copy() for b in L]
    fort = L[f]
    occ = {c: i for i, b in enumerate(L) for c in b.cells()}
    for c in fort.cells():
        del occ[c]
    fort.x, fort.y, fort.rot = pos
    if not all(c in tiles for c in fort.cells()):
        return None
    fixed = {f}
    displaced = []
    for c in fort.cells():
        j = occ.get(c)
        if j is not None and j not in displaced:
            displaced.append(j)
    for j in displaced:
        for c in L[j].cells():
            occ.pop(c, None)
    for c in fort.cells():
        occ[c] = f
    if not _place_in_range(L, occ, f, sorted(sites, key=lambda k: -len(L[k].cells())), tiles, fixed, displaced):
        return None
    if not _replace_displaced(L, occ, displaced, tiles) or validate(L, tiles):
        return None
    return L, sum(1 for i in sites if in_range(fort, L[i]))


DISTRICT_CORNERS = ("br", "right", "tr", "bl")  # district_arrange's corners: bottom right, right side, top right, ...


def district_group(L):
    """The buildings a district start packs into one block (3 Dec, on the 17:47 layout: "buildings that do
    nothing when bounced (Guild Hall, Clinic, Consulate, Mansion, Adventurer's Guild, Jeweler...) sit in the bounce
    area taking space"; pro layouts put every non-resource building in one solid block to one side): built, inert
    (economy building_model: a bounce does nothing), not a build site, not a harvester or a regrowth booster (their
    range must reach their tiles) and not a house aura (the Veteran's Hut reaches the houses). Stat buildings and the
    stat / any-building auras (Captain's Quarters, Mansion) go together, so their auras keep their targets."""
    bm = model(L)["b"]
    out = []
    for i, b in enumerate(L):
        r = roles(b.type)
        if (b.planned or not bm[i].get("inert") or needs_bp(b) or r.get("resource") or r.get("harvest")
                or r.get("regrow") or r.get("aura") == "house" or r.get("launch")):
            continue
        out.append(i)
    return out


def district_arrange(L, tiles, group, corner="br", fixed=()):
    """L with the buildings `group` (layout indices) packed into one block at `corner` of the owned tiles (br: bottom
    right, tr: top right, bl: bottom left, right: the right-hand columns bottom to top), biggest first, each at the
    spot whose cells sit nearest the corner (Chebyshev distance, then the sum). The one-cell resource tiles are lifted
    first (a full town has no hole for a displaced 2 x 3 building otherwise); a building the block displaces goes to
    the free spot nearest where it was (_replace_displaced), then every lifted tile to the free cell nearest where it
    was. `fixed` never moves. Returns the new layout or None when something does not fit."""
    L = [b.copy() for b in L]
    xs = sorted({x for x, _ in tiles})
    ys = sorted({y for _, y in tiles})
    x0, x1, y0, y1 = xs[0], xs[-1], ys[0], ys[-1]
    asp = (x1 - x0 + 1) / (y1 - y0 + 1)

    def ck(c):
        x, y = c
        dx = (x1 - x) if corner in ("br", "tr", "right") else (x - x0)
        dy = (y - y0) if corner in ("br", "bl", "right") else (y1 - y)
        if corner == "right":
            return (dx, dy)
        return (max(dx, dy * asp), dx + dy * asp)

    gset, keep = set(group), set(fixed)
    liquid = [i for i, b in enumerate(L) if i not in gset and i not in keep and not b.planned
              and roles(b.type).get("resource") and len(b.cells()) == 1]
    lset = set(liquid)
    was = {i: L[i].cells()[0] for i in liquid}
    occ = {c: i for i, b in enumerate(L) for c in b.cells() if i not in gset and i not in lset}
    displaced = []
    for i in sorted(group, key=lambda k: (-len(L[k].cells()), L[k].id)):
        b = L[i]
        best, bk = None, None
        for rot in distinct_rots(b.type):
            for y in ys:
                for x in xs:
                    q = Bld(0, b.type, x, y, rot)
                    cs = q.cells()
                    if not all(c in tiles and (occ.get(c) is None or occ[c] not in keep) for c in cs):
                        continue
                    ks = [ck(c) for c in cs]
                    k_ = (max(ks), sum(k[0] * 100 + k[1] if corner == "right" else k[1] for k in ks), (x, y, rot))
                    if bk is None or k_ < bk:
                        best, bk = (x, y, rot), k_
        if best is None:
            return None
        b.x, b.y, b.rot = best
        for c in b.cells():
            j = occ.get(c)
            if j is not None and j not in displaced:
                displaced.append(j)
                for c2 in L[j].cells():
                    if occ.get(c2) == j:
                        del occ[c2]
        for c in b.cells():
            occ[c] = i
        keep.add(i)
    if not _replace_displaced(L, occ, displaced, tiles):
        return None
    free = {c for c in tiles if c not in occ}
    for i in sorted(liquid, key=lambda k: L[k].id):
        if not free:
            return None
        ox, oy = was[i]
        c = min(free, key=lambda c: ((c[0] - ox) ** 2 + (c[1] - oy) ** 2, c))
        free.discard(c)
        L[i].x, L[i].y = c
        occ[c] = i
    if validate(L, tiles):
        return None
    return L


def _lift_place(L, tiles, moves, fixed=()):
    """Move a group in a full town: lift the one-cell resource tiles, then for each (index, ok, key) of `moves` in
    order put L[index] at the spot (x, y, rot) where ok(Bld) holds whose key(Bld) is smallest, over cells that are free
    or hold buildings outside `fixed` and the ones already placed (those are displaced and go to the free spot nearest
    where they were), then every lifted tile to the free cell nearest where it was. A move with no spot stays home
    when that is free, else it is displaced too. Returns (layout, indices placed) or None when a displaced building
    finds no room."""
    L = [b.copy() for b in L]
    mv = {i for i, _, _ in moves}
    keep = set(fixed)
    liquid = [i for i, b in enumerate(L) if i not in mv and i not in keep and not b.planned
              and roles(b.type).get("resource") and len(b.cells()) == 1]
    lset = set(liquid)
    was = {i: L[i].cells()[0] for i in liquid}
    occ = {c: i for i, b in enumerate(L) for c in b.cells() if i not in mv and i not in lset}
    xs = sorted({x for x, _ in tiles})
    ys = sorted({y for _, y in tiles})
    displaced, placed = [], []
    home = {i: L[i].pos() for i in mv}
    for i, ok, key in moves:
        b = L[i]
        best, bk = None, None
        for rot in distinct_rots(b.type):
            for y in ys:
                for x in xs:
                    q = Bld(0, b.type, x, y, rot)
                    if not all(c in tiles and (occ.get(c) is None or occ[c] not in keep) for c in q.cells()):
                        continue
                    if ok is not None and not ok(q):
                        continue
                    k_ = (key(q), (x, y, rot))
                    if bk is None or k_ < bk:
                        best, bk = (x, y, rot), k_
        if best is None:
            b.x, b.y, b.rot = home[i]
            if all(c in tiles and c not in occ for c in b.cells()):
                for c in b.cells():
                    occ[c] = i
            else:
                displaced.append(i)
            continue
        b.x, b.y, b.rot = best
        for c in b.cells():
            j = occ.get(c)
            if j is not None and j not in displaced:
                displaced.append(j)
                for c2 in L[j].cells():
                    if occ.get(c2) == j:
                        del occ[c2]
        for c in b.cells():
            occ[c] = i
        keep.add(i)
        placed.append(i)
    if not _replace_displaced(L, occ, displaced, tiles):
        return None
    free = {c for c in tiles if c not in occ}
    for i in sorted(liquid, key=lambda k: L[k].id):
        if not free:
            return None
        ox, oy = was[i]
        c = min(free, key=lambda c: ((c[0] - ox) ** 2 + (c[1] - oy) ** 2, c))
        free.discard(c)
        L[i].x, L[i].y = c
    if validate(L, tiles):
        return None
    return L, placed


def hub_arrange(L, tiles, f, sites, fixed=()):
    """Every build site of `sites` that fits into the Iron Fortress L[f]'s range, biggest first, at the spot in range
    nearest the Fortress (_lift_place: the resource tiles are lifted, so a full town makes room); the Fortress and
    `fixed` stay. Returns (layout, sites in range) or None."""
    fort = L[f]
    fx, fy = fort.centre()
    moves = [(i, (lambda q: in_range(fort, q)), (lambda q: (q.centre()[0] - fx) ** 2 + (q.centre()[1] - fy) ** 2))
             for i in sorted(sites, key=lambda k: -len(L[k].cells()))]
    r = _lift_place(L, tiles, moves, set(fixed) | {f})
    if r is None:
        return None
    L2 = r[0]
    return L2, sum(1 for i in sites if in_range(L2[f], L2[i]))


def district_start(start, tiles, base, launch, variant=0, log=print):
    """A district start for the seed rotation (the maintainer's variant, 3 Dec): the district group (district_group) in one
    block at DISTRICT_CORNERS[variant], then the Iron Fortress hub (when its ability is active and the town has build
    sites: the Fortress where it stands or at the fortress_start spot, every build site that fits in its range,
    _fortress_arrange), the resource tiles that broke the range rule packed round their harvesters (pack_layout
    "broken"), and the launch re-tuned (best_launch). Returns (layout, launch, origin text) or None."""
    corner = DISTRICT_CORNERS[variant % len(DISTRICT_CORNERS)]
    group = district_group(start)
    if len(group) < 2:
        return None
    L = district_arrange(start, tiles, group, corner)
    if L is None:
        log(f"district start {corner}: the displaced buildings did not fit")
        return None
    what = f"district {corner}: {len(group)} inert buildings ({sum(len(L[i].cells()) for i in group)} cells) in one block"
    f = fortress_of(L)
    sites = [i for i, b in enumerate(L) if not b.planned and needs_bp(b) and i != f]
    if f is not None and sites:
        r_ = hub_arrange(L, tiles, f, sites, fixed=group)
        if r_ is not None:
            L = r_[0]
            what += f", Iron Fortress at {L[f].pos()[:2]} with {r_[1]} of {len(sites)} build sites in its range"
    pk = pack_layout(L, tiles, mode="broken")
    if pk is not None:
        L = pk[0]
    if validate(L, tiles):
        return None
    ln, _, _ = best_launch(L, tiles, launch, step_tiles=1.0, step_deg=10.0, log=lambda m: None)  # coarse: the search tunes it
    log(f"district start {variant}: {what}; launch re-tuned")
    return L, ln, what


def harvesters_by_res(L):
    """{resource: [layout index, ...]}: the harvesters of each resource built in this stage (repair_pairs' rule), the
    biggest draw (units x weight per second) first, then by index."""
    bm = model(L)["b"]
    out = {}
    for i, b in enumerate(L):
        h = bm[i].get("harv")
        if not b.planned and "harvest" in roles(b.type) and h and h[3] > 0 and h[2]:
            out.setdefault(h[0], []).append(i)
    for res, hs in out.items():
        hs.sort(key=lambda i: (-bm[i]["harv"][1] * bm[i]["harv"][3] / bm[i]["harv"][2], i))
    return out


PACK_RECIPES = (  # (base, mode, spot order) per pack_start variant; mixed_starts skips one whose base is missing
    ("fort0", "all", "near"), ("fort1", "broken", "rows"), ("save", "all", "rows"),
    ("fort0", "broken", "rows"), ("save", "broken", "near"), ("fort1", "all", "near"))


def pack_layout(L0, tiles, mode="all", order="near", fixed=()):
    """L0 with its resource tiles packed round their harvesters (3 Dec: "farms having all the things around
    the farm you can fit, at least eight", "you can put them in a row so the harvest catches it"). Harvesters and
    `fixed` stay put. mode "broken": only the tiles out of every harvester's range move, each into range of its
    resource's main harvester (the biggest draw), else of another; "all": every tile not in its main harvester's
    range moves there while room can be made, the rest as "broken". Spot order "near": nearest the harvester's centre;
    "rows": the harvester's own rows first (|dy|, then |dx|), so the tiles line up along the bounce path. A spot is
    free cells first, else the one displacing the fewest other buildings, which then go to the free spot nearest
    where they were. Returns (layout, tiles moved, tiles still out of range) or None when nothing fits."""
    L = [b.copy() for b in L0]
    occ = {c: i for i, b in enumerate(L) for c in b.cells()}
    hb = harvesters_by_res(L)
    fixed = set(fixed) | {h for hs in hb.values() for h in hs}
    displaced = []

    def keyf(h):
        hx, hy = L[h].centre()
        if order == "rows":
            return lambda q: (abs(q.centre()[1] - hy), abs(q.centre()[0] - hx))
        return lambda q: (q.centre()[0] - hx) ** 2 + (q.centre()[1] - hy) ** 2

    moved = 0
    for res in sorted(hb):
        hs = hb[res]
        ts = [t for t, b in enumerate(L) if not b.planned and roles(b.type).get("resource") == res and t not in fixed]
        if mode == "all":
            for t in ts:
                if in_range(L[hs[0]], L[t]):
                    fixed.add(t)
            for t in ts:
                if t in fixed:
                    continue
                before = L[t].pos()
                if _place_in_range(L, occ, hs[0], [t], tiles, fixed, displaced, keyf(hs[0])):
                    moved += L[t].pos() != before
        for t in ts:
            if t in fixed and t not in displaced:
                continue
            if any(in_range(L[h], L[t]) for h in hs) and t not in displaced:
                fixed.add(t)
                continue
            before = L[t].pos()
            for h in hs:
                if _place_in_range(L, occ, h, [t], tiles, fixed, displaced, keyf(h)):
                    moved += L[t].pos() != before
                    break
    if not _replace_displaced(L, occ, displaced, tiles) or validate(L, tiles):
        return None
    left = [t for t, hs in repair_pairs(L) if not any(in_range(L[h], L[t]) for h in hs)]
    return L, moved, left


def pack_start(start, tiles, base, launch, variant=0, forts=None, log=print):
    """The variant-th harvester-pack start (PACK_RECIPES): its base layout (an Iron Fortress cluster from
    fortress_start, `forts` caches them by variant, or the save) with pack_layout applied (the Fortress and the build
    sites in its range stay). Returns (layout, launch, origin text) or None when the recipe's base is missing or
    nothing fits."""
    if not repair_pairs(start):
        return None
    forts = {} if forts is None else forts
    bname, mode, order = PACK_RECIPES[variant % len(PACK_RECIPES)]
    if bname == "save":
        L0, ln, what = start, full_launch(launch), "the save"
        fixed = ()
    else:
        v = int(bname[-1])
        if v not in forts:
            forts[v] = fortress_start(start, tiles, base, launch, variant=v, log=log)
        if forts[v] is None:
            return None
        L0, ln, what = forts[v]
        f = fortress_of(L0)
        fixed = {f} | {i for i, b in enumerate(L0) if needs_bp(b) and not b.planned and in_range(L0[f], b)}
    r = pack_layout(L0, tiles, mode, order, fixed)
    if r is None:
        log(f"pack start {variant}: no room to pack the resource tiles round their harvesters on {what}")
        return None
    L, moved, left = r
    log(f"pack start {variant}: {what}, {moved} resource tiles packed round their harvesters ({mode}, {order})"
        + ("; still out of range: " + ", ".join(f"{L[t].name} #{L[t].id}" for t in left) if left else
           "; every tile in a harvester's range"))
    return L, ln, f"harvester pack {variant} ({mode}, {order}) on {what}"


def fortress_start(start, tiles, base, launch, variant=0, top=6, log=print):
    """A structured start for the seed rotation when the Iron Fortress's ability is active and the town has build
    sites (2 Dec, harvest 9: the Fortress bounced ~18 times a harvest with only the Shoemaker in range):
    the Fortress near the launch lane (its spots in the bottom six rows, nearest the saved launch x first), every build
    site placed inside its range (_fortress_arrange), and the launch that first hits the Fortress (the --first-hit
    machinery: first_hit_launches on a 0.5-tile, 2-degree grid) scoring best; the search does the rest. Of the `top`
    nearest spots that work, the variant-th best by the search's score (variant 0, 1, ... for different seeds).
    Returns (layout, launch, origin text) or None."""
    f = fortress_of(start)
    sites = [i for i, b in enumerate(start) if not b.planned and needs_bp(b) and i != f]
    if f is None or not sites:
        return None
    launch = full_launch(launch)
    fb = FirstBounce(start, tiles)
    fort = start[f]
    lcol = launch[0] / TILE
    ys = sorted({y for _, y in tiles})[:6]
    cands = []
    for rot in distinct_rots(fort.type):
        for y in ys:
            for x in sorted({x for x, _ in tiles}):
                q = Bld(0, fort.type, x, y, rot)
                if all(c in tiles for c in q.cells()):
                    cx, cy = q.centre()
                    cands.append((abs(cx / TILE - lcol) + 0.5 * cy / TILE, (x, y, rot)))
    cands.sort()
    found = []
    for _, pos in cands:
        r = _fortress_arrange(start, f, pos, sites, tiles)
        if r is None or r[1] < len(sites):
            continue
        L = r[0]
        lns = first_hit_launches(fb, L, tiles, launch, step_tiles=0.5, step_deg=2.0, target=fort.type)
        if not lns:
            continue
        found.append((pos, L, lns))
        if len(found) >= top:
            break
    if not found:
        log("fortress start: no spot near the launch lane takes every build site into range with a launch that "
            "first hits the Fortress")
        return None
    scored = []
    for pos, L, lns in found:
        rust = bool(harvest_sim.RUST["bin"]) and sim_mode()
        fs = None if rust else FastScore(L, tiles, base, launch)
        if fs is not None and not fs.supported:
            continue
        if len(lns) > 40:
            lns = [lns[round(k * (len(lns) - 1) / 39)] for k in range(40)]
        best, bs = None, -math.inf
        for ln in lns:
            if rust:
                s_ = rust_total(L, tiles, base, ln)
            else:
                fs.launch = ln
                s_ = fs.total()
            if s_ > bs:
                best, bs = ln, s_
        scored.append((bs, pos, L, best))
    if not scored:
        return None
    scored.sort(key=lambda r: -r[0])
    bs, pos, L, ln = scored[variant % len(scored)]
    log(f"fortress start {variant}: Iron Fortress #{fort.id} at {pos}, all {len(sites)} build sites in its range, launch "
        f"x {ln[0]:.2f}, {fdlibm.degrees(fdlibm.atan2(ln[1][1], ln[1][0])):.1f} deg first hits it (score {bs:.1f}; "
        f"{len(scored)} spots tried)")
    return L, ln, f"Iron Fortress cluster {variant} (Fortress at {pos[0]},{pos[1]})"


def default_jobs():
    return max(1, (os.cpu_count() or 2) // 2)


WORKER_NICE = 10  # main() sets 0 with --no-nice (layout-now: a search the player waits on runs at normal priority)


def _worker_init():
    try:
        if WORKER_NICE:
            os.nice(WORKER_NICE)  # the search runs on someone's desktop: yield to their own work
    except (AttributeError, OSError):
        pass


class _aim_for:
    """with _aim_for(mode): search in that aim mode (None: as configured); the assessment after it is in the run's own."""

    def __init__(self, mode):
        self.mode = mode

    def __enter__(self):
        self.saved = CONF["opts"]
        if self.mode:
            CONF["opts"] = {**self.saved, "aim": self.mode}

    def __exit__(self, *exc):
        CONF["opts"] = self.saved


def _search_job(start, tiles, base, launch, seconds, seed, iters, assess_bests=False, aim=None, fallback=None):
    """One seed's search (a pool worker's job). A start the search cannot run from (it raises, e.g. no launch passes
    --first-hit) falls back to `fallback` (start, launch): the save; with none, or when that fails too, the seed
    returns its start unscored (-inf). 3 Dec: a SystemExit killed a pool worker and the run waited forever."""
    st = {}
    tries = [(start, launch, "its start")] + ([(fallback[0], fallback[1], "the save")] if fallback else [])
    for i, (s0, l0, what) in enumerate(tries):
        try:
            with _aim_for(aim):
                L, s = search(s0, tiles, base, l0, seconds, seed, iters=iters, stats=st,
                              log=lambda m: print(f"[seed {seed}]{m}", flush=True))
            launch = l0
            break
        except (Exception, SystemExit) as e:
            more = i + 1 < len(tries)
            print(f"[seed {seed}]  FAILED from {what}: {e}; "
                  + ("it starts from the save instead" if more else "this seed returns its start unscored"), flush=True)
            if not more:
                return [b.copy() for b in start], -math.inf, {"error": str(e), "screened": []}
            st = {}
    if assess_bests:  # in the worker process: the searches screen their bests in parallel
        st["screened"] = screen_bests(st.get("bests") or [(L, s, st.get("launch") or launch)], tiles, base)
    return L, s, st


SEED_TIMEOUT_SLACK = 900  # seconds past the budget (x2, for a fallback) a seed may take, screening included


def seed_timeout(seconds, iters):
    """Seconds run_searches waits for one seed before giving up on it (a stuck seed never blocks the final pick)."""
    return (2 * seconds if seconds and not iters else 3600) + SEED_TIMEOUT_SLACK


def run_searches(start, tiles, base, launch, seconds, seeds, jobs=1, iters=None, starts=None, assess_bests=False,
                 aims=None, timeout=None, pick_slack=None, pick_jobs=None):
    """run_searches_only, then with assess_bests each seed's bests screened for the final pick (screen_seeds: every
    seed at once on pick_jobs processes, default every core) into its stats' "screened". pick_slack: the screen
    stops pick_slack seconds after the search budget (or after the searches, with iters); None: no limit."""
    t0 = time.time()
    out = run_searches_only(start, tiles, base, launch, seconds, seeds, jobs, iters, starts, aims, timeout)
    if assess_bests:
        starts = starts or {}
        # stats' "screened" is first the search's count of screen-rejected trials, then the screened rows (below)
        todo = [None if sc == -math.inf or "error" in st else
                (st.get("bests") or [(L, sc, st.get("launch") or starts.get(sd, (start, launch))[1])])
                for sd, (L, sc, st) in zip(seeds, out)]
        t = time.time()
        deadline = None if pick_slack is None else max(t, t0 + (0 if iters else seconds)) + pick_slack
        for (_, _, st), scr in zip(out, screen_seeds(todo, tiles, base, pick_jobs, deadline)):
            if scr is not None:
                st["screened"] = scr
        print(f"final pick: screened {sum(len(st.get('screened') or []) for _, _, st in out)} candidates of "
              f"{sum(1 for x in todo if x is not None)} seeds in {time.time() - t:.1f}s", flush=True)
    return out


def run_searches_only(start, tiles, base, launch, seconds, seeds, jobs=1, iters=None, starts=None, aims=None,
                      timeout=None):
    """One full-budget search per seed, `jobs` at a time in separate processes (jobs 1: in this process, one
    after the other, exactly as before). starts: {seed: (start layout, launch)} for seeds that start elsewhere
    (an earlier plan, a random layout); aims: {seed: aim mode} for seeds that search in another aim mode than the
    run's (their bests are still assessed in the run's). A seed whose start fails falls back to the save, and a seed
    still running past its timeout (seed_timeout; `timeout` overrides it; pool only) returns its start unscored (-inf),
    so the final pick always runs. Returns [(layout, score, stats)] in seed order."""
    starts = starts or {}
    aims = aims or {}
    if ENGINE == "rust":  # every seed's search in one bxp anneal (None: a seed needs Python, all go to Python)
        out = _run_searches_rust(start, tiles, base, launch, seconds, seeds, jobs, iters, starts, aims, timeout)
        if out is not None:
            return out
    if jobs <= 1 or len(seeds) == 1:  # in this process: the same fallback to the save as a pool worker (no timeout)
        out = []
        for k, seed in enumerate(seeds):
            budget = f"{iters} moves" if iters else f"{seconds:.0f}s"
            print(f"search restart {k + 1}/{len(seeds)} (seed {seed}, {budget})", flush=True)
            s0, l0 = starts.get(seed, (start, launch))
            fb = (start, launch) if s0 is not start else None
            out.append(_search_job(s0, tiles, base, l0, seconds, seed, iters, False, aims.get(seed), fb))
        return out
    import multiprocessing as mp
    ctx = mp.get_context("fork" if "fork" in mp.get_all_start_methods() else None)
    n = min(jobs, len(seeds))
    budget = f"{iters} moves" if iters else f"{seconds:.0f}s"
    print(f"search: {len(seeds)} seeds ({seeds[0]}..{seeds[-1]}), {budget} each, {n} processes at nice "
          f"+{WORKER_NICE}", flush=True)
    import time as _time
    wait = seed_timeout(seconds, iters) if timeout is None else timeout
    with ctx.Pool(n, initializer=_worker_init) as pool:
        jobs_ = []
        for s in seeds:
            s0, l0 = starts.get(s, (start, launch))
            fb = (start, launch) if s0 is not start else None
            jobs_.append((s, s0, pool.apply_async(_search_job, (s0, tiles, base, l0, seconds, s, iters, False,
                                                               aims.get(s), fb))))
        # every seed runs at once (n >= seeds) or in waves: one deadline per seed, counted from the run's start
        t0 = _time.monotonic()
        waves = -(-len(seeds) // n)
        out = []
        for s, s0, r in jobs_:
            left = max(1.0, t0 + waves * wait - _time.monotonic())
            try:
                out.append(r.get(timeout=left))
            except mp.TimeoutError:
                print(f"[seed {s}]  TIMED OUT after {waves * wait:.0f}s; this seed returns its start unscored",
                      flush=True)
                out.append(([b.copy() for b in s0], -math.inf, {"error": "timeout", "screened": []}))
            except Exception as e:  # a worker that died: same as a failed seed
                print(f"[seed {s}]  FAILED: {e}; this seed returns its start unscored", flush=True)
                out.append(([b.copy() for b in s0], -math.inf, {"error": str(e), "screened": []}))
        return out  # leaving the with block terminates any worker still running


_STAGE = {"t0": time.time(), "last": time.time()}


def stage_time(label):
    """One 'time:' line per stage of main() (the stage's wall seconds and the total so far), so a run's wall time can
    be read off its log stage by stage (layout_now's summary sums them)."""
    t = time.time()
    print(f"time: {label} {t - _STAGE['last']:.1f}s (total {t - _STAGE['t0']:.1f}s)", flush=True)
    _STAGE["last"] = t


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", choices=["selftest"], help="selftest only")
    ap.add_argument("--save", default=os.path.join(ROOT, "data/save.json"))
    ap.add_argument("--out", default=os.path.join(ROOT, "data/layout-moves.json"))
    ap.add_argument("--seconds", type=float, default=100,
                    help="layout.py's wall budget: the earlier plans, the search, the final pick's screen (at most "
                         f"{SCREEN_RESERVE:g} s, never more than --pick-seconds) and the reports after it (about "
                         f"{REPORT_RESERVE:g} s) all come out of it; a pocket repair or site swap may run "
                         f"{PICK_MIN_REPAIR:g} s each past it (default 100; --search-seconds-only: the search alone)")
    ap.add_argument("--search-seconds-only", action="store_true",
                    help="--seconds is the search's own budget, with the earlier plans before it and the screen "
                         "(--pick-seconds) after it, as before 3 Dec")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-nice", action="store_true",
                    help="search processes keep normal priority (default: nice +10); layout-now passes it")
    ap.add_argument("--restarts", type=int, default=1)
    ap.add_argument("--scaffold", default="")
    ap.add_argument("--plan", default="")
    ap.add_argument("--no-reserve", action="store_true")
    ap.add_argument("--extra-chunk", action="append", default=[])
    ap.add_argument("--name", default="proposed")
    ap.add_argument("--out-dir", default="", help="write the renders (layout-NAME, layout-current) here instead of data/")
    ap.add_argument("--report", action="store_true", help="score the save's layout only")
    ap.add_argument("--assess", default="", metavar="PLAN",
                    help="no search: assess PLAN (a plan.json, its final positions and launch_exact) on this save as "
                         "the final pick does (acceptable = every build site reached, no dead tile, 0 of 12 harvests "
                         "trap a worker) and write it to --out with acceptable, check_score, pocket_text, "
                         "sites_unreached and dead_tiles; exit 1 when it is not acceptable")
    ap.add_argument("--launch-only", action="store_true",
                    help="no moves: the best launch x, aim and worker order for the layout as it stands")
    ap.add_argument("--start-from", default="", help="layout-moves.json whose final positions are the start")
    ap.add_argument("--plan-seconds", type=float, default=30, help="search budget for placing --plan buildings")
    ap.add_argument("--jobs", type=int, default=default_jobs(),
                    help="parallel search processes (default half the cores); with --restarts 1 and jobs > 1 each "
                         "process searches its own seed (seed, seed+1, ...) and the best layout wins")
    ap.add_argument("--iters", type=int, default=0,
                    help="stop each search after N trial moves instead of --seconds (reproducible on any machine)")
    ap.add_argument("--bench", action="store_true",
                    help="run the search only and print trial moves per second and the best score; write nothing")
    ap.add_argument("--lookahead", type=int, default=None,
                    help="value house abilities this many resident levels away, discounted (economy.py)")
    ap.add_argument("--harvests-per-hour", type=float, default=None,
                    help="harvests per hour of play (default: estimated from the save's history, harvest_cadence; "
                         "0.5 when it cannot be)")
    ap.add_argument("--goal", choices=sorted(economy.GOALS), default="build",
                    help="what the player picks before the search: build (construction first, the default: 'build "
                         "should always be built', 2 Dec; build points x4), mixed (the derived values), "
                         "resources (resources first: gold and stone x4); also stone, gold, balanced (= mixed). "
                         "Multiplier --goal-weight (economy.GOALS)")
    ap.add_argument("--site-min-bp", type=float, default=None,
                    help="build first: every scaffold and upgrade in progress must get min(N, points left) build points "
                         "per simulated harvest (default per goal, economy.GOAL_SITE_MIN_BP: build 8, the others 1; 0 "
                         "turns the rule off). The score loses 500 per site x the share it misses; with --known a final "
                         "layout with a site short (or a worker trapped in a pocket) is rejected")
    ap.add_argument("--goal-weight", type=float, default=None, help="value multiplier of the goal (default 4)")
    ap.add_argument("--known", action="append", default=[],
                    help="earlier plans (glob, repeatable; 'auto' = data/now/*/plan.json and data/layout-moves*.json): "
                         "every one that fits this town is scored on this save, the searches start from the best "
                         "(every 3rd from the save), and the result is the best of the searches' last best states "
                         "and the earlier plans by the check score, so it is never below an earlier plan")
    ap.add_argument("--value", action="append", default=[], type=lambda v: (v.split("=")[0], float(v.split("=")[1])),
                    help="override a value in gold equivalents, e.g. kStone=20 or xp=0.2 (repeatable)")
    ap.add_argument("--harvest-model", choices=["sim", "reach"], default="sim",
                    help="score the harvest by simulating it (default) or with the old reach proxy")
    ap.add_argument("--harvest-runs", type=int, default=None, help="simulated harvests per evaluation (default 12)")
    ap.add_argument("--wheat-touch", type=float, default=0.0,
                    help="gold equivalents per hour off the score for each wheat field the simulated harvest never "
                         "touches (default 0: none; e.g. 25 asks for every field to be reached)")
    ap.add_argument("--cover-slot-estimate", action="store_true",
                    help="price cover slots by their measured trap rate (0.0018 trapped runs per run per cell, a whole harvest "
                         "each); off by default since 4 Dec: the exact run counts a trapped worker's real lost harvest")
    ap.add_argument("--dead-penalty", type=float, default=None,
                    help="resource-tile rule (every goal, economy.tile_rule): gold equivalents per hour off the score "
                         "per wheat field, forest or boulder outside every harvester of its kind (when the town has "
                         "one), plus x the share of --dead-min-bounces it misses when no harvester in range drains it "
                         "(default 0 since 4 Dec: a dead tile produces nothing, which production already counts; the rule "
                         "no longer rejects a final layout)")
    ap.add_argument("--dead-min-bounces", type=float, default=None,
                    help="mean bounces (wheat: touches) per harvest a tile no harvester drains needs (default 0.25)")
    ap.add_argument("--fort-site-penalty", type=float, default=None,
                    help=f"fortress hub (default {RULE_DEFAULTS['fort_site_penalty']:g}): gold equivalents per hour off "
                         "per build site out of the active Iron Fortress's range")
    ap.add_argument("--fort-hub-weight", type=float, default=None,
                    help=f"fortress hub (default {RULE_DEFAULTS['fort_hub_weight']:g}): x the value of the build points "
                         "the Fortress could still hand the sites in its range (economy.fortress_hub)")
    ap.add_argument("--inert-bounce-penalty", type=float, default=None,
                    help=f"walls that earn (default {RULE_DEFAULTS['inert_bounce_penalty']:g}): gold equivalents off "
                         "per simulated bounce per harvest on a building whose bounce does nothing")
    ap.add_argument("--frag-penalty", type=float, default=None,
                    help=f"compact (default {RULE_DEFAULTS['frag_penalty']:g}): gold equivalents per hour off per free "
                         "cell that no free 2 x 2 block covers")
    ap.add_argument("--min-first-leg", type=float, default=None,
                    help="the shortest first leg, in tiles from the launcher to the first collision, a launch may have "
                         "(default 0 = off: 3 Dec, a tight first leg is better, since the preview bends at "
                         "the first hit and the aim check can measure both segments)")
    ap.add_argument("--pocket-guard", action="store_true",
                    help="opt-in (off since 3 Dec: no trap veto, the check score prices a trapped worker in): each "
                         "new best gets the pocket check, and one that traps workers often is not recorded")
    ap.add_argument("--no-pocket-guard", action="store_true", help="the default (kept for old command lines)")
    ap.add_argument("--site-job-penalty", type=float, default=None,
                    help="opt-in (default 0): gold equivalents per hour off per Farm/Lumberyard scaffold the harvest "
                         "finishes within 2 harvests that has nothing to harvest once built (economy.site_jobless)")
    ap.add_argument("--aim", choices=["human", "scripted"], default="human",
                    help="which aim the search optimises: human (a player aiming by eye, +-6 degrees, +-half a tile; "
                         "the web app's default) or scripted (the helper aims exactly). Both are reported.")
    ap.add_argument("--aim-deg", type=float, default=None, help="human aim spread in degrees (default 6; with "
                                                                 "--aim-dist normal: the standard deviation)")
    ap.add_argument("--aim-x-tiles", type=float, default=None, help="human launch x spread in tiles (default 0.5)")
    ap.add_argument("--aim-dist", choices=["uniform", "normal"], default=None, help="human aim spread shape")
    ap.add_argument("--no-screen", action="store_true",
                    help="score every trial on all the score's simulated harvests (no 3-run screen first)")
    ap.add_argument("--no-reuse", action="store_true",
                    help="simulate every run of every trial again (no run-by-run reuse; for benchmarks)")
    ap.add_argument("--screen-z", type=float, default=None, help="screen margin in RMS screen errors (default 2)")
    ap.add_argument("--px-per-tile", type=float, default=None,
                    help="screen pixels per tile in the harvest view, for the aim report's cursor error (default 78)")
    ap.add_argument("--first-hit", default="", metavar="TYPE",
                    help="only launches whose exact aim first bounces on a building of this type, e.g. kHauntedHouse "
                         "(the search moves buildings under the same rule)")
    ap.add_argument("--district-seeds", type=int, default=0, metavar="N",
                    help="start N of the seeds that would start from the save from a district start instead (the "
                         "inert buildings in one block at a corner, the Iron Fortress hub, tiles packed, launch "
                         "re-tuned: district_start; corners br, right, tr, bl). Default 0 until tools/bench_towns.py "
                         "shows no town worse")
    ap.add_argument("--strategy-seeds", action="store_true",
                    help="engine-rs's seed source (engine-rs/engine/src/seeds.rs) picks each seed's start and launch "
                         "(bxp caps strategy_seeds; with an older bxp a note and the usual starts)")
    ap.add_argument("--funnel-seeds", type=int, default=FUNNEL_SEEDS_DEFAULT, metavar="N",
                    help="N extra seeds start from a funnel (zones.rs funnel_start): a lane with the Gold Mines at its mouth and "
                         f"the resource tiles along its walls (default {FUNNEL_SEEDS_DEFAULT}; on top of all the others)")
    ap.add_argument("--topfree-seeds", type=int, default=TOPFREE_SEEDS_DEFAULT, metavar="N",
                    help="N extra seeds start from a top block (zones.rs topfree_start): the empty cells gathered along the top "
                         f"edge, the buildings packed below (default {TOPFREE_SEEDS_DEFAULT}; on top of all the others)")
    ap.add_argument("--zone-seeds", type=int, default=ZONE_SEEDS_DEFAULT, metavar="N",
                    help="N extra seeds, after the usual ones, start from a zoned start engine-rs builds from scratch "
                         "(zones.rs; caps zone_seeds): Fortress lane, harvester fields, one inert block; each gets a "
                         f"search thread on top of --jobs (default {ZONE_SEEDS_DEFAULT}; 0: the old seed mix only)")
    ap.add_argument("--polish-seeds", type=int, default=POLISH_SEEDS_DEFAULT, metavar="N",
                    help="N extra seeds that start from the save's own layout and launch and anneal at a low temperature "
                         f"(local moves; bxp caps seed_temp), a search thread each on top of --jobs (with --jobs "
                         f"at every core, as layout-now.sh on the game PC, the zoned and polish seeds' threads share the "
                         f"cores and each timed seed makes fewer moves; default {POLISH_SEEDS_DEFAULT}; 0: none)")
    ap.add_argument("--save-starts", type=int, default=SAVE_STARTS_MIN, metavar="N",
                    help=f"at least N seeds search from the save's own layout, polish seeds included, whatever the "
                         f"Fortress hub and district seeds take; extra seeds are added when the mix holds fewer "
                         f"(engine-rs; default {SAVE_STARTS_MIN})")
    ap.add_argument("--scripted-runs", type=int, default=None, metavar="N",
                    help="simulated harvests per evaluation of the search's score in scripted aim (economy opts "
                         "scripted_runs, default 8; the noise study, 3 Dec)")
    ap.add_argument("--check-every", type=int, default=0, metavar="N",
                    help="each search re-checks its best state on the 64-run check at most every N trial moves and hands "
                         "back the check-best as one more candidate (bxp opts check_every; default 0: off)")
    ap.add_argument("--polish-temp", type=float, default=POLISH_TEMP[0], metavar="T",
                    help=f"the polish seeds' starting temperature (default {POLISH_TEMP[0]:g}; the others start at 30)")
    ap.add_argument("--ruin", type=float, default=RUIN_DEFAULT["ruin_p"], metavar="P",
                    help="share of the zoned seeds' trial moves that ruin a rectangle and recreate it by role "
                         f"(zones.rs ruin_move; caps ruin; the other seeds never; default {RUIN_DEFAULT['ruin_p']:g})")
    ap.add_argument("--block-move", type=float, default=RUIN_DEFAULT["block_p"], metavar="P",
                    help="share of the zoned seeds' trial moves that move a group of inert buildings as one piece "
                         f"(zones.rs block_move; caps ruin; default {RUIN_DEFAULT['block_p']:g})")
    ap.add_argument("--no-trap-rules", action="store_true",
                    help="the search's score without the trap check and cover slots (engine-rs opts trap_bounces, "
                         "cover_slot_share; the final pick keeps both)")
    ap.add_argument("--no-sequence", action="store_true",
                    help="no in-game move sequence (the default with --aim scripted: the save writer applies the final "
                         f"positions); human aim tries randomised orders for at most {SEQUENCE_SECONDS:g} s")
    ap.add_argument("--pick-seconds", type=float, default=PICK_SLACK,
                    help=f"the final pick (screening the seeds' bests, pocket repair, site swap) ends this many seconds "
                         f"after the search budget (default {PICK_SLACK:g}; 0: no limit)")
    ap.add_argument("--pick-jobs", type=int, default=0,
                    help="processes screening the seeds' bests for the final pick (default every core)")
    ap.add_argument("--engine", choices=["rust", "python"], default=None,
                    help=f"search engine (default {DEFAULT_ENGINE}; rust needs engine-rs built and every scoring rule the "
                         "run uses ported (`bxp caps`), else it falls back to python and says why): rust runs every "
                         "seed's search in one engine-rs process (`bxp anneal`, --jobs threads, the same seed gives the "
                         "same plan); the final pick, pocket check and reports stay in Python")
    ap.add_argument("--fps", type=float, default=None,
                    help="the player's frame rate (the monitor's refresh rate with VSync on, the default: the harvest "
                         "takes one step per frame; notes/frame-rate.md); wins over --frame-rate. Default: --frame-rate's, "
                         "else each engine's own (engine-rs 240)")
    ap.add_argument("--frame-jitter", type=float, default=None,
                    help="frame time spread, each frame (1 / fps) x (1 + this x u), u in [-1, 1) (default: --frame-rate's, "
                         "else each engine's own)")
    ap.add_argument("--frame-dt", type=float, default=None, metavar="SECS",
                    help="a fixed frame time (Unity's Time.captureDeltaTime set for the harvest, helper/fixeddt.py): "
                         "every simulated frame exactly this long, no jitter, no missed vsyncs; wins over --fps")
    ap.add_argument("--one-run", choices=["auto", "on", "off"], default="auto",
                    help="score each candidate on ONE exact harvest (the game's f32 physics, the fixed frame time, the Gold "
                         "Mine's mean): 5x the trial moves. auto (default): scripted aim with --frame-dt only; hand aim and any "
                         "other harvest keep the several-run score. notes/deterministic-mode.md")
    ap.add_argument("--aim-not-written", action="store_true",
                    help="one-run scoring when the helper cannot write the planned aim into the game (an unknown game build: it "
                         "clicks): the search confirms its bests on other stocks and the pick is checked on 64 harvests")
    ap.add_argument("--no-one-run-check", action="store_true",
                    help="with one-run scoring: no comparison with the 64-harvest check on the final pick")
    ap.add_argument("--frame-rate", default="", metavar="FILE",
                    help="the helper's frame rate: a saved /api/status (or `python3 -m helper status`) JSON, or its "
                         "frame_rate object ({fps, jitter, source}); fps null = unknown")
    ap.add_argument("--launch-secs", type=float, default=None,
                    help="town seconds from the save to the launch: the summary's harvest ranges then use the tiles' "
                         "stock at launch (harvest_sim.project_stock) instead of the idle model's typical stock")
    ap.add_argument("--offline-secs", type=float, default=0.0,
                    help="of --launch-secs, how many the game spends closed and passes as offline time on reload "
                         "(tiles regrow, harvesters stand still), e.g. the save writer's restart")
    ap.add_argument("--staff", default="", help="TYPE=CHAR: who works a planned workstation, e.g. kGoldMine=kRecaller "
                                                "(default: the idle character whose absence costs the harvest least)")
    a = ap.parse_args()
    if a.out_dir:  # create it now, not after the search: a missing folder used to crash the final write
        os.makedirs(a.out_dir, exist_ok=True)
    if a.site_min_bp is None:
        a.site_min_bp = economy.GOAL_SITE_MIN_BP[a.goal]
    if a.out:  # the plan and the --out-dir files go into folders that may not exist yet (3 Dec: a crash at the end)
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    load_save(a.save)
    set_frame_rate(a.fps, a.frame_jitter, a.frame_rate)
    if a.frame_dt is not None:
        set_frame_dt(a.frame_dt)
    ho = {"harvest_model": a.harvest_model, "goal": a.goal, "site_min_bp": a.site_min_bp}
    if a.cmd == "selftest":  # the selftests pin their own configurations (balanced values, no build-first rule)
        ho.update(goal="balanced", site_min_bp=0)
    if a.goal_weight is not None:
        ho["goal_weight"] = a.goal_weight
    hph_src = "--harvests-per-hour"
    if a.harvests_per_hour is None and a.cmd != "selftest":
        a.harvests_per_hour, hph_src = harvest_cadence(SAVE)
    if a.harvest_runs:
        if a.harvest_runs < MIN_SCORE_RUNS and a.cmd != "selftest":
            print(f"note: --harvest-runs {a.harvest_runs} raised to {MIN_SCORE_RUNS}: a layout is never scored on fewer "
                  f"simulated harvests (one trapped worker swings a score taken on a few)", flush=True)
            a.harvest_runs = MIN_SCORE_RUNS
        ho["harvest_runs"] = a.harvest_runs
    if a.scripted_runs:
        ho["scripted_runs"] = max(a.scripted_runs, 1)
    if a.check_every:
        ho["check_every"] = a.check_every
    if a.wheat_touch:
        ho["wheat_touch"] = a.wheat_touch
    if a.dead_penalty is not None:
        ho["dead_penalty"] = a.dead_penalty
    if a.dead_min_bounces is not None:
        ho["dead_min_bounces"] = a.dead_min_bounces
    if a.site_job_penalty is not None:
        ho["site_job_penalty"] = a.site_job_penalty
    if a.cmd != "selftest":
        ho["pocket_guard"] = a.pocket_guard and not a.no_pocket_guard
        # the search's own score (engine-rs): a trapped worker's lift left out, cover slots penalised (as the pick)
        ho["trap_bounces"] = 0 if a.no_trap_rules else TRAP_BOUNCES
        # the cover-slot estimate is off (4 Dec): one exact run shows a trapped worker itself (--cover-slot-estimate: on)
        ho["cover_slot_share"] = SLOT_PENALTY_SHARE if a.cover_slot_estimate and not a.no_trap_rules else 0.0
        ho["min_first_leg"] = a.min_first_leg or 0.0
        for k in RULE_KEYS:
            v = getattr(a, k)
            ho[k] = RULE_DEFAULTS[k] if v is None else v
    ho["aim"] = a.aim
    if a.px_per_tile:
        ho["px_per_tile"] = a.px_per_tile
    if a.no_screen:
        ho["screen"] = False
    if a.no_reuse:
        ho["reuse"] = False
    if a.screen_z is not None:
        globals()["SCREEN_Z"] = a.screen_z
    if a.aim_deg is not None:
        ho["aim_deg"] = a.aim_deg
    if a.aim_x_tiles is not None:
        ho["aim_x"] = a.aim_x_tiles * TILE
    if a.aim_dist:
        ho["aim_dist"] = a.aim_dist
    if a.first_hit:
        if a.first_hit not in B:
            raise SystemExit(f"--first-hit: unknown building type {a.first_hit}")
        ho["first_hit"] = a.first_hit
    configure(lookahead_levels=a.lookahead, harvests_per_hour=a.harvests_per_hour, values=dict(a.value), **ho)
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    global ENGINE, WORKER_NICE
    if a.no_nice:
        WORKER_NICE = 0
    globals()["STRATEGY_SEEDS"] = a.strategy_seeds
    ENGINE, why = pick_engine(a.engine)
    if why and a.cmd != "selftest":
        _rust_fallback(why)
    if ENGINE == "rust" and not a.bench:  # engine-rs's; Python searches several runs
        set_one_run(a.one_run, check=not a.no_one_run_check, written=not a.aim_not_written)
    elif a.one_run == "on":
        raise SystemExit("--one-run on: only engine-rs scores one exact run")
    print(f"search engine: {ENGINE}" + (f" ({why})" if why else "")
          + (f" (benchmark, {RUST_GAP_ENV}=1: without the rules {', '.join(RUST_GAP)}; not a plan to use)"
             if ENGINE == "rust" and RUST_GAP else ""), flush=True)
    if ENGINE == "rust":
        use_rust_spread(lambda m: print(m, flush=True))
        use_rust_checks()
    gw = economy.opts_with(CONF["opts"])["goal_weight"]
    print(f"harvests per hour: {a.harvests_per_hour:.2f} ({hph_src}); goal: {a.goal}"
          + (f" ({economy.GOAL_LABEL[a.goal]} valued x{gw:g})" if economy.GOALS[a.goal] else ""), flush=True)
    launch = launch_params()
    stage_time("setup")
    base, start, tiles, late = build_start(a)
    LAUNCH_AT.clear()
    if a.launch_secs is not None:
        LAUNCH_AT.update(secs=int(a.launch_secs), offline=int(a.offline_secs))
        CONF["opts"]["launch_stock"] = harvest_sim.project_stock(base, SAVE, int(a.launch_secs), int(a.offline_secs))
    plan = bool(late) or any(b.planned for b in start if b.id >= 2000)
    if sim_mode():  # staff every Gold Mine without a worker (built or planned) first: it changes the crew
        assign_staff(start, tiles, launch, a.staff)
    if plan:  # planned buildings join the main search (stage 2)
        if late:
            print("note: no room at the start for " + ", ".join(late) + "; placed after the search if room is made")
    txt, _, _ = report(base, tiles, base, launch, "current (save)")
    print(txt, flush=True)
    stage_time("start and the current layout's report")
    if a.report:
        return
    if a.assess:
        plan = json.load(open(a.assess))
        L, why = plan_layout(start, plan, tiles)
        if L is None:
            raise SystemExit(f"--assess {a.assess}: {why}")
        ln = plan_launch(plan, full_launch(launch))
        fa = assess(L, tiles, base, ln)
        print(f"{'OK ' if fa['ok'] else 'NO '} check {fa['check']:.1f}; sites unreached {fa['sites_unreached']}, "
              f"unlocks open {fa['unlock_open']}, dead tiles {fa['n_dead']}; {fa['pocket']}", flush=True)
        plan.update(acceptable=fa["ok"], check_score=fa["check"], pocket_text=fa["pocket"],
                    sites_unreached=fa["sites_unreached"], dead_tiles=fa["dead"], aim_mode=aim_mode(), goal=a.goal)
        json.dump(plan, open(a.out, "w"), indent=1, default=str)
        print("wrote", a.out)
        sys.exit(0 if fa["ok"] else 1)
    if a.launch_only:
        bl, bv, v0 = best_launch(base, tiles, launch)
        hc0, hc1 = harvest_check(base, tiles, launch), harvest_check(base, tiles, bl)
        print(f"launch as saved: {launch_info(launch)}: {v0:.1f} gold equivalents per harvest")
        print(f"best launch:     {launch_info(bl)}: {bv:.1f}")
        for nm, h in (("as saved", hc0), ("best", hc1)):
            print(f"  64 independent harvests, {nm}: " + ", ".join(f"{k} {v:.1f}" for k, v in h["collected"].items())
                  + f", build points {h['bp']:.1f}, gold {h['gold']:.1f}; never-touched wheat: "
                  + (", ".join(h["unreached_wheat"]) or "none"))
        aim_md, aim_d = aim_report(base, tiles, bl)
        print(aim_md)
        json.dump({"save": paths.rel(a.save, ROOT), "aim_mode": aim_mode(), "as_saved": launch_info(launch),
                   "best": launch_info(bl), "launch_exact": launch_exact(bl),
                   "value_per_harvest": {"as_saved": v0, "best": bv}, "check_as_saved": hc0, "check_best": hc1,
                   "aim": aim_d, "frame_dt": FRAME["dt"]}, open(a.out, "w"), indent=1, default=str)
        print("wrote", a.out)
        return
    best, best_s = None, -1e18
    launch_best = launch
    known, pick, seed_rows = None, None, []
    kept_current = False
    if not a.bench and (a.seconds > 0 or a.iters):
        # always (3 Dec: a run without --known took the best raw score, unassessed: 6 of 12 runs trapped a worker):
        # the save's own layout is a row even with no earlier plan, so the final pick (rules, pockets, repair) runs
        known = known_plans(start, tiles, base, launch, a.known, exclude=[a.out], jobs=a.pick_jobs or None,
                            retune=False)
        stage_time(f"earlier plans ({len(known)} fit)")
    if a.seconds <= 0 and not a.iters:
        best, best_s = [b.copy() for b in start], total_score(start, tiles, base, launch)[0]
    else:
        runs = a.restarts if a.restarts > 1 or a.jobs <= 1 else a.jobs
        seeds = [a.seed + k for k in range(runs)]
        mix = mixed_starts(seeds, known, start, tiles, launch, base) if known else {}
        starts = {sd: (L, ln) for sd, (L, ln, _) in mix.items()}
        # 3 Dec: the script can do anything a player can and aim precisely, so a scripted plan is never
        # below the human-aim one: in scripted aim the last seed searches in human aim, and its bests are assessed
        # (and picked from) in scripted aim with the rest
        aims = {}
        if aim_mode() == "scripted" and not a.bench:
            if len(seeds) < 2:
                seeds.append(seeds[-1] + 1)
                if known:
                    mix = mixed_starts(seeds, known, start, tiles, launch, base)
                    starts = {sd: (L, ln) for sd, (L, ln, _) in mix.items()}
            aims[seeds[-1]] = "human"
        # at least SAVE_STARTS_MIN seeds search from the player's own layout (director 21:5x, 3 Dec: on the 21:29 save
        # the hub seeds took 2 save starts and --district-seeds 4 the other 3, so none did): the polish seeds count
        # (they are extra, so nothing takes them); without them the last save starts stay with the save
        polish_n = a.polish_seeds if ENGINE == "rust" and not STRATEGY_SEEDS and not a.bench else 0
        save_sd = [sd for sd in seeds if sd not in aims and mix.get(sd, (0, 0, ""))[2] == "the save"]
        takeable = save_sd[:max(0, len(save_sd) - max(0, a.save_starts - max(polish_n, 0)))]
        HUB_SEEDS.clear()
        if (ENGINE == "rust" and not STRATEGY_SEEDS and fortress_of(start) is not None
                and any(needs_bp(b) and not b.planned for b in start) and rust_caps().get("named_seeds")):
            for sd in takeable[:2]:
                HUB_SEEDS[sd] = "hub"
                mix[sd] = (start, mix[sd][1], f"Iron Fortress hub {len(HUB_SEEDS) - 1} (engine-rs seeds.rs; the save if it "
                                              "does not fit)")
        if a.district_seeds and known:  # district starts (the maintainer's variant, 3 Dec) on seeds that start from the save
            dist_sd = [sd for sd in takeable if sd not in HUB_SEEDS][:a.district_seeds]
            if len(dist_sd) < a.district_seeds:
                print(f"note: --district-seeds {a.district_seeds}: only {len(dist_sd)} seeds start from districts: "
                      f"{len(save_sd)} seeds would start from the save, the Fortress hub took {len(HUB_SEEDS)} and "
                      f"--save-starts kept {len(save_sd) - len(takeable)} with the save", flush=True)
            for k, sd in enumerate(dist_sd):
                r_ = district_start(start, tiles, base, launch, variant=k, log=lambda m: print(m, flush=True))
                if r_ is not None:
                    mix[sd] = r_
                    starts[sd] = (r_[0], r_[1])
        ZONE_SEEDS.clear()
        if ENGINE == "rust" and not STRATEGY_SEEDS and not a.bench and a.zone_seeds > 0 and rust_caps().get("zone_seeds"):
            # extra seeds after the old mix's (zones2, 3 Dec): replacing the save seeds lost town-1741-reference and
            # pickbest; added on top, every old seed searches exactly as before, so the final pick (a best over all
            # rows) never has fewer candidates than the old mix had
            nxt = max(seeds) + 1
            for k in range(a.zone_seeds):
                sd = nxt + k
                seeds.append(sd)
                ZONE_SEEDS[sd] = "zone"
                mix[sd] = (start, full_launch(launch),
                           f"zoned start {k} (engine-rs zones.rs; the save if it does not fit)")
                starts[sd] = (mix[sd][0], mix[sd][1])
        elif a.zone_seeds > 0 and ENGINE == "rust" and not STRATEGY_SEEDS and not a.bench:
            print("note: --zone-seeds: this bxp has no zoned starts (caps zone_seeds); "
                  "the seeds start as before", flush=True)
        if ENGINE == "rust" and not STRATEGY_SEEDS and not a.bench and a.funnel_seeds > 0 and rust_caps().get("funnel_seeds"):
            nxt = max(seeds) + 1
            for k in range(a.funnel_seeds):
                sd = nxt + k
                seeds.append(sd)
                ZONE_SEEDS[sd] = "funnel"
                mix[sd] = (start, full_launch(launch), f"funnel start {k} (engine-rs zones.rs; the save if it does not fit)")
                starts[sd] = (mix[sd][0], mix[sd][1])
        if ENGINE == "rust" and not STRATEGY_SEEDS and not a.bench and a.topfree_seeds > 0 and rust_caps().get("topfree_seeds"):
            nxt = max(seeds) + 1
            for k in range(a.topfree_seeds):
                sd = nxt + k
                seeds.append(sd)
                ZONE_SEEDS[sd] = "topfree"
                mix[sd] = (start, full_launch(launch), f"top block start {k} (engine-rs zones.rs: the empty cells along the top; "
                                                        f"the save if it does not fit)")
                starts[sd] = (mix[sd][0], mix[sd][1])
        POLISH_SEEDS.clear()
        if ENGINE == "rust" and not STRATEGY_SEEDS and not a.bench and a.polish_seeds > 0:
            # extra seeds after the others: the save's own layout and launch, annealed at a low temperature; every other
            # seed searches exactly as before (the final pick ranks a superset)
            t0 = max(a.polish_temp, POLISH_TEMP[1])
            nxt = max(seeds) + 1
            for k in range(a.polish_seeds):
                sd = nxt + k
                seeds.append(sd)
                POLISH_SEEDS[sd] = (t0, POLISH_TEMP[1])
                mix[sd] = (start, full_launch(launch), f"the save, polished (local moves at temperature {t0:g} down to "
                                                        f"{POLISH_TEMP[1]:g}; polish seed {k})")
                starts[sd] = (mix[sd][0], mix[sd][1])
            if not rust_caps().get("seed_temp"):
                print("note: --polish-seeds: this bxp has no per-seed temperature (caps seed_temp; rebuild it: "
                      "tools/build_engine.sh); the polish seeds search from the save at the usual temperature", flush=True)
        SAVE_EXTRA.clear()
        if ENGINE == "rust" and not STRATEGY_SEEDS and not a.bench:
            # the floor keeps save starts but the mix can hold fewer than it asks (earlier plans fill the first slots,
            # few jobs, --polish-seeds 0; review of #120): add extra seeds from the save, each with its own thread
            have = sum(1 for sd in seeds if sd not in aims and mix.get(sd, (0, 0, ""))[2].startswith("the save"))
            nxt = max(seeds) + 1
            for k in range(max(0, a.save_starts - have)):
                sd = nxt + k
                seeds.append(sd)
                SAVE_EXTRA.add(sd)
                mix[sd] = (start, full_launch(launch), f"the save (extra seed {k}: --save-starts {a.save_starts})")
                starts[sd] = (mix[sd][0], mix[sd][1])
        if ONE_RUN["on"]:
            stock = (f"the stock projected for the coming harvest ({LAUNCH_AT['secs']} s after the save, {LAUNCH_AT['offline']} of "
                     f"them closed)" if ONE_RUN["written"] and LAUNCH_AT and rust_caps().get("launch_stock") else
                     "each tile's median stock (no --launch-secs)")
            print(f"one-run scoring: each layout on one exact harvest at the planned aim (the game's f32 physics, "
                  f"{FRAME['dt']!r} s frames, {stock}); "
                  + ("the aim is written, so no confirmations: the pick ranks by that one run" if ONE_RUN["written"] else
                     f"the final pick ranks every candidate by its exact scores on {ONE_RUN_DRAWS} stocks"), flush=True)
        a.ruin, a.block_move = min(max(a.ruin, 0.0), 0.5), min(max(a.block_move, 0.0), 0.5)  # leave normal moves
        RUIN["ruin_p"], RUIN["block_p"] = a.ruin, a.block_move
        if ZONE_SEEDS and (a.ruin or a.block_move) and not rust_caps().get("ruin"):
            print("note: --ruin / --block-move: this bxp has no ruin-and-recreate moves (caps ruin); the search runs "
                  "without them", flush=True)
        for sd, (L, ln, origin) in mix.items():
            if sd in aims:
                mix[sd] = (L, ln, origin + f", searched in {aims[sd]} aim")
            print(f"seed {sd} starts from {mix[sd][2]}", flush=True)
        if not STRATEGY_SEEDS:  # (with strategy seeds every start comes from bxp's seed source)
            n_save = sum(1 for sd in seeds if sd not in aims and mix.get(sd, (0, 0, ""))[2].startswith("the save"))
            print(f"seeds from the save's own layout: {n_save}, not counting human-aim seeds (at least {a.save_starts} "
                  f"wanted)", flush=True)
        if os.environ.get("LAYOUT_STARTS_ONLY"):  # scripts/test-save-starts.sh: the seeds' starts, no search
            return
        stage_time("search starts")
        retune_job = start_retune(start, tiles, base, launch) if known and sim_mode() else None
        t_wall = time.time()
        # rust-search-2, 3 Dec (the game PC, 120 s loop run: 23 s earlier plans + 120 s search + 18 s screen): the
        # budget is wall time to the final pick, so the search gets what the earlier plans and the screen leave
        search_s, slack = a.seconds, a.pick_seconds
        if not a.iters and not a.search_seconds_only and not a.bench:
            slack = min(a.pick_seconds, SCREEN_RESERVE) if a.pick_seconds else 0  # 0: no limit, as before
            search_s = max(10.0, a.seconds - (t_wall - _STAGE["t0"]) - (slack or SCREEN_RESERVE) - REPORT_RESERVE)
            print(f"search: {search_s:.1f}s of the {a.seconds:g} s budget ({t_wall - _STAGE['t0']:.1f} s before it, "
                  f"{slack:g} s for the screen and {REPORT_RESERVE:g} s for the reports after it)", flush=True)
        results = run_searches(start, tiles, base, launch, search_s, seeds, a.jobs, a.iters or None, starts,
                               assess_bests=bool(known), aims=aims, pick_slack=slack or None,
                               pick_jobs=a.pick_jobs or None)
        # the final pick's repairs end with the screen's budget, pick_seconds after the search budget (at least
        # PICK_MIN_REPAIR s each when they run); 3 Dec: this was taken after the screen had used the slack, so the
        # repairs got a second pick_seconds (the game PC: 17.6 s screen + 16.1 s pocket repair after a 120 s search)
        pick_end = None if not slack else (t_wall + search_s if not a.iters else time.time()) + slack
        t_wall = time.time() - t_wall
        if retune_job is not None:
            # a timed run waits until the pick's deadline; --iters and no-limit runs wait for it (reproducible), at
            # most RETUNE_WAIT_MAX s (a worker that died never answers)
            finish_retune(retune_job, known, start, log=lambda m: print(m, flush=True),
                          timeout=RETUNE_WAIT_MAX if a.iters or pick_end is None else max(2.0, pick_end - time.time()))
        stage_time("search and the screen of its bests")
        best_l = launch
        ENGINES_RAN.update(st.get("engine", "python") for _, _, st in results)
        for L, s, st in results:
            if s > best_s:
                best, best_s, best_l = L, s, st.get("launch") or launch
        launch_best = best_l
        if a.bench:
            n = sum(st["iters"] for _, _, st in results)
            per = [st["iters"] / max(st["seconds"], 1e-9) for _, _, st in results]
            on = (f"{min(a.jobs, runs)} thread(s) of one bxp anneal" if engines_ran() == "rust"
                  else f"{min(a.jobs, runs)} process(es)")
            print(f"bench: {runs} search(es) on {on}, {t_wall:.1f}s wall: {n} trial moves "
                  f"= {n / t_wall:.0f}/s in total, {sum(per) / len(per):.0f}/s per search; "
                  f"best {best_s:.1f} (scores {', '.join(f'{s:.1f}' for _, s, _ in results)})", flush=True)
            return
        if known:
            rows = []
            print(f"per seed (score = the search's own; check = {'the one exact run' if exact_aim() else '64 harvests over the aim spread'}, per hour; acceptable "
                  "= every build site reached, no pocket):", flush=True)
            for sd, (L, s, st) in zip(seeds, results):
                origin = st.get("origin") or (mix[sd][2] if sd not in ZONE_SEEDS else
                                              "the save (its named start does not fit this town)")  # review of #167
                scr = st.get("screened") or []
                for r in scr:
                    r["label"] = f"seed {sd} (from {origin}): score {r['score']:.1f}"
                    r["start_kind"] = start_kind(origin)
                rows += scr
                s0 = total_score(mix[sd][0], tiles, base, mix[sd][1])[0]
                okc = [r["check"] for r in scr if r["ok"]]
                seed_rows.append({"seed": sd, "start": origin, "start_score": s0, "best_score": s,
                                  "best_check": max((r["check"] for r in scr), default=None),
                                  "best_ok_check": max(okc) if okc else None,
                                  "screened": len(scr), "acceptable": len(okc)})
                if os.environ.get("LAYOUT_DUMP_SEEDS"):  # diagnostics: each seed's screened bests, positions and rows
                    os.makedirs(os.environ["LAYOUT_DUMP_SEEDS"], exist_ok=True)
                    json.dump({"seed": sd, "origin": origin, "best_score": s, "rows": [
                        {**{k: v for k, v in r.items() if k not in ("layout", "launch") and not callable(v)
                            and isinstance(v, (int, float, str, bool, type(None), list, dict))},
                         "final": [{"id": b.id, "pos": [b.x, b.y, b.rot], "planned": b.planned} for b in r["layout"]],
                         "launch_json": _launch_json(r["launch"])} for r in scr]},
                        open(os.path.join(os.environ["LAYOUT_DUMP_SEEDS"], f"seed-{sd}.json"), "w"), default=str)
                print(f"  seed {sd}: from {origin}: start {s0:.1f} -> best {s:.1f}; {len(okc)} of {len(scr)} screened "
                      f"bests acceptable" + (f", best acceptable check {max(okc):.1f}" if okc else ""), flush=True)
            for r in known:
                rows.append({**r, "label": f"earlier: {r['path']}",
                             "start_kind": "current layout, unsearched" if r["path"].startswith("current (save)") else "earlier plan, unsearched"})
            one_run_scores(rows, tiles, base)
            next_harvest_scores(rows, tiles, base)
            pick, acceptable = pick_final(rows, tiles)
            stage_time("final pick")
            if not acceptable:  # pocket repair on the best candidates that keep every rule but the pocket one
                fh_ = first_hit_target()  # skip rows pick_final drops (--first-hit, --min-first-leg)
                cands = sorted((r for r in rows if r["n_dead"] == 0 and r["sites_unreached"] == 0
                                and r["unlock_open"] == 0 and r["trapped"]
                                and (not launch_rules_on() and not fh_
                                     or FirstBounce(r["layout"], tiles).ok(r["layout"], r["launch"], fh_))),
                               key=lambda r: (r["trapped"], -r["check"]))
                t_end = time.time() + POCKET_REPAIR_SECONDS
                if pick_end is not None:
                    t_end = min(t_end, max(pick_end, time.time() + PICK_MIN_REPAIR))
                print(f"pocket repair: {min(len(cands), POCKET_REPAIR_ROWS)} candidates keep every rule but trap a "
                      f"worker; up to {t_end - time.time():.0f} s", flush=True)
                fixed = []
                for r in cands[:POCKET_REPAIR_ROWS]:
                    if time.time() >= t_end:
                        break
                    print(f" {r['label']}: pocket runs {r['trapped']}, check {r['check']:.1f}", flush=True)
                    got = pocket_repair(r["layout"], tiles, base, r["launch"], t_end,
                                        log=lambda m: print(m, flush=True))
                    if got is not None:
                        L2, a2 = got
                        fixed.append({**{k: v for k, v in r.items() if k not in ("one_run", "launched", "one_detail", "next_mean", "tie_top")}, **a2, "layout": L2,
                                      "label": r["label"] + " + pocket repair"})
                if fixed:
                    rows = rows + fixed
                    one_run_scores(rows, tiles, base)
                    next_harvest_scores(rows, tiles, base)
                    pick, acceptable = pick_final(rows, tiles)
                stage_time("pocket repair")
            if pick is not None and acceptable and any("harv_built" in m for m in model(pick["layout"])["b"]):
                t_end = time.time() + SITE_SWAP_SECONDS
                if pick_end is not None:
                    t_end = min(t_end, max(pick_end, time.time() + PICK_MIN_REPAIR))
                print(f"site swap on the pick (up to {t_end - time.time():.0f} s):", flush=True)
                got = site_swap(pick["layout"], tiles, base, pick["launch"], t_end, log=lambda m: print(m, flush=True))
                if got:
                    swapped = [{**{k: v for k, v in pick.items() if k not in ("one_run", "launched", "one_detail", "next_mean", "tie_top")}, **a2, "layout": L2,
                                "label": pick["label"] + " + site swap"} for L2, a2, _ in got]
                    rows = rows + swapped
                    one_run_scores(rows, tiles, base)
                    next_harvest_scores(rows, tiles, base)
                    pick, acceptable = pick_final(rows, tiles)
                stage_time("site swap")
            write_candidates(rows, pick, a.out)
            one_run_net(pick, rows, tiles=tiles)
            start_kind_report(rows, pick, town=os.environ.get("BXP_TOWN"))
            INCOME.clear()
            INCOME.update(income_report(pick, rows))
            if pick is None:
                raise SystemExit(f"NO PLAN: every candidate, the save's own layout included, traps a worker in a pocket "
                                 f"at the {aim_mode()} aim's error ({len(rows)} candidates); nothing is written")
            best, launch_best = [b.copy() for b in pick["layout"]], pick["launch"]
            kept_current = pick["label"] in ("earlier: current (save)", "earlier: current (save), re-tuned launch")
            if kept_current:
                print(f"kept the current layout: nothing the searches found beats it on the final pick "
                      f"({pick['label'][len('earlier: '):]}, check {pick['check']:.1f})", flush=True)
            best_s = total_score(best, tiles, base, launch_best)[0]
    if plan:  # phase 2: place what did not fit at the start in the room left, then optimise only the planned ones
        nid = 2100
        for t in late:
            b = place_free(best, tiles, t, nid)
            nid += 1
            if b is None:
                print(f"note: no room left for planned {B[t]['name']}")
            else:
                best.append(b)
        if sim_mode():
            assign_staff(best, tiles, launch_best, a.staff)
        ids = {b.id for b in best if b.planned}
        print(f"stage-2 placement of {len(ids)} planned buildings", flush=True)
        if ids:  # nothing planned fitted (a full town): no stage-2 search (src/layout.ts skips it the same way)
            st2 = {}
            best, best_s = search(best, tiles, base, launch_best, a.plan_seconds, a.seed + 99,
                                  log=lambda m: print(m, flush=True), movable=ids, stats=st2)
            launch_best = st2.get("launch") or launch_best
        else:
            print("note: no planned building found room, so the layout is the main search's (tools/buy_next.py weighs "
                  "making room, buying land or not building)", flush=True)
    probs = validate(best, tiles)
    if probs:
        raise SystemExit("search ended without a valid layout: " + "; ".join(probs[:5]))
    if sim_mode() and any(b.type == harvest_sim.HUT for b in best):
        import gatherer_hut  # the search held each hut's direction fixed: aim it again on the final layout
        gatherer_hut.retune_aims(best, tiles, log=lambda m: print(m, flush=True))
    stage_time("stage 2 and validation")
    txt, r1, r2 = report(best, tiles, base, launch_best, "proposed")
    print(txt, flush=True)
    stage_time("the proposal's report")
    seq_error = None
    try:
        if a.no_sequence or aim_mode() == "scripted":  # the helper aims and the save writer moves: nobody follows steps
            raise RuntimeError("not sequenced (" + ("--no-sequence" if a.no_sequence else "scripted aim") + ")")
        steps = sequence(base, best, tiles, seconds=SEQUENCE_SECONDS)
        replay_check(base, steps, best, tiles)
        print(f"move sequence: {len(steps)} steps ({sum(s['parking'] for s in steps)} to parking), replay check OK")
    except RuntimeError as e:  # a full town can leave no free cell to park in: keep the layout, say so plainly
        steps, seq_error = [], str(e)
        print(f"note: no in-game move sequence for this layout ({e}); the plan has its final positions, which "
              "scripts/br-write-layout.sh writes into the save directly", flush=True)
    stage_time("move sequence")
    odir = a.out_dir or os.path.join(ROOT, "data")
    os.makedirs(odir, exist_ok=True)
    stem = os.path.join(odir, f"layout-{a.name}")
    open(stem + ".txt", "w").write(render_txt(best, tiles, launch_best, f"Layout '{a.name}'") + "\n" + txt + "\n")
    m = r1["metrics"]
    render_png(best, tiles, stem + ".png", launch_best,
               f"{a.name}: workstation tiles {m['ws_cover']}, VH aura {m['aura_house']}, first hit {m['first_hit']}")
    if not a.extra_chunk:
        render_png(base, tiles, os.path.join(odir, "layout-current.png"), launch, "current (save)")
        open(os.path.join(odir, "layout-current.txt"), "w").write(
            render_txt(base, tiles, launch, "Layout 'current' (save)"))
    stage_time("pictures")
    aim_md, aim_d = aim_report(best, tiles, launch_best, build_all=bool(r2)) if sim_mode() else ("", None)
    stage_time("aim report")
    scores = {}
    if sim_mode():
        for mode in ("human", "scripted"):
            with aim_as(mode):
                scores[mode] = total_score(best, tiles, base, launch_best)[0]
    helper = None
    if sim_mode():  # the helper aims exactly: its own best launch near launch_best, never scored below a person
        h = helper_launch(best, tiles, base, launch_best, human=scores["human"])
        helper = {"launch": launch_info(h["launch"]), "launch_exact": launch_exact(h["launch"]), "score": h["score"],
                  "given": h["given"]}
        print(f"by hand: {scores['human']:.1f}; with the helper aiming: {h['score']:.1f} at x {h['launch'][0]:.4f}, "
              f"{fdlibm.degrees(fdlibm.atan2(h['launch'][1][1], h['launch'][1][0])):.3f} degrees "
              f"({h['given']:.1f} at the by-hand launch)", flush=True)
    stage_time("scores in both aims and the helper's launch")
    pockets = {}
    if sim_mode():
        pockets = {"current": pocket_check(base, tiles, launch), "proposed": pocket_check(best, tiles, launch_best)}
        for k_, v_ in pockets.items():
            print(f"pocket check, {k_}: {v_['text']}", flush=True)
    rules = {}
    if sim_mode():  # the resource-tile rule; what the Iron Fortress gives (the 64-harvest check's runs / 16 logged runs)
        for k_, L_, ln_ in (("current", base, launch), ("proposed", best, launch_best)):
            with checking():
                r_ = relations(L_, tiles, ln_)
            rows_ = tile_rows(L_, r_)
            dead_ = [d for d in rows_ if not d["ok"]]
            fc_ = fortress_check(L_, tiles, ln_)
            st_ = stone_text(L_, ((r_.get("harvest") or {}).get("collected") or {}).get("kStone", 0.0),
                             CONF["opts"].get("launch_stock"))
            fsp_ = free_space(L_, tiles)
            sf_ = tile_shortfall(rows_)
            rules[k_] = {"dead": dead_, "tiles": rows_, "fortress": fc_, "stone": st_, "free_space": fsp_,
                         "shortfall": sf_}
            for x_ in sf_:
                print(f"tiles this search found no spot for, {k_}: {x_['text']}", flush=True)
            print(f"stone, {k_}: {st_}", flush=True)
            print(f"{fsp_['text']} ({k_})", flush=True)
            print(f"resource tiles, {k_}: {tiles_text(rows_)}", flush=True)
            print(f"tiles breaking the rule, {k_}: " + (", ".join(f"{d['name']} #{d['id']} at ({d['x']},{d['y']})"
                                                                  for d in dead_) or "none"), flush=True)
            if fc_:
                print(f"fortress, {k_}: {fc_['text']}", flush=True)
    stage_time("pocket checks, tile rule, fortress, stone, free space")
    out = {"save": paths.rel(a.save, ROOT), "score": best_s, "aim_mode": aim_mode(), "scores": scores, "helper": helper,
           "pocket": pockets, "first_hit": first_hit_target(), "sequence_error": seq_error,
           "launch_exact": launch_exact(launch_best), "aim": aim_d, "staff": CONF["opts"].get("staff") or {},
           "one_run": ONE_RUN["report"] if ONE_RUN["on"] else None, "income": dict(INCOME) or None,   # one-run scoring's pick and its 64-harvest check
           "frame": {"fps": FRAME["fps"], "jitter": FRAME["jitter"]},  # the frame rate it was scored at (None: engine-rs's default)
           "frame_dt": FRAME["dt"],   # the fixed frame time the plan was scored at (None: the measured frame rate)
           "hut_aim": CONF["opts"].get("hut_aim") or {}, "launch_x_world": m["launch_x"],
           "launch_aim": list(launch[1]), "launch": launch_info(launch_best),
           "rotation_note": "r_presses = clockwise R presses from the building's rotation at that step "
                            "(save Rotation counts clockwise 0..3; direction of R in game not yet confirmed)",
           "moves": steps,
           "final": [{"id": b.id, "name": b.name, "type": b.type, "pos": [b.x, b.y, b.rot], "planned": b.planned}
                     for b in best],
           "goal": a.goal, "goal_weight": economy.opts_with(CONF["opts"])["goal_weight"],
           "harvests_per_hour": a.harvests_per_hour, "harvests_per_hour_source": hph_src,
           "dead_tiles": (rules.get("proposed") or {}).get("dead"), "tiles": (rules.get("proposed") or {}).get("tiles"),
           "tile_shortfall": (rules.get("proposed") or {}).get("shortfall"),
           "fortress": (rules.get("proposed") or {}).get("fortress"), "rules_current": rules.get("current")}
    if known:
        fa = assess(best, tiles, base, launch_best)
        cs = fa["check"]
        kb = known[0]
        out["check_score"] = cs
        out["acceptable"] = fa["ok"]
        out["sites"] = fa["sites"]
        out["sites_short"] = fa["sites_short"]
        out["sites_unreached"] = fa["sites_unreached"]
        out["unlock_open"] = fa["unlock_open"]
        out["pocket_text"] = fa["pocket"]
        out["site_min_bp"] = a.site_min_bp
        out["pick"] = pick["label"] if pick else None
        out["kept_current"] = kept_current
        for srow in fa["sites"]:
            print(f"site {srow['name']} #{srow['id']} ({srow['state'][1:].lower()}): {srow['bp']:.1f} build points per "
                  f"harvest (needs {srow['req']:g}), {srow['left']} left -> "
                  + (f"{srow['harvests']} harvest(s)" if srow["harvests"] else "never"), flush=True)
        out["known_best"] = {"path": kb["path"], "score": kb["score"], "check_score": kb["check"], "ok": kb["ok"],
                             "trapped": kb["trapped"], "sites_short": kb["sites_short"], "n_dead": kb["n_dead"],
                             "sites_unreached": kb["sites_unreached"], "sites": kb["sites"],
                             "launch_exact": launch_exact(kb["launch"]),
                             "final": [{"id": b.id, "type": b.type, "pos": [b.x, b.y, b.rot], "planned": b.planned}
                                       for b in kb["layout"]]}
        out["known"] = [{"path": r["path"], "score": r["score"], "check_score": r["check"], "ok": r["ok"],
                         "trapped": r["trapped"], "sites_short": r["sites_short"], "n_dead": r["n_dead"],
                         "sites_unreached": r["sites_unreached"]} for r in known]
        out["seeds"] = seed_rows
        print(f"check score ({CHECK_RUNS} harvests, {aim_mode()} aim spread): proposed {cs:.1f}, best earlier plan "
              f"{kb['check']:.1f} ({kb['path']})" + ("" if cs >= kb["check"] - 1e-9 or not kb["ok"] else "  BELOW (planned "
                                                                        "stage-2 placement changed it)"), flush=True)
    stage_time("final assessment")
    out["engine"] = engines_ran()
    out["frame_rate"] = dict(FRAME)
    if RUST_GAP and "rust" in ENGINES_RAN:
        out["engine_rules_gap"] = list(RUST_GAP)
    print(f"search engine used: {out['engine']}", flush=True)
    json.dump(out, open(a.out, "w"), indent=1)
    if aim_md:
        open(os.path.splitext(a.out)[0] + "-aim.md", "w").write(aim_md)
    md = os.path.splitext(a.out)[0] + ".md"
    open(md, "w").write(summary_md(base, best, tiles, launch, steps, launch_best, aim_md)
                        + "".join(f"\nPocket check, {k_}: {v_['text']}.\n" for k_, v_ in pockets.items())
                        + "".join(f"\nResource tiles, {k_}: {tiles_text(v_['tiles'])}.\n"
                                  + (f"\nFortress, {k_}: {v_['fortress']['text']}.\n" if v_["fortress"] else "")
                                  for k_, v_ in rules.items()))
    stage_time("plan files")
    print("wrote", a.out, md, stem + ".txt", stem + ".png")


# BXP_SCRIPTED_SPREAD=rust: every score in this process takes engine-rs's scripted spread (use_rust_spread), as a run on
# the Rust engine does; parity_check --engines rust sets it for its Python subprocesses (buy_next.py)
if os.environ.get("BXP_SCRIPTED_SPREAD") == "rust":
    use_rust_spread(log=lambda m: None)
    use_rust_checks()

if __name__ == "__main__":
    main()
