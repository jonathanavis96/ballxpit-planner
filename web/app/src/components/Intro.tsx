// The start page's opening animation: a real town seen from above, as the game shows it. It loops through three
// scenes on one clock: a harvest of the town as an average player laid it out (workers bouncing, tiles emptying), the
// planner moving its buildings, and the same harvest on the new layout, each with a short caption and running counts.
// Both harvests are the Rust engine's own (src/data/intro.json, scripts/build-intro.ts), played back as they ran.
//
// Light on a phone: everything is drawn on two canvases (lib/introPaint). BASE holds the ground and the buildings, each
// from a bitmap made once at the screen's scale, and is drawn again only when something on it changes (a tile's stock
// or a site's bar crosses a 1/32 step, a building lifts or lands), and then only in that building's own box. TOP holds what moves (workers, trails, +n pops, the
// buildings in the air) and is the only thing drawn every frame. No SVG is painted while it plays. The loop runs only
// while the animation is on screen and the tab is visible, and not at all for a reader who asked for less motion (the
// still before/after frame).
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import type { BuildingView } from '../engine';
import { afterLine, beforeLine, cleared, clearedLine, gains, INTRO_AR, MOVE, moveShare, moveSteps, poseOf, RATE, sceneAt, timeline, totals, type IntroData } from '../lib/intro';
import { drawMoving, type MapFrame } from '../lib/introDraw';
import { IntroPainter, paletteOf, standKey, type Rect, type Stand } from '../lib/introPaint';
import { replayFrame, toReplay, type Replay, type ReplayFrame } from '../lib/replay';
import { viewBox } from '../lib/scene';
import { RES_NAME } from '../lib/appdata';
import { reducedMotion } from '../state';
import { ResIcon, UIIcon } from './Icon';

/** the map's width over its height, for the layout that reserves its box before the data arrives (intro.css) */
const AR = { '--map-ar': String(INTRO_AR) };
/** Build points in a player's words: bounces on a building under construction or being upgraded. */
const BUILD_TIP = 'Building hits: bounces on a building under construction or being upgraded. Each one moves the work along.';
const hits = (n: number) => (n === 1 ? 'building hit' : 'building hits');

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
  const sceneRef = useRef(scene);
  const [playing, setPlaying] = useState(!reducedMotion.value);
  const boardRef = useRef<HTMLDivElement>(null);
  const baseRef = useRef<HTMLCanvasElement>(null);
  const topRef = useRef<HTMLCanvasElement>(null);
  const painter = useRef<IntroPainter | null>(null);
  /** what BASE shows: the scene it was drawn for (-1: nothing yet), and each standing building's key and box */
  const drawnScene = useRef(-1);
  const drawnStands = useRef(new Map<number, { k: string; r: Rect }>());
  /** stops the sprites being made ahead (a new painter starts again) */
  const stopWarm = useRef<() => void>(() => undefined);
  const setCounts = useRef<(v: CountsV | null) => void>(() => undefined);
  const family = useRef('system-ui, sans-serif');

  /** BASE as these stands: whole for a new scene (or when most of it changed), else only the changed buildings' boxes
   *  (where each stood before and where it stands now) */
  const updateBase = (P: IntroPainter, g: CanvasRenderingContext2D, s: number, stands: Stand[], launchX: number | null | undefined) => {
    const now = new Map(stands.map((st) => [st.b.id, { k: standKey(st), b: st.b }]));
    const was = drawnStands.current;
    const keep = () => new Map([...now].map(([id, v]) => [id, { k: v.k, r: was.get(id)?.k === v.k ? was.get(id)!.r : P.rectOf(v.b) }]));
    if (drawnScene.current !== s) {
      P.drawBase(g, stands, launchX);
      drawnScene.current = s;
      drawnStands.current = new Map([...now].map(([id, v]) => [id, { k: v.k, r: P.rectOf(v.b) }]));
      return;
    }
    const dirty: Rect[] = [];
    for (const [id, v] of now) {
      const o = was.get(id);
      if (o?.k === v.k) continue;
      if (o) dirty.push(o.r);
      dirty.push(P.rectOf(v.b));
    }
    for (const [id, o] of was) if (!now.has(id)) dirty.push(o.r);
    if (!dirty.length) return;
    if (dirty.length > stands.length) P.drawBase(g, stands, launchX);
    else P.repaint(g, dirty, stands, launchX);
    drawnStands.current = keep();
  };

  // one frame at time t: BASE where it changed, then TOP
  const draw = (t: number) => {
    const s = sceneAt(T, t);
    if (s !== sceneRef.current) { sceneRef.current = s; setScene(s); } // the caption follows; the drawing does not wait
    const P = painter.current;
    const bg = baseRef.current?.getContext('2d'), tg = topRef.current?.getContext('2d');
    if (!P || !bg || !tg) return;
    let counts: CountsV | null = null;
    if (s === 0 || s === 2) {
      const rep = s === 0 ? reps.before : reps.after;
      const bs = s === 0 ? d.before.buildings : d.after.buildings;
      const f = replayFrame(rep, Math.min(rep.duration, (s === 0 ? t : t - T.b) * RATE), bs);
      const stock = f.layers.stock, built = f.layers.built;
      updateBase(P, bg, s, bs.map((b) => ({ b, stock: stock?.get(b.id), built: built?.get(b.id) })), rep.launchX);
      drawMoving(tg, frame, f.layers, P.s, P.ox, P.oy, family.current);
      counts = countsOf(f);
    } else if (s === 1) {
      // each moved building waits on its old cells (BASE), flies (TOP), then stands on its new cells (BASE)
      const u = (t - T.a) / MOVE;
      const at = new Map(steps.map((st, i) => [st.id, i]));
      const e = steps.map((st) => moveShare(st, steps.length, u));
      const stands: Stand[] = [];
      for (const b of d.before.buildings) {
        const i = at.get(b.id);
        if (i == null || e[i] <= 0) stands.push({ b });
        else if (e[i] >= 1) stands.push({ b: steps[i].to });
      }
      updateBase(P, bg, s, stands, reps.before.launchX);
      tg.setTransform(1, 0, 0, 1, 0, 0);
      tg.clearRect(0, 0, tg.canvas.width, tg.canvas.height);
      const air = steps.map((st, i) => ({ st, e: e[i] })).filter((q) => q.e > 0 && q.e < 1)
        .map((q) => ({ st: q.st, pose: poseOf(q.st, q.e) })).sort((a, b) => a.pose.lift - b.pose.lift); // the highest last
      for (const q of air) P.drawPosed(tg, q.st.from, q.pose);
    } else {
      if (drawnScene.current === 3) return; // the still is drawn once
      const f = final.after.layers;
      updateBase(P, bg, 3, d.after.buildings.map((b) => ({ b, stock: f.stock?.get(b.id), built: f.built?.get(b.id) })), f.launchX);
      drawMoving(tg, frame, f, P.s, P.ox, P.oy, family.current);
    }
    setCounts.current(counts);
  };
  // the observers and the loop below outlive a render: they call the latest draw, never a stale one
  const drawRef = useRef(draw);
  drawRef.current = draw;

  // the canvases follow the board's size (a phone turned, the window resized): a new painter at the new scale, placed
  // and drawn before the first paint, so nothing shows at a default size and moves
  useLayoutEffect(() => {
    const board = boardRef.current, bc = baseRef.current, tc = topRef.current;
    if (!board || !bc || !tc) return;
    family.current = getComputedStyle(document.documentElement).getPropertyValue('--f-label').trim() || family.current;
    let last = '';
    const size = () => {
      const r = board.getBoundingClientRect();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
      if (`${w}x${h}` === last) return;
      last = `${w}x${h}`;
      for (const c of [bc, tc]) { c.width = w; c.height = h; }
      const P = new IntroPainter(d.map, frame, paletteOf(document.documentElement), w, h);
      painter.current = P;
      drawnScene.current = -1; // a new size cleared both canvases
      drawRef.current(tRef.current);
      // the rest of the sprites (the other scene's buildings, the tiles' empty looks) while the page is idle
      stopWarm.current();
      stopWarm.current = P.prewarm([...d.before.buildings, ...d.after.buildings]);
    };
    size();
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(size) : null;
    ro?.observe(board);
    return () => { ro?.disconnect(); stopWarm.current(); };
  }, [d, frame]);

  // the loop: only while playing, on screen and in a visible tab
  const [onScreen, setOnScreen] = useState(true);
  const [visible, setVisible] = useState(() => typeof document === 'undefined' || document.visibilityState !== 'hidden');
  useEffect(() => {
    const el = boardRef.current;
    // (one callback can bring several entries, oldest first: the last says where the board is now)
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
  }, [running, T]);
  // stop when the reader turns motion off; never start on its own again
  useEffect(() => { if (reducedMotion.value) { setPlaying(false); tRef.current = T.d - 0.01; drawRef.current(tRef.current); } }, [reducedMotion.value]);

  const B = totals(final.before), A = totals(final.after);
  const CB = cleared(first.before, final.before), CA = cleared(first.after, final.after);
  let caption: string, sub: string;
  if (scene === 0) {
    if (d.plan?.novice) { caption = "An average player's town, one harvest"; sub = beforeLine(B); }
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

  const restart = () => { tRef.current = 0; sceneRef.current = 0; setScene(0); drawnScene.current = -1; setPlaying(true); };
  return (
    <figure class={`intro scene-${scene}`} style={AR} aria-label="Opening animation: a real town before and after the planner, from above">
      <figcaption class="intro-cap" aria-live="off">
        <span class="intro-step">{scene === 0 ? 'Before' : scene === 1 ? 'Moving' : 'After'}</span>
        <b>{caption}</b>
        {sub ? <span class="intro-sub">{sub}</span> : null}
      </figcaption>
      <div class="intro-stage">
        <div class="intro-board" ref={boardRef} role="img" aria-label="A real town seen from above: workers bounce through its buildings">
          <canvas ref={baseRef} class="intro-base" />
          <canvas ref={topRef} class="intro-top" />
        </div>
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
