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

  it('a refused report says so', async () => {
    const fetcher = (async () => new Response('{}', { status: 429 })) as unknown as typeof fetch;
    await expect(sendReport({ h: null, job, technical: 't', line: 'l', includeSave: false }, fetcher)).rejects.toThrow(/429/);
  });
});
