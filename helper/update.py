"""The helper .exe updates itself (3 Dec 2026: "If somebody has it downloaded and I push an update, then it
should also update").

How it works
  1. Check. At start (after START_DELAY s), every CHECK_EVERY s and when the website connects (site_connected), GET the manifest the site publishes
     (https://ballxpit.alldonesites.com/download/helper.json, written and signed by the release workflow,
     packaging/sign_manifest.py) with If-None-Match, so an unchanged manifest costs one 304.
  2. Trust. The manifest is used only when its Ed25519 signature verifies against a key built into this program
     (PUBLIC_KEYS). The private key exists only as the GitHub Actions secret HELPER_UPDATE_SIGNING_KEY of the repository
     that builds the release: whoever controls the website alone cannot make the helper run their code. The signature
     covers the version, the file's SHA-256 and its size; the download must match both. HTTPS only, redirects included.
     Only a newer version is taken (no downgrade), and a version that failed its start check is not tried again.
  3. Download into `ballxpit-helper.download` beside the .exe, check size and SHA-256, then rename it to
     `ballxpit-helper.update.exe` (staged).
  4. Swap between jobs: the job lock (Game.game_lock) is taken so no job (harvest, apply, restore, and with them the
     memory trace) can start or be running. The service stops, the running .exe is renamed to
     `ballxpit-helper.previous.exe` (Windows lets a running program be renamed, not overwritten), the staged file takes
     its name, and the new one is started with `--updated-from <old version>`. It passes its own start check by
     binding the port and writing `started` (its version and the nonce it was given) into update-state.json. Then the
     old one exits. If the new one does not report within START_WAIT s, or exits, it is stopped, the files are put
     back, the version is marked failed and the old helper serves on as before.
  5. A staged update found when the helper starts is applied at once, before serving (no job can be running then).

Not covered, on purpose: a signature carries no expiry, so whoever controls the site can keep serving an older signed
manifest and so hold back an update (never push an older or unsigned version). Only the packaged .exe on Windows
applies updates (`active`; BALLXPIT_HELPER_NO_UPDATE=1 switches it off for a test run); from source, update with git. `auto_update` false in
config.json (or the switch on the site) stops the automatic download and install; the site can still install one by
hand (POST /api/update {"install": true}).
"""
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from . import VERSION, ed25519

# Ed25519 public keys (hex) whose signatures are trusted. The private half of the first is the GitHub Actions secret
# HELPER_UPDATE_SIGNING_KEY of jonathanavis96/ballxpit-planner (made 3 Dec 2026, never written anywhere else). To rotate:
# add the new key here, release, and only later remove the old one.
PUBLIC_KEYS = ["d353610647f5b02fc57d89366bfd4825194709a9f782a489e5291685aea25c54"]

MANIFEST_URL = "https://ballxpit.alldonesites.com/download/helper.json"
DOMAIN = b"ballxpit-helper update v1\n"
START_DELAY = 5            # s after start before the first check
CHECK_EVERY = 30 * 60      # s between checks (an unchanged manifest is one 304)
CONNECT_EVERY = 5 * 60     # s since the last check before a page that connects asks for another
RETRY_EVERY = 30 * 60      # s before trying again after a failed check, download or swap
MAX_SWAP_TRIES = 3         # swaps of one version that fail before it starts (files held) before it counts as failed
IDLE_EVERY = 30            # s between looks for a moment with no job, once an update is staged
START_WAIT = 90            # s the new version has to pass its start check
MAX_SIZE = 300 * 1024 * 1024
MAX_MANIFEST = 16 * 1024
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
EXE = "ballxpit-helper.exe"
STAGED = "ballxpit-helper.update.exe"
PARTIAL = "ballxpit-helper.download"
PREVIOUS = "ballxpit-helper.previous.exe"
FAILED = "ballxpit-helper.failed.exe"
STATE = "update-state.json"
NONCE_ENV = "BXP_UPDATE_NONCE"
NO_UPDATE_ENV = "BALLXPIT_HELPER_NO_UPDATE"  # set: this run never updates itself (tests; it cannot add trust)


class UpdateError(Exception):
    pass


def vtuple(v):
    if not isinstance(v, str) or not VERSION_RE.fullmatch(v):
        raise UpdateError(f"bad version {v!r}")
    return tuple(int(x) for x in v.split("."))


def newer(a, b):
    """True when version a is newer than b. An unparsable b (an untagged build) counts as older than anything."""
    try:
        bt = vtuple(b)
    except UpdateError:
        return True
    return vtuple(a) > bt


def message(version, sha256, size):
    """The bytes the release signs: a fixed domain line, then the version, the file's SHA-256 and size."""
    return DOMAIN + f"version={version}\nsha256={sha256}\nsize={size}\n".encode()


def parse_manifest(raw, keys=None):
    """The manifest as a dict, when its fields are well formed and its signature verifies against one of `keys`
    (hex; default PUBLIC_KEYS). Anything else raises UpdateError."""
    if len(raw) > MAX_MANIFEST:
        raise UpdateError("manifest too large")
    try:
        m = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as e:  # deep nesting from a hostile site included
        raise UpdateError(f"manifest is not JSON: {type(e).__name__}")
    if not isinstance(m, dict):
        raise UpdateError("manifest is not an object")
    version, sha, size, url, sig = (m.get(k) for k in ("version", "sha256", "size", "url", "signature"))
    vtuple(version)
    if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
        raise UpdateError("manifest sha256 must be 64 lower-case hex digits")
    if not (isinstance(size, int) and not isinstance(size, bool) and 0 < size <= MAX_SIZE):
        raise UpdateError("manifest size out of range")
    if not (isinstance(url, str) and url.startswith("https://") and len(url) < 500):
        raise UpdateError("manifest url must be https")
    try:
        sigb = base64.b64decode(sig, validate=True) if isinstance(sig, str) else b""
    except ValueError:
        sigb = b""
    msg = message(version, sha, size)
    if not any(ed25519.verify(bytes.fromhex(k), msg, sigb) for k in (keys or PUBLIC_KEYS)):
        raise UpdateError("manifest signature does not verify against the helper's key")
    return {"version": version, "sha256": sha, "size": size, "url": url, "signature": sig,
            "published": m.get("published") if isinstance(m.get("published"), str) else None}


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "redirect away from https refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HttpsOnly)


def http_get(url, etag=None, timeout=20):
    """GET over https: (status, headers dict, response object or None). 304 gives (304, {}, None)."""
    if not url.startswith("https://"):
        raise UpdateError(f"refusing a non-https address: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": f"ballxpit-helper/{VERSION}",
                                               **({"If-None-Match": etag} if etag else {})})
    try:
        r = _opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, {}, None
        raise UpdateError(f"{url}: answer {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"{url}: {getattr(e, 'reason', e)}")
    return r.status, {k.lower(): v for k, v in r.headers.items()}, r


def spawn_exe(exe, args, env, new_console=True):
    """Start the new helper in a console of its own (this one's closes when it exits), so its window or its token and
    Ctrl+C stay on screen. PYINSTALLER_RESET_ENVIRONMENT makes a one-file build start as a fresh program instead of
    taking over this one's unpacked files. BXP_REPO is this helper's own (its unpacked folder, deleted when it exits):
    never handed on (v0.2.51 -> v0.2.52: the new helper's replay check looked for the game data there, exit 101)."""
    env = {k: v for k, v in dict(env, PYINSTALLER_RESET_ENVIRONMENT="1").items() if k != "BXP_REPO"}
    flags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
    return subprocess.Popen([exe] + list(args), env=env, cwd=os.path.dirname(exe), creationflags=flags,
                            close_fds=True)


def kill_tree(proc):
    """Stop a started helper and what it started: a one-file build is a small launcher plus the program itself, and
    the program holds the port and the file."""
    if os.name == "nt" and getattr(proc, "pid", None):
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(int(proc.pid))], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(10)
    except Exception:
        pass


def replace_retry(src, dst, secs=10, sleep=time.sleep):
    """os.replace, tried again for a few seconds: a program that was just stopped (or a virus scanner) can hold the
    file a moment longer."""
    end = time.monotonic() + secs
    while True:
        try:
            os.replace(src, dst)
            return
        except OSError:
            if time.monotonic() >= end:
                raise
            sleep(0.25)


class Updater:
    """Checks, downloads, swaps. `request_restart` (set by the caller) stops the service so the main thread can call
    `restart()`; everything else runs on the updater's own thread or in the HTTP handlers."""

    def __init__(self, cfg, cfg_path, exe, game_lock, active=None, get=http_get, spawn=spawn_exe,
                 clock=time.time, sleep=time.sleep, keys=None, version=VERSION, start_wait=START_WAIT):
        self.cfg, self.cfg_path, self.exe = cfg, cfg_path, os.path.abspath(exe)
        self.dir = os.path.dirname(self.exe)
        self.game_lock = game_lock
        if active is None:  # the packaged .exe on Windows, unless switched off for a test run (the release smoke test)
            active = bool(getattr(sys, "frozen", False)) and os.name == "nt" and not os.environ.get(NO_UPDATE_ENV)
        self.active = active
        self.get, self.spawn, self.clock, self.sleep = get, spawn, clock, sleep
        self.kill = kill_tree
        self._verified = (None, None)  # (manifest JSON text, parsed): verify each manifest once, not on every status
        self.keys = keys
        self.version = version
        self.start_wait = start_wait
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stop_event = threading.Event()
        self.phase = "idle"         # idle | checking | downloading | ready | restarting
        self.error = None
        self.checks = 0             # checks that have ended, well or not (check_now)
        self.request_restart = None  # callable: stop serving so the main thread runs restart()
        self.restart_args = []
        self.new_console = True      # spawn_exe gives the new helper a console of its own
        self.locked = False         # this updater holds game_lock (between try_restart and restart)
        self.retry_after = 0        # clock() before which no download or swap is tried (after a failed swap)
        self.state = self._load_state()

    # --- the state file (update-state.json beside the exe)
    def path(self, name):
        return os.path.join(self.dir, name)

    def _load_state(self):
        try:
            with open(self.path(STATE)) as f:
                s = json.load(f)
            return s if isinstance(s, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self):
        """Write update-state.json (one writer at a time: the updater thread and the HTTP handlers both save). A failure
        to write is noted, never raised: the state file is a cache."""
        with self.lock:
            try:
                text = json.dumps(dict(self.state), indent=1)
                tmp = self.path(f"{STATE}.{os.getpid()}.tmp")
                with open(tmp, "w") as f:
                    f.write(text)
                replace_retry(tmp, self.path(STATE), secs=5, sleep=self.sleep)
            except (OSError, ValueError, TypeError, RuntimeError) as e:
                self.error = f"could not write {STATE}: {e}"

    @property
    def auto(self):
        return self.cfg.get("auto_update", True) is not False

    def set_auto(self, on):
        from . import config
        self.cfg["auto_update"] = bool(on)
        if self.cfg_path:
            config.set_value("auto_update", bool(on), self.cfg_path)
        if on:
            self.wake.set()

    def manifest(self):
        """The last manifest, verified again (the state file is only a cache), or None."""
        raw = self.state.get("manifest")
        if not raw:
            return None
        try:
            text = json.dumps(raw, sort_keys=True)
        except (TypeError, ValueError):
            return None
        if self._verified[0] == text:
            return self._verified[1]
        try:
            m = parse_manifest(text.encode(), self.keys)
        except UpdateError:
            m = None
        self._verified = (text, m)
        return m

    def available(self):
        m = self.manifest()
        if not m or not newer(m["version"], self.version):
            return None
        if _dict(self.state.get("failed")).get("version") == m["version"]:
            return None
        return m

    def status(self):
        """For /api/status (update) and the status window."""
        m = self.manifest()
        av = self.available()
        last = _dict(self.state.get("last")) or None
        if last and last.get("to") != self.version:
            last = None
        return {"version": self.version, "active": self.active, "auto": self.auto, "phase": self.phase,
                "latest": m["version"] if m else None, "available": av["version"] if av else None,
                "staged": bool(av and self._staged_ok(av, quick=True)), "checked_at": self.state.get("checked_at"),
                "updated": last, "failed": _dict(self.state.get("failed")) or None, "error": self.error}

    # --- check and download
    def check(self):
        """Fetch the manifest (ETag); keep it when it verifies. Returns the manifest in use, or None."""
        url = self.cfg.get("update_url") or MANIFEST_URL
        self.phase = "checking"
        try:
            code, headers, body = self.get(url, self.state.get("etag") if self.state.get("manifest") else None)
            if code == 304 and self.state.get("manifest"):
                self.state["checked_at"] = self.clock()
            else:
                try:
                    raw = body.read(MAX_MANIFEST + 1) if body is not None else b""
                except Exception as e:  # a timeout or a dropped connection while reading
                    raise UpdateError(f"reading the manifest: {type(e).__name__}: {e}")
                finally:
                    _close(body)
                parse_manifest(raw, self.keys)
                self.state.update(manifest=json.loads(raw), etag=headers.get("etag"), checked_at=self.clock())
            self.error = None
            self._save_state()
            return self.manifest()
        except UpdateError as e:
            self.error = f"check: {e}"
            raise
        finally:
            self.phase = "idle"
            self.checks += 1

    def _staged_ok(self, m, quick=False):
        p = self.path(STAGED)
        try:
            if os.path.getsize(p) != m["size"]:
                return False
        except OSError:
            return False
        if quick:
            return self.state.get("staged") == m["sha256"]
        return sha256_file(p) == m["sha256"]

    def download(self, m):
        """Download `m` beside the exe and stage it once its size and SHA-256 match the signed manifest."""
        if self._staged_ok(m):
            self.state["staged"] = m["sha256"]
            self._save_state()
            return self.path(STAGED)
        self.phase = "downloading"
        part = self.path(PARTIAL)
        body = None
        try:
            code, _, body = self.get(m["url"])
            if code != 200 or body is None:
                raise UpdateError(f"download: answer {code}")
            h, n = hashlib.sha256(), 0
            with open(part, "wb") as f:
                while True:
                    try:
                        chunk = body.read(1 << 16)
                    except Exception as e:  # timeout, IncompleteRead, connection reset
                        raise UpdateError(f"download broke off: {type(e).__name__}: {e}")
                    if not chunk:
                        break
                    n += len(chunk)
                    if n > m["size"]:
                        raise UpdateError(f"download is larger than the signed size {m['size']}")
                    h.update(chunk)
                    f.write(chunk)
            if n != m["size"]:
                raise UpdateError(f"download is {n} bytes, the signed size is {m['size']}")
            _close(body)
            if h.hexdigest() != m["sha256"]:
                raise UpdateError("download SHA-256 does not match the signed one")
            os.replace(part, self.path(STAGED))
            self.state["staged"] = m["sha256"]
            self.error = None
            self._save_state()
            return self.path(STAGED)
        except UpdateError as e:
            self.error = str(e)
            raise
        finally:
            _close(body)
            _remove(part)
            self.phase = "idle"

    # --- the swap
    def try_restart(self):
        """Between jobs only: take the job lock without waiting and ask the main thread to restart. True when asked."""
        if not (self.pending() and self.request_restart):
            return False
        if not self.game_lock.acquire(blocking=False):
            return False  # a job is running: try again later
        self.phase = "restarting"
        self.locked = True
        self.request_restart()
        return True

    def restart(self):
        """Swap in the staged version and start it. True: the new helper is up, this process should exit. False:
        nothing changed on disk (or it was put back) and this helper serves on. Holds the job lock throughout and
        releases it only when it serves on."""
        interrupted, ok = None, False
        try:
            ok = self._restart()
        except BaseException as e:  # never take the helper down: it serves on, the files as they were (Ctrl+C too)
            self.error = f"update not installed: {type(e).__name__}: {e}"
            ok = False
            if not isinstance(e, Exception):
                interrupted = e
        try:
            if not ok:
                if not os.path.exists(self.exe) and os.path.exists(self.path(PREVIOUS)):
                    try:
                        replace_retry(self.path(PREVIOUS), self.exe, sleep=self.sleep)
                    except OSError:
                        pass
                self._swap_failed()
            if interrupted is not None:
                raise interrupted
            return ok
        finally:
            if not ok:  # serving on: jobs may start again. After a swap the lock stays held until this one exits.
                self.phase = "idle" if self.phase == "restarting" else self.phase
                if self.locked:
                    self.locked = False
                    self.game_lock.release()

    def _swap_failed(self):
        """A swap that did not happen (files held, staged file gone or changed, ...): wait RETRY_EVERY before the next
        try, and after MAX_SWAP_TRIES of one version give it up, as a version that fails its start check is."""
        self.retry_after = self.clock() + RETRY_EVERY
        m = self.manifest()
        if not m or _dict(self.state.get("failed")).get("version") == m["version"]:
            return
        tries = self.state.get("swap_tries") or {}
        n = tries.get(m["version"], 0) + 1 if isinstance(tries, dict) else 1
        self.state["swap_tries"] = {m["version"]: n}
        if n >= MAX_SWAP_TRIES:
            self.state["failed"] = {"version": m["version"], "at": self.clock(),
                                    "why": f"could not be installed ({self.error})"}
        self._save_state()

    def _restart(self):
        m = self.available()
        if not m:
            return False
        # no longer "staged" for anyone reading the state file now (a second start of the helper): set again only
        # by a full check (download())
        self.state.pop("staged", None)
        self._save_state()
        if not self._staged_ok(m):  # checked in full right before it runs
            self.error = "the staged update does not match the signed manifest; downloading it again"
            _remove(self.path(STAGED))
            return False
        exe, staged, prev = self.exe, self.path(STAGED), self.path(PREVIOUS)
        nonce = secrets.token_hex(16)
        self.state.pop("started", None)
        self._save_state()
        try:
            _remove(prev)
            os.replace(exe, prev)         # allowed for a running program on Windows
        except OSError as e:
            self.error = f"could not set the running version aside: {e}"
            return False
        try:
            os.replace(staged, exe)
        except OSError as e:
            replace_retry(prev, exe, sleep=self.sleep)
            self.error = f"could not move the new version in: {e}"
            return False
        self.state.pop("staged", None)
        self._save_state()
        args = [a for a in self.restart_args] + ["--updated-from", self.version]
        proc, interrupted = None, None
        try:
            proc = self.spawn(exe, args, dict(os.environ, **{NONCE_ENV: nonce}), self.new_console)
            if self._wait_started(m["version"], nonce, proc):
                return True  # the new one wrote "started" and "last"; this one leaves the state file alone now
            why = "did not pass its start check"
        except BaseException as e:  # Ctrl+C included: put this version back first, then stop
            why = f"could not be started ({type(e).__name__}: {e})"
            if not isinstance(e, Exception):
                interrupted = e
        # roll back: stop it, put this version back, never try that version again
        if proc is not None:
            self.kill(proc)
        _remove(self.path(FAILED))
        try:
            replace_retry(exe, self.path(FAILED), sleep=self.sleep)
        except OSError:
            pass
        try:
            replace_retry(prev, exe, sleep=self.sleep)
        except OSError as e:  # should not happen: say where the working copy is
            why += f"; putting this version back failed ({e}): it is {prev}"
        self.state = self._load_state()
        self.state.pop("staged", None)
        if interrupted is None:  # the user's Ctrl+C is not the new version's fault
            self.state["failed"] = {"version": m["version"], "at": self.clock(), "why": why}
        self.error = f"v{m['version']} {why}; staying on v{self.version}"
        self._save_state()
        if interrupted is not None:
            raise interrupted
        return False

    def _wait_started(self, version, nonce, proc):
        end = self.clock() + self.start_wait
        while self.clock() < end:
            s = self._load_state().get("started") or {}
            if s.get("version") == version and s.get("nonce") == nonce:
                return True
            if proc.poll() is not None:
                return False
            self.sleep(0.25)
        return False

    # --- the background thread
    def pending(self):
        """A verified staged update this helper may install now (auto on, or asked for by hand), not while backing off
        after a failed swap."""
        m = self.available()
        return bool(m and self.clock() >= self.retry_after and (self.auto or self.state.get("install") == m["version"]) and self._staged_ok(m, quick=True))

    def loop(self):
        """Check now and then; download when auto (or asked); restart between jobs once staged."""
        if not self.active:
            return
        self.stop_event.wait(START_DELAY)
        next_check = 0
        while not self.stop_event.is_set():
            now = self.clock()
            if now >= next_check or self.wake.is_set():
                self.wake.clear()
                try:
                    self.check()
                    next_check = now + CHECK_EVERY
                except Exception as e:  # never let one bad answer stop the updater for the life of the helper
                    if not isinstance(e, UpdateError):
                        self.error = f"check: {type(e).__name__}: {e}"
                    self.phase = "idle"
                    next_check = now + RETRY_EVERY
            wait = next_check - now
            m = self.available()
            if m and (self.auto or self.state.get("install") == m["version"]) and self.clock() < self.retry_after:
                wait = min(wait, max(1, self.retry_after - self.clock()))
            elif m and (self.auto or self.state.get("install") == m["version"]):
                try:
                    self.download(m)
                    if self.try_restart():
                        return
                    wait = min(wait, IDLE_EVERY)
                except Exception as e:
                    if not isinstance(e, UpdateError):
                        self.error = f"download: {type(e).__name__}: {e}"
                    self.phase = "idle"
                    wait = min(wait, RETRY_EVERY)
            self.wake.wait(max(1, wait))

    def site_connected(self):
        """A page of the website just connected (or came back): look for an update now, unless one was just looked for."""
        if self.active and self.phase == "idle" and self.clock() - (self.state.get("checked_at") or 0) >= CONNECT_EVERY:
            self.wake.set()

    def check_now(self):
        """Look for an update now; returns the count `checks` is past once that check has ended."""
        n = self.checks
        self.error = None
        self.wake.set()
        return n

    def install_now(self):
        """The site's "Install now": download and restart between jobs even with auto off."""
        m = self.available()
        if not m:
            return False
        self.state["install"] = m["version"]
        self._save_state()
        self.wake.set()
        return True

    def start(self):
        if self.active:
            threading.Thread(target=self.loop, name="updater", daemon=True).start()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _dict(v):
    """A state-file entry that should be an object, or {} (the file is a cache a person may have edited)."""
    return v if isinstance(v, dict) else {}


def _close(body):
    try:
        if body is not None and hasattr(body, "close"):
            body.close()
    except Exception:
        pass


def _remove(p):
    try:
        os.remove(p)
    except OSError:
        pass


def mark_started(home, updated_from, version=VERSION, environ=None, clock=time.time):
    """The new version's start check passed (it serves): tell the old one, which waits for this, with its nonce, and
    note "updated from ... to ..." for the site and the status window."""
    nonce = (environ if environ is not None else os.environ).get(NONCE_ENV)
    if not nonce or not updated_from:
        return False
    p = os.path.join(home, STATE)
    try:
        with open(p) as f:
            s = json.load(f)
        if not isinstance(s, dict):
            s = {}
    except (OSError, ValueError):
        s = {}
    s["started"] = {"version": version, "nonce": nonce, "pid": os.getpid(), "at": clock()}
    s["last"] = {"from": updated_from, "to": version, "at": clock()}
    s.pop("failed", None)
    s.pop("install", None)
    tmp = f"{p}.{os.getpid()}.tmp"  # its own temp file: the old helper writes the state too
    try:
        with open(tmp, "w") as f:
            json.dump(s, f, indent=1)
        # the old helper reads this file every 0.25 s (and a virus scanner may look at it): on Windows a replace
        # fails while it is open, so try again for a while rather than lose this version to a sharing violation
        replace_retry(tmp, p, secs=20)
    except OSError as e:
        print(f"update: could not confirm the start ({e}); the previous version will take over again", file=sys.stderr)
        _remove(tmp)
        return False
    return True


def cleanup(home):
    """At start: a half-finished download is thrown away."""
    _remove(os.path.join(home, PARTIAL))
