import { readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { type Town, classify, maxLevel, mult, nextCost, upgrades } from "../index.js";
import { ENGINE, gd, repoJson } from "./helpers.js";

const G = gd();

describe("game-data bundle", () => {
  it("is lean, cites the game version and covers every enum type", () => {
    const p = join(ENGINE, "data", "gamedata.json");
    expect(statSync(p).size).toBeLessThan(250_000);
    expect(G.game_version).toBe("1.308");
    for (const t of G.enums.building_type) expect(G.buildings[t], t).toBeDefined();
    for (const t of G.enums.char_type) expect(G.characters[t], t).toBeDefined();
    const txt = readFileSync(p, "utf8");
    expect(txt).not.toMatch(/UC_ERR|Invalid memory read/);
    expect(txt).not.toMatch(/_loc"|slug/);
  });

  // Data stripped of the game's wording (tools/strip_game_text.py, the public repository) has no card text.
  const hasText = G.buildings.kIdleFarm.levels[1].text.length > 0;
  (hasText ? it : it.skip)("fills the card text with the level's numbers", () => {
    expect(G.buildings.kIdleFarm.levels[1].text[0]).toBe(
      "Assign a character here to harvest up to 2 wheat from each adjacent wheat field every 5 minutes.");
  });

  it("keeps the level numbers (with or without the wording)", () => {
    expect(G.buildings.kIdleFarm.levels[1].params.time).toBe("5");
  });

  it("keeps each number's unit from the game's templates (minutes for harvest timers)", () => {
    for (const t of ["kIdleFarm", "kIdleLumberyard", "kIdleStoneMine", "kCozyHome"]) expect(G.buildings[t].units?.time, t).toBe("min");
    expect(G.buildings.kCozyHome.levels[0].params.time).toBe("9");
    expect(G.buildings.kFarm.units?.time).toBeUndefined();
  });
});

describe("upgrades", () => {
  const town = repoJson<Town>("data/fixtures/save-2dec-morning.json");

  it("cost rules", () => {
    expect(mult(0, false)).toBe(1);
    expect(mult(4, false)).toBe(3);
    expect(mult(5, false)).toBe(11);
    expect(mult(3, true)).toBe(10);
    expect(nextCost(G.buildings.kIdleFarm, 1)).toEqual({ kGold: 300, kWheat: 8 });
    expect(maxLevel(G.buildings.kIdleFarm)).toBe(3);
  });

  it("gives one contract row per building with the next level's effect", () => {
    const rows = upgrades(G, town);
    expect(rows.length).toBe(town.buildings.length);
    const c = classify(town, G);
    expect(rows.filter((r) => r.state === "afford").length).toBe(c.afford.length);
    for (const r of rows.filter((x) => x.state === "afford" || x.state === "short")) {
      expect(r.cost).not.toBeNull();
      expect(typeof r.nextEffect).toBe("string");
    }
    const farm = upgrades(G, { ...town, buildings: town.buildings.filter((b) => b.type === "kIdleFarm").map((b) => ({ ...b, upgrade_lvl: 0, state: "kNormal" })) })[0];
    if (farm) {
      expect(farm.nextChanges).toContainEqual({ param: "time", from: "6", to: "5" });
      expect(farm.nextEffect).toContain(G.buildings.kIdleFarm.levels[1].text.length ? "every 5 minutes" : "time 6 -> 5");
    }
  });
});
