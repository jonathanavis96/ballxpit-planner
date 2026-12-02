import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';
import { fileURLToPath } from 'node:url';

// web/engine from its sources (no separate build step): '@ballxpit/engine' and its game data
const engineDir = fileURLToPath(new URL('../engine/', import.meta.url));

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
    ],
  },
  worker: { format: 'es' },
  build: { outDir: 'dist', target: 'es2022', assetsInlineLimit: 0 },
  server: { port: 5173, strictPort: false, proxy: adapter },
  preview: { port: 4173, proxy: adapter },
});
