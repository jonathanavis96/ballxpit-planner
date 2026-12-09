"""The harvest job: launch a planned harvest exactly, check it from the screen before the click, and report what came
back. It drives the game the way scripts/act.ps1 does (game-monitor pixels; screenshots of that monitor only).

Steps (each one is a job step; any failure stops the job before the launch click, nothing is retried in a loop):
  1. read the save: the plan's launch (launch_exact) and worker order; every building the plan places must be in the
     save, as the layout writer resolves it (save_layout.resolve: a stale plan is refused), and the town must match
     the plan's positions (or --apply-layout writes them too; not with --keys, which never writes the save);
  1b. the aim preview: a launch the game would draw red and disable (bxp preview in the town of the
     save, after the plan's moves when they are written) is refused here, so nothing is written for it;
  2. write the launch (mode "save", the default): if LastHarvestX / LastHarvestAim do not already hold the plan's
     launch, run the apply job with it (quit the game, Steam cloud check, full backup, write, relaunch, Continue).
     The game places the launcher at LastHarvestX; the saved aim lasts only until the first frame of harvest mode,
     because the game re-aims at the cursor every frame (notes/harvest-aim.md, "How the game aims");
  2b. a fresh save (when nothing was written): Esc -> Main Menu makes the game write its save (helper/pause.py, once
     its templates are captured), Continue, town loaded; the forecast (step 9) starts from that save's stock;
  3. harvest mode: close any known notice (While You Were Gone, a character unlock, a harvest summary:
     close_notices), then click the Harvest (scythe) button when it is lit; refuse on an unknown dialog, the main
     menu (the Continue click did not register: ask, never loop) or anything unknown;
  4. camera: normalise the view (tools/harvest_model.py, "the standard view"): the mouse wheel at the screen centre
     NOTCHES_OUT notches out to the zoom-out limit, then the standard view's notches in (the nearest view on that
     ladder that shows the whole pit). A 30-row pit opens past the limit (its default zoom 92.99) and stays there:
     that is its standard view, and 90 (harvest mode already turned in) is accepted too, aimed in as itself. The aim uses the game-camera model's camera of that view (its zoom, and the pan
     the game sets from the pit's rows). Whether the frame is that view is decided from what every town has: the
     scenery outside the pit (a reference stored per view from the first accepted frame) or else the pit's rim
     (tools/harvest_camera.pit_fit: the purchased area's outline, any plots, any buildings or none); the town fit
     (buildings, boulders, free cells) only cross-checks and can refuse, never accept. Stop when the view is not the
     standard one (a pan, a missed notch). The aim frame is checked again the same way: it must not have moved;
  5. worker order: the game's order must be the plan's (it is not written through the save); otherwise stop and say
     which order to set by hand (--any-order goes on). The plan's staffing (who works where), when it has one, is
     written with the launch and checked here in the same way, and so is the plan's hut_aim (each Gatherer's Hut's
     direction, step "huts");
  6. aim: in mode "keys" (the launch was not written) first move the launcher with the arrow keys in a closed loop
     until the preview's launcher x is within 0.1 tile; then put the cursor on the integer pixel near the far end of
     the plan's aim ray that the model's camera of the standard view says aims nearest the plan (off the cells of
     buildings and resources where the ray has such a pixel: their hover card is drawn at the cursor), and read the
     whole preview back from one screenshot as a guard: the first segment and the bounce line after the first hit
     (tools/harvest_aim.read_bent), fitted against the simulator's preview of that launch in the town the game loaded
     (bxp preview, as BallPreview draws it): launcher x within 0.1 tile, the angle within
     max(0.5, 2.5 sigma) degrees and the dots on the fitted bent line (RMS 0.04 tile), or stop. The launcher x is
     held to the save's within the camera's error, so a short first leg does not trade x for the angle; the bounce
     line turns with the aim. A read that fails for want of dots gets one more look from the next pixel on the ray
     (aim-retry.png). Without a simulator town it reads the first straight segment only (detect / check);
  6c. the game's own aim (helper/aimread.py; on in every helper): before the preview is checked, the pixel and some
     neighbours are hovered and the aim the game would launch with is read from its memory (read-only); the pixel whose
     read aim is nearest the plan is kept, its exact float aim recorded (result.aim_read), the plan re-forecast at it
     (clearly worse than the plan's: other neighbours, else refused), and the click goes out only while the game still
     holds those float bits. When it cannot be read (a game update moved the layout, no agent, --no-read-aim) the
     camera model aims, and the aim step says CAMERA MODEL AIM and why (result.aim_by);
  7. (--dry-run stops here) launch: start the recording (remote mode), click without moving the cursor (the click is
     skipped if the cursor moved since the check);
  8. summary: wait for the dialog, keep the "A Bountiful Harvest" summary, close it and any unlock notices;
  9. read the save again once the game has written it: the launch it recorded against the plan, and the resources
     gathered (the save's NumResources before and after), next to the engine's forecast from the save before (bxp
     forecast) at the recorded launch;
 10. log the exact pair (cursor pixel -> recorded launch, its view and the measured aim error: recorded angle minus
     the angle the pixel was to aim) in data/harvest-aim-log.jsonl and refit the camera model on every pair
     (tools/harvest_model.refit: per-view residual check and leave-one-out), reporting the expected aim error.
"""
import datetime
import json
import math
import os
import struct
import subprocess
import sys
import threading
import time

from . import aimread, aimwrite, engine, fixeddt, memcheck, pause
from .config import FROZEN, ROOT
from .host import HostError, sha1_bytes

sys.path.insert(0, os.path.join(ROOT, "tools"))
import paths  # noqa: E402  (tools/paths.py)
import game_view as gv  # noqa: E402
import harvest_aim as ha  # noqa: E402
import harvest_camera as hc  # noqa: E402
import harvest_model as hm  # noqa: E402
import numpy as np  # noqa: E402
import save_layout  # noqa: E402
from decode_save import arr, enum_name, res as res_of  # noqa: E402
from enums import CHAR_TYPE  # noqa: E402

PARK_MS = 100       # the cursor parked mid-screen before a town or harvest-mode look (no hover card there)
TOWN_FADE_S = 4.0   # after a load the town fades in: a look that is not yet the lit town is taken again until then
# the cursor on the aim pixel before the aim frame: the game re-aims at the cursor every frame (240 fps), so the
# preview is redrawn within a few ms; a frame taken before it would show the parked cursor's preview, which the check
# refuses (it never passes the plan by accident)
AIM_SETTLE_MS = 300
CAMERA_MOVE_TOL = 0.25  # tiles: the aim frame's camera against the fitted one (two fits of one view: <= 0.15)
# a notice's Cool click: the screen looked at again every CLOSE_POLL_MS until it shows the town or harvest mode, at most
# CLOSE_WAIT_MS after the click (the old fixed wait); only such a settled frame ends it early, so a dialog that is still
# there, the next notice, or a frame mid-fade is judged at CLOSE_WAIT_MS exactly as before
CLOSE_WAIT_MS = 1800
CLOSE_FIRST_MS = 300
CLOSE_POLL_MS = 200
SAVE_AT_CLOSE_S = 3.0   # the game writes its save as the harvest summary closes: watched this long after the Cool click
COUNTER_POLL_S = 0.1     # the harvest counter read again this often after the Cool click (_read_counter) ...
COUNTER_STEADY_S = 2.0   # ... until it has not moved for this many game seconds (the last takes fly ~1.7 s to the store) ...
COUNTER_WAIT_S = 8.0     # ... or this many real seconds at most
# The harvest's number is the counter at its first standstill of this many game seconds after the clock ran out (the
# agent's follower, _counter_follow_start): the workers' own units land with gaps under 0.83 s until at most +2.9 s (76
# traced harvests); what the town's idle harvesters send while the summary is open lands after a longer gap (8 Dec
# 05:02: the Lumberyard's 38 wood at +8.1 s) and is no part of the forecast: reported apart (harvest_gathered_later)
COUNTER_STANDSTILL_S = 1.5
COUNTER_LATER_S = 2.0    # real seconds at most that the Cool click waits for the later arrivals to end, once the
#                          harvest's own number stands (under a fixed frame time the harvesters fire ~8x as often)
CLOSED_STATES = ("town", "harvest", "harvest-moved")

DEFAULTS = {
    "mode": "save",          # "save": write LastHarvestX / LastHarvestAim first; "keys": move the launcher with keys
    "apply_layout": False,   # also write the plan's building positions when the town differs
    "restart": False,        # the game running and nothing to write: save, quit and start it again first (the auto-harvest,
                             # a session past the frame rate's exact window: fixeddt.safe_secs); a string says why
    "clock_read": True,      # the harvest clock read from memory just after the launch, for the countdown (_harvest_eta); off
                             # for a player's auto-harvest (no memory reads there)
    "any_order": False,      # launch even when the game's worker order (or who works where) differs from the plan's
    "model_aim": False,      # no readable preview line: launch on the camera model alone (save mode only)
    "read_aim": True,        # read the aim the game will launch with before the click (helper/aimread.py); the camera
                             # model aims when it is off or the read fails
    "dry_run": False,        # aim and check, never click to launch
    "force": False,          # run a plan its own search marked not acceptable (plan_refusal; refused without it): True
                             # passes the tile rule only; "build-first" / "unlock-first" (comma-separated) must be named
    "record": True,          # record the harvest (the agent's recorder; scripts/br-rec.sh without it). On a player's own
                             # PC only when the request asks for it (record true: the website's Record this harvest),
                             # with the memory trace and the replay check (player_options)
    "x_tol_tiles": 0.1,
    "angle_tol": 0.5,
    "summary_timeout": 150,  # seconds from the launch to the summary dialog
    "save_timeout": 240,     # seconds from closing the summary to the game writing the save
    "keys": {"left": "LEFT", "right": "RIGHT"},
    "key_max_steps": 12,
    "park": [2000, 400],     # a cursor spot mid-screen for town-view screenshots
    "launch_if_closed": False,  # the save already holds the plan and the game is closed: start it (helper/now.py)
    "trim": True,            # cut the recording to 1 s before the launch .. 1 s after the summary shows (agent only)
    "downloads": False,      # copy the trimmed recording to Downloads (~/bin/to-downloads)
    "harvest_wait": 0,       # seconds: the Harvest button dimmed in the town, look again until it lights (the game's
                             # 600-world-second clock; a cycle may relaunch the game just before it is due)
    "mem_trace": None,       # the read-only memory trace of the harvest (helper/memtrace.py; agent only). None: on
                             # when BXP_MEM_TRACE=1 in the environment
    "done_escape": True,     # at the end: leave the game running in its town, never paused (helper/pause.py
                             # done_signal: closes a pause menu left open, confirms from memory). A failed run does it
                             # too (pause.end_check); false: only after a failure
    "fixed_frame": None,     # the fixed frame time (helper/fixeddt.py): True / False; None: config "fixed_frame" (on)
    "write_aim": None,       # the exact aim written into the game (helper/aimwrite.py): True / False; None: config
                             # "write_aim" (on). Never a launch that is not aimed as planned: see _launch
    "fps": None,             # the website's frame rate, which it simulates at: the fixed frame time is 1 / this
    "fast": None,            # the fast harvest (fixeddt.FAST_HZ, 1/25 s a frame): True / False; None: config "fast_harvest"
    "quick": True,           # the quick launch when the exact aim is written (_quick_target); False: the screen's aim
                             # (camera, cursor search, preview frame) before every launch, as before 4 Dec
    "evidence": True,        # keep this harvest as calibration evidence: a new zoom's scenery reference, the aim log,
                             # the refit (off for a player's auto-harvest: their helper's files stay as shipped)
}


HARVEST_WAIT_MAX = 900  # seconds: the harvest clock is 600 world seconds, so a longer wait has no use


def options(opts):
    o = dict(DEFAULTS)
    o.update({k: v for k, v in (opts or {}).items() if k in DEFAULTS})
    o["record_asked"] = (opts or {}).get("record") is True   # the request asked for it (player_options)
    if o["write_aim"] is not None and not isinstance(o["write_aim"], bool):
        raise save_layout.SaveError(f"write_aim must be true or false, not {o['write_aim']!r}")
    if o["fixed_frame"] is not None and not isinstance(o["fixed_frame"], bool):
        raise save_layout.SaveError(f"fixed_frame must be true or false, not {o['fixed_frame']!r}")
    try:
        o["fps"] = fixeddt.check_fps(o["fps"])
        o["fast"] = fixeddt.check_fast(o["fast"])
    except fixeddt.FixedDtError as e:
        raise save_layout.SaveError(str(e))
    if o["mode"] not in ("save", "keys"):
        raise save_layout.SaveError(f"mode must be 'save' or 'keys', not {o['mode']!r}")
    try:  # refused here, before anything is touched (the HTTP API passes options as they come)
        o["harvest_wait"] = min(HARVEST_WAIT_MAX, max(0.0, float(o["harvest_wait"] or 0)))  # NaN -> 0, inf -> max
    except (TypeError, ValueError):
        raise save_layout.SaveError(f"harvest_wait must be a number of seconds, not {o['harvest_wait']!r}")
    if o["mode"] == "keys" and o["apply_layout"]:  # keys mode never writes the save, so it cannot write positions
        raise save_layout.SaveError("--apply-layout writes the plan's positions through the save, and --keys never "
                                    "writes the save: run without --keys, or apply the layout first")
    # on for a scripted launch that reads the aim; a build that cannot be confirmed falls back to the click
    o["aim_write"] = (None if o["write_aim"] is False or o["mode"] == "keys" or o["dry_run"] or not o["read_aim"]
                      else aimwrite.DEFAULT)
    # the seconds never come from the options (the HTTP API): on for a scripted launch, an exact value by with_fixed_dt()
    o["fixed_dt"] = None if o["fixed_frame"] is False or o["mode"] == "keys" or o["dry_run"] else fixeddt.DEFAULT
    return o


def with_fixed_dt(o, secs):
    """o with a fixed frame time for the harvest (helper/fixeddt.py; the command line's --fixed-dt only, never the
    HTTP API): refused means not launched. secs None: o as it is (on by default, the harvest goes on without it when it
    cannot be set); "auto": the rate the PC holds (fixeddt.choose); a number of seconds: that."""
    if secs is None:
        return o
    from . import fixeddt
    try:
        v = fixeddt.check_value(secs)
    except fixeddt.FixedDtError as e:
        raise save_layout.SaveError(str(e))
    if o.get("mode") == "keys" or o.get("dry_run"):
        raise save_layout.SaveError("--fixed-dt is for a scripted launch (not --keys, not --dry-run)")
    return dict(o, fixed_dt=v)


def with_write_aim(o, on):
    """o with --write-aim (True: refused means not launched) or --no-write-aim (False); None: o as it is, on by default."""
    if on is None:
        return o
    if on and (o.get("mode") == "keys" or o.get("dry_run") or not o.get("read_aim")):
        raise save_layout.SaveError("--write-aim is for a scripted launch with the aim read (not --keys, --dry-run or "
                                    "--no-read-aim)")
    return dict(o, write_aim=on, aim_write="asked" if on else None)


def player_options(o):
    """The options of a harvest on a player's own PC (jobs.Game.on_screen): no recording of their screen, memory trace or
    evidence files, as before the agent was used there (it can do all three) and as the auto-harvest runs. Unless the
    request asked for the recording (record true: the website's Record this harvest switch, off by default): then the
    game window's monitor is recorded (never another monitor), the read-only memory trace is kept, and the replay check
    runs on them (helper/replaycheck.py); still no evidence files and no copy to Downloads."""
    if o.get("record_asked"):
        return dict(o, record=True, trim=True, downloads=False, mem_trace=True, evidence=False, player_record=True)
    return dict(o, record=False, trim=False, downloads=False, mem_trace=False, evidence=False)


def plan_launch(plan):
    x, aim = save_layout.load_launch(plan)
    return x, aim, math.degrees(math.atan2(aim[1], aim[0]))


FORCE_RULES = ("build-first", "unlock-first", "tile-rule")
# the rules a bare --force (the website's "run anyway": force true) never overrides: 3 Dec 17:47, after a
# plan with Farm #95 at 0 build points and the Iron Fortress building nothing was written with --force: "a plan that
# fails build-first or unlock-first is never written"; overriding one takes naming it (--force build-first)
FORCE_NAMED_ONLY = ("build-first", "unlock-first")


def failed_rules(plan):
    """[(rule, what failed)] of a plan its own search marked not acceptable (tools/layout.py pick_final / assess):
    build-first (a build site gets less than a point per harvest: never built), unlock-first (a character unlock does
    not finish in one harvest), tile-rule (a resource tile neither in its harvester's range nor bounced)."""
    out = []
    sites = plan.get("sites") or []
    # never built: under a point a harvest (layout.py SITE_REACH_BP), or the plan's own "never" (harvests None)
    never = [s for s in sites if float(s.get("bp") or 0) < min(1.0, float(s.get("left") or 1)) - 1e-9
             or ("harvests" in s and not s["harvests"])]
    if plan.get("sites_unreached") or never:
        out.append(("build-first", f"{plan.get('sites_unreached') or len(never)} build site(s) never built: " + (
            ", ".join(f"{s.get('name')} #{s.get('id')} gets {float(s.get('bp') or 0):.1f} build points a harvest "
                      f"({s.get('left')} left)" for s in never) or "see the plan's sites")))
    if plan.get("unlock_open"):
        op = [s for s in sites if s.get("unlock") and float(s.get("bp") or 0) < float(s.get("left") or 0) - 1e-6]
        out.append(("unlock-first", f"{plan['unlock_open']} character unlock(s) not finished in one harvest" + (
            ": " + ", ".join(f"{s.get('name')} #{s.get('id')} ({s.get('unlock')}) gets {float(s.get('bp') or 0):.1f} "
                             f"of {s.get('left')}" for s in op) if op else "")))
    dead = len(plan.get("dead_tiles") or [])
    if dead:
        out.append(("tile-rule", f"{dead} resource tiles breaking the rule"))
    return out


def force_names(force):
    """The rules a force option names: True (a bare --force, the page's run anyway) -> {"*"}; "build-first,tile-rule"
    or a list -> those; False / None -> none."""
    if force is True:
        return {"*"}
    if not force:
        return set()
    items = force if isinstance(force, (list, tuple, set)) else str(force).split(",")
    return {str(x).strip() for x in items if str(x).strip()}


def plan_refusal(plan, force=None):
    """Why a plan must not be written with this force option, or None: its own search marked it not acceptable
    (tools/layout.py pick_final: a build site unreached, a character unlock open, a resource tile breaking the rule;
    a trapped worker is no reason since 3 Dec, the check score prices it in). fort-hub, 3 Dec 14:50: br-now.sh wrote
    such a plan (10 sites short, 0 of 13 in the Iron Fortress's range) into the maintainer's save. A plan without the field
    (hand-made, older) passes. A bare force passes the tile rule only; a build-first or unlock-first failure passes
    only when force names that rule (--force build-first), and the refusal says so in capitals (17:47, 3 Dec)."""
    if not isinstance(plan, dict) or plan.get("acceptable", True) is not False:
        return None
    named = force_names(force)
    rules = failed_rules(plan)
    covered = [r for r, _ in rules if r in named or ("*" in named and r not in FORCE_NAMED_ONLY)]
    hard = [(r, w) for r, w in rules if r in FORCE_NAMED_ONLY and r not in covered]
    if named and len(covered) == len(rules):
        return None
    parts = []
    for k, what in (("sites_short", "build sites below target"), ("sites_unreached", "build sites unreached"),
                    ("unlock_open", "character unlocks open")):
        if plan.get(k):
            parts.append(f"{plan[k]} {what}")
    dead = len(plan.get("dead_tiles") or [])
    if dead:
        parts.append(f"{dead} resource tiles breaking the rule (this search found no spot for them)")
    fort = (plan.get("fortress") or {}).get("text")
    if fort:
        parts.append(fort)
    detail = ("the plan is NOT ACCEPTABLE (its search found no candidate that keeps every rule" +
              (": " + "; ".join(parts) if parts else "") + "); nothing written")
    if hard:
        need = ",".join(r for r, _ in rules if r in FORCE_NAMED_ONLY or "*" not in named)
        return ("REFUSED: " + " AND ".join(f"{r.upper()} FAILED ({w})" for r, w in hard) + ". " + detail
                + ". A plan that fails build-first or unlock-first is never written: fix the "
                f"search. To override anyway, name the rule: --force {need}"
                + (" (a bare --force or the page's run anyway does not override it)" if "*" in named else ""))
    return detail + ". --force writes it anyway"


class PlanRefused(save_layout.SaveError):
    """A plan its own search marked not acceptable, sent without force (the helper's HTTP API answers 400 with
    refused: "not_acceptable", so the page can offer "run anyway"; "hard_rule" when it fails build-first or
    unlock-first, which the page's run anyway (force true) cannot override, so it offers none)."""

    def __init__(self, msg, hard=False):
        super().__init__(msg)
        self.hard = hard


def validate(plan, o):
    """Every caller's check before anything is touched (helper now / harvest on the command line, the HTTP API's
    /api/harvest from the website and the auto-harvest): a usable launch, a loadable plan, and (fort-hub, 3 Dec,
    the maintainer: "If the plan is not acceptable, would it still run on [a] user's computer?") not a plan its search
    marked NOT ACCEPTABLE unless o["force"]."""
    if not isinstance(plan, dict):
        raise save_layout.SaveError("plan must be a JSON object")
    why = engine.problem()  # the red-launch check, the aim reading and the forecast run on it: no Python stand-in
    if why:
        raise save_layout.SaveError(f"this helper cannot harvest: {why}")
    why = plan_refusal(plan, o.get("force"))
    if why:
        raise PlanRefused(why, hard=why.startswith("REFUSED: "))
    x, aim, ang = plan_launch(plan)
    if not (ha.AIM_MIN - 1e-3 <= ang <= ha.AIM_MAX + 1e-3):
        raise save_layout.SaveError(f"the plan's launch angle {ang:.3f} is outside the game's 20-160 degree range")
    save_layout.load_plan(plan)
    save_layout.load_staffing(plan)
    plan_hut_aim(plan)


def save_facts(data):
    root = save_layout.parse(data)
    x, aim = save_layout.current_launch(root)
    return {"root": root, "x": x, "aim": aim, "angle": math.degrees(math.atan2(aim[1], aim[0])),
            "order": [enum_name(CHAR_TYPE, c) for c in arr(root.get("CharWorkerOrder")) or []],
            "resources": res_of(root.get("NumResources")), "sha1": sha1_bytes(data)}


def frame_file(name, img):
    """The file name a kept frame gets: .jpg for JPEG bytes (a look taken as JPEG), .png otherwise."""
    return f"{name}.jpg" if img[:2] == b"\xff\xd8" else f"{name}.png"


def fr(job, name):
    """The kept frame NAME's file name (for messages), .png when none was kept."""
    return getattr(job, "frame_files", {}).get(name, f"{name}.png")


def keep(job, name, png):
    if png:
        fn = frame_file(name, png)
        with open(os.path.join(job.dir, fn), "wb") as f:
            f.write(png)
        if not hasattr(job, "frame_files"):
            job.frame_files = {}
        job.frame_files[name] = fn
        frames = job.result.setdefault("frames", [])
        if fn not in frames:
            frames.append(fn)


def shot(game, job, name, steps=None, fmt="png"):
    """Run steps (default: none) then take one screenshot; returns (image bytes, state, details). fmt "jpg": a look
    that is only classified (screen_state, the scenery guard), 25 ms and 1 MB on the game PC against the PNG's 0.35 s
    and 8 MB; frames read for preview dots (the aim) stay PNG."""
    r = game.host.desktop_steps(list(steps or []) + [["shot", name] + (["jpg"] if fmt == "jpg" else [])])
    png = r["shots"].get(name)
    keep(job, name, png)
    st, det = ha.screen_state(png) if png else ("unknown", {})
    return png, st, det, r


def pit_fit_safe(png, tiles, init, starts=None):
    """harvest_camera.pit_fit, with any error turned into a refused fit (the job stops cleanly at its camera step)."""
    try:
        return hc.pit_fit(png, tiles, init=init, starts=starts)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "by": "pit", "C": None, "reason": f"the pit fit failed: {type(e).__name__}: {e}"}


def _view_pairs(model, key):
    """The exact pairs the model has at the view `key` (0: an uncalibrated view)."""
    return ((model.get("views") or {}).get(key) or {}).get("pairs") or 0


def _reference_guard(vinfo):
    """May a frame this far from its view (guard details: across, along) become the view's scenery reference? Only
    within hm.REF_GUARD, which no override of the guard's limits changes."""
    pan, zoom = hm.REF_GUARD
    return (vinfo.get("across") is not None and vinfo.get("along") is not None
            and vinfo["across"] <= pan and abs(vinfo["along"]) <= zoom)


def _set_aside_reference(job, key):
    """Rename a view's scenery reference out of use (KEY-NAME.png -> KEY-NAME.png.suspect-JOBID), kept as evidence.
    Returns the new name pattern, or None when nothing was moved."""
    moved = []
    for name in hm.SCENERY_BOXES:
        src = os.path.join(hm.SCENERY_DIR, f"{key}-{name}.png")
        if os.path.exists(src):
            try:
                os.replace(src, f"{src}.suspect-{job.id}")
                moved.append(name)
            except OSError as e:
                job.log(f"camera: could not set {src} aside ({e})")
    return f"{key}-*.png.suspect-{job.id}" if moved else None


def _scenery_any(png, views, rows):
    """The scenery check against each accepted view's reference: (ok, message, info, the view that matched or the
    standard one, {key: (ok, message)} for every view). ok None when no view has a reference."""
    res = {}
    for v in views:
        ok, msg, info = hm.scenery_check(png, v["zoom_dist"], rows)
        res[v["key"]] = (ok, msg)
        if ok:
            return ok, msg, info, v, {**res, **{w["key"]: (None, "not checked") for w in views if w["key"] not in res}}
        if v is views[0]:
            first = (ok, msg, info)
    ok, msg, info = first
    msg = "; ".join(m for _, m in res.values()) if len(res) > 1 else msg
    return ok, msg, info, views[0], res


def town_fit_safe(png, root, init):
    """harvest_camera.town_fit, with any error (a missing or unreadable appearance, a building type it does not know)
    a failed result instead of a crash. The job uses it only as a cross-check, so a failure skips the check."""
    try:
        return hc.town_fit(png, root, init=init)
    except Exception as e:
        return {"ok": False, "C": None, "ncc": None, "n_known": None, "max_quad_shift": None, "by": "town",
                "reason": f"the town fit failed ({type(e).__name__}: {e})"}


def run(game, job, plan, o):
    pause.mark_start(game, job)
    try:
        _run_and_finish(game, job, plan, o)
    except Exception as e:
        if not o.get("dry_run"):  # a failed run leaves the game running too, never in a pause menu it opened
            pause.end_check(game, job, failed=e)
        raise
    finally:   # last: after the frame time is restored and the trace stopped, and after the done Escape (checked too)
        if getattr(job, "mem_armed", False):
            why = memcheck.clear(game.host)
            if why:
                job.log(f"memory check not disarmed ({why}); it ends with the agent")


def _run_and_finish(game, job, plan, o):
    try:   # the countdown's seconds: measured on this PC in this mode (helper/steptimes.py)
        from . import steptimes
        cfg = getattr(game, "cfg", None) or {}
        fast = o.get("fast") if o.get("fast") is not None else bool(cfg.get("fast_harvest", False))
        if not o.get("dry_run"):   # a dry run stops after the aim check: its steps are not a harvest's (Codex, #283)
            job.set_mode(steptimes.mode_of(fast, o.get("fixed_dt") is not None))
    except Exception as e:
        job.log(f"step times: not used ({type(e).__name__}: {e})")
    try:
        try:
            _run(game, job, plan, o)
        except memcheck.MemCheckStop as e:   # a click or key the agent did not send (helper/memcheck.py)
            job.fail("memory check", f"{e} (read from the game's memory, while {(job.now or {}).get('text') or 'harvesting'})")
    except BaseException:   # failed: the panel and the tray say "Stopped" now, before the tidying up below
        job.stopped_now()
        raise
    finally:
        if getattr(job, "fixed_dt_on", False):  # a failure between the set and the summary: put it back first
            _fixed_dt_restore(game, job)
        if getattr(job, "preview", None):
            job.preview.close()
        _after_launch_keep(game, job, o)
        launched = getattr(job, "launched", None)
        if getattr(job, "mem_on", False) and not launched:  # a trace started for a click that never went out
            try:
                from . import memtrace
                memtrace.stop(game.host)
                job.mem_on = False
                job.log("memory trace stopped and dropped (not launched)")
            except Exception as e:
                job.log(f"memory trace not stopped: {e}")
        rec = getattr(job, "rec", None)
        if rec and not rec.get("stopped"):  # no recording left running; deleted only when nothing was launched
            try:
                game.host.rec_stop()
                rec["stopped"] = True
                if launched:
                    job.log(f"recording stopped and left on the game PC: {rec.get('path')} (launched; not copied)")
                else:
                    game.host.remove(rec["path"])  # nothing left behind on the game PC
                    job.log("recording stopped and deleted (the job ended before the launch)")
            except Exception as e:
                job.log(f"recording not stopped or not deleted: {e}")
        for t in (getattr(job, "rec_thread", None), getattr(job, "check_thread", None)):
            if t:
                t.join(600)
        job.result["timings"] = [{"step": n, "secs": s, "at": a} for n, s, a in job.timings()]
        if getattr(game.host, "agent", False):
            job.result["agent_calls"] = game.host.stats()
            if hasattr(game.host, "capture"):
                job.result["capture"] = game.host.capture()
    if o["done_escape"] and not o["dry_run"]:  # the run succeeded and everything after it is finished
        pause.done_signal(game, job)


def _after_launch_keep(game, job, o):
    """A job that stops after its launch click (e.g. at the summary) still keeps what the harvest made: the memory
    trace stopped and copied here (memtrace.csv), the recording kept, trimmed and sent to Downloads like a finished
    job's, and the save the launch started from (save-before.yankai). Live 3 Dec 05:53: a summary the job did not
    recognise lost both the trace and the recording of a good launch. Never raises."""
    launched = getattr(job, "launched", None)
    if not launched:
        return
    try:
        if getattr(job, "mem_on", False):
            _mem_finish(game, job)
        rec = getattr(job, "rec", None)
        if rec and not rec.get("fetched"):   # stopped and copied here (a job that ended before its result: copied now)
            _agent_rec_finish(game, job, o)
        elif launched.get("rec_name") and "recording" not in job.result:
            _record_fetch(game, job, launched["rec_name"])
        if "saves" not in job.result and launched.get("save_before"):
            _keep_saves(job, launched["save_before"], None)
            job.result["saves"] = ["save-before.yankai"]
    except Exception as e:
        job.log(f"after the launch: not everything kept: {type(e).__name__}: {e}")


def _no_preview_line(d):
    """--model-aim may launch only when the frame shows no readable preview line.
    d: the aim check's read (tools/harvest_aim.read_bent or detect). Dots seen off the predicted bent line are evidence
    against the aim, not a short line, so they refuse. Red dots on screen are no evidence (scenery reads as red, 4 Dec
    04:07); a really red preview is predicted (plan_red)."""
    if d.get("ok") or d.get("plan_red"):
        return False
    if d.get("few"):  # dots near the plan's preview were seen and checked (_few_dots_agree): they decide
        return False
    if d.get("method") == "bent":
        return d.get("n_dots_seen", 0) < ha.BENT_MIN_DOTS
    return True


def _few_dots_agree(d, o):
    """The camera model may aim a preview with too few dots to fit (1-2 near the plan's predicted preview) when the
    plan's predicted preview is white, the launcher x is the save's (mode "save") and every dot seen agrees with the
    plan's preview (tools/harvest_aim.check_few). The camera and view checks have passed before this is asked. Returns
    check_few's (ok, message, details); message "" when the frame is not such a case."""
    if d.get("ok") or d.get("method") != "bent" or not d.get("few") or d.get("plan_red"):
        return False, "", {}
    ok, msg, info = ha.check_few(d, o["angle_tol"])
    if o["mode"] != "save":
        return False, msg + "; not used: in keys mode the launcher x is not the save's", info
    return ok, msg, info


def plan_hut_aim(plan):
    """({building id: degrees}, {planned ids}) from the plan's "hut_aim" (a search's pick: the direction each Gatherer's Hut
    is scored at), or ({}, {planned ids}) when the plan has none or an empty one (nothing is written then). A malformed
    one raises save_layout.SaveError, as the plan's staffing does."""
    if not isinstance(plan, dict) or not plan.get("hut_aim"):
        return {}, save_layout.planned_ids(plan) if isinstance(plan, dict) else set()
    return save_layout.load_hut_aim(plan)


HUT_CHECK_TOL_DEG = 0.001  # the check after the game loaded the save: a last-bit change of the stored vector is not a miss


def hut_dirs_differ(root, want_huts, planned, tol_deg=0.0):
    """{building id: (float32 x, float32 y)} of the huts whose LauncherAimDir in this save is not what the plan's hut_aim
    stores (the comparison save_layout.build makes: float32, exact), or save_layout.SaveError when the plan's directions
    cannot be written to this save (not a Gatherer's Hut, outside the game's 20-160 degrees, a vector the writer does not
    know). A planned hut the save does not hold yet is skipped. With tol_deg, a stored direction within that many degrees
    of the plan's counts as the plan's (the check after the game has loaded the save: the write itself compares exactly)."""
    want = save_layout.check_hut_aim(root, want_huts, planned)
    by_id = {b["Id"]: b for b in save_layout.buildings(root)}

    def same(v, have):
        if v == have:
            return True
        if not tol_deg or not (have[0] or have[1]):
            return False
        d = abs(math.degrees(math.atan2(v[1], v[0])) - math.degrees(math.atan2(have[1], have[0])))
        return d <= tol_deg

    return {bid: v for bid, v in want.items() if not same(v, tuple(float(x) for x in by_id[bid]["LauncherAimDir"]["$items"]))}


def hut_text(root, diff):
    """"Gatherer's Hut 12: 31.5 -> 44.0 degrees" for each hut of diff (no direction stored: "none -> 44.0 degrees")."""
    by_id = {b["Id"]: b for b in save_layout.buildings(root)}
    out = []
    for bid, (ax, ay) in sorted(diff.items()):
        old = [float(x) for x in by_id[bid]["LauncherAimDir"]["$items"]]
        was = f"{math.degrees(math.atan2(old[1], old[0])):.1f}" if (old[0] or old[1]) else "none"
        out.append(f"Gatherer's Hut {bid}: {was} -> {math.degrees(math.atan2(ay, ax)):.1f} degrees")
    return "; ".join(out)


def _check_hut_aim(job, root, want_huts, planned, o):
    """The job step "huts": the save the game loaded holds every Gatherer's Hut's direction as planned (a hut's runs drain
    tiles the main run then does not see, so the plan's forecast is for that direction), else the job fails (or goes on
    and says so with --any-order, as for the workers)."""
    try:
        diff = hut_dirs_differ(root, want_huts, planned, HUT_CHECK_TOL_DEG)
        msg = f"the game's Gatherer's Hut directions differ from the plan's: {hut_text(root, diff)}"
    except save_layout.SaveError as e:
        diff, msg = True, f"the plan's Gatherer's Hut directions do not fit this town ({e})"
    if not diff:
        job.ok("huts", "every Gatherer's Hut faces as planned"
               + (f" (written into the save: {', '.join(_hut_written(w) for w in job.result['hut_aim_written'])})"
                  if job.result.get("hut_aim_written") else ""))
    elif o["any_order"]:
        job.ok("huts", msg + " (launching anyway: --any-order)")
    else:
        job.fail("huts", msg + (". Run without --keys: the job writes the directions into the save with the launch"
                                if o["mode"] == "keys" else ", after writing them into the save")
                 + ". Or run with --any-order to launch with the current directions")


def _hut_written(w):
    """One line of job.result["hut_aim_written"]: {"id", "from_deg", "to_deg", ...}."""
    was = "none" if w.get("from_deg") is None else f"{w['from_deg']:.1f}"
    return f"Gatherer's Hut {w['id']}: {was} -> {w['to_deg']:.1f} degrees"


def _check_staffing(job, root, want_staff, planned, o):
    """The job step "workers": the save the game loaded has every building worked as planned, else the job fails (or
    goes on and says so with --any-order, as for a different worker order)."""
    try:
        diff = save_layout.staffing_changes(root, want_staff, planned)
        msg = f"the game's workers differ from the plan's: {save_layout.staffing_text(diff)}"
    except save_layout.SaveError as e:
        diff, msg = True, f"the plan's workers do not fit this town ({e})"
    if not diff:
        job.ok("workers", "every building is worked as planned"
               + (f" (written into the save: {save_layout.staffing_text(job.result['staff_written'])})"
                  if job.result.get("staff_written") else ""))
    elif o["any_order"]:
        job.ok("workers", msg + " (launching anyway: --any-order)")
    else:
        job.fail("workers", msg + (". Run without --keys: the job writes the workers into the save with the launch"
                                   if o["mode"] == "keys" else ", after writing them into the save")
                 + ". Or run with --any-order to launch with the current workers")


def plan_phase(plan):
    """(phase, where it came from) of the world clock the plan's one exact run was scored at: its own "tick_phase"
    (layout.py), else the engine's (`bxp caps` plan_tick_phase). The search's one exact run, the website's search
    (`bxp web-search`) and the score of a town as it is all run seed 0, so they share that phase; a plan from the website
    or a Harvest now carries none of its own. (None, why) when neither is known."""
    v = plan.get("tick_phase")
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= v < 1.0:
        return float(v), "the plan"
    try:
        v = engine.caps().get("plan_tick_phase")
    except engine.EngineError as e:
        return None, f"the plan carries no phase and the engine gives none ({e})"
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= v < 1.0:
        return float(v), "the engine (the phase every one-run score uses; the plan carries none)"
    return None, "the plan carries no phase and this engine is older than the phase-locked launch"


def _lock_skip(job):
    """Why the launch will not wait for the plan's phase, or None when it will (_lock_of)."""
    if getattr(job, "lock_phase", None) is None:
        return getattr(job, "lock_phase_from", None) or "no plan phase"
    if not _job_dt(job):
        return "no fixed frame time, so the frames before the launch are not the plan's"
    return None


READY_GRACE_S = 30   # seconds: a harvest due this soon counts as ready (the save's age is credited at 0.95, so a running
                     # game's clock can be up to ~30 s ahead of the estimate); the Harvest button still has the last word


def fmt_wait(secs):
    """M:SS (H:MM:SS from an hour) for a player."""
    secs = int(round(secs))
    h, m, s = secs // 3600, secs // 60 % 60, secs % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def save_age(game, root):
    """Seconds the town's clocks in the save have been standing still, or None when it cannot be told: the larger of the
    file's age (its write time on the game PC) and the age of the game's own timestamp in it (SecondsSince2040, from
    which BuildingMgr.OnSaveLoaded credits the closed time). The helper's own writes (Apply, Buy, a launch) renew the
    file's write time but never that timestamp, and the game credits from the timestamp; the larger errs toward going on
    (the Harvest button has the last word)."""
    ages = []
    try:
        st = {e["name"]: e for e in game.host.list_dir(game.save_dir())}.get("meta1.yankai") or {}
        if st.get("mtime") is not None:
            ages.append(max(0.0, time.time() - float(st["mtime"])))
    except Exception:
        pass
    s2040 = _num((root or {}).get("SecondsSince2040"))
    if s2040 is not None:
        gap = (datetime.datetime.now() - datetime.datetime(2040, 1, 1)).total_seconds() + GAME_CLOCK_AHEAD - s2040
        if -120 <= gap <= 30 * 86400:   # outside: another time zone or a clock set wrong, not used
            ages.append(max(0.0, gap))
    return max(ages) if ages else None


def harvest_ready(game, job, data, o, allow=0.0, root=None):
    """Whether the harvest is ready, from the save's own clocks (autoharvest.due_in: DidHarvestToday, WorldTime and
    LastHarvestWorldTime, the save's age credited at 0.95), checked before the job writes, quits or starts anything (job
    20261209-143522, the maintainer's: the game started, the Harvest button clicked with the harvest 477 s away, then "stopped
    at Opening the harvest"). Not ready: the step fails in plain words with the time left and nothing changed. A harvest
    due within READY_GRACE_S, or within the request's harvest_wait, goes on (the button is looked at again until it
    lights); so does one due within `allow` (a 'now' job's search runs first). A harvest let through that is not due yet
    has its Harvest button looked at until it lights (o["harvest_wait"]). A save without the clocks or of unknown age is
    let through as before (said in the log)."""
    from . import autoharvest
    if getattr(job, "ready_checked", False):   # a 'now' job checked it before it touched the game
        return job.result.get("harvest_due_in")
    job.ready_checked = True
    try:
        c = autoharvest.clocks(data)
    except Exception as e:
        job.log(f"harvest ready: the save's clocks not read ({type(e).__name__}: {e}); the Harvest button decides")
        return None
    if root is None:
        try:
            root = save_layout.parse(data)
        except Exception:
            root = None
    age = save_age(game, root)
    if age is None and c.get("harvested") is not False:
        job.log(f"harvest ready: the save's age not known ({c}); the Harvest button decides")
        return None
    left = autoharvest.due_in(c, age or 0.0)
    if left is None:
        job.log(f"harvest ready: the save has no harvest clocks ({c}); the Harvest button decides")
        return None
    job.result["harvest_due_in"] = left
    said = (f"DidHarvestToday {c.get('harvested')}, WorldTime {c.get('world')}, LastHarvestWorldTime "
            f"{c.get('last_harvest')}, save written {age or 0:.0f} s ago: next harvest in about {left} s")
    if left <= max(READY_GRACE_S, float(o.get("harvest_wait") or 0), float(allow or 0)):
        if left > 0:   # the button looked at until it lights, at least that long
            o["harvest_wait"] = max(float(o.get("harvest_wait") or 0), min(HARVEST_WAIT_MAX, left + 15.0))
        job.ok("harvest ready", said + ("" if left <= 0 else
                                        f" (soon enough: the Harvest button is looked at until it lights, up to "
                                        f"{o['harvest_wait']:.0f} s)"))
        return left
    job.fail("harvest ready", said + "; nothing written, quit or started",
             plain=f"The harvest is not ready yet: the next one is in {fmt_wait(left)}. Nothing was changed. Try again "
                   "then.")


def _run(game, job, plan, o):
    h = game.host
    fast = getattr(h, "agent", False)  # the job agent (helper/agent.py): waits on the game PC, records there
    if o.get("player_record") and getattr(h, "player", False):
        h.record_ok = True   # this job's agent may record the game's monitor and trace (helper/agent.py PLAYER_REFUSED)
    if o.get("fixed_dt") and getattr(job, "fixed_choice", None) is None:
        prefetch_frame_settings(game, job)   # read beside the steps, for the frame time chosen before the launch
    px_x, px_aim, px_ang = plan_launch(plan)
    le = plan.get("launch_exact") or {}
    want_order = list(le.get("order") or [])
    want_staff, planned = save_layout.load_staffing(plan)  # {building id: character or None}; None: the plan has none
    want_huts, _ = plan_hut_aim(plan)  # {Gatherer's Hut id: degrees}; {}: the plan has none (nothing to write or check)
    job.result["plan_launch"] = {"x_world": px_x, "aim": list(px_aim), "angle_deg": px_ang, "order": want_order}
    # the world clock's phase the plan was scored at: the launch waits for it (phase_lock)
    job.lock_phase, job.lock_phase_from = plan_phase(plan)

    # 1. the save
    data = game.read_save()
    t_save = time.monotonic()
    reload_at = None  # set when the job has the game reload a save (the apply job, or Continue from the main menu)
    t_loaded = None   # time.monotonic() when this job saw the town load: its zoom is then the game's default
    s0 = save_facts(data)
    target, types = save_layout.load_plan(plan)
    cur = save_layout.current_layout(s0["root"])
    differ = {k: (cur.get(k), v) for k, v in target.items() if k in cur and cur[k] != v}
    job.ok("read the save", f"launch in the save: x {s0['x']:.4f}, {s0['angle']:.3f} degrees; worker order "
                            f"{s0['order']}; {len(target)} plan positions, {len(differ)} differ from the town")
    harvest_ready(game, job, data, o, root=s0["root"])   # before anything is written, quit or started
    try:  # the layout writer's strict resolution: every id in the save, the types as planned, the result valid
        save_layout.resolve(s0["root"], target, types)
    except save_layout.SaveError as e:
        job.fail("town matches the plan", f"the plan does not fit this town ({e}): a plan made for another save. "
                                          "Make the plan again from the current save")
    if differ and not o["apply_layout"]:
        job.fail("town matches the plan", f"{len(differ)} buildings are elsewhere than the plan says (first: "
                                          f"{list(differ.items())[:3]}). Apply the layout first, or run with "
                                          "--apply-layout to write it together with the launch")

    # 1b. a launch the game would disable (red preview: BallPreview.SetAimDirWorker) is refused here, before step 2
    # writes anything: a refusal at the aim (step 6) came after the write and left that launch in the save (3 Dec 09:27)
    checked = _refuse_red_launch(job, data, target if (differ and o["apply_layout"]) else {}, types, px_x, px_ang,
                                 o["mode"] == "save")
    # 1c. a launch whose crew drops out of the town at once in this helper's engine (a plan made by an older engine:
    # the 8 Dec "Fruitless Endeavor") is refused here too, before anything is written
    # in_save: the job fires the town exactly as the save holds it (launch, layout, worker order, workers), as the
    # auto-harvest does with no plan of today; anything it would write first gets the stricter rule
    try:
        in_save = (save_layout.check_launch(s0["root"], (px_x, px_aim)) == (
            save_layout.f32(s0["x"]), save_layout.f32(s0["aim"][0]), save_layout.f32(s0["aim"][1]))
            and not differ and s0["order"][:len(want_order)] == want_order
            and (want_staff is None or not save_layout.staffing_changes(s0["root"], want_staff, planned)))
    except save_layout.SaveError:
        in_save = False
    _refuse_lost_crew(job, checked, px_x, px_aim, want_order, plan.get("frame_dt"), o["mode"] == "save", in_save)

    # 2. the launch through the save
    wrote = False
    want = save_layout.check_launch(s0["root"], (px_x, px_aim))
    have = (save_layout.f32(s0["x"]), save_layout.f32(s0["aim"][0]), save_layout.f32(s0["aim"][1]))
    order_ok = s0["order"][:len(want_order)] == want_order
    if o["mode"] == "save":
        if want_order and not order_ok:  # refused here, before the game is closed, if the save cannot take it
            try:
                save_layout.check_order(s0["root"], want_order)
            except save_layout.SaveError as e:
                job.fail("write the launch", f"the plan's worker order cannot be written: {e}")
        staff_diff = []
        if want_staff is not None:
            try:
                staff_diff = save_layout.staffing_changes(s0["root"], want_staff, planned)
            except save_layout.SaveError as e:
                job.fail("write the launch", f"the plan's workers cannot be written: {e}")
        hut_diff = {}
        if want_huts:
            try:
                hut_diff = hut_dirs_differ(s0["root"], want_huts, planned)
            except save_layout.SaveError as e:
                job.fail("write the launch", f"the plan's Gatherer's Hut directions cannot be written: {e}")
        if have == want and not differ and order_ok and not staff_diff and not hut_diff:
            job.ok("write the launch", "the save already holds the plan's launch and worker order"
                   + (" and workers" if want_staff is not None else "")
                   + (" and Gatherer's Hut directions" if want_huts else "") + ": nothing to write")
            running = h.game_running()
            if running and o.get("restart"):
                # a game session past the frame rate's exact window (fixeddt.safe_secs: its f32 _physicsTime would round a
                # worker's 0.3 s launch gap to another frame): saved through the pause menu, quit, started again
                job.log(f"restarting the game: {o['restart'] if isinstance(o['restart'], str) else 'asked'}")
                game.step_quit(job, save_first=True)
                game.step_closed(job)
                running = False
            if not running:
                if not o["launch_if_closed"] and not o.get("restart"):
                    job.fail("game running", "the game is not running: start it and open the town, then run this "
                                             "again")
                game.step_relaunch(job)  # the save on disk is the one the game loads: fresh, no pause-menu save
                data = game.read_save()
                t_save = t_loaded = time.monotonic()
                reload_at = datetime.datetime.now()
                s0 = save_facts(data)
                wrote = True
        else:
            game.run_apply(job, plan, target if (differ and o["apply_layout"]) else {}, types, True,
                           launch=(px_x, px_aim), order=want_order if (want_order and not order_ok) else None,
                           staff=want_staff, planned=planned, hut_aim=want_huts or None)
            data = game.read_save()
            t_save = t_loaded = time.monotonic()
            reload_at = datetime.datetime.now()  # the game reloaded the written save: the gap since its own save is offline
            s0 = save_facts(data)
            wrote = True
    elif not h.game_running():
        job.fail("game running", "the game is not running: start it and open the town, then run this again")

    # 2b. a fresh save: the game writes only after a change (+5 s) or on the way to the main menu, so the save on disk
    # can be older than the town's stock. The apply job above loaded the save it wrote: fresh already.
    # Only from the town view: the known notices are closed first (Esc is not sent to a dialog), and with harvest mode
    # already open or the main menu showing the job goes on from the save as it is.
    if not wrote:
        if pause.ready():
            png, st, det, _ = shot(game, job, "before-save", [["move", *pause.game_park(), PARK_MS]], "jpg")
            png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
            if st in ("town", "build"):  # the pause-menu step closes an open Build menu first
                job.doing("save")
                data = pause.to_main_menu(game, job, "save through the pause menu")
                game.step_continue(job)
                t_save = t_loaded = time.monotonic()
                reload_at = datetime.datetime.now()
                s0 = save_facts(data)
            else:
                job.log(f"NOTE: the screen reads {st!r}, not the town view: no save through the pause menu first; the "
                        "forecast starts from the save as the game last wrote it")
        else:
            job.log("NOTE: the pause-menu templates are missing (helper/pause.py): the forecast starts from "
                    "the save as the game last wrote it, which can lag the town's stock")

    job.doing("view")
    _aim_reader(game, job, o, px_x)
    # 3. harvest mode (closing any known notice first: While You Were Gone, a character unlock, a harvest summary)
    town = memcheck.town_of(s0["root"])   # every click from here: the game in the expected state, showing this town
    png, st, det, _ = shot(game, job, "start", [["move", *pause.game_park(), PARK_MS]], "jpg")
    if st == "build":   # closed before the memory check is armed: with the menu open the game is not in a town state
        png = pause.close_build_menu(game, job, "harvest mode", png, keep)
        st, det = ha.screen_state(png)
    _mem_arm(game, job, memcheck.START, town, "the town")
    # just loaded: the town fades in, its Harvest button lit last; looked at again until TOWN_FADE_S after the load
    # (step_continue waits only town_settle), never clicked meanwhile
    while (t_loaded is not None and time.monotonic() - t_loaded < TOWN_FADE_S
           and (st == "unknown" or (st == "town" and not det.get("harvest_available")))):
        png, st, det, _ = shot(game, job, "start", [["wait", 250]], "jpg")
    n_notices = len(job.result.get("notices") or [])
    png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
    if (len(job.result.get("notices") or []) > n_notices  # a notice closed: the town behind it may still fade in
            and (st == "unknown" or (st == "town" and not det.get("harvest_available")))):
        job.log(f"a notice closed and the Harvest button is not lit yet: looking again for up to {TOWN_FADE_S / 2:.0f} s")
        t_closed = time.monotonic()
        while (time.monotonic() - t_closed < TOWN_FADE_S / 2
               and (st == "unknown" or (st == "town" and not det.get("harvest_available")))):
            png, st, det, _ = shot(game, job, "start", [["wait", 250]], "jpg")
        png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
    if st == "town" and not det.get("harvest_available") and o["harvest_wait"] > 0:
        t_w = time.monotonic()
        job.log(f"the Harvest button is dimmed: looking again until it lights, up to {o['harvest_wait']:.0f} s")
        while time.monotonic() - t_w < o["harvest_wait"] and st == "town" and not det.get("harvest_available"):
            png, st, det, _ = shot(game, job, "start", [["wait", 1000]], "jpg")
        png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
        job.log(f"the Harvest button after {time.monotonic() - t_w:.1f} s: "
                + ("lit" if st == "town" and det.get("harvest_available") else f"{st!r}, not lit"))
    if st == "town":
        if not det.get("harvest_available"):
            due = job.result.get("harvest_due_in")
            job.fail("harvest mode", "the Harvest button is dimmed: no harvest is available now",
                     plain="The harvest is not ready yet in the game (its Harvest button is dimmed)"
                           + (f", though its save said it would be ready in about {fmt_wait(due)}" if due else "")
                           + ". Nothing was launched. Wait until the Harvest button lights up, then try again.")
        _fixed_dt_early(game, job, o, plan, fast)   # Fast harvest only: harvest mode's opening at 1/25 s a frame too
        _mem_arm(game, job, memcheck.TOWN, town, "the town")   # the Harvest button only from the town itself
        png, st, det, _ = shot(game, job, "harvest-open", [["click", *ha.harvest_button(png), 500 if fast else 3500],
                                                           ["move", *o["park"], PARK_MS]], "jpg")
        _mem_arm(game, job, memcheck.START, town, "the town", now_too=False)
        t_open = time.monotonic()
        while fast and time.monotonic() - t_open < 4.0:  # react as soon as harvest mode shows (a look is ~1 s)
            if st in ("harvest", "harvest-moved", "dialog"):
                break
            png, st, det, _ = shot(game, job, "harvest-open", [["wait", 250]], "jpg")
        if st == "dialog":  # a notice that came up as harvest mode opened: close it and look again
            png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
            if st == "town" and det.get("harvest_available"):
                # it came up just after the click (a late While You Were Gone) and took it: the Harvest button once
                # more, the only time it is clicked twice
                job.log("a notice took the Harvest click; clicking the Harvest button once more")
                _mem_arm(game, job, memcheck.TOWN, town, "the town")   # the Harvest button only from the town itself
                png, st, det, _ = shot(game, job, "harvest-open", [["click", *ha.harvest_button(png), 500 if fast else 3500],
                                                                   ["move", *o["park"], PARK_MS]], "jpg")
                _mem_arm(game, job, memcheck.START, town, "the town", now_too=False)
                t_open = time.monotonic()
                while fast and time.monotonic() - t_open < 4.0 and st not in ("harvest", "harvest-moved", "dialog"):
                    png, st, det, _ = shot(game, job, "harvest-open", [["wait", 250]], "jpg")
        if st not in ("harvest", "harvest-moved"):
            job.fail("harvest mode", f"clicked the Harvest button, but the screen reads {st!r} ({det}); "
                                     f"frame {fr(job, 'harvest-open')} kept with the job",
                     plain="The game showed the harvest as ready, but clicking its Harvest button did not open it. "
                           "Nothing was launched. Try again; if it happens again, press Report a bug.")
        job.ok("harvest mode", "opened with the Harvest button")
        _mem_arm(game, job, memcheck.HARVEST, town, "harvest mode")
    elif st in ("harvest", "harvest-moved"):
        job.ok("harvest mode", "already open")
        _mem_arm(game, job, memcheck.HARVEST, town, "harvest mode")
    elif st == "menu":
        job.fail("harvest mode", "the main menu is showing: " + _menu_text())
    elif st == "dialog":
        job.fail("harvest mode", "a dialog is open (a Cool button): close it, then run this again")
    else:
        job.fail("harvest mode", f"unknown screen ({det}); frame {fr(job, 'start')} kept with the job")

    if fast and o["record"] and not o["dry_run"]:  # started now so it is running by the launch click; trimmed after
        _agent_rec_start(game, job, o)

    def check_workers():
        """Steps 5 and 5b: the worker order and who works where, as the plan has them, on the save the game loaded."""
        # 5. worker order: written with the launch (CharWorkerOrder, approved 2026-12-02 18:40); checked here on the save
        # the game loaded. Only --keys (no save write) can still meet a different order.
        if want_order and s0["order"][:len(want_order)] != want_order:
            msg = f"the game's worker order is {s0['order']}, the plan's is {want_order}"
            if not o["any_order"]:
                job.fail("worker order", msg + (". Run without --keys: the job writes the order into the save with the "
                                                "launch" if o["mode"] == "keys" else ", after writing it into the save")
                         + ". Or run with --any-order to launch with the current order")
            job.ok("worker order", msg + " (launching anyway: --any-order)")
        else:
            job.ok("worker order", f"as planned: {s0['order']}"
                   + (" (written into the save with the launch)" if job.result.get("order_written") else ""))
        # 5b. who works where (approved 2026-12-04 05:5x): as the order, on the save the game loaded
        if want_staff is not None:
            _check_staffing(job, s0["root"], want_staff, planned, o)
        # 5c. each Gatherer's Hut's direction (approved 2026-12-03 10:10; the website's search chooses it): as the workers
        if want_huts:
            _check_hut_aim(job, s0["root"], want_huts, planned, o)

    # what the screen's aim (steps 4-6, screen_aim) leaves for the launch and the report; the quick launch needs none of it
    tg = d = by = calib = view_cal = model = read_aim = target = aim_check = check_result = few_agree = None
    ok = msg = info = moved = None

    def screen_aim(write_ok=True):
        """Steps 4-6 on the screen: the standard view (camera), the cursor's pixel and the game's aim read there, the
        preview check. write_ok False: the aim write is not used (a quick launch's write was refused), so the cursor's
        aim is read to the click's tolerance and scored."""
        nonlocal tg, d, by, calib, view_cal, model, read_aim, target, aim_check, check_result, few_agree
        nonlocal png, st, det, ok, msg, info, moved
        # 4. camera: the standard view (the wheel out to the limit, then the view's notches in), its camera from the model
        # (the zoom, and the pan the game sets from the pit's rows). Whether the frame is that view is decided from what every
        # town has, whatever stands in it: the fixed scenery outside the pit (a reference stored per view) and the pit's own
        # rim (hc.pit_fit). The town fit (buildings, boulders, free cells) only cross-checks: it can refuse a view, never
        # accept one, so no building, field or resource is ever needed to aim (3 Dec: "aim would need to work
        # with any tile layout").
        model = hm.load_model()
        view = hm.standard_view(model, ha.town_bounds(s0["root"]))
        rows = view["rows"]
        job.result["view"] = {k: view[k] for k in ("notches_out", "notches_in", "zoom_dist", "rows", "bounds", "key",
                                                   "shows_pit", "hidden_under_ui")}
        if not view["shows_pit"]:
            msg = f"no view on the zoom ladder shows the whole pit {view['bounds']} (the town grew?)"
            can, why = _read_aim_decides(job, o)
            if not can:
                job.fail("camera", f"{msg}: tools/harvest_model.py standard ({why})")
            job.log(f"camera: {msg}; going on, the aim is read from the game")
        tiles = sorted(save_layout.purchased_tiles(s0["root"]))
        pit_starts = [v["guard_camera"] for v in view["ladder"]]  # every other view: a dropped notch is found, not guessed
        views = [view] + list(view.get("also") or [])  # the views the job accepts (a pit opened past 90: 90 as well)
        if view.get("also"):
            job.log(f"camera: harvest mode opens this {rows}-row pit at ZoomDist {view['opens_at']:.2f}, past the zoom-out "
                    f"limit {hm.ZOOM_MAX:.0f}: the wheel out leaves it there (standard view {view['key']}); "
                    f"{', '.join(a_['key'] for a_ in view['also'])} accepted too")
        tries = []
        # every notch out, quickly, then the same slowly if refused. Turning only the 4 that reach the limit from the
        # default zoom after a load was refused in 2 of 4 live runs (3 Dec 10:50, 11:08: the view left zoomed in, the first
        # notches not taken), and 12 at 180 ms were accepted every time: 8 more notches cost 1.4 s, a retry ~5 s
        ladder = [(hm.WHEEL_GAP_MS, view["notches_out"], "view"),
                  (hm.WHEEL_SLOW_GAP_MS, view["notches_out"], "view-slow")]
        for k, (gap, n_out, frame) in enumerate(ladder):
            t_cam = time.time()
            png, st, det, _ = shot(game, job, frame, hm.wheel_steps(view, gap_ms=gap, notches_out=n_out)
                                   + [["move", *o["park"], PARK_MS]], "jpg")
            if st not in ("harvest", "harvest-moved"):
                job.fail("camera", f"after the zoom the screen reads {st!r} ({det}); frame {fr(job, frame)} kept with the job")
            # the scenery outside the pit first (0.1 s a view): a match is the standard view (or a view it accepts too,
            # view["also"]). The pit fit (about 1 s) when there is no reference for this view yet (then the pit decides,
            # and its frame becomes the reference) or the scenery disagrees (the view moved: refused, whatever the fits say)
            sc_ok, sc_msg, sc_info, sc_view, sc_all = _scenery_any(png, views, rows)
            job.result["camera"] = {"scenery": {"ok": sc_ok, "message": sc_msg, **sc_info}}
            if not sc_ok:  # the pit fit (and a new scenery reference) read a lossless frame: the same view, no input
                png, st, det, _ = shot(game, job, frame)
                if st not in ("harvest", "harvest-moved"):
                    job.fail("camera", f"after the zoom the screen reads {st!r} ({det}); frame {fr(job, frame)} kept with "
                                       "the job")
                sc_ok, sc_msg, sc_info, sc_view, sc_all = _scenery_any(png, views, rows)  # the guard decides on the PNG
                job.result["camera"] = {"scenery": {"ok": sc_ok, "message": sc_msg, **sc_info}}
            seen_view = view
            if sc_ok:
                fit_r = {"ok": False, "C": None, "reason": "not fitted: the scenery matched"}
                ok_view, vmsg, by, seen_view = True, sc_msg, "scenery", sc_view
                if (h.mode in ("local", "remote") and o["evidence"] and not FROZEN
                        and gv.current().reference):  # kinds of cell the town fit has
                    # not seen yet, from this real frame (the .exe: its bundle is deleted when it exits; a player's
                    # auto-harvest keeps no evidence)
                    t_tl = time.time()
                    try:
                        new = hc.town_learn(png, s0["root"], sc_view["guard_camera"], only_new=True)
                        if new:
                            job.log(f"camera: stored how {len(new)} new kinds of cell look, for the town fit "
                                    f"({', '.join(sorted(new))}; {time.time() - t_tl:.1f} s)")
                    except Exception as e:  # the appearances are a convenience
                        job.log(f"camera: town appearances not stored ({type(e).__name__}: {e})")
                if not _view_pairs(model, sc_view["key"]):
                    # a view without pairs: its reference only says the frame is the one that was stored, which may itself
                    # have been taken for the wrong view (3 Dec 19:51: a 92.99 frame stored as Z90.00-R30 by a run with
                    # the guard relaxed, then aimed with 90's camera). The pit's rim says which view it is, and gives the
                    # camera the aim may need (FIT_AIM_ALONG)
                    fit_r = pit_fit_safe(png, tiles, sc_view["guard_camera"], pit_starts)
                    ok2, msg2, vinfo2, matched = (hm.match_view(model, view, fit_r["C"]) if fit_r["ok"]
                                                  else (False, ha._fit_text(fit_r), {}, None))
                    job.result["camera"].update({k2: fit_r.get(k2) for k2 in ("ok", "C", "zoom", "inliers", "seen",
                                                                             "max_side_shift", "secs", "reason")})
                    job.result["camera"]["guard"] = {"ok": ok2, "view": (matched or view)["key"], **vinfo2}
                    if not ok2:
                        ok_view, vmsg = False, (f"the scenery matched {sc_view['key']} (a view without pairs), but the "
                                                f"pit fit does not take the frame for any accepted view: {msg2}")
                    elif matched["key"] != sc_view["key"]:
                        if sc_all.get(matched["key"], (None,))[0] is False:
                            ok_view, vmsg = False, (f"the scenery matched {sc_view['key']} and the pit fit says "
                                                    f"{matched['key']}, whose own reference disagrees: {msg2}")
                        else:
                            moved_to = (_set_aside_reference(job, sc_view["key"])
                                        if h.mode in ("local", "remote") and o["evidence"] and not FROZEN
                                        and gv.current().reference else None)  # never moved by a resampled frame
                            job.log(f"SUSPECT SCENERY REFERENCE: {sc_view['key']} matched, but the pit fit puts the frame "
                                    f"at {matched['key']} ({msg2}); the reference was stored for the wrong view"
                                    + (f", set aside as {moved_to}" if moved_to else "") + f"; aiming in {matched['key']}")
                            seen_view, by, vmsg = matched, "pit", msg2
            else:
                by = "pit"
                fit_r = pit_fit_safe(png, tiles, view["guard_camera"], pit_starts)
                job.result["camera"].update({k2: fit_r.get(k2) for k2 in ("ok", "C", "zoom", "start", "seen", "inliers",
                                                                         "frac", "rms_px", "sides", "max_side_shift",
                                                                         "secs", "reason")})
                ok_view, vmsg, vinfo, matched = (hm.match_view(model, view, fit_r["C"]) if fit_r["ok"]
                                                 else (False, ha._fit_text(fit_r), {}, None))
                seen_view = matched or view
                job.result["camera"]["guard"] = {"ok": ok_view, "view": seen_view["key"], **vinfo}
                job.log(f"camera: the pit fit {'accepted' if fit_r['ok'] else 'refused'} the frame "
                        f"({fit_r.get('reason') or 'rim found'}: {fit_r.get('inliers')} of {fit_r.get('seen')} rim points, "
                        f"sides within {fit_r.get('max_side_shift')} tile, {fit_r.get('secs')} s); "
                        f"guard: {'standard view' if ok_view else 'not the standard view'}")
                if ok_view:  # the cross-check from the layout: it can only refuse (an accepted town fit off the view)
                    t_tw = time.time()
                    tw = town_fit_safe(png, s0["root"], fit_r["C"])
                    okx, msgx, _ = (hm.guard(model, seen_view["zoom_dist"], tw["C"], rows) if tw.get("ok")
                                    else (None, f"no cross-check: {tw.get('reason')}", {}))
                    job.result["camera"]["town"] = {**{k2: tw.get(k2) for k2 in ("ok", "C", "ncc", "n_known",
                                                                              "max_quad_shift", "reason")},
                                                    "agrees": okx, "secs": round(time.time() - t_tw, 2)}
                    job.log("camera: town cross-check " + ("agrees" if okx else "DISAGREES" if okx is False else "skipped")
                            + f" ({msgx if okx is not None else tw.get('reason')}; {time.time() - t_tw:.1f} s)")
                    if okx is False:
                        ok_view, vmsg = False, f"the pit fit's view, but the town fit disagrees: {msgx}"
                sc_ok, sc_msg = sc_all[seen_view["key"]][:2]  # the scenery of the view the pit fit found
                if ok_view and sc_ok is False:
                    # the view's own scenery reference disagrees (a shift of 2 px or more): the scenery outside the pit is
                    # fixed (a pit with other rows has its own key), so the view moved. The pit and town fits do not see a
                    # y pan under ~0.1 tile towards the launcher (46 px a tile at Z72.90-R24: -3 px passed both), so they
                    # never overrule the reference
                    ok_view, vmsg = False, ("the scenery differs from this view's reference, though the pit fit "
                                            "accepted the frame. If the scenery itself changed (a game update), delete "
                                            f"data/ref/standard-view/{seen_view['key']}-*.png and run again")
                ref_ok = _reference_guard(vinfo)
                if ok_view and sc_ok is None and h.mode in ("local", "remote") and not ref_ok:
                    job.log(f"camera: scenery reference for {seen_view['key']} NOT stored: the frame is "
                            f"{vinfo.get('across', 0):.3f} tile across and {vinfo.get('along', 0):+.2f} along from it, "
                            f"outside the built-in limits {hm.REF_GUARD} (a relaxed guard must never store one)")
                if (ok_view and sc_ok is None and h.mode in ("local", "remote") and ref_ok and o["evidence"] and not FROZEN
                        and gv.current().reference):  # only a 2560 x 1440 window's own pixels become a reference
                    # a view without a scenery reference: this real frame becomes it (never a test's pretend frame), only
                    # when it is within the built-in guard limits whatever GUARD_PAN / GUARD_ZOOM are set to (19:08: a run
                    # with the guard at 3 tiles stored a 92.99 frame as Z90.00-R30)
                    try:
                        hm.scenery_write(png, seen_view["zoom_dist"], rows)
                        job.log(f"camera: stored this view's scenery as the reference for {seen_view['key']}")
                    except Exception as e:  # a reference is a convenience
                        job.log(f"camera: scenery reference not stored ({type(e).__name__}: {e})")
                if not ok_view:
                    vmsg = f"{vmsg}; {sc_msg}"
            job.result["camera"]["secs"] = round(time.time() - t_cam, 2)
            tries.append({"gap_ms": gap, "notches_out": n_out, "fit_ok": fit_r["ok"], "view_ok": ok_view, "by": by,
                          "view": seen_view["key"] if ok_view else None, "C": fit_r.get("C"), "message": vmsg,
                          "secs": round(time.time() - t_cam, 2)})
            if ok_view:
                break
            # not a view the model knows: no reason to stop when the game's own aim can be read. Its pixel -> ground map
            # (five hovers) says where to put the cursor, whatever the zoom or the pan; the read aim is then launched
            read_calib, why = _read_calib(job, o, model, px_x, px_ang, ha.town_bounds(s0["root"]))
            tries[-1]["read_map"] = why
            if read_calib is not None:
                by = "read"
                break
            if k + 1 < len(ladder):
                g2, n2, _ = ladder[k + 1]
                job.log(f"camera: the view was refused ({vmsg}); wheeling again, {n2} notches out {g2} ms apart")
        job.result["camera"]["tries"] = tries
        job.result["view"]["notches_out"] = tries[-1]["notches_out"]  # as turned (the view's own: from the zoom-in limit)
        job.result["camera"]["by"] = by
        if ok_view and seen_view is not view:  # a view the standard one accepts too (the zoom-out limit after a turn in)
            job.log(f"camera: the frame is {seen_view['key']}, not {view['key']}: {seen_view['why']}; aiming in that view")
            view = {**view, **{k: seen_view[k] for k in ("notches_in", "zoom_dist", "key", "guard_camera")}}
            job.result["view"].update({k: view[k] for k in ("notches_in", "zoom_dist", "key")}, also_view=True)
        if by != "read" and not ok_view:
            job.fail("camera", f"not the standard view: {vmsg} (after {len(tries)} tries, the last {tries[-1]['gap_ms']} "
                               f"ms between notches). Not aimed (a pan, or a wheel notch the game missed): frame "
                               f"{fr(job, frame)} kept with the job. The aim could not be read either: {tries[-1]['read_map']}")
        # a view with no exact pair of its own: aimed only because the guard passed, and said loudly
        uncal = not _view_pairs(model, view["key"])
        calib = read_calib if by == "read" else hm.view_calib(model, view["zoom_dist"], rows)
        along = (job.result["camera"].get("guard") or {}).get("along") if by != "read" and fit_r.get("ok") else None
        if uncal and along is not None and abs(along) > hm.FIT_AIM_ALONG:
            # the frame's own camera, where it is farther from the view than the pit fit's error (3 Dec 19:08: the view
            # expected at 90, the game at 92.99, the dots 0.16-0.20 tile off with the view's camera): the model's camera
            # at the zoom the pit fit measured. The view keeps its name (its pairs and scenery)
            z_fit = hm.fitted_zoom(model, view["zoom_dist"], fit_r["C"], rows)
            calib = {**hm.view_calib(model, z_fit, rows), "view": view["key"], "zoom_dist": view["zoom_dist"],
                     "aim_zoom": z_fit}
            job.log(f"camera: aiming from the fitted camera, ZoomDist {z_fit:.2f} ({along:+.2f} tile along the axis from "
                    f"{view['key']}, over {hm.FIT_AIM_ALONG}; no pair at this view yet)")
        job.result["view"]["aim_zoom"] = calib.get("aim_zoom", view["zoom_dist"])
        view_cal = None if by == "read" else calib   # the confirmed view's camera model (the exact pair is measured on it)
        calib["camera"] = (None if by == "read" else fit_r["C"] if by == "pit"
                           else list(map(float, view["guard_camera"])))
        exp0 = calib["expected_error_deg"]
        job.result["view"]["uncalibrated"] = uncal
        if uncal and by != "read":
            job.log(f"UNCALIBRATED VIEW: no exact pair at {view['key']} yet; aiming with the model "
                    "alone (the camera guard passed). This harvest's pair calibrates it")
        if by == "read":
            job.result["view"].update(standard=False)
            job.ok("camera", f"not a view the camera model knows ({vmsg}); no reason to stop: the game's own pixel -> ground "
                             f"map was read ({len(calib['pairs'])} cursor positions, {calib['max_px']:.2f} px apart at most) "
                             "and the aim is read before the click")
        else:
            job.ok("camera", f"standard view: {tries[-1]['notches_out']} notches out, {view['notches_in']} in (ZoomDist "
                         f"{view['zoom_dist']:.2f}); {vmsg}; aiming with the model's camera of "
                         + (f"the fitted zoom {calib['aim_zoom']:.2f}" if "aim_zoom" in calib else "this view")
                         + " (expected error "
                         + (f"{exp0['loo_rms']:.3f}" if exp0.get("loo_rms") is not None else "UNKNOWN")
                         + f" degrees: {exp0['source']})" + ("; UNCALIBRATED: no exact pair at this view yet" if uncal else "")
                         + f"; {len(tries)} {'try' if len(tries) == 1 else 'tries'}, {tries[-1]['gap_ms']} ms between "
                           "notches")


        check_workers()
        bounds = ha.town_bounds(s0["root"])
        predict, cards = _preview_predictor(job, data)

        # 6a. keys: move the launcher (only when the launch was not written)
        if o["mode"] == "keys":
            job.doing("position")
            _keys_loop(game, job, calib, bounds, px_x, o)

        # 6b. aim and check
        job.doing("aim")

        def target(a):
            return ha.cursor_target(calib, px_x, a, bounds, avoid=cards)

        try:
            tg = target(px_ang)
        except ValueError as e:
            job.fail("aim", f"{e} in this view ({ha._fit_text(fit_r)}): zoomed in too far. Zoom out with the mouse wheel "
                            "until the town's bottom rows and the launcher are in view, then run again")
            return
        if tg.get("on_card"):
            job.log(f"NOTE: no cursor pixel on the aim ray off a building or resource tile; the cursor at {tg['px']} shows "
                    "a hover card")

        # 6c. the aim the game will launch with, read at the pixel and its neighbours
        scorer = _AimScorer(job, data, px_x, px_aim, s0, t_save, reload_at, predict)

        def neighbours(px):
            return ha.neighbour_targets(calib, px_x, px, aimread.SPIRAL_R, bounds, avoid=cards)

        def read_aim(tg, retarget):
            """tg moved to the pixel near it whose aim, as the game has it, is nearest the plan and scores like it; tg as the
            camera model has it when the game's aim cannot be read."""
            nonlocal calib, by
            rd = job.aim_reader
            if rd is None:
                return tg
            must_read = by == "read" or not view["shows_pit"]   # no model aim there: the view was refused, or shows no whole pit
            # not for a retry pixel (retarget None): its frame is compared with the first pixel's, through one camera
            rd.ground = (None if by == "read" or o["mode"] != "save" or rd.map_failed or retarget is None
                         else lambda px, mouse: ha.ground_offset(calib, px, mouse))
            try:
                return _read_aim(job, rd, scorer, tg, px_ang, retarget, neighbours, o["angle_tol"],
                                 written=getattr(job, "aim_write_ready", False))
            except aimread.AimOffModel as e:
                # the camera model is off at this pixel: its camera may be the wrong one (a scenery or fit mismatch the guard
                # did not see, a view with no pair). The game's own map decides, and is exact
                new, why = (None, "already read") if by == "read" or rd.map_failed else _read_calib(job, o, model, px_x,
                                                                                                   px_ang, bounds)
                if new is not None:
                    job.log(f"camera: {e}; the game's own pixel -> ground map is read and used instead")
                    calib, by = {**new, "camera": None}, "read"
                    job.result["camera"]["by"] = by
                    return read_aim(target(px_ang), target)
                if isinstance(e, aimread.AimOffGround):   # only off: the reads correct the model, as far as they reach
                    job.log(f"camera: {e}; the game's own map could not be read ({why})")
                    rd.map_failed = True
                    return read_aim(tg, retarget)
                if must_read:
                    job.fail("aim", f"{e}; {why}. Not launched: the camera model does not know this view")
                _aim_by_model(job, f"{e}; {why}", strict=True)
                return tg
            except aimread.AimUnavailable as e:
                if must_read:   # no view the model knows: nothing to fall back to
                    job.fail("aim", f"the view is not one the camera model knows and the game's aim cannot be read: {e}. Not "
                                    "launched")
                _aim_by_model(job, str(e), strict=isinstance(e, aimread.AimNotCursor))
                return tg

        job.aim_write_ready = write_ok and _aim_write_ready(game, job, o)
        try:
            tg = read_aim(tg, target)
        except ValueError as e:   # through the map just read the aim has no pixel (target)
            job.fail("aim", f"{e} in this view (read from the game). Not launched")

        def aim_of(tg):
            """The angle the preview must show: the one read from the game, else the plan's."""
            return tg["read"]["angle_deg"] if tg.get("read") else px_ang

        def aim_check(tg, name):
            """Move the cursor to tg, take frame NAME and check the preview: (png, st, det, read, ok, message, details,
            moved)."""
            png, st, det, _ = shot(game, job, name, [["move", *tg["px"], AIM_SETTLE_MS]])
            # the camera must be where it was fitted (an edge pan or a wheel turn since then would move the aim). With the
            # aim read, the game says so itself: the same aim, bit for bit, at the same cursor is the same camera, and the
            # step aim_is asks once more at the click
            moved = 0.0
            if by == "read" and not tg.get("read"):   # (a retry pixel always has one: read_aim fails without)
                job.fail("aim", "the view is not one the camera model knows and the aim is not read: not launched")
            if by == "read" and st not in ("harvest", "harvest-moved"):
                job.fail("aim", f"the screen reads {st!r} at the aim, not harvest mode ({det}). Not launched; frame {name}.png "
                                "kept with the job")
            if tg.get("read"):
                why = _read_again(job, tg)
                job.result["camera_at_aim"] = {"by": "read", "ok": why is None, "message": why or "the same aim, bit for bit"}
                if why:
                    job.fail("aim", f"the camera moved between the read and the aim: {why}. Not launched; frame {name}.png "
                                    "kept with the job")
            elif by == "scenery":  # the view was known by its scenery: the aim frame's scenery must still match
                sc_ok, sc_msg, sc_info = hm.scenery_check(png, view["zoom_dist"], rows)
                moved = 0.0 if sc_ok else float("inf")
                job.result["camera_at_aim"] = {"by": "scenery", "ok": bool(sc_ok), "message": sc_msg, **sc_info}
                if not sc_ok:
                    job.fail("aim", f"the camera moved between the view and the aim: {sc_msg}. Not launched; frames "
                                    f"{name}.png and the view frame kept with the job")
            else:  # the pit fit from the fitted camera: the zoom on the harvest line, each side's pan (~0.2 s)
                again = pit_fit_safe(png, tiles, calib["camera"])
                moved = float(np.linalg.norm(np.subtract(again.get("C") or [1e9] * 3, calib["camera"])))
                job.result["camera_at_aim"] = {"by": "pit", "C": again.get("C"), "moved_tiles": moved, "ok": again["ok"],
                                               "max_side_shift": again.get("max_side_shift")}
                if not again["ok"] or moved > CAMERA_MOVE_TOL:
                    job.fail("aim", f"the camera moved between the fit and the aim ({moved:.3f} tile; "
                                    f"{ha._fit_text(again)}). Not launched; frame {name}.png kept with the job")
            d = None
            if predict is not None:  # the whole bent preview against the simulator's (tools/harvest_aim.read_bent)
                try:
                    # the launcher x is the save's in mode "save" (held within the camera's error); keys moved it there only
                    # within the x tolerance, so it is free then
                    d = ha.read_bent(png, calib, predict, px_x, aim_of(tg), x_prior=o["mode"] == "save")
                    ok, msg, info = ha.check_bent(d, px_x, aim_of(tg), o["x_tol_tiles"], o["angle_tol"])
                except Exception as e:  # a reader bug must not decide the launch: the straight check instead, said loudly
                    job.log(f"NOTE: the bent-preview reader failed ({type(e).__name__}: {e}); checking the first straight "
                            "segment only")
                    d = None
            if d is None:  # no simulator town (or the reader failed): the first straight segment only
                d = ha.detect(png, calib, expect_x=px_x)
                ok, msg, info = ha.check(d, px_x, aim_of(tg), o["x_tol_tiles"], o["angle_tol"])
            if ok and job.aim_strict and (d.get("method") != "bent" or info.get("weak")):
                ok, msg = False, "the game's aim was read and is not this cursor's: only a full preview fit may launch"
            return png, st, det, d, ok, msg, info, moved

        def check_result(d, ok, msg, info):
            return {"ok": ok, "message": msg, **info, "method": d.get("method", "straight"),
                    **{k: d.get(k) for k in ("x_world", "angle", "angle_sigma", "x_sigma_tiles", "n_dots", "rms_tiles",
                                             "dots_per_leg", "plan_preview", "fit_preview", "dots_px", "secs")}}

        def few_agree(d):
            """A preview too short (or too hidden) to fit: the camera model aims (_few_dots_agree). Not when the game's aim
            was read and is not this cursor's: then only a full fit of the preview may launch."""
            if job.aim_strict:
                return False, "the game's aim was read and is not this cursor's: only a full preview fit may launch", {}
            r = _few_dots_agree(d, o)
            if r[1]:
                job.result["check"]["few_dots"] = {"ok": r[0], "message": r[1], **r[2]}
            return r

        job.result["cursor"] = tg
        if _written_aim_no_screen_check(job, tg, px_ang):
            return
        png, st, det, d, ok, msg, info, moved = aim_check(tg, "aim")
        job.result["check"] = check_result(d, ok, msg, info)
        few_ok, few_msg, few_info = (False, "", {}) if ok else few_agree(d)
        short = few_ok and d.get("plan_len_tiles", 99.0) < ha.BENT_FEW_SHORT  # no other pixel can show more dots
        if not ok and not short and _too_few_dots(d) and tg.get("alternates"):
            # too few dots to check (cycle 7, 3 Dec 07:33): once more from the next pixel on the ray, a tile or more nearer
            # the launcher, so a hover card at the cursor is elsewhere (about 3 s; not for a preview too short to show
            # more, which the model aims at once)
            alt = {**tg["alternates"][0], "candidates": tg["candidates"], "expected_error_deg": tg["expected_error_deg"],
                   "retry_of": tg["px"]}
            alt = read_aim(alt, None)
            job.log(f"too few preview dots from the cursor at {tg['px']} ({msg}); once more from {alt['px']} "
                    f"({alt['dist_tiles']:.1f} tiles along the aim, {alt['angle_error']:+.4f} from the plan)")
            job.result["cursor_first"], job.result["check_first"] = tg, job.result["check"]
            # the first frame's dots were enough to fit and did not fit (or fitted too loosely): evidence against the plan
            # that a few dots near the launcher cannot answer, so only a full bent fit from the next pixel may launch
            first_unfit = (d.get("method") == "bent" and not d.get("few") and not _no_dots_near(d)) and msg
            tg = alt
            job.result["cursor"] = tg
            png, st, det, d, ok, msg, info, moved = aim_check(tg, "aim-retry")
            job.result["check"] = check_result(d, ok, msg, info)
            first_ok, first_msg = few_ok, few_msg
            few_ok, few_msg, few_info = (False, "", {}) if ok else few_agree(d)
            if not ok and first_ok and _no_dots_near(d):
                # the first pixel's few dots agreed and this one shows none near the preview: the click must be at a
                # pixel whose own frame was checked, so back to the first pixel and look there once more
                job.log(f"no preview dot near the plan's from {tg['px']}; back to {tg['retry_of']}, where {first_msg}")
                job.result["check_retry"] = job.result["check"]
                tg = {**job.result["cursor_first"], "back_from": tg["px"]}
                job.result["cursor"] = tg
                png, st, det, d, ok, msg, info, moved = aim_check(tg, "aim-back")
                job.result["check"] = check_result(d, ok, msg, info)
                few_ok, few_msg, few_info = (False, "", {}) if ok else few_agree(d)
            elif first_unfit and not ok:
                few_ok = False
                few_msg = f"from the first pixel the dots did not fit the plan's preview: {first_unfit}" + (
                    f"; from the next pixel: {few_msg}" if few_msg else "")
            elif first_msg and not first_ok and not ok:
                # the first pixel's few dots disagreed: that refuses, whatever few dots the retry shows
                # (a retry's 1 dot near the launcher cannot see an angle the first frame's farther dots refused), and
                # stands against --model-aim below
                few_ok = False
                few_msg = f"from the first pixel: {first_msg}" + (f"; from the next pixel: {few_msg}" if few_msg else "")
        if ok:
            job.result["check"]["aimed_by"] = "bent fit" if d.get("method") == "bent" else "straight fit"
        elif few_ok:
            # the preview has too few dots to fit (a tight first leg: cycle 18, 3 Dec 09:29, 2 dots over 0.4 tile), and
            # the ones there agree with the plan's preview: the camera model aims, as it has within 0.02 degree of the
            # plan in every recorded harvest; the launcher x is the save's (3 Dec: a tight first leg is never a
            # reason to refuse a launch)
            n = few_info["few_dots"]
            src = "read aim" if tg.get("read") else "model"
            job.result["check"]["aimed_by"] = f"{src}, {n} dot{'s' if n > 1 else ''} agree"
            if tg.get("read"):
                job.ok("aim", f"READ AIM ({job.result['check']['aimed_by']}): {few_msg}; launching on the aim read from the game")
            else:
                job.ok("aim", f"MODEL AIM ({job.result['check']['aimed_by']}): {few_msg}; launching on the camera model, "
                              "launcher x written into the save")
            msg, ok = f"aimed by the {'aim read from the game' if tg.get('read') else 'camera model'}: {few_msg}", True
        if (not ok and not few_msg and not job.aim_strict and o.get("model_aim") and o["mode"] == "save"  # checked dots
                and _no_preview_line(d)):   # (few_msg) decide
            job.result["check"]["model_aim"] = True
            src = "read aim" if tg.get("read") else "model"
            job.result["check"]["aimed_by"] = f"{src}, no preview line (--model-aim)"
            job.ok("aim", f"{src.upper()}{'' if tg.get('read') else ' AIM'}: no readable preview line ({msg}); launching on the "
                          f"{'aim read from the game' if tg.get('read') else 'camera model alone'}, launcher x written into the "
                          "save (--model-aim)")
            ok = True
        if not ok:
            job.fail("aim", f"cursor at {tg['px']}: {msg}" + (f"; {few_msg}" if few_msg else "")
                            + ". Not launched; frame aim.png"
                            + (" and aim-retry.png (from the next pixel)" if job.result.get("cursor_first") else "")
                            + (" and aim-back.png" if tg.get("back_from") else "")
                            + " kept with the job")
        exp = tg.get("expected_error_deg")
        job.ok("aim", f"cursor at {tg['px']} ({tg['dist_tiles']:.1f} tiles along the aim; "
                      + ("the game aims the same at the aim frame, bit for bit" if tg.get("read") else
                         f"camera {calib['camera']}, unchanged at the aim frame within {moved:.3f} tile") + "): "
                      + f"the {'game map read' if by == 'read' else 'calibration'} says this "
                      f"pixel aims {tg['angle_at_pixel']:.3f} ({tg['angle_error']:+.3f} from the plan"
                      + (f", expected error {exp:.3f} degrees" if exp is not None else ", expected error UNKNOWN")
                      + (f"); the game's own aim there, read before the click: {_aim_text(tg, px_ang)}" if tg.get("read")
                         else f"); {job.result['aim_by']}")
                      + f"; preview check: {msg}"
                      + ("; NOTE: the preview check is weak (angle limit over 1 degree)" if info.get("weak") else "")
                      + ("; the preview was read from 1-px dots (far zoom)" if d.get("sparse") else ""))
        if tg.get("aim_read"):
            job.result["aim_read"] = dict(tg["aim_read"], launched=False)   # the pixel the click is for

    # 4-6. the quick launch (_quick_target): the plan's exact aim will be written, so with the game's aim and the launcher
    # read from memory nothing on the screen decides the launch; else (a dry run, --keys, the click) the screen's aim
    quick = _quick_target(game, job, o, px_x, px_aim, px_ang)
    if quick is not None:
        tg = quick
        check_workers()
        job.result["cursor"] = tg
        job.result["aim_read"] = dict(tg["aim_read"], launched=False)
    else:
        if getattr(job, "fixed_dt_on", False):
            # the Fast harvest's frame time went on before harvest mode (_fixed_dt_early); the screen's aim takes many
            # seconds, which at 1/25 s a frame would run the town's clock ~8x before the launch: the game's own frame
            # times while it reads, the same value set again just before the click (step 7)
            job.log("fixed frame time: back to the game's own while the screen's aim is read; set again before the click")
            _fixed_dt_restore(game, job)
            if getattr(job, "fixed_dt_on", False):   # the restore's answer was lost: what the game runs at is not known
                job.fail("fixed frame time", "not put back to the game's own before the screen's aim (see the log): "
                                             "not launched")
            job.fixed_dt_early_undone = True
        screen_aim()

    if o["dry_run"]:
        job.ok("dry run", "aimed and checked; not launched. Move the mouse to cancel, or click to launch by hand")
        return

    # 7. launch
    job.doing("launch")
    rec = None if fast else _record_start(game, job, o)
    if o.get("fixed_dt"):  # chosen (measured, when the site sent no rate) and its code checked before the trace starts
        if getattr(job, "fixed_choice", None) is None and not getattr(job, "fixed_dt_tried", False):
            fixed_dt_choose(game, job, o, plan, measure_now=fast)
        if (o["fixed_dt"] == fixeddt.DEFAULT and getattr(job, "fixed_choice", None)
                and not getattr(job, "fixed_dt_on", False)):
            _fixed_dt_probe(game, job)
    mem = _mem_start(game, job, o) if fast and not o["dry_run"] else None
    job.mem_on = bool(mem)
    # the fixed frame time, just before the click (refused -> not launched); already on since before harvest mode with
    # the Fast harvest (_fixed_dt_early)
    if getattr(job, "fixed_choice", None) and not getattr(job, "fixed_dt_on", False):
        _fixed_dt_set(game, job, o, fast)
        if getattr(job, "fixed_dt_early_undone", False):
            job.result["fixed_dt"]["early"] = False
            job.result["fixed_dt"]["early_note"] = ("on before harvest mode, back to the game's own for the screen's aim, "
                                                    "set again before the click")
    job.doing("harvest")  # the overlay is off the screen before the click and while the workers run, unless the frame time
    # is fixed (helper/overlay.py stays_up)
    _harvest_eta(None, job)
    # marked launched BEFORE the click goes out: a call that fails after sending it (a timeout in the wait or the shot)
    # must keep the trace and the recording; only a click the agent did not send (mouse moved) clears it
    job.launched = {"rec_name": rec, "save_before": data}  # from here on a stop keeps the trace and the recording
    try:
        r = _launch(game, job, h, tg, px_aim, px_ang, o)
    except _FineAimFirst as e:
        if quick is not None:
            # a quick launch's write was refused before any key (nothing pressed; the trace and the fixed frame time stay
            # on): the screen's aim as before, with the cursor's aim read to the click's tolerance and scored, then the
            # click at that checked pixel
            job.log(f"aim write: not used ({e}): no quick launch; the camera, the cursor's aim to the click's tolerance "
                    "and the preview check first, then the click")
            job.launched = None   # a stop on the way is a stop before the launch
            screen_aim(write_ok=False)
            job.doing("harvest")   # the screen's aim showed the panel again: off the screen before the click (Codex, #208)
            job.launched = {"rec_name": rec, "save_before": data}
            quick = None
            r = _click_launch(job, h, tg)
        else:
            # the write was expected (its read-only preflight answered), so the cursor's aim was read only near the plan; the
            # click launches the cursor's own aim, so it is read to the click's tolerance and scored, and a new pixel's
            # preview checked, before the click (nothing pressed yet: the trace and the fixed frame time stay on)
            job.log(f"aim write: not used ({e}): the cursor's aim is read again to the click's tolerance first")
            job.aim_write_ready = False
            tg = read_aim({k: v for k, v in tg.items() if k not in ("read", "read_error")}, target)
            # always looked at again: the search leaves the cursor on its last hover, which need not be the pixel it chose
            # (even the first one again), and the check moves it back there and reads the game's aim at it (Codex, #192)
            png, st, det, d, ok, msg, info, moved = aim_check(tg, "aim-click")
            job.result["check_click"] = check_result(d, ok, msg, info)
            # as the first check (a red preview is no pass: the game will not fire it, notes/aim-write.md)
            if not ok and not few_agree(d)[0]:
                job.launched = None
                job.fail("launch", f"aim write not used, and the click's pixel {tg['px']} does not pass the preview "
                                   f"check ({msg}): not launched")
            if tg.get("aim_read"):
                job.result["aim_read"] = dict(tg["aim_read"], launched=False)
            r = _click_launch(job, h, tg)
    written = "aim_write" in job.result
    if getattr(job, "rec", None):
        job.rec["launch_unix_ms"] = (r.get("times") or {}).get("click_here")
    keep(job, "launched", (r.get("shots") or {}).get("launched"))
    t_launch = time.monotonic()
    if o.get("clock_read", True):
        _counter_follow_start(game, job)   # the game's counter followed from the clock's end (read only)
        _harvest_eta(game, job)   # the harvest clock read from the game: the countdown from what is left of it
    if tg.get("aim_read"):
        job.result["aim_read"]["launched"] = True
    job.ok("launch", f"the aim written into the game and launched with the Shoot key: {tg['read']['angle_deg']:.6f}"
           if written else f"clicked at {tg['px']}")
    data_before, secs_before = data, t_launch - t_save
    _mem_arm(game, job, memcheck.TOWN, town, "the summary", now_too=False)   # the summary, then the town and its notices

    def result_of(new):
        """The result from the save the game wrote after the harvest: into job.result at once (the website shows it as
        soon as it is there); returns (s1, gathered, dx, da)."""
        s1 = save_facts(new)
        gathered = {k: s1["resources"].get(k, 0) - s0["resources"].get(k, 0) for k in s1["resources"]}
        dx, da = (s1["x"] - px_x) / ha.TILE, s1["angle"] - px_ang
        job.result["recorded_launch"] = {"x_world": s1["x"], "aim": list(s1["aim"]), "angle_deg": s1["angle"],
                                         "dx_tiles": dx, "dangle": da}
        job.result["gathered"] = gathered
        return s1, gathered, dx, da

    saved = {}   # the save after the harvest, when read as the summary closed (at_cool)

    def at_cool():
        """The summary's Cool was clicked (close_notices): the game's own frame time back first, then the save the game
        writes as the summary closes, read the moment it is written (the agent watches it on the game PC) and its result
        published, before the looks that follow the click, the memory trace and the recording. Never stops the job: step
        9 reads the save as before when this did not."""
        job.summary_at = getattr(job, "summary_at", None) or time.time()   # the flight's end (helper/steptimes.py)
        if o.get("clock_read", True):   # the same read-only probe as the harvest clock (off: no memory reads)
            _read_counter(game, job)
        if getattr(job, "fixed_dt_on", False):
            _fixed_dt_restore(game, job)
        try:
            t_w = time.monotonic()
            changed, _ = h.wait_file_change(game.save_path(), s0["sha1"], SAVE_AT_CLOSE_S)
            if changed:
                saved["data"] = game.read_save()
                result_of(saved["data"])
                job.log(f"the save after the harvest read {time.monotonic() - t_w:.2f} s after the Cool click: "
                        f"gathered {job.result['gathered']}")
            else:
                job.log(f"the save did not change within {SAVE_AT_CLOSE_S:g} s of the Cool click: read after the summary")
        except Exception as e:   # step 9 reads it
            job.log(f"the save after the harvest not read at the Cool click ({type(e).__name__}: {e}); read after the "
                    "summary")

    # 8. summary (the cursor parked off the dialog, so no building's hover card covers it)
    # the harvest ran: a failure from here on (a dialog the job does not know, a notice that will not close) still
    # keeps the memory trace and the recording, the evidence of what the game did
    try:
        try:
            png, st, det = _summary(game, job, h, o, fast, t_launch, on_click=at_cool if fast else None)
        finally:  # the harvest is over (or the job stops): the game's own frame time back before anything else
            if getattr(job, "fixed_dt_on", False):
                _fixed_dt_restore(game, job)
        if o.get("clock_read", True) and "harvest_gathered" not in job.result:   # at_cool did not run (a slow summary)
            _read_counter(game, job)
    except Exception:
        job.log("the summary step failed: keeping the memory trace and the recording anyway")
        _counter_follow_stop(game, job)
        try:
            _keep_harvest_evidence(game, job, o, mem, fast, rec)
        except Exception as e:  # never in place of the summary step's own failure
            job.log(f"evidence not kept: {type(e).__name__}: {e}")
        raise
    # the flight's real pace, from the clock's read to the summary's Cool click (or the summary step's end), before the
    # trace and the recording are kept (helper/steptimes.py: the next countdowns; Codex, #283)
    hc = getattr(job, "harvest_clock", None)
    if hc:
        end = getattr(job, "summary_at", None) or time.time()
        job.result["harvest_flight"] = {"game_s": round(hc[1] + FLIGHT_TAIL_SECS, 2), "real_s": round(end - hc[0], 2)}
    # the recording stopped now, copied after the result (a copy of ~200 MB took 13-29 s, in front of the result, in every
    # harvest of 4 Dec; notes/harvest-speed.md)
    _keep_harvest_evidence(game, job, o, mem, fast, rec, fetch=False)

    # 9. the save after the harvest
    job.doing("read")
    t0 = time.monotonic()
    new = saved.get("data")
    if fast and new is None:  # the agent watches the file on the game PC
        changed, _ = h.wait_file_change(game.save_path(), s0["sha1"], o["save_timeout"])
        new = game.read_save() if changed else None
    while new is None and not fast and time.monotonic() - t0 < o["save_timeout"]:
        if h.sha1(game.save_path()) != s0["sha1"]:
            new = game.read_save()
            break
        game.sleep(10)
    if new is None:
        job.fail("save after the harvest", f"meta1.yankai did not change within {o['save_timeout']} s")
    _keep_saves(job, data_before, new)
    s1, gathered, dx, da = result_of(new)
    match = _aim_match(job, tg, px_ang, s1["aim"])
    secs, offline, timing = forecast_secs(s0["root"], s1["root"], secs_before, reload_at,
                                          job.result.get("load_earning_secs"))
    fc = _forecast(job, data_before, (s1["x"], tuple(s1["aim"])), s0["order"], secs, offline, timing,
                   offline_range(secs, offline, job.result.get("load_earning_secs") is not None or reload_at is None,
                                 has_guild(s0["root"])),
                   new, job.result.get("load_earning_secs") is not None)
    job.ok("save after the harvest", f"the game recorded x {s1['x']:.4f} ({dx:+.3f} tile), {s1['angle']:.3f} "
                                     f"degrees ({da:+.3f} from the plan"
                                     + (f"; the cursor pixel was to aim {tg['angle_at_pixel']:.3f}"
                                        if tg.get("angle_at_pixel") is not None else "")
                                     + "); resources gathered (save before and after): "
                                     f"{gathered}" + (f"; forecast from the save before at the recorded launch: {fc}"
                                                      if fc else "") + (f"; {match}" if match else ""))
    if fast:   # the result is read: now the recording (stopped at the summary) is copied here, trimmed and sent on
        _agent_rec_finish(game, job, o)
    if o.get("record_asked") and job.result.get("mem_trace"):
        _replay_check(job)
    # 10. the exact pair (cursor pixel -> recorded launch) goes into the log, and the calibration is refitted on it
    if written:   # the recorded angle is the one written, not this pixel's: a pair of the camera model it is not
        job.log(f"exact pair not logged: the aim was written into the game (cursor {tg['px']} aimed "
                f"{tg['cursor_read']['angle_deg']:.6f}, launched {s1['angle']:.6f})")
    elif FROZEN and not getattr(h, "log_pairs", False):  # ballxpit-helper.exe: data/ is its unpacked bundle, deleted
        # when it exits; its calibration is the one it was built with (packaging/helper.spec)
        job.log(f"exact pair not logged (ballxpit-helper.exe keeps the calibration it was built with): cursor "
                f"{tg['px']} -> {s1['angle']:.4f} degrees, aim error {s1['angle'] - tg['angle_at_pixel']:+.4f}")
    elif not gv.current().reference:  # a resampled window's pixels are not the calibration's
        job.log(f"exact pair not logged (a {gv.current()} window): cursor {tg['px']} -> {s1['angle']:.4f} degrees, aim "
                f"error {s1['angle'] - tg['angle_at_pixel']:+.4f}")
    elif o["evidence"] and (game.host.mode in ("local", "remote") or getattr(h, "log_pairs", False)):  # selftest: own files
        if by == "read" and (view_cal is None or ha.ground_offset(view_cal, tg["px"], tg["read"]["mouse"]) > PAIR_TILES):
            # no view of the model's: not a pair of one (the exact pairs stay in result.aim_reads)
            job.log("exact pair not logged: aimed through the game's own map, not in a view of the camera model")
        else:
            # aimed through the game's own map in a confirmed view: its pair measures that view's model, as any other
            pair = tg if by != "read" else {**tg, "angle_at_pixel": ha.pixel_angle(view_cal, tg["px"], px_x)}
            _log_evidence(job, d, s1, pair, ha.AIM_LOG_PATH, (calib if by != "read" else view_cal).get("camera"),
                          job.result.get("view"), model)
            _refit(job)


PAIR_TILES = 0.2   # a pixel read this far from the confirmed view's model is not a pair of that view (the camera moved since)


def _read_aim_decides(job, o):
    """(True, None) when the game's aim can be read now (harvest mode, the town's launcher: the agent's mem_aim), so the
    camera need only suggest the first pixel; else (False, why)."""
    if o["mode"] != "save":
        return False, "--keys places the launcher through the camera"
    if job.aim_reader is None:
        return False, job.result.get("aim_by") or "the game's aim is not read"
    why = None
    for k in range(3):   # the view may still be settling after the wheel
        try:
            job.aim_reader.check_now()
            return True, None
        except aimread.AimError as e:
            why = str(e)
            if isinstance(e, aimread.AimUnavailable):
                break
            job.aim_reader.sleep(0.5)
    return False, why


def _read_calib(job, o, model, x_world, angle_deg, bounds):
    """(calibration, None): the game's own pixel -> ground map, read at five cursor positions in harvest mode, through
    which the plan's aim has a pixel on screen; (None, why) when it cannot be read or the aim is not in this view. Hovers
    only: nothing is clicked."""
    can, why = _read_aim_decides(job, o)
    if not can:
        return None, why
    c, n0 = model["camera"], len(job.aim_reader.reads)
    for k in range(2):   # once more if the camera moved between the reads
        try:
            calib = ha.ground_calib(aimread.probe(job.aim_reader, ha.probe_pixels()), [float(c["cx"]), float(c["cy"])])
            ha.cursor_target(calib, x_world, angle_deg, bounds)
            job.log(f"camera: the game's pixel -> ground map read at {len(calib['pairs'])} cursor positions, the fifth "
                    f"{calib['max_px']:.2f} px off the first four's")
            job.result["camera"]["read_map"] = {"pairs": calib["pairs"], "max_px": calib["max_px"],
                                                "H": calib["H"].tolist()}
            return calib, None
        except aimread.AimUnavailable as e:
            why = str(e)
            break
        except (aimread.AimError, ValueError) as e:
            why = str(e)
    # no map: these reads are kept apart, so a later failing read is judged as if they were not made
    job.result.setdefault("map_reads", []).extend(job.aim_reader.reads[n0:])
    del job.aim_reader.reads[n0:]
    return None, why


def _read_again(job, tg):
    """None when the game still aims with the bits read at tg's pixel, else why not."""
    try:
        r = aimread.call(job.aim_reader.h)
    except aimread.AimError as e:
        return str(e)
    if r["bits"] != tg["read"]["bits"]:
        return f"the game aims {r['angle_deg']:.6f}, it was read {tg['read']['angle_deg']:.6f}"
    return None


def _aim_reader(game, job, o, x_world):
    """job.aim_reader: the reader of the game's aim (through the job agent), or None and the reason
    in the job (the camera model aims)."""
    job.aim_reader, job.aim_strict = None, False
    if not o["read_aim"]:
        return _aim_by_model(job, "--no-read-aim")
    if not getattr(game.host, "agent", False):
        return _aim_by_model(job, "no job agent")
    job.aim_reader = aimread.Reader(game.host, (x_world, (ha.LAUNCH_GY - 0.5) * ha.TILE), game.sleep)
    job.result["aim_reads"] = job.aim_reader.reads   # every hovered pixel with the aim the game had there
    job.result["aim_by"] = "read from the game"


def _aim_by_model(job, why, strict=False):
    """The camera model aims from here on (the game's aim is not, or cannot be, read): said in the log, the aim step and
    the result. strict: what was read is not this cursor's aim, so only a full fit of the preview may launch."""
    job.aim_strict = strict
    job.aim_reader = None
    job.result["aim_by"] = f"CAMERA MODEL AIM (the game's aim is not read: {why})"
    job.log(job.result["aim_by"])


def _aim_text(tg, plan_deg):
    r = tg["read"]
    return (f"{r['angle_deg']:.6f} degrees ({r['angle_deg'] - plan_deg:+.6f} from the plan; floats {r['aim'][0]:.9g}, "
            f"{r['aim'][1]:.9g})")


WRITTEN_UNSCORED = {"rate": "good", "scored": False, "index": {},
                    "why": "not scored: the plan's exact aim is written into the game at the launch, not this one"}


def _read_aim(job, reader, scorer, tg, plan_deg, retarget, neighbours, angle_tol, written=False):
    """Step 6c: the target among tg's pixel and its neighbours whose aim, read from the game, is nearest the plan and
    does not score clearly worse. Raises AimUnavailable when nothing could be read; a read that fails after others
    worked, a moved mouse or camera, or no usable aim stops the job.
    written: the plan's exact aim will be written into the game at the launch (_aim_write_ready): the cursor's own aim
    only has to show the game aiming near the plan (within aimread.NEAR_DEG, the spread the plan was scored over), so
    the search stops there and such an aim is not scored (the forecasts were 3-6 s of every harvest)."""
    reader.last = None   # the preview look moved the cursor since the last read
    n0, t0 = len(reader.reads), time.monotonic()

    def score(t):
        return WRITTEN_UNSCORED if written and abs(t["read_error"]) <= aimread.NEAR_DEG else scorer.score(t)
    try:
        found = aimread.search(reader, tg, plan_deg, retarget, neighbours,
                               tol=aimread.NEAR_DEG if written else aimread.TOL_DEG)
        near = found[0]
        tried = [near]
        if score(near)["rate"] != "good":
            job.log(f"the aim nearest the plan ({near['read']['angle_deg']:.4f}): {score(near)['why']}; trying "
                    "neighbours")
            scorer.needed = True   # an aim that cannot be scored is no way out of a poor score
            found = aimread.search(reader, tg, plan_deg, None, neighbours, more=True, found=found)
            for t in found:
                if t is near or abs(t["read_error"]) > aimread.NEAR_DEG:
                    continue
                tried.append(t)
                if score(t)["rate"] == "good":
                    break
    except aimread.AimError as e:
        if isinstance(e, aimread.AimOffGround) or (isinstance(e, aimread.AimUnavailable) and not reader.reads):
            raise   # the game's own map, or the camera model instead (run's read_aim)
        job.fail("aim", f"the aim must not be used: {e}. Not launched")
        raise  # not reached: job.fail raises
    best = next((t for t in tried if score(t)["rate"] == "good"), None)
    if best is None:   # no good one within reach: the best of the weak ones
        weak = [t for t in tried if score(t)["rate"] == "weak"]
        best = max(weak, key=lambda t: score(t)["index"].get("plan spread") or 0.0, default=None)
    if best is None:
        job.fail("aim", f"every aim the cursor can reach near the plan's {plan_deg:.4f} scores clearly worse than the "
                        "plan's: " + "; ".join(f"{t['read']['angle_deg']:.4f} {score(t)['why']}" for t in tried)
                        + ". Not launched; make the plan again")
    sc = score(best)
    far = abs(best["read_error"])
    if far > angle_tol or (far > aimread.NEAR_DEG and not sc["scored"]):
        job.fail("aim", f"the nearest aim the cursor reaches is {best['read_error']:+.4f} degrees from the plan, more than "
                        + (f"the {angle_tol} allowed" if far > angle_tol else
                           f"the {aimread.NEAR_DEG} it was scored over, and it is not scored ({sc['why']})")
                        + ". Not launched")
    rec = {"px": list(best["px"]), "plan_deg": plan_deg, "angle_deg": best["read"]["angle_deg"],
           "error_deg": best["read_error"], "aim": list(best["read"]["aim"]), "bits": best["read"]["bits"],
           "mouse": list(best["read"]["mouse"]), "launcher": best["read"]["launcher"], "pixels": len(reader.reads) - n0,
           "model_error_deg": best["read"]["angle_deg"] - best["angle_at_pixel"], "score": sc,
           "secs": round(time.monotonic() - t0, 2), "for_write": bool(written)}
    job.ok("aim read", f"cursor {tuple(best['px'])}: the game aims {_aim_text(best, plan_deg)}; the camera model said "
                       f"{best['angle_at_pixel']:.4f}; {len(reader.reads) - n0} pixels hovered in "
                       f"{time.monotonic() - t0:.1f} s; {sc['why']}")
    # a retry's next pixels: the first target's, those a tile nearer the launcher than this pixel
    alts = [a for a in tg.get("alternates") or [] if a["dist_tiles"] <= best["dist_tiles"] - 1.0]
    return {**best, "candidates": tg.get("candidates", len(found)), "alternates": alts, "aim_read": rec,
            "angle_error": best["angle_at_pixel"] - plan_deg,
            **({"retry_of": tg["retry_of"]} if "retry_of" in tg else {})}


class _AimScorer:
    """The plan forecast at a read aim against the plan's own: `bxp forecast` of this harvest from the save the game
    loaded, at the plan's exact angle, at the plan over the spread it was scored with, and at the read aim. Without a
    forecast (the engine not built, a failure) an aim is kept unscored, and said so; a red preview is always bad."""

    def __init__(self, job, data, x, plan_aim, s0, t_save, reload_at, predict):
        self.job, self.data, self.x, self.plan_aim = job, data, x, tuple(plan_aim)
        self.order, self.predict = s0["order"], predict
        wall = max(0.0, time.monotonic() - t_save) + 3.0
        _, offline, _ = forecast_secs(s0["root"], {}, 86400, reload_at, job.result.get("load_earning_secs"))
        self.secs, self.offline = wall + offline, offline
        self.base, self.memo, self.why, self.d, self.n, self.needed = None, {}, None, None, 0, False

    def _one(self, launch_aim, aim_deg=0.0):
        self.n += 1
        res = engine.forecast({"save": os.path.join(self.d, "save.json"), "launch": [self.x, list(launch_aim)],
                               "order": list(self.order) or None, "secs": self.secs, "offline": self.offline,
                               "runs": aimread.SCORE_RUNS, "seed": 1, "aim_deg": aim_deg, **_frame_opts(self.job)},
                              self.d, timeout=aimread.SCORE_SECS, name=f"aim-{self.n}")
        return {k: v["total"]["mean"] for k, v in res["keys"].items()}

    def _bases(self):
        if self.base is None and self.why is None:
            try:
                self.d = os.path.join(self.job.dir, "save-aim-score")
                os.makedirs(self.d, exist_ok=True)
                with open(os.path.join(self.d, "meta1.yankai"), "wb") as f:
                    f.write(self.data)
                decode_to_json(os.path.join(self.d, "meta1.yankai"), os.path.join(self.d, "save.json"))
                self.base = {"plan": self._one(self.plan_aim),
                             "plan spread": self._one(self.plan_aim, aimread.NEAR_DEG)}
            except Exception as e:
                self.why = f"{type(e).__name__}: {e}"
                self.job.log(f"NOTE: the read aim is not scored ({self.why})")
        return self.base

    def score(self, tg):
        """{"rate" (aimread.rate; unscored: good), "scored", "why", "forecast", "index"} of one read target (kept per aim)."""
        key = tuple(tg["read"]["bits"])
        if key not in self.memo:
            self.memo[key] = self._score(tg)
        return self.memo[key]

    def _score(self, tg):
        if self.predict is not None:
            try:
                red = bool(self.predict(self.x, tg["read"]["angle_deg"]).get("red"))
            except Exception:  # the preview check after this says what the reader could not
                red = False
            if red:
                return {"rate": "bad", "scored": True, "index": {}, "why": "would draw a red preview (the launch is disabled)"}
        bases = self._bases()
        if not bases:
            return {"rate": "bad" if self.needed else "good", "scored": False, "index": {}, "why": f"not scored ({self.why})"}
        try:
            fc = self._one(tg["read"]["aim"])
        except Exception as e:
            self.base, self.why = None, f"{type(e).__name__}: {e}"   # no more forecasts in this job
            return {"rate": "bad" if self.needed else "good", "scored": False, "index": {}, "why": f"not scored ({self.why})"}
        rate, ix = aimread.rate(fc, bases)
        txt = ", ".join(f"{v:.2f} of the {n}'s" for n, v in ix.items() if v is not None) or "nothing to compare"
        return {"rate": rate, "scored": True, "index": ix, "forecast": fc, "base": bases,
                "why": {"good": "forecast at that exact aim: ", "weak": "forecasts weak: ",
                         "bad": "forecasts clearly worse: "}[rate] + txt}


def _mem_arm(game, job, states, town, where, now_too=True):
    """The memory check (helper/memcheck.py) for the clicks from here on: the game's state one of `states` and its town
    `town`, read before each click and key. Off (no agent, a game build the helper does not know): said once, the screen
    checks decide. A mismatch already (now_too; not for the summary, armed while the workers still bounce): the job stops
    here, nothing clicked."""
    ok, why, now = memcheck.arm(game.host, states, town)
    job.result.setdefault("memory_check", []).append({"where": where, "states": list(states), "armed": ok,
                                                       "why": why, "now": now})
    if not ok:
        if getattr(job, "mem_armed", False):   # readable a moment ago: never a click unchecked from here
            job.fail(where, f"not clicked: the game's memory could not be read for the check any more ({why})")
        if not getattr(job, "mem_off_said", False):   # a step, so the site shows it (director, 4 Dec: decision 5)
            job.ok("memory check", f"off for this harvest ({why}): the screen checks decide, as before")
            job.mem_off_said = True
        return
    if not getattr(job, "mem_armed", False):
        job.ok("memory check", "on: before every click and key the game's own state and town are read from its memory")
    job.mem_armed = True
    if now and now_too:
        job.fail(where, f"not clicked: {now} (read from the game's memory)")


class _FineAimFirst(Exception):
    """The aim write was expected and is not used: the click needs the cursor's aim read to the click's tolerance."""


def _aim_write_planned(game, o):
    """Whether _launch will try the aim write (the same switches it reads)."""
    soft = o.get("aim_write") == aimwrite.DEFAULT
    cfg = getattr(game, "cfg", None) or {}
    return bool(o.get("aim_write")) and not (soft and o.get("write_aim") is None and not cfg.get("write_aim", True))


def _aim_write_ready(game, job, o):
    """True when the launch will write the plan's exact aim: asked for, the game's aim read, and the agent's read-only
    aim_write "get" answers (the same build and object checks its launch makes before any key) with the game aiming
    (kAimWorkers). Then the cursor's own aim only has to be near the plan (_read_aim written). Never raises."""
    if job.aim_reader is None or not _aim_write_planned(game, o):
        return False
    try:
        r = aimwrite.get(game.host)
    except Exception as e:
        job.log(f"aim write: the read-only check did not answer ({type(e).__name__}: {e}); the cursor's aim is read to "
                "the click's tolerance")
        return False
    if r.get("state") != 4:
        job.log(f"aim write: the game reads CurState {r.get('state')}, not aiming; the cursor's aim is read to the click's "
                "tolerance")
        return False
    return True


def _written_aim_no_screen_check(job, tg, plan_deg):
    """The screen's aim with the aim write ready (the quick launch was not taken, 4 Dec job 20261204-143646: a helper
    without it, or the launcher not read in time): the game launches the plan's written float bits, never the cursor's
    aim, so no preview frame decides the launch. Red is the game's code rule, already in the plan and checked again by
    the write itself (BallPreview._isEnabled read from the game), never screen dots; on the 4 Dec job the dots check
    refused a tight first leg (1.6 tiles, hidden under the launcher) with 0 dots and blocked a written launch. The cursor
    is put back on its pixel and the game's aim read there once more (the write's own guard needs the cursor where it was
    read), with the launcher read from the game where the save put it (the write sets only the direction). True: tg is
    ready for _launch; False (that read failed, no launcher read, or no aim was read): the preview check as before.
    A write refused at the launch raises _FineAimFirst, and _run then checks the click's pixel on the screen."""
    if not getattr(job, "aim_write_ready", False) or not tg.get("read") or job.aim_reader is None:
        return False
    try:
        r = job.aim_reader.at(tg["px"])
    except aimread.AimError as e:
        job.log(f"aim write: the aim at {tg['px']} could not be read again ({e}); the preview is checked on the screen")
        return False
    if r.get("launcher") is None:   # the write sets the direction only: the launcher's x must be read where the save
        # put it (aimread.check, within LAUNCH_TOL) before the preview frame is skipped, else the frame checks it (Codex, #220)
        job.log(f"aim write: the launcher is not read from the game ({r.get('launcher_why')}); the preview is checked on "
                "the screen for its position")
        return False
    tg["read"], tg["read_error"] = r, r["angle_deg"] - plan_deg
    if tg.get("aim_read"):
        tg["aim_read"] = dict(tg["aim_read"], angle_deg=r["angle_deg"], aim=list(r["aim"]), bits=r["bits"])
        job.result["aim_read"] = dict(tg["aim_read"], launched=False)
    job.result["check"] = {"ok": True, "method": "none", "aimed_by": "the plan's aim written",
                           "message": "no preview frame: the plan's exact aim is written into the game at the launch "
                                      "(red is the game's code rule, checked by the write)"}
    job.ok("aim", f"cursor at {tg['px']}: the game aims {r['angle_deg']:.6f} there ({r['angle_deg'] - plan_deg:+.6f} from "
                  f"the plan); no preview check: the plan's {plan_deg:.6f} degrees is written into the game at the launch "
                  "and read back")
    return True


QUICK_SETTLE_S = 2.0  # harvest mode just opened: the game's aim read again until it holds still, at most this long


def _quick_target(game, job, o, px_x, px_aim, px_ang):
    """The quick launch (asked 4 Dec: the launch within 10 s of pressing Harvest): the target for _launch, or None for
    the screen's aim (screen_aim: the camera, the cursor's aim read pixel by pixel, the preview frame).

    When the plan's exact aim will be written into the game (_aim_write_ready: asked for, and the agent's read-only check
    answers with the game aiming, in the game build the helper knows), the cursor's pixel decides nothing: the game
    launches the written float bits, and the write itself checks them (written, read back, held 4 frames, the game's own
    preview rule BallPreview._isEnabled, the cursor not moved, the game in front). What the screen still answered before
    the launch is read from the game's memory instead, read-only: one read of the aim and the launcher (aimread.check:
    the launcher where the save put it, within 0.1 tile; the aim the direction to the game's cursor position, so the
    game is in harvest mode and taking the mouse). After the launch the aim recorded in the save and in the memory trace
    is compared to the written bits as always (_aim_match). Not for a dry run (it shows the aimed preview), --keys, a
    helper that does not read the aim, or an aim the game clamps; a write refused at the launch falls back to the
    screen's aim and the click (_run)."""
    if (o["mode"] != "save" or o["dry_run"] or not o.get("quick", True) or job.aim_reader is None
            or not getattr(game.host, "agent", False)):
        return None
    try:
        aimwrite.aim_of(px_aim)
    except aimwrite.AimWriteError:
        return None
    if not _aim_write_ready(game, job, o):
        return None
    t0 = time.monotonic()
    job.aim_write_ready = True   # a write refused at the launch: _FineAimFirst, never a click at the parked cursor
    while True:
        try:
            r = job.aim_reader.check_now()
            if r["launcher"] is None:   # no launcher of its own read: the preview frame checks where it stands
                raise aimread.AimUnavailable(f"the launcher is not read ({r.get('launcher_why')})")
            break
        except aimread.AimError as e:
            unreadable = isinstance(e, aimread.AimUnavailable) and not isinstance(e, aimread.AimNotCursor)
            if unreadable or time.monotonic() - t0 >= QUICK_SETTLE_S:   # not this cursor's aim yet: read again
                job.log(f"quick launch: not taken, the game's aim and launcher are not read ({e}); aiming on the screen")
                return None
            game.sleep(0.2)   # the view's opening move: read again
    dx = (r["launcher"][0] - px_x) / ha.TILE
    secs = round(time.monotonic() - t0, 2)
    rec = {"px": list(o["park"]), "plan_deg": px_ang, "angle_deg": r["angle_deg"], "error_deg": r["angle_deg"] - px_ang,
           "aim": list(r["aim"]), "bits": r["bits"], "mouse": list(r["mouse"]), "launcher": r["launcher"], "pixels": 0,
           "model_error_deg": None, "score": WRITTEN_UNSCORED, "secs": secs, "for_write": True, "quick": True}
    job.result["aim_reads"].append({"px": tuple(o["park"]), "window_px": tuple(r["cursor"]), "model_deg": None,
                                    **{k: r[k] for k in ("angle_deg", "aim", "bits", "mouse")}})
    job.result["check"] = {"ok": True, "method": "none", "aimed_by": "the plan's aim written (quick launch)",
                           "message": "no preview frame: the plan's exact aim is written into the game at the launch",
                           "launcher_dx_tiles": dx}
    job.ok("aim read", f"quick launch: harvest mode, the game aims {r['angle_deg']:.6f} at the parked cursor "
                       f"{tuple(o['park'])}; the launcher reads x {r['launcher'][0]:.4f} ({dx:+.4f} tile from the "
                       f"save's); read in {secs:.2f} s. No camera, cursor search or preview frame: the plan's "
                       f"{px_ang:.6f} degrees is written into the game at the launch and read back")
    return {"px": list(o["park"]), "read": r, "read_error": r["angle_deg"] - px_ang, "angle_at_pixel": None,
            "angle_error": None, "dist_tiles": None, "quick": True, "aim_read": rec}


def _click_launch(job, h, tg):
    """The launch click, only while the game still holds the aim that was read, bit for bit. The steps' answer."""
    if getattr(job, "lock_phase", None) is not None:
        job.result["phase_lock"] = {"skipped": "a mouse-click launch: only the Shoot key can wait for the clock"}
        job.log("phase lock skipped: a mouse-click launch cannot wait for the world clock (only the Shoot key can)")
    hold = [["aim_is", *tg["read"]["bits"]]] if tg.get("read") else []
    try:
        r = h.desktop_steps(hold + [["click_here", *tg["px"], 1500], ["shot", "launched"]])
    except memcheck.MemCheckStop as e:   # stopped before the click
        job.launched = None
        job.fail("launch", f"not launched: {e}")
    if r.get("stopped"):
        job.launched = None
        job.fail("launch", f"not launched: {r['stopped']} " + (
            f"(the game's aim is no longer the one read, {tg['read']['angle_deg']:.6f})"
            if str(r["stopped"]).startswith("aim-changed") else "(someone moved the mouse after the check)"))
    return r


def _launch(game, job, h, tg, plan_aim, plan_deg, o):
    """The launch: the plan's exact aim written into the game, or the mouse click. Off (--no-write-aim, the request's
    write_aim false, config "write_aim" false, a harvest that does not read the aim), or an aim that was not read: the
    click. On by default, and the game's build or addresses cannot be confirmed (nothing pressed, nothing left written):
    the click, and the job says why. Any other refusal is a safety stop of its own: not launched."""
    soft = o.get("aim_write") == aimwrite.DEFAULT
    cfg = getattr(game, "cfg", None) or {}
    off = not o.get("aim_write") or (soft and o.get("write_aim") is None and not cfg.get("write_aim", True))
    if tg.get("quick") and (off or not tg.get("read")):   # a quick target is never clicked: its cursor is only parked
        raise _FineAimFirst("the aim write is off" if off else "the quick launch has no aim read")
    if off:
        return _click_launch(job, h, tg)
    if not tg.get("read"):
        if soft:
            job.log("aim write: the game's aim was not read: the mouse click launches")
            return _click_launch(job, h, tg)
        job.launched = None
        job.fail("launch", "--write-aim needs the game's aim read before the launch: not launched")
    try:
        return _write_aim_launch(job, h, tg, plan_aim, plan_deg)
    except aimwrite.Unconfirmed as e:
        if not soft:
            job.launched = None
            job.fail("launch", f"not launched: {e}")
        why = aimwrite.put_back(h) if e.asked else None
        if why:
            job.launched = None
            job.fail("launch", f"not launched: the aim write was not used ({e}) and {why}")
        job.result["aim_write_skipped"] = str(e)
        if getattr(job, "aim_write_ready", False) or tg.get("quick"):   # the cursor's aim was read only near the plan
            # (or not at all: a quick launch's parked cursor): _run reads it again before any click
            raise _FineAimFirst(str(e))
        job.log(f"aim write: not used ({e}): the mouse click launches")
        return _click_launch(job, h, tg)


def _write_aim_launch(job, h, tg, plan_aim, plan_deg):
    """The plan's exact aim written into the game and launched with the Shoot key (helper/aimwrite.py). The cursor's own
    aim, read and checked, is within the aim tolerance of it; tg["read"] becomes the aim written."""
    try:
        try:
            aim = aimwrite.aim_of(plan_aim)
        except aimwrite.AimWriteError as e:   # an aim the game clamps: the click launches it as before
            raise aimwrite.Unconfirmed(f"aim write: {e}", asked=False)
        lock = _lock_of(job)
        if lock is None:
            job.result["phase_lock"] = {"skipped": _lock_skip(job)}
            job.log(f"phase lock skipped: {_lock_skip(job)}")
        else:
            job.log(f"phase lock: the launch waits for the world clock's phase {job.lock_phase:.5f}, from "
                    f"{getattr(job, 'lock_phase_from', 'the plan')}")
        r = aimwrite.launch(h, [aimread.bits_of(v) for v in aim], tg["read"]["cursor"], lock=lock)
    except aimwrite.Unconfirmed:
        raise
    except Exception as e:
        # AimStop and the guard's refusals came before any key; anything else (the key was pressed, a lost answer) may
        # have launched, so the evidence is kept unless the game says it is still aiming
        if aimwrite.before_the_key(e) or not aimwrite.maybe_launched(h, wait=2.0):
            job.launched = None
            aimwrite.put_back(h)   # best effort: the agent wrote it back already, or tries at the next launch and its exit
        job.fail("launch", f"aim write: {e}")
    bits = [aimread.bits_of(v) for v in aim]
    res = job.result["aim_write"] = {"plan_deg": plan_deg, "aim": list(aim), "bits": bits,
                                     "cursor_deg": tg["read"]["angle_deg"], "cursor_bits": tg["read"]["bits"]}
    for ln in r.get("log") or []:
        job.log(f"aim write: agent: {ln}")
    res.update({k: r.get(k) for k in ("shoot_keys", "key", "control_type", "control_type_key_down", "aim_before_up",
                                      "state_after", "aim_after", "control_type_after", "control_type_end", "restored",
                                      "down_unix_ms", "up_unix_ms", "launched", "rng_at_launch", "rng_game_time_bits",
                                      "rng_torn", "rng_why")})
    pb = r.get("physics_time_bits")   # TimeMgr._physicsTime at the launch (the engine's f32 launch clock)
    if isinstance(pb, int) and not isinstance(pb, bool):
        res["physics_time"] = struct.unpack("<f", struct.pack("<i", pb))[0]
    if "lock_hit" in r or r.get("lock_why"):
        job.result["phase_lock"] = _phase_lock_result(job, r)
    wb = r.get("world_progress_bits")   # WorldTimeMgr._timeProgress at the launch (the town's tick phase: world_phase)
    if isinstance(wb, int) and not isinstance(wb, bool):
        res["world_progress"] = struct.unpack("<f", struct.pack("<i", wb))[0]
        res["world_torn"] = bool(r.get("world_torn"))
    if r.get("world_why"):
        res["world_why"] = r.get("world_why")
    # the launch watched frame by frame (BxpAgent.cs AwLaunchWatch): the world clock at the end of the launch's own frame
    for k in ("launch_frames", "clock_before_up_bits", "launch_frames_slow", "launch_frames_why"):
        if r.get(k) is not None:
            res[k] = r.get(k)
    if _job_dt(job) and r.get("launch_frames") is not None:
        lp = res["launch_phase"] = launch_phase(r.get("launch_frames"), r.get("clock_before_up_bits"), _job_dt(job),
                                                res.get("world_progress"))
        if lp.get("phase") is None:
            job.log(f"clock phase: the launch's frame is not confirmed ({lp.get('why')}): the forecast runs from the "
                    "read at the launch, as before")
        else:
            late = lp.get("read_frames_late")
            job.log(f"clock phase: {lp['phase']:.6f} ({lp['how']})"
                    + (f"; the read at the launch was {late:+d} frames from it" if late else ""))
    phase_lock_landed(job)   # the phase the launch got against the plan's (job.json "phase_lock")
    if not r.get("restored") or r.get("control_type_end") != 0:
        job.log(f"AIM WRITE NOT PUT BACK: LastControlType reads {r.get('control_type_end')}; moving the mouse makes the "
                "game write it, and the agent tries again when it exits")
    if not r.get("launched"):
        if r.get("state_after") == 4 and not aimwrite.maybe_launched(h, wait=2.0):   # still aiming: not launched
            job.launched = None
        job.fail("launch", f"the Shoot key did not launch (CurState {r.get('state_after')})")
    if job.result.get("aim_read"):   # the launch is this aim (the reference harvests take it from here); the cursor's is in
        job.result["aim_read"].update(aim=list(aim), bits=bits, angle_deg=aimread.angle(aim),   # aim_write
                                      error_deg=aimread.angle(aim) - plan_deg)
    tg["cursor_read"], tg["read"] = tg["read"], {**tg["read"], "aim": aim, "bits": bits, "angle_deg": aimread.angle(aim)}
    sh = h.desktop_steps([["wait", 1400], ["shot", "launched"]])
    return {"shots": sh.get("shots"), "times": {"click_here": r.get("up_unix_ms")}}


def _aim_match(job, tg, plan_deg, recorded):
    """After the harvest: the aim read before the click against the one the game recorded (LastHarvestAim) and, with a
    memory trace, the first worker's launch aim: all the same float32 bits. "" when no aim was read."""
    rd = tg.get("read")
    if not rd:
        return ""
    rec = [aimread.bits_of(v) for v in recorded]
    tr = (job.result.get("mem_trace") or {}).get("launch_aim")
    trb = [aimread.bits_of(v) for v in tr] if tr else None
    m = {"plan_deg": plan_deg, "read_deg": rd["angle_deg"], "read_aim": list(rd["aim"]), "read_bits": rd["bits"],
         "recorded_deg": aimread.angle(recorded), "recorded_aim": list(recorded), "recorded_bits": rec,
         "trace_deg": aimread.angle(tr) if tr else None, "trace_aim": list(tr) if tr else None, "trace_bits": trb,
         "recorded_equal": rec == rd["bits"], "trace_equal": None if trb is None else trb == rd["bits"]}
    job.result["aim_match"] = m
    ok = m["recorded_equal"] and m["trace_equal"] is not False
    txt = (f"aim read before the click {rd['angle_deg']:.6f}, recorded {m['recorded_deg']:.6f}"
           + (f", first worker in the trace {m['trace_deg']:.6f}" if tr else ", no trace")
           + (": the same float bits" if ok else ": NOT THE SAME FLOAT BITS"))
    if not ok:
        job.log(f"AIM MISMATCH: {txt} (read {rd['bits']}, recorded {rec}, trace {trb})")
    return txt


def _summary(game, job, h, o, fast, t_launch, on_click=None):
    """Step 8: wait for the summary after the launch, keep its frame, close it and any notices on it. Returns the
    screen after (png, state, details). on_click: called once, right after the summary's Cool click (close_notices)."""
    cf = getattr(job, "clock_follow", None)
    try:
        return _summary_wait(game, job, h, o, fast, t_launch, on_click, cf, o["park"])
    finally:
        if cf is not None:
            cf.stop()


def _summary_wait(game, job, h, o, fast, t_launch, on_click, cf, park):
    """_summary's wait and close. With the game's clock followed (cf), the agent looks in CLOCK_TICK slices and the
    clock is read between them; a game not in front (a tray menu for a moment, job 20261205-150142) is waited out."""
    first = png = None
    st, det = "unknown", {}
    while time.monotonic() - t_launch < o["summary_timeout"]:
        if fast:  # the agent looks for the Cool button on the game PC (5 looks a second); this PC checks the frame
            left = o["summary_timeout"] - (time.monotonic() - t_launch)
            following = cf is not None and not cf.done
            try:   # following the clock: short looks (no picture on a miss) with a read of the clock between them
                res, got = h.wait_dialog(ha.DIALOG_SEARCH, max(0.2, min(CLOCK_TICK, left)) if following else max(1.0, left),
                                         park=park, png_on_miss=not following)
            except HostError as e:
                if "GameNotFront" not in str(e):
                    raise
                job.log(f"summary wait: the game is not in front ({e}): waiting for it")
                game.sleep(0.5)
                continue
            park = None   # parked once
            if got:
                png = got
                keep(job, "wait", png)
            if not res.get("found"):
                if following:
                    cf.tick(force=True)
                    continue
                break
            st, det = ha.screen_state(png) if png else ("unknown", {})
            if st != "dialog":
                game.sleep(0.5)  # matched there, not here: look again
                continue
            if getattr(job, "rec", None):
                job.rec["end_unix_ms"] = res.get("seen_unix_ms")
        else:
            t_next = time.monotonic() + 5
            while cf is not None and not cf.done and time.monotonic() < t_next:
                cf.tick()
                game.sleep(CLOCK_TICK)
            game.sleep(max(0.0, t_next - time.monotonic()))
            try:
                png, st, det, _ = shot(game, job, "wait", [["move", *o["park"], 200]])
            except HostError as e:
                if "GameNotFront" not in str(e):
                    raise
                job.log(f"summary wait: the game is not in front ({e}): waiting for it")
                continue
        if st == "dialog":
            first = png
            break
    if first is None:
        job.fail("summary", f"no summary dialog within {o['summary_timeout']} s; last frame wait.png kept")
    job.keep_screenshot(first)
    png, st, det = close_notices(game, job, png, st, det, o, "summary", after_launch=True, on_click=on_click)
    seen = job.result.get("notices", [])
    if not any(n["kind"] == "summary" for n in seen[-6:]):
        keep(job, "summary", first)
    job.ok("summary", f"summary kept ({fr(job, 'summary')}); closed {[n['kind'] for n in seen]}; screen now {st!r}")
    return png, st, det


def _keep_harvest_evidence(game, job, o, mem, fast, rec, fetch=True):
    """The memory trace (memtrace.csv) and the recording, kept after a launch whether the summary step passed or not.
    fetch False: the agent's recording is only stopped here, and copied after the save is read (_run)."""
    if mem:
        _mem_finish(game, job)
        job.mem_on = False  # kept: run()'s _after_launch_keep does not stop it again
    if fast:
        _agent_rec_finish(game, job, o, fetch)
    else:
        _record_fetch(game, job, rec)
        job.launched["rec_name"] = None  # fetched (or tried): not again at the end


NOTICE_NAMES = {"away": "While You Were Gone", "unlock": "a new character unlocked", "summary": "the harvest summary"}


def close_notices(game, job, png, st, det, o, step, after_launch=False, most=6, on_click=None):
    """Close the known notices on screen, one Cool click each, until none is left (harvest_aim.dialog_kind: While
    You Were Gone, a character unlock, the harvest summary). Each frame is kept (notice<n>-<kind>.png; the first
    summary also as summary.png). Stops the job on a dialog it does not know, or if one will not close. A summary
    recognised only by its Cool button (its title covered) counts only after a launch. Returns the screen after.
    on_click (the agent only): called once, right after the first summary's Cool click, before the look that follows
    it (_run reads the save the game writes as the summary closes)."""
    notices = job.result.setdefault("notices", [])
    stuck = 0
    for _ in range(most):
        if st != "dialog":
            return png, st, det
        kind = det.get("dialog")
        if kind == "summary" and det.get("dialog_how") == "button" and not after_launch:
            kind = None
        if kind is None:
            keep(job, "unknown-dialog", png)
            job.fail(step, "a dialog the job does not know is open (not While You Were Gone, a character unlock or "
                           "the harvest summary): close it by hand and run this again; frame unknown-dialog.png kept",
                     plain="A message the helper does not know was open in the game, so it stopped without clicking it. "
                           "Close it in the game" + ("." if after_launch else ", then try again."))
        n = len(notices) + 1
        keep(job, f"notice{n}-{kind}", png)
        if kind == "summary" and "summary" not in getattr(job, "frame_files", {}):
            keep(job, "summary", png)
            job.keep_screenshot(png)
        notices.append({"kind": kind, "frame": fr(job, f"notice{n}-{kind}"), "how": det.get("dialog_how")})
        job.log(f"closing {NOTICE_NAMES.get(kind, kind)} (Cool at {det['dialog_click']})")
        before = png
        # after the launch the frame before is wait_dialog's PNG: the look after stays PNG so _same_dialog compares
        # like with like
        fmt = "png" if after_launch else "jpg"
        fast = getattr(game.host, "agent", False)
        t_click = time.monotonic()
        if on_click is not None and fast and kind == "summary":
            # the click alone, then on_click, then the look (by then the dialog has had its time to close)
            game.host.desktop_steps([["click", *det["dialog_click"], 0], ["move", *pause.game_park(), 0]])
            on_click()
            on_click = None
            png, st, det, _ = shot(game, job, f"after-notice{n}", [["wait", max(0, CLOSE_FIRST_MS - int(
                (time.monotonic() - t_click) * 1000))]], fmt)
        else:
            png, st, det, _ = shot(game, job, f"after-notice{n}", [["click", *det["dialog_click"],
                                                                    CLOSE_FIRST_MS if fast else CLOSE_WAIT_MS],
                                                                   ["move", *pause.game_park(), PARK_MS]], fmt)
        # the agent: looked at again until the town (or harvest mode) shows; anything else (a dialog still showing, the
        # next notice, a frame mid-fade) is judged CLOSE_WAIT_MS after the click, as with the fixed wait
        while fast and st not in CLOSED_STATES and (time.monotonic() - t_click) * 1000 < CLOSE_WAIT_MS:
            png, st, det, _ = shot(game, job, f"after-notice{n}", [["wait", CLOSE_POLL_MS]], fmt)
        stuck = stuck + 1 if st == "dialog" and _same_dialog(before, png) else 0
        if stuck >= 2:  # the same notice, unchanged, after two clicks (two unlocks in a row differ in name/face)
            job.fail(step, f"{NOTICE_NAMES.get(kind, kind)} did not close after two clicks on its Cool button; frame "
                           f"{fr(job, f'after-notice{n}')} kept",
                     plain=f"A {'harvest summary' if kind == 'summary' else 'message'} in the game did not close when "
                           "the helper clicked its Cool button twice. Close it in the game"
                           + ("." if after_launch else ", then try again."))
    if st == "dialog":
        job.fail(step, f"still a dialog after closing {most} notices; frame kept",
                 plain=f"The game kept showing messages after the helper closed {most} of them. Close them in the game"
                       + ("." if after_launch else ", then try again."))
    return png, st, det


def _keep_saves(job, before, after):
    """The exact saves of this harvest into the job's folder (local, git-ignored): the save the launch started from and
    the first one the game wrote after it, for the reference harvests (tools/trace_check.py collect --before/--after)."""
    for name, data in (("save-before.yankai", before), ("save-after.yankai", after)):
        if data:
            with open(os.path.join(job.dir, name), "wb") as f:
                f.write(data)
    job.result["saves"] = ["save-before.yankai", "save-after.yankai"]


def _same_dialog(a, b):
    """The dialog area of two frames is the same picture (mean grey difference under 2 levels)."""
    x0, y0, x1, y1 = ha.DIALOG_SEARCH
    ga = ha.ui_grey(a)[y0:y1, x0:x1]
    gb = ha.ui_grey(b)[y0:y1, x0:x1]
    return float(abs(ga - gb).mean()) < 2.0


def _menu_text():
    from .jobs import MENU_NO_RESPONSE
    return MENU_NO_RESPONSE


def _keys_loop(game, job, calib, bounds, x_want, o):
    """Move the launcher with short key presses until the preview's launcher x is within the tolerance."""
    tol = o["x_tol_tiles"] * ha.TILE
    rate = None  # world units per ms of key hold, learnt from each press
    x = None
    last_hold = 0
    for i in range(o["key_max_steps"] + 1):
        up = ha.cursor_target(calib, x if x is not None else x_want, 90.0, bounds)["px"]
        steps = [["focus"]] if i == 0 else []
        png, st, det, _ = shot(game, job, f"keys{i}", steps + [["move", *up, 500]])
        d = ha.detect(png, calib)
        if not d.get("ok"):
            job.fail("move the launcher", f"no preview line to read the launcher from: {d.get('reason')}")
        x_new = d["x_world"]
        if x is not None and rate is not None and last_hold:
            moved = abs(x_new - x)
            rate = 0.5 * rate + 0.5 * max(moved / last_hold, 1e-4)
        elif x is not None and last_hold:
            rate = max(abs(x_new - x) / last_hold, 1e-4)
        x = x_new
        err = x_want - x
        if abs(err) <= tol:
            job.ok("move the launcher", f"x {x:.3f} (plan {x_want:.3f}, {err / ha.TILE:+.3f} tile) after {i} presses")
            return
        if i == o["key_max_steps"]:
            break
        key = o["keys"]["right"] if err > 0 else o["keys"]["left"]
        last_hold = int(min(400, max(15, abs(err) / rate if rate else 60)))
        game.host.desktop_steps([["key", key, last_hold], ["wait", 300]])
        job.log(f"keys: x {x:.3f}, want {x_want:.3f}: {key} held {last_hold} ms")
    job.fail("move the launcher", f"x {x:.3f} still {abs(x_want - x) / ha.TILE:.2f} tile from {x_want:.3f} after "
                                  f"{o['key_max_steps']} presses")


FORECAST_KEYS = ("gold", "stone", "wheat", "wood", "completed")


GAME_CLOCK_AHEAD = 4 * 86400  # SecondsSince2040 read as local time from 2040-01-01 runs 4 days ahead of the wall
                               # clock (tools/layout_now.py); differences are exact


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


IDLE_STEPS = 125         # BuildingMgr.OnSaveLoaded: at most 125 AddWorldSeconds(max(1, gap // 125)) steps
IDLE_CAP = 86400        # the gap is capped at one day
IDLE_LONG = 7500        # from this gap, with an Idle Management building, the load runs its own idle-harvest pass
IDLE_MANAGEMENT = 31    # BuildingType.kIdleManagement (the Worker's Guild)
SCAFFOLD = 1            # BuildingInst.CurState kScaffold


def has_guild(root):
    """Whether the save (its decoded root) holds a built Worker's Guild: BuildingMgr.OnSaveLoaded's idleScale is then
    above 0 (a scaffold does not count)."""
    b = (root or {}).get("Buildings")
    b = b.get("$array", []) if isinstance(b, dict) else (b or [])
    return any(isinstance(x, dict) and x.get("Type") == IDLE_MANAGEMENT and x.get("CurState") != SCAFFOLD for x in b)


def idle_credit(gap, guild=False):
    """The world seconds a load credits for `gap` real seconds since the save (Player.log "Earning <gap> seconds"):
    BuildingMgr.OnSaveLoaded adds at most 125 steps of max(1, gap // 125) s, so 244 s earn 125 s and 300 s earn 250 s.
    Each step is WorldTimeMgr.AddWorldSeconds(step, isIdle=True): WorldTime and resource tiles get all of it, other
    buildings get step x (100 - Idle Management bonus) / 100, nothing without Idle Management. From 7500 s with an
    Idle Management building (`guild`) the load runs its idle-harvest pass instead, which adds the whole gap to
    WorldTime (engine-rs towntick.rs idle_harvest_pass; 7 Dec 12:56: Earning 43997 seconds, credited 43997)."""
    gap = int(min(max(0, gap), IDLE_CAP))
    if gap <= 0:
        return 0
    if guild and gap >= IDLE_LONG:
        return gap
    step = max(1, gap // IDLE_STEPS)
    return min(gap, step * IDLE_STEPS)


def forecast_secs(root_before, root_after, wall_secs, reload_at=None, earning=None):
    """(town seconds from the save before to the launch, the offline seconds among them, how they were found).
    Town seconds: LastHarvestWorldTime of the save after minus WorldTime of the save before (the game's own clock,
    exact, as tools/replay.py does), else the wall clock from reading the save to the click (which misses any time the
    save had already lagged the town). Offline: when the job had the game reload a save, the reload passes the time
    since the game's own last save (SecondsSince2040 of the save before) as idle time: tiles regrow, harvesters stand
    still (notes/harvest-model.md). From the game's own Player.log line "Earning <gap> seconds" when the job read it
    (`earning`, exact); else an estimate from two PCs' clocks (3 Dec 15:34: 13 s where the town's ticks say ~10).
    Kept within the town seconds."""
    w0, w1 = _num(root_before.get("WorldTime")), _num(root_after.get("LastHarvestWorldTime"))
    if w0 is not None and w1 is not None and 0 <= w1 - w0 <= 86400:
        secs, how = w1 - w0, "game clock (LastHarvestWorldTime after - WorldTime before)"
    else:
        secs, how = max(0.0, float(wall_secs)), "wall clock from reading the save to the launch"
    offline = 0.0
    s2040 = _num(root_before.get("SecondsSince2040"))
    guild = has_guild(root_before)
    if earning is not None:
        offline = min(float(idle_credit(earning, guild)), secs)
        how += (f"; {offline:.0f} s of it offline (the game's Player.log: Earning {earning} seconds, credited as "
                f"BuildingMgr.OnSaveLoaded does)")
    elif reload_at is not None and s2040 is not None:
        gap = (reload_at - datetime.datetime(2040, 1, 1)).total_seconds() + GAME_CLOCK_AHEAD - s2040
        if -120 <= gap <= 86400:
            offline = min(float(idle_credit(gap, guild)), secs)
            how += (f"; {offline:.0f} s of it offline (the reload: {max(0.0, gap):.0f} s since the save's own timestamp, "
                    f"credited as BuildingMgr.OnSaveLoaded does)")
    return secs, offline, how


_DECODE_LOCK = threading.Lock()


def decode_to_json(src, out):
    """tools/decode_save.py SRC --out OUT: in a subprocess from source; in the frozen helper (.exe) in this process,
    since there sys.executable is the helper itself, not Python."""
    if not getattr(sys, "frozen", False):
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "decode_save.py"), src, "--out", out],
                       check=True, capture_output=True, timeout=120)
        return
    import contextlib
    import io
    import decode_save
    with _DECODE_LOCK, contextlib.redirect_stdout(io.StringIO()):
        old = sys.argv
        sys.argv = ["decode_save.py", src, "--out", out]
        try:
            decode_save.main()
        finally:
            sys.argv = old


def _preview(job, data, name):
    """The engine's aim preview (engine.Preview) in the town of save bytes, kept under the job's folder NAME/."""
    d = os.path.join(job.dir, name)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "meta1.yankai")
    with open(p, "wb") as f:
        f.write(data)
    return engine.Preview(p)


def _refuse_red_launch(job, data, target, types, x_world, angle_deg, writes):
    """Step 1b: fail before any write when the game would draw the plan's aim preview red and disable the launch
    (bxp preview, the first hit a face looking straight down right at the launcher), in the town the harvest will launch
    in: the save as it is, with the plan's moves applied when step 2 writes them (target). In mode
    "save" (writes) a town the engine cannot build is refused too: the check cannot vouch for the launch, and only
    the aim step after the write would see it otherwise. In mode "keys" nothing is written: the aim step's own read
    still guards that case."""
    town = data
    if target:
        try:
            town, _ = save_layout.build(data, target, types)
        except save_layout.SaveError as e:
            job.fail("aim preview", f"the plan's layout cannot be built for the red-preview check ({e}); nothing written")
    try:
        t0 = time.monotonic()
        with _preview(job, town, "save-red") as predict:
            red = bool(predict(x_world, angle_deg).get("red"))
    except Exception as e:
        if writes:
            job.fail("aim preview", f"the engine could not check the plan's aim preview before writing the launch "
                                    f"({type(e).__name__}: {e}); nothing written")
        job.log(f"NOTE: no red-preview check before the aim ({type(e).__name__}: {e}); nothing is written (keys)")
        return
    if red:
        job.fail("aim preview", f"the game would draw this launch's aim preview red and disable it (x "
                                f"{x_world:.4f}, {angle_deg:.3f} degrees: the first hit is a face looking straight down "
                                "right at the launcher, BallPreview.SetAimDirWorker); refused before writing anything")
    job.log(f"aim preview: the plan's launch draws white in the town {'after the moves' if target else 'of the save'} "
            f"({time.monotonic() - t0:.1f} s)")
    return town


# Step 1c: a worker out of the town (below the launcher, past a wall line) within this many seconds of its own launch is
# lost at the launch. A launch the job would write (a plan's) is refused when at least half the crew is (the 8 Dec
# "Fruitless Endeavor": all of them, 0.14 s); the launch the save already holds (the town as it is, the auto-harvest's
# own last launch) only when every worker is: firing it still gathers what the others bring, and the game chose it once
LOST_AT_LAUNCH_SECS = 1.0
SITE_FRAME_DT = 0.00390625   # the website's search flies 256 frames a second (fixed frame time "site")


def lost_at_launch(paths):
    """[(char, seconds after its own launch)] of the workers of a `bxp paths --json` flight that left the town within
    LOST_AT_LAUNCH_SECS of their own launch (end "returned": below the launcher or past the bounds; the last point's time
    against the first's)."""
    out = []
    for w in paths:
        pts = w.get("points") or []
        if w.get("end") == "returned" and len(pts) >= 2:
            dt = float(pts[-1][2]) - float(pts[0][2])
            if dt < LOST_AT_LAUNCH_SECS:
                out.append((w.get("char"), dt))
    return out


def _refuse_lost_crew(job, town, x_world, aim, order, frame_dt, writes, in_save=False):
    """Step 1c: fly the plan's exact launch with the whole crew in this helper's engine (`bxp paths`, the game's own
    run: f32, scripted aim, the plan's frame time) in the town of step 1b (the save, with the plan's moves when step 2
    writes them) and fail before any write when at least half the crew is out of the town within LOST_AT_LAUNCH_SECS of
    its launch (in_save, the launch the save already holds: when all of it is). A plan's engine and this helper's can differ (an older build, the website's): on 8 Dec a plan from a
    search without the board's bottom side walls sent every worker into BotWall_Left's face and out of the town, 0
    gathered. When the engine cannot fly it, a write is refused (the check cannot vouch for the launch); in mode "keys"
    it is said and the job goes on."""
    if town is None:
        return
    try:
        t0 = time.monotonic()
        d = os.path.join(job.dir, "save-crew")
        os.makedirs(d, exist_ok=True)
        src, js = os.path.join(d, "meta1.yankai"), os.path.join(d, "save.json")
        with open(src, "wb") as f:
            f.write(town)
        decode_to_json(src, js)
        args = ["paths", "--save", js, "--launch-x", repr(float(x_world)), "--launch-aim",
                f"{float(aim[0])!r},{float(aim[1])!r}", "--aim", "scripted", "--frame-dt", repr(float(frame_dt or SITE_FRAME_DT)),
                "--json"]
        if order:
            args += ["--order", ",".join(order)]
        r = engine.run(args, timeout=120)
        view = json.loads(r.stdout)
        paths_ = view.get("paths") or []
    except Exception as e:
        if writes:
            job.fail("crew check", f"the engine could not fly the plan's launch before writing it ({type(e).__name__}: "
                                   f"{e}); nothing written")
        job.log(f"NOTE: no crew check before the aim ({type(e).__name__}: {e}); nothing is written (keys)")
        return
    lost = lost_at_launch(paths_)
    if paths_ and (len(lost) == len(paths_) if in_save else 2 * len(lost) >= len(paths_)):
        who = ", ".join(f"{c} {t:.2f} s" for c, t in lost[:4]) + (" ..." if len(lost) > 4 else "")
        job.fail("crew check", f"this launch (x {x_world:.4f}, {math.degrees(math.atan2(aim[1], aim[0])):.3f} degrees) "
                               f"loses {len(lost)} of {len(paths_)} workers out of the town within "
                               f"{LOST_AT_LAUNCH_SECS:g} s of their launch in this helper's engine ({who})"
                               + ("; it is the launch the save holds (the last harvest's): make a plan with a new "
                                  "launch" if in_save else ": the plan came from an engine that differs from this one. "
                                  "Refused before writing anything; make the plan again"))
    job.ok("crew check", f"the plan's launch keeps {len(paths_) - len(lost)} of {len(paths_)} workers in the town past "
                         f"{LOST_AT_LAUNCH_SECS:g} s ({time.monotonic() - t0:.1f} s)")


def _preview_predictor(job, data):
    """(predict, cards): predict(x_world, angle_deg) -> the game's aim preview for that launch (bxp preview) in the town
    of the save the game loaded, for the bent-preview check; cards: the cells that show a hover card under the cursor,
    for the cursor target. (None, None) with a NOTE when the town cannot be built: the check falls back to the first
    straight segment on screen. The engine process ends with the job (run)."""
    try:
        t0 = time.monotonic()
        predict = job.preview = _preview(job, data, "save-aim")
        job.log(f"preview model: the engine's town of the save the game loaded ({time.monotonic() - t0:.1f} s)")
        return predict, predict.cells
    except Exception as e:
        job.log(f"NOTE: no engine town for the bent-preview check ({type(e).__name__}: {e}); checking the first "
                "straight segment only")
        return None, None


def _no_dots_near(d):
    """A bent-preview read that found no dot at all near the plan's predicted preview."""
    why = d.get("reason") or ""
    return (d.get("method") == "bent" and not d.get("ok") and not d.get("plan_red") and not d.get("few")
            and (why.startswith("no preview dots") or (why.startswith("only ") and "preview dots within" in why)))


def _too_few_dots(d):
    """Whether a bent-preview read failed for want of preview dots (worth one more look from another cursor pixel):
    no read for no or too few dots near the predicted preview, a fit looser than BENT_SIGMA_MAX, or dots that do not follow
    the line (stray blobs read in place of hidden dots). Never a clear read of another launch."""
    if d.get("method") != "bent":
        return False
    if not d.get("ok"):
        return (d.get("reason") or "").startswith(("only ", "no preview dots"))
    return d.get("angle_sigma", 0.0) > ha.BENT_SIGMA_MAX or d.get("rms_tiles", 0.0) > ha.BENT_RMS_MAX


# seconds the two-clock estimate of a reload's offline time can be off (3 Dec 15:34: 13 where the Farms' ticks gave 11)
OFFLINE_ESTIMATE_ERR = 3


def offline_range(secs, offline, known, guild=False):
    """None when the offline seconds are known (the game's own Earning line, or no reload); else [lo, hi] around the
    two-clock estimate, kept within the town seconds: bxp forecast then draws each run's split from it, and a harvester
    or regrowth that hangs on it is no longer called exact (3 Dec 08:55: Lumberyard #29 fired at +20.9 s in the game,
    a few town seconds after the forecast's estimate let it). A long gap is credited in steps of gap // 125 s
    (idle_credit), so the range is at least one step; with a Worker's Guild a gap from IDLE_LONG is credited whole."""
    if known:
        return None
    long_ = guild and offline >= IDLE_LONG
    err = OFFLINE_ESTIMATE_ERR if long_ else max(OFFLINE_ESTIMATE_ERR, int(offline) // 125 + 1)
    return [max(0, int(offline) - err), min(int(secs), int(offline) + err)]


def _forecast(job, data, launch, order, secs, offline=0.0, timing="", off_range=None, data_after=None, off_known=False):
    """The engine's forecast (`bxp forecast`, engine-rs/cli/src/forecast.rs) for this harvest from the save before: the
    town ticked `secs` town seconds to the launch (the first `offline` of them offline), the launch the game recorded,
    the worker order, and the town ticking on through the harvest on the world clock (harvester takes and regrowth,
    towntick.rs). Each resource: the median [10-90 %] of 64 seeded runs, split into the harvesters' takes and
    regrowth (exact unless a tick falls at the clock's end) and the workers' takes (the path), with why each range is
    a range. Never stops the job."""
    try:
        d = os.path.join(job.dir, "save-before")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "meta1.yankai"), "wb") as f:
            f.write(data)
        decode_to_json(os.path.join(d, "meta1.yankai"), os.path.join(d, "save.json"))
        after = None
        if data_after is not None:   # the save after: its harvesters' timers give the offline split exactly
            try:
                da = os.path.join(job.dir, "save-after")
                os.makedirs(da, exist_ok=True)
                with open(os.path.join(da, "meta1.yankai"), "wb") as f:
                    f.write(data_after)
                decode_to_json(os.path.join(da, "meta1.yankai"), os.path.join(da, "save.json"))
                after = os.path.join(da, "save.json")
            except Exception as e:  # optional: the forecast goes on with the estimated split
                job.log(f"forecast: the save after was not decoded ({type(e).__name__}: {e}); offline split estimated")
        frames = forecast_frames(job)
        # the helper's aim written into the game at a fixed frame time: ONE exact run (memory ballxpit-one-search), not a
        # spread of 64; a hand-aimed or unfixed harvest keeps the 64 runs and their 10-90 % range
        one = bool(frames) and bool(job.result.get("aim_write"))
        req = {"save": os.path.join(d, "save.json"), "launch": [launch[0], list(launch[1])],
               "order": list(order) or None, "secs": float(max(0.0, secs)), "offline": float(offline),
               "offline_range": off_range, "save_after": after, "offline_known": off_known, "runs": 1 if one else 64,
               "seed": 1, **_frame_opts(job)}
        req.update(frames)
        t0 = physics_time_at_launch(job)
        if t0 is not None and frames:   # the game's own _physicsTime: its f32 launch gaps, exact at any rate
            req["physics_t0"] = t0
        ph = world_phase(job, frames.get("frame_dt")) if frames else None
        if ph is not None:   # the world clock read at the launch: the town's ticks fall where the game's do
            req["phase"] = ph
        # the generator's state at the launch is kept (aim_write.rng_at_launch) but not used here: the town's own draws
        # (animations, ~11 a second) fall between the rolls, so it cannot make the gold exact (notes/gold-exact.md)
        res = engine.forecast(req, d)
        keys = res["keys"]
        fc = {k: {q: v["total"][q] for q in ("median", "p10", "p90", "mean")} for k, v in keys.items()}
        job.result["forecast"] = {"from_save_secs_before_launch": round(secs, 1), "offline_secs": round(offline, 1),
                                  "offline_range": res.get("offline_range"), "offline_from": res.get("offline_from"),
                                  "offline_used": res.get("offline"),
                                  "timing": timing, "engine": "rust", "runs": req["runs"], "one_run": one,
                                  "physics_t0": req.get("physics_t0"), "phase": req.get("phase"), **fc,
                                  "split": {k: {p: v[p] for p in ("harvesters", "workers", "regrown", "exact", "why")
                                                if p in v} for k, v in keys.items()},
                                  "harvesters": res.get("harvesters")}
        return ", ".join(_fmt_split(k, keys[k]) for k in FORECAST_KEYS if k in keys)
    except Exception as e:  # a forecast is a report, never a reason to stop
        err = getattr(e, "stderr", None)
        err = (err.decode(errors="replace") if isinstance(err, bytes) else err or "").strip()[-300:]
        job.log(f"forecast not made: {type(e).__name__}: {e}" + (f" ({err})" if err else ""))
        return None


HARVEST_GAME_SECS = 25   # game seconds of a usual harvest's flight (helper/steps.py "harvest": 25 s at real time)
FLIGHT_TAIL_SECS = 1.0   # game seconds after the clock ends before the summary shows


def harvest_ratio(job):
    """Game seconds per real second while the workers run at the job's fixed frame time: dt x the frames the PC draws a
    second (the rate it held through recent harvests, else its measured rate, else the monitor's or the frame rate's own).
    None without a fixed frame time (the harvest runs at real time)."""
    c = getattr(job, "fixed_choice", None)
    if not c or not c.get("dt"):
        return None
    return max(0.05, float(c["dt"]) * _frames_per_sec(job))


def _frames_per_sec(job):
    """The frames the PC draws a second in a harvest: the rate it held through recent harvests, else its measured rate,
    else the monitor's refresh rate (registry), else the job's choice's, else the game's own target (60)."""
    c = getattr(job, "fixed_choice", None) or {}
    from . import framerate
    fps = None
    try:
        fps = (framerate.held() or {}).get("fps") or (framerate.load() or {}).get("fps")
    except Exception:
        fps = None
    if not fps:   # nothing measured (a new .exe, 4 Dec 18:16): the monitor's refresh rate the game runs at (registry)
        try:
            fps = framerate.fps_from_settings(frame_settings(None, job, wait=False))[0]
        except Exception:
            fps = None
    if not fps:
        fps = c.get("refresh_hz")
    if not fps:   # nothing known: the game's own target without a refresh rate (60), never the Fast harvest's 25
        fps = framerate.NO_REFRESH_FPS
    return float(fps)


def _harvest_eta(game, job):
    """The harvest step's countdown in real seconds at the fixed frame time. Before the launch: the real seconds the
    step took in this mode on this PC (helper/steptimes.py), else a usual flight (HARVEST_GAME_SECS) over harvest_ratio.
    After it: the harvest clock the game holds (BaseMgr.RemainingHarvestSecs, a read-only memory probe) over the game
    seconds per real second flights ran at here in this mode (steptimes.flight_ratio), else harvest_ratio; the clock's
    read is kept (job.harvest_clock) so the flight's real ratio is measured for the next job. Never stops the job."""
    try:
        from . import steptimes
        mode = getattr(job, "mode", None)
        store = steptimes.load()
        measured = (((store.get(mode) or {}).get("steps") or {}).get("harvest") if mode else None)
        ratio = harvest_ratio(job)
        if ratio is None:
            return
        game_left = HARVEST_GAME_SECS
        src = "usual"
        if game is not None:
            from . import memtrace
            pr = memtrace.probe(game.host)
            rem = pr.get("remaining_secs")
            if not _clock_ok(rem):
                job.log(f"harvest countdown: the game's harvest clock not read ({pr.get('town') or rem!r}): the step-time "
                        "estimate stays")
                return
            game_left = float(rem)
            job.harvest_clock = (time.time(), game_left)
            expected = ratio
            ratio = steptimes.flight_ratio(mode, store) or ratio
            src = "clock"
            cf = job.clock_follow = ClockFollow(game, job, game_left, ratio, expected=expected)
            ratio = cf.ratio                     # in the band the flight's pace may run at (ClockFollow.band)
            left = cf.capped((game_left + FLIGHT_TAIL_SECS) / ratio)
        elif measured:
            left = steptimes.step_secs(mode, store)["harvest"]
            src = "measured"
        else:
            left = (game_left + FLIGHT_TAIL_SECS) / ratio
        job.expect("harvest", left)
        job.result.setdefault("harvest_eta", []).append({"game_s": round(game_left, 2), "ratio": round(ratio, 3),
                                                         "real_s": round(left, 1), "from": src})
    except Exception as e:   # the countdown is for the player; the harvest goes on
        job.log(f"harvest countdown: not updated ({type(e).__name__}: {e})")


def _clock_ok(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


CLOCK_TICK = 0.5        # real seconds between reads of the game's harvest clock in the flight (ClockFollow)
PACE_SPAN = 1.0         # real seconds of reads before the clock's own pace converts it (before: the frame time x rate)
PACE_BAND = (0.25, 1.5)  # the pace a flight may run at, as shares of the expected pace (dt x the frames the PC draws)
FLIGHT_CAP_X = 2.0      # the countdown never says more than this x the flight's estimate at the launch


class ClockFollow:
    """The panel's countdown through the flight, from the game's own harvest clock (5 Dec 15:1x: the game's Harvest Clock
    read 17.86 while the panel, run on from one read at the launch at a stored pace, was at its last second).

    Each tick reads BaseMgr.RemainingHarvestSecs (game seconds, read-only: memtrace.clock) and turns it into real
    seconds with the pace the game runs at: game seconds per real second. In the Fast harvest each frame is 1/25 game
    second (Time.captureDeltaTime) and the PC draws ~172-240 of them a real second, so the clock runs ~7-10x faster than
    a wall clock: 17.86 game s is ~2 real s. The pace is the clock's own fall over the real time between reads once
    they span PACE_SPAN (what the game really did, whatever the frame rate under load); before that the frame time the
    game ran its last frame at (TimeMgr._gameDeltaTime) x the PC's measured frame rate; else the ratio the launch's read
    used. The clock's pace is taken over the last PACE_SPAN to 2 x PACE_SPAN real seconds of reads, so a game that slows
    down mid-flight (many balls) shows in a second or two. A read that fails stops the follow and leaves the countdown on
    that estimate (logged once).

    Job 20261205-172339 (240 Hz, 1/172 s frames, 41.1 game s at the launch, 57 real s of flight, an average pace of 0.74
    against an expected 1.39): the panel read 1:30, 30 s, 1:20, 6 minutes. A window's pace swings with the load and a
    clock that stands still for a moment turned into the 0.05 floor (17 game s / 0.05 = 6 minutes). So every pace is
    kept in a band around the expected one (PACE_BAND), the window's pace is averaged with the pace since the launch,
    and the countdown never says more than FLIGHT_CAP_X x the flight's estimate at the launch."""

    def __init__(self, game, job, rem0, ratio, clock=time.time, tick=CLOCK_TICK, expected=None):
        self.game, self.job, self.clock, self.tick_s = game, job, clock, tick
        exp = expected or harvest_ratio(job) or ratio
        self.band = (PACE_BAND[0] * exp, PACE_BAND[1] * exp)
        self.ratio = self.banded(ratio)
        plan = next((e.get("secs") for e in (getattr(job, "plan", None) or ()) if e.get("id") == "harvest"), None)
        est = (float(rem0) + FLIGHT_TAIL_SECS) / self.ratio
        self.cap = FLIGHT_CAP_X * max(est, plan or 0.0)
        self.hist = [(clock(), float(rem0))]   # (real time, game seconds left) of each read
        self.first = self.hist[0]
        self.last_read = self.hist[0][0]
        self.reads, self.pace, self.src, self.done = 1, None, "launch read", False
        job.clock_live = True
        job.result["harvest_clock"] = {"reads": 1, "first": round(float(rem0), 2)}

    def banded(self, pace):
        """The pace kept in the band a flight may run at."""
        return min(self.band[1], max(self.band[0], float(pace)))

    def capped(self, left):
        """Real seconds left, never more than the cap."""
        return min(left, self.cap)

    def stop(self, why=None):
        if self.done:
            return
        self.done = True
        self.job.clock_live = False
        r = self.job.result.setdefault("harvest_clock", {})
        r.update(reads=self.reads, pace=None if self.pace is None else round(self.pace, 3), pace_from=self.src)
        if why:
            r["stopped"] = why
            self.job.log(f"harvest countdown: {why}; the estimate runs on from the last read")

    def tick(self, force=False):
        """One read when CLOCK_TICK has passed since the last (or force): the countdown set from it. Never raises."""
        if self.done:
            return None
        t = self.clock()
        if not force and t - self.last_read < self.tick_s:
            return None
        self.last_read = t
        try:
            from . import memtrace
            t0 = self.clock()
            c = memtrace.clock(self.game.host)
            t = (t0 + self.clock()) / 2   # the read's moment: half way through the call
        except Exception as e:
            self.stop(f"clock read failed ({type(e).__name__}: {e})")
            return None
        rem = c.get("remaining_secs")
        if not _clock_ok(rem):
            self.stop(f"clock not readable ({c.get('town') or rem!r})")
            return None
        rem = float(rem)
        self.reads += 1
        base = next(((ta, ra) for ta, ra in self.hist if PACE_SPAN <= t - ta <= 2 * PACE_SPAN), None)
        self.hist = self.hist[-8:] + [(t, rem)]
        if base and rem > 0:
            # the window's pace (what the game does now) with the pace since the first read (steadier): a clock that
            # stands still for a moment is a slow pace, never minutes
            t0, r0 = self.first
            window = (base[1] - rem) / (t - base[0])
            since = (r0 - rem) / (t - t0)
            self.pace, self.src = self.banded((window + since) / 2), "clock pace"
        elif self.pace is None:
            gdt = c.get("game_dt")
            if _clock_ok(gdt) and gdt > 0:
                self.ratio, self.src = self.banded(float(gdt) * _frames_per_sec(self.job)), "frame time x frame rate"
        pace = self.pace or self.ratio
        left = self.capped((rem + FLIGHT_TAIL_SECS) / pace)
        self.job.expect("harvest", left)
        self.job.result["harvest_clock"].update(reads=self.reads, last=round(rem, 2), real_left=round(left, 2),
                                                pace=round(pace, 3), pace_from=self.src)
        if rem <= 0:
            self.stop()   # the clock is done: the tail counts down evenly
        return left


def physics_time_at_launch(job):
    """The game's TimeMgr._physicsTime (f32, game seconds since it started) read at the launch (the agent's aim write, as
    the game turns to kBounceWorkers), or None (a mouse-click launch, an older agent). The engine sums the launch gaps from it in f32 as the game does."""
    v = (job.result.get("aim_write") or {}).get("physics_time")
    if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 and math.isfinite(v):
        return float(v)
    return None


# Frames of the world clock between the forecast's phase and the agent's read at the launch: 0. The read made the moment
# CurState turns to kBounceWorkers lands in the launch's own frame after the world clock moved in it (the game moves the
# world clock, then the balls, then takes the launch), so it is the progress before the next frame, where the replay's
# first ball moves. Pinned by n-20261205-2216 (the first memory trace with this read): it read 0.013309; its 14
# regrowths all fall on a tick for phases 0.012-0.017 (one frame wide) and on none at 0.0075 (one frame less); bxp
# forecast at the read gives wheat/wood/stone 631/1,129/1,627, the tiles' own takes. Seen frame by frame live on 8 Dec
# (launch_phase below, five launches): the read is the world clock of the frame the harvest clock takes its first step in.
WORLD_READ_FRAMES = 0
LOCK_LEAD_FRAMES = 1     # the key goes up this many frames before the plan's phase: the game reads the release in the
#                          next frame's input, launches there, and that frame's Update adds one dt before the read
#                          (8 Dec, live, five launches: each launch frame's clock was the release's read + one frame)


def _job_dt(job):
    """The fixed frame time this harvest runs at (helper/fixeddt.py), or None."""
    return (job.result.get("fixed_dt") or {}).get("dt") or (getattr(job, "fixed_choice", None) or {}).get("dt")


def _lock_of(job):
    """(clock target, dt) for the phase-locked launch under a fixed frame time, else None (no wait): the agent releases
    the Shoot key when WorldTimeMgr._timeProgress reads the target, LOCK_LEAD_FRAMES frames before the plan's
    tick_phase, so the launch's own frame (one Update later) leaves the clock at the plan's phase."""
    ph, dt = getattr(job, "lock_phase", None), _job_dt(job)
    if ph is None or not dt or not (0.0 <= ph < 1.0):
        return None
    t = (float(ph) - LOCK_LEAD_FRAMES * float(dt)) % 1.0
    return t, float(dt)


def _phase_lock_result(job, r):
    """job.json "phase_lock": the plan's phase, the clock when the key went up, the phase the launch got (world_phase
    from the read after it: None until then), the wait, and how many frames off the plan it landed."""
    def f32(b):
        return struct.unpack("<f", struct.pack("<i", b))[0] if isinstance(b, int) and not isinstance(b, bool) else None
    lk = _lock_of(job)
    out = {"plan_phase": getattr(job, "lock_phase", None), "target": lk[0] if lk else None,
           "dt": lk[1] if lk else None, "hit": r.get("lock_hit"), "wait_ms": r.get("lock_wait_ms"), "reads": r.get("lock_reads"),
           "at_release": f32(r.get("lock_progress_bits")), "why": r.get("lock_why")}
    return out


def phase_lock_landed(job):
    """After the launch's world_progress is read: the phase the launch got and its distance from the plan's, in frames
    (into job.result["phase_lock"]). 0 frames: the town's ticks fall as the plan's score had them. "got_from": the
    agent's frame-by-frame watch (launch_phase's "how") or the read at the launch."""
    pl = job.result.get("phase_lock")
    if not pl or not pl.get("dt"):
        return
    got = world_phase(job, pl["dt"])
    pl["got"] = got
    lp = (job.result.get("aim_write") or {}).get("launch_phase") or {}
    if got is not None:
        pl["got_from"] = lp["how"] if lp.get("phase") == got else "the read at the launch"
    if got is not None and pl.get("plan_phase") is not None:
        d = (got - pl["plan_phase"] + 0.5) % 1.0 - 0.5
        pl["frames_off"] = round(d / pl["dt"], 2)


def _f32(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def _bits_f32(b):
    return struct.unpack("<f", struct.pack("<i", b))[0]


LAUNCH_FRAMES_MAX = 60   # a read this many frames after the launch is not counted back (2.4 game s at 25 Hz)


def launch_phase(frames, full_bits, dt, read=None):
    """The world clock's phase the forecast runs from: its value in the launch's own frame, from the agent's
    frame-by-frame watch of the launch (BxpAgent.cs AwLaunchWatch). frames: [[_gameTime, WorldTimeMgr._timeProgress,
    RemainingHarvestSecs (all f32 bits), CurState, reads], ...], each a frame's last read before the world clock moved
    again, in order; full_bits: the harvest clock before the Shoot key went up; dt: the fixed frame time.

    A frame here runs from one step of the world clock to the next: the world clock is the first of these the game
    moves in a frame, then _gameTime, then the physics passes (the balls, _physicsTime), then it takes the launch, then
    the launch coroutine's step counts the harvest clock down, then the frame waits. The harvest clock stands at its
    full value until the launch's frame and loses one frame time in that frame and in every frame after (every memory
    trace). So the first frame that ends with less than full is the launch's, its world clock is the phase, and a frame
    that ends with full - (k + 1) dt is k frames after it.

    Live, 8 Dec (Fast harvests, the game's counter at its first standstill), five launches, each forecast from the
    launch frame's world clock the game's counter (wheat, wood, stone; one wheat off at 12:02, 23 at 12:37) and
    hundreds off a frame either side. They also gave the order above: frames keyed on _physicsTime held the next frame's world clock (11:55);
    keyed on _gameTime they held their own (12:02, 12:12: 0.85139 / clock 42, then 0.89139 / 41.96, forecast 1,889 /
    1,278 / 2,855 = the game) until one read fell between the world clock's step and _gameTime's (12:32: the frame
    before the launch's read the launch's 0.91447); so the agent keys them on the world clock itself.

    Why not the read after the launch, as before: under a fixed frame time the game runs a frame every ~6 ms, and that
    read came after a sleep, up to 4 frames late (the 22 harvests of 7-8 Dec: every exact one had it in the launch's
    frame, every miss of hundreds 2 to 4 frames later).

    The launch's frame is taken as read when the watch has it (it does unless the agent's thread lost the processor);
    else the world clock of the first frame seen after it is counted back k frames in f32 (a subtraction does not always
    undo the game's own additions to the last float step: near enough for the tick's frame, not the game's own bits).
    Every neighbour the watch has must agree, and at least one must be there: the frame just before (one frame time of
    _gameTime earlier, the harvest clock still full: its world clock one frame time less; or, when the watch's last
    read of the launch's own frame came before the harvest clock's step (the agent's reads at the launch or a lost
    time slice ran to the frame's end), the launch's own) and the frame after. A frame
    that is not the one just before is not used. Returns {"phase", "frames_after", "how", "dt", "full",
    "read_frames_late"} or {"phase": None, "why"}. read: the read made the moment the launch was seen
    (aim_write.world_progress), only to say how many frames from the phase it was (0 unless the agent stalled)."""
    def no(why):
        return {"phase": None, "why": why}
    isint = lambda v: isinstance(v, int) and not isinstance(v, bool)   # noqa: E731
    if not dt or not isint(full_bits) or not isinstance(frames, list):
        return no("no frame reads, harvest clock or frame time")
    d, full = _f32(dt), _bits_f32(full_bits)
    if not (math.isfinite(full) and full > 0 and d > 0):
        return no(f"the harvest clock before the launch reads {full!r}")
    rows = [(_bits_f32(f[0]), _bits_f32(f[1]), _bits_f32(f[2]), f[3]) for f in frames
            if isinstance(f, list) and len(f) >= 4 and all(isint(v) for v in f[:4])]
    near = lambda a, b: abs((a - b + 0.5) % 1.0 - 0.5)   # noqa: E731  (distance of two phases, around the wrap)

    def back(row):
        """(the launch frame's world clock from a frame's end k frames after it, k), or (None, why)."""
        _, wp, rem, _ = row
        if not (math.isfinite(wp) and 0.0 <= wp < 1.0 and math.isfinite(rem)):
            return None, f"a read of {wp!r} / {rem!r}"
        n = (full - rem) / d - 1.0
        k = round(n)
        if k < 0 or k > LAUNCH_FRAMES_MAX or abs(n - k) > 0.1:
            return None, (f"the harvest clock reads {rem!r} after {full!r}: not a whole number of frames of {d!r} "
                          "(a clock that something else changed)")
        p = wp
        for _ in range(k):
            p = _f32(p - d)
            if p < 0:
                p = _f32(p + 1.0)
        return (p if p < 1.0 else 0.0), k   # a hair under 0 plus 1 rounds to 1.0 in f32: the tick's own frame
    # the first frame after the launch: the clock has started (and the game has left kAimWorkers)
    i = next((n for n, r in enumerate(rows) if r[3] != 4 and r[2] < full - d / 2), None)
    if i is None:
        return no("no frame after the launch among the reads")
    p, k = back(rows[i])
    if p is None:
        return no(k)
    how = "the launch's own frame, as read" if k == 0 else f"counted back {k} frames by the harvest clock"
    agreed = False
    if i > 0:   # the frame just before, when the watch has it: its last read still aiming, the clock full
        gt0, wp0, rem0, _ = rows[i - 1]
        if abs((rows[i][0] - gt0) - d) < d / 4 and abs(rem0 - full) < d / 4:
            if k > 1:   # a full clock one frame before one that has lost three frame times or more
                return no(f"the harvest clock reads {rows[i][2]!r} one frame after {rem0!r}: more than two frame times")
            ok0 = math.isfinite(wp0) and 0.0 <= wp0 < 1.0
            if k == 1:   # that frame was the launch's, last read before the clock's step: its world clock is the phase
                if not ok0 or near(wp0, p) > d / 4:
                    return no(f"the frame before is not the launch's ({wp0!r}, the phase counted back {p!r})")
            else:
                w = _f32(wp0 + d) if ok0 else None
                if w is None or near(w - 1.0 if w >= 1.0 else w, p) > d / 4:
                    return no(f"the frame before the launch's does not lead to it ({wp0!r}, then {p!r})")
            agreed = True
    if i + 1 < len(rows):   # the next frame must say the same
        p2, k2 = back(rows[i + 1])
        if p2 is None or near(p2, p) > d / 4:
            return no(f"two frames' reads disagree ({p!r} and {p2!r})" if p2 is not None else k2)
        agreed = True
    if not agreed:
        return no("only one frame was read around the launch: nothing to check it against")
    out = {"phase": p, "frames_after": k, "dt": d, "full": full, "how": how}
    if isinstance(read, float) and math.isfinite(read):
        out["read_frames_late"] = round(((read - p + 0.5) % 1.0 - 0.5) / d)
    return out


def world_phase(job, dt):
    """The world clock's phase the forecast runs from (bxp forecast "phase"): WorldTimeMgr._timeProgress in the
    launch's own frame, from the agent's frame-by-frame watch (aim_write.launch_phase, launch_phase above) when it
    confirmed the frame; else the read at the launch as it is (aim_write.world_progress, WORLD_READ_FRAMES 0, pinned
    by n-20261205-2216; up to 4 frames late under a fixed frame time with an agent that slept while waiting for the
    launch), in f32, wrapped into [0, 1). None without a read, a torn read (a frame passed between it and
    _physicsTime's) or a frame time."""
    aw = job.result.get("aim_write") or {}
    lp = aw.get("launch_phase") or {}
    if dt and isinstance(lp.get("phase"), float) and 0.0 <= lp["phase"] < 1.0 and abs((lp.get("dt") or 0) - dt) < 1e-7:
        return lp["phase"]
    v = aw.get("world_progress")
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or aw.get("world_torn") or not dt:
        return None
    f = lambda x: struct.unpack("<f", struct.pack("<f", x))[0]   # noqa: E731
    p = f(v)
    for _ in range(WORLD_READ_FRAMES):
        p = f(p - f(dt))
    if p < 0:   # a tick in the frames taken off; a garbage read (huge, negative) must not loop: one modulo
        p = f(p % 1.0)
    return p if 0.0 <= p < 1.0 else None


def forecast_frames(job):
    """The forecast's frame options: under a fixed frame time the job's dt exactly (fixeddt.engine_frames: no jitter,
    no missed vsyncs; the runs then differ only in the Gold Mine rolls and the clock's phase), else {} (the measured
    frame rate above)."""
    fx = (job.result.get("fixed_dt") or {}).get("dt") or (getattr(job, "fixed_choice", None) or {}).get("dt")
    if not fx:
        return {}
    from . import fixeddt
    return fixeddt.engine_frames(fx)


def _frame_opts(job):
    """The forecast's frame times: this harvest's own (its trace), else the PC's stored ones."""
    from . import framerate
    fr = job.result.get("frame_rate") or framerate.load() or {}
    return {"fps": fr.get("fps"), "frame_double": fr.get("double"), "frame_triple": fr.get("triple"),
            "frame_jitter": fr.get("jitter")}


def _fmt_range(q):
    lo, md, hi = round(q["p10"]), round(q["median"]), round(q["p90"])
    return f"{md}" if lo == hi else f"{md} [{lo}-{hi}]"


def _fmt_split(k, v):
    """'wheat 81 (harvesters 31, workers 50)': the total and, where the town's harvesters took or tiles regrew, its
    parts; 'exact' when every run gave the same total."""
    txt = f"{k} {_fmt_range(v['total'])}" + (" exact" if v.get("exact") else "")
    h, g = v.get("harvesters"), v.get("regrown")
    parts = []
    if h and h["p90"] > 0:
        parts += [f"harvesters {_fmt_range(h)}", f"workers {_fmt_range(v['workers'])}"]
    if g and g["p90"] > 0:
        parts.append(f"{_fmt_range(g)} regrew during the harvest")
    return txt + (f" ({', '.join(parts)})" if parts else "")


def fixed_dt_choose(game, job, o, plan, measure_now=True):
    """The job's fixed frame time (helper/fixeddt.choose: --fixed-dt SECS, else the plan's frame_dt, else the rate
    the PC holds, measured now when the game runs, else the stored measurement or the monitor's refresh), kept in
    job.fixed_choice and job.result["fixed_dt_choice"]. The website's rate (the request's, else the one it last sent) is
    used as it is. Asked for (--fixed-dt) and nothing known or allowed: the job stops (not launched). On by default
    only (fixeddt.DEFAULT): the harvest goes on at the game's own frame times and the job says so."""
    from . import fixeddt, framerate
    soft = o["fixed_dt"] == fixeddt.DEFAULT
    # never on a player's own PC: a measurement is a memory trace (the stored rate or the settings tell it there)
    measure_now = measure_now and not (getattr(game, "host_is_player", False) or getattr(game.host, "player", False))
    cfg = getattr(game, "cfg", None) or {}

    def refuse(why):
        if not soft:
            job.fail("fixed frame time", why)
        _fixed_dt_skip(job, why)

    # not optional (4 Dec): without it the harvest is not exact. Config "fixed_frame" (the website's old switch) no longer
    # turns it off; a request's fixed_frame False (the CLI, the selftests) still does
    why = fixeddt.allowed(game.host)
    if why:  # refused here, before any look or step, not after the aim
        return refuse(why)
    plan_dt = (plan or {}).get("frame_dt")
    stored = framerate.load()
    fast = o.get("fast") if o.get("fast") is not None else bool(cfg.get("fast_harvest", False))
    # the default is the monitor's refresh rate (the registry settings): waited for unless something else decides
    settings = frame_settings(game, job, wait=not (fast or plan_dt or o.get("fps") is not None
                                                   or o["fixed_dt"] not in (None, "auto", fixeddt.DEFAULT)))
    try:
        # the website no longer sends a rate (4 Dec 17:1x: the helper picks it): config "site_fps" is not used
        c = fixeddt.choose(game.host, o["fixed_dt"], plan_dt, measure_now=measure_now, site_fps=o.get("fps"),
                           stored=stored, settings=settings, fast=fast)
    except fixeddt.FixedDtError as e:
        return refuse(str(e))
    if c is None:
        return refuse("the frame rate this PC holds is not known (not measured, none stored, no refresh rate in the "
                      "settings): set it on the website, or give --fixed-dt SECS")
    notes = []
    if plan_dt and c["source"] in ("override", "site", "fast") and c["count"] != fixeddt.count_for(plan_dt):
        notes.append(f"{c['dt']!r} s differs from the {plan_dt!r} s the plan was scored at")
    if c["source"] in ("site", "plan", "override"):
        k = fixeddt.knife_edge(c["hz"])
        if k:
            notes.append(k)
    try:
        own = fixeddt.own_rate(stored, settings)
    except Exception:  # only a comparison
        own = None
    if c["source"] in ("site", "plan", "override"):
        m = fixeddt.mismatch(c["hz"], own)
        if m:
            notes.append(m)
        # more frames a game second than the PC shows: it takes longer (an unknown PC: as if it showed 60)
        if soft and own and c["hz"] > fixeddt.MAX_SLOWER * own:
            return refuse(f"{c['hz']:g} fps is more than {fixeddt.MAX_SLOWER:g} times the {own:g} fps of this PC")
        if c["hz"] > (own or 60) * (1 + fixeddt.SNAP_TOL):
            o["summary_timeout"] = o["summary_timeout"] * min(fixeddt.MAX_SLOWER, c["hz"] / (own or 60))
    c["own_hz"], c["mismatch"] = own, "; ".join(notes) or None
    for n in notes:
        job.log(f"fixed frame time: NOTE: {n}")
    job.fixed_choice = c
    job.result["fixed_dt_choice"] = c
    job.result.pop("fixed_dt_skipped", None)  # an earlier try (the game closed) had none
    job.ok("frame time chosen", f"{c['dt']!r} s ({c['hz']:g} Hz, count {c['count']}): {c['source']}, {c['why']}"
                                + (f"; NOTE: {'; '.join(notes)}" if notes else ""))
    return c


def prefetch_frame_settings(game, job):
    """The game's frame settings (framerate.read_settings: a PowerShell run on the game PC, ~0.6 s, beside the job agent,
    not through it) read in the background from the job's start, so the frame time chosen just before the launch does
    not wait for them (frame_settings)."""
    if getattr(job, "frame_settings", None) is not None:
        return
    from . import framerate
    box = {}

    def go():
        try:
            box["s"] = framerate.read_settings(game.host)
        except Exception:   # read_settings answers None itself; anything else: as unreadable
            box["s"] = None
    t = threading.Thread(target=go, name="frame-settings", daemon=True)
    job.frame_settings = (t, box)
    t.start()


def frame_settings(game, job, wait=True):
    """The prefetched frame settings (prefetch_frame_settings), else read now; None when they cannot be read, or (wait
    False) are not read yet."""
    from . import framerate
    fs = getattr(job, "frame_settings", None)
    if fs is None:
        return framerate.read_settings(game.host) if wait else None
    t, box = fs
    if wait:
        t.join(40)
    return box.get("s")


def _fixed_dt_skip(job, why):
    """The harvest goes on without the fixed frame time (nothing was written), and the job says so."""
    job.fixed_choice = None
    job.result.pop("fixed_dt_choice", None)
    job.result["fixed_dt_skipped"] = why
    job.log(f"fixed frame time: not set ({why}); the harvest runs at the game's own frame times")


def _fixed_dt_probe(game, job):
    """Before a default-on set: the game's own code and value read (nothing written). Code that cannot be confirmed (a
    game update), a game speed other than normal: the harvest goes on without it. A value that is not 0 (a helper that
    was killed left it, or another program set it): not launched, as the harvest would not be the game's own either."""
    from . import fixeddt
    try:
        g = fixeddt.get(game.host)
    except Exception as e:
        _fixed_dt_skip(job, str(e))
        job.ok("fixed frame time", f"not set ({e}); the harvest runs at the game's own frame times")
        return
    if g.get("count") != 0:
        job.fail("fixed frame time", f"not launched: captureDeltaTime is not 0 in the game (count {g.get('count')}): "
                                     "something else set it. Restart BALL x PIT and try again")


def _fixed_dt_early(game, job, o, plan, fast):
    """With the Fast harvest (the website's setting, a request's "fast"; approved 4 Dec 15:5x): the 1/25 s frame time set
    just before the Harvest button's click instead of just before the launch, so harvest mode's ~3 s opening (a camera
    move and the workers walking into line, all in game time) runs ~8x faster. Nothing the search models changes: the
    game places the launcher at LastHarvestX at once and spawns each worker there, the harvest clock is set from
    bonuses and counts down only from the launch, and the town's clock is read from the game for the forecast
    (notes/fixed-dt.md). Only when the frame time chosen is the Fast harvest's (not --fixed-dt SECS), through the job
    agent, for a launch (not a dry run); anything else (and any refusal) leaves it to step 7 as before. Restored as
    every set is: after the summary, and in the job's finally on any stop."""
    from . import fixeddt
    if not (fast and o.get("fixed_dt") and not o["dry_run"]):
        return
    cfg = getattr(game, "cfg", None) or {}
    want = o.get("fast") if o.get("fast") is not None else bool(cfg.get("fast_harvest", False))
    if not want or o["fixed_dt"] not in ("auto", fixeddt.DEFAULT):
        return
    if getattr(job, "fixed_choice", None) is None:
        fixed_dt_choose(game, job, o, plan, measure_now=False)
        job.fixed_dt_tried = True   # chosen (or refused, said) once: step 7 does not choose again
    c = getattr(job, "fixed_choice", None)
    if not c or c.get("source") != "fast":
        return
    if o["fixed_dt"] == fixeddt.DEFAULT:
        _fixed_dt_probe(game, job)
        if getattr(job, "fixed_choice", None) is None:   # the probe could not confirm the code: not set at all
            return
    _fixed_dt_set(game, job, o, fast)
    job.result["fixed_dt"]["early"] = True
    job.log("fixed frame time: on before the Harvest button (Fast harvest), so harvest mode opens ~8x faster")


def _fixed_dt_set(game, job, o, fast):
    """Set Time.captureDeltaTime in the game (helper/fixeddt.py) just before the launch click, to the job's chosen
    frame time. The value must read 0 first; any refusal stops the job before the click (run()'s finally stops the
    trace and the recording)."""
    from . import fixeddt
    if not fast:
        job.fail("fixed frame time", "--fixed-dt needs the job agent")
    c = job.fixed_choice
    job.fixed_dt_on = True  # from the request on: a set that went through but whose answer was lost is put back too
    try:
        r = fixeddt.engage(game.host, c["count"], o["summary_timeout"] + 120)
    except Exception as e:
        job.fail("fixed frame time", f"not set, not launched: {e}")
    for ln in r.get("log") or []:
        job.log(f"fixed frame time: agent: {ln}")
    job.result["fixed_dt"] = {"asked": o["fixed_dt"], "count": r.get("set_count"), "rate": fixeddt.RATE,
                              "dt": c["dt"], "hz": c["hz"], "source": c["source"], "before": fixeddt.state(r),
                              "after_set": fixeddt.state(r, "after_"), "set_rva": r.get("set_rva"),
                              "hold_secs": r.get("hold_secs")}
    job.ok("fixed frame time", f"Time.captureDeltaTime set to {c['dt']!r} s ({c['hz']:g} Hz, count "
                               f"{r.get('set_count')} at {fixeddt.RATE}/s; read 0 before, read back "
                               f"{r.get('after_count')}); restored after the summary")


def _fixed_dt_restore(game, job):
    """Write the game's own value back (count 0) and read it back. Never raises: a failure is logged loudly (the agent
    still restores it on its hold timer and when it exits)."""
    from . import fixeddt
    try:
        r = fixeddt.restore(game.host)
        for ln in r.get("log") or []:
            job.log(f"fixed frame time: agent: {ln}")
        job.fixed_dt_on = False
        res = job.result.setdefault("fixed_dt", {})
        res["restored"] = bool(r.get("restored"))
        res["after_restore"] = fixeddt.state(r, "after_")
        job.log(f"fixed frame time restored: read back count {r.get('after_count')}"
                + ("" if r.get("restored") else f" ({r.get('note')})"))
    except Exception as e:
        job.result.setdefault("fixed_dt", {})["restored"] = False
        with job.lock:  # a failed step that does not stop the job: the harvest itself went on (once: run()'s retry)
            if not any(s["name"] == "fixed frame time restored" for s in job.steps):
                job.steps.append({"name": "fixed frame time restored", "ok": False, "at": None, "secs": None,
                                  "detail": f"{type(e).__name__}: {e}"})
        job.log(f"FIXED FRAME TIME NOT RESTORED by the job ({type(e).__name__}: {e}); the agent restores it when it "
                "exits or on its hold timer")


def _mem_start(game, job, o):
    """Start the read-only memory trace (helper/memtrace.py) just before the launch click. Never stops the job."""
    on = o.get("mem_trace")
    if on is None:
        on = os.environ.get("BXP_MEM_TRACE") == "1"
    if not on:
        return False
    from . import memtrace
    try:
        info = memtrace.start(game.host, o["summary_timeout"] + 30)
        job.log(f"memory trace started ({info['buildings']} buildings, read-only)")
        return True
    except Exception as e:
        job.log(f"memory trace not started: {e}")
        return False


def _mem_finish(game, job):
    """Stop the memory trace and keep it with the job (memtrace.csv) and as a summary in the job's result."""
    from . import memtrace
    job.mem_on = False
    try:
        info, text = memtrace.stop(game.host)
        with open(os.path.join(job.dir, "memtrace.csv"), "w") as f:
            f.write(text)
        parsed = memtrace.parse(text)
        sm = memtrace.summary(parsed)
        job.result["mem_trace"] = dict(info, **sm, file="memtrace.csv")
        if job.result.get("fixed_dt"):  # every frame's dt should be the one fixed value
            from . import fixeddt
            hist = fixeddt.dt_histogram(memtrace.frame_dts(parsed))
            job.result["fixed_dt"]["trace_dt_histogram"] = [[d, n] for d, n in hist]
            job.log("frame times in the trace (fixed frame time): " + ", ".join(f"{d!r} s x {n}" for d, n in hist))
            _held_rate(job, parsed)
        from . import framerate
        try:  # a fixed frame time's trace is that dt, not this PC's frame rate: never stored as one
            fr = None if job.result.get("fixed_dt") else framerate.record(memtrace.frame_dts(parsed),
                                                                            f"harvest job {job.id}")
        except Exception as e:
            fr = None
            job.log(f"frame rate not recorded: {e}")
        if fr:
            job.result["frame_rate"] = fr
            job.log(f"frame rate from the game's memory: {fr['fps']} fps, spread {fr['jitter']:.3%}, "
                    f"{fr['long_frames']} frames of 1/60 s or longer")
        wedged = "".join(f", worker char {w['char']} wedged {w['t']:.2f}-{w['t_end']:.2f} s ({w['bounces']} bounces, speed "
                         f"{w['speed']:g})" for w in sm["wedges"])
        job.log(f"memory trace kept: memtrace.csv ({sm['frames']} frames, {sm['worker_bounces']} worker bounces in "
                f"{sm['bounce_lines']} bounce lines{wedged}"
                + ("; B LINES LOST: " + f"{sm['bounce_extra_share']:.0%} of the bounces beyond one per line" if sm["bounce_lines_lost"] else "")
                + f", {sm['building_hits']} building hits, {info.get('torn')} torn samples"
                + (f"; error: {info['error']}" if info.get("error") else "") + ")")
    except Exception as e:
        job.log(f"memory trace not kept: {e}")


def _held_rate(job, parsed):
    """The frame rate the game held through this flight (framerate.held_of): into the result and the log, and kept for
    the next harvests' fixed frame time (framerate.record_held, source "held"). With the frame time at that rate, the
    flight's game time equals its real time (ratio 1). Never stops the job."""
    from . import framerate
    try:
        dt = (job.result.get("fixed_dt") or {}).get("dt")
        m = framerate.held_of(parsed, dt)
        if m is None:
            job.log("held frame rate: no flight long enough in the trace to measure it")
            return
        job.result["fixed_dt"]["held"] = m
        job.log(f"held frame rate: the game held {m['fps']:g} fps through the flight ({m['game_s']:.1f} s of game time "
                f"in {m['real_s']:.1f} s real, {m['ratio']:.3f} game s a real s, at {1 / dt:g} fps fixed)")
        if m["fps"] >= fixeddt.HELD_MIN_FPS and getattr(job, "id", None):
            framerate.record_held(m, f"harvest job {job.id}")
    except Exception as e:   # a report
        job.log(f"held frame rate not measured: {type(e).__name__}: {e}")


def _agent_rec_start(game, job, o):
    """Start the agent's recorder (ffmpeg on the game PC, game monitor only); it runs until the summary shows."""
    name = "harvest-" + job.id
    from . import recording
    here = game.host.mode == "local" or getattr(game.host, "player", False)   # the agent runs on this PC
    own = recording.own_ffmpeg() if here else None
    # on this PC straight into the helper's recordings folder (no copy), when it is under the profile the agent writes in
    out = None
    if here:
        d = recording.rec_dir()
        if os.path.abspath(d).lower().startswith(os.path.expanduser("~").lower() + os.sep):
            os.makedirs(d, exist_ok=True)
            out = os.path.join(d, name + ".mp4")
    # the helper's own ffmpeg: the GPU's H.264 encoder first, Windows' software one when that will not start
    tries = [(own, recording.MF_HARDWARE), (own, recording.MF_SOFTWARE)] if own else [(None, None)]
    for i, (ff, venc) in enumerate(tries):
        try:
            info = game.host.rec_start(name, o["summary_timeout"] + 90, ffmpeg=ff, venc=venc,
                                       wait_start_ms=1500 if own else 0, out=out)
            job.rec = dict(info, name=name)
            job.log(f"recording {name} on the game PC" + (f" (area {info.get('rect')}, {venc.split()[1]}"
                                                          f"{' hardware' if 'hw_encoding' in venc else ''})" if venc else ""))
            return
        except Exception as e:  # a recording is nice to have; never a reason not to harvest
            job.log(f"recording not started{' with the GPU encoder' if i + 1 < len(tries) else ''}: {e}")


def _agent_rec_finish(game, job, o, fetch=True):
    """Stop the recorder, copy the video here (recordings/NAME.mp4, the game PC's copy removed), and in the background
    cut it to 1 s before the launch .. 1 s after the summary showed (recordings/NAME-trimmed.mp4; helper/recording.py),
    then copy it to Downloads when asked. The job waits for that before it ends. fetch False: only stopped (the copy
    comes with a later call)."""
    rec = getattr(job, "rec", None)
    if not rec or rec.get("fetched"):
        return
    h = game.host
    try:
        if not rec.get("stopped"):
            st = h.rec_stop()
            rec["stopped"] = True
            rec.update({k: st.get(k) for k in ("start_unix_ms", "stop_unix_ms", "size")})
        if not fetch:
            return
        rec["fetched"] = True
        from . import recording
        rec_dir = recording.rec_dir()   # the .exe: beside it, not in its bundle
        os.makedirs(rec_dir, exist_ok=True)
        local = os.path.join(rec_dir, rec["name"] + ".mp4")
        if os.path.abspath(rec["path"]) == os.path.abspath(local) and os.path.isfile(local):
            n = os.path.getsize(local)   # recorded on this PC straight into the folder
        else:
            n = h.fetch(rec["path"], local)
            try:
                h.remove(rec["path"])
            except Exception:
                pass
        job.result["recording"] = paths.rel(local, recording.rec_base())
        job.log(f"recording copied: {job.result['recording']} ({n / 1e6:.1f} MB)")
    except Exception as e:
        job.log(f"recording not copied: {e}")
        return
    if not o["trim"]:
        return

    def cut():
        from . import recording
        try:
            w = recording.window_from_times(rec.get("start_unix_ms"), rec.get("launch_unix_ms"), rec.get("end_unix_ms"))
            how = "the job's launch and summary times"
            if w is None:
                w, how = recording.window_from_freeze(local), "ffmpeg freezedetect"
            if w is None:
                job.log("recording not trimmed: no launch/end times and freezedetect found none")
                return
            dst = local[:-4] + "-trimmed.mp4"
            recording.trim(local, dst, *w)
            job.result["recording_trimmed"] = paths.rel(dst, recording.rec_base())
            job.result["recording_window"] = {"from_s": round(w[0], 2), "to_s": round(w[1], 2), "how": how}
            job.log(f"recording trimmed to {w[0]:.1f}-{w[1]:.1f} s ({how}): {job.result['recording_trimmed']}")
            if o["downloads"]:
                out = recording.to_downloads(dst)
                job.result["downloads"] = out
                job.log("to-downloads: " + (out or "script not found"))
            if o.get("player_record"):   # a player's PC keeps the cut only, and the last KEEP harvests' videos
                try:
                    os.remove(local)
                    job.result.pop("recording", None)
                except OSError:
                    pass
        except Exception as e:
            job.log(f"recording not trimmed: {e}")
        if o.get("player_record"):
            gone = recording.prune(rec_dir)
            if gone:
                job.log(f"older recordings removed (the last {recording.KEEP} harvests kept): {len(gone)} files")
    import threading
    job.rec_thread = threading.Thread(target=cut, daemon=True)
    job.rec_thread.start()


def _counter_follow_start(game, job):
    """Right after the launch: the agent follows the harvest's counter from the frame the clock reads 0 (memtrace
    counter_follow, read only), so _read_counter can tell the harvest's own units from what the town's harvesters send
    after it. Never stops the job: without it (no agent, an older one, a failed read) the counter is read as before."""
    job.counter_follow = False
    if not getattr(game.host, "agent", False):
        return
    try:
        from . import memtrace
        memtrace.counter_follow(game.host, "start", steady_s=COUNTER_STANDSTILL_S)
        job.counter_follow = True
    except Exception as e:
        job.log(f"harvest counter not followed from the clock's end ({type(e).__name__}: {e}): read at the summary")


def _counter_follow_stop(game, job):
    """Stop the agent's follower (best effort, never raises): at the counter's read, and when the summary step fails
    before it. Returns its last answer or None."""
    if not getattr(job, "counter_follow", False):
        return None
    job.counter_follow = False
    try:
        from . import memtrace
        return memtrace.counter_follow(game.host, "stop")
    except Exception as e:
        job.log(f"harvest counter: the follower did not stop ({type(e).__name__}: {e}); it ends with the job's agent")
        return None


def _counter_followed(game, job, t0):
    """The follower's answer once the counter stood still (COUNTER_STANDSTILL_S after the clock ran out) and, after
    that, has not moved for COUNTER_STEADY_S game seconds (what the town's harvesters sent meanwhile has landed; waited
    for at most COUNTER_LATER_S real seconds), at most COUNTER_WAIT_S real seconds from t0 in all; the follower is
    stopped on every path. None when it did not follow or gave no standstill."""
    if not getattr(job, "counter_follow", False):
        return None
    from . import memtrace
    f, settled_at = None, None
    try:
        while True:
            f = memtrace.counter_follow(game.host, "get")
            if f.get("error") or not f.get("following"):
                break
            if f.get("settled") is not None:
                settled_at = settled_at if settled_at is not None else time.monotonic()
                if (f.get("now_after_s", 0) - f.get("last_after_s", 0) >= COUNTER_STEADY_S
                        or time.monotonic() - settled_at >= COUNTER_LATER_S):
                    break
            if time.monotonic() - t0 >= COUNTER_WAIT_S:
                break
            game.sleep(COUNTER_POLL_S)
    except Exception as e:
        job.log(f"harvest counter: the follower did not answer ({type(e).__name__}: {e}): read as the summary closes")
        f = None
    last = _counter_follow_stop(game, job)
    f = last if last is not None else f
    if f is None:
        return None
    if memtrace.counter_resources(f.get("settled")) is None or memtrace.counter_resources(f.get("last")) is None:
        job.log("harvest counter: no standstill after the clock's end from the follower ("
                + (f.get("error") or ("the clock did not run out" if not f.get("ended") else
                                      f"still changing {f.get('last_after_s')} s after it")) + "): read as the summary closes")
        return None
    return f


def _read_counter(game, job):
    """The harvest's own gains as the game counts them: BaseMgr.ResourcesGathered, read from memory (read only, the
    harvest clock's probe). The game resets it at the launch, so it holds only what this harvest
    brought in (workers, the town's harvesters, regrowth taken during it), never the load's idle earnings (While You
    Were Gone) that a difference of the saves includes (job 20261205-235215: the saves gave 2,148 wheat, the harvest
    564). The forecast is compared with this (the website's Forecast against what came in). Never stops the job.

    With the agent's follower (_counter_follow_start): the counter at its first standstill of COUNTER_STANDSTILL_S game
    seconds after the clock ran out, when the workers' last units have landed. What lands after that while the summary
    is open is the town's idle harvesters' (8 Dec 05:02: the Lumberyard fired 6 s after the end, its 38 wood landed at
    +8.1 s): not in the forecast, so reported apart as job.result["harvest_gathered_later"] ("town harvesters after
    the harvest"); job.result["harvest_counter"] keeps the follower's record.

    Without it, as before: the units a worker took in the harvest's last ~1.7 s are still flying to the store when the
    summary shows and land after the Cool click (7 Dec 04:40, traced: stone 4,195 at the click, 4,197 a second later,
    the forecast's 4,197), so the counter is read again until it has not moved for COUNTER_STEADY_S (at most
    COUNTER_WAIT_S)."""
    from . import memtrace

    t_read = time.monotonic()   # the follower and the read below share COUNTER_WAIT_S
    f = _counter_followed(game, job, t_read)
    if f is not None:
        got, total = memtrace.counter_resources(f["settled"]), memtrace.counter_resources(f["last"])
        later = {k: total[k] - got[k] for k in got if total[k] > got[k]}
        job.result["harvest_gathered"] = got
        job.result["harvest_counter"] = {
            "how": "standstill", "standstill_s": COUNTER_STANDSTILL_S, "settled_after_s": round(f.get("settled_after_s") or 0.0, 2),
            "at_end": memtrace.counter_resources(f.get("at_end")), "total": total,
            "last_after_s": round(f.get("last_after_s") or 0.0, 2), "watched_s": round(f.get("now_after_s") or 0.0, 2),
            "changes": [[round(c[0], 2), *c[1:]] for c in (f.get("changes") or []) if isinstance(c, list) and c][-80:]}
        txt = (f"harvest counter (the game's own, this harvest only): {got}, at its first standstill of "
               f"{COUNTER_STANDSTILL_S:g} game s after the clock ran out (the last unit landed "
               f"{job.result['harvest_counter']['settled_after_s']:g} s after it)")
        if later:
            job.result["harvest_gathered_later"] = later
            txt += (f"; town harvesters after the harvest: {later} landed later (to "
                    f"{job.result['harvest_counter']['last_after_s']:g} s after the clock), not part of the forecast")
        job.log(txt)
        return

    def read():
        try:
            c = memtrace.clock(game.host)
        except Exception as e:
            return None, None, f"{type(e).__name__}: {e}"
        got = memtrace.counter_resources(c.get("gathered"))
        gt = c.get("game_time")
        return got, (gt if isinstance(gt, (int, float)) else None), \
            (None if got is not None else (c.get("gathered_why") or c.get("town") or "this agent does not read it"))

    got, gt, why = read()
    if got is None:
        job.log(f"harvest counter not read ({why}): the result compares with the saves")
        return
    # steady: COUNTER_STEADY_S of the game's own time without a change (an agent without the game time: real seconds)
    first, t0 = got, time.monotonic()
    since = gt if gt is not None else t0
    while time.monotonic() - t_read < COUNTER_WAIT_S:
        game.sleep(COUNTER_POLL_S)
        now, ngt, _ = read()
        if now is None:
            break   # the probe failed: keep the last good read
        clock = ngt if gt is not None and ngt is not None else time.monotonic()
        if now != got:
            got, since = now, clock
        elif clock - since >= COUNTER_STEADY_S:
            break
    job.result["harvest_gathered"] = got
    if got != first:
        job.result["harvest_gathered_at_click"] = first
        job.log(f"harvest counter (the game's own, this harvest only): {got}, after the units still flying at the Cool "
                f"click landed ({first} at the click)")
    else:
        job.log(f"harvest counter (the game's own, this harvest only): {got}")


def _replay_check(job):
    """The harvest asked to be recorded (the website's Record this harvest) has its memory trace and both saves: how
    much of it the simulator replays bounce for bounce (helper/replaycheck.py), in the background like the cut; the
    job waits for it before it ends. job.result["replay"]: {"exact", "game", "pct", "workers"} or {"error"}."""
    def go():
        from . import replaycheck
        r = replaycheck.check(job.dir, job.id, job.result)
        job.result["replay"] = r
        if r.get("error"):
            job.log(f"replay check not made: {r['error']}")
        else:
            job.log(f"replay check: the simulator replays {r['exact']} of the game's {r['game']} bounces bit for bit "
                    f"({r['pct']} %, {r['secs']} s)")
    job.check_thread = threading.Thread(target=go, daemon=True)
    job.check_thread.start()


def _rec_env(game):
    """br-rec.sh records on the configured game PC, not a hard-coded one (Codex, PR #6)."""
    env = dict(os.environ)
    env["BALLXPIT_SSH_HOST"] = game.host.ssh_host
    env["BALLXPIT_REMOTE_DIR"] = game.host.work_name
    return env


def _record_start(game, job, o):
    if not o["record"] or game.host.mode != "remote":
        return None
    name = "harvest-" + job.id
    try:
        subprocess.run([os.path.join(ROOT, "scripts", "br-rec.sh"), "start", "60", name], cwd=ROOT, check=True,
                       capture_output=True, timeout=120, env=_rec_env(game))
        job.log(f"recording {name} (60 s)")
        return name
    except Exception as e:  # a recording is nice to have; never a reason not to harvest
        job.log(f"recording not started: {e}")
        return None


def _record_fetch(game, job, name):
    if not name:
        return
    try:
        subprocess.run([os.path.join(ROOT, "scripts", "br-rec.sh"), "fetch", name], cwd=ROOT, check=True,
                       capture_output=True, timeout=1200, env=_rec_env(game))
        job.result["recording"] = f"recordings/{name}.mp4"
        job.log(f"recording fetched: recordings/{name}.mp4")
    except Exception as e:
        job.log(f"recording not fetched: {e}")


def _log_evidence(job, det, s1, tg, path, camera=None, view=None, model=None):
    """Append the exact pair to data/harvest-aim-log.jsonl: the cursor pixel of the launch click (the job clicks
    without moving it), the view it was aimed in (the standard view's ZoomDist and notches) and the camera the guard
    fitted there, the launch the game recorded, the preview read before, and the measured aim error (the recorded
    angle minus the angle the model said the pixel aims). A pair whose aim error is far above its view's goes to the
    quarantine log instead (harvest_model.log_pair), out of the model."""
    err = s1["angle"] - tg["angle_at_pixel"]
    try:
        rec = {"job": job.id, "launch": job.id, "time": time.strftime("%Y-%m-%d %H:%M"),
               "cursor": list(tg["px"]), "camera_ok": True, "camera": camera,
               # a pixel picked through the fitted zoom (FIT_AIM_ALONG: the frame was off its view) is a pair of
               # that camera, not the view's
               "view": ({"zoom_dist": view.get("aim_zoom") or view["zoom_dist"], "rows": view.get("rows"),
                         "bounds": view.get("bounds"),
                         "notches_out": (job.result.get("view") or {}).get("notches_out", view["notches_out"]),
                         "notches_in": view["notches_in"], "how": "standard view (the job's wheel)",
                         # the view the job wheeled to, when the pixel was picked through the fitted zoom
                         **({"view_zoom": view["zoom_dist"], "view_key": view.get("key")}
                            if abs((view.get("aim_zoom") or view["zoom_dist"]) - view["zoom_dist"]) > 1e-9 else {})}
                        if view else None),
               "planned_pixel_angle": tg["angle_at_pixel"], "aim_error_deg": err,
               "read": {k: det.get(k) for k in ("x_world", "angle", "angle_sigma", "n_dots")},
               "recorded": {"x_world": s1["x"], "angle": s1["angle"]},
               "source": f"harvest job {job.id}"}
        where, reason = hm.log_pair(rec, model, path)
        job.result["aim_error_deg"] = err
        if where == "quarantine":
            job.result["quarantined"] = reason
            job.log(f"PAIR QUARANTINED (data/{os.path.basename(hm.quarantine_path(path))}, not in the model): cursor "
                    f"{tg['px']} -> {s1['angle']:.4f} degrees; {reason}")
        else:
            job.log(f"exact pair logged: cursor {tg['px']} -> {s1['angle']:.4f} degrees (aim error {err:+.4f})")
    except OSError as e:
        job.log(f"exact pair not logged: {e}")


def _refit(job):
    """Refit the game-camera model on every exact pair (tools/harvest_model.refit: each launch left out in turn, a
    residual check per view) and report the expected aim error at the view this job aimed in; the write guard checks
    that view, of this town (hm.write_guard)."""
    try:
        r = hm.refit(write=True, quiet=True, view=job.result.get("view"))
        job.result["calibration"] = {k: r.get(k) for k in ("pairs", "views", "new_view_rms", "written", "refused",
                                                            "write_guard")}
        if r.get("refused"):
            job.log(f"REFIT REFUSED, the camera model is kept as it was: {r['refused']}. Check the new pair "
                    "(tools/harvest_model.py refit; --write --force to accept it)")
        v = job.result.get("view") or {}
        vd = r["views"].get(hm.zkey(v["zoom_dist"], v.get("rows"))) if v.get("zoom_dist") is not None else None
        bad = [k for k, d in r["views"].items() if d["status"] != "ok"]
        job.log(f"camera model refitted on {r['pairs']} exact pairs; standard view: "
                + (f"{vd['pairs']} pairs, fitted within {vd['fit_max']:.4f}"
                   + (f", leave-one-out RMS {vd['loo_rms']:.4f} degrees" if vd.get("loo_rms") is not None else "")
                   if vd else "no pair yet")
                + (f"; CHECK views {bad}: a pair there fits worse than {hm.RESID_MAX} degrees" if bad else ""))
    except Exception as e:  # a failed refit never undoes a harvest
        job.log(f"refit failed: {e}")


__all__ = ["DEFAULTS", "options", "validate", "run", "HostError"]
