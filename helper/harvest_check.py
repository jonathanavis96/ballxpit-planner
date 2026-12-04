"""`ballxpit-helper.exe harvest-check [FRAME.png]`: does this helper carry what the harvest job reads the screen with?

Imports the harvest path (helper/harvest.py, tools/harvest_{aim,camera,model}.py with NumPy, SciPy and Pillow), runs
the Rust engine it simulates with (helper/engine.py), opens every screen template and calibration file it needs, says
which versions and templates it has, and with a frame (a screenshot of the game monitor) runs the camera check on it.
With a save (.yankai) instead, the engine also draws one aim preview and makes one forecast in that town. Touches nothing: no game, no save, no screen. Exit 0 when the harvest path loads (and the frame was read), 1 when
something is missing. The release workflow runs it on the built .exe and publishes nothing when it fails.
"""
import json
import os
import sys
import time

from .engine import EngineError

TOP_TEMPLATES = ("harvest_clock.png", "harvest_cool.png", "harvest_cam_desert.png", "harvest_cam_rocksL.png",
                 "harvest_cam_rocksR.png", "dialog_away.png", "dialog_summary.png", "dialog_unlock.png",
                 "town_harvest_button_off.png", "town_sidebar_rearrange.png")


def missing_files(ref, calibrations):
    """The files the harvest path opens that are not there: the calibrations, the screen templates the harvest job names,
    and those named by pause_menu.json and town/index.json. Every template that is there is opened."""
    from PIL import Image
    missing = [os.path.basename(p) for p in calibrations if not os.path.exists(p)]
    names = list(TOP_TEMPLATES)
    menu, town = (os.path.join(ref, *p) for p in (("pause_menu.json",), ("town", "index.json")))
    for path in (menu, town):
        if not os.path.exists(path):
            missing.append(os.path.relpath(path, ref).replace(os.sep, "/"))
    if os.path.exists(menu):
        with open(menu, encoding="utf-8") as f:
            for s in json.load(f)["screens"].values():
                names += [s["template"]] + [b["template"] for b in s["buttons"].values()]
    if os.path.exists(town):
        with open(town, encoding="utf-8") as f:
            names += ["town/" + k["file"] for k in json.load(f)["kinds"].values()]
    view = os.path.join(ref, "standard-view")
    if not (os.path.isdir(view) and any(f.endswith(".png") for f in os.listdir(view))):
        missing.append("standard-view/")
    for n in sorted(set(names)):
        p = os.path.join(ref, *n.split("/"))
        if not os.path.exists(p):
            missing.append(n)
        else:
            with Image.open(p) as im:
                im.load()
    return missing


def window_check(ha):
    """A blank frame of other windows read as one (tools/game_view.py): the decoder, the stamp and the resampling work
    in this build. "unknown" is the right answer; an exception fails the check."""
    import io
    import game_view as gv
    from PIL import Image
    out = {}
    for w, h in ((1920, 1080), (2560, 1080), (1920, 1200), (3840, 2160)):
        b = io.BytesIO()
        Image.new("RGB", (w, h)).save(b, "PNG")
        out[f"{w}x{h}"] = ha.screen_state(gv.stamp(b.getvalue(), gv.View(w, h)))[0]
    gv.set_current(None)
    if any(v != "unknown" for v in out.values()):
        raise RuntimeError(f"a blank frame reads {out}")
    return out


def main(frame=None, out=sys.stdout):
    t0 = time.perf_counter()
    rep: dict = {"ok": False}
    try:
        import numpy
        import PIL
        import scipy
        rep["versions"] = {"numpy": numpy.__version__, "scipy": scipy.__version__, "pillow": PIL.__version__}
        from . import harvest  # noqa: F401  (imports tools/harvest_aim, harvest_camera, harvest_model)
        from . import now, pause, recording  # noqa: F401
        import harvest_aim as ha
        import harvest_camera
        import harvest_model
        from . import engine
        save = frame if (frame or "").lower().endswith((".yankai", ".json")) else None
        rep["engine"] = engine.check(save)
        ref = ha.REF_DIR
        rep["templates"] = len([f for f in os.listdir(ref) if f.endswith(".png")]) if os.path.isdir(ref) else 0
        rep["calibration"] = os.path.exists(ha.CALIB_PATH)
        ha.load_calib()
        missing = missing_files(ref, (ha.CALIB_PATH, ha.BASE_CALIB_PATH, harvest_camera.CAMERA_PATH,
                                      harvest_model.MODEL_PATH))
        from . import memtrace
        from .agent import AGENT_DIR, AGENT_FILES  # the screen agent the job starts on the player's PC
        missing += [f"helper/agent/{f}" for f in AGENT_FILES if not os.path.exists(os.path.join(AGENT_DIR, f))]
        # where it reads the game's aim before the click (helper/aimread.py)
        missing += [] if os.path.exists(memtrace.LAYOUT_PATH) else ["helper/mem_layout.json"]
        if missing:
            rep["missing"] = missing
        rep["windows"] = window_check(ha)
        rep["import_secs"] = round(time.perf_counter() - t0, 2)
        if frame and not save:
            t1 = time.perf_counter()
            ok, boxes = ha.camera_check(frame)
            rep["camera_check"] = {"ok": bool(ok), "boxes": boxes, "secs": round(time.perf_counter() - t1, 2)}
        rep["ok"] = rep["templates"] > 0 and rep["calibration"] and not missing
    except EngineError as e:
        rep["error"] = str(e)
    except ImportError as e:  # a build without the harvest files (packaging/helper.spec)
        rep["error"] = f"built without the harvest's screen reading: {e.name or e} is not in this helper"
    except Exception as e:  # a missing file: say which
        rep["error"] = f"{type(e).__name__}: {e}"
    out.write(json.dumps(rep, indent=1, default=str) + "\n")
    return 0 if rep["ok"] else 1
