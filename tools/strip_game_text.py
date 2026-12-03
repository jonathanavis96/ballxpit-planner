#!/usr/bin/env python3
"""Remove the game's own wording from the generated data files, keeping only numbers, names and role keywords.

    python3 tools/strip_game_text.py [--root DIR] [--check]

The public repository and the website ship only what the planner computes with: footprints, ranges, costs, levels,
timers, names. Descriptions, flavour text, upgrade text and the localisation dump stay on the machine that extracted
them from the game. Run this after regenerating the data (tools/README.md, "Regenerating the game data").

What it changes, in place under --root (default: this repository):
  data/buildings.json        desc, build_desc, upgrade_desc emptied; extra_loc replaced by {"roles": "<keywords>"}
  data/characters.json       flavor, gameplay, housing_upgrade_text removed
  data/harvest_upgrades.json desc removed
  web/app/src/data/gamedata.json   ability_text -> role keywords, upgrade_desc removed, level text kept only where the
                                  planner wrote it from numbers ("Stat bonus: +5 Speed"), harvest upgrade desc removed;
                                  level params and each building's units ({"time": "min"}) kept, so the card can
                                  still say "Timer 5 min"
  web/app/src/data/appdata.json   the same for cards, characters and harvest upgrades
  data/loc_en.json           deleted

Role keywords: tools/layout.py roles() and web/engine/src/geometry.ts roles() read what a building does partly from
its ability text (a house that harvests nearby tiles, a regrowth booster, an aura, a launch house). The keywords are
the exact phrases those rules look for, so both give the same roles on the stripped data as on the full data.
--check exits 1 if any file still holds game text.
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

REGROW = re.compile(r"nearby (wheat field|forest|boulder|crystal monolith)s? regrow")
AURAS = ("residents of nearby houses", "nearby stat bonus buildings", "for each nearby building", "nearby scaffolds")


def role_keywords(txt):
    """The phrases of the role rules found in a building's ability text (lower case), joined with '; '."""
    txt = (txt or "").lower()
    out = []
    h = re.search(r"harvest [^\n]*from (adjacent|nearby)", txt)
    if h:
        out.append("harvest from " + h.group(1))
    m = REGROW.search(txt)
    if m:
        out.append(f"nearby {m.group(1)}s regrow")
    for a in AURAS:
        if a in txt:
            out.append(a)
            break
    if re.search(r"workers that bounce on this building|harvest clock", txt):
        out.append("workers that bounce on this building")
    return "; ".join(out)


def numeric_lines(lines):
    """Card lines the planner wrote itself from numbers; everything else is the game's text."""
    return [s for s in (lines or []) if s.startswith("Stat bonus: ")]


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump(path, data, compact):
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(data, f, separators=(",", ":"), ensure_ascii=False)
        else:
            json.dump(data, f, indent=1, ensure_ascii=False)
        f.write("\n")


def is_compact(path):
    with open(path, encoding="utf-8") as f:
        head = f.read(200)
    return "\n" not in head.strip()


def strip(root):
    changed = []
    p = os.path.join(root, "data", "buildings.json")
    if os.path.exists(p):
        B = load(p)
        for rec in B.values():
            txt = " ".join(str(v) for v in (rec.get("extra_loc") or {}).values())
            kw = role_keywords(txt)
            rec["extra_loc"] = {"roles": kw} if kw else None
            for k in ("desc", "build_desc", "upgrade_desc"):
                if k in rec:
                    rec[k] = ""
        dump(p, B, is_compact(p))
        changed.append(p)
    p = os.path.join(root, "data", "characters.json")
    if os.path.exists(p):
        C = load(p)
        for rec in C.values():
            for k in ("flavor", "gameplay", "housing_upgrade_text"):
                rec.pop(k, None)
        dump(p, C, is_compact(p))
        changed.append(p)
    p = os.path.join(root, "data", "harvest_upgrades.json")
    if os.path.exists(p):
        H = load(p)
        for rec in H.values():
            rec.pop("desc", None)
        dump(p, H, is_compact(p))
        changed.append(p)
    p = os.path.join(root, "web", "app", "src", "data", "gamedata.json")
    if os.path.exists(p):
        G = load(p)
        for d in G["buildings"].values():
            d["ability_text"] = role_keywords(d.get("ability_text"))
            d["upgrade_desc"] = None
            for lv in d.get("levels") or []:
                lv["text"] = numeric_lines(lv.get("text"))
        for h in (G.get("harvest_upgrades") or {}).values():
            h["desc"] = None
        G["notes"] = (G.get("notes") or "").rstrip() + (
            "" if "game's own wording" in (G.get("notes") or "") else
            " The game's own wording is not included (tools/strip_game_text.py): ability_text holds only the role"
            " keywords the planner's rules read.")
        dump(p, G, is_compact(p))
        changed.append(p)
    p = os.path.join(root, "web", "app", "src", "data", "appdata.json")
    if os.path.exists(p):
        A = load(p)
        for d in A["buildings"].values():
            d["cards"] = [numeric_lines(c) for c in d.get("cards") or []]
        for c in A.get("characters", {}).values():
            c["flavor"] = None
            c["gameplay"] = None
        for h in A.get("harvestUpgrades", {}).values():
            h["desc"] = None
        dump(p, A, is_compact(p))
        changed.append(p)
    p = os.path.join(root, "data", "loc_en.json")
    if os.path.exists(p):
        os.remove(p)
        changed.append(p + " (deleted)")
    return changed


def check(root):
    """Sentences left in the shipped files (game text), as (file, path, text)."""
    bad = []

    def walk(f, x, path):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(f, v, f"{path}.{k}")
        elif isinstance(x, list):
            for v in x:
                walk(f, v, path + "[]")
        elif isinstance(x, str) and len(x.split()) > 6 and not x.startswith(("Stat bonus: ", "Invalid memory", "ERR ")):
            bad.append((f, path, x[:80]))

    for rel in ("data/buildings.json", "data/characters.json", "data/harvest_upgrades.json",
                "web/app/src/data/gamedata.json", "web/app/src/data/appdata.json"):
        p = os.path.join(root, rel)
        if os.path.exists(p):
            d = load(p)
            for k in ("notes", "note", "generated_by"):
                if isinstance(d, dict):
                    d.pop(k, None)
            walk(rel, d, "")
    if os.path.exists(os.path.join(root, "data", "loc_en.json")):
        bad.append(("data/loc_en.json", "", "localisation dump present"))
    return bad


def main():
    ap = argparse.ArgumentParser(description="Remove the game's own wording from the generated data files.")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--check", action="store_true", help="only report game text left in the files")
    a = ap.parse_args()
    if not a.check:
        for p in strip(a.root):
            print("stripped", os.path.relpath(p, a.root))
    bad = check(a.root)
    for f, path, s in bad[:20]:
        print(f"game text left: {f} {path}: {s}")
    if bad:
        print(f"{len(bad)} strings look like game text")
        sys.exit(1)
    print("no game text left")


if __name__ == "__main__":
    main()
