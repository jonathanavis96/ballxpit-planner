"""helper/library.py: the town signature, the mapping of a stored layout onto another town's buildings, and the client
against a stand-in site on 127.0.0.1 (python3 -m unittest helper.library_test). Never reaches the real site."""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from . import library


def town(buildings, plots=((0, 0),)):
    return {"buildings": [dict(id=i, type=t, upgrade_lvl=lv, x=x, y=y, rotation=r) for i, t, lv, x, y, r in buildings],
            "chunks": [{"cx": cx, "cy": cy, "purchased": True} for cx, cy in plots] + [{"cx": 9, "cy": 9, "purchased": False}]}


A = town([(1, "kFarm", 2, 0, 0, 0), (2, "kFarm", 0, 3, 0, 0), (3, "kMine", 1, 6, 0, 1)])


class SignatureTests(unittest.TestCase):
    def test_signature_counts_levels_and_plots(self):
        self.assertEqual(library.signature(A), {"c:kFarm": 2.0, "c:kMine": 1.0, "l:kFarm": 1.0, "l:kMine": 0.5, "p:0,0": 4.0})
        # positions and ids are not part of it: the same buildings elsewhere are the same town
        moved = town([(11, "kFarm", 0, 9, 9, 0), (12, "kFarm", 2, 1, 1, 0), (13, "kMine", 1, 2, 2, 0)])
        self.assertEqual(library.sig_hash(library.signature(moved)), library.sig_hash(library.signature(A)))
        self.assertEqual(library.distance(library.signature(moved), library.signature(A)), 0)
        # a building more, a level more, a plot more
        b = town([(1, "kFarm", 2, 0, 0, 0), (2, "kFarm", 1, 3, 0, 0), (3, "kMine", 1, 6, 0, 1), (4, "kMine", 0, 8, 0, 0)],
                 plots=((0, 0), (0, 1)))
        self.assertEqual(library.distance(library.signature(A), library.signature(b)), 1 + 0.5 + 4)

    def test_planned_buildings_are_not_the_town(self):
        t = town([(1, "kFarm", 0, 0, 0, 0)])
        t["buildings"].append({"id": 2001, "type": "kMine", "x": 1, "y": 1, "planned": True})
        self.assertNotIn("c:kMine", library.signature(t))


class LaunchTests(unittest.TestCase):
    def test_only_a_launch_the_game_allows(self):
        self.assertEqual(library.clean_launch({"x": 2, "aim": [0, 1], "staff": {"1": "x"}, "order": ["kA"]}),
                         {"x": 2.0, "aim": [0.0, 1.0], "order": ["kA"]})
        for bad in ({"x": 2, "aim": [1, 0]}, {"x": 2, "aim": [0, 3]}, {"x": float("nan"), "aim": [0, 1]},
                    {"x": 1e9, "aim": [0, 1]}, {"x": True, "aim": [0, 1]}, {"aim": [0, 1]}, [1], None):
            self.assertIsNone(library.clean_launch(bad), bad)


class _Site(BaseHTTPRequestHandler):
    got = []
    layouts = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Site.got.append((self.path, body, self.headers.get("User-Agent")))
        out = {"layouts": _Site.layouts} if self.path.endswith("/near") else {"ok": True, "best": True}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.cfg = {"library_url": f"http://127.0.0.1:{self.srv.server_port}/api/library"}
        _Site.got, _Site.layouts = [], []
        p = mock.patch.dict("os.environ", {"BXP_LIBRARY": "", "BXP_LIBRARY_URL": ""})
        p.start()
        self.addCleanup(p.stop)

    def test_near_passes_what_the_site_gives(self):
        _Site.layouts = [{"dist": 0, "value": 120.5, "layout": [{"id": 1, "type": "kFarm", "lvl": 2, "x": 5, "y": 6, "rot": 0}],
                          "launch": {"x": 1.0, "aim": [0, 1], "staff": {"1": "kX"}}},
                         {"dist": 3.5, "value": 99, "layout": [{"id": 77, "type": "kMine", "lvl": 0, "x": 7, "y": 8, "rot": 1}],
                          "launch": None},
                         {"dist": 9, "value": 1, "layout": [{"id": 5, "type": "kNothingHere", "x": 0, "y": 0, "rot": 0}]}]
        _Site.layouts.append({"dist": 2, "value": 5, "layout": []})  # an empty one is left out
        got = library.near(A, frame_dt=0.04, aim="scripted", cfg=self.cfg)
        path, body, ua = _Site.got[0]
        self.assertTrue(path.endswith("/api/library/near"))
        self.assertEqual(body, {"v": 1, "sig": library.signature(A), "frame_dt": 0.04, "aim": "scripted", "k": library.NEAR_K})
        self.assertTrue(ua.startswith("ballxpit-helper/"))
        # as stored (the engine maps them onto the town), with their distance for the engine's pick
        self.assertEqual([g["layout"] for g in got], [lay["layout"] for lay in _Site.layouts[:3]])
        self.assertEqual([g["dist"] for g in got], [0, 3.5, 9])
        self.assertEqual([g["launch"] for g in got], [{"x": 1.0, "aim": [0.0, 1.0]}, None, None])
        self.assertIn("the same town", got[0]["label"])

    def test_upload_sends_the_entry_and_keeps_an_anonymous_id(self):
        cfg = dict(self.cfg)
        saved = []
        e = library.entry(A, [{"id": 1, "type": "kFarm", "x": 1, "y": 2, "rot": 0},
                              {"id": 2001, "type": "kMine", "x": 0, "y": 0, "rot": 0, "planned": True}],
                          {"x": 1.0, "aim": [0, 1]}, 123.456, frame_dt=1 / 172, aim="scripted", cfg=cfg, save=saved.append)
        self.assertEqual(e["layout"], [{"id": 1, "type": "kFarm", "lvl": 2, "x": 1, "y": 2, "rot": 0}])
        self.assertRegex(e["client"], r"^[0-9a-f]{20}$")
        self.assertEqual(cfg["library_id"], e["client"])
        self.assertEqual(len(saved), 1)
        self.assertEqual(library.client_id(cfg), e["client"])  # made once
        self.assertTrue(library.upload(e, cfg=self.cfg))
        self.assertEqual(_Site.got[-1][1], e)
        self.assertIsNone(library.entry(A, [], None, 1.0, cfg=cfg))
        self.assertIsNone(library.entry(A, [{"id": 1, "type": "kFarm", "x": 1, "y": 2}], None, float("nan"), cfg=cfg))

    def test_off_and_offline_are_quiet(self):
        with mock.patch.dict("os.environ", {"BXP_LIBRARY": "off"}):
            self.assertEqual(library.near(A, cfg=self.cfg), [])
        self.assertEqual(library.near(A, cfg={**self.cfg, "share_layouts": False}), [])
        self.assertFalse(library.upload({"v": 1}, cfg={**self.cfg, "share_layouts": False}))
        self.assertEqual(_Site.got, [])
        # nothing listening: an empty answer at once, never an error
        self.srv.shutdown()
        self.srv.server_close()
        t0 = time.time()
        self.assertEqual(library.near(A, cfg=self.cfg), [])
        self.assertFalse(library.upload({"v": 1}, cfg=self.cfg))
        self.assertLess(time.time() - t0, 2 * library.TIMEOUT)
        # a non-https address other than this PC's is never asked
        self.assertEqual(library.near(A, cfg={"library_url": "http://example.com/api/library"}), [])


if __name__ == "__main__":
    unittest.main()
