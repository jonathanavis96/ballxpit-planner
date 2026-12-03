"""A read-only trace of a harvest from the game's own objects (notes/live-trace.md).

The job agent (helper/agent/BxpAgent.cs, ops mem_probe / mem_trace_start / mem_trace_stop) opens the game process with
PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION and reads it with ReadProcessMemory: no write, no injection, no
install. Where to read is helper/mem_layout.json (tools/mem_layout.py, from the game's metadata dump); every class
pointer is checked by name before use, so after a game update the trace fails instead of reading wrong numbers.

    python3 -m helper mem-probe [--mem-secs N]   start the agent, check the layout against the running game (class
                                                 names, counts, frame time), optionally trace N seconds, close it

One sample per game frame. The trace (CSV lines, parse() reads them):
    F,ms,gameTime,gameDt,fixedDt,baseState,remainingSecs,nBalls[,gathered gold,wheat,wood,stone,gem]
    B,ms,gameTime,ball,char,state,numBounces,numWallBounces,speed,aimX,aimY,lastHitCollider,speedMult
    K,ms,gameTime,id,type,bouncesThisHarvest,upgradePts,upgradeLvl,state,held gold,wheat,wood,stone,gem
    D,ms,gameTime,gameDt,fixedDt[,gc0,gc1,gc2]    (the frame reader: TimeMgr only, ~0.5 ms polls, at the end; gc0-2:
                                                  the agent's own .NET collection counts, to match a gap to a pause)
    T,gameTime,gameTimeAfter                      (a sample the game's frame moved on during: torn)
    E,gameTime,message                            (a sample that failed to read: lost, the trace goes on)
B lines come when a worker changed (a bounce, a new aim, a new speed), K lines when a building did (a hit, a take,
build points, completion): the game's own bounce-by-bounce record of the harvest.
"""
import json
import os

LAYOUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mem_layout.json")


def layout():
    d = json.load(open(LAYOUT_PATH))
    return {k: v for k, v in d.items() if k != "about"}


def probe(h):
    hd, _ = h.call("mem_probe", layout=layout(), timeout=30)
    return {k: hd.get(k) for k in ("base_state", "remaining_secs", "game_time", "game_dt", "game_fixed_dt", "balls",
                                   "buildings", "building_ids", "read_ms", "classes")}


def start(h, max_secs=180):
    hd, _ = h.call("mem_trace_start", layout=layout(), max_secs=int(max_secs), timeout=30)
    return {"buildings": hd.get("buildings"), "t0_unix_ms": hd.get("t0_unix_ms")}


def stop(h):
    """(info, trace text)."""
    hd, data = h.call("mem_trace_stop", timeout=60)
    info = {k: hd.get(k) for k in ("samples", "frame_lines", "frame_timer", "torn", "error", "t0_unix_ms", "stop_unix_ms")}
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
                "speed": v[7], "aim": (v[8], v[9]), "hit_col": v[10], "speed_mult": v[11]})
        elif k == "K":
            v = [_num(x) for x in f[1:]]
            out["buildings"].setdefault(v[2], []).append({
                "ms": v[0], "t": v[1], "type": v[3], "bounces": v[4], "pts": v[5], "lvl": v[6], "state": v[7],
                "held": v[8:13]})
        elif k == "D":
            v = [_num(x) for x in f[1:]]
            out["dframes"].append({"ms": v[0], "t": v[1], "dt": v[2], "fixed_dt": v[3],
                                   "gc": tuple(v[4:7]) if len(v) >= 7 else None})
        elif k == "T":
            out["torn"] += 1
        elif k == "E":
            out.setdefault("errors", []).append(ln[2:])
    return out


def frame_dts(p):
    """Every frame's dt that either reader saw: the frame reader's D lines and the samples' F lines, by game time (each
    misses a frame now and then; n-20261203-0740: D 45, F 22, both together 22)."""
    seen = {}
    for f in (p.get("dframes") or []) + p["frames"]:
        seen.setdefault(f["t"], f["dt"])
    return [seen[t] for t in sorted(seen)]


def summary(p):
    """A few counts for a job report."""
    hits = 0
    for evs in p["buildings"].values():
        b = [e["bounces"] for e in evs]
        hits += max(b) - min(b) if b else 0
    bounces = sum(max(e["bounces"] for e in evs) for evs in p["balls"].values())
    return {"frames": len(p["frames"]), "frame_reader_frames": len(p.get("dframes") or []), "workers": len(p["balls"]), "worker_bounces": bounces,
            "building_hits": hits, "torn": p["torn"]}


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
