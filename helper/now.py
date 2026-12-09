"""Layout + harvest in one command, with the game open or closed (asked 2026-12-02 23:47 and 2026-12-03 00:20):

    game open   -> its window must be the one on the game monitor (else stop and ask) -> pause-menu save -> quit
    game closed -> copy that save -> [--search: search + simulate on that exact save] -> write layout + launch + worker
                   order -> relaunch -> Continue -> close known notices -> aim -> check -> record -> launch -> summary
                   -> read the save back -> forecast vs actual; the recording trimmed (and copied to Downloads)

Never open, save, simulate, close again: the search runs on the save the game wrote on the way out, while the game
is closed. Everything goes through one agent connection (helper/agent.py). While the search runs, the Steam cloud check
and the backup run beside it. Every step's time is in the report (job.json "timings").

Pressed before the harvest is due (the game running, the harvest back in EARLY_MIN_S or more by the save's clocks;
director, 4 Dec 09:1x): the search runs at once on a read-only copy of the live save, and the frame time is chosen, while
he plays; the job then waits until the harvest is due, saves through the pause menu and quits. When the save the game
wrote on the way out has the same buildings, tiles and characters as the copy searched (layout_signature: only stock and
clocks differ), that plan is written without a second search (its forecast is made again at the harvest, from that
save); otherwise the search runs on that save as above. Nothing is searched unless he asks (the button, --search).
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

SEARCH_DEFAULTS = {"seconds": 120, "goal": "build", "aim": "scripted", "early": True}
# the job shows no Buy next (the website has its own), and the harvest waits for the search's command to end
NO_BUY_NEXT = ("--no-buy-next",)
EARLY_MIN_S = 60     # the harvest back in less than this: no early search (the search alone takes 2-4 minutes)
WAIT_TICK_S = 10     # the wait looks at the game this often (still running? due by a new save?)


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
    srch = dict(SEARCH_DEFAULTS, **(search or {}))
    if not (plan is None and srch.get("early") and h.game_running()):
        # before the game is quit or anything searched or written; a search first gives the harvest its time. Pressed
        # early with the game running: _early waits for the harvest itself (and checks it as before when due soon)
        harvest.harvest_ready(game, job, game.read_save(), o, allow=0 if plan is not None else srch["seconds"])
    early = None
    if o.get("fixed_dt"):   # the game's frame settings read beside the first steps, for the frame time chosen below
        harvest.prefetch_frame_settings(game, job)
    # 0. the game: if it runs, its window must be on the game monitor; save through the pause menu, then quit
    ws = h.window_state()
    if ws.get("running"):
        if not ws.get("window") or not ws.get("on_game_monitor"):
            job.fail("game window", f"BALL x PIT is running but its window is {ws.get('window')}, not on the game "
                                    "monitor: nothing pressed. Put the game on the left monitor (or close it) and ask "
                                    "again")
        job.ok("game window", f"running, window {ws['window']} on the game monitor")
        if plan is None and (search or {}).get("early", SEARCH_DEFAULTS["early"]):
            early = _early(game, job, o, srch)
            if early is not None:   # it waited until the save's clocks said the harvest is due
                job.ready_checked = True
        if o.get("fixed_dt") and getattr(job, "fixed_choice", None) is None:
            # the frame time the PC holds, measured while the game runs (the search scores at it)
            harvest.fixed_dt_choose(game, job, o, plan, measure_now=True)
        if early is not None and not h.game_running():   # he closed it during the wait: it saved on the way out
            job.ok("game window", "the game was closed during the wait: no pause-menu save needed")
        else:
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

    # 1b. searched during the wait: that plan, when the town the game saved on the way out is the one searched
    if early is not None:
        diff = signature_diff(early["sig"], layout_signature(_root(data)))
        job.result["early_search"] = dict(job.result.get("early_search") or {}, same_town=not diff, changed=diff)
        if diff:
            job.log(f"the town changed while the job waited ({'; '.join(diff)}): the plan searched during the wait is "
                    "not used; searching again on the save the game wrote")
        else:
            plan = early["plan"]
            job.result["plan"] = early["plan_path"]
            job.ok("same town", "the save the game wrote on the way out has the buildings, tiles and characters the "
                                f"search during the wait had: its plan ({early['plan_path']}) is written, no second "
                                "search; the forecast is made again at the harvest from this save")

    # 2. the plan: given, searched during the wait (1b), or searched on that exact save while the cloud check and the
    # backup run beside it
    if early is not None and plan is early["plan"]:
        pass
    elif plan is None:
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
               "--launch-in", str(float(s["seconds"]) + 60), "--restart-at-launch", "30", *NO_BUY_NEXT] + list(s.get("extra") or [])
        fc = getattr(job, "fixed_choice", None)
        if fc:  # the plan is scored at the frame length it will be harvested at
            cmd += ["--frame-dt", repr(fc["dt"])]
        rc = _search_run(cmd, d)
        t.join()
        if rc:
            job.fail("search", f"tools/layout_now.py failed ({rc}); see {paths.rel(d, ROOT)}"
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
    # 3. the harvest job: write layout + launch + order + workers, relaunch, Continue, aim, check, launch, report
    harvest.validate(plan, o)
    harvest.run(game, job, plan, o)
    note_forecast_vs_actual(job)


def _search_run(cmd, d):
    """tools/layout_now.py with its output in d/now-search.txt; its exit code."""
    with open(os.path.join(d, "now-search.txt"), "w") as out:
        return subprocess.run(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT).returncode


def _root(data):
    import save_layout
    return save_layout.parse(data)


def _items(v):
    if isinstance(v, dict):
        v = v.get("$items", v.get("$array", v))
    return v


def layout_signature(root):
    """What a layout search depends on besides stock and clocks: every building (id, type, place, rotation, upgrade
    level and points, state, worker, a Gatherer's Hut's aim), the purchased tiles, every character (type, unlocked, level,
    the building it works, its harvest upgrades), the worker order, the blueprints held. Timers, held resources, stock
    and the world clock are left out: they move while the game simply runs."""
    import save_layout as sl
    blds = sorted((b["Id"], b["Type"], round(float(b["X"]), 4), round(float(b["Y"]), 4), b["Rotation"],
                   b.get("UpgradeLvl"), b.get("UpgradePts"), b.get("CurState"), b.get("WorkerChar"),
                   json.dumps(_items(b.get("LauncherAimDir")))) for b in sl.buildings(root))
    chars = sorted((c["Type"], bool(c.get("IsUnlocked")), c.get("Lvl"), c.get("WorkerBuildingId"),
                    json.dumps(sorted((u["Type"], u["Lvl"]) for u in sl.arr(c.get("HarvestUpgrades") or []) or [])))
                   for c in sl.arr(root.get("Chars") or []))
    bps = sorted(b["TgtBuilding"] for b in sl.arr(root.get("Blueprints") or []) if b.get("HasBlueprint"))
    return {"buildings": blds, "tiles": sorted(sl.purchased_tiles(root)), "characters": chars,
            "worker order": list(sl.arr(root.get("CharWorkerOrder") or [])), "blueprints": bps}


def signature_diff(a, b):
    """[what differs, in words] between two layout_signature()s; [] when the town is the same for a search."""
    out = []
    for k in ("buildings", "tiles", "characters", "worker order", "blueprints"):
        x, y = a.get(k), b.get(k)
        if x == y:
            continue
        if k in ("buildings", "characters") and isinstance(x, list) and isinstance(y, list):
            n = len(set(map(tuple, x)) ^ set(map(tuple, y)))
            out.append(f"{k}: {n} entr{'y' if n == 1 else 'ies'} differ")
        else:
            out.append(f"{k} differ")
    return out


def due_left(game):
    """(save bytes, seconds until the harvest is due by the live save's clocks and age; None: unknown). Read only."""
    from .autoharvest import clocks, due_in
    data = game.read_save()
    try:   # every host's snapshot (the agent's, ssh PowerShell, a local one; Codex #196: not the agent's call alone)
        mt = (game.host.snapshot(game.save_dir(), []).get("save") or {}).get("mtime")
        age = max(0.0, time.time() - float(mt)) if mt else 0.0
    except Exception:
        age = 0.0   # the save's own clocks only: the due time is then late, never early
    return data, due_in(clocks(data), age)


def _early(game, job, o, s):
    """Pressed before the harvest is due: the frame time chosen and the search run now, on a read-only copy of the live
    save, then wait until it is due. Returns {plan, plan_path, sig} or None (due within EARLY_MIN_S, or unknown: the job
    goes on as before). Touches nothing in the game: the save is read, the frame time measured (read only)."""
    from . import harvest
    try:
        data, left = due_left(game)
    except Exception as e:
        job.log(f"early search: the harvest's due time could not be read ({type(e).__name__}: {e}); going on as usual")
        return None
    if left is None or left < EARLY_MIN_S:
        job.log("early search: " + ("the save has no harvest clocks" if left is None else
                                    f"the harvest is due in {left} s") + ": searching after the save as usual")
        return None
    t0 = time.monotonic()
    job.plan = [dict(st, secs=left) if st["id"] == "wait" else st for st in steps.plan("now-early")]
    job.result["early_search"] = {"due_in_s": left}
    if o.get("fixed_dt"):  # read during the wait, not after the due time (measured while the game runs)
        harvest.fixed_dt_choose(game, job, o, None, measure_now=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    d = _new_dir(NOW_DIR, ts + "-early")
    raw = os.path.join(d, "meta1.yankai")
    with open(raw, "wb") as f:
        f.write(data)
    job.doing("presearch")   # the overlay stays off the screen: he plays meanwhile (helper/overlay.py HIDDEN)
    t_s = time.monotonic()
    launch_in = max(0.0, left - (time.monotonic() - t0)) + 60  # the launch about a minute after the harvest is due
    cmd = [sys.executable, os.path.join(ROOT, "tools", "layout_now.py"), "--raw", raw, "--dir", d,
           "--seconds", str(s["seconds"]), "--goal", s["goal"], "--aim", s["aim"],
           "--launch-in", str(launch_in), "--restart-at-launch", "30", *NO_BUY_NEXT] + list(s.get("extra") or [])
    fc = getattr(job, "fixed_choice", None)
    if fc:
        cmd += ["--frame-dt", repr(fc["dt"])]
    rc = _search_run(cmd, d)
    if rc:
        job.fail("search", f"tools/layout_now.py failed ({rc}) on the live save's copy; see {paths.rel(d, ROOT)}"
                           "/now-search.txt")
    with open(os.path.join(d, "plan.json")) as f:
        plan = json.load(f)
    plan_path = paths.rel(os.path.join(d, "plan.json"), ROOT)
    secs = time.monotonic() - t_s
    job.ok("search", f"{s['seconds']} s budget, goal {s['goal']}, {s['aim']} aim, on a read-only copy of the live save "
                     f"(the harvest due in {left} s): done in {secs:.0f} s, before the harvest is due; plan {plan_path}")
    job.result["early_search"].update(search_s=round(secs, 1), plan=plan_path, save_copy=paths.rel(raw, ROOT))
    _wait_due(game, job, t0 + left)
    return {"plan": plan, "plan_path": plan_path, "sig": layout_signature(_root(data))}


def _wait_due(game, job, due_at):
    """Wait until the harvest is due (time.monotonic() due_at), looking every WAIT_TICK_S: the game closed goes on at
    once; at the time, the live save is asked again (a later save can say it is a little later)."""
    job.doing("wait")
    t0 = time.monotonic()
    h = game.host
    for _ in range(3):
        while time.monotonic() < due_at:
            game.sleep(min(WAIT_TICK_S, max(0.0, due_at - time.monotonic())))
            if not h.game_running():
                job.ok("wait", f"the game was closed after {time.monotonic() - t0:.0f} s: going on")
                return
        try:
            _, left = due_left(game)
        except Exception:
            left = 0
        if not left:
            break
        due_at = time.monotonic() + left
    job.result.setdefault("early_search", {})["waited_s"] = round(time.monotonic() - t0, 1)
    job.ok("wait", f"waited {time.monotonic() - t0:.0f} s after the search: "
                   + ("the harvest is due" if not left else f"the save still says {left} s; going on (3 looks)"))


def note_forecast_vs_actual(job):
    """job.result["forecast_vs_actual"] from the harvest job's forecast, when it has one (also helper/autoharvest*.py)."""
    fc = job.result.get("forecast") or {}
    if fc:
        job.result["forecast_vs_actual"] = forecast_vs_actual(fc, job.result)
    return job.result.get("forecast_vs_actual")


SAVE_KEYS = {"gold": "kGold", "stone": "kStone", "wheat": "kWheat", "wood": "kWood"}


def forecast_vs_actual(fc, result):
    """{resource: {forecast, range, actual, source[, saves, later]}}. actual: the harvest's own counter as the job read
    it (result.harvest_gathered: at its first standstill after the clock ran out, harvest.py _read_counter; "later":
    what the town's harvesters sent after that, not part of the forecast); else the counters of the job's memory trace
    (helper/memtrace.counters: reset at the launch, so without the idle earnings the load credits, and with the last
    Gold Mine payouts the save after misses); else the save difference, marked as such. The save difference is kept
    beside the counters ("saves") for comparison."""
    cnt = (result.get("mem_trace") or {}).get("gathered")
    hg = result.get("harvest_gathered") or {}
    later = result.get("harvest_gathered_later") or {}
    got = result.get("gathered") or {}
    out = {}
    for k, v in SAVE_KEYS.items():
        if k not in fc:
            continue
        f = fc[k]
        row = {"forecast": f.get("median") if isinstance(f, dict) else f,
               "range": [f.get("p10"), f.get("p90")] if isinstance(f, dict) else None}
        if hg.get(v) is not None:
            row.update(actual=hg.get(v), source="counters", saves=got.get(v))
            if later.get(v):
                row["later"] = later[v]
        elif cnt is not None:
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
            if v.get("later"):
                src += f"; {v['later']} more from the town's harvesters after the harvest"
            lines.append(f"  {k:6s} forecast {v['forecast']} [{rg[0]}-{rg[1]}]   actual {v['actual']} ({src})")
    for k in ("recording", "recording_trimmed", "downloads"):
        if res.get(k):
            lines.append(f"{k}: {res[k]}")
    if res.get("agent_calls"):
        top = list(res["agent_calls"].items())[:6]
        lines.append("agent calls (most time): " + ", ".join(f"{k} {v['calls']}x {v['secs']} s" for k, v in top))
    return "\n".join(lines)
