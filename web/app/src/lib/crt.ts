// The CRT look (scanlines and a slightly curved screen over the whole page): off by default, remembered between
// visits. The class on <html> switches it; styles/crt.css draws it, and keeps it still when motion is reduced.
import { effect, signal } from '@preact/signals';

const KEY = 'crt';

function readStored(): boolean {
  try { return localStorage.getItem(KEY) === 'on'; } catch { return false; }
}

export const crt = signal<boolean>(readStored());

effect(() => {
  const on = crt.value;
  try { localStorage.setItem(KEY, on ? 'on' : 'off'); } catch { /* private mode: not remembered */ }
  if (typeof document !== 'undefined') document.documentElement.classList.toggle('crt', on);
});
