import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { type GameData, loadGameData } from "../index.js";

export const ENGINE = join(dirname(fileURLToPath(import.meta.url)), "..");
export const ROOT = join(ENGINE, "..", "..");

export function gd(): GameData {
  return loadGameData(JSON.parse(readFileSync(join(ENGINE, "data", "gamedata.json"), "utf8")));
}

export function repoJson<T = unknown>(rel: string): T {
  return JSON.parse(readFileSync(join(ROOT, rel), "utf8")) as T;
}

/** A git-ignored save copy (data/raw/save/...), or null when this machine has none. */
export function rawSave(rel = "data/raw/save/meta1.yankai"): Uint8Array | null {
  const p = join(ROOT, rel);
  return existsSync(p) ? new Uint8Array(readFileSync(p)) : null;
}
