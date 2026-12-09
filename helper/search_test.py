"""helper/search.py and /api/search with a stand-in engine (a small Python script speaking `bxp web-search`'s lines):
python3 -m unittest helper.search_test. The real engine's answer is checked by tools/web_search_check.py."""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from . import engine, library, search
from .control_test import ORIGIN, FakeGame

os.environ.setdefault("BXP_LIBRARY", "off")  # these tests never reach the site (the library's own are below, mocked)

# reports every 20 ms until the time in its options is up or "stop" arrives, then answers with its seed and report count
# (and, as a stand-in, `bxp caps` and `bxp pick`: the lowest rank wins; the real rule is engine-rs keep::pick_json)
FAKE = r'''#!%s
import json, sys, threading, time
if sys.argv[1:] == ["caps"]:
    print(json.dumps({"preview": 1, "web_search": 1, "pick": 1, "rounds": 1})); sys.exit(0)
if sys.argv[1:] == ["pick"]:
    rows = json.loads(sys.stdin.read())["rows"]
    ks = sorted((i for i, r in enumerate(rows) if r.get("rank")), key=lambda i: rows[i]["rank"])
    print(json.dumps({"order": ks, "pick": ks[0] if ks else None, "tied": []})); sys.exit(0)
req = json.loads(sys.stdin.readline())
o = req["opts"]
if o.get("fail"):
    print(json.dumps({"error": "bad town"}), flush=True); sys.exit(0)
stop = threading.Event()
def watch():
    for line in sys.stdin:
        if line.strip() == "stop": break
    stop.set()
threading.Thread(target=watch, daemon=True).start()
t0, n = time.time(), 0
print(json.dumps({"progress": {"iters": 0, "best": 0.0, "current": 0.0, "elapsedMs": 0.0, "phase": 1, "harvests": 0,
                               "changed": [], "currentRank": [0, 0, -100.0], "start": {"layout": {}}}}), flush=True)
while time.time() - t0 < o.get("seconds", 0.2) and not stop.is_set():
    n += 1
    print(json.dumps({"progress": {"iters": n, "best": float(n), "current": 0.0, "elapsedMs": 1.0, "phase": 1,
                                   "harvests": n, "changed": []}}), flush=True)
    time.sleep(0.02)
print(json.dumps({"result": {"seed": o["seed"], "reports": n, "town": req["town"]["name"], "stopped": stop.is_set(),
                             "rank": [0, 0, -100.0 - o["seed"]], "score": {"total": 1.0}, "seedOrigin": "zoned",
                             "keptCurrent": False, "layout": {"7": {"x": o["seed"], "y": 0, "rot": 0}},
                             "launchExact": {"x_world": 1.5, "aim": [0.0, 1.0]},
                             "launch": {"x": 1.5, "aim": [0.0, 1.0], "staff": {"7": "kRepentant"}},
                             "library": o.get("library"),
                             "buildings": [{"id": 7, "type": "kGoldMine", "x": o["seed"], "y": 0, "rot": 0, "lvl": 1,
                                            "state": "kNormal", "planned": False}]}}), flush=True)
''' % sys.executable


class SearchTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.exe = os.path.join(d, "bxp")
        with open(self.exe, "w") as f:
            f.write(FAKE)
        os.chmod(self.exe, os.stat(self.exe).st_mode | stat.S_IEXEC)
        # the fake engine runs the searches only; the page's pick (bxp pick, #361) is a stand-in here: the best rank
        # (build first, unlock first, then the check), as the engine's rule puts it in the cases these tests use
        def fake_pick(rows, by_total=False):
            ok = [i for i, r in enumerate(rows) if r and isinstance(r.get("rank"), list)]
            return {"pick": min(ok, key=lambda i: tuple(rows[i]["rank"])) if ok else None}
        for p in (mock.patch.object(engine, "path", lambda: self.exe),
                  mock.patch.object(engine, "pick", fake_pick),
                  mock.patch.object(search, "available", lambda: True)):
            p.start()
            self.addCleanup(p.stop)
        self.logs = tempfile.mkdtemp()
        self.s = search.Searches(log_dir=self.logs)
        self.addCleanup(self.s.stop_all)

    def wait(self, sid, n, since=None, limit=10.0):
        since = since or [0] * n
        got, t0 = [[] for _ in range(n)], time.time()
        while time.time() - t0 < limit:
            r = self.s.poll(sid, since)
            for k, sd in enumerate(r["seeds"]):
                got[k] += sd["reports"]
                since[k] = sd["next"]
            if all(sd["done"] for sd in r["seeds"]):
                return r, got
            time.sleep(0.05)
        self.fail("the searches did not finish")

    def test_each_seed_runs_and_answers(self):
        sid = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 0.2}, {"seed": 2, "seconds": 0.2}])
        r, got = self.wait(sid, 2)
        self.assertEqual([sd["result"]["seed"] for sd in r["seeds"]], [1, 2])
        for k, sd in enumerate(r["seeds"]):
            self.assertEqual(sd["result"]["town"], "t")
            # every report reaches the page once, in order, however the polls fall
            self.assertEqual([p["iters"] for p in got[k]], list(range(0, sd["result"]["reports"] + 1)))

    def log_lines(self, n=1, limit=5.0):
        p, t0 = os.path.join(self.logs, "searches.jsonl"), time.time()
        while time.time() - t0 < limit:
            if os.path.exists(p):
                with open(p) as f:
                    lines = [json.loads(x) for x in f if x.strip()]
                if len(lines) >= n:
                    return lines
            time.sleep(0.05)
        self.fail("no line in searches.jsonl")

    def test_a_finished_search_is_logged_with_the_pages_pick(self):
        town = {"name": "t", "buildings": [{"id": 7, "x": 1, "y": 0, "rotation": 0}]}
        sid = self.s.start(town, [{"seed": 1, "seconds": 0.1, "aim": "scripted"}, {"seed": 2, "seconds": 0.1}])
        self.wait(sid, 2)
        e = self.log_lines()[0]
        self.assertEqual(e["current"], [0, 0, -100.0])
        self.assertEqual([r["seed"] for r in e["seeds"]], [1, 2])
        self.assertEqual(e["opts"]["aim"], "scripted")
        self.assertFalse(e["stopped"])
        # seed 2's check is better (rank -102 < -101): the page takes it; its one move, building 7 from x 1 to x 2
        self.assertEqual(e["pick"]["seed"], 2)
        self.assertEqual(e["pick"]["moves"], {"7": [2, 0, 0]})
        self.assertEqual(e["pick"]["launch"]["x"], 1.5)

    def test_the_shared_librarys_starts_go_to_every_run(self):
        town = {"name": "t", "buildings": [{"id": 7, "type": "kGoldMine", "x": 0, "y": 0, "rotation": 0}]}
        stored = [{"id": 7, "type": "kGoldMine", "lvl": 0, "x": 4, "y": 5, "rot": 1}]
        got = [{"layout": stored, "launch": {"x": 2.0, "aim": [0.0, 1.0]}, "label": "shared library, the same town",
                "dist": 0.0, "value": 1.0}]
        with mock.patch.object(library, "near", return_value=got) as near:
            sid = self.s.start(town, [{"seed": 1, "seconds": 0.05, "frameDt": 0.04, "aim": "scripted"},
                                      {"seed": 2, "seconds": 0.05}])
            r, _ = self.wait(sid, 2)
        self.assertEqual(near.call_args.kwargs["frame_dt"], 0.04)
        self.assertEqual(near.call_args.kwargs["aim"], "scripted")
        for sd in r["seeds"]:
            self.assertEqual(sd["result"]["library"], [{"layout": stored, "launch": {"x": 2.0, "aim": [0.0, 1.0]},
                                                        "label": "shared library, the same town", "dist": 0.0}])

    def test_what_the_helper_spends_before_the_engine_comes_off_the_searchs_time(self):
        def slow(*_a, **_k):
            time.sleep(0.3)
            return []
        sent = []

        class Seed:
            def __init__(self, line):
                sent.append(json.loads(line)["opts"])
                self.done, self.finished = True, threading.Event()
                self.finished.set()
                self.result, self.error, self.current_rank, self.lock = None, "x", None, threading.Lock()

            def stop(self):
                pass
        runs = [{"seed": 1, "seconds": 10, "wallSeconds": 10.0, "planWallSeconds": 13.0}, {"seed": 2, "iters": 5}]
        with mock.patch.object(library, "near", side_effect=slow), mock.patch.object(search, "_Seed", Seed):
            self.s.start({"name": "t"}, runs)
        self.assertTrue(9.0 < sent[0]["wallSeconds"] <= 9.7, sent[0])
        self.assertAlmostEqual(sent[0]["planWallSeconds"] - sent[0]["wallSeconds"], 3.0)
        self.assertEqual(sent[0]["seconds"], 10)
        self.assertEqual(sent[1], {"seed": 2, "iters": 5})  # a fixed number of moves has no time to take it off
        self.assertEqual(runs[0]["wallSeconds"], 10.0)  # the page's own options are not changed

    def test_offline_or_off_the_runs_are_as_they_came(self):
        with mock.patch.object(library, "near", return_value=[]):
            sid = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 0.05}])
            r, _ = self.wait(sid, 1)
        self.assertIsNone(r["seeds"][0]["result"]["library"])
        with mock.patch.object(library, "near", side_effect=RuntimeError("boom")):
            sid = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 0.05}])
            r, _ = self.wait(sid, 1)
        self.assertIsNone(r["seeds"][0]["result"]["library"])
        off = search.Searches(log_dir=None, share=False)
        self.addCleanup(off.stop_all)
        with mock.patch.object(library, "near") as near:
            off.start({"name": "t"}, [{"seed": 1, "seconds": 0.05}])
        near.assert_not_called()

    def test_the_pages_pick_is_shared(self):
        town = {"name": "t", "buildings": [{"id": 7, "type": "kGoldMine", "x": 0, "y": 0, "rotation": 0, "upgrade_lvl": 1}],
                "chunks": [{"cx": 0, "cy": 0, "purchased": True}]}
        sent = []
        with mock.patch.object(library, "near", return_value=[]), \
                mock.patch.object(library, "upload_async", side_effect=lambda e, cfg=None, log=None: sent.append(e)), \
                mock.patch.object(search.config, "load", return_value={"library_id": "b" * 20}):
            sid = self.s.start(town, [{"seed": 1, "seconds": 0.05, "frameDt": 0.04, "aim": "scripted", "goal": "gold"},
                                      {"seed": 2, "seconds": 0.05}])
            self.wait(sid, 2)
            t0 = time.time()
            while not sent and time.time() - t0 < 5:
                time.sleep(0.02)
        self.assertEqual(len(sent), 1)
        e = sent[0]
        self.assertEqual(e["value"], 102.0)  # seed 2's rank -102: the page's pick
        self.assertEqual(e["layout"], [{"id": 7, "type": "kGoldMine", "lvl": 1, "x": 2, "y": 0, "rot": 0}])
        self.assertEqual(e["launch"], {"x": 1.5, "aim": [0.0, 1.0]})  # no staffing: another town's ids mean nothing
        self.assertEqual((e["frame_dt"], e["aim"], e["goal"], e["client"]), (0.04, "scripted", "gold", "b" * 20))
        self.assertEqual(e["sig"], {"c:kGoldMine": 1.0, "l:kGoldMine": 0.5, "p:0,0": 4.0})
        self.assertEqual(set(e), {"v", "sig", "frame_dt", "aim", "goal", "value", "layout", "launch", "helper", "client"})

    def test_an_ended_search_is_logged_as_stopped(self):
        sid = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 30}])
        time.sleep(0.2)
        self.s.stop(sid)
        e = self.log_lines()[0]
        self.assertTrue(e["stopped"])
        self.assertNotIn("pick", e)
        self.assertIn("error", e["seeds"][0])

    def test_soft_stop_answers_with_what_it_has(self):
        sid = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 30}])
        time.sleep(0.3)
        self.assertTrue(self.s.stop(sid, soft=True))
        r, _ = self.wait(sid, 1, limit=5)
        self.assertTrue(r["seeds"][0]["result"]["stopped"])

    def test_stop_ends_them_and_a_new_search_ends_the_last(self):
        a = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 30}])
        procs = [sd.proc for sd in self.s.runs[a]["seeds"]]
        b = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 30}])
        with self.assertRaises(KeyError):
            self.s.poll(a, [0])
        for p in procs:
            p.wait(5)
        self.s.stop(b)
        self.assertEqual(self.s.runs, {})

    def test_an_engine_error_is_the_answer(self):
        sid = self.s.start({"name": "t"}, [{"seed": 1, "fail": True}])
        r, _ = self.wait(sid, 1)
        self.assertEqual((r["seeds"][0]["result"], r["seeds"][0]["error"]), (None, "bad town"))

    def test_a_lost_poll_gets_its_reports_again(self):
        sid = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 0.3}])
        time.sleep(0.15)
        first = self.s.poll(sid, [0])["seeds"][0]
        self.assertTrue(first["reports"])
        # the answer to that poll was lost: asking from 0 again gives the same reports (and the newer ones)
        again = self.s.poll(sid, [0])["seeds"][0]
        self.assertEqual(again["reports"][:len(first["reports"])], first["reports"])
        # asking past them acknowledges them: they are not sent again
        after = self.s.poll(sid, [again["next"]])["seeds"][0]
        self.assertTrue(all(p["iters"] > again["reports"][-1]["iters"] for p in after["reports"]))

    def test_a_start_that_fails_half_way_leaves_nothing_running(self):
        made = []
        real = search._Seed

        def seed(line):
            if len(made) == 2:
                raise OSError("no more processes")
            made.append(real(line))
            return made[-1]
        with mock.patch.object(search, "_Seed", seed):
            with self.assertRaises(search.SearchError):
                self.s.start({"name": "t"}, [{"seed": k, "seconds": 30} for k in range(3)])
        for sd in made:
            sd.proc.wait(5)
        self.assertEqual(self.s.runs, {})

    def test_a_new_search_ends_the_last_unless_beside(self):
        """The rounds (engine-rs rounds.rs): round 2 starts beside the searches that run the whole time; any other start
        ends every search before it."""
        a = self.s.start({"name": "t"}, [{"seed": 1, "seconds": 30}])
        b = self.s.start({"name": "t"}, [{"seed": 2, "seconds": 30}], beside=True)
        self.assertEqual(set(self.s.runs), {a, b})
        c = self.s.start({"name": "t"}, [{"seed": 3, "seconds": 30}])
        self.assertEqual(set(self.s.runs), {c})

    def test_at_most_one_search_per_core(self):
        with mock.patch.object(search.os, "cpu_count", lambda: 2):
            with self.assertRaises(search.SearchError):
                self.s.start({"name": "t"}, [{"seed": k} for k in range(3)])

    def test_refuses_a_bad_request(self):
        with self.assertRaises(search.SearchError):
            self.s.start(None, [{}])
        with self.assertRaises(search.SearchError):
            self.s.start({}, [])


class RouteTests(unittest.TestCase):
    def setUp(self):
        from .server import make_server
        d = tempfile.mkdtemp()
        exe = os.path.join(d, "bxp")
        with open(exe, "w") as f:
            f.write(FAKE)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        for p in (mock.patch.object(engine, "path", lambda: exe), mock.patch.object(search, "available", lambda: True)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(search.SEARCHES.stop_all)
        p = mock.patch.object(search.SEARCHES, "log_dir", tempfile.mkdtemp())  # never the real jobs folder
        p.start()
        self.addCleanup(p.stop)
        self.srv = make_server(FakeGame(), "tok", port=0, quiet=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, path, body=None, token="tok"):
        h = {"Origin": ORIGIN, "Content-Type": "application/json", **({"X-Helper-Token": token} if token else {})}
        data = None if body is None else json.dumps(body).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, data=data, headers=h), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_start_poll_stop(self):
        self.assertTrue(self.call("/api/status")[1]["search"])
        code, body = self.call("/api/search", {"town": {"name": "t"}, "runs": [{"seed": 3, "seconds": 0.1}]})
        self.assertEqual(code, 202)
        sid, t0 = body["id"], time.time()
        while time.time() - t0 < 10:
            code, r = self.call(f"/api/search/{sid}?since=0")
            self.assertEqual(code, 200)
            if r["seeds"][0]["done"]:
                break
            time.sleep(0.05)
        self.assertEqual(r["seeds"][0]["result"]["seed"], 3)
        self.assertEqual(self.call(f"/api/search/{sid}/stop", {})[0], 200)
        self.assertEqual(self.call(f"/api/search/{sid}?since=0")[0], 404)

    def test_needs_the_token(self):
        self.assertEqual(self.call("/api/search", {"town": {}, "runs": [{}]}, token=None)[0], 401)

    def test_since_keeps_each_seed_in_its_place(self):
        code, body = self.call("/api/search", {"town": {"name": "t"}, "runs": [{"seed": 1, "seconds": 0.1}, {"seed": 2, "seconds": 0.1}]})
        sid = body["id"]
        code, r = self.call(f"/api/search/{sid}?since=x,0")
        self.assertEqual((code, len(r["seeds"])), (200, 2))

    def test_bad_request(self):
        self.assertEqual(self.call("/api/search", {"runs": [{}]})[0], 400)


if __name__ == "__main__":
    unittest.main()
