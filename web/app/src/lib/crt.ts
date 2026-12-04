// The CRT look (the game's own CRT option, styles/crt.css): off by default, remembered between visits. The class on
// <html> switches it; the two sizes it draws with follow the window and its scaling.
import { effect, signal } from '@preact/signals';

const KEY = 'crt';

function readStored(): boolean {
  try { return localStorage.getItem(KEY) === 'on'; } catch { return false; }
}

export const crt = signal<boolean>(readStored());

/** One screen pixel, and one of the shader's 500 rows of the screen's height in whole screen pixels, in CSS px. */
export function crtSizes(cssHeight: number, dpr: number): { px: number; row: number } {
  const d = dpr > 0 ? dpr : 1;
  return { px: 1 / d, row: Math.max(1, Math.round((cssHeight * d) / 500)) / d };
}
function setSizes() {
  const { px, row } = crtSizes(window.innerHeight, window.devicePixelRatio);
  document.documentElement.style.setProperty('--crt-px', `${px}px`);
  document.documentElement.style.setProperty('--crt-row', `${row}px`);
}

let watching = false;
effect(() => {
  const on = crt.value;
  try { localStorage.setItem(KEY, on ? 'on' : 'off'); } catch { /* private mode: not remembered */ }
  if (typeof document === 'undefined') return;
  if (on) {
    setSizes();
    if (!watching) { watching = true; window.addEventListener('resize', setSizes); }
  }
  document.documentElement.classList.toggle('crt', on);
});
