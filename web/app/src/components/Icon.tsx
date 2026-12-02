import { glyph, glyphPaths, iconOf, RES_GLYPH } from '../lib/icons';

const cache = new Map<string, { fill: string; d: string }[]>();
function paths(key: string, make: () => { fill: string; d: string }[]) {
  let p = cache.get(key);
  if (!p) { p = make(); cache.set(key, p); }
  return p;
}

/** A building type's pixel icon as inline SVG (10 x 10 grid). Inside the map SVG pass x/y/size in tile units. */
export function BuildingIcon({ type, size = 20, x, y, title }: { type: string; size?: number; x?: number; y?: number; title?: string }) {
  const ps = paths(`b:${type}`, () => { const i = iconOf(type); return glyphPaths(i.glyph, i.badge); });
  const body = ps.map((p) => <path key={p.fill} d={p.d} fill={p.fill} />);
  if (x != null && y != null) {
    return <g transform={`translate(${x} ${y}) scale(${size / 10})`} class="px-icon" aria-hidden="true">{body}</g>;
  }
  return (
    <svg class="px-icon" viewBox="0 0 10 10" width={size} height={size} shape-rendering="crispEdges" aria-hidden={title ? undefined : 'true'} role={title ? 'img' : undefined}>
      {title ? <title>{title}</title> : null}
      {body}
    </svg>
  );
}

/** A resource or unit icon: kGold, kWheat, kWood, kStone, kGem, bp (build points), xp. */
export function ResIcon({ res, size = 16, title }: { res: string; size?: number; title?: string }) {
  const ps = paths(`r:${res}`, () => glyphPaths(glyph(RES_GLYPH[res] ?? 'coin')));
  return (
    <svg class="px-icon res-icon" viewBox="0 0 10 10" width={size} height={size} shape-rendering="crispEdges" aria-hidden={title ? undefined : 'true'} role={title ? 'img' : undefined}>
      {title ? <title>{title}</title> : null}
      {ps.map((p) => <path key={p.fill} d={p.d} fill={p.fill} />)}
    </svg>
  );
}

/** Any named glyph (ball, scaffold ...). */
export function Glyph({ name, size = 16 }: { name: string; size?: number }) {
  const ps = paths(`g:${name}`, () => glyphPaths(glyph(name)));
  return (
    <svg class="px-icon" viewBox="0 0 10 10" width={size} height={size} shape-rendering="crispEdges" aria-hidden="true">
      {ps.map((p) => <path key={p.fill} d={p.d} fill={p.fill} />)}
    </svg>
  );
}

/** UI line icons (play, pause, step...), drawn on a 16 px grid with square 2 px strokes to match the pixel set. */
const UI: Record<string, string> = {
  play: 'M4 2h2v2h2v2h2v2h-2v2h-2v2h-2z',
  pause: 'M3 3h3v10h-3zM10 3h3v10h-3z',
  prev: 'M3 3h2v10h-3zM13 3v10h-2v-2h-2v-2h-2v-2h2v-2h2v-2z',
  next: 'M11 3h2v10h-2zM3 3v10h2v-2h2v-2h2v-2h-2v-2h-2v-2z',
  first: 'M2 3h2v10h-2zM14 3v10h-2v-2h-2v-2h-2v-2h2v-2h2v-2z',
  last: 'M12 3h2v10h-2zM2 3v10h2v-2h2v-2h2v-2h-2v-2h-2v-2z',
  map: 'M1 3h4v2h-2v8h-2zM6 3h4v10h-4zM11 3h4v10h-4v-2h2v-6h-2z',
  cube: 'M7 1h2v1h2v1h2v1h1v8h-1v1h-2v1h-2v1h-2v-1h-2v-1h-2v-1h-1v-8h1v-1h2v-1h2zM4 5v6h3v-4zM9 7v4h3v-6z',
  undo: 'M5 3h2v2h5v1h1v5h-1v1h-3v-2h2v-3h-4v2h-2v-2h-2v-2h2z',
  redo: 'M9 3h2v2h2v2h-2v2h-2v-2h-4v3h2v2h-3v-1h-1v-5h1v-1h5z',
  turn: 'M7 2h4v2h1v1h1v3h-2v-2h-1v-1h-3v-1h-2v2h-2v-2h1v-1h2zM2 9h2v2h1v1h3v1h2v-2h2v2h-1v1h-2v1h-4v-1h-1v-1h-1z',
  reset: 'M3 3h2v3h3v2h-5zM6 3h6v1h1v8h-1v1h-8v-1h-1v-3h2v2h6v-6h-5z',
  layers: 'M8 1h1v1h2v1h2v1h2v2h-2v1h-2v1h-2v1h-2v-1h-2v-1h-2v-1h-2v-2h2v-1h2v-1h2zM1 9h2v1h2v1h2v1h2v-1h2v-1h2v-1h2v2h-2v1h-2v1h-2v1h-2v-1h-2v-1h-2v-1h-2z',
  check: 'M12 3h2v2h-1v2h-1v2h-1v2h-1v2h-2v-1h-1v-1h-1v-1h-1v-1h-1v-2h2v1h1v1h1v-1h1v-2h1v-2h1v-2z',
  close: 'M3 3h2v1h1v1h1v1h2v-1h1v-1h1v-1h2v2h-1v1h-1v1h-1v2h1v1h1v1h1v2h-2v-1h-1v-1h-1v-1h-2v1h-1v1h-1v1h-2v-2h1v-1h1v-1h1v-2h-1v-1h-1v-1h-1z',
  download: 'M7 1h2v7h2v-1h1v2h-1v1h-1v1h-2v-1h-1v-1h-1v-2h1v1h2zM2 12h12v3h-12z',
  bolt: 'M8 1h4v1h-1v3h3v2h-1v1h-1v1h-1v1h-1v1h-1v1h-1v2h-2v-4h-3v-2h1v-1h1v-1h1v-1h1v-1h1z',
  hand: 'M5 2h2v5h1v-6h2v6h1v-5h2v8h-1v2h-1v2h-6v-2h-1v-2h-1v-3h2v2h1z',
  target: 'M7 1h2v2h2v1h1v1h1v2h2v2h-2v2h-1v1h-1v1h-2v2h-2v-2h-2v-1h-1v-1h-1v-2h-2v-2h2v-2h1v-1h1v-1h2zM7 5v2h-2v2h2v2h2v-2h2v-2h-2v-2z',
  swap: 'M10 1h2v1h1v1h1v1h1v2h-1v1h-1v1h-1v1h-2v-2h-8v-2h8zM6 8h-2v1h-1v1h-1v1h-1v2h1v1h1v1h1v1h2v-2h8v-2h-8z',
  slider: 'M7 1h2v14h-2zM2 5h3v6h-3zM11 5h3v6h-3z',
  harvest: 'M7 1h2v1h1v1h-1v1h-2v-1h-1v-1h1zM3 6h2v1h1v1h1v1h2v-1h1v-1h1v-1h2v2h-1v1h-1v1h-1v2h-1v3h-2v-3h-1v-2h-1v-1h-1v-1h-1z',
  steps: 'M1 11h4v4h-4zM6 6h4v9h-4zM11 1h4v14h-4z',
  info: 'M7 2h2v2h-2zM6 6h3v6h1v2h-4v-2h1v-4h-1z',
};
export function UIIcon({ name, size = 16 }: { name: keyof typeof UI | string; size?: number }) {
  return (
    <svg class="ui-icon" viewBox="0 0 16 16" width={size} height={size} shape-rendering="crispEdges" aria-hidden="true">
      <path d={UI[name] ?? ''} fill="currentColor" />
    </svg>
  );
}
