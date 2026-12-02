"""A pretend game PC in a temporary folder, for `python3 -m helper selftest` and the README examples.

Real files (a copy of a real save folder, a remotecache.vdf in Steam's own format) and a simulated game process,
Steam sync and main menu. Knobs make it misbehave: a game that will not close, Steam that never syncs, an upload
that arrives corrupted, a game started or a save changed in the middle of a write, a menu that never shows, a load
error, a game that falls back to meta1_backup.yankai.
"""
import os
import posixpath
import shutil
import struct
import tempfile
import zlib

from . import APP_ID
from .host import DEFAULT_WORK_DIR, TMP_SUFFIX, Host, NativeFiles, sha1_bytes

ACCOUNT = "106871801"


def tiny_png(w=4, h=3, rgb=(40, 30, 50)):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def remotecache_text(shas):
    """remotecache.vdf as Steam writes it, for the given {file name: sha1}."""
    out = [f'"{APP_ID}"', "{", '\t"ChangeNumber"\t\t"2"', '\t"OSType"\t\t"-1"']
    for name, sha in shas.items():
        out += [f'\t"Kenny Sun/BALL x PIT/{name}"', "\t{", '\t\t"root"\t\t"12"', '\t\t"size"\t\t"312841"',
                f'\t\t"sha"\t\t"{sha}"', '\t\t"syncstate"\t\t"1"', "\t}"]
    out.append("}")
    return "\n".join(out) + "\n"


class FakeHost(NativeFiles, Host):
    mode = "fake"
    path = posixpath

    def __init__(self, save_src, root=None, game_side_backups=False, running=False, synced=True):
        self.root = root or tempfile.mkdtemp(prefix="bxp-fake-")
        self.profile = os.path.join(self.root, "Users", "player")
        self.save_dir = os.path.join(self.profile, "AppData", "LocalLow", "Kenny Sun", "BALL x PIT")
        self.userdata = os.path.join(self.root, "Steam", "userdata")
        os.makedirs(self.save_dir)
        for f in ("meta1.yankai", "meta1_backup.yankai", "saveslotinfo.balls"):
            shutil.copy2(os.path.join(save_src, f), os.path.join(self.save_dir, f))
        with open(os.path.join(self.save_dir, "steam_autocloud.vdf"), "w") as f:
            f.write(f'"steam_autocloud.vdf"\n{{\n\t"accountid"\t\t"{ACCOUNT}"\n}}\n')
        self.write_player_log("first run\nBuildingMgr:OnSaveLoaded()\n")
        self.cache = self.cache_path(ACCOUNT)
        os.makedirs(os.path.dirname(self.cache))
        self.game_side = game_side_backups
        self.running = running
        # knobs
        self.quit_works = True
        self.sync_on_exit = True
        self.upload_on_launch = True
        self.corrupt_upload = False
        self.menu_shows = True
        self.load_error = False
        self.loads_backup = False
        self.running_hook = None   # f(call_number) -> True/False to override, or None
        self.cache_read_hook = None
        self.calls = {"game_running": 0, "cache_reads": 0}
        self.events = []
        self.sync_cache() if synced else self.write_cache({"meta1.yankai": "0" * 40})

    # setup helpers
    def cache_path(self, account):
        return os.path.join(self.userdata, account, str(APP_ID), "remotecache.vdf")

    def write_cache(self, shas, account=ACCOUNT):
        p = self.cache_path(account)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(remotecache_text(shas))

    def sync_cache(self):
        self.write_cache({n: self.sha1(os.path.join(self.save_dir, n)) for n in ("meta1_backup.yankai",
                                                                                  "meta1.yankai")})

    def write_player_log(self, text):
        with open(os.path.join(self.save_dir, "Player.log"), "w") as f:
            f.write(text)

    def meta(self):
        return os.path.join(self.save_dir, "meta1.yankai")

    # Host
    def find_save_dir(self):
        return self.save_dir

    def find_steam_userdata(self):
        return self.userdata

    def find_remotecaches(self, userdata):
        out = []
        for acc in sorted(os.listdir(userdata)):
            p = os.path.join(userdata, acc, str(APP_ID), "remotecache.vdf")
            if os.path.isfile(p):
                out.append(p)
        return out

    def game_backup_root(self):
        return os.path.join(self.profile, DEFAULT_WORK_DIR, "save-backups") if self.game_side else None

    def read_file(self, p):
        if p.endswith("remotecache.vdf"):
            self.calls["cache_reads"] += 1
            if self.cache_read_hook:
                self.cache_read_hook(self.calls["cache_reads"])
        return super().read_file(p)

    def write_file(self, p, data):
        if self.corrupt_upload and p.endswith(TMP_SUFFIX):
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        super().write_file(p, data)

    def game_running(self):
        self.calls["game_running"] += 1
        if self.running_hook:
            v = self.running_hook(self.calls["game_running"])
            if v is not None:
                self.running = v
        return self.running

    def quit_game(self, timeout=60):
        self.events.append("quit")
        if not self.running:
            return True, "not-running"
        if not self.quit_works:
            return False, f"still-running close-sent=1 waited={timeout}"
        self.running = False
        if self.sync_on_exit:
            self.sync_cache()
        return True, "closed close-sent=1 after=2"

    def launch_game(self, timeout=120):
        self.events.append("launch")
        self.running = True
        if self.upload_on_launch:
            self.sync_cache()
        return True, "started after=3"

    def menu_continue(self, opts):
        self.events.append("menu")
        res = {"menu_after": None, "clicked": False, "gone_after": None, "window": [0, 0, 2560, 1440],
               "click": None, "screenshot": tiny_png()}
        if not self.menu_shows:
            return res
        cx, cy = opts["menu"]["click_at"]
        res.update(menu_after=7, clicked=True, gone_after=4, click=[int(cx * 2560), int(cy * 1440)])
        log = "Earning 120 seconds of resources\nBuildingMgr:OnSaveLoaded()\n"
        if self.load_error:
            log = "Failed to load meta\nSaveMgr:LoadMetaAtPath(String, String)\n" + log
        if self.loads_backup:  # the game could not read meta1.yankai, used the backup, then saved it as meta1
            shutil.copy2(os.path.join(self.save_dir, "meta1_backup.yankai"), self.meta())
        self.write_player_log(log)
        return res

    def screenshot(self):
        return tiny_png()

    def click(self, x, y):
        self.events.append(("click", x, y))
        return "clicked"


def fake_sha(path):
    with open(path, "rb") as f:
        return sha1_bytes(f.read())
