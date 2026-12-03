// The start page's opening animation: a real town seen from above, as the game shows it. It loops through three
// scenes on one clock: a harvest of the town as a learning player laid it out (workers bouncing, tiles emptying), the
// planner moving its buildings, and the same harvest on the new layout, each with a short caption and running counts.
// Drawn with the site's own map (MapView) and icons; the data is src/data/intro.json (scripts/build-intro.ts).
//
// Cheap on a phone: the map's SVG is drawn once per scene (and a few times while the buildings move), never once per
// frame. Each frame only draws the workers, their trails and the +n pops on a canvas over it (lib/introDraw), and
// writes the few things on the map that change straight into it: a tile's stock (its fill fading), a site's build bar,
// a moving building's slide. The running counts are their own small component. The loop runs only while the animation
// is on screen and the tab is visible, at the display's frame rate, and not at all for a reader who asked for less
// motion (the still before/after frame).
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import type { BuildingView } from '../engine';
import { afterLine, beforeLine, cleared, clearedLine, gains, INTRO_AR, MOVE, moveShare, moveSteps, movePoses, poseOf, RATE, sceneAt, timeline, totals, type IntroData } from '../lib/intro';
import { drawMoving, fitOf, svgX, svgY, type MapFrame } from '../lib/introDraw';
import { replayFrame, toReplay, type Replay, type ReplayFrame } from '../lib/replay';
import { bbox, centre, viewBox, type Layers } from '../lib/scene';
import { RES_NAME } from '../lib/appdata';
import { reducedMotion } from '../state';
import { ResIcon, UIIcon } from './Icon';
import { MapView, poseTransform } from './MapView';

/** the map's width over its height, for the layout that reserves its box before the data arrives (intro.css) */
const AR = { '--map-ar': String(INTRO_AR) };
const OFF = { reach: false, aura: false, launch: false, covered: false };
/** Build points in a player's words: bounces on a building under construction or being upgraded. */
const BUILD_TIP = 'Building hits: bounces on a building under construction or being upgraded. Each one moves the work along.';
const hits = (n: number) => (n === 1 ? 'building hit' : 'building hits');
/** While the buildings move, the map is drawn again with the ones that landed at most this often (s). */
const LAND_EVERY = 0.25;

type CountsV = { bounces: number; bp: number; got: Record<string, number> };
function Counts({ bounces, bp, got }: CountsV) {
  const res = (['kWheat', 'kWood', 'kStone'] as const).filter((r) => got[r]);
  return (
    <span class="intro-counts">
      <span><b>{bounces}</b> bounces</span>
      <span title={BUILD_TIP}><ResIcon res="bp" size={14} /><b>{bp}</b> {hits(bp)}</span>
      {res.map((r) => <span key={r}><ResIcon res={r} size={14} /><b>{got[r]}</b> {RES_NAME[r]}</span>)}
    </span>
  );
}
const sameCounts = (a: CountsV | null, b: CountsV | null) => !!a && !!b && a.bounces === b.bounces && a.bp === b.bp
  && Object.keys(a.got).length === Object.keys(b.got).length && Object.keys(a.got).every((k) => a.got[k] === b.got[k]);
const countsOf = (f: ReplayFrame): CountsV => ({ bounces: f.bounces, bp: f.got.bp ?? 0, got: f.got });

/** The running counts: drawn again only when a number changes, without drawing the map again. */
function LiveCounts({ bind, init }: { bind: (set: (v: CountsV | null) => void) => void; init: CountsV | null }) {
  const [v, setV] = useState<CountsV | null>(init); // the first frame's, so the first paint has the numbers' line
  useEffect(() => { bind((n) => setV((o) => (n && sameCounts(o, n) ? o : n))); return () => bind(() => undefined); }, []);
  return v ? <Counts {...v} /> : <span class="intro-counts"><span>Every move, one at a time</span></span>;
}

/** The parts of the map a frame changes, found once per drawing of the map: building groups by id. */
function groupsOf(stage: HTMLElement | null): Map<number, SVGGElement> {
  const m = new Map<number, SVGGElement>();
  stage?.querySelectorAll<SVGGElement>('.map svg g.bld[data-id]').forEach((g) => m.set(Number(g.dataset.id), g));
  return m;
}

function IntroPlayer({ d }: { d: IntroData }) {
  const reps = useMemo(() => ({ before: toReplay(d.before.harvest, null), after: toReplay(d.after.harvest, null) }), [d]);
  const T = useMemo(() => timeline(reps.before, reps.after), [reps]);
  const final = useMemo(() => {
    const f = (rep: Replay, bs: BuildingView[]) => replayFrame(rep, rep.duration, bs);
    return { before: f(reps.before, d.before.buildings), after: f(reps.after, d.after.buildings) };
  }, [reps, d]);
  const first = useMemo(() => ({ before: replayFrame(reps.before, 0, d.before.buildings), after: replayFrame(reps.after, 0, d.after.buildings) }), [reps, d]);
  const steps = useMemo(() => moveSteps(d.before.buildings, d.after.buildings), [d]);
  const frame = useMemo<MapFrame>(() => {
    const v = viewBox(d.map);
    return { x0: v.x0, y1: v.y1, vw: v.x1 - v.x0 + 0.35 + 0.35, vh: v.y1 - v.y0 + 0.3 + 0.9 };
  }, [d]);

  const t0 = reducedMotion.value ? T.d - 0.01 : 0;
  const tRef = useRef(t0);
  const [scene, setScene] = useState(() => sceneAt(T, t0));
  /** the move scene's share at the last drawing of the map (the buildings landed by then stand on their new cells) */
  const [moveU, setMoveU] = useState(0);
  const [playing, setPlaying] = useState(!reducedMotion.value);
  const stageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const setCounts = useRef<(v: CountsV | null) => void>(() => undefined);
  /** the last drawn value of each thing the frames write into the map, so only changes are written */
  const written = useRef(new Map<string, string>());
  const groups = useRef(new Map<number, SVGGElement>());
  const fit = useRef({ scale: 1, ox: 0, oy: 0 });
  const family = useRef('system-ui, sans-serif');

  // the map as drawn for each scene: the first frame's stock and build bars (the frames change them in place), the
  // move scene's landed buildings, the still's last frame
  const view = useMemo((): { buildings: BuildingView[]; layers: Layers } => {
    if (scene === 0) return { buildings: d.before.buildings, layers: { stock: first.before.layers.stock, built: first.before.layers.built, launchX: reps.before.launchX } };
    if (scene === 1) {
      const m = movePoses(d.before.buildings, d.after.buildings, moveU);
      return { buildings: m.buildings, layers: { poses: m.poses, launchX: reps.before.launchX } };
    }
    if (scene === 2) return { buildings: d.after.buildings, layers: { stock: first.after.layers.stock, built: first.after.layers.built, launchX: reps.after.launchX } };
    const f = final.after.layers;
    return { buildings: d.after.buildings, layers: { stock: f.stock, built: f.built, launchX: f.launchX } };
  }, [scene, moveU, d, first, final, reps]);

  // one frame at time t: the scene (the map drawn again only when it changes), then what moves
  const draw = (t: number) => {
    const s = sceneAt(T, t);
    if (s !== scene) {
      setScene(s);
      if (s === 1) setMoveU(0);
      return; // the next frame, after the map is drawn for the new scene
    }
    const W = written.current;
    const put = (k: string, v: string, apply: () => void) => { if (W.get(k) !== v) { W.set(k, v); apply(); } };
    let L: Layers = {};
    let counts: CountsV | null = null;
    if (s === 0 || s === 2) {
      const rep = s === 0 ? reps.before : reps.after;
      const bs = s === 0 ? d.before.buildings : d.after.buildings;
      const f = replayFrame(rep, Math.min(rep.duration, (s === 0 ? t : t - T.b) * RATE), bs);
      L = f.layers;
      counts = countsOf(f);
      for (const [id, v0] of f.layers.stock ?? []) {
        const v = Math.max(0, Math.min(1, v0));
        const g = groups.current.get(id);
        if (!g) continue;
        put(`s${id}`, v.toFixed(3), () => {
          const cell = g.querySelector<SVGElement>('.cell'), tex = g.querySelector<SVGElement>('.tex');
          if (cell) cell.style.opacity = String(0.35 + 0.65 * v);
          if (tex) tex.style.opacity = String(0.3 + 0.7 * v);
          g.classList.toggle('is-empty', v <= 0);
        });
      }
      for (const [id, v] of f.layers.built ?? []) {
        const g = groups.current.get(id), b = bs.find((x) => x.id === id);
        if (!g || !b) continue;
        put(`b${id}`, Math.min(1, v).toFixed(3), () => {
          const [x0, , x1] = bbox(b.cells);
          g.querySelector('.bb-fill')?.setAttribute('width', String((x1 - x0 - 0.24) * Math.min(1, v)));
        });
      }
    } else if (s === 1) {
      const u = (t - T.a) / MOVE;
      let landed = 0;
      for (const st of steps) {
        const e = moveShare(st, steps.length, u);
        if (e >= 1) landed++;
        if (moveShare(st, steps.length, moveU) >= 1) continue; // drawn on its new cells already
        const g = groups.current.get(st.id);
        if (!g) continue;
        const pose = poseOf(st, e);
        const c = centre(st.from.cells);
        const tr = poseTransform(pose, [svgX(frame, c[0]), svgY(frame, c[1])]) ?? '';
        put(`m${st.id}`, tr, () => {
          if (tr) g.setAttribute('transform', tr); else g.removeAttribute('transform');
          const lifted = pose.lift > 0.01;
          // a lifted building passes over the others, as MapView draws it (lifted ones last)
          if (lifted && !g.classList.contains('is-lifted') && g.parentNode && g.parentNode.lastChild !== g) g.parentNode.appendChild(g);
          g.classList.toggle('is-lifted', lifted);
          const fl = g.getAttribute('filter');
          if (fl) g.setAttribute('filter', lifted ? fl.replace(/lift\)$/, 'lift-hi)') : fl.replace(/lift-hi\)$/, 'lift)'));
        });
      }
      const landedThen = steps.filter((st) => moveShare(st, steps.length, moveU) >= 1).length;
      if (landed > landedThen && (u - moveU) * MOVE >= LAND_EVERY) setMoveU(u);
    } else {
      if (W.has('still')) return; // the still is drawn once
      W.set('still', '1');
      L = final.after.layers;
    }
    const cv = canvasRef.current, g2 = cv?.getContext('2d');
    if (g2) {
      const { scale, ox, oy } = fit.current;
      drawMoving(g2, frame, L, scale, ox, oy, family.current);
    }
    setCounts.current(counts);
  };
  // the observers and the loop below outlive a render: they call the latest draw (its scene, moveU), never a stale one
  const drawRef = useRef(draw);
  drawRef.current = draw;

  // after each drawing of the map, before it is painted: find its building groups, forget what the frames wrote into
  // the old one
  useLayoutEffect(() => {
    groups.current = groupsOf(stageRef.current);
    written.current.clear();
    // a building that landed since the last drawing stands on its new cells now: take off the pose written into it
    // (the map's own last drawing had none for it, so it would not take it off itself)
    if (scene === 1) {
      for (const st of steps) {
        const g = groups.current.get(st.id);
        if (!g || moveShare(st, steps.length, moveU) < 1) continue;
        g.removeAttribute('transform');
        g.classList.remove('is-lifted');
        const fl = g.getAttribute('filter');
        if (fl) g.setAttribute('filter', fl.replace(/lift-hi\)$/, 'lift)'));
      }
    }
    draw(tRef.current);
  }, [view]);

  // the canvas follows the map's size and place (a phone turned, the window resized, a longer caption); placed before
  // the first paint, so it never shows at a default place and moves (a layout shift: Lighthouse counted 0.038)
  useLayoutEffect(() => {
    const stage = stageRef.current, cv = canvasRef.current;
    const svg = stage?.querySelector('.map svg');
    if (!stage || !cv || !svg) return;
    family.current = getComputedStyle(document.documentElement).getPropertyValue('--f-label').trim() || family.current;
    const size = () => {
      const r = svg.getBoundingClientRect(), sr = stage.getBoundingClientRect();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      cv.style.left = `${r.left - sr.left}px`;
      cv.style.top = `${r.top - sr.top}px`;
      cv.style.width = `${r.width}px`;
      cv.style.height = `${r.height}px`;
      cv.width = Math.max(1, Math.round(r.width * dpr));
      cv.height = Math.max(1, Math.round(r.height * dpr));
      const ft = fitOf(frame, r.width, r.height);
      fit.current = { scale: ft.s * dpr, ox: ft.ox * dpr, oy: ft.oy * dpr };
      written.current.delete('still'); // a new canvas size cleared the canvas: the still is drawn again
      drawRef.current(tRef.current);
    };
    size();
    const ro = new ResizeObserver(size);
    ro.observe(svg);
    ro.observe(stage);
    return () => ro.disconnect();
  }, [frame, scene]); // each scene draws a new map (MapView key): follow its SVG

  // the loop: only while playing, on screen and in a visible tab
  const [onScreen, setOnScreen] = useState(true);
  const [visible, setVisible] = useState(() => typeof document === 'undefined' || document.visibilityState !== 'hidden');
  useEffect(() => {
    const el = stageRef.current;
    // (one callback can bring several entries, oldest first: the last says where the stage is now)
    const io = typeof IntersectionObserver === 'function' && el
      ? new IntersectionObserver((es) => setOnScreen(es[es.length - 1].isIntersecting), { rootMargin: '40px' }) : null;
    if (io && el) io.observe(el);
    const vis = () => setVisible(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', vis);
    return () => { io?.disconnect(); document.removeEventListener('visibilitychange', vis); };
  }, []);
  const running = playing && onScreen && visible;
  useEffect(() => {
    if (!running) return;
    let raf = 0, last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      tRef.current = (tRef.current + dt) % T.total;
      drawRef.current(tRef.current);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [running, T]); // not restarted by the scene's own renders (each restart would drop the time since the last tick)
  // stop when the reader turns motion off; never start on its own again
  useEffect(() => { if (reducedMotion.value) { setPlaying(false); tRef.current = T.d - 0.01; drawRef.current(tRef.current); } }, [reducedMotion.value]);

  const B = totals(final.before), A = totals(final.after);
  const CB = cleared(first.before, final.before), CA = cleared(first.after, final.after);
  let caption: string, sub: string;
  if (scene === 0) {
    if (d.plan?.novice) { caption = "A learning player's town, one harvest"; sub = beforeLine(B); }
    else { caption = 'A real town, one harvest'; sub = `${reps.before.workers.length} workers launch from the lift and bounce through the buildings.`; }
  } else if (scene === 1) {
    caption = d.plan?.novice ? `The planner's search moves ${d.moved} buildings` : `The planner moves ${d.moved} buildings`;
    sub = 'Same buildings, same land: only where they stand changes.';
  } else if (scene === 2) {
    caption = 'The same harvest, new layout';
    sub = afterLine(B, A);
  } else {
    caption = 'Before and after, one harvest';
    sub = clearedLine(CB, CA);
  }
  const up = (a: number, b: number) => (a > b ? 'up' : undefined);

  const restart = () => { tRef.current = 0; setScene(0); setPlaying(true); };
  return (
    <figure class={`intro scene-${scene}`} style={AR} aria-label="Opening animation: a real town before and after the planner, from above">
      <figcaption class="intro-cap" aria-live="off">
        <span class="intro-step">{scene === 0 ? 'Before' : scene === 1 ? 'Moving' : 'After'}</span>
        <b>{caption}</b>
        {sub ? <span class="intro-sub">{sub}</span> : null}
      </figcaption>
      <div class="intro-stage" ref={stageRef}>
        <MapView key={scene} map={d.map} buildings={view.buildings} overlays={OFF} layers={view.layers} compact label="A real town seen from above" />
        <canvas ref={canvasRef} class="intro-canvas" aria-hidden="true" />
      </div>
      <div class="intro-foot">
        {scene === 3 ? (
          <span class="intro-compare">
            <span><b>{B.bounces}</b> → <b class={up(A.bounces, B.bounces)}>{A.bounces}</b> bounces</span>
            <span title={BUILD_TIP}><ResIcon res="bp" size={14} /><b>{B.bp}</b> → <b class={up(A.bp, B.bp)}>{A.bp}</b> {hits(A.bp)}</span>
            {gains(B, A).map((r) => <span key={r}><ResIcon res={r} size={14} /><b>{B[r]}</b> → <b class="up">{A[r]}</b> {RES_NAME[r]}</span>)}
          </span>
        ) : <LiveCounts init={scene === 0 ? countsOf(first.before) : scene === 2 ? countsOf(first.after) : null} bind={(set) => { setCounts.current = set; }} />}
        <span class="intro-dots" aria-hidden="true">
          {[0, 1, 2].map((i) => <i key={i} class={Math.min(scene, 2) === i ? 'is-on' : ''} />)}
        </span>
        <button type="button" class="intro-btn" onClick={() => (playing ? setPlaying(false) : tRef.current >= T.d - 0.05 ? restart() : setPlaying(true))}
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
  if (!d) return <figure class="intro is-loading" style={AR} aria-hidden="true"><div class="intro-stage" /></figure>;
  return <IntroPlayer d={d} />;
}
