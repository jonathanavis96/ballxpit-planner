"""Layout + harvest in one command, with the game open or closed (asked 2026-12-02 23:47 and 2026-12-03 00:20):

    game open   -> its window must be the one on the game monitor (else stop and ask) -> pause-menu save -> quit
    game closed -> copy that save -> [--search: search + simulate on that exact save] -> write layout + launch + worker
                   order -> relaunch -> Continue -> close known notices -> aim -> check -> record -> launch -> summary
                   -> read the save back -> forecast vs actual; the recording trimmed (and copied to Downloads)

Never open, save, simulate, close again: the search runs on the save the game wrote on the way out, while the game
is closed. Everything goes through one agent connection (helper/agent.py). While the search runs, the Steam cloud check
and the backup run beside it. Every step's time is in the report (job.json "timings").
"""
import datetime
import json
import os
import subprocess
import sys
import threading
import time

from .config import ROOT

SEARCH_DEFAULTS = {"seconds": 120, "goal": "build", "aim": "scripted"}


def run(game, job, plan, o, search=None):
    """plan: a plan dict, or None with search={seconds, goal, aim, extra} to make one from the save."""
    from . import harvest
    h = game.host
    # 0. the game: if it runs, its window must be on the game monitor; save through the pause menu, then quit
    ws = h.window_state()
    if ws.get("running"):
        if not ws.get("window") or not ws.get("on_game_monitor"):
            job.fail("game window", f"BALL x PIT is running but its window is {ws.get('window')}, not on the game "
                                    "monitor: nothing pressed. Put the game on the left monitor (or close it) and ask "
                                    "again")
        job.ok("game window", f"running, window {ws['window']} on the game monitor")
        game.step_quit(job, save_first=True)
    else:
        job.ok("game window", "the game is closed: no pause-menu save needed")

    # 1. that save, copied here
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    d = os.path.join(ROOT, "data", "now", ts)
    os.makedirs(d, exist_ok=True)
    data = game.read_save()
    raw = os.path.join(d, "meta1.yankai")
    with open(raw, "wb") as f:
        f.write(data)
    from .host import sha1_bytes
    sha = sha1_bytes(data)
    job.result["save_copy"] = os.path.relpath(raw, ROOT)
    job.ok("copy the save", f"meta1.yankai {sha[:12]} ({len(data)} bytes) -> {os.path.relpath(raw, ROOT)}")

    # 2. the plan: given, or searched on that exact save while the cloud check and the backup run beside it
    if plan is None:
        s = dict(SEARCH_DEFAULTS, **(search or {}))
        prep = {}

        def prepare():
            try:
                prep["sha"] = game.step_cloud(job)
                prep["bid"] = game.new_backup_id()
                prep["hashes"] = game.step_backup(job, prep["bid"])
            except Exception as e:  # the apply job does them again, in order, if this did not finish
                prep["error"] = e
        t = threading.Thread(target=prepare, daemon=True)
        t.start()
        t0 = time.monotonic()
        cmd = [sys.executable, os.path.join(ROOT, "tools", "layout_now.py"), "--raw", raw, "--dir", d,
               "--seconds", str(s["seconds"]), "--goal", s["goal"], "--aim", s["aim"],
               # the forecast's clock: the launch comes about a minute after the search (pick, write, relaunch)
               "--launch-in", str(float(s["seconds"]) + 60), "--restart-at-launch", "30"] + list(s.get("extra") or [])
        with open(os.path.join(d, "now-search.txt"), "w") as out:
            r = subprocess.run(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        t.join()
        if r.returncode:
            job.fail("search", f"tools/layout_now.py failed ({r.returncode}); see {os.path.relpath(d, ROOT)}"
                               "/now-search.txt")
        with open(os.path.join(d, "plan.json")) as f:
            plan = json.load(f)
        job.result["plan"] = os.path.relpath(os.path.join(d, "plan.json"), ROOT)
        job.ok("search", f"{s['seconds']} s budget, goal {s['goal']}, {s['aim']} aim: done in "
                         f"{time.monotonic() - t0:.0f} s; plan {job.result['plan']} (summary.txt beside it)")
        if "error" not in prep and prep.get("hashes", {}).get("meta1.yankai") == sha:
            game.prepared = prep  # run_apply skips the cloud check and the backup it would repeat
    else:
        job.result["plan"] = "given"

    # 3. the harvest job: write layout + launch + order, relaunch, Continue, aim, check, launch, report
    harvest.validate(plan, o)
    harvest.run(game, job, plan, o)
    fc, got = job.result.get("forecast") or {}, job.result.get("gathered") or {}
    if fc:
        names = {"gold": "kGold", "stone": "kStone", "wheat": "kWheat", "wood": "kWood"}
        job.result["forecast_vs_actual"] = {
            k: {"forecast": fc[k].get("median") if isinstance(fc.get(k), dict) else fc.get(k),
                "range": [fc[k].get("p10"), fc[k].get("p90")] if isinstance(fc.get(k), dict) else None,
                "actual": got.get(v)} for k, v in names.items() if k in fc}


def report(job):
    """The text printed at the end: per-step timings, forecast vs actual, the recording."""
    r = job.to_json()
    res = r.get("result", {})
    lines = ["", "Step timings (seconds):"]
    for t in res.get("timings") or [{"step": s["name"], "secs": s.get("secs"), "at": s.get("at")}
                                     for s in r["steps"]]:
        lines.append(f"  {t['step']:34s} {t['secs'] if t['secs'] is not None else '-':>7}   at {t['at']}")
    if res.get("forecast_vs_actual"):
        lines += ["", "Forecast vs actual:"]
        for k, v in res["forecast_vs_actual"].items():
            rg = v.get("range") or [None, None]
            lines.append(f"  {k:6s} forecast {v['forecast']} [{rg[0]}-{rg[1]}]   actual {v['actual']}")
    for k in ("recording", "recording_trimmed", "downloads"):
        if res.get(k):
            lines.append(f"{k}: {res[k]}")
    if res.get("agent_calls"):
        top = list(res["agent_calls"].items())[:6]
        lines.append("agent calls (most time): " + ", ".join(f"{k} {v['calls']}x {v['secs']} s" for k, v in top))
    return "\n".join(lines)
