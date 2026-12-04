// The start page arrives already drawn (scripts/prerender.mjs), so its buttons can be pressed before the script that
// answers them has loaded: that press did nothing, and the second one worked. The inline script in index.html keeps the
// last such press; this repeats it once the page answers.
interface Early { at: number; el: Element; text: string }
declare global { interface Window { __early?: Early | null; __earlyOff?: () => void } }

/** A press this old is no longer what the player is waiting for. */
export const EARLY_MS = 20_000;

/** The button of a kept press in the page as it is now: the same element, or (drawn again) the one that says the same. */
export function earlyTarget(e: Early | null | undefined, now: number, root: ParentNode = document): HTMLElement | null {
  if (!e || now - e.at > EARLY_MS) return null;
  const says = (b: Element) => b.textContent?.trim() === e.text;
  const el = e.el.isConnected && says(e.el) ? e.el : [...root.querySelectorAll('button')].find(says);
  return el && !(el as HTMLButtonElement).disabled ? el as HTMLElement : null;
}

export function repeatEarlyClick() {
  const e = window.__early;
  window.__earlyOff?.();
  window.__early = null;
  earlyTarget(e, Date.now())?.click();
}
