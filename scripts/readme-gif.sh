#!/usr/bin/env bash
# The README's hero GIF: the harvest replay, cut from the video web/app/scripts/readme-media.mjs records:
#   node web/app/scripts/readme-media.mjs --out /some/dir
#   scripts/readme-gif.sh /some/dir/replay [docs/assets/replay.gif] [SPEED] [WIDTH] [FPS] [COLOURS]
# The replay's part of the video (clip.json), cropped to the counter and both maps, sped up SPEED times (default 2),
# FPS frames a second (default 10), scaled to WIDTH pixels (default 600), one COLOURS palette for the whole clip
# (default 48), the last frame held 3 s. Keep the result under about 4 MB so GitHub plays it. Needs ffmpeg and python3.
set -euo pipefail
dir="${1:?usage: scripts/readme-gif.sh REPLAY_DIR [OUT.gif] [SPEED] [WIDTH] [FPS] [COLOURS]}"
out="${2:-docs/assets/replay.gif}"
speed="${3:-2}"
width="${4:-600}"
fps="${5:-10}"
colours="${6:-48}"
read -r start end cw ch cx cy < <(python3 - "$dir/clip.json" <<'PY'
import json, sys
c = json.load(open(sys.argv[1]))
k = c['crop']
print(c['start'], c['end'], k['w'] // 2 * 2, k['h'] // 2 * 2, k['x'], k['y'])
PY
)
ffmpeg -loglevel error -y -ss "$start" -to "$end" -i "$dir/replay.webm" \
  -vf "crop=${cw}:${ch}:${cx}:${cy},setpts=PTS/${speed},fps=${fps},scale=${width}:-1:flags=lanczos,tpad=stop_mode=clone:stop_duration=3,split[a][b];[a]palettegen=max_colors=${colours}:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" \
  "$out"
ls -la "$out"
