"""`python3 -m helper selftest`: the write path and the HTTP service against FakeHost, never a real game PC.

Uses a copy of a real save (data/raw/save, else the newest data/backups/*/) in a temporary folder.
"""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from . import host as hostmod
from .config import DEFAULTS, ROOT
from .fakehost import ACCOUNT, FakeHost, fake_sha
from .host import TMP_SUFFIX
from .jobs import Busy, Game, cloud_sha, parse_vdf, save_layout
from . import server as servermod
from . import window as windowmod
from .server import make_server

SAVE_FILES = ("meta1.yankai", "meta1_backup.yankai", "saveslotinfo.balls")


def find_save_src():
    cands = [os.path.join(ROOT, "data", "raw", "save")]
    bdir = os.path.join(ROOT, "data", "backups")
    if os.path.isdir(bdir):
        cands += [os.path.join(bdir, d) for d in sorted(os.listdir(bdir), reverse=True)]
    for c in cands:
        if all(os.path.isfile(os.path.join(c, f)) for f in SAVE_FILES):
            return c
    raise unittest.SkipTest("no save to test with (data/raw/save or data/backups/*)")


def free_move_plan(data):
    root = save_layout.parse(data)
    cur = save_layout.current_layout(root)
    bid, pos = save_layout.find_free_move(root, cur)
    return {"final": [{"id": bid, "pos": list(pos)}]}, bid, pos


class Base(unittest.TestCase):
    game_side = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-selftest-")
        self.fake = FakeHost(find_save_src(), root=os.path.join(self.tmp, "pc"), game_side_backups=self.game_side,
                             running=True)
        self.cfg = dict(DEFAULTS, mode="fake", token="t0k3n", cloud_wait=0.3, confirm_wait=0,
                        backup_dir=os.path.join(self.tmp, "backups"))
        self.game = Game(self.cfg, self.fake, sleep=lambda s: time.sleep(0.01),
                         jobs_dir=os.path.join(self.tmp, "jobs"))
        with open(self.fake.meta(), "rb") as f:
            self.orig = f.read()
        self.orig_sha = hostmod.sha1_bytes(self.orig)
        self.backup_sha = fake_sha(os.path.join(self.fake.save_dir, "meta1_backup.yankai"))
        self.plan, self.bid, self.pos = free_move_plan(self.orig)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_job(self, job):
        job.thread.join(30)
        self.assertFalse(job.thread.is_alive(), "job hung")
        return job.to_json()

    def apply(self, plan=None, relaunch=True):
        return self.run_job(self.game.start_apply(plan or self.plan, relaunch))

    def failed_at(self, j):
        bad = [s for s in j["steps"] if not s["ok"]]
        return bad[0]["name"] if bad else None

    def assert_untouched(self):
        self.assertEqual(fake_sha(self.fake.meta()), self.orig_sha, "meta1.yankai must be untouched")
        self.assertFalse([f for f in os.listdir(self.fake.save_dir) if f.endswith(TMP_SUFFIX)], "temp file left")


class ApplyTests(Base):
    def test_apply_happy_path(self):
        j = self.apply()
        self.assertEqual(j["status"], "done", json.dumps(j["steps"], indent=1))
        self.assertEqual([s["name"] for s in j["steps"]],
                         ["quit the game", "game closed", "Steam Auto-Cloud in sync", "back up the save folder",
                          "build the new save", "re-check before replacing", "write the save", "launch the game",
                          "main menu", "click Continue", "town loaded"])
        with open(self.fake.meta(), "rb") as f:
            new = f.read()
        self.assertEqual(save_layout.current_layout(save_layout.parse(new))[self.bid], tuple(self.pos))
        self.assertEqual(len(new), len(self.orig))
        self.assertEqual(fake_sha(os.path.join(self.fake.save_dir, "meta1_backup.yankai")), self.backup_sha,
                         "meta1_backup.yankai must stay as the game wrote it")
        b = os.path.join(self.cfg["backup_dir"], j["result"]["backup"])
        sums = dict(ln.split() for ln in open(os.path.join(b, "SHA1SUMS.txt")))
        self.assertEqual(sums["meta1.yankai"], self.orig_sha)
        for name, sha in sums.items():
            self.assertEqual(fake_sha(os.path.join(b, name)), sha)
        self.assertTrue(os.path.exists(os.path.join(b, "plan.json")))
        self.assertTrue(j["screenshot"])
        self.assertTrue(j["result"]["written"])
        self.assertEqual(self.fake.events[:1], ["quit"])
        self.assertTrue(self.fake.running, "game relaunched")
        self.assertFalse([f for f in os.listdir(self.fake.save_dir) if f.endswith(TMP_SUFFIX)])
        if self.game_side:
            gb = os.path.join(self.fake.game_backup_root(), j["result"]["backup"])
            self.assertEqual(fake_sha(os.path.join(gb, "meta1.yankai")), self.orig_sha)

    def test_no_relaunch(self):
        j = self.apply(relaunch=False)
        self.assertEqual(j["status"], "done")
        self.assertNotIn("launch", self.fake.events)

    def test_game_will_not_quit(self):
        self.fake.quit_works = False
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "quit the game"))
        self.assert_untouched()
        self.assertFalse(os.path.isdir(self.cfg["backup_dir"]) and os.listdir(self.cfg["backup_dir"]))

    def test_cloud_out_of_sync(self):
        self.fake.running = False
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "Steam Auto-Cloud in sync"))
        self.assert_untouched()

    def test_cloud_syncs_after_a_wait(self):
        self.fake.sync_on_exit = False
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        self.fake.cache_read_hook = lambda n: self.fake.sync_cache() if n == 4 else None
        j = self.apply()
        self.assertEqual(j["status"], "done", j["steps"])

    def test_cloud_check_off(self):
        self.cfg["cloud_check"] = False
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        j = self.apply()
        self.assertEqual(j["status"], "done", j["steps"])

    def test_two_caches_pick_the_save_account(self):
        self.fake.write_cache({"meta1.yankai": "e" * 40}, account="999")
        j = self.apply()
        self.assertEqual(j["status"], "done", j["steps"])

    def test_two_caches_no_account_refused(self):
        self.fake.write_cache({"meta1.yankai": "e" * 40}, account="999")
        os.remove(os.path.join(self.fake.save_dir, "steam_autocloud.vdf"))
        j = self.apply()
        self.assertEqual(self.failed_at(j), "Steam Auto-Cloud in sync")
        self.assert_untouched()

    def test_upload_hash_mismatch(self):
        self.fake.corrupt_upload = True
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "write the save"))
        self.assertIn("upload hash mismatch", j["steps"][-1]["detail"])
        self.assert_untouched()
        self.assertNotIn("launch", self.fake.events)

    def test_writer_refuses_overlap(self):
        root = save_layout.parse(self.orig)
        cur = save_layout.current_layout(root)
        a, b = sorted(cur)[:2]
        j = self.apply({"final": [{"id": a, "pos": list(cur[b])}]})
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "build the new save"))
        self.assertIn("overlaps", j["steps"][-1]["detail"])
        self.assert_untouched()

    def test_game_started_meanwhile(self):
        # game_running calls: 1 quit check, 2 closed check, 3 re-check before replacing
        self.fake.running_hook = lambda n: True if n == 3 else None
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "re-check before replacing"))
        self.assert_untouched()

    def test_save_changed_meanwhile(self):
        def hook(n):
            if n == 3:
                with open(self.fake.meta(), "r+b") as f:
                    f.seek(100)
                    b = f.read(1)
                    f.seek(100)
                    f.write(bytes([b[0] ^ 1]))
        self.fake.running_hook = hook
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "re-check before replacing"))

    def test_menu_never_shows(self):
        self.fake.menu_shows = False
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "main menu"))
        self.assertTrue(j["result"]["written"])
        self.assertTrue(j["result"]["save_changed"])
        self.assertTrue(j["screenshot"])

    def test_load_error_in_player_log(self):
        self.fake.load_error = True
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "town loaded"))

    def test_game_fell_back_to_backup(self):
        self.fake.loads_backup = True
        j = self.apply()
        self.assertEqual((j["status"], self.failed_at(j)), ("failed", "town loaded"))

    def test_bad_plans_rejected_before_anything(self):
        for plan in ({}, {"final": "x"}, {"final": [{"id": "3", "pos": [1, 2, 0]}]},
                     {"final": [{"id": True, "pos": [1, 2, 0]}]}, {"final": [{"id": 3, "pos": [1, 2]}]},
                     {"final": [{"id": 3, "pos": [1.5, 2, 0]}]}, [1, 2]):
            with self.assertRaises(save_layout.SaveError, msg=str(plan)):
                self.game.start_apply(plan)
        self.assertEqual(self.fake.events, [])

    def test_busy(self):
        gate = threading.Event()
        self.fake.running_hook = lambda n: gate.wait(10) and None
        job = self.game.start_apply(self.plan)
        with self.assertRaises(Busy):
            self.game.start_apply(self.plan)
        gate.set()
        self.assertEqual(self.run_job(job)["status"], "done")

    def test_restore(self):
        j = self.apply()
        bid = j["result"]["backup"]
        self.assertNotEqual(fake_sha(self.fake.meta()), self.orig_sha)
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual(r["status"], "done", r["steps"])
        for f in SAVE_FILES:
            self.assertEqual(fake_sha(os.path.join(self.fake.save_dir, f)),
                             fake_sha(os.path.join(self.cfg["backup_dir"], bid, f)))
        self.assertLess(time.time() - os.path.getmtime(self.fake.meta()), 60, "restored files stamped now")
        snap = r["result"]["pre_restore_backup"]
        self.assertTrue(snap.endswith("-pre-restore"))
        self.assertEqual(fake_sha(os.path.join(self.cfg["backup_dir"], snap, "meta1.yankai")),
                         j["result"]["new_sha1"])

    def test_restore_tampered_backup_refused(self):
        bid = self.apply(relaunch=False)["result"]["backup"]
        with open(os.path.join(self.cfg["backup_dir"], bid, "meta1.yankai"), "r+b") as f:
            f.write(b"X")
        before = fake_sha(self.fake.meta())
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual((r["status"], self.failed_at(r)), ("failed", "check the backup"))
        self.assertEqual(fake_sha(self.fake.meta()), before)
        self.assertFalse(r["result"].get("save_changed"))

    def test_restore_relaunch_fails_after_the_save_is_back(self):
        # the backup is back in place when the menu check fails: the page must not say "nothing was written"
        bid = self.apply(relaunch=False)["result"]["backup"]
        self.fake.menu_shows = False
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual((r["status"], self.failed_at(r)), ("failed", "main menu"))
        self.assertEqual(r["result"]["restored"], bid)
        self.assertTrue(r["result"]["save_changed"])
        self.assertEqual(fake_sha(self.fake.meta()), self.orig_sha)

    def test_restore_fails_part_way(self):
        bid = self.apply(relaunch=False)["result"]["backup"]
        real, calls = self.fake.write_file_atomic, []

        def flaky(p, data, log=None):
            calls.append(p)
            if len(calls) == 2:
                raise hostmod.HostError("disk full")
            return real(p, data, log=log)
        self.fake.write_file_atomic = flaky
        r = self.run_job(self.game.start_restore(bid))
        self.assertEqual((r["status"], self.failed_at(r)), ("failed", "restore"))
        self.assertNotIn("restored", r["result"])
        self.assertTrue(r["result"]["save_changed"])
        self.assertEqual(len(r["result"]["restored_files"]), 1)

    def test_restore_unknown_id(self):
        for bad in ("nope", "../x", ""):
            with self.assertRaises(save_layout.SaveError):
                self.game.start_restore(bad)

    def test_check(self):
        self.fake.running = False
        r = self.game.check(self.plan)
        self.assertTrue(r["ok"])
        self.assertEqual([m["id"] for m in r["moved"]], [self.bid])
        r = self.game.check({"final": [{"id": 99999, "pos": [1, 1, 0]}]})
        self.assertFalse(r["ok"])
        self.assertIn("not in the save", r["refused"])
        self.assert_untouched()

    def test_status(self):
        s = self.game.status()
        for k in ("version", "mode", "game_running", "save_path", "save_mtime", "cloud_synced", "backups"):
            self.assertIn(k, s)
        self.assertTrue(s["game_running"])
        self.assertTrue(s["cloud_synced"])
        self.fake.write_cache({"meta1.yankai": "f" * 40})
        self.assertFalse(self.game.status()["cloud_synced"])


class ApplyTestsGameSideBackup(ApplyTests):
    """The same, with a backup copy on the game PC too (what remote mode does)."""
    game_side = True


class UnitTests(unittest.TestCase):
    def test_vdf(self):
        from .fakehost import remotecache_text
        t = remotecache_text({"meta1_backup.yankai": "b" * 40, "meta1.yankai": "a" * 40})
        self.assertEqual(cloud_sha(t), "a" * 40)
        self.assertEqual(cloud_sha(t, "meta1_backup.yankai"), "b" * 40)
        self.assertEqual(parse_vdf('"steam_autocloud.vdf"\n{\n\t"accountid"\t\t"%s"\n}\n' % ACCOUNT),
                         {"steam_autocloud.vdf": {"accountid": ACCOUNT}})

    def test_psq_and_encode(self):
        self.assertEqual(hostmod.psq("it's"), "'it''s'")
        import base64
        s = base64.b64decode(hostmod.encode_ps("Write-Output 1")).decode("utf-16-le")
        self.assertIn("Write-Output 1", s)
        self.assertIn("ErrorActionPreference='Stop'", s)

    def test_remote_refuses_paths_outside_profile(self):
        h = hostmod.RemoteHost("nowhere")
        h._profile = r"C:\Users\p"
        self.assertEqual(h._rel_home(r"C:\Users\p\ballxpit-helper\x"), "ballxpit-helper/x")
        with self.assertRaises(hostmod.HostError):
            h._rel_home(r"C:\Windows\x")
        with self.assertRaises(hostmod.HostError):
            h._rel_home(r"C:\Users\pp\x")


class HttpTests(Base):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.game, self.cfg["token"], port=0, quiet=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def req(self, method, path, body=None, token="t0k3n", origin=None, raw=False):
        h = {}
        if token:
            h["X-Helper-Token"] = token
        if origin:
            h["Origin"] = origin
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                b = resp.read()
                return resp.status, dict(resp.headers), (b if raw else json.loads(b or b"null"))
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, dict(e.headers), (json.loads(b) if b else None)

    def test_bound_to_loopback(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_token(self):
        self.assertEqual(self.req("GET", "/api/status", token=None)[0], 401)
        self.assertEqual(self.req("GET", "/api/status", token="wrong")[0], 401)
        self.assertEqual(self.req("POST", "/api/apply", {"plan": self.plan}, token=None)[0], 401)
        self.assertEqual(self.req("GET", "/api/status")[0], 200)
        self.assertEqual(self.fake.events, [])

    def test_cors(self):
        for origin in ("https://ballxpit.alldonesites.com", "http://localhost:5173", "http://127.0.0.1:8080"):
            code, h, _ = self.req("OPTIONS", "/api/apply", token=None, origin=origin)
            self.assertEqual(code, 204)
            self.assertEqual(h.get("Access-Control-Allow-Origin"), origin)
            self.assertEqual(h.get("Access-Control-Allow-Private-Network"), "true")
            self.assertIn("X-Helper-Token", h.get("Access-Control-Allow-Headers"))
            code, h, _ = self.req("GET", "/api/status", origin=origin)
            self.assertEqual((code, h.get("Access-Control-Allow-Origin")), (200, origin))
        for origin in ("https://evil.example", "http://localhost.evil.example", "https://ballxpit.alldonesites.com.x"):
            code, h, _ = self.req("OPTIONS", "/api/apply", token=None, origin=origin)
            self.assertEqual(code, 403)
            self.assertNotIn("Access-Control-Allow-Origin", h)
            self.assertEqual(self.req("GET", "/api/status", origin=origin)[0], 403)

    def test_endpoints(self):
        code, _, st = self.req("GET", "/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(st["mode"], "fake")
        code, h, data = self.req("GET", "/api/save", raw=True)
        self.assertEqual((code, data), (200, self.orig))
        self.assertEqual(h["X-Save-Sha1"], self.orig_sha)
        code, _, chk = self.req("POST", "/api/check", {"plan": self.plan})
        self.assertTrue(chk["ok"])
        self.assertEqual(self.req("POST", "/api/apply", {"save": "AAAA"})[0], 400)  # no plan: refused
        code, _, r = self.req("POST", "/api/apply", {"plan": self.plan, "relaunch": True})
        self.assertEqual(code, 202)
        jid = r["job"]
        self.run_job(self.game.jobs[jid])
        code, _, j = self.req("GET", f"/api/job/{jid}")
        self.assertEqual((code, j["status"]), (200, "done"))
        code, h, png = self.req("GET", f"/api/job/{jid}/screenshot", raw=True)
        self.assertEqual((code, png[:4]), (200, b"\x89PNG"))
        code, _, bl = self.req("GET", "/api/backups")
        self.assertEqual(bl[0]["id"], j["result"]["backup"])
        code, _, r = self.req("POST", "/api/restore", {"id": bl[0]["id"], "relaunch": False})
        self.assertEqual(code, 202)
        self.assertEqual(self.run_job(self.game.jobs[r["job"]])["status"], "done")
        self.assertEqual(fake_sha(self.fake.meta()), self.orig_sha)
        self.assertEqual(self.req("GET", "/api/job/nope")[0], 404)
        self.assertEqual(self.req("POST", "/api/restore", {"id": "../../etc"})[0], 400)
        self.assertEqual(self.req("POST", "/api/check", {"plan": {"final": [{"id": "x"}]}})[2]["ok"], False)

    def pair(self, code, origin="https://ballxpit.alldonesites.com"):
        return self.req("POST", "/api/pair", {"code": code}, token=None, origin=origin)

    def test_pair_once(self):
        code = self.srv.pairing.new_code()
        st, h, r = self.pair(code)
        self.assertEqual((st, r["token"]), (200, "t0k3n"))
        self.assertEqual(h.get("Access-Control-Allow-Origin"), "https://ballxpit.alldonesites.com")
        self.assertEqual(self.pair(code)[0], 401)  # one use only
        self.assertEqual(self.srv.activity.paired, 1)
        self.assertIsNotNone(self.srv.activity.last_seen)

    def test_pair_refused(self):
        code = self.srv.pairing.new_code()
        self.assertEqual(self.pair("not-a-code")[0], 401)
        self.assertEqual(self.pair("")[0], 401)
        self.assertEqual(self.pair(code, origin="https://evil.example")[0], 403)    # another site
        self.assertEqual(self.pair(code, origin=None)[0], 403)                       # no Origin: not a page
        # the refused tries did not use the code up
        self.assertEqual(self.pair(code)[0], 200)
        self.assertEqual(self.fake.events, [])

    def test_pair_expires_and_guessing_clears(self):
        now = [1000.0]
        p = servermod.Pairing(clock=lambda: now[0])
        c = p.new_code()
        now[0] += servermod.PAIR_TTL + 1
        self.assertFalse(p.redeem(c))
        c = p.new_code()
        for _ in range(servermod.PAIR_MAX_FAILS):
            p.redeem("guess")
        self.assertFalse(p.redeem(c))   # thrown away after too many wrong codes

    def test_second_start_handshake(self):
        # the right token: a code that pairs
        code = windowmod.ask_running(self.port, "t0k3n")
        self.assertEqual(self.pair(code)[2]["token"], "t0k3n")
        # a wrong token: the listener's proof does not match, nothing more is sent
        self.assertIsNone(windowmod.ask_running(self.port, "wrong"))
        # no proof, a made-up nonce, a reused nonce: refused
        self.assertEqual(self.req("POST", "/api/pair/new", {}, token=None)[0], 401)
        st, _, h = self.req("POST", "/api/hello", {"challenge": "c" * 20}, token=None)
        self.assertEqual(st, 200)
        self.assertEqual(h["proof"], servermod.prove("t0k3n", "helper", "c" * 20))
        bad = {"nonce": h["nonce"], "proof": servermod.prove("wrong", "client", h["nonce"])}
        self.assertEqual(self.req("POST", "/api/pair/new", bad, token=None)[0], 401)
        good = {"nonce": h["nonce"], "proof": servermod.prove("t0k3n", "client", h["nonce"])}
        self.assertEqual(self.req("POST", "/api/pair/new", good, token=None)[0], 401)  # the bad try used it up
        # pages cannot use the handshake
        self.assertEqual(self.req("POST", "/api/hello", {"challenge": "c" * 20}, token=None,
                                  origin="https://ballxpit.alldonesites.com")[0], 403)
        self.assertEqual(self.req("POST", "/api/hello", {"challenge": "short"}, token=None)[0], 400)

    def test_second_start_against_a_squatter(self):
        # something else holds the port and answers anything: the token must never reach it
        import http.server
        seen = []

        class Squat(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                seen.append((self.path, dict(self.headers), self.rfile.read(n)))
                body = json.dumps({"nonce": "n" * 20, "proof": "0" * 64, "code": "x" * 20}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        sq = http.server.HTTPServer(("127.0.0.1", 0), Squat)
        threading.Thread(target=sq.serve_forever, daemon=True).start()
        try:
            self.assertIsNone(windowmod.ask_running(sq.server_address[1], "t0k3n"))
        finally:
            sq.shutdown()
            sq.server_close()
        self.assertEqual([p for p, _, _ in seen], ["/api/hello"])
        for _, h, b in seen:
            self.assertNotIn(b"t0k3n", b)
            self.assertNotIn("t0k3n", json.dumps(h))

    def test_preflight_pair(self):
        code, h, _ = self.req("OPTIONS", "/api/pair", token=None, origin="https://ballxpit.alldonesites.com")
        self.assertEqual(code, 204)
        self.assertIn("Content-Type", h.get("Access-Control-Allow-Headers"))

    def test_port_taken(self):
        with self.assertRaises(OSError):
            make_server(self.game, "other", port=self.port, quiet=True)

    def test_status_window(self):
        import io
        opened = []
        w = windowmod.StatusWindow(self.game, self.srv, self.cfg, self.port, "https://example.test/app#/town",
                                   opener=lambda u: opened.append(u) or True, out=io.StringIO())
        w.poll()
        w.open_planner()
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("https://example.test/app#pair="))
        self.assertIn(f"&port={self.port}", opened[0])
        code = opened[0].split("#pair=")[1].split("&")[0]
        text = "\n".join(w.lines())
        self.assertIn("Game      running", text)
        self.assertIn("waiting for the page", text)
        self.assertNotIn("t0k3n", text)              # the token shows only when asked for
        self.assertEqual(self.pair(code)[0], 200)
        self.assertIn("connected, last asked", "\n".join(w.lines()))
        w.show_token = True
        self.assertIn("t0k3n", "\n".join(w.lines()))
        self.assertIn("T  hide the token", "\n".join(w.lines()))
        job = self.apply()
        self.assertRegex(w.job_line(job["id"]), r"^writing the new layout, \d+ done: ")
        self.assertEqual(w.job_line(None), "none")


class LinkTests(unittest.TestCase):
    def test_site_link(self):
        self.assertEqual(windowmod.site_link("https://x.test/", "abc"), "https://x.test/#pair=abc")
        self.assertEqual(windowmod.site_link("https://x.test/#/town", "abc", 9000), "https://x.test/#pair=abc&port=9000")

    def test_setup_auto_asks_nothing(self):
        import builtins
        import contextlib
        import io
        from . import config as configmod
        tmp = tempfile.mkdtemp(prefix="bxp-setup-")
        path = os.path.join(tmp, "config.json")
        real_input, builtins.input = builtins.input, lambda *a: self.fail("setup asked a question")
        orig_make_host = configmod.make_host
        src = find_save_src()
        configmod.make_host = lambda cfg: FakeHost(src, root=os.path.join(tmp, "pc"))
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cfg = configmod.setup(path, {"mode": "local", "auto": True})
        finally:
            builtins.input = real_input
            configmod.make_host = orig_make_host
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(cfg["mode"], "local")
        self.assertTrue(cfg["token"])
        self.assertNotIn(cfg["token"], out.getvalue())


from .gameart_test import GameArtTests  # noqa: E402,F401  (the art reader, on a Unity file built in the test)


def main(argv=None):
    suite = unittest.defaultTestLoader.loadTestsFromModule(__import__(__name__, fromlist=["x"]))
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if res.wasSuccessful() else 1
