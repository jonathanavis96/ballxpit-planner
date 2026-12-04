// The top bar's game controls: shown to everyone, acting through a connected helper that offers them (else a prompt); the
// auto-harvest's status line; the helper calls behind them (POST /api/newlayout, GET/POST /api/autoharvest, the video).
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WHAT, autoShort, autoTipText, controlStates } from '../components/GameControls';
import { mockHelper, realHelper, type AutoHarvestStatus, type HelperStatus } from '../helper/client';

const status = (controls?: HelperStatus['controls']): HelperStatus => ({
  version: 't', mode: 'local', game_running: true, save_path: 'x', save_mtime: 0, save_sha1: 's', cloud_synced: null,
  backups: 0, job: null, ...(controls ? { controls } : {}),
});

describe('controlStates', () => {
  const h = realHelper('tok');
  const none = { harvest: 'no-helper', newLayout: 'no-helper', auto: 'no-helper' };
  it('every control shows; without a connected helper each opens the helper prompt', () => {
    expect(controlStates(null, null)).toEqual(none);
    expect(controlStates(h, null)).toEqual(none);
    expect(controlStates(null, status({ new_layout: true, auto_harvest: true }))).toEqual(none);
  });
  it('with a helper Harvest now acts; the rest act only when offered, else say why', () => {
    expect(controlStates(h, status())).toEqual({ harvest: 'ready', newLayout: 'not-offered', auto: 'not-offered' });
    expect(controlStates(h, status({ new_layout: true, auto_harvest: false }))).toEqual({ harvest: 'ready', newLayout: 'ready', auto: 'not-offered' });
    expect(controlStates(h, status({ new_layout: false, auto_harvest: true }))).toEqual({ harvest: 'ready', newLayout: 'not-offered', auto: 'ready' });
  });
  it('says what each control does and why one is not offered', () => {
    for (const k of ['harvest', 'newlayout', 'auto'] as const) expect(WHAT[k].does.length).toBeGreaterThan(40);
    expect(WHAT.newlayout.notOffered).toContain('Optimise');
  });
});

describe('autoTipText (the Auto-harvest button\'s hover card: the state, then why)', () => {
  const a = (x: Partial<AutoHarvestStatus>): AutoHarvestStatus => ({ on: true, supported: true, ...x });
  it('without a helper says it needs one; a helper that cannot run it says why', () => {
    expect(autoTipText('no-helper', null, null)).toEqual({ head: 'Auto-harvest: needs the helper', line: WHAT.auto.short });
    expect(autoTipText('not-offered', a({ on: false, supported: false, why_unsupported: 'needs NumPy' }), null).line).toContain('needs NumPy');
    expect(autoTipText('not-offered', null, null)).toEqual({ head: 'Auto-harvest: not on this PC', line: WHAT.auto.notOffered });
  });
  it('on or off: the short state, then the last check and why it did not harvest', () => {
    expect(autoTipText('ready', a({ on: false, reason: 'off' }), null)).toEqual({ head: 'Auto-harvest: Off', line: 'Off. Nothing happens on its own.' });
    const t = autoTipText('ready', a({ reason: 'not in front' }), null);
    expect(t.head).toBe('Auto-harvest: On · not in front');
    expect(t.line).toMatch(/not the window in front/);
  });
  it('no answer: says so, with the error', () => {
    expect(autoTipText('ready', null, 'timed out')).toEqual({ head: 'Auto-harvest: no answer', line: 'timed out' });
    expect(autoTipText('ready', null, null).line).toBe('Asking the helper…');
  });
});

describe('autoShort (the head of the Auto-harvest button\'s hover card; the full text is autoHarvestLine)', () => {
  const on = (extra: Partial<AutoHarvestStatus> = {}): AutoHarvestStatus => ({ on: true, supported: true, away_secs: 600, ...extra });
  it('says when the next harvest is due and why it waits', () => {
    expect(autoShort(on({ reason: 'not ready', harvest_due_at: '2026-12-03T13:41:51' }))).toBe('On · due 13:41');
    expect(autoShort(on({ reason: 'you are here', harvest_due_at: '2026-12-03T13:41:51' }))).toBe('On · you are here');
    expect(autoShort(on({ reason: 'harvested', last_harvest: { at: '2026-12-03T13:30:02', job: 'j', status: 'done' } }))).toBe('On · harvested 13:30');
    expect(autoShort(on({ reason: 'harvest failed' }))).toBe('On · last try stopped');
    expect(autoShort(on({ reason: 'not in front' }))).toBe('On · not in front');
    expect(autoShort(on({ reason: 'on' }))).toBe('On · on');
  });
  it('says off, the the dev PC timer, an unsupported helper and no answer yet', () => {
    expect(autoShort(on({ on: false, reason: 'off' }))).toBe('Off');
    expect(autoShort(on({ on: false, reason: 'timer' }))).toBe('Off · timer runs');
    expect(autoShort({ on: false, supported: false, why_unsupported: 'needs NumPy' })).toBe('not here');
    expect(autoShort(null)).toBe('…');
  });
});

describe('the helper calls', () => {
  afterEach(() => vi.unstubAllGlobals());
  const ok = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

  it('New layout posts only dry_run, with the token', async () => {
    const fetch = vi.fn(async () => ok({ job: '20261203-140000-now-abc123' }, 202));
    vi.stubGlobal('fetch', fetch);
    await expect(realHelper('tok').newLayout({ dry_run: true, extra: 1 } as never)).resolves.toBe('20261203-140000-now-abc123');
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('http://127.0.0.1:8766/api/newlayout');
    expect(JSON.parse(String(init.body))).toEqual({ options: { dry_run: true } });
    expect((init.headers as Record<string, string>)['X-Helper-Token']).toBe('tok');
  });

  it('the auto-harvest switch posts on/off', async () => {
    const fetch = vi.fn(async () => ok({ on: false, supported: true, why_unsupported: null, reason: 'off', detail: 'switched off' }));
    vi.stubGlobal('fetch', fetch);
    const a = await realHelper('tok').setAutoHarvest(false);
    expect(a.on).toBe(false);
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('http://127.0.0.1:8766/api/autoharvest');
    expect(JSON.parse(String(init.body))).toEqual({ on: false });
  });

  it('a held game lock says who has it, without a job to follow', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ok({ error: 'the game is in use: loop launch7 since 13:36:38' }, 409)));
    await expect(realHelper('tok').newLayout({})).rejects.toMatchObject({ code: 'busy', job: undefined,
      message: 'Not started: the game is in use: loop launch7 since 13:36:38. Try again when it is free.' });
  });

  it('the demo helper offers every control and flips its own switch (off until turned on)', async () => {
    const h = mockHelper(() => null);
    expect((await h.status()).controls).toEqual({ new_layout: true, auto_harvest: true, video: false, buy: true });
    expect((await h.autoHarvest()).on).toBe(false);
    expect((await h.setAutoHarvest(true)).on).toBe(true);
    expect((await h.setAutoHarvest(false)).on).toBe(false);
    const id = await h.newLayout({});
    const j = await h.job(id);
    expect(j.kind).toBe('now');
    expect(j.steps[0].name).toBe('game window');
  });
});

describe('a failed New layout run says the game was closed', () => {
  it('names the closed game when it was saved and quit first, and not otherwise', async () => {
    const { failureNote } = await import('./jobOutcome');
    const job = (quit: string) => ({
      id: 'x', kind: 'now', status: 'failed', result: {},
      steps: [{ name: 'quit the game', ok: true, detail: quit }, { name: 'search', ok: false, detail: 'no layout' }],
    }) as unknown as Parameters<typeof failureNote>[0];
    expect(failureNote(job('Balls.exe closed after its own save'))).toMatch(/saved through its pause menu and closed/);
    expect(failureNote(job('not running'))).toMatch(/your save is as it was/);
  });
});
