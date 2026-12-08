"""The shared layout library: every helper's best searched layouts, kept on the site, so a search starts some of its seeds
from the layouts other players' searches found for towns like this one (7 Dec 21:1x: "No opt in, just default.
It's just the town, the background helper does it.").

What goes up (upload): the town's signature (building types with their counts and levels, the plots bought), the
layout the search picked (each building's type, level and position; its id in this save, a small number the game gives
in order of building, so a town that is the same save gets it back exactly), the launch, the score it was picked by and
the frame time and aim it was scored at, the helper's version, and an anonymous id made at random on first use. Nothing
else: no names, paths, save, Steam or PC ids.

What comes down (near): the stored layouts of the towns nearest this one's signature (an identical town first), as
stored. Everything else is the engine's (engine-rs layout.rs, the same for the website's search and tools/layout.py):
library_layout maps one onto this town's buildings (same id and type first, the rest of a type by level), library_pick
gives the same town's layouts the first zoned seeds and a similar town's the run's last one, and library_start repairs
what does not fit (a building keeps its spot or takes the first free one).

Offline, a slow site, a refused request or any error: the search runs as it would without the library (every call
here returns None / [] and never raises). The config switch "share_layouts" (default on, not advertised) turns both
ways off; BXP_LIBRARY=off does the same for tools/layout.py runs.
"""
import hashlib
import json
import math
import os
import secrets
import threading
import urllib.request

URL = "https://ballxpit.alldonesites.com/api/library"
TIMEOUT = 4.0        # s per request: a search never waits longer than this for the library
NEAR_K = 4           # layouts fetched before a search (the zoned seeds of an 8-core run)
MAX_BUILDINGS = 4000  # a town with more is not sent (the site refuses it too)
# signature weights: a building more or less counts 1, a level 0.5 (per building and level), a plot 4 (a plot is room
# for a whole district: towns with other plots share fewer positions)
W_COUNT, W_LEVEL, W_PLOT = 1.0, 0.5, 4.0
_lock = threading.Lock()


def _num(v, default=0):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else default


def _rot(b):
    return int(_num(b.get("rot", b.get("rotation", 0)))) % 4


def signature(town):
    """{feature: value} of a town (the save JSON decode_save writes and the page loads): c:<type> its buildings of that
    type (W_COUNT each), l:<type> their levels (W_LEVEL a level), p:<cx>,<cy> a bought plot (W_PLOT). Planned buildings
    (not built yet) are not part of the town."""
    out = {}
    for b in (town or {}).get("buildings") or []:
        if not isinstance(b, dict) or b.get("planned") or not isinstance(b.get("type"), str):
            continue
        t = b["type"][:48]
        out["c:" + t] = out.get("c:" + t, 0.0) + W_COUNT
        lv = _num(b.get("upgrade_lvl", b.get("lvl", 0)))
        if lv > 0:
            out["l:" + t] = out.get("l:" + t, 0.0) + W_LEVEL * lv
    for c in (town or {}).get("chunks") or []:
        if isinstance(c, dict) and c.get("purchased"):
            out[f"p:{int(_num(c.get('cx')))},{int(_num(c.get('cy')))}"] = W_PLOT
    return {k: round(v, 3) for k, v in sorted(out.items())}


def sig_hash(sig):
    """The signature's key: identical buildings, levels and plots give the same 24 hex characters."""
    return hashlib.sha256(json.dumps(sig, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]


def distance(a, b):
    """L1 between two signatures (0: identical towns)."""
    return round(sum(abs(a.get(k, 0.0) - b.get(k, 0.0)) for k in set(a) | set(b)), 3)


def clean_launch(ln):
    """A stored launch as the engine may take it: {x, aim, order} with x a finite world x, aim a unit vector at 20-160
    degrees (the game's clamp), order a short list of names; anything else gives None (the search uses the town's own)."""
    if not isinstance(ln, dict):
        return None
    x, aim, order = ln.get("x"), ln.get("aim"), ln.get("order")
    if not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x) or not -10 <= x <= 100:
        return None
    if not isinstance(aim, list) or len(aim) != 2 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in aim):
        return None
    deg = math.degrees(math.atan2(aim[1], aim[0]))
    if abs(math.hypot(aim[0], aim[1]) - 1) > 0.01 or not 19.99 <= deg <= 160.01:
        return None
    out = {"x": float(x), "aim": [float(aim[0]), float(aim[1])]}
    if isinstance(order, list) and len(order) <= 40 and all(isinstance(c, str) and len(c) <= 48 for c in order):
        out["order"] = list(order)
    return out


def town_buildings(town):
    """The town's built buildings as [{id, type, lvl, x, y, rot}]."""
    out = []
    for b in (town or {}).get("buildings") or []:
        if isinstance(b, dict) and not b.get("planned") and isinstance(b.get("type"), str) and "id" in b:
            out.append({"id": int(_num(b["id"])), "type": b["type"], "lvl": int(_num(b.get("upgrade_lvl", b.get("lvl", 0)))),
                        "x": int(_num(b.get("x"))), "y": int(_num(b.get("y"))), "rot": _rot(b)})
    return out


# ---------------------------------------------------------------- the client (never raises, never blocks long)
def enabled(cfg=None):
    if os.environ.get("BXP_LIBRARY", "").lower() in ("off", "0", "no"):
        return False
    return bool((cfg or {}).get("share_layouts", True))


def url_of(cfg=None):
    return os.environ.get("BXP_LIBRARY_URL") or (cfg or {}).get("library_url") or URL


def client_id(cfg=None, save=None):
    """The anonymous id this helper uploads under (random, made once, kept in its config): only so the site can keep one
    helper from filling a town's list on its own. save(cfg) stores it; without one it is made again each run."""
    with _lock:
        cid = (cfg or {}).get("library_id")
        if isinstance(cid, str) and len(cid) == 20:
            return cid
        cid = secrets.token_hex(10)
        if cfg is not None:
            cfg["library_id"] = cid
            if save:
                try:
                    save(cfg)
                except OSError:
                    pass
        return cid


def _post(url, body, timeout=TIMEOUT):
    """POST JSON, the answer's JSON or None. The whole call ends within 2 x timeout (name lookup and a slow answer
    included: it runs on a thread of its own, left behind if it overruns), and never raises."""
    from . import VERSION
    if not url.startswith("https://") and not url.startswith("http://127.0.0.1"):
        return None
    data = json.dumps(body, separators=(",", ":")).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"ballxpit-helper/{VERSION}"})
    got = []

    def call():
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                got.append(json.loads(r.read(2_000_000) or b"null"))
        except Exception:  # noqa: BLE001 (URLError, OSError, http.client errors, bad JSON: all "no answer")
            pass
    t = threading.Thread(target=call, daemon=True)
    t.start()
    t.join(2 * timeout)
    return got[0] if got else None


def near(town, frame_dt=None, aim=None, k=NEAR_K, cfg=None, log=None):
    """The k stored layouts nearest this town, nearest first, as the site keeps them: [{layout: [{id, type, lvl, x, y,
    rot}], launch, dist, value, label}]: the search request takes them as they are (the engine maps them onto this town:
    engine-rs layout.rs library_layout). [] when off, offline or nothing is stored."""
    if not enabled(cfg):
        return []
    sig = signature(town)
    if not sig or sum(1 for f in sig if f.startswith("c:")) == 0:
        return []
    r = _post(url_of(cfg) + "/near", {"v": 1, "sig": sig, "frame_dt": frame_dt, "aim": aim, "k": int(k)})
    if not isinstance(r, dict) or not isinstance(r.get("layouts"), list):
        if log:
            log("shared library: not reached (the search runs without it)")
        return []
    out = []
    for e in r["layouts"][:k]:
        if not isinstance(e, dict) or not isinstance(e.get("layout"), list) or not e["layout"]:
            continue
        d = _num(e.get("dist"), -1)
        if d < 0:
            continue
        out.append({"layout": e["layout"], "launch": clean_launch(e.get("launch")), "dist": d, "value": _num(e.get("value")),
                    "label": f"the shared library ({'the same town' if d == 0 else 'a town %.1f apart' % d}, "
                             f"{_num(e.get('value')):.1f})"})
    if log:
        log(f"shared library: {len(out)} layout(s) of the nearest towns" + (
            f" ({', '.join(o['label'] for o in out)})" if out else ""))
    return out


def entry(town, buildings, launch, value, frame_dt=None, aim=None, goal=None, cfg=None, save=None):
    """The upload of one searched layout. buildings: the layout [{id, type, lvl, x, y, rot, planned}] (the search's result
    or the plan's final list); launch: {x_world, aim, order} or the engine's Launch JSON. None when it cannot be one."""
    from . import VERSION
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    lay = []
    lv = {b["id"]: b["lvl"] for b in town_buildings(town)}
    for b in buildings or []:
        if not isinstance(b, dict) or b.get("planned") or not isinstance(b.get("type"), str):
            continue
        bid = int(_num(b.get("id"), -1))
        lay.append({"id": bid, "type": b["type"][:48], "lvl": int(_num(b.get("lvl", lv.get(bid, 0)))),
                    "x": int(_num(b.get("x"))), "y": int(_num(b.get("y"))), "rot": _rot(b)})
    if not lay or len(lay) > MAX_BUILDINGS:
        return None
    sig = signature(town)
    return {"v": 1, "sig": sig, "frame_dt": frame_dt if isinstance(frame_dt, (int, float)) else None,
            "aim": aim if isinstance(aim, str) else None, "goal": goal if isinstance(goal, str) else None,
            "value": round(float(value), 3), "layout": lay,
            "launch": clean_launch(launch), "helper": VERSION, "client": client_id(cfg, save)}


def upload(e, cfg=None, log=None):
    """Send one entry (from entry()); True when the site kept it. Never raises."""
    if not e or not enabled(cfg):
        return False
    r = _post(url_of(cfg), e)
    ok = isinstance(r, dict) and bool(r.get("ok"))
    if log:
        log("shared library: " + ("layout shared" + (" (the best of its town)" if (r or {}).get("best") else "") if ok
                                  else "layout not shared (" + str((r or {}).get("error") or "site not reached") + ")"))
    return ok


def upload_async(e, cfg=None, log=None):
    """upload() on a thread of its own: a search's end never waits for the site."""
    if e and enabled(cfg):
        threading.Thread(target=upload, args=(e, cfg, log), daemon=True).start()
