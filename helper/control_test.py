"""helper/control.py: the site's game controls (New layout + harvest, the auto-harvest switch, the harvest video, the
shared game lock), offline: python3 -m unittest helper.control_test"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from . import control

ORIGIN = "https://ballxpit.alldonesites.com"


class FakeGame:
    cfg = {"mode": "fake"}

    class host:
        mode = "fake"

    def __init__(self, jobs=None):
        self.jobs_dir = tempfile.gettempdir()
        self._jobs = jobs or {}

    def status(self):
        return {"version": "t", "mode": "fake", "game_running": False, "job": None}

    def job(self, jid):
        return self._jobs.get(jid)


class StubAuto:
    """The helper's auto-harvest (helper/autoharvest_player.py PlayerAutoHarvest) as the server and capabilities see
    it: unsupported(), status(), set(on)."""

    def __init__(self, why=None):
        self.why, self.on, self.status_calls = why, False, 0

    def unsupported(self):
        return self.why

    def status(self):
        self.status_calls += 1
        return {"on": self.on, "supported": self.why is None, "why_unsupported": self.why,
                "reason": "on" if self.on else "off", "detail": ""}

    def set(self, on):
        if on and self.why:
            raise ValueError(self.why)
        self.on = bool(on)
        return self.status()


class LocalGame(FakeGame):
    cfg = {"mode": "local"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-control-")
        self.addCleanup(shutil.rmtree, self.tmp, True)


class CapabilityTests(Base):
    def test_auto_harvest_offered_only_where_the_helpers_own_can_run(self):
        g = FakeGame()
        self.assertFalse(control.capabilities(g)["auto_harvest"])  # no g.auto at all
        g.auto = StubAuto("the auto-harvest runs only in the helper on the game PC (Windows)")
        self.assertFalse(control.capabilities(g)["auto_harvest"])
        g.auto = StubAuto()
        self.assertTrue(control.capabilities(g)["auto_harvest"])
        self.assertEqual(g.auto.status_calls, 0)  # cheap: /api/status never asks the auto-harvest for its status

    def test_no_auto_harvest_answers_404_to_the_switch(self):
        from .server import make_server
        srv = make_server(FakeGame(), "tok", port=0, quiet=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        r = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/autoharvest", method="POST",
                                   data=b'{"on": false}', headers={"X-Helper-Token": "tok", "Origin": ORIGIN,
                                                                   "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(r, timeout=10)
        self.assertEqual(e.exception.code, 404)

    def test_helper_server_imports_without_fcntl(self):  # the Windows helper (.exe) has no fcntl
        code = ("import sys; sys.modules['fcntl'] = None; import helper.server, helper.control as c; "
                "assert c.fcntl is None and c.SharedLock.default() is None; print('ok')")
        r = subprocess.run([sys.executable, "-c", code], cwd=control.ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "ok", r.stderr[-400:])


class ControlRecordingTests(Base):
    def test_only_files_in_recordings(self):
        rec = os.path.join(control.ROOT, "recordings")
        os.makedirs(rec, exist_ok=True)
        name = f"harvest-test-{os.getpid()}-trimmed.mp4"
        p = os.path.join(rec, name)
        with open(p, "wb") as f:
            f.write(b"x")
        self.addCleanup(os.remove, p)
        self.assertEqual(control.recording({"result": {"recording_trimmed": f"recordings/{name}"}}), os.path.realpath(p))
        self.assertIsNone(control.recording({"result": {"recording": "recordings/../helper/config.py"}}))
        self.assertIsNone(control.recording({"result": {"recording": "/etc/passwd"}}))
        self.assertIsNone(control.recording({"result": {"recording": "recordings/missing.mp4"}}))
        outside = os.path.join(self.tmp, "outside.mp4")  # a real .mp4 outside recordings/: by .. and by a symlink
        with open(outside, "wb") as f:
            f.write(b"x")
        self.assertIsNone(control.recording({"result": {"recording": os.path.relpath(outside, control.ROOT)}}))
        link = os.path.join(rec, f"harvest-link-{os.getpid()}.mp4")
        os.symlink(outside, link)
        self.addCleanup(os.remove, link)
        self.assertIsNone(control.recording({"result": {"recording": f"recordings/{os.path.basename(link)}"}}))
        self.assertIsNone(control.recording({}))


class SharedLockTests(Base):
    def test_lock_refuses_while_held_and_names_the_holder(self):
        lk = control.SharedLock(self.tmp)
        f = lk.acquire("harvest")
        with open(os.path.join(self.tmp, "game.holder")) as h:
            self.assertIn("helper harvest", h.read())
        with self.assertRaises(control.GameInUse) as e:
            control.SharedLock(self.tmp).acquire("now")
        self.assertIn("helper harvest", str(e.exception))
        lk.release(f)
        with open(os.path.join(self.tmp, "game.holder")) as h:
            self.assertEqual(h.read(), "")
        lk.release(lk.acquire("again"))

    def test_game_start_takes_and_releases_it(self):
        from .jobs import Game
        g = Game.__new__(Game)
        g.game_lock, g.jobs, g.current, g.jobs_dir = threading.Lock(), {}, None, self.tmp
        g.shared_lock = control.SharedLock(self.tmp)
        other = control.SharedLock(self.tmp).acquire("loop")  # someone else has the game
        with self.assertRaises(control.GameInUse):
            g.start("harvest", lambda j: j.ok("x"), {})
        self.assertFalse(g.game_lock.locked())
        control.SharedLock(self.tmp).release(other)
        gate = threading.Event()
        job = g.start("harvest", lambda j: (gate.wait(5), j.ok("x")), {})
        with self.assertRaises(control.GameInUse):  # held by the running job
            control.SharedLock(self.tmp).acquire("loop")
        gate.set()
        job.thread.join(5)
        self.assertEqual(job.status, "done")
        control.SharedLock(self.tmp).release(control.SharedLock(self.tmp).acquire("loop"))

    def test_released_when_the_job_cannot_be_made(self):
        from . import jobs
        g = jobs.Game.__new__(jobs.Game)
        g.game_lock, g.jobs, g.current, g.jobs_dir = threading.Lock(), {}, None, self.tmp
        g.shared_lock = control.SharedLock(self.tmp)
        with mock.patch.object(jobs, "Job", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                g.start("harvest", lambda j: None, {})
        self.assertFalse(g.game_lock.locked())
        control.SharedLock(self.tmp).release(control.SharedLock(self.tmp).acquire("loop"))  # free again
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("no threads")):
            with self.assertRaises(RuntimeError):
                g.start("harvest", lambda j: None, {})
        self.assertFalse(g.game_lock.locked())
        control.SharedLock(self.tmp).release(control.SharedLock(self.tmp).acquire("loop"))

    def test_not_used_without_the_lock_dir(self):
        with mock.patch.dict(os.environ, {"BXP_GAME_LOCK_DIR": os.path.join(self.tmp, "nope")}):
            self.assertIsNone(control.SharedLock.default())


class ControlServerTests(Base):
    def setUp(self):
        super().setUp()
        cs = mock.patch.object(control, "can_search", return_value=False)  # as a packaged helper: no search here
        cs.start()
        self.addCleanup(cs.stop)
        from .server import make_server
        rec = os.path.join(control.ROOT, "recordings")
        os.makedirs(rec, exist_ok=True)
        self.video = os.path.join(rec, f"harvest-test-{os.getpid()}-trimmed.mp4")
        with open(self.video, "wb") as f:
            f.write(bytes(range(256)) * 4)
        self.addCleanup(os.remove, self.video)
        jobs = {"20261203-133051-now-abc123": {"id": "20261203-133051-now-abc123", "kind": "now", "status": "done",
                                               "result": {"recording_trimmed": os.path.relpath(self.video, control.ROOT)}}}
        game = self.game = LocalGame(jobs)
        game.auto = self.auto = StubAuto()
        self.srv = make_server(game, "tok", port=0, quiet=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def req(self, path, body=None, token="tok", headers=None):
        h = {"Origin": ORIGIN, **({"X-Helper-Token": token} if token else {}), **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        r = urllib.request.Request(self.base + path, data=data, headers=h, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def test_status_lists_the_controls(self):
        code, body, _ = self.req("/api/status")
        self.assertEqual(code, 200)
        c = json.loads(body)["controls"]
        self.assertEqual(c, {"new_layout": False, "auto_harvest": True, "video": True, "report": True, "done_escape": False,
                             "buy": False, "record": True})  # can_search patched off; this pretend game has no start_buy

    def test_autoharvest_endpoints_need_the_token(self):
        self.assertEqual(self.req("/api/autoharvest", token=None)[0], 401)
        self.assertEqual(self.req("/api/autoharvest", {"on": True}, token=None)[0], 401)
        self.assertFalse(self.auto.on)
        code, body, _ = self.req("/api/autoharvest", {"on": True})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["on"])
        self.assertTrue(self.auto.on)
        self.assertEqual(self.req("/api/autoharvest", {"on": "no"})[0], 400)
        code, body, _ = self.req("/api/autoharvest")
        self.assertEqual((code, json.loads(body)["reason"]), (200, "on"))

    def test_panel_test_answer_kept_in_its_job(self):
        from . import jobs
        j = jobs.Job("paneltest", {}, self.tmp)
        other = jobs.Job("harvest", {}, self.tmp)
        self.game.jobs = {j.id: j, other.id: other}
        self.assertEqual(self.req("/api/paneltest/answer", {"job": j.id, "saw": [2]}, token=None)[0], 401)
        self.assertEqual(self.req("/api/paneltest/answer", {"job": "nope", "saw": [2]})[0], 404)
        self.assertEqual(self.req("/api/paneltest/answer", {"job": other.id, "saw": [2]})[0], 404)
        self.assertEqual(self.req("/api/paneltest/answer", {"job": j.id, "saw": "2"})[0], 400)
        code, body, _ = self.req("/api/paneltest/answer", {"job": j.id, "saw": [2, 5]})
        self.assertEqual((code, json.loads(body)["saw"]), (200, [2, 5]))
        with open(os.path.join(j.dir, "job.json")) as f:
            self.assertEqual(json.load(f)["result"]["panel_test"]["answer"]["saw"], [2, 5])

    @unittest.skipIf(sys.platform == "win32", "the panel test runs on Windows")
    def test_no_panel_test_off_windows(self):
        self.assertEqual(self.req("/api/paneltest", {})[0], 404)
        self.assertNotIn("panel_test", json.loads(self.req("/api/status")[1]))

    def test_autoharvest_refused_where_it_cannot_run(self):
        self.auto.why = "needs NumPy"
        code, body, _ = self.req("/api/autoharvest", {"on": True})
        self.assertEqual((code, json.loads(body)["error"]), (409, "needs NumPy"))
        self.assertFalse(self.auto.on)

    def test_newlayout_refused_where_it_cannot_search(self):
        code, body, _ = self.req("/api/newlayout", {"options": {}})
        self.assertEqual(code, 400)
        self.assertIn("cannot search", json.loads(body)["error"])

    def test_video_with_ranges(self):
        code, body, h = self.req("/api/job/20261203-133051-now-abc123/video", headers={"Range": "bytes=10-19"})
        self.assertEqual((code, body), (206, bytes(range(10, 20))))
        self.assertEqual(h["Content-Range"], "bytes 10-19/1024")
        self.assertEqual(h["Access-Control-Allow-Origin"], ORIGIN)
        code, body, _ = self.req("/api/job/20261203-133051-now-abc123/video")
        self.assertEqual((code, len(body)), (200, 1024))
        self.assertEqual(self.req("/api/job/20261203-133051-now-abc123/video", headers={"Range": "bytes=9999-"})[0], 416)
        self.assertEqual(self.req("/api/job/20261203-133051-now-abc123/video", token=None)[0], 401)
        self.assertEqual(self.req("/api/job/nope/video")[0], 404)


if __name__ == "__main__":
    unittest.main()
