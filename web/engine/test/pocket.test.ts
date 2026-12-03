import { describe, expect, it } from "vitest";
import { type Town, ctxFor, ownedTiles, pocketCheck, pocketSpans, townFromSave } from "../index.js";
import { gd, repoJson } from "./helpers.js";

// layout.pocket_check (tools/layout.py), ported: the counts and the worst stay are Python's own on the same towns
// (python3: layout.pocket_check(town_from_save(), owned_tiles(), launch, mode=...), harvests per hour 0.5, goal build).
const G = gd();
const check = (fixture: string, launch: { x: number; aim: [number, number] } | null, mode: "human" | "scripted") => {
  const town = repoJson<Town>(`data/fixtures/${fixture}.json`);
  const ctx = ctxFor(G, town, { harvestsPerHour: 0.5, goal: "build", siteMinBp: 8, aim: "human" });
  return pocketCheck(ctx, townFromSave(town), ownedTiles(town), launch ?? ctx.saveLaunch, 12, mode);
};

describe("pocket check", () => {
  it("harvest 6's Guild Hall pocket traps a worker in every run, as in Python", () => {
    const H6 = { x: 21.130403518676758, aim: [0.8923011422157288, 0.4514405131340027] as [number, number] };
    const h = check("save-2dec-pre-harvest6", H6, "human");
    expect(h.trapped).toBe(12);
    expect(h.worst!.char).toBe("kRecaller");
    expect(h.worst!.secs).toBeCloseTo(20.676011, 5);
    expect(h.text).toContain("Guild Hall #50");
    const s = check("save-2dec-pre-harvest6", H6, "scripted");
    expect([s.trapped, s.worst!.char]).toEqual([12, "kItchyFinger"]);
    expect(s.worst!.secs).toBeCloseTo(19.421527, 5);
  });

  it("the morning town at its saved launch: none in human aim, one run in scripted aim (4.1 s)", () => {
    const h = check("save-2dec-morning", null, "human");
    expect(h.trapped).toBe(0);
    expect(h.worst!.secs).toBeCloseTo(3.415399, 5);
    const s = check("save-2dec-morning", null, "scripted");
    expect([s.trapped, s.worst!.char]).toEqual([1, "kCohabitants"]);
    expect(s.worst!.secs).toBeCloseTo(4.098052, 5);
  });

  it("a span is the longest stay of a worker's bounces in a 2 x 2 tile box (the launch and last point left out)", () => {
    const p: [number, number, number][] = [[0, -1, 0], [1, 1, 1], [1.5, 1.2, 2], [2, 2, 3], [9, 9, 4], [9.5, 9, 9], [9.5, 9.4, 10], [0, 0, 11]];
    const [sp] = pocketSpans([p], [[3, 4, 3, 5, 6, 6]]);
    expect(sp).toEqual([6, 4, 10, [5, 6]]);
  });
});
