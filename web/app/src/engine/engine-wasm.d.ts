// engine-rs/wasm/js/web.mjs (the Rust engine in WebAssembly; alias in vite.config.ts): the parts the workers use.
declare module '@ballxpit/engine-wasm' {
  /** The wasm-bindgen class (engine-rs/wasm/src/lib.rs): JSON strings in and out; a town of "" is the one setTown cached. */
  export interface WasmRaw {
    setTown(town: string): void;
    evaluateBlds(town: string, blds: string, base: string, opts: string, launch: string): string;
    harvestViewBlds(town: string, blds: string, base: string, opts: string, launch: string, buildAll: boolean, replay: string): string;
  }
  export interface WasmSearchEngine {
    name: string;
    raw: WasmRaw;
    search(town: unknown, start: unknown, opts: Record<string, unknown>, onProgress?: (p: unknown) => void): Record<string, unknown>;
  }
  export function loadEngine(gamedata: unknown, wasmUrl?: string): Promise<WasmSearchEngine>;
}
