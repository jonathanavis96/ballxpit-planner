"""The live game view: a picture of the game window, a few times a second at most, only while the page asks.

GET /api/live                 {"available", "reason", "mode", "max_fps", "window": [x, y, w, h] | null}
GET /api/live/frame?w=960     one picture of the game window (image/png or image/jpeg), at most `w` pixels wide

Nothing runs between requests: no capture loop, no recording. Each frame is taken when the page asks for it, and a
request sooner than MIN_INTERVAL after the last capture gets that same picture again, so the page cannot make the
helper capture faster than MAX_FPS. Only the game's own window is captured, never the rest of the desktop:

- local (the helper on the game PC, Windows): the window is drawn into a bitmap with PrintWindow (only that
  window's pixels, even when something covers it). If the game hands back nothing (all black), the screen is copied
  instead, but only the window's rectangle cut to its own monitor, and only while the game is the foreground window
  (so the pixels there are the game's).
- remote (two PCs, through the job agent): the agent captures the window's rectangle cut to the game monitor (the
  left 2560 x 1509 of the game PC's desktop: never the right monitor), only while the game is the foreground window,
  and scales and encodes it there; the agent
  connection is opened on the first frame and closed after IDLE_CLOSE seconds without a request.
- fake (tests, `python -m helper fake`): a drawn test picture.
"""
import os
import struct
import threading
import time
import zlib

MAX_FPS = 3
MIN_INTERVAL = 1.0 / MAX_FPS
IDLE_CLOSE = 30            # s without a frame request: the remote agent connection is closed
DEFAULT_W, MAX_W, MIN_W = 960, 1600, 160


class LiveError(Exception):
    pass


def png_rgb(w, h, rows):
    """PNG (RGB, 8 bit) from `rows`: h byte strings of w*3 bytes, top row first. Fast zlib level for live frames."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    raw = b"".join(b"\0" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


# ---------------------------------------------------------------- Windows, the helper on the game PC


class WinCapture:
    """PrintWindow / BitBlt through ctypes (no packages). Windows only."""

    PW_RENDERFULLCONTENT = 2

    def __init__(self, process_name="Balls.exe"):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        self.u32 = ctypes.WinDLL("user32", use_last_error=True)
        self.g32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.process = process_name.lower()
        try:
            self.u32.SetProcessDPIAware()
        except Exception:
            pass

    def _process_name(self, pid):
        ct = self.ct
        h = self.k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ct.create_unicode_buffer(1024)
            n = ct.c_uint32(1024)
            if self.k32.QueryFullProcessImageNameW(h, 0, buf, ct.byref(n)):
                return os.path.basename(buf.value).lower()
            return ""
        finally:
            self.k32.CloseHandle(h)

    def find_window(self):
        """The game's main window: visible, top-level, owned by Balls.exe, the largest one."""
        ct, wt = self.ct, self.wt
        found = []

        @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(hwnd, _l):
            if not self.u32.IsWindowVisible(hwnd) or self.u32.GetWindow(hwnd, 4):  # GW_OWNER
                return True
            pid = wt.DWORD()
            self.u32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
            if self._process_name(pid.value) == self.process:
                r = wt.RECT()
                if self.u32.GetWindowRect(hwnd, ct.byref(r)) and r.right > r.left and r.bottom > r.top:
                    found.append((hwnd, (r.left, r.top, r.right - r.left, r.bottom - r.top)))
            return True

        self.u32.EnumWindows(cb, 0)
        if not found:
            return None
        return max(found, key=lambda f: f[1][2] * f[1][3])

    def client_rect(self, hwnd):
        ct, wt = self.ct, self.wt
        r = wt.RECT()
        self.u32.GetClientRect(hwnd, ct.byref(r))
        p = wt.POINT(0, 0)
        self.u32.ClientToScreen(hwnd, ct.byref(p))
        return p.x, p.y, r.right - r.left, r.bottom - r.top

    def monitor_rect(self, hwnd):
        ct, wt = self.ct, self.wt

        class MONITORINFO(ct.Structure):
            _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]
        mon = self.u32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ct.sizeof(MONITORINFO)
        if not self.u32.GetMonitorInfoW(mon, ct.byref(mi)):
            raise LiveError("could not read the game's monitor")
        r = mi.rcMonitor
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def _bits(self, hdc_src, x, y, w, h, ow, oh, from_window_dc):
        """Scale (x, y, w, h) of hdc_src to ow x oh; RGB rows top first."""
        ct, g = self.ct, self.g32
        mem = g.CreateCompatibleDC(hdc_src)
        bmp = g.CreateCompatibleBitmap(hdc_src, ow, oh)
        old = g.SelectObject(mem, bmp)
        try:
            g.SetStretchBltMode(mem, 4)  # HALFTONE
            if not g.StretchBlt(mem, 0, 0, ow, oh, hdc_src, x, y, w, h, 0x00CC0020):  # SRCCOPY
                raise LiveError("could not copy the picture")

            class BIH(ct.Structure):
                _fields_ = [("biSize", ct.c_uint32), ("biWidth", ct.c_int32), ("biHeight", ct.c_int32),
                            ("biPlanes", ct.c_uint16), ("biBitCount", ct.c_uint16), ("biCompression", ct.c_uint32),
                            ("biSizeImage", ct.c_uint32), ("biXPelsPerMeter", ct.c_int32),
                            ("biYPelsPerMeter", ct.c_int32), ("biClrUsed", ct.c_uint32), ("biClrImportant", ct.c_uint32)]
            bi = BIH()
            bi.biSize = ct.sizeof(BIH)
            bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = ow, -oh, 1, 24
            stride = (ow * 3 + 3) & ~3
            buf = ct.create_string_buffer(stride * oh)
            if not g.GetDIBits(mem, bmp, 0, oh, buf, ct.byref(bi), 0):
                raise LiveError("could not read the picture")
            raw = buf.raw
            rows = []
            for yy in range(oh):
                line = bytearray(raw[yy * stride:yy * stride + ow * 3])
                line[0::3], line[2::3] = line[2::3], line[0::3]   # BGR -> RGB
                rows.append(bytes(line))
            return rows
        finally:
            g.SelectObject(mem, old)
            g.DeleteObject(bmp)
            g.DeleteDC(mem)

    def frame(self, max_w):
        win = self.find_window()
        if not win:
            return None, {"window": None}
        hwnd, wrect = win
        if self.u32.IsIconic(hwnd):
            return None, {"window": list(wrect), "note": "the game is minimised"}
        cx, cy, cw, ch = self.client_rect(hwnd)
        if cw < 16 or ch < 16:
            return None, {"window": list(wrect)}
        s = min(1.0, max_w / cw)
        ow, oh = max(1, round(cw * s)), max(1, round(ch * s))
        g, u = self.g32, self.u32
        # 1) PrintWindow: only the game window's own pixels
        wdc = u.GetWindowDC(hwnd)
        rows, how = None, "window"
        try:
            mem = g.CreateCompatibleDC(wdc)
            bmp = g.CreateCompatibleBitmap(wdc, wrect[2], wrect[3])
            old = g.SelectObject(mem, bmp)
            try:
                if u.PrintWindow(hwnd, mem, self.PW_RENDERFULLCONTENT):
                    ox, oy = cx - wrect[0], cy - wrect[1]   # the client area inside the window bitmap
                    rows = self._bits(mem, ox, oy, cw, ch, ow, oh, True)
                    if not any(any(r[i] > 8 for i in range(0, len(r), 97)) for r in rows[::7]):
                        rows = None   # all black: a game that does not answer PrintWindow
            finally:
                g.SelectObject(mem, old)
                g.DeleteObject(bmp)
                g.DeleteDC(mem)
        finally:
            u.ReleaseDC(hwnd, wdc)
        # 2) the screen, only the window's rectangle on its own monitor, only while the game is in front
        if rows is None:
            if u.GetForegroundWindow() != hwnd:
                return None, {"window": list(wrect), "note": "the game is behind another window"}
            mx, my, mw, mh = self.monitor_rect(hwnd)
            x0, y0 = max(cx, mx), max(cy, my)
            x1, y1 = min(cx + cw, mx + mw), min(cy + ch, my + mh)
            if x1 - x0 < 16 or y1 - y0 < 16:
                return None, {"window": list(wrect), "note": "the game window is off its monitor"}
            s = min(1.0, max_w / (x1 - x0))
            ow, oh = max(1, round((x1 - x0) * s)), max(1, round((y1 - y0) * s))
            from . import capturegate
            with capturegate.copy():   # never while the panel's proof lets it into captures
                sdc = u.GetDC(0)
                try:
                    rows = self._bits(sdc, x0, y0, x1 - x0, y1 - y0, ow, oh, False)
                finally:
                    u.ReleaseDC(0, sdc)
            # the copy came from the screen: if anything else came to the front meanwhile, drop the frame
            if u.GetForegroundWindow() != hwnd:
                return None, {"window": list(wrect), "note": "another window came to the front during the capture"}
            how = "screen"
        return png_rgb(ow, oh, rows), {"window": list(wrect), "w": ow, "h": oh, "type": "image/png", "how": how}


# ---------------------------------------------------------------- the service


def fake_frame(max_w, n):
    """A drawn test picture for the fake game PC: a sky, a ground, and a bar that moves with each frame."""
    w = max(MIN_W, min(max_w, 640))
    h = w * 9 // 16
    rows = []
    bar = (n * 23) % w
    for y in range(h):
        if y < h * 3 // 5:
            c = bytes((40 + y * 60 // h, 60 + y * 80 // h, 110 + y * 100 // h))
        else:
            c = bytes((92, 70, 44))
        line = bytearray(c * w)
        for x in range(max(0, bar - 6), min(w, bar + 6)):
            line[x * 3:x * 3 + 3] = b"\xff\xd3\x6a"
        rows.append(bytes(line))
    return png_rgb(w, h, rows), {"window": [0, 0, 2560, 1440], "w": w, "h": h, "type": "image/png", "how": "fake"}


class LiveView:
    def __init__(self, game, clock=time.monotonic):
        self.game = game
        self.clock = clock
        self.lock = threading.Lock()
        self.last = None          # (time, max_w, bytes, meta)
        self.frames = 0
        self.agent = None
        self.agent_used = 0.0
        self.capture = None
        self.reason = None
        self.closer = None

    @property
    def mode(self):
        return getattr(self.game.host, "mode", None)

    def info(self):
        mode, reason = self.mode, None
        if mode == "local" and os.name != "nt":
            reason = "the live view needs the helper on the game's Windows PC"
        elif mode not in ("local", "remote", "fake"):
            reason = "no game PC to watch"
        return {"available": reason is None, "reason": reason, "mode": mode, "max_fps": MAX_FPS,
                "window": (self.last[3].get("window") if self.last else None)}

    def frame(self, max_w=DEFAULT_W):
        """(bytes, meta) of the game window now, or (None, meta) when there is no window to show."""
        max_w = max(MIN_W, min(MAX_W, int(max_w or DEFAULT_W)))
        with self.lock:
            now = self.clock()
            if self.last and now - self.last[0] < MIN_INTERVAL and self.last[1] == max_w:
                return self.last[2], dict(self.last[3], repeated=True)
            data, meta = self._capture(max_w)
            self.frames += 1
            self.last = (now, max_w, data, meta)
            return data, meta

    def _capture(self, max_w):
        mode = self.mode
        if mode == "fake":
            return fake_frame(max_w, self.frames)
        if mode == "local":
            if os.name != "nt":
                raise LiveError("the live view needs the helper on the game's Windows PC")
            if self.capture is None:
                self.capture = WinCapture()
            return self.capture.frame(max_w)
        if mode == "remote":
            return self._remote(max_w)
        raise LiveError("no game PC to watch")

    # --- remote: one agent connection while the page watches
    def _remote(self, max_w):
        cur = getattr(self.game, "current", None)
        if cur is not None and getattr(cur, "status", None) == "running":
            raise LiveError("a job is using the game PC; the live view waits until it ends")
        if self.agent is None:
            from .agent import make_agent_host
            self.agent = make_agent_host(self.game.cfg)
            self._arm_closer()
        self.agent_used = self.clock()
        try:
            h, data = self.agent.call("live", max_w=int(max_w), quality=70, timeout=20)
        except Exception:
            self._close_agent()
            raise
        meta = {k: h.get(k) for k in ("window", "w", "h", "type", "on_game_monitor", "note")}
        meta["how"] = "agent"
        return (data or None), meta

    def _arm_closer(self):
        def run():
            while True:
                time.sleep(5)
                with self.lock:
                    if self.agent is None:
                        return
                    if self.clock() - self.agent_used > IDLE_CLOSE:
                        self._close_agent()
                        return
        self.closer = threading.Thread(target=run, daemon=True)
        self.closer.start()

    def _close_agent(self):
        a, self.agent = self.agent, None
        if a is not None:
            try:
                a.close()
            except Exception:
                pass

    def close(self):
        with self.lock:
            self._close_agent()
