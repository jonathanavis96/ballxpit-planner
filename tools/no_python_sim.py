#!/usr/bin/env python3
"""Fails when Python simulates a harvest, scores a layout or searches one again (4 Dec: "If there's Python Simulator,
just delete it. Because it keeps happening."). engine-rs (bxp) is the only simulator; Python asks it (harvest_sim.run_many,
layout._score_ask, `bxp anneal`).

    python3 tools/no_python_sim.py             # exit 1 and one line per finding
    python3 tools/no_python_sim.py selftest    # the patterns catch what they are for, and this checkout is clean

Patterns, over every .py file git tracks (or would track) except this one:
  NAMES     a def or class with a name of the deleted code (run_py, run_c, FastScore, StageHarvest, ...), or any use of one
  MODULES   an import of a deleted module (or of a compiled core through ctypes: harvest_core)
  FILES     a C source named harvest_core*, anywhere
  bounce    an expression `v - 2 * d * n` or `v -= 2 * d * n` (a velocity mirrored at a wall) inside a loop: a worker's path followed hit by hit
  anneal    a comparison of `.random()` with an `exp(...)`: simulated annealing's acceptance rule
  score     a def named like the deleted scorers (SCORERS) in any module
  switch    a string that switches a tool to a Python engine: "--engine python", HARVEST_PY, TRACE_ENGINE, --python in buy_next

The website too (4 Dec: "live, Rust-only website"): every simulation, score, search, forecast or Buy next number
on it comes from engine-rs's WebAssembly build. Over every .ts, .tsx, .js and .mjs file under web/ (tests left out where
said):
  web-engine  any file under web/engine/ (the TypeScript engine deleted on 3 Dec)
  ts-names    a function, class or const named like a simulator or scorer (WEB_NAMES: incomePerHour, simulateHarvest, ...)
  ts-bounce   `v - 2 * d * n` or `v -= 2 * d * n`: a velocity mirrored at a wall
  ts-anneal   Math.exp(...) and a random() on one line: simulated annealing's acceptance rule
  ts-income   units per hour worked out from the game data's task times (taskSecs[...] and `* 3600) / secs`): an income
              model of regrowth against harvesters' draws
  ts-sequencer  an order of moves worked out on the page: an occupancy map of cells and a loop over the moves left
              (orderMoves until 4 Dec; engine-rs order.rs step_order / move_order does it, replay-checked)
  ts-made-up  a forecast or harvest written as numbers (`median: 412`, `p10: 380`, `kGold: 425`) outside tests and test
              fixtures: forecasts are bxp's (tools/demo_forecast.py)
"""
import ast
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAMES = {"run_py", "run_c", "PackBuilder", "StockDraws", "StageHarvest", "FastScore", "mini_harvest", "harvest_core", "hs_run",
         "_search_reference", "_search_job", "search_relayout", "simulate_harvest", "py_harvest", "harvest_py",
         # the search's starts, engine-rs clusters.rs since 4 Dec (fortstart): layout.py asks for them
         "_fortress_arrange", "_place_in_range", "first_hit_launches", "scrambled", "_py_pack_layout", "_py_pack_start",
         "_py_fortress_start"}
MODULES = {"harvest_core", "bench_engines", "replace_study", "replace_study2", "wood_study3"}
CORE = re.compile(r"(?<![A-Za-z0-9_])(?:lib|_)?harvest_core|harvest_core\.(?:so|dll|dylib|pyd)\b")   # a word or a library file
SCORERS = {"evaluate", "derive_values", "rates_per_hour", "raw_score", "rule_terms", "site_penalty", "wheat_penalty", "dead_penalty",
           "site_job_penalty", "structure_value", "harvest_fn", "hut_runs", "hut_proxy", "score_upgrade", "score_build",
           "score_replace", "score_bundle"}
WEB_NAMES = {"incomePerHour", "simulateHarvest", "harvestSim", "runHarvest", "FastScore", "StageHarvest", "ensembleStock",
             "annealSearch", "simulate", "rollGold", "stockModel", "ratesPerHour", "deriveValues",
             "orderMoves", "sequenceMoves", "moveSequence", "overlapOrder"}
WEB_EXT = (".ts", ".tsx", ".js", ".mjs", ".cjs")
_WEB_DEF = re.compile(r"\b(?:function\s*\*?\s*|class\s+|(?:const|let|var)\s+)(" + "|".join(sorted(WEB_NAMES)) + r")\b")
_WEB_BOUNCE = re.compile(r"[\w.\]]+\s*(?:-=|-)\s*2(?:\.0)?\s*\*\s*[\w.]+\s*\*\s*[\w.\[\]]+")
_WEB_ANNEAL = re.compile(r"Math\.exp\(.*random\(\)|random\(\).*Math\.exp\(")
_WEB_MADE_UP = re.compile(r"\b(?:median|p10|p90|kGold|kWheat|kWood|kStone):\s*-?(?!0[xX])\d")
_COMMENT = re.compile(r"(?:^|\s)//")
SWITCHES = re.compile(r"--engine[ =]python|HARVEST_PY\b|TRACE_ENGINE\b|BXP_SCRIPTED_SPREAD\b")


def _two(n):
    return isinstance(n, ast.Constant) and n.value in (2, 2.0)


def _factors(n):
    return _factors(n.left) + _factors(n.right) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mult) else [n]


def _mirror(n):
    """v - 2 * d * n (any order of the factors): three factors or more, one of them 2."""
    if not (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub)):
        return False
    f = _factors(n.right)
    return len(f) >= 3 and any(_two(x) for x in f)


def _calls(n, name):
    return any(isinstance(x, ast.Call) and (getattr(x.func, "attr", None) or getattr(x.func, "id", None)) == name
               for x in ast.walk(n))


def findings(path, src):
    """[(line, pattern, text)] in one Python file."""
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return [(e.lineno or 0, "syntax", "cannot be parsed, so it cannot be checked")]
    out = []
    docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr)}
    for n in ast.walk(tree):
        ln = getattr(n, "lineno", 0)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if n.name in NAMES:
                out.append((ln, "NAMES", f"defines {n.name}"))
            elif n.name in SCORERS:
                out.append((ln, "score", f"defines {n.name}"))
        elif isinstance(n, ast.Name) and n.id in NAMES:
            out.append((ln, "NAMES", f"uses {n.id}"))
        elif isinstance(n, ast.Attribute) and n.attr in NAMES:
            out.append((ln, "NAMES", f"uses .{n.attr}"))
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in n.names] + [getattr(n, "module", None) or ""]
            out += [(ln, "MODULES", f"imports {m}") for m in mods if m.split(".")[-1] in MODULES | NAMES]
        elif isinstance(n, (ast.For, ast.While)):
            for x in ast.walk(n):
                if _mirror(x) or (isinstance(x, ast.AugAssign) and isinstance(x.op, ast.Sub) and _mirror(ast.BinOp(x.target, ast.Sub(), x.value))):
                    out.append((x.lineno, "bounce", "a velocity mirrored inside a loop"))
        elif isinstance(n, ast.Compare):
            sides = [n.left, *n.comparators]
            if any(_calls(s, "random") for s in sides) and any(_calls(s, "exp") for s in sides):
                out.append((ln, "anneal", "random() compared with exp(...)"))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            if SWITCHES.search(n.value):
                out.append((ln, "switch", f"{n.value[:60]!r}"))
            elif CORE.search(n.value):   # the compiled core's name, not a longer word ending in it (ms_per_harvest_core)
                out.append((ln, "MODULES", f"{n.value[:60]!r}"))
    return sorted(set(out))


def web_findings(path, src):
    """[(line, pattern, text)] in one web file (TypeScript or JavaScript)."""
    out = []
    test = ".test." in path or "/tests/" in path or os.path.basename(path).startswith(("test-", "fixture-"))
    lines = src.split("\n")
    for i, line in enumerate(lines, 1):
        code = _COMMENT.split(line, 1)[0]  # a comment, not a URL's //
        if code.lstrip().startswith(("*", "/*")):  # a block comment's line
            continue
        m = _WEB_DEF.search(code)
        if m:
            out.append((i, "ts-names", m.group(1)))
        if _WEB_BOUNCE.search(code):
            out.append((i, "ts-bounce", code.strip()[:80]))
        if _WEB_ANNEAL.search(code):
            out.append((i, "ts-anneal", code.strip()[:80]))
        if not test and _WEB_MADE_UP.search(code):
            out.append((i, "ts-made-up", code.strip()[:80]))
    # a move sequencer: an occupancy map of cells filled while moves left are taken off in a loop (engine-rs order.rs)
    if re.search(r"while\s*\(\s*\w+\.length\b", src) and re.search(r"\b(?:occ|occupied|taken)\.(?:set|add)\(", src):
        i = next(k for k, line in enumerate(lines, 1) if re.search(r"while\s*\(\s*\w+\.length\b", line))
        out.append((i, "ts-sequencer", "orders moves on the page (occupancy map + a loop over the moves left)"))
    if re.search(r"taskSecs\[", src):  # the game data's task times turned into units per hour
        for i, line in enumerate(lines, 1):
            if re.search(r"3600\s*\)?\s*/|/\s*\(?\s*\w*[sS]ecs\b.*3600", line.split("//")[0]):
                out.append((i, "ts-income", line.strip()[:80]))
    return out


def files():
    """Every file git tracks or would track, as paths from the root (without git: every file, build folders left out)."""
    try:
        r = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True)
        return [f for f in r.stdout.splitlines() if os.path.isfile(os.path.join(ROOT, f))]
    except (OSError, subprocess.CalledProcessError):
        return [os.path.relpath(os.path.join(d, f), ROOT) for d, ds, fs in os.walk(ROOT) for f in fs
                if not {"node_modules", "target", ".git"} & set(os.path.relpath(d, ROOT).split(os.sep))]


def check():
    out = []
    for f in files():
        base = os.path.basename(f)
        if base.startswith("harvest_core") and base.endswith((".c", ".cc", ".cpp", ".h")):
            out.append(f"{f}: FILES: a compiled harvest core")
        if f.startswith("web/engine/"):
            out.append(f"{f}: web-engine: a file of the deleted TypeScript engine")
        elif f.startswith("web/") and f.endswith(WEB_EXT) and "/node_modules/" not in f:
            with open(os.path.join(ROOT, f), encoding="utf-8", errors="replace") as fh:
                out += [f"{f}:{ln}: {p}: {text}" for ln, p, text in web_findings(f, fh.read())]
        if f.endswith(".py") and f != "tools/no_python_sim.py":
            with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
                out += [f"{f}:{ln}: {p}: {text}" for ln, p, text in findings(f, fh.read())]
    return out


BAD = {  # pattern -> code it must catch
    "NAMES": "def run_py(P, lx, ax, ay):\n    return 0\n",
    "MODULES": "import ctypes\nlib = ctypes.CDLL('build/harvest_core.so')\n",
    "MODULES-lib": "import ctypes\nlib = ctypes.CDLL('./libharvest_core.so')\n",
    "bounce-aug": "def f(ray):\n    for _ in ray:\n        vx -= 2 * d * nx\n",
    "bounce": "def f(ray):\n    while True:\n        d2 = dx * nx + dy * ny\n        dx, dy = dx - 2 * d2 * nx, dy - 2 * d2 * ny\n",
    "anneal": "import math\ndef go(s, cur, T, rnd):\n    if s > cur or rnd.random() < math.exp((s - cur) / T):\n        return s\n",
    "score": "def evaluate(M, active):\n    return 0\n",
    "switch": "cmd = ['layout.py', '--engine python']\n",
}
WEB_BAD = {
    "ts-names": "export function incomePerHour(town: Town) { return 0; }\n",
    "ts-bounce": "for (const h of hits) { vx = vx - 2 * dot * nx; }\n",
    "ts-bounce-aug": "while (t < end) { vy -= 2 * d * ny; }\n",
    "ts-anneal": "if (s > cur || rng.random() < Math.exp((s - cur) / T)) cur = s;\n",
    "ts-income": "const secs = d.taskSecs[lvl];\ndraws.push([b.id, (str * 3600) / secs]);\n",
    "ts-sequencer": "const occ = new Map();\nwhile (pending.length) {\n  occ.set(key(c), mv.id);\n}\n",
    "ts-made-up": "const DEMO = { gold: { median: 412, p10: 380, p90: 446 } };\n",
    "ts-made-up-gathered": "const DEMO_GATHERED = { kGold: 425, kStone: 91 };\n",
}


def selftest():
    ok = True
    for want, src in BAD.items():
        got = {p for _, p, _ in findings("x.py", src)}
        want = want.split("-")[0]
        print(("OK   " if want in got else "FAIL ") + f"no_python_sim: the {want} pattern catches its sample")
        ok &= want in got
    for want, src in WEB_BAD.items():
        got = {p for _, p, _ in web_findings("web/app/src/x.ts", src)}
        want = want.removesuffix("-aug").removesuffix("-gathered")
        print(("OK   " if want in got else "FAIL ") + f"no_python_sim: the {want} pattern catches its sample")
        ok &= want in got
    web_clean = web_findings("web/app/src/x.ts", "const w = a - 2 * n;\nconst t = x.test(median);\n// vx - 2 * d * nx\n"
                             "const COLOUR = { kWheat: 0xcfa53d };\n/** e.g. { kStone: 20 } */\n") + \
        web_findings("web/app/src/x.test.ts", "expect(f()).toEqual({ median: 400 });\n")
    print(("OK   " if not web_clean else "FAIL ") + f"no_python_sim: plain TypeScript and test data pass {web_clean or ''}")
    ok &= not web_clean
    clean = findings("x.py", "def f(a, n):\n    d = a - 2 * n\n    for x in a:\n        d = x - 2 * n\n    return d\n")
    print(("OK   " if not clean else "FAIL ") + f"no_python_sim: plain arithmetic passes {clean or ''}")
    found = check()
    for x in found:
        print("FAIL " + x)
    print(("OK   " if not found else "FAIL ") + "no_python_sim: no Python module or website file simulates a harvest, scores a layout or searches one")
    return ok and not clean and not found


if __name__ == "__main__":
    if sys.argv[1:] == ["selftest"]:
        sys.exit(0 if selftest() else 1)
    bad = check()
    print("\n".join(bad) or "no Python simulator, scorer or search")
    sys.exit(1 if bad else 0)
