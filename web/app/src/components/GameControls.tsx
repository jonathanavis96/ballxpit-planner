// The game controls in the top bar (asked 3 Dec 2026): Harvest now, New layout + harvest and the Auto-harvest button
// (its status on hover), all through the helper on the game PC. They show for everyone; without a connected helper a press
// opens a short prompt (what the button does, the helper download, how to connect), and a control the connected helper
// does not offer (HelperStatus.controls) says why. On the start page with no save open, Harvest now first opens the save
// the helper finds (then asks, as on every sheet); the other two need no save here. Every real press first says what it
// will do and asks; the job's live steps, its result and its recording show in the panel under the bar
// (components/HarvestJob).
import { useEffect, useState } from 'preact/hooks';
import { engine, type PlanCheck } from '../engine';
import { HelperError, type AutoHarvestStatus, type Helper, type HelperStatus } from '../helper/client';
import { fmtSecs, harvestBlocker, harvestPlan, jobSeconds } from '../lib/harvestJob';
import { HELPER_EXE_URL } from '../lib/links';
import { setDemoMode } from '../lib/demo';
import { currentPlan, demo, evaluation, go, harvestOptions, helperJob, helperStatus, jobToFollow, layout, loadError, loadFromHelper, loading, map, original, planned, playMode, readyHelper, route, setPlayMode, trackJob, tuned } from '../state';
import { autoHarvest, autoHarvestLine, setAutoHarvestOn, useAutoHarvestPoll } from './AutoHarvest';
import { HarvestJob } from './HarvestJob';
import { ErrorLine } from './ErrorLine';
import { HelperSteps } from './HelperSteps';
import { UIIcon } from './Icon';
import { RecordSwitch } from './RecordSwitch';

type Ask = 'harvest' | 'newlayout' | 'auto' | null;
/** A control's state: 'ready' (a press asks, then acts), 'no-helper' (a press shows how to get the helper), 'not-offered'
 *  (the connected helper cannot do it: a press says why). */
export type ControlState = 'ready' | 'no-helper' | 'not-offered';

/** Every control shows for everyone; what a press does depends on the helper (none, or what it offers). */
export function controlStates(h: Helper | null, st: HelperStatus | null): { harvest: ControlState; newLayout: ControlState; auto: ControlState } {
  if (!h || !st) return { harvest: 'no-helper', newLayout: 'no-helper', auto: 'no-helper' };
  return { harvest: 'ready', newLayout: st.controls?.new_layout ? 'ready' : 'not-offered', auto: st.controls?.auto_harvest ? 'ready' : 'not-offered' };
}

/** What each control does, in a sentence, for the prompt a press opens without a helper. */
export const WHAT: Record<'harvest' | 'newlayout' | 'auto', { title: string; short: string; does: string; notOffered: string }> = {
  harvest: { title: 'Harvest now', short: 'The free helper on your game PC harvests for you, at exactly the planned angle.',
    does: 'The helper backs up your save, writes this layout and its launch, starts the game, harvests at exactly the planned angle, then shows what came in.',
    notOffered: '' },
  newlayout: { title: 'New layout + harvest', short: 'The free helper on your game PC finds a better layout, puts it in the game and harvests.',
    does: 'The helper saves and closes the game, searches a new layout on that save, writes it, starts the game and harvests it, all in one go.',
    notOffered: 'This helper cannot search a layout itself (that needs the planner\'s source checkout on the game PC). Find one on the Optimise sheet instead, then press Harvest now.' },
  auto: { title: 'Auto-harvest', short: 'The free helper on your game PC harvests by itself while you are away.',
    does: 'When nobody has touched the game PC for 10 minutes and a harvest is ready, it harvests the town as it is. It moves and spends nothing; any key or mouse move stops it.',
    notOffered: 'This helper cannot run the auto-harvest on its PC, so there is nothing to switch.' },
};

const hhmm = (s?: string | null) => (s && s.length >= 16 ? s.slice(11, 16) : null);

/** The auto-harvest in a few words, the head of the button's hover card ("On · due 14:12"); the full line is autoHarvestLine. */
export function autoShort(a: AutoHarvestStatus | null): string {
  if (!a) return '…';
  if (!a.supported) return 'not here';
  if (!a.on) return a.reason === 'timer' ? 'Off · timer runs' : 'Off';
  const due = hhmm(a.harvest_due_at);
  const short = a.reason === 'harvested' ? `harvested ${hhmm(a.last_harvest?.at) ?? hhmm(a.last_tick) ?? ''}`.trim()
    : a.reason === 'harvest failed' ? 'last try stopped'
      : a.reason === 'you are here' ? 'you are here'
        : due ? `due ${due}` : (a.reason && a.reason !== 'on' && a.reason !== 'off' ? a.reason : 'on');
  return `On · ${short}`;
}

/** The Auto-harvest button's hover card: its state in a few words, then why (the last check, why it did not harvest). */
export function autoTipText(state: ControlState, a: AutoHarvestStatus | null, err: string | null): { head: string; line: string } {
  if (state === 'no-helper') return { head: 'Auto-harvest: needs the helper', line: WHAT.auto.short };
  if (state === 'not-offered') return { head: 'Auto-harvest: not on this PC', line: a && !a.supported ? autoHarvestLine(a) : WHAT.auto.notOffered };
  if (err && !a) return { head: 'Auto-harvest: no answer', line: err };
  return { head: `Auto-harvest: ${autoShort(a)}`, line: err ?? (a ? autoHarvestLine(a) : 'Asking the helper…') };
}

/** The start page's connect card, in view (already there, the link would otherwise only close the prompt). */
export function toConnect() {
  go('start');
  if (!demo.value) setPlayMode('auto');
  setTimeout(() => document.getElementById('m2-h')?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 60);
}

export function GameControls() {
  const h = readyHelper.value;
  const st = helperStatus.value;
  const cs = controlStates(h, st);
  const [ask, setAsk] = useState<Ask>(null);
  /** the prompt a press opens when it cannot act: no helper, or one that does not offer it */
  const [info, setInfo] = useState<'harvest' | 'newlayout' | 'auto' | null>(null);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  /** the helper's save is being opened for Harvest now's question */
  const [reading, setReading] = useState(false);
  const [check, setCheck] = useState<PlanCheck | null>(null);
  // the auto-harvest's status, shared with the Apply sheet's panel (components/AutoHarvest): one poll, every 30 s
  // while the page is visible, whenever a helper is connected (also one that cannot run it: its answer says why)
  useAutoHarvestPoll(cs.auto === 'no-helper' ? null : h);
  const autoCur = h && autoHarvest.value?.h === h ? autoHarvest.value : null;
  const auto = autoCur?.s ?? null;
  /** why the last status question failed (cleared by the next answer) */
  const autoErr = autoCur?.error ?? null;
  /** what the open switch question does, fixed when it opens (a poll meanwhile does not flip it) */
  const [autoTarget, setAutoTarget] = useState<boolean | null>(null);
  const [, tick] = useState(0);
  /** a job whose following broke off (the helper blipped, the PC slept): asked again every 10 s until it answers */
  const [lost, setLost] = useState<string | null>(null);

  const tracked = h && helperJob.value?.h === h ? helperJob.value : null;
  const job = tracked?.job && (tracked.job.kind === 'harvest' || tracked.job.kind === 'now' || tracked.job.kind === 'buy') ? tracked.job : null;
  const running = starting || (!!tracked && (!tracked.job || tracked.job.status === 'running'));

  // a job the helper is running that this page is not following yet (started before a reload, or in another tab), or one
  // this page lost touch with (it may have ended meanwhile): followed (again) whenever the helper answers
  useEffect(() => {
    if (!h || !st) return;
    const id = jobToFollow(h, st.job);
    if (id) void follow(id);
  }, [h, st]);
  useEffect(() => {
    if (!h || !lost) return;
    // one cheap question per 10 s; once the helper answers, follow the job again (the panel then moves on its own)
    const t = setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      h.job(lost).then(() => { setError(null); void follow(lost); }).catch((e) => {
        const code = e instanceof HelperError ? e.code : null;
        if (code === 'token' || code === 'origin' || /not found|no such job|\b404\b/i.test((e as Error).message)) {
          setLost(null); // it will not come back by asking: say so, and let the buttons go
          setError(`The helper no longer answers for that job: ${(e as Error).message}`);
          if (helperJob.value?.id === lost) helperJob.value = null;
        }
      });
    }, 10000);
    return () => clearInterval(t);
  }, [h, lost]);
  // the helper connected while its prompt was open: the prompt gives way to the button's own question
  useEffect(() => {
    if (info && cs[info === 'newlayout' ? 'newLayout' : info] === 'ready') { setInfo(null); setAsk(info); }
  }, [info, cs.harvest, cs.newLayout, cs.auto]);
  // the town was put away (leaving the demo): its question, prompt or result goes with it
  const bare = !map.value;
  useEffect(() => { if (bare) close(); }, [bare]);
  // the helper went away while a question was open: nothing to ask it any more
  // and a job lost on the last helper is not asked about on the next one
  useEffect(() => { if (!h) setAsk(null); setLost(null); }, [h]);
  useEffect(() => {
    if (ask !== 'auto') setAutoTarget(null);
    else if (autoTarget === null && auto) setAutoTarget(!auto.on);
  }, [ask, auto, autoTarget]);
  // the running job's clock moves between the helper's answers
  useEffect(() => {
    if (job?.status !== 'running') return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [job?.status]);
  // Harvest now with no save open (the start page): open the one the helper finds; the question then is about that town
  const noSave = !original.value;
  useEffect(() => {
    if (ask !== 'harvest' || !h || !noSave || loading.value) return;
    let live = true;
    setReading(true);
    loadFromHelper(h, () => live && !original.value && !loading.value)
      .then((read) => { if (live && read && loadError.value) setError(`The helper's save could not be opened: ${loadError.value}`); })
      .catch((e) => { if (live) setError(`The save could not be read from the helper: ${(e as Error).message}`); })
      .finally(() => { if (live) setReading(false); });
    return () => { live = false; setReading(false); };
  }, [ask, h, noSave]);
  // Harvest now asks first: the save writer's check of the layout on screen, as the Apply sheet does
  useEffect(() => {
    setCheck(null);
    if (ask !== 'harvest' || !original.value) return;
    let live = true;
    engine.checkPlan(original.value, currentPlan()).then((c) => { if (live) setCheck(c); }).catch((e) => { if (live) setError((e as Error).message); });
    return () => { live = false; };
  }, [ask, original.value, layout.value, planned.value, tuned.value]); // what is checked is what a press sends, as on the Apply sheet

  const plan = ask === 'harvest' && h && map.value ? harvestPlan(currentPlan(), evaluation.value) : null; // only while its question is open
  const blocker = ask === 'harvest' && h && reading ? 'Opening your save from the game PC…' : ask === 'harvest' && h ? harvestBlocker({ helper: h, mode: playMode.value, plan, check, running, noSave: !original.value }) : null;
  const total = job?.status === 'running' ? jobSeconds(job) : null;
  const autoFull = autoErr ?? (auto ? autoHarvestLine(auto) : 'Asking the helper…');
  const autoOn = cs.auto === 'ready' && !!auto?.on;
  const autoTip = autoTipText(cs.auto, auto, autoErr);

  const press = (a: 'harvest' | 'newlayout' | 'auto') => {
    setError(null);
    const state = cs[a === 'newlayout' ? 'newLayout' : a];
    if (state === 'ready') { setInfo(null); setAsk(a); } else { setAsk(null); setInfo(a); }
    setOpen(true);
  };
  const close = () => { setAsk(null); setInfo(null); setOpen(false); setError(null); };
  // Escape closes the panel, as the X does; a how-to-get-the-helper prompt also goes when the page changes or a save
  // opens (it stayed over every sheet before)
  useEffect(() => {
    if (!open) return;
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    addEventListener('keydown', k);
    return () => removeEventListener('keydown', k);
  }, [open]);
  const sheet = route.value;
  const town = map.value;
  useEffect(() => { if (info) close(); }, [sheet, town]);
  const follow = async (id: string) => {
    if (!h) return;
    setLost(null);
    await trackJob(h, id).catch((e) => {
      const j = helperJob.value?.id === id ? helperJob.value.job : null;
      if (j && j.status !== 'running') { // it ended; only reading the save back failed: nothing to ask again
        setError(`The job ${j.status === 'done' ? 'finished' : 'stopped'}, but the page could not read the save back from the helper: ${(e as Error).message} Open the save again to see it.`);
        helperJob.value = { ...helperJob.value!, over: true };
        return;
      }
      setError(`Lost touch with the helper: ${(e as Error).message} The job may still be running; asking again every 10 seconds.`);
      setLost(id);
    });
  };
  const begin = async (start: () => Promise<string>) => {
    setAsk(null); setError(null); setStarting(true);
    let id: string;
    try { id = await start(); } catch (e) {
      setStarting(false);
      if (e instanceof HelperError && e.code === 'busy' && e.job) {
        setError('The helper was already busy with another job (shown here when it is a harvest). Nothing new was started.');
        void follow(e.job);
      } else setError((e as Error).message);
      return;
    }
    setStarting(false);
    void follow(id);
  };
  const switchAuto = async (on: boolean) => {
    if (!h) return;
    setAsk(null); setError(null);
    try { await setAutoHarvestOn(h, on); if (!job) setOpen(false); } catch (e) { setError((e as Error).message); }
  };

  return (
    <div class={`game-controls${job && !open ? ' has-job' : ''}`} role="group" aria-label="Game controls">
      {/* one gold button a page: the page's own on Start, Town, Optimise and Apply */}
      <button type="button" data-track="harvest_now" class={`gc-btn gc-harvest${h && !['start', 'town', 'optimise', 'apply'].includes(route.value) ? ' gc-primary' : ''}`} disabled={running} aria-haspopup="dialog" aria-expanded={open && (ask === 'harvest' || info === 'harvest')}
        onClick={() => press('harvest')}>
        <UIIcon name="harvest" size={18} />
        <span>{!running ? 'Harvest now' : starting ? 'Starting…' : job?.kind === 'now' ? 'New layout…' : job?.kind === 'harvest' ? 'Harvesting…' : job?.kind === 'buy' ? 'Buying…' : 'Helper busy…'}</span>
        {total != null ? <span class="gc-clock">{fmtSecs(total)}</span> : null}
      </button>
      <button type="button" data-track="new_layout_harvest" class="gc-btn" disabled={running} aria-haspopup="dialog" aria-expanded={open && (ask === 'newlayout' || info === 'newlayout')} onClick={() => press('newlayout')}>
        <UIIcon name="bolt" size={18} /><span class="gc-long">New layout + harvest</span><span class="gc-short">New layout</span>
      </button>
      {/* Auto-harvest, one button like its neighbours: off, a thin gold bar on its left edge; on, the gold slides across
          and fills it (asked 4 Dec 2026). Its status is the hover card under it, and aria-pressed for screen readers. */}
      <span class="gc-auto">
        <button type="button" class="gc-btn gc-autobtn" aria-pressed={autoOn} aria-describedby="gc-auto-tip" onClick={() => press('auto')}>
          <span class="gc-long">Auto-harvest</span><span class="gc-short">Auto</span>
        </button>
        <span id="gc-auto-tip" class="gc-auto-tip" role="tooltip">
          <b>{autoTip.head}</b>{autoTip.line ? <span>{autoTip.line}</span> : null}
        </span>
      </span>
      {job && !open ? (
        <button type="button" class={`gc-btn gc-job is-${job.status}`} onClick={() => setOpen(true)}>
          {job.status === 'running' ? 'Show steps' : job.status === 'done' ? 'Result' : 'Stopped: why'}
        </button>
      ) : null}

      {open ? (
        <div class="gc-panel" role="dialog" aria-label="Game controls">
          <button type="button" class="icon-btn gc-close" aria-label="Close" onClick={close}><UIIcon name="close" /></button>
          {info ? (
            <div class="gc-info">
              <h3>{WHAT[info].title}</h3>
              <p>{cs[info === 'newlayout' ? 'newLayout' : info] === 'not-offered' ? WHAT[info].does : WHAT[info].short}</p>
              {cs[info === 'newlayout' ? 'newLayout' : info] === 'not-offered' ? <p class="hn-why">{info === 'auto' && auto && !auto.supported ? autoHarvestLine(auto) : WHAT[info].notOffered}</p> : (
                <>
                  <p><a class="btn btn-primary" data-track="download_helper" href={HELPER_EXE_URL} download="ballxpit-helper.exe" onClick={() => { if (!demo.value) setPlayMode('auto'); }}>
                    <UIIcon name="download" /> Download the helper (.exe, Windows)</a></p>
                  <HelperSteps />
                  <p class="hint">Already have it? <a href="#/start" onClick={(e) => { e.preventDefault(); close(); toConnect(); }}>Connect it</a>.</p>
                </>
              )}
            </div>
          ) : !h ? null : ask === 'harvest' ? (
            <div class="confirm">
              <p><b>Harvest with this layout now?</b> {h.mock
                ? 'This is the demo: the simulated helper plays the job through; nothing is written and no game is touched.'
                : 'The helper writes this layout, its launch and worker order when the save needs them (after a full backup), starts the game if it is closed, presses Continue, aims, launches once its check of the aim passes, then reads the save back. Leave the mouse alone until it is done. Nothing is bought, upgraded or dismantled.'}</p>
              {!h.mock ? <RecordSwitch compact /> : null}
              {blocker ? <p class="hn-why">{blocker}{!reading && playMode.value !== 'auto' ? <> <button type="button" class="btn btn-s" onClick={() => (demo.value ? setDemoMode('auto') : setPlayMode('auto'))}>Switch to Fully automated</button></> : null}</p> : null}
              <div class="row">
                <button type="button" class="btn btn-primary" disabled={!!blocker}
                  onClick={() => begin(() => h.harvest(harvestPlan(currentPlan(), evaluation.value), harvestOptions()))}>Yes, harvest</button>
                <button type="button" class="btn" onClick={close}>Not now</button>
              </div>
            </div>
          ) : ask === 'newlayout' ? (
            <div class="confirm">
              <p><b>New layout and harvest?</b> {h.mock
                ? 'This is the demo: the simulated helper plays the job through; nothing is searched, written or touched.'
                : 'The helper saves the game through its pause menu and closes it, searches a new layout on that save (about 2 minutes), writes the new positions, launch and worker order after a full backup, starts the game and harvests. Buildings move; nothing is bought, upgraded or dismantled. This page then opens the save the game wrote, so edits not yet sent are replaced.'}</p>
              <div class="row">
                <button type="button" class="btn btn-primary" disabled={running} onClick={() => begin(() => h.newLayout({}))}>Yes, new layout</button>
                <button type="button" class="btn" onClick={close}>Not now</button>
              </div>
            </div>
          ) : ask === 'auto' ? (
            <div class="confirm">
              <p><b>{autoTarget === false ? 'Turn the auto-harvest off?' : 'Turn the auto-harvest on?'}</b> {autoTarget === false
                ? 'It does nothing more on its own; a harvest it has started stops before the next thing it would press.'
                : WHAT.auto.does}</p>
              <p class="muted">{autoFull}</p>
              <div class="row">
                <button type="button" class="btn btn-primary" disabled={autoTarget === null} onClick={() => autoTarget !== null && switchAuto(autoTarget)}>{autoTarget === null ? (autoErr ? 'No answer yet' : 'Asking the helper…') : autoTarget ? 'Yes, turn it on' : 'Yes, turn it off'}</button>
                <button type="button" class="btn" onClick={close}>Not now</button>
              </div>
            </div>
          ) : null}
          {starting ? <p class="muted" role="status">Handing the job to the helper…</p> : null}
          {autoErr && ask === 'auto' ? <p class="error" role="alert">The helper did not say how the auto-harvest is: {autoErr} It asks again every 30 seconds.</p> : null}
          {job && ask !== 'harvest' && ask !== 'newlayout' ? <HarvestJob h={h} job={job} loaded={!!tracked?.loaded} title={job.kind === 'now' ? 'New layout + harvest' : job.kind === 'buy' ? 'Buying' : 'Harvest'} /> : null}
          {!job && !ask && !info && !starting && !error ? <p class="muted">Nothing running.</p> : null}
          <ErrorLine h={h} message={error} />
        </div>
      ) : null}
    </div>
  );
}
