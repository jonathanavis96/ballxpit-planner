// Apply's "Move them by hand": the order of moves the game can follow from the save to the layout on these sheets
// (engine-rs order.rs, in a Web Worker with a time limit), one step at a time on the map (StepGuide).
import { useEffect, useMemo, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { Layout, MapInfo, MoveOrder } from '../engine';
import type { Helper } from '../helper/client';
import { savePositions } from '../lib/saveCheck';
import { groupSteps, stepReasons } from '../lib/steps';
import { overlays } from '../screens/Town';
import { StepGuide, StepList } from './Plan';
import { Stage } from './Stage';
import { launchInfoOf } from './Launch';
import { walkWarning } from '../lib/aimReach';
import { evaluation, tuned } from '../state';

export function HandSteps({ map, layout, helper }: { map: MapInfo; layout: Layout; helper: Helper | null }) {
  const [order, setOrder] = useState<{ for: Layout; value: MoveOrder } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState(0);
  useEffect(() => {
    const ac = new AbortController();
    setError(null);
    engine.moveOrder(layout, ac.signal).then((value) => { setOrder({ for: layout, value }); setActive(0); }).catch((e) => {
      if ((e as Error).name !== 'AbortError') setError((e as Error).message);
    });
    return () => ac.abort();
  }, [layout, map]);
  const seq = order && order.for === layout ? order.value : null;
  const steps = seq?.steps ?? [];
  const groups = useMemo(() => groupSteps(map, steps), [map, steps]);
  const reasons = useMemo(() => stepReasons(map, steps, groups), [map, steps, groups]);
  const check = useMemo(() => (helper ? () => savePositions(helper, map, layout) : null), [helper, map, layout]);
  // moved by hand, the save keeps its old launch: a tuned spot past the walkable x cannot be reached
  const t = tuned.value;
  const walk = t ? walkWarning(launchInfoOf(t, evaluation.value).x_world) : null;
  return (
    <section class="apply-hand" aria-labelledby="hand-h">
      <h2 id="hand-h">Or move them by hand</h2>
      {walk ? <p class="warn" role="note">{walk}</p> : null}
      <Stage label="Moves in the game, step by step">
        {error ? <p class="error pad" role="alert">{error}</p>
          : !seq ? <p class="muted pad">Working out the shortest order of moves…</p>
          : (
            <>
              {!seq.ok ? <p class="warn-bar" role="status">No order the game can follow was found in time: some of these moves overlap.</p> : null}
              {groups.length ? <StepList groups={groups} steps={steps} top={3} active={active} onPick={setActive} /> : null}
              {groups.length ? <StepGuide map={map} base={map.buildings} steps={steps} groups={groups} reasons={reasons} overlays={overlays.value}
                active={active} setActive={setActive} check={check} shortest={seq.shortest} /> : <p class="muted pad">Nothing moves.</p>}
            </>
          )}
      </Stage>
    </section>
  );
}
