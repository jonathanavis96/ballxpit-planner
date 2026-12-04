// A long search on the site honours its time end to end: one search worker (jobs 1, so it costs one core) for --seconds
// past the old 300 s cap, through the page's own engine (globalThis.ballxpitEngine), on a loaded save:
//   node web/app/scripts/long-search-check.mjs [BASE_URL] [--save FILE] [--seconds 330]
// Prints the budget the page reported, when the last report and the result came, and the progress text format. Exits 1
// when the budget is not the one asked for or the result comes more than 10% late.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const save = resolve(flag('--save', join(root, 'data/raw/save/meta1.yankai')));
const seconds = Number(flag('--seconds', '330'));

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
const browser = await chromium.launch({ executablePath: chromePath() });
const page = await browser.newPage();
await page.goto(`${base}/#/start`);
await page.waitForSelector('.drop');
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/, { timeout: 120_000 });
page.setDefaultTimeout((seconds + 120) * 1000);
const out = await page.evaluate(async (seconds) => {
  const e = globalThis.ballxpitEngine;
  const t0 = performance.now();
  let last = null, reports = 0;
  const r = await e.search({}, [], { seed: 1, seconds, aim: 'human', jobs: 1 }, (p) => { reports++; last = p; }, new AbortController().signal);
  return { total_s: (performance.now() - t0) / 1000, budget_s: last ? last.budgetMs / 1000 : null, lastElapsed_s: last ? last.elapsedMs / 1000 : null,
    reports, iters: r.iters, timing: r.timing ?? null };
}, seconds);
await browser.close();
const ok = out.budget_s === seconds && out.total_s <= seconds * 1.1;
console.log(JSON.stringify({ base, seconds, ok, ...out }, null, 1));
process.exit(ok ? 0 : 1);
