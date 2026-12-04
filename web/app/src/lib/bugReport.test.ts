import { describe, expect, it } from 'vitest';
import type { Job } from '../helper/client';
import { reportBody, scrub, sendReport } from './bugReport';

const job: Job = {
  id: 'j1', kind: 'harvest', status: 'failed',
  steps: [{ name: 'back up the save folder', ok: true, detail: 'C:\\Users\\José Núñez\\ballxpit-helper\\save-backups' }],
  log: ['14:36 ok /Users/someone/code'], result: {},
};

describe('bug report', () => {
  it('scrub takes the user folder name out', () => {
    expect(scrub('C:\\Users\\José Núñez\\x')).toBe('%USERPROFILE%\\x');
    expect(scrub('"C:\\\\Users\\\\name\\\\x"')).toBe('"%USERPROFILE%\\\\x"');
    expect(scrub('/Users/someone/code')).toBe('~/code');
    expect(scrub('/' + 'home/someone/code')).toBe('~/code');
    expect(scrub("C:\\Users\\O'Connor\\Downloads")).toBe('%USERPROFILE%\\Downloads');
  });

  it('the JSON fallback (no helper zip) is scrubbed too', async () => {
    const { body, type } = await reportBody({ h: null, job, technical: 'C:\\Users\\José Núñez\\x', line: 'l', includeSave: false });
    expect(type).toBe('application/json');
    const text = await body.text();
    expect(text).not.toMatch(/Jos|Núñez|someone/);
    expect(JSON.parse(text).job.id).toBe('j1');
  });

  it('sends to the Worker and returns its id', async () => {
    let sent: RequestInit | undefined;
    const fetcher = (async (_u: string, init: RequestInit) => {
      sent = init;
      return new Response(JSON.stringify({ id: 'r1' }), { status: 201 });
    }) as unknown as typeof fetch;
    expect(await sendReport({ h: null, job, technical: 't', line: 'l', includeSave: false, helperVersion: '0.2.24' }, fetcher)).toBe('r1');
    expect((sent?.headers as Record<string, string>)['X-Report-Job']).toBe('j1');
  });

  it('sends the kind and the plain line (scrubbed, URI-encoded) for the owner, and the test mark only when asked', async () => {
    const heads: Record<string, string>[] = [];
    const fetcher = (async (_u: string, init: RequestInit) => {
      heads.push(init.headers as Record<string, string>);
      return new Response(JSON.stringify({ id: 'r1' }), { status: 201 });
    }) as unknown as typeof fetch;
    const line = 'The save in C:\\Users\\José\\x did not load — try again';
    await sendReport({ h: null, job, technical: 't', line, includeSave: false }, fetcher);
    await sendReport({ h: null, job, technical: 't', line, includeSave: false, test: true }, fetcher);
    expect(heads[0]['X-Report-Kind']).toBe('harvest');
    expect(decodeURIComponent(heads[0]['X-Report-Line'])).toBe('The save in %USERPROFILE%\\x did not load — try again');
    expect(heads[0]['X-Report-Line']).toMatch(/^[\x21-\x7e]+$/);   // a header holds Latin-1 only
    expect(heads[0]['X-Report-Test']).toBeUndefined();
    expect(heads[1]['X-Report-Test']).toBe('1');
    // an emoji across the 200th character never breaks the send (encodeURIComponent throws on half a pair)
    await sendReport({ h: null, job, technical: 't', line: 'a'.repeat(199) + '\u{1F600}\u{1F600}', includeSave: false }, fetcher);
    expect(Array.from(decodeURIComponent(heads[2]['X-Report-Line'])).length).toBe(200);
  });

  it('a refused report says so', async () => {
    const fetcher = (async () => new Response('{}', { status: 429 })) as unknown as typeof fetch;
    await expect(sendReport({ h: null, job, technical: 't', line: 'l', includeSave: false }, fetcher)).rejects.toThrow(/429/);
  });
});
