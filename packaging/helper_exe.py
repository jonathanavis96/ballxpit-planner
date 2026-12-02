"""Entry point of ballxpit-helper.exe (built by packaging/helper.spec).

Double-clicked (no arguments): no questions. The first start writes config.json next to the program for "the game is
on this PC" (it finds the save folder and Steam by itself and makes a token); every start then serves, opens the web
app already connected (a one-time code in the link's fragment, see helper/server.py Pairing) and shows a small
status window. A second double-click while it runs just opens the web app again.

With arguments it behaves like `python -m helper` (for example `ballxpit-helper.exe --setup` for the two-PC setup,
`ballxpit-helper.exe --setup --new-token` or `ballxpit-helper.exe status`).
"""
import os
import sys

from helper import config
from helper.__main__ import main


def run():
    args = sys.argv[1:]
    try:
        if not args:
            if not os.path.exists(config.CONFIG_PATH):
                config.setup(config.CONFIG_PATH, {"mode": "local", "auto": True})
                print()
            return main(["--open", "--window"]) or 0
        return main(args) or 0
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    except Exception as e:  # keep the window open long enough to read what went wrong
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    code = run()
    if not sys.argv[1:] and code:  # double-clicked and it stopped on a problem: keep the message on screen
        try:
            input("\nPress Enter to close this window.")
        except EOFError:
            pass
    sys.exit(code)
