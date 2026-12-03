# PyInstaller spec for ballxpit-helper.exe: one file, console window, no extra packages.
#   pip install pyinstaller && pyinstaller packaging/helper.spec   (run from the repository root, on Windows)
# The helper imports tools/save_layout.py (and through it odin, decode_save, enums) and reads data/buildings.json and
# data/characters.json; they are bundled and unpacked next to the program when it starts (helper/config.py ROOT).
import os

root = os.path.abspath(os.path.join(SPECPATH, ".."))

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
    ],
    hiddenimports=["helper", "helper.config", "helper.host", "helper.jobs", "helper.server", "helper.fakehost", "helper.window", "helper.gameart", "helper.gamemodels", "helper.live",
                   "save_layout", "decode_save", "odin", "enums"],
    excludes=["tkinter", "numpy", "PIL"],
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
