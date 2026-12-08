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
import threading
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
                         # assessed in check-score order, so the first acceptable one is that search's best acceptable
SCREEN_MAX_ASSESS = 8    # assessments (12 harvests each) per search when none is acceptable: the final screen of 12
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



def launch_red(row, tiles):
    """Whether the game will not launch a candidate row (a red aim preview). The engine's answer when the row has one
    (row["red"], bxp rescore: rules::FirstBounce on the engine's colliders), else FirstBounce here. They differ for a
    building whose collider is not its cells' outline: harvest_sim has the Wishing Well as a square, the game and
    engine-rs as a hexagon, so a launch at its slanted underside in the bottom row (the wedge pocket, zones.rs
    pocket_start) is red here and allowed in the game (the normal's x is 0.37; the game's test is |x| <= 0.1)."""
    if row.get("red") is not None:
        return bool(row["red"])
    if ONE_RUN["on"] and "launched" in row:  # a rescored row always carries the engine's answer (one_run_rescore)
        raise SystemExit("a rescored candidate has no red-launch answer from the engine")
    return FirstBounce(row["layout"], tiles).red(row["layout"], row["launch"])  # hand aim and rows never rescored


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


def stranded(L, tiles, launch):
    """What a layout leaves idle on its one exact run (director, 7 Dec 16:4x, the maintainer watching the 16:38 harvest of a
    20-minute layout: trees left inside building clumps that nothing harvests, Stone Mines grouped with no boulder in
    range): (harvesters: indices of the built harvesters with no tile of their resource in range, tiles: indices of the
    resource tiles no harvester of their resource has in range and the harvest never bounced off)."""
    r1 = relations(L, tiles, launch)
    bm = r1["model"]["b"]
    ix = {b.id: i for i, b in enumerate(L)}
    hv = []
    for i, b in enumerate(L):
        h = bm[i].get("harv")
        if b.planned or "harvest" not in roles(b.type) or not h or not h[2] or h[3] <= 0:
            continue
        reach = (r1.get("reach") or {}).get(b.id) or []
        if not any("tile" in bm[ix[t]] and bm[ix[t]]["tile"][0] == h[0] for t in reach if t in ix):
            hv.append(i)
    idle = [ix[r["id"]] for r in tile_rows(L, r1) if not r["harvesters"] and not (r.get("bounces") or 0) > 0]
    return hv, idle


def coverage(L, tiles, launch):
    """What each harvester reaches and what nothing reaches, on the one exact run (7 Dec: show the problem is
    fixed, not a mean): {"harvesters": [(name, id, resource, tiles of its resource in range)], "idle": {resource:
    [tiles nothing reaches (no harvester in range, never bounced), their capacity at their level summed, how many
    harvesters of that resource the town has]}, "tiles": {resource: all tiles}}."""
    r1 = relations(L, tiles, launch)
    bm = r1["model"]["b"]
    ix = {b.id: i for i, b in enumerate(L)}
    hrows = []
    nharv = {}
    for i, b in enumerate(L):
        h = bm[i].get("harv")
        if b.planned or "harvest" not in roles(b.type) or not h or not h[2] or h[3] <= 0:
            continue
        reach = (r1.get("reach") or {}).get(b.id) or []
        n = sum(1 for t in reach if t in ix and "tile" in bm[ix[t]] and bm[ix[t]]["tile"][0] == h[0])
        hrows.append((b.name, b.id, h[0], n))
        nharv[h[0]] = nharv.get(h[0], 0) + 1
    idle, alltiles = {}, {}
    for r in tile_rows(L, r1):
        res = r["res"]
        alltiles[res] = alltiles.get(res, 0) + 1
        if not r["harvesters"] and not (r.get("bounces") or 0) > 0:
            cap = bm[ix[r["id"]]]["tile"][2] or 0
            e = idle.setdefault(res, [0, 0.0, nharv.get(res, 0)])
            e[0] += 1
            e[1] += cap
    for res in alltiles:
        idle.setdefault(res, [0, 0.0, nharv.get(res, 0)])
    return {"harvesters": hrows, "idle": idle, "tiles": alltiles}


def coverage_text(label, c):
    lines = [f"{label}:"]
    for name, bid, res, n in sorted(c["harvesters"], key=lambda r: (r[2], r[0], r[1])):
        lines.append(f"  {name} #{bid}: {n} {RES_KEY.get(res, res)} tiles in range"
                     + ("  <- NONE" if n == 0 else ""))
    for res, (n, cap, nh) in sorted(c["idle"].items(), key=lambda kv: str(kv[0])):
        nm = RES_KEY.get(res, res)
        lines.append(f"  {nm}: {n} of {c['tiles'].get(res, 0)} tiles nothing reaches (capacity {cap:.0f}); "
                     f"{nh} harvester(s) of it in the town")
    return "\n".join(lines)


def stranded_text(L, s):
    hv, idle = s
    return (f"{len(hv)} harvesters with no tile of their resource in range"
            + (" (" + ", ".join(f"{L[i].name} #{L[i].id} at ({L[i].x},{L[i].y})" for i in hv) + ")" if hv else "")
            + f", {len(idle)} resource tiles nothing harvests")


def tidy(L, tiles, base, launch, log=print):
    """The tidy pass (TIDY, --tidy): from a finished layout, a short near-greedy search (temperature TIDY t0 down to t1)
    with trade moves on (TIDY trade, search.rs TRADE_P), where only the stranded harvesters and idle tiles (stranded())
    move, with every resource tile and every harvester of their resources as the partners a swap or a trade needs
    (scope "all": every building). TIDY seeds such searches of TIDY iters moves each; returns [(layout, launch, search
    score, text)] of those that changed the layout, best first. The caller keeps one only when its one exact run beats
    the layout's own and it keeps every rule (the final pick, pick_final)."""
    s0, mov = tidy_movable(L, tiles, launch)
    log(f"  tidy: {stranded_text(L, s0)}")
    if mov is not None and not mov:
        return []
    req = _rust_request(tiles, base, launch, 0, TIDY["iters"], movable=mov, tune_launch=False,
                        jobs=min(TIDY["seeds"], TIDY["jobs"]))
    if rust_caps().get("trade_moves"):
        req["opts"]["trade_p"] = TIDY["trade"]
    so = {"t0": TIDY["t0"], "t1": TIDY["t1"]} if rust_caps().get("seed_temp") else {}
    req["seeds"] = [{"seed": TIDY_SEED + k, "start": _blds_json(L), "launch": _launch_json(launch), "opts": dict(so)}
                    for k in range(TIDY["seeds"])]
    log(f"  tidy: {TIDY['seeds']} searches of {TIDY['iters']} moves, {'every building' if mov is None else f'{len(mov)} buildings'} "
        f"movable, trade moves {TIDY['trade']:g}, temperature {TIDY['t0']:g} down to {TIDY['t1']:g}")
    res_, errs = _rust_run(req, log=lambda m: None)
    pos0 = {b.id: (b.x, b.y, b.rot) for b in L}
    out = []
    for s in sorted(res_):
        L2, sc, st = _rust_stats(res_[s], L, launch)
        if all(pos0[b.id] == (b.x, b.y, b.rot) for b in L2):
            continue
        n = sum(1 for b in L2 if pos0[b.id] != (b.x, b.y, b.rot))
        s2 = stranded(L2, tiles, st.get("launch") or launch)
        out.append((L2, st.get("launch") or launch, sc, f"tidy seed {s}: {n} buildings moved; {stranded_text(L2, s2)}"))
    for s, e in errs.items():
        log(f"  tidy: seed {s} failed: {e}")
    out.sort(key=lambda t: -t[2])
    return out


def tidy_movable(L, tiles, launch):
    """(stranded(L), the ids the tidy pass may move): the stranded harvesters and idle tiles, with every resource tile
    and every built harvester of their resources as partners; None (every building) for TIDY scope "all"; an empty
    set when nothing is stranded."""
    s0 = stranded(L, tiles, launch)
    hv, idle = s0
    if TIDY["scope"] == "all":
        return s0, None
    if not hv and not idle:
        return s0, set()
    bm = model(L)["b"]
    res = {bm[i]["harv"][0] for i in hv} | {bm[i]["tile"][0] for i in idle if "tile" in bm[i]}
    mov = {L[i].id for i in hv + idle}
    for i, b in enumerate(L):
        if b.planned:
            continue
        if "tile" in bm[i] and bm[i]["tile"][0] in res:
            mov.add(b.id)
        h = bm[i].get("harv")
        if "harvest" in roles(b.type) and h and h[2] and h[0] in res:
            mov.add(b.id)
    return s0, mov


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
# path-aware moves (engine-rs search.rs path_p; caps path_moves; one-run scoring only): the share of building moves that
# put a tile still holding stock after the exact run on a cell the workers' paths cross most, or move a building a path
# dead-ends on (sim::path_info)
PATH_P = {"p": 0.0, "compact": 0.0}
# trade moves (engine-rs search.rs TRADE_P; caps trade_moves): the share of trial moves where a building of several cells
# takes a spot whose occupants fit wholly inside its footprint, they moving into the cells it left. None: engine-rs's
# default (search.rs TRADE_P); main() sets it from --trade-moves.
TRADE = {"p": None}
# the tidy pass (tidy(), --tidy N): after the final pick, TIDY seeds near-greedy searches of N moves each from the pick
# with trade moves on, where only the stranded harvesters and idle tiles move (scope "stranded"; "all": every
# building); one is kept only when its one exact run beats the pick and it keeps every rule. iters 0: off.
# On by default (3,000 moves x 4 seeds; 8 Dec, tools/ab.py on his town at 25 Hz, 16 paired chains: +0.62 % +- 0.30 SE,
# higher in 14 of 16, none lower; his 19:45 layout +19.8 %, the 16:38 20-minute plan +24.6 %; about 40 s on one thread
# for his town, ~10-15 s on four; notes/search-tidy.md).
# The launch stays the pick's (no launch moves: the tidy moves buildings only, as no other step after the pick re-tunes
# it). jobs: threads for the TIDY seeds (main(): 1 for a --chain job, as ab.py declares one thread a chain).
TIDY = {"iters": 3000, "seeds": 4, "trade": 0.05, "t0": 1.0, "t1": 0.3, "scope": "stranded", "jobs": 4}
TIDY_SEED = 7001
# --exit-moves P: engine-rs opts exit_p (search.rs EXIT_P): the share of trial moves that take a tile a piercing worker
# left the town through off the edge. None: engine-rs's default.
# --edge-safe / --no-edge-safe: every seed starts with its pierced tiles off the edge (seeds.rs edge_safe); None: engine-rs's
# default (seeds.rs EDGE_SAFE, on since 8 Dec: his save lost 8 of 17 workers through pierced edge tiles at 25 Hz)
EXIT = {"p": None, "edge_safe": None}
# --short-clock K: every second seed (the 2nd, 4th, ... of the run's list) searches with its harvests on K of the
# harvest clock (engine-rs opts clock_scale, score.rs ScoreCtx.clock_scale); the pick is still made on the real clock.
# None or 1: every seed on the real clock. --short-clock-until F (engine-rs opts clock_until, search.rs AnnealOpts): such a
# seed spends the first F of its budget on the short clock, then goes on from its best layout on the real clock (0: the
# whole budget on the short clock).
SHORT = {"k": None, "until": 0.0, "all": False}  # all (--short-clock-seeds all): every seed, not every second one
# --bp-until F (early build points, fp-a 7 Dec): every second seed (or all: --bp-until-seeds all) searches with a score
# that counts only the build points given in the first F of the harvest clock (engine-rs opts bp_until, score.rs
# ScoreCtx.bp_until); the harvest itself, its resources and gold stay on the whole clock, and the pick and every reported
# score are the true run (bxp rescore never sees it). None or 1: every point counts. Independent of --short-clock.
BP_UNTIL = {"f": None, "all": False}
# --pocket-seeds all: every seed's own start gets the wedge pocket (engine-rs zones.rs pocket_start through opts
# pocket: the Wishing Well into the bottom row and the launch into the wedge under it; notes/wedge-pocket.md). auto: the
# engine's own choice (a full town's top-block seed starts from it).
# --lock-wedge on|off (engine-rs zones.rs wedge_lock through opts lock_wedge; one-run scoring): the Wishing Well stays in its
# wedge and the launch in it for the whole search. None: the engine's default (onesearch.rs LOCK_WEDGE).
LOCK = {"on": None}
POCKET = {"all": False, "seeds": set()}  # "seeds": the seed list's own pocket seeds (onesearch.rs POCKET_ALL)
# ROUNDS (rounds, 7 Dec; the maintainer: "make the default search do those rounds by itself"; notes/search-rounds.md): in one-run
# scoring with the aim written a search can run in two rounds inside its budget. Round 1 is the usual seed list on a share
# of the budget. Hand-over: every round-1 best gets its one exact run on the real clock, and the best layout and the best
# of another seed go on. Round 2: the seeds start from those layouts on the real clock (ROUND_PLAN). The final pick is over
# the rows of both rounds, by the one exact run on the real clock. Two presets (ROUND_PRESETS):
#   long   last night's hand rounds: the seeds that rebuild the town (zoned, funnel, top block) spend half the budget on
#          half the harvest clock (it rewards a crew that is fast early and a town cleared early), then restart from their
#          two best layouts; the other seeds search their whole budget beside both rounds, so their rows are the ones the
#          search without rounds gives. It needs about 60,000 moves a round to ripen a rebuilt town (his 7 Dec save, the
#          numbers in notes/search-rounds.md), so "auto" runs it for a time budget of ROUNDS_LONG_SECONDS or more.
#   quick  every seed takes part; round 1 has a third of the budget, then every seed restarts from the leader. Measured and
#          NOT chosen by "auto": on his save its gain is inside the noise (+3,900 at 12,000 moves over 6 seeds, 3 better and
#          3 worse) and 4 of 10 benchmark towns fell 1 to 2.6 %. Kept as --rounds quick for measuring.
# ROUNDS["mode"] (--rounds): "auto" (long from ROUNDS_LONG_SECONDS of time budget on, else one round), "long", "quick", "off".
ROUNDS = {"mode": "auto"}
ROUND_PRESETS = {"quick": {"share": 1 / 3, "k": None, "keep": False}, "long": {"share": 0.5, "k": 0.5, "keep": True}}
ROUNDS_LONG_SECONDS = 1200.0
ROUND_TOP = 2  # the hand-over's layouts: the best one, and the best of another line (the round-1 seed a layout descends from)
ROUND_SEED = 1000  # a round-2 seed's number: its round-1 seed + this
# round 2's starts, seed by seed in turn: (which of the hand-over's layouts, at the polish seeds' low temperature, the
# wedge pocket put in). From the leader at the usual temperature gave the best restarts (his save, 28 of them at 12,000
# moves: mean 582,654; at low temperature 584,387; with the pocket 572,590, and some of those never recover), and 2 of 8
# picks came from the second line.
ROUND_PLAN = ((0, False, False), (0, True, False), (1, False, False), (0, False, True), (0, False, False), (1, True, False),
              (0, True, False), (1, False, True))
SEED_OPTS = {}  # {seed: bxp anneal opts} a round sets for its seeds (_run_searches_rust)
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
    if PATH_P["p"] > 0 and rust_caps().get("path_moves"):
        opts["path_p"] = PATH_P["p"]
    if PATH_P["compact"] > 0 and rust_caps().get("compact_moves"):
        opts["compact_p"] = PATH_P["compact"]
    if TRADE["p"] is not None and rust_caps().get("trade_moves"):
        opts["trade_p"] = TRADE["p"]
    if EXIT["p"] is not None and rust_caps().get("exit_moves"):
        opts["exit_p"] = EXIT["p"]
    if EXIT["edge_safe"] is not None and rust_caps().get("edge_safe"):
        opts["edge_safe"] = EXIT["edge_safe"]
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


_REQUEST_LOCK = threading.Lock()  # building a `bxp anneal` request (_run_searches_rust)
_RUST_PROCS = set()  # the `bxp anneal` processes running now (run_rounds runs two at a time and ends both when one fails)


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
        _RUST_PROCS.add(p)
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
            _RUST_PROCS.discard(p)
            if timer:
                timer.cancel()
            te.join(5)
    if killed.is_set():
        log(f"bxp anneal TIMED OUT after {timeout:.0f}s: {len(results)} of {len(req['seeds'])} seeds finished")
    elif rc != 0 and not errors:
        raise SystemExit(f"bxp anneal failed ({rc}): {''.join(err)[-2000:]}")
    return results, errors


# --chain K (tools/ab.py): the full --jobs seed list this one chain was cut from, so a seed's place in the list (every
# second seed on the short clock or early build points) is the one it has in the full search
SEED_LIST = {"full": None, "variant": {}, "table_seed": None}
# the shared layout library's layouts (--library; helper/library.py): passed to the engine in every search request, which
# maps them onto this town and starts zoned seeds from them (engine-rs anneal.rs library_specs, layout.rs library_pick)
LIBRARY_LAYOUTS = []


def short_clock_seed(seeds, s):
    """Whether seed s of this run's list searches on the short clock (SHORT): every second one, in one-run scoring."""
    k = SHORT["k"]
    seeds = SEED_LIST["full"] or seeds
    return bool(k and k < 1.0 and ONE_RUN["on"] and rust_caps().get("clock_scale") and s in seeds and (SHORT["all"] or seeds.index(s) % 2 == 1))


def bp_until_seed(seeds, s):
    """Whether seed s of this run's list counts only its early build points (BP_UNTIL): every second one, in one-run scoring."""
    f = BP_UNTIL["f"]
    seeds = SEED_LIST["full"] or seeds
    return bool(f and f < 1.0 and ONE_RUN["on"] and rust_caps().get("bp_until") and s in seeds and (BP_UNTIL["all"] or seeds.index(s) % 2 == 1))


def _run_searches_rust(start, tiles, base, launch, seconds, seeds, jobs, iters, starts, aims, timeout):
    """run_searches on engine-rs: every seed's whole search in one `bxp anneal` (jobs rayon threads), streamed (run_searches
    screens the bests after: screen_seeds). A seed that cannot search or fails there ends the run with the reason."""
    # _aim_for sets CONF["opts"] for a moment and _rust_request reads it: one search at a time through here (run_rounds
    # builds two requests at once, on two threads; review of the rounds, 7 Dec)
    with _REQUEST_LOCK:
        for s in seeds:
            with _aim_for(aims.get(s)):
                why = rust_engine_problem(starts.get(s, (start, launch))[0])
                if why is not None:
                    raise SystemExit("NO PLAN: engine-rs cannot run this search: " + f"seed {s}: {why}")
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
    if named and SEED_LIST["table_seed"] is not None:  # --chain: the seed the full search measures the piece table with
        req["strategy_table_seed"] = SEED_LIST["table_seed"]
    if named and LIBRARY_LAYOUTS:  # the shared library (--library): the engine's to map, pick and repair
        req["library"], req["library_runs"] = LIBRARY_LAYOUTS, len(SEED_LIST["full"] or seeds)
    for s in seeds:
        s0, l0 = starts.get(s, (start, launch))
        spec = ({"seed": s} if strat else {"seed": s, "strategy": named[s]} if s in named
                else {"seed": s, "start": _blds_json(s0), "launch": _launch_json(l0)})
        if s in named and s in SEED_LIST["variant"]:  # --chain: the variant this seed has in the full list
            spec["variant"] = SEED_LIST["variant"][s]
        if aims.get(s):
            spec["opts"] = {"aim": aims[s]}
        if ruin and s in named and named[s] in rust_caps().get("ruin_kinds", ()):
            spec.setdefault("opts", {}).update(ruin)
        if s in POLISH_SEEDS and rust_caps().get("seed_temp") and not strat:
            spec.setdefault("opts", {}).update(t0=POLISH_SEEDS[s][0], t1=POLISH_SEEDS[s][1])
        if (POCKET["all"] or s in POCKET["seeds"]) and ONE_RUN["on"] and rust_caps().get("pocket"):
            spec.setdefault("opts", {})["pocket"] = True
        if LOCK["on"] is not None and ONE_RUN["on"] and rust_caps().get("lock_wedge"):
            spec.setdefault("opts", {})["lock_wedge"] = LOCK["on"]
        if short_clock_seed(seeds, s):
            spec.setdefault("opts", {}).update(clock_scale=SHORT["k"])
            if SHORT["until"] and rust_caps().get("clock_until"):
                spec["opts"]["clock_until"] = SHORT["until"]
        if bp_until_seed(seeds, s):
            spec.setdefault("opts", {}).update(bp_until=BP_UNTIL["f"])
        if SEED_OPTS.get(s):  # a round's own options for this seed (run_rounds)
            spec.setdefault("opts", {}).update(SEED_OPTS[s])
        req["seeds"].append(spec)
    # the zoned and polish seeds are extra seeds: a thread each on top of --jobs, so a timed search keeps its wall time
    n = min(max(1, jobs) + sum(1 for s in seeds if named.get(s) in rust_caps().get("ruin_kinds", ()) or s in POLISH_SEEDS or s in SAVE_EXTRA),
            len(seeds))
    req["jobs"] = n  # bxp sizes its thread pool from the request (review, 3 Dec: the extra threads never reached it)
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
            if res[s].get("origin"):
                out[-1][2]["origin"] = res[s]["origin"]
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
    ok &= selftest_pick_build_first()
    ok &= selftest_pick_1741()
    ok &= selftest_gold_band()
    ok &= selftest_forecast_spec()
    ok &= selftest_shortfall_wording()
    ok &= selftest_trap_pick()
    ok &= selftest_one_run()
    ok &= selftest_rounds()
    ok &= selftest_staff()
    ok &= selftest_pack()
    ok &= selftest_pick_untrapped()
    ok &= selftest_red_preview()
    return ok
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


def selftest_red_preview(path=os.path.join(ROOT, harvest_sim.H5_FIXTURE)):
    """A launch the game will not fire (red aim preview: preview_red) is never chosen: the rule itself, FirstBounce.red on
    the pre-harvest-5 town (x 16.93 at 20 degrees first hits a row-0 bottom face: red, as preview_polyline draws it; the
    fixture's own launch is white), pick_final drops a red row however high its check, and best_launch values it at
    minus infinity."""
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
        row = {"ok": True, "trapped": 0, "unlock_open": 0, "n_dead": 0, "sites_unreached": 0, "sites_short": 0,
               "layout": L}
        rows = [{**row, "launch": red, "check": 9000.0, "label": "red"},
                {**row, "launch": own, "check": 100.0, "label": "white"}]
        p, acc = pick_final(rows, tiles, log=lambda m: None)
        g2 = p is not None and acc and p["label"] == "white"
        v = best_launch(L, tiles, red, step_tiles=8.0, step_deg=70.0, runs=2, log=lambda m: None)[2]
        g3 = v == -math.inf
    finally:
        SAVE = saved
        CONF["opts"].clear()
        CONF["opts"].update(conf)
    print(("OK   " if g0 else "FAIL ") + "x 16.93, 20 deg is drawn red (preview_polyline)")
    print(("OK   " if g1 else "FAIL ") + "FirstBounce.red: the red launch is red, the fixture's own is not")
    print(("OK   " if g2 else "FAIL ") + f"pick_final drops a red-preview row (check 9000) for a white one (check 100): "
          f"{p and p['label']!r}")
    print(("OK   " if g3 else "FAIL ") + f"best_launch values the red launch at minus infinity ({v})")
    return g and g0 and g1 and g2 and g3


def selftest_pack(path=os.path.join(ROOT, "data/fixtures/save-2dec-2342.json")):
    """On the 23:42 save of 2 Dec (day 31: the town whose layout-now run found no acceptable layout, Wheat Fields out
    of every harvester's range), scripted aim, goal build:
      - the save breaks the range rule (Wheat Fields #0, #25, #31) and repair_pairs sees its wheat
        fields and forests (2 harvesters each);
      - pack_layout on the save, both modes and both spot orders, puts every wheat field and forest in a harvester's
        range (a valid layout);
      - stone_stock: the boulders hold 73 full (3 at level 1, 10 at level 2, 8 at level 3), 51 in the save;
      - the hit rule: a boulder bounced 2.0 times on average but in only 25 % of the runs breaks it; hit in every run
        it passes;
      - fortress_check on an Iron Fortress cluster start gives > 0 build points to the build sites in its range."""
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
            and all(len(hs) == 2 for _, hs in pairs),
            f"23:42 save: Wheat Fields #0, #25, #31 out of range (got {sorted(out_of_range(L))}); "
            f"{len(pairs)} wheat/forest tiles with 2 harvesters each")
        for mode in ("broken", "all"):
            for order in ("near", "rows"):
                r = pack_layout(L, tiles, mode, order)
                chk(r is not None and not r[2] and not out_of_range(r[0]) and not validate(r[0], tiles),
                    f"pack_layout({mode}, {order}) on the save: every wheat field and forest in a harvester's range"
                    + (f" ({r[1]} moved)" if r else " (no room)"))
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
        fs_ = fortress_start(L, tiles, L, launch, log=lambda m: None)
        if fs_ is None:
            chk(False, "fortress_start found an Iron Fortress cluster on the 23:42 save")
        else:
            fc = fortress_check(fs_[0], tiles, fs_[1])
            chk(fc["in_range"] and fc["bp"] > 0, f"fortress_check on the cluster start: {fc['text']}")
    finally:
        SAVE = saved
        CONF["opts"] = conf
        _CACHE.clear()
    return ok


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
    bad = dict(row, label="seed 1", check=5000.0, ok=False, sites_unreached=1)  # (failing = a site never reached, 4 Dec)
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
        # the staffing guard compares the one exact run itself, never the near-tie break (a pick with next_mean set)
        searched = dict(lucky, next_mean=1000.0, tie_top=1600.0)
        g &= staffing_better(searched, dict(row0, one_run=1500.0)) and not staffing_better(dict(row0, one_run=1500.0), searched)
        g &= _staff_value(searched) == (1, 1600.0) and not staffing_better(dict(steady, ok=False), dict(row0, one_run=10.0))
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


def selftest_rounds(iters=40):
    """Rounds (run_rounds). long: the rebuild seeds search half the budget on the short clock, then as many seeds start
    round 2 from a round-1 best on the real clock, and a seed that does not rebuild searches as it does without rounds
    (the same best, layout and bests as run_searches_only alone gives it). quick: every seed takes part, round 1 a third.
    The same request twice gives the same rows; auto (rounds_preset) is long from 20 minutes of time budget, else one round."""
    global RUST_CAPS_OVERRIDE
    saved = (dict(ONE_RUN), dict(FRAME), CONF["opts"], RUST_CAPS_OVERRIDE, dict(ROUNDS), os.environ.get(RUST_GAP_ENV))
    os.environ[RUST_GAP_ENV] = "1"
    g, why = True, ""
    try:
        CONF["opts"], FRAME["dt"] = {**saved[2], "aim": "scripted"}, 1 / 240
        ONE_RUN.update(on=True, check=False, report=None, written=True)
        launch = launch_params()
        base, start, tiles, _ = build_start(argparse.Namespace(scaffold="", start_from="", extra_chunk=[],
                                                               no_reserve=False, plan=""))
        seeds, rebuild = [3, 4, 5], [3, 4]
        key = lambda r: (r[1], [b.pos() for b in r[0]], r[2]["launch"], r[2]["iters"])  # noqa: E731
        runs = []
        with contextlib.redirect_stdout(open(os.devnull, "w")):
            for preset in ("long", "long", "quick"):
                mix = {sd: (start, launch, "the save") for sd in seeds}
                all_seeds, out = run_rounds(preset, start, tiles, base, launch, 0, seeds, rebuild, iters, {}, {}, mix)
                runs.append((all_seeds, out, mix))
            alone = run_searches_only(start, tiles, base, launch, 0, [5], 1, iters, {}, {})
        all_seeds, out, mix = runs[0]
        by = dict(zip(all_seeds, out))
        r2 = [sd + ROUND_SEED for sd in rebuild]
        bests1 = {tuple(b.pos() for b in L) for sd in rebuild for L, _, _ in by[sd][2]["bests"] + [(by[sd][0], 0, 0)]}
        q_seeds, q_out, _ = runs[2]
        qby = dict(zip(q_seeds, q_out))
        it1 = int(round(iters / 3))
        ROUNDS["mode"] = "auto"
        pick = lambda sec, it: rounds_preset(sec, it, seeds, rebuild, {})  # noqa: E731
        checks = (("long: round 2's seeds follow the others", all_seeds == seeds + r2),
                  ("long: round 1 has half the moves", all(by[sd][2]["iters"] == iters // 2 for sd in rebuild)),
                  ("long: round 2 has the rest", all(by[sd][2]["iters"] == iters - iters // 2 for sd in r2)),
                  ("long: round 2 starts from a round-1 best", all(tuple(b.pos() for b in mix[sd][0]) in bests1 for sd in r2)),
                  ("long: a seed that does not rebuild is unchanged", key(by[5]) == key(alone[0])),
                  ("every seed is screened", all(isinstance(st.get("screened"), list) for _, _, st in out + q_out)),
                  ("the same twice", [key(r) for r in out] == [key(r) for r in runs[1][1]]),
                  ("quick: every seed takes part", q_seeds == seeds + [sd + ROUND_SEED for sd in seeds]),
                  ("quick: a third, then the rest", all(qby[sd][2]["iters"] == it1 for sd in seeds)
                   and all(qby[sd + ROUND_SEED][2]["iters"] == iters - it1 for sd in seeds)),
                  ("auto: one round under 20 minutes and with --iters, long from 20 minutes",
                   (pick(120.0, None), pick(ROUNDS_LONG_SECONDS, None), pick(0, 500000)) == (None, "long", None)),
                  ("no seed option left behind", not SEED_OPTS))
        ROUNDS["mode"] = "quick"
        checks += (("quick: a hand-aim seed takes no part", rounds_preset(120.0, None, [3, 4], [], {3: "human"}) is None),)
        ROUNDS["mode"] = "off"
        checks += (("off", pick(5000.0, None) is None),)
        why = ", ".join(name for name, ok_ in checks if not ok_)
        g = not why
    finally:
        ONE_RUN.clear()
        ONE_RUN.update(saved[0])
        FRAME.clear()
        FRAME.update(saved[1])
        ROUNDS.clear()
        ROUNDS.update(saved[4])
        SEED_OPTS.clear()
        CONF["opts"], RUST_CAPS_OVERRIDE = saved[2], saved[3]
        RUST_GAP[:] = []
        if saved[5] is None:
            os.environ.pop(RUST_GAP_ENV, None)
        else:
            os.environ[RUST_GAP_ENV] = saved[5]
    print(("OK   " if g else "FAIL ") + f"rounds: long (seeds 3, 4 search {iters // 2} moves on half the clock, seeds 1003, 1004 go on "
          f"from their bests, seed 5 searches as without rounds), quick (every seed: a third, then the rest from the bests), "
          f"auto by the budget" + (f" (FAILED: {why})" if why else ""))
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
    """The tidy pass (tidy()) on the save: every layout it returns moved only buildings tidy_movable allows, kept the
    launch it was given (buildings only), and is the same on 1 thread and on 2 (an ab.py chain job runs it on 1)."""
    saved = dict(TIDY)
    ok = True
    try:
        launch = launch_params()
        base, start, tiles, _ = build_start(argparse.Namespace(scaffold="", start_from="", extra_chunk=[],
                                                               no_reserve=False, plan=""))
        TIDY.update(iters=iters, seeds=seeds, scope="stranded")
        s0, mov = tidy_movable(start, tiles, launch)
        runs = {}
        for jobs in (1, 2):
            TIDY["jobs"] = jobs
            runs[jobs] = tidy(start, tiles, base, launch, log=lambda m: None)
        pos0 = {b.id: (b.x, b.y, b.rot) for b in start}
        key = lambda got: [(sc, [b.pos() for b in L2], _launch_json(ln)) for L2, ln, sc, _ in got]  # noqa: E731
        moved = {b.id for L2, _, _, _ in runs[1] for b in L2 if pos0[b.id] != (b.x, b.y, b.rot)}
        g = (key(runs[1]) == key(runs[2]) and moved <= (mov or set())
             and all(_launch_json(ln) == _launch_json(launch) for _, ln, _, _ in runs[1]))
        ok &= g
        print(("OK   " if g else "FAIL ") + f"tidy pass, {seeds} x {iters} moves: {len(runs[1])} changed layout(s), "
              f"{len(moved)} buildings moved, all of the {len(mov or ())} it may move ({stranded_text(start, s0)}); "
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
    cur = start_launch(launch, tiles)
    save_check = next((r["check"] for r in known if r["path"] == "current (save)"), -math.inf)
    plans = [r for r in known if not r["path"].startswith("current (save)") and r["check"] > save_check]
    out = {}
    nplan = 0
    # the pack seeds' starts, all from engine-rs at once (clusters.rs PackSeq; base None: no Fortress cluster, as before)
    n_pack = sum(1 for k in range(len(seeds)) if START_ROTATION[k % len(START_ROTATION)] == "pack")
    packs = iter(pack_starts(start, tiles, base if base is not None else start, launch, n_pack, no_fort=base is None, log=log))
    for k, sd in enumerate(seeds):
        kind = START_ROTATION[k % len(START_ROTATION)]
        if kind == "pack":
            r = next(packs)
            out[sd] = r if r is not None else (start, cur, "the save")
        elif kind == "plan" and plans:
            r = plans[nplan % len(plans)]
            nplan += 1
            out[sd] = (r["layout"], r["launch"], f"earlier plan {r['path']}")
        elif kind == "random":
            L, what = random_start(start, tiles, base if base is not None else start, launch, sd)
            out[sd] = (L, cur, what)
        else:
            out[sd] = (start, cur, "the save")
    return out


# Start kinds (Director, 4 Dec): every search records per kind of start its best and which kind won, and adds one line to a
# tally kept across searches and benchmark towns (tools/start_tally.py reads it and names the kinds that never win).
START_TALLY = os.environ.get("BXP_START_TALLY") or os.path.expanduser("~/.local/state/bxp/start-kinds.jsonl")
START_KINDS = (("elite ", "elite"), ("round 2: ", "round 2"), ("Well + Fortress", "well + fortress"), ("beside an unbought plot", "gap"), ("funnel", "funnel"), ("top block", "top block"), ("zoned", "zoned"), ("polished", "polish"), ("district", "district"),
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
TIMELINE = {}  # timeline_report's result, kept in the plan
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


def timeline_report(pick, rows, tiles, base, log=print):
    """The current layout's and the pick's one exact run through time (timeline_rows, one-run scoring with the aim
    written only): printed, and returned as {label: timeline} for the plan. {} when it does not apply or the engine
    has no timeline."""
    if not (exact_aim() and pick and pick.get("layout")):
        return {}
    cur = next((r for r in rows if r.get("label", "").startswith("earlier: current (save)") and r.get("layout")), None)
    todo = [(n, r) for n, r in (("current", cur), ("pick", pick)) if r]
    try:
        tls = timeline_rows([{"layout": r["layout"], "launch": r["launch"]} for _, r in todo], tiles, base)
    except SystemExit as e:
        log(f"timeline: not available ({e})")
        return {}
    out = {}
    for (name, r), tl in zip(todo, tls):
        out[name] = tl
        log(timeline_text(name, tl))
        timeline_check(name, r, tl, log)
    return out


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


def start_kind_report(rows, pick, town=None, log=print):
    """Per start kind: its best row by the final pick's rank, how close it came to the pick, and the winner's kind. Prints a
    table and appends one line to START_TALLY. Returns {kind: best value}."""
    best = {}
    for r in rows:
        k = r.get("start_kind")
        if k is None or not r.get("ok", True):
            continue
        v = _staff_value(r)
        if k not in best or v > best[k]:
            best[k] = v
    win = pick.get("start_kind") if pick else None
    ptop = _staff_value(pick) if pick else None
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


def known_plans(start, tiles, base, launch, specs, exclude=(), log=print, jobs=None, retune=True, extra=()):
    """Every earlier plan that still fits this town, scored on this save: [{path, layout, launch, score, check}],
    best check score first. The save's own layout and launch is one of them (path 'current (save)'); with retune, the
    current layout at its re-tuned launch too (else the caller adds it: start_retune / finish_retune). extra: more rows
    {path, layout, launch, ...} to score alike (the elite archive's)."""
    cur = start_launch(launch, tiles)
    rows = [{"path": "current (save)", "layout": [b.copy() for b in start], "launch": cur}] + [dict(r) for r in extra]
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
            rows.append({"path": paths.rel(p, ROOT), "layout": L, "launch": start_launch(plan_launch(plan, cur), tiles)})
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
    log(f"earlier plans: {sum(not r['path'].startswith('current (save)') and 'elite_kind' not in r for r in rows)} fit this town, "
        f"{len(skipped)} do not (other buildings or no room)" + (f"; {len(extra)} from the elite archive" if extra else "") + "; "
        f"scored on this save ({aim_mode()} aim; check = {CHECK_RUNS} harvests over the aim spread):")
    for r in rows[:8]:
        log(f"  {'OK ' if r['ok'] else 'NO '} check {r['check']:8.1f}  score {r['score']:8.1f}  sites unreached "
            f"{r['sites_unreached']}, pocket runs {r['trapped']}, dead tiles {r['n_dead']}  {r['path']}")
    return rows


# ---------------------------------------------------------------- the elite archive (chainfast, director 7 Dec 16:3x)
# The best layout of each kind of start, kept across searches (one small JSON per town), so a layout matured over tens of
# thousands of moves is not rebuilt from scratch by every search: its entries go into the final pick as rows (scored on
# this save like every row) and the best of them start some of the search's chains (ELITE["seeds"]). After the pick every
# kind's best row on this save becomes that kind's entry. Read and written by timed searches only (--seconds); --iters
# runs (benchmarks, tests, A/Bs) leave it alone unless --elite names a file, so they stay reproducible.
ELITE = {"path": None, "seeds": None, "entries": [], "seeded": {}}
ELITE_MAX = 8  # entries kept (one per kind, the best first)
ELITE_MIN_OVERLAP = 0.8  # an entry whose built buildings are less than this share of the save's is another town's: skipped


def elite_default_path():
    """data/elite/<town>.json under the checkout (git-ignored): BXP_TOWN names the town, else "town" (his own)."""
    town = re.sub(r"[^A-Za-z0-9_.-]+", "-", os.environ.get("BXP_TOWN") or "town")
    return os.path.join(ROOT, "data", "elite", f"{town}.json")


def elite_load(path):
    try:
        d = json.load(open(path))
    except (OSError, ValueError):
        return []
    return [e for e in (d.get("entries") or []) if e.get("final") and e.get("kind")]


def elite_repair(start, entry, tiles):
    """An archive entry's layout on this town: (layout, None) or (None, reason). Like plan_layout, but a town that changed
    since (a building bought, sold or upgraded) is repaired rather than refused: a building of this save the entry has
    (same id and type) takes the entry's position when it fits; one it does not have, or whose position no longer fits,
    keeps its spot in the save if free, else the first free one; the entry's buildings this save does not have are dropped."""
    fin = {f["id"]: f for f in entry.get("final") or []}
    built = [b for b in start if not b.planned]
    same = sum(1 for b in built if b.id in fin and fin[b.id]["type"] == b.type and not fin[b.id].get("planned"))
    if not built or same < ELITE_MIN_OVERLAP * len(built):
        return None, f"another town ({same} of this save's {len(built)} buildings in it)"
    L, loose, occ = [], [], set()
    for b in start:
        f = fin.get(b.id)
        c = b.copy()
        if f and f["type"] == b.type:
            c.x, c.y, c.rot = f["pos"]
            cs = c.cells()
            if all(x in tiles and x not in occ for x in cs):
                L.append(c)
                occ |= set(cs)
                continue
        loose.append(b.copy())
    for c in loose:  # keep its spot in the save if free, else the first free one
        if not all(x in tiles and x not in occ for x in c.cells()):
            p = place_free(L, tiles, c.type, c.id)
            if p is None:
                return None, f"no room for {c.name} #{c.id}"
            c.x, c.y, c.rot = p.x, p.y, p.rot
        L.append(c)
        occ |= set(c.cells())
    order = {b.id: i for i, b in enumerate(start)}
    L.sort(key=lambda b: order[b.id])
    probs = validate(L, tiles)
    if probs:
        return None, "does not fit: " + probs[0]
    return L, f"{len(loose)} building(s) put back" if loose else None


def elite_rows(start, tiles, launch, log=print):
    """The archive's entries as earlier-plan rows {path, layout, launch, elite_kind} (not yet scored), best first."""
    cur = start_launch(launch, tiles)
    out = []
    for e in ELITE["entries"]:
        L, why = elite_repair(start, e, tiles)
        if L is None:
            log(f"elite archive: {e['kind']} ({e.get('value', 0):.1f} on {e.get('save_tag', '?')}) left out: {why}")
            continue
        pl = plan_launch(e, cur)
        ln = start_launch(pl[:3], tiles) + tuple(pl[3:])  # (its staffing, when it still fits this save: plan_staff)
        out.append({"path": f"elite {e['kind']} ({e.get('value', 0):.1f} on {e.get('save_tag', '?')}"
                            + (f"; {why}" if why else "") + ")", "layout": L, "launch": ln, "elite_kind": e["kind"]})
    return out


def elite_value(r):
    """What the archive ranks a row by, as the final pick does: the one exact run (or one-run score over the stocks), else
    the check."""
    if ONE_RUN["on"]:
        v = r.get("one_run" if ONE_RUN["written"] else "launched")
        if v is not None:
            return v
    return _pick_check(r)


def elite_update(rows, tiles, log=print):
    """After the final pick: every kind's best acceptable row on this save (this search's rows and the archive's own,
    scored alike) becomes that kind's entry; the best ELITE_MAX kinds are kept. Writes ELITE["path"]."""
    best = {}
    for r in rows:
        k = r.get("lineage")
        if not k or not r.get("ok") or launch_red(r, tiles):
            continue
        v = elite_value(r)
        if v is None or not math.isfinite(v):
            continue
        if k not in best or v > best[k][0]:
            best[k] = (v, r)
    if not best:
        return
    tag = os.path.basename(os.path.dirname(os.path.abspath(SAVE_PATH))) + "/" + os.path.basename(SAVE_PATH) if SAVE_PATH else "?"
    entries = []
    for k, (v, r) in sorted(best.items(), key=lambda kv: -kv[1][0])[:ELITE_MAX]:
        ln = full_launch(r["launch"])
        staffing = {**{str(bid): c for bid, c in worker_map(SAVE).items()},
                    **{str(bid): c for bid, c in launch_staff(r["launch"])}}
        entries.append({"kind": k, "value": v, "label": r.get("label", ""), "save_tag": tag, "aim_mode": aim_mode(),
                        "frame_dt": FRAME.get("dt"), "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "final": [{"id": b.id, "type": b.type, "pos": [b.x, b.y, b.rot], "planned": bool(b.planned)}
                                  for b in r["layout"]],
                        "launch_exact": {"x_world": ln[0], "aim": list(ln[1]), "order": list(ln[2] or ())},
                        "staffing": {k_: c for k_, c in staffing.items() if c}})
    import tempfile
    d = os.path.dirname(ELITE["path"])
    os.makedirs(d, exist_ok=True)
    # a temp file of its own (two searches of one town at once never write into each other's), then one rename
    fd, tmp = tempfile.mkstemp(prefix=".elite-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump({"version": 1, "entries": entries}, fh)
        os.replace(tmp, ELITE["path"])
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    log(f"elite archive ({paths.rel(ELITE['path'], ROOT)}): " + ", ".join(f"{e['kind']} {e['value']:.1f}" for e in entries))


def elite_seed_plan(seeds, plan, aims):
    """{seed: archive row index}: the archive's best entries (rows from elite_rows, best first) take over the zoned seeds
    (the rebuilds that need the most maturing; 7 Dec, his save at 172 Hz: zoned chains ended at 88,800-90,200 at 12,000
    moves and never gave the pick, while the top-block seed's wedge pocket gave it, so funnel and top block keep their
    own starts), at most ELITE["seeds"] of them, never a hand-aim seed."""
    n = ELITE["seeds"]
    if n is None:
        n = len(seeds) // 2
    cand = [sd for sd, q in zip(seeds, plan) if q["kind"] == "zone" and sd not in aims]
    return {sd: i for i, sd in enumerate(cand[:n])}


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
    still screening), until the seed has `want` acceptable rows, or `max_assess` rows and none acceptable. Rows assessed past that point in a round are dropped, so a seed's rows are exactly the serial
    screen's. With want 1 the final pick is the serial screen's (FEASIBLE_PER_SEARCH 4): pick_final takes the best
    check among acceptable rows, and a seed's first acceptable row in check order is its best. What changes: the
    plan's per-seed counts (screened, acceptable) and, past the deadline, the rows of the seeds not finished (logged).
    The first round runs whatever the deadline, so every seed has its best-checked rows assessed.
    Director, 3 Dec: 12 seeds x 40 candidates screened one after another took a 120 s search to 364 s."""
    import multiprocessing as mp
    jobs = jobs or os.cpu_count() or 1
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
                if r["ok"] and not launch_red(r, tiles):
                    n_ok[k] += 1  # a row pick_final keeps (no red preview)
    finally:
        if pool:
            pool.terminate()
    return out


def _pick_check(r):
    """The check score the final pick ranks a row by: without the lift of a trapped worker (assess: check_pick)."""
    return r.get("check_pick", r["check"])


def _pick_rows(rows):
    """The engine's final pick over assessed rows (`bxp pick`, engine-rs keep::pick_json: the one rule the helper and the
    page take too): {"order": [row indices best first, red rows left out], "pick", "tied": [the near tie's rows, which
    need next_mean]}. A row is ranked by build first (sites_unreached), unlock first (unlock_open), then its value: the
    one exact run (or with the aim clicked, its mean on other stocks) with one-run scoring, the check without a trapped
    worker's lift by hand (_staff_value; a row one-run scoring did not reach comes last)."""
    import subprocess
    on = 1 if ONE_RUN["on"] else 0
    req = {"rows": [{"rank": [r["sites_unreached"], r["unlock_open"],
                              -_staff_value(r)[1] if _staff_value(r)[0] == on else 1e300],
                     "total": r.get("score") or 0.0, "nextMean": r.get("next_mean"), "red": bool(r.get("red"))}
                    for r in rows], "byTotal": False}
    q = subprocess.run([RUST_BIN, "pick"], input=json.dumps(req, default=float), cwd=ROOT, capture_output=True, text=True)
    if q.returncode:
        raise SystemExit(f"bxp pick failed ({q.returncode}; an older bxp has none: tools/build_engine.sh): {q.stderr[-800:]}")
    return json.loads(q.stdout)


def staffing_better(a, b):
    """Row a beats row b on the final pick's own terms: acceptable first, then its score (_staff_value: with one-run scoring
    the one exact run at the planned aim, else the 64-run check)."""
    return (bool(a["ok"]), *_staff_value(a)) > (bool(b["ok"]), *_staff_value(b))


def _staff_value(r):
    """(measured on one-run scoring, the value) the staffing guard compares: the pick's own measure (_pick_rows) without the
    near-tie break of #182 (a guard compares two staffings of one layout, never a tie between layouts)."""
    if ONE_RUN["on"]:
        v = r.get("one_run" if ONE_RUN["written"] else "launched")
        if v is not None:
            return (1, v)
    return (0, _pick_check(r))


# one_run_scores' fields and the near-tie break's (next_harvest_scores): a copied row is scored again
ONE_RUN_KEYS = ("one_run", "launched", "one_detail", "next_mean", "tie_top")


def staffing_guard(pick, tiles, base, log=print):
    """(pick, the save's-workers row or None). The pick's layout with the save's own workers is assessed too, and the
    pick keeps its own staffing only if that beats it as the pick ranks (staffing_better: the one exact run in helper aim,
    the 64-run check by hand; director, 4 Dec: on 8 noisy runs a search can
    keep staffings that only look better; his 05:22 save, 06:40: 17,477 with the search's workers vs 17,813 with the
    save's on the same layout). So a plan is never worse than the save's workers on the same layout."""
    if not launch_staff(pick["launch"]):
        return pick, None
    bare = tuple(pick["launch"][:3])
    a0 = assess(pick["layout"], tiles, base, bare)
    r0 = {**{k: v for k, v in pick.items() if k not in ONE_RUN_KEYS}, **a0, "launch": bare,
          "score": total_score(pick["layout"], tiles, base, bare)[0], "label": pick["label"] + " (the save's workers)"}
    one_run_scores([pick, r0], tiles, base, log=log)
    keep = staffing_better(pick, r0)
    log(f"staffing guard: the search's workers {_staff_value(pick)[1]:.1f} vs the save's workers {_staff_value(r0)[1]:.1f} "
        f"({'one exact run' if _staff_value(r0)[0] else '64-run check'}): " + ("kept" if keep else "the save's workers stay"))
    return (pick if keep else r0), r0


RESTAFF_SECONDS = 15.0  # the final pick's staffing and order climb (restaff), at most
RESTAFF_MIN = 10.0  # ... and at least, past the pick's deadline (a round is ~60 candidates on 64 harvests)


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
            lines.append(f"    {ch} at {w['t_end']:.1f} s, after {w.get('last', '?')}")
    else:
        lines.append("  every worker stayed in the town until the clock ended")
    return "\n".join(lines)


TIE_SHARE = 0.005   # candidates within 0.5 % of the best one-run score are a near tie (Director, 4 Dec)
NEXT_HARVESTS = 3   # broken by their scores on the next 3 harvests' stock, one exact run each


def next_harvest_scores(rows, tiles, base, log=print):
    """Helper aim (exact_aim): the acceptable candidates within TIE_SHARE of the best one-run score get row["next_mean"], the
    mean of their one exact run on each of the NEXT_HARVESTS harvests after the coming one (bxp rescore next_harvests: the stock
    the harvest before leaves, projected 600 world s on), and row["tie_top"], the best score; the engine's pick (_pick_rows) then orders them by
    next_mean ahead of the rest. So the pick is the one that stays best, not a 0.1 % winner of one harvest."""
    import subprocess
    import tempfile
    for r in rows:
        r.pop("next_mean", None)
        r.pop("tie_top", None)
    if not exact_aim() or not LAUNCH_AT:
        return
    sc = [r for r in rows if r.get("layout")]
    if len(sc) < 2:
        return
    tied = [sc[i] for i in _pick_rows(sc)["tied"]]  # the engine's near tie (keep::near_tie)
    if len(tied) < 2:
        return
    top = max(r["one_run"] for r in tied)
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
    With `tiles`, a row whose launch the game will not fire (a red aim preview: preview_red) is no candidate at all."""
    if tiles is not None:
        keep = [r for r in rows if not launch_red(r, tiles)]
        for r in rows:
            if not any(r is k for k in keep):
                log(f"  dropped {r['label']}: the game will not launch it (its aim preview is red: the first hit is a face "
                    f"looking down right at the launcher)")
        rows = keep
    ok = [r for r in rows if r["ok"]]
    acc = bool(ok)
    # the engine's rule (`bxp pick`): build first, unlock first, then the value (the check without the lift of a trapped
    # worker, check_pick, so a trap outlier is never chosen for that lift; with one-run scoring the one exact run), a near
    # tie at the top broken by the next harvests (next_harvest_scores)
    order = _pick_rows(rows)["order"] if rows else []
    pool = [rows[i] for i in order]
    by = ("the one exact run's score" if exact_aim() else "the one-run score over the stocks") if ONE_RUN["on"] else "the check score"
    order = (by if acc else "fewest build sites unreached (build first: a site never built excludes "
             "the plan while another reaches every site), then character unlocks open, then " + by)
    log(f"final pick (first line; the runners-up after it): {len(ok)} of {len(rows)} candidates acceptable (character "
        f"unlocks finish in one harvest, every build site reached, every resource tile in its harvester's range or "
        f"bounced); ranked by {order} ({'the one exact run' if exact_aim() else f'{CHECK_RUNS} harvests over the {aim_mode()} aim spread, seed {CHECK_SEED}'}; "
        f"what trapped runs lose is in it: no trap veto):")
    for r in pool[:9]:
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
    hub_arrange), the resource tiles that broke the range rule packed round their harvesters (pack_layout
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
    return L, start_launch(ln, tiles), what


# ---------------------------------------------------------------- the Iron Fortress cluster and harvester-pack starts (engine-rs)
# engine-rs/engine/src/clusters.rs builds them (4 Dec, fortstart: the website's search runs the same code, so both searches
# start from the same layouts); these ask it through `bxp sim`.

def _start_of(start, a):
    """A clusters.rs answer {"pos", "launch", "origin"} as (layout, launch, origin), or None."""
    if not a:
        return None
    L = []
    for b, (x, y, rot) in zip(start, a["pos"]):
        q = b.copy()
        q.x, q.y, q.rot = x, y, rot
        L.append(q)
    return L, _launch_of(a["launch"]), a["origin"]


def pack_starts(start, tiles, base, launch, n, no_fort=False, log=print):
    """The n "pack" seeds' starts in turn (clusters.rs PackSeq, as mixed_starts' pack branch: the next harvester-pack recipe
    whose base exists, else an Iron Fortress cluster; no_fort: no Fortress cluster at all): [(layout, launch, origin) or
    None (the save)]."""
    if n <= 0:
        return []
    a = _score_ask("pack_starts", start, tiles, base, launch, n=n, no_fort=no_fort)
    for line in a.get("log") or []:
        log(line)
    return [_start_of(start, r) for r in a["starts"]]


def one_search_seeds(n, scripted, start=None, tiles=None, base=None, force=None):
    """The one search's first n seeds (engine-rs onesearch.rs, the website's too): [{"kind", "variant", "hand"}]. With the
    save's layout the starts only some towns can use (the Well + Fortress start, the gap start; onesearch.rs facts) are
    in the list where they fit; `force` (a kind's name, --force-start) puts that kind first."""
    kw = {"force": force} if force else {}
    return _score_ask("one_search_seeds", start or [], tiles or [], base or [], launch_params(), n=n, scripted=scripted,
                      **kw)["seeds"]


def pack_start(start, tiles, base, launch, variant, log=print):
    """Harvester-pack recipe `variant` (clusters.rs PackSeq::pack): (layout, launch, origin) or None."""
    a = _score_ask("pack_start", start, tiles, base, launch, variant=variant)
    for line in a.get("log") or []:
        log(line)
    return _start_of(start, a["start"])


def random_start(start, tiles, base, launch, sd):
    """mixed_starts' "random" seed sd (clusters.rs random_start: scrambled, else 3000 random swaps of the save, Python's
    random.Random(7919 x sd) draw for draw): (layout, origin)."""
    a = _score_ask("random_start", start, tiles, base, launch, seed=sd)
    return _start_of(start, {"pos": a["pos"], "launch": None, "origin": a["origin"]})[0], a["origin"]


def fortress_start(start, tiles, base, launch, variant=0, log=print):
    """The variant-th Iron Fortress cluster start (clusters.rs fortress_start): (layout, launch, origin) or None."""
    a = _score_ask("fortress_start", start, tiles, base, launch, variant=variant)
    for line in a.get("log") or []:
        log(line)
    return _start_of(start, a["start"])


def pack_layout(L0, tiles, mode="all", order="near", fixed=()):
    """L0 with its resource tiles packed round their harvesters (clusters.rs pack_layout): (layout, tiles moved, tiles still
    out of range) or None."""
    a = _score_ask("pack_layout", L0, tiles, L0, launch_params(), mode=mode, order=order, fixed=sorted(fixed))
    if not a.get("pos"):
        return None
    return _start_of(L0, {"pos": a["pos"], "launch": None, "origin": ""})[0], a["moved"], a["left"]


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
        screen_results(out, seeds, start, tiles, base, launch, starts, t0 + (0 if iters else seconds), pick_slack, pick_jobs)
    return out


def screen_results(out, seeds, start, tiles, base, launch, starts, t_budget, pick_slack=None, pick_jobs=None):
    """Each seed's bests screened for the final pick into its stats' "screened" (screen_seeds). t_budget: when the search
    budget ended (time.time()); the screen stops pick_slack seconds after it (None: no limit)."""
    starts = starts or {}
    # stats' "screened" is first the search's count of screen-rejected trials, then the screened rows (below)
    todo = [None if sc == -math.inf or "error" in st else
            (st.get("bests") or [(L, sc, st.get("launch") or starts.get(sd, (start, launch))[1])])
            for sd, (L, sc, st) in zip(seeds, out)]
    t = time.time()
    deadline = None if pick_slack is None else max(t, t_budget) + pick_slack
    for (_, _, st), scr in zip(out, screen_seeds(todo, tiles, base, pick_jobs, deadline)):
        if scr is not None:
            st["screened"] = scr
    print(f"final pick: screened {sum(len(st.get('screened') or []) for _, _, st in out)} candidates of "
          f"{sum(1 for x in todo if x is not None)} seeds in {time.time() - t:.1f}s", flush=True)


def rounds_handover(cands, tiles, base, top, jobs=1, log=print):
    """The layouts round 2 starts from: every candidate ({"layout", "launch", "seed"}: a round-1 best) gets its one exact
    run on the real clock (`bxp rescore`, as the final pick's one_run_scores) and the engine's red-launch answer; the best
    one the game fires, then the best of each other seed, `top` in all. Returns [(layout, launch, one-run score, seed)]."""
    import subprocess
    import tempfile
    if not cands:
        return []
    with _REQUEST_LOCK:  # (the other thread may still be building its request: _run_searches_rust)
        req = _rust_request(tiles, base, cands[0]["launch"], 0, 0, jobs=max(1, jobs))
    req.update(aim_err_deg=[], stock_draws=0, items=[{"layout": _blds_json(r["layout"]), "launch": _launch_json(r["launch"])} for r in cands])
    with tempfile.TemporaryDirectory(prefix="bxp-") as td:
        p = os.path.join(td, "rescore.json")
        with open(p, "w") as fh:
            json.dump(req, fh, default=str)
        q = subprocess.run([RUST_BIN, "rescore", "--request", p], cwd=ROOT, capture_output=True, text=True)
    if q.returncode:
        raise SystemExit(f"bxp rescore failed ({q.returncode}) at the rounds' hand-over: {q.stderr[-800:]}")
    rows = json.loads(q.stdout)["rows"]
    if len(rows) != len(cands):
        raise SystemExit(f"bxp rescore gave {len(rows)} rows for {len(cands)} layouts at the rounds' hand-over")
    for r, o in zip(cands, rows):
        r["one_run"], r["red"] = o["one_run"], bool(o.get("red"))
    out, used = [], set()
    for r in sorted((r for r in cands if not r["red"]), key=lambda r: -r["one_run"]):
        if r["seed"] not in used:
            used.add(r["seed"])
            out.append((r["layout"], r["launch"], r["one_run"], r["seed"]))
        if len(out) >= top:
            break
    log(f"rounds: hand-over: {len(cands)} round-1 layouts scored on the one exact run on the real clock; round 2 starts from "
        + ", ".join(f"seed {sd}'s ({v:.1f})" for _, _, v, sd in out))
    return out


def _round_cands(res, seeds, launch):
    """Round 1's bests as hand-over candidates: [{"layout", "launch", "seed"}], each layout and launch once."""
    out, seen = [], set()
    for sd, (L, sc, st) in zip(seeds, res):
        if sc == -math.inf or "error" in st:
            continue
        for L2, _, ln in (st.get("bests") or []) + [(L, sc, st.get("launch") or launch)]:
            key = (tuple(b.pos() for b in L2), ln[0], tuple(ln[1]), tuple(ln[2]) if len(ln) > 2 else ())
            if key not in seen:
                seen.add(key)
                out.append({"layout": L2, "launch": ln, "seed": sd})
    return out


def rounds_preset(seconds, iters, seeds, rebuild, aims):
    """The rounds this search runs (ROUNDS["mode"]): a ROUND_PRESETS name, or None (off, not one-run scoring with the aim
    written, an engine without the short clock, or too few seeds for the preset)."""
    mode = ROUNDS["mode"]
    if mode == "off" or not (ONE_RUN["on"] and ONE_RUN["written"] and rust_caps().get("clock_scale")) or STRATEGY_SEEDS:
        return None
    if mode == "auto":  # a fixed number of moves (--iters: benchmarks, tests) says nothing about the time: one round
        if iters or seconds < ROUNDS_LONG_SECONDS:
            return None
        mode = "long"
    relay = [s for s in seeds if s not in aims and (s in rebuild or not ROUND_PRESETS[mode]["keep"])]
    return mode if len(relay) >= 2 else None  # (long needs two seeds that rebuild the town: not a run of very few searches)


def run_rounds(preset, start, tiles, base, launch, seconds, seeds, rebuild, iters, starts, aims, mix, pick_slack=None,
               pick_jobs=None):
    """The search in two rounds (ROUNDS, preset a ROUND_PRESETS name): round 1 is the usual seed list on a share of the
    budget (the seeds in `rebuild` on the short clock when the preset has one); round 2 starts as many seeds from the best
    layouts round 1 found (rounds_handover, ROUND_PLAN). With the preset's "keep" the seeds not in `rebuild` search their
    whole budget beside both rounds, as a hand-aim seed (`aims`) always does. Returns (seeds, results) like run_searches
    with assess_bests, round 2's seeds added (their starts and origins are added to `mix`)."""
    import threading
    t0 = time.time()
    pre = ROUND_PRESETS[preset]
    sh, k = pre["share"], pre["k"]
    cont = [s for s in seeds if s in aims or (pre["keep"] and s not in rebuild)]
    relay = [s for s in seeds if s not in cont]
    got, errs = {}, []

    def run_cont():
        try:
            got["cont"] = run_searches_only(start, tiles, base, launch, seconds, cont, len(cont), iters, starts, aims)
        except BaseException as e:  # (SystemExit too: the main thread ends the run with it)
            errs.append(e)
    th = threading.Thread(target=run_cont, daemon=True) if cont else None
    if th:
        th.start()
    it1 = max(1, int(round(iters * sh))) if iters else None
    short = [s for s in relay if s in rebuild] if k and k < 1.0 else []
    for s in short:
        SEED_OPTS[s] = {"clock_scale": k}
    print(f"rounds ({preset}): round 1: seeds {', '.join(map(str, relay))} for " + (f"{it1} moves" if iters else f"{seconds * sh:.0f} s")
          + (f", seeds {', '.join(map(str, short))} on {k:g} of the harvest clock" if short else "")
          + (f"; seeds {', '.join(map(str, cont))} search the whole budget beside both rounds" if cont else ""), flush=True)
    def stop_all():  # a round failed: the searches beside it (the other thread's) end with it, not a budget later
        for p in list(_RUST_PROCS):
            with contextlib.suppress(OSError):
                p.kill()
    try:
        r1 = run_searches_only(start, tiles, base, launch, seconds * sh, relay, len(relay), it1, starts, aims)
    except BaseException:
        stop_all()
        raise
    finally:
        for s in short:
            SEED_OPTS.pop(s, None)
    by = dict(zip(relay, r1))
    for s in short:
        mix[s] = (mix[s][0], mix[s][1], mix[s][2] + f" (round 1, on {k:g} of the clock)")
        if by[s][2].get("origin"):  # (the engine's own origin text, when it built the start)
            by[s][2]["origin"] += f" (round 1, on {k:g} of the clock)"
    try:
        tops = rounds_handover(_round_cands(r1, relay, launch), tiles, base, ROUND_TOP, jobs=len(relay), log=lambda m: print(m, flush=True))
    except BaseException:
        stop_all()
        raise
    all_seeds = list(seeds)
    starts = dict(starts or {})
    if tops:
        now, st2, opts2 = [], {}, {}
        for i, s in enumerate(relay):
            which, polish, pocket = ROUND_PLAN[i % len(ROUND_PLAN)]
            L, ln, v, sd1 = tops[min(which, len(tops) - 1)]
            s2 = s + ROUND_SEED
            now.append(s2)
            st2[s2] = ([b.copy() for b in L], ln)
            o, what = {}, f"round 2: seed {sd1}'s layout ({v:.1f})"
            if polish and rust_caps().get("seed_temp"):
                o.update(t0=POLISH_TEMP[0], t1=POLISH_TEMP[1])
                what += f", at temperature {POLISH_TEMP[0]:g} down to {POLISH_TEMP[1]:g}"
            if pocket and rust_caps().get("pocket"):
                o["pocket"] = True
                what += ", the wedge pocket put in (a town with a Wishing Well)"
            opts2[s2] = o
            mix[s2] = (st2[s2][0], ln, what)
            print(f"seed {s2} starts from {what}", flush=True)
        it2 = max(1, iters - it1) if iters else None
        left = max(5.0, t0 + seconds - time.time()) if not iters else 0
        print(f"rounds ({preset}): round 2: seeds {', '.join(map(str, now))} on the real clock for "
              + (f"{it2} moves" if iters else f"{left:.0f} s"), flush=True)
        SEED_OPTS.update(opts2)
        try:
            r2 = run_searches_only(start, tiles, base, launch, left, now, len(now), it2, st2, {})
        except BaseException:
            stop_all()
            raise
        finally:
            for s in now:
                SEED_OPTS.pop(s, None)
        for s, r in zip(now, r2):
            by[s] = r
            if r[2].get("origin"):  # the engine's text for the pocket it put in
                r[2]["origin"] = mix[s][2].split(", the wedge pocket")[0] + ", " + r[2]["origin"]
        starts.update(st2)
        all_seeds += now
    if th:
        th.join()
    if errs:
        raise errs[0]
    by.update(zip(cont, got.get("cont") or []))
    out = [by[s] for s in all_seeds]
    screen_results(out, all_seeds, start, tiles, base, launch, starts, t0 + (0 if iters else seconds), pick_slack, pick_jobs)
    return all_seeds, out


def run_searches_only(start, tiles, base, launch, seconds, seeds, jobs=1, iters=None, starts=None, aims=None,
                      timeout=None):
    """One full-budget search per seed, every seed's in one `bxp anneal` on `jobs` threads. starts: {seed: (start layout,
    launch)} for seeds that start elsewhere (an earlier plan, a random layout); aims: {seed: aim mode} for seeds that
    search in another aim mode than the run's (their bests are still assessed in the run's). A seed that times out
    returns its start unscored (-inf). Returns [(layout, score, stats)] in seed order."""
    return _run_searches_rust(start, tiles, base, launch, seconds, seeds, jobs, iters, starts or {}, aims or {}, timeout)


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
    ap.add_argument("--timeline", action="store_true",
                    help="with --report: the save's layout, with --assess: the plan too; print the one exact run's "
                         "timeline (taken by 5/10/20/40/60 s and the end, top-speed times, workers that left the town); "
                         "--assess also writes it to --out as 'timeline'")
    ap.add_argument("--launch-only", action="store_true",
                    help="no moves: the best launch x, aim and worker order for the layout as it stands")
    ap.add_argument("--start-from", default="", help="layout-moves.json whose final positions are the start")
    ap.add_argument("--plan-seconds", type=float, default=30, help="search budget for placing --plan buildings")
    ap.add_argument("--jobs", type=int, default=default_jobs(),
                    help="parallel search processes (default half the cores); with --restarts 1 and jobs > 1 each "
                         "process searches its own seed (seed, seed+1, ...) and the best layout wins")
    ap.add_argument("--iters", type=int, default=0,
                    help="stop each search after N trial moves instead of --seconds (reproducible on any machine)")
    ap.add_argument("--chain", type=int, default=None, metavar="K",
                    help="run only chain K (0-based) of the --jobs N search: seed SEED+K with the start kind it gets in "
                         "the full search, on ONE thread (every pool and bxp request sized 1), its own final pick. The "
                         "full search's pick is the best of its N chains' picks; tools/ab.py runs chains as separate "
                         "small jobs. Rounds are off (they need several chains).")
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
    ap.add_argument("--strategy-seeds", action="store_true",
                    help="engine-rs's seed source (engine-rs/engine/src/seeds.rs) picks each seed's start and launch "
                         "(bxp caps strategy_seeds; with an older bxp a note and the usual starts)")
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
    ap.add_argument("--polish-temp", type=float, default=POLISH_TEMP[0], metavar="T",
                    help=f"the polish seeds' starting temperature (default {POLISH_TEMP[0]:g}; the others start at 30)")
    ap.add_argument("--ruin", type=float, default=RUIN_DEFAULT["ruin_p"], metavar="P",
                    help="share of the zoned seeds' trial moves that ruin a rectangle and recreate it by role "
                         f"(zones.rs ruin_move; caps ruin; the other seeds never; default {RUIN_DEFAULT['ruin_p']:g})")
    ap.add_argument("--block-move", type=float, default=RUIN_DEFAULT["block_p"], metavar="P",
                    help="share of the zoned seeds' trial moves that move a group of inert buildings as one piece "
                         f"(zones.rs block_move; caps ruin; default {RUIN_DEFAULT['block_p']:g})")
    ap.add_argument("--path-moves", type=float, default=PATH_P["p"], metavar="P",
                    help="share of building moves that are path-aware (engine-rs path_p, one-run scoring only): a tile "
                         "still holding stock after the exact run onto a cell the workers' paths cross most, or a building "
                         f"a path dead-ends on moved (default {PATH_P['p']:g})")
    ap.add_argument("--compact-moves", type=float, default=PATH_P["compact"], metavar="P",
                    help="share of building moves that step a building one cell toward the buildings' centre (engine-rs "
                         f"compact_p; tighter layouts bounce faster) (default {PATH_P['compact']:g})")
    ap.add_argument("--trade-moves", type=float, default=None, metavar="P",
                    help="share of trial moves that trade a building of several cells for the smaller buildings on a "
                         "spot it covers (engine-rs trade_p; in a full town the only way a 2x2 harvester reaches a block "
                         "of tiles) (default: off, engine-rs search.rs TRADE_P = 0; 0.05 to measure it)")
    ap.add_argument("--tidy", type=int, default=None, metavar="N",
                    help="the tidy pass after the final pick (and with --assess, on that plan): searches of N moves from "
                         "the pick where only the harvesters with no tile of their resource in range and the tiles "
                         "nothing harvests move, trade moves on; kept only when the one exact run is higher (default 3000; 0: off)")
    ap.add_argument("--tidy-seeds", type=int, default=None, metavar="K", help="tidy searches (default 4)")
    ap.add_argument("--tidy-scope", choices=["stranded", "all"], default=None,
                    help="what the tidy pass moves: stranded (default) or every building")
    ap.add_argument("--tidy-temp", type=float, default=None, metavar="T", help="the tidy searches' start temperature (default 1)")
    ap.add_argument("--tidy-trade", type=float, default=None, metavar="P", help="the tidy searches' trade moves (default 0.05)")
    ap.add_argument("--exit-moves", type=float, default=None, metavar="P",
                    help="share of trial moves that take a tile a piercing worker left the town through off the edge "
                         "(engine-rs exit_p, one-run scoring only; default: engine-rs's EXIT_P)")
    ap.add_argument("--edge-safe", action=argparse.BooleanOptionalAction, default=None,
                    help="every seed's start has its wood and stone tiles that a launched worker pierces moved off the "
                         "town's edge cells (engine-rs seeds.rs edge_safe, one-run scoring only; default: engine-rs's "
                         "EDGE_SAFE, on)")
    ap.add_argument("--short-clock", type=float, default=None, metavar="K",
                    help="every second seed searches with its harvests on K of the harvest clock (0.2-1; engine-rs "
                         "clock_scale); every candidate is still ranked on the real clock (default: off)")
    ap.add_argument("--force-start", choices=("wellfort", "gap", "zone", "funnel", "topfree", "pack", "cluster", "hub",
                                              "polish", "save"), default=None, metavar="KIND",
                    help="put this kind of start first in the one search's seed list (its first variant; the list loses "
                         "its last seed): a comparison run. wellfort: the Iron Fortress among its build sites and the "
                         "Wishing Well's wedge pocket beside it; gap: the launch into the slot beside an unbought plot "
                         "(both one-run scoring only; notes/search-starts-7dec.md)")
    ap.add_argument("--pocket-seeds", choices=("auto", "all"), default="auto",
                    help="which seeds start from a wedge pocket (the Wishing Well in the bottom row and the launch into the "
                         "wedge under it, one-run scoring only; notes/wedge-pocket.md): auto (a full town's top-block seed) "
                         "or all (every seed's own start gets it)")
    ap.add_argument("--lock-wedge", choices=("on", "off"), default=None,
                    help="lock the wedge: the Wishing Well stays in its wedge and the launch in it for the whole search "
                         "(one-run scoring; notes/wedge-lock.md). Default: the engine's (onesearch.rs LOCK_WEDGE)")
    ap.add_argument("--short-clock-seeds", choices=("alt", "all"), default="alt",
                    help="with --short-clock: which seeds search on the short clock: every second one (alt) or all")
    ap.add_argument("--short-clock-until", type=float, default=0.0, metavar="F",
                    help="with --short-clock: a short-clock seed spends the first F of its budget on the short clock, "
                         "then goes on from its best layout on the real clock (engine-rs clock_until; 0: the whole "
                         "budget on the short clock)")
    ap.add_argument("--rounds", choices=("auto", "off", "long", "quick"), default="auto",
                    help="the search in two rounds inside its budget (one-run scoring with the aim written; ROUNDS, "
                         "notes/search-rounds.md): long (the seeds that rebuild the town: half the budget on half the "
                         "harvest clock, then restarts from their best layouts; the other seeds search the whole budget), "
                         "quick (every seed: a third of the budget, then restarts from the best layouts; measured, no "
                         "gain), off (one round), auto (default: long for a time budget of %d s or more, else one round). "
                         "Any of --short-clock, --bp-until and --pocket-seeds all switches rounds off" % ROUNDS_LONG_SECONDS)
    ap.add_argument("--elite", default="auto", metavar="PATH|auto|off",
                    help="the elite archive (ELITE: every kind of start's best layout, kept across searches; its entries are "
                         "final-pick rows and start some seeds): auto (default) = data/elite/<BXP_TOWN or town>.json for a "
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
    ap.add_argument("--bp-until", type=float, default=1.0, metavar="F",
                    help="early build points: every second seed's search counts only the build points given in the first F "
                         "of the harvest clock (0-1; engine-rs bp_until, one-run scoring only); the harvest, its resources "
                         "and the pick stay on the whole clock (default 1: every point counts)")
    ap.add_argument("--bp-until-seeds", choices=("alt", "all"), default="alt",
                    help="with --bp-until: which seeds count only their early build points: every second one (alt) or all")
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
    ap.add_argument("--one-search", action="store_true",
                    help="run THE one search, the helper's and the website's (`bxp one-search`: --jobs searches, each a `bxp "
                         "web-search` as the page sends seed k, and the page's pick, all in engine-rs) instead of this "
                         "script's own search and final pick; the reports after it are the same (onecopy, 8 Dec)")
    ap.add_argument("--one-search-opt", action="append", default=[], metavar="KEY=JSON",
                    help="with --one-search: set this option of the page's request (engine-rs websearch::search_opts / "
                         "ScoreOpts::from_json), e.g. screenBests=true; repeatable")
    ap.add_argument("--no-staffing", action="store_true",
                    help="keep the save's workers where they are (default: the search may change who works the Gold "
                         "Mines, and so who launches)")
    a = ap.parse_args()
    if a.chain is not None:
        if not (0 <= a.chain < max(1, a.jobs)) or a.restarts > 1:
            raise SystemExit(f"--chain {a.chain}: needs 0 <= K < --jobs ({a.jobs}) and no --restarts")
        # one thread for everything: the pools and bxp requests below size themselves from os.cpu_count()
        os.cpu_count = lambda: 1
        os.environ["RAYON_NUM_THREADS"] = "1"
        a.pick_jobs = 1
        a.rounds = "off"
        if a.elite not in ("auto", "off"):  # the elite archive plans its seeds from the number of seeds (elite_seed_plan)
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
    globals()["STRATEGY_SEEDS"] = a.strategy_seeds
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
    txt, _, _ = report(base, tiles, base, launch, "current (save)")
    print(txt, flush=True)
    stage_time("start and the current layout's report")
    if a.tidy is not None:
        TIDY["iters"] = max(0, a.tidy)
    if a.tidy_seeds is not None:
        TIDY["seeds"] = max(1, a.tidy_seeds)
    if a.tidy_scope is not None:
        TIDY["scope"] = a.tidy_scope
    if a.tidy_temp is not None:
        TIDY["t0"] = max(a.tidy_temp, TIDY["t1"])
    if a.tidy_trade is not None:
        TIDY["trade"] = min(max(a.tidy_trade, 0.0), 0.5)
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
        fa = assess(L, tiles, base, ln)
        # helper aim: also the search's own measure, one exact run at the planned aim (what the pick ranks by)
        orow = {"layout": L, "launch": ln, "ok": fa["ok"], "check": fa["check"]}
        one_run_scores([orow], tiles, base, log=lambda m: None)
        one = f"; one exact run {orow['one_run']:.1f}" if orow.get("one_run") is not None else ""
        print(f"{'OK ' if fa['ok'] else 'NO '} check {fa['check']:.1f}{one}; sites unreached {fa['sites_unreached']}, "
              f"unlocks open {fa['unlock_open']}, dead tiles {fa['n_dead']}; {fa['pocket']}", flush=True)
        plan.update(one_run=orow.get("one_run"), one_run_detail=orow.get("one_detail"))
        if sim_mode():
            s0 = stranded(L, tiles, ln)
            print(f"stranded: {stranded_text(L, s0)}", flush=True)
            cov0 = coverage(L, tiles, ln)
            print(coverage_text("coverage (plan)", cov0), flush=True)
            plan["coverage"] = cov0
            plan.update(stranded={"harvesters": [L[i].id for i in s0[0]], "tiles": [L[i].id for i in s0[1]]})
        if TIDY["iters"] and sim_mode() and ONE_RUN["on"] and orow.get("one_run") is not None:
            # the tidy pass on this plan: what it would gain as the final pick's last step (it ranks by the one exact run)
            got = tidy(L, tiles, base, ln, log=lambda m: print(m, flush=True))
            trows = []
            for L2, ln2, sc, txt in got:
                fa2 = assess(L2, tiles, base, ln2)
                trows.append({**fa2, "layout": L2, "launch": ln2, "score": sc, "label": txt})
            one_run_scores(trows, tiles, base, log=lambda m: None)
            for r in trows:
                print(f"{'OK ' if r['ok'] else 'NO '} one exact run {r['one_run']:.1f} "
                      f"({(r['one_run'] / orow['one_run'] - 1) * 100:+.2f} % on the plan's {orow['one_run']:.1f}), "
                      f"check {r['check']:.1f}: {r['label']}", flush=True)
            for k, r in enumerate(sorted(trows, key=lambda r: -(r["one_run"] or 0))[:1]):
                print(coverage_text(f"coverage (best tidy: {r['label']})", coverage(r["layout"], tiles, r["launch"])),
                      flush=True)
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
    one_res = None
    if a.one_search and not a.bench and (a.seconds > 0 or a.iters):
        # THE ONE SEARCH (onecopy, 8 Dec): the helper's and the website's search, exactly (`bxp one-search`: --jobs
        # searches side by side, each a `bxp web-search` given what the page gives seed k, and the page's pick between them,
        # keep::pick_json). Nothing below searches or picks in Python; the reports after it are the usual ones.
        import subprocess
        import websearch_repro  # the page's request (web/app/src/engine/core.ts searchOptions), as the repro sends it
        town_j = json.load(open(a.save))
        ra = argparse.Namespace(**{**vars(a), "frame_dt": FRAME["dt"]})
        req = {"town": town_j, "opts": websearch_repro.request(town_j, ra, 0)["opts"], "jobs": max(1, a.jobs)}
        req["opts"]["huts"] = True  # the Gatherer's Huts assigned and aimed in the engine (gatherer::assign_huts), as here before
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
        if not rust_caps().get("one_search"):
            raise SystemExit(f"NO PLAN: {RUST_BIN} has no one search (bxp one-search): build it again (tools/build_engine.sh)")
        print(f"one search: {len(req.get('only') or range(req['jobs']))} of {req['jobs']} searches (bxp one-search, the "
              f"helper's and the website's search), " + (f"{a.iters} moves each" if a.iters else f"{a.seconds:g} s"), flush=True)
        q = subprocess.run([RUST_BIN, "one-search"], input=json.dumps(req, separators=(",", ":")), cwd=ROOT,
                           capture_output=True, text=True)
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
        for r in got.get("candidates") or []:
            print(f"  {r.get('seedOrigin') or r.get('error')}: rank {r.get('rank')}, total {(r.get('score') or {}).get('total', 0):.1f}",
                  flush=True)
        one_res = got["result"]
        print("the pick: " + (f"seed {a.seed + seeds_k[got['pick']]}" if got["pick"] < len(seeds_k) else "the elite archive")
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
        best_s = total_score(best, tiles, base, launch_best)[0]  # (as the script's own pick: before the huts are re-aimed)
        if one_res.get("hutAim"):
            configure(hut_aim={int(k): v for k, v in one_res["hutAim"].items()})
        plan = False  # the engine's search placed the planned buildings itself (its stage 2)
        stage_time("the one search")
    elif not a.bench and (a.seconds > 0 or a.iters):
        # always (3 Dec: a run without --known took the best raw score, unassessed: 6 of 12 runs trapped a worker):
        # the save's own layout is a row even with no earlier plan, so the final pick (rules, pockets, repair) runs
        # the elite archive (ELITE): a timed search's own file by default; an --iters run only with --elite PATH
        ELITE.update(path=None, entries=[], seeded={}, seeds=a.elite_seeds)
        if a.elite not in ("off", "auto"):
            ELITE["path"] = os.path.abspath(a.elite)
        elif a.elite == "auto" and not a.iters:
            ELITE["path"] = elite_default_path()
        ELITE["entries"] = elite_load(ELITE["path"]) if ELITE["path"] else []
        # the shared library's layouts, as given (read here, used by the engine); one named that cannot be read stops the run
        LIBRARY_LAYOUTS.clear()
        if a.library != "off":
            try:
                d = SAVE.get("library") if a.library == "save" else json.load(open(a.library))
            except (OSError, ValueError) as e:
                raise SystemExit(f"--library {a.library}: unreadable ({e})")
            d = d.get("layouts") if isinstance(d, dict) and "layouts" in d else [d] if isinstance(d, dict) else d
            if not isinstance(d, list) or not d:
                raise SystemExit(f"--library {a.library}: no layouts in it")
            LIBRARY_LAYOUTS.extend(d)
            print(f"shared library: {len(d)} layout(s) for the engine (" + ", ".join(
                f"distance {e.get('dist', '?')}" for e in d if isinstance(e, dict)) + ")", flush=True)
        erows = elite_rows(start, tiles, launch, log=lambda m: print(m, flush=True)) if ELITE["entries"] else []
        if ELITE["path"]:
            print(f"elite archive: {paths.rel(ELITE['path'], ROOT)}: {len(ELITE['entries'])} entries, {len(erows)} fit this "
                  f"town" + (" (read only)" if a.elite_read_only else ""), flush=True)
        known = known_plans(start, tiles, base, launch, a.known, exclude=[a.out], jobs=a.pick_jobs or None,
                            retune=False, extra=erows)
        stage_time(f"earlier plans ({len(known)} fit)")
    if one_res is not None:
        pass  # the one search found and picked it (above)
    elif a.seconds <= 0 and not a.iters:
        best, best_s = [b.copy() for b in start], total_score(start, tiles, base, launch)[0]
    else:
        runs = a.restarts if a.restarts > 1 or a.jobs <= 1 else a.jobs
        seeds = [a.seed + k for k in range(runs)]
        # ONE seed list for this search and the website's (Director, 4 Dec 21:5x; engine-rs onesearch.rs): the kinds of start
        # in the order of their wins, cut at --jobs searches, each starting and moving as onesearch.rs says
        aims = {}
        mix, starts = {}, {}
        HUB_SEEDS.clear()
        ZONE_SEEDS.clear()
        POCKET["seeds"].clear()
        POLISH_SEEDS.clear()
        SAVE_EXTRA.clear()
        cur = start_launch(launch, tiles)
        # --bench measures the search's speed: every seed from the save, as before (no named, polish or hand-aim seeds)
        plan = (one_search_seeds(len(seeds), aim_mode() == "scripted", start, tiles, base, a.force_start) if not a.bench
                else [{"kind": "save", "variant": 0, "hand": False}] * len(seeds))
        named = {"hub": HUB_SEEDS, "zone": ZONE_SEEDS, "funnel": ZONE_SEEDS, "topfree": ZONE_SEEDS,
                 "wellfort": ZONE_SEEDS, "gap": ZONE_SEEDS}
        packs = {}
        if a.chain is not None:  # one chain of the full list: its seed and its start kind
            SEED_LIST["full"], full_plan = list(seeds), plan
            seeds, plan = [seeds[a.chain]], [plan[a.chain]]
            # a named start's variant is otherwise its place among the request's seeds naming that strategy (0 here), and the
            # piece table of the table strategies (hub) is measured with the first seed needing it in the full list
            SEED_LIST["variant"] = {seeds[0]: plan[0]["variant"]}
            SEED_LIST["table_seed"] = next((sd for sd, q in zip(SEED_LIST["full"], full_plan)
                                            if q["kind"] in ("hub", "pocket", "stone", "table")), None)
            if not rust_caps().get("named_variant"):
                raise SystemExit("--chain: this bxp cannot take a seed's own start variant (caps named_variant): rebuild "
                                 "it (tools/build_engine.sh)")
        for sd, q in zip(seeds, plan):
            kind, v = q["kind"], q["variant"]
            if q["hand"]:
                aims[sd] = "human"
            if q.get("pocket"):
                POCKET["seeds"].add(sd)
            if kind in named and not STRATEGY_SEEDS:
                named[kind][sd] = kind
                mix[sd] = (start, cur, f"{kind} {v} (engine-rs; the save if it does not fit)")
            elif kind == "polish" and not STRATEGY_SEEDS:
                t0 = max(a.polish_temp, POLISH_TEMP[1])
                POLISH_SEEDS[sd] = (t0, POLISH_TEMP[1])
                mix[sd] = (start, cur, f"the save, polished (local moves at temperature {t0:g} down to {POLISH_TEMP[1]:g}; "
                                       f"polish seed {v})")
            elif kind == "pack" and base is not None:
                r_ = pack_start(start, tiles, base, launch, v, log=lambda m: print(m, flush=True))
                mix[sd] = r_ if r_ is not None else (start, cur, "the save")
            elif kind == "cluster" and base is not None:
                if v not in packs:
                    packs[v] = fortress_start(start, tiles, base, launch, variant=v, log=lambda m: print(m, flush=True))
                mix[sd] = packs[v] if packs[v] is not None else (start, cur, "the save")
            elif kind == "random":
                L_, what = random_start(start, tiles, base if base is not None else start, launch, sd)
                mix[sd] = (L_, cur, what)
            else:
                mix[sd] = (start, cur, "the save")
            if kind not in named or STRATEGY_SEEDS:
                starts[sd] = (mix[sd][0], mix[sd][1])
        # the elite archive's best entries take over some of the seeds that rebuild the town (elite_seed_plan)
        erows_ok = sorted((r for r in (known or []) if "elite_kind" in r), key=lambda r: -elite_value(r))
        if erows_ok:
            for sd, i in elite_seed_plan(seeds, plan, aims).items():
                if i >= len(erows_ok):
                    break
                r = erows_ok[i]
                for d in (HUB_SEEDS, ZONE_SEEDS, POLISH_SEEDS):
                    d.pop(sd, None)
                mix[sd] = ([b.copy() for b in r["layout"]], r["launch"], f"elite {r['elite_kind']}: {r['path']}")
                starts[sd] = (mix[sd][0], mix[sd][1])
                ELITE["seeded"][sd] = r["elite_kind"]
        if HUB_SEEDS and not rust_caps().get("named_seeds"):
            raise SystemExit("NO PLAN: this bxp has no named seeds (caps named_seeds): rebuild it (tools/build_engine.sh)")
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
        PATH_P["p"] = min(max(a.path_moves, 0.0), 0.5)
        PATH_P["compact"] = min(max(a.compact_moves, 0.0), 0.5)
        TRADE["p"] = None if a.trade_moves is None else min(max(a.trade_moves, 0.0), 0.5)
        EXIT["p"] = None if a.exit_moves is None else min(max(a.exit_moves, 0.0), 0.5)
        EXIT["edge_safe"] = a.edge_safe
        SHORT["k"] = None if a.short_clock is None else min(max(a.short_clock, 0.2), 1.0)
        SHORT["until"] = min(max(a.short_clock_until or 0.0, 0.0), 1.0)
        SHORT["all"] = a.short_clock_seeds == "all"
        BP_UNTIL["f"] = None if a.bp_until is None or not a.bp_until < 1.0 else max(a.bp_until, 0.0) or None
        BP_UNTIL["all"] = a.bp_until_seeds == "all"
        POCKET["all"] = a.pocket_seeds == "all"
        LOCK["on"] = None if a.lock_wedge is None else a.lock_wedge == "on"
        ROUNDS["mode"] = "off" if a.bench or SHORT["k"] is not None or BP_UNTIL["f"] is not None or POCKET["all"] else a.rounds
        if ZONE_SEEDS and (a.ruin or a.block_move) and not rust_caps().get("ruin"):
            print("note: --ruin / --block-move: this bxp has no ruin-and-recreate moves (caps ruin); the search runs "
                  "without them", flush=True)
        for sd, (L, ln, origin) in mix.items():
            if sd in aims:
                mix[sd] = (L, ln, origin + f", searched in {aims[sd]} aim")
            print(f"seed {sd} starts from {mix[sd][2]}", flush=True)
        if not STRATEGY_SEEDS:  # (with strategy seeds every start comes from bxp's seed source)
            n_save = sum(1 for sd in seeds if sd not in aims and mix.get(sd, (0, 0, ""))[2].startswith("the save"))
            print(f"seeds from the save's own layout: {n_save}, not counting human-aim seeds", flush=True)
        if os.environ.get("LAYOUT_STARTS_ONLY"):  # scripts/test-save-starts.sh: the seeds' starts, no search
            return
        stage_time("search starts")
        retune_job = start_retune(start, tiles, base, start_launch(launch, tiles)) if known and sim_mode() else None
        t_wall = time.time()
        # rust-search-2, 3 Dec (the game PC, 120 s loop run: 23 s earlier plans + 120 s search + 18 s screen): the
        # budget is wall time to the final pick, so the search gets what the earlier plans and the screen leave
        search_s, slack = a.seconds, a.pick_seconds
        if not a.iters and not a.search_seconds_only and not a.bench:
            slack = min(a.pick_seconds, SCREEN_RESERVE) if a.pick_seconds else 0  # 0: no limit, as before
            search_s = max(10.0, a.seconds - (t_wall - _STAGE["t0"]) - (slack or SCREEN_RESERVE) - REPORT_RESERVE)
            print(f"search: {search_s:.1f}s of the {a.seconds:g} s budget ({t_wall - _STAGE['t0']:.1f} s before it, "
                  f"{slack:g} s for the screen and {REPORT_RESERVE:g} s for the reports after it)", flush=True)
        rebuild = [sd for sd, q in zip(seeds, plan) if q["kind"] in ("zone", "funnel", "topfree") and not q["hand"]
                   and sd not in ELITE["seeded"]]
        # (auto goes by the budget asked for, a.seconds: the search's own share is some seconds less)
        preset = rounds_preset(a.seconds, a.iters or None, seeds, rebuild, aims) if known else None
        if preset:
            seeds, results = run_rounds(preset, start, tiles, base, launch, search_s, seeds, rebuild, a.iters or None, starts,
                                        aims, mix, pick_slack=slack or None, pick_jobs=a.pick_jobs or None)
        else:
            results = run_searches(start, tiles, base, launch, search_s, seeds, 1 if a.chain is not None else a.jobs,
                                   a.iters or None, starts,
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
        for L, s, st in results:
            if s > best_s:
                best, best_s, best_l = L, s, st.get("launch") or launch
        launch_best = best_l
        if a.bench:
            n = sum(st["iters"] for _, _, st in results)
            per = [st["iters"] / max(st["seconds"], 1e-9) for _, _, st in results]
            on = f"{min(a.jobs, runs)} thread(s) of one bxp anneal"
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
                    # the archive's kind: an elite seed carries on its entry's kind, a round-2 seed (sd >= ROUND_SEED)
                    # is "round 2", every other seed its start's kind
                    r["lineage"] = ELITE["seeded"].get(sd) or r["start_kind"]
                rows += scr
                # a start engine-rs builds (zoned, funnel, top block) is not mix[sd]'s: its own score is not known here
                s0 = None if sd in ZONE_SEEDS and st.get("origin") else total_score(mix[sd][0], tiles, base, mix[sd][1])[0]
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
                print(f"  seed {sd}: from {origin}: " + (f"start {s0:.1f} -> " if s0 is not None else "") + f"best {s:.1f}; {len(okc)} of {len(scr)} screened "
                      f"bests acceptable" + (f", best acceptable check {max(okc):.1f}" if okc else ""), flush=True)
            for r in known:
                rows.append({**r, "label": f"earlier: {r['path']}",
                             "start_kind": "current layout, unsearched" if r["path"].startswith("current (save)") else "earlier plan, unsearched",
                             **({"lineage": r["elite_kind"]} if "elite_kind" in r else {})})
            one_run_scores(rows, tiles, base)
            next_harvest_scores(rows, tiles, base)
            pick, acceptable = pick_final(rows, tiles)
            stage_time("final pick")
            if not acceptable:  # pocket repair on the best candidates that keep every rule but the pocket one
                # (rows pick_final would not take are skipped)
                cands = sorted((r for r in rows if r["n_dead"] == 0 and r["sites_unreached"] == 0
                                and r["unlock_open"] == 0 and r["trapped"]
                                and not launch_red(r, tiles)),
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
            if pick is not None:  # who works which mine, and the order, on the pick
                # --iters: no deadline that counts (reproducible on any machine), as finish_retune
                t_left = RETUNE_WAIT_MAX if a.iters else RESTAFF_SECONDS if pick_end is None else \
                    min(RESTAFF_SECONDS, max(pick_end - time.time(), RESTAFF_MIN))
                ln2 = restaff(pick["layout"], tiles, base, pick["launch"], t_left, jobs=1 if a.chain is not None else a.jobs,
                              log=lambda m: print(m, flush=True))
                if ln2 is not None:
                    a2 = assess(pick["layout"], tiles, base, ln2)
                    s2 = total_score(pick["layout"], tiles, base, ln2)[0]
                    r2 = {**{k: v for k, v in pick.items() if k not in ONE_RUN_KEYS}, **a2, "launch": ln2, "score": s2,
                          "label": pick["label"] + " + staffing"}
                    rows = rows + [r2]
                    one_run_scores([pick, r2], tiles, base)
                    if staffing_better(r2, pick):  # judged as the pick ranks (staffing_better), as the guard below
                        pick = r2
                pick, guard = staffing_guard(pick, tiles, base)
                if guard is not None:
                    rows = rows + [guard]
                stage_time("staffing")
            # the tidy pass last, from the staffed pick (7 Dec, bench town-1741: run before the staffing climb, a tidy
            # row beat the bare pick but the climb then gained less on it than on the pick, -1.86 %); its rows compete
            # with the staffed pick alone, so the plan is never worse than without it
            if pick is not None and acceptable and TIDY["iters"] and sim_mode() and ONE_RUN["on"]:
                print("tidy pass on the pick:", flush=True)
                got = tidy(pick["layout"], tiles, base, pick["launch"], log=lambda m: print(m, flush=True))
                if got:
                    tid = [{**{k: v for k, v in pick.items() if k not in ONE_RUN_KEYS}, **assess(L2, tiles, base, ln2),
                            "layout": L2, "launch": ln2, "score": sc, "label": pick["label"] + " + tidy"}
                           for L2, ln2, sc, _ in got]
                    rows = rows + tid
                    one_run_scores([pick] + tid, tiles, base)
                    next_harvest_scores([pick] + tid, tiles, base)
                    for r, (_, _, _, txt) in zip(tid, got):
                        print(f"   {txt}: one exact run {r.get('one_run') or 0:.1f}, "
                              f"{'acceptable' if r['ok'] else 'NOT acceptable'}", flush=True)
                    # only rows strictly above the staffed pick's one exact run compete (pick_final's near-tie rule could
                    # otherwise take one a little below it for its next-harvest mean)
                    p1 = pick.get("one_run")
                    better = [r for r in tid if p1 is not None and r.get("one_run") is not None and r["one_run"] > p1]
                    if better:
                        pick, acceptable = pick_final([pick] + better, tiles)
                stage_time("tidy pass")
            write_candidates(rows, pick, a.out)
            if ELITE["path"] and not a.elite_read_only:
                try:  # (the archive is a help: a disk or permission error there never costs the plan)
                    elite_update(rows, tiles, log=lambda m: print(m, flush=True))
                except OSError as e:
                    print(f"note: the elite archive was not updated ({e})", flush=True)
            one_run_net(pick, rows, tiles=tiles)
            start_kind_report(rows, pick, town=os.environ.get("BXP_TOWN"))
            INCOME.clear()
            INCOME.update(income_report(pick, rows))
            TIMELINE.clear()
            TIMELINE.update(timeline_report(pick, rows, tiles, base))
            if pick is None:
                raise SystemExit(f"NO PLAN: every candidate, the save's own layout included, traps a worker in a pocket "
                                 f"at the {aim_mode()} aim's error ({len(rows)} candidates); nothing is written")
            best, launch_best = [b.copy() for b in pick["layout"]], pick["launch"]
            kept_current = pick["label"].removesuffix(" (the save's workers)").removesuffix(" + staffing") in ("earlier: current (save)", "earlier: current (save), re-tuned launch")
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
    st_jobs, st_changes, st_crew = plan_staffing(best, launch_best) if sim_mode() else ({}, [], [])
    print("who works where: " + ("; ".join(f"{c['name']} #{c['id']}: {c['from'] or 'nobody'} -> {c['to'] or 'nobody'}"
                                          for c in st_changes) or "as in the save"), flush=True)
    out = {"save": paths.rel(a.save, ROOT), "score": best_s, "aim_mode": aim_mode(), "scores": scores, "helper": helper,
           "pocket": pockets, "sequence_error": seq_error,
           "launch_exact": launch_exact(launch_best), "aim": aim_d, "staffing": st_jobs, "staffing_changes": st_changes,
           "crew": st_crew, "staff": CONF["opts"].get("staff") or {},
           "one_run": ONE_RUN["report"] if ONE_RUN["on"] else None, "income": dict(INCOME) or None, "timeline": dict(TIMELINE) or None,   # one-run scoring's pick and its 64-harvest check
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
    if known or one_res is not None:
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
        out["pick"] = pick["label"] if pick else (one_res.get("seedOrigin") if one_res else None)
        out["kept_current"] = kept_current
        out["seeds"] = seed_rows
        for srow in fa["sites"]:
            print(f"site {srow['name']} #{srow['id']} ({srow['state'][1:].lower()}): {srow['bp']:.1f} build points per "
                  f"harvest (needs {srow['req']:g}), {srow['left']} left -> "
                  + (f"{srow['harvests']} harvest(s)" if srow["harvests"] else "never"), flush=True)
        if one_res is not None:
            out["one_search"] = {k: one_res.get(k) for k in ("seedOrigin", "rank", "assess", "leaves", "nextMean", "restaff",
                                                              "keptCurrent", "iters")}
    if known:
        kb = known[0]
        out["known_best"] = {"path": kb["path"], "score": kb["score"], "check_score": kb["check"], "ok": kb["ok"],
                             "trapped": kb["trapped"], "sites_short": kb["sites_short"], "n_dead": kb["n_dead"],
                             "sites_unreached": kb["sites_unreached"], "sites": kb["sites"],
                             "launch_exact": launch_exact(kb["launch"]),
                             "staffing": {str(k): c for k, c in launch_staff(kb["launch"])},
                             "final": [{"id": b.id, "type": b.type, "pos": [b.x, b.y, b.rot], "planned": b.planned}
                                       for b in kb["layout"]]}
        out["known"] = [{"path": r["path"], "score": r["score"], "check_score": r["check"], "ok": r["ok"],
                         "trapped": r["trapped"], "sites_short": r["sites_short"], "n_dead": r["n_dead"],
                         "sites_unreached": r["sites_unreached"]} for r in known]
        print(f"check score ({CHECK_RUNS} harvests, {aim_mode()} aim spread): proposed {cs:.1f}, best earlier plan "
              f"{kb['check']:.1f} ({kb['path']})" + ("" if cs >= kb["check"] - 1e-9 or not kb["ok"] else "  BELOW (planned "
                                                                        "stage-2 placement changed it)"), flush=True)
    stage_time("final assessment")
    out["engine"] = "rust"
    out["frame_rate"] = dict(FRAME)
    if RUST_GAP:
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


if __name__ == "__main__":
    main()
