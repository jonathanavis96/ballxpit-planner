"""Is the panel really on the screen, where the player sees it? A look at the overlay's window every POLL seconds through
a job, and a proof every 30 s.

The panel asks Windows to leave it out of every screen capture (WDA_EXCLUDEFROMCAPTURE, helper/overlay.py), so no
recording or screenshot shows whether it was up. Until 9 Dec the look asked only whether a window of the panel's class was
visible, topmost and above the game's window in the Z order, and players' jobs (20261208-204007, -204647,
-210653: "up 194 of 194") said the panel was up the whole time while the player saw none. A look now also asks
(judge): not cloaked (DWMWA_CLOAKED: IsWindowVisible says yes for a window on another virtual desktop), a size, on a
monitor, on the game's monitor and over the game's window (the game found by its process, Balls.exe, not its title), and
no opaque window above it covering it; all in per-monitor DPI pixels. And the overlay's thread proves it
(Overlay.prove, Win32Overlay.proof, every 30 s): the panel's own pixels read back from the screen where it stands, the one check that
sees what the player sees (it also catches a game in exclusive fullscreen and anything else Windows draws over it). The
job's log names the game's window, its monitor, size, scaling and mode, and where the panel stands, in one line (describe),
again when that changes. It changes nothing: no window is moved, shown, hidden or focused (the proof lets the panel into
screen captures for two frames and leaves it out again).

Each look is set against what the panel should do at that moment (Overlay.expected: a job running, a step it stays up
for, no capture in the gate). A run of looks where it should be up and is not (or is up but not on top of the game) is a
gap; the job's result keeps every gap (result["overlay_watch"]) and its log names each one, so a live job proves the
panel never went (or shows when it did). A gap the panel was meant to have (a capture, a step it hides for) is counted
apart, as "meant". A capture that keeps it off for longer than LONG_CAPTURE seconds is a gap too (how "kept off by a
capture"): a picture is a blink, and job 20261205-120009 had the whole 44 s flight filed as "on purpose". A proof that does
not see it is a gap of its own ("not on the screen (proof)").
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
GAME_PROCESS = "balls.exe"
SEEN = 0.6           # a proof (Overlay: the panel's own pixels read back from the screen) sees it from this share up
ON_SCREEN = 0.9      # this share of the panel's rectangle inside its monitor: on the screen
OVER_GAME = 0.5      # this share of it over the game's window: over the game
COVER = 0.3          # a window above it hiding this share of it covers it
QUNS = {1: "no user", 2: "busy (a full-screen window)", 3: "exclusive fullscreen (Direct3D)", 4: "presentation mode",
        5: "normal", 6: "quiet time", 7: "a Store app full screen"}   # SHQueryUserNotificationState


def area(r):
    return max(0, r[2] - r[0]) * max(0, r[3] - r[1]) if r else 0


def share_inside(r, outer):
    """The share of rectangle r (l, t, r, b) that lies inside `outer`."""
    if not r or not outer or not area(r):
        return 0.0
    i = (max(r[0], outer[0]), max(r[1], outer[1]), min(r[2], outer[2]), min(r[3], outer[3]))
    return area(i) / area(r)


def judge(look):
    """(is it where the player sees it, why not): the look's verdict. What it checks, in order: a visible window, not
    cloaked (Windows hides a cloaked window though IsWindowVisible says yes: another virtual desktop), a size, topmost, above
    the game in the Z order, on a monitor (not off the desktop), on the game's monitor and over the game's window (the game
    neither minimized nor closed), and no opaque window above it covering it. A look from before these fields (tests, an
    older look) passes the checks it has no field for."""
    if not look.get("visible"):
        return False, "not visible"
    if look.get("cloaked"):
        return False, "cloaked by Windows (another virtual desktop?)"
    rect = look.get("rect")
    if rect is not None and not area(rect):
        return False, "no size"
    if not look.get("topmost"):
        return False, "not topmost"
    if look.get("above_game") is False:
        return False, "below the game"
    pm = look.get("panel_mon")
    if rect is not None and pm is not None and share_inside(rect, pm.get("rect")) < ON_SCREEN:
        return False, "off the screen"
    g = look.get("game")
    if g and not g.get("minimized"):
        gm = g.get("mon") or {}
        if pm is not None and gm.get("name") and pm.get("name") != gm.get("name"):
            return False, f"on {pm.get('name')}, the game on {gm.get('name')}"
        if rect is not None and g.get("rect") and share_inside(rect, g["rect"]) < OVER_GAME:
            return False, "not over the game's window"
    cov = look.get("covered_by")
    if cov:
        return False, "covered by " + ", ".join(c.get("what", "?") for c in cov[:2])
    return True, None


def up(look):
    """The panel is on the screen where the player sees it, on top of the game (judge)."""
    return judge(look)[0]


def describe(look):
    """One line for the job log: the game window, its monitor, size, scaling and mode, and where the panel stands."""
    def mon(m):
        if not m:
            return "an unknown monitor"
        r = m.get("rect") or (0, 0, 0, 0)
        sc = f", {m['scale']} % scaling" if m.get("scale") else ""
        return (f"{m.get('name') or '?'} ({'main monitor, ' if m.get('primary') else ''}{r[2] - r[0]} x {r[3] - r[1]}"
                f" at {r[0]},{r[1]}{sc})")
    g = look.get("game")
    if not g:
        out = "game window: none (the panel on the main monitor)"
    else:
        r = g.get("rect") or (0, 0, 0, 0)
        out = (f"game window: {r[2] - r[0]} x {r[3] - r[1]} at {r[0]},{r[1]} on {mon(g.get('mon'))}, "
               f"{g.get('mode') or '?'}{', minimized' if g.get('minimized') else ''}"
               f"{', in front' if g.get('front') else ', NOT in front'}")
    if look.get("quns") in QUNS:
        out += f"; Windows says {QUNS[look['quns']]}"
    rect = look.get("rect")
    if not look.get("visible") or not rect:
        return out + "; panel not on the screen"
    pm, gm = look.get("panel_mon"), (g or {}).get("mon")
    same = pm and gm and pm.get("name") == gm.get("name")
    out += (f"; panel {rect[2] - rect[0]} x {rect[3] - rect[1]} at {rect[0]},{rect[1]} on "
            + ("the same monitor" if same else mon(pm)))
    if look.get("dpi"):
        out += f" (helper DPI {look['dpi']})"
    return out


class Win32Look:
    """The look itself, on Windows (user32, dwmapi, shcore, shell32), read-only. In per-monitor DPI pixels (the screen's
    own), whatever the process's DPI awareness: on a monitor at 125 or 150 % scaling a DPI-unaware look would be in
    scaled pixels, and the rectangles would not compare."""

    def __init__(self, cls_name=CLASS):
        self.desk = Desk()
        self.cls_name = cls_name

    def __call__(self):
        """{"windows", "visible", "topmost", "above_game", "rect", "cloaked", "panel_mon", "game", "covered_by", "quns"}."""
        d = self.desk
        with d.pmv2():
            found, game = d.scan(self.cls_name)
            out = {"windows": len(found), "visible": False, "topmost": False, "above_game": None, "rect": None,
                   "cloaked": None, "panel_mon": None, "game": d.game_info(game) if game else None, "covered_by": [],
                   "quns": d.quns(), "dpi": d.thread_dpi()}
            vis = [h for h in found if d.u.IsWindowVisible(h)]
            if not vis:
                return out
            h = vis[0]
            out["visible"] = True
            out["topmost"] = bool(d.exstyle(h) & 0x8)   # WS_EX_TOPMOST
            out["cloaked"] = d.cloaked(h)
            out["rect"] = d.rect(h)
            out["panel_mon"] = d.monitor_of(h)
            if game:
                out["above_game"] = d.below(h, game)
            if out["rect"]:
                out["covered_by"] = d.covers(h, out["rect"], skip=set(found))
            return out


class Desk:
    """Read-only Win32 questions about the desktop, shared by the watch and the panel (helper/overlay.py)."""

    def __init__(self):
        import ctypes.wintypes as w
        self.w = w
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.ENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD),
                        ("szDevice", ctypes.c_wchar * 32)]
        self.MI = MONITORINFOEXW
        P = ctypes.POINTER
        for dll, name, res, args in (
                (u, "EnumWindows", w.BOOL, [self.ENUMPROC, w.LPARAM]),
                (u, "GetClassNameW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
                (u, "IsWindowVisible", w.BOOL, [w.HWND]),
                (u, "IsIconic", w.BOOL, [w.HWND]),
                (u, "GetWindowLongW", ctypes.c_long, [w.HWND, ctypes.c_int]),
                (u, "GetWindow", w.HWND, [w.HWND, w.UINT]),
                (u, "FindWindowW", w.HWND, [w.LPCWSTR, w.LPCWSTR]),
                (u, "GetForegroundWindow", w.HWND, []),
                (u, "GetWindowThreadProcessId", w.DWORD, [w.HWND, P(w.DWORD)]),
                (u, "GetWindowRect", w.BOOL, [w.HWND, P(w.RECT)]),
                (u, "GetClientRect", w.BOOL, [w.HWND, P(w.RECT)]),
                (u, "ClientToScreen", w.BOOL, [w.HWND, P(w.POINT)]),
                (u, "MonitorFromWindow", w.HANDLE, [w.HWND, w.DWORD]),
                (u, "GetMonitorInfoW", w.BOOL, [w.HANDLE, P(MONITORINFOEXW)]),
                (k, "OpenProcess", w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
                (k, "CloseHandle", w.BOOL, [w.HANDLE]),
                (k, "QueryFullProcessImageNameW", w.BOOL, [w.HANDLE, w.DWORD, w.LPWSTR, P(w.DWORD)])):
            f = getattr(dll, name)
            f.restype, f.argtypes = res, args
        self.u, self.k = u, k
        # newer than Windows 7/8: each one optional (None: that question is left out)
        self.set_ctx = self._opt(u, "SetThreadDpiAwarenessContext", ctypes.c_void_p, [ctypes.c_void_p])
        self.get_ctx = self._opt(u, "GetThreadDpiAwarenessContext", ctypes.c_void_p, [])
        self.ctx_awareness = self._opt(u, "GetAwarenessFromDpiAwarenessContext", ctypes.c_int, [ctypes.c_void_p])
        try:
            dwm = ctypes.WinDLL("dwmapi")
            self.dwm_attr = self._opt(dwm, "DwmGetWindowAttribute", ctypes.c_long,
                                      [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD])
        except OSError:
            self.dwm_attr = None
        try:
            sh = ctypes.WinDLL("shcore")
            self.mon_dpi = self._opt(sh, "GetDpiForMonitor", ctypes.c_long,
                                     [w.HANDLE, ctypes.c_int, P(w.UINT), P(w.UINT)])
        except OSError:
            self.mon_dpi = None
        try:
            s32 = ctypes.WinDLL("shell32")
            self.quns_fn = self._opt(s32, "SHQueryUserNotificationState", ctypes.c_long, [P(ctypes.c_int)])
        except OSError:
            self.quns_fn = None
        self.names = {}   # pid -> exe name (lower case)

    @staticmethod
    def _opt(dll, name, res, args):
        f = getattr(dll, name, None)
        if f is not None:
            f.restype, f.argtypes = res, args
        return f

    class _Ctx:
        def __init__(self, desk):
            self.desk, self.old = desk, None

        def __enter__(self):
            f = self.desk.set_ctx
            if f is not None:
                self.old = f(ctypes.c_void_p(-4)) or f(ctypes.c_void_p(-3))  # PER_MONITOR_AWARE_V2, else _AWARE
            return self

        def __exit__(self, *a):
            if self.old:
                self.desk.set_ctx(ctypes.c_void_p(self.old))

    def pmv2(self):
        """This thread in per-monitor DPI pixels for the block (restored after)."""
        return self._Ctx(self)

    def thread_dpi(self):
        """This thread's DPI awareness: "unaware", "system" or "per monitor" (None: Windows before 10 1607)."""
        if self.get_ctx is None or self.ctx_awareness is None:
            return None
        return {0: "unaware", 1: "system", 2: "per monitor"}.get(self.ctx_awareness(self.get_ctx()))

    def exe(self, h):
        pid = self.w.DWORD()
        self.u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        p = pid.value
        if p not in self.names:
            name = ""
            hp = self.k.OpenProcess(0x1000, False, p)  # PROCESS_QUERY_LIMITED_INFORMATION
            if hp:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    n = self.w.DWORD(1024)
                    if self.k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n)):
                        name = buf.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
                finally:
                    self.k.CloseHandle(hp)
            if len(self.names) > 500:
                self.names.clear()
            self.names[p] = name
        return self.names[p]

    def scan(self, cls_name=None):
        """([windows of class cls_name], the game's window or None) in one pass over the top-level windows. The game's
        window: visible, not owned, of Balls.exe, the largest not minimized (else a minimized one); found by its
        process, not its title, as helper/live.py does (FindWindow by title, the last resort)."""
        u = self.u
        found, games = [], []
        buf = ctypes.create_unicode_buffer(64)

        def each(h, _):
            if cls_name and u.GetClassNameW(h, buf, 64) and buf.value == cls_name:
                found.append(h)
            elif u.IsWindowVisible(h) and not u.GetWindow(h, 4) and self.exe(h) == GAME_PROCESS:   # GW_OWNER
                r = self.rect(h)
                games.append((not u.IsIconic(h), area(r), h))
            return True
        u.EnumWindows(self.ENUMPROC(each), 0)
        game = max(games, key=lambda g: g[:2])[2] if games else (u.FindWindowW(None, GAME_TITLE) or None)
        return found, game

    def game(self):
        return self.scan()[1]

    def rect(self, h):
        r = self.w.RECT()
        return (r.left, r.top, r.right, r.bottom) if self.u.GetWindowRect(h, ctypes.byref(r)) else None

    def client_rect(self, h):
        """The window's client area on the screen (l, t, r, b), or None."""
        r, p = self.w.RECT(), self.w.POINT(0, 0)
        if not (self.u.GetClientRect(h, ctypes.byref(r)) and self.u.ClientToScreen(h, ctypes.byref(p))):
            return None
        return p.x, p.y, p.x + r.right, p.y + r.bottom

    def exstyle(self, h):
        return self.u.GetWindowLongW(h, -20) & 0xFFFFFFFF   # GWL_EXSTYLE

    def style(self, h):
        return self.u.GetWindowLongW(h, -16) & 0xFFFFFFFF   # GWL_STYLE

    def cloaked(self, h):
        if self.dwm_attr is None:
            return None
        v = self.w.DWORD(0)
        if self.dwm_attr(h, 14, ctypes.byref(v), ctypes.sizeof(v)) != 0:   # DWMWA_CLOAKED
            return None
        return bool(v.value)

    def monitor_of(self, h):
        """{"name", "rect", "work", "primary", "scale"} of the window's monitor (the nearest one)."""
        hm = self.u.MonitorFromWindow(h, 2)   # MONITOR_DEFAULTTONEAREST
        return self.monitor_info(hm)

    def primary(self):
        return self.monitor_info(self.u.MonitorFromWindow(None, 1))   # MONITOR_DEFAULTTOPRIMARY

    def monitor_info(self, hm):
        mi = self.MI()
        mi.cbSize = ctypes.sizeof(mi)
        if not hm or not self.u.GetMonitorInfoW(hm, ctypes.byref(mi)):
            return None
        r, wk = mi.rcMonitor, mi.rcWork
        out = {"name": mi.szDevice, "rect": (r.left, r.top, r.right, r.bottom),
               "work": (wk.left, wk.top, wk.right, wk.bottom), "primary": bool(mi.dwFlags & 1), "scale": None}
        if self.mon_dpi is not None:
            x, y = self.w.UINT(0), self.w.UINT(0)
            if self.mon_dpi(hm, 0, ctypes.byref(x), ctypes.byref(y)) == 0 and x.value:   # MDT_EFFECTIVE_DPI
                out["scale"] = round(x.value * 100 / 96)
        return out

    def quns(self):
        if self.quns_fn is None:
            return None
        v = ctypes.c_int(0)
        return v.value if self.quns_fn(ctypes.byref(v)) == 0 else None

    def game_info(self, game):
        """The game's window: {"rect", "mon", "mode", "front", "minimized"}."""
        rect, mon = self.rect(game), self.monitor_of(game)
        mini = bool(self.u.IsIconic(game))
        caption = (self.style(game) & 0xC00000) == 0xC00000   # WS_CAPTION
        whole = bool(mon and rect and rect == mon["rect"])
        mode = ("windowed" if caption or not whole else "fullscreen (exclusive)" if self.quns() == 3
                else "borderless fullscreen")
        return {"rect": rect, "mon": mon, "mode": mode, "front": self.u.GetForegroundWindow() == game,
                "minimized": mini}

    def below(self, h, game):
        """Whether `game` lies below window h in the Z order."""
        n, nxt = 0, self.u.GetWindow(h, 2)   # GW_HWNDNEXT: the windows below it, top to bottom
        while nxt and n < 5000:
            if nxt == game:
                return True
            nxt, n = self.u.GetWindow(nxt, 2), n + 1
        return False

    def covers(self, h, rect, skip=()):
        """The windows above h that hide at least COVER of it: visible, not cloaked, not click-through layered (an
        overlay that draws nothing where it lets the mouse through, as ours does: Steam's, Discord's, NVIDIA's)."""
        out, n, prev = [], 0, self.u.GetWindow(h, 3)   # GW_HWNDPREV: the windows above it, nearest first
        buf = ctypes.create_unicode_buffer(64)
        while prev and n < 200:
            if prev not in skip and self.u.IsWindowVisible(prev) and not self.cloaked(prev) \
                    and (self.exstyle(prev) & 0x80020) != 0x80020:   # WS_EX_LAYERED | WS_EX_TRANSPARENT
                r = self.rect(prev)
                if r and share_inside(rect, r) >= COVER:
                    self.u.GetClassNameW(prev, buf, 64)
                    out.append({"what": f"{buf.value} ({self.exe(prev) or '?'})", "rect": r,
                                "share": round(share_inside(rect, r), 2)})
            prev, n = self.u.GetWindow(prev, 3), n + 1
        return out[:5]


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
        self.proofs = []      # Overlay's proofs: the panel's pixels read back from the screen where it stands
        self.lines = 0        # describe() lines logged (each change of the game's window, monitor or mode)
        self._said = None
        self.where = None     # the last describe() line
        self.proof_t = None   # when Overlay last proved it (its clock)
        self.told_exclusive = False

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
                self._log(f"overlay watch: a look failed ({type(e).__name__}: {e})")
            return should, None
        self.n["looks"] += 1
        self._describe(lk)
        is_up, how = judge(lk)
        self.n["up"] += is_up
        if should:
            self.n["should"] += 1
            self.n["up_when_should"] += is_up
        if should and not is_up:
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

    def _log(self, m):
        """A line in the job's log; a report, never a reason for the panel or the job to fail."""
        try:
            self.job.log(m)
        except Exception as e:
            print(f"overlay watch: {m} ({type(e).__name__}: {e})", file=sys.stderr)

    def _describe(self, lk):
        """The game's window, monitor, size, scaling and mode and where the panel stands, in the job's log: the first
        look that has the panel up, then each change (at most MAX_LINES)."""
        if not lk.get("visible") or "panel_mon" not in lk:
            return
        g = lk.get("game") or {}
        key = (g.get("rect"), (g.get("mon") or {}).get("name"), g.get("mode"), g.get("minimized"),
               (lk.get("panel_mon") or {}).get("name"), lk.get("rect"))
        if key == self._said:
            return
        self._said = key
        self.where = describe(lk)
        if self.lines < self.MAX_LINES:
            self.lines += 1
            self._log("overlay watch: " + self.where)
            if g.get("mode") == "fullscreen (exclusive)" and not self.told_exclusive:
                self.told_exclusive = True
                self._log("overlay watch: the game runs in exclusive fullscreen: Windows may draw nothing over it, "
                             "the panel included (a windowed or borderless fullscreen game shows it)")

    MAX_LINES = 6

    def proof(self, res, now=None):
        """Overlay's proof at a moment the panel was up: {"match": share of its pixels the screen shows where it stands,
        "dark": share of near-black ones there, "rect", ...}. Not seen (match under SEEN) is a gap of its own kind: the
        window is up by every flag and the player still cannot see it."""
        now = self.clock() if now is None else now
        t = round(now - (self.t0 if self.t0 is not None else now), 2)
        res = dict(res, t=t, seen=res.get("match") is not None and res["match"] >= SEEN)
        first = not self.proofs
        changed = self.proofs and self.proofs[-1]["seen"] != res["seen"]
        self.proofs.append(res)
        if len(self.proofs) > 60:
            del self.proofs[1:2]
        if res.get("error"):
            if first:
                self._log(f"overlay proof: could not read the screen ({res['error']})")
            return res
        if first or changed:
            pct = round(100 * (res.get("match") or 0))
            if res["seen"]:
                self._log(f"overlay proof: the panel is on the screen ({pct} % of its pixels read back where it "
                             f"stands)")
            else:
                self._log(f"overlay proof: the panel is NOT on the screen where it stands: {pct} % of its pixels "
                             f"read back, {round(100 * (res.get('dark') or 0))} % black there"
                             + (f" ({self.where})" if self.where else ""))
        if not res["seen"]:
            self.gaps.append({"from": t, "to": t, "secs": 0.0, "step": res.get("step"),
                              "how": "not on the screen (proof)", "windows": None})
        return res

    def _close(self):
        g = self._open
        self._open = None
        if g is None:
            return
        g["secs"] = round(g["to"] - g["from"] + self.poll, 2)
        if g["secs"] > GRACE + self.poll:   # one late look is the panel's own frame, not a gap
            self.gaps.append(g)
            self._log(f"overlay watch: GAP {g['secs']:.2f} s at {g['from']:.2f} s ({g['step']}): {g['how']}")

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
                self._log(f"overlay watch: GAP {g['secs']:.2f} s at {g['from']:.2f} s ({g['step']}): kept off by a "
                             f"capture (longer than {LONG_CAPTURE:.0f} s)")

    def summary(self):
        s = dict(self.n)
        good = [p for p in self.proofs if not p.get("error")]
        s.update(poll=self.poll, gaps=list(self.gaps), meant_off=self.meant[:50], where=self.where,
                 proofs={"n": len(good), "seen": sum(p["seen"] for p in good),
                         "errors": len(self.proofs) - len(good), "list": self.proofs[:20]},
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
            self._log(f"overlay watch: {s['looks']} looks every {self.poll} s, up {s['up_when_should']} of the "
                         f"{s['should']} it should be, gaps {len(s['gaps'])}"
                         + (f" (longest {max(g['secs'] for g in s['gaps']):.2f} s)" if s["gaps"] else "")
                         + f", off on purpose {len(s['meant_off'])} times"
                         + (f"; seen on the screen in {s['proofs']['seen']} of {s['proofs']['n']} proofs"
                            if s["proofs"]["n"] else "; no proof read the screen"))
            self.job.save()
        except Exception as e:   # a report, never a reason to fail the job
            print(f"overlay watch: {type(e).__name__}: {e}", file=sys.stderr)
        return s
