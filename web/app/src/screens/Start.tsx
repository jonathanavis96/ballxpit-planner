import { useState } from 'preact/hooks';
import {
  connectHelper, demo, forgetHelper, go, helper, helperError, helperPairing, helperStatus, helperToken, loadError, loadSave, loading, map,
  playMode, setPlayMode, town,
} from '../state';
import { demoBusy, endDemo, leaveDemo, setDemoMode, startDemo } from '../lib/demo';
import { Glyph, UIIcon } from '../components/Icon';
import { when } from './Apply';
import { Intro } from '../components/Intro';
import { HELPER_DOCS_URL, HELPER_EXE_URL } from '../lib/links';

const SAVE_PATH = '%USERPROFILE%\\AppData\\LocalLow\\Kenny Sun\\BALL x PIT\\meta1.yankai';

export function Start() {
  const [over, setOver] = useState(false);
  const [token, setToken] = useState(helperToken.value);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);

  const readFile = async (f: File | undefined | null) => {
    if (!f) return;
    // A save opened from any picker is Manual: hand aim, never the helper's scripted aim.
    setPlayMode('manual');
    await loadSave(new Uint8Array(await f.arrayBuffer()), f.name);
    if (!loadError.value) endDemo();
  };
  const fromGame = async () => {
    const h = helper.value;
    if (!h) return;
    setBusy(true);
    try {
      await loadSave(await h.save(), 'meta1.yankai');
      if (!h.mock && !loadError.value) endDemo();
    } catch (e) { loadError.value = (e as Error).message; } finally { setBusy(false); }
  };
  const t = town.value;
  const pick = (mode: 'manual' | 'auto') => {
    // in the sample town the mode switch goes through the demo, which keeps the simulated helper in step
    if (demo.value) { if (playMode.value !== mode) setDemoMode(mode); return; }
    setPlayMode(mode);
  };

  return (
    <div class="start">
      <section class="hero">
        <div class="hero-copy">
          <h1>Plan a better town at the bottom of your pit</h1>
          <p class="lede">
            Load your save and see New Ballbylon as it stands. The planner finds a layout that harvests more, shows every
            move, replays the harvest before and after, and puts the new layout back into your game.
          </p>
          <div class="hero-cta">
            {t && map.value ? (
              <button type="button" class="btn btn-primary btn-l" onClick={() => go('town')}>{demo.value ? `Back to the sample town (day ${t.cur_day})` : `Back to your town (day ${t.cur_day})`}</button>
            ) : (
              <label class="btn btn-primary btn-l hero-open">
                <input type="file" accept=".yankai,application/octet-stream" class="visually-hidden"
                  onChange={(e) => void readFile((e.currentTarget as HTMLInputElement).files?.[0])} />
                <Glyph name="scroll" size={18} /> {loading.value ? 'Reading the save…' : 'Open your save'}
              </label>
            )}
            <button type="button" class="btn btn-l" onClick={() => { pick('auto'); document.getElementById('m2-h')?.scrollIntoView({ behavior: 'smooth', block: 'center' }); }}>
              <UIIcon name="bolt" /> Get the helper
            </button>
            {!(t && map.value && demo.value) ? (
              <span class="demo-cta">
                <button type="button" class="btn btn-l" disabled={demoBusy.value || loading.value}
                  onClick={() => void startDemo(playMode.value)}>
                  <UIIcon name="play" /> {demoBusy.value ? 'Opening the sample town…' : 'Try the demo'}
                </button>
              </span>
            ) : null}
          </div>
          <p class="privacy"><UIIcon name="check" /> <span><b>Nothing is uploaded.</b> Your save is read in this browser and stays on your computer.</span></p>
          {!(t && map.value && demo.value) ? (
            <p class="demo-cta-note">Try the demo: a sample town, no file needed. The whole flow, {playMode.value === 'auto'
              ? <>Fully automated, with a <b>simulated helper</b>.</> : 'the Manual way.'} Pick the other way below to see that one.</p>
          ) : null}
        </div>
        <Intro />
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
            <li>Download the helper on the PC with the game and double-click it.</li>
            <li>It opens this page already connected: nothing to copy or type.</li>
            <li>It reads the save, backs it up, writes the new layout and restarts the game.</li>
            <li>It aims the harvest exactly, so plans can count on one precise shot.</li>
          </ol>
          {helperStatus.value ? (
            <div class="helper-on">
              <p><b>Connected{helper.value?.mock ? ' to the simulated helper (the demo: no helper is running and nothing is written)' : ''}.</b> Save: <code>{helperStatus.value.save_path}</code>, last written {when(helperStatus.value.save_mtime)}. The game is {helperStatus.value.game_running ? 'running' : 'closed'}.</p>
              <div class="row">
                <button type="button" class="btn btn-primary" disabled={busy} onClick={(e) => { e.stopPropagation(); void fromGame(); }}>{busy ? 'Reading…' : 'Load the save from the game'}</button>
                <button type="button" class="btn btn-quiet" onClick={(e) => { e.stopPropagation(); if (demo.value) setDemoMode('manual'); else forgetHelper(); }}>Disconnect</button>
              </div>
            </div>
          ) : helperPairing.value ? (
            <p class="helper-pairing" role="status">Connecting to the helper on this PC…</p>
          ) : (
            <div class="helper-get">
              <a class="btn btn-primary btn-l" href={HELPER_EXE_URL} download="ballxpit-helper.exe" onClick={(e) => { e.stopPropagation(); pick('auto'); }}>
                <UIIcon name="download" /> Download the helper (.exe, Windows)
              </a>
              <details class="fold-inline helper-manual" onClick={(e) => e.stopPropagation()}>
                <summary>Paste a token instead, or play on another PC</summary>
                <form class="row helper-form" onSubmit={(e) => {
                  e.preventDefault();
                  // the player's own helper never sees the sample town: connecting it puts the demo away first
                  if (demo.value) leaveDemo();
                  pick('auto'); void connectHelper(token);
                }}>
                  <label class="field">
                    <span class="field-label">Helper token</span>
                    <input type="text" value={token} spellcheck={false} autocomplete="off" placeholder="paste the token here"
                      onInput={(e) => setToken((e.currentTarget as HTMLInputElement).value)} />
                  </label>
                  <button type="submit" class="btn" disabled={!token.trim()}>Connect</button>
                </form>
                <p class="hint">Press T in the helper window to show its token. If you plan on one PC and play on another,
                  the helper reaches the game PC over ssh: see <a href={HELPER_DOCS_URL} rel="noopener">the two-PC setup</a>.</p>
              </details>
            </div>
          )}
          {helperError.value ? <p class="error" role="alert">{helperError.value}</p> : null}
          <details class="fold-inline helper-manual more-info" onClick={(e) => e.stopPropagation()}>
            <summary>More info</summary>
            <p class="hint">Double-click the helper when it has downloaded. It finds your save by itself, opens this page
              connected, and shows a small window while it runs. Windows may warn about an unknown publisher: choose
              More info, then Run anyway.</p>
            <p class="hint">
              The helper listens only on this PC (127.0.0.1), refuses any page without its token, backs up before every write,
              and never writes while a harvest or run is going (<a href={HELPER_DOCS_URL} rel="noopener">how it works</a>).
              To see what it does first, pick this way and press Try the demo above.
            </p>
          </details>
        </article>
      </section>

      <section class="tour" aria-labelledby="tour-h">
        <h2 id="tour-h" class="visually-hidden">What each sheet does</h2>
        <dl class="sheet-index">
          <div><dt><UIIcon name="map" /> Town</dt><dd>Every building at its true size and turn, on a map or in 3D, with what it reaches and a live score.</dd></div>
          <div><dt><UIIcon name="bolt" /> Optimise</dt><dd>Searches for a better layout, then shows it before and after, step by step, and as a replayed harvest.</dd></div>
          <div><dt><UIIcon name="harvest" /> Harvest</dt><dd>Where to stand and aim, a worker order, and a harvest that finishes buildings under construction.</dd></div>
          <div><dt><UIIcon name="steps" /> Upgrades</dt><dd>Every upgrade path, and an order to buy them in.</dd></div>
          <div><dt><UIIcon name="info" /> Characters</dt><dd>Levels, the next unlock for each, whom to play next, and blueprints still to find.</dd></div>
          <div><dt><UIIcon name="download" /> Apply</dt><dd>Download the new save with your original as a backup, or send it with the helper.</dd></div>
        </dl>
      </section>
    </div>
  );
}
