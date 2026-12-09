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

The search is engine-rs's one search (`bxp one-search`: the helper's and the website's, its pick included); this
script passes it the arguments and reports and draws its pick (its own search and final pick went on 8 Dec).

Options: --seconds N (the one search's budget, default 100; 0: no search, the save's layout reported), --seed S,
--jobs J (searches side by side, default half the cores: seeds S..S+J-1), --iters N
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
import platform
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
    harvest_sim.RUST.update(save=SAVE_PATH, obj=SAVE)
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

# engine-rs's (score.rs MOVE_COST, STAGE2_WEIGHT, W), for the planner's and the adapter's labels; the score is engine-rs's
W = {"has_entry": 5.0, "launch_reach": 2.0, "launch_first": 1.5, "launch_row0": 0.5, "wall_exposed": 0.2, "empty_in_field": -0.05}
MOVE_COST = 0.2             # per building moved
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


def sim_mode():
    return economy.opts_with(CONF["opts"]).get("harvest_model", "sim") == "sim"


# ---------------------------------------------------------------- staffing (who works which building)
#
# A launch may carry a staffing as its 4th item: ((building id, CharType or None), ...), only what differs from the
# save (engine-rs staffing.rs: the search's staffing moves). engine-rs scores a launch with it (score.rs town_of: the
# 4th item of _launch_json); town_as / staffed only serve the plan's who-works-where report (plan_staffing).

_STAFF_TOWNS = {}


def staffed_save(save, staff):
    """The save with those buildings worked by those characters, as the game's assign dialog leaves it (Rust
    Town::with_staff)."""
    key = (id(save), staff)
    hit = _STAFF_TOWNS.get(key)
    if hit is not None and hit[0] is save:
        return hit[1]
    want = dict(staff)
    named = {c for c in want.values() if c}
    blds = [{**b, "worker_char": want[b["id"]]} if b["id"] in want
            else {**b, "worker_char": None} if b.get("worker_char") in named else b for b in save["buildings"]]
    job = {c: bid for bid, c in want.items() if c}
    types = {b["id"]: b["type"] for b in save["buildings"]}
    chars = []
    for c in save["chars"]:
        if c["type"] in job:
            c = {**c, "state": "kWorking", "worker_building_id": job[c["type"]],
                 "worker_building_type": types.get(job[c["type"]])}
        elif c.get("worker_building_id") in want:
            c = {**c, "state": "kIdle", "worker_building_id": None, "worker_building_type": None}
        chars.append(c)
    out = {**save, "buildings": blds, "chars": chars}
    if len(_STAFF_TOWNS) > 256:
        _STAFF_TOWNS.clear()
    _STAFF_TOWNS[key] = (save, out)  # both kept, so neither id is reused
    return out


def launch_staff(launch):
    """The launch's staffing, () without one."""
    return tuple(launch[3]) if launch is not None and len(launch) > 3 and launch[3] else ()


class town_as:
    """`with town_as(launch):` SAVE and CONF opts 'staff' as the launch's staffing has them. The values stay the save's
    own (one value scale for every staffing)."""

    def __init__(self, launch):
        self.staff = launch_staff(launch)

    def __enter__(self):
        global SAVE
        self.saved = None
        if self.staff and SAVE is not None:
            self.saved = (SAVE, CONF["opts"])
            ids = {bid for bid, _ in self.staff}
            SAVE = staffed_save(SAVE, self.staff)
            CONF["opts"] = {**CONF["opts"], "staff": {k: c for k, c in (CONF["opts"].get("staff") or {}).items()
                                                      if k not in ids}}

    def __exit__(self, *exc):
        global SAVE
        if self.saved is not None:
            SAVE, CONF["opts"] = self.saved


def staffed(fn):
    """Decorator: run fn(.., launch, ..) in the town as its launch's staffing has it."""
    import functools
    import inspect
    pos = list(inspect.signature(fn).parameters).index("launch")

    @functools.wraps(fn)
    def run(*a, **kw):
        ln = kw["launch"] if "launch" in kw else a[pos]
        if not launch_staff(ln):
            return fn(*a, **kw)
        with town_as(ln):
            bare = (ln[0], ln[1], ln[2])
            if "launch" in kw:
                kw = {**kw, "launch": bare}
            else:
                a = (*a[:pos], bare, *a[pos + 1:])
            return fn(*a, **kw)
    return run


def worker_map(save):
    return {b["id"]: b.get("worker_char") or None for b in save["buildings"]}


@staffed
def _staffing_after(L, launch):
    workers = worker_map(SAVE)
    for bid, c in (CONF["opts"].get("staff") or {}).items():
        if not workers.get(bid):
            workers[bid] = c
    bmask = sum(1 << i for i, b in enumerate(L) if not b.planned)
    return workers, [w["char"] for w in stage_crew(L, bmask, launch)]


def plan_staffing(L, launch):
    """(staffing {building id: CharType or None}, changes [{id, type, name, from, to}], crew [CharType in launch order])
    of a plan: the save writer's and the page's (engine-rs staffing::plan_json)."""
    before = worker_map(SAVE)
    after, crew = _staffing_after(L, launch)
    jobs, changes = {}, []
    for b in L:
        if b.planned or b.id not in before:
            continue
        c0, c1 = before[b.id], after.get(b.id)
        if not (c0 or c1):
            continue
        jobs[str(b.id)] = c1
        if c0 != c1:
            changes.append({"id": b.id, "type": b.type, "name": b.name, "from": c0, "to": c1})
    return jobs, changes, crew


def plan_staff(plan):
    """A plan's staffing as a launch's 4th item (what differs from this save), or () when it has none, or when it does
    not fit this save any more (a building or character gone, a character in two places)."""
    st = plan.get("staffing") or {}
    before = worker_map(SAVE)
    chars = {c["type"]: c for c in SAVE["chars"]}
    out = {}
    for k, c in st.items():
        bid = int(k)
        if bid not in before:
            return ()
        if c and (c not in chars or c == "kInfluencer" or not available_char(SAVE, chars[c])
                  or chars[c].get("state") not in ("kIdle", "kWorking")):
            return ()
        if before[bid] != c:
            out[bid] = c
    after = {**before, **out}
    who = [c for c in after.values() if c]
    return tuple(sorted(out.items())) if len(who) == len(set(who)) else ()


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


def helper_exact():
    """The helper aims (scripted) and scores one exact run: nothing is sampled, in the scores or the reports."""
    return exact_aim() and aim_mode() == "scripted"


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
    check score is how layouts from different searches and earlier plans are compared (the pick, engine-rs keep.rs)."""

    def __enter__(self):
        self.saved = CONF["opts"]
        if not helper_exact():  # helper aim: no check of several runs, ever (9 Dec)
            CONF["opts"] = {**self.saved, "check_runs": CHECK_RUNS}

    def __exit__(self, *exc):
        CONF["opts"] = self.saved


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


RULE_KEYS = ("fort_site_penalty", "fort_hub_weight", "inert_bounce_penalty", "frag_penalty")
# layout.py's command-line defaults for the rules of 3 Dec (economy's are 0, so a bare configure() and the
# engines' parity fixtures score as before): fortress hub at the tile rule's strength (400 per site out of range,
# the potential at its full build-point value), 1 gold equivalent per inert bounce (a staffed Gold Mine bounce mines
# 1..bonus gold: about half of one), 30 per free cell no 2 x 2 building fits
# 0 since 4 Dec (Director's decision): the score is real income per hour; these terms stand for no loss the harvest
# itself does not already show (an inert bounce's time is missing from production; a dead tile produces nothing)
RULE_DEFAULTS = {"fort_site_penalty": 0.0, "fort_hub_weight": 0.0, "inert_bounce_penalty": 0.0, "frag_penalty": 0.0}


def values():
    """(values in gold equivalents per unit, why: {rows, items, run_gold_h}), engine-rs's (score.rs values: the town now, what it needs, --value)."""
    key = ("v", id(SAVE), json.dumps([CONF["opts"], CONF["values"]], sort_keys=True, default=str))
    v = _CACHE.get(key)
    if v is None:
        tiles, base, launch = owned_tiles(), town_from_save(), launch_params()
        a = _score_ask("values", base, tiles, base, launch)
        v = _CACHE[key] = a["values"], a.get("why")
    return v


def _score_ask(what, L, tiles, base, launch, **kw):
    """engine-rs's answer about one layout under CONF's options (`bxp sim` score request; inside checking(): the 64-harvest
    check's harvests)."""
    req = _rust_request(tiles, base, launch, 0, 0)
    for k in ("seconds", "iters", "movable", "tune_launch", "keep_bests", "keep_clean", "jobs", "progress_s", "seeds"):
        req.pop(k)
    req["opts"].update(deterministic=exact_aim(), reuse=False)  # helper aim: the one exact run (#167)
    req["layout"] = _blds_json(L)
    if harvest_sim.RUST["obj"] is not SAVE:  # (a save set in memory, not load_save's file)
        req["save"] = SAVE
    req.update(what=what, **kw)
    return harvest_sim.rust_score(req)


def reached_mask(L, tiles, build_all=False):
    """Bit mask of the buildings with a cell in or next to the open harvest area (playfield)."""
    field, _ = playfield(occupancy(L, build_all), tiles)
    out = 0
    for i, b in enumerate(L):
        if (build_all or not b.planned) and any(
                c in field or (c[0] + 1, c[1]) in field or (c[0] - 1, c[1]) in field or (c[0], c[1] + 1) in field
                or (c[0], c[1] - 1) in field for c in b.cells()):
            out |= 1 << i
    return out


def _rel(L, tiles, build_all, r):
    """`bxp sim`'s relations of one stage as Python reads them (masks as ints, the harvest under "harvest")."""
    eco = dict(r["economy"])
    eco["tile_gd"] = {i: tuple(g) for i, g in enumerate(eco["tile_gd"]) if g}
    eco["per_src"] = {k: v for k, v in eco["per_src"] or []}
    eco["per_tile"] = eco["per_tile"] or []
    rel = {"reach": {k: v for k, v in r["reach"]}, "metrics": r["metrics"], "economy": eco, "model": model(L),
           "active": [(k, sum(1 << j for j in h)) for k, h in r["active"]], "reached": reached_mask(L, tiles, build_all)}
    if r["harvest"]:
        rel["harvest"] = eco["harvest"] = r["harvest"]
    return rel


def relations(layout, tiles, launch, build_all=False, V=None, harvest=True):
    """Everything the reports need about one stage of a layout, engine-rs's (score.rs relations). V False: rates only, no
    value. harvest False: the town without its harvest."""
    return _rel(layout, tiles, build_all, _score_ask("relations", layout, tiles, layout, launch, build_all=build_all,
                                                     no_value=V is False, no_harvest=not harvest)["r1"])


def moved(layout, base):
    bp = {b.id: set(b.cells()) for b in base}
    return [b for b in layout if not b.planned and b.id in bp and bp[b.id] != set(b.cells())]


def total_score(L, tiles, base, launch):
    """(score, relations, the planned stage's relations or None), engine-rs's."""
    a = _score_ask("total", L, tiles, base, launch)
    return a["score"], _rel(L, tiles, False, a["r1"]), _rel(L, tiles, True, a["r2"]) if a["r2"] else None


SCREEN_Z = 2.0       # full evaluation when the screen estimate is within SCREEN_Z x RMS screen error of acceptance
KEEP_BESTS = 40      # best states a search keeps for the final pick (the last ones it found)
KEEP_CLEAN = 20      # ... and the last best ones with no tile breaking the resource-tile rule
                         # searches x 40 bests took 244 s of a 120 s search's 364 s (3 Dec, nothing acceptable)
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


# ---------------------------------------------------------------- incremental scoring for the search


# ---------------------------------------------------------------- search (simulated annealing, time-boxed)


def launch_range(tiles):
    """Launch x range (world units): over the bottom row's columns."""
    y0 = min(y for _, y in tiles)
    cols = [x for x, y in tiles if y == y0]
    return (min(cols) - 0.45) * TILE, (max(cols) + 0.45) * TILE


def full_launch(launch):
    """(x, aim, order) with the save's worker order filled in."""
    order = crew_order(launch) or tuple((SAVE or {}).get("char_worker_order") or ())
    return (launch[0], tuple(launch[1]), order, *launch[3:])


AIM_MIN_DEG, AIM_MAX_DEG = 20.0, 160.0  # the game clamps the harvest aim to 20-160 degrees (0 = right, 90 = up)
# The launch x a player can walk the launcher to by hand (engine-rs sim.rs WALK_X; notes/harvest-aim.md "What a player can
# reach"). A launch written into the save (the helper, the site's new save) stands at any x on the bottom row and stays
# there while the player aims, so only --walk-to-launch (nothing writes the launch) keeps a hand-aim plan within it.
WALK_X = (18.5625, 25.3125)


def start_launch(launch, tiles):
    """The launch a search in this aim mode starts from (engine-rs anneal.rs run_seed: reachable_launch(full_launch(launch),
    sim::start_launch_range)): the x on the bottom row, in hand aim clamped into WALK_X, the aim into 20-160 degrees. Its
    start and the current layout's row are scored there (redfilter, 4 Dec: hand-aim seeds "ended below their start"
    because the start was scored at the helper's x 15.8). A hand-aim search starts inside WALK_X even when the launch is
    written (the helper, the site's new save) and may then move anywhere on the row (sim::aim_launch_range; only
    --walk-to-launch keeps it within WALK_X): the game starts the harvest at a written x and only a walked step clamps
    it (BasePlayer.MyUpdate; notes/harvest-aim.md "What a player can reach"). Starting at the save's own launch outside
    WALK_X lost 6-12 % on town-1613 (both seeds, 4 Dec)."""
    x, aim, order = full_launch(launch)
    lo, hi = launch_range(tiles)
    if aim_mode() == "human" and max(lo, WALK_X[0]) <= min(hi, WALK_X[1]):
        lo, hi = max(lo, WALK_X[0]), min(hi, WALK_X[1])
    a = fdlibm.atan2(aim[1], aim[0])
    c = min(max(a, fdlibm.radians(AIM_MIN_DEG)), fdlibm.radians(AIM_MAX_DEG))
    return (min(max(x, lo), hi), tuple(aim) if c == a else (fdlibm.cos(c), fdlibm.sin(c)), order)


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
    """The idle character (not working a workstation, not in `taken`) whose absence from the harvest costs least in gold
    equivalents (engine-rs sim.rs pick_staff). Returns (char, table)."""
    a = _score_ask("pick_staff", L, tiles, L, launch, taken=sorted(taken))
    return a["char"], [tuple(r) for r in a["rows"]]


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


# ---------------------------------------------------------------- the red aim preview

PREVIEW_RED_Y = -0.5  # BallPreview.SetAimDirWorker: a first hit below this, on a face looking straight down, is red


def preview_red(hit_y, nx, ny):
    """Whether the game disables the launch: its aim preview is red (BallPreview.SetAimDirWorker, GameAssembly 0x6ACCE733:
    the first raycast hit below world y -0.5 on a face whose normal looks straight down, normal y < 0 and |normal x| <= 0.1,
    constants -0.5 and 0.1 read from the DLL) and BaseMgr.LaunchWorkers returns without launching while
    BallPreview._isEnabled is false. SetAimDirWorker runs every frame before the launch test, so no click, key or memory
    write fires such an aim (proven live 4 Dec, notes/aim-write.md). A game limit, like the 20-160 degree clamp."""
    return hit_y < PREVIEW_RED_Y and ny < 0 and abs(nx) <= 0.1


class FirstBounce:
    """What the first worker's ray hits first at a launch's exact aim (harvest_sim.raycast_pack; no harvest), every
    resource tile holding something."""

    def __init__(self, L, tiles, bmask=None):
        self.tiles, self.key = tiles, None
        self.bmask = sum(1 << i for i, b in enumerate(L) if not b.planned) if bmask is None else bmask

    def _ray(self, L, launch):
        key = tuple(b.pos() for b in L)
        if self.key != key:  # (a grid of launches on one layout packs it once)
            f = harvest_sim.Field(L, self.tiles, SAVE, stage_mask=self.bmask, opts={"staff": CONF["opts"].get("staff")})
            P = harvest_sim.pack(f, [])
            alive = [1 if P.kind[i] in (1, 2) and (P.res[i] == 0 or P.held[i] > 0) else 0 for i in range(P.n)]
            self.key, self.P, self.alive = key, P, alive
        P, alive = self.P, self.alive
        ax, ay = launch[1]
        an = math.sqrt(ax * ax + ay * ay)
        return P, ay / an, harvest_sim.raycast_pack(P, alive, launch[0], P.player_y, ax / an, ay / an, 1e9)

    def hits(self, L, launch):
        """The type of the first building the ray hits, or None (a wall, nothing)."""
        h = self._ray(L, launch)[2]
        return None if h is None or h[3] < 0 else L[h[3]].type

    def red(self, L, launch):
        """True when the game will not launch it: its aim preview is red (preview_red)."""
        P, sy, h = self._ray(L, launch)
        return h is not None and preview_red(P.player_y + sy * h[0], h[1], h[2])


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
    """What the Iron Fortress gives one harvest of this stage: `runs` simulated harvests (run_many with its event log:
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


# 3 Dec: NO trap veto ("Even if a worker gets trapped and it scores much higher, that layout is better
# surely?"): the final pick ranks by the check score (64 harvests over the measured spread), which already prices what
# trapped runs lose. Only a trap that LIFTS the score (a worker stuck on an uncapped earner) is ranked without that
# lift (assess: trap_runs -> check_pick, #63). The pocket check's trap rate, workers held, seconds and their cost are
# printed per candidate so the trade is visible.


def tidy(L, tiles, base, launch, log=print):
    """The tidy pass (TIDY, --tidy): engine-rs tidy.rs through `bxp anneal`'s tidy request, the same code the helper's and
    the website's search (layout::search) run after their pick (director, 8 Dec: one search for everything; no search
    logic in Python). TIDY seeds tidy searches of TIDY iters moves from L at `launch` (0 iters: the report only).
    Returns [(layout, launch, search score, text)] of the searches that changed the layout, best first; the engine's
    whole answer (its stranded report, movable ids, faults of L and of each result) is kept in TIDY["last"]. The caller
    keeps a result only when its one exact run beats the layout's own and it keeps every rule (engine-rs tidy.rs)."""
    import subprocess
    import tempfile
    TIDY["last"] = None
    if not rust_caps().get("tidy"):
        log("  tidy: this bxp has no tidy (caps tidy): rebuild engine-rs; skipped")
        return []
    req = _rust_request(tiles, base, launch, 0, TIDY["iters"], jobs=min(TIDY["seeds"], TIDY["jobs"]))
    req.update(tidy=True, start=_blds_json(L),
               tidy_seeds=[TIDY_SEED + k for k in range(TIDY["seeds"])] if TIDY["iters"] else [])
    with tempfile.TemporaryDirectory(prefix="bxp-") as td:
        p = os.path.join(td, "tidy.json")
        with open(p, "w") as fh:
            json.dump(req, fh, default=str)
        q = subprocess.run([RUST_BIN, "anneal", "--request", p], cwd=ROOT, capture_output=True, text=True)
    if q.returncode:
        log(f"  tidy: bxp failed ({q.returncode}): {q.stderr[-300:]}")
        return []
    res = TIDY["last"] = json.loads(q.stdout.strip().splitlines()[-1])["result"]
    log(f"  tidy: {res['stranded']}; {TIDY['seeds'] if TIDY['iters'] else 0} searches of {TIDY['iters']} moves "
        f"(engine tidy.rs), {len(res['movable'])} buildings movable")
    out = []
    for r in res["results"]:
        L2 = [b.copy() for b in L]
        for b, (x, y, rot) in zip(L2, r["layout"]):
            b.x, b.y, b.rot = x, y, rot
        out.append((L2, launch, r["score"], f"tidy seed {r['seed']}: {r['moved']} buildings moved; {r['stranded']}"))
    return out


def _num(v):
    """A number from engine-rs's JSON: null is -inf (a launch the game refuses scores -inf there; JSON has no infinity)."""
    return -math.inf if v is None else v


def best_launch(L, tiles, launch, step_tiles=0.25, step_deg=5.0, runs=None, log=print):
    """Launch x, aim and worker order that give the most harvest value on layout L as it stands (engine-rs sim.rs
    best_launch: a grid, local refinement, order swaps). Returns (launch, value, value of the given launch)."""
    a = _score_ask("best_launch", L, tiles, L, launch, step_tiles=step_tiles, step_deg=step_deg, runs=runs)
    for line in a["log"]:
        log(line)
    return _launch_of(a["launch"]), _num(a["value"]), _num(a["given"])


def helper_launch(L, tiles, base, launch, human=None):
    """The best launch for the helper (scripted aim) near `launch` (engine-rs helper.rs helper_launch). Returns {"launch",
    "score", "given"} (given: the scripted score at `launch` itself)."""
    a = _score_ask("helper_launch", L, tiles, base, launch, human=human)
    return {"launch": _launch_of(a["launch"]), "score": _num(a["score"]), "given": _num(a["given"])}


# ---------------------------------------------------------------- the Rust search engine (engine-rs, `bxp anneal`)

RUST_BIN = harvest_sim.BXP
# The search, the final pick's scores, the checks and the reports all run in engine-rs (one `bxp anneal` for all the seeds of
# a run; `bxp sim` for single layouts). There is no other engine (3 and 4 Dec; tools/no_python_sim.py): without
# bxp a run stops and says so. Build it with one line: tools/build_engine.sh.
RUST_PROTOCOL = 2  # bxp anneal's request / event protocol layout.py speaks (engine-rs/engine/src/caps.rs PROTOCOL)
# Benchmarks only: LAYOUT_RUST_RULES_GAP=1 lets --engine rust search although engine-rs lacks rules the run needs
# (it then searches a different score: the plan says so in "engine_rules_gap"). Never for a plan the maintainer uses.
RUST_GAP_ENV = "LAYOUT_RUST_RULES_GAP"
RUST_GAP = []  # the rules a run with RUST_GAP_ENV searched without (main() reports them)
# the tidy pass (tidy(), --tidy N): engine-rs tidy.rs (the helper's and the website's search run the same after their
# pick): TIDY seeds tidy searches of N moves from the pick; one is kept only when its one exact run beats the pick and
# it keeps every rule. iters 0: off (the engine's report of the pick only).
# On by default (3,000 moves x 4 seeds; 8 Dec, tools/ab.py on his town at 25 Hz, 16 paired chains: +0.62 % +- 0.30 SE,
# higher in 14 of 16, none lower; his 19:45 layout +19.8 %, the 16:38 20-minute plan +24.6 %; about 40 s on one thread
# for his town, ~10-15 s on four; notes/search-tidy.md).
# The launch stays the pick's (no launch moves: the tidy moves buildings only, as no other step after the pick re-tunes
# it). jobs: threads for the TIDY seeds (main(): 1 for a --chain job, as ab.py declares one thread a chain).
TIDY = {"iters": 3000, "seeds": 4, "jobs": 4, "last": None}
TIDY_SEED = 7001
# The player's frame rate (director, 3 Dec: the harvest takes one step per rendered frame and VSync is on by default, so
# it runs at the monitor's refresh rate, 60..240; notes/frame-rate.md). main() sets it from --fps / --frame-jitter (the
# player's answer) or --frame-rate (the helper's /api/status frame_rate); every harvest of the run uses it, in
# engine-rs (the request's opts fps / frame_jitter; sync_frame). fps None: unknown, engine-rs's DEFAULT_FPS, and main() says so.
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
ONE_RUN_ROWS = 24        # without a written aim, at most this many candidates of the final pick are scored that way (the best by check)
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
# --dead-penalty / --dead-min-bounces needs an engine-rs with the rule "tile-rule-opts".
RUST_DEAD_DEFAULTS = {"dead_penalty": 0.0, "dead_min_bounces": 0.25}


def _rules_needed(L=None):
    """[rule name]: the scoring rules this run's search needs engine-rs to have (bxp caps), by the
    names engine-rs/engine/src/caps.rs lists the ported ones under. L: the search's start layout, when known."""
    o = CONF["opts"]
    need = ["economy-3dec", "tile-rule-3dec"]  # always: economy.DEFAULT_OPTS and tile_rule as of 3 Dec
    if sim_mode():
        need += ["red-preview", "red-preview-search"]  # the game will not launch a red-preview aim: never chosen, nor kept by the search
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
            "red-preview": "red-preview launches (the game will not launch them)",
            "red-preview-search": "no red-preview launch inside the search",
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


DEFAULT_FIXED_HZ = 240.0   # engine-rs DEFAULT_FPS: the rate a scripted harvest is fixed to when nothing is known


def fixed_dt_for_rate(hz):
    """The frame time a harvest fixed at `hz` frames a second runs at, as the game reads it back (helper/fixeddt.py
    dt_of_count(count_for_rate(hz)), engine-rs harvest::fixed_frame_dt): (float)(round(141120000 / hz) / 141120000)."""
    import struct
    count = round(141120000 / float(hz))
    return struct.unpack("<f", struct.pack("<f", count * (1.0 / 141120000)))[0]


def set_frame_dt(dt):
    """A fixed frame time (--frame-dt): FRAME at 1 / dt, no jitter (engine-rs takes dt itself as opts frame_dt)."""
    if not (dt > 0 and math.isfinite(dt)):
        raise SystemExit(f"--frame-dt must be a positive number of seconds, not {dt!r}")
    FRAME.update(dt=float(dt), fps=1.0 / dt, jitter=0.0, source="--frame-dt")
    sync_frame()
    print(f"frame time: fixed, {dt!r} s ({1.0 / dt:.3f} fps; --frame-dt)", flush=True)


def set_frame_rate(fps=None, jitter=None, status=""):
    """FRAME from the player's answer (--fps / --frame-jitter) over the helper's
    (--frame-rate FILE); prints the frame rate the run's harvests use."""
    src = "--fps" if fps is not None else None
    if status:
        h_fps, h_jit, h_src = frame_rate_of(status)
        if fps is None and h_fps is not None:
            fps, src = h_fps, f"helper: {h_src}"
            jitter = h_jit if jitter is None else jitter
    FRAME.update(fps=fps, jitter=jitter, source=src)
    sync_frame()
    if fps is None:
        print("frame rate: unknown (no --fps, and the helper's frame_rate has none); engine-rs's default (240 fps)", flush=True)
    else:
        print(f"frame rate: {fps:g} fps" + (f", jitter {jitter:g}" if jitter is not None else "") + f" ({src})",
              flush=True)


def rust_engine_problem(L=None):
    """Why the Rust engine cannot run this search (None when it can). L: the search's start layout, when known."""
    if not os.access(RUST_BIN, os.X_OK):
        return f"{paths.rel(RUST_BIN, ROOT)} is not built (build it: tools/build_engine.sh)"
    if int(rust_caps().get("sim") or 0) < 2:
        return f"{paths.rel(RUST_BIN, ROOT)} is an older build (bxp sim without relations; rebuild it: tools/build_engine.sh)"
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
    """Scripted aim's launch spread as engine-rs's source has it (harvest.rs SCRIPTED_AIM_DEG / SCRIPTED_AIM_X_TILES), as a
    harvest_sim AIM_MODES spec (harvest_sim's is a copy; the selftest compares them). None when the source is not there."""
    import re
    try:
        src = open(os.path.join(ROOT, "engine-rs", "engine", "src", "harvest.rs")).read()
    except OSError:
        return None
    num = {k: float(re.search(rf"pub const {k}: f64 = ([0-9.eE+-]+);", src).group(1)) for k in ("SCRIPTED_AIM_DEG", "SCRIPTED_AIM_X_TILES")}
    return {"deg": num["SCRIPTED_AIM_DEG"], "x": num["SCRIPTED_AIM_X_TILES"] * harvest_sim.TILE, "dist": "uniform"}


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


def sync_frame():
    """The harvests Python asks engine-rs for (harvest_sim.run_many) at the search's frame times."""
    harvest_sim.RUST["frame"] = rust_frame()


def _launch_json(ln):
    if ln is None:
        return None
    out = [ln[0], list(ln[1])] + ([list(ln[2])] if len(ln) > 2 and ln[2] else [])
    if launch_staff(ln):  # bxp anneal's 4th item (engine-rs staffing::from_json); its 3rd is the worker order
        out += [None] * (3 - len(out)) + [{str(k): c for k, c in launch_staff(ln)}]
    return out


def _launch_of(v):
    if v is None:
        return None
    order = (tuple(v[2]),) if len(v) > 2 and v[2] else ()
    if len(v) > 3 and v[3]:
        return (v[0], tuple(v[1]), *(order or (None,)), tuple(sorted((int(k), c) for k, c in v[3].items())))
    return (v[0], tuple(v[1])) + order


def _blds_json(L):
    return [{"id": b.id, "type": b.type, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state,
             "planned": bool(b.planned)} for b in L]


def _rust_request(tiles, base, launch, seconds, iters, movable=None, tune_launch=True, screen=None, jobs=1):
    """The common part of a `bxp anneal` request (protocol 2): CONF's scoring options, the base, tiles and budget."""
    opts = {k: v for k, v in CONF["opts"].items() if k not in ("launch_stock",)}
    opts["screen_z"] = SCREEN_Z
    opts.update(rust_frame())
    opts["deterministic"] = bool(ONE_RUN["on"])  # said either way: engine-rs's default is one run in scripted aim
    if ONE_RUN["on"]:  # engine-rs applies it to scripted-aim seeds only (a human-aim seed keeps its runs)
        opts.update(deterministic=True, draw_every=0 if ONE_RUN["written"] else ONE_RUN_EPOCH, draw_runs=ONE_RUN_DRAWS)
        if ONE_RUN["written"] and LAUNCH_AT and rust_caps().get("launch_stock"):
            opts.update(launch_secs=LAUNCH_AT["secs"], offline_secs=LAUNCH_AT["offline"])
    if screen is False:
        opts["screen"] = False
    # the staffing moves (engine-rs staffing.rs), on every seed, from a random stream of their own (search.rs)
    opts["staffing"] = bool(CONF["opts"].get("staffing")) and "staffing" in (rust_caps().get("rules") or [])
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


def _run_searches_rust(start, tiles, base, launch, seconds, seeds, jobs, iters, starts, timeout=None):
    """--bench's search: every seed's whole search in one `bxp anneal` (jobs rayon threads), streamed, each from its own
    start (starts: {seed: (layout, launch)}). A seed that cannot search or fails there ends the run with the reason; one
    that times out returns its start unscored (-inf). Returns [(layout, score, stats)] in seed order."""
    for s in seeds:
        why = rust_engine_problem(starts.get(s, (start, launch))[0])
        if why is not None:
            raise SystemExit("NO PLAN: engine-rs cannot run this search: " + f"seed {s}: {why}")
    req = _rust_request(tiles, base, launch, seconds, iters, jobs=jobs)
    for s in seeds:
        s0, l0 = starts.get(s, (start, launch))
        req["seeds"].append({"seed": s, "start": _blds_json(s0), "launch": _launch_json(l0)})
    n = min(max(1, jobs), len(seeds))
    req["jobs"] = n  # bxp sizes its thread pool from the request
    budget = f"{iters} moves" if iters else f"{seconds:.0f}s"
    print(f"search: {len(seeds)} seeds ({seeds[0]}..{seeds[-1]}), {budget} each, engine-rs (bxp anneal) on {n} "
          f"threads at nice +{WORKER_NICE}", flush=True)
    wait = seed_timeout(seconds, iters) if timeout is None else timeout
    try:
        res, errs = _rust_run(req, lambda m: print(m, flush=True), timeout=-(-len(seeds) // n) * wait,
                              nice=True)
    except SystemExit as e:  # the whole bxp anneal failed (a panic outside a seed, killed by a signal)
        raise SystemExit(f"NO PLAN: bxp anneal failed for the whole run: {e}")
    out = []
    for s in seeds:
        s0, l0 = starts.get(s, (start, launch))
        if s in res:
            out.append(_rust_stats(res[s], s0, l0))
        elif s in errs:  # (a seed engine-rs failed on ends the run)
            raise SystemExit("NO PLAN: engine-rs cannot run this search: " + f"seed {s} failed in bxp anneal: {errs[s]}")
        else:
            print(f"[seed {s}]  TIMED OUT; this seed returns its start unscored", flush=True)
            out.append(([b.copy() for b in s0], -math.inf, {"error": "timeout", "screened": []}))
    return out


def search(start, tiles, base, launch, seconds=100, seed=1, log=print, movable=None, iters=None, stats=None, tune_launch=True,
           screen=None):
    """One search in engine-rs (one seed, `bxp anneal`). Returns (best layout, score) and fills stats."""
    req = _rust_request(tiles, base, launch, seconds, iters, movable, tune_launch, screen)
    req["seeds"] = [{"seed": seed, "start": _blds_json(start)}]
    res, errs = _rust_run(req, log)
    if seed not in res:
        raise RuntimeError(f"bxp anneal: {errs.get(seed, 'no result')}")
    best, s, st = _rust_stats(res[seed], start, launch)
    if stats is not None:
        stats.update(st)
    return best, s


def place_late(L, tiles, types, id_from):
    """Stage 2's planned buildings (those that found no room at the start) placed after the search, by the engine (`bxp
    place`, engine-rs layout::place_planned): each at the first free spot (top row first, then left) that closes no
    resource tile inside the building cluster while the enclosed rule is on (CONF opts "enclosed", as `bxp anneal` takes
    it; on unless set false), the first free spot when every spot closes one in. One Bld (planned) or None per type, in
    order."""
    import subprocess
    if not types:
        return []
    on = CONF["opts"].get("enclosed")
    on = True if on is None else bool(on)
    if not rust_caps().get("place"):
        if on:
            raise SystemExit(f"NO PLAN: {RUST_BIN} has no `bxp place` (the enclosed rule's stage 2): build it again (tools/build_engine.sh)")
        out, L2 = [], list(L)
        for k, t in enumerate(types):
            b = place_free(L2, tiles, t, id_from + k)
            out.append(b)
            if b is not None:
                L2.append(b)
        return out
    req = {"layout": _blds_json(L), "tiles": sorted([list(t) for t in tiles]), "types": list(types), "idFrom": id_from,
           "enclosed": on}
    q = subprocess.run([RUST_BIN, "place"], input=json.dumps(req), cwd=ROOT, capture_output=True, text=True)
    try:
        got = json.loads(q.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise SystemExit(f"NO PLAN: bxp place failed ({q.returncode}): {q.stderr[-800:]}")
    for line in got.get("notes") or []:
        print(line, flush=True)
    return [None if p is None else Bld(p["id"], p["type"], p["x"], p["y"], p["rot"], 0, "kNormal", True) for p in got["placed"]]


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
    import no_python_sim
    ok &= no_python_sim.selftest()
    # the demo's harvest forecast on the website is bxp's forecast of the demo town, as engine-rs gives it now
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "demo_forecast.py"), "--check"], capture_output=True, text=True,
                       env={**os.environ, "BXP": RUST_BIN})
    print((r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else f"FAIL demo_forecast exit {r.returncode}")
    ok &= r.returncode == 0
    ok &= selftest_rust_loop() & selftest_rust_checks()
    ok &= selftest_tidy()
    ok &= selftest_gold_band()
    ok &= selftest_forecast_spec()
    ok &= selftest_shortfall_wording()
    ok &= selftest_one_run()
    ok &= selftest_staff()
    ok &= selftest_pack()
    ok &= selftest_red_preview()
    ok &= selftest_place_late()
    return ok


def selftest_place_late(path=os.path.join(ROOT, "data/fixtures/save-3dec-0230.json"),
                        plan=os.path.join(ROOT, "data/fixtures/enclosed/cleared-0230.json")):
    """Stage 2's planned buildings keep the enclosed rule (place_late, `bxp place`; enclosed2, 9 Dec): on his 3 Dec 02:30
    town as the engine's start clears it (0 resource tiles inside the cluster), the first free spot of a Veteran's Hut
    (Python's place_free, the stage before) closes 9 in; the engine's spot closes none, is free and on owned tiles, and
    with the rule off (CONF opts enclosed false) the engine gives the first free spot again."""
    if not (os.path.exists(path) and os.path.exists(plan)):
        print("note: the 3 Dec 02:30 fixtures missing; place_late checks skipped")
        return True
    if not rust_caps().get("place"):
        print(f"FAIL place_late: {RUST_BIN} has no `bxp place` (build it again)")
        return False
    import subprocess
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    try:
        load_save(path)
        Ls, tiles = town_from_save(), owned_tiles()
        fin = {f["id"]: f["pos"] for f in json.load(open(plan))["final"]}
        for b in Ls:
            b.x, b.y, b.rot = fin[b.id]

        def inside(lay):
            req = {"layout": _blds_json(lay), "tiles": sorted([list(t) for t in tiles]), "types": []}
            return json.loads(subprocess.run([RUST_BIN, "place"], input=json.dumps(req), capture_output=True, text=True,
                                             cwd=ROOT).stdout)["inside"]
        first = place_free(Ls, tiles, "kVeteranHut", 2100)
        got = place_late(Ls, tiles, ["kVeteranHut"], 2100)[0]
        occ = {c for b in Ls for c in b.cells()}
        free = got is not None and all(c in tiles and c not in occ for c in got.cells()) and got.planned
        g = (inside(Ls) == 0 and inside(Ls + [first]) == 9 and free and inside(Ls + [got]) == 0)
        print(("OK   " if g else "FAIL ") + f"place_late: a planned Veteran's Hut closes no resource tile in (first free spot "
              f"{first.pos()}: {inside(Ls + [first])} inside; the engine's {got.pos() if got else None}: "
              f"{inside(Ls + [got]) if got else '-'})")
        CONF["opts"]["enclosed"] = False
        off = place_late(Ls, tiles, ["kVeteranHut"], 2100)[0]
        g2 = off is not None and off.pos() == first.pos()
        print(("OK   " if g2 else "FAIL ") + "place_late with the enclosed rule off: the first free spot")
        return g and g2
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()


def selftest_red_preview(path=os.path.join(ROOT, harvest_sim.H5_FIXTURE)):
    """A launch the game will not fire (red aim preview: preview_red) is never chosen: the rule itself, FirstBounce.red on
    the pre-harvest-5 town (x 16.93 at 20 degrees first hits a row-0 bottom face: red, as preview_polyline draws it; the
    fixture's own launch is white), and best_launch values it at minus infinity."""
    g = (preview_red(-0.6, 0.0, -1.0) and not preview_red(-0.4, 0.0, -1.0) and not preview_red(-0.6, 0.2, -0.98)
         and not preview_red(-0.6, 0.0, 1.0))
    print(("OK   " if g else "FAIL ") + "preview_red: a hit below y -0.5 on a face looking straight down only")
    if not os.path.exists(path):
        print(f"note: {harvest_sim.H5_FIXTURE} missing; red-preview launch checks skipped")
        return g
    global SAVE
    saved, conf = SAVE, dict(CONF["opts"])
    try:
        load_save(path)
        configure(staff={}, aim="scripted")
        L, tiles = town_from_save(), owned_tiles()
        own = full_launch(harvest_sim.H5_LAUNCH)
        red = (16.93125, (fdlibm.cos(fdlibm.radians(20)), fdlibm.sin(fdlibm.radians(20))), own[2])
        field = harvest_sim.Field(L, tiles, SAVE, opts={"staff": CONF["opts"].get("staff")})
        P = harvest_sim.pack(field, [], harvest_sim.stock_from_save(L, SAVE))
        g0 = bool(harvest_sim.preview_polyline(P, red[0], 20.0).get("red"))
        fb = FirstBounce(L, tiles)
        g1 = fb.red(L, red) and not fb.red(L, own)
        v = best_launch(L, tiles, red, step_tiles=8.0, step_deg=70.0, runs=2, log=lambda m: None)[2]
        g3 = v == -math.inf
    finally:
        SAVE = saved
        CONF["opts"].clear()
        CONF["opts"].update(conf)
    print(("OK   " if g0 else "FAIL ") + "x 16.93, 20 deg is drawn red (preview_polyline)")
    print(("OK   " if g1 else "FAIL ") + "FirstBounce.red: the red launch is red, the fixture's own is not")
    print(("OK   " if g3 else "FAIL ") + f"best_launch values the red launch at minus infinity ({v})")
    return g and g0 and g1 and g3


def selftest_pack(path=os.path.join(ROOT, "data/fixtures/save-2dec-2342.json")):
    """On the 23:42 save of 2 Dec (day 31: the town whose layout-now run found no acceptable layout, Wheat Fields out
    of every harvester's range), scripted aim, goal build:
      - the save breaks the range rule (Wheat Fields #0, #25, #31) and repair_pairs sees its wheat
        fields and forests (2 harvesters each);
      - stone_stock: the boulders hold 73 full (3 at level 1, 10 at level 2, 8 at level 3), 51 in the save;
      - the hit rule: a boulder bounced 2.0 times on average but in only 25 % of the runs breaks it; hit in every run
        it passes."""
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
        L = town_from_save()
        pairs = repair_pairs(L)
        res_of = {t: roles(L[t].type)["resource"] for t, _ in pairs}
        chk(sorted(out_of_range(L)) == [0, 25, 31] and sorted(set(res_of.values())) == ["kWheat", "kWood"]
            and all(len(hs) == 2 for _, hs in pairs),
            f"23:42 save: Wheat Fields #0, #25, #31 out of range (got {sorted(out_of_range(L))}); "
            f"{len(pairs)} wheat/forest tiles with 2 harvesters each")
        cap, held, _ = stone_stock(L)
        chk((cap, held) == (73, 51), f"stone_stock: boulders hold {cap} full, {held} in the save (73, 51)")
        M = model(L)
        t = next(i for i, b in enumerate(L) if b.type == "kBoulder")
        n = len(L)
        built = sum(1 << i for i in range(n))
        for share, want in ((0.25, True), (1.0, False)):
            hv = {"bounces": [2.0] * n, "hit": [share] * n, "bp_by": [0.0] * n}
            row = next(r for r in economy.tile_rule(M, [], built, hv) if r[0] == t)
            chk((row[4] > 0) == want, f"hit rule: {L[t].name} #{L[t].id} bounced 2.0 times on average, hit in "
                f"{share:.0%} of the runs -> {'breaks' if row[4] > 0 else 'passes'} (share {row[4]:.3f})")
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


def selftest_one_run():
    """One-run scoring: on only for scripted aim with a fixed frame time and a bxp that has it; a search request asks for
    one exact run, confirmed on other stocks only when the aim is not written."""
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
        CONF["opts"], FRAME["dt"], RUST_CAPS_OVERRIDE = {**saved[2], "aim": "scripted"}, 1 / 240, {"one_run": True}
        g &= set_one_run("on") and not ONE_RUN["check"]
        # the aim clicked (--aim-not-written): the search confirms its bests on other stocks
        ONE_RUN.update(on=True, check=True, report=None, written=False)
        o = _rust_request(set(), [], ln0, 1, 1)["opts"]
        g &= o.get("deterministic") is True and o.get("draw_every") == ONE_RUN_EPOCH
    finally:
        ONE_RUN.clear()
        ONE_RUN.update(saved[0])
        FRAME.clear()
        FRAME.update(saved[1])
        CONF["opts"], RUST_CAPS_OVERRIDE = saved[2], saved[3]
    print(("OK   " if g else "FAIL ") + "one-run scoring: scripted aim with a fixed frame time only; a search request asks for "
          "one exact run, confirmed on other stocks only without a written aim")
    return g


def scripted_aim_label():
    """The scripted aim spread behind a plan's scores, for report lines: "+-0.05 deg" (x exact)."""
    sp = aim_spec_of("scripted")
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
    """Scripted aim's launch spread here is engine-rs's (harvest.rs), and the report lines say it."""
    sp, rs = forecast_spec("scripted"), rust_scripted_spread()
    g = rs is not None and sp == rs and scripted_aim_label().startswith(f"+-{rs['deg']:g} deg")
    print(("OK   " if g else "FAIL ") + f"forecast_spec: scripted at engine-rs's spread ({sp})")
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


def selftest_rust_loop(iters=120, seeds=(3, 4, 5)):
    """One bxp anneal for 3 seeds on 1 thread and on 2 == each seed alone (search): the same best score, layout,
    launch, bests and move count, so --jobs never changes a seed's plan. Runs whatever rules bxp has (RUST_GAP_ENV)."""
    saved_env = os.environ.get(RUST_GAP_ENV)
    os.environ[RUST_GAP_ENV] = "1"
    ok = True
    try:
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
            L, sc = search(start, tiles, base, launch, 0, s, quiet, iters=iters, stats=st)
            alone[s] = key((L, sc, st))
        g = len(runs[1]) == len(seeds) and runs[1] == runs[2] == alone
        ok &= g
        print(("OK   " if g else "FAIL ") + f"bxp anneal, seeds {list(seeds)} x {iters} moves: 1 thread == 2 threads == "
              f"each seed alone (best {', '.join(f'{runs[1][s][0]:.1f}' for s in seeds if s in runs[1])})")
    finally:
        RUST_GAP[:] = []
        if saved_env is None:
            os.environ.pop(RUST_GAP_ENV, None)
        else:
            os.environ[RUST_GAP_ENV] = saved_env
    return ok


def selftest_tidy(iters=150, seeds=2):
    """The tidy pass (tidy(), engine tidy.rs) on the save: every layout it returns moved only buildings the engine's movable set allows, kept the
    launch it was given (buildings only), and is the same on 1 thread and on 2 (an ab.py chain job runs it on 1)."""
    saved = dict(TIDY)
    ok = True
    try:
        launch = launch_params()
        base, start, tiles, _ = build_start(argparse.Namespace(scaffold="", start_from="", extra_chunk=[],
                                                               no_reserve=False, plan=""))
        TIDY.update(iters=iters, seeds=seeds)
        runs = {}
        for jobs in (1, 2):
            TIDY["jobs"] = jobs
            runs[jobs] = tidy(start, tiles, base, launch, log=lambda m: None)
        rep = TIDY["last"] or {}
        mov = set(rep.get("movable") or [])
        pos0 = {b.id: (b.x, b.y, b.rot) for b in start}
        key = lambda got: [(sc, [b.pos() for b in L2], _launch_json(ln)) for L2, ln, sc, _ in got]  # noqa: E731
        moved = {b.id for L2, _, _, _ in runs[1] for b in L2 if pos0[b.id] != (b.x, b.y, b.rot)}
        g = (bool(rep) and key(runs[1]) == key(runs[2]) and moved <= mov
             and all(_launch_json(ln) == _launch_json(launch) for _, ln, _, _ in runs[1]))
        ok &= g
        print(("OK   " if g else "FAIL ") + f"tidy pass, {seeds} x {iters} moves: {len(runs[1])} changed layout(s), "
              f"{len(moved)} buildings moved, all of the {len(mov)} it may move ({rep.get('stranded')}); "
              f"the launch kept; 1 thread == 2 threads")
    finally:
        TIDY.clear()
        TIDY.update(saved)
    return ok


def selftest_rust_checks():
    """Every number is engine-rs's: the score and the 64-harvest check == bxp anneal's own
    score of the start layout (one move), and `bxp sim`'s harvests == `bxp trace`'s."""
    import subprocess
    import tempfile
    saved, ok = CONF["opts"], True
    saved_env = os.environ.get(RUST_GAP_ENV)
    os.environ[RUST_GAP_ENV] = "1"
    try:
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
    finally:
        CONF["opts"] = saved
        RUST_GAP[:] = []
        if saved_env is None:
            os.environ.pop(RUST_GAP_ENV, None)
        else:
            os.environ[RUST_GAP_ENV] = saved_env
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
    """The launch spread of a forecast (harvest_check: the plan summary, layout_now's per-harvest lines)."""
    return aim_spec_of(mode or aim_mode())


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
    off, spread = ([], []) if helper_exact() else aim_sensitivity(L, tiles, launch, build_all)
    v0 = dict(off).get(0)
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
                 f"{fp['first_deg_per_10px']:.2f} degrees.", ""] if (fp := data.get("far")) and fp["first_dist_tiles"] is not None else []) + ([] if helper_exact() else [
             "| aim off by (degrees) | " + " | ".join(f"{d:+d}" for d, _ in off) + " |",
             "|---|" + "---|" * len(off),
             "| value of one harvest (gold equivalents) | " + " | ".join(f"{v:.0f}" for _, v in off) + " |",
             "| share of the exact aim | " + " | ".join(f"{v / v0:.0%}" if v0 else "-" for _, v in off) + " |", "",
             "| human spread, uniform +- (degrees; x +- half a tile) | " + " | ".join(f"{w}" for w, _ in spread) + " |",
             "|---|" + "---|" * len(spread),
             "| mean value of one harvest | " + " | ".join(f"{v:.0f}" for _, v in spread) + " |"])
    return "\n".join(lines) + "\n", {"landmark": data, "text": text, "offset_value": off, "spread_value": spread}


def summary_md(base, best, tiles, launch, steps, launch_best=None, aim_md="", as_saved=None):
    launch_best = launch_best or launch
    searched = CONF["opts"]
    CONF["opts"] = {**searched, **(as_saved or {})}  # the current layout as the save staffs and aims it (exact_row's)
    try:
        s0, c, _ = total_score(base, tiles, base, launch)
    finally:
        CONF["opts"] = searched
    s1, p, p2 = total_score(best, tiles, base, launch_best)
    out = ["| objective | current | proposed |" + (" proposed + planned |" if p2 else ""),
           "|---|---|---|" + ("---|" if p2 else "")]
    for k, lab in LABELS:
        out.append(f"| {lab} | {c['metrics'].get(k, '')} | {p['metrics'].get(k, '')} |"
                   + (f" {p2['metrics'].get(k, '')} |" if p2 else ""))
    out.append(f"| Buildings moved | 0 | {len(moved(best, base))} |" + (" |" if p2 else ""))
    if helper_exact():
        out.append(f"| Launch | {launch_info(launch)} | {launch_info(launch_best)} |" + (" |" if p2 else ""))
    elif sim_mode():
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
    if sim_mode() and not helper_exact():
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


def timeline_check(name, row, tl, log=print):
    """The traced run must be the scored run: each building's bounces in the timeline against the one exact run's (bxp
    rescore's one.bounces, row["one_detail"]). Sets tl["same_run"] and says so; silent when either has no bounces."""
    want, got = (row.get("one_detail") or {}).get("bounces"), tl.get("bounces")
    if not (want and got and len(want) == len(got)):
        return
    off = sum(1 for x, y in zip(want, got) if abs(x - y) > 0.5)
    # a staffed Gatherer's Hut's own harvest is merged into the score's bounces (gatherer::merge_huts: means, so
    # fractions), never into the trace: with a hut the scored run may have more on a building, never fewer
    more = sum(1 for x, y in zip(want, got) if y - x > 0.5)
    hut = any(b.type == "kIdleLauncher" and not b.planned for b in row.get("layout") or [])
    tl["same_run"] = off == 0 or (hut and more == 0)
    if off == 0:
        msg = "the traced run is the scored run (every building's bounces equal)"
    elif tl["same_run"]:
        msg = (f"the traced run is the scored run (no building has more bounces than in the score; the score also counts the "
               f"Gatherer's Hut's own harvest on {off} buildings)")
    else:
        msg = f"NOT the scored run: {off} of {len(want)} buildings' bounces differ ({more} with more); read the timeline as another path"
    log(f"timeline check, {name}: {msg}")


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
    st = plan_staff(plan)
    return (float(x), (float(aim[0]), float(aim[1])), tuple(order)) + ((st,) if st else ())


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


# ---------------------------------------------------------------- the elite archive (chainfast, director 7 Dec 16:3x)


def elite_default_path():
    """data/elite/<town>.json under the checkout (git-ignored): BXP_TOWN names the town, else "town" (his own)."""
    town = re.sub(r"[^A-Za-z0-9_.-]+", "-", os.environ.get("BXP_TOWN") or "town")
    return os.path.join(ROOT, "data", "elite", f"{town}.json")


# THE SEARCH'S TIME IS THE WHOLE TIME (9 Dec): --seconds ends with the result, so what comes after the engine's
# search (its overrun, the reports, the plan files) is measured on every run of a town and kept off the next one's search
TIMING_KEEP = 5      # measured runs kept per figure
TIMING_MARGIN = 1.25  # x the longest of the last 3, plus TIMING_SLACK s
TIMING_SLACK = 0.5


def timing_path():
    """data/elite/<town>.time.json (git-ignored, beside the town's elite archive): the measured times after a search."""
    return elite_default_path()[:-len(".json")] + ".time.json"


def timing_key(key):
    """Per machine: a search sent to the game PC brings its figures back (scripts/layout-now.sh), and a faster machine's
    must not size this one's reserve."""
    return f"{key}@{platform.node()}"


def timing_runs(key, path=None):
    try:
        with open(path or timing_path()) as f:
            return [float(x) for x in json.load(f).get(timing_key(key)) or []]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def timing_reserve(key, first, path=None):
    """The seconds to keep for `key`: the longest of the town's last 3 measured runs with a margin; `first` before any."""
    got = timing_runs(key, path)[-3:]
    return max(got) * TIMING_MARGIN + TIMING_SLACK if got else first


def timing_note(key, secs, path=None):
    """One more measured run under `key` (the last TIMING_KEEP kept). A file that cannot be written costs nothing."""
    p = path or timing_path()
    try:
        with open(p) as f:
            d = dict(json.load(f))
    except (OSError, ValueError, TypeError):
        d = {}
    d[timing_key(key)] = (timing_runs(key, p) + [round(max(0.0, secs), 2)])[-TIMING_KEEP:]
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(p + ".tmp", p)
    except OSError:
        pass


def search_seconds(seconds, deadline, now, reserve):
    """The engine's budget for a search whose result is due at `deadline`: what is left less the reserve for what comes
    after it, never under half of what is left (a slow earlier run must not leave no search), never over --seconds."""
    left = deadline - now
    return min(seconds, max(left - reserve, left / 2, min(seconds, 5.0)))


def elite_load(path):
    try:
        d = json.load(open(path))
    except (OSError, ValueError):
        return []
    return [e for e in (d.get("entries") or []) if e.get("final") and e.get("kind")]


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
        txt = f"{b.name} #{b.id}: " + (f"{bn:.0f} bounces" if helper_exact() and bn is not None else
                                       f"{bn:.1f} bounces" + (f" (hit in {hit:.0%} of harvests)" if hit is not None
                                                             and hit < 1 else "") if bn is not None else
                                       ("reached" if r1["reached"] >> t & 1 else "not reached"))
        if hs:
            txt += ", in " + " + ".join(hs) + " range" + ("" if need else " (drains it: no bounce needed)")
        elif not rok:
            txt += ", in NO harvester's range"
        elif any(src[k][1] in ("ws", "house") and bm[src[k][0]]["harv"][0] == res and bm[src[k][0]]["harv"][3] > 0
                 for k, _ in r1["active"]):
            txt += ", in no harvester's range but in the bounce path" + ("" if helper_exact() else " (bounced reliably)")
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
        if helper_exact():  # one run: a tile is bounced or it is not, no shares of harvests
            txt = (f"{RES_WORD[res]}: {len(rr)} tiles, {len(inr)} in range of " + (" + ".join(hs) or "no harvester")
                   + f", {len(bp)} bounced; {len(dead)} out of range and not bounced enough: "
                   + ", ".join(f"{r['name']} #{r['id']} at ({r['x']},{r['y']})" for r in dead))
        else:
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


def sites_unreached_of(L, r1):
    """Build sites that get less than min(SITE_REACH_BP, points left) on stage 1's harvest (relations result r1): the
    build-first count of assess(); 0 when the goal has no site target."""
    M, hv = r1["model"], r1.get("harvest")
    if not M["opts"]["site_min_bp"]:
        return 0
    return sum(1 for r in site_rows(L, hv, M) if r["bp"] < min(SITE_REACH_BP, r["left"]) - 1e-9)


def _pick_check(r):
    """The check score the final pick ranks a row by: without the lift of a trapped worker (assess: check_pick)."""
    return r.get("check_pick", r["check"])


def restaff(L, tiles, base, launch, seconds, jobs=1, log=print):
    """Who works the Gold Mines and the worker order of a finished layout at its launch, climbed on the search's own
    score (bxp anneal's `restaff`; director 4 Dec: never the 64-run check as a judge of its own): the launch with the better staffing and order, or None (nothing better, or no engine)."""
    import subprocess
    import tempfile
    if not rust_caps().get("rules") or "staffing" not in rust_caps()["rules"] or not CONF["opts"].get("staffing"):
        return None
    req = _rust_request(tiles, base, launch, seconds, 0, jobs=jobs)
    req.update(restaff=True, start=_blds_json(L))
    req["opts"]["staffing"] = True
    with tempfile.TemporaryDirectory(prefix="layout_restaff_") as tmp:
        p = os.path.join(tmp, "req.json")
        json.dump(req, open(p, "w"))
        try:
            r = subprocess.run([RUST_BIN, "anneal", "--request", p], capture_output=True, text=True,
                               timeout=seconds * 2 + 60)
        except subprocess.TimeoutExpired:
            log("staffing: timed out; the search's own staffing stays")
            return None
    if r.returncode != 0:
        log(f"staffing: bxp anneal restaff failed ({r.returncode}): {r.stderr[-300:]}; the search's own staffing stays")
        return None
    res = json.loads(r.stdout.strip().splitlines()[-1])["result"]
    if not res:
        return None
    log(f"staffing and order: score {res['from']:.1f} -> {res['check']:.1f} ({res['rounds']} rounds, {res['evals']} "
        f"candidates, {res['seconds']:.1f} s)")
    ln = _launch_of(res["launch"])
    return ln if res["check"] > res["from"] + 1e-9 and ln != full_launch(launch) else None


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
    # with the aim written a row costs one run, so every row gets it (rounds, 7 Dec: with 14 seeds' rows the 24 best by
    # the check left out a from-the-save row whose one run was the best of all, 594,617 against the pick's 567,489)
    todo = sorted(todo, key=lambda r: (not r["ok"], -_pick_check(r)))[:None if ONE_RUN["written"] else ONE_RUN_ROWS]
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
        if o.get("red") is None:  # every bxp rescore row has it: an engine without it is too old to pick with
            raise SystemExit("bxp rescore gave no red-launch answer: rebuild engine-rs (the pick takes the engine's, never Python's)")
        r["red"] = bool(o["red"])  # the engine's own answer (launch_red)
    log(f"one-run scoring: {len(todo)} candidates scored on one exact harvest at the planned aim"
        + ("" if ONE_RUN["written"] else f", and on {ONE_RUN_DRAWS} other stocks"))


def ring_pairs(save_path, L):
    """The layout's ring-rule breakers, the engine's own (`bxp reach`, reach::ring_report): a tile of another resource in a
    harvester's range, [{harvester: {id, name, res, x, y}, tile: {...}}]."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="bxp-") as td:
        p = os.path.join(td, "layout.json")
        with open(p, "w") as fh:
            json.dump({"final": [{"id": b.id, "pos": [b.x, b.y, b.rot % 4]} for b in L if not b.planned]}, fh)
        q = subprocess.run([RUST_BIN, "reach", "--save", os.path.abspath(save_path), "--layout", p, "--aim", "scripted",
                            "--frame-dt", repr(FRAME["dt"]), "--json"], cwd=ROOT, capture_output=True, text=True)
    if q.returncode:
        raise SystemExit(f"bxp reach failed ({q.returncode}): {q.stderr[-800:]}")
    return json.loads(q.stdout.strip().splitlines()[-1])["ringBefore"]["pairs"]


def ring_text(pairs):
    """'2 (Stone Mine #191 at (3,4) holds Grand Tree #316 at (4,4); ...)' or 'none'."""
    return f"{len(pairs)} (" + "; ".join(
        f"{p['harvester']['name']} #{p['harvester']['id']} holds {p['tile']['name']} #{p['tile']['id']} at "
        f"({p['tile']['x']},{p['tile']['y']})" for p in pairs) + ")" if pairs else "none"


def exact_row(save_path, L, tiles, base, launch):
    """Helper aim: ONE layout's one exact run, the run the search scores it by (score per hour) and what that harvest
    brings, with its build sites, the resource-tile rule on that run, the ring rule and whether the game draws the launch
    red. Never a sample over an aim spread: with the aim written most of one misses the launch's wedge (9 Dec,
    data/now/20261209-024748: "now 19,986" against its exact run's 1,078,586)."""
    score, r1, _ = total_score(L, tiles, base, launch)
    hv, M, m = r1.get("harvest") or {}, r1["model"], r1["metrics"]
    rows = tile_rows(L, r1)
    one = {"layout": L, "launch": full_launch(launch), "ok": True, "check": score}
    one_run_scores([one], tiles, base, log=lambda _: None)
    col = {RES_KEY.get(k, k): v for k, v in (hv.get("collected") or {}).items()}
    return {"score": score, "red": bool(one.get("red")), "gold": hv.get("gold", 0.0), "collected": col,
            "bp": hv.get("bp", 0.0), "sites": site_rows(L, r1.get("harvest"), M),
            "per_h": {k: m.get(k + "_h", 0.0) for k in ("wheat", "wood", "stone")},
            "dead": [d for d in rows if not d["ok"]], "tiles": rows, "shortfall": tile_shortfall(rows),
            "stone": stone_text(L, col.get("stone", 0.0), CONF["opts"].get("launch_stock")),
            "free_space": free_space(L, tiles)["text"], "ring": ring_pairs(save_path, L)}


def below_current_why(exact):
    """What the report says first when the proposal's exact run scores below the current layout's; else None. A notice
    only: the plan is offered and harvested like any other (9 Dec)."""
    c, p = exact["current"], exact["proposed"]
    if c["red"] or not p["score"] < c["score"]:
        return None
    return (f"NOTE: this layout scores below your current layout: {p['score']:,.0f} per hour against "
            f"{c['score']:,.0f} (one exact run each)")


def timeline_rows(rows, tiles, base):
    """`bxp collect`'s "timeline" of the one exact run of each row ({"layout", "launch"}): what the harvest has done by 5,
    10, 20, 40 and 60 s and by its end, when each worker reached top speed, and which workers left the town (where and
    when). The same request, stock and launch as the one exact run the pick ranks by (one_run_scores)."""
    import subprocess
    import tempfile
    req = _rust_request(tiles, base, rows[0]["launch"], 0, 0, jobs=max(1, os.cpu_count() or 1))
    req.update(items=[{"layout": _blds_json(r["layout"]), "launch": _launch_json(r["launch"])} for r in rows])
    with tempfile.TemporaryDirectory(prefix="bxp-") as td:
        p = os.path.join(td, "collect.json")
        with open(p, "w") as fh:
            json.dump(req, fh, default=str)
        q = subprocess.run([RUST_BIN, "collect", "--request", p], cwd=ROOT, capture_output=True, text=True)
    if q.returncode:
        raise SystemExit(f"bxp collect failed ({q.returncode}): {q.stderr[-800:]}")
    out = json.loads(q.stdout)["rows"]
    if any("timeline" not in o for o in out):
        raise SystemExit(f"{RUST_BIN} is older than this tool (no timeline in bxp collect): build it again")
    return [o["timeline"] for o in out]


def timeline_text(name, tl):
    """The timeline as a table (plain numbers), then the workers' top-speed times and the ones that left the town."""
    marks = tl["marks"]
    head = "  " + f"{'by':<32}" + "".join(f"{m:6.0f} s" for m in marks)
    lines = [f"timeline, {name}: one exact run, clock {tl['duration']:.1f} s, {len(tl['workers'])} workers", head]
    for res, vals in tl["taken"].items():
        held = tl["held"].get(res, 0)
        label = f"{RES_KEY.get(res, res)} taken (of {held:,})"
        lines.append("  " + f"{label:<32}" + "".join(f"{100.0 * v / held if held else 0.0:7.1f}%" for v in vals))
    lines.append("  " + f"{'build points (of ' + format(tl['bp_need'], ',') + ')':<32}" + "".join(f"{v:8,.0f}" for v in tl["bp"]))
    lines.append("  " + f"{'tiles taken from (of ' + str(tl['n_tiles']) + ')':<32}" + "".join(f"{v:8.0f}" for v in tl["tiles"]))
    lines.append("  " + f"{'distance travelled (units)':<32}" + "".join(f"{v:8,.0f}" for v in tl["path"]))
    st = tl.get("share_t")
    if st is not None:
        def at(v):
            return "never" if v is None else f"{v:.0f} s"
        lines.append(f"  of everything the tiles held: half taken by {at(st.get('50'))}, 90 % by {at(st.get('90'))}, 95 % by "
                     f"{at(st.get('95'))}, 99 % by {at(st.get('99'))}; every build point given by {at(tl.get('bp_done'))}")
    tops = sorted(w["top"] for w in tl["workers"] if w.get("top") is not None)
    if tops:
        lines.append(f"  top speed reached at {', '.join(f'{t:.0f}' for t in tops)} s (median {tl['top_median']:.0f} s)"
                     + (f"; never: {tl['top_never']} workers" if tl["top_never"] else ""))
    else:
        lines.append("  no worker reached top speed")
    gone = [w for w in tl["workers"] if w["end"] == "left"]
    if gone:
        lines.append(f"  left the town before the clock ended: {tl['left']} of {len(tl['workers'])} workers "
                     f"({tl['lost_secs']:.0f} of {tl['worker_secs']:.0f} worker-seconds):")
        for w in sorted(gone, key=lambda w: w["t_end"]):
            ch = (w.get("char") or "?")[1:]
            out = f"out through {w['out']}, " if w.get("out") else ""  # (where it went out; 'last' is its last bounce)
            lines.append(f"    {ch} at {w['t_end']:.1f} s, {out}after {w.get('last', '?')}")
    else:
        lines.append("  every worker stayed in the town until the clock ended")
    return "\n".join(lines)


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


# ---------------------------------------------------------------- the Iron Fortress cluster and harvester-pack starts (engine-rs)
# engine-rs/engine/src/clusters.rs builds them (4 Dec, fortstart: the website's search runs the same code, so both searches
# start from the same layouts); these ask it through `bxp sim`.


def default_jobs():
    return max(1, (os.cpu_count() or 2) // 2)


WORKER_NICE = 10  # main() sets 0 with --no-nice (layout-now: a search the player waits on runs at normal priority)


def _worker_init():
    try:
        if WORKER_NICE:
            os.nice(WORKER_NICE)  # the search runs on someone's desktop: yield to their own work
    except (AttributeError, OSError):
        pass


SEED_TIMEOUT_SLACK = 900  # seconds past the budget (x2, for a fallback) a seed may take, screening included


def seed_timeout(seconds, iters):
    """Seconds --bench waits for one seed before giving up on it (a stuck seed never blocks the run)."""
    return (2 * seconds if seconds and not iters else 3600) + SEED_TIMEOUT_SLACK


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
                    help="the whole time to the plan (--search-seconds-only: the search's alone; default 100); 0 with no --iters: no "
                         "search, the save's own layout is reported as the proposal")
    ap.add_argument("--search-seconds-only", action="store_true",
                    help="--seconds is the search alone, the reports after it added on top (tools/ab.py: every arm "
                         "searches as long, however long its reports take). Default: --seconds is the whole time to the "
                         "plan, the reports after the search included (the time measured on the town's earlier runs is "
                         "kept off the search)")
    ap.add_argument("--deadline", type=float, default=None, metavar="UNIX",
                    help="the plan is due at this time (time.time()): tools/layout_now.py, whose own steps count in the "
                         "search's time; default: --seconds from this script's start")
    ap.add_argument("--pick-seconds", type=float, default=None,
                    help="retired (8 Dec, with this script's own final pick); accepted and ignored (tools/ab.py and "
                         "tools/bench_towns.py pass 0)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-nice", action="store_true",
                    help="search processes keep normal priority (default: nice +10); layout-now passes it")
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
    ap.add_argument("--timeline", action="store_true",
                    help="with --report: the save's layout, with --assess: the plan too; print the one exact run's "
                         "timeline (taken by 5/10/20/40/60 s and the end, top-speed times, workers that left the town); "
                         "--assess also writes it to --out as 'timeline'")
    ap.add_argument("--launch-only", action="store_true",
                    help="no moves: the best launch x, aim and worker order for the layout as it stands")
    ap.add_argument("--start-from", default="", help="layout-moves.json whose final positions are the start")
    ap.add_argument("--plan-seconds", type=float, default=30, help="search budget for placing --plan buildings")
    ap.add_argument("--jobs", type=int, default=default_jobs(),
                    help="searches side by side (default half the cores): seed SEED+k is the one search's seed k, and "
                         "the page's pick chooses between them")
    ap.add_argument("--iters", type=int, default=0,
                    help="stop each search after N trial moves instead of --seconds (reproducible on any machine)")
    ap.add_argument("--chain", type=int, default=None, metavar="K",
                    help="run only chain K (0-based) of the --jobs N search: seed SEED+K with the start it gets in "
                         "the full search, on ONE thread (every pool and bxp request sized 1), its own pick. The "
                         "full search's pick is the best of its N chains' picks; tools/ab.py runs chains as separate "
                         "small jobs. Rounds are off (they need several chains).")
    ap.add_argument("--bench", action="store_true",
                    help="the search's speed: --jobs seeds of one `bxp anneal` from the save's layout; print trial moves "
                         "per second and the best score; write nothing (tools/bench_search.py)")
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
                         "turns the rule off). The score loses 500 per site x the share it misses")
    ap.add_argument("--goal-weight", type=float, default=None, help="value multiplier of the goal (default 4)")
    ap.add_argument("--known", action="append", default=[],
                    help="earlier plans (glob, repeatable; 'auto' = data/now/*/plan.json and data/layout-moves*.json): "
                         "every one that fits this town (the engine repairs one the town has outgrown, as an elite entry) "
                         "is a candidate of the one search's pick, checked as it is, so the plan is never below an "
                         "earlier plan")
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
                         "the Fortress could still hand the sites in its range (economy.rs fortress_hub)")
    ap.add_argument("--inert-bounce-penalty", type=float, default=None,
                    help=f"walls that earn (default {RULE_DEFAULTS['inert_bounce_penalty']:g}): gold equivalents off "
                         "per simulated bounce per harvest on a building whose bounce does nothing")
    ap.add_argument("--frag-penalty", type=float, default=None,
                    help=f"compact (default {RULE_DEFAULTS['frag_penalty']:g}): gold equivalents per hour off per free "
                         "cell that no free 2 x 2 block covers")
    ap.add_argument("--pocket-guard", action="store_true",
                    help="opt-in (off since 3 Dec: no trap veto, the check score prices a trapped worker in): each "
                         "new best gets the pocket check, and one that traps workers often is not recorded")
    ap.add_argument("--no-pocket-guard", action="store_true", help="the default (kept for old command lines)")
    ap.add_argument("--site-job-penalty", type=float, default=None,
                    help="opt-in (default 0): gold equivalents per hour off per Farm/Lumberyard scaffold the harvest "
                         "finishes within 2 harvests that has nothing to harvest once built (economy.rs site_jobless)")
    ap.add_argument("--walk-to-launch", action="store_true",
                    help="nothing writes the launch into the save (buildings moved by hand): the player walks to it, so "
                         "hand aim keeps the launch x where the launcher can walk (WALK_X). Default: the launch is written "
                         "(the helper, the site's new save) and may stand anywhere on the bottom row")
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
    ap.add_argument("--district-seeds", type=int, default=None, metavar="N",
                    help="retired (4 Dec): the one search's seed list decides every seed's start (engine-rs onesearch.rs, notes/start-order.md); accepted and ignored")
    ap.add_argument("--funnel-seeds", type=int, default=None, metavar="N",
                    help="retired (4 Dec): the one search's seed list decides every seed's start (engine-rs onesearch.rs, notes/start-order.md); accepted and ignored")
    ap.add_argument("--topfree-seeds", type=int, default=None, metavar="N",
                    help="retired (4 Dec): the one search's seed list decides every seed's start (engine-rs onesearch.rs, notes/start-order.md); accepted and ignored")
    ap.add_argument("--zone-seeds", type=int, default=None, metavar="N",
                    help="retired (4 Dec): the one search's seed list decides every seed's start (engine-rs onesearch.rs, notes/start-order.md); accepted and ignored")
    ap.add_argument("--polish-seeds", type=int, default=None, metavar="N",
                    help="retired (4 Dec): the one search's seed list decides every seed's start (engine-rs onesearch.rs, notes/start-order.md); accepted and ignored")
    ap.add_argument("--save-starts", type=int, default=None, metavar="N",
                    help="retired (4 Dec): the one search's seed list decides every seed's start (engine-rs onesearch.rs, notes/start-order.md); accepted and ignored")
    ap.add_argument("--scripted-runs", type=int, default=None, metavar="N",
                    help="simulated harvests per evaluation of the search's score in scripted aim (economy opts "
                         "scripted_runs, default 8; the noise study, 3 Dec)")
    ap.add_argument("--fort-p", type=float, default=None, metavar="P",
                    help="FORTRESS TO THE SITES (engine-rs search.rs FortMove, caps fort_move): the share of trial moves "
                         "that put the Iron Fortress on a free spot whose range covers every open build site (only while "
                         "one is out of its range; default bxp's FORT_P, 0.02; 0: none)")
    ap.add_argument("--fort-start", type=int, default=None, metavar="N",
                    help="... and at the start of each search, the best of up to N such spots replaces the start's when "
                         "it scores higher (default bxp's FORT_START_SPOTS, 32; 0: none)")
    ap.add_argument("--check-every", type=int, default=0, metavar="N",
                    help="each search re-checks its best state on the 64-run check at most every N trial moves and hands "
                         "back the check-best as one more candidate (bxp opts check_every; default 0: off)")
    ap.add_argument("--tidy", type=int, default=None, metavar="N",
                    help="with --assess, the tidy pass on that plan (engine-rs tidy.rs): searches of N moves from "
                         "it where only the harvesters with no tile of their resource in range and the tiles "
                         "nothing harvests move, trade moves on; kept only when the one exact run is higher (default 3000; 0: off)")
    ap.add_argument("--tidy-seeds", type=int, default=None, metavar="K", help="tidy searches (default 4)")
    ap.add_argument("--rounds", choices=("auto", "off", "long", "quick"), default="auto",
                    help="the one search in two rounds inside its budget (engine-rs rounds.rs, notes/search-rounds.md): "
                         "long (the seeds that rebuild the town: half the budget on half the harvest clock, then restarts "
                         "from their best layouts), off (one round), auto (default: the engine's, long for a long time "
                         "budget); quick went with this script's own search (8 Dec) and runs as off")
    ap.add_argument("--elite", default="auto", metavar="PATH|auto|off",
                    help="the elite archive (engine-rs elite.rs: every kind of start's best layout, kept across searches; "
                         "its entries are candidates of the pick and start some seeds): auto (default) = data/elite/<BXP_TOWN or town>.json for a "
                         "timed search, none for an --iters or --bench run; a PATH uses (and updates) that file for any run; off")
    ap.add_argument("--elite-seeds", type=int, default=None, metavar="N",
                    help="with the elite archive: how many seeds that rebuild the town start from its best entries instead "
                         "(default half the seeds)")
    ap.add_argument("--library", default="off", metavar="FILE|save|off",
                    help="the shared layout library's layouts (a near answer {layouts: [...]}, a list, or one upload entry; "
                         "save: the save JSON's own \"library\" key, for tools/ab.py): handed to the engine, whose zoned seeds "
                         "start from them as the website's search does (engine-rs library_pick, library_start); "
                         "tools/layout_now.py fetches them from the site (helper/library.py) and shares the plan")
    ap.add_argument("--elite-read-only", action="store_true",
                    help="use the elite archive's entries but do not update the file (A/B runs from a frozen archive)")
    ap.add_argument("--no-trap-rules", action="store_true",
                    help="the search's score without the trap check and cover slots (engine-rs opts trap_bounces, "
                         "cover_slot_share; the final pick keeps both)")
    ap.add_argument("--no-sequence", action="store_true",
                    help="no in-game move sequence (the default with --aim scripted: the save writer applies the final "
                         f"positions); human aim tries randomised orders for at most {SEQUENCE_SECONDS:g} s")
    ap.add_argument("--engine", choices=["rust"], default="rust", help="engine-rs, the only engine (kept for old command lines)")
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
    ap.add_argument("--one-search", dest="one_search", action="store_true", default=True,
                    help="the default; kept so old command lines work (the one search, `bxp one-search`, is the only "
                         "search since 8 Dec: this script's own search and final pick were deleted)")
    ap.add_argument("--one-search-opt", action="append", default=[], metavar="KEY=JSON",
                    help="set this option of the page's request (engine-rs websearch::search_opts / "
                         "ScoreOpts::from_json), e.g. screenBests=true; repeatable")
    ap.add_argument("--no-staffing", action="store_true",
                    help="keep the save's workers where they are (default: the search may change who works the Gold "
                         "Mines, and so who launches)")
    a = ap.parse_args()
    if a.chain is not None:
        if not (0 <= a.chain < max(1, a.jobs)):
            raise SystemExit(f"--chain {a.chain}: needs 0 <= K < --jobs ({a.jobs})")
        # one thread for everything: the pools and bxp requests below size themselves from os.cpu_count()
        os.cpu_count = lambda: 1
        os.environ["RAYON_NUM_THREADS"] = "1"
        a.rounds = "off"
        if a.elite not in ("auto", "off"):  # the elite archive plans its seeds from the number of seeds (engine-rs elite.rs)
            raise SystemExit("--chain: not with --elite PATH (the archive's seed plan depends on the whole list)")
        a.elite = "off"
    # every bxp child sizes rayon's global pool from this (bxp also reads --jobs itself): --jobs means --jobs threads
    os.environ.setdefault("RAYON_NUM_THREADS", str(max(1, a.jobs)))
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
    elif a.aim == "scripted" and a.one_run != "off" and a.cmd != "selftest" and not a.bench:  # (--bench: as before)
        # helper aim = ONE exact run (4 Dec): the helper fixes the frame time of every scripted harvest (on by
        # default in every helper), so without --frame-dt it is the fixed frame time of the player's rate (else 240 Hz)
        print("helper aim: the harvest runs at the helper's fixed frame time (--frame-dt not given: the player's rate)",
              flush=True)
        set_frame_dt(fixed_dt_for_rate(FRAME["fps"] or DEFAULT_FIXED_HZ))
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
    if a.fort_p is not None:
        ho["fort_p"] = max(a.fort_p, 0.0)
    if a.fort_start is not None:
        ho["fort_start"] = max(a.fort_start, 0)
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
        for k in RULE_KEYS:
            v = getattr(a, k)
            ho[k] = RULE_DEFAULTS[k] if v is None else v
    ho["aim"] = a.aim
    if getattr(a, "walk_to_launch", False):
        ho["walk_to_launch"] = True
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
    configure(lookahead_levels=a.lookahead, harvests_per_hour=a.harvests_per_hour, values=dict(a.value), **ho)
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    global WORKER_NICE
    if a.no_nice:
        WORKER_NICE = 0
    why = rust_engine_problem()
    if why:
        raise SystemExit(f"NO PLAN: engine-rs cannot run this search ({why})")
    if not a.bench:  # one exact run at the planned aim (helper aim, a fixed frame time)
        set_one_run(a.one_run, check=not a.no_one_run_check, written=not a.aim_not_written)
    print("search engine: rust" + (f" (benchmark, {RUST_GAP_ENV}=1: without the rules {', '.join(RUST_GAP)}; not a plan to use)"
                                   if RUST_GAP else ""), flush=True)
    gw = economy.opts_with(CONF["opts"])["goal_weight"]
    print(f"harvests per hour: {a.harvests_per_hour:.2f} ({hph_src}); goal: {a.goal}"
          + (f" ({economy.GOAL_LABEL[a.goal]} valued x{gw:g})" if economy.GOALS[a.goal] else ""), flush=True)
    launch = launch_params()
    stage_time("setup")
    base, start, tiles, late = build_start(a)
    # the town as it stands, as the save staffs and aims it (before a mine is staffed for the search): exact_row's "current"
    as_saved = {k: CONF["opts"].get(k) for k in ("staff", "hut_aim")}
    LAUNCH_AT.clear()
    if a.launch_secs is not None:
        LAUNCH_AT.update(secs=int(a.launch_secs), offline=int(a.offline_secs))
        CONF["opts"]["launch_stock"] = harvest_sim.project_stock(base, SAVE, int(a.launch_secs), int(a.offline_secs))
    CONF["opts"]["staffing"] = not a.no_staffing and sim_mode()  # engine-rs's staffing moves (staffing.rs)
    plan = bool(late) or any(b.planned for b in start if b.id >= 2000)
    if sim_mode():  # staff every Gold Mine without a worker (built or planned) first: it changes the crew
        assign_staff(start, tiles, launch, a.staff)
    if plan:  # planned buildings join the main search (stage 2)
        if late:
            print("note: no room at the start for " + ", ".join(late) + "; placed after the search if room is made")
    t_report = time.time()
    txt, _, _ = report(base, tiles, base, launch, "current (save)")
    print(txt, flush=True)
    _STAGE["report"] = time.time() - t_report
    stage_time("start and the current layout's report")
    if a.tidy is not None:
        TIDY["iters"] = max(0, a.tidy)
    if a.tidy_seeds is not None:
        TIDY["seeds"] = max(1, a.tidy_seeds)
    TIDY["jobs"] = 1 if a.chain is not None else max(1, a.jobs)
    if a.report:
        if a.timeline:
            tl = timeline_rows([{"layout": start, "launch": full_launch(launch)}], tiles, base)[0]
            print(timeline_text("current (save)", tl), flush=True)
        return
    if a.assess:
        plan = json.load(open(a.assess))
        L, why = plan_layout(start, plan, tiles)
        if L is None:
            raise SystemExit(f"--assess {a.assess}: {why}")
        ln = plan_launch(plan, full_launch(launch))
        if plan.get("hut_aim"):  # each hut's direction as the plan's search chose it (else the save's: 9 Dec, the plan's
            configure(hut_aim={int(k): float(v) for k, v in plan["hut_aim"].items()})   # score was not reproduced)
        fa = assess(L, tiles, base, ln)
        # helper aim: also the search's own measure, one exact run at the planned aim (what the pick ranks by)
        orow = {"layout": L, "launch": ln, "ok": fa["ok"], "check": fa["check"]}
        one_run_scores([orow], tiles, base, log=lambda m: None)
        one = f"; one exact run {orow['one_run']:.1f}" if orow.get("one_run") is not None else ""
        print(f"{'OK ' if fa['ok'] else 'NO '} check {fa['check']:.1f}{one}; sites unreached {fa['sites_unreached']}, "
              f"unlocks open {fa['unlock_open']}, dead tiles {fa['n_dead']}; {fa['pocket']}", flush=True)
        plan.update(one_run=orow.get("one_run"), one_run_detail=orow.get("one_detail"))
        if sim_mode() and ONE_RUN["on"] and orow.get("one_run") is not None:
            # the engine's report of this plan (tidy.rs faults) and, with --tidy, what the tidy pass makes of it
            got = tidy(L, tiles, base, ln, log=lambda m: print(m, flush=True))
            rep = TIDY["last"] or {}
            if rep:
                print(f"faults (plan): {rep['faults']['text']}", flush=True)
                plan["faults"] = rep["faults"]
            trows = []
            for L2, ln2, sc, txt in got:
                fa2 = assess(L2, tiles, base, ln2)
                trows.append({**fa2, "layout": L2, "launch": ln2, "score": sc, "label": txt})
            one_run_scores(trows, tiles, base, log=lambda m: None)
            for r in trows:
                print(f"{'OK ' if r['ok'] else 'NO '} one exact run {r['one_run']:.1f} "
                      f"({(r['one_run'] / orow['one_run'] - 1) * 100:+.2f} % on the plan's {orow['one_run']:.1f}), "
                      f"check {r['check']:.1f}: {r['label']}", flush=True)
            if trows and rep:
                k = max(range(len(trows)), key=lambda i: trows[i]["one_run"] or 0)
                print(f"faults (best tidy, {trows[k]['label']}): {rep['results'][k]['faults']['text']}", flush=True)
            plan["tidy"] = [{"one_run": r["one_run"], "check": r["check"], "ok": r["ok"], "label": r["label"],
                             "final": [{"id": b.id, "pos": [b.x, b.y, b.rot]} for b in r["layout"]]} for r in trows]
        if a.timeline:
            tls = timeline_rows([{"layout": start, "launch": full_launch(launch)}, {"layout": L, "launch": ln}], tiles, base)
            print(timeline_text("current (save)", tls[0]), flush=True)
            print(timeline_text("plan", tls[1]), flush=True)
            timeline_check("plan", orow, tls[1], log=lambda m: print(m, flush=True))
            plan.update(timeline=tls[1], timeline_current=tls[0])
        plan.update(acceptable=fa["ok"], check_score=fa["check"], pocket_text=fa["pocket"],
                    sites_unreached=fa["sites_unreached"], dead_tiles=fa["dead"], aim_mode=aim_mode(), goal=a.goal)
        json.dump(plan, open(a.out, "w"), indent=1, default=str)
        print("wrote", a.out)
        sys.exit(0 if fa["ok"] else 1)
    if a.launch_only:
        bl, bv, v0 = best_launch(base, tiles, launch)
        hc0, hc1 = (None, None) if helper_exact() else (harvest_check(base, tiles, launch), harvest_check(base, tiles, bl))
        print(f"launch as saved: {launch_info(launch)}: {v0:.1f} gold equivalents per harvest")
        print(f"best launch:     {launch_info(bl)}: {bv:.1f}")
        for nm, h in () if helper_exact() else (("as saved", hc0), ("best", hc1)):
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
    kept_current = False
    search_due = None  # a timed search's: when the engine should have answered; what comes after it is measured from here
    one_res, seed_rows = None, []
    if a.seconds <= 0 and not a.iters:  # no search: the save's own layout is the proposal (its report and plan files)
        best, best_s = [b.copy() for b in start], total_score(start, tiles, base, launch)[0]
    elif a.bench:
        # the search's speed (tools/bench_search.py): --jobs seeds of one `bxp anneal`, every one from the save's layout
        seeds = [a.seed + k for k in range(max(1, a.jobs))]
        if a.chain is not None:
            seeds = [seeds[a.chain]]
        cur = start_launch(launch, tiles)
        stage_time("search starts")
        t_wall = time.time()
        results = _run_searches_rust(start, tiles, base, launch, a.seconds, seeds, 1 if a.chain is not None else a.jobs,
                                     a.iters or None, {sd: (start, cur) for sd in seeds})
        t_wall = time.time() - t_wall
        stage_time("the search")
        n = sum(st["iters"] for _, _, st in results)
        per = [st["iters"] / max(st["seconds"], 1e-9) for _, _, st in results]
        print(f"bench: {len(seeds)} search(es) on {min(a.jobs, len(seeds))} thread(s) of one bxp anneal, {t_wall:.1f}s wall: "
              f"{n} trial moves = {n / t_wall:.0f}/s in total, {sum(per) / len(per):.0f}/s per search; "
              f"best {max(s for _, s, _ in results):.1f} (scores {', '.join(f'{s:.1f}' for _, s, _ in results)})", flush=True)
        return
    else:
        # THE ONE SEARCH (onecopy, 8 Dec): the helper's and the website's search, exactly (`bxp one-search`: --jobs
        # searches side by side, each a `bxp web-search` given what the page gives seed k, and the page's pick between them,
        # keep::pick_json). Nothing below searches or picks in Python; the reports after it are the usual ones.
        import subprocess
        import websearch_repro  # the page's request (web/app/src/engine/core.ts searchOptions), as the repro sends it
        town_j = json.load(open(a.save))
        if not town_j.get("last_harvest"):  # the launch this script found for the save (launch_params), the engine's too
            lx_, la_ = launch_params()
            town_j["last_harvest"] = {"x": lx_, "aim": list(la_)}
        # the shared library's layouts (--library), handed over as the helper hands them (websearch_repro.library_starts)
        lib_src = None if a.library == "off" else town_j.get("library") if a.library == "save" else a.library
        lib_ = None
        if a.library != "off":  # (one named that cannot be read stops the run)
            try:
                lib_ = websearch_repro.library_starts(lib_src, town_j) if lib_src else None
            except (OSError, ValueError, AttributeError) as e:
                raise SystemExit(f"--library {a.library}: unreadable ({e})")
            if not lib_:
                raise SystemExit(f"--library {a.library}: no layouts in it")
        secs = a.seconds
        if not a.iters:
            if not a.search_seconds_only:
                # before any run of this town: twice what the current layout's report just took (the same reports), + 1 s
                reserve = timing_reserve("after_search", 2.0 * (_STAGE["report"]) + 1.0)
                now = time.time()
                secs = search_seconds(a.seconds, a.deadline or _STAGE["t0"] + a.seconds, now, reserve)
                print(f"search time: {secs:.1f} of {a.seconds:g} s ({now - _STAGE['t0']:.1f} s gone, {reserve:.1f} s "
                      "kept for what comes after the search)", flush=True)
            search_due = time.time() + secs
        ra = argparse.Namespace(**{**vars(a), "seconds": secs, "frame_dt": FRAME["dt"], "library_starts": lib_})
        req = {"town": town_j, "opts": websearch_repro.request(town_j, ra, 0)["opts"], "jobs": max(1, a.jobs)}
        req["opts"]["huts"] = True  # the Gatherer's Huts assigned and aimed in the engine (gatherer::assign_huts), as here before
        # the rounds (engine-rs rounds.rs, as run_rounds here): --rounds auto / long / off; quick is this script's only
        req["opts"]["rounds"] = {"quick": "off"}.get(a.rounds, a.rounds)
        req["opts"]["budgetSeconds"] = a.seconds
        for kv in a.one_search_opt:  # an option of the page's request, for A/B tests (e.g. screenBests=true)
            k_, v_ = kv.split("=", 1)
            req["opts"][k_] = json.loads(v_)
        if a.chain is not None:
            req["only"] = [a.chain]
        # the elite archive (engine-rs elite.rs): a timed search's own file by default, PATH for any run, never with --chain;
        # the engine reads its entries and hands back the archive after the search, this script only keeps the file
        el_path = (None if a.elite == "off" or a.chain is not None else os.path.abspath(a.elite) if a.elite != "auto"
                   else None if a.iters else elite_default_path())
        if el_path:
            ents = elite_load(el_path)
            tag = os.path.basename(os.path.dirname(os.path.abspath(a.save))) + "/" + os.path.basename(a.save)
            req["elite"] = {"entries": ents, "seeds": a.elite_seeds, "update": not a.elite_read_only, "saveTag": tag,
                            "now": time.strftime("%Y-%m-%d %H:%M:%S")}
            print(f"elite archive: {paths.rel(el_path, ROOT)}: {len(ents)} entries" + (" (read only)" if a.elite_read_only else ""),
                  flush=True)
        # earlier plans (--known): handed to the engine as they are, which fits them to this town and checks them in the pick
        known_ = []
        for p_ in (known_paths(a.known, [a.out]) if a.known else []):
            try:
                known_.append({**json.load(open(p_)), "label": paths.rel(p_, ROOT)})
            except (OSError, ValueError) as e:
                print(f"earlier plan {paths.rel(p_, ROOT)} left out: unreadable ({e})", flush=True)
        if known_:
            req["known"] = known_
            print(f"earlier plans: {len(known_)} for the engine to fit and check", flush=True)
        if not rust_caps().get("one_search"):
            raise SystemExit(f"NO PLAN: {RUST_BIN} has no one search (bxp one-search): build it again (tools/build_engine.sh)")
        print(f"one search: {len(req.get('only') or range(req['jobs']))} of {req['jobs']} searches (bxp one-search, the "
              f"helper's and the website's search), " + (f"{a.iters} moves each" if a.iters else f"{a.seconds:g} s"), flush=True)
        q = subprocess.run([RUST_BIN, "one-search"], input=json.dumps(req, separators=(",", ":")), cwd=ROOT,
                           capture_output=True, text=True)
        answered = time.time()
        try:
            got = json.loads(q.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise SystemExit(f"NO PLAN: bxp one-search failed ({q.returncode}): {q.stderr[-800:]}")
        if "error" in got or got.get("pick") is None:
            raise SystemExit(f"NO PLAN: bxp one-search: {got.get('error') or 'no search answered'}")
        for line in got.get("notes") or []:
            print(line, flush=True)
        seeds_k = req.get("only") or list(range(req["jobs"]))
        for k, r in zip(seeds_k, got["seeds"]):
            if "error" in r:
                print(f"  seed {a.seed + k}: ERROR {r['error']}", flush=True)
                continue
            print(f"  seed {a.seed + k}: from {r.get('seedOrigin') or 'the save'}: rank {r.get('rank')}, total "
                  f"{(r.get('score') or {}).get('total', 0):.1f}" + (f", next {r['nextMean']:.1f}" if r.get("nextMean") is not None else "")
                  + (", kept the current layout" if r.get("keptCurrent") else ""), flush=True)
            seed_rows.append({"seed": a.seed + k, "start": r.get("seedOrigin"), "rank": r.get("rank"),
                              "best_score": (r.get("score") or {}).get("total"), "next_mean": r.get("nextMean"),
                              "kept_current": r.get("keptCurrent"), "iters": r.get("iters")})
        r2_ = got.get("round2") or []
        for r in r2_ + (got.get("candidates") or []):
            print(f"  {r.get('seedOrigin') or r.get('error')}: rank {r.get('rank')}, total {(r.get('score') or {}).get('total', 0):.1f}",
                  flush=True)
        one_res = got["result"]
        print("the pick: " + (f"seed {a.seed + seeds_k[got['pick']]}" if got["pick"] < len(seeds_k)
                              else "round 2" if got["pick"] < len(seeds_k) + len(r2_) else "an unsearched candidate")
              + f": {one_res.get('seedOrigin') or 'the save'}, rank {one_res.get('rank')}"
              + (f"; {one_res['assess']['best']}" if one_res.get("assess") else ""), flush=True)
        if el_path and got.get("elite"):
            import tempfile
            os.makedirs(os.path.dirname(el_path), exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".elite-", suffix=".tmp", dir=os.path.dirname(el_path))
            with os.fdopen(fd, "w") as fh:
                json.dump({"version": 1, "entries": got["elite"]}, fh)
            os.replace(tmp, el_path)
            print(f"elite archive ({paths.rel(el_path, ROOT)}): " + ", ".join(f"{e['kind']} {e['value']:.1f}" for e in got["elite"]),
                  flush=True)
        by_id = {b.id: b for b in start}
        best = []
        for q_ in one_res["buildings"]:
            b = by_id[q_["id"]].copy() if q_["id"] in by_id else Bld(q_["id"], q_["type"], q_["x"], q_["y"], q_["rot"], planned=True)
            b.x, b.y, b.rot = q_["x"], q_["y"], q_["rot"] % 4
            best.append(b)
        ln_ = one_res.get("launch") or {}
        launch_best = _launch_of([ln_["x"], ln_["aim"], ln_.get("order"), ln_.get("staff")]) if ln_ else launch
        if one_res.get("staff"):
            configure(staff={int(k): v for k, v in one_res["staff"].items()})
        kept_current = bool(one_res.get("keptCurrent"))
        if one_res.get("hutAim"):  # each hut's direction as the search chose it on its pick (the plan's hut_aim)
            configure(hut_aim={int(k): v for k, v in one_res["hutAim"].items()})
        best_s = total_score(best, tiles, base, launch_best)[0]  # (the pick's score, at the directions it was chosen with)
        plan = False  # the engine's search placed the planned buildings itself (its stage 2)
        stage_time("the one search")
    if plan:  # phase 2: place what did not fit at the start in the room left, then optimise only the planned ones
        # (the engine places them, `bxp place`: the first free spot that closes no resource tile inside the building
        # cluster, the enclosed rule's; Python's place_free only when the rule is switched off and bxp has no `place`)
        for t, b in zip(late, place_late(best, tiles, late, 2100)):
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
            st_on = CONF["opts"].get("staffing")
            CONF["opts"]["staffing"] = False  # the planned buildings only: the pick's workers passed the staffing guard
            try:
                best, best_s = search(best, tiles, base, launch_best, a.plan_seconds, a.seed + 99,
                                      log=lambda m: print(m, flush=True), movable=ids, stats=st2)
            finally:
                CONF["opts"]["staffing"] = st_on
            launch_best = st2.get("launch") or launch_best
        else:
            print("note: no planned building found room, so the layout is the main search's (tools/buy_next.py weighs "
                  "making room, buying land or not building)", flush=True)
    probs = validate(best, tiles)
    if probs:
        raise SystemExit("search ended without a valid layout: " + "; ".join(probs[:5]))
    if sim_mode() and any(b.type == harvest_sim.HUT for b in best) and one_res is None:  # (the one search aims them itself)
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
        for mode in ("scripted",) if helper_exact() else ("human", "scripted"):
            with aim_as(mode):
                scores[mode] = total_score(best, tiles, base, launch_best)[0]
    helper = None
    if sim_mode() and not helper_exact():  # (helper aim: the plan's launch is already the helper's) the helper aims exactly: its own best launch near launch_best, never scored below a person
        h = helper_launch(best, tiles, base, launch_best, human=scores["human"])
        helper = {"launch": launch_info(h["launch"]), "launch_exact": launch_exact(h["launch"]), "score": h["score"],
                  "given": h["given"]}
        print(f"by hand: {scores['human']:.1f}; with the helper aiming: {h['score']:.1f} at x {h['launch'][0]:.4f}, "
              f"{fdlibm.degrees(fdlibm.atan2(h['launch'][1][1], h['launch'][1][0])):.3f} degrees "
              f"({h['given']:.1f} at the by-hand launch)", flush=True)
    stage_time("scores in both aims and the helper's launch")
    exact = None
    if sim_mode() and helper_exact():  # the one exact run of each layout, which every number below comes from
        searched = CONF["opts"]
        CONF["opts"] = {**searched, **as_saved}
        try:
            cur_ = exact_row(a.save, base, tiles, base, launch)
        finally:
            CONF["opts"] = searched
        exact = {"current": cur_, "proposed": exact_row(a.save, best, tiles, base, launch_best)}
    pockets = {}
    if exact:  # no pocket runs and no trap veto in helper aim (4 Dec): trapped None, never a claimed 0 (tools/cycle_gate.py)
        pockets = {k_: {"runs": 1, "trapped": None,
                        "text": "not checked on its own: a trapped worker's loss is in the one exact run's score"}
                   for k_ in exact}
        for k_, v_ in pockets.items():
            print(f"pocket check, {k_}: {v_['text']}", flush=True)
    elif sim_mode():
        pockets = {"current": pocket_check(base, tiles, launch), "proposed": pocket_check(best, tiles, launch_best)}
        for k_, v_ in pockets.items():
            print(f"pocket check, {k_}: {v_['text']}", flush=True)
    rules = {}
    if exact:
        for k_, e_ in exact.items():
            rules[k_] = {"dead": e_["dead"], "tiles": e_["tiles"], "fortress": None, "stone": e_["stone"],
                         "shortfall": e_["shortfall"]}
            print(f"one exact run, {k_}: {e_['score']:.1f} per hour" + (" (launch drawn RED)" if e_["red"] else ""), flush=True)
            print(f"stone, {k_}: {e_['stone']}", flush=True)
            print(f"{e_['free_space']} ({k_})", flush=True)
            print("tiles breaking the rule, " + k_ + ": " + (", ".join(f"{d['name']} #{d['id']} at ({d['x']},{d['y']})"
                                                                     for d in e_["dead"]) or "none"), flush=True)
            print(f"ring rule breakers, {k_}: {ring_text(e_['ring'])}", flush=True)
    elif sim_mode():  # the resource-tile rule; what the Iron Fortress gives (the 64-harvest check's runs / 16 logged runs)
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
    st_jobs, st_changes, st_crew = plan_staffing(best, launch_best) if sim_mode() else ({}, [], [])
    print("who works where: " + ("; ".join(f"{c['name']} #{c['id']}: {c['from'] or 'nobody'} -> {c['to'] or 'nobody'}"
                                          for c in st_changes) or "as in the save"), flush=True)
    out = {"save": paths.rel(a.save, ROOT), "score": best_s, "aim_mode": aim_mode(), "scores": scores, "helper": helper,
           "pocket": pockets, "sequence_error": seq_error,
           "launch_exact": launch_exact(launch_best), "aim": aim_d, "staffing": st_jobs, "staffing_changes": st_changes,
           "crew": st_crew, "staff": CONF["opts"].get("staff") or {},
           "one_run": ONE_RUN["report"] if ONE_RUN["on"] else None, "income": None, "timeline": None,   # (the script's own pick wrote these: gone with it, 8 Dec)
           "frame": {"fps": FRAME["fps"], "jitter": FRAME["jitter"]},  # the frame rate it was scored at (None: engine-rs's default)
           "frame_dt": FRAME["dt"],   # the fixed frame time the plan was scored at (None: the measured frame rate)
           # the world clock's phase at the launch its one exact run scored with (engine harvest::plan_tick_phase): the
           # helper launches when the game's clock is there (the phase-locked launch); None: a spread of runs, no one phase
           "tick_phase": rust_caps().get("plan_tick_phase") if ONE_RUN["on"] else None,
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
    if one_res is not None:  # (a run with no search has no pick to assess)
        fa = assess(best, tiles, base, launch_best)
        cs = fa["check"]
        out["check_score"] = cs
        out["acceptable"] = fa["ok"]
        out["sites"] = fa["sites"]
        out["sites_short"] = fa["sites_short"]
        out["sites_unreached"] = fa["sites_unreached"]
        out["unlock_open"] = fa["unlock_open"]
        out["pocket_text"] = fa["pocket"]
        out["site_min_bp"] = a.site_min_bp
        out["pick"] = one_res.get("seedOrigin")
        out["kept_current"] = kept_current
        out["seeds"] = seed_rows
        for srow in fa["sites"]:
            print(f"site {srow['name']} #{srow['id']} ({srow['state'][1:].lower()}): {srow['bp']:.1f} build points per "
                  f"harvest (needs {srow['req']:g}), {srow['left']} left -> "
                  + (f"{srow['harvests']} harvest(s)" if srow["harvests"] else "never"), flush=True)
        out["one_search"] = {k: one_res.get(k) for k in ("seedOrigin", "rank", "assess", "leaves", "nextMean", "restaff",
                                                          "keptCurrent", "iters")}
    stage_time("final assessment")
    below = None
    if exact:
        below = below_current_why(exact)
        out.update(exact=exact, below_current=below)
        if below:
            print(below, flush=True)
    out["engine"] = "rust"
    out["frame_rate"] = dict(FRAME)
    if RUST_GAP:
        out["engine_rules_gap"] = list(RUST_GAP)
    print(f"search engine used: {out['engine']}", flush=True)
    json.dump(out, open(a.out, "w"), indent=1)
    if aim_md:
        open(os.path.splitext(a.out)[0] + "-aim.md", "w").write(aim_md)
    md = os.path.splitext(a.out)[0] + ".md"
    open(md, "w").write((f"**{below}.**\n\n" if below else "")
                        + summary_md(base, best, tiles, launch, steps, launch_best, aim_md, as_saved if exact else None)
                        + "".join(f"\nPocket check, {k_}: {v_['text']}.\n" for k_, v_ in pockets.items())
                        + "".join(f"\nResource tiles, {k_}: {tiles_text(v_['tiles'])}.\n"
                                  + (f"\nFortress, {k_}: {v_['fortress']['text']}.\n" if v_["fortress"] else "")
                                  for k_, v_ in rules.items()))
    stage_time("plan files")
    if search_due is not None:
        # the engine's overrun of its budget, plus the reports from its answer on (an early answer is not a short report)
        timing_note("after_search", max(0.0, answered - search_due) + (time.time() - answered))
    print("wrote", a.out, md, stem + ".txt", stem + ".png")


if __name__ == "__main__":
    main()
