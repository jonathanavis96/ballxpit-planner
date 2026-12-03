import { signal } from '@preact/signals';
import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { Evaluation, PlayerGoal, SearchProgress } from '../engine';
import { MetricTable } from '../components/Score';
import { SearchLive, type Sample } from '../components/SearchLive';
import { Legend } from '../components/Legend';
import { BeforeAfter, gainCallouts, StatStrip, StepList, StepPlayer, Tabs } from '../components/Plan';
import { AimGuideSteps, AimPanel, AimSwitch, GuideLegend, HarvestReplayView } from '../components/Replay';
import { Scene, SimWait, Stage } from '../components/Stage';
import { BuildingIcon, UIIcon } from '../components/Icon';
import { bdef } from '../lib/appdata';
import { num, plural, ruleCount, score, signedScore, townOf } from '../lib/format';
import { aimGuide, harvestFor, type HarvestBundle } from '../lib/replay';
import { useAsync } from '../lib/useAsync';
import { overlapOrder, sequence, type MoveStep } from '../lib/sequence';
import { groupSteps } from '../lib/steps';
import {
  acceptProposal, aimMode, econ, evaluation, go, goal, map, noReserve, proposal, proposalLaunch, reducedMotion, runSearch, saveLayout, scaffold, scoreOpts,
  optimiseTab, scoring, searchScoreOpts, selected, simFps, stopSearch, town,
} from '../state';
import { launchInfoOf } from '../components/Launch';
import { BuildingPicker } from '../components/BuildingPicker';
import { pickOrder } from '../lib/buildPick';
import { helperChange, helperScore } from '../components/Replay';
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

function SearchForm({ running, run, stop }: { running: boolean; run: () => void; stop: () => void }) {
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
        {running
          ? <button type="button" class="btn" onClick={stop}>Stop</button>
          : <button type="submit" class="btn btn-primary btn-l"><UIIcon name="bolt" /> Search for {seconds.value} seconds</button>}
      </div>
    </form>
  );
}


export function Optimise() {
  const m = map.value!;
  const ev = evaluation.value;
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState<SearchProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  const hist = useRef<Sample[]>([]);
  const [runAim, setRunAim] = useState(aimMode.value);
  const prop = proposal.value;
  // leaving the sheet stops its search: nothing else could stop it, and its result would land on whatever is loaded next
  // the search workers start now, so a search's whole budget is spent searching
  useEffect(() => { engine.warm?.(); return stopSearch; }, []);

  const run = async () => {
    setError(null); setProgress(null);
    hist.current = [];
    setRunAim(aimMode.value);
    proposal.value = null;
    setRunning(true);
    try {
      // a search starts from the save's launch (searchScoreOpts: no tuned launch), in the chosen aim mode and goal
      const res = await runSearch({
        ...searchScoreOpts(), seed: seed.value, seconds: seconds.value, startFromEdits: fromEdits.value,
        planned: plannedTypes.value, noReserve: noReserve.value,
      }, (q) => { hist.current = [...hist.current, { t: q.elapsedMs, iters: q.iters, harvests: q.harvests ?? 0, best: q.best }]; setProgress(q); });
      if (res) {
        tab.value = 'compare';
        setActive(0);
      }
    } catch (e) {
      if ((e as Error).name !== 'AbortError') setError((e as Error).message);
    } finally {
      setRunning(false);
    }
  };
  // the layout goes to the editor with the launch, worker order and Gold Mine staff it was scored at (undoable)
  const accept = () => {
    if (!prop) return;
    acceptProposal(prop);
    go('town');
  };

  // the move order the game can follow, from the save to the proposal
  const seq = useMemo<{ value: { ok: boolean; steps: MoveStep[]; error?: string } | null; error: string | null }>(() => {
    if (!prop) return { value: null, error: null };
    try { return { value: { ok: true, steps: sequence(m, m.buildings, prop.layout) }, error: null }; } catch (e) {
      console.warn('No move order found for this proposal (shown on screen):', (e as Error).message);
      return { value: { ok: false, steps: overlapOrder(m, m.buildings, prop.layout),
        error: 'No order the game can follow was found: the town has no free spot to park a building that is in the way. These moves are shown in the order that overlaps least; some land on a building that has not moved yet.' }, error: null };
    }
  }, [prop, m]);
  const steps = seq.value?.steps ?? [];
  const groups = useMemo(() => groupSteps(m, steps), [m, steps]);

  // one traced harvest each, both aim scores and the aim report
  const opts = { ...scoreOpts(), aim: aimMode.value, launch: undefined, staff: undefined };
  const repBefore = useAsync<HarvestBundle>(() => (prop ? harvestFor(saveLayout(), [], opts, town.value) : null), [prop, aimMode.value, simFps.value]);
  const repAfter = useAsync<HarvestBundle>(() => (prop ? harvestFor(prop.layout, prop.planned, { ...opts, launch: prop.launch, staff: prop.evaluation.sim?.staff }, town.value) : null), [prop, aimMode.value, simFps.value]);

  const saveEval = useAsync<Evaluation>(() => (prop ? engine.evaluate(saveLayout(), [], { ...scoreOpts(), launch: undefined, staff: undefined }) : null), [prop, simFps.value]);
  const hb = repBefore.value?.view.check[aimMode.value], ha = repAfter.value?.view.check[aimMode.value];
  const vals = econ.value ? { ...econ.value.values, ...scoring.value.values } : null;
  // the demo's walk-through asks for a search of DEMO_SECONDS from the save (lib/demo.ts)
  useEffect(() => {
    if (!demoSearchRequest.value || running || prop) return;
    demoSearchRequest.value = 0;
    seconds.value = DEMO_SECONDS;
    fromEdits.value = false;
    void run();
    // the live stats sit under the form. The page stays where the player has it; only on a phone, when the stats are
    // wholly off screen, are they brought into view while the demo searches
    setTimeout(() => {
      const h = document.getElementById('prog-h');
      const r = h?.getBoundingClientRect();
      if (h && r && matchMedia('(max-width: 560px)').matches && (r.top >= innerHeight || r.bottom <= 0)) {
        h.scrollIntoView({ block: 'nearest', behavior: reducedMotion.value ? 'auto' : 'smooth' });
      }
    }, 150);
  }, [demoSearchRequest.value]);
  const pins = useMemo(() => (prop ? gainCallouts(prop.evaluation.buildings, hb, ha, saveEval.value?.relations, prop.evaluation.relations, vals) : []),
    [prop, hb, ha, saveEval.value]);


  if (!prop) {
    return (
      <div class="workspace">
        <Stage label="Your town" tools={<OverlayToggles />} foot={<Legend />}>
          <Scene map={m} buildings={ev?.buildings ?? m.buildings} relations={ev?.relations} overlays={overlays.value} whole={wholeMap.value}
            layers={running && progress?.changed ? { focus: progress.changed } : undefined}
            selected={selected.value} onSelect={(id) => { selected.value = id; }} label="Your layout as it stands" />
        </Stage>
        <aside class="side">
          <section class="panel" aria-labelledby="opt-h">
            <header class="panel-head"><h2 id="opt-h">Search for a better layout</h2></header>
            <SearchForm running={running} run={run} stop={stopSearch} />
            {error ? <p class="error" role="alert">{error}</p> : null}
          </section>
          {running || progress ? (
            <section class="panel" aria-labelledby="prog-h">
              <header class="panel-head"><h2 id="prog-h">{running ? <><span class="live-dot" aria-hidden="true" />Searching</> : 'Last search'}</h2></header>
              <SearchLive p={progress} h={hist.current} running={running} aim={runAim} map={m} />
              <p class="hint">Every search runs its whole time: there is no early stop. More time usually finds a slightly better layout.</p>
            </section>
          ) : null}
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
  const helperGain = aimAfter ? helperScore(aimAfter) - aimAfter.scores.human : 0;

  return (
    <div class="proposal-view">
      <header class="proposal-head">
        <div class="proposal-title">
          <h1>{better <= 0.05 ? 'Nothing better turned up this time'
            : gain > 0.05 ? <>A better town: <span class="up">{signedScore(gain)}</span> {pe.econ ? 'gold equivalents an hour' : 'points'}</>
            : fixed > 0 ? <>A better layout: {plural(fixed, 'layout rule problem')} fixed</> : 'A better layout'}</h1>
          {aimAfter ? (
            <>
              <p class="aim-sum">By hand: <b>{score(aimAfter.scores.human)}</b>. With the helper aiming: <b>{score(helperScore(aimAfter))}</b>
                {' '}<span class={helperGain >= 0 ? 'up' : 'down'}>({signedScore(helperGain)})</span> gold equivalents an hour.</p>
              <p class="muted">{helperChange(aimAfter)}</p>
            </>
          ) : <p class="muted">Working out both ways of aiming…</p>}
          <details class="search-details">
            <summary>Search details</summary>
            <ul>
              <li>Compared with your save{searched ? `, searched for ${searched === 'human' ? 'aiming by hand' : 'the helper aiming'}` : ''}.</li>
              <li>{num(prop.iters)} trial moves{prop.timing ? ` in ${(prop.timing.elapsedMs / 1000).toFixed(1)} s (asked for ${Math.round(prop.timing.budgetMs / 1000)} s)` : ''}.</li>
              {propLi ? <li>Launch it was scored at: tile x {propLi.x_tile.toFixed(2)}, aim {propLi.angle_deg.toFixed(1)}°{propLi.order.length ? `, ${propLi.order.length} workers in a set order` : ''}.</li> : null}
              {aimAfter?.helper ? <li>The helper's own launch: tile x {aimAfter.helper.launchInfo.x_tile.toFixed(2)}, aim {aimAfter.helper.launchExact.angle_deg.toFixed(2)}°.</li> : null}
              <li>Using it puts the layout in the town editor with this launch; Undo there brings your layout back.</li>
            </ul>
          </details>
        </div>
        <div class="row">
          <button type="button" class="btn btn-primary btn-l" onClick={accept}><UIIcon name="check" /> Use this layout</button>
          <button type="button" class="btn" onClick={() => { proposal.value = null; }}>Discard</button>
        </div>
      </header>
      <StatStrip before={before} after={pe} moves={pe.relations.moved.length} steps={groups.length || pe.relations.moved.length} aim={aimMode.value}
        helper={{ before: repBefore.value ? helperScore(repBefore.value.aim) : undefined, after: aimAfter ? helperScore(aimAfter) : undefined }} />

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
            <AimPanel aim={repAfter.value?.aim} compare={repBefore.value?.aim} />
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
