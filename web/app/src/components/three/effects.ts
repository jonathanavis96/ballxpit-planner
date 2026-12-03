// The game's particle effects (chimney smoke, bees, rays, embers, bats, dust), played from the numbers the helper
// read out of the player's own install (helper/gameeffects.py): camera-facing sprites with the effect's own texture
// (or a soft dot, Unity's default particle), its rate, life, speed, size and colour over a life, gravity, the
// emitter's shape and a texture sheet. A close approximation, not the game's renderer: no noise, collision or trails.
import {
  AdditiveBlending, BufferAttribute, BufferGeometry, NormalBlending, Points, ShaderMaterial, Texture, Vector3, type IUniform,
} from 'three';

export interface EffectDef {
  name?: string;
  pos: number[]; dir: number[]; texture: string | null; additive: boolean;
  life: number[]; speed: number[]; size: number[]; rate: number; max: number; gravity: number[];
  shape: { type: number; radius: number; angle: number; box?: number[] };
  axes?: number[][]; velocity?: number[] | null;
  color: number[]; size_curve: number[]; color_curve: number[][]; loop: boolean;
  sheet?: { x: number; y: number; row: number; cycles: number; start: number[]; over: number[] } | null;
}

/** Pixels per world unit at distance 1 (the canvas height over 2 tan(fov / 2)); the scene keeps it current. */
export const pointScale: IUniform<number> = { value: 600 };

const VERT = `
attribute float aSize; attribute vec4 aColor; attribute float aFrame;
uniform float uScale;
varying vec4 vColor; varying float vFrame;
void main() {
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * mv;
  gl_PointSize = aSize * uScale / max(0.001, -mv.z);
  vColor = aColor; vFrame = aFrame;
}`;
const FRAG = `
uniform sampler2D uMap; uniform float uHasMap; uniform vec2 uSheet;
varying vec4 vColor; varying float vFrame;
void main() {
  vec2 uv = vec2(gl_PointCoord.x, 1.0 - gl_PointCoord.y);
  vec4 t;
  if (uHasMap > 0.5) {
    float f = floor(vFrame + 0.001);
    vec2 cell = vec2(mod(f, uSheet.x), uSheet.y - 1.0 - floor(f / uSheet.x));
    t = texture2D(uMap, (cell + uv) / uSheet);
  } else {
    float d = length(gl_PointCoord - 0.5) * 2.0;
    t = vec4(1.0, 1.0, 1.0, 1.0 - smoothstep(0.2, 1.0, d));
  }
  gl_FragColor = t * vColor;
  if (gl_FragColor.a < 0.01) discard;
  #include <colorspace_fragment>
}`;

const sample = (arr: number[], t: number) => {
  if (!arr.length) return 1;
  const x = Math.min(1, Math.max(0, t)) * (arr.length - 1), i = Math.floor(x), f = x - i;
  return i >= arr.length - 1 ? arr[arr.length - 1] : arr[i] + (arr[i + 1] - arr[i]) * f;
};
const rand = (r: number[]) => r[0] + Math.random() * ((r[1] ?? r[0]) - r[0]);

/** One effect: a fixed pool of particles, stepped on the CPU by step(dt), drawn as one Points object. */
export class Emitter {
  readonly points: Points;
  private readonly n: number;
  private readonly p: Float32Array; private readonly v: Float32Array; private readonly age: Float32Array;
  private readonly life: Float32Array; private readonly size0: Float32Array; private readonly frame0: Float32Array;
  private readonly col: Float32Array; private readonly sz: Float32Array; private readonly fr: Float32Array;
  private acc = 0;
  private readonly fwd: Vector3; private readonly u: Vector3; private readonly w: Vector3;
  private readonly mat: ShaderMaterial;

  private disposed = false;
  private mapTries = 0;

  /** map: the effect's texture, asked again (30 s, 1 min, 2 min) while the helper cannot give it, and not drawn
   *  until it has come; null: a soft dot. */
  constructor(readonly def: EffectDef, map: (() => Promise<Texture | null>) | null) {
    this.n = Math.max(1, Math.min(300, def.max | 0));
    const n = this.n;
    this.p = new Float32Array(n * 3); this.v = new Float32Array(n * 3); this.age = new Float32Array(n).fill(1e9);
    this.life = new Float32Array(n).fill(1); this.size0 = new Float32Array(n); this.frame0 = new Float32Array(n);
    this.col = new Float32Array(n * 4); this.sz = new Float32Array(n); this.fr = new Float32Array(n);
    const geo = new BufferGeometry();
    geo.setAttribute('position', new BufferAttribute(this.p, 3));
    geo.setAttribute('aColor', new BufferAttribute(this.col, 4));
    geo.setAttribute('aSize', new BufferAttribute(this.sz, 1));
    geo.setAttribute('aFrame', new BufferAttribute(this.fr, 1));
    const sh = def.sheet;
    this.mat = new ShaderMaterial({
      vertexShader: VERT, fragmentShader: FRAG, transparent: true, depthWrite: false,
      blending: def.additive ? AdditiveBlending : NormalBlending,
      uniforms: { uMap: { value: null }, uHasMap: { value: 0 }, uSheet: { value: [sh?.x ?? 1, sh?.y ?? 1] }, uScale: pointScale },
    });
    this.points = new Points(geo, this.mat);
    if (map) { this.points.visible = false; this.askMap(map); }   // not drawn as bare white dots while its texture loads
    this.points.frustumCulled = false;
    this.points.raycast = () => undefined;   // smoke is not a building: clicks go through it
    this.points.renderOrder = 3;
    this.points.userData.emitter = this;
    this.fwd = new Vector3(def.dir[0], def.dir[1], def.dir[2]);
    if (this.fwd.lengthSq() < 1e-9) this.fwd.set(0, 1, 0);
    this.fwd.normalize();
    const helper = Math.abs(this.fwd.y) < 0.9 ? new Vector3(0, 1, 0) : new Vector3(1, 0, 0);
    this.u = new Vector3().crossVectors(this.fwd, helper).normalize();
    this.w = new Vector3().crossVectors(this.fwd, this.u).normalize();
    // start as if it had been running: a chimney already smokes when the view opens
    const warm = Math.min(def.life[1] ?? def.life[0], 8);
    for (let t = 0; t < warm; t += 0.1) this.step(0.1);
  }

  private askMap(map: () => Promise<Texture | null>) {
    map().catch(() => null).then((t) => {
      if (this.disposed) return;
      if (t) { this.mat.uniforms.uMap.value = t; this.mat.uniforms.uHasMap.value = 1; this.points.visible = true; return; }
      if (++this.mapTries <= 3) setTimeout(() => { if (!this.disposed) this.askMap(map); }, 30_000 * 2 ** (this.mapTries - 1));
    });
  }

  private spawn(i: number) {
    const d = this.def, s = d.shape, o = i * 3;
    const dir = new Vector3().copy(this.fwd), off = new Vector3();
    const phi = Math.random() * Math.PI * 2, radial = new Vector3().copy(this.u).multiplyScalar(Math.cos(phi)).addScaledVector(this.w, Math.sin(phi));
    if (s.type === 4 || s.type === 7 || s.type === 8) {            // cone
      const th = (Math.random() * s.angle * Math.PI) / 180;
      dir.multiplyScalar(Math.cos(th)).addScaledVector(radial, Math.sin(th));
      off.copy(radial).multiplyScalar(s.radius * Math.sqrt(Math.random()));
    } else if (s.type === 0 || s.type === 1 || s.type === 2) {     // sphere, hemisphere
      dir.set(Math.random() * 2 - 1, Math.random() * 2 - 1, Math.random() * 2 - 1);
      if (dir.lengthSq() < 1e-6) dir.copy(this.fwd);
      dir.normalize();
      if (s.type === 2 && dir.dot(this.fwd) < 0) dir.negate();
      off.copy(dir).multiplyScalar(s.radius * Math.cbrt(Math.random()));
    } else if ((s.type === 5 || s.type === 15 || s.type === 16 || s.type === 18) && d.axes?.length) {  // box, rectangle
      const k = s.type === 18 ? 2 : 3;
      for (let a = 0; a < k && a < d.axes.length; a++) {
        const f = Math.random() - 0.5;
        off.x += d.axes[a][0] * f; off.y += d.axes[a][1] * f; off.z += d.axes[a][2] * f;
      }
    } else if (s.type === 10) {                                     // circle: outwards in its plane
      dir.copy(radial);
      off.copy(radial).multiplyScalar(s.radius * Math.sqrt(Math.random()));
    }
    const sp = rand(d.speed);
    this.p[o] = d.pos[0] + off.x; this.p[o + 1] = d.pos[1] + off.y; this.p[o + 2] = d.pos[2] + off.z;
    this.v[o] = dir.x * sp; this.v[o + 1] = dir.y * sp; this.v[o + 2] = dir.z * sp;
    this.age[i] = 0;
    this.life[i] = Math.max(0.05, rand(d.life));
    this.size0[i] = rand(d.size);
    const sh = d.sheet;
    // the start frame is kept as a share of the sheet's frames (Unity's startFrame curve: 0.4375 = frame 7 of 16)
    const frames = sh ? (sh.row >= 0 ? sh.x : sh.x * sh.y) : 1;
    this.frame0[i] = sh ? Math.min(frames - 1, Math.floor(rand(sh.start) * frames)) : 0;
  }

  /** Move every particle on by dt seconds, start new ones at the rate, and write the buffers. */
  step(dt: number) {
    const d = this.def, n = this.n, g = d.gravity, vel = d.velocity;
    this.acc += d.rate * dt;
    for (let i = 0; i < n && this.acc >= 1; i++) if (this.age[i] >= this.life[i]) { this.spawn(i); this.acc -= 1; }
    if (this.acc > 1) this.acc = 1;   // the pool is full: drop the rest rather than burst later
    const sh = d.sheet, frames = sh ? (sh.row >= 0 ? sh.x : sh.x * sh.y) : 1, row0 = sh && sh.row >= 0 ? sh.row * sh.x : 0;
    for (let i = 0; i < n; i++) {
      const o = i * 3, c = i * 4;
      if (this.age[i] >= this.life[i]) { this.sz[i] = 0; this.col[c + 3] = 0; continue; }
      this.age[i] += dt;
      const t = this.age[i] / this.life[i];
      this.v[o] += g[0] * dt; this.v[o + 1] += g[1] * dt; this.v[o + 2] += g[2] * dt;
      this.p[o] += (this.v[o] + (vel ? vel[0] : 0)) * dt;
      this.p[o + 1] += (this.v[o + 1] + (vel ? vel[1] : 0)) * dt;
      this.p[o + 2] += (this.v[o + 2] + (vel ? vel[2] : 0)) * dt;
      this.sz[i] = this.size0[i] * sample(d.size_curve, t);
      const k = Math.min(1, Math.max(0, t)) * (d.color_curve.length - 1), j = Math.floor(k), f = k - j;
      const a = d.color_curve[j] ?? [1, 1, 1, 1], b = d.color_curve[Math.min(j + 1, d.color_curve.length - 1)] ?? a;
      for (let q = 0; q < 4; q++) this.col[c + q] = (d.color[q] ?? 1) * (a[q] + (b[q] - a[q]) * f);
      if (sh) {
        const over = sample(sh.over, t) * sh.cycles;
        this.fr[i] = row0 + ((this.frame0[i] + Math.floor((over - Math.floor(over)) * frames)) % frames);
      }
    }
    const geo = this.points.geometry;
    for (const name of ['position', 'aColor', 'aSize', 'aFrame']) (geo.getAttribute(name) as BufferAttribute).needsUpdate = true;
  }

  dispose() { this.disposed = true; this.points.geometry.dispose(); this.mat.dispose(); }
}
