#!/bin/sh
# Copy the helper .exe from a GitHub release into public/download/, so the site serves it itself and the
# "Download the helper" button fetches the file directly (src/lib/links.ts HELPER_EXE_URL). Run it before
# `npm run build` and the deploy. Needs the GitHub CLI (`gh`) signed in with read access to the repository.
#
#   npm run fetch-helper            the latest release
#   npm run fetch-helper -- v0.2.0  a given tag
#   HELPER_REPO=owner/repo npm run fetch-helper
set -eu
REPO="${HELPER_REPO:-jonathanavis96/ballxpit-planner}"
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
gh release download ${1:+"$1"} -R "$REPO" -p ballxpit-helper.exe -p ballxpit-helper.exe.sha256 -D "$tmp"
want="$(tr -cd '0-9a-fA-F' < "$tmp/ballxpit-helper.exe.sha256" | tr 'A-F' 'a-f')"
got="$(sha256sum "$tmp/ballxpit-helper.exe" | cut -d' ' -f1)"
if [ "$want" != "$got" ]; then
  echo "fetch-helper: SHA-256 mismatch (release says $want, file is $got)" >&2
  exit 1
fi
mkdir -p public/download
cp "$tmp/ballxpit-helper.exe" public/download/ballxpit-helper.exe
printf '%s  ballxpit-helper.exe\n' "$got" > public/download/ballxpit-helper.exe.sha256
echo "fetch-helper: public/download/ballxpit-helper.exe ($(wc -c < public/download/ballxpit-helper.exe) bytes, sha256 $got)"
