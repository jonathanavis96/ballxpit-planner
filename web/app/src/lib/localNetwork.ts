// Chrome and Edge's Local Network Access rule: a page served from the internet (https://ballxpit.alldonesites.com) may
// fetch the helper on 127.0.0.1 only once the player allows it ("access other apps and services on this device").
// The browser asks the first time the page reaches for the helper; a player who misses or blocks that prompt sees the
// helper as not answering, although it is running and its CORS preflight is right. This module tells the page whether
// the rule applies and what to say about it.

/** The permission's state, as far as this browser says: 'unknown' when it does not know the permission at all. */
export type LocalNetworkState = 'granted' | 'prompt' | 'denied' | 'unknown';

// Chrome 142 shipped one permission, 'local-network-access'; later versions split it into 'loopback-network'
// (127.0.0.1, what the helper needs) and 'local-network'. Ask for the names in that order.
const NAMES = ['loopback-network', 'local-network-access', 'local-network'];

interface Env {
  permissions?: { query(d: { name: string }): Promise<{ state: string }> };
  userAgent?: string;
  brands?: { brand: string }[];
  protocol?: string;
  hostname?: string;
}

const browserEnv = (): Env => {
  const nav = (globalThis as { navigator?: Navigator & { userAgentData?: { brands?: { brand: string }[] } } }).navigator;
  const loc = (globalThis as { location?: Location }).location;
  return {
    permissions: nav?.permissions as Env['permissions'],
    userAgent: nav?.userAgent,
    brands: nav?.userAgentData?.brands,
    protocol: loc?.protocol,
    hostname: loc?.hostname,
  };
};

/** Chrome, Edge and the other Chromium browsers, the ones with the rule. */
export function isChromium(env: Env = browserEnv()): boolean {
  if (env.brands?.some((b) => /Chromium|Google Chrome|Microsoft Edge/.test(b.brand))) return true;
  return /(Chrome|Chromium|Edg)\//.test(env.userAgent ?? '');
}

/** The page comes from the internet, so reaching 127.0.0.1 crosses into this device: the rule applies. A page served
 *  from this PC (npm run dev, the helper's own address) is on the loopback already. */
export function isPublicPage(env: Env = browserEnv()): boolean {
  const h = (env.hostname ?? '').replace(/^\[|\]$/g, '');
  if (h === '' || h === 'localhost' || h.endsWith('.localhost') || h === '::1' || /^127\./.test(h)) return false;
  return env.protocol === 'https:' || env.protocol === 'http:';
}

/** Whether the rule applies to this page in this browser. */
export const ruleApplies = (env: Env = browserEnv()) => isChromium(env) && isPublicPage(env);

/** The permission's state, asked of navigator.permissions under each name it has had. */
export async function localNetworkState(env: Env = browserEnv()): Promise<LocalNetworkState> {
  if (!env.permissions?.query) return 'unknown';
  for (const name of NAMES) {
    try {
      const s = (await env.permissions.query({ name })).state;
      if (s === 'granted' || s === 'prompt' || s === 'denied') return s;
    } catch { /* this browser does not know that name: try the next */ }
  }
  return 'unknown';
}

/** Where the setting lives, for a player who blocked it (or closed the prompt). */
export const REALLOW =
  'click the icon left of the address bar, open Site settings and set "Local network access" to Allow';

/** Shown before the first connect, while the browser has not been allowed yet. */
export function beforeConnectHint(state: LocalNetworkState, env: Env = browserEnv()): string | null {
  if (!ruleApplies(env) || state === 'granted') return null;
  if (state === 'denied') return `This browser is set to block this page from reaching apps on this PC, so it cannot reach the helper. To allow it, ${REALLOW}, then double-click the helper again.`;
  return 'Chrome and Edge will ask to let this site access other apps and services on this device: click Allow. ' +
    'That is how the page talks to the helper on 127.0.0.1; it reaches nothing else.';
}

/** The message for a helper that did not answer: the browser's rule is the likely cause when it applies and the
 *  permission is not known to be granted; otherwise the helper's own message (`plain`). */
export function offlineMessage(plain: string, state: LocalNetworkState, env: Env = browserEnv()): string {
  if (!ruleApplies(env) || state === 'granted') return plain;
  if (state === 'denied') return `This browser is blocking the page from reaching the helper on this PC (Local network access is set to Block). To allow it, ${REALLOW}, then press Try again.`;
  return 'The helper did not answer. The likely cause: Chrome or Edge asked to let this site access apps on this device and it was not allowed. ' +
    `If you saw that prompt, press Try again and click Allow. If you blocked it, ${REALLOW}, then press Try again. ` +
    'If the prompt never showed, check the helper window is still open.';
}
