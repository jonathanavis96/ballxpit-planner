"""`ballxpit-helper.exe harvest-check [FRAME.png]`: does this helper carry what the harvest job reads the screen with?

Imports the harvest path (helper/harvest.py and tools/harvest_{aim,camera,model}.py with NumPy, SciPy and Pillow),
says which versions and templates it has, and with a frame (a screenshot of the game monitor) runs the camera check on
it. Touches nothing: no game, no save, no screen. Exit 0 when the harvest path loads (and the frame was read), 1 when
something is missing.
"""
import json
import os
import sys
import time


def main(frame=None, out=sys.stdout):
    t0 = time.perf_counter()
    rep: dict = {"ok": False}
    try:
        import numpy
        import PIL
        import scipy
        rep["versions"] = {"numpy": numpy.__version__, "scipy": scipy.__version__, "pillow": PIL.__version__}
        from . import harvest  # noqa: F401  (imports tools/harvest_aim, harvest_camera, harvest_model)
        import harvest_aim as ha
        ref = ha.REF_DIR
        rep["templates"] = len([f for f in os.listdir(ref) if f.endswith(".png")]) if os.path.isdir(ref) else 0
        rep["calibration"] = os.path.exists(ha.CALIB_PATH)
        rep["import_secs"] = round(time.perf_counter() - t0, 2)
        if frame:
            t1 = time.perf_counter()
            ok, boxes = ha.camera_check(frame)
            rep["camera_check"] = {"ok": bool(ok), "boxes": boxes, "secs": round(time.perf_counter() - t1, 2)}
        rep["ok"] = rep["templates"] > 0 and rep["calibration"]
    except ImportError as e:  # a build without the harvest files (packaging/helper.spec)
        rep["error"] = f"built without the harvest's screen reading: {e.name or e} is not in this helper"
    except Exception as e:  # a missing file: say which
        rep["error"] = f"{type(e).__name__}: {e}"
    out.write(json.dumps(rep, indent=1, default=str) + "\n")
    return 0 if rep["ok"] else 1
