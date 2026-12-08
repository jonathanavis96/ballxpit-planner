// The Rust engine in WebAssembly with web/engine's contract API (docs/contracts.md section 1): the same function
// names and shapes as `@ballxpit/engine`, so a caller can switch with one import. Objects cross the boundary as
// JSON; save bytes as Uint8Array.
//
//   import { createEngine } from "./engine.mjs";
//   const eng = createEngine(wasmModule, gamedataJson);   // wasmModule: pkg-web (after init) or pkg-node
//   const { town, launch } = eng.readSaveWithLaunch(bytes);
//   const s = eng.score(town, eng.layoutOf(town), { launch });
//   const r = eng.search(town, null, { seed: 1, iters: 3000, launch }, (p) => postMessage(p));
//
// node.mjs and web.mjs load the module for Node and for browsers / Web Workers.

export class PlanRefused extends Error {
  constructor(message) {
    super(message);
    this.name = "PlanRefused";
  }
}

const J = (v) => JSON.stringify(v ?? null);
/** A town argument: "" (the one setTown cached) passes through. */
const T = (town) => (town === "" ? "" : J(town));

export function createEngine(wasm, gamedata) {
  const e = new wasm.WasmEngine(typeof gamedata === "string" ? gamedata : JSON.stringify(gamedata));
  const wrap = (f) => {
    try {
      return f();
    } catch (err) {
      const m = typeof err === "string" ? err : err?.message ?? String(err);
      if (m.startsWith("PlanRefused: ")) throw new PlanRefused(m.slice("PlanRefused: ".length));
      throw new Error(m);
    }
  };
  const api = {
    name: "engine-rs (WebAssembly)",
    raw: e,
    readSaveWithLaunch: (bytes, source = "meta1.yankai") => JSON.parse(wrap(() => e.readSaveWithLaunch(bytes, source))),
    readSave: (bytes, source = "meta1.yankai") => api.readSaveWithLaunch(bytes, source).town,
    writeSave(original, plan) {
      const r = wrap(() => e.writeSave(original, J(plan)));
      return { bytes: r.bytes, changes: JSON.parse(r.changes), nBuildings: r.nBuildings };
    },
    checkPlan(original, plan) {
      try {
        const r = api.writeSave(original, plan);
        return { ok: true, changes: r.changes, nBuildings: r.nBuildings };
      } catch (err) {
        if (err instanceof PlanRefused) return { ok: false, changes: [], nBuildings: 0, reason: err.message };
        throw err;
      }
    },
    upgrades: (town) => JSON.parse(wrap(() => e.upgrades(J(town)))),
    validate: (town, layout, extraChunks = []) => JSON.parse(wrap(() => e.validate(J(town), J(layout), J(extraChunks)))),
    layoutOf: (town) => JSON.parse(wrap(() => e.layoutOf(J(town)))),
    score: (town, layout, opts = {}) => JSON.parse(wrap(() => e.score(J(town), J(layout), J(opts)))),
    relations: (town, layout, opts = {}) => JSON.parse(wrap(() => e.relations(J(town), J(layout), J(opts)))),
    harvestView: (town, layout, opts = {}, buildAll = false) => JSON.parse(wrap(() => e.harvestView(J(town), J(layout), J(opts), buildAll))),
    aimView: (town, layout, opts = {}) => JSON.parse(wrap(() => e.aimView(J(town), J(layout), J(opts)))),
    launchOnly: (town, layout, opts = {}, stepTiles = 0.25, stepDeg = 5) =>
      JSON.parse(wrap(() => e.launchOnly(J(town), J(layout), J(opts), stepTiles, stepDeg))),
    /** search(town, start, opts, onProgress): opts.signal ({aborted}) stops it at the next progress report. */
    search(town, start, opts, onProgress) {
      const { signal, ...o } = opts ?? {};
      const cb = (s) => {
        if (onProgress) onProgress(JSON.parse(s));
        return !!signal?.aborted;
      };
      return JSON.parse(wrap(() => e.search(T(town), J(start), J(o), cb)));
    },
    benchHarvests: (town, launch, n) => JSON.parse(e.benchHarvests(J(town), J(launch), n)),

    // The web app's calls (wasm/src/app.rs): town "" is the one setTown cached; Bld lists ({id, type, x, y, rot, lvl,
    // state, planned}) and options (web/app core.ts engineOpts) as the app builds them.
    setTown: (town) => wrap(() => e.setTown(J(town))),
    constants: () => JSON.parse(e.constants()),
    typeDefs: () => JSON.parse(e.typeDefs()),
    harvestCadence: (town) => JSON.parse(wrap(() => e.harvestCadence(T(town)))),
    ownedTiles: (town, extraChunks = []) => JSON.parse(wrap(() => e.ownedTiles(T(town), J(extraChunks)))),
    appEvaluate: (town, L, base, opts) => JSON.parse(wrap(() => e.appEvaluate(T(town), J(L), J(base), J(opts)))),
    appAssess: (town, L, base, opts) => JSON.parse(wrap(() => e.appAssess(T(town), J(L), J(base), J(opts)))),
    moveOrder: (town, L, base, budgetMs) => JSON.parse(wrap(() => e.moveOrder(T(town), J(L), J(base), budgetMs))),
    stepOrder: (before, after, budgetMs) => JSON.parse(wrap(() => e.stepOrder(J(before), J(after), budgetMs))),
    validateBlds: (town, L) => JSON.parse(wrap(() => e.validateBlds(T(town), J(L)))),
    appEcon: (town, opts) => JSON.parse(wrap(() => e.appEcon(T(town), J(opts)))),
    appHarvestView: (town, L, base, opts, buildAll = false, replay = null) =>
      JSON.parse(wrap(() => e.appHarvestView(T(town), J(L), J(base), J(opts), buildAll, replay ?? ""))),
    appAimView: (town, L, base, opts) => JSON.parse(wrap(() => e.appAimView(T(town), J(L), J(base), J(opts)))),
    pocketCheck: (town, L, opts, launch = null, runs = 12, mode = "human", buildAll = false) =>
      JSON.parse(wrap(() => e.pocketCheck(T(town), J(L), J(opts), J(launch), runs, mode, buildAll))),
    buyNext: (town, opts = {}, onProgress = null) =>
      JSON.parse(wrap(() => e.buyNext(T(town), J(opts), (d, t, w) => { if (onProgress) onProgress(d, t, w); }))),
    reroll: (town, opts = {}, onProgress = null) =>
      JSON.parse(wrap(() => e.reroll(T(town), J(opts), (d, t, w) => { if (onProgress) onProgress(d, t, w); }))),
    rankPlay: (rows) => JSON.parse(wrap(() => e.rankPlay(J(rows)))),
    pickRows: (req) => JSON.parse(wrap(() => e.pickRows(J(req)))),
    roundsPlan: (town, opts, jobs) => JSON.parse(wrap(() => e.roundsPlan(T(town), J(opts), jobs))),
    roundsNext: (req) => JSON.parse(wrap(() => e.roundsNext(J(req)))),
    playOrder: (town, opts = {}, onProgress = null) =>
      JSON.parse(wrap(() => e.playOrder(T(town), J(opts), (d, t, w) => { if (onProgress) onProgress(d, t, w); }))),
    // Buy next as a job of task batches on several workers (app.rs buyNextStart): the coordinator's steps, a helper's
    // batch and tasks; results cross as the task wire's JSON strings.
    buyNextStart: (town, opts = {}) => JSON.parse(wrap(() => e.buyNextStart(T(town), J(opts)))),
    buyNextDone: (id, i, done) => JSON.parse(wrap(() => e.buyNextDone(id, i, done))),
    buyNextSkip: (id, i) => JSON.parse(wrap(() => e.buyNextSkip(id, i))),
    buyNextSoFar: (details) => JSON.parse(wrap(() => e.buyNextSoFar(details))),
    buyNextBatch: (id) => wrap(() => e.buyNextBatch(id)),
    buyNextLoad: (opts, id, batch) => wrap(() => e.buyNextLoad(J(opts), id, batch)),
    buyNextTask: (id, i) => wrap(() => e.buyNextTask(id, i)),
    buyNextDrop: (id) => e.buyNextDrop(id),
    buyNextTicks: () => JSON.parse(e.buyNextTicks()),
    pocketSpans: (paths, shapes = null, box = 2.25) => JSON.parse(wrap(() => e.pocketSpans(J(paths), J(shapes), box))),
  };
  return api;
}
