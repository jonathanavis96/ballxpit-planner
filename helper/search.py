"""The website's "Find a better layout" search, run natively on this PC (the page's own search runs in WebAssembly in the
browser; with a helper connected the page sends it here instead, which is faster and uses every core).

One search is one `bxp web-search` process per seed (engine-rs cli/src/websearch_cmd.rs), each given the exact request
the page's WebAssembly search would get, so a seed gives the same layout here as in the browser. The page polls their
reports (GET /api/search/<id>?since=...) and stops them (POST /api/search/<id>/stop) as it stops its own Web Workers.

Nothing here touches the game, its files or the save: the town comes from the page in the request. Only one search
runs at a time (a new one ends the last); a search whose page stops asking for 60 s is ended (the tab was closed).
When a search's seeds have all answered (or it ended), one line goes to searches.jsonl in the jobs folder, beside the
job logs and harvests.jsonl (helper/searchlog.py: the current layout's rank, each seed's best, the page's pick and its moves; the last 50 kept).
"""
import json
import os
import secrets
import subprocess
import threading
import time

from . import engine, searchlog
from .config import HOME_DIR, ROOT

MAX_SEEDS = 64
# s without a poll before a search is ended: a page in a background tab polls about once a minute (the browser's timer
# throttling), so a page that is only hidden is never taken for one that has gone
GONE_S = 180
KEEP_DONE_S = 120  # s a finished search's last reports are kept for the page


class SearchError(Exception):
    pass


def available():
    """True when this helper's bxp can run the website's search (bxp caps web_search)."""
    try:
        return bool(engine.caps().get("web_search"))
    except engine.EngineError:
        return False


class _Seed:
    def __init__(self, req_line):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self.proc = subprocess.Popen([engine.path(), "web-search"], env=engine.env(), cwd=ROOT, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
        self.lock = threading.Lock()
        self.reports = []   # progress reports the page has not acknowledged (it asks from `since`)
        self.base = 0       # the index of reports[0] among all this search's reports
        self.result = None
        self.error = None
        self.done = False
        self.current_rank = None  # the current layout's rank, from the report the search sends before it starts
        self.finished = threading.Event()
        try:
            self.proc.stdin.write(req_line)
            self.proc.stdin.flush()
        except OSError as e:
            self.error, self.done = f"the engine did not take the search: {e}", True
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for raw in self.proc.stdout:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                with self.lock:
                    if "progress" in msg:
                        self.reports.append(msg["progress"])
                        if self.current_rank is None and isinstance(msg["progress"], dict):
                            self.current_rank = msg["progress"].get("currentRank")
                    elif "result" in msg:
                        self.result = msg["result"]
                    elif "error" in msg:
                        self.error = str(msg["error"])
        finally:
            self.proc.wait()
            for f in (self.proc.stdin, self.proc.stdout):
                try:
                    f.close()
                except (OSError, ValueError):
                    pass
            with self.lock:
                if self.result is None and self.error is None:
                    self.error = f"the engine stopped without an answer (exit {self.proc.returncode})"
                self.done = True
            self.finished.set()

    def take(self, since):
        """Reports from index `since` on, and the answer once there is one. Asking from `since` acknowledges the ones
        before it (they are dropped); a poll whose answer was lost asks again from the same place and gets them again."""
        with self.lock:
            drop = min(len(self.reports), max(0, since - self.base))
            del self.reports[:drop]
            self.base += drop
            d = {"reports": list(self.reports), "next": self.base + len(self.reports), "done": self.done}
            if self.done:
                d["result"], d["error"] = self.result, self.error
            return d

    def ask_stop(self):
        """The search ends at its next report and answers with the best layout found so far."""
        try:
            if self.done:
                return
            self.proc.stdin.write(b"stop\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def stop(self):
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass


class Searches:
    def __init__(self, log_dir=os.path.join(HOME_DIR, "jobs")):
        self.log_dir = log_dir  # searches.jsonl goes here (None: no log)
        self.lock = threading.Lock()
        self.starting = threading.Lock()  # one start at a time: two at once would both outlive the other's stop_all
        self.runs = {}  # id -> {"seeds": [_Seed], "seen": monotonic time of the last poll}
        threading.Thread(target=self._reap, daemon=True).start()

    def start(self, town, runs):
        """runs: the options of each seed's search, as the page's WebAssembly search gets them. Ends any search before."""
        most = min(MAX_SEEDS, os.cpu_count() or MAX_SEEDS)
        if not isinstance(town, dict) or not isinstance(runs, list) or not runs or len(runs) > most:
            raise SearchError(f"a search needs a town and 1 to {most} runs (one per core)")
        if not all(isinstance(o, dict) for o in runs):
            raise SearchError("each run's options must be an object")
        if not available():
            raise SearchError("this helper's engine cannot run the website's search: update the helper")
        with self.starting:
            self.stop_all()
            sid = secrets.token_hex(6)
            town_json = json.dumps(town, separators=(",", ":"))
            seeds = []
            try:
                for o in runs:
                    seeds.append(_Seed(('{"town":%s,"opts":%s}\n' % (town_json, json.dumps(o, separators=(",", ":")))).encode()))
            except (OSError, ValueError, TypeError) as e:
                for s in seeds:  # the ones already running would otherwise go on with nobody to stop them
                    s.stop()
                raise SearchError(f"the engine did not start: {e}")
            run = {"seeds": seeds, "seen": time.monotonic(), "stopped": False}
            with self.lock:
                self.runs[sid] = run
            threading.Thread(target=self._log_when_done, args=(town, runs, run, time.time()), daemon=True).start()
            return sid

    def _log_when_done(self, town, runs, run, started):
        """Once every seed has answered or ended: the search's line in searches.jsonl (helper/searchlog.py). A log that
        cannot be written never touches the search."""
        for s in run["seeds"]:
            s.finished.wait()
        if not self.log_dir:
            return
        try:
            seeds = []
            for s in run["seeds"]:
                with s.lock:
                    seeds.append({"result": s.result, "error": s.error, "current_rank": s.current_rank})
            searchlog.append(self.log_dir, searchlog.entry(town, runs, seeds, started, stopped=run["stopped"]))
        except Exception:  # noqa: BLE001 (the log is a record, never a reason for a search to fail)
            pass

    def poll(self, sid, since):
        with self.lock:
            run = self.runs.get(sid)
            if not run:
                raise KeyError(sid)
            run["seen"] = time.monotonic()
        since = list(since) + [0] * (len(run["seeds"]) - len(since))
        return {"seeds": [s.take(n) for s, n in zip(run["seeds"], since)]}

    def stop(self, sid, soft=False):
        """soft: each search answers with the best layout found so far (polls go on); else they are ended."""
        if soft:
            with self.lock:
                run = self.runs.get(sid)
            if run:
                run["stopped"] = True
            for s in (run or {}).get("seeds", []):
                s.ask_stop()
            return run is not None
        with self.lock:
            run = self.runs.pop(sid, None)
        if run and not all(s.done for s in run["seeds"]):
            run["stopped"] = True
        for s in (run or {}).get("seeds", []):
            s.stop()
        return run is not None

    def stop_all(self):
        with self.lock:
            ids = list(self.runs)
        for sid in ids:
            self.stop(sid)

    def _reap(self):
        while True:
            time.sleep(5)
            now = time.monotonic()
            with self.lock:
                old = [sid for sid, r in self.runs.items()
                       if now - r["seen"] > (KEEP_DONE_S if all(s.done for s in r["seeds"]) else GONE_S)]
            for sid in old:
                self.stop(sid)


SEARCHES = Searches()
