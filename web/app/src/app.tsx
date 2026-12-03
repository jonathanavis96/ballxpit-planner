import { useEffect } from 'preact/hooks';
import { engine } from './engine';
import { searchEngine } from './engine/flags';
import { canRedo, canUndo, demo, engineRan, go, helperStatus, map, playMode, redo, route, ROUTES, simHelper, town, undo } from './state';
import { DemoTour } from './components/DemoTour';
import { Start } from './screens/Start';
import { TownScreen } from './screens/Town';
import { Optimise } from './screens/Optimise';
import { Apply } from './screens/Apply';
import { Upgrades } from './screens/Upgrades';
import { Characters } from './screens/Characters';
import { Harvest } from './screens/Harvest';
import { Glyph, UIIcon } from './components/Icon';
import { AUTHOR_URL, HOST_URL, SOURCE_URL } from './lib/links';
import { CrtToggle } from './components/CrtToggle';

const ROUTE_ICON: Record<string, string> = {
  town: 'map', optimise: 'bolt', apply: 'download', upgrades: 'steps', characters: 'info', harvest: 'harvest',
};

/** The engine in a few words: the one that ran the last search, else the one that will. */
function engineLabel(): string {
  if (engine.name.startsWith('Python')) return 'Python adapter';
  const ran = engineRan.value ?? (searchEngine() === 'rust' ? 'rust' : 'ts');
  return ran === 'rust' ? 'Rust (WebAssembly)' : 'TypeScript';
}

export function App() {
  const r = route.value;
  const loaded = !!map.value;
  const screen = !loaded || r === 'start' ? 'start' : r;

  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t.closest('input, textarea, select')) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) { if (canUndo.value) undo(); e.preventDefault(); }
      if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === 'y' || (e.shiftKey && e.key.toLowerCase() === 'z'))) { if (canRedo.value) redo(); e.preventDefault(); }
    };
    addEventListener('keydown', k);
    return () => removeEventListener('keydown', k);
  }, []);

  const t = town.value;
  return (
    <div class="shell">
      <a class="skip" href="#main">Skip to the sheet</a>
      {/* Before a save is loaded the start page has no sheets to list: the wordmark and the CRT switch sit in its hero. */}
      {loaded ? <header class="masthead">
        <a class="wordmark" href="#/start" aria-label="BALL x PIT Planner, fan made: start">
          <Glyph name="ball" size={26} />
          <span class="wm-text">
            <span class="wm-main">BALL x PIT Planner</span>
            <span class="wm-sub">fan made</span>
          </span>
        </a>
        {loaded ? (
          <nav class="sheets" aria-label="Sheets">
            {ROUTES.map((x) => (
              <a key={x.id} href={`#/${x.id}`} class={screen === x.id ? 'sheet is-current' : 'sheet'} aria-current={screen === x.id ? 'page' : undefined}>
                <UIIcon name={ROUTE_ICON[x.id]} size={18} /><span class="sheet-label">{x.label}</span>
              </a>
            ))}
          </nav>
        ) : null}
        <div class="mast-tools">
          {t ? (
            <button type="button" class="save-chip" onClick={() => go('start')} title="Load another save, or switch between Manual and Fully automated">
              <span>{demo.value ? 'Sample town' : 'Your town'}</span><span class="dot" /><span>Day {t.cur_day}</span><span class="dot" />
              <span class={helperStatus.value ? 'is-on' : ''}>{helperStatus.value ? (simHelper.value ? 'Simulated helper' : 'Helper on') : playMode.value === 'auto' ? 'Helper off' : 'Manual'}</span>
            </button>
          ) : null}
          <CrtToggle />
        </div>
      </header> : null}
      {loaded ? <DemoTour /> : null}

      <main class={`screen screen-${screen}`} id="main">
        {screen === 'start' && <Start />}
        {screen === 'town' && <TownScreen />}
        {screen === 'optimise' && <Optimise />}
        {screen === 'apply' && <Apply />}
        {screen === 'upgrades' && <Upgrades />}
        {screen === 'characters' && <Characters />}
        {screen === 'harvest' && <Harvest />}
      </main>

      <footer class="colophon">
        <p title="Every icon and picture here is drawn for this site; only with your helper connected do character pictures come from your own copy of the game.">Unofficial fan tool. Not affiliated with the developers of BALL x PIT.</p>
        <p>Nothing is uploaded. Engine: {engineLabel()}. <a href={SOURCE_URL} rel="noopener">Source code</a></p>
        <p class="colophon-credit">Made by <a href={AUTHOR_URL} rel="noopener">Jonathan Avis</a>. Hosted by <a href={HOST_URL} rel="noopener">alldonesites.com</a></p>
      </footer>
    </div>
  );
}
