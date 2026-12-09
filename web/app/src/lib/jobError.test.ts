import { describe, expect, it } from 'vitest';
import type { Job } from '../helper/client';
import { gameReaderNote, helperError, jobError } from './jobError';

const ok = (name: string, detail = '') => ({ name, ok: true, detail, at: 1, secs: 1 });
const fail = (name: string, detail: string) => ({ name, ok: false, detail, at: 2, secs: 1 });

// job 20261204-143646-harvest-9ca03b (4 Dec 14:37): the layout written, then stopped at the aim
const job1436: Job = {
  id: '20261204-143646-harvest-9ca03b', kind: 'harvest', status: 'failed', log: [],
  steps: [ok('write the save'), ok('harvest mode'),
    fail('aim', 'cursor at (492, 1154): only 0 preview dots within 0.3 tile of the plan\'s predicted preview (need 3 to fit). Not launched; frame aim.png and aim-retry.png (from the next pixel) kept with the job')],
  result: { written: true, save_changed: true },
};

describe('jobError', () => {
  it('says the 4 Dec failure in one plain line, the helper\'s words under More info', () => {
    const e = jobError(job1436)!;
    expect(e.what).toBe('The helper could not check the aim line on the screen');
    expect(e.means).toMatch(/new layout is in your save but nothing was launched/);
    expect(e.todo).toMatch(/Report a bug/);
    expect(e.line).toBe(`${e.what}. ${e.means} ${e.todo}`);
    expect(e.line).not.toMatch(/preview dots|tile|aim\.png/);
    expect(e.technical).toMatch(/^aim: cursor at \(492, 1154\): only 0 preview dots/);
  });

  it('nothing changed: the save is as it was', () => {
    const j: Job = { ...job1436, result: {}, steps: [fail('harvest mode', 'the Harvest button is dimmed: no harvest is available now')] };
    const e = jobError(j)!;
    expect(e.what).toBe('No harvest is ready in the game yet');
    expect(e.means).toBe('Nothing was changed or launched: your save is as it was.');
    expect(e.todo).toMatch(/Harvest button lights up/);
  });

  it('after the launch: check the game, nothing tried again', () => {
    const j: Job = { ...job1436, steps: [ok('launch'), fail('read the result', 'the summary did not show within 60 s')] };
    const e = jobError(j)!;
    expect(e.means).toBe('The harvest already ran in the game.');
    expect(e.todo).toMatch(/Check the game/);
  });

  it('an unknown failure names its step', () => {
    const e = jobError({ ...job1436, result: {}, steps: [fail('worker order', 'something new')] })!;
    expect(e.what).toMatch(/^The helper stopped at “/);
    expect(e.technical).toBe('worker order: something new');
  });

  it('a job that did not fail has no error', () => {
    expect(jobError({ ...job1436, status: 'done' })).toBeNull();
  });
});

describe('a screen the helper does not know', () => {
  const failed = (detail: string) => jobError({ id: 'j', kind: 'buy', status: 'failed',
    steps: [{ name: 'save through the pause menu', ok: false, detail }], log: [], result: {} } as never)!;
  it('is not recognised, not the main menu (a player\'s Buy job, 8 December)', () => {
    const e = failed("the game shows a screen this step does not know (it reads 'unknown': not the town, harvest mode, "
      + 'the pause menu or the main menu); no key pressed');
    expect(e.line).toBe('The game showed a screen the helper does not recognise. Nothing was changed: your save is as it was. '
      + 'If a game menu is open, close it (its X button), then try again with the game in front.');
  });
  it('the guard\'s stops in the pause menu (a player\'s harvest, 8 December 21:11)', () => {
    expect(failed('someone used the mouse, keyboard or a controller on the game PC while the helper was in the game\'s '
      + 'pause menu, so it stopped before its next click (game PC: steps: UserActive: the cursor moved from 1280,830 to '
      + '1290,640 before the click: not clicked)').what).toBe('The mouse or keyboard was used while the helper was working');
    expect(failed('another window came in front of the game while the helper was in its pause menu, so it stopped before '
      + 'its next click (game PC: steps: GameNotFront: the game is no longer the foreground window)').what)
      .toBe('The game window was not in front');
  });
  it('the helper\'s own plain words are the line, its detail under More info (9 Dec)', () => {
    const plain = 'The game did not react to the helper\'s click in its pause menu. Nothing was changed. Close the pause '
      + 'menu in the game, then try again.';
    const e = jobError({ id: 'j', kind: 'harvest', status: 'failed', log: [], result: {},
      steps: [{ name: 'save through the pause menu', ok: false, plain, detail: 'the pause screen is still showing 4 s after its click' }] })!;
    expect(e.line).toBe(plain);
    expect(e.technical).toBe('save through the pause menu: the pause screen is still showing 4 s after its click');
  });
  it('after a launch the plain words still say the harvest ran', () => {
    const plain = 'A harvest summary in the game did not close when the helper clicked its Cool button twice. Close it in the game.';
    const e = jobError({ id: 'j', kind: 'harvest', status: 'failed', log: [], result: { written: true, save_changed: true },
      steps: [{ name: 'launch', ok: true, detail: '' }, { name: 'summary', ok: false, plain, detail: 'the harvest summary did not close' }] })!;
    expect(e.line).toBe(`${plain} The harvest already ran in the game. Check the game; nothing is tried again on its own.`);
  });
  it('says main menu only when the step read it', () => {
    expect(failed('the main menu is showing: press Continue').what).toBe('The game was at its main menu');
    expect(failed('still not at the main menu after [None]; stopped').what).not.toBe('The game was at its main menu');
  });
});

describe('helperError', () => {
  it('a request error in plain words', () => {
    const e = helperError('game PC: aim_write: AimStop: someone moved the mouse');
    expect(e.what).toMatch(/mouse or keyboard was used/);
    expect(e.technical).toBe('game PC: aim_write: AimStop: someone moved the mouse');
  });
  it('a helper lost mid-job: the antivirus line and its help', () => {
    const e = helperError('Lost touch with the helper while it harvested: The helper is not answering on this PC. Start it, then try again.');
    expect(e.line).toMatch(/antivirus may have stopped it: allow ballxpit-helper\.exe/);
    expect(e.help).toMatch(/faq\.md#my-antivirus-stopped-the-helper$/);
    expect(helperError('Lost touch with the helper: The helper is slow to answer: no answer in time.').help).toBeUndefined();
  });
  it('an unknown one still says what to do', () => {
    expect(helperError('???').line).toMatch(/Try again; if it stops again, press Report a bug\./);
  });
});

describe('the game reader line (a player\'s jobs, 8 December)', () => {
  const said = 'Your antivirus blocked the helper\'s game reader: allow ballxpit-helper.exe in it and add the folders '
    + 'C:\\Users\\p\\ballxpit-helper and C:\\Users\\p\\AppData\\Local\\ballxpit-helper to its exceptions, then restart the helper';
  const job = (status: Job['status']): Job => ({ ...job1436, status, result: { game_reader: said } });
  it('is a note, not an alert, under a job that worked', () => {
    const n = gameReaderNote(job('done'))!;
    expect(n.alert).toBe(false);
    expect(n.line).toMatch(/^It worked without the helper's game reader/);
    expect(n.line).toMatch(/ballxpit-helper\.exe.*AppData\\Local\\ballxpit-helper to its exceptions, then restart the helper\.$/);
  });
  it('is an alert beside a failed job, and nothing while it runs or without it', () => {
    expect(gameReaderNote(job('failed'))).toEqual({ line: `${said}.`, alert: true });
    expect(gameReaderNote(job('running'))).toBeNull();
    expect(gameReaderNote({ ...job1436, status: 'done', result: {} })).toBeNull();
  });
});
