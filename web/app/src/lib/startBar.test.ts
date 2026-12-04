// The top bar shows on every page, also before a save is loaded (the bare start page): the wordmark, the CRT switch and
// the game controls, once each, with no sheets; Harvest now there opens the save the helper finds (state.ts loadFromHelper).
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../engine', () => ({
  engineName: { value: 'test' },
  engine: { evaluate: vi.fn(async () => null), econ: vi.fn(async () => null),
    load: vi.fn(async (b: Uint8Array) => { if (!b.length) throw new Error('empty save'); return { town: { cur_day: 3 }, map: { buildings: [] }, econ: null }; }) },
}));

import { h } from 'preact';
import { renderToString } from 'preact-render-to-string';
import { App } from '../app';
import type { Helper } from '../helper/client';
import * as S from '../state';

const count = (html: string, s: string) => html.split(s).length - 1;

beforeEach(() => {
  S.map.value = null; S.town.value = null; S.original.value = null; S.loadError.value = null;
  S.helperToken.value = ''; S.helperStatus.value = null;
  (globalThis as { location: { hash: string } }).location.hash = '';
});

describe('the bare start page', () => {
  it('has one bar with every game control, the wordmark and the CRT switch, and no sheets', () => {
    const html = renderToString(h(App, {}));
    expect(count(html, '<header class="masthead is-bare">')).toBe(1);
    for (const s of ['class="game-controls"', 'Harvest now', 'New layout + harvest', 'class="gc-btn gc-autobtn"', 'class="wordmark"', 'class="crt-toggle']) expect(count(html, s), s).toBe(1);
    // the pop-up says it (SPEC-0304); the Auto-harvest button's hover card (#238, hidden until hover or focus) may too
    expect(html.replace(/<span id="gc-auto-tip"[\s\S]*?<\/span><\/span>/, '')).not.toContain('needs the helper');
    expect(html).not.toContain('aria-label="Sheets"');
    // the helper leads: Install helper (a download) is the gold button, then Load save, then the demo; its card is first
    const at = (s: string) => { const i = html.indexOf(s); expect(i, s).toBeGreaterThan(-1); return i; };
    expect(html).toMatch(/<a (?=[^>]*href="\/download\/ballxpit-helper\.exe")(?=[^>]*class="btn btn-primary btn-l hero-install")/);
    expect(at('Install helper')).toBeLessThan(at('Load save'));
    expect(at('Load save')).toBeLessThan(at('Try the demo'));
    expect(at('id="m2-h"')).toBeLessThan(at('id="m1-h"'));
    expect(html).not.toContain('gc-primary');
    expect(html).not.toContain('hero-brand');
    expect(html).not.toMatch(/fan[- ]made/i);
  });
});

describe('loadFromHelper (Harvest now with no save open)', () => {
  // the helper in use is the one the saved token names; its save is what it finds on its PC
  const use = (bytes: Uint8Array) => {
    S.helperToken.value = 'tok';
    const hp = S.helper.value as Helper;
    hp.save = vi.fn(async () => bytes);
    return hp;
  };
  it('opens the save the helper finds, and the town with it', async () => {
    const hp = use(new Uint8Array([1]));
    expect(await S.loadFromHelper(hp)).toBe(true);
    expect(S.original.value).toEqual(new Uint8Array([1]));
    expect(S.map.value).not.toBeNull();
    expect(location.hash).toBe('#/town');
  });
  it('drops the answer once the question was closed or another helper is in use', async () => {
    const hp = use(new Uint8Array([1]));
    expect(await S.loadFromHelper(hp, () => false)).toBe(false);
    const p = S.loadFromHelper(hp);
    S.helperToken.value = 'other';
    expect(await p).toBe(false);
    expect(S.original.value).toBeNull();
  });
  it('says why a save it found cannot be opened', async () => {
    expect(await S.loadFromHelper(use(new Uint8Array()))).toBe(true);
    expect(S.loadError.value).toBe('empty save');
    expect(S.original.value).toBeNull();
  });
});
