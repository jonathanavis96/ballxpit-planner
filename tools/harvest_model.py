#!/usr/bin/env python3
"""The game's harvest camera as a physical model, the standard view the harvest job normalises to, and the script's
expected aim error.

Usage:
    python3 tools/harvest_model.py refit [--write]      # fit the model on every exact pair, leave each launch out
    python3 tools/harvest_model.py report [--json]      # the town's standard view, its expected aim error, quantisation
    (refit, report: --bounds gx0 gy0 gx1 gy1 names the town; without it, the town of the last logged harvest)
    python3 tools/harvest_model.py selftest

Why (notes/harvest-aim.md, "The standard view"). The per-frame camera fit (tools/harvest_camera.py) finds the zoom
only to about 0.1-0.15 tile along the view axis, which is 0.1-0.25 degree of aim: the three launches of 2-3 December
at the default zoom were 0.25, 0.03 and 0.14 degree off with each frame's own fitted camera, but within 0.012 of one
shared camera. So the job no longer aims in whatever view it finds: it scrolls fully out and then a fixed number of
notches in, to one standard view, and aims with that view's camera from this model. The wheat fit is only the guard
that the view is the standard one.

The camera, from the game files (BaseCamMgr: level2 and GameAssembly.dll, 2026-12-03):
  - a perspective camera, vertical field of view 25 degrees (Start: set_fieldOfView(25)), so f = 720 / tan(12.5 deg)
    = 3247.7 px on the 1440-row game window; principal point near the window centre (fitted, prior 3 px);
  - zoom: ZoomDist, the camera's distance from SteadyPos along the view axis. ZoomIn / ZoomOut multiply it by 0.9 /
    (1 / 0.9) and clamp it to MinZoomDist 20 .. MaxZoomDist 90 (serialized in level2), each acting only from inside
    that range. One wheel notch is two steps (x 0.81: the twelve wheel frames of 2 December, z1-6 and u1-6, measured
    0.8114 a notch, and the z series from the default zoom matches default x 0.81^n within 0.06). Harvest mode opens at
    GetDefaultZoomDistForBase: max(0.8 rows, 0.5625 cols)^1.35 + 20, unclamped (56.63 for the 18-row pit; the 17:29 and
    19:35-01:54 frames measured 56.47-56.65; 92.99 for 30 rows, past the zoom-out limit: SCREEN_ASPECT below);
  - harvest mode puts SteadyPos at the same place every time (every harvest frame of 2-3 December lies on one line
    along the view axis, 0.003-0.017 tile off it), so the camera is C = S - kz ZoomDist a, a the view
    axis, kz tiles per world unit (1 / 1.125 by the tile size; fitted, prior 0.05). No per-view offset: one fitted
    for each view with pairs (3 numbers, prior 0.03 tile) made the leave-one-out errors worse (0.034 against 0.003 at
    the default view, 0.17 against 0.09 for the 17:40 zoom); a view that is off the line shows in its residual check
    instead. The 15:26 view (hv1) was panned off that line: it has its own free camera.
The fit (refit): the exact pairs of data/harvest-aim-log.jsonl (the cursor pixel of a launch click and the angle the
game recorded), the wheat-field centres of fifteen frames at known zooms and the preview dots of the 15:26 frames
(data/harvest-model-obs.json), the dots with the preview's radial scale undone as the aim read undoes it
(Problem.dot_ground); least squares on the angle (PAIR_SIGMA), the pixels (WHEAT_SIGMA) and the dots' distance from
the recorded line (DOT_SIGMA). Each launch is then left out and predicted from the rest: per view,
the RMS of those errors is the expected aim error there. A view whose pairs do not fit (a fitted residual over
RESID_MAX) is reported as such, the others are still written: the old all-or-nothing guard refused the whole refit
when one zoom disagreed. Two things do stop a write (the old model is kept and the refusal printed to stderr, `refused`
in the summary; `refit --write --force` overrides): the harvested view's own pairs fitting worse than RESID_MAX, and the
new model turning that view's aim more than AIM_SHIFT_MAX from the old one (aim_shift). The harvested view is the one
the job aimed in (standard_view of that town's pit, or the view it accepts too): nothing stores a standard view, so a
town that grows is never checked at the view of the smaller one. The model file is written atomically (a temp file in
the same folder, then os.replace).

Outliers (log_pair): a harvest's pair whose measured aim error is far above its view's leave-one-out max
(quarantine_limit) goes to data/harvest-aim-quarantine.jsonl with the reason instead of the aim log, so the refit
never sees it; current_aim_error then reports the aim as unknown until the view has clean harvests again.
"""
import argparse
import json
import math
import os
import sys
import tempfile

import numpy as np
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402  (tools/paths.py)
import harvest_aim as ha  # noqa: E402
import harvest_camera as hc  # noqa: E402
import game_view as gv  # noqa: E402

ROOT = ha.ROOT
MODEL_PATH = os.path.join(ROOT, "data", "harvest-model.json")
OBS_PATH = os.path.join(ROOT, "data", "harvest-model-obs.json")

FOV_DEG = 25.0
WIN_H = 1440
F_GAME = WIN_H / 2 / math.tan(math.radians(FOV_DEG / 2))
ZOOM_MIN, ZOOM_MAX, ZOOM_STEP, STEPS_PER_NOTCH = 20.0, 90.0, 0.9, 2
NOTCH = ZOOM_STEP ** STEPS_PER_NOTCH
TILE_WORLD = 1.125
DEFAULT_ROWS_K, DEFAULT_POW, DEFAULT_ADD = 0.8, 1.35, 20.0

PAIR_SIGMA = 0.01        # degrees
WHEAT_SIGMA = 1.0        # pixels (a wheat field matched alone: 1-6 px about one camera, 1.0 px RMS about the model)
DOT_SIGMA = 0.02         # tiles
RESID_MAX = 0.03         # degrees: a pair fitted worse than this marks its view
GUARD_PAN = 0.06         # tiles across the view axis (the guard frames: 0.003-0.017 off the line)
GUARD_ZOOM = 1.0         # tiles along it (fit noise 0.1-0.15; one zoom step is 6-9 tiles here)
REF_GUARD = (0.06, 1.0)  # tiles across, along: the only frames that may become a view's scenery reference (fixed:
#                          GUARD_PAN / GUARD_ZOOM may be relaxed for a test run, this is not)
FIT_AIM_ALONG = 0.6      # tiles: on a view without pairs, a pit fit farther than this along the axis from the view is
#                          aimed from (fitted_zoom), not the view's camera. The pit fit reads up to 0.40 long at the far
#                          zooms (19:05, Z92.99-R30), and there the view's own camera aimed better: the 19:08 aim frame
#                          read at 0.010 tile RMS through it, 0.033 through the fitted zoom 92.56. 19:08 itself (the view
#                          expected at 90, the camera 2.34 off) is the case: the dots then disagreed by 0.16-0.20 tile
AIM_SHIFT_MAX = 0.2      # degrees: a refit that turns the standard view's aim more than this is not written (a view's
#                          first pair legitimately moves it about the new-view error, 0.09)
QUAR_K = 5.0             # a pair whose |aim error| is over QUAR_K x its view's leave-one-out max is quarantined ...
QUAR_MIN = 0.05          # ... the limit never below this (degrees: the default view's max is 0.005)
QUAR_UNKNOWN = 0.5       # ... a view without two pairs: QUAR_K x the new-view RMS, or this when even that is unknown
SEARCH_WORST_DEG = 0.5   # the aim error the layout search assumes when it is unknown (the scripted check's spread)

# the standard view: the wheel at WHEEL_AT, NOTCHES_OUT notches out (from the zoom-in limit 8 reach the limit), then
# n in; n is the nearest view that shows the whole purchased area and the launch row (standard_notches)
NOTCHES_OUT = 12
WHEEL_AT = (1280, 700)
VIEW_BOX = (0, 69, 2560, 1509)   # the game window inside the monitor shot
HIDDEN_MAX = 0.02                # at most this fraction of the pit under a UI panel
HIDDEN_MAX_LIMIT = 0.10          # ... at the zoom-out limit, when no nearer view shows the pit (standard_view)
FAR_RIM_MARGIN = 16              # px: the pit's far rim at least this far below the black band (its search fits)

# Harvest mode's camera pan follows the pit's row count (data/raw/cpp2il, BaseMgr.RunEnterWorkerMode, read 3 Dec): it
# moves SteadyPos to (22.5, (MaxRow - MinRow - 1) x 0.5 x 1.125 - 2.0, -0.1) world units (the floats at 0x18288B03C,
# 0x18288AB6C, 0x18288AC74, 0x18288AB74 of GameAssembly.dll); the columns only feed the default zoom. So each tile row
# bought moves the camera 0.5625 world units (half a tile) along grid y, and nothing else moves it: the 3 Dec 14:5x
# frame of the 16 x 24 pit fitted 3.05 tiles from the 16 x 18 pit's camera at the same zoom, 0.12 along the view axis.
# Every pair and frame of the model before then was of the 18-row pit (REF_ROWS): the model's S is that pit's.
REF_ROWS = 18
ROW_WORLD = 0.5 * TILE_WORLD

# The zoom harvest mode opens at (data/raw/cpp2il, read 3 Dec 19:30, after the 19:05 job on the 30-row town stopped at
# its camera step 2.4 tiles along the view axis from ZoomDist 90): BaseMgr.RunEnterWorkerMode calls
# BaseCamMgr.RotateAndMoveTo(-20, 180, SteadyPos, GetDefaultZoomDistForBase(cols, rows), 16), and _MoveToSteadyPos sets
# ZoomDist through SetZoomDist, which does not clamp. GetDefaultZoomDistForBase is max(rows x 0.8, cols x
# PlayerPrefsMgr.sAspectRatio)^1.35 + 20 (the floats at 0x18288AC68, 0x18288AC7C, 0x18288AB7C of GameAssembly.dll), and
# PlayerPrefsMgr.RefreshUIScale sets sAspectRatio = Screen.height / Screen.width. ZoomOut acts only while MaxZoomDist >
# ZoomDist (then target = min(MaxZoomDist, ZoomDist / 0.9)), ZoomIn only while ZoomDist > MinZoomDist, and nothing else
# writes MaxZoomDist (90, serialized). So a pit whose default zoom is past 90 (30 rows: 24^1.35 + 20 = 92.99) stays
# at that zoom however far the wheel turns out, and once the wheel has turned in, turning out stops at 90 again.
# The 19:05 frames fit 0.36-0.40 tile along the axis from ZoomDist 92.99 (the 24-row frame at 90: 0.19).
SCREEN_ASPECT = 1440 / 2560   # the game window on the game PC (2560 x 1440)


def screen_aspect():
    """sAspectRatio of the window of the last frame read (game_view.current)."""
    v = gv.current()
    return SCREEN_ASPECT if v.reference else v.aspect


def view_box():
    """VIEW_BOX of the window of the last frame read: narrower than 16:9, less of the picture is there."""
    v = gv.current()
    return VIEW_BOX if v.reference else v.visible_box()


# ------------------------------------------------------------------------------------------------ geometry

def ladder_zoom(n_in, start=ZOOM_MAX):
    """ZoomDist n notches in from start (the zoom-out limit by default)."""
    return max(ZOOM_MIN, start * NOTCH ** n_in)


def default_zoom(rows, cols=0, aspect=None):
    """GetDefaultZoomDistForBase(cols, rows): max(0.8 rows, sAspectRatio cols)^1.35 + 20, sAspectRatio the window's
    height / width (screen_aspect()). At 16:9 the rows decide for every pit of up to 42 columns."""
    aspect = screen_aspect() if aspect is None else aspect
    return max(DEFAULT_ROWS_K * rows, aspect * cols) ** DEFAULT_POW + DEFAULT_ADD


def zoom_out_view(rows, cols=0):
    """ZoomDist after the wheel turned fully out in a harvest mode the job opened (no turn in since): the zoom-out
    limit, or the pit's default zoom where that is past it (30 rows: 92.99), which the wheel cannot leave outwards."""
    return max(ZOOM_MAX, default_zoom(rows, cols))


def ground(f, cx, cy, R, C, P):
    """Pixels (N x 2) -> grid points (N x 2) on the aim plane, camera R, C."""
    P = np.atleast_2d(np.asarray(P, dtype=float))
    d = np.c_[(P[:, 0] - cx) / f, (P[:, 1] - cy) / f, np.ones(len(P))] @ R
    t = -C[2] / d[:, 2]
    return C[:2] + t[:, None] * d[:, :2]


def project(f, cx, cy, R, C, X):
    v = (np.atleast_2d(np.asarray(X, dtype=float)) - C) @ R.T
    return np.c_[f * v[:, 0] / v[:, 2] + cx, f * v[:, 1] / v[:, 2] + cy]


def plane_h(f, cx, cy, R, C):
    """Homography (grid x, grid y, 1) -> pixel of the aim plane."""
    K = np.array([[f, 0, cx], [0, f, cy], [0, 0, 1.0]])
    return K @ np.c_[R[:, 0], R[:, 1], -R @ np.asarray(C, dtype=float)]


def zkey(z, rows=None):
    """A view's name: its ZoomDist, and the pit's rows when they are not REF_ROWS (the camera pans with them)."""
    return f"Z{z:.2f}" + ("" if rows is None or int(rows) == REF_ROWS else f"-R{int(rows)}")


def pit_rows(bounds):
    """Rows of the purchased area (x0, y0, x1, y1), as the harvest camera counts them."""
    return int(bounds[3]) - int(bounds[1])


def row_shift(rows):
    """The harvest camera's move (tiles) for a pit of `rows` rows from the REF_ROWS pit: grid y only, ROW_WORLD world
    units a row, a tile being TILE_WORLD world units (exactly half a tile a row; not the fitted kz, which scales the
    zoom: 0.005 tile short over 6 rows, 0.03 degree at a launch 8 tiles out)."""
    return np.array([0.0, ROW_WORLD / TILE_WORLD * ((REF_ROWS if rows is None else int(rows)) - REF_ROWS), 0.0])


def write_json_atomic(path, obj):
    """Write JSON to a temp file in path's own folder, then os.replace it over path: a crash or a full disk mid-write
    leaves the old file whole (never a truncated model). Keeps the old file's mode."""
    path = os.path.abspath(path)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------------------------------------ data

def load_obs(path=None):
    return json.load(open(path or OBS_PATH))


def log_pairs(path=None):
    """The exact pairs with their view: '1526' (its own camera) or a ZoomDist. A pair taken at a camera that is not
    known exactly (no view) is left out of the model."""
    out = []
    for i, line in enumerate(open(path or ha.AIM_LOG_PATH)):
        if not line.strip():
            continue
        r = json.loads(line)
        rec = r.get("recorded") or {}
        if r.get("cursor") is None or rec.get("angle") is None or r.get("exclude") or r.get("camera_ok") is False:
            continue
        if not (ha.AIM_MIN + 1e-3 < rec["angle"] < ha.AIM_MAX - 1e-3):
            continue
        v = r.get("view") or ({"name": "1526"} if not r.get("camera") else None)
        if not v:
            continue
        key = ("1526" if v.get("name") == "1526"
               else (zkey(v["zoom_dist"], v.get("rows")) if v.get("zoom_dist") else None))
        if key is None:
            continue
        out.append({"launch": r.get("launch") or f"line{i + 1}", "px": tuple(r["cursor"]),
                    "x": float(rec["x_world"]), "angle": float(rec["angle"]), "view": key,
                    "Z": v.get("zoom_dist"), "rows": v.get("rows"), "time": r.get("time"), "aim_error_deg": r.get("aim_error_deg")})
    return out


# ------------------------------------------------------------------------------------------------ the fit

BASE = ("cx", "cy", "rx", "ry", "rz", "C1526x", "C1526y", "C1526z", "Sx", "Sy", "Sz", "kz", "wheat_h")


class Problem:
    def __init__(self, pairs, obs):
        self.cam0 = hc.load_camera()
        self.R0 = self.cam0["R"]
        self.pairs = pairs
        self.obs = obs
        # wheat per frame: (key or '1526', Z, field centres X (N x 3) without height, measured px)
        self.wheat = []
        for w in obs["wheat"].values():
            Z = w.get("zoom_dist")
            X = np.array([[a + 1.0, b + 1.0, 0.0] for a, b in (e["field"] for e in w["fields"])])
            Pm = np.array([e["px"] for e in w["fields"]])
            self.wheat.append(("1526" if Z is None else zkey(Z), Z, X, Pm))
        self.dots = []
        for d in obs["dots"].values():
            th = math.radians(d["angle"])
            self.dots.append((np.array(d["px"]), np.array([ha.world_to_gx(d["x_world"]), ha.LAUNCH_GY]),
                              np.array([-math.sin(th), math.cos(th)])))

    def p0(self):
        c = self.cam0
        return np.r_[c["cx"], c["cy"], 0, 0, 0, c["C_base"], 20.48, 7.19, 0.12, 1 / TILE_WORLD, c["wheat_h"]]

    def unpack(self, p):
        R = Rotation.from_rotvec(p[2:5]).as_matrix() @ self.R0
        return {"f": F_GAME, "cx": p[0], "cy": p[1], "R": R, "C1526": p[5:8], "S": p[8:11], "kz": p[11],
                "wheat_h": p[12]}

    @staticmethod
    def camera(m, key, Z=None, rows=None):
        if key == "1526":
            return np.asarray(m["C1526"])
        return np.asarray(m["S"]) + row_shift(rows) - m["kz"] * Z * np.asarray(m["R"])[2]

    def pair_angles(self, m, pairs):
        out = []
        for pr in pairs:
            g = ground(m["f"], m["cx"], m["cy"], m["R"], self.camera(m, pr["view"], pr["Z"], pr.get("rows")),
                       [pr["px"]])[0]
            out.append(math.degrees(math.atan2(g[1] - ha.LAUNCH_GY, g[0] - ha.world_to_gx(pr["x"]))))
        return np.array(out)

    @staticmethod
    def dot_ground(m, P):
        """The 15:26 preview dots P (pixels) on the ground, as the aim read maps them (harvest_aim.preview_to_grid on
        view_calib): the preview's radial scale (harvest_aim.PREVIEW_PX_SCALE, PR #54) undone about the model's own
        principal point, then the 15:26 camera's ray cast. Until 3 Dec the refit fitted the raw dots, so its 15:26
        camera took up the preview's scale and the read, which undoes it, corrected the 15:26 frames twice."""
        return ground(m["f"], m["cx"], m["cy"], m["R"], Problem.camera(m, "1526"),
                      ha.unscale_preview(P, (m["cx"], m["cy"])))

    def resid(self, p, pairs):
        m = self.unpack(p)
        r = [(self.pair_angles(m, pairs) - [pr["angle"] for pr in pairs]) / PAIR_SIGMA]
        for key, Z, X, Pm in self.wheat:
            Xh = X.copy()
            Xh[:, 2] = m["wheat_h"]
            r.append(((project(m["f"], m["cx"], m["cy"], m["R"], self.camera(m, key, Z), Xh) - Pm) / WHEAT_SIGMA).ravel())
        for P, g0, nrm in self.dots:
            r.append(((self.dot_ground(m, P) - g0) @ nrm) / DOT_SIGMA)
        r.append(np.array([(p[0] - 1280) / 3, (p[1] - 789) / 3, (p[11] - 1 / TILE_WORLD) / 0.05]))
        return np.concatenate(r)

    def solve(self, pairs, start=None):
        return least_squares(lambda p: self.resid(p, pairs), self.p0() if start is None else start, x_scale="jac").x


def guard_line(obs, cam=None):
    """The harvest line in the per-frame wheat fit's own coordinates (harvest_camera.fit, data/harvest-camera.json):
    C_fit = P0 - kz ZoomDist a, from the guard frames. The guard compares a frame's fit with this line."""
    cam = cam or hc.load_camera()
    a = hc.axis(cam)
    G = [(g["zoom_dist"], np.array(g["C"])) for g in obs["guard"].values()]
    A = np.zeros((3 * len(G), 4))
    y = np.zeros(3 * len(G))
    for i, (z, C) in enumerate(G):
        A[3 * i:3 * i + 3, :3] = np.eye(3)
        A[3 * i:3 * i + 3, 3] = -z * a
        y[3 * i:3 * i + 3] = C
    sol, *_ = np.linalg.lstsq(A, y, rcond=None)
    res = (y - A @ sol).reshape(-1, 3)
    across = [float(np.linalg.norm(d - (d @ a) * a)) for d in res]
    along = [float(abs(d @ a)) for d in res]
    return {"P0": sol[:3].tolist(), "kz": float(sol[3]), "max_across": max(across), "max_along": max(along),
            "frames": len(G)}


def refit(write=False, quiet=False, loo=True, log_path=None, obs_path=None, force=False, view=None):
    """Fit the model on every exact pair (and the wheat and dot observations), leave each launch out, and report per
    view. With write, store data/harvest-model.json unless write_guard refuses at `view`, the view of the town harvested
    (standard_view's, the job's; default last_view: the last logged harvest's): then "refused" says why; force writes
    anyway. Returns the summary."""
    say = (lambda *a: None) if quiet else print
    pairs = log_pairs(log_path)
    obs = load_obs(obs_path)
    pb = Problem(pairs, obs)
    p = pb.solve(pairs)
    m = pb.unpack(p)
    fitted = pb.pair_angles(m, pairs) - [pr["angle"] for pr in pairs]
    rows = []
    for pr, e in zip(pairs, fitted):
        row = {"launch": pr["launch"], "view": pr["view"], "px": list(pr["px"]), "x_world": pr["x"],
               "angle": pr["angle"], "fitted": float(e)}
        if loo:
            rest = [o for o in pairs if o["launch"] != pr["launch"]]
            alone = all(o["view"] != pr["view"] for o in rest)
            q = pb.unpack(pb.solve(rest, p))
            row["leave_out"] = float(pb.pair_angles(q, [pr])[0] - pr["angle"])
            row["first_at_its_view"] = alone
        rows.append(row)
        say(f"  pair {pr['launch'][:22]:<22} view {pr['view']:<7} cursor {tuple(pr['px'])} recorded {pr['angle']:8.3f}:"
            f" fitted {e:+.4f}" + (f", left out {row['leave_out']:+.4f}" + (" (the only pair at its view)"
                                                                          if row["first_at_its_view"] else "")
                                   if loo else ""))
    views = {}
    for v in sorted({r["view"] for r in rows}):
        vr = [r for r in rows if r["view"] == v]
        worst = max(abs(r["fitted"]) for r in vr)
        d = {"pairs": len(vr), "fit_max": worst, "status": "ok" if worst <= RESID_MAX else "check"}
        lo = [r["leave_out"] for r in vr if "leave_out" in r and not r["first_at_its_view"]]
        if lo:
            d.update(loo_rms=float(np.sqrt(np.mean(np.square(lo)))), loo_max=float(np.max(np.abs(lo))), loo_n=len(lo))
        if v != "1526":
            z, _, r = v[1:].partition("-R")
            d["zoom_dist"] = float(z)
            if r:
                d["rows"] = int(r)
        views[v] = d
        say(f"view {v}: {len(vr)} pairs, fitted within {worst:.4f}"
            + (f", leave-one-out RMS {d['loo_rms']:.4f} (max {d['loo_max']:.4f}, {d['loo_n']} launches)" if lo else "")
            + ("" if d["status"] == "ok" else f"  CHECK: a pair fits worse than {RESID_MAX}"))
    new_view = [r["leave_out"] for r in rows if r.get("first_at_its_view")]
    summary = {"pairs": len(pairs), "views": views, "pair_residuals_deg": rows,
               "new_view_rms": float(np.sqrt(np.mean(np.square(new_view)))) if new_view else None,
               "new_view_n": len(new_view),
               "camera": {"f": F_GAME, "cx": float(m["cx"]), "cy": float(m["cy"]), "R": m["R"].tolist(),
                          "C1526": list(map(float, m["C1526"])), "S": list(map(float, m["S"])), "kz": float(m["kz"]),
                          "wheat_h": float(m["wheat_h"])},
               "guard_line": guard_line(obs)}
    if new_view:
        say(f"a launch at a zoom with no other pair (left out): RMS {summary['new_view_rms']:.4f} over {len(new_view)}")
    say(f"camera: f {F_GAME:.2f} (FOV 25), principal point ({m['cx']:.2f}, {m['cy']:.2f}), tilt "
        f"{math.degrees(math.acos(-m['R'][2][2])):.3f} deg, kz {m['kz']:.5f} tile per world unit (1/1.125 = 0.88889)")
    summary["written"] = False
    if write:
        old = json.load(open(MODEL_PATH)) if os.path.exists(MODEL_PATH) else {}
        out = {"about": "tools/harvest_model.py refit: the game's harvest camera (see that file's docstring)",
               **{k: summary[k] for k in ("camera", "guard_line", "views", "pair_residuals_deg", "new_view_rms",
                                          "new_view_n", "pairs")}}
        why = write_guard(old, out, view or last_view(log_path))
        summary["write_guard"] = why
        if why["refuse"] and not force:
            summary["refused"] = "; ".join(why["refuse"])
            print(f"REFIT REFUSED, {_shown(MODEL_PATH)} kept as it was: {summary['refused']} "
                  "(tools/harvest_model.py refit --write --force writes it anyway)", file=sys.stderr)
            return summary
        write_json_atomic(MODEL_PATH, out)
        summary["written"] = True
        say(f"wrote {_shown(MODEL_PATH)}" + (f" (FORCED past: {'; '.join(why['refuse'])})"
                                                           if why["refuse"] else ""))
    return summary


def _shown(p):
    r = paths.rel(p, ROOT)
    return p if r.startswith("..") else r


def _as_model(raw):
    m = dict(raw)
    m["camera"] = {**raw["camera"], "R": np.array(raw["camera"]["R"], dtype=float)}
    return m


def aim_shift(old, new, Z, bounds, step_x=2.0, step_a=10.0, reach=8.0):
    """How far a new model turns the aim at the view of ZoomDist Z from an old one: over launchers every step_x tile
    and angles every step_a degrees, the pixel `reach` tiles along each ray in the old model, aimed through the new.
    Returns (largest |change| in degrees, the camera's move in tiles)."""
    rows = pit_rows(bounds)
    co, cn = view_calib(old, Z, rows), view_calib(new, Z, rows)
    gx0, _, gx1, _ = bounds
    worst = 0.0
    for gx in np.arange(gx0 + 0.5, gx1 - 0.49, step_x):
        for ang in np.arange(ha.AIM_MIN + step_a / 2, ha.AIM_MAX, step_a):
            th = math.radians(ang)
            p = ha.to_px(co, gx + reach * math.cos(th), ha.LAUNCH_GY + reach * math.sin(th))
            g = ha.to_grid(cn, [p])[0]
            got = math.degrees(math.atan2(g[1] - ha.LAUNCH_GY, g[0] - gx))
            worst = max(worst, abs(got - ang))
    return worst, float(np.linalg.norm(view_camera(new, Z, rows) - view_camera(old, Z, rows)))


def write_guard(old_raw, new_raw, view):
    """Should a refit be written? view: the view of the town harvested (zoom_dist, rows, bounds: standard_view's, or the
    job's), any pit size. Refused when that view's own pairs (and those of the zoom it was aimed at, view["aim_zoom"])
    fit worse than RESID_MAX or the new model turns the aim at either zoom more than AIM_SHIFT_MAX from the old one; and, as nothing
    can be checked then, when the view or its pit is not known. {"refuse": [reasons], "view": its key, ...}."""
    out = {"refuse": [], "view": None}
    if not (old_raw or {}).get("camera"):
        return out  # the first model: nothing to turn from
    Z = (view or {}).get("zoom_dist")
    bounds = (view or {}).get("bounds")
    if Z is None or not bounds:
        out["refuse"].append("the pit of the town harvested is not known, so its view cannot be checked (refit --bounds "
                             "gx0 gy0 gx1 gy1)")
        return out
    rows = pit_rows(bounds)
    out["view"] = zkey(Z, rows)
    zooms = [Z] if abs((view.get("aim_zoom") or Z) - Z) < 1e-9 else [Z, view["aim_zoom"]]
    for key in dict.fromkeys(zkey(z, rows) for z in zooms):
        vd = new_raw["views"].get(key)
        if vd and vd["fit_max"] > RESID_MAX:
            out["refuse"].append(f"the pairs of the harvested view {key} fit worse than {RESID_MAX} degrees "
                                 f"({vd['fit_max']:.4f})")
    shift, moved = max(aim_shift(_as_model(old_raw), _as_model(new_raw), z, bounds) for z in zooms)
    out.update(aim_shift_deg=shift, camera_moved_tiles=moved)
    if shift > AIM_SHIFT_MAX:
        out["refuse"].append(f"the new model turns the aim at the harvested view {out['view']} by up to {shift:.3f} "
                             f"degrees (limit {AIM_SHIFT_MAX}; its camera moved {moved:.3f} tile)")
    return out


# ------------------------------------------------------------------------------------------------ using the model

def load_model(path=None):
    m = json.load(open(path or MODEL_PATH))
    c = m["camera"]
    c["R"] = np.array(c["R"], dtype=float)
    return m


def view_camera(model, Z, rows=None):
    """The model's camera of the harvest view at ZoomDist Z of a pit of `rows` rows (default REF_ROWS)."""
    c = model["camera"]
    return Problem.camera({"S": c["S"], "kz": c["kz"], "R": c["R"]}, zkey(Z, rows), Z, rows)


def view_calib(model, Z, rows=None):
    """harvest_aim calibration dict (H: grid -> pixel) for the harvest view at ZoomDist Z (pit of `rows` rows), with
    its expected error. Z None: the 15:26 view (2 December, its own camera C1526), for reading that day's frames."""
    c = model["camera"]
    C = np.asarray(c["C1526"], dtype=float) if Z is None else view_camera(model, Z, rows)
    H = plane_h(c["f"], c["cx"], c["cy"], c["R"], C)
    return {"H": H, "Hinv": np.linalg.inv(H), "view": "1526" if Z is None else zkey(Z, rows), "zoom_dist": Z,
            "rows": rows, "model_camera": C.tolist(),
            "pp": [float(c["cx"]), float(c["cy"])],  # the principal point: harvest_aim.preview_to_grid
            "expected_error_deg": expected_error(model, Z, rows)}


def expected_error(model, Z, rows=None):
    """Leave-one-out RMS at this view when it has pairs (at least two), else that of launches that were the first at
    their zoom (the model alone)."""
    v = model.get("views", {}).get("1526" if Z is None else zkey(Z, rows))
    if v and v.get("loo_rms") is not None:
        return {"loo_rms": v["loo_rms"], "loo_max": v["loo_max"], "pairs": v["pairs"], "source": "this view's pairs"}
    return {"loo_rms": model.get("new_view_rms"), "pairs": (v or {}).get("pairs", 0),
            "source": f"the model alone: launches that were the first at their zoom ({model.get('new_view_n')})"}


def guard_camera(model, Z, rows=None):
    """Where the per-frame camera fits (harvest_camera: wheat, town, pit) should put the camera of the view at ZoomDist
    Z of a pit of `rows` rows."""
    g = model["guard_line"]
    return np.array(g["P0"]) + row_shift(rows) - g["kz"] * Z * hc.axis(hc.load_camera())


def guard(model, Z, C_fit, rows=None):
    """Is a frame's fitted camera (harvest_camera.fit) the view at ZoomDist Z? Returns (ok, message, details)."""
    a = hc.axis(hc.load_camera())
    d = np.asarray(C_fit, dtype=float) - guard_camera(model, Z, rows)
    along = float(d @ a)
    across = float(np.linalg.norm(d - along * a))
    ok = across <= GUARD_PAN and abs(along) <= GUARD_ZOOM
    msg = (f"camera {np.round(C_fit, 3).tolist()} is {across:.3f} tile across (limit {GUARD_PAN}) and {along:+.2f} "
           f"along the view axis (limit {GUARD_ZOOM}) from the standard view (ZoomDist {Z:.2f}"
           + ("" if rows is None or int(rows) == REF_ROWS else f", {int(rows)} rows") + ")")
    return ok, msg, {"across": across, "along": along}


def visible(model, Z, bounds):
    """Does the view at ZoomDist Z show the purchased area and the launch row? (ok, hidden fraction, corners px)."""
    c = model["camera"]
    C = view_camera(model, Z, pit_rows(bounds))
    gx0, gy0, gx1, gy1 = bounds
    corners = np.array([[gx0, ha.LAUNCH_GY - 0.5], [gx1, ha.LAUNCH_GY - 0.5], [gx1, gy1], [gx0, gy1]])
    P = project(c["f"], c["cx"], c["cy"], c["R"], C, np.c_[corners, np.zeros(4)])
    x0, y0, x1, y1 = view_box()
    inside = bool(np.all((P[:, 0] >= x0) & (P[:, 0] <= x1) & (P[:, 1] >= y0) & (P[:, 1] <= y1)))
    xs = np.linspace(gx0, gx1, 41)
    ys = np.linspace(ha.LAUNCH_GY - 0.5, gy1, 41)
    G = np.array([[x, y, 0.0] for x in xs for y in ys])
    Q = project(c["f"], c["cx"], c["cy"], c["R"], C, G)
    under = np.zeros(len(Q), bool)
    for b in ha.ui_boxes():
        under |= (Q[:, 0] >= b[0]) & (Q[:, 0] <= b[2]) & (Q[:, 1] >= b[1]) & (Q[:, 1] <= b[3])
    hidden = float(under.mean())
    # the pit's far rim (harvest_camera.pit_fit checks the camera's pan along y on it) below the black band
    rim = hc.rim_params(hc.load_camera())
    F = project(c["f"], c["cx"], c["cy"], c["R"], C,
                np.array([[x, gy1 + rim["e_top"], rim["h"]] for x in np.linspace(gx0, gx1, 9)]))
    far = bool(np.all(F[:, 1] >= y0 + FAR_RIM_MARGIN))
    return inside and far and hidden <= HIDDEN_MAX, hidden, np.round(P, 1).tolist()


def pit_cols(bounds):
    """Columns of the purchased area (x0, y0, x1, y1)."""
    return int(bounds[2]) - int(bounds[0])


def standard_notches(model, bounds, most=8, start=ZOOM_MAX):
    """The nearest view on the ladder from `start` (the zoom-out limit) that shows the whole pit: the most notches in."""
    best = 0
    for n in range(most + 1):
        if visible(model, ladder_zoom(n, start), bounds)[0]:
            best = n
    return best


def standard_view(model, bounds):
    """The view the job wheels to for this pit: NOTCHES_OUT notches out (zoom_out_view: 90, or the pit's own default
    zoom when that is farther), then the nearest view on that ladder that shows the whole pit. A pit opened past 90
    is never wheeled in (out would stop at 90, not where it started): its standard view is the zoom it opens at, and
    90 (the zoom-out limit after a turn in, e.g. harvest mode already open) is accepted as a second view (`also`)."""
    rows, cols = pit_rows(bounds), pit_cols(bounds)
    start = zoom_out_view(rows, cols)
    past = start > ZOOM_MAX + 1e-9
    n = 0 if past else standard_notches(model, bounds, start=start)
    Z = ladder_zoom(n, start)
    ok, hidden, corners = visible(model, Z, bounds)
    if not ok and n == 0:
        # the zoom-out limit is as far as the game goes: when the whole pit is on screen there, a little of it under a
        # UI panel is taken (all 25 plots, 40 x 30: 2.4% under the buttons at the bottom right; the aim and the pit fit
        # leave the panels out anyway)
        x0, y0, x1, y1 = view_box()
        on = all(x0 <= px <= x1 and y0 <= py <= y1 for px, py in corners)
        ok = on and hidden <= HIDDEN_MAX_LIMIT
    also = []
    if past:  # the zoom-out limit, where the wheel out ends once it has turned in since harvest mode opened
        also.append({"notches_in": 0, "zoom_dist": ZOOM_MAX, "key": zkey(ZOOM_MAX, rows),
                     "guard_camera": guard_camera(model, ZOOM_MAX, rows).tolist(),
                     "why": f"the zoom-out limit {ZOOM_MAX:.0f} (the wheel turned in since harvest mode opened at "
                            f"{start:.2f})"})
    ladder = [{"notches_in": k, "zoom_dist": ladder_zoom(k, start),
               "guard_camera": guard_camera(model, ladder_zoom(k, start), rows).tolist()}
              for k in range(9) if k != n]
    return {"notches_out": NOTCHES_OUT, "notches_in": n, "zoom_dist": Z, "rows": rows, "cols": cols,
            "key": zkey(Z, rows), "zoom_out": start, "opens_at": default_zoom(rows, cols),
            "wheel_at": list(WHEEL_AT), "bounds": list(bounds), "shows_pit": ok, "hidden_under_ui": hidden,
            "pit_corners_px": corners, "guard_camera": guard_camera(model, Z, rows).tolist(), "also": also,
            # the camera at every other view of the ladder (a wheel notch dropped or doubled) and the views also
            # accepted: the pit fit's starts
            "ladder": ladder + [{k: v for k, v in a_.items() if k != "why"} for a_ in also]}


def fitted_zoom(model, Z, C_fit, rows=None):
    """The ZoomDist a fitted camera (harvest_camera fit coordinates) is at, read on the harvest line about the view at
    ZoomDist Z: Z less its offset along the view axis over the line's kz. The pit fit moves the camera along that axis
    only, so this is all it measured."""
    a = hc.axis(hc.load_camera())
    along = float((np.asarray(C_fit, dtype=float) - guard_camera(model, Z, rows)) @ a)
    return Z - along / model["guard_line"]["kz"]


def match_view(model, view, C_fit):
    """Which accepted view (the standard one, then view['also']) a fitted camera is: (ok, message, details, the view
    dict it matched or None). The message is the standard view's guard when none matches."""
    rows = view["rows"]
    ok, msg, info = guard(model, view["zoom_dist"], C_fit, rows)
    if ok:
        return ok, msg, info, view
    for a_ in view.get("also") or []:
        ok2, msg2, info2 = guard(model, a_["zoom_dist"], C_fit, rows)
        if ok2:
            return True, f"{msg2}: {a_['why']}", info2, a_
    return False, msg, info, None


# How the game takes the wheel (data/raw/cpp2il, read 3 Dec): BaseGridMgr.UpdateMouseControls reads
# Input.mouseScrollDelta only when Time.time - its last wheel time > 0.1 s (the float at 0x18288AC4C), and a notch that
# arrives inside those 0.1 s is never read (Unity's scroll delta lasts one frame): 60 ms apart dropped notches (3 Dec
# 05:07-05:23), 400 ms never did. Each notch read starts BaseCamMgr._MoveToTargetZoom, a 0.1 s tween (len 0x3DCCCCCD);
# a notch during the tween multiplies its target, so nothing is lost there. So 180 ms apart (0.1 s plus 80 ms for a
# slow frame and the input's own jitter) and the view is still 0.1 s after the last notch.
WHEEL_GAP_MS = 180         # between wheel notches, the first try
WHEEL_SLOW_GAP_MS = 400    # the last retry after refused views (from the zoom-in limit: NOTCHES_OUT; main's gap)
WHEEL_SETTLE_MS = 400      # after the last notch: the 0.1 s tween, a frame, and margin


# The standard view's scenery guard: the desert and rocks outside the pit do not change (no wheat, no buildings), so
# crops of a frame known to be the standard view of a zoom are the view's fingerprint. Frames of that view match them
# at NCC 0.94-0.99 with no shift (3 Dec: 04:46, 05:10, 05:16, 05:19); a view off by dropped wheel notches at 0.13-0.38,
# shifted 30-110 px. Used when the wheat fit is refused (a field emptied by the last harvest is drawn bare).
SCENERY_BOXES = {"desertR": (1750, 250, 2150, 650), "desertL": (60, 300, 400, 700),
                 "rocksR": (1750, 1100, 2000, 1300), "rocksL": (60, 1180, 460, 1440)}
SCENERY_MIN_NCC = 0.85
SCENERY_MAX_SHIFT = 2      # px
SCENERY_EDGE = 4           # px: another window's scenery is read this far from its edges ...
SCENERY_MIN_WIDTH = 120    # ... and a box of which less than this is in it is left out
SCENERY_DIR = os.path.join(ROOT, "data", "ref", "standard-view")


def scenery_path(Z, name, rows=None):
    return os.path.join(SCENERY_DIR, f"{zkey(Z, rows)}-{name}.png")


def scenery_write(img, Z, rows=None):
    """Store the scenery crops of a frame known to be the standard view at ZoomDist Z (grey, lossless)."""
    import harvest_aim as ha
    from PIL import Image
    g = ha.gray(ha.load_rgb(img))
    os.makedirs(SCENERY_DIR, exist_ok=True)
    for name, (x0, y0, x1, y1) in SCENERY_BOXES.items():
        Image.fromarray(np.clip(g[y0:y1, x0:x1], 0, 255).astype(np.uint8)).save(scenery_path(Z, name, rows),
                                                                                 optimize=True)


def clear_box(box):
    """The part of a scenery box a window of another size can be compared on: what it shows of it, without the panels
    of either window (the reference's are in the stored crops, its own elsewhere in the frame). Each panel over it is cut
    off at the side that keeps the most. None when less than SCENERY_MIN_WIDTH a side is left."""
    for p in [*ha.UI_BOXES, *ha.ui_boxes()]:
        x0, y0, x1, y1 = box
        a, b, c, d = p[0] - SCENERY_EDGE, p[1] - SCENERY_EDGE, p[2] + SCENERY_EDGE, p[3] + SCENERY_EDGE
        if a < x1 and c > x0 and b < y1 and d > y0:
            cuts = [(x0, y0, min(x1, a), y1), (max(x0, c), y0, x1, y1), (x0, y0, x1, min(y1, b)), (x0, max(y0, d), x1, y1)]
            box = max(cuts, key=lambda q: (min(q[2] - q[0], q[3] - q[1]) >= SCENERY_MIN_WIDTH,
                                           max(0, q[2] - q[0]) * max(0, q[3] - q[1])))
    return box if box[2] - box[0] >= SCENERY_MIN_WIDTH and box[3] - box[1] >= SCENERY_MIN_WIDTH else None


def scenery_check(img, Z, rows=None):
    """Is this frame the standard view at ZoomDist Z (pit of `rows` rows), by its scenery? (ok, message, info); ok None
    when there is no reference for that view (the town grew: a new standard view)."""
    import harvest_aim as ha
    from PIL import Image
    if not all(os.path.exists(scenery_path(Z, n, rows)) for n in SCENERY_BOXES):
        return None, f"no scenery reference for {zkey(Z, rows)}", {}
    g = ha.gray(ha.load_rgb(img))
    info = {}
    vx0, _, vx1, _ = view_box()
    for name, (x0, y0, x1, y1) in SCENERY_BOXES.items():
        ref = np.asarray(Image.open(scenery_path(Z, name, rows)), dtype=float)
        box = (x0, y0, x1, y1) if gv.current().reference else clear_box(
            (max(x0, vx0 + SCENERY_EDGE), y0, min(x1, vx1 - SCENERY_EDGE), y1))
        if box is None:
            continue
        ref = ref[box[1] - y0:box[3] - y0, box[0] - x0:box[2] - x0]
        cur = g[box[1]:box[3], box[0]:box[2]].astype(float)
        dx, dy, _ = ha.phase_shift(ref, cur)
        info[name] = {"ncc": round(float(ha.ncc(ref, cur)), 3), "shift": [dx, dy]}
    if len(info) < 2:
        return None, f"{zkey(Z, rows)}'s scenery is outside this window's picture", {}
    ok = all(v["ncc"] >= SCENERY_MIN_NCC and max(abs(c) for c in v["shift"]) <= SCENERY_MAX_SHIFT
             for v in info.values())
    worst = min(info, key=lambda n: info[n]["ncc"])
    msg = (f"scenery {'matches' if ok else 'does not match'} the standard view {zkey(Z, rows)} (worst {worst}: NCC "
           f"{info[worst]['ncc']:.3f}, shift {info[worst]['shift']} px; limits {SCENERY_MIN_NCC}, "
           f"{SCENERY_MAX_SHIFT} px)")
    return ok, msg, info


def wheel_steps(view, settle_ms=WHEEL_SETTLE_MS, gap_ms=WHEEL_GAP_MS, notches_out=None):
    """The job's desktop steps to the standard view: the wheel at the screen centre, out to the limit (notches_out,
    default the view's NOTCHES_OUT), then in, gap_ms between notches (each wheel step waits gap_ms after its notch, so
    the first notch in comes gap_ms after the last one out)."""
    x, y = view["wheel_at"]
    n_out = view["notches_out"] if notches_out is None else int(notches_out)
    return ([["move", x, y, 50]] + [["wheel", x, y, -120, gap_ms]] * n_out
            + [["wheel", x, y, 120, gap_ms]] * view["notches_in"] + [["wait", max(0, settle_ms - gap_ms)]])


def quantisation(model, Z, bounds, step_x=1.0, step_a=5.0):
    """Over a grid of launches (launcher x every step_x tile, angles every step_a degrees): the aim error of the
    integer pixel cursor_target picks (|its angle - the plan|) and the angle one pixel turns the aim at that pixel."""
    cal = view_calib(model, Z, pit_rows(bounds))
    gx0, _, gx1, _ = bounds
    errs, per_px, dist = [], [], []
    for gx in np.arange(gx0 + 0.5, gx1 - 0.49, step_x):
        x = ha.gx_to_world(gx)
        for ang in np.arange(ha.AIM_MIN, ha.AIM_MAX + 1e-9, step_a):
            try:
                tg = ha.cursor_target(cal, x, float(ang), bounds)
            except ValueError:
                continue
            errs.append(abs(tg["angle_error"]))
            px = tg["px"]
            g = ha.to_grid(cal, [px, (px[0] + 1, px[1]), (px[0], px[1] + 1)])
            th = math.radians(ang)
            nrm = np.array([-math.sin(th), math.cos(th)])
            dpx = max(abs((g[1] - g[0]) @ nrm), abs((g[2] - g[0]) @ nrm))
            per_px.append(math.degrees(dpx / tg["dist_tiles"]))
            dist.append(tg["dist_tiles"])
    e, q, d = np.array(errs), np.array(per_px), np.array(dist)
    return {"launches": len(e), "pixel_error_max": float(e.max()), "pixel_error_rms": float(np.sqrt((e ** 2).mean())),
            "within_0.002": float((e <= ha.PIXEL_TOL).mean()), "pixel_error_p95": float(np.percentile(e, 95)),
            "pixel_error_p99": float(np.percentile(e, 99)), "deg_per_px_median": float(np.median(q)),
            "deg_per_px_max": float(q.max()), "aim_point_tiles_median": float(np.median(d)),
            "aim_point_tiles_min": float(d.min())}


def quarantine_path(log_path=None):
    """The quarantine log: next to the aim log in use (data/harvest-aim-quarantine.jsonl)."""
    return os.path.join(os.path.dirname(os.path.abspath(log_path or ha.AIM_LOG_PATH)), "harvest-aim-quarantine.jsonl")


def quarantine_limit(model, Z, rows=None):
    """The largest |aim error| (degrees) a harvest at the view of ZoomDist Z may log: QUAR_K x the view's
    leave-one-out max (at least QUAR_MIN), or for a view without two pairs QUAR_K x the error of zooms without pairs
    (QUAR_UNKNOWN when even that is unknown). Returns (limit, basis)."""
    v = (model.get("views") or {}).get(zkey(Z, rows)) or {}
    if v.get("loo_max") is not None:
        return max(QUAR_MIN, QUAR_K * v["loo_max"]), f"{QUAR_K:g} x the view's leave-one-out max {v['loo_max']:.4f}"
    nv = model.get("new_view_rms")
    if nv is not None:
        return max(QUAR_MIN, QUAR_K * nv), (f"{QUAR_K:g} x the leave-one-out RMS of zooms without pairs {nv:.4f} "
                                            "(this view has fewer than two pairs)")
    return QUAR_UNKNOWN, "no leave-one-out error known: the fixed limit"


def log_pair(rec, model=None, log_path=None):
    """Append a harvest's exact pair (one aim-log line, with "view" and "aim_error_deg") to the aim log, or to the
    quarantine log with the reason when its aim error is far above its view's (quarantine_limit): a mis-click, a missed
    notch, a stale save. The refit reads only the aim log. Returns (where: "log" | "quarantine", reason or None)."""
    log_path = log_path or ha.AIM_LOG_PATH
    Z = (rec.get("view") or {}).get("zoom_dist")
    rows = (rec.get("view") or {}).get("rows")
    err = rec.get("aim_error_deg")
    reason = None
    if Z is not None and err is not None:
        try:
            model = model or load_model()
        except (OSError, ValueError, KeyError):
            model = {}
        lim, basis = quarantine_limit(model, Z, rows)
        if not math.isfinite(err) or abs(err) > lim:
            reason = (f"aim error {err:+.4f} degrees is over the limit {lim:.4f} at view {zkey(Z, rows)} ({basis}): "
                      "kept out of the model")
    elif err is not None and not math.isfinite(err):
        reason = f"aim error {err} is not a number"
    path = quarantine_path(log_path) if reason else log_path
    line = {**rec, "quarantined": {"reason": reason}} if reason else rec
    with open(path, "a") as f:
        f.write(json.dumps(line) + "\n")
    if reason:
        print(f"PAIR QUARANTINED ({os.path.basename(path)}): {reason}", file=sys.stderr)
    return ("quarantine" if reason else "log"), reason


def _lines(path):
    try:
        with open(path) as f:
            return [json.loads(x) for x in f if x.strip()]
    except FileNotFoundError:
        return []


def _at_view(r, Z, rows=None):
    v = r.get("view") or {}
    return (v.get("zoom_dist") is not None and abs(v["zoom_dist"] - Z) < 1e-3
            and zkey(Z, v.get("rows")) == zkey(Z, rows))


def _wheeled_to(r, Z, rows=None):
    """Was this log line's harvest in the view at ZoomDist Z, whatever zoom its pixel was picked through (view_zoom: the
    view, when that was the fitted zoom)?"""
    v = r.get("view") or {}
    return _at_view({"view": {**v, "zoom_dist": v.get("view_zoom") or v.get("zoom_dist")}}, Z, rows)


def last_view(log_path=None):
    """The view of the last harvest that was logged (or quarantined): {"zoom_dist", "rows", "key", "bounds"}, the view
    the job wheeled to; bounds None for a line from before they were logged. None when no line has a view."""
    got = [(r.get("time") or "", k, r) for k, r in enumerate(_lines(log_path or ha.AIM_LOG_PATH)
                                                             + _lines(quarantine_path(log_path)))
           if (r.get("view") or {}).get("zoom_dist") is not None]
    if not got:
        return None
    v = max(got, key=lambda t: t[:2])[2]["view"]
    Z = v.get("view_zoom") or v["zoom_dist"]  # view_zoom: the pixel was picked through the fitted zoom (zoom_dist)
    return {"zoom_dist": Z, "rows": v.get("rows"), "key": zkey(Z, v.get("rows")), "bounds": v.get("bounds"),
            "notches_in": v.get("notches_in")}


def measured_view(model, bounds):
    """standard_view of a pit, with its pixel quantisation."""
    sv = standard_view(model, bounds)
    return {**sv, "quantisation": quantisation(model, sv["zoom_dist"], bounds)}


def current_aim_error(model=None, log_path=None, recent=5, view=None):
    """The script's current aim error at a town's view, for the layout search's scripted trap check: the larger of the
    model's leave-one-out RMS there and the RMS of the last `recent` harvests' measured errors at that view (the
    recorded angle minus the angle the job's pixel was to aim). view: standard_view(model, town_bounds), of the town the
    number is for; default the last harvested town's (last_view). Returns {"deg", "known", "uncalibrated", "loo_rms",
    "measured_rms", "measured", "quarantined_recent", "source", "view"}.

    "deg" is None (known False) when nothing says how good the aim is (no view, no leave-one-out error and no measured
    harvest) or when one of the view's recent harvests was quarantined: a caller treats None as unknown, the worst case,
    never as 0 (search_aim_error does). "uncalibrated": the view has no pair of its own yet."""
    model = model or load_model()
    view = view or last_view(log_path) or {}
    Z = view.get("zoom_dist")
    if Z is None:
        return {"deg": None, "known": False, "uncalibrated": True, "view": None,
                "source": "no view: no town given and no harvest logged"}
    rows = view.get("rows")
    if rows is None and view.get("bounds"):
        rows = pit_rows(view["bounds"])
    exp = expected_error(model, Z, rows)
    lines = _lines(log_path or ha.AIM_LOG_PATH)
    at = [r for r in lines if _wheeled_to(r, Z, rows) and r.get("aim_error_deg") is not None]
    meas = [float(r["aim_error_deg"]) for r in reversed(at)][:recent]
    # a quarantined harvest at this view since the oldest of those: the aim there is in doubt
    since = min((r.get("time") or "" for r in at[-recent:]), default="")
    quar = [r for r in _lines(quarantine_path(log_path)) if _wheeled_to(r, Z, rows) and (r.get("time") or "") >= since]
    mrms = float(np.sqrt(np.mean(np.square(meas)))) if meas else None
    cands = [v for v in (exp.get("loo_rms"), mrms) if v is not None]
    vd = (model.get("views") or {}).get(zkey(Z, rows)) or {}
    deg = max(cands) if cands and not quar else None
    if quar:
        src = (f"{len(quar)} recent harvest(s) at {zkey(Z, rows)} quarantined ({quar[-1]['quarantined']['reason']}): "
               "unknown until it is checked")
    elif deg is None:
        src = f"no leave-one-out error and no measured harvest at {zkey(Z, rows)}: unknown"
    else:
        src = f"max(leave-one-out RMS, RMS of the last harvests) at {zkey(Z, rows)}"
    return {"deg": deg, "known": deg is not None, "uncalibrated": not vd.get("pairs"),
            "loo_rms": exp.get("loo_rms"), "loo_source": exp.get("source"),
            "measured_rms": mrms, "measured": meas, "quarantined_recent": len(quar),
            "view": zkey(Z, rows), "notches_in": view.get("notches_in"), "source": src}


def search_aim_error(model=None, log_path=None, worst=SEARCH_WORST_DEG, view=None):
    """The aim error (degrees) the layout search's scripted check should assume at `view` (as current_aim_error):
    current_aim_error's when known, else `worst` (never 0). Returns (deg, current_aim_error's dict)."""
    try:
        e = current_aim_error(model, log_path, view=view)
    except (OSError, ValueError, KeyError) as ex:
        e = {"deg": None, "known": False, "source": f"the model could not be read: {ex}"}
    return (e["deg"] if e.get("deg") is not None else worst), e


# ------------------------------------------------------------------------------------------------ selftest

SELFTEST_PITS = {18: (8, 0, 24, 18), 30: (8, 0, 24, 30)}  # the town's pits of 2-3 December and of 4 December


def selftest():
    fails = 0

    def rep(ok, msg):
        nonlocal fails
        fails += not ok
        print(("PASS " if ok else "FAIL ") + msg)

    # the ladder: one notch is two 0.9 steps; 8 notches out from the zoom-in limit reach the zoom-out limit
    rep(abs(ladder_zoom(2) - 90 * 0.81 ** 2) < 1e-9 and ladder_zoom(30) == ZOOM_MIN,
        f"ladder: 2 notches in from 90 is {ladder_zoom(2):.3f}; far in clamps at {ZOOM_MIN}")
    z, n = ZOOM_MIN, 0
    while z < ZOOM_MAX:
        z, n = min(ZOOM_MAX, z / NOTCH), n + 1
    rep(n <= NOTCHES_OUT, f"{n} notches out reach the zoom-out limit from the zoom-in limit (the job turns "
                          f"{NOTCHES_OUT})")
    rep(abs(default_zoom(18) - 56.626) < 0.01, f"default zoom of an 18-row pit {default_zoom(18):.3f} (frames: "
                                               "56.47-56.65)")
    # harvest mode opens at the pit's default zoom, unclamped (RunEnterWorkerMode): past the zoom-out limit only for 30
    # rows (the 19:05 town: 16 x 30, 92.99; all 25 plots 40 x 30 the same, the rows deciding over 0.5625 x 40)
    rep(abs(zoom_out_view(30, 16) - 92.9937) < 1e-3 and zoom_out_view(30, 40) == zoom_out_view(30, 16)
        and zoom_out_view(24, 40) == ZOOM_MAX and zoom_out_view(24, 16) == ZOOM_MAX,
        f"zoom-out view: 30 rows {zoom_out_view(30, 16):.3f} (16 or 40 columns), 24 rows {zoom_out_view(24, 16):.0f}")
    model = load_model()
    v30 = standard_view(model, (8, 0, 24, 30))
    v24 = standard_view(model, (8, 0, 24, 24))
    rep(v30["key"] == "Z92.99-R30" and v30["notches_in"] == 0 and [a_["key"] for a_ in v30["also"]] == ["Z90.00-R30"]
        and v24["key"] == "Z72.90-R24" and not v24["also"],
        f"standard views: 30 rows {v30['key']} (also {[a_['key'] for a_ in v30['also']]}), 24 rows {v24['key']}")
    C90 = guard_camera(model, ZOOM_MAX, 30)
    m0, m1 = match_view(model, v30, v30["guard_camera"]), match_view(model, v30, C90)
    m2 = match_view(model, v30, guard_camera(model, ZOOM_MAX * NOTCH, 30))
    rep(m0[0] and m0[3] is v30 and m1[0] and m1[3] is v30["also"][0] and not m2[0],
        "match_view: the 30-row frame at 92.99 is the standard view, at 90 the view also accepted, a notch in neither")
    # the model against the logged pairs: fitted residuals and leave-one-out per view, as stored
    for v, d in model["views"].items():
        rep(d["status"] == "ok", f"view {v}: {d['pairs']} pairs fitted within {d['fit_max']:.4f} degrees"
            + (f", leave-one-out RMS {d['loo_rms']:.4f}" if d.get("loo_rms") is not None else ""))
    # the model's homography and its ray cast agree (view_calib is what the job aims with)
    c = model["camera"]
    st = standard_view(model, SELFTEST_PITS[18])
    cal = view_calib(model, st["zoom_dist"])
    P = np.array([[400.0, 1200.0], [1280.0, 789.0], [2200.0, 300.0]])
    g1 = ha.to_grid(cal, P)
    g2 = ground(c["f"], c["cx"], c["cy"], c["R"], view_camera(model, st["zoom_dist"]), P)
    rep(np.abs(g1 - g2).max() < 1e-9, "the view's homography equals the model's ray cast")
    # the guard: the standard view passes, one notch off or a pan of 0.2 tile fails
    C = guard_camera(model, st["zoom_dist"])
    a = hc.axis(hc.load_camera())
    ok0 = guard(model, st["zoom_dist"], C)[0]
    ok1 = guard(model, st["zoom_dist"], guard_camera(model, st["zoom_dist"] / NOTCH))[0]
    ok2 = guard(model, st["zoom_dist"], C + 0.2 * np.cross(a, [0, 0, 1]) / np.linalg.norm(np.cross(a, [0, 0, 1])))[0]
    rep(ok0 and not ok1 and not ok2, "guard: the standard view passes, one notch off and a 0.2-tile pan fail")
    # the guard line fits the frames it was made from
    gl = model["guard_line"]
    rep(gl["max_across"] < GUARD_PAN / 2 and gl["max_along"] < GUARD_ZOOM / 2,
        f"guard line: {gl['frames']} frames within {gl['max_across']:.3f} across and {gl['max_along']:.3f} along")
    # the standard view shows the pit and the job's steps reach it
    sv = st
    rep(sv["notches_in"] == 2 and sv["shows_pit"],
        f"standard view for pit {st['bounds']}: {sv['notches_in']} notches in (ZoomDist {sv['zoom_dist']:.2f}), "
        f"{sv['hidden_under_ui'] * 100:.1f}% of the pit under a UI panel")
    steps = wheel_steps(sv)
    rep(sum(1 for s in steps if s[0] == "wheel" and s[3] < 0) == NOTCHES_OUT
        and sum(1 for s in steps if s[0] == "wheel" and s[3] > 0) == sv["notches_in"], "wheel steps: out, then in")
    # the 15:26 preview dots: the refit maps them exactly as the aim read does (#54: the preview's radial scale
    # undone, then the ray cast), and the stored model is that refit, so it reads the dots it was fitted on unchanged
    cal15 = view_calib(model, None)
    obs = load_obs()
    dev = max(float(np.abs(Problem.dot_ground(c, np.array(d["px"])) - ha.preview_to_grid(cal15, d["px"])).max())
              for d in obs["dots"].values())
    raw = max(float(np.abs(Problem.dot_ground(c, np.array(d["px"]))
                           - ha.to_grid(cal15, np.array(d["px"], dtype=float))).max()) for d in obs["dots"].values())
    rep(dev < 1e-9 and raw > 1e-3, f"the refit's 15:26 dots on the ground equal the aim read's (preview_to_grid) "
        f"within {dev:.1e} tile; without the preview's scale they would sit up to {raw:.3f} tile off")
    stored = {r["launch"] for r in model["pair_residuals_deg"]}
    pairs = [pr for pr in log_pairs() if pr["launch"] in stored]  # the model's own pairs (the log only grows)
    pb = Problem(pairs, obs)
    q = pb.unpack(pb.solve(pairs))
    moved = {"C1526": float(np.linalg.norm(q["C1526"] - np.asarray(c["C1526"]))),
             "S": float(np.linalg.norm(q["S"] - np.asarray(c["S"]))),
             "pp": float(math.hypot(q["cx"] - c["cx"], q["cy"] - c["cy"]))}
    rep(len(pairs) == len(stored) and moved["C1526"] < 1e-3 and moved["S"] < 1e-3 and moved["pp"] < 0.01,
        f"refit on the stored model's {len(pairs)} pairs and the 15:26 dots gives the stored cameras: C1526 within "
        f"{moved['C1526']:.1e} tile, S within {moved['S']:.1e}, principal point within {moved['pp']:.1e} px"
        + ("" if len(pairs) == len(stored) else f" ({len(stored) - len(pairs)} of the model's pairs are no longer "
           "pairs in the aim log (excluded since?): the model is stale, refit it"))
    e = current_aim_error(model, view=st)
    rep(e["deg"] is not None and e["view"] == st["key"], f"current aim error {e['deg']} degrees ({e['loo_source']}; measured {e['measured']})")
    # the pit's rows pan the camera (RunEnterWorkerMode): half a tile a row, along grid y only; the 18-row pit is the
    # model's own (its key unchanged); the grown 16 x 24 pit's standard view is a notch nearer than its zoom-out limit;
    # all 25 plots still get a view (the zoom-out limit, a little under the UI)
    d = view_camera(model, 59.049, 24) - view_camera(model, 59.049, 18)
    dg = guard_camera(model, 59.049, 24) - guard_camera(model, 59.049)
    rep(abs(d[1] - 3.0) < 1e-9 and abs(d[0]) + abs(d[2]) < 1e-12 and np.allclose(d, dg),
        f"6 more rows move the view and guard cameras {d[1]:.3f} tiles along grid y, nothing else")
    rep(zkey(59.049) == zkey(59.049, 18) == "Z59.05" and zkey(72.9, 24) == "Z72.90-R24",
        "view keys: the 18-row pit keeps its names, another pit's carry its rows")
    sg = standard_view(model, (8, 0, 24, 24))
    s25 = standard_view(model, (0, 0, 40, 30))
    s1 = standard_view(model, (8, 0, 16, 6))
    rep(sg["notches_in"] == 1 and sg["shows_pit"] and s25["shows_pit"] and s25["notches_in"] == 0 and s1["shows_pit"],
        f"standard views: 16 x 24 pit {sg['key']}, all 25 plots {s25['key']} ({s25['hidden_under_ui'] * 100:.1f}% "
        f"under the UI), one plot {s1['key']}")
    for name, ok, msg in _safety_tests(model):
        rep(ok, f"{name}: {msg}")
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return fails == 0


def _safety_tests(model):
    """The write guards, the atomic write, the quarantine and the unknown aim error, on copies in a temp folder (the
    real data files are never touched). Yields (name, ok, message)."""
    import copy
    import shutil
    global MODEL_PATH
    tmp = tempfile.mkdtemp(prefix="bxp-model-selftest-")
    old_model, old_log = MODEL_PATH, ha.AIM_LOG_PATH
    real = {p: open(p, "rb").read() for p in (MODEL_PATH, ha.AIM_LOG_PATH)}
    try:
        # atomic write: a dump that fails half-way leaves the old file whole and no temp file behind
        p = os.path.join(tmp, "m.json")
        write_json_atomic(p, {"a": 1})
        os.chmod(p, 0o640)
        try:
            write_json_atomic(p, {"a": 2, "b": object()})
            raised = False
        except TypeError:
            raised = True
        left = sorted(os.listdir(tmp))
        yield ("atomic write", raised and json.load(open(p)) == {"a": 1} and left == ["m.json"],
               f"a failed dump raised {raised}, the file still reads {json.load(open(p))}, folder {left}")
        write_json_atomic(p, {"a": 3})
        yield ("atomic write", json.load(open(p)) == {"a": 3} and os.stat(p).st_mode & 0o777 == 0o640
               and sorted(os.listdir(tmp)) == ["m.json"], "a good write replaces the file and keeps its mode")

        # unknown aim error: None (never 0), and the search assumes the worst case
        st, st30 = (standard_view(model, SELFTEST_PITS[n]) for n in (18, 30))
        bare = {"camera": model["camera"], "views": {}, "new_view_rms": None}
        empty_log = os.path.join(tmp, "empty.jsonl")
        open(empty_log, "w").close()
        e = current_aim_error(bare, empty_log, view=st)
        d, _ = search_aim_error(bare, empty_log, view=st)
        yield ("unknown aim error", e["deg"] is None and not e["known"] and e["uncalibrated"] and d == SEARCH_WORST_DEG,
               f"no pairs, no measured harvest: deg {e['deg']}, the search assumes {d}")
        e = current_aim_error(bare, empty_log)
        d, _ = search_aim_error(bare, empty_log)
        yield ("unknown aim error", e["deg"] is None and d == SEARCH_WORST_DEG,
               f"no town given, no harvest logged: deg {e['deg']}, the search assumes {d}")
        d, e = search_aim_error(None, os.path.join(tmp, "missing.jsonl"))
        yield ("unknown aim error", d > 0, f"no aim log at all: the search assumes {d} ({e['source']})")

        # quarantine limits: tight at a view with pairs, wide at a new one
        lim_d, _ = quarantine_limit(model, 56.63)
        # the standard view without pairs (the live model may have some by now: drop them from a copy)
        nopairs = {**model, "views": {k: v for k, v in (model.get("views") or {}).items()
                                      if k != st["key"]}}
        lim_n, _ = quarantine_limit(nopairs, st["zoom_dist"], st["rows"])
        yield ("quarantine limit", QUAR_MIN <= lim_d < 0.1 and lim_d < lim_n <= QUAR_UNKNOWN,
               f"default view {lim_d:.3f} degrees, the standard view without pairs {lim_n:.3f}")
        qlog = os.path.join(tmp, "q-aim.jsonl")
        Z = st["zoom_dist"]
        where1, _ = log_pair({"time": "2026-12-03 10:00", "view": {"zoom_dist": Z}, "aim_error_deg": 0.004}, model, qlog)
        where2, why = log_pair({"time": "2026-12-03 10:05", "view": {"zoom_dist": Z}, "aim_error_deg": 2.0}, model, qlog)
        e = current_aim_error(model, qlog)
        yield ("quarantine", where1 == "log" and where2 == "quarantine" and len(_lines(qlog)) == 1
               and len(_lines(quarantine_path(qlog))) == 1 and e["deg"] is None and e["quarantined_recent"] == 1,
               f"a 0.004 pair logged, a 2.0 pair quarantined ({why}); aim error then {e['deg']}")
        log_pair({"time": "2026-12-03 10:10", "view": {"zoom_dist": Z}, "aim_error_deg": 0.003}, model, qlog)
        e = current_aim_error(model, qlog, recent=1)
        yield ("quarantine", e["deg"] is not None and e["quarantined_recent"] == 0,
               f"a clean harvest after it, recent=1: aim error {e['deg']} again")

        # each town's own view: the 18-row pit's and the 30-row pit's, whatever else is logged
        vlog = os.path.join(tmp, "views", "v-aim.jsonl")  # its own folder: the quarantine log is per folder
        os.makedirs(os.path.dirname(vlog))
        for t, v, err in (("10:00", st, 0.004), ("10:05", st30, 0.02), ("10:10", st, 0.006)):
            log_pair({"time": "2026-12-03 " + t, "aim_error_deg": err, "view": {"zoom_dist": v["zoom_dist"],
                     "rows": v["rows"], "bounds": v["bounds"]}}, model, vlog)
        e18, e30 = current_aim_error(model, vlog, view=st), current_aim_error(model, vlog, view=st30)
        none = last_view(vlog + ".missing")
        yield ("each town's view", (st["key"], st30["key"]) == ("Z59.05", "Z92.99-R30")
               and (e18["view"], e18["measured"]) == ("Z59.05", [0.006, 0.004]) and e18["known"]
               and (e30["view"], e30["measured"]) == ("Z92.99-R30", [0.02]),
               f"aim error: 18 rows {e18['view']} {e18['measured']}, 30 rows {e30['view']} {e30['measured']}")
        s18, s30 = (search_aim_error(model, vlog, view=v)[1]["view"] for v in (st, st30))
        yield ("each town's view", (s18, s30) == ("Z59.05", "Z92.99-R30"), f"the search's: {s18}, {s30}")
        last = [last_view(vlog)["key"]]
        fitted = {"zoom_dist": 92.5, "rows": 30, "view_zoom": st30["zoom_dist"], "bounds": st30["bounds"]}
        log_pair({"time": "2026-12-03 10:12", "aim_error_deg": 0.03, "view": fitted}, model, vlog)
        ef = current_aim_error(model, vlog)
        # a quarantined harvest counts as the last one too, and a pixel picked through a fitted zoom is the view's
        log_pair({"time": "2026-12-03 10:15", "aim_error_deg": 2.0, "view": fitted}, model, vlog)
        eq = current_aim_error(model, vlog)
        last.append(eq["view"])
        yield ("each town's view", (ef["view"], ef["measured"], ef["known"]) == ("Z92.99-R30", [0.03, 0.02], True)
               and (eq["deg"], eq["quarantined_recent"]) == (None, 1),
               f"harvests aimed through a fitted zoom count at their view: {ef['measured']}; quarantined: {eq['deg']}")
        yield ("each town's view", last == ["Z59.05", "Z92.99-R30"] and none is None,
               f"no town given: the last harvested one's, {last}")

        # the refit's write guard, on copies of the model and the aim log
        MODEL_PATH = os.path.join(tmp, "model.json")
        ha.AIM_LOG_PATH = os.path.join(tmp, "aim.jsonl")
        shutil.copyfile(old_model, MODEL_PATH)
        shutil.copyfile(old_log, ha.AIM_LOG_PATH)
        cal = view_calib(model, Z)
        gx = (st["bounds"][0] + st["bounds"][2]) / 2
        px = [int(round(v)) for v in ha.to_px(cal, gx + 6 * math.cos(math.radians(70)),
                                               ha.LAUNCH_GY + 6 * math.sin(math.radians(70)))]
        g = ha.to_grid(cal, [px])[0]
        true_ang = math.degrees(math.atan2(g[1] - ha.LAUNCH_GY, g[0] - gx))

        def add(angle):
            with open(ha.AIM_LOG_PATH, "a") as f:
                f.write(json.dumps({"launch": f"selftest-{angle:.3f}", "cursor": px, "camera_ok": True,
                                    "camera": [0, 0, 0], "view": {"zoom_dist": Z},
                                    "recorded": {"x_world": ha.gx_to_world(gx), "angle": angle}}) + "\n")
        before = open(MODEL_PATH, "rb").read()
        add(true_ang + 0.6)
        r = refit(write=True, quiet=True, loo=False, view=st)
        yield ("refit write guard", not r["written"] and r.get("refused") and open(MODEL_PATH, "rb").read() == before,
               f"a pair 0.6 degrees off at the standard view: refused ({r.get('refused')}), model kept")
        r = refit(write=True, quiet=True, loo=False, force=True, view=st)
        forced = r["written"] and json.load(open(MODEL_PATH))["pairs"] == r["pairs"]
        shutil.copyfile(old_model, MODEL_PATH)
        shutil.copyfile(old_log, ha.AIM_LOG_PATH)
        add(true_ang)
        r = refit(write=True, quiet=True, loo=False, view=st)
        g2 = r["write_guard"]
        yield ("refit write guard", forced and r["written"] and not r.get("refused")
               and g2.get("aim_shift_deg", 1) < AIM_SHIFT_MAX,
               f"--force writes past it; an exact pair at the standard view is written (aim shift "
               f"{g2.get('aim_shift_deg', float('nan')):.4f} degrees, camera moved {g2.get('camera_moved_tiles', float('nan')):.4f} tile)")
        bad = copy.deepcopy(json.load(open(MODEL_PATH)))
        bad["camera"]["S"][0] += 0.5
        w = write_guard(json.load(open(MODEL_PATH)), bad, st)
        yield ("refit write guard", bool(w["refuse"]) and w["aim_shift_deg"] > AIM_SHIFT_MAX,
               f"a camera moved 0.5 tile: aim shift {w['aim_shift_deg']:.3f} degrees, refused")

        # ... at the view of the town harvested, both sizes: a model that keeps the one view and turns the other
        good = json.load(open(MODEL_PATH))
        for keep, turn in ((st, st30), (st30, st)):
            bad = copy.deepcopy(good)
            bad["camera"]["kz"] += 0.1
            # C = S - kz Z a (view_camera): S moved with kz, so the camera at keep's zoom stays where it was
            bad["camera"]["S"] = [s_ + 0.1 * keep["zoom_dist"] * a_
                                  for s_, a_ in zip(good["camera"]["S"], good["camera"]["R"][2])]
            wk, wt = write_guard(good, bad, keep), write_guard(good, bad, turn)
            yield ("refit write guard", not wk["refuse"] and wk["aim_shift_deg"] < 1e-6 and bool(wt["refuse"])
                   and (wk["view"], wt["view"]) == (keep["key"], turn["key"]),
                   f"a model that turns the aim at {turn['key']} by {wt['aim_shift_deg']:.3f} degrees and at "
                   f"{keep['key']} by {wk['aim_shift_deg']:.3f}: refused for that town only")
            bad = copy.deepcopy(good)
            bad["views"][turn["key"]] = {"pairs": 2, "fit_max": 2 * RESID_MAX, "status": "check"}
            bad["views"].pop(keep["key"], None)
            wk, wt = write_guard(good, bad, keep), write_guard(good, bad, turn)
            yield ("refit write guard", not wk["refuse"] and len(wt["refuse"]) == 1 and turn["key"] in wt["refuse"][0],
                   f"pairs at {turn['key']} that fit badly: refused for that town only ({wt['refuse']})")
        # the pixel picked through a fitted zoom: that zoom is checked too
        bad = copy.deepcopy(good)
        bad["camera"]["kz"] += 0.1
        bad["camera"]["S"] = [s_ + 0.1 * st30["zoom_dist"] * a_ for s_, a_ in zip(good["camera"]["S"],
                                                                                good["camera"]["R"][2])]
        wa = write_guard(good, bad, {**st30, "aim_zoom": 90.0})
        yield ("refit write guard", bool(wa["refuse"]) and wa["aim_shift_deg"] > AIM_SHIFT_MAX,
               f"a model that turns the aim at the fitted zoom by {wa['aim_shift_deg']:.3f} degrees: refused")
        w = write_guard(good, good, {"zoom_dist": st30["zoom_dist"], "rows": 30, "bounds": None})
        w0 = write_guard({}, good, None)
        yield ("refit write guard", bool(w["refuse"]) and bool(write_guard(good, good, None)["refuse"])
               and not w0["refuse"], "a view whose pit is not known: refused; the first model: written")
    finally:
        MODEL_PATH, ha.AIM_LOG_PATH = old_model, old_log
        shutil.rmtree(tmp, ignore_errors=True)
        for p, data in real.items():
            if open(p, "rb").read() != data:
                yield ("real files untouched", False, f"{p} changed")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("refit")
    r.add_argument("--write", action="store_true")
    r.add_argument("--force", action="store_true", help="write even when the write guard refuses")
    s = sub.add_parser("standard", help="the standard view of a pit, with its pixel quantisation")
    s.add_argument("bounds", nargs=4, type=int, help="gx0 gy0 gx1 gy1 (harvest_aim.town_bounds)")
    rp = sub.add_parser("report")
    rp.add_argument("--json", action="store_true")
    for q in (r, rp):
        q.add_argument("--bounds", nargs=4, type=int, metavar=("GX0", "GY0", "GX1", "GY1"),
                       help="the town's pit (harvest_aim.town_bounds); default the last logged harvest's")
    sub.add_parser("selftest")
    a = ap.parse_args()
    if a.cmd == "refit":
        r = refit(a.write, force=a.force, view=standard_view(load_model(), tuple(a.bounds)) if a.bounds else None)
        if r.get("refused"):
            sys.exit(2)
    elif a.cmd == "standard":
        print(json.dumps(measured_view(load_model(), tuple(a.bounds)), indent=1))
    elif a.cmd == "report":
        m = load_model()
        bounds = a.bounds or (last_view() or {}).get("bounds")
        st = measured_view(m, tuple(bounds)) if bounds else None
        e = current_aim_error(m, view=st)
        out = {"standard": st, "current_aim_error": e, "views": m["views"]}
        if a.json:
            print(json.dumps(out, indent=1))
            return
        if st is None:
            print(f"standard view {e.get('view')}: the last harvest's line has no pit bounds (--bounds gives its "
                  "quantisation)")
        else:
            q = st["quantisation"]
            print(f"standard view: {st['notches_out']} notches out, {st['notches_in']} in (ZoomDist "
                  f"{st['zoom_dist']:.3f}), pit {st['bounds']}")
            print(f"pixel quantisation over {q['launches']} launches: {q['within_0.002'] * 100:.0f}% within 0.002 "
                  f"degrees, 95% within {q['pixel_error_p95']:.4f}, 99% within {q['pixel_error_p99']:.4f}, all within "
                  f"{q['pixel_error_max']:.4f} (RMS {q['pixel_error_rms']:.4f}); one pixel turns the aim "
                  f"{q['deg_per_px_median']:.3f} "
                  f"degrees at the median aim point ({q['aim_point_tiles_median']:.1f} tiles out), "
                  f"{q['deg_per_px_max']:.3f} at most")
        print("current aim error: " + (f"{e['deg']:.4f} degrees" if e["deg"] is not None else "UNKNOWN (the "
              f"search assumes {SEARCH_WORST_DEG})") + f" ({e['source']}; {e.get('loo_source')}; measured at this "
              f"view: {e.get('measured')})" + ("; UNCALIBRATED: no pair at this view yet" if e.get("uncalibrated")
                                                else ""))
    elif a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)


if __name__ == "__main__":
    main()
