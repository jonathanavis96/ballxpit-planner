// Make the deploy's Build Output from dist/ (.cloudflare/output/v1, deployed with `cf deploy --prebuilt`).
//
//   node scripts/cf-output.mjs            after npm run fetch-helper && npm run build
//
// Workers static assets take at most 25 MiB a file, and the helper .exe is bigger (NumPy and SciPy read the game's
// screen). So the .exe goes up in parts, and a small Worker (scripts/helper-worker.mjs) answers /download/
// ballxpit-helper.exe by streaming the parts one after another. Every other file is served as an asset without running
// any code; a path with no asset falls to the same Worker, which answers the 404 uncached. The parts and the Worker go live in one version, so they always belong together.
import { createHash } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const APP = join(dirname(fileURLToPath(import.meta.url)), '..');
const PART = 20 * 1024 * 1024;
const MAX_ASSET = 25 * 1024 * 1024;
const EXE = 'download/ballxpit-helper.exe';

const { default: config } = await import(join(APP, 'cloudflare.config.ts'));
const out = join(APP, '.cloudflare', 'output', 'v1');
const worker = join(out, 'workers', 'default');
const assets = join(worker, 'assets');
rmSync(out, { recursive: true, force: true });
mkdirSync(join(worker, 'bundle'), { recursive: true });
cpSync(join(APP, 'dist'), assets, { recursive: true });

const exePath = join(assets, EXE);
if (!existsSync(exePath)) throw new Error(`cf-output: dist/${EXE} is missing (npm run fetch-helper, then npm run build)`);
const exe = readFileSync(exePath);
rmSync(exePath);
const sha256 = createHash('sha256').update(exe).digest('hex');
const parts = [];
for (let i = 0; i * PART < exe.length; i++) {
  const bytes = exe.subarray(i * PART, (i + 1) * PART);
  const path = `/download/parts/${sha256.slice(0, 16)}-${i}.bin`;
  mkdirSync(join(assets, 'download', 'parts'), { recursive: true });
  writeFileSync(join(assets, path), bytes);
  parts.push({ path, size: bytes.length });
}
if (parts.some((p) => p.size > MAX_ASSET)) throw new Error('cf-output: a part is over the 25 MiB asset limit');

cpSync(join(APP, 'scripts', 'helper-worker.mjs'), join(worker, 'bundle', 'helper-worker.mjs'));
writeFileSync(join(worker, 'bundle', 'helper-file.mjs'),
  `export const FILE = ${JSON.stringify({ sha256, size: exe.length, parts }, null, 1)};\n`);
writeFileSync(join(out, 'config.json'), JSON.stringify({ producer: { name: 'cf-output.mjs', version: '1' }, buildContext: { isPreview: false } }));
writeFileSync(join(worker, 'worker.config.json'), JSON.stringify({
  ...config.worker,
  assets: { runWorkerFirst: [`/${EXE}`, '/api/bug-report'] },
  // BUGS: the KV namespace ballxpit-bug-reports, where the Report a bug button's reports go (scripts/bug-reports.sh reads
  // them; R2 is not enabled on the account, KV is on the free plan)
  env: { ASSETS: { type: 'assets' }, BUGS: { type: 'kv_namespace', namespace_id: '58d32372e5724d32931049cb4cfa5fc5' } },
  manifest: {
    type: 'complete',
    mainModule: 'helper-worker.mjs',
    modules: { 'helper-worker.mjs': { type: 'esm' }, 'helper-file.mjs': { type: 'esm' } },
  },
}, null, 1));
console.log(`cf-output: ${EXE} ${exe.length} bytes sha256 ${sha256} in ${parts.length} part(s)`);
