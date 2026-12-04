"""Extract BALL x PIT static game data from the game assets.

Writes data/buildings.json, data/characters.json, data/harvest_upgrades.json, data/loc_en.json.
Values computed in native code (stat bonuses, ranges, timers...) are merged in from
data/native_values.json when tools/native_values.py has produced it.

Run with the UnityPy venv:  <venv>/bin/python tools/extract_gamedata.py
"""
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import unity_assets as U  # noqa: E402
from enums import BUILDING_TYPE, CHAR_TYPE, RESOURCES, HARVEST_UPGRADE, BUILDING_CAT, STAT  # noqa: E402

DATA = os.path.join(U.ROOT, "data")


# InfoDB.BlueprintsByLevel is indexed by BuildingUtl.GetBlueprintLvlIdx(level), not by LevelType: LevelMgr.kLevelIdx (the
# level's place in the game's own order, static data 0,1,4,5,6,7,3,2,0,1,2,3) plus 8 for the DLC levels. This is the
# inverse: index -> LevelType.
BLUEPRINT_LVL_ORDER = ["kGraveyard", "kSnowy", "kDesert", "kShroom", "kSavanna", "kHell", "kClouds", "kMoon",
                       "kSewers", "kAlleys", "kCastle", "kSpire"]
# InfoDB.Awake (AddPostLaunchBlueprints) inserts these into that list when the game starts: {blueprint index: buildings}.
POST_LAUNCH_BLUEPRINTS = {1: ["kAdventurersGuild"], 2: ["kGuildHall"], 5: ["kStoneDomain", "kHiddenTemple"],
                          6: ["kFalconryHut", "kUnstableTower"], 7: ["kPartyHouse", "kLogCabin"]}


def cost(c):
    nums = (c or {}).get("Num") or []
    return {RESOURCES[i]: v for i, v in enumerate(nums) if v}


def parse_infodb_arrays(raw):
    """Unity-serialized PPtr arrays of InfoDB that follow serializationData (manual: typetree fails)."""
    p = 0x20 + 4
    n = struct.unpack_from("<i", raw, p)[0]
    p = (p + 4 + n + 3) & ~3
    n = struct.unpack_from("<i", raw, p)[0]
    p += 4 + 12 * n
    n = struct.unpack_from("<i", raw, p)[0]
    p = (p + 4 + n + 3) & ~3
    p += 12
    n = struct.unpack_from("<i", raw, p)[0]
    p += 4 + 12 * n
    p += 8  # PrefabModifications, SerializationNodes (both empty)
    out = {}
    for name in ["Heroes", "HeroOrder", "BaseHeroes", "Passives", "PassiveOrder", "Buildings",
                 "BossDropBlueprints", "FuserDropBlueprints", "CharHousing", "GridPieces", "Chars",
                 "HarvestUpgrades", "Levels"]:
        n = struct.unpack_from("<i", raw, p)[0]
        p += 4
        out[name] = [struct.unpack_from("<iq", raw, p + 12 * i)[1] for i in range(n)]
        p += 12 * n
    return out


def main():
    a = U.Assets()
    loc = U.english_terms(a)

    binfos = a.read_all("BuildingInfo")
    by_pid = {b["_pathID"]: b for b in binfos}
    cinfos = a.read_all("CharInfo")
    hinfos = a.read_all("HarvestUpgradeInfo")

    db = a.read_all("InfoDB", only_odin=True)[0]
    refs = [r["m_PathID"] for r in db["serializationData"]["ReferencedUnityObjects"]]
    _pid, dbo = next(a.objects_of("InfoDB"))
    arrays = parse_infodb_arrays(dbo.get_raw_data())

    def deref(x):
        if isinstance(x, dict) and "$extref" in x:
            return refs[x["$extref"]]
        return None

    def bt_of_pid(pid):
        b = by_pid.get(pid)
        return BUILDING_TYPE[b["Type"]] if b else None

    od = db["odin"]
    blueprint_level = {}
    for li, lst in enumerate(od["BlueprintsByLevel"]["$array"]):
        for x in (lst or {}).get("$array", []):
            blueprint_level.setdefault(bt_of_pid(deref(x)), []).append(BLUEPRINT_LVL_ORDER[li])
    for li, types in POST_LAUNCH_BLUEPRINTS.items():
        for bt in types:
            blueprint_level.setdefault(bt, []).append(BLUEPRINT_LVL_ORDER[li])
    subcat = {}
    for ci, cat in enumerate(od["BuildingsBySubCat"]["$array"]):
        for si, lst in enumerate(cat.get("$array", [])):
            for pos, x in enumerate((lst or {}).get("$array", [])):
                subcat[bt_of_pid(deref(x))] = {"cat": BUILDING_CAT[ci], "subcat": si, "pos_in_subcat": pos}
    resource_buildings = {}
    for ri, lst in enumerate(od["ResourceBuildings"]["$array"]):
        for x in (lst or {}).get("$array", []):
            resource_buildings.setdefault(bt_of_pid(deref(x)), []).append(RESOURCES[ri])
    boss_drop = {bt_of_pid(p) for p in arrays["BossDropBlueprints"]}
    fuser_drop = {bt_of_pid(p) for p in arrays["FuserDropBlueprints"]}
    housing = {}
    for ci, p in enumerate(arrays["CharHousing"]):
        if p:
            housing[bt_of_pid(p)] = CHAR_TYPE[ci]
    db_order = [bt_of_pid(p) for p in arrays["Buildings"]]

    native = {}
    npath = os.path.join(DATA, "native_values.json")
    if os.path.exists(npath):
        native = json.load(open(npath))
    descp = {}
    dpath = os.path.join(DATA, "desc_params.json")
    if os.path.exists(dpath):
        descp = json.load(open(dpath))

    buildings = {}
    for b in sorted(binfos, key=lambda b: b["Type"]):
        t = BUILDING_TYPE[b["Type"]]
        slug = b["Slug"]
        grid = ((b.get("odin") or {}).get("InnerGrid") or {}).get("$array")
        upg_texts = {k.split("/")[-1]: v for k, v in loc.items() if k.startswith(f"Generated/{slug}_upg")}
        rec = {
            "type_id": b["Type"],
            "type": t,
            "name": b["Name"],
            "slug": slug,
            "cat": BUILDING_CAT[b["Cat"]] if b["Cat"] < len(BUILDING_CAT) else b["Cat"],
            "subcat": subcat.get(t, {}).get("subcat"),
            "pos_in_subcat": subcat.get(t, {}).get("pos_in_subcat"),
            "in_game": bool(b["IsInGame"]),
            "min_version": b["MinVersion"],
            "dlc_version": b["DLCVersion"],
            "sort_order": b["SortOrder"],
            "unlock_order": b["UnlockOrder"],
            "tile_size": [b["TileSize"]["x"], b["TileSize"]["y"]],
            "num_tiles": b["NumTiles"],
            "inner_grid": grid,
            "collider_type": b["ColType"],
            "build_cost": cost(b["BuildCost"]),
            "base_upgrade_cost": cost(b["BaseUpgradeCost"]),
            "num_scaffold_bounces": b["NumScaffoldBounces"],
            "build_desc": b["BuildDesc"],
            "desc": b["Desc"],
            "upgrade_desc": b["UpgradeDesc"],
            "extra_loc": upg_texts or None,
            "blueprint_levels": blueprint_level.get(t, []),
            "boss_drop_blueprint": t in boss_drop,
            "fuser_drop_blueprint": t in fuser_drop,
            "resource_building_for": resource_buildings.get(t, []),
            "houses_char": housing.get(t),
            "infodb_index": db_order.index(t) if t in db_order else None,
        }
        nat = native.get("buildings", {}).get(t)
        if nat:
            rec["native"] = nat
        if t in descp:
            rec["desc_params"] = descp[t]
        buildings[t] = rec

    chars = {}
    char_housing_bld = {v: k for k, v in housing.items()}
    for c in sorted(cinfos, key=lambda c: c["Type"]):
        t = CHAR_TYPE[c["Type"]]
        slug = c["Slug"]
        rec = {
            "type_id": c["Type"],
            "type": t,
            "name": c["Name"],
            "slug": slug,
            "flavor": c["FlavorDesc"],
            "gameplay": c["GameplayDesc"],
            "in_game": bool(c["IsInGame"]),
            "min_version": c["MinVersion"],
            "dlc_version": c["DLCVersion"],
            "base_stats": dict(zip(STAT, c.get("Stats") or [])),
            "battle_stat_weights": dict(zip(STAT, c.get("BattleStatWeights") or [])),
            "housing_building": char_housing_bld.get(t),
            "housing_upgrade_text": {k.split("/")[-1]: v for k, v in loc.items()
                                     if k.startswith("Generated/hupg_") and t[1:].lower() in k.lower()} or None,
        }
        nat = native.get("chars", {}).get(t)
        if nat:
            rec["native"] = nat
        chars[t] = rec

    hupg = {}
    for h in sorted(hinfos, key=lambda h: h["Type"]):
        hupg[HARVEST_UPGRADE[h["Type"]]] = {"type_id": h["Type"], "name": h["Name"], "desc": h["Desc"],
                                            "in_game": bool(h["IsInGame"]), "dlc_version": h["DLCVersion"]}

    os.makedirs(DATA, exist_ok=True)
    json.dump(buildings, open(os.path.join(DATA, "buildings.json"), "w"), indent=1)
    json.dump(chars, open(os.path.join(DATA, "characters.json"), "w"), indent=1)
    json.dump(hupg, open(os.path.join(DATA, "harvest_upgrades.json"), "w"), indent=1)
    json.dump(dict(sorted(loc.items())), open(os.path.join(DATA, "loc_en.json"), "w"), indent=1, ensure_ascii=False)
    print(f"buildings={len(buildings)} chars={len(chars)} harvest_upgrades={len(hupg)} loc_terms={len(loc)}")


if __name__ == "__main__":
    main()
