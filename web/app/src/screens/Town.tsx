import { signal } from '@preact/signals';
import { useEffect, useMemo, useState } from 'preact/hooks';
import { engine } from '../engine';
import type { Evaluation, Layout, Rot } from '../engine';
import { BuildingCard, type Overlays } from '../components/MapView';
import { MetricTable, ScoreBlock, ScoringPanel } from '../components/Score';
import { Legend } from '../components/Legend';
import { Delta } from '../components/Delta';
import { LaunchPanel } from '../components/Launch';
import { turnedPos } from '../lib/placement';
import { Scene, Stage } from '../components/Stage';
import { UIIcon } from '../components/Icon';
import { AimGuideSteps, GuideLegend } from '../components/Replay';
import { aimGuide, harvestFor } from '../lib/replay';
import { useAsync } from '../lib/useAsync';
import {
  aimMode, canRedo, canUndo, commit, evalError, evaluation, layout, map, planned, redo, resetToSave, scoreOpts, selected, simFps, town, undo, view,
} from '../state';

export const overlays = signal<Overlays>({ reach: true, aura: true, launch: true, covered: true });
export const wholeMap = signal(false);
/** The aiming guide on the Town view (stand, aim, cursor target, first touch, window). */
export const showGuide = signal(true);

const OVERLAY_LABELS: [keyof Overlays, string][] = [
  ['reach', 'Workstation reach'], ['aura', 'Aura ranges'], ['launch', 'Launch line'], ['covered', 'Tiles no one reaches'],
];

export function OverlayToggles() {
  return (
    <details class="menu">
      <summary class="btn btn-s"><UIIcon name="layers" /> <span class="btn-text">Show</span><span class="btn-short" aria-hidden="true">Show</span></summary>
      <fieldset class="menu-pop">
        <legend class="visually-hidden">What to draw on the map</legend>
        {OVERLAY_LABELS.map(([k, label]) => (
          <label key={k} class="check">
            <input type="checkbox" checked={overlays.value[k]} onChange={(e) => { overlays.value = { ...overlays.value, [k]: (e.currentTarget as HTMLInputElement).checked }; }} />
            <span>{label}</span>
          </label>
        ))}
        <label class="check">
          <input type="checkbox" checked={wholeMap.value} onChange={(e) => { wholeMap.value = (e.currentTarget as HTMLInputElement).checked; }} />
          <span>Land you have not bought</span>
        </label>
      </fieldset>
    </details>
  );
}

export function TownScreen() {
  const m = map.value!;
  const ev = evaluation.value;
  const [dragEval, setDragEval] = useState<Evaluation | null>(null);
  const [dragLayout, setDragLayout] = useState<Layout | null>(null);

  useEffect(() => {
    if (!dragLayout) { setDragEval(null); return; }
    let live = true;
    const t = setTimeout(() => {
      engine.evaluate(dragLayout, planned.value, scoreOpts()).then((r) => { if (live) setDragEval(r); }).catch(() => undefined);
    }, 60);
    return () => { live = false; clearTimeout(t); };
  }, [dragLayout]);

  const buildings = ev?.buildings ?? m.buildings;
  const bundle = useAsync(() => (showGuide.value ? harvestFor(layout.value, planned.value, { ...scoreOpts(), aim: aimMode.value }, town.value) : null),
    [showGuide.value, layout.value, planned.value, aimMode.value, simFps.value], true);
  const guide = showGuide.value && bundle.value && !dragLayout ? aimGuide(bundle.value) : null;
  const sel = selected.value != null ? buildings.find((b) => b.id === selected.value) : undefined;

  const owned = useMemo(() => new Set(m.tiles.map(([x, y]) => `${x},${y}`)), [m]);
  const [turnNotice, setTurnNotice] = useState<string | null>(null);
  useEffect(() => { setTurnNotice(null); }, [selected.value]);
  const rotate = () => {
    if (!sel || sel.planned && !planned.value.some((p) => p.id === sel.id)) return;
    if (!m.defs[sel.type]?.fp[((sel.rot + 1) % 4) as Rot]) return;
    // the same check as dragging: owned land only, never over another building (planned ones included)
    const pos = turnedPos(sel, m.defs, buildings, owned);
    if (!pos) { setTurnNotice(`${sel.name} cannot turn here: it would cover another building or leave your land.`); return; }
    setTurnNotice(null);
    move(sel.id, pos);
  };
  const move = (id: number, pos: { x: number; y: number; rot: Rot }) => {
    const pl = planned.value.find((p) => p.id === id);
    if (pl) commit(layout.value, planned.value.map((p) => (p.id === id ? { ...p, ...pos } : p)));
    else commit({ ...layout.value, [id]: pos });
  };

  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).closest('input, textarea, select')) return;
      if ((e.key === 'r' || e.key === 'R') && !e.ctrlKey && !e.metaKey) rotate();
      if (e.key === 'Escape') selected.value = null;
    };
    addEventListener('keydown', k);
    return () => removeEventListener('keydown', k);
  });

  const inRange = (id: number) => {
    const r = ev?.relations.ranges.find((q) => q.id === id);
    if (!r?.reach.length) return null;
    const names = new Map<string, number>();
    r.reach.forEach((i) => { const n = buildings.find((b) => b.id === i)?.name; if (n) names.set(n, (names.get(n) ?? 0) + 1); });
    return [...names].map(([n, c]) => (c > 1 ? `${n} ×${c}` : n)).join(', ');
  };
  const moved = ev?.relations.moved ?? [];
  const was = moved.map((id) => m.buildings.find((b) => b.id === id)).filter(Boolean).map((b) => ({ id: b!.id, cells: b!.cells, kind: 'was' as const }));

  const tools = (
    <>
      <div class="btn-group" role="toolbar" aria-label="Edit the layout">
        <button type="button" class="btn btn-s" disabled={!canUndo.value} onClick={undo} aria-keyshortcuts="Control+Z"><UIIcon name="undo" /> <span class="btn-text">Undo</span><span class="btn-short" aria-hidden="true">Undo</span></button>
        <button type="button" class="btn btn-s" disabled={!canRedo.value} onClick={redo} aria-keyshortcuts="Control+Y"><UIIcon name="redo" /> <span class="btn-text">Redo</span><span class="btn-short" aria-hidden="true">Redo</span></button>
        <button type="button" class="btn btn-s" disabled={!sel} onClick={rotate} aria-keyshortcuts="R"><UIIcon name="turn" /> <span class="btn-text">Turn</span><span class="btn-short" aria-hidden="true">Turn</span></button>
        <button type="button" class="btn btn-s" disabled={!moved.length && !planned.value.length} onClick={resetToSave}><UIIcon name="reset" /> <span class="btn-text">Back to the save</span><span class="btn-short" aria-hidden="true">Back</span></button>
      </div>
      <button type="button" class={`btn btn-s${showGuide.value ? ' is-on' : ''}`} aria-pressed={showGuide.value} onClick={() => { showGuide.value = !showGuide.value; }}>
        <UIIcon name="target" /> <span class="btn-text">Aim guide</span><span class="btn-short" aria-hidden="true">Aim</span>
      </button>
      <OverlayToggles />
    </>
  );

  return (
    <div class="workspace">
      <Stage label="Your town" tools={tools}
        foot={<><Legend />{guide ? <GuideLegend /> : null}{turnNotice ? <p class="error" role="status">{turnNotice}</p> : null}{view.value === 'map'
          ? <p class="hint">Drag a building to move it, or select it and use the arrow keys; R turns it. A red edge means it can't go there, and dropping it there puts it back.</p>
          : <p class="hint">The 3D model shows the same town and selection. Switch to Map to move buildings.</p>}</>}>
        <Scene map={m} buildings={buildings} relations={ev?.relations} overlays={overlays.value} whole={wholeMap.value}
          layers={{ ghosts: was, guide, focus: guide?.hitId != null ? [guide.hitId] : [] }} selected={selected.value} onSelect={(id) => { selected.value = id; }}
          onMove={move} layout={layout.value} onDragPreview={setDragLayout} label="Town map. Tab to a building; the arrow keys move it, R turns it." />
      </Stage>

      <aside class="side" aria-label="Score and details">
        <ScoreBlock ev={ev} drag={dragEval} />
        {evalError.value ? <p class="error" role="alert">{evalError.value}</p> : null}
        {ev && !ev.valid ? <div class="error" role="alert"><b>This layout breaks a rule:</b><ul>{ev.relations.problems.slice(0, 5).map((p) => <li key={p}>{p}</li>)}</ul></div> : null}
        {showGuide.value ? (
          <section class="panel" aria-labelledby="aimg-h">
            <header class="panel-head"><h2 id="aimg-h">How to aim this layout</h2><span class="count">{aimMode.value === 'human' ? 'by hand' : 'helper'}</span></header>
            {guide ? <AimGuideSteps g={guide} map={m} /> : <p class={bundle.error ? 'error' : 'muted'}>{bundle.error ?? (dragLayout ? 'Drop the building to update the aim.' : 'Working out the aim…')}</p>}
          </section>
        ) : null}
        <section class="panel" aria-labelledby="sel-h">
          <header class="panel-head"><h2 id="sel-h">Selected</h2></header>
          {sel ? <BuildingCard b={sel} inRange={inRange(sel.id)} /> : <p class="muted">Click a building, or Tab to it, to read its card here.</p>}
        </section>
        <LaunchPanel ev={ev} canReset />
        <Amendments />
        <details class="panel fold">
          <summary class="panel-head"><h2>What the score counts</h2></summary>
          <MetricTable ev={ev} />
        </details>
        <ScoringPanel />
      </aside>
    </div>
  );
}

export function Amendments() {
  const ev = evaluation.value;
  const m = map.value!;
  const moved = [...(ev?.relations.moved ?? [])].sort((a, b) => a - b);
  if (!moved.length) return null;
  const base = new Map(m.buildings.map((b) => [b.id, b]));
  const now = new Map((ev?.buildings ?? []).map((b) => [b.id, b]));
  return (
    <section class="panel" aria-labelledby="am-h">
      <header class="panel-head"><h2 id="am-h">Moved from the save</h2><span class="count">{moved.length}</span></header>
      <ol class="amend-list">
        {moved.map((id, i) => {
          const a = base.get(id), b = now.get(id);
          return (
            <li key={id}>
              <button type="button" class="linkish" onClick={() => { selected.value = id; }}>
                <Delta n={i + 1} /> <span>{b?.name}: {a?.x},{a?.y} to {b?.x},{b?.y}{a && b && a.rot !== b.rot ? `, turned ${((b.rot - a.rot + 4) % 4) * 90}°` : ''}</span>
              </button>
            </li>
          );
        })}
      </ol>
      <p class="hint">Optimise plays these as steps you can follow in the game.</p>
    </section>
  );
}
