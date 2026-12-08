import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import type { Evaluation } from '../engine';
import { Delta } from '../components/Delta';
import { Panel } from '../components/Plan';
import { AimPanel, aimLine, HarvestReplayView, NOW_LABEL, newLabel, ReplayLegend, townByAimOf } from '../components/Replay';
import { useAsync } from '../lib/useAsync';
import { Scene, SimWait, Stage } from '../components/Stage';
import { constructionLayout, wayBackFor, wayBackRecord, workerOrder, type WayBack } from '../lib/harvest';
import { evaluateOnce, harvestFor, type HarvestBundle } from '../lib/replay';
import { aimMode, commit, evaluation, go, layout, layoutFrom, map, planned, saveLayout, scaffold, scoreOpts, selected, simFps, town } from '../state';
import { overlays } from './Town';

const WAY_BACK = 'constructionWayBack';

export function Harvest() {
  const t = town.value!;
  const m = map.value!;
  const ev = evaluation.value;
  const order = useMemo(() => workerOrder(t, ev, m), [t, ev, m]);
  const names = new Map(t.chars.map((c) => [c.type, c.name]));
  const current = t.char_worker_order.filter((c) => names.has(c));

  const plan = useMemo(() => (ev ? constructionLayout(m, ev, layout.value, scaffold.value) : null), [ev, m]);
  const [planEv, setPlanEv] = useState<Evaluation | null>(null);
  useEffect(() => {
    if (!plan?.moves.length) { setPlanEv(null); return; }
    let live = true;
    evaluateOnce(plan.layout, [], scoreOpts(), t).then((e) => { if (live) setPlanEv(e); }).catch(() => { if (live) setPlanEv(null); });
    return () => { live = false; };
  }, [plan]);

  const about = useRef({ t, fps: simFps.value });
  // the harvest of the layout in the editor, and of the save when they differ
  const moved = (ev?.relations.moved.length ?? 0) > 0 || planned.value.length > 0;
  const [reps, setReps] = useState<{ now: HarvestBundle | null; save: HarvestBundle | null; error: string | null }>({ now: null, save: null, error: null });
  useEffect(() => {
    let live = true;
    const o = { ...scoreOpts(), aim: aimMode.value };
    // another save or frame rate: the harvests on show are not this one's (a layout edit keeps the last until the new one)
    const same = about.current.t === t && about.current.fps === simFps.value;
    about.current = { t, fps: simFps.value };
    setReps((r) => (same ? { ...r, error: null } : { now: null, save: null, error: null }));
    Promise.all([harvestFor(layout.value, planned.value, o, t), moved ? harvestFor(saveLayout(), [], { ...o, launch: undefined, staff: undefined, staffing: undefined, hutAim: undefined }, t) : Promise.resolve(null)])
      .then(([now, save]) => { if (live) setReps({ now, save, error: null }); })
      .catch((e) => { if (live) setReps({ now: null, save: null, error: (e as Error).message }); });
    return () => { live = false; };
  }, [layout.value, planned.value, planned.value.length ? aimMode.value : null, moved, simFps.value, t]);

  // both aims in what the town makes (the aim view's scores are the search's totals, penalties taken off)
  const townNow = useAsync(() => (reps.now ? townByAimOf(reps.now.aim, layout.value, planned.value, scoreOpts(), t) : null), [reps.now]);
  const townSave = useAsync(() => (reps.save ? townByAimOf(reps.save.aim, saveLayout(), [], { ...scoreOpts(), launch: undefined, staff: undefined, staffing: undefined, hutAim: undefined }, t) : null), [reps.save]);

  const stored = localStorage.getItem(WAY_BACK);
  let rec: WayBack | null = null;
  try { rec = stored ? JSON.parse(stored) : null; } catch { rec = null; }
  // offered only on this town's save written after the construction harvest (it is kept for that town otherwise)
  const wayBack = wayBackFor(rec, m.buildings);

  const useIt = () => {
    if (!plan) return;
    localStorage.setItem(WAY_BACK, JSON.stringify(wayBackRecord(plan.moves, m.buildings)));
    commit(plan.layout);
    go('apply');
  };
  const putBack = () => {
    if (!wayBack || !rec) return;
    commit({ ...layout.value, ...wayBack });
    localStorage.removeItem(WAY_BACK);
    go('apply');
  };

  const buildings = ev?.buildings ?? m.buildings;
  const line = reps.now ? aimLine(reps.now.replay, reps.now.aim) : null;

  return (
    <div class="harvest-view">
      <h1 class="visually-hidden">Harvest</h1>
      <div class="workspace">
        <Stage label="A harvest of your layout" foot={<ReplayLegend />}>
          {reps.error ? <p class="error">{reps.error}</p> : reps.now ? (
            <HarvestReplayView map={m} overlays={overlays.value} gain={reps.save ? ev : null} sides={[
              ...(reps.save ? [{ key: 'save', label: NOW_LABEL, rep: reps.save.replay, buildings: m.buildings }] : []),
              { key: 'now', label: reps.save ? newLabel(layoutFrom.value) : 'Your town', rep: reps.now.replay, buildings },
            ]} />
          ) : <SimWait map={m} buildings={buildings} overlays={{ ...overlays.value, reach: false, aura: false }} label="Your town" text="Simulating a harvest…" />}
        </Stage>
        <aside class="side">
          <Panel title="Aim">
            <AimPanel aim={reps.now?.aim} compare={reps.save?.aim} town={townNow.value} compareTown={townSave.value} />
            {townNow.error || townSave.error ? <p class="error">{townNow.error ?? townSave.error}</p> : null}
            {line && reps.now ? (
              <div class="mini-map">
                <Scene map={m} buildings={buildings} overlays={{ ...overlays.value, reach: false, aura: false, covered: false, launch: false }}
                  layers={{ aim: line, launchX: reps.now.replay.launchX }} compact forceMap label="The aim preview line" />
              </div>
            ) : null}
          </Panel>
          <Panel title="Worker order for the next harvest">
            <p>Before a harvest, press <kbd>E</kbd> in the game to reorder the workers. Suggested order, first to last:</p>
            <ol class="order">
              {order.rows.map((r) => (
                <li key={r.type}>
                  <span class="order-name">{r.name}</span>
                  <span class="muted">{r.upgrades.join(', ') || 'no harvest upgrade'}</span>
                  <span class="order-why">{r.reason}</span>
                </li>
              ))}
            </ol>
            <p class="hint">
              Now in the save: {current.map((c) => names.get(c)).join(', ')}. The launch meets {order.met.length ? order.met.map((r, i) => r.slice(1).toLowerCase() + (i === 0 ? ' first' : '')).join(', then ') : 'no resource tile'},
              going by distance from the launch spot{ev?.relations.rays[0] ? `; it first hits ${ev.buildings.find((b) => b.id === ev.relations.rays[0].hit)?.name ?? 'the edge'}` : ''}.
            </p>
          </Panel>
        </aside>
      </div>

      <Panel title="Construction harvest" class="construction">
        <p>Scaffolds and upgrades only get built when workers bounce on them. If some sit where no worker reaches, move them next to the launch lane for one harvest, then move them back. Moving buildings is free in the game.</p>
        {wayBack ? (
          <div class="callout">
            <p><b>After your construction harvest:</b> load the new save, then put the {rec!.ids.length} buildings back where they stood.</p>
            <button type="button" class="btn btn-primary" onClick={putBack}>Put them back</button>
          </div>
        ) : null}
        {plan && plan.moves.length ? (
          <div class="construction-grid">
            <ol class="amend-list">
              {plan.moves.map((x, i) => (
                <li key={x.id}><Delta n={i + 1} /> <span>{x.name}: {x.from.x},{x.from.y} to {x.to.x},{x.to.y}</span></li>
              ))}
            </ol>
            {planEv ? (
              <div class="mini-map">
                <Scene map={m} buildings={planEv.buildings} relations={planEv.relations} forceMap compact
                  layers={{ ghosts: plan.moves.map((x) => ({ id: x.id, cells: ev!.buildings.find((b) => b.id === x.id)?.cells ?? [], kind: 'was' as const })), focus: plan.moves.map((x) => x.id) }}
                  overlays={{ ...overlays.value, reach: false, aura: false, launch: true }} selected={selected.value} label="Construction harvest layout" />
              </div>
            ) : null}
            <div>
              <button type="button" class="btn btn-primary" onClick={useIt}>Use this for the next harvest</button>
              <p class="hint">This puts the layout in the editor and opens Apply. The page remembers where they stood, so you can put them back afterwards. The layout score drops for one harvest; that is expected.</p>
            </div>
          </div>
        ) : (
          <p class="muted">{ev ? 'Nothing to move: no scaffold or upgrade sits further from the launch lane than a free spot near it.' : 'Scoring…'}</p>
        )}
      </Panel>
    </div>
  );
}
