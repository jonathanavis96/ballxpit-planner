import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { oneRunSeed } from './local';

// engine-rs onesearch.rs is the one search's seed list; the page runs its first seeds, one per core
const rs = readFileSync(new URL('../../../../engine-rs/engine/src/onesearch.rs', import.meta.url), 'utf8');

describe('the one search on the page', () => {
  it('has no seed that searches by hand in helper aim (onesearch.rs test): every seed scores the one exact run', () => {
    expect(rs).toContain('assert!(s16.iter().all(|x| !x.hand));');
    expect(Array.from({ length: 16 }, (_, k) => oneRunSeed({ aim: 'scripted' }, k)).every(Boolean)).toBe(true);
    expect(oneRunSeed({ aim: 'human' }, 15)).toBe(false);
  });
});
