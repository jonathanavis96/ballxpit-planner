#!/usr/bin/env bash
# A GIF of the harvest replay, from the replay frames web/app/scripts/readme-media.mjs records (the README now shows a still):
#   node web/app/scripts/readme-media.mjs --out /some/dir
#   scripts/readme-gif.sh /some/dir/replay [docs/assets/replay.gif] [SPEED] [WIDTH]
# Each frame is shown for as long as the page showed it (frames.json), sped up SPEED times (default 2), scaled to WIDTH
# pixels (default 720), one 128-colour palette for the whole clip, the last frame held 3 s. Needs ffmpeg and python3.
set -euo pipefail
dir="${1:?usage: scripts/readme-gif.sh FRAMES_DIR [OUT.gif] [SPEED] [WIDTH]}"
out="${2:-docs/assets/replay.gif}"
speed="${3:-2}"
width="${4:-720}"
list="$(mktemp)"
trap 'rm -f "$list"' EXIT
python3 - "$dir" "$speed" > "$list" <<'PY'
import json, os, sys
d, speed = sys.argv[1], float(sys.argv[2])
ms = json.load(open(os.path.join(d, 'frames.json')))['ms']
for i, t in enumerate(ms):
    dur = ((ms[i + 1] - t) / 1000 / speed) if i + 1 < len(ms) else 3.0
    print(f"file '{os.path.abspath(os.path.join(d, f'{i:04d}.png'))}'\nduration {dur:.3f}")
print(f"file '{os.path.abspath(os.path.join(d, f'{len(ms) - 1:04d}.png'))}'")
PY
ffmpeg -loglevel error -y -f concat -safe 0 -i "$list" \
  -vf "fps=12,scale=${width}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle" \
  "$out"
ls -la "$out"
