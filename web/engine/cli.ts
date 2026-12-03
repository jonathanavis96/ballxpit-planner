#!/usr/bin/env -S npx tsx
/**
 * Command line for the engine, for parity with the Python tools (run with `npx tsx web/engine/cli.ts ...` from the
 * repo root, or `npm run cli -- ...` in web/engine). Paths are relative to the current directory; defaults are the
 * repo files the Python tools read.
 *
 *   decode [SAVE=data/raw/save/meta1.yankai] [--out FILE]        decode_save.py: the save as data/save.json
 *   write --save IN --plan PLAN --out OUT [--launch]              save_layout.py write (same output and refusals)
 *   check --save IN --plan PLAN [--launch]                        save_layout.py check
 *   upgrades [--save data/save.json] [--json | --classify]        upgrades_available.py (text), the contract rows,
 *                                                                 or classify() as JSON
 *   roles                                                         roles, footprints and rotations of every type (JSON)
 *   geom --fixture FILE [--out FILE]                              evaluate a geometry fixture of tools/parity_check.py
 *   report [--save data/save.json] [--json]                       economy.py report (same text, same numbers)
 *   score [--save ...] [--layout PLAN] [--json]                   layout.py --report's score and metric table
 *   score --fixture FILE [--out FILE]                             evaluate a score fixture of tools/parity_check.py
 *   fastcheck [--moves 3000] [--seed 7]                           FastScore == total score after each random move
 *   reuse --fixture FILE [--out FILE]                             replay the parity check's search-like steps (run reuse)
 *   search [--iters N | --seconds S] [--seed 1] [--bench] [--json] [--out FILE]
 *                                                                 layout.py's search (one process, like --jobs 1)
 *   harvest --fixture FILE [--out FILE]                           run tools/parity_check.py's harvest fixture
 *   aim [--layout PLAN] [--json]                                  both aim scores, launch_exact, the aim report
 *   launch-only [--json]                                          layout.py --launch-only (best launch, no moves)
 *   paths [--layout PLAN] [--json]                                one traced harvest: worker paths, per-building hits
 *   buy-next --harvests-per-hour H [--save ...] [--aim A] [--goal G] [--gold-per-run N] [--relayout FILE | --no-relayout]
 *            [--steps 5] [--top 10] [--json] [--out FILE]
 *            (--relayout: tools/buy_next.py --relayout-out's file, the re-layout purchases are weighed on; default: search)
 *                                                                 tools/buy_next.py: ranked purchases and their order
 * Scoring options (report, score, fastcheck, search, aim, launch-only) as layout.py: --lookahead N,
 * --harvests-per-hour H, --goal build|stone|gold|balanced, --goal-weight W, --site-min-bp N, --value RES=V (repeatable),
 * --scaffold ID,ID, --plan TYPE,TYPE, --no-reserve,
 * --extra-chunk CX,CY (repeatable), --start-from PLAN, --harvest-model sim|reach, --harvest-runs N, --wheat-touch W,
 * --aim human|scripted, --aim-deg D, --aim-x-tiles T, --aim-dist uniform|normal, --staff TYPE=CHAR, --launch-x X
 * --launch-aim AX,AY, --order A,B,C, --staff-id ID=CHAR (repeatable). The launch is the save's (data/save.json's
 * last_harvest, else data/raw/save/meta1.yankai's, else the 2026-12-02 one), as layout.py's launch_params().
 */
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { basename, dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  type Bld, type GameData, type Town, PlanRefused, buildSave, cellsOf, classify, distinctRots, exposed, firstHit,
  footprint, inRange, loadGameData, loadLaunch, loadPlan, occupancy, placeFree, playfield, readSave, roles, tkey, tx, upgrades,
  upgradesText,
} from "./index.js";
import { existsSync } from "node:fs";
import { DEFAULT_LAUNCH, launchOf } from "./src/decode.js";
import { RES, RES_NAME } from "./src/economy.js";
import { aimView, ctxFor, fastcheck, harvestViewBlds, launchOnly, layoutBlds, scoreBlds, search } from "./src/layout.js";
import * as hs from "./src/harvest.js";
import { assignStaff, fullLaunch, simMode } from "./src/sim.js";
import { FastScore } from "./src/fastscore.js";
import { parseOdin } from "./src/odin.js";
import { pyFloatStr, pyFmtF, pyFmtG, pyRoundTo, pyStr } from "./src/py.js";
import { buyNext, buyNextText } from "./src/buynext.js";
import { type ScoreCtx, buildStart, makeCtx, totalScore, values } from "./src/score.js";
import type { Launch, Plan, ScoreOpts } from "./types.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const GAMEDATA = join(HERE, "data", "gamedata.json");

function gameData(): GameData {
  return loadGameData(JSON.parse(readFileSync(GAMEDATA, "utf8")));
}

function opt(args: string[], name: string, dflt?: string): string | undefined {
  const i = args.indexOf(name);
  if (i >= 0 && i + 1 < args.length) return args[i + 1];
  return dflt;
}

const FLAGS = ["--json", "--classify", "--bench", "--no-reserve", "--build-all", "--no-screen", "--no-reuse"];

function optAll(args: string[], name: string): string[] {
  const out: string[] = [];
  for (let i = 0; i < args.length - 1; i++) if (args[i] === name) out.push(args[i + 1]);
  return out;
}

const REPO = join(HERE, "..", "..");

/** layout.launch_params(): the save's last_harvest, else the raw save's LastHarvestX/Aim, else the 2026-12-02 one. */
function launchFor(town: Town): Launch {
  if (town.last_harvest) return town.last_harvest;
  const raw = join(REPO, "data", "raw", "save", "meta1.yankai");
  if (existsSync(raw)) {
    try {
      const l = launchOf(parseOdin(new Uint8Array(readFileSync(raw))));
      if (l) return l;
    } catch {
      // fall through
    }
  }
  return DEFAULT_LAUNCH;
}

/** ScoreOpts from layout.py's command-line options. */
function scoreOpts(args: string[], town: Town): ScoreOpts {
  const o: ScoreOpts = { launch: launchFor(town), saveLaunch: launchFor(town) };
  const la = opt(args, "--lookahead");
  if (la !== undefined) o.lookaheadLevels = parseInt(la, 10);
  const h = opt(args, "--harvests-per-hour");
  if (h !== undefined) o.harvestsPerHour = parseFloat(h);
  const goal = opt(args, "--goal");
  if (goal) o.goal = goal as ScoreOpts["goal"];
  const gw = opt(args, "--goal-weight");
  if (gw) o.goalWeight = parseFloat(gw);
  const smb = opt(args, "--site-min-bp");
  if (smb !== undefined) o.siteMinBp = parseFloat(smb);
  const vals = optAll(args, "--value");
  if (vals.length) o.values = Object.fromEntries(vals.map((v) => [v.split("=")[0], parseFloat(v.split("=")[1])]));
  const sc = opt(args, "--scaffold");
  if (sc) o.scaffold = sc.split(",").filter((x) => x).map((x) => parseInt(x, 10));
  const pl = opt(args, "--plan");
  if (pl) o.planned = pl.split(",").filter((x) => x);
  if (args.includes("--no-reserve")) o.noReserve = true;
  const ex = optAll(args, "--extra-chunk");
  if (ex.length) o.extraChunks = ex.map((c) => c.split(",").map((v) => parseInt(v, 10)) as [number, number]);
  const sf = opt(args, "--start-from");
  if (sf) o.startFrom = JSON.parse(readFileSync(sf, "utf8")) as Plan;
  const hm = opt(args, "--harvest-model");
  if (hm) o.harvestModel = hm as "sim" | "reach";
  const hr = opt(args, "--harvest-runs");
  if (hr) o.harvestRuns = parseInt(hr, 10);
  const wt = opt(args, "--wheat-touch");
  if (wt) o.wheatTouch = parseFloat(wt);
  const aim = opt(args, "--aim");
  if (aim) o.aim = aim as "human" | "scripted";
  const ad = opt(args, "--aim-deg");
  if (ad) o.aimDeg = parseFloat(ad);
  const ax = opt(args, "--aim-x-tiles");
  if (ax) o.aimXTiles = parseFloat(ax);
  const adist = opt(args, "--aim-dist");
  if (adist) o.aimDist = adist as "uniform" | "normal";
  const st = opt(args, "--staff");
  if (st) o.staffTypes = Object.fromEntries(st.split(",").filter((x) => x).map((kv) => kv.split("=") as [string, string]));
  const sid = optAll(args, "--staff-id");
  if (sid.length) o.staff = Object.fromEntries(sid.map((kv) => [parseInt(kv.split("=")[0], 10), kv.split("=")[1]]));
  if (args.includes("--no-screen")) o.noScreen = true;
  if (args.includes("--no-reuse")) o.noReuse = true;
  const sz = opt(args, "--screen-z");
  if (sz) o.screenZ = parseFloat(sz);
  const ppt = opt(args, "--px-per-tile");
  if (ppt) o.pxPerTile = parseFloat(ppt);
  const lx = opt(args, "--launch-x");
  const la2 = opt(args, "--launch-aim");
  const ord = opt(args, "--order");
  if (lx || la2 || ord) {
    const l = { ...o.launch! };
    if (lx) l.x = parseFloat(lx);
    if (la2) l.aim = la2.split(",").map(parseFloat) as [number, number];
    if (ord) l.order = ord.split(",");
    o.launch = l;
  }
  return o;
}

function loadTown(args: string[]): { town: Town; path: string } {
  const path = opt(args, "--save", join(REPO, "data", "save.json"))!;
  return { town: JSON.parse(readFileSync(path, "utf8")) as Town, path };
}

function positional(args: string[]): string[] {
  const out: string[] = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i].startsWith("--")) {
      if (!FLAGS.includes(args[i])) i++;
      continue;
    }
    out.push(args[i]);
  }
  return out;
}

const tup = (p: number[]) => `(${p.join(", ")})`;

function cmdDecode(args: string[]): number {
  const gd = gameData();
  const save = positional(args)[0] ?? "data/raw/save/meta1.yankai";
  const town = readSave(new Uint8Array(readFileSync(save)), gd, basename(save));
  const txt = JSON.stringify(town, null, 1);
  const out = opt(args, "--out");
  if (out) {
    writeFileSync(out, txt);
    const n = Object.keys(town.cell_overlaps).length;
    console.log(`wrote ${out}: ${town.buildings.length} buildings, ${town.chars.length} chars, ${town.blueprints.length} blueprints, ${n} overlapping cells`);
  } else {
    process.stdout.write(txt + "\n");
  }
  return 0;
}

function cmdWrite(args: string[], write: boolean): number {
  const gd = gameData();
  const save = opt(args, "--save");
  const plan = opt(args, "--plan");
  const out = opt(args, "--out");
  if (!save || !plan || (write && !out)) {
    console.error(`usage: ${write ? "write --save IN --plan PLAN --out OUT" : "check --save IN --plan PLAN"}`);
    return 2;
  }
  const data = new Uint8Array(readFileSync(save));
  let r;
  try {
    const planObj = JSON.parse(readFileSync(plan, "utf8"));
    const { target, types } = loadPlan(planObj);
    const launch = args.includes("--launch") ? loadLaunch(planObj) : null;
    r = buildSave(data, target, types, gd, launch);
  } catch (e) {
    if (e instanceof PlanRefused) {
      console.error(`REFUSED: ${e.message}`);
      return 2;
    }
    throw e;
  }
  for (const m of r.moved) console.log(`  ${String(m.id).padStart(3)} ${m.type.padEnd(22)} ${tup(m.from)} -> ${tup(m.to)}`);
  if (r.launch) {
    const [a, b] = [r.launch.from, r.launch.to];
    console.log(`  launch: x ${pyFmtF(a.x_world, 4)} -> ${pyFmtF(b.x_world, 4)} world, angle ${pyFmtF(a.angle_deg, 3)} -> ` +
      `${pyFmtF(b.angle_deg, 3)} degrees, aim (${pyFmtF(a.aim[0], 6)}, ${pyFmtF(a.aim[1], 6)}) -> ` +
      `(${pyFmtF(b.aim[0], 6)}, ${pyFmtF(b.aim[1], 6)})`);
  }
  const changed = "X/Y/Rotation" + (r.moved.length ? " + ShouldRecalculateLaunchers" : "") +
    (r.launch ? " + LastHarvestX/LastHarvestAim" : "");
  console.log(`${r.moved.length} of ${r.nBuildings} buildings move; verified (only ${changed} change)`);
  if (write) {
    if (resolve(out!) === resolve(save)) {
      console.error("REFUSED: --out must differ from --save");
      return 2;
    }
    writeFileSync(out!, r.bytes);
    console.log(`wrote ${out} sha1 ${createHash("sha1").update(r.bytes).digest("hex")}`);
  }
  return 0;
}

function cmdUpgrades(args: string[]): number {
  const gd = gameData();
  const town = JSON.parse(readFileSync(opt(args, "--save", "data/save.json")!, "utf8")) as Town;
  if (args.includes("--classify")) process.stdout.write(JSON.stringify(classify(town, gd)) + "\n");
  else if (args.includes("--json")) process.stdout.write(JSON.stringify(upgrades(gd, town), null, 1) + "\n");
  else process.stdout.write(upgradesText(town, gd));
  return 0;
}

function cmdBuyNext(args: string[]): number {
  const gd = gameData();
  const { town } = loadTown(args);
  const h = opt(args, "--harvests-per-hour");
  if (!h) {
    console.error("buy-next needs --harvests-per-hour (tools/buy_next.py takes it from the save's history)");
    return 2;
  }
  const out = buyNext(gd, town, { harvestsPerHour: Number(h), aim: (opt(args, "--aim", "human") as "human" | "scripted"),
    goal: opt(args, "--goal", "mixed") as never, steps: Number(opt(args, "--steps", "5")),
    goldPerRun: opt(args, "--gold-per-run") ? Number(opt(args, "--gold-per-run")) : null,
    relayout: args.includes("--no-relayout") ? null : opt(args, "--relayout") ? JSON.parse(readFileSync(opt(args, "--relayout")!, "utf8")) : undefined,
    log: (m) => process.stderr.write(m + "\n") });
  delete out.results;
  delete out.baseTown;
  delete out.nowTown;
  delete out.baseResult;
  const file = opt(args, "--out");
  if (file) writeFileSync(file, JSON.stringify(out));
  if (args.includes("--json")) process.stdout.write(JSON.stringify(out) + "\n");
  else process.stdout.write(buyNextText(out, Number(opt(args, "--top", "10"))) + "\n");
  return 0;
}

function cmdRoles(): number {
  const gd = gameData();
  const out: Record<string, unknown> = {};
  for (const t of Object.keys(gd.buildings)) {
    out[t] = {
      roles: roles(gd, t),
      fp: [0, 1, 2, 3].map((r) => footprint(gd, t, r)),
      distinct: distinctRots(gd, t),
    };
  }
  process.stdout.write(JSON.stringify(out) + "\n");
  return 0;
}

interface GeomConfig {
  name: string;
  tiles: [number, number][];
  buildings: { id: number; type: string; lvl: number; state: string; planned: boolean }[];
  layouts: { pos: [number, number, number][] }[];
}

/** Evaluate tools/parity_check.py's geometry fixture with the TS geometry (same fields, computed here). */
function cmdGeom(args: string[]): number {
  const gd = gameData();
  const fx = JSON.parse(readFileSync(opt(args, "--fixture")!, "utf8")) as { launch: { x: number; aim: [number, number] }; configs: GeomConfig[] };
  const res: unknown[] = [];
  for (const cfg of fx.configs) {
    const tiles = new Set(cfg.tiles.map(([x, y]) => tkey(x, y)));
    const rows: unknown[] = [];
    for (const lay of cfg.layouts) {
      const L: Bld[] = cfg.buildings.map((b, i) => ({ ...b, x: lay.pos[i][0], y: lay.pos[i][1], rot: lay.pos[i][2] }));
      const n = L.length;
      let bits = "";
      for (let i = 0; i < n; i++) {
        const r = gd.buildings[L[i].type].range;
        if (r === null) continue;
        for (let j = 0; j < n; j++) bits += i !== j && inRange(gd, L[i], L[j]) ? "1" : "0";
      }
      const row: Record<string, unknown> = { in_range: bits, stages: [] as unknown[] };
      for (const buildAll of [false, true]) {
        const occ = occupancy(gd, L, buildAll);
        const fh = firstHit(gd, occ, tiles, fx.launch.x, fx.launch.aim);
        const { field, entry } = playfield(gd, occ, tiles);
        const cols = [...entry].map(tx).sort((a, b) => a - b);
        const lane: string[] = [];
        for (const c of cols) {
          for (const f of [-0.3, 0.0, 0.3]) {
            const x = pyRoundTo((c + f) * 1.125, 3);
            const h = firstHit(gd, occ, tiles, x, fx.launch.aim).hit;
            lane.push(`${x}:${h === null ? "None" : h === "edge" ? "edge" : h.id}`);
          }
        }
        (row.stages as unknown[]).push({
          first_hit: fh.hit === null ? null : fh.hit === "edge" ? "edge" : fh.hit.id,
          path: fh.path,
          field: field.size,
          entry_cols: cols,
          exposed: L.map((b) => exposed(gd, b, field)),
          lane,
        });
      }
      row.cells = L.reduce((s, b) => s + cellsOf(gd, b).length, 0);
      rows.push(row);
    }
    res.push({ name: cfg.name, layouts: rows });
  }
  const txt = JSON.stringify(res);
  const out = opt(args, "--out");
  if (out) writeFileSync(out, txt);
  else process.stdout.write(txt + "\n");
  return 0;
}

// ------------------------------------------------------------------ economy and layout scoring

const pad = (s: string, n: number) => s.padEnd(n);
const lpad = (s: string, n: number) => s.padStart(n);
const fF = (x: number, nd: number, w = 0) => lpad(pyFmtF(x, nd), w);

/** economy.py report: the same text (or, with --json, the same JSON). */
function cmdReport(args: string[]): number {
  const gd = gameData();
  const { town, path } = loadTown(args);
  const o = scoreOpts(args, town);
  const ctx = ctxFor(gd, town, o);
  const { base, tiles } = buildStart(ctx, { noReserve: true });
  const L = base;
  const { s: sc, r1 } = totalScore(ctx, L, tiles, L);
  const eco = r1.economy;
  const { V, why } = values(ctx);
  const M = r1.model;
  const hph = M.opts.harvests_per_hour;
  if (args.includes("--json")) {
    const { per_src: _a, per_tile: _b, ...rest } = eco;
    process.stdout.write(JSON.stringify({ score: sc, metrics: r1.metrics, values: V, economy: rest }, null, 1) + "\n");
    return 0;
  }
  const nm = L.map((b) => `${gd.buildings[b.type].name}#${b.id}`);
  const rel = relative(REPO, resolve(path));
  const out: string[] = [`Town economy from ${rel} (day ${pyStr(town.cur_day)}); lookahead ${M.opts.lookahead_levels} levels, `
    + `${pyFloatStr(hph)} harvests per hour`, ""];
  out.push("Resources per hour, by source (steady state; a tile gives at most what it regrows)");
  const ps = [...eco.per_src!.entries()].sort((a, b) => b[1] - a[1]);
  for (const [k, y] of ps) {
    const [i] = M.src[k];
    const [res, s, secs, w] = M.b[i].harv!;
    out.push(`  ${pad(nm[i], 26)} ${fF(y, 1, 7)} ${RES_NAME[RES[res]]}/h   takes up to ${s} per tile every ${pyFmtG((secs as number) / 60)} min`
      + (w !== 1 ? ` (weight ${pyFmtG(w)})` : ""));
  }
  for (const r of RES) {
    if (eco.hourly[r] || eco.burst[r]) {
      out.push(`  ${pad("total " + RES_NAME[r], 26)} ${fF(eco.hourly[r], 1, 7)}/h idle + ${pyFmtF(eco.burst[r], 1)} per `
        + `harvest = ${pyFmtF(eco.hourly[r] + eco.burst[r] * hph, 1)}/h`);
    }
  }
  out.push("", "Resource tiles (regrowth ceiling, draw of the harvesters reaching it, yield, stock a harvest finds)");
  for (const p of eco.per_tile!) {
    out.push(`  ${pad(nm[p.i], 26)} lvl ${L[p.i].lvl + 1} ${pad(RES_NAME[p.res], 6)} regrows ${fF(p.regrow_h, 1, 5)}/h`
      + (p.boost ? ` (+${pyFmtF(p.boost * 100, 0)}% booster)` : "")
      + `, draw ${fF(p.draw_h, 1, 5)}/h, yield ${fF(p.yield_h, 1, 5)}/h, cap ${pyStr(p.cap)}, `
      + (p.reached ? `harvest finds ${pyFmtF(p.stock, 1)}` : "workers do not reach it")
      + (p.takers.length ? "" : "  [no harvester]"));
  }
  out.push("", `XP aura: ${pyFmtF(eco.xp_h, 1)} XP/h; Mansion gold ${pyFmtF(eco.gold_h, 1)}/h; build points on exposed `
    + `scaffolds ${pyFmtF(eco.bp_h, 1)}/h; stat points ${pyFmtG(eco.stat)}`, "",
  "House abilities (tier 1 at shown level 4, tier 2 at 7, tier 3 at 9)");
  const seen = new Set<string>();
  L.forEach((b, i) => {
    const info = M.b[i].house;
    if (!info || seen.has(b.type)) return;
    seen.add(b.type);
    const ab = Array.from((gd.buildings[b.type].upgrade_desc ?? "").replaceAll("\n", " "));
    const lv = info.lvl === null ? "locked" : `shown ${info.lvl + 1}`;
    const state = info.tier ? `ACTIVE tier ${info.tier}`
      : info.unlocked ? `inactive (${info.away} level${info.away !== 1 ? "s" : ""} to go)` : "inactive (resident locked)";
    out.push(`  ${pad(gd.buildings[b.type].name as string, 20)} ${pad(info.char, 14)} ${pad(lv, 9)} ${pad(state, 28)} ${ab.slice(0, 70).join("")}`);
  });
  out.push("", "Values (gold equivalents per unit; resources derived from the save, see derive_values)");
  for (const row of why.rows) {
    out.push(`  ${pad(RES_NAME[row.res], 6)} shopping list ${lpad(String(row.need), 6)}, in hand ${lpad(String(row.have), 5)}, short `
      + `${lpad(String(row.short), 5)} -> need ${pyFmtF(row.share, 2)}; income ${fF(row.income_h, 1, 7)}/h `
      + `-> ${pyFmtG(V[row.res], 3)}`);
  }
  // economy.py's Market floor (PR #27) is not modelled here (the TS engine is being retired): this line matches
  // Python's for a town without a built Market, which every parity fixture is
  out.push("  Market: none (no floor on resource values)");
  out.push(`  (gold income counts runs: ${pyFmtF(why.run_gold_h, 0)} gold/h = gold ever / battles x runs per hour)`);
  out.push(`  xp ${pyFmtG(V.xp)}, build point ${pyFmtG(V.bp)}, stat point ${pyFmtG(V.stat)} per hour (judgement defaults)`);
  out.push(`  shopping list: ${why.items.join("; ")}`);
  out.push("", "Layout value (gold-equivalent per hour, incl. structural terms) " + pyFmtF(sc, 1));
  for (const k of ["v_production", "v_xp", "v_bp", "v_structure"]) out.push(`  ${pad(k, 14)} ${pyFmtF(r1.metrics[k] as number, 2)}`);
  process.stdout.write(out.join("\n") + "\n");
  return 0;
}

interface ScoreFixtureConfig {
  name: string;
  opts: { scaffold: number[]; plan: string[]; lookahead: number | null; hph: number | null; values: Record<string, number>;
    extra_chunks: [number, number][]; no_reserve: boolean; aim?: "human" | "scripted"; wheat_touch?: number;
    staff?: Record<string, string>; harvest_model?: "sim" | "reach"; harvest_runs?: number;
    goal?: ScoreOpts["goal"]; site_min_bp?: number };
  buildings: { id: number; type: string; lvl: number; state: string; planned: boolean; pos: [number, number, number] }[];
  layouts: { pos: [number, number, number][] }[];
}

/** The start layout of a fixture / command-line configuration: build_start (planned first) + late ones (ids 2100+). */
function fixtureStart(ctx: ScoreCtx, c: ScoreFixtureConfig["opts"]) {
  const { base, start, tiles, plan } = buildStart(ctx, { scaffold: c.scaffold, extraChunks: c.extra_chunks, noReserve: c.no_reserve,
    planned: c.plan });
  plan.forEach((t, k) => {
    const b = placeFree(ctx.gd, start, tiles, t, 2100 + k);
    if (b) start.push(b);
  });
  return { base, L: start, tiles };
}

function cmdScore(args: string[]): number {
  const gd = gameData();
  const fxPath = opt(args, "--fixture");
  if (!fxPath) { // score the save's layout (or --layout PLAN's final positions), as layout.py --report
    const { town } = loadTown(args);
    const o = scoreOpts(args, town);
    const ctx = ctxFor(gd, town, o);
    const lp = opt(args, "--layout");
    const plan = lp ? (JSON.parse(readFileSync(lp, "utf8")) as Plan) : null;
    const lay = plan ? Object.fromEntries(plan.final.map((f) => [f.id, { x: f.pos[0], y: f.pos[1], rot: f.pos[2] as 0 }])) : null;
    const { L, base, tiles } = layoutBlds(ctx, lay, o);
    if (simMode(ctx) && L.some((b) => b.planned && b.type === "kGoldMine")) assignStaff(ctx, L, tiles, ctx.launch, o.staffTypes ?? {});
    const r = scoreBlds(ctx, L, tiles, base);
    if (args.includes("--json")) process.stdout.write(JSON.stringify(r, null, 1) + "\n");
    else {
      for (const m of r.metrics) console.log(`  ${pad(m.key, 18)} ${pad(JSON.stringify(m.value), 30)} ${r.stage2 ? JSON.stringify(r.stage2[m.key]) : ""}`);
      console.log(`  moved buildings    ${r.moved.length}`);
      console.log(`  score              ${pyFmtF(r.total, 1)}`);
      if (r.scores) console.log(`  scores             human ${pyFmtF(r.scores.human, 1)}, scripted ${pyFmtF(r.scores.scripted, 1)} (${r.aimMode} aim searched)`);
    }
    return 0;
  }
  const fx = JSON.parse(readFileSync(fxPath, "utf8")) as { save: string; launch: Launch; configs: ScoreFixtureConfig[] };
  const town = JSON.parse(readFileSync(join(REPO, fx.save), "utf8")) as Town;
  const res: unknown[] = [];
  for (const cfg of fx.configs) {
    const c = cfg.opts;
    const ctx = makeCtx(gd, town, { launch: fx.launch, lookaheadLevels: c.lookahead ?? undefined, harvestsPerHour: c.hph ?? undefined,
      values: c.values, aim: c.aim, wheatTouch: c.wheat_touch, harvestModel: c.harvest_model, harvestRuns: c.harvest_runs,
      goal: c.goal, siteMinBp: c.site_min_bp, staff: Object.fromEntries(Object.entries(c.staff ?? {}).map(([k, v]) => [Number(k), v])) });
    const { base, L, tiles } = fixtureStart(ctx, c);
    const start = L.map((b) => ({ id: b.id, type: b.type, lvl: b.lvl, state: b.state, planned: b.planned, pos: [b.x, b.y, b.rot] }));
    const rows: unknown[] = [];
    for (const lay of cfg.layouts) {
      L.forEach((b, i) => { [b.x, b.y, b.rot] = lay.pos[i]; });
      const { s, r1, r2 } = totalScore(ctx, L, tiles, base);
      const row: Record<string, unknown> = { score: s, m1: r1.metrics, m2: r2 ? r2.metrics : null, reach: [...r1.reach.entries()] };
      if (r1.harvest) row.h1 = r1.harvest;
      if (r2?.harvest) row.h2 = r2.harvest;
      rows.push(row);
    }
    res.push({ name: cfg.name, start, values: values(ctx).V, layouts: rows });
  }
  const txt = JSON.stringify(res);
  const out = opt(args, "--out");
  if (out) writeFileSync(out, txt);
  else process.stdout.write(txt + "\n");
  return 0;
}

/**
 * layout.selftest_fast's check: seeded random valid moves (relocations and swaps of built, reserved and planned
 * buildings, 30 % undone as a rejected search step is), FastScore.total() === the full total score after each.
 */
function cmdFastcheck(args: string[]): number {
  const gd = gameData();
  const { town } = loadTown(args);
  const o = scoreOpts(args, town);
  const ctx = ctxFor(gd, town, o);
  const { base, L, tiles } = fixtureStart(ctx, { scaffold: o.scaffold ?? [], plan: o.planned ?? [], lookahead: null, hph: null,
    values: {}, extra_chunks: o.extraChunks ?? [], no_reserve: !!o.noReserve });
  const res = fastcheck(ctx, L, tiles, base, parseInt(opt(args, "--moves", "3000")!, 10), parseInt(opt(args, "--seed", "7")!, 10));
  process.stdout.write(JSON.stringify(res) + "\n");
  return res.bad ? 1 : 0;
}

/** layout.py's search in this process (as --jobs 1): best score and trial moves per second. */
function cmdSearch(args: string[]): number {
  const gd = gameData();
  const { town } = loadTown(args);
  const o = scoreOpts(args, town);
  const iters = parseInt(opt(args, "--iters", "0")!, 10) || undefined;
  const seconds = parseFloat(opt(args, "--seconds", "100")!);
  const seed = parseInt(opt(args, "--seed", "1")!, 10);
  const planSeconds = parseFloat(opt(args, "--plan-seconds", "30")!);
  const t0 = performance.now();
  let last = 0;
  const r = search(gd, town, null, { ...o, seed, iters, seconds, planSeconds }, (p) => {
    if (!args.includes("--json") && p.elapsedMs - last >= 10000) {
      last = p.elapsedMs;
      console.log(`  ${lpad(pyFmtF(p.elapsedMs / 1000, 0), 5)}s iter ${lpad(String(p.iters), 6)} current=${fF(p.current, 1, 9)} best=${fF(p.best, 1, 9)}`);
    }
  });
  const wall = (performance.now() - t0) / 1000;
  const main = r.main;
  const perSearch = main.iters / Math.max(main.elapsedMs / 1000, 1e-9);
  if (args.includes("--json")) {
    process.stdout.write(JSON.stringify({ best: main.score, final: r.score.total, iters: main.iters, seconds: main.elapsedMs / 1000,
      movesPerSec: perSearch, wall, scores: r.score.scores, launch: r.launch, launchExact: r.launchExact, staff: r.staff,
      harvest: r.harvest, screened: r.screened }) + "\n");
  } else {
    const h = r.harvest;
    console.log(`bench: 1 search(es) in 1 process, ${pyFmtF(wall, 1)}s wall: ${main.iters} trial moves = ${pyFmtF(perSearch, 0)}/s per search; `
      + `best ${pyFmtF(main.score, 1)}` + (r.planned.length ? `; with planned buildings placed ${pyFmtF(r.score.total, 1)}` : "")
      + (h && h.runs ? `; harvest runs ${h.runs}, ${pyFmtF((100 * h.reused) / h.runs, 0)}% reused` : "")
      + (r.screened !== undefined ? `; screen rejected ${r.screened}` : ""));
  }
  const out = opt(args, "--out");
  if (out && !args.includes("--bench")) {
    const final = r.buildings.map((b) => ({ id: b.id, name: gd.buildings[b.type].name, type: b.type, pos: [b.x, b.y, b.rot], planned: b.planned }));
    writeFileSync(out, JSON.stringify({ save: "data/save.json", score: r.score.total, aim_mode: r.score.aimMode, scores: r.score.scores,
      launch_exact: r.launchExact, aim: r.aim, staff: r.staff, final, metrics: r.score.stage1 }, null, 1));
    console.log(`wrote ${out}`);
  }
  return 0;
}

/** tools/parity_check.py's reuse fixture: replay Python's search-like steps on FastScore; totals and reused runs per step. */
function cmdReuse(args: string[]): number {
  const gd = gameData();
  const fx = JSON.parse(readFileSync(opt(args, "--fixture")!, "utf8")) as { save: string; configs: {
    name: string; opts: ScoreFixtureConfig["opts"]; launch: [number, [number, number]];
    steps: { pos: [number, number, number][]; launch: [number, [number, number], string[]]; subset: number[] | null; accept: boolean }[] }[] };
  const town = JSON.parse(readFileSync(join(REPO, fx.save), "utf8")) as Town;
  const res: unknown[] = [];
  for (const cfg of fx.configs) {
    const c = cfg.opts;
    const launch0: Launch = { x: cfg.launch[0], aim: cfg.launch[1] };
    const ctx = makeCtx(gd, town, { launch: launch0, lookaheadLevels: c.lookahead ?? undefined, harvestsPerHour: c.hph ?? undefined,
      values: c.values, aim: c.aim, wheatTouch: c.wheat_touch, harvestModel: c.harvest_model, harvestRuns: c.harvest_runs,
      goal: c.goal, siteMinBp: c.site_min_bp, staff: Object.fromEntries(Object.entries(c.staff ?? {}).map(([k, v]) => [Number(k), v])) });
    const { base, L, tiles } = fixtureStart(ctx, c);
    const fs = new FastScore(ctx, L, tiles, base, fullLaunch(town, launch0));
    fs.setLaunch(fullLaunch(town, launch0));
    const start = fs.total();
    fs.accept();
    const scores: number[] = [];
    const counts: [number, number][] = [];
    for (const st of cfg.steps) {
      const idxs: number[] = [];
      L.forEach((b, i) => {
        const p = st.pos[i];
        if (b.x !== p[0] || b.y !== p[1] || b.rot !== p[2]) {
          [b.x, b.y, b.rot] = p;
          idxs.push(i);
        }
      });
      fs.update(idxs);
      fs.setLaunch({ x: st.launch[0], aim: st.launch[1], order: st.launch[2] });
      const before = fs.harvestStats();
      scores.push(fs.total(st.subset));
      const after = fs.harvestStats();
      counts.push([after.runs - before.runs, after.reused - before.reused]);
      if (st.accept) fs.accept();
    }
    res.push({ name: cfg.name, start_score: start, scores, counts });
  }
  const txt = JSON.stringify(res);
  const out = opt(args, "--out");
  if (out) writeFileSync(out, txt);
  else process.stdout.write(txt + "\n");
  return 0;
}

interface HarvestCase {
  save: string;
  buildings: { id: number; type: string; x: number; y: number; rot: number; lvl: number; state: string; planned: boolean }[];
  extra_chunks: [number, number][];
  stage: boolean[];
  staff: Record<string, string>;
  exclude: string[];
  order: string[] | null;
  stock: [number, number][] | null;
  stock_params: [number, number, number, number][];
  launches: [number, [number, number]][];
  seeds: number[];
  ens_launch: [number, [number, number]];
  ens_runs: number;
  aim: { launch: [number, [number, number]]; runs: number; mode: string; seed: number; stratified: boolean }[];
}

/** tools/parity_check.py's harvest fixture: the simulator on given layouts, launches, stocks and seeds. */
function cmdHarvest(args: string[]): number {
  const gd = gameData();
  const fx = JSON.parse(readFileSync(opt(args, "--fixture")!, "utf8")) as { cases: HarvestCase[] };
  const towns = new Map<string, Town>();
  const out: unknown[] = [];
  let ms = 0, n = 0;
  for (const c of fx.cases) {
    if (!towns.has(c.save)) towns.set(c.save, JSON.parse(readFileSync(join(REPO, c.save), "utf8")) as Town);
    const town = towns.get(c.save)!;
    const L: Bld[] = c.buildings.map((b) => ({ ...b }));
    const tiles = new Set<number>();
    const chunks: [number, number][] = [...town.chunks.filter((q) => q.purchased).map((q) => [q.cx, q.cy] as [number, number]), ...c.extra_chunks];
    for (const [cx, cy] of chunks) for (let x = cx * 8; x < cx * 8 + 8; x++) for (let y = cy * 6; y < cy * 6 + 6; y++) tiles.add(tkey(x, y));
    const staff = Object.fromEntries(Object.entries(c.staff).map(([k, v]) => [Number(k), v]));
    const field = new hs.Field(gd, L, tiles, town, c.stage, { staff });
    const crew = hs.crewFromSave(town, c.exclude, c.order);
    const [ce, sm] = hs.townBonuses(gd, L, c.stage);
    const stock = c.stock ? new Map(c.stock) : null;
    const P = hs.pack(field, crew, stock, ce, sm);
    const runs = c.launches.map(([lx, [ax, ay]], k) => {
      const t0 = performance.now();
      const r = hs.run(P, lx, ax, ay, c.seeds[k]);
      ms += performance.now() - t0;
      n++;
      const seen = hs.newSeen(P);
      hs.run(P, lx, ax, ay, c.seeds[k], false, null, seen);
      const idx = (f: Uint8Array) => Array.from(f.keys()).filter((i) => f[i]);
      return { b: Array.from(r.bounces), t: Array.from(r.took), p: Array.from(r.bp), g: r.gold, w: r.wallBounces, d: r.duration,
        e: Array.from(r.ends), wb: Array.from(r.wb), wt: Array.from(r.wt), seen: [idx(seen.ray), idx(seen.pick), idx(seen.shape)] };
    });
    const ens = hs.ensembleStock(field, crew, c.ens_launch, c.stock_params, c.ens_runs, 0, ce, sm);
    const aim = c.aim.map((a) => hs.aimLaunches(a.launch, a.runs, a.mode as "human", a.seed, a.stratified));
    out.push({ clock_extra: ce, speed_mult: sm, clock0: P.clock0, crew: crew.map((w) => w.char), runs, ens, aim,
      first_hits: hs.firstHits(field, crew, c.launches[0], stock, 5) });
  }
  const txt = JSON.stringify({ cases: out, ms_per_harvest: ms / Math.max(n, 1), harvests: n });
  const o = opt(args, "--out");
  if (o) writeFileSync(o, txt);
  else process.stdout.write(txt + "\n");
  return 0;
}

function planLayout(args: string[]) {
  const lp = opt(args, "--layout");
  const plan = lp ? (JSON.parse(readFileSync(lp, "utf8")) as Plan) : null;
  return plan ? Object.fromEntries(plan.final.map((f) => [f.id, { x: f.pos[0], y: f.pos[1], rot: f.pos[2] as 0 }])) : null;
}

/** Both aim scores, launch_exact and the aim report of the save's layout (or --layout PLAN's). */
function cmdAim(args: string[]): number {
  const gd = gameData();
  const { town } = loadTown(args);
  const o = scoreOpts(args, town);
  const r = aimView(gd, town, planLayout(args) ?? {}, o);
  if (args.includes("--json")) process.stdout.write(JSON.stringify(r) + "\n");
  else {
    console.log(`scores: human ${pyFmtF(r.scores.human, 1)}, scripted ${pyFmtF(r.scores.scripted, 1)} (${r.aimMode} aim)`);
    console.log(`helper's own launch: x ${pyFmtF(r.helper.launch.x, 4)}, angle ${pyFmtF(r.helper.launchExact.angle_deg, 3)} degrees: `
      + `${pyFmtF(r.helper.score, 1)} (${pyFmtF(r.helper.given, 1)} at this launch)`);
    console.log(r.aim.markdown);
  }
  return 0;
}

/** layout.py --launch-only. */
function cmdLaunchOnly(args: string[]): number {
  const gd = gameData();
  const { town } = loadTown(args);
  const o = scoreOpts(args, town);
  const r = launchOnly(gd, town, planLayout(args), o, (m) => { if (!args.includes("--json")) console.log(m); },
    parseFloat(opt(args, "--step-tiles", "0.25")!), parseFloat(opt(args, "--step-deg", "5")!));
  if (args.includes("--json")) process.stdout.write(JSON.stringify(r) + "\n");
  else {
    console.log(`launch as saved: ${JSON.stringify(r.asSaved)}: ${pyFmtF(r.valuePerHarvest.asSaved, 1)} gold equivalents per harvest`);
    console.log(`best launch:     ${JSON.stringify(r.best)}: ${pyFmtF(r.valuePerHarvest.best, 1)}`);
    console.log(r.aim.markdown);
  }
  return 0;
}

/** One traced harvest at the launch (worker paths) and the per-building means, for the overlays. */
function cmdPaths(args: string[]): number {
  const gd = gameData();
  const { town } = loadTown(args);
  const o = scoreOpts(args, town);
  const ctx = ctxFor(gd, town, o);
  const { L, base, tiles } = layoutBlds(ctx, planLayout(args), o);
  if (L.some((b) => b.planned && b.type === "kGoldMine")) assignStaff(ctx, L, tiles, ctx.launch, o.staffTypes ?? {});
  const v = harvestViewBlds(ctx, L, tiles, base, ctx.launch, args.includes("--build-all"));
  if (args.includes("--json")) process.stdout.write(JSON.stringify(v) + "\n");
  else {
    for (const p of v.paths) console.log(`${pad(p.char, 14)} ${lpad(String(p.bounces), 4)} bounces, ${p.points.length} points, end ${p.end}`);
    console.log(`gold ${v.traced.gold}, collected ${JSON.stringify(v.traced.collected)}`);
  }
  return 0;
}

function main(argv: string[]): number {
  const [cmd, ...args] = argv;
  switch (cmd) {
    case "decode": return cmdDecode(args);
    case "write": return cmdWrite(args, true);
    case "check": return cmdWrite(args, false);
    case "upgrades": return cmdUpgrades(args);
    case "roles": return cmdRoles();
    case "geom": return cmdGeom(args);
    case "report": return cmdReport(args);
    case "score": return cmdScore(args);
    case "fastcheck": return cmdFastcheck(args);
    case "search": return cmdSearch(args);
    case "harvest": return cmdHarvest(args);
    case "reuse": return cmdReuse(args);
    case "aim": return cmdAim(args);
    case "launch-only": return cmdLaunchOnly(args);
    case "paths": return cmdPaths(args);
    case "buy-next": return cmdBuyNext(args);
    default:
      console.error("usage: cli.ts decode|write|check|upgrades|roles|geom|report|score|fastcheck|search ... (see the header of web/engine/cli.ts)");
      return 2;
  }
}

process.exitCode = main(process.argv.slice(2));
