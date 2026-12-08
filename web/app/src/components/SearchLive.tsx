// What the optimiser is doing, live: time budget, layouts tried and harvests simulated (with rates over the last few
// seconds), cores in use, the best score and how it climbed, and which buildings the current best has moved. Every
// number comes from the engine's own progress reports (engine-rs search -> worker -> local.ts); none is estimated.
import type { AimMode, HandRate, MapInfo, SearchProgress } from '../engine';
import { num, score } from '../lib/format';
import { BuildingIcon } from './Icon';
import { clock } from '../lib/searchTime';
import { useEffect, useState } from 'preact/hooks';
import { readyHelper, helperStatus } from '../state';

/** The headline speed-up of one-run scoring, measured (4 Dec, the dev PC, the same search for 60 s on four towns: layouts
 *  tried per CPU-second with the helper's one exact harvest against aiming by hand): 11.5x on the maintainer's town, 8.6x, 6.7x
 *  and 3.9x on the others (notes/deterministic-mode.md). */
export const ONE_RUN_BENCH = 'up to 11.5x faster than hand aim';

export interface Sample { t: number; iters: number; harvests: number; best: number }

/** Change per second over the last `win` ms of samples. */
function rate(h: Sample[], f: (s: Sample) => number, win = 2500): number | null {
  if (h.length < 2) return null;
  const last = h[h.length - 1];
  let i = h.length - 2;
  while (i > 0 && last.t - h[i].t < win) i--;
  const a = h[i];
  const dt = (last.t - a.t) / 1000;
  return dt > 0.2 ? (f(last) - f(a)) / dt : null;
}

/** "12.3 s of 30 s" under a minute; "4:05 of 30:00" for a longer search (the same clock for both numbers). */
export function usedOf(elapsedMs: number, budgetMs: number): string {
  const b = Math.round(budgetMs / 1000);
  if (b < 60) return `${(elapsedMs / 1000).toFixed(1)} s of ${b} s`;
  const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  return `${mmss(Math.max(0, Math.floor(elapsedMs / 1000)))} of ${mmss(b)}`;
}

const perSec = (v: number | null) => (v == null ? '…' : v >= 1000 ? `${num(Math.round(v))}/s` : `${v.toFixed(v >= 10 ? 0 : 1)}/s`);

function Spark({ h, budgetMs }: { h: Sample[]; budgetMs: number }) {
  const pts = h.filter((s) => isFinite(s.best));
  if (pts.length < 2) return <svg class="live-spark" viewBox="0 0 220 48" aria-hidden="true" />;
  const lo = Math.min(...pts.map((s) => s.best)), hi = Math.max(...pts.map((s) => s.best));
  const x = (t: number) => (t / Math.max(1, budgetMs)) * 216 + 2;
  const y = (v: number) => 44 - ((v - lo) / Math.max(1e-9, hi - lo)) * 40;
  let d = `M${x(pts[0].t)} ${y(pts[0].best)}`;
  for (let i = 1; i < pts.length; i++) d += `H${x(pts[i].t)}V${y(pts[i].best)}`;
  const end = pts[pts.length - 1];
  return (
    <svg class="live-spark" viewBox="0 0 220 48" role="img" aria-label={`Best score from ${score(lo)} to ${score(hi)} so far`}>
      <path d={`${d}V46H${x(pts[0].t)}Z`} class="live-spark-fill" />
      <path d={d} class="live-spark-line" />
      <circle cx={x(end.t)} cy={y(end.best)} r="3" class="live-spark-dot" />
    </svg>
  );
}

/** The aim chip: who aims, and where the search runs (the helper's native engine on this PC, or this browser). */
export function aimChip(aim: AimMode, p: Pick<SearchProgress, 'oneRun' | 'where'> | null): string {
  const who = aim === 'scripted' ? 'Helper aims' : 'Aiming by hand';
  if (p?.where === 'helper') return `${who} · on your PC's helper`;
  return aim === 'scripted' && p?.oneRun ? `${who} · ${ONE_RUN_BENCH}` : who;
}

/** "52,340 layouts tried, 1.8x more than aiming by hand": this search's own count and the rate it was measured at. */
export function handLine(iters: number, hand: HandRate): string {
  const x = hand.times >= 10 ? Math.round(hand.times).toString() : hand.times.toFixed(1);
  const what = Number(x) === 1 ? 'about as many as' : hand.times > 1 ? `${x}x more than` : `${(1 / hand.times).toFixed(1)}x fewer than`;
  return `${num(iters)} layouts tried, ${what} the same search aiming by hand (${num(hand.byHelper)} against ${num(hand.byHand)} in ${hand.secs.toFixed(1)} s, measured on this computer)`;
}

/** This PC's CPU use from the helper while a search runs (GET /api/cpu, every 2 s). Nothing without a helper; an
 *  older helper without the route is asked three times, then left alone. */
function useHostCpu(running: boolean): number | null {
  // only a helper that says it has the route is asked: an older one would answer 404s into the console
  const h = helperStatus.value?.cpu ? readyHelper.value : null;
  const [pct, setPct] = useState<number | null>(null);
  useEffect(() => {
    if (!running || !h) { setPct(null); return; }
    let alive = true, misses = 0, timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      const c = await h.cpu().catch(() => null);
      if (!alive) return;
      if (c) { misses = 0; setPct(c.percent); } else { setPct(null); misses++; }
      if (misses < 3) timer = setTimeout(tick, 2000);
    };
    void tick();
    return () => { alive = false; if (timer) clearTimeout(timer); };
  }, [running, h]);
  return pct;
}

export function SearchLive({ p, h, running, aim, map }: { p: SearchProgress | null; h: Sample[]; running: boolean; aim: AimMode; map: MapInfo }) {
  const pct = p ? Math.min(100, (p.elapsedMs / p.budgetMs) * 100) : 0;
  const cpu = useHostCpu(running);
  const lay = rate(h, (s) => s.iters), hv = rate(h, (s) => s.harvests);
  const perLayout = p && p.iters > 0 && p.harvests != null ? p.harvests / p.iters : null;
  // (from the first report with a real score: a seed's first reports can be its start scored with the layout-rule
  // penalties, a large negative number, and the climb then read "up 5,269,164" on a town scoring ~400k; 8 Dec demo)
  const first = h.find((s) => isFinite(s.best) && s.best >= 0);
  const climb = p && first && isFinite(p.best) ? p.best - first.best : null;
  const names = new Map<string, { type: string; n: number }>();
  for (const id of p?.changed ?? []) {
    const b = map.buildings.find((q) => q.id === id);
    if (!b) continue;
    const e = names.get(b.name) ?? { type: b.type, n: 0 };
    e.n++; names.set(b.name, e);
  }
  const left = p ? Math.max(0, Math.ceil((p.budgetMs - p.elapsedMs) / 1000)) : null;
  const secs = (n: number) => `about ${clock(Math.max(1, n))}`;
  // what it is doing: the last step (checking the best layouts, then scoring the one to show) comes out of the time set
  const doing = !running || !p ? '' : p.stopping ? ' · scoring the best layout found so far'
    : p.finishing ? ' · scoring the best layout'
    : p.phase === 3 ? ` · checking the best layouts${left ? `, ${secs(left)}` : ''}`
    : !(p.iters > 0) ? ' · starting the searches'
    : p.phase === 2 ? ' · placing planned buildings'
    : left ? ` · ${clock(left)} left` : ' · checking the best layouts';
  return (
    <div class={`live${running ? ' is-running' : ''}`}>
      <div class="live-aim">
        <span class="chip">{aimChip(aim, p)}</span>
        <span class="muted">
          {aim === 'scripted' ? p?.oneRun ? 'each layout is scored on one exact harvest at the helper\'s aim' : 'each layout is scored on the helper\'s exact launch' : 'each layout is scored on a spread of hand-aimed harvests'}
        </span>
      </div>

      <div class="live-time">
        <div class="meter is-live" role="progressbar" aria-label="Time used" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
          <span style={{ transform: `scaleX(${pct / 100})` }} />
        </div>
        <span class="live-time-text">{p ? usedOf(p.elapsedMs, p.budgetMs) : 'Starting the searches…'}
          {doing}</span>
      </div>

      <div class="live-best">
        <div>
          <span class="stat-label">Best so far</span>
          <b class="live-big">{p && isFinite(p.best) ? score(p.best) : '…'}</b>
          <span class="muted">{climb != null ? `up ${score(climb)} since the first report` : 'the search\'s own score'}</span>
        </div>
        <Spark h={h} budgetMs={p?.budgetMs ?? 1} />
      </div>

      {cpu != null ? (
        <div class="live-cpu">
          <span>This PC: {Math.round(cpu)}% CPU</span>
          <div class="meter" role="progressbar" aria-label="This PC's CPU use" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(cpu)}>
            <span style={{ transform: `scaleX(${Math.min(100, Math.max(0, cpu)) / 100})` }} />
          </div>
        </div>
      ) : null}

      <dl class="live-grid">
        <div><dt>Layouts tried</dt><dd><b>{p ? num(p.iters) : '…'}</b><span>{perSec(lay)}</span></dd></div>
        <div><dt>Harvests simulated</dt><dd><b>{p?.harvests != null ? num(p.harvests) : '…'}</b><span>{perSec(hv)}</span></dd></div>
        <div><dt>Cores in use</dt><dd><b>{p?.searches ?? '…'}</b><span>{p?.cores ? `of ${p.cores} cores, one search each` : ''}</span></dd></div>
        <div><dt>Harvests per layout</dt><dd><b>{perLayout != null ? perLayout.toFixed(perLayout >= 10 ? 0 : 1) : '…'}</b><span>{aim === 'scripted' ? 'exact aim' : 'aim spread'}</span></dd></div>
      </dl>

      <div class="live-changed">
        <span class="stat-label">The best so far moves {p?.changed ? `${p.changed.length} building${p.changed.length === 1 ? '' : 's'}` : '…'}</span>
        {names.size ? (
          <ul class="live-chips">
            {[...names].slice(0, 12).map(([n, e]) => (
              <li key={n}><BuildingIcon type={e.type} size={16} /> {n}{e.n > 1 ? ` ×${e.n}` : ''}</li>
            ))}
            {names.size > 12 ? <li class="muted">+{names.size - 12} more</li> : null}
          </ul>
        ) : <p class="muted">{p ? 'Nothing moved yet.' : ''}</p>}
        <p class="hint">They glow on the map as the best layout changes.</p>
      </div>
    </div>
  );
}
