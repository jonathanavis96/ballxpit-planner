import { defineConfig } from 'vitest/config';
import { fileURLToPath } from 'node:url';

// Unit tests for the page code (state, the Web Worker engine glue) in Node: browser globals are stubbed in
// src/test-setup.ts, Web Workers are faked in the tests that need them. web/engine has its own tests.
const engineDir = fileURLToPath(new URL('../engine/', import.meta.url));

export default defineConfig({
  resolve: {
    alias: [
      { find: '@ballxpit/engine/data/gamedata.json', replacement: engineDir + 'data/gamedata.json' },
      { find: /^@ballxpit\/engine$/, replacement: engineDir + 'index.ts' },
    ],
  },
  test: { include: ['src/**/*.test.ts'], setupFiles: ['src/test-setup.ts'], environment: 'node' },
});
