import { describe, expect, it, vi } from 'vitest';
import { BoxGeometry, Group, Mesh, MeshBasicMaterial, Raycaster, Scene, Texture, Vector3 } from 'three';
import { coverVisible, freeScene, gameCamera, gameMaterial, GameModels, moverAngle, stageOf } from './scene3d';
import { DoubleSide } from 'three';
import { Emitter, type EffectDef } from './effects';

describe('the game scene in the 3D view', () => {
  it('shows a chunk cover as the game does (BaseGridMgr.RefreshChunkCovers)', () => {
    const bought = new Set(['2,0', '2,1']);
    expect(coverVisible('base:2,1', bought)).toBe(false);
    expect(coverVisible('base:1,1', bought)).toBe(true);
    expect(coverVisible('vert:2,1', bought)).toBe(false);   // between (1, 1) and (2, 1)
    expect(coverVisible('vert:1,3', bought)).toBe(true);
    expect(coverVisible('horz:2,1', bought)).toBe(false);   // between (2, 0) and (2, 1)
    expect(coverVisible('corner:3,1', bought)).toBe(false);
    expect(coverVisible('corner:4,4', bought)).toBe(true);
    expect(coverVisible('nonsense', bought)).toBe(true);
  });

  it('picks a resource tile growth stage from the stock left', () => {
    expect(stageOf(0)).toBe(0);
    expect(stageOf(0.2)).toBe(1);
    expect(stageOf(1 / 3)).toBe(1);
    expect(stageOf(0.5)).toBe(2);
    expect(stageOf(1)).toBe(3);
  });

  it('turns moving parts as the game does', () => {
    const spin = { spin: { deg_s: -60 } };
    expect(moverAngle(spin, 1)).toBeCloseTo((-60 * Math.PI) / 180);
    // the gold mine: out over deg / speed seconds, a wait, back, a wait
    const swing = { swing: { deg: 100, deg_s: 100, wait_s: 3 } };
    expect(moverAngle(swing, 0)).toBeCloseTo(0);
    expect(moverAngle(swing, 1)).toBeCloseTo((100 * Math.PI) / 180);
    expect(moverAngle(swing, 2.5)).toBeCloseTo((100 * Math.PI) / 180);
    expect(moverAngle(swing, 5)).toBeCloseTo(0);
    expect(moverAngle(swing, 4.5)).toBeCloseTo((50 * Math.PI) / 180);
  });

  it('plays an effect: particles start at the rate, rise, fade and stay within the pool', () => {
    const def: EffectDef = {
      pos: [0, 1, 0], dir: [0, 1, 0], texture: null, additive: false, life: [1, 1], speed: [2, 2], size: [0.5, 0.5],
      rate: 10, max: 12, gravity: [0, 0, 0], shape: { type: 4, radius: 0, angle: 0 }, color: [1, 1, 1, 1],
      size_curve: [1, 1, 1, 1, 1], color_curve: [[1, 1, 1, 1], [1, 1, 1, 0.75], [1, 1, 1, 0.5], [1, 1, 1, 0.25], [1, 1, 1, 0]], loop: true,
    };
    const e = new Emitter(def, null);
    const pos = e.points.geometry.getAttribute('position').array as Float32Array;
    const col = e.points.geometry.getAttribute('aColor').array as Float32Array;
    const live = [...col].filter((_, i) => i % 4 === 3).filter((a) => a > 0);
    expect(live.length).toBeGreaterThan(5);             // warmed up: already smoking
    expect(live.length).toBeLessThanOrEqual(12);
    let top = 0;
    for (let i = 1; i < pos.length; i += 3) top = Math.max(top, pos[i]);
    expect(top).toBeGreaterThan(1.5);                    // risen along +Y at 2 tiles a second
    expect(top).toBeLessThanOrEqual(3.01);               // at most a life (1 s) up
    // smoke never takes a click meant for a building
    const hits: unknown[] = [];
    e.points.raycast(new Raycaster(new Vector3(0, 1.5, 5), new Vector3(0, 0, -1)), hits as never);
    expect(hits).toEqual([]);
    e.dispose();
  });
});

/** A GLB with one empty node: enough for GLTFLoader. */
function tinyGlb(): ArrayBuffer {
  const json = new TextEncoder().encode(JSON.stringify({ asset: { version: '2.0' }, scene: 0, scenes: [{ nodes: [0] }], nodes: [{ name: 'n' }] }));
  const pad = (4 - (json.length % 4)) % 4;
  const len = 12 + 8 + json.length + pad;
  const buf = new ArrayBuffer(len);
  const dv = new DataView(buf);
  dv.setUint32(0, 0x46546c67, true); dv.setUint32(4, 2, true); dv.setUint32(8, len, true);
  dv.setUint32(12, json.length + pad, true); dv.setUint32(16, 0x4e4f534a, true);
  new Uint8Array(buf, 20).set(json);
  for (let i = 0; i < pad; i++) dv.setUint8(20 + json.length + i, 0x20);
  return buf;
}

describe('game models the helper could not give at first', () => {
  it('are asked again after 30 s, then later, and drawn when they arrive', async () => {
    vi.useFakeTimers();
    try {
      let calls = 0;
      const src = {
        types: new Set(['kFarm']), scene: null,
        model: vi.fn(async () => { if (++calls < 3) throw new Error('busy'); return tinyGlb(); }),
        texture: vi.fn(async () => new Blob()),
      };
      const ready = vi.fn();
      const lib = new GameModels(src, ready);
      expect(lib.at('kFarm', 1)).toBeNull();
      await vi.advanceTimersByTimeAsync(0);
      expect(src.model).toHaveBeenCalledTimes(1);
      expect(lib.at('kFarm', 1)).toBeNull();           // the page's own model meanwhile, not asked again at once
      expect(src.model).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(30_000);
      expect(src.model).toHaveBeenCalledTimes(2);       // 30 s later
      await vi.advanceTimersByTimeAsync(30_000);
      expect(src.model).toHaveBeenCalledTimes(2);       // then a minute after that
      await vi.advanceTimersByTimeAsync(30_000);
      expect(src.model).toHaveBeenCalledTimes(3);
      expect(ready).toHaveBeenCalledTimes(1);
      expect(lib.at('kFarm', 1)).not.toBeNull();
      await vi.advanceTimersByTimeAsync(20 * 60_000);
      expect(src.model).toHaveBeenCalledTimes(3);       // whole: not asked again
      lib.dispose();
    } finally { vi.useRealTimers(); }
  });

  it('the game\'s art is drawn unlit, cut out where the texture is empty, from both sides', () => {
    const m = gameMaterial(null);
    expect([m.type, m.alphaTest, m.side, m.fog]).toEqual(['MeshBasicMaterial', 0.5, DoubleSide, false]);
  });

  it('the game\'s camera is steep over a small town, leans back over a big one, and has all of it in view', () => {
    const small = gameCamera(9, 9, 1.3), big = gameCamera(21, 30, 1.3);
    expect(small.tilt).toBe(20);
    expect(big.tilt).toBe(45);
    expect(gameCamera(9, 9, 0.5).d).toBeGreaterThan(small.d);          // a narrow phone: further off
    for (const [w, h, c] of [[9, 9, small], [21, 30, big]] as const) {
      const t = (c.tilt * Math.PI) / 180, half = Math.tan((12.25 * Math.PI) / 180);
      const depth = c.d - h * Math.sin(t);                             // the near edge, the biggest on screen
      expect((h * Math.cos(t)) / depth).toBeLessThanOrEqual(half + 1e-9);
      expect(w / depth).toBeLessThanOrEqual(half * 1.3 + 1e-9);
    }
  });
});

describe('a closed view', () => {
  it("frees its scene's geometry, materials and their textures, since the renderer is kept for the next view", () => {
    const scene = new Scene(), geo = new BoxGeometry(1, 1, 1), tex = new Texture(), mat = new MeshBasicMaterial({ map: tex });
    const freed: string[] = [];
    geo.addEventListener('dispose', () => freed.push('geometry'));
    mat.addEventListener('dispose', () => freed.push('material'));
    tex.addEventListener('dispose', () => freed.push('texture'));
    const inner = new Group();
    inner.add(new Mesh(geo, mat));
    scene.add(inner);
    freeScene(scene);
    expect(freed.sort()).toEqual(['geometry', 'material', 'texture']);
  });
});
