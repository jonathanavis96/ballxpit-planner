#!/usr/bin/env python3
"""Trace check: replay real harvests in the simulator and compare them with what the game did, event by event.

    python3 tools/trace_check.py                      # every reference harvest: accuracy table + first divergence
    python3 tools/trace_check.py --id h05 -v          # one harvest, every compared event
    python3 tools/trace_check.py --latest             # the newest harvest in data/now/ (the director's test cycle)
    python3 tools/trace_check.py --md                 # the table as Markdown (notes/sim-trace.md)
    python3 tools/trace_check.py collect ID --before RAW [--after RAW] [--recording MP4] [--launch X,AX,AY] ...
    python3 tools/trace_check.py video ID --recording MP4     # (re)read the recording's tile changes into video.json
    python3 tools/trace_check.py selftest             # regression: every event in data/fixtures/harvests/regression.json
                                                      # still matches
    python3 tools/trace_check.py exact [-v] [--check | --record]   # bit-exact bounces per worker of every traced
                                                      # harvest (f32 replay, the game's stock forced; exact32.json floors)
    python3 tools/trace_check.py exact --fast --check # the fix-verify loop: incremental build (not release), then that

The reference set is data/fixtures/harvests/<id>/ (README.md there lists where each came from): harvest.json (the
launch the game recorded, the worker order, the world times, the summary), the save just before (decoded; some are
the older data/fixtures/save-2dec-pre-harvest*.json) and the save after (after.json) when one was written after
this harvest and before the next, and video.json when a recording exists.

What is compared, at the finest grain the evidence allows (notes/sim-trace.md):

- **Recording** (video.json): for every resource tile and scaffold on screen, when its sprite changed for good during
  the harvest (a boulder, forest or wheat field changes when a worker takes from it; a scaffold when it completes).
  The time is measured from the harvest clock's first tick, which is the first launch (BaseMgr._LaunchWorkers); the
  simulator's time is from its first launch too. Compared with the simulated harvest's first take from that tile (or
  its completion): the first event, in time, where the two differ by more than TOL seconds, or where one side has it
  and the other does not, is the harvest's first divergence: which worker, its bounce number, game vs simulator.
- **Saves**: per resource tile, the stock the save after holds against the simulated harvest's leftover ticked forward
  to that save (harvest_sim.project_stock); per scaffold or upgrade in progress, the build points it gained (exact:
  nothing else adds points) and whether it completed; stone from TotalResources.
- **Seeds**: without a memory trace the game's frame times and Gold Mine rolls are not known, so each event is also run
  over SEEDS seeds (frame jitter, Gold Mine rolls): an event the game's value falls outside every seed's is a model
  divergence, not chaos. With one (memtrace.csv), the run uses the game's own frame times and Gold Mine results.

The simulator is engine-rs (`bxp trace`, engine-rs/cli/src/trace.rs; build it with `cd engine-rs && cargo build
--release -p bxp-cli`; TRACE_BXP=PATH uses another bxp).
TRACE_F32=1 moves the balls in f32 as the game does (engine-rs FieldOpts.exact_f32) in every engine-rs run (with a
memory trace, from the first ball's own launch aim). TRACE_TOWN=1 lets the town tick through the replay (engine-rs
towntick.rs: regrowth and harvester takes on the world clock), the clock's phase fitted to the regrowth the K lines
show (tick_phase). TRACE_FORCE_STOCK=1 holds every resource building at the stock the trace's K lines show, frame by
frame, and ends the harvest in the game's own last frame (force_events, force_end): each worker is then checked on its
own path (`exact` always does this, and picks each launch frame: launch_options). TRACE_LOSTDT=diff fills a lost frame with the clock difference (game_sequences).

Saves never written between two harvests (8, 9, 10) leave only the recording; harvest 11 has saves and no recording.
"""
import argparse
import bisect
import functools
import gc
import glob
import hashlib
import json
import math
import os
import subprocess
import struct
import sys
import tempfile
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harvest_sim as hs  # noqa: E402

# the helper .exe (PyInstaller) unpacks data/ into sys._MEIPASS and runs this module from its archive: __file__ is
# then not under a checkout, and data/buildings.json was looked for in the temp folder (the 22:16 replay check)
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(ROOT, "data", "fixtures", "harvests")
REGRESSION = os.path.join(FIX, "regression.json")
TOL = 0.4          # seconds: a tile change this close to the simulated take is the same event
SEEDS = 8          # seeds per harvest for the robustness share (frame jitter, Gold Mine rolls)
FPS = 30.0         # the recordings (br-rec.sh / rec.ps1: 30 fps, the game monitor, 2560 x 1508)
SCALE = 2          # frames are read at half resolution
MIN_CHANGE = 25.0  # 100 x (1 - correlation of a tile's grey pattern with its baseline): a lasting change
MEDIAN = 9         # frames: median filter that removes floating numbers, hit puffs and workers passing over
BASE_SECS = 0.2    # seconds after the launch the baseline appearance is taken from
ONSET_HI, ONSET_LO = 0.35, 0.25
CLOCK_BOX = (190, 210, 400, 270)   # x0, y0, x1, y1 of the harvest clock's digits on the game monitor (full res)


# ------------------------------------------------------------------------------------------------ fixtures

def fixture_ids():
    return sorted(d for d in os.listdir(FIX) if os.path.isfile(os.path.join(FIX, d, "harvest.json")))


def load(hid, base=FIX):
    d = os.path.join(base, hid)
    h = json.load(open(os.path.join(d, "harvest.json")))
    h["dir"] = d

    def path(p):
        return None if not p else (os.path.join(ROOT, p) if "/" in p else os.path.join(d, p))
    h["before_path"] = path(h["before"])
    h["after_path"] = path(h.get("after"))
    vp = os.path.join(d, "video.json")
    h["video"] = json.load(open(vp)) if os.path.exists(vp) else None
    return h


def compact(obj, path):
    with open(path, "w") as f:
        f.write(json.dumps(obj, separators=(",", ":")))
        f.write("\n")


def decode_raw(raw):
    """A raw meta1.yankai decoded as layout_now.decode does (data/save.json shape + last_harvest + saved)."""
    import odin
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "save.json")
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "decode_save.py"), raw, "--out", out],
                       check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
        s = json.load(open(out))
    r = odin.load(raw)
    s["source"] = "meta1.yankai"
    s["last_harvest"] = {"x": float(r["LastHarvestX"]), "aim": [float(v) for v in r["LastHarvestAim"]["$items"]]}
    s["saved"] = {"seconds_since_2040": r.get("SecondsSince2040"), "world_time": r.get("WorldTime"),
                  "last_harvest_world_time": r.get("LastHarvestWorldTime")}
    return s


def source_label(p):
    """Where a raw save came from, without machine or home paths: the part from data/ or helper/ on."""
    p = os.path.abspath(p).replace(os.sep, "/")
    for key in ("/data/", "/helper/", "/recordings/"):
        if key in p:
            return p[p.index(key) + 1:]
    return os.path.basename(p)


def cmd_collect(a):
    """Write data/fixtures/harvests/<id>/ from a raw save before and (optionally) after the harvest."""
    d = os.path.join(FIX, a.id)
    os.makedirs(d, exist_ok=True)
    before = decode_raw(a.before)
    after = decode_raw(a.after) if a.after else None
    reuse = None
    if a.reuse_before:
        reuse = os.path.relpath(os.path.abspath(a.reuse_before), ROOT)
        old = json.load(open(a.reuse_before))
        same = [b for b in old["buildings"]] == [b for b in before["buildings"]]
        if not same:
            sys.exit(f"{a.reuse_before} is not the same town as {a.before}")
    else:
        compact(before, os.path.join(d, "before.json"))
    if after:
        compact(after, os.path.join(d, "after.json"))
    read = None   # the aim the job read from the game before the click (helper/aimread.py): the launch, bit for bit
    if a.job:
        jr = (json.load(open(a.job)) or {}).get("result") or {}
        read = jr.get("aim_read") if (jr.get("aim_read") or {}).get("launched", True) else None   # not a dry run's
    if a.launch:
        x, ax, ay = (float(v) for v in a.launch.split(","))
        lsrc = a.launch_source or "given"
    elif after:
        x, (ax, ay) = after["last_harvest"]["x"], after["last_harvest"]["aim"]
        lsrc = "LastHarvestX / LastHarvestAim of the save after"
        if read:
            same = [struct.pack("<f", v) for v in read["aim"]] == [struct.pack("<f", v) for v in (ax, ay)]
            lsrc += (", the aim read from the game before the click to the bit" if same else "")
            if not same:
                print(f"WARNING: the save's launch aim ({ax}, {ay}) is not the one read before the click "
                      f"{tuple(read['aim'])}; the save's is used")
    elif read:
        x, (ax, ay) = jr["plan_launch"]["x_world"], read["aim"]
        lsrc = "the aim read from the game before the click (no save after)"
    else:
        sys.exit("no save after: give --launch X,AX,AY, or --job JOB.json of a job that read the aim")
    wt_b = before["saved"]["world_time"]
    wt_l = after["saved"]["last_harvest_world_time"] if after else None
    h = {
        "id": a.id, "name": a.name or a.id, "time": a.time,
        "before": reuse or "before.json", "after": "after.json" if after else None,
        "launch": {"x": x, "aim": [ax, ay], "angle_deg": round(math.degrees(math.atan2(ay, ax)), 3), "source": lsrc},
        **({"read_aim": read["aim"]} if read else {}),
        "order": before.get("char_worker_order"),
        "order_after": after.get("char_worker_order") if after else None,
        "world_time": {"before": wt_b, "launch": wt_l, "after": after["saved"]["world_time"] if after else None},
        "offline_secs": a.offline,
        # (a caller that builds its own arguments, as the helper's Record this harvest does, has no phase)
        **({"clock_phase": a.phase} if getattr(a, "phase", None) is not None else {}),
        "actual": json.loads(a.actual) if a.actual else None,
        "recording": {"file": os.path.basename(a.recording)} if a.recording else None,
        "sources": {"before": source_label(a.before), "after": source_label(a.after) if a.after else None},
        "note": a.note,
    }
    compact(h, os.path.join(d, "harvest.json"))
    print(f"wrote {d}: before {h['before']}, after {h['after']}, launch x {x:.3f} {h['launch']['angle_deg']} deg")
    if a.recording:
        cmd_video(argparse.Namespace(id=a.id, recording=a.recording, start=None, camera=a.camera))


# ------------------------------------------------------------------------------------------------ the recording

def frames(video, t0=0.0, dur=None, scale=SCALE, crop=None):
    """Yield RGB uint8 frames (H x W x 3) of a recording from t0, at 1/scale resolution."""
    import numpy as np
    W, H = 2560 // scale, 1508 // scale
    vf = f"scale={W}:{H}"
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{t0:.3f}"] + (["-t", f"{dur:.3f}"] if dur else []) + \
        ["-i", video, "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    n = W * H * 3
    try:
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            yield np.frombuffer(buf, np.uint8).reshape(H, W, 3)
    finally:
        p.stdout.close()
        p.wait()


def clock_run(video):
    """(first, last) frame index in which the harvest clock's digits change: the clock ticks from the first launch
    to the end of the harvest. None when the recording shows no running clock."""
    import numpy as np
    x0, y0, x1, y1 = (v // 4 for v in CLOCK_BOX)
    prev, diffs = None, []
    for a in frames(video, scale=4):
        reg = a[y0:y1, x0:x1].astype(np.int16)
        diffs.append(0.0 if prev is None else float(np.abs(reg - prev).mean()))
        prev = reg
    d = np.array(diffs)
    if len(d) < 60:
        return None
    noise = float(np.median(d[1:30])) + 0.5
    on = d > max(3.0, 4 * noise)
    # the clock changes on most frames while it runs (two digits after the point); a run = at least 2 s in which
    # at least half the frames change
    best = None
    k = 0
    while k < len(on):
        if on[k] and on[k:k + 60].mean() >= 0.5:
            j = k
            while j < len(on) and on[j:j + 10].any():   # 0.00 stands still for ~0.6 s before the screen dims
                j += 1
            if best is None or (j - k) > (best[1] - best[0]):
                best = (k, j - 1)
            k = j
        k += 1
    return best


def video_targets(save):
    """Buildings the recording is read for: resource tiles (a take changes them) and scaffolds (completion)."""
    out = []
    for b in save["buildings"]:
        if b["type"] in hs.RES_OF or b.get("state") == "kScaffold":
            out.append(b)
    return out


def overlay_mask(s):
    """Sampled pixels covered by what the harvest draws over the town, not by the town itself: the yellow gold and
    resource numbers that float up from a bounce, the white-lavender worker trails, '+0.20' speed numbers and hit
    puffs, and the peach fill of a scaffold's build bar (drawn above it, over the tiles behind). s: frames x points
    x RGB (float)."""
    r, g, b = s[..., 0], s[..., 1], s[..., 2]
    mn = s.min(2)
    yellow = (r > 190) & (g > 0.75 * r) & (b < 0.55 * r)
    white = (mn > 150) & (s.max(2) - mn < 80)
    coin = (r > 200) & (g > 0.45 * r) & (g <= 0.75 * r) & (b < 0.35 * r)   # the gold coin beside a Gold Mine number
    bar = (r > 190) & (g > 0.6 * r) & (g < 0.85 * r) & (b > 0.45 * r) & (b < 0.75 * r)   # a build bar's peach fill
    return yellow | white | bar, coin


def onsets_from_series(series):
    """{id: seconds after the launch when the tile changed for good, or None} and {id: final level} from the
    per-frame change series (100 x (1 - correlation with the baseline), median-filtered, from the launch). The
    onset is the first frame at ONSET_HI of the final level after which it never drops below ONSET_LO of it: a take's
    puff peaks above the final level, a forest's leaves fade over a second or two."""
    import numpy as np
    tail = int(FPS * 0.5)
    onsets, final = {}, {}
    for k, vals in series.items():
        v = np.asarray(vals, dtype=float)
        end = float(v[-tail:].mean()) if len(v) > tail else float(v.mean())
        final[k] = round(end, 1)
        if end < MIN_CHANGE:
            onsets[k] = None
            continue
        lo_ok = v >= ONSET_LO * end
        stays = np.flip(np.cumprod(np.flip(lo_ok))).astype(bool)
        cand = np.nonzero((v >= ONSET_HI * end) & stays)[0]
        onsets[k] = round(int(cand[0]) / FPS, 3) if len(cand) else None
    return onsets, final


BLOB_FPS = 10.0    # worker sprites are looked for in every third frame
BLOB_BG = (-20, -12, -6, 6, 12, 20)   # background: the median of these frames (at BLOB_FPS) around each one
BLOB_DIFF = 90     # sum |RGB - background| of a pixel that something moved over
BLOB_AREA = (0.02, 0.5)   # a worker sprite's area, in tiles (a tile is ~45 px wide at half resolution, 15:26 zoom)


def worker_blobs(recording, t_start, t_end, cam, C, tiles):
    """Where the workers are, frame by frame (BLOB_FPS from the launch): sprites that move. Each frame is compared
    with the median of frames up to 2 s before and after it (the town without the workers, who keep moving); the
    pixels that differ, less the colours the harvest draws over the town (overlay_mask: numbers, trails, puffs,
    build bars), are grouped, and groups of a worker sprite's size become a position on the ground (grid tiles, the
    camera's plane at z 0.2). A worker that stands still (wedged in a pocket) is not seen. Returns [[x, y], ...] per
    frame."""
    import numpy as np
    from scipy import ndimage
    import harvest_camera as hc
    xs = [x for x, _ in tiles]
    ys = [y for _, y in tiles]
    corners = [[min(xs) - 1, min(ys) - 1, 0.2], [max(xs) + 2, min(ys) - 1, 0.2], [min(xs) - 1, max(ys) + 2, 0.2],
               [max(xs) + 2, max(ys) + 2, 0.2]]
    px = hc.project(cam, C, corners) / SCALE
    W, H = 2560 // SCALE, 1508 // SCALE
    x0, y0 = max(0, int(px[:, 0].min())), max(0, int(px[:, 1].min()) - 40)
    x1, y1 = min(W, int(px[:, 0].max()) + 1), min(H, int(px[:, 1].max()) + 1)
    step = int(round(FPS / BLOB_FPS))
    F = []
    for k, fr in enumerate(frames(recording, t_start, t_end - t_start + 0.05)):
        if k % step == 0:
            F.append(fr[y0:y1, x0:x1].copy())
    F = np.array(F)
    Hm = hc.plane_h(cam, C, 0.2)
    Hinv = np.linalg.inv(Hm)
    tpx = float(np.linalg.norm(hc.project(cam, C, [[20, 5, 0.2]]) - hc.project(cam, C, [[21, 5, 0.2]]))) / SCALE
    amin, amax = BLOB_AREA[0] * tpx * tpx, BLOB_AREA[1] * tpx * tpx
    out = []
    for k in range(len(F)):
        idx = [min(len(F) - 1, max(0, k + o)) for o in BLOB_BG]
        bg = np.median(F[idx], 0)
        fr = F[k].astype(np.int16)
        diff = np.abs(fr - bg).sum(2) > BLOB_DIFF
        over, coin = overlay_mask(fr.astype(float))
        m = ndimage.binary_opening(diff & ~over & ~coin, iterations=1)
        lab, n = ndimage.label(m)
        pts = []
        if n:
            area = ndimage.sum(m, lab, range(1, n + 1))
            cen = ndimage.center_of_mass(m, lab, range(1, n + 1))
            for a_, (cy, cx) in zip(area, cen):
                if amin <= a_ <= amax:
                    q = Hinv @ np.array([(cx + x0) * SCALE, (cy + y0) * SCALE, 1.0])
                    pts.append([round(float(q[0] / q[2]), 2), round(float(q[1] / q[2]), 2)])
        out.append(pts)
    return out


def cmd_video(a):
    """Read the recording: the clock's run, the camera (wheat fields, tools/harvest_camera.py), then each target's
    lasting change against the last frames before the launch."""
    import numpy as np
    from scipy.ndimage import median_filter
    import harvest_camera as hc
    h = load(a.id)
    save = json.load(open(h["before_path"]))
    run = clock_run(a.recording)
    if run is None:
        sys.exit(f"{a.recording}: no running harvest clock found")
    f0, f1 = run
    t_start = f0 / FPS                      # the first frame whose clock differs from the one before
    t_end = f1 / FPS
    pre = 1.2
    t_read = max(0.0, t_start - pre)
    # camera: the frame just before the launch (the workers are not out yet)
    first = next(frames(a.recording, max(0.0, t_start - 0.3), scale=1))
    cam = hc.load_camera()
    fields = hc.wheat_from_plan(save)
    fit = hc.fit(first.astype(float), fields, cam)
    if not fit.get("ok") and getattr(a, "camera", None):
        # the camera the harvest job or the aim log recorded for this harvest, refined from there
        fit = hc.fit(first.astype(float), fields, cam, init=[float(c) for c in a.camera.split(",")])
        c0 = [float(c) for c in a.camera.split(",")]
        if not fit.get("ok") and fit.get("C") and math.dist(fit["C"], c0) <= 0.5:
            fit["ok"] = True
            fit["accepted"] = (f"within {math.dist(fit['C'], c0):.2f} tile of the camera recorded for this harvest, "
                               f"although: {fit.get('reason')}")
    if not fit.get("ok"):
        sys.exit(f"camera fit failed: {fit.get('reason')}")
    C = fit["C"]
    W, H = 2560 // SCALE, 1508 // SCALE
    U = (0.2, 0.35, 0.5, 0.65, 0.8)
    targets = video_targets(save)
    ix, iy, own, keep = [], [], [], []
    for b in targets:
        pts = [[cx + ux, cy + uy, 0.2] for cx, cy in b["cells"] for ux in U for uy in U]
        px = hc.project(cam, C, pts) / SCALE
        inside = (px[:, 0] >= 0) & (px[:, 0] < W) & (px[:, 1] >= 0) & (px[:, 1] < H)
        # UI panels hide the ground (harvest_camera.MASK_BOXES): a target mostly under them is not read
        for x0, y0, x1, y1 in hc.MASK_BOXES:
            inside &= ~((px[:, 0] * SCALE >= x0) & (px[:, 0] * SCALE < x1) & (px[:, 1] * SCALE >= y0) &
                        (px[:, 1] * SCALE < y1))
        if inside.mean() < 0.8:
            continue
        px = px[inside]
        ix.append(np.round(px[:, 0]).astype(int))
        iy.append(np.round(px[:, 1]).astype(int))
        own.append(np.full(len(px), len(keep)))
        keep.append(b)
    ix, iy, own = np.concatenate(ix), np.concatenate(iy), np.concatenate(own)
    rows = [fr[iy, ix] for fr in frames(a.recording, t_read, t_end - t_read + 0.05)]
    s = np.array(rows).astype(float)
    nf_pre = int(round((t_start - t_read) * FPS))
    # the baseline: the first 0.2 s after the launch (the aim preview line is gone, no worker has reached a tile:
    # the first bounce of 2 December's harvests comes after 0.29 s)
    base = np.median(s[nf_pre:nf_pre + int(BASE_SECS * FPS)], 0)
    # the change measure: 1 - the correlation of the tile's grey pattern with its baseline, x 100. Cloud shadows
    # drift over the town and scale its brightness; a take changes the sprite's pattern
    over, coin = overlay_mask(s)
    wheat = np.array([keep[j]["type"] == "kWheatField" for j in own])
    bad = over | (coin & ~wheat[None, :])    # a wheat field is coin-coloured itself
    gray = s.sum(2)
    g0 = base.sum(1)
    D = np.full((len(s), len(keep)), np.nan)
    for j in range(len(keep)):
        m = own == j
        x = np.where(bad[:, m], np.nan, gray[:, m])
        y = np.broadcast_to(g0[m], x.shape)
        ok = ~np.isnan(x)
        n = ok.sum(1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            yv = np.where(ok, y, np.nan)
            xc = x - np.nanmean(x, 1, keepdims=True)
            yc = yv - np.nanmean(yv, 1, keepdims=True)
            r = np.nansum(xc * yc, 1) / np.sqrt(np.nansum(xc * xc, 1) * np.nansum(yc * yc, 1))
        D[:, j] = np.where((n >= max(8, 0.4 * m.sum())) & np.isfinite(r), 100.0 * (1.0 - r), np.nan)
    # a frame where most of a tile is under an overlay keeps the tile's last value
    for j in range(len(keep)):
        col = D[:, j]
        last = 0.0
        for f in range(len(col)):
            if np.isnan(col[f]):
                col[f] = last
            else:
                last = col[f]
    Dm = median_filter(D, size=(MEDIAN, 1), mode="nearest")
    if getattr(a, "dump", None):
        np.savez_compressed(a.dump, D=D, Dm=Dm, ids=np.array([b["id"] for b in keep]), nf_pre=nf_pre)
    series = {str(b["id"]): [int(round(x)) for x in Dm[nf_pre:, j]] for j, b in enumerate(keep)}
    tiles = {(c[0] * 8 + x, c[1] * 6 + y) for c in ((ch["cx"], ch["cy"]) for ch in save["chunks"] if ch["purchased"])
             for x in range(8) for y in range(6)}
    blobs = worker_blobs(a.recording, t_start, t_end, cam, C, tiles)
    onsets, final = onsets_from_series(series)
    out = {"file": os.path.basename(a.recording), "fps": FPS, "clock_start_s": round(t_start, 3),
           "clock_end_s": round(t_end, 3), "clock_secs": round(t_end - t_start, 3), "camera": C,
           "camera_fit": {"ncc": fit.get("ncc"), "max_field_px": fit.get("max_field_px"), "n_seen": fit.get("n_seen"),
                          "accepted": fit.get("accepted")},
           "targets": {str(b["id"]): b["type"] for b in keep}, "onsets": onsets, "final_change": final,
           "series": series, "blob_fps": BLOB_FPS, "blobs": blobs,
           "params": {"scale": SCALE, "median_frames": MEDIAN, "min_change": MIN_CHANGE, "z": 0.2,
                      "baseline_s": pre}}
    compact(out, os.path.join(h["dir"], "video.json"))
    changed = sum(1 for v in onsets.values() if v is not None)
    print(f"video {a.id}: clock {t_start:.2f}-{t_end:.2f} s of the recording, camera {C} (NCC {fit.get('ncc')}), "
          f"{len(keep)} targets read, {changed} changed")


# ------------------------------------------------------------------------------------------------ the simulation

def setup(h, opts=None):
    import layout as lay
    save = lay.load_save(h["before_path"])
    lay.CONF["opts"] = {}
    lay.configure(values={}, staff={})
    L, tiles = lay.town_from_save(), lay.owned_tiles()
    field = hs.Field(L, tiles, save, opts=opts or {})
    crew = hs.crew_from_save(save, field, order=h["order"])
    ce, sm = hs.town_bonuses(L)
    return field, crew, ce, sm, L, save


def town_secs(h):
    wt = h["world_time"]
    if wt.get("launch") is None or wt.get("before") is None:
        return h.get("town_secs") or 0
    return wt["launch"] - wt["before"]


def launch_stock(h, L, save, offline=None):
    secs = town_secs(h)
    off = h.get("offline_secs")
    if offline is not None:
        off = offline
    if off is None:
        off = secs
    return hs.project_stock(L, save, secs, min(off, secs), detail=True)


RUST_BIN = os.environ.get("TRACE_BXP") or os.path.join(ROOT, "engine-rs", "target", "release", "bxp")
FAST_BIN = os.path.join(ROOT, "engine-rs", "target", "fastrelease", "bxp")   # exact --fast builds it (the verify loop only)


def rust_runs(h, seeds, stock, trace=False, frames=None, rolls=None, setup_=None, extra=None, info=None):
    """engine-rs (`bxp trace`) on this harvest: per seed (run tuple and log as harvest_sim.run_many's), and its crew.
    info (a dict): filled with the case's "huts" (the Gatherer's Huts that can send a worker out, each with its worker
    number after the crew)."""
    field, crew, ce, sm, L, save = setup_ or setup(h)
    if not os.access(RUST_BIN, os.X_OK):
        sys.exit(f"{os.path.relpath(RUST_BIN, ROOT)} is not built: cd engine-rs && cargo build --release -p bxp-cli")
    case = {"save": save, "tiles": sorted([list(t) for t in field_tiles(field)]),
            "buildings": [{"id": b.id, "type": b.type, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state,
                           "planned": bool(b.planned)} for b in L],
            "order": h["order"], "exclude": [],
            "launch": [h["launch"]["x"], list(h["launch"]["aim"])], "seeds": list(seeds), "paths": bool(trace)}
    if stock is not None:   # None: bxp projects the stock at the launch itself (its "town": towntick, the game's rules)
        case["stock"] = [[i, u] for i, u in stock.items()]
    if frames:
        case["frames"] = list(frames)
    if rolls:
        case["rolls"] = list(rolls)
    case.update(extra or {})   # field options (fps, frame_jitter, grid_walls) for experiments
    with tempfile.TemporaryDirectory() as td:
        req, out = os.path.join(td, "req.json"), os.path.join(td, "out.json")
        with open(req, "w") as f:
            f.write(json.dumps({"cases": [case]}))   # dumps: the C encoder (json.dump writes piece by piece in Python)
        subprocess.run([RUST_BIN, "trace", "--request", req, "--out", out], check=True, cwd=ROOT)
        with open(out) as f:
            res = json.load(f)["cases"][0]
    if info is not None:
        info["huts"] = res.get("huts") or []
    runs = []
    for r in res["runs"]:
        log = [tuple(e) for e in r["log"]]
        runs.append(((r["bounces"], r["took"], r["bp"], r["gold"], r["wall_bounces"], r["duration"], r["ends"],
                      r["paths"], r["wb"], r["wt"]), log))
    return runs, res["crew"]


def timers_offline(h):
    """Offline seconds between the save before and the launch, from the harvesters' timers in the saves before and after:
    a harvester's timer runs online only and goes back to 0 at its target, so its gain modulo its target is the online
    time modulo its target. None unless one split alone fits at least two harvesters, all of them. (A harvester whose
    target changed or that was built in between does not fit: None.)"""
    w = h.get("world_time") or {}
    if not h.get("after_path") or not os.path.exists(h["after_path"]) or None in (w.get("before"), w.get("launch"), w.get("after")):
        return None
    total, secs = int(w["after"] - w["before"]), int(w["launch"] - w["before"])
    _, _, _, _, L, save = setup(h)
    t0 = {b["id"]: b.get("cur_task_secs") for b in save["buildings"]}
    with open(h["after_path"]) as f:
        t1 = {b["id"]: b.get("cur_task_secs") for b in json.load(f)["buildings"]}
    votes = [(t1[L[i].id] - t0[L[i].id], tgt) for i, _, _, tgt, _ in hs.idle_plan(L, save)[1]
             if L[i].state != "kScaffold" and t0.get(L[i].id) is not None and t1.get(L[i].id) is not None]
    fits = [o for o in range(secs + 1) if all((total - o - d) % tgt == 0 for d, tgt in votes)]
    return fits[0] if len(votes) >= 2 and len(fits) == 1 else None


def town_request(h, frames=None, lead=0):
    """bxp trace's "town" for this harvest: town seconds and offline credit before the launch (the fixture's), and with
    the game's own frames the world clock's phase fitted to the trace's regrowth (else drawn per seed)."""
    secs = town_secs(h)
    off = h.get("offline_secs")
    if off is None:
        off = timers_offline(h)
    town = {"secs": secs, "offline": min(off, secs) if off is not None else secs, "phase": None}
    mt = load_memtrace(h) if frames else None
    if mt is not None:
        first, dts, _, _ = game_sequences(mt, lead)
        if first is not None:
            seen = {}
            for f in (mt.get("dframes") or []) + mt["frames"]:
                seen.setdefault(f["t"], f["dt"])
            ts = sorted(seen)
            start = mt["replay_frame_t"][0]   # the first launch's frame (or, with a lead, the first frame before it)
            before = [t for t in ts if t < start]
            prev = seen[before[-1]] if before else None
            # each replay frame's game time: as recorded; a frame the reader lost adds its dt to the one before. (The
            # game's clock is an f32 sum: at 1849 s, m0346, it runs 0.4 % slower than the sum of the frame times.)
            frame_t, acc = [], start
            for k, d in enumerate(dts):
                rec = mt["replay_frame_t"][k] if k < len(mt["replay_frame_t"]) else None
                acc = rec if rec is not None else (start if k == 0 else acc + d)
                frame_t.append(acc)
            fit = tick_phase(mt, first, dts, frame_t, prev)
            if fit:
                town["phase"], town["prev_dt"] = fit[0], prev if prev is not None else dts[0]
                town["fit"] = {"on_tick_frame": fit[1], "events": fit[2], "ticks": fit[3], "worst_lag": fit[4]}
            # the phase the harvest job read from the game's own clock at the launch (collect --phase), when the
            # fixture holds it: the fit above can be a frame off (a K line shows a tick's regrowth up to a frame late,
            # TICK_MATCH; n-20261208-0502: fitted 0.937, read 0.899, the tick one frame apart and 1,333 bounces
            # instead of 7,421)
            if h.get("clock_phase") is not None:
                town["phase"], town["prev_dt"] = h["clock_phase"], prev if prev is not None else dts[0]
    return town


def field_tiles(field):
    """The owned tiles a Field was built from (its cells that are not walls, plus the empty ones inside its bounds)."""
    return {(x, y) for x in range(field.minx, field.maxx + 1) for y in range(field.miny, field.maxy + 1)
            if field.cells.get((x, y)) != hs.WALL}


def replay_options(h, L, field, f32_on, force_on, frames, launches, lead):
    """simulate's bxp trace options (TRACE_F32, launch frames, TRACE_FORCE_STOCK, TRACE_TOWN), or None."""
    # TRACE_F32=1: the balls moved in f32 as the game moves them (FieldOpts.exact_f32)
    f32 = None
    if f32_on:
        # the launch aim as the game's first ball has it (the save's LastHarvestAim is a few ulps off it)
        mt3 = load_memtrace(h)
        # (a trace may have missed the first ball's launch row: a row after a bounce has the bounced direction)
        ev = min((e for b in (mt3 or {}).get("balls", {}).values() for e in b if e["bounces"] == 0), key=lambda e: e["t"],
                 default=None)
        f32 = {"exact_f32": True}
        if ev:
            f32["launch"] = [h["launch"]["x"], list(ev["aim"])]
    if launches:
        # the game's own launch frames (indices into frames), in place of LAUNCH_GAP
        f32 = dict(f32 or {}, launch_frames=list(launches))
    if force_on and frames:
        # each resource building empty / holding as the game's K lines say, frame by frame: a worker checked
        # against the game on its own path, whatever the replay's other workers took
        f32 = dict(f32 or {}, alive_force=force_events(h, L, field, frames, lead), end_frame=force_end(h, lead))
    if os.environ.get("TRACE_TOWN") == "1":
        # the town ticks through the harvest (towntick.rs), its timers projected from the save before; with
        # the game's frames, the clock's phase fitted to the trace's regrowth
        f32 = dict(f32 or {}, town=town_request(h, frames, lead))
    return f32


def game_stock(h, L, field, save):
    """The stock a replay starts with: the trace's K lines', else the projection from the save before."""
    mt = load_memtrace(h)
    stock = mem_stock(mt, L, field) if mt is not None else None
    return launch_stock(h, L, save)[0] if stock is None else stock


def simulate(h, seed=0, stock=None, trace=False, frames=None, rolls=None, _run=None, launches=None,
             exact=None, force=None, lead=0):
    """One simulated harvest at the recorded launch with the event log (and the paths when trace). Returns a dict.
    exact / force:
    TRACE_F32 / TRACE_FORCE_STOCK for this call (None: the environment's); lead: the frames' lead (game_sequences)."""
    f32_on = os.environ.get("TRACE_F32") == "1" if exact is None else exact
    force_on = os.environ.get("TRACE_FORCE_STOCK") == "1" if force is None else force
    field, crew, ce, sm, L, save = setup(h)
    if stock is None:
        stock = game_stock(h, L, field, save)
    P = hs.pack(field, crew, stock, ce, sm)
    if _run is None:
        f32 = replay_options(h, L, field, f32_on, force_on, frames, launches, lead)
        runs, chars = rust_runs(h, [seed], stock, trace, frames, rolls, (field, crew, ce, sm, L, save), f32)
        r, log = runs[0]
    else:
        (r, log), chars = _run
    by = {w["char"]: w for w in crew}
    crew = [by[c] for c in chars]
    t0 = next((e[1] for e in log if e[0] == "launch"), 0.0)
    first_take, emptied, done_t, takes = {}, {}, {}, {}
    held = {i: P.held[i] for i in range(field.n)}
    for e in log:
        if e[0] == "take":
            _, t, wi, i, amt, nb = e
            first_take.setdefault(i, (t - t0, wi, nb))
            takes.setdefault(i, []).append((t - t0, wi, nb))
            held[i] -= amt
            if held[i] <= 0 and i not in emptied:
                emptied[i] = (t - t0, wi, nb)
        elif e[0] == "complete":
            done_t.setdefault(e[2], e[1] - t0)
    hit_by = {}
    for e in log:
        if e[0] == "hit":
            hit_by.setdefault(e[3], (e[1] - t0, e[2]))
    bounces_of = {}
    for e in log:
        if e[0] == "at":
            bounces_of.setdefault(e[2], []).append((e[1] - t0, e[3]))
    return {"field": field, "crew": crew, "L": L, "save": save, "P": P, "r": r, "log": log, "t0": t0,
            "first_take": first_take, "takes": takes, "emptied": emptied, "done_t": done_t, "hit_by": hit_by, "stock": stock,
            "bounces_of": bounces_of, "duration": r[5], "paths": r[7] if trace else None}


def sim_after_stock(h, sim):
    """{index: units} the save after should hold if the simulated harvest is the game's: the leftover at the end of
    the harvest, ticked forward (online) to the save after's world time from the launch."""
    import copy
    L, save = sim["L"], sim["save"]
    took = sim["r"][1]
    secs = h["world_time"]["after"] - h["world_time"]["launch"]
    _, det = launch_stock(h, L, save)
    synth = copy.deepcopy(save)
    by_id = {b["id"]: b for b in synth["buildings"]}
    for i, b in enumerate(L):
        sb = by_id.get(b.id)
        if sb is None:
            continue
        r = hs.RES_OF.get(b.type)
        if r and i in sim["stock"]:
            sb.setdefault("held_resources", {})[r] = max(0, sim["stock"][i] - took[i])
            sb["cur_task_secs"] = det["timer"].get(i, sb.get("cur_task_secs") or 0)
    for i, tm in det["htimer"].items():   # the harvesters' timers at the launch too
        sb = by_id.get(L[i].id)
        if sb is not None:
            sb["cur_task_secs"] = tm
    return hs.project_stock(L, synth, secs, 0)


def sim_positions(sim, t):
    """[(worker, world x, world y)] of the simulated workers out at time t after the first launch (straight lines
    between the bounce points of the trace)."""
    out = []
    t0 = sim["t0"]
    for wi, path in enumerate(sim["paths"] or []):
        if not path or path[0][2] - t0 > t:
            continue
        p0 = path[0]
        pos = None
        for p1 in path[1:]:
            if p1[2] - t0 >= t:
                span = p1[2] - p0[2]
                u = 0.0 if span <= 0 else (t + t0 - p0[2]) / span
                pos = (p0[0] + (p1[0] - p0[0]) * u, p0[1] + (p1[1] - p0[1]) * u)
                break
            p0 = p1
        if pos is None:
            pos = (p0[0], p0[1])
        out.append((wi, pos[0], pos[1]))
    return out


def cmd_overlay(a):
    """Frames of the recording at the given times after the launch, with the simulated workers drawn on them (a
    numbered dot each, in launch order): where the two harvests part."""
    import numpy as np
    from PIL import Image, ImageDraw
    import harvest_camera as hc
    h = load(a.id)
    v = h["video"]
    if not v:
        sys.exit(f"{a.id} has no video.json")
    sim = simulate(h, a.seed, trace=True)
    cam = hc.load_camera()
    C = v["camera"]
    tiles = []
    for t in a.at:
        fr = next(frames(a.recording, v["clock_start_s"] + t, scale=1))
        im = Image.fromarray(np.ascontiguousarray(fr))
        dr = ImageDraw.Draw(im)
        for wi, x, y in sim_positions(sim, t):
            px = hc.project(cam, C, [[x / hs.TILE + 0.5, y / hs.TILE + 0.5, 0.2]])[0]
            r = 9
            dr.ellipse([px[0] - r, px[1] - r, px[0] + r, px[1] + r], outline=(0, 255, 255), width=3)
            dr.text((px[0] + r + 2, px[1] - r), str(wi), fill=(0, 255, 255))
        dr.text((20, 80), f"{h['name']}  t = {t:.2f} s  (cyan: simulator, seed {a.seed})", fill=(0, 255, 255))
        if a.around is not None:
            b = next(b for b in sim["save"]["buildings"] if b["id"] == a.around)
            cx = sum(c[0] for c in b["cells"]) / len(b["cells"]) + 0.5
            cy = sum(c[1] for c in b["cells"]) / len(b["cells"]) + 0.5
            px = hc.project(cam, C, [[cx, cy, 0.2]])[0]
            im = im.crop((int(px[0]) - 250, int(px[1]) - 200, int(px[0]) + 250, int(px[1]) + 200))
        elif a.crop:
            x0, y0, x1, y1 = a.crop
            im = im.crop((x0, y0, x1, y1))
        tiles.append(im)
    cols = min(len(tiles), a.cols)
    rows = -(-len(tiles) // cols)
    W, H = tiles[0].size
    sheet = Image.new("RGB", (W * cols, H * rows))
    for k, im in enumerate(tiles):
        sheet.paste(im, ((k % cols) * W, (k // cols) * H))
    sheet.save(a.out)
    print(f"wrote {a.out}")


# ------------------------------------------------------------------------------------------------ comparison

def tname(L, i):
    b = L[i]
    return f"{b.type[1:]}#{b.id}"


SHOWS_PARTIAL = ("kBoulder",)   # sprites that change at a partial take; wheat and forest change when (nearly) emptied


def match_event(sim, i, gt, horizon, btype):
    """One recording event against one simulated harvest. gt: when the game's sprite changed for good (None: it
    did not). A resource tile matches when one of the simulator's takes from it lies within TOL of that moment (the
    sprite shows some stock levels, not every one: boulders change at a partial take, wheat fields and forests when
    nearly empty), or when neither side changed it (a partial take from a wheat field or forest may not show). A
    scaffold matches when it completes within TOL of the change."""
    P = sim["P"]
    if P.need[i] > 0 and P.bps[i]:
        st = sim["done_t"].get(i)
        st = None if st is None or st > horizon else st
        ok = (gt is None and st is None) or (gt is not None and st is not None and abs(gt - st) <= TOL)
        return {"kind": "completes", "game": gt, "sim": None if st is None else round(st, 3), "sim_emptied": None,
                "ok": ok, "ev": None if st is None else (st, None, None)}
    tk = [e for e in sim["takes"].get(i, []) if e[0] <= horizon]
    em = sim["emptied"].get(i)
    em = None if em is None or em[0] > horizon else em
    if gt is None:
        ok = not tk or (btype not in SHOWS_PARTIAL and em is None)
        ev = tk[0] if tk else None
    elif not tk:
        ok, ev = False, None
    else:
        ev = min(tk, key=lambda e: abs(e[0] - gt))
        ok = abs(ev[0] - gt) <= TOL
    return {"kind": "take", "game": gt, "sim": None if ev is None else round(ev[0], 3),
            "sim_first": round(tk[0][0], 3) if tk else None, "sim_emptied": None if em is None else round(em[0], 3),
            "ok": ok, "ev": ev}


LOST_R = 0.75      # tiles: a simulated worker this close to a sprite the recording shows is where a game worker is
LOST_N = 4         # samples (at BLOB_FPS) in a row without one = that worker has parted from the game's


def shape_name(L, s):
    return "bottom wall" if s == hs.BOTTOM else "wall" if s < 0 else tname(L, s)


def worker_track(sim, v):
    """Per simulated worker: the share of recording frames with a worker sprite within LOST_R tiles of it, and when it
    first went LOST_N frames without one (its bounce count then and the last thing it bounced on)."""
    import numpy as np
    blobs = v.get("blobs") or []
    fps = v.get("blob_fps", BLOB_FPS)
    L, crew = sim["L"], sim["crew"]
    near = {}
    for k, pts in enumerate(blobs):
        t = k / fps
        P_ = np.array(pts) if pts else np.zeros((0, 2))
        for wi, x, y in sim_positions(sim, t):
            gx, gy = x / hs.TILE + 0.5, y / hs.TILE + 0.5
            d = float(np.min(np.hypot(P_[:, 0] - gx, P_[:, 1] - gy))) if len(P_) else 1e9
            near.setdefault(wi, []).append((t, d))
    out = []
    for wi, seq in sorted(near.items()):
        ok = [d <= LOST_R for _, d in seq]
        lost = None
        run = 0
        for j, good in enumerate(ok):
            run = 0 if good else run + 1
            if run >= LOST_N:
                lost = seq[j - LOST_N + 1][0]
                break
        b = [e for e in sim["bounces_of"].get(wi, []) if lost is not None and e[0] <= lost]
        out.append({"worker": wi, "char": crew[wi]["char"], "tracked": round(sum(ok) / max(1, len(ok)), 2),
                    "lost": None if lost is None else round(lost, 2), "bounces": len(b) if lost is not None else None,
                    "last_hit": shape_name(L, b[-1][1]) if b else None,
                    "last_hit_t": round(b[-1][0], 2) if b else None})
    return out


# ------------------------------------------------------------------------------------------------ the memory trace

def load_memtrace(h):
    """The parsed memory trace of this harvest (memtrace.csv in its folder: helper/memtrace.py), or None."""
    p = os.path.join(h["dir"], "memtrace.csv")
    if not os.path.exists(p):
        return None
    st = os.stat(p)
    return _memtrace(p, st.st_mtime_ns, st.st_size)


@functools.lru_cache(maxsize=2)
def _memtrace(p, mtime_ns, size):
    """The trace file, parsed once (read-only: every caller gets the same dict; game_sequences keeps its results in it)."""
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from helper import memtrace
    on = gc.isenabled()
    gc.disable()   # hundreds of thousands of small objects that all stay: the collector only walks them again and again
    try:
        text = open(p).read()
        mt = memtrace.parse(text)
        # a torn sample's clock at its start -> at its end: what it read happened in between
        cut = (ln.split(",") for ln in text.splitlines() if ln.startswith("T,"))
        mt["torn_to"] = {float(x[1]): float(x[2]) for x in cut if len(x) == 3}
        return mt
    finally:
        if on:
            gc.enable()


def mem_stock(mt, L, field):
    """{layout index: units} the game's resource tiles held when the harvest started: the last K line of each up to the
    first launch (helper/memtrace.py: held gold, wheat, wood, stone, gem), else its first. A trace can start minutes before
    the launch, and tiles regrow in between (m0346: 165 s, 23 tiles). None without K lines."""
    idx = {b.id: i for i, b in enumerate(L)}
    first = game_sequences(mt)[0]
    out = {}
    for bid, rows in mt["buildings"].items():
        i = idx.get(bid)
        if i is not None and field.res[i] and rows:
            # a ball can have hit something before its first sample (n-20261204-0501), so the launch, not the sample
            at = [r for r in rows if first is None or r["t"] <= first - LAUNCH_LEAD / 240] or rows[:1]
            out[i] = sum(at[-1]["held"])
    return out or None


FORCE_LATE = 2   # replay frames a K line's drop in stock waits: the reader can see a hit a frame before the replay's frame of it


def force_events(h, L, field, frames, lead=0):
    """[(replay frame, layout index, units held, rose)] from the memory trace's K lines, for bxp trace's alive_force: the
    stock a K line shows applies from the replay frame after the one it was read in (the frames as game_sequences
    gives them, from the first launch's frame), a drop FORCE_LATE frames later still: n-20261203-0640 worker 2's Boulder
    #20 is empty in the trace a frame before the replay's ball takes its last stone. rose: the units the K line itself
    is higher by than the tile's line before it, when its sample was not torn (else 0): the tile regrew, and the engine
    adds that to the replay's own count at once (no FORCE_RAISE_LAG after the replay's own take: n-20261208-0457 worker
    8, Grand Tree #921)."""
    mt = load_memtrace(h)
    if not mt:
        return []
    game_sequences(mt, lead)
    # each replay frame's game time (the trace's own f32 clock; None for a lost frame put in), as frames are
    known = [(t, k) for k, t in enumerate(mt.get("replay_frame_t") or []) if t is not None]
    if len(known) != len(frames) - sum(1 for t in mt.get("replay_frame_t") or [] if t is None):
        return []
    times = [t for t, _ in known]
    idx = {b.id: i for i, b in enumerate(L)}
    out = []
    for bid, rows in mt["buildings"].items():
        i = idx.get(bid)
        if i is None or not field.res[i] or field.kind[i] not in ("sq", "circ"):
            continue
        prev, at, pb = None, 0, None
        for r in rows:
            a = int(sum(r["held"]))
            if prev == 0 and a == 0 and pb is not None and r["bounces"] > pb:
                # a hit on a tile that reads empty: the town's tick regrew it in the frame a ball took it (the tick runs
                # before the frame's movement), and no sample saw it hold (n-20261204-0639 worker 4's GraniteSlab #179)
                j = bisect.bisect_right(times, r["t"]) - 1
                if j >= 0:
                    at = max(at, known[j][1])
                    # no rise reported (rose 0): inside the replay's own lag a row whose counter was read a frame
                    # after its stock looks the same, and must not bring a unit back
                    out.append((at, i, 1, 0))
                    at = max(at, known[j][1] + 1 + FORCE_LATE)
                    out.append((at, i, 0, 0))
            pb = r["bounces"]
            if a != prev:
                drop = prev is not None and a < prev
                # a torn sample read the drop anywhere up to its end; the replay's own ball takes it before that
                t = max(r["t"], mt["torn_to"].get(r["t"], r["t"])) if drop else r["t"]
                j = bisect.bisect_right(times, t) - 1
                late = FORCE_LATE if drop else 0
                # never before this building's last event: a rise right after a drop waits with it
                at = max(at, known[j][1] + 1 + late if j >= 0 else 0)
                rose = a - prev if prev is not None and a > prev and r["t"] not in mt["torn_to"] else 0
                out.append((at, i, a, rose))
                prev = a
    out.sort(key=lambda e: e[0])   # by frame only: a building's readings in one frame stay in time order (last wins)
    return [list(e) for e in out]


def force_end(h, lead=0):
    """The replay frame (as force_events counts them) in which the game's harvest clock read 0 (F lines' remaining
    seconds), or None."""
    mt = load_memtrace(h)
    if not mt:
        return None
    first = game_sequences(mt, lead)[0]
    at = {t: k for k, t in enumerate(mt.get("replay_frame_t") or []) if t is not None}
    end = next((f["t"] for f in mt["frames"] if f["t"] >= first and f["remaining"] <= 0), None)
    return at.get(end)


EXACT32 = os.path.join(FIX, "exact32.json")


LAUNCH_Y = -0.84375   # the launcher's y (BaseMgr: every worker starts there)
LAUNCH_LEAD = 64   # most frames before the first sample that the replay starts with (launch_options)
LAUNCH_TRIES = 8   # most launch frames tried per worker (exact_workers)


def _first_at(e):
    """(x, y, speed) of a ball's first sample (v2 traces, no bounce yet), else None."""
    return (e["pos"][0], e["pos"][1], e["speed"]) if e.get("pos") and e["bounces"] == 0 and e["wall_bounces"] == 0 else None


def moved_launch(g, dts, launch):
    """The replay frame that first moves worker g's ball, from where its first sample stands (v2 traces): the frames back
    from that sample whose dt x speed add up to the way from the launch point. None when the sample has no position or
    no whole number of frames fits (the trace's frames do not reach back, or the ball has bounced)."""
    at, f0 = g.get("at"), g.get("launch_frame")
    if at is None or f0 is None or launch is None:
        return None
    x, y, speed = at
    way = math.dist((x, y), (launch["x"], LAUNCH_Y))
    acc, k = 0.0, f0 + 1
    while k > 0 and acc + 0.5 * speed * dts[k - 1] < way:
        acc += speed * dts[k - 1]
        k -= 1
    return k if abs(acc - way) < 0.02 * speed * dts[min(k, len(dts) - 1)] else None


def launch_schedule(stood):
    """The frame worker i's launch is due in (a function of i), when most launch frames found from the balls' positions
    follow each other at one spacing (the game launches a worker every 73 frames), else None."""
    import collections
    ks = [(i, k) for i, k in enumerate(stood) if k is not None]
    gaps = collections.Counter(b[1] - a[1] for a, b in zip(ks, ks[1:]) if b[0] == a[0] + 1)
    if not gaps:
        return None
    step = gaps.most_common(1)[0][0]
    at = collections.Counter(k - step * i for i, k in ks).most_common(1)[0]
    if step <= 0 or at[1] < 3 or at[1] * 2 < len(ks):
        return None
    return lambda i: at[0] + step * i


def clock_launch(mt, first, dts):
    """The replay frame of the first launch, from the harvest clock (F lines): the game starts it in the frame before. Only
    with one frame time (a fixed-dt trace) and the clock read before the start; else None. A sample can be read before its
    frame's clock tick, so the frames it says have passed are at most those; the least is it."""
    pre = [f["remaining"] for f in mt["frames"] if f["t"] < first and f["state"] == 4]
    d = dts[0] if dts else 0
    if not pre or d <= 0 or any(abs(x - d) > 1e-6 for x in dts[:30]):
        return None
    at = {t: k for k, t in enumerate(mt["replay_frame_t"]) if t is not None}
    ks = [at[f["t"]] - round((pre[-1] - f["remaining"]) / d) for f in mt["frames"]
          if f["t"] in at and at[f["t"]] < 12 and 0 < f["remaining"] < pre[-1]]
    return max(min(ks) + 2, 0) if ks else None


def launch_options(mt, launch=None):
    """(lead, per worker the replay frames its launch can be): the frame whose dt first moves the ball. A ball absent at
    the trace's sample p and present at the next one, s, was launched in one of the frames p .. s (LaunchWorkers is a
    coroutine: it runs after the frame's movement, and the reader may have read the list before or after it), so it first
    moves in p + 1 .. s + 1. The first sample's own frame is tried first. lead (game_sequences): the frames before the
    first ball's sample that the first worker's options need."""
    times = sorted({f["t"] for f in mt["frames"]})
    seen = sorted({f["t"] for f in (mt.get("dframes") or [])} | set(times))
    first, _, seqs, _ = game_sequences(mt)
    if first is None:
        return 0, []

    def before(t):
        k = bisect.bisect_left(times, t)
        return times[k - 1] if k else t
    lead = min(LAUNCH_TRIES, sum(1 for t in seen if before(seqs[0]["start"]) < t < first))
    while True:
        _, dts, seqs, _ = game_sequences(mt, lead)
        # the first worker can have moved for longer than that when its first sample came (r0413: 9 frames): reach back
        at = seqs[0].get("at")
        if not at or launch is None or lead >= LAUNCH_LEAD or lead >= sum(1 for t in seen if t < first):
            break
        if moved_launch(seqs[0], dts, launch) is not None:
            break
        lead = min(LAUNCH_LEAD, max(lead * 2, 2))
    frame_t = mt["replay_frame_t"]
    known = [(t, k) for k, t in enumerate(frame_t) if t is not None]
    out = []
    stood = [moved_launch(g, dts, launch) for g in seqs]
    due = launch_schedule(stood)
    clk = clock_launch(mt, first, dts)
    for i, g in enumerate(seqs):
        f0 = g["launch_frame"]
        if f0 is None:
            out.append([None])
            continue
        k0 = stood[i]
        if k0 is not None:   # where the ball stands says when it left: the sample's position and time can be a frame apart
            tries = [k0, k0 + 1, k0 - 1]
            if due is not None and abs(due(i) - k0) > 1:   # a sample whose time is older than its position (r0413 worker 9)
                tries = [due(i), due(i) + 1, due(i) - 1] + tries
            if i == 0 and clk is not None:   # Sisyphus's one bounce fits any frame; the harvest clock says which
                tries = [clk] + [k for k in tries if k != clk]
            out.append([k for k in tries if k >= 0][:LAUNCH_TRIES])
            continue
        if g.get("late") and due is not None and due(i) <= f0:
            # first seen after it had bounced: its sample says nothing of when it left, the launch schedule does
            out.append([k for k in (due(i), due(i) + 1, due(i) - 1) if k >= 0])
            continue
        p = before(g["start"])
        lo = max((k for t, k in known if t <= p), default=-1) + 1
        out.append((([clk] if i == 0 and clk is not None else []) + [f0, f0 + 1] + list(range(f0 - 1, lo - 1, -1)))[:LAUNCH_TRIES])
    return lead, out


def plain_result(h, mt, gseq, L, field, save, dts, lead, set_up, extra, pick):
    """exact_workers' plain replay: one run, the replay's own stock and end (exact_workers)."""
    import numpy as np
    F = np.float32
    town = town_request(h, dts, lead)
    # the stock at the launch is the engine's own projection (towntick: the reload's offline credit as the game makes it,
    # n-20261205-2352), not harvest_sim.project_stock's (one regrowth a second offline, harvesters still)
    stock = None
    ex = {k: v for k, v in extra.items() if k not in ("alive_force", "end_frame")}
    ex.update(town=town, events=["dir", "take", "htake", "gold"])
    if pick:
        ex["launch_frames"] = list(pick)
    runs, _ = rust_runs(h, [0], stock, False, dts, None, set_up, ex)
    sdirs, got, hits = {}, {}, 0
    for e in runs[0][1]:
        if e[0] == "dir":
            d = sdirs.setdefault(e[2], [])
            if not d or (F(e[4]), F(e[5])) != d[-1][:2]:
                d.append((F(e[4]), F(e[5]), e[3]))
        elif e[0] in ("take", "htake"):
            got[field.res[e[3]]] = got.get(field.res[e[3]], 0) + e[4]
        elif e[0] == "gold":
            hits += 1
    first = game_sequences(mt, lead)[0]
    tally = [max(f["gathered"][k] for f in mt["frames"] if f["t"] >= first and f.get("gathered")) for k in range(5)]
    return {"bounces": sum(exact_count(g, sdirs.get(k, []))[0] for k, g in enumerate(gseq)),
            "game": sum(len(g["bounces"]) for g in gseq), "hits": hits, "town": town,
            "res": {r[1:].lower(): (got.get(r, 0), tally[1 + k]) for k, r in enumerate(("kWheat", "kWood", "kStone"))}}


def stock_check(hid):
    """The stock at the launch bxp projects from the save before (its "town": towntick, the reload's offline credit as the
    game makes it) against the memory trace's K lines (mem_stock), tile by tile. Returns (differing tiles [(type, id,
    game, bxp)], tiles compared, the game's totals, bxp's). n-20261205-2352 (81 min closed, a Worker's Guild): none of
    357 differ; with the offline credit as one regrowth a second and the harvesters still, 126 did."""
    h = load(hid)
    set_up = setup(h)
    field, crew, ce, sm, L, save = set_up
    mt = load_memtrace(h)
    game = mem_stock(mt, L, field) or {}
    town = {"secs": town_secs(h), "offline": h.get("offline_secs") or 0, "phase": 0.0}
    with tempfile.TemporaryDirectory() as td:
        req, out = os.path.join(td, "req.json"), os.path.join(td, "out.json")
        case = {"save": save, "tiles": sorted([list(t) for t in field_tiles(field)]),
                "buildings": [{"id": b.id, "type": b.type, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl,
                               "state": b.state, "planned": bool(b.planned)} for b in L],
                "order": h["order"], "exclude": [], "launch": [h["launch"]["x"], list(h["launch"]["aim"])],
                "seeds": [0], "paths": False, "town": town, "events": ["dir"]}
        with open(req, "w") as f:
            f.write(json.dumps({"cases": [case]}))
        subprocess.run([RUST_BIN, "trace", "--request", req, "--out", out], check=True, cwd=ROOT)
        with open(out) as f:
            held = json.load(f)["cases"][0]["held"]
    diff, tg, tb = [], {}, {}
    for i in sorted(game):
        r, m = field.res[i], int(round(held[i]))
        tg[r] = tg.get(r, 0) + game[i]
        tb[r] = tb.get(r, 0) + m
        if m != game[i]:
            diff.append((L[i].type, L[i].id, game[i], m))
    return diff, len(game), tg, tb


# The forced replay flies no Gatherer's Hut worker. With the game's stock forced, a ball that parts from the game goes on
# taking that stock on its wrong path, and the hut's ball does part early on a Fast harvest (n-20261208-0457: after 3 of
# its 112 bounces, the K lines seconds behind): it then emptied tiles under workers 1 and 6, which fell below their
# floors (259 < 271, 140 < 189). The plain replay holds the hut's ball instead, by the hut's own timer.
FORCED_HUT = False
LAG_OFF = 2 / 240   # seconds a launch pick's bounces may lag the harvest's offset before an equal count with less lag wins


def _lag(g, sd, n=5):
    """The median time from the game's bounce to the replay's over the first n bounces both have in the same direction (inf:
    none). The two clocks differ by a constant (the replay's starts with its lead frames, and its bounce events fall a
    frame off the game's samples), so the pick compares it with the harvest's own offset (exact_workers)."""
    import numpy as np
    F = np.float32
    d = [s[3] - b[0] for b, s in zip(g["bounces"][:n], sd[:n]) if (s[0], s[1]) == (F(b[2][0]), F(b[2][1]))]
    return sorted(d)[len(d) // 2] if d else float("inf")


def hut_launches(mt, gseq, dts):
    """{hut id: the replay frames its worker's launch can be, the likeliest first} for the Gatherer's Hut workers of a
    trace (game_sequences' "hut"): the frame whose dt first moves the ball, from how far its first sample stands from
    the hut's centre (speed x dt per frame), then that frame's neighbours."""
    out = {}
    for g in gseq:
        bid, f0, at = g.get("hut"), g.get("launch_frame"), g.get("at")
        if bid is None or f0 is None or at is None:
            continue
        pos = (mt.get("building_pos") or {}).get(bid, {}).get("pos")
        k = f0
        if pos:
            way, acc = math.dist(at[:2], pos), 0.0
            k = f0 + 1
            while k > 0 and acc + 0.5 * at[2] * dts[k - 1] < way:
                acc += at[2] * dts[k - 1]
                k -= 1
        out[bid] = [x for x in (k, k + 1, k - 1) if x >= 0]
    return out


def exact_workers(hid, plain=False):
    """Per worker of a traced harvest: how many of the game's bounces the f32 replay reproduces bit for bit, in order
    (`trace_check.py exact`). The replay moves the balls in f32 (TRACE_F32), on the game's frames, launch frames and
    Gold Mine rolls, with the resource stock forced to the game's (force_events, force_end): each worker is checked
    on its own path, not on the stock other workers' already-different paths left. A bounce is matched by the aim the
    game's B line holds after it (exact f32 bits; of several bounces in one frame only the last aim is seen), among
    the replay's next four (and as many more as the frame had unseen bounces). Each worker is launched in the frame, of those the trace leaves open (launch_options), that
    reproduces the most bounces. Returns {"w<k>": {"game", "exact", and at the first miss "miss_bounce", "t", "game_hit",
    "sim_hit", "game_out", "sim_out"}}. plain (`trace_check.py plain`): the launch frames found that way, then one replay
    with nothing else forced: the stock at launch projected from the save before, the town ticking on the game's world
    clock (its phase, which no save holds, from the trace's regrowth), the harvest ended by the engine's own clock.
    Returns {"bounces": exact, "game": n, "res": {resource: (replay, game)}, "hits": paying Gold Mine hits}; gold is dice."""
    import numpy as np
    F = np.float32
    h = load(hid)
    mt = load_memtrace(h)
    first = game_sequences(mt)[0]
    set_up = setup(h)
    field, crew, ce, sm, L, save = set_up
    stock = game_stock(h, L, field, save)
    rolls, _ = game_rolls(mt, {"L": L, "P": hs.pack(field, crew, stock, ce, sm)}, first)
    lead, options = launch_options(mt, h.get("launch"))
    _, dts, gseq, _ = game_sequences(mt, lead)
    bdata = json.load(open(os.path.join(ROOT, "data", "buildings.json")))
    extra = dict(replay_options(h, L, field, True, True, dts, None, lead), events=["dir"])   # only what is compared below
    # a Gatherer's Hut's worker goes out in the frame the trace first shows it in (hut_launches); the engine numbers it
    # after the crew (info["huts"])
    info = {}
    hut_at = hut_launches(mt, gseq, dts) if FORCED_HUT and not plain else {}
    if hut_at:
        extra["hut_frames"] = [[f[0], bid] for bid, f in hut_at.items()]

    def widx(k):
        """The replay's worker number of the game's ball k: the crew's own, a hut's worker by its hut."""
        bid = gseq[k].get("hut")
        return k if bid is None else next((x["worker"] for x in info.get("huts", []) if x["id"] == bid), -1)

    def replays(sets):
        """Per launch frame set ([None]: the engine's own launch gaps): (exact_count per worker, the replay's directions).
        One bxp run for all of them."""
        ex = extra if sets[0] is None else dict(extra, launch_sets=sets)
        runs, _ = rust_runs(h, [0], stock, False, dts, rolls, set_up, ex, info)
        if len(runs) != len(sets) or any(e[0] != "dir" for _, log in runs for e in log):
            sys.exit(f"{RUST_BIN} is older than this tool (no launch_sets / events in bxp trace): build it again")
        out = []
        for _, log in runs:
            sdirs = {}
            for e in log:
                d = sdirs.setdefault(e[2], [])
                # a pierced hit is logged with the aim the ball keeps: no bounce, and BallObj.NumBounces does not count it
                if not d or (F(e[4]), F(e[5])) != d[-1][:2]:
                    d.append((F(e[4]), F(e[5]), e[3], e[1]))
            out.append(([exact_count(g, sdirs.get(widx(k), [])) + (_lag(g, sdirs.get(widx(k), [])),)
                         for k, g in enumerate(gseq)], sdirs))
        return out

    # the launch frames: every worker's first option, then its second, ...; per worker the best (the earliest tried of
    # equals). The workers' paths are independent here (forced stock; the Gold Mine rolls they share move no ball), so
    # one run per option tries all of them at once.
    open_ = bool(options) and None not in [o[0] for o in options]
    pick = [o[0] for o in options]
    if open_:
        best = None
        trials = [[o[min(i, len(o) - 1)] for o in options] for i in range(max(len(o) for o in options))]
        for tried, (got, _) in zip(trials, replays(trials)):
            if best is None:
                # the clocks' constant offset: the median lag of the first options (most of them right)
                lags = sorted(r[2] for r in got if r[2] != float("inf"))
                c = lags[len(lags) // 2] if lags else 0.0
                best = [(r[0], abs(r[2] - c)) for r in got]
            got = [(r[0], r[1], abs(r[2] - c)) for r in got]
            for k, r in enumerate(got):
                # equal counts: the launch frame whose bounces come when the game's do (a worker launched frames late
                # takes its stock after the forced K line already took it: a double take, n-20261204-0848 worker 12)
                # (only when the pick is clearly off, by more than LAG_OFF: a frame's difference is left to the order
                # of the options, as one worker's launch frame moves the others' in the replay: n-20261204-0947)
                if tried[k] != pick[k] and (r[0] > best[k][0] or r[0] == best[k][0] and best[k][1] > LAG_OFF
                                            and r[2] < best[k][1] - LAG_OFF * 0.75):
                    best[k], pick[k] = (r[0], r[2]), tried[k]
        # the paths are not wholly independent: two workers can race for a tile's last unit in one frame (the forced
        # stock follows the K lines a frame late). Then move one worker's launch frame at a time, keeping a move only
        # when it adds bounces over all workers (n-20261205-0138: worker 1 one frame early took Forest #120's last wood
        # in the frame the game's worker 5 took it; 5,163 -> 6,578 of 6,579)
        for _ in range(len(options)):
            base = sum(r[0] for r in replays([pick])[0][0])
            moves = [(k, v) for k, o in enumerate(options) for v in o if v != pick[k]]
            if not moves:
                break
            gains = [(sum(r[0] for r in got) - base, -i) for i, (got, _) in
                     enumerate(replays([pick[:k] + [v] + pick[k + 1:] for k, v in moves]))]
            g, i = max(gains)
            if g <= 0:
                break
            k, v = moves[-i]
            pick[k] = v
    # the hut's launch frame: the sample's position and time can be a frame apart, so its neighbours are tried too
    for bid, tries in hut_at.items():
        k = next(i for i, g in enumerate(gseq) if g.get("hut") == bid)
        best_n = None
        for f in tries:
            extra["hut_frames"] = [[f if b == bid else hut_at[b][0], b] for b in hut_at]
            n = replays([pick if open_ else None])[0][0][k][0]
            if best_n is None or n > best_n:
                best_n, hut_at[bid] = n, [f] + [x for x in tries if x != f]
        extra["hut_frames"] = [[f[0], b] for b, f in hut_at.items()]
    if plain:
        ex = {k: v for k, v in extra.items() if k != "hut_frames"}   # the plain replay's hut fires by its own timer
        got = plain_result(h, mt, gseq, L, field, save, dts, lead, set_up, ex, pick if open_ else None)
        if open_:
            # and with the engine's own launch schedule, kept when it reproduces more: the frames picked above are the
            # forced replay's, which a Fast harvest's K lines mislead (the reader is ~7x slower against game time there;
            # n-20261208-0457: most workers picked a frame late, 1,157 bounces; the engine's schedule, 8,461 of 8,461)
            own = plain_result(h, mt, gseq, L, field, save, dts, lead, set_up, ex, None)
            if own["bounces"] > got["bounces"]:
                got = dict(own, launches="the engine's own schedule")
        return got
    res, sdirs = replays([pick if open_ else None])[0]
    sb = {b["id"]: b for b in save["buildings"]}
    out = {}
    for k, (g, (exact, miss, _l)) in enumerate(zip(gseq, res)):
        if g.get("hut") is not None and not FORCED_HUT:
            continue   # not flown here (FORCED_HUT): no count to report
        sd = sdirs.get(widx(k), [])
        rec = {"game": len(g["bounces"]), "exact": exact}
        if g.get("hut") is not None:
            rec["hut"] = g["hut"]
        if open_ and pick[k] != options[k][0]:
            rec["launch"] = pick[k] - options[k][0]
        if miss:
            j, b, oi = miss
            tg, desc = b[1], str(b[1])
            if isinstance(tg, int) and tg in sb:
                x = sb[tg]
                ct = bdata.get(x["type"], {}).get("collider_type")
                desc = f"#{tg} {x['type'][1:]} rot{x['rotation'] % 4} {({0: 'box', 1: 'poly', 2: 'circle'}).get(ct, ct)}"
            s_t = None
            if oi < len(sd):
                s_t = "wall" if sd[oi][2] < 0 else f"#{L[sd[oi][2]].id}"
            rec.update({"miss_bounce": j + 1, "t": round(b[0], 4), "game_hit": desc, "sim_hit": s_t,
                        "game_out": [float(b[2][0]), float(b[2][1])],
                        "sim_out": [float(sd[oi][0]), float(sd[oi][1])] if oi < len(sd) else None})
        out[f"w{k}"] = rec
    return out


def exact_count(g, sd):
    """(how many bounces of the game's worker g the replay's directions sd [(x, y, shape), f32] reproduce in order, the first miss:
    (index, game bounce, replay index) or None)."""
    import numpy as np
    F = np.float32
    bs = g["bounces"]
    by_no = _exact_by_number(bs, sd, F)
    got, miss = _exact_by_window(bs, sd, F)
    return (got, miss) if got >= by_no else (by_no, (by_no, bs[by_no], by_no) if by_no < len(bs) else None)


def _exact_by_number(bs, sd, F):
    """How many of the game's bounces agree, bounce j of the game being bounce j of the replay (BallObj.NumBounces counts them
    all, seen or not). Every bounce seen must match its own number; only a sample that read the aim of the bounce after (before its
    counter) is let through, when the next bounce seen matches its own number again."""
    seen = [j for j in range(len(bs)) if not (j + 1 < len(bs) and bs[j + 1][0] == bs[j][0])]   # of several in a frame the last
    own = {j: j < len(sd) and (sd[j][0], sd[j][1]) == (F(bs[j][2][0]), F(bs[j][2][1])) for j in seen}
    n = 0
    for q, j in enumerate(seen):
        if own[j]:
            n = j + 1
            continue
        ahead = j + 1 < len(sd) and (sd[j + 1][0], sd[j + 1][1]) == (F(bs[j][2][0]), F(bs[j][2][1]))
        if not (ahead and q + 1 < len(seen) and own[seen[q + 1]]):
            break
    return n


def _exact_by_window(bs, sd, F):
    """The same with a sliding window instead of the number."""
    oi, exact, last = 0, 0, -1
    for j, b in enumerate(bs):
        if j + 1 < len(bs) and bs[j + 1][0] == b[0]:
            continue   # several bounces in one frame: only the last aim is seen
        ga = (F(b[2][0]), F(b[2][1]))
        # the bounce the count says it is first (a run of unseen bounces can repeat an aim), else the earliest equal one
        want = oi + j - last - 1
        span = range(oi, min(oi + j - last + 3, len(sd)))
        hit = next((q for q in ([want] if want in span else []) + list(span) if (sd[q][0], sd[q][1]) == ga), None)
        if hit is None and last == j - 1 and last >= 0 and ga == (F(bs[last][2][0]), F(bs[last][2][1])):
            continue   # the aim of the bounce before: that sample read the aim ahead of the counter (the two are read
            # apart). Counted only once a later bounce matches
        if hit is None:
            return exact, (j, b, oi)
        exact, oi, last = j + 1, hit + 1, j
    return exact, None


def traced_ids():
    return [i for i in fixture_ids() if os.path.exists(os.path.join(FIX, i, "memtrace.csv"))]


def build_fast():
    """exact --fast: bxp in the incremental fastrelease profile (engine-rs/Cargo.toml: the same results as release, seconds
    instead of minutes after a one-file change), used for this run."""
    global RUST_BIN
    path = os.path.expanduser("~/.cargo/bin") + os.pathsep + os.environ.get("PATH", "")
    try:
        subprocess.run(["cargo", "build", "-q", "--profile", "fastrelease", "-p", "bxp-cli"], check=True,
                       cwd=os.path.join(ROOT, "engine-rs"), env=dict(os.environ, PATH=path))
    except (OSError, subprocess.CalledProcessError) as e:
        sys.exit(f"exact --fast: the build failed ({e})")
    RUST_BIN = os.environ["TRACE_BXP"] = FAST_BIN   # the variable too: workers that start by importing this file again


def cmd_exact(a):
    """Bit-exact bounces per worker for the traced fixtures; --check against exact32.json's floors, --record writes them."""
    from concurrent.futures import ProcessPoolExecutor
    if a.fast:
        build_fast()
    ids = a.id or traced_ids()
    # the biggest traces first: none is left running alone at the end
    big = sorted(ids, key=lambda i: -os.path.getsize(os.path.join(FIX, i, "memtrace.csv")))
    if len(ids) == 1:
        res = {ids[0]: exact_workers(ids[0])}
    else:
        with ProcessPoolExecutor(max_workers=a.jobs) as ex:
            got = dict(zip(big, ex.map(exact_workers, big)))
        res = {i: got[i] for i in ids}
    store = json.load(open(EXACT32)) if os.path.exists(EXACT32) else {}
    floors, pfloors = store.get("workers", {}), store.get("plain", {})
    low, total = [], 0
    for hid in ids:
        r = res[hid]
        n = sum(w["exact"] for w in r.values())
        total += n
        parts = []
        for w, v in r.items():
            f = floors.get(f"{hid} {w}")
            if f is not None and v["exact"] < f:
                low.append(f"{hid} {w}: {v['exact']} < {f}")
            parts.append(f"{w} {v['exact']}/{v['game']}" + (f" (b{v['miss_bounce']} {v['game_hit']}; sim {v['sim_hit']})"
                                                           if a.verbose and "miss_bounce" in v else ""))
        print(f"{hid}: {n} bit-exact | " + ", ".join(parts))
    print(f"total {total} bit-exact bounces over {len(ids)} traced harvests")
    # the plain replay (nothing forced: the engine's own stock, town tick, launch schedule and end) of the harvests
    # exact32.json holds a plain floor for (--plain: of every harvest asked for): all balls together
    pres = {}
    for hid in ids:
        if a.plain or hid in pfloors:
            p = pres[hid] = exact_workers(hid, plain=True)
            print(f"{hid}: plain replay {p['bounces']} of {p['game']} bit-exact; "
                  + ", ".join(f"{k} {v[0]}/{v[1]}" for k, v in p["res"].items()) + " (replay/game)")
            if hid in pfloors and p["bounces"] < pfloors[hid]:
                low.append(f"{hid} plain replay: {p['bounces']} < {pfloors[hid]}")
    if a.json:
        # the file keeps its shape (harvest id -> workers) unless --plain asks for the plain replays too
        json.dump(dict(res, **({"plain": pres} if pres and a.plain else {})), open(a.json, "w"), indent=1)
    if a.record:
        compact({"about": "per worker of each traced harvest, the game bounces the f32 replay reproduces bit for bit "
                          "(tools/trace_check.py exact --record); exact --check fails when one drops below. plain: "
                          "the same for the plain replay of a harvest, all balls together (exact --record --plain)",
                 # with --id only those harvests' floors are written again; the others' stay
                 "workers": dict({k: v for k, v in floors.items() if a.id and k.split()[0] not in ids},
                                 **{f"{hid} {w}": v["exact"] for hid in ids for w, v in res[hid].items()}),
                 "plain": dict({k: v for k, v in pfloors.items() if a.id or k in ids},
                               **{k: v["bounces"] for k, v in pres.items()})},
                EXACT32)
        print(f"wrote {EXACT32}")
    if a.check:
        print("\n".join(low) if low else "exact --check: every worker at or above its floor")
        sys.exit(1 if low else 0)


def mem_gathered(mt):
    """The harvest's own counters at the end of the trace (BaseMgr gathered gold, wheat, wood, stone): what the game's
    summary shows, without the town's production that a difference of the saves includes. None without them."""
    g = next((f["gathered"] for f in reversed(mt["frames"]) if f.get("gathered")), None)
    return None if g is None else dict(zip(("gold", "wheat", "wood", "stone"), g[:4]))


OFFLINE_SCAN_MAX = 2000  # offline_fit: the longest gap (s) whose every split is projected


def offline_fit(h, L, save, game_stock):
    """The offline seconds (between the save before and the launch) whose projected stock is the game's, as
    (matching splits, total seconds, mismatches at the fixture's split). The game's K lines settle the offline split."""
    secs = town_secs(h)
    # one projection of secs seconds per split: O(secs^2). n-20261204-1357 (13,630 s offline) ran for hours; the scan
    # is only a note, so a long gap is not scanned (None)
    ok = None if secs > OFFLINE_SCAN_MAX else [
        off for off in range(0, int(secs) + 1)
        if all(st.get(i, 0) == u for st in [hs.project_stock(L, save, secs, off, detail=True)[0]]
               for i, u in game_stock.items())]
    cur, _ = launch_stock(h, L, save)
    bad = [(L[i].type, L[i].id, u, cur.get(i, 0)) for i, u in sorted(game_stock.items()) if cur.get(i, 0) != u]
    return ok, secs, bad


LOST_RUN = 6   # most frames lost in a row that are filled one by one
LOST_FIXED_MAX = 4096   # a fixed frame time: most frames lost in a row that go in one by one (game_sequences)


def lost_run(tp, t, d, top, f32):
    """How many frames of the trace's most common dt (top) between the game times tp and t (the next frame's dt is d) the
    clock leaves room for, exactly, as TimeMgr adds them in f32: 1 .. LOST_RUN, or 0 when none fits."""
    x = tp
    for n in range(1, LOST_RUN + 1):
        x = f32(x + top)
        if f32(x + d) == t:
            return n
    return 0


def game_sequences(mt, lead=0):
    """From a memory trace: (t0, frame times after the first launch's frame, [per ball in launch order: {char,
    bounces: [(t, target, aim, speed)]}], {building id: hits}). A ball's bounce (NumBounces up) is matched to the
    building whose NumBouncesThisHarvest went up in the same frame; when several balls bounced in one frame, by the
    collider each ball last hit (LastHitCol), learnt from the frames with one bounce (LastHitCol and NumWallBounces stay 0
    in a harvest: only battles set them), then by the ball's world position (v2 traces) and the buildings' (P lines): the
    nearest candidate, when it is clearly the nearest. A wall bounce (NumWallBounces up) is 'wall'. Times are the game's own (TimeMgr._gameTime) from the frame of the first launch.
    lead: that many frames before the first launch's come first too (launch_options); launch_frame counts from there.
    Worked out once per trace and lead (the caller must not change the result); mt["replay_frame_t"] is the last call's."""
    key = (lead, os.environ.get("TRACE_LOSTDT"))
    memo = mt.setdefault("_sequences", {})
    if key not in memo:
        mt.pop("replay_frame_t", None)   # a trace without workers sets none
        memo[key] = _game_sequences(mt, lead), mt.get("replay_frame_t")
    res, frame_t = memo[key]
    if frame_t is not None:
        mt["replay_frame_t"] = frame_t
    return res


def _game_sequences(mt, lead):
    from enums import CHAR_TYPE
    first = None
    for evs in mt["balls"].values():
        if first is None or evs[0]["t"] < first:
            first = evs[0]["t"]
    if first is None:
        return None, [], [], {}
    # every frame either reader saw: the frame reader's D lines (#57) and the samples' F lines, by game time (in
    # n-20261203-0740 D alone misses 45 frames, F 22, both together 22)
    seen = {}
    for f in (mt.get("dframes") or []) + mt["frames"]:
        seen.setdefault(f["t"], f["dt"])
    # a frame neither reader saw: the game time moved by more than the next frame's dt (in f32, as TimeMgr adds it);
    # that many frames go in their place, so the replay stays on the game's clock: 1 to LOST_RUN of the trace's most
    # common dt when they fit the clock exactly (lost_run: n = 1 is f32(f32(t_prev + dt) + dt_next) == t), else one of
    # the difference (t - t_prev) - dt_next. Two lost in a row filled as one (0.0082845 s) parted every ball of m0346. An on-time frame reports one fixed value (0.0041625 at 240 Hz:
    # 45 % of the 227k traced frames; only 34 are shorter), a late one its measured interval; the difference is only
    # good to an ulp of the clock (~4e-6 s at 30 s), and that moves every later per-frame position step by an ulp,
    # which a round boulder shows (41 of 46 circle first misses came after a lost frame). TRACE_LOSTDT=diff: the
    # difference always (before 3 Dec 2026).
    def f32(v):
        return struct.unpack("f", struct.pack("f", v))[0]
    # The first launch's own frame is the replay's first: a ball launched in a frame moves by that frame's dt (the f32
    # replay of n-20261203-0610 matches the game for 130+ bounces this way). frame_t: each replay frame's game time
    # (None for an inserted one), for the launch frames below.
    ts = sorted(seen)
    i0 = next((i for i, t in enumerate(ts) if t >= first), len(ts))
    ts = ts[max(0, i0 - lead):]
    # a fixed frame time (helper/fixeddt.py): every frame of the harvest the same dt. Up to its last worker line only:
    # the trace runs on past the summary, after the game's own frame time is back
    last = max((e["t"] for evs in mt["balls"].values() for e in evs), default=first)
    win = [t for t in ts if first <= t <= last]
    if win and len({seen[t] for t in win}) > 1:
        # a trace that stops before the harvest ends (its job failed at the summary: 7 Dec 16:38, n-20261207-1638) has
        # its last worker lines after the helper gave the game its own frame time back: the fixed frame time holds up to
        # the first frame of another length when none after it has the fixed one again. Judged on the whole window,
        # the harvest was taken for a measured one and its 134 lost-frame gaps were filled an ulp off (976 of 3,233
        # bounces bit-exact, every worker parting at its next round collider)
        d0 = seen[win[0]]
        k = next(i for i, t in enumerate(win) if seen[t] != d0)
        if all(seen[t] != d0 for t in win[k:]):
            last = win[k - 1]
            win = win[:k]
    fixed_dt = len({seen[t] for t in win}) == 1
    dts, frame_t = ([seen[ts[0]]], [ts[0]]) if ts else ([], [])
    common = {}
    for d in seen.values():
        common[f32(d)] = common.get(f32(d), 0) + 1
    top = max(common, key=common.get) if common else None
    diff_only = os.environ.get("TRACE_LOSTDT") == "diff"
    for tp, t in zip(ts, ts[1:]):
        d = seen[t]
        tp3, t3, d3 = f32(tp), f32(t), f32(d)   # the trace's text is the f32 value: compare in f32
        if f32(tp3 + d3) != t3:
            # a fixed frame time (every frame of the harvest one dt): k frames were lost, each of that dt, when k of
            # them add up to the game time exactly in f32; they go in as k frames, not one (other traces: as below)
            # (up to LOST_FIXED_MAX: n-20261205-1934 lost 81 frames in a row, 0.475 s, at 0.58 s; under the old cap of
            # 64 they went in as one 0.47 s frame and every worker in the air then left the game's path)
            k, acc = 0, tp3
            while fixed_dt and first <= t <= last and k < LOST_FIXED_MAX and acc < t3:
                acc = f32(acc + d3)
                k += 1
            if fixed_dt and first <= t <= last and acc == t3 and k >= 2:
                dts.extend([d] * (k - 1))
                frame_t.extend([None] * (k - 1))
            else:
                md = f32(f32(t3 - tp3) - d3)
                n = 0 if diff_only else lost_run(tp3, t3, d3, top, f32)
                if n:
                    dts.extend([top] * n)
                    frame_t.extend([None] * n)
                elif md > 0:
                    dts.append(md)
                    frame_t.append(None)
        dts.append(d)
        frame_t.append(t)
    mt["replay_frame_t"] = frame_t   # force_events: a K line's replay frame
    order = sorted(mt["balls"], key=lambda p: mt["balls"][p][0]["t"])
    bincs, hits = {}, {}
    for bid, evs in mt["buildings"].items():
        prev = evs[0]["bounces"]
        for e in evs[1:]:
            d = e["bounces"] - prev
            if d > 0 and e["t"] >= first:
                bincs.setdefault(e["t"], []).extend([bid] * d)
                hits[bid] = hits.get(bid, 0) + d
            prev = e["bounces"]
    # A worker that returned frees its ball object, and the next launch takes it from the pool: its counters start
    # again from 0 while the character read from it stays the first worker's (n-20261203-0640: the Cogitator returned
    # after one bounce and the object went out again at 0.304 s at 7.8, The Itchy Finger's speed). Each run of counters
    # from 0 is its own worker, in launch order.
    raw = []
    HUT_TYPE = 46   # BuildingType kIdleLauncher: the Gatherer's Hut
    hut_pos = {bid: v["pos"] for bid, v in (mt.get("building_pos") or {}).items()
               if v.get("pos") and (mt["buildings"].get(bid) or [{}])[0].get("type") == HUT_TYPE}

    def hut_of(e):
        """The Gatherer's Hut a ball's first sample (no bounce yet, v2 traces) stands in: BaseMgr.LaunchIdleLauncher puts
        the hut's worker at the hut's centre, inside its circle (radius 1.125), far from the launcher. None: a crew ball."""
        if not e.get("pos") or e["bounces"] or e["wall_bounces"]:
            return None
        d = sorted((math.dist(e["pos"], pos), bid) for bid, pos in hut_pos.items())
        return d[0][1] if d and d[0][0] < 1.125 else None

    def unseen(e):
        """A ball's first sample taken after it had already bounced (the reader was behind: n-20261205-1934 saw The
        Carouser first at its 2nd bounce, a pooled ball at its 20th): those bounces, unseen, as if in the sample's frame
        (of several in one frame only the last aim is seen, exact_count), so bounce j stays the ball's NumBounces j."""
        return [[e["t"] - first, "?", e["aim"], e["speed"], e["hit_col"], e["t"], e.get("pos")]
                for _ in range(e["bounces"])]

    for ptr in order:
        evs = mt["balls"][ptr]
        ch = evs[0]["char"]
        name = CHAR_TYPE[ch] if 0 <= ch < len(CHAR_TYPE) else str(ch)
        cur = {"char": name, "start": evs[0]["t"], "bounces": unseen(evs[0]), "at": _first_at(evs[0]),
               "late": evs[0]["bounces"], "hut": hut_of(evs[0])}
        pb, pw = evs[0]["bounces"], evs[0]["wall_bounces"]
        for e in evs[1:]:
            if e["bounces"] < pb or e["wall_bounces"] < pw:
                raw.append(cur)
                cur = {"char": "(pooled ball of %s)" % name, "start": e["t"], "bounces": unseen(e), "at": _first_at(e),
                       "late": e["bounces"], "hut": hut_of(e)}
                pb, pw = e["bounces"], e["wall_bounces"]
                continue
            db, dw = e["bounces"] - pb, e["wall_bounces"] - pw
            for _ in range(max(0, dw)):
                cur["bounces"].append([e["t"] - first, "wall", e["aim"], e["speed"], e["hit_col"], e["t"], e.get("pos")])
            for _ in range(max(0, db - max(0, dw))):
                cur["bounces"].append([e["t"] - first, None, e["aim"], e["speed"], e["hit_col"], e["t"], e.get("pos")])
            pb, pw = e["bounces"], e["wall_bounces"]
        raw.append(cur)
    # the crew in launch order, then the Gatherer's Hut workers that went out during the harvest (n-20261208-0457: the
    # hut fired 26 s in): worker k stays crew member k whenever a hut fires
    raw.sort(key=lambda w: (w["hut"] is not None, w["start"]))
    for w in raw:
        if w["hut"] is not None:
            w["char"] = "(Gatherer's Hut #%d)" % w["hut"]
    # each ball's launch: the replay frame of its first sample (the next one when that frame was lost)
    known = [(t, k) for k, t in enumerate(frame_t) if t is not None]
    for w in raw:
        w["launch_frame"] = next((k for t, k in known if t >= w["start"]), None)
    # The building's hit counter moves in the frame of the hit; the ball's NumBounces is read one sample later in
    # the first traced harvest (n-20261203-0610: Boulder#61 at 31.6146, the ball's bounce at 31.6187). A bounce takes
    # a building hit of its own frame or the frame before; the bounce's time is then the building's (the hit frame).
    frame_ts = sorted({f["t"] for f in mt["frames"]})
    prev_of = {t: frame_ts[k - 1] for k, t in enumerate(frame_ts) if k}
    pool = {t: list(v) for t, v in bincs.items()}
    col_of, by_t = {}, {}
    for w in raw:
        for b in w["bounces"]:
            if b[1] is None:
                by_t.setdefault(b[5], []).append(b)

    def cands(t):
        return [(tt, bid) for tt in (prev_of.get(t), t) if tt is not None for bid in pool.get(tt, [])]

    bpos = {bid: v["pos"] for bid, v in (mt.get("building_pos") or {}).items() if v.get("pos")}

    def nearest(pos, c):
        """The candidate whose building is nearest pos, when less than half as far as the next other building."""
        if pos is None:
            return None
        d = sorted((math.dist(pos, bpos[bid]), (tt, bid)) for tt, bid in c if bid in bpos)
        if not d or len({bid for tt, bid in c}) != len({x[1][1] for x in d}):
            return None   # a candidate without a position: no guess
        others = [x for x in d if x[1][1] != d[0][1][1]]
        return d[0][1] if not others or d[0][0] < 0.5 * others[0][0] else None

    def take(b, tt, bid):
        pool[tt].remove(bid)
        b[1] = bid
        b[0] = tt - first
        if b[4]:
            col_of[b[4]] = bid

    for t in sorted(by_t):   # one bounce and one candidate building: certain
        bs = by_t[t]
        c = cands(t)
        if len(bs) == 1 and len({bid for _, bid in c}) == 1:
            take(bs[0], *c[0])
    for t in sorted(by_t):
        bs = [b for b in by_t[t] if b[1] is None]
        for b in bs:   # the collider the ball last hit, when the trace has it
            c = col_of.get(b[4]) if b[4] else None
            m = [x for x in cands(t) if x[1] == c]
            if m:
                take(b, *m[0])
        bs = [b for b in bs if b[1] is None]
        for b in bs:   # the ball's position: the nearest candidate building, when clearly the nearest
            x = nearest(b[6], cands(t))
            if x:
                take(b, *x)
        bs = [b for b in bs if b[1] is None]
        c = cands(t)
        if len(bs) == 1 and len({bid for _, bid in c}) == 1:
            take(bs[0], *c[0])
        elif len(bs) == len(c) and len({bid for _, bid in c}) == 1:
            for b, x in zip(bs, list(c)):
                take(b, *x)
        elif not c:   # no building hit near it: the bottom collider (NumWallBounces does not count it; the sim's 'wall')
            for b in bs:
                b[1] = "wall"
        else:
            for b in bs:
                b[1] = "?"
    for w in raw:     # the ball's counters are read one frame after the hit: a bounce not timed by a building is moved back
        for b in w["bounces"]:
            if b[0] == b[5] - first and b[5] in prev_of:
                b[0] = prev_of[b[5]] - first
    seqs = [{"char": w["char"], "start": w["start"], "launch_frame": w["launch_frame"], "at": w["at"], "late": w["late"],
             "hut": w["hut"], "bounces": [(b[0], b[1], b[2], b[3]) for b in w["bounces"]]}
            for w in raw]
    return first, dts, seqs, hits


def sim_sequences(sim):
    """The simulated workers' bounces in launch order: [(t from the first launch, target)], target a building id or
    'wall' (the walls and the bottom collider)."""
    L = sim["L"]
    return [[(t, "wall" if s < 0 else L[s].id) for t, s in sim["bounces_of"].get(wi, [])]
            for wi in range(len(sim["crew"]))]


def direction_divergence(gb, sd, s, tol_deg=1.0):
    """The first bounce after which the game's ball leaves in another direction than the simulator's (more than tol_deg
    apart), or None. The ball's aim is read once per frame, so of two bounces in one frame only the second's direction
    is compared; a difference that is gone by the next bounce is such a pair split over two frames and is skipped. Two
    game bounces with the very same aim bits are such a pair too, read over two samples (a real bounce always turns the
    ball): n-20261204-1510 worker 3's bounces 252-253 at #39 (8.7842 / 8.7883 s, both the second one's aim; the
    replay's first of the pair goes the other way and its second matches the game to the bit). The direction is the
    reliable part of a memory trace (the target of a bounce is inferred from the buildings' counters)."""
    def ang(dx, dy):
        return math.degrees(math.atan2(dy, dx))

    n = min(len(gb), len(sd))

    def off(j):
        return (ang(sd[j][1], sd[j][2]) - ang(*gb[j][2]) + 180) % 360 - 180

    seen = []
    for j in range(n):
        if j + 1 < len(gb) and (abs(gb[j + 1][0] - gb[j][0]) < 1e-6 or tuple(gb[j + 1][2]) == tuple(gb[j][2])):
            continue
        d = off(j)
        if abs(d) <= tol_deg:
            seen.append(abs(d))
            continue
        if j + 2 < n and abs(off(j + 1)) <= tol_deg and abs(off(j + 2)) <= tol_deg:
            continue
        prev = max(seen[-30:], default=0.0)
        return {"bounce": j + 1, "game": {"t": round(gb[j][0], 4), "target": gb[j][1], "aim": gb[j][2], "speed": gb[j][3]},
                "sim": {"t": round(sd[j][0], 4), "target": s[j][1] if j < len(s) else None,
                        "dir": [round(sd[j][1], 6), round(sd[j][2], 6)]},
                "off_deg": round(d, 3), "before": gb[j - 1][1] if j else "launch",
                "growth": "drift" if prev > 0.01 else "sudden",
                "prior_max_off_deg": round(prev, 4)}
    if len(gb) != len(sd):
        j = n
        return {"bounce": j + 1, "game": {"t": round(gb[j][0], 4), "target": gb[j][1]} if j < len(gb) else None,
                "sim": {"t": round(sd[j][0], 4)} if j < len(sd) else None, "before": gb[j - 1][1] if j else "launch",
                "growth": "count"}
    return None


def shared_state(div, sim, mt, first):
    """Why a ball that matched to the frame leaves another way: a resource on its path that the other workers emptied
    at another time (the simulator's other workers took other paths), so it is solid in one and passed in the other.
    'shared: ...' or None (then a rule the simulator lacks)."""
    L = sim["L"]
    idx = {b.id: i for i, b in enumerate(L)}
    t = div["game"]["t"]
    # along the ball's last leg (the same in both until here): a resource the two worlds disagree on at t
    at = [e for e in sim["log"] if e[0] == "at" and e[2] == div["worker"]]
    j = div.get("at_index", div["bounce"] - 1)   # the bounce's own 'at' event (pierced hits are not bounces)
    if 0 < j < len(at):
        x0, y0, x1, y1 = at[j - 1][4], at[j - 1][5], at[j][4], at[j][5]
        n = max(2, int(((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 / 0.02))
        seen = []
        for k in range(1, n + 1):
            x, y = x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n
            i = sim["field"].cells.get((int((x + hs.HALF) // hs.TILE), int((y + hs.HALF) // hs.TILE)))
            if isinstance(i, int) and i >= 0 and sim["field"].res[i] and i not in seen:
                seen.append(i)
        for i in seen:
            se = sim["emptied"].get(i)
            rows = mt["buildings"].get(L[i].id) or []
            ge = next((r["t"] - first for r in rows if sum(r["held"]) == 0), None) if rows and sum(rows[0]["held"]) else None
            s_gone = se is not None and se[0] < t - 0.01
            g_gone = ge is not None and ge < t - 0.01
            if s_gone and not g_gone:
                return (f"shared: {L[i].type}#{L[i].id} on the path still held stock in the game, emptied in the "
                        f"simulator at {se[0]:.2f} s by worker {se[1]}")
            if g_gone and not s_gone:
                return f"shared: {L[i].type}#{L[i].id} on the path emptied in the game at {ge:.2f} s, not in the simulator"
    for side, bid in (("game", div["game"].get("target")), ("sim", div["sim"].get("target"))):
        i = idx.get(bid) if isinstance(bid, int) else None
        if i is None or not sim["field"].res[i]:
            continue
        se = sim["emptied"].get(i)
        rows = mt["buildings"].get(bid) or []
        ge = next((r["t"] - first for r in rows if sum(r["held"]) == 0), None) if rows and sum(rows[0]["held"]) else None
        if side == "game" and se is not None and se[0] < t - 0.01 and (ge is None or ge >= t - 0.01):
            return f"shared: {L[i].type}#{bid} still held stock in the game, emptied in the simulator at {se[0]:.2f} s by worker {se[1]}"
        if side == "sim" and ge is not None and ge < t - 0.01 and (se is None or se[0] >= t - 0.01):
            return f"shared: {L[i].type}#{bid} emptied in the game at {ge:.2f} s, still held stock in the simulator"
    return None


def game_rolls(mt, sim, first):
    """The game's own Gold Mine results in order, from a memory trace, or (None, why). Unity's global generator is
    never seeded and cosmetic code draws from it between rolls (notes/sim-code-audit.md, RNG), so the trace records the
    results instead: each paying roll lands as one increase of BaseMgr.ResourcesGathered[gold] (the number sprite's
    flight delays it, the order is kept). Used only when their count equals the Gold Mine hits that can pay (hits
    after the first launch, up to each mine's bounce limit)."""
    g = [f["gathered"][0] for f in mt["frames"] if f.get("gathered") and f["t"] >= first]
    deltas = [b - a for a, b in zip(g, g[1:]) if b > a]
    L, P = sim["L"], sim["P"]
    idx = {b.id: i for i, b in enumerate(L)}
    if mt.get("rng"):   # the generator's own draws (R lines): each paying hit's roll, in hit order (tools/rng_trace.py)
        import rng_trace
        mines = {b.id: (int(P.ea[i]), int(P.ex[i]), int(P.el[i])) for i, b in enumerate(L)
                 if b.type == "kGoldMine" and P.eff[i] == 1}
        dec = rng_trace.decode_rolls(mt, mines, first) if mines else None
        if dec and dec["rolls"] and None not in dec["rolls"]:
            mt["rng_decode"] = {k: v for k, v in dec.items() if k != "rolls"}
            return dec["rolls"], None
    paying = 0
    for bid, evs in mt["buildings"].items():
        i = idx.get(bid)
        if i is None or L[i].type != "kGoldMine" or not P.eff[i] == 1:
            continue
        hits = sum(max(0, e2["bounces"] - e1["bounces"]) for e1, e2 in zip(evs, evs[1:]) if e2["t"] >= first)
        paying += min(hits, P.el[i])
    if len(deltas) != paying:
        return None, f"gold increases {len(deltas)} vs paying Gold Mine hits {paying}: simulated rolls used"
    return deltas, None


def regrowth_times(mt, first):
    """Game times (from the first launch's frame on) at which a resource tile's held units went up: each is a town
    tick (WorldTimeMgr.AddWorldSeconds -> AddTaskSecs)."""
    out = set()
    for evs in mt["buildings"].values():
        for a, b in zip(evs, evs[1:]):
            if b["t"] >= first and any(y > x for x, y in zip(a["held"], b["held"])):
                out.add(b["t"])
    return sorted(out)


TICK_MATCH = 1.5   # frames: a regrowth this close after a tick is on it (tick_phase)


def tick_phase(mt, first, dts, frame_t, prev_dt=None):
    """The world clock's progress at the first replay frame that puts a tick on every regrowth the K lines show:
    WorldTimeMgr adds max(previous frame's dt, this frame's) each frame and ticks at 1 (towntick.rs; summed here in
    f64, the engine sums in f32). Returns (phase, events matched, events, ticks) or None without regrowth to fit to;
    the phase is the middle of the best interval on a 0.001 grid."""
    import numpy as np
    ev = np.array(regrowth_times(mt, first))
    if not len(ev) or not dts:
        return None
    d = np.array(dts, dtype=np.float32).astype(np.float64)
    pd = np.concatenate([[float(np.float32(prev_dt if prev_dt is not None else dts[0]))], d[:-1]])   # in f32, as d
    cum = np.cumsum(np.maximum(d, pd))
    ft = np.array(frame_t)
    # per phase: each regrowth's lag behind the last tick at or before it. The phase that puts a tick right on the most
    # regrowths (a lag under TICK_MATCH frames: the sample can read a tick's change a frame late), then the smallest worst
    # lag among those it matches. Not the smallest worst lag over all: one regrowth off the clock's train (n-20261205-1934:
    # Granite Slab #225 at frame 48, every other on a 172-frame train from frame 261) then drags every tick ~0.24 s early
    tol = TICK_MATCH * float(np.median(d)) if len(d) else 0.0045
    best, grid = None, []
    for k in range(1000):
        c = np.floor(cum + k / 1000.0)
        tt = ft[np.diff(np.concatenate([[0.0], c])) > 0]
        j = np.searchsorted(tt, ev + 1e-4) - 1
        lag = np.where(j >= 0, ev - tt[np.maximum(j, 0)], 9.0)
        hit = lag < tol
        key = (-int(hit.sum()), round(float(lag[hit].max()), 4) if hit.any() else 9.0)
        if best is None or key < best:
            best, grid = key, [(k, len(tt), round(float(lag.max()), 4))]
        elif key == best:
            grid.append((k, len(tt), round(float(lag.max()), 4)))
    k, n, worst = grid[len(grid) // 2]
    return k / 1000.0, -best[0], len(ev), n, worst


def replay_gold(h, mt=None):
    """The replay's gold on the game's own frames, launch frames and Gold Mine rolls (the generator's draws when the
    trace has R lines, else the gold increases when they match the paying hits): {"replay", "game", "rolls"
    ("generator" | "increases" | "simulated"), "decode": rng_trace.decode_rolls' counts} or None without workers. The
    rolls are the game's, so the replay's gold is one number; it differs from the game's only where the path does."""
    mt = mt if mt is not None else load_memtrace(h)
    if mt is None:
        return None
    first, dts, gseq, _ = game_sequences(mt)
    if first is None:
        return None
    rolls, why = game_rolls(mt, simulate(h, 0), first)
    launches = [g["launch_frame"] for g in gseq]
    # in f32 as the game moves (the bounce check's replay does too: exact_workers)
    sim = simulate(h, 0, frames=dts, rolls=rolls, launches=launches if None not in launches else None, exact=True)
    g = mem_gathered(mt)
    dec = mt.get("rng_decode")
    out = {"replay": int(hs.run_metrics(sim["field"], sim["P"], sim["r"])["gold"]),
           "game": None if not g else g.get("gold"),
           "rolls": "generator" if dec else ("simulated" if why else "increases"), "decode": dec}
    if dec:   # how many of the rolls are known (the rest: one of their frame's candidates)
        out.update(known=dec["from_landing"] + dec["from_draws"], hits=dec["hits"])
    return out


def compare_memtrace(h, rep, mt):
    """Per worker: the first bounce whose target differs between the game (memory trace) and the simulator run on the
    game's own frame times; per building: its hits in the harvest, game vs simulator."""
    import numpy as np
    first, dts, gseq, ghits = game_sequences(mt)
    if first is None:
        rep["notes"].append("memory trace without workers")
        return
    rolls, why = game_rolls(mt, simulate(h, 0), first)
    if why:
        rep["notes"].append(why)
    launches = [g["launch_frame"] for g in gseq]
    sim = simulate(h, 0, trace=True, frames=dts, rolls=rolls, launches=launches if None not in launches else None)
    sseq = sim_sequences(sim)
    L = sim["L"]
    workers = []
    t0 = sim.get("t0", 0.0)
    sdirs = {}
    # a pierced hit (a take through a resource) is logged with the aim the ball keeps: no bounce, and the game's
    # NumBounces does not count it (as exact_workers; n-20261204-1510 worker 0's #236 and #198 at 9.50 s); before the
    # first bounce the aim kept is the launch's (n-20261204-0826 worker 7's #64 and #4)
    # Each 'dir' event pairs with the 'at' event before it (one per hit), so the targets (sseq) and the positions
    # (shared_state) are filtered by the same kept indices as the directions.
    la = (h.get("launch") or {}).get("aim")
    last, kept, nth = {}, {}, {}
    for e in sim.get("log") or []:
        if e[0] == "dir":
            d = sdirs.setdefault(e[2], [])
            i = nth[e[2]] = nth.get(e[2], -1) + 1
            aim = (np.float32(e[4]), np.float32(e[5]))
            prev = last.get(e[2], (np.float32(la[0]), np.float32(la[1])) if la else None)
            if aim != prev:
                d.append((e[1] - t0, e[4], e[5]))
                kept.setdefault(e[2], []).append(i)
            last[e[2]] = aim
    for k, g in enumerate(gseq):
        s = sseq[k] if k < len(sseq) else []
        if sdirs.get(k):
            s = [s[i] for i in kept[k] if i < len(s)]
        div = direction_divergence(g["bounces"], sdirs.get(k), s) if sdirs.get(k) else None
        if div and div.get("growth") == "sudden":
            j = div["bounce"] - 1
            ai = kept[k][j] if j < len(kept[k]) else j
            div["growth"] = shared_state(dict(div, worker=k, at_index=ai), sim, mt, first) or "sudden"
        for j in range(max(len(g["bounces"]), len(s)) if div is None and not sdirs.get(k) else 0):
            gb = g["bounces"][j] if j < len(g["bounces"]) else None
            sb = s[j] if j < len(s) else None
            if gb is None or sb is None or (gb[1] != sb[1] and gb[1] != "?"):   # '?': several candidates, unknown
                div = {"bounce": j + 1,
                       "game": None if gb is None else {"t": round(gb[0], 4), "target": gb[1], "aim": gb[2],
                                                        "speed": gb[3]},
                       "sim": None if sb is None else {"t": round(sb[0], 4), "target": sb[1]},
                       "before": g["bounces"][j - 1][1] if j else "launch"}
                break
        workers.append({"worker": k, "char": g["char"], "sim_char": sim["crew"][k]["char"] if k < len(sim["crew"])
                        else None, "game_bounces": len(g["bounces"]), "sim_bounces": len(s), "divergence": div})
    idx = {b.id: i for i, b in enumerate(L)}
    bh = []
    for bid in sorted(set(ghits) | {b.id for i, b in enumerate(L) if sim["r"][0][i] - sim["P"].b0[i]}):
        i = idx.get(bid)
        sv = None if i is None else sim["r"][0][i] - sim["P"].b0[i]
        bh.append({"id": bid, "name": tname(L, i) if i is not None else str(bid), "game": ghits.get(bid, 0),
                   "sim": sv, "ok": ghits.get(bid, 0) == sv})
    rep["mem"] = {"workers": workers, "buildings": bh, "frames": len(dts),
                  "gold": {"replay": int(hs.run_metrics(sim["field"], sim["P"], sim["r"])["gold"]),
                           "rolls": "generator" if mt.get("rng_decode") else ("simulated" if why else "increases"),
                           "decode": mt.get("rng_decode")}}
    gs = mem_stock(mt, L, sim["field"])
    if gs:
        ok, secs, bad = offline_fit(h, L, sim["save"], gs)
        rep["mem"]["stock"] = {"tiles": len(gs), "offline_ok": [ok[0], ok[-1]] if ok else None, "secs": secs,
                               "fixture_offline": h.get("offline_secs"), "fixture_wrong": bad}
        fit = "not scanned (over %d s)" % OFFLINE_SCAN_MAX if ok is None else "%d..%d" % (ok[0], ok[-1]) if ok else "no"
        rep["notes"].append(f"launch stock from the K lines ({len(gs)} tiles); the projection from the save before "
                            f"gives it for {fit} of {secs} s offline"
                            + (f"; at the fixture's split {len(bad)} tiles differ" if bad else ""))
    g = mem_gathered(mt)
    if g:
        rep["totals"]["game_counters"] = g
    divs = [w for w in workers if w["divergence"]]
    if divs:
        w = min(divs, key=lambda w: (w["divergence"]["game"] or w["divergence"]["sim"] or {"t": 1e9})["t"])
        rep["first"] = {"source": "memory", "worker": w["worker"], "char": w["char"], **w["divergence"]}


def compare(h, seeds=SEEDS, verbose=False):
    """The report of one harvest: events (video), tiles and builds (saves), totals, the first divergence."""
    sim = simulate(h, 0, trace=True)
    field, crew, L, P = sim["field"], sim["crew"], sim["L"], sim["P"]
    idx = {b.id: i for i, b in enumerate(L)}
    rep = {"id": h["id"], "name": h["name"], "crew": [w["char"] for w in crew], "workers": [], "first_worker": None,
           "events": [], "tiles": [],
           "builds": [], "totals": {}, "first": None, "notes": []}
    if seeds <= 1:
        others = []
    else:
        runs, chars = rust_runs(h, range(1, seeds), sim["stock"])
        others = [simulate(h, s, stock=sim["stock"], _run=(run, chars)) for s, run in zip(range(1, seeds), runs)]

    def who(ev):
        if ev is None:
            return None
        t, wi, nb = ev
        return {"t": round(t, 3), "worker": wi, "char": crew[wi]["char"], "bounce": nb}

    # ---- the recording
    v = h.get("video")
    if v:
        horizon = v["clock_secs"]
        if v.get("series"):
            v["onsets"], v["final_change"] = onsets_from_series(v["series"])
        for sid, gt in v["onsets"].items():
            i = idx.get(int(sid))
            if i is None:
                continue
            ev = match_event(sim, i, gt, horizon, L[i].type)
            if others:
                hits = sum(match_event(o, i, gt, horizon, L[i].type)["ok"] for o in others)
                ev["seeds_ok"] = round((hits + ev["ok"]) / (len(others) + 1), 2)
            ev.update({"id": int(sid), "name": tname(L, i), "change": v["final_change"].get(sid)})
            by = ev.pop("ev", None)
            ev["by"] = who(by) if by and by[1] is not None else None
            rep["events"].append(ev)
        rep["events"].sort(key=lambda e: min(x for x in (e["game"], e["sim"], 1e9) if x is not None))
        if v.get("blobs"):
            rep["workers"] = worker_track(sim, v)
            lost = [w for w in rep["workers"] if w["lost"] is not None]
            rep["first_worker"] = min(lost, key=lambda w: w["lost"]) if lost else None
        # completions are listed, but the first divergence is taken from the takes: a scaffold's sprite and build
        # bar change with every hit, so its change time is not its completion (the saves give completions exactly)
        bad = [e for e in rep["events"] if not e["ok"] and e["kind"] == "take"]
        if bad:   # the recording is a parked cross-check (the game's code and memory are the reference): reported apart
            rep["first_video"] = dict(bad[0], source="recording")
    # ---- the saves
    if h.get("after_path"):
        after = json.load(open(h["after_path"]))
        ab = {b["id"]: b for b in after["buildings"]}
        bb = {b["id"]: b for b in sim["save"]["buildings"]}
        gap = h["world_time"]["after"] - h["world_time"]["launch"] - sim["duration"]
        if gap < 5:
            rep["notes"].append("the save after was written before the harvest's end could have been saved")
        runs = ((after.get("stats") or {}).get("NumBattlesPlayed") or 0) - (
            (sim["save"].get("stats") or {}).get("NumBattlesPlayed") or 0)
        late = runs > 0
        if late:
            rep["notes"].append(f"{runs} pit run(s) between the launch and the save after (NumBattlesPlayed): the town "
                                "ticks in 10 s steps there, so its tile stock tests the idle model, not the harvest; "
                                "tiles not counted")
        pred = sim_after_stock(h, sim)
        lo, _ = launch_stock(h, L, sim["save"], offline=0)
        hi, _ = launch_stock(h, L, sim["save"], offline=10 ** 9)
        for i, b in enumerate(L):
            r = hs.RES_OF.get(b.type)
            if not r or i not in pred or b.id not in ab:
                continue
            game = (ab[b.id].get("held_resources") or {}).get(r, 0)
            exact = lo.get(i) == hi.get(i) and not late
            took = sim["r"][1][i]
            row = {"id": b.id, "name": tname(L, i), "at_launch": sim["stock"].get(i), "sim_took": took,
                   "after_pred": pred[i], "after_game": game, "exact": exact, "ok": pred[i] == game,
                   "by": who(sim["first_take"].get(i))}
            rep["tiles"].append(row)
        for i, b in enumerate(L):
            if not (P.need[i] > 0 and P.bps[i]) or b.id not in ab:
                continue
            g0, g1 = bb[b.id], ab[b.id]
            g_done = (g1.get("state") != g0.get("state")) or (g1.get("upgrade_lvl") != g0.get("upgrade_lvl"))
            g_pts = None if g_done else (g1.get("upgrade_pts") or 0) - (g0.get("upgrade_pts") or 0)
            s_done = i in sim["done_t"]
            s_pts = None if s_done else sim["r"][2][i]
            rep["builds"].append({"id": b.id, "name": tname(L, i), "game_done": g_done, "sim_done": s_done,
                                  "game_pts": g_pts, "sim_pts": s_pts, "need": P.need[i],
                                  "ok": g_done == s_done and g_pts == s_pts,
                                  "hit_by": who((sim["hit_by"][i][0], sim["hit_by"][i][1], None))
                                  if i in sim["hit_by"] else None})
        ts = after["total_resources_ever"]
        t0 = sim["save"]["total_resources_ever"]
        rep["totals"]["stone_saves"] = (ts.get("kStone", 0) - t0.get("kStone", 0))
    mt = load_memtrace(h)
    if mt is not None:
        compare_memtrace(h, rep, mt)
    m = hs.run_metrics(field, P, sim["r"])
    rep["totals"]["sim"] = {k: m[k] for k in ("gold", "stone", "wheat", "wood", "completed")}
    # TRACE_TOWN=1: the harvesters' takes on the town's ticks (bxp trace "htake") count in the harvest too
    htake = [e for e in sim["log"] if e[0] == "htake"]
    if htake:
        rep["totals"]["sim_harvesters"] = {}
        for e in htake:
            k = field.res[e[3]][1:].lower() if field.res[e[3]] else None
            if k in rep["totals"]["sim"]:
                rep["totals"]["sim"][k] += e[4]
                rep["totals"]["sim_harvesters"][k] = rep["totals"]["sim_harvesters"].get(k, 0) + e[4]
    if h.get("actual"):
        rep["totals"]["game"] = h["actual"]
    if rep["totals"].get("game_counters"):   # the game's own counters beat a summary or a save difference
        rep["totals"]["game"] = dict(rep["totals"]["game_counters"], completed=(h.get("actual") or {}).get("completed"))
    if rep["first"] is None:
        bad = [t for t in rep["tiles"] if t["exact"] and not t["ok"]] + [b for b in rep["builds"] if not b["ok"]]
        if bad:
            bad.sort(key=lambda e: (e.get("by") or e.get("hit_by") or {"t": 1e9})["t"])
            rep["first"] = dict(bad[0], source="saves")
    return rep


def summary_row(rep):
    ev = rep["events"]
    tl = [t for t in rep["tiles"] if t["exact"]]
    bl = rep["builds"]
    f = rep["first"]
    if f is None:
        first = "none"
    elif f["source"] == "memory":
        g, sm_ = f.get("game") or {}, f.get("sim") or {}
        first = (f"{f['char']} (#{f['worker']}) bounce {f['bounce']} after {f['before']}: game {g.get('target')} at "
                 f"{g.get('t')} s, sim {sm_.get('target')} at {sm_.get('t')} s")
    elif f["source"] == "recording":
        by = f.get("by")
        first = (f"{f['name']} {f['kind']}: game {fmt_t(f['game'])}, sim {fmt_t(f['sim'])}"
                 + (f" ({by['char']}, bounce {by['bounce']})" if by else ""))
    else:
        by = f.get("by") or f.get("hit_by")
        if "after_game" in f:
            first = f"{f['name']} stock after: game {f['after_game']}, sim {f['after_pred']}"
        else:
            first = (f"{f['name']} build: game {'done' if f['game_done'] else f['game_pts']}, sim "
                     f"{'done' if f['sim_done'] else f['sim_pts']}")
        if by:
            first += f" (first sim hit {by['char']} at {by['t']:.2f} s)"
    fw = rep.get("first_worker")
    wk = rep.get("workers") or []
    return {
        "harvest": rep["name"],
        "tracked": f"{sum(w['tracked'] for w in wk) / len(wk):.0%}" if wk else "-",
        "worker": (f"{fw['char']} (#{fw['worker']}) at {fw['lost']:.1f} s, after {fw['bounces']} bounces, last on "
                   f"{fw['last_hit']} at {fw['last_hit_t']} s" if fw else ("none" if wk else "-")),
        "events": f"{sum(e['ok'] for e in ev)}/{len(ev)}" if ev else "-",
        "tiles": f"{sum(t['ok'] for t in tl)}/{len(tl)}" if tl else "-",
        "builds": f"{sum(b['ok'] for b in bl)}/{len(bl)}" if bl else "-",
        "stone": (f"{rep['totals']['sim']['stone']} / " + (str(rep["totals"]["game"]["stone"]) if rep["totals"].get("game")
                  else f"{rep['totals']['stone_saves']} (saves)" if "stone_saves" in rep["totals"] else "-")),
        "gold": (f"{rep['totals']['sim']['gold']} / " + (str(rep["totals"]["game"].get("gold")) if rep["totals"].get("game")
                 else "-")),
        "first": first,
    }


def fmt_t(t):
    return "never" if t is None else f"{t:.2f} s"


def print_report(rep, verbose=False):
    row = summary_row(rep)
    print(f"== {rep['name']} ({rep['id']}): events {row['events']}, tiles {row['tiles']}, builds {row['builds']}, "
          f"stone sim/game {row['stone']}, gold sim/game {row['gold']}")
    print(f"   first divergence: {row['first']}")
    print(f"   workers on a game worker: {row['tracked']}; first lost: {row['worker']}")
    if verbose:
        for w in rep.get("workers") or []:
            print(f"   worker {w['worker']} {w['char']:<14} tracked {w['tracked']:.0%}  lost {w['lost']}  bounces "
                  f"{w['bounces']}  last {w['last_hit']} at {w['last_hit_t']}")
    for n in rep["notes"]:
        print(f"   note: {n}")
    if verbose:
        for e in rep["events"]:
            by = e.get("by")
            print(f"   {'ok ' if e['ok'] else 'XX '} {e['name']:<22} {e['kind']:<10} game {fmt_t(e['game']):>8} sim "
                  f"{fmt_t(e['sim']):>8} first {fmt_t(e.get('sim_first')):>8} emptied {fmt_t(e['sim_emptied']):>8} "
                  f"seeds {e.get('seeds_ok')}"
                  + (f"  {by['char']} b{by['bounce']}" if by else ""))
        for t in rep["tiles"]:
            print(f"   {'ok ' if t['ok'] else 'XX '} {t['name']:<22} launch {t['at_launch']} took {t['sim_took']} "
                  f"after sim {t['after_pred']} game {t['after_game']}{'' if t['exact'] else ' (stock uncertain)'}")
        for b in rep["builds"]:
            print(f"   {'ok ' if b['ok'] else 'XX '} {b['name']:<22} game {'done' if b['game_done'] else b['game_pts']} "
                  f"sim {'done' if b['sim_done'] else b['sim_pts']} (need {b['need']})")


def table(reps, md=False):
    rows = [summary_row(r) for r in reps]
    cols = ["harvest", "tiles", "builds", "stone", "gold", "first", "events"]
    heads = ["harvest", "tile stock after (exact)", "build points / completions", "stone sim / game",
             "gold sim / game", "first divergence (saves, memory trace)", "recording cross-check (tile changes)"]
    if md:
        out = ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
        out += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in rows]
    else:
        out = [" | ".join(heads)] + [" | ".join(str(r[c]) for c in cols) for r in rows]
    return "\n".join(out)


# ------------------------------------------------------------------------------------------------ --latest

def raw_saves():
    """Raw saves this checkout holds: data/now/*/meta1.yankai, data/backups/*/meta1*.yankai, helper/jobs/*/save-before."""
    pats = ["data/now/*/meta1.yankai", "data/backups/*/meta1*.yankai", "helper/jobs/*/save-before/meta1.yankai"]
    out = []
    for p in pats:
        out += glob.glob(os.path.join(ROOT, p))
    return out


def cmd_latest(a):
    """The newest harvest the saves in data/now/ show: the newest save whose last launch is newer than the save
    before it; the save before = the newest raw save written before that launch."""
    import odin
    info, seen = [], set()
    for p in raw_saves():
        hsh = hashlib.sha1(open(p, "rb").read()).hexdigest()
        if hsh in seen:
            continue
        seen.add(hsh)
        try:
            r = odin.load(p)
        except Exception:
            continue
        info.append((r.get("WorldTime") or 0, r.get("LastHarvestWorldTime") or 0, p))
    info.sort()
    afters = [x for x in info if "/data/now/" in x[2].replace(os.sep, "/")]
    for wt, lh, p in reversed(afters):
        befores = [x for x in info if x[0] < lh and x[1] < lh]
        if befores:
            before = max(befores, key=lambda x: (x[0], "new" in x[2]))
            break
    else:
        sys.exit("no harvest found in data/now/ with a save before it")
    tmp = tempfile.mkdtemp(prefix="trace-latest-")
    args = argparse.Namespace(id="latest", before=before[2], after=p, recording=a.recording, launch=None, camera=None,
                              launch_source=None, name="latest", time=None, offline=None, actual=None, note=None,
                              reuse_before=None)
    global FIX
    FIX = tmp
    cmd_collect(args)
    rep = compare(load("latest", tmp), seeds=a.seeds)
    print(f"before: {source_label(before[2])}, after: {source_label(p)}")
    print_report(rep, verbose=a.verbose)
    return rep


# ------------------------------------------------------------------------------------------------ regression

def matched_set(reps):
    out = []
    for r in reps:
        # the recording is a parked cross-check: its events are not held as regressions
        # a worker's bounces that match the game before its first divergence: held as a floor (selftest)
        out += [f"{r['id']} worker {w['worker']} bounces>={(w['divergence'] or {}).get('bounce', w['game_bounces'] + 1) - 1}"
                for w in (r.get("mem") or {}).get("workers", [])]
        out += [f"{r['id']} hits {b['id']}" for b in (r.get("mem") or {}).get("buildings", []) if b["ok"]]
        out += [f"{r['id']} tile {t['id']}" for t in r["tiles"] if t["ok"] and t["exact"]]
        out += [f"{r['id']} build {b['id']}" for b in r["builds"] if b["ok"]]
    return sorted(out)


def selftest(say=None, seeds=1):
    """Every event, tile and build in regression.json still matches (a fix may add matches, never lose one), and
    the first take of harvest 5's first boulder lands within TOL of the recording (the time alignment)."""
    ok_all = True

    def rep_(ok, msg):
        nonlocal ok_all
        ok_all &= bool(ok)
        (say or (lambda o, m: print(("OK   " if o else "FAIL ") + m)))(ok, msg)
    if not os.path.exists(REGRESSION):
        rep_(False, f"no {REGRESSION}: run `trace_check.py record` first")
        return False
    want = set(json.load(open(REGRESSION))["matched"])
    reps = [compare(load(i), seeds=seeds) for i in fixture_ids()]
    have = set(matched_set(reps))

    def floor_met(k):   # "<id> worker <k> bounces>=<n>": met by the same worker with at least n matching bounces
        if "bounces>=" not in k:
            return k in have
        head, n = k.split("bounces>=")
        return any(h.startswith(head + "bounces>=") and int(h.split(">=")[1]) >= int(n) for h in have)
    lost = sorted(k for k in want if not floor_met(k))
    rep_(not lost, f"trace regression: {len(want)} matched events, tiles and builds recorded, {len(have)} match now"
         + (f"; lost: {lost[:12]}" if lost else ""))
    h5 = next((r for r in reps if r["id"] == "h05"), None)
    if h5:
        e = next((e for e in h5["events"] if e["id"] == 35), None)
        rep_(e is not None and e["ok"], f"harvest 5 Boulder#35 first take: game {e and e['game']}, sim "
             f"{e and e['sim']} (time alignment)")
    if "r0413" in fixture_ids():
        r = exact_workers("r0413", plain=True)
        rep_(r["bounces"] == r["game"] and all(x == g for x, g in r["res"].values()),
             f"r0413 plain replay (nothing forced but frames and launches): bounces {r['bounces']} of {r['game']}, {r['res']}")
    return ok_all


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("collect")
    c.add_argument("id")
    c.add_argument("--before", required=True)
    c.add_argument("--after")
    c.add_argument("--reuse-before", help="an existing decoded fixture of the same town to point at")
    c.add_argument("--recording")
    c.add_argument("--launch", help="X,AX,AY when the save after does not hold this harvest's launch")
    c.add_argument("--launch-source")
    c.add_argument("--job", help="the harvest job's job.json: the aim it read from the game before the click is checked "
                                 "against the save's, and is the launch when there is no save after")
    c.add_argument("--name")
    c.add_argument("--time")
    c.add_argument("--offline", type=float)
    c.add_argument("--phase", type=float, help="the world clock's progress at the launch as the harvest job read it "
                   "from the game (its forecast request's phase): the plain replay's town tick uses it")
    c.add_argument("--actual", help="JSON of the summary screen")
    c.add_argument("--note")
    c.add_argument("--camera", help="X,Y,Z: the camera recorded for this harvest (fit start)")
    v = sub.add_parser("video")
    v.add_argument("id")
    v.add_argument("--recording", required=True)
    v.add_argument("--start", type=float)
    v.add_argument("--camera", help="X,Y,Z: a camera to start the fit from (the aim log's or the job's)")
    v.add_argument("--dump", help="write the per-frame change series (npz) for inspection")
    o = sub.add_parser("overlay")
    o.add_argument("id")
    o.add_argument("--recording", required=True)
    o.add_argument("--at", type=float, nargs="+", required=True, help="seconds after the launch")
    o.add_argument("--crop", type=int, nargs=4, help="x0 y0 x1 y1 on the game monitor")
    o.add_argument("--around", type=int, help="crop 500 x 400 px around this building id")
    o.add_argument("--cols", type=int, default=4)
    o.add_argument("--seed", type=int, default=0)
    o.add_argument("--out", required=True)
    sub.add_parser("selftest")
    x = sub.add_parser("exact", help="bit-exact bounces per worker (f32 replay, forced stock) for the traced harvests")
    x.add_argument("--id", action="append")
    x.add_argument("--jobs", type=int, default=min(12, os.cpu_count() or 4))   # about 200 MB each
    x.add_argument("--fast", action="store_true", help="build bxp first, incrementally (cargo profile fastrelease: the same "
                                                       "results as release), and use it: the fix-verify loop")
    x.add_argument("--check", action="store_true", help="fail when a worker is below its floor in exact32.json")
    x.add_argument("--record", action="store_true", help="write exact32.json from this run")
    x.add_argument("--plain", action="store_true", help="also the plain replay of each harvest (nothing forced); with "
                   "--record its bounces become that harvest's plain floor")
    x.add_argument("--json")
    x.add_argument("-v", "--verbose", action="store_true")
    pl = sub.add_parser("plain", help="one f32 replay of a traced harvest, stock and end not forced: resources and bounces")
    pl.add_argument("--id", action="append", required=True)
    sk = sub.add_parser("stock", help="the stock at the launch bxp projects from the save before, against the K lines")
    sk.add_argument("--id", action="append")
    s = sub.add_parser("record", help="write regression.json from what matches now")
    s.add_argument("--seeds", type=int, default=1)
    ap.add_argument("--id", action="append")
    ap.add_argument("--latest", action="store_true")
    ap.add_argument("--recording", help="with --latest: the harvest's recording")
    ap.add_argument("--seeds", type=int, default=SEEDS)
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--md", action="store_true")
    ap.add_argument("--json")
    a = ap.parse_args()
    if a.cmd == "collect":
        return cmd_collect(a)
    if a.cmd == "video":
        return cmd_video(a)
    if a.cmd == "overlay":
        return cmd_overlay(a)
    if a.cmd == "exact":
        return cmd_exact(a)
    if a.cmd == "stock":
        bad = 0
        for i in a.id or traced_ids():
            diff, n, tg, tb = stock_check(i)
            bad += bool(diff)
            print(f"{i}: {n - len(diff)} of {n} tiles as the game's at the launch; game {tg}, bxp {tb}"
                  + "".join(f"\n   {t} #{b}: game {g}, bxp {m}" for t, b, g, m in diff[:8]))
        sys.exit(1 if bad else 0)
    if a.cmd == "plain":
        for i in a.id:
            r = exact_workers(i, plain=True)
            print(f"{i}: bounces {r['bounces']} of {r['game']}; " + ", ".join(f"{k} {x}/{g}" for k, (x, g) in r["res"].items())
                  + f" (replay/game); paying Gold Mine hits {r['hits']}; offline {r['town']['offline']} of {r['town']['secs']} s")
        return
    if a.cmd == "selftest":
        sys.exit(0 if selftest() else 1)
    if a.cmd == "record":
        reps = [compare(load(i), seeds=a.seeds) for i in fixture_ids()]
        compact({"about": "events, tiles and builds that match the game (tools/trace_check.py record); selftest "
                          "fails when one of them stops matching", "engine": "rust", "matched": matched_set(reps)},
                REGRESSION)
        print(f"wrote {REGRESSION}: {len(matched_set(reps))} matched")
        return
    if a.latest:
        cmd_latest(a)
        return
    reps = []
    for i in a.id or fixture_ids():
        rep = compare(load(i), seeds=a.seeds, verbose=a.verbose)
        reps.append(rep)
        if not a.md:
            print_report(rep, verbose=a.verbose)
    print()
    print(table(reps, md=a.md))
    if a.json:
        json.dump(reps, open(a.json, "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
