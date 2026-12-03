// The start page reserves the intro map's box from INTRO_AR before intro.json arrives (intro.css): if the bundled town
// changes shape, the constant must change with it or the panel jumps when the data lands (layout shift).
import { describe, expect, it } from 'vitest';
import raw from '../data/intro.json';
import { INTRO_AR, type IntroData } from './intro';
import { viewBox } from './scene';

describe('INTRO_AR', () => {
  it('is the bundled map\'s width over its height, as MapView draws it compact', () => {
    const v = viewBox((raw as unknown as IntroData).map);
    const vw = v.x1 - v.x0 + 0.35 + 0.35, vh = v.y1 - v.y0 + 0.3 + 0.9; // MapView: M = 0.35 compact, + 0.35; 0.3 + 0.9
    expect(INTRO_AR).toBeCloseTo(vw / vh, 6);
  });
});
