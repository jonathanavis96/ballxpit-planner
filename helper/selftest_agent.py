"""Selftest of the job agent's client and the one command (python3 -m helper selftest runs these too).

The apply and harvest suites run again through FakeAgentHost: the same pretend game PC, reached through the agent's
wire protocol (helper/fakeagent.py), so every job path that uses the agent (local waits, the recorder, one
connection) is checked against the same expectations. The C# agent itself is checked live with
`python3 -m helper agent-check` (read-only)."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from . import selftest as st
from .agent import AgentHost, Conn, pack, read_msg
from .fakeagent import FakeAgent, FakeAgentHost
from .host import HostError


class AgentBase:
    def setUp(self):
        super().setUp()
        self.game.host = FakeAgentHost(self.fake)

    def tearDown(self):
        try:
            self.game.host.close()
        finally:
            super().tearDown()


class AgentApplyTests(AgentBase, st.ApplyTests):
    """Every apply/restore test, through the agent."""

    def test_restore_fails_part_way(self):
        """As the base test, with its failing write on the agent's host: through the agent the job uses the host's own
        write_file_atomic (the base test only uses self.fake for that patch)."""
        fake, self.fake = self.fake, self.game.host
        try:
            st.ApplyTests.test_restore_fails_part_way(self)
        finally:
            self.fake = fake


class AgentHarvestTests(AgentBase, st.HarvestTests):
    """Every harvest test, through the agent (the summary found by wait_cool, the save by wait_change)."""

    def test_agent_paths_used(self):
        j = self.harvest()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        ops = self.game.host.server.ops
        for op in ("menu_continue", "wait_text", "wait_cool", "wait_change", "steps"):
            self.assertIn(op, ops)
        self.assertIn("agent_calls", j["result"])
        self.assertTrue(all("secs" in s and "at" in s for s in j["steps"]), "every step is timed")
        self.assertEqual([t["step"] for t in j["result"]["timings"]], [s["name"] for s in j["steps"]])

    def test_recording_through_the_agent(self):
        j = self.harvest(record=True, trim=False)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("rec_start", self.fake.events)
        self.assertIn("rec_stop", self.fake.events)
        # started once harvest mode was open, before the launch click; stopped when the summary showed
        ev = [e if isinstance(e, str) else e[1] for e in self.fake.events]
        self.assertLess(ev.index("rec_start"), ev.index("click_here"))

    def test_recording_stopped_when_the_job_fails(self):
        j = self.harvest(self.hplan(ang=self.ANG + 2.0), record=True)
        self.assertEqual(j["status"], "failed")
        self.assertIn("rec_stop", self.fake.events)
        self.assertFalse(os.path.exists(self.game.host.server.recording), "the stray recording is deleted")


class NowTests(AgentBase, st.Base):
    """The one command (helper/now.py) with a given plan, the game open or closed. The town is pinned
    (st.PINNED_SAVE): the plan launches from aim127's x and angle, which the newest backup's town may draw red."""
    X, ANG = st.HarvestTests.X, st.HarvestTests.ANG
    save_src = st.PINNED_SAVE

    def nplan(self):
        """The launch of the harvest fixtures plus st.Base's free move (one building moved)."""
        p = st.HarvestTests.hplan(self)
        p.update(self.plan)
        return p

    def now(self, plan=None, **opts):
        from . import harvest, now
        o = harvest.options(dict({"record": False, "apply_layout": True, "launch_if_closed": True}, **opts))
        job = self.game.start("now", lambda j: now.run(self.game, j, plan or self.nplan(), o), {})
        return self.run_job(job)

    def test_game_open(self):
        j = self.now()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[:4], ["game window", "save through the pause menu", "quit the game", "copy the save"])
        self.assertIn("launch", names)
        self.assertEqual(names[-1], "save after the harvest")
        self.assertIn("forecast_vs_actual", j["result"])
        # the copy is the save the game wrote on the way out (the pause-menu save), not an older one
        self.assertTrue(os.path.exists(os.path.join(st.ROOT, j["result"]["save_copy"])))

    def test_game_closed(self):
        self.fake.running = False
        j = self.now()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        names = [s["name"] for s in j["steps"]]
        self.assertEqual(names[:2], ["game window", "copy the save"])
        self.assertNotIn("save through the pause menu", names)
        self.assertIn("launch the game", names)

    def test_plan_already_in_the_save_game_closed(self):
        """Nothing to write and the game closed: it is started (launch_if_closed), never saved/closed again."""
        self.fake.running = False
        self.now(dry_run=True)
        self.fake.events.clear()
        self.fake.running = False
        j = self.now(dry_run=True)
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertIn("nothing to write", " ".join(s["detail"] for s in j["steps"]))
        self.assertIn("launch", self.fake.events)
        self.assertNotIn("quit", self.fake.events)

    def test_window_off_the_game_monitor_stops(self):
        self.fake.window_rect = [2700, 0, 1600, 900]
        j = self.now()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "game window"))
        self.assertNotIn("quit", self.fake.events)
        self.assertEqual([e for e in self.fake.events if isinstance(e, tuple)], [], "nothing pressed")

    def tearDown(self):
        for r in (getattr(self, "_copies", None) or []):
            shutil.rmtree(r, ignore_errors=True)
        super().tearDown()

    def run_job(self, job):
        j = super().run_job(job)
        sc = j.get("result", {}).get("save_copy")
        if sc:  # data/now/<ts>/ made by the test: removed again
            self._copies = getattr(self, "_copies", []) + [os.path.dirname(os.path.join(st.ROOT, sc))]
        return j


class NowWithoutAgentTests(NowTests):
    """The one command on the old one-ssh-per-call path (--no-agent, or local mode): the same window check."""

    def setUp(self):
        st.Base.setUp(self)  # FakeHost itself, no agent

    def tearDown(self):
        for r in (getattr(self, "_copies", None) or []):
            shutil.rmtree(r, ignore_errors=True)
        st.Base.tearDown(self)

    def test_game_open(self):
        j = self.now()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([s["name"] for s in j["steps"]][:3], ["game window", "save through the pause menu",
                                                                "quit the game"])

    test_game_closed = test_plan_already_in_the_save_game_closed = None


class WireTests(unittest.TestCase):
    def test_pack_and_read(self):
        b = pack({"op": "x", "id": 1}, b"\x00\x01\xff") + pack({"op": "y"})
        f = io.BytesIO(b)
        self.assertEqual(read_msg(f), ({"op": "x", "id": 1}, b"\x00\x01\xff"))
        self.assertEqual(read_msg(f), ({"op": "y"}, b""))
        self.assertIsNone(read_msg(f))

    def test_wrong_token_refused(self):
        fake = st.FakeHost(st.find_save_src(), running=False)
        try:
            srv = FakeAgent(fake, token="right")
            with self.assertRaises(HostError):
                AgentHost("fake", "w", conn=srv.conn(), token="wrong")
        finally:
            shutil.rmtree(fake.root, ignore_errors=True)

    def test_writes_outside_the_profile_refused_before_sending(self):
        fake = st.FakeHost(st.find_save_src(), running=False)
        try:
            h = FakeAgentHost(fake)
            n = len(h.server.ops)
            for fn in (lambda: h.write_file("/etc/x", b"1"), lambda: h.remove("/tmp/x"),
                       lambda: h.makedirs("/tmp/y"), lambda: h.replace(fake.meta(), "/tmp/z")):
                with self.assertRaises(HostError):
                    fn()
            self.assertEqual(len(h.server.ops), n, "nothing sent")
            h.close()
        finally:
            shutil.rmtree(fake.root, ignore_errors=True)

    def test_large_file_in_chunks(self):
        from . import agent
        fake = st.FakeHost(st.find_save_src(), running=False)
        old = agent.READ_CHUNK
        agent.READ_CHUNK = 1000
        try:
            h = FakeAgentHost(fake)
            data = open(fake.meta(), "rb").read()
            self.assertEqual(h.read_file(fake.meta()), data)
            self.assertGreater(h.server.ops.count("read"), 2)
            h.close()
        finally:
            agent.READ_CHUNK = old
            shutil.rmtree(fake.root, ignore_errors=True)

    def test_connection_end_is_an_error_not_a_hang(self):
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        c = Conn(os.fdopen(r2, "rb", 0), os.fdopen(w1, "wb", 0))
        os.close(w2)  # the agent side goes away
        with self.assertRaises(HostError):
            c.call("now", timeout=5)
        os.close(r1)


class RecordingTests(unittest.TestCase):
    def test_window_from_times(self):
        from .recording import window_from_times
        self.assertEqual(window_from_times(1_000_000, 1_010_000, 1_040_000), (9.0, 41.0))
        self.assertEqual(window_from_times(1_000_000, 1_000_500, 1_040_000), (0.0, 41.0))
        self.assertIsNone(window_from_times(None, 1, 2))
        self.assertIsNone(window_from_times(1_000_000, 1_040_000, 1_010_000))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
    def test_trim_and_freezedetect(self):
        """A pretend recording: 3 s still, 4 s moving (the harvest), 3 s still. freezedetect finds the launch and
        the end; the stream copy keeps [launch - 1, end + 1] to within one keyframe (0.5 s)."""
        from . import recording
        d = tempfile.mkdtemp(prefix="bxp-rec-")
        try:
            src = os.path.join(d, "rec.mp4")
            f = ("color=c=gray:s=320x240:r=30:d=3[a];testsrc=s=320x240:r=30:d=4[b];"
                 "color=c=gray:s=320x240:r=30:d=3[c];[a][b][c]concat=n=3:v=1:a=0[v]")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-filter_complex", f, "-map", "[v]", "-c:v",
                            "libx264", "-g", "15", "-pix_fmt", "yuv420p", src], check=True, timeout=120)
            w = recording.window_from_freeze(src)
            self.assertIsNotNone(w)
            self.assertAlmostEqual(w[0], 2.0, delta=0.2)
            self.assertAlmostEqual(w[1], 8.0, delta=0.2)
            dst = recording.trim(src, os.path.join(d, "t.mp4"), *w)
            self.assertAlmostEqual(recording.duration(dst), w[1] - w[0], delta=0.6)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class CliTests(unittest.TestCase):
    def test_options_before_or_after_the_plan(self):
        import argparse
        from . import __main__ as m
        seen = []
        real = m.run_harvest_cli
        m.run_harvest_cli = lambda a: seen.append((a.cmd, a.plan, a.dry_run, a.no_record)) or 0
        try:
            for argv in (["harvest", "--dry-run", "p.json", "--no-record"], ["harvest", "p.json", "--dry-run",
                                                                              "--no-record"],
                         ["--dry-run", "--no-record", "harvest", "p.json"]):
                m.main(argv)
        finally:
            m.run_harvest_cli = real
        self.assertEqual(seen, [("harvest", "p.json", True, True)] * 3)
        self.assertTrue(argparse)
