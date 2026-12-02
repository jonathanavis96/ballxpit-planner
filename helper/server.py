"""The local HTTP service (docs/contracts.md section 2). Binds 127.0.0.1 only; every request needs the token."""
import hmac
import json
import os
import re
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import VERSION
from .host import HostError
from .jobs import Busy, save_layout

ALLOWED_ORIGINS = {"https://ballxpit.alldonesites.com"}
LOCAL_ORIGIN = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d{1,5})?$")
MAX_BODY = 2 * 1024 * 1024
JOB_PATH = re.compile(r"^/api/job/([0-9A-Za-z_-]+)(/screenshot)?$")


def origin_allowed(origin):
    return origin in ALLOWED_ORIGINS or bool(LOCAL_ORIGIN.match(origin or ""))


class Handler(BaseHTTPRequestHandler):
    server_version = f"ballxpit-helper/{VERSION}"
    game = None    # set by make_server
    token = None
    quiet = False

    # --- plumbing
    def log_message(self, fmt, *args):
        if not self.quiet:
            sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def cors(self):
        origin = self.headers.get("Origin")
        if origin and origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Expose-Headers", "X-Save-Sha1")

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
        return True

    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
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
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Helper-Token")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self.gate():
            return
        path = urlparse(self.path).path
        g = self.game
        try:
            if path == "/api/status":
                return self.send(200, g.status())
            if path == "/api/save":
                data = g.read_save()
                import hashlib
                return self.send(200, data, "application/octet-stream",
                                 {"Content-Disposition": 'attachment; filename="meta1.yankai"',
                                  "X-Save-Sha1": hashlib.sha1(data).hexdigest()})
            if path == "/api/backups":
                return self.send(200, g.backups())
            m = JOB_PATH.match(path)
            if m:
                job = g.job(m.group(1))
                if not job:
                    return self.error(404, "no such job")
                if m.group(2):
                    p = os.path.join(g.jobs_dir, m.group(1), "screenshot.png")
                    if not os.path.exists(p):
                        return self.error(404, "no screenshot for this job")
                    with open(p, "rb") as f:
                        return self.send(200, f.read(), "image/png")
                return self.send(200, job)
            return self.error(404, "not found")
        except HostError as e:
            return self.error(502, f"game PC: {e}")
        except Exception as e:
            traceback.print_exc()
            return self.error(500, str(e))

    def do_POST(self):
        if not self.gate():
            return
        path = urlparse(self.path).path
        g = self.game
        try:
            body = self.body_json()
        except (ValueError, json.JSONDecodeError) as e:
            return self.error(400, f"bad JSON body: {e}")
        try:
            if path == "/api/check":
                if "plan" not in body:
                    return self.error(400, "body needs a plan")
                return self.send(200, g.check(body["plan"]))
            if path == "/api/apply":
                if "plan" not in body:
                    return self.error(400, "body needs a plan")
                job = g.start_apply(body["plan"], relaunch=bool(body.get("relaunch", True)))
                return self.send(202, {"job": job.id})
            if path == "/api/restore":
                job = g.start_restore(str(body.get("id") or ""), relaunch=bool(body.get("relaunch", True)))
                return self.send(202, {"job": job.id})
            return self.error(404, "not found")
        except Busy as e:
            return self.error(409, "another job is running", job=str(e))
        except save_layout.SaveError as e:
            return self.error(400, str(e))
        except HostError as e:
            return self.error(502, f"game PC: {e}")
        except Exception as e:
            traceback.print_exc()
            return self.error(500, str(e))


def make_server(game, token, port=8766, quiet=False):
    handler = type("BoundHandler", (Handler,), {"game": game, "token": token, "quiet": quiet})
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    srv.daemon_threads = True
    return srv
