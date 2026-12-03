import type { ComponentChildren } from 'preact';
import { useEffect, useRef, useState } from 'preact/hooks';
import type { BuildingView } from '../engine';
import type { Layers } from '../lib/scene';
import { artHelper, demo, go, helper, helperStatus, reducedMotion, refreshHelper, view } from '../state';
import { gameArt, gameModels, gameModelsReason, loadGameModels, prefetchTown, retryGameModels, useGameModels } from '../lib/gameModels';
import { MapView, type SceneProps } from './MapView';
import { UIIcon } from './Icon';
import { LiveButton, LivePanel, liveOpen } from './LiveView';
import type { ArtProgress, SceneHandle } from './three/scene3d';

/** How long the 3D view waits for the game's art before it shows the town with what has arrived (ms). */
const VEIL_MS = 12_000;

/** The 3D view: three.js loads the first time it is opened (its own chunk). */
export function Town3D(p: SceneProps & { compare?: { buildings: BuildingView[]; layers?: Layers; split: number } | null }) {
  const host = useRef<HTMLDivElement>(null);
  const handle = useRef<SceneHandle | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'failed'>('loading');
  const sel = useRef(p.onSelect);
  sel.current = p.onSelect;
  const [art, setArt] = useState<ArtProgress | null>(null);
  const [waited, setWaited] = useState(false);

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
  useEffect(() => { loadGameModels(); }, [artHelper.value]);
  // a helper that did not answer when the page opened (or was started since) is asked again when the 3D view opens and
  // when the player comes back to the page: nothing else on this screen would notice it
  useEffect(() => {
    const ask = () => { if (!document.hidden && helper.value && !helperStatus.value && !demo.value) void refreshHelper(); };
    ask();
    window.addEventListener('focus', ask);
    return () => window.removeEventListener('focus', ask);
  }, []);
  const want = useGameModels.value;
  const src = want ? gameModels.value : null;
  useEffect(() => {
    handle.current?.setModels(src);
    if (!src) { setArt(null); return; }
    let last = '';
    const look = () => {
      const a = handle.current?.artProgress() ?? null, k = JSON.stringify(a);
      if (k !== last) { last = k; setArt(a); }         // a render only when something has come
      return !!a?.done;
    };
    look();
    const t = setInterval(() => { if (look()) clearInterval(t); }, 300);
    return () => clearInterval(t);
  }, [state, src, p.buildings]);
  // the first seconds: the town is held back until it has the game's look, instead of showing the planner's blocks first
  const pending = want && (gameArt.value === 'asking' || (gameArt.value === 'ready' && !art?.done));
  useEffect(() => {
    if (state !== 'ready') return;
    const t = setTimeout(() => setWaited(true), VEIL_MS);
    return () => clearTimeout(t);
  }, [state]);
  // once only: later changes (an edit, another level) never hide the town again
  const veil = state === 'ready' && pending && !waited;
  useEffect(() => { if (state === 'ready' && !pending) setWaited(true); }, [state, pending]);

  // only when what it draws changed: a parent re-rendering for other reasons (the live search stats) rebuilt the
  // scene's overlays on every render, which kept the page busy for longer than the search itself
  const focusKey = p.layers?.focus?.join(',') ?? '';
  useEffect(() => {
    handle.current?.update({ map: p.map, buildings: p.buildings, layers: p.layers, selected: p.selected, compare: p.compare, reducedMotion: reducedMotion.value });
  }, [state, p.map, p.buildings, p.layers && Object.keys(p.layers).length === 1 && p.layers.focus ? focusKey : p.layers, p.selected,
    p.compare?.buildings, p.compare?.layers, p.compare?.split, reducedMotion.value]);

  return (
    <div class="town3d" data-env={art?.ground || undefined} data-art={want ? (pending ? 'loading' : gameArt.value) : 'off'}>
      <div class="town3d-host" ref={host} role="img" aria-label={`${p.label} (3D model; the Map view has the same buildings and is keyboard friendly)`} />
      {state === 'loading' ? <p class="town3d-note">Building the 3D model…</p> : null}
      {state === 'failed' ? <p class="town3d-note">This browser could not start 3D (WebGL). The Map view shows the same town.</p> : null}
      {veil ? (
        <p class="town3d-note town3d-veil" role="status">
          <span class="buy-dig" aria-hidden="true"><i /><i /><i /></span>
          <span>Reading your town's look from the game on your PC…</span>
          <span class="town3d-count" aria-hidden="true">{art && art.all ? `${art.settled} of ${art.all} buildings` : ' '}</span>
        </p>
      ) : null}
      {state === 'ready' && !veil ? (
        <div class="town3d-tools">
          <span class="hint town3d-drag">Drag to turn, scroll or pinch to zoom, right-drag to pan.</span>
          <ArtChip art={art} />
          <button type="button" class="btn btn-quiet btn-s" onClick={() => handle.current?.resetView()}>Reset view</button>
        </div>
      ) : null}
    </div>
  );
}

/** Which art the 3D view draws, why, and the way to the other one. */
function ArtChip({ art }: { art: ArtProgress | null }) {
  const want = useGameModels.value;
  const kind = gameArt.value;
  const swap = (
    <button type="button" class="btn btn-quiet btn-s" onClick={() => { useGameModels.value = !want; }}>
      {want ? 'Show planner art' : 'Show game art'}
    </button>
  );
  if (kind === 'ready' && want) {
    const loading = !art?.done;
    const part = art && (art.game < art.all || art.ground !== 'game');
    const text = loading ? 'Loading game art' : !part ? 'Game art from your install'
      : [art.game < art.all ? `Game art for ${art.game} of ${art.all} buildings` : 'Game art from your install', art.ground === 'game' ? '' : 'planner ground'].filter(Boolean).join(', ');
    return (
      <>
        <span class="hint art-chip is-game" role="status" title="The game's own models and textures, read by your helper from the game on your PC. Nothing is uploaded.">
          <UIIcon name={loading ? 'layers' : 'check'} size={12} />
          {text}{loading && art ? <span aria-hidden="true">{art.settled}/{art.all}</span> : null}
        </span>
        {swap}
      </>
    );
  }
  if (kind === 'ready') return <><span class="hint art-chip">Planner art</span>{swap}</>;
  if (kind === 'asking') return <span class="hint art-chip" role="status"><UIIcon name="layers" size={12} />Asking your helper for the game art…</span>;
  if (kind === 'missing') {
    return (
      <>
        <span class="hint art-chip is-warn" role="status" title={gameModelsReason.value ?? undefined}>Planner art. Game art: {gameModelsReason.value}</span>
        <button type="button" class="btn btn-quiet btn-s" onClick={retryGameModels}>Try again</button>
      </>
    );
  }
  if (demo.value) return <span class="hint art-chip">Planner art</span>;
  return (
    <>
      <span class="hint art-chip">Planner art. With the helper you see the game's own.</span>
      <button type="button" class="btn btn-quiet btn-s" onClick={() => go('start')}>{helper.value ? 'Connect the helper' : 'Get the helper'}</button>
    </>
  );
}

/** Map or 3D, by the shared view setting. */
export function Scene(p: SceneProps & { compare?: { buildings: BuildingView[]; layers?: Layers; split: number } | null; forceMap?: boolean }) {
  // the map is open: the helper reads the 3D view's art from the game meanwhile, so that view opens in the game's look.
  // Only a helper on the game's own PC: the two-PC setup reads the files over the network, when the 3D view asks.
  const buildings = useRef(p.buildings);
  buildings.current = p.buildings;
  const local = helperStatus.value?.mode === 'local' || helperStatus.value?.mode === 'fake';
  const src = gameModels.value;
  useEffect(() => {
    if (view.value === '3d' || !local || !useGameModels.value) return;
    let live = true;
    const t = setTimeout(() => {
      loadGameModels();
      if (src) void prefetchTown(src, buildings.current, () => live).then(() => { if (live) void import('./three/scene3d').catch(() => undefined); });
    }, 1500);
    return () => { live = false; clearTimeout(t); };
  }, [local, src, view.value, useGameModels.value]);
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
