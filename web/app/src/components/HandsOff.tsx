// While the helper drives the game PC: what it is doing right now, as a picture and in words, the stages with their
// progress, about how long is left and the one thing to know (do not touch the mouse or keyboard). Then one clear Done;
// the tab's title says it too, for a player watching the game.
import { useEffect, useState } from 'preact/hooks';
import type { Job } from '../helper/client';
import { freshDone, helperStatus } from '../state';
import { jobSeconds } from '../lib/harvestJob';
import { doneSign, handsOffFor, secondsLeft, stagesOf } from '../lib/jobWords';
import { autoHarvest } from './AutoHarvest';
import { UIIcon } from './Icon';
import { RunArt } from './RunArt';


export function HandsOff({ job, mock, sending }: { job: Job | null; mock?: boolean;
  /** pressed, and the helper has not answered yet */
  sending?: Job['kind'] }) {
  const j: Pick<Job, 'kind' | 'status' | 'steps' | 'plan' | 'now'> | null = job ?? (sending ? { kind: sending, status: 'running', steps: [] } : null);
  const status = j?.status;
  // the time left counts down between the helper's answers
  const [, tick] = useState(0);
  useEffect(() => {
    if (status !== 'running') return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [status]);
  if (!j) return null;
  const stages = stagesOf(j);
  const at = stages.findIndex((s) => s.state === 'now');
  const now = stages[at];
  // a run that ended while the page was open; on a later visit only its result is shown
  if (status === 'done' && (!job || freshDone.value !== job.id)) return null;
  if (status === 'done') {
    return (
      <div class="hands-off is-done" role="status">
        <span class="ho-check"><UIIcon name="check" size={34} /></span>
        <div><p class="ho-title">Done</p><p>You can use your mouse and keyboard again.</p></div>
      </div>
    );
  }
  if (status !== 'running' || !now) return null;
  const sign = job ? doneSign(job, helperStatus.value, !!autoHarvest.value?.s?.on) : null;
  const pct = (at / stages.length) * 100;
  const left = secondsLeft(j, job ? jobSeconds(job) ?? 0 : 0);
  const next = stages[at + 1];
  return (
    <div class="hands-off">
      <p class="ho-warn">{mock ? <>Simulated: no game is touched · <span class="ho-count">{handsOffFor(left)}</span> left</>
        : <><UIIcon name="hand" size={20} /> <b>Sending now: hands off the mouse for <span class="ho-count">{handsOffFor(left)}</span></b></>}</p>
      <div class="ho-now">
        <RunArt key={now.id} art={now.id} />
        <div class="ho-words">
          <p class="ho-title" role="status">{now.title}</p>
          <p class="ho-left">{next ? <>Next: {next.title}</> : 'Last step'}</p>
          {sign ? <p class="ho-left">{sign}</p> : null}
        </div>
      </div>
      <div class="ho-bar" role="progressbar" aria-label="Progress" aria-valuemin={0} aria-valuemax={stages.length} aria-valuenow={at}><span style={{ width: `${pct}%` }} /></div>
      <ol class="ho-stages">
        {stages.map((s) => <li key={s.id} class={`is-${s.state}`} aria-current={s.state === 'now' ? 'step' : undefined}><span class="ho-tick">{s.state === 'done' ? <UIIcon name="check" size={12} /> : null}</span>{s.title}</li>)}
      </ol>
    </div>
  );
}
