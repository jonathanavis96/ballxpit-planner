"""Anonymous usage counts: the helper tells the site that it was installed and started, and that it ran a search, a
harvest or wrote a layout, so the site's owner can see how many helpers are in use and how much (the private /reports
page; web/app/scripts/usage-worker.mjs keeps them).

What is sent, and nothing else: a random install id (made on the first run and kept in config.json as "install_id"),
the helper's version, the event's kind, and a few small values (a search's seconds, aim and frame rate; whether a
harvest was the auto-harvest's; local or remote mode). No name, no paths, no save or town, nothing about the PC. The site
keeps no IP address.

Fire and forget: each event goes on a thread of its own with a short timeout, and anything that goes wrong (offline, a
blocked or slow site, a refused request) is dropped without a word. A search, a harvest or a start never waits for it.

Off: "usage_stats": false in config.json, or BXP_USAGE=off in the environment. Counting starts only where a real run
starts it (start(): the served helper, the command line's jobs, the auto-harvest), and never from our own runs
(why_off): CI (the release's .exe smoke test ran as nine "players" on 8 Dec), BXP_USAGE=off (the selftest, CI and the
release set it, and every process they start inherits it), and a helper run from source unless it is the owner's own
remote helper (remote mode, the main clone, ~/bin/bxp-game there): our test suites and agents' worktree runs counted
as about twenty installs a day.
"""
import json
import os
import secrets
import threading
import time
import urllib.request

URL = "https://ballxpit.alldonesites.com/api/usage"
TIMEOUT = 4.0
_lock = threading.Lock()
_state = {"on": False, "id": None, "url": URL}
_sent = []  # the threads of events still on their way (flush)


def enabled():
    return _state["on"]


def install_id(cfg, cfg_path=None):
    """(id, made_now): the config's install id, or a new random one stored there (config.set_value: nothing else in the
    file changes). A config that cannot be written still gets an id for this run."""
    from . import config
    cid = (cfg or {}).get("install_id")
    if isinstance(cid, str) and len(cid) == 32 and all(c in "0123456789abcdef" for c in cid):
        return cid, False
    cid = secrets.token_hex(16)
    if cfg is not None:
        cfg["install_id"] = cid
    if cfg_path:
        try:
            config.set_value("install_id", cid, cfg_path)
        except OSError:
            pass
    return cid, True


OFF_WORDS = ("off", "0", "false", "no")
CI_VARS = ("CI", "GITHUB_ACTIONS")   # set by GitHub Actions (and most CI): the release's checks run the .exe there


def own_checkout(cfg, root=None, home=None):
    """A helper run from source (not the .exe) that is the owner's own remote helper: remote mode, run from the main
    clone (a .git folder; a git worktree has a .git file, a mirror or a copy none), on the PC with ~/bin/bxp-game (the
    owner's game lock). Development happens in worktrees, so agents' test and harvest runs are not counted; the main
    clone is the owner's own helper, whoever starts it."""
    from . import config
    root = config.ROOT if root is None else root
    home = os.path.expanduser("~") if home is None else home
    return ((cfg or {}).get("mode") == "remote" and os.path.isdir(os.path.join(root, ".git"))
            and os.path.exists(os.path.join(home, "bin", "bxp-game")))


def why_off(cfg, frozen=None):
    """None when this process may count, else why not: "env" (BXP_USAGE=off), "config" ("usage_stats": false), "ci"
    (a CI runner) or "source" (run from source and not the owner's own remote helper)."""
    from . import config
    frozen = config.FROZEN if frozen is None else frozen
    if os.environ.get("BXP_USAGE", "").lower() in OFF_WORDS:
        return "env"
    if not (cfg or {}).get("usage_stats", True):
        return "config"
    if any(os.environ.get(v, "").lower() not in ("",) + OFF_WORDS for v in CI_VARS):
        return "ci"
    if not frozen and not own_checkout(cfg):
        return "source"
    return None


def start(cfg, cfg_path=None, what: "str | None" = "start", **data):
    """Turn the counts on for this process (unless switched off: why_off) and send `what` ("start" for the served
    helper, None for a one-job run that only counts its job). The first run of an install also sends "install"."""
    if why_off(cfg) is not None:
        return False
    with _lock:
        cid, new = install_id(cfg, cfg_path)
        _state.update(on=True, id=cid, url=os.environ.get("BXP_USAGE_URL") or (cfg or {}).get("usage_url") or URL)
    if new:
        send("install")
    if what:
        send(what, **data)
    return True


def stop():
    """Counting off again (tests)."""
    _state.update(on=False, id=None, url=URL)


def _post(url, body, timeout=TIMEOUT):
    from . import VERSION
    req = urllib.request.Request(url, data=json.dumps(body, separators=(",", ":")).encode(), method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"ballxpit-helper/{VERSION}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(64)
    except Exception:  # noqa: BLE001 (offline, refused, slow, anything: a count is never worth an error)
        pass


def _clean(data):
    """Only the small plain values the site takes (usage-worker.mjs cleanData): a-z keys, booleans, numbers, short words."""
    out = {}
    for k, v in (data or {}).items():
        if not (isinstance(k, str) and k.isascii() and k.isalpha() and k.islower() and len(k) <= 12) or len(out) >= 8:
            continue
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, (int, float)) and abs(v) < 1e9 and v == v:
            out[k] = round(v, 2)
        elif isinstance(v, str) and 0 < len(v) <= 24 and all(c.isascii() and (c.isalnum() or c in "._-") for c in v):
            out[k] = v
    return out


def send(kind, **data):
    """One event, on a thread of its own; returns the thread (tests join it) or None when counting is off."""
    from . import VERSION
    if not _state["on"]:
        return None
    body = {"src": "helper", "id": _state["id"], "kind": kind, "v": str(VERSION)[:24], "d": _clean(data)}
    url = _state["url"]
    if not (url.startswith("https://") or url.startswith("http://127.0.0.1")):
        return None
    t = threading.Thread(target=_post, args=(url, body), name="usage", daemon=True)
    try:
        t.start()
    except RuntimeError:  # no thread to be had: the count is dropped
        return None
    with _lock:
        _sent[:] = [x for x in _sent if x.is_alive()] + [t]
    return t


def flush(most=TIMEOUT):
    """A one-job run about to exit: give the events still on their way up to `most` seconds in all (daemon threads end
    with the process)."""
    end = time.monotonic() + most
    with _lock:
        live = list(_sent)
    for t in live:
        t.join(max(0.0, end - time.monotonic()))


# the job kinds (helper/jobs.py Game.start) that are counted, and as what
JOB_EVENTS = {"harvest": ("harvest", {}), "now": ("harvest", {"layout": True}), "autoharvest": ("harvest", {"auto": True}),
              "apply": ("apply", {}), "buy": ("apply", {"buy": True})}


def job_ended(kind, status):
    """A job's end (jobs.Job.end): a harvest (by hand, with a new layout, or the auto-harvest's) or a layout written."""
    ev = JOB_EVENTS.get(kind)
    if ev and _state["on"]:
        send(ev[0], ok=status == "done", **ev[1])


def search_ended(runs, secs, stopped):
    """A website search the helper's engine ran (helper/search.py): how long, the aim mode and frame rate it scored
    at, and how many seeds."""
    if not _state["on"]:
        return
    o = runs[0] if runs and isinstance(runs[0], dict) else {}
    fdt = o.get("frameDt")
    hz = 1 / fdt if isinstance(fdt, (int, float)) and fdt > 0 else None
    hz = round(hz) if hz is not None and hz < 1e6 else None   # a frame time near 0 gives no rate, never an error
    aim = o.get("aim") if isinstance(o.get("aim"), str) else None
    send("search", secs=secs, aim=aim, hz=hz, seeds=len(runs or []), stopped=bool(stopped))
