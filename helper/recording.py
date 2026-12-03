"""Harvest recordings: keep 1 s before the launch to 1 s after the harvest ends (asked 2026-12-03 00:42).

The agent records the game monitor with ffmpeg (helper/agent/BxpAgent.cs, a keyframe every 0.5 s) and dates it: gdigrab
stamps every frame with the game PC's wall clock, and ffmpeg prints the first frame's time ("start:"). The job knows,
on the same clock, when it clicked to launch and when the summary's Cool button showed (the agent's own looks, 5 a
second). So the cut is exact arithmetic, and a stream copy (no re-encode) cuts at the keyframe at or before the start.
Without those times (a recording made another way), ffmpeg freezedetect finds them as done by hand for harvest 12: the
first freeze_end is the launch, the next freeze_start the end.
"""
import os
import re
import shutil
import subprocess

PAD = 1.0  # seconds kept before the launch and after the end


def window_from_times(start_unix_ms, launch_unix_ms, end_unix_ms, pad=PAD):
    """(cut start, cut end) in seconds into the video, or None when a time is missing or out of order."""
    if None in (start_unix_ms, launch_unix_ms, end_unix_ms):
        return None
    a = (launch_unix_ms - start_unix_ms) / 1000.0 - pad
    b = (end_unix_ms - start_unix_ms) / 1000.0 + pad
    if b <= a or b <= 0:
        return None
    return max(0.0, a), b


def window_from_freeze(src, ffmpeg="ffmpeg", pad=PAD):
    """(cut start, cut end) from ffmpeg freezedetect (n=0.003, d=1.5 on a 640-wide copy), or None."""
    r = subprocess.run([ffmpeg, "-hide_banner", "-i", src, "-vf", "scale=640:-2,freezedetect=n=0.003:d=1.5", "-map",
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


def trim(src, dst, a, b, ffmpeg="ffmpeg"):
    """Cut [a, b] seconds of src into dst without re-encoding (it starts at the keyframe at or before a)."""
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-ss", f"{a:.3f}", "-i", src, "-t", f"{b - a:.3f}", "-c",
                    "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", dst], check=True,
                   capture_output=True, timeout=300)
    return dst


def to_downloads(path):
    """~/bin/to-downloads (both PCs' Downloads); returns its output, or None when the script is not here."""
    exe = shutil.which("to-downloads") or os.path.expanduser("~/bin/to-downloads")
    if not os.path.exists(exe):
        return None
    r = subprocess.run([exe, path], capture_output=True, text=True, timeout=600)
    return (r.stdout + r.stderr).strip()


def duration(path, ffprobe="ffprobe"):
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None
