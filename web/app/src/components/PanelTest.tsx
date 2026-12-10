// "Test the panel" (overlaybrother, 10 Dec 2026): for a player who sees no panel over the game. The helper shows numbered
// panels over the game, one after another, each differing from its own in one way (helper/paneltest.py); the player
// ticks the numbers he saw and sends them with what the helper found (his displays, where each panel stood) as a bug
// report. Neither the game nor the save is touched.
import { useEffect, useState } from 'preact/hooks';
import type { Helper, Job } from '../helper/client';
import { sendReport } from '../lib/bugReport';
import { helperStatus } from '../state';
import { ErrorLine } from './ErrorLine';

export const NUMBERS = [1, 2, 3, 4, 5, 6];
const POLL_MS = 1000;
const GIVE_UP_MS = 90_000;   // the helper gone mid-test (restarted, closed): ask anyway rather than wait for ever

type Stage = { at: 'idle' } | { at: 'running'; id: string } | { at: 'ask'; id: string } | { at: 'sent'; report: string };

/** the report's plain line: what the player saw */
export function sawLine(saw: number[]): string {
  return saw.length ? `Panel test: saw ${saw.join(', ')} of ${NUMBERS.length}` : 'Panel test: saw none of the numbers';
}

export function PanelTest({ h }: { h: Helper }) {
  const [stage, setStage] = useState<Stage>({ at: 'idle' });
  const [saw, setSaw] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const runningId = stage.at === 'running' ? stage.id : null;
  useEffect(() => {
    if (!runningId) return;
    const since = Date.now();
    const t = setInterval(() => {
      h.job(runningId).then((j) => { if (j.status !== 'running') setStage({ at: 'ask', id: runningId }); })
        .catch(() => { if (Date.now() - since > GIVE_UP_MS) setStage({ at: 'ask', id: runningId }); });
    }, POLL_MS);
    return () => clearInterval(t);
  }, [runningId]);
  if (!h.panelTest || !helperStatus.value?.panel_test) return null;

  const start = async () => {
    setBusy(true); setError(null); setSaw([]);
    try { setStage({ at: 'running', id: await h.panelTest!() }); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const toggle = (n: number) => setSaw((s) => (s.includes(n) ? s.filter((x) => x !== n) : [...s, n].sort((a, b) => a - b)));
  const send = async (id: string, nums: number[]) => {
    setBusy(true); setError(null);
    try {
      await h.panelTestAnswer!(id, nums);
      const job: Job = await h.job(id);
      const report = await sendReport({ h, job, technical: 'panel test', line: sawLine(nums), includeSave: false,
        helperVersion: helperStatus.value?.version ?? null, test: /[?&]report=test(&|$)/.test(location.search) });
      setStage({ at: 'sent', report });
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };

  return (
    <div class="panel-test">
      {stage.at === 'idle' ? (
        <p class="ah-lede">
          Can't see it over your game?{' '}
          <button type="button" class="btn btn-s" data-track="panel_test" disabled={busy} onClick={start}>Test the panel</button>
        </p>
      ) : null}
      {stage.at === 'running' ? (
        <p class="pt-now" role="status"><strong>Click your game now</strong>, then leave the mouse alone. Numbers 1 to {NUMBERS.length}
          pop up over it one at a time (about 40 seconds). Remember which ones you see.</p>
      ) : null}
      {stage.at === 'ask' ? (
        <fieldset class="pt-ask">
          <legend>Which numbers did you see?</legend>
          <div class="pt-nums">
            {NUMBERS.map((n) => (
              <button type="button" key={n} class={`pt-num${saw.includes(n) ? ' is-on' : ''}`} aria-pressed={saw.includes(n)}
                onClick={() => toggle(n)}>{n}</button>
            ))}
          </div>
          <div class="pt-send">
            <button type="button" class="btn btn-s" disabled={busy || !saw.length} onClick={() => send(stage.id, saw)}>Send</button>
            <button type="button" class="btn btn-s btn-quiet" disabled={busy} onClick={() => send(stage.id, [])}>I saw none</button>
          </div>
        </fieldset>
      ) : null}
      {stage.at === 'sent' ? (
        <p class="ok" role="status">Sent, thank you. Report {stage.report}.{' '}
          <button type="button" class="btn btn-s btn-quiet" disabled={busy} onClick={start}>Test again</button></p>
      ) : null}
      <ErrorLine message={error} />
    </div>
  );
}
