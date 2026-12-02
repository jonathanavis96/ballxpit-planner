import { describe, expect, it } from "vitest";
import { OdinError, offsetsOf, parseOdin } from "../src/odin.js";

/** A tiny Odin binary writer for synthetic streams. */
class W {
  b: number[] = [];
  u8(v: number) { this.b.push(v & 255); return this; }
  i32(v: number) { const d = new DataView(new ArrayBuffer(4)); d.setInt32(0, v, true); this.b.push(...new Uint8Array(d.buffer)); return this; }
  f32(v: number) { const d = new DataView(new ArrayBuffer(4)); d.setFloat32(0, v, true); this.b.push(...new Uint8Array(d.buffer)); return this; }
  i64(v: number) { const d = new DataView(new ArrayBuffer(8)); d.setBigInt64(0, BigInt(v), true); this.b.push(...new Uint8Array(d.buffer)); return this; }
  str(s: string, wide = false) {
    this.u8(wide ? 1 : 0).i32(s.length);
    for (const ch of s) { const c = ch.charCodeAt(0); this.u8(c); if (wide) this.u8(c >> 8); }
    return this;
  }
  bytes() { return new Uint8Array(this.b); }
}

describe("Odin binary reader", () => {
  it("reads nodes, scalars, strings, primitive arrays, 2-D arrays and references", () => {
    const w = new W();
    w.u8(2).u8(47).i32(0).str("Root, Asm").i32(7); // unnamed reference node, type 0, id 7
    w.u8(23).str("Count").i32(-5); // NamedInt
    w.u8(31).str("X").f32(1.5); // NamedFloat
    w.u8(43).str("Flag").u8(1); // NamedBoolean
    w.u8(39).str("Name").str("Café"); // latin-1 string
    w.u8(39).str("Wide").str("Ωmega", true); // UTF-16 string
    w.u8(27).str("Big").i64(271607); // NamedLong
    w.u8(45).str("Nothing"); // NamedNull
    w.u8(9).str("Ref").i32(3); // NamedInternalReference
    w.u8(3).str("Arr").u8(47).i32(1).str("System.Single[], mscorlib"); // named struct node of a float[]
    w.u8(6).i64(2).u8(8).i32(2).i32(4).f32(0.25).f32(-2).u8(7).u8(5); // array holding a primitive array
    w.u8(3).str("Grid").u8(48).i32(1); // same type id again
    w.u8(6).i64(4).u8(39).str("ranks").str("2|2").u8(24).i32(1).u8(24).i32(2).u8(24).i32(3).u8(24).i32(4).u8(7).u8(5);
    w.u8(24).i32(42); // UnnamedInt -> $items
    w.u8(5);
    const root = parseOdin(w.bytes()) as Record<string, unknown>;
    expect(root.$type).toBe("Root, Asm");
    expect(root.$id).toBe(7);
    expect(root.Count).toBe(-5);
    expect(root.X).toBe(1.5);
    expect(root.Flag).toBe(true);
    expect(root.Name).toBe("Café");
    expect(root.Wide).toBe("Ωmega");
    expect(root.Big).toBe(271607);
    expect(root.Nothing).toBe(null);
    expect(root.Ref).toEqual({ $ref: 3 });
    // inside a plain array the element type is unknown, so tools/odin.py reads by size (int32): kept as is
    expect((root.Arr as Record<string, unknown>).$array).toEqual([[1048576000, -1073741824]]);
    expect((root.Grid as Record<string, unknown>).$array).toEqual([[1, 2], [3, 4]]);
    expect(root.$items).toEqual([42]);
  });

  it("decodes a primitive array by its owning node's element type", () => {
    const w = new W();
    w.u8(4).u8(47).i32(0).str("System.Single[], mscorlib"); // unnamed struct node
    w.u8(8).i32(2).i32(4).f32(0.5).f32(3).u8(5);
    expect((parseOdin(w.bytes()) as Record<string, unknown>).$array).toEqual([0.5, 3]);
    const v = new W();
    v.u8(4).u8(47).i32(0).str("Something"); // unknown element type: by size (int32)
    v.u8(8).i32(1).i32(4).f32(0.5).u8(5);
    expect((parseOdin(v.bytes()) as Record<string, unknown>).$array).toEqual([1056964608]);
  });

  it("records offsets of named fixed-size values", () => {
    const w = new W();
    w.u8(2).u8(46).i32(1).u8(31).str("X").f32(2).u8(23).str("Rotation").i32(3).u8(5);
    const root = parseOdin(w.bytes(), true) as object;
    const off = offsetsOf(root);
    expect(off.get("X")).toEqual({ offset: 1 + 1 + 4 + 1 + 5 + 1, entry: 31 });
    expect(off.get("Rotation")!.entry).toBe(23);
  });

  it("refuses truncated and unknown data", () => {
    const w = new W();
    w.u8(2).u8(46).i32(1).u8(23).str("X").i32(1);
    expect(() => parseOdin(w.bytes())).toThrow(OdinError); // no EndOfNode
    expect(() => parseOdin(new Uint8Array([2, 46, 0, 0, 0, 0, 99]))).toThrow(/unknown entry 99/);
    expect(() => parseOdin(new Uint8Array([2, 46, 0, 0, 0, 0, 49]))).toThrow(/EndOfStream/);
  });
});
