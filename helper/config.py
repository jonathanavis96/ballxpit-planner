"""helper/config.json: which setup, where the files are, the token. Created by `python3 -m helper --setup`."""
import json
import os
import secrets
import sys
import threading

from .host import MENU_DEFAULT, HostError, LocalHost, RemoteHost, is_wsl

# Packaged as ballxpit-helper.exe (PyInstaller, packaging/helper.spec): tools/ and data/ are unpacked to a temporary
# folder (sys._MEIPASS) on every start, so the config and the backups live next to the .exe instead.
FROZEN = bool(getattr(sys, "frozen", False))
HELPER_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = getattr(sys, "_MEIPASS", None) or os.path.dirname(HELPER_DIR)
HOME_DIR = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else HELPER_DIR
CONFIG_PATH = os.path.join(HOME_DIR, "config.json")
UPDATED = False  # this run handed over to a new version (__main__), so it must end at once
CMD = "ballxpit-helper.exe" if FROZEN else "python3 -m helper"  # how the user starts it, for messages

DEFAULTS = {
    "mode": "local",             # "local": the game is on this PC; "remote": on ssh_host
    "ssh_host": None,            # remote only: the game PC's ssh host (or set BALLXPIT_SSH_HOST)
    "remote_work_dir": "ballxpit-helper",  # remote only: scratch + game-side backups, %USERPROFILE%\\<this>
    "save_dir": None,            # null: found automatically (%USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT)
    "steam_userdata": None,      # null: found automatically (Steam's install folder from the registry + \userdata)
    "token": None,
    "port": 8766,
    "site_url": "https://ballxpit.alldonesites.com/",  # opened (with a one-time pairing code) by a double-click
    "backup_dir": None,          # null: data/backups in this repository (git-ignored); backups\ next to the .exe
    "cloud_check": True,         # refuse to write until Steam Auto-Cloud holds the current save; turn off only
                                 # if Steam Cloud is off for BALL x PIT (the cache then never updates)
    "cloud_wait": 180,           # seconds to wait for Steam's exit sync after the game closes
    "quit_timeout": 60,
    "menu_save_timeout": 30,   # s: Esc -> Main Menu must change meta1.yankai within this (helper/pause.py)
    "launch_timeout": 120,
    "menu_timeout": 180,         # seconds from launch to the main menu
    "skip_splash": True,         # job agent, after its own launch: click the menu's empty background to skip the splash
    "gone_timeout": 90,          # seconds from clicking Continue to the menu leaving the screen
    "confirm_wait": 20,          # seconds in the town before the save and Player.log are read back
    "menu": None,                # override parts of host.MENU_DEFAULT (row heights, thresholds, click_at)
    "auto_harvest": False,       # the auto-harvest (helper/autoharvest_player.py): OFF unless the player switches it
                                 # on in the website's Fully automated mode
    "fixed_frame": True,         # every harvest the helper aims runs at a fixed frame time (helper/fixeddt.py); the
                                 # website's switch
    "write_aim": True,           # every harvest the helper aims launches at the plan's exact angle (helper/aimwrite.py)
    "fast_harvest": False,       # the website's "Fast harvest": every harvest the helper aims at 1/25 s of game time a
                                 # frame (fixeddt.FAST_HZ), the search scored at the same; off: the PC's own rate
    "site_fps": None,            # the website's "Game frame rate (fps)", as it last sent it: that frame time's rate
    "overlay": True,             # the panel on top of the game that says what a job is doing (helper/overlay.py)
    "auto_update": True,         # the .exe downloads a newer signed version and restarts into it between jobs
                                 # (helper/update.py); false: it only says one is available
    "update_url": None,          # null: https://ballxpit.alldonesites.com/download/helper.json
    "usage_stats": True,         # the anonymous usage counts (helper/usage.py): installed, started, searched, harvested,
                                 # wrote a layout, under a random install_id; false: nothing is sent
}


def load(path=CONFIG_PATH):
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path) as f:
            cfg.update(json.load(f))
    return cfg


def save(cfg, path=CONFIG_PATH):
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"  # its own file: two writers never share one
    try:  # it holds the token: readable by this user only from the start, and never left behind
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


_set_lock = threading.Lock()


def set_value(key, value, path=CONFIG_PATH):
    """Change one setting in the file and nothing else: the rest stays as it is there now (a token made anew with
    --setup --new-token while the helper runs is not put back)."""
    with _set_lock:
        stored = load(path)
        stored[key] = value
        save(stored, path)


def menu_opts(cfg):
    m = dict(MENU_DEFAULT)
    m.update(cfg.get("menu") or {})
    return m


def backup_dir(cfg):
    if cfg.get("backup_dir"):
        return cfg["backup_dir"]
    return os.path.join(HOME_DIR, "backups") if FROZEN else os.path.join(ROOT, "data", "backups")


def make_host(cfg):
    if cfg["mode"] == "local":
        return LocalHost()
    if cfg["mode"] == "remote":
        return RemoteHost(cfg.get("ssh_host") or os.environ.get("BALLXPIT_SSH_HOST"),
                          cfg.get("remote_work_dir") or "ballxpit-helper")
    raise HostError(f"unknown mode {cfg['mode']!r} (local or remote)")


def new_token():
    return secrets.token_urlsafe(24)


def _ask(prompt, default):
    try:
        got = input(f"{prompt} [{default}]: ").strip()
    except EOFError:
        got = ""
    return got or default


def setup(path=CONFIG_PATH, answers=None):
    """Interactive: mode, find paths, make a token, write the config. `answers` (dict) skips the questions; with
    `auto` (the double-click first start) the token is not printed: the web app gets it through a pairing link."""
    cfg = load(path)
    answers = answers or {}
    # Native Windows Python: the game is almost surely on this PC. WSL: a second PC usually reaches the game PC over
    # ssh (remote), but WSL on the game PC is local; keep what the config says.
    guess = "local" if os.name == "nt" else (cfg.get("mode") or ("local" if is_wsl() else "remote"))
    print("BALL x PIT helper setup")
    print("  local  = the game runs on this PC")
    print("  remote = the game runs on another PC reached with ssh")
    mode = answers.get("mode") or _ask("Where does the game run (local/remote)?", guess)
    if mode not in ("local", "remote"):
        raise SystemExit(f"mode must be local or remote, not {mode!r}")
    cfg["mode"] = mode
    if mode == "remote":
        cfg["ssh_host"] = answers.get("ssh_host") or _ask("ssh host of the game PC", cfg.get("ssh_host") or os.environ.get("BALLXPIT_SSH_HOST") or "gamepc")
    host = make_host(cfg)
    print("Looking for the save folder and Steam ...")
    try:
        save_dir = cfg.get("save_dir") or host.find_save_dir()
        userdata = cfg.get("steam_userdata") or host.find_steam_userdata()
        caches = host.find_remotecaches(userdata) if userdata else []
    except HostError as e:
        raise SystemExit(f"could not reach the game PC: {e}")
    print(f"  save folder:    {save_dir or 'NOT FOUND (set save_dir in ' + path + ')'}")
    print(f"  Steam userdata: {userdata or 'NOT FOUND (set steam_userdata in ' + path + ')'}")
    print(f"  cloud caches:   {len(caches)} for BALL x PIT" + (f" ({', '.join(caches)})" if caches else ""))
    if not caches:
        print("  No Steam Cloud cache for the game: if Steam Cloud is off for BALL x PIT, set cloud_check to false.")
    # Store found paths only when the user overrode them; otherwise keep null so they are found again each start.
    if not cfg.get("token") or answers.get("new_token"):
        cfg["token"] = new_token()
    save(cfg, path)
    print(f"\nWrote {path}")
    if answers.get("auto"):
        return cfg
    print(f"Token (paste it into the web app once): {cfg['token']}")
    if FROZEN:
        print("To start the helper, double-click ballxpit-helper.exe (the first start does this for you).")
    else:
        print("Start the helper with:  python3 -m helper   (on Windows: py -m helper)")
    return cfg
