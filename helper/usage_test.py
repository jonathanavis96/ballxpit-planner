"""helper/usage.py: the anonymous usage counts.  python3 -m unittest helper.usage_test"""
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from . import config, usage


class _Site:
    """A stand-in for the site's /api/usage on 127.0.0.1: keeps every body it gets."""

    def __init__(self, status=204, delay=0.0):
        got = self.got = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                got.append({"body": json.loads(self.rfile.read(n)), "headers": dict(self.headers)})
                time.sleep(delay)
                self.send_response(status)
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A002 (the base class's name)
                pass
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/api/usage"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Usage(unittest.TestCase):
    def setUp(self):
        self.site = _Site()
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "config.json")
        config.save({"token": "t", "mode": "local"}, self.path)
        # counted as a player's .exe would be (why_off): no off switch, no CI runner
        self.env = {k: os.environ.pop(k) for k in ("BXP_USAGE",) + usage.CI_VARS if k in os.environ}
        self.frozen = config.FROZEN
        config.FROZEN = True

    def tearDown(self):
        usage.stop()
        self.site.close()
        config.FROZEN = self.frozen
        for k in ("BXP_USAGE",) + usage.CI_VARS:
            os.environ.pop(k, None)
        os.environ.update(self.env)

    def cfg(self, **kw):
        return {**config.load(self.path), "usage_url": self.site.url, **kw}

    def kinds(self):
        usage.flush()
        return [g["body"]["kind"] for g in self.site.got]

    def test_first_start_makes_an_id_keeps_it_and_says_install(self):
        self.assertTrue(usage.start(self.cfg(), self.path, "start", mode="local"))
        self.assertEqual(sorted(self.kinds()), ["install", "start"])
        stored = config.load(self.path)
        self.assertRegex(stored["install_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(stored["token"], "t")   # nothing else in the file changed
        b = next(g["body"] for g in self.site.got if g["body"]["kind"] == "start")
        self.assertEqual(b, {"src": "helper", "id": stored["install_id"], "kind": "start", "v": b["v"], "d": {"mode": "local"}})
        self.assertTrue(self.site.got[0]["headers"]["User-Agent"].startswith("ballxpit-helper/"))
        # the next run: the same id, no second install
        usage.stop()
        self.site.got.clear()
        usage.start(self.cfg(), self.path, "start")
        self.assertEqual(self.kinds(), ["start"])
        self.assertEqual(self.site.got[0]["body"]["id"], stored["install_id"])

    def test_off_in_the_config_or_the_environment_sends_nothing(self):
        self.assertFalse(usage.start(self.cfg(usage_stats=False), self.path))
        os.environ["BXP_USAGE"] = "off"
        try:
            self.assertFalse(usage.start(self.cfg(), self.path))
        finally:
            del os.environ["BXP_USAGE"]
        self.assertIsNone(usage.send("search"))
        usage.job_ended("harvest", "done")
        self.assertEqual(self.kinds(), [])
        self.assertNotIn("install_id", config.load(self.path))

    def test_ci_sends_nothing(self):
        """The release's .exe smoke test on a GitHub runner counted as a new player per release (8 Dec)."""
        for var in usage.CI_VARS:
            os.environ[var] = "true"
            try:
                self.assertEqual(usage.why_off(self.cfg()), "ci")
                self.assertFalse(usage.start(self.cfg(), self.path))
            finally:
                del os.environ[var]
        os.environ["CI"] = "false"   # said off is off
        try:
            self.assertIsNone(usage.why_off(self.cfg()))
        finally:
            del os.environ["CI"]
        self.assertEqual(self.kinds(), [])
        self.assertNotIn("install_id", config.load(self.path))

    def test_from_source_only_the_owners_own_remote_helper(self):
        """A checkout's helper (version 0.2.0): our test suites and agents' worktree runs are not players."""
        main = tempfile.mkdtemp()
        os.mkdir(os.path.join(main, ".git"))          # the main clone
        wt = tempfile.mkdtemp()
        open(os.path.join(wt, ".git"), "w").close()   # a git worktree: .git is a file
        home = tempfile.mkdtemp()
        os.makedirs(os.path.join(home, "bin"))
        open(os.path.join(home, "bin", "bxp-game"), "w").close()
        remote = {"mode": "remote"}
        self.assertTrue(usage.own_checkout(remote, main, home))
        self.assertFalse(usage.own_checkout({"mode": "local"}, main, home))   # the test suites' helpers
        self.assertFalse(usage.own_checkout(remote, wt, home))                 # a worktree
        self.assertFalse(usage.own_checkout(remote, home, home))               # a copy without git (the game PC's mirror)
        self.assertFalse(usage.own_checkout(remote, main, main))               # not the owner's PC
        self.assertEqual(usage.why_off({"mode": "local"}, frozen=False), "source")
        self.assertIsNone(usage.why_off({"mode": "local"}, frozen=True))      # the .exe counts whatever its mode
        config.FROZEN = False
        self.assertFalse(usage.start(self.cfg(), self.path))
        self.assertEqual(self.kinds(), [])

    def test_the_selftest_switches_counting_off_for_everything_it_starts(self):
        from . import selftest
        self.assertTrue(callable(selftest.counting_off))
        selftest.counting_off()
        self.assertEqual(os.environ.get("BXP_USAGE"), "off")
        self.assertFalse(usage.start(self.cfg(), self.path))

    def test_never_started_sends_nothing(self):
        """Tests, selftests and anything that never calls start(): no counts."""
        usage.job_ended("harvest", "done")
        usage.search_ended([{"aim": "auto"}], 5.0, False)
        self.assertEqual(self.kinds(), [])

    def test_jobs_count_as_harvest_or_apply(self):
        usage.start(self.cfg(install_id="a" * 32), None, what=None)
        for kind, status in (("harvest", "done"), ("autoharvest", "failed"), ("now", "done"), ("apply", "done"),
                             ("buy", "done"), ("restore", "done"), ("newday", "done")):
            usage.job_ended(kind, status)
        usage.flush()
        got = sorted((g["body"]["kind"], json.dumps(g["body"]["d"], sort_keys=True)) for g in self.site.got)
        self.assertEqual(got, sorted([
            ("harvest", '{"ok": true}'), ("harvest", '{"auto": true, "ok": false}'), ("harvest", '{"layout": true, "ok": true}'),
            ("apply", '{"ok": true}'), ("apply", '{"buy": true, "ok": true}')]))

    def test_a_job_that_ends_twice_counts_once(self):
        from .jobs import Job
        usage.start(self.cfg(install_id="b" * 32), None, what=None)
        j = Job("harvest", {}, jobs_dir=self.dir)
        j.end("done")
        j.end("done")
        self.assertEqual(self.kinds(), ["harvest"])

    def test_search_values(self):
        usage.start(self.cfg(install_id="c" * 32), None, what=None)
        usage.search_ended([{"aim": "auto", "frameDt": 0.04, "seed": 1}, {"aim": "auto"}], 61.236, True)
        usage.flush()
        self.assertEqual(self.site.got[0]["body"]["d"], {"secs": 61.24, "aim": "auto", "hz": 25, "seeds": 2, "stopped": True})

    def test_only_small_plain_values_go(self):
        self.assertEqual(usage._clean({"ok": True, "Bad": 1, "path": "C:\\Users\\x", "n": float("nan"), "w": "a b",
                                       "mode": "remote", "big": 1e12}), {"ok": True, "mode": "remote"})

    def test_offline_or_slow_never_holds_anything_up(self):
        with socket.socket() as s:   # a port nobody listens on
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        usage.start(self.cfg(install_id="d" * 32, usage_url=f"http://127.0.0.1:{dead}/api/usage"), None, what=None)
        t0 = time.monotonic()
        t = usage.send("start")
        self.assertLess(time.monotonic() - t0, 0.5)   # send returns at once
        t.join(5)
        self.assertFalse(t.is_alive())
        slow = _Site(delay=3)
        try:
            usage.stop()
            usage.start(self.cfg(install_id="d" * 32, usage_url=slow.url), None, what=None)
            t0 = time.monotonic()
            usage.send("start")
            usage.flush(most=0.3)
            self.assertLess(time.monotonic() - t0, 1.0)   # a flush waits at most what it is given
        finally:
            slow.close()

    def test_only_https_or_this_pc(self):
        usage.start(self.cfg(install_id="e" * 32, usage_url="http://example.com/api/usage"), None, what=None)
        self.assertIsNone(usage.send("start"))


if __name__ == "__main__":
    unittest.main()
