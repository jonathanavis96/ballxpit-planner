// The default engine is Rust (engine-rs in WebAssembly), and every worker falls back to web/engine, saying so, when the
// WebAssembly engine fails to load or a call on it fails.
import { afterEach, describe, expect, it } from 'vitest';
import { DEFAULT_ENGINE, engineChoice } from './flags';
import { engineLabel, pickEngine, withFallback } from './rust';
import type { RustCore } from './core';

describe('engine choice', () => {
  afterEach(() => localStorage.removeItem('ballxpit.searchEngine'));

  it('defaults to Rust', () => {
    expect(DEFAULT_ENGINE).toBe('rust');
    expect(engineChoice()).toBe('rust');
  });

  it('can be switched to web/engine', () => {
    localStorage.setItem('ballxpit.searchEngine', 'ts');
    expect(engineChoice()).toBe('ts');
  });
});

describe('fallback to web/engine', () => {
  it('runs on Rust when the WebAssembly engine loads', async () => {
    const c = await pickEngine('rust', async () => ({ ok: 1 }));
    expect(c).toEqual({ engine: 'rust', wasm: { ok: 1 } });
  });

  it('falls back with a note when the WebAssembly engine fails to load', async () => {
    const c = await pickEngine('rust', async () => {
      throw new Error('engine-rs/wasm/pkg-web is not built');
    });
    expect(c.engine).toBe('ts');
    expect(c.wasm).toBeNull();
    expect(c.note).toMatch(/WebAssembly engine unavailable.*not built/);
  });

  it('does not load the WebAssembly engine when web/engine is chosen', async () => {
    let loaded = false;
    const c = await pickEngine('ts', async () => { loaded = true; });
    expect(c.engine).toBe('ts');
    expect(loaded).toBe(false);
  });

  it('runs a call on web/engine when the Rust call throws', () => {
    const R = {} as RustCore;
    const r = withFallback(R, () => { throw new Error('unreachable executed'); }, () => 'ts value');
    expect(r).toEqual({ value: 'ts value', engine: 'ts', note: expect.stringMatching(/unreachable executed/) });
    expect(withFallback(R, () => 'rust value', () => 'ts value')).toEqual({ value: 'rust value', engine: 'rust' });
    expect(withFallback(null, () => 'rust value', () => 'ts value')).toEqual({ value: 'ts value', engine: 'ts' });
  });

  it('the footer names the engine that ran', () => {
    expect(engineLabel({ choice: 'rust' })).toMatch(/^engine-rs \(Rust, WebAssembly\)/);
    expect(engineLabel({ choice: 'rust', score: { engine: 'rust' }, search: { engine: 'rust' } })).toMatch(/^engine-rs/);
    expect(engineLabel({ choice: 'rust', score: { engine: 'ts', note: 'WebAssembly engine unavailable: x' } }))
      .toMatch(/^web\/engine \(TypeScript\).*did not run.*unavailable: x/);
    expect(engineLabel({ choice: 'ts', score: { engine: 'ts' } })).toMatch(/^web\/engine.*\?engine=ts/);
  });
});
