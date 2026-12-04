"""How long each step of a job really takes on this PC, at the chosen frame time: the countdown's seconds (5 Dec).

helper/steps.py's seconds are medians of 51 runs on 2-3 December at the PC's own frame time, with the game open. A Fast
harvest (1/25 s a frame) through the .exe with the game closed took 25 s end to end (cycle c76, 5 Dec 00:52) while those
seconds summed to 68: "Starting the game" 16 s (7.3 measured), "Lining up the view" 14 (2.4), "Reading what came in" 6
(0.7), and steps the job passes over (load, aim, launch: 8 s) were still counted. So every job that ends well keeps the
real seconds of each step it ran, and 0 for each step of its plan it passed over after its first one, per mode ("fast": the
Fast harvest, "normal": any other), the last KEEP of each; a step's countdown seconds are the median of those, else
FAST_DEFAULTS (c76's own measurements) in the fast mode, else steps.STEPS.

The harvest's flight is kept apart: after the launch the countdown is the game's harvest clock (read from memory) over the
game seconds per real second the flight really ran at (`flight`: the clock at its read, and the real seconds from that
read to the summary), the median of the last KEEP; before the launch the median real seconds of the whole step.
"""
import json
import os
import statistics
import time

from . import steps
from .config import HOME_DIR

STORE = os.path.join(HOME_DIR, "step-times.json")
KEEP = 7
MODES = ("fast", "normal")
# c76 (5 Dec 00:52, the .exe, Fast harvest, the game closed): job timings, seconds per step as the job names them
FAST_DEFAULTS = {"start": 9.0, "load": 0.5, "view": 2.5, "aim": 0.5, "launch": 3.0, "harvest": 9.0, "read": 1.0}


def mode_of(fast, fixed):
    """The mode a job's times belong to: the Fast harvest (at a fixed frame time) or not."""
    return "fast" if fast and fixed else "normal"


def load(path=None):
    try:
        with open(path or STORE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d, path=None):
    path = path or STORE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + f".{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, path)


def record(mode, secs, flight=None, path=None, now=None):
    """Keep one job's real seconds per step ({step: secs}) and its flight ({"game_s", "real_s"}) under mode."""
    if mode not in MODES:
        return None
    d = load(path)
    m = d.setdefault(mode, {})
    st = m.setdefault("steps", {})
    for k, v in secs.items():
        if k in steps.STEPS and isinstance(v, (int, float)) and v >= 0:
            st[k] = (st.get(k) or [])[-(KEEP - 1):] + [round(float(v), 2)]
    if flight and flight.get("real_s", 0) > 0.5 and flight.get("game_s", 0) > 0:
        m["flight"] = (m.get("flight") or [])[-(KEEP - 1):] + [
            {"game_s": round(flight["game_s"], 2), "real_s": round(flight["real_s"], 2)}]
    m["at"] = int(now if now is not None else time.time())
    _save(d, path)
    return d


def step_secs(mode, store=None):
    """{step: seconds} for the countdown in mode: measured medians, else the mode's defaults, else steps.STEPS."""
    d = store if store is not None else load()
    got = ((d.get(mode) or {}).get("steps") or {}) if mode in MODES else {}
    out = {}
    for k, (_, usual) in steps.STEPS.items():
        v = [x for x in got.get(k) or [] if isinstance(x, (int, float))]
        if v:
            out[k] = round(statistics.median(v), 1)
        elif mode == "fast" and k in FAST_DEFAULTS:
            out[k] = FAST_DEFAULTS[k]
        else:
            out[k] = usual
    return out


def flight_ratio(mode, store=None):
    """Game seconds of the harvest clock (plus the tail after it) per real second, measured in mode: median, or None."""
    d = store if store is not None else load()
    fl = ((d.get(mode) or {}).get("flight") or []) if mode in MODES else []
    r = [f["game_s"] / f["real_s"] for f in fl if isinstance(f, dict) and f.get("real_s", 0) > 0 and f.get("game_s", 0) > 0]
    return round(statistics.median(r), 4) if r else None
