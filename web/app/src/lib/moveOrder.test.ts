import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { MapInfo } from '../engine';

const overlapOrder = vi.fn(() => [{ id: 1 }]);
vi.mock('./sequence', () => ({ overlapOrder }));

class W {
  static last: W;
  static answer: unknown = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onerror: ((e: { message: string }) => void) | null = null;
  dead = false;
  constructor() { W.last = this; }
  postMessage() { if (W.answer) setTimeout(() => { if (!this.dead) this.onmessage?.({ data: W.answer }); }, 1); }
  terminate() { this.dead = true; }
}
const map = {} as MapInfo;

describe('moveOrder', () => {
  beforeEach(() => { (globalThis as { Worker?: unknown }).Worker = W; W.answer = null; vi.spyOn(console, 'warn').mockImplementation(() => undefined); });
  afterEach(() => { vi.restoreAllMocks(); });

  it("gives the worker's order and ends the worker", async () => {
    const { moveOrder } = await import('./moveOrder');
    W.answer = { steps: [{ id: 7 }] };
    const r = await moveOrder(map, [], {}).done;
    expect(r).toEqual({ ok: true, steps: [{ id: 7 }] });
    expect(W.last.dead).toBe(true);
  });

  it('a worker that finds none, or does not answer in time, is ended: the order that overlaps least', async () => {
    const { moveOrder } = await import('./moveOrder');
    W.answer = { error: 'no free parking spot' };
    expect(await moveOrder(map, [], {}).done).toMatchObject({ ok: false, steps: [{ id: 1 }] });
    W.answer = null;
    expect(await moveOrder(map, [], {}, 20).done).toMatchObject({ ok: false, steps: [{ id: 1 }] });
    expect(W.last.dead).toBe(true);
  });

  it('stop ends the worker', async () => {
    const { moveOrder } = await import('./moveOrder');
    const o = moveOrder(map, [], {});
    o.stop();
    expect(W.last.dead).toBe(true);
  });
});
