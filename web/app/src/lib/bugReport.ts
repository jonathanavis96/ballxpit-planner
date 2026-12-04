// Report a bug: the job's report (the helper's zip: its record, log and frames; the save only when ticked) or, for an
// error without a job, the error's own words, sent to the site's Worker (POST /api/bug-report), which keeps it in a
// private KV namespace for us to read (scripts/bug-reports.sh). No login, nothing personal: the helper takes user folder
// names out of the files, and the page sends no name, address or browser details.
import type { Helper, Job } from '../helper/client';

export const REPORT_URL = '/api/bug-report';
export const MAX_BYTES = 24 * 1024 * 1024;   // the Worker's limit (a KV value holds 25 MiB)

export interface ReportInput {
  h: Helper | null;
  job?: Job | null;
  /** the error's helper words (More info), for a report without a job */
  technical: string;
  /** the plain-words line the player saw */
  line: string;
  includeSave: boolean;
  helperVersion?: string | null;
  /** marks the report a test (the owner's list shows it as one); set by ?report=test on the page */
  test?: boolean;
}

// the user folder's name taken out, as the helper does (helper/bugreport.py scrub): C:\\Users\\name -> %USERPROFILE%,
// a Linux or Mac home folder -> ~ (a name may hold spaces and any letters)
const USER_WIN = /[A-Za-z]:[\\/]+Users[\\/]+[^\\/"\r\n]+/gi;   // a name may hold spaces and apostrophes
const USER_NIX = /(?:[/]home[/]|[/]Users[/])[^/"\s]+/g;   // [/]: the export scan refuses the literal path
export function scrub(text: string): string {
  return text.replace(USER_WIN, '%USERPROFILE%').replace(USER_NIX, '~');
}

/** The body and its type: the helper's zip when it can make one for this job, else a small JSON (scrubbed as the zip). */
export async function reportBody(r: ReportInput): Promise<{ body: Blob; type: string }> {
  if (r.job && r.h && !r.h.mock && r.h.report) {
    try {
      const zip = await r.h.report(r.job.id, r.includeSave);
      if (zip.size > 0 && zip.size <= MAX_BYTES) return { body: zip, type: 'application/zip' };
    } catch { /* an older helper (no /report) or a lost answer: the job's record as the page has it */ }
  }
  const json = {
    line: r.line, technical: r.technical, helper: r.helperVersion ?? null,
    job: r.job ? { id: r.job.id, kind: r.job.kind, status: r.job.status, steps: r.job.steps, log: r.job.log, result: r.job.result } : null,
  };
  // scrubbed as text: JSON.stringify keeps every letter as it is (no \\u escapes), so a name is matched whole
  return { body: new Blob([scrub(JSON.stringify(json))], { type: 'application/json' }), type: 'application/json' };
}

/** Sends the report; resolves to the report's id (shown to the player), throws with a plain message. */
export async function sendReport(r: ReportInput, fetcher: typeof fetch = fetch): Promise<string> {
  const { body, type } = await reportBody(r);
  const res = await fetcher(REPORT_URL, {
    method: 'POST', body,
    headers: {
      'Content-Type': type, 'X-Report-Job': r.job?.id ?? '', 'X-Report-Helper': r.helperVersion ?? '',
      // for the owner's list and alert: the job's kind and the plain line the player saw (URI-encoded: a header is Latin-1)
      'X-Report-Kind': r.job?.kind ?? '', 'X-Report-Line': encodeURIComponent(Array.from(scrub(r.line)).slice(0, 200).join('')),
      ...(r.test ? { 'X-Report-Test': '1' } : {}),
    },
  });
  if (res.status === 429) throw new Error('the report was not sent: too many reports for now (429); try again in an hour');
  if (!res.ok) throw new Error(`the report was not sent (the site answered ${res.status}); try again in a minute`);
  const out = await res.json() as { id?: string };
  if (!out.id) throw new Error('the report was not sent (no id came back); try again in a minute');
  return out.id;
}
