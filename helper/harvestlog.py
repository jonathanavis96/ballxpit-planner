"""The player's harvests in real time, for the site's re-roll paybacks in real days (GET /api/harvests).

The save counts harvests (NumHarvests) but holds no wall clock: its WorldTime counts play and offline time in steps, not
days of the player's life. The save file's write time is a wall clock, so the helper keeps a point (write time, harvests)
whenever it reads a save that counts a harvest more than the last point: every save the site reads through it
(GET /api/save, its jobs' reads), and once, the saves in its backups folder (their folder name is the backup's time).
A point is one short line in harvests.jsonl beside config.json; only the last POINTS_KEPT are kept.

The site measures harvests a day over the last 7 days from these points (web/app/src/lib/realPace.ts).
"""
import json
import os
import re
import threading
import time

POINTS_KEPT = 2000
FILE_NAME = "harvests.jsonl"
# .NET DateTime ticks of 1970-01-01 (the remote host's stamp is size:LastWriteTimeUtc.Ticks)
TICKS_1970 = 621355968000000000
# one lock per log file, shared by every HarvestLog on it (Game.on_screen makes a second Game on the same jobs folder;
# Codex, PR #303)
_LOCKS = {}
_LOCKS_LOCK = threading.Lock()


def _lock_for(path):
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(os.path.abspath(path), threading.Lock())


def stamp_time(stamp, now=None):
    """The write time (epoch s) a save stamp holds: "size:mtime_ns" (this PC) or "size:ticks" (the game PC over ssh).
    None when the stamp holds no time (a host that hashes) or the time is not plausible (before 2024, or in the future)."""
    now = time.time() if now is None else now
    if not isinstance(stamp, str) or ":" not in stamp:
        return None
    tail = stamp.rsplit(":", 1)[1]
    if not tail.isdigit():
        return None
    v = int(tail)
    t = (v - TICKS_1970) / 1e7 if v < 10 ** 18 else v / 1e9
    return t if 1704067200 <= t <= now + 3600 else None


def harvests_of(data):
    """NumHarvests of save bytes, or None when they do not parse."""
    try:
        from .newday import read_day
        h = read_day(data).get("harvests")
    except Exception:  # noqa: BLE001 - a save the game is still writing: no point
        return None
    return h if isinstance(h, int) and not isinstance(h, bool) and h >= 0 else None


class HarvestLog:
    def __init__(self, home_dir):
        self.path = os.path.join(home_dir, FILE_NAME)
        self.lock = _lock_for(self.path)
        self.backfilled = False

    def points(self):
        """[[t, harvests], ...] by time (epoch s)."""
        out = []
        try:
            with open(self.path) as f:
                for line in f:
                    try:
                        t, h = json.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(t, (int, float)) and isinstance(h, int):
                        out.append([t, h])
        except OSError:
            return []
        out.sort()
        return out

    def note(self, t, harvests):
        """Keep (t, harvests) unless a point already says as much: the same count at an earlier or equal time."""
        if t is None or harvests is None:
            return False
        with self.lock:
            pts = self.points()
            if any(h == harvests and pt <= t for pt, h in pts) or any(pt == t for pt, _ in pts):
                return False
            pts.append([round(t, 3), harvests])
            pts.sort()
            pts = pts[-POINTS_KEPT:]
            # a fresh helper has no jobs folder until its first job (Codex, PR #303)
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w") as f:
                for p in pts:
                    f.write(json.dumps(p) + "\n")
            os.replace(tmp, self.path)
            return True

    def note_save(self, data, t):
        return self.note(t, harvests_of(data))

    def backfill(self, backup_dir):
        """Once: a point for every backup's meta1.yankai, timed by its folder name (YYYYMMDD-HHMMSS, local time)."""
        if self.backfilled:
            return 0
        self.backfilled = True
        n = 0
        try:
            names = sorted(os.listdir(backup_dir))
        except OSError:
            return 0
        for name in names:
            m = re.match(r"^(\d{8}-\d{6})", name)
            p = os.path.join(backup_dir, name, "meta1.yankai")
            if not m or not os.path.isfile(p):
                continue
            try:
                t = time.mktime(time.strptime(m.group(1), "%Y%m%d-%H%M%S"))
                with open(p, "rb") as f:
                    n += self.note_save(f.read(), t)
            except (OSError, ValueError, OverflowError):
                continue
        return n
