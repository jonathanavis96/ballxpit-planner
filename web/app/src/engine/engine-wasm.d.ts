// engine-rs/wasm/js/web.mjs (the Rust engine in WebAssembly; alias in vite.config.ts): the parts the search worker uses.
declare module '@ballxpit/engine-wasm' {
  export interface WasmSearchEngine {
    name: string;
    search(town: unknown, start: unknown, opts: Record<string, unknown>, onProgress?: (p: unknown) => void): Record<string, unknown>;
  }
  export function loadEngine(gamedata: unknown, wasmUrl?: string): Promise<WasmSearchEngine>;
}
