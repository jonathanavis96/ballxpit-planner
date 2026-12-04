"""Entry point of ballxpit-helper.exe (built by packaging/helper.spec).

Double-clicked (no arguments): no questions. The first start writes config.json next to the program for "the game is
on this PC" (it finds the save folder and Steam by itself and makes a token); every start then serves, opens the web
app already connected (a one-time code in the link's fragment, see helper/server.py Pairing) and sits in the Windows
notification area (helper/tray.py). A second double-click while it runs just opens the web app again. It is built
without a console: what it would print goes to ballxpit-helper.log beside it.

With arguments it behaves like `python -m helper` (for example `ballxpit-helper.exe --setup` for the two-PC setup,
`ballxpit-helper.exe --setup --new-token` or `ballxpit-helper.exe status`), in a console window of its own unless its
output is redirected. `--window` alone is the start with Windows: in the notification area, no web page opened.

The helper runs some tools as programs: `[sys.executable, ROOT/tools/decode_save.py, ...]` (the harvest's aim check,
Harvest now's search, which the .exe refuses). In the .exe, sys.executable is this program, so `ballxpit-helper.exe <bundle>/tools/X.py ARGS`
runs the bundled module X as a script (tool_script); X must be one of TOOL_SCRIPTS, never a file from elsewhere.
"""
import multiprocessing
import os
import runpy
import subprocess
import sys

from helper import config
from helper.__main__ import main


# run as programs on the harvest path (helper/harvest.py's aim-preview check, tools/save_layout.py). Not layout_now,
# layout or buy_next: the .exe does not search (helper/now.py), and layout.py's process pools need fork (Windows spawns)
TOOL_SCRIPTS = {"decode_save"}


def tool_script(args):
    """The bundled tool module that `args` (argv[1:]) starts as a script, or None: a first argument .../tools/X.py
    with X in TOOL_SCRIPTS. The module is run from the bundle, so the path only names it."""
    if not args or not args[0].lower().endswith(".py"):
        return None
    head, name = os.path.split(args[0])
    mod = name[:-3]
    return mod if os.path.basename(head).lower() == "tools" and mod in TOOL_SCRIPTS else None


def run_tool(mod, args):
    sys.argv = [args[0]] + list(args[1:])
    try:
        runpy.run_module(mod, run_name="__main__", alter_sys=True)
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            return e.code or 0
        print(e.code, file=sys.stderr)  # SystemExit("NO PLAN: ..."): Python prints the text, so this does too
        return 1
    return 0


LOG = "ballxpit-helper.log"
LOG_MAX = 1 << 20


def in_tray(args):
    """Whether these arguments start the helper in the notification area (and so need no console)."""
    return not args or "--window" in args


def quiet_children():
    """The programs the helper runs (PowerShell, bxp, taskkill) are console programs; without a console of our own each
    would open a window of its own. The ones that ask for a console of their own (update.spawn_exe) still get it."""
    own = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS
    init = subprocess.Popen.__init__

    def quiet(self, *args, **kw):
        if not kw.get("creationflags", 0) & own:
            kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        init(self, *args, **kw)
    subprocess.Popen.__init__ = quiet


def open_log(home):
    """The log file beside the program (one older one kept), or a sink when the folder cannot be written."""
    path = os.path.join(home, LOG)
    try:
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX:
            os.replace(path, path + ".old")
    except OSError:
        pass
    try:
        return open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return open(os.devnull, "w", encoding="utf-8")


def set_up_output(args):
    """Built without a console, Python has no stdout/stderr (None) unless they are redirected: give the notification-area
    start a log file, and a command its own console. A stream that is redirected stays as it is. Returns whether a
    console was opened for a command (nothing redirected)."""
    redirected = sys.stdout is not None or sys.stderr is not None
    if sys.stdout is not None and sys.stderr is not None:
        return False
    if not in_tray(args) and not redirected:
        import ctypes
        if ctypes.windll.kernel32.AllocConsole():
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
            sys.stderr = sys.stdout
            sys.stdin = open("CONIN$", encoding="utf-8", errors="replace")
            return True
    other = open_log(config.HOME_DIR) if in_tray(args) else (sys.stdout or sys.stderr or open(os.devnull, "w"))
    sys.stdout = sys.stdout or other
    sys.stderr = sys.stderr or other
    return False


def run():
    args = sys.argv[1:]
    mod = tool_script(args)
    if mod:
        return run_tool(mod, args)
    try:
        if in_tray(args) and not os.path.exists(config.CONFIG_PATH) and "--config" not in args:
            config.setup(config.CONFIG_PATH, {"mode": "local", "auto": True})
            print()
        return main(args or ["--open", "--window"]) or 0
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    except Exception as e:  # say what went wrong before it closes (trouble)
        print(f"error: {e}", file=sys.stderr)
        return 1


def trouble(code, console):
    """The helper stopped on a problem: keep the message where the player can see it."""
    if "--updated-from" in sys.argv:
        return  # an update that fails goes back to the old version by itself, which waits for this one's end
    if console and not (code == 0 and config.UPDATED):  # swapped for a new version: nothing may hold the old program
        input("\nPress Enter to close this window.")
    elif code and in_tray(sys.argv[1:]) and os.name == "nt" and getattr(sys, "frozen", False):
        from helper.tray import message
        message("The helper stopped on a problem. What it said is in\n" + os.path.join(config.HOME_DIR, LOG), 0x10)


if __name__ == "__main__":
    # a library's process pool starts workers as `exe --multiprocessing-fork ...`:
    # freeze_support runs them (PyInstaller's hook) before anything here reads the arguments
    multiprocessing.freeze_support()
    own_console = False
    if os.name == "nt" and getattr(sys, "frozen", False):
        own_console = set_up_output(sys.argv[1:])
        if not own_console:
            quiet_children()
    code = run()
    try:
        trouble(code, own_console)
    except (EOFError, KeyboardInterrupt, OSError):
        pass
    sys.exit(code)
