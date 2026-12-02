#!/usr/bin/env python3
"""Write a town layout straight into a BALL x PIT save (meta1.yankai), by patching values in place.

Usage:
    python3 tools/save_layout.py write --save IN.yankai --plan PLAN.json --out OUT.yankai
    python3 tools/save_layout.py check --save IN.yankai --plan PLAN.json     # validate + list changes, write nothing
    python3 tools/save_layout.py selftest [--save PATH ...]                 # proof of safety (see selftest())

PLAN.json is a tools/layout.py output (data/layout-moves*.json) or a planner plan file: its "final" list gives
{"id", "pos": [x, y, rot]} per building (bottom-left tile, Rotation 0..3 clockwise, as tools/decode_save.py
reports them). Entries with "planned": true (buildings not built yet) are skipped. A plan with only "moves" is
read as the last "to" of each building. Buildings the plan does not mention keep their position.

What changes in the file (read from the game's code, see notes/save-writing.md):
  Buildings[i].X, .Y (float32 world centre) and .Rotation (int32) for every building whose position changes,
  and MetaSaveData.ShouldRecalculateLaunchers = true when anything moved, exactly as the game's own Rearrange
  mode does (BaseGridMgr.ClickRearrange). Nothing else: the per-chunk cell index (BaseChunkInst.Buildings) is
  not serialised and is rebuilt from X/Y/Rotation at load (BuildingMgr.OnSaveLoaded -> RegisterBuildingToChunk).
All three are fixed-size Odin entries, so the file keeps its size and no node is re-serialised.

Every write is verified before the file is accepted: the output is re-parsed, decoded, and compared with the
input (only the patched value bytes may differ; the parsed trees may differ only in those fields; the decoded
positions must equal the plan; no overlapping cells; every cell on a purchased chunk).
"""
import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
import odin  # noqa: E402
from decode_save import footprint_cells  # noqa: E402
from enums import BUILDING_TYPE  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TILE = 1.125
CHUNK_W, CHUNK_H, CHUNKS = 8, 6, 5
GRID_W, GRID_H = CHUNK_W * CHUNKS, CHUNK_H * CHUNKS
B = json.load(open(os.path.join(ROOT, "data/buildings.json")))

SCALAR_SIZE = {15: 1, 17: 1, 19: 2, 21: 2, 23: 4, 25: 4, 27: 8, 29: 8, 31: 4, 33: 8, 43: 1}  # named entry -> bytes


class SaveError(Exception):
    pass


# ----------------------------------------------------------------------------------------------- parsing

class OffsetReader(odin.OdinReader):
    """odin.OdinReader that also records, per node, the file offset of each named fixed-size value."""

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
            if isinstance(val, tuple) and val and val[0] == "$prim":
                node["$array"] = self.decode_prim(node.get("$type"), val)
            elif t == 6:
                node["$array"] = val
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
    else:
        raise SaveError("plan has neither 'final' nor 'moves'")
    return target, types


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

def build(data, target, types=None):
    """Return (new_bytes, report). Raises SaveError when the plan is unsafe or the result fails verification."""
    root = parse(data)
    final = resolve(root, target, types)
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
    if moved:
        p, entry = root["$off"]["ShouldRecalculateLaunchers"]
        if entry != 43:
            raise SaveError("ShouldRecalculateLaunchers is not a boolean entry")
        out[p] = 1
        patched.append((p, 1))
    out = bytes(out)
    verify(data, out, final, patched, bool(moved))
    return out, {"moved": moved, "n_buildings": len(final)}


def strip(node):
    """Parsed tree without the offset bookkeeping."""
    if isinstance(node, dict):
        return {k: strip(v) for k, v in node.items() if k != "$off"}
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


def verify(old, new, final, patched, moved):
    """Independent re-read of the output with the plain odin reader."""
    if len(old) != len(new):
        raise SaveError("size changed")
    allowed = set()
    for p, n in patched:
        allowed.update(range(p, p + n))
    stray = [i for i in range(len(old)) if old[i] != new[i] and i not in allowed]
    if stray:
        raise SaveError(f"{len(stray)} bytes changed outside the patched values, first at {stray[0]}")
    try:
        a, b = odin.OdinReader(old).read_root(), odin.OdinReader(new).read_root()
    except Exception as e:  # a file the game cannot read would make it fall back to the backup
        raise SaveError(f"output does not parse: {e}")
    blds_a = {x["Id"]: i for i, x in enumerate(arr(a["Buildings"]))}
    ok_paths = {".ShouldRecalculateLaunchers"} if moved else set()
    for bid, i in blds_a.items():
        for k in ("X", "Y", "Rotation"):
            ok_paths.add(f".Buildings.$array[{i}].{k}")
    bad = [d for d in tree_diff(a, b) if d[0] not in ok_paths]
    if bad:
        raise SaveError(f"unexpected changes in the parsed tree: {bad[:5]}")
    if moved and b["ShouldRecalculateLaunchers"] is not True:
        raise SaveError("ShouldRecalculateLaunchers not set")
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
        name = os.path.relpath(save, ROOT)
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
    print(f"{'ALL PASS' if not fails else f'{fails} FAILED'}")
    return fails == 0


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
    c = sub.add_parser("check")
    c.add_argument("--save", required=True)
    c.add_argument("--plan", required=True)
    s = sub.add_parser("selftest")
    s.add_argument("--save", action="append", default=[])
    args = ap.parse_args()

    if args.cmd == "selftest":
        saves = args.save or [p for p in [os.path.join(ROOT, "data/raw/save/meta1.yankai"),
                                          os.path.join(ROOT, "data/raw/save/meta1_backup.yankai")]
                              if os.path.exists(p)]
        sys.exit(0 if selftest(saves) else 1)

    data = open(args.save, "rb").read()
    target, types = load_plan(args.plan)
    try:
        out, rep = build(data, target, types)
    except SaveError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(2)
    for bid, t, a, b in rep["moved"]:
        print(f"  {bid:>3} {t:<22} {a} -> {b}")
    print(f"{len(rep['moved'])} of {rep['n_buildings']} buildings move; verified "
          f"(only X/Y/Rotation{' + ShouldRecalculateLaunchers' if rep['moved'] else ''} change)")
    if args.cmd == "write":
        if os.path.abspath(args.out) == os.path.abspath(args.save):
            print("REFUSED: --out must differ from --save", file=sys.stderr)
            sys.exit(2)
        open(args.out, "wb").write(out)
        print(f"wrote {args.out} sha1 {sha1(out)}")


if __name__ == "__main__":
    main()
