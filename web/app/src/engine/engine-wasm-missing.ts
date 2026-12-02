// Stands in for '@ballxpit/engine-wasm' when engine-rs/wasm/pkg-web is not built (no Rust toolchain; vite.config.ts).
// The Rust search engine is off by default (flags.ts); asking for it here makes the search fall back to web/engine.
export async function loadEngine(): Promise<never> {
  throw new Error('engine-rs/wasm/pkg-web is not built (cd web/app && npm run wasm)');
}
