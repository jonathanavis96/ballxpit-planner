"""Tests of helper/newday.py's screen walk and save check, with no game: a pretend host whose screen moves from one
named screen to the next on each action, and a pretend save whose day goes up once the town is back.

    python3 -m unittest helper.newday_test

The templates themselves (does each match the live frame) are checked with `python3 -m helper.newday classify` on
the kept live frames; here classify is replaced by the frame's own name.
"""
import os
import tempfile
import unittest
from unittest import mock

from . import newday
from .jobs import Job, Refused

CFG = {
    "dir": "/nonexistent",
    "order": ["lift", "gameplay", "pause_run", "confirm"],
    "town": {"action": ["click", "play"], "phase": "to_run",
             "buttons": {"play": {"template": "x.png", "search": [0, 0, 1, 1]}}},
    "screens": {
        "lift_card": {"template": "x.png", "search": [0, 0, 1, 1]},
        "lift": {"template": "x.png", "search": [0, 0, 1, 1], "action": ["click", "go"], "phase": "to_run",
                 "buttons": {"go": {"template": "x.png", "search": [0, 0, 1, 1]}}},
        "gameplay": {"template": "x.png", "search": [0, 0, 1, 1], "action": ["key", "ESCAPE"], "phase": "in_run"},
        "pause_run": {"template": "x.png", "search": [0, 0, 1, 1], "action": ["click", "base"], "phase": "in_run",
                      "buttons": {"base": {"template": "x.png", "search": [0, 0, 1, 1]}}},
        "confirm": {"template": "x.png", "search": [0, 0, 1, 1], "action": ["click", "yes"], "phase": "in_run",
                    "buttons": {"yes": {"template": "x.png", "search": [0, 0, 1, 1]}}},
    },
}

# screen -> the screen after its action (None: the action does nothing)
FLOW = {"harvest": "town", "town": "lift", "lift": "loading", "loading": "gameplay", "gameplay": "pause_run", "pause_run": "confirm",
        "confirm": "loading2", "loading2": "town2"}


class FakeHost:
    agent = True

    def __init__(self, screens, flow=FLOW, day=7, harvested=True, stuck=None, battles=30):
        self.screen = screens
        self.flow = dict(flow)
        self.day, self.harvested, self.battles = day, harvested, battles
        self.sha = "s0"
        self.clicks = []
        self.keys = []
        self.stuck = stuck            # a screen whose action never takes
        self.looks = 0
        self.after_town = 0

    # the screen
    def _png(self):
        name = self.screen
        if name.startswith("loading"):  # a load: unknown for two looks, then the next screen
            self.looks += 1
            if self.looks >= 2:
                self.looks = 0
                self.screen = self.flow[name]
        return name.encode()

    def desktop_steps(self, steps):
        shots = {}
        acted = False
        for st in steps:
            if st[0] == "shot":
                shots[st[1]] = self._png()
            elif st[0] in ("click", "tap"):
                self.clicks.append((st[1], st[2], self.screen))
                acted = True
            elif st[0] == "key":
                self.keys.append((st[1], self.screen))
                acted = True
        if acted and self.screen != self.stuck and not self.screen.startswith("loading"):
            if self.screen == "town" and not any(s[0] in ("click", "tap") for s in steps):
                pass
            else:
                self.screen = self.flow.get(self.screen, self.screen)
        if self.screen == "lift":  # the game writes the save as the run starts: the harvest flag is cleared
            self.harvested = False
        if self.screen == "town2" and not self.after_town:
            self.after_town += 1
            self.battles += 1
        return {"shots": shots, "stopped": None, "log": [], "cursor": [0, 0], "times": {}}

    def window_state(self):
        return {"running": True, "window": [0, 69, 2560, 1440], "on_game_monitor": True}

    def sha1(self, p):
        return self.sha


class FakeAgentHost(FakeHost):
    """The agent path: screens_wait answers with the screen showing (loads pass inside the wait, as on the game PC)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.waits = []

    def call(self, op, payload=b"", timeout=60, **args):
        if op == "screens_set":
            self.templates = args["templates"]
            return {"ok": True, "count": len(args["templates"])}, b""
        assert op == "screens_wait", op
        self.waits.append(dict(args))
        while self.screen.startswith("loading"):
            self.screen = self.flow[self.screen]
        if self.screen == "town2" and not self.after_town:
            self.after_town += 1
            self.battles += 1
        name = {"town2": "town"}.get(self.screen, self.screen)
        names = [sc["name"] for sc in args["screens"]]
        if name not in names:
            return {"found": False, "scores": {}}, self.screen.encode()
        sc = args["screens"][names.index(name)]
        return {"found": True, "screen": name, "buttons_ok": True, "waited_ms": 5, "looks": 1,
                "buttons": {b["name"]: [1.0, 100, 200, 120] for b in sc["buttons"]}}, b""


class FakeGame:
    def __init__(self, host):
        self.host = host
        self.cfg = {}

    def save_path(self):
        return "/save/meta1.yankai"

    def read_save(self):
        return f"{self.host.day}|{int(self.host.harvested)}|{self.host.battles}".encode()

    def sleep(self, s):
        pass

    def step_relaunch(self, job):
        raise AssertionError("not expected")

    def step_continue(self, job):
        if self.host.screen == "menu":  # from the main menu at the start; after the pause-menu save the town stays
            self.host.screen = "town"


def fake_classify(png, cfg):
    name = png.decode()
    if name.startswith("loading"):
        return "unknown", {"scores": {}}
    if name in ("town", "town2"):
        return "town", {"harvest_available": name == "town2"}
    if name == "menu":
        return "menu", {}
    if name == "harvest":
        return "harvest", {}
    if name == "lift_card":
        return name, {}
    if name in cfg["screens"]:
        return name, {"scores": {}}
    return "unknown", {"scores": {}}


def fake_read_day(d):
    day, harvested, battles = d.split(b"|")
    return {"day": int(day), "harvested": harvested == b"1", "harvests": 3, "battles": int(battles),
            "world": 2000, "last_harvest": 1000}


def fake_match(g, cfg, spec):
    return 1.0, 200, (0, 0), (10, 10)


class NewDayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="newday-test-")
        self.patches = [
            mock.patch.object(newday, "classify", fake_classify),
            mock.patch.object(newday, "_frame_key", lambda png: float(len(png))),
            mock.patch.object(newday, "find_buttons",
                              lambda g, cfg, spec: ({b: {"ncc": 1.0, "centre": [100, 200]} for b in
                                                     spec.get("buttons", {})}, True)),
            mock.patch.object(newday, "_match", fake_match),
            mock.patch.object(newday, "read_day", fake_read_day),
            mock.patch.object(newday, "keep", lambda job, name, png: None),
            mock.patch.object(newday, "_ha", lambda: _FakeHa()),
            mock.patch("helper.pause.resume", lambda game, job, step: False),  # (it needs a real picture)
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def job(self):
        return Job("newday", {}, jobs_dir=self.tmp)

    def opts(self, **kw):
        return newday.options(dict({"unknown_wait": 5, "look_every": 0}, **kw))

    def run_job(self, h, job, o, **kw):
        """newday.run with the pause-menu save as a read of the pretend save (helper/pause.py is tested elsewhere)."""
        game = FakeGame(h)
        with mock.patch("helper.pause.to_main_menu", lambda g, j, step: g.read_save()):
            newday.run(game, job, o, cfg=CFG, **kw)

    def test_town_to_new_day(self):
        h = FakeHost("town")
        job = self.job()
        self.run_job(h, job, self.opts())
        self.assertFalse(job.result["after"]["harvested"])
        self.assertEqual(job.result["after"]["battles"], 31)
        self.assertEqual(job.result["screens"], ["town", "lift", "gameplay", "pause_run", "confirm", "town"])
        self.assertEqual(h.keys, [("ESCAPE", "gameplay")])
        self.assertEqual([c[2] for c in h.clicks], ["town", "lift", "pause_run", "confirm"])
        self.assertTrue(all(s["ok"] for s in job.steps))
        self.assertIn("battles 30 -> 31", [s for s in job.steps if s["name"] == "a new harvest"][0]["detail"])

    def test_menu_first(self):
        h = FakeHost("menu")
        job = self.job()
        self.run_job(h, job, self.opts())
        self.assertEqual(job.result["after"]["battles"], 31)
        self.assertEqual(job.result["screens"][0], "menu")

    def test_unknown_screen_never_clicked(self):
        h = FakeHost("town", flow=dict(FLOW, lift="mystery"))
        job = self.job()
        clock = iter(range(0, 1000, 3)).__next__
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts(), clock=clock)
        self.assertEqual([c[2] for c in h.clicks], ["town", "lift"])
        self.assertIn("not one this job knows", job.steps[-1]["detail"])

    def test_stuck_click_stops(self):
        h = FakeHost("town", stuck="pause_run")
        job = self.job()
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertEqual(sum(1 for c in h.clicks if c[2] == "pause_run"), newday.SAME_LIMIT)
        self.assertIn("did not change", job.steps[-1]["detail"])

    def test_harvest_mode_closed_first(self):
        h = FakeHost("harvest")
        job = self.job()
        self.run_job(h, job, self.opts())
        self.assertEqual(h.keys[0], ("ESCAPE", "harvest"))
        self.assertIn("leave harvest mode", [s["name"] for s in job.steps])
        self.assertFalse(job.result["after"]["harvested"])

    def test_unused_harvest_refused(self):
        h = FakeHost("town", harvested=False)
        job = self.job()
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertEqual(h.clicks, [])
        self.assertEqual(h.keys, [])
        job2 = self.job()
        h2 = FakeHost("town", harvested=False)
        self.run_job(h2, job2, self.opts(waste_harvest=True))
        self.assertFalse(job2.result["after"]["harvested"])

    def test_run_not_counted_fails(self):
        h = FakeHost("town")
        h.after_town = 1  # the pretend game never counts the battle
        job = self.job()
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertIn("not + 1", job.steps[-1]["detail"])

    def test_no_save_reads_the_run_start_save(self):
        h = FakeHost("town")
        job = self.job()
        game = FakeGame(h)
        with mock.patch("helper.pause.to_main_menu", side_effect=AssertionError("no pause save with save=False")):
            newday.run(game, job, self.opts(save=False), cfg=CFG)
        self.assertFalse(job.result["after"]["harvested"])

    def test_unreadable_save_refused(self):
        h = FakeHost("town")
        job = self.job()
        with mock.patch.object(newday, "read_day", lambda d: {"day": 7, "harvested": None, "harvests": 3,
                                                              "battles": 30}), self.assertRaises(Refused):
            self.run_job(h, job, self.opts(waste_harvest=True))
        self.assertEqual((h.clicks, h.keys), ([], []))

    def test_harvest_flag_still_set_fails(self):
        h = FakeHost("town", flow=dict(FLOW))
        job = self.job()
        real = fake_read_day
        with mock.patch.object(newday, "read_day", lambda d: dict(real(d), harvested=True)), \
                self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertIn("not false", job.steps[-1]["detail"])

    def test_refresh_wait(self):
        self.assertEqual(newday.refresh_wait({"harvested": False}), 0)
        self.assertEqual(newday.refresh_wait({"harvested": True, "world": 1600, "last_harvest": 1000}), 0)
        self.assertEqual(newday.refresh_wait({"harvested": True, "world": 1214, "last_harvest": 1000}), 391)
        self.assertIsNone(newday.refresh_wait({"harvested": True, "world": None, "last_harvest": 1000}))
        self.assertEqual(newday.refresh_wait({"harvested": True, "world": 1214, "last_harvest": 1000}, age=100), 296)
        self.assertEqual(newday.refresh_wait({"harvested": True, "world": 1214, "last_harvest": 1000}, age=500), 0)

    def test_waits_for_the_harvest_refresh(self):
        # live 3 Dec 06:13: a pit run 214 world s after the harvest left DidHarvestToday true; the job now waits first
        h = FakeHost("town")
        job = self.job()
        real = fake_read_day
        slept = []
        with mock.patch.object(newday, "read_day", lambda d: dict(real(d), world=1214)):
            self.run_job(h, job, self.opts(), sleep=slept.append)
        self.assertEqual(slept, [391])
        self.assertIn("waited 391 s", [s for s in job.steps if s["name"] == "harvest refresh"][0]["detail"])

    def test_no_run_waits_and_saves_without_a_pit_run(self):
        h = FakeHost("town")
        job = self.job()
        real = fake_read_day
        slept = []
        reads = []

        def rd(d):  # the save before: 500 world s after the harvest; the pause-menu save: the clock cleared it
            reads.append(d)
            return dict(real(d), world=1500) if len(reads) == 1 else dict(real(d), world=2105, harvested=False)
        with mock.patch.object(newday, "read_day", rd):
            self.run_job(h, job, self.opts(run=False), sleep=slept.append)
        self.assertEqual(slept, [105])
        self.assertEqual((h.clicks, h.keys), ([], []))
        self.assertEqual(job.result["screens"], [])
        self.assertIn("no pit run", job.steps[-1]["detail"])

    def test_no_run_no_save_returns_after_the_wait(self):
        h = FakeHost("town")
        job = self.job()
        self.run_job(h, job, self.opts(run=False, save=False), sleep=lambda s: self.fail("slept"))
        self.assertEqual((h.clicks, h.keys), ([], []))
        self.assertTrue(all(s["ok"] for s in job.steps))

    def test_no_run_no_save_refused_when_the_game_closed_during_the_wait(self):
        h = FakeHost("town")
        job = self.job()
        states = iter([{"running": True, "window": [0, 69, 2560, 1440], "on_game_monitor": True},
                       {"running": False}])
        h.window_state = lambda: next(states)
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts(run=False, save=False), sleep=lambda s: None)
        self.assertEqual(job.steps[-1]["name"], "a new harvest")
        self.assertIn("closed during the refresh wait", job.steps[-1]["detail"])

    def test_refresh_too_far_refused_unclicked(self):
        h = FakeHost("town")
        job = self.job()
        real = fake_read_day
        with mock.patch.object(newday, "read_day", lambda d: dict(real(d), world=1001)), \
                self.assertRaises(Refused):
            self.run_job(h, job, self.opts(max_refresh_wait=60), sleep=lambda s: self.fail("slept"))
        self.assertEqual((h.clicks, h.keys), ([], []))
        self.assertIn("comes back in", job.steps[-1]["detail"])

    def test_missing_config(self):
        self.assertIsNone(newday.load_config(os.path.join(self.tmp, "none.json")))


class NewDayAgentTest(NewDayTest):
    """The same walks through the agent path (screens_wait on the game PC)."""

    def setUp(self):
        super().setUp()
        self.patches.append(mock.patch.object(newday, "agent_screens", fake_agent_screens))
        self.patches[-1].start()

    def test_agent_path_walk(self):
        h = FakeAgentHost("town")
        job = self.job()
        self.run_job(h, job, self.opts())
        self.assertEqual(job.result["screens"], ["town", "lift", "gameplay", "pause_run", "confirm", "town"])
        self.assertEqual([c[2] for c in h.clicks], ["town", "lift", "pause_run", "confirm"])
        self.assertEqual(h.waits[1]["not"], "town")  # the screen just acted on is skipped for RETRY_MS
        self.assertEqual(h.waits[1]["not_ms"], newday.RETRY_MS)

    def test_agent_stuck_stops(self):
        h = FakeAgentHost("town", stuck="pause_run")
        job = self.job()
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertEqual(sum(1 for c in h.clicks if c[2] == "pause_run"), newday.SAME_LIMIT)

    def test_agent_unknown_stops_unclicked(self):
        h = FakeAgentHost("town", flow=dict(FLOW, lift="mystery"))
        job = self.job()
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertEqual([c[2] for c in h.clicks], ["town", "lift"])
        self.assertIn("not one this job knows", job.steps[-1]["detail"])

    def test_agent_harvest_mode_closed_first(self):
        h = FakeAgentHost("harvest")
        job = self.job()
        self.run_job(h, job, self.opts())
        self.assertEqual(h.keys[0], ("ESCAPE", "harvest"))
        self.assertEqual(job.result["screens"][:2], ["harvest", "town"])
        self.assertFalse(job.result["after"]["harvested"])

    def test_agent_harvest_mode_mid_walk_stops(self):
        h = FakeAgentHost("town", flow=dict(FLOW, lift="harvest"))
        job = self.job()
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertIn("harvest mode opened during the walk", job.steps[-1]["detail"])

    def test_agent_buttons_not_found(self):
        h = FakeAgentHost("town")
        orig = h.call

        def call(op, payload=b"", timeout=60, **args):
            r, png = orig(op, payload, timeout, **args)
            if r.get("screen") == "pause_run":
                r["buttons_ok"] = False
            return r, png
        h.call = call
        job = self.job()
        with self.assertRaises(Refused):
            self.run_job(h, job, self.opts())
        self.assertNotIn("pause_run", [c[2] for c in h.clicks])


def fake_agent_screens(cfg):
    screens = [{"name": n, "tpl": n, "buttons": [{"name": b, "tpl": f"{n}.{b}"} for b in
                                                  (cfg["screens"][n].get("buttons") or {})]} for n in cfg["order"]]
    screens.append({"name": "town", "tpl": "town", "buttons": [{"name": b, "tpl": f"town.{b}"} for b in
                                                               (cfg["town"].get("buttons") or {})]})
    screens.append({"name": "harvest", "tpl": "harvest", "buttons": []})
    return [], b"", screens


class RealConfigTest(unittest.TestCase):
    def test_agent_templates_fit(self):
        """data/ref/newday.json as the agent gets it: every search box holds its template, offsets add up."""
        cfg = newday.load_config()
        if cfg is None:
            self.skipTest("no data/ref/newday.json")
        tpls, payload, screens = newday.agent_screens(cfg)
        off = 0
        for t in tpls:
            self.assertEqual(t["off"], off)
            x0, y0, x1, y1 = t["search"]
            self.assertGreaterEqual(x1 - x0, t["w"], t["name"])
            self.assertGreaterEqual(y1 - y0, t["h"], t["name"])
            self.assertTrue(0 <= x0 and x1 <= 2560 and 0 <= y0 and y1 <= 1509, t["name"])
            off += t["w"] * t["h"]
        self.assertEqual(len(payload), off * 4)
        names = {t["name"] for t in tpls}
        for sc in screens:
            self.assertIn(sc["tpl"], names)
            for b in sc["buttons"]:
                self.assertIn(b["tpl"], names)
        self.assertEqual(screens[-1]["name"], "town")


class _FakeHa:
    @staticmethod
    def gray(a):
        return a

    @staticmethod
    def load_rgb(png):
        return png


if __name__ == "__main__":
    unittest.main()
