"""helper/cpu.py and GET /api/cpu, offline: python3 -m unittest helper.cpu_test"""
import json
import threading
import unittest
import urllib.error
import urllib.request

from . import cpu
from .control_test import ORIGIN, FakeGame

STAT = "cpu  100 10 50 800 40 5 5 0 0 0\ncpu0 1 1 1 1 1 1 1 0 0 0\n"


class MathTests(unittest.TestCase):
    def test_proc_stat(self):
        busy, total = cpu.parse_proc_stat(STAT)
        self.assertEqual((busy, total), (170, 1010))  # idle 840 (idle+iowait) out of 1010

    def test_windows_numbers(self):
        self.assertEqual(cpu.windows_busy_total(idle=600, kernel=800, user=200), (400, 1000))

    def test_percent(self):
        self.assertAlmostEqual(cpu.percent((100, 1000), (400, 2000)), 30.0)
        self.assertIsNone(cpu.percent((100, 1000), (100, 1000)))
        self.assertEqual(cpu.percent((100, 1000), (5000, 1100)), 100.0)

    def test_meter_first_call_samples_twice_then_deltas(self):
        seq = iter([(0, 0), (50, 100), (150, 200)])
        slept = []
        m = cpu.CpuMeter(read=lambda: next(seq), clock=lambda: 7.0, sleep=slept.append)
        a = m.sample()
        self.assertEqual((a["percent"], a["at"], slept), (50.0, 7.0, [0.25]))
        self.assertEqual(m.sample()["percent"], 100.0)
        self.assertEqual(slept, [0.25])  # not again

    def test_no_source(self):
        m = cpu.CpuMeter(read=lambda: None, sleep=lambda s: None)
        self.assertIsNone(m.sample()["percent"])


class RouteTests(unittest.TestCase):
    def setUp(self):
        from .server import make_server
        self.srv = make_server(FakeGame(), "tok", port=0, quiet=True)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def get(self, token="tok"):
        h = {"Origin": ORIGIN, **({"X-Helper-Token": token} if token else {})}
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + "/api/cpu", headers=h), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def test_shape(self):
        code, body = self.get()
        self.assertEqual(code, 200)
        self.assertEqual(set(body), {"percent", "cores", "at"})
        self.assertTrue(0 <= body["percent"] <= 100 and body["cores"] >= 1 and body["at"] > 1e9)

    def test_needs_the_token(self):
        self.assertEqual(self.get(token=None)[0], 401)


if __name__ == "__main__":
    unittest.main()
