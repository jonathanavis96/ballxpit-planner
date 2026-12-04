"""The game's own character art, read from the player's install on this PC and served only to the paired page.

GET /api/art/characters             which characters have art: {"available", "reason", "characters": {type: {...}}}
GET /api/art/character/<type>.png   one character's sprite as a PNG

Nothing is bundled with the helper or the site and nothing is uploaded: the helper reads the game's Unity data files
(`<Steam library>\\steamapps\\common\\BALLxPIT\\Balls_Data\\*.assets` and the `.resS` files next to them) when the
page asks, keeps the PNGs in memory only, and answers behind the same token and origin checks as every other request.
The files are opened read-only; nothing in the install is changed.

Only the standard library is used (the .exe bundles no extra packages), so this reads the parts of Unity's
serialized-file format it needs by itself: the object table, Sprite (class 213) up to its texture rectangle,
SpriteAtlas (class 687078895: most portraits are packed in one, and then the sprite's own texture is empty) and
Texture2D (class 28) with uncompressed and DXT1/DXT5 pixel formats. When anything does not look as expected the
character is left out and the page draws its own portrait instead.
"""
import glob
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import zlib

from .config import ROOT
from .host import HostError

APP_DIR = "BALLxPIT"
DATA_DIR = "Balls_Data"
CLS_TEXTURE2D = 28
CLS_SPRITE = 213
CLS_SPRITE_ATLAS = 687078895
MAX_SIDE = 4096


class ArtError(Exception):
    pass


class NotFound(ArtError):
    """The install was not found (yet): worth looking again later."""


# ---------------------------------------------------------------- reading


class Reader:
    def __init__(self, data, pos=0, little=True):
        self.d, self.p, self.e = data, pos, "<" if little else ">"

    def take(self, n):
        if n < 0 or self.p + n > len(self.d):
            raise ArtError("read past the end")
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def unpack(self, fmt):
        f = self.e + fmt
        return struct.unpack(f, self.take(struct.calcsize(f)))

    def u8(self): return self.unpack("B")[0]
    def i16(self): return self.unpack("h")[0]
    def i32(self): return self.unpack("i")[0]
    def u32(self): return self.unpack("I")[0]
    def i64(self): return self.unpack("q")[0]
    def u64(self): return self.unpack("Q")[0]
    def f32(self): return self.unpack("f")[0]

    def align(self, n=4):
        self.p = (self.p + n - 1) // n * n

    def cstr(self):
        end = self.d.index(b"\0", self.p)
        s = self.d[self.p:end].decode("utf-8", "replace")
        self.p = end + 1
        return s

    def string(self, limit=4096):
        n = self.i32()
        if not 0 <= n <= limit:
            raise ArtError("bad string length")
        s = self.take(n).decode("utf-8", "replace")
        self.align()
        return s

    def count(self, limit=1 << 20):
        n = self.i32()
        if not 0 <= n <= limit:
            raise ArtError("bad array length")
        return n

    def pptr(self):
        return self.i32(), self.i64()


class SerializedFile:
    """The object table of one Unity serialized file (format 9 to 22+): pathID -> (class id, offset, size)."""

    def __init__(self, path, src=None):
        """src: where the bytes come from (helper/gamefiles.py: this PC, or the game PC through the job agent);
        None reads `path` on this PC."""
        self.path = path
        self.src = src
        self.name = re.split(r"[\\/]", path)[-1]
        head = self._bytes(0, 48)
        if len(head) < 20:
            raise ArtError("too short")
        meta_size, file_size, version, data_offset = struct.unpack(">IIII", head[:16])
        if not 9 <= version <= 50:
            raise ArtError(f"not a serialized file (format {version})")
        little = head[16] == 0
        pos = 20
        if version >= 22:
            meta_size, file_size, data_offset = struct.unpack(">IqQ", head[20:40])
            pos = 48
        if meta_size <= 0 or meta_size > 256 * 1024 * 1024:
            raise ArtError("bad metadata size")
        meta = self._bytes(pos, meta_size)
        self.version, self.data_offset = version, data_offset
        r = Reader(meta, 0, little)
        self.unity = r.cstr() if version >= 7 else ""
        if version >= 8:
            r.i32()  # target platform
        tree = bool(r.u8()) if version >= 13 else True
        classes = []
        for _ in range(r.count()):
            cid = r.i32()
            if version >= 16:
                r.u8()  # stripped
            if version >= 17:
                r.i16()  # script type index
            if version >= 13:
                if (version < 16 and cid < 0) or (version >= 16 and cid == 114):
                    r.take(16)  # script id
                r.take(16)  # old type hash
            if tree:
                nodes, strings = r.count(), r.count(64 << 20)
                r.take(nodes * (32 if version >= 19 else 24) + strings)
                if version >= 21:
                    r.take(4 * r.count())
            classes.append(cid)
        big_ids = r.i32() if 7 <= version < 14 else 0
        self.objects = {}
        for _ in range(r.count(10_000_000)):
            if big_ids:
                pid = r.i64()
            elif version < 14:
                pid = r.i32()
            else:
                r.align()
                pid = r.i64()
            start = r.i64() if version >= 22 else r.u32()
            size = r.u32()
            tid = r.i32()
            if version < 17:
                cid = r.unpack("H")[0]
                r.take(2)
            else:
                cid = classes[tid] if 0 <= tid < len(classes) else -1
            if version == 15 or version == 16:
                r.u8()
            self.objects[pid] = (cid, data_offset + start, size)
        self.little = little
        self.externals = []
        try:
            if version >= 11:
                for _ in range(r.count()):
                    r.i32()
                    if version >= 14:
                        r.align()
                        r.i64()
                    else:
                        r.i32()
            for _ in range(r.count(100_000)):
                if version >= 6:
                    r.cstr()
                if version >= 5:
                    r.take(20)  # guid, type
                self.externals.append(r.cstr())
        except (ArtError, ValueError, struct.error):
            pass  # only needed for a texture kept in another file

    def read(self, pid, limit=64 << 20):
        cid, off, size = self.objects[pid]
        if size > limit:
            raise ArtError("object too large")
        return Reader(self._bytes(off, size), 0, self.little)

    def _bytes(self, off, n):
        if self.src is not None:
            return self.src.read(self.name, off, n)
        with open(self.path, "rb") as f:
            f.seek(off)
            return f.read(n)

    def of_class(self, cid):
        return [pid for pid, (c, _o, _s) in self.objects.items() if c == cid]


def read_sprite(r):
    """Sprite: its name, its texture (PPtr) and the rectangle inside that texture (atlas or not)."""
    name = r.string()
    rect = r.unpack("4f")
    r.unpack("2f")        # m_Offset
    r.unpack("4f")        # m_Border
    r.f32()               # m_PixelsToUnits
    r.unpack("2f")        # m_Pivot
    r.u32()               # m_Extrude
    r.u8()                # m_IsPolygon
    r.align()
    key = (r.take(16), r.i64())  # m_RenderDataKey: GUID and a second key (the sprite's entry in its atlas)
    for _ in range(r.count(1024)):
        r.string()        # m_AtlasTags
    atlas = r.pptr()      # m_SpriteAtlas
    texture = r.pptr()    # m_RD.texture
    r.pptr()              # m_RD.alphaTexture
    for _ in range(r.count(64)):
        r.pptr()          # m_RD.secondaryTextures: texture, name
        r.string()
    r.take(48 * r.count(4096))   # m_SubMeshes
    r.take(r.count(64 << 20))    # m_IndexBuffer
    r.align()
    r.u32()                      # m_VertexData.m_VertexCount
    r.take(4 * r.count(64))      # m_Channels
    r.take(r.count(64 << 20))    # m_DataSize
    r.align()
    r.take(64 * r.count(4096))   # m_Bindpose
    tex_rect = r.unpack("4f")    # textureRect
    r.unpack("2f")               # textureRectOffset
    r.unpack("2f")               # atlasRectOffset
    settings = r.u32()
    return {"name": name, "rect": rect, "texture": texture, "tex_rect": tex_rect,
            "rotation": (settings >> 2) & 0xF if settings & 1 else 0, "key": key, "atlas": atlas}


def read_atlas_entry(r, key):
    """SpriteAtlas: the render data (texture, rectangle, packing rotation) of the sprite with this render-data key,
    or None. Unity 2017.1+ layout, as Unity 6000.0 writes it."""
    r.string()                                   # m_Name
    r.take(12 * r.count(1 << 20))                # m_PackedSprites
    for _ in range(r.count(1 << 20)):
        r.string()                               # m_PackedSpriteNamesToIndex
    for _ in range(r.count(1 << 20)):
        k = (r.take(16), r.i64())
        texture = r.pptr()
        r.pptr()                                 # alphaTexture
        rect = r.unpack("4f")                    # textureRect
        r.unpack("2f")                           # textureRectOffset
        r.unpack("2f")                           # atlasRectOffset
        r.unpack("4f")                           # uvTransform
        r.f32()                                  # downscaleMultiplier
        settings = r.u32()
        for _ in range(r.count(64)):
            r.pptr()                             # secondaryTextures: texture, name
            r.string()
        if k == key:
            return {"texture": texture, "tex_rect": rect,
                    "rotation": (settings >> 2) & 0xF if settings & 1 else 0}
    return None


# Texture2D: the fields between m_Name and the pixels changed with Unity versions. Each variant below is tried in turn;
# the first whose numbers make sense wins. The game (6000.0.62f1) writes the first: no m_ForcedFallbackFormat or
# m_DownscaleFallback any more (checked against the type tree UnityPy has for that version, 3 Dec). Before that
# variant existed every texture read failed and every character answered 404 (helper v0.2.0).
TEX_VARIANTS = (
    {"limit_group": True, "alpha_opt": True, "fallback": False},   # 6000.0 (as the game writes it)
    {"limit_group": True, "alpha_opt": True},   # 2022.2 to 2023
    {"limit_group": False, "alpha_opt": True},  # 2020.2 to 2022.1
)


def read_texture(r, variant):
    name = r.string()
    if variant.get("fallback", True):
        r.i32()                # m_ForcedFallbackFormat
        r.u8()                 # m_DownscaleFallback
    if variant["alpha_opt"]:
        r.u8()                 # m_IsAlphaChannelOptional
    r.align()
    w, h = r.i32(), r.i32()
    r.i32()                    # m_CompleteImageSize
    r.i32()                    # m_MipsStripped
    fmt = r.i32()
    mips = r.i32()
    r.take(3)                  # m_IsReadable, m_IsPreProcessed, m_IgnoreMipmapLimit
    r.align()
    if variant["limit_group"]:
        r.string()             # m_MipmapLimitGroupName
    r.u8()                     # m_StreamingMipmaps
    r.align()
    r.i32()                    # m_StreamingMipmapsPriority
    r.i32()                    # m_ImageCount
    dim = r.i32()              # m_TextureDimension
    r.unpack("iifiii")         # m_TextureSettings
    r.i32()                    # m_LightmapFormat
    r.i32()                    # m_ColorSpace
    r.take(r.count(64 << 20))  # m_PlatformBlob
    r.align()
    data = r.take(r.count(256 << 20))
    r.align()
    off, size = r.u64(), r.u32()
    path = r.string()
    if not (0 < w <= MAX_SIDE * 4 and 0 < h <= MAX_SIDE * 4 and 0 < mips <= 16 and dim == 2):
        raise ArtError("texture fields do not add up")
    if not data and not (size and path):
        raise ArtError("texture has no pixels")
    return {"name": name, "w": w, "h": h, "fmt": fmt, "data": data, "stream": (off, size, path)}


# ---------------------------------------------------------------- pixels

BYTES_PER_PIXEL = {1: 1, 2: 2, 3: 3, 4: 4, 5: 4, 7: 2, 13: 2, 14: 4, 63: 1}


def _rgb565(v):
    return ((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31


def _dxt_colours(c0, c1, four):
    a, b = _rgb565(c0), _rgb565(c1)
    if four or c0 > c1:
        return [a + (255,), b + (255,), tuple((2 * x + y) // 3 for x, y in zip(a, b)) + (255,),
                tuple((x + 2 * y) // 3 for x, y in zip(a, b)) + (255,)]
    return [a + (255,), b + (255,), tuple((x + y) // 2 for x, y in zip(a, b)) + (255,), (0, 0, 0, 0)]


def _dxt(data, w, h, dxt5, bx0, by0, bx1, by1):
    """Decode the 4 x 4 blocks bx0..bx1-1, by0..by1-1 into RGBA rows (bottom first) of (bx1-bx0)*4 pixels."""
    bw, step = (w + 3) // 4, 16 if dxt5 else 8
    if len(data) < bw * ((h + 3) // 4) * step:
        raise ArtError("texture data too short")
    ow, oh = (bx1 - bx0) * 4, (by1 - by0) * 4
    out = bytearray(ow * oh * 4)
    for by in range(by0, by1):
        for bx in range(bx0, bx1):
            p = (by * bw + bx) * step
            alpha = None
            if dxt5:
                a0, a1 = data[p], data[p + 1]
                bits = int.from_bytes(data[p + 2:p + 8], "little")
                al = [a0, a1] + ([((6 - i) * a0 + (i + 1) * a1) // 7 for i in range(6)] if a0 > a1 else
                                 [((4 - i) * a0 + (i + 1) * a1) // 5 for i in range(4)] + [0, 255])
                alpha = [al[(bits >> (3 * i)) & 7] for i in range(16)]
                p += 8
            c0, c1, idx = struct.unpack_from("<HHI", data, p)
            cols = _dxt_colours(c0, c1, dxt5)
            for i in range(16):
                x, y = (bx - bx0) * 4 + (i & 3), (by - by0) * 4 + (i >> 2)
                c = cols[(idx >> (2 * i)) & 3]
                o = (y * ow + x) * 4
                out[o:o + 4] = bytes((c[0], c[1], c[2], alpha[i] if alpha else c[3]))
    return bytes(out)


def _pixel(fmt, q):
    if fmt == 4:
        return bytes(q)
    if fmt == 5:
        return bytes((q[1], q[2], q[3], q[0]))
    if fmt == 14:
        return bytes((q[2], q[1], q[0], q[3]))
    if fmt == 3:
        return bytes((q[0], q[1], q[2], 255))
    if fmt == 1:
        return bytes((255, 255, 255, q[0]))
    if fmt == 63:
        return bytes((q[0], q[0], q[0], 255))
    if fmt == 7:
        return bytes(_rgb565(q[0] | q[1] << 8) + (255,))
    v = q[0] | q[1] << 8  # 13 RGBA4444, 2 ARGB4444
    n4 = [((v >> s) & 15) * 17 for s in (12, 8, 4, 0)]
    return bytes(n4 if fmt == 13 else (n4[1], n4[2], n4[3], n4[0]))


def region(fmt, data, w, h, rect):
    """The pixels of `rect` (x, y, width, height from the bottom left) as RGBA rows, bottom row first.
    Only the rectangle is decoded: a sprite is usually a small part of a big atlas."""
    x0, y0 = int(round(rect[0])), int(round(rect[1]))
    cw, ch = int(round(rect[2])), int(round(rect[3]))
    if cw <= 0 or ch <= 0 or x0 < 0 or y0 < 0 or x0 + cw > w or y0 + ch > h or cw > MAX_SIDE or ch > MAX_SIDE:
        raise ArtError("sprite rectangle outside its texture")
    if fmt in (10, 12):
        bx0, by0, bx1, by1 = x0 // 4, y0 // 4, (x0 + cw + 3) // 4, (y0 + ch + 3) // 4
        blk = _dxt(data, w, h, fmt == 12, bx0, by0, bx1, by1)
        bw = (bx1 - bx0) * 4
        dx, dy = x0 - bx0 * 4, y0 - by0 * 4
        return b"".join(blk[((dy + y) * bw + dx) * 4:((dy + y) * bw + dx + cw) * 4] for y in range(ch))
    bpp = BYTES_PER_PIXEL.get(fmt)
    if not bpp:
        raise ArtError(f"texture format {fmt} is not supported")
    if len(data) < w * h * bpp:
        raise ArtError("texture data too short")
    rows = []
    for y in range(y0, y0 + ch):
        line = data[(y * w + x0) * bpp:(y * w + x0 + cw) * bpp]
        rows.append(bytes(line) if fmt == 4 else b"".join(_pixel(fmt, line[i:i + bpp]) for i in range(0, len(line), bpp)))
    return b"".join(rows)


def orient(cw, ch, rgba, rotation=0):
    """RGBA rows bottom first -> rows top first, undoing the atlas packing's flip or turn. Returns (w, h, bytes)."""
    px = [[rgba[(y * cw + x) * 4:(y * cw + x) * 4 + 4] for x in range(cw)] for y in range(ch - 1, -1, -1)]
    if rotation == 1:    # flipped horizontally
        px = [list(reversed(r)) for r in px]
    elif rotation == 2:  # flipped vertically
        px = list(reversed(px))
    elif rotation == 3:  # turned 180 degrees
        px = [list(reversed(r)) for r in reversed(px)]
    elif rotation == 4:  # turned 90 degrees: turn back
        px = [list(c) for c in zip(*px)][::-1]
    return len(px[0]), len(px), b"".join(b"".join(r) for r in px)


def png(w, h, rgba):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    raw = b"".join(b"\0" + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


# ---------------------------------------------------------------- which sprite is whose

GOOD = {"portrait": 6, "icon": 4, "avatar": 4, "head": 3, "face": 3, "select": 2, "char": 1, "hero": 1, "idle": 1}
BAD = ("shadow", "silhouette", "locked", "outline", "mask", "glow", "dead", "hurt", "hit", "particle", "house",
       "trophy", "statue", "banner",
       # hud_<name> is a tall frame with the character's weapon, not a face (checked on the game's files, 3 Dec)
       "hud",
       # enemy pieces and their biomes: PieceDefault_hell_icon is an enemy, not the Warrior (kDefault)
       "piece", "alleys", "clouds", "desert", "graveyard", "hell", "savanna", "sewers", "shroom", "snowy", "moon",
       "spire", "castle")


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


# Portraits named after neither the type nor the English name (checked on the game's files, 4 Dec: without these the
# Physicist and the Hoary Hoarder had no sprite and the page drew its own portrait; hud_<name> is not a face).
SPRITE_ALIASES = {"kPhysicist": ("mad_scientist",), "kPackRat": ("hoarder",)}


def char_keys(ctype, info):
    """Words a sprite of this character may be named after: its type, its file slug, its English name and the game's
    own name for its portrait when that is neither (SPRITE_ALIASES)."""
    keys = {norm(ctype[1:] if ctype.startswith("k") else ctype)} | {norm(a) for a in SPRITE_ALIASES.get(ctype, ())}
    slug = (info.get("slug") or "").split("_", 1)[-1]
    if slug:
        keys.add(norm(slug))
    name = re.sub(r"^the\s+", "", (info.get("name") or ""), flags=re.I)
    if name:
        keys.add(norm(name))
    return {k for k in keys if len(k) >= 4}


def pick_sprite(ctype, info, sprites):
    """The best sprite name for a character, or None. `sprites` is a list of names."""
    keys = char_keys(ctype, info)
    best = None
    for name in sprites:
        n = norm(name)
        hit = [k for k in keys if k in n]
        if not hit:
            continue
        generic = all(len(k) < 7 for k in hit)  # "default", "shade": also need a word that says it is a character
        if generic and not any(g in n for g in GOOD):
            continue
        score = sum(v for g, v in GOOD.items() if g in n) - 6 * sum(b in n for b in BAD) + max(len(k) for k in hit) / 10
        digits = re.findall(r"(\d+)$", name)
        if digits and digits[0] not in ("0", "00", "1"):
            score -= 1  # a later frame of an animation
        cand = (score, -len(name), name)
        if best is None or cand > best:
            best = cand
    return best[2] if best and best[0] > -3 else None


# ---------------------------------------------------------------- finding the install


def library_dirs(steam_root):
    """Steam's own folder and every library listed in steamapps/libraryfolders.vdf."""
    out = [steam_root]
    vdf = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, encoding="utf-8", errors="replace") as f:
            for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                out.append(m.group(1).replace("\\\\", "\\"))
    except OSError:
        pass
    return out


def find_data_dir(game, cfg):
    """Balls_Data of the install on this PC, or raise ArtError saying why not."""
    host = game.host
    given = cfg.get("game_dir")
    if getattr(host, "mode", None) != "local":
        # another PC (or the fake one): only a copy of the game's data folder on this PC, named in game_dir
        for d in ([os.path.join(given, DATA_DIR), given] if given else []):
            if os.path.isdir(d) and glob.glob(os.path.join(d, "*.assets")):
                return d
        raise ArtError("the game is on another PC: its art is only read when the helper runs on the game's PC")

    def local(p):
        if not hasattr(host, "from_win") or p.startswith("/"):   # WSL: Steam's own folder is already a path here
            return p
        try:
            return host.from_win(p)
        except (OSError, subprocess.SubprocessError):            # wslpath: a drive that is not mounted
            return p

    def first(dirs):
        for c in dirs:
            d = os.path.join(c, DATA_DIR)
            if os.path.isdir(d):
                return d
        return None

    def in_libraries(root):
        return [os.path.join(local(lib), "steamapps", "common", APP_DIR) for lib in library_dirs(root)]

    if given:
        g = local(given)
        # game_dir may name the game's folder or the data folder in it
        found = first([g]) or (g if glob.glob(os.path.join(g, "*.assets")) else None)
        if not found:
            raise NotFound(f"game_dir in the helper's config.json has no {DATA_DIR} folder")
        return found
    failed = None
    try:
        ud = game.userdata()
        found = first(in_libraries(os.path.dirname(ud))) if ud else None
        if not found and hasattr(host, "find_game_dirs"):
            # not where Steam's libraries say: the running game, Windows' list of installed programs, Steam's other
            # registry entry (host.LocalHost.find_game_dirs)
            games, steams = host.find_game_dirs()
            found = first([local(p) for p in games]) or first([c for s in steams for c in in_libraries(local(s))])
        if found:
            return found
    except HostError as e:
        failed = str(e)
    raise NotFound(f"the game's install folder could not be looked up ({failed})" if failed else
                   "the game's install folder was not found (set game_dir in the helper's config.json)")


# ---------------------------------------------------------------- the service


def load_characters():
    with open(os.path.join(ROOT, "data", "characters.json"), encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if v.get("in_game", True)}


class CharacterArt:
    """Scans the install once (on the first request), then answers from memory."""

    def __init__(self, game, data_dir=None, characters=None):
        self.game = game
        self.data_dir = data_dir
        self.characters = characters
        self.lock = threading.Lock()
        self.index = None      # type -> {"sprite", "file", "pid"}
        self.reason = None
        self.retry_at = None   # the install was not found: looked for again after this
        self.files = {}
        self.cache = {}

    def _file(self, path):
        f = self.files.get(path)
        if f is None:
            f = self.files[path] = SerializedFile(path)
        return f

    def scan(self):
        with self.lock:
            if self.index is not None and (self.retry_at is None or time.monotonic() < self.retry_at):
                return
            index, reason, self.retry_at = {}, None, None
            try:
                chars = self.characters if self.characters is not None else load_characters()
                d = self.data_dir or find_data_dir(self.game, self.game.cfg)
                self.data_dir = d
                sprites = {}  # name -> (file, pid)
                for path in sorted(glob.glob(os.path.join(d, "*.assets"))):
                    try:
                        sf = self._file(path)
                    except (ArtError, OSError, ValueError, struct.error):
                        continue
                    for pid in sf.of_class(CLS_SPRITE):
                        try:
                            name = sf.read(pid, 4 << 20).string()
                        except (ArtError, struct.error):
                            continue
                        sprites.setdefault(name, (path, pid))
                names = sorted(sprites)
                for ctype, info in chars.items():
                    pick = pick_sprite(ctype, info, names)
                    if pick:
                        index[ctype] = {"sprite": pick, "file": sprites[pick][0], "pid": sprites[pick][1]}
                if not index:
                    reason = "no character sprites found in the game's files"
            except NotFound as e:
                reason, self.retry_at = str(e), time.monotonic() + 60
            except ArtError as e:
                reason = str(e)
            except OSError as e:
                reason = f"could not read the game's files ({e.strerror or e})"
            except Exception as e:  # noqa: BLE001  (no art is an answer the page can show; an HTTP 500 is not)
                print(f"character art: {type(e).__name__}: {e}", file=sys.stderr)
                reason = f"could not read the game's files ({type(e).__name__})"
            self.index, self.reason = index, reason

    def manifest(self):
        self.scan()
        return {"available": bool(self.index), "reason": self.reason,
                "characters": {t: {"sprite": v["sprite"]} for t, v in sorted(self.index.items())}}

    def png(self, ctype):
        """PNG bytes of one character, or None when the game's files hold none we can read."""
        self.scan()
        if ctype in self.cache:
            return self.cache[ctype]
        ent = self.index.get(ctype)
        out = None
        if ent:
            try:
                out = self._render(ent)
            except (ArtError, OSError, ValueError, OverflowError, struct.error, KeyError, IndexError):
                out = None   # OverflowError: an infinite rectangle in a damaged file (round(inf))
        self.cache[ctype] = out
        return out

    def _render(self, ent):
        sf = self._file(ent["file"])
        sp = read_sprite(sf.read(ent["pid"], 64 << 20))
        if sp["texture"][1] == 0:
            # packed in a SpriteAtlas: the sprite's own texture is empty, the atlas has its texture and rectangle
            afid, apid = sp["atlas"]
            if apid == 0:
                raise ArtError("sprite has no texture and no atlas")
            af = sf if afid == 0 else self._external(sf, afid)
            if af.objects.get(apid, (None,))[0] != CLS_SPRITE_ATLAS:
                raise ArtError("sprite atlas missing")
            entry = read_atlas_entry(af.read(apid, 64 << 20), sp["key"])
            if entry is None:
                raise ArtError("sprite not in its atlas")
            sp = dict(sp, **entry)
            sf = af
        fid, tpid = sp["texture"]
        tf = sf if fid == 0 else self._external(sf, fid)
        tex = None
        for v in TEX_VARIANTS:
            try:
                tex = read_texture(tf.read(tpid, 256 << 20), v)
                break
            except (ArtError, struct.error):
                continue
        if tex is None:
            raise ArtError("texture not readable")
        data = tex["data"]
        if not data:
            off, size, path = tex["stream"]
            p = os.path.join(os.path.dirname(tf.path), os.path.basename(path.replace("\\", "/")))
            with open(p, "rb") as f:
                f.seek(off)
                data = f.read(size)
        r = sp["tex_rect"]
        rgba = region(tex["fmt"], data, tex["w"], tex["h"], r)
        w, h, px = orient(int(round(r[2])), int(round(r[3])), rgba, sp["rotation"])
        return png(w, h, px)

    def _external(self, sf, fid):
        if not 0 < fid <= len(sf.externals):
            raise ArtError("sprite texture in an unknown file")
        name = os.path.basename(sf.externals[fid - 1].replace("\\", "/"))
        path = os.path.join(os.path.dirname(sf.path), name)
        if not os.path.isfile(path):
            raise ArtError(f"sprite texture in {name}, which is not in the data folder")
        return self._file(path)
