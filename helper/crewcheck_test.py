"""Step 1c of the harvest job, the crew check (helper/harvest.py _refuse_lost_crew): a plan whose launch drops the crew
out of the town at once in this helper's engine is refused before anything is written (8 Dec, "A Fruitless Endeavor":
a plan from an engine without the board's bottom side walls; every worker out 0.14 s after its launch, 0 gathered)."""
import json
import os
import shutil
import tempfile
import types
import unittest
import unittest.mock

from . import engine
from .config import ROOT

SAVE = os.path.join(ROOT, "data", "fixtures", "save-2dec-1554", "meta1.yankai")


def _hv():
    """helper.harvest, imported when a test runs: it needs numpy, and selftest imports this module on a bare Python too
    (BarePythonTests)."""
    from . import harvest
    return harvest


class _Refused(Exception):
    pass


class _Job:
    def __init__(self, d):
        self.dir, self.steps, self.logs = d, [], []

    def ok(self, name, detail):
        self.steps.append((name, True, detail))

    def fail(self, name, detail):
        self.steps.append((name, False, detail))
        raise _Refused(detail)

    def log(self, msg):
        self.logs.append(msg)


def _path(char, end, t0, t1):
    return {"char": char, "end": end, "points": [[17.65, -0.84, t0], [17.53, -0.69, t0 + 0.03], [17.87, -0.86, t1]]}


class CrewCheckTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="crewcheck-")
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_lost_at_launch_counts_only_workers_out_within_a_second_of_their_launch(self):
        paths = [_path("kA", "returned", 0.0, 0.137), _path("kB", "returned", 0.3, 0.437),
                 _path("kC", "returned", 0.6, 9.0), _path("kD", "clock", 0.9, 20.0)]
        self.assertEqual([c for c, _ in _hv().lost_at_launch(paths)], ["kA", "kB"])

    def _run(self, paths, writes=True, in_save=False):
        job = _Job(self.d)
        out = types.SimpleNamespace(stdout=json.dumps({"paths": paths}).encode())
        with open(SAVE, "rb") as f:
            town = f.read()
        with unittest.mock.patch.object(engine, "run", return_value=out) as run:
            try:
                _hv()._refuse_lost_crew(job, town, 17.6512508392334, (-0.6293203830718994, 0.7771459817886353),
                                     ["kRecaller", "kCogitator"], None, writes, in_save)
            except _Refused:
                pass
        return job, run

    def test_the_fruitless_launch_is_refused_before_anything_is_written(self):
        job, run = self._run([_path(f"k{i}", "returned", 0.3 * i, 0.3 * i + 0.137) for i in range(10)])
        name, ok, detail = job.steps[-1]
        self.assertEqual((name, ok), ("crew check", False))
        self.assertIn("loses 10 of 10 workers", detail)
        self.assertIn("Refused before writing anything", detail)
        args = run.call_args[0][0]
        # the game's own run: the plan's exact bits, scripted aim, the website's frame time when the plan names none
        self.assertEqual(args[0], "paths")
        for k, v in (("--launch-x", "17.6512508392334"), ("--launch-aim", "-0.6293203830718994,0.7771459817886353"),
                     ("--aim", "scripted"), ("--frame-dt", "0.00390625"), ("--order", "kRecaller,kCogitator")):
            self.assertEqual(args[args.index(k) + 1], v)

    def test_a_crew_that_stays_passes(self):
        paths = [_path(f"k{i}", "clock", 0.3 * i, 20.0) for i in range(9)] + [_path("k9", "returned", 2.7, 2.8)]
        job, _ = self._run(paths)
        self.assertEqual(job.steps[-1][:2], ("crew check", True))
        self.assertIn("keeps 9 of 10", job.steps[-1][2])

    def test_half_the_crew_lost_is_refused(self):
        paths = [_path(f"k{i}", "returned", 0.3 * i, 0.3 * i + 0.2) for i in range(4)] + \
                [_path(f"c{i}", "clock", 1.5 + 0.3 * i, 20.0) for i in range(4)]
        job, _ = self._run(paths)
        self.assertEqual(job.steps[-1][:2], ("crew check", False))

    def test_the_launch_the_save_holds_is_refused_only_when_every_worker_drops_out(self):
        """The town as it is (the auto-harvest's own last launch): half the crew lost still harvests with the rest; all
        of it lost (the Fruitless launch, which the game wrote into that save) is refused."""
        half = [_path(f"k{i}", "returned", 0.3 * i, 0.3 * i + 0.1) for i in range(5)] + \
               [_path(f"c{i}", "clock", 1.5 + 0.3 * i, 20.0) for i in range(4)]
        job, _ = self._run(half, in_save=True)
        self.assertEqual(job.steps[-1][:2], ("crew check", True))
        job, _ = self._run([_path(f"k{i}", "returned", 0.3 * i, 0.3 * i + 0.137) for i in range(9)], in_save=True)
        self.assertEqual(job.steps[-1][:2], ("crew check", False))
        self.assertIn("the launch the save holds", job.steps[-1][2])

    def test_an_engine_failure_refuses_a_write_and_only_notes_it_in_keys_mode(self):
        with open(SAVE, "rb") as f:
            town = f.read()
        for writes in (True, False):
            job = _Job(self.d)
            with unittest.mock.patch.object(engine, "run", side_effect=engine.EngineError("bxp paths failed (101)")):
                try:
                    _hv()._refuse_lost_crew(job, town, 20.0, (0.0, 1.0), [], None, writes)
                except _Refused:
                    pass
            if writes:
                self.assertEqual(job.steps[-1][:2], ("crew check", False))
            else:
                self.assertEqual(job.steps, [])
                self.assertIn("no crew check", job.logs[-1])

    def test_the_real_engine_keeps_a_recorded_launchs_crew(self):
        """The engine itself on a committed save at the launch it holds (a real harvest of 2 Dec): the check passes."""
        try:
            engine.caps()
        except Exception as e:  # no engine build here: the stubbed tests above still cover the step
            self.skipTest(f"no Rust engine ({e})")
        with open(SAVE, "rb") as f:
            town = f.read()
        s0 = _hv().save_facts(town)
        job = _Job(self.d)
        _hv()._refuse_lost_crew(job, town, s0["x"], s0["aim"], list(s0["order"]), None, True)
        self.assertEqual(job.steps[-1][:2], ("crew check", True), job.steps)


if __name__ == "__main__":
    unittest.main()
