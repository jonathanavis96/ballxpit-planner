import { useEffect, useState } from 'preact/hooks';
import { engine, PlanRefused } from '../engine';
import type { Evaluation, PlanCheck } from '../engine';
import { HARVEST_NOW, HelperError, type Backup, type CheckResult, type Helper, type Job } from '../helper/client';
import { setDemoMode } from '../lib/demo';
import { currentPlan, demo, evaluation, fileName, go, helperJob, helperStatus, jobToFollow, layout, loadSave, map, original, originalSha1, planned, playMode, readyHelper, refreshHelper, setPlayMode, trackJob, tuned } from '../state';
import { LaunchPanel, launchInfoOf } from '../components/Launch';
import { failureNote } from '../lib/jobOutcome';
import { fmtSecs, forecastVsActual, harvestBlocker, harvestPlan, jobSeconds, recordingOf } from '../lib/harvestJob';
import { score as fmtScore, townOf, when } from '../lib/format';

const SAVE_DIR = '%USERPROFILE%\\AppData\\LocalLow\\Kenny Sun\\BALL x PIT';

function download(bytes: Uint8Array, name: string) {
  const url = URL.createObjectURL(new Blob([bytes as BlobPart], { type: 'application/octet-stream' }));
  const a = Object.assign(document.createElement('a'), { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
const stamp = () => new Date().toISOString().slice(0, 16).replace(/[-:]/g, '').replace('T', '-');
/** One key per helper object, so a new helper (the demo's mode switched, another token) gets a fresh panel. */
const helperKeys = new WeakMap<Helper, number>();
let helperCount = 0;
const keyOf = (h: Helper) => { if (!helperKeys.has(h)) helperKeys.set(h, ++helperCount); return helperKeys.get(h)!; };

export function Apply() {
  const ev = evaluation.value;
  const m = map.value!;
  const [check, setCheck] = useState<PlanCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!original.value) return;
    let live = true;
    setCheck(null);
    engine.checkPlan(original.value, currentPlan()).then((c) => { if (live) setCheck(c); }).catch((e) => { if (live) setError((e as Error).message); });
    return () => { live = false; };
  }, [layout.value, planned.value, tuned.value]);

  const names = new Map(m.buildings.map((b) => [b.id, b.name]));
  // Send to game and Restore only for the helper in use, once it has answered (never the player's own in the demo)
  const hp = readyHelper.value;
  const moves = check?.changes ?? [];
  const nothing = check?.ok && moves.length === 0;

  const downloadNew = async () => {
    setBusy(true); setError(null); setDone(null);
    try {
      const r = await engine.writeSave(original.value!, currentPlan());
      download(r.bytes, 'meta1.yankai');
      const t = tuned.value;
      const li = t ? launchInfoOf(t, evaluation.value) : null;
      setDone(`New save downloaded: ${r.changes.length} buildings move, nothing else changes.`
        + (li ? ` Then harvest from tile x ${li.x_tile.toFixed(2)}, aim ${li.angle_deg.toFixed(1)}° (see Launch for this layout): the save keeps its old launch.` : ''));
    } catch (e) {
      setError(e instanceof PlanRefused ? `The save writer refused this layout: ${e.message}` : (e as Error).message);
    } finally { setBusy(false); }
  };

  return (
    <div class="apply">
      <section class="apply-plan" aria-labelledby="plan-h">
        <h1 id="plan-h">Put the layout into your game</h1>
        {!check ? <p class="muted">Checking the layout against your save…</p> : check.ok ? (
          nothing ? (
            <>
              <p>Your layout is the same as the save, so there is nothing to write yet. Find a better layout first, or move buildings yourself.</p>
              <div class="row">
                <button type="button" class="btn btn-primary" onClick={() => go('optimise')}>Find a better layout</button>
                <button type="button" class="btn" onClick={() => go('town')}>Move buildings on the Town sheet</button>
              </div>
            </>
          ) : (
            <>
              <p><b>The save writer accepts this layout.</b> {moves.length} of {m.buildings.length} buildings move. Only their positions and turns change in the file; resources, levels and everything else stay as they are.
                {planned.value.length ? ` Planned buildings (${planned.value.length}) are not written: build them in the game.` : ''}</p>
              {/* a long list of moves would push the way to write it far down the page: folded past a few */}
              <details class="fold-inline moves-fold" open={moves.length <= 8}>
              <summary>Every building that moves ({moves.length}), from and to</summary>
              <table class="moves">
                <thead><tr><th scope="col">#</th><th scope="col">Building</th><th scope="col">From</th><th scope="col">To</th></tr></thead>
                <tbody>
                  {moves.map((c, i) => (
                    <tr key={c.id}>
                      <td class="n">{i + 1}</td><td>{names.get(c.id) ?? c.type}</td>
                      <td>{c.from[0]},{c.from[1]}{c.from[2] ? `, turned ${c.from[2] * 90}°` : ''}</td>
                      <td>{c.to[0]},{c.to[1]}{c.to[2] ? `, turned ${c.to[2] * 90}°` : ''}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </details>
              {ev ? <p class="muted">The town makes {fmtScore(townOf(ev.score))} {ev.econ ? 'gold equivalents an hour' : 'points'} with this layout (the save: {fmtScore(townOf(ev.save))}).</p> : null}
            </>
          )
        ) : (
          <p class="error" role="alert"><b>The save writer refuses this layout:</b> {check.refused}. Fix it on the <a href="#/town">Town</a> sheet.</p>
        )}
        {error ? <p class="error" role="alert">{error}</p> : null}
      </section>
      <HarvestNow key={hp ? keyOf(hp) : 0} h={hp} check={check} ev={ev} />
      <LaunchPanel ev={ev} />

      {hp ? <HelperApply key={keyOf(hp)} h={hp} ok={!!check?.ok && !nothing} /> : (
        <section class="apply-download" aria-labelledby="dl-h">
          <h2 id="dl-h">Without the helper: download and swap the file</h2>
          <div class="row">
            <button type="button" class="btn btn-primary" disabled={!check?.ok || nothing || busy} onClick={downloadNew}>{busy ? 'Writing…' : 'Download new save'}</button>
            <button type="button" class="btn" disabled={!original.value} onClick={() => download(original.value!, `meta1-backup-${stamp()}.yankai`)}>Download my original (backup)</button>
          </div>
          {done ? <p class="ok" role="status">{done}</p> : null}
          <ol class="steps">
            <li><b>Close the game</b> and wait a few seconds, so Steam finishes syncing the save to Steam Cloud. The game saves while it runs, so an edit made with it open would be overwritten.</li>
            <li>Keep the backup file somewhere safe. It is the save you opened here ({fileName.value}), unchanged.</li>
            <li>Open the save folder: <code>{SAVE_DIR}</code> (paste it into the File Explorer address bar).</li>
            <li>Replace <code>meta1.yankai</code> with the new file. Leave <code>meta1_backup.yankai</code> alone: it is the game's own last save, and the game falls back to it if a file will not load.</li>
            <li>Start the game. If Steam asks which copy to keep, choose <b>the copy on this computer</b>; the cloud copy would undo the change.</li>
          </ol>
          <p class="hint">To undo: close the game and put the backup file back as <code>meta1.yankai</code>.</p>
        </section>
      )}
      {hp ? null : <p class="muted">Want the game to do this for you? <a href="#/start" onClick={() => go('start')}>Connect the helper</a> on the PC with the game.</p>}
    </div>
  );
}

function HelperApply({ h, ok }: { h: Helper; ok: boolean }) {
  const st = helperStatus.value!;
  const [backups, setBackups] = useState<Backup[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [remote, setRemote] = useState<CheckResult | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  // The job is followed by the app (state.ts trackJob), not by this sheet: it goes on, and a finished write or restore
  // still reads the save, while the player is on another sheet, and shows here again on return. Only a job on `h`.
  const tracked = helperJob.value?.h === h ? helperJob.value : null;
  const job = tracked?.job ?? null;
  const shot = tracked?.shot ?? null;
  const note = tracked?.over && tracked.loaded ? 'Loaded the save the game has now, so every sheet shows it.' : null;
  const follow = async (id: string) => {
    const r = await trackJob(h, id);
    if (r) h.backups().then(setBackups).catch(() => undefined);
  };
  const run = async (start: () => Promise<string>) => {
    setError(null); setConfirm(null);
    try { await follow(await start()); } catch (e) {
      if (e instanceof HelperError && e.code === 'busy' && e.job) { setError('The helper was already busy; showing that job.'); await follow(e.job).catch(() => undefined); }
      else setError((e as Error).message);
    }
  };

  // any followed job that ends (a harvest started from Harvest now too) may have made a backup: list them again
  useEffect(() => {
    if (tracked?.over) h.backups().then(setBackups).catch(() => undefined);
  }, [tracked?.id, tracked?.over]);
  useEffect(() => {
    h.backups().then(setBackups).catch((e) => setError((e as Error).message));
    // joining a job the app is following already refreshes the backups when it ends (state.ts jobToFollow)
    const pending = jobToFollow(h, st.job);
    if (pending) void follow(pending).catch((e) => setError((e as Error).message));
  }, [h]);
  useEffect(() => {
    let live = true;
    h.check(currentPlan()).then((c) => { if (live) setRemote(c); }).catch((e) => { if (live) setError((e as Error).message); });
    return () => { live = false; };
  }, [h, layout.value, st.save_sha1]);

  const stale = !h.mock && originalSha1.value && st.save_sha1 && originalSha1.value !== st.save_sha1;
  const refresh = async () => {
    setRefreshing(true); setError(null);
    try { await loadSave(await h.save(), 'meta1.yankai'); await refreshHelper(); } catch (e) { setError((e as Error).message); } finally { setRefreshing(false); }
  };

  return (
    <section class="apply-helper" aria-labelledby="hp-h">
      <h2 id="hp-h">Send it with the helper{h.mock ? ' (simulated: no helper is running and nothing is written)' : ''}</h2>
      <p>Save on the game PC: <code>{st.save_path}</code>, last written {when(st.save_mtime)}. The game is {st.game_running ? 'running (the helper closes it first)' : 'closed'}.
        {' '}{st.cloud_synced == null ? 'The Steam Cloud check is turned off in the helper.' : st.cloud_synced ? 'Steam Cloud holds this file.' : 'Steam Cloud has not synced this file yet; the helper waits for it.'}</p>
      {stale ? (
        <div class="confirm" role="alert">
          <p><b>The save on the game PC has changed since you loaded it here.</b> The helper always writes into the newest file, so the layout still applies, but scores and upgrades on these sheets describe the older save.</p>
          <button type="button" class="btn" disabled={refreshing} onClick={refresh}>{refreshing ? 'Reading…' : 'Refresh from game'}</button>
        </div>
      ) : (
        <p><button type="button" class="btn btn-quiet" disabled={refreshing} onClick={refresh}>{refreshing ? 'Reading…' : 'Refresh from game'}</button></p>
      )}
      {remote ? (remote.ok
        ? <p class="muted">The helper checked this layout against the save on the game PC: {remote.moved?.length ?? 0} of {remote.n_buildings} buildings move.</p>
        : <p class="error" role="alert">The helper refuses this layout for the save on the game PC: {remote.refused}</p>) : null}
      {confirm === 'send' ? (
        <div class="confirm" role="alertdialog" aria-labelledby="cf-h">
          <p id="cf-h"><b>Send this layout to the game?</b> The helper closes the game normally, waits for Steam Cloud, backs up the whole save folder, writes only the new positions, checks the file, starts the game and presses Continue.</p>
          <div class="row">
            <button type="button" class="btn btn-primary" onClick={() => run(() => h.apply(currentPlan(), true))}>Yes, send it</button>
            <button type="button" class="btn" onClick={() => setConfirm(null)}>Not now</button>
          </div>
        </div>
      ) : (
        <div class="row"><button type="button" class="btn" disabled={!ok || remote?.ok === false || job?.status === 'running'} onClick={() => setConfirm('send')}>Send to game</button>
          <span class="hint">Writes the layout and starts the game, without harvesting.</span></div>
      )}
      {job && job.kind !== 'harvest' ? (
        <div class="job" aria-live="polite">
          <h3>{job.kind === 'restore' ? 'Restore' : 'Send to game'}: {job.status === 'running' ? 'working' : job.status === 'done' ? 'done' : 'stopped'}</h3>
          <JobSteps job={job} />
          {job.status === 'failed' ? (
            <p class="error" role="alert">{failureNote(job)}</p>
          ) : null}
          {note ? <p class="ok" role="status">{note}</p> : null}
          {shot ? <figure class="shot"><img src={shot} alt="The game after the helper pressed Continue" /><figcaption>What the game showed after Continue.</figcaption></figure> : null}
        </div>
      ) : null}
      {error ? <p class="error" role="alert">{error}</p> : null}
      <h3>Backups the helper made</h3>
      {backups.length ? (
        <table class="moves">
          <thead><tr><th scope="col">When</th><th scope="col">Why</th><th scope="col">Files</th><th scope="col"><span class="visually-hidden">Action</span></th></tr></thead>
          <tbody>
            {backups.map((b) => (
              <tr key={b.id}>
                <td>{b.time.replace('T', ' ')}</td><td>{b.note}{b.verified ? '' : <span class="muted"> (no checksums)</span>}</td><td>{b.files.length}</td>
                <td>{confirm === b.id
                  ? <span class="row"><button type="button" class="btn btn-primary" onClick={() => run(() => h.restore(b.id, true))}>Put it back</button><button type="button" class="btn" onClick={() => setConfirm(null)}>Cancel</button></span>
                  : <button type="button" class="btn" disabled={job?.status === 'running'} onClick={() => setConfirm(b.id)}>Restore</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p class="muted">No backups yet. The helper makes one before every write.</p>}
    </section>
  );
}

/** A helper job's steps as they come in, each with the time it took (helper/jobs.py stamps every step). */
function JobSteps({ job }: { job: Job }) {
  const last = [...job.steps].reverse().find((s) => s.at != null)?.at ?? 0;
  const total = jobSeconds(job);
  const current = job.status === 'running' && total != null ? Math.max(0, total - last) : null;
  return (
    <ol class="job-steps">
      {job.steps.map((s, i) => (
        <li key={`${i}${s.name}`} class={s.ok === true ? 'is-ok' : s.ok === false ? 'is-fail' : 'is-wait'}>
          <span class="step-state">{s.ok === true ? 'Done' : s.ok === false ? 'Failed' : 'Waiting'}</span>
          <span class="step-name">{s.name.charAt(0).toUpperCase() + s.name.slice(1)}</span>
          {s.secs != null ? <span class="step-time" title={s.at != null ? `${fmtSecs(s.at)} from the start` : undefined}>{fmtSecs(s.secs)}</span> : null}
          {s.detail ? <span class="step-detail">{s.detail}</span> : null}
        </li>
      ))}
      {job.status === 'running' ? (
        <li class="is-wait is-now"><span class="step-state">Working</span><span class="step-name">Next step…</span>
          {current != null ? <span class="step-time">{fmtSecs(current)}</span> : null}</li>
      ) : null}
    </ol>
  );
}

/** The one-button harvest (Fully automated): the helper's harvest job (helper/harvest.py) writes the layout, launch and
 *  worker order when the save needs them, starts the game, presses Continue, aims, launches and reads the save back.
 *  Disabled with the reason when it cannot run. A failed job shows the helper's message and is never retried here. */
function HarvestNow({ h, check, ev }: { h: Helper | null; check: PlanCheck | null; ev: Evaluation | null }) {
  const tracked = h && helperJob.value?.h === h ? helperJob.value : null;
  const job = tracked?.job ?? null;
  const mine = job?.kind === 'harvest' ? job : null;
  const [confirm, setConfirm] = useState(false);
  const [starting, setStarting] = useState(false);
  /** the id of the harvest this card started, so its own job never reads as "the helper is busy" */
  const [own, setOwn] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** the helper's reason for refusing a plan its search marked not acceptable (offered: run anyway) */
  const [refused, setRefused] = useState<string | null>(null);
  // the clock of the step under way moves between the helper's answers too
  const [, tick] = useState(0);
  useEffect(() => {
    if (mine?.status !== 'running') return;
    const t = setInterval(() => tick((n) => n + 1), 500);
    return () => clearInterval(t);
  }, [mine?.status]);

  const running = starting || (!!tracked && (!job || job.status === 'running'));
  // this card's own harvest under way: from the click until the job ends (also before the helper's first answer)
  const harvesting = starting || mine?.status === 'running' || (!!own && tracked?.id === own && !job);
  const plan = harvestPlan(currentPlan(), ev);
  const blocker = harvestBlocker({ helper: h, mode: playMode.value, plan, check, running });
  const auto = playMode.value === 'auto';

  const start = async (force = false) => {
    if (!h) return;
    setConfirm(false); setError(null); setRefused(null); setStarting(true);
    let id: string;
    try {
      id = await h.harvest(harvestPlan(currentPlan(), evaluation.value), force ? { ...HARVEST_NOW, force: true } : HARVEST_NOW);
    } catch (e) {
      setStarting(false);
      if (e instanceof HelperError && e.code === 'refused') {
        setRefused(e.message);
        return;
      }
      if (e instanceof HelperError && e.code === 'busy' && e.job) {
        setError('The helper was already busy with another job; showing that one. Nothing new was started.');
        await trackJob(h, e.job).catch(() => undefined);
      } else setError((e as Error).message);
      return;
    }
    setOwn(id);
    setStarting(false);
    // following the job asks the helper every second; a failure to reach it is shown, never answered with a retry
    await trackJob(h, id).catch((e) => {
      const j = helperJob.value?.h === h ? helperJob.value.job : null;
      setError(j && j.id === id && j.status !== 'running'
        ? `The harvest ${j.status === 'done' ? 'finished' : 'stopped'}, but the page could not read the save back from the helper: ${sentence((e as Error).message)} Open the save again to see it.`
        : `Lost touch with the helper while it harvested: ${sentence((e as Error).message)} The job may still be running: reopen this sheet to follow it again.`);
    });
  };

  const rows = forecastVsActual(mine);
  const rec = recordingOf(mine);
  const failed = mine?.status === 'failed' ? mine.steps.find((s) => s.ok === false) : null;
  const rl = mine?.result?.recorded_launch;
  const total = mine ? jobSeconds(mine) : null;
  return (
    <section class={`harvest-now${auto && h ? ' is-ready' : ''}`} aria-labelledby="hn-h">
      <div class="hn-head">
        <div>
          <p class="hn-kicker">{auto ? 'Fully automated' : 'Manual mode'}{h?.mock ? ' · simulated helper' : ''}</p>
          <h2 id="hn-h">Harvest now</h2>
          <p class="hn-lede">One button for the whole harvest: the helper writes this layout, its launch and worker order
            into the save when they are not there yet (after a full backup), starts the game, presses Continue, aims,
            launches only once its check of the aim passes, then reads the save back and compares what came in with the forecast.</p>
        </div>
        <div class="hn-act">
          <button type="button" class="btn btn-primary btn-l" disabled={!!blocker || confirm}
            aria-describedby={blocker ? 'hn-why' : undefined} onClick={() => setConfirm(true)}>
            {harvesting ? 'Harvesting…' : 'Harvest now'}
          </button>
          {total != null && mine?.status === 'running' ? <span class="hn-clock" aria-label="time so far">{fmtSecs(total)}</span> : null}
        </div>
      </div>
      {blocker && !harvesting ? (
        <p id="hn-why" class="hn-why">{blocker}{!auto ? <> <button type="button" class="btn btn-s" onClick={() => (demo.value ? setDemoMode('auto') : setPlayMode('auto'))}>Switch to Fully automated</button></> : null}
          {auto && !h ? <> <a href="#/start" onClick={() => go('start')}>Connect the helper</a></> : null}</p>
      ) : null}
      {confirm && h ? (
        <div class="confirm" role="alertdialog" aria-labelledby="hn-cf">
          <p id="hn-cf"><b>Harvest with this layout now?</b> {h.mock
            ? 'This is the demo: the simulated helper plays the job through; nothing is written and no game is touched.'
            : 'The game is closed normally if it runs and the save folder is backed up before anything is written. The helper then clicks in the game window on its own: leave the mouse alone until it is done.'}</p>
          <div class="row">
            <button type="button" class="btn btn-primary" onClick={() => start()}>Yes, harvest</button>
            <button type="button" class="btn" onClick={() => setConfirm(false)}>Not now</button>
          </div>
        </div>
      ) : null}
      {refused && h ? (
        <div class="confirm" role="alertdialog" aria-labelledby="hn-rf">
          <p id="hn-rf"><b>The helper did not run this plan:</b> {refused}</p>
          <div class="row">
            <button type="button" class="btn" onClick={() => start(true)}>Run anyway</button>
            <button type="button" class="btn btn-primary" onClick={() => setRefused(null)}>Keep my save as it is</button>
          </div>
        </div>
      ) : null}
      {starting ? <p class="muted" role="status">Handing the job to the helper…</p> : null}
      {mine ? (
        <div class="job hn-job" aria-live="polite">
          <h3>Harvest: {mine.status === 'running' ? 'working' : mine.status === 'done' ? 'done' : 'stopped'}
            {mine.status !== 'running' && total != null ? <span class="muted"> in {fmtSecs(total)}</span> : null}</h3>
          {mine.status === 'running' ? <JobSteps job={mine} /> : null}
          {failed ? (
            <div class="error hn-fail" role="alert">
              <p><b>The helper stopped at “{failed.name}”:</b> {failed.detail}</p>
              <p>{failureNote(mine)}</p>
            </div>
          ) : null}
          {rows.length ? (
            <>
              <h3>Forecast against what came in</h3>
              <div class="hn-table">
                <table class="moves fva">
                  <thead><tr><th scope="col">Resource</th><th scope="col">Forecast</th><th scope="col">10–90 %</th><th scope="col">Actual</th><th scope="col">Difference</th></tr></thead>
                  <tbody>
                    {rows.map((r) => (
                      <tr key={r.key}>
                        <th scope="row">{r.label}</th>
                        <td class="num">{r.forecast ? Math.round(r.forecast.median) : '–'}</td>
                        <td class="num muted">{r.forecast ? `${Math.round(r.forecast.p10)}–${Math.round(r.forecast.p90)}` : '–'}</td>
                        <td class="num"><b>{r.actual ?? '–'}</b></td>
                        <td class={`num ${r.inRange ? 'ok' : 'muted'}`}>{r.diff == null ? '–' : `${r.diff > 0 ? '+' : r.diff < 0 ? '−' : '±'}${Math.abs(Math.round(r.diff))}`}
                          {r.inRange == null ? null : <span class="fva-tag">{r.inRange ? 'in range' : r.diff! > 0 ? 'above range' : 'below range'}</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p class="hint">Forecast: the simulator's median over 64 runs from the save before the launch, at the launch
                the game recorded. Actual: the save after the harvest minus the save before.{h?.mock ? ' The demo\'s numbers are made up.' : ''}</p>
            </>
          ) : mine.status === 'done' ? <p class="muted">The helper did not report a forecast for this harvest.</p> : null}
          {rl ? <p class="muted">The game recorded the launch {rl.dx_tiles >= 0 ? '+' : '−'}{Math.abs(rl.dx_tiles).toFixed(3)} tile and {rl.dangle >= 0 ? '+' : '−'}{Math.abs(rl.dangle).toFixed(2)}° from the plan.</p> : null}
          {rec ? (
            <p class="hn-rec">Recording: {rec.href ? <a href={rec.href} target="_blank" rel="noopener">watch the harvest</a>
              : <><code>{rec.path}</code> <span class="muted">in the helper's folder on its PC</span></>}</p>
          ) : null}
          {mine.status === 'done' && tracked?.loaded ? <p class="ok" role="status">Loaded the save the game wrote after the harvest, so every sheet shows it.</p> : null}
          {mine.status !== 'running' ? (
            <details class="hn-steps" open={mine.status === 'failed'}>
              <summary>Every step and its time ({mine.steps.length} steps{total != null ? `, ${fmtSecs(total)}` : ''})</summary>
              <JobSteps job={mine} />
            </details>
          ) : null}
        </div>
      ) : null}
      {error ? <p class="error" role="alert">{error}</p> : null}
    </section>
  );
}

/** A message as a sentence: ends with a full stop (a browser's "Failed to fetch" has none). */
const sentence = (m: string) => (/[.!?…]$/.test(m.trim()) ? m.trim() : `${m.trim()}.`);
