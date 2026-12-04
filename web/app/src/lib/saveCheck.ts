// "Check my game" for the step guide: the helper's read-only check of the save on the game PC (/api/check) against the
// layout, turned into the save's spot of every building that is not where the layout puts it.
import type { Layout, MapInfo } from '../engine';
import type { Helper } from '../helper/client';

export async function savePositions(h: Helper, map: MapInfo, layout: Layout): Promise<Map<number, [number, number, number]>> {
  const types = new Map(map.buildings.map((b) => [b.id, b.type]));
  const final = map.buildings.map((b) => {
    const p = layout[b.id] ?? { x: b.x, y: b.y, rot: b.rot };
    return { id: b.id, type: types.get(b.id), pos: [p.x, p.y, p.rot] as [number, number, number] };
  });
  const r = await h.check({ final });
  if (!r.ok) throw new Error(`The helper could not compare your save: ${r.refused ?? 'it refused the layout'}.`);
  return new Map((r.moved ?? []).map((m) => [m.id, [m.from[0], m.from[1], m.from[2] ?? 0] as [number, number, number]]));
}
