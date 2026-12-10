"""The local HTTP service (docs/contracts.md section 2). Binds 127.0.0.1 only; every request needs the token."""
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import VERSION
from .gameart import CharacterArt
from .gamemodels import Models
from .host import HostError
from . import control, cpu
from . import search as websearch
from .jobs import Busy, save_layout
from .live import LiveError, LiveView

ALLOWED_ORIGINS = {"https://ballxpit.alldonesites.com"}
LOCAL_ORIGIN = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d{1,5})?$")
MAX_BODY = 2 * 1024 * 1024
MAX_SEARCH_BODY = 32 * 1024 * 1024  # POST /api/search carries the whole town the page loaded
JOB_PATH = re.compile(r"^/api/job/([0-9A-Za-z_-]+)(/screenshot|/video|/report)?$")
RANGE = re.compile(r"^bytes=(\d{0,15})-(\d{0,15})$")
ART_PATH = re.compile(r"^/api/art/character/(k[A-Za-z0-9]{1,40})\.png$")
MODEL_PATH = re.compile(r"^/api/assets/model/(k[A-Za-z0-9]{1,40})\.glb$")
TEXTURE_PATH = re.compile(r"^/api/assets/texture/([A-Za-z0-9_.-]{1,80})\.png$")


PAIR_TTL = 300        # seconds a pairing code stays good: long enough for a browser to start
PAIR_MAX_FAILS = 20   # wrong codes before every open code is thrown away
HELLO_TTL = 60        # seconds a handshake nonce stays good


def prove(token, role, challenge):
    """HMAC-SHA256 of `role|challenge` keyed with the token: shows the token is known without sending it."""
    import hashlib
    return hmac.new((token or "").encode(), f"{role}|{challenge}".encode(), hashlib.sha256).hexdigest()


def origin_allowed(origin):
    return origin in ALLOWED_ORIGINS or bool(LOCAL_ORIGIN.match(origin or ""))


class Pairing:
    """One-time codes that let the page fetch the token, so the helper can open the site already connected.

    The helper opens `<site>#pair=<code>`: the code rides in the URL fragment, which the browser never sends to the
    site, and the page swaps it at once for the token (POST /api/pair) and clears the fragment. A code works once,
    for PAIR_TTL seconds, and only from an allowed origin; the long-lived token never appears in a URL or a log.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.codes = {}
        self.nonces = {}  # handshake nonces given out by /api/hello, single use, HELLO_TTL seconds
        self.fails = 0
        self.lock = threading.Lock()

    # A second start of the helper asks the running one for a code. It must not send the token to whatever holds
    # the port, so both sides prove they know it without sending it: /api/hello answers HMAC(token, "helper|" + the
    # caller's challenge) and a nonce; /api/pair/new wants HMAC(token, "client|" + that nonce).
    def hello(self, token, challenge):
        nonce = secrets.token_urlsafe(18)
        with self.lock:
            now = self.clock()
            self.nonces = {n: t for n, t in self.nonces.items() if t > now}
            if len(self.nonces) > 64:
                self.nonces.clear()
            self.nonces[nonce] = now + HELLO_TTL
        return {"nonce": nonce, "proof": prove(token, "helper", challenge)}

    def check_client(self, token, nonce, proof):
        with self.lock:
            t = self.nonces.pop(nonce or "", None)
        return bool(t and t > self.clock() and hmac.compare_digest(prove(token, "client", nonce), proof or ""))

    def new_code(self):
        code = secrets.token_urlsafe(18)
        with self.lock:
            now = self.clock()
            self.codes = {c: t for c, t in self.codes.items() if t > now}
            self.codes[code] = now + PAIR_TTL
        return code

    def redeem(self, code):
        with self.lock:
            now = self.clock()
            for c, t in list(self.codes.items()):
                if hmac.compare_digest(c.encode(), (code or "").encode()):
                    del self.codes[c]
                    return t > now
            self.fails += 1
            if self.fails >= PAIR_MAX_FAILS:  # someone is guessing: nothing open is worth keeping
                self.codes.clear()
                self.fails = 0
            return False


GONE_AFTER = 180       # seconds without a request before the next one counts as the page connecting again


class Activity:
    """What the status window shows about the page: when it last asked something, and from where."""

    def __init__(self):
        self.last_seen = None    # time.time() of the last request with the right token
        self.origin = None
        self.paired = 0          # pairing codes redeemed since start
        self.last_error = None
        self.on_connect = None   # called when a page asks for the first time, or again after GONE_AFTER

    def seen(self, origin):
        now, last = time.time(), self.last_seen
        self.last_seen = now
        if self.on_connect and (last is None or now - last > GONE_AFTER):
            self.on_connect()
        if origin:
            self.origin = origin


CPU = cpu.CpuMeter()


class Handler(BaseHTTPRequestHandler):
    server_version = f"ballxpit-helper/{VERSION}"
    game = None    # set by make_server
    token = None
    quiet = False
    pairing = None
    activity = None
    art = None     # the game's character art from the install on this PC (gameart.py)
    models = None  # the game's building models from the install on this PC (gamemodels.py)
    live = None    # the live picture of the game window (live.py)
    updater = None  # the self-update (update.py); None in the fake and the tests that do not need it

    # --- plumbing
    def log_message(self, fmt, *args):
        if not self.quiet:
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def cors(self):
        origin = self.headers.get("Origin")
        if origin and origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Expose-Headers", "X-Save-Sha1, X-Live-Window, Content-Range")

    def send(self, code, body=b"", ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_file_range(self, path, ctype):
        """A file with HTTP Range support (a video element seeks with it)."""
        size = os.path.getsize(path)
        start, end, code = 0, size - 1, 200
        m = RANGE.match(self.headers.get("Range") or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                return self.send(416, b"", "video/mp4", {"Content-Range": f"bytes */{size}"})
            code = 206
        f = open(path, "rb")  # before the headers: a file gone now is a JSON error, not a broken video
        try:
            self._send_range_headers(code, ctype, start, end, size)
        except OSError:  # the player already went away
            f.close()
            self.close_connection = True
            return
        with f:
            if self.command == "HEAD":
                return
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(1 << 18, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except OSError:  # the player closed or seeked the video: never a JSON error after the headers
                self.close_connection = True

    def _send_range_headers(self, code, ctype, start, end, size):
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def error(self, code, msg, **kw):
        self.send(code, dict({"error": msg}, **kw))

    def gate(self):
        """Origin, Host and token checks for every non-preflight request. True when the request may go on."""
        origin = self.headers.get("Origin")
        if origin and not origin_allowed(origin):
            self.error(403, "origin not allowed")
            return False
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):  # DNS rebinding: a page on another name cannot reach us
            self.error(403, "host not allowed")
            return False
        given = self.headers.get("X-Helper-Token") or ""
        if not hmac.compare_digest(given.encode(), (self.token or "").encode()) or not self.token:
            self.error(401, "missing or wrong X-Helper-Token")
            return False
        if origin:  # a page in a browser (a second start of the helper sends no Origin)
            self.activity.seen(origin)
        return True

    def pair(self):
        """POST /api/pair { code }: swap a one-time code for the token. Needs an allowed Origin (a browser page) and
        the loopback Host, but no token: getting the token is the point."""
        origin = self.headers.get("Origin")
        if not origin or not origin_allowed(origin):
            return self.error(403, "origin not allowed")
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):
            return self.error(403, "host not allowed")
        try:
            code = str(self.body_json().get("code") or "")
        except (ValueError, json.JSONDecodeError) as e:
            return self.error(400, f"bad JSON body: {e}")
        if not code or not self.pairing.redeem(code):
            return self.error(401, "pairing code expired or already used")
        self.activity.paired += 1
        self.activity.seen(origin)
        return self.send(200, {"token": self.token, "version": VERSION})

    def body_json(self, limit=MAX_BODY):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("body too large")
        raw = self.rfile.read(n) if n else b"{}"
        d = json.loads(raw or b"{}")
        if not isinstance(d, dict):
            raise ValueError("body must be a JSON object")
        return d

    # --- methods
    def do_OPTIONS(self):
        origin = self.headers.get("Origin")
        if not origin or not origin_allowed(origin):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self.cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Helper-Token, Range")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self.gate():
            return
        url = urlparse(self.path)
        path = url.path
        g = self.game
        try:
            if path == "/api/status":
                st = dict(g.status(), controls=control.capabilities(g))
                st["cpu"] = True  # GET /api/cpu answers: the site asks it only when this says so (no 404s from older helpers)
                st["save_stamp"] = True  # GET /api/save/stamp answers: the site watches the save with it (else with this status)
                st["harvests"] = True  # GET /api/harvests answers: harvests in real time (helper/harvestlog.py)
                # "Find a better layout" runs here, natively, on every core (helper/search.py): bxp web-search
                st["search"] = websearch.available()
                st["search_rounds"] = websearch.rounds_available()
                overlay = getattr(g, "overlay", None)
                if overlay is not None and overlay.available:  # the panel on top of the game: a switch on the site
                    st["overlay"] = overlay.on
                    st["panel_test"] = sys.platform == "win32"   # POST /api/paneltest answers (helper/paneltest.py)
                if self.updater:
                    st["update"] = self.updater.status()
                return self.send(200, st)
            if path.startswith("/api/search/"):  # a search's reports: ?since=N,N,... (one per seed)
                # one number per seed, in order (anything else counts as 0, so the others keep their places)
                raw = parse_qs(url.query).get("since", [""])[0]
                since = [int(x) if x.strip().isdigit() else 0 for x in raw.split(",")] if raw else []
                try:
                    return self.send(200, websearch.SEARCHES.poll(path[len("/api/search/"):], since))
                except KeyError:
                    return self.error(404, "no such search (ended, or the helper restarted)")
            if path == "/api/cpu":  # whole-machine CPU use since the last call (helper/cpu.py), read-only
                return self.send(200, CPU.sample())
            if path == "/api/update":
                if not self.updater:
                    return self.error(404, "this helper does not update itself")
                return self.send(200, self.updater.status())
            if path == "/api/save/stamp":  # size and write time of the save: the site re-reads it when this changes
                return self.send(200, g.save_stamp())
            if path == "/api/save":
                data = g.read_save()
                import hashlib
                return self.send(200, data, "application/octet-stream",
                                 {"Content-Disposition": 'attachment; filename="meta1.yankai"',
                                  "X-Save-Sha1": hashlib.sha1(data).hexdigest()})
            if path == "/api/backups":
                return self.send(200, g.backups())
            if path == "/api/harvests":  # [[write time, harvests], ...]: the site's harvests a real day
                return self.send(200, g.harvests())
            if path == "/api/autoharvest":  # the auto-harvest switch and what it is doing (helper/autoharvest_player.py)
                auto = getattr(g, "auto", None)
                if auto is None:
                    return self.send(200, {"on": False, "supported": False,
                                           "why_unsupported": "this helper has no auto-harvest"})
                return self.send(200, auto.status())
            if path == "/api/art/characters":
                return self.send(200, self.art.manifest())
            m = ART_PATH.match(path)
            if m:
                img = self.art.png(m.group(1))
                if img is None:
                    return self.error(404, "no art for this character in the game's files")
                return self.send(200, img, "image/png")
            if path == "/api/assets":
                return self.send(200, self.models.manifest())
            if path == "/api/assets/scene.glb":
                glb = self.models.scene()
                if glb is None:
                    return self.error(404, "no town scene in the game's files")
                return self.send(200, glb, "model/gltf-binary")
            m = MODEL_PATH.match(path)
            if m:
                q = parse_qs(url.query)
                lvl = q.get("lvl", [""])[0]
                glb = self.models.model(m.group(1), int(lvl) if lvl.isdigit() else None)
                if glb is None:
                    return self.error(404, "no model for this building in the game's files")
                return self.send(200, glb, "model/gltf-binary")
            m = TEXTURE_PATH.match(path)
            if m:
                img = self.models.texture(m.group(1))
                if img is None:
                    return self.error(404, "no such texture in the game's files")
                return self.send(200, img, "image/png")
            if path == "/api/live":
                return self.send(200, self.live.info())
            if path == "/api/live/frame":
                q = parse_qs(url.query)
                w = q.get("w", [""])[0]
                try:
                    img, meta = self.live.frame(int(w) if w.isdigit() else None)
                except LiveError as e:
                    return self.error(409, str(e))
                if img is None:
                    return self.error(404, meta.get("note") or "the game window is not open", window=meta.get("window"))
                return self.send(200, img, meta.get("type") or "image/png",
                                 {"X-Live-Window": ",".join(str(v) for v in meta.get("window") or [])})
            m = JOB_PATH.match(path)
            if m:
                job = g.job(m.group(1))
                if not job:
                    return self.error(404, "no such job")
                if m.group(2) == "/video":
                    p = control.recording(job)
                    if not p:
                        return self.error(404, "no recording for this job")
                    return self.send_file_range(p, "video/mp4")
                if m.group(2) == "/report":   # Report a bug on the site: the job as a zip, user folder names taken out
                    from . import bugreport
                    save = parse_qs(url.query).get("save", ["0"])[0] == "1"
                    data, _ = bugreport.build(os.path.join(g.jobs_dir, m.group(1)), job, include_save=save,
                                              version=VERSION)
                    return self.send(200, data, "application/zip")
                if m.group(2):
                    p = os.path.join(g.jobs_dir, m.group(1), "screenshot.png")
                    if not os.path.exists(p):
                        return self.error(404, "no screenshot for this job")
                    with open(p, "rb") as f:  # the last look kept: PNG, or JPEG (the main menu's, a quick look)
                        img = f.read()
                    return self.send(200, img, "image/jpeg" if img[:2] == b"\xff\xd8" else "image/png")
                return self.send(200, job)
            return self.error(404, "not found")
        except HostError as e:
            return self.error(502, f"game PC: {e}")
        except Exception as e:
            traceback.print_exc()
            return self.error(500, str(e))

    def handshake(self, path):
        """/api/hello and /api/pair/new: for another start of the helper on this PC, never for a page."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if self.headers.get("Origin") or host not in ("127.0.0.1", "localhost") or not self.token:
            return self.error(403, "not for pages")
        try:
            body = self.body_json()
        except (ValueError, json.JSONDecodeError) as e:
            return self.error(400, f"bad JSON body: {e}")
        if path == "/api/hello":
            challenge = str(body.get("challenge") or "")
            if not 16 <= len(challenge) <= 128:
                return self.error(400, "challenge must be 16 to 128 characters")
            return self.send(200, self.pairing.hello(self.token, challenge))
        if not self.pairing.check_client(self.token, str(body.get("nonce") or ""), str(body.get("proof") or "")):
            return self.error(401, "handshake failed")
        return self.send(200, {"code": self.pairing.new_code()})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/pair":
            return self.pair()
        if path in ("/api/hello", "/api/pair/new"):
            return self.handshake(path)
        if not self.gate():
            return
        g = self.game
        try:
            body = self.body_json(MAX_SEARCH_BODY if path == "/api/search" else MAX_BODY)
        except (ValueError, json.JSONDecodeError) as e:
            return self.error(400, f"bad JSON body: {e}")
        try:
            if path == "/api/search":  # {"town": ..., "runs": [opts, ...]}: "Find a better layout" on this PC
                try:
                    return self.send(202, {"id": websearch.SEARCHES.start(body.get("town"), body.get("runs"), beside=body.get("beside") is True)})
                except websearch.SearchError as e:
                    return self.error(400, str(e))
            if path.startswith("/api/search/") and path.endswith("/stop"):
                websearch.SEARCHES.stop(path[len("/api/search/"):-len("/stop")], soft=body.get("soft") is True)
                return self.send(200, {"stopped": True})
            if path == "/api/check":
                if "plan" not in body:
                    return self.error(400, "body needs a plan")
                return self.send(200, g.check(body["plan"]))
            if path == "/api/buy/check":  # {buys, plan?}: the purchases checked on the save as it is, nothing written
                return self.send(200, g.check_buy(body.get("buys"), body.get("plan")))
            if path == "/api/buy":  # {buys, plan?}: save and quit the game, write the purchases, start it again
                job = g.start_buy(body.get("buys"), body.get("plan"), relaunch=bool(body.get("relaunch", True)),
                                  done_escape=body.get("done_escape") is not False)
                return self.send(202, {"job": job.id})
            if path == "/api/apply":
                if "plan" not in body:
                    return self.error(400, "body needs a plan")
                job = g.start_apply(body["plan"], relaunch=bool(body.get("relaunch", True)),
                                    done_escape=body.get("done_escape") is not False)
                return self.send(202, {"job": job.id})
            if path == "/api/harvest":
                if "plan" not in body:
                    return self.error(400, "body needs a plan")
                opts = body.get("options")  # anything but an object: refused by harvest.options as it was
                job = g.start_harvest(body["plan"], dict({"done_escape": True}, **opts) if isinstance(opts, dict)
                                      else opts or {"done_escape": True})
                return self.send(202, {"job": job.id})
            if path == "/api/autoharvest":  # {"on": true|false}: OFF unless the player switches it on
                auto = getattr(g, "auto", None)
                if auto is None or not isinstance(body.get("on"), bool):
                    return self.error(400 if auto else 404, "body needs \"on\": true or false"
                                      if auto else "this helper has no auto-harvest")
                try:
                    return self.send(200, auto.set(body["on"]))
                except ValueError as e:  # cannot run here (not the game PC, or the screen-reading packages missing)
                    return self.error(409, str(e))
            if path == "/api/overlay":  # {"on": true|false}: the panel on top of the game (helper/overlay.py)
                overlay = getattr(g, "overlay", None)
                if overlay is None or not overlay.available:
                    return self.error(404, "this helper shows no panel on the game")
                if not isinstance(body.get("on"), bool):
                    return self.error(400, "body needs \"on\": true or false")
                overlay.set(body["on"])
                return self.send(200, {"overlay": overlay.on})
            if path == "/api/paneltest":  # {}: numbered panels over the game, one after another (helper/paneltest.py)
                if sys.platform != "win32" or not hasattr(g, "start_paneltest"):
                    return self.error(404, "this helper has no panel test")
                job = g.start_paneltest()
                return self.send(202, {"job": job.id})
            if path == "/api/paneltest/answer":  # {"job": id, "saw": [1, 3], "none": bool}: the player's answer
                j = (getattr(g, "jobs", None) or {}).get(str(body.get("job") or ""))
                if j is None or j.kind != "paneltest":
                    return self.error(404, "no such panel test")
                saw = body.get("saw")
                if not isinstance(saw, list):
                    return self.error(400, "body needs \"saw\": a list of numbers")
                from . import paneltest
                return self.send(200, paneltest.answer(j, saw, none=body.get("none") is True))
            if path == "/api/fixedframe":  # {"on": bool, "fps": number | null}: the fixed frame time and the site's rate
                return self.send(200, g.set_fixed_frame(body if isinstance(body, dict) else {}))
            if path == "/api/newlayout":
                job = control.start_new_layout(g, body.get("options") or {})
                return self.send(202, {"job": job.id})
            if path == "/api/update":
                return self.post_update(body)
            if path == "/api/restore":
                job = g.start_restore(str(body.get("id") or ""), relaunch=bool(body.get("relaunch", True)))
                return self.send(202, {"job": job.id})
            return self.error(404, "not found")
        except Busy as e:
            return self.error(409, "another job is running", job=str(e))
        except control.GameInUse as e:
            return self.error(409, str(e))
        except save_layout.SaveError as e:
            if type(e).__name__ == "PlanRefused":  # harvest.PlanRefused: the page offers "run anyway" (force), but not
                # for a build-first / unlock-first failure, which force true cannot override (refused "hard_rule")
                return self.error(400, str(e), refused="hard_rule" if getattr(e, "hard", False) else "not_acceptable")
            return self.error(400, str(e))
        except HostError as e:
            return self.error(502, f"game PC: {e}")
        except Exception as e:
            traceback.print_exc()
            return self.error(500, str(e))


    def post_update(self, body):
        """POST /api/update {auto?: bool, check?: true, install?: true}: switch automatic updates on or off, look for
        one now, or install the available one between jobs (also with auto off). Answers the update status."""
        u = self.updater
        if not u:
            return self.error(404, "this helper does not update itself")
        if "auto" in body:
            if not isinstance(body["auto"], bool):
                return self.error(400, "auto must be true or false")
            u.set_auto(body["auto"])
        if body.get("install") is True:
            if not u.active:
                return self.error(409, "only the .exe updates itself; from source, update with git")
            if not u.install_now():
                return self.error(409, "no newer version to install")
        elif body.get("check") is True:
            u.wake.set()
        return self.send(200, u.status())


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # the 3D view asks for a town's models at once, next to the status and live polling: with the default backlog (5)
    # Windows refuses the connections over it, and a refused model was drawn as the page's own for 30 s
    request_queue_size = 128
    # SO_REUSEADDR on Windows lets a second program bind a port already in use, so a second helper would start
    # beside the first one; ask for the port to ourselves there instead, so the second start sees it is taken.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            import socket
            self.socket.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
        super().server_bind()


def make_server(game, token, port=8766, quiet=False, updater=None):
    """The service; `srv.pairing` makes one-time codes for the site link, `srv.activity` says what the page did."""
    pairing, activity = Pairing(), Activity()
    if updater:
        activity.on_connect = updater.site_connected
    handler = type("BoundHandler", (Handler,), {"game": game, "token": token, "quiet": quiet,
                                                "pairing": pairing, "activity": activity,
                                                "art": CharacterArt(game), "models": Models(game),
                                                "live": LiveView(game), "updater": updater})
    srv = Server(("127.0.0.1", port), handler)
    srv.pairing, srv.activity = pairing, activity
    return srv
