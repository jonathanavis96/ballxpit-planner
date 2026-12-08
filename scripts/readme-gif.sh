#!/usr/bin/env bash
# The README's hero GIF, from frames the site's own harvest replay drew:
#   python3 tools/readme_well_town.py well-town.yankai
#   node web/app/scripts/readme-wedge.mjs well-town.yankai --out /some/dir
#   scripts/readme-gif.sh /some/dir/wedge [docs/assets/replay.gif] [WIDTH] [COLOURS]
# readme-wedge.mjs writes DIR/frames/NNNN.png (a normal launch, then the wedge launch, each held at its end) and the
# frame rate in DIR/clip.json. They are scaled to WIDTH pixels (default 600) with one COLOURS palette for the whole GIF
# (default 48). Keep the result under about 4 MB so GitHub plays it. Needs ffmpeg and python3.
# (The older before/after GIF came from a screen recording: web/app/scripts/readme-media.mjs, see git history.)
set -euo pipefail
dir="${1:?usage: scripts/readme-gif.sh FRAMES_DIR [OUT.gif] [WIDTH] [COLOURS]}"
out="${2:-docs/assets/replay.gif}"
width="${3:-600}"
colours="${4:-48}"
fps="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["fps"])' "$dir/clip.json")"
ffmpeg -loglevel error -y -framerate "$fps" -i "$dir/frames/%04d.png" \
  -vf "scale=${width}:-2:flags=lanczos,split[a][b];[a]palettegen=max_colors=${colours}:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle" \
  "$out"
ls -la "$out"
