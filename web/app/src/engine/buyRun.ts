// How far a Buy next run is and how long it still takes (local.ts buyNext), from its tasks' estimated work (buynext.rs
// Task::weight, in simulated harvests) and the speed the finished ones ran at on this computer.
import type { BuyNextProgress, BuyPhase } from './types';

export interface BuyTask { w: number; what: string; buy: boolean }

export interface BuyRun {
  /** per part: the steps (score: the purchases) done and handed out */
  n: Record<string, { done: number; out: number }>;
  /** purchases the first pass scores in all (0: not known yet) */
  purchases: number;
  /** work handed out and not done, work still to be handed out, work done and the worker time it took */
  left: number; ahead: number; done: number; ms: number;
  what: string;
  frac: number;
}

export const newBuyRun = (): BuyRun => ({ n: {}, purchases: 0, left: 0, ahead: 0, done: 0, ms: 0, what: '', frac: 0 });

/** What a free worker takes first: the first ranking, then the rest. */
export const BUY_PRIO: Record<string, number> = { base: 0, score: 0, deep: 1, relaid: 1, order: 1 };

const ORDER: BuyPhase[] = ['base', 'score', 'deep', 'relaid', 'order'];
const of = (run: BuyRun, phase: string) => (run.n[phase] ??= { done: 0, out: 0 });
const counts = (phase: string, m: BuyTask) => phase !== 'score' || m.buy;

export function buyOut(run: BuyRun, phase: string, m: BuyTask): void {
  run.left += m.w;
  if (counts(phase, m)) of(run, phase).out++;
}

/** A task is done (ms: its worker time; null: it was stopped). */
export function buyIn(run: BuyRun, phase: string, m: BuyTask, ms: number | null): void {
  run.left = Math.max(0, run.left - m.w);
  if (ms !== null) { run.done += m.w; run.ms += ms; }
  if (counts(phase, m)) of(run, phase).done++;
}

/** Worker milliseconds a unit of work takes here (null until enough has run to say). */
const unitMs = (run: BuyRun): number | null => (run.done >= 60 && run.ms > 0 ? run.ms / run.done : null);

/** How long a task may run before it is stopped: eight times what it should take, 20 s at least, 60 s at most. */
export function buyLimit(run: BuyRun, phase: string, m: BuyTask): number {
  if (phase === 'base') return 120_000;
  const u = unitMs(run);
  return u === null ? 60_000 : Math.min(60_000, Math.max(20_000, 8 * u * m.w));
}

export function buyProgress(run: BuyRun, elapsedMs: number, workers: number, busy: number): Pick<BuyNextProgress, 'phase' | 'done' | 'total' | 'elapsedMs' | 'leftMs' | 'frac'> {
  // the latest part that has begun
  let phase: BuyPhase = 'base';
  for (const p of ORDER) if ((run.n[p]?.out ?? 0) > 0) phase = p;
  const c = of(run, phase);
  const total = phase === 'score' ? Math.max(run.purchases, c.out) : c.out;
  const u = unitMs(run);
  // the parts still to come have fewer tasks at once than there are cores: they take longer than an even share
  const leftMs = u === null ? null : Math.max(busy ? 500 : 0, (u * run.left) / Math.max(1, workers) + (u * run.ahead * 1.4) / Math.max(1, Math.min(workers, 12)));
  if (leftMs !== null) run.frac = Math.min(0.99, Math.max(run.frac, elapsedMs / (elapsedMs + leftMs)));
  return { phase, done: c.done, total, elapsedMs, leftMs, frac: run.frac };
}
