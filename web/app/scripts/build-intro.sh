#!/bin/sh
# Refreshes the start page's intro (src/data/intro.json) when the rules or the simulator change:
#   1. tools/layout.py searches the intro town with every rule (resource-tile rule, build first, no pocket). With
#      --known it screens each search's last bests and picks the best ACCEPTABLE one (every build site reached, every
#      resource tile kept, 0 of 12 simulated harvests trap a worker); the save's own layout is always a candidate. The
#      glob given to --known matches nothing on purpose: no earlier plans, only the save.
#   2. scripts/build-intro.ts --dry checks the plan with the TypeScript simulator: no worker trapped (pocket check), the
#      shown harvest better than the town as saved, and the workers crossing at least as many tiles as before (a plan
#      can pass every rule and still keep them in one corner). If it fails, the next batch of seeds is searched.
#   3. the plan is kept, slimmed, in scripts/intro-plan.json and build-intro.ts writes the scene data.
# Goal: mixed (the derived values). The build goal (build points x4) passes every search rule on this town too, but
# its picks (2 Dec, two 8 x 120 s searches, seeds 1-16) crowd the workers beside the Mausoleum scaffold in a corner:
# one holds a worker 4.3 s in one spot in the shown harvest, the other crosses 22 tiles against 51 for the town as
# saved. The build-first rule (every build site reached) holds with either goal.
# Usage: web/app/scripts/build-intro.sh [--seconds 120] [--restarts 8] [--seed 1] [--tries 4] [--goal mixed] [SAVE.json]
# About 2 x seconds per try on 4 cores. Then run the app tests (cd web && npm test -w app): src/lib/intro.test.ts.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
seconds=120 restarts=8 seed=1 tries=4 goal=mixed save="$root/data/fixtures/save-2dec-morning.json"
while [ $# -gt 0 ]; do
  case "$1" in
    --seconds) seconds=$2; shift 2 ;;
    --restarts) restarts=$2; shift 2 ;;
    --seed) seed=$2; shift 2 ;;
    --tries) tries=$2; shift 2 ;;
    --goal) goal=$2; shift 2 ;;
    *.json) save=$(cd "$(dirname "$1")" && pwd)/$(basename "$1"); shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
jobs=$(nproc 2>/dev/null || echo 2)
cd "$root/web"
try=0
while [ "$try" -lt "$tries" ]; do
  s=$((seed + try * restarts))
  try=$((try + 1))
  echo "search $try of $tries: seeds $s..$((s + restarts - 1)), ${seconds} s each" >&2
  python3 "$root/tools/layout.py" --save "$save" --known "$tmp/no-earlier-plans-*.json" --aim human --goal "$goal" \
    --seconds "$seconds" --restarts "$restarts" --jobs "$jobs" --seed "$s" \
    --out "$tmp/plan.json" --out-dir "$tmp" --name intro > "$tmp/search.log" 2>&1 || { tail -20 "$tmp/search.log" >&2; exit 1; }
  grep -E "^(final pick|  (OK|NO) |  NO ACCEPTABLE|pocket check, proposed)" "$tmp/search.log" | head -6 >&2 || true
  python3 - "$tmp/plan.json" "$tmp/intro-plan.json" "$seconds" "$restarts" "$s" <<'EOF' || continue
import json, sys
src, dst, seconds, restarts, seed = sys.argv[1:]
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
json.dump(out, open(dst, "w"), indent=1)
print(f"accepted: check score {p['check_score']:.1f}; {p['pocket_text']}", file=sys.stderr)
EOF
  if npx tsx app/scripts/build-intro.ts --plan "$tmp/intro-plan.json" --dry "$save"; then
    cp "$tmp/intro-plan.json" "$here/intro-plan.json"
    npx tsx app/scripts/build-intro.ts --plan "$here/intro-plan.json" "$save"
    exit 0
  fi
done
echo "build-intro: no plan passed in $tries searches; src/data/intro.json and scripts/intro-plan.json unchanged" >&2
exit 1
