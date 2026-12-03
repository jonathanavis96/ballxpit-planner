"""Write a release tag's version into helper/__init__.py before the .exe is built, so the helper knows which version
it is (the self-update compares it with the site's manifest, helper/update.py).

    python packaging/stamp_version.py v0.2.6
"""
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def stamp(tag, path=os.path.join(ROOT, "helper", "__init__.py")):
    m = re.fullmatch(r"v?(\d{1,4}\.\d{1,4}\.\d{1,4})", tag.strip())
    if not m:
        raise SystemExit(f"stamp_version: {tag!r} is not a vX.Y.Z tag")
    text = open(path, encoding="utf-8").read()
    new, n = re.subn(r'^VERSION = "[^"]*"', f'VERSION = "{m.group(1)}"', text, count=1, flags=re.M)
    if n != 1:
        raise SystemExit(f"stamp_version: no VERSION line in {path}")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(new)
    return m.group(1)


if __name__ == "__main__":
    print(stamp(sys.argv[1]))
