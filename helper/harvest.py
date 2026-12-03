"""The harvest job: launch a planned harvest exactly, check it from the screen before the click, and report what came
back. It drives the game the way scripts/act.ps1 does (game-monitor pixels; screenshots of that monitor only).

Steps (each one is a job step; any failure stops the job before the launch click, nothing is retried in a loop):
  1. read the save: the plan's launch (launch_exact) and worker order; every building the plan places must be in the
     save, as the layout writer resolves it (save_layout.resolve: a stale plan is refused), and the town must match
     the plan's positions (or --apply-layout writes them too; not with --keys, which never writes the save);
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
     ladder that shows the whole pit). The aim uses the game-camera model's camera of that view. The frame's camera
     is fitted from the save's wheat fields (tools/harvest_camera.py) only as a guard: stop when the fit is refused or
     the fitted camera is not the standard view (a pan, a missed notch). The aim frame is fitted again: it must not
     have moved;
  5. worker order: the game's order must be the plan's (it is not written through the save); otherwise stop and say
     which order to set by hand (--any-order goes on);
  6. aim: in mode "keys" (the launch was not written) first move the launcher with the arrow keys in a closed loop
     until the preview's launcher x is within 0.1 tile; then put the cursor on the integer pixel near the far end of
     the plan's aim ray that the model's camera of the standard view says aims nearest the plan, and read the
     whole preview back from one screenshot as a guard: the first segment and the bounce line after the first hit
     (tools/harvest_aim.read_bent), fitted against the simulator's preview of that launch in the town the game loaded
     (harvest_sim.preview_polyline, as BallPreview draws it): launcher x within 0.1 tile, the angle within
     max(0.5, 2.5 sigma) degrees and the dots on the fitted bent line (RMS 0.04 tile), or stop. A short first leg
     does not weaken it: the bounce line turns with the aim. Without a simulator town it reads the first straight
     segment only (detect / check);
  7. (--dry-run stops here) launch: start the recording (remote mode), click without moving the cursor (the click is
     skipped if the cursor moved since the check);
  8. summary: wait for the dialog, keep the "A Bountiful Harvest" summary, close it and any unlock notices;
  9. read the save again once the game has written it: the launch it recorded against the plan, and the resources
     gathered (the save's NumResources before and after), next to the forecast from the save before (harvest_sim
     project_stock + forecast at the recorded launch, when this branch has them);
 10. log the exact pair (cursor pixel -> recorded launch, its view and the measured aim error: recorded angle minus
     the angle the pixel was to aim) in data/harvest-aim-log.jsonl and refit the camera model on every pair
     (tools/harvest_model.refit: per-view residual check and leave-one-out), reporting the expected aim error.
"""
import datetime
import math
import os
import subprocess
import sys
import time

from . import pause
from .config import ROOT
from .host import HostError, sha1_bytes

sys.path.insert(0, os.path.join(ROOT, "tools"))
import harvest_aim as ha  # noqa: E402
import harvest_camera as hc  # noqa: E402
import harvest_model as hm  # noqa: E402
import numpy as np  # noqa: E402
import save_layout  # noqa: E402
from decode_save import arr, enum_name, res as res_of  # noqa: E402
from enums import CHAR_TYPE  # noqa: E402

CAMERA_MOVE_TOL = 0.25  # tiles: the aim frame's camera against the fitted one (two fits of one view: <= 0.15)

DEFAULTS = {
    "mode": "save",          # "save": write LastHarvestX / LastHarvestAim first; "keys": move the launcher with keys
    "apply_layout": False,   # also write the plan's building positions when the town differs
    "any_order": False,      # launch even when the game's worker order differs from the plan's
    "model_aim": False,      # no readable preview line: launch on the camera model alone (save mode only)
    "dry_run": False,        # aim and check, never click to launch
    "record": True,          # record the harvest (scripts/br-rec.sh, remote mode only)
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
    "mem_trace": None,       # the read-only memory trace of the harvest (helper/memtrace.py; agent only). None: on
                             # when BXP_MEM_TRACE=1 in the environment
}


def options(opts):
    o = dict(DEFAULTS)
    o.update({k: v for k, v in (opts or {}).items() if k in DEFAULTS})
    if o["mode"] not in ("save", "keys"):
        raise save_layout.SaveError(f"mode must be 'save' or 'keys', not {o['mode']!r}")
    if o["mode"] == "keys" and o["apply_layout"]:  # keys mode never writes the save, so it cannot write positions
        raise save_layout.SaveError("--apply-layout writes the plan's positions through the save, and --keys never "
                                    "writes the save: run without --keys, or apply the layout first")
    return o


def plan_launch(plan):
    x, aim = save_layout.load_launch(plan)
    return x, aim, math.degrees(math.atan2(aim[1], aim[0]))


def validate(plan, o):
    if not isinstance(plan, dict):
        raise save_layout.SaveError("plan must be a JSON object")
    x, aim, ang = plan_launch(plan)
    if not (ha.AIM_MIN - 1e-3 <= ang <= ha.AIM_MAX + 1e-3):
        raise save_layout.SaveError(f"the plan's launch angle {ang:.3f} is outside the game's 20-160 degree range")
    save_layout.load_plan(plan)


def save_facts(data):
    root = save_layout.parse(data)
    x, aim = save_layout.current_launch(root)
    return {"root": root, "x": x, "aim": aim, "angle": math.degrees(math.atan2(aim[1], aim[0])),
            "order": [enum_name(CHAR_TYPE, c) for c in arr(root.get("CharWorkerOrder")) or []],
            "resources": res_of(root.get("NumResources")), "sha1": sha1_bytes(data)}


def keep(job, name, png):
    if png:
        with open(os.path.join(job.dir, f"{name}.png"), "wb") as f:
            f.write(png)
        frames = job.result.setdefault("frames", [])
        if f"{name}.png" not in frames:
            frames.append(f"{name}.png")


def shot(game, job, name, steps=None):
    """Run steps (default: none) then take one screenshot; returns (png bytes, state, details)."""
    r = game.host.desktop_steps(list(steps or []) + [["shot", name]])
    png = r["shots"].get(name)
    keep(job, name, png)
    st, det = ha.screen_state(png) if png else ("unknown", {})
    return png, st, det, r


def run(game, job, plan, o):
    try:
        _run(game, job, plan, o)
    finally:
        rec = getattr(job, "rec", None)
        if rec and not rec.get("stopped"):  # a job that stopped before the summary: no recording left running
            try:
                game.host.rec_stop()
                rec["stopped"] = True
                game.host.remove(rec["path"])  # nothing left behind on the game PC
                job.log("recording stopped and deleted (the job ended before the summary)")
            except Exception as e:
                job.log(f"recording not stopped or not deleted: {e}")
        t = getattr(job, "rec_thread", None)
        if t:
            t.join(600)
        job.result["timings"] = [{"step": n, "secs": s, "at": a} for n, s, a in job.timings()]
        if getattr(game.host, "agent", False):
            job.result["agent_calls"] = game.host.stats()


def _no_preview_line(d, straight):
    """--model-aim may launch only when the frame shows no readable preview line and no red one.
    d: the aim check's read (tools/harvest_aim.read_bent or detect). straight: a callable returning detect's read of
    the same frame. read_bent looks for white dots only, so a red preview on screen reads as "no dots": after a bent
    read the straight reader must also see no red chain. Dots seen off the predicted bent line are evidence against
    the aim, not a short line, so they refuse too."""
    if d.get("ok") or d.get("red") or d.get("plan_red"):
        return False
    if d.get("method") == "bent":
        return d.get("n_dots_seen", 0) < ha.BENT_MIN_DOTS and not straight().get("red")
    return True


def _run(game, job, plan, o):
    h = game.host
    fast = getattr(h, "agent", False)  # the job agent (helper/agent.py): waits on the game PC, records there
    px_x, px_aim, px_ang = plan_launch(plan)
    le = plan.get("launch_exact") or {}
    want_order = list(le.get("order") or [])
    job.result["plan_launch"] = {"x_world": px_x, "aim": list(px_aim), "angle_deg": px_ang, "order": want_order}

    # 1. the save
    data = game.read_save()
    t_save = time.monotonic()
    reload_at = None  # set when the job has the game reload a save (the apply job, or Continue from the main menu)
    s0 = save_facts(data)
    target, types = save_layout.load_plan(plan)
    cur = save_layout.current_layout(s0["root"])
    differ = {k: (cur.get(k), v) for k, v in target.items() if k in cur and cur[k] != v}
    job.ok("read the save", f"launch in the save: x {s0['x']:.4f}, {s0['angle']:.3f} degrees; worker order "
                            f"{s0['order']}; {len(target)} plan positions, {len(differ)} differ from the town")
    try:  # the layout writer's strict resolution: every id in the save, the types as planned, the result valid
        save_layout.resolve(s0["root"], target, types)
    except save_layout.SaveError as e:
        job.fail("town matches the plan", f"the plan does not fit this town ({e}): a plan made for another save. "
                                          "Make the plan again from the current save")
    if differ and not o["apply_layout"]:
        job.fail("town matches the plan", f"{len(differ)} buildings are elsewhere than the plan says (first: "
                                          f"{list(differ.items())[:3]}). Apply the layout first, or run with "
                                          "--apply-layout to write it together with the launch")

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
        if have == want and not differ and order_ok:
            job.ok("write the launch", "the save already holds the plan's launch and worker order: nothing to write")
            if not h.game_running():
                if not o["launch_if_closed"]:
                    job.fail("game running", "the game is not running: start it and open the town, then run this "
                                             "again")
                game.step_relaunch(job)  # the save on disk is the one the game loads: fresh, no pause-menu save
                data = game.read_save()
                t_save = time.monotonic()
                reload_at = datetime.datetime.now()
                s0 = save_facts(data)
                wrote = True
        else:
            game.run_apply(job, plan, target if (differ and o["apply_layout"]) else {}, types, True,
                           launch=(px_x, px_aim), order=want_order if (want_order and not order_ok) else None)
            data = game.read_save()
            t_save = time.monotonic()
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
            png, st, det, _ = shot(game, job, "before-save", [["move", *o["park"], 300]])
            png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
            if st == "town":
                data = pause.to_main_menu(game, job, "save through the pause menu")
                game.step_continue(job)
                t_save = time.monotonic()
                reload_at = datetime.datetime.now()
                s0 = save_facts(data)
            else:
                job.log(f"NOTE: the screen reads {st!r}, not the town view: no save through the pause menu first; the "
                        "forecast starts from the save as the game last wrote it")
        else:
            job.log("NOTE: the pause-menu templates are missing (helper/pause.py): the forecast starts from "
                    "the save as the game last wrote it, which can lag the town's stock")

    # 3. harvest mode (closing any known notice first: While You Were Gone, a character unlock, a harvest summary)
    png, st, det, _ = shot(game, job, "start", [["move", *o["park"], 300]])
    png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
    if st == "town":
        if not det.get("harvest_available"):
            job.fail("harvest mode", "the Harvest button is dimmed: no harvest is available now")
        png, st, det, _ = shot(game, job, "harvest-open", [["click", *ha.HARVEST_BUTTON, 1500 if fast else 3500],
                                                           ["move", *o["park"], 300]])
        for _ in range(4 if fast else 0):  # react as soon as harvest mode shows (the agent's looks are cheap)
            if st in ("harvest", "harvest-moved", "dialog"):
                break
            png, st, det, _ = shot(game, job, "harvest-open", [["wait", 700]])
        if st == "dialog":  # a notice that came up as harvest mode opened: close it and look again
            png, st, det = close_notices(game, job, png, st, det, o, "harvest mode")
        if st not in ("harvest", "harvest-moved"):
            job.fail("harvest mode", f"clicked the Harvest button, but the screen reads {st!r} ({det}); "
                                     "frame harvest-open.png kept with the job")
        job.ok("harvest mode", "opened with the Harvest button")
    elif st in ("harvest", "harvest-moved"):
        job.ok("harvest mode", "already open")
    elif st == "menu":
        job.fail("harvest mode", "the main menu is showing: " + _menu_text())
    elif st == "dialog":
        job.fail("harvest mode", "a dialog is open (a Cool button): close it, then run this again")
    else:
        job.fail("harvest mode", f"unknown screen ({det}); frame start.png kept with the job")

    if fast and o["record"] and not o["dry_run"]:  # started now so it is running by the launch click; trimmed after
        _agent_rec_start(game, job, o)

    # 4. camera: the standard view (the wheel out to the limit, then the view's notches in), its camera from the model;
    # the frame's wheat fit only checks that the view is that one
    model = hm.load_model()
    view = hm.standard_view(model, ha.town_bounds(s0["root"]))
    job.result["view"] = {k: view[k] for k in ("notches_out", "notches_in", "zoom_dist", "shows_pit", "hidden_under_ui")}
    if not view["shows_pit"]:
        job.fail("camera", f"no view on the zoom ladder shows the whole pit {view['bounds']} (the town grew?): "
                           "tools/harvest_model.py standard")
    # a refused view (a wheel notch the game dropped: 3 Dec 05:07) is wheeled again once, slowly: out to the limit,
    # then the notches in, hm.WHEEL_SLOW_GAP_MS apart
    bare: list = []
    fields = hc.wheat_from_save(s0["root"], bare=bare)  # every field; bare: those holding no wheat in the save
    ripe = [f for f in fields if f not in bare]
    tries = []
    for k, gap in enumerate((hm.WHEEL_GAP_MS, hm.WHEEL_SLOW_GAP_MS)):
        frame = "view" if k == 0 else "view-slow"
        png, st, det, _ = shot(game, job, frame, hm.wheel_steps(view, gap_ms=gap) + [["move", *o["park"], 300]])
        if st not in ("harvest", "harvest-moved"):
            job.fail("camera", f"after the zoom the screen reads {st!r} ({det}); frame {frame}.png kept with the job")
        # the scenery outside the pit first (0.1 s): a match is the standard view. The wheat fit (about 2 s) only
        # when there is no reference for this zoom or the scenery disagrees (a stale reference: then it decides)
        sc_ok, sc_msg, sc_info = hm.scenery_check(png, view["zoom_dist"])
        job.result["camera"] = {"scenery": {"ok": sc_ok, "message": sc_msg, **sc_info}}
        if sc_ok:
            fit_r = {"ok": False, "C": None, "reason": "not fitted: the scenery matched"}
            ok_view, vmsg, by = True, sc_msg, "scenery"
        else:
            fit_r = hc.fit(png, fields, hint=view["guard_camera"])
            if not fit_r["ok"] and bare and len(ripe) >= hc.MIN_FIELDS:  # an emptied field may be drawn bare (05:10)
                fit_r = hc.fit(png, ripe, hint=view["guard_camera"])
                job.log(f"camera: refitted without the fields holding no wheat {bare}: "
                        + ("accepted" if fit_r["ok"] else "refused too"))
            job.result["camera"].update({k2: fit_r.get(k2) for k2 in ("ok", "C", "zoom", "ncc", "n_seen", "n_partly",
                                                                     "max_field_px", "reason", "from_hint")})
            ok_view, vmsg, vinfo = (hm.guard(model, view["zoom_dist"], fit_r["C"]) if fit_r["ok"]
                                    else (False, ha._fit_text(fit_r), {}))
            job.result["camera"]["guard"] = {"ok": ok_view, **vinfo}
            by = "wheat"
            if ok_view and sc_ok is None and h.mode in ("local", "remote"):  # a zoom without a scenery reference:
                # this real frame becomes it (never a test's pretend frame)
                try:
                    hm.scenery_write(png, view["zoom_dist"])
                    job.log(f"camera: stored this view's scenery as the reference for {hm.zkey(view['zoom_dist'])}")
                except Exception as e:  # a reference is a convenience
                    job.log(f"camera: scenery reference not stored ({type(e).__name__}: {e})")
            elif ok_view and sc_ok is False:
                job.log(f"camera: the wheat fit accepted the view but {sc_msg}: the reference may be stale")
            else:
                vmsg = f"{vmsg}; {sc_msg}"
        tries.append({"gap_ms": gap, "fit_ok": fit_r["ok"], "view_ok": ok_view, "by": by, "C": fit_r.get("C"),
                      "message": vmsg})
        if ok_view:
            break
        if k == 0:
            job.log(f"camera: the view was refused ({vmsg}); wheeling again slowly, {hm.WHEEL_SLOW_GAP_MS} ms between "
                    "notches (a dropped notch)")
    job.result["camera"]["tries"] = tries
    job.result["camera"]["by"] = by
    if not ok_view and not fit_r["ok"]:
        job.fail("camera", f"{ha._fit_text(fit_r)}"
                           + (f"; wheat fields {bare} hold no wheat in the save and may be drawn bare (emptied by "
                              "the last harvest): retry once they have regrown" if bare else "")
                           + f" (after {len(tries)} tries, the last {tries[-1]['gap_ms']} ms "
                           f"between notches). Not aimed; frame {frame}.png kept with the job")
    if not ok_view:
        job.fail("camera", f"not the standard view: {vmsg} (after {len(tries)} tries, the last {tries[-1]['gap_ms']} "
                           f"ms between notches). Not aimed (a pan, or a wheel notch the game missed): frame "
                           f"{frame}.png kept with the job")
    calib = hm.view_calib(model, view["zoom_dist"])
    calib["camera"] = fit_r["C"] if by == "wheat" else list(map(float, view["guard_camera"]))
    exp0 = calib["expected_error_deg"]
    # a view with no exact pair of its own: aimed only because the guard passed, and said loudly
    uncal = not ((model.get("views") or {}).get(hm.zkey(view["zoom_dist"])) or {}).get("pairs")
    job.result["view"]["uncalibrated"] = uncal
    if uncal:
        job.log(f"UNCALIBRATED VIEW: no exact pair at ZoomDist {view['zoom_dist']:.2f} yet; aiming with the model "
                "alone (the camera guard passed). This harvest's pair calibrates it")
    job.ok("camera", f"standard view: {view['notches_out']} notches out, {view['notches_in']} in (ZoomDist "
                     f"{view['zoom_dist']:.2f}); {vmsg}; aiming with the model's camera of this view (expected error "
                     + (f"{exp0['loo_rms']:.3f}" if exp0.get("loo_rms") is not None else "UNKNOWN")
                     + f" degrees: {exp0['source']})" + ("; UNCALIBRATED: no exact pair at this view yet" if uncal else "")
                     + f"; {len(tries)} {'try' if len(tries) == 1 else 'tries'}, {tries[-1]['gap_ms']} ms between "
                       "notches")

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

    bounds = ha.town_bounds(s0["root"])
    predict = _preview_predictor(job, data)

    # 6a. keys: move the launcher (only when the launch was not written)
    if o["mode"] == "keys":
        _keys_loop(game, job, calib, bounds, px_x, o)

    # 6b. aim and check
    try:
        tg = ha.cursor_target(calib, px_x, px_ang, bounds)
    except ValueError as e:
        job.fail("aim", f"{e} in this view ({ha._fit_text(fit_r)}): zoomed in too far. Zoom out with the mouse wheel "
                        "until the town's bottom rows and the launcher are in view, then run again")
        return
    job.result["cursor"] = tg
    png, st, det, _ = shot(game, job, "aim", [["move", *tg["px"], 700]])
    # the camera must be where it was fitted (an edge pan or a wheel turn since then would move the aim)
    if by == "scenery":  # the view was known by its scenery: the aim frame's scenery must still match
        sc_ok, sc_msg, sc_info = hm.scenery_check(png, view["zoom_dist"])
        moved = 0.0 if sc_ok else float("inf")
        job.result["camera_at_aim"] = {"by": "scenery", "ok": bool(sc_ok), "message": sc_msg, **sc_info}
        if not sc_ok:
            job.fail("aim", f"the camera moved between the view and the aim: {sc_msg}. Not launched; frames "
                            "aim.png and the view frame kept with the job")
    else:
        again = hc.fit(png, fields, init=calib["camera"], quick=True)  # half resolution: ~0.05 tile, tolerance 0.25
        moved = float(np.linalg.norm(np.subtract(again.get("C") or [1e9] * 3, calib["camera"])))
        job.result["camera_at_aim"] = {"C": again.get("C"), "moved_tiles": moved, "ok": again["ok"]}
        if not again["ok"] or moved > CAMERA_MOVE_TOL:
            job.fail("aim", f"the camera moved between the fit and the aim ({moved:.3f} tile; {ha._fit_text(again)}). "
                            "Not launched; frame aim.png kept with the job")
    d = None
    if predict is not None:  # the whole bent preview against the simulator's (tools/harvest_aim.read_bent)
        try:
            d = ha.read_bent(png, calib, predict, px_x, px_ang)
            ok, msg, info = ha.check_bent(d, px_x, px_ang, o["x_tol_tiles"], o["angle_tol"])
        except Exception as e:  # a reader bug must not decide the launch: the straight check instead, said loudly
            job.log(f"NOTE: the bent-preview reader failed ({type(e).__name__}: {e}); checking the first straight "
                    "segment only")
            d = None
    if d is None:  # no simulator town (or the reader failed): the first straight segment only
        d = ha.detect(png, calib, expect_x=px_x)
        ok, msg, info = ha.check(d, px_x, px_ang, o["x_tol_tiles"], o["angle_tol"])
    job.result["check"] = {"ok": ok, "message": msg, **info, "method": d.get("method", "straight"),
                           **{k: d.get(k) for k in ("x_world", "angle", "angle_sigma", "x_sigma_tiles", "n_dots",
                                                    "rms_tiles", "dots_per_leg", "plan_preview", "fit_preview",
                                                    "dots_px", "secs")}}
    if (not ok and o.get("model_aim") and o["mode"] == "save"
            and _no_preview_line(d, lambda: ha.detect(png, calib, expect_x=px_x))):
        job.result["check"]["model_aim"] = True
        job.ok("aim", f"MODEL AIM: no readable preview line ({msg}); launching on the camera model alone, launcher x "
                      "written into the save (--model-aim)")
        ok = True
    if not ok:
        job.fail("aim", f"cursor at {tg['px']}: {msg}. Not launched; frame aim.png kept with the job")
    exp = tg.get("expected_error_deg")
    job.ok("aim", f"cursor at {tg['px']} ({tg['dist_tiles']:.1f} tiles along the aim; camera {calib['camera']}, "
                  f"unchanged at the aim frame within {moved:.3f} tile): the calibration says this "
                  f"pixel aims {tg['angle_at_pixel']:.3f} ({tg['angle_error']:+.3f} from the plan"
                  + (f", expected error {exp:.3f} degrees" if exp is not None else ", expected error UNKNOWN")
                  + f"); preview check: {msg}"
                  + ("; NOTE: the preview check is weak (angle limit over 1 degree)" if info.get("weak") else "")
                  + ("; the preview was read from 1-px dots (far zoom)" if d.get("sparse") else ""))
    if o["dry_run"]:
        job.ok("dry run", "aimed and checked; not launched. Move the mouse to cancel, or click to launch by hand")
        return

    # 7. launch
    rec = None if fast else _record_start(game, job, o)
    mem = _mem_start(game, job, o) if fast and not o["dry_run"] else None
    r = h.desktop_steps([["click_here", *tg["px"], 1500], ["shot", "launched"]])
    if r.get("stopped"):
        job.fail("launch", f"not launched: {r['stopped']} (someone moved the mouse after the check)")
    if getattr(job, "rec", None):
        job.rec["launch_unix_ms"] = (r.get("times") or {}).get("click_here")
    keep(job, "launched", r["shots"].get("launched"))
    t_launch = time.monotonic()
    job.ok("launch", f"clicked at {tg['px']}")
    data_before, secs_before = data, t_launch - t_save

    # 8. summary (the cursor parked off the dialog, so no building's hover card covers it)
    first = None
    while time.monotonic() - t_launch < o["summary_timeout"]:
        if fast:  # the agent looks for the Cool button on the game PC (5 looks a second); this PC checks the frame
            left = o["summary_timeout"] - (time.monotonic() - t_launch)
            res, png = h.wait_dialog(ha.DIALOG_SEARCH, max(1.0, left), park=o["park"])
            keep(job, "wait", png)
            st, det = ha.screen_state(png) if png else ("unknown", {})
            if not res.get("found"):
                break
            if st != "dialog":
                game.sleep(0.5)  # matched there, not here: look again
                continue
            if getattr(job, "rec", None):
                job.rec["end_unix_ms"] = res.get("seen_unix_ms")
        else:
            game.sleep(5)
            png, st, det, _ = shot(game, job, "wait", [["move", *o["park"], 200]])
        if st == "dialog":
            first = png
            break
    if first is None:
        job.fail("summary", f"no summary dialog within {o['summary_timeout']} s; last frame wait.png kept")
    job.keep_screenshot(first)
    png, st, det = close_notices(game, job, png, st, det, o, "summary", after_launch=True)
    seen = job.result.get("notices", [])
    if not any(n["kind"] == "summary" for n in seen[-6:]):
        keep(job, "summary", first)
    job.ok("summary", f"summary kept (summary.png); closed {[n['kind'] for n in seen]}; screen now {st!r}")
    if mem:
        _mem_finish(game, job)
    if fast:
        _agent_rec_finish(game, job, o)
    else:
        _record_fetch(game, job, rec)

    # 9. the save after the harvest
    t0 = time.monotonic()
    new = None
    if fast:  # the agent watches the file on the game PC
        changed, _ = h.wait_file_change(game.save_path(), s0["sha1"], o["save_timeout"])
        new = game.read_save() if changed else None
    while new is None and not fast and time.monotonic() - t0 < o["save_timeout"]:
        if h.sha1(game.save_path()) != s0["sha1"]:
            new = game.read_save()
            break
        game.sleep(10)
    if new is None:
        job.fail("save after the harvest", f"meta1.yankai did not change within {o['save_timeout']} s")
    s1 = save_facts(new)
    gathered = {k: s1["resources"].get(k, 0) - s0["resources"].get(k, 0) for k in s1["resources"]}
    dx = (s1["x"] - px_x) / ha.TILE
    da = s1["angle"] - px_ang
    job.result["recorded_launch"] = {"x_world": s1["x"], "aim": list(s1["aim"]), "angle_deg": s1["angle"],
                                     "dx_tiles": dx, "dangle": da}
    job.result["gathered"] = gathered
    secs, offline, timing = forecast_secs(s0["root"], s1["root"], secs_before, reload_at)
    fc = _forecast(job, data_before, (s1["x"], tuple(s1["aim"])), s0["order"], secs, offline, timing)
    job.ok("save after the harvest", f"the game recorded x {s1['x']:.4f} ({dx:+.3f} tile), {s1['angle']:.3f} "
                                     f"degrees ({da:+.3f} from the plan; the cursor pixel was to aim "
                                     f"{tg['angle_at_pixel']:.3f}); resources gathered (save before and after): "
                                     f"{gathered}" + (f"; forecast from the save before at the recorded launch: {fc}"
                                                      if fc else ""))
    # 10. the exact pair (cursor pixel -> recorded launch) goes into the log, and the calibration is refitted on it
    if game.host.mode in ("local", "remote") or getattr(h, "log_pairs", False):  # the selftest: its own files
        _log_evidence(job, d, s1, tg, ha.AIM_LOG_PATH, calib.get("camera"), job.result.get("view"), model)
        _refit(job)


NOTICE_NAMES = {"away": "While You Were Gone", "unlock": "a new character unlocked", "summary": "the harvest summary"}


def close_notices(game, job, png, st, det, o, step, after_launch=False, most=6):
    """Close the known notices on screen, one Cool click each, until none is left (harvest_aim.dialog_kind: While
    You Were Gone, a character unlock, the harvest summary). Each frame is kept (notice<n>-<kind>.png; the first
    summary also as summary.png). Stops the job on a dialog it does not know, or if one will not close. A summary
    recognised only by its Cool button (its title covered) counts only after a launch. Returns the screen after."""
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
                           "the harvest summary): close it by hand and run this again; frame unknown-dialog.png kept")
        n = len(notices) + 1
        keep(job, f"notice{n}-{kind}", png)
        if kind == "summary" and "summary.png" not in job.result.get("frames", []):
            keep(job, "summary", png)
            job.keep_screenshot(png)
        notices.append({"kind": kind, "frame": f"notice{n}-{kind}.png", "how": det.get("dialog_how")})
        job.log(f"closing {NOTICE_NAMES.get(kind, kind)} (Cool at {det['dialog_click']})")
        before = png
        png, st, det, _ = shot(game, job, f"after-notice{n}", [["click", *det["dialog_click"], 1800],
                                                               ["move", *o["park"], 300]])
        stuck = stuck + 1 if st == "dialog" and _same_dialog(before, png) else 0
        if stuck >= 2:  # the same notice, unchanged, after two clicks (two unlocks in a row differ in name/face)
            job.fail(step, f"{NOTICE_NAMES.get(kind, kind)} did not close after two clicks on its Cool button; frame "
                           f"after-notice{n}.png kept")
    if st == "dialog":
        job.fail(step, f"still a dialog after closing {most} notices; frame kept")
    return png, st, det


def _same_dialog(a, b):
    """The dialog area of two frames is the same picture (mean grey difference under 2 levels)."""
    x0, y0, x1, y1 = ha.DIALOG_SEARCH
    ga = ha.gray(ha.load_rgb(a))[y0:y1, x0:x1]
    gb = ha.gray(ha.load_rgb(b))[y0:y1, x0:x1]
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


def forecast_secs(root_before, root_after, wall_secs, reload_at=None):
    """(town seconds from the save before to the launch, the offline seconds among them, how they were found).
    Town seconds: LastHarvestWorldTime of the save after minus WorldTime of the save before (the game's own clock,
    exact, as tools/replay.py does), else the wall clock from reading the save to the click (which misses any time the
    save had already lagged the town). Offline: when the job had the game reload a save, the reload passes the time
    since the game's own last save (SecondsSince2040 of the save before) as idle time: tiles regrow, harvesters stand
    still (notes/harvest-model.md). An estimate from two PCs' clocks, kept within the town seconds."""
    w0, w1 = _num(root_before.get("WorldTime")), _num(root_after.get("LastHarvestWorldTime"))
    if w0 is not None and w1 is not None and 0 <= w1 - w0 <= 86400:
        secs, how = w1 - w0, "game clock (LastHarvestWorldTime after - WorldTime before)"
    else:
        secs, how = max(0.0, float(wall_secs)), "wall clock from reading the save to the launch"
    offline = 0.0
    s2040 = _num(root_before.get("SecondsSince2040"))
    if reload_at is not None and s2040 is not None:
        gap = (reload_at - datetime.datetime(2040, 1, 1)).total_seconds() + GAME_CLOCK_AHEAD - s2040
        if -120 <= gap <= 86400:
            offline = min(max(0.0, gap), secs)
            how += f"; {offline:.0f} s of it offline (the reload, estimated from the save's own timestamp)"
    return secs, offline, how


def _sim_town(job, data, name):
    """The simulator's town from save bytes (decoded under the job's folder NAME/): (harvest_sim, layout, L, save,
    field)."""
    import harvest_sim as hs
    import layout as lay
    d = os.path.join(job.dir, name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "meta1.yankai"), "wb") as f:
        f.write(data)
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "decode_save.py"), os.path.join(d, "meta1.yankai"),
                    "--out", os.path.join(d, "save.json")], check=True, capture_output=True, timeout=120)
    save = lay.load_save(os.path.join(d, "save.json"))
    lay.CONF["opts"] = {}
    lay.configure(values={}, staff={})
    L, tiles = lay.town_from_save(), lay.owned_tiles()
    return hs, lay, L, save, hs.Field(L, tiles, save)


def _preview_predictor(job, data):
    """predict(x_world, angle_deg) -> the game's aim preview for that launch (harvest_sim.preview_polyline) in the
    town of the save the game loaded, for the bent-preview check; None (with a NOTE) when the town cannot be built,
    and the check falls back to the first straight segment."""
    try:
        t0 = time.monotonic()
        hs, _, L, save, field = _sim_town(job, data, "save-aim")
        crew = hs.crew_from_save(save, field)
        P = hs.pack(field, crew[:1], hs.stock_from_save(L, save))
        job.log(f"preview model: the simulator's town of the save the game loaded ({time.monotonic() - t0:.1f} s)")
        return lambda x, a: hs.preview_polyline(P, x, a)
    except Exception as e:
        job.log(f"NOTE: no simulator town for the bent-preview check ({type(e).__name__}: {e}); checking the first "
                "straight segment only")
        return None


def _forecast(job, data, launch, order, secs, offline=0.0, timing=""):
    """The simulator's forecast (median [10-90 %] over 64 seeded runs) for this harvest from the save before it: the
    tile stock projected `secs` town seconds on, the first `offline` of them offline (harvest_sim.project_stock), the
    launch the game recorded, the worker order (tools/replay.py's pattern). Never stops the job."""
    try:
        hs, _, L, save, field = _sim_town(job, data, "save-before")
        crew = hs.crew_from_save(save, field, order=list(order) or None)
        ce, sm = hs.town_bonuses(L)
        stock = hs.project_stock(L, save, int(max(0.0, secs)), int(offline))
        q = hs.forecast(field, crew, launch, stock, runs=64, seed=1, clock_extra=ce, speed_mult=sm)
        out = {k: q[k] for k in FORECAST_KEYS if k in q}
        job.result["forecast"] = {"from_save_secs_before_launch": round(secs, 1), "offline_secs": round(offline, 1),
                                  "timing": timing, **out}
        return ", ".join(f"{k} {hs.fmt_range(v)}" for k, v in out.items())
    except Exception as e:  # a forecast is a report, never a reason to stop
        job.log(f"forecast not made: {type(e).__name__}: {e}")
        return None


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
    try:
        info, text = memtrace.stop(game.host)
        with open(os.path.join(job.dir, "memtrace.csv"), "w") as f:
            f.write(text)
        parsed = memtrace.parse(text)
        sm = memtrace.summary(parsed)
        job.result["mem_trace"] = dict(info, **sm, file="memtrace.csv")
        from . import framerate
        try:
            fr = framerate.record([f["dt"] for f in parsed["frames"]], f"harvest job {job.id}")
        except Exception as e:
            fr = None
            job.log(f"frame rate not recorded: {e}")
        if fr:
            job.result["frame_rate"] = fr
            job.log(f"frame rate from the game's memory: {fr['fps']} fps, spread {fr['jitter']:.3%}, "
                    f"{fr['long_frames']} frames of 1/60 s or longer")
        job.log(f"memory trace kept: memtrace.csv ({sm['frames']} frames, {sm['worker_bounces']} worker bounces, "
                f"{sm['building_hits']} building hits, {info.get('torn')} torn samples"
                + (f"; error: {info['error']}" if info.get("error") else "") + ")")
    except Exception as e:
        job.log(f"memory trace not kept: {e}")


def _agent_rec_start(game, job, o):
    """Start the agent's recorder (ffmpeg on the game PC, game monitor only); it runs until the summary shows."""
    name = "harvest-" + job.id
    try:
        info = game.host.rec_start(name, o["summary_timeout"] + 90)
        job.rec = dict(info, name=name)
        job.log(f"recording {name} on the game PC")
    except Exception as e:  # a recording is nice to have; never a reason not to harvest
        job.log(f"recording not started: {e}")


def _agent_rec_finish(game, job, o):
    """Stop the recorder, copy the video here (recordings/NAME.mp4, the game PC's copy removed), and in the background
    cut it to 1 s before the launch .. 1 s after the summary showed (recordings/NAME-trimmed.mp4; helper/recording.py),
    then copy it to Downloads when asked. The job waits for that before it ends."""
    rec = getattr(job, "rec", None)
    if not rec:
        return
    h = game.host
    try:
        st = h.rec_stop()
        rec["stopped"] = True
        rec.update({k: st.get(k) for k in ("start_unix_ms", "stop_unix_ms", "size")})
        os.makedirs(os.path.join(ROOT, "recordings"), exist_ok=True)
        local = os.path.join(ROOT, "recordings", rec["name"] + ".mp4")
        n = h.fetch(rec["path"], local)
        try:
            h.remove(rec["path"])
        except Exception:
            pass
        job.result["recording"] = os.path.relpath(local, ROOT)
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
            job.result["recording_trimmed"] = os.path.relpath(dst, ROOT)
            job.result["recording_window"] = {"from_s": round(w[0], 2), "to_s": round(w[1], 2), "how": how}
            job.log(f"recording trimmed to {w[0]:.1f}-{w[1]:.1f} s ({how}): {job.result['recording_trimmed']}")
            if o["downloads"]:
                out = recording.to_downloads(dst)
                job.result["downloads"] = out
                job.log("to-downloads: " + (out or "script not found"))
        except Exception as e:
            job.log(f"recording not trimmed: {e}")
    import threading
    job.rec_thread = threading.Thread(target=cut, daemon=True)
    job.rec_thread.start()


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
               "view": ({"zoom_dist": view["zoom_dist"], "notches_out": view["notches_out"],
                         "notches_in": view["notches_in"], "how": "standard view (the job's wheel)"}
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
    residual check per view) and report the expected aim error at the standard view."""
    try:
        r = hm.refit(write=True, quiet=True)
        job.result["calibration"] = {k: r.get(k) for k in ("pairs", "views", "new_view_rms", "written", "refused",
                                                            "write_guard")}
        if r.get("refused"):
            job.log(f"REFIT REFUSED, the camera model is kept as it was: {r['refused']}. Check the new pair "
                    "(tools/harvest_model.py refit; --write --force to accept it)")
        v = job.result.get("view") or {}
        vd = r["views"].get(hm.zkey(v["zoom_dist"])) if v.get("zoom_dist") is not None else None
        bad = [k for k, d in r["views"].items() if d["status"] != "ok"]
        job.log(f"camera model refitted on {r['pairs']} exact pairs; standard view: "
                + (f"{vd['pairs']} pairs, fitted within {vd['fit_max']:.4f}"
                   + (f", leave-one-out RMS {vd['loo_rms']:.4f} degrees" if vd.get("loo_rms") is not None else "")
                   if vd else "no pair yet")
                + (f"; CHECK views {bad}: a pair there fits worse than {hm.RESID_MAX} degrees" if bad else ""))
    except Exception as e:  # a failed refit never undoes a harvest
        job.log(f"refit failed: {e}")


__all__ = ["DEFAULTS", "options", "validate", "run", "HostError"]
