# PyInstaller spec for ballxpit-helper.exe: one file, no console window (an icon by the clock: helper/tray.py).
#   cargo build --release -p bxp-cli   (in engine-rs, with RUSTFLAGS="-C target-feature=+crt-static")
#   pip install pyinstaller && pyinstaller packaging/helper.spec   (run from the repository root, on Windows)
# The Rust engine (engine-rs/target/release/bxp.exe, or the file BXP_ENGINE names) goes in as bin/bxp.exe with the game
# data it reads; a build without it fails. The layout tools (harvest_sim, layout, economy, gatherer_hut) are left
# out on purpose: the helper runs bxp itself (helper/engine.py).
# The helper imports tools/save_layout.py and tools/save_buy.py (and through them odin, decode_save, enums,
# upgrades_available) and reads data/buildings.json and
# data/characters.json; they are bundled and unpacked next to the program when it starts (helper/config.py ROOT).
#
# The harvest job (helper/harvest.py: aim, camera, dialogs, pause menu, forecast) reads the screen with NumPy, SciPy and
# Pillow and needs tools/game_view.py and harvest_{aim,camera,model}.py with their calibrations and screen templates (data/harvest-*.json,
# data/ref/): they and the three packages are bundled. A tree without one of them fails the build (v0.2.6 and v0.2.7 went
# out unable to harvest because the export left them out and the build said nothing); BXP_HELPER_SMALL=1 builds the small
# helper without the harvest on purpose. SciPy subpackages the harvest
# path never imports are left out (`ballxpit-helper.exe harvest-check` shows what a build carries).
import glob
import importlib.util
import os

root = os.path.abspath(os.path.join(SPECPATH, ".."))
HARVEST_TOOLS = ["game_view", "harvest_aim", "harvest_camera", "harvest_model"]
HARVEST_DATA = ["harvest-calib.json", "harvest-calib-1526.json", "harvest-camera.json", "harvest-model.json"]
harvest = not os.environ.get("BXP_HELPER_SMALL")
harvest_datas = []
engine_bin = []
if harvest:
    bxp = "bxp.exe" if os.name == "nt" else "bxp"
    engine = os.environ.get("BXP_ENGINE") or os.path.join(root, "engine-rs", "target", "release", bxp)
    gamedata = os.path.join(root, "web", "app", "src", "data", "gamedata.json")
    missing = [p for p in [f"tools/{m}.py" for m in HARVEST_TOOLS] + [f"data/{f}" for f in HARVEST_DATA]
               + ["data/ref/pause_menu.json", "data/ref/harvest_clock.png", "data/ref/town/index.json"]
               if not os.path.exists(os.path.join(root, p))]
    missing += [p for p in (engine, gamedata) if not os.path.exists(p)]
    for m in ("numpy", "scipy", "PIL"):
        if importlib.util.find_spec(m) is None:
            missing.append(f"the Python package {m}")
    if missing:
        raise SystemExit("helper.spec: the harvest cannot be bundled, missing: " + ", ".join(missing)
                         + " (BXP_HELPER_SMALL=1 builds the helper without the harvest)")
    if os.path.basename(engine) != bxp:
        raise SystemExit(f"helper.spec: BXP_ENGINE must name a file called {bxp}")
    engine_bin.append((engine, "bin"))
    # the recorder's ffmpeg (packaging/ffmpeg/build.sh: gdigrab + Windows' H.264 encoder + mp4, ~3 MB, LGPL), for a
    # harvest a player asks to record (helper/recording.py own_ffmpeg); BXP_FFMPEG names it, else build/ffmpeg/ffmpeg.exe.
    # Without it the helper still harvests, unrecorded (the job says why)
    ffmpeg = os.environ.get("BXP_FFMPEG") or os.path.join(root, "build", "ffmpeg", "ffmpeg.exe")
    if os.path.isfile(ffmpeg):
        if os.path.basename(ffmpeg) != "ffmpeg.exe":
            raise SystemExit("helper.spec: BXP_FFMPEG must name a file called ffmpeg.exe")
        engine_bin.append((ffmpeg, "bin"))
    elif os.environ.get("BXP_FFMPEG"):
        raise SystemExit(f"helper.spec: BXP_FFMPEG {ffmpeg} does not exist")
    harvest_datas.append((gamedata, os.path.join("web", "app", "src", "data")))
    for f in HARVEST_DATA:
        harvest_datas.append((os.path.join(root, "data", f), "data"))
    for p in glob.glob(os.path.join(root, "data", "ref", "**", "*"), recursive=True):
        rel = os.path.relpath(p, os.path.join(root, "data"))
        r = rel.replace(os.sep, "/")
        # not read by the helper: ref/user (sources the templates were cut from), ref/run (tools/run_idle.py),
        # ref/rearrange_view.png (7.4 MB; tools/apply_layout.py's screen-driven rearrange, never run by the helper)
        if os.path.isfile(p) and not r.startswith(("ref/user/", "ref/run/")) and r != "ref/rearrange_view.png":
            harvest_datas.append((p, os.path.join("data", os.path.dirname(rel))))
# the layout tools around bxp: imported only by the tools' own tests and reports, and by the replay check of a recorded
# harvest (helper/replaycheck.py: tools/trace_check.py builds bxp's request with harvest_sim, layout and economy; every
# bounce is bxp's), which bundles those three
PYTHON_ENGINE = ["gatherer_hut", "planner"]
REPLAY_TOOLS = ["trace_check", "harvest_sim", "layout", "economy", "fdlibm", "paths"]
# SciPy subpackages the harvest path never imports (and every test package): left out to keep the .exe small
SCIPY_UNUSED = ["scipy.cluster", "scipy.datasets", "scipy.differentiate", "scipy.fftpack", "scipy.io", "scipy.misc",
                "scipy.odr", "scipy.conftest"]
TEST_PACKAGES = ["numpy.tests", "numpy.testing.tests", "numpy.typing.tests",
                 "PIL.AvifImagePlugin", "PIL._avif",  # AVIF codec: 4.3 MB, the harvest reads PNG/JPEG only
                 "PIL.ImageQt", "PIL.ImageTk", "PIL.ImageShow", "scipy._lib.tests"]

a = Analysis(
    [os.path.join(root, "packaging", "helper_exe.py")],
    pathex=[root, os.path.join(root, "tools")],
    binaries=engine_bin,
    datas=[
        # the mark (web/app/scripts/brand-art.py): the plain icon, and the tray's with a state dot (helper/tray.py ICONS)
        (os.path.join(root, "packaging", "helper.ico"), "packaging"),
        (os.path.join(root, "packaging", "helper-connected.ico"), "packaging"),
        (os.path.join(root, "packaging", "helper-busy.ico"), "packaging"),
        (os.path.join(root, "data", "buildings.json"), "data"),
        (os.path.join(root, "data", "characters.json"), "data"),
        (os.path.join(root, "tools", "save_layout.py"), "tools"),
        (os.path.join(root, "tools", "decode_save.py"), "tools"),
        (os.path.join(root, "tools", "odin.py"), "tools"),
        (os.path.join(root, "tools", "enums.py"), "tools"),
        (os.path.join(root, "tools", "save_buy.py"), "tools"),  # the site's Buy / Upgrade / Buy all (helper/jobs.py start_buy)
        (os.path.join(root, "tools", "upgrades_available.py"), "tools"),  # the game's upgrade prices, for save_buy
        (os.path.join(root, "helper", "mem_layout.json"), "helper"),  # where the agent reads the game's aim (helper/aimread.py)
    ] + [(os.path.join(root, "helper", "agent", f), os.path.join("helper", "agent"))  # helper/agent.py AGENT_DIR: the
         for f in ("BxpAgent.cs", "agent.ps1", "relay.ps1")]                          # screen agent a local job starts
      + harvest_datas,
    hiddenimports=["helper", "helper.harvest_check", "helper.config", "helper.host", "helper.jobs", "helper.server", "helper.fakehost", "helper.window", "helper.tray", "helper.autostart", "helper.engine", "helper.searchlog", "helper.usage", "helper.library", "helper.overlay", "helper.overlaywatch", "helper.steps", "helper.steptimes", "helper.agent", "helper.autoharvest", "helper.autoharvest_player", "helper.gameart", "helper.gamemodels", "helper.gamescene", "helper.gameeffects", "helper.live", "helper.update", "helper.ed25519",
                   "save_layout", "decode_save", "odin", "enums", "save_buy", "upgrades_available"]
                  + (["helper.harvest", "helper.aimread", "helper.aimwrite", "helper.memcheck", "helper.memtrace", "helper.agent", "helper.now", "helper.pause", "helper.recording", "helper.replaycheck"] + HARVEST_TOOLS + REPLAY_TOOLS
                     if harvest else []),
    excludes=["tkinter", "matplotlib", "pytest", "IPython"] + PYTHON_ENGINE
             + ((SCIPY_UNUSED + TEST_PACKAGES if not os.environ.get("BXP_HELPER_NOTRIM") else [])  # NOTRIM: to measure
                if harvest else ["numpy", "scipy", "PIL"]),
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ballxpit-helper",
    console=False,
    icon=os.path.join(root, "packaging", "helper.ico"),
    upx=False,
    debug=False,
    strip=False,
)
