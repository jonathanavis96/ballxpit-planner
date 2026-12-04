"""Whole-machine CPU use for GET /api/cpu, standard library only (no psutil is bundled).

Windows: kernel32.GetSystemTimes (idle, kernel, user; kernel includes idle). Linux: the first line of /proc/stat.
Each call returns the percent since the previous call; the first call samples twice, 0.25 s apart."""
import os
import sys
import threading
import time


def parse_proc_stat(text):
    """/proc/stat's `cpu` line -> (busy, total) in jiffies (idle and iowait count as idle; guest is already in user)."""
    for line in text.splitlines():
        if line.startswith("cpu "):
            v = [int(x) for x in line.split()[1:9]]
            v += [0] * (8 - len(v))
            user, nice, system, idle, iowait, irq, softirq, steal = v
            idle_all = idle + iowait
            total = user + nice + system + idle_all + irq + softirq + steal
            return total - idle_all, total
    raise ValueError("no cpu line")


def windows_busy_total(idle, kernel, user):
    """GetSystemTimes numbers -> (busy, total): kernel already contains the idle time."""
    return (kernel - idle) + user, kernel + user


def percent(prev, cur):
    """(busy, total) twice -> percent busy between them, 0..100; None when no time passed."""
    dt = cur[1] - prev[1]
    if dt <= 0:
        return None
    return max(0.0, min(100.0, 100.0 * (cur[0] - prev[0]) / dt))


def read_counters():
    """(busy, total) now, or None where this platform has no source."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None

        def n(f):
            return (f.dwHighDateTime << 32) | f.dwLowDateTime

        return windows_busy_total(n(idle), n(kernel), n(user))
    try:
        with open("/proc/stat") as f:
            return parse_proc_stat(f.read())
    except (OSError, ValueError):
        return None


class CpuMeter:
    def __init__(self, read=read_counters, clock=time.time, sleep=time.sleep):
        self.read, self.clock, self.sleep = read, clock, sleep
        self.prev = None
        self.last = None   # the last percent, for a call that comes before any time has passed
        self.lock = threading.Lock()

    def sample(self):
        """{"percent", "cores", "at"}; percent is None when the platform gives no numbers."""
        with self.lock:
            if self.prev is None:
                self.prev = self.read()
                if self.prev is not None:
                    self.sleep(0.25)
            cur = self.read()
            p = percent(self.prev, cur) if self.prev is not None and cur is not None else None
            if cur is not None and p is not None:
                self.prev, self.last = cur, p
            if p is None:
                p = self.last
            return {"percent": None if p is None else round(p, 1), "cores": os.cpu_count() or 1, "at": self.clock()}
