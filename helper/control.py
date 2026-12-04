"""The website's game controls beside the one-button harvest (asked 3 Dec 2026: Harvest now, New layout + harvest and
the auto-harvest switch in the site's top bar, all through the helper on the game PC).

    capabilities(game)       which controls this helper offers (GET /api/status "controls"); the site shows only those
                             ("buy": POST /api/buy and /api/buy/check, helper/jobs.py start_buy / check_buy)
    start_new_layout(game)   POST /api/newlayout: helper/now.py with a search (pause-menu save + quit, search a layout
                             on that save with tools/layout_now.py, write it, start the game, harvest), as
                             scripts/br-now.sh --search does. Only where the search can run (a source checkout).
    recording(game, job_id)  GET /api/job/<id>/video: the job's trimmed recording (only a file in recordings/)
    SharedLock               the game lock every other user of the game takes (~/bin/bxp-game, the accuracy loop, the
                             auto-harvest): a job the helper's web service starts takes it too, and is refused with
                             the holder's name while someone else has the game. Only where that lock exists
                             (~/.cache/ballxpit/), never for a player's helper; the command line paths do not take it
                             (bxp-game takes it for them).
"""
import os
import time

from .config import FROZEN, ROOT

try:
    import fcntl  # not on Windows: the player's helper has no shared lock there (SharedLock.default() is None)
except ImportError:
    fcntl = None

LOCK_DIR = os.path.expanduser("~/.cache/ballxpit")


class GameInUse(Exception):
    """Someone else holds the game lock; the message names them."""


# ------------------------------------------------------------------------------------------------ what is offered
def can_search(game):
    return (not FROZEN and (getattr(game, "cfg", None) or {}).get("mode") in ("local", "remote")
            and os.path.isfile(os.path.join(ROOT, "tools", "layout_now.py")))


def capabilities(game):
    """auto_harvest: the helper's own auto-harvest (helper/autoharvest_player.py, GET/POST /api/autoharvest) can run
    here. Its unsupported() does no I/O beyond a file check, so this stays cheap for every /api/status."""
    from . import pause
    auto = getattr(game, "auto", None)
    return {"new_layout": can_search(game), "auto_harvest": auto is not None and auto.unsupported() is None,
            "video": True, "report": True, "done_escape": pause.can_signal(game), "buy": hasattr(game, "start_buy"),
            # a harvest's options may ask for its recording (record: true; the site's Record this harvest): the game's
            # monitor recorded, the memory trace kept and the replay check made (helper/harvest.py player_options)
            "record": True}


# ------------------------------------------------------------------------------------------------ new layout
def start_new_layout(game, opts=None):
    """The job of POST /api/newlayout (kind "now"). opts: {"dry_run": bool} only; the search uses helper/now.py's
    defaults (120 s, goal build, scripted aim)."""
    from . import harvest, now
    from .jobs import save_layout
    if not can_search(game):
        raise save_layout.SaveError("this helper cannot search a layout (it needs the planner's source checkout)")
    opts = opts if isinstance(opts, dict) else {}
    o = harvest.options({"apply_layout": True, "launch_if_closed": True, "trim": True, "done_escape": True,
                         "dry_run": bool(opts.get("dry_run"))})
    search = dict(now.SEARCH_DEFAULTS)
    return game.start("now", lambda j: game.on_screen(
        j, lambda g: now.run(g, j, None, game.screen_options(g, o), search), remote=True) if game.host.mode == "remote"
        else now.run(game, j, None, o, search), dict(o, search=search))


# ------------------------------------------------------------------------------------------------ the recording
def recording(job):
    """The absolute path of a job's recording (trimmed first) when it is a file in the helper's recordings folder (the
    checkout's recordings/, the .exe's beside it: helper/recording.py rec_dir), else None."""
    from . import recording as rec
    res = (job or {}).get("result") or {}
    base = rec.rec_base()
    top = os.path.realpath(rec.rec_dir())
    for k in ("recording_trimmed", "recording"):
        rel = res.get(k)
        if not isinstance(rel, str) or not rel.endswith(".mp4"):
            continue
        p = os.path.realpath(os.path.join(base, rel))
        if p.startswith(top + os.sep) and os.path.isfile(p):
            return p
    return None


# ------------------------------------------------------------------------------------------------ the game lock
class SharedLock:
    """~/bin/bxp-game's lock (flock on game.lock, the holder in game.holder), taken without waiting."""

    def __init__(self, d=LOCK_DIR):
        self.dir = d

    @classmethod
    def default(cls):
        d = os.environ.get("BXP_GAME_LOCK_DIR", LOCK_DIR)
        return cls(d) if d and fcntl and not FROZEN and os.path.isdir(d) else None

    def holder(self):
        try:
            with open(os.path.join(self.dir, "game.holder")) as f:
                return f.read().strip() or "someone"
        except OSError:
            return "someone"

    def acquire(self, who):
        f = open(os.path.join(self.dir, "game.lock"), "a")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            raise GameInUse(f"the game is in use: {self.holder()}")
        try:
            with open(os.path.join(self.dir, "game.holder"), "w") as h:
                h.write(f"helper {who} since {time.strftime('%H:%M:%S')} (pid {os.getpid()}): the website\n")
        except OSError:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()
            raise
        return f

    def release(self, f):
        try:
            with open(os.path.join(self.dir, "game.holder"), "w"):
                pass
        except OSError:
            pass
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()
