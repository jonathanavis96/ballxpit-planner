/** When the coming harvest is, for one-run scoring at its stock (engine-rs ScoreOpts launchSecs,
 *  towntick::set_launch_secs): the same clock as tools/layout_now.py's secs_since_save and --launch-in, so the website's
 *  and the helper's search score each layout on the stock layout.py's does (onesearch2, 5 Dec). */

/** SecondsSince2040 read as local time from 2040-01-01 runs 4 days ahead of the wall clock (layout_now.GAME_CLOCK_AHEAD). */
export const GAME_CLOCK_AHEAD_S = 4 * 86400;
/** Seconds from the search's start to the launch (layout_now.py --launch-in): the search, the write and the restart. */
export const LAUNCH_IN_S = 180;

export interface SavedClock { seconds_since_2040?: number | null; world_time?: number | null; last_harvest_world_time?: number | null }

/** layout_now.secs_since_save: seconds from the game's own save to `now` on this PC's local clock, or null when the save
 *  has no timestamp or the result is not plausible (more than 2 min ahead, or over a day). */
export function secsSinceSave(saved: SavedClock | null | undefined, now: Date = new Date()): number | null {
  const s2040 = saved?.seconds_since_2040;
  if (s2040 == null || !Number.isFinite(s2040)) return null;
  // Python's naive datetime.now() - datetime(2040, 1, 1): the local wall clock read as if it were UTC
  const local = (now.getTime() - now.getTimezoneOffset() * 60000) / 1000;
  const secs = Math.trunc(local - Date.UTC(2040, 0, 1) / 1000 + GAME_CLOCK_AHEAD_S - s2040);
  if (secs < -120 || secs > 86400) return null;
  return Math.max(0, secs);
}

/** The coming harvest's time, seconds after the save (layout_now: secs_since_save + --launch-in), or undefined (each
 *  tile's median stock). */
export function launchSecsOf(saved: SavedClock | null | undefined, now: Date = new Date()): number | undefined {
  const s = secsSinceSave(saved, now);
  return s == null ? undefined : s + LAUNCH_IN_S;
}
