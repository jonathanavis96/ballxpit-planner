"""A pretend game PC in a temporary folder, for `python3 -m helper selftest` and the README examples.

Real files (a copy of a real save folder, a remotecache.vdf in Steam's own format) and a simulated game process,
Steam sync and main menu. Knobs make it misbehave: a game that will not close, Steam that never syncs, an upload
that arrives corrupted, a game started or a save changed in the middle of a write, a menu that never shows, a load
error, a game that falls back to meta1_backup.yankai.
"""
import math
import os
import posixpath
import shutil
import struct
import tempfile
import zlib

from . import APP_ID, aimread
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
        self.own_sha = fake_sha(self.meta())  # meta1.yankai as the game itself last wrote it (the pause-menu save)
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
        self.screen = "town"            # the harvest job's pretend screen (desktop_steps)
        self.cursor = (0, 0)
        self.running_shots = 0
        self.launched_aim = None
        self.move_before_click = False
        self.cover_beyond = None         # tiles: with the cursor's ground point farther than this from the launcher,
                                         # its hover card hides all but the preview's first 2 dots (cycle 7, 3 Dec)
        self.after_launch = "dialog"     # what the pretend game shows when the harvest ends ("unlock": over the summary,
                                         # "dialog-short": the summary without its buildings row, "unknown": no summary)
        self.after_away = "town"         # where a closed While You Were Gone (or unknown dialog) leaves the screen
        self.harvest_click = "opens"     # a Harvest click: "opens" harvest mode, "late-notice" (While You Were Gone
        # comes up and takes the click, once), or N (int): harvest mode shows only on the N-th look after the click
        self.menu_opts = []              # the options of each menu_continue call
        self.lost_wheels = 0             # the first N wheel turns (a desktop_steps call with wheel steps) are ignored
        # whole, as harvest mode took no wheel input yet (3 Dec 10:50)
        self.before_input = None         # the pretend agent's memory check before each input step (fakeagent)
        self.dim_looks = 0               # after a load the town shows its Harvest button dimmed for this many looks
        # (the harvest clock not yet run out), then lit
        self.log_pairs = False           # the harvest job logs its exact pair and refits (to the test's own files)
        self.camera = None               # the harvest camera (None: the 15:26 one); see frame()
        self.camera_after_fit = None     # the camera the pretend game moves to once the job has taken its first frame
        # (after the wheel normalised the view: its first frame in that view)
        self.zoom = None                 # ZoomDist once the wheel turned (harvest mode keeps the camera on the harvest
        self.pan = (0.0, 0.0, 0.0)       # line, harvest_model.guard_camera, plus this pan); None: self.camera as is
        self.preview_follows_cursor = False  # the preview drawn towards the cursor through the pretend camera (as
        # the game does) instead of at aim127's angle: an aim check that tests the camera the job aimed with
        self.opened_zoom = None          # the zoom before the first wheel turn (None: the camera's, or the pit's default
        # zoom where that is past the zoom-out limit, as harvest mode opens there)
        self.launch_bias_deg = 0.0       # the pretend game launches this many degrees off the cursor's aim (an outlier)
        self.swallow_esc = 0             # this many Escs in the town do nothing (the game used them on something else)
        self.hover_box = None            # (x0, y0, x1, y1): a plot for sale there takes the Esc while the cursor is on it
        self.pause_flow = "known"        # Esc in the town: "known" pause menu, "unknown" screen, "no-save" (no write),
        # "stuck" (the Return to Main Menu click does not take),
        # "moved" (the pause menu without its Return to Main Menu button)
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
        self.menu_opts.append(dict(opts))
        self.events.append("menu")
        res = {"menu_after": None, "clicked": False, "gone_after": None, "window": [0, 0, 2560, 1440],
               "click": None, "screenshot": tiny_png()}
        if not self.menu_shows:
            return res
        cx, cy = opts["menu"]["click_at"]
        res.update(menu_after=7, clicked=True, gone_after=4, click=[int(cx * 2560), int(cy * 1440)])
        if opts.get("skip_splash"):  # the pretend game's splash: two clicks after its black screen at 3.1 s
            res.update(splash_clicks=2, splash_armed_after=3.1)
        self.screen = "town-done" if self.dim_looks else "town"
        log = "Earning 120 seconds of resources\nBuildingMgr:OnSaveLoaded()\n"
        if self.load_error:
            log = "Failed to load meta\nSaveMgr:LoadMetaAtPath(String, String)\n" + log
        if self.loads_backup:  # the game could not read meta1.yankai, used the backup, then saved it as meta1
            shutil.copy2(os.path.join(self.save_dir, "meta1_backup.yankai"), self.meta())
        self.write_player_log(log)
        return res

    def screenshot(self):
        return tiny_png()

    # --- the harvest job: a pretend game screen, built from the real frames in data/fixtures/harvest
    FRAMES = {"town": "hvB.jpg", "harvest": "aim127.png", "running": "launchedF.jpg", "dialog": "sum2.jpg",
              "entering": "battle1957.jpg", "build": "build_menu.jpg",
              "dialog-short": "sum1844.jpg",
              "town-done": "after.jpg", "menu": "cont4.jpg", "away": "notice.jpg", "unlock": "hv18.jpg",
              "unknown": "base1.jpg", "battle": "battle1957.jpg", "pause": "hvB.jpg", "pause-unknown": "hvB.jpg",
              "pause-confirm": "hvB.jpg"}  # the pause screens are drawn by pause_frame
    COOLS = {"away": (1278, 1002), "unknown": (1278, 1002), "unlock": (1278, 862), "dialog": (1278, 1142),
             "dialog-short": (1278, 982)}
    # The pause menu and its confirm: live captures (data/ref/user), Return to Main Menu at PAUSE_CLICK, Yes at
    # CONFIRM_YES. pause_flow "moved": the same menu with that button blanked (a menu that does not look as recorded).
    # "covered": its title under a black box (PANEL_BOX).
    # "unknown": a pretend panel on the dimmed town (a screen no template knows).
    PAUSE_PANEL = (1000, 350, 1560, 650)
    PAUSE_CLICK = (1278, 897)
    # "covered": a black box over the menu's title, where the helper's panel showed in the capture of job
    # 20261204-154913 (x 885-1672, y 28-203 of the 2560x1440 window; y + 69 here), down past the title
    PANEL_BOX = (885, 97, 1672, 300)
    BUILD_X = (65, 229)        # the Build menu's X (build_menu.jpg, a player's frame of 8 December)
    CONFIRM_YES = (1097, 862)  # the confirm after Return to Main Menu (live frame of 2 Dec 19:28)

    def pause_frame(self, seed):
        """The pause screens (seed 1 the menu, 2 a screen no template knows, 3 the confirm), drawn once per process:
        they depend only on the seed, pause_flow and the live captures they are cut from."""
        from . import pause
        key = (seed, self.pause_flow if seed == 1 else None, pause.CONFIRM_SOURCE if seed == 3 else None)
        png = _FRAMES.get(key)
        if png is None:
            png = _FRAMES[key] = self._pause_frame(seed)
        return png

    def _pause_frame(self, seed):
        import numpy as np
        from PIL import Image
        from .config import ROOT
        if seed == 3:  # the confirm dialog, a live capture
            from . import pause
            im = Image.open(pause.CONFIRM_SOURCE).convert("RGB")
        elif seed == 1:  # the pause menu, a live capture (2 Dec 19:27)
            im = Image.open(os.path.join(ROOT, "data", "ref", "user", "pause-menu-live-1927.webp")).convert("RGB")
            if self.pause_flow == "moved":
                x, y = self.PAUSE_CLICK
                im.paste((40, 20, 30), (x - 260, y - 40, x + 260, y + 40))
            elif self.pause_flow == "covered":  # the helper's panel as the capture saw it (job 20261204-154913)
                im.paste((0, 0, 0), self.PANEL_BOX)
        else:
            im = Image.open(os.path.join(ROOT, "data", "fixtures", "harvest", self.FRAMES["town"])).convert("RGB")
            im = im.point(lambda v: v * 3 // 10)  # a menu dims the town behind it
            x0, y0, x1, y1 = self.PAUSE_PANEL
            rnd = np.random.default_rng(seed)
            pat = (rnd.random(((y1 - y0) // 20, (x1 - x0) // 20)) > 0.5).astype(np.uint8) * 200 + 40
            pat = np.kron(pat, np.ones((20, 20), np.uint8))
            im.paste(Image.fromarray(np.stack([pat] * 3, -1)), (x0, y0))
        return _png(im)

    def harvest_frame(self, data):
        """The harvest-mode frame at the pretend camera: aim127 (the 15:26 camera) carried to self.camera through
        the ground plane (the UI panels stay where they are), with the save's wheat fields drawn on it as gold
        squares where that camera sees them. Drawn once per process for each set of what it is drawn from (the
        frame, the save, the camera and camera file, and in the standard view the model file and the card cover)."""
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_camera as hc
        import harvest_model as hm
        with open(self.meta(), "rb") as f:
            meta = f.read()
        with open(hc.CAMERA_PATH, "rb") as f:
            cam_file = f.read()
        key = ("harvest", sha1_bytes(data), sha1_bytes(meta), sha1_bytes(cam_file),
               tuple(float(v) for v in self.current_camera()), self.zoom)
        if self.zoom is not None:
            with open(hm.MODEL_PATH, "rb") as f:
                key += (sha1_bytes(f.read()), self.cover_beyond,
                        self.cursor if self.cover_beyond is not None or self.preview_follows_cursor else None)
        png = _FRAMES.get(key)
        if png is None:
            if len(_FRAMES) > 32:  # ~2 MB a frame
                _FRAMES.clear()
            png = _FRAMES[key] = self._harvest_frame(data)
        return png

    def _harvest_frame(self, data):
        import io
        import sys
        import numpy as np
        from PIL import Image, ImageDraw
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_aim as ha
        import harvest_camera as hc
        import save_layout as sl
        cam = hc.load_camera()
        C = self.current_camera()
        im = Image.open(io.BytesIO(data)).convert("RGB")
        fixture = im.copy()
        if np.linalg.norm(C - cam["C_base"]) > 1e-9:
            # any other camera: the pit of this save drawn by the camera model (harvest_camera.render_pit: the rim, the
            # desert, the floor; the job's pit fit reads the rim), the UI panels of the 15:26 frame pasted on top. A
            # warp of the 15:26 frame through the ground plane would put the rim (2.3 tiles above it) wrong
            with open(self.meta(), "rb") as f:
                tiles = sorted(sl.purchased_tiles(_parsed(f.read())))
            g = hc.render_pit(tiles, C, cam, seed=1).astype(np.uint8)
            im = Image.fromarray(np.stack([g, g, g], -1))
        d = ImageDraw.Draw(im)
        with open(self.meta(), "rb") as f:
            root = _parsed(f.read())
        fields = hc.wheat_from_save(root)
        for P in hc.field_quads(cam, C, fields, 1):
            d.polygon([tuple(p) for p in P], fill=(205, 140, 58))
        # the UI panels last, as the game draws them over the town: zoomed in, a field can lie under the Harvest Clock
        for box in [ha.CLOCK_BOX, *ha.UI_BOXES]:
            im.paste(fixture.crop(box), box[:2])
        if self.zoom is not None:
            # the standard view: aim127's dots, warped from the 15:26 zoom, break up (3-px dots resampled); draw the
            # game's preview instead, from the save's launcher at aim127's angle, through the model's camera of this
            # view: the simulator's StartLine + BounceLine in this save's town (engine.Preview; red by
            # the game's rule), 3-px dots every 0.2 tile (aim127: 15 px apart at 15:26), up to 3.4 tiles
            a = np.asarray(im).copy()
            pink = np.all(np.abs(a.astype(int) - ha.DOT_RGB) < 45, axis=-1)
            a[pink] = 0
            im = Image.fromarray(a)
            d = ImageDraw.Draw(im)
            cal = self.view_calib()
            x, _ = sl.current_launch(root)
            # aim127's angle, or (preview_follows_cursor) the angle the cursor aims at through this camera, the
            # pretend game's own: the direction from the launcher to where the cursor's ray meets the ground
            ang = (min(ha.AIM_MAX, max(ha.AIM_MIN, ha.pixel_angle(cal, self.cursor, x))) if self.preview_follows_cursor
                   else self.PREVIEW_ANGLE)
            pr = preview_of(self.meta())(x, ang)
            Q = np.array([ha.world_to_grid(p) for p in pr["pts"]])
            col = (230, 77, 77) if pr["red"] else ha.DOT_RGB
            covered = False
            if self.cover_beyond is not None:
                gc = ha.to_grid(cal, [self.cursor])[0]
                covered = math.hypot(gc[0] - Q[0][0], gc[1] - Q[0][1]) > self.cover_beyond
            if covered:  # the card hides the dots: no dot-coloured pixel left around the preview but its first 2
                C = np.array([ha.preview_to_px(cal, *ha.world_to_grid(p)) for p in pr["pts"]])
                x0, y0 = (np.maximum(C.min(0) - 120, 0)).astype(int)
                x1, y1 = (C.max(0) + 120).astype(int)
                a = np.asarray(im).copy()
                sub = a[y0:y1, x0:x1].astype(int)
                r, g, b = sub[..., 0], sub[..., 1], sub[..., 2]
                m = ((r >= 120) & (b >= g - 10) & (r - g <= 90)) | np.all(np.abs(sub - ha.DOT_RGB) < 70, axis=-1)
                sub[m] = (38, 24, 30)
                a[y0:y1, x0:x1] = sub
                im = Image.fromarray(a)
                d = ImageDraw.Draw(im)
            for t in np.arange(0.4, 0.61 if covered else 3.41, 0.2):
                g = _along(Q, t)
                if g is None:
                    break
                px, py = ha.preview_to_px(cal, *g)  # where the game draws it (the preview's scale)
                d.rectangle((round(px) - 1, round(py) - 1, round(px) + 1, round(py) + 1), fill=col)
        return _png(im)

    PREVIEW_ANGLE = 126.49593189633657  # the preview line of aim127 (what the game recorded for that launch)

    def view_calib(self):
        """The calibration of the pretend game's camera in the view it is in (self.zoom, self.pan)."""
        import numpy as np
        import harvest_model as hm
        model = hm.load_model()
        cal = hm.view_calib(model, self.zoom, self.rows())
        if any(self.pan):
            c = model["camera"]
            H = hm.plane_h(c["f"], c["cx"], c["cy"], c["R"], np.add(cal["model_camera"], self.pan))
            cal = {**cal, "H": H, "Hinv": np.linalg.inv(H)}
        return cal

    def current_camera(self):
        """The pretend harvest camera (harvest_camera.fit coordinates)."""
        import sys
        import numpy as np
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_camera as hc
        import harvest_model as hm
        if self.zoom is not None:
            return hm.guard_camera(hm.load_model(), self.zoom, self.rows()) + np.asarray(self.pan, dtype=float)
        return hc.load_camera()["C_base"] if self.camera is None else np.asarray(self.camera, dtype=float)

    def rows(self):
        """The pit's rows in the pretend save (harvest mode pans the camera with them)."""
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_aim as ha
        import harvest_model as hm
        with open(self.meta(), "rb") as f:
            return hm.pit_rows(ha.town_bounds(_parsed(f.read())))

    def wheel(self, delta):
        """One wheel event in harvest mode: two zoom steps a notch (BaseCamMgr.ZoomIn / ZoomOut, x 0.9 / x 1/0.9,
        each clamped to 20 .. 90 and acting only from inside that range), about the harvest line. A pit whose default
        zoom is past 90 (harvest_model.zoom_out_view) is at that zoom before the first turn, as harvest mode opens."""
        import sys
        import numpy as np
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_camera as hc
        import harvest_model as hm
        if self.zoom is None:  # where the pretend camera is now along the line
            m = hm.load_model()
            g = m["guard_line"]
            a = hc.axis(hc.load_camera())
            self.zoom = float(np.clip((np.asarray(g["P0"]) - self.current_camera()) @ a / g["kz"], hm.ZOOM_MIN,
                                      hm.ZOOM_MAX))
            import harvest_aim as ha
            with open(self.meta(), "rb") as f:
                b = ha.town_bounds(_parsed(f.read()))
            if self.opened_zoom is not None or hm.zoom_out_view(hm.pit_rows(b), hm.pit_cols(b)) > hm.ZOOM_MAX:
                self.zoom = (self.opened_zoom if self.opened_zoom is not None
                             else hm.default_zoom(hm.pit_rows(b), hm.pit_cols(b)))
        for _ in range(hm.STEPS_PER_NOTCH * abs(int(delta)) // 120):
            if delta > 0 and self.zoom > hm.ZOOM_MIN:      # ZoomIn
                self.zoom = max(hm.ZOOM_MIN, self.zoom * hm.ZOOM_STEP)
            elif delta < 0 and self.zoom < hm.ZOOM_MAX:    # ZoomOut
                self.zoom = min(hm.ZOOM_MAX, self.zoom / hm.ZOOM_STEP)

    def frame(self, name):
        from .config import ROOT
        with open(os.path.join(ROOT, "data", "fixtures", "harvest", self.FRAMES[name]), "rb") as f:
            data = f.read()
        if name == "harvest":
            return self.harvest_frame(data)
        if name in ("pause", "pause-unknown", "pause-confirm"):
            return self.pause_frame({"pause": 1, "pause-unknown": 2, "pause-confirm": 3}[name])
        if name == "unknown":  # a notice the job does not know: While You Were Gone with another title
            png = _FRAMES.get("unknown")
            if png is None:
                import io
                from PIL import Image, ImageDraw
                im = Image.open(io.BytesIO(data)).convert("RGB")
                ImageDraw.Draw(im).rectangle((1000, 500, 1560, 600), fill=(40, 30, 40))
                png = _FRAMES["unknown"] = _png(im)
            return png
        return data

    def game_aim(self):
        """(aim, the cursor's world position, the launcher's) in the pretend game: from its launcher (LastHarvestX of the
        save) towards the cursor through the harvest calibration, turned by launch_bias_deg (a camera model that is
        off), the aim as float32 numbers."""
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_aim as ha
        import harvest_camera as hc
        import save_layout as sl
        x, _ = sl.current_launch(_parsed(open(self.meta(), "rb").read()))
        cal = ha.load_calib()
        if self.zoom is not None:  # the model's camera of that view, panned
            cal = self.view_calib()
        elif self.camera is not None:
            cal = hc.frame_calib(hc.load_camera(), self.camera, cal)
        g = ha.to_grid(cal, [self.cursor])[0]
        dx, dy = g[0] - ha.world_to_gx(x), g[1] - ha.LAUNCH_GY
        n = math.hypot(dx, dy)
        b = math.radians(self.launch_bias_deg)
        aim = tuple(aimread.f32(aimread.bits_of(v)) for v in ((dx * math.cos(b) - dy * math.sin(b)) / n,
                                                              (dx * math.sin(b) + dy * math.cos(b)) / n))
        y0 = (ha.LAUNCH_GY - 0.5) * ha.TILE
        return aim, (x + aim[0] * n * ha.TILE, y0 + aim[1] * n * ha.TILE, 0.0), (x, y0, 0.0)

    def desktop_steps(self, steps, timeout=300):
        """Harvest-job steps against a pretend screen (self.screen). The pretend game aims from its launcher
        (LastHarvestX of the save) towards the cursor through the harvest calibration, launches on click_here,
        shows the summary after two screenshots, and writes the launch into the save when the summary is closed."""
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_aim as ha
        import save_layout as sl
        from .host import check_steps
        check_steps(steps)  # as the real hosts: a pointer step off the game monitor refuses the whole list
        out = {"log": [], "stopped": None, "cursor": list(self.cursor), "shots": {}}
        lost = self.lost_wheels > 0 and any(st[0] == "wheel" for st in steps) and self.screen == "harvest"
        if lost:
            self.lost_wheels -= 1
        for st in steps:
            op = st[0]
            why = self.before_input(op) if self.before_input else None  # the agent's memory check (fakeagent)
            if why:
                out["stopped"] = why
                break
            self.events.append(("step", *st))
            if op == "move":
                self.cursor = (_pt(st[1]), _pt(st[2]))
            elif op == "wheel":
                self.cursor = (_pt(st[1]), _pt(st[2]))
                if self.screen == "harvest" and not lost:
                    self.wheel(int(st[3]))
            elif op == "key" and st[1] == "ESCAPE" and self.screen == "harvest":
                self.screen = "town"   # BaseMgr.OnBPressed: harvest mode (kAimWorkers) -> the town (kNormal)
            elif op == "key" and st[1] == "ESCAPE" and self.screen == "entering":
                self.screen = "battle"   # kEnteringLvl: CompleteEnterLvl, the battle starts (job 20261203-195738)
            elif op == "key" and st[1] == "ESCAPE" and self.screen == "pause":
                self.screen = "town"   # BasePauseUI.OnBPressed: Esc on the pause menu resumes
            elif op == "key" and st[1] == "ESCAPE" and self.screen in ("town", "town-done") and self.swallow_esc:
                self.swallow_esc -= 1   # the game used the Esc on something else (a hovered plot): the town stays
            elif op == "key" and st[1] == "ESCAPE" and self.screen in ("town", "town-done") and self.hover_box \
                    and self.hover_box[0] <= self.cursor[0] < self.hover_box[2] \
                    and self.hover_box[1] <= self.cursor[1] < self.hover_box[3]:
                pass   # the Esc only deselects what the cursor is on
            elif op == "key" and st[1] == "ESCAPE" and self.screen in ("town", "town-done"):
                self.screen = "pause-unknown" if self.pause_flow == "unknown" else "pause"
            elif op == "shot":
                if self.screen == "running":
                    self.running_shots += 1
                    if self.running_shots > 2:
                        self.screen = self.after_launch
                out["shots"][st[1]] = self.frame(self.screen)
                if getattr(self, "harvest_pending", 0):
                    self.harvest_pending -= 1
                    if not self.harvest_pending:
                        self.screen = "harvest"
                if self.screen == "town-done" and self.dim_looks:
                    self.dim_looks -= 1
                    if not self.dim_looks:
                        self.screen = "town"
                # the camera moves after the frame the job fits it on: a lossless one (a JPEG look, ["shot", NAME,
                # "jpg"], is only classified)
                if (self.screen == "harvest" and self.camera_after_fit is not None and self.zoom is not None
                        and (len(st) < 3 or st[2] != "jpg")):
                    self.camera, self.camera_after_fit, self.zoom = self.camera_after_fit, None, None
            elif op == "click":
                self.cursor = (_pt(st[1]), _pt(st[2]))
                cool = self.COOLS.get(self.screen)
                on_cool = cool and abs(self.cursor[0] - cool[0]) < 50 and abs(self.cursor[1] - cool[1]) < 25
                if self.screen == "build" and abs(self.cursor[0] - self.BUILD_X[0]) < 30 \
                        and abs(self.cursor[1] - self.BUILD_X[1]) < 30:
                    if not getattr(self, "build_stuck", False):
                        self.screen = "town"
                elif self.screen == "pause" and abs(self.cursor[0] - self.PAUSE_CLICK[0]) < 40 \
                        and abs(self.cursor[1] - self.PAUSE_CLICK[1]) < 25:
                    if self.pause_flow != "stuck":
                        self.screen = "pause-confirm"  # "Are you sure you want to return to the main menu?" Yes / No
                elif self.screen == "pause-confirm" and abs(self.cursor[0] - self.CONFIRM_YES[0]) < 40 \
                        and abs(self.cursor[1] - self.CONFIRM_YES[1]) < 25:
                    self.screen = "menu"
                    if self.pause_flow != "no-save":  # the game writes its save on the way to the main menu
                        with open(self.meta(), "ab") as f:
                            f.write(b"\0")
                        self.own_sha = fake_sha(self.meta())
                elif self.screen == "town" and abs(self.cursor[0] - ha.HARVEST_BUTTON[0]) < 30 \
                        and abs(self.cursor[1] - ha.HARVEST_BUTTON[1]) < 30:
                    if self.harvest_click == "late-notice":
                        self.screen, self.harvest_click = "away", "opens"
                    elif isinstance(self.harvest_click, int):
                        self.harvest_pending = self.harvest_click  # still the town for that many looks
                    else:
                        self.screen = "harvest"
                elif self.screen in ("away", "unknown") and on_cool:
                    self.screen = self.after_away
                elif self.screen == "unlock" and on_cool:
                    self.screen = "dialog"
                elif self.screen in ("dialog", "dialog-short") and on_cool:
                    self.screen = "town-done"
                    data = open(self.meta(), "rb").read()
                    x, _ = sl.current_launch(_parsed(data))
                    # a launch at the plan's exact aim is the one already in the save: the real game's clocks still change
                    # the file, so the nudge (fakeagent._aim_write) stands for them
                    new, _ = sl.build(data, {}, None, (x + getattr(self, "save_nudge", 0.0), self.launched_aim))
                    with open(self.meta(), "wb") as f:
                        f.write(new)
            elif op == "aim_is":
                if self.screen != "harvest":
                    out["stopped"] = "aim-changed the game left harvest mode (state 0)"
                    break
                now = self.game_aim()[0]
                if [aimread.bits_of(v) for v in now] != [int(st[1]), int(st[2])]:
                    out["stopped"] = "aim-changed to " + " ".join(f"{v:.9g}" for v in now)
                    break
            elif op == "click_here":
                if self.move_before_click:
                    self.cursor = (self.cursor[0] + 3, self.cursor[1])
                if self.cursor != (_pt(st[1]), _pt(st[2])):
                    out["stopped"] = f"cursor-moved {self.cursor[0]} {self.cursor[1]}"
                    break
                if self.screen == "harvest":
                    self.launched_aim = self.game_aim()[0]
                    self.screen = "running"
                    self.running_shots = 0
            out["log"].append(" ".join(str(v) for v in st))
        out["cursor"] = list(self.cursor)
        return out

    def click(self, x, y):
        self.events.append(("click", x, y))
        return "clicked"

    def window_state(self):
        rect = getattr(self, "window_rect", None) or [0, 0, 2560, 1440]  # a test may put it on the other monitor
        return {"running": self.running, "window": rect if self.running else None,
                "on_game_monitor": rect[0] >= 0 and rect[0] + rect[2] <= 2560, "cursor": list(self.cursor)}


def _pt(v):
    """A step's coordinate: a whole canonical pixel, or (a window of another size, helper/fakeagent.py) a share of one."""
    f = float(v)
    return int(f) if f == int(f) else f


_FRAMES = {}  # the pretend screens that never change, drawn once per process (pause_frame, frame("unknown"))


_PARSED = {}


def _parsed(data):
    """save_layout.parse(data), kept for the last few saves (the pretend game only reads the tree: its launcher x and
    wheat fields)."""
    key = sha1_bytes(data)
    root = _PARSED.get(key)
    if root is None:
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import save_layout as sl
        if len(_PARSED) >= 4:
            _PARSED.pop(next(iter(_PARSED), None), None)
        root = _PARSED[key] = sl.parse(data)
    return root


def _png(im):
    """A pretend frame as PNG bytes. Lossless at any level: level 1 only makes the file larger and the encode about
    ten times faster than the default (the selftest draws hundreds of full-size frames)."""
    import io
    buf = io.BytesIO()
    im.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def fake_sha(path):
    with open(path, "rb") as f:
        return sha1_bytes(f.read())


_PREVIEWS = {}


def preview_of(meta_path):
    """predict(x, angle) -> the game's aim preview in the town of the save at meta_path (engine.Preview), cached by the
    save's bytes for the run."""
    import hashlib
    from . import engine
    with open(meta_path, "rb") as f:
        key = hashlib.sha1(f.read()).hexdigest()
    if key not in _PREVIEWS:
        _PREVIEWS[key] = engine.Preview(meta_path)
    return _PREVIEWS[key]


def _along(Q, t):
    """The point t (grid units) along the polyline Q, or None past its end."""
    import numpy as np
    for A, B in zip(Q[:-1], Q[1:]):
        L = float(np.hypot(*(B - A)))
        if t <= L:
            return A + (B - A) * (t / L if L else 0.0)
        t -= L
    return None
