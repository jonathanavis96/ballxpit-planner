import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';
import { fileURLToPath } from 'node:url';

// The engine: engine-rs compiled to WebAssembly (engine-rs/wasm/pkg-web, built by engine-rs/wasm/build.sh, which
// `npm run build` and `npm run dev` run first when the Rust sources are newer: scripts/ensure-wasm.mjs).
const wasmEntry = fileURLToPath(new URL('../../engine-rs/wasm/js/web.mjs', import.meta.url));

// The app runs engine-rs in Web Workers (src/engine/local.ts). /api still goes to the Python adapter
// (web/app/adapter/adapter.py) for anyone who switches src/engine/index.ts back to it; the built site itself makes
// no requests except to the local helper on 127.0.0.1:8766.
const adapter = { '/api': { target: 'http://127.0.0.1:8770', changeOrigin: false } };

export default defineConfig({
  plugins: [preact()],
  resolve: {
    alias: [
      { find: /^@ballxpit\/engine-wasm$/, replacement: wasmEntry },
    ],
  },
  worker: { format: 'es' },
  build: { outDir: 'dist', target: 'es2022', assetsInlineLimit: 0 },
  server: { port: 5173, strictPort: false, proxy: adapter },
  preview: { port: 4173, proxy: adapter },
});
