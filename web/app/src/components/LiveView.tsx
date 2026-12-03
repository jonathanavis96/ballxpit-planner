// The live game view: the game window as the player's helper sees it, a couple of pictures a second, only while this
// panel is open and the page is visible (helper/live.py: nothing is captured between requests, and only the game's
// own window, never the rest of the desktop). Pictures are kept as one object URL at a time and never stored.
import { signal } from '@preact/signals';
import { useEffect, useRef, useState } from 'preact/hooks';
import type { LiveInfo } from '../helper/client';
import { helper, helperStatus } from '../state';
import { UIIcon } from './Icon';
import { runLive } from '../lib/live';

export const liveOpen = signal(false);
const big = signal(false);

/** "Live game" in the stage bar: only with a real helper connected (the demo has no game to watch). */
export function LiveButton() {
  const h = helper.value;
  if (!h || h.mock || !helperStatus.value) return null;
  return (
    <button type="button" class={`btn btn-quiet btn-s live-btn${liveOpen.value ? ' is-on' : ''}`} aria-pressed={liveOpen.value}
      title="Watch the game window on your game PC, live (a picture or two a second, only while this is open)"
      onClick={() => { liveOpen.value = !liveOpen.value; }}>
      <span class="live-dot" aria-hidden="true" /> Live game
    </button>
  );
}

export function LivePanel() {
  const h = helper.value;
  const [info, setInfo] = useState<LiveInfo | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [visible, setVisible] = useState(document.visibilityState === 'visible');
  const box = useRef<HTMLDivElement>(null);
  const last = useRef<string | null>(null);

  useEffect(() => {
    const v = () => setVisible(document.visibilityState === 'visible');
    document.addEventListener('visibilitychange', v);
    return () => document.removeEventListener('visibilitychange', v);
  }, []);

  useEffect(() => {
    if (!h) return;
    let live = true;
    h.liveInfo().then((i) => { if (live) setInfo(i); }).catch((e) => { if (live) setMsg((e as Error).message); });
    return () => { live = false; };
  }, [h]);

  useEffect(() => {
    if (!h || !info?.available || !visible) return;
    let on = true;
    const width = () => Math.round(Math.min(1600, (box.current?.clientWidth ?? 480) * Math.min(2, devicePixelRatio)));
    void runLive(h, Math.min(2, info.max_fps || 2), width, () => on,
      (u) => { if (last.current) URL.revokeObjectURL(last.current); last.current = u; setUrl(u); setMsg(null); },
      (m) => setMsg(m));
    return () => { on = false; };
  }, [h, info, visible]);

  useEffect(() => () => { if (last.current) URL.revokeObjectURL(last.current); }, []);

  const status = !info ? 'Asking the helper…' : !info.available ? (info.reason ?? 'Not available') :
    !visible ? 'Paused while this tab is hidden' : msg ? msg.replace(/^The helper said: /, '') : url ? 'Live' : 'Waiting for the first picture…';
  return (
    <div class={`live-panel${big.value ? ' is-big' : ''}`} ref={box} role="region" aria-label="Live game window">
      <div class="live-head">
        <span class={`live-dot${url && !msg && visible ? ' is-live' : ''}`} aria-hidden="true" />
        <strong>Live game</strong>
        <span class="live-status" aria-live="polite">{status}</span>
        <button type="button" class="btn btn-quiet btn-s" onClick={() => { big.value = !big.value; }}>{big.value ? 'Smaller' : 'Bigger'}</button>
        <button type="button" class="btn btn-quiet btn-s" aria-label="Close the live view" onClick={() => { liveOpen.value = false; }}>
          <UIIcon name="close" />
        </button>
      </div>
      <div class="live-frame">
        {url ? <img src={url} alt="The game window on your game PC, as it is now" /> : <p class="live-empty">{status}</p>}
      </div>
      <p class="live-foot">Only the game's window is captured, on request, and nothing is kept.</p>
    </div>
  );
}
