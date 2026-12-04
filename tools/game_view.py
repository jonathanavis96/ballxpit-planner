#!/usr/bin/env python3
"""The game's window at any size, on any monitor, as the one frame the screen reading is written for.

Everything that reads or clicks the game (tools/harvest_aim.py, harvest_camera.py, harvest_model.py, helper/harvest.py,
pause.py) works in "canonical" pixels: the 2560 x 1509 capture of the maintainer's game monitor, the 2560 x 1440 game window
from y 69 down. The templates (data/ref), the calibrations (data/harvest-*.json) and every box were measured there and
stay as they are. A player's window is another size, so a View maps it, and the helper keeps three canonical layers:

  world   the 3D picture. The game's camera has a fixed VERTICAL field of view (25 degrees, BaseCamMgr.Start), so the
          picture scales with the window's height and a wider or narrower window only shows more or less at the
          sides. world = the window scaled by 1440 / height about its centre. Wider than 16:9: the sides are cut off
          (nothing aimed at is there); narrower: black at the sides (visible_box).
  ui      the 2D panels. Every canvas of the game has a PixelCanvasScaler: scaleFactor = PlayerPrefsMgr.sUIScale =
          max(1, floor(Screen.height / 360)) (RefreshUIScale, the float at 0x18288ACBC and Math.Floor at 0x18034A680
          of GameAssembly.dll, read 4 Dec 2026), a whole number: 4 at 1440 rows, 3 at 1080 and 1200, 2 at 720-1079, 6
          at 2160. So the panels do NOT scale with the window (at 1920 x 1200 they are 0.9 of their size against the
          picture), and each hangs on its anchor (RectTransform anchors in level1 / level2): the Harvest Clock and
          the sidebar top left, the resources top right, the prompts bottom right, dialogs and the pause menu at the
          centre, the main menu's rows top centre. ui = each panel's region scaled to 4 pixels a unit and put where
          a 2560 x 1440 window has it.
  menu    the same with the main menu's anchor (its rows overlap the dialogs' region).

A frame says which view it is in its own bytes: stamp() adds a PNG text chunk or a JPEG comment, so a frame kept in a
job folder or passed around as bytes reads the same everywhere. A frame without a stamp is a canonical capture (every
fixture, and the maintainer's PC before 4 Dec 2026): all three layers are the frame itself, untouched. So is a 2560 x 1440
window, but for the 69 black rows put above it.

Points: helper code gives and gets canonical (world) points; View.to_native / from_native turn them into the window's
own pixels (the agent adds the window's place on the desktop). ui_point turns a point of the ui or menu layer into a
world point. For a 2560 x 1440 window every one of these is the identity (with y 69 apart).
"""
import json
import math
import struct
import threading
import zlib

W, H = 2560, 1509           # the canonical capture
TOP = 69                    # the game window's first row in it
REF_W, REF_H = 2560, 1440   # the game window in it
UNIT = 4                    # its pixels per canvas unit (sUIScale there)
KEY = "bxpview"             # the PNG text chunk / JPEG comment that carries a View
MIN_W, MIN_H = 800, 600     # a window smaller than this is refused: the preview's dots are under a pixel

# The panels the helper reads or clicks, by where they hang. (name, canonical box, anchor x, anchor y): the ui layer's
# regions, checked in this order (a point in none of them is taken as the world's).
ZONES = [
    ("clock", (0, 69, 620, 330), 0.0, 0.0),          # the Harvest Clock panel: (10, -10) from the top left, 130 x 50
    ("sidebar", (0, 69, 300, 1509), 0.0, 0.0),       # VerticalLayoutGroup, upper right aligned, 55 a row from the top
    ("resources", (1940, 69, 2560, 200), 1.0, 0.0),
    ("prompts", (1960, 1220, 2560, 1509), 1.0, 1.0),
    ("centre", (620, 130, 1940, 1420), 0.5, 0.5),    # dialogs, the pause menu, the confirm
]
MENU_ZONE = ("menu", (620, 69, 1940, 1400), 0.5, 0.0)   # the main menu's rows (VerticalLayoutGroup from the top, centred)
# Render heights a fullscreen game can have that its window does not show (a lower resolution stretched over the whole
# monitor): tried only when Player.log's "UI Scale" is not the window's own (ui_heights)
COMMON_HEIGHTS = (720, 768, 800, 864, 900, 960, 1024, 1050, 1080, 1152, 1200, 1440, 1600, 1800, 2160)


def ui_scale(render_h):
    """sUIScale: the game's canvas scale, whole pixels per unit."""
    return max(1, int(math.floor(render_h / 360.0)))


class View:
    """The game window's client area, w x h pixels of the desktop. render_h: the height the game renders at when it is
    not h (a lower resolution stretched over the window by the display driver)."""

    def __init__(self, w, h, render_h=None):
        self.w, self.h = int(w), int(h)
        self.render_h = int(render_h or h)
        self.s = REF_H / self.h                                   # canonical px per window px (the picture)
        self.unit = ui_scale(self.render_h) * self.h / self.render_h  # window px per canvas unit (the panels)
        self.reference = (self.w, self.h) == (REF_W, REF_H) and self.unit == UNIT
        self.k = self.unit * self.s / UNIT                        # a panel's size against the picture, 1 at 1440 rows

    def __eq__(self, o):
        return isinstance(o, View) and (self.w, self.h, self.render_h) == (o.w, o.h, o.render_h)

    def __hash__(self):
        return hash((self.w, self.h, self.render_h))

    def __repr__(self):
        return f"View({self.w}x{self.h}" + (f", renders {self.render_h} rows" if self.render_h != self.h else "") + ")"

    @property
    def aspect(self):
        """PlayerPrefsMgr.sAspectRatio: Screen.height / Screen.width."""
        return self.h / self.w

    def to_dict(self):
        return {"w": self.w, "h": self.h, "render_h": self.render_h}

    # --- the picture: pixels of the window <-> canonical
    def from_native(self, x, y):
        """The canonical (world) point of the cursor on window pixel (x, y). The game aims along
        Camera.ViewportPointToRay(mouse / screen size): the same share of the window's width is the same ray; rows are
        taken at the pixel's centre (Unity counts them from the bottom, so a row's edge is half a pixel uncertain)."""
        if self.reference:
            return x, y + TOP
        return REF_W / 2 + (x - self.w / 2) * self.s, TOP + (y + 0.5) * self.s - 0.5

    def to_native_f(self, X, Y):
        if self.reference:
            return X, Y - TOP
        return (X - REF_W / 2) / self.s + self.w / 2, (Y - TOP + 0.5) / self.s - 0.5

    def to_native(self, X, Y):
        """The window pixel nearest a canonical (world) point."""
        x, y = self.to_native_f(X, Y)
        return int(math.floor(x + 0.5)), int(math.floor(y + 0.5))

    def inside(self, x, y):
        return 0 <= x < self.w and 0 <= y < self.h

    def neighbours(self, X, Y):
        """The four window pixels around a canonical point, as canonical points (at the reference: whole numbers)."""
        x, y = self.to_native_f(X, Y)
        return {self.from_native(math.floor(x) + i, math.floor(y) + j) for i in (0, 1) for j in (0, 1)}

    def visible_box(self):
        """The part of the canonical frame the window's picture covers (x0, y0, x1, y1)."""
        half = min(REF_W / 2, self.w * self.s / 2)
        return (int(math.ceil(REF_W / 2 - half)), TOP, int(math.floor(REF_W / 2 + half)), H)

    def safe_box(self, box):
        """harvest_aim.SAFE (a margin from the window's edges) for this view."""
        if self.reference:
            return box
        x0, _, x1, _ = self.visible_box()
        return (x0 + box[0], box[1], x1 - (REF_W - box[2]), box[3])

    # --- the panels
    def ui_native_f(self, X, Y, zone):
        """Window pixel (float) of a point of a panel: (X, Y) where a 2560 x 1440 window shows it."""
        _, _, ax, ay = zone
        return (ax * self.w + (X - ax * REF_W) / UNIT * self.unit,
                ay * self.h + (Y - TOP - ay * REF_H) / UNIT * self.unit)

    def ui_point(self, X, Y, menu=False):
        """The canonical (world) point of a point read off the ui (or menu) layer."""
        if self.reference:
            return X, Y
        z = MENU_ZONE if menu else zone_of(X, Y)
        if z is None:
            return X, Y
        x, y = self.ui_native_f(X, Y, z)
        return REF_W / 2 + (x - self.w / 2) * self.s, TOP + y * self.s

    def ui_box(self, box, menu=False):
        """Where a panel's canonical box is in the world layer: (x0, y0, x1, y1), whole pixels, the box's own zone the
        one its centre is in (the corner of the window it touches stays touched)."""
        if self.reference:
            return box
        z = MENU_ZONE if menu else zone_of((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        if z is None:
            return box
        (a, b), (c, d) = (self.ui_native_f(box[0], box[1], z), self.ui_native_f(box[2], box[3], z))
        return (int(math.floor(REF_W / 2 + (a - self.w / 2) * self.s)), int(math.floor(TOP + b * self.s)),
                int(math.ceil(REF_W / 2 + (c - self.w / 2) * self.s)), int(math.ceil(TOP + d * self.s)))

    def ui_native_box(self, box, pad=0):
        """A panel's canonical box as whole window pixels (x0, y0, x1, y1), cut to the window."""
        z = zone_of((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) or ZONES[-1]
        (a, b), (c, d) = (self.ui_native_f(box[0], box[1], z), self.ui_native_f(box[2], box[3], z))
        return (max(0, int(math.floor(a)) - pad), max(0, int(math.floor(b)) - pad),
                min(self.w, int(math.ceil(c)) + pad), min(self.h, int(math.ceil(d)) + pad))

    def refuse(self):
        """Why this window cannot be read, or None."""
        if self.w < MIN_W or self.h < MIN_H:
            return (f"the game window is {self.w} x {self.h}, smaller than {MIN_W} x {MIN_H}: the aim preview's dots "
                    "cannot be read. Make it larger")
        if self.w / self.h < 1.2:
            return f"the game window is {self.w} x {self.h}: taller than any shape the helper reads (4:3 to 32:9)"
        return None


REFERENCE = View(REF_W, REF_H)


def zone_of(X, Y):
    for z in ZONES:
        x0, y0, x1, y1 = z[1]
        if x0 <= X <= x1 and y0 <= Y <= y1:
            return z
    return None


# ------------------------------------------------------------------------------------------------ the current view

_TL = threading.local()


def current():
    """The view of the frame this thread decoded last (the reference before any)."""
    return getattr(_TL, "view", REFERENCE)


def set_current(view):
    _TL.view = view or REFERENCE
    return _TL.view


_UI_HEIGHT: dict = {}   # (w, h) -> the render height the panels were found at (a stretched window)


def remember_render_h(view):
    _UI_HEIGHT[(view.w, view.h)] = view.render_h


def forget_render_h(w, h):
    """The game draws this window size at its own resolution again."""
    _UI_HEIGHT.pop((int(w), int(h)), None)


def make_view(w, h):
    """The View of a w x h window (with the render height found for that size, if any)."""
    return View(w, h, _UI_HEIGHT.get((int(w), int(h))))


def ui_heights(w, h, logged_scale):
    """Render heights to try for a w x h window when the game's own log says sUIScale is logged_scale: [] when the
    window's height gives that scale (the normal case), else the common heights of that scale (largest first)."""
    if not logged_scale or ui_scale(h) == int(logged_scale):
        return []
    return [r for r in sorted(COMMON_HEIGHTS, reverse=True) if r != h and ui_scale(r) == int(logged_scale)]


def logged_ui_scale(text):
    """The last "UI Scale = N/..." of a Player.log, or None."""
    import re
    m = re.findall(r"^UI Scale = (\d+)/", text or "", re.M)
    return int(m[-1]) if m else None


# ------------------------------------------------------------------------------------------------ stamped frames

def stamp(data, view):
    """The image bytes (PNG or JPEG) with the view written into them; anything else is returned as it is."""
    txt = json.dumps(view.to_dict(), separators=(",", ":")).encode("ascii")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        body = b"tEXt" + KEY.encode("ascii") + b"\0" + txt
        chunk = struct.pack(">I", len(body) - 4) + body + struct.pack(">I", zlib.crc32(body) & 0xffffffff)
        return data[:33] + chunk + data[33:]            # after IHDR (8 + 25 bytes)
    if data[:2] == b"\xff\xd8":
        com = KEY.encode("ascii") + b"\0" + txt
        return data[:2] + b"\xff\xfe" + struct.pack(">H", len(com) + 2) + com + data[2:]
    return data


def view_of(im):
    """The View an opened PIL image carries, or None (a canonical capture)."""
    t = (getattr(im, "text", None) or {}).get(KEY) if im.format == "PNG" else None
    if t is None:
        c = im.info.get("comment")
        c = c.encode("latin-1") if isinstance(c, str) else c
        pre = KEY.encode("ascii") + b"\0"
        t = c[len(pre):].decode("ascii") if c and c.startswith(pre) else None
    if not t:
        return None
    d = json.loads(t)
    return View(d["w"], d["h"], _UI_HEIGHT.get((d["w"], d["h"]), d.get("render_h")))


class Frame:
    """A decoded frame: its view and its canonical layers (int16 RGB arrays, 1509 x 2560 x 3), made when asked for."""

    def __init__(self, rgb, view=None):
        self.rgb, self.view = rgb, view    # view None: rgb is the canonical capture itself
        self._layers = {}

    def with_view(self, view):
        return Frame(self.rgb, view)

    @property
    def world(self):
        return self._layer("world", lambda: world_layer(self.rgb, self.view))

    @property
    def ui(self):
        return self._layer("ui", lambda: ui_layer(self.rgb, self.view, ZONES[::-1]))

    @property
    def menu(self):
        return self._layer("menu", lambda: ui_layer(self.rgb, self.view, [MENU_ZONE]))

    def grey(self, layer):
        import numpy as np
        return self._layer("grey-" + layer,
                           lambda: np.asarray(getattr(self, layer), dtype=float) @ [0.299, 0.587, 0.114])

    def _layer(self, name, make):
        if self.view is None and not name.startswith("grey"):
            return self.rgb
        key = "world" if self.view is not None and self.view.reference and name in ("ui", "menu") else name
        if key != name:
            return self.world
        if name not in self._layers:
            self._layers[name] = make()
        return self._layers[name]


    def drop_layers(self):
        """Free the layers (made again when asked for): an older frame kept only for its pixels."""
        self._layers = {}


def decode(data):
    """Image bytes or a path -> Frame (its view set as this thread's current view)."""
    import io
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(bytes(data)) if isinstance(data, (bytes, bytearray)) else data)
    v = view_of(im)
    f = Frame(np.asarray(im.convert("RGB")), v)
    if v is not None and f.rgb.shape[:2] != (v.h, v.w):
        raise ValueError(f"a frame stamped {v} is {f.rgb.shape[1]} x {f.rgb.shape[0]}")
    set_current(v)
    return f


def _resample(rgb, box, size):
    """box (x0, y0, x1, y1, floats, window pixels with their edges at whole numbers) of rgb -> size (w, h): Lanczos up
    (sharp dots), an area-like Lanczos down (PIL's, with the support scaled), outside the window black."""
    import numpy as np
    from PIL import Image
    h, w = rgb.shape[:2]
    out = np.zeros((size[1], size[0], 3), np.uint8)
    x0, y0, x1, y1 = box
    sx, sy = (x1 - x0) / size[0], (y1 - y0) / size[1]    # window px per output px
    # the output pixels wholly inside the window
    ox0 = max(0, int(math.ceil((0 - x0) / sx - 1e-9)))
    oy0 = max(0, int(math.ceil((0 - y0) / sy - 1e-9)))
    ox1 = min(size[0], int(math.floor((w - x0) / sx + 1e-9)))
    oy1 = min(size[1], int(math.floor((h - y0) / sy + 1e-9)))
    if ox1 <= ox0 or oy1 <= oy0:
        return out
    b = (max(0.0, x0 + ox0 * sx), max(0.0, y0 + oy0 * sy), min(float(w), x0 + ox1 * sx), min(float(h), y0 + oy1 * sy))
    im = Image.fromarray(np.asarray(rgb, np.uint8)).resize((ox1 - ox0, oy1 - oy0), Image.Resampling.BICUBIC, box=b)
    out[oy0:oy1, ox0:ox1] = np.asarray(im)
    return out


def world_layer(rgb, view):
    """The picture as a canonical capture (1509 x 2560 x 3)."""
    import numpy as np
    out = np.zeros((H, W, 3), np.int16)
    if view.reference:
        out[TOP:] = rgb
        return out
    half_w, half_h = REF_W / 2 / view.s, REF_H / 2 / view.s   # = h / 2
    box = (view.w / 2 - half_w, view.h / 2 - half_h, view.w / 2 + half_w, view.h / 2 + half_h)
    out[TOP:] = _resample(rgb, box, (REF_W, REF_H))
    return out


def ui_layer(rgb, view, zones):
    """The panels as a canonical capture: each zone's region of the window, 4 px a unit, where the reference has it (a
    later zone is drawn over an earlier one); black elsewhere."""
    import numpy as np
    if view.reference:
        return world_layer(rgb, view)
    out = np.zeros((H, W, 3), np.int16)
    for z in zones:
        x0, y0, x1, y1 = z[1]
        a, b = view.ui_native_f(x0, y0, z)
        c, d = view.ui_native_f(x1, y1, z)
        out[y0:y1, x0:x1] = _resample(rgb, (a, b, c, d), (x1 - x0, y1 - y0))
    return out
