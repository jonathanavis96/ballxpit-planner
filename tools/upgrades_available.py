#!/usr/bin/env python3
"""What to buy next, ranked (tools/buy_next.py: new buildings, upgrades and land by simulated gain per hour, payback
and when it is affordable, with the order of the next purchases); --list: the plain list of every building's next
upgrade from data/save.json: cost, whether it is affordable now, or why not (no ranking).

Usage: python3 tools/upgrades_available.py [--fetch] [buy_next.py options]   (--fetch copies and decodes the live save)
       python3 tools/upgrades_available.py --list [--fetch]
Cost rules are in notes/game-data.md ("Upgrade cost"): a building's own native UpgradeCost table when it has
one, otherwise base_upgrade_cost x multiplier (stat-scaling buildings lvl^2+1, the rest 1+0.5*lvl ... ).
"""
import json
import os
import sys

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = ("kGold", "kWheat", "kWood", "kStone")
NAMES = {"kGold": "gold", "kWheat": "wheat", "kWood": "wood", "kStone": "stone"}


def mult(lvl, stat_scaling):
    if stat_scaling:
        return lvl * lvl + 1
    for top, k in ((4, 0.5), (9, 2), (14, 4), (19, 8), (24, 16), (29, 32)):
        if lvl <= top:
            return 1 + k * lvl
    return 1 + 64 * lvl


def next_cost(bdef, lvl):
    nat = bdef.get("native") or {}
    table = nat.get("UpgradeCost")
    if table and lvl < len(table):
        return {k: v for k, v in table[lvl].items() if v}
    m = mult(lvl, bool(nat.get("GetStatScalingBonus")))
    return {k: round(v * m) for k, v in (bdef.get("base_upgrade_cost") or {}).items() if v}


def can_upgrade(bdef, lvl):
    flags = (bdef.get("native") or {}).get("CanBeUpgraded")
    if flags is None:
        return None
    if isinstance(flags, bool):
        return flags
    return lvl < len(flags) and bool(flags[lvl])


HEADS = (("afford", "Affordable now"), ("short", "Not affordable yet"),
         ("busy", "Under construction or upgrading"), ("max", "At max level"),
         ("none", "Not upgradable with resources"))


def classify(save, defs):
    """Every building's next upgrade as structured rows: {key: [{id, name, lvl, label, cost, short, state}]}."""
    have = save["resources"]
    rows = {k: [] for k, _ in HEADS}
    for b in save["buildings"]:
        bdef = defs.get(b["type"], {})
        lvl = b["upgrade_lvl"]
        row = {"id": b["id"], "name": b["name"], "lvl": lvl + 1, "x": b["x"], "y": b["y"],
               "label": f"{b['name']} (level {lvl + 1}) at ({b['x']},{b['y']})", "state": b["state"]}
        if b["state"] != "kNormal":
            rows["busy"].append(row)
            continue
        ok = can_upgrade(bdef, lvl)
        if not ok:
            rows["none" if ok is None else "max"].append(row)
            continue
        row["cost"] = next_cost(bdef, lvl)
        row["short"] = {k: v - have.get(k, 0) for k, v in row["cost"].items() if v > have.get(k, 0)}
        rows["short" if row["short"] else "afford"].append(row)
    return rows


def main():
    if "--list" not in sys.argv:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import buy_next
        return buy_next.main()
    if "--fetch" in sys.argv:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        from apply_layout import fetch_and_decode

        fetch_and_decode()
    save = json.load(open(os.path.join(ROOT, "data", "save.json")))
    defs = json.load(open(os.path.join(ROOT, "data", "buildings.json")))
    have = save["resources"]
    print("Have: " + ", ".join(f"{have.get(k, 0)} {NAMES[k]}" for k in RES))
    rows = {}
    for key, items in classify(save, defs).items():
        rows[key] = []
        for r in items:
            if key == "busy":
                rows[key].append(f"{r['label']}: {r['state']}")
            elif key in ("max", "none"):
                rows[key].append(r["label"])
            else:
                txt = ", ".join(f"{v} {NAMES.get(k, k)}" for k, v in r["cost"].items())
                if r["short"]:
                    miss = ", ".join(f"{v} {NAMES.get(k, k)}" for k, v in r["short"].items())
                    rows[key].append(f"{r['label']} -> level {r['lvl'] + 1}: {txt}  (short {miss})")
                else:
                    rows[key].append(f"{r['label']} -> level {r['lvl'] + 1}: {txt}")
    for key, head in HEADS:
        print(f"\n{head} ({len(rows[key])}):")
        for r in sorted(rows[key]):
            print("  " + r)


if __name__ == "__main__":
    main()
