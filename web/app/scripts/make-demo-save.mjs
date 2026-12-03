// Freeze a save as the demo town (Try the demo on the start screen):
//   node web/app/scripts/make-demo-save.mjs SAVE.yankai
// Copies the save, byte for byte, to web/app/src/data/demo-town.yankai after checking it holds nothing personal.
// A BALL x PIT save (Sirenix Odin binary, MetaSaveData) stores numbers, the game's own type and field names, and no
// player name, Steam id or file path; this refuses any save whose text runs say otherwise. The bytes are not
// rewritten: the save writer checks a save by re-reading it, so the demo must be a file the game itself wrote.
// src/lib/demo.test.ts runs the same check on the committed fixture.
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const out = join(here, '../src/data/demo-town.yankai');
const src = process.argv[2];
if (!src) { console.error('usage: node scripts/make-demo-save.mjs SAVE.yankai'); process.exit(2); }

/** Text runs in the file: ASCII (4+ characters) and UTF-16LE, which is how Odin stores names (3+ characters). */
export function textRuns(b) {
  const runs = [];
  let cur = '';
  for (const x of b) { if (x >= 0x20 && x < 0x7f) cur += String.fromCharCode(x); else { if (cur.length >= 4) runs.push(cur); cur = ''; } }
  if (cur.length >= 4) runs.push(cur);
  for (const off of [0, 1]) {
    cur = '';
    for (let i = off; i + 1 < b.length; i += 2) {
      const c = b[i] | (b[i + 1] << 8);
      if (c >= 0x20 && c < 0x7f) cur += String.fromCharCode(c); else { if (cur.length >= 3) runs.push(cur); cur = ''; }
    }
    if (cur.length >= 3) runs.push(cur);
  }
  return runs;
}
/** A run that could be a path, an address or a name: drive letters, slashes, @, or the names this repo knows. A
 *  field name's run often ends in the byte after it (its length or type tag): that last character is not tested. */
// Generic personal-data markers (drive paths, user folders, e-mail). Private names to check as well come from
// DEMO_PRIVATE_NAMES (comma-separated, set locally), so they never appear in the public tree.
const EXTRA = (process.env.DEMO_PRIVATE_NAMES || '').split(',').map((s) => s.trim()).filter(Boolean);
export const PERSONAL = new RegExp(['[A-Za-z]:\\\\', '\\\\', '\\/', '@', 'users', 'appdata', 'steam', ...EXTRA].join('|'), 'i');
export const personal = (r) => PERSONAL.test(r.slice(0, -1));

const bytes = readFileSync(src);
const bad = [...new Set(textRuns(bytes).filter(personal))];
if (bad.length) {
  console.error(`refused: ${bad.length} text runs look personal:\n  ${bad.slice(0, 20).join('\n  ')}`);
  process.exit(1);
}
writeFileSync(out, bytes);
console.log(`wrote ${out} (${bytes.length} bytes); no names or paths in it`);
