// The opening animation's clock and moves (components/Intro.tsx): when each scene starts, and where every moved
// building is drawn part way through the move scene.
import type { BuildingView, HarvestViewResult, MapInfo } from '../engine';
import type { Replay } from './replay';
import { centre, type Pose } from './scene';

export interface IntroData {
  moved: number;
  map: MapInfo;
  before: { buildings: BuildingView[]; harvest: HarvestViewResult };
  after: { buildings: BuildingView[]; harvest: HarvestViewResult };
}

/** Replay speed in the intro: a 14 s harvest plays in about 6 s. */
export const RATE = 2.4;
export const MOVE = 4.2;
export const HOLD = 2.6;

export interface Timeline { a: number; b: number; c: number; d: number; total: number }
export function timeline(before: Replay, after: Replay): Timeline {
  const a = before.duration / RATE + 0.6;
  const b = a + MOVE;
  const c = b + after.duration / RATE + 0.6;
  return { a, b, c, d: c + HOLD, total: c + HOLD };
}

const ease = (x: number) => (x <= 0 ? 0 : x >= 1 ? 1 : x < 0.5 ? 2 * x * x : 1 - (-2 * x + 2) ** 2 / 2);

/** Every moved building slides (lifted, turning) from where it stood to where the plan puts it, a few at a time. */
export function movePoses(before: BuildingView[], after: BuildingView[], u: number): { buildings: BuildingView[]; poses: Map<number, Pose> } {
  if (u >= 1) return { buildings: after, poses: new Map() };
  const to = new Map(after.map((b) => [b.id, b]));
  const moving = before.filter((b) => { const a = to.get(b.id); return a && (a.x !== b.x || a.y !== b.y || a.rot !== b.rot); });
  const order = new Map(moving.map((b, i) => [b.id, i]));
  const poses = new Map<number, Pose>();
  const n = Math.max(1, moving.length);
  const span = 0.42; // each building's share of the move scene
  const buildings = before.map((b) => {
    const i = order.get(b.id);
    if (i == null) return b;
    const a = to.get(b.id)!;
    const e = ease((u - (i / n) * (1 - span)) / span);
    if (e >= 1) return a; // landed: its own footprint and turn at the new spot
    if (e > 0) {
      const [bx, by] = centre(b.cells), [ax, ay] = centre(a.cells);
      const turn = (((a.rot - b.rot) % 4) + 4) % 4;
      poses.set(b.id, { dx: (ax - bx) * e, dy: (ay - by) * e, angle: (turn === 3 ? -90 : turn * 90) * e, lift: Math.sin(Math.PI * e) });
    }
    return b;
  });
  return { buildings, poses };
}
