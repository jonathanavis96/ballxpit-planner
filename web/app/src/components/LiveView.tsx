// The live game view: the game window as the player's helper sees it, a couple of pictures a second, only while this
// panel is open and the page is visible (helper/live.py: nothing is captured between requests, and only the game's
// own window, never the rest of the desktop). Pictures are kept as one object URL at a time and never stored.
// The panel floats over every sheet: dragged by its bar, resized by its corner, its place and size kept in this browser;
// its frame green while the game is open, red while it is closed (asked 4 Dec 2026).
import { signal } from '@preact/signals';
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks';
import type { LiveInfo } from '../helper/client';
import { helper, helperPort, helperStatus, helperToken } from '../state';
import { clampPlace, EDGE, keepPlace, MIN_W, readPlace, type Place } from '../lib/floatPanel';
import { openFromFailure, saidOpen, useGameOpen } from '../lib/gameState';
import { UIIcon } from './Icon';
import { runLive } from '../lib/live';

export const liveOpen = signal(false);
const PLACE_KEY = 'livePlace';
const START_W = 440;

const hasGame = () => !!helper.value && !helper.value.mock && !!helperStatus.value;

/** The status light: flashing green while the game is open, red while it is closed, grey when the helper cannot say. */
function GameLight({ open }: { open: boolean | null }) {
  return (
    <>
      <span class={`game-light ${open == null ? 'is-unknown' : open ? 'is-open' : 'is-closed'}`} aria-hidden="true" />
      <span class="visually-hidden">{open == null ? 'Game state not known.' : open ? 'The game is open.' : 'The game is closed.'}</span>
    </>
  );
}

/** "Live game" in the stage bar: only with a real helper connected (the demo has no game to watch). */
export function LiveButton() {
  if (!hasGame()) return null;
  return <LiveToggle />;
}

function LiveToggle() {
  const open = useGameOpen();
  return (
    <button type="button" class={`btn btn-quiet btn-s live-btn${liveOpen.value ? ' is-on' : ''}`} aria-pressed={liveOpen.value}
      title={`Watch the game window on your game PC from this page while the helper works. ${open == null ? '' : open ? 'The game is open.' : 'The game is closed.'}`}
      onClick={() => { liveOpen.value = !liveOpen.value; }}>
      <GameLight open={open} /> Live game
    </button>
  );
}

/** The panel, for the whole app (app.tsx): open on every sheet until it is closed or the helper is gone. */
export function LiveFloat() {
  // a panel of its own per helper: another token starts with no picture, no message
  return liveOpen.value && hasGame() ? <LivePanel key={`${helperToken.value}|${helperPort.value}`} /> : null;
}

/** A floating panel's place: dragged by `bar`, resized by `corner`, clamped to the window, kept in this browser. */
function usePlace(box: { current: HTMLDivElement | null }) {
  const [place, setPlace] = useState<Place | null>(null);
  const now = useRef<Place | null>(null);
  /** the height without the picture (its bar and foot), which is 16:9 of the width */
  const tall = (w: number) => {
    const el = box.current;
    const frame = el?.querySelector('.live-frame');
    const rest = el && frame ? el.offsetHeight - (frame as HTMLElement).offsetHeight : 80;
    return rest + (w * 9) / 16;
  };
  const put = (p: Place, keep = false) => {
    const c = clampPlace(p, { w: innerWidth, h: innerHeight }, tall);
    now.current = c;
    setPlace(c);
    if (keep) keepPlace(PLACE_KEY, c);
  };
  useLayoutEffect(() => {
    const under = document.querySelector('.masthead')?.getBoundingClientRect().bottom ?? 0;
    put(readPlace(PLACE_KEY) ?? { x: innerWidth - START_W - 2 * EDGE, y: Math.max(EDGE, under + EDGE), w: START_W });
    const fit = () => { if (now.current) put(now.current); };
    addEventListener('resize', fit);
    return () => removeEventListener('resize', fit);
  }, []);
  /** follow the pointer from a press until it is let go: `move` gets how far it has gone */
  const follow = (e: PointerEvent, move: (dx: number, dy: number, from: Place) => Place) => {
    if (e.button !== 0 || !now.current) return;
    e.preventDefault();
    const el = e.currentTarget as HTMLElement, from = now.current, x0 = e.clientX, y0 = e.clientY;
    el.setPointerCapture(e.pointerId);
    const go = (m: PointerEvent) => put(move(m.clientX - x0, m.clientY - y0, from));
    const end = () => {
      el.removeEventListener('pointermove', go);
      el.removeEventListener('pointerup', end);
      el.removeEventListener('pointercancel', end);
      if (now.current) keepPlace(PLACE_KEY, now.current);
    };
    el.addEventListener('pointermove', go);
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', end);
  };
  const drag = (e: PointerEvent) => {
    if ((e.target as HTMLElement).closest('button')) return;
    follow(e, (dx, dy, p) => ({ ...p, x: p.x + dx, y: p.y + dy }));
  };
  // wider only as far as the window reaches from where it stands, so the corner never pushes the panel away
  const widen = (p: Place, w: number): Place => ({ ...p, w: Math.max(MIN_W, Math.min(w, innerWidth - EDGE - p.x)) });
  const size = (e: PointerEvent) => follow(e, (dx, dy, p) => widen(p, p.w + (Math.abs(dx) > Math.abs((dy * 16) / 9) ? dx : (dy * 16) / 9)));
  /** the arrow keys on the bar move it, on the corner resize it */
  const keys = (what: 'move' | 'size') => (e: KeyboardEvent) => {
    if (e.target !== e.currentTarget) return;
    const d = ({ ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] } as Record<string, number[]>)[e.key];
    const p = now.current;
    if (!d || !p) return;
    e.preventDefault();
    const n = e.shiftKey ? 64 : 16;
    put(what === 'move' ? { ...p, x: p.x + d[0] * n, y: p.y + d[1] * n } : widen(p, p.w + (d[0] + d[1]) * n), true);
  };
  return { place, drag, size, keys };
}

function LivePanel() {
  const h = helper.value;
  const open = useGameOpen();
  const [info, setInfo] = useState<LiveInfo | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [visible, setVisible] = useState(document.visibilityState === 'visible');
  const box = useRef<HTMLDivElement>(null);
  const last = useRef<string | null>(null);
  const { place, drag, size, keys } = usePlace(box);

  useEffect(() => {
    const v = () => setVisible(document.visibilityState === 'visible');
    document.addEventListener('visibilitychange', v);
    return () => document.removeEventListener('visibilitychange', v);
  }, []);

  useEffect(() => {
    if (!h) return;
    let live = true;
    let again: ReturnType<typeof setTimeout> | undefined;
    const ask = () => {
      h.liveInfo().then((i) => { if (live) { setInfo(i); setMsg(null); } })
        .catch((e) => { if (live) { setMsg((e as Error).message); again = setTimeout(ask, 5000); } });
    };
    ask();
    return () => { live = false; clearTimeout(again); };
  }, [h]);

  useEffect(() => {
    if (!h || !info?.available || !visible) return;
    let on = true;
    const width = () => Math.round(Math.min(1600, (box.current?.clientWidth ?? START_W) * Math.min(2, devicePixelRatio)));
    void runLive(h, Math.min(2, info.max_fps || 2), width, () => on,
      (u) => { if (last.current) URL.revokeObjectURL(last.current); last.current = u; setUrl(u); setMsg(null); saidOpen(true); },
      (m) => {
        setMsg(m);
        const g = openFromFailure(m);
        if (g == null) return;
        saidOpen(g);
        // the game closed: its last picture is not what it shows now
        if (!g) { if (last.current) URL.revokeObjectURL(last.current); last.current = null; setUrl(null); }
      });
    return () => { on = false; };
  }, [h, info, visible]);

  useEffect(() => () => { if (last.current) URL.revokeObjectURL(last.current); }, []);

  const status = !info ? msg ?? 'Asking the helper…' : !info.available ? (info.reason ?? 'Not available') :
    !visible ? 'Paused while this tab is hidden' : open === false ? 'The game is closed'
      : msg ? msg.replace(/^The helper said: /, '') : url ? 'Live' : 'Waiting for the first picture…';
  return (
    <div class={`live-panel${open == null ? '' : open ? ' is-open' : ' is-closed'}`} ref={box} role="region" aria-label="Live game window"
      style={place ? { left: `${place.x}px`, top: `${place.y}px`, width: `${place.w}px` } : { visibility: 'hidden', width: `${START_W}px` }}>
      <div class="live-head" tabIndex={0} title="Drag to move (or the arrow keys)" aria-label="Live game: drag, or press the arrow keys, to move it"
        onPointerDown={drag as never} onKeyDown={keys('move') as never}>
        <GameLight open={open} />
        <strong>Live game</strong>
        <span class="live-status" aria-live="polite">{status}</span>
        <button type="button" class="btn btn-quiet btn-s" aria-label="Close the live view" onClick={() => { liveOpen.value = false; }}>
          <UIIcon name="close" />
        </button>
      </div>
      <div class="live-frame">
        {url ? <img src={url} draggable={false} alt="The game window on your game PC, as it is now" /> : <p class="live-empty">{status}</p>}
      </div>
      <p class="live-foot">Watch your game from here while the helper works in it. Only the game's window is shown, and nothing is kept.</p>
      <button type="button" class="live-corner" aria-label="Resize the live view (drag, or the arrow keys)" title="Drag to resize"
        onPointerDown={size as never} onKeyDown={keys('size') as never} />
    </div>
  );
}
