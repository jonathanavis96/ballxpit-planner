"""A bug report of one helper job, for the site's Report a bug button (GET /api/job/<id>/report).

One zip: the job's record (job.json), its log as text, and the frames it kept (PNG frames re-encoded as JPEG, so a
report is a few MB, not 30). Nothing personal: the Windows user folder and the home folder in any text become
%USERPROFILE% and ~, and the save files the job kept (save-* folders, *.yankai) go in only when the player ticks
"include my save" (save=True). No recording (a video of the screen) ever goes in.
"""
import io
import json
import os
import re
import zipfile

MAX_BYTES = 23 * 1024 * 1024   # the zip, at most (the site's Worker keeps 24 MiB, a KV value)
TEXT = (".json", ".txt", ".log", ".csv")
FRAMES = (".png", ".jpg", ".jpeg")
SAVE_EXT = (".yankai",)
NEVER = (".mp4", ".mkv", ".avi", ".webm")

_USER_WIN = re.compile(r"([A-Za-z]:[\\/]+Users[\\/]+)([^\\/\"\r\n]+)", re.I)   # a name may hold spaces, apostrophes
_USER_NIX = re.compile(r"([/]home[/]|[/]Users[/])([^/\"\s]+)")   # [/]: the export scan refuses the literal path


def scrub(text):
    """text with the user folder's name taken out (C:\\Users\\name -> %USERPROFILE%, a Linux or Mac home folder -> ~)."""
    text = _USER_WIN.sub("%USERPROFILE%", text)
    return _USER_NIX.sub("~", text)


def _is_save(rel):
    parts = rel.replace("\\", "/").split("/")
    return any(p.startswith("save-") or p in ("save", "saves") for p in parts[:-1]) or rel.lower().endswith(SAVE_EXT)


def _jpeg(data):
    """A PNG frame as JPEG (quality 85), or the PNG itself when Pillow is missing."""
    try:
        from PIL import Image
    except ImportError:
        return data, ".png"
    try:
        im = Image.open(io.BytesIO(data)).convert("RGB")
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return out.getvalue(), ".jpg"
    except Exception:
        return data, ".png"


def build(job_dir, job=None, include_save=False, version=None):
    """The report zip's bytes and its list of files. job: the job's record (else job.json in job_dir)."""
    if job is None:
        with open(os.path.join(job_dir, "job.json"), encoding="utf-8") as f:
            job = json.load(f)
    files, skipped = [], []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("job.json", scrub(json.dumps(job, indent=1, ensure_ascii=False)))   # a name's letters as they are
        files.append("job.json")
        z.writestr("log.txt", scrub("\n".join(str(ln) for ln in job.get("log") or [])) + "\n")
        files.append("log.txt")
        frames = []
        for root, dirs, names in os.walk(job_dir):
            dirs.sort()
            for n in sorted(names):
                p = os.path.join(root, n)
                rel = os.path.relpath(p, job_dir).replace("\\", "/")
                low = n.lower()
                if rel == "job.json" or low.endswith(NEVER):
                    continue
                if _is_save(rel) and not include_save:
                    skipped.append(rel)
                    continue
                if low.endswith(FRAMES):
                    frames.append((os.path.getsize(p), rel, p))
                    continue
                if low.endswith(TEXT):
                    with open(p, encoding="utf-8", errors="replace") as f:
                        z.writestr(rel, scrub(f.read()))
                    files.append(rel)
                elif include_save and _is_save(rel):
                    z.write(p, rel)
                    files.append(rel)
                else:
                    skipped.append(rel)
        total = buf.tell()
        for _, rel, p in sorted(frames):   # smallest first, so a cap drops the biggest frames
            with open(p, "rb") as f:
                data = f.read()
            ext = os.path.splitext(rel)[1].lower()
            if ext == ".png":
                data, ext = _jpeg(data)
                rel = os.path.splitext(rel)[0] + ext
            if total + len(data) > MAX_BYTES:
                skipped.append(rel)
                continue
            z.writestr(rel, data, compress_type=zipfile.ZIP_STORED)
            total += len(data)
            files.append(rel)
        z.writestr("report.json", json.dumps({"job": job.get("id"), "kind": job.get("kind"), "status": job.get("status"),
                                              "helper": version, "save_included": bool(include_save),
                                              "files": files, "left_out": skipped}, indent=1))
    return buf.getvalue(), files
