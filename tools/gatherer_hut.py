#!/usr/bin/env python3
"""Gatherer's Huts in the layout tools (notes/gatherer-hut.md): who works each hut and which way its worker is launched.
Every hut run and every town value is engine-rs's (gatherer.rs, `bxp sim`); this file asks and keeps the answers in
layout.py's CONF opts (staff, hut_aim). Python's own hut runs, hut search and timeline were deleted on 4 Dec.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fdlibm  # noqa: E402
import harvest_sim as hs  # noqa: E402
import layout as lay  # noqa: E402

HUT = hs.HUT


def hut_mode():
    """The hut's aim mode as engine-rs scores it (gatherer.rs HutPlan): "exact" in one-run scoring (helper aim: the
    helper writes LauncherAimDir and the game launches exactly along it, one run), else CONF opts 'hut_aim_mode'
    (default human: the game sets it by hand in launcher mode)."""
    if lay.ONE_RUN.get("on"):
        return "exact"
    return lay.CONF["opts"].get("hut_aim_mode") or "human"


def aim_deg(v):
    return fdlibm.degrees(fdlibm.atan2(v[1], v[0]))


def saved_aim(save, bid):
    """The direction the save records for hut bid (degrees), or None when it has none ((0, 0))."""
    for sb in save["buildings"]:
        if sb["id"] == bid:
            la = sb.get("launcher_aim") or {}
            v = la.get("$items") if isinstance(la, dict) else la
            if v and (abs(v[0]) > 1e-9 or abs(v[1]) > 1e-9):
                return aim_deg(v)
    return None


def staff_of(save, bid):
    """The character working hut bid: CONF opts 'staff', else the save's."""
    st = lay.CONF["opts"].get("staff") or {}
    if bid in st:
        return st[bid]
    for sb in save["buildings"]:
        if sb["id"] == bid:
            return sb.get("worker_char")
    return None


def candidates(save):
    """Characters who can work a hut: unlocked, selectable (layout.available_char), idle."""
    return [c["type"] for c in save["chars"] if lay.available_char(save, c) and c.get("state") == "kIdle"
            and c["type"] not in set((lay.CONF["opts"].get("staff") or {}).values())]


def best_aim(L, tiles, launch, i, char, staff):
    """(degrees, value per hour) of the best direction for the hut at layout index i worked by `char` (gatherer.rs best_aim:
    a 2-degree grid, then 0.5-degree steps), in the hut's aim mode."""
    saved = lay.CONF["opts"]
    lay.CONF["opts"] = {**saved, "staff": staff}
    try:
        a = lay._score_ask("hut_aim", L, tiles, L, launch, hut=i, char=char)
    finally:
        lay.CONF["opts"] = saved
    return a["deg"], a["value"]


def econ(m):
    """What a town makes per hour in gold equivalents (layout.relations metrics): production, XP and build points,
    without the score's rule penalties and structure terms (dead tiles, sites short, lane), which say whether a
    layout follows the rules, not what it earns; they are reported apart."""
    return m.get("v_production", 0.0) + m.get("v_xp", 0.0) + m.get("v_bp", 0.0)


def relations_value(L, tiles, launch, staff=None, hut_aim=None):
    """(econ value, relations) of L with CONF staff / hut_aim set for the call."""
    saved = lay.CONF["opts"]
    lay.CONF["opts"] = {**saved, "staff": {**(saved.get("staff") or {}), **(staff or {})},
                        "hut_aim": {**(saved.get("hut_aim") or {}), **(hut_aim or {})}}
    try:
        rel = lay.relations(L, tiles, launch)
    finally:
        lay.CONF["opts"] = saved
    return econ(rel["metrics"]), rel


def assign_huts(L, tiles, launch, log=print):
    """layout.assign_staff for Gatherer's Huts (built or planned): a hut with no worker gets the idle character who
    makes the town most (relations' production value with them in the hut and out of the harvest), and every staffed
    hut without a direction (CONF hut_aim, else the save's LauncherAimDir) gets best_aim's. The search keeps these
    fixed while it moves buildings; retune_aims() redoes the directions on the final layout. Returns text lines."""
    save = lay.SAVE
    staff = dict(lay.CONF["opts"].get("staff") or {})
    aims = dict(lay.CONF["opts"].get("hut_aim") or {})
    lines = []
    for i, b in enumerate(L):
        if b.type != HUT or b.state == "kScaffold":
            continue
        ch = staff_of(save, b.id) if b.id not in staff else staff[b.id]
        if not ch:
            pool = [c for c in candidates(save) if c not in staff.values()]
            if not pool:
                lines.append(f"Gatherer's Hut #{b.id}: no idle character to work it: it sends nobody")
                continue
            d0 = aims.get(b.id) or best_aim(L, tiles, launch, i, pool[0], staff)[0]
            rows = []
            for c in pool:
                v, _ = relations_value(L, tiles, launch, {**staff, b.id: c}, {**aims, b.id: d0})
                rows.append((v, c))
            rows.sort(reverse=True)
            ch = rows[0][1]
            lines.append(f"Gatherer's Hut #{b.id} ({'planned' if b.planned else 'built'}) worked by {ch} (town value "
                         "with each idle character in it, gold eq./h: " + ", ".join(f"{c} {v:.1f}" for v, c in rows)
                         + f"); {ch} stays home from the harvest")
        staff[b.id] = ch
        if b.id not in aims:
            d = saved_aim(save, b.id)
            if d is None:
                d = best_aim(L, tiles, launch, i, ch, staff)[0]
                lines.append(f"Gatherer's Hut #{b.id}: direction {d:.1f} degrees (best_aim, {hut_mode()} aim)")
            aims[b.id] = d
    lay.configure(staff=staff, hut_aim=aims)
    for line in lines:
        log(line)
    return lines


def retune_aims(L, tiles, log=print):
    """best_aim for every staffed hut on the final layout (the search held the directions fixed); updates CONF
    hut_aim. Returns {id: degrees}."""
    save = lay.SAVE
    aims = dict(lay.CONF["opts"].get("hut_aim") or {})
    out = {}
    for i, b in enumerate(L):
        if b.type != HUT:
            continue
        ch = staff_of(save, b.id)
        if not ch:
            continue
        d, v = best_aim(L, tiles, lay.launch_params(), i, ch, lay.CONF["opts"].get("staff") or {})
        if aims.get(b.id) is None or abs(d - aims[b.id]) > 1e-9:
            log(f"Gatherer's Hut #{b.id} at ({b.x},{b.y}): aim {d:.1f} degrees on the final layout ({hut_mode()} aim, "
                f"{v:.1f} gold eq./h from its own runs)")
        aims[b.id] = out[b.id] = d
    lay.configure(hut_aim=aims)
    return out
