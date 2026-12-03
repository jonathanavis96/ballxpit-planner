"""Paths for messages, safe in the packaged helper.

rel(p, root): p relative to root when it is inside it (as os.path.relpath gives), otherwise p as it is. In
ballxpit-helper.exe the root is the unpacked bundle, and the job's folders are beside the program, possibly on another
drive, where os.path.relpath raises ValueError on Windows."""
import os


def rel(p, root):
    try:
        r = os.path.relpath(p, root)
    except ValueError:  # another drive (Windows)
        return p
    return p if r == os.pardir or r.startswith(os.pardir + os.sep) else r

