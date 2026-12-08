import { defineConfig } from 'vite';
import preact from '@preact/preset-vite';
import type { Plugin } from 'vite';
import { fileURLToPath } from 'node:url';

// The engine: engine-rs compiled to WebAssembly (engine-rs/wasm/pkg-web, built by engine-rs/wasm/build.sh, which
// `npm run build` and `npm run dev` run first when the Rust sources are newer: scripts/ensure-wasm.mjs).
const wasmEntry = fileURLToPath(new URL('../../engine-rs/wasm/js/web.mjs', import.meta.url));

// The app runs engine-rs in Web Workers (src/engine/local.ts). /api still goes to the Python adapter
// (web/app/adapter/adapter.py) for anyone who switches src/engine/index.ts back to it; the built site itself makes
// no requests except to the local helper on 127.0.0.1:8766.
const adapter = { '/api': { target: 'http://127.0.0.1:8770', changeOrigin: false } };

// The build's own id, unique to every `vite build` (time and a random part; no git, the public export builds outside a
// checkout of this repository). The page carries it (__BUILD_ID__) and the build writes it to /version.json, so a tab
// left open across a deploy can tell that the site has moved on (src/lib/siteVersion.ts). Under `vite` (dev) and vitest
// it is empty and the check does nothing.
const newBuildId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

/** version.json in the build output's root: {"build": id}. Not for the prerender's server build (its output is thrown away). */
function versionFile(id: string): Plugin {
  return {
    name: 'bxp-version-file',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'version.json', source: `${JSON.stringify({ build: id })}\n` });
    },
  };
}

export default defineConfig(({ command, isSsrBuild }) => {
  const building = command === 'build';
  const id = building ? newBuildId() : '';
  return {
    plugins: [preact(), ...(building && !isSsrBuild ? [versionFile(id)] : [])],
    define: { __BUILD_ID__: JSON.stringify(id) },
    resolve: {
      alias: [
        { find: /^@ballxpit\/engine-wasm$/, replacement: wasmEntry },
      ],
    },
    worker: { format: 'es' },
    build: { outDir: 'dist', target: 'es2022', assetsInlineLimit: 0 },
    server: { port: 5173, strictPort: false, proxy: adapter },
    preview: { port: 4173, proxy: adapter },
  };
});
