#!/usr/bin/env python3
"""Write web/app/src/data/gamedata.json: the lean game-data bundle the Rust engine (CLI and WebAssembly) and the app read.

Usage: python3 tools/build_web_data.py [--out web/app/src/data/gamedata.json]

Reads data/buildings.json, data/characters.json, data/desc_params.json, data/native_values.json and
data/harvest_upgrades.json (all from tools/extract_gamedata.py + the emulator scripts, game version 1.308) and keeps
only what the engine and UI use. The bundle is published with the web app, so no localisation tables, no asset
indexes and no emulator error strings are copied: per building only its own name, its own short texts (with the
level's numbers filled in, the same text the planner shows) and the numbers the engine computes with.

Per building (key = enum name, e.g. "kIdleFarm"):
  name, cat, tile_size [w, h], inner_grid (null or grid[x][y], y = 0 top row), collider (0 box, 1 shaped, 2 point),
  range (world units, number or per-level list, null), flags, resource (GetResourceType), workstation
  (GetWorkstationResource), fertilizer_tgt, stat_bonus, stat_scaling, ability_text (the building's own extra
  localisation strings joined, read by the role rules), scaffold_bounces, build_cost, base_upgrade_cost,
  upgrade_cost (per-level table or null), can_upgrade (bool, per-level list or null), upgrade_pts (build points
  per level), task_secs (TaskTgtSecs), capacity (GetResourceCapacity), bonus_amt (InstStatBonusAmt), bounce_limit
  (GetBabyWorkerBounceLimit: how many worker bounces a Gold Mine / house effect counts), upgrade_desc
  (the ability template, for economy reports), max_per_town, houses_char, in_game, units ({param: "min" | "s" | "h" | "%" | "tiles"}, the unit
  each description number has in the game's own templates), levels: [{params: {...}, text: [...]}] (description
  numbers per stored level and the filled card text; a house's params.time is its first-tier harvest timer in minutes).
Per character: name, in_game, house, harvest_upgrade_levels (stored levels), dlc, xp_to_next (XP per stored level).
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import enums  # noqa: E402
import cards  # noqa: E402  (card_text: the planner's own filled description text)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAME_VERSION = "1.308"


def load(name):
    with open(os.path.join(ROOT, "data", name)) as f:
        return json.load(f)


def level_keys(dp):
    """Stored levels with description numbers (lvl0, lvl1, ...; the *_upg variants are emulator noise)."""
    out = []
    for k in dp or {}:
        if k.startswith("lvl") and k[3:].isdigit():
            out.append(int(k[3:]))
    return sorted(out)


def clean_params(p):
    return {k: v for k, v in (p or {}).items() if not k.startswith("_")}


def num_or_list(v):
    """A native value as a number or per-level list; emulator error strings (4 unused types) become null."""
    return v if isinstance(v, (int, float, list)) else None


# The unit word that follows a number in the game's description templates ("every {[time]} minutes").
UNIT_WORDS = {"%": "%", "minutes": "min", "minute": "min", "seconds": "s", "second": "s", "hours": "h", "hour": "h",
              "tiles": "tiles", "tile": "tiles"}


def param_units(rec):
    """{param: unit} for the description numbers whose template states a unit, e.g. {"time": "min", "bonus": "%"}.

    A unit is not the game's prose, so it survives tools/strip_game_text.py and the card can still say "Timer 5 min".
    A param written with two different units in its templates gets none."""
    tpl = [rec.get("desc"), rec.get("build_desc"), rec.get("upgrade_desc"), *(rec.get("extra_loc") or {}).values()]
    found = {}
    for s in tpl:
        for m in re.finditer(r"\{\[(\w+)\]\}\s*(%|[A-Za-z]+)?", str(s or "")):
            u = UNIT_WORDS.get((m.group(2) or "").lower())
            if u:
                found.setdefault(m.group(1), set()).add(u)
    return {k: next(iter(v)) for k, v in sorted(found.items()) if len(v) == 1}


def building(t, rec, dp_all):
    nat = rec.get("native") or {}
    dp = rec.get("desc_params") or dp_all.get(t) or {}
    cbu = nat.get("CanBeUpgraded")
    ucost = nat.get("UpgradeCost")
    lv = level_keys(dp) or [0]
    if isinstance(cbu, list):  # resource upgrades: levels up to the first one that cannot be upgraded
        top = next((i for i, ok in enumerate(cbu) if ok is not True), len(cbu) - 1)
        lv = [i for i in range(top + 1)]
    units = param_units(rec)
    # A house's harvest timer comes from its TaskTgtSecs, not the description numbers (it levels with the character):
    # the first tier, as web/app/scripts/build-appdata.py writes it into the card.
    task = nat.get("TaskTgtSecs")
    house_min = (f"{task[0] / 60:g}" if rec.get("cat") == "kHousing" and units.get("time") == "min"
                 and isinstance(task, list) and task and isinstance(task[0], (int, float)) and task[0] > 0 else None)
    levels = []
    for i in lv:
        params = clean_params(dp.get(f"lvl{i}"))
        if house_min and "time" not in params:
            params["time"] = house_min
        levels.append({"params": params, "text": cards.card_text(t, i)})
    return {
        "name": rec.get("name"),
        "cat": rec.get("cat"),
        "in_game": rec.get("in_game"),
        "tile_size": rec.get("tile_size"),
        "inner_grid": rec.get("inner_grid"),
        "collider": rec.get("collider_type"),
        "range": nat.get("Range"),
        "flags": nat.get("flags") or [],
        "resource": nat.get("GetResourceType"),
        "workstation": nat.get("GetWorkstationResource"),
        "fertilizer_tgt": nat.get("GetFertilizerTgt"),
        "stat_bonus": nat.get("StatBonus"),
        "stat_scaling": nat.get("GetStatScalingBonus"),
        "ability_text": " ".join(str(v) for v in (rec.get("extra_loc") or {}).values()),
        "scaffold_bounces": rec.get("num_scaffold_bounces"),
        "build_cost": rec.get("build_cost") or {},
        "base_upgrade_cost": rec.get("base_upgrade_cost") or {},
        "upgrade_cost": ucost if isinstance(ucost, list) and ucost else None,
        "can_upgrade": cbu,
        "upgrade_pts": nat.get("UpgradeTgt"),
        "task_secs": num_or_list(nat.get("TaskTgtSecs")),
        "capacity": num_or_list(nat.get("GetResourceCapacity")),
        "bonus_amt": num_or_list(nat.get("InstStatBonusAmt")),
        "bounce_limit": num_or_list(nat.get("GetBabyWorkerBounceLimit")),
        "upgrade_desc": rec.get("upgrade_desc"),
        "max_per_town": nat.get("MaxBuildingInst"),
        "houses_char": rec.get("houses_char"),
        "units": units,
        "levels": levels,
    }


def xp_table(nat):
    """XP from each stored level to the next (index = stored level), as far as the game's table goes; None without one."""
    xp = nat.get("xp_to_next_by_stored_lvl") or {}
    out = []
    while str(len(out)) in xp and xp[str(len(out))] is not None:
        out.append(xp[str(len(out))])
    return out or None


def build():
    B = load("buildings.json")
    C = load("characters.json")
    D = load("desc_params.json")
    N = load("native_values.json")
    H = load("harvest_upgrades.json")
    chars = {}
    for t, c in C.items():
        nat = c.get("native") or N.get("chars", {}).get(t) or {}
        hl = nat.get("harvest_upgrade_stored_lvls")
        chars[t] = {"name": c.get("name"), "in_game": c.get("in_game"), "house": c.get("housing_building"),
                    "dlc": c.get("dlc_version"),
                    "harvest_upgrade_levels": hl if isinstance(hl, list) else None,
                    "xp_to_next": xp_table(nat)}
    return {
        "game": "BALL x PIT",
        "game_version": GAME_VERSION,
        "generated_by": "tools/build_web_data.py",
        "notes": "Numbers read from the game's own data and code (version 1.308). Levels are stored levels: the game "
                 "shows level + 1. House abilities switch on at stored character level 3 and improve at 6 and 8.",
        "rules": {"tile": 1.125, "chunk": [8, 6], "chunks": [5, 5], "house_ability_levels": [3, 6, 8],
                  "max_char_level": 99},
        "enums": {"building_type": enums.BUILDING_TYPE, "char_type": enums.CHAR_TYPE,
                  "level_type": enums.LEVEL_TYPE, "resources": enums.RESOURCES,
                  "harvest_upgrade": enums.HARVEST_UPGRADE, "building_cat": enums.BUILDING_CAT,
                  "stat": enums.STAT, "building_state": enums.BUILDING_STATE, "char_state": enums.CHAR_STATE,
                  "base_tile": enums.BASE_TILE},
        "buildings": {t: building(t, rec, D) for t, rec in B.items()},
        "characters": chars,
        "harvest_upgrades": {t: {"name": h.get("name"), "desc": h.get("desc"), "in_game": h.get("in_game")}
                             for t, h in H.items()},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "web", "app", "src", "data", "gamedata.json"))
    a = ap.parse_args()
    data = build()
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w") as f:
        json.dump(data, f, separators=(",", ":"), sort_keys=False)
        f.write("\n")
    print(f"wrote {a.out}: {len(data['buildings'])} buildings, {len(data['characters'])} characters, "
          f"{os.path.getsize(a.out)} bytes")


if __name__ == "__main__":
    main()
