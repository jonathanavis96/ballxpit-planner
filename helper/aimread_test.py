"""The aim read from the game before the click (helper/aimread.py): the read and its checks, the search over pixels, the
score rule, the layout entries. The harvest job over the pretend agent: selftest_agent.AimReadHarvestTests."""
import json
import math
import os
import struct
import unittest

from . import aimread, memtrace

LAUNCHER = (14.0, -0.84375)


def answer(deg=60.0, cursor=(1000, 500), dist=20.0, launcher=LAUNCHER, aim=None):
    """A mem_aim answer of a game aiming deg degrees at a point dist units away."""
    a = aim or (math.cos(math.radians(deg)), math.sin(math.radians(deg)))
    m = (launcher[0] + a[0] * dist, launcher[1] + a[1] * dist, 0.0)
    return {"aim_bits": [aimread.bits_of(v) for v in a], "mouse_bits": [aimread.bits_of(v) for v in m],
            "launcher": [*launcher, 0.0], "cursor": list(cursor), "frames": 3, "waited_ms": 10.0}


class FakeGame:
    """An agent host whose game aims deg_of(px) at the cursor."""

    def __init__(self, deg_of, stuck=False, moved=False, lag=0):
        self.deg_of, self.stuck, self.moved, self.lag = deg_of, stuck, moved, lag
        self.cursor, self.shown, self.moves = (2000, 400), (2000, 400), []

    def desktop_steps(self, steps):
        for st in steps:
            assert st[0] == "move", st   # a hover only: nothing that clicks
            self.cursor = (st[1], st[2])
            self.moves.append(self.cursor)
        self.wait = self.lag
        return {"stopped": None, "cursor": self.cursor, "cursor_px": list(self.cursor)}

    def call(self, op, payload=b"", timeout=None, **kw):
        assert op == "mem_aim", op
        assert "BasePlayer_lastAimDir" in kw["layout"]
        if getattr(self, "wait", 0) > 0:
            self.wait -= 1
        elif not self.stuck:
            self.shown = self.cursor
        cur = (self.cursor[0] + 2, self.cursor[1]) if self.moved else self.cursor
        c = getattr(self, "cell", 1)   # window pixels to a pixel of the game's
        return answer(self.deg_of(self.shown), cur, dist=20 + self.shown[0] // c * 1e-3 + self.shown[1] // c * 1e-2), b""


class ReadTests(unittest.TestCase):
    def test_layout_entries(self):
        lay = memtrace.layout()
        self.assertEqual((lay["BaseMgr_BPlayer"], lay["BasePlayer_mousePos"], lay["BasePlayer_lastAimDir"]),
                         (0x50, 0x30, 0x3C))

    def test_bits_round_trip(self):
        for v in (0.6691612601280212, 0.7431172132492065, -0.5, 1.0):
            self.assertEqual(struct.pack("<f", v), struct.pack("<i", aimread.bits_of(v)))
            self.assertEqual(aimread.f32(aimread.bits_of(v)), struct.unpack("<f", struct.pack("<f", v))[0])

    def test_decode_is_exact(self):
        r = aimread.decode(answer(47.998))
        self.assertEqual([aimread.bits_of(v) for v in r["aim"]], r["bits"])
        self.assertAlmostEqual(r["angle_deg"], 47.998, places=4)

    def test_checks(self):
        ok = aimread.decode(answer(60.0))
        self.assertIs(aimread.check(ok, LAUNCHER, 60.03), ok)
        bad = [("direction", dict(ok, aim=(0.3, 0.3))), ("direction", dict(ok, aim=(float("nan"), 1.0))),
               ("launcher", dict(ok, launcher=(15.0, -0.84, 0.0))),
               ("gamepad", dict(ok, mouse=(0.0, 20.0, 0.0)))]
        for why, r in bad:
            with self.assertRaisesRegex(aimread.AimUnavailable, why):
                aimread.check(r, LAUNCHER)
        aimread.check(ok, LAUNCHER, 61.0)   # the camera model a degree off: the read is what the game does
        with self.assertRaisesRegex(aimread.AimUnavailable, "camera model"):
            aimread.check(ok, LAUNCHER, 64.0)
        # no launcher read: the save's is used; at the clamp's end the aim is not the cursor's direction
        aimread.check(dict(ok, launcher=None), LAUNCHER, 60.0)
        cl = aimread.decode(answer(20.0))
        aimread.check(dict(cl, mouse=(30.0, 0.0, 0.0)), LAUNCHER, 20.0)

    def test_reader_waits_for_the_cursor_to_be_followed(self):
        g = FakeGame(lambda p: 60 + p[0] * 1e-4, lag=2)
        slept = []
        rd = aimread.Reader(g, LAUNCHER, slept.append)
        r = rd.at((1200, 500), 60.12)
        self.assertAlmostEqual(r["angle_deg"], 60.12, places=4)
        self.assertEqual(len(slept), 2)
        self.assertEqual(rd.reads[0]["px"], (1200, 500))

    def test_reader_refuses_a_stuck_aim_and_a_moved_mouse(self):
        with self.assertRaisesRegex(aimread.AimUnavailable, "did not follow"):
            aimread.Reader(FakeGame(lambda p: 60.0, stuck=True), LAUNCHER, lambda s: None).at((1200, 500))
        with self.assertRaisesRegex(aimread.AimError, "someone moved the mouse") as cm:
            aimread.Reader(FakeGame(lambda p: 60.0, moved=True), LAUNCHER, lambda s: None).at((1200, 500))
        self.assertNotIsInstance(cm.exception, aimread.AimUnavailable)   # never a reason to launch on the model

    def test_neighbouring_window_pixels_may_be_one_game_pixel(self):
        """A game rendered at half the window: (1200, 500) and (1201, 500) are one pixel of the game's."""
        g = FakeGame(lambda p: 60.0 + p[0] // 2 * 1e-3)
        g.cell = 2
        rd = aimread.Reader(g, LAUNCHER, lambda s: None)
        a, b = rd.at((1200, 500)), rd.at((1201, 500))
        self.assertEqual(a["bits"], b["bits"])
        self.assertNotEqual(rd.at((1202, 500))["bits"], a["bits"])

    def test_reader_refuses_a_moving_camera(self):
        off = iter((0.0, 0.0, 0.5))
        g = FakeGame(lambda p: 60.0 + next(off))
        rd = aimread.Reader(g, LAUNCHER, lambda s: None)
        rd.at((1200, 500))
        with self.assertRaisesRegex(aimread.AimError, "camera is moving"):
            rd.at((1200, 500))

    def test_unavailable_errors(self):
        from .host import HostError

        def host(e):
            def call(*a, **k):
                raise e
            return type("H", (), {"call": staticmethod(call)})()
        for e in (HostError("game PC: mem_aim: Exception: slot_BaseMgr points at class Foo"), FileNotFoundError("x"),
                  KeyError("aim_bits")):
            with self.assertRaises(aimread.AimUnavailable):
                aimread.call(host(e))
        moving = HostError("game PC: mem_aim: Exception: the game's aim did not settle in 1500 ms (300 frames seen, ...)")
        with self.assertRaisesRegex(aimread.AimError, "moving") as cm:
            aimread.call(host(moving))
        self.assertNotIsInstance(cm.exception, aimread.AimUnavailable)
        for e in ("BaseMgr.CurState is 0, not kAimWorkers", "did not settle in 1500 ms (0 frames seen, x)"):
            with self.assertRaises(aimread.AimNotCursor):
                aimread.call(host(HostError(e)))
        with self.assertRaisesRegex(HostError, "UserActive"):   # the auto-harvest's guard stops the job
            aimread.call(host(HostError("UserActive: someone used the PC 5 ms ago")))


def around(px, r=aimread.SPIRAL_R):
    return [(px[0] + i, px[1] + j) for i in range(-r, r + 1) for j in range(-r, r + 1) if (i, j) != (0, 0)]


def near(px, deg):
    return {"px": px, "angle_at_pixel": deg}


class SearchTests(unittest.TestCase):
    # the game: 0.05 degree a pixel of x, 0.011 a pixel of y, the model 0.03 low
    PLAN = 60.0

    def game(self, off=0.03):
        return FakeGame(lambda p: 60.0 + (p[0] - 1000) * 0.05 + (p[1] - 500) * 0.011 + off)

    @staticmethod
    def model(px):
        return 60.0 + (px[0] - 1000) * 0.05 + (px[1] - 500) * 0.011

    def neighbours(self, px):
        return [near(p, self.model(p)) for p in around(px)]

    def reader(self, g):
        return aimread.Reader(g, LAUNCHER, lambda s: None)

    def test_model_corrected_by_the_read(self):
        """A 0.03 degree model error is found at the first hover and the second pixel is aimed with it."""
        asked = []

        def retarget(a):
            asked.append(a)
            p = min(((x, y) for x in range(990, 1011) for y in range(480, 521)), key=lambda p: abs(self.model(p) - a))
            return near(p, self.model(p))
        g = self.game()
        found = aimread.search(self.reader(g), near((1000, 500), 60.0), self.PLAN, retarget, self.neighbours)
        self.assertAlmostEqual(asked[0], 59.97, places=3)
        self.assertLessEqual(abs(found[0]["read_error"]), aimread.TOL_DEG)
        self.assertEqual(len(g.moves), 2)
        self.assertAlmostEqual(found[0]["read"]["angle_deg"] - found[0]["angle_at_pixel"], 0.03, places=4)

    def test_spiral_when_the_ray_gives_nothing(self):
        g = self.game()
        found = aimread.search(self.reader(g), near((1000, 500), 60.0), self.PLAN, None, self.neighbours)
        best = min([(1000, 500)] + around((1000, 500)), key=lambda p: abs(self.model(p) + 0.03 - 60.0))
        self.assertAlmostEqual(abs(found[0]["read_error"]), abs(self.model(best) + 0.03 - 60.0), places=4)
        self.assertLessEqual(len(g.moves), 1 + aimread.SPIRAL_MAX)
        errs = [abs(t["read_error"]) for t in found]
        self.assertEqual(errs, sorted(errs))

    def test_exact_first_pixel_needs_one_hover(self):
        g = self.game(off=0.0)
        aimread.search(self.reader(g), near((1000, 500), 60.0), self.PLAN, None, self.neighbours)
        self.assertEqual(len(g.moves), 1)

    def test_more_hovers_neighbours_of_a_good_pixel(self):
        g = self.game(off=0.0)
        rd = self.reader(g)
        found = aimread.search(rd, near((1000, 500), 60.0), self.PLAN, None, self.neighbours)
        more = aimread.search(rd, near((1000, 500), 60.0), self.PLAN, None, self.neighbours, more=True, found=found)
        self.assertEqual(len(more), 1 + aimread.SPIRAL_MAX)
        self.assertIs(more[0]["read"], found[0]["read"])

    def test_retarget_off_the_range_ends_it(self):
        def retarget(a):
            raise ValueError("outside the range")
        found = aimread.search(self.reader(self.game()), near((1000, 500), 60.0), self.PLAN, retarget)
        self.assertEqual(len(found), 1)


class MapTests(unittest.TestCase):
    """The game's own pixel -> ground map from five hovers (aimread.probe, harvest_aim.ground_calib): the first pixel of a
    view no camera was fitted to. The game: the camera model's, zoomed, panned and turned, its numbers float32."""

    @classmethod
    def setUpClass(cls):
        import sys
        from .config import ROOT
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import harvest_aim
        import harvest_model
        import numpy
        cls.ha, cls.hm, cls.np = harvest_aim, harvest_model, numpy

    def setUp(self):
        self.ha.gv.set_current(None)

    def calib(self, Z=92.99, rows=30, pan=(0, 0, 0), roll=0.0):
        np, c = self.np, self.hm.load_model()["camera"]
        base = self.hm.view_calib(self.hm.load_model(), Z, rows)
        s, k = math.sin(math.radians(roll)), math.cos(math.radians(roll))
        R = np.array([[k, -s, 0], [s, k, 0], [0, 0, 1.0]]) @ c["R"]
        H = self.hm.plane_h(c["f"], c["cx"], c["cy"], R, np.add(base["model_camera"], pan))
        return {**base, "H": H, "Hinv": np.linalg.inv(H)}

    def game(self, calib, x=14.0):
        ha, T = self.ha, self.ha.TILE
        la = (x, (ha.LAUNCH_GY - 0.5) * T)

        class G(FakeGame):
            def call(self, op, payload=b"", timeout=None, **kw):
                assert op == "mem_aim", op
                g = ha.to_grid(calib, [self.cursor])[0]
                m = [aimread.f32(aimread.bits_of((v - 0.5) * T)) for v in g]
                dx, dy = m[0] - la[0], m[1] - la[1]
                a = min(160.0, max(20.0, math.degrees(math.atan2(dy, dx))))
                a = (math.cos(math.radians(a)), math.sin(math.radians(a)))
                return {"aim_bits": [aimread.bits_of(v) for v in a], "mouse_bits": [aimread.bits_of(v) for v in (*m, 0.0)],
                        "launcher": [*la, 0.0], "cursor": list(self.cursor), "frames": 3, "waited_ms": 10.0}, b""
        return G(None), aimread.Reader(G(None), la, lambda s: None), la

    def land(self, calib, x, deg, seed=None, bounds=(8, 0, 24, 30)):
        """(hovers, found): the job's path through the game's own map (seed None) or from a seed calibration."""
        ha = self.ha
        _, rd, _ = self.game(calib, x)
        if seed is None:
            pp = [calib["pp"][0], calib["pp"][1]]
            seed = ha.ground_calib(aimread.probe(rd, ha.probe_pixels()), pp)
        found = aimread.search(rd, ha.cursor_target(seed, x, deg, bounds), deg,
                               lambda a: ha.cursor_target(seed, x, a, bounds),
                               lambda p: ha.neighbour_targets(seed, x, p, aimread.SPIRAL_R, bounds))
        return len(rd.reads), found

    VIEWS = [dict(), dict(Z=90.0), dict(Z=75.3), dict(Z=59.05, rows=18), dict(pan=(0.4, 0.3, 0)), dict(pan=(-3.0, 2.0, 0)),
             dict(Z=80.0, pan=(1.0, -1.0, 0.5), roll=3.0)]

    def test_any_view_lands_on_the_plan(self):
        for v in self.VIEWS:
            for x, deg in ((11.025, 130.0), (14.0, 75.9), (20.0, 47.3)):
                b = (8, 0, 24, v.get("rows", 30))
                best = min(abs(t["angle_error"]) for t in [self.ha.cursor_target(self.calib(**v), x, deg, b)])
                n, found = self.land(self.calib(**v), x, deg, bounds=b)
                self.assertLessEqual(abs(found[0]["read_error"]), max(aimread.TOL_DEG, best + 1e-3), (v, x, deg))
                self.assertLessEqual(n, 5 + aimread.ROUNDS + aimread.SPIRAL_MAX, (v, x, deg))

    def test_map_is_the_games(self):
        cal = self.calib(pan=(1.0, 1.0, 0.0), roll=2.0)
        _, rd, _ = self.game(cal)
        got = self.ha.ground_calib(aimread.probe(rd, self.ha.probe_pixels()))
        self.assertLess(got["max_px"], 0.05)
        for px in ((300, 300), (1400, 500), (2300, 1200)):
            a, b = self.ha.to_grid(got, [px])[0], self.ha.to_grid(cal, [px])[0]
            self.assertLess(math.hypot(*(a - b)), 1e-3)
        self.assertLess(self.ha.ground_offset(cal, (1400, 500), [(v - 0.5) * self.ha.TILE
                                                                for v in self.ha.to_grid(cal, [(1400, 500)])[0]]), 1e-9)

    def test_hovers_only_on_the_safe_screen_in_any_window(self):
        ha = self.ha
        for w, h in ((2560, 1440), (1920, 1080), (1600, 900), (3840, 1600), (1280, 1024), (3840, 2160)):
            ha.gv.set_current(ha.gv.View(w, h))
            self.addCleanup(ha.gv.set_current, None)
            px = ha.probe_pixels()
            self.assertEqual(len(set(px)), 5)
            for p in px:
                self.assertTrue(ha._in_box(p, ha.safe_box()), (w, h, p))
                self.assertFalse(any(ha._in_box(p, b) for b in ha.ui_boxes()), (w, h, p))
                self.assertEqual(p, ha.gv.current().from_native(*ha.gv.current().to_native(*p)))
        ha.gv.set_current(None)
        g, rd, _ = self.game(self.calib())
        aimread.probe(rd, ha.probe_pixels())   # FakeGame asserts every step is a move
        self.assertEqual(rd.h.moves, [tuple(p) for p in ha.probe_pixels()])

    def test_a_camera_that_moves_between_the_reads_gives_no_map(self):
        ha, cal = self.ha, self.calib()
        pairs = [(p, tuple((v - 0.5) * ha.TILE for v in ha.to_grid(cal, [p])[0])) for p in ha.probe_pixels()]
        ha.ground_calib(pairs)
        for k in range(5):
            bad = list(pairs)
            bad[k] = (bad[k][0], (bad[k][1][0] + 0.3, bad[k][1][1]))
            with self.assertRaisesRegex(ValueError, "not one view"):
                ha.ground_calib(bad)
        with self.assertRaises(ValueError):
            ha.ground_calib(pairs[:4])
        with self.assertRaises(ValueError):
            ha.ground_calib([pairs[0]] * 5)
        with self.assertRaises(ValueError):
            ha.ground_calib([*pairs[:4], (pairs[4][0], (float("nan"), 1.0))])

    def test_off_the_model_is_told_from_a_wrong_layout(self):
        ok = aimread.decode(answer(60.0))
        with self.assertRaises(aimread.AimOffModel):
            aimread.check(ok, LAUNCHER, 64.0)
        with self.assertRaises(aimread.AimNotCursor) as e:
            aimread.check(dict(ok, mouse=(0.0, 20.0, 0.0)), LAUNCHER, 64.0)
        self.assertNotIsInstance(e.exception, aimread.AimOffModel)


class ScoreTests(unittest.TestCase):
    BASE = {"gold": 100.0, "wheat": 50.0, "wood": 0.0, "stone": 40.0, "completed": 1.0}

    def test_index(self):
        self.assertAlmostEqual(aimread.index(self.BASE, self.BASE), 1.0)
        self.assertAlmostEqual(aimread.index(dict(self.BASE, gold=400.0), self.BASE), (1.25 + 3) / 4)
        self.assertIsNone(aimread.index({"gold": 1.0}, {"gold": 0.0}))

    def test_rate(self):
        low, dud = {k: v * 0.7 for k, v in self.BASE.items()}, {k: 0.0 for k in self.BASE}
        self.assertEqual(aimread.rate(self.BASE, {"plan": self.BASE, "plan spread": self.BASE})[0], "good")
        self.assertEqual(aimread.rate({k: v * 0.9 for k, v in self.BASE.items()},
                                      {"plan": self.BASE, "plan spread": self.BASE})[0], "good")
        self.assertEqual(aimread.rate(low, {"plan": self.BASE, "plan spread": self.BASE})[0], "bad")
        self.assertEqual(aimread.rate(low, {"plan": low, "plan spread": self.BASE})[0], "weak")
        # the plan's own exact angle a dud (3 Dec 14:50's town at 126.4959: 0 gold where the spread gives 264): the read
        # aim that is the same dud is only weak, so others are tried
        self.assertEqual(aimread.rate(dud, {"plan": dud, "plan spread": self.BASE})[0], "weak")
        self.assertEqual(aimread.rate(dud, {"plan": dict(dud, wheat=1.0), "plan spread": self.BASE})[0], "weak")
        self.assertEqual(aimread.rate({}, {"plan": {"gold": 0.0}, "plan spread": {"gold": 0.0}})[0], "good")


class TraceAimTests(unittest.TestCase):
    def test_launch_aim_is_the_first_workers(self):
        p = memtrace.parse("F,0,1.0,0.004,0.02,5,30,2\n"
                           "B,9,1.3,0x20,16,0,0,0,6.5,0.1,0.99,0x0,1\n"
                           "B,5,1.0,0x10,15,0,0,0,7.8,0.66916126,0.7431172,0x0,1\n")
        self.assertEqual([aimread.bits_of(v) for v in memtrace.launch_aim(p)],
                         [aimread.bits_of(v) for v in (0.6691612601280212, 0.7431172132492065)])
        self.assertIsNone(memtrace.launch_aim(memtrace.parse("")))

    def test_fixture_traces_launch_the_recorded_aim(self):
        """A traced harvest's first worker has LastHarvestAim's bits (what aim_match relies on)."""
        from .config import ROOT
        d = os.path.join(ROOT, "data", "fixtures", "harvests", "n-20261203-1534")
        if not os.path.exists(os.path.join(d, "memtrace.csv")):
            self.skipTest("no traced fixture")
        with open(os.path.join(d, "memtrace.csv")) as f:
            got = memtrace.launch_aim(memtrace.parse(f.read()))
        with open(os.path.join(d, "harvest.json")) as f:
            want = json.load(f)["launch"]["aim"]
        self.assertEqual([aimread.bits_of(v) for v in got], [aimread.bits_of(v) for v in want])
