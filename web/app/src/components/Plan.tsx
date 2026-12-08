import type { ComponentChildren } from 'preact';
import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import type { AimMode, BuildingView, Evaluation, HarvestCheck, MapInfo, Relations, WorldLaunch } from '../engine';
import type { MoveStep } from '../engine';
import { bdef } from '../lib/appdata';
import { score, signedScore, townOf } from '../lib/format';
import { centre, type AimGuide, type Callout, type Layers } from '../lib/scene';
import { frameAt, groupOf, groupsDone, saveStep, type StepGroup } from '../lib/steps';
import { reducedMotion, selected, view } from '../state';
import { ResIcon, UIIcon } from './Icon';
import { MapView, PinKey, type Overlays } from './MapView';
import { Scene, Town3D } from './Stage';

// ---------------------------------------------------------------- a play/pause clock

export interface Clock {
  t: number; playing: boolean; max: number;
  set(t: number): void; play(to?: number): void; pause(): void; toggle(): void;
}

/** A timeline from 0 to max, advancing `rate` units per second while playing; play(to) stops at `to`. */
export function useClock(max: number, rate: number): Clock {
  const [t, setT] = useState(0);
  const [playing, setPlaying] = useState(false);
  const tRef = useRef(0);
  const stop = useRef(max);
  tRef.current = t;
  useEffect(() => {
    if (!playing) return;
    let raf = 0, last = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;
      let nt = tRef.current + dt * rate;
      if (nt >= stop.current) { nt = stop.current; setPlaying(false); }
      tRef.current = nt;
      setT(nt);
      if (nt < stop.current) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing, rate]);
  useEffect(() => { if (t > max) setT(max); }, [max]);
  return {
    t, playing, max,
    set: (v) => { setPlaying(false); tRef.current = Math.max(0, Math.min(max, v)); setT(tRef.current); },
    play: (to) => {
      const from = tRef.current >= max - 1e-6 && to == null ? 0 : tRef.current;
      tRef.current = from; setT(from);
      stop.current = Math.min(max, to ?? max);
      setPlaying(true);
    },
    pause: () => setPlaying(false),
    toggle() { if (playing) this.pause(); else this.play(); },
  };
}

// ---------------------------------------------------------------- the step guide

/** The save's spot of each building that is not where the layout puts it (the helper's check of the save on the game
 *  PC); the guide works out which step that is. */
export type SaveCheck = () => Promise<Map<number, [number, number, number]>>;

/** One step at a time: the map lights the building and where it goes and plays the step's moves, a big Next goes on,
 *  "Step 7 of 31" and a bar show the way, and a few words say why. With the helper: "Check my game" reads the save and
 *  says which step it is at. */
export function StepGuide({ map, base, steps, groups, reasons, overlays, active, setActive, check, shortest, autoplay = true }: {
  map: MapInfo; base: BuildingView[]; steps: MoveStep[]; groups: StepGroup[]; reasons: string[]; overlays: Overlays;
  active: number; setActive: (g: number) => void; check?: SaveCheck | null;
  /** no order has fewer moves (the engine proved it) */
  shortest?: boolean;
  /** opened at step 1, play every step in turn (off: only the first plays) */
  autoplay?: boolean;
}) {
  const clock = useClock(steps.length, reducedMotion.value ? 1000 : 0.85);
  const n = groups.length;
  const cur = Math.max(0, Math.min(n, active));
  const done = cur >= n;
  // the frame: a step's moves played to just before their end, so the building stays lit where it lands
  const fr = useMemo(() => frameAt(map, base, steps, clock.t), [map, base, steps, clock.t]);
  const endOf = (i: number) => (groups[i] ? groups[i].units[groups[i].units.length - 1] + 0.999 : steps.length);
  const show = (i: number) => {
    const g = groups[i];
    if (!g) { clock.set(steps.length); return; }
    if (reducedMotion.value) { clock.set(endOf(i)); return; }
    clock.set(g.units[0]);
    clock.play(endOf(i));
  };
  const [all, setAll] = useState(false);
  /** the step the playing clock last put up (any other is the player's pick: it stops Play all) */
  const fromClock = useRef(-1);
  // a step chosen (Next, Back, the list): its moves play; opened, the first plays by itself
  useEffect(() => {
    if (all) {
      if (cur === fromClock.current) return;
      taken.current = true;
      setAll(false);
    }
    show(cur);
  }, [cur]);
  // opened at the start, every step plays in turn once the guide is in view (asked 4 Dec 2026); Next, Back or the list
  // take over at once
  const root = useRef<HTMLDivElement>(null);
  const taken = useRef(false);
  const curNow = useRef(cur);
  curNow.current = cur;
  useEffect(() => {
    if (!autoplay || reducedMotion.value || cur !== 0 || n < 2) return;
    const start = () => { if (!taken.current && curNow.current === 0) playAll(); };
    const el = root.current;
    if (!el || typeof IntersectionObserver === 'undefined') { start(); return; }
    // its bar (the step, Next) in view: the whole guide may be taller than the screen
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { io.disconnect(); start(); } }, { threshold: 0.6 });
    io.observe(el.querySelector('.guide-bar') ?? el);
    return () => io.disconnect();
  }, []);
  // "Play all": the steps follow the clock
  useEffect(() => {
    if (!all) return;
    if (!clock.playing) { setAll(false); setActive(n); return; }
    const g = groupOf(groups, Math.min(Math.floor(clock.t), steps.length - 1));
    if (g >= 0 && g !== cur) { fromClock.current = g; setActive(g); }
  }, [clock.t, clock.playing, all]);
  const go = (i: number) => { taken.current = true; setAll(false); setActive(Math.max(0, Math.min(n, i))); if (i === cur) show(cur); };
  const playAll = () => { fromClock.current = 0; setAll(true); clock.set(groups[0]?.units[0] ?? 0); clock.play(steps.length); setActive(0); };

  const [saved, setSaved] = useState<{ busy?: boolean; text?: string; error?: string; to?: number } | null>(null);
  const runCheck = async () => {
    if (!check) return;
    setSaved({ busy: true });
    try {
      const r = saveStep(map, base, steps, await check());
      if (r.done === steps.length) setSaved({ text: 'Your save matches the new layout. All done.', to: n });
      else if (r.done != null) {
        const g = groupsDone(groups, r.done);
        setSaved({ text: g ? `Your save has steps 1 to ${g} done.` : 'Your save is as it was: start at step 1.', to: g });
      } else {
        const names = r.off.map((id) => base.find((b) => b.id === id)?.name ?? `building ${id}`);
        setSaved({ text: `Your save matches no step: ${names[0]}${names.length > 1 ? ` and ${names.length - 1} more` : ''} ${names.length > 1 ? 'are' : 'is'} somewhere else.` });
      }
    } catch (e) { setSaved({ error: (e as Error).message }); }
  };

  const onKey = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).closest('input, select, textarea')) return;
    if (e.key === 'ArrowRight') { go(cur + 1); e.preventDefault(); }
    if (e.key === 'ArrowLeft') { go(cur - 1); e.preventDefault(); }
    if (e.key === 'Home') { go(0); e.preventDefault(); }
    if (e.key === 'End') { go(n); e.preventDefault(); }
  };
  const g = groups[cur];
  const pct = n ? Math.round((Math.min(cur + (done ? 0 : 1), n) / n) * 100) : 100;
  return (
    <div class="guide" ref={root} role="group" tabIndex={0} onKeyDown={onKey as never} aria-label="Step by step. The arrow keys go a step back or forward.">
      <div class="guide-bar">
        <div class="guide-head">
          <span class="guide-count" aria-live="polite">{done ? <b>All {n} steps done</b> : <>Step <b>{cur + 1}</b> of {n}</>}</span>
          <span class="guide-meter" role="progressbar" aria-label="Steps" aria-valuemin={0} aria-valuemax={n} aria-valuenow={done ? n : cur + 1}>
            <span style={{ width: `${pct}%` }} />
          </span>
          {shortest ? <span class="guide-tag" title="No order the game can follow has fewer moves">Fewest moves possible</span> : null}
        </div>
        {done ? (
          <p class="guide-what">Your town now matches the new layout.</p>
        ) : g ? (
          <>
            <p class="guide-what">{g.kind === 'swap' ? <UIIcon name="swap" /> : g.kind === 'turn' ? <UIIcon name="turn" /> : null}{g.text}</p>
            <p class="guide-why">{reasons[cur]}</p>
          </>
        ) : null}
        <div class="guide-act">
          <button type="button" class="btn guide-back" disabled={cur === 0} onClick={() => go(cur - 1)}><UIIcon name="prev" /> Back</button>
          {done
            ? <button type="button" class="btn btn-primary btn-l guide-next" onClick={() => go(0)}><UIIcon name="first" /> From the start</button>
            : <button type="button" class="btn btn-primary btn-l guide-next" onClick={() => go(cur + 1)}>{cur + 1 === n ? 'Done' : 'Next'} <UIIcon name="next" /></button>}
          <button type="button" class="btn btn-quiet" onClick={() => go(done ? n - 1 : cur)}><UIIcon name="reset" /> Show again</button>
          <button type="button" class="btn btn-quiet guide-play" onClick={() => (all && clock.playing ? (clock.pause(), setAll(false)) : playAll())}>
            <UIIcon name={all && clock.playing ? 'pause' : 'play'} /> {all && clock.playing ? 'Pause' : 'Play all'}
          </button>
          {check ? <button type="button" class="btn guide-check" disabled={saved?.busy} onClick={runCheck}><UIIcon name="check" /> {saved?.busy ? 'Reading your save…' : 'Check my game'}</button> : null}
        </div>
        {saved?.text || saved?.error ? (
          <p class={`guide-saved${saved.error ? ' error' : ''}`} role="status">
            {saved.error ?? saved.text}
            {saved.to != null && saved.to !== cur && saved.to < n ? <> <button type="button" class="btn btn-s" onClick={() => go(saved.to!)}>Go to step {saved.to + 1}</button></> : null}
            {saved.error ? null : <span class="muted"> The game writes its save now and then: save from the pause menu first.</span>}
          </p>
        ) : null}
      </div>
      <Scene map={map} buildings={fr.buildings} overlays={{ ...overlays, reach: false, aura: false, covered: false, launch: false }}
        layers={done ? {} : fr.layers} selected={selected.value} onSelect={(id) => { selected.value = id; }} label="The proposal, step by step" />
    </div>
  );
}

export function StepList({ groups, active, onPick, steps, top }: { groups: StepGroup[]; active: number; onPick: (i: number) => void; steps: MoveStep[];
  /** show this many, the rest on a click (all while one past them is active) */
  top?: number }) {
  const [all, setAll] = useState(false);
  // the first `top`, and the current step under them when it is further on (playing, or picked on the map)
  const n = top == null || all ? groups.length : Math.min(top, groups.length);
  const extra = n < groups.length && active >= n && active < groups.length ? active : -1;
  const ref = useRef<HTMLOListElement>(null);
  useEffect(() => {
    // the current move into view inside the list, which scrolls by itself: never the page (scrollIntoView would
    // move the page too, so opening the steps, or the demo's Next, shifted it)
    const list = ref.current;
    const li = list?.querySelector<HTMLElement>(`[data-i="${active}"]`);
    if (!list || !li) return;
    const top = li.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop, bottom = top + li.offsetHeight;
    const to = top < list.scrollTop ? top : bottom > list.scrollTop + list.clientHeight ? bottom - list.clientHeight : null;
    if (to != null) list.scrollTo({ top: to, behavior: reducedMotion.value ? 'auto' : 'smooth' });
  }, [active]);
  return (
    <ol class="step-list" ref={ref}>
      {groups.slice(0, n).map((g, i) => [g, i] as const).concat(extra >= 0 ? [[groups[extra], extra] as const] : []).map(([g, i]) => (
        <li key={i} data-i={i} class={`${i === active ? 'is-active' : ''} ${i < active ? 'is-done' : ''} ${i === extra && extra > n ? 'is-jump' : ''} kind-${g.kind}`}>
          <button type="button" onClick={() => onPick(i)} aria-current={i === active ? 'step' : undefined}>
            <span class="step-badge">{i + 1}</span>
            <span class="step-text">{g.text}</span>
            <span class="step-kind">{g.kind === 'swap' ? <UIIcon name="swap" /> : g.kind === 'turn' ? <UIIcon name="turn" /> : null}</span>
          </button>
        </li>
      ))}
      {n < groups.length ? <li class="step-more"><button type="button" onClick={() => setAll(true)} aria-expanded={false}>Show all {groups.length} steps</button></li> : null}
      {!groups.length ? <li class="muted">Nothing moves.</li> : null}
      {n === groups.length && steps.length > groups.length ? <li class="hint step-note">{steps.length} moves in all: a swap is three (one building waits on a parking spot).</li> : null}
    </ol>
  );
}

// ---------------------------------------------------------------- before / after

export function BeforeAfter({ map, before, after, beforeRel, afterRel, overlays, callouts, guide, labels, afterLaunch }: {
  map: MapInfo; before: BuildingView[]; after: BuildingView[]; beforeRel?: Relations | null; afterRel?: Relations | null;
  overlays: Overlays; callouts?: Callout[]; labels: [string, string];
  /** the new layout's own launch (world units): its launcher and "launch, aim" label, as the launch card shows them */
  afterLaunch?: WorldLaunch | null;
  /** the aim cone on the new layout, for a player aiming by hand */
  guide?: AimGuide | null;
}) {
  const [split, setSplit] = useState(0.5);
  const box = useRef<HTMLDivElement>(null);
  const drag = useRef(false);
  const fromPointer = (e: PointerEvent) => {
    const r = box.current!.getBoundingClientRect();
    setSplit(Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)));
  };
  // each side's launcher at its own launch, its label at that launch's own aim (the save's on the left; 1.125 world
  // units a tile, the launcher in tile units as MapInfo.launch)
  const beforeLayers: Layers = { launchX: map.launch.x, launchAim: map.launch.aim };
  const afterLayers: Layers = { callouts, guide, ...(afterLaunch ? { launchX: afterLaunch.x / 1.125 + 0.5, launchAim: afterLaunch.aim } : {}) };
  const [touched, setTouched] = useState(false);
  const three = view.value === '3d';
  return (
    <>
    <div class={`compare${three ? ' is-3d' : ''}`} ref={box}
      onPointerDown={(e) => { if ((e.target as HTMLElement).closest('.compare-handle, .compare-zone')) { drag.current = true; setTouched(true); (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId); fromPointer(e as unknown as PointerEvent); } }}
      onPointerMove={(e) => { if (drag.current) fromPointer(e as unknown as PointerEvent); }}
      onPointerUp={() => { drag.current = false; }}>
      {three ? (
        <Town3D map={map} buildings={before} overlays={overlays} label="Now and the proposal" layers={{}}
          compare={{ buildings: after, layers: afterLayers, split }} selected={selected.value} onSelect={(id) => { selected.value = id; }} />
      ) : (
        <>
          <div class="compare-layer">
            <MapView map={map} buildings={before} relations={beforeRel} overlays={overlays} layers={beforeLayers} label={labels[0]} />
          </div>
          <div class="compare-layer is-after" style={{ clipPath: `inset(0 0 0 ${split * 100}%)` }}>
            <MapView map={map} buildings={after} relations={afterRel} overlays={overlays} layers={afterLayers} label={labels[1]} />
          </div>
        </>
      )}
      <span class="compare-tag is-left" style={{ opacity: split > 0.12 ? 1 : 0 }}>{labels[0]}</span>
      <span class="compare-tag is-right" style={{ opacity: split < 0.88 ? 1 : 0 }}>{labels[1]}</span>
      <div class={`compare-handle${touched ? '' : ' is-fresh'}`} style={{ left: `${split * 100}%` }}>
        <span class="compare-grip"><UIIcon name="slider" /></span>
        {touched ? null : <span class="compare-hint" aria-hidden="true">Drag</span>}
      </div>
      <input class="compare-range" type="range" min={0} max={100} step={1} value={Math.round(split * 100)}
        aria-label={`Wipe between ${labels[0]} (left) and ${labels[1]} (right)`}
        onInput={(e) => { setTouched(true); setSplit(Number((e.currentTarget as HTMLInputElement).value) / 100); }} />
    </div>
    {!three && callouts?.length ? <PinKey callouts={callouts} buildings={after} /> : null}
    </>
  );
}

// ---------------------------------------------------------------- what got better

const RATE_ROWS: [string, string, string][] = [
  ['wheat_h', 'kWheat', 'Wheat'], ['wood_h', 'kWood', 'Wood'], ['stone_h', 'kStone', 'Stone'], ['gold_h', 'kGold', 'Gold'],
  ['xp_h', 'xp', 'Bonus XP'], ['bp_h', 'bp', 'Build points'],
];

/** What the town makes (gold equivalents an hour, no layout-rule penalties or move costs) in both aim modes, each
 *  layout at its own launch: the same unit as the strip's headline. */
export interface TownByAim { before: Record<AimMode, number>; after: Record<AimMode, number> }

export function StatStrip({ before, after, moves, steps, aim, town }: {
  before: Evaluation; after: Evaluation; moves: number; steps: number; aim: AimMode;
  /** both aim modes in the headline's unit, once worked out */
  town?: TownByAim | null;
}) {
  const b = new Map(before.score.metrics.map((m) => [m.key, m]));
  const a = new Map(after.score.metrics.map((m) => [m.key, m]));
  // what the town makes, before and after (no layout-rule penalties: those are counted on their own below)
  const tb = townOf(before.score), ta = townOf(after.score);
  const d = ta - tb;
  // the other aim mode, so both are on the strip, in the headline's unit (what the town makes: the search's totals also
  // take off rule penalties and move costs, which would mix two units on one strip)
  const other: AimMode = (after.sim?.aimMode ?? aim) === 'human' ? 'scripted' : 'human';
  const hb = town?.before[other], ha = town?.after[other];
  return (
    <div class="stat-strip" role="group" aria-label="Now and the proposal compared">
      <div class="stat stat-main">
        <span class="stat-label">{after.econ ? 'Town value per hour' : 'Layout score'}</span>
        <span class="stat-pair"><span class="was">{score(tb)}</span><UIIcon name="next" size={12} /><b>{score(ta)}</b></span>
        <span class={`stat-delta ${d >= 0 ? 'is-up' : 'is-down'}`}>{signedScore(d)}{after.econ ? ' gold eq.' : ''}</span>
      </div>
      {hb != null && ha != null ? (
        <div class="stat">
          <span class="stat-label">{other === 'human' ? 'If you aim by hand' : 'With the helper aiming'}</span>
          <span class="stat-pair"><span class="was">{score(hb)}</span><UIIcon name="next" size={12} /><b>{score(ha)}</b></span>
          <span class={`stat-delta ${ha >= hb ? 'is-up' : 'is-down'}`}>{signedScore(ha - hb)}{after.econ ? ' gold eq.' : ''}</span>
        </div>
      ) : null}
      {RATE_ROWS.filter(([k]) => a.has(k)).map(([k, res, label]) => {
        const va = Number(a.get(k)!.value), vb = Number(b.get(k)?.value ?? 0);
        const dd = va - vb;
        if (Math.abs(dd) < 0.05 && Math.abs(va) < 0.05) return null;
        return (
          <div key={k} class="stat stat-rate">
            <span class="stat-label"><ResIcon res={res} size={14} /> {label} / h</span>
            <b>{va >= 10 ? Math.round(va) : va.toFixed(1)}</b>
            {Math.abs(dd) >= 0.05 ? <span class={`stat-delta ${dd > 0 ? 'is-up' : 'is-down'}`}>{dd > 0 ? '+' : '−'}{Math.abs(dd) >= 10 ? Math.round(Math.abs(dd)) : Math.abs(dd).toFixed(1)}</span> : <span class="stat-delta">same</span>}
          </div>
        );
      })}
      <div class="stat">
        <span class="stat-label">To do in the game</span>
        <b>{steps} {steps === 1 ? 'step' : 'steps'}</b>
        <span class="stat-delta">{moves} buildings move</span>
      </div>
    </div>
  );
}

/** A few pinned notes on the map where the proposal gains most: bounces and takes per harvest (means of the engine's
 *  64 independent simulated harvests in the aim mode), and
 *  workstation reach from the score's own ranges. Only gains are pinned; at most `max`. */
export function gainCallouts(after: BuildingView[], hb: HarvestCheck | null | undefined, ha: HarvestCheck | null | undefined,
  relB: Relations | null | undefined, relA: Relations | null | undefined, values: Record<string, number> | null, max = 3): Callout[] {
  const out: { c: Callout; w: number }[] = [];
  const byId = new Map(after.map((b) => [b.id, b]));
  const pin = (id: number, text: string, w: number) => {
    const b = byId.get(id);
    if (!b) return;
    const [x, y] = centre(b.cells);
    out.push({ c: { id, x, y: y + 0.2, text, tone: 'up' }, w });
  };
  if (hb && ha) {
    for (const ids of new Set([...Object.keys(ha.bounces), ...Object.keys(ha.took)])) {
      const id = Number(ids);
      const b = byId.get(id);
      if (!b) continue;
      const d = bdef(b.type);
      const dt = (ha.took[id] ?? 0) - (hb.took[id] ?? 0), db = (ha.bounces[id] ?? 0) - (hb.bounces[id] ?? 0);
      if (d?.resource && dt >= 0.15) {
        const v = values?.[d.resource] ?? 1;
        pin(id, `+${dt.toFixed(1)} ${d.resource.slice(1).toLowerCase()} a harvest`, dt * v);
      } else if (b.type === 'kGoldMine' && db >= 2) {
        pin(id, `+${Math.round(db)} paying bounces a harvest`, db * 1.5);
      } else if ((b.state === 'kScaffold' || b.state === 'kUpgrading') && db >= 1) {
        pin(id, `+${db.toFixed(1)} build bounces a harvest`, db * (values?.bp ?? 2));
      }
    }
  }
  if (relB && relA) {
    const reachB = new Map(relB.ranges.filter((r) => r.kind === 'harvest').map((r) => [r.id, r.reach.length]));
    for (const r of relA.ranges) {
      if (r.kind !== 'harvest') continue;
      const dn = r.reach.length - (reachB.get(r.id) ?? 0);
      if (dn > 0) pin(r.id, `reaches ${dn} more ${dn === 1 ? 'tile' : 'tiles'}`, dn * 4);
    }
  }
  const seen = new Set<number>();
  return out.sort((a, b) => b.w - a.w).filter((x) => (seen.has(x.c.id) ? false : (seen.add(x.c.id), true))).slice(0, max).map((x) => x.c);
}

export function Tabs<T extends string>({ value, onChange, items, label }: { value: T; onChange: (v: T) => void; items: [T, string, string][]; label: string }) {
  return (
    <div class="tabs" role="tablist" aria-label={label}>
      {items.map(([id, text, icon]) => (
        <button key={id} type="button" role="tab" aria-selected={value === id} class={value === id ? 'is-on' : ''} onClick={() => onChange(id)}>
          <UIIcon name={icon} /> {text}
        </button>
      ))}
    </div>
  );
}

export function Panel({ title, children, class: cls, aside }: { title?: ComponentChildren; children: ComponentChildren; class?: string; aside?: ComponentChildren }) {
  return (
    <section class={`panel ${cls ?? ''}`}>
      {title ? <header class="panel-head"><h2>{title}</h2>{aside}</header> : null}
      {children}
    </section>
  );
}
