"""A fixed frame time for one scripted harvest: Unity's Time.captureDeltaTime in the running game (notes/fixed-dt.md).

The one write into the game that is approved (3 Dec 22:1x; for every helper, the .exe included, 4 Dec 05:4x): set just
before the launch click, written back to 0 after the harvest summary, and on every failure path (the harvest job's
finally, the agent's hold timer, and the agent's Cleanup on every way it exits). On for every harvest the helper aims
(not optional since 4 Dec: without it the harvest is not exact); only a request's fixed_frame False (the CLI, the
selftests) turns it off. Only through the
job agent (the player's own PC or ssh).

What is written (UnityPlayer.dll 6000.0.62f1, `UnityEngine.Time::set_captureDeltaTime(System.Single)`, RVA 0xb7e00,
a leaf): the TimeManager's capture RationalTime, count (int64 at +0x170) = trunc((double)value x 141120000) and the
rate 141120000 / 1 (two uint32 at +0x178), exactly what the setter stores; nothing else. Capture is on when count,
numerator and denominator are all non-zero (TimeManager::IsCapturing, 0x504190), so count 0 is off. When on, each
frame advances by count x timeScale at that rate, whatever the real frame took. The agent writes the count it is
given, with that rate: the 16 bytes set_captureDeltaTimeRational stores.

Which frame length (choose()): the helper picks it (4 Dec 17:1x; the website only shows it): the highest
whole rate at or below the game PC's monitor refresh rate (the refresh Unity saved in the registry, else the display's;
240 Hz on the game PC) whose 0.3 s launch gap stays exact for 8 hours of game session (exact_rate, safe_secs: 172 fps at
240 Hz), a stable value. The rate the game held through recent harvests (framerate.held) is information only: it
drifted 187-240 fps between harvests and moved every plan's numbers with it. A PC that draws fewer frames than the rate
plays the harvest a little slower, just as exact. Refresh rate unknown: from the rate the game holds now (memory trace,
snapped), else the helper's last measured one. A request's fps (the CLI) still decides, with a note when it is a knife
edge (knife_edge). `--fixed-dt SECS` overrides it. The choice goes into
the plan (the search scores at that dt: layout.py --frame-dt) and the job (the forecast's frame_dt).

The agent finds the setter by the signature below in the live module (exactly one match, rip displacements as
wildcards), the TimeManager global from the setter's own `mov rcx, [rip+X]`, checks the rate constant the setter
multiplies by, that the getter reads the same global, and that timeScale is 1. A game update that moves or changes
any of that is refused, never written.

Fast harvest (the website's "Fast harvest" setting, config "fast_harvest", OFF by default; a request's "fast"): the frame
time is FAST_HZ's, 1/25 s of game time a frame whatever the PC renders, so the harvest runs 7.5-9.6x faster than real
time on a PC that renders 190-240 fps, and stays exact: the game splits each frame into two physics passes of exactly
0.02 s with no time debt left over, and the 0.3 s launch gap falls 0.02 s clear of frames 7 and 8 (notes/fixed-dt.md
"Fast harvest", engine-rs harvest::FAST_FRAME_HZ). The search, Buy next and the website score at that same frame time.

    python3 -m helper fixed-dt [--restore]     read (or put back) the value in the running game, nothing else
"""
import math
import os
import struct

RATE = 141120000  # the setter's tick rate (immediate 0x08695200 and the .rdata constant 141120000.0)

# set_captureDeltaTime (0x80 bytes, to its ret); "??" = a rip-relative displacement
SET_SIG = ("0f57c9c744241000526908f30f5ac8c7442414010000000f57c0660f2fc80f28d1f20f5915????????7621f20f1005????????"
           "660f2fc27607f2480f2cc2eb2548b8ffffffffffffff7feb19660f2f15????????f2480f2cc2770a48b80000000000000080"
           "488b0d????????48898170010000488b44241048898178010000c3")
# get_captureDeltaTime: reads the same global, count at +0x170, rate at +0x178 / +0x17c
GET_SIG = ("488b0d????????0f57c983b97801000000741d8b817c0100000f57c0f2480f2ac88b8178010000f2480f2ac0f20f5ec80f57c0"
           "f2480f2a8170010000f20f59c1660f5ac0c3")

LAYOUT = {
    "module": "UnityPlayer.dll",
    "set_sig": SET_SIG, "get_sig": GET_SIG,
    "set_const_disp": 37, "set_const_end": 41,   # mulsd xmm2, [rip+X]: X -> 141120000.0
    "set_glob_disp": 104, "set_glob_end": 108,   # mov rcx, [rip+X]: X -> the TimeManager pointer
    "get_glob_disp": 3, "get_glob_end": 7,
    "rate": RATE,
    "count_off": 0x170,   # count; the rate follows at +8 (numerator, denominator)
    "scale_off": 0x1ac,   # timeScale (float), used by the frame update with the capture count
}

MAX_DT = 0.1
MAX_SLOWER = 4.0         # a default-on rate above this many times the PC's own is not used; the summary wait grows up to it
MIN_SITE_FPS, MAX_SITE_FPS = 20, 1000   # what the website's "Game frame rate (fps)" field takes
DEFAULT = "default"      # a harvest's fixed_dt when nothing asked for one: on, and a harvest without it when it cannot be
# refresh rates a monitor holds (Hz): a measured frame rate snaps to one of these
REFRESH_RATES = (30, 48, 50, 60, 72, 75, 85, 90, 100, 120, 144, 160, 165, 170, 175, 180, 200, 240, 280, 300, 360, 390,
                 480, 500, 540)
SNAP_TOL = 0.03          # a measured rate within 3 % of a refresh rate sits on it
FAST_HZ = 25             # the fast harvest's frames a game second (engine-rs harvest::FAST_FRAME_HZ): count 5644800
HELD_MIN_FPS = 60        # a held rate below this is not used (a harvest that dropped frames, the window behind others)
MEASURE_SECS = 1.2       # the measurement's length (~290 frames at 240 Hz)


class FixedDtError(Exception):
    pass


def f32(x):
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def count_for(secs):
    """The count for a frame time in seconds: round(secs x 141120000)."""
    return int(round(float(secs) * RATE))


def count_for_rate(hz):
    """The count for one frame of a refresh rate: round(141120000 / hz) (exact for 60, 75, 120, 144, 240 ...;
    165 Hz: 855273, 1 / 165 s within 2 ns)."""
    return int(round(RATE / float(hz)))


def dt_of_count(count):
    """The frame time the game runs at for a count, as Time.captureDeltaTime reads it back: (float)(count x (1 /
    rate)), the getter's arithmetic. The engine steps exactly this."""
    return f32(count * (1.0 / RATE))


def effective_dt(secs):
    return dt_of_count(count_for(secs))


def snap_rate(fps):
    """(refresh rate in Hz, why) for a measured frame rate: the refresh rate it sits on (within SNAP_TOL), else the
    highest one it reliably reaches (at or below it, within SNAP_TOL). None when below 30 fps or unknown."""
    if not fps or not fps > 0:
        return None, "no frame rate"
    near = min(REFRESH_RATES, key=lambda r: abs(fps / r - 1.0))
    if abs(fps / near - 1.0) <= SNAP_TOL:
        return near, f"{fps:g} fps sits on {near} Hz"
    below = [r for r in REFRESH_RATES if r <= fps * (1.0 + SNAP_TOL)]
    if not below:
        return None, f"{fps:g} fps is below every refresh rate"
    return below[-1], f"{fps:g} fps holds {below[-1]} Hz (the highest refresh rate it reaches)"


def measure(host, secs=MEASURE_SECS):
    """The frame rate the running game holds now: its own frame times over secs (the read-only memory trace,
    helper/memtrace.py) -> framerate.from_frames ({fps = 1 / median, jitter, double, triple, frames}). None when
    too few frames were read. Never with the capture on (its frames would all be the fixed dt)."""
    import time
    from . import framerate, memtrace
    cur = get(host)  # a value left set (an agent killed before its cleanup) would make every frame that dt
    if cur.get("count") != 0:
        raise FixedDtError(f"captureDeltaTime is set in the game (count {cur.get('count')}): not measured "
                           "(python3 -m helper fixed-dt --restore)")
    memtrace.start(host, max_secs=max(10, int(secs) + 5))
    try:
        time.sleep(secs)
    finally:
        _, text = memtrace.stop(host)
    return framerate.from_frames(memtrace.frame_dts(memtrace.parse(text)))


def choice(count, source, why, **kw):
    return dict(kw, count=count, dt=dt_of_count(count), hz=round(RATE / count, 3), source=source, why=why)


def from_rate(fps, source, **kw):
    """One frame of the highest exact rate (exact_rate) at or below the refresh rate a measured rate snaps to."""
    snapped, why = snap_rate(fps)
    hz = exact_rate(snapped) if snapped else None
    if hz is None:
        return None
    return choice(count_for_rate(hz), source, f"{why}; {hz} fps picked for an exact harvest", measured_fps=fps, **kw)


def fast_choice():
    """The fast harvest's frame time (FAST_HZ): a choice like the others, source "fast"."""
    return choice(count_for_rate(FAST_HZ), "fast",
                  f"fast harvest (the website's setting): 1/{FAST_HZ:g} s of game time a frame, two exact 0.02 s physics "
                  "passes; the harvest runs faster than real time by the frames the PC renders a second over 25")


def check_fast(v):
    """The fast harvest switch as a bool (None: not given)."""
    if v is None or isinstance(v, bool):
        return v
    raise FixedDtError(f"fast must be true or false, not {v!r}")


def check_fps(fps):
    """The website's frame rate as a float, or None when it sent none."""
    if fps is None:
        return None
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not MIN_SITE_FPS <= fps <= MAX_SITE_FPS:
        raise FixedDtError(f"fps must be a number from {MIN_SITE_FPS} to {MAX_SITE_FPS}, not {fps!r}")
    return float(fps)


def own_rate(stored=None, settings=None):
    """The refresh rate the helper itself knows for this PC (its stored measurement, else the settings), snapped, or
    None: what the website's rate is compared with."""
    from . import framerate
    fps = framerate.resolve(stored, settings).get("fps")
    return snap_rate(fps)[0] if fps else None


def mismatch(hz, own):
    """A sentence when the rate used differs from the one the helper knows for this PC by more than SNAP_TOL."""
    if not hz or not own or abs(hz / own - 1.0) <= SNAP_TOL:
        return None
    return f"the frame rate used ({hz:g} fps) is not this PC's own as the helper knows it ({own:g} fps)"


def choose(host=None, override=None, plan_dt=None, measure_now=True, stored=None, settings=None, site_fps=None,
           saved_fps=None, held=None, fast=False):
    """The fixed frame time for a harvest: {count, dt, hz, source, why, ...}, or None when nothing tells it.
    override (--fixed-dt SECS) > fast (the website's Fast harvest setting: FAST_HZ) > site_fps (the website's, with this request) > plan_dt (the plan was scored at it) >
    saved_fps (the website's, kept in the config) > the monitor's refresh rate (registry settings / the display: the
    default) > a measurement now (game running) > the helper's stored measurement (framerate.load, 30 days). held
    (framerate.held, the rate the game held through the last harvests) is information only, never the choice."""
    if override not in (None, "auto", DEFAULT):
        v = check_value(override)
        return choice(count_for(v), "override", f"--fixed-dt {v!r}")
    if fast:
        return fast_choice()
    if site_fps is not None:
        v = check_fps(site_fps)
        return choice(count_for_rate(v), "site", f"the website simulates at {v:g} fps")
    if plan_dt:
        try:
            v = check_value(plan_dt)
        except FixedDtError as e:
            raise FixedDtError(f"the plan's frame_dt: {e}")
        if v == "auto":
            raise FixedDtError(f"the plan's frame_dt is not a number of seconds: {plan_dt!r}")
        return choice(count_for(v), "plan", f"the plan was scored at {v!r} s")
    if saved_fps is not None:
        v = check_fps(saved_fps)
        return choice(count_for_rate(v), "site", f"the website's frame rate, {v:g} fps")
    # the default (4 Dec 16:5x): the monitor's refresh rate, a stable value the player recognises; the rate the
    # game held through recent harvests (held) drifted 187-240 between harvests and moved every plan's numbers with it
    from . import framerate
    if settings is None and host is not None:
        settings = framerate.read_settings(host)
    c = from_refresh(settings)
    if c:
        return c
    notes = []   # the refresh rate unknown: the rate the PC holds, measured now (game running), else the stored one
    if measure_now and host is not None:
        try:
            m = measure(host)
        except Exception as e:
            m = None
            notes.append(f"not measured: {type(e).__name__}: {e}")
        if m:
            c = from_rate(m["fps"], "measured", frames=m["frames"], double=m.get("double"))
            if c:
                return c
            # under 30 fps a fixed frame of any refresh rate runs the harvest slower than real time, past the summary
            # timeout and the agent's hold timer: refused, not replaced by a stored rate this PC does not hold now
            raise FixedDtError(f"this PC holds {m['fps']} fps now, under {REFRESH_RATES[0]}: no fixed frame time")
        elif not notes:
            notes.append("too few frames measured")
    import time
    st = stored if stored is not None else framerate.load()
    if st and st.get("fps") and time.time() - st.get("measured_at", 0) <= framerate.MAX_AGE_SECS:
        c = from_rate(st["fps"], "stored", what=st.get("what"), notes=notes)
        if c:
            return c
    return None


def refresh_of(settings):
    """The game PC's monitor refresh rate (Hz, snapped to the refresh rate it sits on: 239.96 -> 240) from its settings
    (framerate.read_settings: the refresh Unity saved, else the display's), or None."""
    from . import framerate
    _, _, refresh = framerate.fps_from_settings(settings)
    if not refresh:
        return None
    hz, _ = snap_rate(refresh)
    return hz if hz and abs(refresh / hz - 1.0) <= SNAP_TOL else round(float(refresh), 3)


# ---- the launch gap at a fixed frame time (notes/fixed-dt.md "Which rates are exact") ----
# A worker launches when TimeMgr._physicsTime - lastShoot >= 0.3f (<_LaunchWorkers>d__52). _physicsTime is an f32 sum of
# every physics pass since the game started, so once it is large each pass adds the pass time rounded to its grid (one
# ulp of the sum). At 1/240 s, 72 frames make 0.30000001 s: the game takes 72 or 73 frames by that rounding (73 in his
# traces of 4 Dec 13:57 and 15:10), where a model counting from 0 takes 72. A rate whose gap is the same number of frames
# on every grid up to SAFE_SECS of session is exact for that long whatever the sum's value.
LAUNCH_GAP_F32 = f32(0.3)
SAFE_SECS = 8 * 3600     # a rate is "exact" when its launch gap holds for this much game session (the director, 4 Dec)
PHYS_STEP = f32(1.0 / 60.0)   # TimeMgr._defaultFixedDeltaTime: a frame this long or longer is split into passes


def passes(dt):
    """(n, pass time) of one frame of dt (TimeMgr.MyUpdate): one pass under 1/60 s, else n = min(3, floor(dt / step))
    passes of dt / n (f32)."""
    if dt < PHYS_STEP:
        return 1, dt
    n = min(3, int(math.floor(f32(f32(dt) / PHYS_STEP))))
    return n, f32(f32(dt) / f32(n))


def _engine_gap(dt):
    """Frames between launches counted from 0 in f64 (the engine's LAUNCH_GAP rule): the least k with k x dt >= 0.3."""
    t, k = 0.0, 0
    while True:
        k += 1
        t += dt
        if t >= 0.3:
            return k


def _gaps_on_grid(dt, e):
    """The launch gaps (frames) when _physicsTime lies in [2^e, 2^(e+1)): each pass adds its time rounded to the grid
    2^(e-23) (both roundings on a tie)."""
    n, p = passes(dt)
    u = 2.0 ** (e - 23)
    q = p / u
    incs = {round(q) * u} if abs(q - math.floor(q) - 0.5) > 1e-12 else {math.floor(q) * u, math.ceil(q) * u}
    return {math.ceil(LAUNCH_GAP_F32 / (n * i) - 1e-12) if i > 0 else None for i in incs}


_safe_cache = {}


def safe_secs(hz):
    """How long a game session (its _physicsTime, game seconds) stays exact at one frame of hz: the start of the first
    grid on which the launch gap is not the engine's count. inf when none up to 2^24 s."""
    hz = float(hz)
    if hz not in _safe_cache:
        dt = dt_of_count(count_for_rate(hz))
        eg = _engine_gap(dt)
        out = math.inf
        for e in range(-6, 24):
            if _gaps_on_grid(dt, e) != {eg}:
                out = 0.0 if e == -6 else 2.0 ** e
                break
        _safe_cache[hz] = out
    return _safe_cache[hz]


def exact(hz):
    return safe_secs(hz) >= SAFE_SECS


def exact_rate(limit):
    """The highest whole rate at or below limit (Hz) that is exact (safe_secs >= SAFE_SECS): 172 for a 240 Hz monitor, 129
    for 144. None below MIN_SITE_FPS. Rates under 60 come only when none from 60 up to limit is exact (a 60 Hz monitor: 58)."""
    if not limit:
        return None
    for hz in range(int(math.floor(float(limit) + 1e-9)), MIN_SITE_FPS - 1, -1):
        if exact(hz):
            return hz
    return None


def knife_edge(hz):
    """A sentence when a frame rate is not exact for SAFE_SECS of session (its launch gap sits on a frame), else None."""
    s = safe_secs(hz)
    if s >= SAFE_SECS:
        return None
    alt = exact_rate(hz) or FAST_HZ
    if s < 1:
        return (f"{hz:g} fps is not exact: a worker's 0.3 s launch gap sits on a frame boundary; {alt} fps is exact for 8 "
                "hours of game session or more")
    return (f"{hz:g} fps is exact only for the first {_dur(s)} of a game session (a worker's 0.3 s launch gap sits near "
            f"a frame boundary); {alt} fps is exact for 8 hours or more")


def _dur(s):
    if s < 120:
        return f"{s:.0f} s"
    if s < 7200:
        return f"{s / 60:.0f} minutes"
    return f"{s / 3600:.1f} hours"


def from_refresh(settings):
    """The default frame time: the highest exact rate at or below the monitor's refresh rate (exact_rate; 240 Hz -> 172 fps),
    source "refresh"; None when the refresh rate is not known."""
    ref = refresh_of(settings)
    hz = exact_rate(ref) if ref and ref >= MIN_SITE_FPS else None
    if not hz:
        return None
    return choice(count_for_rate(hz), "refresh", f"picked for an exact harvest (your monitor: {ref:g} Hz)",
                  refresh_hz=ref, safe_secs=safe_secs(hz))


def engine_frames(dt):
    """The engine's frame options (`bxp forecast` / `bxp trace` / `bxp anneal` requests) for a harvest at this fixed
    frame time (a choice's dt): frame_dt, every frame exactly that (engine-rs FieldOpts.frame_dt), no jitter, no
    missed vsyncs."""
    return {"frame_dt": dt, "fps": 1.0 / dt, "frame_jitter": 0.0, "frame_double": 0.0, "frame_triple": 0.0}


def check_value(secs):
    """secs as a float, or "auto" (the PC's own rate, choose())."""
    if secs == "auto":
        return secs
    try:
        v = float(secs)
    except (TypeError, ValueError):
        raise FixedDtError(f"--fixed-dt must be auto or a number of seconds, not {secs!r}")
    if not (0 < v <= MAX_DT) or count_for(v) <= 0:
        raise FixedDtError(f"--fixed-dt must be in (0, {MAX_DT}] seconds, not {secs!r}")
    return v


def allowed(host):
    """None when this host may set it, else why not: only the job agent, on the player's own PC (player) or over ssh."""
    if not getattr(host, "agent", False):
        return "needs the job agent (not --no-agent)"
    if getattr(host, "mode", None) == "fake":   # the selftests' pretend game PC
        return None
    if getattr(host, "player", False) or (getattr(host, "mode", None) == "remote" and getattr(host, "ssh_host", None)):
        return None
    return "only through the helper's own agent, on the game PC or over ssh"


def _call(host, action, **kw):
    why = allowed(host)
    if why:
        raise FixedDtError(f"fixed frame time refused: {why}")
    h, _ = host.call("capture_dt", action=action, timeout=60, **dict(LAYOUT, **kw))
    return h


def state(h, prefix=""):
    return {"count": h.get(prefix + "count"), "num": h.get(prefix + "num"), "den": h.get(prefix + "den"),
            "value": h.get(prefix + "value")}


def get(host):
    return _call(host, "get")


def engage(host, count, hold_secs):
    """Set it to count ticks of 1 / 141120000 s (the game's value must read 0 first; the agent refuses otherwise) and
    return the agent's answer, whose "log" lists each write and read-back."""
    count = int(count)
    if not 0 < count <= RATE * MAX_DT:
        raise FixedDtError(f"count {count} is not a frame time in (0, {MAX_DT}] s")
    return _call(host, "set", count=count, hold_secs=int(hold_secs))


def restore(host, force=False):
    """Write the kept bytes back (count 0 first). Returns the answer: restored, after_count (must be 0), log.
    force: also when this agent set nothing (an earlier agent was killed before it could): count 0, only when the rate
    reads the setter's own 141120000 / 1."""
    h = _call(host, "restore", force=bool(force))
    if h.get("restored") and h.get("after_count") != 0:
        raise FixedDtError(f"read back count {h.get('after_count')} after the restore")
    return h


def dt_histogram(dts, top=8):
    """[(dt, frames)] most common first: with a fixed frame time every frame's dt is one value."""
    c = {}
    for d in dts:
        c[d] = c.get(d, 0) + 1
    return sorted(c.items(), key=lambda kv: -kv[1])[:top]


def manual(h, hz="auto", secs=300, say=print):
    """A launch by hand at a fixed frame time (fixed-dt --set): the frame length chosen (hz "auto": measured now and
    snapped; a number: that rate), captureDeltaTime set, the read-only memory trace started; then wait until the
    harvest is over (the game writes its save after the summary) + 5 s, or `secs` in all; the trace stopped, the value written back to 0 and read back. Restored on any error or Ctrl-C too (and the
    agent restores on its exit and its hold timer). Returns the report dict."""
    import time
    from . import memtrace
    why = allowed(h)
    if why:
        raise FixedDtError(why)
    if hz in (None, "auto"):
        c = choose(h, "auto", None, measure_now=True)
        if c is None:
            raise FixedDtError("no frame rate measured or known: give --hz")
    else:
        c = choice(count_for_rate(float(hz)), "given", f"--hz {hz}")
    say(f"frame length: {c['dt']!r} s ({c['hz']} Hz, count {c['count']}; {c['source']}: {c['why']})")
    save_dir = h.find_save_dir()
    snap = (lambda: h.snapshot(save_dir, [])["save"]) if save_dir else (lambda: None)
    before = snap()
    rep = {"choice": c}
    set_on = trace_on = False
    try:
        r = engage(h, c["count"], hold_secs=secs + 120)
        set_on = True
        rep["set"] = {k: r.get(k) for k in ("before_count", "after_count", "after_num", "after_den", "set_count", "log")}
        memtrace.start(h, max_secs=secs + 30)
        trace_on = True
        say(f"ARMED {time.strftime('%H:%M:%S')}: captureDeltaTime count {c['count']} ({c['dt']!r} s); launch by hand now")
        t0 = time.monotonic()
        changed_at = None
        while True:
            time.sleep(2)
            el = time.monotonic() - t0
            g = get(h)  # also keeps the agent's connection alive
            if g.get("count") != c["count"]:
                rep["note"] = f"the count changed under us: {g.get('count')}"
                break
            now_snap = snap()
            if changed_at is None and now_snap != before:
                changed_at = el
                say(f"{time.strftime('%H:%M:%S')}: the game wrote its save (harvest over); stopping in 5 s")
            if changed_at is not None and el - changed_at >= 5:
                rep["ended"] = "save written"
                break
            if el >= secs:
                rep["ended"] = f"{secs} s"
                break
        rep["secs"] = round(time.monotonic() - t0, 1)
    finally:
        text = None
        if trace_on:
            try:
                _, text = memtrace.stop(h)
            except Exception as e:  # the restore below still runs
                rep["trace_error"] = f"{type(e).__name__}: {e}"
        if set_on:
            rr = restore(h)
            rep["restore"] = {k: rr.get(k) for k in ("restored", "after_count", "log")}
        g = get(h)
        rep["read_back"] = {k: g.get(k) for k in ("count", "num", "den", "value")}
        say(f"restored: read back count {g.get('count')}")
    if text:
        p = memtrace.parse(text)
        dts = memtrace.frame_dts(p)
        rep["frames"] = len(dts)
        rep["dt_histogram"] = dt_histogram(dts, top=12)
        rep["all_identical"] = len(set(dts)) == 1
        rep["trace_text"] = text
    return rep


def main(ssh_host, work, do_restore=False, do_set=False, hz="auto", secs=300, out=None):
    """fixed-dt: read the running game's captureDeltaTime; with --restore write count 0 back when it is not 0 (a value
    an earlier agent set and could not put back)."""
    import json
    from .agent import AgentHost
    h = AgentHost(ssh_host, work, monitor=(0, 0, 2560, 1509))
    try:
        if not h.game_running():
            print("the game is not running")
            return 1
        if do_set:
            rep = manual(h, hz, secs)
            text = rep.pop("trace_text", None)
            if out:
                os.makedirs(out, exist_ok=True)
                with open(os.path.join(out, "report.json"), "w") as f:
                    json.dump(rep, f, indent=1, default=str)
                if text:
                    with open(os.path.join(out, "memtrace.txt"), "w") as f:
                        f.write(text)
            print(json.dumps({k: rep.get(k) for k in ("ended", "secs", "frames", "all_identical", "dt_histogram",
                                                       "restore", "read_back")}, default=str))
            return 0 if rep["read_back"].get("count") == 0 else 3
        r = get(h)
        print(json.dumps({k: r.get(k) for k in ("count", "num", "den", "value", "time_scale", "set_rva", "get_rva",
                                                "global_rva", "set_matches", "get_matches")}))
        if do_restore:
            print(json.dumps(restore(h, force=True)))
            r = get(h)
        return 0 if r.get("count") == 0 else 3
    finally:
        h.close()
