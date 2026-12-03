import type { ComponentChildren } from 'preact';
import { useEffect, useRef, useState } from 'preact/hooks';
import type { BuildingView } from '../engine';
import type { Layers } from '../lib/scene';
import { helper, helperStatus, reducedMotion, view } from '../state';
import { gameModels, loadGameModels, useGameModels } from '../lib/gameModels';
import { MapView, type SceneProps } from './MapView';
import { UIIcon } from './Icon';
import { LiveButton, LivePanel, liveOpen } from './LiveView';
import type { SceneHandle } from './three/scene3d';

/** The 3D view: three.js loads the first time it is opened (its own chunk). */
export function Town3D(p: SceneProps & { compare?: { buildings: BuildingView[]; layers?: Layers; split: number } | null }) {
  const host = useRef<HTMLDivElement>(null);
  const handle = useRef<SceneHandle | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'failed'>('loading');
  const sel = useRef(p.onSelect);
  sel.current = p.onSelect;
  const [count, setCount] = useState<{ game: number; all: number } | null>(null);
  const [env, setEnv] = useState<string>('');

  useEffect(() => {
    let live = true;
    import('./three/scene3d').then((m) => {
      if (!live || !host.current) return;
      try {
        handle.current = m.createScene(host.current, (id) => sel.current?.(id));
        setState('ready');
      } catch {
        setState('failed');
      }
    }).catch(() => setState('failed'));
    return () => { live = false; handle.current?.dispose(); handle.current = null; };
  }, []);

  // the game's own models when the helper serves them from the player's install (lib/gameModels.ts)
  useEffect(() => { loadGameModels(); }, [helper.value, helperStatus.value ? 1 : 0]);
  const src = useGameModels.value ? gameModels.value : null;
  useEffect(() => {
    handle.current?.setModels(src);
    if (!src) { setCount(null); setEnv(''); return; }
    const t = setInterval(() => {
      const c = handle.current?.modelCount(); if (c) setCount(c);
      setEnv(handle.current?.groundKind() ?? '');
    }, 1000);
    return () => clearInterval(t);
  }, [state, src]);

  // only when what it draws changed: a parent re-rendering for other reasons (the live search stats) rebuilt the
  // scene's overlays on every render, which kept the page busy for longer than the search itself
  const focusKey = p.layers?.focus?.join(',') ?? '';
  useEffect(() => {
    handle.current?.update({ map: p.map, buildings: p.buildings, layers: p.layers, selected: p.selected, compare: p.compare, reducedMotion: reducedMotion.value });
  }, [state, p.map, p.buildings, p.layers && Object.keys(p.layers).length === 1 && p.layers.focus ? focusKey : p.layers, p.selected,
    p.compare?.buildings, p.compare?.layers, p.compare?.split, reducedMotion.value]);

  return (
    <div class="town3d" data-env={env || undefined} role="img" aria-label={`${p.label} (3D model; the Map view has the same buildings and is keyboard friendly)`}>
      <div class="town3d-host" ref={host} />
      {state === 'loading' ? <p class="town3d-note">Building the 3D model…</p> : null}
      {state === 'failed' ? <p class="town3d-note">This browser could not start 3D (WebGL). The Map view shows the same town.</p> : null}
      {state === 'ready' ? (
        <div class="town3d-tools">
          <span class="hint">Drag to turn, scroll or pinch to zoom, right-drag to pan.</span>
          {gameModels.value ? (
            <button type="button" class={`btn btn-quiet btn-s game-look${useGameModels.value ? ' is-on' : ''}`} aria-pressed={useGameModels.value}
              title="The game's own building models, read by your helper from the game on your PC (nothing is uploaded)"
              onClick={() => { useGameModels.value = !useGameModels.value; }}>
              {useGameModels.value ? `Game models${count && count.game < count.all ? ` ${count.game}/${count.all}` : ''}` : 'Our models'}
            </button>
          ) : null}
          <button type="button" class="btn btn-quiet btn-s" onClick={() => handle.current?.resetView()}>Reset view</button>
        </div>
      ) : null}
    </div>
  );
}

/** Map or 3D, by the shared view setting. */
export function Scene(p: SceneProps & { compare?: { buildings: BuildingView[]; layers?: Layers; split: number } | null; forceMap?: boolean }) {
  if (view.value === '3d' && !p.forceMap) return <Town3D {...p} />;
  return <MapView {...p} />;
}

/** While a harvest is simulated: the town itself, dimmed, with a working chip over it (never an empty box). */
export function SimWait({ text, ...p }: SceneProps & { text: string }) {
  return (
    <div class="sim-wait">
      <div class="sim-wait-scene" aria-hidden="true"><Scene {...p} forceMap /></div>
      <p class="sim-chip" role="status"><span class="buy-dig" aria-hidden="true"><i /><i /><i /></span>{text}</p>
    </div>
  );
}

export function ViewToggle() {
  return (
    <div class="seg view-toggle" role="radiogroup" aria-label="How to show the town">
      <button type="button" role="radio" aria-checked={view.value === 'map'} class={view.value === 'map' ? 'is-on' : ''} onClick={() => { view.value = 'map'; }}>
        <UIIcon name="map" /> Map
      </button>
      <button type="button" role="radio" aria-checked={view.value === '3d'} class={view.value === '3d' ? 'is-on' : ''} onClick={() => { view.value = '3d'; }}>
        <UIIcon name="cube" /> 3D
      </button>
    </div>
  );
}

/** The framed stage every town sheet uses: a toolbar row, then the scene, then whatever goes under it. */
export function Stage({ tools, children, foot, label }: { tools?: ComponentChildren; children: ComponentChildren; foot?: ComponentChildren; label: string }) {
  return (
    <section class="stage" aria-label={label}>
      <div class="stage-bar">
        <ViewToggle />
        <LiveButton />
        <div class="stage-tools">{tools}</div>
      </div>
      <div class="stage-body">{children}{liveOpen.value ? <LivePanel /> : null}</div>
      {foot ? <div class="stage-foot">{foot}</div> : null}
    </section>
  );
}
