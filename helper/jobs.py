"""What the helper does to the game: status, check, apply (write a layout), restore, backups.

`apply` is scripts/br-write-layout.sh in Python, with the same checks in the same order (see notes/save-writing.md):
  0. if the game runs: make it save through its pause menu (Esc -> Main Menu, helper/pause.py, once its templates are
     captured; until then the job says so and goes on), wait for meta1.yankai to change, then quit it normally
     (CloseMainWindow). Closing the window alone does not save: a write after it rolls the town back to the game's
     last own save;
  1. refuse while the game process (Balls) runs: it saves on its own and would overwrite the edit;
  2. refuse unless Steam Auto-Cloud holds the current local save (remotecache.vdf sha1 == meta1.yankai sha1),
     waiting up to cloud_wait seconds for Steam's exit sync;
  3. back up the whole save folder (on the game PC for remote mode, and in data/backups/<TS>/ here) and compare
     every hash, plus SHA1SUMS.txt and the plan;
  4. build the new meta1.yankai from that fresh copy with tools/save_layout.py (which verifies it);
  5. check again that the game is closed and meta1.yankai has not changed since the backup;
  6. upload as meta1.bxp-tmp, compare its sha1, rename it over meta1.yankai, compare again;
  7. relaunch through steam://rungameid/2062430, wait for the main menu, click Continue, and confirm the town
     loaded: the menu left, Player.log shows the save loaded without a load error, and the save read back has
     the planned positions. A screenshot is kept with the job.
`restore` is scripts/br-restore-save.sh: quit, refuse while running, check the backup's hashes, snapshot the
current folder, put meta1.yankai, meta1_backup.yankai and saveslotinfo.balls back stamped with the current time
(so Steam uploads them rather than pulling the cloud copy), check every hash, relaunch.
"""
import datetime
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback

from . import APP_ID, steps, usage
from .config import HOME_DIR, ROOT, backup_dir, menu_opts
from .harvestlog import HarvestLog, stamp_time
from .host import HostError, sha1_bytes, wait_until

sys.path.insert(0, os.path.join(ROOT, "tools"))
import save_buy  # noqa: E402
import save_layout  # noqa: E402

JOBS_DIR = os.path.join(HOME_DIR, "jobs")  # job logs and screenshots (next to the .exe when packaged)
RESTORE_FILES = ("meta1.yankai", "meta1_backup.yankai", "saveslotinfo.balls")
HELPER_FILES = {"SHA1SUMS.txt", "plan.json", "note.txt", "meta1.new.yankai", "buys.json"}  # written by the helper, not the game
ID_RE = re.compile(r"^[0-9A-Za-z_-]+$")
SKIP_SPLASH_AT = (0.86, 0.83)  # window fractions (2200, 1200 of 2560 x 1440): rock background, no menu button
# the main menu seen (its buttons drawn bright) -> the Continue click: was 1000 ms; 500 is still well after the menu's
# buttons are lit (the agent polls every 150 ms), and a click that does not take is reported, never repeated
MENU_SETTLE_MS = 500
LOAD_ERROR_MARKERS = ("SaveMgr:LoadMetaAtPath", "SaveMgr:LoadMetaInSlot", "SaveMgr:LoadMeta(")


# Said, never looped on, when a scripted click on the main menu does not register (2 December, four tries: Continue
# highlighted on hover, never pressed, while the game PC was driven through Mouse Without Borders from another PC).
MENU_NO_RESPONSE = ("the game did not respond to the scripted click. Please click Continue on the game PC yourself. If "
                    "you are using the game PC through Mouse Without Borders, scripted clicks there do not register "
                    "while your cursor is on it: move the cursor back to your own PC, then run this again.")



def load_earning(text, nth=None):
    """The idle credit of one load from Player.log: the "Earning <gap> seconds" line BuildingMgr.OnSaveLoaded logs, whose
    own stack trace names OnSaveLoaded 4 lines below it (every Player.log kept in data/backups, 2-3 Dec). `nth`: this
    load starts at the nth "OnSaveLoaded" in the log (1-based: the count before the click on Continue, plus one);
    None: the log's last load. Only a line after the previous load counts, so an older load's line is never taken
    for this one's. None when this load has none (or the log does not show it yet).
    Other messages logged inside OnSaveLoaded name it in their stack traces too and are not loads (since 7 Dec 16:49
    his town logs "kWheelwright (33: ...) is off screen" from RegisterBuilding, several times BEFORE the Earning line
    and hundreds after: 882 "OnSaveLoaded" in one log of one load. Counting those as loads lost every Earning line
    from then on, and the forecast fell back to the two-clock estimate: 8 Dec 05:02 11,223 s where the line said
    11,221, enough to move a tile's regrowth by two ticks)."""
    text = text or ""
    loads = [m.start() for m in re.finditer(r"OnSaveLoaded", text)]
    if not loads:
        return None
    if nth is not None and (nth < 1 or nth > len(loads)):
        return None

    def entry(k):
        """What the kth OnSaveLoaded (0-based) belongs to: ("earning", seconds), ("load", None) for a line of its
        own, ("other", None) for another message's stack trace (a Debug.Log from inside the load)."""
        lo = loads[k - 1] if k >= 1 else 0
        between = text[lo:loads[k]]
        cut = between.rfind("\n\n")          # this log entry only: Unity parts its entries with an empty line
        if cut >= 0:
            between = between[cut:]
        earn = re.findall(r"Earning (\d+) seconds", between)
        if earn:
            return "earning", int(earn[-1])
        return ("other", None) if "UnityEngine.Debug:Log" in between else ("load", None)

    if nth is None:
        for k in range(len(loads) - 1, -1, -1):   # the last load: its Earning line, or its own line without one
            kind, v = entry(k)
            if kind != "other":
                return v
        return None
    for k in range(nth - 1, len(loads)):          # this load: from its first OnSaveLoaded on
        kind, v = entry(k)
        if kind != "other":
            return v
    return None


EARNING_WAIT_S = 3   # seconds the load step waits for the game's Earning line when the load's first lines are others


class Refused(Exception):
    pass


class Busy(Exception):
    pass


# ------------------------------------------------------------------------------------------------ Steam cloud

def parse_vdf(text):
    """Valve KeyValues text -> nested dict (enough for remotecache.vdf and steam_autocloud.vdf)."""
    toks = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    pos = 0

    def block():
        nonlocal pos
        out = {}
        while pos < len(toks):
            s, brace = toks[pos]
            pos += 1
            if brace == "}":
                return out
            key = s
            if pos >= len(toks):
                break
            s2, b2 = toks[pos]
            pos += 1
            out[key] = block() if b2 == "{" else s2
        return out

    return block()


def cloud_sha(cache_text, name="meta1.yankai"):
    """sha1 Steam last synced for the save file `name`, from remotecache.vdf text."""
    d = parse_vdf(cache_text)
    for app in d.values():
        if isinstance(app, dict):
            for k, v in app.items():
                if isinstance(v, dict) and k.replace("\\", "/").lower().endswith("/" + name.lower()):
                    return (v.get("sha") or "").lower() or None
    return None


# ------------------------------------------------------------------------------------------------ jobs

class Job:
    listener = None  # called with each activity a job begins (helper/overlay.py)

    def __init__(self, kind, params=None, jobs_dir=JOBS_DIR):
        self.id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{kind}-{secrets.token_hex(3)}"
        self.kind = kind
        self.params = params or {}
        self.status = "running"
        self.steps = []
        self.log_lines = []
        self.result = {}
        self.plan = steps.plan(kind)   # what the player is told it will do (helper/steps.py)
        self.now = None                # the activity it is in: {"id", "text", "since"}
        self.mode = None               # helper/steptimes.py: "fast" or "normal" once the job knows (set_mode)
        self.step_secs = {}            # real seconds of each activity it ran (steptimes: the next countdowns)
        self.begun = []                # the activities in the order it began them
        self.created = time.time()
        self.finished = None
        self.stopping = None           # when it failed and began tidying up (stopped_now): the panel and the tray say so
        self.dir = os.path.join(jobs_dir, self.id)
        self.thread = None
        os.makedirs(self.dir, exist_ok=True)
        self.lock = threading.Lock()
        self.save_lock = threading.Lock()
        self.save()

    def to_json(self):
        with self.lock:
            return {"id": self.id, "kind": self.kind, "status": self.status, "steps": list(self.steps),
                    "log": list(self.log_lines), "result": dict(self.result), "created": self.created,
                    "finished": self.finished, "now": self.now_json(), "plan": list(self.plan),
                    "screenshot": os.path.exists(os.path.join(self.dir, "screenshot.png"))}

    def save(self):
        # Several threads save the same job (the job's own steps, the memory trace, the recording): each write goes
        # to its own temporary file and the writes are serialised, so one save can never rename away another's file
        # (3 Dec 21:09: FileNotFoundError on job.json.tmp marked a harvest that worked as failed).
        with self.save_lock:  # snapshot inside the lock too, so an older snapshot can never land after a newer one
            d = self.to_json()  # takes self.lock; nothing takes save_lock while holding self.lock, so no cycle
            tmp = os.path.join(self.dir, f"job.json.{os.getpid()}.{threading.get_ident()}.tmp")
            with open(tmp, "w") as f:
                json.dump(d, f, indent=1)
            os.replace(tmp, os.path.join(self.dir, "job.json"))

    def log(self, msg):
        with self.lock:
            self.log_lines.append(f"{datetime.datetime.now().strftime('%H:%M:%S')} {msg}")
        self.save()

    def doing(self, step):
        """The job begins the activity `step` (helper/steps.py): what the overlay and the website show. Work done beside
        the job (the backup while a search runs, helper/now.py) does not change it."""
        if (self.now and self.now["id"] == step) or (self.thread and threading.current_thread() is not self.thread):
            return
        with self.lock:
            t = time.time()
            self._ran(t)
            self.now = {"id": step, "text": steps.STEPS[step][0], "since": t}
            if step not in self.begun:
                self.begun.append(step)
        self.save()
        if Job.listener:
            try:
                Job.listener(step)
            except Exception as e:  # the panel must never disturb a job
                self.log(f"overlay: {type(e).__name__}: {e}")

    def _ran(self, t):
        """Add the activity now under way's seconds up to t to step_secs (call with the lock held)."""
        now = self.now
        if now:
            self.step_secs[now["id"]] = round(self.step_secs.get(now["id"], 0.0) + max(0.0, t - now["since"]), 2)

    def set_mode(self, mode):
        """The job runs in mode (helper/steptimes.py): every step's countdown seconds become the ones measured on this PC
        in that mode (else its defaults), and the job's own seconds are kept under it when it ends well."""
        from . import steptimes
        try:
            secs = steptimes.step_secs(mode)
        except Exception as e:   # the countdown, never a reason to stop
            self.log(f"step times: not read ({type(e).__name__}: {e})")
            return
        with self.lock:
            self.mode = mode
            self.plan = [dict(e, secs=secs.get(e["id"], e["secs"])) for e in self.plan]
        self.save()

    def _keep_times(self):
        """A job that ended well: its real seconds per step (and 0 for each step of its plan it passed over after its
        first one) into helper/steptimes.py's store, under its mode."""
        if self.mode is None or not self.begun or getattr(self, "_kept", False):
            return
        self._kept = True
        from . import steptimes
        ids = [e["id"] for e in self.plan]
        secs = dict(self.step_secs)
        if self.begun[0] in ids:
            for i in ids[ids.index(self.begun[0]):]:
                secs.setdefault(i, 0.0)
        try:
            steptimes.record(self.mode, secs, flight=self.result.get("harvest_flight"))
            self.result["step_secs"] = {"mode": self.mode, "secs": secs}
        except Exception as e:
            self.log(f"step times: not kept ({type(e).__name__}: {e})")

    def expect(self, step, secs_left):
        """The activity `step` (now under way) is expected to take secs_left seconds more: its plan entry's seconds become
        the time it has run so far plus that, so the countdown (overlay, website) follows the job's own estimate (the
        harvest at a fixed frame time: helper/harvest.py _harvest_eta)."""
        with self.lock:
            now = self.now
            ran = time.time() - now["since"] if now and now["id"] == step else 0.0
            self.plan = [dict(e, secs=round(ran + max(0.0, secs_left), 1)) if e["id"] == step else e for e in self.plan]
        self.save()

    def now_json(self):
        """The current activity with its place in the plan and the seconds left, or None (also once it ended)."""
        now = self.now
        if not now or self.status != "running":
            return None
        n, of, left = steps.progress(self.plan, now["id"], time.time() - now["since"])
        return dict(now, n=n, of=of, left=None if left is None else round(left))

    def _stamp(self):
        """(seconds since the job started, seconds since the previous step ended): every step carries both, so each
        job report shows where its time went."""
        at = time.time() - self.created
        secs = at - getattr(self, "_last_at", 0.0)
        self._last_at = at
        return round(at, 2), round(secs, 2)

    # plain: what happened in words a player understands (9 Dec: "every failure's first line in plain words, the
    # technical detail below it"). The site shows it first, the detail under it; the log line starts with it.
    def _step(self, name, ok, detail, plain):
        with self.lock:
            at, secs = self._stamp()
            st = {"name": name, "ok": ok, "detail": detail, "at": at, "secs": secs}
            if plain:
                st["plain"] = plain
            self.steps.append(st)
        said = f"{plain} [{detail}]" if plain else detail
        self.log(f"{'ok  ' if ok else 'FAIL'} {name} ({secs:.1f} s): {said}")

    def ok(self, name, detail="", plain=None):
        self._step(name, True, detail, plain)

    def fail(self, name, detail, plain=None):
        self._step(name, False, detail, plain)
        raise Refused(f"{name}: {detail}")

    def timings(self):
        """[(step, seconds it took, seconds since the job started)] of the steps so far."""
        with self.lock:
            return [(s["name"], s.get("secs"), s.get("at")) for s in self.steps]

    def keep_screenshot(self, png):
        with open(os.path.join(self.dir, "screenshot.png"), "wb") as f:
            f.write(png)
        self.save()

    def stopped_now(self):
        """The job failed and only tidies up from here (the trace and the recording kept, the frame time put back): the
        panel and the tray say it stopped at once, not when that is done (job 20261205-150142: "Harvesting" through ~30 s
        of copying after the summary step failed)."""
        if self.stopping is None and self.status == "running":
            self.stopping = time.time()

    def failed_step(self):
        """The name of the last step that failed, or ""."""
        with self.lock:
            return next((s["name"] for s in reversed(self.steps) if not s.get("ok")), "")

    def end(self, status):
        with self.lock:
            t = time.time()
            self._ran(t)
            self.now = dict(self.now, since=t) if self.now else None   # counted once, even if end() comes twice
            first = not getattr(self, "_ended", False)
            self._ended = True
            self.status = status
            self.finished = t
        if status == "done":
            self._keep_times()
        self.save()
        if first:
            usage.job_ended(self.kind, status)   # the anonymous usage counts (helper/usage.py): nothing when off


def load_job(job_id, jobs_dir=JOBS_DIR):
    if not ID_RE.match(job_id or ""):
        return None
    p = os.path.join(jobs_dir, job_id, "job.json")
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return None


# ------------------------------------------------------------------------------------------------ the game

def validate_plan(plan):
    """The page sends only a plan, never save bytes. Returns (target, types) or raises save_layout.SaveError."""
    if not isinstance(plan, dict):
        raise save_layout.SaveError("plan must be a JSON object")
    rows = plan.get("final") if "final" in plan else plan.get("moves")
    if not isinstance(rows, list):
        raise save_layout.SaveError("plan needs a 'final' list (or 'moves')")
    for e in rows:
        if not isinstance(e, dict) or not isinstance(e.get("id"), int) or isinstance(e.get("id"), bool):
            raise save_layout.SaveError(f"bad plan entry {str(e)[:80]}: needs an integer id")
        pos = e.get("pos" if "final" in plan else "to")
        if not (isinstance(pos, list) and len(pos) == 3 and all(isinstance(v, int) and not isinstance(v, bool)
                                                                for v in pos)):
            raise save_layout.SaveError(f"bad position for building {e['id']}: {pos!r} (want [x, y, rot] integers)")
    return save_layout.load_plan(plan)


# A guard against a malformed request, not a rule of the game: save_buy checks prices, stock and places itself. Was 200
# (#180, before bulk rows: "Replace all 25 Forests with 100 Grand Trees" + "Replace all 41 Boulders" alone is 210).
MAX_BUYS = 5000


def validate_buys(buys):
    """The page's purchases (tools/save_buy.py's items): a non-empty list of objects with a known kind. The rules
    themselves (prices, stock, places) are save_buy's, on the save as it is when the job writes."""
    if isinstance(buys, dict):
        buys = buys.get("buys")
    if not isinstance(buys, list) or not buys:
        raise save_layout.SaveError("buys must be a non-empty list of purchases")
    if len(buys) > MAX_BUYS:
        raise save_layout.SaveError(f"too many purchases in one go (over {MAX_BUYS:,})")
    def is_int(v):
        return isinstance(v, int) and not isinstance(v, bool)

    def ints(v, n):
        return isinstance(v, list) and len(v) in n and all(is_int(x) for x in v)

    for it in buys:
        if not isinstance(it, dict) or it.get("kind") not in ("upgrade", "build", "land", "dismantle", "move", "sell"):
            raise save_layout.SaveError(f"bad purchase {str(it)[:80]}: kind must be upgrade, build, land, dismantle, move or sell")
        # the shape of each field, so a hand-made request is refused here, before the game is touched (review of #180)
        k, bad = it["kind"], None
        if k in ("upgrade", "dismantle", "move") and not is_int(it.get("id")):
            bad = "id must be a whole number"
        elif k == "build" and (not isinstance(it.get("type"), str) or not ints(it.get("place"), (2, 3))):
            bad = "a build needs a type name and a place [x, y] or [x, y, rotation]"
        elif k == "build" and it.get("to_level") is not None and not is_int(it.get("to_level")):
            bad = "to_level must be a whole number"
        elif k == "land" and not ints(it.get("chunk"), (2,)):
            bad = "a plot needs a chunk [x, y]"
        elif k == "move" and not ints(it.get("to"), (2, 3)):
            bad = "a move needs to [x, y] or [x, y, rotation]"
        elif k == "sell" and (not isinstance(it.get("res"), str) or not is_int(it.get("qty"))):
            bad = "a sale needs a resource name and a whole number qty"
        elif it.get("cost") is not None and not (isinstance(it["cost"], dict) and all(
                isinstance(c, str) and isinstance(v, (int, float)) and not isinstance(v, bool) for c, v in it["cost"].items())):
            bad = "cost must map resource names to numbers"
        if bad:
            raise save_layout.SaveError(f"bad purchase {str(it)[:80]}: {bad}")
    return buys


def fmt_cost(c):
    names = {"kGold": "gold", "kWheat": "wheat", "kWood": "wood", "kStone": "stone", "kGem": "gems"}
    return ", ".join(f"{v:,} {names.get(k, k)}" for k, v in c.items() if v) or "nothing"


def buy_steps_json(steps):
    """save_buy's steps for the page: what each purchase is, its price and the stock left after it."""
    out = []
    for s in steps:
        e = {k: s[k] for k in ("kind", "id", "type", "place", "chunk", "level", "to", "cost", "stock_after", "item",
                               "res", "qty", "orders", "gold")
             if k in s}  # item: the request's purchase (1-based) this step belongs to (a build to level 3 is 3 steps)
        e["label"] = save_buy.describe(s)
        out.append(e)
    return out


def reader_blocked(error):
    """What the player is told when the screen agent (the game reader, C# built by PowerShell) cannot start: seen with
    an antivirus blocking its files (a player, 8 December). The folders are the player's own, in full.
    The helper writes the reader's files to the first folder that takes them (helper/agent.py _agent_places): its own
    folder, then %LOCALAPPDATA%'s, then a fresh one under %TEMP% (never named: a player is not told to exclude all of
    %TEMP%). Both named folders, and the program, so an exception for one of them is enough."""
    folders = [os.path.join(os.path.expanduser("~"), "ballxpit-helper")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        folders.append(os.path.join(local, "ballxpit-helper"))
    what = ("Your antivirus blocked the helper's game reader" if isinstance(error, PermissionError)
            else "The helper's game reader did not start (your antivirus may have blocked it)")
    where = " and ".join(folders)
    return (f"{what}: allow ballxpit-helper.exe in it and add the folder{'s' if len(folders) > 1 else ''} {where} to its "
            "exceptions, then restart the helper")


def _local_agent():
    from .agent import local_agent_host
    return local_agent_host()


class Game:
    def __init__(self, cfg, host, sleep=time.sleep, jobs_dir=JOBS_DIR):
        self.cfg = cfg
        self.host = host
        self.sleep = sleep
        self.jobs_dir = jobs_dir
        self.backup_dir = backup_dir(cfg)
        self._save_dir = cfg.get("save_dir")
        self._userdata = cfg.get("steam_userdata")
        self.game_lock = threading.Lock()
        self.local_agent = _local_agent if os.name == "nt" else None  # on_screen's agent (tests set their own)
        self.remote_agent = None  # remote mode: () -> an AgentHost over ssh (__main__ serve sets it)
        self.config_path = None   # where set_fixed_frame keeps the site's choices (serve sets it; None: this run only)
        self.jobs = {}
        self.current = None
        # harvests in real time (helper/harvestlog.py): GET /api/harvests, for the site's paybacks in real days
        self.harvest_log = HarvestLog(jobs_dir)

    # paths
    def save_dir(self):
        if not self._save_dir:
            self._save_dir = self.host.find_save_dir()
        if not self._save_dir:
            raise HostError("save folder not found; set save_dir in helper/config.json")
        return self._save_dir

    def save_path(self):
        return self.host.join(self.save_dir(), "meta1.yankai")

    def userdata(self):
        if not self._userdata:
            self._userdata = self.host.find_steam_userdata()
        return self._userdata

    def cache_paths(self):
        """The remotecache.vdf to trust: the one of the account in the save folder's steam_autocloud.vdf."""
        if not self.cfg.get("cloud_check", True):
            return []
        if getattr(self, "_caches", None):  # found once per run: each lookup is an ssh round trip in remote mode
            return self._caches
        self._caches = self._find_caches()
        return self._caches

    def _find_caches(self):
        ud = self.userdata()
        caches = self.host.find_remotecaches(ud) if ud else []
        acc = None
        auto = self.host.join(self.save_dir(), "steam_autocloud.vdf")
        if self.host.exists(auto):
            acc = parse_vdf(self.host.read_file(auto).decode("utf-8", "replace")).get("steam_autocloud.vdf", {}) \
                .get("accountid")
        if acc:
            mine = [c for c in caches if self.host.path.basename(self.host.path.dirname(self.host.path.dirname(c)))
                    == acc]
            if mine:
                return mine
        return caches

    # read-only
    def status(self):
        from . import VERSION
        save_dir = self.save_dir()
        caches = self.cache_paths()
        snap = self.host.snapshot(save_dir, caches)
        save = snap.get("save") or {}
        synced = None
        if self.cfg.get("cloud_check", True):
            texts = [t for t in (snap.get("caches") or {}).values() if t]
            synced = bool(len(texts) == 1 and save.get("sha1") and cloud_sha(texts[0]) == save.get("sha1"))
        return {"version": VERSION, "mode": self.host.mode, "game_running": bool(snap.get("running")),
                "save_path": self.save_path(), "save_mtime": save.get("mtime"), "save_sha1": save.get("sha1"),
                "cloud_synced": synced, "backups": len(self.backups()),
                "job": self.current.id if self.current and self.current.status == "running" else None,
                "frame_rate": self.frame_rate(), "fixed_frame": self.fixed_frame()}

    def fixed_frame(self):
        """The fixed frame time (helper/fixeddt.py) for the website: whether a harvest from here can have it, the switch,
        and the frame rate the site last sent (None: none). The game's code is checked by the harvest itself."""
        can = bool(getattr(self.host, "agent", False) or self.local_agent or self.remote_agent)
        fast = bool(self.cfg.get("fast_harvest", False))
        return {"available": can, "on": True, "fps": None, "fast": fast, "fast_hz": fixeddt_fast_hz(),
                "rate": self.frame_choice(), "held_fps": self.held_fps()}

    def frame_choice(self):
        """The frame rate the helper picks for its harvests when the Fast harvest is off (fixeddt.choose without the game:
        the highest exact rate at or below the monitor's refresh rate), for the website to show and simulate at:
        {fps, dt, source, why, refresh_hz, safe_secs}, or None when the refresh rate is not known."""
        from . import fixeddt, framerate
        try:
            self.frame_rate()   # reads the registry settings at most every FRAME_SETTINGS_TTL s
            settings = (getattr(self, "_frame_settings", None) or (0, None))[1]
            c = fixeddt.choose(None, "auto", None, measure_now=False, stored=framerate.load(), settings=settings)
        except Exception:      # never fail /api/status over it
            return None
        if not c:
            return None
        safe = fixeddt.safe_secs(c["hz"])
        return {"fps": c["hz"], "dt": c["dt"], "source": c["source"], "why": c["why"], "refresh_hz": c.get("refresh_hz"),
                "safe_secs": safe if safe != float("inf") else None}

    @staticmethod
    def held_fps():
        """The frame rate the game held through recent harvests (framerate.held), information only; None when none."""
        from . import framerate
        try:
            h = framerate.held()
        except Exception:
            return None
        return h and h.get("fps")

    def set_fixed_frame(self, body):
        """POST /api/fixedframe {"on": bool, "fps": number | null, "fast": bool} (any): kept in the config, what is
        missing stays. "fast": the website's Fast harvest (config fast_harvest, fixeddt.FAST_HZ)."""
        from . import config, fixeddt
        new = {}
        if "on" in body:
            if not isinstance(body["on"], bool):
                raise save_layout.SaveError("\"on\" must be true or false")
            new["fixed_frame"] = body["on"]
        if "fps" in body:
            try:
                new["site_fps"] = fixeddt.check_fps(body["fps"])
            except fixeddt.FixedDtError as e:
                raise save_layout.SaveError(str(e))
        if "fast" in body:
            if not isinstance(body["fast"], bool):
                raise save_layout.SaveError("\"fast\" must be true or false")
            new["fast_harvest"] = body["fast"]
        if not new:
            raise save_layout.SaveError("body needs \"on\", \"fps\" or \"fast\"")
        for k, v in new.items():
            self.cfg[k] = v
            if self.config_path:
                config.set_value(k, v, self.config_path)
        return self.fixed_frame()

    _frame_lock = threading.Lock()
    FRAME_SETTINGS_TTL = 300  # s: the game's frame settings are read from the registry at most this often

    def frame_rate(self):
        """The player's frame rate for the simulator (helper/framerate.py): measured from the game's memory, else
        from its settings and the monitor, else unknown (fps None)."""
        from . import framerate
        now = time.time()
        try:
            with self._frame_lock:                   # one registry read at a time; other requests wait for it
                c = getattr(self, "_frame_settings", None)
                if c is None or now - c[0] > self.FRAME_SETTINGS_TTL:
                    c = self._frame_settings = (now, framerate.read_settings(self.host))
            return framerate.resolve(framerate.load(), c[1], now)
        except Exception as e:                       # never fail /api/status over the frame rate
            return {"fps": None, "jitter": None, "double": None, "triple": None, "source": "unknown", "error": str(e),
                    "common": list(framerate.COMMON)}

    def read_save(self):
        data = self.host.read_file(self.save_path())
        self._note_harvests(data)
        return data

    def _note_harvests(self, data):
        """A point for the harvest log, off the request's thread (a parse, ~0.1 s): the save's write time from the last
        stamp when it holds one and is fresh, else now (the site reads a save within seconds of its change)."""
        c = getattr(self, "_stamp", None)
        t = stamp_time(c["stamp"]) if c and time.time() - c["at"] < 60 else None
        t = t or time.time()
        threading.Thread(target=self.harvest_log.note_save, args=(data, t), daemon=True).start()

    def harvests(self):
        """GET /api/harvests: {"points": [[t, harvests], ...]} (epoch s, by time), the backups' saves included."""
        self.harvest_log.backfill(self.backup_dir)
        return {"points": self.harvest_log.points()}

    STAMP_TTL = 2.0  # s: every tab polls; one look at the file serves them all for this long
    _stamp_lock = threading.Lock()

    def save_stamp(self):
        """GET /api/save/stamp: {"stamp": size and write time of the save, or None, "at": epoch s}. Cheap (a stat;
        one small ssh call in remote mode) and shared by every tab for STAMP_TTL seconds, so the site can look every
        few seconds and read the save only when it changed."""
        with self._stamp_lock:
            now = time.time()
            c = getattr(self, "_stamp", None)
            if c is None or now - c["at"] > self.STAMP_TTL:
                c = self._stamp = {"stamp": self.host.stamp(self.save_path()), "at": now}
            return dict(c)

    def check(self, plan):
        try:
            target, types = validate_plan(plan)
        except save_layout.SaveError as e:
            return {"ok": False, "refused": str(e)}
        data = self.read_save()
        try:
            _, rep = save_layout.build(data, target, types)
        except save_layout.SaveError as e:
            return {"ok": False, "refused": str(e), "save_sha1": sha1_bytes(data)}
        return {"ok": True, "save_sha1": sha1_bytes(data), "n_buildings": rep["n_buildings"],
                "moved": [{"id": b, "type": t, "from": list(a), "to": list(z)} for b, t, a, z in rep["moved"]]}

    def check_buy(self, buys, plan=None):
        """POST /api/buy/check: the purchases (and the layout moves that make room, plan) checked on the save as it is on
        disk now, nothing written. The job checks again on the save the game writes when it quits."""
        try:
            buys = validate_buys(buys)
            target, types = validate_plan(plan) if plan is not None else (None, None)
        except save_layout.SaveError as e:
            return {"ok": False, "refused": str(e)}
        data = self.read_save()
        try:
            if target is not None:
                data, _ = save_layout.build(data, target, types)
            _, rep = save_buy.build(data, buys)
        except save_layout.SaveError as e:
            return {"ok": False, "refused": str(e), "save_sha1": sha1_bytes(data)}
        return {"ok": True, "save_sha1": sha1_bytes(data), "steps": buy_steps_json(rep["steps"]), "cost": rep["cost"],
                "stock_before": rep["stock_before"], "stock_after": rep["stock_after"]}

    def backups(self):
        out = []
        if not os.path.isdir(self.backup_dir):
            return out
        for name in sorted(os.listdir(self.backup_dir), reverse=True):
            d = os.path.join(self.backup_dir, name)
            if not (os.path.isdir(d) and ID_RE.match(name) and os.path.isfile(os.path.join(d, "meta1.yankai"))):
                continue
            m = re.match(r"^(\d{8}-\d{6})", name)
            if m:
                t = datetime.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
            else:
                t = datetime.datetime.fromtimestamp(os.path.getmtime(d))
            note = ""
            if os.path.exists(os.path.join(d, "note.txt")):
                note = open(os.path.join(d, "note.txt")).read().strip()
            elif name.endswith("-pre-restore"):
                note = "the save before a restore"
            elif os.path.exists(os.path.join(d, "plan.json")):
                note = "before writing a layout (scripts/br-write-layout.sh)"
            files = sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)) and f not in HELPER_FILES)
            out.append({"id": name, "time": t.isoformat(timespec="seconds"), "files": files, "note": note,
                        "verified": os.path.exists(os.path.join(d, "SHA1SUMS.txt"))})
        out.sort(key=lambda b: b["time"], reverse=True)
        return out

    # jobs
    shared_lock = None  # helper/control.SharedLock: the web service's jobs also take ~/bin/bxp-game's lock (the maintainer's)

    def start(self, kind, fn, params):
        if not self.game_lock.acquire(blocking=False):
            raise Busy(self.current.id if self.current else "?")
        held = None
        try:
            if self.shared_lock:
                held = self.shared_lock.acquire(kind)  # control.GameInUse when another user has the game
            job = Job(kind, params, self.jobs_dir)
        except Exception:
            if held:
                self.shared_lock.release(held)
            self.game_lock.release()
            raise
        self.jobs[job.id] = job
        self.current = job

        def run():
            try:
                fn(job)
                job.end("done" if all(s["ok"] for s in job.steps) else "failed")
            except Refused:
                job.stopped_now()
                job.end("failed")
            except Exception as e:  # anything unexpected is a failure with its traceback in the log
                job.log("ERROR " + "".join(traceback.format_exception_only(type(e), e)).strip())
                with job.lock:
                    job.steps.append({"name": "unexpected error", "ok": False, "detail": str(e)})
                job.log(traceback.format_exc())
                job.end("failed")
            finally:
                if held:
                    self.shared_lock.release(held)
                self.game_lock.release()

        t = threading.Thread(target=run, name=f"job-{job.id}", daemon=True)
        job.thread = t
        try:
            t.start()
        except Exception:  # no thread: run() never releases the locks, nor ends the job
            job.end("failed")
            if self.current is job:
                self.current = None
            if held:
                self.shared_lock.release(held)
            self.game_lock.release()
            raise
        return job

    def job(self, job_id):
        j = self.jobs.get(job_id)
        return j.to_json() if j else load_job(job_id, self.jobs_dir)

    def start_apply(self, plan, relaunch=True, done_escape=True):
        target, types = validate_plan(plan)  # bad plans are rejected before anything is touched
        return self.start("apply", lambda job: self.on_screen(
            job, lambda g: g.run_apply(job, plan, target, types, relaunch, done_escape=done_escape)), {"relaunch": relaunch})

    def start_buy(self, buys, plan=None, relaunch=True, done_escape=True):
        """POST /api/buy: the game saves and quits, the purchases (and the moves that make room for them, plan) are
        written into the save in one go as the game itself writes them (tools/save_buy.py), and the game is started
        again with the town as bought. Bad requests are refused before anything is touched."""
        buys = validate_buys(buys)
        target, types = validate_plan(plan) if plan is not None else (None, None)
        return self.start("buy", lambda job: self.on_screen(
            job, lambda g: g.run_apply(job, plan, target, types, relaunch, done_escape=done_escape, buys=buys),
            remote=True),
            {"relaunch": relaunch, "buys": len(buys)})

    def screen_options(self, g, o):
        """The options of a harvest on on_screen's Game: a player's own PC (harvest.player_options), or remote mode's ssh
        agent (as asked: the end check leaves the game running there too, helper/pause.py done_signal)."""
        from . import harvest
        if g is self:
            return o
        return harvest.player_options(o) if g.host_is_player else o

    host_is_player = False  # on_screen's Game on a player's own PC (harvest.player_options)

    def start_harvest(self, plan, opts=None, fixed_dt=None, write_aim=None):
        """The harvest job (helper/harvest.py). opts: see harvest.DEFAULTS. fixed_dt: the command line's --fixed-dt
        (helper/fixeddt.py), never from the HTTP API's options; write_aim: --write-aim / --no-write-aim (helper/aimwrite.py)."""
        try:
            from . import harvest
        except ImportError as e:  # a helper .exe built without the harvest files (packaging/helper.spec), or a
            # Python without NumPy/SciPy/Pillow
            from . import config as hconfig
            how = ("it was built without it (ballxpit-helper.exe harvest-check says what a build carries)"
                   if hconfig.FROZEN else "install the screen-reading packages: py -m pip install numpy scipy pillow")
            raise save_layout.SaveError(
                f"this helper cannot run the harvest: {e.name or e} is missing, which the harvest reads the screen "
                f"with; {how}") from e
        o = harvest.with_write_aim(harvest.with_fixed_dt(harvest.options(opts), fixed_dt), write_aim)
        harvest.validate(plan, o)  # a plan without a usable launch is rejected before anything is touched
        return self.start("harvest", lambda job: self.on_screen(
            job, lambda g: harvest.run(g, job, plan, self.screen_options(g, o)), remote=True), dict(o))

    def on_screen(self, job, fn, remote=False):
        """fn(game) with the game's screen read and clicked through the job agent (helper/agent.py): any window size,
        any monitor, any scaling. In local mode on Windows (a player's own PC) the host is plain PowerShell, whose
        captures are the maintainer's 2560 x 1509 game monitor, so a job that looks at the screen starts the agent for itself;
        when it cannot start, the job goes on as before and says so. A harvest (remote=True) of the served
        helper in remote mode does the same over ssh (remote_agent), as the command line's harvests do. Any other host already is what it should be."""
        start = self.local_agent if self.host.mode == "local" else self.remote_agent if remote else None
        if getattr(self.host, "agent", False) or not start:
            return self._ends_running(job, fn, self)
        try:
            host = start()
            for note in getattr(host, "agent_notes", ()):
                job.log(note)
        except Exception as e:
            for note in getattr(e, "agent_notes", ()):
                job.log(note)
            job.log(f"the screen agent did not start ({type(e).__name__}: {e}); going on without it (no memory reads, "
                    "no exact aim)")
            if self.host.mode == "local":
                job.result["game_reader"] = reader_blocked(e)  # the site says it with the result
                job.log(job.result["game_reader"])
            return self._ends_running(job, fn, self)
        g2 = Game(self.cfg, host, sleep=self.sleep, jobs_dir=self.jobs_dir)
        g2.backup_dir = self.backup_dir
        g2.host_is_player = self.host.mode == "local"
        g2.auto = getattr(self, "auto", None)  # the auto-harvest's state, for whatever asks
        try:
            return self._ends_running(job, fn, g2)
        finally:
            host.close()

    @staticmethod
    def _ends_running(job, fn, g):
        """fn(g); when it fails, the game is still left running in its town (helper/pause.py end_check: a failed
        job can leave the pause menu open). A job that ends well does it in its own last step (done_escape)."""
        from . import pause
        pause.mark_start(g, job)
        try:
            return fn(g)
        except Exception as e:
            pause.end_check(g, job, failed=e)
            raise

    def start_paneltest(self):
        """POST /api/paneltest: numbered panels over the game (helper/paneltest.py); neither the game nor the save is
        touched. A job of its own, so the website follows it and Report a bug sends its record."""
        from . import paneltest
        return self.start("paneltest", lambda job: paneltest.run(job), {})

    def start_restore(self, backup_id, relaunch=True):
        if not ID_RE.match(backup_id or "") or not os.path.isfile(os.path.join(self.backup_dir, backup_id,
                                                                                 "meta1.yankai")):
            raise save_layout.SaveError(f"no backup {backup_id!r}")
        return self.start("restore", lambda job: self.on_screen(job, lambda g: g.run_restore(job, backup_id, relaunch)),
                          {"id": backup_id, "relaunch": relaunch})

    # steps shared by apply and restore
    def step_quit(self, job, save_first=False):
        """Quit the game; with save_first, have it write its save through the pause menu first (helper/pause.py)."""
        h = self.host
        if not h.game_running():
            job.ok("quit the game", "not running")
            return False
        if save_first:  # required: some changes (a queued upgrade) never mark the save, and closing does not save
            job.doing("save")
            from . import pause  # imported here: it reads the screen (NumPy etc.), which a closed game never needs
            pause.to_main_menu(self, job, "save through the pause menu")
        job.doing("close")
        ok, detail = h.quit_game(self.cfg["quit_timeout"])
        if not ok:
            job.fail("quit the game", f"the game did not close ({detail}); close it yourself and try again")
        job.ok("quit the game", detail)
        return True

    def step_closed(self, job, name="game closed"):
        if self.host.game_running():
            job.fail(name, "BALL x PIT (Balls) is running; quit it first")
        job.ok(name, "Balls is not running")

    def step_cloud(self, job):
        """Wait until Steam's cache holds the current save. Returns the save's sha1."""
        job.doing("backup")
        h = self.host
        meta = self.save_path()
        if not self.cfg.get("cloud_check", True):
            sha = h.sha1(meta)
            job.ok("Steam Auto-Cloud in sync", f"check turned off in config (cloud_check false); save sha1 {sha}")
            return sha
        caches = self.cache_paths()
        if len(caches) != 1:
            job.fail("Steam Auto-Cloud in sync", f"expected one remotecache.vdf for app {APP_ID}, found "
                                                 f"{len(caches)}: {caches}")
        state = {}

        def synced():
            state["local"] = h.sha1(meta)
            try:
                state["cloud"] = cloud_sha(h.read_file(caches[0]).decode("utf-8", "replace"))
            except HostError as e:  # Steam writing remotecache.vdf as it syncs (3 Dec 10:20: "being used by another
                if "being used by another process" not in str(e):  # process"): not synced yet, look again
                    raise
                state["cloud"] = None
            return state["local"] and state["local"] == state["cloud"]

        t0 = time.monotonic()
        if not synced():
            job.log(f"waiting up to {self.cfg['cloud_wait']} s for Steam to sync (save {state['local']}, "
                    f"cloud {state['cloud']})")
            wait_until(synced, self.cfg["cloud_wait"], every=0.5 if getattr(h, "agent", False) else 3,
                       sleep=self.sleep)  # agent: a look costs a few ms
        if state["local"] != state["cloud"]:
            job.fail("Steam Auto-Cloud in sync",
                     f"Steam has not synced the current meta1.yankai (save {state['local']}, cloud cache "
                     f"{state['cloud']}): game still running, sync not finished, or cloud off for the game")
        job.ok("Steam Auto-Cloud in sync", f"meta1.yankai {state['local']} = cloud cache"
                                           + (f" (after {int(time.monotonic() - t0)} s)" if time.monotonic() - t0 > 1
                                              else ""))
        return state["local"]

    def new_backup_id(self, suffix=""):
        base = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + suffix
        bid, n = base, 2
        while os.path.exists(os.path.join(self.backup_dir, bid)):
            bid, n = f"{base}-{n}", n + 1
        return bid

    def step_backup(self, job, bid, name="back up the save folder"):
        """Whole save folder -> game-PC copy (remote) and data/backups/<bid>/, every hash compared.
        Returns {file: sha1}."""
        job.doing("backup")
        h = self.host
        src = self.save_dir()
        local = os.path.join(self.backup_dir, bid)
        os.makedirs(local, exist_ok=False)
        root = h.game_backup_root()
        if root:
            h.makedirs(root)
            want = h.copy_files(src, h.join(root, bid))
            read_from = h.join(root, bid)
            where = f"{h.join(root, bid)} on the game PC and {local}"
        else:
            want = h.hashes(src)
            read_from = src
            where = local
        if "meta1.yankai" not in want:
            job.fail(name, f"no meta1.yankai in {src}")
        for fname, sha in want.items():
            data = h.read_file(h.join(read_from, fname))
            with open(os.path.join(local, fname), "wb") as f:
                f.write(data)
            with open(os.path.join(local, fname), "rb") as f:
                got = sha1_bytes(f.read())
            if got != sha:
                job.fail(name, f"backup copy of {fname} differs (game PC {sha}, here {got})")
        with open(os.path.join(local, "SHA1SUMS.txt"), "w", newline="\n") as f:
            f.writelines(f"{k} {v}\n" for k, v in want.items())
        job.ok(name, f"{len(want)} files, hashes match: {where}")
        return want

    def step_relaunch(self, job, expect=None):
        """Launch through Steam, click Continue, confirm the town loaded. expect: {id: (x, y, rot)} or None."""
        h = self.host
        job.doing("start")
        ok, detail = h.launch_game(self.cfg["launch_timeout"])
        if not ok:
            job.fail("launch the game", f"{detail}: Steam did not start BALL x PIT")
        job.ok("launch the game", detail)
        self.step_continue(job, expect, launched=True)

    def step_continue(self, job, expect=None, launched=False):
        """The main menu is up (just launched, or left to through the pause menu): click Continue, confirm the town
        loaded. expect: {id: (x, y, rot)} or None."""
        h = self.host
        fast = getattr(h, "agent", False)  # the job agent (helper/agent.py) watches the menu and Player.log locally
        logp = h.join(self.save_dir(), "Player.log")
        opts = {"menu": menu_opts(self.cfg), "menu_timeout": self.cfg["menu_timeout"],
                "gone_timeout": self.cfg["gone_timeout"], "settle_ms": MENU_SETTLE_MS if fast else 1500,
                "after_ms": 0 if fast else 3000, "click": True, "shot_fmt": "jpg"}
        if fast:  # how many loads Player.log shows just before the click: the next one is this Continue's
            opts.update(log_path=logp, log_text="OnSaveLoaded")
        if fast and launched and self.cfg.get("skip_splash", True):
            # just launched: a click on the main menu's empty background skips the splash (~10 s; 3 Dec 11:08 live:
            # menu at 7.2 s after the launch, was 17.2); BxpAgent.MenuContinue clicks only after the game's own black
            # loading screen showed with its window in front on the game monitor
            opts["skip_splash"] = list(SKIP_SPLASH_AT)
        res = h.menu_continue(opts)
        shot = res.pop("screenshot", None)
        if opts.get("skip_splash"):
            job.log(f"splash: {res.get('splash_clicks') or 0} click(s) on the menu's empty background"
                    + (f" from {res['splash_armed_after']} s (the game's black loading screen in front)"
                       if res.get("splash_armed_after") is not None
                       else ", never armed")
                    + (f"; held back {res['splash_gates']}" if res.get("splash_gates") else "")
                    + (f"; game window seen at {res['splash_window_seen']}" if res.get("splash_window_seen") else "")
                    + (f"; a click not made: {res['splash_skipped_click']}" if res.get("splash_skipped_click") else ""))
        if shot:
            job.keep_screenshot(shot)
        job.result["menu"] = res
        if res.get("menu_after") is None:
            job.fail("main menu", f"not seen within {self.cfg['menu_timeout']} s; nothing clicked. Look at the PC: "
                                  "Steam may be asking about a cloud conflict (choose the local copy). Screenshot "
                                  "kept with the job")
        job.ok("main menu", f"seen after {res['menu_after']} s")
        if not res.get("clicked"):
            job.fail("click Continue", "the menu went away before the click")
        if res.get("gone_after") is None:
            job.fail("click Continue", f"clicked once at {res.get('click')}, but the menu is still showing: "
                                       + MENU_NO_RESPONSE)
        job.doing("load")
        job.ok("click Continue", f"clicked at {res.get('click')}; menu gone after {res['gone_after']} s")
        # the cursor is still where Continue was, over the town once it loads (a boulder's card, 8 December)
        from . import pause
        try:   # only a tidy cursor: it never fails a job whose save is written
            h.desktop_steps([["move", *pause.game_park(), 0]])
        except Exception as e:
            job.log(f"the cursor was not moved off the town ({type(e).__name__}: {e})")
        # Player.log is new each launch: it shows the save loading, and any error while reading meta1.yankai
        if fast:  # react the moment the game logs the load (it used to be a fixed 20 s wait)
            found, text, waited = h.wait_text(logp, "OnSaveLoaded", self.cfg["confirm_wait"],
                                              min_count=int(res.get("log_count") or 0) + 1)
            job.log(f"Player.log: save loaded {waited / 1000:.1f} s after the menu went" if found else
                    f"Player.log: no new OnSaveLoaded within {self.cfg['confirm_wait']} s")
            # the town fades in after the load is logged; the harvest job looks again until it is lit (TOWN_FADE_S)
            self.sleep(self.cfg.get("town_settle", 0.3))
        else:
            self.sleep(self.cfg["confirm_wait"])
            text = h.read_file(logp).decode("utf-8", "replace") if h.exists(logp) else ""
        # the idle credit this load passed (BuildingMgr.OnSaveLoaded logs "Earning <gap> seconds"): the forecast's offline
        # seconds, exact (helper.harvest.forecast_secs); only a line between the previous OnSaveLoaded and this load's
        earn = load_earning(text, int(res.get("log_count") or 0) + 1 if fast else None)
        if earn is None and fast and found:
            # the load's first lines can be other messages (load_earning): its Earning line follows within the same
            # call, so look once more when the log holds one more of them (a short wait, only when it is missing)
            more, text2, _ = h.wait_text(logp, "Earning ", EARNING_WAIT_S, min_count=text.count("Earning ") + 1)
            if more:
                text = text2
                earn = load_earning(text, int(res.get("log_count") or 0) + 1)
        if earn is not None:
            job.result["load_earning_secs"] = earn
        else:
            job.log("Player.log: no Earning line for this load; the forecast estimates the offline seconds")
        bad = [ln for ln in text.splitlines() if any(m in ln for m in LOAD_ERROR_MARKERS)]
        if bad:
            job.fail("town loaded", f"Player.log shows an error while loading the save ({bad[0].strip()}): the game "
                                    "may have loaded meta1_backup.yankai. Restore the backup if the town looks wrong")
        if "OnSaveLoaded" not in text:
            job.fail("town loaded", "Player.log does not show the save loading (BuildingMgr:OnSaveLoaded)")
        data = self.read_save()
        cur = save_layout.current_layout(save_layout.parse(data))
        if expect is not None:
            wrong = {k: (cur.get(k), v) for k, v in expect.items() if cur.get(k) != v}
            if wrong:
                job.fail("town loaded", f"the save read back has other positions for {len(wrong)} buildings "
                                        f"(first: {list(wrong.items())[:3]}): the game may have loaded the backup")
        job.result["save_sha1_after_load"] = sha1_bytes(data)
        job.ok("town loaded", "Player.log shows the save loaded, no load error; save read back"
                              + (" has the planned positions" if expect is not None else "")
                              + ("; screenshot kept" if shot else ""))
        caches = self.cache_paths()
        if len(caches) == 1:
            try:  # only a log line: Steam may hold the file while it syncs at the launch
                cs = cloud_sha(h.read_file(caches[0]).decode("utf-8", "replace"))
            except HostError as e:
                job.log(f"Steam cloud cache not read ({e}); not needed here")
                return
            job.log(f"Steam cloud cache for meta1.yankai: {cs} ({'matches' if cs == sha1_bytes(data) else 'differs from'}"
                    f" the save on disk; Steam uploads at launch and exit)")

    # apply
    def run_apply(self, job, plan, target, types, relaunch, launch=None, order=None, done_escape=False,
                  staff=None, planned=(), buys=None, hut_aim=None):
        """launch: (x_world, (ax, ay)) to write into LastHarvestX / LastHarvestAim too (the harvest job), or None.
        order: CharType names to launch first, written into CharWorkerOrder (the harvest job), or None.
        staff: {building id: CharType name or None} to write too (the harvest job), or None; planned: ids not built yet.
        hut_aim: {Gatherer's Hut id: degrees} to write too (Buildings[].LauncherAimDir, the harvest job), or None.
        target None: no layout (a purchase only). buys: purchases (tools/save_buy.py items) written in the same go, after
        the layout, or None."""
        h = self.host
        meta = self.save_path()
        job.result["moves_planned"] = len(target or {})
        self.step_quit(job, save_first=True)
        self.step_closed(job)                                                   # 1
        prep, self.prepared = getattr(self, "prepared", None), None  # done beside a search (helper/now.py)
        if prep and h.sha1(meta) == prep["sha"]:
            local_sha, bid, hashes = prep["sha"], prep["bid"], prep["hashes"]
            job.ok("cloud check and backup", f"done during the search (backup {bid}); meta1.yankai unchanged since")
        else:
            local_sha = self.step_cloud(job)                                    # 2
            bid = self.new_backup_id()
            hashes = self.step_backup(job, bid)                                 # 3
        local = os.path.join(self.backup_dir, bid)
        job.result["backup"] = bid
        if hashes.get("meta1.yankai") != local_sha:
            job.fail("back up the save folder", "meta1.yankai changed during the backup")
        with open(os.path.join(local, "meta1.yankai"), "rb") as f:             # 4
            data = f.read()
        def refused(msg):
            # a purchase refused on the save as the game just wrote it (the stock changed since the page's check, say):
            # nothing was written, so the game is started again before the job says why (review of #180)
            if buys and relaunch:
                msg += "; nothing was written"
                try:
                    self.step_relaunch(job)
                    msg += " and the game was started again"
                except Exception:  # its own failure is on the job's steps; the refusal is what the job reports
                    msg += " (starting the game again failed: see that step)"
            job.fail("build the new save", msg)

        if target is not None:
            try:
                new, rep = save_layout.build(data, target, types, launch, order, hut_aim=hut_aim, planned=planned, staff=staff)
            except save_layout.SaveError as e:
                refused(f"tools/save_layout.py refused the plan: {e}")
        else:
            new, rep = data, {"moved": [], "n_buildings": len(save_layout.buildings(save_layout.parse(data))),
                              "launch": None, "order": None}
        brep = None
        if buys:
            try:
                new, brep = save_buy.build(new, buys)
            except save_layout.SaveError as e:
                refused(f"tools/save_buy.py refused the purchases: {e}")
            job.result["bought"] = buy_steps_json(brep["steps"])
            job.result.update({"cost": brep["cost"], "stock_before": brep["stock_before"],
                               "stock_after": brep["stock_after"]})
        job.doing("layout" if rep["moved"] or not launch else "position")
        with open(os.path.join(local, "meta1.new.yankai"), "wb") as f:
            f.write(new)
        with open(os.path.join(local, "plan.json"), "w") as f:
            json.dump(plan, f)
        with open(os.path.join(local, "note.txt"), "w") as f:
            f.write(f"before writing a layout ({len(rep['moved'])} buildings moved"
                    f"{', and the harvest launch' if launch else ''}{', and the worker order' if order else ''}"
                    f"{', and who works where' if staff else ''}"
                    f"{', and a Gatherer' + chr(39) + 's Hut direction' if hut_aim else ''}"
                    f"{', and ' + str(len(brep['steps'])) + ' purchases' if brep else ''}), job {job.id}\n")
        if buys:
            with open(os.path.join(local, "buys.json"), "w") as f:
                json.dump(buys, f)
        new_sha = sha1_bytes(new)
        job.result.update({"moved": [{"id": b, "type": t, "from": list(a), "to": list(z)}
                                     for b, t, a, z in rep["moved"]], "old_sha1": local_sha, "new_sha1": new_sha})
        if rep.get("launch"):
            job.result["launch_written"] = rep["launch"]
        if rep.get("order"):
            job.result["order_written"] = rep["order"]
        if rep.get("staff"):
            job.result["staff_written"] = rep["staff"]
        huts = [{k: h[k] for k in ("id", "from_deg", "to_deg")} for h in rep.get("hut_aim") or [] if h["changed"]]
        if huts:
            job.result["hut_aim_written"] = huts
        job.ok("build the new save", f"{len(rep['moved'])} of {rep['n_buildings']} buildings move"
                                     + (f"; launch x {rep['launch']['to']['x_world']:.4f}, "
                                        f"{rep['launch']['to']['angle_deg']:.3f} degrees" if rep.get("launch") else "")
                                     + (f"; worker order {rep['order']['to']}" if rep.get("order") else "")
                                     + (f"; workers {save_layout.staffing_text(rep['staff'])}" if rep.get("staff") else "")
                                     + ("; Gatherer's Hut direction " + ", ".join(
                                         f"{h['id']}: {'none' if h['from_deg'] is None else format(h['from_deg'], '.1f')}"
                                         f" -> {h['to_deg']:.1f} degrees" for h in huts) if huts else "")
                                     + (f"; bought: {'; '.join(save_buy.describe(s) for s in brep['steps'])} for "
                                        f"{fmt_cost(brep['cost'])}" if brep else "")
                                     + f"; verified by tools/save_layout.py{' and tools/save_buy.py' if brep else ''}; "
                                       f"new sha1 {new_sha}")
        if h.game_running():                                                    # 5
            job.fail("re-check before replacing", f"the game was started meanwhile; nothing replaced (backup {bid})")
        if h.sha1(meta) != local_sha:
            job.fail("re-check before replacing", "meta1.yankai changed since the backup; nothing replaced")
        if launch:
            job.doing("position")
        job.ok("re-check before replacing", "game closed, meta1.yankai unchanged since the backup")
        try:                                                                    # 6
            h.write_file_atomic(meta, new, log=job.log)
        except HostError as e:
            msg = str(e)
            if "after the rename" in msg:
                job.result["save_changed"] = True                               # replaced, but not as expected
                msg += f": restore backup {bid}"
            job.fail("write the save", msg)
        job.result["written"] = True
        job.result["save_changed"] = True
        job.ok("write the save", f"meta1.yankai is now {new_sha} (was {local_sha}); meta1_backup.yankai left as "
                                 f"the game wrote it; backup {bid}")
        if relaunch:                                                            # 7
            self.step_relaunch(job, expect=save_layout.current_layout(save_layout.parse(new)))
            if brep:
                self.step_bought(job, brep)
            if done_escape:
                from . import pause
                pause.done_signal(self, job)

    def step_bought(self, job, brep):
        """After the game loaded the written save: its memory (read-only, helper/memtrace.probe) holds every new
        building (its Id, type and state) and every upgrade (kUpgrading). The first difference fails the job: the
        backup is kept. Plots are not in the memory read; the save read back holds them."""
        h = self.host
        name = "purchases in the game"
        if not getattr(h, "agent", False):
            job.ok(name, "not read from the game's memory (no job agent here); the save read back holds them")
            return
        try:
            from . import memtrace  # not in the small helper build
            pr = memtrace.probe(h)
        except Exception as e:
            job.ok(name, f"the game's memory was not read ({e}); the save read back holds them")
            return
        if pr.get("town") or pr.get("building_info") is None:
            job.ok(name, f"the town was not read from memory ({pr.get('town') or 'an older agent'}); the save read "
                         "back holds them")
            return
        info = {}
        for ln in pr["building_info"]:
            i, t, lvl, st = (int(v) for v in ln.split(","))
            info[i] = (t, lvl, st)
        wrong = [f"building {i}: the game holds {info.get(int(i))}, the save was written with {tuple(want)}"
                 for i, want in brep["final"].items() if info.get(int(i)) != tuple(want)]
        wrong += [f"taken-down tile {i} is still in the game" for i in brep.get("gone_ids", []) if i in info]
        job.result["bought_in_game"] = not wrong
        if wrong:
            job.fail(name, "the game did not load what was written: " + "; ".join(wrong[:3]))
        n = len(brep["final"]) + len(brep.get("gone_ids", []))
        job.ok(name, f"the game's memory holds every building the purchases touched as written ({n}; "
                     f"{len(info)} buildings read)" if n else "plots only: the save read back holds them")

    # restore
    def run_restore(self, job, bid, relaunch):
        h = self.host
        local = os.path.join(self.backup_dir, bid)
        self.step_quit(job)
        self.step_closed(job)
        want = {}
        for f in RESTORE_FILES:
            p = os.path.join(local, f)
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    want[f] = sha1_bytes(fh.read())
        sums = os.path.join(local, "SHA1SUMS.txt")
        if os.path.exists(sums):
            listed = dict(ln.split()[:2] for ln in open(sums) if len(ln.split()) >= 2)
            for f, sha in want.items():
                if listed.get(f) != sha:
                    job.fail("check the backup", f"{f} in {local} is {sha}, SHA1SUMS.txt says {listed.get(f)}")
        root = h.game_backup_root()
        if root and h.exists(h.join(root, bid)):
            there = h.hashes(h.join(root, bid))
            for f, sha in want.items():
                if there.get(f) != sha:
                    job.fail("check the backup", f"{f} on the game PC ({there.get(f)}) differs from {local} ({sha})")
        job.ok("check the backup", ", ".join(f"{f} {s[:12]}" for f, s in want.items())
               + (" (match SHA1SUMS.txt)" if os.path.exists(sums) else ""))
        snap = self.new_backup_id("-pre-restore")
        self.step_backup(job, snap, name="snapshot the current save")
        job.result["pre_restore_backup"] = snap
        with open(os.path.join(self.backup_dir, snap, "note.txt"), "w") as f:
            f.write(f"the save before restoring {bid}, job {job.id}\n")
        if h.game_running():
            job.fail("restore", "the game was started meanwhile; nothing restored")
        job.doing("restore")
        save_dir = self.save_dir()
        # which save files this job has replaced so far: a restore that fails part way has changed the save
        job.result["restored_files"] = done = []
        for f in want:
            with open(os.path.join(local, f), "rb") as fh:
                data = fh.read()
            try:
                h.write_file_atomic(h.join(save_dir, f), data, log=job.log)
            except HostError as e:
                if "after the rename" in str(e):
                    done.append(f)
                job.result["save_changed"] = bool(done)
                job.fail("restore", f"{f}: {e}. The save before the restore is in backup {snap}")
            done.append(f)
            job.result["save_changed"] = True
            try:
                h.touch_now(h.join(save_dir, f))
            except HostError as e:
                job.fail("restore", f"{f}: {e}. The save before the restore is in backup {snap}")
        got = {f: h.sha1(h.join(save_dir, f)) for f in want}
        if got != want:
            job.fail("restore", f"hashes after the restore differ: {got} vs {want}")
        job.result["restored"] = bid
        job.ok("restore", f"restored {bid}: {len(want)} files, hashes match, stamped now so Steam uploads them")
        if relaunch:
            self.step_relaunch(job)
            from . import pause
            pause.end_check(self, job)   # the game running in its town, never paused (as every job)


def fixeddt_fast_hz():
    """The fast harvest's frame rate (helper/fixeddt.FAST_HZ), for the website."""
    from . import fixeddt
    return fixeddt.FAST_HZ
