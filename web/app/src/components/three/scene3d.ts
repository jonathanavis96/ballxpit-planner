// The town as a low-poly 3D model in its pit (three.js). Loaded only when the 3D view is opened.
// Tile (x, y) maps to world X = x, Z = -y; y = up. One unit = one tile.
import {
  AmbientLight, BoxGeometry, BufferGeometry, CanvasTexture, Color, ConeGeometry, CylinderGeometry, DirectionalLight,
  DodecahedronGeometry, Float32BufferAttribute, Group, HemisphereLight, InstancedMesh, Line, LineBasicMaterial, LineSegments,
  LineDashedMaterial, Mesh, MeshBasicMaterial, MeshStandardMaterial, NearestFilter, Object3D, PerspectiveCamera,
  PlaneGeometry, QuadraticBezierCurve3, Scene, SphereGeometry, SRGBColorSpace, TubeGeometry, Vector2, Vector3, WebGLRenderer,
  Raycaster, type Intersection, PCFShadowMap, Fog, RingGeometry, DoubleSide, LinearMipmapLinearFilter, Texture, Quaternion, type Material,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import type { ModelSource } from '../../lib/gameModels';
import { Emitter, pointScale, type EffectDef } from './effects';
import type { BuildingView, Cell, MapInfo } from '../../engine';
import { bdef } from '../../lib/appdata';
import { iconOf, paintGlyph } from '../../lib/icons';
import { bbox, centre, farPoint, FULL_STAGE, key, ROLE_HEX, shownLevel, viewBox, type Layers } from '../../lib/scene';

export interface Scene3DProps {
  map: MapInfo;
  buildings: BuildingView[];
  layers?: Layers;
  selected?: number | null;
  onSelect?: (id: number | null) => void;
  /** before/after: these buildings are drawn right of `split` (0..1 of the width), `buildings` left of it */
  compare?: { buildings: BuildingView[]; layers?: Layers; split: number } | null;
  reducedMotion?: boolean;
}

const HEIGHT: Record<string, number> = { house: 0.95, aura: 1.05, workstation: 0.75, wall: 0.7, scaffold: 0.8 };

function hash(x: number, y: number) {
  let h = (x * 374761393 + y * 668265263) | 0;
  h = (h ^ (h >>> 13)) * 1274126177;
  return ((h ^ (h >>> 16)) >>> 0) / 4294967295;
}

const iconTex = new Map<string, CanvasTexture>();
function iconTexture(type: string): CanvasTexture {
  let t = iconTex.get(type);
  if (t) return t;
  const c = document.createElement('canvas');
  c.width = c.height = 40;
  const ctx = c.getContext('2d')!;
  const i = iconOf(type);
  paintGlyph(ctx, i.glyph, i.badge, 0, 0, 4);
  t = new CanvasTexture(c);
  t.magFilter = NearestFilter;
  t.minFilter = NearestFilter;
  t.colorSpace = SRGBColorSpace;
  iconTex.set(type, t);
  return t;
}

function largestRect(cells: Cell[]) {
  const set = new Set(cells.map(([x, y]) => key(x, y)));
  const [x0, y0, x1e, y1e] = bbox(cells);
  let best = { x: x0, y: y0, w: 1, h: 1, a: 0 };
  for (let ax = x0; ax < x1e; ax++) for (let ay = y0; ay < y1e; ay++) {
    for (let bx = ax; bx < x1e; bx++) for (let by = ay; by < y1e; by++) {
      let ok = true;
      for (let x = ax; x <= bx && ok; x++) for (let y = ay; y <= by; y++) if (!set.has(key(x, y))) { ok = false; break; }
      if (ok && (bx - ax + 1) * (by - ay + 1) > best.a) best = { x: ax, y: ay, w: bx - ax + 1, h: by - ay + 1, a: (bx - ax + 1) * (by - ay + 1) };
    }
  }
  return best;
}

const mats = new Map<string, MeshStandardMaterial>();
function mat(hex: number, opts: { opacity?: number; emissive?: number; rough?: number } = {}) {
  const k = `${hex}:${opts.opacity ?? 1}:${opts.emissive ?? 0}:${opts.rough ?? 0.85}`;
  let m = mats.get(k);
  if (!m) {
    m = new MeshStandardMaterial({ color: hex, roughness: opts.rough ?? 0.85, metalness: 0.02, flatShading: true,
      transparent: (opts.opacity ?? 1) < 1, opacity: opts.opacity ?? 1, emissive: opts.emissive ?? 0x000000 });
    mats.set(k, m);
  }
  return m;
}

/** Free what an object made for itself (userData.own: its own geometry and material, not the shared ones), and the
 *  lit copies made for a highlight. The game's model instances share their template's buffers and are left alone. */
function disposeOwn(root: Object3D) {
  root.traverse((o) => {
    (o.userData.hiMat as Material | undefined)?.dispose();
    if (!o.userData.own) return;
    const m = o as Mesh;
    if (o instanceof InstancedMesh) o.dispose();   // its instance matrix and colour buffers
    m.geometry?.dispose();
    for (const x of Array.isArray(m.material) ? m.material : [m.material]) x?.dispose();
  });
}

const box = new BoxGeometry(1, 1, 1);
const cone = new ConeGeometry(0.32, 0.8, 6);
const trunk = new CylinderGeometry(0.06, 0.08, 0.25, 5);
const rock = new DodecahedronGeometry(0.42, 0);
const ballGeo = new SphereGeometry(0.17, 12, 8);

/** A resource tile's growth stage for the share of its stock left: _00 when empty, then thirds up to _03 full. */
export const stageOf = (stock: number) => (stock <= 0.001 ? 0 : Math.max(1, Math.min(FULL_STAGE, Math.ceil(stock * FULL_STAGE - 1e-6))));

/** How a moving part turns (helper/gamemodels.py mover_extras), as an angle in radians at time t seconds. */
export function moverAngle(u: { spin?: { deg_s: number }; swing?: { deg: number; deg_s: number; wait_s: number } }, t: number): number {
  if (u.spin) return ((u.spin.deg_s * t) % 360) * (Math.PI / 180);
  const w = u.swing;
  if (!w || !(w.deg_s > 0)) return 0;
  const move = Math.abs(w.deg) / w.deg_s, period = 2 * (move + w.wait_s);
  const p = ((t % period) + period) % period;
  // out, wait at the far end, back, wait at the start (GoldMineAnimation: ease from one angle to the other, wait, swap)
  const f = p < move ? p / move : p < move + w.wait_s ? 1 : p < 2 * move + w.wait_s ? 1 - (p - move - w.wait_s) / move : 0;
  const e = f * f * (3 - 2 * f);
  return e * w.deg * (Math.PI / 180);
}

/**
 * The game's own models, from the player's helper (lib/gameModels.ts): GLB per building type and level, made by
 * helper/gamemodels.py in the rotation-0 frame, one unit per tile, centred on the footprint. Each is parsed once and
 * cloned per building (geometry and materials shared). `get` answers at once: a model, or null while it loads (the
 * page's own model is drawn meanwhile) or when the game has none; `onReady` runs when one arrives.
 */
function freeTemplate(g: Group | null | undefined) {
  g?.traverse((o) => {
    const m = o as Mesh;
    if (m.userData.emitter) { (m.userData.emitter as Emitter).dispose(); return; }
    m.geometry?.dispose();
    for (const x of Array.isArray(m.material) ? m.material : [m.material]) x?.dispose();
  });
}

/** The game's lens (its camera measured from screenshots: data/harvest-camera.json, 3312 px at 1440 px high), degrees. */
const GAME_FOV = 24.5;

/** How the game's own shader ("Buildings") draws the town: the texture's colour as it is (its shading is painted in; the
 *  base pass reads no light, shadow or fog), cut out where the texture is empty, both sides. The tint is the game's
 *  finished picture against the bare texture (its screen effects): red x1.12, green x0.95, blue x1.05 as shown,
 *  measured on the ground, pit walls and rocks of a screenshot (4 Dec 2026). */
export function gameMaterial(map: Texture | null): MeshBasicMaterial {
  const m = new MeshBasicMaterial({ map, alphaTest: 0.5, side: DoubleSide, fog: false });
  m.color.setRGB(1.12 ** 2.2, 0.95 ** 2.2, 1.05 ** 2.2);   // linear
  return m;
}

/** The game's camera over a piece of land w x h tiles (half sizes) at an aspect: how far, and its tilt from straight
 *  down. It looks down steeply when close (20 degrees, as measured in harvest mode) and leans to 45 when far out
 *  (BaseCamMgr), which keeps the tall things south of the town off it. */
export function gameCamera(w: number, h: number, aspect: number): { d: number; tilt: number } {
  const half = Math.tan((GAME_FOV * Math.PI) / 360);
  let tilt = 20, d = 0;
  for (let i = 0; i < 8; i++) {
    const t = (tilt * Math.PI) / 180, near = h * Math.sin(t);       // the near edge is closer, so it looks bigger
    d = Math.max(w / (half * Math.max(0.2, aspect)), (h * Math.cos(t)) / half) + near;
    tilt = 20 + 25 * Math.min(1, Math.max(0, (d - 55) / 45));
  }
  return { d, tilt };
}

/** A model or the scene the helper could not give (or gave without a texture): asked again after 30 s, then 1, 2,
 *  4 and 8 min (a job can keep the game PC busy a while), MAX_TRIES in all. What is drawn stays until a better one
 *  has arrived. */
const RETRY_MS = 30_000;
const MAX_TRIES = 6;
const retryDelay = (tries: number) => RETRY_MS * 2 ** (tries - 1);

export class GameModels {
  private templates = new Map<string, Group | null>();
  private loading = new Set<string>();
  private textures = new Map<string, Promise<Texture | null>>();
  private faded = new Map<string, Material>();
  private loader = new GLTFLoader();
  private disposed = false;
  /** templates replaced by a retry, freed with the rest (an instance may still draw one until the redraw) */
  private stale: Group[] = [];
  private attempts = new Map<string, number>();
  private tries(k: string) { const n = (this.attempts.get(k) ?? 0) + 1; this.attempts.set(k, n); return n; }
  /** toGpu: puts a texture on the GPU (the renderer's) */
  constructor(readonly src: ModelSource, private onReady: () => void, private toGpu?: (t: Texture) => void) {}

  /** A texture on the GPU in a task of its own: all of them in the first frame that draws them held the page. */
  private async upload(t: Texture): Promise<Texture> {
    await new Promise((r) => setTimeout(r, 0));
    if (!this.disposed) this.toGpu?.(t);
    return t;
  }

  /** Free the templates a retry replaced: call after a full redraw, which draws none of them any more. */
  freeStale() {
    for (const t of this.stale) freeTemplate(t);
    this.stale = [];
  }

  /** Free every buffer, material and texture these models put on the GPU (the models were swapped or the view closed). */
  dispose() {
    this.disposed = true;
    const free = freeTemplate;
    for (const t of this.templates.values()) free(t);
    this.freeStale();
    free(this.sceneTpl);
    for (const m of this.faded.values()) m.dispose();
    for (const p of [...this.textures.values(), ...this.sprites.values()]) void p.then((t) => t?.dispose());
    this.templates.clear();
    this.faded.clear();
  }

  has(type: string) { return this.src.types.has(type); }

  /** the helper has answered for this building (with a model, or with none) */
  settled(b: BuildingView) { return this.templates.has(`${b.type}:${shownLevel(b)}`); }
  sceneSettled() { return this.sceneTpl !== undefined; }

  get(b: BuildingView): Group | null { return this.at(b.type, shownLevel(b)); }

  /** The model of a type at a level (or a resource tile's stage); null while it loads or when there is none. */
  at(type: string, lvl: number): Group | null {
    if (!this.has(type)) return null;
    const k = `${type}:${lvl}`;
    const t = this.templates.get(k);
    if (t !== undefined) return t;
    if (!this.loading.has(k)) { this.loading.add(k); void this.load(k, type, lvl); }
    return null;
  }

  private sceneTpl: Group | null | undefined;
  private sceneLoading = false;
  private sceneTries = 0;
  /** The game's town scene (ground, pit, chunk covers): null while it loads or when there is none. */
  scene(): Group | null {
    if (this.sceneTpl !== undefined) return this.sceneTpl;
    if (!this.src.scene) { this.sceneTpl = null; return null; }
    if (!this.sceneLoading) this.loadScene();
    return null;
  }

  private loadScene() {
    const get = this.src.scene;
    if (!get) return;
    this.sceneLoading = true;
    void get().then((buf) => this.parse(buf)).then((g) => {
      g.userData.scene = true;
      this.addEffects(g, g.userData.effects as EffectDef[]);
      return g;
    }).catch(() => null).then((g) => {
      this.sceneLoading = false;
      if (this.disposed) { if (g) this.stale.push(g); this.dispose(); return; }
      const n = ++this.sceneTries;
      if (g) {
        const old = this.sceneTpl;
        if (old) this.stale.push(old);    // the ground drawn until the redraw: freed with the rest
        this.sceneTpl = g;
        this.onReady();
      } else if (this.sceneTpl === undefined) {
        this.sceneTpl = null;             // the page's own ground meanwhile
      }
      if ((!g || g.userData.missingTex) && n < MAX_TRIES) {
        setTimeout(() => { if (!this.disposed && !this.sceneLoading) this.loadScene(); }, retryDelay(n));
      }
    });
  }

  /** A GLB from the helper as a group: textures put on, the game's vertex colours (shader masks) off. */
  private async parse(buf: ArrayBuffer): Promise<Group> {
    const gltf = await this.loader.parseAsync(buf, '');
    const meshes: Mesh[] = [];
    let missing = false;
    gltf.scene.traverse((o) => { if (o instanceof Mesh) meshes.push(o); });
    const drawn = new Map<Material, MeshBasicMaterial>();
    for (const m of meshes) {
      const given = m.material as MeshStandardMaterial;
      const name = (given.userData?.texture as string | undefined) ?? null;
      const tex = name ? await this.texture(name) : null;
      if (name && !tex) missing = true;
      let mat = drawn.get(given);
      if (!mat) {
        mat = gameMaterial(tex);
        mat.name = given.name;
        mat.userData = given.userData;
        drawn.set(given, mat);
      }
      m.material = mat;           // (vertex colours stay off: in the game they are shader masks, not tints)
      m.castShadow = false;
      m.receiveShadow = false;
    }
    for (const given of drawn.keys()) given.dispose();
    const g = new Group();
    g.add(...gltf.scene.children);
    g.userData.missingTex = missing;
    const fx = (gltf.userData as { effects?: EffectDef[] } | undefined)?.effects;
    g.userData.effects = Array.isArray(fx) ? fx : [];
    // moving parts (extras.spin / extras.swing, GLTFLoader puts them in userData): remember their rest pose
    g.traverse((o) => { if (o.userData.spin || o.userData.swing) { o.userData.q0 = o.quaternion.clone(); g.userData.moves = true; } });
    return g;
  }

  private texture(name: string): Promise<Texture | null> {
    let p = this.textures.get(name);
    if (!p) {
      p = this.src.texture(name).then(async (blob) => {
        const bmp = await createImageBitmap(blob, { imageOrientation: 'none', premultiplyAlpha: 'none', colorSpaceConversion: 'none' });
        const tex = new Texture(bmp);
        tex.flipY = false;               // glTF convention: uv (0, 0) is the image's top left
        tex.colorSpace = SRGBColorSpace;
        tex.magFilter = NearestFilter;   // a palette atlas: keep its colour cells crisp
        tex.minFilter = LinearMipmapLinearFilter;
        tex.needsUpdate = true;
        return this.upload(tex);
      }).catch(() => {
        setTimeout(() => this.textures.delete(name), RETRY_MS);   // a model parsed after that asks again
        return null;
      });
      this.textures.set(name, p);
    }
    return p;
  }

  private async load(k: string, type: string, lvl: number | null) {
    let tpl: Group | null = null;
    try {
      tpl = await this.parse(await this.src.model(type, lvl));
      tpl.userData.game = true;
    } catch {
      tpl = null;
    }
    this.loading.delete(k);
    if (this.disposed) { if (tpl) this.stale.push(tpl); this.dispose(); return; }
    const n = this.tries(k);
    const old = this.templates.get(k);
    if (tpl) {
      if (old) this.stale.push(old);      // instances may draw it until the redraw: freed with the rest
      this.templates.set(k, tpl);
      this.onReady();
    } else if (old === undefined) {
      this.templates.set(k, null);        // the page's own model meanwhile
    }
    if ((!tpl || tpl.userData.missingTex) && n < MAX_TRIES) {
      setTimeout(() => {
        if (this.disposed || this.loading.has(k)) return;
        this.loading.add(k);
        void this.load(k, type, lvl);
      }, retryDelay(n));
    }
  }

  private sprites = new Map<string, Promise<Texture | null>>();
  /** A particle texture: v up (the sprite's top row at v = 1), unlike the models' glTF textures. */
  private sprite(name: string): Promise<Texture | null> {
    let p = this.sprites.get(name);
    if (!p) {
      p = this.src.texture(name).then(async (blob) => {
        const bmp = await createImageBitmap(blob, { imageOrientation: 'flipY', premultiplyAlpha: 'none', colorSpaceConversion: 'none' });
        const tex = new Texture(bmp);
        tex.flipY = false;
        tex.colorSpace = SRGBColorSpace;
        tex.needsUpdate = true;
        return this.upload(tex);
      }).catch(() => { setTimeout(() => this.sprites.delete(name), RETRY_MS); return null; });
      this.sprites.set(name, p);
    }
    return p;
  }

  /** The game's particle effects of a model (helper/gameeffects.py), played in the model's own frame. */
  addEffects(g: Group, defs: EffectDef[] | undefined) {
    for (const d of defs ?? []) {
      const name = d.texture;
      try { g.add(new Emitter(d, name ? () => this.sprite(name) : null).points); } catch { /* a malformed effect is left out */ }
    }
  }

  /** A copy for one building: shared geometry; see-through materials (planned, scaffold) made once per opacity. */
  instance(tpl: Group, opacity: number): Group {
    const g = tpl.clone(true);
    // clone() copies userData through JSON: give each moving part its own rest pose again
    g.traverse((o) => { if (o.userData.spin || o.userData.swing) o.userData.q0 = o.quaternion.clone(); });
    // effects only on what stands (not on a planned or half-built building)
    if (opacity >= 1) this.addEffects(g, tpl.userData.effects as EffectDef[]);
    if (opacity < 1) {
      g.traverse((o) => {
        if (!(o instanceof Mesh)) return;
        const base = o.material as MeshBasicMaterial;
        const k = `${base.uuid}:${opacity}`;
        let m = this.faded.get(k);
        if (!m) { m = base.clone(); m.transparent = true; m.opacity = opacity; m.alphaTest = 0.5 * opacity; m.depthWrite = false; this.faded.set(k, m); }
        o.material = m;
        o.castShadow = false;
      });
    }
    return g;
  }
}

/** One building as a group, built at its own cells; its origin is its footprint centre on the ground. */
function buildingMesh(b: BuildingView, lib?: GameModels | null): Group {
  const g = new Group();
  const d = bdef(b.type);
  const [cx, cy] = centre(b.cells);
  const planned = b.planned;
  const op = planned ? 0.45 : 1;
  g.userData.id = b.id;
  const tpl = lib?.get(b) ?? null;
  if (tpl && lib) {
    // the game's own model: turned by the building's rotation (clockwise steps on the town grid)
    const inst = lib.instance(tpl, b.state === 'kScaffold' ? 0.55 : op);
    inst.rotation.y = -((b.rot ?? 0) * Math.PI) / 2;
    inst.userData.gameInst = true;
    g.add(inst);
    g.userData.game = true;
    // a resource tile follows its stock with the game's growth stages (applyLayers), full until told otherwise
    if (b.role === 'resource') g.userData.stage = { type: b.type, at: FULL_STAGE, rot: b.rot ?? 0, op };
    if (b.state === 'kScaffold' || b.state === 'kUpgrading') {
      // scaffold poles round a building under construction or being upgraded (both take build points)
      const pts: number[] = [];
      const [x0, y0, x1, y1] = bbox(b.cells);
      const h = 1.2;
      for (let x = x0; x <= x1; x++) pts.push(x - cx, 0, -(y0 - cy), x - cx, h, -(y0 - cy), x - cx, 0, -(y1 - cy), x - cx, h, -(y1 - cy));
      const lg = new BufferGeometry();
      lg.setAttribute('position', new Float32BufferAttribute(pts, 3));
      const lines = new LineSegments(lg, new LineBasicMaterial({ color: 0xffdca0 }));
      lines.userData.scaffold = true;
      lines.userData.own = true;
      g.add(lines);
    }
  } else if (b.role === 'resource') {
    const res = String(d?.resource ?? 'kStone') as string;
    const base = mat(res === 'kWheat' ? 0x8a6a22 : res === 'kWood' ? 0x2f4f26 : 0x4f4a42, { opacity: op });
    for (const [x, y] of b.cells) {
      const m = new Mesh(box, base);
      m.scale.set(0.96, 0.08, 0.96);
      m.position.set(x + 0.5 - cx, 0.04, -(y + 0.5 - cy));
      m.receiveShadow = true;
      g.add(m);
      if (res === 'kWheat') {
        for (let i = 0; i < 9; i++) {
          const s = new Mesh(box, mat(ROLE_HEX.kWheat, { opacity: op, rough: 0.7 }));
          const hx = (i % 3) * 0.28 - 0.28 + (hash(x * 3 + i, y) - 0.5) * 0.08, hz = Math.floor(i / 3) * 0.28 - 0.28;
          s.scale.set(0.16, 0.32 + hash(x, y * 7 + i) * 0.12, 0.16);
          s.position.set(x + 0.5 - cx + hx, 0.22, -(y + 0.5 - cy) + hz);
          s.castShadow = true;
          s.userData.res = true;
          g.add(s);
        }
      } else if (res === 'kWood') {
        for (let i = 0; i < 2; i++) {
          const ox = i ? 0.2 : -0.18, oz = i ? -0.16 : 0.18;
          const t = new Mesh(trunk, mat(0x5e3a1f, { opacity: op }));
          t.position.set(x + 0.5 - cx + ox, 0.2, -(y + 0.5 - cy) + oz);
          const c = new Mesh(cone, mat(ROLE_HEX.kWood, { opacity: op }));
          c.position.set(x + 0.5 - cx + ox, 0.68, -(y + 0.5 - cy) + oz);
          c.castShadow = t.castShadow = true;
          c.userData.res = t.userData.res = true;
          g.add(t, c);
        }
      } else {
        const r = new Mesh(rock, mat(res === 'kGem' ? ROLE_HEX.kGem : ROLE_HEX.kStone, { opacity: op, rough: 0.95 }));
        r.position.set(x + 0.5 - cx, 0.3, -(y + 0.5 - cy));
        r.rotation.set(hash(x, y) * 3, hash(y, x) * 3, 0);
        r.scale.setScalar(0.9 + hash(x + 1, y) * 0.25);
        r.castShadow = true;
        r.userData.res = true;
        g.add(r);
      }
    }
  } else {
    const h = (HEIGHT[b.role] ?? 0.7) * (b.state === 'kScaffold' ? 0.7 : 1);
    const col = ROLE_HEX[b.role] ?? ROLE_HEX.wall;
    const wallM = mat(col, { opacity: b.state === 'kScaffold' ? 0.55 : op });
    for (const [x, y] of b.cells) {
      const m = new Mesh(box, wallM);
      m.scale.set(1, h, 1);
      m.position.set(x + 0.5 - cx, h / 2, -(y + 0.5 - cy));
      m.castShadow = true;
      m.receiveShadow = true;
      g.add(m);
    }
    // a darker roof slab, and the building's icon on top
    const roofM = mat(new Color(col).multiplyScalar(0.62).getHex(), { opacity: op });
    for (const [x, y] of b.cells) {
      const r = new Mesh(box, roofM);
      r.scale.set(0.9, 0.06, 0.9);
      r.position.set(x + 0.5 - cx, h + 0.03, -(y + 0.5 - cy));
      g.add(r);
    }
    const lr = largestRect(b.cells);
    const s = Math.min(lr.w, lr.h) * 0.7;
    const icon = new Mesh(new PlaneGeometry(s, s), new MeshBasicMaterial({ map: iconTexture(b.type), transparent: true, opacity: op }));
    icon.rotation.x = -Math.PI / 2;
    icon.userData.own = true;     // its texture is the shared icon (iconTexture): only the plane and material
    icon.position.set(lr.x + lr.w / 2 - cx, h + 0.07, -(lr.y + lr.h / 2 - cy));
    g.add(icon);
    if (b.state === 'kScaffold' || b.state === 'kUpgrading') {
      // scaffold poles round a building under construction or being upgraded (both take build points)
      const pts: number[] = [];
      const [x0, y0, x1, y1] = bbox(b.cells);
      for (let x = x0; x <= x1; x++) pts.push(x - cx, 0, -(y0 - cy), x - cx, h + 0.4, -(y0 - cy), x - cx, 0, -(y1 - cy), x - cx, h + 0.4, -(y1 - cy));
      const lg = new BufferGeometry();
      lg.setAttribute('position', new Float32BufferAttribute(pts, 3));
      const lines = new LineSegments(lg, new LineBasicMaterial({ color: 0xffdca0 }));
      lines.userData.scaffold = true;
      lines.userData.own = true;
      g.add(lines);
    }
  }
  g.position.set(cx, 0, -cy);
  g.userData.centre = [cx, cy];
  return g;
}

/** Whether the game shows a chunk cover ("base:i,j", "vert:i,j", "horz:i,j", "corner:i,j") with these chunks bought
 *  ("i,j"): helper/gamescene.py cover_visible, from BaseGridMgr.RefreshChunkCovers. */
export function coverVisible(cover: string, bought: Set<string>): boolean {
  const m = /^(base|vert|horz|corner):(-?\d+),(-?\d+)$/.exec(cover);
  if (!m) return true;
  const i = Number(m[2]), j = Number(m[3]);
  const b = (a: number, c: number) => bought.has(`${a},${c}`);
  if (m[1] === 'base') return !b(i, j);
  if (m[1] === 'vert') return !b(i - 1, j) && !b(i, j);
  if (m[1] === 'horz') return !b(i, j - 1) && !b(i, j);
  return !(b(i - 1, j - 1) || b(i, j - 1) || b(i - 1, j) || b(i, j));
}

function outlinePts(cells: Cell[], y: number): number[] {
  const set = new Set(cells.map(([x, yy]) => key(x, yy)));
  const pts: number[] = [];
  for (const [x, yy] of cells) {
    if (!set.has(key(x, yy - 1))) pts.push(x, y, -yy, x + 1, y, -yy);
    if (!set.has(key(x, yy + 1))) pts.push(x, y, -(yy + 1), x + 1, y, -(yy + 1));
    if (!set.has(key(x - 1, yy))) pts.push(x, y, -yy, x, y, -(yy + 1));
    if (!set.has(key(x + 1, yy))) pts.push(x + 1, y, -yy, x + 1, y, -(yy + 1));
  }
  return pts;
}

export interface ArtProgress { game: number; all: number; settled: number; ground: 'game' | 'own' | ''; done: boolean }

/** The WebGL renderer of the last view that closed, for the next one: making a context is the slowest part of opening the
 *  3D view (seconds without a graphics card), every sheet opens its own view, and a browser drops the oldest context once
 *  about 16 are open. */
let parked: WebGLRenderer | null = null;
function takeRenderer(): WebGLRenderer {
  const r = parked;
  parked = null;
  if (r && !r.getContext().isContextLost()) return r;
  r?.dispose();
  const made = new WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
  // reading each shader's log waits for the graphics driver: while developing only
  made.debug.checkShaderErrors = import.meta.env.DEV;
  return made;
}
function parkRenderer(r: WebGLRenderer) {
  r.renderLists.dispose();
  if (parked || r.getContext().isContextLost()) { r.dispose(); r.forceContextLoss(); return; }
  parked = r;
}

/** Free everything a closed view's scene put on the graphics card (the renderer lives on), but what every view shares:
 *  box and the like, mats and the icon textures. Kept, they keep their compiled shaders for the next view. */
export function freeScene(scene: Scene) {
  const shared = new Set<unknown>([box, cone, trunk, rock, ballGeo, ...mats.values(), ...iconTex.values()]);
  scene.traverse((o) => {
    if (o instanceof InstancedMesh || o instanceof DirectionalLight) o.dispose();   // instance buffers; the shadow map
    const m = o as Mesh;
    if (m.geometry && !shared.has(m.geometry)) m.geometry.dispose();
    for (const x of [m.userData.hiMat as Material | undefined, ...(Array.isArray(m.material) ? m.material : [m.material])]) {
      if (!x || shared.has(x)) continue;
      for (const v of Object.values(x)) if (v instanceof Texture && !shared.has(v)) v.dispose();
      x.dispose();
    }
  });
}

export function createScene(el: HTMLElement, onSelect?: (id: number | null) => void) {
  const renderer = takeRenderer();
  renderer.setPixelRatio(Math.min(2, devicePixelRatio));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = PCFShadowMap;
  renderer.setClearColor(0x0e0a07);
  el.appendChild(renderer.domElement);
  renderer.domElement.setAttribute('aria-hidden', 'true');

  const scene = new Scene();
  scene.fog = new Fog(0x0e0a07, 30, 70);
  const camera = new PerspectiveCamera(38, 1, 0.1, 200);
  /** draw on the next frame: the camera, the scene or the size changed (an idle scene is not redrawn every frame) */
  let dirty = true;
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI * 0.46;
  controls.minDistance = 6;
  controls.maxDistance = 60;
  controls.addEventListener('change', () => { dirty = true; });

  scene.add(new HemisphereLight(0xffe6b8, 0x1a120b, 0.9));
  scene.add(new AmbientLight(0x3a2c20, 0.6));
  const sun = new DirectionalLight(0xffdca8, 2.1);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.camera.left = -20; sun.shadow.camera.right = 20; sun.shadow.camera.top = 20; sun.shadow.camera.bottom = -20;
  sun.shadow.bias = -0.0008;
  scene.add(sun, sun.target);

  const world = new Group();
  scene.add(world);
  const groupA = new Group();
  const groupB = new Group();
  const overlayA = new Group();
  const overlayB = new Group();
  scene.add(groupA, groupB, overlayA, overlayB);

  let mapRef: MapInfo | null = null;
  let moversDirty = true;
  let props: Scene3DProps | null = null;
  let lib: GameModels | null = null;
  let rebuildQueued = false;
  let rebuildMs = 0;      // what the last redraw with new models took
  const meshes = { A: new Map<number, Group>(), B: new Map<number, Group>() };
  let builtKey = { A: '', B: '' };
  let disposed = false;
  let raf = 0;
  /** the town's shaders: being compiled (no drawing meanwhile), then compiled (update() below) */
  let compiling = false, compiled = false;
  const size = new Vector2();

  /** Which ground is drawn ('game': the game's town scene from the helper, 'own': the page's dirt and rock) */
  let ground: { map: MapInfo | null; kind: 'game' | 'own' | ''; tpl: Group | null } = { map: null, kind: '', tpl: null };

  /** How the scene is seen: through the game's camera and colours, or the planner's. The camera is framed anew only
   *  when the look changes before the player has moved it. */
  let lookKind: 'game' | 'own' = 'own';
  let moved = false;
  const from = new Vector3();
  controls.addEventListener('start', () => { from.copy(camera.position); });
  controls.addEventListener('end', () => { if (from.distanceTo(camera.position) > 0.01) moved = true; });   // not a plain click
  function look(k: 'game' | 'own') {
    if (k === lookKind) return;
    lookKind = k;
    const game = k === 'game';
    camera.fov = game ? GAME_FOV : 38;
    camera.near = game ? 1 : 0.1;
    camera.far = game ? 600 : 200;
    // the game's trees, rocks and roofs are flat pieces made for a camera above them: not seen from the side
    controls.maxPolarAngle = Math.PI * (game ? 0.34 : 0.46);
    controls.minDistance = game ? 12 : 6;
    controls.maxDistance = game ? 170 : 60;
    renderer.setClearColor(game ? 0x050505 : 0x0e0a07);
    el.classList.toggle('game-look', game);
    resize();
    if (mapRef && !moved) frameCamera(mapRef);
    else {
      // the player's own view through the other lens: as much of the town as before
      const r = Math.tan((19 * Math.PI) / 180) / Math.tan((GAME_FOV * Math.PI) / 360);
      camera.position.sub(controls.target).multiplyScalar(game ? r : 1 / r).add(controls.target);
      controls.update();
    }
  }

  /** The ground and the pit: the game's own town scene when the helper serves it, else the page's dirt and rock. */
  function drawGround(map: MapInfo) {
    const sceneTpl = lib?.scene() ?? null;
    const kind = sceneTpl ? 'game' : 'own';
    if (ground.map === map && ground.kind === kind && ground.tpl === sceneTpl) return;
    ground = { map, kind, tpl: sceneTpl };
    for (const c of world.children) disposeOwn(c);   // the page's own ground; the game scene is the models'
    world.clear();
    dirty = true;
    if (sceneTpl) {
      // the covers over chunks not bought (helper/gamescene.py cover_visible, BaseGridMgr.RefreshChunkCovers)
      const bought = new Set(map.tiles.map(([x, y]) => `${Math.floor(x / 8)},${Math.floor(y / 6)}`));
      sceneTpl.traverse((o) => {
        const c = o.userData.cover as string | undefined;
        if (c) o.visible = coverVisible(c, bought);
      });
      world.add(sceneTpl);
      scene.fog = null;                    // the game's ground takes no fog
      sun.castShadow = false;              // nor shadows
      look('game');
      return;
    }
    scene.fog = new Fog(0x0e0a07, 30, 70);
    sun.castShadow = true;
    look('own');
    const owned = new Set(map.tiles.map(([x, y]) => key(x, y)));
    const v = viewBox(map, false);
    const pad = 6;
    const dirt = new InstancedMesh(new BoxGeometry(1, 1, 1), new MeshStandardMaterial({ color: 0x4a3624, roughness: 1, flatShading: true }), map.tiles.length);
    const o = new Object3D();
    map.tiles.forEach(([x, y], i) => {
      o.position.set(x + 0.5, -0.05, -(y + 0.5));
      o.scale.set(0.98, 0.1, 0.98);
      o.updateMatrix();
      dirt.setMatrixAt(i, o.matrix);
      dirt.setColorAt(i, new Color(0x4a3624).offsetHSL(0, 0, (hash(x, y) - 0.5) * 0.05));
    });
    dirt.receiveShadow = true;
    dirt.userData.own = true;
    world.add(dirt);
    // the pit: rock all round the land, stepped up the further it is from the town
    const rocks: [number, number, number][] = [];
    for (let x = v.x0 - pad; x < v.x1 + pad; x++) {
      for (let y = v.y0 - pad; y < v.y1 + pad; y++) {
        if (owned.has(key(x, y))) continue;
        let dmin = 99;
        for (const [tx, ty] of map.tiles) { const dd = Math.max(Math.abs(tx - x), Math.abs(ty - y)); if (dd < dmin) dmin = dd; }
        const south = y < 0;
        const h = south ? 0.25 + Math.min(dmin, 3) * 0.12 : 0.9 + Math.min(dmin, 6) * 0.55 + hash(x, y) * 0.5;
        rocks.push([x, y, h]);
      }
    }
    const rockMesh = new InstancedMesh(new BoxGeometry(1, 1, 1), new MeshStandardMaterial({ color: 0x2a2017, roughness: 1, flatShading: true }), rocks.length);
    rocks.forEach(([x, y, h], i) => {
      o.position.set(x + 0.5, h / 2 - 0.1, -(y + 0.5));
      o.scale.set(1, h, 1);
      o.updateMatrix();
      rockMesh.setMatrixAt(i, o.matrix);
      rockMesh.setColorAt(i, new Color(0x2a2017).offsetHSL(0.01 * (hash(y, x) - 0.5), 0, (hash(x, y) - 0.5) * 0.08 + Math.min(h, 4) * 0.012));
    });
    rockMesh.castShadow = true;
    rockMesh.receiveShadow = true;
    rockMesh.userData.own = true;
    world.add(rockMesh);
    const floor = new Mesh(new PlaneGeometry(200, 200), new MeshStandardMaterial({ color: 0x120d09, roughness: 1 }));
    floor.rotation.x = -Math.PI / 2;
    floor.position.y = -0.12;
    floor.userData.own = true;
    world.add(floor);
  }

  /** The camera back over the town. */
  function frameCamera(map: MapInfo) {
    const v = viewBox(map, false);
    const cx = (v.x0 + v.x1) / 2, cy = (v.y0 + v.y1) / 2;
    if (lookKind === 'game') {
      const { d, tilt } = gameCamera((v.x1 - v.x0) / 2 + 1.5, (v.y1 - v.y0) / 2 + 1, camera.aspect);
      const t = (tilt * Math.PI) / 180;
      controls.maxDistance = Math.max(170, d * 1.3);
      controls.target.set(cx, 0, -cy);
      camera.position.set(cx, d * Math.cos(t), -cy + d * Math.sin(t));
    } else {
      controls.target.set(cx, 0, -cy + 0.5);
      camera.position.set(cx - 2, 15, -cy + 16);
    }
    sun.position.set(cx - 8, 22, -cy + 10);
    sun.target.position.set(cx, 0, -cy);
    controls.update();
  }

  function buildWorld(map: MapInfo) {
    drawGround(map);
    frameCamera(map);
  }

  /** The parts that move (wheels, saws, blades: helper/gamemodels.py movers), collected after every rebuild. */
  let movers: Object3D[] = [];
  let emitters = new Set<Emitter>();
  function collectMovers() {
    movers = [];
    const next = new Set<Emitter>();
    for (const grp of [groupA, groupB, world]) {
      grp.traverse((o) => {
        if (o.userData.q0) movers.push(o);
        const e = o.userData.emitter as Emitter | undefined;
        if (e) next.add(e);
      });
    }
    // effects of buildings no longer drawn: free their buffers (the scene's own stay with its template)
    for (const e of emitters) if (!next.has(e)) e.dispose();
    emitters = next;
  }

  function syncBuildings(which: 'A' | 'B', list: BuildingView[]) {
    const grp = which === 'A' ? groupA : groupB;
    // the level is in it: it picks the game's model
    const k = list.map((b) => `${b.id}:${b.x},${b.y},${b.rot},${b.state},${b.planned ? 1 : 0},${b.lvl ?? ''}`).join('|');
    if (k === builtKey[which]) return;
    builtKey[which] = k;
    disposeOwn(grp);
    grp.clear();
    meshes[which].clear();
    for (const b of list) {
      const m = buildingMesh(b, lib);
      grp.add(m);
      meshes[which].set(b.id, m);
    }
  }

  function applyLayers(which: 'A' | 'B', layers: Layers | undefined, sel: number | null | undefined) {
    const ms = meshes[which];
    const focus = new Set(layers?.focus ?? []);
    for (const [id, g] of ms) {
      const [cx, cy] = g.userData.centre as [number, number];
      const p = layers?.poses?.get(id);
      g.position.set(cx + (p?.dx ?? 0), (p?.lift ?? 0) * 1.4, -(cy + (p?.dy ?? 0)));
      g.rotation.y = -((p?.angle ?? 0) * Math.PI) / 180;
      const st = layers?.stock?.get(id);
      const hi = id === sel || focus.has(id);
      const stg = g.userData.stage as { type: string; at: number; rot: number; op: number } | undefined;
      if (stg && lib) {
        // the game's growth stage for the stock left (full when no stock is shown); the old one stays until it loads
        const want = st != null ? stageOf(st) : FULL_STAGE;
        const tpl = want !== stg.at ? lib.at(stg.type, want) : null;
        if (tpl) {
          const old = g.children.find((c) => c.userData.gameInst);
          if (old) { disposeOwn(old); g.remove(old); }
          const inst = lib.instance(tpl, stg.op);
          inst.rotation.y = -(stg.rot * Math.PI) / 2;
          inst.userData.gameInst = true;
          g.add(inst);
          stg.at = want;
          moversDirty = true;
        }
      }
      g.traverse((o) => {
        if (o instanceof Mesh && (o.material instanceof MeshStandardMaterial || (o.material instanceof MeshBasicMaterial && g.userData.game))) {
          if (o.userData.res && st != null) o.visible = st > 0.001 ? true : false;
          if (hi !== !!o.userData.hi) {
            o.userData.hi = hi;
            // one lit copy per mesh, made once: cloning on every change leaked a material per update
            const base = (o.userData.baseMat ??= o.material) as MeshStandardMaterial | MeshBasicMaterial;
            if (hi && !o.userData.hiMat) {
              const m = base.clone();
              if (m instanceof MeshBasicMaterial) m.color.setRGB(1.9, 1.6, 0.9);   // brighter than the texture, golden
              else m.emissive = new Color(0x6a4a10);
              o.userData.hiMat = m;
            }
            o.material = hi ? o.userData.hiMat : base;
          }
        }
      });
      const built = layers?.built?.get(id);
      if (built != null) g.scale.y = 0.55 + 0.45 * Math.min(1, built);
    }
  }

  /** Empty an overlay group and free what its objects made (overlays are rebuilt on every change of the layers). */
  function clearOverlay(grp: Group) {
    grp.traverse((o) => {
      const m = o as Mesh;
      if (o instanceof InstancedMesh) o.dispose();   // its instance buffers (the geometry is not freed by it)
      if (m.geometry && m.geometry !== ballGeo && m.geometry !== box) m.geometry.dispose();
      const mat = m.material as Material | Material[] | undefined;
      if (Array.isArray(mat)) mat.forEach((x) => x.dispose()); else mat?.dispose();
    });
    grp.clear();
  }

  function overlays(which: 'A' | 'B', layers: Layers | undefined) {
    const grp = which === 'A' ? overlayA : overlayB;
    clearOverlay(grp);
    if (!layers) return;
    for (const gh of layers.ghosts ?? []) {
      const lg = new BufferGeometry();
      lg.setAttribute('position', new Float32BufferAttribute(outlinePts(gh.cells, 0.03), 3));
      const col = gh.kind === 'was' ? 0xa3927a : gh.kind === 'parking' ? 0xffa173 : 0xf1e6cc;
      grp.add(new LineSegments(lg, new LineBasicMaterial({ color: col, transparent: true, opacity: gh.kind === 'future' ? 0.45 : 0.75 })));
    }
    if (layers.arrow) {
      const [ax, ay] = layers.arrow.from, [bx, by] = layers.arrow.to;
      const lift = Math.max(1.2, Math.hypot(bx - ax, by - ay) * 0.25);
      const curve = new QuadraticBezierCurve3(new Vector3(ax, 0.3, -ay), new Vector3((ax + bx) / 2, 0.3 + lift, -(ay + by) / 2), new Vector3(bx, 0.3, -by));
      const tube = new Mesh(new TubeGeometry(curve, 32, 0.06, 6, false), new MeshBasicMaterial({ color: 0xff7c48 }));
      grp.add(tube);
      const head = new Mesh(new ConeGeometry(0.18, 0.4, 8), new MeshBasicMaterial({ color: 0xff7c48 }));
      const end = curve.getPoint(1), before = curve.getPoint(0.94);
      head.position.copy(end);
      head.lookAt(end.clone().add(end.clone().sub(before)));
      head.rotateX(Math.PI / 2);
      grp.add(head);
    }
    for (const t of layers.trails ?? []) {
      if (t.pts.length < 2) continue;
      const lg = new BufferGeometry();
      lg.setAttribute('position', new Float32BufferAttribute(t.pts.flatMap(([x, y]) => [x, 0.28, -y]), 3));
      grp.add(new Line(lg, new LineBasicMaterial({ color: new Color(t.c), transparent: true, opacity: 0.6 })));
    }
    if (layers.aim) {
      const { from, to } = layers.aim;
      const lg = new BufferGeometry();
      lg.setAttribute('position', new Float32BufferAttribute([from[0], 0.3, -from[1], to[0], 0.3, -to[1]], 3));
      const l = new Line(lg, new LineDashedMaterial({ color: 0x8ec5ff, dashSize: 0.25, gapSize: 0.18 }));
      l.computeLineDistances();
      grp.add(l);
    }
    if (layers.guide && mapRef) {
      // the aiming guide: stand marker, aim line to a cursor target as far up the aim as the town goes, the first
      // touch lit, and the faint wedge of aims that still first touch the same face
      const g = layers.guide, [sx, sy] = g.stand;
      const v = viewBox(mapRef, false);
      const cur = farPoint(g.stand, g.angleDeg, { x0: v.x0, x1: v.x1, y0: Math.max(v.y0, sy), y1: v.y1 });
      const len = Math.hypot(cur[0] - sx, cur[1] - sy);
      if (g.window) {
        const a0 = ((g.angleDeg + Math.max(-15, g.window[0])) * Math.PI) / 180, a1 = ((g.angleDeg + Math.min(15, g.window[1])) * Math.PI) / 180;
        const wg = new BufferGeometry();
        wg.setAttribute('position', new Float32BufferAttribute([sx, 0.12, -sy, sx + Math.cos(a0) * len, 0.12, -(sy + Math.sin(a0) * len), sx + Math.cos(a1) * len, 0.12, -(sy + Math.sin(a1) * len)], 3));
        grp.add(new Mesh(wg, new MeshBasicMaterial({ color: 0x8ec5ff, transparent: true, opacity: 0.2, side: DoubleSide, depthWrite: false, depthTest: false })));
      }
      const beam = (a: [number, number], b: [number, number], r: number, col: number, op: number) => {
        const c = new QuadraticBezierCurve3(new Vector3(a[0], 0.45, -a[1]), new Vector3((a[0] + b[0]) / 2, 0.45, -(a[1] + b[1]) / 2), new Vector3(b[0], 0.45, -b[1]));
        const tm = new Mesh(new TubeGeometry(c, 8, r, 6, false), new MeshBasicMaterial({ color: col, transparent: true, opacity: op, depthTest: false }));
        tm.renderOrder = 4; grp.add(tm);
      };
      beam([sx, sy], cur, 0.045, 0x8ec5ff, 0.75);
      if (g.hit) {
        beam([sx, sy], g.hit, 0.07, 0xcfe6ff, 1);
        const hs = new Mesh(ballGeo, new MeshBasicMaterial({ color: 0x8ec5ff, depthTest: false, transparent: true })); hs.renderOrder = 5;
        hs.position.set(g.hit[0], 0.45, -g.hit[1]); hs.scale.setScalar(1.6);
        grp.add(hs);
      }
      const ring = new Mesh(new RingGeometry(0.3, 0.42, 32), new MeshBasicMaterial({ color: 0xffffff, side: DoubleSide, depthTest: false, transparent: true }));
      ring.rotation.x = -Math.PI / 2; ring.position.set(cur[0], 0.45, -cur[1]); ring.scale.setScalar(1.4); ring.renderOrder = 5;
      grp.add(ring);
      const stand = new Group();
      const body = new Mesh(new ConeGeometry(0.28, 0.7, 10), new MeshStandardMaterial({ color: 0xffd36a, emissive: 0x4a3000 }));
      body.position.y = 0.35;
      const head = new Mesh(new SphereGeometry(0.17, 12, 8), new MeshStandardMaterial({ color: 0xffd36a, emissive: 0x4a3000 }));
      head.position.y = 0.82;
      stand.add(body, head);
      stand.position.set(sx, 0, -sy); stand.scale.setScalar(1.5);
      grp.add(stand);
    }
    const balls = layers.balls ?? [];
    if (balls.length) {
      const im = new InstancedMesh(ballGeo, new MeshStandardMaterial({ color: 0xffffff, emissive: 0x332200, roughness: 0.3 }), balls.length);
      const o = new Object3D();
      balls.forEach((b, i) => {
        o.position.set(b.x, 0.3, -b.y);
        o.updateMatrix();
        im.setMatrixAt(i, o.matrix);
        im.setColorAt(i, new Color(b.c));
      });
      im.castShadow = true;
      grp.add(im);
    }
  }

  const ray = new Raycaster();
  const alphas = new Map<unknown, CanvasRenderingContext2D | null>();
  /** A hit on something drawn: the empty part of a cut-out texture (a tree's card) lets the click through. */
  function solid(h: Intersection): boolean {
    const mat = (h.object as Mesh).material as MeshBasicMaterial;
    const img = mat?.alphaTest ? mat.map?.image as ImageBitmap | undefined : undefined;
    if (!img || !h.uv) return true;
    let ctx = alphas.get(img);
    if (ctx === undefined) {
      const c = document.createElement('canvas');
      c.width = img.width; c.height = img.height;
      ctx = c.getContext('2d', { willReadFrequently: true });
      ctx?.drawImage(img, 0, 0);
      alphas.set(img, ctx);
    }
    if (!ctx) return true;
    const px = (t: number, n: number) => Math.min(n - 1, Math.floor((t - Math.floor(t)) * n));
    return ctx.getImageData(px(h.uv.x, img.width), px(h.uv.y, img.height), 1, 1).data[3] >= 128;
  }
  // the canvas outlives the view (its renderer is kept): every listener put on it goes when the view closes
  const listeners = new AbortController();
  const press = (e: PointerEvent) => {
    const r = renderer.domElement.getBoundingClientRect();
    const sx = e.clientX, sy = e.clientY;
    const up = (u: PointerEvent) => {
      renderer.domElement.removeEventListener('pointerup', up);
      if (Math.hypot(u.clientX - sx, u.clientY - sy) > 5) return;
      ray.setFromCamera(new Vector2(((u.clientX - r.left) / r.width) * 2 - 1, -((u.clientY - r.top) / r.height) * 2 + 1), camera);
      const grp = props?.compare && (u.clientX - r.left) / r.width > props.compare.split ? groupB : groupA;
      const hit = ray.intersectObjects(grp.children, true).find(solid);
      let o: Object3D | null = hit?.object ?? null;
      while (o && o.userData.id == null) o = o.parent;
      onSelect?.(o ? (o.userData.id as number) : null);
    };
    renderer.domElement.addEventListener('pointerup', up, { signal: listeners.signal });
  };
  renderer.domElement.addEventListener('pointerdown', press, { signal: listeners.signal });

  function resize() {
    const w = el.clientWidth, h = el.clientHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / Math.max(1, h);
    camera.updateProjectionMatrix();
    pointScale.value = (h * renderer.getPixelRatio()) / (2 * Math.tan((camera.fov * Math.PI) / 360));
    dirty = true;
  }
  const ro = new ResizeObserver(resize);
  ro.observe(el);

  const clock0 = performance.now();
  let lastMove = 0;
  const q = new Quaternion();
  function animate(now: number) {
    if (moversDirty) { collectMovers(); moversDirty = false; }
    if ((!movers.length && !emitters.size) || props?.reducedMotion || document.hidden) return;
    if (now - lastMove < 1000 / 30) return;   // moving parts at 30 frames a second: enough for a wheel, half the work
    const dt = Math.min(0.1, (now - (lastMove || now)) / 1000);
    lastMove = now;
    const t = (now - clock0) / 1000;
    for (const e of emitters) e.step(dt);
    for (const o of movers) {
      const u = o.userData as { q0: Quaternion; spin?: { axis: number[]; deg_s: number }; swing?: { axis: number[]; deg: number; deg_s: number; wait_s: number } };
      const ax = (u.spin ?? u.swing)!.axis;
      q.setFromAxisAngle(axis.set(ax[0], ax[1], ax[2]), moverAngle(u, t));
      o.quaternion.copy(u.q0).multiply(q);
    }
    dirty = true;
  }
  const axis = new Vector3();

  function frame(now: number = performance.now()) {
    if (disposed) return;
    raf = requestAnimationFrame(frame);
    if (compiling) return;
    animate(now);
    // controls.update() is true while the camera still moves (damping after a drag)
    if (!controls.update() && !dirty) return;
    dirty = false;
    renderer.getSize(size);
    const cmp = props?.compare;
    if (cmp) {
      const sx = Math.round(size.x * cmp.split);
      renderer.setScissorTest(true);
      groupA.visible = overlayA.visible = true; groupB.visible = overlayB.visible = false;
      renderer.setScissor(0, 0, sx, size.y);
      renderer.setViewport(0, 0, size.x, size.y);
      renderer.render(scene, camera);
      groupA.visible = overlayA.visible = false; groupB.visible = overlayB.visible = true;
      renderer.setScissor(sx, 0, size.x - sx, size.y);
      renderer.render(scene, camera);
      renderer.setScissorTest(false);
      groupA.visible = overlayA.visible = true;
    } else {
      groupB.visible = overlayB.visible = false;
      renderer.render(scene, camera);
    }
  }
  resize();
  frame();

  /** The view is closed and nothing reads its scene any more. */
  function free() {
    disposeOwn(groupA); disposeOwn(groupB); for (const c of world.children) disposeOwn(c);
    for (const e of emitters) e.dispose();
    for (const grp of [groupA, groupB]) grp.traverse((o) => (o.userData.emitter as Emitter | undefined)?.dispose());
    lib?.dispose();
    for (const old of retired) old.dispose();
    freeScene(scene);
    parkRenderer(renderer);
  }

  /** The first draw, and the first with newly arrived models, waits for the town's shaders, compiled without holding
   *  the page (in parallel where the browser can, otherwise in short steps): drawing first compiled them all inside one
   *  long task. */
  function compileTown() {
    compiled = false;
    if (compiling) return;               // the running one starts over when it ends
    compiling = compiled = true;
    void renderer.compileAsync(scene, camera).catch(() => undefined).then(() => {
      compiling = false;
      dirty = true;
      if (disposed) free();
      else if (!compiled) compileTown();
    });
  }

  /** Models arrived: draw the town again with them (once per frame, however many arrived). */
  /** Models swapped out, freed once the redraw no longer draws them (a frame before it still could). */
  let retired: GameModels[] = [];
  function modelsChanged() {
    if (rebuildQueued) return;
    rebuildQueued = true;
    // one redraw for all that arrive in a quarter of a second (longer where redrawing the town is slow): a redraw per arrival rebuilt a big town dozens of times
    setTimeout(() => {
      rebuildQueued = false;
      if (disposed) return;
      const t0 = performance.now();
      if (props) {
        builtKey = { A: '', B: '' };
        if (mapRef) drawGround(mapRef);
        compiled = false;
        api.update(props);
      }
      rebuildMs = performance.now() - t0;
      for (const old of retired) old.dispose();
      retired = [];
      lib?.freeStale();       // templates a retry replaced: the redraw above no longer draws them
    }, Math.max(250, 4 * rebuildMs));
  }

  const api = {
    /** The game's models from the player's helper, or null for the page's own (lib/gameModels.ts). */
    setModels(src: ModelSource | null) {
      if ((lib?.src ?? null) === src) return;
      const old = lib;
      lib = src ? new GameModels(src, modelsChanged, (t) => renderer.initTexture(t)) : null;
      if (old) retired.push(old);   // freed by the redraw below, after it stops drawing them
      modelsChanged();
    },
    /** how far the game's art has come: buildings the game has a model for (all) and those answered for (settled),
     *  the ground drawn, and whether everything that will come has */
    artProgress(): ArtProgress {
      let game = 0, all = 0, settled = 0;
      for (const b of props?.buildings ?? []) {
        if (!lib?.has(b.type)) continue;
        all++;
        if (meshes.A.get(b.id)?.userData.game) { game++; settled++; } else if (lib.settled(b)) settled++;
      }
      const ready = !!props && !!lib && lib.sceneSettled() && settled === all && !rebuildQueued && !compiling;
      return { game, all, settled, ground: ground.kind, done: ready };
    },
    update(p: Scene3DProps) {
      props = p;
      dirty = true;
      if (p.map !== mapRef) { mapRef = p.map; buildWorld(p.map); builtKey = { A: '', B: '' }; }
      moversDirty = true;
      syncBuildings('A', p.buildings);
      applyLayers('A', p.layers, p.selected);
      overlays('A', p.layers);
      if (p.compare) {
        syncBuildings('B', p.compare.buildings);
        applyLayers('B', p.compare.layers, p.selected);
        overlays('B', p.compare.layers);
      } else {
        disposeOwn(groupB); groupB.clear(); clearOverlay(overlayB); meshes.B.clear(); builtKey.B = '';
      }
      if (!compiled) compileTown();
    },
    resetView() { moved = false; if (mapRef) frameCamera(mapRef); dirty = true; },
    dispose() {
      if (disposed) return;
      disposed = true;
      cancelAnimationFrame(raf);
      ro.disconnect();
      controls.dispose();
      alphas.clear();
      el.classList.remove('game-look');
      listeners.abort();
      renderer.domElement.remove();
      if (!compiling) free();   // a running compile still reads the scene's materials: freed when it ends
    },
  };
  return api;
}
export type SceneHandle = ReturnType<typeof createScene>;
