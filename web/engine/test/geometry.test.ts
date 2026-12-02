import { describe, expect, it } from "vitest";
import {
  type Bld, type Town, centre, distinctRots, footprint, inRange, layoutOf, ownedTiles, roles, townFromSave, validate,
} from "../index.js";
import { gd, repoJson } from "./helpers.js";

const G = gd();
const town = repoJson<Town>("data/fixtures/save-2dec-morning.json");

type Shapes = Record<string, unknown>;
const B = repoJson<Record<string, { native?: { range_tiles?: Record<string, Shapes> } }>>("data/buildings.json");

describe("range rule (BuildingUtl.IsInRange)", () => {
  it("reproduces the emulator-measured reach of every building with a range (layout.py selftest)", () => {
    let checked = 0;
    for (const [t, rec] of Object.entries(B)) {
      const rt = rec.native?.range_tiles;
      if (!rt) continue;
      for (const [lv, shapes] of Object.entries(rt)) {
        if ("error" in shapes) continue;
        const src: Bld = { id: -1, type: t, x: 0, y: 0, rot: 0, lvl: Number(lv), state: "kNormal", planned: false };
        for (const [key, tt] of [["1x1_point_target(kBoulder)", "kBoulder"], ["2x2_box_target(kWheatField)", "kWheatField"]] as const) {
          const exp = shapes[key];
          const hits: [number, number][] = [];
          for (let dx = -8; dx <= 8; dx++) {
            for (let dy = -8; dy <= 8; dy++) {
              if (inRange(G, src, { id: -2, type: tt, x: dx, y: dy, rot: 0, lvl: 0, state: "kNormal", planned: false })) hits.push([dx, dy]);
            }
          }
          if (Array.isArray(exp)) {
            const s = (a: number[][]) => a.map((p) => p.join(",")).sort();
            expect(s(hits), `${t} lvl ${lv} ${key}`).toEqual(s(exp as number[][]));
          } else {
            const xs = hits.map((h) => h[0]);
            const ys = hits.map((h) => h[1]);
            const got = {
              bl_dx: [Math.min(...xs), Math.max(...xs)], bl_dy: [Math.min(...ys), Math.max(...ys)],
              rectangle: hits.length === (Math.max(...xs) - Math.min(...xs) + 1) * (Math.max(...ys) - Math.min(...ys) + 1),
            };
            expect(got, `${t} lvl ${lv} ${key}`).toEqual(exp);
          }
          checked++;
        }
      }
    }
    expect(checked).toBeGreaterThan(40);
  });
});

describe("town geometry", () => {
  it("building world centres match the save", () => {
    for (const [b, sb] of townFromSave(town).map((b, i) => [b, town.buildings[i]] as const)) {
      const [cx, cy] = centre(G, b);
      expect(Math.abs(cx - sb.world[0])).toBeLessThan(1e-4);
      expect(Math.abs(cy - sb.world[1])).toBeLessThan(1e-4);
    }
  });

  it("the save's layout is valid and its cells are the decoded cells", () => {
    expect(validate(G, town, layoutOf(town))).toEqual([]);
    const tiles = ownedTiles(town);
    expect(tiles.size).toBe(town.chunks.filter((c) => c.purchased).length * 48);
  });

  it("finds overlaps, off-land cells and bad rotations", () => {
    const lay = layoutOf(town);
    const [a, b] = town.buildings;
    const bad = { ...lay, [a.id]: { ...lay[b.id] } };
    expect(validate(G, town, bad).some((p) => p.kind === "overlap")).toBe(true);
    expect(validate(G, town, { ...lay, [a.id]: { x: -5, y: -5, rot: 0 } }).some((p) => p.kind === "off-land")).toBe(true);
    expect(validate(G, town, { ...lay, [a.id]: { x: a.x, y: a.y, rot: 5 as 0 } })[0].kind).toBe("rotation");
  });

  it("derives roles from the data", () => {
    expect(roles(G, "kIdleFarm").harvest).toEqual(["kWheat", "workstation"]);
    expect(roles(G, "kWheatField").resource).toBe("kWheat");
    expect(roles(G, "kVilla").regrow).toBe("kWheat");
    expect(roles(G, "kVeteranHut").aura).toBe("house");
    expect(roles(G, "kCozyHome").harvest).toEqual(["kWood", "house"]);
    expect(roles(G, "kSchoolhouse").stat).toBe(true);
  });

  it("rotates footprints clockwise and lists distinct rotations", () => {
    expect(footprint(G, "kVeteranHut", 0)).toMatchObject({ w: 1, h: 3 });
    expect(footprint(G, "kVeteranHut", 1)).toMatchObject({ w: 3, h: 1 });
    expect(distinctRots(G, "kWheatField")).toEqual([0]);
    expect(distinctRots(G, "kVeteranHut")).toEqual([0, 1]);
  });
});
