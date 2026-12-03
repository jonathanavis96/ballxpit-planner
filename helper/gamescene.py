"""The town's surroundings as the game draws them: the ground, the ruins and cliffs round the pit, the elevator and the
covers over chunks not bought yet, read from the game's town scene (level2) in the player's own install.

GET /api/assets/scene.glb   binary glTF in the page's frame (one unit per tile, x = tile x, y = up, z = -tile y, the
                            cell (x, y) spans [x, x + 1] by [-(y + 1), -y]); the root mesh is everything always drawn;
                            child nodes "cover:<kind>:<i>,<j>" are the chunk covers, which the page shows or hides by
                            the chunks the player has bought (kind base, vert, horz or corner; see cover_visible).

Most of the scene is static-batched: Unity has already merged its meshes into "Combined Mesh (root: scene)" meshes in
world space, and each renderer names its own sub-meshes of one (m_StaticBatchInfo), one per material. Those are taken
as they are; the few renderers that are not batched are moved by their transforms. Only the village atlas materials
are drawn (as gamemodels.MATERIAL_OK); fog planes, UI and the board's colliders are left out.

Chunk covers (BaseGridMgr.RefreshChunkCovers, read from the game's code): a chunk's base cover is shown while the chunk
is not bought; the cover on an edge between two chunks (or the board's edge) only while no chunk beside it is bought.
"""
import math
import re
import struct

from .gameart import ArtError
from .gamemodels import (CLS_GAMEOBJECT, CLS_MESH, CLS_MESHFILTER, CLS_MESHRENDERER, CLS_MATERIAL, CLS_TRANSFORM,
                         IDENTITY, MATERIAL_OK, TILE, BuiltinRef, mul, normal_matrix, read_gameobject,
                         read_material, read_mesh, read_meshfilter, read_meshrenderer, read_transform, texture_of, trs,
                         triangles, vertex_attrs, CH_NORMAL, CH_POS, CH_UV0, apply)
from .gameeffects import find_effect
from .gamefiles import Busy

from .gamemodels import SCENE_FILE  # noqa: E402  (the town scene)
SCENE_VERTS = 600_000          # the whole scene, all parts together


class SceneTooLarge(ArtError):
    """Past SCENE_VERTS or the node limit: no scene at all (the page keeps its own ground), not one odd mesh to
    skip and go on."""
# roots of the town scene that draw nothing of the town (managers, UI, the camera, the aiming preview)
SKIP_ROOTS = {"Mgr", "MgrPersistent", "UI", "Player", "Main Camera", "GlobalLight", "BasePointer", "BallPreview"}
COVER = re.compile(r"^Chunk_(Base|Vertical|Horizontal|Corner)_Cover_Placed(_\d+)?$")
COVER_KIND = {"Base": "base", "Vertical": "vert", "Horizontal": "horz", "Corner": "corner"}
CHUNK_W, CHUNK_H = 8 * TILE, 6 * TILE     # world units: a chunk is 8 x 6 tiles
EDGE_X, EDGE_Y = -0.57, -0.67             # world x of chunk 0's left edge cover, y of row 0's bottom edge cover
CHUNKS = 5                                # the board is 5 x 5 chunks
# What the page's camera can see of the scene (view frame, tiles): the board is 40 x 30 tiles; the cliffs and woods
# reach much further (the scene is 250 tiles across) but past this the fog hides them.
CROP = (-40.0, 80.0, -75.0, 40.0)         # x0, x1, z0, z1 (z = -tile y)
MAX_SCENE_EFFECTS = 40


def to_scene(v):
    """Unity world -> the page's frame: tile units, cell (x, y) centred on (x + 0.5, -(y + 0.5)), height up."""
    return (v[0] / TILE + 0.5, -v[2] / TILE, -(v[1] / TILE + 0.5))


def to_scene_dir(v):
    x, y, z = v[0], -v[2], -v[1]
    n = math.sqrt(x * x + y * y + z * z) or 1.0
    return (x / n, y / n, z / n)


def cover_chunk(kind, wx, wy):
    """(i, j) of a cover from its world position: a base cover sits mid-chunk, an edge cover on the left (vert) or
    bottom (horz) edge of chunk (i, j), a corner cover on its bottom-left corner."""
    fx = (wx - EDGE_X) / CHUNK_W
    fy = (wy - EDGE_Y) / CHUNK_H
    i = round(fx - 0.5) if kind in ("base", "horz") else round(fx)
    j = round(fy - 0.5) if kind in ("base", "vert") else round(fy)
    return i, j


def cover_visible(kind, i, j, bought):
    """Whether the game shows this cover with these chunks bought ({(i, j)}; the start chunk counts as bought)."""
    def b(a, c):
        return (a, c) in bought
    if kind == "base":
        return not b(i, j)
    if kind == "vert":       # between (i - 1, j) and (i, j)
        return not b(i - 1, j) and not b(i, j)
    if kind == "horz":       # between (i, j - 1) and (i, j)
        return not b(i, j - 1) and not b(i, j)
    return not (b(i - 1, j - 1) or b(i, j - 1) or b(i - 1, j) or b(i, j))


def build_scene(inst, textures):
    """GLB parts of the town scene: (env parts, cover nodes, info). `textures`: name -> (file, pid), filled in."""
    sf = inst.file(SCENE_FILE)
    trs_ = {}
    for pid in sf.of_class(CLS_TRANSFORM):
        try:
            trs_[pid] = read_transform(sf.read(pid, 1 << 20))
        except (ArtError, ValueError):
            continue
    roots = [pid for pid, t in trs_.items() if t["father"][1] == 0]
    meshes = {}          # (file path, pid) -> (mesh, attrs)
    materials = {}       # (file path, pid) -> (name, texture) or None
    env = {}             # material -> part
    covers = {}          # node name -> {material -> part}
    info = {"skipped": set(), "verts": 0, "renderers": 0, "covers": 0}
    effects, fx_mats = [], {}
    stack = []
    for pid in roots:
        g = read_gameobject(sf.read(trs_[pid]["go"][1], 1 << 20))
        if g["name"] in SKIP_ROOTS or not g["active"]:
            continue
        stack.append((pid, IDENTITY, None))
    nodes = 0
    while stack:
        pid, parent_m, cover = stack.pop()
        nodes += 1
        if nodes > 200_000:
            raise SceneTooLarge("scene too large")
        t = trs_[pid]
        gref = inst.resolve(sf, t["go"])
        if gref is None:
            continue
        g = read_gameobject(inst.read(gref[0], gref[1], CLS_GAMEOBJECT, 1 << 20))
        if not g["active"]:
            continue
        m = mul(parent_m, trs(t["pos"], t["rot"], t["scale"]))
        cm = COVER.match(g["name"])
        if cm:
            kind = COVER_KIND[cm.group(1)]
            i, j = cover_chunk(kind, m[3], m[7])
            cover = f"cover:{kind}:{i},{j}"
        try:
            _scene_renderer(inst, gref[0], g, m, env if cover is None else covers.setdefault(cover, {}), meshes,
                            materials, textures, info)
        except SceneTooLarge:
            raise                                               # the cap: no more parts, not one odd mesh
        except Busy:
            raise                                               # the game PC stopped answering: not an odd mesh
        except (ArtError, struct.error, ValueError, IndexError) as e:
            info["skipped"].add(f"({g['name']}: {e})"[:120])   # one odd mesh: the rest of the scene still draws
        if cover is None and len(effects) < MAX_SCENE_EFFECTS:
            try:
                fx = find_effect(inst, gref[0], g, m, t["scale"][0], to_scene, to_scene_dir, fx_mats,
                                 lambda f, mat: texture_of(inst, f, mat, textures))
            except Busy:
                raise
            except (ArtError, struct.error, ValueError, OverflowError, ZeroDivisionError):
                fx = None
            if fx is not None and CROP[0] <= fx["pos"][0] <= CROP[1] and CROP[2] <= fx["pos"][2] <= CROP[3]:
                effects.append(fx)
        for ch in t["children"]:
            if ch[0] == 0 and ch[1] in trs_:
                stack.append((ch[1], m, cover))
    info["covers"] = len(covers)
    info["effects"] = effects
    info["skipped"] = sorted(info["skipped"])
    nodes_out = [{"name": k, "parts": list(v.values()), "extras": {"cover": k.split(":", 1)[1]}}
                 for k, v in sorted(covers.items())]
    return list(env.values()), nodes_out, info


def _scene_renderer(inst, sf, g, m, parts, meshes, materials, textures, info):
    mesh_ref, rend, rsf = None, None, None
    for ptr in g["components"]:
        ref = inst.resolve(sf, ptr)
        if not ref or ref[1] not in ref[0].objects:
            continue
        cls = ref[0].objects[ref[1]][0]
        if cls == CLS_MESHFILTER:
            try:
                mesh_ref = inst.resolve(ref[0], read_meshfilter(ref[0].read(ref[1], 1 << 16)))
            except BuiltinRef:
                info["skipped"].add("(built-in mesh)")
                return
        elif cls == CLS_MESHRENDERER:
            rend, rsf = read_meshrenderer(ref[0].read(ref[1], 1 << 20)), ref[0]
    if not mesh_ref or not rend or not rend["enabled"] or not rend["materials"]:
        return
    key = (mesh_ref[0].path, mesh_ref[1])
    if key not in meshes:
        mesh = read_mesh(inst.read(mesh_ref[0], mesh_ref[1], CLS_MESH, 256 << 20))
        if mesh["compression"]:
            raise ArtError("compressed mesh")
        vdata = mesh["vdata"]
        if not vdata:
            off, size, path = mesh["stream"]
            if not size or not path:
                raise ArtError("mesh has no vertex data")
            vdata = inst.stream(mesh_ref[0], off, size, path)
        meshes[key] = (mesh, vertex_attrs(mesh, vdata, max_verts=SCENE_VERTS))
    mesh, attrs = meshes[key]
    first, count = rend["batch"]
    batched = count > 0
    subs = mesh["subs"][first:first + count] if batched else mesh["subs"]
    if batched and first + count > len(mesh["subs"]):
        raise ArtError("static batch out of range")
    # a batched mesh is already in world space; any other is moved by its transform
    mm = IDENTITY if batched else m
    nm = normal_matrix(mm)
    flip = (mm[0] * (mm[5] * mm[10] - mm[6] * mm[9]) - mm[1] * (mm[4] * mm[10] - mm[6] * mm[8])
            + mm[2] * (mm[4] * mm[9] - mm[5] * mm[8])) < 0
    info["renderers"] += 1
    pos, nrm, uv = attrs[CH_POS], attrs.get(CH_NORMAL), attrs.get(CH_UV0)
    x0, x1, z0, z1 = CROP
    for k, sm in enumerate(subs):
        mat = _material(inst, rsf, rend["materials"][min(k, len(rend["materials"]) - 1)], materials, textures)
        if mat is None or not MATERIAL_OK.match(mat[0]):
            info["skipped"].add(mat[0] if mat else "(built-in material)")
            continue
        tris = triangles(mesh, [sm])
        if not tris:
            continue
        part = parts.setdefault(mat[0], {"material": mat[0], "texture": mat[1], "pos": [], "nrm": [], "uv": [],
                                         "tri": []})
        remap = {}
        for tri in tris:
            vs = []
            for a in tri:
                vs.append(remap.get(a))
            if None in vs:
                pts = [to_scene(apply(mm, pos[a][:3])) for a in tri]
                # outside only when the whole triangle is past one side (a big ground triangle can span the town)
                if (max(p[0] for p in pts) < x0 or min(p[0] for p in pts) > x1
                        or max(p[2] for p in pts) < z0 or min(p[2] for p in pts) > z1):
                    continue
                for n_, a in enumerate(tri):
                    if vs[n_] is None:
                        idx = len(part["pos"])
                        part["pos"].append(pts[n_])
                        part["nrm"].append(to_scene_dir(apply(nm, nrm[a][:3], 0.0)) if nrm else (0.0, 1.0, 0.0))
                        part["uv"].append((uv[a][0], 1.0 - uv[a][1]) if uv else (0.0, 0.0))
                        remap[a] = vs[n_] = idx
            # Unity's front faces wind clockwise; glTF's counter-clockwise; the frame change mirrors once more
            part["tri"].append((vs[0], vs[1], vs[2]) if flip else (vs[0], vs[2], vs[1]))
        info["verts"] += len(remap)
        if info["verts"] > SCENE_VERTS:
            raise SceneTooLarge("scene too large")


def _material(inst, sf, ptr, cache, textures):
    try:
        ref = inst.resolve(sf, ptr)
    except BuiltinRef:
        return None
    if not ref:
        return None
    k = (ref[0].path, ref[1])
    if k not in cache:
        mat = read_material(inst.read(ref[0], ref[1], CLS_MATERIAL, 1 << 20))
        cache[k] = (mat["name"], texture_of(inst, ref[0], mat, textures))
    return cache[k]
