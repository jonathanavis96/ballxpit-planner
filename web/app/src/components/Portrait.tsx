import { charArt } from '../lib/charArt';
import { portraitGrid, portraitPaths } from '../lib/portraits';

const cache = new Map<string, { fill: string; d: string }[]>();

/** A character's picture: the game's own sprite when the connected helper serves it from the player's install,
 *  otherwise our pixel portrait (lib/portraits.ts). Decorative next to the name, so hidden from screen readers. */
export function Portrait({ type, size = 40 }: { type: string; size?: number }) {
  const real = charArt.value[type];
  if (real) {
    return <span class="portrait is-game" style={{ width: size, height: size }}><img src={real} alt="" width={size} height={size} /></span>;
  }
  let ps = cache.get(type);
  if (!ps) { ps = portraitPaths(portraitGrid(type)); cache.set(type, ps); }
  return (
    <span class="portrait" style={{ width: size, height: size }}>
      <svg viewBox="0 0 12 12" width={size} height={size} shape-rendering="crispEdges" aria-hidden="true">
        {ps.map((p) => <path key={p.fill} d={p.d} fill={p.fill} />)}
      </svg>
    </span>
  );
}
