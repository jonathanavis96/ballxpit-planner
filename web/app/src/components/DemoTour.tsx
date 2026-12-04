// The demo's walk-through: a strip under the masthead that takes the sample town through the whole flow, one step at
// a time, and switches between Manual and Fully automated (with the simulated helper). src/lib/demo.ts has the state.
import type { ComponentChildren } from 'preact';
import { useEffect, useMemo, useRef } from 'preact/hooks';
import { aimMode, demo, evaluation, playMode, proposal, route, ROUTES, town } from '../state';
import {
  DEMO_SECONDS, DEMO_STEPS, demoApplied, demoFolded, demoStep, goDemoStep, leaveDemo, setDemoMode, type DemoStep,
} from '../lib/demo';
import { signedScore, townOf } from '../lib/format';
import { UIIcon } from './Icon';

export { goDemoStep };

function copy(s: DemoStep, auto: boolean): { title: string; body: ComponentChildren } {
  const t = town.value;
  const p = proposal.value ?? demoApplied.value;
  // what the town makes, proposal against now: the save at its own launch, the Town sheet's figure (evaluation.save)
  const now = evaluation.value ? townOf(evaluation.value.save) : null;
  const gain = p && now != null ? townOf(p.evaluation.score) - now : null;
  const better = p ? p.evaluation.score.total - p.evaluation.save.total : null;
  switch (s.id) {
    case 'town': return {
      title: 'A sample town, opened with no file',
      body: <>A real save the game wrote, frozen for the demo with nothing personal in it: day {t?.cur_day}, {t?.buildings.length} buildings.
        Every building stands at its true size and turn, and the score is what the town makes, in gold equivalents an hour. Tap a building to see what it reaches.
        {auto ? <> In Fully automated the helper reads this save from the game; here a <b>simulated helper</b> handed it over.</> : null}</>,
    };
    case 'search': return {
      title: 'Optimise: search for a better layout',
      body: p
        ? <>The search is done: {gain != null && gain > 0.05 ? <><b class="up">{signedScore(gain)}</b> gold equivalents an hour</> : better != null && better > 0.05 ? 'a better layout' : 'nothing better this time'}, after {p.iters.toLocaleString('en-GB')} trial moves. Next, see what changed.</>
        : <>A {DEMO_SECONDS}-second search is running in this browser now. The live stats show trial moves, simulated harvests and the best score so far,
          for {auto ? 'the helper aiming exactly' : 'aiming by hand'}. Nothing is sent anywhere.</>,
    };
    case 'compare': return {
      title: 'Before and after',
      body: <>Drag the handle across the map to compare your save with the new layout. Pins mark the biggest gains.</>,
    };
    case 'steps': return {
      title: 'The moves, step by step',
      body: <>The shortest order the game can follow, one step at a time: press Next, or pick a step from the list.</>,
    };
    case 'harvest': return {
      title: 'The harvest, replayed on both towns',
      body: <>Your save and the new layout, side by side: watch the workers bounce through each and what they bring in.</>,
    };
    case 'apply': return auto ? {
      title: 'Apply: what the helper would do',
      body: <>Press <b>Send to game and harvest</b>. The <b>simulated helper</b> shows each step it would take on your gaming PC: close the game, wait for Steam Cloud,
        back up the save folder, write only the new positions, start the game, aim and launch. No helper is running and nothing is written.</>,
    } : {
      title: 'Apply: what goes into your game',
      body: <>The save writer checks the new layout against the save and lists every building that moves; nothing else in the file changes.
        Download new save gives you the file to swap in (here, the sample town's), and your original stays as a backup.</>,
    };
  }
}

/** The proposal was searched for the other aim: switching Manual / Fully automated after the search changes its score. */
function aimNote(s: DemoStep): ComponentChildren {
  const p = proposal.value ?? demoApplied.value;
  const searched = p?.evaluation.sim?.aimMode;
  if (!p || !searched || searched === aimMode.value || s.id === 'town' || s.id === 'search') return null;
  return <> <span class="demo-warn">This layout was searched for {searched === 'human' ? 'aiming by hand' : 'the helper aiming'}, so its
    score here is for the other aim: go back to step 2 and search again to fit {aimMode.value === 'human' ? 'aiming by hand' : 'the helper'}.</span></>;
}

/** The sheet each walk-through step stands on. */
const STEP_SHEET: Record<DemoStep['id'], string> = {
  town: 'town', search: 'optimise', compare: 'optimise', steps: 'optimise', harvest: 'optimise', apply: 'apply',
};

/** The strip's height as --demo-h on the page, which the sheets' maps take off their own so a sheet still fits the window. */
function useDemoHeight(): (el: HTMLElement | null) => void {
  const ref = useRef<ResizeObserver | null>(null);
  useEffect(() => () => { ref.current?.disconnect(); document.documentElement.style.removeProperty('--demo-h'); }, []);
  // one callback for the component's life: called with the strip when it appears and with null when it goes, not on every render
  return useMemo(() => (el: HTMLElement | null) => {
    ref.current?.disconnect();
    ref.current = null;
    // the strip gone (the demo ended while a town stays loaded, so this component stays mounted): the maps get it back
    if (!el) { document.documentElement.style.removeProperty('--demo-h'); return; }
    if (typeof ResizeObserver === 'undefined') return;
    ref.current = new ResizeObserver(() => document.documentElement.style.setProperty('--demo-h', `${Math.ceil(el.getBoundingClientRect().height)}px`));
    ref.current.observe(el);
  }, []);
}

export function DemoTour() {
  const measure = useDemoHeight();
  if (!demo.value) return null;
  const i = demoStep.value;
  const s = DEMO_STEPS[i];
  const auto = playMode.value === 'auto';
  const c = copy(s, auto);
  const last = i === DEMO_STEPS.length - 1;
  // the proposal's tabs need a proposal: until the search is done the walk-through waits on its search step
  const blocked = s.id === 'search' && !proposal.value;
  const next = DEMO_STEPS[i + 1];
  // the player opened another sheet from the masthead: the strip says so, and offers the way back, rather than
  // describing a step that is not on screen
  const away = route.value !== STEP_SHEET[s.id] ? ROUTES.find((x) => x.id === route.value) : undefined;

  return (
    <section ref={measure} class={`demo-tour${demoFolded.value ? ' is-folded' : ''}${i > 0 || away ? ' is-later' : ''}`} aria-label="Demo walk-through">
      <div class="demo-bar">
        <span class="demo-tag"><UIIcon name="play" size={14} /> Demo</span>
        {demoFolded.value ? null : (
          <div class="demo-body">
            {away ? (
              <>
                <div class="demo-copy" aria-live="polite">
                  <h2><span class="demo-of">Off the walk-through</span> {away.label}, on the sample town</h2>
                  <p>Look round freely: every sheet works on the sample town. The walk-through waits at step {i + 1}, {s.label}.</p>
                </div>
                <div class="demo-actions">
                  <button type="button" class="btn" onClick={() => goDemoStep(i)}>Back to step {i + 1}: {s.label} <UIIcon name="play" /></button>
                </div>
              </>
            ) : (
              <>
                <div class="demo-copy" aria-live="polite">
                  <h2><span class="demo-of">Step {i + 1} of {DEMO_STEPS.length}</span> {c.title}</h2>
                  <p>{c.body}{aimNote(s)}</p>
                </div>
                <div class="demo-actions">
                  {/* no Back on the first step: a greyed button there leads nowhere */}
                  {i > 0 ? <button type="button" class="btn" onClick={() => goDemoStep(i - 1)}>Back</button> : null}
                  {/* plain, not gold: the sheet under it has the page's one gold button */}
                  {last
                    ? <button type="button" class="btn" onClick={leaveDemo}>Done: open my own save</button>
                    : <button type="button" class="btn" disabled={blocked} onClick={() => goDemoStep(i + 1)}>
                        {blocked ? 'Searching…' : <>Next: {next.label} <UIIcon name="play" /></>}
                      </button>}
                </div>
              </>
            )}
          </div>
        )}
        <div class="seg seg-s demo-mode" role="group" aria-label="Way to use it">
          <button type="button" class={!auto ? 'is-on' : ''} aria-pressed={!auto} onClick={() => setDemoMode('manual')}>Manual</button>
          <button type="button" class={auto ? 'is-on' : ''} aria-pressed={auto} onClick={() => setDemoMode('auto')}>Fully automated</button>
        </div>
        <div class="demo-tools">
          <button type="button" class="btn btn-quiet btn-s" aria-expanded={!demoFolded.value} onClick={() => { demoFolded.value = !demoFolded.value; }}>
            {demoFolded.value ? 'Show the guide' : 'Hide the guide'}
          </button>
          <button type="button" class="btn btn-quiet btn-s" onClick={leaveDemo}>Leave the demo</button>
        </div>
      </div>
    </section>
  );
}
