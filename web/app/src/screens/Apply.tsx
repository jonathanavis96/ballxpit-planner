import { useEffect, useState } from 'preact/hooks';
import { engine, PlanRefused } from '../engine';
import type { PlanCheck } from '../engine';
import { HelperError, type Backup, type CheckResult, type Helper } from '../helper/client';
import { currentPlan, evaluation, fileName, go, helperJob, helperStatus, jobToFollow, layout, loadSave, map, original, originalSha1, planned, readyHelper, refreshHelper, trackJob, tuned } from '../state';
import { LaunchPanel, launchInfoOf } from '../components/Launch';
import { failureNote } from '../lib/jobOutcome';
import { score as fmtScore } from '../lib/format';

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
            <p>Your layout is the same as the save, so there is nothing to write. Move buildings on the <a href="#/town">Town</a> sheet or take a proposal from <a href="#/optimise">Optimise</a> first.</p>
          ) : (
            <>
              <p><b>The save writer accepts this layout.</b> {moves.length} of {m.buildings.length} buildings move. Only their positions and turns change in the file; resources, levels and everything else stay as they are.
                {planned.value.length ? ` Planned buildings (${planned.value.length}) are not written: build them in the game.` : ''}</p>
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
              {ev ? <p class="muted">Layout score {fmtScore(ev.score.total)} (the save: {fmtScore(ev.save.total)}).</p> : null}
            </>
          )
        ) : (
          <p class="error" role="alert"><b>The save writer refuses this layout:</b> {check.refused}. Fix it on the <a href="#/town">Town</a> sheet.</p>
        )}
        {error ? <p class="error" role="alert">{error}</p> : null}
      </section>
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
        <div class="row"><button type="button" class="btn btn-primary" disabled={!ok || remote?.ok === false || job?.status === 'running'} onClick={() => setConfirm('send')}>Send to game</button></div>
      )}
      {job ? (
        <div class="job" aria-live="polite">
          <h3>{job.kind === 'restore' ? 'Restore' : 'Send to game'}: {job.status === 'running' ? 'working' : job.status === 'done' ? 'done' : 'stopped'}</h3>
          <ol class="job-steps">
            {job.steps.map((s, i) => (
              <li key={`${i}${s.name}`} class={s.ok === true ? 'is-ok' : s.ok === false ? 'is-fail' : 'is-wait'}>
                <span class="step-state">{s.ok === true ? 'Done' : s.ok === false ? 'Failed' : 'Waiting'}</span>
                <span class="step-name">{s.name.charAt(0).toUpperCase() + s.name.slice(1)}</span>
                {s.detail ? <span class="step-detail">{s.detail}</span> : null}
              </li>
            ))}
            {job.status === 'running' ? <li class="is-wait"><span class="step-state">Working</span><span class="step-name">Next step…</span></li> : null}
          </ol>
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

export function when(epoch: number | string): string {
  const d = typeof epoch === 'number' ? new Date(epoch * 1000) : new Date(epoch);
  return isNaN(d.getTime()) ? String(epoch) : d.toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' });
}
