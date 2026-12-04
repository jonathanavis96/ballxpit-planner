#!/usr/bin/env python3
"""The demo's harvest forecast, from engine-rs: `bxp forecast` of the demo town (web/app/src/data/demo-town.yankai) at
its own last launch, written to web/app/src/data/demo-forecast.json. The demo's simulated helper
(web/app/src/helper/client.ts mockHelper) shows it, and as "what the game gathered" one of the same runs (run 0), so
no number on the demo's harvest page is made up.

    python3 tools/demo_forecast.py            # write the file (after a change to the engine or the demo town)
    python3 tools/demo_forecast.py --check    # exit 1 if the file is not what bxp gives now

BXP=PATH picks the bxp binary (default engine-rs/target/release/bxp; build it with tools/build_engine.sh)."""
import argparse
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import harvest_sim  # noqa: E402  (BXP: the binary)

TOWN = os.path.join(ROOT, "web/app/src/data/demo-town.yankai")
OUT = os.path.join(ROOT, "web/app/src/data/demo-forecast.json")
KEYS = ("gold", "stone", "wheat", "wood")
GATHERED = {"gold": "kGold", "stone": "kStone", "wheat": "kWheat", "wood": "kWood"}
# the request, apart from the save and its launch: the save's town ticked one harvest wait (600 town s, the game's
# harvest timer) to the launch, none of it offline; 64 seeded runs, the town ticking on through the harvest
REQUEST = {"order": None, "secs": 600.0, "offline": 0.0, "runs": 64, "seed": 1, "aim_deg": 0.0, "raw": True}


def make():
    with tempfile.TemporaryDirectory() as d:
        save = os.path.join(d, "save.json")
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", "decode_save.py"), TOWN, "--out", save],
                       check=True, capture_output=True, timeout=120)
        import odin  # the launch is not in the decoded save: LastHarvestX / LastHarvestAim from the raw one (as layout.py)
        r = odin.load(TOWN)
        x, aim = float(r["LastHarvestX"]), list(r["LastHarvestAim"]["$items"])
        if not x:
            raise SystemExit("the demo town's save has no last launch (LastHarvestX)")
        req = {"save": save, "launch": [x, aim], **REQUEST}
        rq, out = os.path.join(d, "req.json"), os.path.join(d, "out.json")
        json.dump(req, open(rq, "w"))
        subprocess.run([harvest_sim.BXP, "forecast", "--request", rq, "--out", out], check=True, capture_output=True,
                       timeout=300)
        res = json.load(open(out))
    keys, raw = res["keys"], res["raw"]
    return {
        "about": "bxp forecast of the demo town at its last launch (tools/demo_forecast.py); gathered: run 0 of the same",
        "launch": req["launch"], "request": REQUEST, "runs": res["runs"],
        "forecast": {k: {q: round(keys[k]["total"][q], 1) for q in ("median", "p10", "p90")} for k in KEYS},
        "gathered": {GATHERED[k]: round(raw[k][0]) for k in KEYS},
    }


def main():
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="compare the file with bxp's forecast now; exit 1 if it differs")
    a = ap.parse_args()
    got = make()
    if a.check:
        have = json.load(open(OUT)) if os.path.exists(OUT) else None
        ok = have == got
        print(("OK   " if ok else "FAIL ") + f"{os.path.relpath(OUT, ROOT)} is bxp's forecast of the demo town")
        sys.exit(0 if ok else 1)
    with open(OUT, "w") as f:
        json.dump(got, f, indent=1)
        f.write("\n")
    print(f"wrote {os.path.relpath(OUT, ROOT)}: " + ", ".join(
        f"{k} {v['median']:.0f} [{v['p10']:.0f}-{v['p90']:.0f}]" for k, v in got["forecast"].items()))


if __name__ == "__main__":
    main()
