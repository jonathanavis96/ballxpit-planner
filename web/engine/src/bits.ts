/**
 * Bit sets over building indices (Python ints in tools/layout.py and tools/economy.py), as Uint32Array words.
 * Every set of one layout has the same number of words, nwords(n).
 */

export const nwords = (n: number): number => Math.max(1, (n + 31) >>> 5);

export function bit(m: Uint32Array, i: number): number {
  return (m[i >>> 5] >>> (i & 31)) & 1;
}

export function setBit(m: Uint32Array, i: number): void {
  m[i >>> 5] |= 1 << (i & 31);
}

export function clearBit(m: Uint32Array, i: number): void {
  m[i >>> 5] &= ~(1 << (i & 31));
}

export function popcnt32(x: number): number {
  x -= (x >>> 1) & 0x55555555;
  x = (x & 0x33333333) + ((x >>> 2) & 0x33333333);
  x = (x + (x >>> 4)) & 0x0f0f0f0f;
  return Math.imul(x, 0x01010101) >>> 24;
}

/** int.bit_count() */
export function popcount(m: Uint32Array): number {
  let c = 0;
  for (let w = 0; w < m.length; w++) c += popcnt32(m[w]);
  return c;
}

/** (a & b).bit_count() */
export function popcountAnd(a: Uint32Array, b: Uint32Array): number {
  let c = 0;
  for (let w = 0; w < a.length; w++) c += popcnt32(a[w] & b[w]);
  return c;
}

/** out = a & b (out may be a or b). */
export function andInto(out: Uint32Array, a: Uint32Array, b: Uint32Array): Uint32Array {
  for (let w = 0; w < out.length; w++) out[w] = a[w] & b[w];
  return out;
}

/** Indices of the set bits, ascending (Python's lowest-bit-first loops). */
export function bitsOf(m: Uint32Array): number[] {
  const out: number[] = [];
  for (let w = 0; w < m.length; w++) {
    let x = m[w];
    while (x) {
      const lb = x & -x;
      out.push(w * 32 + 31 - Math.clz32(lb));
      x ^= lb;
    }
  }
  return out;
}

export function maskOf(n: number, pred: (i: number) => boolean): Uint32Array {
  const m = new Uint32Array(nwords(n));
  for (let i = 0; i < n; i++) if (pred(i)) setBit(m, i);
  return m;
}

export function anyBit(m: Uint32Array): boolean {
  for (let w = 0; w < m.length; w++) if (m[w]) return true;
  return false;
}
