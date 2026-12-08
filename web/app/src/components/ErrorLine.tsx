// Every helper error on the site, one way (4 Dec): one line in plain words (what happened, what it means for
// the game, what to do), More info with the helper's own words, and Report a bug, which sends the job to us
// (lib/bugReport.ts): its record, log and frames, the save only when ticked, nothing personal.
import { useState } from 'preact/hooks';
import type { Helper, Job } from '../helper/client';
import { helperError, jobError, type PlainError } from '../lib/jobError';
import { sendReport } from '../lib/bugReport';
import { helperStatus } from '../state';

export function ErrorLine({ h, job, message, err }: {
  h?: Helper | null;
  /** a failed job: its words come from its failed step */
  job?: Job | null;
  /** any other helper error: the message it gave */
  message?: string | null;
  err?: PlainError | null;
}) {
  const e = err ?? (job ? jobError(job) : message ? helperError(message) : null);
  if (!e) return null;
  return (
    <div class="error herr" role="alert">
      <p class="herr-line">{e.line}{e.help ? <> <a href={e.help} target="_blank" rel="noreferrer">How to allow it</a></> : null}</p>
      <details class="herr-more">
        <summary>More info</summary>
        <p class="herr-tech">{e.technical}</p>
        {job ? <p class="muted herr-id">Job {job.id}</p> : null}
      </details>
      <ReportBug h={h ?? null} job={job ?? null} e={e} />
    </div>
  );
}

function ReportBug({ h, job, e }: { h: Helper | null; job: Job | null; e: PlainError }) {
  const [save, setSave] = useState(false);
  const [state, setState] = useState<{ busy?: boolean; id?: string; error?: string }>({});
  if (h?.mock) return null;   // the demo's errors are made up: nothing to report
  const send = async () => {
    setState({ busy: true });
    try {
      const id = await sendReport({ h, job, technical: e.technical, line: e.line, includeSave: save,
        helperVersion: helperStatus.value?.version ?? null, test: /[?&]report=test(&|$)/.test(location.search) });
      setState({ id });
    } catch (x) {
      setState({ error: (x as Error).message });
    }
  };
  if (state.id) return <p class="ok herr-sent" role="status">Sent, thank you. Report {state.id}.</p>;
  return (
    <div class="herr-report">
      <button type="button" data-track="report_bug" class="btn btn-s" disabled={state.busy} onClick={send}>{state.busy ? 'Sending…' : 'Report a bug'}</button>
      {job ? <label class="herr-save"><input type="checkbox" checked={save} onChange={(x) => setSave((x.target as HTMLInputElement).checked)} /> Include my save file</label> : null}
      {state.error ? <span class="herr-err"> {state.error}</span> : null}
    </div>
  );
}
