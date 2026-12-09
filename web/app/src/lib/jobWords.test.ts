import { describe, expect, it } from 'vitest';
import type { JobStep } from '../helper/client';
import { aboutTime, currentWords, doneSign, handsOffFor, secondsLeft, stagesOf, stepWords } from './jobWords';

const done = (...names: string[]): JobStep[] => names.map((name) => ({ name, ok: true, detail: '' }));
describe('a helper job in words', () => {
  it('names the steps, and never shows a number for one it does not know', () => {
    expect(stepWords('write the save')).toBe('Writing the layout');
    expect(stepWords('save after the harvest')).toBe('Reading what came in');
    expect(stepWords('polish the aim')).toBe('Polish the aim');
    expect(stepWords('')).toBe('Working');
  });
  it('says what a running job is doing now', () => {
    expect(currentWords({ kind: 'harvest', steps: [] })).toBe('Reading your save');
    expect(currentWords({ kind: 'harvest', steps: done('read the save') })).toBe('Checking the harvest is ready');
    expect(currentWords({ kind: 'harvest', steps: done('read the save', 'harvest ready') })).toBe('Closing the game');
    expect(currentWords({ kind: 'now', steps: [] })).toBe('Checking the harvest is ready');
    expect(currentWords({ kind: 'now', steps: done('harvest ready') })).toBe('Finding the game');
    expect(currentWords({ kind: 'harvest', steps: done('read the save', 'aim') })).toBe('Launching');
    expect(currentWords({ kind: 'now', steps: done('copy the save') })).toBe('Finding a better layout');
    expect(currentWords({ kind: 'harvest', steps: done('save after the harvest') })).toBe('Finishing');
    expect(currentWords({ kind: 'apply', steps: done('something new') })).toBe('Working');
  });
});

describe('the stages of a run', () => {
  const now = (o: Parameters<typeof stagesOf>[0]) => stagesOf(o).find((s) => s.state === 'now')?.title;
  const run = (kind: 'harvest' | 'now' | 'apply', ...names: string[]) => ({ kind, status: 'running' as const, steps: done(...names) });
  it('follows the steps of a helper that sends no plan', () => {
    expect(now(run('harvest'))).toBe('Saving your game');
    expect(now(run('harvest', 'read the save'))).toBe('Closing the game');
    expect(now(run('harvest', 'read the save', 'quit the game'))).toBe('Backing up your save');
    expect(now(run('harvest', 'read the save', 'quit the game', 'back up the save folder', 'build the new save'))).toBe("Re-arranging your town's layout");
    expect(now(run('harvest', 'read the save', 're-check before replacing'))).toBe('Moving your character into position');
    expect(now(run('harvest', 'read the save', 'town loaded', 'harvest mode'))).toBe('Lining up the view');
    expect(now(run('harvest', 'worker order'))).toBe('Aiming');
    expect(now(run('harvest', 'aim'))).toBe('Launching');
    expect(now(run('harvest', 'launch'))).toBe('Harvesting');
    expect(now(run('now', 'copy the save'))).toBe('Searching for a better layout');
    expect(now(run('apply', 'town loaded'))).toBe('Loading your town'); // the last stage, until the job ends
  });
  it('uses the helper\'s own plan and place when it sends them', () => {
    const plan = [{ id: 'close', text: 'Closing the game', secs: 1 }, { id: 'aim', text: 'Aiming', secs: 3 }, { id: 'polish', text: 'Something new', secs: 4 }];
    const j = { ...run('harvest', 'read the save'), plan, now: { id: 'polish', text: 'Something new', since: 0, n: 3, of: 3, left: 4 } };
    expect(now(j)).toBe('Something new');
    expect(stagesOf(j).map((s) => s.state)).toEqual(['done', 'done', 'now']);
    expect(secondsLeft(j, 99)).toBe(4);
  });
  it('is all done when the job ends, and a failed step marks its own stage', () => {
    expect(stagesOf({ kind: 'harvest', status: 'done', steps: [] }).every((s) => s.state === 'done')).toBe(true);
    const f = stagesOf({ kind: 'harvest', status: 'failed', steps: [...done('read the save', 'worker order'), { name: 'aim', ok: false, detail: 'x' }] });
    expect(f.find((s) => s.state === 'failed')?.title).toBe('Aiming');
    expect(f.slice(f.findIndex((s) => s.state === 'failed') + 1).every((s) => s.state === 'wait')).toBe(true);
  });
  it('counts the time down', () => {
    expect(secondsLeft(run('harvest'), 0)).toBe(83);
    expect(secondsLeft(run('harvest'), 4)).toBe(79);
    expect(secondsLeft({ kind: 'harvest', status: 'running', steps: [{ name: 'launch', ok: true, detail: '', at: 50 }] }, 60)).toBe(21);
    expect(secondsLeft(run('now'), 0)).toBe(203);
    expect([aboutTime(203), aboutTime(83), aboutTime(33), aboutTime(3)]).toEqual(['about 3 minutes', 'about 1 minute', 'about 40 seconds', 'about 5 seconds']);
    expect([handsOffFor(44.2), handsOffFor(0), handsOffFor(89), handsOffFor(130), handsOffFor(180)]).toEqual(['~45 s', '~1 s', '~89 s', '~2 min 10 s', '~3 min']);
  });
});

describe('the sign that a run has finished', () => {
  const plan = [{ id: 'aim', text: 'Aiming', secs: 3 }];
  const esc = { overlay: true, controls: { new_layout: true, auto_harvest: true, done_escape: true } };
  it('promises only what the helper says it does', () => {
    // the game is left running at the end, never paused (4 Dec): no pause menu promised, with or without done_escape
    expect(doneSign({ kind: 'harvest', plan }, esc, false)).toContain('green');
    expect(doneSign({ kind: 'apply', plan }, esc, false)).toContain('green');
    expect(doneSign({ kind: 'harvest', plan }, esc, true)).toContain('green');
    expect(doneSign({ kind: 'restore', plan }, esc, false)).toContain('green');
    expect(doneSign({ kind: 'harvest', plan }, { ...esc, overlay: false }, true)).toBeNull();
    expect(doneSign({ kind: 'harvest' }, {}, false)).toBeNull(); // an older helper
    expect(doneSign({ kind: 'harvest' }, null, false)).toBeNull();
  });
});
