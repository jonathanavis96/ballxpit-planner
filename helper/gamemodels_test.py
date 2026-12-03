"""Tests of helper/gamemodels.py and helper/live.py on a fake install built here (Unity format 22, as Unity 6 writes).

There is no game install in the tests: the files below follow the layouts gamemodels.py reads (checked against the
real game with tools/unity_parity.py, which compares this reader with UnityPy), so these check the prefab walk, the
level choice, the frame change, the glTF, the cache and the HTTP endpoints, not that the layout matches the game.
"""
import json
import os
import shutil
import struct
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from . import gamemodels as gm
from . import live
from .gameart_test import RED, BLUE, read_png, s_, texture_bytes

TILE = gm.TILE


def pptr(fid, pid):
    return struct.pack("<iq", fid, pid)


def align(b):
    return b + b"\0" * (-len(b) % 4)


def go_bytes(name, comps, active=True):
    b = struct.pack("<i", len(comps)) + b"".join(pptr(0, c) for c in comps)
    return b + struct.pack("<I", 0) + s_(name) + struct.pack("<H", 0) + bytes((1 if active else 0,))


def tr_bytes(go, pos=(0, 0, 0), rot=(0, 0, 0, 1), scale=(1, 1, 1), children=(), father=0):
    b = pptr(0, go) + struct.pack("<4f", *rot) + struct.pack("<3f", *pos) + struct.pack("<3f", *scale)
    b += struct.pack("<i", len(children)) + b"".join(pptr(0, c) for c in children)
    return b + pptr(0, father)


def mf_bytes(go, mesh, fid=0):
    return pptr(0, go) + pptr(fid, mesh)


def mr_bytes(go, mats, enabled=True, batch=(0, 0)):
    b = pptr(0, go) + bytes((1 if enabled else 0,)) + b"\0" * 12
    b = align(b)
    b += struct.pack("<IiHH", 1, 0, 0, 0) + struct.pack("<8f", *([0.0] * 8))
    b += struct.pack("<i", len(mats)) + b"".join(pptr(f, m) for f, m in mats)
    return b + struct.pack("<HH", *batch) + pptr(0, 0) * 3 + struct.pack("<ihh", 0, 0, 0)


def mb_bytes(go, script, fields=b""):
    """MonoBehaviour: its GameObject, enabled, its script (a MonoScript), no name, then its own fields."""
    return align(pptr(0, go) + b"\1") + pptr(0, script) + s_("") + fields


def script_bytes(name):
    return s_(name) + struct.pack("<i", 0) + b"\0" * 16 + s_(name) + s_("") + s_("Assembly-CSharp.dll")


def mat_bytes(name, tex_pid, tex_fid=0):
    b = s_(name) + pptr(0, 0) + struct.pack("<i", 0) + struct.pack("<i", 0) + struct.pack("<I", 0) + b"\0\0"
    b = align(b) + struct.pack("<i", -1) + struct.pack("<i", 0) + struct.pack("<i", 0)
    b += struct.pack("<i", 2) + s_("_Albedo") + pptr(tex_fid, tex_pid) + struct.pack("<4f", 1, 1, 0, 0)
    b += s_("_texcoord") + pptr(0, 0) + struct.pack("<4f", 1, 1, 0, 0)
    b += struct.pack("<i", 0)                                         # ints
    b += struct.pack("<i", 1) + s_("_Alpha") + struct.pack("<f", 1)   # floats
    b += struct.pack("<i", 1) + s_("_Color") + struct.pack("<4f", 1, 1, 1, 1)
    return b + struct.pack("<i", 0)                                   # m_BuildTextureStacks


def mesh_bytes(name, verts, tris, uvs=None, cols=None, stream=None, subs=None):
    """Positions (+ normal, colour UNorm8, uv0) in one interleaved stream, 16-bit indices, one sub-mesh (or `subs`:
    lists of triangles, one sub-mesh each, as a static-batched combined mesh has)."""
    n = len(verts)
    uvs = uvs or [(0.25, 0.75)] * n
    cols = cols or [(255, 255, 255, 255)] * n
    subs = subs or [tris]
    idx, head = b"", b""
    for st in subs:
        used = [i for t in st for i in t]
        head += struct.pack("<IIiIII", len(idx), len(st) * 3, 0, 0, min(used), max(used) - min(used) + 1)
        head += struct.pack("<6f", *([0.0] * 6))
        idx += b"".join(struct.pack("<3H", *t) for t in st)
    b = s_(name) + struct.pack("<i", len(subs)) + head
    b += struct.pack("<i", 0) * 4          # blend shapes: vertices, shapes, channels, fullWeights
    b += struct.pack("<i", 0) * 2 + struct.pack("<I", 0) + struct.pack("<i", 0) * 2
    b += bytes((0, 1, 1, 1))               # compression, readable, keep vertices, keep indices
    b += struct.pack("<i", 0) + align(struct.pack("<i", len(idx)) + idx)
    chans = [(0, 0, 0, 3), (0, 12, 0, 3), (0, 0, 0, 0), (0, 24, 2, 4), (0, 28, 0, 2)] + [(0, 0, 0, 0)] * 9
    vdata = b"".join(struct.pack("<3f", *v) + struct.pack("<3f", 0, 0, -1) + bytes(c) + struct.pack("<2f", *u)
                     for v, c, u in zip(verts, cols, uvs))
    b += struct.pack("<I", n) + struct.pack("<i", len(chans)) + b"".join(bytes(c) for c in chans)
    if stream:
        b += struct.pack("<i", 0)
    else:
        b += align(struct.pack("<i", len(vdata)) + vdata)
    for ranged in (True, True, True, True, False, False, False, True, False, False):   # empty compressed mesh
        b += struct.pack("<I", 0) + (struct.pack("<2f", 0, 0) if ranged else b"") + struct.pack("<i", 0) + b"\0\0\0\0"
    b += struct.pack("<I", 0) + struct.pack("<6f", *([0.0] * 6)) + struct.pack("<ii", 0, 0)
    b += struct.pack("<i", 0) + struct.pack("<i", 0) + struct.pack("<2f", 1, 1)
    if stream:
        b += struct.pack("<QI", stream[0], len(vdata)) + s_(stream[1])
    else:
        b += struct.pack("<QI", 0, 0) + s_("")
    return b, vdata


def serialized_file(objects, externals=()):
    """objects: (pathID, classID, bytes); externals: file names (FileID 1, 2, ...). Format 22, no type trees."""
    classes = sorted({c for _p, c, _b in objects})
    meta = b"6000.0.62f1\0" + struct.pack("<i", 19) + b"\0" + struct.pack("<i", len(classes))
    for c in classes:
        meta += struct.pack("<i", c) + b"\0" + struct.pack("<h", -1) + b"\0" * (32 if c == 114 else 16)  # + script id
    meta += struct.pack("<i", len(objects))
    data, offsets = b"", []
    for _p, _c, body in objects:
        offsets.append(len(data))
        data += body + b"\0" * (-len(body) % 8)
    for (pid, c, body), off in zip(objects, offsets):
        meta += b"\0" * (-(48 + len(meta)) % 4)
        meta += struct.pack("<qqIi", pid, off, len(body), classes.index(c))
    meta += struct.pack("<i", 0) + struct.pack("<i", len(externals))
    for e in externals:
        meta += b"\0" + b"\0" * 16 + struct.pack("<i", 0) + e.encode() + b"\0"
    meta += b"\0"
    data_offset = (48 + len(meta) + 15) // 16 * 16
    head = (struct.pack(">IIII", 0, 0, 22, 0) + b"\0\0\0\0"
            + struct.pack(">IqQq", len(meta), data_offset + len(data), data_offset, 0))
    return head + meta + b"\0" * (data_offset - 48 - len(meta)) + data


class FakeGame:
    cfg = {}
    current = None

    class host:
        mode = "local"


BUILDINGS = {"kWheelwright": {"name": "Wheelwright", "slug": "bld_wheelwright", "tile_size": [3, 2]},
             "kAlchemist": {"name": "Alchemist", "slug": "bld_alchemist", "tile_size": [2, 2]},
             "kNowhere": {"name": "Nowhere", "slug": "bld_nowhere", "tile_size": [1, 1]}}

# The building stands up out of the XY plane: Unity -Z is the game's "up". A unit triangle in the mesh's own XY plane,
# turned by the prefab's rotation (90 degrees about X: mesh +Y -> world -Z).
Q_UP = (-0.7071067811865476, 0.0, 0.0, 0.7071067811865476)
TRI = [(0, 0, 0), (1.125, 0, 0), (0, 1.125, 0)]


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-models-")
        self.cache = os.path.join(self.tmp, "cache")
        # resources.assets: the atlas, 2 x 2 RGBA32 (bottom row red, top row blue)
        with open(os.path.join(self.tmp, "resources.assets"), "wb") as f:
            f.write(serialized_file([(55, gm.CLS_TEXTURE2D, texture_bytes("T_Village_Misc_Master", 2, 2, 4,
                                                                           RED * 2 + BLUE * 2))]))
        m1, _ = mesh_bytes("Building_Wheelwright_01", TRI, [(0, 1, 2)])
        m3, _ = mesh_bytes("Building_Wheelwright_03", TRI + [(0, 0, -1.125)], [(0, 1, 2), (0, 1, 3)])
        wheel, _ = mesh_bytes("Building_Wheelwright_02_Wheel", TRI, [(0, 1, 2)], cols=[(255, 0, 0, 255)] * 3)
        plat, vdata = mesh_bytes("Platform_3x2", [(-1, -1, 0), (1, -1, 0), (1, 1, 0)], [(0, 1, 2)], stream=(16, "sharedassets1.assets.resS"))
        with open(os.path.join(self.tmp, "sharedassets1.assets.resS"), "wb") as f:
            f.write(b"x" * 16 + vdata)
        objs = [
            # Building_Wheelwright variant (root) -> Building (mesh _03, rotated up) -> Platform (streamed mesh)
            #                                      -> Wheelwright_02 (level group) -> Wheel (mesh)
            #                                      -> Glow (built-in quad: left out), Smoke (an effect material: left out)
            (1, gm.CLS_GAMEOBJECT, go_bytes("Building_Wheelwright variant", [2])),
            (2, gm.CLS_TRANSFORM, tr_bytes(1, pos=(50, 60, 0), children=[4, 9, 14, 17])),
            (3, gm.CLS_GAMEOBJECT, go_bytes("Building", [4, 5, 6])),
            (4, gm.CLS_TRANSFORM, tr_bytes(3, rot=Q_UP, children=[11], father=2)),
            (5, gm.CLS_MESHFILTER, mf_bytes(3, 30)),
            (6, gm.CLS_MESHRENDERER, mr_bytes(3, [(0, 40)])),
            (8, gm.CLS_GAMEOBJECT, go_bytes("Wheelwright_02", [9], active=False)),
            (9, gm.CLS_TRANSFORM, tr_bytes(8, children=[19], father=2)),
            (10, gm.CLS_GAMEOBJECT, go_bytes("Platform", [11, 12, 13])),
            (11, gm.CLS_TRANSFORM, tr_bytes(10, father=4)),
            (12, gm.CLS_MESHFILTER, mf_bytes(10, 33)),
            (13, gm.CLS_MESHRENDERER, mr_bytes(10, [(0, 40)])),
            (14, gm.CLS_TRANSFORM, tr_bytes(15, father=2)),
            (15, gm.CLS_GAMEOBJECT, go_bytes("Glow", [14, 16])),
            (16, gm.CLS_MESHFILTER, mf_bytes(15, 10207, fid=2)),
            (17, gm.CLS_TRANSFORM, tr_bytes(18, father=2)),
            (18, gm.CLS_GAMEOBJECT, go_bytes("Smoke", [17, 21, 22])),
            (21, gm.CLS_MESHFILTER, mf_bytes(18, 31)),
            (22, gm.CLS_MESHRENDERER, mr_bytes(18, [(0, 41)])),
            (19, gm.CLS_TRANSFORM, tr_bytes(20, pos=(0, 0, -2.25), rot=Q_UP, father=9)),
            (20, gm.CLS_GAMEOBJECT, go_bytes("Wheel_01", [19, 23, 24, 25])),
            (25, gm.CLS_MONOBEHAVIOUR, mb_bytes(20, 26, struct.pack("<3f", 0, 0, 60))),   # turns 60 deg/s
            (26, gm.CLS_MONOSCRIPT, script_bytes("BasicRotator")),
            (23, gm.CLS_MESHFILTER, mf_bytes(20, 32)),
            (24, gm.CLS_MESHRENDERER, mr_bytes(20, [(0, 40)])),
            # an alchemist named after its lab
            (50, gm.CLS_GAMEOBJECT, go_bytes("Building_AlchemyLab Variant", [51, 52, 53])),
            (51, gm.CLS_TRANSFORM, tr_bytes(50)),
            (52, gm.CLS_MESHFILTER, mf_bytes(50, 31)),
            (53, gm.CLS_MESHRENDERER, mr_bytes(50, [(0, 40)])),
            (30, gm.CLS_MESH, m3),
            (31, gm.CLS_MESH, m1),
            (32, gm.CLS_MESH, wheel),
            (33, gm.CLS_MESH, plat),
            (34, gm.CLS_MESH, mesh_bytes("Building_Wheelwright_01", TRI, [(0, 1, 2)])[0]),
            (40, gm.CLS_MATERIAL, mat_bytes("M_Village_Misc_Master", 55, tex_fid=1)),
            (41, gm.CLS_MATERIAL, mat_bytes("SmokeColumn", 55, tex_fid=1)),
        ]
        with open(os.path.join(self.tmp, "sharedassets1.assets"), "wb") as f:
            f.write(serialized_file(objs, externals=("resources.assets", "Library/unity default resources")))
        with open(os.path.join(self.tmp, "sharedassets2.assets"), "wb") as f:
            f.write(b"not unity at all" * 8)
        self.models = gm.Models(FakeGame(), data_dir=self.tmp, buildings=BUILDINGS, cache_dir=self.cache)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def doc(self, data):
        return gm.read_glb_json(data)

    def positions(self, data):
        """Positions of each mesh (all its primitives together), in the order of the meshes."""
        doc = self.doc(data)
        n, kind = struct.unpack_from("<II", data, 12)
        bin_at = 20 + n + 8
        out = []
        for mesh in doc["meshes"]:
            pts = []
            for prim in mesh["primitives"]:
                a = doc["accessors"][prim["attributes"]["POSITION"]]
                v = doc["bufferViews"][a["bufferView"]]
                vals = struct.unpack_from(f"<{a['count'] * 3}f", data, bin_at + v["byteOffset"])
                pts += [tuple(round(x, 4) for x in vals[i:i + 3]) for i in range(0, len(vals), 3)]
            out.append(pts)
        return out

    def test_manifest(self):
        m = self.models.manifest()
        self.assertTrue(m["available"], m["reason"])
        self.assertEqual(m["unity"], "6000.0.62f1")
        self.assertEqual(m["buildings"], {"kAlchemist": {"prefab": "Building_AlchemyLab Variant"},
                                          "kWheelwright": {"prefab": "Building_Wheelwright variant"}})

    def test_model_frame_and_parts(self):
        data = self.models.model("kWheelwright")
        doc = self.doc(data)
        self.assertEqual(doc["asset"]["version"], "2.0")
        self.assertEqual(doc["extras"]["prefab"], "Building_Wheelwright variant")
        self.assertIn("SmokeColumn", doc["extras"]["skipped"])
        self.assertIn("(built-in mesh)", doc["extras"]["skipped"])
        self.assertEqual([m["name"] for m in doc["materials"]], ["M_Village_Misc_Master"])
        self.assertEqual(doc["materials"][0]["extras"]["texture"], "T_Village_Misc_Master")
        pos = self.positions(data)[0]
        # the root's own place (50, 60) is ignored; mesh +Y became Unity -Z (up), then the view's +Y; 1.125 -> 1 tile
        self.assertIn((0.0, 0.0, 0.0), pos)
        self.assertIn((1.0, 0.0, 0.0), pos)
        self.assertIn((0.0, 1.0, 0.0), pos)
        # the level group Wheelwright_02 is inactive in the prefab: without a level it is left out
        self.assertEqual(len(pos), 4 + 3)   # Building _03 (4) + Platform (3)

    def test_levels(self):
        lv1 = self.positions(self.models.model("kWheelwright", 1))[0]
        self.assertEqual(len(lv1), 3 + 3)         # Building_Wheelwright_01 swapped in; no level 2 group
        lv2_data = self.models.model("kWheelwright", 2)
        lv2 = self.positions(lv2_data)
        self.assertEqual(len(lv2[0]), 4 + 3)      # no _02 mesh: _03 stays; the Wheelwright_02 group's wheel turns:
        self.assertEqual(len(lv2[1]), 3)          # it is a node of its own (BasicRotator), its mesh in its own frame
        node = self.doc(lv2_data)["nodes"][1]
        self.assertEqual(node["name"], "Wheel_01")
        # Unity's local +Z (the BasicRotator axis) is the view's -Y in the node's frame; the mirror turns it back
        self.assertEqual(node["extras"]["spin"], {"axis": [0.0, -1.0, -0.0], "deg_s": -60.0})
        mtx = node["matrix"]                      # column-major
        placed = {tuple(round(mtx[r] * x + mtx[4 + r] * y + mtx[8 + r] * z + mtx[12 + r], 4) + 0.0 for r in range(3))
                  for x, y, z in lv2[1]}
        # where the wheel stood before it became a node: 2.25 units up (Unity -Z) = 2 tiles, the triangle stood up
        self.assertEqual(placed, {(0.0, 2.0, 0.0), (1.0, 2.0, 0.0), (0.0, 3.0, 0.0)})
        lv3 = self.positions(self.models.model("kWheelwright", 3))[0]
        self.assertEqual(len(lv3), 4 + 3)

    def test_triangles_wind_counter_clockwise(self):
        data = self.models.model("kAlchemist")
        doc = self.doc(data)
        n, _ = struct.unpack_from("<II", data, 12)
        prim = doc["meshes"][0]["primitives"][0]
        a = doc["accessors"][prim["indices"]]
        v = doc["bufferViews"][a["bufferView"]]
        self.assertEqual(struct.unpack_from("<3H", data, 20 + n + 8 + v["byteOffset"]), (0, 2, 1))

    def test_cache_and_texture(self):
        first = self.models.model("kWheelwright", 3)
        files = os.listdir(os.path.join(self.cache, os.listdir(self.cache)[0]))
        self.assertIn("kWheelwright-3.glb", files)
        self.models.model("kWheelwright")
        self.assertIn("kWheelwright-prefab.glb", os.listdir(os.path.join(self.cache, os.listdir(self.cache)[0])))
        again = gm.Models(FakeGame(), data_dir=self.tmp, buildings=BUILDINGS, cache_dir=self.cache)
        self.assertEqual(again.model("kWheelwright", 3), first)
        w, h, px = read_png(again.texture("T_Village_Misc_Master"))
        self.assertEqual((w, h), (2, 2))
        self.assertEqual(px[0], [BLUE, BLUE])     # top row first in the PNG
        self.assertIsNone(again.texture("Nope"))
        self.assertIsNone(again.model("kNowhere"))

    def test_match_prefabs(self):
        blds = {"kFloatingFortress2": {"name": "Floating Armory"}, "kForest": {"name": "Forest"},
                "kDesertIdol": {"name": "Desert Trophy"}, "kBoulder": {"name": "Boulder"}}
        pick = gm.match_prefabs(blds, ["Building_Armory", "Building_Forest Variant 1", "Building_Forest_02 Variant",
                                       "Building_ForestHarvested", "Trophy_Desert", "Building_Boulder_02 Variant",
                                       "Building_Boulder Variant", "FloatingFortress Scaffolds Variant"])
        self.assertEqual(pick, {"kFloatingFortress2": "Building_Armory", "kForest": "Building_Forest Variant 1",
                                "kDesertIdol": "Trophy_Desert", "kBoulder": "Building_Boulder Variant"})

    def test_align_to_footprint(self):
        # a 3 x 3 pyramid (full top row, three in the middle, one at the bottom) authored one row south of its cells
        info = {"tile_size": [3, 3], "inner_grid": [[True, True, False], [True, True, True], [True, True, False]]}
        cells = [(0, 2), (1, 2), (2, 2), (0, 1), (1, 1), (2, 1), (1, 0)]
        ground = [(x - 1 + dx, 0.0, -(y - 1) + 1 + dz) for x, y in cells for dx in (-0.3, 0.3) for dz in (-0.3, 0.3)]
        parts = [{"pos": list(ground) + [(0.0, 1.0, 1.0)]}]
        self.assertEqual(gm.align_to_footprint(parts, info), [0, -1])
        self.assertIn((-0.7, 0.0, -1.3), [tuple(round(c, 3) for c in v) for v in parts[0]["pos"]])
        # already on its cells: nothing moves; an empty grid counts as the full rectangle
        self.assertEqual(gm.align_to_footprint(parts, info), [0, 0])
        empty = {"tile_size": [3, 2], "inner_grid": [[False, False]] * 3}
        self.assertEqual(len(gm.footprint_cells(empty)[2]), 6)

    def test_no_install(self):
        class Remote:
            cfg = {}

            class host:
                mode = "remote"
        m = gm.Models(Remote(), buildings=BUILDINGS, cache_dir=self.cache).manifest()
        self.assertFalse(m["available"])          # no ssh host to reach the game PC by
        self.assertIn("could not reach the game PC", m["reason"])

    def test_looks_again_for_an_install_not_found(self):
        now = [100.0]

        class Pc:
            cfg = {}
            current = None

            class host:
                mode = "local"

            @staticmethod
            def userdata():
                return None
        pc = Pc()
        m = gm.Models(pc, buildings=BUILDINGS, cache_dir=self.cache, clock=lambda: now[0])
        man = m.manifest()
        self.assertFalse(man["available"])
        self.assertIn("not found", man["reason"])
        self.assertEqual(man["retry_s"], gm.RETRY_NOT_FOUND)
        pc.cfg = {"game_dir": self.tmp}
        self.assertFalse(m.manifest()["available"])     # not looked for again yet
        now[0] += gm.RETRY_NOT_FOUND + 1
        self.assertTrue(m.manifest()["available"])

    def test_an_odd_failure_is_a_reason_not_a_crash(self):
        class Pc:
            cfg = {}
            current = None

            class host:
                mode = "local"

            @staticmethod
            def userdata():
                raise RuntimeError("odd")
        man = gm.Models(Pc(), buildings=BUILDINGS, cache_dir=self.cache).manifest()
        self.assertFalse(man["available"])
        self.assertIn("RuntimeError", man["reason"])
        self.assertNotIn("odd", man["reason"])        # the details (they may hold paths) stay in the helper's log
        self.assertIsNone(man["retry_s"])             # the same files would fail the same way

    def test_served_only_with_the_token(self):
        from .server import make_server
        srv = make_server(FakeGame(), "tok", port=0, quiet=True)
        srv.RequestHandlerClass.models = self.models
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
            self.assertEqual(get("/api/assets")[0], 401)
            self.assertEqual(get("/api/assets/model/kWheelwright.glb")[0], 401)
            self.assertEqual(get("/api/assets", "tok", "https://evil.example")[0], 403)
            code, _c, body = get("/api/assets", "tok")
            self.assertEqual(code, 200)
            self.assertIn("kWheelwright", json.loads(body)["buildings"])
            code, ctype, body = get("/api/assets/model/kWheelwright.glb?lvl=2", "tok")
            self.assertEqual((code, ctype), (200, "model/gltf-binary"))
            self.assertEqual(body[:4], b"glTF")
            self.assertEqual(get("/api/assets/model/kNowhere.glb", "tok")[0], 404)
            self.assertEqual(get("/api/assets/scene.glb")[0], 401)
            self.assertEqual(get("/api/assets/scene.glb", "tok")[0], 404)     # this fake install has no level2
            self.assertEqual(get("/api/assets/model/..%2Fx.glb", "tok")[0], 404)
            code, ctype, _b = get("/api/assets/texture/T_Village_Misc_Master.png", "tok")
            self.assertEqual((code, ctype), (200, "image/png"))
            self.assertEqual(get("/api/assets/texture/..%2Fsecret.png", "tok")[0], 404)
        finally:
            srv.shutdown()
            srv.server_close()


    def test_an_empty_cache_dir_keeps_nothing(self):
        here = os.getcwd()
        os.chdir(self.tmp)
        try:
            before = sorted(os.listdir(self.tmp))
            for _ in range(2):            # the second run reads the install again, not a file the first left
                m = gm.Models(FakeGame(), data_dir=self.tmp, buildings=BUILDINGS, cache_dir="")
                self.assertIsNotNone(m.model("kWheelwright"))
                self.assertIsNone(m.cache_dir)
                self.assertNotIsInstance(m.index["kWheelwright"]["file"], str)
            self.assertEqual(sorted(os.listdir(self.tmp)), before)   # nothing written where it ran
        finally:
            os.chdir(here)

class LiveTests(unittest.TestCase):
    class Game:
        cfg = {}
        current = None

        class host:
            mode = "fake"

    def test_fake_frames_and_rate_limit(self):
        t = [100.0]
        lv = live.LiveView(self.Game(), clock=lambda: t[0])
        self.assertTrue(lv.info()["available"])
        a, meta = lv.frame(320)
        self.assertEqual(a[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(meta["w"], 320)
        b, meta2 = lv.frame(320)        # asked again at once: the same picture, no new capture
        self.assertIs(b, a)
        self.assertTrue(meta2["repeated"])
        t[0] += live.MIN_INTERVAL + 0.01
        c, _ = lv.frame(320)
        self.assertNotEqual(c, a)       # the bar moved
        self.assertEqual(lv.frames, 2)
        _d, m4 = lv.frame(99999)        # clamped
        self.assertLessEqual(m4["w"], live.MAX_W)

    def test_unavailable(self):
        class NoPC(self.Game):
            class host:
                mode = None
        lv = live.LiveView(NoPC())
        self.assertFalse(lv.info()["available"])
        with self.assertRaises(live.LiveError):
            lv.frame()
        if os.name != "nt":
            class Local(self.Game):
                class host:
                    mode = "local"
            self.assertIn("Windows", live.LiveView(Local()).info()["reason"])

    def test_remote_waits_for_a_job(self):
        class Busy(self.Game):
            class host:
                mode = "remote"

            class current:
                status = "running"
        with self.assertRaises(live.LiveError):
            live.LiveView(Busy()).frame()

    def test_png_rgb(self):
        w, h, px = read_png_rgb(live.png_rgb(2, 1, [b"\xff\x00\x00\x00\x00\xff"]))
        self.assertEqual((w, h, px), (2, 1, [[(255, 0, 0), (0, 0, 255)]]))

    def test_endpoints(self):
        from .server import make_server
        srv = make_server(self.Game(), "tok", port=0, quiet=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def get(path, token="tok"):
            req = urllib.request.Request(base + path, headers={"Origin": "http://localhost:5173", "X-Helper-Token": token})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, r.headers.get("Content-Type"), r.read()
            except urllib.error.HTTPError as e:
                return e.code, None, b""
        try:
            self.assertEqual(get("/api/live/frame", token="nope")[0], 401)
            code, _c, body = get("/api/live")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["max_fps"], live.MAX_FPS)
            code, ctype, body = get("/api/live/frame?w=200")
            self.assertEqual((code, ctype), (200, "image/png"))
        finally:
            srv.shutdown()
            srv.server_close()


def read_png_rgb(b):
    import zlib
    w, h = struct.unpack(">II", b[16:24])
    p, idat = 8, b""
    while p < len(b):
        n = struct.unpack(">I", b[p:p + 4])[0]
        if b[p + 4:p + 8] == b"IDAT":
            idat += b[p + 8:p + 8 + n]
        p += 12 + n
    raw = zlib.decompress(idat)
    rows = [raw[y * (w * 3 + 1) + 1:(y + 1) * (w * 3 + 1)] for y in range(h)]
    return w, h, [[tuple(r[x * 3:x * 3 + 3]) for x in range(w)] for r in rows]


if __name__ == "__main__":
    unittest.main()


class RemoteTests(unittest.TestCase):
    """Remote mode: the same fake install, read on the pretend game PC through the job agent's wire protocol."""

    def setUp(self):
        from . import selftest as st
        from .fakeagent import FakeAgent
        src = st.find_save_src()
        if not src:
            self.skipTest("no save to build the pretend game PC with")
        self.local = ModelTests("test_manifest")
        self.local.setUp()                        # the fake install, in self.local.tmp
        self.fake = st.FakeHost(src, running=False)
        steam = os.path.dirname(self.fake.userdata)
        lib = os.path.join(self.fake.root, "Games")
        self.data = os.path.join(lib, "steamapps", "common", "BALLxPIT", "Balls_Data")
        shutil.copytree(self.local.tmp, self.data, ignore=shutil.ignore_patterns("cache"))
        os.makedirs(os.path.join(steam, "steamapps"), exist_ok=True)
        with open(os.path.join(steam, "steamapps", "libraryfolders.vdf"), "w") as f:
            f.write('"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n\t"1"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n'
                    % (steam, lib))
        self.agents = []

        def connect():
            from .agent import AgentHost
            srv = FakeAgent(self.fake, token="t")
            self.agents.append(srv)
            return AgentHost("fake", "w", conn=srv.conn(), token="t")
        self.connect = connect
        self.busy = False
        self.now = [0.0]

    def tearDown(self):
        self.local.tearDown()
        shutil.rmtree(self.fake.root, ignore_errors=True)

    def models(self, cache):
        from .gamefiles import RemoteFiles

        class Remote(FakeGame):
            class host:
                mode = "remote"
        files = RemoteFiles(self.connect, {}, busy=lambda: self.busy, clock=lambda: self.now[0])
        return gm.Models(Remote(), buildings=BUILDINGS, cache_dir=cache, clock=lambda: self.now[0], files=files), files

    def reads(self):
        return sum(a.ops.count("read") for a in self.agents)

    def test_same_models_as_on_the_game_pc(self):
        cache = os.path.join(self.local.tmp, "remote-cache")
        m, files = self.models(cache)
        man = m.manifest()
        self.assertTrue(man["available"], man["reason"])
        self.assertEqual(files.dir, self.data)    # found through the second Steam library
        self.assertEqual(man["buildings"], self.local.models.manifest()["buildings"])
        for lvl in (None, 2):
            self.assertEqual(m.model("kWheelwright", lvl), self.local.models.model("kWheelwright", lvl))
        self.assertEqual(m.texture("T_Village_Misc_Master"), self.local.models.texture("T_Village_Misc_Master"))
        self.assertEqual(files.stats["connects"], 1)
        self.assertGreater(self.reads(), 0)
        files.close()
        # a restart with the models kept on this PC: the game PC is only listed (the install key), nothing read
        before = self.reads()
        again, files2 = self.models(cache)
        self.assertTrue(again.manifest()["available"])
        self.assertEqual(again.model("kWheelwright", 2), m.model("kWheelwright", 2))
        self.assertIsNotNone(again.texture("T_Village_Misc_Master"))
        self.assertEqual(self.reads(), before + 1)  # libraryfolders.vdf only
        files2.close()

    def test_busy_game_pc_is_tried_again(self):
        self.busy = True
        m, files = self.models(os.path.join(self.local.tmp, "remote-cache"))
        man = m.manifest()
        self.assertFalse(man["available"])
        self.assertIn("a job is using the game PC", man["reason"])
        self.assertEqual(man["retry_s"], 30)
        self.assertEqual(self.agents, [])        # no agent started while the job has the game PC
        self.busy = False
        self.assertFalse(m.manifest()["available"])   # not before 30 s
        self.now[0] += 31
        self.assertTrue(m.manifest()["available"])
        # a model asked for while the connection is gone and a job runs: None, and not kept as "no model"
        files.close()
        self.busy = True
        self.assertIsNone(m.model("kWheelwright", 3))
        self.busy = False
        self.assertIsNotNone(m.model("kWheelwright", 3))
        files.close()

    def test_block_reads(self):
        from . import gamefiles as gf
        files = gf.RemoteFiles(self.connect, {}, max_cached=3 * gf.BLOCK)
        big = os.path.join(self.data, "big.resS")
        blob = bytes(range(256)) * (gf.BLOCK * 5 // 256 + 7)
        with open(big, "wb") as f:
            f.write(blob)
        self.assertEqual(files.read("big.resS", gf.BLOCK - 10, 30), blob[gf.BLOCK - 10:gf.BLOCK + 20])
        n = self.reads()
        self.assertEqual(files.read("big.resS", gf.BLOCK + 5, 10), blob[gf.BLOCK + 5:gf.BLOCK + 15])
        self.assertEqual(self.reads(), n)          # block 1 kept
        self.assertEqual(files.read("big.resS", 0, len(blob) + 99), blob)   # cut at the end; more than the cache
        self.assertLessEqual(files.cached, 3 * gf.BLOCK)
        self.assertEqual(files.read("big.resS", len(blob), 5), b"")
        with self.assertRaises(gm.ArtError):
            files.read("nope.assets", 0, 4)
        files.close()
        self.assertTrue(gf._windows_path(r"D:\Games\BALLxPIT") and not gf._windows_path("/opt/x"))

    def test_dropped_connection_while_looking_is_busy(self):
        from . import gamefiles as gf
        from .host import HostError

        class Flaky:
            hello = {"steam": "C:\\Steam"}

            def __init__(self, err):
                self.err = err

            def call(self, op, **_a):
                raise HostError(self.err)

            def close(self):
                pass
        # the connection broke: "try again", not "the game is not installed"
        files = gf.RemoteFiles(lambda: Flaky("the game-PC agent connection broke (reset)"), {})
        with self.assertRaises(gf.Busy):
            files.locate()
        # the agent answered that a read failed there for another reason (a locked file): Busy, and counted
        files = gf.RemoteFiles(self.connect, {})
        files.locate()
        files.agent.call = lambda op, **a: (_ for _ in ()).throw(HostError("game PC: read: IOException: locked"))
        n = files.failures
        with self.assertRaises(gf.Busy):
            files.read("resources.assets", 0, 4)
        self.assertEqual(files.failures, n + 1)
        files.agent.call = lambda op, **a: (_ for _ in ()).throw(HostError("game PC: read: FileNotFoundException: x"))
        with self.assertRaises(gm.ArtError) as cm:
            files.read("sharedassets1.assets", 0, 4)   # listed, but gone when read
        self.assertNotIsInstance(cm.exception, gf.Busy)
        files.close()

    def test_texture_asked_while_busy_comes_later(self):
        m, files = self.models(os.path.join(self.local.tmp, "remote-cache"))
        self.assertTrue(m.manifest()["available"])
        self.assertIsNotNone(m.model("kAlchemist"))      # names the atlas (not read yet: no PNG made)
        files.close()
        files.blocks.clear()                            # nothing of it kept here: the read goes to the game PC
        files.cached = 0
        self.busy = True
        self.assertIsNone(m.texture("T_Village_Misc_Master"))
        self.busy = False
        self.local.models.model("kAlchemist")
        self.assertEqual(m.texture("T_Village_Misc_Master"), self.local.models.texture("T_Village_Misc_Master"))
        files.close()

    def test_an_unreadable_library_is_passed_over(self):
        from . import gamefiles as gf
        from .host import HostError
        files = gf.RemoteFiles(self.connect, {})
        files._agent()
        real = files.agent.call

        def call(op, **a):
            if op == "list" and "Steam" in a.get("dir", ""):   # the first library: a drive not ready
                raise HostError("game PC: list: IOException: The device is not ready")
            return real(op, **a)
        files.agent.call = call
        self.assertEqual(files.locate(), self.data)       # found in the second library
        files.close()

    def test_a_job_starting_mid_read_stops_the_reads(self):
        from . import gamefiles as gf
        files = gf.RemoteFiles(self.connect, {}, busy=lambda: self.busy)
        files.locate()
        self.busy = True
        with self.assertRaises(gf.Busy):
            files.read("resources.assets", 0, 4)
        self.assertIsNone(files.agent)             # the connection closed for the job
        self.busy = False
        self.assertEqual(len(files.read("resources.assets", 0, 4)), 4)
        files.close()

    def test_a_failed_scan_answers_unavailable(self):
        m, files = self.models(os.path.join(self.local.tmp, "remote-cache"))

        def odd(_blds):
            raise gm.ArtError("odd table")
        m._scan_files = odd
        man = m.manifest()
        self.assertFalse(man["available"])
        self.assertEqual(man["reason"], "odd table")
        self.assertIsNone(m.model("kWheelwright"))
        files.close()

    def test_an_unreadable_library_list_is_tried_again(self):
        from . import gamefiles as gf
        from .host import HostError
        files = gf.RemoteFiles(self.connect, {})
        files._agent()
        real = files.agent.call

        def call(op, **a):
            if op == "read" and a.get("path", "").endswith("libraryfolders.vdf"):
                raise HostError("game PC: read: UnauthorizedAccessException: denied")
            return real(op, **a)
        files.agent.call = call
        with self.assertRaises(gf.Busy):     # the game is in the second library, which that list names
            files.locate()
        files.close()


