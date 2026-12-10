"""A small panel on top of the game while the helper works: what it is doing, how far it is, how long is left, and that
the player should leave the mouse and keyboard alone; green when it is done (4 Dec 2026).

It can never be in the way: it takes no clicks and no focus (the helper's clicks and the game's hover go through it), and
Windows is asked to leave it out of every screen capture (SetWindowDisplayAffinity WDA_EXCLUDEFROMCAPTURE). That did not
hold for the job agent's capture on the game PC (a black box over the pause menu's title, job 20261204-154913), so it also
goes off the screen while the helper takes a picture (helper/capturegate.py): what the helper reads is the game alone. Windows before 10 version 2004 cannot do that: there it is not shown. It is off the
screen while the workers run ("Harvesting"): a window on top of the game changes how its frames reach the screen, and
the workers' path depends on the frame times.

Panel decides what it shows and draws it (Pillow, our own art; tested on any system); Win32Overlay puts it on the screen,
on the game's monitor (the game's window found by its process), in per-monitor DPI pixels: until 9 Dec its window was
created DPI-unaware and the process turned system-aware at its first capture, a mix Windows scales and moves on a monitor at
125 or 150 %. While a job runs, helper/overlaywatch.py checks where it stands and, every 30 s, reads its pixels back from
the screen (Win32Overlay.proof) to prove the player can see it.
"""
import ctypes
import math
import os
import sys
import threading
import time

from . import capturegate, overlaywatch, steps

W, H = 590, 132          # at 100 % display scale
POLL = 0.5               # s between looks for a job while none runs
FRAME = 0.12             # s between pictures while one runs
DONE_SECS, FAILED_SECS = 8, 20
PROOF_FIRST, PROOF_EVERY = 1.0, 30.0   # s: the first proof that the panel is on the screen, then one every 30 s
HIDDEN = ("harvest", "presearch", "wait")  # activities it stays off the screen for (the last two: he plays meanwhile)
INK, PANEL, EDGE, BONE, DIM = (14, 20, 25), (30, 42, 51), (169, 134, 44), (233, 237, 232), (150, 164, 170)
GOLD, RED, GREEN, WOOD = (217, 180, 74), (200, 55, 45), (94, 140, 74), (132, 92, 58)
FONTS = ("bahnschrift.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf")


def countdown(left):
    """The number the panel counts down: seconds under a minute, m:ss above."""
    s = max(0, int(math.ceil(left)))
    return f"{s}" if s < 60 else f"{s // 60}:{s % 60:02d}"


def next_words(plan, n, of):
    """What comes after step n (from 1) of the plan, in words: never a step number (4 Dec 2026)."""
    if not n:
        return ""
    if n >= of or n >= len(plan or ()):
        return "Last step"
    return f"Next: {plan[n]['text']}"


def stays_up(j, step):
    """The panel stays on the screen through `step` although it is one it hides for: the workers' run ("harvest") at a
    fixed frame time (helper/fixeddt.py; the job's fixed_choice), where the frames the PC draws no longer change the
    workers' path, so a window over the game changes nothing (4 Dec: it went off for the Fast harvest's flight)."""
    return step == "harvest" and j is not None and bool(getattr(j, "fixed_choice", None))


RISE_PER_SEC = 0.5   # the most the countdown climbs in a real second when the job's end moves later
RISE_MAX = 3.0       # and never more than this at once (a panel not drawn for a while)
FALL_TAU = 1.0       # real seconds: an earlier end is reached smoothly, the gap closing at gap / FALL_TAU a second
FALL_MAX = 10.0      # but never faster than this many extra seconds a second: a fast count, never a jump
SNAP_SECS = 0.3      # closer than this: taken as it is


class Panel:
    """What the panel shows at a moment, from the helper's current job."""

    def __init__(self, game, clock=time.time):
        self.game, self.clock = game, clock
        # (job, when it should be done, when that was worked out): the countdown runs evenly between corrections
        self.ends = (None, 0.0, 0.0)

    def left(self, j, estimate, slack=4):
        """Seconds the countdown shows. The estimate moves at every step; the shown number only ever counts down smoothly
        (5 Dec 17:3x: "1:30, then 30 s, then 1:20, then 6 minutes" through one flight). An earlier end is
        reached by counting faster (at most FALL_MAX extra seconds a second); a later one, once it is more than slack
        seconds out (0.5 while it follows the game's clock), by climbing at most RISE_PER_SEC a second and RISE_MAX at
        once. A new job starts from its own estimate."""
        if estimate is None:
            return None
        now = self.clock()
        job, end, then = self.ends
        target = now + max(0.0, estimate)
        if job is not j:
            end = target
        else:
            dt = max(0.0, now - then)
            gap = end - target
            if 0 < gap <= SNAP_SECS:
                end = target
            elif gap > 0:
                end -= min(gap, dt * min(FALL_MAX, max(1.0, gap / FALL_TAU)))
            elif -gap > slack:
                end = min(target, end + min(dt * (1 + RISE_PER_SEC), dt + RISE_MAX))
        self.ends = (j, end, now)
        return max(0.0, end - now)

    def state(self):
        """None (nothing on the screen) or {"kind": running|done|failed, "step", "title", "line", "note", "frac"}."""
        j = self.game.current
        if j is None or getattr(j, "kind", None) not in steps.PLANS:
            return None
        if j.status == "running" and getattr(j, "stopping", None):   # failed, tidying up: said at once
            bad = j.failed_step()
            return {"kind": "failed", "step": "failed", "title": "Stopped",
                    "line": (f"At: {bad}. " if bad else "") + "The website says why",
                    "note": "Finishing up: hands off a few seconds more", "frac": 0.0}
        if j.status == "running":
            now = j.now_json()
            if not now or (now["id"] in HIDDEN and not stays_up(j, now["id"])):
                return None
            n, of = now["n"], now["of"]
            # the game's own harvest clock (helper/harvest.py ClockFollow): followed both ways, smoothly
            left = self.left(j, now["left"], slack=0.5 if getattr(j, "clock_live", False) and now["id"] == "harvest" else 4)
            # fraction by time, so the bar moves evenly (from the shown number, so it never jumps either)
            total = sum(s["secs"] for s in j.plan) or 1
            frac = 0.0 if left is None else min(1.0, max(0.02, 1 - left / total))
            # a run that harvests goes off the screen at the launch: say so before it does (not at a fixed frame time)
            soon = now["id"] == "launch" and not stays_up(j, "harvest")
            return {"kind": "running", "step": now["id"], "title": now["text"],
                    "line": "This panel hides while your workers run" if soon else next_words(j.plan, n, of),
                    "note": "Hands off the mouse and keyboard", "frac": frac,
                    "count": countdown(left) if left else "", "unit": "left" if left and left >= 60 else "seconds left"}
        age = self.clock() - (j.finished or 0)
        if j.status == "done" and age < DONE_SECS:
            return {"kind": "done", "step": "done", "title": "Done", "line": "You can use the mouse and keyboard again",
                    "note": "", "frac": 1.0}
        if j.status == "failed" and age < FAILED_SECS:
            bad = next((s["name"] for s in reversed(j.steps) if not s.get("ok")), "")
            return {"kind": "failed", "step": "failed", "title": "Stopped",
                    "line": (f"At: {bad}. " if bad else "") + "The website says why",
                    "note": "You can use the mouse and keyboard again", "frac": 0.0}
        return None


# --- the pictures, each in a 100 x 100 square, t in seconds
def _ball(d, x, y, r, col=RED):
    d.ellipse([x - r, y - r, x + r, y + r], fill=col)
    d.ellipse([x - r * 0.55, y - r * 0.6, x - r * 0.05, y - r * 0.1], fill=(240, 180, 166))


def _block(d, x, y, s, col=GOLD):
    d.rounded_rectangle([x, y, x + s, y + s], 3, fill=col)
    d.rectangle([x, y + s * 0.68, x + s, y + s - 2], fill=tuple(int(c * 0.75) for c in col))


def _launcher(d, x, y=88):
    d.polygon([(x - 15, y), (x + 15, y), (x, y - 27)], fill=GREEN)


def _wave(t, period):
    """0..1..0 smoothly."""
    return 0.5 - 0.5 * math.cos(2 * math.pi * t / period)


def art(d, step, t):
    if step in ("layout", "restore"):            # blocks trading places
        p = _wave(t, 1.8)
        for i, col in enumerate((GOLD, GREEN, RED)):
            a = (i / 3 + (p if step == "layout" else -p) / 3) * 2 * math.pi
            _block(d, 50 + 27 * math.cos(a) - 13, 48 + 25 * math.sin(a) - 13, 26, col)
    elif step == "wait":                         # the harvest clock fills while the wheat grows
        p = (t % 4.0) / 4.0
        d.arc([10, 10, 90, 90], 0, 360, fill=(60, 78, 90), width=9)
        d.arc([10, 10, 90, 90], -90, -90 + 360 * p, fill=GOLD, width=9)
        h = 8 + 26 * min(1.0, p / 0.8)
        for x in (38, 50, 62):
            d.line([x, 66, x, 66 - h], fill=GREEN, width=4)
            d.ellipse([x - 4, 66 - h - 7, x + 4, 66 - h + 1], fill=GOLD)
    elif step in ("search", "presearch"):        # a lens over the blocks
        for x, y, col in ((14, 16, GOLD), (54, 16, GREEN), (14, 56, RED), (54, 56, GOLD)):
            _block(d, x, y, 28, col)
        x, y = 48 + 20 * math.cos(t * 1.6), 46 + 18 * math.sin(t * 2.1)
        d.line([x + 14, y + 14, x + 30, y + 30], fill=BONE, width=7)
        d.ellipse([x - 19, y - 19, x + 19, y + 19], outline=BONE, width=5)
    elif step == "position":                     # the character walks to the spot
        x = 20 + 52 * min(1.0, (t % 2.2) / 1.6)
        d.line([8, 88, 92, 88], fill=DIM, width=3)
        y = 34 + 7 * _wave(t, 1)
        d.line([72 - 13, 88, 72 + 13, 88], fill=GOLD, width=6)
        d.polygon([(72 - 12, y), (72 + 12, y), (72, y + 18)], fill=GOLD)
        _launcher(d, x, 85 - 4 * abs(math.sin(t * 9)) * (x < 72))
    elif step == "aim":                          # the aim line sweeps onto the block
        a = math.radians(50 + 22 * math.sin(t * 3) * max(0.0, 1 - (t % 4) / 3))
        _block(d, 62, 8, 30)
        for k in range(1, 6):
            x, y = 30 + 10 * k * math.cos(a), 60 - 10 * k * math.sin(a)
            d.ellipse([x - 3.2, y - 3.2, x + 3.2, y + 3.2], fill=BONE)
        _launcher(d, 30)
    elif step == "launch":                       # off it goes
        p = (t % 1.1) / 1.1
        _block(d, 62, 8, 30)
        for k in (3, 2, 1):  # its trail
            q, r = max(0.0, p - 0.12 * k), 9 - 2 * k
            x, y = 30 + 32 * q, 58 - 34 * q
            d.ellipse([x - r, y - r, x + r, y + r], fill=tuple(int(c * (0.8 - 0.17 * k)) for c in RED))
        _ball(d, 30 + 32 * p, 58 - 34 * p, 10)
        _launcher(d, 30)
    elif step == "harvest":                      # bouncing
        x, y = 14 + 72 * _wave(t, 1.3), 20 + 56 * _wave(t, 0.9)
        _block(d, 4, 6, 18)
        _block(d, 78, 70, 18, GREEN)
        _ball(d, x, y, 9)
    elif step == "read":                         # what came in, counted up
        for k, col in enumerate((GOLD, WOOD, GREEN)):
            w = 58 * min(1.0, max(0.0, (t % 2.4) - 0.35 * k) / 0.8)
            d.ellipse([10, 16 + 26 * k, 28, 34 + 26 * k], fill=col)
            d.rounded_rectangle([34, 20 + 26 * k, 36 + w, 30 + 26 * k], 4, fill=col)
    elif step in ("save", "backup"):             # a copy slides off the save
        p = _wave(t, 2.0) * 16
        for dx, col in (((p, DIM), (0, GOLD)) if step == "backup" else ((0, GOLD),)):
            x, y = 24 + dx, 24 + dx * 0.6
            d.rounded_rectangle([x, y, x + 48, y + 52], 5, fill=col)
            d.rectangle([x + 10, y, x + 38, y + 17], fill=INK)
            d.rectangle([x + 8, y + 28, x + 40, y + 52], fill=BONE)
            if step == "save":
                d.rectangle([x + 13, y + 34, x + 13 + 22 * _wave(t, 1.4), y + 39], fill=GREEN)
    elif step == "close":                        # the window folds away
        p = 1 - 0.75 * _wave(t, 2.0)
        d.rounded_rectangle([50 - 36 * p, 50 - 28 * p, 50 + 36 * p, 50 + 28 * p], 5, fill=DIM)
        d.rectangle([50 - 36 * p + 3, 50 - 28 * p + 9 * p, 50 + 36 * p - 3, 50 + 28 * p - 3], fill=INK)
    elif step in ("start", "load"):              # play, with a ring filling
        d.arc([14, 14, 86, 86], 0, 360, fill=(60, 78, 90), width=8)
        d.arc([14, 14, 86, 86], (t * 200) % 360, (t * 200) % 360 + 100, fill=GOLD, width=8)
        d.polygon([(42, 34), (42, 66), (68, 50)], fill=BONE)
    elif step == "view":                         # the frame closes in on the town
        m = 10 + 12 * _wave(t, 2.0)
        for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            x, y = (m if sx > 0 else 100 - m), (m if sy > 0 else 100 - m)
            d.line([x, y, x + 18 * sx, y], fill=BONE, width=5)
            d.line([x, y, x, y + 18 * sy], fill=BONE, width=5)
        _block(d, 38, 38, 24)
    elif step == "done":
        d.ellipse([10, 10, 90, 90], fill=GREEN)
        p = min(1.0, t / 0.4)
        d.line([30, 52, 30 + 14 * p, 52 + 14 * p], fill=BONE, width=9)
        if p >= 1:
            d.line([44, 66, 71, 36], fill=BONE, width=9)
    elif step == "failed":
        d.ellipse([10, 10, 90, 90], fill=RED)
        d.line([35, 35, 65, 65], fill=BONE, width=9)
        d.line([65, 35, 35, 65], fill=BONE, width=9)


def font(size):
    from PIL import ImageFont
    for name in FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def fit(d, text, size, width):
    """`text` with a font that makes it fit `width` (a little smaller first, then cut with ...)."""
    f = font(size)
    while size > 12 and d.textlength(text, font=f) > width:
        size -= 1
        f = font(size)
    while len(text) > 4 and d.textlength(text, font=f) > width:
        text = text[:-4].rstrip() + "..."
    return text, f


_base = (None, None)  # the last panel without its picture: (what it says, image)


def draw(st, t, scale=1.0):
    """The panel as an RGBA picture (PIL) at `scale`, t seconds into its current activity."""
    global _base
    from PIL import Image, ImageDraw
    key = (tuple(sorted(st.items())), scale)
    if _base[0] != key:  # the words change every few seconds, the picture ten times a second
        _base = (key, _panel(st, scale))
    im = _base[1].copy()
    pic = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    art(_Scaled(ImageDraw.Draw(pic)), st["step"], t)
    side = int(round(100 * scale))
    im.alpha_composite(pic.resize((side, side), Image.LANCZOS), (int(round(14 * scale)), int(round(16 * scale))))
    return im


class _Scaled:
    """art() draws in a 100 x 100 square; this draws it twice as large."""

    def __init__(self, d):
        self.d = d

    def __getattr__(self, name):
        f = getattr(self.d, name)

        def call(xy, *a, **k):
            flat = [2 * v for p in xy for v in (p if isinstance(p, tuple) else (p,))]
            if "width" in k:
                k["width"] *= 2
            if name == "rounded_rectangle":  # its radius
                a = [2 * v for v in a]
            return f(flat, *a, **k)
        return call


def _panel(st, scale):
    """The panel without its picture."""
    from PIL import Image, ImageDraw
    z = 2 * scale if scale < 1.5 else scale  # drawn larger and scaled down: smooth edges
    s = lambda v: int(round(v * z))  # noqa: E731
    im = Image.new("RGBA", (s(W), s(H)), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    edge = {"done": GREEN, "failed": RED}.get(st["kind"], EDGE)
    d.rounded_rectangle([0, 0, s(W) - 1, s(H) - 1], s(14), fill=INK + (245,), outline=edge + (255,), width=s(2))
    d.rounded_rectangle([s(14), s(16), s(114), s(116)], s(10), fill=PANEL + (255,))
    x, width = s(130), s(W - 130 - 18)
    if st.get("count"):
        f = font(s(40))
        tw = d.textlength(st["count"], font=f)
        cx = s(W - 18 - 46)
        d.text((cx - tw / 2, s(12)), st["count"], font=f, fill=GOLD)
        f = font(s(12))
        d.text((cx - d.textlength(st["unit"], font=f) / 2, s(64)), st["unit"], font=f, fill=DIM)
        width -= s(102)
    text, f = fit(d, st["title"], s(23), width)
    d.text((x, s(16)), text, font=f, fill=BONE)
    text, f = fit(d, st["line"], s(15), width)
    d.text((x, s(48)), text, font=f, fill=GOLD if st["kind"] == "running" else BONE)
    if st["note"]:
        text, f = fit(d, st["note"], s(15), width)
        d.text((x, s(72)), text, font=f, fill=DIM if st["kind"] == "failed" else BONE)
    width = s(W - 130 - 18)
    d.rounded_rectangle([x, s(102), x + width, s(110)], s(4), fill=PANEL)
    if st["frac"] > 0:
        d.rounded_rectangle([x, s(102), x + max(s(8), int(width * st["frac"])), s(110)], s(4),
                            fill=GREEN if st["kind"] == "done" else GOLD)
    return im.resize((int(round(W * scale)), int(round(H * scale))), Image.LANCZOS)


class Overlay:
    """Watches the helper's jobs and shows the panel (start(): its own thread)."""

    def __init__(self, game, cfg, backend=None, clock=time.time, cfg_path=None, gate=None):
        self.game, self.cfg, self.clock, self.cfg_path = game, cfg, clock, cfg_path
        self.gate = gate or capturegate.Gate()   # start() uses the helper's own (capturegate.GATE)
        self.available = True          # False once this PC turned out unable to show it
        self.panel = Panel(game, clock)
        self.backend = backend
        self.key, self.since = None, 0.0
        self.said = None
        self.gone = threading.Event()  # the panel is off the screen
        self.gone.set()
        self.watch = None              # overlaywatch.Watch of the job running now (Windows: a read-only look)
        self.look = None               # its look (overlaywatch.Win32Look; tests give their own)

    @property
    def on(self):
        return self.cfg.get("overlay", True) is not False

    def set(self, on):
        """The website's and the tray menu's switch (config.json "overlay")."""
        self.cfg["overlay"] = bool(on)
        if self.cfg_path:
            try:
                from . import config
                config.set_value("overlay", bool(on), self.cfg_path)
            except OSError as e:
                print(f"overlay: setting not saved ({e})", file=sys.stderr)

    def expected(self, j):
        """(should the panel be on the screen now, the step, why it is off on purpose): overlaywatch's yardstick."""
        if not self.on:
            return False, None, "switched off"
        if j is None or getattr(j, "status", None) != "running":
            return False, None, "no job"
        now = j.now_json()
        if not now:
            return False, None, "no step yet"
        if now["id"] in HIDDEN and not stays_up(j, now["id"]):
            return False, now["id"], "a step it hides for"
        if self.gate.held():
            return False, now["id"], "a capture"
        return True, now["id"], None

    def watching(self):
        """Start the read-only watch with a job, end it (its summary into the job's result) when the job ends."""
        j = self.game.current
        w = self.watch
        if w is not None and (w.job is not j or getattr(j, "status", None) != "running"):
            self.watch = None
            w.stop()
        if self.watch is None and j is not None and getattr(j, "status", None) == "running" and self.on \
                and getattr(j, "kind", None) in steps.PLANS:
            if self.look is None:
                if sys.platform != "win32":
                    return
                self.look = overlaywatch.Win32Look()
            self.watch = overlaywatch.Watch(j, lambda: self.expected(j), self.look).start()

    def step(self):
        """Bring the screen up to date; seconds until the next look."""
        try:
            self.watching()
        except Exception as e:  # a report, never in the way
            print(f"overlay watch: {type(e).__name__}: {e}", file=sys.stderr)
        st = self.panel.state() if self.on else None
        if st is None:
            self.key = None
            self.backend.hide()
            self.gone.set()
            j = self.game.current
            busy = j is not None and getattr(j, "status", None) == "running"
            return FRAME if busy and self.on else POLL
        key = (st["kind"], st["step"])
        if key != self.key:
            if st["kind"] != "running" and self.said is not self.game.current:  # its end is sounded once
                self.said = self.game.current
                self.backend.chime(st["kind"])
            self.key, self.since = key, self.clock()
        im = draw(st, self.clock() - self.since, self.backend.scale())
        with self.gate.lock:  # never on the screen while the helper takes a picture (helper/capturegate.py)
            if self.gate.held():
                self.backend.hide()
                self.gone.set()
                return FRAME
            self.gone.clear()
            self.backend.show(im)
            self.prove(im, st)
        return FRAME

    def prove(self, im, st):
        """The watch's proof that the player can see the panel (Win32Overlay.proof): PROOF_FIRST s after a job's watch
        began, then every PROOF_EVERY s, while the panel is up for a running job. Never in the workers' run, never while a
        screen copy or a recording is under way (capturegate.Gate.quiet: they would catch the panel let in for its two
        frames); called under the capture gate's lock, so none can begin meanwhile."""
        w = self.watch
        proof = getattr(self.backend, "proof", None)
        if w is None or proof is None or st.get("kind") != "running" or st.get("step") == "harvest":
            return
        if not self.gate.quiet():   # a screen copy or a recording under way: it would catch the panel let in; later
            return
        now = time.monotonic()
        if w.proof_t is None:
            w.proof_t = now + PROOF_FIRST - PROOF_EVERY
        if now - w.proof_t < PROOF_EVERY:
            return
        w.proof_t = now
        try:
            res = proof(im)
        except Exception as e:   # a report, never in the way
            res = {"error": f"{type(e).__name__}: {e}"}
        res["step"] = st.get("step")
        w.proof(res)

    def begins(self, step):
        """Job.listener: a job begins `step`. Before one the panel stays off for, the job waits until it is off."""
        if step in HIDDEN and not stays_up(self.game.current, step):
            self.gone.wait(1.0)

    def run(self):
        while True:
            try:
                wait = self.step()
            except Exception as e:  # the panel must never disturb a job
                print(f"overlay: {type(e).__name__}: {e}", file=sys.stderr)
                wait = 30
                try:
                    self.backend.hide()
                    self.gone.set()   # only once it is really off: a capture must not take it for gone
                except Exception:
                    pass
            if self.backend.pump(wait) is False:
                return

    def start(self):
        def go():
            try:
                self.backend = self.backend or Win32Overlay()  # its window belongs to this thread
                self.gate = capturegate.GATE   # the agent's captures wait until the panel is off the screen
                self.gate.gone = self.gone
                from .jobs import Job
                Job.listener = self.begins
                try:
                    self.run()
                finally:  # the thread's window ends with it: no capture waits for it again
                    self.gone.set()
            except Exception as e:
                self.available = False
                print(f"overlay: not on this PC ({type(e).__name__}: {e})", file=sys.stderr)
        threading.Thread(target=go, name="overlay", daemon=True).start()
        return self


def compare(im, got, tol=40):
    """The panel's picture `im` (RGBA) against `got`, what the screen shows where it stands (RGB, the same size):
    {"match": share of im's opaque pixels shown within `tol` levels in every channel, "dark": share of got's pixels
    there that are near black}. Pillow only."""
    from PIL import ImageChops
    a = im.getchannel("A").point(lambda v: 255 if v == 255 else 0)
    n = a.histogram()[255]
    if not n:
        return {"match": None, "dark": None}
    d = ImageChops.difference(im.convert("RGB"), got).split()
    worst = ImageChops.lighter(ImageChops.lighter(d[0], d[1]), d[2])
    close = ImageChops.multiply(worst.point(lambda v: 255 if v <= tol else 0), a)
    dark = ImageChops.multiply(got.convert("L").point(lambda v: 255 if v < 16 else 0), a)
    return {"match": round(close.histogram()[255] / n, 3), "dark": round(dark.histogram()[255] / n, 3)}


class Win32Overlay:
    """A layered, click-through, never focused, always on top window that screen captures leave out.

    The panel test (helper/paneltest.py) changes one of these at a time: exclude=False lets screen captures see it,
    layered=False makes it a plain window that paints itself, opaque=True draws it without see-through pixels,
    dpi_aware=False creates it DPI-unaware as helpers before 0.2.93 did, where="main" puts it in the middle of the main
    monitor instead of the top centre of the game."""
    where, layered, opaque, dpi_aware, _im = "game", True, False, True, None   # as the helper's own panel (tests make one without __init__)

    def __init__(self, cls_name="BxpHelperOverlay", exclude=None, layered=True, opaque=False, dpi_aware=True,
                 where="game"):
        from ctypes import wintypes as w
        self.w = w
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)
        g = self.g = ctypes.WinDLL("gdi32", use_last_error=True)
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)

        class BLEND(ctypes.Structure):
            _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte),
                        ("fmt", ctypes.c_ubyte)]

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD),
                        ("biBitCount", w.WORD), ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                        ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD),
                        ("biClrImportant", w.DWORD)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]
        self.BLEND, self.BMI, self.MONITORINFO = BLEND, BITMAPINFOHEADER, MONITORINFO
        self.WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", w.UINT), ("lpfnWndProc", self.WNDPROC), ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HANDLE),
                        ("hCursor", w.HANDLE), ("hbrBackground", w.HANDLE), ("lpszMenuName", w.LPCWSTR),
                        ("lpszClassName", w.LPCWSTR)]
        P = ctypes.POINTER
        for dll, name, res, args in (
                (k, "GetModuleHandleW", w.HMODULE, [w.LPCWSTR]),
                (u, "RegisterClassW", w.ATOM, [P(WNDCLASSW)]),
                (u, "CreateWindowExW", w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4
                 + [w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]),
                (u, "DefWindowProcW", ctypes.c_ssize_t, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
                (u, "SetWindowDisplayAffinity", w.BOOL, [w.HWND, w.DWORD]),
                (u, "GetWindowDisplayAffinity", w.BOOL, [w.HWND, P(w.DWORD)]), (u, "DestroyWindow", w.BOOL, [w.HWND]),
                (u, "ShowWindow", w.BOOL, [w.HWND, ctypes.c_int]),
                (u, "SetWindowPos", w.BOOL, [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]),
                (u, "UpdateLayeredWindow", w.BOOL, [w.HWND, w.HDC, P(w.POINT), P(w.SIZE), w.HDC, P(w.POINT),
                                                    w.COLORREF, P(BLEND), w.DWORD]),
                (u, "GetDC", w.HDC, [w.HWND]), (u, "ReleaseDC", ctypes.c_int, [w.HWND, w.HDC]),
                (u, "PeekMessageW", w.BOOL, [P(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]),
                (u, "DispatchMessageW", ctypes.c_ssize_t, [P(w.MSG)]),
                (u, "MsgWaitForMultipleObjects", w.DWORD, [w.DWORD, w.LPVOID, w.BOOL, w.DWORD, w.DWORD]),
                (u, "FindWindowW", w.HWND, [w.LPCWSTR, w.LPCWSTR]),
                (u, "MonitorFromWindow", w.HANDLE, [w.HWND, w.DWORD]),
                (u, "GetMonitorInfoW", w.BOOL, [w.HANDLE, P(MONITORINFO)]),
                (u, "MessageBeep", w.BOOL, [w.UINT]),
                (g, "CreateCompatibleDC", w.HDC, [w.HDC]), (g, "DeleteDC", w.BOOL, [w.HDC]),
                (g, "CreateDIBSection", w.HANDLE, [w.HDC, P(BITMAPINFOHEADER), w.UINT, P(ctypes.c_void_p), w.HANDLE,
                                                   w.DWORD]),
                (g, "SelectObject", w.HANDLE, [w.HDC, w.HANDLE]), (g, "DeleteObject", w.BOOL, [w.HANDLE]),
                (g, "BitBlt", w.BOOL, [w.HDC] + [ctypes.c_int] * 4 + [w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD]),
                (u, "GetWindowRect", w.BOOL, [w.HWND, P(w.RECT)]),
                (u, "ValidateRect", w.BOOL, [w.HWND, w.LPVOID]),
                (u, "UnregisterClassW", w.BOOL, [w.LPCWSTR, w.HINSTANCE]),
                (g, "SetDIBitsToDevice", ctypes.c_int, [w.HDC] + [ctypes.c_int] * 4 + [ctypes.c_int] * 2
                 + [w.UINT, w.UINT, ctypes.c_char_p, P(BITMAPINFOHEADER), w.UINT])):
            f = getattr(dll, name)
            f.restype, f.argtypes = res, args
        try:
            self.dwm_flush = ctypes.WinDLL("dwmapi").DwmFlush
        except (OSError, AttributeError):
            self.dwm_flush = None
        # The panel's window and every rectangle it reads in the screen's own pixels (per-monitor DPI aware): created
        # DPI-unaware (the helper's process is, until its first window capture calls SetProcessDPIAware), the window
        # was one Windows scales and moves on a monitor at 125 or 150 %, in a process whose other threads count in
        # physical pixels. This thread is the panel's alone.
        self.desk = overlaywatch.Desk()
        self.layered, self.opaque, self.where, self.dpi_aware = layered, opaque, where, dpi_aware
        self._im = None   # the picture a plain (not layered) window paints
        if self.desk.set_ctx is not None:
            if not dpi_aware:   # the window as helpers before 0.2.93 made it; this thread counts in pixels again after
                self.desk.set_ctx(ctypes.c_void_p(-1))
            else:
                self.desk.set_ctx(ctypes.c_void_p(-4)) or self.desk.set_ctx(ctypes.c_void_p(-3))
        self.proc = self.WNDPROC(self._wndproc)
        cls = WNDCLASSW()
        cls.lpfnWndProc, cls.hInstance, cls.lpszClassName = self.proc, k.GetModuleHandleW(None), cls_name
        self.cls_name, self.hinst = cls_name, cls.hInstance
        if not u.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        # layered, click-through, no taskbar button, on top, never activated; a popup without a frame
        style = (0x80000 if layered else 0) | 0x20 | 0x80 | 0x8 | 0x08000000
        self.hwnd = u.CreateWindowExW(style, cls.lpszClassName, "BALL x PIT helper status", 0x80000000, 0, 0, 10, 10,
                                      None, None, cls.hInstance, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        if not dpi_aware and self.desk.set_ctx is not None:
            self.desk.set_ctx(ctypes.c_void_p(-4)) or self.desk.set_ctx(ctypes.c_void_p(-3))
        exclude = not os.environ.get("BXP_OVERLAY_CAPTURE") if exclude is None else exclude
        if exclude:
            # before Windows 10 version 2004 (build 19041) the flag paints the window black in captures instead
            got = w.DWORD(0)
            if not (sys.getwindowsversion().build >= 19041 and u.SetWindowDisplayAffinity(self.hwnd, 0x11)
                    and u.GetWindowDisplayAffinity(self.hwnd, ctypes.byref(got)) and got.value == 0x11):
                u.DestroyWindow(self.hwnd)
                raise OSError("this Windows cannot keep the panel out of screen captures")
        self.shown, self.raised = False, 0.0
        self.excluded = bool(exclude)
        self.leaky = False   # a proof could not leave it out of captures again
        self._game, self._game_at = None, -1e9
        print(f"overlay: ready (DPI awareness {self.desk.thread_dpi()})", file=sys.stderr, flush=True)

    def _wndproc(self, h, m, a, b):
        if not self.layered and m == 0x14:    # WM_ERASEBKGND: paint() covers it all
            return 1
        if not self.layered and m == 0x0F:    # WM_PAINT
            self.paint()
            self.u.ValidateRect(h, None)
            return 0
        return self.u.DefWindowProcW(h, m, a, b)

    def paint(self):
        """A plain window's picture, drawn into it (SetDIBitsToDevice); a layered one is drawn by UpdateLayeredWindow."""
        im = self._im
        if im is None:
            return
        wd, ht = im.size
        raw = im.convert("RGB").tobytes("raw", "BGRX")
        bmi = self.BMI(ctypes.sizeof(self.BMI), wd, -ht, 1, 32, 0, len(raw), 0, 0, 0, 0)
        dc = self.u.GetDC(self.hwnd)
        try:
            self.g.SetDIBitsToDevice(dc, 0, 0, wd, ht, 0, 0, 0, ht, raw, ctypes.byref(bmi), 0)
        finally:
            self.u.ReleaseDC(self.hwnd, dc)

    def monitor(self):
        """The game's monitor (the main one while the game is closed): (left, top, right, bottom). The game's window is
        found by its process (Balls.exe), as the job finds it, looked up again every 2 s."""
        now = time.monotonic()
        if now - self._game_at > 2.0:
            self._game, self._game_at = self.desk.game(), now
        info = (self.desk.monitor_of(self._game) if self._game else None) or self.desk.primary()
        if info is None:   # no monitor answered: as before, the main one through MonitorFromWindow
            mi = self.MONITORINFO()
            mi.cbSize = ctypes.sizeof(mi)
            self.u.GetMonitorInfoW(self.u.MonitorFromWindow(None, 1), ctypes.byref(mi))
            r = mi.rcMonitor
            return r.left, r.top, r.right, r.bottom
        return info["rect"]

    def proof(self, im):
        """Is the panel really on the screen? Its own pixels read back from where it stands: for a moment (two DWM
        frames) it is let into screen captures, the screen is copied (BitBlt with CAPTUREBLT, as any screenshot), and it
        is left out again. Call it right after show(im), under the capture gate's lock (no picture of the helper's own
        can be under way). {"match": the share of its opaque pixels the screen shows within 40 levels, "dark": the
        share of near-black ones there, "rect", "excluded": the same match with it left out of captures, as every
        screenshot gets it (near 0 where Windows keeps it out; the game PC's agent once saw a black box)}; {"error": ...}
        when the screen could not be read."""
        r = self.w.RECT()
        if not self.u.GetWindowRect(self.hwnd, ctypes.byref(r)):
            return {"error": "no window rectangle"}
        rect = (r.left, r.top, r.right, r.bottom)
        wd, ht = r.right - r.left, r.bottom - r.top
        out = {"rect": rect}
        if (wd, ht) != im.size:
            if not self.dpi_aware and wd > 0 and ht > 0:   # Windows stretches a DPI-unaware window: compared stretched
                from PIL import Image
                im = im.resize((wd, ht), Image.LANCZOS)
                out["stretched"] = [wd, ht]
            else:
                return {"error": f"window {wd} x {ht}, picture {im.size[0]} x {im.size[1]}", "rect": rect}
        try:
            if self.excluded:
                out["excluded"] = compare(im, self._grab(rect))["match"]
                if not self.u.SetWindowDisplayAffinity(self.hwnd, 0):
                    return dict(out, error=f"SetWindowDisplayAffinity {ctypes.get_last_error()}")
                try:
                    if self.dwm_flush is not None:   # the composed screen with the panel let in
                        self.dwm_flush()
                        self.dwm_flush()
                    got = self._grab(rect)
                finally:
                    aff = self.w.DWORD(0)
                    if not (self.u.SetWindowDisplayAffinity(self.hwnd, 0x11)
                            and self.u.GetWindowDisplayAffinity(self.hwnd, ctypes.byref(aff)) and aff.value == 0x11):
                        self.leaky = True   # a picture would show it from now on: off the screen for good
                        self.hide()
                        print("overlay: the panel could not be left out of captures again: not shown any more",
                              file=sys.stderr)
                    elif self.dwm_flush is not None:   # out of captures on the screen before the gate's lock is let go
                        self.dwm_flush()
                        self.dwm_flush()
            else:
                got = self._grab(rect)
        except OSError as e:
            return dict(out, error=str(e))
        return dict(compare(im, got), **out)

    def _grab(self, rect):
        """What the screen shows in rect (l, t, r, b), as an RGB picture: BitBlt SRCCOPY | CAPTUREBLT."""
        from PIL import Image
        wd, ht = rect[2] - rect[0], rect[3] - rect[1]
        sdc = self.u.GetDC(None)
        mdc = self.g.CreateCompatibleDC(sdc)
        bmi = self.BMI(ctypes.sizeof(self.BMI), wd, -ht, 1, 32, 0, wd * ht * 4, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = self.g.CreateDIBSection(sdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        try:
            if not bmp:
                raise OSError(f"CreateDIBSection {ctypes.get_last_error()}")
            old = self.g.SelectObject(mdc, bmp)
            ok = self.g.BitBlt(mdc, 0, 0, wd, ht, sdc, rect[0], rect[1], 0x40CC0020)
            self.g.SelectObject(mdc, old)
            if not ok:
                raise OSError(f"BitBlt {ctypes.get_last_error()}")
            raw = ctypes.string_at(bits, wd * ht * 4)
        finally:
            if bmp:
                self.g.DeleteObject(bmp)
            self.g.DeleteDC(mdc)
            self.u.ReleaseDC(None, sdc)
        return Image.frombuffer("RGBA", (wd, ht), raw, "raw", "BGRA", 0, 1).convert("RGB")

    def area(self):
        """Where the panel goes: the game window's client area when the game shows a window of at least 400 x 300 on a
        monitor, else its monitor (the main one while the game is closed). Top centre of a windowed game, not of its
        monitor: over the game, where the player looks."""
        mon = self.monitor()
        g = self._game
        if self.where == "main":   # the panel test's variant: the middle of the main monitor, whatever the game does
            p = self.desk.primary()
            return p["rect"] if p else mon
        if g and not self.desk.u.IsIconic(g):
            c = self.desk.client_rect(g)
            if c and c[2] - c[0] >= 400 and c[3] - c[1] >= 300 and overlaywatch.share_inside(c, mon) > 0.5:
                return c
        return mon

    def scale(self):
        left, top, right, bottom = self.area()
        return min(2.0, max(1.0, (bottom - top) / 1080))

    def place(self, wd, ht):
        """(x, y) of a wd x ht panel: top centre of area(), 2 % down, kept on its monitor."""
        left, top, right, bottom = self.area()
        if self.where == "main":
            return (left + right - wd) // 2, (top + bottom - ht) // 2
        ml, mt, mr, mb = self.monitor()
        x, y = (left + right - wd) // 2, top + int((bottom - top) * 0.02)
        return max(ml, min(x, mr - wd)), max(mt, min(y, mb - ht))

    def show(self, im):
        if self.leaky:   # it could not be left out of captures again after a proof: never on the screen again
            self.hide()
            return
        wd, ht = im.size
        x, y = self.place(wd, ht)
        if self.opaque:   # no see-through pixels: the panel's corners on its own dark colour
            from PIL import Image
            bg = Image.new("RGBA", im.size, (20, 16, 14, 255))
            bg.alpha_composite(im)
            im = bg
        if not self.layered:
            self._im = im
            self.u.SetWindowPos(self.hwnd, self.w.HWND(-1), x, y, wd, ht, 0x10 | 0x40)   # no focus, show
            self.paint()
            self.raised, self.shown = time.monotonic(), True
            return
        # premultiplied BGRA, as UpdateLayeredWindow wants it
        from PIL import Image, ImageChops
        r, g, b, a = im.split()
        raw = Image.merge("RGBA", [ImageChops.multiply(c, a) for c in (b, g, r)] + [a]).tobytes()
        sdc = self.u.GetDC(None)
        mdc = self.g.CreateCompatibleDC(sdc)
        bmi = self.BMI(ctypes.sizeof(self.BMI), wd, -ht, 1, 32, 0, len(raw), 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = self.g.CreateDIBSection(sdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        try:
            if not bmp:
                raise ctypes.WinError(ctypes.get_last_error())
            ctypes.memmove(bits, raw, len(raw))
            old = self.g.SelectObject(mdc, bmp)
            pt, size, zero = self.w.POINT(x, y), self.w.SIZE(wd, ht), self.w.POINT(0, 0)
            blend = self.BLEND(0, 0, 255, 1)  # AC_SRC_OVER, per-pixel alpha
            ok = self.u.UpdateLayeredWindow(self.hwnd, sdc, ctypes.byref(pt), ctypes.byref(size), mdc,
                                            ctypes.byref(zero), 0, ctypes.byref(blend), 4 if self.opaque else 2)
            self.g.SelectObject(mdc, old)
            if not ok:
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if bmp:
                self.g.DeleteObject(bmp)
            self.g.DeleteDC(mdc)
            self.u.ReleaseDC(None, sdc)
        if not self.shown or time.monotonic() - self.raised > 1:  # the game raises itself when it starts
            self.u.SetWindowPos(self.hwnd, self.w.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x40)  # no size, no move,
            self.raised = time.monotonic()                                                       # no focus, show
        self.shown = True

    def hide(self):
        if self.shown:
            self.u.ShowWindow(self.hwnd, 0)
            self.shown = False

    def close(self):
        """The window and its class gone (the panel test makes one per variant)."""
        self.hide()
        self.u.DestroyWindow(self.hwnd)
        self.u.UnregisterClassW(self.cls_name, self.hinst)

    def chime(self, kind):
        self.u.MessageBeep(0x40 if kind == "done" else 0x30)

    def pump(self, wait):
        """Windows' messages, until `wait` seconds passed."""
        end = time.monotonic() + wait
        msg = self.w.MSG()
        while True:
            while self.u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                self.u.DispatchMessageW(ctypes.byref(msg))
            left = end - time.monotonic()
            if left <= 0:
                return True
            self.u.MsgWaitForMultipleObjects(0, None, False, max(1, int(left * 1000)), 0x04FF)


def check(out=None, secs=1.5):
    """`ballxpit-helper.exe overlay-check [PICTURE.png]` (Windows; the release workflow runs it): the panel on the
    screen, once so that a screen capture sees it (kept in PICTURE.png) and once as players get it, when a capture must
    not see it. Both times the watch's proof (Win32Overlay.proof) must read the panel back from the screen. Prints what it
    found; 0 when all of it holds and the panel took no focus."""
    import json
    import types

    from PIL import ImageGrab
    u = ctypes.WinDLL("user32")
    u.GetForegroundWindow.restype = ctypes.c_void_p
    job = types.SimpleNamespace(kind="harvest", status="running", plan=steps.plan("harvest"), steps=[], finished=None, result={},
                                now_json=lambda: {"id": "aim", "text": steps.STEPS["aim"][0], "n": 9, "of": 12, "left": 36},
                                log=lambda m: print(m, file=sys.stderr), save=lambda: None)
    rep, keep = {}, []
    for name, visible in (("captured", "1"), ("as shipped", "")):
        os.environ["BXP_OVERLAY_CAPTURE"] = visible
        front = u.GetForegroundWindow()
        ov = Overlay(types.SimpleNamespace(current=None), {}, backend=Win32Overlay(f"BxpOverlayCheck{visible}"))
        ov.look = overlaywatch.Win32Look(f"BxpOverlayCheck{visible}")
        keep.append(ov)
        wd, ht = (int(round(v * ov.backend.scale())) for v in (W, H))
        x, y = ov.backend.place(wd, ht)

        def grab():
            return ImageGrab.grab(all_screens=True).convert("RGB")
        before = grab().crop((x, y, x + wd, y + ht))
        ov.game.current = job
        end = time.monotonic() + secs
        while time.monotonic() < end:
            ov.backend.pump(ov.step())
        im = grab()
        after = im.crop((x, y, x + wd, y + ht))
        # the share of the panel's pixels that a capture shows otherwise than before it came up (black included)
        changed = sum(max(abs(a - b) for a, b in zip(p, q)) > 8 for p, q in zip(before.getdata(), after.getdata()))
        rep[name] = {"changed": round(changed / (wd * ht), 3), "took_focus": u.GetForegroundWindow() != front,
                     "shown": ov.backend.shown}
        if ov.watch is not None:
            s = ov.watch.stop()
            ov.watch = None
            rep[name].update(where=s["where"], proofs=[p.get("match", p.get("error")) for p in s["proofs"]["list"]],
                             proofs_seen=s["proofs"]["seen"], proofs_n=s["proofs"]["n"])
        if visible and out:
            im.save(out)
        ov.backend.hide()
        ov.backend.u.DestroyWindow(ov.backend.hwnd)
        time.sleep(0.3)
    rep["ok"] = bool(rep["captured"]["changed"] > 0.5 and rep["as shipped"]["changed"] < 0.05
                     and all(v["shown"] and not v["took_focus"] and v.get("proofs_n") and v["proofs_seen"] == v["proofs_n"]
                             for v in rep.values() if isinstance(v, dict)))
    print(json.dumps(rep, indent=1))
    return 0 if rep["ok"] else 1
