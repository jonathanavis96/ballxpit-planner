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
        self.assertEqual((c["hz"], c["count"]), (round(fixeddt.RATE / 855273, 3), 855273))

    def test_choose_order(self):
        """--fixed-dt SECS > the plan's frame_dt > a measurement > the stored one (30 days) > the monitor's refresh."""
        import time
        stored = {"fps": 143.8, "measured_at": time.time() - 60, "what": "harvest job x"}
        settings = {"vsync": None, "native_num": 165, "native_den": 1, "monitor_hz": [165]}
        c = fixeddt.choose(None, 0.0041625, 1 / 144, stored=stored, settings=settings)
        self.assertEqual((c["source"], c["count"]), ("override", 587412))
        c = fixeddt.choose(None, "auto", 1 / 144, stored=stored, settings=settings)
        self.assertEqual((c["source"], c["count"]), ("plan", 980000))
        c = fixeddt.choose(None, "auto", None, stored=stored, settings=settings)
        self.assertEqual((c["source"], c["count"]), ("stored", 980000))
        old = dict(stored, measured_at=time.time() - 40 * 86400)
        c = fixeddt.choose(None, "auto", None, stored=old, settings=settings)
        self.assertEqual((c["source"], c["count"]), ("settings", 855273))
        self.assertIsNone(fixeddt.choose(None, "auto", None, stored={}, settings={}))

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


class RedDotsOverrideTests(unittest.TestCase):
    """BXP_AIM_RED_OK=1 lets check_few pass a few-dots preview with red dots on it (test path); off by default."""

    def test_red_dots_refuse_unless_overridden(self):
        import sys
        sys.path.insert(0, os.path.join(st.ROOT, "tools"))
        import harvest_aim
        det = {"ok": False, "few": [{"px": [1, 2], "off_tiles": 0.01, "along_tiles": 0.3, "leg": 0, "sigma_tiles": 0.03}],
               "few_red": 2, "few_red_px": [[3, 4], [5, 6]]}
        with mock.patch.dict(os.environ, {"BXP_AIM_RED_OK": ""}):
            ok, msg, _ = harvest_aim.check_few(det)
            self.assertFalse(ok)
            self.assertIn("never launch", msg)
        with mock.patch.dict(os.environ, {"BXP_AIM_RED_OK": "1"}):
            ok, msg, _ = harvest_aim.check_few(det)
            self.assertTrue(ok)
            self.assertIn("IGNORED", msg)


class AllowedTests(unittest.TestCase):
    class H:
        def __init__(self, agent=True, mode="remote", ssh_host="game-pc", calls=None):
            self.agent, self.mode, self.ssh_host, self.calls = agent, mode, ssh_host, calls

        def call(self, *a, **k):
            self.calls.append(a)

    def test_only_over_the_ssh_agent(self):
        self.assertIsNone(fixeddt.allowed(self.H()))
        self.assertIn("ssh", fixeddt.allowed(self.H(ssh_host=None)) or "")
        self.assertIn("ssh", fixeddt.allowed(self.H(mode="local")) or "")
        self.assertIn("agent", fixeddt.allowed(self.H(agent=False)) or "")
        with mock.patch("helper.config.FROZEN", True):
            self.assertIn("public helper", fixeddt.allowed(self.H()) or "")
        calls = []
        h = self.H(mode="local", calls=calls)
        with self.assertRaises(fixeddt.FixedDtError):
            fixeddt.engage(h, 587412, 600)
        self.assertEqual(calls, [], "nothing asked of the agent")

    def test_never_on_a_players_pc(self):
        from . import harvest
        from .agent import AgentHost
        self.assertIsNone(harvest.player_options({"fixed_dt": 0.0041625})["fixed_dt"])
        self.assertIn("capture_dt", AgentHost.PLAYER_REFUSED)

    def test_never_from_the_http_options(self):
        from . import harvest
        self.assertIsNone(harvest.options({"fixed_dt": 0.0041625})["fixed_dt"])
        self.assertEqual(harvest.with_fixed_dt(harvest.options({}), 0.0041625)["fixed_dt"], 0.0041625)
        self.assertIsNone(harvest.with_fixed_dt(harvest.options({}), None)["fixed_dt"])
        for o, v in (({}, 0.5), ({"dry_run": True}, 0.0041625), ({"mode": "keys"}, 0.0041625)):
            with self.assertRaises(harvest.save_layout.SaveError):
                harvest.with_fixed_dt(harvest.options(o), v)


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

    def test_without_the_option_nothing_is_asked(self):
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False}))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertNotIn("capture_dt", self.agent.ops)
        self.assertNotIn("fixed_dt", j["result"])

    def test_auto_measures_the_pc_and_snaps(self):
        """--fixed-dt (auto): the PC's own rate measured before the trace and the set, snapped to 165 Hz, count
        855273; the forecast's frame options are that dt."""
        from . import harvest
        self.agent.measure_trace = self.trace_at(164.9)
        j = self.run_job(self.game.start_harvest(self.hplan(), {"record": False, "mem_trace": True}, fixed_dt="auto"))
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        ev = self.fake.events
        self.assertLess(ev.index("measured"), ev.index("capture_dt set"))
        c = j["result"]["fixed_dt_choice"]
        self.assertEqual((c["source"], c["count"], c["hz"]), ("measured", 855273, round(fixeddt.RATE / 855273, 3)))
        self.assertEqual(self.agent.cap_events[0], ("set", 855273))
        self.assertEqual(self.agent.cap["count"], 0)
        self.assertEqual(j["result"]["fixed_dt"]["dt"], fixeddt.dt_of_count(855273))

        class J:
            result = {"fixed_dt": j["result"]["fixed_dt"]}
        self.assertEqual(harvest.forecast_frames(J()), {"frame_dt": fixeddt.dt_of_count(855273),
                                                        "fps": 1 / fixeddt.dt_of_count(855273), "frame_jitter": 0.0,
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
        dt = fixeddt.dt_of_count(980000)
        self.assertEqual(float(seen["cmd"][seen["cmd"].index("--frame-dt") + 1]), dt, "the search scores at 144 Hz")
        names = [s["name"] for s in j["steps"]]
        self.assertLess(names.index("frame time chosen"), names.index("quit the game"), "measured while it ran")
        self.assertEqual(j["result"]["fixed_dt_choice"]["source"], "measured")
        self.assertEqual(self.agent.cap_events[0], ("set", 980000))
        self.assertEqual(j["result"]["fixed_dt"]["dt"], dt)
        self.assertEqual(self.agent.cap["count"], 0)


if __name__ == "__main__":
    unittest.main()
