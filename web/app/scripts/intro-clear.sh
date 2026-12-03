#!/bin/sh
# The start page's AFTER scene clears the town: in the one harvest the page shows, every wheat field, forest and boulder
# that starts with stock ends empty and every build site is finished (3 Dec: "gathers every resource visible
# on the screen and builds every building visible on the screen so the comparison is even bigger"). BEFORE stays as it is.
#   1. scripts/build-intro.ts --town-out writes the town exactly as the intro loads it (the learning player's layout and
#      its launch).
#   2. `bxp intro-search` (engine-rs/cli/src/intro_cmd.rs) searches from the kept plan (scripts/intro-plan.json), one
#      seed per process: building moves and the exact launch (x, angle, worker order), scored on the shown harvest
#      itself (exact launch, the tiles' mean stock: what build-intro.ts traces). Its bests keep the pocket check and
#      tools/layout.py's resource-tile rule.
#   3. the seeds' results, best first: tools/layout.py --assess (acceptable: every build site reached, no dead tile, 0
#      of 12 harvests trap a worker), then scripts/build-intro.ts --dry (every intro rule, and the AFTER harvest clears
#      the town). The first that passes becomes scripts/intro-plan.json and src/data/intro.json.
# Usage: web/app/scripts/intro-clear.sh [--seconds 600] [--seeds 14] [--seed 1] [--start PLAN.json] [--keep DIR]
# Heavy: --seeds processes for --seconds each (run it on the game PC's WSL, under nice). Then run src/lib/intro.test.ts.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
seconds=600 seeds=14 seed=1 start="$here/intro-plan.json" keep=
while [ $# -gt 0 ]; do
  case "$1" in
    --seconds) seconds=$2; shift 2 ;;
    --seeds) seeds=$2; shift 2 ;;
    --seed) seed=$2; shift 2 ;;
    --start) start=$(cd "$(dirname "$2")" && pwd)/$(basename "$2"); shift 2 ;;
    --keep) keep=$2; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
# --keep DIR: an earlier run's results there must not rank (its plans stay: --start may be one)
if [ -n "$keep" ]; then mkdir -p "$keep"; tmp=$(cd "$keep" && pwd); rm -f "$tmp"/s*.out; else tmp=$(mktemp -d); fi
pids=
# stopped (Ctrl-C, a dropped ssh): the searches stop too, not run on for --seconds on every thread
# shellcheck disable=SC2317,SC2086 # called by the trap; $pids is a list of process ids, split on purpose
cleanup() { [ -z "$pids" ] || kill $pids 2>/dev/null || true; [ -n "$keep" ] || rm -rf "$tmp"; }
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
cd "$root/engine-rs" && cargo build --release -q -p bxp-cli
bxp="$root/engine-rs/target/release/bxp"
cd "$root/web"
# the town as the intro loads it (the --dry run may refuse the current AFTER: the town is written before any check)
npx tsx app/scripts/build-intro.ts --dry --town-out "$tmp/town.json" >/dev/null 2>&1 || true
[ -s "$tmp/town.json" ] || { echo "intro-clear: build-intro.ts wrote no town" >&2; exit 1; }
hph=$(python3 -c "import json,sys;p=json.load(open(sys.argv[1]));print((p.get('search') or {}).get('harvests_per_hour') or 0.5)" "$start")
save=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1])).get('save') or 'data/fixtures/save-3dec-0122.json')" "$start")
echo "intro-clear: $seeds seeds x ${seconds} s from $start (harvests per hour $hph)" >&2
k=0
while [ "$k" -lt "$seeds" ]; do
  s=$((seed + k))
  RAYON_NUM_THREADS=1 "$bxp" intro-search --save "$tmp/town.json" --start "$start" --harvests-per-hour "$hph" \
    --seconds "$seconds" --seed "$s" --out "$tmp/s$s.json" > "$tmp/s$s.out" 2> "$tmp/s$s.log" &
  pids="$pids $!"
  k=$((k + 1))
done
wait
pids=
# best first: the search's own cost (0 or below = everything cleared, lower = the bigger comparison)
# (a seed that found no plan keeping the rules writes no cost: left out)
ranked=$(for f in "$tmp"/s*.out; do python3 -c "import json,sys;d=json.load(open(sys.argv[1]));c=d.get('cost');c is None or print('%s\t%s' % (c, sys.argv[1][:-4] + '.json'))" "$f" 2>/dev/null || true; done | sort -g | cut -f2)
printf '%s\n' "$ranked" | while IFS= read -r p; do
  [ -s "$p" ] || continue
  echo "candidate $p: $(python3 -c "import json,sys;s=json.load(open(sys.argv[1]))['intro_search'];print('cost %.2f, %s' % (s['cost'], {k: s['shown'][k] for k in ('tiles_left','sites_left','bp','stone','gold','bounces')}))" "$p")" >&2
  a="${p%.json}-assessed.json"
  rm -f "$a" # only this run's assessment counts
  if python3 "$root/tools/layout.py" --save "$root/$save" --aim human --goal mixed --harvests-per-hour "$hph" --assess "$p" --out "$a" 2>&1 | grep -E "^(OK|NO) " >&2 \
     && python3 -c "import json,sys;sys.exit(0 if json.load(open(sys.argv[1])).get('acceptable') else 1)" "$a" \
     && npx tsx app/scripts/build-intro.ts --plan "$a" --dry; then
    # (set -e does not reach into this loop: it is part of an && list); a failed build puts the old plan back
    cp "$here/intro-plan.json" "$tmp/intro-plan.old.json" && cp "$a" "$here/intro-plan.json" || exit 1
    npx tsx app/scripts/build-intro.ts --plan "$here/intro-plan.json" || { cp "$tmp/intro-plan.old.json" "$here/intro-plan.json"; echo "intro-clear: build-intro.ts failed on $p; old plan restored" >&2; exit 11; }
    echo "intro-clear: kept $p" >&2
    exit 10
  fi
done && st=0 || st=$?
[ "$st" -eq 10 ] && exit 0
[ "$st" -eq 0 ] || exit 1 # a failed build (reported above)
echo "intro-clear: no candidate passed; scripts/intro-plan.json and src/data/intro.json unchanged ($([ -n "$keep" ] && echo "logs in $tmp" || echo "run again with --keep DIR to keep the logs"))" >&2
exit 1
