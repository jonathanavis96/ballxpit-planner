// The launch a layout is meant to be harvested from, when a search proposal tuned it (state.tuned): where to stand,
// the aim, the worker order and who works each Gold Mine. The save writer moves buildings only, so this is the part
// the player sets by hand.
import type { Evaluation, LaunchInfo } from '../engine';
import { charName, goldMineStaff, mineLine } from '../lib/staff';
import { planned, town, tuned, clearTunedLaunch, type TunedLaunch } from '../state';

const TILE = 1.125;

/** The launch as a player sets it: the evaluation's when it was scored at the tuned launch, else worked out from it. */
export function launchInfoOf(t: TunedLaunch, ev: Evaluation | null): LaunchInfo {
  const s = ev?.sim?.launchInfo;
  if (s && Math.abs(s.x_world - t.launch.x) < 1e-3) return s;
  const [ax, ay] = t.launch.aim;
  return {
    x_world: t.launch.x, x_tile: t.launch.x / TILE, aim: t.launch.aim,
    angle_deg: (Math.atan2(ay, ax) * 180) / Math.PI, order: t.launch.order ?? t.launchExact?.order ?? [],
  };
}

export function LaunchPanel({ ev, canReset = false }: { ev: Evaluation | null; canReset?: boolean }) {
  const t = tuned.value;
  if (!t) return null;
  const li = launchInfoOf(t, ev);
  const tw = town.value;
  const mines = goldMineStaff(tw, planned.value, t.staff ?? ev?.sim?.staff);
  return (
    <section class="panel" aria-labelledby="launch-h">
      <header class="panel-head"><h2 id="launch-h">Launch for this layout</h2></header>
      <p>Stand at <b>tile x {li.x_tile.toFixed(2)}</b> and aim <b>{li.angle_deg.toFixed(1)}°</b>.</p>
      {li.order.length ? <p>Workers in this order: {li.order.map((c) => charName(tw, c)).join(', ')}.</p> : null}
      {mines.length ? (
        <>
          <p>Gold Mine workers the score assumes (that character stays home from the harvest):</p>
          <ul class="launch-staff">{mines.map((m) => <li key={m.id}>{mineLine(m)}</li>)}</ul>
        </>
      ) : null}
      <p class="hint">The search found this layout with this launch and these workers, and the score assumes them. Moving
        buildings does not change the launch or who works where in your save: set them in the game when you next harvest.</p>
      {canReset ? <button type="button" class="btn btn-s" onClick={clearTunedLaunch}>Score at the save's launch instead</button> : null}
    </section>
  );
}
