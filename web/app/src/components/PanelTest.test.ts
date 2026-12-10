import { afterEach, describe, expect, it, vi } from 'vitest';
import { NUMBERS, sawLine } from './PanelTest';
import { realHelper } from '../helper/client';

const ok = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

describe('panel test', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('says what the player saw in the report line', () => {
    expect(NUMBERS).toEqual([1, 2, 3, 4, 5, 6]);
    expect(sawLine([2, 3])).toBe('Panel test: saw 2, 3 of 6');
    expect(sawLine([])).toBe('Panel test: saw none of the numbers');
  });

  it('starts the test and sends the answer to the helper', async () => {
    const fetch = vi.fn(async (url: string) => (url.endsWith('/answer') ? ok({ saw: [2], none: false }) : ok({ job: '20261210-2100-paneltest-abc' }, 202)));
    vi.stubGlobal('fetch', fetch);
    const h = realHelper('tok');
    await expect(h.panelTest!()).resolves.toBe('20261210-2100-paneltest-abc');
    await h.panelTestAnswer!('20261210-2100-paneltest-abc', []);
    const calls = fetch.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map((c) => c[0])).toEqual(['http://127.0.0.1:8766/api/paneltest', 'http://127.0.0.1:8766/api/paneltest/answer']);
    expect(JSON.parse(String(calls[1][1].body))).toEqual({ job: '20261210-2100-paneltest-abc', saw: [], none: true });
  });
});
