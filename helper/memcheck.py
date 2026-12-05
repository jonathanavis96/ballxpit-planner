"""The game's own state and town, read from its memory before every click and key of a harvest (notes/aim-write.md
"Memory check"; 4 Dec). The job arms it on the agent (op mem_expect) with the BaseMgr.CurState values a click
may come in and the town of the save the game loaded (each building's Id and tile); the agent then reads both just
before each click, tap, wheel turn or key (and the aim write's key) and stops the job when they are not so. Read-only.
In a game build the helper does not know (or with no agent) it is not armed and the job says so: the screen checks
decide, as before."""
import struct

from . import memtrace

NORMAL, AIM, SUMMARY = 0, 4, 12     # BaseState: kNormal (the town), kAimWorkers (harvest mode), kHarvestSummary
BASE_RETURN = 15                    # kBaseReturn: the While You Were Gone window (BaseReturnUI) the game opens over the
                                    # town after a load with time away; it stays until its Cool button, a click beside
                                    # it or Escape (each calls BaseMgr.SetState(kNormal)). 5 Dec 22:15: the check
                                    # stopped the job on it ("CurState is 15") before close_notices could press Cool
TOWN = (NORMAL, SUMMARY)            # the Harvest button and the summary: the town and its summary; While You Were
                                    # Gone open there is refused (close_notices closes it first, under START)
START = (NORMAL, AIM, SUMMARY, BASE_RETURN)   # until harvest mode is open: the town, harvest mode already open (or
                                              # just opening under a notice), or While You Were Gone (its Cool button)
HARVEST = (AIM,)                    # harvest mode: the wheel, the hovers' keys, the launch


class MemCheckStop(Exception):
    """A click or key the agent did not send: the game's state or town is not what the job expects."""


def town_of(root):
    """[[Id, X bits, Y bits]] of every building in a parsed save (the floats BuildingInst.X / Y hold)."""
    import os
    import sys
    from .config import ROOT
    tools = os.path.join(ROOT, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import save_layout as sl
    bits = lambda v: struct.unpack("<i", struct.pack("<f", float(v)))[0]  # noqa: E731
    return [[int(b["Id"]), bits(b["X"]), bits(b["Y"])] for b in sl.buildings(root)]


def arm(h, states, town=None):
    """Arm the check on the agent: (True, None, now) armed (now: a mismatch already, or None); (False, why, None) not."""
    if not getattr(h, "agent", False):
        return False, "no job agent", None
    try:
        r, _ = h.call("mem_expect", layout=memtrace.layout(), states=[int(s) for s in states], town=town, timeout=30)
    except Exception as e:   # an agent without the op
        return False, str(e), None
    if not r.get("armed"):
        return False, r.get("why") or "not armed", None
    return True, None, r.get("now")


def clear(h):
    """Disarm; None, or why it could not be (a closed connection: the agent and its check end with it)."""
    try:
        if getattr(h, "agent", False):
            h.call("mem_expect", layout=memtrace.layout(), states=None, timeout=10)
    except Exception as e:
        return str(e)
    return None
