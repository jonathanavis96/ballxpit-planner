import { useEffect, useState } from 'preact/hooks';
import { engineName } from './engine';
import { autoNote, canRedo, canUndo, closeHelperNews, demo, go, helperJob, helperNews, helperStatus, loading, map, playMode, redo, route, ROUTES, simHelper, town, undo } from './state';
import { Start } from './screens/Start';
import { lazyScreen } from './lib/lazyScreen';
import { Glyph, UIIcon } from './components/Icon';
import { AUTHOR_URL, GA4_ID, HOST_URL, SOURCE_URL } from './lib/links';
import { CrtToggle } from './components/CrtToggle';
import { GameControls } from './components/GameControls';
import { LiveFloat } from './components/LiveView';
import { reloadForNewSite, siteStale } from './lib/siteVersion';

// every sheet but the start page, and the demo's walk-through, in chunks of their own (lib/lazyScreen)
const DemoTour = lazyScreen(() => import('./components/DemoTour'), (m) => m.DemoTour, { quiet: true });
const TownScreen = lazyScreen(() => import('./screens/Town'), (m) => m.TownScreen);
const Optimise = lazyScreen(() => import('./screens/Optimise'), (m) => m.Optimise);
const Apply = lazyScreen(() => import('./screens/Apply'), (m) => m.Apply);
const Upgrades = lazyScreen(() => import('./screens/Upgrades'), (m) => m.Upgrades);
const Characters = lazyScreen(() => import('./screens/Characters'), (m) => m.Characters);
const Harvest = lazyScreen(() => import('./screens/Harvest'), (m) => m.Harvest);
const preloadScreens = () => {
  for (const s of [TownScreen, DemoTour, Optimise, Harvest, Apply, Upgrades, Characters]) s.preload().catch(() => undefined);
};

const ROUTE_ICON: Record<string, string> = {
  town: 'map', optimise: 'bolt', apply: 'download', upgrades: 'steps', characters: 'info', harvest: 'harvest',
};

// The footer's privacy line: the anonymous counts (lib/usage, helper/usage.py) and, while GA4_ID is set, Google Analytics.
export const USAGE_LINE = 'We count visits, searches and harvests anonymously: a random id, never your name or your save.'
  + (GA4_ID ? ' Google Analytics also counts page views and clicks, with cookies, under Google\'s own privacy policy.' : '');

export function App() {
  const r = route.value;
  const loaded = !!map.value;
  const screen = !loaded || r === 'start' ? 'start' : r;

  // a save or the sample town is on its way (or here): fetch the sheets now, while the engine reads it
  const wanted = loading.value || loaded;
  useEffect(() => { if (wanted) preloadScreens(); }, [wanted]);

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

  // A page older than the site (lib/siteVersion): with a town loaded a bar offers the reload; with nothing loaded there is
  // nothing to lose, so the page reloads by itself, once a session (a reload the session already made shows the bar)
  const stale = siteStale.value;
  // (a helper job under way, with its question or its request, is something to lose: then the bar)
  const nothingToLose = !t && !loaded && !loading.value && !helperJob.value;
  const [noAutoReload, setNoAutoReload] = useState(false);
  useEffect(() => { if (stale && nothingToLose && !reloadForNewSite()) setNoAutoReload(true); }, [stale, nothingToLose]);
  return (
    <div class="shell">
      <a class="skip" href="#main">Skip to the sheet</a>
      {stale && (!nothingToLose || noAutoReload) ? (
        <p class="helper-news site-stale" role="status">
          <span>This page is older than the site: a newer version went live while it was open. Reload to get it.</span>
          <button type="button" class="btn btn-s" onClick={() => location.reload()}>Reload</button>
        </p>
      ) : null}
      {/* One bar for every page, so the game controls keep their question, job and panel while a save loads. Before a save
          is loaded there are no sheets to list: the bar is one row of wordmark, CRT switch and game controls. */}
      <header class={loaded ? 'masthead' : 'masthead is-bare'}>
        <a class="wordmark" href="#/start" aria-label="BALL x PIT Planner: start">
          <Glyph name="ball" size={26} />
          <span class="wm-text">
            <span class="wm-main">BALL x PIT Planner</span>
          </span>
        </a>
        {loaded ? (
          <nav class="sheets" aria-label="Sheets">
            {ROUTES.map((x) => (
              <a key={x.id} href={`#/${x.id}`} class={`sheet${x.step ? ' is-step' : ''}${screen === x.id ? ' is-current' : ''}`} aria-current={screen === x.id ? 'page' : undefined}>
                {x.step ? <span class="sheet-no" aria-hidden="true">{x.step}</span> : <UIIcon name={ROUTE_ICON[x.id]} size={16} />}<span class="sheet-label">{x.label}</span>
              </a>
            ))}
          </nav>
        ) : null}
        <div class="mast-tools">
          {t ? (
            <button type="button" class="save-chip" onClick={() => go('start')} title="Load another save, or switch between Manual and Fully automated">
              {demo.value ? <><span class="chip-name">Sample town</span><span class="dot chip-name" /></> : null}<span>Day {t.cur_day}</span><span class="dot" />
              <span class={helperStatus.value ? 'is-on' : ''}>{helperStatus.value ? (simHelper.value ? 'Simulated helper' : 'Helper on') : playMode.value === 'auto' ? 'Helper off' : 'Manual'}</span>
            </button>
          ) : null}
          <CrtToggle />
        </div>
        <GameControls />
      </header>
      {helperNews.value && !demo.value ? (
        <p class="helper-news" role="status">
          <span>Helper updated to v{helperNews.value}</span>
          <button type="button" class="btn btn-quiet btn-s" onClick={closeHelperNews}>OK</button>
        </p>
      ) : null}
      {autoNote.value && !demo.value ? <p class="helper-news" role="status"><span>{autoNote.value}</span></p> : null}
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

      {/* the live game window floats over every sheet */}
      <LiveFloat />

      {/* one short line; the longer notes open from Privacy (a <details>, no script) */}
      <footer class="colophon">
        <span title="Every icon and picture here is drawn for this site; only with your helper connected do character pictures come from your own copy of the game.">Unofficial fan tool</span>
        <span title={`Your save stays on your computer: the planner runs in this browser. Engine: ${engineName.value}`}>Your save stays on your PC</span>
        <details class="colophon-privacy">
          <summary>Privacy</summary>
          <div>
            <p>Not affiliated with the developers of BALL x PIT.</p>
            <p>With the helper, the layouts its searches find are shared anonymously (only your town's buildings and where they stand) so everyone's searches start better.</p>
            <p>{USAGE_LINE}</p>
          </div>
        </details>
        <a href={SOURCE_URL} rel="noopener">Source code</a>
        <span class="colophon-credit">Made by <a href={AUTHOR_URL} rel="noopener">Jonathan Avis</a> · Hosted by <a href={HOST_URL} rel="noopener">alldonesites.com</a></span>
      </footer>
    </div>
  );
}
