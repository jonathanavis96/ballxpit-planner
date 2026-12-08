#!/usr/bin/env python3
"""Aim a harvest by script: the harvest camera's calibration, the cursor target for a planned launch, reading the aim
preview line back from one screenshot, the camera check, and the screen states the harvest job needs.

Usage:
    python3 tools/harvest_aim.py target PLAN.json [--save SAVE.yankai] [--x WORLD] [--frame IMAGE]  # cursor pixel
    python3 tools/harvest_aim.py detect IMAGE [--plan PLAN.json] [--save SAVE.yankai] [--fixed] [--json]
                                                    # fit the frame's camera, read launch x and angle back
    python3 tools/harvest_aim.py state IMAGE                                        # harvest / dialog / town / ...
    python3 tools/harvest_aim.py selftest                                           # fixtures, see below
    python3 tools/harvest_aim.py refit [--write]          # re-fit the correction on the frames and the exact pairs
    python3 tools/harvest_aim.py make-fixtures [--shots DIR] [--only NAME ...]      # rebuild the fixtures

Any window size: everything here is in canonical pixels (2560 x 1509, the 2560 x 1440 game window from y 69). A frame of
another window says so in its own bytes and is brought here by tools/game_view.py: load_rgb gives its picture (scaled
by height about the centre), ui_grey its panels (they scale by whole steps and hang on the window's edges), and the
points given out are canonical points of the picture, which the host turns back into the window's pixels.

Geometry (notes/harvest-aim.md). Screenshots are the game monitor, 2560 x 1509 (scripts/act.ps1 `shot`). The
harvest camera is a perspective view; a homography maps tile-corner grid coordinates (x right, y up, a tile is 1 x 1,
world x = (gx - 0.5) * 1.125) to pixels; the game aims from the launcher (grid y -0.25) towards where the cursor
pixel's camera ray meets the ground, every frame, and clamps the angle to 20-160 degrees (notes/harvest-aim.md, "How
the game aims"). data/harvest-calib-1526.json is the first fit (wheat field centres in hv1). data/harvest-calib.json
is that fit with an affine correction in grid space (refit), fitted on the dotted aim preview of the fixture frames
whose launch the game recorded (data/fixtures/harvest/truth.json) and on the exact pairs in
data/harvest-aim-log.jsonl (the cursor pixel of a launch click and the launch the game recorded). cursor_target picks
the integer pixel whose aim is nearest the plan.

The harvest job no longer aims with this calibration: it normalises the view (the wheel out to the limit, then a fixed
number of notches in) and aims with the game-camera model's camera of that standard view (tools/harvest_model.py;
notes/harvest-aim.md, "The standard view"). This file keeps the 15:26 calibration (the fixtures, `detect`, the
global camera's anchor in tools/harvest_camera.py calibrate), the cursor target, the preview reader and the screen
states. `detect` and `target --frame` still carry the calibration to a frame's fitted camera (frame_calibration)
when they know the wheat fields (--plan or --save); that transfer is 0.03-0.25 degree off away from 15:26 (the fit's
zoom), so it is for reading, not for aiming; --fixed reads with the 15:26 calibration.

Reading the preview: pale pink dots (about RGB 222, 182, 215, 2-7 px). From the dots in the band just above the
launch row, follow the chain of dots on one straight line (the first segment, before any bounce), fit a line in grid
space, and read the angle and where the line crosses the launch row (the launcher's x). The dots are rasterised at
about 3 px and partly hidden behind wheat, so a short first segment reads less exactly than a long one: each result
carries the angle's standard error, and the check's angle tolerance is max(0.5 degrees, 2.5 sigma).

Notices: dialog_kind tells While You Were Gone, a character unlock and the harvest summary apart by their titles
(data/ref/dialog_*.png), for the job to close them; any other dialog is unknown.

Fixtures (data/fixtures/harvest/): real frames from shots/inventory, everything outside the boxes the tests need
blacked out (PNG, exact colours). truth.json holds what the game recorded for each launch and why it is trusted.
"""
import argparse
import json
import math
import os
import sys
import time

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.signal import fftconvolve

import paths  # tools/paths.py
import game_view as gv  # tools/game_view.py: a window of any size as the canonical frame below

# packaged in the helper .exe (packaging/helper.spec) the data folder is in the unpacked bundle, not beside this file
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TILE = 1.125
LAUNCH_GY = -0.25
AIM_MIN, AIM_MAX = 20.0, 160.0
PIXEL_TOL = 0.002           # degrees: a cursor pixel this close to the planned aim is as good as exact
W, H_PX = 2560, 1509
CALIB_PATH = os.path.join(ROOT, "data", "harvest-calib.json")
AIM_LOG_PATH = os.path.join(ROOT, "data", "harvest-aim-log.jsonl")
BASE_CALIB_PATH = os.path.join(ROOT, "data", "harvest-calib-1526.json")
FIX_DIR = os.path.join(ROOT, "data", "fixtures", "harvest")
REF_DIR = os.path.join(ROOT, "data", "ref")
DOT_RGB = (222, 182, 215)
RED_RGB = (185, 55, 60)

# Screen areas (game-monitor pixels). The cursor stays inside SAFE and out of the UI panels, and away from the edges
# (the mouse at an edge pans the camera in town view).
SAFE = (80, 150, 2480, 1430)
UI_BOXES = [(30, 50, 570, 310),      # Harvest Clock panel
            (1470, 50, 2560, 190),   # resources bar
            (1880, 1220, 2560, 1509)]  # Zoom / View Workers / Launch prompts
# Static scenery outside the pit, compared with data/ref/harvest_cam_<name>.png (from hv1) to check the camera.
CAM_BOXES = {"desert": (1750, 250, 2150, 650), "rocksL": (60, 1180, 460, 1440), "rocksR": (1750, 1100, 2000, 1300)}
CAM_MIN_NCC = {"desert": 0.85, "rocksL": 0.95, "rocksR": 0.95}
CLOCK_BOX = (120, 150, 470, 205)             # "Harvest Clock" label (harvest mode, before and during a harvest)
SIDEBAR_BOX = (95, 595, 185, 690)            # the Rearrange (4 arrows) sidebar icon: the town view
HARVEST_BUTTON = (137, 1085)                 # the scythe sidebar icon: opens harvest mode (5th icon, 220 px pitch)
HARVEST_BUTTON_BOX = (95, 1040, 185, 1135)
DIALOG_SEARCH = (850, 500, 1710, 1320)       # where a "Cool" button can be
# The town's Build menu: its X and the Economy tab above it, both hung top left (a player's Buy job, 8 December). The
# job closes it with that X; both templates must match, lit, so no other screen is clicked.
BUILD_CLOSE_BOX = (12, 176, 118, 282)         # data/ref/build_close.png
BUILD_TAB_BOX = (212, 88, 410, 140)           # data/ref/build_tab.png
BUILD_BRIGHT_MIN = 90       # 95th percentile grey of each: the X 108, the tab 145; dimmed under a notice about 45
GAME_WINDOW = (0, 69, 2560, 1440)           # the game window inside the monitor shot (x, y, w, h): the menu rows
MENU_KEEP = (1040, 740, 1520, 1290)          # the menu rows, kept in the sparse fixtures
COOL_BOX_SUM2 = (1222, 1112, 1334, 1172)     # the word "Cool" on the summary button in sum2 (the template)
COOL_CENTRE_IN_TEMPLATE = (56, 30)           # click point inside data/ref/harvest_cool.png
# The notices the job closes by itself (data/ref/dialog_<kind>.png is the title cut at `title`; `cool` is where its
# Cool button can be). Checked in this order: the character unlock is drawn over the harvest summary, so the summary
# title is still there (dimmed) under it. A title counts only when it is bright (on top) and its Cool button too.
# cut from: away "-.png" (and the 16:43 job frame), unlock end1, summary sum2 (shots/inventory, 2 December).
DIALOGS = {
    "unlock": {"title": (1055, 630, 1745, 685), "cool": (1150, 820, 1410, 915),
               "text": "You've unlocked a new character!"},
    "away": {"title": (1020, 515, 1535, 585), "cool": (1150, 960, 1410, 1050), "text": "While You Were Gone"},
    "summary": {"title": (1030, 375, 1520, 440), "cool": (1150, 1100, 1410, 1190), "text": "A Bountiful Harvest"},
    # the same summary without its buildings row (no building finished in the harvest): 320 px shorter, centred, so
    # the title 160 px lower and Cool 160 px higher (job 20261203-184412: 985 gold, 147 wheat, 95 wood, 267 stone)
    "summary-short": {"title": (1030, 535, 1520, 600), "cool": (1150, 935, 1410, 1020), "text": "A Bountiful Harvest",
                      "kind": "summary", "ref": "dialog_summary.png"},
}
# HarvestSummaryUI.Activate picks the title: "A Bountiful Harvest" when anything was gathered, else "A Hard Day's Work"
# when a building was finished, else "A Fruitless Endeavor"; it shows the resources row and the buildings row only when
# they have something, so the dialog has up to four heights. Only the first title has been seen (data/ref). A summary
# whose title is not matched (another title, another height, a hover card over it) is told by its Cool button instead:
# bright, in the dialogs' centre column, and not at the row of the unlock's or While You Were Gone's Cool (the top of
# the matched Cool template, measured on hv18, base1, sum2 and the 18:44 frame: unlock 832, away 972; summary 1112 and
# 952). The job accepts that only after a launch (helper/harvest.py close_notices).
COOL_COLUMN = (1150, 700, 1410, 1300)
NOT_SUMMARY_COOL_TOPS = {"unlock": 832, "away": 972}
COOL_ROW_TOL = 8
DIALOG_TITLE_MIN = 0.8      # NCC of the title (known titles score 1.00, every other frame of the day 0.27 at most)
DIALOG_BRIGHT_MIN = 160     # 95th percentile grey of a title / Cool on top (about 200-245; dimmed underneath: 78-104)
DIALOG_KEEP = (980, 340, 1790, 720)          # the title band, kept in the sparse fixtures


def safe_box():
    """SAFE for the window of the last frame read (game_view.current): itself at 2560 x 1440."""
    return gv.current().safe_box(SAFE)


def ui_boxes():
    """UI_BOXES (the panels the cursor keeps off and the camera fits leave out) for the window of the last frame read:
    where its panels are in the canonical picture."""
    v = gv.current()
    return UI_BOXES if v.reference else [v.ui_box(b) for b in UI_BOXES]


# ------------------------------------------------------------------------------------------------ calibration

def load_calib(path=None):
    c = json.load(open(path or CALIB_PATH))
    c["H"] = np.array(c["H"], dtype=float)
    c["Hinv"] = np.linalg.inv(c["H"])
    return c


def correction_matrix(e11, e12, e21, e22, tx, ty=0.0, p0=(20.0, 0.0)):
    """3x3 affine A in grid space: true = A @ base, true = base + E (base - p0) + t."""
    E = np.array([[e11, e12], [e21, e22]])
    M = np.eye(2) + E
    b = np.array([tx, ty]) - E @ np.array(p0)
    A = np.eye(3)
    A[:2, :2] = M
    A[:2, 2] = b
    return A


def to_px(calib, gx, gy):
    v = calib["H"] @ np.array([gx, gy, 1.0])
    return v[0] / v[2], v[1] / v[2]


# The aim preview's dots are drawn about 0.2 % farther from the principal point than the game-camera model
# (tools/harvest_model.py) puts the ground they lie on: a radial image scale k about (cx, cy), the same at every view
# measured (ZoomDist 56.63 and 59.05 and the 15:26 camera). Fitted on the dots of the 17 frames whose launch the game
# recorded (`harvest_aim.py bent-frames --fit-scale`): 0.0018, 0.00176-0.00184 with any one frame left out. The
# wheat-field centres show -0.001 the other way, so the camera's scale is a compromise and the dots need their own.
# A constant shift or the preview drawn at a height fit the dots worse. Uncorrected, a launcher at the left edge of
# the standard view read 1.1-1.7 degrees low on a 0.7 tile first leg (3 Dec 05:53-06:10; 06:08 refused a good aim).
# preview_to_grid undoes it for a calibration made from the model (view_calib gives "pp"); the 15:26 calibration
# (data/harvest-calib.json) was fitted on preview dots and has it already. notes/harvest-aim.md, "The preview's scale".
PREVIEW_PX_SCALE = 0.0018


def unscale_preview(P, pp, k=PREVIEW_PX_SCALE):
    """Preview dot pixels (N x 2) with the preview's radial scale k about the principal point pp undone: the pixels
    the camera model maps to the ground the dots lie on. The one place it is undone: the aim read (preview_to_grid)
    and the model's refit (harvest_model.Problem, its 15:26 dots) both call it."""
    P = np.asarray(P, dtype=float).reshape(-1, 2)
    if pp is None or not k:
        return P
    pp = np.asarray(pp, dtype=float)
    return pp + (P - pp) / (1.0 + k)


def preview_to_grid(calib, P):
    """Preview dot pixels (N x 2) -> grid (N x 2): to_grid after undoing the preview's radial scale (PREVIEW_PX_SCALE
    about the principal point) when the calibration is the camera model's (it carries "pp")."""
    return to_grid(calib, unscale_preview(P, calib.get("pp"), calib.get("preview_scale", PREVIEW_PX_SCALE)))


def preview_to_px(calib, gx, gy):
    """Where the game draws a preview dot at grid (gx, gy): to_px with the preview's radial scale (preview_to_grid's
    inverse). For pretend frames (helper/fakehost.py)."""
    p = np.array(to_px(calib, gx, gy))
    pp = calib.get("pp")
    k = calib.get("preview_scale", PREVIEW_PX_SCALE)
    if pp is not None and k:
        p = np.asarray(pp, float) + (p - np.asarray(pp, float)) * (1.0 + k)
    return float(p[0]), float(p[1])


def to_grid(calib, P):
    """Pixels (N x 2) -> grid (N x 2)."""
    P = np.asarray(P, dtype=float).reshape(-1, 2)
    v = calib["Hinv"] @ np.c_[P, np.ones(len(P))].T
    return (v[:2] / v[2]).T


def world_to_gx(x):
    return x / TILE + 0.5


def gx_to_world(gx):
    return (gx - 0.5) * TILE


def angle_of(aim):
    return math.degrees(math.atan2(aim[1], aim[0]))


# ------------------------------------------------------------------------------------------------ cursor target

def _in_box(p, box):
    return box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]


CARD_MARGIN = 0.1   # tiles: the cursor's ground point stays this far from a cell that shows a hover card


def card_cells(L):
    """The cells (tile x, tile y) whose hover card the game draws when the cursor is over them: every cell of every
    building and resource tile of the town (layout.town_from_save's list). In harvest mode the card ("2/4" and the
    resource for a wheat field) is drawn at the cursor and can hide preview dots near it (cycle 7, 3 Dec 07:33)."""
    return {tuple(c) for b in L for c in b.cells()}


def _on_card(g, avoid, margin=CARD_MARGIN):
    """Whether grid point g is on, or within margin of, a cell in avoid (tile x = floor(gx), as layout's cells)."""
    if not avoid:
        return False
    return any((math.floor(g[0] + dx), math.floor(g[1] + dy)) in avoid
               for dx in (-margin, 0.0, margin) for dy in (-margin, 0.0, margin))


WIDER_FROM = 0.05    # degrees: a window of another size whose nearest pixel in the pit is farther off than this ...
WIDER_TILES = 8.0    # ... looks this far past the pit too (the aim is the ray's, wherever it meets the ground plane)


def cursor_target(calib, x_world, angle_deg, bounds=None, step=0.05, avoid=None):
    """_cursor_target, and at a window other than 2560 x 1440 (fewer rows: coarser pixels) one that looks past the
    pit's walls when no pixel over the pit aims within WIDER_FROM of the plan (a launcher at a side wall aiming at it:
    the ray leaves the pit within a tile or two). The game aims at where the cursor's ray meets the ground plane, which
    has no edge (CamMgr.GetWorldPos); the preview check after it decides as always."""
    if gv.current().reference:
        return _cursor_target(calib, x_world, angle_deg, bounds, step, avoid)
    try:
        tg, err = _cursor_target(calib, x_world, angle_deg, bounds, step, avoid), None
    except ValueError as e:
        tg, err = None, e
    if tg is not None and abs(tg["angle_error"]) <= WIDER_FROM:
        return tg
    b = bounds or (0.0, 0.0, 40.0, 30.0)
    try:
        wide = _cursor_target(calib, x_world, angle_deg, (b[0] - WIDER_TILES, b[1], b[2] + WIDER_TILES,
                                                          b[3] + WIDER_TILES), step, avoid)
    except ValueError:
        wide = None
    if wide is not None and (tg is None or abs(wide["angle_error"]) < abs(tg["angle_error"])):
        return {**wide, "past_the_pit": True}
    if tg is None:
        raise err  # type: ignore[misc]
    return tg


def _cursor_target(calib, x_world, angle_deg, bounds=None, step=0.05, avoid=None):
    """The cursor pixel for a launch from x_world at angle_deg: the farthest point of the aim ray that is on the pit
    floor (bounds = (gx0, gy0, gx1, gy1) in grid coords, the purchased area) and on a safe part of the screen, so a
    pixel of error turns the aim as little as possible. avoid: cells (card_cells) the cursor should not be over, as
    their hover card is drawn at the cursor: the farthest pixel off them within PIXEL_TOL in the ray's far half is
    taken; when there is none, the pixel chosen without cards, and "on_card" says so. Returns a dict with the pixel, its grid point, the angle the rounded pixel gives (it
    should equal angle_deg within a few hundredths of a degree) and "alternates": the next pixels to try (each at
    least a tile nearer the launcher than the one before, so a card moves; off the cards when there are such),
    for a retry when the preview reads too few dots (the scan runs down to 2 tiles from the launcher for them). A
    built-up town often has no free cell on the far half of the ray (the 3 Dec town: half the aims from x 16.7)."""
    if not (AIM_MIN <= angle_deg <= AIM_MAX):
        raise ValueError(f"angle {angle_deg:.3f} is outside the game's 20-160 degree range")
    gx0, gy0 = world_to_gx(x_world), LAUNCH_GY
    d = (math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg)))
    bx0, _, bx1, by1 = bounds or (0.0, 0.0, 40.0, 30.0)
    view, safe, panels = gv.current(), safe_box(), ui_boxes()
    best = None
    t = 1.0
    while t < 80:
        gx, gy = gx0 + t * d[0], gy0 + t * d[1]
        if not (bx0 + 0.1 <= gx <= bx1 - 0.1 and gy <= by1 - 0.1):
            break
        px = to_px(calib, gx, gy)
        if _in_box(px, safe) and not any(_in_box(px, b) for b in panels):
            best = (t, gx, gy, px)
        elif best is not None:
            break  # the first stretch that leaves the safe screen ends the search: never jump past a UI panel
        t += step
    if best is None:
        raise ValueError(f"no safe cursor point on the aim ray from x {x_world:.3f} at {angle_deg:.2f} degrees")
    # The game aims at the cursor's integer pixel, and one pixel turns the aim by 0.1-0.2 degrees out here. So pick
    # the pixel, among those next to the far stretch of the ray (the last 30 %, down to the last half when none of
    # those is within PIXEL_TOL), whose aim is nearest the plan: the farthest one within PIXEL_TOL, else the nearest.
    t_far = best[0]
    cands = {}
    t = t_far
    # with cells to avoid, the whole ray down to 2 tiles is scanned: free pixels nearer in, and the alternates
    t_low = min(2.0, 0.5 * t_far) if avoid else max(1.0, 0.5 * t_far)
    while t >= t_low:
        if not avoid and t < 0.7 * t_far and any(abs(c[0]) <= PIXEL_TOL for c in cands.values()):
            break  # the far 30 % had a pixel within PIXEL_TOL; only otherwise look down to half the ray
        px = to_px(calib, gx0 + t * d[0], gy0 + t * d[1])
        for pix in view.neighbours(px[0], px[1]):  # the window's own pixels (whole numbers at 2560 x 1440)
            if pix in cands or not _in_box(pix, safe) or any(_in_box(pix, b) for b in panels):
                continue
            g = to_grid(calib, [pix])[0]
            if not (bx0 + 0.1 <= g[0] <= bx1 - 0.1 and g[1] <= by1 - 0.1):
                continue
            got = math.degrees(math.atan2(g[1] - gy0, g[0] - gx0))
            cands[pix] = (got - angle_deg, float(np.hypot(g[0] - gx0, g[1] - gy0)), (float(g[0]), float(g[1])), t)
        t -= step / 2
    if not cands:
        raise ValueError(f"no safe cursor pixel on the aim ray from x {x_world:.3f} at {angle_deg:.2f} degrees")
    free = {p: c for p, c in cands.items() if not _on_card(c[2], avoid)}

    def best_of(pl):
        close = [p for p, c in pl.items() if abs(c[0]) <= PIXEL_TOL]
        return max(close, key=lambda p: pl[p][1]) if close else min(pl, key=lambda p: abs(pl[p][0]))

    def choose(pl, lo):
        """Off the cards within PIXEL_TOL and scanned at t >= lo, the farthest; else best_of over those scanned at
        t >= lo (all of pl when none): with lo the no-card scan's bound, the choice without cards."""
        far = {p: c for p, c in pl.items() if c[3] >= lo} or pl
        ok = [p for p in far if p in free and abs(far[p][0]) <= PIXEL_TOL]
        return max(ok, key=lambda p: far[p][1]) if ok else best_of(far)
    # the far half of the ray (not under 1 tile), as without cards: a nearer pixel turns the aim more per pixel of
    # camera error. Without cards: exactly the choice as it always was
    pix = choose(cands, max(1.0, 0.5 * t_far)) if avoid else best_of(cands)
    err, dist, g, _ = cands[pix]
    alts, rest = [], {p: c for p, c in cands.items() if c[1] <= dist - 1.0}
    while rest and len(alts) < 3:  # each next one a tile nearer again, so its card (if any) is elsewhere
        a = choose(rest, 0.0)
        alts.append({"px": a, "grid": rest[a][2], "dist_tiles": rest[a][1], "angle_at_pixel": angle_deg + rest[a][0],
                     "angle_error": rest[a][0]})
        rest = {p: c for p, c in rest.items() if c[1] <= rest[a][1] - 1.0}
    exp = (calib.get("expected_error_deg") or {}).get("loo_rms")
    return {"px": pix, "grid": g, "dist_tiles": dist, "angle_at_pixel": angle_deg + err, "angle_error": err,
            "candidates": len(cands), "expected_error_deg": exp, "on_card": _on_card(g, avoid),
            "free_candidates": len(free) if avoid else None, "alternates": alts}


def neighbour_targets(calib, x_world, px, radius, bounds=None, avoid=None):
    """The pixels within radius of px that the cursor may be put on (as cursor_target's: safe screen, pit floor, off the
    cells of avoid when px's own cell is), each as a target dict with the angle the model gives it. For the aim read
    from the game (helper/aimread.py), which hovers the ones whose corrected angle is nearest the plan."""
    gx0, gy0 = world_to_gx(x_world), LAUNCH_GY
    bx0, _, bx1, by1 = bounds or (0.0, 0.0, 40.0, 30.0)
    exp = (calib.get("expected_error_deg") or {}).get("loo_rms")
    view, safe, panels = gv.current(), safe_box(), ui_boxes()

    def in_pit(g):
        return bx0 + 0.1 <= g[0] <= bx1 - 0.1 and g[1] <= by1 - 0.1

    g0 = to_grid(calib, [px])[0]
    home, pit = _on_card(g0, avoid), in_pit(g0)   # a target past the pit's walls (cursor_target, WIDER_FROM) may stay there
    cx, cy = view.to_native(*px)
    out = []
    for i in range(-radius, radius + 1):
        for j in range(-radius, radius + 1):
            p = view.from_native(cx + i, cy + j)   # the window's own pixels (whole numbers at 2560 x 1440)
            if (i == 0 and j == 0) or not _in_box(p, safe) or any(_in_box(p, b) for b in panels):
                continue
            g = to_grid(calib, [p])[0]
            card = _on_card(g, avoid)
            if (pit and not in_pit(g)) or (card and not home):
                continue
            out.append({"px": p, "grid": (float(g[0]), float(g[1])), "on_card": card, "expected_error_deg": exp,
                        "dist_tiles": float(np.hypot(g[0] - gx0, g[1] - gy0)), "alternates": [],
                        "angle_at_pixel": math.degrees(math.atan2(g[1] - gy0, g[0] - gx0))})
    return out


# ---- the calibration from the game's own cursor positions (helper/aimread.py reads, with each aim, the ground point the
# game's camera gives the cursor: BasePlayer._mousePos). The game's pixel -> ground map is projective (a perspective ray
# meeting a plane), so four pixels give it exactly, whatever the zoom, the pan or the rotation: no camera is fitted.
PROBE_AT = ((0.22, 0.25), (0.75, 0.3), (0.25, 0.75), (0.72, 0.72), (0.5, 0.5))   # shares of the safe screen box
PROBE_TOL_PX = 1.5   # the fifth pixel against the map of the first four (a game drawn smaller than its window: 1 pixel)


def probe_pixels():
    """Five pixels spread over the safe screen, off the panels and the edges (an edge pans the view): the cursor is
    hovered there to read the game's pixel -> ground map (ground_calib)."""
    view, panels = gv.current(), ui_boxes()
    x0, y0, x1, y1 = safe_box()
    out = []
    for fx, fy in PROBE_AT:
        for k in range(12):   # a panel there: towards the middle of the screen
            t = 1.0 - k / 12.0
            p = (x0 + (0.5 + (fx - 0.5) * t) * (x1 - x0), y0 + (0.5 + (fy - 0.5) * t) * (y1 - y0))
            p = view.from_native(*view.to_native(*p))
            if not any(_in_box(p, b) for b in panels):
                break
        out.append(p)
    return out


def _homography(src, dst):
    """The 3 x 3 map src -> dst (N x 2 each, N >= 4), least squares on normalised points."""
    def norm(P):
        c = P.mean(0)
        s = math.sqrt(2) / max(1e-12, float(np.linalg.norm(P - c, axis=1).mean()))
        return np.array([[s, 0, -s * c[0]], [0, s, -s * c[1]], [0, 0, 1.0]])
    src, dst = np.asarray(src, float), np.asarray(dst, float)
    A, B = norm(src), norm(dst)
    rows = []
    for (x, y), (u, v) in zip((np.c_[src, np.ones(len(src))] @ A.T)[:, :2], (np.c_[dst, np.ones(len(dst))] @ B.T)[:, :2]):
        rows += [[x, y, 1, 0, 0, 0, -u * x, -u * y, -u], [0, 0, 0, x, y, 1, -v * x, -v * y, -v]]
    _, sv, Vt = np.linalg.svd(np.array(rows))
    if len(sv) < 8 or sv[7] < 1e-6 * sv[0]:
        raise ValueError("the points do not give a map (three on a line, or the same one)")
    H = np.linalg.inv(B) @ Vt[-1].reshape(3, 3) @ A
    return H / np.linalg.norm(H)


def ground_calib(pairs, pp=None, tol=None):
    """The calibration (load_calib's H / Hinv) of exact pairs [(pixel, (world x, world y)), ...]: the map of the first
    four, which must put every other pair within tol pixels (ValueError: the camera moved between the reads, or they
    are not this screen's), then the map of them all. "max_px": the worst pair, off the map of the first four."""
    tol = PROBE_TOL_PX if tol is None else tol
    px = np.array([p for p, _ in pairs], float)
    if len(px) < 5 or not np.isfinite(px).all() or not np.isfinite(np.array([w for _, w in pairs], float)).all():
        raise ValueError("five finite pairs are needed")
    grid = np.array([(w[0] / TILE + 0.5, w[1] / TILE + 0.5) for _, w in pairs], float)

    def to(H):
        v = np.c_[grid, np.ones(len(grid))] @ H.T
        return v[:, :2] / v[:, 2:]
    off = np.linalg.norm(to(_homography(grid[:4], px[:4])) - px, axis=1)
    worst = float(off.max())
    if not worst <= tol:
        raise ValueError(f"the game's cursor positions are not one view of the ground: {worst:.1f} px off")
    H = _homography(grid, px)
    return {"H": H, "Hinv": np.linalg.inv(H), "pp": pp, "view": "read", "zoom_dist": None, "max_px": worst,
            "pairs": [[list(p), list(w)] for p, w in pairs],
            "expected_error_deg": {"loo_rms": None, "source": "the game's own pixel -> ground map, read"}}


def ground_offset(calib, px, world):
    """Tiles between the ground point calib gives a pixel and the one the game read there."""
    g = to_grid(calib, [px])[0]
    return float(np.hypot(g[0] - (world[0] / TILE + 0.5), g[1] - (world[1] / TILE + 0.5)))


def town_bounds(root):
    """Grid bounds (gx0, gy0, gx1, gy1) of the purchased chunks of a parsed save (tools/save_layout.parse)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import save_layout
    tiles = save_layout.purchased_tiles(root)
    xs = [x for x, _ in tiles]
    ys = [y for _, y in tiles]
    return (min(xs), min(ys), max(xs) + 1, max(ys) + 1)


# ------------------------------------------------------------------------------------------------ the preview line

_DECODED: dict = {}  # the last few screenshots decoded (bytes -> game_view.Frame): a job looks at each several times


def frame(img):
    """A frame (file path, encoded bytes, a game_view.Frame, or an array: a canonical capture) as a game_view.Frame.
    Encoded bytes are decoded once (the last 4 kept): the same frame is read by screen_state, find_cool, the dot finder
    and the pause menu's classify. The frame's view becomes the current one (game_view.current)."""
    if isinstance(img, gv.Frame):
        return img
    if isinstance(img, np.ndarray):
        return gv.Frame(img)
    if isinstance(img, (bytes, bytearray)):
        img = bytes(img)
        f = _DECODED.get(img)
        if f is None:
            f = gv.decode(img)
            for old in list(_DECODED.values()):  # only the newest frame keeps its layers (up to 130 MB a frame)
                old.drop_layers()
            if len(_DECODED) >= 4:
                _DECODED.pop(next(iter(_DECODED), None), None)
            _DECODED[img] = f
        gv.set_current(f.view)
        return f
    return gv.decode(img)


def load_rgb(img):
    """The picture of a frame (file path, encoded bytes, Frame or array) as a canonical int16 RGB array: always a new
    array the caller may change, but for an array, which is returned as it is."""
    if isinstance(img, np.ndarray):
        return img
    return np.array(frame(img).world, dtype=np.int16)


def ui_grey(img, layer="ui"):
    """The panels of a frame (layer "ui" or "menu") in grey, canonical; a 2-d array is already that."""
    if isinstance(img, np.ndarray):
        return gray(img)
    return frame(img).grey(layer)


def find_dots(a, rgb=DOT_RGB, tol=30, region=None, min_size=2):
    """Centres (N x 2 pixels) of small blobs of colour rgb +- tol, sub-pixel by colour-weighted centroid."""
    x0, y0, x1, y1 = region or (0, 0, a.shape[1], a.shape[0])
    sub = a[y0:y1, x0:x1]
    m = np.all(np.abs(sub - np.array(rgb)) < tol, axis=-1)
    lab, k = ndimage.label(m)
    if k == 0:
        return np.zeros((0, 2))
    idx = range(1, k + 1)
    sizes = ndimage.sum(m, lab, idx)
    cs = ndimage.center_of_mass(m, lab, idx)
    P = np.array([(c[1] + x0, c[0] + y0) for c, s in zip(cs, sizes) if min_size <= s <= 60])
    if len(P) == 0:
        return np.zeros((0, 2))
    merged, used = [], np.zeros(len(P), bool)  # a dot split in two blobs by the scanline effect
    for i in range(len(P)):
        if used[i]:
            continue
        grp = np.nonzero(~used & (np.hypot(*(P - P[i]).T) < 4.5))[0]
        used[grp] = True
        merged.append(P[grp].mean(0))
    out = []
    col = np.array(rgb, dtype=float)
    yy, xx = np.mgrid[-4:5, -4:5]
    for x, y in merged:
        xi, yi = int(round(x)), int(round(y))
        if not (4 <= xi < a.shape[1] - 4 and 4 <= yi < a.shape[0] - 4):
            out.append((x, y))
            continue
        win = a[yi - 4:yi + 5, xi - 4:xi + 5].astype(float)
        w = np.clip(1 - np.sqrt(((win - col) ** 2).sum(-1)) / 70, 0, None) ** 2
        out.append((xi + (w * xx).sum() / w.sum(), yi + (w * yy).sum() / w.sum()) if w.sum() else (x, y))
    return np.array(out)


def fit_line(G):
    c = G.mean(0)
    _, _, vt = np.linalg.svd(G - c)
    d = vt[0]
    if d[1] < 0:
        d = -d
    return c, d


def first_segment(G, launch_gy=LAUNCH_GY, band=0.5, chains=None):
    """Indices of the dots of the first straight segment: start in the band just above the launch row, take the
    nearest dot going up, then keep adding the next dot along the line (forward, close to it) until none fits. A
    bounce turns the line, so the dots after it are off the fitted line or behind its end. chains: a list that gets
    every chain tried."""
    n = len(G)
    best = []
    starts = [i for i in range(n) if launch_gy - 0.05 < G[i, 1] < launch_gy + band]
    for s in starts:
        nxt = [j for j in range(n) if j != s and G[j, 1] - G[s, 1] > 0.03 and np.hypot(*(G[j] - G[s])) < 0.35]
        for j0 in sorted(nxt, key=lambda j: np.hypot(*(G[j] - G[s])))[:2]:
            ch = [s, j0]
            while True:
                if len(ch) > 2:
                    c, d = fit_line(G[ch])
                else:
                    c = G[ch[0]]
                    d = (G[ch[1]] - G[ch[0]]) / np.hypot(*(G[ch[1]] - G[ch[0]]))
                tl = (G[ch[-1]] - c) @ d
                cand = None
                for j in range(n):
                    if j in ch:
                        continue
                    v = G[j] - c
                    gap = v @ d - tl
                    perp = abs(v[0] * d[1] - v[1] * d[0])
                    if 0.05 < gap < 0.9 and perp < (0.06 if len(ch) > 3 else 0.1) and (cand is None or gap < cand[0]):
                        cand = (gap, j)
                if cand is None:
                    break
                ch.append(cand[1])
            if chains is not None:
                chains.append(ch)
            if len(ch) > len(best):
                best = ch
    return best


def _cross_x(Gc, launch_gy=LAUNCH_GY):
    c, d = fit_line(Gc)
    return c[0] + (launch_gy - c[1]) / d[1] * d[0]


def detect(img, calib=None, launch_gy=LAUNCH_GY, expect_x=None):
    """Read the launcher x and the aim angle from a harvest-mode screenshot. Returns a dict (see keys) or one with
    ok False and a reason. expect_x (world): the launcher x the save holds; used only by the sparse reading (far zoom)
    to pick, of the short chains it finds, one that passes the launcher (a bounce back makes a second short chain)."""
    calib = calib or load_calib()
    a = load_rgb(img)
    P = find_dots(a)
    res = {"ok": False, "n_dots_seen": int(len(P))}
    G = np.zeros((0, 2))
    if len(P) >= 3:
        G = preview_to_grid(calib, P)
        ch = first_segment(G, launch_gy)
    else:
        ch = []
    sparse = False
    if len(ch) < 4:
        # Zoomed far out the dots are 1 px and the wall in front hides the first tile above the launcher (17:40: three
        # dots over 0.8 tile). Read those too, as a weak reading: its sigma says how little it is worth.
        P1 = find_dots(a, tol=45, min_size=1)
        if len(P1) >= 3:
            G1 = preview_to_grid(calib, P1)
            tried: list = []
            ch1 = first_segment(G1, launch_gy, band=1.2, chains=tried)
            if expect_x is not None:
                gx0 = world_to_gx(expect_x)
                near = [c for c in tried if len(c) >= 3 and abs(_cross_x(G1[c], launch_gy) - gx0) < 0.3]
                ch1 = max(near, key=len) if near else []
            if len(ch1) >= 3 and len(ch1) > len(ch):
                P, G, ch, sparse = P1, G1, ch1, True
    if len(ch) < (3 if sparse else 4):
        # red dots in the band above the launch row, wherever the camera puts it
        band = np.array([to_px(calib, gx, gy) for gx in (0.0, 40.0) for gy in (launch_gy - 0.3, launch_gy + 3.0)])
        x0, y0 = np.clip(band.min(0), 0, [a.shape[1], a.shape[0]]).astype(int)
        x1, y1 = np.clip(band.max(0), 0, [a.shape[1], a.shape[0]]).astype(int)
        red = find_dots(a, RED_RGB, tol=35, region=(x0, y0, max(x1, x0 + 1), max(y1, y0 + 1)))
        # a red preview is a chain of red dots from the launch row (a red roof in the band is not)
        red_chain: list = []
        if len(red) >= 3:
            Gr = preview_to_grid(calib, red)
            tried_r: list = []
            red_chain = first_segment(Gr, launch_gy, band=1.2, chains=tried_r)
            if expect_x is not None:  # a red line starts at the launcher; red roofs in the band do not
                gx0 = world_to_gx(expect_x)
                near = [c for c in tried_r if len(c) >= 3 and abs(_cross_x(Gr[c], launch_gy) - gx0) < 0.3]
                red_chain = max(near, key=len) if near else []
        res["reason"] = ("no white aim preview line found above the launcher, only red dots (scenery, or a red preview)"
                         if len(red_chain) >= 3 else "no aim preview line found above the launcher")
        res["n_red_dots"] = int(len(red))  # information only: orange scenery reads as red dots (4 Dec 04:07)
        return res
    Gc = G[ch]
    c, d = fit_line(Gc)
    t = (Gc - c) @ d
    perp = (Gc - c) @ np.array([d[1], -d[0]])
    rms = float(np.sqrt(np.mean(perp ** 2)))
    # pixel noise floor: about 0.6 px per dot, in grid units at this place
    g1 = to_grid(calib, [to_px(calib, *c), np.array(to_px(calib, *c)) + [1, 0]])
    px_scale = float(np.hypot(*(g1[1] - g1[0])))
    s = max(rms, 0.6 * px_scale)
    spread = float(np.sqrt(((t - t.mean()) ** 2).sum()))
    sigma = math.degrees(s / spread) if spread > 0 else 99.0
    ang = math.degrees(math.atan2(d[1], d[0]))
    k = (launch_gy - c[1]) / d[1]
    gx = c[0] + k * d[0]
    res.update({"ok": True, "angle": ang, "angle_sigma": sigma, "x_world": gx_to_world(gx), "gx": gx,
                "n_dots": len(ch), "segment_tiles": float(t.max() - t.min()), "rms_tiles": rms, "sparse": sparse,
                "dots_px": [[round(float(x), 2), round(float(y), 2)] for x, y in P[ch]]})
    return res


# ------------------------------------------------------------------------------------------------ the bent preview

BENT_CORRIDOR = 0.3       # tiles: dots this close to the plan's predicted preview are read as the preview
BENT_KEEP = 0.06          # tiles: after the first fit, dots farther than this from the fitted line are dropped
BENT_MIN_DOTS = 3
BENT_RMS_MAX = 0.04       # tiles: the dots must follow the fitted bent line this closely (27 frames: 0.002-0.009)
BENT_SEARCH = (0.15, 3.0)  # the coarse search around the plan: +- tiles of x, +- degrees
BENT_SIGMA_MAX = 3.0      # degrees: a fit looser than this (too few dots, x and angle confounded) checks nothing
BENT_STRONG_PX = 0.6      # px: a full preview dot's centre error (find_dots tol 30; measured 0.39 px rms about the
                          # recorded launch's preview, 229 dots of the 23 recorded frames up to 3 Dec 07:22)
BENT_DOT_PX = 0.8         # px: a 1-px or pale dot (find_dots tol 45): measured 0.71 px rms (73 dots)
BENT_FAINT_PX = 1.2       # px: a dim dot found only in the corridor (faint_dots): measured 1.1 px rms (17 dots). Until
                          # 3 Dec both were 2.0, set so the 04:46 frame's sigma covered a bias that was really the
                          # preview's scale (PREVIEW_PX_SCALE); 2.0 made a 4-dot preview a guess (sigma 1.3-1.7)
BENT_CAM_PX = 0.5         # px: how well the camera model puts the launcher on screen. The launcher x is not free: the
                          # game takes it from the save (LastHarvestX, written by the job; recorded = plan in every
                          # job), so the fit holds x to the plan's within this camera error (a prior on dx). With x
                          # free, a preview with a short first leg trades x against the angle: 3 Dec 07:11 and 07:22
                          # (98.8 degrees, 2 + 2 dots) read -2.5 for a -0.01 launch, dx -0.02 tile (1.3 px)
BENT_ANGLE_FLOOR = 0.15   # degrees, added in quadrature to the angle's sigma: the camera model's own error. With many
                          # dots on a long bounce line the dots pin the angle to 0.05 degree, finer than the model
                          # camera holds (06:49 / 07:00: +0.34 / +0.28 with main's model of 2 Dec, -0.02 / +0.01 with
                          # the loop's refit of 3 Dec 07:24)
BENT_OPEN_EXTEND = 3.0    # world units: an open-ended BounceLine (harvest_sim.preview_polyline "open_end") is read this
                          # far past the simulator's end of it


def preview_grid(pr):
    """A predicted preview (preview_polyline's dict) as grid points, its last leg extended by BENT_OPEN_EXTEND when
    the game's end of it is not known (open_end: below the bottom face)."""
    Q = np.array([world_to_grid(q) for q in pr["pts"]])
    if pr.get("open_end") and len(Q) >= 2:
        v = Q[-1] - Q[-2]
        n = float(np.hypot(*v))
        if n > 0:
            Q = np.vstack([Q[:-1], Q[-1] + v / n * BENT_OPEN_EXTEND / TILE])
    return Q


def world_to_grid(p):
    return (p[0] / TILE + 0.5, p[1] / TILE + 0.5)


def faint_dots(a, region):
    """Dim preview dots inside region (x0, y0, x1, y1): the line is drawn at alpha 0.65, so over a lit patch or where
    the dot fades a dot reads (184, 132, 140) instead of (222, 182, 215). A small blob that is bright, red-dominant
    and bluer than green (warm sprites are greener than blue). Only for the corridor around a predicted preview."""
    x0, y0, x1, y1 = (int(v) for v in region)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(a.shape[1], x1), min(a.shape[0], y1)
    if x1 <= x0 or y1 <= y0:
        return np.zeros((0, 2))
    sub = a[y0:y1, x0:x1].astype(int)
    r, g, b = sub[..., 0], sub[..., 1], sub[..., 2]
    m = (r >= 150) & (b >= g + 4) & (r + g + b >= 420) & (r - g <= 70)
    lab, k = ndimage.label(m)
    if k == 0:
        return np.zeros((0, 2))
    idx = range(1, k + 1)
    sizes = ndimage.sum(m, lab, idx)
    cs = ndimage.center_of_mass(m, lab, idx)
    return np.array([(c[1] + x0, c[0] + y0) for c, s in zip(cs, sizes) if 1 <= s <= 40]).reshape(-1, 2)


def preview_dots(a, region=None, skip=None):
    """Preview dot centres (pixels): the 2-7 px dots and, zoomed far out, the 1-px ones (and with region, the dim
    ones there: faint_dots, except within skip = (x, y, radius px) of a point: the launcher sprite); one centre per
    dot (the first pass's centre wins). Returns (centres N x 2, each centre's error in px: BENT_STRONG_PX for a full
    dot, BENT_DOT_PX for the others)."""
    parts = [(find_dots(a), BENT_STRONG_PX), (find_dots(a, tol=45, min_size=1), BENT_DOT_PX)]
    if region is not None:
        F = faint_dots(a, region)
        if skip is not None and len(F):
            F = F[np.hypot(F[:, 0] - skip[0], F[:, 1] - skip[1]) > skip[2]]
        parts.append((F, BENT_FAINT_PX))
    keep, sig = [], []
    for P, e in parts:
        for p in P.reshape(-1, 2):
            if all(math.hypot(p[0] - k[0], p[1] - k[1]) > 3.0 for k in keep):
                keep.append(p)
                sig.append(e)
    return np.array(keep).reshape(-1, 2), np.array(sig, dtype=float)


def poly_dist(G, Q):
    """Distance of each point of G (N x 2) to the polyline Q (M x 2), and the index of the nearest segment."""
    G = np.asarray(G, float).reshape(-1, 2)
    Q = np.asarray(Q, float)
    best = np.full(len(G), np.inf)
    seg = np.zeros(len(G), int)
    for k, (A, B) in enumerate(zip(Q[:-1], Q[1:])):
        v = B - A
        L2 = float(v @ v) or 1e-12
        t = np.clip(((G - A) @ v) / L2, 0.0, 1.0)
        d = np.hypot(*(G - (A + t[:, None] * v)).T)
        better = d < best
        best[better] = d[better]
        seg[better] = k
    return best, seg


def read_bent(img, calib, predict, x_world, angle_deg, corridor=BENT_CORRIDOR, x_prior=True):
    """Read the whole aim preview (the first segment and the bounce line after the first hit) and fit the launch to
    it. predict(x_world, angle_deg) -> harvest_sim.preview_polyline's dict (world coordinates): the simulator's
    preview for a launch. The dots within `corridor` tiles of the plan's predicted preview are fitted: (x, angle)
    that put the predicted polyline nearest them (least squares on each dot's distance to it; a coarse search, then
    Nelder-Mead, dots more than BENT_KEEP off the first fit dropped, fitted again). Each dot is weighted by its
    centre error (BENT_STRONG_PX, BENT_DOT_PX, BENT_FAINT_PX), and x is held to x_world within the camera's error
    (BENT_CAM_PX, a prior): the game takes the launcher x from the save, and a free x trades against the angle on a
    short first leg (x_prior False: x free, for a launcher moved by the arrow keys, which is only within the job's x
    tolerance of x_world). A short first segment is otherwise no weakness: the bounce line turns with the aim (twice as fast
    off a flat face, faster off a circle), so the bend pins the angle; a bounce line below the bottom face is read as
    open-ended (preview_grid). The angle's sigma includes the camera's floor (BENT_ANGLE_FLOOR). Returns a dict; ok
    False with a reason when it cannot read."""
    from scipy.optimize import minimize
    t0 = time.monotonic()
    a = load_rgb(img)
    plan = predict(x_world, angle_deg)
    Q0 = preview_grid(plan)
    # the corridor's pixel box, for the dim-dot pass (the polyline sampled every 0.1 tile; 0.3 tile is < 40 px)
    samp = [Q0[k] + f * (Q0[k + 1] - Q0[k]) for k in range(len(Q0) - 1) for f in np.linspace(0, 1, 50)]
    S = np.array([to_px(calib, *q) for q in samp])
    S = S[np.isfinite(S).all(1)]
    box = (S[:, 0].min() - 40, S[:, 1].min() - 40, S[:, 0].max() + 40, S[:, 1].max() + 40) if len(S) else None
    l0 = np.array(to_px(calib, *Q0[0]))  # the launcher sprite covers the line's start: no dim dots within 0.1 tile
    P, P_err = preview_dots(a, box, (l0[0], l0[1], 0.1 * float(np.hypot(*np.subtract(to_px(calib, Q0[0][0] + 1, Q0[0][1]),
                                                                              l0)))))
    res = {"ok": False, "method": "bent", "n_dots_seen": int(len(P)), "plan_preview": [list(map(float, q)) for q in Q0],
           "plan_red": bool(plan.get("red")), "plan_shapes": list(plan.get("shapes", []))}
    if plan.get("red"):
        res["reason"] = ("the plan's first hit is a face looking straight down right at the launcher (below y -0.5): "
                         "the game draws that preview red and disables the launch (BallPreview.SetAimDirWorker)")
        return res
    if len(P) == 0:
        res["reason"] = "no preview dots on screen"
        return res
    G = preview_to_grid(calib, P)
    g1 = to_grid(calib, [l0, l0 + [1, 0]])
    px_scale = float(np.hypot(*(g1[1] - g1[0])))  # grid units per pixel at the launcher
    P_err = P_err * max(1.0, gv.current().s if not isinstance(img, np.ndarray) else 1.0)  # a window with fewer rows:
    # a dot's centre is as many of ITS pixels off (game_view: s canonical pixels each)
    W = 1.0 / (P_err * px_scale)  # each dot's weight: 1 / its centre error in grid units
    d0, _ = poly_dist(G, Q0)
    sel = d0 < corridor
    # a blob within BENT_FEW_SKIP of the launcher is its sprite: not counted towards the dots needed to fit (the fit
    # itself is unchanged), nor checked as one of a few dots
    real = sel & (np.hypot(*(G - Q0[0]).T) >= BENT_FEW_SKIP)
    if real.sum() < BENT_MIN_DOTS:
        sel = real
        res["reason"] = (f"only {int(sel.sum())} preview dots within {corridor} tile of the plan's predicted preview "
                         f"(need {BENT_MIN_DOTS} to fit)")
        # too few to fit: what each one says, for the model-aim sanity check (check_few)
        few = few_dots(G[sel], P[sel], P_err[sel], Q0, px_scale) if sel.any() else []
        if few:
            res["few"] = few
            res["plan_len_tiles"] = float(np.hypot(*np.diff(Q0, axis=0).T).sum())
        return res

    def resid(p, Gs):
        pr = predict(x_world + p[0] * TILE, angle_deg + p[1])
        if pr.get("red"):  # a trial launch the game would refuse: far from any fit (the plan itself is white)
            return np.full(len(Gs), 1.0)
        return poly_dist(Gs, preview_grid(pr))[0]

    sx_prior = BENT_CAM_PX * px_scale if (BENT_CAM_PX and x_prior) else None

    def cost(p, Gs, Ws):
        c = float(((resid(p, Gs) * Ws) ** 2).sum())
        return c + (p[0] / sx_prior) ** 2 if sx_prior else c

    def fit(Gs, Ws):
        sx, sa = BENT_SEARCH
        best = None
        for dx in np.linspace(-sx, sx, 7):
            for da in np.linspace(-sa, sa, 13):
                c = cost((dx, da), Gs, Ws)
                if best is None or c < best[0]:
                    best = (c, dx, da)
        r = minimize(lambda p: cost(p, Gs, Ws), [best[1], best[2]], method="Nelder-Mead",
                     options={"xatol": 1e-4, "fatol": 1e-10, "maxiter": 400})
        return r.x if r.fun <= best[0] else np.array(best[1:])

    Gs, Ws = G[sel], W[sel]
    p = fit(Gs, Ws)
    r1 = resid(p, Gs)
    keep = r1 < BENT_KEEP
    dropped = int((~keep).sum())
    if keep.sum() < BENT_MIN_DOTS:
        res["reason"] = (f"only {int(keep.sum())} dots within {BENT_KEEP} tile of the best-fitting predicted preview "
                         f"(of {len(Gs)} near it): the dots do not follow the predicted bent line")
        return res
    if dropped:
        Gs, Ws = Gs[keep], Ws[keep]
        p = fit(Gs, Ws)
    r = resid(p, Gs)
    rms = float(np.sqrt(np.mean(r ** 2)))
    pr = predict(x_world + p[0] * TILE, angle_deg + p[1])
    Qf = preview_grid(pr)
    _, seg = poly_dist(Gs, Qf)
    # sigma: each dot's centre error (its weight) through the Jacobian, scaled up when the residuals are larger than
    # those errors say (reduced chi-square over 1)
    chi2 = float(((r * Ws) ** 2).sum()) + ((p[0] / sx_prior) ** 2 if sx_prior else 0.0)
    dof = max(1, len(r) + (1 if sx_prior else 0) - 2)
    s2 = max(1.0, chi2 / dof)
    J = np.zeros((len(Gs) + (1 if sx_prior else 0), 2))
    for k, h in enumerate((0.005, 0.02)):
        e = np.zeros(2)
        e[k] = h
        J[:len(Gs), k] = (resid(p + e, Gs) - resid(p - e, Gs)) / (2 * h) * Ws
    if sx_prior:
        J[-1, 0] = 1.0 / sx_prior
    try:
        cov = s2 * np.linalg.inv(J.T @ J)
        sig_x, sig_a = float(math.sqrt(max(cov[0, 0], 0))), float(math.sqrt(max(cov[1, 1], 0)))
    except np.linalg.LinAlgError:
        sig_x, sig_a = 99.0, 99.0
    sig_a_fit = sig_a
    sig_a = math.hypot(sig_a, BENT_ANGLE_FLOOR)
    sel_px = P[sel][keep] if dropped else P[sel]
    sel_err = P_err[sel][keep] if dropped else P_err[sel]
    res.update({"ok": True, "x_world": x_world + float(p[0]) * TILE, "angle": angle_deg + float(p[1]),
                "dx_tiles": float(p[0]), "dangle": float(p[1]), "x_sigma_tiles": sig_x, "angle_sigma": sig_a,
                "angle_sigma_dots": sig_a_fit,
                "rms_tiles": rms, "n_dots": int(len(Gs)), "dropped": dropped,
                "dots_per_leg": [int((seg == k).sum()) for k in range(len(Qf) - 1)],
                "fit_preview": [list(map(float, q)) for q in Qf], "fit_shapes": list(pr.get("shapes", [])),
                "plan_rms_tiles": float(np.sqrt(np.mean(resid((0.0, 0.0), Gs) ** 2))),
                "dots_px": [[round(float(x), 2), round(float(y), 2)] for x, y in sel_px],
                "dots_err_px": [float(e) for e in sel_err], "chi2_dof": chi2 / dof,
                "secs": round(time.monotonic() - t0, 3)})
    return res


BENT_FEW_SHORT = 0.6      # tiles: a predicted preview shorter than this shows at most 2 dots past the launcher sprite
                          # (cycle 18: dots at 0.16 and 0.32 tile along a 0.43-tile preview), so another cursor pixel
                          # cannot show more; the job aims by the model at once instead of looking again
BENT_FEW_SKIP = 0.08      # tiles: a "dot" nearer the launcher than this is its sprite (its pink read red at 0.04;
                          # the nearest real preview dot of 17 recorded frames: 0.107, 06:38)
BENT_FEW_K = 3.0          # a few-dot sanity check (check_few): each dot within this many of its sigmas of the plan's
                          # preview, its sigma its centre error and the camera's (BENT_CAM_PX) in quadrature


def few_dots(G, P, P_err, Q, px_scale):
    """The 1-2 corridor dots of a preview too short (or too hidden) to fit, against the plan's predicted preview Q
    (grid): per dot its pixel centre, its distance off Q (tiles), how far along Q from the launcher it sits (tiles) and
    its sigma (tiles: its centre error and BENT_CAM_PX in quadrature)."""
    off, seg = poly_dist(G, Q)
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(Q, axis=0).T))])
    out = []
    for g, p, e, d, k in zip(G, P, P_err, off, seg):
        v = Q[k + 1] - Q[k]
        L = float(np.hypot(*v)) or 1e-12
        t = float(np.clip((np.asarray(g) - Q[k]) @ v / L, 0.0, L))
        out.append({"px": [round(float(p[0]), 2), round(float(p[1]), 2)], "off_tiles": float(d),
                    "along_tiles": float(cum[k] + t), "leg": int(k),
                    "sigma_tiles": float(math.hypot(e, BENT_CAM_PX or 0.0) * px_scale)})
    return out


def check_few(det, angle_tol=0.5, k=BENT_FEW_K):
    """The model-aim sanity check for a preview with too few dots to fit (read_bent's "few"): every dot seen near the
    plan's predicted preview lies on it within max(k sigma, its distance along the preview x tan(angle_tol)). Not a
    fit: it catches a wrong camera or a preview that is elsewhere, and leaves the angle to the camera model (within
    0.02 degree of the plan in every recorded harvest). Returns (ok, message, details)."""
    few = det.get("few") or []
    if det.get("ok") or det.get("plan_red") or not few:
        return False, det.get("reason", "no preview dots near the plan's preview"), {}
    rows, ok = [], True
    for f in few:
        tol = max(k * f["sigma_tiles"], f["along_tiles"] * math.tan(math.radians(angle_tol)))
        ok &= f["off_tiles"] <= tol
        rows.append(f"{f['off_tiles']:.3f} (limit {tol:.3f}, {f['along_tiles']:.2f} along)")
    msg = (f"{len(few)} preview dot{'s' if len(few) > 1 else ''} near the plan's preview (too few to fit, need "
           f"{BENT_MIN_DOTS}), off it by " + ", ".join(rows) + " tile: "
           + ("they agree" if ok else "they DISAGREE (a wrong camera, or the preview is elsewhere)"))
    # red dots on screen decide nothing: 4 Dec 04:07 the job refused a launch the engine draws white for 5 "red dots"
    # that were orange scenery; clicked by hand, it fired (notes/harvest-aim.md). A really red preview is predicted
    # (plan_red: the job's step 1b)
    return ok, msg, {"few_dots": len(few), "few": few}


def check_bent(det, x_world, angle_deg, x_tol_tiles=0.1, angle_tol=0.5, rms_max=BENT_RMS_MAX, sigma_max=BENT_SIGMA_MAX):
    """Does the bent preview read back as the plan? (ok, message, details), as check() for the straight reading."""
    if not det.get("ok"):
        return False, det.get("reason", "no preview line"), {}
    dx = det["x_world"] - x_world
    da = det["angle"] - angle_deg
    atol = max(angle_tol, 2.5 * det["angle_sigma"])
    ok_x = abs(dx) <= x_tol_tiles * TILE
    ok_a = abs(da) <= atol
    ok_r = det["rms_tiles"] <= rms_max
    ok_s = det["angle_sigma"] <= sigma_max
    legs = det["dots_per_leg"]
    msg = (f"bent preview fit: launcher x {det['x_world']:.3f} (plan {x_world:.3f}, off {dx / TILE:+.3f} tile "
           f"+- {det['x_sigma_tiles']:.3f}, limit {x_tol_tiles:g}); angle {det['angle']:.3f} (plan {angle_deg:.3f}, "
           f"off {da:+.3f} +- {det['angle_sigma']:.3f}, limit {atol:.2f} = max({angle_tol:g}, 2.5 sigma)); "
           f"{det['n_dots']} dots ({' + '.join(map(str, legs))} per segment"
           + (f", {det['dropped']} off-line dropped" if det.get("dropped") else "")
           + f"), RMS {det['rms_tiles']:.4f} tile (limit {rms_max:g}; {det['plan_rms_tiles']:.4f} at the plan), "
           f"read in {det['secs']:.2f} s")
    if not ok_r:
        msg += ": the dots do not follow the predicted bent line"
    if not ok_s:
        msg += f": too loose a fit to check anything (sigma over {sigma_max:g} degrees)"
    return ok_x and ok_a and ok_r and ok_s, msg, {"dx_tiles": dx / TILE, "dangle": da, "angle_tol": atol, "weak": atol > 1.0,
                                         "dots_per_leg": legs}


def check(det, x_world, angle_deg, x_tol_tiles=0.1, angle_tol=0.5):
    """Does the preview read back as the plan? Returns (ok, message, details)."""
    if not det.get("ok"):
        return False, det.get("reason", "no preview line"), {}
    dx = det["x_world"] - x_world
    da = det["angle"] - angle_deg
    atol = max(angle_tol, 2.5 * det["angle_sigma"])
    ok_x = abs(dx) <= x_tol_tiles * TILE
    ok_a = abs(da) <= atol
    msg = (f"launcher x {det['x_world']:.3f} (plan {x_world:.3f}, off {dx / TILE:+.3f} tile, limit "
           f"{x_tol_tiles:g}); angle {det['angle']:.2f} (plan {angle_deg:.2f}, off {da:+.2f}, limit {atol:.2f} = "
           f"max({angle_tol:g}, 2.5 x sigma {det['angle_sigma']:.2f})) from {det['n_dots']} dots over "
           f"{det['segment_tiles']:.2f} tiles")
    return ok_x and ok_a, msg, {"dx_tiles": dx / TILE, "dangle": da, "angle_tol": atol, "weak": atol > 1.0}


# ------------------------------------------------------------------------------------------------ screen states

def gray(a):
    a = np.asarray(a, dtype=float)
    return a @ [0.299, 0.587, 0.114] if a.ndim == 3 else a


def ncc(a, b):
    a = a - a.mean()
    b = b - b.mean()
    den = math.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / den) if den else 0.0


def phase_shift(a, b):
    """Integer (dx, dy) that best aligns b to a, and the correlation peak."""
    a = a - a.mean()
    b = b - b.mean()
    w = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1]))
    F = np.fft.fft2(a * w) * np.conj(np.fft.fft2(b * w))
    F /= np.abs(F) + 1e-9
    r = np.real(np.fft.ifft2(F))
    i = np.unravel_index(int(np.argmax(r)), r.shape)
    dy, dx = [(v if v < s // 2 else v - s) for v, s in zip(i, r.shape)]
    return int(dx), int(dy), float(r.max())


def ref_image(name):
    return gray(np.asarray(Image.open(os.path.join(REF_DIR, name)).convert("RGB")))


def crop(g, box):
    x0, y0, x1, y1 = box
    return g[y0:y1, x0:x1]


def camera_check(img):
    """Compare the static scenery with data/ref/harvest_cam_*.png (hv1). ok when every box is aligned (shift 0) and
    similar (NCC above its floor). A moved or zoomed camera fails it."""
    g = img if isinstance(img, np.ndarray) and img.ndim == 2 else gray(load_rgb(img))
    out, ok = {}, True
    for k, box in CAM_BOXES.items():
        r = ref_image(f"harvest_cam_{k}.png")
        c = crop(g, box)
        dx, dy, _ = phase_shift(r, c)
        n = ncc(r, c)
        good = n >= CAM_MIN_NCC[k] and abs(dx) <= 1 and abs(dy) <= 1
        ok &= good
        out[k] = {"shift": [dx, dy], "ncc": round(n, 3), "ok": good}
    return ok, out


def match_template(g, tpl, region):
    """Best normalised cross-correlation of tpl inside region of g: (score, (x, y) top-left)."""
    x0, y0, x1, y1 = region
    img = g[y0:y1, x0:x1]
    th, tw = tpl.shape
    if img.shape[0] < th or img.shape[1] < tw:
        return 0.0, (x0, y0)
    t = tpl - tpl.mean()
    tn = math.sqrt((t * t).sum())
    num = fftconvolve(img, t[::-1, ::-1], mode="valid")
    ones = np.ones_like(tpl)
    s1 = fftconvolve(img, ones, mode="valid")
    s2 = fftconvolve(img * img, ones, mode="valid")
    var = np.clip(s2 - s1 * s1 / tpl.size, 1e-6, None)
    score = num / (np.sqrt(var) * tn)
    i = np.unravel_index(int(np.argmax(score)), score.shape)
    return float(score[i]), (x0 + int(i[1]), y0 + int(i[0]))


def find_cool(img):
    """A "Cool" dialog button (harvest summary, unlocked character, completed building): (score, click (x, y), a point
    of the canonical picture)."""
    g = ui_grey(img)
    tpl = ref_image("harvest_cool.png")
    s, (x, y) = match_template(g, tpl, DIALOG_SEARCH)
    return s, ui_point(img, (x + COOL_CENTRE_IN_TEMPLATE[0], y + COOL_CENTRE_IN_TEMPLATE[1]))


def ui_point(img, p):
    """A point read off a frame's panels (its ui layer) as a point of the canonical picture, for the job's steps."""
    v = None if isinstance(img, np.ndarray) else frame(img).view
    return p if v is None or v.reference else v.ui_point(*p)


def harvest_button(img):
    """Where to click the Harvest (scythe) button of a town frame (a point of the canonical picture)."""
    return ui_point(img, HARVEST_BUTTON)


UI_SLACK = 8   # px: another window's panels may sit a pixel of theirs off (rounding): looked for this far around


def _box_ncc(g, box, ref, slack=0):
    """NCC of ref against box of g, or its best within slack pixels around."""
    if not slack:
        return ncc(crop(g, box), ref)
    x0, y0, x1, y1 = box
    return match_template(g, ref, (max(0, x0 - slack), max(0, y0 - slack), x1 + slack, y1 + slack))[0]


def build_close(g, slack=0):
    """The Build menu's X as a point of the panels, or None: the X and the Economy tab, each where it hangs and lit."""
    for name, box in (("build_close", BUILD_CLOSE_BOX), ("build_tab", BUILD_TAB_BOX)):
        if _box_ncc(g, box, ref_image(f"{name}.png"), slack) < 0.8 \
                or float(np.percentile(crop(g, box), 95)) < BUILD_BRIGHT_MIN:
            return None
    x0, y0, x1, y1 = BUILD_CLOSE_BOX
    return (x0 + x1) // 2, (y0 + y1) // 2


def dialog_kind(img):
    """Which known notice is on top: ("unlock" | "away" | "summary" | None, info). info["click"] is the centre of
    that notice's Cool button and info["how"] says how it was told: "title" (its title is on top) or "button" (the
    summary only: its title hidden, e.g. under a building's hover card, but its Cool button bright where the summary
    has it). None: a dialog the job does not know; it stops there."""
    g = ui_grey(img)
    tpl = ref_image("harvest_cool.png")
    info: dict = {"scores": {}}
    cools = {}
    for name, d in DIALOGS.items():
        kind = d.get("kind", name)
        x0, y0, x1, y1 = d["title"]
        t = ref_image(d.get("ref", f"dialog_{name}.png"))
        s, (tx, ty) = match_template(g, t, (x0 - 30, y0 - 30, x1 + 30, y1 + 30))
        bright = float(np.percentile(g[ty:ty + t.shape[0], tx:tx + t.shape[1]], 95))
        cs, (cx, cy) = match_template(g, tpl, d["cool"])
        cb = float(np.percentile(g[cy:cy + tpl.shape[0], cx:cx + tpl.shape[1]], 95))
        cools[name] = (cs >= 0.9 and cb >= DIALOG_BRIGHT_MIN,
                       (cx + COOL_CENTRE_IN_TEMPLATE[0], cy + COOL_CENTRE_IN_TEMPLATE[1]))
        info["scores"][name] = {"title": round(s, 3), "title_p95": round(bright), "cool": round(cs, 3),
                                "cool_p95": round(cb)}
        if s >= DIALOG_TITLE_MIN and bright >= DIALOG_BRIGHT_MIN and cools[name][0]:
            info.update(click=ui_point(img, cools[name][1]), how="title", layout=name)
            return kind, info
    cs, (cx, cy) = match_template(g, tpl, COOL_COLUMN)
    cb = float(np.percentile(g[cy:cy + tpl.shape[0], cx:cx + tpl.shape[1]], 95))
    info["scores"]["cool_column"] = {"cool": round(cs, 3), "cool_p95": round(cb), "top": cy}
    if cs >= 0.9 and cb >= DIALOG_BRIGHT_MIN and \
            all(abs(cy - row) > COOL_ROW_TOL for row in NOT_SUMMARY_COOL_TOPS.values()):
        info.update(click=ui_point(img, (cx + COOL_CENTRE_IN_TEMPLATE[0], cy + COOL_CENTRE_IN_TEMPLATE[1])),
                    how="button")
        return "summary", info
    return None, info


def menu_check(a, opts=None):
    """helper/host.py's IsMenu in Python: the six pale rows of the main menu at fixed heights of the game window, and
    dark gaps between them (MENU_DEFAULT). a: a frame (bytes, path, Frame) or a canonical RGB array. Returns
    (is_menu, row fractions, gap fractions)."""
    if not isinstance(a, np.ndarray):
        a = frame(a).menu
    sys.path.insert(0, ROOT)
    from helper.host import MENU_DEFAULT
    m = dict(MENU_DEFAULT, **(opts or {}))
    X, Y, Wd, Ht = GAME_WINDOW

    def frac(fx0, fy0, fx1, fy1):
        sub = a[Y + int(fy0 * Ht):Y + int(fy1 * Ht):2, X + int(fx0 * Wd):X + int(fx1 * Wd):2]
        return float(((sub[..., 0] > 180) & (sub[..., 1] > 120) & (sub[..., 2] > 120)).mean()) if sub.size else 0.0
    rows = m["rows"]
    r = [frac(m["x"][0], y - m["row_half"], m["x"][1], y + m["row_half"]) for y in rows]
    gaps = [(rows[i] + rows[i + 1]) / 2 for i in range(len(rows) - 1)]
    g = [frac(m["x"][0], y - m["gap_half"], m["x"][1], y + m["gap_half"]) for y in gaps]
    return min(r) >= m["row_min"] and max(g) <= m["gap_max"], r, g


def screen_state(img):
    """'harvest' (harvest mode, camera as calibrated), 'harvest-moved' (harvest mode, camera moved), 'dialog' (a
    Cool button), 'town' (town view with the sidebar), 'menu' (the main menu), 'build' (the town's Build menu;
    details["build_close"] is its X), or 'unknown'. Returns (state, details)."""
    f = frame(img)  # decoded once; find_cool and dialog_kind read its panels, camera_check its picture
    if f.view is not None:
        own = gv.View(f.view.w, f.view.h)
        if (f.view.render_h != f.view.h and LOGGED_UI_SCALE["scale"]
                and LOGGED_UI_SCALE["scale"] != gv.ui_scale(f.view.render_h)):
            # the game's log has another scale than the stretched resolution found earlier: that is gone
            gv.forget_render_h(own.w, own.h)
            f.view, f._layers = own, {}
            gv.set_current(own)
        for v in _other_ui_scales(f.view):  # a lower resolution stretched over the window: its panels' own size (the
            # game's log says the window's own is not it, so these are tried first)
            g2 = f.with_view(v)
            st2, det2 = _screen_state(g2)
            if st2 != "unknown":
                gv.remember_render_h(v)
                gv.set_current(v)
                f.view, f._layers = v, g2._layers  # this frame reads the same from now on
                return st2, det2
    st, det = _screen_state(f)
    if st == "unknown" and f.view is not None and f.view.render_h != f.view.h:
        g2 = f.with_view(own)  # remembered as stretched, and nothing reads: the window's own resolution
        st2, det2 = _screen_state(g2)
        if st2 != "unknown":
            gv.forget_render_h(own.w, own.h)
            f.view, f._layers = own, g2._layers
            gv.set_current(own)
            return st2, det2
    return st, det


LOGGED_UI_SCALE: dict = {"scale": None}  # the game's own "UI Scale" (Player.log), when the host has read it


def _other_ui_scales(view):
    if view.render_h != view.h:  # found already (game_view.remember_render_h)
        return []
    return [gv.View(view.w, view.h, r) for r in gv.ui_heights(view.w, view.h, LOGGED_UI_SCALE["scale"])]


def _screen_state(f):
    det: dict = {}
    g = f.grey("ui")
    slack = 0 if f.view is None or f.view.reference else UI_SLACK
    s_cool, at = find_cool(f)
    det["cool"] = {"score": round(s_cool, 3), "at": at}
    if s_cool >= 0.8:
        kind, info = dialog_kind(f)
        det["dialog"] = kind
        det["dialog_click"] = info.get("click")
        det["dialog_how"] = info.get("how")
        return "dialog", det
    clock_ref = ref_image("harvest_clock.png")
    clock = _box_ncc(g, CLOCK_BOX, clock_ref, slack)
    if clock < 0.8:  # a stray tooltip (seen 2 Dec: "Collapse the menu") can cover part of the label: either half will do
        h = clock_ref.shape[1] // 2
        x0, y0, x1, y1 = CLOCK_BOX
        clock = max(clock, _box_ncc(g, (x0, y0, x0 + h, y1), clock_ref[:, :h], slack),
                    _box_ncc(g, (x0 + h, y0, x1, y1), clock_ref[:, h:], slack))
    det["clock_ncc"] = round(clock, 3)
    if clock >= 0.8:
        ok, cam = camera_check(f.grey("world"))
        det["camera"] = cam
        return ("harvest" if ok else "harvest-moved"), det
    side = _box_ncc(g, SIDEBAR_BOX, ref_image("town_sidebar_rearrange.png"), slack)
    det["sidebar_ncc"] = round(side, 3)
    if side >= 0.8:
        # the scythe is drawn bright when a harvest is available and dimmed when not (95th percentile of the button
        # box: about 119 against 61 on 2 December's frames)
        p95 = float(np.percentile(crop(g, HARVEST_BUTTON_BOX), 95))
        det["harvest_button_p95"] = round(p95, 1)
        det["harvest_available"] = p95 > 90
        return "town", det
    if menu_check(f)[0]:
        return "menu", det
    close = build_close(g, slack)
    if close:
        det["build_close"] = ui_point(f, close)
        return "build", det
    return "unknown", det


# ------------------------------------------------------------------------------------------------ fixtures + fit

def truth():
    return json.load(open(os.path.join(FIX_DIR, "truth.json")))


def fixture(name):
    return os.path.join(FIX_DIR, f"{name}.png")


def aim_pairs(path=None):
    """The exact pairs: cursor pixel at the launch click -> the launch the game recorded in the save (LastHarvestX,
    LastHarvestAim), one per line of data/harvest-aim-log.jsonl. A pair counts only with the camera as calibrated and
    an angle inside the clamp (a launch clamped to 20 or 160 says nothing about the cursor)."""
    out = []
    path = path or AIM_LOG_PATH
    if not os.path.exists(path):
        return out
    for i, line in enumerate(open(path)):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        rec = r.get("recorded") or {}
        if r.get("cursor") is None or rec.get("angle") is None or rec.get("x_world") is None:
            continue
        if r.get("camera_ok") is False or r.get("exclude"):
            continue
        if not (AIM_MIN + 1e-3 < rec["angle"] < AIM_MAX - 1e-3):
            continue
        out.append({"launch": r.get("launch") or r.get("job") or f"line{i + 1}", "px": tuple(r["cursor"]),
                    "x_world": float(rec["x_world"]), "angle": float(rec["angle"]),
                    "camera": [float(v) for v in r["camera"]] if r.get("camera") else None})
    return out


def pair_calib(calib, pair, cam=None):
    """The calibration a pair's cursor pixel is read with: calib itself for a pair at the 15:26 camera, else calib
    carried to the pair's fitted camera (tools/harvest_camera.frame_calib)."""
    if not pair.get("camera"):
        return calib
    import harvest_camera as hc
    return hc.frame_calib(cam or hc.load_camera(), pair["camera"], calib)


def pixel_angle(calib, px, x_world):
    """The angle the game aims at with the cursor on pixel px and the launcher at x_world: the direction from the
    launcher to where the cursor's ray meets the ground (BasePlayer.MyUpdate, notes/harvest-aim.md)."""
    g = to_grid(calib, [px])[0]
    return math.degrees(math.atan2(g[1] - LAUNCH_GY, g[0] - world_to_gx(x_world)))


# The correction refit fits, in grid space about p0 = (20, 0): true = base + E (base - p0) + t, E a full 2 x 2 and t
# a shift. The cross and y terms have a weak prior (they are pinned by the exact pairs, not by the dots).
FIT_PARAMS = ("e11", "e12", "e21", "e22", "tx", "ty")
FIT_PRIOR = {"e21": 0.01, "e22": 0.01, "ty": 0.05}
PAIR_SIGMA = 0.02           # degrees: an exact pair (the cursor pixel and the recorded launch are both exact)
FRAME_SIGMA = (0.1 * TILE, 0.5)   # world units, degrees: a preview read from a screenshot
CAMERA_K_PRIOR = 0.02      # tile per tile of zoom: the zoom-axis bias prior (17:40 needed about 0.006)
REFIT_GUARD = {"loo_rms": 0.1, "fit_max": 0.05}   # an automatic refit is written only within these (degrees)


def refit(write=False, guard=False, quiet=False, base_only=False):
    """Fit the grid-space correction of the base calibration (data/harvest-calib-1526.json) on the fixture frames
    marked fit (their preview line against the recorded launch) and on every exact pair in data/harvest-aim-log.jsonl
    (weighted 25 times a frame's angle), then leave each launch out in turn (its frames and its pair) and predict it
    from the rest. The expected aim error is the RMS of those leave-one-out errors over the exact pairs. With write,
    store data/harvest-calib.json; with guard too, only when that RMS and the fitted residuals are within
    REFIT_GUARD. base_only: only the pairs taken at the 15:26 camera (what tools/harvest_camera.py calibrate anchors
    the camera model on, so that the cross-camera pairs stay a test of it). Returns a summary dict (with "H": the
    fitted calibration's homography)."""
    from scipy.optimize import least_squares
    say = (lambda *a: None) if quiet else print
    T = truth()
    base = json.load(open(BASE_CALIB_PATH))
    Hb = np.array(base["H"], dtype=float)
    cb = {"H": Hb, "Hinv": np.linalg.inv(Hb)}
    obs = {}
    for name, t in T["frames"].items():
        if not os.path.exists(fixture(name)) or t.get("x_world") is None:
            continue
        G = to_grid(cb, find_dots(load_rgb(fixture(name))))
        ch = first_segment(G)
        if len(ch) >= 4:
            obs[name] = G[ch]
    allp = aim_pairs()
    if any(pr["camera"] for pr in allp):
        import harvest_camera as hc
        cam0 = hc.load_camera()
        for pr in allp:  # a pair at (about) the 15:26 camera: its cursor pixel carried to that view, fitted with them
            if pr["camera"] and np.linalg.norm(np.subtract(pr["camera"], cam0["C_base"])) <= hc.CAMERA_SAME:
                v = np.linalg.inv(hc.transfer(cam0, pr["camera"])) @ [pr["px"][0], pr["px"][1], 1.0]
                pr.update(px=(float(v[0] / v[2]), float(v[1] / v[2])), camera=None, carried=True)
    # The grid-space correction is fitted on the 15:26 camera's pairs; a pair taken at another camera (fitted from its
    # wheat fields) fits instead the one thing the camera model gets wrong there, a bias along the zoom axis
    # proportional to the zoom (CAMERA_K, below): putting it into the grid correction would bend the 15:26 aim.
    pairs = [pr for pr in allp if not pr["camera"]]
    cpairs = [] if base_only else [pr for pr in allp if pr["camera"]]

    def amat(p):
        v = dict(zip(FIT_PARAMS, p))
        return correction_matrix(v["e11"], v["e12"], v["e21"], v["e22"], v["tx"], v["ty"])

    def meas(G, p):
        Gt = (amat(p) @ np.c_[G, np.ones(len(G))].T).T[:, :2]
        c, d = fit_line(Gt)
        k = (LAUNCH_GY - c[1]) / d[1]
        return gx_to_world(c[0] + k * d[0]), math.degrees(math.atan2(d[1], d[0]))

    def pair_pred(pr, p):
        g = to_grid(cb, [pr["px"]])[0]
        g = (amat(p) @ [g[0], g[1], 1.0])[:2]
        return math.degrees(math.atan2(g[1] - LAUNCH_GY, g[0] - world_to_gx(pr["x_world"])))

    cam = None
    if cpairs:
        import harvest_camera as hc
        cam = hc.load_camera()

    def cpair_pred(pr, p, k):
        cal = {"H": Hb @ np.linalg.inv(amat(p)), "camera_k": k}
        fc = hc.frame_calib(cam, pr["camera"], cal)
        return pixel_angle(fc, pr["px"], pr["x_world"])

    def solve_k(prs, p):
        if not prs:
            return 0.0
        return float(least_squares(lambda k: [(cpair_pred(pr, p, k[0]) - pr["angle"]) / PAIR_SIGMA for pr in prs]
                                   + [k[0] / CAMERA_K_PRIOR], [0.0]).x[0])

    def solve(frames, prs):
        def f(p):
            r = []
            for n in frames:
                x, ang = meas(obs[n], p)
                r += [(x - T["frames"][n]["x_world"]) / FRAME_SIGMA[0], (ang - T["frames"][n]["angle"]) / FRAME_SIGMA[1]]
            r += [(pair_pred(pr, p) - pr["angle"]) / PAIR_SIGMA for pr in prs]
            r += [p[FIT_PARAMS.index(k)] / s for k, s in FIT_PRIOR.items()]
            return r
        return least_squares(f, np.zeros(len(FIT_PARAMS))).x

    fit_names = [n for n in obs if T["frames"][n].get("fit")]
    p = solve(fit_names, pairs)
    say(f"fitted on {len(fit_names)} frames {fit_names} and {len(pairs)} exact pairs: "
        + ", ".join(f"{k} {v:+.5f}" for k, v in zip(FIT_PARAMS, p)))
    frames_rows, pair_rows = {}, []
    for n in obs:
        L = T["frames"][n]["launch"]
        q = solve([m for m in fit_names if T["frames"][m]["launch"] != L],
                  [pr for pr in pairs if pr["launch"] != L]) if n in fit_names else p
        tt = T["frames"][n]
        x0, a0 = meas(obs[n], np.zeros(len(FIT_PARAMS)))
        x1, a1 = meas(obs[n], p)
        x2, a2 = meas(obs[n], q)
        frames_rows[n] = {"base": [a0 - tt["angle"], x0 - tt["x_world"]], "fitted": [a1 - tt["angle"],
                          x1 - tt["x_world"]], "leave_out": [a2 - tt["angle"], x2 - tt["x_world"]]}
        say(f"  frame {n:<10} {len(obs[n]):>2} dots  base dθ {a0 - tt['angle']:+.3f} dx {x0 - tt['x_world']:+.3f} | "
            f"fitted dθ {a1 - tt['angle']:+.3f} dx {x1 - tt['x_world']:+.3f} | leave-launch-out dθ "
            f"{a2 - tt['angle']:+.3f} dx {x2 - tt['x_world']:+.3f}" + ("" if n in fit_names else "  (not fitted)"))
    for pr in pairs:
        q = solve([m for m in fit_names if T["frames"][m]["launch"] != pr["launch"]],
                  [o for o in pairs if o["launch"] != pr["launch"]])
        row = {"launch": pr["launch"], "px": list(pr["px"]), "x_world": pr["x_world"], "angle": pr["angle"],
               "base": pair_pred(pr, np.zeros(len(FIT_PARAMS))) - pr["angle"], "fitted": pair_pred(pr, p) - pr["angle"],
               "leave_out": pair_pred(pr, q) - pr["angle"]}
        pair_rows.append(row)
        if pr["camera"]:
            row["camera"] = pr["camera"]
        say(f"  pair  {pr['launch']:<22} cursor {tuple(pr['px'])} recorded {pr['angle']:.3f}: base dθ "
            f"{row['base']:+.3f} | fitted {row['fitted']:+.3f} | leave-launch-out {row['leave_out']:+.3f}"
            + (f"  (camera {pr['camera']})" if pr["camera"] else ""))
    kfit = solve_k(cpairs, p)
    for pr in cpairs:
        kl = solve_k([o for o in cpairs if o["launch"] != pr["launch"]], p)
        row = {"launch": pr["launch"], "px": list(pr["px"]), "x_world": pr["x_world"], "angle": pr["angle"],
               "camera": pr["camera"], "base": cpair_pred(pr, p, 0.0) - pr["angle"],
               "fitted": cpair_pred(pr, p, kfit) - pr["angle"], "leave_out": cpair_pred(pr, p, kl) - pr["angle"]}
        pair_rows.append(row)
        say(f"  pair  {pr['launch']:<22} cursor {tuple(pr['px'])} recorded {pr['angle']:.3f} at camera "
            f"{pr['camera']}: model alone dθ {row['base']:+.3f} | with the zoom bias {row['fitted']:+.3f} | "
            f"leave-launch-out {row['leave_out']:+.3f}")
    if cpairs:
        say(f"zoom-axis bias of the camera fit: {kfit:+.5f} tile per tile of zoom (from {len(cpairs)} pairs at other "
            "cameras)")
    loo = [r["leave_out"] for r in pair_rows if "camera" not in r]
    cloo = [r["leave_out"] for r in pair_rows if "camera" in r]
    summary = {"params": dict(zip(FIT_PARAMS, map(float, p))), "frames": fit_names, "pairs": len(pairs),
               "camera_pairs": len(cpairs), "camera_k": kfit,
               "camera_loo_rms": float(np.sqrt(np.mean(np.square(cloo)))) if cloo else None,
               "loo_rms": float(np.sqrt(np.mean(np.square(loo)))) if loo else None,
               "loo_max": float(np.max(np.abs(loo))) if loo else None,
               "fit_max": float(max(abs(r["fitted"]) for r in pair_rows if "camera" not in r)) if loo else None}
    if loo:
        say(f"expected aim error at the 15:26 camera (leave-one-launch-out over {len(loo)} exact pairs): RMS "
            f"{summary['loo_rms']:.3f}, max {summary['loo_max']:.3f} degrees")
    if cloo:
        say(f"expected aim error at another camera (leave-one-launch-out over {len(cloo)} pairs there): RMS "
            f"{summary['camera_loo_rms']:.3f} degrees")
    ok = not guard or (summary["loo_rms"] is not None and summary["loo_rms"] <= REFIT_GUARD["loo_rms"]
                       and summary["fit_max"] <= REFIT_GUARD["fit_max"]
                       and all(abs(r["fitted"]) <= REFIT_GUARD["fit_max"] for r in pair_rows))
    summary["H"] = (Hb @ np.linalg.inv(amat(p))).tolist()
    summary["written"] = False
    if write and not ok:
        summary["refused"] = f"outside the guard {REFIT_GUARD}: calibration kept"
        say(summary["refused"])
    elif write:
        Hn = Hb @ np.linalg.inv(amat(p))
        out = {"H": Hn.tolist(), "base": paths.rel(BASE_CALIB_PATH, ROOT), "H_base": Hb.tolist(),
               "correction": {**summary["params"], "p0": [20.0, 0.0],
                              "meaning": "true grid = base grid + E (base grid - p0) + (tx, ty); H = H_base A^-1"},
               "fitted_on": {"frames": fit_names, "pairs": [r["launch"] for r in pair_rows]},
               "camera_k": kfit,
               "expected_error_deg": {"loo_rms": summary["loo_rms"], "loo_max": summary["loo_max"],
                                      "pairs": len(pair_rows)},
               "residuals_deg_world": frames_rows, "pair_residuals_deg": pair_rows,
               "camera": "data/ref/harvest_cam_*.png (hv1, 2026-12-02 15:26); check with camera_check()"}
        json.dump(out, open(CALIB_PATH, "w"), indent=1)
        summary["written"] = True
        say(f"wrote {paths.rel(CALIB_PATH, ROOT)}")
    return summary


def make_fixtures(shots, only=None):
    """Sparse copies of real frames: the first segment's box (+ margin) and the camera boxes kept, the rest black.
    only: rebuild just these names (frames or screens). A screen's source is shots/<name>.png unless truth.json's
    screens_src names another file."""
    T = truth()
    os.makedirs(FIX_DIR, exist_ok=True)
    cb = load_calib(BASE_CALIB_PATH) if not os.path.exists(CALIB_PATH) else load_calib()
    for name, t in T["frames"].items():
        if only and name not in only:
            continue
        src = os.path.join(shots, f"{name}.png")
        if not os.path.exists(src):
            print(f"skip {name}: {src} missing")
            continue
        a = load_rgb(src)
        out = np.zeros_like(a)
        boxes = list(t.get("keep", []))
        d = detect(a, cb)
        if d["ok"]:
            P = np.array(d["dots_px"])
            boxes.append((int(P[:, 0].min()) - 60, int(P[:, 1].min()) - 60, int(P[:, 0].max()) + 60,
                          int(P[:, 1].max()) + 60))
        else:
            boxes.append((900, 900, 1800, 1260))
        if t.get("camera"):
            boxes += list(CAM_BOXES.values()) + [CLOCK_BOX]
        for x0, y0, x1, y1 in boxes:
            x0, y0 = max(0, x0), max(0, y0)
            out[y0:y1, x0:x1] = a[y0:y1, x0:x1]
        Image.fromarray(out.astype(np.uint8)).save(fixture(name), optimize=True)
        print(f"{name}: {os.path.getsize(fixture(name)) // 1024} KB, boxes {boxes}")
    for name in T.get("screens", {}):  # sparse JPEGs: only the boxes screen_state() and camera_check() read
        if only and name not in only:
            continue
        src = os.path.expanduser(T.get("screens_src", {}).get(name, os.path.join(shots, f"{name}.png")))
        if os.path.exists(src):
            a = load_rgb(src)
            out = np.zeros_like(a)
            for x0, y0, x1, y1 in [CLOCK_BOX, SIDEBAR_BOX, HARVEST_BUTTON_BOX, DIALOG_SEARCH, MENU_KEEP, DIALOG_KEEP,
                                   *CAM_BOXES.values()]:
                out[y0:y1, x0:x1] = a[y0:y1, x0:x1]
            Image.fromarray(out.astype(np.uint8)).save(os.path.join(FIX_DIR, f"{name}.jpg"), quality=90)
            print(f"{name}.jpg: {os.path.getsize(os.path.join(FIX_DIR, name + '.jpg')) // 1024} KB")


def selftest():
    fails = 0

    def rep(ok, msg):
        nonlocal fails
        fails += not ok
        print(("PASS " if ok else "FAIL ") + msg)

    calib = load_calib()
    T = truth()
    # 1. cursor target: the rounded pixel gives the asked angle; round trip through the homography
    for x, ang in ((22.1809, 126.496), (24.2836, 72.882), (18.9813, 26.906), (8.772, 86.159), (26.0, 160.0),
                   (9.0, 20.0), (16.48, 129.10)):
        tg = cursor_target(calib, x, ang, bounds=(8.0, 0.0, 24.0, 24.0))
        px = tg["px"]
        rep(abs(tg["angle_error"]) <= PIXEL_TOL and _in_box(px, SAFE) and not any(_in_box(px, b) for b in UI_BOXES),
            f"cursor target x {x} at {ang}: pixel {px}, {tg['dist_tiles']:.1f} tiles out, the pixel aims "
            f"{tg['angle_at_pixel']:.3f} ({tg['angle_error']:+.3f})")
    for bad in (19.0, 161.0):
        try:
            cursor_target(calib, 20.0, bad)
            rep(False, f"cursor target at {bad} degrees accepted")
        except ValueError as e:
            rep(True, f"cursor target at {bad} degrees refused: {e}")
    # 2. the preview line on real frames, against what the game recorded
    for name, t in T["frames"].items():
        d = detect(fixture(name), calib)
        if not d["ok"]:
            rep(False, f"{name}: {d['reason']}")
            continue
        if t.get("x_world") is None:
            rep(True, f"{name}: x {d['x_world']:.3f}, angle {d['angle']:.2f} ± {d['angle_sigma']:.2f} "
                      f"({d['n_dots']} dots) [no recorded truth: {t['note']}]")
            continue
        dx, da = d["x_world"] - t["x_world"], d["angle"] - t["angle"]
        ok, msg, info = check(d, t["x_world"], t["angle"])
        want = t.get("expect_check", True)
        rep(ok == want, f"{name}: dx {dx / TILE:+.3f} tile, dθ {da:+.2f} (sigma {d['angle_sigma']:.2f}, "
                        f"{d['n_dots']} dots) -> check {'passes' if ok else 'fails'}"
                        f"{'' if ok == want else ' (expected ' + ('pass' if want else 'fail') + ')'} | {msg}")
    # 3. a wrong plan is caught: the same frames against a launch 1 degree / 0.3 tile off
    for name in ("aim127", "aim2", "h1"):
        t = T["frames"][name]
        d = detect(fixture(name), calib)
        ok1 = check(d, t["x_world"], t["angle"] + 1.0)[0]
        ok2 = check(d, t["x_world"] + 0.3 * TILE, t["angle"])[0]
        rep(not ok1 and not ok2, f"{name}: a plan 1 degree off or 0.3 tile off is refused")
    # 4. the camera check: the calibrated camera passes, a moved camera fails
    for name, want in T["camera"].items():
        path = fixture(name) if os.path.exists(fixture(name)) else os.path.join(FIX_DIR, f"{name}.jpg")
        ok, info = camera_check(path)
        rep(ok == want, f"camera {name}: {'matches' if ok else 'differs'} (expected {'match' if want else 'differ'}) "
                        f"{info}")
    # 5. screen states
    for name, want in T["screens"].items():
        st, info = screen_state(os.path.join(FIX_DIR, f"{name}.jpg"))
        if st == "town":
            st += " (harvest available)" if info["harvest_available"] else " (harvest not available)"
        if st == "dialog":
            st += f" ({info['dialog'] or 'unknown'})"
        rep(st == want, f"state {name}: {st} (expected {want}) {info}")
    # 6. a dialog whose title is not one the job knows is not closed: the "While You Were Gone" frame with its title
    # blanked, and the unlock frame with its unlock text blanked (the summary underneath is dimmed, so not on top)
    for name, kind in (("base1", "away"), ("hv18", "unlock")):
        a = load_rgb(os.path.join(FIX_DIR, f"{name}.jpg")).copy()
        x0, y0, x1, y1 = DIALOGS[kind]["title"]
        a[y0 - 10:y1 + 10, x0 - 10:x1 + 10] = 40
        k, info = dialog_kind(a)
        rep(k is None, f"dialog {name} with its title blanked: {k or 'unknown'} (expected unknown) {info['scores']}")
    # 6a. the short summary (no buildings row, job 20261203-184412: the job stopped on it as 'a dialog the job does not
    # know') is the summary by its title; with the title blanked (as "A Hard Day's Work" or "A Fruitless Endeavor",
    # never seen, would look) by its Cool button, which the job accepts after a launch
    k, info = dialog_kind(load_rgb(os.path.join(FIX_DIR, "sum1844.jpg")))
    rep(k == "summary" and info.get("how") == "title" and info.get("layout") == "summary-short" and
        info.get("click") == (1278, 982), f"sum1844: {k} by {info.get('how')} ({info.get('layout')}) at {info.get('click')}"
                                          " (expected the short summary by its title, Cool at (1278, 982))")
    a = load_rgb(os.path.join(FIX_DIR, "sum1844.jpg")).copy()
    x0, y0, x1, y1 = DIALOGS["summary-short"]["title"]
    a[y0 - 10:y1 + 10, x0 - 10:x1 + 10] = 40
    k, info = dialog_kind(a)
    rep(k == "summary" and info.get("how") == "button" and info.get("click") == (1278, 982),
        f"sum1844 with its title blanked: {k} by {info.get('how')} at {info.get('click')} (expected summary by button)")
    # 6b. harvest mode with a stray Windows tooltip ("Collapse the menu", live 2 Dec 19:25) over the left half of the
    # Harvest Clock label: the whole label scored 0.65 and the job stopped as 'unknown'; either half now does
    st, info = screen_state(os.path.join(FIX_DIR, "ho3.jpg"))
    rep(st == "harvest-moved" and info.get("clock_ncc", 0) >= 0.99,
        f"state ho3 (tooltip over the clock label): {st}, clock_ncc {info.get('clock_ncc')} (expected harvest-moved, "
        f">= 0.99)")
    # 7. the calibration against the exact pairs (cursor pixel at the click -> the launch the game recorded) taken at
    # the 15:26 camera, which this calibration is for. Pairs at other zooms are the game-camera model's
    # (tools/harvest_model.py selftest): carried there through each frame's own camera fit they were 0.03-0.25 off.
    pairs = [p for p in aim_pairs() if not p["camera"]]
    rep(len(pairs) >= 5, f"{len(pairs)} exact pairs at the 15:26 camera in data/harvest-aim-log.jsonl")
    for p in pairs:
        err = pixel_angle(pair_calib(calib, p), p["px"], p["x_world"]) - p["angle"]
        rep(abs(err) < 0.02, f"pair {p['launch']}: cursor {p['px']} aims {p['angle'] + err:.3f}, the game recorded "
                             f"{p['angle']:.3f} ({err:+.4f})" + (f" at camera {p['camera']}" if p["camera"] else ""))
    exp = calib.get("expected_error_deg") or {}
    rep(exp.get("loo_rms") is not None and exp["loo_rms"] < 0.05,
        f"expected aim error (leave-one-launch-out over the pairs) {exp.get('loo_rms')} < 0.05 degrees")
    # 8. the bent preview (read_bent): the whole preview fitted against the simulator's, on frames whose launch the game
    # recorded; a wrong launch is caught; the game's red rule
    try:
        selftest_bent(rep)
    except ImportError as e:  # the simulator's town needs layout.py's data (data/raw): not on every machine
        print(f"skip  the bent preview: {e}")
    print("ALL PASS" if not fails else f"{fails} FAILED")
    return fails == 0


def bent_town(save):
    """predict(x, angle) for a save dict (decode_save JSON): harvest_sim.preview_polyline in its town."""
    import tempfile
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import harvest_sim as hs
    import layout as lay
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(save, f)
    try:
        sv = lay.load_save(f.name)
        lay.CONF["opts"] = {}
        lay.configure(values={}, staff={})
        L, tiles = lay.town_from_save(), lay.owned_tiles()
        field = hs.Field(L, tiles, sv)
        crew = hs.crew_from_save(sv, field)
        P = hs.pack(field, crew[:1], hs.stock_from_save(L, sv))
    finally:
        os.unlink(f.name)
    return (lambda x, a: hs.preview_polyline(P, x, a)), field, P


BENT_FRAMES = os.path.join(FIX_DIR, "bent-frames.json")


def fixture_town(rel):
    """A save dict from data/fixtures/REL: a decoded save, or (under harvest/) a delta {base, set} on one."""
    d = json.load(open(os.path.join(ROOT, "data", "fixtures", rel)))
    if "base" in d and "set" in d:
        save = json.load(open(os.path.join(ROOT, "data", "fixtures", d["base"])))
        save.update(d["set"])
        return save
    return d


def bent_frames(scale=None, names=None):
    """read_bent on every saved aim frame whose launch the game recorded (data/fixtures/harvest/bent-frames.json),
    through the model camera of its view, checked against the plan as the job does. scale: PREVIEW_PX_SCALE to use
    (None: the constant). Returns one row per frame: name, view, error (read - recorded, degrees), sigma, the check's
    angle limit and verdict, dx (tiles), dots per leg."""
    import harvest_model as hm
    model = hm.load_model()
    towns = {}
    rows = []
    for f in json.load(open(BENT_FRAMES))["frames"]:
        if names and f["name"] not in names:
            continue
        if f["town"] not in towns:
            towns[f["town"]] = bent_town(fixture_town(f["town"]))[0]
        pred = towns[f["town"]]
        calib = hm.view_calib(model, f["zoom_dist"])
        if scale is not None:
            calib["preview_scale"] = scale
        plan = f.get("angle_plan", f["angle"])
        d = read_bent(os.path.join(FIX_DIR, f["frame"]), calib, pred, f["x_world"], plan)
        ok, msg, info = check_bent(d, f["x_world"], plan)
        row = {"name": f["name"], "view": calib["view"], "ok": bool(d.get("ok")), "check": bool(ok),
               "reason": None if d.get("ok") else d.get("reason"), "launched": f.get("launched", True)}
        if d.get("ok"):
            row.update({"err": d["angle"] - f["angle"], "sigma": d["angle_sigma"], "limit": info["angle_tol"],
                        "dx_tiles": (d["x_world"] - f["x_world"]) / TILE, "legs": d["dots_per_leg"],
                        "plan_off": plan - f["angle"]})
        rows.append(row)
    return rows


def fit_preview_scale(loo=False):
    """PREVIEW_PX_SCALE from the frames of bent-frames.json: the radial scale k about the principal point that puts
    each frame's preview dots (within 6 px of the recorded launch's preview, through the model camera of its view)
    nearest that preview (weighted by each dot's centre error). Returns k over all frames and, with loo, k with each
    frame left out ({name: k})."""
    import harvest_model as hm
    from scipy.optimize import minimize_scalar
    model = hm.load_model()
    pp = np.array([model["camera"]["cx"], model["camera"]["cy"]])
    towns, data = {}, []
    for f in json.load(open(BENT_FRAMES))["frames"]:
        if not f.get("launched", True):
            continue
        if f["town"] not in towns:
            towns[f["town"]] = bent_town(fixture_town(f["town"]))[0]
        calib = hm.view_calib(model, f["zoom_dist"])
        Qp = np.array([to_px(calib, *world_to_grid(q)) for q in towns[f["town"]](f["x_world"], f["angle"])["pts"]])
        a = load_rgb(os.path.join(FIX_DIR, f["frame"]))
        box = (Qp[:, 0].min() - 40, Qp[:, 1].min() - 40, Qp[:, 0].max() + 40, Qp[:, 1].max() + 40)
        P, E = preview_dots(a, box, (Qp[0][0], Qp[0][1], 6))
        sel = poly_dist(P, Qp)[0] < 6
        data.append((f["name"], P[sel], E[sel], Qp))

    def cost(k, skip=None):
        return sum(float(((poly_dist(P, Qp + k * (Qp - pp))[0] / E) ** 2).sum()) for n, P, E, Qp in data if n != skip)

    def best(skip=None):
        return float(minimize_scalar(lambda k: cost(k, skip), bounds=(-0.01, 0.01), method="bounded",
                                     options={"xatol": 1e-6}).x)
    return best(), ({n: best(n) for n, *_ in data} if loo else None)


def bent_frames_summary(rows):
    """Error statistics over the frames whose launch the game recorded (a frame with launched False is left out)."""
    rows = [r for r in rows if r.get("launched", True)]
    errs = np.array([r["err"] for r in rows if r["ok"]])
    if not len(errs):
        return {"n": 0}
    return {"n": int(len(errs)), "mean": float(errs.mean()), "sd": float(errs.std(ddof=1)) if len(errs) > 1 else 0.0,
            "max_abs": float(np.abs(errs).max()), "passed": sum(r["check"] for r in rows), "frames": len(rows),
            "max_err_over_limit": max(abs(r["err"]) / r["limit"] for r in rows if r["ok"]),
            "z_sd": float(np.std([r["err"] / r["sigma"] for r in rows if r["ok"]], ddof=1)) if len(errs) > 1 else 0.0,
            "stretched": sum(1 for r in rows if r["ok"] and r["limit"] > 0.5 + 1e-9)}


def print_bent_frames(rows, label=""):
    print(f"{label}{'frame':<10}{'view':<8}{'read - recorded':>16}{'sigma':>7}{'limit':>7}{'dx tile':>9}  legs   check")
    for r in rows:
        if not r["ok"]:
            print(f"{label}{r['name']:<10}{r['view']:<8}  no read: {r['reason']}")
            continue
        print(f"{label}{r['name']:<10}{r['view']:<8}{r['err']:>+16.3f}{r['sigma']:>7.2f}{r['limit']:>7.2f}"
              f"{r['dx_tiles']:>+9.3f}  {'+'.join(map(str, r['legs'])):<6} {'pass' if r['check'] else 'REFUSED'}"
              + ("" if r.get("launched", True) else "  (not launched: against the cursor pixel's aim)"))
    sm = bent_frames_summary(rows)
    if sm["n"]:
        print(f"{label}{sm['n']} frames read: error mean {sm['mean']:+.3f}, sd {sm['sd']:.3f}, max |error| "
              f"{sm['max_abs']:.3f}; {sm['passed']}/{sm['frames']} pass the check; worst |error| / limit "
              f"{sm['max_err_over_limit']:.2f}; error / sigma sd {sm['z_sd']:.2f}; limit over 0.5 on {sm['stretched']}")


def selftest_bent(rep):
    import harvest_model as hm
    import harvest_sim as hs
    fx = json.load(open(os.path.join(FIX_DIR, "bent0446.json")))
    save = json.load(open(os.path.join(ROOT, "data", "fixtures", fx["base"])))
    save.update(fx["set"])
    pred, field, P = bent_town(save)
    calib = hm.view_calib(hm.load_model(), fx["zoom_dist"])
    img = os.path.join(FIX_DIR, fx["frame"])
    x, plan, rec = fx["x_world"], fx["angle_plan"], fx["recorded"]["angle"]
    pr = pred(x, plan)
    rep(not pr["red"] and [field.name[s] if s >= 0 else s for s in pr["shapes"]] == ["kBoulder#58", hs.WALL],
        f"04:46 plan: the preview bends on Boulder #58's circle {pr['pts'][1][1] - pr['pts'][0][1]:.2f} units up, "
        f"then runs to the bottom row (white: normal {pr['normals'][0][0]:+.2f}, {pr['normals'][0][1]:+.2f})")
    d = read_bent(img, calib, pred, x, plan)
    ok, msg, info = check_bent(d, x, plan)
    rep(ok and d["dots_per_leg"][0] >= 1 and d["dots_per_leg"][1] >= 1 and abs(d["angle"] - rec) <= 2.5 * d["angle_sigma"]
        and abs(d["x_world"] - x) <= 0.05 * TILE,
        f"04:46 frame (recorded {rec:.3f}): both segments read and the check passes: {msg}")
    for dx, da, why in ((0.3, 0.0, "0.3 tile off"), (0.0, 8.0, "8 degrees off"), (0.0, -8.0, "-8 degrees off")):
        ok2, msg2, _ = check_bent(read_bent(img, calib, pred, x + dx * TILE, plan + da), x + dx * TILE, plan + da)
        rep(not ok2, f"04:46 frame against a launch {why}: refused ({msg2[:150]})")
    # the 15:29 / 15:30 frames (2 Dec, recorded 126.496): a long first segment to the Idle Lumberyard's flat bottom face
    # (white: well above the bottom wall), then the bounce to the Consulate; the fixtures keep the first segment's box
    s1531 = json.load(open(os.path.join(ROOT, "data", "fixtures", "save-2dec-1531.json")))
    pred2, field2, _ = bent_town(s1531)
    c15 = load_calib()
    T = truth()
    for name in ("aim127", "pre"):
        t = T["frames"][name]
        d = read_bent(fixture(name), c15, pred2, t["x_world"], t["angle"])
        ok, msg, _ = check_bent(d, t["x_world"], t["angle"])
        rep(ok and abs(d["dangle"]) <= 2.5 * d["angle_sigma"], f"{name} (recorded {t['angle']:.3f}): {msg}")
    pr2 = pred2(T["frames"]["aim127"]["x_world"], T["frames"]["aim127"]["angle"])
    rep(not pr2["red"] and pr2["normals"][0] == (0.0, -1), "a flat bottom face well above the launcher is a white "
        "preview (15:30 launched off one)")
    # every saved aim frame whose launch the game recorded (bent-frames.json), read as the job reads it: centred on
    # the recorded launch with a sigma the errors bear out. Measured (3 Dec, 24 frames): error mean +0.045, sd 0.27,
    # at most 1.05 (06:38: 2 + 1 dots, sigma 1.06), at most 0.68 of its limit, error / sigma sd 0.75. Until then (x
    # free, dim dots 2.0 px) the steep 07:11 / 07:22 frames read -1.8 to -2.7 at sigma 1.3-1.7, and with the 2 Dec
    # model 06:49 / 07:00 were refused (+0.78 / +0.72 at sigma 0.16-0.19)
    # 3 Dec evening, the model refitted on 45 pairs (both aim logs): 06:38 reads +1.217 at sigma 1.08 (+1.194 with
    # the 44-pair model, +0.985 with the 10-pair one): a 2 + 1 dot read whose own limit is 2.70, so the cap is 1.25
    rows = bent_frames()
    sm = bent_frames_summary(rows)
    for r in rows:
        if not r["launched"]:
            continue
        rep(r["ok"] and r["check"] and abs(r["err"]) <= r["limit"] and abs(r["dx_tiles"]) <= 0.03,
            f"frame {r['name']} ({r['view']}): " + (f"read {r['err']:+.3f} off the recorded launch (sigma "
                                                   f"{r['sigma']:.2f}, limit {r['limit']:.2f}), x {r['dx_tiles']:+.3f} tile"
                                                   if r["ok"] else f"no read: {r['reason']}"))
    rep(sm["n"] == sum(r["launched"] for r in rows) and abs(sm["mean"]) <= 0.15 and sm["sd"] <= 0.35
        and sm["max_abs"] <= 1.25 and sm["z_sd"] <= 1.2 and sm["max_err_over_limit"] <= 0.8,
        f"all {sm['n']} recorded frames: read error mean {sm.get('mean', 0):+.3f} (within 0.15), sd "
        f"{sm.get('sd', 0):.3f} (within 0.35), at most {sm.get('max_abs', 0):.3f} (within 1.25), error / sigma sd "
        f"{sm.get('z_sd', 0):.2f} (within 1.2: the sigma is honest), worst |error| / limit "
        f"{sm.get('max_err_over_limit', 0):.2f} (within 0.8)")
    by = {r["name"]: r for r in rows}
    # 98.8 degrees, 2 + 2 dots: the bounce line stops at the pit's left cliff. Read -0.29 / -0.20 through the model of
    # 3 Dec morning, -0.43 / -0.36 through its refit with the 15:26 dots' preview scale undone (sigma 0.64 / 0.69):
    # 0.5 bounds a read well inside its sigma. The read goes through the live data/harvest-model.json, which the job
    # refits after each harvest (up to 0.2 degrees at the standard view): a later refit can need these bounds again
    for n in ("0711", "0722"):
        r = by[n]
        rep(r["ok"] and abs(r["err"]) <= 0.5 and r["sigma"] <= 0.8, f"steep frame {n}: read {r.get('err', 0):+.3f} "
            f"(within 0.5) at sigma {r.get('sigma', 0):.2f} (within 0.8)")
    for n in ("0649", "0700"):  # 84 degrees: the bounce line runs on into the pit past the simulator's grid edge
        r = by[n]
        legs = r.get("legs") or [0, 0]
        rep(r["ok"] and len(legs) > 1 and legs[1] >= 18 and abs(r["err"]) <= 0.5,
            f"frame {n}: the open-ended bounce line gives {legs[-1]} dots (at least 18), read {r.get('err', 0):+.3f}")
    # 134.23 degrees from (515, 792): refused live (3 dots, sigma 5.2-5.8). Not launched, so the truth is the cursor
    # pixel's aim through the model, which moves with every refit: 07:33 read at sigma 1.01, then 1.55 through the
    # refit with the 15:26 dots' preview scale undone (07:37 0.43 both; 07:50 1.27 -> 0.42, now 4 dots, not 3). The
    # sigma bound is per frame: 2.0 for 07:33 still says what matters, far below the live 5.2
    for n, smax in (("0733", 2.0), ("0737", 1.5), ("0750", 1.5)):
        r = by[n]
        rep(r["ok"] and r["check"] and (r.get("legs") or [0, 1])[-1] == 0 and abs(r["err"]) <= r["limit"]
            and r["sigma"] <= smax,
            f"{n} (not launched; refused live, 3 dots, sigma over 3): reads {r.get('err', 0):+.3f} off the cursor "
            f"pixel's aim at sigma {r.get('sigma', 0):.2f} (within {smax}) and passes")
    # the cursor off the hover-card cells: cycle 7's pixel (515, 792; (518, 795) through this model) is on a wheat
    # field (its "2/4" card); with the town's cells avoided the cursor goes to a free cell on the ray, and there are
    # nearer pixels to retry from
    f7 = [f for f in json.load(open(BENT_FRAMES))["frames"] if f["name"] == "0733"][0]
    _, field7, _ = bent_town(fixture_town(f7["town"]))
    cards = card_cells(field7.L)
    c7 = hm.view_calib(hm.load_model(), f7["zoom_dist"])
    t_old = cursor_target(c7, f7["x_world"], f7["angle"], (8, 0, 24, 18))
    t_new = cursor_target(c7, f7["x_world"], f7["angle"], (8, 0, 24, 18), avoid=cards)
    rep(_on_card(t_old["grid"], cards) and not t_new["on_card"] and not _on_card(t_new["grid"], cards)
        and abs(t_new["angle_error"]) <= PIXEL_TOL and len(t_new["alternates"]) >= 1
        and all(a["dist_tiles"] <= t_new["dist_tiles"] - 1.0 for a in t_new["alternates"]),
        f"cycle 7's cursor: {t_old['px']} is on a card cell; off the cards {t_new['px']} ({t_new['dist_tiles']:.1f} "
        f"tiles, {t_new['angle_error']:+.4f} degrees), next {[a['px'] for a in t_new['alternates']]}")
    # the cause of the steep frames' bias: with the launcher x free and the dim dots at 2 px, 07:22 trades x for angle
    keep_ = (BENT_CAM_PX, BENT_DOT_PX, BENT_FAINT_PX, BENT_ANGLE_FLOOR)
    try:
        globals().update(BENT_CAM_PX=None, BENT_DOT_PX=2.0, BENT_FAINT_PX=2.0, BENT_ANGLE_FLOOR=0.0)
        r0 = bent_frames(names=["0722"])[0]
    finally:
        globals().update(dict(zip(("BENT_CAM_PX", "BENT_DOT_PX", "BENT_FAINT_PX", "BENT_ANGLE_FLOOR"), keep_)))
    rep(r0["ok"] and r0["err"] <= -1.5 and r0["dx_tiles"] <= -0.01,
        f"with the launcher x free (and dim dots at 2 px) 07:22 reads {r0.get('err', 0):+.2f} at x "
        f"{r0.get('dx_tiles', 0):+.3f} tile, as it did live")
    selftest_few(rep)
    # the red rule: a flat face looking down below y -0.5 (right at the launcher)
    rep(_red_rule_ok(), "the red rule: a first hit below y -0.5 on a face looking straight down is red; at y -0.4, "
        "or with |normal x| 0.2, it is white")


def _move_dots(a, src, dst, r=4):
    """A black frame with only the (2r+1)-px patches of a around src, pasted at dst (pixels)."""
    out = np.zeros_like(a)
    for (sx, sy), (dx, dy) in zip(src, dst):
        sx, sy, dx, dy = (int(round(v)) for v in (sx, sy, dx, dy))
        out[dy - r:dy + r + 1, dx - r:dx + r + 1] = a[sy - r:sy + r + 1, sx - r:sx + r + 1]
    return out


def _rotate_px(P, c, deg):
    t = math.radians(deg)
    R = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return (np.asarray(P, float) - c) @ R.T + c


def selftest_few(rep):
    """Too few dots to fit (check_few, the model-aim sanity check): cycle 18's frames (3 Dec 09:29, 117.11 degrees
    from 17.3925: the preview hits a boulder 0.38 tile up, 0.43 tile in all; 1 and 2 dots) pass; dots off the plan's
    preview are refused."""
    import harvest_model as hm
    fx = json.load(open(os.path.join(FIX_DIR, "few0929.json")))
    pred = bent_town(fixture_town("harvest/few0929.json"))[0]
    calib = hm.view_calib(hm.load_model(), fx["zoom_dist"])
    x, plan = fx["x_world"], fx["angle_plan"]
    l0 = np.array(to_px(calib, *preview_grid(pred(x, plan))[0]))
    for frame, n in (("few0929.png", 1), ("few0929r.png", 2)):
        a = load_rgb(os.path.join(FIX_DIR, frame))
        t0 = time.monotonic()
        d = read_bent(a, calib, pred, x, plan)
        secs = time.monotonic() - t0
        ok, msg, info = check_few(d)
        rep(not d["ok"] and ok and info["few_dots"] == n
            and d["plan_len_tiles"] < BENT_FEW_SHORT,
            f"cycle 18 {frame} (refused live): {msg}; predicted preview "
            f"{d['plan_len_tiles']:.2f} tile (read {secs:.2f} s)")
        # a wrong camera: the frame 3 px off across the first leg (up-right, the leg runs up-left)
        b = np.roll(a, (-3, 3) if frame.endswith("r.png") else (3, -3), axis=(0, 1))
        ok2, msg2, _ = check_few(read_bent(b, calib, pred, x, plan))
        rep(not ok2, f"cycle 18 {frame} with the camera 3 px off across the line: refused ({msg2[:140]})")
        # rotated about the launcher: dots this near it (0.16-0.32 tile) move under 1 px for 2 degrees, below a
        # dot's centre error, so the angle is the camera model's (it is only checked where dots lie farther out)
        D = np.array([f["px"] for f in d["few"]])
        dd = read_bent(_move_dots(a, D, _rotate_px(D, l0, 2.0)), calib, pred, x, plan)
        shift = float(np.hypot(*(_rotate_px(D, l0, 2.0) - D).T).max())
        rep(check_few(dd)[0] and shift < 1.0, f"cycle 18 {frame}, dots turned 2 degrees about the launcher: moved "
            f"{shift:.2f} px at most, still agree (no image check can see 2 degrees this near the launcher)")
    # 2 dots about 2 tiles out on the 06:49 frame's bounce line (all its other dots blacked out): there 2 degrees is
    # 3-5 px, and the check refuses it
    f = {f["name"]: f for f in json.load(open(BENT_FRAMES))["frames"]}["0649"]
    pred = bent_town(fixture_town(f["town"]))[0]
    calib = hm.view_calib(hm.load_model(), f["zoom_dist"])
    a = load_rgb(os.path.join(FIX_DIR, f["frame"]))
    x, plan = f["x_world"], f.get("angle_plan", f["angle"])
    d = read_bent(a, calib, pred, x, plan)
    Q = preview_grid(pred(x, plan))
    along = [r["along_tiles"] for r in few_dots(preview_to_grid(calib, np.array(d["dots_px"])), np.array(d["dots_px"]),
                                                np.array(d["dots_err_px"]), Q, 0.02)]
    order = np.argsort(along)
    src = np.array(d["dots_px"])[[order[len(order) // 2], order[len(order) // 2 + 3]]]
    l0 = np.array(to_px(calib, *Q[0]))
    ok, msg, info = check_few(read_bent(_move_dots(a, src, src), calib, pred, x, plan))
    rep(ok and info["few_dots"] == 2 and min(r["along_tiles"] for r in info["few"]) > 1.5,
        f"06:49 reduced to 2 dots on the bounce line: {msg}")
    for da in (2.0, -2.0):
        ok2, msg2, _ = check_few(read_bent(_move_dots(a, src, _rotate_px(src, l0, da)), calib, pred, x, plan))
        rep(not ok2, f"those 2 dots turned {da:+g} degrees about the launcher: refused ({msg2[:170]})")
    for da in (2.0, -2.0):
        ok2, msg2, _ = check_few(read_bent(_move_dots(a, src, src), calib, pred, x, plan + da))
        rep(not ok2, f"those 2 dots against a plan {da:+g} degrees off: refused ({msg2[:170]})")


def _red_rule_ok():
    """preview_polyline's red rule on stub raycasts (the game's three comparisons in SetAimDirWorker)."""
    import harvest_sim as hs
    P = type("P", (), {"player_y": -0.84375, "n": 0, "kind": [], "res": [], "held": []})()
    real = hs.raycast_pack
    out = []
    try:
        for hy, nx, want in ((-0.6, 0.0, True), (-0.4, 0.0, False), (-0.6, 0.2, False), (-0.6, -0.05, True)):
            ny = -math.sqrt(1 - nx * nx)
            calls = []

            def stub(P_, alive, x, y, dx, dy, dist, hy=hy, nx=nx, ny=ny, calls=calls):
                calls.append(1)
                return ((hy - y) / dy, nx, ny, 0) if len(calls) == 1 else (1.0, 0.0, 1.0, hs.WALL)
            hs.raycast_pack = stub
            r = hs.preview_polyline(P, 10.0, 90.0, alive=[])
            out.append(r["red"] == want and (len(r["pts"]) == 3))
    finally:
        hs.raycast_pack = real
    return all(out)


# ------------------------------------------------------------------------------------------------ CLI

def frame_calibration(img, fields, calib=None, cam=None, hint=None):
    """Fit the camera of a harvest-mode frame from its wheat fields and carry the calibration to it. Returns
    (calibration dict or None when the fit is refused, the fit's result). hint: a camera to try first
    (last_camera(); harvest_camera.fit)."""
    import harvest_camera as hc
    calib = calib or load_calib()
    cam = cam or hc.load_camera()
    r = hc.fit(img, fields, cam, hint=hint)
    if not r["ok"]:
        return None, r
    return hc.frame_calib(cam, r["C"], calib), r


def last_camera(path=None):
    """The camera of the last logged harvest (data/harvest-aim-log.jsonl), or None: the fit's first guess."""
    try:
        with open(path or AIM_LOG_PATH) as f:
            for line in reversed(f.read().splitlines()):
                c = json.loads(line).get("camera") if line.strip() else None
                if c and len(c) == 3:
                    return [float(v) for v in c]
    except (OSError, ValueError):
        pass
    return None


def _fit_text(r):
    if not r.get("C"):
        return f"camera not fitted: {r.get('reason')}"
    if r.get("by") == "pit":  # harvest_camera.pit_fit
        return (f"camera {r['C']} ({r.get('zoom') or 0:+.2f} tile along the zoom axis from 15:26), pit rim "
                f"{r.get('inliers')} of {r.get('seen')} points on it, sides within {r.get('max_side_shift')} tile"
                + ("" if r["ok"] else f": REFUSED, {r.get('reason')}"))
    if r.get("by") == "town":  # harvest_camera.town_fit
        return (f"camera {r['C']} ({r['zoom']:+.2f} tile along the zoom axis from 15:26), town NCC {r['ncc']:.3f}, "
                f"{r['n_known']:.0f} cells of known kinds, quarters within {r['max_quad_shift']} tile"
                + ("" if r["ok"] else f": REFUSED, {r['reason']}"))
    return (f"camera {r['C']} ({r['zoom']:+.2f} tile along the zoom axis from 15:26), NCC {r['ncc']:.3f}, "
            f"{r['n_seen']} wheat fields checked (+{r['n_partly']} partly in view), worst {r['max_field_px']} px"
            + ("" if r["ok"] else f": REFUSED, {r['reason']}"))


def plan_launch(plan):
    le = plan.get("launch_exact") or {}
    if "x_world" not in le or "aim" not in le:
        raise SystemExit("plan has no launch_exact")
    return float(le["x_world"]), angle_of(le["aim"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("target")
    t.add_argument("plan")
    t.add_argument("--save", help="raw save (meta1.yankai) for the pit bounds")
    t.add_argument("--x", type=float, help="launcher x (world) to aim from instead of the plan's")
    t.add_argument("--frame", help="harvest-mode screenshot: aim in its camera (fitted from the wheat fields)")
    d = sub.add_parser("detect")
    d.add_argument("image")
    d.add_argument("--plan")
    d.add_argument("--save", help="raw save (meta1.yankai): the wheat fields, when the plan is not the town")
    d.add_argument("--fixed", action="store_true", help="read with the 15:26 calibration, no camera fit")
    d.add_argument("--json", action="store_true")
    s = sub.add_parser("state")
    s.add_argument("image")
    sub.add_parser("selftest")
    bf = sub.add_parser("bent-frames", help="the bent-preview read on every saved frame whose launch the game "
                                            "recorded (data/fixtures/harvest/bent-frames.json)")
    bf.add_argument("--scale", type=float, nargs="*", help="PREVIEW_PX_SCALE values to compare (default: the "
                                                           "constant)")
    bf.add_argument("--fit-scale", action="store_true", help="fit PREVIEW_PX_SCALE on these frames' dots (and with "
                                                             "each frame left out)")
    r = sub.add_parser("refit")
    r.add_argument("--write", action="store_true")
    m = sub.add_parser("make-fixtures")
    m.add_argument("--shots", default=os.path.join(ROOT, "shots", "inventory"))
    m.add_argument("--only", nargs="*", help="rebuild only these fixture names")
    a = ap.parse_args()
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    if a.cmd == "refit":
        refit(a.write)
        return
    if a.cmd == "bent-frames":
        if a.fit_scale:
            k, loo = fit_preview_scale(loo=True)
            print(f"PREVIEW_PX_SCALE fitted on {len(loo)} frames: {k:.5f} (constant {PREVIEW_PX_SCALE:g}); each frame "
                  f"left out: {min(loo.values()):.5f} to {max(loo.values()):.5f}")
            return
        for k in (a.scale or [None]):
            print(f"preview scale {PREVIEW_PX_SCALE if k is None else k:g}")
            print_bent_frames(bent_frames(scale=k), "  ")
        return
    if a.cmd == "make-fixtures":
        make_fixtures(a.shots, a.only)
        return
    calib = load_calib()
    import harvest_camera as hc
    root = None
    if getattr(a, "save", None):
        import save_layout
        root = save_layout.parse(open(a.save, "rb").read())

    def fields():
        if root is not None:
            return hc.wheat_from_save(root)
        if a.plan:
            return hc.wheat_from_plan(a.plan)
        return []
    if a.cmd == "target":
        plan = json.load(open(a.plan))
        x, ang = plan_launch(plan)
        bounds = town_bounds(root) if root is not None else None
        if a.frame:
            fc, r = frame_calibration(a.frame, fields(), calib)
            print(_fit_text(r), file=sys.stderr)
            if fc is None:
                sys.exit(1)
            calib = fc
        tg = cursor_target(calib, a.x if a.x is not None else x, ang, bounds)
        if a.frame:
            tg["camera"] = calib["camera"]
        print(json.dumps(tg))
    elif a.cmd == "detect":
        fit_r = None
        if not a.fixed and (a.plan or root is not None):
            fc, fit_r = frame_calibration(a.image, fields(), calib)
            if fc is None:
                print(json.dumps({"ok": False, "reason": _fit_text(fit_r), "camera_fit": fit_r}) if a.json
                      else _fit_text(fit_r))
                sys.exit(1)
            calib = fc
        det = detect(a.image, calib, expect_x=plan_launch(json.load(open(a.plan)))[0] if a.plan else None)
        if fit_r is not None:
            det["camera_fit"] = {k: fit_r[k] for k in ("C", "zoom", "ncc", "n_seen", "n_partly", "max_field_px")}
        if a.plan:
            x, ang = plan_launch(json.load(open(a.plan)))
            ok, msg, info = check(det, x, ang)
            det["check"] = {"ok": ok, "message": msg, **info}
        if a.json:
            print(json.dumps(det))
        elif not det["ok"]:
            if fit_r is not None:
                print(_fit_text(fit_r))
            print(det["reason"])
        else:
            if fit_r is not None:
                print(_fit_text(fit_r))
            print(f"launcher x {det['x_world']:.3f} world (tile {det['gx'] - 0.5:.2f}), angle {det['angle']:.2f} ± "
                  f"{det['angle_sigma']:.2f} degrees, {det['n_dots']} dots over {det['segment_tiles']:.2f} tiles")
            if "check" in det:
                print(("OK: " if det["check"]["ok"] else "OFF: ") + det["check"]["message"])
    elif a.cmd == "state":
        st, info = screen_state(a.image)
        print(st, json.dumps(info))


if __name__ == "__main__":
    main()
