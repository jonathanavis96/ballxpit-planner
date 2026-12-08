"""Every "Find a better layout" search this helper ran, one short line each in searches.jsonl in the helper's jobs folder
(beside the job logs and harvests.jsonl; next to the .exe when packaged).

The page has the search's answer and shows it; the helper used to keep nothing, so a search a player applied could not be
looked at again (7 Dec: the 14:03 pick that moved the Wishing Well out of its trap). When all of a search's seeds have
answered (or it was stopped), the helper writes one JSON line: when, how long, the options that matter, the current
layout's rank as the engine measured it, each seed's best (start kind, rank, score, whether it kept the current
layout), and the pick the page makes (web/app/src/engine/nearTie.ts pickIndex, the same rule here) in a compact form:
its launch and only the buildings it moves, {id: [x, y, rot]}.

One file, never more: only the last LINES_KEPT lines are kept, and older lines are dropped until the file is under
MAX_BYTES (Director, 7 Dec: nothing that grows without bound on a player's PC).
"""
import json
import os
import threading
import time

FILE_NAME = "searches.jsonl"
LINES_KEPT = 50
MAX_BYTES = 1_000_000
TIE_SHARE = 0.005  # nearTie.ts TIE_SHARE
_LOCK = threading.Lock()


def _num(v):
    return round(v, 1) if isinstance(v, float) else v


def _wedge(r):
    """A result's wedge report from the engine (layout::search "wedge"), short: the wedge lock on, the pick's launch one of
    its launches, the first worker and the whole crew at top speed (seconds; -1: not within the 20 s flown)."""
    w = r.get("wedge")
    if not isinstance(w, dict):
        return None
    le = r.get("launchExact") or {}
    return {"locked": w.get("locked"), "in": w.get("launchLocked"), "first": _num2(w.get("first")), "all": _num2(w.get("all")),
            "at": w.get("atTopSpeed"), "crew": w.get("crew"), "x": _num3(le.get("x_world")), "deg": _num(le.get("angle_deg"))}


def _num2(v):
    return round(v, 2) if isinstance(v, float) else v


def _num3(v):
    return round(v, 3) if isinstance(v, float) else v


def pick_index(results, by_total=False):
    """nearTie.ts pickIndex over the seeds' results (None for a seed without one): build first, unlock first, then the
    check (rank[2], smaller is better); among acceptable bests within TIE_SHARE of the best, the best nextMean. None when
    no seed answered."""
    idx = [i for i, r in enumerate(results) if isinstance(r, dict)]
    if not idx:
        return None
    keys = {}
    for i in idx:
        r = results[i]
        rk = r.get("rank") if isinstance(r.get("rank"), list) and len(r["rank"]) == 3 else None
        total = (r.get("score") or {}).get("total", 0.0) if isinstance(r.get("score"), dict) else 0.0
        keys[i] = [rk[0] if rk else 0, rk[1] if rk else 0, -total if by_total or not rk else rk[2], 0.0]
    if not by_total:
        ok = [i for i in idx if isinstance(results[i].get("rank"), list) and results[i]["rank"][:2] == [0, 0]]
        if len(ok) >= 2:
            top = max(-keys[i][2] for i in ok)
            tied = [i for i in ok if -keys[i][2] >= top - TIE_SHARE * abs(top)]
            if len(tied) >= 2:
                for i in tied:
                    nm = results[i].get("nextMean")
                    keys[i] = [0, 0, -top, -nm] if isinstance(nm, (int, float)) else keys[i][:3] + [float("inf")]
    best = idx[0]
    for i in idx[1:]:
        if keys[i] < keys[best]:
            best = i
    return best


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
                     "iters": r.get("iters"), "wedge": _wedge(r)})
    e["seeds"] = rows
    if k is not None:
        r = results[k] or {}
        le = r.get("launchExact") or {}
        ln = r.get("launch") or {}
        e["pick"] = {"seed": rows[k].get("seed"), "from": r.get("seedOrigin"), "rank": r.get("rank"),
                     "kept": r.get("keptCurrent"), "assess": r.get("assess"), "wedge": _wedge(r),
                     "launch": {"x": le.get("x_world", ln.get("x")), "aim": le.get("aim", ln.get("aim")),
                                "order": ln.get("order")},
                     "moves": moves_of(town, r), "planned": r.get("planned") or [], "staffing": r.get("staffing")}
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
