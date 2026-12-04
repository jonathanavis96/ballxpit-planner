import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { HAND_SEED, handSeed, oneRunSeed } from './local';

// engine-rs onesearch.rs is the one search's seed list; the page runs its first seeds, one per core
const rs = readFileSync(new URL('../../../../engine-rs/engine/src/onesearch.rs', import.meta.url), 'utf8');

describe('the one search on the page', () => {
  it('knows which seed searches by hand: the second "current layout" seed, the 16th (onesearch.rs test)', () => {
    expect(rs).toContain('assert!(s16[15].hand && !s16[6].hand);');
    expect(HAND_SEED).toBe(15);
    expect(handSeed({ aim: 'scripted' }, 15, 16)).toBe(true);
    expect(handSeed({ aim: 'scripted' }, 15, 8)).toBe(false); // 8 cores: no hand seed
    expect(oneRunSeed({ aim: 'scripted' }, 15, 16)).toBe(false);
    expect(oneRunSeed({ aim: 'scripted' }, 11, 16)).toBe(true);
    expect(handSeed({ aim: 'human' }, 15, 16)).toBe(false);
  });
});
