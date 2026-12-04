import { useEffect, useRef, useState } from 'preact/hooks';
import {
  connectHelper, demo, forgetHelper, go, helper, helperError, helperOffline, helperPairing, helperStatus, helperToken, loadError, loadFromHelper, loadSave,
  loading, localNetwork, map, playMode, readLocalNetwork, refreshHelper, retryHelper, setPlayMode, town,
} from '../state';
import { updateLine, type HelperUpdate } from '../helper/client';
import { beforeConnectHint } from '../lib/localNetwork';
import { demoBusy, endDemo, leaveDemo, setDemoMode, startDemo } from '../lib/demo';
import { Glyph, UIIcon } from '../components/Icon';
import { when } from '../lib/format';
import { Intro } from '../components/Intro';
import { HelperSteps } from '../components/HelperSteps';
import { HELPER_DOCS_URL, HELPER_EXE_URL } from '../lib/links';
import { savePicker, type SaveHandle } from '../lib/savePicker';

const SAVE_PATH = '%USERPROFILE%\\AppData\\LocalLow\\Kenny Sun\\BALL x PIT\\meta1.yankai';

export function Start() {
  const [over, setOver] = useState(false);
  const [token, setToken] = useState(helperToken.value);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  /** Install helper was pressed: what to do with the download shows under the buttons */
  const [installing, setInstalling] = useState(false);

  const readFile = async (f: File | undefined | null) => {
    if (!f) return;
    // A save opened from any picker is Manual: hand aim, never the helper's scripted aim.
    setPlayMode('manual');
    await loadSave(new Uint8Array(await f.arrayBuffer()), f.name);
    if (!loadError.value) endDemo();
  };
  // the save picker that remembers its folder (lib/savePicker), else the hidden <input type="file">
  const fileInput = useRef<HTMLInputElement>(null);
  const [last, setLast] = useState<SaveHandle | null>(null);
  useEffect(() => { void savePicker.last().then(setLast); }, []);
  const openSave = async (e?: Event) => {
    if (!savePicker.native) { if (e?.currentTarget !== fileInput.current) fileInput.current?.click(); return; }
    e?.preventDefault();
    try {
      const f = await savePicker.pick();
      if (f) { await readFile(f); setLast(await savePicker.last()); }
    } catch (err) { loadError.value = (err as Error).message; }
  };
  const reloadLast = async () => {
    if (!last) return;
    try { await readFile(await last.getFile()); } catch (err) { setLast(null); loadError.value = `Could not read ${last.name} again: ${(err as Error).message}. Open it with the picker.`; }
  };
  const fromGame = async () => {
    const h = helper.value;
    if (!h) return;
    setBusy(true);
    try {
      if (await loadFromHelper(h) && !h.mock && !loadError.value) endDemo();
    } catch (e) { loadError.value = (e as Error).message; } finally { setBusy(false); }
  };
  // Chrome and Edge ask before this page may reach the helper on 127.0.0.1 (lib/localNetwork): say so before the
  // first connect, and read the permission again when the player comes back from the browser's settings
  useEffect(() => {
    const again = () => { if (document.visibilityState !== 'hidden') void readLocalNetwork(); };
    document.addEventListener?.('visibilitychange', again);
    return () => document.removeEventListener?.('visibilitychange', again);
  }, []);
  const lnaHint = helperStatus.value || demo.value ? null : beforeConnectHint(localNetwork.value);
  const t = town.value;
  const pick = (mode: 'manual' | 'auto') => {
    // in the sample town the mode switch goes through the demo, which keeps the simulated helper in step
    if (demo.value) { if (playMode.value !== mode) setDemoMode(mode); return; }
    setPlayMode(mode);
  };

  const noDemo = !(t && map.value && demo.value);
  return (
    <div class="start">
      <input ref={fileInput} type="file" accept=".yankai,application/octet-stream" class="visually-hidden" tabIndex={-1} aria-hidden="true"
        onChange={(e) => { const i = e.currentTarget as HTMLInputElement; void readFile(i.files?.[0]); i.value = ''; }} />
      <section class="hero">
        <div class="hero-copy">
          <h1>Lay out your town for bigger harvests</h1>
          <div class="hero-cta">
            {t && map.value ? (
              <button type="button" class="btn btn-primary btn-l" onClick={() => go('town')}>{demo.value ? `Back to the sample town (day ${t.cur_day})` : `Back to your town (day ${t.cur_day})`}</button>
            ) : (
              // the helper first: it is the way the site works best, and the one thing a first visitor has to get
              <>
                {helperStatus.value ? (
                  <button type="button" class="btn btn-primary btn-l hero-install" disabled={busy || loading.value} onClick={() => void fromGame()}>
                    <UIIcon name="bolt" /> {busy ? 'Reading…' : 'Load the save from the game'}
                  </button>
                ) : helperPairing.value ? (
                  <button type="button" class="btn btn-primary btn-l hero-install" disabled><UIIcon name="bolt" /> Connecting to the helper…</button>
                ) : (
                  <a class="btn btn-primary btn-l hero-install" href={HELPER_EXE_URL} download="ballxpit-helper.exe" title="Free, for Windows: install it on the PC you play on"
                    onClick={() => { pick('auto'); setInstalling(true); }}>
                    <UIIcon name="download" /> Install helper
                  </a>
                )}
                <button type="button" class="btn btn-l btn-second hero-open" disabled={loading.value} onClick={(e) => void openSave(e)}>
                  <Glyph name="scroll" size={18} /> {loading.value ? 'Reading the save…' : 'Load save'}
                </button>
              </>
            )}
            {noDemo ? (
              <span class="demo-cta"><button type="button" class="btn btn-l btn-demo" disabled={demoBusy.value || loading.value}
                title="A sample town, no file needed" onClick={() => void startDemo(playMode.value)}>
                <UIIcon name="play" /> {demoBusy.value ? 'Opening the sample town…' : 'Try the demo'}
              </button></span>
            ) : null}
          </div>
          {installing && !helperStatus.value && !(t && map.value) ? (
            <div class="hero-howto" role="status">
              <p><b>The helper is downloading.</b> If nothing happened, <a href={HELPER_EXE_URL} download="ballxpit-helper.exe">download it again</a>.</p>
              <HelperSteps />
            </div>
          ) : null}
          {last && !(t && map.value) ? (
            <p class="reload-last">
              <button type="button" class="btn btn-quiet btn-s" disabled={loading.value} onClick={() => void reloadLast()}>
                <Glyph name="scroll" size={14} /> Reload {last.name}
              </button>
              <span>the save you opened last time, read again from disk</span>
            </p>
          ) : null}
          <p class="lede">
            Load your save to see your town as it stands. The planner moves your buildings so the bouncing workers bring in
            more each harvest. It shows every move, replays the harvest before and after, and puts the new layout back into
            your game.
          </p>
          <ul class="hero-notes">
            <li><UIIcon name="bolt" /><span><b>The helper</b> is a free Windows program on your gaming PC: it reads the save, writes the
              new layout and harvests for you.</span></li>
            <li class="hn-ok"><UIIcon name="check" /><span><b>Load save</b> needs no install. Nothing is uploaded: your save stays on your PC.</span></li>
            {noDemo ? (
              <li><UIIcon name="play" /><span><b>The demo</b> is a sample town, no file needed, played {playMode.value === 'auto'
                ? 'Fully automated, with a simulated helper' : 'the Manual way'}. Pick a way below to switch.</span></li>
            ) : null}
          </ul>
          {loadError.value ? <p class="error" role="alert">{loadError.value}</p> : null}
        </div>
        <Intro />
      </section>

      <section class="modes" aria-labelledby="modes-h">
        <h2 id="modes-h" class="modes-h">Two ways to use it</h2>
        <article class={`mode mode-helper${playMode.value === 'auto' ? ' is-picked' : ''}`} aria-labelledby="m2-h" onClick={() => pick('auto')}>
          <header class="mode-head">
            <span class="mode-icon"><UIIcon name="bolt" size={22} /></span>
            <div><h3 id="m2-h">Fully automated</h3><p class="mode-sub">With the helper on your gaming PC</p></div>
          </header>
          <ol class="mode-steps">
            <li>Download the helper on the game PC and double-click it: this page opens already connected.</li>
            <li>It reads the save, backs it up, writes the new layout and restarts the game.</li>
            <li>It aims the harvest exactly, so plans can count on one precise shot.</li>
          </ol>
          <div class="mode-act">
            {helperStatus.value ? (
              <div class="helper-on">
                <p><b>Connected{helper.value?.mock ? ' to the simulated helper (the demo: no helper is running and nothing is written)' : ''}.</b> Save: <code>{helperStatus.value.save_path}</code>, last written {when(helperStatus.value.save_mtime)}. The game is {helperStatus.value.game_running ? 'running' : 'closed'}.</p>
                {helperStatus.value.update && !helper.value?.mock ? <HelperUpdateRow u={helperStatus.value.update} /> : null}
                <div class="row">
                  <button type="button" class="btn btn-primary" disabled={busy} onClick={(e) => { e.stopPropagation(); void fromGame(); }}>{busy ? 'Reading…' : 'Load the save from the game'}</button>
                  <button type="button" class="btn btn-quiet" onClick={(e) => { e.stopPropagation(); if (demo.value) setDemoMode('manual'); else forgetHelper(); }}>Disconnect</button>
                </div>
              </div>
            ) : helperPairing.value ? (
              <p class="helper-pairing" role="status">Connecting to the helper on this PC…{lnaHint ? ' If the browser asks to let this site access apps on this device, click Allow.' : ''}</p>
            ) : (
              <div class="helper-get">
                <a class="btn btn-primary btn-l" href={HELPER_EXE_URL} download="ballxpit-helper.exe" onClick={(e) => { e.stopPropagation(); pick('auto'); }}>
                  <UIIcon name="download" /> Download the helper (.exe, Windows)
                </a>
                {lnaHint && !helperError.value ? <p class="hint helper-lna">{lnaHint}</p> : null}
              </div>
            )}
            {helperError.value ? (
              <div class="helper-error">
                <p class="error" role="alert">{helperError.value}</p>
                {helperOffline.value && !helperPairing.value && !demo.value ? (
                  <button type="button" class="btn btn-s" onClick={(e) => { e.stopPropagation(); void retryHelper(); }}>Try again</button>
                ) : null}
              </div>
            ) : null}
            <div class="mode-folds">
              {!helperStatus.value && !helperPairing.value ? (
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
                  <p class="hint">Click the helper's icon by the Windows clock and choose Copy the token. If you plan on one PC and play on another,
                    the helper reaches the game PC over ssh: see <a href={HELPER_DOCS_URL} rel="noopener">the two-PC setup</a>.</p>
                </details>
              ) : null}
              <details class="fold-inline helper-manual more-info" onClick={(e) => e.stopPropagation()}>
                <summary>More info</summary>
                <p class="hint">Double-click the helper when it has downloaded. It finds your save by itself, opens this page
                  connected, and stays as an icon by the Windows clock (perhaps behind the ^ arrow) while it runs. Windows may warn about an unknown publisher: choose
                  More info, then Run anyway.</p>
                <p class="hint">
                  The helper listens only on this PC (127.0.0.1), refuses any page without its token, backs up before every write,
                  and never writes while a harvest or run is going (<a href={HELPER_DOCS_URL} rel="noopener">how it works</a>).
                  To see what it does first, pick this way and press Try the demo above.
                </p>
              </details>
            </div>
          </div>
        </article>

        <article class={`mode${playMode.value === 'manual' ? ' is-picked' : ''}`} aria-labelledby="m1-h" onClick={() => pick('manual')}>
          <header class="mode-head">
            <span class="mode-icon"><UIIcon name="hand" size={22} /></span>
            <div><h3 id="m1-h">Manual</h3><p class="mode-sub">Nothing to install</p></div>
          </header>
          <ol class="mode-steps">
            <li>Open your save; plan and optimise in the browser.</li>
            <li>Download the new save and swap it in.</li>
            <li>Aim by hand: the planner shows where to stand and what the aim line must touch.</li>
          </ol>
          <div class="mode-act">
            <div role="button" tabIndex={0} aria-label="Open your save: drop meta1.yankai here, or choose the file"
              class={`drop${over ? ' is-over' : ''}${loading.value ? ' is-busy' : ''}`}
              onClick={(e) => { e.stopPropagation(); void openSave(e); }}
              onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); void openSave(e); } }}
              onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
              onDrop={(e) => { e.preventDefault(); setOver(false); void readFile(e.dataTransfer?.files[0]); }}>
              <Glyph name="scroll" size={24} />
              <span class="drop-main">{loading.value ? 'Reading the save…' : 'Drop meta1.yankai here, or choose the file'}</span>
            </div>
            <div class="path-row">
              <code class="path">{SAVE_PATH}</code>
              <button type="button" class="btn btn-quiet btn-s" onClick={async (e) => { e.stopPropagation(); await navigator.clipboard?.writeText(SAVE_PATH.replace(/\\meta1\.yankai$/, '')); setCopied(true); setTimeout(() => setCopied(false), 2000); }}>
                {copied ? 'Copied' : 'Copy folder'}
              </button>
            </div>
            <p class="hint">{savePicker.native ? 'First time: paste the folder into the picker\'s address bar.' : 'Paste the folder into the file window\'s address bar.'} The file is never changed.</p>
          </div>
        </article>
      </section>

      <section class="tour" aria-labelledby="tour-h">
        <h2 id="tour-h" class="visually-hidden">What each sheet does</h2>
        <dl class="sheet-index">
          <div><dt><UIIcon name="map" /> Town</dt><dd>Every building at its true size and turn, on a map or in 3D, with what it reaches and a live score.</dd></div>
          <div><dt><UIIcon name="bolt" /> Optimise</dt><dd>Searches for a better layout, then shows it before and after, step by step, and as a replayed harvest.</dd></div>
          <div><dt><UIIcon name="harvest" /> Harvest</dt><dd>Where to stand and aim, a worker order, and a harvest that finishes buildings under construction.</dd></div>
          <div><dt><UIIcon name="download" /> Apply</dt><dd>Download the new save with your original as a backup, or send it with the helper.</dd></div>
          <div><dt><UIIcon name="steps" /> Buy next</dt><dd>What to buy next, and every building's upgrade path.</dd></div>
          <div><dt><UIIcon name="info" /> Characters</dt><dd>Levels, what each house does, how to unlock the rest, and blueprints still to find.</dd></div>
        </dl>
      </section>
    </div>
  );
}

/** The helper's version and self-update (helper/update.py): "updated to vX", "update available", and the switch for
 *  automatic updates (on by default; the helper keeps it in its config.json). */
function HelperUpdateRow({ u }: { u: HelperUpdate }) {
  const [working, setWorking] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const line = updateLine(u);
  if (!line) return null;
  const act = async (change: { auto?: boolean; install?: boolean }) => {
    const h = helper.value;
    if (!h) return;
    setWorking(true); setErr(null);
    let ok = true;
    try { await h.update(change); } catch (e) { ok = false; setErr((e as Error).message); }
    if (change.install && ok) {
      // the helper restarts between jobs (a few seconds without an answer): ask it directly, so the page does not show
      // it as gone meanwhile, and refresh once the new version answers (or after a minute)
      for (let i = 0; i < 30; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        const st = await h.status().catch(() => null);
        if (st && st.update && (st.update.version !== u.version || !st.update.available)) break;
      }
    }
    await refreshHelper();
    setWorking(false);
  };
  const canInstall = !!u.available && !(u.staged && u.auto) && u.phase !== 'restarting';
  return (
    <p class="hint helper-update">
      {line}{' '}
      {canInstall ? <button type="button" class="btn btn-quiet btn-s" disabled={working} onClick={(e) => { e.stopPropagation(); void act({ install: true }); }}>Install now</button> : null}{' '}
      <button type="button" class="btn btn-quiet btn-s" disabled={working} onClick={(e) => { e.stopPropagation(); void act({ auto: !u.auto }); }}>
        {u.auto ? 'Turn automatic updates off' : 'Turn automatic updates on'}
      </button>
      {err ? <span class="error" role="alert"> {err}</span> : null}
    </p>
  );
}
