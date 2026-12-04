"""Tests of helper/gameart.py on a Unity serialized file built here (format 22, as Unity 6 writes them).

There is no game install in the tests: the file below follows the layout gameart.py expects, so these check the
reader, the sprite picker, the pixel decoding and the PNG, not that the layout matches the shipped game.
"""
import os
import shutil
import struct
import tempfile
import unittest
import zlib

from . import gameart
from .host import HostError


def s_(text):
    b = text.encode()
    return struct.pack("<i", len(b)) + b + b"\0" * (-len(b) % 4)


def align(b):
    return b + b"\0" * (-len(b) % 4)


def sprite_bytes(name, rect, tex_pid, tex_rect=None, settings=0, key=7, atlas=(0, 0)):
    b = s_(name) + struct.pack("<4f", *rect) + struct.pack("<2f", 0, 0) + struct.pack("<4f", 0, 0, 0, 0)
    b += struct.pack("<f", 100) + struct.pack("<2f", 0.5, 0.5) + struct.pack("<I", 0) + b"\0"
    b = align(b)
    b += b"\1" * 16 + struct.pack("<q", key)          # m_RenderDataKey
    b += struct.pack("<i", 1) + s_("tag")              # m_AtlasTags
    b += struct.pack("<iq", *atlas)                    # m_SpriteAtlas
    b += struct.pack("<iq", 0, tex_pid)                # m_RD.texture
    b += struct.pack("<iq", 0, 0)                      # alphaTexture
    b += struct.pack("<i", 0)                          # secondaryTextures
    b += struct.pack("<i", 1) + b"\0" * 48             # m_SubMeshes
    b += align(struct.pack("<i", 6) + b"\0" * 6)       # m_IndexBuffer
    b += struct.pack("<I", 4) + struct.pack("<i", 1) + b"\0" * 4   # vertex count, channels
    b += align(struct.pack("<i", 5) + b"\0" * 5)       # m_DataSize
    b += struct.pack("<i", 0)                          # m_Bindpose
    b += struct.pack("<4f", *(tex_rect or rect)) + struct.pack("<2f", 0, 0) + struct.pack("<2f", 0, 0)
    b += struct.pack("<I", settings) + struct.pack("<4f", 0, 0, 0, 0) + struct.pack("<f", 1)
    return b


def texture_bytes(name, w, h, fmt, pixels, stream=None, unity6=False):
    """Texture2D. unity6: the layout the game (6000.0.62f1) writes, without m_ForcedFallbackFormat and
    m_DownscaleFallback; otherwise the 2022 layout with them."""
    b = s_(name) + (b"\0" if unity6 else struct.pack("<i", 0) + b"\0\0")
    b = align(b)
    b += struct.pack("<iiiiii", w, h, len(pixels), 0, fmt, 1) + b"\0\0\0"
    b = align(b)
    b += s_("")                                        # m_MipmapLimitGroupName
    b = align(b + b"\0")                               # m_StreamingMipmaps
    b += struct.pack("<iii", 0, 1, 2)                  # priority, image count, dimension
    b += struct.pack("<iifiii", 0, 1, 0, 1, 1, 1)      # m_TextureSettings
    b += struct.pack("<ii", 0, 1)                      # lightmap format, colour space
    b += struct.pack("<i", 0)                          # m_PlatformBlob
    if stream:
        b += struct.pack("<i", 0)
        b += struct.pack("<QI", stream[0], stream[1]) + s_(stream[2])
    else:
        b += align(struct.pack("<i", len(pixels)) + pixels)
        b += struct.pack("<QI", 0, 0) + s_("")
    return b


def atlas_bytes(name, entries):
    """SpriteAtlas: entries are (key, texture pathID, (x, y, w, h), settings)."""
    b = s_(name) + struct.pack("<i", len(entries)) + b"".join(struct.pack("<iq", 0, 900 + i) for i in range(len(entries)))
    b += struct.pack("<i", len(entries)) + b"".join(s_(f"s{i}") for i in range(len(entries)))
    b += struct.pack("<i", len(entries))
    for key, tex, rect, settings in entries:
        b += b"\1" * 16 + struct.pack("<q", key) + struct.pack("<iq", 0, tex) + struct.pack("<iq", 0, 0)
        b += struct.pack("<4f", *rect) + struct.pack("<2f", 0, 0) + struct.pack("<2f", 0, 0) + struct.pack("<4f", 1, 1, 0, 0)
        b += struct.pack("<f", 1) + struct.pack("<I", settings) + struct.pack("<i", 0)
    return b + s_("portraits") + b"\0\0\0\0"


def serialized_file(objects):
    """objects: list of (pathID, classID, bytes). Little endian, no type trees, format 22."""
    classes = sorted({c for _p, c, _b in objects})
    meta = b"6000.0.62f1\0" + struct.pack("<i", 19) + b"\0" + struct.pack("<i", len(classes))
    for c in classes:
        meta += struct.pack("<i", c) + b"\0" + struct.pack("<h", -1) + b"\0" * 16
    meta += struct.pack("<i", len(objects))
    data, offsets = b"", []
    for _p, _c, body in objects:
        offsets.append(len(data))
        data += body + b"\0" * (-len(body) % 8)
    for (pid, c, body), off in zip(objects, offsets):
        meta += b"\0" * (-(48 + len(meta)) % 4)
        meta += struct.pack("<qqIi", pid, off, len(body), classes.index(c))
    meta += struct.pack("<i", 0) + struct.pack("<i", 0) + b"\0"  # script types, externals, user info
    data_offset = (48 + len(meta) + 15) // 16 * 16
    head = (struct.pack(">IIII", 0, 0, 22, 0) + b"\0\0\0\0"
            + struct.pack(">IqQq", len(meta), data_offset + len(data), data_offset, 0))
    return head + meta + b"\0" * (data_offset - 48 - len(meta)) + data


def read_png(b):
    assert b[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", b[16:24])
    p, idat = 8, b""
    while p < len(b):
        n = struct.unpack(">I", b[p:p + 4])[0]
        kind = b[p + 4:p + 8]
        if kind == b"IDAT":
            idat += b[p + 8:p + 8 + n]
        p += 12 + n
    raw = zlib.decompress(idat)
    rows = [raw[y * (w * 4 + 1) + 1:(y + 1) * (w * 4 + 1)] for y in range(h)]
    return w, h, [[r[x * 4:x * 4 + 4] for x in range(w)] for r in rows]


RED, BLUE, CLEAR = bytes((255, 0, 0, 255)), bytes((0, 0, 255, 255)), bytes(4)
CHARS = {
    "kDefault": {"name": "The Warrior", "slug": "char_default"},
    "kItchyFinger": {"name": "The Itchy Finger", "slug": "char_itchyfinger"},
    "kShade": {"name": "The Shade", "slug": "char_shade"},
}


class FakeGame:
    cfg = {}

    class host:
        mode = "local"


class GameArtTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-art-")
        # an 8 x 4 RGBA32 texture, rows from the bottom: the bottom two rows red, the top two blue
        pixels = (RED * 8) * 2 + (BLUE * 8) * 2
        objs = [
            (5, gameart.CLS_TEXTURE2D, texture_bytes("chars", 8, 4, 4, pixels)),
            (10, gameart.CLS_SPRITE, sprite_bytes("Char_ItchyFinger_Portrait", (2, 1, 2, 2), 5)),
            (11, gameart.CLS_SPRITE, sprite_bytes("char_itchyfinger_shadow", (0, 0, 2, 2), 5)),
            (12, gameart.CLS_SPRITE, sprite_bytes("Default", (0, 0, 1, 1), 5)),     # too generic: not the Warrior
            (13, gameart.CLS_SPRITE, sprite_bytes("Warrior_Icon", (0, 0, 8, 4), 5)),
        ]
        with open(os.path.join(self.tmp, "sharedassets3.assets"), "wb") as f:
            f.write(serialized_file(objs))
        with open(os.path.join(self.tmp, "broken.assets"), "wb") as f:
            f.write(b"not unity at all, just some bytes" * 4)
        self.art = gameart.CharacterArt(FakeGame(), data_dir=self.tmp, characters=CHARS)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_object_table(self):
        sf = gameart.SerializedFile(os.path.join(self.tmp, "sharedassets3.assets"))
        self.assertEqual(sf.unity, "6000.0.62f1")
        self.assertEqual(sorted(sf.of_class(gameart.CLS_SPRITE)), [10, 11, 12, 13])
        sp = gameart.read_sprite(sf.read(10))
        self.assertEqual(sp["name"], "Char_ItchyFinger_Portrait")
        self.assertEqual(sp["texture"], (0, 5))
        self.assertEqual(sp["tex_rect"], (2.0, 1.0, 2.0, 2.0))

    def test_manifest_picks_portraits(self):
        m = self.art.manifest()
        self.assertTrue(m["available"])
        self.assertEqual(m["characters"], {"kDefault": {"sprite": "Warrior_Icon"},
                                           "kItchyFinger": {"sprite": "Char_ItchyFinger_Portrait"}})

    def test_png_crops_and_flips(self):
        w, h, px = read_png(self.art.png("kItchyFinger"))
        self.assertEqual((w, h), (2, 2))
        self.assertEqual(px[0], [BLUE, BLUE])  # the top of the sprite is texture row 2 (blue)
        self.assertEqual(px[1], [RED, RED])
        self.assertIsNone(self.art.png("kShade"))

    def test_streamed_pixels_and_dxt1(self):
        # one 4 x 4 DXT1 block, all colour 0 (pure green in 565), kept in a .resS next to the file
        block = struct.pack("<HHI", 0x07E0, 0x0000, 0)
        with open(os.path.join(self.tmp, "sharedassets9.assets.resS"), "wb") as f:
            f.write(b"x" * 16 + block)
        objs = [(1, gameart.CLS_TEXTURE2D, texture_bytes("t", 4, 4, 10, b"", (16, 8, "sharedassets9.assets.resS"))),
                (2, gameart.CLS_SPRITE, sprite_bytes("TheShade_Portrait", (1, 1, 2, 3), 1))]
        d = tempfile.mkdtemp(prefix="bxp-art2-", dir=self.tmp)
        with open(os.path.join(d, "sharedassets9.assets"), "wb") as f:
            f.write(serialized_file(objs))
        os.replace(os.path.join(self.tmp, "sharedassets9.assets.resS"), os.path.join(d, "sharedassets9.assets.resS"))
        art = gameart.CharacterArt(FakeGame(), data_dir=d, characters=CHARS)
        w, h, px = read_png(art.png("kShade"))
        self.assertEqual((w, h), (2, 3))
        self.assertEqual(px[0][0], bytes((0, 255, 0, 255)))

    def test_unity6_texture_and_atlas(self):
        """The game as it ships (helper v0.2.0 answered 404 for every character): Unity 6000.0's Texture2D has no
        m_ForcedFallbackFormat / m_DownscaleFallback, and most portraits are packed in a SpriteAtlas, so the
        sprite's own texture pointer is null and the atlas holds the texture and the rectangle."""
        d = tempfile.mkdtemp(prefix="bxp-art6-", dir=self.tmp)
        pixels = (RED * 8) * 2 + (BLUE * 8) * 2
        objs = [
            (5, gameart.CLS_TEXTURE2D, texture_bytes("sactx-0-8x4-portraits", 8, 4, 4, pixels, unity6=True)),
            (6, gameart.CLS_TEXTURE2D, texture_bytes("loose", 8, 4, 4, pixels, unity6=True)),
            (20, gameart.CLS_SPRITE_ATLAS, atlas_bytes("Portraits", [(41, 5, (0, 0, 3, 1), 0), (42, 5, (5, 2, 2, 2), 0)])),
            # packed: the sprite's texture is null, its atlas entry (key 42) has the rectangle
            (10, gameart.CLS_SPRITE, sprite_bytes("itchy_finger", (0, 0, 9, 9), 0, (0, 0, 9, 9), key=42, atlas=(0, 20))),
            # not packed: its own texture
            (11, gameart.CLS_SPRITE, sprite_bytes("shade_portrait", (0, 0, 2, 2), 6)),
            # enemy icon and HUD frame: not the Warrior's portrait
            (12, gameart.CLS_SPRITE, sprite_bytes("PieceDefault_hell_icon", (0, 0, 1, 1), 6)),
            (13, gameart.CLS_SPRITE, sprite_bytes("hud_warrior", (0, 0, 1, 1), 6)),
            (14, gameart.CLS_SPRITE, sprite_bytes("warrior", (0, 0, 1, 1), 0, key=41, atlas=(0, 20))),
        ]
        with open(os.path.join(d, "sharedassets1.assets"), "wb") as f:
            f.write(serialized_file(objs))
        art = gameart.CharacterArt(FakeGame(), data_dir=d, characters=CHARS)
        self.assertEqual(art.manifest()["characters"], {"kDefault": {"sprite": "warrior"},
                                                        "kItchyFinger": {"sprite": "itchy_finger"},
                                                        "kShade": {"sprite": "shade_portrait"}})
        w, h, px = read_png(art.png("kItchyFinger"))
        self.assertEqual((w, h), (2, 2))
        self.assertEqual(px, [[BLUE, BLUE], [BLUE, BLUE]])      # texture rows 2-3: the atlas rectangle, not 9 x 9
        w, h, px = read_png(art.png("kDefault"))
        self.assertEqual((w, h, px), (3, 1, [[RED, RED, RED]]))
        w, h, px = read_png(art.png("kShade"))
        self.assertEqual((w, h), (2, 2))
        self.assertEqual(px[1], [RED, RED])

    def test_atlas_problems_mean_no_picture(self):
        d = tempfile.mkdtemp(prefix="bxp-art7-", dir=self.tmp)
        pixels = RED * 16
        objs = [
            (5, gameart.CLS_TEXTURE2D, texture_bytes("t", 4, 4, 4, pixels, unity6=True)),
            (20, gameart.CLS_SPRITE_ATLAS, atlas_bytes("A", [(41, 5, (0, 0, 2, 2), 0), (43, 5, (0, 0, float("inf"), 2), 0)])),
            (10, gameart.CLS_SPRITE, sprite_bytes("itchy_finger", (0, 0, 2, 2), 0, key=99, atlas=(0, 20))),   # not in it
            (11, gameart.CLS_SPRITE, sprite_bytes("shade_portrait", (0, 0, 2, 2), 0, key=41, atlas=(0, 77))),  # no atlas
            (12, gameart.CLS_SPRITE, sprite_bytes("warrior", (0, 0, 2, 2), 0, key=43, atlas=(0, 20))),         # inf
        ]
        with open(os.path.join(d, "sharedassets1.assets"), "wb") as f:
            f.write(serialized_file(objs))
        art = gameart.CharacterArt(FakeGame(), data_dir=d, characters=CHARS)
        self.assertEqual(len(art.manifest()["characters"]), 3)
        for c in ("kItchyFinger", "kShade", "kDefault"):
            self.assertIsNone(art.png(c), c)

    def test_rotated_sprite(self):
        rgba = RED + BLUE + BLUE + BLUE  # 2 x 2, bottom row first: red at the bottom left
        w, h, b = gameart.orient(2, 2, rgba, 1)
        self.assertEqual(b[8:12], BLUE)
        self.assertEqual(b[12:16], RED)  # flipped: red at the bottom right

    def test_served_only_with_the_token(self):
        import json
        import threading
        import urllib.error
        import urllib.request

        from .server import make_server
        srv = make_server(FakeGame(), "tok", port=0, quiet=True)
        srv.RequestHandlerClass.art = self.art
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def get(path, token=None, origin="https://ballxpit.alldonesites.com"):
            req = urllib.request.Request(base + path, headers={"Origin": origin, **({"X-Helper-Token": token} if token else {})})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, r.headers.get("Content-Type"), r.read()
            except urllib.error.HTTPError as e:
                return e.code, None, b""
        try:
            self.assertEqual(get("/api/art/characters")[0], 401)
            self.assertEqual(get("/api/art/character/kItchyFinger.png")[0], 401)
            self.assertEqual(get("/api/art/characters", "tok", "https://evil.example")[0], 403)
            code, _ctype, body = get("/api/art/characters", "tok")
            self.assertEqual(code, 200)
            self.assertIn("kItchyFinger", json.loads(body)["characters"])
            code, ctype, body = get("/api/art/character/kItchyFinger.png", "tok")
            self.assertEqual((code, ctype), (200, "image/png"))
            self.assertEqual(get("/api/art/character/kShade.png", "tok")[0], 404)
            self.assertEqual(get("/api/art/character/..%2Fx.png", "tok")[0], 404)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_no_install(self):
        class Remote:
            cfg = {}

            class host:
                mode = "remote"
        art = gameart.CharacterArt(Remote(), characters=CHARS)
        m = art.manifest()
        self.assertFalse(m["available"])
        self.assertIn("another PC", m["reason"])
        self.assertIsNone(art.png("kDefault"))

    def _pc(self, games=(), steams=(), userdata=None, error=None):
        """A local game PC whose Steam userdata, running game and registry answer as given."""
        class Pc:
            cfg = {}

            class host:
                mode = "local"

                @staticmethod
                def find_game_dirs():
                    if error:
                        raise HostError(error)
                    return list(games), list(steams)

            @staticmethod
            def userdata():
                if error:
                    raise HostError(error)
                return userdata
        return Pc()

    def _install(self, *parts):
        d = os.path.join(self.tmp, *parts)
        os.makedirs(os.path.join(d, gameart.DATA_DIR))
        return d

    def test_install_outside_steams_list(self):
        steam = os.path.join(self.tmp, "Steam")
        os.makedirs(os.path.join(steam, "userdata"))
        ud = os.path.join(steam, "userdata")
        other = self._install("elsewhere", "BALLxPIT")
        # the libraries do not hold it: the running game or Windows' program list does
        self.assertEqual(gameart.find_data_dir(self._pc([other], userdata=ud), {}), os.path.join(other, "Balls_Data"))
        # no userdata at all (Steam's user entry is missing): the machine's Steam folder
        steam2 = os.path.join(self.tmp, "Steam2")
        game = self._install("Steam2", "steamapps", "common", "BALLxPIT")
        self.assertEqual(gameart.find_data_dir(self._pc(steams=[steam2]), {}), os.path.join(game, "Balls_Data"))
        # nowhere: a reason, and one worth looking again for
        with self.assertRaises(gameart.NotFound):
            gameart.find_data_dir(self._pc(userdata=ud), {})
        with self.assertRaisesRegex(gameart.NotFound, "PowerShell timed out"):
            gameart.find_data_dir(self._pc(error="PowerShell timed out after 120 s"), {})

    def test_game_dir_in_the_config(self):
        d = self._install("mine")
        self.assertEqual(gameart.find_data_dir(self._pc(), {"game_dir": d}), os.path.join(d, "Balls_Data"))
        data = os.path.join(d, "Balls_Data")
        with open(os.path.join(data, "sharedassets0.assets"), "w"):
            pass
        self.assertEqual(gameart.find_data_dir(self._pc(), {"game_dir": data}), data)   # the data folder itself
        with self.assertRaisesRegex(gameart.NotFound, "game_dir"):
            gameart.find_data_dir(self._pc(), {"game_dir": os.path.join(self.tmp, "gone")})

    def test_an_odd_failure_is_a_reason(self):
        pc = self._pc()
        pc.userdata = lambda: 1 / 0
        m = gameart.CharacterArt(pc, characters=CHARS).manifest()
        self.assertFalse(m["available"])
        self.assertIn("ZeroDivisionError", m["reason"])

    def test_the_registry_answer(self):
        import base64
        from .host import LocalHost

        def b64(p):
            return base64.b64encode(p.encode()).decode()
        host = LocalHost.__new__(LocalHost)
        host.run_ps = lambda script, timeout=0: "\n".join([
            "game|" + b64("D:\\Jeux vid\u00e9o\\BALLxPIT\\"), "game|" + b64('"D:/Jeux vid\u00e9o/BALLxPIT"'),
            "steam|" + b64("c:/program files (x86)/steam"), "steam|not base64!", "other|" + b64("x"), "", "noise"])
        self.assertEqual(host.find_game_dirs(), (["D:\\Jeux vid\u00e9o\\BALLxPIT"], ["c:\\program files (x86)\\steam"]))

    def test_pick_sprite(self):
        info = {"name": "The Tunneller", "slug": "char_tunneller"}
        names = ["Tunneller_Run_3", "Tunneller_Idle_0", "TunnellerHouse", "UI_Tunneller_Portrait"]
        self.assertEqual(gameart.pick_sprite("kTunneller", info, names), "UI_Tunneller_Portrait")
        self.assertEqual(gameart.pick_sprite("kTunneller", info, ["Tunneller_Run_3", "Tunneller_Idle_0"]), "Tunneller_Idle_0")
        self.assertIsNone(gameart.pick_sprite("kTunneller", info, ["Wheat_0", "Forest"]))
        self.assertEqual(gameart.library_dirs(self.tmp), [self.tmp])

    def test_portraits_named_otherwise(self):
        # the game's own names (sprite list of the shipped files, 4 Dec): the Physicist's portrait is mad_scientist and
        # the Hoary Hoarder's portrait_hoarder; hud_<name> (a weapon frame) and look-alikes are not them
        names = ["hud_physicist", "mad_scientist", "hud_hoarder", "portrait_hoarder", "rat_0", "balls_pdlc1_pack",
                 "portrait_tunneller", "char_portrait"]
        self.assertEqual(gameart.pick_sprite("kPhysicist", {"name": "The Physicist", "slug": "char_physicist"}, names),
                         "mad_scientist")
        self.assertEqual(gameart.pick_sprite("kPackRat", {"name": "The Hoary Hoarder", "slug": "char_packrat"}, names),
                         "portrait_hoarder")


if __name__ == "__main__":
    unittest.main()
