"""A new in-game day in one command (scripts/br-newday.sh): from the town or the main menu, start a pit run, end it at
once through the run's pause menu, return to the town, and prove a new harvest is available (the save's
DidHarvestToday true -> false and NumBattlesPlayed + 1 after a pause-menu save, the town's Harvest button bright).
The harvest itself comes back 600 world seconds after the last one (REFRESH_LEN below), not with the run: the job
first waits for that with the game open, then the run makes the game write the save that shows it.
CurDay is reported, not required: Abandon does not call BuildingMgr.PassDay (the only CurDay + 1), checked live 3 Dec. One agent connection for the whole job (helper/agent.py); every step's time in the report.

A run ends (win, lose or leave) through GameMgr.GoToBase: what the run's pause menu calls on "Base" ->
confirm (PauseUI.OnBaseConfirmed, data/raw/cpp2il), the same as the game-over screen's Base button. Ending a pit run
is approved (3 Dec). Nothing is spent and the save is never written here: only the game writes it.

Every screen on the way is told by template, as the pause-menu save (helper/pause.py) does it: the run's screens are
described in data/ref/newday.json, each with its template (data/ref/newday_<name>.png), the box it is searched in,
the buttons that must all be where they were before a click, and the one action taken on it. The town, the main menu
and the known notices are told by tools/harvest_aim.screen_state. A screen nothing recognises is looked at again
(a load or a fade) until --unknown-wait runs out, and never clicked: the job then stops and keeps the frame.

    python3 -m helper newday [--look] [--unknown-wait S] [--waste-harvest] [--no-save]
        --look           one screenshot, classified and kept; no input at all
        --no-save        skip the closing pause-menu save + Continue (br-cycle.sh saves and quits right after)
        --waste-harvest  go on although today's harvest is unused (refused by default: the new day forfeits it)

Templates are cut from live frames: `python3 -m helper.newday cut FRAME.png NAME X0 Y0 X1 Y1 [--button B ...]`
(helper/newday.py cut --help).
"""
import json
import os
import sys
import time

from .config import ROOT

sys.path.insert(0, os.path.join(ROOT, "tools"))

CONFIG = os.path.join(ROOT, "data", "ref", "newday.json")
MATCH_MIN = 0.8        # NCC of a screen's template inside its box
BRIGHT_MIN = 110       # 95th percentile grey of the matched area: on top, not dimmed under another screen
MAX_ACTIONS = 30       # more actions than this without reaching the goal is a loop: stop
SAME_LIMIT = 3         # the same screen, unchanged, after this many of its actions: the input is not getting through
TOWN_BRIGHT = 90       # the town sidebar's 95th-percentile grey: 125 lit, 18-48 dimmed under a dialog or a screen
TAP_HOVER_MS = 60     # agent path: the cursor on the button this long before the press (Click's 300 ms is not needed)
RETRY_MS = 2500        # agent path: a screen still showing this long after its action counts as not taken
SETTLE_MS = 0          # agent path: default wait between a screen showing and the action on it (per screen "settle_ms")
DEFAULTS = {"unknown_wait": 25.0, "look_every": 0.4, "park": [2000, 400], "save": True, "max_refresh_wait": 660.0,
            "run": True,  # False (--no-run): only wait for the harvest refresh; no pit run (it brings nothing back)
            "waste_harvest": False}  # True: go on even though today's harvest is unused (a new day forfeits it)
PHASES = ("to_run", "in_run", "any")


def _ha():
    import harvest_aim
    return harvest_aim


def load_config(path=None):
    """data/ref/newday.json with its templates, or None when it or a template is missing."""
    path = path or CONFIG
    if not os.path.exists(path):
        return None
    with open(path) as f:
        c = json.load(f)
    ref = os.path.dirname(path)
    for s in list(c.get("screens", {}).values()) + ([c["town"]] if c.get("town") else []):
        names = ([s["template"]] if "template" in s else []) + [b["template"] for b in (s.get("buttons") or {}).values()]
        if not all(os.path.exists(os.path.join(ref, t)) for t in names):
            return None
    c["dir"] = ref
    return c


def _tpl(cfg, name):
    import numpy as np
    from PIL import Image
    ha = _ha()
    cache = cfg.setdefault("_cache", {})
    if name not in cache:
        cache[name] = ha.gray(np.asarray(Image.open(os.path.join(cfg["dir"], name)).convert("RGB")))
    return cache[name]


def _match(g, cfg, spec):
    """(ncc, p95 brightness, (x, y) top-left, template shape) of spec's template in its search box."""
    import numpy as np
    ha = _ha()
    t = _tpl(cfg, spec["template"])
    sc, (x, y) = ha.match_template(g, t, tuple(spec["search"]))
    p95 = float(np.percentile(g[y:y + t.shape[0], x:x + t.shape[1]], 95))
    return sc, p95, (x, y), t.shape


def find_buttons(g, cfg, spec):
    """{button: {ncc, p95, centre}} of a screen's buttons (spec: its entry in the config), and whether every one is
    found (NCC at least its "min", and at least its "bright" 95th-percentile grey when it has one)."""
    out, ok = {}, True
    for name, b in (spec.get("buttons") or {}).items():
        sc, p95, (x, y), (th, tw) = _match(g, cfg, b)
        out[name] = {"ncc": round(sc, 3), "p95": round(p95), "centre": [x + tw // 2, y + th // 2]}
        ok &= sc >= b.get("min", MATCH_MIN) and p95 >= b.get("bright", 0)  # bright: lit, not dimmed under a dialog
    return out, ok


def classify(png, cfg):
    """(screen name, details). A screen from data/ref/newday.json counts when its template matches inside its box
    and is bright (checked in the config's order); otherwise tools/harvest_aim.screen_state: 'town', 'menu',
    'dialog' (a known notice: details['dialog']), 'harvest', or 'unknown'."""
    ha = _ha()
    a = ha.load_rgb(png)
    g = ha.gray(a)
    scores = {}
    for name in cfg.get("order") or list(cfg["screens"]):
        s = cfg["screens"][name]
        sc, p95, _, _ = _match(g, cfg, s)
        scores[name] = {"ncc": round(sc, 3), "p95": round(p95)}
        if sc >= s.get("min", MATCH_MIN) and p95 >= s.get("bright", BRIGHT_MIN):
            return name, {"scores": scores}
    st, det = ha.screen_state(a)
    det["scores"] = scores
    if st == "town":  # the town dimmed behind a screen opening or closing (the level select) is not the town yet
        import numpy as np
        x0, y0, x1, y1 = ha.SIDEBAR_BOX
        det["sidebar_p95"] = round(float(np.percentile(g[y0:y1, x0:x1], 95)))
        if det["sidebar_p95"] < TOWN_BRIGHT:
            return "unknown", det
    return st, det


# The harvest comes back REFRESH_LEN world seconds after the last one (BuildingMgr.GetHarvestRefreshLen returns
# 0x258; WorldTimeMgr.AddWorldSeconds clears DidHarvestToday once WorldTime - LastHarvestWorldTime >= it; data/raw/
# cpp2il ISIL, read 3 Dec 06:20). World time runs about 1 s per second while the game is open (town or run) and is
# credited on load for the time it was closed. A pit run does not bring the harvest back by itself: it only makes the
# game write the save (06:13: run 3.6 min after a harvest, DidHarvestToday still true).
REFRESH_LEN = 600


def read_day(data):
    """{day, harvested, harvests, battles, world, last_harvest} of save bytes (CurDay, DidHarvestToday, NumHarvests,
    NumBattlesPlayed, WorldTime, LastHarvestWorldTime)."""
    import save_layout
    root = save_layout.parse(data)
    return {"day": root.get("CurDay"), "harvested": root.get("DidHarvestToday"), "harvests": root.get("NumHarvests"),
            "battles": root.get("NumBattlesPlayed"), "world": root.get("WorldTime"),
            "last_harvest": root.get("LastHarvestWorldTime")}


def refresh_wait(s, age=0.0, margin=5):
    """Seconds still to wait for the harvest to come back, from a save's read_day: 0 when it is back (or not used);
    None when the save lacks the clocks. age: seconds since that save was written. The world clock has run on by
    about that much since, whether the game stayed open (1 world s a second) or was closed (the whole gap credited on
    load: BuildingMgr.OnSaveLoaded adds min(now - SecondsSince2040, 86400)); 0.95 of it is counted."""
    if not s.get("harvested"):
        return 0
    w, last = s.get("world"), s.get("last_harvest")
    if not isinstance(w, int) or not isinstance(last, int) or isinstance(w, bool) or isinstance(last, bool):
        return None
    left = REFRESH_LEN - (w - last) - int(0.95 * max(0.0, age))
    return 0 if left <= 0 else left + margin


def save_age(game):
    """Seconds since the save on the game PC was written (its mtime), or 0 when that cannot be read."""
    try:
        snap = game.host.snapshot(game.save_dir(), [])
        mt = (snap.get("save") or {}).get("mtime")
        return max(0.0, time.time() - float(mt)) if mt else 0.0
    except Exception:
        return 0.0


def options(o=None):
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (o or {}).items() if k in DEFAULTS and v is not None})
    return out


def keep(job, name, png):
    from .harvest import keep as hkeep
    hkeep(job, name, png)


def look(game, job, o, name):
    r = game.host.desktop_steps([["move", *o["park"], 150], ["shot", name]])
    png = r["shots"].get(name)
    return png


def run(game, job, o, cfg=None, clock=time.monotonic, sleep=time.sleep):
    """The new-day job. Fails (job.fail) on any screen it does not know, a click that does not take, or a save that
    does not show the new day."""
    from . import harvest
    h = game.host
    cfg = cfg or load_config()
    if cfg is None:
        job.fail("templates", "data/ref/newday.json or one of its templates is missing (helper/newday.py cut): "
                              "nothing pressed")
    job.result["timings_note"] = "secs = this step; at = since the job started"

    # 0. the save before: today's harvest must be used (a new day would forfeit an unused one)
    data0 = game.read_save()
    s0 = read_day(data0)
    from .host import sha1_bytes
    job.result["before"] = dict(s0, sha1=sha1_bytes(data0))
    if not isinstance(s0["battles"], int) or isinstance(s0["battles"], bool) or not isinstance(s0["harvested"], bool):
        job.fail("read the save", f"the save does not read as expected (NumBattlesPlayed {s0['battles']!r}, "
                                  f"DidHarvestToday {s0['harvested']!r}): nothing pressed")
    if not s0["harvested"] and not o["waste_harvest"] and o["run"]:
        job.fail("read the save", "today's harvest is not used yet (DidHarvestToday false), and a new day would "
                                  "forfeit it. Harvest first, or pass --waste-harvest; nothing pressed")
    job.ok("read the save", f"day {s0['day']}, harvested today: {s0['harvested']}, harvests {s0['harvests']}, "
                            f"battles {s0['battles']}")

    # 1. the game: running with its window on the game monitor, or started. This walk's boxes are the old 2560 x 1509
    # game monitor's (helper/agent.py: every other job reads the game window, any size)
    if hasattr(h, "set_client"):
        h.set_client(False)
    ws = h.window_state()
    if ws.get("running"):
        if not ws.get("window") or not ws.get("on_game_monitor"):
            job.fail("game window", f"BALL x PIT is running but its window is {ws.get('window')}, not on the game "
                                    "monitor: nothing pressed")
        job.ok("game window", f"running, window {ws['window']} on the game monitor")
        from . import pause
        pause.resume(game, job, "game window")  # left paused by a run's done signal: its clock would stand still
    else:
        game.step_relaunch(job)

    # 1b. the harvest refresh: 600 world seconds after the last harvest (REFRESH_LEN). Wait for it with the game open
    # (its clock runs), from the save's clocks (an upper bound); a pit run before then brings nothing back.
    age = save_age(game)
    wait = refresh_wait(s0, age)
    if wait is None:
        job.fail("harvest refresh", f"the save has no WorldTime / LastHarvestWorldTime ({s0.get('world')!r}, "
                                    f"{s0.get('last_harvest')!r}): nothing pressed")
    if wait > o["max_refresh_wait"]:
        job.fail("harvest refresh", f"the harvest comes back in {wait} s by the save (WorldTime {s0['world']}, last "
                                    f"harvest {s0['last_harvest']}, save {age:.0f} s old), more than "
                                    "--max-refresh-wait: nothing pressed")
    if wait:
        sleep(wait)
    job.ok("harvest refresh", (f"waited {wait} s: WorldTime {s0['world']} - last harvest {s0['last_harvest']} = "
                               f"{s0['world'] - s0['last_harvest']} of {REFRESH_LEN} world s in the save, written "
                               f"{age:.0f} s before")
           if wait else "already back by the save's clocks" if s0["harvested"] else "today's harvest is unused")

    if not o["run"]:  # --no-run: the wait was the whole of it; a pause-menu save shows the flag the clock cleared
        job.result["screens"] = []
        if not o["save"]:  # br-cycle.sh saves and quits next and checks that save
            if not h.window_state().get("running"):  # closed during the wait (3 Dec 13:37: another job quit it)
                job.fail("a new harvest", "the game was closed during the refresh wait: its own save on the way out "
                                          "was written before the harvest came back; run the new day again")
            job.ok("a new harvest", "no pit run (--no-run): the harvest is back by the save's clocks; the save + "
                                    "quit that follows writes it")
            return
        from . import pause
        data1 = pause.to_main_menu(game, job, "save through the pause menu")
        game.step_continue(job)
        s1 = read_day(data1)
        job.result["after"] = dict(s1, sha1=sha1_bytes(data1))
        if s1["harvested"] is not False:
            job.fail("a new harvest", f"no pit run: the save shows DidHarvestToday {s1['harvested']!r} (WorldTime "
                                      f"{s1.get('world')} - last harvest {s1.get('last_harvest')}, needs {REFRESH_LEN})")
        job.ok("a new harvest", f"no pit run: DidHarvestToday {s0['harvested']} -> false (WorldTime {s1.get('world')} "
                                f"- last harvest {s1.get('last_harvest')} >= {REFRESH_LEN}), battles {s0['battles']} -> "
                                f"{s1['battles']}")
        return

    # 2. walk the screens: town -> (the pit) -> run -> pause -> Abandon -> confirm -> town. With the job agent every
    # screen is watched on the game PC (screens_wait: small boxes, every 50 ms) and acted on the moment it shows; a
    # full capture comes back only when none of them shows (then the Python classifier: main menu, harvest mode,
    # other notices; an unknown screen still stops the job unclicked).
    fast = getattr(h, "agent", False) and hasattr(h, "call") and o.get("agent_screens", True)
    if fast:
        tpls, payload, screens = agent_screens(cfg)
        h.call("screens_set", payload, templates=tpls)
    in_run = False
    t_unknown = None
    last = None           # slow path: (screen, frame key) of the last action; fast path: the screen acted on last
    same = 0
    n = 0
    t_run = None
    seen = []
    first = True
    while True:
        det, png = {}, None
        if fast:
            wait_ms = 1500 if first else int(o["unknown_wait"] * 1000)
            r, png = h.call("screens_wait", screens=screens, **{"not": last or ""}, not_ms=RETRY_MS if last else 0,
                            every_ms=50, timeout_ms=wait_ms, png="miss", timeout=wait_ms / 1000 + 60)
            if r.get("found"):
                st, det = r["screen"], r
            else:
                st, det = classify(png, cfg)
                if st == "unknown" and not first:  # nothing known for unknown_wait already
                    keep(job, "unknown", png)
                    job.keep_screenshot(png)
                    job.fail("screens", f"after {' -> '.join(seen) or 'the start'} the screen is not one this job "
                                        f"knows for {o['unknown_wait']:.0f} s ({r.get('scores')}); nothing clicked "
                                        "there. Frame unknown.png kept")
            first = False
        else:
            png = look(game, job, o, f"nd{n:02d}")
            if not png:
                job.fail("look", "the agent returned no screenshot")
            st, det = classify(png, cfg)
        if st == "unknown":
            if t_unknown is None:
                t_unknown = clock()
                if png:
                    keep(job, f"nd{n:02d}-unknown", png)
            if clock() - t_unknown > o["unknown_wait"]:
                if png:
                    keep(job, "unknown", png)
                    job.keep_screenshot(png)
                job.fail("screens", f"after {' -> '.join(seen) or 'the start'} the screen is not one this job knows "
                                    f"for {o['unknown_wait']:.0f} s ({det.get('scores')}); nothing clicked there. "
                                    "Frame unknown.png kept")
            game.sleep(o["look_every"])
            continue
        t_unknown = None
        if not seen or seen[-1] != st:
            seen.append(st)
            how = f" after {det['waited_ms']} ms, {det.get('looks')} looks" if "waited_ms" in det else ""
            job.ok(f"screen: {st}", "seen" + how + (f" ({det['dialog']})" if st == "dialog" else ""))
            if png:
                keep(job, f"nd{n:02d}-{st}", png)

        if st == "town" and in_run:
            break
        if n >= MAX_ACTIONS:
            job.fail("screens", f"still not back in the town after {n} actions ({' -> '.join(seen)}); stopped")

        if st == "menu":
            game.step_continue(job)
            last, n = None, n + 1
            continue
        if st == "dialog":
            png, st, det = harvest.close_notices(game, job, png, st, det, harvest.options({"park": o["park"]}),
                                                 "close the notices")
            last, n = None, n + 1
            continue
        if st in ("harvest", "harvest-moved"):
            if seen != [st] or n:  # only as the job's first screen (a dry run leaves harvest mode open)
                job.fail("screens", "harvest mode opened during the walk; stopped")
            if fast and "buttons" in det:  # seen by the agent: Esc closes it; the next wait must find the town
                h.desktop_steps([["key", "ESCAPE", 60], ["move", *o["park"], 0]])
                job.log("harvest mode was open (a dry run leaves it so): Esc")
                last, n = st, n + 1
                continue
            leave_harvest_mode(game, job, o, cfg)
            seen, last, n = [], None, n + 1
            continue
        if st == "town":
            spec, name = cfg.get("town") or {}, "town"
        elif st.startswith("dialog_"):
            spec, name = {"action": ["click", "cool"], "phase": "any"}, st
        else:
            spec, name = cfg["screens"][st], st
        if spec.get("phase", "any") == "in_run" and not in_run:
            in_run = True
            t_run = clock()
            job.ok("in the pit run", f"{st}")
        if fast and "buttons" in det:
            steps = fast_steps(det, name, spec, job, o)
            if last == st:  # still there RETRY_MS after its action: act again, at most SAME_LIMIT times
                same += 1
                if same >= SAME_LIMIT:
                    job.fail("screens", f"the {st} screen was still there {RETRY_MS} ms after each of {same} tries of "
                                        f"{spec.get('action')}: the input is not reaching the game (Mouse Without "
                                        "Borders?); stopped")
            else:
                same = 0
            last = st
        else:
            steps = action_steps(png, cfg, name, spec, job, o, h)
            frame_key = _frame_key(png)
            if isinstance(last, tuple) and last[0] == st and abs(last[1] - frame_key) < 0.5:
                same += 1
                if same >= SAME_LIMIT:
                    keep(job, "stuck", png)
                    job.fail("screens", f"the {st} screen did not change after {same} tries of {spec.get('action')}: "
                                        "the input is not reaching the game (Mouse Without Borders?); stopped")
            else:
                same = 0
            last = (st, frame_key) if not fast else st
        r = h.desktop_steps(steps)
        if r.get("stopped"):
            job.fail("screens", f"the agent stopped the step list on the {st} screen: {r['stopped']}")
        job.log(f"{st}: {spec.get('action')} ({' ; '.join(' '.join(map(str, s)) for s in steps)})")
        n += 1

    job.result["screens"] = seen
    if t_run is not None:
        job.result["run_secs"] = round(clock() - t_run, 1)

    # 3. the proof, from the save and the town. The game writes the save when the run starts (DidHarvestToday false
    # then) and not again on the way back, so the pause-menu save makes the save on disk current (NumBattlesPlayed
    # + 1). Abandon does not pass the day: BuildingMgr.PassDay (CurDay + 1) is not called, so CurDay is reported,
    # not required (3 Dec: day 34 before and after, the harvest available again).
    if o["save"]:
        from . import pause
        data1 = pause.to_main_menu(game, job, "save through the pause menu")
        game.step_continue(job)
    else:
        data1 = game.read_save()
    s1 = read_day(data1)
    job.result["after"] = dict(s1, sha1=sha1_bytes(data1))
    if s1["harvested"] is not False:
        job.fail("a new harvest", f"the save shows DidHarvestToday {s1['harvested']!r}, not false: no new harvest "
                                  f"(WorldTime {s1.get('world')} - last harvest {s1.get('last_harvest')}, needs "
                                  f"{REFRESH_LEN})")
    if o["save"] and s1["battles"] != s0["battles"] + 1:
        job.fail("a new harvest", f"NumBattlesPlayed {s0['battles']} -> {s1['battles']}, not + 1: the run did not "
                                  "count")
    if not o["save"]:  # br-cycle.sh: it saves and quits right after and reads that save; the walk ended in the town
        job.ok("a new harvest", f"DidHarvestToday {s0['harvested']} -> false (the save the game wrote at the run's "
                                f"start), CurDay {s0['day']} -> {s1['day']}; the town is back")
        return
    png = look(game, job, o, "town-after")
    keep(job, "town-after", png)
    st, det = classify(png, cfg)
    if st == "dialog":
        png, st, det = harvest.close_notices(game, job, png, st, det, harvest.options({"park": o["park"]}),
                                             "close the notices")
    if st != "town" or not det.get("harvest_available"):
        job.fail("a new harvest", f"the screen reads {st!r}, harvest button bright: {det.get('harvest_available')} "
                                  f"(95th percentile {det.get('harvest_button_p95')}); frame town-after.png kept")
    job.result["harvest_button_p95"] = det.get("harvest_button_p95")
    job.ok("a new harvest", f"DidHarvestToday {s0['harvested']} -> false, battles {s0['battles']} -> "
                            f"{s1['battles']}, CurDay {s0['day']} -> {s1['day']}; the Harvest button is bright "
                            f"({det.get('harvest_button_p95')})")


def leave_harvest_mode(game, job, o, cfg=None):
    """Harvest mode open (a dry run leaves it so): Esc once, then the town view must show; anything else stops the job.
    Esc in harvest mode closes it to the town (3 Dec 05:10, live). Returns True when it closed harvest mode."""
    cfg = cfg or load_config() or {"screens": {}, "order": [], "dir": os.path.dirname(CONFIG)}
    png = look(game, job, o, "start")
    st, det = classify(png, cfg)
    if st not in ("harvest", "harvest-moved"):
        return False
    keep(job, "harvest-mode", png)
    r = game.host.desktop_steps([["key", "ESCAPE", 60], ["wait", 700], ["move", *o["park"], 100], ["shot", "after-esc"]])
    png = r["shots"].get("after-esc")
    st, det = classify(png, cfg) if png else ("unknown", {})
    for _ in range(4):  # the town fades back in
        if st == "town":
            break
        game.sleep(0.4)
        png = look(game, job, o, "after-esc")
        st, det = classify(png, cfg)
    keep(job, "after-esc", png)
    if st != "town":
        job.fail("leave harvest mode", f"harvest mode was open; after Esc the screen reads {st!r}, not the town: "
                                       "stopped. Frame after-esc.png kept")
    job.ok("leave harvest mode", "harvest mode was open (a dry run leaves it so): Esc, the town view is back")
    return True


def agent_screens(cfg):
    """(templates, payload, screens) for the agent's screens_set / screens_wait: every screen of the config (its
    template and its buttons) in the config's order, then the notices While You Were Gone and a character unlock
    (tools/harvest_aim's dialog titles and their Cool button), then the town (the sidebar, and its Play button lit)."""
    import numpy as np
    ha = _ha()
    tpls, chunks, off = [], [], 0

    def add(name, arr, search, mn, bright):
        nonlocal off
        a = np.ascontiguousarray(arr, dtype=np.float32)
        th, tw = a.shape
        tpls.append({"name": name, "w": int(tw), "h": int(th), "off": off, "search": [int(v) for v in search],
                     "min": float(mn), "bright": float(bright)})
        chunks.append(a.tobytes())
        off += int(tw * th)

    def pad(box, p=8):
        x0, y0, x1, y1 = box
        return [max(0, x0 - p), max(0, y0 - p), min(ha.W, x1 + p), min(ha.H_PX, y1 + p)]

    screens = []
    for name in cfg.get("order") or list(cfg["screens"]):
        s = cfg["screens"][name]
        add(name, _tpl(cfg, s["template"]), s["search"], s.get("min", MATCH_MIN), s.get("bright", BRIGHT_MIN))
        btns = []
        for bn, b in (s.get("buttons") or {}).items():
            add(f"{name}.{bn}", _tpl(cfg, b["template"]), b["search"], b.get("min", MATCH_MIN), b.get("bright", 0))
            btns.append({"name": bn, "tpl": f"{name}.{bn}"})
        screens.append({"name": name, "tpl": name, "buttons": btns})
    cool = ha.ref_image("harvest_cool.png")
    for kind in ("away", "unlock"):
        d = ha.DIALOGS[kind]
        x0, y0, x1, y1 = d["title"]
        add(f"dialog_{kind}", ha.ref_image(f"dialog_{kind}.png"), (x0 - 30, y0 - 30, x1 + 30, y1 + 30),
            ha.DIALOG_TITLE_MIN, ha.DIALOG_BRIGHT_MIN)
        add(f"dialog_{kind}.cool", cool, d["cool"], 0.9, ha.DIALOG_BRIGHT_MIN)
        screens.append({"name": f"dialog_{kind}", "tpl": f"dialog_{kind}",
                        "buttons": [{"name": "cool", "tpl": f"dialog_{kind}.cool"}]})
    # harvest mode (a dry run leaves it open): its "Harvest Clock" label; handled only as the job's first screen
    add("harvest", ha.ref_image("harvest_clock.png"), pad(ha.CLOCK_BOX), 0.8, 0)
    screens.append({"name": "harvest", "tpl": "harvest", "buttons": []})
    add("town", ha.ref_image("town_sidebar_rearrange.png"), pad(ha.SIDEBAR_BOX), 0.8, TOWN_BRIGHT)
    btns = []
    for bn, b in ((cfg.get("town") or {}).get("buttons") or {}).items():
        add(f"town.{bn}", _tpl(cfg, b["template"]), b["search"], b.get("min", MATCH_MIN), b.get("bright", 0))
        btns.append({"name": bn, "tpl": f"town.{bn}"})
    screens.append({"name": "town", "tpl": "town", "buttons": btns})
    return tpls, b"".join(chunks), screens


def fast_steps(det, name, spec, job, o):
    """The step list for one screen's action from the agent's answer (its buttons' centres where it found them)."""
    act = spec.get("action") or []
    park = ["move", *o["park"], 0]
    pre = [["wait", int(spec.get("settle_ms", SETTLE_MS))]] if spec.get("settle_ms", SETTLE_MS) else []
    if not act:
        job.fail("screens", f"no action configured for the {name} screen: stopped")
    if act[0] == "key":
        return pre + [["key", act[1], 60], park]
    if act[0] == "click":
        b = (det.get("buttons") or {}).get(act[1])
        if not det.get("buttons_ok") or not b:
            job.fail("screens", f"the {name} screen does not look as recorded: its buttons scored "
                                f"{det.get('buttons')} (NCC, x, y, 95th percentile); nothing clicked")
        return pre + [["tap", int(b[1]), int(b[2]), TAP_HOVER_MS], park]
    if act[0] == "click_at":
        return pre + [["tap", int(act[1]), int(act[2]), TAP_HOVER_MS], park]
    job.fail("screens", f"the {name} screen's action {act} needs a full capture (no agent path)")


def look_only(game, job, o, cfg=None):
    """--look: one screenshot, classified and kept; no input (the cursor is not even moved)."""
    cfg = cfg or load_config() or {"screens": {}, "order": []}
    cfg.setdefault("dir", os.path.dirname(CONFIG))
    if hasattr(game.host, "set_client"):  # the game monitor, as the walk reads it (and cut() cuts from)
        game.host.set_client(False)
    r = game.host.desktop_steps([["shot", "look"]])
    png = r["shots"].get("look")
    keep(job, "look", png)
    job.keep_screenshot(png)
    st, det = classify(png, cfg)
    job.result["look"] = {"screen": st, "details": {k: v for k, v in det.items() if k != "camera"}}
    data = game.read_save()
    sd = read_day(data)
    job.ok("look", f"screen {st}; save: day {sd['day']}, harvested today {sd['harvested']}, harvests "
                   f"{sd['harvests']}, battles {sd['battles']}; frame look.png "
                   f"(scores {json.dumps(det.get('scores'))[:300]})")


def _frame_key(png):
    """A cheap fingerprint of a frame (mean grey of a 1/16 thumbnail), to tell an unchanged screen."""
    ha = _ha()
    g = ha.gray(ha.load_rgb(png))[::16, ::16]
    return float(g.mean())


def action_steps(png, cfg, name, spec, job, o, host):
    """The step list for one screen's action. Actions (spec["action"]):
      ["key", K]                      a key (helper/agent/BxpAgent.cs VK names)
      ["click", BUTTON]               every button of the screen found, then a click at BUTTON's centre where found
      ["click_at", X, Y]              a click at a fixed point of a screen told by its title (an upgrade card, whose
                                      picture varies)
      ["hover_click", X, Y, CARD]     move to (X, Y), look, the card template CARD (a screen in the config) must show
                                      there, then click at (X, Y); for a building on the town map (AGENTS.md: hover
                                      to read the card before any click on the map)
    each followed by spec["after_ms"] (default 800) and a park of the cursor."""
    act = spec.get("action") or []
    wait = int(spec.get("after_ms", 800))
    park = ["move", *o["park"], 150]
    if not act:
        job.fail("screens", f"no action configured for the {name} screen: stopped")
    if act[0] == "key":
        return [["key", act[1], 60], ["wait", wait], park]
    if act[0] == "click":
        ha = _ha()
        found, ok = find_buttons(ha.gray(ha.load_rgb(png)), cfg, spec)
        if not ok or act[1] not in found:
            job.fail("screens", f"the {name} screen does not look as recorded: its buttons scored {found}; nothing "
                                "clicked")
        x, y = found[act[1]]["centre"]
        return [["click", x, y, wait], park]
    if act[0] == "click_at":
        return [["click", int(act[1]), int(act[2]), wait], park]
    if act[0] == "hover_click":
        x, y, card = int(act[1]), int(act[2]), act[3]
        r = host.desktop_steps([["move", x, y, 700], ["shot", "hover"]])
        hp = r["shots"].get("hover")
        keep(job, f"hover-{name}", hp)
        ha = _ha()
        sc, p95, _, _ = _match(ha.gray(ha.load_rgb(hp)), cfg, cfg["screens"][card])
        if sc < cfg["screens"][card].get("min", MATCH_MIN):
            job.fail("screens", f"hovering ({x}, {y}) on the {name} screen does not show the {card} card (NCC "
                                f"{sc:.2f}); nothing clicked. Frame hover-{name}.png kept")
        return [["move", x, y, 100], ["click", x, y, wait], park]
    job.fail("screens", f"unknown action {act} for the {name} screen")


def report(job):
    r = job.to_json()
    res = r.get("result", {})
    lines = ["", "Step timings (seconds):"]
    for s in r["steps"]:
        lines.append(f"  {s['name']:34s} {s.get('secs', '-'):>7}   at {s.get('at')}")
    b, a = res.get("before") or {}, res.get("after") or {}
    if b:
        lines.append(f"harvested today {b.get('harvested')} -> {a.get('harvested')}; battles {b.get('battles')} -> "
                     f"{a.get('battles')}; day {b.get('day')} -> {a.get('day')}")
    if res.get("screens"):
        lines.append("screens: " + " -> ".join(res["screens"]))
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------ templates

def cut(frame, name, box, buttons=(), action=None, phase="any", note="", path=None, pad=40):
    """Add (or replace) a screen in data/ref/newday.json: the template newday_<name>.png cut from frame at box
    (x0, y0, x1, y1 in game-monitor pixels), searched within pad px of it; buttons: [(bname, box)]."""
    from PIL import Image
    path = path or CONFIG
    ref = os.path.dirname(path)
    im = Image.open(frame).convert("RGB")
    W, H = im.size

    def one(fname, b):
        im.crop(tuple(b)).save(os.path.join(ref, fname))
        return {"template": fname, "search": [max(0, b[0] - pad), max(0, b[1] - pad), min(W, b[2] + pad),
                                              min(H, b[3] + pad)], "at": list(b)}
    c = {"screens": {}, "order": []}
    if os.path.exists(path):
        with open(path) as f:
            c = json.load(f)
    s = one(f"newday_{name}.png", box)
    if buttons:
        s["buttons"] = {bn: one(f"newday_{name}_{bn}.png", bb) for bn, bb in buttons}
    if action:
        s["action"] = action
    s["phase"] = phase
    s["note"] = note
    s["source"] = os.path.basename(frame)
    c["screens"][name] = s
    if name not in c.setdefault("order", []):
        c["order"].append(name)
    with open(path, "w") as f:
        json.dump(c, f, indent=1)
        f.write("\n")
    return s


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m helper.newday")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cut", help="add a screen template to data/ref/newday.json from a game-monitor frame")
    c.add_argument("frame")
    c.add_argument("name")
    c.add_argument("box", nargs=4, type=int)
    c.add_argument("--button", nargs=5, action="append", default=[], metavar=("NAME", "X0", "Y0", "X1", "Y1"))
    c.add_argument("--action", nargs="+", help='e.g. key ESCAPE | click BUTTON | click_at X Y | hover_click X Y CARD')
    c.add_argument("--phase", choices=PHASES, default="any")
    c.add_argument("--note", default="")
    k = sub.add_parser("classify", help="classify saved frames (no game needed)")
    k.add_argument("frames", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "cut":
        act = a.action
        if act and act[0] == "click_at":
            act = ["click_at", int(act[1]), int(act[2])]
        if act and act[0] == "hover_click":
            act = ["hover_click", int(act[1]), int(act[2]), act[3]]
        s = cut(a.frame, a.name, a.box, [(b[0], [int(v) for v in b[1:]]) for b in a.button], act, a.phase, a.note)
        print(json.dumps(s, indent=1))
        return 0
    cfg = load_config()
    if cfg is None:
        print("data/ref/newday.json or a template is missing", file=sys.stderr)
        return 2
    for f in a.frames:
        with open(f, "rb") as fh:
            st, det = classify(fh.read(), cfg)
        print(f"{f}: {st} {json.dumps(det.get('scores'))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
