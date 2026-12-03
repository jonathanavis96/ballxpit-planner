// The start page's opening animation: a real town seen from above, as the game shows it. It loops through three
// scenes on one clock: a harvest of the town as a learning player laid it out (workers bouncing, tiles emptying), the
// planner moving its buildings, and the same harvest on the new layout, each with a short caption and running counts.
// Drawn with the site's own map (MapView) and icons; the data is src/data/intro.json (scripts/build-intro.ts).
import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import type { BuildingView } from '../engine';
import { afterLine, beforeLine, gains, movePoses, MOVE, RATE, timeline, totals, type IntroData } from '../lib/intro';
import { replayFrame, toReplay, type Replay } from '../lib/replay';
import type { Layers } from '../lib/scene';
import { reducedMotion } from '../state';
import { ResIcon, UIIcon } from './Icon';
import { MapView } from './MapView';

const OFF = { reach: false, aura: false, launch: false, covered: false };
/** Build points in a player's words: bounces on a building under construction or being upgraded. */
const BUILD_TIP = 'Building hits: bounces on a building under construction or being upgraded. Each one moves the work along.';
const hits = (n: number) => (n === 1 ? 'building hit' : 'building hits');

function Counts({ bounces, bp, got }: { bounces: number; bp: number; got: Record<string, number> }) {
  const res = (['kWheat', 'kWood', 'kStone'] as const).filter((r) => got[r]);
  return (
    <span class="intro-counts">
      <span><b>{bounces}</b> bounces</span>
      <span title={BUILD_TIP}><ResIcon res="bp" size={14} /><b>{bp}</b> {hits(bp)}</span>
      {res.map((r) => <span key={r}><ResIcon res={r} size={14} /><b>{got[r]}</b></span>)}
    </span>
  );
}

function IntroPlayer({ d }: { d: IntroData }) {
  const reps = useMemo(() => ({ before: toReplay(d.before.harvest, null), after: toReplay(d.after.harvest, null) }), [d]);
  const T = useMemo(() => timeline(reps.before, reps.after), [reps]);
  const final = useMemo(() => {
    const f = (rep: Replay, bs: BuildingView[]) => replayFrame(rep, rep.duration, bs);
    return { before: f(reps.before, d.before.buildings), after: f(reps.after, d.after.buildings) };
  }, [reps, d]);
  const [t, setT] = useState(() => (reducedMotion.value ? T.d - 0.01 : 0));
  const [playing, setPlaying] = useState(!reducedMotion.value);
  const tRef = useRef(t);
  tRef.current = t;

  useEffect(() => {
    if (!playing) return;
    let raf = 0, last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      const nt = (tRef.current + dt) % T.total;
      tRef.current = nt;
      setT(nt);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing, T]);
  // stop when the reader turns motion off; never start on its own again
  useEffect(() => { if (reducedMotion.value) { setPlaying(false); setT(T.d - 0.01); } }, [reducedMotion.value]);

  let scene: 0 | 1 | 2 | 3, buildings: BuildingView[], layers: Layers, caption: string, sub: string;
  let counts: { bounces: number; bp: number; got: Record<string, number> } | null = null;
  const bpOf = (g: Record<string, number>) => g.bp ?? 0;
  if (t < T.a) {
    const f = replayFrame(reps.before, Math.min(reps.before.duration, t * RATE), d.before.buildings);
    scene = 0; buildings = d.before.buildings; layers = f.layers;
    if (d.plan?.novice) {
      caption = "A learning player's town, one harvest";
      sub = beforeLine(totals(final.before));
    } else {
      caption = 'A real town, one harvest';
      sub = `${reps.before.workers.length} workers launch from the lift and bounce through the buildings.`;
    }
    counts = { bounces: f.bounces, bp: bpOf(f.got), got: f.got };
  } else if (t < T.b) {
    const m = movePoses(d.before.buildings, d.after.buildings, (t - T.a) / MOVE);
    scene = 1; buildings = m.buildings; layers = { poses: m.poses, launchX: reps.before.launchX };
    caption = d.plan?.novice ? `The planner's search moves ${d.moved} buildings` : `The planner moves ${d.moved} buildings`;
    sub = 'Same buildings, same land: only where they stand changes.';
  } else {
    const ft = Math.min(reps.after.duration, (t - T.b) * RATE);
    const f = t < T.c ? replayFrame(reps.after, ft, d.after.buildings) : final.after;
    scene = t < T.c ? 2 : 3; buildings = d.after.buildings; layers = f.layers;
    caption = scene === 2 ? 'The same harvest, new layout' : 'Before and after, one harvest';
    sub = scene === 2 ? afterLine(totals(final.before), totals(final.after)) : '';
    counts = { bounces: f.bounces, bp: bpOf(f.got), got: f.got };
  }
  const B = totals(final.before), A = totals(final.after);
  const up = (a: number, b: number) => (a > b ? 'up' : undefined);

  const restart = () => { tRef.current = 0; setT(0); setPlaying(true); };
  return (
    <figure class={`intro scene-${scene}`} aria-label="Opening animation: a real town before and after the planner, from above">
      <div class="intro-stage">
        <MapView map={d.map} buildings={buildings} overlays={OFF} layers={layers} compact label="A real town seen from above" />
        <figcaption class="intro-cap" aria-live="off">
          <span class="intro-step">{scene === 0 ? 'Before' : scene === 1 ? 'Moving' : 'After'}</span>
          <b>{caption}</b>
          {sub ? <span class="intro-sub">{sub}</span> : null}
        </figcaption>
      </div>
      <div class="intro-foot">
        {scene === 3 ? (
          <span class="intro-compare">
            <span><b>{B.bounces}</b> → <b class={up(A.bounces, B.bounces)}>{A.bounces}</b> bounces</span>
            <span title={BUILD_TIP}><ResIcon res="bp" size={14} /><b>{B.bp}</b> → <b class={up(A.bp, B.bp)}>{A.bp}</b> {hits(A.bp)}</span>
            {gains(B, A).map((r) => <span key={r}><ResIcon res={r} size={14} /><b>{B[r]}</b> → <b class="up">{A[r]}</b></span>)}
          </span>
        ) : counts ? <Counts {...counts} /> : <span class="intro-counts"><span>Every move, one at a time</span></span>}
        <span class="intro-dots" aria-hidden="true">
          {[0, 1, 2].map((i) => <i key={i} class={Math.min(scene, 2) === i ? 'is-on' : ''} />)}
        </span>
        <button type="button" class="intro-btn" onClick={() => (playing ? setPlaying(false) : t >= T.d - 0.05 ? restart() : setPlaying(true))}
          aria-label={playing ? 'Pause the animation' : 'Play the animation'}>
          <UIIcon name={playing ? 'pause' : 'play'} />
        </button>
      </div>
    </figure>
  );
}

/** Loads the town (its own chunk) and plays it; a plain frame until it arrives. */
export function Intro() {
  const [d, setD] = useState<IntroData | null>(null);
  useEffect(() => {
    let live = true;
    import('../data/intro.json').then((m) => { if (live) setD(m.default as unknown as IntroData); }).catch(() => undefined);
    return () => { live = false; };
  }, []);
  if (!d) return <figure class="intro is-loading" aria-hidden="true"><div class="intro-stage" /></figure>;
  return <IntroPlayer d={d} />;
}
