"""UnityEngine.Random as the game runs it, and its state read from the game (read only; notes/gold-exact.md).

Approved by the maintainer on 5 Dec 00:5x: the helper READS the random generator's state; nothing is written. The Gold Mine's
roll (BuildingInst.GetHitByWorker, type 26) is `Random.RandomRangeInt(1, bonus + 1)` on Unity's one global generator.
UnityPlayer.dll 6000.0.62 keeps it as xorshift128 {x, y, z, w} behind a pointer in its .data (the agent's RngFind
confirms the code before it reads; helper/agent/BxpAgent.cs). The functions here are the game's own, from its
instructions (Capstone, UnityPlayer.dll RVAs 0xa4620 get_value, 0xa4590 Range, 0x48470 RandomRangeInt):

    next():          t = x ^ (x << 11); x, y, z = y, z, w; w = w ^ (w >> 19) ^ t ^ (t >> 8)   (uint32)
    value():         (next() & 0x7FFFFF) * (float)(1 / 8388607)                      [0, 1] inclusive, float32
    range_int(a, b): a + next() % (b - a)   for a < b (a when a == b; a - next() % (a - b) when a > b)
    range(a, b):     t = value(); (1 - t) * b + t * a                                  float32

    python3 -m helper mem-probe [--mem-secs N]    also reads the running game's state once (agent; read only)
    python3 -m helper.rngread TRACE.csv           the draws between the R lines of a memory trace
"""
import json
import struct
import sys

M32 = 0xFFFFFFFF
VALUE_SCALE = struct.unpack("<f", struct.pack("<I", 0x34000001))[0]   # (float)(1 / 8388607), as get_value multiplies


def f32(x):
    return struct.unpack("<f", struct.pack("<f", float(x)))[0]


class Rand:
    """Unity's xorshift128 (the game's own step, value, range_int, range)."""

    __slots__ = ("x", "y", "z", "w", "draws")

    def __init__(self, state):
        self.x, self.y, self.z, self.w = (int(v) & M32 for v in state)
        self.draws = 0

    @property
    def state(self):
        return (self.x, self.y, self.z, self.w)

    def next(self):
        t = (self.x ^ (self.x << 11)) & M32
        self.x, self.y, self.z = self.y, self.z, self.w
        self.w = (self.w ^ (self.w >> 19) ^ t ^ (t >> 8)) & M32
        self.draws += 1
        return self.w

    def value(self):
        return f32((self.next() & 0x7FFFFF) * VALUE_SCALE)

    def range_int(self, a, b):
        if a < b:
            return a + self.next() % (b - a)
        if a > b:
            return a - self.next() % (a - b)
        return a

    def range(self, a, b):
        t = self.value()
        return f32(f32(f32(1.0 - t) * f32(b)) + f32(t * f32(a)))


def init_state(seed):
    """Random.InitState(seed): the state Unity derives from a seed (UnityPlayer 0xa4540)."""
    x = seed & M32
    y = (x * 0x6C078965 + 1) & M32
    z = (y * 0x6C078965 + 1) & M32
    w = (z * 0x6C078965 + 1) & M32
    return (x, y, z, w)


def steps_between(a, b, limit=1_000_000):
    """How many draws take state a to state b (0 when equal), or None within limit."""
    r = Rand(a)
    b = tuple(b)
    if r.state == b:
        return 0
    for n in range(1, limit + 1):
        r.next()
        if r.state == b:
            return n
    return None


def trace_steps(rng_lines, limit=200_000):
    """[(ms, gameTime, draws since the previous R line or None)] for a trace's R lines (memtrace.parse()["rng"])."""
    out, prev = [], None
    for ln in rng_lines:
        n = steps_between(prev, ln["state"], limit) if prev is not None else 0
        out.append((ln["ms"], ln["t"], n))
        prev = ln["state"]
    return out


def read(h):
    """The running game's state now: {"found", "state": [x, y, z, w] (ints) | "why"}. Read only."""
    hd, _ = h.call("rng_read", layout=_layout(), timeout=60)
    if not hd.get("found"):
        return {"found": False, "why": hd.get("why")}
    return {"found": True, "state": [int(v, 16) for v in hd["state"]], "game_time_bits": hd.get("game_time_bits"),
            "torn": hd.get("torn")}


def _layout():
    from . import memtrace
    return memtrace.layout()


def main_steps(path):
    from . import memtrace
    with open(path) as f:
        p = memtrace.parse(f.read())
    rows = trace_steps(p.get("rng") or [])
    print(json.dumps({"rng": p.get("rng_header"), "lines": len(rows),
                      "draws": sum(n for _, _, n in rows if n), "unmatched": sum(1 for *_, n in rows if n is None)}))
    for ms, t, n in rows:
        print(f"{ms:10.3f} {t:10.4f} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main_steps(sys.argv[1]))
