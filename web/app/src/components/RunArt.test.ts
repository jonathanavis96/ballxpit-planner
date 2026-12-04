import { readFileSync } from 'node:fs';
import { h } from 'preact';
import { renderToString } from 'preact-render-to-string';
import { describe, expect, it } from 'vitest';
import { RunArt } from './RunArt';

// the ids the helper names its steps by (helper/steps.py STEPS): the overlay on the game PC and this page show the same
const helperSteps = (): string[] => {
  const src = readFileSync(new URL('../../../../helper/steps.py', import.meta.url), 'utf8');
  const block = src.slice(src.indexOf('STEPS = {'), src.indexOf('}', src.indexOf('STEPS = {')));
  return [...block.matchAll(/^\s+"([a-z]+)":/gm)].map((m) => m[1]!);
};
const art = (id: string) => renderToString(h(RunArt, { art: id }));

describe('the run as pictures', () => {
  it('has a picture of its own for every step the helper names', () => {
    const ids = helperSteps();
    expect(ids).toEqual(expect.arrayContaining(['position', 'layout', 'aim', 'launch', 'presearch', 'wait']));
    const fallback = art('a step from a newer helper');
    for (const id of ids) expect(art(id), id).not.toBe(fallback);
  });
  it('draws the four a player asked to see as the game: launcher, buildings, aim line, ball', () => {
    expect(art('position')).toMatch(/ra-walker/);
    expect(art('layout')).toMatch(/ra-grid/);
    expect(art('aim')).toMatch(/ra-tgt[\s\S]*ra-line/);
    expect(art('launch')).toMatch(/ra-pad/);
  });
});
