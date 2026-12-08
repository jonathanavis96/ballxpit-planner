// Google Analytics 4 on the site: page views and the main buttons' clicks (any element with data-track="name" sends a
// "name" event when clicked). GA4_ID in links.ts ('' takes it out). Only on the site itself, never in development or
// tests. gtag.js loads off the critical path (on the first interaction, or shortly after load), as on alldonesites.com;
// the commands queue in dataLayer until it does, so the first page view still counts. A blocker that stops it changes
// nothing on the page.
import { GA4_ID, SITE_HOST } from './links';

type Gtag = (...args: unknown[]) => void;
declare global { interface Window { dataLayer?: unknown[]; gtag?: Gtag } }

let started = false;

/** The id when it is a GA4 measurement id, else ''. */
export function measurementId(id: string = GA4_ID): string {
  return /^G-[A-Z0-9]{4,16}$/.test(id) ? id : '';
}

export function track(name: string, params: Record<string, string | number | boolean> = {}): void {
  if (!started || !/^[a-z][a-z0-9_]{0,39}$/.test(name)) return;
  window.gtag?.('event', name, params);
}

export function startAnalytics(): void {
  const id = measurementId();
  // the site itself, and never an automated browser (our own checks: navigator.webdriver), as lib/usage counts
  if (started || !id || typeof window === 'undefined' || location.hostname !== SITE_HOST || navigator.webdriver) return;
  started = true;
  window.dataLayer = window.dataLayer || [];
  // gtag must push the arguments object itself (gtag.js reads it as such), not an array
  // eslint-disable-next-line prefer-rest-params
  window.gtag = function gtag() { window.dataLayer!.push(arguments); } as Gtag;
  window.gtag('js', new Date());
  window.gtag('config', id);
  let loaded = false;
  const load = () => {
    if (loaded) return;
    loaded = true;
    const s = document.createElement('script');
    s.async = true;
    s.src = `https://www.googletagmanager.com/gtag/js?id=${id}`;
    document.head.appendChild(s);
  };
  const first = ['pointerdown', 'keydown', 'scroll', 'touchstart'];
  const onFirst = () => { first.forEach((e) => removeEventListener(e, onFirst)); load(); };
  first.forEach((e) => addEventListener(e, onFirst, { passive: true, once: true }));
  const later = () => ('requestIdleCallback' in window ? requestIdleCallback(load, { timeout: 3000 }) : setTimeout(load, 2500));
  if (document.readyState === 'complete') later(); else addEventListener('load', later, { once: true });
  // the main buttons: data-track="name" on a button or link
  addEventListener('click', (e) => {
    const el = (e.target as Element | null)?.closest?.('[data-track]');
    const name = el?.getAttribute('data-track');
    if (name) track(name);
  }, { capture: true, passive: true });
}
