// The town as a low-poly 3D model in its pit (three.js). Loaded only when the 3D view is opened.
// Tile (x, y) maps to world X = x, Z = -y; y = up. One unit = one tile.
import {
  AmbientLight, BoxGeometry, BufferGeometry, CanvasTexture, Color, ConeGeometry, CylinderGeometry, DirectionalLight,
  DodecahedronGeometry, Float32BufferAttribute, Group, HemisphereLight, InstancedMesh, Line, LineBasicMaterial, LineSegments,
  LineDashedMaterial, Mesh, MeshBasicMaterial, MeshStandardMaterial, NearestFilter, Object3D, PerspectiveCamera,
  PlaneGeometry, QuadraticBezierCurve3, Scene, SphereGeometry, SRGBColorSpace, TubeGeometry, Vector2, Vector3, WebGLRenderer,
  Raycaster, PCFShadowMap, Fog, RingGeometry, DoubleSide, LinearMipmapLinearFilter, Texture, type Material,
} from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import type { ModelSource } from '../../lib/gameModels';
import type { BuildingView, Cell, MapInfo } from '../../engine';
import { bdef } from '../../lib/appdata';
import { iconOf, paintGlyph } from '../../lib/icons';
import { bbox, centre, farPoint, key, ROLE_HEX, viewBox, type Layers } from '../../lib/scene';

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

const box = new BoxGeometry(1, 1, 1);
const cone = new ConeGeometry(0.32, 0.8, 6);
const trunk = new CylinderGeometry(0.06, 0.08, 0.25, 5);
const rock = new DodecahedronGeometry(0.42, 0);
const ballGeo = new SphereGeometry(0.17, 12, 8);

/** The level the game shows for a building (the save keeps it one lower). Resource tiles have growth stages
 *  instead (Building_Wheat_00 harvested .. _03 full): drawn full, as the planner counts them. */
export const FULL_STAGE = 3;
export const shownLevel = (b: BuildingView) => (b.role === 'resource' ? FULL_STAGE : Math.max(1, Math.min(5, (b.lvl ?? 0) + 1)));

/**
 * The game's own models, from the player's helper (lib/gameModels.ts): GLB per building type and level, made by
 * helper/gamemodels.py in the rotation-0 frame, one unit per tile, centred on the footprint. Each is parsed once and
 * cloned per building (geometry and materials shared). `get` answers at once: a model, or null while it loads (the
 * page's own model is drawn meanwhile) or when the game has none; `onReady` runs when one arrives.
 */
export class GameModels {
  private templates = new Map<string, Group | null>();
  private loading = new Set<string>();
  private textures = new Map<string, Promise<Texture | null>>();
  private faded = new Map<string, Material>();
  private loader = new GLTFLoader();
  constructor(readonly src: ModelSource, private onReady: () => void) {}

  has(type: string) { return this.src.types.has(type); }

  get(b: BuildingView): Group | null {
    if (!this.has(b.type)) return null;
    const lvl = shownLevel(b);
    const k = `${b.type}:${lvl ?? 0}`;
    const t = this.templates.get(k);
    if (t !== undefined) return t;
    if (!this.loading.has(k)) { this.loading.add(k); void this.load(k, b.type, lvl); }
    return null;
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
        return tex;
      }).catch(() => null);
      this.textures.set(name, p);
    }
    return p;
  }

  private async load(k: string, type: string, lvl: number | null) {
    let tpl: Group | null = null;
    try {
      const buf = await this.src.model(type, lvl);
      const gltf = await this.loader.parseAsync(buf, '');
      const meshes: Mesh[] = [];
      gltf.scene.traverse((o) => { if (o instanceof Mesh) meshes.push(o); });
      for (const m of meshes) {
        const mat = m.material as MeshStandardMaterial;
        const name = (mat.userData?.texture as string | undefined) ?? null;
        const tex = name ? await this.texture(name) : null;
        if (tex) { mat.map = tex; mat.needsUpdate = true; }
        mat.vertexColors = false;   // the game's vertex colours are shader masks, not tints
        mat.roughness = 0.9;
        mat.metalness = 0;
        m.castShadow = true;
        m.receiveShadow = true;
      }
      tpl = new Group();
      tpl.add(...gltf.scene.children);
      tpl.userData.game = true;
    } catch {
      tpl = null;
    }
    this.templates.set(k, tpl);
    this.loading.delete(k);
    if (tpl) this.onReady();
  }

  /** A copy for one building: shared geometry; see-through materials (planned, scaffold) made once per opacity. */
  instance(tpl: Group, opacity: number): Group {
    const g = tpl.clone(true);
    if (opacity < 1) {
      g.traverse((o) => {
        if (!(o instanceof Mesh)) return;
        const base = o.material as MeshStandardMaterial;
        const k = `${base.uuid}:${opacity}`;
        let m = this.faded.get(k);
        if (!m) { m = base.clone(); m.transparent = true; m.opacity = opacity; m.depthWrite = false; this.faded.set(k, m); }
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
    if (b.role === 'resource') inst.traverse((o) => { o.userData.res = true; });
    g.add(inst);
    g.userData.game = true;
    if (b.state === 'kScaffold') {
      const pts: number[] = [];
      const [x0, y0, x1, y1] = bbox(b.cells);
      const h = 1.2;
      for (let x = x0; x <= x1; x++) pts.push(x - cx, 0, -(y0 - cy), x - cx, h, -(y0 - cy), x - cx, 0, -(y1 - cy), x - cx, h, -(y1 - cy));
      const lg = new BufferGeometry();
      lg.setAttribute('position', new Float32BufferAttribute(pts, 3));
      const lines = new LineSegments(lg, new LineBasicMaterial({ color: 0xffdca0 }));
      lines.userData.scaffold = true;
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
    icon.position.set(lr.x + lr.w / 2 - cx, h + 0.07, -(lr.y + lr.h / 2 - cy));
    g.add(icon);
    if (b.state === 'kScaffold') {
      const pts: number[] = [];
      const [x0, y0, x1, y1] = bbox(b.cells);
      for (let x = x0; x <= x1; x++) pts.push(x - cx, 0, -(y0 - cy), x - cx, h + 0.4, -(y0 - cy), x - cx, 0, -(y1 - cy), x - cx, h + 0.4, -(y1 - cy));
      const lg = new BufferGeometry();
      lg.setAttribute('position', new Float32BufferAttribute(pts, 3));
      const lines = new LineSegments(lg, new LineBasicMaterial({ color: 0xffdca0 }));
      lines.userData.scaffold = true;
      g.add(lines);
    }
  }
  g.position.set(cx, 0, -cy);
  g.userData.centre = [cx, cy];
  return g;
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

export function createScene(el: HTMLElement, onSelect?: (id: number | null) => void) {
  const renderer = new WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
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
  let props: Scene3DProps | null = null;
  let lib: GameModels | null = null;
  let rebuildQueued = false;
  const meshes = { A: new Map<number, Group>(), B: new Map<number, Group>() };
  let builtKey = { A: '', B: '' };
  let disposed = false;
  let raf = 0;
  const size = new Vector2();

  function buildWorld(map: MapInfo) {
    world.clear();
    const owned = new Set(map.tiles.map(([x, y]) => key(x, y)));
    const v = viewBox(map, false);
    const pad = 6;
    const dirt = new InstancedMesh(box, new MeshStandardMaterial({ color: 0x4a3624, roughness: 1, flatShading: true }), map.tiles.length);
    const o = new Object3D();
    map.tiles.forEach(([x, y], i) => {
      o.position.set(x + 0.5, -0.05, -(y + 0.5));
      o.scale.set(0.98, 0.1, 0.98);
      o.updateMatrix();
      dirt.setMatrixAt(i, o.matrix);
      dirt.setColorAt(i, new Color(0x4a3624).offsetHSL(0, 0, (hash(x, y) - 0.5) * 0.05));
    });
    dirt.receiveShadow = true;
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
    const rockMesh = new InstancedMesh(box, new MeshStandardMaterial({ color: 0x2a2017, roughness: 1, flatShading: true }), rocks.length);
    rocks.forEach(([x, y, h], i) => {
      o.position.set(x + 0.5, h / 2 - 0.1, -(y + 0.5));
      o.scale.set(1, h, 1);
      o.updateMatrix();
      rockMesh.setMatrixAt(i, o.matrix);
      rockMesh.setColorAt(i, new Color(0x2a2017).offsetHSL(0.01 * (hash(y, x) - 0.5), 0, (hash(x, y) - 0.5) * 0.08 + Math.min(h, 4) * 0.012));
    });
    rockMesh.castShadow = true;
    rockMesh.receiveShadow = true;
    world.add(rockMesh);
    const floor = new Mesh(new PlaneGeometry(200, 200), new MeshStandardMaterial({ color: 0x120d09, roughness: 1 }));
    floor.rotation.x = -Math.PI / 2;
    floor.position.y = -0.12;
    world.add(floor);

    const cx = (v.x0 + v.x1) / 2, cy = (v.y0 + v.y1) / 2;
    controls.target.set(cx, 0, -cy + 0.5);
    camera.position.set(cx - 2, 15, -cy + 16);
    sun.position.set(cx - 8, 22, -cy + 10);
    sun.target.position.set(cx, 0, -cy);
    controls.update();
  }

  function syncBuildings(which: 'A' | 'B', list: BuildingView[]) {
    const grp = which === 'A' ? groupA : groupB;
    const k = list.map((b) => `${b.id}:${b.x},${b.y},${b.rot},${b.state},${b.planned ? 1 : 0}`).join('|');
    if (k === builtKey[which]) return;
    builtKey[which] = k;
    grp.traverse((o) => { (o.userData.hiMat as Material | undefined)?.dispose(); });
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
      g.traverse((o) => {
        if (o instanceof Mesh && o.material instanceof MeshStandardMaterial) {
          if (o.userData.res && st != null) o.visible = st > 0.001 ? true : false;
          if (hi !== !!o.userData.hi) {
            o.userData.hi = hi;
            // one lit copy per mesh, made once: cloning on every change leaked a material per update
            const base = (o.userData.baseMat ??= o.material) as MeshStandardMaterial;
            if (hi && !o.userData.hiMat) {
              const m = base.clone();
              m.emissive = new Color(0x6a4a10);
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
  renderer.domElement.addEventListener('pointerdown', (e) => {
    const r = renderer.domElement.getBoundingClientRect();
    const sx = e.clientX, sy = e.clientY;
    const up = (u: PointerEvent) => {
      renderer.domElement.removeEventListener('pointerup', up);
      if (Math.hypot(u.clientX - sx, u.clientY - sy) > 5) return;
      ray.setFromCamera(new Vector2(((u.clientX - r.left) / r.width) * 2 - 1, -((u.clientY - r.top) / r.height) * 2 + 1), camera);
      const grp = props?.compare && (u.clientX - r.left) / r.width > props.compare.split ? groupB : groupA;
      const hit = ray.intersectObjects(grp.children, true)[0];
      let o: Object3D | null = hit?.object ?? null;
      while (o && o.userData.id == null) o = o.parent;
      onSelect?.(o ? (o.userData.id as number) : null);
    };
    renderer.domElement.addEventListener('pointerup', up);
  });

  function resize() {
    const w = el.clientWidth, h = el.clientHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / Math.max(1, h);
    camera.updateProjectionMatrix();
    dirty = true;
  }
  const ro = new ResizeObserver(resize);
  ro.observe(el);

  function frame() {
    if (disposed) return;
    raf = requestAnimationFrame(frame);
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

  /** Models arrived: draw the town again with them (once per frame, however many arrived). */
  function modelsChanged() {
    if (rebuildQueued) return;
    rebuildQueued = true;
    requestAnimationFrame(() => {
      rebuildQueued = false;
      if (disposed || !props) return;
      builtKey = { A: '', B: '' };
      api.update(props);
    });
  }

  const api = {
    /** The game's models from the player's helper, or null for the page's own (lib/gameModels.ts). */
    setModels(src: ModelSource | null) {
      if ((lib?.src ?? null) === src) return;
      lib = src ? new GameModels(src, modelsChanged) : null;
      modelsChanged();
    },
    /** how many buildings are drawn with the game's model, of how many */
    modelCount() {
      let n = 0;
      for (const g of meshes.A.values()) if (g.userData.game) n++;
      return { game: n, all: meshes.A.size };
    },
    update(p: Scene3DProps) {
      props = p;
      dirty = true;
      if (p.map !== mapRef) { mapRef = p.map; buildWorld(p.map); builtKey = { A: '', B: '' }; }
      syncBuildings('A', p.buildings);
      applyLayers('A', p.layers, p.selected);
      overlays('A', p.layers);
      if (p.compare) {
        syncBuildings('B', p.compare.buildings);
        applyLayers('B', p.compare.layers, p.selected);
        overlays('B', p.compare.layers);
      } else {
        groupB.clear(); clearOverlay(overlayB); meshes.B.clear(); builtKey.B = '';
      }
    },
    resetView() { if (mapRef) buildWorld(mapRef); dirty = true; },
    dispose() {
      disposed = true;
      cancelAnimationFrame(raf);
      ro.disconnect();
      controls.dispose();
      renderer.dispose();
      renderer.domElement.remove();
    },
  };
  return api;
}
export type SceneHandle = ReturnType<typeof createScene>;
