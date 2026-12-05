"""The helper's icon in the Windows notification area (by the clock): what ballxpit-helper.exe shows while it runs.

TrayApp decides what the icon and its menu say and do (tested on any system); Win32Tray draws them with the Windows API
through ctypes. No extra package: pystray is LGPL, which a one-file .exe cannot honour without shipping its parts, and
infi.systray has no ticked or greyed menu lines and no notices.
"""
import ctypes
import itertools
import os
import sys
import threading
import time

from . import VERSION
from .config import ROOT
from .window import StatusWindow

TITLE = "BALL x PIT helper"
ICON = os.path.join(ROOT, "packaging", "helper.ico")
# the icon for each state: plain while it waits, a green dot while the planner is connected, an ember dot while a job runs
ICONS = {"waiting": ICON, "connected": os.path.join(ROOT, "packaging", "helper-connected.ico"),
         "busy": os.path.join(ROOT, "packaging", "helper-busy.ico")}
CONNECTED_SECS = 90   # the planner asked something this recently: it is connected
STOPPED_SECS = 60     # a failed job's "Stopped at ..." stays this long
JOB_TEXT = {"harvest": "Harvesting", "now": "New layout + harvest", "apply": "Writing the new layout",
            "restore": "Restoring a backup", "newday": "Starting a new day"}


class Item:
    """One menu line. action None: greyed text; text None: a separator line."""

    def __init__(self, text=None, action=None, checked=False, default=False):
        self.text, self.action, self.checked, self.default = text, action, checked, default


class TrayApp(StatusWindow):
    """The status window's place in the .exe: run() shows the icon until Quit or `stop` (the updater)."""

    def __init__(self, game, srv, cfg, port, site_url, opener=None, updater=None, backend=None, autostart=None,
                 cfg_path=None):
        super().__init__(game, srv, cfg, port, site_url, opener=opener, updater=updater, out=sys.stdout)
        if autostart is None:
            from .autostart import Autostart
            autostart = Autostart(sys.executable)
        self.autostart = autostart
        self.cfg_path = cfg_path
        self.backend = backend          # Win32Tray unless a test gives one
        self.checking = None            # "Check for updates" was clicked: the check to report on

    # --- what it says
    def job_text(self):
        """What the running job is doing, or None."""
        j = self.game.current
        if not (j and self.game.game_lock.locked() and getattr(j, "status", None) == "running"):
            return None
        if getattr(j, "stopping", None):   # failed, tidying up (helper/jobs.py stopped_now)
            return "Stopped: finishing up"
        return JOB_TEXT.get(j.kind, "Working")

    def ended_text(self):
        """A job that failed in the last STOPPED_SECS: "Stopped at <step>", else None."""
        j = self.game.current
        if not j or getattr(j, "status", None) != "failed" or time.time() - (getattr(j, "finished", None) or 0) > STOPPED_SECS:
            return None
        bad = j.failed_step() if hasattr(j, "failed_step") else ""
        return f"Stopped at: {bad}" if bad else "Stopped"

    def status_text(self):
        u = self.updater
        if u and u.active and u.phase in ("restarting", "downloading"):
            return "Updating the helper" + (" (restarting)" if u.phase == "restarting" else "")
        job = self.job_text() or self.ended_text()
        if job:
            return job
        seen = self.srv.activity.last_seen
        return "Connected to the planner" if seen and time.time() - seen < CONNECTED_SECS else "Waiting for the planner"

    def icon_state(self):
        """Which icon shows: "busy" (a job or an update runs), "connected" (the planner asked lately) or "waiting"."""
        u = self.updater
        if self.job_text() or (u and u.active and u.phase in ("restarting", "downloading")):
            return "busy"
        seen = self.srv.activity.last_seen
        return "connected" if seen and time.time() - seen < CONNECTED_SECS else "waiting"

    def version_text(self):
        line = self.update_line()
        return f"Version {VERSION}" + (f": {line}" if line else "")

    def tooltip(self):
        return f"{TITLE} {VERSION}\n{self.status_text()}"[:127]

    def menu(self):
        items = [Item(self.status_text()), Item(self.version_text()), Item(),
                 Item("Open the planner", self.open_planner, default=True)]
        u = self.updater
        if u and u.active:
            av = u.available()
            items.append(Item(f"Install version {av['version']}", self.install) if av and not u.auto
                         else Item("Check for updates", self.check_updates))
        if self.autostart.available:
            items.append(Item("Start with Windows", self.toggle_autostart, checked=self.autostart.is_on()))
        if getattr(self.game, "overlay", None) and self.game.overlay.available:
            items.append(Item("Show what it does on screen", self.toggle_overlay,
                              checked=self.game.overlay.on))
        items += [Item("Copy the token (to connect by hand)", self.copy_token), Item(), Item("Quit", self.ask_quit)]
        return items

    # --- what it does
    def notify(self, text):
        if self.backend:
            self.backend.notify(TITLE, text)

    def open_planner(self):
        super().open_planner()
        if not self.note.startswith("Opened"):
            self.notify(f"Could not open a browser. Go to {self.site} and connect with the token.")

    def check_updates(self):
        self.checking = self.updater.check_now()

    def install(self):
        if self.updater.install_now():
            self.notify("The update is downloading. It installs when no job runs.")

    def toggle_autostart(self):
        on = not self.autostart.is_on()
        try:
            self.autostart.set(on)
        except OSError as e:
            return self.notify(f"Windows did not allow the change: {e}")
        self.notify("The helper now starts with Windows." if on else "The helper no longer starts with Windows.")

    def toggle_overlay(self):
        self.game.overlay.set(not self.game.overlay.on)

    def copy_token(self):
        if self.backend.copy(str(self.cfg.get("token"))):
            self.notify("The token is on the clipboard. Paste it into the website under Fully automated.")

    def ask_quit(self):
        job = self.job_text()
        if job and not self.backend.ask(f"{job} is still running. Quitting now stops it half way.\n\nQuit anyway?"):
            return
        self.quit = True
        self.stop.set()

    def tick(self):
        """Once a second on the icon's thread: report a finished "Check for updates"."""
        u = self.updater
        if self.checking is not None and u.checks > self.checking:
            self.checking = None
            av = u.available()
            self.notify(f"Could not check for updates: {u.error}" if u.error and not av else
                        f"Version {av['version']} is available." if av else f"Version {VERSION} is the newest.")

    def greeting(self):
        """The notice when the icon appears: an update that just came in, or (once) where the helper lives now."""
        last = (self.updater.status().get("updated") if self.updater and self.updater.active else None) or {}
        hint = None
        if not self.cfg.get("tray_hint"):
            hint = "The helper runs here, by the clock. Click the icon for its menu."
            self.cfg["tray_hint"] = True
            if self.cfg_path:
                try:
                    from . import config
                    config.set_value("tray_hint", True, self.cfg_path)
                except OSError as e:
                    print(f"tray: settings not saved ({e})", file=sys.stderr)
        if last.get("at") and time.time() - last["at"] < 120:
            return f"Helper updated to v{last['to']}." + (f" {hint}" if hint else "")
        return hint

    def no_icon(self):
        """Without an icon there is no Quit: ask in a message box, which stays open until answered."""
        if os.name == "nt" and message("The helper is running, but its icon by the clock could not be shown.\n\n"
                                       "Press OK to quit the helper.", 0x30) == 1:
            self.quit = True
            self.stop.set()

    def run(self, open_first=True, **_):
        if self.backend is None:
            self.backend = Win32Tray(self)
        self.autostart.follow_move()
        if open_first:
            threading.Thread(target=self.open_planner, daemon=True).start()
        try:
            self.backend.run()
        except KeyboardInterrupt:
            self.quit = True
        except Exception as e:  # no icon, but the helper keeps serving the website
            print(f"tray: no icon ({type(e).__name__}: {e}); the helper runs without it", file=sys.stderr)
            threading.Thread(target=self.no_icon, daemon=True).start()
            self.stop.wait()
        return 0


def message(text, flags=0x40):
    """A Windows message box (0x40 information, 0x10 error, 0x34 a yes/no warning); its answer."""
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags | 0x10000)  # MB_SETFOREGROUND


# --- Windows
WM_DESTROY, WM_QUERYENDSESSION, WM_ENDSESSION, WM_TIMER = 0x0002, 0x0011, 0x0016, 0x0113
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
NIN_BALLOONUSERCLICK = 0x0405
CALLBACK = 0x8000 + 1   # WM_APP + 1: the icon's mouse messages
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 0x10
MF_GRAYED, MF_CHECKED, MF_SEPARATOR = 1, 8, 0x800
TPM_RIGHTBUTTON, TPM_RIGHTALIGN, TPM_BOTTOMALIGN, TPM_NONOTIFY, TPM_RETURNCMD = 0x0002, 0x0008, 0x0020, 0x0080, 0x0100


def menu_anchor(x, y, work):
    """Where the icon's menu opens, (x, y, TrackPopupMenu alignment flags), so that all of it lies in the work area of the
    monitor the click is on (work: left, top, right, bottom): it grows up from a point in the lower half (a taskbar at the
    bottom; its foot at the work area's bottom edge, never behind the taskbar), down from one in the upper half, and to
    the left from one in the right half. 5 Dec: opened at the cursor with the default flags, its bottom lines were
    hidden behind the taskbar."""
    left, top, right, bottom = work
    flags = 0
    if y >= (top + bottom) / 2:
        flags |= TPM_BOTTOMALIGN
        y = min(y, bottom)
    else:
        y = max(y, top)
    if x >= (left + right) / 2:
        flags |= TPM_RIGHTALIGN
        x = min(x, right)
    else:
        x = max(x, left)
    return x, y, flags


COUNT = itertools.count()  # each window class its own name: a class stays registered for the life of the program


class Win32Tray:
    """The icon, its menu and its notices, on the thread that calls run()."""

    def __init__(self, app):
        self.app = app
        self.hwnd = None
        self.added = False
        self.state = "waiting"
        self.icons = {}
        self.tip = None
        self.pending = []      # notices asked for before the icon is there, or from another thread
        self._types()

    def _types(self):
        from ctypes import wintypes as w
        self.w = w
        LRESULT = ctypes.c_ssize_t
        self.WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", w.UINT), ("lpfnWndProc", self.WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HANDLE),
                        ("hCursor", w.HANDLE), ("hbrBackground", w.HANDLE), ("lpszMenuName", w.LPCWSTR),
                        ("lpszClassName", w.LPCWSTR)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]
        self.MONITORINFO = MONITORINFO

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                        ("uCallbackMessage", w.UINT), ("hIcon", w.HANDLE), ("szTip", w.WCHAR * 128),
                        ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                        ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                        ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HANDLE)]
        self.WNDCLASSW, self.NOTIFYICONDATAW = WNDCLASSW, NOTIFYICONDATAW
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)
        s = self.s = ctypes.WinDLL("shell32", use_last_error=True)
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        sig = {
            (k, "GetModuleHandleW"): (w.HMODULE, [w.LPCWSTR]),
            (k, "GlobalAlloc"): (w.HGLOBAL, [w.UINT, ctypes.c_size_t]),
            (k, "GlobalLock"): (ctypes.c_void_p, [w.HGLOBAL]), (k, "GlobalUnlock"): (w.BOOL, [w.HGLOBAL]),
            (u, "RegisterClassW"): (w.ATOM, [ctypes.POINTER(WNDCLASSW)]),
            (u, "CreateWindowExW"): (w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4
                                     + [w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]),
            (u, "DefWindowProcW"): (LRESULT, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
            (u, "DestroyWindow"): (w.BOOL, [w.HWND]), (u, "PostQuitMessage"): (None, [ctypes.c_int]),
            (u, "GetMessageW"): (ctypes.c_int, [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT]),
            (u, "TranslateMessage"): (w.BOOL, [ctypes.POINTER(w.MSG)]),
            (u, "DispatchMessageW"): (LRESULT, [ctypes.POINTER(w.MSG)]),
            (u, "PostMessageW"): (w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
            (u, "SetTimer"): (ctypes.c_size_t, [w.HWND, ctypes.c_size_t, w.UINT, w.LPVOID]),
            (u, "RegisterWindowMessageW"): (w.UINT, [w.LPCWSTR]),
            (u, "LoadImageW"): (w.HANDLE, [w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT]),
            (u, "LoadIconW"): (w.HANDLE, [w.HINSTANCE, ctypes.c_void_p]),
            (u, "GetSystemMetrics"): (ctypes.c_int, [ctypes.c_int]),
            (u, "CreatePopupMenu"): (w.HMENU, []), (u, "DestroyMenu"): (w.BOOL, [w.HMENU]),
            (u, "EndMenu"): (w.BOOL, []),
            (u, "AppendMenuW"): (w.BOOL, [w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR]),
            (u, "SetMenuDefaultItem"): (w.BOOL, [w.HMENU, w.UINT, w.UINT]),
            (u, "GetCursorPos"): (w.BOOL, [ctypes.POINTER(w.POINT)]),
            (u, "MonitorFromPoint"): (w.HANDLE, [w.POINT, w.DWORD]),
            (u, "GetMonitorInfoW"): (w.BOOL, [w.HANDLE, ctypes.POINTER(MONITORINFO)]),
            (u, "SetForegroundWindow"): (w.BOOL, [w.HWND]),
            (u, "TrackPopupMenu"): (ctypes.c_int, [w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND,
                                                  w.LPVOID]),
            (u, "OpenClipboard"): (w.BOOL, [w.HWND]), (u, "EmptyClipboard"): (w.BOOL, []),
            (u, "SetClipboardData"): (w.HANDLE, [w.UINT, w.HANDLE]), (u, "CloseClipboard"): (w.BOOL, []),
            (s, "Shell_NotifyIconW"): (w.BOOL, [w.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]),
        }
        for (dll, name), (res, args) in sig.items():
            f = getattr(dll, name)
            f.restype, f.argtypes = res, args

    # --- the icon
    def _data(self, flags):
        d = self.NOTIFYICONDATAW()
        d.cbSize = ctypes.sizeof(d)
        d.hWnd, d.uID, d.uFlags = self.hwnd, 1, flags
        d.uCallbackMessage, d.hIcon = CALLBACK, self.icons.get(self.state) or self.icons["waiting"]
        return d

    def _show(self):
        """Add the icon, or bring its tooltip and state dot up to date. Windows refuses while the taskbar is not there yet
        (sign-in): tried again every second."""
        tip, state = self.app.tooltip(), self.app.icon_state()
        if self.added and tip == self.tip and state == self.state:
            return
        self.state = state
        d = self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        d.szTip = tip
        # an add that timed out may have worked all the same: a change of it then succeeds
        if any(self.s.Shell_NotifyIconW(how, ctypes.byref(d)) for how in ((NIM_MODIFY,) if self.added
                                                                         else (NIM_ADD, NIM_MODIFY))):
            if not self.added:
                print("tray: icon shown", file=sys.stderr, flush=True)
            self.added, self.tip = True, tip
        elif self.added:
            self.added = False

    def notify(self, title, text):
        self.pending.append((title, text))  # shown on the icon's thread (timer), at most a second later

    def _notices(self):
        while self.added and self.pending:
            title, text = self.pending.pop(0)
            d = self._data(NIF_INFO)
            d.szInfoTitle, d.szInfo, d.dwInfoFlags = title[:63], text[:255], 0x1 | 0x10  # information, no sound
            self.s.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(d))

    def ask(self, text):
        return message(text, 0x34) == 6  # yes

    def copy(self, text):
        raw = text.encode("utf-16-le") + b"\0\0"
        if not self.u.OpenClipboard(self.hwnd):
            return False
        try:
            self.u.EmptyClipboard()
            h = self.k.GlobalAlloc(0x0002, len(raw))  # GMEM_MOVEABLE; the clipboard owns it afterwards
            p = self.k.GlobalLock(h)
            if not p:
                return False
            ctypes.memmove(p, raw, len(raw))
            self.k.GlobalUnlock(h)
            return bool(self.u.SetClipboardData(13, h))  # CF_UNICODETEXT
        finally:
            self.u.CloseClipboard()

    def popup(self):
        items = self.app.menu()
        m = self.u.CreatePopupMenu()
        try:
            for n, it in enumerate(items, 1):
                if it.text is None:
                    self.u.AppendMenuW(m, MF_SEPARATOR, 0, None)
                    continue
                flags = (0 if it.action else MF_GRAYED) | (MF_CHECKED if it.checked else 0)
                self.u.AppendMenuW(m, flags, n, it.text.replace("&", "&&"))
                if it.default:
                    self.u.SetMenuDefaultItem(m, n, 0)
            pt = self.w.POINT()
            self.u.GetCursorPos(ctypes.byref(pt))
            x, y, align = pt.x, pt.y, 0
            mi = self.MONITORINFO()
            mi.cbSize = ctypes.sizeof(mi)
            if self.u.GetMonitorInfoW(self.u.MonitorFromPoint(pt, 2), ctypes.byref(mi)):   # MONITOR_DEFAULTTONEAREST
                wk = mi.rcWork
                x, y, align = menu_anchor(pt.x, pt.y, (wk.left, wk.top, wk.right, wk.bottom))
            self.u.SetForegroundWindow(self.hwnd)  # or the menu would not close on a click elsewhere
            n = self.u.TrackPopupMenu(m, TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD | align, x, y, 0, self.hwnd, None)
            self.u.PostMessageW(self.hwnd, 0, 0, 0)   # WM_NULL: the menu closes properly on the next click elsewhere
        finally:
            self.u.DestroyMenu(m)
        if n and items[n - 1].action:
            items[n - 1].action()

    def _proc(self, hwnd, msg, wp, lp):
        try:
            if msg == CALLBACK:
                if lp in (WM_LBUTTONUP, WM_RBUTTONUP):
                    self.popup()
                elif lp == NIN_BALLOONUSERCLICK:
                    self.app.open_planner()
                return 0
            if msg == WM_TIMER:
                if self.app.stop.is_set():
                    self.u.EndMenu()
                    self.u.DestroyWindow(hwnd)
                    return 0
                self.app.tick()
                self._show()
                self._notices()
                return 0
            if msg == self.taskbar_created:  # Explorer restarted: the icon is gone
                self.added = False
                self._show()
                return 0
            if msg == WM_QUERYENDSESSION:
                return 1
            if msg == WM_ENDSESSION and wp:
                self.app.quit = True
                self.app.stop.set()
                return 0
            if msg == WM_DESTROY:
                if self.added:
                    self.s.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data(0)))
                    self.added = False
                self.u.PostQuitMessage(0)
                return 0
        except Exception as e:  # an error in a menu action must not take the icon down
            print(f"tray: {type(e).__name__}: {e}", file=sys.stderr)
            return 0
        return self.u.DefWindowProcW(hwnd, msg, wp, lp)

    def run(self):
        self.taskbar_created = self.u.RegisterWindowMessageW("TaskbarCreated")
        inst = self.k.GetModuleHandleW(None)
        cls = self.WNDCLASSW()
        self.proc = cls.lpfnWndProc = self.WNDPROC(self._proc)  # kept: Windows calls it for as long as the window lives
        cls.hInstance, cls.lpszClassName = inst, f"BxpHelperTray{next(COUNT)}"
        if not self.u.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        size = self.u.GetSystemMetrics(49)  # SM_CXSMICON: the small icon's size at this display scale
        plain = (self.u.LoadImageW(None, ICON, 1, size, size, 0x10)  # IMAGE_ICON, from the file
                 or self.u.LoadIconW(None, 32512))                   # Windows' own program icon
        self.icons = {k: (plain if f == ICON else self.u.LoadImageW(None, f, 1, size, size, 0x10)) or plain
                      for k, f in ICONS.items()}
        self.hwnd = self.u.CreateWindowExW(0, cls.lpszClassName, TITLE, 0, 0, 0, 0, 0, None, None, inst, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.u.SetTimer(self.hwnd, 1, 1000, None)
        self._show()
        hello = self.app.greeting()
        if hello:
            self.notify(TITLE, hello)
        msg = self.w.MSG()
        while self.u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            self.u.TranslateMessage(ctypes.byref(msg))
            self.u.DispatchMessageW(ctypes.byref(msg))
