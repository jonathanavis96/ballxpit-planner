"""The game's own 3D building models, read from the player's install on this PC and served only to the paired page.

GET /api/assets                     what there is: {"available", "reason", "unity", "buildings": {type: {...}},
                                    "textures": [name]}
GET /api/assets/model/<type>.glb    one building as binary glTF (?lvl=N: the upgrade level as the game shows it, 1-5;
                                    for a resource tile its growth stage, 0 harvested to 3 full)
GET /api/assets/texture/<name>.png  a texture the models name (material extras.texture), as a PNG

BALL x PIT draws its town with real meshes: every building is a prefab `Building_<Name>` in sharedassets1.assets, a
"Building" mesh (Building_<Name>_0N, one per upgrade level) on a "Platform" mesh, sometimes with moving parts in
level groups (<Name>_0N/Wheel_01), all textured from one 1024 x 1024 atlas (T_Village_Misc_Master, in
resources.assets). Nothing is bundled with the helper or the site and nothing is uploaded: the helper reads the
game's files read-only when the page first asks, converts each model to glTF in memory, and keeps the results in
its own folder (cache/models/<install key>/) so the next start answers at once. A new game version (other file sizes
or times) gets a new key.

Only the standard library is used, like gameart.py: the parts of Unity's serialized-file format needed here are read
by hand for the layouts Unity 6000.0 writes (the game is 6000.0.62f1, no type trees). Every object is checked as it
is read (sizes, counts, references); a building whose objects do not add up is left out and the page draws its own
model for it. tools/unity_parity.py compares this reader with UnityPy on a local copy of the install.

Frames: Unity is left-handed, Y up, and the game's town lies in the XY plane (one tile = 1.125 units, the camera
looks along +Z, so a building's height grows towards -Z). The glTF is right-handed, Y up, one unit = one tile, with
the building's footprint centre at the origin in the layout of rotation 0: x = tile x, y = up, z = -tile y. The page
puts it at the footprint centre and turns it by the building's rotation.
"""
import glob
import hashlib
import json
import math
import os
import re
import struct
import threading

from .config import HOME_DIR, ROOT
from .gameart import (ArtError, SerializedFile, TEX_VARIANTS, find_data_dir, norm, orient, png, read_texture,
                      region)

CLS_GAMEOBJECT = 1
CLS_TRANSFORM = 4
CLS_MATERIAL = 21
CLS_MESHRENDERER = 23
CLS_TEXTURE2D = 28
CLS_MESHFILTER = 33
CLS_MESH = 43

TILE = 1.125            # world units per tile (web/engine/src/decode.ts TILE)
FORMAT = 3              # bump when the GLB output changes: old caches are not reused
MAX_VERTS = 200_000     # per model, all parts together
LEVELS = range(0, 6)     # upgrade levels 1-5; resource tiles use 0-3 for their growth stages (_00 harvested)

# VertexFormat (2019+): bytes per component
VFMT = {0: ("f", 4), 1: ("e", 2), 2: ("B", 1), 3: ("b", 1), 4: ("H", 2), 5: ("h", 2), 6: ("B", 1), 7: ("b", 1),
        8: ("H", 2), 9: ("h", 2), 10: ("I", 4), 11: ("i", 4)}
CH_POS, CH_NORMAL, CH_TANGENT, CH_COLOR, CH_UV0 = 0, 1, 2, 3, 4

# materials drawn as the building: the village atlas ones. Fire, smoke, god rays, water and the ground decals
# (PlatformSorroundings, a world-space shader) are effects the page does not try to copy.
MATERIAL_OK = re.compile(r"^M_Village", re.I)
LEVEL_NODE = re.compile(r"_0?(\d)$")
LEVEL_MESH = re.compile(r"^(.*)_0(\d)$")


# ---------------------------------------------------------------- objects


def read_gameobject(r):
    comps = [r.pptr() for _ in range(r.count(4096))]
    r.u32()                     # m_Layer
    name = r.string()
    r.unpack("H")               # m_Tag
    active = bool(r.u8())
    return {"components": comps, "name": name, "active": active}


def read_transform(r):
    go = r.pptr()
    q = r.unpack("4f")
    p = r.unpack("3f")
    s = r.unpack("3f")
    children = [r.pptr() for _ in range(r.count(65536))]
    father = r.pptr()
    for v in q + p + s:
        if not math.isfinite(v):
            raise ArtError("transform is not finite")
    return {"go": go, "rot": q, "pos": p, "scale": s, "children": children, "father": father}


def read_meshfilter(r):
    r.pptr()
    return r.pptr()


def read_meshrenderer(r):
    """Unity 6000.0 Renderer: 13 flag bytes, then the lightmap fields, then m_Materials."""
    r.pptr()                    # m_GameObject
    flags = r.take(13)
    r.align()
    r.u32()                     # m_RenderingLayerMask
    r.i32()                     # m_RendererPriority
    r.unpack("HH")              # lightmap indices
    r.unpack("8f")              # lightmap tiling offsets
    mats = [r.pptr() for _ in range(r.count(256))]
    return {"enabled": bool(flags[0]), "materials": mats}


def read_material(r):
    name = r.string()
    r.pptr()                    # m_Shader
    for _ in range(r.count(4096)):
        r.string()              # m_ValidKeywords
    for _ in range(r.count(4096)):
        r.string()              # m_InvalidKeywords
    r.u32()                     # m_LightmapFlags
    r.take(2)                   # m_EnableInstancingVariants, m_DoubleSidedGI
    r.align()
    r.i32()                     # m_CustomRenderQueue
    for _ in range(r.count(4096)):
        r.string(), r.string()  # stringTagMap
    for _ in range(r.count(4096)):
        r.string()              # disabledShaderPasses
    tex = {}
    for _ in range(r.count(4096)):
        k = r.string()
        ptr = r.pptr()
        scale, offset = r.unpack("2f"), r.unpack("2f")
        tex[k] = {"ptr": ptr, "scale": scale, "offset": offset}
    for _ in range(r.count(4096)):
        r.string(), r.i32()     # m_Ints
    floats = {}
    for _ in range(r.count(4096)):
        k = r.string()
        floats[k] = r.f32()
    colors = {}
    for _ in range(r.count(4096)):
        k = r.string()
        colors[k] = r.unpack("4f")
    return {"name": name, "tex": tex, "floats": floats, "colors": colors}


def _skip_bytes(r, limit=256 << 20):
    r.take(r.count(limit))
    r.align()


def _skip_packed(r, ranged):
    r.u32()
    if ranged:
        r.unpack("2f")
    _skip_bytes(r)
    r.u8()
    r.align()


def read_mesh(r):
    """Mesh (Unity 2022.2 / 6000.0 layout): sub-meshes, index buffer, vertex channels and data (inline or streamed)."""
    name = r.string()
    subs = []
    for _ in range(r.count(4096)):
        first_byte, index_count, topology, base_vertex, first_vertex, vertex_count = r.unpack("IIiIII")
        r.unpack("6f")          # localAABB
        subs.append({"first_byte": first_byte, "count": index_count, "topology": topology, "base": base_vertex})
    # m_Shapes
    r.take(40 * r.count(1 << 22))
    for _ in range(r.count(1 << 16)):
        r.unpack("II")
        r.take(2)
        r.align()
    for _ in range(r.count(1 << 16)):
        r.string()
        r.unpack("Iii")
    r.take(4 * r.count(1 << 20))
    r.take(64 * r.count(1 << 16))       # m_BindPose
    r.take(4 * r.count(1 << 16))        # m_BoneNameHashes
    r.u32()                             # m_RootBoneNameHash
    r.take(24 * r.count(1 << 16))       # m_BonesAABB
    r.take(4 * r.count(1 << 24))        # m_VariableBoneCountWeights
    compression = r.u8()
    r.take(3)
    r.align()
    index_format = r.i32()
    index = r.take(r.count(256 << 20))
    r.align()
    vcount = r.u32()
    channels = [tuple(r.take(4)) for _ in range(r.count(32))]   # stream, offset, format, dimension
    vdata = r.take(r.count(256 << 20))
    r.align()
    # m_CompressedMesh
    for ranged in (True, True, True, True, False, False, False, True, False, False):
        _skip_packed(r, ranged)
    r.u32()                             # m_UVInfo
    r.unpack("6f")                      # m_LocalAABB
    r.unpack("ii")                      # m_MeshUsageFlags, m_CookingOptions
    _skip_bytes(r)                      # m_BakedConvexCollisionMesh
    _skip_bytes(r)                      # m_BakedTriangleCollisionMesh
    r.unpack("2f")                      # m_MeshMetrics
    off, size = r.u64(), r.u32()
    path = r.string()
    if index_format not in (0, 1):
        raise ArtError("mesh index format")
    if not 0 < vcount <= MAX_VERTS:
        raise ArtError("mesh vertex count")
    return {"name": name, "subs": subs, "compression": compression, "index_format": index_format, "index": index,
            "vcount": vcount, "channels": channels, "vdata": vdata, "stream": (off, size, path)}


def vertex_attrs(mesh, vdata):
    """{channel: list of tuples} for position, normal, colour and uv0 (the streams laid out as Unity 2019+ does)."""
    n = mesh["vcount"]
    chans = mesh["channels"]
    streams = {}
    for s, off, fmt, dim in chans:
        dim &= 0xF
        if dim:
            if fmt not in VFMT:
                raise ArtError(f"vertex format {fmt}")
            streams[s] = streams.get(s, 0) + VFMT[fmt][1] * dim
    starts, pos = {}, 0
    for s in sorted(streams):
        starts[s] = pos
        pos += streams[s] * n
        pos = (pos + 15) & ~15
    if pos > len(vdata) + 15 or (streams and starts[max(streams)] + streams[max(streams)] * n > len(vdata)):
        raise ArtError("vertex data too short")
    out = {}
    for ch in (CH_POS, CH_NORMAL, CH_COLOR, CH_UV0):
        if ch >= len(chans):
            continue
        s, off, fmt, dim = chans[ch]
        dim &= 0xF
        if not dim:
            continue
        code, size = VFMT[fmt]
        stride = streams[s]
        f = struct.Struct("<" + code * dim)
        base = starts[s] + off
        vals = [f.unpack_from(vdata, base + i * stride) for i in range(n)]
        if fmt in (2, 4):           # unorm
            m = 255.0 if fmt == 2 else 65535.0
            vals = [tuple(v / m for v in t) for t in vals]
        elif fmt in (3, 5):         # snorm
            m = 127.0 if fmt == 3 else 32767.0
            vals = [tuple(max(-1.0, v / m) for v in t) for t in vals]
        out[ch] = vals
    if CH_POS not in out or len(out[CH_POS][0]) < 3:
        raise ArtError("mesh has no positions")
    return out


def triangles(mesh):
    """Triangle index triples (sub-mesh by sub-mesh, base vertex added). Topology 0 (triangles) only."""
    fmt = "H" if mesh["index_format"] == 0 else "I"
    size = 2 if fmt == "H" else 4
    buf, out = mesh["index"], []
    for sm in mesh["subs"]:
        if sm["topology"] != 0:
            continue
        start, count = sm["first_byte"], sm["count"]
        if start + count * size > len(buf) or count % 3:
            raise ArtError("index buffer too short")
        idx = struct.unpack_from(f"<{count}{fmt}", buf, start)
        b = sm["base"]
        out.extend((idx[i] + b, idx[i + 1] + b, idx[i + 2] + b) for i in range(0, count, 3))
    for t in out:
        if max(t) >= mesh["vcount"]:
            raise ArtError("index out of range")
    return out


# ---------------------------------------------------------------- matrices (row-major 4 x 4 as 16 floats)


def trs(pos, q, s):
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    r = [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w),
         2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w),
         2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]
    return [r[0] * s[0], r[1] * s[1], r[2] * s[2], pos[0],
            r[3] * s[0], r[4] * s[1], r[5] * s[2], pos[1],
            r[6] * s[0], r[7] * s[1], r[8] * s[2], pos[2],
            0.0, 0.0, 0.0, 1.0]


def mul(a, b):
    return [sum(a[i * 4 + k] * b[k * 4 + j] for k in range(4)) for i in range(4) for j in range(4)]


IDENTITY = trs((0, 0, 0), (0, 0, 0, 1), (1, 1, 1))


def apply(m, v, w=1.0):
    return (m[0] * v[0] + m[1] * v[1] + m[2] * v[2] + m[3] * w,
            m[4] * v[0] + m[5] * v[1] + m[6] * v[2] + m[7] * w,
            m[8] * v[0] + m[9] * v[1] + m[10] * v[2] + m[11] * w)


def normal_matrix(m):
    """Inverse transpose of the 3 x 3 part (as a 4 x 4 with no translation)."""
    a, b, c, d, e, f, g, h, i = m[0], m[1], m[2], m[4], m[5], m[6], m[8], m[9], m[10]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-12:
        return m
    inv = [(e * i - f * h), -(b * i - c * h), (b * f - c * e),
           -(d * i - f * g), (a * i - c * g), -(a * f - c * d),
           (d * h - e * g), -(a * h - b * g), (a * e - b * d)]
    inv = [v / det for v in inv]
    return [inv[0], inv[3], inv[6], 0, inv[1], inv[4], inv[7], 0, inv[2], inv[5], inv[8], 0, 0, 0, 0, 1]


def to_view(v):
    """Unity world (left-handed, town in XY, height towards -Z, 1.125 per tile) -> glTF (right-handed, Y up, tiles)."""
    return (v[0] / TILE, -v[2] / TILE, -v[1] / TILE)


def to_view_dir(v):
    x, y, z = v[0], -v[2], -v[1]
    n = math.sqrt(x * x + y * y + z * z) or 1.0
    return (x / n, y / n, z / n)


# ---------------------------------------------------------------- glTF


def glb(parts, extras=None):
    """parts: [{material, texture, pos, nrm, uv, col, tri}] in the view frame -> GLB bytes. One mesh, one primitive per
    part (material); no images: each material names its texture in extras.texture (GET /api/assets/texture/<name>)."""
    bin_ = bytearray()
    views, accessors, prims, materials = [], [], [], []

    def add(data, target=None):
        while len(bin_) % 4:
            bin_.append(0)
        views.append({"buffer": 0, "byteOffset": len(bin_), "byteLength": len(data), **({"target": target} if target else {})})
        bin_.extend(data)
        return len(views) - 1

    def acc(view, ctype, count, typ, **kw):
        accessors.append({"bufferView": view, "componentType": ctype, "count": count, "type": typ, **kw})
        return len(accessors) - 1

    for p in parts:
        n = len(p["pos"])
        attrs = {}
        flat = [c for v in p["pos"] for c in v]
        mins = [min(flat[i::3]) for i in range(3)]
        maxs = [max(flat[i::3]) for i in range(3)]
        attrs["POSITION"] = acc(add(struct.pack(f"<{3 * n}f", *flat), 34962), 5126, n, "VEC3", min=mins, max=maxs)
        if p.get("nrm"):
            attrs["NORMAL"] = acc(add(struct.pack(f"<{3 * n}f", *[c for v in p["nrm"] for c in v]), 34962), 5126, n,
                                  "VEC3")
        if p.get("uv"):
            attrs["TEXCOORD_0"] = acc(add(struct.pack(f"<{2 * n}f", *[c for v in p["uv"] for c in v]), 34962), 5126, n,
                                      "VEC2")
        if p.get("col"):
            cb = bytes(max(0, min(255, int(round(c * 255)))) for v in p["col"] for c in (tuple(v) + (1.0,) * 4)[:4])
            attrs["COLOR_0"] = acc(add(cb, 34962), 5121, n, "VEC4", normalized=True)
        tri = [i for t in p["tri"] for i in t]
        if n <= 65535:
            iv = add(struct.pack(f"<{len(tri)}H", *tri), 34963)
            ia = acc(iv, 5123, len(tri), "SCALAR")
        else:
            iv = add(struct.pack(f"<{len(tri)}I", *tri), 34963)
            ia = acc(iv, 5125, len(tri), "SCALAR")
        materials.append({"name": p["material"], "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1],
                          "metallicFactor": 0, "roughnessFactor": 1}, "extras": {"texture": p.get("texture")}})
        prims.append({"attributes": attrs, "indices": ia, "material": len(materials) - 1, "mode": 4})
    doc = {"asset": {"version": "2.0", "generator": "ballxpit-helper (read from the player's own install)"},
           "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": (extras or {}).get("prefab", "")}],
           "meshes": [{"primitives": prims}], "materials": materials, "accessors": accessors, "bufferViews": views,
           "buffers": [{"byteLength": len(bin_)}], "extras": extras or {}}
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    while len(bin_) % 4:
        bin_.append(0)
    total = 12 + 8 + len(js) + 8 + len(bin_)
    return (struct.pack("<III", 0x46546C67, 2, total) + struct.pack("<II", len(js), 0x4E4F534A) + js
            + struct.pack("<II", len(bin_), 0x004E4942) + bytes(bin_))


def read_glb_json(data):
    """The JSON chunk of a GLB (for the tests and the parity tool)."""
    magic, _v, _n = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        raise ArtError("not a GLB")
    n, kind = struct.unpack_from("<II", data, 12)
    return json.loads(data[20:20 + n])


# ---------------------------------------------------------------- which prefab is whose

SKIP_PREFAB = re.compile(r"(harvested|depleted|chopped|pickup|pick up|scaffold)", re.I)
PREFAB_NAME = re.compile(r"^(building|trophy)_", re.I)

# Types whose prefab is named after neither the type, its slug nor its English name (prefab keys, see prefab_key).
# Names only: which of the game's own objects is which building.
ALIASES = {
    "kAlchemist": "alchemylab", "kArcheryRange": "shootingrange", "kCobbler": "streetbuilder", "kWheatField": "wheat",
    "kGraveyardIdol": "trophygraveyard", "kBattlefieldIdol": "trophysnowy", "kSavannaIdol": "trophysavanna",
    "kHellIdol": "trophyfirey", "kHeavenIdol": "trophyheavenly", "kShroomIdol": "trophyshroom",
    "kDesertIdol": "trophydesert", "kMoonIdol": "trophyvoid", "kSewersIdol": "trophysewers",
    "kAlleysIdol": "trophyalleys", "kCastleIdol": "trophycastle", "kSpireIdol": "trophyspire",
}


def prefab_key(name):
    """'Building_Wheelwright variant' -> 'wheelwright'; 'Building_Forest_02 Variant' -> 'forest02';
    'Trophy_Desert' -> 'trophydesert'."""
    n = re.sub(r"^building_", "", name, flags=re.I)
    n = re.sub(r"\s*variant(\s*\d+)?$", "", n, flags=re.I)
    return norm(n)


def type_keys(btype, info):
    keys = [ALIASES.get(btype, ""), norm(btype[1:] if btype.startswith("k") else btype)]
    slug = (info.get("slug") or "")
    if slug.startswith("bld_"):
        keys.append(norm(slug[4:]))
    if info.get("name"):
        keys.append(norm(info["name"]))
        keys.append(norm(re.sub(r"^floating\s+", "", info["name"], flags=re.I)))  # Floating Armory -> Armory
    return [k for k in dict.fromkeys(keys) if k]


def match_prefabs(buildings, prefabs):
    """{type: prefab name} by name: the prefab whose key equals one of the type's keys, else the one that starts with
    it (variants such as Forest_02 or Boulder_02 come after the plain one). `prefabs` is a list of names."""
    by_key = {}
    for p in sorted(prefabs, key=lambda s: (len(s), s)):
        if SKIP_PREFAB.search(p):
            continue
        by_key.setdefault(prefab_key(p), p)
    out = {}
    for t, info in buildings.items():
        keys = type_keys(t, info)
        hit = next((by_key[k] for k in keys if k in by_key), None)
        if hit is None:
            for k in keys:
                cands = sorted(pk for pk in by_key if pk.startswith(k) and re.fullmatch(r"\d*", pk[len(k):]))
                if cands:
                    hit = by_key[cands[0]]
                    break
        if hit:
            out[t] = hit
    return out


def load_buildings():
    with open(os.path.join(ROOT, "data", "buildings.json"), encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if v.get("in_game", True)}


# ---------------------------------------------------------------- the install


class BuiltinRef(ArtError):
    """A reference into Unity's own built-in resources (a stock quad or cube, the default material): not in the
    game's files, so that part is left out."""


class Install:
    """The game's data folder: serialized files opened on demand, objects resolved across files."""

    def __init__(self, data_dir):
        self.dir = data_dir
        self.files = {}
        self.lock = threading.Lock()

    def file(self, name):
        key = os.path.basename(name.replace("\\", "/"))
        with self.lock:
            sf = self.files.get(key)
            if sf is None:
                path = os.path.join(self.dir, key)
                if not os.path.isfile(path):
                    raise ArtError(f"{key} is not in the data folder")
                sf = self.files[key] = SerializedFile(path)
            return sf

    def resolve(self, sf, ptr):
        """(file, pathID) a PPtr points at, or None for a null reference."""
        fid, pid = ptr
        if pid == 0:
            return None
        if fid == 0:
            return sf, pid
        if not 0 < fid <= len(sf.externals):
            raise ArtError("reference to an unknown file")
        ext = sf.externals[fid - 1]
        if ext.startswith(("Library/", "Resources/unity_builtin")):
            raise BuiltinRef("reference into Unity's built-in resources")
        return self.file(ext), pid

    def read(self, sf, pid, cls, limit=64 << 20):
        if pid not in sf.objects:
            raise ArtError("reference to a missing object")
        if sf.objects[pid][0] != cls:
            raise ArtError(f"object is class {sf.objects[pid][0]}, expected {cls}")
        return sf.read(pid, limit)

    def stream(self, sf, off, size, path):
        p = os.path.join(os.path.dirname(sf.path), os.path.basename(path.replace("\\", "/")))
        if not os.path.isfile(p):
            raise ArtError("streamed data file missing")
        with open(p, "rb") as f:
            f.seek(off)
            data = f.read(size)
        if len(data) != size:
            raise ArtError("streamed data cut short")
        return data

    def key(self):
        """Changes when the install does: names, sizes and times of the files read."""
        h = hashlib.sha1(str(FORMAT).encode())
        for p in sorted(glob.glob(os.path.join(self.dir, "*.assets")) + glob.glob(os.path.join(self.dir, "*.resS"))):
            st = os.stat(p)
            h.update(f"{os.path.basename(p)}|{st.st_size}|{int(st.st_mtime)}".encode())
        return h.hexdigest()[:16]


class Models:
    """Scans the install once (on the first request), then builds each model on demand and keeps it."""

    def __init__(self, game, data_dir=None, buildings=None, cache_dir=None):
        self.game = game
        self.data_dir = data_dir
        self.buildings = buildings
        self.cache_root = cache_dir if cache_dir is not None else os.path.join(HOME_DIR, "cache", "models")
        self.lock = threading.Lock()
        self.inst = None
        self.index = None          # type -> {"prefab", "file", "pid"}
        self.meshes = {}           # mesh name -> (file, pid) for the level swap
        self.reason = None
        self.unity = None
        self.cache_dir = None
        self.memo = {}
        self.textures = {}         # name -> (file, pid)

    # --- scan
    def scan(self):
        with self.lock:
            if self.index is not None:
                return
            index, reason = {}, None
            try:
                blds = self.buildings if self.buildings is not None else load_buildings()
                d = self.data_dir or find_data_dir(self.game, self.game.cfg)
                self.data_dir = d
                self.inst = Install(d)
                roots = {}
                for path in sorted(glob.glob(os.path.join(d, "sharedassets*.assets"))):
                    try:
                        sf = self.inst.file(path)
                    except (ArtError, OSError, ValueError, struct.error):
                        continue
                    self.unity = self.unity or sf.unity
                    for pid in sf.of_class(CLS_MESH):
                        try:
                            self.meshes.setdefault(sf.read(pid, 1 << 16).string(), (sf, pid))
                        except (ArtError, struct.error):
                            continue
                    for pid in sf.of_class(CLS_GAMEOBJECT):
                        try:
                            go = read_gameobject(self.inst.read(sf, pid, CLS_GAMEOBJECT, 1 << 20))
                        except (ArtError, struct.error):
                            continue
                        if not PREFAB_NAME.match(go["name"]) or go["name"] in roots:
                            continue
                        # a prefab, or one nested in a group prefab (the resource tiles: Wheat/Building_Wheat
                        # Variant); a part inside a building is not named like one, and its own name is found first
                        # as the prefab itself
                        tr = self._transform_of(sf, go)
                        if tr is not None and _has_children_or_mesh(self.inst, sf, go, tr[2]):
                            roots[go["name"]] = (sf, pid)
                pick = match_prefabs(blds, list(roots))
                for t, name in pick.items():
                    sf, pid = roots[name]
                    index[t] = {"prefab": name, "file": sf, "pid": pid, "type": t}
                self.buildings = blds
                if not index:
                    reason = "no building models found in the game's files"
                else:
                    self.cache_dir = os.path.join(self.cache_root, self.inst.key())
            except ArtError as e:
                reason = str(e)
            except OSError as e:
                reason = f"could not read the game's files ({e.strerror or e})"
            self.index, self.reason = index, reason

    def _transform_of(self, sf, go):
        for ptr in go["components"]:
            ref = self.inst.resolve(sf, ptr)
            if ref and ref[1] in ref[0].objects and ref[0].objects[ref[1]][0] == CLS_TRANSFORM:
                return ref[0], ref[1], read_transform(ref[0].read(ref[1], 1 << 20))
        return None

    def manifest(self):
        self.scan()
        return {"available": bool(self.index), "reason": self.reason, "unity": self.unity, "format": FORMAT,
                "buildings": {t: {"prefab": v["prefab"]} for t, v in sorted(self.index.items())},
                "textures": sorted(self.textures)}

    # --- one model
    def model(self, btype, level=None):
        """GLB bytes of one building at an upgrade level (1-5, or a resource tile's stage 0-3; None: as the prefab
        is), or None."""
        self.scan()
        ent = self.index.get(btype)
        if not ent:
            return None
        lvl = level if level in LEVELS else None
        key = (btype, lvl)
        if key in self.memo:
            return self.memo[key]
        out = self._cached(btype, lvl)
        if out is None:
            try:
                out = self._build(ent, lvl)
            except (ArtError, OSError, ValueError, struct.error, KeyError, IndexError, ZeroDivisionError):
                out = None
            if out is not None:
                self._store(btype, lvl, out)
        self.memo[key] = out
        return out

    def _cache_path(self, btype, lvl):
        if not self.cache_dir:
            return None
        return os.path.join(self.cache_dir, f"{btype}-{'prefab' if lvl is None else lvl}.glb")   # stage 0 is a level too

    def _cached(self, btype, lvl):
        p = self._cache_path(btype, lvl)
        try:
            with open(p, "rb") as f:
                data = f.read()
            doc = read_glb_json(data)
            for m in doc.get("materials", []):
                t = (m.get("extras") or {}).get("texture")
                if t and t not in self.textures:
                    self._find_texture(t)
            return data
        except (OSError, TypeError, ArtError, ValueError, struct.error):
            return None

    def _store(self, btype, lvl, data):
        p = self._cache_path(btype, lvl)
        if not p:
            return
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, p)
        except OSError:
            pass  # a cache that cannot be written only costs time

    def _find_texture(self, name):
        """Cached models name their textures; find them again in the install (first time after a restart)."""
        for sf in list(self.inst.files.values()) + [self.inst.file("resources.assets")]:
            for pid in sf.of_class(CLS_TEXTURE2D):
                try:
                    if sf.read(pid, 1 << 16).string() == name:
                        self.textures[name] = (sf, pid)
                        return
                except (ArtError, struct.error):
                    continue

    def _build(self, ent, lvl):
        inst = self.inst
        sf = ent["file"]
        go = read_gameobject(inst.read(sf, ent["pid"], CLS_GAMEOBJECT, 1 << 20))
        root = self._transform_of(sf, go)
        if root is None:
            raise ArtError("prefab has no transform")
        parts = {}       # material name -> part
        skipped = []
        stack = [(root[0], root[2], IDENTITY, True)]
        nodes = 0
        while stack:
            tsf, tr, parent_m, is_root = stack.pop()
            nodes += 1
            if nodes > 2000:
                raise ArtError("prefab too large")
            m = parent_m if is_root else mul(parent_m, trs(tr["pos"], tr["rot"], tr["scale"]))
            gref = inst.resolve(tsf, tr["go"])
            g = read_gameobject(inst.read(gref[0], gref[1], CLS_GAMEOBJECT, 1 << 20))
            if not is_root:
                lm = LEVEL_NODE.search(g["name"]) if not g["name"].lower().startswith("building_") else None
                level_group = lm is not None and not _has_mesh(inst, gref[0], g)
                if level_group:
                    if lvl is not None and int(lm.group(1)) != lvl:
                        continue
                    if lvl is None and not g["active"]:
                        continue
                elif not g["active"]:
                    continue
            self._renderers(gref[0], g, m, lvl, parts, skipped)
            for ch in tr["children"]:
                cref = inst.resolve(tsf, ch)
                if cref:
                    stack.append((cref[0], read_transform(inst.read(cref[0], cref[1], CLS_TRANSFORM, 1 << 20)), m,
                                  False))
        if not parts:
            raise ArtError("no drawable parts")
        shift = align_to_footprint(list(parts.values()), (self.buildings or {}).get(ent.get("type")) or {})
        return glb(list(parts.values()), {"prefab": ent["prefab"], "level": lvl, "skipped": sorted(set(skipped)),
                                          "shift": shift})

    def _renderers(self, sf, g, m, lvl, parts, skipped):
        inst = self.inst
        mesh_ref, mats = None, None
        for ptr in g["components"]:
            ref = inst.resolve(sf, ptr)
            if not ref or ref[1] not in ref[0].objects:
                continue
            cls = ref[0].objects[ref[1]][0]
            if cls == CLS_MESHFILTER:
                try:
                    mesh_ref = inst.resolve(ref[0], read_meshfilter(ref[0].read(ref[1], 1 << 16)))
                except BuiltinRef:
                    skipped.append("(built-in mesh)")
                    return
            elif cls == CLS_MESHRENDERER:
                rend = read_meshrenderer(ref[0].read(ref[1], 1 << 20))
                if not rend["enabled"]:
                    return
                mats = [(ref[0], p) for p in rend["materials"]]
        if not mesh_ref or not mats:
            return
        mesh = read_mesh(inst.read(mesh_ref[0], mesh_ref[1], CLS_MESH))
        if lvl is not None:
            mm = LEVEL_MESH.match(mesh["name"])
            if mm and int(mm.group(2)) != lvl:
                alt = self.meshes.get(f"{mm.group(1)}_0{lvl}")
                if alt:
                    mesh = read_mesh(inst.read(alt[0], alt[1], CLS_MESH))
                    mesh_ref = alt
        if mesh["compression"]:
            raise ArtError("compressed mesh")
        vdata = mesh["vdata"]
        if not vdata:
            off, size, path = mesh["stream"]
            if not size or not path:
                raise ArtError("mesh has no vertex data")
            vdata = inst.stream(mesh_ref[0], off, size, path)
        attrs = vertex_attrs(mesh, vdata)
        tris = triangles(mesh)
        if not tris:
            return
        msf, mptr = mats[0]
        try:
            mref = inst.resolve(msf, mptr)
        except BuiltinRef:
            mref = None
        if not mref:
            skipped.append("(built-in material)")
            return
        mat = read_material(inst.read(mref[0], mref[1], CLS_MATERIAL, 1 << 20))
        if not MATERIAL_OK.match(mat["name"]):
            skipped.append(mat["name"])
            return
        tex_name = self._texture_of(mref[0], mat)
        nm = normal_matrix(m)
        flip = (m[0] * (m[5] * m[10] - m[6] * m[9]) - m[1] * (m[4] * m[10] - m[6] * m[8])
                + m[2] * (m[4] * m[9] - m[5] * m[8])) < 0
        part = parts.setdefault(mat["name"], {"material": mat["name"], "texture": tex_name, "pos": [], "nrm": [],
                                              "uv": [], "col": [], "tri": []})
        base = len(part["pos"])
        if base + mesh["vcount"] > MAX_VERTS:
            raise ArtError("model too large")
        pos = attrs[CH_POS]
        nrm = attrs.get(CH_NORMAL)
        uv = attrs.get(CH_UV0)
        col = attrs.get(CH_COLOR)
        part["pos"].extend(to_view(apply(m, p[:3])) for p in pos)
        part["nrm"].extend(to_view_dir(apply(nm, v[:3], 0.0)) for v in nrm) if nrm else \
            part["nrm"].extend((0.0, 1.0, 0.0) for _ in pos)
        part["uv"].extend((t[0], 1.0 - t[1]) for t in uv) if uv else part["uv"].extend((0.0, 0.0) for _ in pos)
        part["col"].extend(tuple(c) for c in col) if col else part["col"].extend((1.0, 1.0, 1.0, 1.0) for _ in pos)
        # Unity's front faces wind clockwise; glTF's counter-clockwise. A mirroring transform swaps them back.
        for a, b, c in tris:
            part["tri"].append((base + a, base + b, base + c) if flip else (base + a, base + c, base + b))

    def _texture_of(self, sf, mat):
        for k in ("_Albedo", "_MainTex", "_BaseMap", "_BaseColorMap"):
            t = mat["tex"].get(k)
            if not t:
                continue
            ref = self.inst.resolve(sf, t["ptr"])
            if not ref or ref[0].objects.get(ref[1], (None,))[0] != CLS_TEXTURE2D:
                continue
            name = ref[0].read(ref[1], 1 << 16).string()
            self.textures.setdefault(name, ref)
            return name
        return None

    # --- textures
    def texture(self, name):
        """PNG bytes of a texture a model names, or None."""
        self.scan()
        key = ("tex", name)
        if key in self.memo:
            return self.memo[key]
        out = None
        p = os.path.join(self.cache_dir, "tex-" + re.sub(r"[^A-Za-z0-9_.-]", "_", name) + ".png") if self.cache_dir else None
        if p and os.path.isfile(p):
            with open(p, "rb") as f:
                out = f.read()
        ref = self.textures.get(name)
        if out is None and ref:
            try:
                out = self._render_texture(*ref)
            except (ArtError, OSError, ValueError, struct.error):
                out = None
            if out is not None and p:
                try:
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with open(p + ".tmp", "wb") as f:
                        f.write(out)
                    os.replace(p + ".tmp", p)
                except OSError:
                    pass
        self.memo[key] = out
        return out

    def _render_texture(self, sf, pid):
        tex = None
        for v in TEX_VARIANTS:
            try:
                tex = read_texture(sf.read(pid, 256 << 20), v)
                break
            except (ArtError, struct.error):
                continue
        if tex is None:
            raise ArtError("texture not readable")
        data = tex["data"]
        if not data:
            data = self.inst.stream(sf, *tex["stream"])
        rgba = region(tex["fmt"], data, tex["w"], tex["h"], (0, 0, tex["w"], tex["h"]))
        w, h, px = orient(tex["w"], tex["h"], rgba)
        return png(w, h, px)


GROUND = 0.08   # tiles: geometry this low is the platform, which follows the building's cells


def footprint_cells(info):
    """Cells (x, y) of the rotation-0 footprint, bottom-left origin (web/engine/src/gamedata.ts footprintCells)."""
    w, h = (info.get("tile_size") or [1, 1])[:2]
    grid = info.get("inner_grid")
    if grid and len(grid) == w and all(len(c) == h for c in grid) and any(any(c) for c in grid):
        return w, h, {(x, h - 1 - y) for x in range(w) for y in range(h) if grid[x][y]}
    return w, h, {(x, y) for x in range(w) for y in range(h)}   # no grid, or an empty one (kStaffsQuarters)


def align_to_footprint(parts, info):
    """A few models are authored a whole tile off their footprint (the Mansion's and the Relic Collector's platforms
    sit one row south of their cells). Find the whole-tile shift of the model's ground (its platform) that best
    covers the building's cells, and move every part by it; only a clearly better fit moves anything.
    Returns the shift [dx, dz] in tiles (view frame)."""
    if not info:
        return [0, 0]
    w, h, cells = footprint_cells(info)
    ground = [v for p in parts for v in p["pos"] if v[1] < GROUND]
    if not ground:
        return [0, 0]

    def score(dx, dz):
        ok = 0
        for x in range(w):
            for y in range(h):
                cx, cz = x - (w - 1) / 2 - dx, -(y - (h - 1) / 2) - dz
                hit = any(abs(v[0] - cx) < 0.5 and abs(v[2] - cz) < 0.5 for v in ground)
                ok += hit == ((x, y) in cells)
        return ok
    base = score(0, 0)
    best = max(((score(dx, dz), -abs(dx) - abs(dz), dx, dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1)))
    if best[0] < base + max(2, (w * h) // 5):
        return [0, 0]
    dx, dz = best[2], best[3]
    for p in parts:
        p["pos"] = [(v[0] + dx, v[1], v[2] + dz) for v in p["pos"]]
    return [dx, dz]


def _has_children_or_mesh(inst, sf, g, tr):
    return bool(tr["children"]) or _has_mesh(inst, sf, g)


def _has_mesh(inst, sf, g):
    for ptr in g["components"]:
        ref = inst.resolve(sf, ptr)
        if ref and ref[0].objects.get(ref[1], (None,))[0] == CLS_MESHFILTER:
            return True
    return False
