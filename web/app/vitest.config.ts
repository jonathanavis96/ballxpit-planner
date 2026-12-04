import { defineConfig } from 'vitest/config';
import { fileURLToPath } from 'node:url';

// Unit tests for the page code (state, the Web Worker engine glue) in Node: browser globals are stubbed in
// src/test-setup.ts, Web Workers are faked in the tests that need them. The engine is engine-rs in WebAssembly for
// Node (engine-rs/wasm/pkg-node, built by `npm test`'s pretest: scripts/ensure-wasm.mjs); engine-rs has its own tests.
const wasmNode = fileURLToPath(new URL('../../engine-rs/wasm/js/node.mjs', import.meta.url));

export default defineConfig({
  resolve: {
    alias: [
      { find: /^@ballxpit\/engine-wasm$/, replacement: wasmNode },
    ],
  },
  test: { include: ['src/**/*.test.ts', 'scripts/**/*.test.mjs'], setupFiles: ['src/test-setup.ts'], environment: 'node' },
});
