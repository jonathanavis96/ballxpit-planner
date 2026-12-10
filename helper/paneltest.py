"""The panel test (website: Apply > Overlay on the game > "Test the panel"; POST /api/paneltest): numbered panels over the
game, one after another, each for a few seconds, each differing from the helper's own panel (number 1) in one way only.
The player then ticks on the site which numbers he saw (POST /api/paneltest/answer) and sends it as a bug report.

Why (overlaybrother, 10 Dec 2026): the maintainer's brother saw no panel over the game while his jobs said it was up. The
helper cannot see what reaches a player's eyes: a screen copy reads the desktop Windows composed, not the monitor, and on
some displays (an indirect or wireless display, a dock) that is not the same. So the player answers, and each number
tells which property hides the panel on his PC:

  1  the panel as the helper shows it (layered, see-through edges, left out of screen captures, top centre of the game)
  2  the same, but screen captures may see it (no WDA_EXCLUDEFROMCAPTURE)
  3  the same, but a plain window that paints itself (not a layered window)
  4  the same, but solid: no see-through pixels
  5  the same, but in the middle of the main screen
  6  the same, but made DPI-unaware, as helpers before 0.2.93 made it

Saw 2 but not 1: the capture exclusion hides it on that display. Saw 3 (or 4) but not 1: layered / see-through windows do
not reach it. Saw 5 but not 1: placement. None at all: nothing on top of the game reaches the screen (exclusive
fullscreen, or he looked elsewhere). With it goes what the helper can tell (helper/displayinfo.py: every display, how it
is connected, refresh rate, HDR, graphics adapter; the game's window and mode; per number where the panel stood, the
watch's verdict and the proof: its pixels read back from the screen).

It touches neither the game nor the save: windows of the helper's own, shown and closed again, and read-only questions.
"""
import sys
import time

from . import displayinfo, overlaywatch

VARIANTS = (
    {"n": 1, "what": "as the helper shows it", "opts": {}},
    {"n": 2, "what": "not left out of screen captures", "opts": {"exclude": False}},
    {"n": 3, "what": "a plain window (not layered)", "opts": {"layered": False}},
    {"n": 4, "what": "solid (no see-through pixels)", "opts": {"opaque": True}},
    {"n": 5, "what": "in the middle of the main screen", "opts": {"where": "main"}},
    # a DPI-unaware window placed in physical pixels: as helpers before 0.2.93 had it once their first job had made the
    # process system-aware (on the main monitor system-aware and per-monitor pixels are the same)
    {"n": 6, "what": "made DPI-unaware (helpers before 0.2.93)", "opts": {"dpi_aware": False}},
)
SHOW_SECS = 4.0      # each number on the screen
LOOK_AFTER = 1.2     # s after it came up: the watch's look and the proof
GAP_SECS = 1.0       # nothing on the screen between two numbers
FRONT_WAIT = 15.0    # s the test waits for the player to bring the game to the front
W, H = 360, 200      # a number's panel at 100 % display scale


def picture(n, of, scale=1.0):
    """Number n's panel (RGBA, Pillow): the helper's colours, the number large, see-through rounded corners."""
    from PIL import Image, ImageDraw

    from .overlay import BONE, DIM, EDGE, GOLD, INK, font
    z = 2 * scale   # drawn twice as large and scaled down: smooth edges
    s = lambda v: int(round(v * z))  # noqa: E731
    im = Image.new("RGBA", (s(W), s(H)), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, s(W) - 1, s(H) - 1], s(18), fill=INK + (245,), outline=EDGE + (255,), width=s(3))
    f = font(s(120))
    t = str(n)
    d.text(((s(W) - d.textlength(t, font=f)) / 2, s(8)), t, font=f, fill=GOLD)
    for y, text, size, col in ((150, f"Panel test: {n} of {of}", 20, BONE), (176, "Remember the numbers you see", 14, DIM)):
        f = font(s(size))
        d.text(((s(W) - d.textlength(text, font=f)) / 2, s(y)), text, font=f, fill=col)
    return im.resize((int(round(W * scale)), int(round(H * scale))), Image.LANCZOS)


def _look_summary(look):
    g = look.get("game") or {}
    pm = look.get("panel_mon") or {}
    return {"visible": look.get("visible"), "topmost": look.get("topmost"), "above_game": look.get("above_game"),
            "cloaked": look.get("cloaked"), "rect": look.get("rect"), "monitor": pm.get("name"),
            "monitor_scale": pm.get("scale"), "game_monitor": (g.get("mon") or {}).get("name"),
            "game_front": g.get("front"), "covered_by": [c.get("what") for c in look.get("covered_by") or []]}


class Win32Env:
    """The test's Windows side: one panel window per number (helper/overlay.py Win32Overlay), the watch's look
    (overlaywatch.Win32Look), the game's window. Tests give their own."""

    def __init__(self, run_id):
        self.run_id = run_id
        self.desk = overlaywatch.Desk()

    def game(self):
        with self.desk.pmv2():
            g = self.desk.game()
            return (g, self.desk.game_info(g)) if g else (None, None)

    def front(self, g):
        return bool(g) and self.desk.u.GetForegroundWindow() == g

    def panel(self, v):
        from .overlay import Win32Overlay
        cls = f"BxpPanelTest{v['n']}_{self.run_id}"
        return Win32Overlay(cls, **v["opts"]), overlaywatch.Win32Look(cls)


def run(job, env=None, clock=time.monotonic, sleep=time.sleep, variants=VARIANTS):
    """The job (kind "paneltest"): the displays, the wait for the game in front, then each number in turn."""
    env = env or Win32Env(job.id[-6:])
    diag = displayinfo.report()
    for line in displayinfo.lines(diag):
        job.log(line)
    out = {"variants": [], "displays": diag, "answer": None, "game": None, "game_front": False}
    with job.lock:
        job.result["panel_test"] = out
    game_rec = None
    g, info = env.game()
    t0 = clock()
    while g and not env.front(g) and clock() - t0 < FRONT_WAIT:
        sleep(0.25)
        g, info = env.game()
    if info:
        mon = info.get("mon") or {}
        game_rec = {"rect": info.get("rect"), "mode": info.get("mode"), "minimized": info.get("minimized"),
                    "monitor": mon.get("name"), "monitor_scale": mon.get("scale"), "monitor_rect": mon.get("rect"),
                    "primary": mon.get("primary")}
    front = env.front(g)
    with job.lock:
        out["game"], out["game_front"] = game_rec, front
    job.ok("game in front", "the game is in front" if out["game_front"] else
           "the game is not running: the numbers show over whatever is in front" if not g else
           f"the game was not in front after {FRONT_WAIT:.0f} s: the numbers show over whatever is in front")
    for v in variants:
        rec = {"n": v["n"], "what": v["what"]}   # built whole, then put in the job under its lock (a poll serialises it)
        try:
            panel, look = env.panel(v)
        except Exception as e:   # this PC cannot make that window: said, and the next number
            rec["error"] = f"{type(e).__name__}: {e}"
            with job.lock:
                out["variants"].append(rec)
            job.ok(f"panel {v['n']}", f"{v['what']}: not shown ({rec['error']})")
            continue
        try:
            im = picture(v["n"], len(variants), panel.scale())
            start = clock()
            panel.show(im)
            panel.pump(LOOK_AFTER)
            lk = look()
            ok, why = overlaywatch.judge(lk)
            rec.update(look=_look_summary(lk), judge="on the screen" if ok else why)
            try:
                rec["proof"] = panel.proof(im)
            except Exception as e:
                rec["proof"] = {"error": f"{type(e).__name__}: {e}"}
            panel.pump(max(0.0, SHOW_SECS - (clock() - start)))
            p = rec["proof"]
            with job.lock:
                out["variants"].append(rec)
            job.ok(f"panel {v['n']}", f"{v['what']}: watch says {rec['judge']}; proof "
                   + (f"{p['match']:.0%} of its pixels on the screen" if isinstance(p.get("match"), float)
                      else p.get("error") or "none") + f"; at {(lk.get('rect') or '?')}")
        except Exception as e:
            rec = dict(rec, error=f"{type(e).__name__}: {e}")
            with job.lock:
                if not any(r["n"] == rec["n"] for r in out["variants"]):
                    out["variants"].append(rec)
            job.ok(f"panel {v['n']}", f"{v['what']}: {rec['error']}")
        finally:
            try:
                panel.close()
                panel.pump(GAP_SECS)
            except Exception as e:
                print(f"paneltest: close: {e}", file=sys.stderr)
    job.log("panel test done: now tick on the website which numbers you saw")


def answer(job, saw, none=False):
    """The player's answer (POST /api/paneltest/answer): the numbers he saw, kept in the job's record for the report."""
    nums = sorted({int(n) for n in saw if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(VARIANTS)})
    if none:
        nums = []
    rec = {"saw": nums, "none": not nums, "at": time.time()}
    with job.lock:
        pt = job.result.setdefault("panel_test", {})
        pt["answer"] = rec
    job.log("the player saw: " + (", ".join(map(str, nums)) if nums else "none of the numbers")
            + " (" + verdict(nums) + ")")
    job.save()
    return rec


def verdict(saw):
    """What the answer says, in words (the log and the report)."""
    s = set(saw)
    if 1 in s:
        return "the panel reaches the screen"
    if not s:
        return "nothing over the game reaches the screen, or the player looked elsewhere"
    why = []
    if 2 in s:
        why.append("left out of screen captures it does not reach this display")
    if 3 in s or 4 in s:
        why.append("a plain or solid window reaches it where the see-through panel does not")
    if 5 in s:
        why.append("placement: seen in the middle of the main screen only")
    if 6 in s:
        why.append("seen only when made DPI-unaware")
    return "; ".join(why)
