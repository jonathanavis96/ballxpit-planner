"""Every "Find a better layout" search this helper ran, one short line each in searches.jsonl in the helper's jobs folder
(beside the job logs and harvests.jsonl; next to the .exe when packaged).

The page has the search's answer and shows it; the helper used to keep nothing, so a search a player applied could not be
looked at again (7 Dec: the 14:03 pick that moved the Wishing Well out of its trap). When all of a search's seeds have
answered (or it was stopped), the helper writes one JSON line: when, how long, the options that matter, the current
layout's rank as the engine measured it, each seed's best (start kind, rank, score, whether it kept the current
layout), and the pick the page makes (the engine's rule, `bxp pick`) in a compact form:
its launch and only the buildings it moves, {id: [x, y, rot]}.

One file, never more: only the last LINES_KEPT lines are kept, and older lines are dropped until the file is under
MAX_BYTES (Director, 7 Dec: nothing that grows without bound on a player's PC).
"""
import json
import os
import threading
import time

from . import engine

FILE_NAME = "searches.jsonl"
LINES_KEPT = 50
MAX_BYTES = 1_000_000
_LOCK = threading.Lock()


def _num(v):
    return round(v, 1) if isinstance(v, float) else v


def _inside(r):
    """A result's resource tiles inside the building cluster (layout::search "enclosedRule": the rule of 8 Dec keeps it at
    0), None from an engine without the rule."""
    e = r.get("enclosedRule")
    return e.get("inside") if isinstance(e, dict) else None


def _stranded(r):
    """A result's harvesters with nothing of their resource in range (layout::search "reachRule": the rule of mineedge, 8 Dec,
    keeps it from rising), None from an engine without the rule."""
    e = r.get("reachRule")
    return e.get("stranded") if isinstance(e, dict) else None


def _ring(r):
    """A result's ring rule violations: tiles of wheat, wood or stone in the range of a harvester of another of them
    (layout::search "ringRule": the rule of ringrule, 9 Dec, keeps it from rising; 0 after the start's trades), None from an
    engine without the rule."""
    e = r.get("ringRule")
    return e.get("violations") if isinstance(e, dict) else None


def _shared(r):
    """A result's ring cells shared by two harvesters of one type (layout::search "ringRule" "shared": the ring rule's
    spacing, ringspace 9 Dec, keeps it from rising; 0 after the start's moves), None from an engine without it."""
    e = r.get("ringRule")
    return e.get("shared") if isinstance(e, dict) else None


def _wedge(r):
    """A result's wedge report from the engine (layout::search "wedge"), short: the wedge lock on, the pick's launch one of
    its launches, the first worker and the whole crew at top speed (seconds; -1: not within the 20 s flown), and how many
    workers never came out of the wedge ("lost", when the engine says: layout::mark_wedge_lost)."""
    w = r.get("wedge")
    if not isinstance(w, dict):
        return None
    le = r.get("launchExact") or {}
    out = {"locked": w.get("locked"), "in": w.get("launchLocked"), "first": _num2(w.get("first")), "all": _num2(w.get("all")),
           "at": w.get("atTopSpeed"), "crew": w.get("crew"), "x": _num3(le.get("x_world")), "deg": _num(le.get("angle_deg"))}
    if isinstance(w.get("lost"), list):
        out["lost"] = len(w["lost"])
    return out


def _num2(v):
    return round(v, 2) if isinstance(v, float) else v


def _num3(v):
    return round(v, 3) if isinstance(v, float) else v


def pick_index(results, by_total=False):
    """The page's pick over the seeds' results (None for a seed without one), by the engine's one rule (`bxp pick`,
    engine-rs keep::pick_json, as the page and layout.py): the fewest resource tiles inside the cluster (enclosedRule),
    build first, unlock first, the fewest ring rule violations (ringRule, ringzero), the check; a near tie of the
    acceptable bests goes to the best next harvests. None when no seed answered or the engine cannot say."""
    idx = [i for i, r in enumerate(results) if isinstance(r, dict)]
    if not idx:
        return None
    rows = []
    for i in idx:
        r = results[i]
        rk = r.get("rank") if isinstance(r.get("rank"), list) and len(r["rank"]) == 3 else None
        total = (r.get("score") or {}).get("total", 0.0) if isinstance(r.get("score"), dict) else 0.0
        enc = r.get("enclosedRule") if isinstance(r.get("enclosedRule"), dict) else {}
        inside = enc.get("inside") if enc.get("on") and isinstance(enc.get("inside"), int) else 0
        g = r.get("ringRule") if isinstance(r.get("ringRule"), dict) else {}
        ring = g.get("violations") if g.get("on") and isinstance(g.get("violations"), int) else 0
        rows.append({"rank": rk, "total": total, "nextMean": r.get("nextMean"), "inside": inside, "ring": ring})
    try:
        k = engine.pick(rows, by_total).get("pick")
    except engine.EngineError:
        return None
    return None if k is None else idx[k]


def moves_of(town, result):
    """{id: [x, y, rot]} of the buildings the result puts somewhere else than the town has them."""
    have = {}
    for b in (town or {}).get("buildings") or []:
        if isinstance(b, dict) and "id" in b:
            have[str(b["id"])] = [b.get("x"), b.get("y"), (b.get("rotation") or b.get("rot") or 0) % 4]
    out = {}
    for k, p in ((result or {}).get("layout") or {}).items():
        if not isinstance(p, dict):
            continue
        pos = [p.get("x"), p.get("y"), (p.get("rot") or 0) % 4]
        if have.get(str(k)) != pos:
            out[str(k)] = pos
    return out


def entry(town, runs, seeds, started, stopped=False, now=None):
    """The log line of one search. `seeds`: per seed {result, error, current_rank}."""
    now = time.time() if now is None else now
    results = [s.get("result") if isinstance(s.get("result"), dict) else None for s in seeds]
    by_total = any((o or {}).get("planned") for o in runs)
    k = pick_index(results, by_total)
    o0 = runs[0] if runs else {}
    cur = next((s.get("current_rank") for s in seeds if s.get("current_rank")), None)
    e = {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)), "secs": round(now - started, 1),
         "stopped": bool(stopped), "opts": {key: o0.get(key) for key in ("aim", "goal", "seconds", "launchSecs", "frameDt")
                                            if o0.get(key) is not None},
         "current": cur}
    rows = []
    for o, s, r in zip(runs, seeds, results):
        if r is None:
            rows.append({"seed": (o or {}).get("seed"), "error": str(s.get("error") or "no answer")[:200]})
            continue
        sc = r.get("score") if isinstance(r.get("score"), dict) else {}
        rows.append({"seed": (o or {}).get("seed"), "from": r.get("seedOrigin"), "rank": r.get("rank"),
                     "total": _num(sc.get("total")), "next": _num(r.get("nextMean")), "kept": r.get("keptCurrent"),
                     "iters": r.get("iters"), "wedge": _wedge(r), "inside": _inside(r), "stranded": _stranded(r), "ring": _ring(r), "shared": _shared(r)})
    e["seeds"] = rows
    if k is not None:
        r = results[k] or {}
        le = r.get("launchExact") or {}
        ln = r.get("launch") or {}
        e["pick"] = {"seed": rows[k].get("seed"), "from": r.get("seedOrigin"), "rank": r.get("rank"),
                     "kept": r.get("keptCurrent"), "assess": r.get("assess"), "wedge": _wedge(r), "inside": _inside(r), "stranded": _stranded(r), "ring": _ring(r), "shared": _shared(r),
                     "launch": {"x": le.get("x_world", ln.get("x")), "aim": le.get("aim", ln.get("aim")),
                                "order": ln.get("order")},
                     "moves": moves_of(town, r), "planned": r.get("planned") or [], "staffing": r.get("staffing")}
        for key in ("hutAim", "hutChoice"):  # a Gatherer's Hut's direction as the search chose it (helper aim, a staffed built hut)
            if r.get(key):
                e["pick"][key] = r[key]
    return e


def append(home_dir, line_obj):
    """Add one line to home_dir/searches.jsonl (home_dir: the jobs folder), keeping the last LINES_KEPT lines and under MAX_BYTES."""
    os.makedirs(home_dir, exist_ok=True)
    path = os.path.join(home_dir, FILE_NAME)
    new = json.dumps(line_obj, separators=(",", ":"), default=str)
    with _LOCK:
        try:
            with open(path, encoding="utf-8") as f:
                lines = [ln.rstrip("\n") for ln in f if ln.strip()]
        except FileNotFoundError:
            lines = []
        lines = (lines + [new])[-LINES_KEPT:]
        while len(lines) > 1 and sum(len(x.encode("utf-8")) + 1 for x in lines) > MAX_BYTES:
            lines.pop(0)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
    return path
