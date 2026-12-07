"""Harvest recordings: keep 1 s before the launch to 1 s after the harvest ends (asked 2026-12-03 00:42).

The agent records the game monitor with ffmpeg (helper/agent/BxpAgent.cs, a keyframe every 0.5 s) and dates it: gdigrab
stamps every frame with the game PC's wall clock, and ffmpeg prints the first frame's time ("start:"). The job knows,
on the same clock, when it clicked to launch and when the summary's Cool button showed (the agent's own looks, 5 a
second). So the cut is exact arithmetic, and a stream copy (no re-encode) cuts at the keyframe at or before the start.
Without those times (a recording made another way), ffmpeg freezedetect finds them as done by hand for harvest 12: the
first freeze_end is the launch, the next freeze_start the end.
"""
import glob
import os
import re
import shutil
import subprocess
import sys

PAD = 1.0  # seconds kept before the launch and after the end
KEEP = 20  # harvests whose videos the helper keeps in its recordings folder (the oldest go first)
# the helper's own ffmpeg (packaging/ffmpeg/build.sh: gdigrab, h264_mf, mp4) encodes with Windows' Media Foundation
# H.264 encoder: the GPU's when it has one (hw_encoding), else Windows' own software one (MF_SOFTWARE)
MF_HARDWARE = "-c:v h264_mf -hw_encoding 1 -rate_control quality -quality 60 -g 15 -pix_fmt nv12"
MF_SOFTWARE = "-c:v h264_mf -rate_control quality -quality 60 -g 15 -pix_fmt nv12"


def own_ffmpeg():
    """The ffmpeg.exe the helper .exe carries (bin/ffmpeg.exe beside bxp.exe), or None (a run from source)."""
    from .config import FROZEN, ROOT
    p = os.path.join(ROOT, "bin", "ffmpeg.exe")
    return p if FROZEN and os.path.isfile(p) else None


def ffmpeg_here():
    """The ffmpeg this PC trims with: the helper's own, else one on PATH."""
    return own_ffmpeg() or shutil.which("ffmpeg") or "ffmpeg"


def rec_base():
    """Where recordings/ is (and what a job's result path counts from): beside the .exe, else the checkout."""
    from .config import FROZEN, HOME_DIR, ROOT
    return HOME_DIR if FROZEN else ROOT


def rec_dir():
    return os.path.join(rec_base(), "recordings")


def prune(folder=None, keep=KEEP):
    """Keep the videos of the newest `keep` harvests in the folder (NAME.mp4 and NAME-trimmed.mp4 count as one). Only
    the helper's own (harvest-*.mp4): any other video someone put there stays."""
    folder = folder or rec_dir()
    groups = {}
    for p in glob.glob(os.path.join(folder, "harvest-*.mp4")):
        name = os.path.basename(p)[:-4]
        if name.endswith("-trimmed"):
            name = name[:-len("-trimmed")]
        groups.setdefault(name, []).append(p)
    newest = sorted(groups, key=lambda n: max(os.path.getmtime(p) for p in groups[n]), reverse=True)
    gone = []
    for n in newest[keep:]:
        for p in groups[n]:
            try:
                os.remove(p)
                gone.append(p)
            except OSError:
                pass
    return gone


def window_from_times(start_unix_ms, launch_unix_ms, end_unix_ms, pad=PAD):
    """(cut start, cut end) in seconds into the video, or None when a time is missing or out of order."""
    if None in (start_unix_ms, launch_unix_ms, end_unix_ms):
        return None
    a = (launch_unix_ms - start_unix_ms) / 1000.0 - pad
    b = (end_unix_ms - start_unix_ms) / 1000.0 + pad
    if b <= a or b <= 0:
        return None
    return max(0.0, a), b


def window_from_freeze(src, ffmpeg=None, pad=PAD):
    """(cut start, cut end) from ffmpeg freezedetect (n=0.003, d=1.5 on a 640-wide copy), or None."""
    r = subprocess.run([ffmpeg or ffmpeg_here(), "-hide_banner", "-i", src, "-vf", "scale=640:-2,freezedetect=n=0.003:d=1.5", "-map",
                        "0:v", "-f", "null", "-"], capture_output=True, text=True, timeout=600)
    ends = [float(v) for v in re.findall(r"freeze_end: ([0-9.]+)", r.stderr)]
    starts = [float(v) for v in re.findall(r"freeze_start: ([0-9.]+)", r.stderr)]
    if not ends:
        return None
    launch = ends[0]
    end = next((s for s in starts if s > launch), None)
    if end is None:
        return None
    return max(0.0, launch - pad), end + pad


SMALL_W = 1280  # the trimmed copy's width at most (7 Dec: 25 MB instead of 515 MB for a 95 s harvest)
SMALL_X264 = "-c:v libx264 -preset veryfast -crf 28 -pix_fmt yuv420p"
SMALL_MF = "-c:v h264_mf -rate_control quality -quality 50 -pix_fmt nv12"   # the helper's own ffmpeg has no libx264


def trim(src, dst, a, b, ffmpeg=None):
    """Cut [a, b] seconds of src into dst, scaled to at most SMALL_W wide (the full recording stays as it was).
    Falls back to a cut without re-encoding (from the keyframe at or before a) when the encoder will not run."""
    flags = {"creationflags": 0x08000000} if sys.platform == "win32" else {}   # CREATE_NO_WINDOW: no console flashes up
    ff = ffmpeg or ffmpeg_here()
    venc = SMALL_MF if (own_ffmpeg() and ff == own_ffmpeg()) else SMALL_X264
    head = [ff, "-y", "-loglevel", "error", "-ss", f"{a:.3f}", "-i", src, "-t", f"{b - a:.3f}"]
    tail = ["-avoid_negative_ts", "make_zero", "-movflags", "+faststart", dst]
    try:
        subprocess.run(head + ["-an", "-vf", f"scale='min({SMALL_W},iw)':-2"] + venc.split() + tail, check=True,
                       capture_output=True, timeout=600, **flags)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        subprocess.run(head + ["-c", "copy"] + tail, check=True, capture_output=True, timeout=300, **flags)
    return dst


def to_downloads(path):
    """~/bin/to-downloads, the game PC's Downloads only (7 Dec: harvest videos on the game PC only); returns its
    output, or None when the script is not here."""
    exe = shutil.which("to-downloads") or os.path.expanduser("~/bin/to-downloads")
    if not os.path.exists(exe):
        return None
    r = subprocess.run([exe, "--gamepc-only", path], capture_output=True, text=True, timeout=600)
    return (r.stdout + r.stderr).strip()


def duration(path, ffprobe="ffprobe"):
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None
