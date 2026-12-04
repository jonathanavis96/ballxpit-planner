"""The double-click start: open the web app already connected, then show that the helper runs until it is closed: an icon
by the clock in ballxpit-helper.exe (helper/tray.py), from source a small status window (StatusWindow).

`ballxpit-helper.exe` with no arguments (and `python -m helper --open --window`) comes here. The site is opened at
`<site_url>#pair=<one-time code>`; the page swaps the code for the token (server.Pairing), so nobody copies a token.
The "window" is the program's own console, shrunk and redrawn in place: no GUI toolkit to bundle, and the command
line (`ballxpit-helper.exe status`, `--setup`) keeps working the same way.
"""
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

from . import VERSION, config

DEFAULT_PORT = 8766
WIDTH = 62


def site_link(site_url, code, port=DEFAULT_PORT):
    """`<site>#pair=<code>` (and `&port=N` when not the default). Fragment, not query: never sent to any server."""
    base = (site_url or "").split("#", 1)[0]
    frag = f"pair={code}" + (f"&port={port}" if port != DEFAULT_PORT else "")
    return f"{base}#{frag}"


def open_site(site_url, code, port=DEFAULT_PORT, opener=None):
    """Open the one-time link in the browser (opener None: webbrowser.open, looked up at the call so a test can stand
    in for the browser)."""
    try:
        return bool((opener or webbrowser.open)(site_link(site_url, code, port)))
    except Exception:
        return False


def ask_running(port, token, timeout=3):
    """When the port is taken: is it this helper, already running? Then ask it for a fresh pairing code.
    Returns the code, or None when something else holds the port. The token is never sent: the listener must first
    prove it knows it (server.Pairing.hello), and only then do we prove the same back."""
    import secrets

    from .server import prove

    def post(path, body):
        r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST",
                                   headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read())

    try:
        challenge = secrets.token_urlsafe(24)
        hello = post("/api/hello", {"challenge": challenge})
        if not hmac.compare_digest(prove(token, "helper", challenge), str(hello.get("proof") or "")):
            return None  # not our helper: tell it nothing
        nonce = str(hello.get("nonce") or "")
        return post("/api/pair/new", {"nonce": nonce, "proof": prove(token, "client", nonce)}).get("code")
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        return None


def _ago(t):
    if not t:
        return "never"
    s = int(time.time() - t)
    if s < 60:
        return f"{s} s ago"
    if s < 3600:
        return f"{s // 60} min ago"
    return time.strftime("%H:%M", time.localtime(t))


def _cut(text, n, keep_end=True):
    """Fit `text` in n characters: paths keep their end, messages their start."""
    text = str(text)
    if len(text) <= n:
        return text
    return "..." + text[-(n - 3):] if keep_end else text[:n - 3] + "..."


def make_window(game, srv, cfg, port, site_url, updater=None, cfg_path=None):
    """What shows that the helper runs: the icon by the clock in ballxpit-helper.exe, the status window from source."""
    if config.FROZEN and os.name == "nt":
        from .tray import TrayApp
        return TrayApp(game, srv, cfg, port, site_url, updater=updater, cfg_path=cfg_path)
    return StatusWindow(game, srv, cfg, port, site_url, updater=updater)


class StatusWindow:
    """Polls the game's status now and then, and redraws a few lines in place. Keys: O opens the planner again
    (with a fresh code), T shows the token for pasting by hand, Q stops the helper."""

    def __init__(self, game, srv, cfg, port, site_url, opener=None, out=None, updater=None):
        self.game, self.srv, self.cfg, self.port, self.site = game, srv, cfg, port, site_url
        self.updater = updater
        self.opener = opener
        self.out = out or sys.stdout
        self.status = None
        self.status_error = None
        self.status_at = 0
        self.show_token = False
        self.note = ""
        self.note_at = 0
        self.stop = threading.Event()
        self.quit = False  # Q or Ctrl+C: the user stopped the helper (not the updater)
        self.tty = bool(getattr(self.out, "isatty", lambda: False)())
        self.last_text = None

    # --- console plumbing (Windows conhost or any ANSI terminal)
    def setup_console(self):
        if os.name == "nt":
            try:
                import ctypes
                k = ctypes.windll.kernel32
                k.SetConsoleTitleW("BALL x PIT helper")
                h = k.GetStdHandle(-11)
                mode = ctypes.c_uint32()
                if k.GetConsoleMode(h, ctypes.byref(mode)):
                    k.SetConsoleMode(h, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
            except Exception:
                pass
            if self.tty:  # shrink the console to a small window (fixed arguments, no shell)
                import subprocess
                subprocess.run(["mode.com", "con:", f"cols={WIDTH + 2}", "lines=15"], shell=False, check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif self.tty:
            self.out.write("\x1b]0;BALL x PIT helper\x07")

    def key(self):
        """A pressed key, lower case, or None. Windows only; elsewhere the window just shows the status."""
        if os.name != "nt":
            return None
        try:
            import msvcrt
            if msvcrt.kbhit():
                return msvcrt.getwch().lower()
        except Exception:
            pass
        return None

    # --- what it shows
    def poll(self):
        try:
            self.status = self.game.status()
            self.status_error = None
        except Exception as e:
            self.status_error = str(e)
        self.status_at = time.time()

    def lines(self):
        st, act = self.status or {}, self.srv.activity
        out = [f" BALL x PIT helper {VERSION}" + (" (two PCs: game on " + str(self.cfg.get("ssh_host")) + ")"
                                               if self.cfg.get("mode") == "remote" else ""), " " + "-" * (WIDTH - 2)]
        if self.status_error:
            out.append(" Save      " + _cut(f"problem: {self.status_error}", WIDTH - 11, keep_end=False))
        elif not self.status:
            out.append(" Save      looking for it ...")
        else:
            out.append(" Save      " + ("found  " + _cut(st.get("save_path") or "", WIDTH - 18)
                                       if st.get("save_mtime") else "NOT FOUND: set save_dir in config.json"))
            out.append(" Game      " + ("running" if st.get("game_running") else "closed"))
            out.append(" Job       " + self.job_line(st.get("job")))
        up = self.update_line()
        if up:
            out.append(" Update    " + _cut(up, WIDTH - 11, keep_end=False))
        if act.last_seen:
            out.append(f" Web app   connected, last asked {_ago(act.last_seen)}")
        else:
            out.append(" Web app   waiting for the page (press O if it did not open)")
        out.append(" " + "-" * (WIDTH - 2))
        if self.show_token:
            out.append(" Token     " + str(self.cfg.get("token")))
            out.append("           (paste it under Fully automated; T hides it)")
        out.append(" O  open the planner again    T  " + ("hide" if self.show_token else "show") + " the token")
        out.append(" Q  stop the helper (or close this window)")
        if self.note and time.time() - self.note_at < 30:
            out.append(" " + _cut(self.note, WIDTH - 2, keep_end=False))
        return out

    def update_line(self):
        """The self-update in a few words (update.Updater.status), or None when there is nothing to say."""
        if not (self.updater and self.updater.active):
            return None
        try:
            u = self.updater.status()
        except Exception:
            return None
        if u["phase"] == "restarting":
            return f"restarting as v{u['available']} ..."
        if u["phase"] == "downloading":
            return f"downloading v{u['available']} ..."
        if u["available"]:
            if u["staged"]:
                return f"v{u['available']} ready: installs when no job runs"
            return f"v{u['available']} available" + ("" if u["auto"] else " (automatic updates are off)")
        if u.get("failed"):
            return f"v{u['failed'].get('version')} failed to start; staying on v{u['version']}"
        if u.get("updated"):
            return f"updated to v{u['updated']['to']} (from v{u['updated']['from']})"
        if u.get("error"):
            return "could not check for updates"
        return "up to date" + ("" if u["auto"] else " (automatic updates are off)") if u.get("checked_at") else None

    def job_line(self, job_id):
        if not job_id:
            return "none"
        try:
            j = self.game.job(job_id) or {}
            steps = j.get("steps") or []
            kind = {"apply": "writing the new layout", "restore": "restoring a backup", "harvest": "harvesting",
                    "now": "new layout + harvest"}.get(j.get("kind"), "working")
            # steps are recorded as they finish: show how far it got
            return _cut(f"{kind}, {len(steps)} done: {steps[-1]['name']}" if steps else kind, WIDTH - 11)
        except Exception:
            return f"working ({job_id})"

    def draw(self):
        """Redraw in place on a console; elsewhere (output to a file or pipe) print only when something changed."""
        text = "\n".join(line[:WIDTH].rstrip().ljust(WIDTH) if self.tty else line.rstrip() for line in self.lines())
        if self.tty:
            self.out.write("\x1b[H" + text + "\n\x1b[J")  # overwrite in place (no flicker), clear what is left
        else:  # a log, not a screen: write when something other than the seconds changed
            key = re.sub(r"last asked .*", "", text)
            if key != self.last_text:
                self.out.write(text + "\n\n")
            text = key
        self.last_text = text
        self.out.flush()

    # --- actions
    def open_planner(self):
        ok = open_site(self.site, self.srv.pairing.new_code(), self.port, self.opener)
        self.note_at = time.time()
        self.note = ("Opened the planner in your browser." if ok else
                     f"Could not open a browser: go to {self.site} and paste the token (T).")

    def run(self, open_first=True, poll_every=5.0, redraw_every=1.0):
        self.setup_console()
        threading.Thread(target=self.poll, daemon=True).start()
        if open_first:
            self.open_planner()
        last_draw, last_poll = 0, time.time()
        try:
            while not self.stop.is_set():
                k = self.key()
                if k == "q":
                    self.quit = True
                    break
                if k == "o":
                    self.open_planner()
                    last_draw = 0
                if k == "t":
                    self.show_token = not self.show_token
                    last_draw = 0
                now = time.time()
                if now - last_poll >= poll_every:
                    last_poll = now
                    threading.Thread(target=self.poll, daemon=True).start()
                if now - last_draw >= redraw_every:
                    self.draw()
                    last_draw = now
                time.sleep(0.1)
        except KeyboardInterrupt:
            self.quit = True
        return 0
