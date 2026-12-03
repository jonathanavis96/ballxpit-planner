// Build engine-rs/wasm/pkg-web and pkg-node (the Rust engine in WebAssembly: the app's only engine) when they are
// missing or older than the Rust sources; --force always builds. Needs the Rust toolchain (rustup, the
// wasm32-unknown-unknown target, wasm-bindgen-cli 0.2.108; engine-rs/README.md). Without it, and without an already
// built package, it fails: the app has no other engine.
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const rs = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..', 'engine-rs');
const pkgs = [join(rs, 'wasm', 'pkg-web', 'bxp_wasm_bg.wasm'), join(rs, 'wasm', 'pkg-node', 'bxp_wasm_bg.wasm')];

function newest(dir) {
  let t = 0;
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, e.name);
    if (e.isDirectory()) t = Math.max(t, newest(p));
    else if (/\.(rs|toml)$/.test(e.name)) t = Math.max(t, statSync(p).mtimeMs);
  }
  return t;
}

const src = Math.max(newest(join(rs, 'engine', 'src')), newest(join(rs, 'wasm', 'src')), statSync(join(rs, 'Cargo.lock')).mtimeMs);
const stale = pkgs.filter((p) => !existsSync(p) || statSync(p).mtimeMs < src);
if (process.argv.includes('--force') || stale.length) {
  console.log('building the WebAssembly engine (engine-rs/wasm/build.sh)');
  const env = { ...process.env, PATH: `${join(homedir(), '.cargo', 'bin')}:${process.env.PATH ?? ''}` };
  try {
    execFileSync('bash', [join(rs, 'wasm', 'build.sh')], { stdio: 'inherit', env });
  } catch (err) {
    if (process.argv.includes('--force') || pkgs.some((p) => !existsSync(p))) {
      console.error(`The WebAssembly engine could not be built (${err.message.split('\n')[0]}). Install the Rust toolchain: ` +
        'rustup target add wasm32-unknown-unknown && cargo install wasm-bindgen-cli --version 0.2.108 (engine-rs/README.md).');
      process.exit(1);
    }
    console.warn(`WebAssembly engine not rebuilt (${err.message.split('\n')[0]}): using the older engine-rs/wasm/pkg-*`);
  }
} else {
  console.log('WebAssembly engine up to date (engine-rs/wasm/pkg-web, pkg-node)');
}
