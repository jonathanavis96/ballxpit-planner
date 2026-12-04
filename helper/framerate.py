"""The player's frame rate, for the harvest simulator (notes/frame-rate.md).

The game steps a harvest once per rendered frame (TimeMgr.MyUpdate: one RunFixedUpdate of the frame's own length
above 60 fps), so wheat pickup and timing depend on the player's frame rate. What sets the rate
(PlayerPrefsMgr.OnBeforeSceneLoadRuntimeMethod): QualitySettings.vSyncCount = PlayerPrefs "vSync" (default 1) and
Application.targetFrameRate = min(monitor refresh, 120), 60 when the refresh rate is unknown. With VSync on Unity
ignores the target: the game runs at the monitor's refresh rate.

During a harvest (the fixed frame time on) the game renders fewer frames a second than in the town (13:56 4 Dec:
~181 fps against 240, with other programs open): held_of reads that rate from each traced flight and held() gives the
fixed frame time its rate, so the harvest's game time runs as fast as real time (fixeddt.choose, source "held").

Best to worst:
  memory    the running game's own frame times (TimeMgr._gameDeltaTime, the read-only memory trace of a harvest or a
            mem-probe), kept in frame-rate.json next to the helper's config
  settings  the game's PlayerPrefs in the registry (read value by value: Get-ItemProperty fails on the key) (HKCU\\Software\\Kenny Sun\\BALL x PIT: vSync, the native refresh
            rate Unity saved) and the monitor's current refresh rate
  unknown   fps None: ask the player (COMMON), or the engine's default (DEFAULT_FPS) when nobody can

`double` / `triple` are the shares of frames that last 2x / 3x the frame time (a missed vsync: 8.2 % / 0.1 % at 240 Hz
with VSync on, the game PC, 3 Dec); `jitter` describes the other frames only. All three go to the engine as
frameDouble / frameTriple / frameJitter.

`jitter` is in the engine's unit: the half-width of a uniform spread of the frame time (dt = dt0 (1 + j u), u in
[-1, 1]), so a measured standard deviation s over the mean is reported as s * sqrt(3).
"""
import json
import math
import os
import statistics
import time

from .config import HOME_DIR

STORE = os.path.join(HOME_DIR, "frame-rate.json")
COMMON = (60, 75, 120, 144, 165, 240)   # refresh rates to offer the player when nothing is known
MAX_AGE_SECS = 30 * 86400               # a measurement older than this gives way to the settings
DEFAULT_JITTER = 0.002                  # engine-rs DEFAULT_FRAME_JITTER (the 3 Dec probe: sd 0.125 % at 240 fps, x sqrt 3)
DEFAULT_DOUBLE = 0.082                  # VSync on: share of 2x frames (the game PC 240 Hz, two memory traces, 3 Dec)
DEFAULT_TRIPLE = 0.001                  # and of 3x frames
TARGET_CAP = 120                        # VSync off: targetFrameRate = min(refresh, 120)
NO_REFRESH_FPS = 60                     # the game's target when Unity reports no refresh rate

PS_SETTINGS = r"""
$r = [ordered]@{ vsync = $null; native_num = $null; native_den = $null; monitor_hz = @() }
$k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Kenny Sun\BALL x PIT')
if ($k) {
  foreach ($n in $k.GetValueNames()) {
    if ($n -like 'vSync_h*') { $f = 'vsync' }
    elseif ($n -like 'Screenmanager Native RefreshRate Numerator_h*') { $f = 'native_num' }
    elseif ($n -like 'Screenmanager Native RefreshRate Denominator_h*') { $f = 'native_den' }
    else { continue }
    try { $r[$f] = [int]$k.GetValue($n) } catch { }
  }
  $k.Close()
}
try { $r.monitor_hz = @(Get-CimInstance Win32_VideoController | ForEach-Object { $_.CurrentRefreshRate } |
                        Where-Object { $_ -gt 0 }) } catch { }
$r | ConvertTo-Json -Compress
"""


def from_frames(dts):
    """{fps, jitter, double, triple, frames, long_frames} from frame times in seconds (a memory trace's gameDt column).
    The rate is 1 / median; double / triple the shares of frames of about 2x / 3x the median (1.5..2.5x, above 2.5x);
    the jitter the standard deviation of the other frames (the middle 98 % of those under 1.5x) over their mean, times
    sqrt(3) (the engine's uniform half-width); long frames (>= 1/60 s, where
    the game splits a frame into fixed passes) are counted. None for fewer than 30 usable frames."""
    d = sorted(x for x in dts if isinstance(x, (int, float)) and 0 < x < 0.5)
    if len(d) < 30:
        return None
    med = statistics.median(d)
    core = [x for x in d if x < 1.5 * med]
    k = len(core) // 100
    mid = core[k:len(core) - k] if k else core
    mean = statistics.fmean(mid)
    return {"fps": round(1.0 / med, 2), "jitter": round(statistics.pstdev(mid) / mean * math.sqrt(3), 5),
            "double": round(sum(1 for x in d if 1.5 * med <= x < 2.5 * med) / len(d), 4),
            "triple": round(sum(1 for x in d if x >= 2.5 * med) / len(d), 4),
            "frames": len(d), "long_frames": sum(1 for x in d if x >= 1 / 60)}


def record(dts, what, path=STORE, now=None):
    """Keep a measurement from frame times; returns it (None when there were too few frames)."""
    m = from_frames(dts)
    if m is None:
        return None
    m.update(measured_at=int(now if now is not None else time.time()), what=what)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(m, f)
    os.replace(tmp, path)
    return m


HELD_STORE = os.path.join(HOME_DIR, "held-rate.json")   # the rate the game held through each traced harvest's flight
HELD_KEEP = 5                    # flights kept
HELD_USE = 3                     # the choice: the median of the last this many
HELD_MAX_AGE_SECS = 7 * 86400    # older flights give way to the other sources
HELD_MIN_SECS = 5.0              # a flight shorter than this (real seconds) is not a measurement


def held_of(p, dt):
    """The frame rate the game held through a harvest's flight with the fixed frame time dt on, from a parsed memory
    trace (memtrace.parse): the game time the flight advanced (every frame exactly dt) over the real time it took, in
    frames per second. {fps, game_s, real_s, ratio (game s per real s), frames, dt}, or None without a flight of
    HELD_MIN_SECS. The flight: the frames in kBounceWorkers (BaseMgr.CurState 5)."""
    fl = [f for f in p.get("frames") or [] if f.get("state") == 5 and f.get("ms") is not None and f.get("t") is not None]
    if len(fl) < 2 or not dt or dt <= 0:
        return None
    real = (fl[-1]["ms"] - fl[0]["ms"]) / 1000.0
    game = fl[-1]["t"] - fl[0]["t"]
    if real < HELD_MIN_SECS or game <= 0:
        return None
    return {"fps": round(game / dt / real, 2), "game_s": round(game, 2), "real_s": round(real, 2),
            "ratio": round(game / real, 4), "frames": int(round(game / dt)), "dt": dt}


def record_held(m, what, path=None, now=None):
    """Keep a flight's held rate (held_of) with the last HELD_KEEP; returns the list."""
    path = path or HELD_STORE
    rows = load_held(path)
    rows.append(dict(m, measured_at=int(now if now is not None else time.time()), what=what))
    rows = rows[-HELD_KEEP:]
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rows, f)
    os.replace(tmp, path)
    return rows


def load_held(path=None):
    try:
        with open(path or HELD_STORE) as f:
            rows = json.load(f)
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("fps"), (int, float))]
    except (OSError, ValueError, TypeError):
        return []


def held(path=None, now=None):
    """The frame rate the game holds through a harvest here: the median of the last HELD_USE flights of HELD_MAX_AGE_SECS
    ({fps, n, flights}), or None."""
    now = now if now is not None else time.time()
    rows = [r for r in load_held(path) if now - r.get("measured_at", 0) <= HELD_MAX_AGE_SECS][-HELD_USE:]
    if not rows:
        return None
    return {"fps": round(statistics.median(r["fps"] for r in rows), 2), "n": len(rows), "flights": rows}


def load(path=STORE):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def read_settings(host):
    """The game's frame settings from the game PC's registry (read-only). None when they cannot be read."""
    try:
        out = host.run_ps(PS_SETTINGS, timeout=30)
        s = json.loads(out.strip().splitlines()[-1])
    except Exception:
        return None
    if not isinstance(s, dict):
        return None
    hz = s.get("monitor_hz")
    if isinstance(hz, dict):                 # Windows PowerShell 5.1 wraps arrays: {"value": [...], "Count": n}
        hz = hz.get("value")
    if not isinstance(hz, list):
        hz = [hz] if isinstance(hz, (int, float)) else []
    s["monitor_hz"] = [h for h in hz if isinstance(h, (int, float))]
    for k in ("vsync", "native_num", "native_den"):
        if not isinstance(s.get(k), (int, float)) or isinstance(s.get(k), bool):
            s[k] = None
    return s


def fps_from_settings(s):
    """(fps, vsync, refresh) as the game's code sets it, or (None, vsync, None) when the refresh rate is unknown."""
    if not s:
        return None, None, None
    vsync = s.get("vsync")
    vsync = 1 if vsync is None else int(vsync)          # the game's default: on
    refresh = None
    num, den = s.get("native_num"), s.get("native_den") or 1
    if num:
        refresh = num / den
    else:
        hz = [h for h in (s.get("monitor_hz") or []) if h]
        if hz:
            refresh = float(max(hz))
    if vsync > 0:
        return (refresh / vsync if refresh else None), True, refresh
    return (min(refresh, TARGET_CAP) if refresh else NO_REFRESH_FPS), False, refresh


def resolve(measured=None, settings=None, now=None):
    """The frame rate for the helper's status and the layout search: {fps, jitter, source, ...}. fps None means
    unknown: ask the player for their refresh rate (common) or let the engine use its default."""
    now = now if now is not None else time.time()
    fps, vsync, refresh = fps_from_settings(settings)
    out = {"vsync": vsync, "refresh_hz": refresh, "common": list(COMMON)}
    if measured and now - measured.get("measured_at", 0) <= MAX_AGE_SECS:
        out.update(fps=measured["fps"], jitter=measured["jitter"], double=measured.get("double"),
                   triple=measured.get("triple"), source="memory",
                   measured_at=measured.get("measured_at"), what=measured.get("what"),
                   long_frames=measured.get("long_frames"), frames=measured.get("frames"))
        return out
    if fps:
        out.update(fps=round(fps, 2), jitter=DEFAULT_JITTER, double=DEFAULT_DOUBLE if vsync else 0.0,
                   triple=DEFAULT_TRIPLE if vsync else 0.0, source="settings")
        return out
    out.update(fps=None, jitter=None, double=None, triple=None, source="unknown")
    return out


def selftest():
    import tempfile
    ok = True

    def check(cond, msg):
        nonlocal ok
        ok &= bool(cond)
        print(("OK   " if cond else "FAIL ") + msg)

    check(fps_from_settings({"vsync": None, "native_num": 240, "native_den": 1}) == (240.0, True, 240.0),
          "no vSync key: on, the native refresh rate (for example 240)")
    check(fps_from_settings({"vsync": 0, "native_num": 240, "native_den": 1})[0] == 120,
          "VSync off: min(refresh, 120)")
    check(fps_from_settings({"vsync": 0, "monitor_hz": [60]})[0] == 60, "VSync off on a 60 Hz monitor: 60")
    check(fps_from_settings({"vsync": 0})[0] == 60, "VSync off, refresh unknown: the game's 60")
    check(fps_from_settings({"vsync": 1, "monitor_hz": [144, 60]})[0] == 144, "VSync on, no native key: the monitor")
    check(fps_from_settings({"vsync": 1})[0] is None, "VSync on, refresh unknown: unknown")
    check(resolve(None, None)["source"] == "unknown" and resolve(None, None)["fps"] is None, "nothing known: unknown")
    dts = [1 / 240] * 500 + [1 / 30]
    m = from_frames(dts)
    check(m and abs(m["fps"] - 240) < 0.01 and m["long_frames"] == 1, f"frames: {m}")
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "fr.json")
        rec = record(dts, "test", path=p, now=1000)
        r = resolve(load(p), {"vsync": 1, "native_num": 144}, now=1000 + 86400)
        check(rec and r["source"] == "memory" and r["fps"] == 240.0, "a fresh measurement beats the settings")
        r = resolve(load(p), {"vsync": 1, "native_num": 144}, now=1000 + MAX_AGE_SECS + 1)
        check(r["source"] == "settings" and r["fps"] == 144.0, "an old measurement gives way to the settings")
    check(from_frames([0.004] * 10) is None, "too few frames: no measurement")
    dd = [1 / 240] * 900 + [2 / 240] * 90 + [3 / 240] * 10
    m2 = from_frames(dd)
    check(m2["double"] == 0.09 and m2["triple"] == 0.01 and m2["jitter"] == 0 and abs(m2["fps"] - 240) < 0.01,
          f"doubled and tripled frames counted apart, not as jitter: {m2}")
    r = resolve(None, {"vsync": 1, "native_num": 240})
    check(r["double"] == DEFAULT_DOUBLE and r["triple"] == DEFAULT_TRIPLE, "VSync on from the settings: the measured shares")
    import random
    rng = random.Random(1)
    j = from_frames([1 / 240 * (1 + 0.01 * rng.uniform(-1, 1)) for _ in range(20000)])["jitter"]
    check(abs(j - 0.01) < 0.0005, f"jitter in the engine's unit: a uniform +-1 % spread measures {j:.4f}")

    class Host:
        def __init__(self, out):
            self.out = out

        def run_ps(self, script, timeout=None):
            if isinstance(self.out, Exception):
                raise self.out
            return self.out
    check(read_settings(Host('{"vsync":null,"native_num":240,"native_den":1,"monitor_hz":{"value":[240,60],"Count":2}}'))
          ["monitor_hz"] == [240, 60], "PowerShell 5.1's wrapped array")
    check(read_settings(Host('{"vsync":1,"monitor_hz":144}'))["monitor_hz"] == [144], "a single refresh rate")
    check(read_settings(Host('[1, 2]')) is None and read_settings(Host('"x"')) is None, "not an object: unreadable")
    check(read_settings(Host(OSError("unreachable"))) is None, "game PC unreachable: unreadable")
    check(resolve(None, read_settings(Host('{"vsync":"on","native_num":{"a":1}}')))["source"] == "unknown",
          "odd values: unknown, no exception")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(selftest())
