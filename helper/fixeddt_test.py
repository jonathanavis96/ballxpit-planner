"""Tests of the fixed frame time (helper/fixeddt.py): the value arithmetic, the signature's layout, who may set it, and
the harvest job's set / restore through the pretend agent (helper/fakeagent.py), every failure path included. The C#
side (BxpAgent.CaptureDt) is compile-checked with ~/bin/bxp-cs-check and read live with `python3 -m helper fixed-dt`."""
import json
import os
import unittest
from unittest import mock

from . import fixeddt
from . import selftest as st
from .selftest_agent import AgentBase


class ValueTests(unittest.TestCase):
    def test_count_rounding(self):
        self.assertEqual(fixeddt.count_for(0.0041625), 587412)
        self.assertEqual(fixeddt.effective_dt(0.0041625), fixeddt.f32(0.0041625))
        self.assertEqual(fixeddt.count_for(1 / 240), 588000)
        # exact for the rates that divide 141120000; 165 Hz rounds: 855272.73 -> 855273, 1 / 165 s within 2 ns
        for hz, c in ((60, 2352000), (75, 1881600), (120, 1176000), (144, 980000), (240, 588000), (165, 855273)):
            self.assertEqual(fixeddt.count_for_rate(hz), c, hz)
            self.assertEqual(fixeddt.count_for(1 / hz), c, hz)
        self.assertLess(abs(855273 / fixeddt.RATE - 1 / 165), 2e-9)   # 0.27 of a tick (7.1 ns)
        self.assertEqual(fixeddt.dt_of_count(855273), fixeddt.f32(855273 / fixeddt.RATE))
        self.assertEqual(fixeddt.dt_of_count(588000), fixeddt.f32(1 / 240))

    def test_snap_rate(self):
        for fps, hz in ((240.2, 240), (239.76, 240), (164.8, 165), (143.9, 144), (59.94, 60), (74.9, 75),
                        (230.0, 200), (130.0, 120), (100.4, 100), (31.0, 30)):
            self.assertEqual(fixeddt.snap_rate(fps)[0], hz, fps)
        self.assertIsNone(fixeddt.snap_rate(25.0)[0])
        self.assertIsNone(fixeddt.snap_rate(None)[0])

    def test_rate_measurement(self):
        """1 / median of the game's frame times: the 3 Dec mix at 240 Hz (on-time 0.0041625, a measured interval just
        over 1/240, 8 % doubled) is 240; a 165 Hz PC with jitter and a few long frames is 165."""
        from . import framerate
        import random
        rnd = random.Random(1)
        dts = [0.0041625] * 130 + [0.0041704 + rnd.uniform(-1e-5, 1e-5) for _ in range(140)] + [0.0083325] * 24
        m = framerate.from_frames(dts)
        self.assertEqual(fixeddt.snap_rate(m["fps"])[0], 240)
        dts = [1 / 165 * (1 + rnd.uniform(-0.01, 0.01)) for _ in range(180)] + [2 / 165] * 15 + [0.05] * 2
        c = fixeddt.from_rate(framerate.from_frames(dts)["fps"], "measured")
        # 165 fps measured: the highest exact rate at or below it (165's launch gap holds only ~1 h of session): 129
        self.assertEqual((c["hz"], c["count"]), (129.0, fixeddt.count_for_rate(129)))

    def test_choose_order(self):
        """--fixed-dt SECS > the plan's frame_dt > the monitor's refresh rate (the default, as its exact rate) > a
        measurement > the stored one (30 days), each as the highest exact rate at or below it."""
        import time
        stored = {"fps": 143.8, "measured_at": time.time() - 60, "what": "harvest job x"}
        settings = {"vsync": None, "native_num": 240, "native_den": 1, "monitor_hz": [240]}
        c = fixeddt.choose(None, 0.0041625, 1 / 144, stored=stored, settings=settings)
        self.assertEqual((c["source"], c["count"]), ("override", 587412))
        c = fixeddt.choose(None, "auto", 1 / 144, stored=stored, settings=settings)
        self.assertEqual((c["source"], c["count"]), ("plan", 980000))
        c = fixeddt.choose(None, "auto", None, stored=stored, settings=settings, held={"fps": 233.0, "n": 3})
        self.assertEqual((c["source"], c["hz"], c["refresh_hz"]), ("refresh", 172.0, 240))   # the held rate: info only
        self.assertEqual(c["why"], "picked for an exact harvest (your monitor: 240 Hz)")
        c = fixeddt.choose(None, "auto", None, stored=stored, settings={})
        self.assertEqual((c["source"], c["hz"]), ("stored", 129.0))                           # 144 -> 129
        old = dict(stored, measured_at=time.time() - 40 * 86400)
        self.assertIsNone(fixeddt.choose(None, "auto", None, stored=old, settings={}))
        self.assertIsNone(fixeddt.choose(None, "auto", None, stored={}, settings={}))

    def test_exact_rates(self):
        """The launch gap (0.3f) in f32 _physicsTime: 240, 120 and 60 sit on a frame boundary (never exact); the default
        is the highest rate at or below the monitor's that holds 8 hours of session."""
        for hz in (60, 120, 200, 240):   # exact for under a second of session (60: until 1/32 s)
            self.assertLess(fixeddt.safe_secs(hz), 1.0, hz)
            self.assertIn("not exact", fixeddt.knife_edge(hz))
        self.assertLess(fixeddt.safe_secs(144), fixeddt.SAFE_SECS)
        self.assertGreaterEqual(fixeddt.safe_secs(fixeddt.FAST_HZ), fixeddt.SAFE_SECS)
        self.assertIsNone(fixeddt.knife_edge(172))
        self.assertEqual({m: fixeddt.exact_rate(m) for m in (240, 165, 144, 120, 75, 60)},
                         {240: 172, 165: 129, 144: 129, 120: 103, 75: 73, 60: 58})
        # the binade model against a brute-force f32 sum of the game's launch rule, from several session times
        try:
            import numpy as np
        except ImportError:
            self.skipTest("the brute-force f32 sum needs NumPy")

        def game_gaps(hz, t0, n=6):
            dt = np.float32(fixeddt.dt_of_count(fixeddt.count_for_rate(hz)))
            pt = last = np.float32(t0)
            out, k = [], 0
            while len(out) < n:
                pt = np.float32(pt + dt)
                k += 1
                if np.float32(pt - last) >= np.float32(0.3):
                    out.append(k)
                    last, k = pt, 0
            return out
        for hz in (172, 129, 103, 58):
            gap = fixeddt._engine_gap(fixeddt.dt_of_count(fixeddt.count_for_rate(hz)))
            for t0 in (0.5, 11.48, 900.3, 7000.7, 28000.1):
                self.assertEqual(set(game_gaps(hz, t0)), {gap}, f"{hz} fps from {t0} s")
        self.assertIn(73, game_gaps(240, 11.48))   # his 15:10 trace: 73 frames where the engine counted 72

    def test_fast_harvest_choice(self):
        """The Fast harvest (the website's setting): 1/25 s, count 5644800 exactly, after --fixed-dt only (the site's
        rate, the plan's and the PC's give way to it); off by default."""
        c = fixeddt.choose(None, "auto", 1 / 144, site_fps=240, saved_fps=165, fast=True)
        self.assertEqual((c["source"], c["count"], c["hz"]), ("fast", 5644800, 25.0))
        self.assertEqual(c["dt"], fixeddt.f32(0.04))
        self.assertEqual(fixeddt.choose(None, 0.0041625, None, fast=True)["source"], "override")
        self.assertEqual(fixeddt.choose(None, "auto", 1 / 144, site_fps=240)["source"], "site")
        # two physics passes of exactly 0.02 s (TimeMgr.MyUpdate in f32), no debt left over
        step = fixeddt.f32(1.0 / 60)
        n = int(fixeddt.f32(c["dt"] / step) // 1)
        self.assertEqual(n, 2)
        self.assertEqual(fixeddt.f32(c["dt"] / 2), fixeddt.f32(0.02))
        self.assertEqual(fixeddt.check_fast(None), None)
        with self.assertRaises(fixeddt.FixedDtError):
            fixeddt.check_fast(1)

    def test_choose_refusals(self):
        """A plan frame_dt that is no frame time, and a PC measured under 30 fps, refuse (before any write) rather
        than fall back to a stored or monitor rate."""
        for bad in (float("nan"), 1e-10, 0.5, "x"):
            with self.assertRaises(fixeddt.FixedDtError, msg=repr(bad)):
                fixeddt.choose(None, "auto", bad)
        with mock.patch.object(fixeddt, "measure", return_value={"fps": 25.0, "frames": 300}):
            with self.assertRaises(fixeddt.FixedDtError):
                fixeddt.choose(object(), "auto", None, stored={"fps": 144, "measured_at": 9e9}, settings={})

    def test_check_value(self):
        self.assertEqual(fixeddt.check_value("0.0041625"), 0.0041625)
        self.assertEqual(fixeddt.check_value("auto"), "auto")
        for bad in (0, -0.004, 0.2, float("nan"), float("inf"), "x", None, 1e-12):
            with self.assertRaises(fixeddt.FixedDtError, msg=bad):
                fixeddt.check_value(bad)

    def test_histogram(self):
        self.assertEqual(fixeddt.dt_histogram([0.004, 0.004, 0.005]), [(0.004, 2), (0.005, 1)])


class SignatureTests(unittest.TestCase):
    """The signature is the setter's own bytes (UnityPlayer.dll 6000.0.62f1, RVA 0xb7e00) with each rip displacement
    a wildcard; the offsets the agent reads must be exactly those wildcards."""

    def wild(self, sig):
        b = [sig[i:i + 2] for i in range(0, len(sig), 2)]
        return {i for i, x in enumerate(b) if x == "??"}, b

    def test_offsets_are_the_wildcards(self):
        L = fixeddt.LAYOUT
        w, b = self.wild(L["set_sig"])
        self.assertEqual(len(b), 0x80)
        for d, e in ((L["set_const_disp"], L["set_const_end"]), (L["set_glob_disp"], L["set_glob_end"])):
            self.assertEqual(e - d, 4)
            self.assertTrue(set(range(d, e)) <= w, (d, e))
        self.assertEqual("".join(b[L["set_glob_disp"] - 3:L["set_glob_disp"]]), "488b0d")   # mov rcx, [rip+X]
        self.assertEqual("".join(b[L["set_const_disp"] - 4:L["set_const_disp"]]), "f20f5915")  # mulsd xmm2, [rip+X]
        w, b = self.wild(L["get_sig"])
        self.assertTrue(set(range(L["get_glob_disp"], L["get_glob_end"])) <= w)
        self.assertEqual("".join(b[:3]), "488b0d")

    def test_what_the_setter_stores(self):
        s = fixeddt.SET_SIG
        self.assertIn("c744241000526908", s)        # mov [rsp+0x10], 0x08695200 (the numerator 141120000)
        self.assertIn("c744241401000000", s)        # mov [rsp+0x14], 1 (the denominator)
        self.assertIn("48898170010000", s)          # mov [rcx+0x170], rax (the count)
        self.assertIn("48898178010000c3", s)        # mov [rcx+0x178], rax (the rate), ret: nothing else stored
        b = [s[i:i + 2] for i in range(0, len(s), 2)]   # the agent reads the two store offsets from these bytes
        self.assertEqual("".join(b[111:115]), "70010000")
        self.assertEqual("".join(b[123:127]), "78010000")
        self.assertEqual(fixeddt.LAYOUT["count_off"], 0x170)
        self.assertEqual(0x08695200, fixeddt.RATE)

    def test_get_sig_reads_the_same_fields(self):
        g = fixeddt.GET_SIG
        self.assertIn("83b97801000000", g)          # cmp dword [rcx+0x178], 0
        self.assertIn("8b817c010000", g)            # mov eax, [rcx+0x17c]
        self.assertIn("f2480f2a8170010000", g)      # cvtsi2sd xmm0, qword [rcx+0x170]


class TraceReplayTests(unittest.TestCase):
    """A fixed-dt trace replays frame for frame (tools/trace_check.game_sequences): frames neither reader saw are put
    back as frames of the same dt, as many as the game time says, so the replay stays on the game's clock."""

    def test_lost_frames_filled_exactly(self):
        import sys
        sys.path.insert(0, os.path.join(st.ROOT, "tools"))
        import trace_check as tc
        d = fixeddt.effective_dt(0.0041625)
        ts, t = [], fixeddt.f32(10.0)
        for _ in range(40):
            ts.append(t)
            t = fixeddt.f32(t + d)   # TimeMgr adds the frame's dt to its game time in f32
        lost = {5, 6, 7, 20}         # three in a row, and one
        frames = [{"t": x, "dt": d} for k, x in enumerate(ts) if k not in lost]
        # after the harvest (the summary, the restore) the trace runs on at the game's own frame times
        for own in (0.0041708, 0.0083325, 0.0041625, 0.0041702):
            frames.append({"t": t, "dt": own})
            t = fixeddt.f32(t + own)
        ball = [{"t": x, "char": 0, "bounces": 0, "wall_bounces": 0, "aim": (0.0, 1.0), "speed": 20.0, "hit_col": 0,
                 "pos": None} for x in (ts[0], ts[39])]
        mt = {"frames": frames, "dframes": [], "balls": {1: ball}, "buildings": {}}
        first, dts, seqs, hits = tc.game_sequences(mt)
        self.assertEqual(first, ts[0])
        self.assertEqual(dts[:40], [d] * 40, "every frame of the harvest, the lost ones put back")
        self.assertEqual(fixeddt.dt_histogram(dts[:40]), [(d, 40)])

    def test_engine_frames(self):
        e = fixeddt.engine_frames(fixeddt.f32(0.0041625))
        self.assertEqual(e["frame_dt"], fixeddt.f32(0.0041625), "the game's dt exactly")
        self.assertEqual((e["frame_jitter"], e["frame_double"], e["frame_triple"]), (0.0, 0.0, 0.0))


class AllowedTests(unittest.TestCase):
    class H:
        def __init__(self, agent=True, mode="remote", ssh_host="game-pc", calls=None):
            self.agent, self.mode, self.ssh_host, self.calls = agent, mode, ssh_host, calls

        def call(self, *a, **k):
            self.calls.append(a)

    def test_the_agent_on_the_game_pc_or_over_ssh(self):
        self.assertIsNone(fixeddt.allowed(self.H()))
        p = self.H(ssh_host=None)
        self.assertIn("agent", fixeddt.allowed(p) or "", "neither the game PC nor ssh")
        p.player = True   # agent.local_agent_host: the helper on the player's own PC
        self.assertIsNone(fixeddt.allowed(p))
        self.assertIn("agent", fixeddt.allowed(self.H(agent=False)) or "")
        p2 = self.H(mode="local", agent=False)
        self.assertIn("agent", fixeddt.allowed(p2) or "")
        calls = []
        h = self.H(mode="local", agent=False, calls=calls)
        with self.assertRaises(fixeddt.FixedDtError):
            fixeddt.engage(h, 587412, 600)
        self.assertEqual(calls, [], "nothing asked of the agent")

    def test_the_public_exe_may(self):
        """Refused until 4 Dec 2026: ballxpit-helper.exe, the player's agent, the HTTP API."""
        from .agent import AgentHost
        p = self.H(ssh_host=None)
        p.player = True
        with mock.patch("helper.config.FROZEN", True):
            self.assertIsNone(fixeddt.allowed(p))
        self.assertNotIn("capture_dt", AgentHost.PLAYER_REFUSED)
        self.assertEqual(AgentHost.PLAYER_REFUSED, ("rec_start", "mem_trace_start"), "the rest is still refused")
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent", "BxpAgent.cs")).read()
        body = src[src.index("static byte[] CaptureDt("):src.index("static void CapRestore(")]
        self.assertNotIn("TaskName", body, "a local agent (no task) may too")
        for check in ("captureDeltaTime is not 0", "not what was written: restored", "the agent is exiting: not set"):
            self.assertIn(check, body)

    def test_on_by_default_for_a_scripted_launch(self):
        from . import harvest
        self.assertEqual(harvest.options({})["fixed_dt"], fixeddt.DEFAULT)
        self.assertEqual(harvest.player_options(harvest.options({}))["fixed_dt"], fixeddt.DEFAULT)
        for off in ({"fixed_frame": False}, {"dry_run": True}, {"mode": "keys"}):
            self.assertIsNone(harvest.options(off)["fixed_dt"], off)
        self.assertEqual(harvest.options({"fps": 144})["fps"], 144.0)
        for bad in ({"fps": 0}, {"fps": 5000}, {"fps": "144"}, {"fps": True}, {"fps": float("nan")},
                    {"fixed_frame": 1}, {"fixed_frame": "no"}):
            with self.assertRaises(harvest.save_layout.SaveError, msg=bad):
                harvest.options(bad)

    def test_seconds_never_from_the_http_options(self):
        from . import harvest
        self.assertEqual(harvest.options({"fixed_dt": 0.0041625})["fixed_dt"], fixeddt.DEFAULT)
        self.assertEqual(harvest.with_fixed_dt(harvest.options({}), 0.0041625)["fixed_dt"], 0.0041625)
        self.assertEqual(harvest.with_fixed_dt(harvest.options({}), None)["fixed_dt"], fixeddt.DEFAULT)
        for o, v in (({}, 0.5), ({"dry_run": True}, 0.0041625), ({"mode": "keys"}, 0.0041625)):
            with self.assertRaises(harvest.save_layout.SaveError):
                harvest.with_fixed_dt(harvest.options(o), v)

    def test_site_rate_is_the_frame_length(self):
        kw = dict(stored={"fps": 240, "measured_at": 9e9}, settings={})
        c = fixeddt.choose(None, fixeddt.DEFAULT, 1 / 240, site_fps=144, saved_fps=60, **kw)
        self.assertEqual((c["source"], c["count"]), ("site", 980000))
        c = fixeddt.choose(None, fixeddt.DEFAULT, None, saved_fps=60, **kw)
        self.assertEqual((c["source"], c["count"]), ("site", 2352000))
        c = fixeddt.choose(None, fixeddt.DEFAULT, None, site_fps=137.5, **kw)
        self.assertEqual(c["count"], fixeddt.count_for_rate(137.5), "as the site simulates, not snapped")
        c = fixeddt.choose(None, fixeddt.DEFAULT, None, **kw)
        self.assertEqual(c["source"], "stored", "the helper's own only when the site has none")
        self.assertIsNone(fixeddt.mismatch(144, 144))
        self.assertIsNone(fixeddt.mismatch(143, 144))
        self.assertIsNone(fixeddt.mismatch(144, None))
        self.assertIn("240", fixeddt.mismatch(144, 240))


class FixedDtBase(AgentBase, st.Base):
    """The pretend game PC through the pretend agent, aim127's launch, no stored frame rate or registry settings."""
    X, ANG = st.HarvestTests.X, st.HarvestTests.ANG
    save_src = st.PINNED_SAVE   # a fixed town where aim127's launch draws white
    hplan = st.HarvestTests.hplan
    DT = 0.0041625

    def setUp(self):
        super().setUp()
        self.X = st.HarvestTests.white_launch_x(self.fake.meta())
        if self.X is None:
            self.skipTest("no white launch at aim127's angle in this town")
        self.agent = self.game.host.server
        for p in (mock.patch("helper.framerate.load", return_value=None),   # this PC's own stored rate: not in a test
                  mock.patch("helper.framerate.read_settings", return_value=None),
                  mock.patch.object(fixeddt, "MEASURE_SECS", 0.05)):
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def trace_at(hz, n=300):
        """A short memory trace's text at hz (D lines: the frame reader), a little jitter."""
        import random
        rnd = random.Random(2)
        t, out = 100.0, []
        for k in range(n):
            d = 1 / hz * (1 + rnd.uniform(-0.004, 0.004))
            out.append(f"D,{k * 4},{t!r},{d!r},0.0166667")
            t += d
        return "\n".join(out) + "\n"

    def harvest(self, **opts):
        opts.setdefault("record", False)
        return self.run_job(self.game.start_harvest(self.hplan(), opts, fixed_dt=self.DT))


class FixedDtHarvestTests(FixedDtBase):
    """The harvest job with --fixed-dt through the pretend agent: set just before the launch click, restored after the
    summary and on every failure."""

    def click_index(self):
        ev = self.fake.events
        return next(i for i, e in enumerate(ev) if isinstance(e, tuple) and e[:2] == ("step", "click_here"))

    def test_set_before_the_click_restored_after_the_summary(self):
        j = self.harvest(mem_trace=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        ev = self.fake.events
        self.assertLess(ev.index("capture_dt set"), self.click_index(), "set before the launch click")
        self.assertEqual(self.agent.cap_events, [("set", 587412), ("restore", "asked")])
        self.assertEqual(self.agent.cap["count"], 0, "back to 0")
        r = j["result"]["fixed_dt"]
        self.assertEqual((r["count"], r["dt"], r["restored"]), (587412, fixeddt.f32(self.DT), True))
        self.assertEqual(r["before"]["count"], 0)
        self.assertEqual(r["after_set"]["count"], 587412)
        self.assertEqual(r["after_restore"]["count"], 0)
        self.assertIn("trace_dt_histogram", r)
        log = "\n".join(j["log"])
        for s in ("agent: wrote count 587412", "agent: read back count 587412", "agent: restore (asked): wrote count 0",
                  "fixed frame time restored: read back count 0"):
            self.assertIn(s, log)
        names = [s["name"] for s in j["steps"]]
        self.assertLess(names.index("fixed frame time"), names.index("launch"))
        # the restore came before the summary step's own end: the next op after it is not another harvest click
        ops = self.agent.ops
        self.assertLess(ops.index("capture_dt"), len(ops) - 1)

    def test_not_zero_before_refuses_and_does_not_launch(self):
        self.agent.cap = {"count": 1234, "num": fixeddt.RATE, "den": 1}
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "fixed frame time"), json.dumps(j["steps"]))
        self.assertIn("is not 0", j["steps"][-1]["detail"])
        self.assertIsNone(self.fake.launched_aim)
        self.assertEqual(self.agent.cap["count"], 1234, "nothing written")
        self.assertEqual(self.agent.cap_events, [])

    def test_signature_refusal(self):
        for matches in (0, 2):
            self.agent.cap_matches = matches
            j = self.harvest()
            self.assertEqual((j["status"], self.failed_at(j)), ("failed", "fixed frame time"))
            self.assertIn("a game update?", j["steps"][-1]["detail"])
            self.assertIsNone(self.fake.launched_aim)
            self.assertEqual(self.agent.cap, {"count": 0, "num": 0, "den": 0})
            self.fake.screen = "town"

    def test_time_scale_refusal(self):
        self.agent.cap_scale = 2.0
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "fixed frame time"))
        self.assertEqual(self.agent.cap_events, [])

    def test_click_not_sent_restores(self):
        self.fake.move_before_click = True
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "launch"))
        self.assertEqual(self.agent.cap_events, [("set", 587412), ("restore", "asked")])
        self.assertEqual(self.agent.cap["count"], 0)

    def test_summary_failure_restores(self):
        self.fake.after_launch = "unknown"
        j = self.harvest()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "summary"), json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 587412), ("restore", "asked")])
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertTrue(j["result"]["fixed_dt"]["restored"])

    def test_restore_fails_then_the_agent_restores_at_exit(self):
        self.agent.cap_restore_fails = True
        j = self.harvest()
        # the job goes on to the end (the save after the harvest is read) but ends failed: the restore is a failed step
        self.assertEqual(j["status"], "failed", json.dumps(j["steps"], indent=1))
        self.assertIn("save after the harvest", [s["name"] for s in j["steps"] if s["ok"]])
        self.assertTrue(any("FIXED FRAME TIME NOT RESTORED" in ln for ln in j["log"]), j["log"][-5:])
        self.assertFalse(j["result"]["fixed_dt"]["restored"])
        self.assertIn({"name": "fixed frame time restored", "ok": False},
                      [{k: s[k] for k in ("name", "ok")} for s in j["steps"]], "the job says so in its steps")
        self.assertEqual(self.agent.cap["count"], 587412, "still set while the agent runs")
        self.game.host.close()   # the agent's Cleanup on its way out
        self.agent.join(5)
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertEqual(self.agent.cap_events[-1], ("restore", "agent exit"))

    def test_switched_off_nothing_is_asked(self):
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fixed_frame": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("capture_dt", self.agent.ops)
        # the website's old switch (config fixed_frame) no longer turns it off: without it the harvest is not exact
        self.game.cfg["fixed_frame"] = False
        self.fake.screen = "town"
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 144}))
        self.assertIn("capture_dt", self.agent.ops)
        self.assertEqual(j["result"]["fixed_dt"]["source"], "site")

    def test_default_on_at_the_sites_rate(self):
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 144}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 980000), ("restore", "asked")])
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertEqual(j["result"]["fixed_dt"]["source"], "site")
        # 144 fps asked by hand: run as asked, with a note that its launch gap is exact only for ~4.6 h of session
        self.assertIn("144 fps is exact only for the first 4.6 hours", j["result"]["fixed_dt_choice"]["mismatch"])
        self.fake.screen = "town"
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 172}))
        self.assertIsNone(j["result"]["fixed_dt_choice"]["mismatch"])   # an exact rate: nothing to say

    def test_fast_harvest_from_the_setting_and_the_request(self):
        self.game.cfg["fast_harvest"] = True
        self.game.cfg["write_aim"] = True   # the quick launch (the screen's aim sets the Fast harvest's twice: below)
        self.game.cfg["site_fps"] = 144.0
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 5644800), ("restore", "asked")])
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertEqual(j["result"]["fixed_dt_choice"]["source"], "fast")
        # the request's own switch wins over the setting, either way
        self.agent.cap_events.clear()
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fast": False, "fps": 144}))
        self.assertEqual(self.agent.cap_events[0], ("set", 980000))
        self.game.cfg["fast_harvest"] = False
        self.agent.cap_events.clear()
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fast": True}))
        self.assertEqual(self.agent.cap_events[0], ("set", 5644800))
        from .jobs import save_layout
        with self.assertRaises(save_layout.SaveError):
            self.game.start_harvest(self.hplan(), {"fast": "yes"})

    def test_fast_harvest_set_before_harvest_mode(self):
        """The Fast harvest's frame time goes on in the town, before the Harvest click (harvest mode's opening runs at
        it too), is not set again at the launch, and is restored once after the summary."""
        self.game.cfg["fast_harvest"] = True
        self.game.cfg["write_aim"] = True   # the default: the quick launch
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 5644800), ("restore", "asked")])
        self.assertEqual(self.agent.cap_screens, ["town"], "set before the Harvest click")
        self.assertEqual(self.agent.cap["count"], 0)
        r = j["result"]["fixed_dt"]
        self.assertTrue(r["early"])
        self.assertTrue(r["restored"])
        names = [s["name"] for s in j["steps"]]
        self.assertLess(names.index("fixed frame time"), names.index("harvest mode"))
        self.assertEqual(names.count("fixed frame time"), 1)
        self.assertEqual(names.count("frame time chosen"), 1)
        self.assertLess(self.fake.events.index("capture_dt set"), self.fake.events.index("aim_write launch"))
        self.assertTrue(j["result"]["aim_read"]["quick"])

    def test_fast_harvest_screen_aim_restores_then_sets_before_the_click(self):
        """Without the quick launch the screen's aim takes many seconds: the game's own frame times while it reads, the
        same value set again just before the click."""
        self.game.cfg["fast_harvest"] = True
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "quick": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 5644800), ("restore", "asked"), ("set", 5644800),
                                                 ("restore", "asked")])
        self.assertEqual(self.agent.cap_screens, ["town", "harvest"])
        r = j["result"]["fixed_dt"]
        self.assertEqual((r["early"], r["count"], r["restored"]), (False, 5644800, True))
        self.assertIn("set again before the click", r["early_note"])
        self.assertLess(self.fake.events.index("capture_dt set"), self.click_index())
        self.assertEqual(self.agent.cap["count"], 0)

    def test_fast_harvest_stop_in_harvest_mode_restores(self):
        self.game.cfg["fast_harvest"] = True
        self.fake.harvest_click = 1000   # harvest mode never shows
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "harvest mode"), json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 5644800), ("restore", "asked")])
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertIsNone(self.fake.launched_aim)

    def test_fast_harvest_restore_lost_before_the_screen_aim_is_not_launched(self):
        from . import harvest
        self.game.cfg["fast_harvest"] = True
        real = harvest._fixed_dt_restore
        calls = []

        def lost_once(game, job):
            calls.append(1)
            if len(calls) == 1:   # the write went through, its answer was lost
                fixeddt.restore(game.host)
                job.result.setdefault("fixed_dt", {})["restored"] = False
                return
            real(game, job)
        with mock.patch.object(harvest, "_fixed_dt_restore", side_effect=lost_once):
            j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "quick": False}))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "fixed frame time"), json.dumps(j["steps"], indent=1))
        self.assertIsNone(self.fake.launched_aim)
        self.assertEqual(self.agent.cap["count"], 0)

    def test_not_fast_or_an_override_or_a_dry_run_is_not_early(self):
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 144}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_screens, ["harvest"], "the default path: just before the launch")
        self.game.cfg["fast_harvest"] = True
        self.fake.screen = "town"
        self.agent.cap_screens.clear()
        j = self.harvest()   # --fixed-dt SECS wins over the Fast harvest: set at the launch, as before
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual((self.agent.cap_events[-2], self.agent.cap_screens), (("set", 587412), ["harvest"]))
        self.fake.screen = "town"
        self.agent.cap_events.clear()
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "dry_run": True}))
        self.assertEqual(self.agent.cap_events, [], "a dry run never launches: nothing set")

    def test_the_kept_site_rate_is_not_used(self):
        """The website no longer sends a rate (4 Dec: the helper picks it): one an older site kept in the config is not
        used; the helper's own pick (the monitor's refresh rate, as its exact rate) is."""
        self.game.cfg["site_fps"] = 144.0
        with mock.patch("helper.framerate.read_settings", return_value={"vsync": 1, "native_num": 240, "native_den": 1}):
            j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        c = j["result"]["fixed_dt_choice"]
        self.assertEqual((c["source"], c["hz"]), ("refresh", 172.0))
        self.assertEqual(self.agent.cap_events[0], ("set", fixeddt.count_for_rate(172)))

    def test_a_rate_far_above_the_pcs_is_not_used_and_the_wait_grows(self):
        with mock.patch.object(fixeddt, "own_rate", return_value=60):
            j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 360}))
            self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
            self.assertEqual(self.agent.cap_events, [])
            self.assertIn("360", j["result"]["fixed_dt_skipped"])
            self.fake.screen = "town"
            j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 180}))
        self.assertEqual(j["result"]["fixed_dt"]["hold_secs"], 150 * 3 + 120)

    def test_remote_mode_harvests_through_an_ssh_agent(self):
        h = self.game.host
        self.game.host = self.fake
        self.fake.mode, was = "remote", self.fake.mode
        self.addCleanup(setattr, self.fake, "mode", was)
        self.assertFalse(self.game.fixed_frame()["available"])
        self.game.remote_agent = lambda: h
        self.assertTrue(self.game.fixed_frame()["available"])
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 144}))
        self.game.host = h
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 980000), ("restore", "asked")])

    def test_default_unconfirmed_code_is_not_written_and_the_harvest_goes_on(self):
        for set_up in ({"cap_matches": 0}, {"cap_matches": 2}, {"cap_matches": 1, "cap_scale": 2.0}):
            for k, v in set_up.items():
                setattr(self.agent, k, v)
            self.fake.screen = "town"
            j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 144}))
            self.assertNotEqual(self.failed_at(j) if j["status"] == "failed" else None, "fixed frame time")
            self.assertEqual(self.agent.cap_events, [], "nothing written")
            self.assertEqual(self.agent.cap["count"], 0)
            self.assertNotIn("fixed_dt", j["result"])
            self.assertNotIn("fixed_dt_choice", j["result"])
            self.assertTrue(j["result"]["fixed_dt_skipped"])

    def test_default_not_zero_before_is_not_launched(self):
        self.agent.cap = {"count": 1234, "num": fixeddt.RATE, "den": 1}
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 144}))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "fixed frame time"))
        self.assertIsNone(self.fake.launched_aim)
        self.assertEqual((self.agent.cap["count"], self.agent.cap_events), (1234, []))

    def test_default_with_no_rate_known_goes_on(self):
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [])
        self.assertIn("not known", j["result"]["fixed_dt_skipped"])

    def test_default_restores_on_a_failed_summary_and_at_the_agents_exit(self):
        self.fake.after_launch = "unknown"
        self.agent.cap_restore_fails = True
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "fps": 144}))
        self.assertEqual((j["status"], self.agent.cap["count"]), ("failed", 980000))
        self.game.host.close()
        self.agent.join(5)
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertEqual(self.agent.cap_events[-1], ("restore", "agent exit"))

    def test_players_own_pc(self):
        """A player's own PC (on_screen's local agent, player True): set and restored; still no memory trace."""
        h = self.game.host
        h.player = True
        self.game.host = self.fake
        self.fake.mode, was = "local", self.fake.mode
        self.addCleanup(setattr, self.fake, "mode", was)
        self.game.local_agent = lambda: h
        with mock.patch("helper.config.FROZEN", True):
            j = self.run_job(self.game.start_harvest(self.hplan(), {"fps": 165, "mem_trace": True}))
        self.game.host = h  # closed by the job; tearDown closes it again (nothing to do)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(self.agent.cap_events, [("set", 855273), ("restore", "asked")])
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertNotIn("mem_trace_start", self.agent.ops)

    def test_the_sites_setting(self):
        st_ = self.game.fixed_frame()
        self.assertEqual((st_["available"], st_["on"], st_["fps"]), (True, True, None))
        # not a switch any more, and the rate is the helper's own pick: an older site's values are kept, not used
        self.assertIsNone(self.game.set_fixed_frame({"fps": 144})["fps"])
        st2 = self.game.set_fixed_frame({"on": False})
        self.assertEqual({k: st2[k] for k in ("available", "on", "fps", "fast", "fast_hz")},
                         {"available": True, "on": True, "fps": None, "fast": False, "fast_hz": 25})
        self.assertIn("rate", st2)
        self.assertIn("held_fps", st2)
        with mock.patch("helper.framerate.read_settings", return_value={"vsync": 1, "native_num": 240, "native_den": 1}):
            self.game._frame_settings = None
            r = self.game.fixed_frame()["rate"]
        self.assertEqual((r["fps"], r["refresh_hz"], r["source"]), (172.0, 240, "refresh"))
        self.assertEqual(r["safe_secs"], 32768.0)
        self.assertFalse(st_["fast"], "the Fast harvest is off by default")
        self.assertTrue(self.game.set_fixed_frame({"fast": True})["fast"])
        self.assertTrue(self.game.cfg["fast_harvest"])
        self.assertFalse(self.game.set_fixed_frame({"fast": False})["fast"])
        from .jobs import save_layout
        for bad in ({}, {"on": 1}, {"fps": 5}, {"fps": "x"}, {"fast": 1}, {"fast": "on"}):
            with self.assertRaises(save_layout.SaveError, msg=bad):
                self.game.set_fixed_frame(bad)

    def test_auto_measures_the_pc_and_snaps(self):
        """--fixed-dt (auto), the monitor's rate unknown: the PC's own rate measured before the trace and the set,
        snapped to 165 Hz, and its exact rate (129 fps) used; the forecast's frame options are that dt."""
        from . import harvest
        self.agent.measure_trace = self.trace_at(164.9)
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "mem_trace": True}, fixed_dt="auto"))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        ev = self.fake.events
        self.assertLess(ev.index("measured"), ev.index("capture_dt set"))
        c = j["result"]["fixed_dt_choice"]
        n129 = fixeddt.count_for_rate(129)
        self.assertEqual((c["source"], c["count"], c["hz"]), ("measured", n129, 129.0))
        self.assertEqual(self.agent.cap_events[0], ("set", n129))
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertEqual(j["result"]["fixed_dt"]["dt"], fixeddt.dt_of_count(n129))

        class J:
            result = {"fixed_dt": j["result"]["fixed_dt"]}
        self.assertEqual(harvest.forecast_frames(J()), {"frame_dt": fixeddt.dt_of_count(n129),
                                                        "fps": 1 / fixeddt.dt_of_count(n129), "frame_jitter": 0.0,
                                                        "frame_double": 0.0, "frame_triple": 0.0})

    def test_fixed_trace_is_not_stored_as_the_frame_rate(self):
        with mock.patch("helper.framerate.record") as rec:
            j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "mem_trace": True},
                                                     fixed_dt=0.0041625))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        rec.assert_not_called()
        with mock.patch("helper.framerate.record", return_value=None) as rec:
            self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "mem_trace": True}))
        rec.assert_called_once()   # an ordinary harvest's trace still is

    def test_never_measures_with_the_capture_on(self):
        """A value left set (an agent killed before its cleanup): every frame would read that dt, so no measurement;
        nothing stored and no refresh known here, so the job stops before the launch."""
        self.agent.cap.update(count=587412, num=fixeddt.RATE, den=1)
        self.agent.measure_trace = self.trace_at(240)
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}, fixed_dt="auto"))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "fixed frame time"), json.dumps(j["steps"]))
        self.assertNotIn("measured", self.fake.events)
        self.assertIsNone(self.fake.launched_aim)
        self.assertEqual(self.agent.cap_events, [])

    def test_auto_unknown_refuses(self):
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}, fixed_dt="auto"))
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "fixed frame time"), json.dumps(j["steps"]))
        self.assertIsNone(self.fake.launched_aim)
        self.assertEqual(self.agent.cap_events, [])

    def test_plan_frame_dt_wins_over_a_measurement(self):
        self.agent.measure_trace = self.trace_at(240)
        p = dict(self.hplan(), frame_dt=fixeddt.dt_of_count(980000))   # the plan was scored at 144 Hz
        j = self.run_job(self.game.start_harvest(p, {"record": False}, fixed_dt="auto"))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual(j["result"]["fixed_dt_choice"]["source"], "plan")
        self.assertEqual(self.agent.cap_events[0], ("set", 980000))
        self.assertNotIn("measured", self.fake.events)

    def test_cli_force_restore(self):
        a = self.agent
        a.cap = {"count": 587412, "num": fixeddt.RATE, "den": 1}   # left by a killed agent
        r = fixeddt.restore(self.game.host, force=True)
        self.assertTrue(r["restored"])
        self.assertEqual(a.cap["count"], 0)
        self.assertEqual(fixeddt.restore(self.game.host, force=True).get("note"), "already 0")


class FixedDtNowTests(FixedDtBase):
    """The one command with --search: the frame time is measured while the game still runs (before the pause-menu
    save and the quit), the search gets it (--frame-dt), and the harvest sets the plan's dt."""

    def test_search_scores_at_the_measured_frame_time(self):
        from . import harvest, now
        self.agent.measure_trace = self.trace_at(143.8)
        seen = {}
        nplan = dict(self.hplan(), **self.plan)

        import subprocess
        real_run = subprocess.run

        def fake_search(cmd, *a, **kw):
            if not any(str(x).endswith("layout_now.py") for x in cmd):
                return real_run(cmd, *a, **kw)   # the job's other tools (the preview check, the save decoder)
            seen["cmd"] = cmd
            d = cmd[cmd.index("--dir") + 1]
            dt = float(cmd[cmd.index("--frame-dt") + 1])
            with open(os.path.join(d, "plan.json"), "w") as f:
                json.dump(dict(nplan, frame_dt=dt), f)   # layout.py writes the dt it scored at into the plan

            class R:
                returncode = 0
            return R()
        o = harvest.with_fixed_dt(harvest.options({"record": False, "apply_layout": True, "launch_if_closed": True}),
                                  "auto")
        with mock.patch("helper.now.subprocess.run", side_effect=fake_search):
            job = self.game.start("now", lambda j: now.run(self.game, j, None, o, {"seconds": 1}), {})
            j = self.run_job(job)
        sc = (j.get("result") or {}).get("save_copy")
        if sc:  # data/now/<ts>/ made by the job: removed again
            import shutil
            shutil.rmtree(os.path.dirname(os.path.join(st.ROOT, sc)), ignore_errors=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        n129 = fixeddt.count_for_rate(129)   # 143.8 measured: 144 Hz, whose exact rate is 129
        dt = fixeddt.dt_of_count(n129)
        self.assertEqual(float(seen["cmd"][seen["cmd"].index("--frame-dt") + 1]), dt, "the search scores at 129 fps")
        names = [s["name"] for s in j["steps"]]
        self.assertLess(names.index("frame time chosen"), names.index("quit the game"), "measured while it ran")
        self.assertEqual(j["result"]["fixed_dt_choice"]["source"], "measured")
        self.assertEqual(self.agent.cap_events[0], ("set", n129))
        self.assertEqual(j["result"]["fixed_dt"]["dt"], dt)
        self.assertEqual(self.agent.cap["count"], 0)


if __name__ == "__main__":
    unittest.main()


class HeldRateTests(unittest.TestCase):
    """The frame rate the game holds through a harvest's flight (framerate.held_of / held, fixeddt source "held"):
    13:56 4 Dec held ~181 fps at a 1/240 s fixed frame, so 48.3 s of game time took 64.1 s."""

    @staticmethod
    def flight(fps, dt=1 / 240, secs=60.0, state=5):
        """A parsed trace's frames: the game held fps real frames a second, each advancing dt of game time."""
        n = int(secs * fps)
        return {"frames": [{"ms": 1000.0 * k / fps, "t": 17.0 + k * dt, "state": state} for k in range(n)]}

    def test_held_of(self):
        from . import framerate
        m = framerate.held_of(self.flight(181.0), 1 / 240)
        self.assertAlmostEqual(m["fps"], 181.0, delta=0.05)
        self.assertAlmostEqual(m["ratio"], 181.0 / 240, delta=1e-3)
        self.assertIsNone(framerate.held_of(self.flight(181.0, state=4), 1 / 240), "no flight frames")
        self.assertIsNone(framerate.held_of(self.flight(181.0, secs=3.0), 1 / 240), "too short")
        # at the held rate the flight's game time is its real time
        m = framerate.held_of(self.flight(181.0, dt=1 / 181.0), 1 / 181.0)
        self.assertAlmostEqual(m["ratio"], 1.0, delta=1e-3)

    def test_record_and_median(self):
        from . import framerate
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "held-rate.json")
            self.assertIsNone(framerate.held(p))
            for k, fps in enumerate((219.0, 218.0, 220.5, 181.2, 183.0, 185.0)):
                framerate.record_held({"fps": fps}, f"job {k}", path=p, now=1000 + k)
            self.assertEqual(len(framerate.load_held(p)), framerate.HELD_KEEP)
            h = framerate.held(p, now=1010)
            self.assertEqual((h["fps"], h["n"]), (183.0, 3))   # the median of the last three
            self.assertIsNone(framerate.held(p, now=1010 + framerate.HELD_MAX_AGE_SECS))

    def test_held_rate_is_information_only(self):
        """Since 4 Dec 17:1x the held rate never chooses the frame time (it drifted 187-240 between harvests)."""
        h = {"fps": 181.2, "n": 3}
        c = fixeddt.choose(None, held=h, stored={"fps": 239.9, "measured_at": 9e12}, measure_now=False)
        self.assertEqual((c["source"], c["hz"]), ("stored", 172.0))   # 240 stored -> its exact rate
        self.assertEqual(fixeddt.choose(None, plan_dt=1 / 240, held=h)["source"], "plan")   # a plan's dt decides
        self.assertEqual(fixeddt.choose(None, site_fps=240, held=h)["source"], "site")


class HeldRateHarvestTests(FixedDtBase):
    def test_harvest_keeps_the_held_rate_as_information(self):
        """The monitor's refresh rate (as its exact rate) chooses the frame time, not the held rate; the flight's own held
        rate still goes into the result and the store."""
        from . import framerate, harvest
        with mock.patch("helper.framerate.held", return_value={"fps": 181.2, "n": 3, "flights": []}), \
                mock.patch("helper.framerate.read_settings", return_value={"vsync": 1, "native_num": 240, "native_den": 1}):
            j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}, fixed_dt="auto"))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        c = j["result"]["fixed_dt_choice"]
        self.assertEqual((c["source"], c["count"]), ("refresh", fixeddt.count_for_rate(172)))
        self.assertEqual(self.agent.cap_events[0], ("set", fixeddt.count_for_rate(172)))

        class J:
            id = "t1"
            result = {"fixed_dt": {"dt": 1 / 181.2}}

            def log(self, s):
                pass
        harvest._held_rate(J(), HeldRateTests.flight(181.2, dt=1 / 181.2))
        self.assertAlmostEqual(J.result["fixed_dt"]["held"]["ratio"], 1.0, delta=1e-3)
        self.assertEqual(framerate.load_held()[-1]["what"], "harvest job t1")   # the test's own store (selftest.Base)
