"""The job agent: one ssh connection to the game PC for a whole job, and a small program in the player's desktop session
that does the screen and file work there (helper/agent/BxpAgent.cs).

Why: RemoteHost opens a new ssh + PowerShell for every file call and, for anything on the screen, a new scheduled
task, and copies each 7 MB screenshot back as base64 (5-30 s a look). The harvest of 2 Dec 20:35 took 4 min 11 s, of
which about 100 s went from the main menu to the launch click. With the agent each call is one message on an open
pipe (a few ms), the agent waits on the screen locally (the main menu, the summary's Cool button, the save changing,
Player.log) and sends back only results, a PNG when one is asked for, and files.

    scp helper/agent/{BxpAgent.cs,agent.ps1} -> %USERPROFILE%\\<work>\\bxp-agent
    ssh -L 127.0.0.1:<local>:127.0.0.1:<port> HOST powershell -EncodedCommand <relay.ps1 + arguments>   (session 0)
      schtasks /create /it + /run: agent.ps1 in the desktop session -> BxpAgent.Run(port, token, ...), which listens
      on 127.0.0.1:<port> (loopback only); the relay waits for it, deletes the task, prints BXPR, and holds the
      session (and the port forward) open until the agent exits
    this side connects to 127.0.0.1:<local>; the first message is a hello with the token

Not stdin: Windows OpenSSH runs every command under its default shell, here PowerShell, and that outer PowerShell
swallows whatever arrives on stdin once it is up (3 Dec: a bootstrap written at once got through, later bytes never).

The agent exits (and deletes its task again) when the pipe closes, on "bye", after max_secs (2 h), or when nobody
connects within 60 s. It writes only in %USERPROFILE% (the save folder and <work>), and captures and clicks only inside
the game window's client area, whatever its size and monitor (in remote mode also only inside GAME_MONITOR: the rest of
the maintainer's desktop is his work). The host gives and takes canonical points (tools/game_view.py): it maps every step to
the window's pixels and stamps every frame with its window, so the screen reading works at any size.

Messages both ways: [4-byte big-endian length][UTF-8 JSON][4-byte big-endian length][bytes]; requests
{"id", "op", ...}, answers {"id", "ok", "error"?, "t_unix_ms", ...}.
"""
import base64
import json
import ntpath
import os
import posixpath
import queue
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

from . import APP_ID, capturegate
from .host import POINTER_OPS, SAVE_SUBDIR, HostError, RemoteHost, check_steps

AGENT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent")
AGENT_FILES = ("BxpAgent.cs", "agent.ps1")
# the agent's pictures of the game window itself (PrintWindow), so the helper's panel stays up (BXP_WINCAP=0: the screen's)
WINCAP = os.environ.get("BXP_WINCAP", "1") != "0"
TASK_NAME = "BallxpitAgent"
GAME_MONITOR = (0, 0, 2560, 1509)   # game-monitor rectangle inside the virtual desktop (scripts/act.ps1)
READ_CHUNK = 8 << 20
READY = b"BXPR"                     # the relay prints this once the agent listens
BIND_REFUSED = b"BXPB"              # ... or this when the agent's bind was refused (try another port)
CLOSE_WAIT = 5                      # seconds close() waits for its reader thread to end
KEEPALIVE = 20                      # seconds: an idle connection pings the agent (its idle limit is 120 s)


def pack(header, payload=b""):
    hb = json.dumps(header).encode("utf-8")
    return struct.pack(">I", len(hb)) + hb + struct.pack(">I", len(payload)) + payload


def _read_exact(f, n):
    out = bytearray()
    while len(out) < n:
        b = f.read(n - len(out))
        if not b:
            return None
        out += b
    return bytes(out)


def read_msg(f):
    """(header, payload) or None at the end of the stream."""
    h = _read_exact(f, 4)
    if h is None:
        return None
    hb = _read_exact(f, struct.unpack(">I", h)[0])
    pl = _read_exact(f, 4)
    if hb is None or pl is None:
        return None
    n = struct.unpack(">I", pl)[0]
    payload = _read_exact(f, n) if n else b""
    if payload is None:
        return None
    return json.loads(hb.decode("utf-8")), payload


class Conn:
    """One agent connection: send a request, wait for its answer. Calls are serialised (one job at a time)."""

    def __init__(self, rfile, wfile, proc=None, on_close=None):
        self.r, self.w, self.proc = rfile, wfile, proc
        self.on_close = on_close
        self.lock = threading.RLock()  # close() from inside a failed call takes it again
        self.n = 0
        self.q = queue.Queue()
        self.closed = False
        self.stats = {}  # op -> [calls, seconds, bytes back]
        self.stderr_text = None  # () -> the relay's stderr so far (ssh only)
        self.reader = threading.Thread(target=self._read, daemon=True, name="agent-reader")
        self.reader.start()
        self.last = time.monotonic()
        threading.Thread(target=self._keepalive, daemon=True, name="agent-keepalive").start()

    def _keepalive(self):
        """Ping while nothing is asked (a long layout search): the agent exits after 120 s without a message."""
        while not self.closed:
            time.sleep(2)
            if time.monotonic() - self.last > KEEPALIVE and self.lock.acquire(blocking=False):
                self.lock.release()
                try:
                    self.call("now", timeout=30)
                except HostError:
                    return

    def _read(self):
        try:
            while True:
                m = read_msg(self.r)
                self.q.put(m)
                if m is None:
                    return
        except Exception as e:  # a broken pipe is the end of the connection
            self.q.put(("error", e))

    def call(self, op, payload=b"", timeout=60, **args):
        with self.lock:
            if self.closed:
                raise HostError("the game-PC agent connection is closed")
            self.n += 1
            t0 = time.monotonic()
            try:
                self.w.write(pack(dict(args, id=self.n, op=op), payload))
                self.w.flush()
            except (BrokenPipeError, OSError, ValueError) as e:
                self.closed = True
                raise HostError(f"the game-PC agent connection broke ({e}){self._stderr()}")
            try:
                m = self.q.get(timeout=timeout)
            except queue.Empty:
                self.close()
                raise HostError(f"the game-PC agent did not answer {op} within {timeout} s; connection closed")
            if m is None or (isinstance(m, tuple) and m and m[0] == "error"):
                self.closed = True
                raise HostError(f"the game-PC agent connection ended during {op}{self._stderr()}")
            h, data = m
            self.last = time.monotonic()
            s = self.stats.setdefault(op, [0, 0.0, 0])
            s[0] += 1
            s[1] += time.monotonic() - t0
            s[2] += len(data)
            if h.get("id") != self.n:
                self.close()
                raise HostError(f"the game-PC agent answered out of order ({h.get('id')} for {self.n})")
            if not h.get("ok"):
                raise HostError(f"game PC: {op}: {h.get('error')}")
            return h, data

    def _stderr(self):
        err = getattr(self, "stderr_text", None)
        return f": {err()[-600:]}" if err and err() else ""

    def close(self, bye=True):
        if self.closed:
            return
        if bye:
            try:
                with self.lock:
                    self.n += 1
                    self.w.write(pack({"id": self.n, "op": "bye"}))
                    self.w.flush()
            except Exception:
                pass
        self.closed = True
        sock = getattr(self, "sock", None)
        try:
            self.w.close()
        except Exception:
            pass
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)  # wakes the reader
            except OSError:
                pass
        # the reader ends first (the agent's end closes on "bye"): a descriptor closed while a thread is about to read
        # it can be reused by the next connection, whose answers that thread then takes (4 Dec: a hello never answered)
        if threading.current_thread() is not self.reader:
            self.reader.join(timeout=CLOSE_WAIT)
        if not self.reader.is_alive():
            for f in (self.r, sock):
                try:
                    if f is not None:
                        f.close()
                except Exception:
                    pass
        if self.proc:
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.on_close:
            self.on_close()


def relay_command(args):
    with open(os.path.join(AGENT_DIR, "relay.ps1"), encoding="utf-8") as f:
        script = f.read()
    blob = base64.b64encode(json.dumps(args).encode("utf-8")).decode("ascii")
    return base64.b64encode(script.replace("__ARGS__", blob).encode("utf-16-le")).decode("ascii")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]


def copy_agent_files(ssh_host, work_name):
    """The agent's files into %USERPROFILE%\\<work>\\bxp-agent (one scp; the folder is made if missing)."""
    tmp = tempfile.mkdtemp(prefix="bxp-agent-")
    try:
        d = os.path.join(tmp, "bxp-agent")
        os.makedirs(d)
        for name in AGENT_FILES:
            shutil.copy(os.path.join(AGENT_DIR, name), d)
        r = subprocess.run(["scp", "-q", "-r"] + SSH_OPTS + [d, f"{ssh_host}:{work_name}/"], capture_output=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        if r.returncode:
            raise HostError("copying the agent to the game PC failed: " + r.stderr.decode("utf-8", "replace").strip())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def connect_ssh(ssh_host, work_name, max_secs=7200, inline=False, idle_secs=120, ready_timeout=60):
    """Copy the agent's files, start it through the relay (one ssh session that also carries a port forward to the
    agent's loopback socket on the game PC), connect. Returns (Conn, token)."""
    copy_agent_files(ssh_host, work_name)
    # A random loopback port can fall inside a range Windows reserves (Hyper-V / WinNAT excluded port ranges): the
    # agent's bind is then refused ("forbidden by its access permissions", 3 Dec 05:19) and it exits at once. Another
    # port is tried, up to START_TRIES times.
    # Only that refusal (the relay's BIND_REFUSED mark) is retried: any other failure (ssh, the PC asleep, a compile
    # error, no ready file) raises at once.
    tries = []
    for _ in range(START_TRIES):
        try:
            return _start_agent(ssh_host, work_name, max_secs, inline, idle_secs, ready_timeout)
        except AgentNotStarted as e:
            tries.append(f"port {e.port}: {e.detail}")
    raise HostError(f"the agent on {ssh_host} could not bind a loopback port in {START_TRIES} tries: "
                    + "; ".join(tries))


START_TRIES = 3


class AgentNotStarted(HostError):
    """The agent's bind on its loopback port was refused (a Windows-reserved range, or the port taken): retryable."""

    def __init__(self, port, detail):
        super().__init__(f"the agent's bind on port {port} was refused: {detail}")
        self.port, self.detail = port, detail


def _start_agent(ssh_host, work_name, max_secs, inline, idle_secs, ready_timeout):
    import random
    token = secrets.token_hex(16)
    rport = random.randint(49200, 64900)
    lport = _free_port()
    args = {"work": work_name, "task": TASK_NAME, "port": rport, "token": token, "max_secs": int(max_secs),
            "idle_secs": int(idle_secs), "inline": bool(inline)}
    proc = subprocess.Popen(["ssh"] + SSH_OPTS + ["-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
                                                  "-o", "ServerAliveCountMax=4", "-L",
                                                  f"127.0.0.1:{lport}:127.0.0.1:{rport}", ssh_host, "powershell",
                                                  "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                                  "-EncodedCommand", relay_command(args)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    err = []

    def drain():
        for line in proc.stderr:
            err.append(line.decode("utf-8", "replace"))
            del err[:-200]
    threading.Thread(target=drain, daemon=True).start()
    from .host import _clixml_text
    got = {}

    def ready():
        got["mark"] = _read_exact(proc.stdout, 4)
    t = threading.Thread(target=ready, daemon=True)
    t.start()
    t.join(ready_timeout)
    mark = got.get("mark")
    if mark != READY:
        rest = b""
        if mark == BIND_REFUSED:  # the relay wrote the agent's 'bind-refused ...' line after the mark, then exits
            r = {}
            rt = threading.Thread(target=lambda: r.setdefault("rest", proc.stdout.read()), daemon=True)
            rt.start()
            rt.join(10)
            rest = r.get("rest") or b""
        proc.kill()
        try:
            proc.wait(timeout=5)  # reap it: no ssh zombie
        except subprocess.TimeoutExpired:
            pass
        if mark == BIND_REFUSED:
            raise AgentNotStarted(rport, rest.decode("utf-8", "replace").strip() or "bind-refused")
        raise HostError(f"the agent on {ssh_host} did not start on port {rport} (got {mark!r})"
                        + (f": {_clixml_text(''.join(err))}" if err else ""))
    sock = socket.create_connection(("127.0.0.1", lport), timeout=15)
    sock.settimeout(None)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn = Conn(sock.makefile("rb", buffering=0), sock.makefile("wb", buffering=0), proc)
    conn.sock = sock
    conn.stderr_text = lambda: _clixml_text("".join(err))
    return conn, token


AGENT_DIRS = ("bxp-agent", "bxp-agent-2", "bxp-agent-3")


def _put_file(src, dst):
    """src's bytes as dst, never its mode: the .exe's unpacked files can be read-only, and a copy that took the bit
    could not be overwritten at the next start (a player, 8 December: PermissionError on BxpAgent.cs, also after an
    antivirus exception). An old dst is made writable and removed first."""
    if os.path.exists(dst):
        try:
            os.chmod(dst, stat.S_IREAD | stat.S_IWRITE)
            os.remove(dst)
        except OSError:
            pass   # held open or blocked: the write below says so
    shutil.copyfile(src, dst)


def _agent_places(work_dir):
    """The folders the agent's files may go in, in order: bxp-agent and fresh ones beside it under work_dir, then
    %LOCALAPPDATA%\\ballxpit-helper\\bxp-agent, then (None) a fresh folder under %TEMP%."""
    for name in AGENT_DIRS:
        yield os.path.join(work_dir, name)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        yield os.path.join(local, "ballxpit-helper", "bxp-agent")
    yield None


def _state(path):
    """"missing", "there" or "there, read-only": what a failed write found."""
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        return "missing"
    except OSError as e:
        return f"unreadable (errno {e.errno})"
    return "there" if mode & stat.S_IWRITE else "there, read-only"


def put_agent_files(work_dir, notes=None):
    """The agent's files written into the first of _agent_places that takes them; the folder used. One can be blocked
    whatever is in it (a player, 8 December: PermissionError on BxpAgent.cs with the folder deleted and excluded in
    Bitdefender, whose protected folders have their own list). Each refusal is printed (the helper's log) and added to
    notes (the job log, so a bug report has it). The last OSError, its agent_notes set, when none takes them."""
    notes = [] if notes is None else notes
    last = None
    for d in _agent_places(work_dir):
        was, folder = {}, "not made"
        try:
            if d is None:   # a fresh one; those of earlier starts go first, so they never pile up
                for name in os.listdir(tempfile.gettempdir()):
                    if name.startswith("ballxpit-agent-"):
                        shutil.rmtree(os.path.join(tempfile.gettempdir(), name), ignore_errors=True)
                d = tempfile.mkdtemp(prefix="ballxpit-agent-")
            folder = _state(d)
            was = {os.path.join(d, f): _state(os.path.join(d, f)) for f in AGENT_FILES}
            os.makedirs(d, exist_ok=True)
            for f in AGENT_FILES:
                _put_file(os.path.join(AGENT_DIR, f), os.path.join(d, f))
            if notes:
                notes.append(f"agent files: written to {d}")
                print(notes[-1], file=sys.stderr, flush=True)
            return d
        except OSError as e:
            last = e
            path = e.filename or d or "a new folder under %TEMP%"
            win = f", winerror {e.winerror}" if getattr(e, "winerror", None) else ""
            notes.append(f"agent files: cannot write {path}: errno {e.errno}{win} ({e.strerror}); before, the file was "
                         f"{was.get(path, 'not looked at')} and its folder {folder}")
            print(notes[-1], file=sys.stderr, flush=True)
    last.agent_notes = notes
    raise last


def connect_local(work_dir, max_secs=7200, idle_secs=120, ready_timeout=60):
    """The agent on THIS PC, for a helper that runs in the player's own desktop session (local mode on Windows: the
    player auto-harvest, helper/autoharvest_player.py): the agent's files copied into work_dir\\bxp-agent (or the next
    folder that takes them, put_agent_files), agent.ps1 started hidden (no scheduled task, no window), connected on
    127.0.0.1. Returns (Conn, token); conn.agent_notes says which folders refused the files."""
    notes = []
    d = put_agent_files(work_dir, notes)
    log = os.path.join(d, "agent.log")
    try:  # one old log kept: the log never grows without end
        if os.path.getsize(log) > 1_000_000:
            os.replace(log, log + ".1")
    except OSError:
        pass
    token = secrets.token_hex(16)
    port = _free_port()
    ready = os.path.join(d, f"ready-{port}.txt")
    args_file = os.path.join(d, "agent-args.json")
    try:
        os.remove(ready)
    except OSError:
        pass
    with open(args_file, "w") as f:  # agent.ps1 reads and deletes it: the token never
        json.dump({"port": port, "token": token, "task": "", "max_secs": int(max_secs),  # goes on a command line
                   "idle_secs": int(idle_secs), "ready": os.path.basename(ready)}, f)
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW
    proc = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-WindowStyle", "Hidden", "-File", os.path.join(d, "agent.ps1")],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    t0 = time.monotonic()
    ok = False
    try:
        while not os.path.exists(ready):
            if proc.poll() is not None or time.monotonic() - t0 > ready_timeout:
                err = HostError(f"the agent did not start (see {log})")
                err.agent_notes = notes
                raise err
            time.sleep(0.05)
        time.sleep(0.02)
        sock = socket.create_connection(("127.0.0.1", port), timeout=15)
        ok = True
    finally:
        for p in (ready, args_file):  # agent.ps1 deletes the args itself; a failed start leaves no token behind
            try:
                os.remove(p)
            except OSError:
                pass
        if not ok and proc.poll() is None:
            proc.kill()
    sock.settimeout(None)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn = Conn(sock.makefile("rb", buffering=0), sock.makefile("wb", buffering=0), proc)
    conn.sock = sock
    conn.agent_notes = notes
    return conn, token


class AgentHost(RemoteHost):
    """RemoteHost over the job agent: the same interface (helper/jobs.py and helper/harvest.py use it unchanged), one
    connection, plus waits that run on the game PC (wait_dialog, wait_file_change, wait_text) and the recorder.
    conn: an open Conn (tests: helper/fakeagent.py); otherwise the agent is started over `ssh ssh_host`.
    monitor: the part of the desktop (x, y, w, h) the game window must be in; None: anywhere on it (a player's own PC).
    client: the game window's client area, any size (above); False: the old 2560 x 1509 game monitor (the new-day walk,
    helper/newday.py, whose boxes are made for it)."""

    mode = "remote"
    agent = True
    player = False      # a player's own PC (local_agent_host): no screen recording, no memory trace

    def __init__(self, ssh_host=None, work_dir_name="ballxpit-helper", conn=None, token=None, max_secs=7200,
                 monitor=GAME_MONITOR, inline=False, connect_timeout=90, client=True):
        if not work_dir_name or any(c in work_dir_name for c in "\\/:'\"%$`"):
            raise HostError(f"remote_work_dir must be a plain folder name, not {work_dir_name!r}")
        self.ssh_host = ssh_host
        self.work_name = work_dir_name
        self._profile = None
        self.t_connect = time.monotonic()
        if conn is None:
            if not ssh_host:
                raise HostError("the agent needs an ssh host")
            conn, token = connect_ssh(ssh_host, work_dir_name, max_secs=max_secs, inline=inline)
        self.conn = conn
        try:
            h, _ = self.conn.call("hello", token=token, monitor=list(monitor) if monitor else None, client=bool(client),
                                  wincap=WINCAP,
                                  timeout=connect_timeout)
        except Exception:
            self.conn.close(bye=False)
            raise
        self.hello = h
        self.connect_secs = time.monotonic() - self.t_connect
        self._profile = h["profile"]
        self.path = ntpath if h.get("sep", "\\") == "\\" else posixpath
        self.monitor = h.get("monitor")
        self._hello = {"token": token, "monitor": list(monitor) if monitor else None, "wincap": WINCAP}
        self.wincap = bool(h.get("wincap"))   # the agent takes its pictures of the game window itself (see call)
        self.wincap_failed = None             # why the last window picture could not be had (that picture only)
        self.wincap_fails = 0
        self.wincap_n = 0
        self.screen_ok = None                 # panel_check: True when a screen copy leaves the panel out (no gate, no
        self.screen_check = None              # window pictures), False when it shows it, None not known yet
        self.screen_checks = 0
        self.client = bool(h.get("client"))  # an agent that does not know "client" keeps the old game monitor
        self._cool_set = None
        self._log_read = False

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    PLAYER_REFUSED = ("rec_start", "mem_trace_start")

    wincap, wincap_failed, wincap_fails, wincap_n = False, None, 0, 0
    screen_ok, screen_check, screen_checks = None, None, 0
    SCREEN_CHECKS = 6   # panel_check tries per job (each when the panel is up); none decided: window pictures

    record_ok = False  # a player asked for this job's recording (harvest.player_options, the site's Record this harvest)

    def call(self, op, payload=b"", timeout=60, **args):
        if self.player and op in self.PLAYER_REFUSED and not self.record_ok:
            raise HostError(f"{op} is run on a player's own PC only when they ask for the recording")
        if not capturegate.captures(op, args, payload):
            return self.conn.call(op, payload, timeout=timeout, **args)
        if self.screen_ok is None and self.wincap and self.screen_checks < self.SCREEN_CHECKS and capturegate.showing():
            self.check_screen()
        if self.screen_ok:
            # this PC's screen copies leave the panel out (panel_check): plain screen copies, the panel stays up
            with capturegate.copy():   # never while the panel's proof lets it into captures
                return self.conn.call(op, payload, timeout=timeout, **args)
        if self.wincap and not self.wincap_doubt:
            # the agent's pictures are the game window's own (BxpAgent.cs Grab: PrintWindow): the panel on top of the game
            # is never in them, so it stays on the screen (job 20261205-120009: off for 55 of 58 s under the gate); a
            # window picture that fails comes from the screen, so never while the panel's proof lets it in
            with capturegate.copy():
                h, data = self.conn.call(op, payload, timeout=timeout, **args)
            self.wincap_n += int(h.get("wincap_n") or 0)
            if not h.get("wincap_failed"):
                return h, data
            self.failed_window_picture(op, h)
            if op not in ("shot", "match"):   # a list of steps or a wait is never run twice: the calls after it hold the
                return h, data                # gate until a window picture comes through again (wincap_doubt)
        with capturegate.hold():   # the helper's panel off the screen first (helper/capturegate.py)
            h, data = self.conn.call(op, payload, timeout=timeout, **args)
        if self.wincap:
            self.wincap_n += int(h.get("wincap_n") or 0)
            if h.get("wincap_failed"):
                self.failed_window_picture(op, h)
            elif h.get("wincap_n"):   # window pictures work again: the next call keeps the panel up
                self.wincap_doubt = False
        return h, data

    wincap_doubt = False   # the last window picture failed: pictures hold the gate until one comes through again

    def failed_window_picture(self, op, h):
        """A picture of the screen came instead of the window's own. Only until a window picture comes through again
        (job 20261205-125945: one blank window picture while the game started kept the panel off for the whole harvest):
        a shot or match is taken again under the gate, and the calls after it hold the gate (a list of steps or a wait
        cannot be run twice, and a desktop_steps shot is the job's picture) while they still try the window's own."""
        self.wincap_failed = str(h["wincap_failed"])
        self.wincap_fails += 1
        if not self.wincap_doubt:
            print(f"agent: window picture failed in {op} ({self.wincap_failed}): pictures hold the gate until one of "
                  "the window comes through again", file=sys.stderr)
        self.wincap_doubt = True

    def check_screen(self, test=False):
        """panel_check: do this PC's screen copies leave the helper's panel out? Decided: the agent's pictures follow
        (True: plain screen copies, window pictures off; False: window pictures). Never raises. test: against a box the
        agent puts up in the panel's colours (agent-check --panel), not the panel."""
        self.screen_checks += 1
        try:
            with capturegate.copy():   # its copy must not meet the panel's proof (it would see the panel let in)
                h, data = self.conn.call("panel_check", test=bool(test), timeout=20)
        except Exception as e:  # an old agent, or a failed look: window pictures as before
            self.screen_check = {"note": f"{type(e).__name__}: {e}"[:200]}
            if "unknown op" in str(e):
                self.screen_checks = self.SCREEN_CHECKS
            return None
        rep = {k: h.get(k) for k in ("note", "rect", "ms") if h.get(k) is not None}
        if data and h.get("sizes"):
            a = h["sizes"][0]
            rep.update(panel_leaves_out(data[:a], data[a:]))
        self.screen_check = rep
        got = rep.get("leaves_out")
        if got is None:
            return None
        self.screen_ok = bool(got)
        if self.screen_ok:
            try:
                r, _ = self.conn.call("wincap", on=False, timeout=20)
                self.wincap = bool(r.get("wincap"))
                self._hello["wincap"] = False
            except Exception as e:
                print(f"agent: window pictures not turned off ({type(e).__name__}: {e})", file=sys.stderr)
        print(f"agent: screen copies {'leave the panel out' if self.screen_ok else 'show the panel'} ({rep}): "
              + ("no gate, plain screen copies" if self.screen_ok else "window pictures"), file=sys.stderr)
        return self.screen_ok

    def capture(self):
        """How this job's pictures were taken, for the job's result, then counted afresh for the next job (its panel
        check too): screen copies that leave the panel out, the window's own, or the screen's under the gate."""
        rep = {"window": bool(self.wincap and not self.screen_ok), "asked": WINCAP, "agent": bool(self.wincap or self.screen_ok),
               "screen_leaves_panel_out": self.screen_ok, "screen_check": self.screen_check,
               "failed": self.wincap_fails, "last_failed": self.wincap_failed, "window_pictures": self.wincap_n}
        self.wincap_failed, self.wincap_fails, self.wincap_n = None, 0, 0
        self.screen_checks = 0   # wincap_doubt stays: it ends when a window picture comes through
        if self.screen_ok:   # checked again in the next job; until then its screen copies stay as they are
            self.screen_ok, self.screen_check = None, None
            try:
                r, _ = self.conn.call("wincap", on=WINCAP, timeout=20)
                self.wincap = bool(r.get("wincap"))
                self._hello["wincap"] = WINCAP
            except Exception:
                pass
        else:
            self.screen_ok, self.screen_check = None, None
        return rep

    def stats(self):
        """{op: {calls, secs, mb}} of this connection, for the job report."""
        return {k: {"calls": v[0], "secs": round(v[1], 3), "mb": round(v[2] / 1e6, 2)} for k, v in
                sorted(self.conn.stats.items(), key=lambda kv: -kv[1][1])}

    # --- the game window as the canonical frame (tools/game_view.py)
    def set_client(self, on):
        """Switch between the game window (any size) and the old 2560 x 1509 game monitor."""
        if bool(on) != self.client:
            h, _ = self.call("hello", client=bool(on), **self._hello)
            self.client = bool(h.get("client"))
            self.wincap = bool(h.get("wincap"))
            self._cool_set = None

    def view(self):
        """The game window's game_view.View now, or None when there is no window to read (or in the old mode)."""
        if not self.client:
            return None
        h, _ = self.call("window")
        w = h.get("window")
        if not w:
            return None
        if h.get("on_game_monitor") is False:
            raise HostError(f"the game window {w} is not wholly on the part of the desktop the helper may use "
                            f"({self.monitor}): move it there (no part of it off a screen's edge)")
        gv = _gv()
        self._read_ui_scale()
        v = gv.make_view(w[2], w[3])
        why = v.refuse()
        if why:
            raise HostError(why)
        return v

    def _read_ui_scale(self):
        """The game's own "UI Scale" from its Player.log, once a connection: the panels' size when the game renders a
        lower resolution than its window shows (game_view.ui_heights). Never needed at the window's own resolution."""
        if self._log_read:
            return
        self._log_read = True
        try:
            d = self.find_save_dir()
            p = self.join(d, "Player.log") if d else None
            if p and self.exists(p):
                import harvest_aim as ha
                ha.LOGGED_UI_SCALE["scale"] = _gv().logged_ui_scale(self.read_file(p).decode("utf-8", "replace"))
        except Exception:  # only a hint
            pass

    def _need_view(self):
        v = self.view()
        if v is None:
            raise HostError("the game window is closed, minimised or still starting")
        return v

    @staticmethod
    def _native_steps(steps, v):
        """The steps with every pointer point (canonical) as a pixel of the game window; a point outside it refuses the
        whole list."""
        out = []
        for i, st in enumerate(steps):
            if st and st[0] in POINTER_OPS:
                try:
                    X, Y = float(st[1]), float(st[2])
                except (IndexError, TypeError, ValueError):
                    raise HostError(f"step {i} {list(st)}: no point; refused, nothing run")
                x, y = v.to_native(X, Y)
                if not v.inside(x, y):
                    raise HostError(f"step {i} {list(st)}: ({x}, {y}) is outside the game window {v.w} x {v.h}; "
                                    "refused, nothing run")
                st = [st[0], x, y, *st[3:]]
            out.append(list(st))
        return out

    # the agent never needs a separate PowerShell; any leftover RemoteHost path would open one
    def profile(self):
        return self._profile

    def _rel_home(self, p):
        """Writes only under the game PC's profile (its own separator: Windows, or the pretend PC's posix paths)."""
        sep = self.path.sep
        prof = self.profile().rstrip(sep) + sep
        win = self.path is ntpath
        if not (p.lower().startswith(prof.lower()) if win else p.startswith(prof)):
            raise HostError(f"refusing to write outside {prof}: {p}")
        return p[len(prof):].replace("\\", "/")

    # --- files
    def read_file(self, p):
        h, data = self.call("read", path=p, offset=0, length=READ_CHUNK, timeout=120)
        size = h.get("size", len(data))
        out = bytearray(data)
        while len(out) < size:
            h, data = self.call("read", path=p, offset=len(out), length=READ_CHUNK, timeout=120)
            if not data:
                break
            out += data
        return bytes(out)

    def write_file(self, p, data):
        self._rel_home(p)
        self.call("write", data, path=p, timeout=120)

    def sha1(self, p):
        return self.call("sha1", path=p)[0].get("sha1")

    def hashes(self, d):
        return self.call("hashes", dir=d)[0]["hashes"]

    def list_dir(self, d):
        return self.call("list", dir=d)[0]["files"]

    def stamp(self, p):
        """Size and write time from the agent's folder listing (one call, no ssh, no read of the file)."""
        e = {f["name"]: f for f in self.list_dir(self.path.dirname(p))}.get(self.path.basename(p))
        return f"{e.get('size')}:{e.get('mtime')}" if e else None

    def exists(self, p):
        return bool(self.call("exists", path=p)[0]["exists"])

    def remove(self, p):
        self._rel_home(p)
        self.call("remove", path=p)

    def replace(self, src, dst):
        self._rel_home(src)
        self._rel_home(dst)
        self.call("replace", src=src, dst=dst)

    def touch_now(self, p):
        self._rel_home(p)
        self.call("touch", path=p)

    def makedirs(self, p):
        self._rel_home(p)
        self.call("makedirs", path=p)

    def copy_files(self, src, dst):
        self._rel_home(dst)
        return self.call("copy_files", src=src, dst=dst, timeout=120)[0]["hashes"]

    # --- discovery
    def find_save_dir(self):
        d = self.join(self.profile(), SAVE_SUBDIR) if self.path is ntpath else \
            self.join(self.profile(), *SAVE_SUBDIR.split("\\"))
        return d if self.exists(d) else None

    def find_steam_userdata(self):
        steam = self.hello.get("steam") or r"C:\Program Files (x86)\Steam"
        d = self.join(steam, "userdata")
        return d if self.exists(d) else None

    def find_remotecaches(self, userdata):
        if not userdata:
            return []
        return self.call("find_caches", userdata=userdata, app=str(APP_ID))[0]["paths"]

    def game_backup_root(self):
        if "game_backup_root" in self.hello:  # the pretend game PC says where (or None)
            return self.hello["game_backup_root"]
        return self.join(self.work_dir(), "save-backups")

    def snapshot(self, save_dir, cache_paths):
        meta = self.join(save_dir, "meta1.yankai") if save_dir else ""
        h, _ = self.call("snapshot", meta=meta, caches=list(cache_paths))
        return {"running": h["running"], "save": h["save"], "caches": h["caches"]}

    # --- the game
    def game_running(self):
        return bool(self.call("running")[0]["running"])

    def window_state(self):
        """{running, window: [x, y, w, h] desktop pixels or None, on_game_monitor, cursor}."""
        h, _ = self.call("window")
        return {k: h.get(k) for k in ("running", "window", "on_game_monitor", "cursor")}

    def quit_game(self, timeout=60):
        out = self.call("quit", timeout_ms=int(timeout * 1000), timeout=timeout + 30)[0]["out"]
        return out.startswith(("closed", "not-running")), out

    def launch_game(self, timeout=120):
        out = self.call("launch", app=str(APP_ID), timeout_ms=int(timeout * 1000), timeout=timeout + 30)[0]["out"]
        return out.startswith("started"), out

    def menu_continue(self, opts):
        o = dict(opts)
        o.setdefault("poll_ms", 150)
        if self.client:  # the menu's rows hang from the top at whole canvas units: the agent finds them at any size
            o["menu"] = dict(o["menu"], anchored=True)
        h, png = self.call("menu_continue", timeout=o["menu_timeout"] + o["gone_timeout"] + 60, **o)
        res = {k: h.get(k) for k in ("menu_after", "clicked", "gone_after", "window", "click", "click_unix_ms",
                                     "off_monitor", "log_count", "splash_clicks", "splash_armed_after",
                                     "splash_skipped_click", "splash_gates", "splash_window_seen", "menu_units")}
        self._log_read = False  # the game may have been started since: its log's UI Scale is read again
        if self.client and res.get("menu_units") and res.get("window"):
            self._note_units(res["window"], float(res["menu_units"]))
        if png:
            w = res.get("window")
            res["screenshot"] = _gv().stamp(png, _gv().make_view(w[2], w[3])) if self.client and w else png
        return res

    @staticmethod
    def _note_units(window, units):
        """The canvas height the main menu was found at: when it is not the window's own, the game renders a lower
        resolution, stretched; remembered for this window size."""
        gv = _gv()
        w, h = window[2], window[3]
        if abs(h / gv.ui_scale(h) - units) < 1:  # its own resolution (again): an earlier stretched one is forgotten
            gv.forget_render_h(w, h)
            return
        for r in sorted(gv.COMMON_HEIGHTS, reverse=True):
            if abs(r / gv.ui_scale(r) - units) < 0.5:
                gv.remember_render_h(gv.View(w, h, r))
                return

    def screenshot(self):
        h, png = self.call("shot")
        return self._stamp(h, png)

    def _stamp(self, h, png):
        c = h.get("client")
        return _gv().stamp(png, _gv().make_view(c[2], c[3])) if c and png else png

    def click(self, x, y):
        out = self.call("click", x=int(x), y=int(y))[0].get("out")
        self.presses += 1
        return out

    presses = 0   # calls that sent a key, click, move or wheel (pause.end_check: a failed job that pressed nothing is left
                  # alone; counted after the call, so one the guard refused before it sent anything is not counted)

    def desktop_steps(self, steps, timeout=300):
        if any(st and st[0] in POINTER_OPS + ("key",) for st in steps):
            out = self._desktop_steps(steps, timeout)
            if not out.get("stopped"):
                self.presses += 1
            return out
        return self._desktop_steps(steps, timeout)

    def _desktop_steps(self, steps, timeout=300):
        v, extra, cursor = None, {}, None
        if self.client and any(st and st[0] in POINTER_OPS + ("shot",) for st in steps):
            v = self._need_view()
            steps, extra = self._native_steps(steps, v), {"client": [v.w, v.h]}
        elif not self.client:
            check_steps(steps)
        # the agent checks again against its own window
        h, data = self.call("steps", steps=[[str(x) for x in st] for st in steps], timeout=timeout, **extra)
        shots, off = {}, 0
        for name, n in zip(h.get("shots") or [], h.get("sizes") or []):
            shots[name] = _gv().stamp(data[off:off + n], v) if v is not None else data[off:off + n]
            off += n
        cursor = h.get("cursor")
        if v is not None and cursor:
            cursor = list(v.from_native(*cursor))
        if str(h.get("stopped") or "").startswith("memory: "):   # helper/memcheck.py: never a click past it
            from .memcheck import MemCheckStop
            raise MemCheckStop(f"not clicked: {h['stopped'][len('memory: '):]}")
        return {"log": h.get("log"), "stopped": h.get("stopped"), "cursor": cursor, "shots": shots,
                "cursor_px": h.get("cursor"),  # in the window's own pixels (helper/aimread.py)
                "times": h.get("times") or {}}

    # --- waits that run on the game PC
    def wait_dialog(self, region, timeout, park=None, min_score=0.8, every_ms=200, png_on_miss=True):
        """Poll the screen on the game PC for the "Cool" button (data/ref/harvest_cool.png, grey NCC, coarse to fine)
        inside region; return (answer, PNG of the game monitor when found or at the timeout; b"" at a timeout when
        png_on_miss is False: the short looks between reads of the harvest clock)."""
        v = self._need_view() if self.client else None
        unit = v.unit if v is not None else 4.0
        if self._cool_set != unit:
            import numpy as np
            from .config import ROOT
            import sys
            sys.path.insert(0, os.path.join(ROOT, "tools"))
            import harvest_aim as ha
            t = ha.ref_image("harvest_cool.png").astype(np.float32)
            if unit != 4.0:  # the button as this window draws it
                from PIL import Image
                size = (max(8, round(t.shape[1] * unit / 4)), max(8, round(t.shape[0] * unit / 4)))
                t = np.asarray(Image.fromarray(t).resize(size, Image.Resampling.BICUBIC), np.float32)
            t = np.ascontiguousarray(t)
            self.call("set_template", t.tobytes(), w=int(t.shape[1]), h=int(t.shape[0]))
            self._cool_set = unit
        extra = {}
        if v is not None:
            region, extra = v.ui_native_box(region), {"client": [v.w, v.h]}
            if park:
                park = v.to_native(*park)
        h, png = self.call("wait_cool", region=list(region), min=min_score, timeout_ms=int(timeout * 1000),
                           every_ms=int(every_ms), park=list(park) if park else None, timeout=timeout + 60,
                           png_miss=bool(png_on_miss), **extra)
        if v is not None and png and h.get("client"):  # the window's size when the frame was taken
            return h, self._stamp(h, png)
        return h, _gv().stamp(png, v) if v is not None and png else png

    def wait_file_change(self, p, sha1, timeout):
        h, _ = self.call("wait_change", path=p, sha1=sha1 or "", timeout_ms=int(timeout * 1000), timeout=timeout + 30)
        return h["changed"], h.get("sha1")

    def wait_text(self, p, text, timeout, min_count=1):
        """Until the file holds text at least min_count times (polled on the game PC): (found, its text, ms)."""
        h, data = self.call("wait_text", path=p, text=text, min_count=int(min_count), timeout_ms=int(timeout * 1000),
                            timeout=timeout + 30)
        return h["found"], data.decode("utf-8", "replace"), h.get("waited_ms")

    # --- the recorder (ffmpeg on the game PC, game monitor only)
    def rec_start(self, name, secs, ffmpeg=None, venc=None, wait_start_ms=0, out=None):
        """Record the game monitor (or, with no monitor named, the game window cut to its monitor) into the work folder,
        or to `out` (the agent writes only under the user's profile). ffmpeg: the helper's own ffmpeg.exe (else the
        game PC's on PATH); venc: its encoder arguments (else libx264)."""
        out = out or self.join(self.work_dir(), name + ".mp4")
        extra = {k: v for k, v in (("ffmpeg", ffmpeg), ("venc", venc)) if v}
        capturegate.recording(int(secs) + 30)   # no proof of the panel while it records (helper/capturegate.py)
        h, _ = self.call("rec_start", out=out, secs=int(secs), wait_start_ms=int(wait_start_ms), timeout=30, **extra)
        return {"path": out, "spawn_unix_ms": h.get("spawn_unix_ms"), "start_unix_ms": h.get("start_unix_ms"),
                "rect": h.get("rect")}

    def rec_stop(self):
        try:
            h, _ = self.call("rec_stop", wait_ms=20000, timeout=60)
        finally:
            capturegate.recording(0)
        return {k: h.get(k) for k in ("exit", "start_unix_ms", "spawn_unix_ms", "stop_unix_ms", "out", "size", "log")}

    def fetch(self, p, local):
        data = self.read_file(p)
        with open(local, "wb") as f:
            f.write(data)
        return len(data)


def _gv():
    """tools/game_view.py (imported late: the helper starts without the screen reading's packages)."""
    import sys
    from .config import ROOT
    d = os.path.join(ROOT, "tools")
    if d not in sys.path:
        sys.path.insert(0, d)
    import game_view
    return game_view


PANEL_SAME = 0.08   # share of the panel's box a screen copy may show otherwise than the window's own: it left the panel out
PANEL_SHOWN = 0.35  # more than this: the screen copy shows the panel (or a box where it stands)
PANEL_INK = (14, 20, 25)


def panel_leaves_out(screen_png, window_png):
    """agent panel_check's two pictures of the panel's box: does the screen copy leave the panel out? {"leaves_out": True
    (the screen copy is the game, as the window's own picture), False (it shows something else there: the panel, or a
    black box), None (cannot tell: the game there looks like the panel)}, with the shares measured."""
    try:
        from PIL import Image, ImageChops
    except ImportError:
        return {"leaves_out": None, "why": "no Pillow"}
    import io
    a = Image.open(io.BytesIO(screen_png)).convert("RGB")
    b = Image.open(io.BytesIO(window_png)).convert("RGB")
    if a.size != b.size:
        return {"leaves_out": None, "why": f"sizes differ {a.size} {b.size}"}
    if a.width * a.height > 40000:  # a sample is enough (and fast): about 200 x 200
        f = max(2, int((a.width * a.height / 40000) ** 0.5))
        a, b = (im.resize((max(1, im.width // f), max(1, im.height // f)), Image.NEAREST) for im in (a, b))

    def share(x, y):  # pixels whose channels differ by more than 24 somewhere
        d = ImageChops.difference(x, y).split()
        m = ImageChops.lighter(ImageChops.lighter(d[0], d[1]), d[2]).point(lambda v: 255 if v > 24 else 0)
        return m.histogram()[255] / (m.width * m.height)
    differs = share(a, b)
    # the test only tells when the game there does not look like the panel (or a black box) itself
    ink = Image.new("RGB", b.size, PANEL_INK)
    game_vs_panel = min(share(b, ink), share(b, Image.new("RGB", b.size, (0, 0, 0))))
    rep = {"differs": round(differs, 3), "game_vs_panel": round(game_vs_panel, 3)}
    if differs <= PANEL_SAME and game_vs_panel > PANEL_SHOWN:
        rep["leaves_out"] = True
    elif differs > PANEL_SHOWN:
        rep["leaves_out"] = False
    else:
        rep["leaves_out"] = None
    return rep


def local_agent_host():
    """An AgentHost for the game on THIS PC (local mode on Windows): the game window wherever it is on the desktop."""
    conn, token = connect_local(os.path.join(os.path.expanduser("~"), "ballxpit-helper"))
    h = AgentHost(None, "ballxpit-helper", conn=conn, token=token, monitor=None)
    h.player = True
    h.agent_notes = getattr(conn, "agent_notes", [])
    return h


def make_agent_host(cfg):
    """An AgentHost for a remote config (helper/config.json mode "remote")."""
    return AgentHost(cfg.get("ssh_host") or os.environ.get("BALLXPIT_SSH_HOST"),
                     cfg.get("remote_work_dir") or "ballxpit-helper")
