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

from . import steps
from .config import FROZEN, HOME_DIR, ROOT
sys.path.insert(0, os.path.join(ROOT, "tools"))
import paths  # noqa: E402  (tools/paths.py)

SEARCH_DEFAULTS = {"seconds": 120, "goal": "build", "aim": "scripted"}


# each Harvest now's save copy, plan and summary; in ballxpit-helper.exe ROOT is the unpacked bundle (deleted when the
# program exits), so they go beside the program instead
NOW_DIR = os.path.join(HOME_DIR, "now") if FROZEN else os.path.join(ROOT, "data", "now")


def _new_dir(parent, ts):
    """parent/ts made new, else parent/ts-2, -3, ...: two runs in the same second (the selftest runs them side by
    side) never share, or remove, each other's folder."""
    os.makedirs(parent, exist_ok=True)
    for n in range(1, 1000):
        d = os.path.join(parent, ts if n == 1 else f"{ts}-{n}")
        try:
            os.mkdir(d)
            return d
        except FileExistsError:
            continue
    raise RuntimeError(f"no free folder for {ts} in {parent}")


from .harvest import force_names, plan_refusal  # noqa: E402,F401  (the gate lives in harvest.validate, every caller's path)


def run(game, job, plan, o, search=None):
    """plan: a plan dict, or None with search={seconds, goal, aim, extra} to make one from the save."""
    if plan is None and FROZEN:  # refused before the game is touched
        job.fail("search", "ballxpit-helper.exe does not search for a layout (the website makes the plan and sends it "
                           "with Harvest now); run the search from the repository (python3 -m helper now --search)")
    from . import engine, harvest
    why = engine.problem()
    if why:  # before the game is touched
        job.fail("engine", f"this helper cannot harvest: {why}; nothing touched")
    if plan is not None:
        job.plan = steps.plan("now", skip=("search",))
    h = game.host
    # 0. the game: if it runs, its window must be on the game monitor; save through the pause menu, then quit
    ws = h.window_state()
    if ws.get("running"):
        if not ws.get("window") or not ws.get("on_game_monitor"):
            job.fail("game window", f"BALL x PIT is running but its window is {ws.get('window')}, not on the game "
                                    "monitor: nothing pressed. Put the game on the left monitor (or close it) and ask "
                                    "again")
        job.ok("game window", f"running, window {ws['window']} on the game monitor")
        if o.get("fixed_dt"):  # the frame time the PC holds, measured while the game runs (the search scores at it)
            harvest.fixed_dt_choose(game, job, o, plan, measure_now=True)
        game.step_quit(job, save_first=True)
    else:
        job.ok("game window", "the game is closed: no pause-menu save needed")
    if o.get("fixed_dt") and getattr(job, "fixed_choice", None) is None:
        harvest.fixed_dt_choose(game, job, o, plan, measure_now=False)  # the stored measurement or the refresh rate

    # 1. that save, copied here
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    d = _new_dir(NOW_DIR, ts)
    data = game.read_save()
    raw = os.path.join(d, "meta1.yankai")
    with open(raw, "wb") as f:
        f.write(data)
    from .host import sha1_bytes
    sha = sha1_bytes(data)
    job.result["save_copy"] = paths.rel(raw, ROOT)
    job.ok("copy the save", f"meta1.yankai {sha[:12]} ({len(data)} bytes) -> {paths.rel(raw, ROOT)}")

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
        job.doing("search")
        t0 = time.monotonic()
        cmd = [sys.executable, os.path.join(ROOT, "tools", "layout_now.py"), "--raw", raw, "--dir", d,
               "--seconds", str(s["seconds"]), "--goal", s["goal"], "--aim", s["aim"],
               # the forecast's clock: the launch comes about a minute after the search (pick, write, relaunch)
               "--launch-in", str(float(s["seconds"]) + 60), "--restart-at-launch", "30"] + list(s.get("extra") or [])
        fc = getattr(job, "fixed_choice", None)
        if fc:  # the plan is scored at the frame length it will be harvested at
            cmd += ["--frame-dt", repr(fc["dt"])]
        with open(os.path.join(d, "now-search.txt"), "w") as out:
            r = subprocess.run(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        t.join()
        if r.returncode:
            job.fail("search", f"tools/layout_now.py failed ({r.returncode}); see {paths.rel(d, ROOT)}"
                               "/now-search.txt")
        with open(os.path.join(d, "plan.json")) as f:
            plan = json.load(f)
        job.result["plan"] = paths.rel(os.path.join(d, "plan.json"), ROOT)
        job.ok("search", f"{s['seconds']} s budget, goal {s['goal']}, {s['aim']} aim: done in "
                         f"{time.monotonic() - t0:.0f} s; plan {job.result['plan']} (summary.txt beside it)")
        if "error" not in prep and prep.get("hashes", {}).get("meta1.yankai") == sha:
            game.prepared = prep  # run_apply skips the cloud check and the backup it would repeat
    else:
        job.result["plan"] = "given"

    why = plan_refusal(plan, o.get("force"))
    if why:
        job.fail("plan", why)
    if plan_refusal(plan):  # not acceptable, and the force given covers every rule it fails
        names = sorted(force_names(o.get("force")) - {"*"})
        job.ok("plan", "--force" + (" " + ",".join(names) if names else "") + ": writing it although "
               + plan_refusal(plan))
    # 3. the harvest job: write layout + launch + order, relaunch, Continue, aim, check, launch, report
    harvest.validate(plan, o)
    harvest.run(game, job, plan, o)
    note_forecast_vs_actual(job)


def note_forecast_vs_actual(job):
    """job.result["forecast_vs_actual"] from the harvest job's forecast, when it has one (also helper/autoharvest*.py)."""
    fc = job.result.get("forecast") or {}
    if fc:
        job.result["forecast_vs_actual"] = forecast_vs_actual(fc, job.result)
    return job.result.get("forecast_vs_actual")


SAVE_KEYS = {"gold": "kGold", "stone": "kStone", "wheat": "kWheat", "wood": "kWood"}


def forecast_vs_actual(fc, result):
    """{resource: {forecast, range, actual, source[, saves]}}. actual: the harvest's own counters when the job kept a
    memory trace (helper/memtrace.counters: reset at the launch, so without the idle earnings the load credits, and
    with the last Gold Mine payouts the save after misses); else the save difference, marked as such. The save
    difference is kept beside the counters ("saves") for comparison."""
    cnt = (result.get("mem_trace") or {}).get("gathered")
    got = result.get("gathered") or {}
    out = {}
    for k, v in SAVE_KEYS.items():
        if k not in fc:
            continue
        f = fc[k]
        row = {"forecast": f.get("median") if isinstance(f, dict) else f,
               "range": [f.get("p10"), f.get("p90")] if isinstance(f, dict) else None}
        if cnt is not None:
            row.update(actual=cnt.get(k), source="counters", saves=got.get(v))
        else:
            row.update(actual=got.get(v), source="saves")
        out[k] = row
    return out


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
            src = ("the harvest's counters" + (f"; the save difference {v['saves']}" if v.get("saves") is not None
                                               else "") if v.get("source") == "counters" else
                   "the save difference: no memory trace, so it includes the idle earnings credited at the load")
            lines.append(f"  {k:6s} forecast {v['forecast']} [{rg[0]}-{rg[1]}]   actual {v['actual']} ({src})")
    for k in ("recording", "recording_trimmed", "downloads"):
        if res.get(k):
            lines.append(f"{k}: {res[k]}")
    if res.get("agent_calls"):
        top = list(res["agent_calls"].items())[:6]
        lines.append("agent calls (most time): " + ", ".join(f"{k} {v['calls']}x {v['secs']} s" for k, v in top))
    return "\n".join(lines)
