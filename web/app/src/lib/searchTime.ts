// The "Time to search" slider: one track, fine at the start and coarser near the end. 5 s steps up to 5 minutes, 30 s
// steps to 10 minutes, then 60 s steps to 30 minutes. The slider moves over the index of these times, so the fine part
// keeps about two thirds of the track and an arrow key moves one local step.

const times: number[] = [];
for (let s = 5; s <= 300; s += 5) times.push(s);
for (let s = 330; s <= 600; s += 30) times.push(s);
for (let s = 660; s <= 1800; s += 60) times.push(s);

/** Every time the slider can stand on, in seconds, smallest first. */
export const SEARCH_TIMES: readonly number[] = times;
export const SEARCH_MAX_INDEX = times.length - 1;

/** The slider index for a time: the nearest allowed time (a time between two picks the nearer, the smaller on a tie). */
export function timeIndex(secs: number): number {
  let best = 0;
  for (let i = 1; i < times.length; i++) if (Math.abs(times[i] - secs) < Math.abs(times[best] - secs)) best = i;
  return best;
}

/** The time at a slider index (clamped to the track). */
export function timeAt(i: number): number {
  return times[Math.max(0, Math.min(SEARCH_MAX_INDEX, Math.round(i)))];
}

/** The slider's big number: "45 s", "1:30 min", "12 min". */
export function timeShort(secs: number): string {
  const s = Math.round(secs);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), r = s % 60;
  return r ? `${m}:${String(r).padStart(2, '0')} min` : `${m} min`;
}

/** The Search button and screen readers: "45 seconds", "1 minute 30 seconds", "12 minutes". */
export function timeLong(secs: number): string {
  const s = Math.round(secs);
  const m = Math.floor(s / 60), r = s % 60;
  const sec = (n: number) => `${n} second${n === 1 ? '' : 's'}`;
  if (!m) return sec(r);
  const min = `${m} minute${m === 1 ? '' : 's'}`;
  return r ? `${min} ${sec(r)}` : min;
}

/** A running clock: "42 s" under a minute, "4:05" from a minute up. */
export function clock(secs: number): string {
  const s = Math.max(0, Math.floor(secs));
  if (s < 60) return `${s} s`;
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
