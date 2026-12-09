// A harvest job as the helper reports it (helper/harvest.py, helper/now.py): its live steps with their times, and once
// it ends the forecast against what came in, the launch the game recorded and the recording. Shared by the Apply
// sheet's Harvest now card and the top bar's game controls (components/GameControls.tsx).
import { useEffect, useRef, useState } from 'preact/hooks';
import type { Helper, Job } from '../helper/client';
import { actualOf, fmtPct, fmtSecs, forecastVsActual, jobSeconds, laterOf, notFromHarvest, oneRun, recordingOf, replayOf } from '../lib/harvestJob';
import { helperStatus } from '../state';
import { HELPER_ANTIVIRUS_URL } from '../lib/links';
import { gameReaderNote } from '../lib/jobError';
import { currentWords, stepWords } from '../lib/jobWords';
import { HandsOff } from './HandsOff';
import { ErrorLine } from './ErrorLine';

export function JobSteps({ job }: { job: Job }) {
  const last = [...job.steps].reverse().find((s) => s.at != null)?.at ?? 0;
  const total = jobSeconds(job);
  const current = job.status === 'running' && total != null ? Math.max(0, total - last) : null;
  return (
    <ol class="job-steps">
      {job.steps.map((s, i) => (
        <li key={`${i}${s.name}`} class={s.ok === true ? 'is-ok' : s.ok === false ? 'is-fail' : 'is-wait'}>
          <span class="step-state">{s.ok === true ? 'Done' : s.ok === false ? 'Failed' : 'Waiting'}</span>
          <span class="step-name">{stepWords(s.name)}</span>
          {s.secs != null ? <span class="step-time" title={s.at != null ? `${fmtSecs(s.at)} from the start` : undefined}>{fmtSecs(s.secs)}</span> : null}
          {s.plain ? <span class="step-detail step-plain">{s.plain}</span> : null}
          {s.detail ? <span class="step-detail">{s.detail}</span> : null}
        </li>
      ))}
      {job.status === 'running' ? (
        <li class="is-wait is-now"><span class="step-state">Working</span><span class="step-name">{currentWords(job)}…</span>
          {current != null ? <span class="step-time">{fmtSecs(current)}</span> : null}</li>
      ) : null}
    </ol>
  );
}

/** The recording, played here when the helper serves it (GET /api/job/<id>/video), else its path on the helper's PC. */
function Recording({ h, job }: { h: Helper | null; job: Job }) {
  const rec = recordingOf(job);
  const [url, setUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  if (!rec) return null;
  const served = !!h && !h.mock && !!helperStatus.value?.controls?.video;
  const watch = async () => {
    if (!h) return;
    setBusy(true); setError(null);
    try {
      const u = await h.video(job.id);
      if (alive.current) setUrl(u); else URL.revokeObjectURL(u); // closed while it loaded: nothing holds it
    } catch (e) { if (alive.current) setError((e as Error).message); } finally { if (alive.current) setBusy(false); }
  };
  return (
    <div class="hn-rec">
      {url ? <video class="hn-video" src={url} controls playsInline autoPlay muted /> : (
        <p>Recording: {rec.href ? <a href={rec.href} target="_blank" rel="noopener">watch the harvest</a>
          : served ? <button type="button" class="btn btn-s" disabled={busy} onClick={watch}>{busy ? 'Loading the video…' : 'Watch the harvest'}</button>
            : <><code>{rec.path}</code> <span class="muted">in the helper's folder on its PC</span></>}</p>
      )}
      {error ? <p class="error" role="alert">{error}</p> : null}
    </div>
  );
}

/** A recorded harvest: how much of it the simulator replays bounce for bounce (its memory trace against the engine). */
function Replay({ job }: { job: Job }) {
  const r = replayOf(job);
  if (!r) return null;
  if (!r.ok) return <p class="muted hn-replay">Replay check not made: {r.error}</p>;
  return (
    <>
      <p class="hn-replay">Replays <b>{fmtPct(r.pct)} %</b> bounce for bounce <span class="muted">({r.exact.toLocaleString('en')} of {r.game.toLocaleString('en')} bounces)</span></p>
      {r.gold ? (
        <p class="hn-replay">Replay gold <b>{r.gold.replay.toLocaleString('en')}</b>{r.gold.game != null ? <> (the game: {r.gold.game.toLocaleString('en')})</> : null} <span class="muted">on the game's own Gold Mine rolls{r.gold.generator ? ', read from its random generator' : ''}{r.gold.known != null && r.gold.hits != null && r.gold.known < r.gold.hits ? ` (${r.gold.known.toLocaleString('en')} of ${r.gold.hits.toLocaleString('en')} known, the rest one of their frame's draws)` : ''}</span></p>
      ) : null}
    </>
  );
}

/** One harvest job (kind 'harvest' or 'now'): the live steps while it runs, then the result. */
export function HarvestJob({ h, job, loaded, title }: { h: Helper | null; job: Job; loaded: boolean; title: string }) {
  const rows = forecastVsActual(job);
  const src = actualOf(job)?.source ?? null;
  const extra = notFromHarvest(job);
  const later = laterOf(job);
  const one = oneRun(job);
  const failed = job.status === 'failed' ? job.steps.find((s) => s.ok === false) : null;
  const rl = job.result?.recorded_launch;
  const total = jobSeconds(job);
  const reader = gameReaderNote(job);
  return (
    <div class="job hn-job" aria-live="polite">
      <h3>{title}: {job.status === 'running' ? 'working' : job.status === 'done' ? 'done' : 'stopped'}
        {job.status !== 'running' && total != null ? <span class="muted"> in {fmtSecs(total)}</span> : null}</h3>
      <HandsOff job={job} mock={h?.mock} />
      {failed ? <ErrorLine h={h} job={job} /> : null}
      {reader ? <p class={reader.alert ? 'error' : 'hint'} role={reader.alert ? 'alert' : 'status'}>{reader.line} <a href={HELPER_ANTIVIRUS_URL} target="_blank" rel="noreferrer">How to allow it</a></p> : null}
      {rows.length ? (
        <>
          <h3>Forecast against what came in</h3>
          <div class="hn-table">
            <table class="moves fva">
              <thead><tr><th scope="col">Resource</th><th scope="col">Forecast</th>{one ? null : <th scope="col">10–90 %</th>}<th scope="col">{src === 'saves' ? 'Saves after − before' : 'This harvest'}</th><th scope="col">Difference</th></tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.key}>
                    <th scope="row">{r.label}</th>
                    <td class="num">{r.forecast ? Math.round(r.forecast.median) : '–'}</td>
                    {one ? null : <td class="num muted">{r.forecast ? `${Math.round(r.forecast.p10)}–${Math.round(r.forecast.p90)}` : '–'}</td>}
                    <td class="num"><b>{r.actual ?? '–'}</b></td>
                    <td class={`num ${one ? (r.diff === 0 ? 'ok' : 'muted') : r.inRange ? 'ok' : 'muted'}`}>{r.diff == null ? '–' : `${r.diff > 0 ? '+' : r.diff < 0 ? '−' : '±'}${Math.abs(Math.round(r.diff))}`}
                      {one || r.inRange == null ? null : <span class="fva-tag">{r.inRange ? 'in range' : r.diff! > 0 ? 'above range' : 'below range'}</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p class="hint">{one
            ? 'Forecast: the simulator\'s one exact run from the save before the launch, at the aim the helper wrote and the frame time it held.'
            : 'Forecast: the simulator\'s median over 64 runs from the save before the launch, at the launch the game recorded.'}{' '}
            {src === 'saves'
              ? 'Saves after − before: this also counts what the town earned before the launch (While You Were Gone), so it is not the harvest alone.'
              : 'This harvest: the game\'s own harvest counter, once the workers\' last units have landed.'}{h?.mock ? ' The demo\'s numbers are made up.' : ''}</p>
          {later.length ? (
            <p class="hint">Town harvesters after the harvest: {later.map((x) => `+${x.amount.toLocaleString('en')} ${x.label.toLowerCase()}`).join(', ')}. These landed after the harvest's own units and are not part of the forecast.</p>
          ) : null}
          {extra.length ? (
            <p class="hint">Not from this harvest, but in the saves: {extra.map((x) => `${x.units.toLocaleString('en')} ${x.label.toLowerCase()}`).join(', ')} the town earned before the launch.</p>
          ) : null}
        </>
      ) : job.status === 'done' && job.kind !== 'buy' ? <p class="muted">The helper did not report a forecast for this harvest.</p> : null}
      {rl ? <p class="muted">The game recorded the launch {rl.dx_tiles >= 0 ? '+' : '−'}{Math.abs(rl.dx_tiles).toFixed(3)} tile and {rl.dangle >= 0 ? '+' : '−'}{Math.abs(rl.dangle).toFixed(2)}° from the plan.</p> : null}
      <Replay job={job} />
      <Recording key={job.id} h={h} job={job} />
      {job.status === 'done' && loaded ? <p class="ok" role="status">Loaded the save the game wrote after the {job.kind === 'buy' ? 'purchases' : 'harvest'}, so every sheet shows it.</p> : null}
      {job.status !== 'running' ? (
        <details class="hn-steps" open={job.status === 'failed'}>
          <summary>Every step and its time ({job.steps.length} steps{total != null ? `, ${fmtSecs(total)}` : ''})</summary>
          <JobSteps job={job} />
        </details>
      ) : null}
    </div>
  );
}
