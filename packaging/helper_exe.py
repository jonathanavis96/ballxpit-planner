"""Entry point of ballxpit-helper.exe (built by packaging/helper.spec).

Double-clicked: the first start asks where the game runs (press Enter for "this PC") and makes a token, then the
helper serves until the window is closed. With arguments it behaves like `python -m helper` (for example
`ballxpit-helper.exe --setup --new-token` or `ballxpit-helper.exe status`).
"""
import os
import sys

from helper import config
from helper.__main__ import main


def run():
    args = sys.argv[1:]
    try:
        if not args and not os.path.exists(config.CONFIG_PATH):
            code = main(["--setup"])
            if code:
                return code
            print()
        return main(args) or 0
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 1
    except Exception as e:  # keep the window open long enough to read what went wrong
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    code = run()
    if not sys.argv[1:]:
        try:
            input("\nPress Enter to close this window.")
        except EOFError:
            pass
    sys.exit(code)
