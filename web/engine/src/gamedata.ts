import type { BuildingDef, GameData } from "../types.js";

let current: GameData | null = null;

/**
 * Check and adopt the game-data bundle (web/engine/data/gamedata.json). The last bundle loaded is also the default
 * for functions whose game-data argument is optional (readSave).
 */
export function loadGameData(json: unknown): GameData {
  const gd = json as GameData;
  if (!gd || typeof gd !== "object" || !gd.buildings || !gd.enums || !Array.isArray(gd.enums.building_type)) {
    throw new Error("not a BALL x PIT game-data bundle (web/engine/data/gamedata.json)");
  }
  current = gd;
  return gd;
}

export function defaultGameData(): GameData {
  if (!current) throw new Error("no game data loaded: call loadGameData(gamedata.json) first");
  return current;
}

/** gd.buildings[t] or undefined (Python `B.get(t, {})` returns {} for unknown types). */
export function bdef(gd: GameData, t: string | number): BuildingDef | undefined {
  return typeof t === "string" && Object.prototype.hasOwnProperty.call(gd.buildings, t) ? gd.buildings[t] : undefined;
}

/**
 * Local occupied cells of a building footprint, bottom-left origin, y up (decode_save.footprint_cells).
 * inner_grid is indexed grid[x][y] with y = 0 the TOP row, so it is flipped here. Rotation is clockwise in
 * 90-degree steps. Returned sorted like Python tuples.
 */
export function footprintCells(
  grid: BuildingDef["inner_grid"],
  w0: number,
  h0: number,
  rot: number,
): [number, number][] {
  let cells: [number, number][] = [];
  if (grid && grid.length > 0) {
    for (let x = 0; x < w0; x++) for (let y = 0; y < h0; y++) if (grid[x][y]) cells.push([x, h0 - 1 - y]);
  } else {
    for (let x = 0; x < w0; x++) for (let y = 0; y < h0; y++) cells.push([x, y]);
  }
  let w = w0;
  let h = h0;
  const r = ((rot % 4) + 4) % 4;
  for (let k = 0; k < r; k++) {
    const ww = w;
    cells = cells.map(([x, y]) => [y, ww - 1 - x]);
    [w, h] = [h, w];
  }
  cells.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  return cells;
}
