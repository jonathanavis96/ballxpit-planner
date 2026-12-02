import { useState } from 'preact/hooks';
import {
  aimMode, connectHelper, forgetHelper, go, helper, helperError, helperStatus, helperToken, loadError, loadSave, loading, map,
  playMode, reducedMotion, town,
} from '../state';
import { BuildingIcon, Glyph, UIIcon } from '../components/Icon';
import { when } from './Apply';
import { HELPER_DOCS_URL, HELPER_EXE_URL } from '../lib/links';

const SAVE_PATH = '%USERPROFILE%\\AppData\\LocalLow\\Kenny Sun\\BALL x PIT\\meta1.yankai';

/** The pit in cross-section: stepped earth walls, a little town on the floor, one worker bouncing through it. */
function PitArt() {
  const town: [string, number, number, string][] = [
    ['kWheatField', 112, 216, '#cfa53d'], ['kForest', 150, 216, '#4f8d46'], ['kVeteranHut', 196, 206, '#3f9096'],
    ['kIdleFarm', 246, 210, '#bb7639'], ['kHauntedHouse', 292, 206, '#7e62b0'], ['kBoulder', 338, 216, '#8d887f'],
  ];
  const path = 'M226 262 L300 214 L340 236 L262 196 L170 228 L120 206 L204 160 L322 190 L250 248 L226 262';
  return (
    <svg class="pit-art" viewBox="0 0 480 300" aria-hidden="true" shape-rendering="crispEdges">
      <defs>
        <linearGradient id="pa-light" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stop-color="#ffd98a" stop-opacity="0.22" />
          <stop offset="1" stop-color="#ffd98a" stop-opacity="0" />
        </linearGradient>
      </defs>
      {/* strata, stepping inwards as the pit goes down */}
      <path d="M0 40 H120 V64 H104 V96 H88 V140 H72 V200 H64 V300 H0Z" fill="#2a2017" />
      <path d="M480 40 H360 V64 H376 V96 H392 V140 H408 V200 H416 V300 H480Z" fill="#2a2017" />
      <path d="M0 40 H120 V52 H0Z M360 40 H480 V52 H360Z" fill="#54412f" />
      <path d="M0 120 H80 V128 H0Z M400 120 H480 V128 H400Z M0 210 H68 V216 H0Z M412 210 H480 V216 H412Z" fill="#3a2c20" />
      <path d="M0 160 H72 V164 H0Z M408 160 H480 V164 H408Z" fill="#201811" />
      <path d="M120 40 L360 40 L416 300 L64 300Z" fill="url(#pa-light)" shape-rendering="auto" />
      {/* floor */}
      <path d="M64 236 H416 V300 H64Z" fill="#3d2c1d" />
      <path d="M64 236 H416 V240 H64Z" fill="#57412c" />
      {Array.from({ length: 11 }, (_, i) => <rect key={i} x={76 + i * 32} y={252 + (i % 3) * 12} width="6" height="4" fill="#4a3624" />)}
      {town.map(([t, x, y, c]) => (
        <g key={t}>
          <rect x={x - 4} y={y + 4} width="40" height={236 - y - 4} fill={c} />
          <rect x={x - 4} y={y + 4} width="40" height="3" fill="#ffffff" opacity="0.18" />
          <rect x={x - 4} y={232} width="40" height="4" fill="#000" opacity="0.25" />
          <BuildingIcon type={t} x={x + 4} y={y + 10} size={24} />
        </g>
      ))}
      {/* the worker's path, and the worker */}
      <path d={path} fill="none" stroke="#ffe08a" stroke-width="2" stroke-dasharray="4 5" opacity="0.55" shape-rendering="auto" />
      <circle r="6" fill="#f1e6cc" shape-rendering="auto" cx="0" cy="0" transform={reducedMotion.value ? 'translate(300 214)' : undefined}>
        {!reducedMotion.value ? <animateMotion dur="5.5s" repeatCount="indefinite" {...({ path } as Record<string, string>)} /> : null}
      </circle>
      {/* the launch spot */}
      <path d="M226 270 l8 12 h-16z" fill="#e9b84b" />
    </svg>
  );
}

export function Start() {
  const [over, setOver] = useState(false);
  const [token, setToken] = useState(helperToken.value === 'demo' ? '' : helperToken.value);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);

  const readFile = async (f: File | undefined | null) => {
    if (!f) return;
    playMode.value = 'manual';
    await loadSave(new Uint8Array(await f.arrayBuffer()), f.name);
  };
  const fromGame = async () => {
    const h = helper.value;
    if (!h) return;
    setBusy(true);
    try { await loadSave(await h.save(), 'meta1.yankai'); } catch (e) { loadError.value = (e as Error).message; } finally { setBusy(false); }
  };
  const t = town.value;
  const pick = (mode: 'manual' | 'auto') => { playMode.value = mode; aimMode.value = mode === 'auto' ? 'scripted' : 'human'; };

  return (
    <div class="start">
      <section class="hero">
        <div class="hero-copy">
          <h1>Plan a better town at the bottom of your pit</h1>
          <p class="lede">
            Open your BALL x PIT save and see New Ballbylon as it stands, on a map or in 3D. The planner searches for a
            better layout, plays the moves one by one, replays a harvest before and after, and puts the new layout back
            into your game.
          </p>
          <p class="privacy"><UIIcon name="check" /> <span><b>Nothing is uploaded.</b> Your save is read in this browser and stays on your computer.</span></p>
          {t && map.value ? (
            <p><button type="button" class="btn btn-primary" onClick={() => go('town')}>Back to your town (day {t.cur_day})</button></p>
          ) : null}
        </div>
        <PitArt />
      </section>

      <section class="modes" aria-labelledby="modes-h">
        <h2 id="modes-h" class="modes-h">Two ways to use it</h2>
        <article class={`mode${playMode.value === 'manual' ? ' is-picked' : ''}`} aria-labelledby="m1-h" onClick={() => pick('manual')}>
          <header class="mode-head">
            <span class="mode-icon"><UIIcon name="hand" size={22} /></span>
            <div><h3 id="m1-h">Manual</h3><p class="mode-sub">Nothing to install</p></div>
          </header>
          <ol class="mode-steps">
            <li>Drop your save here.</li>
            <li>Plan and optimise in the browser.</li>
            <li>Download the new save and swap it in.</li>
            <li>Aim by hand: the planner tells you where to stand and what the aim line must touch.</li>
          </ol>
          <label class={`drop${over ? ' is-over' : ''}${loading.value ? ' is-busy' : ''}`}
            onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
            onDrop={(e) => { e.preventDefault(); setOver(false); void readFile(e.dataTransfer?.files[0]); }}>
            <input type="file" accept=".yankai,application/octet-stream" class="visually-hidden"
              onChange={(e) => void readFile((e.currentTarget as HTMLInputElement).files?.[0])} />
            <Glyph name="scroll" size={30} />
            <span class="drop-main">{loading.value ? 'Reading the save…' : 'Drop meta1.yankai here, or choose the file'}</span>
          </label>
          <div class="path-row">
            <code class="path">{SAVE_PATH}</code>
            <button type="button" class="btn btn-quiet btn-s" onClick={async (e) => { e.stopPropagation(); await navigator.clipboard?.writeText(SAVE_PATH.replace(/\\meta1\.yankai$/, '')); setCopied(true); setTimeout(() => setCopied(false), 2000); }}>
              {copied ? 'Copied' : 'Copy folder'}
            </button>
          </div>
          <p class="hint">Paste the folder into the address bar of File Explorer. Opening the file here does not change it.</p>
          {loadError.value ? <p class="error" role="alert">{loadError.value}</p> : null}
        </article>

        <article class={`mode${playMode.value === 'auto' ? ' is-picked' : ''}`} aria-labelledby="m2-h" onClick={() => pick('auto')}>
          <header class="mode-head">
            <span class="mode-icon"><UIIcon name="bolt" size={22} /></span>
            <div><h3 id="m2-h">Fully automated</h3><p class="mode-sub">With the helper on your gaming PC</p></div>
          </header>
          <ol class="mode-steps">
            <li>Start the helper on the PC with the game.</li>
            <li>Paste the token it prints.</li>
            <li>It reads the save, backs it up, writes the new layout and restarts the game.</li>
            <li>It aims the harvest exactly, so plans can count on one precise shot.</li>
          </ol>
          {helperStatus.value ? (
            <div class="helper-on">
              <p><b>Connected{helper.value?.mock ? ' to the demo helper (made-up answers, nothing is written)' : ''}.</b> Save: <code>{helperStatus.value.save_path}</code>, last written {when(helperStatus.value.save_mtime)}. The game is {helperStatus.value.game_running ? 'running' : 'closed'}.</p>
              <div class="row">
                <button type="button" class="btn btn-primary" disabled={busy} onClick={(e) => { e.stopPropagation(); void fromGame(); }}>{busy ? 'Reading…' : 'Load the save from the game'}</button>
                <button type="button" class="btn btn-quiet" onClick={(e) => { e.stopPropagation(); forgetHelper(); }}>Disconnect</button>
              </div>
            </div>
          ) : (
            <form class="row helper-form" onSubmit={(e) => { e.preventDefault(); pick('auto'); void connectHelper(token); }}>
              <label class="field">
                <span class="field-label">Helper token</span>
                <input type="text" value={token} spellcheck={false} autocomplete="off" placeholder="paste the token here"
                  onInput={(e) => setToken((e.currentTarget as HTMLInputElement).value)} />
              </label>
              <button type="submit" class="btn" disabled={!token.trim()}>Connect</button>
            </form>
          )}
          {helperError.value ? <p class="error" role="alert">{helperError.value}</p> : null}
          <p class="hint">
            The helper listens only on this PC (127.0.0.1), refuses any page without its token, backs up before every write,
            and never writes while a harvest or run is going. <a href={HELPER_EXE_URL} onClick={(e) => e.stopPropagation()}>Download the helper for Windows</a>{' '}
            (<a href={HELPER_DOCS_URL} rel="noopener" onClick={(e) => e.stopPropagation()}>how to set it up</a>), or type <code>demo</code> as the token to try the screens without it.
          </p>
        </article>
      </section>

      <section class="tour" aria-labelledby="tour-h">
        <h2 id="tour-h" class="visually-hidden">What each sheet does</h2>
        <dl class="sheet-index">
          <div><dt><UIIcon name="map" /> Town</dt><dd>Every building at its true size and turn, on a map or in 3D, with what it reaches and a live score.</dd></div>
          <div><dt><UIIcon name="bolt" /> Optimise</dt><dd>Searches for a better layout, then shows it before and after, step by step, and as a replayed harvest.</dd></div>
          <div><dt><UIIcon name="harvest" /> Harvest</dt><dd>Where to stand and aim, a worker order, and a construction harvest for scaffolds.</dd></div>
          <div><dt><UIIcon name="steps" /> Upgrades</dt><dd>Every upgrade path, and an order to buy them in.</dd></div>
          <div><dt><UIIcon name="info" /> Characters</dt><dd>Levels, the next unlock for each, whom to play next, and blueprints still to find.</dd></div>
          <div><dt><UIIcon name="download" /> Apply</dt><dd>Download the new save with your original as a backup, or send it with the helper.</dd></div>
        </dl>
      </section>
    </div>
  );
}
