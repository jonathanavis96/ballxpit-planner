"""The game's particle effects (smoke, bees, dust, rays) as plain numbers the page can play: read from each
ParticleSystem and its ParticleSystemRenderer in the player's own install, in the layout Unity 6000.0 writes
(no type trees in the game's files; UnityPy's type database is the reference, tools/unity_parity.py --effects).

Only the main module, the shape, the emission rate and the size and colour over a particle's life are read; the
page draws each effect as camera-facing sprites with the material's own texture. That is an approximation of what
the game shows (no noise, collision, sub-emitters, trails or texture-sheet animation), close enough for the town's
chimneys and dust; anything the reader does not follow is left out rather than guessed.

An effect, as the GLB's extras carry it (view frame, tile units, seconds):
  {"name", "pos": [x, y, z], "dir": [x, y, z] (the emitter's forward), "texture" (null: a soft dot), "additive",
   "life": [lo, hi], "speed": [lo, hi], "size": [lo, hi], "rate", "max", "gravity": [x, y, z] (tiles/s^2),
   "shape": {"type", "radius", "angle", "box": [x, y, z]}, "color": [r, g, b, a] (start),
   "size_curve": [5 samples over a life], "color_curve": [[r, g, b, a] x 5], "loop": bool}
"""
import math

from .gameart import ArtError

CLS_PARTICLESYSTEM = 198
CLS_PARTICLERENDERER = 199
SAMPLES = 5                     # size and colour over a particle's life, sampled at 0, 1/4, ..., 1
MAX_PARTICLES = 300             # per effect, whatever the game allows: the page draws a few hundred at most
GRAVITY = 9.81                  # Physics.gravity's length (0, -9.81, 0 in Unity's world)


def _curve(r):
    """AnimationCurve: [(time, value, in slope, out slope)]."""
    n = r.count(4096)
    keys = []
    for _ in range(n):
        t, v, si, so, _wm, _wi, _wo = r.unpack("4fi2f")
        keys.append((t, v, si, so))
    r.align()
    r.unpack("3i")              # pre/post infinity, rotation order
    return keys


def _mmc(r):
    """MinMaxCurve: {mode, scalar, min, curve, min_curve} (mode 0 constant, 1 curve, 2 two curves, 3 two constants)."""
    mode = r.unpack("H")[0]
    r.align()
    scalar, lo = r.unpack("2f")
    hi_c, lo_c = _curve(r), _curve(r)
    return {"mode": mode, "scalar": scalar, "min": lo, "curve": hi_c, "min_curve": lo_c}


def _gradient(r):
    keys = [r.unpack("4f") for _ in range(8)]
    ct = r.unpack("8H")
    at = r.unpack("8H")
    _mode, _space, nc, na = r.unpack("BbBB")
    r.align()
    nc, na = max(1, min(8, nc)), max(1, min(8, na))
    return {"rgb": [(ct[i] / 65535, keys[i][:3]) for i in range(nc)],
            "a": [(at[i] / 65535, keys[i][3]) for i in range(na)]}


def _mmg(r):
    """MinMaxGradient: {mode, min, max (colours), gradient, min_gradient}."""
    mode = r.unpack("H")[0]
    r.align()
    lo, hi = r.unpack("4f"), r.unpack("4f")
    g_hi, g_lo = _gradient(r), _gradient(r)
    return {"mode": mode, "min": lo, "max": hi, "gradient": g_hi, "min_gradient": g_lo}


def _multimode(r):
    value = r.f32()
    r.i32()                     # mode
    r.f32()                     # spread
    _mmc(r)                     # speed
    return value


def curve_at(keys, t):
    """Hermite evaluation of an AnimationCurve, as Unity's (clamped at the ends)."""
    if not keys:
        return 1.0
    if t <= keys[0][0]:
        return keys[0][1]
    if t >= keys[-1][0]:
        return keys[-1][1]
    for (t0, v0, _i0, o0), (t1, v1, i1, _o1) in zip(keys, keys[1:]):
        if t0 <= t <= t1:
            dt = t1 - t0
            if dt <= 0:
                return v1
            s = (t - t0) / dt
            m0, m1 = o0 * dt, i1 * dt
            if not (math.isfinite(m0) and math.isfinite(m1)):   # a stepped key
                return v0
            s2, s3 = s * s, s * s * s
            return (2 * s3 - 3 * s2 + 1) * v0 + (s3 - 2 * s2 + s) * m0 + (-2 * s3 + 3 * s2) * v1 + (s3 - s2) * m1
    return keys[-1][1]


def mmc_range(c):
    """[lo, hi] a MinMaxCurve gives at the start (constant, between two constants, or the curves at t = 0)."""
    m = c["mode"]
    if m == 0:
        v = c["scalar"]
        return [v, v]
    if m == 3:
        return sorted([c["min"], c["scalar"]])
    hi = c["scalar"] * curve_at(c["curve"], 0.0)
    lo = c["scalar"] * curve_at(c["min_curve"], 0.0) if m == 2 else hi
    return sorted([lo, hi])


def mmc_mean(c):
    lo, hi = mmc_range(c)
    if c["mode"] in (1, 2):     # over the system's duration: the mean of the curve
        vals = [c["scalar"] * curve_at(c["curve"], i / 8) for i in range(9)]
        if c["mode"] == 2:
            vals += [c["scalar"] * curve_at(c["min_curve"], i / 8) for i in range(9)]
        return sum(vals) / len(vals)
    return (lo + hi) / 2


def gradient_at(g, t):
    def lerp_keys(keys, t, dim):
        if t <= keys[0][0]:
            return keys[0][1]
        for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
            if t0 <= t <= t1:
                f = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
                return tuple(a + (b - a) * f for a, b in zip(v0, v1)) if dim > 1 else v0 + (v1 - v0) * f
        return keys[-1][1]
    rgb = lerp_keys(g["rgb"], t, 3)
    a = lerp_keys(g["a"], t, 1)
    return [rgb[0], rgb[1], rgb[2], a]


def read_particle_system(r):
    """The parts of a ParticleSystem the page plays (see the module doc)."""
    r.pptr()                                    # m_GameObject
    length, sim_speed = r.unpack("2f")
    r.unpack("3i")                              # stopAction, cullingMode, ringBufferMode
    r.unpack("2f")                              # ringBufferLoopRange
    r.i32()                                     # emitterVelocityMode
    looping, _prewarm, play, _unscaled, _auto = r.unpack("5B")
    r.align()
    _mmc(r)                                     # startDelay
    r.align()
    r.i32()                                     # moveWithTransform
    r.pptr()                                    # moveWithCustomTransform
    scaling = r.i32()
    r.i32()                                     # randomSeed
    # InitialModule
    r.u8()
    r.align()
    life, speed = _mmc(r), _mmc(r)
    color = _mmg(r)
    size = _mmc(r)
    for _ in range(5):
        _mmc(r)                                 # startSizeY, startSizeZ, startRotationX, Y, startRotation
    r.f32()                                     # randomizeRotationDirection
    r.i32()                                     # gravitySource
    max_n = r.i32()
    r.unpack("3f")                              # customEmitterVelocity
    r.unpack("2B")                              # size3D, rotation3D
    r.align()
    gravity = _mmc(r)
    # ShapeModule
    shape_on = r.u8()
    r.align()
    stype = r.i32()
    angle, _length = r.unpack("2f")
    r.unpack("3f")                              # boxThickness
    r.unpack("2f")                              # radiusThickness, donutRadius
    s_pos, s_rot, s_scale = r.unpack("3f"), r.unpack("3f"), r.unpack("3f")
    r.unpack("2i")                              # placementMode, m_MeshMaterialIndex
    r.f32()                                     # m_MeshNormalOffset
    r.i32()                                     # m_MeshSpawn: mode, spread, speed (no value, unlike radius)
    r.f32()
    _mmc(r)
    for _ in range(5):
        r.pptr()                                # mesh, mesh renderer, skinned renderer, sprite, sprite renderer
    r.unpack("3B")
    r.align()
    r.pptr()                                    # m_Texture
    r.i32()
    r.f32()
    r.i32()
    r.unpack("3B")
    r.align()
    r.unpack("3f")                              # random direction, spherical direction, random position
    radius = _multimode(r)
    _multimode(r)                               # arc
    # EmissionModule
    emit_on = r.u8()
    r.align()
    rate = _mmc(r)
    _mmc(r)                                     # rateOverDistance
    r.i32()                                     # m_BurstCount
    r.align()
    bursts = []
    for _ in range(r.count(64)):
        t = r.f32()
        count = _mmc(r)
        cycles = r.i32()
        interval, prob = r.unpack("2f")
        bursts.append((t, mmc_mean(count), cycles, interval, prob))
    r.align()
    # SizeModule
    size_on = r.u8()
    r.align()
    size_curve = _mmc(r)
    _mmc(r)
    _mmc(r)
    r.u8()
    r.align()
    # RotationModule
    r.u8()
    r.align()
    for _ in range(3):
        _mmc(r)
    r.u8()
    r.align()
    # ColorModule
    color_on = r.u8()
    r.align()
    color_life = _mmg(r)
    # UVModule: a texture sheet played over a particle's life
    uv_on = r.u8()
    r.align()
    uv_mode = r.i32()
    r.i32()                                     # timeMode
    r.f32()                                     # fps
    frame_curve = _mmc(r)
    start_frame = _mmc(r)
    r.unpack("2f")                              # speedRange
    tiles_x, tiles_y, anim_type, row_index = r.unpack("4i")
    cycles = r.f32()
    r.unpack("2i")                              # uvChannelMask, rowMode
    r.take(12 * r.count(4096))                  # sprites
    r.align()
    r.unpack("2f")                              # flipU, flipV
    # VelocityModule: a velocity over a particle's life
    vel_on = r.u8()
    r.align()
    vel = [_mmc(r) for _ in range(3)]
    for _ in range(8):
        _mmc(r)                                 # orbital, orbital offset, radial, speed modifier
    vel_world = r.u8()
    r.align()
    sheet = None
    if uv_on and uv_mode == 0 and 0 < tiles_x <= 64 and 0 < tiles_y <= 64 and tiles_x * tiles_y > 1:
        sheet = {"x": tiles_x, "y": tiles_y, "row": row_index if anim_type == 1 else -1,
                 "cycles": cycles if math.isfinite(cycles) and cycles > 0 else 1.0,
                 "start": mmc_range(start_frame), "over": frame_curve}
    velocity = None
    if vel_on:
        velocity = {"xyz": [mmc_mean(c) for c in vel], "world": bool(vel_world)}
    vals = [length, sim_speed, angle, radius] + list(s_pos) + list(s_rot) + list(s_scale)
    if not all(math.isfinite(v) for v in vals):
        raise ArtError("particle system is not finite")
    return {"length": length, "sim_speed": sim_speed, "looping": bool(looping), "play": bool(play),
            "scaling": scaling, "life": life, "speed": speed, "color": color, "size": size, "max": max_n,
            "gravity": gravity, "shape": {"on": bool(shape_on), "type": stype, "angle": angle, "radius": radius,
                                          "pos": s_pos, "rot": s_rot, "scale": s_scale},
            "emit": {"on": bool(emit_on), "rate": rate, "bursts": bursts},
            "size_life": size_curve if size_on else None, "color_life": color_life if color_on else None,
            "sheet": sheet, "velocity": velocity}


def read_particle_renderer(r):
    """ParticleSystemRenderer: enabled, its materials, the render mode (0 billboard ... 4 mesh)."""
    r.pptr()                                    # m_GameObject
    flags = r.take(13)
    r.align()
    r.u32()
    r.i32()
    r.unpack("HH")
    r.unpack("8f")
    mats = [r.pptr() for _ in range(r.count(256))]
    r.unpack("HH")                              # m_StaticBatchInfo
    r.pptr()
    r.pptr()
    r.pptr()
    r.align()
    r.i32()                                     # m_SortingLayerID
    r.unpack("hh")
    r.align()
    mode = r.unpack("H")[0]
    return {"enabled": bool(flags[0]), "materials": mats, "mode": mode}


def effect(ps, rend, texture, additive, pos, fwd, scale, to_dir, axes=None, vel_dir=None, tint=None):
    """The page's numbers for one effect (module doc), or None when it shows nothing the page can draw.
    pos / fwd: the emitter's position and forward in the view frame; scale: its world scale (units per unit);
    to_dir: Unity world direction -> view direction."""
    # one-shot effects (not looping) are the game's events (a harvest's gravel burst): only what always plays
    if not ps["play"] or not ps["looping"] or not rend["enabled"] or rend["mode"] == 4:
        return None
    rate = mmc_mean(ps["emit"]["rate"]) if ps["emit"]["on"] else 0.0
    bursts = [b for b in ps["emit"]["bursts"] if b[1] > 0] if ps["emit"]["on"] else []
    if rate <= 0 and not bursts:
        return None
    life = mmc_range(ps["life"])
    if life[1] <= 0:
        return None
    sim = ps["sim_speed"] if ps["sim_speed"] > 0 else 1.0
    tile = 1.125
    k = scale / tile                            # world units -> tiles, with the emitter's scale
    burst_rate = sum(b[1] * b[4] / max(0.05, b[3] if b[2] != 1 else max(ps["length"], 0.05)) for b in bursts)
    size_lo, size_hi = mmc_range(ps["size"])
    c = ps["color"]
    start = list(c["max"]) if c["mode"] == 0 else gradient_at(c["gradient"], 0.0) if c["mode"] == 1 else \
        [(a + b) / 2 for a, b in zip(c["min"], c["max"])]
    size_curve = [1.0] * SAMPLES
    if ps["size_life"] is not None and ps["size_life"]["mode"] in (1, 2):
        size_curve = [round(ps["size_life"]["scalar"] * curve_at(ps["size_life"]["curve"], i / (SAMPLES - 1)), 4)
                      for i in range(SAMPLES)]
    color_curve = [[1.0, 1.0, 1.0, 1.0]] * SAMPLES
    if ps["color_life"] is not None and ps["color_life"]["mode"] == 1:
        color_curve = [[round(v, 4) for v in gradient_at(ps["color_life"]["gradient"], i / (SAMPLES - 1))]
                       for i in range(SAMPLES)]
    g = mmc_mean(ps["gravity"]) * GRAVITY
    gx, gy, gz = to_dir((0.0, -1.0, 0.0))
    sh = ps["shape"]
    out_rate = (rate + burst_rate) * sim
    mx = int(min(MAX_PARTICLES, max(1, ps["max"]), math.ceil(out_rate * life[1] / sim * 1.2) + 1))
    r4 = lambda v: round(v, 4)   # noqa: E731
    if tint:
        start = [a * b for a, b in zip(start, tint)]
    out = {"pos": [r4(v) for v in pos], "dir": [r4(v) for v in fwd], "texture": texture, "additive": bool(additive),
            "life": [r4(life[0] / sim), r4(life[1] / sim)],
            "speed": [r4(v * k * sim) for v in mmc_range(ps["speed"])],
            "size": [r4(size_lo * k), r4(size_hi * k)], "rate": r4(out_rate), "max": mx,
            "gravity": [r4(gx * g / tile * sim * sim), r4(gy * g / tile * sim * sim), r4(gz * g / tile * sim * sim)],
            "shape": {"type": sh["type"] if sh["on"] else -1, "radius": r4(sh["radius"] * k), "angle": r4(sh["angle"]),
                      "box": [r4(abs(v) * k) for v in sh["scale"]]},
            "color": [r4(v) for v in start], "size_curve": size_curve, "color_curve": color_curve,
            "loop": ps["looping"], "axes": [[r4(v * k) for v in a] for a in (axes or [])],
            "velocity": [r4(v * k * sim) for v in vel_dir] if vel_dir else None,
            "sheet": _sheet(ps["sheet"])}
    # a NaN or an infinity would be written into the GLB's JSON, which the page cannot parse: leave the effect out
    return out if _finite(out) else None


def _finite(v):
    if isinstance(v, float):
        return math.isfinite(v)
    if isinstance(v, dict):
        return all(_finite(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return all(_finite(x) for x in v)
    return True


def _sheet(sh):
    """A texture sheet for the page: tiles across and down, the row (-1 all frames), cycles over a life, the start
    frame range (a share of the frames, as Unity keeps it) and the frame curve sampled over a life (share of the
    frames)."""
    if not sh:
        return None
    c = sh["over"]
    over = [round(c["scalar"] * curve_at(c["curve"], i / 8), 4) if c["mode"] in (1, 2) else round(c["scalar"], 4)
            for i in range(9)]
    return {"x": sh["x"], "y": sh["y"], "row": sh["row"], "cycles": round(sh["cycles"], 4),
            "start": [round(v, 3) for v in sh["start"]], "over": over}


def to_dir_raw(v):
    """A Unity direction in the view frame, its length kept (x, -z, -y)."""
    return (v[0], -v[2], -v[1])


def _euler(e, v):
    """Quaternion.Euler(e) applied to v: Unity turns z first, then x, then y."""
    x, y, z = (math.radians(a) for a in e)
    a, b, c = v
    a, b = a * math.cos(z) - b * math.sin(z), a * math.sin(z) + b * math.cos(z)
    b, c = b * math.cos(x) - c * math.sin(x), b * math.sin(x) + c * math.cos(x)
    a, c = a * math.cos(y) + c * math.sin(y), -a * math.sin(y) + c * math.cos(y)
    return (a, b, c)


def particle_material(mat, texture_of):
    """(name, texture or None, additive, tint [r, g, b, a]) of a particle material. The game's particle shaders are
    its own (no texture: Unity's default soft particle, which the page draws itself); their blend is in _SrcBlend /
    _DstBlend (One, One: additive) or URP's _Blend (2: additive), and an HDR tint (above 1) glows: drawn additive,
    its colour scaled back to 1."""
    f = mat["floats"]
    additive = f.get("_Blend") == 2 or (f.get("_SrcBlend") in (1.0, 5.0) and f.get("_DstBlend") == 1.0)
    c = mat["colors"].get("_BaseColor") or mat["colors"].get("_TintColor") or mat["colors"].get("_Color")
    tint = None
    if c and all(math.isfinite(v) for v in c):
        hi = max(c[:3])
        if hi > 1.0:
            additive = True
            tint = [c[0] / hi, c[1] / hi, c[2] / hi, min(1.0, max(0.0, c[3]))]
        else:
            tint = [max(0.0, v) for v in c[:3]] + [min(1.0, max(0.0, c[3]))]
    tex = texture_of(mat)
    if tex == "Default-Particle":
        tex = None                  # Unity's own soft dot: the page draws one
    return mat["name"], tex, additive, tint


def find_effect(inst, sf, g, m, local_scale, to_view, to_dir, materials, texture_of):
    """The effect of a GameObject with a ParticleSystem and its renderer (module doc), or None.
    m: its Unity matrix from the model's frame (row-major); to_view / to_dir: Unity point / direction -> view frame;
    texture_of(sf, material) -> texture name (and remembered for /api/assets/texture)."""
    from .gamemodels import BuiltinRef, CLS_MATERIAL, apply, read_material
    ps = rend = None
    for ptr in g["components"]:
        try:
            ref = inst.resolve(sf, ptr)
        except BuiltinRef:
            continue
        if not ref or ref[1] not in ref[0].objects:
            continue
        cls = ref[0].objects[ref[1]][0]
        if cls == CLS_PARTICLESYSTEM:
            ps = read_particle_system(ref[0].read(ref[1], 1 << 20))
        elif cls == CLS_PARTICLERENDERER:
            rend = (ref[0], read_particle_renderer(ref[0].read(ref[1], 1 << 20)))
    if ps is None or rend is None or not rend[1]["materials"]:
        return None
    try:
        mref = inst.resolve(rend[0], rend[1]["materials"][0])
    except BuiltinRef:
        return None
    if not mref:
        return None
    k = (mref[0].path, mref[1])
    if k not in materials:
        materials[k] = particle_material(read_material(inst.read(mref[0], mref[1], CLS_MATERIAL, 1 << 20)),
                                         lambda mat: texture_of(mref[0], mat))
    name, tex, additive, tint = materials[k]
    sh = ps["shape"]
    pos = to_view(apply(m, sh["pos"] if sh["on"] else (0.0, 0.0, 0.0)))
    f = _euler(sh["rot"], (0.0, 0.0, 1.0)) if sh["on"] else (0.0, 0.0, 1.0)
    fwd = to_dir(apply(m, f, 0.0))
    if ps["scaling"] == 0:
        scale = math.sqrt(m[0] ** 2 + m[4] ** 2 + m[8] ** 2)
    elif ps["scaling"] == 1:
        scale = abs(local_scale)
    else:
        scale = 1.0
    # the shape's box / rectangle edges and the velocity over a life, as view-frame vectors (tiles: effect() scales)
    def vec(v):
        x, y, z = apply(m, v, 0.0)
        n = math.sqrt(m[0] ** 2 + m[4] ** 2 + m[8] ** 2) or 1.0
        return [c / n for c in to_dir_raw((x, y, z))]
    axes = None
    if sh["on"]:
        axes = [vec(_euler(sh["rot"], (sh["scale"][0], 0.0, 0.0))), vec(_euler(sh["rot"], (0.0, sh["scale"][1], 0.0))),
                vec(_euler(sh["rot"], (0.0, 0.0, sh["scale"][2])))]
    vel_dir = None
    if ps["velocity"] and any(ps["velocity"]["xyz"]):
        v = ps["velocity"]["xyz"]
        vel_dir = to_dir_raw(tuple(v)) if ps["velocity"]["world"] else vec(tuple(v))
    out = effect(ps, rend[1], tex, additive, pos, fwd, scale or 1.0, to_dir, axes, vel_dir, tint)
    if out is not None:
        out["name"] = g["name"]
        out["material"] = name
    return out
