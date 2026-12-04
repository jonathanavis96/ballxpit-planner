#!/usr/bin/env python3
"""Gatherer's Hut (kIdleLauncher): what one is worth per hour, where to put it, which way to aim it, who works it.

    python3 tools/gatherer_hut.py [--save data/save.json] [--count 1] [--aim scripted|human] [--hut-aim human|scripted]
                                  [--hours 24] [--json OUT] [--png OUT]
    python3 tools/gatherer_hut.py selftest

How the hut works in the game (notes/gatherer-hut.md has the code references): every 10 / 9 / 8 minutes (level 1-3)
it sends its character out from the hut along a preset direction (BuildingInst.LauncherAimDir, set by aiming in the
game's launcher mode); the worker bounces exactly like a harvest worker and comes home after 10 / 15 / 20 s or when it
bounces on its own hut. Its character stays home from the main harvest, as a Gold Mine's does.

The model (three layers, each used where it is cheap enough):

  hut_runs / hut_proxy   the hut's runs in harvest_sim's mini mode (C core), its direction spread by the hut's aim
                         mode (human: +-6 degrees, set by hand in the game; scripted: the measured +-0.05, once a tool sets it), the
                         tiles' stock sampled from the economy model. Two passes: the first with the stock the town's
                         idle model gives; the second with every tile the hut drains (it takes at least its regrowth)
                         holding only what regrows between the hut's own visits. Gold: a Gold Mine pays its first 100
                         bounces after each main harvest (NumBouncesThisHarvest resets only when a harvest launches),
                         so the hut gets what the main harvest leaves, at most (100 - its bounces) x harvests/h. The
                         Haunted House's and Monastery's first bounces are taken to be used up by the main harvest.
  layout.relations       (the search and Buy next) a staffed hut's income goes into the harvest callback's result as
                         a per-harvest equivalent (per hour / harvests per hour), so economy.evaluate, the drained-tile
                         rule (what the hut takes from a tile the Farms already drain is not extra), the build-first
                         rule and the dead-tile rule treat it like harvest income; the main harvest sees the tiles the
                         hut drains at their drained stock, without the hut's character, with the hut in the way.
  timeline               the independent check: hours of town time second by second in events: tiles regrow, Farms /
                         Lumberyards / houses take at their own timers, the hut runs (physics) at its period, the main
                         harvest (physics, the main aim mode) at harvests per hour; with the hut and without it.

Where and which way (best_hut): every free 2 x 2 spot of the town, every direction 20-160 degrees in 2-degree steps
(the aim is the same clamp as the harvest's, BallPreview.SetAimDirWorker), screened on the hut's own value (first
pass), refined around the best (0.5 degree), then the best few scored by layout.relations against the town without
the hut, for each character who could work it (unlocked, selectable, idle: never the False Messiah). The winner is
checked with the timeline.
"""
import argparse
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import economy  # noqa: E402
import fdlibm  # noqa: E402
import harvest_sim as hs  # noqa: E402
import layout as lay  # noqa: E402

HUT = hs.HUT
AIM_MIN, AIM_MAX = 20.0, 160.0
HUT_AIM = {"human": {"deg": 6.0, "x": 0.0, "dist": "uniform"}, "scripted": {"deg": 0.3, "x": 0.0, "dist": "uniform"}}
SCREEN_RUNS = 6       # hut runs per direction while screening
PROXY_RUNS = 12       # hut runs per pass in the proxy (relations)
NEW_ID = 6000         # ids of huts this tool adds
_AIM_CACHE = {}
_WRAP_CACHE = {}


def nat():
    return lay.B[HUT].get("native") or {}


def build_cost():
    return {k: v for k, v in (lay.B[HUT].get("build_cost") or {}).items() if v}


def aim_vec(deg):
    a = fdlibm.radians(deg)
    return fdlibm.cos(a), fdlibm.sin(a)


def aim_deg(v):
    return fdlibm.degrees(fdlibm.atan2(v[1], v[0]))


def hut_mode():
    """The hut's aim mode: CONF opts 'hut_aim_mode' (default human: the game sets it by hand in launcher mode)."""
    return lay.CONF["opts"].get("hut_aim_mode") or "human"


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


def huts_in(L, bmask, save):
    """[(index, char, aim degrees or None)] for every built, staffed hut in the stage bmask."""
    out = []
    aims = lay.CONF["opts"].get("hut_aim") or {}
    for i, b in enumerate(L):
        if b.type != HUT or not bmask >> i & 1 or b.state == "kScaffold":
            continue
        ch = staff_of(save, b.id)
        if not ch:
            continue
        a = aims.get(b.id)
        if a is None:
            a = saved_aim(save, b.id)
        out.append((i, ch, a))
    return out


# ---------------------------------------------------------------- the hut's runs


def hut_launches(deg, runs, mode, seed=0):
    """Directions (unit vectors) of `runs` runs aimed at deg, spread as the hut's aim mode says (stratified)."""
    spec = HUT_AIM[mode] if isinstance(mode, str) else mode
    return [a for _, a in hs.aim_launches((0.0, aim_vec(deg)), runs, spec, seed, True)]


def limits_b0(field, main_bounces=None):
    """Bounce counts the hut's runs start from: the Haunted House's and the Monastery's limits (the main harvest uses
    their first bounces, unless main_bounces says it did not), Gold Mines from 0 (their budget is applied after)."""
    b0 = {}
    for i, e in enumerate(field.effect):
        if e and e[0] in ("haunt", "monk"):
            lim = int(e[2])
            b0[i] = lim if main_bounces is None else min(lim, int(round(main_bounces[i])))
    return b0


def hut_runs(field, hi, worker, deg, stock_params, runs=PROXY_RUNS, mode="human", speed_mult=1.0, b0=None, seed=0):
    """`runs` hut runs (C core when built), each with its own direction (hut_launches) and the tiles' stock sampled
    from stock_params ({index: (cap, regrow/h, takes/h)}). Returns per-run means: took [n], bounces [n] (this run's
    own, without b0), bp_by [n], gold (Gold Mine rolls at b0), hit_share [n] (share of runs that took from a tile),
    t_end (mean run length), home (share of runs ended on the hut)."""
    P = hs.mini_pack(field, hi, worker, None, speed_mult, b0)
    base = list(P.held)
    draws = hs.StockDraws(seed)
    cx = field.L[hi].centre()[0]
    n = field.n
    took, bnc, bpb, hit = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n
    gold = t_end = home = 0.0
    dirs = hut_launches(deg, runs, mode, seed)
    for k, (ax, ay) in enumerate(dirs):
        P.held = draws.held(stock_params, k, base) if stock_params else base
        r = hs.run(P, cx, ax, ay, seed * 1000 + k)
        for i in range(n):
            took[i] += r[1][i]
            bnc[i] += r[0][i] - P.b0[i]
            bpb[i] += r[2][i]
            if r[1][i]:
                hit[i] += 1
        gold += r[3]
        e = r[6][0]
        t_end += abs(e)
        home += e < 0
    m = float(len(dirs))
    return {"took": [v / m for v in took], "bounces": [v / m for v in bnc], "bp_by": [v / m for v in bpb],
            "hit_share": [v / m for v in hit], "gold": gold / m, "t_end": t_end / m, "home": home / m, "runs": len(dirs)}


def drained_params(stock_params, r, rph):
    """stock_params as the hut leaves them: a tile the hut takes at least its regrowth from (or that idle harvesters
    already drain) holds what grew since the last take, with the hut's visits added to the takes per hour."""
    out = dict(stock_params)
    for i, (cap, g, f) in stock_params.items():
        p = r["hit_share"][i]
        if not p:
            continue
        if f > 0:
            out[i] = (cap, g, f + p * rph)
        elif r["took"][i] * rph >= g:
            out[i] = (cap, g, p * rph)
    return out


def mine_gold_h(field, r, rph, hph, main_bounces):
    """Gold per hour from the hut's Gold Mine bounces: each mine pays (1 + bonus) / 2 + Gold Digger per bounce on its
    first `limit` bounces after a main harvest, and the main harvest has used main_bounces of them."""
    g = 0.0
    for i, e in enumerate(field.effect):
        if not e or e[0] != "mine":
            continue
        bonus, limit, gdig = e[1], e[3], e[4]
        left = max(0.0, limit - (main_bounces[i] if main_bounces else 0.0))
        g += min(r["bounces"][i] * rph, left * hph) * ((1 + int(bonus)) / 2.0 + gdig)
    return g


def hut_proxy(field, hi, worker, deg, stock_params, mode="human", speed_mult=1.0, runs=PROXY_RUNS, seed=0):
    """The hut's steady state (two passes, see the module doc): rph runs per hour, pass 1 and 2 results and the stock
    params the main harvest then sees. Gold is left to hut_income (it needs the main harvest's mine bounces)."""
    T, _ = hs.hut_timing(field.L[hi].lvl)
    rph = 3600.0 / T
    b0 = limits_b0(field)
    r1 = hut_runs(field, hi, worker, deg, stock_params, runs, mode, speed_mult, b0, seed)
    sp2 = drained_params(stock_params, r1, rph)
    r2 = hut_runs(field, hi, worker, deg, sp2, runs, mode, speed_mult, b0, seed + 1)
    return {"rph": rph, "pass1": r1, "pass2": r2, "stock_params": sp2}


def hut_income(field, px, hph, main_bounces=None):
    """Per hour from a hut_proxy result: collected {res}, took [n], bounces [n], bp_by [n], bp, gold."""
    r, rph = px["pass2"], px["rph"]
    coll = {}
    for i in range(field.n):
        if r["took"][i] and field.res[i]:
            coll[field.res[i]] = coll.get(field.res[i], 0.0) + r["took"][i] * rph
    return {"collected": coll, "took": [v * rph for v in r["took"]], "bounces": [v * rph for v in r["bounces"]],
            "bp_by": [v * rph for v in r["bp_by"]], "bp": sum(r["bp_by"]) * rph,
            "gold": mine_gold_h(field, r, rph, hph, main_bounces), "rph": rph, "t_end": r["t_end"], "home": r["home"]}


def hut_value(V, field, inc, stock_params):
    """Gold equivalents per hour of a hut_income, without what it takes from tiles the idle harvesters already drain
    (economy's F2 rule: that is theirs anyway)."""
    v = V.get("kGold", 1.0) * inc["gold"] + V["bp"] * inc["bp"]
    return v + sum(V.get(r, 0.0) * u for r, u in collected_extra(field, inc, stock_params).items())


def collected_extra(field, inc, stock_params):
    """{res: units per hour} the hut takes from tiles no idle harvester drains."""
    out = {}
    for i, u in enumerate(inc["took"]):
        if u and field.res[i] and not (i in stock_params and stock_params[i][2]):
            out[field.res[i]] = out.get(field.res[i], 0.0) + u
    return out


# ---------------------------------------------------------------- inside layout.relations


def wrap_harvest(L, tiles, bmask, fn, save, ident=None):
    """layout.harvest_fn's callback with the stage's staffed huts added (see the module doc): fn(stock_params) is the
    main harvest; the hut runs first, the main harvest then sees the tiles it drains drained, and the hut's income
    is added as a per-harvest equivalent. A hut without a recorded direction gets best_aim's (cached). ident() is
    what fn depends on beyond the stage and stock_params (the main launch: position, direction, worker order, aim
    spread, runs); it is part of the cache key, so another launch never reuses this one's result."""
    huts = huts_in(L, bmask, save)
    if not huts or fn is None:
        return fn

    def wrapped(stock_params):
        key = (ident() if ident else id(fn),
               tuple((b.id, b.type, b.x, b.y, b.rot, b.lvl, b.state) for i, b in enumerate(L) if bmask >> i & 1),
               tuple(huts), tuple(sorted(stock_params.items())), hut_mode(), id(save),
               tuple(sorted((lay.CONF["opts"].get("staff") or {}).items())),
               tuple(sorted(economy.opts_with(lay.CONF["opts"]).items(), key=lambda kv: kv[0])).__repr__(),
               lay.aim_mode(), bool(lay.CONF["opts"].get("check_runs")))
        hit = _WRAP_CACHE.get(key)
        if hit is not None:
            return hit
        o = economy.opts_with(lay.CONF["opts"])
        hph = o["harvests_per_hour"]
        field = hs.Field(L, tiles, save, stage_mask=bmask, opts={"staff": lay.CONF["opts"].get("staff")})
        _, sm = hs.town_bonuses(L, bmask)
        sp = dict(stock_params)
        pxs = []
        for hi, ch, deg in huts:
            w = hs.worker_of(save, ch)
            if deg is None:
                deg = best_aim(field, hi, w, sp, speed_mult=sm)[0]
            px = hut_proxy(field, hi, w, deg, sp, hut_mode(), sm)
            pxs.append((hi, ch, deg, px))
            sp = px["stock_params"]
        r = merge_huts(field, fn(sp), [(L[hi].id, ch, deg, px) for hi, ch, deg, px in pxs], hph)
        if len(_WRAP_CACHE) > 2000:
            _WRAP_CACHE.clear()
        _WRAP_CACHE[key] = r
        return r
    return wrapped


def merge_huts(field, main, huts, hph):
    """The main harvest's result `main` with each hut's income [(id, char, aim, hut_proxy)] added per harvest. A Gold
    Mine pays for its first `limit` bounces after a harvest, shared: the main harvest uses its bounces first, then
    each hut in turn uses what the ones before it left."""
    r = dict(main)
    n = field.n
    main_b = r.get("bounces")
    r["bounces"] = list(main_b) if main_b else [0.0] * n
    r["took"] = list(r.get("took") or [0.0] * n)
    r["bp_by"] = list(r.get("bp_by") or [0.0] * n)
    r["collected"] = dict(r["collected"])
    r["huts"] = []
    for hid, ch, deg, px in huts:
        inc = hut_income(field, px, hph, r["bounces"])   # the bounces so far: main harvest, then the huts before
        for i in range(n):
            r["took"][i] += inc["took"][i] / hph
            r["bounces"][i] += inc["bounces"][i] / hph
            r["bp_by"][i] += inc["bp_by"][i] / hph
        for res, u in inc["collected"].items():
            r["collected"][res] = r["collected"].get(res, 0.0) + u / hph
        r["gold"] += inc["gold"] / hph
        r["bp"] += inc["bp"] / hph
        r["huts"].append({"id": hid, "char": ch, "aim": deg, "per_hour": {
            **{economy.RES_NAME[k]: round(v, 2) for k, v in inc["collected"].items()},
            "gold": round(inc["gold"], 2), "bp": round(inc["bp"], 2)}, "runs_h": inc["rph"],
            "run_s": round(inc["t_end"], 2), "home_share": round(inc["home"], 2)})
    return r


# ---------------------------------------------------------------- where and which way


MAX_DISPLACE = 4      # one-tile buildings a new hut may push aside (Buy next allows 3: the 3 Dec town has no 2 x 2
#                       spot with fewer than 4 one-tile buildings in it and none with only those and free cells)


def free_spots(L, tiles):
    return [(x, y) for x, y, d in placements(L, tiles, 0)]


def placements(L, tiles, max_disp=MAX_DISPLACE):
    """[(x, y, ids of the one-tile buildings in the way)] for a 2 x 2 hut: every cell owned, anything in the way a
    built (kNormal) one-tile building, at most max_disp of them (place() moves them to the nearest free cells)."""
    occ = {}
    for b in L:
        if not b.planned:
            for c in b.cells():
                occ[c] = b
    out = []
    for (x, y) in sorted(tiles, key=lambda c: (c[1], c[0])):
        cs = ((x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1))
        if not all(c in tiles for c in cs):
            continue
        over = {occ[c].id: occ[c] for c in cs if c in occ}
        if all(len(b.cells()) == 1 and b.state == "kNormal" for b in over.values()) and len(over) <= max_disp:
            out.append((x, y, tuple(sorted(over))))
    return out


def place(L, tiles, x, y, disp, bid, lvl=0):
    """(L with the hut at (x, y) and the buildings `disp` moved to the nearest free cells (Manhattan distance from
    where they stood, then lowest y, then x; Buy next's rule), the moves) or (None, None) when there is no room."""
    L2 = with_hut(L, x, y, bid, lvl)
    hut = set(L2[-1].cells())
    occ = {c for b in L2 if not b.planned and b.id not in disp for c in b.cells()}
    free = sorted((c for c in tiles if c not in occ), key=lambda c: (c[1], c[0]))
    moves = []
    for b in L2:
        if b.id not in disp:
            continue
        best = None
        for c in free:
            if c in occ or c in hut:
                continue
            d = abs(c[0] - b.x) + abs(c[1] - b.y)
            if best is None or d < best[0]:
                best = (d, c)
        if best is None:
            return None, None
        occ.add(best[1])
        moves.append({"id": b.id, "type": b.type, "from": [b.x, b.y], "to": list(best[1])})
        b.x, b.y = best[1]
    return L2, moves


def screen_value(V, field, r, rph, stock_params, hph, main_b):
    inc = {"took": [v * rph for v in r["took"]], "bounces": [v * rph for v in r["bounces"]],
           "bp": sum(r["bp_by"]) * rph}
    inc["gold"] = mine_gold_h(field, r, rph, hph, main_b)
    return hut_value(V, field, inc, stock_params)


def aim_grid(step=2.0, lo=AIM_MIN, hi=AIM_MAX):
    k = int(round((hi - lo) / step))
    return [lo + j * (hi - lo) / k for j in range(k + 1)]


def best_aim(field, hi, worker, stock_params, speed_mult=1.0, V=None, main_b=None, mode=None, runs=SCREEN_RUNS,
             step=2.0, refine=True):
    """(degrees, value/h) of the best direction for the hut at hi: the 2-degree grid, then +-1.5 in 0.5 steps around
    the best; scored on the hut's own two-pass value (hut_proxy's passes, SCREEN_RUNS runs each) in the hut's aim mode.
    Cached on the town's geometry."""
    V = V or lay.values()[0]
    mode = mode or hut_mode()
    hph = economy.opts_with(lay.CONF["opts"])["harvests_per_hour"]
    key = (tuple((b.id, b.type, b.x, b.y, b.rot, b.lvl, b.state) for i, b in enumerate(field.L)
                 if field.kind[i] is not None), hi, worker["char"], tuple(sorted(stock_params.items())), speed_mult,
           mode, runs, step, refine, tuple(sorted(V.items())), tuple(main_b or ()))
    if key in _AIM_CACHE:
        return _AIM_CACHE[key]
    rph = 3600.0 / hs.hut_timing(field.L[hi].lvl)[0]
    b0 = limits_b0(field)

    def val(d):
        # both passes: a first pass alone sees full tiles at every run and overrates a direction that empties them
        r1 = hut_runs(field, hi, worker, d, stock_params, runs, mode, speed_mult, b0)
        r2 = hut_runs(field, hi, worker, d, drained_params(stock_params, r1, rph), runs, mode, speed_mult, b0, 1)
        return screen_value(V, field, r2, rph, stock_params, hph, main_b)
    scored = [(val(d), d) for d in aim_grid(step)]
    best_v, best_d = max(scored)
    if refine:
        for d in (best_d + o for o in (-1.5, -1.0, -0.5, 0.5, 1.0, 1.5)):
            if AIM_MIN <= d <= AIM_MAX:
                v = val(d)
                if v > best_v:
                    best_v, best_d = v, d
    if len(_AIM_CACHE) > 5000:
        _AIM_CACHE.clear()
    _AIM_CACHE[key] = (best_d, best_v)
    return best_d, best_v


def candidates(save):
    """Characters who can work a hut: unlocked, selectable (layout.available_char), idle."""
    return [c["type"] for c in save["chars"] if lay.available_char(save, c) and c.get("state") == "kIdle"
            and c["type"] not in set((lay.CONF["opts"].get("staff") or {}).values())]


def with_hut(L, x, y, bid, lvl=0):
    L2 = [b.copy() for b in L]
    L2.append(lay.Bld(bid, HUT, x, y, 0, lvl))
    return L2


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


TUNE_DX = (-0.5, -0.25, 0.0, 0.25, 0.5)   # main launch re-tune: x in tiles ...
TUNE_DA = (-4.0, -2.0, 0.0, 2.0, 4.0)     # ... and aim in degrees around the launch given


def tune_launch(L, tiles, launch, staff=None, hut_aim=None):
    """(econ value, launch, relations) of the best main launch on a small grid around `launch` (TUNE_DX x TUNE_DA,
    aim kept in 20-160 degrees): a hut or a moved tile can stand in the old lane, and the helper aims the harvest
    wherever the plan says, so every candidate and the town it is compared with get the same re-tune."""
    x0, (ax, ay) = launch[0], launch[1]
    a0 = aim_deg((ax, ay))
    best = None
    for dx in TUNE_DX:
        for da in TUNE_DA:
            a = min(AIM_MAX, max(AIM_MIN, a0 + da))
            ln = (x0 + dx * lay.TILE, aim_vec(a)) + tuple(launch[2:])
            v, rel = relations_value(L, tiles, ln, staff, hut_aim)
            if best is None or v > best[0]:
                best = (v, ln, rel)
    return best


def best_hut(L, tiles, launch, save, bid=NEW_ID, lvl=0, top_spots=8, top_final=4, log=print, max_disp=None):
    """Search a spot, a direction and a character for one new hut in town L. Returns the ranked finalists:
    [{x, y, aim, char, gain_h (relations value with the hut minus without), hut {per hour}, value, rel}]."""
    V = lay.values()[0]
    bmask = sum(1 << i for i, b in enumerate(L) if not b.planned)
    sp = hs.stock_model(L, tiles)
    base_v, base_ln, rel0 = tune_launch(L, tiles, launch)
    hv = rel0.get("harvest")
    log(f"town without the hut: {base_v:.1f} gold eq./h (production, XP, build points) at the re-tuned main launch "
        f"x {base_ln[0]:.3f}, {aim_deg(base_ln[1]):.1f} deg")
    chars = candidates(save)
    if not chars:
        log("no idle character can work a Gatherer's Hut")
        return []
    # screen with the character whose run upgrades suit a hut best is not known yet: screen with the first idle one
    # in worker order (speed and pickup matter little to where the path goes), the characters are compared after
    order = save.get("char_worker_order") or []
    chars.sort(key=lambda c: order.index(c) if c in order else 99)
    w0 = hs.worker_of(save, chars[0])
    spots = placements(L, tiles, MAX_DISPLACE if max_disp is None else max_disp)
    log(f"{len(spots)} 2x2 spots ({sum(1 for s_ in spots if not s_[2])} free, the rest pushing up to {MAX_DISPLACE} "
        f"one-tile buildings aside), {len(aim_grid())} directions each ({hut_mode()} aim), screening with {chars[0]}")
    rows = []
    for (x, y, disp) in spots:
        L2, moves = place(L, tiles, x, y, disp, bid, lvl)
        if L2 is None:
            continue
        field = hs.Field(L2, tiles, save, stage_mask=bmask | 1 << (len(L2) - 1),
                         opts={"staff": lay.CONF["opts"].get("staff")})
        hb = None
        if hv:
            hb = list(hv["bounces"]) + [0.0]
        _, smult = hs.town_bonuses(L2)
        d, v = best_aim(field, len(L2) - 1, w0, sp, smult, V, hb)
        rows.append((v, x, y, d, disp))
    rows.sort(reverse=True)
    log("best spots by the hut's own value: " + ", ".join(f"({x},{y}) {d:.1f} deg {v:.1f}/h" + (
        f" moving {len(disp)}" if disp else "") for v, x, y, d, disp in rows[:top_spots]))
    fin = []
    m0 = rel0["metrics"]
    for v, x, y, d, disp in rows[:top_spots]:
        L2, moves = place(L, tiles, x, y, disp, bid, lvl)
        _, ln, _ = tune_launch(L2, tiles, base_ln, {bid: chars[0]}, {bid: d})
        for ch in chars:
            gv, rel = relations_value(L2, tiles, ln, {bid: ch}, {bid: d})
            m = rel["metrics"]
            fin.append({"x": x, "y": y, "aim": d, "char": ch, "gain_h": gv - base_v, "value": gv, "screen": v,
                        "moves": moves, "layout": L2, "launch": ln, "base_launch": base_ln,
                        "score_gain_h": m["value"] - m0["value"],
                        "dead_tiles": (m0.get("dead_tiles"), m.get("dead_tiles")),
                        "main_harvest": (m0.get("harvest"), m.get("harvest")),
                        "hut": (rel.get("harvest") or {}).get("huts", [{}])[0].get("per_hour"), "rel": rel})
    fin.sort(key=lambda r: -r["gain_h"])
    return fin[:top_final] if top_final else fin


# ---------------------------------------------------------------- the layout search (tools/layout.py)


def _stage_of(L, i):
    return sum(1 << j for j, b in enumerate(L) if not b.planned or (L[i].planned and j == i)) | (1 << i)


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
        bm = _stage_of(L, i)
        field = hs.Field(L, tiles, save, stage_mask=bm, opts={"staff": staff})
        sp = hs.stock_model(L, tiles, bm if b.planned else None)
        _, smult = hs.town_bonuses(L, bm)
        ch = staff_of(save, b.id) if b.id not in staff else staff[b.id]
        if not ch:
            pool = [c for c in candidates(save) if c not in staff.values()]
            if not pool:
                lines.append(f"Gatherer's Hut #{b.id}: no idle character to work it: it sends nobody")
                continue
            d0 = aims.get(b.id) or best_aim(field, i, hs.worker_of(save, pool[0]), sp, smult)[0]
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
                d = best_aim(field, i, hs.worker_of(save, ch), sp, smult)[0]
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
        bm = _stage_of(L, i)
        field = hs.Field(L, tiles, save, stage_mask=bm, opts={"staff": lay.CONF["opts"].get("staff")})
        _, smult = hs.town_bonuses(L, bm)
        d, v = best_aim(field, i, hs.worker_of(save, ch), hs.stock_model(L, tiles, bm if b.planned else None), smult)
        if aims.get(b.id) is None or abs(d - aims[b.id]) > 1e-9:
            log(f"Gatherer's Hut #{b.id} at ({b.x},{b.y}): aim {d:.1f} degrees on the final layout ({hut_mode()} aim, "
                f"{v:.1f} gold eq./h from its own runs)")
        aims[b.id] = out[b.id] = d
    lay.configure(hut_aim=aims)
    return out


# ---------------------------------------------------------------- the timeline (independent check)


def _advance(held, timer, tiles, dt):
    for i, (res, tgt, cap) in tiles.items():
        if held[i] >= cap:
            continue
        tot = timer[i] + dt
        g = int(tot // tgt)
        if held[i] + g >= cap:
            held[i] = cap
            timer[i] = 0
        else:
            held[i] += g
            timer[i] = tot - g * tgt


def timeline(L, tiles, save, launch, huts=(), hours=24.0, warm=2.0, seed=0, main_mode=None, hut_mode_=None):
    """Simulate `warm` + `hours` hours of town time (see the module doc). huts: [(index in L, char, aim degrees)].
    Returns per hour over the measured hours: {source: {res: units, 'gold', 'bp'}} for 'main', 'hut' and 'idle',
    and 'harvests', 'hut_runs'. The main harvest's crew leaves the huts' characters home."""
    bmask = sum(1 << i for i, b in enumerate(L) if not b.planned)
    staff = dict(lay.CONF["opts"].get("staff") or {})
    for hi, ch, _ in huts:
        staff[L[hi].id] = ch
    saved = lay.CONF["opts"]
    lay.CONF["opts"] = {**saved, "staff": staff}
    try:
        field = hs.Field(L, tiles, save, stage_mask=bmask, opts={"staff": staff})
        crew = lay.stage_crew(L, bmask, launch)
        tdef, harv = hs.idle_plan(L, save, bmask)
    finally:
        lay.CONF["opts"] = saved
    ce, smult = hs.town_bonuses(L, bmask)
    hph = economy.opts_with(lay.CONF["opts"])["harvests_per_hour"]
    by_id = {b["id"]: b for b in save["buildings"]}
    held, timer = {}, {}
    for i, (res, tgt, cap) in tdef.items():
        sb = by_id.get(L[i].id) or {}
        held[i] = min(cap, (sb.get("held_resources") or {}).get(res, cap) if sb else cap)
        timer[i] = int(sb.get("cur_task_secs") or 0)
    events = []
    end = int((warm + hours) * 3600)
    for (i, res, s, tgt, reach) in harv:
        t0 = tgt - int((by_id.get(L[i].id) or {}).get("cur_task_secs") or 0) % tgt
        events += [(t, 1, i) for t in range(max(t0, 1), end + 1, tgt)]
    gap = int(round(3600.0 / hph)) if hph > 0 else end + 1
    events += [(t, 0, -1) for t in range(gap // 2, end + 1, gap)]
    for k, (hi, ch, deg) in enumerate(huts):
        T = hs.hut_timing(L[hi].lvl)[0]
        events += [(t, 2, k) for t in range(T, end + 1, T)]
    events.sort()
    hmap = {h[0]: h for h in harv}
    rnd = random.Random(seed * 7919 + 101)
    main_spec = lay.aim_spec_of(main_mode)
    hspec = HUT_AIM[hut_mode_ or hut_mode()]
    Pm = hs.pack(field, crew, None, ce, smult)
    Ph = [(hs.mini_pack(field, hi, hs.worker_of(save, ch), None, smult), hi, deg) for hi, ch, deg in huts]
    counters = [0] * field.n
    need = list(Pm.need)
    acc = {s: {} for s in ("main", "hut", "idle")}
    n_main = n_hut = 0
    now = 0
    wstart = int(warm * 3600)

    def add(src, key, v):
        if now > wstart and v:
            acc[src][key] = acc[src].get(key, 0.0) + v

    def apply(src, r):
        for i in range(field.n):
            if r[1][i]:
                held[i] = max(0, held[i] - r[1][i])
                add(src, field.res[i], r[1][i])
            if r[2][i] and need[i] > 0:
                got = min(r[2][i], need[i])
                need[i] -= got
                add(src, "bp", got)
        add(src, "kGold", r[3])
    for t, kind, arg in events:
        _advance(held, timer, tdef, t - now)
        now = t
        if kind == 1:
            _, res, s, tgt, reach = hmap[arg]
            for j in reach:
                if tdef[j][0] == res and held[j] >= 1:
                    a = s if s < held[j] else held[j]
                    held[j] -= a
                    add("idle", res, a)
        elif kind == 0:
            ln = hs.aim_launches((launch[0], launch[1]), 1, main_spec, rnd.randrange(1 << 30), False)[0]
            Pm.held = [held.get(i, Pm.held[i]) for i in range(field.n)]
            r = hs.run(Pm, ln[0], ln[1][0], ln[1][1], rnd.randrange(1 << 30))
            apply("main", r)
            counters = list(r[0])
            n_main += now > wstart
        else:
            P, hi, deg = Ph[arg]
            a = fdlibm.radians(deg + hspec["deg"] * (2 * rnd.random() - 1))
            P.held = [held.get(i, P.held[i]) for i in range(field.n)]
            P.b0 = list(counters)
            P._cargs = None
            r = hs.run(P, L[hi].centre()[0], fdlibm.cos(a), fdlibm.sin(a), rnd.randrange(1 << 30))
            apply("hut", r)
            counters = list(r[0])
            n_hut += now > wstart
    out = {s: {k: v / hours for k, v in d.items()} for s, d in acc.items()}
    out["harvests"], out["hut_runs"] = n_main, n_hut
    return out


def buy_rows(huts, V):
    """Buy next rows (tools/buy_next.py's shape, PR #13) for the huts report() placed: kind 'build', the cost and its
    worth at the values V, gain_h = the independent check's gain (gold equivalents made per hour), payback_h."""
    rows = []
    cost = build_cost()
    cge = sum(V.get(k, 0.0) * v for k, v in cost.items())
    for k, h in enumerate(huts):
        g = h.get("check_gain_h")
        mv = "; ".join(f"{lay.B[m['type']]['name']} #{m['id']} ({m['from'][0]},{m['from'][1]}) -> "
                       f"({m['to'][0]},{m['to'][1]})" for m in h.get("moves") or [])
        rows.append({"key": f"build:{HUT}" + (f":{k + 1}" if k else ""), "kind": "build", "type": HUT,
                     "name": lay.B[HUT]["name"], "cost": cost, "cost_ge": cge, "gain_h": g,
                     "payback_h": cge / g if g and g > 0 else None, "place": [h["x"], h["y"], 0],
                     "moves": h.get("moves") or [], "staff": h["char"], "hut_aim": h["aim"],
                     "launch": [h["launch"][0], list(h["launch"][1])], "skip": "does not pay" if h.get("rejected")
                     else None,
                     "label": f"Build {lay.B[HUT]['name']} {'#' + str(k + 1) + ' ' if k else ''}at ({h['x']},{h['y']}), "
                              f"aim {h['aim']:.1f} degrees, worked by {h['char']}" + (f" (move {mv})" if mv else "")})
    return rows


def main_only(mh, hut_h):
    """A relations metrics 'harvest' (per harvest, the huts' income folded in) without the huts' share."""
    hph = economy.opts_with(lay.CONF["opts"])["harvests_per_hour"]
    hut_h = dict(hut_h or {})
    hut_h["build_pts"] = hut_h.pop("bp", 0.0)
    return {k: v - hut_h.get(k, 0.0) / hph for k, v in (mh or {}).items()}


def merged_hut_h(rel):
    """The huts' per-hour income in a relations result, summed over huts (keys as hut_income's per_hour)."""
    out = {}
    for h in (rel.get("harvest") or {}).get("huts") or []:
        for k, v in (h.get("per_hour") or {}).items():
            out[k] = out.get(k, 0.0) + v
    return out


def fmt_h(mh):
    return ", ".join(f"{k} {v:.1f}" for k, v in sorted((mh or {}).items()))


def per_hour_text(d):
    keys = (("kGold", "gold"), ("kStone", "stone"), ("kWheat", "wheat"), ("kWood", "wood"), ("bp", "build points"))
    return ", ".join(f"{name} {d.get(k, 0.0):.1f}" for k, name in keys)


def value_of(V, d):
    return sum(V.get(k, 0.0) * v for k, v in d.items() if k != "bp") + V["bp"] * d.get("bp", 0.0)


# ---------------------------------------------------------------- CLI


def report(a):
    lay.load_save(a.save)
    save = lay.SAVE
    lay.configure(aim=a.aim, hut_aim_mode=a.hut_aim)
    L, tiles, launch = lay.town_from_save(), lay.owned_tiles(), lay.launch_params()
    V = lay.values()[0]
    out = {"save": os.path.abspath(a.save), "aim": a.aim, "hut_aim": a.hut_aim, "huts": []}
    print(f"save {a.save}; main harvest aim {a.aim}, hut aim {a.hut_aim}; values (gold eq.): "
          + ", ".join(f"{k} {v:.2f}" for k, v in sorted(V.items())))
    T, length = hs.hut_timing(a.lvl)
    print(f"Gatherer's Hut level {a.lvl + 1}: a run every {T // 60} min, {length:g} s long; costs "
          + ", ".join(f"{v} {economy.RES_NAME[k]}" for k, v in build_cost().items()))
    huts = []
    for k in range(a.count):
        bid = NEW_ID + k
        fin = best_hut(L, tiles, launch, save, bid, a.lvl, a.top_spots, max_disp=a.max_displace, top_final=0)
        if not fin:
            break
        # the main harvest is chaotic (a moved tile or a hut in the lane changes every path after it), so the pick is
        # made on the layout's independent check (layout.checking: 64 harvests, seed 7) among the best few
        with lay.checking():
            cb, _ = relations_value(L, tiles, fin[0]["base_launch"])
            seen = set()
            short = []
            for r in fin:
                k2 = (r["x"], r["y"], r["char"])
                if k2 in seen:
                    continue
                seen.add(k2)
                cv, crel = relations_value(r["layout"], tiles, r["launch"], {bid: r["char"]}, {bid: r["aim"]})
                r["check_gain_h"] = cv - cb
                r["check_harvest"] = (None, crel["metrics"].get("harvest"))
                r["hut"] = (crel.get("harvest") or {}).get("huts", [{}])[0].get("per_hour")
                short.append(r)
                if len(short) >= a.check_top:
                    break
            r0 = lay.relations(L, tiles, fin[0]["base_launch"])
        for r in short:
            r["check_harvest"] = (r0["metrics"].get("harvest"), r["check_harvest"][1])
        short.sort(key=lambda r: -r["check_gain_h"])
        fin = short
        best = fin[0]
        mv = "; ".join(f"move {lay.B[m['type']]['name']} #{m['id']} ({m['from'][0]},{m['from'][1]}) -> "
                       f"({m['to'][0]},{m['to'][1]})" for m in best["moves"])
        print(f"\nhut {k + 1}: build at ({best['x']},{best['y']}){' after: ' + mv if mv else ''}, aim "
              f"{best['aim']:.1f} degrees, worked by {best['char']}: {best['check_gain_h']:+.1f} gold eq./h made "
              f"(check, 64 harvests; the search's 8: {best['gain_h']:+.1f}) "
              f"({a.aim} main aim, main launch re-tuned to x {best['launch'][0]:.3f}, "
              f"{aim_deg(best['launch'][1]):.1f} deg); the hut's own runs per hour (model): {best['hut']}; "
              f"layout score {best['score_gain_h']:+.1f} (dead tiles {best['dead_tiles'][0]} -> "
              f"{best['dead_tiles'][1]})")
        mh0, mh1 = best["check_harvest"]
        print(f"   main harvest, per harvest (check, 64 harvests): {fmt_h(mh0)} without the hut; "
              f"{fmt_h(main_only(mh1, best['hut']))} with it")
        for r in fin[1:]:
            print(f"   next: ({r['x']},{r['y']}) {r['aim']:.1f} deg {r['char']}"
                  f"{' moving ' + str(len(r['moves'])) if r['moves'] else ''}: {r['check_gain_h']:+.1f}/h (check)")
        if best["check_gain_h"] <= 0:
            print(f"   hut {k + 1} does not pay in this town: not built (the timeline below leaves it out)")
            out["huts"].append({**{k2: v for k2, v in best.items() if k2 not in ("rel", "layout")}, "rejected": True})
            break
        L = best["layout"]
        launch = best["launch"]
        huts.append((len(L) - 1, best["char"], best["aim"]))
        lay.configure(staff={**(lay.CONF["opts"].get("staff") or {}), bid: best["char"]},
                      hut_aim={**(lay.CONF["opts"].get("hut_aim") or {}), bid: best["aim"]})
        out["huts"].append({k2: v for k2, v in best.items() if k2 not in ("rel", "layout")})
    out["buy"] = buy_rows(out["huts"], V)
    if not huts:
        return out
    # the hut against the same town with the same moves and no hut (the moves alone can help: a tile pushed into a
    # Farm's range), each at its own re-tuned launch, on the independent check
    L0 = [b for b in L if not (b.type == HUT and b.id >= NEW_ID)]
    saved_opts = lay.CONF["opts"]
    lay.CONF["opts"] = {**saved_opts, "staff": {k2: v for k2, v in (saved_opts.get("staff") or {}).items()
                                                if k2 < NEW_ID}}
    try:
        _, ln0, _ = tune_launch(L0, tiles, out["huts"][0]["base_launch"])
        with lay.checking():
            v_now, _ = relations_value(lay.town_from_save(), tiles, out["huts"][0]["base_launch"])
            v_moves, rel_m = relations_value(L0, tiles, ln0)
            # the hut(s) built with nobody in them, at the huts' launch: the building's own effect on the harvest
            v_empty, rel_e = relations_value(L, tiles, launch)
    finally:
        lay.CONF["opts"] = saved_opts
    with lay.checking():
        v_hut, rel_h = relations_value(L, tiles, launch)
    print(f"\ncheck (64 harvests, {a.aim} main aim), gold eq. made per hour: town now {v_now:.1f}; the same moves "
          f"without a hut {v_moves:.1f} ({v_moves - v_now:+.1f}, main launch x {ln0[0]:.3f}, "
          f"{aim_deg(ln0[1]):.1f} deg); with the hut(s) {v_hut:.1f} (the hut(s) {v_hut - v_moves:+.1f})")
    print(f"  of which the hut building(s) with nobody in them {v_empty - v_moves:+.1f} (it stands in the harvest's "
          f"lane and on its paths), the worker(s) {v_hut - v_empty:+.1f} (the runs, minus the character's absence "
          "from the harvest)")
    mh_h = main_only(rel_h['metrics'].get('harvest'), merged_hut_h(rel_h))
    mh_e = rel_e["metrics"].get("harvest") or {}
    print(f"  main harvest per harvest: moves only {fmt_h(rel_m['metrics'].get('harvest'))}; hut(s) empty "
          f"{fmt_h(mh_e)}; hut(s) worked {fmt_h(mh_h)} (the character's absence: "
          f"{fmt_h({k: mh_h.get(k, 0.0) - v for k, v in mh_e.items()})})")
    out["check"] = {"now": v_now, "moves_only": v_moves, "huts_empty": v_empty, "with_huts": v_hut,
                    "moves_launch": ln0, "main_moves_only": rel_m["metrics"].get("harvest"), "main_huts_empty": mh_e,
                    "main_huts_worked": mh_h}
    # the independent check: the timeline with the huts and without them (same moves), each at its re-tuned launch
    seeds = range(a.seeds)
    with_ = [timeline(L, tiles, save, launch, huts, a.hours, seed=s) for s in seeds]
    without = [timeline(L0, tiles, save, ln0, (), a.hours, seed=s) for s in seeds]

    def mean(rows, src):
        keys = {k for r in rows for k in r[src]}
        return {k: sum(r[src].get(k, 0.0) for r in rows) / len(rows) for k in keys}
    hut_h, main1, main0 = mean(with_, "hut"), mean(with_, "main"), mean(without, "main")
    idle1, idle0 = mean(with_, "idle"), mean(without, "idle")
    tot1 = {k: main1.get(k, 0) + hut_h.get(k, 0) + idle1.get(k, 0) for k in set(main1) | set(hut_h) | set(idle1)}
    tot0 = {k: main0.get(k, 0) + idle0.get(k, 0) for k in set(main0) | set(idle0)}
    d_main = {k: main1.get(k, 0) - main0.get(k, 0) for k in set(main1) | set(main0)}
    d_idle = {k: idle1.get(k, 0) - idle0.get(k, 0) for k in set(idle1) | set(idle0)}
    d_tot = {k: tot1.get(k, 0) - tot0.get(k, 0) for k in set(tot1) | set(tot0)}
    print(f"\ntimeline, the hut(s) against the same moves without them ({a.seeds} x {a.hours:g} h of town time, "
          f"{with_[0]['harvests']} harvests and "
          f"{with_[0]['hut_runs']} hut runs each; main aim {a.aim}, hut aim {a.hut_aim}):")
    print(f"  the hut's own runs, per hour: {per_hour_text(hut_h)}")
    print(f"  main harvest change, per hour: {per_hour_text(d_main)} (its character stays home, the hut drains "
          "tiles and stands in the way)")
    print(f"  Farms/houses change, per hour: {per_hour_text(d_idle)}")
    print(f"  town total change, per hour: {per_hour_text(d_tot)} = {value_of(V, d_tot):+.1f} gold eq./h")
    pay = sum(V.get(k, 0) * v for k, v in build_cost().items())
    vt = value_of(V, d_tot)
    print(f"  build cost {pay:.1f} gold eq.: pays back in {pay / vt:.1f} h" if vt > 0 else "  it does not pay back")
    out["timeline"] = {"hut": hut_h, "main_change": d_main, "idle_change": d_idle, "total_change": d_tot,
                       "value_change": vt, "cost_ge": pay, "hours": a.hours, "seeds": a.seeds}
    if a.png:
        draw(L, tiles, save, huts, a.png)
        print("wrote", a.png)
    return out


def draw(L, tiles, save, huts, path):
    bmask = sum(1 << i for i, b in enumerate(L) if not b.planned)
    field = hs.Field(L, tiles, save, stage_mask=bmask, opts={"staff": lay.CONF["opts"].get("staff")})
    hi, ch, deg = huts[0]
    res = hs.mini_harvest(field, hi, hs.worker_of(save, ch), aim_vec(deg), trace=True)
    hs.draw(field, res, path, tiles, f"Gatherer's Hut at ({L[hi].x},{L[hi].y}), {deg:.1f} deg, {ch}")


def wrap_cache_check(L2, tiles, launch, ch):
    """(good, msg): with a staffed hut, a second main launch (another direction, then another worker order) must not
    reuse the first launch's cached harvest (Codex P1 on PR #23)."""
    saved = lay.CONF["opts"]
    lay.CONF["opts"] = {**saved, "staff": {NEW_ID: ch}, "hut_aim": {NEW_ID: 90.0}}
    try:
        bmask = sum(1 << i for i in range(len(L2)))
        sp = hs.stock_model(L2, tiles)
        a = fdlibm.radians(15.0)
        ax, ay = launch[1][0], launch[1][1]
        turned = (launch[0], (ax * fdlibm.cos(a) - ay * fdlibm.sin(a), ax * fdlibm.sin(a) + ay * fdlibm.cos(a)))
        order = [w["char"] for w in lay.stage_crew(L2, bmask, launch)]
        reordered = (launch[0], launch[1], tuple(order[1:] + order[:1]))
        bad = []
        for name, other in (("direction", turned), ("worker order", reordered)):
            lay.harvest_fn(L2, tiles, bmask, launch)(sp)
            cached = lay.harvest_fn(L2, tiles, bmask, other)(sp)
            _WRAP_CACHE.clear()
            lay._HCACHE.clear()
            fresh = lay.harvest_fn(L2, tiles, bmask, other)(sp)
            if cached["collected"] != fresh["collected"] or cached["gold"] != fresh["gold"]:
                bad.append(name)
    finally:
        lay.CONF["opts"] = saved
    return not bad, (f"the hut's harvest cache keys on the main launch (another {', '.join(bad)} reused the first "
                     f"launch's result)" if bad else "the hut's harvest cache keys on the main launch (direction and "
                     "worker order)")


def mine_budget_check():
    """(good, msg): two huts on one Gold Mine share its remaining paid bounces (Codex P2 on PR #23): the main harvest
    used 99 of the mine's 100, each hut bounces on it 5 times a harvest, so only the first hut is paid, for 1."""
    class F:
        n, res, effect = 1, [None], [("mine", False, None, 100, 0.0)]
    run = {"took": [0.0], "bounces": [5.0], "bp_by": [0.0], "t_end": 5.0, "home": 1.0}
    huts = [(NEW_ID + k, "c", 90.0, {"pass2": run, "rph": 1.0}) for k in range(2)]
    r = merge_huts(F, {"bounces": [99.0], "collected": {}, "gold": 0.0, "bp": 0.0}, huts, 1.0)
    golds = [h["per_hour"]["gold"] for h in r["huts"]]
    return golds == [0.5, 0.0] and r["gold"] == 0.5, \
        f"two huts on one Gold Mine share its 1 paid bounce left: gold {golds}, total {r['gold']} (want [0.5, 0.0], 0.5)"


def selftest():
    ok = True

    def say(good, msg):
        nonlocal ok
        ok &= bool(good)
        print(("OK   " if good else "FAIL ") + msg)
    with lay.pinned_launch():
        path = os.path.join(lay.ROOT, "data/save-now.json")
        if not os.path.exists(path):
            path = os.path.join(lay.ROOT, "data/save.json")
        lay.load_save(path)
        save = lay.SAVE
        L, tiles, launch = lay.town_from_save(), lay.owned_tiles(), lay.launch_params()
        spots = free_spots(L, tiles)
        say(spots, f"{len(spots)} free 2x2 spots in {os.path.basename(path)}")
        x, y = spots[len(spots) // 2]
        ch = candidates(save)[0]
        L2 = with_hut(L, x, y, NEW_ID)
        v0 = econ(lay.relations(L, tiles, launch)["metrics"])
        v1, rel = relations_value(L2, tiles, launch, {NEW_ID: ch}, {NEW_ID: 90.0})
        h = (rel.get("harvest") or {}).get("huts")
        say(h and h[0]["char"] == ch and h[0]["runs_h"] == 6.0,
            f"relations counts a staffed hut: 6 runs/h, {h[0]['per_hour'] if h else None}, gold eq. made per hour "
            f"{v0:.1f} -> {v1:.1f}")
        mv = place(L, tiles, *placements(L, tiles, 4)[0], NEW_ID)[1]
        say(all(len(m["to"]) == 2 for m in mv) and len(placements(L, tiles, 4)) >= len(spots),
            f"placements pushing one-tile buildings aside: {len(placements(L, tiles, 4))} spots with up to 4 moves "
            f"(first: {len(mv)} moved)")
        saved = lay.CONF["opts"]
        try:
            pool = candidates(save)
            lines = assign_huts(L2, tiles, launch, log=lambda m: None)
            st = lay.CONF["opts"].get("staff") or {}
            ha = lay.CONF["opts"].get("hut_aim") or {}
            say(st.get(NEW_ID) in pool and AIM_MIN <= ha.get(NEW_ID, 0) <= AIM_MAX,
                f"assign_huts (layout.assign_staff): worker {st.get(NEW_ID)}, aim {ha.get(NEW_ID, 0):.1f} degrees "
                f"({len(lines)} lines)")
        finally:
            lay.CONF["opts"] = saved
        v2, rel2 = relations_value(L2, tiles, launch)
        say(not (rel2.get("harvest") or {}).get("huts"), "an unstaffed hut runs nothing (relations adds no income)")
        crew = lay.stage_crew(L2, sum(1 << i for i in range(len(L2))), launch)
        saved = lay.CONF["opts"]
        lay.CONF["opts"] = {**saved, "staff": {NEW_ID: ch}}
        crew2 = lay.stage_crew(L2, sum(1 << i for i in range(len(L2))), launch)
        lay.CONF["opts"] = saved
        say(ch in [w["char"] for w in crew] and ch not in [w["char"] for w in crew2],
            f"the hut's character ({ch}) leaves the main harvest's crew")
        bmask = sum(1 << i for i in range(len(L2)))
        field = hs.Field(L2, tiles, save, stage_mask=bmask)
        sp = hs.stock_model(L, tiles)
        w = hs.worker_of(save, ch)
        a = hut_runs(field, len(L2) - 1, w, 90.0, sp, 6)
        b = hut_runs(field, len(L2) - 1, w, 90.0, sp, 6)
        say(a == b and 0 < a["t_end"] <= 10.0 + 0.01, f"hut runs are repeatable and end within 10 s "
            f"(mean {a['t_end']:.2f} s, {a['home'] * 100:.0f} % ended on the hut)")
        say(*wrap_cache_check(L2, tiles, launch, ch))
        say(*mine_budget_check())
        tl = timeline(L2, tiles, save, launch, [(len(L2) - 1, ch, 90.0)], hours=2.0, warm=0.5)
        say(tl["hut_runs"] == 12 and tl["harvests"] == 1, f"timeline: 12 hut runs and 1 harvest in 2 h "
            f"(got {tl['hut_runs']}, {tl['harvests']}); hut per hour: {per_hour_text(tl['hut'])}")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", choices=["selftest"])
    ap.add_argument("--save", default=os.path.join(lay.ROOT, "data/save.json"))
    ap.add_argument("--count", type=int, default=1, help="huts to place, one after the other")
    ap.add_argument("--lvl", type=int, default=0, help="stored level of the new hut (0 = level 1)")
    ap.add_argument("--aim", default="scripted", choices=("scripted", "human"), help="the main harvest's aim mode")
    ap.add_argument("--hut-aim", default="human", choices=("human", "scripted"),
                    help="the hut's aim mode: human (set by hand in the game, default) or scripted")
    ap.add_argument("--top-spots", type=int, default=8)
    ap.add_argument("--max-displace", type=int, default=MAX_DISPLACE,
                    help="one-tile buildings a hut may push aside to the nearest free cells")
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--check-top", type=int, default=3, help="finalists scored by the independent check")
    ap.add_argument("--json", default="")
    ap.add_argument("--png", default="")
    a = ap.parse_args()
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    out = report(a)
    if a.json:
        json.dump(out, open(a.json, "w"), indent=1, default=str)
        print("wrote", a.json)


if __name__ == "__main__":
    main()
