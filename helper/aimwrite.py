"""Launch at an exact angle, one no cursor pixel can give (notes/aim-write.md): the aim written into the game.

The second write into the game that is approved (4 Dec 05:5x; for every helper, the .exe included, 06:1x). On by
default for every harvest the helper aims (config "write_aim" or the request's write_aim turns it off): the job aims and
checks as always, and where it would click, the agent (op aim_write) writes InputMgr.LastControlType = 1 and
BasePlayer._lastAimDir, presses and releases the game's own Shoot key, and writes LastControlType back to 0. The agent
resolves and class-checks every object, only in the exact game build the layout was made from (GameAssembly.dll's own
timestamp and image size), and reads every write back. A build or an address it cannot confirm (Unconfirmed): nothing is
pressed, nothing stays written, and the mouse click launches instead."""
import math
import struct

from . import aimread

CLAMP = (20.0, 160.0)   # BallMgr.ClampAimDir


DEFAULT = "default"     # a harvest's aim_write when nothing asked for it: on, the click when it cannot be confirmed


class AimWriteError(Exception):
    pass


class Unconfirmed(AimWriteError):
    """The game's build or an address cannot be confirmed, before any key: the mouse click launches instead. asked: the
    agent was asked (it may have written and put back); False: refused here, nothing asked."""

    def __init__(self, msg, asked=True):
        super().__init__(msg)
        self.asked = asked


def f32(x):
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


def aim_for(deg):
    """The float32 direction of an angle, normalized as Vector2.normalized does (the magnitude a float)."""
    deg = float(deg)
    if not CLAMP[0] < deg < CLAMP[1]:
        raise AimWriteError(f"the angle {deg!r} is not inside ({CLAMP[0]:g}, {CLAMP[1]:g}), where the game clamps the aim")
    x, y = f32(math.cos(math.radians(deg))), f32(math.sin(math.radians(deg)))
    m = f32(math.sqrt(x * x + y * y))
    return f32(x / m), f32(y / m)


def aim_of(plan_aim):
    """The floats the plan's launch aim is: the vector it holds, as the save writer writes it into LastHarvestAim and the
    engine simulates it, when it is a direction (length 1 within 1e-6, the agent's own check; LaunchWorkers uses it as it
    is); else (a vector that is no direction) the direction of its angle."""
    x, y = f32(plan_aim[0]), f32(plan_aim[1])
    if abs(math.hypot(x, y) - 1) <= 1e-6 and CLAMP[0] < aimread.angle((x, y)) < CLAMP[1]:
        return x, y
    return aim_for(aimread.angle(plan_aim))


def bits_for(deg):
    return [aimread.bits_of(v) for v in aim_for(deg)]


def allowed(host):
    """None when this host may write, else why not: as for the fixed frame time."""
    from . import fixeddt
    return fixeddt.allowed(host)


def _call(host, action, **kw):
    from . import memtrace
    why = allowed(host)
    if why:
        raise Unconfirmed(f"aim write: {why}", asked=False)
    h, _ = host.call("aim_write", action=action, layout=memtrace.layout(), timeout=60, **kw)
    return h


def get(host):
    """Read only: the Shoot action's keyboard keys (KeyboardBtn numbers), state, control type, aim, preview enabled."""
    return _call(host, "get")


LOCK_MS = 2500   # longest the Shoot key is held for the phase-locked launch (one world second is ~1.5 s at pace 0.68)


def launch(host, bits, cursor, lock=None):
    """Write the aim and launch with the Shoot key. cursor: the window pixel it must still be on. lock: (phase, dt): the
    key goes up when the game's world clock (WorldTimeMgr._timeProgress) is within dt / 2 of phase, at most LOCK_MS
    (the phase-locked launch; the answer's lock_hit, lock_wait_ms, lock_progress_bits). The agent's answer; "launched"
    says whether the game went to kBounceWorkers."""
    from .host import HostError
    kw = {}
    if lock:
        kw = {"lock_phase": float(lock[0]), "lock_dt": float(lock[1]), "lock_ms": LOCK_MS}
    try:
        return _call(host, "launch", bits=[int(b) for b in bits], cursor=[int(v) for v in cursor], **kw)
    except HostError as e:
        if "AimUnconfirmed" in str(e) or "unknown op" in str(e):
            raise Unconfirmed(str(e))
        raise


def put_back(host):
    """After a launch that did not go through: what this agent wrote must be put back, LastControlType reading 0 (the
    agent answers wrote false, and reads nothing, when it wrote nothing: an unknown build is never read through). None
    when so, else why not (then no click may follow: the game would ignore the mouse)."""
    try:
        r = restore(host)
    except Exception as e:
        if "unknown op" in str(e):   # an agent without the write wrote nothing
            return None
        return f"LastControlType could not be checked: {e}"
    if r.get("wrote") is False:
        return None
    if r.get("control_type") != 0:
        return f"LastControlType reads {r.get('control_type')} (a gamepad, or not put back)"
    return None


def before_the_key(e):
    """A refusal of the agent's that came before any key was pressed: nothing was launched."""
    return isinstance(e, AimWriteError) or any(w in str(e) for w in ("AimStop:", "UserActive:", "GameNotFront:",
                                                                     "SwitchedOff:"))


def restore(host):
    return _call(host, "restore")


def maybe_launched(host, wait=0.0):
    """After a failed launch call: whether the game may be running the harvest anyway (not aiming any more, or unreadable),
    asked after `wait` seconds (a slow frame can launch late)."""
    import time
    time.sleep(wait)
    try:
        return get(host).get("state") in (5, 12)   # kBounceWorkers, kHarvestSummary
    except Exception:
        return True
