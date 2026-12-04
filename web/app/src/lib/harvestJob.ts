// The one-button harvest (Apply sheet, Fully automated): why it cannot run now, the plan it sends, and what the
// helper's harvest job (helper/harvest.py) reported, in the shapes the sheet shows.
import type { Evaluation, PlanCheck } from '../engine';
import type { Plan } from '../engine/types';
import type { ForecastRange, Helper, Job } from '../helper/client';

/** Why "Harvest now" cannot run, in plain words, or null when it can. The first reason that applies wins. */
export function harvestBlocker(o: {
  helper: Helper | null; mode: 'manual' | 'auto'; plan: Plan | null; check: PlanCheck | null; running: boolean; noSave?: boolean;
}): string | null {
  if (o.mode !== 'auto') return 'Manual mode: you launch the harvest yourself. Switch to Fully automated to let the helper do it.';
  if (!o.helper) return 'The helper is not connected. Connect it on the PC with the game to harvest from here.';
  if (o.running) return 'The helper is busy with a job: wait for it to finish.';
  if (!o.check) return o.noSave ? 'Open your save first: the layout is checked against it.' : 'Checking the layout against your save…';
  if (!o.check.ok) return `The save writer refuses this layout (${o.check.refused}), so the helper cannot write it.`;
  if (!o.plan?.launch_exact) return 'This layout has no exact launch yet: wait for its score to finish.';
  return null;
}

/** The plan the harvest job gets: the layout being edited (currentPlan) with the launch to harvest from. That is the
 *  tuned launch when a proposal brought one, else the launch the layout was scored at (the save's own). */
export function harvestPlan(plan: Plan, ev: Evaluation | null): Plan {
  if (plan.launch_exact) return plan;
  const le = ev?.sim?.launchExact;
  return le ? { ...plan, launch_exact: le } : plan;
}

export const RESOURCES = [
  { key: 'gold', save: 'kGold', label: 'Gold' },
  { key: 'wheat', save: 'kWheat', label: 'Wheat' },
  { key: 'wood', save: 'kWood', label: 'Wood' },
  { key: 'stone', save: 'kStone', label: 'Stone' },
] as const;

export interface ForecastRow {
  key: string; label: string;
  /** median and 10-90 % range of the forecast; null when the helper made none for this resource */
  forecast: ForecastRange | null;
  /** gathered (the save after minus before); null when the job did not read the save back */
  actual: number | null;
  /** actual minus the forecast's median */
  diff: number | null;
  /** the actual is inside the forecast's 10-90 % range */
  inRange: boolean | null;
}

const isRange = (v: unknown): v is ForecastRange =>
  !!v && typeof v === 'object' && ['median', 'p10', 'p90'].every((k) => typeof (v as Record<string, unknown>)[k] === 'number');

/** Forecast against actual per resource, from a harvest job's result. Empty when the job has neither. */
export function forecastVsActual(job: Job | null): ForecastRow[] {
  const r = job?.result;
  if (!r || (!r.forecast && !r.gathered)) return [];
  return RESOURCES.map(({ key, save, label }) => {
    const f = isRange(r.forecast?.[key]) ? r.forecast![key] as ForecastRange : null;
    const a = typeof r.gathered?.[save] === 'number' ? r.gathered[save] : null;
    return { key, label, forecast: f, actual: a, diff: f && a != null ? a - f.median : null,
      inRange: f && a != null ? a >= f.p10 - 1e-9 && a <= f.p90 + 1e-9 : null };
  }).filter((x) => x.forecast || x.actual != null);
}

/** The forecast is ONE exact run (the helper's aim written at a fixed frame time: helper/harvest.py _forecast one_run), so
 *  it is one number per resource, never a 10-90 % range. Older helpers: a forecast whose every range is a single value. */
export function oneRun(job: Job | null): boolean {
  const f = job?.result?.forecast as Record<string, unknown> | undefined;
  if (!f) return false;
  if (typeof f.one_run === 'boolean') return f.one_run;
  return f.runs === 1;
}

/** How long the job has run, or ran: seconds. */
export function jobSeconds(job: Job, now = Date.now() / 1000): number | null {
  if (job.created == null) {
    const last = [...job.steps].reverse().find((s) => s.at != null);
    return last?.at ?? null;
  }
  return Math.max(0, (job.finished ?? now) - job.created);
}

/** A step's time as the list shows it: "2.4 s", "1 min 05 s". */
export function fmtSecs(s: number | null | undefined): string {
  if (s == null || !isFinite(s)) return '';
  if (s < 59.5) return `${s < 9.95 ? s.toFixed(1) : Math.round(s)} s`;
  const r = Math.round(s);
  const m = Math.floor(r / 60);
  return `${m} min ${String(r - m * 60).padStart(2, '0')} s`;
}

/** The harvest's recording, as the helper reported it: a link when it is a web address, else the path on the
 *  helper's PC (it is not served to the page). The trimmed cut first. */
export function recordingOf(job: Job | null): { href: string | null; path: string } | null {
  const r = job?.result;
  const p = [r?.recording_trimmed, r?.recording].find((x): x is string => typeof x === 'string' && x.length > 0);
  if (!p) return null;
  return { href: /^https?:\/\//i.test(p) ? p : null, path: p };
}

/** A recorded harvest's replay check (helper/replaycheck.py): the share of the game's bounces the simulator replays bit
 *  for bit, or why it was not made; null when the helper made none (not recorded, an older helper, still running). */
/** known / hits: of the paying Gold Mine hits, how many rolls the generator's draws pin down (the rest: one of their
 *  frame's candidates); only with the generator */
export type ReplayGold = { replay: number; game: number | null; generator: boolean; known?: number; hits?: number };
export type ReplayCheck = { ok: true; exact: number; game: number; pct: number; gold?: ReplayGold } | { ok: false; error: string };
export function replayOf(job: Job | null): ReplayCheck | null {
  const r = job?.result?.replay;
  if (!r || typeof r !== 'object') return null;
  if (typeof r.error === 'string' && r.error) return { ok: false, error: r.error };
  if (typeof r.exact !== 'number' || typeof r.game !== 'number' || r.game <= 0) return null;
  const out: ReplayCheck = { ok: true, exact: r.exact, game: r.game, pct: (100 * r.exact) / r.game };
  // the replay's gold, only on the game's own Gold Mine rolls (simulated rolls would make it one dice throw of many)
  const g = r.gold;
  if (g && typeof g.replay === 'number' && (g.rolls === 'generator' || g.rolls === 'increases'))
    out.gold = {
      replay: g.replay, game: typeof g.game === 'number' ? g.game : null, generator: g.rolls === 'generator',
      ...(g.rolls === 'generator' && typeof g.known === 'number' && typeof g.hits === 'number' ? { known: g.known, hits: g.hits } : {}),
    };
  return out;
}

/** A share as the result shows it: whole numbers, one decimal near 100 (99.7, never a rounded-up 100 that is not). */
export function fmtPct(p: number): string {
  if (p >= 100) return '100';
  if (p >= 99) return (Math.floor(p * 10) / 10).toFixed(1);
  return String(Math.floor(p));
}

/** The step the harvest launched at (helper/harvest.py step 7): once it is done, the harvest happened in the game. */
export const launched = (job: Job) => job.steps.some((s) => s.name === 'launch' && s.ok === true);
