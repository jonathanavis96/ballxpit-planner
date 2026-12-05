"""How much of a recorded harvest the simulator replays bounce for bounce (the website's "Record this harvest").

A harvest recorded with its memory trace (helper/memtrace.py, read only) leaves in the job's folder the save the launch
started from, the save after it and memtrace.csv. This turns them into a reference harvest in the job's own folder
(replay/<job id>/, tools/trace_check.py collect's format) and runs `trace_check.py exact` on it: per worker, how many of
the game's bounces the f32 replay in the Rust engine (bxp trace, the engine the helper carries) reproduces bit for bit,
in order. The result's `exact` of `game` bounces is the share the page shows ("replays 97 % bounce for bounce"), and
`gold` the replay's gold on the game's own Gold Mine rolls (read from the generator when the trace has its R lines,
notes/gold-exact.md) next to the game's.

The Python around bxp only builds the request (the town, the crew, the stock at launch); every bounce is the Rust
engine's. Never raises into the job: check() returns {"error": ...} instead.
"""
import argparse
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from .config import ROOT


def _tools():
    d = os.path.join(ROOT, "tools")
    if d not in sys.path:
        sys.path.insert(0, d)
    import trace_check
    return trace_check


class _TempHere:
    """trace_check's `tempfile`, its folders made in the job's own folder (nothing written outside the helper's)."""
    def __init__(self, folder):
        self.folder = folder

    def __getattr__(self, name):
        return getattr(tempfile, name)

    def TemporaryDirectory(self, *a, **k):
        k.setdefault("dir", self.folder)
        return tempfile.TemporaryDirectory(*a, **k)


class _NoWindow:
    """trace_check's `subprocess`, with bxp started without a console window (the .exe has none of its own: every
    console program it starts would flash one up over the game), told where this helper's game data is, and with what
    it writes to stderr kept: a failure then says why (`bxp failed (101): ...` instead of a bare exit status).

    BXP_REPO goes in the child's own environment, never in this process's: a helper that set it in os.environ passed
    it on to the helper it updated itself to (helper/update.py spawn_exe), whose bxp then looked for gamedata.json in
    the old helper's unpacked folder, deleted when that one closed (v0.2.52, job 20261205-235215: exit 101)."""
    def __getattr__(self, name):
        return getattr(subprocess, name)

    @staticmethod
    def run(*a, **k):
        if os.name == "nt":
            k.setdefault("creationflags", 0x08000000)   # CREATE_NO_WINDOW
        k["env"] = dict(k.get("env") or os.environ, BXP_REPO=ROOT)
        k.setdefault("stdin", subprocess.DEVNULL)
        if not k.get("capture_output") and "stderr" not in k:
            k["stderr"] = subprocess.PIPE
        return subprocess.run(*a, **k)


def _decode_raw(raw, folder=None):
    """trace_check.decode_raw in this process (tools/decode_save.py's main, then the launch fields): the .exe would
    otherwise start itself again for every save."""
    import decode_save
    import odin
    with tempfile.TemporaryDirectory(dir=folder) as td:
        out = os.path.join(td, "save.json")
        argv = sys.argv
        sys.argv = ["decode_save.py", raw, "--out", out]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                decode_save.main()
        finally:
            sys.argv = argv
        with open(out) as f:
            s = json.load(f)
    r = odin.load(raw)
    s["source"] = "meta1.yankai"
    s["last_harvest"] = {"x": float(r["LastHarvestX"]), "aim": [float(v) for v in r["LastHarvestAim"]["$items"]]}
    s["saved"] = {"seconds_since_2040": r.get("SecondsSince2040"), "world_time": r.get("WorldTime"),
                  "last_harvest_world_time": r.get("LastHarvestWorldTime")}
    return s


@contextlib.contextmanager
def _patched(tc, **attrs):
    old = {k: getattr(tc, k) for k in attrs}
    for k, v in attrs.items():
        setattr(tc, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(tc, k, v)


def bxp_path():
    """The Rust engine the check runs: the helper's own (helper/engine.py), else this checkout's release build."""
    from . import engine
    return os.environ.get("TRACE_BXP") or engine.path()


def collect(job_dir, job_id, result, offline=None):
    """Write replay/<job id>/ in the job's folder from its saves and memory trace; returns that fixture's id and base."""
    tc = _tools()
    base = os.path.join(job_dir, "replay")
    os.makedirs(base, exist_ok=True)
    job_json = os.path.join(base, "job.json")   # collect reads the aim the job read before the click from it
    with open(job_json, "w") as f:
        json.dump({"result": result}, f)
    with _patched(tc, FIX=base, decode_raw=lambda raw: _decode_raw(raw, base)), contextlib.redirect_stdout(io.StringIO()):
            tc.cmd_collect(argparse.Namespace(
                id=job_id, before=os.path.join(job_dir, "save-before.yankai"),
                after=os.path.join(job_dir, "save-after.yankai"), reuse_before=None, job=job_json, launch=None,
                launch_source=None, name=f"helper job {job_id}", time=time.strftime("%Y-%m-%d %H:%M"), offline=offline,
                actual=None, recording=None, camera=None, note="the website's Record this harvest"))
    shutil.copyfile(os.path.join(job_dir, "memtrace.csv"), os.path.join(base, job_id, "memtrace.csv"))
    return job_id, base


def exact(fix_id, base, bxp=None):
    """trace_check exact on one reference harvest in base: {"w<k>": {"game", "exact", ...}}."""
    tc = _tools()
    load = tc.load   # its folder is a default argument (bound to data/fixtures/harvests when it was defined)
    with _patched(tc, FIX=base, RUST_BIN=bxp or bxp_path(), load=lambda hid, base=base: load(hid, base),
                  subprocess=_NoWindow(), tempfile=_TempHere(base)), contextlib.redirect_stdout(io.StringIO()):
        return tc.exact_workers(fix_id)


def gold(fix_id, base, bxp=None):
    """trace_check replay_gold on one reference harvest in base: the replay's gold with the game's own frames and Gold
    Mine rolls (read from the generator when the trace has its R lines), next to the game's; None without workers."""
    tc = _tools()
    load = tc.load
    with _patched(tc, FIX=base, RUST_BIN=bxp or bxp_path(), load=lambda hid, base=base: load(hid, base),
                  subprocess=_NoWindow(), tempfile=_TempHere(base)), contextlib.redirect_stdout(io.StringIO()):
        return tc.replay_gold(tc.load(fix_id))


def summary(workers):
    """{"exact", "game", "pct", "workers"} from exact()'s per-worker counts."""
    n = sum(w["exact"] for w in workers.values())
    g = sum(w["game"] for w in workers.values())
    return {"exact": n, "game": g, "pct": round(100.0 * n / g, 1) if g else None,
            "workers": {k: {"exact": w["exact"], "game": w["game"]} for k, w in workers.items()}}


_LOCK = threading.Lock()   # trace_check's module globals are swapped for the run: one check at a time


def check(job_dir, job_id, result, bxp=None):
    """The whole check for a finished harvest job's folder. Never raises."""
    with _LOCK:
        return _check(job_dir, job_id, result, bxp)


def _why(e):
    """An exception as the job's result says it; for bxp, its exit status and the last of what it wrote to stderr (a
    Rust panic's message), not the whole command line."""
    if isinstance(e, subprocess.CalledProcessError) and e.cmd and "bxp" in os.path.basename(str(e.cmd[0])).lower():
        err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        err = " ".join(err.split())[-400:]
        return f"bxp {e.cmd[1] if len(e.cmd) > 1 else ''} failed ({e.returncode}): {err or 'no message'}"
    return f"{type(e).__name__}: {e}"


def _check(job_dir, job_id, result, bxp):
    t0 = time.monotonic()
    need = [f for f in ("save-before.yankai", "save-after.yankai", "memtrace.csv")
            if not os.path.isfile(os.path.join(job_dir, f))]
    if need:
        return {"error": "not kept with the job: " + ", ".join(need)}
    try:
        offline = ((result or {}).get("forecast") or {}).get("offline_secs")
        fid, base = collect(job_dir, job_id, result, offline)
        out = summary(exact(fid, base, bxp))
        if not out["game"]:
            return {"error": "the memory trace holds no bounce of the game's to compare"}
        try:   # the gold is extra: a failure here leaves the bounce check standing
            g = gold(fid, base, bxp)
            if g:
                out["gold"] = g
        except Exception as e:
            out["gold_error"] = _why(e)
    except SystemExit as e:   # trace_check stops with sys.exit on a missing engine or an older bxp
        return {"error": str(e.code if e.code is not None else e)}
    except Exception as e:
        return {"error": _why(e)}
    out["secs"] = round(time.monotonic() - t0, 1)
    return out


def main(argv=None):
    """python3 -m helper.replaycheck JOB_DIR: the check of one job folder (its job.json's result), printed as JSON."""
    p = argparse.ArgumentParser(description="the replay check of one harvest job folder")
    p.add_argument("job_dir")
    p.add_argument("--bxp")
    a = p.parse_args(argv)
    jp = os.path.join(a.job_dir, "job.json")
    result = (json.load(open(jp)).get("result") or {}) if os.path.isfile(jp) else {}
    print(json.dumps(check(a.job_dir, os.path.basename(os.path.normpath(a.job_dir)), result, a.bxp), indent=1))


if __name__ == "__main__":
    main()
