// Build engine-rs/wasm/pkg-web (the Rust engine in WebAssembly, the app's default engine: src/engine/flags.ts) when it
// is missing or older than the Rust sources; --force always builds. Needs the Rust toolchain (rustup, the
// wasm32-unknown-unknown target, wasm-bindgen-cli 0.2.108; engine-rs/README.md). Without it `npm run build` still
// succeeds, with a warning: the app is built with a stub there and every worker falls back to web/engine, saying so.
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const rs = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..', 'engine-rs');
const pkg = join(rs, 'wasm', 'pkg-web', 'bxp_wasm_bg.wasm');

function newest(dir) {
  let t = 0;
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, e.name);
    if (e.isDirectory()) t = Math.max(t, newest(p));
    else if (/\.(rs|toml)$/.test(e.name)) t = Math.max(t, statSync(p).mtimeMs);
  }
  return t;
}

if (!existsSync(join(rs, 'Cargo.lock'))) {
  // the public repository has no engine-rs/: vite.config.ts builds with the web/engine search only
  console.log('no engine-rs/ here: the app is built with the web/engine search only');
  process.exit(0);
}

const src = Math.max(newest(join(rs, 'engine', 'src')), newest(join(rs, 'wasm', 'src')), statSync(join(rs, 'Cargo.lock')).mtimeMs);
if (process.argv.includes('--force') || !existsSync(pkg) || statSync(pkg).mtimeMs < src) {
  console.log('building the WebAssembly engine (engine-rs/wasm/build.sh)');
  const env = { ...process.env, PATH: `${join(homedir(), '.cargo', 'bin')}:${process.env.PATH ?? ''}` };
  try {
    execFileSync('bash', [join(rs, 'wasm', 'build.sh')], { stdio: 'inherit', env });
  } catch (err) {
    if (process.argv.includes('--force')) throw err;
    console.warn(`WebAssembly engine not built (${err.message.split('\n')[0]}): ` +
      (existsSync(pkg) ? 'using the older engine-rs/wasm/pkg-web' : 'the app is built without it and runs on web/engine (the fallback)'));
  }
} else {
  console.log('WebAssembly engine up to date (engine-rs/wasm/pkg-web)');
}
