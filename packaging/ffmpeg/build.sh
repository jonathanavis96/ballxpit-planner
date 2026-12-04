#!/usr/bin/env bash
# A small ffmpeg.exe for the helper's recorder (helper/agent/BxpAgent.cs RecStart, helper/recording.py trim): the game
# monitor through gdigrab, encoded to H.264 by Windows' own Media Foundation encoder (h264_mf: on every Windows 10/11,
# hardware when the GPU offers it), into .mp4; and the stream-copy trim (mov demuxer, mp4 muxer). Nothing else is in it,
# so it is about 3 MB instead of the ~100 MB of a full build. LGPL (no --enable-gpl, no libx264): the source is the
# FFmpeg release below, built with exactly these options.
#
#   packaging/ffmpeg/build.sh OUT_DIR        # needs x86_64-w64-mingw32-gcc, a host gcc, make, nasm, curl (Debian/Ubuntu: gcc mingw-w64)
#   docker run --rm -v "$PWD":/src -w /src debian:bookworm bash -c \
#     'apt-get update -qq && apt-get install -y -qq gcc mingw-w64 make nasm curl xz-utils >/dev/null && packaging/ffmpeg/build.sh /src/build/ffmpeg'
set -euo pipefail
VER=7.1.1
SHA256=733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1
OUT=$(mkdir -p "${1:?OUT_DIR}" && cd "$1" && pwd)
WORK=${FFMPEG_WORK:-$(mktemp -d)}
cd "$WORK"
[ -f "ffmpeg-$VER.tar.xz" ] || curl -fsSL -o "ffmpeg-$VER.tar.xz" "https://ffmpeg.org/releases/ffmpeg-$VER.tar.xz"
echo "$SHA256  ffmpeg-$VER.tar.xz" | sha256sum -c -
rm -rf "ffmpeg-$VER" && tar xf "ffmpeg-$VER.tar.xz" && cd "ffmpeg-$VER"
./configure --prefix="$WORK/inst" --target-os=mingw32 --arch=x86_64 --cross-prefix=x86_64-w64-mingw32- \
  --pkg-config=false --enable-static --disable-shared --disable-autodetect --disable-everything --disable-network \
  --disable-doc --disable-ffplay --disable-ffprobe --disable-debug --enable-small --enable-w32threads \
  --enable-mediafoundation --enable-encoder=h264_mf --enable-decoder=bmp,wrapped_avframe --enable-indev=gdigrab,lavfi \
  --enable-filter=scale,format,null,testsrc,crop --enable-demuxer=mov --enable-muxer=mp4,null \
  --enable-protocol=file,pipe --extra-ldflags=-static --extra-cflags=-O2
make -j"$(nproc)" ffmpeg.exe >/dev/null
x86_64-w64-mingw32-strip ffmpeg.exe
cp ffmpeg.exe "$OUT/ffmpeg.exe"
ls -l "$OUT/ffmpeg.exe"
