#!/usr/bin/env python3
"""Rewrite a PNG in place with 256 colours (median cut, dithered), for a share picture over the chat apps' size limit.

    python3 web/app/scripts/png-quantize.py FILE.png

Needs Pillow. Used by scripts/og-image.ts only when a picture is over 300 KB.
"""
import sys

from PIL import Image

for path in sys.argv[1:]:
    im = Image.open(path).convert("RGB")
    im.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG).save(path, optimize=True)
