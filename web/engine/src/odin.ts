/**
 * Minimal reader for the Sirenix Odin Serializer *binary* format, as used by BALL x PIT saves. A port of
 * tools/odin.py that produces the same plain tree:
 *   reference/struct node -> object with "$type" (type name or null), "$id" (reference nodes only), named children
 *                            by name, unnamed children appended to "$items", an inner array -> "$array"
 *   array                 -> array (a 2-D array with a "ranks" entry -> array of rows)
 *   primitive array       -> array of numbers (element type read from the owning node's type name)
 *   internal reference    -> {"$ref": id}; external -> {"$extref"} / {"$extguid"} / {"$extstr"}
 * Format reference: TeamSirenix/odin-serializer (BinaryDataReader, BinaryEntryType, Apache-2.0).
 *
 * With `recordOffsets`, the reader also notes, per node, the file offset and entry type of each named fixed-size
 * value (what tools/save_layout.py's OffsetReader keeps in "$off"); read them with `offsetsOf(node)`, and those of
 * unnamed ones by item index ("$ioff") with `itemOffsetsOf(node)`.
 */

export type OdinValue = null | boolean | number | string | OdinNode | OdinValue[];
export interface OdinNode {
  [key: string]: OdinValue;
}

export const ENTRY: Record<number, string> = {
  1: "NamedStartOfReferenceNode", 2: "UnnamedStartOfReferenceNode",
  3: "NamedStartOfStructNode", 4: "UnnamedStartOfStructNode",
  5: "EndOfNode", 6: "StartOfArray", 7: "EndOfArray", 8: "PrimitiveArray",
  9: "NamedInternalReference", 10: "UnnamedInternalReference",
  11: "NamedExternalReferenceByIndex", 12: "UnnamedExternalReferenceByIndex",
  13: "NamedExternalReferenceByGuid", 14: "UnnamedExternalReferenceByGuid",
  15: "NamedSByte", 16: "UnnamedSByte", 17: "NamedByte", 18: "UnnamedByte",
  19: "NamedShort", 20: "UnnamedShort", 21: "NamedUShort", 22: "UnnamedUShort",
  23: "NamedInt", 24: "UnnamedInt", 25: "NamedUInt", 26: "UnnamedUInt",
  27: "NamedLong", 28: "UnnamedLong", 29: "NamedULong", 30: "UnnamedULong",
  31: "NamedFloat", 32: "UnnamedFloat", 33: "NamedDouble", 34: "UnnamedDouble",
  35: "NamedDecimal", 36: "UnnamedDecimal", 37: "NamedChar", 38: "UnnamedChar",
  39: "NamedString", 40: "UnnamedString", 41: "NamedGuid", 42: "UnnamedGuid",
  43: "NamedBoolean", 44: "UnnamedBoolean", 45: "NamedNull", 46: "UnnamedNull",
  47: "TypeName", 48: "TypeID", 49: "EndOfStream",
  50: "NamedExternalReferenceByString", 51: "UnnamedExternalReferenceByString",
};

/** Named scalar entry -> byte size (save_layout.py SCALAR_SIZE). */
export const SCALAR_SIZE: Record<number, number> = {
  15: 1, 17: 1, 19: 2, 21: 2, 23: 4, 25: 4, 27: 8, 29: 8, 31: 4, 33: 8, 43: 1,
};

type PrimKind = "i8" | "u8" | "i16" | "u16" | "i32" | "u32" | "i64" | "u64" | "f32" | "f64" | "bool";
const PRIM_SIZE: Record<PrimKind, number> = {
  i8: 1, u8: 1, i16: 2, u16: 2, i32: 4, u32: 4, i64: 8, u64: 8, f32: 4, f64: 8, bool: 1,
};
const PRIM_FMT: Record<string, PrimKind> = {
  "System.Int32": "i32", "System.UInt32": "u32", "System.Int16": "i16", "System.UInt16": "u16",
  "System.Int64": "i64", "System.UInt64": "u64", "System.Single": "f32", "System.Double": "f64",
  "System.Byte": "u8", "System.SByte": "i8", "System.Boolean": "bool", "System.Char": "u16",
};
const SIZE_FMT: Record<number, PrimKind> = { 1: "u8", 2: "i16", 4: "i32", 8: "i64" };

class PrimRaw {
  constructor(readonly n: number, readonly size: number, readonly start: number) {}
}

export class OdinError extends Error {}

export interface OffsetEntry {
  offset: number;
  entry: number;
}

const OFFSETS = new WeakMap<object, Map<string, OffsetEntry>>();

/** Offsets of the named fixed-size values of a node parsed with `recordOffsets` (save_layout.py "$off"). */
export function offsetsOf(node: object): Map<string, OffsetEntry> {
  return OFFSETS.get(node) ?? new Map();
}

const ITEM_OFFSETS = new WeakMap<object, Map<number, OffsetEntry>>();

/** Offsets of the unnamed fixed-size values of a node by their index in "$items" (save_layout.py "$ioff"),
 * e.g. the x and y of a UnityEngine.Vector2. */
export function itemOffsetsOf(node: object): Map<number, OffsetEntry> {
  return ITEM_OFFSETS.get(node) ?? new Map();
}

function hex(b: Uint8Array): string {
  let s = "";
  for (let i = 0; i < b.length; i++) s += b[i].toString(16).padStart(2, "0");
  return s;
}

function bigToNumber(v: bigint): number {
  return Number(v); // exact up to 2^53; BALL x PIT saves hold small counters only
}

export class OdinReader {
  private readonly dv: DataView;
  p = 0;
  private readonly types = new Map<number, string>();

  constructor(private readonly d: Uint8Array, private readonly recordOffsets = false) {
    this.dv = new DataView(d.buffer, d.byteOffset, d.byteLength);
  }

  private need(n: number): void {
    if (this.p + n > this.d.length) throw new OdinError(`unexpected end of data at ${this.p}`);
  }

  u8(): number {
    this.need(1);
    return this.d[this.p++];
  }

  i32(): number {
    this.need(4);
    const v = this.dv.getInt32(this.p, true);
    this.p += 4;
    return v;
  }

  private scalar(kind: PrimKind): number | boolean {
    this.need(PRIM_SIZE[kind]);
    const p = this.p;
    this.p += PRIM_SIZE[kind];
    return readPrim(this.dv, p, kind);
  }

  private bytes(n: number): Uint8Array {
    const b = this.d.subarray(this.p, this.p + n); // like a Python slice: short at the end of the data
    this.p += n;
    return b;
  }

  string(): string {
    const flag = this.u8();
    const n = this.i32();
    if (n < 0) throw new OdinError(`negative string length at ${this.p - 4}`);
    if (flag === 0) {
      const b = this.bytes(n);
      let s = "";
      for (let i = 0; i < b.length; i += 8192) s += String.fromCharCode(...b.subarray(i, i + 8192)); // latin-1
      return s;
    }
    const b = this.bytes(2 * n);
    if (b.length % 2) throw new OdinError("truncated UTF-16 string");
    const codes: number[] = [];
    for (let i = 0; i + 1 < b.length; i += 2) codes.push(b[i] | (b[i + 1] << 8));
    let s = "";
    for (let i = 0; i < codes.length; i += 8192) s += String.fromCharCode(...codes.slice(i, i + 8192));
    return s;
  }

  typeEntry(): string | null {
    const t = this.u8();
    if (t === 46) return null; // UnnamedNull
    if (t === 48) return this.types.get(this.i32()) ?? null;
    if (t === 47) {
      const tid = this.i32();
      const name = this.string();
      this.types.set(tid, name);
      return name;
    }
    throw new OdinError(`bad type entry ${t} at ${this.p - 1}`);
  }

  /** One entry whose type byte t was already read: [name, value]. */
  readValue(t: number): [string | null, OdinValue | PrimRaw] {
    const named = t <= 46 ? t % 2 === 1 : t === 50;
    if (t >= 1 && t <= 4) {
      const name = t === 1 || t === 3 ? this.string() : null;
      const typ = this.typeEntry();
      const node: OdinNode = { $type: typ };
      if (t === 1 || t === 2) node.$id = this.i32();
      this.readNodeBody(node);
      return [name, node];
    }
    if (t === 6) return [null, this.readArrayBody()];
    if (t === 8) {
      const n = this.i32();
      const size = this.i32();
      const start = this.p;
      if (n < 0 || size < 0) throw new OdinError(`bad primitive array at ${start}`);
      this.p += n * size;
      return [null, new PrimRaw(n, size, start)];
    }
    if (t === 50 || t === 51) {
      const name = t === 50 ? this.string() : null;
      return [name, { $extstr: this.string() }];
    }
    if (t < 1 || t > 46) throw new OdinError(`unknown entry ${t} (${ENTRY[t] ?? "None"}) at ${this.p - 1}`);
    const name = named ? this.string() : null;
    const base = named ? t : t - 1;
    switch (base) {
      case 15: return [name, this.scalar("i8")];
      case 17: return [name, this.scalar("u8")];
      case 19: return [name, this.scalar("i16")];
      case 21: return [name, this.scalar("u16")];
      case 23: return [name, this.scalar("i32")];
      case 25: return [name, this.scalar("u32")];
      case 27: return [name, this.scalar("i64")];
      case 29: return [name, this.scalar("u64")];
      case 31: return [name, this.scalar("f32")];
      case 33: return [name, this.scalar("f64")];
      case 9: return [name, { $ref: this.i32() }];
      case 11: return [name, { $extref: this.i32() }];
      case 13: { this.need(16); return [name, { $extguid: hex(this.bytes(16)) }]; }
      case 35: { this.need(16); return [name, { $decimal: hex(this.bytes(16)) }]; }
      case 37: return [name, String.fromCharCode(this.scalar("u16") as number)];
      case 39: return [name, this.string()];
      case 41: { this.need(16); return [name, { $guid: hex(this.bytes(16)) }]; }
      case 43: return [name, this.u8() !== 0];
      case 45: return [name, null];
    }
    throw new OdinError(`unknown entry ${t} (${ENTRY[t] ?? "None"}) at ${this.p - 1}`);
  }

  readNodeBody(node: OdinNode): void {
    for (;;) {
      const t = this.u8();
      if (t === 5) return;
      if (t === 49) throw new OdinError("EndOfStream inside node");
      const [name, val] = this.readValue(t);
      if (this.recordOffsets && name !== null && SCALAR_SIZE[t] !== undefined) {
        let m = OFFSETS.get(node);
        if (!m) OFFSETS.set(node, (m = new Map()));
        m.set(name, { offset: this.p - SCALAR_SIZE[t], entry: t });
      }
      if (this.recordOffsets && name === null && t <= 44 && t % 2 === 0 && SCALAR_SIZE[t - 1] !== undefined) {
        let m = ITEM_OFFSETS.get(node);
        if (!m) ITEM_OFFSETS.set(node, (m = new Map()));
        m.set(((node.$items as OdinValue[] | undefined) ?? []).length, { offset: this.p - SCALAR_SIZE[t - 1], entry: t });
      }
      if (val instanceof PrimRaw) {
        node.$array = this.decodePrim(node.$type as string | null, val);
      } else if (t === 6) {
        node.$array = val;
      } else if (name === null) {
        const items = (node.$items ??= []) as OdinValue[];
        items.push(val);
      } else {
        node[name] = val;
      }
    }
  }

  decodePrim(typ: string | null, val: PrimRaw): OdinValue {
    const { n, size, start } = val;
    let el = (typ ?? "").split(",")[0].trim();
    if (el.endsWith("[]")) el = el.slice(0, -2);
    let kind: PrimKind | undefined = PRIM_FMT[el];
    if (kind === undefined || PRIM_SIZE[kind] !== size) {
      kind = SIZE_FMT[size];
      if (kind === undefined) {
        return { $raw: hex(this.d.subarray(start, start + n * size)), n, size };
      }
    }
    if (start + n * size > this.d.length) throw new OdinError(`truncated primitive array at ${start}`);
    const out: OdinValue[] = new Array(n);
    for (let i = 0; i < n; i++) out[i] = readPrim(this.dv, start + i * size, kind);
    return out;
  }

  readArrayBody(): OdinValue[] {
    this.need(8);
    this.p += 8; // declared length (int64)
    const out: OdinValue[] = [];
    let ranks: number[] | null = null;
    for (;;) {
      const t = this.u8();
      if (t === 7) break;
      let [name, val] = this.readValue(t);
      if (val instanceof PrimRaw) val = this.decodePrim(null, val);
      if (name === "ranks") {
        ranks = String(val).split("|").map((x) => parseInt(x, 10));
        continue;
      }
      out.push(val);
    }
    if (ranks && ranks.length === 2) {
      const w = ranks[1];
      const rows: OdinValue[] = [];
      for (let i = 0; i < ranks[0]; i++) rows.push(out.slice(i * w, (i + 1) * w));
      return rows;
    }
    return out;
  }

  readRoot(): OdinValue {
    const t = this.u8();
    const [, val] = this.readValue(t);
    if (val instanceof PrimRaw) return this.decodePrim(null, val);
    return val;
  }
}

function readPrim(dv: DataView, p: number, kind: PrimKind): number | boolean {
  switch (kind) {
    case "i8": return dv.getInt8(p);
    case "u8": return dv.getUint8(p);
    case "i16": return dv.getInt16(p, true);
    case "u16": return dv.getUint16(p, true);
    case "i32": return dv.getInt32(p, true);
    case "u32": return dv.getUint32(p, true);
    case "i64": return bigToNumber(dv.getBigInt64(p, true));
    case "u64": return bigToNumber(dv.getBigUint64(p, true));
    case "f32": return dv.getFloat32(p, true);
    case "f64": return dv.getFloat64(p, true);
    case "bool": return dv.getUint8(p) !== 0;
  }
}

/** Parse a whole save into the plain tree (odin.load). */
export function parseOdin(data: Uint8Array, recordOffsets = false): OdinValue {
  return new OdinReader(data, recordOffsets).readRoot();
}
