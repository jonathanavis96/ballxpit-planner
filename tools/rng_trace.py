#!/usr/bin/env python3
"""What drew from UnityEngine.Random during a traced harvest (helper/rngread.py, notes/gold-exact.md).

    python3 tools/rng_trace.py JOB_DIR_OR_MEMTRACE.csv [--bonus N] [--digger D] [--all]

The memory trace's R lines (the generator's state whenever the frame reader saw it change) are chained into one
draw sequence from the first R line. Each window between two R lines is listed with the game time, the draws in it,
the Gold Mine gold gathered in the frames of that window (F lines) and the buildings that changed (K lines, with the
Gold Mines' bounce counters). With --bonus (the mine's roll bound, Random.RandomRangeInt(1, bonus + 1)) and --digger
(Gold Digger level), every gold step is matched against the window's draws: which draw indices give that roll.
"""
import argparse
import bisect
import collections
import itertools
import json
import os
import sys

# the helper .exe (PyInstaller) unpacks data/ into sys._MEIPASS and runs this module from its archive: __file__ is
# then not under a checkout, and data/buildings.json was looked for in the temp folder (the 22:16 replay check)
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from helper import memtrace, rngread  # noqa: E402

GOLD_MINE = 26


def load(path):
    if os.path.isdir(path):
        path = os.path.join(path, "memtrace.csv")
    with open(path) as f:
        return memtrace.parse(f.read())


def windows(p, limit=200_000):
    """[{t0, t1, ms0, ms1, draws, first (index of its first draw), words: [w per draw]}] between consecutive R lines."""
    rl = p.get("rng") or []
    out, idx = [], 0
    for a, b in zip(rl, rl[1:]):
        r = rngread.Rand(a["state"])
        words = []
        while r.state != b["state"] and len(words) < limit:
            words.append(r.next())
        ok = r.state == b["state"]
        out.append({"t0": a["t"], "t1": b["t"], "ms0": a["ms"], "ms1": b["ms"], "draws": len(words) if ok else None,
                    "first": idx, "words": words if ok else []})
        if ok:
            idx += len(words)
    return out


def gold_steps(p):
    """[(gameTime, gold gathered in that frame)] from the F lines' gathered gold."""
    out, last = [], None
    for f in p["frames"]:
        g = (f.get("gathered") or [None])[0]
        if g is None:
            continue
        if last is not None and g != last:
            out.append((f["t"], g - last))
        last = g
    return out


def mine_hits(p):
    """[(gameTime, building id, bounces)] whenever a Gold Mine's bounce counter stepped (K lines)."""
    out = []
    for bid, evs in p["buildings"].items():
        last = None
        for e in evs:
            if e["type"] != GOLD_MINE:
                continue
            if last is not None and e["bounces"] != last:
                out.append((e["t"], bid, e["bounces"]))
            last = e["bounces"]
    return sorted(out)


def frame_draws(p):
    """(frame times, {frame index: [draw word, ...]}): every draw of the chain on the frame (gameTime) the frame reader
    saw it in. The reader sees a frame's draws together with its new gameTime (the frame's scripts run between two
    polls), so a draw's frame is exact to about one frame."""
    ws = windows(p)
    fr = sorted({round(d["t"], 6) for d in p["dframes"]} | {round(w["t1"], 6) for w in ws})
    out = {}
    for w in ws:
        i = bisect.bisect_left(fr, round(w["t1"], 6) - 1e-7)
        out.setdefault(i, []).extend(w["words"])
    return fr, out


def decode_rolls(p, mines, first=None):
    """The game's own Gold Mine results, per paying hit in hit order, from the generator's draws (notes/gold-exact.md).

    mines: {building id: (bonus, digger, limit)} (Random.RandomRangeInt(1, bonus + 1) + Gold Digger, the first `limit`
    bounces pay). Each paying hit (a mine's K line stepping, up to its limit) lands as one increase of the gathered gold
    a fixed flight later (per mine, measured here: the number sprite's flight to the counter). One landing alone gives
    that hit's gold; landings that merged (two sprites in one frame) and hits with no landing are split by the draws of
    the hit's frame: the roll is one of them, and only combinations that sum to the landing are kept.

    Every roll is one the mine can give (1 + Gold Digger .. bonus + Gold Digger): a landing no single roll gives is not
    taken as one hit's. Returns {"rolls": [gold per paying hit, hit order], "hits": n, "from_landing", "from_draws"
    (known), "ambiguous" (one of the frame's candidates, not known which), "missing", "impossible_landings", "check":
    {"hits", "found", "chance"}} or None without R lines. "check": for the hits with a landing of their own,
    how many had their roll among their frame's draws, and how many chance alone would give (the proof)."""
    if not p.get("rng"):
        return None
    if first is None:
        first = next((f["t"] for f in p["frames"] if f["balls"]), None)
    if first is None:
        return None
    fr, draws = frame_draws(p)
    dts = sorted(d["dt"] for d in p["dframes"] if d["dt"] > 0)
    dt = dts[len(dts) // 2] if dts else 1 / 240

    def fi(t):
        return bisect.bisect_left(fr, round(t, 6) - 1e-7)

    def cands(t, m):
        i = fi(t)
        bonus, dig, _ = mines[m]
        return sorted({1 + w % bonus + dig for j in (i - 1, i, i + 1) for w in draws.get(j, [])})

    F = [f for f in p["frames"] if f.get("gathered")]
    land = [(b["t"], b["gathered"][0] - a["gathered"][0]) for a, b in zip(F, F[1:])
            if b["gathered"][0] > a["gathered"][0] and b["t"] >= first]
    lt = [t for t, _ in land]
    hits = []
    for bid, evs in p["buildings"].items():
        if bid not in mines:
            continue
        lim = mines[bid][2]
        for a, b in zip(evs, evs[1:]):
            for n in range(a["bounces"] + 1, b["bounces"] + 1):
                if n <= lim and b["t"] >= first - 1e-6:
                    hits.append((b["t"], bid))
    hits.sort(key=lambda h: h[0])
    # each mine's flight, in frames: the most common gap from its hits to a landing
    flight = {}
    for m in mines:
        h = collections.Counter()
        for t, mm in hits:
            if mm != m:
                continue
            k = bisect.bisect_left(lt, t + 0.5)
            while k < len(lt) and lt[k] < t + 4.0:
                h[round((lt[k] - t) / dt)] += 1
                k += 1
        if h:
            flight[m] = h.most_common(1)[0][0] * dt
    # each hit to the landing nearest its mine's flight (within 6 frames); then every landing no hit reached takes the
    # nearest hit that shares another landing (two sprites in one frame, or a frame early or late)
    near = {}
    for hi, (t, m) in enumerate(hits):
        if m not in flight:
            continue
        want = t + flight[m]
        k0 = bisect.bisect_left(lt, want - 6.5 * dt)
        ks = [k for k in range(k0, min(len(lt), k0 + 16)) if abs(lt[k] - want) <= 6.5 * dt]
        if ks:
            near[hi] = sorted(ks, key=lambda k: abs(lt[k] - want))
    at = {}   # landing index -> [hit index]
    for hi, ks in near.items():
        at.setdefault(ks[0], []).append(hi)
    for k in range(len(lt)):
        if k in at:
            continue
        movable = [hi for hi, ks in near.items() if k in ks and len(at.get(ks[0], [])) > 1 and hi in at[ks[0]]]
        if movable:
            hi = min(movable, key=lambda hi: abs(lt[k] - hits[hi][0] - flight[hits[hi][1]]))
            at[near[hi][0]].remove(hi)
            at[k] = [hi]
            near[hi] = [k] + [x for x in near[hi] if x != k]
    rolls = [None] * len(hits)
    src = collections.Counter()
    found = chance = n_check = 0

    def bounds(m):
        bonus, dig, _ = mines[m]
        return 1 + dig, bonus + dig

    for k, his in at.items():
        g = land[k][1]
        if len(his) == 1:
            hi = his[0]
            t, m = hits[hi]
            lo, top = bounds(m)
            if not lo <= g <= top:   # no single roll gives that: another hit's or another source's gold is in it
                src["impossible_landings"] += 1
                continue
            rolls[hi] = g
            src["from_landing"] += 1
            i = fi(t)
            ws = [w for j in (i - 1, i, i + 1) for w in draws.get(j, [])]
            if ws:
                bonus, dig, _ = mines[m]
                n_check += 1
                found += any(1 + w % bonus + dig == g for w in ws)
                chance += 1 - (1 - 1 / bonus) ** len(ws)
            continue
        opts = [cands(*hits[hi]) for hi in his]
        combos = {c for c in itertools.islice(itertools.product(*opts), 20000) if sum(c) == g}
        if len(combos) == 1:
            for hi, v in zip(his, next(iter(combos))):
                rolls[hi] = v
            src["from_draws"] += len(his)
        # several splits fit, or none (a draw outside the frames looked at): left to the frame's draws below
    for hi, r in enumerate(rolls):   # no landing of its own that fits: the frame's draws alone
        if r is None:
            c = cands(*hits[hi])
            if len(c) == 1:
                rolls[hi] = c[0]
                src["from_draws"] += 1
            elif c:   # one of these, not known which: the middle one, always a roll the mine can give
                rolls[hi] = c[len(c) // 2]
                src["ambiguous"] += 1
            else:
                src["missing"] += 1
    return {"rolls": rolls, "hits": len(hits),
            **{k: src[k] for k in ("from_landing", "from_draws", "ambiguous", "missing", "impossible_landings")},
            "check": {"hits": n_check, "found": found, "chance": round(chance, 1)},
            "flight_s": {str(m): round(v, 4) for m, v in flight.items()}}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trace")
    ap.add_argument("--bonus", type=int, help="the Gold Mine's roll bound (bonus)")
    ap.add_argument("--digger", type=int, default=0, help="Gold Digger level added to each roll")
    ap.add_argument("--all", action="store_true", help="list every window, also those without draws")
    a = ap.parse_args(argv)
    p = load(a.trace)
    ws = windows(p)
    gs = gold_steps(p)
    hits = mine_hits(p)
    total = sum(w["draws"] or 0 for w in ws)
    print(json.dumps({"rng": p.get("rng_header"), "r_lines": len(p.get("rng") or []), "draws": total,
                      "unchained": sum(1 for w in ws if w["draws"] is None), "gold_steps": len(gs),
                      "gold": sum(g for _, g in gs), "mine_hits": len(hits)}))
    for w in ws:
        g = [x for x in gs if w["t0"] < x[0] <= w["t1"]]
        h = [x for x in hits if w["t0"] < x[0] <= w["t1"]]
        if not a.all and not w["draws"] and not g and not h:
            continue
        line = f"t {w['t0']:9.4f}->{w['t1']:9.4f}  draws {w['draws']!s:>4} (#{w['first']})"
        if g:
            line += f"  gold {[x[1] for x in g]}"
        if h:
            line += f"  mine hits {len(h)}"
        if a.bonus and g and w["words"]:
            fits = [i for i, word in enumerate(w["words"]) if 1 + word % a.bonus + a.digger in [x[1] for x in g]]
            line += f"  fits at {fits[:12]}"
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
