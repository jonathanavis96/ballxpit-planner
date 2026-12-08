#!/usr/bin/env python3
"""Build web/app/src/data/appdata.json: the slice of the decoded game data the web app needs for its own screens
(upgrade paths and economy numbers, characters, blueprints, harvest upgrades, biome names, card text per level).

    python3 web/app/scripts/build-appdata.py

Reads data/buildings.json, data/characters.json, data/harvest_upgrades.json, data/loc_en.json and reuses
tools/cards.py's card_text() and tools/layout.py's roles(), so the text and roles match the planner and the
optimiser. Run it again after the game data changes (tools/README.md, "Static game data").
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import layout  # noqa: E402
import cards as card_mod  # noqa: E402

OUT = os.path.join(HERE, "..", "src", "data", "appdata.json")
B = layout.B
C = json.load(open(os.path.join(ROOT, "data", "characters.json")))
H = json.load(open(os.path.join(ROOT, "data", "harvest_upgrades.json")))
_LOC_PATH = os.path.join(ROOT, "data", "loc_en.json")  # written by tools/extract_gamedata.py; optional
LOC = json.load(open(_LOC_PATH)) if os.path.exists(_LOC_PATH) else {}
N = json.load(open(os.path.join(ROOT, "data", "native_values.json")))["globals"]
# the game's own level order (LevelMgr.kLevelOrder, then kLevelOrderDLC)
LEVELS = ("kGraveyard", "kSnowy", "kDesert", "kShroom", "kSavanna", "kHell", "kClouds", "kMoon",
          "kSewers", "kAlleys", "kCastle", "kSpire")
# What the game's level screen counts for a level (LevelSelectItem.Init): its blueprint list, its trophy, the house its
# boss drops and the house that follows once the next level opens.
LEVEL_EXTRA = ("completion_bld_by_level", "next_level_unlocked_bld", "completion_idol_by_level")
RES = ("kGold", "kWheat", "kWood", "kStone")


def lst(v, n=10):
    """Native values are a scalar or a per-level list; always return a list of n."""
    if isinstance(v, list):
        return (v + [v[-1]] * n)[:n] if v else [None] * n
    return [v] * n


def can_upgrade(n):
    f = n.get("CanBeUpgraded")
    if isinstance(f, bool):
        return [f] * 10
    if isinstance(f, list):
        return [bool(x) for x in f]
    return [False] * 10


def max_level(n):
    """Shown max level: 1 + the number of upgrades available (CanBeUpgraded[i] = can go from stored i to i+1)."""
    flags = can_upgrade(n)
    lvl = 0
    while lvl < len(flags) and flags[lvl]:
        lvl += 1
    return lvl + 1


def cost_table(rec):
    """Cost to go from stored level i to i+1, as upgrades_available.next_cost() computes it."""
    import upgrades_available as ua

    out = []
    for lvl in range(10):
        c = ua.next_cost(rec, lvl)
        out.append({k: int(v) for k, v in c.items() if k in RES and v})
    return out


def biome_name(key):
    s = LOC.get(f"Generated/lvl_{key[1:].lower()}_name") or key
    return " ".join(w.capitalize() for w in s.replace("{[x]}", " ").split())


def blueprint_levels(t, rec):
    out = list(rec.get("blueprint_levels") or [])
    out += [lv for lv in LEVELS if any(N[k].get(lv) == t for k in LEVEL_EXTRA) and lv not in out]
    return out


def building(t):
    rec = B[t]
    n = rec.get("native") or {}
    ro = layout.roles(t)
    ml = max_level(n)
    # A house's ability levels with its character (tiers at shown 4, 7, 9), not with the building.
    tiers = 3 if rec.get("cat") == "kHousing" else ml
    task = lst(n.get("TaskTgtSecs"))[:tiers]
    cards = [card_mod.card_text(t, lvl) for lvl in range(ml)]
    if rec.get("cat") == "kHousing" and task[0]:
        cards = [[re.sub(r"every \? minutes", f"every {task[0] / 60:g} minutes", s) for s in c] for c in cards]
    return {
        "name": rec["name"], "cat": rec.get("cat"), "inGame": bool(rec.get("in_game")),
        "size": rec.get("tile_size"), "buildCost": {k: v for k, v in (rec.get("build_cost") or {}).items() if v},
        "maxLevel": ml, "upgradeCost": cost_table(rec)[: max(ml - 1, 0)],
        # an upgrade with no last level (the statues: upgradable at every tabled level) keeps the table's level-10 entry:
        # the game's target is constant from there (tools/native_values.py UPGRADE_TGT_LVLS), and the screen reads the
        # last entry for any higher level
        "upgradePts": [int(x) for x in lst(n.get("UpgradeTgt"), 11)[: None if "IsInfiniteUpgrade" in (n.get("flags") or []) else max(ml - 1, 0)]
                       if x is not None],
        "scaffoldPts": rec.get("num_scaffold_bounces") or 0,
        "workstation": n.get("GetWorkstationResource"), "resource": n.get("GetResourceType"),
        "taskSecs": task, "strength": lst(n.get("HarvestStrength"))[:tiers],
        "capacity": lst(n.get("GetResourceCapacity"))[:tiers],
        "statBonus": n.get("StatBonus"), "statScaling": n.get("GetStatScalingBonus"),
        "bonusAmt": lst(n.get("InstStatBonusAmt"))[:10],
        "regrowRes": ro.get("regrow"), "aura": ro.get("aura"),
        "harvestKind": (ro.get("harvest") or [None, None])[1],
        "housesChar": rec.get("houses_char"), "blueprintLevels": blueprint_levels(t, rec),
        "starter": "IsStarterBlueprint" in (n.get("flags") or []),
        "cards": cards,
    }


def character(k):
    c = C[k]
    n = c.get("native") or {}
    xp = n.get("xp_to_next_by_stored_lvl") or {}
    hu = n.get("harvest_upgrade_stored_lvls")
    return {"name": c["name"], "inGame": bool(c.get("in_game")), "dlc": c.get("dlc_version") or 0,
            "house": c.get("housing_building"), "flavor": c.get("flavor"), "gameplay": c.get("gameplay"),
            "xpToNext": [xp.get(str(i)) for i in range(min(len(xp), 40))],
            "harvestUpgradeLvls": hu if isinstance(hu, list) else [2, 5, 9]}


def main():
    types = sorted(t for t, r in B.items() if r.get("in_game") or r.get("tile_size"))
    data = {
        "note": "Generated by web/app/scripts/build-appdata.py from data/*.json. Do not edit by hand.",
        "buildings": {t: building(t) for t in types},
        "characters": {k: character(k) for k in C},
        "harvestUpgrades": {k: {"name": v["name"], "desc": v.get("desc"), "inGame": v.get("in_game")}
                            for k, v in H.items()},
        "biomes": {k: biome_name(k) for k in LEVELS},
        # Top market sell prices (notes/research.md 3.6, wiki and NikoD45 agree): used only as relative value.
        "marketValue": {"kGold": 1, "kWheat": 4, "kWood": 10, "kStone": 40},
        # House ability: on at stored level 3 (shown 4), better at stored 6 and 8 (shown 7 and 9) - notes/game-data.md
        "houseAbilityLvls": [3, 6, 8],
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"wrote {os.path.relpath(OUT, ROOT)}: {len(data['buildings'])} building types, "
          f"{len(data['characters'])} characters, {os.path.getsize(OUT) // 1024} KB")


if __name__ == "__main__":
    main()
