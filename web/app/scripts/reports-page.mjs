// The /reports page (scripts/reports-worker.mjs serves it, after the Access check): the anonymous usage counts first
// (scripts/usage-worker.mjs: every helper install, the last days, the totals), then every bug report newest first, open
// one to see its screenshots, log and job.json, download it. One self-contained page in the site's pit theme
// (DESIGN.md). Every word in a report came from someone's browser: text goes in through textContent only, pictures
// only as JPEG or PNG blobs.
//
// FONTS: the site's own font files (hashed names in dist/assets), filled in by scripts/cf-output.mjs at build time.
const FONTS = /*FONTS*/{};

const face = (family, weight, url) => (url
  ? `@font-face{font-family:'${family}';font-weight:${weight};font-style:normal;font-display:swap;src:url(${url}) format('woff2')}`
  : '');

const CSS = `
${face('Pixelify Sans', 700, FONTS.pixel)}
${face('Barlow', 400, FONTS.body)}
${face('Barlow Semi Condensed', 600, FONTS.label)}
:root{--pit-0:#0e0a07;--pit-1:#17110c;--pit-2:#201811;--pit-3:#2a2017;--seam:#3a2c20;--seam-2:#54412f;--bone:#f1e6cc;
--bone-2:#cdbd9c;--bone-3:#a3927a;--gold:#e9b84b;--gold-2:#ffd36b;--gold-ink:#2a1c08;--ember:#ff7c48;--bad:#ff6f5e;--ok:#95d47f;
--display:'Pixelify Sans','Barlow Semi Condensed',system-ui,sans-serif;--label:'Barlow Semi Condensed','Barlow',system-ui,sans-serif;
--body:'Barlow',system-ui,sans-serif;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;background:radial-gradient(120% 60% at 50% -10%,rgba(233,184,75,.10),transparent 60%),var(--pit-0);
color:var(--bone);font:400 .9375rem/1.5 var(--body)}
header{display:flex;align-items:baseline;gap:12px;padding:20px 24px 12px;border-bottom:1px solid var(--seam)}
h1{font:700 1.5rem/1 var(--display);margin:0;letter-spacing:.02em}
.count{font:600 .875rem var(--label);color:var(--gold-ink);background:var(--gold);border-radius:999px;padding:2px 10px}
.sub{color:var(--bone-3);font:600 .8125rem var(--label);margin-left:auto}
main{display:grid;grid-template-columns:minmax(320px,44%) 1fr;gap:16px;padding:16px 24px 32px;align-items:start}
@media (max-width:900px){main{grid-template-columns:1fr}}
.panel{background:linear-gradient(var(--pit-2),var(--pit-1));border:1px solid var(--seam);border-radius:6px;
box-shadow:inset 0 1px 0 rgba(241,230,204,.05),4px 4px 0 rgba(0,0,0,.35)}
ol{list-style:none;margin:0;padding:4px}
li button{all:unset;box-sizing:border-box;display:grid;grid-template-columns:auto 1fr;gap:2px 10px;width:100%;padding:10px 12px;
border-radius:4px;cursor:pointer}
li button:hover{background:var(--pit-3)}
li button:focus-visible{outline:2px solid var(--gold);outline-offset:-2px}
li button[aria-current=true]{background:var(--pit-3);box-shadow:inset 3px 0 0 var(--gold)}
.when{font:600 .875rem var(--label);color:var(--bone-2);white-space:nowrap}
.tags{display:flex;gap:6px;justify-content:flex-end;flex-wrap:wrap}
.tag{font:600 .75rem var(--label);padding:1px 7px;border-radius:3px;background:var(--pit-0);border:1px solid var(--seam-2);color:var(--bone-2)}
.tag.kind{color:var(--gold-2);border-color:#6a5222}
.tag.test{color:var(--pit-0);background:var(--bone-3);border-color:var(--bone-3)}
.line{grid-column:1/-1;color:var(--bone);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.line.none{color:var(--bone-3);font-style:italic}
.detail{padding:16px 18px;min-height:240px;position:sticky;top:12px}
.detail h2{font:600 1.1875rem/1.35 var(--label);margin:0 0 10px;color:var(--bone)}
.facts{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 14px}
.btn{all:unset;cursor:pointer;font:600 .875rem var(--label);color:var(--gold-ink);background:var(--gold);padding:7px 14px;
clip-path:polygon(4px 0,calc(100% - 4px) 0,100% 4px,100% calc(100% - 4px),calc(100% - 4px) 100%,4px 100%,0 calc(100% - 4px),0 4px)}
.btn:hover{background:var(--gold-2)}
.btn:focus-visible{outline:2px solid var(--bone)}
h3{font:600 .8125rem var(--label);text-transform:uppercase;letter-spacing:.08em;color:var(--bone-3);margin:18px 0 8px}
.shots{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:8px}
.shots a{display:block;border:1px solid var(--seam);border-radius:4px;overflow:hidden;background:var(--pit-0)}
.shots img{display:block;width:100%;aspect-ratio:16/10;object-fit:cover;object-position:top}
.shots span{display:block;font:600 .75rem var(--label);color:var(--bone-3);padding:3px 6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
pre{margin:0;max-height:360px;overflow:auto;background:var(--pit-0);border:1px solid var(--seam);border-radius:4px;padding:10px 12px;
font:.8125rem/1.45 ui-monospace,SFMono-Regular,Consolas,monospace;color:var(--bone-2);white-space:pre-wrap;word-break:break-word}
.empty{color:var(--bone-3);padding:40px 16px;text-align:center;font:600 .9375rem var(--label)}
.usage{padding:16px 24px 0}
.usage h2{font:700 1.125rem/1 var(--display);margin:0 0 12px;letter-spacing:.02em}
.usage h3{margin:18px 0 8px}
.stats{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
.stat{padding:10px 12px}
.stat b{display:block;font:700 1.5rem/1.1 var(--display);color:var(--gold-2)}
.stat span{font:600 .8125rem var(--label);color:var(--bone-3)}
.tablewrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font:400 .875rem/1.35 var(--body)}
th{font:600 .75rem var(--label);text-transform:uppercase;letter-spacing:.06em;color:var(--bone-3);text-align:left;padding:8px 10px;
border-bottom:1px solid var(--seam);white-space:nowrap}
td{padding:7px 10px;border-bottom:1px solid var(--seam);white-space:nowrap}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
tr.mine td{color:var(--bone-3)}
.who{font:600 .875rem var(--label)}
.who.named{color:var(--gold-2)}
.id{font:.75rem ui-monospace,SFMono-Regular,Consolas,monospace;color:var(--bone-3)}
.err{color:var(--bad)}
`;

// The page's script. Kept plain (no build step): a small zip reader (stored and deflated entries, as helper/bugreport.py
// writes them) over DecompressionStream, and DOM built with textContent.
const JS = `
const $ = (t, cls, text) => { const e = document.createElement(t); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const list = document.getElementById('list'), detail = document.getElementById('detail'), count = document.getElementById('count');
const fileUrl = (k) => '/api/reports/file?key=' + encodeURIComponent(k);
const when = (t) => t ? new Date(t).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '?';
const size = (n) => n == null ? '' : n < 1024 ? n + ' B' : n < 1048576 ? (n / 1024).toFixed(0) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
let urls = [];

const MAX_ENTRY = 40 * 1024 * 1024, MAX_TOTAL = 120 * 1024 * 1024, MAX_FILES = 400;
let budget = MAX_TOTAL;   // bytes all entries of the open report may still unpack to (reset per report)
async function inflate(raw, usize) {
  const r = new Blob([raw]).stream().pipeThrough(new DecompressionStream('deflate-raw')).getReader();
  const parts = []; let n = 0;
  for (;;) {
    const { done, value } = await r.read(); if (done) break;
    n += value.length; if (n > usize || n > MAX_ENTRY || n > budget) { await r.cancel(); return null; }
    parts.push(value);
  }
  const out = new Uint8Array(n); let o = 0; for (const p of parts) { out.set(p, o); o += p.length; }
  budget -= n;
  return out;
}

async function unzip(buf) {
  const v = new DataView(buf), u8 = new Uint8Array(buf), out = [];
  let e = -1;
  for (let i = buf.byteLength - 22; i >= Math.max(0, buf.byteLength - 65557); i--) if (v.getUint32(i, true) === 0x06054b50) { e = i; break; }
  if (e < 0) throw new Error('not a zip');
  let p = v.getUint32(e + 16, true);
  const n = Math.min(v.getUint16(e + 10, true), MAX_FILES), dec = new TextDecoder();
  budget = MAX_TOTAL;
  for (let i = 0; i < n && v.getUint32(p, true) === 0x02014b50; i++) {
    const method = v.getUint16(p + 10, true), csize = v.getUint32(p + 20, true), usize = v.getUint32(p + 24, true);
    const nl = v.getUint16(p + 28, true), xl = v.getUint16(p + 30, true), cl = v.getUint16(p + 32, true), off = v.getUint32(p + 42, true);
    const name = dec.decode(u8.subarray(p + 46, p + 46 + nl));
    p += 46 + nl + xl + cl;
    const start = off + 30 + v.getUint16(off + 26, true) + v.getUint16(off + 28, true);
    const raw = u8.subarray(start, start + csize);
    // a report comes from anyone: an entry that claims to unpack past MAX_ENTRY is not opened (a deflate bomb), and the
    // stream stops at its claimed size whatever it really holds
    out.push({ name, get: async () => usize > MAX_ENTRY || csize > MAX_ENTRY ? null : method === 0 ? raw
      : method === 8 ? await inflate(raw, usize)
      : null });
  }
  return out;
}

function text(title, body) { detail.append($('h3', '', title), $('pre', '', body)); }

async function open(r, btn) {
  for (const b of list.querySelectorAll('button')) b.setAttribute('aria-current', String(b === btn));
  urls.forEach(URL.revokeObjectURL); urls = [];
  detail.replaceChildren($('h2', '', r.line || 'No error line'));
  const facts = $('div', 'facts');
  facts.append($('span', 'tag', when(r.time)));
  if (r.helper) facts.append($('span', 'tag', 'helper v' + r.helper.replace(/^v/, '')));
  if (r.kind) facts.append($('span', 'tag kind', r.kind));
  if (r.job) facts.append($('span', 'tag', 'job ' + r.job));
  if (r.bytes != null) facts.append($('span', 'tag', size(r.bytes)));
  if (r.test) facts.append($('span', 'tag test', 'test'));
  const dl = $('a', 'btn', r.zip ? 'Download zip' : 'Download JSON'); dl.href = fileUrl(r.key); dl.download = r.key.slice(8);
  facts.append(dl);
  detail.append(facts);
  const wait = $('p', 'empty', 'Opening…'); detail.append(wait);
  try {
    const res = await fetch(fileUrl(r.key), { credentials: 'same-origin' });
    if (!res.ok) throw new Error('the site answered ' + res.status);
    const buf = await res.arrayBuffer();
    wait.remove();
    if (!r.zip) {
      const j = JSON.parse(new TextDecoder().decode(buf));
      if (j.technical) text('More info', j.technical);
      if (j.job && j.job.log) text('Log', j.job.log.join('\\n'));
      text('Report', JSON.stringify(j, null, 1));
      return;
    }
    const files = await unzip(buf), dec = new TextDecoder();
    const pics = files.filter((f) => /\\.(jpe?g|png)$/i.test(f.name));
    if (pics.length) {
      detail.append($('h3', '', 'Screenshots (' + pics.length + ')'));
      const g = $('div', 'shots'); detail.append(g);
      for (const f of pics) {
        const bytes = await f.get(); if (!bytes) continue;
        const u = URL.createObjectURL(new Blob([bytes], { type: /png$/i.test(f.name) ? 'image/png' : 'image/jpeg' })); urls.push(u);
        const a = $('a'); a.href = u; a.target = '_blank'; a.rel = 'noopener';
        const img = $('img'); img.src = u; img.alt = f.name; img.loading = 'lazy';
        a.append(img, $('span', '', f.name)); g.append(a);
      }
    }
    for (const name of ['log.txt', 'job.json', 'report.json']) {
      const f = files.find((x) => x.name === name); if (!f) continue;
      const b = await f.get(); if (b) text(name, dec.decode(b));
    }
    for (const f of files) {
      if (['log.txt', 'job.json', 'report.json'].includes(f.name) || /\\.(jpe?g|png|yankai)$/i.test(f.name) || !/\\.(txt|json|log|csv)$/i.test(f.name)) continue;
      const b = await f.get(); if (b) text(f.name, dec.decode(b));
    }
  } catch (err) { wait.className = 'empty err'; wait.textContent = 'Could not open it: ' + err.message; }
}

// the usage counts: totals, every helper install (the owner's own named, as labelled with scripts/usage-db.sh), the days
const usageEl = document.getElementById('usage');
const num = (v) => v == null ? '0' : String(Math.round(Number(v)));
const hours = (s) => !s ? '0' : s < 3600 ? Math.round(s / 60) + ' min' : (s / 3600).toFixed(1) + ' h';
const day = (t) => t ? new Date(t).toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) : '?';
function table(heads, rows) {
  const w = $('div', 'tablewrap'), t = $('table'), hr = $('tr');
  for (const [h, n] of heads) { const th = $('th', n ? 'n' : '', h); hr.append(th); }
  const thead = $('thead'); thead.append(hr); t.append(thead);
  const tb = $('tbody'); for (const r of rows) tb.append(r); t.append(tb); w.append(t); return w;
}
function cells(tr, vals) { for (const [v, n] of vals) { const td = $('td', n ? 'n' : ''); if (v instanceof Node) td.append(v); else td.textContent = v; tr.append(td); } return tr; }
(async () => {
  try {
    const res = await fetch('/api/reports/usage', { credentials: 'same-origin' });
    if (!res.ok) throw new Error('the site answered ' + res.status);
    const u = await res.json();
    const tot = (src, kind, f = 'n') => u.totals.filter((r) => r.src === src && r.kind === kind).reduce((a, r) => a + (r[f] || 0), 0);
    const week = new Date(Date.now() - 7 * 86400e3).toISOString();
    const people = u.installs.filter((i) => !i.label);
    const stats = $('div', 'stats');
    for (const [v, what] of [
      [u.installs.length, 'helper installs (' + people.length + ' not named)'],
      [u.installs.filter((i) => i.last >= week).length, 'helpers used in 7 days'],
      [tot('helper', 'search') + tot('site', 'search'), 'searches (' + tot('site', 'search') + ' in the browser)'],
      [tot('helper', 'harvest'), 'harvests (' + tot('helper', 'harvest', 'auto') + ' auto)'],
      [tot('helper', 'apply'), 'layouts written'],
      [tot('site', 'download') - tot('site', 'download', 'updates'), 'helper downloads (+' + tot('site', 'download', 'updates') + ' self-updates)'],
      [tot('site', 'visit', 'ids'), 'site visitors (' + tot('site', 'visit') + ' visits)'],
    ]) { const c = $('div', 'panel stat'); c.append($('b', '', num(v)), $('span', '', what)); stats.append(c); }
    usageEl.append(stats);
    usageEl.append($('h3', '', 'Helper installs'));
    usageEl.append(u.installs.length ? table(
      [['Who'], ['Version'], ['First seen'], ['Last seen'], ['Starts', 1], ['Searches', 1], ['Search time', 1], ['Harvests', 1], ['Auto', 1], ['Applied', 1]],
      u.installs.map((i) => {
        const who = $('span', i.label ? 'who named' : 'who id', i.label || i.id.slice(0, 8));
        who.title = i.id + (i.mode ? ' (' + i.mode + ' mode)' : '');
        return cells($('tr', i.label ? 'mine' : ''), [[who], [i.version ? 'v' + i.version : '?'], [day(i.first)], [when(i.last)], [num(i.starts), 1],
          [num(i.searches), 1], [hours(i.searchSecs), 1], [num(i.harvests), 1], [num(i.autoHarvests), 1], [num(i.applies), 1]]);
      })) : $('p', 'empty', 'No helper has counted anything yet'));
    const byDay = new Map();
    for (const r of u.days) {
      const d = byDay.get(r.day) || {}; byDay.set(r.day, d);
      const k = r.src + ':' + r.kind; d[k] = (d[k] || 0) + r.n; d[k + ':ids'] = r.ids; d[k + ':auto'] = r.auto; d[k + ':updates'] = r.updates;
    }
    usageEl.append($('h3', '', 'Last days (UTC)'));
    usageEl.append(byDay.size ? table(
      [['Day'], ['Visitors', 1], ['Downloads', 1], ['Helpers', 1], ['Searches', 1], ['Harvests', 1], ['Auto', 1], ['Applied', 1]],
      [...byDay.entries()].slice(0, 21).map(([k, d]) => cells($('tr'), [[k], [num(d['site:visit:ids']), 1],
        [num((d['site:download'] || 0) - (d['site:download:updates'] || 0)), 1], [num(d['helper:start:ids']), 1],
        [num((d['helper:search'] || 0) + (d['site:search'] || 0)), 1], [num(d['helper:harvest']), 1], [num(d['helper:harvest:auto']), 1],
        [num(d['helper:apply']), 1]]))) : $('p', 'empty', 'Nothing counted yet'));
  } catch (err) { usageEl.append($('p', 'empty err', 'Could not load the usage counts: ' + err.message)); }
})();

(async () => {
  try {
    const res = await fetch('/api/reports', { credentials: 'same-origin' });
    if (!res.ok) throw new Error('the site answered ' + res.status);
    const { reports } = await res.json();
    count.textContent = String(reports.length);
    if (!reports.length) { list.replaceChildren($('li', 'empty', 'No reports yet')); return; }
    list.replaceChildren(...reports.map((r) => {
      const li = $('li'), b = $('button'); b.type = 'button';
      const tags = $('span', 'tags');
      if (r.test) tags.append($('span', 'tag test', 'test'));
      if (r.kind) tags.append($('span', 'tag kind', r.kind));
      if (r.helper) tags.append($('span', 'tag', 'v' + r.helper.replace(/^v/, '')));
      b.append($('span', 'when', when(r.time)), tags, $('span', r.line ? 'line' : 'line none', r.line || 'no error line'));
      b.title = r.line || r.key;
      b.addEventListener('click', () => open(r, b));
      li.append(b); return li;
    }));
    list.querySelector('button').click();
  } catch (err) { list.replaceChildren($('li', 'empty err', 'Could not load the reports: ' + err.message)); }
})();
`;

export function page(nonce) {
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>Usage and bug reports · BALL x PIT Planner</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml"><style nonce="${nonce}">${CSS}</style></head>
<body><section class="usage" id="usage" aria-label="Usage"><h2>Usage</h2></section>
<header><h1>Bug reports</h1><span class="count" id="count">…</span><span class="sub">newest first · private</span></header>
<main><section class="panel"><ol id="list"><li class="empty">Loading…</li></ol></section>
<section class="panel detail" id="detail" aria-live="polite"><p class="empty">Pick a report</p></section></main>
<script nonce="${nonce}">${JS}</script></body></html>`;
}
