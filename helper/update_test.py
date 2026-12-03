"""Tests for the self-update (helper/update.py) and its Ed25519 check (helper/ed25519.py), on a pretend exe folder in a
temporary directory: nothing is downloaded and no program is started. Run with `python3 -m helper selftest` or
`python3 -m unittest helper.update_test`."""
import base64
import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import unittest.mock

from . import ed25519, update

SEED = bytes(range(32))                      # the tests' own signing key (never the real one)
PUB = ed25519.public_key(SEED).hex()
OTHER = bytes(range(1, 33))                  # a key the helper does not trust


def manifest(version="0.3.0", data=b"new exe", seed=SEED, url="https://example.test/ballxpit-helper.exe", **over):
    sha, size = hashlib.sha256(data).hexdigest(), len(data)
    m = {"version": version, "url": url, "sha256": sha, "size": size, "published": "2026-12-03T12:00:00Z",
         "signature": base64.b64encode(ed25519.sign(seed, update.message(version, sha, size))).decode()}
    m.update(over)
    return m


class FakeWeb:
    """The site: the manifest (with an ETag) and the exe, as update.http_get answers."""

    def __init__(self, m, exe=b"new exe", etag='"m1"'):
        self.m, self.exe, self.etag = m, exe, etag
        self.calls = []

    def __call__(self, url, etag=None):
        self.calls.append((url, etag))
        if url.endswith(".json"):
            if etag and etag == self.etag:
                return 304, {}, None
            return 200, {"etag": self.etag}, io.BytesIO(json.dumps(self.m).encode())
        return 200, {}, io.BytesIO(self.exe)


class FakeProc:
    def __init__(self, exits=False):
        self.exits, self.killed = exits, False

    def poll(self):
        return 1 if self.exits or self.killed else None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 1


class Ed25519Tests(unittest.TestCase):
    def test_rfc8032_vectors(self):
        # RFC 8032 section 7.1, tests 1 and 2
        sk = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        pk = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertEqual(ed25519.public_key(sk), pk)
        self.assertEqual(ed25519.sign(sk, b""), sig)
        self.assertTrue(ed25519.verify(pk, b"", sig))
        sk2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        pk2 = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        sig2 = bytes.fromhex("92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
                             "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")
        self.assertEqual(ed25519.public_key(sk2), pk2)
        self.assertTrue(ed25519.verify(pk2, b"\x72", sig2))
        self.assertFalse(ed25519.verify(pk2, b"\x73", sig2))
        self.assertFalse(ed25519.verify(pk, b"", sig[:63] + bytes([sig[63] ^ 1])))
        self.assertFalse(ed25519.verify(pk, b"", b"\0" * 64))
        self.assertFalse(ed25519.verify(pk[:31], b"", sig))

    def test_matches_cryptography(self):
        try:
            from cryptography.hazmat.primitives import serialization as s
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError:
            raise unittest.SkipTest("the cryptography package is not installed")
        for i in range(5):
            seed = os.urandom(32)
            k = Ed25519PrivateKey.from_private_bytes(seed)
            pub = k.public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw)
            msg = os.urandom(i * 31)
            self.assertTrue(ed25519.verify(pub, msg, k.sign(msg)))
            self.assertEqual(ed25519.public_key(seed), pub)

    def test_sign_manifest_round_trip(self):
        """packaging/sign_manifest.py signs what the helper accepts (with the tests' key standing in)."""
        try:
            import cryptography  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("the cryptography package is not installed")
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging"))
        try:
            import sign_manifest
        finally:
            sys.path.pop(0)
        d = tempfile.mkdtemp(prefix="bxp-sign-")
        self.addCleanup(shutil.rmtree, d, True)
        exe = os.path.join(d, "x.exe")
        with open(exe, "wb") as f:
            f.write(b"MZ pretend exe")
        m = sign_manifest.build(exe, "0.4.1", SEED)
        got = update.parse_manifest(json.dumps(m).encode(), [PUB])
        self.assertEqual((got["version"], got["size"]), ("0.4.1", 14))
        self.assertEqual(got["url"], sign_manifest.URL)
        with self.assertRaises(update.UpdateError):
            update.parse_manifest(json.dumps(m).encode())  # the real key did not sign it

    def test_real_key_is_well_formed(self):
        for k in update.PUBLIC_KEYS:
            self.assertEqual(len(bytes.fromhex(k)), 32)
            self.assertIsNotNone(ed25519._decompress(bytes.fromhex(k)))


class ManifestTests(unittest.TestCase):
    def parse(self, m, keys=None):
        return update.parse_manifest(json.dumps(m).encode(), keys or [PUB])

    def test_good(self):
        got = self.parse(manifest())
        self.assertEqual((got["version"], got["size"]), ("0.3.0", 7))

    def test_rejects(self):
        good = manifest()
        bad = {
            "wrong key": manifest(seed=OTHER),
            "tampered sha256": dict(good, sha256=hashlib.sha256(b"evil").hexdigest()),
            "tampered size": dict(good, size=good["size"] + 1),
            "tampered version": dict(good, version="9.9.9"),
            "no signature": {k: v for k, v in good.items() if k != "signature"},
            "garbage signature": dict(good, signature="not base64!"),
            "http url": manifest(url="http://example.test/x.exe"),
            "bad version": manifest(version="1.2"),
            "version with a newline": manifest(version="1.2.3\n"),
            "size zero": manifest(data=b""),
            "size as bool": dict(good, size=True),
            "upper-case sha": dict(good, sha256=good["sha256"].upper()),
        }
        for why, m in bad.items():
            with self.subTest(why), self.assertRaises(update.UpdateError):
                self.parse(m)
        for raw in (b"", b"[]", b"{", b"x" * (update.MAX_MANIFEST + 1), b"[" * 10000):
            with self.subTest(raw=raw[:8]), self.assertRaises(update.UpdateError):
                update.parse_manifest(raw, [PUB])

    def test_versions(self):
        self.assertTrue(update.newer("0.2.10", "0.2.9"))
        self.assertFalse(update.newer("0.2.5", "0.2.5"))
        self.assertFalse(update.newer("0.2.4", "0.2.5"))
        self.assertTrue(update.newer("0.2.6", "dev"))
        with self.assertRaises(update.UpdateError):
            update.vtuple("v0.2.6")

    def test_stamp_version(self):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packaging"))
        try:
            import stamp_version
        finally:
            sys.path.pop(0)
        d = tempfile.mkdtemp(prefix="bxp-stamp-")
        self.addCleanup(shutil.rmtree, d, True)
        p = os.path.join(d, "__init__.py")
        with open(p, "w") as f:
            f.write('"""doc"""\nVERSION = "0.2.0"  # comment\nAPP_ID = 1\n')
        self.assertEqual(stamp_version.stamp("v0.2.6", p), "0.2.6")
        self.assertIn('VERSION = "0.2.6"  # comment', open(p).read())
        with self.assertRaises(SystemExit):
            stamp_version.stamp("latest", p)


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bxp-update-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.exe = os.path.join(self.dir, update.EXE)
        with open(self.exe, "wb") as f:
            f.write(b"old exe")
        self.cfg_path = os.path.join(self.dir, "config.json")
        self.cfg = {"token": "t", "auto_update": True}
        self.lock = threading.Lock()
        self.restarts = []
        self.spawned = []

    def make(self, web, spawn=None, **kw):
        u = update.Updater(self.cfg, self.cfg_path, self.exe, self.lock, active=True, get=web,
                           spawn=spawn or self.spawn_ok, keys=[PUB], version="0.2.6", sleep=lambda s: None, **kw)
        u.request_restart = lambda: self.restarts.append(1)
        return u

    def spawn_ok(self, exe, args, env, new_console):
        """The new version starts and passes its start check."""
        self.spawned.append((exe, args))
        with open(exe, "rb") as f:
            self.assertEqual(f.read(), b"new exe")  # the new file is in place under the exe's own name
        update.mark_started(self.dir, "0.2.6", version="0.3.0", environ=env)
        return FakeProc()

    def read(self, name):
        with open(os.path.join(self.dir, name), "rb") as f:
            return f.read()

    def staged(self, web=None):
        u = self.make(web or FakeWeb(manifest()))
        u.check()
        u.download(u.available())
        return u

    def test_check_uses_etag(self):
        web = FakeWeb(manifest())
        u = self.make(web)
        self.assertEqual(u.check()["version"], "0.3.0")
        self.assertEqual(u.available()["version"], "0.3.0")
        u.check()
        self.assertEqual(web.calls[1], (update.MANIFEST_URL, '"m1"'))  # If-None-Match: 304, manifest kept
        self.assertEqual(u.available()["version"], "0.3.0")
        # a fresh start reads the manifest back from update-state.json and checks its signature again
        self.assertEqual(self.make(web).available()["version"], "0.3.0")

    def test_bad_manifest_is_not_kept(self):
        u = self.make(FakeWeb(manifest(seed=OTHER)))
        with self.assertRaises(update.UpdateError):
            u.check()
        self.assertIsNone(u.available())
        self.assertIn("signature", u.status()["error"])

    def test_state_file_tampered(self):
        self.staged()
        p = os.path.join(self.dir, update.STATE)
        s = json.load(open(p))
        s["manifest"]["sha256"] = "0" * 64
        json.dump(s, open(p, "w"))
        self.assertIsNone(self.make(FakeWeb(manifest())).available())  # not trusted: the signature no longer fits

    def test_older_or_same_version_is_ignored(self):
        for v in ("0.2.6", "0.2.5"):
            u = self.make(FakeWeb(manifest(version=v)))
            u.check()
            self.assertIsNone(u.available(), v)

    def test_download_rejects(self):
        for why, served in (("tampered file", b"evil ex"), ("too long", b"new exe!"), ("too short", b"new")):
            with self.subTest(why):
                u = self.make(FakeWeb(manifest(), exe=served))
                u.check()
                with self.assertRaises(update.UpdateError):
                    u.download(u.available())
                self.assertFalse(os.path.exists(os.path.join(self.dir, update.STAGED)))
                self.assertFalse(os.path.exists(os.path.join(self.dir, update.PARTIAL)))
                self.assertFalse(u.pending())

    def test_download_and_stage(self):
        u = self.staged()
        self.assertEqual(self.read(update.STAGED), b"new exe")
        self.assertTrue(u.pending())
        self.assertTrue(u.status()["staged"])

    def test_no_restart_mid_job(self):
        u = self.staged()
        self.lock.acquire()  # a job (harvest, apply, restore; the memory trace runs inside a harvest) holds it
        try:
            self.assertFalse(u.try_restart())
            self.assertEqual(self.restarts, [])
        finally:
            self.lock.release()
        self.assertTrue(u.try_restart())
        self.assertEqual(self.restarts, [1])
        self.assertFalse(self.lock.acquire(blocking=False))  # no job can start while it restarts
        self.assertTrue(u.restart())
        self.assertFalse(self.lock.acquire(blocking=False))  # still held: this helper exits now, no job may start

    def test_swap(self):
        u = self.staged()
        u.restart_args = ["--window"]
        self.assertTrue(u.restart())
        self.assertEqual(self.read(update.EXE), b"new exe")
        self.assertEqual(self.read(update.PREVIOUS), b"old exe")  # kept for a manual rollback
        self.assertFalse(os.path.exists(os.path.join(self.dir, update.STAGED)))
        self.assertEqual(self.spawned[0][1], ["--window", "--updated-from", "0.2.6"])
        # the new version's own updater: "updated to v0.3.0 from v0.2.6", nothing more to do
        new = update.Updater(self.cfg, self.cfg_path, self.exe, threading.Lock(), active=True,
                             get=FakeWeb(manifest()), keys=[PUB], version="0.3.0")
        st = new.status()
        self.assertEqual(st["updated"]["from"], "0.2.6")
        self.assertIsNone(st["available"])
        self.assertFalse(new.pending())

    def test_rollback_when_new_version_exits(self):
        self.staged()
        u2 = self.make(FakeWeb(manifest()), spawn=lambda *a: FakeProc(exits=True))
        self.assertFalse(u2.restart())
        self.assertEqual(self.read(update.EXE), b"old exe")
        self.assertEqual(self.read(update.FAILED), b"new exe")
        self.assertEqual(u2.status()["failed"]["version"], "0.3.0")
        self.assertIsNone(u2.available())  # that version is not tried again
        self.assertFalse(self.make(FakeWeb(manifest())).pending())

    def test_rollback_when_new_version_hangs(self):
        self.staged()
        t = [0.0]

        def clock():
            t[0] += 1.0
            return t[0]
        proc = FakeProc()
        u = self.make(FakeWeb(manifest()), spawn=lambda *a: proc, clock=clock, start_wait=10)
        self.assertFalse(u.restart())
        self.assertTrue(proc.killed)
        self.assertEqual(self.read(update.EXE), b"old exe")
        self.assertIn("start check", u.error)

    def test_restart_refuses_a_changed_staged_file(self):
        u = self.staged()
        with open(os.path.join(self.dir, update.STAGED), "wb") as f:
            f.write(b"evil ex")  # same size, other bytes
        self.assertFalse(u.restart())
        self.assertEqual(self.read(update.EXE), b"old exe")
        self.assertEqual(self.spawned, [])

    def test_auto_off(self):
        u = self.staged()
        u.set_auto(False)
        self.assertFalse(json.load(open(self.cfg_path))["auto_update"])
        self.assertFalse(u.pending())             # staged, but not installed on its own
        self.assertFalse(u.try_restart())
        self.assertEqual(self.restarts, [])
        self.assertTrue(u.install_now())          # the site's "Install now"
        self.assertTrue(u.pending())

    def test_wrong_nonce_is_not_a_start(self):
        """A "started" written by some other start (an old nonce) does not count."""
        self.staged()

        def spawn(exe, args, env, new_console):
            update.mark_started(self.dir, "0.2.6", version="0.3.0", environ={update.NONCE_ENV: "stale"})
            return FakeProc(exits=True)
        self.assertFalse(self.make(FakeWeb(manifest()), spawn=spawn).restart())
        self.assertEqual(self.read(update.EXE), b"old exe")

    def test_broken_answers_are_update_errors(self):
        """A read that breaks off (timeout, IncompleteRead) is an UpdateError the loop retries, never a dead thread."""
        import http.client

        class Broken(io.BytesIO):
            def read(self, n=-1):
                raise http.client.IncompleteRead(b"partial")
        web = FakeWeb(manifest())
        u = self.make(lambda url, etag=None: (200, {}, Broken()))
        with self.assertRaises(update.UpdateError):
            u.check()
        u = self.make(web)
        u.check()
        u.get = lambda url, etag=None: (200, {}, Broken())
        with self.assertRaises(update.UpdateError):
            u.download(u.available())
        self.assertFalse(os.path.exists(os.path.join(self.dir, update.PARTIAL)))

    def test_loop_survives_anything(self):
        """One loop pass with a check that raises something unexpected: noted, retried later, thread alive."""
        u = self.make(None)
        calls = []

        def boom(url, etag=None):
            calls.append(url)
            if len(calls) > 1:
                u.stop_event.set()
            raise RuntimeError("unexpected")
        u.get = boom
        u.stop_event.wait = lambda t=None: None   # no start delay
        u.wake.wait = lambda t=None: u.stop_event.set() or True
        u.loop()
        self.assertIn("RuntimeError", u.error)
        self.assertEqual(u.phase, "idle")

    def test_state_write_failure_is_not_raised(self):
        u = self.make(FakeWeb(manifest()))
        os.makedirs(os.path.join(self.dir, f"{update.STATE}.{os.getpid()}.tmp"))  # the temp file cannot be written
        u.check()  # no exception
        self.assertIn("could not write", u.error)

    def test_restart_never_raises(self):
        u = self.staged()

        def spawn(*a):
            raise RuntimeError("spawn broke")
        u.spawn = spawn
        self.assertFalse(u.restart())
        self.assertEqual(self.read(update.EXE), b"old exe")
        self.assertIn("spawn broke", u.error)

    def test_failed_swap_backs_off_then_gives_up(self):
        """Files held (a virus scanner on the staged file, say): no swap, no retry for RETRY_EVERY, and after
        MAX_SWAP_TRIES the version counts as failed; the helper keeps its exe throughout."""
        self.staged()
        t = [1000.0]
        u = self.make(FakeWeb(manifest()), clock=lambda: t[0])
        real = os.replace

        def held(src, dst):
            if src.endswith(update.STAGED):
                raise PermissionError("in use")
            return real(src, dst)
        with unittest.mock.patch.object(update.os, "replace", held), \
                unittest.mock.patch.object(update.time, "monotonic", lambda: 1e12):  # replace_retry: no waiting
            for i in range(update.MAX_SWAP_TRIES):
                u.download(u.available())  # what the loop does again before each try
                self.assertTrue(u.pending(), i)
                self.assertFalse(u.restart())
                self.assertEqual(self.read(update.EXE), b"old exe")
                self.assertFalse(u.pending())  # backing off
                t[0] += update.RETRY_EVERY + 1
        self.assertEqual(u.status()["failed"]["version"], "0.3.0")
        self.assertIsNone(u.available())
        self.assertEqual(self.spawned, [])

    def test_interrupt_mid_swap_puts_the_exe_back(self):
        u = self.staged()

        def spawn(*a):
            raise KeyboardInterrupt
        u.spawn = spawn
        with self.assertRaises(KeyboardInterrupt):
            u.restart()
        self.assertEqual(self.read(update.EXE), b"old exe")
        self.assertIsNone(u.state.get("failed"))  # not the version's fault: tried again later
        self.assertTrue(self.lock.acquire(blocking=False))

    def test_edited_state_file(self):
        """update-state.json is a cache a person may edit: odd values never break the status."""
        with open(os.path.join(self.dir, update.STATE), "w") as f:
            json.dump({"last": "x", "failed": [1], "manifest": "y", "swap_tries": 3}, f)
        u = self.make(FakeWeb(manifest()))
        st = u.status()
        self.assertIsNone(st["updated"])
        self.assertIsNone(st["failed"])
        self.assertIsNone(u.available())
        u.check()
        self.assertEqual(u.available()["version"], "0.3.0")

    def test_mark_started_rides_out_a_sharing_violation(self):
        """On Windows the replace fails while the old helper has the file open: tried again, the start still counts."""
        real, calls = os.replace, []

        def flaky(src, dst):
            calls.append(dst)
            if len(calls) < 3:
                raise PermissionError("in use")
            return real(src, dst)
        with unittest.mock.patch.object(update.os, "replace", flaky), \
                unittest.mock.patch.object(update.time, "sleep", lambda s: None):
            self.assertTrue(update.mark_started(self.dir, "0.2.6", version="0.3.0", environ={update.NONCE_ENV: "n"}))
        st = json.load(open(os.path.join(self.dir, update.STATE)))
        self.assertEqual(st["started"]["nonce"], "n")
        self.assertEqual(len(calls), 3)

    def test_relaunch_args(self):
        from .__main__ import relaunch_args
        self.assertEqual(relaunch_args(["--open", "--window"]), ["--window"])
        self.assertEqual(relaunch_args(["--config", "c.json", "--config=d.json"]),
                         ["--config", os.path.abspath("c.json"), "--config=" + os.path.abspath("d.json")])
        self.assertEqual(relaunch_args(["--window", "--updated-from", "0.2.5", "--port", "9"]),
                         ["--window", "--port", "9"])


class ApiTests(unittest.TestCase):
    """GET /api/update, the update block in /api/status and POST /api/update, on the real HTTP service."""

    def test_api(self):
        import urllib.request

        from .server import make_server

        d = tempfile.mkdtemp(prefix="bxp-update-api-")
        self.addCleanup(shutil.rmtree, d, True)
        exe = os.path.join(d, update.EXE)
        open(exe, "wb").write(b"old exe")
        cfg = {"token": "tok", "auto_update": True}
        lock = threading.Lock()
        u = update.Updater(cfg, os.path.join(d, "config.json"), exe, lock, active=True, get=FakeWeb(manifest()),
                           keys=[PUB], version="0.2.6")
        u.check()

        class Game:
            game_lock = lock
            jobs_dir = d

            def status(self):
                return {"version": "0.2.6", "job": None}

        srv = make_server(Game(), "tok", 0, quiet=True, updater=u)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def call(path, body=None):
            r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST" if body is not None else "GET",
                                       data=json.dumps(body).encode() if body is not None else None,
                                       headers={"X-Helper-Token": "tok", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        code, st = call("/api/status")
        self.assertEqual((code, st["update"]["available"], st["update"]["auto"]), (200, "0.3.0", True))
        self.assertEqual(call("/api/update")[1]["latest"], "0.3.0")
        code, st = call("/api/update", {"auto": False})
        self.assertEqual((code, st["auto"]), (200, False))
        self.assertFalse(json.load(open(os.path.join(d, "config.json")))["auto_update"])
        self.assertEqual(call("/api/update", {"auto": "no"})[0], 400)
        code, st = call("/api/update", {"install": True})
        self.assertEqual(code, 200)
        self.assertEqual(u.state.get("install"), "0.3.0")
        u.active = False
        self.assertEqual(call("/api/update", {"install": True})[0], 409)


class WindowLineTests(unittest.TestCase):
    def test_lines(self):
        from .window import StatusWindow

        class U:
            active = True

            def __init__(self, **st):
                self.st = dict({"version": "0.2.6", "auto": True, "phase": "idle", "available": None, "staged": False,
                                "failed": None, "updated": None, "error": None, "checked_at": 1}, **st)

            def status(self):
                return self.st

        def line(**st):
            w = StatusWindow.__new__(StatusWindow)
            w.updater = U(**st)
            return w.update_line()
        self.assertEqual(line(), "up to date")
        self.assertIn("ready", line(available="0.3.0", staged=True))
        self.assertIn("automatic updates are off", line(available="0.3.0", auto=False))
        self.assertIn("updated to v0.2.6", line(updated={"from": "0.2.5", "to": "0.2.6"}))
        self.assertIn("restarting", line(phase="restarting", available="0.3.0"))
        self.assertIn("failed to start", line(failed={"version": "0.3.0"}))


if __name__ == "__main__":
    unittest.main()
