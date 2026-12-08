import { signal } from '@preact/signals';
import { useComputed } from '@preact/signals';
import { useEffect, useMemo, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { Evaluation, MoveOrder, MoveStep, SearchProgress, SearchResult } from '../engine';
import { MetricTable } from '../components/Score';
import { SearchLive, handLine, type Sample } from '../components/SearchLive';
import { Legend } from '../components/Legend';
import { BeforeAfter, gainCallouts, StatStrip, StepGuide, StepList, Tabs, type TownByAim } from '../components/Plan';
import { AimSwitch, GuideLegend, HarvestReplayView, NOW_LABEL, newLabel, townByAimOf } from '../components/Replay';
import { Scene, SimWait, Stage } from '../components/Stage';
import { BuildingIcon, UIIcon } from '../components/Icon';
import { bdef } from '../lib/appdata';
import { signedScore, townOf, when } from '../lib/format';
import { aimGuide, evaluateOnce, harvestFor, type HarvestBundle } from '../lib/replay';
import { useAsync } from '../lib/useAsync';
import { forgetFound, type StoredFound } from '../lib/foundStore';
import { groupSteps, stepReasons } from '../lib/steps';
import { savePositions } from '../lib/saveCheck';
import { aimMode, econ, evaluation, keptFound, lastResult, map, noReserve, proposal, proposalLaunch, rateShort, reducedMotion, runSearch, saveLayout, scaffold, scoredRateNow, scoreOpts, optimiseTab, readyHelper, scoring, searching, searchScoreOpts, selected, showKeptFound, simFps, staleRate, stopSearch, searchAgain, town } from '../state';
import { FastHarvestSwitch } from '../components/FixedFrameSwitch';
import { LaunchPanel } from '../components/Launch';
import { ResultActions } from '../components/ResultActions';
import { BuildingPicker } from '../components/BuildingPicker';
import { pickOrder } from '../lib/buildPick';
import { DEMO_SECONDS, demoSearchRequest } from '../lib/demo';
import { overlays, OverlayToggles, wholeMap } from './Town';
import { SEARCH_MAX_INDEX, timeAt, timeIndex, timeLong, timeShort } from '../lib/searchTime';

const seconds = signal(30);
/** The scale under the time slider: where the steps get coarser. */
const SCALE_MARKS: [number, string][] = [[5, '5 s'], [300, '5 min'], [600, '10'], [1800, '30 min']];
const seed = signal(1);
const fromEdits = signal(false);
const plannedTypes = signal<string[]>([]);
/** The proposal's tab (Before / after, Step by step, Aim, Harvest replay); the demo's walk-through turns it too. */
export const tab = optimiseTab;

export function ScaffoldPicker() {
  const t = town.value!;
  const candidates = t.buildings.filter((b) => {
    const d = bdef(b.type);
    return d && !d.resource && (d.maxLevel > 1 || b.state !== 'kNormal');
  }).sort((a, b) => a.name.localeCompare(b.name));
  const toggle = (id: number, on: boolean) => {
    scaffold.value = on ? [...scaffold.value, id].sort((a, b) => a - b) : scaffold.value.filter((x) => x !== id);
  };
  return (
    <details class="fold-inline">
      <summary>Upgrades queued since the game last saved{scaffold.value.length ? ` (${scaffold.value.length})` : ''}</summary>
      <p class="hint">Tick a building you have started upgrading since the game last saved: it then counts as under construction, so the search puts it where workers bounce on it. This changes the score on every sheet too.</p>
      <div class="check-grid">
        {candidates.map((b) => (
          <label key={b.id} class="check">
            <input type="checkbox" checked={scaffold.value.includes(b.id)} disabled={b.state !== 'kNormal'}
              onChange={(e) => toggle(b.id, (e.currentTarget as HTMLInputElement).checked)} />
            <span>{b.name} <span class="muted">{b.state === 'kScaffold' ? 'already under construction' : b.state === 'kUpgrading' ? 'upgrading' : ''}</span></span>
          </label>
        ))}
      </div>
    </details>
  );
}

/** The Fast harvest switch right before the search, and the rate the search scores at (the maintainer's idea, 7 Dec: a layout
 *  scored at one rate and harvested at the other is not the layout it was scored as; trapdrop). */
function SearchRate({ running }: { running: boolean }) {
  const hp = readyHelper.value, r = scoredRateNow();
  return (
    <div class="field search-rate">
      {hp && !running ? <FastHarvestSwitch h={hp} /> : null}
      {r ? <p class="muted search-rate-line">Scored at <b>{rateShort(r)}</b>.</p> : null}
    </div>
  );
}

function SearchForm({ running, run }: { running: boolean; run: () => void }) {
  const m = map.value!;
  const [pickTop, pickRest] = useMemo(() => pickOrder(town.value, m.plannable), [town.value, m.plannable]);
  return (
    <form class="opt-form" onSubmit={(e) => { e.preventDefault(); if (!running) run(); }}>
      <div class="field">
        <span class="field-label">Who aims the harvest</span>
        <AimSwitch />
      </div>
      <label class="field">
        <span class="field-label time-label">Time to search <b>{timeShort(seconds.value)}</b></span>
        {/* the slider moves over the allowed times (lib/searchTime.ts): 5 s steps to 5 min, 30 s to 10 min, 60 s to 30 min */}
        <input type="range" min={0} max={SEARCH_MAX_INDEX} step={1} value={timeIndex(seconds.value)} disabled={running}
          aria-valuetext={timeLong(seconds.value)}
          onInput={(e) => { seconds.value = timeAt(Number((e.currentTarget as HTMLInputElement).value)); }} />
        <span class="time-scale" aria-hidden="true">
          {SCALE_MARKS.map(([s, t]) => <span key={s} style={{ left: `${(timeIndex(s) / SEARCH_MAX_INDEX) * 100}%` }}>{t}</span>)}
        </span>
      </label>
      <div class="field">
        <span class="field-label">Buildings I mean to build</span>
        <BuildingPicker top={pickTop} rest={pickRest} disabled={running} label="Add a building to plan"
          onPick={(t) => { plannedTypes.value = [...plannedTypes.value, t]; }} />
        {plannedTypes.value.length ? (
          <ul class="chips">
            {plannedTypes.value.map((t, i) => (
              <li key={`${t}${i}`}><BuildingIcon type={t} size={16} /> {bdef(t)?.name ?? t}
                <button type="button" class="chip-x" aria-label={`Remove ${bdef(t)?.name ?? t}`} disabled={running}
                  onClick={() => { plannedTypes.value = plannedTypes.value.filter((_, j) => j !== i); }}><UIIcon name="close" size={12} /></button>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
      <SearchRate running={running} />
      <div class="row">
        {/* while it runs, Stop sits on the live stats above */}
        <button type="submit" data-track="search" class="btn btn-primary btn-l search-go" disabled={running}><UIIcon name="bolt" /> {running ? 'Searching…' : `Search for ${timeLong(seconds.value)}`}</button>
      </div>
      <details class="fold-inline">
        <summary>More options</summary>
      <div class="row">
        <fieldset class="radios">
          <legend class="field-label">Start from</legend>
          <div class="seg seg-s">
            <button type="button" class={!fromEdits.value ? 'is-on' : ''} aria-pressed={!fromEdits.value} disabled={running} onClick={() => { fromEdits.value = false; }}>The save</button>
            <button type="button" class={fromEdits.value ? 'is-on' : ''} aria-pressed={fromEdits.value} disabled={running} onClick={() => { fromEdits.value = true; }}>My edits</button>
          </div>
        </fieldset>
        <label class="field small">
          <span class="field-label">Seed</span>
          <input type="number" min={1} value={seed.value} disabled={running} onInput={(e) => { seed.value = Number((e.currentTarget as HTMLInputElement).value) || 1; }} />
        </label>
      </div>
      <label class="check">
        <input type="checkbox" checked={!noReserve.value} disabled={running} onChange={(e) => { noReserve.value = !(e.currentTarget as HTMLInputElement).checked; }} />
        <span>Keep room for house blueprints I own but haven't built</span>
      </label>
        <ScaffoldPicker />
      </details>
    </form>
  );
}

/** Scroll so `el` sits just below the sticky masthead, whose height changes with the window's width (125-177 px on a
 *  phone), so a fixed scroll-margin cannot clear it. */
function belowMasthead(el: Element) {
  const under = document.querySelector('.masthead')?.getBoundingClientRect().bottom ?? 0;
  scrollTo({ top: Math.max(0, scrollY + el.getBoundingClientRect().top - under - 12), behavior: reducedMotion.value ? 'auto' : 'smooth' });
}

const NO_ORDER = 'No order the game can follow was found: the town has too few free spots to park the buildings in the way. The steps are in the order that overlaps least; some land on a building that has not moved yet.';

/** What the running (or last) search reports, four times a second: read only by the two parts that show it, so a report
 *  does not render the whole sheet. */
const progress = signal<SearchProgress | null>(null);
const hist = signal<Sample[]>([]);
/** Both layouts' figures in both aims, per pair of harvests (Optimise's townByAim). */
const townCache = new WeakMap<HarvestBundle, WeakMap<HarvestBundle, Promise<TownByAim>>>();
/** The save the last search's stats belong to: they stay while the sheet is closed and opened again on it. */
let statsFor: unknown = null;

/** Put a kept result's search settings back on the form, so Search again asks for the same search. */
function restoreSettings(f: StoredFound) {
  const s = f.settings;
  if (!s) return;
  if (s.seconds) seconds.value = s.seconds;
  if (s.seed) seed.value = s.seed;
  fromEdits.value = !!s.startFromEdits;
  plannedTypes.value = s.planned ?? [];
  noReserve.value = !!s.noReserve;
  if (s.scaffold?.length && !scaffold.value.length) scaffold.value = s.scaffold;
}
/** The kept result was found with the upgrades marked queued now (or none marked now, when they can be put back). */
const sameScaffold = (f: StoredFound) => {
  const a = f.settings?.scaffold ?? [], b = scaffold.value;
  return !b.length || (a.length === b.length && a.every((x, i) => x === b[i]));
};

/** The move order of each result, worked out once: opening the sheet again shows it at once. A run the sheet left before it
 *  ended is dropped (it was aborted) and asked again next time. */
const orders = new WeakMap<object, { m: unknown; p: Promise<MoveOrder>; ac: AbortController; value?: MoveOrder; done?: boolean }>();
function orderFor(layoutObj: SearchResult['layout'], m: unknown) {
  let o = orders.get(layoutObj);
  if (o && o.m !== m) o = undefined;
  if (!o) {
    const ac = new AbortController();
    const entry: { m: unknown; p: Promise<MoveOrder>; ac: AbortController; value?: MoveOrder; done?: boolean } = { m, ac, p: null! };
    entry.p = engine.moveOrder(layoutObj, ac.signal).then((value) => {
      if (!value.ok) console.warn('No move order found for this proposal (shown on screen):', value.error);
      const v = value.ok ? value : { ...value, error: NO_ORDER };
      entry.value = v; entry.done = true;
      return v;
    }, (e) => {
      if ((e as Error).name === 'AbortError') { if (orders.get(layoutObj) === entry) orders.delete(layoutObj); throw e; }
      console.warn(e);
      const v: MoveOrder = { ok: false, steps: [], error: 'The order of moves could not be worked out; the layout itself is unaffected.' };
      entry.value = v; entry.done = true;
      return v;
    });
    orders.set(layoutObj, entry);
    o = entry;
  }
  return o;
}

function LiveSearch({ running, aim }: { running: boolean; aim: typeof aimMode.value }) {
  const p = progress.value;
  const [stopAsked, setStopAsked] = useState(false);
  useEffect(() => { if (!running) setStopAsked(false); }, [running]);
  const stopping = running && (stopAsked || !!p?.stopping);
  return (
    <section class="panel" aria-labelledby="prog-h">
      <header class="panel-head">
        <h2 id="prog-h">{running ? <><span class="live-dot" aria-hidden="true" />{stopping ? 'Stopping' : 'Searching'}</> : 'Last search'}</h2>
        {running ? <button type="button" class="btn btn-s stop-search" disabled={stopping}
          onClick={() => { setStopAsked(true); stopSearch(); }}>{stopping ? 'Stopping…' : 'Stop and use the best'}</button> : null}
      </header>
      <SearchLive p={p} h={hist.value} running={running} aim={aim} map={map.value!} />
      <p class="hint">Stop uses the best layout found so far.</p>
    </section>
  );
}

function SearchScene({ running }: { running: boolean }) {
  const m = map.value!;
  const ev = evaluation.value;
  const focusKey = useComputed(() => progress.value?.changed?.join(',') ?? '');
  const layers = useMemo(() => (running && focusKey.value ? { focus: focusKey.value.split(',').map(Number) } : undefined), [running, focusKey.value]);
  return (
    <Scene map={m} buildings={ev?.buildings ?? m.buildings} relations={ev?.relations} overlays={overlays.value} whole={wholeMap.value}
      layers={layers}
      selected={selected.value} onSelect={(id) => { selected.value = id; }} label="Your layout as it stands" />
  );
}

export function Optimise() {
  const m = map.value!;
  const ev = evaluation.value;
  const running = searching.value;
  // the last search's stats belong to the save it ran on
  useEffect(() => {
    if (!searching.value && statsFor !== m) { progress.value = null; hist.value = []; }
    statsFor = m;
  }, [m]);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const [runAim, setRunAim] = useState(aimMode.value);
  const [showing, setShowing] = useState(false);
  // the result on show: the proposal, else the last search's result on this save after it was used (the way back from
  // Apply), until the player asks to search again
  const last = lastResult.value;
  const prop = searchAgain.value ? null : proposal.value ?? last;
  // leaving the sheet stops its search, keeping the best layout found (the proposal when the player comes back); a
  // proposal's move order is worked out in a worker, ended with the sheet
  // the search workers start now, so a search's whole budget is spent searching
  useEffect(() => { engine.warm?.(); return stopSearch; }, []);

  const run = async () => {
    // where the keyboard was when the search started: the form's Search button, or (the demo) its Next button
    const from = document.activeElement;
    const fromForm = !!from && (from.classList.contains('search-go') || !!from.closest('.side form'));
    setError(null);
    progress.value = null;
    hist.value = [];
    setRunAim(aimMode.value);
    proposal.value = null;
    searchAgain.value = false;
    // the live stats sit above the form, and the keyboard goes to their Stop button (the Search button it was on is now
    // disabled). The page stays where the player has it; only on a phone, when the stats are wholly off screen, are they
    // brought into view (scripts/demo-scroll-check.mjs holds a desktop page still)
    setTimeout(() => {
      // only when the search was started from the form (the demo's Next would otherwise hand a second Enter to Stop)
      if (fromForm) {
        document.querySelector<HTMLButtonElement>('.stop-search')?.focus({ preventScroll: true });
      }
      const h = document.getElementById('prog-h');
      const r = h?.getBoundingClientRect();
      if (h && r && matchMedia('(max-width: 560px)').matches && (r.top >= innerHeight || r.bottom <= 0)) {
        belowMasthead(h.closest('.panel-head') ?? h); // the whole header row: its Stop button is taller than the heading
      }
    }, 150);
    try {
      // a search starts from the save's launch (searchScoreOpts: no tuned launch), in the chosen aim mode and goal
      const res = await runSearch({
        ...searchScoreOpts(), seed: seed.value, seconds: seconds.value, startFromEdits: fromEdits.value,
        planned: plannedTypes.value, noReserve: noReserve.value,
      }, (q) => {
        hist.value = [...hist.value, { t: q.elapsedMs, iters: q.iters, harvests: q.harvests ?? 0, best: q.best }];
        progress.value = q;
      });
      if (res) {
        tab.value = 'harvest';
        setActive(0);
        // the result's headline replaces the form, which is gone: scrolled down to the live stats or the Search button, it
        // would land above the window or under the sticky masthead, so it is brought into view below the masthead
        setTimeout(() => {
          const h = document.querySelector('.proposal-title h1');
          const r = h?.getBoundingClientRect();
          const under = document.querySelector('.masthead')?.getBoundingClientRect().bottom ?? 0;
          if (h && r && (r.top < under || r.top >= innerHeight)) belowMasthead(h);
          // the Stop button the keyboard was on is gone: the result's headline takes it
          if (h instanceof HTMLElement && (document.activeElement === document.body || !document.activeElement)) h.focus({ preventScroll: true });
        }, 50);
      }
    } catch (e) {
      if ((e as Error).name !== 'AbortError') setError((e as Error).message);
    } finally {
      // stopped (no result): the keyboard goes back to the Search button, as the Stop button it was on is gone
      setTimeout(() => {
        if (!proposal.value && (document.activeElement === document.body || !document.activeElement)) {
          document.querySelector<HTMLButtonElement>('.search-go')?.focus({ preventScroll: true });
        }
      }, 50);
    }
  };
  // the move order the game can follow, from the save to the proposal
  // (kept per result: orderFor) — one still running when the sheet closes is ended with it
  const [order, setOrder] = useState<{ for: unknown; value: MoveOrder } | null>(null);
  useEffect(() => {
    if (!prop) { setOrder(null); return; }
    let live = true;
    const o = orderFor(prop.layout, m);
    o.p.then((value) => { if (live) setOrder({ for: prop.layout, value }); }).catch(() => undefined);
    return () => {
      live = false;
      // dropped at once: the sheet opened again straight away asks it afresh, not the aborted run
      if (!o.done) { o.ac.abort(); if (orders.get(prop.layout) === o) orders.delete(prop.layout); }
    };
  }, [prop?.layout, m]);
  const known = prop ? orders.get(prop.layout) : undefined;
  const seq = { value: order && prop && order.for === prop.layout ? order.value : known?.m === m && known.done ? known.value ?? null : null };
  const steps: MoveStep[] = useMemo(() => seq.value?.steps ?? [], [seq.value]);
  const groups = useMemo(() => groupSteps(m, steps), [m, steps]);
  const reasons = useMemo(() => stepReasons(m, steps, groups), [m, steps, groups]);
  // "Check my game": the helper reads the save on the game PC (read-only)
  const hp = readyHelper.value;
  const check = useMemo(() => (hp && prop ? () => savePositions(hp, m, prop.layout) : null), [hp, prop, m]);

  // one traced harvest each, both aim scores and the aim report. Neither depends on the aim mode (harvestFor): switching
  // "By hand" / "Helper aims" only changes which of the two is marked, so it is not in the keys
  const opts = { ...scoreOpts(), aim: prop?.evaluation.sim?.aimMode ?? aimMode.value, launch: undefined, staff: undefined, staffing: undefined, hutAim: undefined };
  const repBefore = useAsync<HarvestBundle>(() => (prop ? harvestFor(saveLayout(), [], opts, town.value) : null), [prop, simFps.value]);
  const repAfter = useAsync<HarvestBundle>(() => (prop ? harvestFor(prop.layout, prop.planned, { ...opts, launch: prop.launch, staff: prop.evaluation.sim?.staff, staffing: prop.staffing ?? prop.evaluation.sim?.staffing, hutAim: prop.hutAim }, town.value) : null), [prop, simFps.value]);

  const saveEval = useAsync<Evaluation>(() => (prop ? evaluateOnce(saveLayout(), [], { ...scoreOpts(), launch: undefined, staff: undefined, staffing: undefined, hutAim: undefined }, town.value) : null), [prop, simFps.value]);
  // what the town makes in both aims, now and proposed (each layout at its own launch): the headline's unit, for the
  // strip's other-aim figure and the title's two aims. The aim view's scores are the search's totals, which also take
  // off layout-rule penalties and the cost of each move.
  const townByAim = useAsync<TownByAim>(() => {
    const b = repBefore.value?.aim, a = repAfter.value?.aim;
    if (!prop || !b || !a) return null;
    // the same two harvests give the same figures: kept with them, so the sheet opened again shows them at once
    const had = townCache.get(repAfter.value!)?.get(repBefore.value!);
    if (had) return had;
    // each layout at its own launch, in both aims: the save at its saved launch, the proposal at the search's launch
    // and staff (the headline's figures; one number per aim mode on every page)
    const o = { ...opts, launch: prop.launch, staff: prop.evaluation.sim?.staff, staffing: prop.staffing ?? prop.evaluation.sim?.staffing, hutAim: prop.hutAim };
    const made = Promise.all([townByAimOf(b, saveLayout(), [], { ...opts, staffing: undefined, hutAim: undefined }, town.value), townByAimOf(a, prop.layout, prop.planned, o, town.value)])
      .then(([before, after]) => ({ before, after }));
    let byBefore = townCache.get(repAfter.value!);
    if (!byBefore) townCache.set(repAfter.value!, (byBefore = new WeakMap()));
    byBefore.set(repBefore.value!, made);
    made.catch(() => byBefore!.delete(repBefore.value!));
    return made;
  }, [repBefore.value, repAfter.value]);
  const hb = repBefore.value?.view.check[aimMode.value], ha = repAfter.value?.view.check[aimMode.value];
  const vals = econ.value ? { ...econ.value.values, ...scoring.value.values } : null;
  // the demo's walk-through asks for a search of DEMO_SECONDS from the save (lib/demo.ts)
  useEffect(() => {
    if (!demoSearchRequest.value || running || prop) return;
    demoSearchRequest.value = 0;
    seconds.value = DEMO_SECONDS;
    fromEdits.value = false;
    void run();
  }, [demoSearchRequest.value]);
  // a page opened again on the same save (a reload, a tab that was closed): the last search's finished result comes back
  // by itself, with the settings it was found with
  const autoKept = !prop && !running && !searchAgain.value && !last ? keptFound.value : null;
  const autoShow = !!autoKept && autoKept.ended && sameScaffold(autoKept) && !demoSearchRequest.value;
  useEffect(() => {
    if (!autoShow || !autoKept || showing) return;
    setShowing(true);
    restoreSettings(autoKept);
    showKeptFound(autoKept).catch((e) => setError((e as Error).message)).finally(() => setShowing(false));
  }, [autoShow, autoKept?.at]);
  const pins = useMemo(() => (prop ? gainCallouts(prop.evaluation.buildings, hb, ha, saveEval.value?.relations, prop.evaluation.relations, vals) : []),
    [prop, hb, ha, saveEval.value]);


  if (!prop) {
    const live = <LiveSearch running={running} aim={runAim} />;
    const kept = running || (searchAgain.value && last) ? null : keptFound.value;
    return (
      <div class="workspace search-view">
        <Stage label="Your town" tools={<OverlayToggles />} foot={<Legend />}>
          <SearchScene running={running} />
        </Stage>
        <aside class="side">
          {/* a running search's live stats come first, where the Search button was: below the form they were off screen */}
          {running ? live : null}
          {running && error ? <p class="error" role="alert">{error}</p> : null}
          {!running && searchAgain.value && (proposal.value ?? last) ? (
            <section class="panel kept-found" aria-labelledby="kept-h">
              <header class="panel-head"><h2 id="kept-h">Your last result</h2></header>
              <p>It stays until a new search starts or the game saves the town again.</p>
              <div class="row">
                <button type="button" class="btn btn-primary back-to-result" onClick={() => { searchAgain.value = false; }}>Back to the result</button>
              </div>
            </section>
          ) : null}
          {kept ? (
            <section class="panel kept-found" aria-labelledby="kept-h">
              <header class="panel-head"><h2 id="kept-h">A layout your last search found</h2></header>
              <p>The search of {when(kept.at / 1000)}{kept.ended ? '' : ' (cut short)'} found a layout for this save that is not in use.</p>
              <div class="row">
                <button type="button" class="btn btn-primary" disabled={showing} onClick={() => {
                  setShowing(true);
                  restoreSettings(kept);
                  showKeptFound(kept).catch((e) => setError((e as Error).message)).finally(() => setShowing(false));
                }}>{showing ? 'Scoring it…' : 'Show it'}</button>
                <button type="button" class="btn" disabled={showing} onClick={forgetFound}>Forget it</button>
              </div>
            </section>
          ) : null}
          {/* a running search's progress takes the form's place */}
          {running ? null : (
            <section class="panel" aria-labelledby="opt-h">
              <header class="panel-head"><h2 id="opt-h">Find a better layout</h2></header>
              <SearchForm running={running} run={run} />
              {error ? <p class="error" role="alert">{error}</p> : null}
            </section>
          )}
          {!running && hist.value.length ? live : null}
        </aside>
      </div>
    );
  }

  // the engine scores the save at the proposal's launch (pe.save); every figure shown compares with what the town makes
  // now at its own launch, the Town sheet's number (saveEval; the maintainer's decision, 4 Dec)
  const pe = saveEval.value ? { ...prop.evaluation, save: saveEval.value.score } : prop.evaluation;
  const before: Evaluation = { ...pe, score: pe.save };
  // better: the search's own score (value, layout-rule penalties and moves), both at its launch; gain: what the town
  // makes an hour, against now
  const better = prop.evaluation.score.total - prop.evaluation.save.total;
  const gain = saveEval.value ? townOf(pe.score) - townOf(pe.save) : null;
  const guide = repAfter.value ? aimGuide(repAfter.value) : null;
  const propLaunch = proposalLaunch(prop);
  // the Fast harvest switched since the search: its own score is at the other rate (the strip's figures follow simFps)
  const stale = staleRate(prop);

  return (
    <div class="proposal-view">
      <header class="proposal-head">
        <div class="proposal-title">
          {prop.stopped ? <p class="muted">Stopped early: the best layout found until then.</p> : null}
          {prop.hand ? <p class="muted">{handLine(prop.iters, prop.hand)}</p> : null}
          <h1 tabIndex={-1}>{better <= 0.05 ? 'Nothing better turned up this time'
            : gain == null && !saveEval.error ? 'Comparing with your town now…'
            : gain != null && gain > 0.05 ? <>A better town: <span class="up">{signedScore(gain)}</span> {pe.econ ? 'gold equivalents an hour' : 'points'}</>
            : 'A better layout'}</h1>
          {townByAim.error || repAfter.error || repBefore.error ? <p class="error">{townByAim.error ?? repAfter.error ?? repBefore.error}</p> : null}
          {stale ? (
            <p class="warn-bar rate-stale" role="status">
              This layout was scored at {rateShort(stale.then)}; your harvests now run at {rateShort(stale.now)}, so its numbers
              may not hold.{' '}
              <button type="button" class="btn btn-s" onClick={() => { searchAgain.value = true; }}>Search again at {Math.round(stale.now.fps)} Hz</button>
            </p>
          ) : null}
        </div>
        <ResultActions prop={prop} />
      </header>
      <StatStrip before={before} after={pe} moves={pe.relations.moved.length} steps={groups.length || pe.relations.moved.length} aim={aimMode.value}
        town={townByAim.value} />

      <div class="workspace">
        <Stage label="The new layout" tools={<Tabs label="How to show the proposal" value={tab.value} onChange={(v) => { tab.value = v; }}
          items={[['harvest', 'Harvest replay', 'harvest'], ['compare', 'Before / after', 'slider'], ['steps', 'Step by step', 'steps'], ['aim', 'How to aim', 'target']]} />}
          foot={tab.value === 'aim' && guide ? <GuideLegend />
            : tab.value === 'compare' ? <button type="button" class="btn btn-primary btn-s replay-next" onClick={() => { tab.value = 'steps'; setActive(0); }}><UIIcon name="steps" /> Step by step <UIIcon name="next" size={12} /></button>
            : null}>
          {tab.value === 'compare' ? (
            <BeforeAfter map={m} before={m.buildings} after={pe.buildings} beforeRel={saveEval.value?.relations} afterRel={pe.relations}
              overlays={{ ...overlays.value, reach: false, aura: false }} callouts={pins} guide={aimMode.value === 'human' ? guide : null} labels={['Now (your save)', 'New layout']}
              afterLaunch={prop.launch} />
          ) : tab.value === 'steps' ? (
            !seq.value ? <p class="muted pad">Working out an order of moves the game can follow…</p> : (
              <>
                {!seq.value.ok ? <p class="warn-bar" role="status">{seq.value.error}</p> : null}
                {groups.length ? <StepGuide map={m} base={m.buildings} steps={steps} groups={groups} reasons={reasons} overlays={overlays.value} active={active} setActive={setActive} check={check} shortest={seq.value?.shortest} />
                  : <p class="muted pad">Nothing moves.</p>}
              </>
            )
          ) : tab.value === 'aim' ? (
            guide && repAfter.value ? (
              <Scene map={m} buildings={pe.buildings} overlays={{ ...overlays.value, reach: false, aura: false, covered: false, launch: false }}
                layers={{ guide, focus: guide.hitId != null ? [guide.hitId] : [], launchX: null }}
                label={`How to aim on the proposal: stand at x ${guide.stand[0].toFixed(2)}, put the cursor far up the aim line, and the preview line first touches ${guide.target}.`} />
            ) : <p class={repAfter.error ? 'error' : 'muted pad'}>{repAfter.error ?? 'Working out the aim…'}</p>
          ) : (
            repBefore.value && repAfter.value ? (
              <HarvestReplayView map={m} overlays={overlays.value} gain={saveEval.value ? pe : null} sides={[
                { key: 'before', label: NOW_LABEL, rep: repBefore.value.replay, buildings: m.buildings },
                { key: 'after', label: newLabel('search'), rep: repAfter.value.replay, buildings: pe.buildings },
              ]} onNext={{ label: 'Before / after', icon: 'slider', go: () => { tab.value = 'compare'; } }} />
            ) : repBefore.error || repAfter.error ? <p class="error">{repBefore.error ?? repAfter.error}</p>
              : <SimWait map={m} buildings={pe.buildings} overlays={{ ...overlays.value, reach: false, aura: false }} label="The proposal" text="Simulating both harvests…" />
          )}
        </Stage>

        <aside class="side">
          <section class="panel" aria-labelledby="steps-h">
            <header class="panel-head"><h2 id="steps-h">Steps in the game</h2><span class="count">{groups.length}</span></header>
            {seq.value ? (
              <>
                {!seq.value.ok ? <p class="warn">No order the game can follow was found; these overlap.</p> : null}
                <StepList groups={groups} steps={steps} top={3} active={tab.value === 'steps' ? active : -1} onPick={(i) => { tab.value = 'steps'; setActive(i); }} />
              </>
            ) : <p class="muted">Working out the order…</p>}
          </section>
          {propLaunch ? <LaunchPanel ev={pe} launch={propLaunch} /> : null}
          <details class="panel fold">
            <summary class="panel-head"><h2>Every number, now and proposed</h2></summary>
            <MetricTable ev={ev} compare={pe} />
          </details>
        </aside>
      </div>
    </div>
  );
}
