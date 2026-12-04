// Apply without the helper: the launch as the map's aim view draws it (where to stand, the aim line and cone, where to
// put the cursor), with the workers under it.
import { aimGuide, harvestFor } from '../lib/replay';
import { useAsync } from '../lib/useAsync';
import { aimMode, evaluation, layout, map, planned, scaffold, scoreOpts, scoring, simFps, town, tuned } from '../state';
import { overlays } from '../screens/Town';
import { LaunchPanel } from './Launch';
import { GuideLegend } from './Replay';
import { Scene } from './Stage';

export function AimView() {
  const m = map.value!;
  const ev = evaluation.value;
  const bundle = useAsync(() => harvestFor(layout.value, planned.value, { ...scoreOpts(), aim: aimMode.value }, town.value),
    [layout.value, planned.value, tuned.value, scaffold.value, scoring.value, simFps.value, town.value], true);
  const guide = bundle.value ? aimGuide(bundle.value) : null;
  const picture = guide ? (
    <div class="aim-view">
      <Scene map={m} buildings={ev?.buildings ?? m.buildings} forceMap
        overlays={{ ...overlays.value, reach: false, aura: false, covered: false, launch: false }}
        layers={{ guide, focus: guide.hitId != null ? [guide.hitId] : [], launchX: null }}
        label={`Stand at x ${guide.stand[0].toFixed(2)} and aim ${guide.angleDeg.toFixed(1)} degrees; the line first touches ${guide.target}.`} />
      <GuideLegend />
    </div>
  ) : <p class={bundle.error ? 'error' : 'muted'}>{bundle.error ?? 'Working out the aim…'}</p>;
  if (tuned.value) return <LaunchPanel ev={ev}>{picture}</LaunchPanel>;
  return <section class="panel" aria-labelledby="launch-h"><header class="panel-head"><h2 id="launch-h">Launch for this layout</h2></header>{picture}</section>;
}
