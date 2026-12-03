#!/bin/sh
# Refreshes the start page's intro (src/data/intro.json) when the rules or the simulator change. BEFORE is a learning
# player's town, AFTER is the real search's layout started from it:
#   0. scripts/novice-town.ts lays the town's buildings out the way a player still learning the game might (tidy blocks
#      by kind, boulders in a strip, the farm area as one block, houses wherever they fit; seeded, legal, 0 of 12
#      harvests trap a worker) and writes it as a save. --no-novice starts from the save's own layout instead.
#   1. tools/layout.py searches that town with every rule (resource-tile rule, build first, no pocket). With
#      --known it screens each search's last bests and picks the best ACCEPTABLE one (every build site reached, every
#      resource tile kept, 0 of 12 simulated harvests trap a worker); the start layout is always a candidate. The
#      glob given to --known matches nothing on purpose: no earlier plans, only the start.
#   2. scripts/build-intro.ts --dry checks the plan with the TypeScript simulator: no worker trapped (pocket check) on
#      either side, the shown harvest better than BEFORE (building hits, stone and gold each up by the intro's margin,
#      src/lib/intro.ts MARGIN), and the workers crossing at least as many tiles as before (a plan can pass every rule
#      and still keep them in one corner). If it fails, the next batch of seeds is searched.
#   3. the plan is kept, slimmed, in scripts/intro-plan.json (with the novice seed and attempt: build-intro.ts rebuilds
#      the BEFORE town from them) and build-intro.ts writes the scene data.
# Goal: mixed (the derived values) by default; --goal build is the alternative (build points x4).
# Usage: web/app/scripts/build-intro.sh [--seconds 120] [--restarts 8] [--seed 1] [--tries 4] [--goal mixed]
#                                       [--novice 50 | --no-novice] [--search-from novice|save] [SAVE.json]
# --search-from save: the search starts from the save's own layout while BEFORE stays the novice town. On the 3 Dec town
# no search started from the novice town found an acceptable plan (3 Dec: 56 seeds, mixed 120 s and build 300 s: every
# best still traps a worker in 1-6 of 12 harvests or leaves resource tiles dead); from the save's layout the Iron
# Fortress cluster starts do (seeds 201-204, 120 s).
# About 2 x seconds per try on 4 cores. Then run the app tests (cd web && npm test -w app): src/lib/intro.test.ts.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
seconds=120 restarts=8 seed=1 tries=4 goal=mixed novice=50 from=novice save="$root/data/fixtures/save-3dec-0122.json"
while [ $# -gt 0 ]; do
  case "$1" in
    --seconds) seconds=$2; shift 2 ;;
    --restarts) restarts=$2; shift 2 ;;
    --seed) seed=$2; shift 2 ;;
    --tries) tries=$2; shift 2 ;;
    --goal) goal=$2; shift 2 ;;
    --novice) novice=$2; shift 2 ;;
    --no-novice) novice=; shift ;;
    --search-from) from=$2; shift 2 ;;
    *.json) save=$(cd "$(dirname "$1")" && pwd)/$(basename "$1"); shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
jobs=$(nproc 2>/dev/null || echo 2)
cd "$root/web"
start="$save"
if [ -n "$novice" ]; then
  npx tsx app/scripts/novice-town.ts --seed "$novice" --out "$tmp/novice.json" "$save"
  [ "$from" = save ] || start="$tmp/novice.json"
fi
try=0
while [ "$try" -lt "$tries" ]; do
  s=$((seed + try * restarts))
  try=$((try + 1))
  echo "search $try of $tries: seeds $s..$((s + restarts - 1)), ${seconds} s each" >&2
  python3 "$root/tools/layout.py" --save "$start" --known "$tmp/no-earlier-plans-*.json" --aim human --goal "$goal" \
    --seconds "$seconds" --restarts "$restarts" --jobs "$jobs" --seed "$s" \
    --out "$tmp/plan.json" --out-dir "$tmp" --name intro > "$tmp/search.log" 2>&1 || { tail -20 "$tmp/search.log" >&2; exit 1; }
  grep -E "^(final pick|  (OK|NO) |  NO ACCEPTABLE|pocket check, proposed)" "$tmp/search.log" | head -6 >&2 || true
  python3 - "$tmp/plan.json" "$tmp/intro-plan.json" "$seconds" "$restarts" "$s" "$save" "$root" "$novice" "$tmp/novice.json" "$start" <<'EOF' || continue
import json, os, sys
src, dst, seconds, restarts, seed, save, root, novice, novice_file, start = sys.argv[1:]
p = json.load(open(src))
if not p.get("acceptable"):
    sys.exit("build-intro: the search found no acceptable plan")
keep = ("save", "aim_mode", "goal", "check_score", "acceptable", "pocket_text", "sites_unreached", "dead_tiles",
        "launch_exact", "staff", "final")
out = {k: p[k] for k in keep if k in p}
out["final"] = [{k: f[k] for k in ("id", "type", "pos", "planned")} for f in p["final"]]
out["search"] = {"tool": "tools/layout.py", "goal": p.get("goal"), "aim": p.get("aim_mode"), "seconds": float(seconds),
                 "seeds": [int(seed), int(seed) + int(restarts) - 1], "harvests_per_hour": p.get("harvests_per_hour"),
                 "pick": p.get("pick")}
out["save"] = os.path.relpath(save, root)
if novice:
    # the BEFORE town: build-intro.ts rebuilds it from these (scripts/novice-town.ts)
    nv = json.load(open(novice_file))
    out["novice"] = {"generator": "web/app/scripts/novice-town.ts", "seed": int(novice), "attempt": nv["novice"]["attempt"]}
    out["search"]["start"] = "novice town" if os.path.samefile(start, novice_file) else "the save's own layout"
json.dump(out, open(dst, "w"), indent=1)
print(f"accepted: check score {p['check_score']:.1f}; {p['pocket_text']}", file=sys.stderr)
EOF
  rc=0
  npx tsx app/scripts/build-intro.ts --plan "$tmp/intro-plan.json" --dry "$save" || rc=$?
  if [ "$rc" -eq 0 ]; then
    cp "$tmp/intro-plan.json" "$here/intro-plan.json"
    npx tsx app/scripts/build-intro.ts --plan "$here/intro-plan.json" "$save"
    exit 0
  fi
  # 4: the AFTER does not clear the town, which layout.py's search does not aim for: searching again will not help
  if [ "$rc" -eq 4 ]; then
    echo "build-intro: layout.py's plan does not clear the town; run scripts/intro-clear.sh (it searches for one that does)" >&2
    exit 1
  fi
done
echo "build-intro: no plan passed in $tries searches; src/data/intro.json and scripts/intro-plan.json unchanged" >&2
exit 1
