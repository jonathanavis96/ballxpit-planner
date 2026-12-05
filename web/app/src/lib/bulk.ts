// "Bulk upgrades" (5 Dec: the bulk rows were hard to find, and "Do it all at once" made no sense): the rows that
// do one thing to every tile of a kind, or buy several at once, in their own group near the top of Buy next, out of the
// ranked list, one short line each: "All 25 Forests → Grand Trees", "All 127 Granite Slabs → level 2", "Buy 12 Grand Trees"; a replacement
// straight to a higher level says it: "All 25 Forests → Grand Trees (lvl 3)".
import type { BuyRow } from '../engine';

/** A bulk row: Replace all (engine key replace-all:), Upgrade all (upgrade-all:) or Buy N of a tile (kind stack). */
export const isBulk = (r: Pick<BuyRow, 'key' | 'kind'>): boolean =>
  r.key.startsWith('replace-all:') || r.key.startsWith('upgrade-all:') || r.kind === 'stack';

/** The engine's label in the group's short form (buynext.rs: "Replace all 25 Forests with 100 Grand Trees at level 3",
 *  "Upgrade all 127 Granite Slabs level 1 -> 2", "Buy 12 Grand Trees (up to 82 fit)"); any other label as it is. */
export function bulkTitle(label: string | undefined): string {
  const l = label ?? '';
  // the engine offers each replacement at level 1 and straight to a higher level: the level tells the two apart
  let m = l.match(/^Replace all (\d+) (.+?) with (?:\d+ )?(.+?)(?: at level (\d+))?$/);
  if (m) return `All ${m[1]} ${m[2]} → ${m[3].replace(/ Wheats$/, ' Wheat')}${m[4] ? ` (lvl ${m[4]})` : ''}`;
  m = l.match(/^Upgrade all (\d+) (.+) level \d+ -> (\d+)$/);
  if (m) return `All ${m[1]} ${m[2]} → level ${m[3]}`;
  m = l.match(/^Buy (\d+) (.+) \(up to \d+ fit\)$/);
  if (m) return `Buy ${m[1]} ${m[2]}`;
  return l;
}

const ORDER = (r: Pick<BuyRow, 'key' | 'kind'>) => (r.key.startsWith('replace-all:') ? 0 : r.key.startsWith('upgrade-all:') ? 1 : 2);

/** The group's rows: each bulk row once (a row can be both ranked and unranked, or listed twice by the engine), Replace
 *  all first, then Upgrade all, then Buy N, each kind in the order given (the ranking's). */
export function bulkRows<R extends Pick<BuyRow, 'key' | 'kind'>>(rows: readonly R[]): R[] {
  const seen = new Set<string>();
  return rows.filter((r) => isBulk(r) && !seen.has(r.key) && !!seen.add(r.key))
    .map((r, i) => [r, i] as const).sort((a, b) => ORDER(a[0]) - ORDER(b[0]) || a[1] - b[1]).map(([r]) => r);
}
