"""The exact aim the game will launch with, read before the click (notes/harvest-aim.md, "The aim read from the game").

In harvest mode with mouse and keyboard, BasePlayer.MyUpdate sets _lastAimDir from the cursor every frame, and the
launch click uses exactly that Vector2 (BaseMgr.LaunchWorkers) and writes it into LastHarvestAim. The job agent reads it
(op mem_aim, read-only like the memory trace) once it has settled over a few of the game's own frames. The harvest job
hovers the model's pixel, reads what the game makes of it, corrects the model by the difference, tries a few neighbours,
keeps the pixel whose read aim is nearest the plan, scores that exact aim, and clicks only while the game still holds
those float bits (step aim_is).

On in every helper (4 December): a harvest runs through the job agent, on a player's own PC too
(jobs.Game.on_screen). When the read fails (a game update moved the layout, no agent) the
camera model aims as before, and the job says so (AimUnavailable). When what is read is not this cursor's aim (a moved
layout, or a gamepad: AimNotCursor) it aims too, but launches only on a full fit of the drawn preview. Someone moving
the mouse, a moving camera, a worse score, or a read that fails after others worked stops the job (AimError)."""
import math
import struct

HOVER_MS = 40          # the cursor on a pixel before the read (the read itself waits for the game's frames)
FRAMES = 3             # of the game's frames in a row with the same aim
STALE_TRIES = 4        # reads of an aim that is still the last pixel's, STALE_WAIT_S apart, before giving up
STALE_WAIT_S = 0.12
SAME_PX = 2            # a move of at most this many window pixels may stay on one pixel of a stretched game
TOL_DEG = 0.002        # near enough to the plan: no more pixels (harvest_aim.PIXEL_TOL, one pixel's step along the ray)
ROUNDS = 4             # hovers along the ray, each with the model corrected by the last read
SPIRAL_R, SPIRAL_MAX = 3, 8   # then the neighbours (rings to R) whose corrected aim is nearest the plan, at most MAX
NEAR_DEG = 0.05        # the spread the plan was scored over (engine-rs SCRIPTED_AIM_DEG)
MODEL_DEG = 3.0        # a read farther than this from the camera model's aim at the pixel is not this cursor's aim
SELF_DEG = 0.02        # the aim against the direction launcher -> _mousePos the game made it from
CLAMP = (20.0, 160.0)  # BallMgr.ClampAimDir: at its ends the aim is not the cursor's direction
LAUNCH_TOL = 0.12      # world units: the launcher read against the one the save put there (0.1 tile)
GROUND_TILES = 0.03   # the model's ground point of a pixel this far from the game's: its own map is read and used instead
SCORE_TOL = 0.15       # clearly worse: the forecast index this much below the plan's
SCORE_RUNS = 48
SCORE_SECS = 20        # a forecast slower than this is dropped, and no more are made


class AimError(Exception):
    """Not launched: the aim can be read but must not be used (the mouse or the camera moved)."""


class AimUnavailable(AimError):
    """The game's aim cannot be read: the camera model aims instead."""


class AimNotCursor(AimUnavailable):
    """What is read is not the aim of this cursor: the layout moved, or the game aims by a gamepad. The camera model aims,
    and only a full fit of the drawn preview may launch."""


class AimOffModel(AimNotCursor):
    """A consistent read far from the camera model's aim at that pixel: not this cursor's aim, or the model's camera is not
    the game's. The game's own pixel -> ground map tells which (probe)."""


class AimOffGround(AimOffModel):
    """The game's cursor position is not where the camera model has that pixel's ground: the aim is this cursor's, the
    model's camera is off (Reader.ground)."""


def f32(bits):
    return struct.unpack("<f", struct.pack("<i", int(bits)))[0]


def bits_of(v):
    """The float32 bits of a number, as the agent's signed int."""
    return struct.unpack("<i", struct.pack("<f", float(v)))[0]


def angle(aim):
    return math.degrees(math.atan2(aim[1], aim[0]))


def decode(hd):
    """A mem_aim answer -> {"aim": (x, y) exact, "bits", "angle_deg", "mouse": (x, y, z), "launcher", "cursor", ...}."""
    b = [int(v) for v in hd["aim_bits"]]
    aim = (f32(b[0]), f32(b[1]))
    la = hd.get("launcher")
    return {"aim": aim, "bits": b, "angle_deg": angle(aim), "mouse": tuple(f32(v) for v in hd["mouse_bits"]),
            "mouse_bits": [int(v) for v in hd["mouse_bits"]], "launcher": tuple(la) if la else None,
            "launcher_why": hd.get("launcher_why"), "cursor": tuple(hd.get("cursor") or ()),
            "frames": hd.get("frames"), "waited_ms": hd.get("waited_ms")}


def call(h, frames=FRAMES, timeout_ms=1500):
    from . import memtrace
    from .host import HostError
    try:
        hd, _ = h.call("mem_aim", layout=memtrace.layout(), frames=frames, timeout_ms=timeout_ms, timeout=30)
        return decode(hd)
    except HostError as e:
        if any(w in str(e) for w in ("UserActive", "SwitchedOff", "GameNotFront")):
            raise   # the auto-harvest's guard: never a reason to go on
        if "did not settle" in str(e) and "(0 frames seen" not in str(e):
            raise AimError(f"{e}: the mouse or the camera is moving")
        raise (AimNotCursor if "CurState" in str(e) or "did not settle" in str(e) or "not a direction" in str(e)
               else AimUnavailable)(str(e))
    except (OSError, KeyError, TypeError, ValueError, struct.error) as e:   # no layout file, or not an answer
        raise AimUnavailable(f"{type(e).__name__}: {e}")


def check(r, launcher, model_deg=None):
    """The read against what it must agree with (AimError): the fields are the aim (a direction, and the direction from
    the launcher to the cursor's world position, which the game makes it from), the launcher is where the save put it,
    and the aim is near the camera model's at that pixel. A wrong layout, a gamepad or a stale read fails here."""
    ax, ay = r["aim"]
    if not all(math.isfinite(v) for v in (ax, ay, *r["mouse"])) or abs(math.hypot(ax, ay) - 1) > 1e-3:
        raise AimNotCursor(f"the aim read is not a direction: {r['aim']}")
    a = r["angle_deg"]
    at = r["launcher"] if r["launcher"] is not None else launcher
    if r["launcher"] is not None and abs(at[0] - launcher[0]) > LAUNCH_TOL:
        raise AimNotCursor(f"the launcher is read at x {at[0]:.4f}, expected {launcher[0]:.4f}")
    if CLAMP[0] + 0.05 < a < CLAMP[1] - 0.05:
        made = angle((r["mouse"][0] - at[0], r["mouse"][1] - at[1]))
        # without the launcher's own position (and with --keys, which puts it only near x) the direction is rough
        if abs(made - a) > (SELF_DEG if r["launcher"] is not None else 1.0):
            raise AimNotCursor(f"the aim {a:.4f} is not the direction to the game's cursor position ({made:.4f}): a gamepad "
                           "used last, the left trigger held, or the layout does not fit this game")
    if model_deg is not None and abs(a - model_deg) > MODEL_DEG:
        raise AimOffModel(f"the aim {a:.4f} is {a - model_deg:+.4f} degrees from the camera model's {model_deg:.4f} at this "
                       "pixel: not this cursor's aim")
    return r


class Reader:
    """Hover a pixel and read the game's aim there. h: the agent host; sleep: the job's sleep; launcher: (x, y) world."""

    def __init__(self, h, launcher, sleep):
        self.h, self.launcher, self.sleep = h, launcher, sleep
        self.last = None    # the last settled read (None: the cursor was moved by something else since)
        self.ground = None  # (px, mouse) -> tiles between the model's ground point and the game's (at's check), or None
        self.map_failed = False   # the game's own map could not be read (the job: not tried again)
        self.reads = []     # every hover, in order: {"px", "angle_deg", "bits", "mouse", ...} (the job keeps them)

    def check_now(self):
        """The game's aim as it is now, checked (AimError): harvest mode, settled, and the cursor's. Moves nothing."""
        return check(call(self.h), self.launcher)

    def at(self, px, model_deg=None):
        """px: a canonical point of the picture (tools/game_view.py: whole pixels at a 2560 x 1440 window)."""
        px = tuple(px)
        if self.last is None:   # before the first move: what the game aims at now, to see that it follows the cursor
            self.last = call(self.h)
        before = self.last
        st = self.h.desktop_steps([["move", *px, HOVER_MS]])   # a HostError (the guard's too) ends the job
        if st.get("stopped"):
            raise AimError(f"hover stopped: {st['stopped']}")
        want = tuple(st.get("cursor_px") or ())   # the window pixel the cursor was put on
        for k in range(STALE_TRIES):
            r = call(self.h)
            if r["cursor"] != want:
                raise AimError(f"the cursor is at {r['cursor']}, not at {want}: someone moved the mouse")
            # another pixel gives another world position; the same one read again must give the same
            if before["cursor"] == want or r["mouse_bits"] != before["mouse_bits"]:
                break
            self.sleep(STALE_WAIT_S)
        else:
            # a window the game renders smaller than it shows: neighbouring window pixels can be one pixel of the game's
            if max(abs(a - b) for a, b in zip(want, before["cursor"])) > SAME_PX:
                raise AimNotCursor(f"the game's cursor position did not follow the mouse to {want}")
        check(r, self.launcher, model_deg)
        off = self.ground(px, r["mouse"]) if self.ground and model_deg is not None else 0.0
        if off > GROUND_TILES:
            raise AimOffGround(f"the game's cursor position at {px} is {off:.2f} tile from the camera model's")
        if before["cursor"] == want and r["bits"] != before["bits"]:
            raise AimError(f"the aim at {want} changed between two reads without a move: the camera is moving")
        self.last = r
        self.reads.append({"px": px, "window_px": want, "model_deg": model_deg,
                           **{k: r[k] for k in ("angle_deg", "aim", "bits", "mouse")}})
        return r


def search(reader, start, plan_deg, retarget=None, neighbours=None, tol=TOL_DEG, rounds=ROUNDS, most=SPIRAL_MAX,
           more=False, found=None):
    """Hover pixels and read the game's aim until one is within tol of plan_deg: [tg, ...] nearest first, each the
    target dict it was hovered as, with "read" (the reading) and "read_error" (read - plan).
    start: a harvest_aim.cursor_target dict (px, angle_at_pixel); retarget(angle) -> the same for another angle (the
    model corrected by the last read's difference; a ValueError ends it); neighbours(px) -> target dicts of the pixels
    around px that may be hovered, each with its model angle. found: an earlier search's list to go on from; more:
    hover neighbours even with one within tol (to have others to score)."""
    got = {tuple(t["px"]): t for t in (found or [])}

    def hover(tg):
        px = tuple(tg["px"])
        if px not in got:
            r = reader.at(px, tg["angle_at_pixel"])
            got[px] = {**tg, "px": px, "read": r, "read_error": r["angle_deg"] - plan_deg}
        return got[px]

    def best():
        return min(got.values(), key=lambda t: abs(t["read_error"]))

    if not got:
        tg = hover(start)
        for _ in range(rounds - 1):
            if abs(best()["read_error"]) <= tol or retarget is None:
                break
            try:
                nxt = retarget(plan_deg - (tg["read"]["angle_deg"] - tg["angle_at_pixel"]))
            except ValueError:
                break
            if tuple(nxt["px"]) in got:
                break
            tg = hover(nxt)
    if neighbours and (more or abs(best()["read_error"]) > tol):
        b = best()
        bias = b["read"]["angle_deg"] - b["angle_at_pixel"]
        ring = [t for t in neighbours(b["px"]) if tuple(t["px"]) not in got]
        ring.sort(key=lambda t: abs(t["angle_at_pixel"] + bias - plan_deg))
        for t in ring[:most]:
            hover(t)
            if not more and abs(best()["read_error"]) <= tol:
                break
    return sorted(got.values(), key=lambda t: abs(t["read_error"]))


def probe(reader, pixels):
    """[(px, (world x, world y)), ...]: the game's ground point of the cursor at each pixel, every read checked as an aim
    is (check: the aim is the direction from the launcher to that point), without a camera model. Hovers only."""
    reader.last = None   # the cursor was parked or the view turned since the last read
    return [(tuple(px), tuple(float(v) for v in reader.at(px)["mouse"][:2])) for px in pixels]


def index(fc, base):
    """How a forecast's means compare with another's: the mean over the keys the base gives (1 or more of it, or half a
    completion) of the ratio, each at most 1.25 so one lucky key does not hide the others. None: nothing to compare."""
    rs = []
    for k, b in base.items():
        if b >= (0.5 if k == "completed" else 1.0):
            rs.append(min(1.25, max(0.0, fc.get(k, 0.0)) / b))
    return sum(rs) / len(rs) if rs else None


def rate(fc, bases, tol=SCORE_TOL):
    """("good" / "weak" / "bad", {base name: index}) of a read aim's forecast. good: not clearly worse than the plan over
    the spread it was scored with ("plan spread"; any one exact angle can be a dud, the plan's own too). weak: clearly
    worse than that, but not than the plan's exact angle, or that angle is itself weak. bad: clearly worse than both."""
    ix = {n: index(fc, b) for n, b in bases.items()}
    low = {n: v is not None and v < 1 - tol for n, v in ix.items()}
    if not low.get("plan spread"):
        return "good", ix
    plan = index(bases["plan"], bases["plan spread"]) if "plan" in bases and "plan spread" in bases else None
    return ("bad" if low.get("plan") and not (plan is not None and plan < 1 - tol) else "weak"), ix
