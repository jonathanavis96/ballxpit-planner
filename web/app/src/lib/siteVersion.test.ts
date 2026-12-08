// A page older than the site says so (lib/siteVersion): the check never raises a false alarm, runs at most once in 30 s
// and one at a time, and the automatic reload happens once a session.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { checkSiteVersion, EVERY_MS, installSiteVersionCheck, MIN_GAP_MS, reloadForNewSite, resetSiteVersion, siteStale } from './siteVersion';

const answer = (build: unknown, status = 200) => vi.fn(async () => ({ status, json: async () => ({ build }) }));
const store = () => { const m = new Map<string, string>(); return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) }; };
let t = 1_000_000;
const env = (fetchFn: ReturnType<typeof answer>, own = 'old') => ({ own, fetchFn, now: () => t });

beforeEach(() => { resetSiteVersion(); t += 10 * MIN_GAP_MS; });

describe('the check', () => {
  it('reads /version.json uncached', async () => {
    const f = answer('old');
    await checkSiteVersion(env(f));
    expect(f).toHaveBeenCalledWith('/version.json', { cache: 'no-store' });
  });
  it('same build: no flag', async () => {
    expect(await checkSiteVersion(env(answer('old')))).toBe('same');
    expect(siteStale.value).toBe(false);
  });
  it('a different build: the flag', async () => {
    expect(await checkSiteVersion(env(answer('new')))).toBe('stale');
    expect(siteStale.value).toBe(true);
  });
  it('errors never flag: network failure, not 200, not JSON, no build', async () => {
    const bad = [
      vi.fn(async () => { throw new TypeError('Failed to fetch'); }),
      answer('new', 404), answer('new', 500),
      vi.fn(async () => ({ status: 200, json: async () => { throw new SyntaxError('<!doctype html>'); } })),
      vi.fn(async () => ({ status: 200, json: async () => null })),
      answer(undefined), answer(''), answer(7),
    ];
    for (const f of bad) {
      t += MIN_GAP_MS;
      expect(await checkSiteVersion(env(f as never))).toBe('unknown');
      expect(siteStale.value).toBe(false);
    }
  });
  it('no build id of its own (dev, tests): does nothing, not even a request', async () => {
    const f = answer('new');
    expect(await checkSiteVersion({ ...env(f), own: '' })).toBe('skipped');
    expect(f).not.toHaveBeenCalled();
    expect(siteStale.value).toBe(false);
  });
  it('at most one check in 30 s, then another is allowed', async () => {
    const f = answer('old');
    await checkSiteVersion(env(f));
    t += MIN_GAP_MS - 1;
    expect(await checkSiteVersion(env(f))).toBe('skipped');
    expect(f).toHaveBeenCalledTimes(1);
    t += 1;
    expect(await checkSiteVersion(env(f))).toBe('same');
    expect(f).toHaveBeenCalledTimes(2);
  });
  it('a failed check also counts toward the gap', async () => {
    const f = vi.fn(async () => { throw new Error('offline'); });
    await checkSiteVersion(env(f as never));
    expect(await checkSiteVersion(env(f as never))).toBe('skipped');
    expect(f).toHaveBeenCalledTimes(1);
  });
  it('never two in flight', async () => {
    let release!: () => void;
    const slow = vi.fn(() => new Promise<{ status: number; json: () => Promise<unknown> }>((res) => {
      release = () => res({ status: 200, json: async () => ({ build: 'new' }) });
    }));
    const first = checkSiteVersion(env(slow as never));
    t += MIN_GAP_MS * 2;
    expect(await checkSiteVersion(env(slow as never))).toBe('skipped');
    expect(slow).toHaveBeenCalledTimes(1);
    release();
    expect(await first).toBe('stale');
    expect(siteStale.value).toBe(true);
  });
  it('once stale it stays stale and asks no more', async () => {
    await checkSiteVersion(env(answer('new')));
    const f = answer('old');
    t += MIN_GAP_MS;
    expect(await checkSiteVersion(env(f))).toBe('skipped');
    expect(f).not.toHaveBeenCalled();
    expect(siteStale.value).toBe(true);
  });
});

describe('the automatic reload', () => {
  it('happens once a session, never again whatever the site answers', () => {
    const s = store(), reload = vi.fn();
    expect(reloadForNewSite(s, reload)).toBe(true);
    expect(reloadForNewSite(s, reload)).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
  });
  it('does not happen when the storage cannot say (it could loop)', () => {
    const reload = vi.fn();
    expect(reloadForNewSite({ getItem: () => { throw new Error('blocked'); }, setItem: () => undefined }, reload)).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });
});

describe('the schedule', () => {
  const tab = (state: 'visible' | 'hidden') => {
    const on: Record<string, () => void> = {};
    const timers: Array<{ fn: () => void; ms: number }> = [];
    const d = { visibilityState: state, addEventListener: (e: string, fn: () => void) => { on[e] = fn; } };
    const w = { setInterval: ((fn: () => void, ms: number) => { timers.push({ fn, ms }); return 1; }) as unknown as Window['setInterval'] };
    return { d, w, on, timers };
  };
  it('nothing is installed without a build id of its own (dev, tests)', () => {
    const { d, w, on, timers } = tab('visible');
    installSiteVersionCheck(w, d as never);
    expect(Object.keys(on)).toEqual([]);
    expect(timers).toEqual([]);
  });
  it('checks when the tab becomes visible and every 5 minutes while it is visible, not while hidden', async () => {
    const f = answer('old');
    const { d, w, on, timers } = tab('hidden');
    installSiteVersionCheck(w, d as never, env(f));
    expect(timers.map((x) => x.ms)).toEqual([EVERY_MS]);
    expect(EVERY_MS).toBe(300_000);
    on.visibilitychange!();
    timers[0]!.fn();
    expect(f).not.toHaveBeenCalled();
    (d as { visibilityState: string }).visibilityState = 'visible';
    on.visibilitychange!();
    await vi.waitFor(() => expect(f).toHaveBeenCalledTimes(1));
    await new Promise((r) => setTimeout(r, 0)); // the first check is over
    t += EVERY_MS;
    timers[0]!.fn();
    await vi.waitFor(() => expect(f).toHaveBeenCalledTimes(2));
  });
});
