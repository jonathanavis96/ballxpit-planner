import { signal } from '@preact/signals';
import { useComputed } from '@preact/signals';
import { useEffect, useMemo, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { Evaluation, PlayerGoal, SearchProgress } from '../engine';
import { MetricTable } from '../components/Score';
import { SearchLive, type Sample } from '../components/SearchLive';
import { Legend } from '../components/Legend';
import { BeforeAfter, gainCallouts, StatStrip, StepList, StepPlayer, Tabs, type TownByAim } from '../components/Plan';
import { AimGuideSteps, AimPanel, AimSwitch, GuideLegend, HarvestReplayView, townByAimOf } from '../components/Replay';
import { Scene, SimWait, Stage } from '../components/Stage';
import { BuildingIcon, UIIcon } from '../components/Icon';
import { bdef } from '../lib/appdata';
import { num, plural, ruleCount, score, signedScore, townOf, when } from '../lib/format';
import { aimGuide, harvestFor, type HarvestBundle } from '../lib/replay';
import { useAsync } from '../lib/useAsync';
import type { MoveStep } from '../lib/sequence';
import { moveOrder, type MoveOrder } from '../lib/moveOrder';
import { forgetFound } from '../lib/foundStore';
import { groupSteps } from '../lib/steps';
import {
  acceptProposal, aimMode, econ, evaluation, go, goal, keptFound, map, noReserve, proposal, proposalLaunch, reducedMotion, runSearch, saveLayout, scaffold, scoreOpts,
  optimiseTab, scoring, searching, searchScoreOpts, selected, showKeptFound, simFps, stopSearch, town,
} from '../state';
import { launchInfoOf } from '../components/Launch';
import { BuildingPicker } from '../components/BuildingPicker';
import { pickOrder } from '../lib/buildPick';
import { helperChange } from '../components/Replay';
import { DEMO_SECONDS, demoSearchRequest } from '../lib/demo';
import { overlays, OverlayToggles, wholeMap } from './Town';

const seconds = signal(30);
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

const GOAL_CHOICES: { value: PlayerGoal; label: string; hint: string }[] = [
  { value: 'build', label: 'Finish buildings and upgrades fastest',
    hint: 'Workers bounce on every building under construction or being upgraded as often as they can, so each one finishes in as few harvests as possible.' },
  { value: 'mixed', label: 'A bit of both',
    hint: 'Construction and upgrades still get worker bounces every harvest, and the rest of the town is set up for gold and stone.' },
  { value: 'resources', label: 'Most gold and stone',
    hint: 'The layout that gathers the most; buildings under construction still get some bounces, but take more harvests to finish.' },
];

/** What the player is saving for (layout.py --goal), picked before the search; default construction first. */
export function GoalPicker({ disabled }: { disabled: boolean }) {
  return (
    <fieldset class="radios goal-picker">
      <legend class="field-label">What are you saving for?</legend>
      {GOAL_CHOICES.map((g) => (
        <label key={g.value} class="check">
          <input type="radio" name="goal" checked={goal.value === g.value} disabled={disabled}
            onChange={() => { goal.value = g.value; }} />
          <span><b>{g.label}</b> <span class="muted">{g.hint}</span></span>
        </label>
      ))}
    </fieldset>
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
        <span class="hint">{aimMode.value === 'human'
          ? 'By hand: the search prefers layouts that still work when your aim is a few degrees off.'
          : 'Helper aims: the helper sets the exact launch, so the search may rely on one precise shot.'}</span>
      </div>
      <label class="field">
        <span class="field-label">Time to search: <b>{seconds.value} s</b></span>
        <input type="range" min={5} max={300} step={5} value={seconds.value} disabled={running}
          onInput={(e) => { seconds.value = Number((e.currentTarget as HTMLInputElement).value); }} />
      </label>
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
        ) : <span class="hint">The search places these in the room left over, after the main search.</span>}
      </div>
      <ScaffoldPicker />
      <GoalPicker disabled={running} />
      <div class="row">
        {/* while it runs, Stop sits on the live stats above */}
        <button type="submit" class="btn btn-primary btn-l search-go" disabled={running}><UIIcon name="bolt" /> {running ? 'Searching…' : `Search for ${seconds.value} seconds`}</button>
      </div>
    </form>
  );
}

/** Scroll so `el` sits just below the sticky masthead, whose height changes with the window's width (125-177 px on a
 *  phone), so a fixed scroll-margin cannot clear it. */
function belowMasthead(el: Element) {
  const under = document.querySelector('.masthead')?.getBoundingClientRect().bottom ?? 0;
  scrollTo({ top: Math.max(0, scrollY + el.getBoundingClientRect().top - under - 12), behavior: reducedMotion.value ? 'auto' : 'smooth' });
}

/** What the running (or last) search reports, four times a second: read only by the two parts that show it, so a report
 *  does not render the whole sheet. */
const progress = signal<SearchProgress | null>(null);
const hist = signal<Sample[]>([]);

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
          onClick={() => { setStopAsked(true); stopSearch(); }}>{stopping ? 'Stopping…' : 'Stop'}</button> : null}
      </header>
      <SearchLive p={p} h={hist.value} running={running} aim={aim} map={map.value!} />
      <p class="hint">A search runs its whole time unless you stop it. Stop keeps the best layout found so far. More time usually finds a slightly better layout.</p>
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
  useEffect(() => { if (!searching.value) { progress.value = null; hist.value = []; } }, [m]);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const [runAim, setRunAim] = useState(aimMode.value);
  const [showing, setShowing] = useState(false);
  const prop = proposal.value;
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
        tab.value = 'compare';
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
  // the layout goes to the editor with the launch, worker order and Gold Mine staff it was scored at (undoable)
  const accept = () => {
    if (!prop) return;
    acceptProposal(prop);
    go('town');
  };

  // the move order the game can follow, from the save to the proposal
  const [order, setOrder] = useState<{ for: unknown; value: MoveOrder } | null>(null);
  useEffect(() => {
    if (!prop) { setOrder(null); return; }
    let live = true;
    const o = moveOrder(m, m.buildings, prop.layout);
    o.done.then((value) => { if (live) setOrder({ for: prop, value }); }).catch((e) => console.warn(e));
    return () => { live = false; o.stop(); };
  }, [prop, m]);
  const seq = { value: order && order.for === prop ? order.value : null };
  const steps: MoveStep[] = useMemo(() => seq.value?.steps ?? [], [seq.value]);
  const groups = useMemo(() => groupSteps(m, steps), [m, steps]);

  // one traced harvest each, both aim scores and the aim report
  const opts = { ...scoreOpts(), aim: aimMode.value, launch: undefined, staff: undefined };
  const repBefore = useAsync<HarvestBundle>(() => (prop ? harvestFor(saveLayout(), [], opts, town.value) : null), [prop, aimMode.value, simFps.value]);
  const repAfter = useAsync<HarvestBundle>(() => (prop ? harvestFor(prop.layout, prop.planned, { ...opts, launch: prop.launch, staff: prop.evaluation.sim?.staff }, town.value) : null), [prop, aimMode.value, simFps.value]);

  const saveEval = useAsync<Evaluation>(() => (prop ? engine.evaluate(saveLayout(), [], { ...scoreOpts(), launch: undefined, staff: undefined }) : null), [prop, simFps.value]);
  // what the town makes in both aims, now and proposed (the helper at its own best launch): the headline's unit, for the
  // strip's other-aim figure and the title's two aims. The aim view's scores are the search's totals, which also take
  // off layout-rule penalties and the cost of each move.
  const townByAim = useAsync<TownByAim>(() => {
    const b = repBefore.value?.aim, a = repAfter.value?.aim;
    if (!prop || !b || !a) return null;
    // both layouts at the proposal's launch and staff, as the headline scores them (pe.save); the helper at each
    // layout's own best launch
    const o = { ...opts, launch: prop.launch, staff: prop.evaluation.sim?.staff };
    return Promise.all([townByAimOf(b, saveLayout(), [], o), townByAimOf(a, prop.layout, prop.planned, o)])
      .then(([before, after]) => ({ before, after }));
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
  const pins = useMemo(() => (prop ? gainCallouts(prop.evaluation.buildings, hb, ha, saveEval.value?.relations, prop.evaluation.relations, vals) : []),
    [prop, hb, ha, saveEval.value]);


  if (!prop) {
    const live = <LiveSearch running={running} aim={runAim} />;
    const kept = running ? null : keptFound.value;
    return (
      <div class="workspace">
        <Stage label="Your town" tools={<OverlayToggles />} foot={<Legend />}>
          <SearchScene running={running} />
        </Stage>
        <aside class="side">
          {/* a running search's live stats come first, where the Search button was: below the form they were off screen */}
          {running ? live : null}
          {kept ? (
            <section class="panel kept-found" aria-labelledby="kept-h">
              <header class="panel-head"><h2 id="kept-h">A layout your last search found</h2></header>
              <p>The search of {when(kept.at / 1000)}{kept.ended ? '' : ' (cut short)'} found a layout for this save that is not in use.</p>
              <div class="row">
                <button type="button" class="btn btn-primary" disabled={showing} onClick={() => {
                  setShowing(true);
                  showKeptFound(kept).catch((e) => setError((e as Error).message)).finally(() => setShowing(false));
                }}>{showing ? 'Scoring it…' : 'Show it'}</button>
                <button type="button" class="btn" disabled={showing} onClick={forgetFound}>Forget it</button>
              </div>
            </section>
          ) : null}
          <section class="panel" aria-labelledby="opt-h">
            <header class="panel-head"><h2 id="opt-h">Search for a better layout</h2></header>
            <SearchForm running={running} run={run} />
            {error ? <p class="error" role="alert">{error}</p> : null}
          </section>
          {!running && hist.value.length ? live : null}
        </aside>
      </div>
    );
  }

  const pe = prop.evaluation;
  const before: Evaluation = { ...pe, score: pe.save };
  // better: the search's own score (value, layout-rule penalties and moves); gain: what the town makes
  const better = pe.score.total - pe.save.total;
  const gain = townOf(pe.score) - townOf(pe.save);
  const fixed = ruleCount(pe.save) - ruleCount(pe.score);
  const guide = repAfter.value ? aimGuide(repAfter.value) : null;
  const searched = pe.sim?.aimMode;
  const propLaunch = proposalLaunch(prop);
  const propLi = propLaunch ? launchInfoOf(propLaunch, pe) : null;
  const aimAfter = repAfter.value?.aim ?? null;
  const both = townByAim.value?.after ?? null;
  const helperGain = both ? both.scripted - both.human : 0;

  return (
    <div class="proposal-view">
      <header class="proposal-head">
        <div class="proposal-title">
          {prop.stopped ? <p class="muted">Stopped early: the best layout found until then.</p> : null}
          <h1 tabIndex={-1}>{better <= 0.05 ? 'Nothing better turned up this time'
            : gain > 0.05 ? <>A better town: <span class="up">{signedScore(gain)}</span> {pe.econ ? 'gold equivalents an hour' : 'points'}</>
            : fixed > 0 ? <>A better layout: {plural(fixed, 'layout rule problem')} fixed</> : 'A better layout'}</h1>
          {aimAfter && both ? (
            <>
              <p class="aim-sum">What the proposal makes by hand: <b>{score(both.human)}</b>. With the helper aiming: <b>{score(both.scripted)}</b>
                {' '}<span class={helperGain >= 0 ? 'up' : 'down'}>({signedScore(helperGain)})</span> {pe.econ ? 'gold equivalents an hour' : 'points'}.</p>
              <p class="muted">{helperChange(aimAfter)}</p>
            </>
          ) : townByAim.error || repAfter.error || repBefore.error
            ? <p class="error">{townByAim.error ?? repAfter.error ?? repBefore.error}</p>
            : <p class="muted">Working out both ways of aiming…</p>}
          <details class="search-details">
            <summary>Search details</summary>
            <ul>
              <li>Compared with your save{searched ? `, searched for ${searched === 'human' ? 'aiming by hand' : 'the helper aiming'}` : ''}. Both are scored at the proposal's launch, so the save's figure here can differ from the one on the Town sheet (its own launch).</li>
              <li>{num(prop.iters)} trial moves{prop.timing ? ` in ${(prop.timing.elapsedMs / 1000).toFixed(1)} s (asked for ${Math.round(prop.timing.budgetMs / 1000)} s)` : ''}.</li>
              {propLi ? <li>Launch it was scored at: tile x {propLi.x_tile.toFixed(2)}, aim {propLi.angle_deg.toFixed(1)}°{propLi.order.length ? `, ${propLi.order.length} workers in a set order` : ''}.</li> : null}
              {aimAfter?.helper ? <li>The helper's own launch: tile x {aimAfter.helper.launchInfo.x_tile.toFixed(2)}, aim {aimAfter.helper.launchExact.angle_deg.toFixed(2)}°.</li> : null}
              <li>Using it puts the layout in the town editor with this launch; Undo there brings your layout back.</li>
            </ul>
          </details>
        </div>
        <div class="row">
          <button type="button" class="btn btn-primary btn-l" onClick={accept}><UIIcon name="check" /> Use this layout</button>
          <button type="button" class="btn" onClick={() => { forgetFound(); proposal.value = null; }}>Discard</button>
        </div>
      </header>
      <StatStrip before={before} after={pe} moves={pe.relations.moved.length} steps={groups.length || pe.relations.moved.length} aim={aimMode.value}
        town={townByAim.value} />

      <div class="workspace">
        <Stage label="The proposal" tools={<Tabs label="How to show the proposal" value={tab.value} onChange={(v) => { tab.value = v; }}
          items={[['compare', 'Before / after', 'slider'], ['steps', 'Step by step', 'steps'], ['aim', 'How to aim', 'target'], ['harvest', 'Harvest replay', 'harvest']]} />}
          foot={tab.value === 'compare' ? <p class="hint">Drag the handle, or Tab to it and use the arrow keys. Pins mark the biggest gains.</p>
            : tab.value === 'aim' && guide ? <GuideLegend /> : null}>
          {tab.value === 'compare' ? (
            <BeforeAfter map={m} before={m.buildings} after={pe.buildings} beforeRel={saveEval.value?.relations} afterRel={pe.relations}
              overlays={{ ...overlays.value, reach: false, aura: false }} callouts={pins} labels={['Now', 'Proposal']} />
          ) : tab.value === 'steps' ? (
            !seq.value ? <p class="muted pad">Working out an order of moves the game can follow…</p> : (
              <>
                {!seq.value.ok ? <p class="warn-bar" role="status">{seq.value.error}</p> : null}
                <StepPlayer map={m} base={m.buildings} steps={steps} groups={groups} overlays={overlays.value} active={active} setActive={setActive} />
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
              <HarvestReplayView map={m} overlays={overlays.value} sides={[
                { key: 'before', label: 'Now', rep: repBefore.value.replay, buildings: m.buildings },
                { key: 'after', label: 'Proposal', rep: repAfter.value.replay, buildings: pe.buildings },
              ]} />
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
                <StepList groups={groups} steps={steps} active={tab.value === 'steps' ? active : -1} onPick={(i) => { tab.value = 'steps'; setActive(i); }} />
              </>
            ) : <p class="muted">Working out the order…</p>}
          </section>
          <section class="panel side-tall" aria-labelledby="aim-h">
            <header class="panel-head"><h2 id="aim-h">How to aim the proposal</h2></header>
            {guide ? <AimGuideSteps g={guide} map={m} onShow={tab.value === 'aim' ? undefined : () => { tab.value = 'aim'; }} /> : null}
            <AimPanel aim={repAfter.value?.aim} compare={repBefore.value?.aim} town={townByAim.value?.after} compareTown={townByAim.value?.before} />
          </section>
          <details class="panel fold">
            <summary class="panel-head"><h2>Every number, now and proposed</h2></summary>
            <MetricTable ev={ev} compare={pe} />
          </details>
        </aside>
      </div>
    </div>
  );
}
