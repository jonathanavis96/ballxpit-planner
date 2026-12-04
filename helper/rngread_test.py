"""helper/rngread.py against the game's own code: the vectors below come from UnityPlayer.dll 6000.0.62's
Random.InitState / get_value / RandomRangeInt / Range run in an x64 emulator (Unicorn, 5 Dec; 3,000 mixed calls
matched the model bit for bit, state included).

    python3 -m helper.rngread_test
"""
import sys

from . import memtrace, rngread

# InitState(2026), then value x3, RandomRangeInt(1, 3) x3, RandomRangeInt(1, 5) x3, Range(-0.25, 0.25) x3
VEC = [0.3136804401874542, 0.23894992470741272, 0.8843806982040405, 1, 2, 1, 1, 3, 1,
       0.11008023470640182, -0.10130414366722107, 0.22774511575698853]
END = (2282707756, 2258883016, 3478777617, 1149612671)
INIT_12345 = (12345, 2003863422, 878305975, 684417332)


def test_vectors():
    assert rngread.init_state(12345) == INIT_12345
    r = rngread.Rand(rngread.init_state(2026))
    got = [r.value() for _ in range(3)] + [r.range_int(1, b) for b in (3, 3, 3, 5, 5, 5)] + \
          [r.range(-0.25, 0.25) for _ in range(3)]
    assert got == VEC, got
    assert r.state == END and r.draws == 12


def test_steps_between():
    a = rngread.init_state(7)
    r = rngread.Rand(a)
    for _ in range(1234):
        r.next()
    assert rngread.steps_between(a, r.state) == 1234
    assert rngread.steps_between(a, a) == 0
    assert rngread.steps_between(a, r.state, limit=100) is None


def test_trace_r_lines():
    s0 = rngread.init_state(1)
    r = rngread.Rand(s0)
    r.next()
    r.next()
    s1 = r.state
    text = ("# bxp mem trace v2 t0_unix_ms=1\n# rng xorshift128\n"
            f"R,1.5,10.25,{s0[0]:08x},{s0[1]:08x},{s0[2]:08x},{s0[3]:08x}\n"
            f"R,2.5,10.3,{s1[0]:08x},{s1[1]:08x},{s1[2]:08x},{s1[3]:08x}\n")
    p = memtrace.parse(text)
    assert p["header"].startswith("# bxp mem trace") and p["rng_header"] == "rng xorshift128"
    assert [x["state"] for x in p["rng"]] == [s0, s1]
    assert [n for *_, n in rngread.trace_steps(p["rng"])] == [0, 2]


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
