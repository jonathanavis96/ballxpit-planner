// Stands in for '@ballxpit/engine-wasm' when engine-rs/wasm/pkg-web is not built (no Rust toolchain; vite.config.ts).
// The Rust engine is the default (flags.ts); with this stub it fails to load and every worker falls back to web/engine.
export async function loadEngine(): Promise<never> {
  throw new Error('engine-rs/wasm/pkg-web is not built (cd web/app && npm run wasm)');
}
