"""Is the panel really on the screen? A read-only look at the overlay's window, every POLL seconds through a job.

The panel asks Windows to leave it out of every screen capture (WDA_EXCLUDEFROMCAPTURE, helper/overlay.py), so no
recording or screenshot can show whether it was up: c76 (5 Dec 00:52) had none to prove it. This asks Windows instead,
the way any program in the player's session can: EnumWindows for windows of the panel's class, IsWindowVisible, the
topmost flag (WS_EX_TOPMOST), and whether the game's window lies below it in the Z order (GetWindow GW_HWNDNEXT). It
changes nothing: no window is moved, shown, hidden or focused.

Each look is set against what the panel should do at that moment (Overlay.expected: a job running, a step it stays up
for, no capture in the gate). A run of looks where it should be up and is not (or is up but not on top of the game) is a
gap; the job's result keeps every gap (result["overlay_watch"]) and its log names each one, so a live job proves the
panel never went (or shows when it did). A gap the panel was meant to have (a capture, a step it hides for) is counted
apart, as "meant". A capture that keeps it off for longer than LONG_CAPTURE seconds is a gap too (how "kept off by a
capture"): a picture is a blink, and job 20261205-120009 had the whole 44 s flight filed as "on purpose".
"""
import ctypes
import sys
import threading
import time

POLL = 0.25          # s between looks (the brief: every 0.25 s)
GRACE = 0.3          # s: the panel's own thread updates every 0.12 s, so a change shows up to ~0.25 s late
LONG_CAPTURE = 5.0   # s: "a capture" holding the panel off longer than this, in a step it shows for, is a gap
CLASS = "BxpHelperOverlay"
GAME_TITLE = "BALL x PIT"


class Win32Look:
    """The look itself, on Windows (user32), read-only."""

    def __init__(self, cls_name=CLASS):
        import ctypes.wintypes as w
        self.w, self.cls_name = w, cls_name
        u = ctypes.WinDLL("user32", use_last_error=True)
        self.ENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        for name, res, args in (
                ("EnumWindows", w.BOOL, [self.ENUMPROC, w.LPARAM]),
                ("GetClassNameW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
                ("IsWindowVisible", w.BOOL, [w.HWND]),
                ("GetWindowLongW", ctypes.c_long, [w.HWND, ctypes.c_int]),
                ("GetWindow", w.HWND, [w.HWND, w.UINT]),
                ("FindWindowW", w.HWND, [w.LPCWSTR, w.LPCWSTR]),
                ("GetWindowRect", w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)])):
            f = getattr(u, name)
            f.restype, f.argtypes = res, args
        self.u = u

    def __call__(self):
        """{"windows": n, "visible": bool, "topmost": bool, "above_game": bool|None, "rect": [l, t, r, b]|None}."""
        u, w = self.u, self.w
        found = []
        buf = ctypes.create_unicode_buffer(64)

        def each(h, _):
            if u.GetClassNameW(h, buf, 64) and buf.value == self.cls_name:
                found.append(h)
            return True
        u.EnumWindows(self.ENUMPROC(each), 0)
        out = {"windows": len(found), "visible": False, "topmost": False, "above_game": None, "rect": None}
        vis = [h for h in found if u.IsWindowVisible(h)]
        if not vis:
            return out
        h = vis[0]
        out["visible"] = True
        out["topmost"] = bool(u.GetWindowLongW(h, -20) & 0x8)   # GWL_EXSTYLE, WS_EX_TOPMOST
        r = w.RECT()
        if u.GetWindowRect(h, ctypes.byref(r)):
            out["rect"] = [r.left, r.top, r.right, r.bottom]
        game = u.FindWindowW(None, GAME_TITLE)
        if game:
            n, nxt = 0, u.GetWindow(h, 2)   # GW_HWNDNEXT: the windows below it, top to bottom
            above = False
            while nxt and n < 5000:
                if nxt == game:
                    above = True
                    break
                nxt, n = u.GetWindow(nxt, 2), n + 1
            out["above_game"] = above
        return out


def up(look):
    """The panel is on the screen and on top of the game (the game's window below it, or no game window)."""
    return bool(look.get("visible")) and bool(look.get("topmost")) and look.get("above_game") is not False


class Watch:
    """One job's watch: start() its thread, stop() ends it and writes the summary into the job's result."""

    def __init__(self, job, expected, look=None, clock=time.monotonic, poll=POLL):
        self.job, self.expected, self.look = job, expected, look
        self.clock, self.poll = clock, poll
        self.stop_ev = threading.Event()
        self.thread = None
        self.t0 = None
        self.n = {"looks": 0, "should": 0, "up": 0, "up_when_should": 0, "errors": 0}
        self.gaps = []        # where it should have been up and was not: {"from", "to", "secs", "step", "how"}
        self.meant = []       # where it was off on purpose (a capture, a step it hides for): merged runs
        self._open = None     # the gap in progress
        self._meant_open = None

    def sample(self, now=None):
        """One look; returns (should, look)."""
        now = self.clock() if now is None else now
        if self.t0 is None:
            self.t0 = now
        t = round(now - self.t0, 2)
        try:
            should, step, why_off = self.expected()
        except Exception:
            should, step, why_off = None, None, None
        try:
            lk = self.look()
        except Exception as e:
            self.n["errors"] += 1
            if self.n["errors"] == 1:
                self.job.log(f"overlay watch: a look failed ({type(e).__name__}: {e})")
            return should, None
        self.n["looks"] += 1
        is_up = up(lk)
        self.n["up"] += is_up
        if should:
            self.n["should"] += 1
            self.n["up_when_should"] += is_up
        if should and not is_up:
            how = ("not visible" if not lk.get("visible") else "not topmost" if not lk.get("topmost")
                   else "below the game")
            if self._open is None:
                self._open = {"from": t, "to": t, "step": step, "how": how, "windows": lk.get("windows")}
            self._open["to"] = t
        elif self._open is not None:
            self._close()
        if not should and why_off and not is_up:
            if self._meant_open is None or self._meant_open["why"] != why_off:
                self._close_meant()
                self._meant_open = {"from": t, "to": t, "why": why_off, "step": step}
            self._meant_open["to"] = t
        else:
            self._close_meant()
        return should, lk

    def _close(self):
        g = self._open
        self._open = None
        if g is None:
            return
        g["secs"] = round(g["to"] - g["from"] + self.poll, 2)
        if g["secs"] > GRACE + self.poll:   # one late look is the panel's own frame, not a gap
            self.gaps.append(g)
            self.job.log(f"overlay watch: GAP {g['secs']:.2f} s at {g['from']:.2f} s ({g['step']}): {g['how']}")

    def _close_meant(self):
        if self._meant_open is not None:
            m = self._meant_open
            m["secs"] = round(m["to"] - m["from"] + self.poll, 2)
            self.meant.append(m)
            self._meant_open = None
            if m["why"] == "a capture" and m["secs"] > LONG_CAPTURE:   # a picture is a blink, never a whole step
                g = {"from": m["from"], "to": m["to"], "secs": m["secs"], "step": m.get("step"),
                     "how": "kept off by a capture", "windows": None}
                m["gap"] = True
                self.gaps.append(g)
                self.job.log(f"overlay watch: GAP {g['secs']:.2f} s at {g['from']:.2f} s ({g['step']}): kept off by a "
                             f"capture (longer than {LONG_CAPTURE:.0f} s)")

    def summary(self):
        s = dict(self.n)
        s.update(poll=self.poll, gaps=list(self.gaps), meant_off=self.meant[:50],
                 never_gone=not self.gaps and s["should"] > 0 and s["errors"] == 0)
        return s

    def run(self):
        while not self.stop_ev.is_set():
            self.sample()
            self.stop_ev.wait(self.poll)

    def start(self):
        self.thread = threading.Thread(target=self.run, name="overlay-watch", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.stop_ev.set()
        if self.thread is not None:
            self.thread.join(2)
        self._close()
        self._close_meant()
        s = self.summary()
        try:
            self.job.result["overlay_watch"] = s
            self.job.log(f"overlay watch: {s['looks']} looks every {self.poll} s, up {s['up_when_should']} of the "
                         f"{s['should']} it should be, gaps {len(s['gaps'])}"
                         + (f" (longest {max(g['secs'] for g in s['gaps']):.2f} s)" if s["gaps"] else "")
                         + f", off on purpose {len(s['meant_off'])} times")
            self.job.save()
        except Exception as e:   # a report, never a reason to fail the job
            print(f"overlay watch: {type(e).__name__}: {e}", file=sys.stderr)
        return s
