"""Tests of helper/gamescene.py and helper/gameeffects.py: the town scene (static-batched meshes, chunk covers) on a
fake install built here, and the particle numbers the page plays. The readers' layouts are checked against the real
game with tools/unity_parity.py (meshes, materials) and its --effects mode (particle systems)."""
import os
import shutil
import struct
import tempfile
import unittest

from . import gameeffects as ge
from . import gamemodels as gm
from . import gamescene as gs
from .gameart_test import RED, BLUE, texture_bytes
from .gamemodels_test import (BUILDINGS, FakeGame, Q_UP, TRI, go_bytes, mat_bytes, mesh_bytes, mf_bytes, mr_bytes,
                              serialized_file, tr_bytes)

T = gm.TILE


class SceneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bxp-scene-")
        with open(os.path.join(self.tmp, "resources.assets"), "wb") as f:
            f.write(serialized_file([(55, gm.CLS_TEXTURE2D, texture_bytes("T_Village_Misc_Master_2", 2, 2, 4,
                                                                           RED * 2 + BLUE * 2))]))
        # one building, so the install counts as having models
        prefab = [(1, gm.CLS_GAMEOBJECT, go_bytes("Building_Alchemist", [2, 3, 4])),
                  (2, gm.CLS_TRANSFORM, tr_bytes(1)),
                  (3, gm.CLS_MESHFILTER, mf_bytes(1, 30)),
                  (4, gm.CLS_MESHRENDERER, mr_bytes(1, [(0, 40)])),
                  (30, gm.CLS_MESH, mesh_bytes("Building_Alchemist_01", TRI, [(0, 1, 2)])[0]),
                  (40, gm.CLS_MATERIAL, mat_bytes("M_Village_Misc_Master", 55, tex_fid=1))]
        with open(os.path.join(self.tmp, "sharedassets1.assets"), "wb") as f:
            f.write(serialized_file(prefab, externals=("resources.assets",)))
        # level2: world-space combined mesh (static batching), sub-mesh 0 the cover's, 1 the ground's, 2 a fog plane's
        world = [(0, 0, -0.5), (T, 0, -0.5), (0, T, -0.5),            # the cover, half a unit up
                 (0, 0, 0), (2 * T, 0, 0), (0, 2 * T, 0),              # the ground, at the town's level
                 (0, 0, 0), (T, 0, 0), (0, T, 0)]
        combined, _ = mesh_bytes("Combined Mesh (root: scene)", world, None,
                                 subs=[[(0, 1, 2)], [(3, 4, 5)], [(6, 7, 8)]])
        objs = [
            (1, gm.CLS_GAMEOBJECT, go_bytes("BaseEnviro", [2])),
            (2, gm.CLS_TRANSFORM, tr_bytes(1, pos=(22, -7, 12), children=[4, 9])),
            (3, gm.CLS_GAMEOBJECT, go_bytes("Ground_Plane", [4, 5, 6])),
            (4, gm.CLS_TRANSFORM, tr_bytes(3, pos=(5, 5, 5), father=2)),     # batched: its transform is not applied
            (5, gm.CLS_MESHFILTER, mf_bytes(3, 60)),
            (6, gm.CLS_MESHRENDERER, mr_bytes(3, [(0, 41)], batch=(1, 1))),
            (8, gm.CLS_GAMEOBJECT, go_bytes("Fog", [9, 10, 11])),
            (9, gm.CLS_TRANSFORM, tr_bytes(8, father=2)),
            (10, gm.CLS_MESHFILTER, mf_bytes(8, 60)),
            (11, gm.CLS_MESHRENDERER, mr_bytes(8, [(0, 42)], batch=(2, 1))),
            # ChunkCovers -> Chunk_Base_Cover_Placed_3 (chunk 1, 0) -> Chunk_Base_Cover (sub-mesh 0)
            (20, gm.CLS_GAMEOBJECT, go_bytes("ChunkCovers", [21])),
            (21, gm.CLS_TRANSFORM, tr_bytes(20, children=[23])),
            (22, gm.CLS_GAMEOBJECT, go_bytes("Chunk_Base_Cover_Placed_3", [23])),
            (23, gm.CLS_TRANSFORM, tr_bytes(22, pos=(12.93, 2.71, -0.97), children=[25], father=21)),
            (24, gm.CLS_GAMEOBJECT, go_bytes("Chunk_Base_Cover", [25, 26, 27])),
            (25, gm.CLS_TRANSFORM, tr_bytes(24, father=23)),
            (26, gm.CLS_MESHFILTER, mf_bytes(24, 60)),
            (27, gm.CLS_MESHRENDERER, mr_bytes(24, [(0, 41)], batch=(0, 1))),
            # not batched: moved by its transform (up 1.125 = 1 tile, turned up out of the XY plane)
            (30, gm.CLS_GAMEOBJECT, go_bytes("Lamp", [31, 32, 33])),
            (31, gm.CLS_TRANSFORM, tr_bytes(30, pos=(T * 4, T * 4, -T), rot=Q_UP)),
            (32, gm.CLS_MESHFILTER, mf_bytes(30, 61)),
            (33, gm.CLS_MESHRENDERER, mr_bytes(30, [(0, 41)])),
            # the UI root draws nothing of the town
            (70, gm.CLS_GAMEOBJECT, go_bytes("UI", [71, 72, 73])),
            (71, gm.CLS_TRANSFORM, tr_bytes(70)),
            (72, gm.CLS_MESHFILTER, mf_bytes(70, 61)),
            (73, gm.CLS_MESHRENDERER, mr_bytes(70, [(0, 41)])),
            # a ground triangle far bigger than the crop, spanning the town (kept), and a renderer whose mesh is not a
            # mesh (left out, the rest still drawn)
            (80, gm.CLS_GAMEOBJECT, go_bytes("BigGround", [81, 82, 83])),
            (81, gm.CLS_TRANSFORM, tr_bytes(80)),
            (82, gm.CLS_MESHFILTER, mf_bytes(80, 62)),
            (83, gm.CLS_MESHRENDERER, mr_bytes(80, [(0, 41)])),
            (84, gm.CLS_GAMEOBJECT, go_bytes("Broken", [85, 86, 87])),
            (85, gm.CLS_TRANSFORM, tr_bytes(84)),
            (86, gm.CLS_MESHFILTER, mf_bytes(84, 41)),
            (87, gm.CLS_MESHRENDERER, mr_bytes(84, [(0, 41)])),
            (62, gm.CLS_MESH, mesh_bytes("BigGround", [(-200 * T, -200 * T, 1), (300 * T, -200 * T, 1),
                                                       (-200 * T, 300 * T, 1)], [(0, 1, 2)])[0]),
            (60, gm.CLS_MESH, combined),
            (61, gm.CLS_MESH, mesh_bytes("StreetLamp", TRI, [(0, 1, 2)])[0]),
            (41, gm.CLS_MATERIAL, mat_bytes("M_Village_Misc_Master_2_Static", 55, tex_fid=1)),
            (42, gm.CLS_MATERIAL, mat_bytes("FloorFog", 55, tex_fid=1)),
        ]
        with open(os.path.join(self.tmp, "level2"), "wb") as f:
            f.write(serialized_file(objs, externals=("resources.assets",)))
        self.cache = os.path.join(self.tmp, "cache")
        self.models = gm.Models(FakeGame(), data_dir=self.tmp, buildings={"kAlchemist": BUILDINGS["kAlchemist"]},
                                cache_dir=self.cache)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_scene(self):
        self.assertTrue(self.models.manifest()["scene"])
        data = self.models.scene()
        doc = gm.read_glb_json(data)
        self.assertEqual(doc["extras"]["scene"], "level2")
        self.assertIn("FloorFog", doc["extras"]["skipped"])
        names = [n.get("name") for n in doc["nodes"]]
        self.assertEqual(names[1:], ["cover:base:1,0"])
        self.assertEqual(doc["nodes"][1]["extras"], {"cover": "base:1,0"})
        pos = _positions(data, doc)
        # the ground (sub-mesh 1, world space: its transform is not applied): x / 1.125 + 0.5, z = -(y / 1.125 + 0.5)
        ground = pos[0]
        for p in [(0.5, 0.0, -0.5), (2.5, 0.0, -0.5), (0.5, 0.0, -2.5)]:
            self.assertIn(p, ground)
        # the lamp, not batched: 1 tile up, its triangle stood up out of the XY plane
        for p in [(4.5, 1.0, -4.5), (5.5, 1.0, -4.5), (4.5, 2.0, -4.5)]:
            self.assertIn(p, ground)
        self.assertIn((-199.5, -0.8889, 199.5), ground)   # the big triangle: none of its corners is in the crop
        self.assertEqual(len(ground), 9)          # the fog plane, the UI's lamp and the broken renderer are left out
        self.assertTrue(any(x.startswith("(Broken:") for x in doc["extras"]["skipped"]))
        # the cover: sub-mesh 0 only, half a unit up
        self.assertEqual(sorted(pos[1]), sorted([(0.5, 0.4444, -0.5), (1.5, 0.4444, -0.5), (0.5, 0.4444, -1.5)]))
        self.assertIn("T_Village_Misc_Master_2", self.models.manifest()["textures"])
        # cached: a new start answers from the file, and still knows the texture
        again = gm.Models(FakeGame(), data_dir=self.tmp, buildings={"kAlchemist": BUILDINGS["kAlchemist"]},
                          cache_dir=self.cache)
        self.assertEqual(again.scene(), data)
        self.assertIsNotNone(again.texture("T_Village_Misc_Master_2"))

    def test_key_follows_the_scene_file(self):
        k = gm.Install(self.tmp).key()
        with open(os.path.join(self.tmp, "level2"), "ab") as f:
            f.write(b"\0" * 16)
        self.assertNotEqual(gm.Install(self.tmp).key(), k)   # a patch to level2 alone builds the scene again

    def test_no_scene_file(self):
        os.remove(os.path.join(self.tmp, "level2"))
        self.assertFalse(self.models.manifest()["scene"])
        self.assertIsNone(self.models.scene())


def _positions(data, doc):
    n, _ = struct.unpack_from("<II", data, 12)
    bin_at = 20 + n + 8
    out = []
    for mesh in doc["meshes"]:
        pts = []
        for prim in mesh["primitives"]:
            a = doc["accessors"][prim["attributes"]["POSITION"]]
            v = doc["bufferViews"][a["bufferView"]]
            vals = struct.unpack_from(f"<{a['count'] * 3}f", data, bin_at + v["byteOffset"])
            pts += [tuple(round(x, 4) + 0.0 for x in vals[i:i + 3]) for i in range(0, len(vals), 3)]
        out.append(pts)
    return out


class CoverTests(unittest.TestCase):
    def test_cover_chunk(self):
        # positions of real covers in the game's level2
        self.assertEqual(gs.cover_chunk("base", 39.93, 29.71), (4, 4))
        self.assertEqual(gs.cover_chunk("base", 30.93, 2.71), (3, 0))
        self.assertEqual(gs.cover_chunk("vert", -0.57, 29.71), (0, 4))
        self.assertEqual(gs.cover_chunk("vert", 8.43, 2.71), (1, 0))
        self.assertEqual(gs.cover_chunk("horz", 3.93, -0.67), (0, 0))
        self.assertEqual(gs.cover_chunk("horz", 3.93, 6.08), (0, 1))

    def test_cover_visible(self):
        bought = {(2, 0), (2, 1)}
        self.assertFalse(gs.cover_visible("base", 2, 1, bought))
        self.assertTrue(gs.cover_visible("base", 1, 1, bought))
        self.assertFalse(gs.cover_visible("vert", 2, 1, bought))      # between (1, 1) and (2, 1): one side bought
        self.assertTrue(gs.cover_visible("vert", 1, 3, bought))
        self.assertFalse(gs.cover_visible("horz", 2, 1, bought))      # between (2, 0) and (2, 1)
        self.assertFalse(gs.cover_visible("horz", 2, 0, bought))      # the board's bottom edge of a bought chunk
        self.assertFalse(gs.cover_visible("corner", 3, 1, bought))
        self.assertTrue(gs.cover_visible("corner", 4, 4, bought))


class EffectTests(unittest.TestCase):
    def mmc(self, mode=0, scalar=1.0, lo=0.0, curve=(), min_curve=()):
        return {"mode": mode, "scalar": scalar, "min": lo, "curve": list(curve), "min_curve": list(min_curve)}

    def ps(self, **kw):
        g = {"rgb": [(0.0, (1.0, 1.0, 1.0)), (1.0, (1.0, 1.0, 1.0))], "a": [(0.0, 1.0), (1.0, 0.0)]}
        base = {"length": 5.0, "sim_speed": 1.0, "looping": True, "play": True, "scaling": 1,
                "life": self.mmc(3, 2.0, 1.0), "speed": self.mmc(0, 1.125), "size": self.mmc(0, 0.5625),
                "color": {"mode": 0, "min": (1, 1, 1, 1), "max": (0.5, 0.5, 0.5, 1.0), "gradient": g, "min_gradient": g},
                "max": 1000, "gravity": self.mmc(0, 0.0),
                "shape": {"on": True, "type": 4, "angle": 25.0, "radius": 1.125, "pos": (0, 0, 0), "rot": (0, 0, 0),
                          "scale": (1, 1, 1)},
                "emit": {"on": True, "rate": self.mmc(0, 10.0), "bursts": []},
                "size_life": None, "color_life": {"mode": 1, "gradient": g}, "sheet": None, "velocity": None}
        base.update(kw)
        return base

    def test_curve(self):
        keys = [(0.0, 0.0, 0.0, 1.0), (1.0, 1.0, 1.0, 0.0)]
        self.assertAlmostEqual(ge.curve_at(keys, 0.0), 0.0)
        self.assertAlmostEqual(ge.curve_at(keys, 0.5), 0.5)          # slopes of 1 at both ends: a straight line
        self.assertAlmostEqual(ge.curve_at(keys, 2.0), 1.0)          # clamped
        self.assertEqual(ge.mmc_range(self.mmc(3, 4.0, 2.0)), [2.0, 4.0])
        self.assertEqual(ge.mmc_range(self.mmc(1, 2.0, curve=[(0.0, 0.5, 0, 0), (1.0, 1.0, 0, 0)])), [1.0, 1.0])

    def test_effect_numbers(self):
        rend = {"enabled": True, "materials": [(0, 1)], "mode": 0}
        fx = ge.effect(self.ps(), rend, "SmokeParticle_albedo", False, [1, 2, 3], [0, 1, 0], 1.0, lambda v: v)
        self.assertEqual(fx["life"], [1.0, 2.0])
        self.assertEqual(fx["speed"], [1.0, 1.0])                    # 1.125 units a second = 1 tile
        self.assertEqual(fx["size"], [0.5, 0.5])
        self.assertEqual(fx["rate"], 10.0)
        self.assertEqual(fx["max"], 25)                              # rate x the longest life x 1.2, not the game's 1000
        self.assertEqual(fx["shape"]["radius"], 1.0)
        self.assertEqual(fx["color"], [0.5, 0.5, 0.5, 1.0])
        self.assertEqual([c[3] for c in fx["color_curve"]], [1.0, 0.75, 0.5, 0.25, 0.0])
        # what the page cannot play is left out: a one-shot (a game event), a mesh particle, nothing emitted
        self.assertIsNone(ge.effect(self.ps(looping=False), rend, "x", False, [0, 0, 0], [0, 1, 0], 1, lambda v: v))
        self.assertIsNone(ge.effect(self.ps(), dict(rend, mode=4), "x", False, [0, 0, 0], [0, 1, 0], 1, lambda v: v))
        off = self.ps(emit={"on": False, "rate": self.mmc(0, 10.0), "bursts": []})
        self.assertIsNone(ge.effect(off, rend, "x", False, [0, 0, 0], [0, 1, 0], 1, lambda v: v))
        # a texture sheet: the start frame stays a share of the frames (the page multiplies)
        sheet = {"x": 4, "y": 4, "row": -1, "cycles": 1.0, "start": [0.0, 0.4375], "over": self.mmc(1, 1.0, curve=[(0, 0, 1, 1), (1, 1, 1, 1)])}
        fx = ge.effect(self.ps(sheet=sheet), rend, "x", False, [0, 0, 0], [0, 1, 0], 1, lambda v: v)
        self.assertEqual(fx["sheet"]["start"], [0.0, 0.438])
        self.assertEqual(fx["sheet"]["over"][-1], 1.0)

    def test_odd_numbers(self):
        # what an odd file can hold: the effect is left out or read, never an error the readers do not catch
        rend = {"enabled": True, "materials": [(0, 1)], "mode": 0}
        for bad in (float("nan"), float("inf")):
            ps = self.ps(emit={"on": True, "rate": self.mmc(0, bad), "bursts": []}, life=self.mmc(0, bad))
            try:
                ge.effect(ps, rend, "x", False, [0, 0, 0], [0, 1, 0], 1, lambda v: v)
            except (ValueError, OverflowError, ZeroDivisionError):
                pass
        # a NaN that gets through to the numbers the page plays: the effect is left out, not written into the JSON
        for field in ("speed", "size", "gravity"):
            ps = self.ps(**{field: self.mmc(0, float("nan"))})
            self.assertIsNone(ge.effect(ps, rend, "x", False, [0, 0, 0], [0, 1, 0], 1, lambda v: v), field)

    def test_particle_material(self):
        def mat(name, floats=None, colors=None):
            return {"name": name, "tex": {}, "floats": floats or {}, "colors": colors or {}}
        # an HDR tint glows: additive, scaled back to 1; Unity's default particle is the page's own soft dot
        name, tex, add, tint = ge.particle_material(mat("Snow particle 1", {"_SrcBlend": 1.0, "_DstBlend": 0.0},
                                                        {"_Color": (21.36, 2.27, 0.0, 1.0)}), lambda m: "Default-Particle")
        self.assertEqual((name, tex, add), ("Snow particle 1", None, True))
        self.assertAlmostEqual(tint[0], 1.0)
        _n, tex, add, tint = ge.particle_material(mat("ElevatorSmoke", {"_SrcBlend": 5.0, "_DstBlend": 10.0}),
                                                  lambda m: "SmokeParticle_albedo")
        self.assertEqual((tex, add, tint), ("SmokeParticle_albedo", False, None))
        self.assertTrue(ge.particle_material(mat("Glow", {"_SrcBlend": 1.0, "_DstBlend": 1.0}), lambda m: None)[2])


if __name__ == "__main__":
    unittest.main()
