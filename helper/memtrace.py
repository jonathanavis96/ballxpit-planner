"""A read-only trace of a harvest from the game's own objects (notes/live-trace.md).

The job agent (helper/agent/BxpAgent.cs, ops mem_probe / mem_trace_start / mem_trace_stop) opens the game process with
PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION and reads it with ReadProcessMemory: no write, no injection, no
install. Where to read is helper/mem_layout.json (tools/mem_layout.py, from the game's metadata dump); every class
pointer is checked by name before use, so after a game update the trace fails instead of reading wrong numbers.

    python3 -m helper mem-probe [--mem-secs N]   start the agent, check the layout against the running game (class
                                                 names, counts, frame time), optionally trace N seconds, close it

One sample per game frame. The trace (CSV lines, parse() reads them):
    F,ms,gameTime,gameDt,fixedDt,baseState,remainingSecs,nBalls[,gathered gold,wheat,wood,stone,gem]
    B,ms,gameTime,ball,char,state,numBounces,numWallBounces,speed,aimX,aimY,lastHitCollider,speedMult[,x,y]
    K,ms,gameTime,id,type,bouncesThisHarvest,upgradePts,upgradeLvl,state,held gold,wheat,wood,stone,gem
    R,ms,gameTime,x,y,z,w                         (the frame reader: UnityEngine.Random's state, hex, whenever it changed;
                                                  "# rng xorshift128" in the head, or "# rng none: why"; helper/rngread.py)
    D,ms,gameTime,gameDt,fixedDt[,gc0,gc1,gc2]    (the frame reader: TimeMgr only, ~0.5 ms polls, at the end; gc0-2:
                                                  the agent's own .NET collection counts, to match a gap to a pause)
    T,gameTime,gameTimeAfter                      (a sample the game's frame moved on during: torn)
    E,gameTime,message                            (a sample that failed to read: lost, the trace goes on)
    P,id,tileX,tileY,worldX,worldY                (v2, at the start: every building's tile and world position)
B lines come when a worker changed (a bounce, a new aim, a new speed), K lines when a building did (a hit, a take,
build points, completion): the game's own bounce-by-bounce record of the harvest.

numWallBounces and lastHitCollider are 0 all through a harvest: the game sets them only in a battle (BallMgr.MoveBall);
the harvest's BaseMgr.MoveBalls bumps NumBounces and nothing else that says what was hit (tools/mem_layout.py). What a
worker hit comes from the building whose bouncesThisHarvest stepped in the same frame; where it was, from x, y (v2
traces, from 3 Dec 2026): the worker's world position from its native Unity Transform when the line was written (NaN
when it could not be read). P lines put the buildings in the same world coordinates; tile_map() fits world to tiles.
"""
import json
import os

LAYOUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mem_layout.json")


def layout():
    d = json.load(open(LAYOUT_PATH))
    return {k: v for k, v in d.items() if k != "about"}


def probe(h):
    hd, _ = h.call("mem_probe", layout=layout(), timeout=30)
    out = {k: hd.get(k) for k in ("base_state", "remaining_secs", "game_time", "game_dt", "game_fixed_dt", "physics_time_bits", "balls",
                                  "buildings", "building_ids", "building_info", "read_ms", "classes", "positions_ms", "position_checks",
                                  "ball_positions", "manager_transforms", "town")}
    out.update(probe_positions(hd.get("building_positions")))
    return out


def clock(h):
    """The game's harvest clock alone: {"remaining_secs", "game_dt", "game_time", "base_state", "read_ms", "gathered"} (the probe's
    clock_only: no buildings, balls or transforms; an older agent answers with the whole probe, read the same way).
    "gathered": the harvest's own counters (BaseMgr ResourcesGathered: gold, wheat, wood, stone, gem), None from an agent
    that does not read them."""
    hd, _ = h.call("mem_probe", layout=layout(), clock_only=True, timeout=10)
    return {k: hd.get(k) for k in ("remaining_secs", "game_dt", "game_time", "base_state", "read_ms", "town", "gathered",
                                   "gathered_why")}


SAVE_KEYS = ("kGold", "kWheat", "kWood", "kStone", "kGem")


def counter_resources(gathered):
    """The counters (a list, gold .. gem) keyed as the save's resources (kGold ...), as job.result["gathered"] is; None
    when there are none."""
    if not isinstance(gathered, (list, tuple)) or len(gathered) < 4:
        return None
    return {k: int(v) for k, v in zip(SAVE_KEYS, gathered)}


def counter_follow(h, action, **kw):
    """The agent's counter follower (BxpAgent.cs CounterFollow, read only): from the frame the harvest clock reads 0 it
    keeps every change of the harvest's counter with its game time. action "start" (after the launch), "get", "stop".
    The answer: {"ended", "at_end", "last", "last_after_s", "now_after_s", "settled", "settled_after_s", "changes",
    "following", "error", ...}; "settled" is the counter at its first standstill of steady_s game seconds after the
    clock ran out (the workers' units have landed), absent until then. An agent without the op raises."""
    args = {"layout": layout(), **kw} if action == "start" else kw
    hd, _ = h.call("counter_follow", action=action, timeout=10, **args)
    return hd


def probe_positions(lines):
    """The probe's building positions ("id,X,Y,wx,wy"): how many were read, and the world -> tile fit."""
    if lines is None:
        return {}
    rows = [tuple(_num(x) for x in ln.split(","))[1:] for ln in lines]   # "NaN" parses as float nan
    ok = [r for r in rows if r[2] == r[2] and r[3] == r[3]]
    return {"building_positions_read": f"{len(ok)}/{len(rows)}", "tile_map": tile_map(ok),
            "building_positions_sample": lines[:5]}


def start(h, max_secs=180):
    hd, _ = h.call("mem_trace_start", layout=layout(), max_secs=int(max_secs), timeout=30)
    return {"buildings": hd.get("buildings"), "t0_unix_ms": hd.get("t0_unix_ms"), "rng": hd.get("rng"),
            "rng_why": hd.get("rng_why")}


def stop(h):
    """(info, trace text)."""
    hd, data = h.call("mem_trace_stop", timeout=60)
    info = {k: hd.get(k) for k in ("samples", "frame_lines", "frame_timer", "torn", "error", "buffer_full",
                                 "frame_buffer_full", "t0_unix_ms", "stop_unix_ms", "rng_lines", "rng_buffer_full")}
    return info, data.decode("utf-8", "replace")


def _num(v):
    if v.startswith("0x"):
        return int(v, 16)
    try:
        return int(v)
    except ValueError:
        return float(v)


def parse(text):
    """{frames: [...], dframes: [...], balls: {ptr: [events]}, buildings: {id: [events]}, torn: n}."""
    out = {"frames": [], "dframes": [], "balls": {}, "buildings": {}, "torn": 0, "header": None}
    for ln in text.splitlines():
        if not ln:
            continue
        if ln.startswith("# rng"):
            out["rng_header"] = ln[2:]
            continue
        if ln.startswith("#"):
            out["header"] = ln
            continue
        f = ln.split(",")
        k = f[0]
        if k == "F":
            v = [_num(x) for x in f[1:]]
            out["frames"].append({"ms": v[0], "t": v[1], "dt": v[2], "fixed_dt": v[3], "state": v[4], "remaining": v[5],
                                  "balls": v[6], "gathered": v[7:12] if len(v) >= 12 else None})
        elif k == "B":
            v = [_num(x) for x in f[1:]]
            out["balls"].setdefault(v[2], []).append({
                "ms": v[0], "t": v[1], "char": v[3], "state": v[4], "bounces": v[5], "wall_bounces": v[6],
                "speed": v[7], "aim": (v[8], v[9]), "hit_col": v[10], "speed_mult": v[11],
                "pos": _pos(v[12], v[13]) if len(v) >= 14 else None})
        elif k == "K":
            v = [_num(x) for x in f[1:]]
            out["buildings"].setdefault(v[2], []).append({
                "ms": v[0], "t": v[1], "type": v[3], "bounces": v[4], "pts": v[5], "lvl": v[6], "state": v[7],
                "held": v[8:13]})
        elif k == "D":
            v = [_num(x) for x in f[1:]]
            out["dframes"].append({"ms": v[0], "t": v[1], "dt": v[2], "fixed_dt": v[3],
                                   "gc": tuple(v[4:7]) if len(v) >= 7 else None})
        elif k == "P":
            v = [_num(x) for x in f[1:]]
            out.setdefault("building_pos", {})[v[0]] = {"tile": (v[1], v[2]), "pos": _pos(v[3], v[4])}
        elif k == "R":   # the random generator's state when it changed (helper/rngread.py)
            out.setdefault("rng", []).append({"ms": _num(f[1]), "t": _num(f[2]), "state": tuple(int(x, 16) for x in f[3:7])})
        elif k == "T":
            out["torn"] += 1
        elif k == "E":
            out.setdefault("errors", []).append(ln[2:])
    return out


def _pos(x, y):
    """(x, y), or None when the agent could not read it (NaN)."""
    return None if x != x or y != y else (x, y)


def tile_map(rows):
    """World position -> tile, fitted to the buildings: rows [(tileX, tileY, worldX, worldY)] (P lines or the probe's
    building_positions). An affine map by least squares (tile = A * world + b; a rotated building's pivot is not its
    tile corner, so the residual is a fraction of a tile, not 0). None with fewer than 3 usable rows."""
    rows = [r for r in rows if all(v == v for v in r)]
    if len(rows) < 3:
        return None
    import numpy as np
    W = np.array([[r[2], r[3], 1.0] for r in rows])
    T = np.array([[r[0], r[1]] for r in rows])
    coef, *_ = np.linalg.lstsq(W, T, rcond=None)
    res = np.abs(W @ coef - T)
    return {"n": len(rows), "x": [round(float(c), 6) for c in coef[:, 0]], "y": [round(float(c), 6) for c in coef[:, 1]],
            "max_residual": round(float(res.max()), 3), "median_residual": round(float(np.median(res)), 3)}


def to_tile(m, pos):
    """A world position as tile coordinates through tile_map()'s fit."""
    if not m or pos is None:
        return None
    x, y = pos
    return (m["x"][0] * x + m["x"][1] * y + m["x"][2], m["y"][0] * x + m["y"][1] * y + m["y"][2])


def launch_aim(p):
    """The first worker's aim as it was launched (its first line, before any bounce), or None: what the game launched
    with, bit for bit LastHarvestAim (38 of 38 traced harvests)."""
    first = min((evs[0] for evs in p["balls"].values() if evs), key=lambda e: e["t"], default=None)
    return tuple(first["aim"]) if first and first["bounces"] == 0 else None


def frame_dts(p):
    """Every frame's dt that either reader saw: the frame reader's D lines and the samples' F lines, by game time (each
    misses a frame now and then; n-20261203-0740: D 45, F 22, both together 22)."""
    seen = {}
    for f in (p.get("dframes") or []) + p["frames"]:
        seen.setdefault(f["t"], f["dt"])
    return [seen[t] for t in sorted(seen)]


COUNTER_KEYS = ("gold", "wheat", "wood", "stone", "gem")


def counters(p):
    """The harvest's own counters (BaseMgr ResourcesGathered gold, wheat, wood, stone, gem): the last F line's, or None
    when the trace has none. The game resets them to 0 at the launch, so the town's idle earnings credited at the load
    (which the save difference includes) are not in them, and the last Gold Mine payouts still flying when the game
    writes the save are (director, 3 Dec: forecast vs actual compares with these, not with the save difference).
    "before_launch": what they held before the reset (the load's idle earnings), when the trace saw it."""
    fr = [f for f in p["frames"] if f.get("gathered")]
    if not fr:
        return None
    out = {k: int(v or 0) for k, v in zip(COUNTER_KEYS, fr[-1]["gathered"])}
    resets = [i for i in range(1, len(fr)) if any(fr[i - 1]["gathered"]) and not any(fr[i]["gathered"])]
    if resets:
        out["before_launch"] = {k: int(v or 0) for k, v in zip(COUNTER_KEYS, fr[resets[-1] - 1]["gathered"])}
    return out


TRAP_GAIN = 3       # a B line that adds this many bounces or more (one frame, as the sample thread samples every frame) ...
TRAP_RUN = 10       # ... this many lines in a row: a worker wedged between two colliders (n-20261203-0917: speed 20 -> 100,
                    # +10 bounces every frame for 240 frames, 1,830 of the harvest's 2,891 worker bounces)
LOST_SHARE = 0.10   # bounces beyond one per line, outside wedges, above this share of the bounces: B lines lost


def bounce_lines(p):
    """Do the B lines account for the workers' NumBounces? A bounce changes a worker's key, so each frame with a bounce
    has a line; a line adds more than one bounce only when several fell in one frame or the frame was not sampled
    (n-20261203-0833 .. 0855: 1.8-2.6 % extra). A worker wedged between two colliders adds several bounces every frame
    (a wedge: TRAP_RUN lines in a row of TRAP_GAIN or more); those are counted apart. `lost` when the extra bounces
    outside wedges pass LOST_SHARE: lines dropped by the reader, not by the game."""
    lines = extra = bounces = 0
    traps = []
    for ball, evs in p["balls"].items():
        prev = 0
        gains = []
        for e in evs:
            g = e["bounces"] - prev
            prev = e["bounces"]
            gains.append(g)
        i = 0
        while i < len(gains):   # wedges: runs of big gains (one smaller gain inside a run does not end it)
            j = i
            while j < len(gains) and (gains[j] >= TRAP_GAIN or (j > i and j + 1 < len(gains) and gains[j + 1] >= TRAP_GAIN
                                                                 and gains[j] >= 0)):
                j += 1
            if sum(1 for g in gains[i:j] if g >= TRAP_GAIN) >= TRAP_RUN:   # TRAP_RUN big lines, not bridges
                traps.append({"ball": ball, "char": evs[i]["char"], "t": evs[i]["t"], "t_end": evs[j - 1]["t"], "lines": j - i,
                              "bounces": sum(gains[i:j]), "speed": max(e["speed"] for e in evs[i:j])})
                gains[i:j] = [0] * (j - i)
                i = j
            else:
                i = j + 1 if j == i else j
        for g in gains:
            if g > 0:
                lines += 1
                extra += g - 1
                bounces += g
    return {"bounce_lines": lines, "bounces_outside_wedges": bounces, "extra": extra,
            "extra_share": round(extra / bounces, 4) if bounces else 0.0, "wedges": traps,
            "wedge_bounces": sum(t["bounces"] for t in traps), "lost": bool(bounces) and extra / bounces > LOST_SHARE}


def summary(p):
    """A few counts for a job report, and the harvest's own counters ("gathered": counters())."""
    hits = 0
    for evs in p["buildings"].values():
        b = [e["bounces"] for e in evs]
        hits += max(b) - min(b) if b else 0
    bounces = sum(max(e["bounces"] for e in evs) for evs in p["balls"].values())
    bl = bounce_lines(p)
    with_pos = sum(1 for evs in p["balls"].values() for e in evs if e.get("pos"))
    return {"frames": len(p["frames"]), "frame_reader_frames": len(p.get("dframes") or []), "workers": len(p["balls"]), "worker_bounces": bounces,
            "worker_lines_with_position": with_pos,
            "building_hits": hits, "torn": p["torn"], "bounce_lines": bl["bounce_lines"], "wedge_bounces": bl["wedge_bounces"],
            "wedges": bl["wedges"], "bounce_extra_share": bl["extra_share"], "bounce_lines_lost": bl["lost"],
            "gathered": counters(p), "launch_aim": launch_aim(p), "rng_lines": len(p.get("rng") or []),
            "rng": p.get("rng_header")}


def main(ssh_host, work, secs=0):
    """mem-probe: the agent, the layout checked on the running game, an optional idle trace, closed again."""
    import time
    from .agent import AgentHost
    h = AgentHost(ssh_host, work, monitor=(0, 0, 2560, 1509))
    try:
        if not h.game_running():
            print("the game is not running: nothing to probe")
            return 1
        print(json.dumps(probe(h), indent=1))
        from . import rngread
        print(json.dumps({"rng": rngread.read(h)}))
        if secs:
            print(json.dumps(start(h, secs + 10)))
            time.sleep(secs)
            info, text = stop(h)
            print(json.dumps(info))
            parsed = parse(text)
            print(json.dumps(summary(parsed)))
            from . import framerate
            print(json.dumps({"frame_rate": framerate.record(frame_dts(parsed), "mem-probe")}))
            d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "now")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, time.strftime("memtrace-probe-%Y%m%d-%H%M%S.csv"))
            with open(path, "w") as f:
                f.write(text)
            print(f"trace kept: {path}")
        return 0
    finally:
        h.close()
