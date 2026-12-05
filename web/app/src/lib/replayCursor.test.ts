// The replay's cursor (what the harvest replay draws each frame) gives exactly replayFrame's picture and numbers at every
// moment, played forward at frame steps, scrubbed back, jumped ahead and run past the end, on the intro's real harvests.
import { describe, expect, it, vi } from 'vitest';
vi.mock('../engine', () => ({ engine: {} }));

import raw from '../data/intro.json';
import type { IntroData } from './intro';
import { ReplayCursor, replayFrame, toReplay } from './replay';

const d = raw as unknown as IntroData;

describe('ReplayCursor', () => {
  for (const s of ['before', 'after'] as const) {
    const rep = toReplay(d[s].harvest, null);
    const bs = d[s].buildings;
    it(`matches replayFrame frame by frame (${s}: ${rep.events.length} events)`, () => {
      const cur = new ReplayCursor(rep, bs);
      const ts: number[] = [];
      for (let t = 0; t <= rep.duration + 0.5; t += 1 / 60) ts.push(t);
      // scrubbed back, jumped ahead, the same moment twice
      ts.push(rep.duration / 3, rep.duration / 3, rep.duration * 0.9, 0, rep.duration / 2, rep.duration + 2);
      let checked = 0;
      for (const t of ts) {
        expect(cur.at(t)).toEqual(replayFrame(rep, t, bs));
        checked++;
      }
      expect(checked).toBeGreaterThan(100);
      expect(replayFrame(rep, rep.duration, bs).bounces).toBeGreaterThan(0);
    }, 60000);
  }
});
