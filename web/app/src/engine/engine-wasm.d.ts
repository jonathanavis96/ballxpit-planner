// engine-rs/wasm/js/web.mjs (the Rust engine in WebAssembly; alias in vite.config.ts, node.mjs in tests): the calls the
// app makes. engine-rs/wasm/js/engine.mjs wraps the wasm-bindgen class (engine-rs/wasm/src/lib.rs, app.rs): JSON in and
// out; a town of '' is the one setTown cached (the workers set it once per save).
declare module '@ballxpit/engine-wasm' {
  type J = any; // eslint-disable-line @typescript-eslint/no-explicit-any
  export class PlanRefused extends Error {}
  /** A step of a Buy next job (app.rs buyNextStart, buyNextDone, buyNextSkip): the batches newly out, or the result. */
  export interface BuyNextStepJson {
    row?: boolean;
    batches?: { id: number; phase: string; tasks: { w: number; what: string; buy: boolean }[] }[];
    ahead?: number; purchases?: number;
    log: string[];
    done?: J;
  }
  export interface Engine {
    name: string;
    readSaveWithLaunch(bytes: Uint8Array, source?: string): { town: J; launch: J };
    writeSave(original: Uint8Array, plan: unknown): { bytes: Uint8Array; changes: J[]; nBuildings: number };
    checkPlan(original: Uint8Array, plan: unknown): { ok: boolean; changes: J[]; nBuildings: number; reason?: string };
    launchOnly(town: unknown, layout: unknown, opts?: unknown, stepTiles?: number, stepDeg?: number): J;
    search(town: unknown, start: unknown, opts: Record<string, unknown>, onProgress?: (p: unknown) => void): J;
    setTown(town: unknown): void;
    constants(): J;
    typeDefs(): J;
    harvestCadence(town: unknown): J;
    ownedTiles(town: unknown, extraChunks?: [number, number][]): [number, number][];
    appEvaluate(town: unknown, L: unknown, base: unknown, opts: unknown): J;
    moveOrder(town: unknown, L: unknown, base: unknown, budgetMs: number): { ok: boolean; steps: J[]; error: string | null; shortest?: boolean };
    stepOrder(before: unknown, after: unknown, budgetMs: number): { ok: boolean; steps: J[]; error: string | null; shortest?: boolean };
    appAssess(town: unknown, L: unknown, base: unknown, opts: unknown): { rank: [number, number, number]; ring?: number; text: string; leaves?: { sites: string[]; unlocks: string[] } };
    validateBlds(town: unknown, L: unknown): string[];
    appEcon(town: unknown, opts: unknown): J;
    appHarvestView(town: unknown, L: unknown, base: unknown, opts: unknown, buildAll?: boolean, replay?: string | null): J;
    appAimView(town: unknown, L: unknown, base: unknown, opts: unknown): J;
    pocketCheck(town: unknown, L: unknown, opts: unknown, launch?: unknown, runs?: number, mode?: string, buildAll?: boolean): J;
    pocketSpans(paths: [number, number, number][][], shapes?: number[][] | null, box?: number): [number, number, number, number[]][];
    buyNext(town: unknown, opts: unknown, onProgress?: (done: number, total: number, what: string) => void): J;
    reroll(town: unknown, opts: unknown, onProgress?: (done: number, total: number, what: string) => void): J;
    rankPlay(rows: unknown): J;
    /** The rounds of a search run as `jobs` searches, and round 2's searches from round 1's hand-over (engine-rs rounds.rs). */
    roundsPlan(town: '' | unknown, opts: Record<string, unknown>, jobs: number): import('./core').RoundsPlan;
    roundsNext(req: { relay: { k: number; seed: number; handover?: unknown }[]; opts: { iters?: number } }): { note: string; round2: { k: number; seed: number; start: Record<string, { x: number; y: number; rot: number }>; opts: Record<string, unknown> }[] };
    /** The final pick between the searches' bests (engine-rs keep::pick_json): indices best first, the pick, the near tie. */
    pickRows(req: { rows: { rank?: [number, number, number]; total: number; nextMean?: number; red?: boolean; inside?: number; ring?: number }[]; byTotal: boolean }): { order: number[]; pick: number | null; tied: number[] };
    playOrder(town: unknown, opts: unknown, onProgress?: (done: number, total: number, what: string) => void): J;
    buyNextStart(town: unknown, opts: unknown): BuyNextStepJson;
    buyNextDone(id: number, i: number, done: string): BuyNextStepJson;
    buyNextSkip(id: number, i: number): BuyNextStepJson;
    buyNextSoFar(details: boolean): J;
    buyNextBatch(id: number): string;
    buyNextLoad(opts: unknown, id: number, batch: string): void;
    buyNextTask(id: number, i: number): string;
    buyNextDrop(id: number): void;
    buyNextTicks(): string[];
  }
  export function loadEngine(gamedata: unknown, wasmUrl?: string): Promise<Engine>;
}
