#!/bin/sh
# Copy the helper .exe from a GitHub release into public/download/, so the site serves it itself and the
# "Download the helper" button fetches the file directly (src/lib/links.ts HELPER_EXE_URL). Run it before
# `npm run build` and the deploy. Needs the GitHub CLI (`gh`) signed in with read access to the repository.
# The release's signed self-update manifest (helper.json, packaging/sign_manifest.py) goes beside it as
# public/download/helper.json, which installed helpers check (helper/update.py); its SHA-256 and size must be the
# .exe's. A release from before the self-update has none: then no manifest is published and helpers stay as they are.
#
#   npm run fetch-helper            the latest release
#   npm run fetch-helper -- v0.2.0  a given tag
#   HELPER_REPO=owner/repo npm run fetch-helper
set -eu
REPO="${HELPER_REPO:-jonathanavis96/ballxpit-planner}"
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
gh release download ${1:+"$1"} -R "$REPO" -p ballxpit-helper.exe -p ballxpit-helper.exe.sha256 -p helper.json -D "$tmp"
want="$(tr -cd '0-9a-fA-F' < "$tmp/ballxpit-helper.exe.sha256" | tr 'A-F' 'a-f')"
got="$(sha256sum "$tmp/ballxpit-helper.exe" | cut -d' ' -f1)"
if [ "$want" != "$got" ]; then
  echo "fetch-helper: SHA-256 mismatch (release says $want, file is $got)" >&2
  exit 1
fi
mkdir -p public/download
rm -f public/download/helper.json
if [ -f "$tmp/helper.json" ]; then
  # the manifest must describe this very file (its signature is checked by the helpers, not here)
  # shellcheck disable=SC2016  # the ${...} are JavaScript, not shell
  node -e '
    const m = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"));
    const [sha, size] = [process.argv[2], Number(process.argv[3])];
    if (m.sha256 !== sha || m.size !== size || !/^https:\/\//.test(m.url) || typeof m.signature !== "string") {
      console.error(`fetch-helper: helper.json does not match the .exe (manifest ${m.sha256} ${m.size}, file ${sha} ${size})`);
      process.exit(1);
    }
    console.log(`fetch-helper: public/download/helper.json (update manifest, v${m.version})`);
  ' "$tmp/helper.json" "$got" "$(wc -c < "$tmp/ballxpit-helper.exe")"
  cp "$tmp/helper.json" public/download/helper.json
else
  echo "fetch-helper: this release has no helper.json (from before the self-update): no update manifest published" >&2
fi
cp "$tmp/ballxpit-helper.exe" public/download/ballxpit-helper.exe
printf '%s  ballxpit-helper.exe\n' "$got" > public/download/ballxpit-helper.exe.sha256
echo "fetch-helper: public/download/ballxpit-helper.exe ($(wc -c < public/download/ballxpit-helper.exe) bytes, sha256 $got)"
