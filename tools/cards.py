"""The building's card text with a level's description numbers filled in (used by the planner and the data builders).

Kept apart from tools/planner.py so the data builders (tools/build_web_data.py, web/app/scripts/build-appdata.py)
need only tools/layout.py. On data stripped of the game's wording (tools/strip_game_text.py) only the lines written
from numbers remain ("Stat bonus: +5 Speed").
"""
import re

import layout

STAT_NAMES = {"kStrength": "Strength", "kDexterity": "Dexterity", "kEndurance": "Endurance", "kSpeed": "Speed",
              "kIntelligence": "Intelligence", "kLeadership": "Leadership"}


def card_text(t, lvl):
    """The building's card text with the level's description numbers filled in."""
    rec = layout.B[t]
    dp = (rec.get("desc_params") or {}).get(f"lvl{lvl}") or {}
    parts = []
    for key in ("desc", "upgrade_desc"):
        s = (rec.get(key) or "").strip()
        if s and s not in parts:
            parts.append(s)
    if not any("{[" in p or len(p) > 30 for p in parts) and dp.get("bonus") and (dp.get("icon") or dp.get("stat_icon")):
        icon = re.sub(r"<icon (\w+)>", r"\1", str(dp.get("icon") or dp.get("stat_icon")))
        parts.append(f"Stat bonus: +{dp['bonus']} {STAT_NAMES.get(icon, icon)}")

    def fill(s):
        s = re.sub(r"\{\[(\w+)\]\}", lambda m: str(dp.get(m.group(1), "?")) if m.group(1) != "or_ngplus" else "", s)
        s = re.sub(r"<sprite name=(\w+)>\s*(?=\1\b)", "", s, flags=re.I)  # "<sprite wheat> Wheat" -> "Wheat"
        s = re.sub(r"<sprite name=(\w+)>", r"\1", s)
        s = re.sub(r"<icon k(\w+)>", r"\1", s)
        s = re.sub(r"<[^>]+>", "", s)
        # numbers the emulator could not produce: drop them rather than show "?"
        s = s.replace("(? / ?)", "").replace(" to ?", "").replace("+? ", "").replace("a +? bonus", "a bonus")
        return re.sub(r"[ \t]+", " ", s).strip()

    return [fill(p) for p in parts]
