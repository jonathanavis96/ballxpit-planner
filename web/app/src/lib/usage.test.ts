// The page's anonymous usage counts (usage.ts) and the GA4 id check (analytics.ts).
import { describe, expect, it, vi } from 'vitest';
import { body, countable, countSearch, send, visitorId } from './usage';
import { SITE_HOST } from './links';
import { measurementId, startAnalytics, track } from './analytics';

function store(): Storage {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v); },
    removeItem: (k: string) => { m.delete(k); }, clear: () => m.clear(), key: () => null, get length() { return m.size; },
  } as Storage;
}

describe('usage counts', () => {
  it('a random id per browser, made once and kept', () => {
    const s = store();
    const a = visitorId(s);
    expect(a).toMatch(/^[0-9a-f]{32}$/);
    expect(visitorId(s)).toBe(a);
    expect(visitorId(store())).not.toBe(a);
  });
  it('no storage, no id (and so nothing sent)', () => {
    const broken = { getItem() { throw new Error('blocked'); } } as unknown as Storage;
    expect(visitorId(broken)).toBeNull();
    expect(visitorId(null)).toBeNull();
  });
  it('a browser that throws on merely reading localStorage: no id, and a search count never throws', () => {
    const d = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    Object.defineProperty(globalThis, 'localStorage', { configurable: true, get() { throw new DOMException('denied', 'SecurityError'); } });
    try {
      expect(visitorId()).toBeNull();
      expect(() => countSearch(30, 'scripted', 0.04, 8)).not.toThrow();
      expect(() => send('search', {}, vi.fn() as unknown as typeof fetch)).not.toThrow();
    } finally {
      if (d) Object.defineProperty(globalThis, 'localStorage', d); else delete (globalThis as { localStorage?: unknown }).localStorage;
    }
  });
  it('the body: the source, the id, the kind and small values only', () => {
    expect(JSON.parse(body('a'.repeat(32), 'search', { secs: 30.456, aim: 'human', hz: null, seeds: 8, Bad: 1 })))
      .toEqual({ src: 'site', id: 'a'.repeat(32), kind: 'search', d: { secs: 30.46, aim: 'human', seeds: 8 } });
  });
  it('off the site (development, tests) nothing is sent', () => {
    const f = vi.fn();
    vi.stubGlobal('fetch', f);
    send('visit');
    expect(f).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });
  it('only the site itself, and never an automated browser (our own headless checks)', () => {
    expect(countable({ hostname: SITE_HOST }, { webdriver: false })).toBe(true);
    expect(countable({ hostname: SITE_HOST }, {})).toBe(true);
    expect(countable({ hostname: SITE_HOST }, { webdriver: true })).toBe(false);
    expect(countable({ hostname: 'localhost' }, { webdriver: false })).toBe(false);
    expect(countable(undefined, undefined)).toBe(false);
  });
  it('a send that fails is dropped without a word', async () => {
    const f = vi.fn().mockRejectedValue(new Error('offline'));
    expect(() => send('visit', {}, f as unknown as typeof fetch)).not.toThrow();
    await Promise.resolve();
  });
});

describe('Google Analytics', () => {
  it('takes only a GA4 measurement id', () => {
    expect(measurementId('G-ABC123XYZ9')).toBe('G-ABC123XYZ9');
    expect(measurementId('')).toBe('');
    expect(measurementId('UA-123-1')).toBe('');
    expect(measurementId('G-x"><script>')).toBe('');
  });
  it('off the site it never starts, and track does nothing', () => {
    startAnalytics();
    expect((globalThis as { gtag?: unknown }).gtag).toBeUndefined();
    expect(() => track('search')).not.toThrow();
  });
});
