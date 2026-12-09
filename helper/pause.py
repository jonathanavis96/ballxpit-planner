"""Make the game write its save through its own pause menu: Esc, the pause menu, Main Menu (and any confirm), the
main menu. SaveMgr writes meta1.yankai only after a MarkMetaDirty (plus 5 s) or on Main Menu / Quit; closing the
window does not save, so a write after CloseMainWindow rolls the town back to the game's last own save
(sim-accuracy finding, 2 December).

Every screen on the way is told by template, like the notices (tools/harvest_aim.dialog_kind): the pause screens are
described in data/ref/pause_menu.json, each with its template (data/ref/pause_<name>.png), the box it is searched
in, and the point to click on it. Anything else stops the step without a click. The main menu itself is
harvest_aim.menu_check (helper/host.py's IsMenu).

Templates (checked live, 2 December 19:27-19:28). The pause menu (title "Paused"; Resume, Encyclopedia, Settings,
Return to Main Menu, Join us on Discord, Quit) is cut from a screenshot,
data/ref/user/pause-menu-reference-2000x1125.webp (the 2560x1440 game image at 2000x1125), scaled back by 1.28 into
the game window of a 2560x1509 capture (y + 69, tools/harvest_aim.GAME_WINDOW). Return to Main Menu opens a confirm
dialog ("Are you sure you want to return to the main menu? Your progress will be saved." Yes / No), cut from the
live frame data/ref/user/pause-confirm-live-1928.webp. `python3 -m helper.pause cut` writes data/ref/pause_*.png and
data/ref/pause_menu.json. The sequence Esc -> Return to Main Menu -> Yes was run by hand at 19:28 (the save was
written at 19:28:08; before it, 19:26:17), and the templates match the live frames (pause-menu-live-1927.webp:
title 0.97, buttons 0.92-0.94; the confirm 1.00).

Each screen is told by its title (the confirm before the pause menu: the menu stays dimmed behind the dialog, and a
dimmed title does not count). Before a click, every button of that screen must be found in its box, and the click
goes to the centre of its click button (Return to Main Menu; Yes) where it was found. Anything else (an unknown
screen, a missing button, a main menu without a new save) stops without a click and keeps the frame.

The save through this menu is required before any quit: the game writes meta1.yankai only after a MarkMetaDirty or
on the way to the main menu, and some changes do not mark it (a queued upgrade, 2 December 19:26: stone spent on
screen, the save still old two minutes later). Closing the window would lose them.
"""
import json
import os
import sys
import time

from .config import ROOT
from .host import HostError

sys.path.insert(0, os.path.join(ROOT, "tools"))
import paths  # noqa: E402  (tools/paths.py)

# The screen is read with tools/harvest_aim.py (NumPy, SciPy, Pillow). They are imported only when a running game has
# to be saved: apply and restore with the game closed need plain Python (helper/README.md).
EXTRAS = (("numpy", "numpy"), ("scipy", "scipy"), ("PIL", "pillow"))  # (module, pip package)
INSTALL = "py -m pip install " + " ".join(p for _, p in EXTRAS)


def missing_extras():
    """The pip packages the pause-menu step needs that this Python cannot import."""
    import importlib
    out = []
    for mod, pkg in EXTRAS:
        try:
            importlib.import_module(mod)
        except ImportError:
            out.append(pkg)
    return out


def _ha():
    import harvest_aim
    return harvest_aim

CONFIG = os.path.join(ROOT, "data", "ref", "pause_menu.json")
MATCH_MIN = 0.8        # NCC of a screen's template (the notices: 1.00 known, 0.27 at most otherwise)
BRIGHT_MIN = 120       # 95th percentile grey of the matched template area: on top, not dimmed under something
# With the agent the steps look again rather than wait long: after Esc or a click the next screen is looked at
# CLICK_WAIT_MS later, then every ~0.3 s until it shows (the one clicked still fading out is not clicked again) or
# SETTLE_S have passed (was: a fixed 900 ms, then up to 3 more looks 400 ms apart).
CLICK_WAIT_MS = 150
SETTLE_S = 4.0
MAX_SCREENS = 4        # pause, confirm, ... then the main menu; more than this is a loop: stop
SOURCE = os.path.join(ROOT, "data", "ref", "user", "pause-menu-reference-2000x1125.webp")
SOURCE_SCALE = 2560 / 2000  # the screenshot is the 2560x1440 game image at 2000x1125
# text boxes (x0, y0, x1, y1) in the screenshot's 2000x1125 pixels, 8 px around the bright text
SOURCE_BOXES = {"title": (924, 109, 1073, 171), "resume": (929, 245, 1068, 298),
                "main_menu": (819, 621, 1178, 673), "quit": (959, 871, 1038, 923)}
CONFIRM_SOURCE = os.path.join(ROOT, "data", "ref", "user", "pause-confirm-live-1928.webp")  # a live capture already
# text boxes in the live confirm capture's own pixels, 8 px around the bright text
CONFIRM_BOXES = {"question": (804, 629, 1751, 768), "yes": (1052, 835, 1143, 890), "no": (1424, 835, 1491, 890)}
SEARCH_PAD = 60  # px around each template's place in the screenshot (a live frame may sit a little elsewhere)
EXAMPLE = {
    "screens": {
        "pause": {"template": "pause_pause.png", "search": [900, 300, 1660, 700], "click": [1280, 900],
                  "note": "the pause menu (Esc in the town view); click = its Main Menu button"},
        "confirm": {"template": "pause_confirm.png", "search": [900, 400, 1660, 800], "click": [1180, 860],
                    "note": "a confirm dialog after Main Menu, if the game has one; click = Yes"},
    },
}


def load_config(path=None):
    path = path or CONFIG
    if not os.path.exists(path):
        return None
    c = json.load(open(path))
    ref = os.path.dirname(path)
    for s in c.get("screens", {}).values():
        for t in [s["template"]] + [b["template"] for b in (s.get("buttons") or {}).values()]:
            if not os.path.exists(os.path.join(ref, t)):
                return None
    c["dir"] = ref
    return c


def capture_from_source(src=SOURCE):
    """A 2000x1125 screenshot as the helper would capture the game monitor: 2560x1509, the game window at
    tools/harvest_aim.GAME_WINDOW (scaled by 1.28), black above it."""
    ha = _ha()
    from PIL import Image
    gx, gy, gw, gh = ha.GAME_WINDOW
    im = Image.open(src).convert("RGB").resize((gw, gh), Image.LANCZOS)
    out = Image.new("RGB", (ha.W, ha.H_PX))
    out.paste(im, (gx, gy))
    return out


def _to_capture(box):
    ha = _ha()
    gx, gy = ha.GAME_WINDOW[:2]
    return [round(gx + v * SOURCE_SCALE) if i % 2 == 0 else round(gy + v * SOURCE_SCALE) for i, v in enumerate(box)]


def cut(src=SOURCE, ref_dir=None):
    """Write data/ref/pause_{title,resume,main_menu,quit}.png and data/ref/pause_menu.json from the screenshot."""
    ha = _ha()
    ref_dir = ref_dir or os.path.dirname(CONFIG)
    im = capture_from_source(src)

    from PIL import Image
    conf = Image.open(CONFIRM_SOURCE).convert("RGB")

    def tpl(name, img=im, box=None, prefix="pause_"):
        b = list(box) if box else _to_capture(SOURCE_BOXES[name])
        img.crop(tuple(b)).save(os.path.join(ref_dir, f"{prefix}{name}.png"))
        p = SEARCH_PAD
        return {"template": f"{prefix}{name}.png", "search": [max(0, b[0] - p), max(0, b[1] - p), min(ha.W, b[2] + p),
                                                          min(ha.H_PX, b[3] + p)], "at": b}
    title = tpl("title")
    buttons = {n: tpl(n) for n in ("resume", "main_menu", "quit")}
    mb = buttons["main_menu"]["at"]
    q = tpl("question", conf, CONFIRM_BOXES["question"], "pause_confirm_")
    cb = {n: tpl(n, conf, CONFIRM_BOXES[n], "pause_confirm_") for n in ("yes", "no")}
    yb = cb["yes"]["at"]
    cfg = {"verified_live": True,
           "source": "a screenshot of the pause menu (SOURCE in helper/pause.py: the 2560x1440 game image at "
                     "2000x1125), scaled by 1.28 into the game window of a 2560x1509 capture; the confirm "
                     "from " + paths.rel(CONFIRM_SOURCE, ROOT) + " (a live capture); cut by "
                     "`python3 -m helper.pause cut`",
           "verified": "2026-12-02 19:28: Esc -> Return to Main Menu -> Yes run by hand, the save written at 19:28:08; "
                       "the templates match the live frames data/ref/user/pause-menu-live-1927.webp and "
                       "pause-confirm-live-1928.webp",
           "screens": {"confirm": {**{k: q[k] for k in ("template", "search")}, "buttons": cb, "click_button": "yes",
                                   "click": [(yb[0] + yb[2]) // 2, (yb[1] + yb[3]) // 2],
                                   "note": "the confirm after Return to Main Menu ('Are you sure you want to return "
                                           "to the main menu? Your progress will be saved.'): click = Yes"},
                       "pause": {**{k: title[k] for k in ("template", "search")}, "buttons": buttons,
                                 "click_button": "main_menu", "click": [(mb[0] + mb[2]) // 2, (mb[1] + mb[3]) // 2],
                                 "note": "the pause menu (Esc in the town view): told by its title; Resume, Return "
                                         "to Main Menu and Quit must be where they were; click = Return to Main "
                                         "Menu, at the centre where its template was found"}}}
    with open(os.path.join(ref_dir, "pause_menu.json"), "w") as f:
        json.dump(cfg, f, indent=1)
        f.write("\n")
    return cfg


def find_buttons(png, cfg, screen, g=None):
    """{button: {ncc, p95, centre}} of the screen's buttons (centre: a point of the canonical picture; p95: the 95th
    percentile grey where it matched, BRIGHT_MIN or more when lit), and whether all are found (NCC >= MATCH_MIN)."""
    ha = _ha()
    import numpy as np
    from PIL import Image
    g = ha.ui_grey(png) if g is None else g
    out, ok = {}, True
    for name, b in (cfg["screens"][screen].get("buttons") or {}).items():
        t = ha.gray(np.asarray(Image.open(os.path.join(cfg["dir"], b["template"])).convert("RGB")))
        sc, (x, y) = ha.match_template(g, t, tuple(b["search"]))
        out[name] = {"ncc": round(sc, 3), "p95": round(float(np.percentile(g[y:y + t.shape[0], x:x + t.shape[1]], 95))),
                     "centre": list(ha.ui_point(png, (x + t.shape[1] // 2, y + t.shape[0] // 2)))}
        ok &= sc >= MATCH_MIN
    return out, ok


def ready(path=None):
    return load_config(path) is not None


def classify(png, cfg):
    """('menu' | a pause screen name | None, scores). A pause screen counts when its title matches inside its search
    box and is bright (on top), or, the title hidden (job 20261204-154913: a black box over the pause menu's title,
    our own panel as the capture saw it), when every one of its buttons matches where it was recorded and is lit: a
    screen dimmed under another (the pause menu behind its confirm) does not count either way."""
    ha = _ha()
    import numpy as np
    from PIL import Image
    f = png if isinstance(png, np.ndarray) else ha.frame(png)
    if ha.menu_check(f)[0]:
        return "menu", {}
    g = ha.ui_grey(f)
    scores = {}
    for name, s in cfg["screens"].items():
        t = ha.gray(np.asarray(Image.open(os.path.join(cfg["dir"], s["template"])).convert("RGB")))
        sc, (x, y) = ha.match_template(g, t, tuple(s["search"]))
        bright = float(np.percentile(g[y:y + t.shape[0], x:x + t.shape[1]], 95))
        scores[name] = {"ncc": round(sc, 3), "p95": round(bright)}
        if sc >= MATCH_MIN and bright >= BRIGHT_MIN:
            return name, scores
    for name, s in cfg["screens"].items():  # the title hidden or dimmed: the buttons, all lit where recorded
        if not s.get("buttons"):
            continue
        found, ok = find_buttons(f, cfg, name, g)
        scores[name]["buttons"] = {k: {"ncc": v["ncc"], "p95": v["p95"]} for k, v in found.items()}
        if ok and all(v["p95"] >= BRIGHT_MIN for v in found.values()):
            scores[name]["by"] = "buttons"
            return name, scores
    return None, scores


def _keep(job, name, png):
    d = getattr(job, "dir", None)
    if png and d:
        with open(os.path.join(d, f"{name}.jpg" if png[:2] == b"\xff\xd8" else f"{name}.png"), "wb") as f:
            f.write(png)


def _screen(game):
    """(the screen now: 'pause', 'confirm', 'menu', 'town', 'harvest', ... or 'unknown', its picture)."""
    import harvest_aim as ha
    png = game.host.desktop_steps([["shot", "pause-look", "jpg"]])["shots"].get("pause-look")
    if not png:
        return "unknown", None
    cfg = load_config()
    st = classify(png, cfg)[0] if cfg else None
    return st or ha.screen_state(png)[0], png


def _wait_screen(game, want, secs, gap=0.3):
    """Look until the screen is `want` (a name), for up to secs: the last screen seen. No key, no click."""
    end = time.monotonic() + secs
    while True:
        st = _screen(game)[0]
        if st == want or time.monotonic() >= end:
            return st
        game.sleep(gap)


def resume(game, job, step):
    """The game is paused (a run that left its pause menu open): Esc closes the menu. True when it did; a screen other
    than the pause menu gets no key."""
    if not ready() or missing_extras() or _screen(game)[0] != "pause":
        return False
    game.host.desktop_steps([["key", "ESCAPE", 600]])
    st = _wait_screen(game, "town", SETTLE_S)
    job.log(f"{step}: the game was paused; Esc closed the menu, the screen reads {st!r}")
    return True


TOWN_BRIGHT = 90   # the town sidebar's 95th-percentile grey: 125 lit, 18-48 dimmed under a menu or a screen opening


def can_signal(game):
    """Whether done_signal can look and press here: through the job agent only, whose input guard (helper/agent/BxpAgent.cs)
    refuses the key unless the game is in front and nobody has touched the mouse, keyboard or controller since."""
    return bool((getattr(getattr(game, "host", None), "agent", False) or getattr(game, "local_agent", None)) and ready()
                and not missing_extras())


def _lit_town(game):
    """(the screen now, whether it is the town and lit). The town behind a menu or a screen that opens reads as the town
    too (its sidebar matches whatever its brightness), so it must be lit and no pause screen may match."""
    st, png = _screen(game)
    return st, st == "town" and _lit(png)


def _lit(png):
    """Whether this town frame is lit (its sidebar bright), not dimmed under a menu."""
    import numpy as np
    ha = _ha()
    g = ha.ui_grey(png) if hasattr(ha, "ui_grey") else ha.gray(ha.load_rgb(png))  # any window size, where it is read
    x0, y0, x1, y1 = ha.SIDEBAR_BOX
    return float(np.percentile(g[y0:y1, x0:x1], 95)) >= TOWN_BRIGHT


def _still_town(png, cfg):
    """Whether this frame is the town as played: no pause screen or main menu on it, the town's own sidebar, lit."""
    return bool(png) and classify(png, cfg)[0] is None and _ha().screen_state(png)[0] == "town" and _lit(png)


def _second_esc(game, job, cfg, png, esc, keep):
    """The Esc did not open the pause menu: the game used it on something else (a player's job, 8 December: it only
    cleared the plot under the mouse, and the town stayed). One more Esc, only when the town is still showing, the game's
    memory (where it can be read) says it runs in its town, and a fresh look says the same. Returns the steps' result
    with a new pause0 look, or None: nothing pressed, the frame is judged as it is."""
    h = game.host
    if not _still_town(png, cfg) or _running(game, job)[0] is False:
        return None
    look = h.desktop_steps([["shot", "pause0", "jpg"]])
    now = look["shots"].get("pause0")
    if now and classify(now, cfg)[0] is not None:  # the menu came up late: carry on with it, no key
        return look
    if not _still_town(now, cfg):
        return None
    if keep:
        keep(job, "pause0-first", now)
    job.log("pause menu: the town is still showing after Esc; pressing Esc once more")
    return h.desktop_steps(esc + [["shot", "pause0", "jpg"]])


def close_build_menu(game, job, step, png, keep=_keep):
    """The town's Build menu is open (a player's Buy job, 8 December): click its X, told by the X and the Economy tab
    (harvest_aim.build_close), and look until the lit town shows. No key. Returns that frame; fails the step otherwise."""
    ha = _ha()
    x, y = ha.screen_state(png)[1]["build_close"]
    job.log(f"{step}: the Build menu is open; closing it with its X")
    steps = [["click", x, y, 600], ["move", *game_park(), 100]]
    t = None
    while True:
        now = game.host.desktop_steps(steps + [["shot", "build-closed", "jpg"]])["shots"].get("build-closed")
        t = time.monotonic() if t is None else t   # from the click: a slow host still gets its second look
        st = ha.screen_state(now)[0] if now else "unknown"
        if (st == "town" and _lit(now)) or time.monotonic() - t >= SETTLE_S:
            break
        steps = [["wait", 250]]   # still closing: look again, never a second click
    if keep and now:
        keep(job, "build-closed", now)
    if st != "town" or not _lit(now):
        job.fail(step, f"the Build menu did not close to the town (the screen reads {st!r}); no key pressed. Close it "
                       "in the game (its X) and try again. Frame build-closed kept",
                 plain="The game's Build menu was open and did not close when the helper clicked its X. Nothing was "
                       "changed. Close it in the game, then try again.")
    return now


RUN_CHECK_S = 0.5   # seconds between the two memory reads that tell a running game (its clock moved) from a paused one


def _running(game, job=None):
    """(True | False | None, what the game's memory says): BaseMgr.CurState kNormal (the town, no menu of the town's
    own) and TimeMgr.gameTime moving between two reads RUN_CHECK_S apart (the pause menu stops the clock; it is no
    BaseState of its own). None: no memory read here (no agent, a game build the helper does not know)."""
    from . import memtrace
    from .memcheck import NORMAL
    h = game.host
    if getattr(job, "no_memory", False):
        return None, "no memory read in the player's auto-harvest"
    try:
        a = memtrace.probe(h)
        game.sleep(RUN_CHECK_S)
        b = memtrace.probe(h)
    except Exception as e:
        return None, f"no memory read ({type(e).__name__}: {e})"
    st, t0, t1 = b.get("base_state"), a.get("game_time"), b.get("game_time")
    if st is None or t0 is None or t1 is None:
        return None, f"no memory read ({b.get('town') or 'no state'})"
    what = f"BaseMgr.CurState {st}, gameTime {t0:.2f} -> {t1:.2f}"
    return bool(st == NORMAL and t1 > t0), what


def done_signal(game, job):
    """The end of a job: the game is left running in its town, never paused, so a player away from the PC keeps earning
    (4 Dec 16:1x; it replaces the Esc that opened the pause menu as the sign of a finished run). When the
    pause menu shows (a run that left it open), Esc closes it, through the agent's guard only (any input but the
    agent's own, or another window in front, stops it); no other screen gets a key. Then the game's memory confirms
    it: the town (BaseMgr.CurState kNormal) with its clock moving; without a memory read, the screen (the lit town).
    result["done_signal"]: "running", or what was found. Never fails the job."""
    h = game.host
    guarded = False
    try:
        if not getattr(h, "agent", False) or not can_signal(game):
            why = "not checked: it needs the screen agent"
        else:
            pressed = ""
            # armed before the look: a player who closes the menu after it gets no second Esc that would reopen it. An
            # auto-harvest armed it for the whole job (host.guard_armed): that one holds, and it disarms it itself
            if not getattr(h, "guard_armed", False):
                h.call("guard", on=True)  # from here on any input but the agent's own, or another window in front, stops it
                guarded = True
            st = _screen(game)[0]
            if st == "pause":
                h.desktop_steps([["key", "ESCAPE", 60]])
                st = _wait_screen(game, "town", SETTLE_S)
                pressed = "the pause menu was open: Esc closed it; "
            run, mem = _running(game, job)
            if run is None:  # no memory here: the screen decides
                st, lit = _lit_town(game)
                run, mem = lit, f"{mem}; the screen reads {st!r}" + (", lit" if lit else ", not lit")
            why = "running" if run else f"{pressed}not running as usual ({mem})"
            if run and pressed:
                job.log(f"done: {pressed}{mem}")
            elif run:
                job.log(f"done: the game runs in its town ({mem})")
        job.result["done_signal"] = why
        job.log(f"done signal: {why}")
    except Exception as e:  # UserActive / GameNotFront: the player is at the PC, or another window is in front
        job.result["done_signal"] = f"not checked: {e}"
        job.log(f"done signal not given: {type(e).__name__}: {e}")
    finally:
        if guarded:
            try:
                h.call("guard", on=False)
            except Exception as e:
                job.log(f"input guard not disarmed: {e}")


PLAYER_STOPS = ("UserActive", "GameNotFront", "SwitchedOff")   # a job stopped for the player (helper/aimread.py)


def mark_start(game, job):
    """At a job's start: the presses its host has sent so far (a host can serve several jobs: the command line, now)."""
    if not hasattr(job, "presses0"):
        try:
            job.presses0 = getattr(game.host, "presses", 0)
        except Exception:
            pass


def end_check(game, job, failed=None):
    """Every job, done or failed, ends with the game running in its town (4 Dec 16:1x and 16:3x: a harvest and
    a Buy left it paused): done_signal once a job (a job that already ran it is left alone), only while the game runs.
    A failed job can leave the pause menu open (job 20261204-154913: Esc pressed, the menu not recognised); this closes
    it. failed: the job's exception. A failed job that pressed nothing (refused before it touched the game) or that
    stopped for the player (input, another window in front: an Esc then could close a pause menu they opened) is left
    alone: not even a look. Never raises."""
    try:
        if "done_signal" in job.result:
            return
        if failed is not None:
            said = f"{failed} {(job.steps[-1].get('detail') if getattr(job, 'steps', None) else '') or ''}"
            if any(w in said for w in PLAYER_STOPS):
                return
            if getattr(game.host, "presses", 0) <= getattr(job, "presses0", 0):
                return
        if not game.host.game_running():
            return
    except Exception:
        return
    done_signal(game, job)


def to_main_menu(game, job, step, keep=_keep):
    """Esc, then click through the known pause screens to the main menu, then wait until the game has written
    meta1.yankai (its sha1 changes). Fails the step (no further click) on a screen it does not know. Returns the new
    save bytes."""
    h = game.host
    from . import config as hconfig
    cfg = load_config()
    # ballxpit-helper.exe carries the templates and NumPy/SciPy/Pillow only when built with the harvest's files
    # (packaging/helper.spec); a build without them asks for a manual save instead of pointing at Python commands
    if hconfig.FROZEN and (cfg is None or missing_extras()):
        job.fail(step, "the game is running, and this ballxpit-helper.exe cannot save it through its pause menu (it "
                       "was built without the screen reading): save it yourself (Esc -> Return to Main Menu -> Yes) "
                       "and close the game, then try again. Nothing pressed, the game not closed",
                 plain="This copy of the helper cannot save a game that is running. Nothing was changed. Save and close "
                       "the game yourself (Esc, Return to Main Menu, Yes), then try again.")
        return None
    if cfg is None:
        job.fail(step, "the pause-menu templates are missing (data/ref/pause_menu.json and pause_*.png; python3 -m "
                       "helper.pause cut): the game is not closed, since closing it without its own save loses changes",
                 plain="The helper is missing files it needs to save a game that is running. Nothing was changed. Save "
                       "and close the game yourself (Esc, Return to Main Menu, Yes), then try again.")
        return None
    missing = missing_extras()
    if missing:
        job.fail(step, f"the game is running, and saving it through its pause menu reads the screen, which needs "
                       f"{', '.join(missing)} (not installed). Install them ({INSTALL}; start-helper.bat offers to), or "
                       "save it yourself (Esc -> Return to Main Menu -> Yes) and close the game, then try again. "
                       "Nothing pressed, the game not closed",
                 plain="The helper is missing parts it needs to save a game that is running. Nothing was changed. Save "
                       "and close the game yourself (Esc, Return to Main Menu, Yes), then try again.")
        return None
    if not cfg.get("verified_live", True):
        job.log("NOTE: the pause-menu templates come from a screenshot and are not yet checked on a live capture "
                "(data/ref/pause_menu.json); an unknown screen stops the step without a click")
    before = h.sha1(game.save_path())
    fast = getattr(h, "agent", False)  # the job agent: a look costs ~0.4 s, so look again rather than wait long
    esc = [["key", "ESCAPE", CLICK_WAIT_MS if fast else 600]]  # a look before the menu is up is looked at again
    # Look before any key. In the town Esc opens the pause menu (BaseMgr.MyUpdate, the kPause action); elsewhere it is
    # BaseMgr.OnBPressed: in harvest mode (kAimWorkers, kAimLauncher) it goes back to the
    # town; while a level is being entered (kEnteringLvl) it completes the entry and starts the battle (job
    # 20261203-195738: an Esc on a screen nobody looked at, then "Layer 7, The Heavenly Gates"). So a key is pressed only
    # on a screen this step knows: the town, harvest mode, or the pause screens themselves.
    try:
        import harvest_aim  # noqa: F401  (the screen reading below)
        look = h.desktop_steps([["move", *game_park(), 100],  # nothing under the cursor to take the Esc
                                ["shot", "pause-before", "jpg"]])["shots"].get("pause-before")
    except Exception as e:  # no look: the step cannot tell where an Esc would land
        job.fail(step, f"no look at the screen before the Esc ({type(e).__name__}: {e}); no key pressed",
                 plain="The helper could not see the game's screen, so it pressed nothing. Nothing was changed. Make "
                       "sure the game is open and in front, then try again.")
        return None
    if keep and look:
        keep(job, "pause-before", look)
    known = classify(look, cfg)[0] if look else None
    if known == "menu":  # idle on its main menu (3 Dec 18:18): it saved on the way there
        return _at_main_menu(game, job, step, None, None, "no key pressed")
    guarded = _arm_guard(game, job)
    try:
        return _through_the_menu(game, job, step, keep, cfg, look, known, before, fast, esc, guarded)
    except HostError as e:
        stop = _player_stop(e) if guarded else None   # an auto-harvest's own guard: its stop goes up as ever (it says
        if stop:                                       # it itself: harvests.log, "he is there")
            job.fail(step, *stop)
        raise
    finally:
        if guarded:
            try:
                h.call("guard", on=False)
            except Exception as e:
                job.log(f"input guard not disarmed: {e}")


def _arm_guard(game, job):
    """The agent's input guard for the clicks and keys of this step (helper/agent/BxpAgent.cs "guard"): from here on any
    input that is not the agent's own (the mouse, the keyboard, a controller, Mouse Without Borders), or another window in
    front of the game, stops the step before its next key or click. Without it a click on a player's own PC goes where
    the cursor is when it presses: a player who moved the mouse while the pause menu showed (job 20261208-211100: Settings
    lit by the cursor in the first look after the Esc, though the agent had parked it far off the menu; most likely the
    player's mouse, a keyboard or controller selection would light it too) got a click somewhere else, the menu stayed,
    and the game lost the front. The look before the Esc came first, so the agent's one bring-to-front for a job the player
    started (BxpAgent.RaiseOnce, which the guard holds back) has had its turn. Returns whether this step armed it (an
    auto-harvest keeps its own for the whole job, host.guard_armed). A host without the agent has no guard: False."""
    h = game.host
    if not getattr(h, "agent", False) or getattr(h, "guard_armed", False):
        return False
    try:
        h.call("guard", on=True)
    except Exception as e:  # never a reason to stop: the step goes on as before, unguarded
        job.log(f"pause menu: input guard not armed ({type(e).__name__}: {e}); going on without it")
        try:  # an answer lost after the agent armed it: never left on for the rest of the job (its Focus refuses then)
            h.call("guard", on=False)
        except Exception:
            pass
        return False
    return True


def _player_stop(e):
    """(the step's words, its plain words) for a stop by the agent's input guard, or None for any other error. The agent's own words stay in
    them (end_check's PLAYER_STOPS: a job stopped for the player gets no Esc at its end)."""
    said = str(e)
    if "UserActive" in said:
        return (("someone used the mouse, keyboard or a controller on the game PC while the helper was saving the game "
                f"through its pause menu, so it stopped before its next key or click ({said}). Nothing was changed; the "
                "game may show its pause menu. Leave the mouse and keyboard alone until the job ends, then try again"),
                "The mouse or keyboard was used while the helper was saving your game, so it stopped. Nothing was "
                "changed. Leave the mouse and keyboard alone until it finishes, then try again.")
    if "GameNotFront" in said:
        return (("another window came in front of the game while the helper was saving the game through its pause menu, "
                f"so it stopped before its next key or click ({said}). Nothing was changed; the game may show its pause "
                "menu. Click on the game, then try again"),
                "Another window came in front of the game while the helper was saving it, so it stopped. Nothing was "
                "changed. Click on the game, then try again.")
    return None


def _close_notices(game, job, step, look):
    """A notice in front of the town before the Esc (job 20261209-132358: While You Were Gone; 9 Dec: "close it
    and carry on, never stop for it"): each closed with its Cool button, as harvest mode has done since 0.2.52
    (harvest.close_notices: a dialog it does not know, or one that will not close, still stops the step, with nothing
    clicked on the first). Returns the frame after and its screen."""
    import harvest_aim as ha
    from . import harvest
    st, det = ha.screen_state(look)
    seen = len(job.result.get("notices", []))
    png, st, det = harvest.close_notices(game, job, look, st, det, harvest.options({}), step)
    for n in job.result.get("notices", [])[seen:]:
        name = NOTICE_WORDS.get(n["kind"], "game")
        job.log(f"The game showed {_a(name)} message; the helper closed it and carried on")
        job.pause_closed = getattr(job, "pause_closed", []) + [name]
    return png, (st if png else "unknown")


NOTICE_WORDS = {"away": "While You Were Gone", "unlock": "new character", "summary": "harvest summary"}  # a player's words


def _a(name):
    return f"an {name}" if name[:1].lower() in "aeiou" else f"a {name}"


def _closed_words(job):
    """", after the helper closed a While You Were Gone message" for the step's plain words, or ""."""
    names = getattr(job, "pause_closed", [])
    if not names:
        return ""
    return ", after the helper closed " + " and ".join(f"{_a(n)} message" for n in names)


def _through_the_menu(game, job, step, keep, cfg, look, known, before, fast, esc, guarded):
    """to_main_menu from its look on: Esc, the pause screens clicked through to the main menu, the save waited for."""
    h = game.host
    import harvest_aim as ha
    r = None
    if known in ("pause", "confirm"):  # already paused: an Esc would close the menu; carry on from here
        job.log(f"pause menu: the {known} screen is already showing; no Esc")
        r = {"shots": {"pause0": look}}
    else:
        st0 = ha.screen_state(look)[0] if look else "unknown"
        if st0 == "build":
            close_build_menu(game, job, step, look, keep)
            st0 = "town"
        if st0 in ("harvest", "harvest-moved"):  # left open by a job that stopped (3 Dec 05:09, 05:18, 19:51)
            job.log("pause menu: harvest mode is open; Esc once to go back to the town first")
            r = h.desktop_steps([["key", "ESCAPE", 900], ["shot", "pause-town", "jpg"]])
            town = r["shots"].get("pause-town")
            st1 = ha.screen_state(town)[0] if town else "unknown"
            t_esc = time.monotonic()
            while st1 != "town" and time.monotonic() - t_esc < 3:  # still fading to the town: look again, no key
                r = h.desktop_steps([["wait", 400], ["shot", "pause-town", "jpg"]])
                town = r["shots"].get("pause-town")
                st1 = ha.screen_state(town)[0] if town else "unknown"
            if keep and town:
                keep(job, "pause-town", town)
            if st1 != "town":
                job.fail(step, f"Esc in harvest mode did not lead back to the town (the screen reads {st1!r}); no "
                               "further key pressed. Frames pause-before and pause-town kept",
                         plain="The game did not leave harvest mode when the helper pressed Esc. Nothing was changed. "
                               "Go back to your town in the game, then try again.")
                return None
            st0 = st1
        if st0 == "dialog":  # While You Were Gone, a character unlock: closed with its Cool button, as harvest mode does
            look, st0 = _close_notices(game, job, step, look)
        if st0 != "town":
            job.fail(step, f"the game shows a screen this step does not know (it reads {st0!r}: not the town, harvest "
                           "mode, the pause menu or the main menu); no key pressed, since an Esc there can start a "
                           "level (it completes a level entry). Frame pause-before kept",
                     plain="The game showed a screen the helper does not know, so it pressed nothing. Nothing was "
                           "changed. Go back to your town in the game, then try again.")
            return None
    # every look here is JPEG (helper/agent/BxpAgent.cs Jpg: 25 ms and 1 MB against 0.35 s and 8 MB for a PNG); the
    # templates score it within 0.005 NCC of the PNG (3 Dec, the pause, confirm and main-menu frames of three jobs)
    pressed = r is None or "pause0" not in r["shots"]  # not when the pause screens were already showing
    if pressed:
        r = h.desktop_steps(esc + [["shot", "pause0", "jpg"]])
    seen, twice = [], False
    last, t_act = None, time.monotonic()  # the screen last acted on, and when (from after the Esc and its look)
    for i in range(MAX_SCREENS + 1):
        while True:
            png = r["shots"].get(f"pause{i}")
            st, scores = classify(png, cfg) if png else (None, {})
            # caught mid-fade (no screen known yet), or the screen just clicked still fading out: look again, never
            # click (a look is ~0.3 s with the agent); SETTLE_S after the action it counts as it is
            while fast and (st is None or st == last) and time.monotonic() - t_act < SETTLE_S:
                r = h.desktop_steps([["wait", 150], ["shot", f"pause{i}", "jpg"]])
                png = r["shots"].get(f"pause{i}")
                st, scores = classify(png, cfg) if png else (None, {})
            again = _second_esc(game, job, cfg, png, esc, keep) if i == 0 and st is None and pressed and not twice \
                else None
            if again is None:
                break
            r, twice, t_act = again, True, time.monotonic()
        if keep:
            keep(job, f"pause{i}", png)
        if fast and st is not None and st == last:
            why = ("the game was in front and nobody had used the PC when it clicked"
                   if guarded or getattr(h, "guard_armed", False) else
                   "was the mouse moved, or another window in front?")
            job.fail(step, f"the {st} screen is still showing {SETTLE_S:.0f} s after its click: the click did not take "
                           f"({why}); not clicked again. Frame pause{i} kept",
                     plain="The game did not react to the helper's click in its pause menu. Nothing was changed. Close "
                           "the pause menu in the game, then try again.")
        seen.append(st)
        if st == "menu" and last is None:  # the main menu before any click: the game was idle there (the look before the
            # Esc did not show it, e.g. mid-fade); the Esc on the main menu changes nothing
            return _at_main_menu(game, job, step, None, None, "an Esc pressed there, nothing clicked")
        if st == "menu":
            break
        if st is None and twice and _still_town(png, cfg):
            job.fail(step, "the game did not open its pause menu: it still shows the town after Esc, pressed twice. "
                           "Nothing was clicked. Click into the game, check that Esc opens its pause menu, close the "
                           f"menu and try again. Frame pause{i} kept",
                     plain="The game did not open its pause menu when the helper pressed Esc. Nothing was changed. Click "
                           "into the game and check that Esc opens its pause menu, then try again.")
        if st is None:
            job.fail(step, f"after {' -> '.join(['Esc'] + [s for s in seen[:-1] if s])} the screen is not one the "
                           f"pause-menu step knows ({scores}); nothing clicked there. Frame pause{i} kept",
                     plain="After Esc the game showed a screen the helper does not know, so it clicked nothing. Nothing "
                           "was changed. Close any menu open in the game, then try again.")
        if i == MAX_SCREENS:
            job.fail(step, f"still not at the main menu after {seen}; stopped",
                     plain="The helper could not get the game to its main menu to save it. Nothing was changed. Close "
                           "any menu open in the game, then try again.")
        sc = cfg["screens"][str(st)]
        x, y = ha.ui_point(png, sc["click"])
        if sc.get("buttons"):
            found, all_ok = find_buttons(png, cfg, str(st))
            if not all_ok:
                job.fail(step, f"the {st} screen does not look as recorded: its buttons scored {found} (each needs "
                               f"{MATCH_MIN}); nothing clicked. Frame pause{i} kept",
                         plain="The game's pause menu did not look as the helper expected, so it clicked nothing. "
                               "Nothing was changed. Close the menu in the game, then try again.")
            x, y = found[sc["click_button"]]["centre"]
        r = h.desktop_steps([["click", x, y, CLICK_WAIT_MS if fast else 1500], ["move", *game_park(), 100],
                             ["shot", f"pause{i + 1}", "jpg"]])
        last, t_act = st, time.monotonic()
    t0 = time.monotonic()
    timeout = game.cfg.get("menu_save_timeout", 30)
    if getattr(h, "agent", False):  # the job agent watches the file on the game PC
        _, after = h.wait_file_change(game.save_path(), before, timeout)
    else:
        after = h.sha1(game.save_path())
    while after == before and time.monotonic() - t0 < timeout:
        game.sleep(1)
        after = h.sha1(game.save_path())
    if after == before:
        job.fail(step, f"the main menu is showing but meta1.yankai did not change within {timeout} s: the game did "
                       "not save on the way (nothing written over it)",
                 plain="The game went to its main menu but did not save, so the helper stopped without changing "
                       "anything. Press Continue in the game, then try again.")
    closed = _closed_words(job)
    job.ok(step, f"Esc -> {' -> '.join(s for s in seen)}; the game wrote meta1.yankai ({before[:10]} -> "
                 f"{after[:10]}) after {int(time.monotonic() - t0)} s",
           plain=f"The game saved{closed}." if closed else None)
    return game.read_save()


def _at_main_menu(game, job, step, keep, look, what):
    """The game is already on its main menu: nothing is unsaved (it writes its save on the way there), so there is no
    pause-menu save to wait for (3 Dec 18:18: the job waited 30 s for a write that never comes, and failed)."""
    if keep and look:
        keep(job, "pause-before", look)
    job.ok(step, f"the game is idle on its main menu ({what}): nothing unsaved, no pause-menu save needed")
    return game.read_save()


def game_park():
    """Where the cursor rests for a look at the town: the cliffs right of the lift, below the town (the pit is never
    built on). It used to rest at (2000, 400), over the town's right side, where a plot for sale or a building opens a
    card and can take the Esc (a player, 8 December)."""
    return (2150, 1050)   # x 2150: a 5:4 window shows only up to 2180 (a point outside the window refuses the steps)


if __name__ == "__main__":
    if sys.argv[1:] == ["cut"]:
        c = cut()
        print(json.dumps(c, indent=1))
    else:
        raise SystemExit("usage: python3 -m helper.pause cut")
