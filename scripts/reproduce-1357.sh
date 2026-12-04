#!/usr/bin/env bash
# Rerun the README's headline forecast: the live harvest of 4 Dec 2026, 13:57.
# Builds the engine's command line if it is not built yet, then runs exactly:
#   engine-rs/target/release/bxp forecast --request data/fixtures/harvests/n-20261204-1357/forecast-request.json \
#     | jq '.keys | map_values(.total | {p10, median, p90})'
# Needs Rust (cargo) and jq. Wheat, wood and stone should read 153, 130 and 315 in every run.
set -euo pipefail
cd "$(dirname "$0")/.."

bxp=engine-rs/target/release/bxp
request=data/fixtures/harvests/n-20261204-1357/forecast-request.json

if [ ! -x "$bxp" ]; then
  (cd engine-rs && cargo build --release -p bxp-cli)
fi

"$bxp" forecast --request "$request" | jq '.keys | map_values(.total | {p10, median, p90})'
