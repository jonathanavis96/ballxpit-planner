import { describe, expect, it } from "vitest";
import {
  PlanRefused, type Town, checkPlan, loadLaunch, readSave, readSaveWithLaunch, writeSave,
} from "../index.js";
import { parseOdin } from "../src/odin.js";
import { buildSave, saveLayoutOf } from "../src/writer.js";
import { ownedTiles, placeFree, townFromSave } from "../src/geometry.js";
import { gd, rawSave, repoJson } from "./helpers.js";

const G = gd();
const save = rawSave();
const backup = rawSave("data/raw/save/meta1_backup.yankai");
const itRaw = save ? it : it.skip; // the save copies are git-ignored; tools/parity_check.py covers every copy

describe("save reader", () => {
  itRaw("decodes the save into the decoded-save shape (data/fixtures)", () => {
    const town = readSave(save!, G);
    const ref = repoJson<Town>("data/fixtures/save-2dec-morning.json");
    expect(Object.keys(town)).toEqual(Object.keys(ref));
    expect(town.buildings.length).toBeGreaterThan(10);
    expect(town.cell_overlaps).toEqual({});
    for (const b of town.buildings) expect(b.cells.length).toBeGreaterThan(0);
  });

  itRaw("reads the last launch", () => {
    const { launch } = readSaveWithLaunch(save!, G);
    expect(launch).not.toBeNull();
    expect(Math.hypot(...launch!.aim)).toBeCloseTo(1, 5);
  });
});

describe("save writer", () => {
  itRaw("writing the save's own layout gives a byte-identical file", () => {
    const own = saveLayoutOf(save!, G);
    const r = buildSave(save!, own, new Map(), G);
    expect(r.moved).toEqual([]);
    expect(Buffer.from(r.bytes).equals(Buffer.from(save!))).toBe(true);
  });

  itRaw("applies a plan and the result decodes to the plan's positions", () => {
    const town = readSave(save!, G);
    // move two buildings of the save to free spots (a plan made for this save, whatever its layout is today)
    const L = townFromSave(town);
    const tiles = ownedTiles(town);
    const final: { id: number; pos: [number, number, number] }[] = [];
    for (const b of [L[0], L[L.length - 1]]) {
      const rest = L.filter((x) => x !== b);
      const p = placeFree(G, rest, tiles, b.type, b.id);
      expect(p).not.toBeNull();
      Object.assign(b, { x: p!.x, y: p!.y, rot: p!.rot });
      final.push({ id: b.id, pos: [p!.x, p!.y, p!.rot] });
    }
    const plan = { final };
    const r = writeSave(save!, plan, G);
    const after = readSave(r.bytes, G);
    const want = new Map(plan.final.map((f) => [f.id, f.pos]));
    for (const b of after.buildings) {
      const p = want.get(b.id);
      if (p) expect([b.x, b.y, b.rotation]).toEqual(p);
    }
    expect(r.bytes.length).toBe(save!.length);
    expect(after.resources).toEqual(town.resources);
    // writing the original layout back restores every byte except ShouldRecalculateLaunchers
    const back = buildSave(r.bytes, saveLayoutOf(save!, G), new Map(), G).bytes;
    let diff = 0;
    for (let i = 0; i < back.length; i++) if (back[i] !== save![i]) diff++;
    expect(diff).toBeLessThanOrEqual(1);
  });

  itRaw("refuses unsafe plans with save_layout.py's reasons", () => {
    const own = saveLayoutOf(save!, G);
    const ids = [...own.keys()].sort((a, b) => a - b);
    const [a, b] = ids;
    const fin = (m: Record<number, number[]>) => ({ final: Object.entries(m).map(([id, pos]) => ({ id: Number(id), pos })) });
    const cases: [object, RegExp][] = [
      [fin({ [a]: own.get(b)! }), /overlaps building/],
      [fin({ [a]: [0, 0, 0] }), /is not on a purchased chunk/],
      [fin({ [a]: [39, 29, 0] }), /off the grid|not on a purchased chunk|overlaps/],
      [fin({ 99999: [1, 1, 0] }), /^plan moves buildings that are not in the save: \[99999\]$/],
      [fin({ [a]: [own.get(a)![0], own.get(a)![1], 4] }), /rotation 4 not in 0\.\.3/],
      [{ final: [{ id: a, pos: own.get(a), type: "kNotAType" }] }, /in the save but kNotAType in the plan/],
      [{ final: [{ id: a, pos: own.get(a) }, { id: a, pos: own.get(a) }] }, /plan lists building \d+ twice/],
      [{ nothing: 1 }, /neither 'final' nor 'moves'/],
    ];
    for (const [plan, why] of cases) {
      expect(() => writeSave(save!, plan, G)).toThrow(PlanRefused);
      const c = checkPlan(save!, plan, G);
      expect(c.ok).toBe(false);
      expect(c.reason).toMatch(why);
    }
  });

  itRaw("never changes anything but positions and the launcher flag (pre-layout backup + every plan)", () => {
    const base = backup ?? save!;
    for (const name of ["data/layout-moves.json", "data/layout-moves-stage3.json", "data/layout-moves-rerun1.json"]) {
      const c = checkPlan(base, repoJson(name), G);
      if (!c.ok) continue; // a plan made for another state of the town may not fit; refusing is correct
      const r = writeSave(base, repoJson(name), G);
      const before = readSave(base, G);
      const after = readSave(r.bytes, G);
      const strip = (t: Town) => ({ ...t, buildings: t.buildings.map(({ x, y, w, h, world, rotation, cells, ...rest }) => rest) });
      expect(strip(after)).toEqual(strip(before));
    }
  });

  itRaw("writes the harvest launch (LastHarvestX / LastHarvestAim) and nothing else", () => {
    const own = saveLayoutOf(save!, G);
    const root0 = parseOdin(save!) as any; // eslint-disable-line @typescript-eslint/no-explicit-any
    // the save's own launch: byte-identical
    const same = buildSave(save!, new Map(), new Map(), G, { x: root0.LastHarvestX, aim: root0.LastHarvestAim.$items });
    expect(Buffer.from(same.bytes).equals(Buffer.from(save!))).toBe(true);
    const deg = 86.15879821695022;
    const plan = { launch_exact: { x_world: 12.5, aim: [Math.cos((deg * Math.PI) / 180), Math.sin((deg * Math.PI) / 180)] } };
    const r = buildSave(save!, new Map(), new Map(), G, loadLaunch(plan));
    const root = parseOdin(r.bytes) as any; // eslint-disable-line @typescript-eslint/no-explicit-any
    expect(root.LastHarvestX).toBe(Math.fround(12.5));
    expect(root.LastHarvestAim.$items).toEqual(plan.launch_exact.aim.map(Math.fround));
    expect(r.moved).toEqual([]);
    expect(saveLayoutOf(r.bytes, G)).toEqual(own);
    expect(r.launch!.to.angle_deg).toBeCloseTo(deg, 4);
    let diff = 0;
    for (let i = 0; i < r.bytes.length; i++) if (r.bytes[i] !== save![i]) diff++;
    expect(diff).toBeLessThanOrEqual(12);
    const bad: [object, RegExp][] = [
      [{ launch_exact: { x_world: 12.5, aim: [0.99, 0.1411] } }, /outside the game's 20-160 degree range/],
      [{ launch_exact: { x_world: 12.5, aim: [0.5, 0.5] } }, /is not a unit vector/],
      [{ launch_exact: { x_world: 99, aim: [0, 1] } }, /outside the launcher's range/],
    ];
    for (const [p, why] of bad) expect(() => buildSave(save!, new Map(), new Map(), G, loadLaunch(p))).toThrow(why);
    expect(() => loadLaunch({ final: [] })).toThrow(/no 'launch_exact'/);
  });
});
