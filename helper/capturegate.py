"""The helper's panel (helper/overlay.py) is off the screen whenever the helper takes a picture of the game.

The panel asks Windows to leave it out of screen captures (SetWindowDisplayAffinity WDA_EXCLUDEFROMCAPTURE), but on
the game PC the job agent's capture (helper/agent/BxpAgent.cs Grab: Graphics.CopyFromScreen) still showed it, as a black
box over the top centre of the game (job 20261204-154913-harvest-953129, frame pause0: x 885-1672, y 28-203 of
2560x1440, exactly the panel at 1.33 scale). That box hid the pause menu's title, so the pause-menu step did not know
the screen. Whatever Windows does with the flag, a capture taken here never sees the panel:

- every agent call that captures the screen (CAPTURE_OPS, or "steps" with a "shot") runs inside hold();
- hold() raises the count, and when the panel is on the screen waits (up to HIDE_WAIT) until the overlay's thread has
  taken it off, plus SETTLE for the screen to show that;
- the overlay's thread (Overlay.step) shows the panel only while nothing is held and LINGER seconds have passed since
  the last capture ended, so a run of looks a few tenths of a second apart is one gap, not a flicker; it shows it under
  the gate's lock, so a capture that has just begun cannot meet a panel coming back.

A call that looks for a while (menu_continue, screens_wait, wait_cool, a list of steps with a shot in it) keeps the
panel off for all of it: the agent captures throughout, and only the job's own pictures decide what is pressed.

Since agent version 3 the gate is the last resort (helper/agent.py AgentHost.call): where a screen copy leaves the panel
out (the job's panel_check) no picture holds it, otherwise the agent's pictures are the game window's own; only a picture
that could not be had that way (a single shot or match) is taken again under the gate, that picture alone.

No overlay (Linux, an old Windows, the switch off): the gate costs a lock and a counter.

The panel's proof (helper/overlay.py Win32Overlay.proof, every 30 s while a job runs) lets the panel into screen captures for
two frames to read it back from the screen. It runs under the gate's lock and only while quiet(): no capture under hold(),
no screen copy that keeps the panel up (copy(): the agent's calls where Windows leaves the panel out or the pictures are
the window's own, panel_check, the no-agent PowerShell shots, the live view's screen fallback) and no recording
(recording(): the agent's ffmpeg). A copy that begins meanwhile waits for the lock, a proof's ~40 ms at most.
"""
import contextlib
import sys
import threading
import time

LINGER = 1.0      # s the panel stays off after the last capture ended
HIDE_WAIT = 1.0   # s a capture waits for the panel to go, at most (it never blocks a job longer)
SETTLE = 0.1      # s after the panel went, for the screen (DWM's next frames) to show it gone

# agent ops that capture the screen (helper/agent/BxpAgent.cs: the callers of Grab)
CAPTURE_OPS = frozenset(("shot", "live", "menu_continue", "screens_wait", "wait_cool", "match"))


def captures(op, args, payload=b""):
    """Whether the agent call (op, its args, its payload) takes a picture of the screen."""
    if op == "steps":
        return any(st and str(st[0]) == "shot" for st in (args.get("steps") or ()))
    if op == "match":  # a PNG sent with it is matched instead of a capture (tests)
        return not payload
    return op in CAPTURE_OPS


class Gate:
    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self.lock = threading.Lock()
        self.n = 0
        self.until = 0.0
        self.clock, self.sleep = clock, sleep
        self.gone = None  # the overlay's threading.Event "the panel is off the screen" (None: no overlay)
        self.copies = 0             # screen copies under way that keep the panel up (copy())
        self.recording_until = 0.0  # a recording runs until then (recording())

    def held(self):
        """A capture is under way, or ended less than LINGER ago: the panel stays off. Call with the lock held."""
        return self.n > 0 or self.clock() < self.until

    @contextlib.contextmanager
    def hold(self):
        with self.lock:
            self.n += 1
            gone = self.gone
            showing = gone is not None and not gone.is_set()
        try:
            if showing and gone is not None:
                if gone.wait(HIDE_WAIT):
                    self.sleep(SETTLE)
                else:  # the overlay's thread did not answer: the picture may show the panel
                    print(f"capture gate: the panel was not off the screen within {HIDE_WAIT} s", file=sys.stderr)
            yield
        finally:
            with self.lock:
                self.n -= 1
                self.until = self.clock() + LINGER


    @contextlib.contextmanager
    def copy(self):
        """A screen copy that keeps the panel up (Windows leaves it out, or the picture is the window's own): never
        while a proof lets the panel in."""
        with self.lock:
            self.copies += 1
        try:
            yield
        finally:
            with self.lock:
                self.copies -= 1

    def recording(self, secs):
        """A recording of the screen runs for up to `secs` from now (0: it ended)."""
        with self.lock:
            self.recording_until = self.clock() + secs if secs > 0 else 0.0

    def quiet(self):
        """No picture, screen copy or recording under way: a proof may let the panel into captures. Call with the lock
        held."""
        return self.n == 0 and self.copies == 0 and self.clock() >= self.until and self.clock() >= self.recording_until


GATE = Gate()


def hold():
    return GATE.hold()


def copy():
    return GATE.copy()


def recording(secs):
    GATE.recording(secs)


def showing():
    """The helper's panel is on the screen now (an overlay is running and has it up)."""
    g = GATE.gone
    return g is not None and not g.is_set()
