import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

// web/engine from its sources (no separate build step): '@ballxpit/engine' and its game data
const engineDir = fileURLToPath(new URL('../engine/', import.meta.url));
// engine-rs in WebAssembly (the default engine: src/engine/flags.ts): built by engine-rs/wasm/build.sh, which
// `npm run build` runs first when the Rust toolchain is there (scripts/ensure-wasm.mjs). Without the built package the
// alias points at a stub that fails to load, so every worker falls back to web/engine (and the footer says so).
const wasmDir = fileURLToPath(new URL('../../engine-rs/wasm/js/', import.meta.url));
const wasmBuilt = existsSync(fileURLToPath(new URL('../../engine-rs/wasm/pkg-web/bxp_wasm.js', import.meta.url)));
const wasmEntry = wasmBuilt ? wasmDir + 'web.mjs' : fileURLToPath(new URL('./src/engine/engine-wasm-missing.ts', import.meta.url));

// The app runs web/engine in Web Workers (src/engine/local.ts). /api still goes to the Python adapter
// (web/app/adapter/adapter.py) for anyone who switches src/engine/index.ts back to it; the built site itself makes
// no requests except to the local helper on 127.0.0.1:8766.
const adapter = { '/api': { target: 'http://127.0.0.1:8770', changeOrigin: false } };

export default defineConfig({
  plugins: [preact()],
  resolve: {
    alias: [
      { find: '@ballxpit/engine/data/gamedata.json', replacement: engineDir + 'data/gamedata.json' },
      { find: /^@ballxpit\/engine$/, replacement: engineDir + 'index.ts' },
      { find: /^@ballxpit\/engine-wasm$/, replacement: wasmEntry },
    ],
  },
  worker: { format: 'es' },
  build: { outDir: 'dist', target: 'es2022', assetsInlineLimit: 0 },
  server: { port: 5173, strictPort: false, proxy: adapter },
  preview: { port: 4173, proxy: adapter },
});
