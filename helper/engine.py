"""The Rust engine (`bxp`, engine-rs) the helper runs everything through that simulates a town: the aim preview (the red
launch check and the bent-preview reading) and the harvest's forecast. There is no Python fallback: without a bxp that
can do it, a harvest is refused before the game is touched (harvest.validate), with the reason.

From source the binary is engine-rs/target/release/bxp (tools/build_engine.sh); ballxpit-helper.exe carries it as
bin/bxp.exe (packaging/helper.spec, built by the release workflow) with the game data it reads.
"""
import json
import os
import queue
import subprocess
import threading

from .config import FROZEN, ROOT

EXE = ".exe" if os.name == "nt" else ""
GAMEDATA = os.path.join(ROOT, "web", "app", "src", "data", "gamedata.json")
TIMEOUT = 60  # s to build a town, and for one answer (they take milliseconds; a busy PC takes longer)
_caps = {}    # (path, mtime, size) -> caps or the problem, so a status or a job asks bxp once per build


class EngineError(Exception):
    pass


def path():
    return os.path.join(ROOT, "bin", "bxp" + EXE) if FROZEN else os.path.join(ROOT, "engine-rs", "target", "release",
                                                                              "bxp" + EXE)


def env():
    """bxp finds its game data under BXP_REPO (else by walking up from the working folder)."""
    return dict(os.environ, BXP_REPO=ROOT)


def caps():
    """`bxp caps` of this helper's engine. EngineError when it is missing, does not run or is too old."""
    p = path()
    fix = ("this helper was built without it: download the helper again from the website" if FROZEN
           else "build it with tools/build_engine.sh --native")
    try:
        st = os.stat(p)
    except OSError:
        raise EngineError(f"the Rust engine ({os.path.basename(p)}) is missing: {fix}")
    if not os.path.exists(GAMEDATA):
        raise EngineError(f"the Rust engine's game data (gamedata.json) is missing: {fix}")
    key = (p, st.st_mtime_ns, st.st_size)
    if key not in _caps:
        try:
            r = subprocess.run([p, "caps"], capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT, env=env(),
                               cwd=ROOT, check=True)
            got = json.loads(r.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            raise EngineError(f"the Rust engine does not run ({type(e).__name__}: {e}); {fix}")
        if not got.get("preview"):
            raise EngineError(f"the Rust engine is an older build without the aim preview; {fix}")
        _caps[key] = got
    return _caps[key]


def problem():
    """Why this helper's engine cannot be used, or None."""
    try:
        caps()
        return None
    except EngineError as e:
        return str(e)


def run(args, timeout):
    """bxp ARGS to its end; EngineError with what it said when it fails."""
    caps()
    try:
        return subprocess.run([path()] + list(args), capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                              env=env(), cwd=ROOT, check=True)
    except subprocess.CalledProcessError as e:
        raise EngineError(f"bxp {args[0]} failed ({e.returncode}): {(e.stderr or b'').decode(errors='replace').strip()[-300:]}")
    except (OSError, subprocess.SubprocessError) as e:
        raise EngineError(f"bxp {args[0]}: {type(e).__name__}: {e}")


def pick(rows, by_total=False):
    """The final pick between several searches' bests, the engine's one rule (`bxp pick`, engine-rs keep::pick_json; the page
    and layout.py take the same): rows [{"rank": [u, o, v] | None, "total", "nextMean", "red"}] -> {"order": [indices best
    first], "pick": index or None, "tied": [...]}. EngineError when bxp cannot."""
    if not caps().get("pick"):
        raise EngineError("the Rust engine is an older build without the final pick (bxp pick)")
    req = json.dumps({"rows": rows, "byTotal": bool(by_total)}, default=float).encode()
    try:
        r = subprocess.run([path(), "pick"], input=req, capture_output=True, timeout=TIMEOUT, env=env(), cwd=ROOT, check=True)
        return json.loads(r.stdout)
    except subprocess.CalledProcessError as e:
        raise EngineError(f"bxp pick failed ({e.returncode}): {(e.stderr or b'').decode(errors='replace').strip()[-300:]}")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise EngineError(f"bxp pick: {type(e).__name__}: {e}")


class Preview:
    """The game's aim preview in one saved town (`bxp preview`): preview(x_world, angle_deg) -> {"pts", "shapes",
    "normals", "red"[, "open_end"]}, what harvest_aim.read_bent predicts with. `cells`: the cells with a hover card.
    Holds a bxp process until close()."""

    def __init__(self, save_path):
        caps()
        self.lock = threading.Lock()
        self.dead = False
        self.lines = queue.Queue()
        try:
            self.proc = subprocess.Popen([path(), "preview", "--save", os.path.abspath(save_path)], env=env(), cwd=ROOT,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as e:
            raise EngineError(f"bxp preview: {e}")
        threading.Thread(target=self._read, name="bxp-preview", daemon=True).start()
        try:
            first = self._answer()
            self.cells = {tuple(c) for c in first["cells"]}
            self.names = first["names"]
        except BaseException:
            self.close()
            raise

    def _read(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _answer(self):
        try:
            line = self.lines.get(timeout=TIMEOUT)
        except queue.Empty:
            self.proc.kill()  # its late answer must never be taken for the next launch's
            self.dead = True
            raise EngineError(f"bxp preview gave no answer within {TIMEOUT} s")
        if line is None:
            self.lines.put(None)  # for the next call too
            self.proc.wait(5)     # its stdout closed: it has ended
            raise EngineError("bxp preview stopped: " + self.proc.stderr.read().decode(errors="replace").strip()[-300:])
        try:
            d = json.loads(line)
        except ValueError:
            raise EngineError(f"bxp preview said {line[:100]!r}")
        if "error" in d:
            raise EngineError(f"bxp preview: {d['error']}")
        return d

    def __call__(self, x_world, angle_deg):
        with self.lock:
            if self.dead:
                raise EngineError("bxp preview was stopped: it did not answer in time")
            try:
                self.proc.stdin.write(f"{float(x_world)!r} {float(angle_deg)!r}\n".encode())
                self.proc.stdin.flush()
            except (OSError, ValueError):
                pass  # it ended: _answer says why
            return self._answer()

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(5)
        for f in (self.proc.stdout, self.proc.stderr):
            try:
                f.close()
            except (OSError, ValueError):
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def check(save=None):
    """For harvest-check: {"engine": what bxp says about itself} and, with a save, one preview and one forecast in its
    town. EngineError when anything fails."""
    c = caps()
    rep = {"bxp": os.path.basename(path()), "rules": len(c.get("rules") or []), "protocol": c.get("protocol")}
    if save:
        with Preview(save) as p:
            q = p(17.0, 90.0)
            rep["preview"] = {"points": len(q["pts"]), "red": q["red"], "cells": len(p.cells)}
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            from .harvest import decode_to_json
            decode_to_json(save, os.path.join(td, "save.json"))
            fc = forecast({"save": os.path.join(td, "save.json"), "launch": [17.0, [0.0, 1.0]], "order": None,
                           "secs": 10.0, "runs": 4, "seed": 1}, td)
            rep["forecast"] = {k: v["total"]["median"] for k, v in fc["keys"].items()}
    return rep


def forecast(req, folder, timeout=300, name="forecast"):
    """`bxp forecast` on a request; the request and the result are kept in `folder` (forecast-request.json,
    forecast.json; or another name)."""
    rq, out = os.path.join(folder, f"{name}-request.json"), os.path.join(folder, f"{name}.json")
    with open(rq, "w", encoding="utf-8") as f:
        json.dump(req, f)
    run(["forecast", "--request", rq, "--out", out], timeout=timeout)
    with open(out, encoding="utf-8") as f:
        return json.load(f)
