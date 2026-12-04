// The launch a layout is meant to be harvested from, when a search proposal tuned it (state.tuned): where to stand,
// the aim, the worker order and who works each Gold Mine. The save writer moves buildings only, so this is the part
// the player sets by hand.
import type { ComponentChildren } from 'preact';
import type { Evaluation, LaunchInfo } from '../engine';
import { charName, goldMineStaff, mineLine } from '../lib/staff';
import { mapX, outOfReach } from '../lib/aimReach';
import { AimDial } from './AimDial';
import { BuildingIcon } from './Icon';
import { Portrait } from './Portrait';
import { planned, playMode, town, tuned, clearTunedLaunch, type TunedLaunch } from '../state';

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

export function LaunchPanel({ ev, launch, canReset = false, children }: { ev: Evaluation | null; canReset?: boolean;
  /** the launch drawn some other way than the dial (the map's aim view) */
  children?: ComponentChildren;
  /** a result's launch, before it is the editor's */
  launch?: TunedLaunch }) {
  const t = launch ?? tuned.value;
  if (!t) return null;
  const li = launchInfoOf(t, ev);
  const tw = town.value;
  const cannot = playMode.value === 'auto' ? null : outOfReach(li.x_world, li.angle_deg);
  const mines = goldMineStaff(tw, planned.value, t.staff ?? ev?.sim?.staff);
  return (
    <section class="panel" aria-labelledby="launch-h">
      <header class="panel-head"><h2 id="launch-h">Launch for this layout</h2></header>
      {children ?? (
      <div class="launch-visual">
        <AimDial deg={li.angle_deg} />
        <span class="launch-x">x <b>{mapX(li.x_tile).toFixed(2)}</b></span>
      </div>
      )}
      {cannot ? <p class="warn" role="note">{cannot}</p> : null}
      {li.order.length ? (
        <ol class="launch-crew" aria-label="Workers, in launch order">
          {li.order.map((c, i) => <li key={c} title={`${i + 1}. ${charName(tw, c)}`}><span class="crew-no">{i + 1}</span><Portrait type={c} size={30} /><span class="crew-name">{charName(tw, c)}</span></li>)}
        </ol>
      ) : null}
      {mines.length ? <ul class="launch-staff">{mines.map((m) => <li key={m.id}><BuildingIcon type="kGoldMine" size={18} /> {mineLine(m)}</li>)}</ul> : null}
      {canReset ? <button type="button" class="btn btn-s" onClick={clearTunedLaunch}>Score at the save's launch instead</button> : null}
    </section>
  );
}
