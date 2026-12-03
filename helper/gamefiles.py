"""Where the helper reads the game's data folder (Balls_Data) from: this PC, or the game PC through the job agent.

The building models, the town scene and their textures (gamemodels.py, gamescene.py) read byte ranges of the
install's serialized files. On the game's own PC that is a plain file read. When the helper runs on another PC (remote
mode: config.json "mode": "remote"), RemoteFiles asks the job agent on the game PC (helper/agent.py, its `list` and
`read` ops: read-only, any path) for the same ranges, in 1 MB blocks kept in memory, so a model costs a few round
trips the first time and none after (the models are cached as GLB files on this PC, gamemodels.Models). The agent
connection opens on the first read and closes after IDLE_CLOSE seconds without one; while a job runs on the game PC it
is not opened (the job has the agent), and a read raises Busy, which the models answer as "try again" rather than
"no model". Nothing is written on the game PC.
"""
import fnmatch
import ntpath
import os
import re
import threading
import time
from collections import OrderedDict

from .gameart import APP_DIR, DATA_DIR, ArtError

BLOCK = 1 << 20              # bytes a read asks the game PC for at least
MAX_CALL = 8 << 20           # bytes in one agent call at most (agent.READ_CHUNK)
MAX_CACHED = 384 << 20       # blocks kept in memory at most (least recently used go first)
IDLE_CLOSE = 30              # seconds without a read before the agent connection closes


class Busy(ArtError):
    """The game PC cannot be read now (a job is using it, or it did not answer): try again later."""


KEY_GLOBS = ("*.assets", "*.resS", "level2")   # the serialized files, their streamed data, the town scene


class LocalFiles:
    """The data folder on this PC."""

    remote = False
    failures = 0

    def __init__(self, data_dir):
        self.dir = data_dir

    def path(self, name):
        return os.path.join(self.dir, name)

    def names(self, pattern="*"):
        try:
            return sorted(n for n in os.listdir(self.dir) if fnmatch.fnmatch(n, pattern)
                          and os.path.isfile(os.path.join(self.dir, n)))
        except OSError:
            return []

    def exists(self, name):
        return os.path.isfile(os.path.join(self.dir, name))

    def read(self, name, off, n):
        with open(os.path.join(self.dir, name), "rb") as f:
            f.seek(off)
            return f.read(n)

    def entries(self):
        """(name, size, mtime) of the files the install key is made of."""
        out = []
        for pat in KEY_GLOBS:
            for n in self.names(pat):
                st = os.stat(os.path.join(self.dir, n))
                out.append((n, st.st_size, int(st.st_mtime)))
        return out

    def close(self):
        pass


class RemoteFiles:
    """The data folder on the game PC, read through the job agent. connect() returns an open AgentHost (tests: one
    over helper/fakeagent.py); busy() says whether a job is using the game PC now."""

    remote = True

    def __init__(self, connect, cfg=None, busy=None, clock=time.monotonic, idle_close=IDLE_CLOSE,
                 max_cached=MAX_CACHED):
        self.connect = connect
        self.cfg = cfg or {}
        self.busy = busy or (lambda: False)
        self.clock = clock
        self.idle_close = idle_close
        self.max_cached = max_cached
        self.lock = threading.RLock()
        self.agent = None
        self.used = 0.0
        self.closer = None
        self.dir = None
        self.listing = None        # name -> (size, mtime)
        self.blocks = OrderedDict()   # (name, block number) -> bytes
        self.cached = 0
        self.stats = {"connects": 0, "calls": 0, "bytes": 0, "secs": 0.0}
        # Busy raised so far: a model built while it went up may have lost parts to an inner `except ArtError`,
        # so Models keeps nothing built across a change (gamemodels.Models._failed_since)
        self.failures = 0
        self.pathmod = ntpath

    # --- the agent connection
    def _busy(self, msg):
        self.failures += 1
        return Busy(msg)

    def _agent(self):
        if self.agent is None:
            if self.busy():
                raise self._busy("a job is using the game PC; its models load after it")
            try:
                self.agent = self.connect()
            except Exception as e:  # noqa: BLE001  (ssh, the agent, the network: all mean "not now")
                raise self._busy(f"could not reach the game PC ({e})") from None
            self.stats["connects"] += 1
            self.pathmod = getattr(self.agent, "path", ntpath)   # the game PC's own separators, kept for later
            self._arm_closer()
        self.used = self.clock()
        return self.agent

    def _call(self, op, **args):
        with self.lock:
            if self.agent is not None and self.busy():
                self._close()             # a job started: it has the game PC, the models wait
                raise self._busy("a job is using the game PC; its models load after it")
            a = self._agent()
            t = time.monotonic()
            try:
                h, data = a.call(op, timeout=120, **args)
            except Exception as e:  # noqa: BLE001
                if str(e).startswith("game PC: "):   # the op failed there; the connection is fine
                    if op in ("read", "list") and not re.search(r"FileNotFound|DirectoryNotFound|No such file",
                                                                 str(e)):
                        # failed there for another reason (a file locked by an update, access refused): may pass
                        # later, and counts as a failure so nothing built meanwhile is kept
                        raise self._busy(f"{e} ({args.get('path') or args.get('dir')})") from None
                    raise ArtError(f"{e} ({args.get('path') or args.get('dir')})") from None
                self._close()
                raise self._busy(f"the game PC did not answer ({e})") from None
            self.stats["calls"] += 1
            self.stats["bytes"] += len(data or b"")
            self.stats["secs"] += time.monotonic() - t
            self.used = self.clock()
            return h, data

    def _arm_closer(self):
        def run():
            while True:
                time.sleep(min(5, self.idle_close))
                with self.lock:
                    if self.agent is None:
                        return
                    if self.clock() - self.used >= self.idle_close:
                        self._close()
                        return
        self.closer = threading.Thread(target=run, daemon=True, name="gamefiles-closer")
        self.closer.start()

    def _close(self):
        a, self.agent = self.agent, None
        if a is not None:
            try:
                a.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        with self.lock:
            self._close()

    # --- where the install is
    def _join(self, *parts):
        return self.pathmod.join(*parts)

    def locate(self):
        """Find Balls_Data on the game PC (game_dir in config.json, else Steam's libraries) and list it."""
        with self.lock:
            if self.listing is not None:
                return self.dir
            a = self._agent()
            cands, refused = [], None
            given = self.cfg.get("game_dir")
            if given and _windows_path(given):
                cands += [self._join(given, DATA_DIR), given]
            else:
                steam = (getattr(a, "hello", None) or {}).get("steam") or r"C:\Program Files (x86)\Steam"
                libs = [steam]
                try:
                    _h, vdf = self._call("read", path=self._join(steam, "steamapps", "libraryfolders.vdf"))
                    for m in re.finditer(r'"path"\s+"([^"]+)"', (vdf or b"").decode("utf-8", "replace")):
                        libs.append(m.group(1).replace("\\\\", "\\"))
                except Busy as e:
                    if self.agent is None:
                        raise             # not reachable now: "try again", never "not installed"
                    # the list of libraries could not be read there: Steam's own folder is still tried, and if
                    # the game is not in it, "try again" (it may be in a library that list names)
                    refused = e
                except ArtError:
                    pass
                for lib in dict.fromkeys(libs):
                    cands.append(self._join(lib, "steamapps", "common", APP_DIR, DATA_DIR))
            for d in cands:
                try:
                    files = self._call("list", dir=d)[0].get("files") or []
                except Busy as e:
                    if self.agent is None:
                        raise             # the connection is gone: try again later
                    refused = e           # this folder could not be read (a drive not ready): the next one may
                    continue
                except ArtError:
                    continue
                if any(f["name"].endswith(".assets") for f in files):
                    self.dir = d
                    self.listing = {f["name"]: (int(f["size"]), int(f["mtime"])) for f in files}
                    return d
            if refused is not None:
                raise refused             # not found, but a folder could not be read: try again later
            raise ArtError("the game's install folder was not found on the game PC (set game_dir in the helper's "
                           "config.json to its BALLxPIT folder)")

    # --- the file interface (LocalFiles')
    def path(self, name):
        self.locate()
        return self._join(self.dir, name)

    def _list(self):
        self.locate()
        return self.listing or {}

    def names(self, pattern="*"):
        return sorted(n for n in self._list() if fnmatch.fnmatch(n, pattern))

    def exists(self, name):
        return name in self._list()

    def entries(self):
        lst = self._list()
        return [(n, lst[n][0], lst[n][1]) for pat in KEY_GLOBS for n in self.names(pat)]

    def read(self, name, off, n):
        lst = self._list()
        if name not in lst:
            raise ArtError(f"{name} is not in the data folder")
        size = lst[name][0]
        off, end = max(0, off), min(size, off + max(0, n))
        if end <= off:
            return b""
        first, last = off // BLOCK, (end - 1) // BLOCK
        with self.lock:
            got = {}
            for b in range(first, last + 1):
                blk = self.blocks.get((name, b))
                if blk is not None:
                    self.blocks.move_to_end((name, b))
                    got[b] = blk
            # one call per run of missing blocks (at most MAX_CALL bytes each)
            runs, run = [], []
            for b in range(first, last + 1):
                if b in got:
                    continue
                if run and (b != run[-1] + 1 or (len(run) + 1) * BLOCK > MAX_CALL):
                    runs.append(run)
                    run = []
                run.append(b)
            if run:
                runs.append(run)
            for run in runs:
                start = run[0] * BLOCK
                length = min(size, (run[-1] + 1) * BLOCK) - start
                _h, data = self._call("read", path=self._join(self.dir, name), offset=start, length=length)
                if len(data or b"") != length:
                    raise self._busy(f"{name}: the game PC sent {len(data or b'')} of {length} bytes")
                for i, b in enumerate(run):
                    got[b] = data[i * BLOCK:(i + 1) * BLOCK]
                    self._keep((name, b), got[b])
            parts = [got[b] for b in range(first, last + 1)]
        data = b"".join(parts)
        lo = off - first * BLOCK
        return data[lo:lo + (end - off)]

    def _keep(self, key, blk):
        old = self.blocks.pop(key, None)
        if old is not None:
            self.cached -= len(old)
        self.blocks[key] = blk
        self.cached += len(blk)
        while self.cached > self.max_cached and len(self.blocks) > 1:
            _k, v = self.blocks.popitem(last=False)
            self.cached -= len(v)


def _windows_path(p):
    return bool(re.match(r"^[A-Za-z]:[\\/]|^\\\\", p or ""))


def files_for(game, cfg, data_dir=None):
    """The file source the models read: data_dir or the install on this PC; in remote mode a copy named in
    game_dir on this PC, else the game PC itself through the agent. Raises ArtError when there is none."""
    from .gameart import find_data_dir
    if data_dir:
        return LocalFiles(data_dir)
    mode = getattr(getattr(game, "host", None), "mode", None)
    try:
        return LocalFiles(find_data_dir(game, cfg))
    except ArtError:
        if mode != "remote":
            raise

    def connect():
        from .agent import make_agent_host
        return make_agent_host(cfg)

    def busy():
        cur = getattr(game, "current", None)
        return cur is not None and getattr(cur, "status", None) == "running"
    return RemoteFiles(connect, cfg, busy)

