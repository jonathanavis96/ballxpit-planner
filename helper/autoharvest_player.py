"""Auto-harvest inside the helper, for any player, on their own game PC (3 Dec: "the same auto-harvest
inside the helper .exe for any player"). OFF by default: the website's Fully automated mode has the switch
(POST /api/autoharvest {"on": true|false}; GET /api/autoharvest says what it is doing). The setting is kept in the
helper's config.json ("auto_harvest"). The harvest itself reads the game's memory as every helper harvest does (the
aim, helper/aimread.py; the state and town before each click, helper/memcheck.py) and writes the aim (helper/aimwrite.py).

Same safeguards as the maintainer's own (helper/autoharvest.py), without anything only his setup has (no memory trace, no recording, no Downloads, no tmux loop, no game lock across sessions: the helper's own one-job lock):
  - the player has been away 10 minutes: no keyboard or mouse input on this PC (GetLastInputInfo), and no moving
    controller (checked again by the agent);
  - the game window is the one in front (it is never brought to the front over another window);
  - a harvest is ready by the save's clocks (600 world seconds after the last one), and the Harvest button is lit
    (the harvest job refuses a dimmed one);
  - the game shows the town (the harvest job reads the screen and stops, pressing nothing, on anything else);
  - from the moment it starts, any input by the player (keys, mouse, a controller, the cursor moved before a click)
    or switching it off stops it before the next thing it would press.
It harvests the town as it is with its own last launch (asis_plan, as tools/cycle_plan.py asis builds it; the harvest
job's own red-preview check runs before anything is pressed): nothing moved, nothing spent.

Cheap: while it is off nothing runs. While on, one look a minute in this process (two Windows calls, no window, no
capture); the save is read only once the player has been away 10 minutes and the game is in front; the job agent
(helper/agent.py connect_local) starts only for a harvest.

Local mode on Windows only (the helper on the game PC). The screen reading needs NumPy, SciPy and Pillow, as the
harvest job does; without them the switch says so and stays off.
"""
import datetime
import glob
import os
import shutil
import sys
import threading
import time

from .config import ROOT

AWAY_SECS = 600
KEEP_JOBS = 5              # auto-harvest job folders kept (screenshots and decoded saves: tens of MB each)
EVERY = 60                 # seconds between looks while on
REFRESH_LEN = 600
WAIT = {"not in front": 120, "failed": 300, "busy": 60}


def win_probe():
    """{idle_s, fg_is_game} from this process (the player's session): GetLastInputInfo and the foreground window's
    process name. No window titles, no capture."""
    import ctypes
    from ctypes import wintypes as w
    u, k = ctypes.windll.user32, ctypes.windll.kernel32

    class LII(ctypes.Structure):
        _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]
    k.GetTickCount.restype = w.DWORD
    u.GetForegroundWindow.restype = w.HWND
    k.OpenProcess.restype = w.HANDLE
    li = LII()
    li.cbSize = ctypes.sizeof(LII)
    ok = u.GetLastInputInfo(ctypes.byref(li))
    now = k.GetTickCount()
    idle = (now - li.dwTime) & 0xFFFFFFFF if ok else 0
    if idle > 2 ** 31:  # input between the two reads: never "away" by mistake
        idle = 0
    name = ""
    hwnd = u.GetForegroundWindow()
    if hwnd:
        pid = w.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            try:
                buf = ctypes.create_unicode_buffer(1024)
                n = w.DWORD(1024)
                if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                    name = os.path.basename(buf.value)
            finally:
                k.CloseHandle(h)
    vw, vh = screen_px(u)
    return {"idle_s": idle / 1000.0, "fg_is_game": name.lower() == "balls.exe", "screen": [vw, vh]}


def asis_plan(raw):
    """The town as the save holds it, its own last launch and worker order: tools/cycle_plan.py make("asis") without
    its red-preview subprocess (the harvest job checks the preview itself, in this process, before any press)."""
    import math
    import sys
    tools = os.path.join(ROOT, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import harvest_aim
    import save_layout
    from decode_save import arr, enum_name
    from enums import CHAR_TYPE
    root = save_layout.parse(raw)
    x, aim = save_layout.current_launch(root)
    save_layout.check_launch(root, (x, aim))  # SaveError when the writer would refuse it
    ang = math.degrees(math.atan2(aim[1], aim[0]))
    tw = harvest_aim.TILE
    order = [enum_name(CHAR_TYPE, c) for c in arr(root.get("CharWorkerOrder")) or []]
    return {"kind": "asis", "aim_mode": "scripted", "note": "the town as the save holds it, its own last launch",
            "launch_exact": {"x_world": x, "aim": [aim[0], aim[1]], "angle_deg": ang, "order": order},
            "launch": {"x_world": round(x, 3), "x_tile": round(x / tw, 2), "angle_deg": round(ang, 2)}}


def screen_px(u):
    """The desktop's size in real pixels (SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN), as the agent sees it: this thread is
    made DPI-aware for the two calls only (a scaled display otherwise reads smaller than it is)."""
    import ctypes
    old = None
    try:
        u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        old = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2 (Windows 10 1703+)
    except (AttributeError, OSError):
        pass
    try:
        return u.GetSystemMetrics(78), u.GetSystemMetrics(79)
    finally:
        if old:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))


def missing_parts():
    """Why it cannot run on this helper, or None."""
    if os.name != "nt":
        return "the auto-harvest runs only in the helper on the game PC (Windows)"
    for mod in ("numpy", "scipy", "PIL"):
        try:
            __import__(mod)
        except ImportError:
            if getattr(sys, "frozen", False):
                return ("this helper download does not include the game-screen reading the harvest needs yet; the "
                        "helper run from source does (Python with NumPy, SciPy and Pillow)")
            return ("reading the game's screen needs NumPy, SciPy and Pillow (py -m pip install numpy scipy pillow, "
                    "then start the helper again)")
    return None


class PlayerAutoHarvest:
    """The switch, the minute look and the harvest. game: the helper's Game (local mode); cfg/config_path: where the
    switch is kept. probe/start_agent/clock/unsupported are for the tests."""

    def __init__(self, game, cfg, config_path=None, probe=None, start_agent=None, clock=time.time, unsupported=None,
                 every=EVERY):
        self.game, self.cfg, self.config_path = game, cfg, config_path
        self.probe = probe or win_probe
        self.start_agent = start_agent or self._start_local_agent
        self.clock = clock
        self.every = every
        # None: decided here (local mode on Windows with the packages); False: supported (tests, the pretend PC); a
        # string: why not
        self._unsupported = unsupported
        self.state = {"reason": "off", "detail": "switched off", "last_tick": None, "next_look_at": 0,
                      "harvest_due_at": None, "last_harvest": None, "fail_streak": 0, "recent": []}
        self.lock = threading.Lock()
        self.save_lock = threading.Lock()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.thread = None

    # ---------------------------------------------------------------------------------------- the switch
    @property
    def on(self):
        return bool(self.cfg.get("auto_harvest", False))

    def unsupported(self):
        if self._unsupported is False:
            return None
        if self._unsupported:
            return self._unsupported
        if self.cfg.get("mode") != "local":
            if self.devpc():
                return None
            return "the auto-harvest runs only when the helper is on the game PC (local mode)"
        return missing_parts()

    def devpc(self):
        """Remote mode with ~/bin/bxp-game: the maintainer's helper on the dev PC, the game on the game PC. The switch then runs
        helper/autoharvest.py's tick (the game lock, the ssh look, the agent's checks and guard) every minute, in
        this process: the same harvest as the systemd timer, which stays for the loop and tests."""
        if self.cfg.get("mode") != "remote":
            return False
        from . import autoharvest
        return os.path.exists(autoharvest.BXP_GAME)

    def set(self, on):
        """Switch it on or off (kept in config.json). Off stops a running harvest before its next press."""
        why = self.unsupported()
        if on and why:
            raise ValueError(why)
        with self.save_lock:
            self.cfg["auto_harvest"] = bool(on)
            if self.config_path:
                from . import config
                config.set_value("auto_harvest", bool(on), self.config_path)
            if self.devpc():  # the the dev PC job (a subprocess) and the timer watch the kill-switch file: the
                from . import autoharvest  # site's switch writes it, so off stops a running job before its next press
                if on:
                    try:
                        os.remove(autoharvest.OFF_FILE)
                    except FileNotFoundError:
                        pass
                else:
                    os.makedirs(os.path.dirname(autoharvest.OFF_FILE), exist_ok=True)
                    open(autoharvest.OFF_FILE, "a").close()
        with self.lock:
            self.state.update(reason="on" if on else "off", detail="switched on: the first look within a minute"
                              if on else "switched off", next_look_at=0)
        self.wake.set()
        return self.status()

    def status(self):
        if self.unsupported() is None and self.devpc():
            return self._devpc_status()
        with self.lock:
            s = dict(self.state)
        iso = (lambda t: datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds") if t else None)  # noqa: E731
        return {"on": self.on, "supported": self.unsupported() is None, "why_unsupported": self.unsupported(),
                "reason": s["reason"], "detail": s["detail"], "last_tick": iso(s["last_tick"]),
                "next_look_at": iso(s["next_look_at"]) if s["next_look_at"] > self.clock() else None,
                "harvest_due_at": iso(s["harvest_due_at"]), "last_harvest": s["last_harvest"],
                "fail_streak": s["fail_streak"], "recent": list(s["recent"][-5:]), "away_secs": AWAY_SECS}

    def _note(self, reason, detail="", wait=0):
        with self.lock:
            self.state.update(reason=reason, detail=detail, last_tick=self.clock())
            if wait:
                self.state["next_look_at"] = self.clock() + wait
        return reason

    # ---------------------------------------------------------------------------------------- the minute look
    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="auto-harvest")
            self.thread.start()
        return self

    def close(self):
        self.stop.set()
        self.wake.set()

    def _loop(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as e:  # never kills the helper
                self._note("failed", f"{type(e).__name__}: {e}", WAIT["failed"])
            self.wake.wait(self.every)
            self.wake.clear()

    def tick(self):
        """One look; returns the reason. Runs the harvest (and waits for it) when everything holds."""
        if not self.on:
            return "off"
        why = self.unsupported()
        if why:
            return self._note("unsupported", why)
        if self.devpc():
            return self._devpc_tick()
        if self.clock() < self.state["next_look_at"]:
            return "waiting"
        if self.game.game_lock.locked():
            return self._note("busy", "another job of the helper is running", WAIT["busy"])
        p = self.probe()
        if not p.get("fg_is_game"):
            return self._note("not in front", "the game is not the window in front (or not running): it is never "
                                              "brought to the front", WAIT["not in front"])
        idle = p.get("idle_s") or 0
        if idle < AWAY_SECS:
            return self._note("you are here", f"last input {idle:.0f} s ago; it harvests after {AWAY_SECS // 60} "
                                              "minutes away", AWAY_SECS - idle + 5)
        from .autoharvest import clocks, due_in
        try:
            data = self.game.read_save()
            mt = os.path.getmtime(self.game.save_path()) if self.game.host.mode == "local" else self.clock()
        except Exception as e:
            return self._note("no save", f"the save could not be read: {e}", WAIT["failed"])
        c = clocks(data)
        left = due_in(c, max(0.0, self.clock() - mt))
        if left is None:
            return self._note("no save", "the save has no harvest clocks", WAIT["failed"])
        with self.lock:
            self.state["harvest_due_at"] = self.clock() + left
        if left > 0:
            return self._note("not ready", f"the next harvest is ready in {left:.0f} s", max(5, left))
        return self._harvest()

    # ---------------------------------------------------------------------------------------- the dev PC (remote)
    def _devpc_tick(self):
        """helper/autoharvest.py tick, holding this helper's one-job lock meanwhile, so a Harvest now from the site
        answers busy rather than driving the game beside it (bxp-game's lock keeps the loop and workers out)."""
        from . import autoharvest
        if not self.game.game_lock.acquire(blocking=False):
            return self._note("busy", "another job of the helper is running", WAIT["busy"])
        try:
            if self.cfg.get("ssh_host") and os.environ.get("BALLXPIT_SSH_HOST") != self.cfg["ssh_host"]:
                os.environ["BALLXPIT_SSH_HOST"] = self.cfg["ssh_host"]  # autoharvest.ssh_host() and its job read it
            r = autoharvest.tick()
        finally:
            self.game.game_lock.release()
        self._prune_jobs(keep=autoharvest.KEEP_VIDEOS)  # the job folders and plans of its harvests, as its videos
        self._prune_dirs(os.path.join(ROOT, "data", "now"), "*-auto", autoharvest.KEEP_VIDEOS,
                         name_re=r"\d{8}-\d{6}-auto")  # the shared data/now: only the auto-harvest's own folders
        return self._note(r, "")

    def _devpc_status(self):
        from . import autoharvest
        d = autoharvest.status_dict()
        reason = {"he is there": "you are here", "harvest failed": "harvest failed"}.get(d.get("reason"),
                                                                                            d.get("reason"))
        if d.get("reason") == "off":  # the kill switch file: an emergency stop for the loop and tests
            reason, d["detail"] = "off", f"the kill switch file is present ({autoharvest.OFF_FILE})"
        lh = d.get("last_harvest") or None
        t = (lambda v: v.replace(" ", "T", 1) if isinstance(v, str) else v)  # noqa: E731  ISO for the page
        timer = bool(d.get("timer_active")) and d.get("on")  # the systemd timer (loop and tests) with no kill switch
        off_reason, off_detail = (("timer", "the the dev PC timer still harvests on its own: switch on and off here "
                                            "to stop it (that writes the kill-switch file)") if timer else
                                  ("off", "switched off"))
        return {"on": self.on, "supported": True, "why_unsupported": None, "where": "devpc",
                "reason": reason if self.on else off_reason, "detail": d.get("detail") if self.on else off_detail,
                "last_tick": t(d.get("last_tick")), "next_look_at": t(d.get("next_look_at")),
                "harvest_due_at": t(d.get("harvest_due_at")),
                "last_harvest": {"at": t(lh.get("at")), "job": lh.get("job"), "status": "done"} if lh else None,
                "fail_streak": d.get("fail_streak", 0), "recent": d.get("recent_harvests", []),
                "away_secs": autoharvest.AWAY_SECS, "kill_switch_file": not d.get("on"),
                "timer_active": d.get("timer_active"), "loops_running": d.get("loops_running"),
                "game_lock": d.get("game_lock")}

    # ---------------------------------------------------------------------------------------- the harvest
    def _start_local_agent(self):
        from .agent import local_agent_host
        return local_agent_host()

    def _drop_job(self, job):
        self.game.jobs.pop(job.id, None)
        shutil.rmtree(job.dir, ignore_errors=True)

    def _prune_jobs(self, keep=KEEP_JOBS):
        """Only the newest `keep` auto-harvest job folders stay (each holds screenshots and decoded saves)."""
        for d in self._prune_dirs(self.game.jobs_dir, "*-autoharvest-*", keep):
            self.game.jobs.pop(os.path.basename(d), None)

    @staticmethod
    def _prune_dirs(parent, pattern, keep, name_re=None):
        """Remove all but the newest `keep` folders matching pattern (and name_re, the whole name), whose names start
        with the time; returns them."""
        import re
        dirs = sorted(d for d in glob.glob(os.path.join(glob.escape(parent), pattern)) if os.path.isdir(d)
                      and (name_re is None or re.fullmatch(name_re, os.path.basename(d))))
        gone = dirs[:-keep] if keep else dirs
        for d in gone:
            shutil.rmtree(d, ignore_errors=True)
        return gone

    def _harvest(self):
        from . import harvest
        from .autoharvest import Skip, guard_host
        from .jobs import Busy, Game
        out = {}

        def run(j):
            j.no_memory = True   # no memory reads here (its end check, helper/pause.py, reads the screen instead)
            host = self.start_agent()
            try:
                g2 = Game(self.game.cfg, host, sleep=self.game.sleep, jobs_dir=self.game.jobs_dir)
                g2.host_is_player = True
                guard_host(host, switched_off=lambda: not self.on, where="the website's Auto-harvest switch")
                host.call("guard", on=True)
                host.guard_armed = True
                try:
                    idle, _ = host.call("idle")
                    if idle.get("touched") or (idle.get("idle_ms") or 0) / 1000 < AWAY_SECS \
                            or (idle.get("idle_ms") or 0) > 2 ** 31:
                        raise Skip("you are here", AWAY_SECS, "input on this PC just before the harvest")
                    if not idle.get("fg_is_game"):
                        raise Skip("not in front", WAIT["not in front"], "the game is not the window in front")
                    if not idle.get("game_on_game_monitor"):  # partly off every screen: it cannot be read or clicked
                        raise Skip("unsupported screen", 3600, "the game window is not wholly on the screen")
                    if idle.get("pads_connected"):  # a controller is not in GetLastInputInfo: is it moving?
                        w, _ = host.call("pads_watch", ms=3000, timeout=30)
                        if w.get("changed") or host.call("idle")[0].get("touched"):
                            raise Skip("you are here", AWAY_SECS, "a controller is in use")
                except Skip as s:
                    out["skip"] = s
                    j.ok("auto-harvest checks", f"not now: {s.detail}")
                    return
                plan = asis_plan(g2.read_save())
                why_restart = None
                try:   # a game session past the frame rate's exact window is started again first (fixeddt.safe_secs)
                    from . import memtrace
                    from .autoharvest import physics_time, restart_reason
                    why_restart = restart_reason(g2, plan, physics_time(memtrace.probe(host)))
                except Exception:   # an older agent, no town in memory: harvested as it is
                    why_restart = None
                o = harvest.options({"mode": "save", "apply_layout": False, "launch_if_closed": False,
                                     "record": False, "trim": False, "downloads": False, "mem_trace": False,
                                     "evidence": False, "restart": why_restart or False})
                harvest.validate(plan, o)
                j.ok("auto-harvest checks", f"away {idle.get('idle_ms', 0) / 1000:.0f} s; the town as it is, its "
                                            f"own last launch (x tile {plan['launch']['x_tile']}, "
                                            f"{plan['launch']['angle_deg']} degrees)")
                harvest.run(g2, j, plan, o)
                from .now import note_forecast_vs_actual
                note_forecast_vs_actual(j)
            finally:
                try:
                    if getattr(host, "guard_armed", False):
                        host.guard_armed = False
                        host.call("guard", on=False)
                except Exception:
                    pass
                host.close()
        try:
            job = self.game.start("autoharvest", run, {"auto": True})
        except Busy:
            return self._note("busy", "another job of the helper is running", WAIT["busy"])
        job.thread.join()
        r = job.to_json()
        if "skip" in out:  # nothing happened: no folder kept for it
            self._drop_job(job)
            s = out["skip"]
            return self._note(s.reason, s.detail, s.wait)
        self._prune_jobs()
        line = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "job": job.id, "status": r["status"],
                "forecast_vs_actual": r.get("result", {}).get("forecast_vs_actual"),
                "gathered": r.get("result", {}).get("gathered")}
        said = " ".join([str(s.get("detail")) for s in r.get("steps", [])] + list(r.get("log", [])))
        with self.lock:
            self.state["recent"] = (self.state["recent"] + [line])[-20:]
        if r["status"] == "done":
            with self.lock:
                self.state.update(last_harvest=line, fail_streak=0)
            return self._note("harvested", f"job {job.id}", REFRESH_LEN - 30)
        if "UserActive" in said:
            return self._note("you are here", f"input on this PC during the harvest: stopped (job {job.id})",
                              AWAY_SECS)
        if "SwitchedOff" in said:
            return self._note("off", f"switched off during the harvest: stopped (job {job.id})")
        with self.lock:
            self.state["fail_streak"] = n = self.state["fail_streak"] + 1
        bad = [s for s in r.get("steps", []) if not s.get("ok")]
        return self._note("harvest failed", f"job {job.id}: " + (f"{bad[-1]['name']}: {bad[-1].get('detail')}"
                                                                  if bad else "see the job"),
                          min(3600, WAIT["failed"] * 2 ** (n - 1)))
