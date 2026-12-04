// Try the demo: the bundled sample town holds nothing personal and is a save the engine reads and the save writer
// accepts; the demo starts with no file, simulates the helper only when asked, and typing "demo" is not a way in.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { newEngine } from '../engine/test-engine';

const FIXTURE = fileURLToPath(new URL('../data/demo-town.yankai', import.meta.url));
const bytes = new Uint8Array(readFileSync(FIXTURE));

/** Text runs, as scripts/make-demo-save.mjs finds them: ASCII (4+) and UTF-16LE (3+) printable characters. */
function textRuns(b: Uint8Array): string[] {
  const runs: string[] = [];
  let cur = '';
  for (const x of b) { if (x >= 0x20 && x < 0x7f) cur += String.fromCharCode(x); else { if (cur.length >= 4) runs.push(cur); cur = ''; } }
  if (cur.length >= 4) runs.push(cur);
  for (const off of [0, 1]) {
    cur = '';
    for (let i = off; i + 1 < b.length; i += 2) {
      const c = b[i] | (b[i + 1] << 8);
      if (c >= 0x20 && c < 0x7f) cur += String.fromCharCode(c); else { if (cur.length >= 3) runs.push(cur); cur = ''; }
    }
    if (cur.length >= 3) runs.push(cur);
  }
  return runs;
}
// Generic personal-data markers; private names come from DEMO_PRIVATE_NAMES (set locally, never in the public tree).
const EXTRA = (process.env.DEMO_PRIVATE_NAMES || '').split(',').map((s) => s.trim()).filter(Boolean);
const PERSONAL = new RegExp(['[A-Za-z]:\\\\', '\\\\', '\\/', '@', 'users', 'appdata', 'steam', ...EXTRA].join('|'), 'i');

describe('the sample town', () => {
  it('holds no names or paths', () => {
    const runs = textRuns(bytes);
    expect(runs.length).toBeGreaterThan(50); // the game's own field names are there to read
    expect(runs.filter((r) => PERSONAL.test(r.slice(0, -1)))).toEqual([]);
    // the check itself catches a path
    expect(textRuns(new TextEncoder().encode('xx C:\\Users\\someone\\x yy')).some((r) => PERSONAL.test(r.slice(0, -1)))).toBe(true);
  });

  it('is a save the engine reads and the save writer accepts', async () => {
    const eng = await newEngine();
    const town = eng.readSaveWithLaunch(bytes).town as { cur_day: number; buildings: { id: number; x: number; y: number; rotation: number }[] };
    expect(town.buildings.length).toBeGreaterThan(20);
    expect(town.cur_day).toBeGreaterThan(0);
    const same = eng.checkPlan(bytes, { final: town.buildings.map((b) => ({ id: b.id, pos: [b.x, b.y, b.rotation] as [number, number, number] })) });
    expect(same.ok).toBe(true);
    expect(same.changes).toEqual([]);
  });
});

const { load } = vi.hoisted(() => ({
  load: vi.fn(async (_b: Uint8Array) => ({ town: { cur_day: 28, buildings: [] }, map: { buildings: [{ id: 1, type: 'kBoneyard', x: 1, y: 1, rot: 0 }] }, econ: null })),
}));
vi.mock('../engine', () => ({
  engine: { load, evaluate: vi.fn(async () => ({ score: { total: 1, metrics: [] } })), econ: vi.fn(async () => null), search: vi.fn() },
}));

describe('starting the demo', () => {
  let S: typeof import('../state');
  let D: typeof import('./demo');
  beforeAll(async () => {
    globalThis.fetch = vi.fn(async () => new Response(bytes as BlobPart)) as typeof fetch;
    S = await import('../state');
    D = await import('./demo');
  });

  it('loads the bundled town with no file, in Manual without a helper', async () => {
    await D.startDemo('manual');
    expect(load).toHaveBeenCalledTimes(1);
    expect(Buffer.compare(load.mock.calls[0][0], bytes)).toBe(0); // toEqual on this many bytes takes seconds
    expect(S.demo.value).toBe(true);
    expect(S.fileName.value).toBe(D.DEMO_FILE);
    expect(S.simHelper.value).toBe(false);
    expect(S.helper.value).toBeNull();
    expect(location.hash).toBe('#/town');
  });

  it('simulates the helper in Fully automated, clearly as a mock', async () => {
    D.setDemoMode('auto');
    expect(S.playMode.value).toBe('auto');
    expect(S.aimMode.value).toBe('scripted');
    expect(S.helper.value?.mock).toBe(true);
    await vi.waitFor(() => expect(S.helperStatus.value?.version).toBe('demo'));
    D.setDemoMode('manual');
    expect(S.helper.value).toBeNull();
    expect(S.helperStatus.value).toBeNull();
  });

  it('does not open the demo helper for a typed "demo" token', async () => {
    const net = vi.fn(async () => { throw new TypeError('offline'); });
    globalThis.fetch = net as typeof fetch;
    await S.connectHelper('demo');
    // a token typed during the demo waits: no helper of the player's is asked while the sample town is open
    expect(S.helper.value).toBeNull();
    expect(net).not.toHaveBeenCalled();
    // once the demo ends it is the real helper, never the simulated one
    D.endDemo();
    expect(S.helper.value?.mock).toBe(false);
    await vi.waitFor(() => expect(net).toHaveBeenCalled());
    expect(S.helperStatus.value).toBeNull();
    S.forgetHelper();
    globalThis.fetch = vi.fn(async () => new Response(bytes as BlobPart)) as typeof fetch;
  });

  it('leaving puts the sample town away', () => {
    D.leaveDemo();
    expect(S.demo.value).toBe(false);
    expect(S.map.value).toBeNull();
    expect(S.town.value).toBeNull();
    expect(location.hash).toBe('#/start');
  });

  it('a second walk-through searches afresh: nothing from the first one comes back', async () => {
    const found = {
      layout: { 1: { x: 4, y: 4, rot: 0 } }, planned: [], iters: 9, movesPerSec: 1, launch: { x: 1, aim: [0, 1] },
      evaluation: { score: { total: 9 }, save: { total: 1 }, sim: { aimMode: 'human' } },
    } as never;
    // the first walk-through: its search found a layout, and Apply put it into the editor
    await D.startDemo('manual');
    S.proposal.value = found;
    D.goDemoStep(D.DEMO_STEPS.findIndex((s) => s.id === 'apply'));
    expect(D.demoApplied.value).toBe(found);
    expect(S.proposal.value).toBeNull();
    D.leaveDemo();
    expect(D.demoApplied.value).toBeNull();
    // the second: Next from Town starts the live search instead of bringing back the first one's result
    await D.startDemo('manual');
    expect(D.demoApplied.value).toBeNull();
    expect(D.demoStep.value).toBe(0);
    D.goDemoStep(1);
    expect(S.proposal.value).toBeNull();
    expect(D.demoSearchRequest.value).toBe(1);
    expect(location.hash).toBe('#/optimise');
    D.leaveDemo();
    expect(D.demoSearchRequest.value).toBe(0);
  });
});
