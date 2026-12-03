# PyInstaller spec for ballxpit-helper.exe: one file, console window.
#   pip install pyinstaller && pyinstaller packaging/helper.spec   (run from the repository root, on Windows)
# The helper imports tools/save_layout.py (and through it odin, decode_save, enums) and reads data/buildings.json and
# data/characters.json; they are bundled and unpacked next to the program when it starts (helper/config.py ROOT).
#
# The harvest job (helper/harvest.py: aim, camera, dialogs, pause menu, forecast) reads the screen with NumPy, SciPy and
# Pillow and needs tools/harvest_{aim,camera,model}.py with their calibrations and screen templates (data/harvest-*.json,
# data/ref/). When those files are in the tree, they and the three packages are bundled; a tree without them (the public
# export today) builds the small helper as before, which says the harvest needs them. SciPy subpackages the harvest
# path never imports are left out (`ballxpit-helper.exe harvest-check` shows what a build carries).
import glob
import os

root = os.path.abspath(os.path.join(SPECPATH, ".."))
HARVEST_TOOLS = ["harvest_aim", "harvest_camera", "harvest_model"]
harvest = all(os.path.exists(os.path.join(root, "tools", m + ".py")) for m in HARVEST_TOOLS) and \
    os.path.isdir(os.path.join(root, "data", "ref")) and not os.environ.get("BXP_HELPER_SMALL")
harvest_datas = []
if harvest:
    for f in ["harvest-calib.json", "harvest-calib-1526.json", "harvest-camera.json", "harvest-model.json"]:
        if os.path.exists(os.path.join(root, "data", f)):
            harvest_datas.append((os.path.join(root, "data", f), "data"))
    for p in glob.glob(os.path.join(root, "data", "ref", "**", "*"), recursive=True):
        rel = os.path.relpath(p, os.path.join(root, "data"))
        r = rel.replace(os.sep, "/")
        # not read by the helper: ref/user (sources the templates were cut from), ref/run (tools/run_idle.py),
        # ref/rearrange_view.png (7.4 MB; tools/apply_layout.py's screen-driven rearrange, never run by the helper)
        if os.path.isfile(p) and not r.startswith(("ref/user/", "ref/run/")) and r != "ref/rearrange_view.png":
            harvest_datas.append((p, os.path.join("data", os.path.dirname(rel))))
# SciPy subpackages the harvest path never imports (and every test package): left out to keep the .exe small
SCIPY_UNUSED = ["scipy.cluster", "scipy.datasets", "scipy.differentiate", "scipy.fftpack", "scipy.io", "scipy.misc",
                "scipy.odr", "scipy.conftest"]
TEST_PACKAGES = ["numpy.tests", "numpy.testing.tests", "numpy.typing.tests",
                 "PIL.AvifImagePlugin", "PIL._avif",  # AVIF codec: 4.3 MB, the harvest reads PNG/JPEG only
                 "PIL.ImageQt", "PIL.ImageTk", "PIL.ImageShow", "scipy._lib.tests"]

a = Analysis(
    [os.path.join(root, "packaging", "helper_exe.py")],
    pathex=[root, os.path.join(root, "tools")],
    datas=[
        (os.path.join(root, "data", "buildings.json"), "data"),
        (os.path.join(root, "data", "characters.json"), "data"),
        (os.path.join(root, "tools", "save_layout.py"), "tools"),
        (os.path.join(root, "tools", "decode_save.py"), "tools"),
        (os.path.join(root, "tools", "odin.py"), "tools"),
        (os.path.join(root, "tools", "enums.py"), "tools"),
    ] + harvest_datas,
    hiddenimports=["helper", "helper.config", "helper.host", "helper.jobs", "helper.server", "helper.fakehost", "helper.window", "helper.gameart", "helper.gamemodels", "helper.gamescene", "helper.gameeffects", "helper.live", "helper.update", "helper.ed25519",
                   "save_layout", "decode_save", "odin", "enums"]
                  + (["helper.harvest", "helper.now", "helper.pause", "helper.recording"] + HARVEST_TOOLS
                     if harvest else []),
    excludes=["tkinter", "matplotlib", "pytest", "IPython"]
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
    console=True,
    upx=False,
    debug=False,
    strip=False,
)
