#!/usr/bin/env python3
"""The harvest camera, fitted from every frame: where the camera is (any zoom, any pan), found from the town's wheat
fields, so the harvest job aims at whatever view the game opens with.

Usage:
    python3 tools/harvest_camera.py fit IMAGE (--plan PLAN.json | --save SAVE.yankai) [--json] [--overlay OUT.png]
    python3 tools/harvest_camera.py calibrate [--write]   # the global camera (focal length, tilt, wheat height)
    python3 tools/harvest_camera.py town-fit IMAGE --save SAVE.yankai [--init x,y,z]   # from the buildings instead
    python3 tools/harvest_camera.py town-learn IMAGE --save SAVE.yankai [--camera x,y,z] [--only-new]
    python3 tools/harvest_camera.py pit-fit IMAGE --save SAVE.yankai     # from the pit's rim alone (the job's fit)
    python3 tools/harvest_camera.py rim-calibrate [--write]              # the rim's height and margins
    python3 tools/harvest_camera.py selftest | selftest-pit [--towns a,b]

The harvest job decides the view from the pit's rim (pit_fit, "the pit fit" below): it needs nothing but the purchased
plots, so it works for any town. The wheat fit and the town fit below came first; the job keeps the town fit as a
cross-check only.

The model (notes/harvest-aim.md, "The camera"). The game raycasts the cursor onto a ground plane with a perspective
camera (CamMgr.GetWorldPos), so a camera pose is the whole story: pixel = K R (X - C), X = (grid x, grid y, height)
in tile units, K the focal length f and the principal point (the game window's centre, 1280, 789 on the monitor
shot), R the camera's fixed tilt. Zoom and pan only move the camera centre C: the 12 wheel frames of 2 December
(shots/inventory/z1-6, u1-6) fit cameras on one straight line along the optical axis (0.01 tile off it), and the
harvest frames of 17:29 and 17:40 sit on that line too.

Each frame: the wheat fields of the save (bright gold 2 x 2 squares, the only big gold squares in the pit) are drawn
from a candidate camera and matched to the frame's gold mask (normalised cross-correlation); a coarse search along the
zoom axis with an FFT search for the pan, then a Nelder-Mead fit of C. A fit is accepted only when the match is good,
at least MIN_FIELDS fields are in view, and each field, fitted on its own, sits within FIELD_TOL_PX of where the
camera puts it. When it is refused (a field emptied by the last harvest drawn bare, Dense Wheat it does not draw),
the town fit (town_fit) finds the camera from every building, boulder and free cell of the save instead.

From the frame's camera to the aim: the 15:26 calibration (data/harvest-calib.json, refined on exact pairs) stays
the reference, and the model only carries it to the new camera: H_frame = M(C) M(C_base)^-1 H_calib, where M(C) is
the model's ground-plane homography at camera C. At the 15:26 camera that is H_calib exactly. An exact pair taken at
another camera is logged with its C, and the refit (tools/harvest_aim.refit) fits the grid-space correction through
the same transfer, so the exact-pair refinement keeps working on top.

The global camera (data/harvest-camera.json, `calibrate`): f with the principal point at the window centre, R and
C_base from the 15:26 calibration (least squares), then the wheat fields' height above the aim plane and their inset
from the tile edges from the 15:26 frame (fixture cam_hv1), whose camera is known. Kept fixed afterwards.
"""
import argparse
import json
import math
import os
import sys

import numpy as np
import game_view as gv  # tools/game_view.py
from PIL import Image
from scipy import ndimage, optimize
from scipy.spatial.transform import Rotation

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paths  # noqa: E402  (tools/paths.py)
CAMERA_PATH = os.path.join(ROOT, "data", "harvest-camera.json")
FIX_DIR = os.path.join(ROOT, "data", "fixtures", "harvest")
PP = (1280.0, 789.0)        # the game window (2560 x 1440 from y 69 of the monitor shot): its centre
SC = 2                      # the coarse search and the per-field check run at half resolution, the final fit at full
HINT_MAX = 3.0              # tiles: a fit started from a hint camera must end this close to it (else: the sweep)
COARSE_SC = 4               # the zoom sweep's start point at a quarter (then refined at half, then full)
# Screen areas with no ground to see: the black band above the game window and the UI panels.
MASK_BOXES = [(0, 0, 2560, 69), (30, 50, 570, 310), (1470, 50, 2560, 190), (1880, 1220, 2560, 1509)]


def mask_boxes():
    """MASK_BOXES for the window of the last frame read (game_view.current): its panels where they are in its canonical
    picture, and the sides a window narrower than 16:9 does not show."""
    v = gv.current()
    if v.reference:
        return MASK_BOXES
    x0, _, x1, _ = v.visible_box()
    out = [MASK_BOXES[0]] + [v.ui_box(b) for b in MASK_BOXES[1:]]
    out += [(0, 0, x0, 1509), (x1, 0, 2560, 1509)] if x0 > 0 else []
    return [(max(0, a), max(0, b), min(2560, c), min(1509, d)) for a, b, c, d in out if c > 0 and a < 2560]
MIN_NCC = 0.35              # the fits of 2 December score 0.49-0.62 (a wrong camera: below 0.15)
MIN_FIELDS = 3              # wheat fields at least VIS_MIN in view
VIS_MIN = 0.9
FIELD_TOL_PX = 4.0          # each field fitted alone must sit within max(FIELD_TOL_PX, FIELD_TOL_TILE tile) (monitor
FIELD_TOL_TILE = 0.05       # pixels) of where the camera puts it: about 4 px at the 15:26 zoom, 7 px two notches in
VIS_PART = 0.3              # a field this much in view counts towards MIN_FIELDS (its shift is checked from VIS_MIN)
MIN_FULL = 2                # and at least this many fields wholly checked
CAMERA_SAME = 0.3          # tiles: a camera this close to the 15:26 one counts as that camera (for the expected error)
CZ_RANGE = (8.0, 120.0)     # a plausible camera height (tiles); 15:26 is 35, the farthest zoom of 2 December 61


# ------------------------------------------------------------------------------------------------ geometry

def load_camera(path=None):
    c = json.load(open(path or CAMERA_PATH))
    c["R"] = np.array(c["R"], dtype=float)
    c["C_base"] = np.array(c["C_base"], dtype=float)
    return c


def kmat(cam):
    return np.array([[cam["f"], 0, cam["cx"]], [0, cam["f"], cam["cy"]], [0, 0, 1.0]])


def plane_h(cam, C, z=0.0):
    """Homography (grid x, grid y, 1) -> pixel of the plane at height z, camera centre C."""
    R = cam["R"]
    t = R @ (np.array([0.0, 0.0, z]) - np.asarray(C, dtype=float))
    return kmat(cam) @ np.c_[R[:, 0], R[:, 1], t]


def project(cam, C, X):
    X = np.atleast_2d(np.asarray(X, dtype=float))
    v = (kmat(cam) @ (cam["R"] @ (X - np.asarray(C, dtype=float)).T)).T
    return v[:, :2] / v[:, 2:3]


def transfer(cam, C):
    """Pixel at the base camera -> pixel at camera C, through the aim plane."""
    return plane_h(cam, C) @ np.linalg.inv(plane_h(cam, cam["C_base"]))


def frame_h(cam, C, H_ref):
    """The aim homography at camera C from the reference one (the 15:26 calibration's H)."""
    return transfer(cam, C) @ np.asarray(H_ref, dtype=float)


def axis(cam):
    """Unit vector the camera looks along (the zoom moves the camera along it)."""
    return cam["R"][2]


# ------------------------------------------------------------------------------------------------ wheat fields

def wheat_from_save(root, ripe=False, bare=None):
    """Bottom-left tiles of the built wheat fields (kNormal) of a parsed save. ripe: only the fields that hold wheat
    (HeldResources kWheat > 0). An empty field can be drawn bare, with no gold to fit: field (22, 2) at 05:10 on
    3 Dec, emptied at 04:46, made the fit wander. But not always: (22, 0) at 05:16 held 0 and was drawn gold. So it
    is a hint for a second try, never a filter on the first. bare: a list that gets the empty fields (any ripe)."""
    import save_layout
    from enums import BUILDING_STATE
    out = []
    for b in save_layout.buildings(root):
        t = b["Type"]
        if not (0 <= int(t) < len(save_layout.BUILDING_TYPE)) or save_layout.BUILDING_TYPE[int(t)] != "kWheatField":
            continue
        st = b.get("CurState")
        if st is not None and BUILDING_STATE[int(st)] != "kNormal":
            continue
        x, y, _ = save_layout.grid_pos(b)
        held = ((b.get("HeldResources") or {}).get("Num") or {}).get("$array") or []
        if len(held) > 1 and int(held[1]) <= 0:
            if bare is not None:
                bare.append((int(x), int(y)))
            if ripe:
                continue
        out.append((int(x), int(y)))
    return sorted(out)


def wheat_from_plan(plan):
    """Wheat fields of a plan file (its final positions, built ones only)."""
    d = json.load(open(plan)) if isinstance(plan, str) else plan
    out = []
    for e in d.get("final", []):
        if e.get("type") == "kWheatField" and not e.get("planned") and e.get("state", "kNormal") == "kNormal":
            out.append((int(e["pos"][0]), int(e["pos"][1])))
    if not out and "buildings" in d:  # a decoded save (data/save.json)
        for b in d["buildings"]:
            if b.get("type") == "kWheatField" and b.get("state", "kNormal") == "kNormal":
                out.append((int(b["x"]), int(b["y"])))
    return sorted(out)


# ------------------------------------------------------------------------------------------------ the gold mask

def _scale(gm):
    """The map's downscale factor (1 = monitor pixels), from its width."""
    return max(1, round(2560 / gm.shape[1]))


def load_frame(img):
    """RGB float array of a frame (path, PNG/JPEG bytes or array)."""
    if isinstance(img, np.ndarray):
        a = img.astype(float)
    else:
        import harvest_aim as ha  # imported here: harvest_aim imports this module where it needs it
        a = np.asarray(ha.frame(img).world).astype(float)  # any window: its picture as a canonical capture
    return a


def gold_map(img, sc=SC):
    """Map of wheat gold at 1/sc resolution (fraction of gold pixels, lightly blurred), UI and black band zeroed."""
    a = img if isinstance(img, np.ndarray) and img.ndim == 3 else load_frame(img)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    m = ((r > 130) & (g > 0.55 * r) & (g < 0.8 * r) & (b < 0.45 * r)).astype(float)
    for x0, y0, x1, y1 in mask_boxes():
        m[y0:y1, x0:x1] = 0
    h, w = m.shape
    if sc > 1:
        m = m[:h // sc * sc, :w // sc * sc].reshape(h // sc, sc, w // sc, sc).mean((1, 3))
    return ndimage.gaussian_filter(m, 1.0)


_USABLE: dict = {}


def _usable(shape, sc):
    """Where the ground can be seen (not under the black band or a UI panel), at a map's resolution."""
    key = (shape, sc, gv.current())
    if key in _USABLE:
        return _USABLE[key]
    u = np.ones(shape, bool)
    for x0, y0, x1, y1 in mask_boxes():
        u[y0 // sc:-(-y1 // sc), x0 // sc:-(-x1 // sc)] = False
    _USABLE[key] = u
    return u


def field_quads(cam, C, fields, sc=SC):
    """Each field's top square (inset from the tile edges, at the wheat height), in 1/sc-resolution pixels."""
    h, e = cam["wheat_h"], cam["wheat_inset"]
    out = []
    for p, q in fields:
        X = [[p + e, q + e, h], [p + 2 - e, q + e, h], [p + 2 - e, q + 2 - e, h], [p + e, q + 2 - e, h]]
        out.append(project(cam, C, X) / sc)
    return out


def _render_quad(M, P, soft=1.0, value=1.0):
    x0 = int(max(0, math.floor(P[:, 0].min()) - 3))
    x1 = int(min(M.shape[1], math.ceil(P[:, 0].max()) + 3))
    y0 = int(max(0, math.floor(P[:, 1].min()) - 3))
    y1 = int(min(M.shape[0], math.ceil(P[:, 1].max()) + 3))
    if x1 <= x0 or y1 <= y0:
        return
    # pixel centres as a row and a column, broadcast (the same numbers as full np.mgrid grids, without building them:
    # the camera fit draws ~100 000 quads)
    yy = (np.arange(y0, y1) + 0.5)[:, None]
    xx = (np.arange(x0, x1) + 0.5)[None, :]
    area = sum(P[i, 0] * P[(i + 1) % 4, 1] - P[(i + 1) % 4, 0] * P[i, 1] for i in range(4))
    sgn = 1.0 if area > 0 else -1.0
    E = P[[1, 2, 3, 0]] - P  # the four edges' inward unit normals at once
    N = (np.stack([-E[:, 1], E[:, 0]], 1) * sgn / np.hypot(E[:, 0], E[:, 1])[:, None]).tolist()
    A = P.tolist()
    d = None
    for (ax, ay), (nx, ny) in zip(A, N):
        di = (xx - ax) * nx + (yy - ay) * ny
        d = di if d is None else np.minimum(d, di)
    M[y0:y1, x0:x1] = np.maximum(M[y0:y1, x0:x1], value * np.clip(0.5 + d / (2 * soft), 0, 1))


def render(shape, quads):
    M = np.zeros(shape)
    for P in quads:
        if np.all(np.isfinite(P)):
            _render_quad(M, P)
    return M


def ncc(a, b):
    a = a - a.mean()
    b = b - b.mean()
    d = math.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d else 0.0


_GM_STATS: list = []  # [(gm, centred gm, sum of squares)] of the last few maps scored (the fit scores one map often)


def _gm_stats(gm):
    for g, gc, ss in _GM_STATS:
        if g is gm:
            return gc, ss
    gc = gm - gm.mean()
    ss = float((gc * gc).sum())
    _GM_STATS.insert(0, (gm, gc, ss))
    del _GM_STATS[4:]
    return gc, ss


def _score(cam, gm, C, fields):
    """ncc(gm, the drawn fields hidden where the frame is UI or black band), so a field under a panel is not missed.
    The same number as ncc() over the whole map, summed only over the box that holds the drawn fields: outside it the
    drawing is 0, so sum((gm - mean) * draw) and the drawing's sums need only that box (the fit calls this hundreds
    of times; the whole-map version took 13-30 s a fit, 2 Dec)."""
    C = np.asarray(C, dtype=float)
    if not (CZ_RANGE[0] <= C[2] <= CZ_RANGE[1]):
        return -1.0
    sc = _scale(gm)
    quads = [P for P in field_quads(cam, C, fields, sc) if np.all(np.isfinite(P))]
    h, w = gm.shape
    boxes = []
    for P in quads:  # each quad's box as _render_quad draws it (3 px margin, clipped to the map)
        x0 = int(max(0, math.floor(P[:, 0].min()) - 3))
        x1 = int(min(w, math.ceil(P[:, 0].max()) + 3))
        y0 = int(max(0, math.floor(P[:, 1].min()) - 3))
        y1 = int(min(h, math.ceil(P[:, 1].max()) + 3))
        if x1 > x0 and y1 > y0:
            boxes.append((x0, y0, x1, y1))
    if not boxes:
        return 0.0
    X0, Y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    X1, Y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    M = np.zeros((Y1 - Y0, X1 - X0))
    for P in quads:
        _render_quad(M, P - [X0, Y0])
    M *= _usable(gm.shape, sc)[Y0:Y1, X0:X1]
    gc, ssg = _gm_stats(gm)
    sm = float(M.sum())
    ssm = float((M * M).sum()) - sm * sm / gm.size
    d = math.sqrt(ssg * ssm) if ssg > 0 and ssm > 0 else 0.0
    return float((gc[Y0:Y1, X0:X1] * M).sum() / d) if d else 0.0


# ------------------------------------------------------------------------------------------------ the fit

def _coarse(cam, gm, fields):
    """Best camera along the zoom axis (through C_base), each zoom with its pan from an FFT cross-correlation of the
    drawn fields with the gold mask (an image shift, turned into a ground shift at the screen centre)."""
    ax = axis(cam)
    from scipy import fft as sfft  # several threads, and a canvas of a fast FFT size (1508 rows is 4 x 13 x 29)
    # at a quarter of the monitor's resolution (COARSE_SC): the start point only, refined at half and full resolution
    # after it; a quarter as many pixels per FFT (the half-resolution search took 13-15 s on a busy PC, 3 Dec)
    k = max(1, COARSE_SC // _scale(gm))
    if k > 1:
        hh, ww = gm.shape[0] // k * k, gm.shape[1] // k * k
        gm = gm[:hh, :ww].reshape(hh // k, k, ww // k, k).mean((1, 3))
    sc = _scale(gm)
    h, w = gm.shape
    pad = np.zeros((sfft.next_fast_len(h * 2, real=True), sfft.next_fast_len(w * 2, real=True)))
    Oz = np.zeros_like(pad)
    Oz[:h, :w] = gm - gm.mean()
    FO = sfft.rfft2(Oz, workers=-1)
    best = None
    for s in np.linspace(-25, 80, 71):  # s: distance moved back along the axis from the base camera
        C = cam["C_base"] - s * ax
        if not (CZ_RANGE[0] <= C[2] <= CZ_RANGE[1]):
            continue
        # draw on a canvas offset by (w/2, h/2) so fields off the screen at this pan still count
        Q = [P + [w / 2, h / 2] for P in field_quads(cam, C, fields, sc)]
        M = render(pad.shape, Q)
        if M.sum() < 1:
            continue
        r = sfft.irfft2(FO * np.conj(sfft.rfft2(M, workers=-1)), s=pad.shape, workers=-1)
        r /= math.sqrt((M * M).sum())
        i = np.unravel_index(int(np.argmax(r)), r.shape)
        dy, dx = [(v if v < n // 2 else v - n) for v, n in zip(i, r.shape)]
        dx, dy = dx + w / 2, dy + h / 2      # the shift that moves the drawn fields onto the mask
        if best is None or r[i] > best[0]:
            best = (float(r[i]), C, dx * sc, dy * sc)
    if best is None:
        return None
    _, C, dx, dy = best
    Hp = plane_h(cam, C, cam["wheat_h"])
    Hi = np.linalg.inv(Hp)
    c = np.array([cam["cx"], cam["cy"], 1.0])
    g0 = Hi @ c
    g1 = Hi @ (c - [dx, dy, 0])
    shift = g1[:2] / g1[2] - g0[:2] / g0[2]
    return C + np.r_[shift, 0.0]


def _refine(cam, gm, fields, C0, steps=(0.5, 0.5, 1.0)):
    fun = lambda c: -_score(cam, gm, c, fields)  # noqa: E731
    simplex = np.asarray(C0) + np.array([[0, 0, 0], [steps[0], 0, 0], [0, steps[1], 0], [0, 0, steps[2]]])
    r = optimize.minimize(fun, C0, method="Nelder-Mead",
                          options={"xatol": 1e-4, "fatol": 1e-8, "initial_simplex": simplex, "maxiter": 2000})
    return r.x, -r.fun


def field_residuals(cam, gm, C, fields, search=5):
    """Each field fitted alone: the image shift (monitor pixels) between the field as the camera draws it and the gold
    mask, by NCC over integer half-resolution shifts in +-search with a parabolic peak, and how much of the field is
    in view."""
    sc = _scale(gm)
    usable = _usable(gm.shape, sc)
    out = []
    for (p, q), P in zip(fields, field_quads(cam, C, fields, sc)):
        full = np.zeros(gm.shape)
        if not np.all(np.isfinite(P)):
            out.append({"field": [p, q], "visible": 0.0})
            continue
        # visibility: the quad's area inside the usable frame / its whole area (drawn on a big canvas)
        x0, y0 = np.floor(P.min(0)).astype(int) - 4
        x1, y1 = np.ceil(P.max(0)).astype(int) + 4
        loc = np.zeros((y1 - y0, x1 - x0))
        _render_quad(loc, P - [x0, y0])
        tot = loc.sum()
        _render_quad(full, P)
        vis = float((full * usable).sum() / tot) if tot else 0.0
        side = float(np.mean([np.hypot(*(P[(k + 1) % 4] - P[k])) for k in range(4)])) * sc
        px_tile = side / (2 - 2 * cam["wheat_inset"])
        rec = {"field": [p, q], "visible": round(vis, 3),
               "centre_px": [round(float(v), 1) for v in P.mean(0) * sc], "px_per_tile": round(px_tile, 1),
               "tol_px": round(max(FIELD_TOL_PX, FIELD_TOL_TILE * px_tile), 2)}
        if vis < VIS_MIN:
            out.append(rec)
            continue
        m = search + 4
        bx0, by0 = max(0, x0 - m), max(0, y0 - m)
        bx1, by1 = min(gm.shape[1], x1 + m), min(gm.shape[0], y1 + m)
        win = gm[by0:by1, bx0:bx1]
        uwin = usable[by0:by1, bx0:bx1]
        S = np.full((2 * search + 1, 2 * search + 1), -1.0)
        for j, dy in enumerate(range(-search, search + 1)):
            for i, dx in enumerate(range(-search, search + 1)):
                Mq = np.zeros(win.shape)
                _render_quad(Mq, P - [bx0, by0] + [dx, dy])
                S[j, i] = ncc(win, Mq * uwin)
        j, i = np.unravel_index(int(np.argmax(S)), S.shape)

        def para(a, b, c):
            den = a - 2 * b + c
            return 0.5 * (a - c) / den if den < 0 else 0.0
        sx = i - search + (para(S[j, i - 1], S[j, i], S[j, i + 1]) if 0 < i < 2 * search else 0.0)
        sy = j - search + (para(S[j - 1, i], S[j, i], S[j + 1, i]) if 0 < j < 2 * search else 0.0)
        rec.update({"shift_px": [round(float(sx) * sc, 2), round(float(sy) * sc, 2)], "ncc": round(float(S[j, i]), 3),
                    "edge": bool(i in (0, 2 * search) or j in (0, 2 * search))})
        out.append(rec)
    return out


def fit(img, fields, cam=None, init=None, hint=None, quick=False):
    """The camera of one harvest-mode frame, from the wheat fields (bottom-left tiles). Returns a dict: ok, C, ncc,
    fields (each one's residual), and reason when not ok. hint: a camera to try first (the last harvest's; the game
    keeps its zoom between launches): refined from there and kept only when it passes every check below and ends
    within HINT_MAX tiles of the hint; otherwise the zoom sweep runs as without it (from_hint says which).
    quick (with init): one refine at half resolution, no restart and no full-resolution finish: about 0.02 tile, enough
    to tell whether the camera moved since a full fit (the harvest job's aim frame), in a third of the time."""
    cam = cam or load_camera()
    if hint is not None and init is None:
        a = load_frame(img) if not isinstance(img, np.ndarray) else img
        r = fit(a, fields, cam, init=hint)
        if r["ok"] and float(np.linalg.norm(np.subtract(r["C"], hint))) <= HINT_MAX:
            r["from_hint"] = True
            return r
        img = a
    a = load_frame(img)
    gm = gold_map(a, SC)
    res = {"ok": False, "n_fields": len(fields)}
    if len(fields) < MIN_FIELDS:
        res["reason"] = f"only {len(fields)} wheat fields in the save: at least {MIN_FIELDS} are needed to fit the camera"
        return res
    C0 = np.asarray(init, dtype=float) if init is not None else _coarse(cam, gm, fields)
    if C0 is None:
        res["reason"] = "no camera puts the wheat fields on the screen"
        return res
    if quick and init is not None:
        C, s = _refine(cam, gm, fields, C0, steps=(0.1, 0.1, 0.3))
        s1 = None
    else:
        C, s = _refine(cam, gm, fields, C0)
        C2, s2 = _refine(cam, gm, fields, C, steps=(0.1, 0.1, 0.3))  # restart: Nelder-Mead can stall on a ridge
        if s2 > s:
            C, s = C2, s2
        # the zoom is the weak direction (about 0.9 degree of aim per tile along the axis at the far zoom): finish at
        # full resolution, which moved the 17:40 camera 0.1 tile and halved its aim error
        gm1 = gold_map(a, 1)
        C, s1 = _refine(cam, gm1, fields, C, steps=(0.05, 0.05, 0.15))
    fr = field_residuals(cam, gm, C, fields)
    seen = [f for f in fr if "shift_px" in f]
    part = [f for f in fr if f["visible"] >= VIS_PART]
    over = [f for f in seen if math.hypot(*f["shift_px"]) > f["tol_px"] or f["edge"]]
    worst = max((math.hypot(*f["shift_px"]) for f in seen), default=None)
    res.update({"C": [round(float(v), 4) for v in C], "ncc": round(s, 4),
                "ncc_full": None if s1 is None else round(s1, 4), "fields": fr,
                "n_seen": len(seen), "n_partly": len(part) - len(seen),
                "max_field_px": None if worst is None else round(worst, 2),
                "zoom": round(float((C - cam["C_base"]) @ -axis(cam)), 3)})
    if s < MIN_NCC:
        res["reason"] = f"the wheat fields do not match the frame (NCC {s:.3f} < {MIN_NCC})"
    elif len(part) < MIN_FIELDS or len(seen) < MIN_FULL:
        res["reason"] = (f"only {len(seen)} wheat fields wholly and {len(part) - len(seen)} partly in view (at least "
                         f"{MIN_FIELDS} in view, {MIN_FULL} wholly)")
    elif over:
        bad = max(over, key=lambda f: math.hypot(*f["shift_px"]) / f["tol_px"])
        res["reason"] = (f"wheat field {bad['field']} sits {math.hypot(*bad['shift_px']):.1f} px from where the camera "
                         f"puts it (limit {bad['tol_px']:.1f} px" + (", at the search edge" if bad["edge"] else "") + ")")
    else:
        res["ok"] = True
    return res


def frame_calib(cam, C, calib):
    """harvest_aim calibration dict for a frame at camera C, from the reference calibration (load_calib())."""
    C = C_fit = np.asarray(C, dtype=float)
    # the camera fit's bias along the zoom axis, proportional to the zoom (harvest_aim.refit fits camera_k on the
    # exact pairs taken at other cameras)
    k = float(calib.get("camera_k") or 0.0)
    if k:
        C = C + k * float((C - cam["C_base"]) @ -axis(cam)) * -axis(cam)
    H = frame_h(cam, C, calib["H"])
    out = dict(calib)
    out.update({"H": H, "Hinv": np.linalg.inv(H), "camera": [float(v) for v in C_fit],
                "camera_used": [float(v) for v in C]})
    # away from the 15:26 camera the expected error is that of the pairs taken at other cameras, each left out of the
    # refit in turn (the refit stores them), not the 15:26 pairs' own
    if float(np.linalg.norm(C_fit - cam["C_base"])) > CAMERA_SAME:
        rows = [r for r in calib.get("pair_residuals_deg") or [] if r.get("camera")]
        exp = dict(calib.get("expected_error_deg") or {})
        if rows:
            loo = [r["leave_out"] for r in rows]
            exp.update({"loo_rms": float(np.sqrt(np.mean(np.square(loo)))), "loo_max": float(np.max(np.abs(loo))),
                        "pairs_other_cameras": len(rows)})
        else:
            exp.update({"loo_rms": None, "note": "no exact pair at another camera yet"})
        out["expected_error_deg"] = exp
    return out


def overlay(img_path, cam, C, fields, out):
    from PIL import ImageDraw
    im = Image.open(img_path).convert("RGB")
    d = ImageDraw.Draw(im)
    for P in field_quads(cam, C, fields, 1):
        d.polygon([tuple(p) for p in P], outline=(0, 255, 255))
    im.save(out)


# ------------------------------------------------------------------------------------------------ calibration

def _decompose_fixed(H, f, cx, cy, R0=None, C0=None):
    """R, C of a camera with focal length f and principal point (cx, cy) whose ground plane best matches H (least
    squares in pixels over the town), and the largest pixel difference."""
    cam = {"f": f, "cx": cx, "cy": cy}
    K = kmat(cam)
    if R0 is None:
        M = np.linalg.inv(K) @ H
        M = M * 2 / (np.linalg.norm(M[:, 0]) + np.linalg.norm(M[:, 1]))
        if M[2, 2] < 0:
            M = -M
        R0 = np.c_[M[:, 0], M[:, 1], np.cross(M[:, 0], M[:, 1])]
        u, _, vt = np.linalg.svd(R0)
        R0 = u @ vt
        C0 = -R0.T @ M[:, 2]
    pts = np.array([[gx, gy] for gx in np.linspace(6, 26, 9) for gy in np.linspace(-1, 22, 9)])

    def pj(Hm):
        v = Hm @ np.c_[pts, np.ones(len(pts))].T
        return (v[:2] / v[2]).T
    tgt = pj(H)

    def resid(p):
        cam["R"] = Rotation.from_rotvec(p[:3]).as_matrix() @ R0
        return (pj(plane_h(cam, p[3:])) - tgt).ravel()
    r = optimize.least_squares(resid, np.r_[0, 0, 0, C0])
    return Rotation.from_rotvec(r.x[:3]).as_matrix() @ R0, r.x[3:], float(np.abs(r.fun).max())


def calibrate(write=False, quiet=False):
    """Fit the global camera: f (principal point at the window centre) by the least pixel difference between the
    model and the 15:26 calibration (H of data/harvest-calib.json), R and C_base with it, then the wheat height and
    inset on the 15:26 frame (fixture cam_hv1, its wheat fields in truth.json camera_frames)."""
    import harvest_aim as ha
    say = (lambda *a: None) if quiet else print
    # the calibration refitted on the 15:26 camera's own pairs only: a pair at another camera must stay a test of the
    # model, not an input to it
    H = np.array(ha.refit(quiet=True, base_only=True)["H"], dtype=float)
    cx, cy = PP
    r = optimize.minimize_scalar(lambda f: _decompose_fixed(H, f, cx, cy)[2], bounds=(2500, 4500), method="bounded")
    f = float(getattr(r, "x"))
    R, Cb, dev = _decompose_fixed(H, f, cx, cy)
    say(f"f {f:.1f} px (principal point {cx:.0f}, {cy:.0f}); the model differs from the 15:26 calibration by "
        f"{dev:.2f} px at most over the town; camera at {np.round(Cb, 3).tolist()}")
    cam = {"f": f, "cx": cx, "cy": cy, "R": R, "C_base": Cb, "wheat_h": 0.0, "wheat_inset": 0.0}
    T = ha.truth()["camera_frames"]["cam_hv1"]
    gm = gold_map(os.path.join(FIX_DIR, "cam_hv1.png"))
    fields = [tuple(v) for v in T["wheat"]]

    def fun(p):
        cam["wheat_h"], cam["wheat_inset"] = p
        return -_score(cam, gm, Cb, fields)
    rr = optimize.minimize(fun, [0.0, 0.05], method="Nelder-Mead",
                           options={"xatol": 1e-4, "fatol": 1e-8, "initial_simplex": [[0, 0.05], [0.3, 0.05], [0, 0.15]]})
    cam["wheat_h"], cam["wheat_inset"] = (float(v) for v in rr.x)
    say(f"wheat top {cam['wheat_h']:+.3f} tile above the aim plane, inset {cam['wheat_inset']:.3f} tile from the "
        f"tile edges (NCC {-rr.fun:.4f} on cam_hv1)")
    # The reference camera is the wheat fit of the 15:26 frame itself, not the camera the decomposition gives: the
    # wheat fit has a bias along the zoom axis (0.4 tile there), and fitting both ends the same way cancels most of it
    # (the 17:40 exact pair, not used here: -0.08 degree this way, +0.35 against the decomposed camera).
    r = fit(os.path.join(FIX_DIR, "cam_hv1.png"), fields, cam, init=Cb)
    if not r["ok"]:
        raise SystemExit(f"the 15:26 frame does not fit: {r.get('reason')}")
    say(f"the wheat fit of the 15:26 frame: camera {r['C']} ({np.linalg.norm(np.array(r['C']) - Cb):.3f} tile from "
        f"the decomposed one), worst field {r['max_field_px']} px")
    out = {"f": f, "cx": cx, "cy": cy, "R": R.tolist(), "C_base": r["C"], "C_plane": Cb.tolist(),
           "wheat_h": cam["wheat_h"], "wheat_inset": cam["wheat_inset"], "model_vs_calib_px": dev,
           "about": "tools/harvest_camera.py calibrate: pixel = K R (X - C), X = (grid x, grid y, height) in tiles; "
                    "C_base = the wheat fit of the 15:26 frame (C_plane: the camera that best matches "
                    "the 15:26 calibration); zoom and pan move C only"}
    if write:
        if os.path.exists(CAMERA_PATH) and json.load(open(CAMERA_PATH)).get("rim"):  # the pit rim: rim-calibrate's
            out["rim"] = json.load(open(CAMERA_PATH))["rim"]
        json.dump(out, open(CAMERA_PATH, "w"), indent=1)
        say(f"wrote {paths.rel(CAMERA_PATH, ROOT)}")
    return out


# ------------------------------------------------------------------------------------------------ the town fit

# The wheat fit sees only gold. A field emptied by the last harvest can be drawn bare (3 Dec 05:09-05:18: the fit
# wandered 6.5 tiles along the zoom axis, the job stopped), and the 1 x 1 Dense Wheat is gold the fit does not draw
# (09:05: NCC 0.34, refused, though the view was the standard one). The town fit uses every building, boulder and free
# cell of the save instead: the game draws each kind alike wherever it stands, so the frame, laid onto the ground
# plane (TOWN_PX pixels a tile) at a candidate camera, should match the town assembled from one appearance per kind
# (data/ref/town, learned from frames whose camera is known: town_learn). A kind with no appearance yet (a new
# building, an emptied field never seen) is left out, so it can never block the fit. The camera that best matches
# (NCC) is accepted when the match is good, enough cells are known, and each quarter of the town, fitted alone (pan
# only), agrees with it.
TOWN_DIR = os.path.join(ROOT, "data", "ref", "town")
TOWN_PX = 12                # grid-image pixels per tile
TOWN_MIN_NCC = 0.45         # the right camera: 0.64-0.88 on the frames of 3 Dec (other cameras: see the selftest)
TOWN_MIN_CELLS = 60         # cells of known kinds (each tile counts) in view
TOWN_QUAD_TOL = 0.06        # tiles: each quarter of the town, fitted alone, within this of the whole fit
TOWN_QUAD_MIN = 12          # cells a quarter needs to be checked; at least 3 quarters checked
TOWN_N_MAX = 20             # an appearance is the mean of at most this many sightings (then it follows the newest)
TOWN_RES = {"kWheatField": 1, "kDenseWheat": 1, "kForest": 2, "kBoulder": 3, "kCrystalMonolith": 4}


def gray(a):
    """A frame (path, PNG/JPEG bytes, RGB array, or an already grey array) as a grey float array."""
    if isinstance(a, np.ndarray) and a.ndim == 2:
        return a.astype(float)
    a = load_frame(a) if not (isinstance(a, np.ndarray) and a.ndim == 3) else a.astype(float)
    return a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114


def town_key(b):
    """The kind of a raw BuildingInst as drawn: type, rotation, upgrade level, state, and for a resource tile whether
    it holds anything (an emptied field or forest is drawn bare)."""
    import save_layout
    from enums import BUILDING_STATE
    t = save_layout.BUILDING_TYPE[int(b["Type"])]
    st = b.get("CurState")
    held = ((b.get("HeldResources") or {}).get("Num") or {}).get("$array") or []
    empty = t in TOWN_RES and len(held) > 0 and sum(int(v) for v in held) <= 0  # no held data: not known empty
    return (f"{t}-r{int(b['Rotation']) % 4}-l{int(b.get('UpgradeLvl') or 0)}"
            f"-{BUILDING_STATE[int(st)] if st is not None else 'kNormal'}" + ("-empty" if empty else ""))


def town_cells(root):
    """The town of a parsed save: [(kind, x, y, w, h, cells)] for every building (cells: its footprint, relative to
    (x, y)), and kind 'free' (1 x 1) for each purchased cell nothing stands on."""
    import save_layout
    out, occ = [], set()
    for b in save_layout.buildings(root):
        t = save_layout.BUILDING_TYPE[int(b["Type"])]
        x, y, rot = save_layout.grid_pos(b)
        w, h = save_layout.tile_size(t, rot)
        cells = save_layout.cells_of(t, x, y, rot)
        out.append((town_key(b), int(x), int(y), int(w), int(h), [(int(cx - x), int(cy - y)) for cx, cy in cells]))
        occ |= set(cells)
    for x, y in sorted(save_layout.purchased_tiles(root)):
        if (x, y) not in occ:
            out.append(("free", int(x), int(y), 1, 1, [(0, 0)]))
    return out


def _town_bounds(cells):
    return (min(c[1] for c in cells), min(c[2] for c in cells), max(c[1] + c[3] for c in cells),
            max(c[2] + c[4] for c in cells))


_TOWN_GRID: dict = {}


def _town_grid(bounds, px=TOWN_PX):
    k = (tuple(bounds), px)
    if k not in _TOWN_GRID:
        gx0, gy0, gx1, gy1 = bounds
        xs = gx0 + (np.arange((gx1 - gx0) * px) + 0.5) / px
        ys = gy0 + (np.arange((gy1 - gy0) * px) + 0.5) / px
        GX, GY = np.meshgrid(xs, ys)
        _TOWN_GRID[k] = (GX.shape, np.stack([GX.ravel(), GY.ravel(), np.ones(GX.size)]))
        if len(_TOWN_GRID) > 8:
            _TOWN_GRID.pop(next(iter(_TOWN_GRID)))
    return _TOWN_GRID[k]


def town_rectify(g, cam, C, bounds, px=TOWN_PX):
    """The grey frame g laid onto the ground plane at camera C: a grid image of the bounds (row r = grid y gy0 +
    (r + 0.5) / px, column likewise for x), NaN where the ground is not seen (off the frame, the black band, a UI
    panel)."""
    shape, G = _town_grid(bounds, px)
    v = plane_h(cam, C) @ G
    u, w = v[0] / v[2], v[1] / v[2]
    bad = (v[2] <= 0) | (u < 0.5) | (w < 0.5) | (u > g.shape[1] - 0.5) | (w > g.shape[0] - 0.5)
    for x0, y0, x1, y1 in mask_boxes():
        bad |= (u >= x0) & (u < x1) & (w >= y0) & (w < y1)
    out = ndimage.map_coordinates(g, [np.nan_to_num(w) - 0.5, np.nan_to_num(u) - 0.5], order=1, mode="nearest")
    out[bad] = np.nan
    return out.reshape(shape)


def _patch_mask(w, h, rel, px=TOWN_PX):
    m = np.zeros((h * px, w * px), bool)
    for dx, dy in rel:
        m[dy * px:(dy + 1) * px, dx * px:(dx + 1) * px] = True
    return m


def town_load(d=None):
    """The appearances: {kind: (grey grid image, sightings)} from data/ref/town (index.json and one PNG each)."""
    d = d or TOWN_DIR
    p = os.path.join(d, "index.json")
    if not os.path.exists(p):
        return {}
    idx = json.load(open(p))
    if idx.get("px") != TOWN_PX:
        return {}
    return {k: (np.asarray(Image.open(os.path.join(d, v["file"])), dtype=float), int(v["n"]))
            for k, v in idx["kinds"].items()}


def _town_seen(cam, C, cell, shape=(1509, 2560)):
    """Is the whole of a town cell's footprint on the frame and clear of the black band and the UI panels?"""
    _, x, y, w, h, _ = cell
    P = (plane_h(cam, np.asarray(C, dtype=float)) @ np.array([[x, y, 1], [x + w, y, 1], [x + w, y + h, 1],
                                                              [x, y + h, 1]], dtype=float).T)
    u, v = P[0] / P[2], P[1] / P[2]
    if not (np.all(P[2] > 0) and u.min() >= 0 and v.min() >= 0 and u.max() <= shape[1] and v.max() <= shape[0]):
        return False
    return not any(u.max() > x0 and u.min() < x1 and v.max() > y0 and v.min() < y1 for x0, y0, x1, y1 in mask_boxes())


def town_learn(img, root, C, cam=None, d=None, write=True, tpl=None, only_new=False):
    """Add the appearances in a frame whose camera C is known (a view the scenery or the wheat fit confirmed) to
    data/ref/town: each kind is the mean of its sightings (the last TOWN_N_MAX). only_new: only kinds not stored yet
    (the harvest job: the stored files change only when the town shows something new). Returns {kind: sightings
    added}."""
    cam = cam or load_camera()
    d = d or TOWN_DIR
    cells = town_cells(root)
    if only_new:  # the index alone says what is new (a job with nothing new reads no image: a few ms)
        p = os.path.join(d, "index.json")
        idx = json.load(open(p)) if tpl is None and os.path.exists(p) else None
        have = set(tpl) if tpl is not None else (set(idx["kinds"]) if idx and idx.get("px") == TOWN_PX else set())
        cells = [c for c in cells if c[0] not in have and _town_seen(cam, C, c)]
        if not cells:
            return {}
    tpl = town_load(d) if tpl is None else tpl
    bd = _town_bounds(cells)
    R = town_rectify(gray(img), cam, np.asarray(C, dtype=float), bd)
    acc: dict = {}
    for k, x, y, w, h, rel in cells:
        r0, c0 = (y - bd[1]) * TOWN_PX, (x - bd[0]) * TOWN_PX
        patch = R[r0:r0 + h * TOWN_PX, c0:c0 + w * TOWN_PX]
        m = _patch_mask(w, h, rel)
        if np.isnan(patch[m]).any():
            continue
        s, n = acc.get(k, (np.zeros(patch.shape), 0))
        acc[k] = (s + np.where(m, patch, 0.0), n + 1)
    added = {}
    for k, (s, n) in acc.items():
        mean = s / n
        if k in tpl and tpl[k][0].shape == mean.shape:
            old, n0 = tpl[k]
            n0 = min(n0, TOWN_N_MAX - 1)
            mean = (old * n0 + mean * n) / (n0 + n)
            n += n0
        tpl[k] = (mean, min(n, TOWN_N_MAX))
        added[k] = acc[k][1]
    if write and added:
        os.makedirs(d, exist_ok=True)
        idx = {"about": "tools/harvest_camera.py town_learn: the appearance of each kind of cell on the ground plane, "
                        f"{TOWN_PX} px a tile, grey (the town fit)", "px": TOWN_PX, "kinds": {}}
        for k, (a, n) in sorted(tpl.items()):
            f = k + ".png"
            if k in added:
                tmp = os.path.join(d, "." + f + ".tmp")
                Image.fromarray(np.clip(np.round(a), 0, 255).astype(np.uint8)).save(tmp, format="PNG", optimize=True)
                os.replace(tmp, os.path.join(d, f))
            idx["kinds"][k] = {"file": f, "n": n}
        tmp = os.path.join(d, ".index.json.tmp")
        with open(tmp, "w") as fh:
            json.dump(idx, fh, indent=1)
        os.replace(tmp, os.path.join(d, "index.json"))
    return added


def town_mosaic(cells, tpl):
    """The town as the appearances draw it: (grid image with NaN where no kind is known, bounds, known cells, the
    known cells' tile positions)."""
    bd = _town_bounds(cells)
    M = np.full(((bd[3] - bd[1]) * TOWN_PX, (bd[2] - bd[0]) * TOWN_PX), np.nan)
    known = []
    for k, x, y, w, h, rel in cells:
        if k not in tpl or tpl[k][0].shape != (h * TOWN_PX, w * TOWN_PX):
            continue
        r0, c0 = (y - bd[1]) * TOWN_PX, (x - bd[0]) * TOWN_PX
        m = _patch_mask(w, h, rel)
        M[r0:r0 + h * TOWN_PX, c0:c0 + w * TOWN_PX][m] = tpl[k][0][m]
        known += [(x + dx, y + dy) for dx, dy in rel]
    return M, bd, known


def _town_ncc(g, cam, C, M, bd, sel=None):
    """NCC of the frame laid on the ground at C with the mosaic, over the pixels both have (and sel); and that count
    in tiles."""
    C = np.asarray(C, dtype=float)
    if not (CZ_RANGE[0] <= C[2] <= CZ_RANGE[1]):
        return -1.0, 0.0
    R = town_rectify(g, cam, C, bd)
    ok = ~np.isnan(R) & ~np.isnan(M)
    if sel is not None:
        ok &= sel
    n = int(ok.sum())
    if n < 4 * TOWN_PX * TOWN_PX:
        return -1.0, n / TOWN_PX ** 2
    a, b = R[ok], M[ok]
    a = a - a.mean()
    b = b - b.mean()
    d = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return (float((a * b).sum()) / d if d else 0.0), n / TOWN_PX ** 2


def _town_refine(g, cam, M, bd, C0, sel=None, pan_only=False):
    """Nelder-Mead on the camera (pan_only: x and y only), a coarse then a fine simplex."""
    C0 = np.asarray(C0, dtype=float)
    if pan_only:
        fun = lambda q: -_town_ncc(g, cam, C0 + [q[0], q[1], 0.0], M, bd, sel)[0]  # noqa: E731
        r = optimize.minimize(fun, [0.0, 0.0], method="Nelder-Mead", options={
            "xatol": 1e-4, "fatol": 1e-7, "initial_simplex": [[0, 0], [0.1, 0], [0, 0.1]], "maxiter": 300})
        return C0 + [r.x[0], r.x[1], 0.0], -r.fun
    best = (C0, _town_ncc(g, cam, C0, M, bd, sel)[0])
    for st in ((0.5, 0.5, 2.0), (0.1, 0.1, 0.4)):
        simplex = best[0] + np.array([[0, 0, 0], [st[0], 0, 0], [0, st[1], 0], [0, 0, st[2]]])
        r = optimize.minimize(lambda c: -_town_ncc(g, cam, c, M, bd, sel)[0], best[0], method="Nelder-Mead",
                              options={"xatol": 1e-4, "fatol": 1e-7, "initial_simplex": simplex, "maxiter": 800})
        if -r.fun >= best[1]:
            best = (r.x, -r.fun)
    return best


def town_fit(img, root, cam=None, init=None, starts=None, tpl=None):
    """The camera of a harvest-mode frame from the town (the save's buildings, boulders and free cells), started from
    init (the view's model camera: the job passes the guard camera) and any other starts; the best match is kept.
    Returns a dict like fit(): ok, C, ncc, zoom, n_known (cells of known kinds in view), quads (each quarter's own
    pan, in tiles), reason when not ok, by 'town'."""
    cam = cam or load_camera()
    tpl = town_load() if tpl is None else tpl
    res = {"ok": False, "by": "town"}
    if not tpl:
        res["reason"] = f"no town appearances learned yet ({paths.rel(TOWN_DIR, ROOT)})"
        return res
    g = gray(img)
    cells = town_cells(root) if not isinstance(root, list) else root
    M, bd, known = town_mosaic(cells, tpl)
    if init is None:
        init = cam["C_base"]
    tries = [np.asarray(init, dtype=float)] + [np.asarray(s, dtype=float) for s in (starts or [])]
    best = None
    for C0 in tries:
        C, s = _town_refine(g, cam, M, bd, C0)
        if best is None or s > best[1]:
            best = (C, s)
    C, s = best
    _, n_known = _town_ncc(g, cam, C, M, bd)
    # each quarter of the town (split at the middle of the known cells), fitted alone: pan only
    xs = sorted(c[0] for c in known)
    ys = sorted(c[1] for c in known)
    mx, my = (xs[len(xs) // 2], ys[len(ys) // 2]) if known else (0, 0)
    shape, G = _town_grid(bd)
    GX, GY = G[0].reshape(shape), G[1].reshape(shape)
    quads = []
    for name, sel in (("bottom-left", (GX < mx) & (GY < my)), ("bottom-right", (GX >= mx) & (GY < my)),
                      ("top-left", (GX < mx) & (GY >= my)), ("top-right", (GX >= mx) & (GY >= my))):
        _, nq = _town_ncc(g, cam, C, M, bd, sel)
        if nq < TOWN_QUAD_MIN:
            quads.append({"quarter": name, "cells": round(nq, 1)})
            continue
        Cq, sq = _town_refine(g, cam, M, bd, C, sel, pan_only=True)
        quads.append({"quarter": name, "cells": round(nq, 1), "shift": round(float(np.hypot(*(Cq - C)[:2])), 4),
                      "ncc": round(sq, 3)})
    checked = [q for q in quads if "shift" in q]
    res.update({"C": [round(float(v), 4) for v in C], "ncc": round(s, 4), "n_known": round(n_known, 1),
                "quads": quads, "zoom": round(float((C - cam["C_base"]) @ -axis(cam)), 3),
                "max_quad_shift": max((q["shift"] for q in checked), default=None)})
    if s < TOWN_MIN_NCC:
        res["reason"] = f"the town does not match the frame (NCC {s:.3f} < {TOWN_MIN_NCC})"
    elif n_known < TOWN_MIN_CELLS:
        res["reason"] = f"only {n_known:.0f} cells of known kinds in view (at least {TOWN_MIN_CELLS})"
    elif len(checked) < 3:
        res["reason"] = f"only {len(checked)} quarters of the town in view (at least 3 checked)"
    elif res["max_quad_shift"] > TOWN_QUAD_TOL:
        bad = max(checked, key=lambda q: q["shift"])
        res["reason"] = (f"the town's {bad['quarter']} quarter, fitted alone, sits {bad['shift']:.3f} tile from the "
                         f"whole fit (limit {TOWN_QUAD_TOL})")
    else:
        res["ok"] = True
    return res


# ------------------------------------------------------------------------------------------------ the pit fit

# What every town has, whatever stands in it: the pit. The purchased area is dug into the desert, and its rim, the
# desert's edge, is a sharp step from the bright ground outside (desert, an unbought plot, rocks) to the dark wall or
# floor inside, along every outline edge of the purchased tiles: the far side (top), the two sides, and the near side
# (row 0, above the launch area's rocks). Nothing in it depends on a building, a resource, a construction site or on
# which plots are owned (1 to 25: the outline follows the purchased tiles, any shape). The rim is a line at RIM["h"]
# tiles above the aim plane, RIM["e_*"] tiles outside the outline (the pit's floor margin), the same for every town
# (calibrated on frames whose camera is known: rim_calibrate).
#
# The fit (RAPiD-style edge tracking): sample the rim every 1/PIT_PER_EDGE tile, project it with a candidate camera,
# search each sample's image normal (+-R px) for the strongest bright-outside step in the blurred frame's gradient,
# then move the camera (least squares, Huber) to put the rim on those steps; R shrinks 40 -> 8 px. It starts from the
# model's camera of the expected view (the guard camera: zoom and the pit's rows) and from every other view on the zoom
# ladder (a dropped or doubled wheel notch), and keeps the start that explains the most rim. Accepted when enough of
# the rim is found, it is found close to the fitted line, and each side alone (pan along its own normal only) agrees
# with the whole fit; the guard (harvest_model.guard) then says whether that camera is the standard view's.
#
# The land's top edge (LAND_TOP): above its last row there is no desert but a dark trench, whose far bank is wavy
# scenery. A pit that owns the top plots has no step along that part of its rim (4 Dec 03:01 and 03:15: the 16 x 30
# pit's whole top rim, steps found at random, 17-27 of 64 points "found" where half are needed: refused, with the
# camera right), so those samples are left out. Beside the pit the desert ends at the trench on one straight line, the
# land's lip, e_lip tiles past the last row at the rim's height (0.68 in all seven frames of 3-4 Dec that show it,
# camera from the left and right rim): that line, over the top plots not owned, is its y check ("lip").
RIM_DEFAULT = {"h": 2.26, "e_side": 1.135, "e_top": 0.73, "e_near": 0.0, "e_lip": 0.68}
LAND_PLOTS = 5                  # the land is 5 x 5 plots (the save's BaseChunks)
LIP_CORNER = 2                  # tiles: no lip samples this close to the owned top plots (the opening is wider than they
#                                 are by e_side, and its corner is cut) or to the land's own corners
PIT_PER_EDGE = 4
PIT_RS = (40, 20, 8, 8, 8)      # px: the edge search half-widths, coarse to fine
PIT_STEP = 0.15                 # an edge counts when its step is this much of the frame's 90th-percentile gradient
PIT_INLIER_PX = 3.0             # a found edge this close to the fitted rim is an inlier
PIT_MIN_POINTS = 40             # rim samples wholly in view
PIT_MIN_INLIERS = 0.55          # fraction of those found on the fitted rim (right view: 0.6-0.97; wrong: see selftest)
PIT_SIDE_MIN = 8                # inliers a side needs to be checked alone
PIT_SIDE_FOUND = 0.5            # an expected side (desert outside) shows its step on at least this share of its points
PIT_SIDE_TOL = 0.06             # tiles: a side, fitted alone along its normal, within this of the whole fit (the guard's pan limit)
LIP_STEP, LIP_FOUND = 0.5, 0.8  # the lip counts as found with a step this strong on this share of its points in view (real:
#                                 0.8-1.2 on all of them; desert texture 20-60 px off: about 0.3 on 8-12 of 16, which passed
#                                 as found; loop3's measurement, #141)
SIDES_X, SIDES_Y = ("left", "right"), ("top", "lip", "near")


def land_size():
    """The land in tiles (w, h): every plot, owned or not."""
    import save_layout
    return LAND_PLOTS * save_layout.CHUNK_W, LAND_PLOTS * save_layout.CHUNK_H


def rim_params(cam=None):
    return {**RIM_DEFAULT, **((cam or {}).get("rim") or {})}


def rim_samples(tiles, per=PIT_PER_EDGE):
    """The rim of a purchased area (tiles: (x, y) cells): sample points on the outline (grid), their outward normals,
    and the side each is on (left, right, top, near: the bottom edge of the pit's lowest row, toward the launcher;
    bottom: any other edge facing it, a step in an L-shaped pit). Along the land's top edge the pit's rim is left out
    (a trench outside, no step) and, when the pit reaches that row, the land's lip over the plots not owned is sampled
    ("lip": its bright side, so its normal, is the land below it)."""
    S = {(int(x), int(y)) for x, y in tiles}
    y0 = min(y for _, y in S)
    land_w, land_h = land_size()
    P, N, side = [], [], []
    for x, y in sorted(S):
        for dx, dy, name in ((-1, 0, "left"), (1, 0, "right"), (0, 1, "top"), (0, -1, "bottom")):
            if (x + dx, y + dy) in S or (dy > 0 and y + 1 >= land_h):
                continue
            if dy < 0 and y == y0:
                name = "near"
            for t in (np.arange(per) + 0.5) / per:
                P.append((x + (dx > 0), y + t) if dx else (x + t, y + (dy > 0)))
                N.append((dx, dy))
                side.append(name)
    own = {x for x, y in S if y == land_h - 1}
    for x in range(LIP_CORNER, land_w - LIP_CORNER) if own else ():
        if not any(x + d in own for d in range(-LIP_CORNER, LIP_CORNER + 1)):
            for t in (np.arange(per) + 0.5) / per:
                P.append((x + t, land_h))
                N.append((0, -1))
                side.append("lip")
    return np.array(P, float), np.array(N, float), np.array(side)


class _EdgeFrame:
    """A grey frame's blurred gradient, where it may be searched (not the black band, a UI panel, or outside `valid`),
    and its gradient scale (90th percentile)."""

    def __init__(self, img, valid=None, sigma=1.5):
        g = gray(img)
        self.shape = g.shape
        u = np.ones(g.shape, bool) if valid is None else np.asarray(valid, bool).copy()
        for x0, y0, x1, y1 in mask_boxes():
            u[y0:y1, x0:x1] = False
        self.usable = ndimage.binary_erosion(u, iterations=4)
        b = ndimage.gaussian_filter(g, sigma)
        self.gx, self.gy = ndimage.sobel(b, 1) / 8, ndimage.sobel(b, 0) / 8
        m = np.hypot(self.gx, self.gy)[self.usable]
        self.scale = float(np.percentile(m, 90)) if m.size else 1.0


def _rim_px(cam, C, P, N, side, rim):
    """The rim samples in monitor pixels at camera C, their outward image normals, and their depth sign."""
    e = np.select([side == "top", side == "near", side == "lip"], [rim["e_top"], rim["e_near"], -rim["e_lip"]],
                  rim["e_side"])[:, None]
    Q = P + e * N
    H = plane_h(cam, np.asarray(C, float), rim["h"])
    v = H @ np.c_[Q, np.ones(len(Q))].T
    a = (v[:2] / v[2]).T
    v2 = H @ np.c_[Q + 0.05 * N, np.ones(len(Q))].T
    n = (v2[:2] / v2[2]).T - a
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-9)[:, None]
    return a, n, v[2]


def _rim_detect(F, a, n, w, R):
    """Along each sample's normal (+-R px): the offset of the strongest bright-outside step (sub-pixel), its strength,
    and whether it counts (the whole search in view, a step over PIT_STEP, not at the search's end)."""
    ts = np.arange(-R, R + 1, 1.0)
    X = a[:, None, 0] + ts[None, :] * n[:, None, 0]
    Y = a[:, None, 1] + ts[None, :] * n[:, None, 1]
    h, wd = F.shape
    inb = (w[:, None] > 0) & (X >= 0) & (Y >= 0) & (X < wd - 1) & (Y < h - 1)
    Xi = np.clip(np.round(X).astype(int), 0, wd - 1)
    Yi = np.clip(np.round(Y).astype(int), 0, h - 1)
    inb &= F.usable[Yi, Xi]
    co = [np.nan_to_num(Y.ravel()) - 0.5, np.nan_to_num(X.ravel()) - 0.5]
    D = (ndimage.map_coordinates(F.gx, co, order=1).reshape(X.shape) * n[:, None, 0]
         + ndimage.map_coordinates(F.gy, co, order=1).reshape(X.shape) * n[:, None, 1]) / F.scale
    D[~inb] = -9.0
    k = np.argmax(D, 1)
    pk = D[np.arange(len(k)), k]
    t = ts[k].astype(float)
    inner = (k > 0) & (k < len(ts) - 1)
    i = np.flatnonzero(inner)
    if len(i):
        a0, b0, c0 = D[i, k[i] - 1], D[i, k[i]], D[i, k[i] + 1]
        den = a0 - 2 * b0 + c0
        t[i] += np.where(den < 0, 0.5 * (a0 - c0) / np.where(den < 0, den, -1.0), 0.0)
    seen = inb.all(1)
    return t, pk, seen & (pk > PIT_STEP) & inner, seen


def _rim_solve(cam, F, C0, P, N, side, rim, Rs=PIT_RS, sel=None, dirs=None):
    """Move the camera from C0 along `dirs` (3 x k; default: freely) to put the rim on the frame's steps. Returns C
    (None: too few steps found)."""
    C = np.asarray(C0, float).copy()
    B = np.eye(3) if dirs is None else np.asarray(dirs, float).reshape(3, -1)
    for R in Rs:
        a, n, w = _rim_px(cam, C, P, N, side, rim)
        t, _, ok, _ = _rim_detect(F, a, n, w, R)
        if sel is not None:
            ok &= sel
        if ok.sum() < max(6, B.shape[1] * 3):
            return None
        tgt = a[ok] + t[ok, None] * n[ok]
        nk, Pk, Nk, sk = n[ok], P[ok], N[ok], side[ok]

        def res(q, C=C):
            b, _, _ = _rim_px(cam, C + B @ q, Pk, Nk, sk, rim)
            return ((b - tgt) * nk).sum(1)
        r = optimize.least_squares(res, np.zeros(B.shape[1]), loss="huber", f_scale=1.5, x_scale=0.1, diff_step=1e-4)
        C = C + B @ r.x
    return C


def _rim_eval(cam, F, C, P, N, side, rim):
    a, n, w = _rim_px(cam, C, P, N, side, rim)
    t, pk, ok, seen = _rim_detect(F, a, n, w, int(PIT_RS[-1]))
    inl = ok & (np.abs(t) <= PIT_INLIER_PX)
    return {"seen": int(seen.sum()), "inliers": int(inl.sum()), "frac": float(inl.sum() / max(1, seen.sum())),
            "rms_px": float(np.sqrt(np.mean(t[inl] ** 2))) if inl.any() else None, "inl": inl, "found": ok,
            "seen_mask": seen, "step": pk}


def pit_fit(img, tiles, cam=None, init=None, starts=None, valid=None):
    """The camera of a harvest-mode frame from the pit's rim alone (tiles: the purchased cells; any town). init: the
    expected view's camera (harvest_model.standard_view's guard_camera); starts: other views' cameras (its "ladder").
    Returns a dict like fit(): ok, C, by 'pit', zoom, inliers, seen, frac, rms_px, sides (each side's inliers and its
    own fit's shift in tiles), start (which start won), reason when not ok."""
    import time
    t0 = time.time()
    cam = cam or load_camera()
    rim = rim_params(cam)
    res = {"ok": False, "by": "pit"}
    tiles = list(tiles)
    if not tiles:
        res["reason"] = "no purchased tiles"
        return res
    F = img if isinstance(img, _EdgeFrame) else _EdgeFrame(img, valid)
    P, N, side = rim_samples(tiles)
    C_init = np.asarray(init if init is not None else cam["C_base"], float)
    # the sides the expected view shows against the desert (the near side's outside is the launch area, whose
    # look varies): each of them must be found where the fitted camera puts it, or the view is not that one
    a0, n0, w0 = _rim_px(cam, C_init, P, N, side, rim)
    seen0 = _rim_detect(F, a0, n0, w0, int(PIT_RS[-1]))[3]
    expected = [s_ for s_ in ("left", "right", "top", "lip") if int((seen0 & (side == s_)).sum()) >= PIT_SIDE_MIN]
    tries = [("expected", C_init)]
    tries += [(f"start {k}", np.asarray(s, float)) for k, s in enumerate(starts or [])]
    ax = axis(cam)
    best = None
    for name, C0 in tries:
        # the zoom only: harvest mode puts the camera on the model's line (the pan is the pit's rows); a pan off it
        # shows in the sides' own fits below
        C = _rim_solve(cam, F, C0, P, N, side, rim, dirs=ax)
        if C is None or not (CZ_RANGE[0] <= C[2] <= CZ_RANGE[1]):
            continue
        ev = _rim_eval(cam, F, C, P, N, side, rim)
        key = (ev["inliers"], -(ev["rms_px"] or 9.0))
        if best is None or key > best[0]:
            best = (key, name, C, ev)
    if best is None:
        res["reason"] = "the pit's rim was not found from any start"
        res["secs"] = round(time.time() - t0, 2)
        return res
    _, name, C, ev = best
    inl = ev.pop("inl")
    found = ev.pop("found")
    seen_m = ev.pop("seen_mask")
    step = ev.pop("step")
    sides = {}
    for s_name in ("left", "right", "top", "lip", "near", "bottom"):
        # each side alone from its own steps (not only those on the whole fit), but the near side from its inliers: its
        # outside is the launch area and its inside row 0's buildings, so a found step there may be either
        sel = (inl if s_name == "near" else found) & (side == s_name)
        d = {"inliers": int((inl & (side == s_name)).sum()), "found": int(sel.sum()),
             "seen": int((seen_m & (side == s_name)).sum()), "of": int((side == s_name).sum())}
        if sel.sum() >= PIT_SIDE_MIN and s_name != "bottom":
            u = np.eye(3)[0 if s_name in SIDES_X else 1]
            Cs = _rim_solve(cam, F, C, P, N, side, rim, Rs=(8, 8), sel=sel, dirs=u)
            d["shift"] = None if Cs is None else round(float((Cs - C) @ u), 4)
        sides[s_name] = d
    checked = {k: v for k, v in sides.items() if v.get("shift") is not None}
    missing = [k for k in expected if k not in checked or sides[k]["inliers"] < PIT_SIDE_FOUND * sides[k]["seen"]]
    lip = side == "lip"
    if (seen_m & lip).any():
        sides["lip"]["strong"] = int((inl & lip & (step > LIP_STEP)).sum())
        if sides["lip"]["strong"] < LIP_FOUND * sides["lip"]["seen"]:
            checked.pop("lip", None)
            missing += ["lip"] if "lip" not in missing else []
    res.update({"expected_sides": expected, "C": [round(float(v), 4) for v in C], "zoom": round(float((C - cam["C_base"]) @ -axis(cam)), 3),
                "start": name, "seen": ev["seen"], "inliers": ev["inliers"], "frac": round(ev["frac"], 3),
                "rms_px": None if ev["rms_px"] is None else round(ev["rms_px"], 2), "sides": sides,
                "max_side_shift": max((abs(v["shift"]) for v in checked.values()), default=None),
                "ncc": round(ev["frac"], 3), "secs": round(time.time() - t0, 2)})
    if ev["seen"] < PIT_MIN_POINTS:
        res["reason"] = f"only {ev['seen']} points of the pit's rim in view (at least {PIT_MIN_POINTS})"
    elif ev["frac"] < PIT_MIN_INLIERS:
        res["reason"] = (f"the pit's rim does not match the frame ({ev['inliers']} of {ev['seen']} rim points found "
                         f"on it, {ev['frac']:.2f} < {PIT_MIN_INLIERS})")
    elif missing:
        res["reason"] = (f"the pit's {' and '.join(missing)} rim should be in view but is not found where the camera "
                         "puts it")
    elif not any(s in checked for s in SIDES_X) or not any(s in checked for s in SIDES_Y):
        res["reason"] = ("the pit's rim shows too little to fix the camera (sides checked: "
                         f"{', '.join(checked) or 'none'}; needs a left or right side and the top, lip or near side)")
    elif max(y for _, y in tiles) + 1 >= land_size()[1] and not any(s in checked for s in ("top", "lip")):
        # the near side alone lets a pan along the pit through (its steps are often a building's): the rendered pit of
        # all 25 plots passed 0.3 tile either way on it
        res["reason"] = ("the pit fills the land's top edge and neither a top rim below that edge nor the land's lip "
                         "beside it is in view: nothing fixes the camera along the pit")
    elif res["max_side_shift"] > PIT_SIDE_TOL:
        bad = max(checked, key=lambda k: abs(checked[k]["shift"]))
        res["reason"] = (f"the pit's {bad} side, fitted alone, sits {checked[bad]['shift']:+.3f} tile from the camera "
                         f"on the harvest line (limit {PIT_SIDE_TOL}): the view is panned")
    else:
        res["ok"] = True
    return res


def render_pit(tiles, C, cam=None, blocks=(), seed=0, shape=(1509, 2560)):
    """A grey harvest-mode frame drawn from the camera model, for the tests of towns no frame was taken of: the desert
    (smooth noise, rocks) at the rim's height outside the pit's opening, the wall where a ray enters the opening and
    meets no floor, the floor margin, and on the purchased tiles `blocks` [(x, y, w, h, grey)] (buildings, fields,
    sites: any content, bright ones too) on dark floor; the launch area below the near rim, the black band on top.
    It draws the rim where rim_params puts it, so it tests the fit's reach over outlines, zooms and contents, not the
    rim's calibration (the real frames do that)."""
    cam = cam or load_camera()
    rim = rim_params(cam)
    rng = np.random.default_rng(seed)
    S = {(int(x), int(y)) for x, y in tiles}
    xs = [x for x, _ in S]
    ys = [y for _, y in S]
    y0 = min(ys)
    # the opening (and the floor below it): each tile's square, widened by the margin on each open side
    rects = []
    for x, y in S:
        rects.append((x - (rim["e_side"] if (x - 1, y) not in S else 0.0),
                      x + 1 + (rim["e_side"] if (x + 1, y) not in S else 0.0),
                      y - ((rim["e_near"] if y == y0 else rim["e_side"]) if (x, y - 1) not in S else 0.0),
                      y + 1 + (rim["e_top"] if (x, y + 1) not in S else 0.0)))
    R = np.asarray(cam["R"], float)
    C = np.asarray(C, float)
    H, W = shape
    u, v = np.meshgrid(np.arange(W, dtype=np.float32) + 0.5, np.arange(H, dtype=np.float32) + 0.5)
    d = np.stack([(u - cam["cx"]) / cam["f"], (v - cam["cy"]) / cam["f"], np.ones_like(u)], -1) @ R.astype(np.float32)

    def hit(z):
        t = (z - C[2]) / d[..., 2]
        return C[0] + t * d[..., 0], C[1] + t * d[..., 1]

    K = 32                                                               # raster cells a tile
    org = (min(xs) - 3, y0 - 3)
    rw, rh = (max(xs) + 4 - org[0]) * K, (max(ys) + 4 - org[1]) * K
    opening = np.zeros((rh, rw), bool)
    for a0, a1, b0, b1 in rects:
        opening[int(round((b0 - org[1]) * K)):int(round((b1 - org[1]) * K)),
                int(round((a0 - org[0]) * K)):int(round((a1 - org[0]) * K))] = True
    content = np.full((rh, rw), np.nan)
    for x, y, w, h, g in blocks:
        content[int((y - org[1]) * K + 2):int((y + h - org[1]) * K - 2),
                int((x - org[0]) * K + 2):int((x + w - org[0]) * K - 2)] = g

    def look(a, gx, gy, fill):
        i = np.floor((gy - org[1]) * K).astype(np.int64)
        j = np.floor((gx - org[0]) * K).astype(np.int64)
        ok = (i >= 0) & (j >= 0) & (i < a.shape[0]) & (j < a.shape[1])
        out = np.full(gx.shape, fill, dtype=a.dtype)
        out[ok] = a[i[ok], j[ok]]
        return out

    def inside(gx, gy):
        return look(opening, gx, gy, False)
    lo = (min(xs) - 30, y0 - 30)
    field = ndimage.gaussian_filter(rng.normal(0, 1, (int((max(ys) + 60 - lo[1]) * 8), int((max(xs) + 60 - lo[0]) * 8))),
                                    3.0)
    field /= field.std()
    rocks = ndimage.gaussian_filter((rng.random(field.shape) > 0.995).astype(float), 6.0)
    rocks = np.clip(rocks / rocks.max(), 0, 1) if rocks.max() > 0 else rocks

    def tex(gx, gy, a):
        co = [(gy - lo[1]) * 8, (gx - lo[0]) * 8]
        return ndimage.map_coordinates(a, co, order=1, mode="nearest")
    hx, hy = hit(rim["h"])
    fx, fy = hit(0.0)
    out = 118 + 16 * tex(hx, hy, field) + 60 * tex(hx, hy, rocks)           # desert and rocks
    launch = hy < y0 - rim["e_near"]
    out[launch] = (96 + 22 * tex(hx, hy, field) + 70 * tex(hx, hy, rocks))[launch]
    land_h = land_size()[1]
    op = (inside(hx, hy) | ((hy > land_h + rim["e_lip"]) & (hy < land_h + rim["e_lip"] + 1.2))) & ~launch  # + the trench
    fl = op & inside(fx, fy)
    out[op & ~fl] = (38 + 6 * tex(fx, fy, field))[op & ~fl]                 # the wall
    floor = 50 + 8 * tex(fx, fy, field)
    cg = look(content, fx, fy, np.nan)                                      # the town's content
    floor = np.where(np.isnan(cg), floor, np.nan_to_num(cg) + 14 * tex(fx * 3, fy * 3, field))
    out[fl] = floor[fl]
    out[v < MASK_BOXES[0][3]] = 0.0
    out = ndimage.gaussian_filter(out, 0.7) + rng.normal(0, 3.0, out.shape)
    return np.clip(out, 0, 255)


def rim_calibrate(frames, cam=None, x0=None):
    """The rim's height and margins (RIM: h, e_side, e_top, e_near, e_lip) that put the rim on the frames' steps at their
    known cameras: frames [(image, tiles, C, valid)]. Least squares on the found steps' offsets (Huber)."""
    cam = cam or load_camera()
    prep = [(_EdgeFrame(img, valid), rim_samples(tiles), np.asarray(C, float)) for img, tiles, C, valid in frames]
    keys = ("h", "e_side", "e_top", "e_near", "e_lip")

    def res(p):
        rim = dict(zip(keys, p))
        out = []
        for F, (P, N, side), C in prep:
            a, n, w = _rim_px(cam, C, P, N, side, rim)
            t, _, ok, _ = _rim_detect(F, a, n, w, 12)
            out.append(np.where(ok, t, 0.0))
        return np.concatenate(out)
    x0 = [RIM_DEFAULT[k] for k in keys] if x0 is None else x0
    r = optimize.least_squares(res, x0, loss="huber", f_scale=1.5, diff_step=1e-3)
    return dict(zip(keys, (float(v) for v in r.x))), float(np.sqrt(np.mean(r.fun ** 2)))


# ------------------------------------------------------------------------------------------------ selftest

def selftest():
    """The camera fixtures (truth.json camera_frames): each one's fit is accepted, the wheat fields sit within the
    tolerance, and, where the game recorded the launch with the cursor at a known pixel, the frame's calibration
    aims that pixel at the recorded angle."""
    import harvest_aim as ha
    fails = 0

    def rep(ok, msg):
        nonlocal fails
        fails += not ok
        print(("PASS " if ok else "FAIL ") + msg)
    cam = load_camera()
    calib = ha.load_calib()
    for name, t in ha.truth()["camera_frames"].items():
        path = os.path.join(FIX_DIR, f"{name}.png")
        r = fit(path, [tuple(v) for v in t["wheat"]], cam)
        if not r["ok"]:
            rep(False, f"camera {name}: {r.get('reason')}")
            continue
        msg = (f"camera {name}: C {r['C']} (zoom {r['zoom']:+.2f} along the axis), NCC {r['ncc']:.3f}, "
               f"{r['n_seen']} fields, worst {r['max_field_px']:.2f} px")
        ok = True
        if t.get("C_expect"):
            d = float(np.linalg.norm(np.array(r["C"]) - t["C_expect"]))
            ok &= d < t.get("C_tol", 0.3)
            msg += f"; {d:.3f} tile from the expected camera"
        if t.get("angle") is not None:
            fc = frame_calib(cam, r["C"], calib)
            a = ha.pixel_angle(fc, t["cursor"], t["x_world"])
            err = a - t["angle"]
            tol = t.get("angle_tol", 0.05)
            ok &= abs(err) <= tol
            msg += f"; cursor {t['cursor']} aims {a:.3f}, the game recorded {t['angle']:.3f} ({err:+.3f}, limit {tol})"
            if t.get("preview"):  # the preview read back in that camera against the recorded launch
                d = ha.detect(path, fc, expect_x=t["x_world"])
                okp, m, _ = ha.check(d, t["x_world"], t["angle"])
                ok &= okp
                msg += f"; preview: {m}"
        rep(ok, msg)
    for ok, msg in selftest_town(cam):
        rep(ok, msg)
    for ok, msg in selftest_pit(cam):
        rep(ok, msg)
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return fails == 0


TOWN_FIXTURES = os.path.join(FIX_DIR, "town-frames.json")


def town_fixture(name, flip=False):
    """(full-size grey frame, town cells, fixture dict) of a town-frames.json fixture (a crop pasted at its place)."""
    f = json.load(open(TOWN_FIXTURES))["frames"][name]
    crop = np.asarray(Image.open(os.path.join(FIX_DIR, f["frame"])), dtype=float)
    g = np.zeros((1509, 2560))
    x0, y0 = f["crop"][:2]
    g[y0:y0 + crop.shape[0], x0:x0 + crop.shape[1]] = crop[::-1, ::-1] if flip else crop
    return g, [(k, x, y, w, h, [tuple(c) for c in rel]) for k, x, y, w, h, rel in f["cells"]], f


def selftest_town(cam):
    """The town fit on real frames (town-frames.json) with the stored appearances (data/ref/town, learned from the
    08:32-09:05 frames of 3 Dec): the standard view of 05:18 (a field emptied: the wheat fit refused it live) and of
    07:00 (another layout), and 05:18's first frame one zoom step out (its camera from 05:32's own wheat fit at that
    view); a frame turned upside down is refused. Yields (ok, message)."""
    import time
    ax = axis(cam)
    tpl = town_load()
    yield len(tpl) >= 40, f"{len(tpl)} kinds of cell stored for the town fit ({paths.rel(TOWN_DIR, ROOT)})"
    std = json.load(open(TOWN_FIXTURES))["frames"]["town0518"]["expect_C"]
    for name in ("town0518", "town0700", "town0518out"):
        g, cells, f = town_fixture(name)
        t = time.time()
        r = town_fit(g, cells, cam, init=std, tpl=tpl)
        dt = time.time() - t
        d = np.asarray(r["C"]) - f["expect_C"]
        along = float(d @ ax)
        across = float(np.linalg.norm(d - along * ax))
        yield (r["ok"] and across <= 0.02 and abs(along) <= 0.15,
               f"town fit {name}: camera {r['C']}, {across:.4f} tile across and {along:+.3f} along from the expected "
               f"(limits 0.02, 0.15), NCC {r['ncc']:.3f}, {r['n_known']:.0f} cells known, quarters within "
               f"{r['max_quad_shift']} tile, {dt:.1f} s" + ("" if r["ok"] else f": {r['reason']}"))
    g, cells, f = town_fixture("town0518", flip=True)
    r = town_fit(g, cells, cam, init=std, tpl=tpl)
    yield not r["ok"], f"town fit of 05:18 upside down: refused ({r.get('reason')})"
    # a kind with no stored appearance is left out: the same frame with every wheat field's kind unknown still fits
    g, cells, f = town_fixture("town0518")
    cells2 = [(k + "-unseen" if k.startswith("kWheatField") else k, *rest) for k, *rest in cells]
    r = town_fit(g, cells2, cam, init=std, tpl=tpl)
    d = np.asarray(r["C"]) - std
    yield (r["ok"] and float(np.linalg.norm(d)) <= 0.15,
           f"town fit of 05:18 with the wheat fields of no known kind: {r['n_known']:.0f} cells known, camera "
           f"{float(np.linalg.norm(d)):.3f} tile from the standard view ({'accepted' if r['ok'] else r.get('reason')})")


PIT_FRAMES = os.path.join(FIX_DIR, "pit-frames.json")
PIT_TOWNS = os.path.join(FIX_DIR, "pit-towns.json")


def plot_tiles(plots):
    """The tiles of purchased plots (chunk x, chunk y), as save_layout.purchased_tiles gives them."""
    import save_layout
    return sorted((cx * save_layout.CHUNK_W + i, cy * save_layout.CHUNK_H + j) for cx, cy in plots
                  for i in range(save_layout.CHUNK_W) for j in range(save_layout.CHUNK_H))


def _block_grey(t):
    """A building's grey in render_pit: fields bright (the gold), boulders light, forests mid, sites and the rest
    spread by name."""
    import zlib
    return {"kWheatField": 175, "kDenseWheat": 175, "kForest": 95, "kBoulder": 150, "site": 120}.get(
        t, 60 + zlib.crc32(t.encode()) % 110)


def pit_frame(name):
    """(grey frame, valid mask or None, tiles, ZoomDist, fixture dict) of a pit-frames.json frame."""
    f = json.load(open(PIT_FRAMES))["frames"][name]
    if f.get("town_fixture"):
        g, _, tf = town_fixture(f["town_fixture"])
        valid = np.zeros(g.shape, bool)
        x0, y0, x1, y1 = tf["crop"]
        valid[y0:y1, x0:x1] = True
    else:
        g, valid = gray(os.path.join(FIX_DIR, f["frame"])), None
    return g, valid, plot_tiles(f["plots"]), float(f["zoom_dist"]), f


def _pit_view_fit(model, img, tiles, Z, cam, valid=None):
    """The pit fit and the guard of a frame against the view at ZoomDist Z of these tiles: (accepted, fit, guard
    message)."""
    import harvest_model as hm
    b = (min(x for x, _ in tiles), min(y for _, y in tiles), max(x for x, _ in tiles) + 1, max(y for _, y in tiles) + 1)
    rows, start = hm.pit_rows(b), hm.zoom_out_view(hm.pit_rows(b), hm.pit_cols(b))
    starts = [hm.guard_camera(model, hm.ladder_zoom(k, start), rows) for k in range(9)]
    if start > hm.ZOOM_MAX:
        starts.append(hm.guard_camera(model, hm.ZOOM_MAX, rows))
    r = pit_fit(img, tiles, cam, init=hm.guard_camera(model, Z, rows), starts=starts, valid=valid)
    if not r["ok"]:
        return False, r, r["reason"]
    ok, msg, _ = hm.guard(model, Z, r["C"], rows)
    return ok, r, msg


def _shifted(g, dx, dy):
    """The frame moved dx, dy pixels (a pan the job did not make), the uncovered edge black."""
    out = np.zeros_like(g)
    h, w = g.shape
    out[max(0, dy):h + min(0, dy), max(0, dx):w + min(0, dx)] = g[max(0, -dy):h - max(0, dy), max(0, -dx):w - max(0, dx)]
    return out


def selftest_pit(cam, towns=None):
    """The pit fit, for any town. Real frames (pit-frames.json: the 16 x 24 pit at ZoomDist 90, the 16 x 18 pit at
    56.6, 59.05 and 65.6, four layouts): each is accepted as its own view, refused as the view one wheel notch in or
    out, and refused moved 12 px (a pan). Rendered frames (render_pit) of the towns of pit-towns.json (the grown pit,
    02:30, the demo town, one plot with nothing or only sites on it, an L-shaped pit, all 25 plots, the grown town
    without wheat or boulders and with every building a site): the standard view of each is accepted (all 25 plots: refused,
    nothing fixes the camera along a pit that owns the land's whole top edge), the view a notch
    off is refused, and a pan of 0.2 tile is refused. Yields (ok, message)."""
    import time
    import harvest_model as hm
    model = hm.load_model()
    for name in json.load(open(PIT_FRAMES))["frames"]:
        g, valid, tiles, Z, f = pit_frame(name)
        t = time.time()
        ok, r, msg = _pit_view_fit(model, g, tiles, Z, cam, valid)
        dt = time.time() - t
        yield ok and dt < 3.0, (f"pit fit, real frame {name} (ZoomDist {Z:.2f}): {'accepted' if ok else 'REFUSED'} "
                                f"({msg}); rim {r.get('inliers')}/{r.get('seen')} found, rms {r.get('rms_px')} px, "
                                f"sides within {r.get('max_side_shift')} tile; {dt:.2f} s")
        for k in (-1, 1):
            okw, rw, mw = _pit_view_fit(model, g, tiles, Z * hm.NOTCH ** k, cam, valid)
            yield not okw, f"  {name} taken for the view one notch {'out' if k < 0 else 'in'}: refused ({mw})"
        if Z > hm.ZOOM_MAX:  # a pit harvest mode opens past the zoom-out limit (19:05): never the view at 90
            ok9, r9, m9 = _pit_view_fit(model, g, tiles, hm.ZOOM_MAX, cam, valid)
            yield not ok9, f"  {name} taken for the zoom-out limit {hm.ZOOM_MAX:.0f}: refused ({m9})"
        okp, rp, mp = _pit_view_fit(model, _shifted(g, 12, 12), tiles, Z,
                                    cam, None if valid is None else _shifted(valid.astype(float), 12, 12) > 0.5)
        yield not okp, f"  {name} moved 12 px (a pan): refused ({mp})"
        # pure pans of a few pixels: across the pit (x) refused. Along it (y), 4 px (0.07-0.09 tile) either way is a
        # KNOWN LIMIT of the rim alone (it reads as a zoom step): the job's scenery reference refuses it (any shift of
        # 2 px) from a view's second frame on; reported here, not failed, so a change shows
        # a pit at the land's top edge: larger pans along it, where the lip met desert texture before LIP_STEP / LIP_FOUND
        far = ([(0, d, True) for d in (-60, -40, -36, -24, -20, 20, 36, 40)] if "full" in name else [])
        for dx, dy, must in [(6, 0, True), (-6, 0, True), (0, 4, False), (0, -4, False)] + far:  # must: must be refused
            oks, rs, ms = _pit_view_fit(model, _shifted(g, dx, dy), tiles, Z, cam,
                                        None if valid is None else _shifted(valid.astype(float), dx, dy) > 0.5)
            if not must:
                print(f"NOTE   {name} moved {dy:+d} px down the screen: {'accepted (known limit)' if oks else 'refused'}")
            else:
                yield not oks, f"  {name} moved ({dx}, {dy}) px: refused ({ms})"
    data = json.load(open(PIT_TOWNS))["towns"]
    for name in (towns or data):
        tw = data[name]
        tiles = plot_tiles(tw["plots"])
        b = (min(x for x, _ in tiles), min(y for _, y in tiles), max(x for x, _ in tiles) + 1,
             max(y for _, y in tiles) + 1)
        sv = hm.standard_view(model, b)
        rows = sv["rows"]
        blocks = [(x, y, w, h, _block_grey(t)) for x, y, w, h, t in tw["blocks"]]
        if not sv["shows_pit"]:
            yield False, f"town {name}: no view on the ladder shows the pit {b}"
            continue
        g = render_pit(tiles, sv["guard_camera"], cam, blocks, seed=len(name))
        t = time.time()
        ok, r, msg = _pit_view_fit(model, g, tiles, sv["zoom_dist"], cam)
        dt = time.time() - t
        yield (ok or bool(tw.get("no_far_side"))) and dt < 3.0, (f"pit fit, rendered town {name} ({len(tw['plots'])} plots, {len(tw['blocks'])} "
                                f"buildings, pit {b}): standard view {sv['key']} ({sv['notches_in']} notches in) "
                                f"{'accepted' if ok else 'REFUSED'} ({msg}); rim {r.get('inliers')}/{r.get('seen')}, "
                                f"{dt:.2f} s")
        if tw.get("no_far_side"):  # a pit that owns every top plot: no lip, so never accepted (a known limit)
            yield not r["ok"] and "nothing fixes the camera along the pit" in r["reason"], \
                f"  {name}: refused, as its whole top rim is on the land's edge ({msg})"
            continue
        n, z0 = sv["notches_in"], sv["zoom_out"]
        Zw = (hm.ladder_zoom(n + 1, z0) if hm.ladder_zoom(n + 1, z0) < sv["zoom_dist"] - 1e-6
              else hm.ladder_zoom(n - 1, z0))
        gw = render_pit(tiles, hm.guard_camera(model, Zw, rows), cam, blocks, seed=len(name))
        okw, rw, mw = _pit_view_fit(model, gw, tiles, sv["zoom_dist"], cam)
        okw = okw or (rw.get("ok") and hm.match_view(model, sv, rw["C"])[0])
        yield not okw, f"  {name}: the game at ZoomDist {Zw:.2f} (a notch missed): refused ({mw})"
        for a_ in sv["also"]:
            # opened past the zoom-out limit: after a turn in (harvest mode already open), out stops at 90. That view
            # is not the standard one, but the job accepts it as itself and aims in it
            ga = render_pit(tiles, a_["guard_camera"], cam, blocks, seed=len(name))
            oka, ra, ma = _pit_view_fit(model, ga, tiles, sv["zoom_dist"], cam)
            okm, mm, _, vm = (hm.match_view(model, sv, ra["C"]) if ra.get("ok")
                              else (False, ra.get("reason"), {}, None))
            yield (not oka and okm and vm is a_), (f"  {name}: the game at {a_['key']} ({a_['why']}): not the "
                                                    f"standard view, accepted as {vm and vm['key']} ({mm})")
        # small pans: across the sides (x) and along them (y: the far rim, which every standard view shows). KNOWN
        # LIMIT: a y pan of -0.08 tile (towards the launcher) is accepted on the grown town and town0230 (it
        # reads as +0.06..0.14 tile along the view axis, inside the guard), and on the real frames 4 px either way is
        # (above): the y pan is the scenery reference's to refuse, which it does from a view's second frame on
        pans = ([0.2, 0.2, 0.0], [0.08, 0.0, 0.0], [0.0, 0.08, 0.0], [0.0, 0.3, 0.0], [0.0, -0.3, 0.0])
        for pan in pans if name in ("grown", "town0230", "starter", "grown30", "grown30full") else pans[:1]:
            gp = render_pit(tiles, np.asarray(sv["guard_camera"]) + pan, cam, blocks, seed=len(name))
            okp, rp, mp = _pit_view_fit(model, gp, tiles, sv["zoom_dist"], cam)
            okp = okp or (rp.get("ok") and hm.match_view(model, sv, rp["C"])[0])
            yield not okp, f"  {name}: panned {pan[:2]} tile: refused ({mp})"


# ------------------------------------------------------------------------------------------------ CLI

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument("image")
    f.add_argument("--plan")
    f.add_argument("--save")
    f.add_argument("--json", action="store_true")
    f.add_argument("--overlay")
    c = sub.add_parser("calibrate")
    c.add_argument("--write", action="store_true")
    tf = sub.add_parser("town-fit", help="the camera of a frame from the town of a save (buildings, boulders, free "
                                         "cells)")
    tf.add_argument("image")
    tf.add_argument("--save", required=True)
    tf.add_argument("--init", help="start camera x,y,z (default: the standard view's guard camera)")
    tl = sub.add_parser("town-learn", help="store how each kind of cell looks, from a frame whose camera is known")
    tl.add_argument("image")
    tl.add_argument("--save", required=True)
    tl.add_argument("--camera", help="x,y,z (default: the standard view's guard camera: a frame the scenery "
                                     "confirmed)")
    tl.add_argument("--only-new", action="store_true")
    rc = sub.add_parser("rim-calibrate", help="the pit rim's height and margins from the real frames of "
                                             "pit-frames.json at their views' model cameras")
    rc.add_argument("--write", action="store_true")
    pf = sub.add_parser("pit-fit", help="the camera of a frame from the pit's rim alone")
    pf.add_argument("image")
    pf.add_argument("--save", required=True)
    sub.add_parser("selftest")
    sp = sub.add_parser("selftest-pit", help="the pit fit's test matrix only")
    sp.add_argument("--towns", help="comma-separated towns of pit-towns.json (default: all)")
    a = ap.parse_args()
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    if a.cmd == "selftest-pit":
        fails = 0
        for ok, msg in selftest_pit(load_camera(), a.towns.split(",") if a.towns else None):
            fails += not ok
            print(("PASS " if ok else "FAIL ") + msg)
        print("ALL PASS" if not fails else f"{fails} FAILED")
        sys.exit(1 if fails else 0)
    if a.cmd == "rim-calibrate":
        import harvest_model as hm
        model = hm.load_model()
        frames = []
        for name in json.load(open(PIT_FRAMES))["frames"]:
            g, valid, tiles, Z, _ = pit_frame(name)
            rows = max(y for _, y in tiles) + 1 - min(y for _, y in tiles)
            frames.append((g, tiles, hm.guard_camera(model, Z, rows), valid))
        rim, rms = rim_calibrate(frames)
        print(f"rim {json.dumps({k: round(v, 4) for k, v in rim.items()})}: the found steps sit {rms:.2f} px RMS from it")
        if a.write:
            c = json.load(open(CAMERA_PATH))
            c["rim"] = rim
            json.dump(c, open(CAMERA_PATH, "w"), indent=1)
            print(f"wrote {os.path.relpath(CAMERA_PATH, ROOT)}")
        return
    if a.cmd == "pit-fit":
        import harvest_aim as ha
        import harvest_model as hm
        import save_layout
        root = save_layout.parse(open(a.save, "rb").read())
        sv = hm.standard_view(hm.load_model(), ha.town_bounds(root))
        r = pit_fit(a.image, sorted(save_layout.purchased_tiles(root)), init=sv["guard_camera"],
                    starts=[v["guard_camera"] for v in sv["ladder"]])
        g = hm.guard(hm.load_model(), sv["zoom_dist"], r["C"], sv["rows"]) if r.get("C") else (False, "not fitted")
        print(json.dumps({**r, "standard_view": sv["key"], "guard": {"ok": g[0], "message": g[1]}}))
        return
    if a.cmd in ("town-fit", "town-learn"):
        import harvest_aim as ha
        import harvest_model as hm
        import save_layout
        root = save_layout.parse(open(a.save, "rb").read())
        given = a.init if a.cmd == "town-fit" else a.camera
        if given:
            C = [float(v) for v in given.split(",")]
        else:
            model = hm.load_model()
            C = hm.standard_view(model, ha.town_bounds(root))["guard_camera"]
        if a.cmd == "town-learn":
            added = town_learn(a.image, root, C, only_new=a.only_new)
            print(f"stored {len(added)} kinds ({sum(added.values())} sightings) in {paths.rel(TOWN_DIR, ROOT)}")
        else:
            r = town_fit(a.image, root, init=C)
            print(json.dumps(r))
        return
    if a.cmd == "calibrate":
        calibrate(a.write)
        return
    if a.save:
        import save_layout
        fields = wheat_from_save(save_layout.parse(open(a.save, "rb").read()))
    elif a.plan:
        fields = wheat_from_plan(a.plan)
    else:
        raise SystemExit("give --plan or --save for the wheat fields")
    cam = load_camera()
    r = fit(a.image, fields, cam)
    if a.overlay and r.get("C"):
        overlay(a.image, cam, r["C"], fields, a.overlay)
    if a.json:
        print(json.dumps(r))
    else:
        print(("OK " if r["ok"] else "NOT OK ") + (r.get("reason") or "")
              + f" camera {r.get('C')} NCC {r.get('ncc')} fields seen {r.get('n_seen')} worst {r.get('max_field_px')} px")


if __name__ == "__main__":
    main()
