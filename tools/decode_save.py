#!/usr/bin/env python3
"""Decode a BALL x PIT save (meta1.yankai, Sirenix Odin binary) into named JSON + a town map.

Usage: python3 tools/decode_save.py [save=data/raw/save/meta1.yankai] [--out data/save.json]
Writes data/save.json, data/town-map.txt and (if Pillow is available) data/town-map.png.
Uses data/buildings.json / characters.json (from tools/extract_gamedata.py) for names and footprints.

Grid: the base is 5x5 chunks of 8x6 tiles (40 x 30 tiles), tile = 1.125 world units.
A building's bottom-left tile = (X/1.125 - w/2 + 0.5, Y/1.125 - h/2 + 0.5), with (w, h) = TileSize,
swapped when Rotation is odd. Chunk (cx, cy) covers tiles x in [8cx, 8cx+8), y in [6cy, 6cy+6).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import odin  # noqa: E402
from enums import (BUILDING_TYPE, CHAR_TYPE, LEVEL_TYPE, RESOURCES, HARVEST_UPGRADE,  # noqa: E402
                   BUILDING_STATE, CHAR_STATE, BASE_TILE, STAT)

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TILE = 1.125
CHUNK_W, CHUNK_H, CHUNKS = 8, 6, 5


def arr(x):
    if x is None:
        return None
    if isinstance(x, dict) and "$array" in x:
        return x["$array"]
    return x


def enum_name(table, i):
    return table[i] if isinstance(i, int) and 0 <= i < len(table) else i


def res(x):
    a = arr(x) or []
    return {RESOURCES[i]: v for i, v in enumerate(a) if i < len(RESOURCES)}


def cost(c):
    return res((c or {}).get("Num")) if isinstance(c, dict) else None


def footprint_cells(grid, w0, h0, rot):
    """Local occupied cells of a building footprint, bottom-left origin, y up.

    inner_grid is indexed grid[x][y] with y = 0 the TOP row (as drawn in the editor), so it is flipped
    here. Rotation is clockwise in 90-degree steps. Both were fixed empirically: this is the only
    reading under which the 35 buildings in the 2026-12-02 save have no overlapping cells.
    """
    if grid:
        cells = [(x, h0 - 1 - y) for x in range(w0) for y in range(h0) if grid[x][y]]
    else:
        cells = [(x, y) for x in range(w0) for y in range(h0)]
    w, h = w0, h0
    for _ in range(rot % 4):
        cells = [(y, w - 1 - x) for x, y in cells]
        w, h = h, w
    return sorted(cells)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("save", nargs="?", default=os.path.join(ROOT, "data/raw/save/meta1.yankai"))
    ap.add_argument("--out", default=os.path.join(ROOT, "data/save.json"))
    args = ap.parse_args()

    raw = odin.load(args.save)
    B = json.load(open(os.path.join(ROOT, "data/buildings.json")))
    C = json.load(open(os.path.join(ROOT, "data/characters.json")))

    out = {
        "source": os.path.basename(args.save),
        "version": raw.get("VersionNum"),
        "cur_day": raw.get("CurDay"),
        "resources": res(raw.get("NumResources")),
        "total_resources_ever": res(raw.get("TotalResources")),
        "idle_resources_pending": res(raw.get("NumIdleResources")),
        "market_resources": res(raw.get("MarketResources")),
        "elevator_lvl": raw.get("ElevatorLvl"),
        "elevator_dlc_lvl": raw.get("ElevatorDLCLvl"),
        "war_room_level": enum_name(LEVEL_TYPE, raw.get("WarRoomLevel")),
        "last_level": enum_name(LEVEL_TYPE, raw.get("LastLevel")),
        "last_char": enum_name(CHAR_TYPE, raw.get("LastChar")),
        "char_unlock_order": [enum_name(CHAR_TYPE, c) for c in arr(raw.get("CharUnlockOrder")) or []],
        "char_worker_order": [enum_name(CHAR_TYPE, c) for c in arr(raw.get("CharWorkerOrder")) or []],
        "did_harvest_today": raw.get("DidHarvestToday"),
        "num_harvests": raw.get("NumHarvests"),
        "stats": {k: raw.get(k) for k in ["NumBuildingsBuilt", "NumBuildingsConstructed", "NumResourcesConstructed",
                                          "NumBuildingsUpgraded", "NumResourcesUpgraded", "NumBattlesPlayed",
                                          "NumKills", "NumBossWavesCompleted", "NumBossBlueprintsDropped",
                                          "PlayTime", "WorldTime", "EggDropRate"]},
    }

    # Chunks / tiles
    chunks = []
    tiles = [[None] * (CHUNK_H * CHUNKS) for _ in range(CHUNK_W * CHUNKS)]  # tiles[x][y]
    for row in arr(raw["BaseChunks"]):
        for c in arr(row):
            t = [arr(col) for col in arr(c.get("Tiles")) or []]
            chunks.append({"cx": c["X"], "cy": c["Y"], "purchased": c["IsPurchased"],
                           "stone_road_tiles": sum(v == 1 for col in t for v in col)})
            for lx, col in enumerate(t):
                for ly, v in enumerate(col):
                    tiles[c["X"] * CHUNK_W + lx][c["Y"] * CHUNK_H + ly] = {
                        "purchased": c["IsPurchased"], "tile": enum_name(BASE_TILE, v)}
    out["chunks"] = chunks

    # Buildings
    blds = []
    occ = {}
    for b in arr(raw["Buildings"]):
        t = enum_name(BUILDING_TYPE, b["Type"])
        info = B.get(t, {})
        w, h = info.get("tile_size", [1, 1])
        rot = b.get("Rotation", 0)
        if rot % 2:
            w, h = h, w
        gx = round(b["X"] / TILE - w / 2 + 0.5)
        gy = round(b["Y"] / TILE - h / 2 + 0.5)
        w0, h0 = info.get("tile_size", [1, 1])
        cells = [[gx + dx, gy + dy] for dx, dy in footprint_cells(info.get("inner_grid"), w0, h0, rot)]
        rec = {
            "id": b["Id"],
            "type": t,
            "name": info.get("name"),
            "cat": info.get("cat"),
            "x": gx, "y": gy, "w": w, "h": h,
            "world": [b["X"], b["Y"]],
            "rotation": rot,
            "upgrade_lvl": b.get("UpgradeLvl"),
            "upgrade_pts": b.get("UpgradePts"),
            "state": enum_name(BUILDING_STATE, b.get("CurState")),
            "scaffold_bounces_needed": info.get("num_scaffold_bounces"),
            "resources_spent": cost(b.get("ResourcesSpent")),
            "held_resources": cost(b.get("HeldResources")),
            "worker_char": enum_name(CHAR_TYPE, b.get("WorkerChar")) if b.get("WorkerChar", -1) >= 0 else None,
            "cur_task_secs": b.get("CurTaskSecs"),
            "num_bounces_this_harvest": b.get("NumBouncesThisHarvest"),
            "launcher_aim": arr(b.get("LauncherAimDir")) or (b.get("LauncherAimDir") or {}).get("$items"),
            "launcher_hit_buildings": arr(b.get("LauncherHitBuildings")),
            "cells": cells,
        }
        for k in list(rec):
            if rec[k] in (None, {}, []) and k not in ("worker_char",):
                rec.pop(k)
        blds.append(rec)
        for cx, cy in cells:
            occ.setdefault((cx, cy), []).append(b["Id"])
    out["buildings"] = sorted(blds, key=lambda r: r["id"])
    overlaps = {f"{k[0]},{k[1]}": v for k, v in occ.items() if len(v) > 1}
    out["cell_overlaps"] = overlaps

    # Characters
    chars = []
    for c in arr(raw["Chars"]):
        t = enum_name(CHAR_TYPE, c["Type"])
        chars.append({
            "type": t,
            "name": C.get(t, {}).get("name"),
            "unlocked": c.get("IsUnlocked"),
            "lvl": c.get("Lvl"),
            "cur_xp": c.get("CurXP"),
            "num_battles": c.get("NumBattles"),
            "state": enum_name(CHAR_STATE, c.get("CurState")),
            "worker_building_id": c.get("WorkerBuildingId") if c.get("WorkerBuildingId", -1) >= 0 else None,
            "worker_building_type": enum_name(BUILDING_TYPE, c.get("WorkerBuildingType"))
            if c.get("WorkerBuildingId", -1) >= 0 else None,
            "harvest_upgrades": {enum_name(HARVEST_UPGRADE, h["Type"]): h["Lvl"]
                                 for h in arr(c.get("HarvestUpgrades")) or []},
            "bonus_stats": dict(zip(STAT, arr(c.get("BonusStats")) or [])),
            "num_times_rerolled": c.get("NumTimesRerolled"),
        })
    out["chars"] = chars

    # Blueprints
    bps = []
    for i, bp in enumerate(arr(raw["Blueprints"])):
        if bp is None:
            continue
        t = enum_name(BUILDING_TYPE, bp.get("TgtBuilding", i))
        bps.append({"type": t, "name": B.get(t, {}).get("name"), "has": bp.get("HasBlueprint"),
                    "seen_in_build_menu": bp.get("SeenInBuildMenu")})
    out["blueprints"] = bps

    # Level progress (raw, lightly named)
    lv = []
    for i, d in enumerate(arr(raw.get("LvlData")) or []):
        if isinstance(d, dict):
            dd = {k: (arr(v) if isinstance(v, dict) else v) for k, v in d.items() if not k.startswith("$")}
            lv.append({"level": enum_name(LEVEL_TYPE, i), **dd})
    out["level_data"] = lv
    out["unparsed_top_level_keys"] = sorted(k for k in raw if not k.startswith("$") and k not in {
        "VersionNum", "NumResources", "TotalResources", "NumIdleResources", "MarketResources", "CurDay",
        "ElevatorLvl", "ElevatorDLCLvl", "WarRoomLevel", "LastLevel", "LastChar", "CharUnlockOrder",
        "CharWorkerOrder", "DidHarvestToday", "NumHarvests", "BaseChunks", "Buildings", "Chars", "Blueprints",
        "LvlData", "NumBuildingsBuilt", "NumBuildingsConstructed", "NumResourcesConstructed",
        "NumBuildingsUpgraded", "NumResourcesUpgraded", "NumBattlesPlayed", "NumKills", "NumBossWavesCompleted",
        "NumBossBlueprintsDropped", "PlayTime", "WorldTime", "EggDropRate"})

    json.dump(out, open(args.out, "w"), indent=1)
    try:   # the map is for people: a failure there never costs the save.json (the forecast's input)
        write_map(out, tiles, B, os.path.join(os.path.dirname(args.out), "town-map"))
    except Exception as e:
        print(f"town map not written: {type(e).__name__}: {e}", file=sys.stderr)
    print(f"wrote {args.out}: {len(blds)} buildings, {len(chars)} chars, {len(bps)} blueprints, "
          f"{len(overlaps)} overlapping cells")


def symbol_table(blds):
    """One character per building type present, stable by type name: letters and digits, then punctuation (a town with more
    than 55 other types ran out of letters on 4 Dec: 61 types, StopIteration, no forecast); past those, "?" for the rest.
    Never ".", "=", "#" or "*" (the map's own legend)."""
    syms = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789" + "!$%&+<>@^~{}[]()|/:;,-_'`\""
    fixed = {"kWheatField": "w", "kForest": "f", "kBoulder": "o", "kStonePile": "o", "kHome": "H",
             "kDenseWheat": "W", "kGrandTree": "F", "kRockyHill": "O", "kGraniteSlab": "O"}
    types = sorted({b["type"] for b in blds})
    used = set(fixed.values())
    out = {}
    it = iter(s for s in syms if s not in used)
    for t in types:
        out[t] = fixed.get(t) or next(it, "?")
    return out


def write_map(out, tiles, B, stem):
    blds = out["buildings"]
    sym = symbol_table(blds)
    W, H = len(tiles), len(tiles[0])
    grid = [["#" if not tiles[x][y]["purchased"] else ("=" if tiles[x][y]["tile"] == "kStoneRoad" else ".")
             for y in range(H)] for x in range(W)]
    for b in blds:
        for cx, cy in b["cells"]:
            if 0 <= cx < W and 0 <= cy < H:
                grid[cx][cy] = sym[b["type"]] if grid[cx][cy] in ".#=" else "*"
    # crop to purchased area +1 tile margin
    xs = [x for x in range(W) for y in range(H) if tiles[x][y]["purchased"]]
    ys = [y for x in range(W) for y in range(H) if tiles[x][y]["purchased"]]
    x0, x1 = max(min(xs) - 1, 0), min(max(xs) + 1, W - 1)
    y0, y1 = max(min(ys) - 1, 0), min(max(ys) + 1, H - 1)
    lines = ["Town map (y up: top row = highest y). x/y are tile indices on the 40x30 base grid.",
             "Legend: . empty owned tile, = stone road, # not purchased, * overlap", ""]
    lines.append("     " + "".join(str((x // 10) % 10) for x in range(x0, x1 + 1)))
    lines.append("     " + "".join(str(x % 10) for x in range(x0, x1 + 1)))
    for y in range(y1, y0 - 1, -1):
        lines.append(f"{y:>3}  " + "".join(grid[x][y] for x in range(x0, x1 + 1)))
    lines.append("")
    for t, s in sorted(sym.items(), key=lambda kv: kv[1]):
        n = sum(1 for b in blds if b["type"] == t)
        lines.append(f"  {s} = {B.get(t, {}).get('name', t)} ({t}) x{n}")
    open(stem + ".txt", "w").write("\n".join(lines) + "\n")
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return
    S = 24
    img = Image.new("RGB", ((x1 - x0 + 1) * S, (y1 - y0 + 1) * S), (40, 40, 40))
    d = ImageDraw.Draw(img)
    colors = {"kEconomy": (120, 170, 90), "kWarfare": (200, 110, 90), "kHousing": (110, 140, 210)}
    res_col = {"kWheatField": (230, 200, 80), "kForest": (40, 120, 50), "kBoulder": (150, 150, 150),
               "kStonePile": (150, 150, 150)}
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            px, py = (x - x0) * S, (y1 - y) * S
            col = (90, 80, 60) if tiles[x][y]["purchased"] else (25, 25, 25)
            d.rectangle([px, py, px + S - 1, py + S - 1], fill=col, outline=(60, 60, 60))
    for b in blds:
        col = res_col.get(b["type"]) or colors.get(b.get("cat"), (180, 180, 180))
        if b.get("state") == "kScaffold":
            col = tuple(c // 2 for c in col)
        for cx, cy in b["cells"]:
            px, py = (cx - x0) * S, (y1 - cy) * S
            d.rectangle([px + 1, py + 1, px + S - 2, py + S - 2], fill=col)
        cx, cy = b["cells"][0]
        d.text(((cx - x0) * S + 3, (y1 - cy) * S + 3), sym[b["type"]], fill=(0, 0, 0))
    img.save(stem + ".png")


if __name__ == "__main__":
    main()
