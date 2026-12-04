import { useEffect, useState } from 'preact/hooks';
import { engine, PlanRefused } from '../engine';
import type { Evaluation, PlanCheck } from '../engine';
import { HelperError, type Backup, type CheckResult, type Helper } from '../helper/client';
import { setDemoMode } from '../lib/demo';
import { acceptProposal, backToResult, canGoBackToResult, currentPlan, demo, evaluation, fileName, go, harvestOptions, helperJob, helperStatus, jobToFollow, keptFound, layout, loadSave, map, original, originalSha1, planned, playMode, proposal, readyHelper, searching, refreshHelper, sendAsked, setPlayMode, trackJob, tuned, workerChanges, launchChanged } from '../state';
import { mapX, pastWalk } from '../lib/aimReach';
import { LaunchPanel, launchInfoOf } from '../components/Launch';
import { AutoHarvest } from '../components/AutoHarvest';
import { FastHarvestSwitch, FrameRateSetting } from '../components/FixedFrameSwitch';
import { RecordSwitch } from '../components/RecordSwitch';
import { OverlaySwitch } from '../components/OverlaySwitch';
import { ErrorLine } from '../components/ErrorLine';
import { fmtSecs, harvestBlocker, harvestPlan, jobSeconds } from '../lib/harvestJob';
import { HandsOff } from '../components/HandsOff';
import { AimView } from '../components/AimView';
import { HarvestJob, JobSteps } from '../components/HarvestJob';
import { changeWords } from '../lib/staffing';
import { score as fmtScore, townOf, when } from '../lib/format';
import { HandSteps } from '../components/HandSteps';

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

  // Send to game and Restore only for the helper in use, once it has answered (never the player's own in the demo)
  const hp = readyHelper.value;
  const moves = check?.changes ?? [];
  // the helper and the downloaded save both write who works where (engine-rs writer.rs, as save_layout.py --staff)
  const workers = workerChanges.value.length;
  // a new launch alone is a change too: the downloaded save writes it (launch_exact), and it may stand where no one can walk
  const nothing = check?.ok && moves.length === 0 && !workers && !launchChanged.value;

  const downloadNew = async () => {
    setBusy(true); setError(null); setDone(null);
    try {
      const plan = currentPlan();
      const r = await engine.writeSave(original.value!, plan);
      download(r.bytes, 'meta1.yankai');
      const t = tuned.value;
      const li = t ? launchInfoOf(t, evaluation.value) : null;
      // the writer puts the plan's launch_exact into LastHarvestX / LastHarvestAim: the game starts the harvest there
      setDone(`New save downloaded: ${r.changes.length} buildings move${workers ? `, ${workers} ${workers === 1 ? 'building changes worker' : 'buildings change worker'}` : ''}${plan.launch_exact ? ', your launch spot is set' : ''}, nothing else changes.`
        + (li ? plan.launch_exact
          ? ` Your save already puts you at the right spot (x ${mapX(li.x_tile).toFixed(2)} on the map): ${pastWalk(li.x_world) ? 'do not walk, just aim' : 'aim'} ${li.angle_deg.toFixed(1)}° (see Launch for this layout).`
          : ` Then harvest from x ${mapX(li.x_tile).toFixed(2)} on the map, aim ${li.angle_deg.toFixed(1)}° (see Launch for this layout): the save keeps its old launch.` : ''));
    } catch (e) {
      setError(e instanceof PlanRefused ? `The save writer refused this layout: ${e.message}` : (e as Error).message);
    } finally { setBusy(false); }
  };

  return (
    <div class="apply">
      <section class="apply-plan" aria-labelledby="plan-h">
        <h1 id="plan-h">Put the layout into your game</h1>
        {canGoBackToResult.value ? <p><button type="button" class="btn btn-s" onClick={backToResult}>Back to the result</button></p> : null}
        {!check ? <p class="muted">Checking the layout against your save…</p> : check.ok ? (
          nothing ? (
            <>
              {proposal.value || keptFound.value ? (
                <p>Your last search found another layout, but it is not in use yet, so there is nothing to write. {proposal.value ? 'Use it here, or look at it first.' : 'Look at it first, then use it.'}</p>
              ) : searching.value ? (
                <p>The search is still running. When it ends, press “Send to game and harvest” or “Put it in my save file” there.</p>
              ) : (
                <p>Your layout is the same as the save, so there is nothing to write yet. Find a better layout first, or move buildings yourself.</p>
              )}
              <div class="row">
                {proposal.value ? <button type="button" class="btn btn-primary" onClick={() => acceptProposal(proposal.value!)}>Use the layout the search found</button> : null}
                <button type="button" class={proposal.value ? 'btn' : 'btn btn-primary'} onClick={() => go('optimise')}>{proposal.value || keptFound.value ? 'Look at it' : 'Find a better layout'}</button>
                <button type="button" class="btn" onClick={() => go('town')}>Move buildings on the Town sheet</button>
              </div>
            </>
          ) : (
            <>
              <p><b>{moves.length || !workers ? `${moves.length} of ${m.buildings.length} buildings move.` : 'No building moves.'}</b>{workers ? ` ${workers} ${workers === 1 ? 'building changes' : 'buildings change'} worker.` : ''}{planned.value.length ? ` Planned buildings (${planned.value.length}) are built in the game.` : ''}
                {ev ? <> {fmtScore(townOf(ev.save))} → <b class="up">{fmtScore(townOf(ev.score))}</b> {ev.econ ? 'gold equivalents an hour' : 'points'}.</> : null}</p>
            </>
          )
        ) : (
          <p class="error" role="alert"><b>The save writer refuses this layout:</b> {check.refused}. Fix it on the <a href="#/town">Town</a> sheet.</p>
        )}
        {error ? <p class="error" role="alert">{error}</p> : null}
      </section>
      {hp ? <HarvestNow key={keyOf(hp)} h={hp} check={check} ev={ev} changes={moves.length} workers={workers} /> : null}

      {hp ? <HelperApply key={keyOf(hp)} h={hp} ok={!!check?.ok && (moves.length > 0 || workers > 0)} /> : nothing ? null : (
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
      {check?.ok && !nothing ? <HandSteps map={m} layout={layout.value} helper={hp} /> : null}
      {hp ? <LaunchPanel ev={ev} /> : <AimView />}
      {hp ? null : <p class="muted">Want the game to do this for you? <a href="#/start" onClick={() => go('start')}>Connect the helper</a>.</p>}
    </div>
  );
}

/** A question a result's button opened: the keyboard starts on it (not on its Yes). Once, not again at a re-render. */
const focusOnce = (el: HTMLElement | null) => { if (el && !el.dataset.focused) { el.dataset.focused = '1'; el.focus(); } };

function HelperApply({ h, ok }: { h: Helper; ok: boolean }) {
  const st = helperStatus.value!;
  const [backups, setBackups] = useState<Backup[]>([]);
  const [error, setError] = useState<string | null>(null);
  // a result's "Send without harvesting" opens the question straight away
  const [asked] = useState(() => { const a = sendAsked.peek() === 'send'; if (a) sendAsked.value = null; return a; });
  const [confirm, setConfirm] = useState<string | null>(asked ? 'send' : null);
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
  /** pressed, and the helper has not answered yet */
  const [starting, setStarting] = useState<'apply' | 'restore' | null>(null);
  const busy = !!starting || job?.status === 'running';
  // neither check may have refused the layout: the helper closes the game before it finds out
  const blocked = !ok || remote?.ok === false || busy;
  const run = async (kind: 'apply' | 'restore', start: () => Promise<string>) => {
    setError(null); setConfirm(null); setStarting(kind);
    try { const id = await start(); setStarting(null); await follow(id); } catch (e) {
      setStarting(null);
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
  // Send writes positions only: the save keeps its old launch, and a tuned spot past the walkable x cannot be reached
  const t = tuned.value;
  const sendWalk = t && pastWalk(launchInfoOf(t, evaluation.value).x_world)
    ? 'Send writes only the positions: your save keeps its old launch spot, and this layout\'s spot is too far from the lift to walk to. Use Send to game and harvest, or Download new save: they put you there.'
    : null;
  const refresh = async () => {
    setRefreshing(true); setError(null);
    try { await loadSave(await h.save(), 'meta1.yankai', { source: h.mock ? null : { kind: 'helper', h } }); await refreshHelper(); } catch (e) { setError((e as Error).message); } finally { setRefreshing(false); }
  };

  return (
    <section class="apply-helper" aria-labelledby="hp-h">
      <h2 id="hp-h">Send without harvesting{h.mock ? ' (simulated)' : ''}</h2>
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
        <div class="confirm" role="alertdialog" aria-labelledby="cf-h" tabIndex={-1} ref={asked ? focusOnce : undefined}>
          <p id="cf-h"><b>Send this layout to the game?</b> The helper closes the game normally, waits for Steam Cloud, backs up the whole save folder, writes only the new positions, checks the file, starts the game and presses Continue.</p>
          <div class="row">
            <button type="button" class="btn btn-primary" disabled={blocked} onClick={() => run('apply', () => h.apply(currentPlan(), true))}>Yes, send it</button>
            <button type="button" class="btn" onClick={() => setConfirm(null)}>Not now</button>
          </div>
        </div>
      ) : (
        <div class="row"><button type="button" class="btn" disabled={blocked} onClick={() => setConfirm('send')}>Send to game</button>
          <span class="hint">Writes the layout and starts the game, without harvesting.</span></div>
      )}
      {sendWalk ? <p class="warn" role="note">{sendWalk}</p> : null}
      {starting ? <HandsOff job={null} sending={starting} mock={h.mock} /> : null}
      {starting ? null : job && job.kind === 'now' ? (
        <HarvestJob h={h} job={job} loaded={!!tracked?.loaded} title="New layout + harvest" />
      ) : job && (job.kind === 'apply' || job.kind === 'restore') ? (
        <div class="job" aria-live="polite">
          <h3>{job.kind === 'restore' ? 'Restore' : 'Send to game'}: {job.status === 'running' ? 'working' : job.status === 'done' ? 'done' : 'stopped'}</h3>
          <HandsOff job={job} mock={h.mock} />
          {job.status === 'running' ? null : <details class="hn-steps" open={job.status === 'failed'}><summary>Every step and its time</summary><JobSteps job={job} /></details>}
          {job.status === 'failed' ? <ErrorLine h={h} job={job} /> : null}
          {note ? <p class="ok" role="status">{note}</p> : null}
          {shot ? <figure class="shot"><img src={shot} alt="The game after the helper pressed Continue" /><figcaption>What the game showed after Continue.</figcaption></figure> : null}
        </div>
      ) : null}
      <ErrorLine h={h} message={error} />
      <h3>Backups the helper made</h3>
      {backups.length ? (
        <table class="moves">
          <thead><tr><th scope="col">When</th><th scope="col">Why</th><th scope="col">Files</th><th scope="col"><span class="visually-hidden">Action</span></th></tr></thead>
          <tbody>
            {backups.map((b) => (
              <tr key={b.id}>
                <td>{b.time.replace('T', ' ')}</td><td>{b.note}{b.verified ? '' : <span class="muted"> (no checksums)</span>}</td><td>{b.files.length}</td>
                <td>{confirm === b.id
                  ? <span class="row"><button type="button" class="btn btn-primary" disabled={busy} onClick={() => run('restore', () => h.restore(b.id, true))}>Put it back</button><button type="button" class="btn" onClick={() => setConfirm(null)}>Cancel</button></span>
                  : <button type="button" class="btn" disabled={busy} onClick={() => setConfirm(b.id)}>Restore</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p class="muted">No backups yet. The helper makes one before every write.</p>}
    </section>
  );
}

/** The one-button harvest (Fully automated): the helper's harvest job (helper/harvest.py) writes the layout, launch and
 *  worker order when the save needs them, starts the game, presses Continue, aims, launches and reads the save back.
 *  Disabled with the reason when it cannot run. A failed job shows the helper's message and is never retried here. */
function HarvestNow({ h, check, ev, changes, workers }: { h: Helper | null; check: PlanCheck | null; ev: Evaluation | null;
  /** buildings the plan moves: some, and the button sends the layout too */
  changes: number;
  /** buildings whose worker the plan changes */
  workers: number }) {
  const send = changes > 0 || workers > 0;
  const tracked = h && helperJob.value?.h === h ? helperJob.value : null;
  const job = tracked?.job ?? null;
  const mine = job?.kind === 'harvest' ? job : null;
  // a result's "Send to game and harvest" opens the question straight away
  const [asked] = useState(() => { const a = sendAsked.peek() === 'harvest'; if (a) sendAsked.value = null; return a && !!h; });
  const [confirm, setConfirm] = useState(asked);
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
      id = await h.harvest(harvestPlan(currentPlan(), evaluation.value), force ? { ...harvestOptions(), force: true } : harvestOptions());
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

  const total = mine ? jobSeconds(mine) : null;
  return (
    <section class={`harvest-now${auto && h ? ' is-ready' : ''}`} aria-labelledby="hn-h">
      <div class="hn-head">
        <div>
          <p class="hn-kicker">{auto ? 'Fully automated' : 'Manual mode'}{h?.mock ? ' · simulated helper' : ''}</p>
          <h2 id="hn-h">{send ? 'Send to game and harvest' : 'Harvest now'}</h2>
          <p class="hn-lede">Backs up your save, writes the layout, starts the game, aims and launches.</p>
        </div>
        <div class="hn-act">
          <button type="button" class="btn btn-primary btn-l" disabled={!!blocker || confirm}
            aria-describedby={blocker ? 'hn-why' : undefined} onClick={() => setConfirm(true)}>
            {harvesting ? 'Harvesting…' : send ? 'Send to game and harvest' : 'Harvest now'}
          </button>
          {total != null && mine?.status === 'running' ? <span class="hn-clock" aria-label="time so far">{fmtSecs(total)}</span> : null}
        </div>
      </div>
      {blocker && !harvesting ? (
        <p id="hn-why" class="hn-why">{blocker}{!auto ? <> <button type="button" class="btn btn-s" onClick={() => (demo.value ? setDemoMode('auto') : setPlayMode('auto'))}>Switch to Fully automated</button></> : null}
          {auto && !h ? <> <a href="#/start" onClick={() => go('start')}>Connect the helper</a></> : null}</p>
      ) : null}
      {confirm && h ? (
        <div class="confirm" role="alertdialog" aria-labelledby="hn-cf" tabIndex={-1} ref={asked ? focusOnce : undefined}>
          <p id="hn-cf"><b>{send ? `Send this layout (${changeWords(changes, workers)}) and harvest now?` : 'Harvest with this layout now?'}</b> {h.mock
            ? 'This is the demo: the simulated helper plays the job through; nothing is written and no game is touched.'
            : 'The game is closed normally if it runs and the save folder is backed up before anything is written. The helper then clicks in the game window on its own: leave the mouse alone until it is done.'}</p>
          <div class="row">
            <button type="button" class="btn btn-primary" disabled={!!blocker} onClick={() => start()}>{send ? 'Yes, send and harvest' : 'Yes, harvest'}</button>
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
      {starting ? <HandsOff job={null} sending="harvest" mock={h?.mock} /> : null}
      {mine ? (
        <HarvestJob h={h} job={mine} loaded={!!tracked?.loaded} title="Harvest" />
      ) : null}
      <ErrorLine h={h} message={error} />
      {auto && h ? <><OverlaySwitch h={h} /><FrameRateSetting /><FastHarvestSwitch h={h} /><RecordSwitch /><AutoHarvest h={h} /></> : null}
    </section>
  );
}

/** A message as a sentence: ends with a full stop (a browser's "Failed to fetch" has none). */
const sentence = (m: string) => (/[.!?…]$/.test(m.trim()) ? m.trim() : `${m.trim()}.`);
