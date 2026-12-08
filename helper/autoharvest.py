"""The auto-harvest: harvest the maintainer's town by itself, every 10 minutes, while the game is open and he is away
(asked 3 Dec 2026 ~10:10). A systemd user timer runs `tick` every 60 s (scripts/autoharvest.sh install).

    python3 -m helper autoharvest tick [--dry-run]   one check; when everything holds, the job under ~/bin/bxp-game
    python3 -m helper autoharvest job [--dry-run]    the job itself (needs the game lock: tick takes it)
    python3 -m helper autoharvest status [--json]    on/off, the last tick and why it did or did not harvest, when
                                                     the harvest is due, the next look at the game PC, the last harvests

It harvests only when ALL of these hold, and sends no input at all otherwise:
  1. the kill switch ~/.config/bxp/autoharvest-off is absent;
  2. the accuracy loop is not running (its tmux session `loop2` is gone or ~/.cache/cc-spawn/loop2/DONE exists): while it
     runs, its harvests ARE the auto-harvests (BXP_AUTOHARVEST_LOOPS: other session names, comma-separated);
  3. the game lock (~/bin/bxp-game, ~/.cache/ballxpit/game.lock) is free;
  4. a harvest is due by the save's clocks (DidHarvestToday false, or WorldTime - LastHarvestWorldTime plus the time
     since the save was written >= 600 world s: BuildingMgr.GetHarvestRefreshLen; tools/harvest_back.py);
  5. the game (Balls) runs on the game PC, its window is on the game monitor and is the foreground window (the agent never
     brings it to the front: the right monitor is his work desktop), and the town is open with no menu
     (BaseMgr.CurState kNormal, read-only from the game's memory: helper/memtrace.probe);
  6. nobody has touched the game PC for 10 minutes: GetLastInputInfo in his session (keyboard, mouse, and the input Mouse
     Without Borders sends) through the job agent.
Then it arms the agent's input guard (helper/agent/BxpAgent.cs "guard"): from that moment any input that is not the
agent's own stops the job at the next input it would send (or before it closes or starts the game), so if he touches
the PC mid-job nothing more is pressed.

Cheap first: 1-3 on this PC only; 4 from the last copy of the save (no ssh until it says due); then one ssh (session
0, no desktop, no window) for "is the game running" and the save's time, copying the save only when it changed; 5-6
with the job agent, under the game lock. A check that fails because he is there waits until he could have been away
10 minutes (600 s minus his idle time) before it asks again; other refusals wait a few minutes.

The harvest: the town as it is and its own last launch (tools/cycle_plan.py asis: no building moves, nothing spent),
unless a plan of today in data/now passed the gate (tools/cycle_gate.py) and is newer than the last harvest: then that
plan (its positions and launch are written, as br-now.sh does). It records like br-now.sh (the save copy and plan in
data/now/<time>-auto/, the job in helper/jobs/, the memory trace, the trimmed recording, forecast vs actual), but not to
Downloads; one line per harvest goes to harvests.log, and only the last 20 auto-harvests' videos are kept (the trimmed
one; the untrimmed one is removed once the trimmed one exists).

State: ~/.local/state/bxp-autoharvest/ (BXP_AUTOHARVEST_STATE): state.json (the last check and when the next may
ask the game PC), checks.log (one line whenever the reason changes), harvests.log, save.yankai (the last save copy).
"""
import datetime
import json
import os
import subprocess
import sys
import time

from .config import ROOT

REFRESH_LEN = 600            # world seconds from one harvest to the next (BuildingMgr.GetHarvestRefreshLen)
# nobody's input on the game PC for this long (the override is for dry-run tests; never below a minute)
AWAY_SECS = max(60, int(os.environ.get("BXP_AUTOHARVEST_AWAY_SECS") or 600))
KEEP_VIDEOS = 20
SAVE_REL = "AppData/LocalLow/Kenny Sun/BALL x PIT/meta1.yankai"
OFF_FILE = os.path.expanduser("~/.config/bxp/autoharvest-off")
LOCK_FILE = os.path.expanduser("~/.cache/ballxpit/game.lock")
BXP_GAME = os.path.expanduser("~/bin/bxp-game")
CC_SPAWN = os.path.expanduser("~/.cache/cc-spawn")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
# how long to leave the game PC alone after a refusal (seconds); "away" is computed from his idle time
BACKOFF = {"game closed": 300, "not in front": 300, "off monitor": 300, "not in town": 300, "not due": 60,
           "failed": 300, "ssh": 120, "controller": 300}
GUARDED_OPS = ("steps", "click", "menu_continue", "quit", "launch")  # ops that press, close or start something


def state_dir():
    d = os.environ.get("BXP_AUTOHARVEST_STATE") or os.path.expanduser("~/.local/state/bxp-autoharvest")
    os.makedirs(d, exist_ok=True)
    return d


def ssh_host():
    return os.environ.get("BALLXPIT_SSH_HOST") or "gamepc"


def _now_text():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_state():
    try:
        with open(os.path.join(state_dir(), "state.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    p = os.path.join(state_dir(), "state.json")
    with open(p + ".tmp", "w") as f:
        json.dump(st, f, indent=1)
    os.replace(p + ".tmp", p)


def note(st, reason, wait=0, detail=""):
    """Record a check's outcome: state.json always, checks.log when the reason changes."""
    now = time.time()
    st["last_check"] = {"at": _now_text(), "reason": reason, "detail": detail}
    st["last_tick"] = st["last_check"]["at"]
    if wait:  # the next look at the game PC (tick's own checks on this PC run every time)
        st["next_ask_at"] = now + wait
    if st.get("last_reason") != reason:
        with open(os.path.join(state_dir(), "checks.log"), "a") as f:
            f.write(f"{_now_text()} {reason}" + (f": {detail}" if detail else "") +
                    (f" (next look at the game PC in {wait:.0f} s)" if wait else "") + "\n")
        st["last_reason"] = reason
    save_state(st)
    return reason


# ------------------------------------------------------------------------------------------------ conditions 1-4
def loops_running():
    """The accuracy loop's tmux sessions that run without a DONE file (their harvests are the auto-harvests)."""
    names = [n.strip() for n in (os.environ.get("BXP_AUTOHARVEST_LOOPS") or "loop2").split(",") if n.strip()]
    out = []
    for n in names:
        if os.path.exists(os.path.join(CC_SPAWN, n, "DONE")):
            continue
        r = subprocess.run(["tmux", "has-session", "-t", f"={n}"], capture_output=True)
        if r.returncode == 0:
            out.append(n)
    return out


def lock_free():
    """Whether nobody holds the game lock right now (a non-blocking flock, released at once)."""
    import fcntl  # here, not at the top: a player's Windows helper imports this module (autoharvest_player.py)
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    with open(LOCK_FILE, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(f, fcntl.LOCK_UN)
        return True


def lock_inherited():
    """Whether THIS process holds the game lock: one of its open files is the lock file (the fd bxp-game took the
    lock on, inherited) and the lock is held. Someone else holding it is not enough (review 3, should-fix 1)."""
    try:
        want = os.stat(LOCK_FILE)
        fds = os.listdir("/proc/self/fd")
    except OSError:
        return False
    for fd in fds:
        try:
            s = os.stat(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if (s.st_dev, s.st_ino) == (want.st_dev, want.st_ino):
            return not lock_free()
    return False


def lock_holder():
    try:
        with open(os.path.expanduser("~/.cache/ballxpit/game.holder")) as f:
            return f.read().strip() or "?"
    except OSError:
        return "?"


def clocks(data):
    """{harvested, world, last_harvest, harvests} of save bytes."""
    tools = os.path.join(ROOT, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import save_layout
    r = save_layout.parse(data)
    return {"harvested": r.get("DidHarvestToday"), "world": r.get("WorldTime"),
            "last_harvest": r.get("LastHarvestWorldTime"), "harvests": r.get("NumHarvests")}


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def due_in(c, age):
    """Seconds until the harvest is back, from a save's clocks and the seconds since it was written (0: due now; None:
    the save lacks the clocks). The world clock runs about 1 s a second with the game open and is credited for closed
    time on load, so 0.95 of the save's age counts (as helper/newday.py's refresh_wait)."""
    if c.get("harvested") is False:
        return 0
    if not (_int(c.get("world")) and _int(c.get("last_harvest"))):
        return None
    left = REFRESH_LEN - (c["world"] - c["last_harvest"]) - int(0.95 * max(0.0, age))
    return max(0, left)


PS_PEEK = r"""
$f = Join-Path $env:USERPROFILE 'AppData\LocalLow\Kenny Sun\BALL x PIT\meta1.yankai'
$i = Get-Item -LiteralPath $f -ErrorAction SilentlyContinue
$p = @(Get-Process -Name Balls -ErrorAction SilentlyContinue).Count
$m = if ($i) { ([DateTimeOffset]$i.LastWriteTimeUtc).ToUnixTimeMilliseconds() } else { 0 }
$n = if ($i) { $i.Length } else { 0 }
'BXP {0} {1} {2} {3}' -f $p, $m, $n, ([DateTimeOffset]::UtcNow).ToUnixTimeMilliseconds()
"""


def peek(host):
    """One ssh in session 0 (no desktop): {running, mtime_ms, size, now_ms} on the game PC's clock."""
    import base64
    enc = base64.b64encode(PS_PEEK.encode("utf-16-le")).decode("ascii")
    r = subprocess.run(["ssh"] + SSH_OPTS + [host, "powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                                             enc], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("BXP ")), None)
    if r.returncode or not line:
        raise RuntimeError(f"ssh {host} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-300:]}")
    _, p, m, n, now = line.split()
    return {"running": int(p) > 0, "mtime_ms": int(m), "size": int(n), "now_ms": int(now)}


def copy_save(host, dst):
    tmp = dst + ".tmp"
    r = subprocess.run(["scp", "-q"] + SSH_OPTS + [f"{host}:{SAVE_REL}", tmp], capture_output=True, text=True,
                       timeout=120, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise RuntimeError(f"scp of the save failed: {r.stderr.strip()[-300:]}")
    os.replace(tmp, dst)


# ------------------------------------------------------------------------------------------------ tick
def tick(dry_run=False, force=False, run_job=None):
    """One check (the timer's). Returns the reason (a short word or phrase) for the log; runs the job when due.
    force: ignore the wait set by an earlier refusal (the stage-0 checks still apply)."""
    st = load_state()
    if os.path.exists(OFF_FILE):
        return note(st, "off", detail=f"kill switch {OFF_FILE}")
    loops = loops_running()
    if loops:
        return note(st, "loop running", detail=f"tmux {', '.join(loops)}: its harvests are the auto-harvests")
    if not lock_free():
        return note(st, "game lock held", detail=lock_holder())
    now = time.time()
    if not force and now < st.get("next_ask_at", 0):  # the last reason stays what status shows
        st["last_tick"] = _now_text()
        save_state(st)
        return "waiting"
    cache = st.get("save") or {}
    # 4 from the last copy, before any ssh: the game PC's clock offset from the last peek
    if cache.get("clocks") and cache.get("mtime_ms"):
        age = (now * 1000 + cache.get("clock_offset_ms", 0) - cache["mtime_ms"]) / 1000
        left = due_in(cache["clocks"], age)
        if left and left > 30 and not force:
            return note(st, "not due", wait=left - 20,
                        detail=f"by the last save copy the harvest is back in {left:.0f} s")
    host = ssh_host()
    try:
        pk = peek(host)
    except Exception as e:
        return note(st, "ssh failed", wait=BACKOFF["ssh"], detail=str(e))
    if not pk["running"]:
        return note(st, "game closed", wait=BACKOFF["game closed"], detail="Balls is not running on the game PC")
    if pk["mtime_ms"] != cache.get("mtime_ms") or not os.path.exists(os.path.join(state_dir(), "save.yankai")):
        dst = os.path.join(state_dir(), "save.yankai")
        try:
            copy_save(host, dst)
            with open(dst, "rb") as f:
                cache = {"mtime_ms": pk["mtime_ms"], "size": pk["size"], "clocks": clocks(f.read())}
        except Exception as e:
            return note(st, "ssh failed", wait=BACKOFF["ssh"], detail=f"save copy: {e}")
    cache["clock_offset_ms"] = pk["now_ms"] - int(time.time() * 1000)
    st["save"] = cache
    age = (pk["now_ms"] - pk["mtime_ms"]) / 1000
    left = due_in(cache["clocks"], age)
    if left is None:
        return note(st, "save unreadable", wait=BACKOFF["failed"], detail=f"no harvest clocks in {cache['clocks']}")
    if left > 0 and not force:
        return note(st, "not due", wait=max(1, left - 20),
                    detail=f"the harvest is back in {left:.0f} s (save {age:.0f} s old, {cache['clocks']})")
    save_state(st)
    # 5-6 and the harvest: the job, under the game lock
    if not lock_free():
        return note(st, "game lock held", detail=lock_holder())
    before = (st.get("last_check") or {}).get("at")
    rc, out = (run_job or _run_job)(dry_run)
    st = load_state()  # the job wrote its outcome
    if rc == 75:
        return note(st, "game lock held", detail="taken just before the job: " + lock_holder())
    if rc not in (0, 3) and (st.get("last_check") or {}).get("at") == before:  # it died without a word: back off
        st["fail_streak"] = n = st.get("fail_streak", 0) + 1
        return note(st, "job failed", wait=min(3600, BACKOFF["failed"] * 2 ** (n - 1)),
                    detail=f"the job exited {rc} without recording why; journalctl --user -u bxp-autoharvest")
    return st.get("last_check", {}).get("reason") or f"job exited {rc}"


def _run_job(dry_run):
    cmd = [sys.executable, "-m", "helper", "autoharvest", "job"] + (["--dry-run"] if dry_run else [])
    if not os.environ.get("BXP_GAME_HELD"):
        if not os.path.exists(BXP_GAME):  # never without the game lock
            note(load_state(), "no game lock", wait=BACKOFF["failed"], detail=f"{BXP_GAME} is missing")
            return 3, None
        # BXP_GAME_NOWAIT: exit 75 instead of queueing when someone took the lock since lock_free()
        cmd = [BXP_GAME, "autoharvest" + (" dry-run" if dry_run else ""), "env", "BXP_GAME_HELD=1"] + cmd
    r = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, BXP_GAME_NOWAIT="1"))
    return r.returncode, None


# ------------------------------------------------------------------------------------------------ the job
class Skip(Exception):
    def __init__(self, reason, wait, detail):
        super().__init__(f"{reason}: {detail}")
        self.reason, self.wait, self.detail = reason, wait, detail


def guard_host(host, switched_off=None, where=None):
    """Wrap host.call: before an op that presses, closes or starts something, ask the agent whether anyone else used
    the PC since the guard was armed (the agent's own check covers input sent inside an op), and stop when the
    auto-harvest was switched off meanwhile. switched_off: a callable (default: the kill switch file exists);
    where: what to name in that message (default the file)."""
    switched_off = switched_off or (lambda: os.path.exists(OFF_FILE))
    where = where or OFF_FILE
    if getattr(host, "guarded", False):
        return host
    orig = host.call
    host.guarded = True

    def call(op, payload=b"", timeout=60, **args):
        if op in GUARDED_OPS and getattr(host, "guard_armed", False):
            if switched_off():  # switched off mid-job (the phone page's switch): nothing more is pressed
                from .host import HostError
                raise HostError(f"SwitchedOff: the auto-harvest was switched off ({where}): stopped before {op}")
            h, _ = orig("idle")
            if h.get("touched"):
                from .host import HostError
                raise HostError(f"UserActive: someone used the PC {h.get('touched_ms_ago')} ms ago: stopped before "
                                f"{op}")
        return orig(op, payload, timeout, **args)
    host.call = call
    return host


def check_live(game, st):
    """Conditions 5-6 and 4 again, through the agent. Raises Skip; returns the save bytes and its clocks."""
    h = game.host
    idle, _ = h.call("idle")
    if idle.get("touched"):
        raise Skip("he is there", AWAY_SECS, "input on the game PC since the job started")
    if not idle.get("running"):
        raise Skip("game closed", BACKOFF["game closed"], "Balls is not running")
    if idle.get("game_on_game_monitor") is False:
        raise Skip("off monitor", BACKOFF["off monitor"], "the game window is not on the game monitor")
    if not idle.get("fg_is_game"):
        raise Skip("not in front", BACKOFF["not in front"],
                   "another window is in front" + (" on the right monitor" if idle.get("fg_on_game_monitor") is False
                                                  else " on the game monitor") + "; the job never takes the focus")
    idle_ms = idle.get("idle_ms") or 0
    idle_s = 0 if idle_ms > 2 ** 31 else idle_ms / 1000  # a wrapped reading is never "away"
    if idle_s < AWAY_SECS:
        raise Skip("he is there", AWAY_SECS - idle_s + 5, f"last input on the game PC {idle_s:.0f} s ago "
                                                          f"(needs {AWAY_SECS} s)")
    if idle.get("pads_connected"):  # a controller is not in GetLastInputInfo: is it moving? (the guard is armed)
        w, _ = h.call("pads_watch", ms=3000, timeout=30)  # 50 ms samples for 3 s: a player holding a stick moves
        if w.get("changed") or h.call("idle")[0].get("touched"):
            raise Skip("controller", BACKOFF["controller"], f"a game controller is in use "
                                                            f"({idle.get('pads_connected')} connected)")
    from . import memtrace
    try:
        pr = memtrace.probe(h)
    except Exception as e:
        raise Skip("not in town", BACKOFF["not in town"], f"the town is not loaded (memory read: {e})")
    if pr.get("town"):  # the probe answers without a town (the main menu)
        raise Skip("not in town", BACKOFF["not in town"], f"the town is not loaded (memory read: {pr['town']})")
    if pr.get("base_state") != 0:
        raise Skip("not in town", BACKOFF["not in town"],
                   f"BaseMgr.CurState {pr.get('base_state')} (not kNormal: a menu, harvest mode or a dialog)")
    data = game.read_save()
    snap, _ = h.call("snapshot", meta=h.join(game.save_dir(), "meta1.yankai"), caches=[])
    mt = (snap.get("save") or {}).get("mtime")
    pc_now = (snap.get("t_unix_ms") or time.time() * 1000) / 1000  # the game PC's own clock
    age = max(0.0, pc_now - float(mt)) if mt else 0.0
    c = clocks(data)
    left = due_in(c, age)
    if left is None or left > 0:
        raise Skip("not due", max(BACKOFF["not due"], (left or 0) - 20),
                   f"the harvest is back in {left} s by the save ({c}, {age:.0f} s old)")
    st["save"] = dict(st.get("save") or {}, clocks=c)
    return data, c, {"idle_s": round(idle_s), "base_state": pr.get("base_state"), "save_age_s": round(age),
                     "physics_time": physics_time(pr)}


SESSION_MARGIN = 600   # game seconds kept clear of a rate's exact window: the harvest itself and the steps before it


def physics_time(pr):
    """TimeMgr._physicsTime (game seconds since the game started, f32) from a memory probe, or None (an older agent)."""
    b = pr.get("physics_time_bits")
    if not isinstance(b, int) or isinstance(b, bool):
        return None
    import struct
    v = struct.unpack("<f", struct.pack("<i", b))[0]
    return round(v, 3) if v == v and v >= 0 else None


def restart_reason(game, plan, pt):
    """Why the game must be started again before this harvest, or None: its session (pt, _physicsTime) is within
    SESSION_MARGIN of the exact window of the frame rate the harvest will use (fixeddt.safe_secs: past it the f32 sum
    rounds a worker's 0.3 s launch gap to another frame than the forecast's)."""
    if pt is None:
        return None
    from . import fixeddt, framerate
    try:
        fast = bool((getattr(game, "cfg", None) or {}).get("fast_harvest", False))
        c = fixeddt.choose(None, "auto", (plan or {}).get("frame_dt"), measure_now=False, fast=fast,
                           settings=None if fast else framerate.read_settings(game.host))
    except Exception:
        return None
    if not c:
        return None
    safe = fixeddt.safe_secs(c["hz"])
    if pt + SESSION_MARGIN < safe:
        return None
    return (f"the game's session is {pt:.0f} game s, past the {safe:.0f} s that {c['hz']:g} fps stays exact "
            f"(less {SESSION_MARGIN} s)")


def plan_dirs():
    out = []
    for d in (os.path.join(ROOT, "data", "now"), os.path.expanduser("~/code/ballxpit/data/now")):
        if os.path.isdir(d) and os.path.realpath(d) not in [os.path.realpath(x) for x in out]:
            out.append(d)
    return out


def gated_plan_today(last_harvest_unix, used=()):
    """The newest plan.json of today in data/now that passes tools/cycle_gate.py and its own search's acceptable mark,
    is not a launch-only plan, was made after the last harvest and was not used by an auto-harvest yet; else None.
    (path, plan)."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import cycle_gate
    from . import harvest
    today = datetime.date.today().strftime("%Y%m%d")
    best = None
    for d in plan_dirs():
        for name in os.listdir(d):
            p = os.path.join(d, name, "plan.json")
            if not name.startswith(today) or name.endswith("-auto") or not os.path.isfile(p):
                continue
            mt = os.path.getmtime(p)
            if mt <= last_harvest_unix or os.path.realpath(p) in used or (best and mt <= best[0]):
                continue
            try:
                with open(p) as f:
                    plan = json.load(f)
            except (OSError, ValueError):
                continue
            # a plan its own search marked not acceptable is refused by harvest.validate (plan_refusal): skip it here,
            # or every tick would pick it again and fail until a newer plan or the next day
            if plan.get("kind") in ("asis", "launch") or not cycle_gate.gate(plan)[0] or harvest.plan_refusal(plan):
                continue
            best = (mt, p, plan)
    return (best[1], best[2]) if best else None


def prune_videos(keep=KEEP_VIDEOS):
    """Only the newest `keep` auto-harvests keep a video (the trimmed one; the untrimmed one goes once trimmed)."""
    d = os.path.join(ROOT, "recordings")
    if not os.path.isdir(d):
        return []
    jobs = {}
    for n in os.listdir(d):
        if n.startswith("harvest-") and "-autoharvest-" in n and n.endswith(".mp4"):
            jid = n[len("harvest-"):-len(".mp4")]
            jid = jid[:-len("-trimmed")] if jid.endswith("-trimmed") else jid
            jobs.setdefault(jid, []).append(n)
    gone = []
    for i, jid in enumerate(sorted(jobs, reverse=True)):
        names = jobs[jid]
        trimmed = f"harvest-{jid}-trimmed.mp4" in names
        for n in names:
            if i >= keep or (trimmed and not n.endswith("-trimmed.mp4")):
                os.remove(os.path.join(d, n))
                gone.append(n)
    return gone


def log_line(job, plan_desc, info, wall):
    r = job.to_json() if job else {}
    res = r.get("result", {})
    fva = res.get("forecast_vs_actual") or {}
    parts = [_now_text(), f"job {job.id if job else '-'}", r.get("status", "not started"), f"{wall:.0f} s", plan_desc]
    for k, v in fva.items():
        rg = v.get("range") or [None, None]
        parts.append(f"{k} {v.get('actual')} (forecast {v.get('forecast')}"
                     + (f" [{rg[0]}-{rg[1]}]" if rg[0] is not None else "") + ")"
                     + (f" + {v['later']} from the town's harvesters after" if v.get("later") else ""))
    if not fva and res.get("gathered"):
        parts.append(f"gathered {res['gathered']}")
    rl = res.get("recorded_launch")
    if rl:
        parts.append(f"launch recorded {rl['angle_deg']:.2f} deg ({rl['dangle']:+.3f})")
    if r.get("status") != "done":
        bad = [s for s in r.get("steps", []) if not s.get("ok")]
        if bad:
            parts.append(f"stopped at {bad[-1]['name']}: {str(bad[-1].get('detail'))[:200]}")
    if res.get("recording_trimmed") or res.get("recording"):
        parts.append(f"video {res.get('recording_trimmed') or res.get('recording')}")
    if info:
        parts.append(f"(away {info.get('idle_s')} s, save {info.get('save_age_s')} s old)")
    with open(os.path.join(state_dir(), "harvests.log"), "a") as f:
        f.write(" | ".join(parts) + "\n")
    return " | ".join(parts)


def job_main(dry_run=False, host=None, game=None):
    """Under the game lock: the checks through the agent, then the harvest. Exit code 0 when harvested (or a dry run
    that would have), 3 when a condition said no, 1 when the harvest failed."""
    st = load_state()
    t0 = time.monotonic()
    if os.path.exists(OFF_FILE):
        note(st, "off", detail=f"kill switch {OFF_FILE}")
        return 3
    if loops_running():
        note(st, "loop running", detail="its harvests are the auto-harvests")
        return 3
    from . import config, harvest
    from .jobs import Game
    own = host is None and game is None  # the agent this job started: closed at the end
    if own and not lock_inherited():  # only ever under ~/bin/bxp-game: the lock it took is inherited by this job
        note(st, "no game lock", detail=f"the job runs only under {BXP_GAME} (it holds {LOCK_FILE}); use "
                                        "scripts/autoharvest.sh tick, or bxp-game ... autoharvest.sh job")
        print(f"autoharvest: refused: not under the game lock ({LOCK_FILE}); run it through {BXP_GAME}",
              file=sys.stderr)
        return 3
    if game is None:
        cfg = dict(config.DEFAULTS, mode="remote", ssh_host=ssh_host(),
                   remote_work_dir=os.environ.get("BALLXPIT_REMOTE_DIR") or "ballxpit-helper")
        if not dry_run and os.path.exists(config.CONFIG_PATH):   # counted under this checkout's helper (helper/usage.py)
            from . import usage
            try:
                usage.start(config.load(config.CONFIG_PATH), config.CONFIG_PATH, what=None)
            except Exception:  # noqa: BLE001 (an unreadable config.json costs the count, never the harvest)
                pass
        if host is None:
            from .agent import make_agent_host
            host = make_agent_host(cfg)
        game = Game(cfg, host)
    guard_host(game.host)
    job = None
    plan_desc = ""
    info = {}
    try:
        # the guard is armed before the checks: input after this moment (keys, mouse, a controller) stops the job at the
        # next thing it would press, however long the plan takes to make (review B1)
        game.host.call("guard", on=True)
        game.host.guard_armed = True
        try:
            data, c, info = check_live(game, st)
        except Skip as s:
            note(st, s.reason, wait=s.wait, detail=s.detail)
            print(f"autoharvest: {s.reason}: {s.detail}")
            return 3
        print(f"autoharvest: everything holds ({info}); agent started in "
              f"{getattr(game.host, 'connect_secs', 0):.1f} s, checks done at {time.monotonic() - t0:.1f} s", flush=True)
        # the plan: today's gated plan made after the last harvest, else the town as it is with its own last launch
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import cycle_plan
        import save_layout
        last_unix = time.time() - info["save_age_s"] - max(0, (c["world"] or 0) - (c["last_harvest"] or 0))
        g = gated_plan_today(last_unix, used=st.get("used_plans", []))
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        d = os.path.join(ROOT, "data", "now", f"{ts}-auto")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "meta1.yankai"), "wb") as f:
            f.write(data)
        if g:
            path, plan = g
            plan_desc = f"plan {os.path.relpath(path, ROOT)} (gated, of today)"
        else:
            try:
                plan = cycle_plan.make("asis", data)
            except save_layout.SaveError as e:
                note(st, "plan refused", wait=BACKOFF["failed"], detail=str(e))
                log_line(None, f"as-is launch refused: {e}", info, time.monotonic() - t0)
                return 1
            path = os.path.join(d, "plan.json")
            plan_desc = (f"as is: x tile {plan['launch']['x_tile']}, {plan['launch']['angle_deg']} deg, "
                         f"order {len(plan['launch_exact'].get('order') or [])}")
        with open(os.path.join(d, "plan.json"), "w") as f:
            json.dump(plan, f, indent=1)
        print(f"autoharvest: {plan_desc}; save and plan in {os.path.relpath(d, ROOT)}", flush=True)
        if dry_run:
            note(st, "dry run", detail=f"would harvest now: {plan_desc}")
            print(f"autoharvest: dry run, nothing pressed ({time.monotonic() - t0:.1f} s)")
            return 0
        why_restart = restart_reason(game, plan, info.get("physics_time"))
        if why_restart:
            plan_desc += f"; restart first: {why_restart}"
            print(f"autoharvest: restarting the game first: {why_restart}", flush=True)
        o = harvest.options({"mode": "save", "apply_layout": bool(g), "launch_if_closed": False,
                             "restart": why_restart or False,
                             "record": os.environ.get("BXP_AUTOHARVEST_RECORD", "1") != "0",
                             "trim": True, "downloads": False, "mem_trace": None,
                             **({"angle_tol": float(os.environ["BXP_AUTOHARVEST_ANGLE_TOL"])}
                                if os.environ.get("BXP_AUTOHARVEST_ANGLE_TOL") else {})})
        harvest.validate(plan, o)
        from . import now

        def run(j):
            j.result["plan"] = os.path.relpath(path, ROOT)
            j.result["save_copy"] = os.path.relpath(os.path.join(d, "meta1.yankai"), ROOT)
            j.ok("auto-harvest checks", f"{info}; {plan_desc}")
            harvest.run(game, j, plan, o)
            now.note_forecast_vs_actual(j)
        job = game.start("autoharvest", run, dict(o, plan=os.path.relpath(path, ROOT)))
        print(f"autoharvest job {job.id}; frames and job.json in {job.dir}", flush=True)
        seen = 0
        while job.thread.is_alive() or seen < len(job.log_lines):
            lines = list(job.log_lines)
            for ln in lines[seen:]:
                print(ln, flush=True)
            seen = len(lines)
            time.sleep(0.5)
        r = job.to_json()
        print(now.report(job))
        if g and r["status"] == "done":
            st["used_plans"] = (st.get("used_plans", []) + [os.path.realpath(path)])[-50:]
        gone = prune_videos()
        line = log_line(job, plan_desc, info, time.monotonic() - t0)
        print("harvests.log: " + line + (f"\nvideos removed: {gone}" if gone else ""))
        if r["status"] == "done":
            st["last_harvest"] = {"at": _now_text(), "job": job.id}
            st["fail_streak"] = 0
            note(st, "harvested", wait=REFRESH_LEN - 30, detail=f"job {job.id}")
            return 0
        said = " ".join([str(s.get("detail")) for s in r.get("steps", [])] + list(r.get("log", [])))
        if "UserActive" in said:
            note(st, "he is there", wait=AWAY_SECS, detail=f"input on the game PC during job {job.id}: stopped")
        elif "SwitchedOff" in said:
            note(st, "off", detail=f"switched off during job {job.id}: stopped")
        elif "GameNotFront" in said:  # another window came in front (or the game closed): never a failure streak
            note(st, "not in front", wait=BACKOFF["not in front"],
                 detail=f"the game stopped being the window in front during job {job.id}: stopped")
        else:  # 5, 10, 20, 40 min, then hourly: a harvest that keeps failing is not retried every few minutes
            st["fail_streak"] = n = st.get("fail_streak", 0) + 1
            note(st, "harvest failed", wait=min(3600, BACKOFF["failed"] * 2 ** (n - 1)),
                 detail=f"job {job.id} ({n} in a row): see harvests.log")
        return 1
    except Exception as e:  # anything unforeseen: recorded, and the next try waits (5, 10, 20, 40 min, then hourly)
        import traceback
        traceback.print_exc()
        st["fail_streak"] = n = st.get("fail_streak", 0) + 1
        note(st, "harvest failed", wait=min(3600, BACKOFF["failed"] * 2 ** (n - 1)),
             detail=f"{type(e).__name__}: {str(e)[:300]} ({n} in a row)")
        log_line(job, f"{plan_desc or 'before the harvest'}: {type(e).__name__}: {str(e)[:200]}", info,
                 time.monotonic() - t0)
        return 1
    finally:
        try:
            if getattr(game.host, "guard_armed", False):
                game.host.guard_armed = False
                game.host.call("guard", on=False)
        except Exception:
            pass
        if own and hasattr(game.host, "close"):
            game.host.close()


def timer_active():
    """Whether the systemd user timer runs (None when systemctl cannot say)."""
    try:
        r = subprocess.run(["systemctl", "--user", "is-active", "bxp-autoharvest.timer"], capture_output=True,
                           text=True, timeout=10)
        return r.stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        return None


def status_dict():
    """What a switch or page shows (the phone page's Auto-harvest switch reads it: scripts/autoharvest.sh status
    --json). The kill switch file is the single source of truth for on/off: the switch writes or removes it."""
    st = load_state()
    now = time.time()
    lc = st.get("last_check") or {}
    cache = st.get("save") or {}
    due_at = None
    if cache.get("clocks") and cache.get("mtime_ms"):  # by the last save copy, on this PC's clock
        mtime = (cache["mtime_ms"] - cache.get("clock_offset_ms", 0)) / 1000
        left = due_in(cache["clocks"], now - mtime)
        if left is not None:
            due_at = now + left

    def iso(t):
        return datetime.datetime.fromtimestamp(t).isoformat(timespec="seconds") if t else None
    loops = loops_running()
    lines = []
    p = os.path.join(state_dir(), "harvests.log")
    if os.path.exists(p):
        with open(p) as f:
            lines = [ln.rstrip() for ln in f.readlines()[-5:]]
    on = not os.path.exists(OFF_FILE)
    return {
        "on": on, "kill_switch": OFF_FILE, "timer_active": (ta := timer_active()),
        "active": on and ta is not False,  # switched on and the timer installed: it will harvest when it can
        "last_tick": st.get("last_tick") or lc.get("at"), "last_check_at": lc.get("at"), "reason": lc.get("reason"), "detail": lc.get("detail"),
        "harvested_last_tick": lc.get("reason") == "harvested",
        "next_look_at": iso(st.get("next_ask_at") if st.get("next_ask_at", 0) > now else None),
        "harvest_due_at": iso(due_at), "harvest_due_now": due_at is not None and due_at <= now,
        "last_harvest": st.get("last_harvest"), "fail_streak": st.get("fail_streak", 0),
        "loops_running": loops, "game_lock": "free" if lock_free() else lock_holder(),
        "why_not": None if lc.get("reason") == "harvested" else
        ("switched off" if not on else f"the accuracy loop runs ({', '.join(loops)}): its harvests are the "
                                       "auto-harvests" if loops else lc.get("detail") or lc.get("reason")),
        "recent_harvests": lines}


def status(as_json=False):
    s = status_dict()
    if as_json:
        print(json.dumps(s, indent=1))
        return 0
    print(f"auto-harvest: {'ON' if s['on'] else 'OFF (' + s['kill_switch'] + ')'}; timer "
          f"{'active' if s['timer_active'] else 'not active' if s['timer_active'] is False else '?'}")
    print(f"last tick {s['last_tick']}: {s['reason']}" + (f" ({s['detail']})" if s['detail'] else ""))
    print(f"harvest due: {'now' if s['harvest_due_now'] else s['harvest_due_at'] or '?'}; next look at the game PC: "
          f"{s['next_look_at'] or 'next tick'}; loops running: {s['loops_running'] or 'none'}; game lock: "
          f"{s['game_lock']}")
    if s["last_harvest"]:
        print(f"last auto-harvest: {s['last_harvest']}")
    for ln in s["recent_harvests"]:
        print("  " + ln)
    return 0


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m helper autoharvest", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["tick", "job", "status"])
    ap.add_argument("--dry-run", action="store_true", help="every check, the plan made; nothing pressed")
    ap.add_argument("--force", action="store_true", help="tick: ignore the wait an earlier refusal set")
    ap.add_argument("--json", action="store_true", help="status: one JSON object (the phone page's switch reads it)")
    a = ap.parse_args(argv)
    os.environ.setdefault("BXP_MEM_TRACE", "1")
    if a.what == "status":
        return status(a.json)
    if a.what == "job":
        try:
            return job_main(dry_run=a.dry_run)
        finally:
            from . import usage
            usage.flush()   # the harvest's count, if any, on its way before the process ends
    t0 = time.monotonic()
    reason = tick(dry_run=a.dry_run, force=a.force)
    print(f"autoharvest tick: {reason} ({time.monotonic() - t0:.2f} s)")
    return 0
