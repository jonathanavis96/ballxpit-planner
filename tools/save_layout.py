#!/usr/bin/env python3
"""Write a town layout straight into a BALL x PIT save (meta1.yankai), by patching values in place.

Usage:
    python3 tools/save_layout.py write --save IN.yankai --plan PLAN.json --out OUT.yankai [--launch] [--order] [--hut-aim] [--staff]
    python3 tools/save_layout.py check --save IN.yankai --plan PLAN.json [--launch]  # validate + list, write nothing
    python3 tools/save_layout.py selftest [--save PATH ...]                 # proof of safety (see selftest())

PLAN.json is a tools/layout.py output (data/layout-moves*.json) or a planner plan file: its "final" list gives
{"id", "pos": [x, y, rot]} per building (bottom-left tile, Rotation 0..3 clockwise, as tools/decode_save.py
reports them). Entries with "planned": true (buildings not built yet) are skipped. A plan with only "moves" is
read as the last "to" of each building. Buildings the plan does not mention keep their position.
With --launch the plan's "launch_exact" ({"x_world", "aim": [ax, ay]}, from tools/layout.py) is also written into
MetaSaveData.LastHarvestX / LastHarvestAim (approved 2026-12-02 16:10). A plan holding only
"launch_exact" writes the launch and moves nothing. With --order also MetaSaveData.CharWorkerOrder from the plan's
launch_exact.order (approved 2026-12-02 18:40): the named workers first, the save's others after them in their order;
only a reordering of the same list (same length, same characters), in place. With --hut-aim each Gatherer's Hut's
direction from the plan's "hut_aim" ({id: degrees}, tools/gatherer_hut.py via tools/layout.py) into that building's
Buildings[].LauncherAimDir (a UnityEngine.Vector2, the unit vector (cos, sin)), kIdleLauncher buildings only
(approved 2026-12-03 10:10), plus ShouldRecalculateLaunchers = true when a direction changes, so the game recomputes
the hut's LauncherHitBuildings at load (notes/gatherer-hut.md). Planned huts (not built yet) are skipped.
With --staff the plan's "staffing" ({building id: CharType name or null}) is written as the game stores a job, on both
sides: Buildings[].WorkerChar and the character's CurState, WorkerBuildingId and WorkerBuildingType (approved 2026-12-04
05:5x). Buildings it does not name keep their worker; a plan without it (or an empty one) writes nothing.

What changes in the file (read from the game's code, see notes/save-writing.md):
  Buildings[i].X, .Y (float32 world centre) and .Rotation (int32) for every building whose position changes,
  and MetaSaveData.ShouldRecalculateLaunchers = true when anything moved, exactly as the game's own Rearrange
  mode does (BaseGridMgr.ClickRearrange). Nothing else: the per-chunk cell index (BaseChunkInst.Buildings) is
  not serialised and is rebuilt from X/Y/Rotation at load (BuildingMgr.OnSaveLoaded -> RegisterBuildingToChunk).
With --launch also LastHarvestX (float32, world x of the player) and the two float32 items of LastHarvestAim (a
UnityEngine.Vector2, the unit aim direction): the game writes them at each launch and restores them when harvest
mode opens (BaseMgr.LaunchWorkers, InitWorkerMode, RunEnterWorkerMode; notes/harvest-model.md).
All are fixed-size Odin entries, so the file keeps its size and no node is re-serialised.

Every write is verified before the file is accepted: the output is re-parsed, decoded, and compared with the
input (only the patched value bytes may differ; the parsed trees may differ only in those fields; the decoded
positions must equal the plan; no overlapping cells; every cell on a purchased chunk; the launch read back equals
the plan's, rounded to float32).
"""
import argparse
import hashlib
import json
import math
import os
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
import paths  # noqa: E402  (tools/paths.py)
import odin  # noqa: E402
from decode_save import footprint_cells  # noqa: E402
from enums import BUILDING_TYPE  # noqa: E402

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TILE = 1.125
CHUNK_W, CHUNK_H, CHUNKS = 8, 6, 5
GRID_W, GRID_H = CHUNK_W * CHUNKS, CHUNK_H * CHUNKS
B = json.load(open(os.path.join(ROOT, "data/buildings.json")))

SCALAR_SIZE = {15: 1, 17: 1, 19: 2, 21: 2, 23: 4, 25: 4, 27: 8, 29: 8, 31: 4, 33: 8, 43: 1}  # named entry -> bytes
AIM_MIN_DEG, AIM_MAX_DEG = 20.0, 160.0  # the game clamps the harvest aim to this range (notes/harvest-aim.md)


class SaveError(Exception):
    pass


# Every save field this writer may change, with the maintainer's approval. AGENTS.md ("Game files") names the same fields;
# the selftest checks that it does. verify() refuses a changed byte outside the fields a write was asked for.
AUTHORIZED_FIELDS = {
    "Buildings[].X": "positions, 2026-12-02", "Buildings[].Y": "positions, 2026-12-02",
    "Buildings[].Rotation": "positions, 2026-12-02",
    "ShouldRecalculateLaunchers": "with positions, as the game's own Rearrange sets it, 2026-12-02",
    "LastHarvestX": "the harvest launch (--launch), 2026-12-02 16:10",
    "LastHarvestAim": "the harvest launch (--launch), 2026-12-02 16:10",
    "CharWorkerOrder": "the worker order (--order), 2026-12-02 18:40",
    "Buildings[].LauncherAimDir": "a Gatherer's Hut's direction (--hut-aim, kIdleLauncher buildings only), 2026-12-03 10:10",
    **{f: "which character works each building (--staff), 2026-12-04 05:5x" for f in (
        "Buildings[].WorkerChar", "Chars[].CurState", "Chars[].WorkerBuildingId", "Chars[].WorkerBuildingType")},
}
HUT_TYPE = "kIdleLauncher"  # Gatherer's Hut: the only building whose LauncherAimDir the writer may change
CHAR_IDLE, CHAR_WORKING, CHAR_MOON = 0, 1, 2  # CharMetaInst.CurState
NEVER_WORKS = "kInfluencer"  # the game never lets this character work a building


# ----------------------------------------------------------------------------------------------- parsing

class OffsetReader(odin.OdinReader):
    """odin.OdinReader that also records, per node, the file offset of each named fixed-size value ("$off": name ->
    (offset, entry)) and of each unnamed one ("$ioff": index in "$items" -> (offset, entry), e.g. a Vector2's x, y)."""

    def read_value(self, t):
        name, val = super().read_value(t)
        if isinstance(val, tuple) and val and val[0] == "$prim":  # (offset of the raw bytes, count, element size)
            self._last_prim = (self.p - val[1] * val[2], val[1], val[2])
        return name, val

    def read_array_body(self):
        """odin's, recording each element's (offset, entry) when it is an unnamed fixed-size value (self._elem_off,
        None when any element is not): e.g. a List<CharType> written as one Int32 entry per element. One pass (it
        used to read each array twice, and so a nested array 2^depth times)."""
        self.unpack("<q")  # declared length
        out, ranks, offs = [], None, []
        while True:
            t = self.u8()
            if t == 7:
                break
            name, val = self.read_value(t)
            offs.append((self.p - SCALAR_SIZE[t - 1], t) if (t % 2 == 0 and (t - 1) in SCALAR_SIZE and name is None
                                                            and not isinstance(val, (dict, list, tuple))) else None)
            if isinstance(val, tuple) and val and val[0] == "$prim":
                val = self.decode_prim(None, val)
            if name == "ranks":  # multi-dimensional array: "3|3" (as odin.OdinReader.read_array_body)
                ranks = [int(x) for x in val.split("|")]
                continue
            out.append(val)
        if ranks and len(ranks) == 2:
            w = ranks[1]
            out = [out[i * w:(i + 1) * w] for i in range(ranks[0])]
        self._elem_off = offs if offs and None not in offs and len(offs) == len(out) else None
        return out

    def read_node_body(self, node):
        while True:
            t = self.u8()
            if t == 5:
                return
            if t == 49:
                raise ValueError("EndOfStream inside node")
            name, val = self.read_value(t)
            if t in SCALAR_SIZE and name is not None:
                node.setdefault("$off", {})[name] = (self.p - SCALAR_SIZE[t], t)
            if t <= 44 and t % 2 == 0 and (t - 1) in SCALAR_SIZE and name is None:
                node.setdefault("$ioff", {})[len(node.get("$items", []))] = (self.p - SCALAR_SIZE[t - 1], t)
            if isinstance(val, tuple) and val and val[0] == "$prim":
                node["$array"] = self.decode_prim(node.get("$type"), val)
            elif t == 6:
                node["$array"] = val
                if self._elem_off:
                    node["$eoff"] = self._elem_off  # [(offset, entry)] per element (fixed-size values)
            elif name is None:
                node.setdefault("$items", []).append(val)
            else:
                node[name] = val


def parse(data):
    r = OffsetReader(data)
    root = r.read_root()
    return root


def arr(x):
    return x["$array"] if isinstance(x, dict) and "$array" in x else x


def tile_size(btype, rot):
    w0, h0 = B.get(btype, {}).get("tile_size", [1, 1])
    return (h0, w0) if rot % 2 else (w0, h0)


def grid_pos(b):
    """Bottom-left tile of a raw BuildingInst, the same formula as tools/decode_save.py."""
    t = BUILDING_TYPE[b["Type"]]
    rot = b["Rotation"]
    w, h = tile_size(t, rot)
    return round(b["X"] / TILE - w / 2 + 0.5), round(b["Y"] / TILE - h / 2 + 0.5), rot


def world_pos(btype, x, y, rot):
    """Inverse of grid_pos, rounded to float32 the way the game stores it."""
    w, h = tile_size(btype, rot)
    f32 = lambda v: struct.unpack("<f", struct.pack("<f", v))[0]  # noqa: E731
    return f32((x + w / 2 - 0.5) * TILE), f32((y + h / 2 - 0.5) * TILE)


def cells_of(btype, x, y, rot):
    info = B.get(btype, {})
    w0, h0 = info.get("tile_size", [1, 1])
    return [(x + dx, y + dy) for dx, dy in footprint_cells(info.get("inner_grid"), w0, h0, rot)]


def purchased_tiles(root):
    out = set()
    for row in arr(root["BaseChunks"]):
        for c in arr(row):
            if c["IsPurchased"]:
                out |= {(c["X"] * CHUNK_W + i, c["Y"] * CHUNK_H + j) for i in range(CHUNK_W) for j in range(CHUNK_H)}
    return out


def buildings(root):
    return arr(root["Buildings"])


def current_layout(root):
    return {b["Id"]: grid_pos(b) for b in buildings(root)}


# ----------------------------------------------------------------------------------------------- plans

def load_plan(path_or_obj):
    """{id: (x, y, rot)} from a layout.py / planner file (or an already-loaded dict)."""
    d = json.load(open(path_or_obj)) if isinstance(path_or_obj, str) else path_or_obj
    target, types = {}, {}
    if "final" in d:
        for e in d["final"]:
            if e.get("planned"):
                continue
            bid = e["id"]
            if bid in target:
                raise SaveError(f"plan lists building {bid} twice")
            target[bid] = tuple(int(v) for v in e["pos"])
            if e.get("type"):
                types[bid] = e["type"]
    elif "moves" in d:
        for m in d["moves"]:
            target[m["id"]] = tuple(int(v) for v in m["to"])
    elif "buildings" in d:  # a decoded data/save.json: its own positions
        for b in d["buildings"]:
            target[b["id"]] = (b["x"], b["y"], b.get("rotation", 0))
            types[b["id"]] = b["type"]
    elif "launch_exact" in d or "hut_aim" in d or "staffing" in d:  # no building moves
        pass
    else:
        raise SaveError("plan has neither 'final' nor 'moves'")
    return target, types


def load_launch(path_or_obj):
    """(x_world, (ax, ay)) from a plan's "launch_exact" (tools/layout.py), or SaveError when it has none."""
    d = json.load(open(path_or_obj)) if isinstance(path_or_obj, str) else path_or_obj
    le = d.get("launch_exact") if isinstance(d, dict) else None
    if not isinstance(le, dict):
        raise SaveError("plan has no 'launch_exact' to write (tools/layout.py writes it with every plan)")
    try:
        x = float(le["x_world"])
        ax, ay = (float(v) for v in le["aim"])
    except (KeyError, TypeError, ValueError):
        raise SaveError("bad launch_exact: it needs a number x_world and aim [ax, ay]")
    return x, (ax, ay)


def f32(v):
    return struct.unpack("<f", struct.pack("<f", v))[0]


def launch_range(root):
    """World x range of the launcher: over the bottom purchased row's columns (tools/layout.py launch_range)."""
    tiles = purchased_tiles(root)
    y0 = min(y for _, y in tiles)
    cols = [x for x, y in tiles if y == y0]
    return (min(cols) - 0.45) * TILE, (max(cols) + 0.45) * TILE


def check_launch(root, launch):
    """The launch the writer will store, as float32 (x, ax, ay), or SaveError. An aim more than 1e-6 off unit length
    is normalised first (refused beyond 1e-3)."""
    x, (ax, ay) = launch
    if not all(math.isfinite(v) for v in (x, ax, ay)):
        raise SaveError("launch x or aim is not a finite number")
    n = math.hypot(ax, ay)
    if abs(n - 1) > 1e-3:
        raise SaveError(f"launch aim ({ax:.6f}, {ay:.6f}) is not a unit vector (length {n:.6f})")
    if abs(n - 1) > 1e-6:  # a unit vector already (the game's own float32 values) is kept as it is
        ax, ay = ax / n, ay / n
    ang = math.degrees(math.atan2(ay, ax))
    if not (AIM_MIN_DEG - 1e-3 <= ang <= AIM_MAX_DEG + 1e-3):
        raise SaveError(f"launch angle {ang:.3f} degrees is outside the game's 20-160 degree range")
    lo, hi = launch_range(root)
    if not (lo <= x <= hi):
        raise SaveError(f"launch x {x:.4f} is outside the launcher's range {lo:.3f}..{hi:.3f} (bottom purchased row)")
    return f32(x), f32(ax), f32(ay)


def current_launch(root):
    """(LastHarvestX, (ax, ay)) as the save holds them."""
    return float(root["LastHarvestX"]), tuple(float(v) for v in root["LastHarvestAim"]["$items"])


def load_order(path_or_obj):
    """The plan's worker order (launch_exact.order: CharType names, first launched first), or None when it has none."""
    d = json.load(open(path_or_obj)) if isinstance(path_or_obj, str) else path_or_obj
    le = d.get("launch_exact") if isinstance(d, dict) else None
    order = le.get("order") if isinstance(le, dict) else None
    return list(order) if order else None


def check_order(root, order):
    """The full CharWorkerOrder the writer will store (CharType ints), or SaveError. The plan names the first workers
    in order; the save's other workers keep their order after them. The list keeps its length and its characters
    (the game fills it as characters join: BaseMgr.SetUpActiveWorkers walks it), so only a reordering is written."""
    from enums import CHAR_TYPE
    if not isinstance(order, (list, tuple)) or not all(isinstance(c, str) for c in order):
        raise SaveError("worker order must be a list of character type names (e.g. ['kRecaller', 'kTiptoer'])")
    node = root.get("CharWorkerOrder")
    if not (isinstance(node, dict) and str(node.get("$type", "")).startswith("System.Collections.Generic.List`1[[CharType")
            and isinstance(node.get("$array"), list) and len(node.get("$eoff") or []) == len(node["$array"])
            and all(e == 30 for _, e in node["$eoff"])):  # Odin writes an enum as an unnamed UInt64 entry
        raise SaveError("CharWorkerOrder is not a List<CharType> of one UInt64 entry per worker")
    cur = list(node["$array"])
    want = []
    for c in order:
        if c not in CHAR_TYPE:
            raise SaveError(f"unknown character type {c!r} in the worker order")
        v = CHAR_TYPE.index(c)
        if v in want:
            raise SaveError(f"{c} is named twice in the worker order")
        if v not in cur:
            raise SaveError(f"{c} is not in the save's worker list {[CHAR_TYPE[x] for x in cur]}: the writer only "
                            "reorders it")
        want.append(v)
    return want + [v for v in cur if v not in want]


def load_hut_aim(path_or_obj):
    """({id: degrees}, {planned ids}) from a plan's "hut_aim" (tools/layout.py writes CONF hut_aim: one direction per
    staffed Gatherer's Hut, built or planned), or SaveError when the plan has none."""
    d = json.load(open(path_or_obj)) if isinstance(path_or_obj, str) else path_or_obj
    ha = d.get("hut_aim") if isinstance(d, dict) else None
    if not isinstance(ha, dict):
        raise SaveError("plan has no 'hut_aim' to write (tools/layout.py writes it with every plan)")
    aims = {}
    for k, v in ha.items():
        try:
            if isinstance(v, bool):
                raise ValueError
            bid, deg = int(k), float(v)
        except (TypeError, ValueError, OverflowError):
            raise SaveError(f"bad hut_aim entry {k!r}: {v!r} (it needs a building id and a number of degrees)")
        if bid in aims:
            raise SaveError(f"hut_aim names building {bid} twice")
        aims[bid] = deg
    return aims, planned_ids(d)


def planned_ids(d):
    """Ids of a plan's buildings that are not built yet."""
    try:
        return {int(e["id"]) for e in d.get("final") or [] if e.get("planned")}
    except (KeyError, TypeError, ValueError):
        raise SaveError("a planned entry of the plan's 'final' has no numeric id")


def check_hut_aim(root, aims, planned=()):
    """{id: (float32 ax, float32 ay)} the writer will store in Buildings[id].LauncherAimDir, or SaveError. Only a
    Gatherer's Hut (kIdleLauncher) may be aimed; the angle must be in the game's 20-160 degree range (the hut's aim
    preview is the harvest's own, BallPreview.SetAimDirWorker). A planned hut the save does not hold yet is skipped.
    A direction equal (1e-6 degrees) to the save's own keeps the save's bytes, so writing the save's own aim is
    byte-identical."""
    from fdlibm import atan2, cos, degrees, radians, sin
    by_id = {b["Id"]: b for b in buildings(root)}
    out = {}
    for bid, deg in sorted(aims.items()):
        if bid not in by_id:
            if bid in planned:
                continue
            raise SaveError(f"hut_aim names building {bid}, which is not in the save")
        b = by_id[bid]
        t = BUILDING_TYPE[b["Type"]]
        if t != HUT_TYPE:
            raise SaveError(f"hut_aim names building {bid} ({t}): only a Gatherer's Hut ({HUT_TYPE}) has a direction "
                            "the writer may set")
        la = b.get("LauncherAimDir")
        if not (isinstance(la, dict) and str(la.get("$type", "")).startswith("UnityEngine.Vector2")
                and len(la.get("$items", [])) == 2 and set(la.get("$ioff", {})) == {0, 1}
                and all(e == 32 for _, e in la["$ioff"].values())):
            raise SaveError(f"Gatherer's Hut {bid}: LauncherAimDir is not a Vector2 of two float entries")
        old = tuple(float(v) for v in la["$items"])
        if not math.isfinite(deg):
            raise SaveError(f"Gatherer's Hut {bid}: direction {deg} is not a finite number of degrees")
        if (old[0] or old[1]) and abs(degrees(atan2(old[1], old[0])) - deg) <= 1e-6:
            out[bid] = old  # the save's own direction (set in game): kept as it is, even outside 20-160
        elif not (AIM_MIN_DEG - 1e-3 <= deg <= AIM_MAX_DEG + 1e-3):
            raise SaveError(f"Gatherer's Hut {bid}: direction {deg} degrees is outside the game's 20-160 degree range")
        else:
            a = radians(deg)
            out[bid] = (f32(cos(a)), f32(sin(a)))
    return out


def load_staffing(path_or_obj):
    """({id: CharType name or None}, {planned ids}) from a plan's "staffing" (tools/layout.py), or (None, {planned ids})
    when the plan has none or an empty one (older plans): nothing is written then."""
    d = json.load(open(path_or_obj)) if isinstance(path_or_obj, str) else path_or_obj
    st = d.get("staffing") if isinstance(d, dict) else None
    if st is None or st == {}:
        return None, planned_ids(d) if isinstance(d, dict) else set()
    if not isinstance(st, dict):
        raise SaveError("the plan's staffing must be {building id: character type name or null}")
    out = {}
    for k, v in st.items():
        try:
            bid = int(k)
        except (TypeError, ValueError):
            raise SaveError(f"bad staffing entry {k!r}: {v!r} (it needs a building id)")
        if v is not None and not isinstance(v, str):
            raise SaveError(f"bad staffing entry {k!r}: {v!r} (it needs a character type name or null)")
        if bid in out:
            raise SaveError(f"staffing names building {bid} twice")
        out[bid] = v
    return out, planned_ids(d)


def char_name(v):
    from enums import CHAR_TYPE
    return CHAR_TYPE[v] if 0 <= v < len(CHAR_TYPE) else f"character {v}"


def save_chars(root):
    """Chars[], each at the index of its own CharType, or SaveError."""
    chars = arr(root.get("Chars"))
    if not isinstance(chars, list) or not all(isinstance(c, dict) and c.get("Type") == i for i, c in enumerate(chars)):
        raise SaveError("Chars is not a list with one entry per character type, in order")
    return chars


def check_jobs(root):
    """Every job in the save must agree on both sides, as the game's load checks it (SaveMgr.LoadMetaInSlot resets a
    building's WorkerChar unless that character is kWorking at that building) and the other way round; else SaveError."""
    chars = save_chars(root)
    by_id = {b["Id"]: b for b in buildings(root)}
    for bid, b in by_id.items():
        v = b["WorkerChar"]
        if v == -1:
            continue
        if not 0 <= v < len(chars):
            raise SaveError(f"building {bid} has worker {v}, which is no character of the save")
        if chars[v]["CurState"] != CHAR_WORKING or chars[v]["WorkerBuildingId"] != bid:
            raise SaveError(f"building {bid} has worker {char_name(v)}, but that character's own record is state "
                            f"{chars[v]['CurState']} at building {chars[v]['WorkerBuildingId']}")
    for v, c in enumerate(chars):
        bid = c["WorkerBuildingId"]
        if c["CurState"] == CHAR_WORKING or (c["CurState"] == CHAR_IDLE and bid != -1):
            if bid not in by_id or by_id[bid]["WorkerChar"] != v:
                raise SaveError(f"{char_name(v)}'s own record is state {c['CurState']} at building {bid}, but that "
                                "building does not have it as its worker")


def check_staffing(root, staffing, planned=()):
    """{id: CharType int, -1 = nobody} the writer will store for the buildings the plan names, or SaveError. Buildings
    not in the save are left out when planned (not built yet) or when the plan has nobody there."""
    from enums import BUILDING_STATE, CHAR_TYPE
    check_jobs(root)
    chars = save_chars(root)
    order = list(arr(root["CharWorkerOrder"]))
    by_id = {b["Id"]: b for b in buildings(root)}
    out, named = {}, {}
    for bid, c in sorted(staffing.items()):
        v = -1
        if c is not None:
            if c not in CHAR_TYPE or CHAR_TYPE.index(c) >= len(chars):
                raise SaveError(f"unknown character type {c!r} in the staffing")
            v = CHAR_TYPE.index(c)
            if v in named:
                raise SaveError(f"{c} is named at two buildings in the staffing ({named[v]} and {bid})")
            named[v] = bid
        if bid not in by_id:
            if bid in planned or v == -1:
                continue
            raise SaveError(f"staffing names building {bid}, which is not in the save")
        out[bid] = v
        if v == -1:
            continue
        b = by_id[bid]
        t = BUILDING_TYPE[b["Type"]]
        if "IsWorkstation" not in ((B.get(t, {}).get("native") or {}).get("flags") or []):
            raise SaveError(f"staffing puts {c} at building {bid} ({t}), where nobody can work")
        if b["CurState"] == BUILDING_STATE.index("kScaffold"):
            raise SaveError(f"staffing puts {c} at building {bid} ({t}), which is not built yet (a scaffold)")
        if c == NEVER_WORKS:
            raise SaveError(f"{c} can never work a building")
        if chars[v].get("IsUnlocked") is not True:
            raise SaveError(f"{c} is not unlocked in the save")
        if chars[v]["CurState"] == CHAR_MOON:
            raise SaveError(f"{c} is on the moon and cannot work a building")
        if v not in order:
            raise SaveError(f"{c} is not in the save's worker list {[char_name(x) for x in order]}")
    for bid, b in by_id.items():
        if bid not in out and b["WorkerChar"] != -1 and b["WorkerChar"] in out.values():
            raise SaveError(f"{char_name(b['WorkerChar'])} works at building {bid}, which the staffing does not name, "
                            f"and the staffing puts it at building {named[b['WorkerChar']]}")
    return out


def staffing_jobs(root, want):
    """{CharType int: new building id, -1 = none} of the characters whose job a checked staffing changes."""
    new = {v: bid for bid, v in want.items() if v != -1}
    old = {b["WorkerChar"]: b["Id"] for b in buildings(root) if b["WorkerChar"] != -1}
    out = {v: new.get(v, -1) for v, bid in old.items() if bid in want and new.get(v) != bid}
    out.update({v: bid for v, bid in new.items() if old.get(v) != bid})
    return out


def staffing_changes(root, staffing, planned=()):
    """[{"id", "type", "name", "from", "to"}] of the buildings whose worker differs from the plan's, or SaveError."""
    want = check_staffing(root, staffing, planned)
    nm = lambda v: None if v == -1 else char_name(v)  # noqa: E731
    out = []
    for b in buildings(root):
        if b["Id"] in want and want[b["Id"]] != b["WorkerChar"]:
            t = BUILDING_TYPE[b["Type"]]
            out.append({"id": b["Id"], "type": t, "name": B.get(t, {}).get("name"), "from": nm(b["WorkerChar"]),
                        "to": nm(want[b["Id"]])})
    return out


def staffing_text(changes):
    """One line for a list of staffing changes."""
    return ", ".join(f"{c['name']} #{c['id']} {c['from'] or 'nobody'} -> {c['to'] or 'nobody'}" for c in changes)


def resolve(root, target, types=None, strict_ids=True):
    """Full {id: (x, y, rot)} for every building in the save, after applying the plan, validated."""
    types = types or {}
    by_id = {b["Id"]: b for b in buildings(root)}
    if len(by_id) != len(buildings(root)):
        raise SaveError("save has duplicate building ids")
    unknown = sorted(set(target) - set(by_id))
    if unknown and strict_ids:
        raise SaveError(f"plan moves buildings that are not in the save: {unknown}")
    final = current_layout(root)
    for bid, pos in target.items():
        if bid not in by_id:
            continue
        t = BUILDING_TYPE[by_id[bid]["Type"]]
        if bid in types and types[bid] != t:
            raise SaveError(f"building {bid} is {t} in the save but {types[bid]} in the plan")
        if not (0 <= pos[2] <= 3):
            raise SaveError(f"building {bid}: rotation {pos[2]} not in 0..3")
        final[bid] = pos
    check_layout(root, final)
    return final


def check_layout(root, final):
    """Every cell on the 40x30 grid and on a purchased chunk; no two buildings share a cell."""
    owned = purchased_tiles(root)
    occ = {}
    for b in buildings(root):
        t = BUILDING_TYPE[b["Type"]]
        x, y, rot = final[b["Id"]]
        if B.get(t, {}).get("tile_size") is None:
            raise SaveError(f"building {b['Id']} type {t} has no footprint in data/buildings.json")
        for c in cells_of(t, x, y, rot):
            if not (0 <= c[0] < GRID_W and 0 <= c[1] < GRID_H):
                raise SaveError(f"building {b['Id']} ({t}) at {x},{y} r{rot}: cell {c} is off the grid")
            if c not in owned:
                raise SaveError(f"building {b['Id']} ({t}) at {x},{y} r{rot}: cell {c} is not on a purchased chunk")
            if c in occ:
                raise SaveError(f"building {b['Id']} ({t}) at {x},{y} r{rot} overlaps building {occ[c]} at {c}")
            occ[c] = b["Id"]


# ----------------------------------------------------------------------------------------------- writing

def build(data, target, types=None, launch=None, order=None, hut_aim=None, planned=(), staff=None):
    """Return (new_bytes, report). Raises SaveError when the plan is unsafe or the result fails verification.
    launch: (x_world, (ax, ay)) to store in LastHarvestX / LastHarvestAim, or None to leave them.
    order: CharType names to launch first (CharWorkerOrder, approved 2026-12-02 18:40), or None to leave it.
    hut_aim: {id: degrees} for Gatherer's Huts (Buildings[].LauncherAimDir, approved 2026-12-03 10:10), or None;
    planned: plan ids not built yet (a hut_aim or a worker for one is skipped).
    staff: {id: CharType name or None} (which character works each building, approved 2026-12-04 05:5x), or None."""
    from enums import CHAR_TYPE
    root = parse(data)
    final = resolve(root, target, types)
    want_launch = check_launch(root, launch) if launch is not None else None
    want_order = check_order(root, order) if order is not None else None
    want_huts = check_hut_aim(root, hut_aim, planned) if hut_aim is not None else None
    want_staff = check_staffing(root, staff, planned) if staff is not None else None
    cur = current_layout(root)
    out = bytearray(data)
    patched = []  # (offset, size) of every value written
    moved = []
    for b in buildings(root):
        bid = b["Id"]
        t = BUILDING_TYPE[b["Type"]]
        x, y, rot = final[bid]
        wx, wy = world_pos(t, x, y, rot)
        off = b.get("$off", {})
        for key in ("X", "Y", "Rotation"):
            if key not in off:
                raise SaveError(f"building {bid}: no fixed-size {key} entry in the save")
        for key, fmt, val in (("X", "<f", wx), ("Y", "<f", wy), ("Rotation", "<i", rot)):
            p, entry = off[key]
            if (entry, fmt) not in ((31, "<f"), (23, "<i")):
                raise SaveError(f"building {bid}: {key} is entry type {entry}, expected {fmt}")
            struct.pack_into(fmt, out, p, val)
            patched.append((p, 4))
        if cur[bid] != final[bid]:
            moved.append((bid, t, cur[bid], final[bid]))
    by_id = {b["Id"]: b for b in buildings(root)}
    aimed = {bid: v for bid, v in (want_huts or {}).items()
             if v != tuple(float(x) for x in by_id[bid]["LauncherAimDir"]["$items"])}
    if moved or aimed:
        p, entry = root["$off"]["ShouldRecalculateLaunchers"]
        if entry != 43:
            raise SaveError("ShouldRecalculateLaunchers is not a boolean entry")
        out[p] = 1
        patched.append((p, 1))
    rep_launch = None
    if want_launch is not None:
        x, ax, ay = want_launch
        p, entry = root.get("$off", {}).get("LastHarvestX", (None, None))
        if entry != 31:
            raise SaveError("LastHarvestX is not a float entry")
        aim = root.get("LastHarvestAim")
        if not (isinstance(aim, dict) and str(aim.get("$type", "")).startswith("UnityEngine.Vector2")
                and len(aim.get("$items", [])) == 2 and set(aim.get("$ioff", {})) == {0, 1}
                and all(e == 32 for _, e in aim["$ioff"].values())):
            raise SaveError("LastHarvestAim is not a Vector2 of two float entries")
        struct.pack_into("<f", out, p, x)
        patched.append((p, 4))
        for i, v in ((0, ax), (1, ay)):
            q, _ = aim["$ioff"][i]
            struct.pack_into("<f", out, q, v)
            patched.append((q, 4))
        old_x, old_aim = current_launch(root)
        rep_launch = {"from": {"x_world": old_x, "aim": list(old_aim),
                               "angle_deg": math.degrees(math.atan2(old_aim[1], old_aim[0]))},
                      "to": {"x_world": x, "aim": [ax, ay], "angle_deg": math.degrees(math.atan2(ay, ax))}}
    rep_order = None
    if want_order is not None:
        old_order = list(root["CharWorkerOrder"]["$array"])
        for (q, _), v in zip(root["CharWorkerOrder"]["$eoff"], want_order):
            struct.pack_into("<Q", out, q, v)
            patched.append((q, 8))
        rep_order = {"from": [CHAR_TYPE[v] for v in old_order], "to": [CHAR_TYPE[v] for v in want_order],
                     "changed": old_order != want_order}
    rep_huts = None
    if want_huts is not None:
        from fdlibm import atan2, degrees
        rep_huts = []
        for bid, (ax, ay) in want_huts.items():
            la = by_id[bid]["LauncherAimDir"]
            old = tuple(float(v) for v in la["$items"])
            for i, v in ((0, ax), (1, ay)):
                q, _ = la["$ioff"][i]
                struct.pack_into("<f", out, q, v)
                patched.append((q, 4))
            rep_huts.append({"id": bid, "from": list(old),
                             "from_deg": degrees(atan2(old[1], old[0])) if (old[0] or old[1]) else None,
                             "to": [ax, ay], "to_deg": degrees(atan2(ay, ax)), "changed": bid in aimed})
    rep_staff = None
    if want_staff is not None:
        rep_staff = staffing_changes(root, staff, planned)

        def put(node, what, key, val):
            p, entry = node.get("$off", {}).get(key, (None, None))
            fmt = {"WorkerChar": "<i", "WorkerBuildingId": "<i"}.get(key, "<Q")
            if entry != (23 if fmt == "<i" else 29):
                raise SaveError(f"{what}: {key} is entry type {entry}, not the one the game writes")
            struct.pack_into(fmt, out, p, val)
            patched.append((p, SCALAR_SIZE[entry]))
        for bid, v in want_staff.items():
            if by_id[bid]["WorkerChar"] != v:
                put(by_id[bid], f"building {bid}", "WorkerChar", v)
        for v, bid in staffing_jobs(root, want_staff).items():  # as CharMetaInst.SetWorking / RemoveFromWorkstation
            c = save_chars(root)[v]
            put(c, char_name(v), "CurState", CHAR_WORKING if bid != -1 else CHAR_IDLE)
            put(c, char_name(v), "WorkerBuildingId", bid)
            if bid != -1:
                put(c, char_name(v), "WorkerBuildingType", by_id[bid]["Type"])
    out = bytes(out)
    verify(data, out, final, patched, bool(moved), want_launch, want_order, want_huts, bool(aimed), want_staff)
    return out, {"moved": moved, "n_buildings": len(final), "launch": rep_launch, "order": rep_order,
                 "hut_aim": rep_huts, "staff": rep_staff,
                 "staff_skipped": sorted(set(staff or ()) - set(want_staff or ()))}


def strip(node):
    """Parsed tree without the offset bookkeeping."""
    if isinstance(node, dict):
        return {k: strip(v) for k, v in node.items() if k not in ("$off", "$ioff", "$eoff")}
    if isinstance(node, list):
        return [strip(v) for v in node]
    return node


def tree_diff(a, b, path="", out=None):
    out = [] if out is None else out
    if type(a) is not type(b):
        out.append((path, a, b))
    elif isinstance(a, dict):
        for k in sorted(set(a) | set(b), key=str):
            if k not in a or k not in b:
                out.append((f"{path}.{k}", a.get(k, "<missing>"), b.get(k, "<missing>")))
            else:
                tree_diff(a[k], b[k], f"{path}.{k}", out)
    elif isinstance(a, list):
        if len(a) != len(b):
            out.append((path + ".len", len(a), len(b)))
        for i, (x, y) in enumerate(zip(a, b)):
            tree_diff(x, y, f"{path}[{i}]", out)
    elif a != b and not (isinstance(a, float) and a != a and b != b):
        out.append((path, a, b))
    return out


def authorized_bytes(root, moved, launch, order, huts=(), staff=None):
    """{field: set of byte offsets} of the value bytes of the AUTHORIZED_FIELDS a write may change, read from the
    original save's own offsets (not from what build() says it patched): the positions always (an unmoved building is
    rewritten with its own bytes), ShouldRecalculateLaunchers when something moved, the launch and the worker order
    only when asked for, and LauncherAimDir only of the huts asked for that the save itself says are Gatherer's Huts. staff ({id: CharType int}):
    WorkerChar only of the buildings named, the character fields only of the characters whose job changes."""
    out = {f: set() for f in AUTHORIZED_FIELDS}
    for b in buildings(root):
        for k in ("X", "Y", "Rotation"):
            p, _ = b["$off"][k]
            out[f"Buildings[].{k}"].update(range(p, p + 4))
    if moved:
        p, _ = root["$off"]["ShouldRecalculateLaunchers"]
        out["ShouldRecalculateLaunchers"].add(p)
    if launch:
        p, _ = root["$off"]["LastHarvestX"]
        out["LastHarvestX"].update(range(p, p + 4))
        for q, _ in root["LastHarvestAim"]["$ioff"].values():
            out["LastHarvestAim"].update(range(q, q + 4))
    if order:
        for q, _ in root["CharWorkerOrder"]["$eoff"]:
            out["CharWorkerOrder"].update(range(q, q + 8))
    for b in buildings(root):
        if b["Id"] in huts and BUILDING_TYPE[b["Type"]] == HUT_TYPE:
            for q, _ in b["LauncherAimDir"]["$ioff"].values():
                out["Buildings[].LauncherAimDir"].update(range(q, q + 4))
    if staff:
        for b in buildings(root):
            if b["Id"] in staff:
                p, e = b["$off"]["WorkerChar"]
                out["Buildings[].WorkerChar"].update(range(p, p + SCALAR_SIZE[e]))
        chars = save_chars(root)
        for v, bid in staffing_jobs(root, staff).items():
            for k in ("CurState", "WorkerBuildingId") + (("WorkerBuildingType",) if bid != -1 else ()):
                p, e = chars[v]["$off"][k]
                out[f"Chars[].{k}"].update(range(p, p + SCALAR_SIZE[e]))
    return out


def verify(old, new, final, patched, moved, launch=None, order=None, huts=None, aimed=False, staff=None):
    """Independent re-read of the output with the plain odin reader. launch: float32 (x, ax, ay) written, or None.
    order: the CharWorkerOrder ints written, or None. huts: {id: float32 (ax, ay)} written into Gatherer's Huts'
    LauncherAimDir, or None; aimed: a hut's direction changed (ShouldRecalculateLaunchers may be set). staff: {id: CharType int, -1 = nobody} of
    the buildings whose worker the plan names, or None."""
    if len(old) != len(new):
        raise SaveError("size changed")
    changed = [i for i in range(len(old)) if old[i] != new[i]]
    allowed = set()
    for p, n in patched:
        allowed.update(range(p, p + n))
    stray = [i for i in changed if i not in allowed]
    if stray:
        raise SaveError(f"{len(stray)} bytes changed outside the patched values, first at {stray[0]}")
    root_old = parse(old)
    auth = authorized_bytes(root_old, moved or aimed, launch is not None, order is not None, set(huts or ()), staff)
    every = set().union(*auth.values())
    outside = [i for i in changed if i not in every]
    if outside:
        asked = [f for f, v in auth.items() if v]
        raise SaveError(f"{len(outside)} bytes changed outside the authorized fields of this write ({asked}), first "
                        f"at {outside[0]}")
    if order is not None:  # the worker order's own byte check: one UInt64 per slot, each the CharType asked for
        slots = root_old["CharWorkerOrder"]["$eoff"]
        if len(slots) != len(order) or [struct.unpack_from("<Q", new, q)[0] for q, _ in slots] != list(order):
            raise SaveError("the CharWorkerOrder bytes do not hold the worker order asked for")
    try:
        a, b = odin.OdinReader(old).read_root(), odin.OdinReader(new).read_root()
    except Exception as e:  # a file the game cannot read would make it fall back to the backup
        raise SaveError(f"output does not parse: {e}")
    blds_a = {x["Id"]: i for i, x in enumerate(arr(a["Buildings"]))}
    ok_paths = {".ShouldRecalculateLaunchers"} if moved or aimed else set()
    for bid, i in blds_a.items():
        for k in ("X", "Y", "Rotation"):
            ok_paths.add(f".Buildings.$array[{i}].{k}")
    if launch is not None:
        ok_paths |= {".LastHarvestX", ".LastHarvestAim.$items[0]", ".LastHarvestAim.$items[1]"}
    if order is not None:
        ok_paths |= {f".CharWorkerOrder.$array[{i}]" for i in range(len(order))}
    for bid in huts or ():
        ok_paths |= {f".Buildings.$array[{blds_a[bid]}].LauncherAimDir.$items[{j}]" for j in (0, 1)}
    if staff:
        ok_paths |= {f".Buildings.$array[{blds_a[bid]}].WorkerChar" for bid in staff}
        ok_paths |= {f".Chars.$array[{v}].{k}" for v in staffing_jobs(a, staff)
                     for k in ("CurState", "WorkerBuildingId", "WorkerBuildingType")}
    bad = [d for d in tree_diff(a, b) if d[0] not in ok_paths]
    if bad:
        raise SaveError(f"unexpected changes in the parsed tree: {bad[:5]}")
    if (moved or aimed) and b["ShouldRecalculateLaunchers"] is not True:
        raise SaveError("ShouldRecalculateLaunchers not set")
    if launch is not None:
        got_l = (b["LastHarvestX"], *b["LastHarvestAim"]["$items"])
        if tuple(got_l) != tuple(launch):
            raise SaveError("launch read back differs from the plan's")
    if order is not None:
        if list(arr(b["CharWorkerOrder"])) != list(order) or sorted(order) != sorted(arr(a["CharWorkerOrder"])):
            raise SaveError("worker order read back differs from the plan's, or is not a reordering of the save's")
    if aimed and not any(tuple(x["LauncherAimDir"]["$items"]) != tuple(y["LauncherAimDir"]["$items"])
                         for x, y in zip(arr(a["Buildings"]), arr(b["Buildings"])) if x["Id"] in (huts or ())):
        raise SaveError("a hut direction change was claimed but no Gatherer's Hut's direction changed")
    if huts:
        for x, y in zip(arr(a["Buildings"]), arr(b["Buildings"])):
            if x["Id"] in huts:
                if BUILDING_TYPE[x["Type"]] != HUT_TYPE or BUILDING_TYPE[y["Type"]] != HUT_TYPE:
                    raise SaveError(f"building {x['Id']} is not a Gatherer's Hut: its LauncherAimDir may not change")
                if tuple(y["LauncherAimDir"]["$items"]) != tuple(huts[x["Id"]]):
                    raise SaveError(f"Gatherer's Hut {x['Id']}: direction read back differs from the plan's")
    if staff is not None:
        check_jobs(b)  # both sides of every job in the whole save, by the game's own load rule
        jobs = staffing_jobs(a, staff)
        by_b = {x["Id"]: x for x in arr(b["Buildings"])}
        for bid, v in staff.items():
            if by_b[bid]["WorkerChar"] != v:
                raise SaveError(f"building {bid}: worker read back differs from the plan's")
        for v, (x, y) in enumerate(zip(save_chars(a), save_chars(b))):
            bid = jobs.get(v)
            want = (x["CurState"], x["WorkerBuildingId"], x["WorkerBuildingType"]) if bid is None else (
                (CHAR_IDLE, -1, x["WorkerBuildingType"]) if bid == -1 else (CHAR_WORKING, bid, by_b[bid]["Type"]))
            if (y["CurState"], y["WorkerBuildingId"], y["WorkerBuildingType"]) != want:
                raise SaveError(f"{char_name(v)}: job read back differs from the plan's")
    got = {x["Id"]: grid_pos(x) for x in arr(b["Buildings"])}
    if got != final:
        diff = {k: (got.get(k), final.get(k)) for k in set(got) | set(final) if got.get(k) != final.get(k)}
        raise SaveError(f"decoded positions differ from the plan: {diff}")
    check_layout(b, got)


def sha1(data):
    return hashlib.sha1(data).hexdigest()


# ----------------------------------------------------------------------------------------------- selftest

def decode_json(path, tmp):
    """Run tools/decode_save.py on path, return its JSON."""
    out = os.path.join(tmp, os.path.basename(path) + ".json")
    subprocess.run([sys.executable, os.path.join(ROOT, "tools/decode_save.py"), path, "--out", out],
                   check=True, capture_output=True)
    return json.load(open(out))


POS_KEYS = {"x", "y", "w", "h", "world", "rotation", "cells"}


def decoder_diff(before, after, final):
    """Everything decode_save.py reads must be equal, except building positions, which must equal the plan."""
    problems = []
    for k in sorted(set(before) | set(after)):
        if k in ("buildings", "source", "cell_overlaps"):
            continue
        if before.get(k) != after.get(k):
            problems.append(f"{k} changed")
    if after.get("cell_overlaps"):
        problems.append(f"overlaps {after['cell_overlaps']}")
    bb = {b["id"]: b for b in before["buildings"]}
    ab = {b["id"]: b for b in after["buildings"]}
    if set(bb) != set(ab):
        problems.append("building id set changed")
    for bid in bb:
        x, y = bb[bid], ab.get(bid, {})
        for k in set(x) | set(y):
            if k not in POS_KEYS and x.get(k) != y.get(k):
                problems.append(f"building {bid}.{k} changed")
        if (y.get("x"), y.get("y"), y.get("rotation", 0)) != tuple(final[bid]):
            problems.append(f"building {bid} at {y.get('x')},{y.get('y')} r{y.get('rotation', 0)}, plan {final[bid]}")
    return problems


def git_json(rev_path):
    try:
        return json.loads(subprocess.run(["git", "-C", ROOT, "show", rev_path], check=True,
                                         capture_output=True, text=True).stdout)
    except subprocess.CalledProcessError:
        return None


def selftest(saves):
    fails = 0
    tmp = tempfile.mkdtemp(prefix="save_layout_")

    def report(ok, msg):
        nonlocal fails
        fails += not ok
        print(("PASS " if ok else "FAIL ") + msg)

    plans = []
    for f in sorted(os.listdir(os.path.join(ROOT, "data"))):
        if f.startswith("layout-moves") and f.endswith(".json"):
            plans.append((f"data/{f}", os.path.join(ROOT, "data", f)))
    pre = git_json("2af6da7:data/save.json")  # this morning's town, before the first layout was applied

    for save in saves:
        data = open(save, "rb").read()
        name = paths.rel(save, ROOT)
        print(f"== {name} ({len(data)} bytes, sha1 {sha1(data)[:12]})")
        root = parse(data)
        cur = current_layout(root)
        try:
            check_layout(root, cur)
            report(True, "save's own layout: on purchased chunks, no overlaps")
        except SaveError as e:
            report(False, f"save's own layout invalid: {e}")

        # 1. identity: the save's own layout gives the same bytes
        out, rep = build(data, cur)
        report(out == data and not rep["moved"], "own layout -> byte-identical file")

        before = decode_json(save, tmp)
        # 2. each plan, on this save as it is and on this save put back to the pre-layout positions
        bases = [("current", data, root, before)]
        if pre:
            pre_target = park_new(root, load_plan(pre)[0])
            if set(pre_target) != set(cur):  # a grown town: no free tile to park every newer building in
                print(f"note: pre-layout positions skipped ({len(set(cur) - set(pre_target))} newer buildings have no "
                      "free tiles to park in)")
                pre_target = None
        if pre and pre_target is not None:
            try:
                pre_data, rep = build(data, pre_target)
                prep = os.path.join(tmp, "pre.yankai")
                open(prep, "wb").write(pre_data)
                probs = decoder_diff(before, decode_json(prep, tmp), resolve(root, pre_target))
                report(not probs, f"pre-layout positions (2af6da7, buildings built since parked in free tiles): "
                                  f"{len(rep['moved'])} buildings moved, decoder diff clean"
                       + ("" if not probs else f": {probs[:5]}"))
                bases.append(("pre-layout", pre_data, parse(pre_data), decode_json(prep, tmp)))
            except SaveError as e:
                report(False, f"pre-layout positions refused: {e}")
        for base, bdata, broot, bdec in bases:
            bcur = current_layout(broot)
            for label, plan in plans:
                label = f"[{base}] {label}"
                target, types = load_plan(plan)
                known = {k: v for k, v in target.items() if k in bcur}
                skipped = sorted(set(target) - set(bcur))
                try:
                    out, rep = build(bdata, known, types)
                except SaveError as e:
                    # A plan made for another state of the town may not fit; the writer must refuse it cleanly.
                    # Then test it once more with the buildings it does not mention parked in free tiles.
                    report(True, f"{label}: refused ({e})")
                    known = park_new(broot, known)
                    label += " + unplanned buildings parked"
                    try:
                        out, rep = build(bdata, known, types)
                    except SaveError as e2:
                        report(True, f"{label}: refused ({e2})")
                        continue
                outp = os.path.join(tmp, "out.yankai")
                open(outp, "wb").write(out)
                final = resolve(broot, known, types)
                probs = decoder_diff(bdec, decode_json(outp, tmp), final)
                nbytes = sum(1 for a, b in zip(bdata, out) if a != b)
                report(not probs, f"{label}: {len(rep['moved'])} buildings moved, {nbytes} bytes changed, "
                                  f"decoder diff clean" + (f" (ids not in save, ignored: {skipped})" if skipped else "")
                       + ("" if not probs else f": {probs[:5]}"))
                # 3. round trip: writing the base layout back restores every byte except the launcher flag
                back, _ = build(out, bcur)
                diffs = {i for i in range(len(bdata)) if bdata[i] != back[i]}
                flag_off = broot["$off"]["ShouldRecalculateLaunchers"][0]
                report(diffs <= {flag_off}, f"{label}: writing the {base} layout back restores the file "
                                            f"(apart from ShouldRecalculateLaunchers)")

        # 4. a plan built from free space: move one building somewhere free (always exercises the writer)
        free_move = find_free_move(root, cur)
        if free_move:
            bid, pos = free_move
            out, rep = build(data, {bid: pos})
            outp = os.path.join(tmp, "out.yankai")
            open(outp, "wb").write(out)
            probs = decoder_diff(before, decode_json(outp, tmp), resolve(root, {bid: pos}))
            report(not probs and len(rep["moved"]) == 1, f"synthetic move of building {bid} to {pos}: decoder diff "
                                                          f"clean{'' if not probs else ': ' + str(probs[:5])}")

        # 5. unsafe plans are refused
        ids = sorted(cur)
        a, b2 = ids[0], ids[1]
        for label, plan in (("overlap", {a: cur[b2]}), ("off the purchased area", {a: (0, 0, 0)}),
                            ("unknown id", {99999: (1, 1, 0)}), ("bad rotation", {a: (cur[a][0], cur[a][1], 4)})):
            try:
                build(data, plan)
                report(False, f"unsafe plan ({label}) was accepted")
            except SaveError as e:
                report(True, f"unsafe plan ({label}) refused: {e}")
        try:
            build(data, {a: cur[a]}, {a: "kNotAType"})
            report(False, "type mismatch accepted")
        except SaveError as e:
            report(True, f"type mismatch refused: {e}")

        # 6. the launch fields (LastHarvestX / LastHarvestAim)
        # (report() counts each FAIL; `fails += selftest_launch(...)` would read fails before the call and drop them)
        selftest_launch(data, root, cur, before, tmp, report)
        # 7. the worker order (CharWorkerOrder)
        selftest_order(data, root, cur, before, tmp, report)
        # 8. a Gatherer's Hut's direction (Buildings[].LauncherAimDir)
        selftest_hut(data, root, cur, before, tmp, report)
        # 9. which character works each building (Buildings[].WorkerChar and the character's own side)
        selftest_staff(data, root, cur, before, tmp, report)
    print(f"{'ALL PASS' if not fails else f'{fails} FAILED'}")
    return fails == 0


def selftest_launch(data, root, cur, before, tmp, report):
    """The launch writer: identity, a new launch alone and with a move, refusals. Returns 0 (report() counts)."""
    x0, aim0 = current_launch(root)
    out, rep = build(data, {}, None, (x0, aim0))
    report(out == data, f"own launch (x {x0:.4f}, aim {aim0}) -> byte-identical file")
    lo, hi = launch_range(root)
    for x, deg in ((round((lo + hi) / 2, 3), 86.15879821695022), (lo + 0.01, 20.0), (hi - 0.01, 160.0)):
        aim = (math.cos(math.radians(deg)), math.sin(math.radians(deg)))
        out, rep = build(data, {}, None, (x, aim))
        r = parse(out)
        gx, gaim = current_launch(r)
        diff = [i for i in range(len(data)) if data[i] != out[i]]
        ok = (len(out) == len(data) and gx == f32(x) and gaim == (f32(aim[0]), f32(aim[1]))
              and len(diff) <= 12 and current_layout(r) == cur and not rep["moved"])
        outp = os.path.join(tmp, "launch.yankai")
        open(outp, "wb").write(out)
        probs = decoder_diff(before, decode_json(outp, tmp), cur)
        report(ok and not probs, f"launch x {x:.3f}, {deg:.2f} degrees: read back x {gx:.4f} aim "
                                 f"({gaim[0]:.6f}, {gaim[1]:.6f}); {len(diff)} bytes changed; positions and "
                                 f"decoder output unchanged" + ("" if not probs else f": {probs[:5]}"))
        back, _ = build(out, {}, None, (x0, aim0))
        report(back == data, f"launch x {x:.3f}, {deg:.2f}: writing the save's launch back restores every byte")
    free_move = find_free_move(root, cur)
    if free_move:
        bid, pos = free_move
        aim = (math.cos(math.radians(100.0)), math.sin(math.radians(100.0)))
        out, rep = build(data, {bid: pos}, None, ((lo + hi) / 2, aim))
        r = parse(out)
        report(current_layout(r)[bid] == pos and r["ShouldRecalculateLaunchers"] is True
               and rep["launch"]["to"]["x_world"] == f32((lo + hi) / 2),
               f"move of building {bid} plus a launch in one write: both read back")
    for label, launch in (("angle below 20", ((lo + hi) / 2, (0.99, 0.1411))),
                          ("angle above 160", ((lo + hi) / 2, (-0.99, 0.1411))),
                          ("aim pointing down", ((lo + hi) / 2, (0.0, -1.0))),
                          ("aim not a unit vector", ((lo + hi) / 2, (0.5, 0.5))),
                          ("x left of the bottom row", (lo - 0.5, (0.0, 1.0))),
                          ("x right of the bottom row", (hi + 0.5, (0.0, 1.0))),
                          ("x not finite", (float("nan"), (0.0, 1.0)))):
        try:
            build(data, {}, None, launch)
            report(False, f"unsafe launch ({label}) was accepted")
        except SaveError as e:
            report(True, f"unsafe launch ({label}) refused: {e}")
    for label, plan in (("no launch_exact", {"final": []}), ("launch_exact without aim", {"launch_exact": {"x_world": 1}})):
        try:
            load_launch(plan)
            report(False, f"plan with {label} accepted for --launch")
        except SaveError as e:
            report(True, f"plan with {label} refused for --launch: {e}")
    return 0


def selftest_order(data, root, cur, before, tmp, report):
    """The worker-order writer: identity, a full reversal, a plan naming only the first workers, together with a
    launch and a move, refusals. Returns 0 (report() counts)."""
    from enums import CHAR_TYPE
    names = [CHAR_TYPE[c] for c in arr(root["CharWorkerOrder"])]
    out, rep = build(data, {}, None, None, names)
    report(out == data and not rep["order"]["changed"], f"own worker order ({len(names)} workers) -> byte-identical file")
    for label, want, full in (("reversed", names[::-1], names[::-1]),
                              ("first two swapped, the rest named by nobody", [names[1], names[0]],
                               [names[1], names[0]] + names[2:]),
                              ("the last worker first", [names[-1]], [names[-1]] + names[:-1])):
        out, rep = build(data, {}, None, None, want)
        r = parse(out)
        got = [CHAR_TYPE[c] for c in arr(r["CharWorkerOrder"])]
        diff = [i for i in range(len(data)) if data[i] != out[i]]
        outp = os.path.join(tmp, "order.yankai")
        open(outp, "wb").write(out)
        after = decode_json(outp, tmp)
        probs = decoder_diff({**before, "char_worker_order": None}, {**after, "char_worker_order": None}, cur)
        ok = (len(out) == len(data) and got == full and after["char_worker_order"] == full
              and len(diff) <= 8 * len(names) and current_layout(r) == cur and not rep["moved"]
              and current_launch(r) == current_launch(root) and rep["order"]["to"] == full)
        report(ok and not probs, f"worker order {label}: read back {got[:3]}...; {len(diff)} bytes changed; "
                                 "positions, launch and the rest of the decoder output unchanged"
                                 + ("" if not probs else f": {probs[:5]}"))
        back, _ = build(out, {}, None, None, names)
        report(back == data, f"worker order {label}: writing the save's order back restores every byte")
    lo, hi = launch_range(root)
    aim = (math.cos(math.radians(100.0)), math.sin(math.radians(100.0)))
    fm = find_free_move(root, cur)
    tgt = {fm[0]: fm[1]} if fm else {}
    out, rep = build(data, tgt, None, ((lo + hi) / 2, aim), names[::-1])
    r = parse(out)
    report([CHAR_TYPE[c] for c in arr(r["CharWorkerOrder"])] == names[::-1] and rep["launch"] is not None
           and all(current_layout(r)[k] == v for k, v in tgt.items()),
           "worker order, launch and a move in one write: all three read back")
    # the authorized-field byte check: worker-order bytes count only when the write was asked to write the order
    slots = [(q, 8) for q, _ in root["CharWorkerOrder"]["$eoff"]]
    out, _ = build(data, {}, None, None, names[::-1])
    for label, args in (("order not asked for", (None, None)), ("a launch asked for, not the order",
                                                                ((*current_launch(root)[:1], *current_launch(root)[1]),
                                                                 None))):
        try:
            verify(data, out, cur, slots, False, *args)
            report(False, f"worker-order bytes with {label}: accepted")
        except SaveError as e:
            report("authorized fields" in str(e), f"worker-order bytes with {label}: refused by the byte check: {e}")
    try:  # the readback of each slot: the bytes must hold the order asked for, slot by slot
        verify(data, out, cur, slots, False, None, names[::-1][1:] + names[::-1][:1])
        report(False, "worker-order bytes that hold another order: accepted")
    except SaveError as e:
        report(True, f"worker-order bytes that hold another order: refused: {e}")
    agents = open(os.path.join(ROOT, "AGENTS.md")).read()
    unlisted = [f for f in AUTHORIZED_FIELDS if f"`{f}`" not in agents]
    report(not unlisted, f"every field the writer may change is in AGENTS.md's approved list ({sorted(AUTHORIZED_FIELDS)})"
           + (f"; missing: {unlisted}" if unlisted else ""))
    absent = next((c for c in CHAR_TYPE if c not in names and c != "kDefault"), None)
    for label, want in (("a character not in the save's worker list", [absent]),
                        ("an unknown character type", ["kNotACharacter"]),
                        ("a worker named twice", [names[0], names[0]]),
                        ("not a list", names[0])):
        try:
            build(data, {}, None, None, want)
            report(False, f"unsafe worker order ({label}) was accepted")
        except SaveError as e:
            report(True, f"unsafe worker order ({label}) refused: {e}")
    return 0


def with_hut(data, root):
    """(bytes, hut id, other id): the save with one 2x2 building turned into a Gatherer's Hut (its Type entry patched in
    memory, a test copy only), for saves that hold no hut yet. A save that has a hut is returned as it is."""
    bs = buildings(root)
    hut = next((b for b in bs if BUILDING_TYPE[b["Type"]] == HUT_TYPE), None)
    other = next(b for b in bs if BUILDING_TYPE[b["Type"]] != HUT_TYPE)
    if hut:
        return data, hut["Id"], other["Id"]
    for hut in bs:  # the first same-sized building whose swap leaves a valid layout
        if hut is other or tuple(B[BUILDING_TYPE[hut["Type"]]]["tile_size"]) != tuple(B[HUT_TYPE]["tile_size"]):
            continue
        p, entry = hut["$off"]["Type"]
        out = bytearray(data)
        struct.pack_into("<Q" if SCALAR_SIZE[entry] == 8 else "<I", out, p, BUILDING_TYPE.index(HUT_TYPE))
        r = parse(bytes(out))
        try:
            check_layout(r, current_layout(r))
        except SaveError:
            continue
        return bytes(out), hut["Id"], other["Id"]
    raise SaveError("no building in the save can stand in for a Gatherer's Hut in the test copy")


def selftest_hut(data, root, cur, before, tmp, report):
    """The hut-direction writer: a plan's hut_aim writes exactly the hut's LauncherAimDir bytes (and the launcher
    flag), the save's own direction is byte-identical, refusals (not a hut, out of range, unknown id, stray bytes).
    Returns 0 (report() counts)."""
    from fdlibm import cos, radians, sin
    hdata, hid, oid = with_hut(data, root)
    fp = parse(hdata)["$off"]["ShouldRecalculateLaunchers"][0]
    hdata = hdata[:fp] + b"\x00" + hdata[fp + 1:]  # flag cleared, so the test sees whether a write sets it
    hroot = parse(hdata)
    hb = next(b for b in buildings(hroot) if b["Id"] == hid)
    aim_bytes = {q + k for q, _ in hb["LauncherAimDir"]["$ioff"].values() for k in range(4)}
    flag = hroot["$off"]["ShouldRecalculateLaunchers"][0]
    synth = hdata != data
    if synth:
        hp = os.path.join(tmp, "hut-base.yankai")
        open(hp, "wb").write(hdata)
        hbefore = decode_json(hp, tmp)
    else:
        hbefore = before
    print(f"   (hut test on building {hid}{', turned into a Gatherer' + chr(39) + 's Hut in a test copy' if synth else ''})")
    out, rep = build(hdata, {}, hut_aim={})
    report(out == hdata and rep["hut_aim"] == [], "empty hut_aim -> byte-identical file")
    # the save's own direction, set in game (also outside 20-160): byte-identical, launcher flag left clear
    for own in (64.0, 12.0):
        a = radians(own)
        odata = bytearray(hdata)
        for i, v in ((0, cos(a)), (1, sin(a))):
            struct.pack_into("<f", odata, hb["LauncherAimDir"]["$ioff"][i][0], v)
        odata = bytes(odata)
        from fdlibm import atan2, degrees
        ov = [struct.unpack_from("<f", odata, hb["LauncherAimDir"]["$ioff"][i][0])[0] for i in (0, 1)]
        out, rep = build(odata, {}, hut_aim={hid: degrees(atan2(ov[1], ov[0]))})
        report(out == odata and not rep["hut_aim"][0]["changed"] and parse(out)["ShouldRecalculateLaunchers"] is False,
               f"hut {hid}'s own direction ({own} degrees, as the game stored it) -> byte-identical file, launcher "
               "flag left clear")
    for deg in (90.0, 20.0, 160.0, 47.3):
        plan = {"final": [{"id": hid, "pos": list(cur[hid])}], "hut_aim": {str(hid): deg}}
        aims, planned = load_hut_aim(plan)
        out, rep = build(hdata, load_plan(plan)[0], None, None, None, aims, planned)
        changed = {i for i in range(len(hdata)) if hdata[i] != out[i]}
        r = parse(out)
        got = tuple(next(b for b in buildings(r) if b["Id"] == hid)["LauncherAimDir"]["$items"])
        want = (f32(cos(radians(deg))), f32(sin(radians(deg))))
        others = all(tuple(x["LauncherAimDir"]["$items"]) == tuple(y["LauncherAimDir"]["$items"])
                     for x, y in zip(buildings(hroot), buildings(r)) if x["Id"] != hid)
        flag_ok = r["ShouldRecalculateLaunchers"] is True
        report(changed <= aim_bytes | {flag} and changed & aim_bytes and flag in changed and got == want and others
               and flag_ok
               and current_layout(r) == cur and not rep["moved"],
               f"hut {hid} aimed at {deg} degrees: {len(changed)} bytes changed, all in its LauncherAimDir "
               f"(+ ShouldRecalculateLaunchers); read back ({got[0]:.6f}, {got[1]:.6f}); other buildings unchanged")
        outp = os.path.join(tmp, "hut.yankai")
        open(outp, "wb").write(out)
        after = decode_json(outp, tmp)
        probs = [p for p in decoder_diff(hbefore, after, cur) if p != f"building {hid}.launcher_aim changed"]
        dec = next(x for x in after["buildings"] if x["id"] == hid)["launcher_aim"]
        dec = dec.get("$items") if isinstance(dec, dict) else dec
        report(not probs and tuple(dec) == want, f"hut {hid} at {deg}: decoder output unchanged apart from its "
                                                 f"direction ({dec})" + ("" if not probs else f": {probs[:5]}"))
        back, rep2 = build(out, {}, hut_aim={hid: deg})
        report(back == out and not rep2["hut_aim"][0]["changed"],
               f"hut {hid} at {deg}: writing the same direction again is byte-identical")
    out, rep = build(hdata, {}, hut_aim={hid: 90.0, 99999: 80.0}, planned={99999})
    report([h["id"] for h in rep["hut_aim"]] == [hid], "a planned hut (not in the save yet) is skipped")
    try:
        fset = hdata[:fp] + b"\x01" + hdata[fp + 1:]  # flag already set, so only the direction check can refuse
        verify(fset, fset, cur, [], False, None, None, {hid: tuple(hb["LauncherAimDir"]["$items"])}, True)
        report(False, "a claimed hut direction change with no direction changed: accepted")
    except SaveError as e:
        report(True, f"a claimed hut direction change with no direction changed: refused: {e}")
    for label, aims in (("a building that is not a Gatherer's Hut", {oid: 90.0}),
                        ("an angle below 20", {hid: 10.0}), ("an angle above 160", {hid: 170.0}),
                        ("an angle that is not finite", {hid: float("nan")}),
                        ("a building not in the save", {99999: 90.0})):
        try:
            build(hdata, {}, hut_aim=aims)
            report(False, f"unsafe hut aim ({label}) was accepted")
        except SaveError as e:
            report(True, f"unsafe hut aim ({label}) refused: {e}")
    # stray bytes: a non-hut's LauncherAimDir changed in the output, presented to verify() as an asked-for hut aim
    ob = next(b for b in buildings(hroot) if b["Id"] == oid)
    bad = bytearray(hdata)
    slots = []
    for i, v in ((0, 0.0), (1, 1.0)):
        q, _ = ob["LauncherAimDir"]["$ioff"][i]
        struct.pack_into("<f", bad, q, v)
        slots.append((q, 4))
    try:
        verify(hdata, bytes(bad), cur, slots, False, None, None, {oid: (0.0, 1.0)}, True)
        report(False, "a non-hut's LauncherAimDir change: accepted")
    except SaveError as e:
        report(True, f"a non-hut's LauncherAimDir change: refused: {e}")
    hq = [(q, 4) for q, _ in hb["LauncherAimDir"]["$ioff"].values()]
    hbad = bytearray(hdata)
    for q, _ in hq:
        struct.pack_into("<f", hbad, q, 0.5)
    try:
        verify(hdata, bytes(hbad), cur, hq, False)
        report(False, "a hut's LauncherAimDir change without --hut-aim: accepted")
    except SaveError as e:
        report(True, f"a hut's LauncherAimDir change without --hut-aim: refused: {e}")
    for label, plan in (("no hut_aim", {"final": []}), ("a hut_aim entry that is not a number", {"hut_aim": {"3": "x"}}),
                        ("a building named twice", {"hut_aim": {"3": 90, "03": 80}}),
                        ("a number too large for a float", {"hut_aim": {"3": 10 ** 400}}),
                        ("a planned entry without an id", {"hut_aim": {}, "final": [{"planned": True}]})):
        try:
            load_hut_aim(plan)
            report(False, f"plan with {label} accepted for --hut-aim")
        except SaveError as e:
            report(True, f"plan with {label} refused for --hut-aim: {e}")
    return 0


def selftest_staff(data, root, cur, before, tmp, report):
    """The staffing writer: identity, a swap, an idle character in for a worker, a building emptied, each read back by
    decode_save.py and written back; with the order and a launch in one write; refusals. Returns 0 (report() counts)."""
    from enums import BUILDING_STATE, CHAR_TYPE
    chars, order = save_chars(root), list(arr(root["CharWorkerOrder"]))
    own = {b["Id"]: char_name(b["WorkerChar"]) if b["WorkerChar"] != -1 else None for b in buildings(root)
           if "IsWorkstation" in ((B[BUILDING_TYPE[b["Type"]]].get("native") or {}).get("flags") or [])
           and b["CurState"] != BUILDING_STATE.index("kScaffold")}
    busy = [bid for bid, c in own.items() if c]
    idle = [char_name(v) for v in order if chars[v]["CurState"] == CHAR_IDLE and chars[v]["IsUnlocked"]
            and char_name(v) != NEVER_WORKS]
    if len(busy) < 2 or not idle:
        print("   (staffing test skipped: the save has fewer than two worked buildings, or no idle character)")
        return 0
    b1, b2 = busy[:2]
    c1, c2 = own[b1], own[b2]
    out, rep = build(data, {}, staff=own)
    report(out == data and rep["staff"] == [], f"own staffing ({len(busy)} worked buildings) -> byte-identical file")
    out, rep = build(data, {}, staff={})
    report(out == data and rep["staff"] == [], "empty staffing -> byte-identical file")
    report(load_staffing({"final": []})[0] is None and load_staffing({"staffing": {}})[0] is None,
           "a plan without staffing, or with an empty one, asks for nothing")
    cases = (("two workers swapped", {b1: c2, b2: c1}),
             ("an idle character in for a worker (who goes idle)", {b1: idle[0]}),
             ("a building emptied", {b1: None}),
             ("a worker moved, an idle one in its place", {b1: c2, b2: idle[0]}))
    for label, want in cases:
        plan = {"staffing": {str(k): v for k, v in want.items()}}
        out, rep = build(data, load_plan(plan)[0], staff=load_staffing(plan)[0])
        diff = {i for i in range(len(data)) if data[i] != out[i]}
        auth = authorized_bytes(root, False, False, False, (), check_staffing(root, want))
        mine = set().union(*(v for f, v in auth.items() if "Worker" in f or f == "Chars[].CurState"))
        outp = os.path.join(tmp, "staff.yankai")
        open(outp, "wb").write(out)
        after = decode_json(outp, tmp)
        probs = [p for p in decoder_diff({**before, "chars": None}, {**after, "chars": None}, cur)
                 if p not in {f"building {bid}.worker_char changed" for bid in want}]
        dec = {b["id"]: b.get("worker_char") for b in after["buildings"]}
        wchars = {c["worker_building_id"]: c for c in after["chars"] if c["state"] == "kWorking"}
        agree = {bid: c for bid, c in dec.items() if c} == {bid: c["type"] for bid, c in wchars.items()} and all(
            c["worker_building_type"] == next(b["type"] for b in after["buildings"] if b["id"] == bid)
            for bid, c in wchars.items())
        changed = {c for pair in ((x["from"], x["to"]) for x in rep["staff"]) for c in pair if c}
        rest = all(x == y for x, y in zip(before["chars"], after["chars"]) if x["type"] not in changed)
        report(not probs and agree and rest and diff and diff <= mine and len(out) == len(data)
               and all(dec[bid] == c for bid, c in want.items()) and current_launch(parse(out)) == current_launch(root)
               and [x["id"] for x in rep["staff"]] == [b["Id"] for b in buildings(root) if b["Id"] in want],
               f"staffing, {label}: {len(diff)} bytes changed, all in the named jobs; decode_save.py's buildings and "
               "characters agree; the rest unchanged" + ("" if not probs else f": {probs[:5]}"))
        back, _ = build(out, {}, staff={bid: own[bid] for bid in want})
        left = {i for i in range(len(data)) if data[i] != back[i]}
        was = {p + k for v, c in enumerate(chars) if c["CurState"] != CHAR_WORKING
               for p in [c["$off"]["WorkerBuildingType"][0]] for k in range(8)}
        report(left <= was, f"staffing, {label}: writing the save's own staffing back restores every byte"
               + (f" except the WorkerBuildingType ({len(left)} byte) of a character that is idle again, left as the "
                  "game leaves it" if left else ""))
    # with the order and a launch in one write
    names = [char_name(v) for v in order]
    lo, hi = launch_range(root)
    out, rep = build(data, {}, None, ((lo + hi) / 2, (0.0, 1.0)), names[::-1], staff={b1: c2, b2: c1})
    r = parse(out)
    rb = {b["Id"]: b["WorkerChar"] for b in buildings(r)}
    report([char_name(v) for v in arr(r["CharWorkerOrder"])] == names[::-1] and current_launch(r)[0] == f32((lo + hi) / 2)
           and (rb[b1], rb[b2]) == (CHAR_TYPE.index(c2), CHAR_TYPE.index(c1)),
           "staffing, worker order and launch in one write: all three read back")
    out, rep = build(data, {}, planned={99999}, staff={99999: idle[0], 99998: None})
    report(out == data and rep["staff_skipped"] == [99998, 99999], "a planned building (not in the save yet) is skipped")
    # refusals
    plain = next(b["Id"] for b in buildings(root)
                 if "IsWorkstation" not in ((B[BUILDING_TYPE[b["Type"]]].get("native") or {}).get("flags") or []))

    def patched(*changes):
        d = bytearray(data)
        for node, key, val in changes:
            p, e = node["$off"][key]
            struct.pack_into({4: "<i", 8: "<Q", 1: "<?"}[SCALAR_SIZE[e]], d, p, val)
        return bytes(d)
    bnode = {b["Id"]: b for b in buildings(root)}
    cnode = {char_name(v): c for v, c in enumerate(chars)}
    refuse = [("an unknown character", data, {b1: "kNotACharacter"}, "unknown"),
              ("the character that never works", data, {b1: NEVER_WORKS}, "never work"),
              ("a locked character", patched((cnode[idle[0]], "IsUnlocked", False)), {b1: idle[0]}, "not unlocked"),
              ("a character on the moon", patched((cnode[idle[0]], "CurState", CHAR_MOON)), {b1: idle[0]}, "moon"),
              ("a character in two buildings", data, {b1: idle[0], b2: idle[0]}, "two buildings"),
              ("a building nobody can work", data, {plain: idle[0]}, "nobody can work"),
              ("a scaffold", patched((bnode[b1], "WorkerChar", -1), (bnode[b1], "CurState", 1),
                                     (cnode[c1], "CurState", CHAR_IDLE), (cnode[c1], "WorkerBuildingId", -1)),
               {b1: idle[0]}, "scaffold"),
              ("a building not in the save", data, {99999: idle[0]}, "not in the save"),
              ("an unnamed building's worker moved", data, {b1: c2}, "does not name"),
              ("a building whose worker's record says idle", patched((cnode[c1], "CurState", CHAR_IDLE)), {b2: None},
               "own record"),
              ("a worker whose building has nobody", patched((bnode[b1], "WorkerChar", -1)), {b2: None}, "own record")]
    q, _ = root["CharWorkerOrder"]["$eoff"][order.index(CHAR_TYPE.index(idle[0]))]
    nolist = bytearray(data)
    struct.pack_into("<Q", nolist, q, CHAR_TYPE.index(NEVER_WORKS))
    refuse.append(("a character not in the worker list", bytes(nolist), {b1: idle[0]}, "worker list"))
    for label, d, want, word in refuse:
        try:
            build(d, {}, staff=want)
            report(False, f"unsafe staffing ({label}) was accepted")
        except SaveError as e:
            report(word in str(e), f"unsafe staffing ({label}) refused: {e}")
    for label, st in (("not a map", [1]), ("a building id that is no number", {"x": None}),
                      ("a building named twice", {"3": None, "03": None}), ("a worker that is no name", {"3": 4})):
        try:
            load_staffing({"staffing": st})
            report(False, f"plan staffing ({label}) was accepted")
        except SaveError as e:
            report(True, f"plan staffing ({label}) refused: {e}")
    # the byte check: the same bytes are refused when the write was not asked to staff, or for other buildings
    out, _ = build(data, {}, staff={b1: idle[0]})
    slots = [(i, 1) for i in range(len(data)) if data[i] != out[i]]
    for label, st in (("not asked for", None), ("asked for another building", {b2: CHAR_TYPE.index(c2)})):
        try:
            verify(data, out, cur, slots, False, staff=st)
            report(False, f"staffing bytes, {label}: accepted")
        except SaveError as e:
            report("authorized fields" in str(e), f"staffing bytes, {label}: refused by the byte check: {e}")
    half = patched((bnode[b1], "WorkerChar", CHAR_TYPE.index(idle[0])))  # one side only
    try:
        verify(data, half, cur, slots, False, staff={b1: CHAR_TYPE.index(idle[0])})
        report(False, "a job written on one side only: accepted")
    except SaveError as e:
        report("own record" in str(e), f"a job written on one side only: refused: {e}")
    return 0


def park_new(root, target):
    """target + a free spot (same rotation) for every building the save has and target lacks."""
    owned = purchased_tiles(root)
    by_id = {b["Id"]: BUILDING_TYPE[b["Type"]] for b in buildings(root)}
    cur = current_layout(root)
    out = {k: v for k, v in target.items() if k in by_id}
    taken = {c for bid, pos in out.items() for c in cells_of(by_id[bid], *pos)}
    for bid in sorted(set(by_id) - set(out)):
        t, rot = by_id[bid], cur[bid][2]
        for x, y in sorted(((x, y) for x in range(GRID_W) for y in range(GRID_H)), key=lambda p: (-p[1], p[0])):
            cells = cells_of(t, x, y, rot)
            if all(c in owned and c not in taken for c in cells):
                out[bid] = (x, y, rot)
                taken.update(cells)
                break
    return out


def find_free_move(root, cur):
    owned = purchased_tiles(root)
    by_id = {b["Id"]: BUILDING_TYPE[b["Type"]] for b in buildings(root)}
    taken = {c for bid, (x, y, r) in cur.items() for c in cells_of(by_id[bid], x, y, r)}
    for bid in sorted(cur, key=lambda i: len(cells_of(by_id[i], *cur[i]))):
        t = by_id[bid]
        mine = set(cells_of(t, *cur[bid]))
        for rot in (1, 0):
            for x in range(GRID_W):
                for y in range(GRID_H):
                    cells = cells_of(t, x, y, rot)
                    if (x, y, rot) != cur[bid] and all(c in owned and (c not in taken or c in mine) for c in cells):
                        return bid, (x, y, rot)
    return None


# ----------------------------------------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--save", required=True)
    w.add_argument("--plan", required=True)
    w.add_argument("--out", required=True)
    w.add_argument("--launch", action="store_true", help="also write the plan's launch_exact (LastHarvestX / Aim)")
    w.add_argument("--order", action="store_true", help="also write the plan's launch_exact.order (CharWorkerOrder)")
    w.add_argument("--hut-aim", action="store_true",
                   help="also write the plan's hut_aim into each Gatherer's Hut's LauncherAimDir")
    w.add_argument("--staff", action="store_true",
                   help="also write the plan's staffing (which character works each building), if it has one")
    c = sub.add_parser("check")
    c.add_argument("--save", required=True)
    c.add_argument("--plan", required=True)
    c.add_argument("--launch", action="store_true", help="also check the plan's launch_exact")
    c.add_argument("--order", action="store_true", help="also check the plan's worker order")
    c.add_argument("--hut-aim", action="store_true", help="also check the plan's Gatherer's Hut directions")
    c.add_argument("--staff", action="store_true", help="also check the plan's staffing, if it has one")
    s = sub.add_parser("selftest")
    s.add_argument("--save", action="append", default=[])
    args = ap.parse_args()

    if args.cmd == "selftest":
        saves = args.save or [p for p in [os.path.join(ROOT, "data/raw/save/meta1.yankai"),
                                          os.path.join(ROOT, "data/raw/save/meta1_backup.yankai")]
                              if os.path.exists(p)]
        sys.exit(0 if selftest(saves) else 1)

    data = open(args.save, "rb").read()
    try:
        target, types = load_plan(args.plan)
        launch = load_launch(args.plan) if args.launch else None
        order = load_order(args.plan) if args.order else None
        if args.order and order is None:
            raise SaveError("plan has no launch_exact.order to write")
        hut_aim, planned = load_hut_aim(args.plan) if args.hut_aim else (None, ())
        staff, splanned = load_staffing(args.plan) if args.staff else (None, ())
        out, rep = build(data, target, types, launch, order, hut_aim, set(planned) | set(splanned), staff)
    except SaveError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(2)
    for bid, t, a, b in rep["moved"]:
        print(f"  {bid:>3} {t:<22} {a} -> {b}")
    if rep["launch"]:
        a, b = rep["launch"]["from"], rep["launch"]["to"]
        print(f"  launch: x {a['x_world']:.4f} -> {b['x_world']:.4f} world, angle {a['angle_deg']:.3f} -> "
              f"{b['angle_deg']:.3f} degrees, aim ({a['aim'][0]:.6f}, {a['aim'][1]:.6f}) -> "
              f"({b['aim'][0]:.6f}, {b['aim'][1]:.6f})")
    if rep["order"]:
        print(f"  worker order: {rep['order']['from']} -> {rep['order']['to']}")
    for h in rep["hut_aim"] or []:
        fd = "none" if h["from_deg"] is None else f"{h['from_deg']:.3f}"
        print(f"  Gatherer's Hut {h['id']}: direction {fd} -> {h['to_deg']:.3f} degrees, LauncherAimDir "
              f"({h['from'][0]:.6f}, {h['from'][1]:.6f}) -> ({h['to'][0]:.6f}, {h['to'][1]:.6f})"
              + ("" if h["changed"] else " (unchanged)"))
    if args.hut_aim and not rep["hut_aim"]:
        print("  no Gatherer's Hut in the save to aim (planned huts are skipped)")
    for c in rep["staff"] or []:
        print(f"  worker: {staffing_text([c])}")
    if rep["staff_skipped"]:
        print(f"  staffing of buildings not in the save yet, skipped: {rep['staff_skipped']}")
    if args.staff and not rep["staff"]:
        print("  no worker changes" + (" (the plan names no staffing)" if staff is None else ""))
    changed = "X/Y/Rotation" + (" + ShouldRecalculateLaunchers" if rep["moved"] else "") + \
              (" + LastHarvestX/LastHarvestAim" if rep["launch"] else "") + (" + CharWorkerOrder" if rep["order"] else "") + \
              (" + Gatherer's Hut LauncherAimDir" if any(h["changed"] for h in rep["hut_aim"] or []) else "") + \
              (" + WorkerChar and those characters' jobs" if rep["staff"] else "")
    flag = " + ShouldRecalculateLaunchers" if not rep["moved"] and any(h["changed"] for h in rep["hut_aim"] or []) else ""
    print(f"{len(rep['moved'])} of {rep['n_buildings']} buildings move; verified (only {changed}{flag} change)")
    if args.cmd == "write":
        if os.path.abspath(args.out) == os.path.abspath(args.save):
            print("REFUSED: --out must differ from --save", file=sys.stderr)
            sys.exit(2)
        open(args.out, "wb").write(out)
        print(f"wrote {args.out} sha1 {sha1(out)}")


if __name__ == "__main__":
    main()
