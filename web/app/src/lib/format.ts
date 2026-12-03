import type { Cost, Res } from '../engine/types';
import { RES, RES_NAME } from './appdata';

const nf = new Intl.NumberFormat('en-GB');
export const num = (n: number) => nf.format(Math.round(n));
export const num1 = (n: number) => (Math.abs(n) >= 10 ? num(n) : n.toFixed(1).replace(/\.0$/, ''));
export const signed = (n: number) => (n > 0 ? '+' : n < 0 ? '−' : '') + num(Math.abs(n));
/** A layout score: whole points (older weighted score) or gold equivalents per hour with one decimal. */
export const score = (n: number) => (Number.isInteger(n) || Math.abs(n) >= 1000 ? num(n) : n.toLocaleString('en-GB', { minimumFractionDigits: 1, maximumFractionDigits: 1 }));
export const signedScore = (n: number) => (n > 0 ? '+' : n < 0 ? '−' : '') + score(Math.abs(Math.round(n * 10) / 10));

/** What the town makes per hour (resources + XP + build points, no layout-rule penalties); the score itself for the
 *  older weighted score, which has no such split. */
export const townOf = (r: { total: number; town?: number }) => r.town ?? r.total;
/** How many layout-rule problems a score lists. */
export const ruleCount = (r: { rules?: { count: number }[] }) => (r.rules ?? []).reduce((a, p) => a + p.count, 0);

export function costText(c: Cost): string {
  const parts = RES.filter((r) => c[r]).map((r) => `${num(c[r]!)} ${RES_NAME[r]}`);
  return parts.length ? parts.join(', ') : 'free';
}

export function duration(hours: number): string {
  if (!isFinite(hours)) return 'never at this income';
  if (hours < 1 / 60) return 'now';
  if (hours < 1) return `${Math.ceil(hours * 60)} min`;
  if (hours < 48) return `${num1(hours)} h`;
  return `${num1(hours / 24)} days`;
}

export const resName = (r: Res) => RES_NAME[r];

/** "The Warrior" stays; "kIdleFarm" never reaches the screen. */
export function plural(n: number, one: string, many = one + 's') {
  return `${num(n)} ${n === 1 ? one : many}`;
}

/** A date and time the way the page shows it (a save's or a job's), from epoch seconds or an ISO string. */
export function when(epoch: number | string): string {
  const d = typeof epoch === 'number' ? new Date(epoch * 1000) : new Date(epoch);
  return isNaN(d.getTime()) ? String(epoch) : d.toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' });
}
