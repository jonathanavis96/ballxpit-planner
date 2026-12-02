/**
 * Small helpers that reproduce Python behaviour the ported tools rely on, so results match the Python tools
 * exactly (see the parity checks in tools/parity_check.py).
 */

/** Python 3 `round(v)`: nearest integer, ties to even (banker's rounding). */
export function pyRound(v: number): number {
  const r = Math.round(v); // ties toward +infinity
  if (r - v === 0.5 && r % 2 !== 0) return r - 1;
  return r;
}

/** Python 3 `round(v, nd)` for nd >= 0: correctly rounded decimal, ties to even on the exact binary value. */
export function pyRoundTo(v: number, nd: number): number {
  if (!Number.isFinite(v) || v === 0) return v;
  const a = Math.abs(v);
  if (a >= 1e21 || a < 2 ** -40 || nd > 20) return parseFloat(v.toFixed(Math.min(nd, 100)));
  // toFixed(100) is the exact decimal expansion of the double here (at most 92 fractional binary digits).
  const s = a.toFixed(100);
  const dot = s.indexOf(".");
  const head = s.slice(0, dot + 1 + nd);
  const rest = s.slice(dot + 1 + nd);
  const first = rest.charCodeAt(0) - 48;
  const tail = /[1-9]/.test(rest.slice(1));
  const lastDigit = head.charCodeAt(head.length - 1 - (nd === 0 ? 1 : 0)) - 48;
  const up = first > 5 || (first === 5 && (tail || lastDigit % 2 === 1));
  let digits = head.replace(".", "");
  if (up) {
    const arr = digits.split("").map(Number);
    let i = arr.length - 1;
    while (i >= 0 && arr[i] === 9) arr[i--] = 0;
    if (i < 0) arr.unshift(1);
    else arr[i]++;
    digits = arr.join("");
  }
  const intLen = digits.length - nd;
  const txt = nd ? `${digits.slice(0, intLen)}.${digits.slice(intLen)}` : digits;
  const r = parseFloat(txt);
  return v < 0 ? -r : r;
}

/** Python `x % m` for a positive modulus (result has the sign of m). */
export function pyMod(x: number, m: number): number {
  return ((x % m) + m) % m;
}

/** Python `repr` of a tuple or list of ints, e.g. `(3, 4)` or `[1, 2]`. */
export function pyTuple(v: readonly (number | string)[]): string {
  return v.length === 1 ? `(${v[0]},)` : `(${v.join(", ")})`;
}

export function pyList(v: readonly (number | string)[]): string {
  return `[${v.map((x) => (typeof x === "string" ? `'${x}'` : String(x))).join(", ")}]`;
}

/** Python truthiness of a JSON-like value. */
export function truthy(v: unknown): boolean {
  if (v === null || v === undefined || v === false || v === 0 || v === "") return false;
  if (Array.isArray(v)) return v.length > 0;
  if (typeof v === "object") return Object.keys(v as object).length > 0;
  return true;
}

/** Python `isinstance(v, dict)` for parsed JSON / Odin trees. */
export function isDict(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Python sort of tuples of numbers (lexicographic). */
export function cmpTuple(a: readonly number[], b: readonly number[]): number {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) if (a[i] !== b[i]) return a[i] - b[i];
  return a.length - b.length;
}

const SPLIT = 134217729.0; // 2^27 + 1 (Veltkamp)
function split(x: number): [number, number] {
  const t = x * SPLIT;
  const hi = t - (t - x);
  return [hi, x - hi];
}
/** Exact product as (rounded, error): what CPython's dl_mul computes with fma. */
function dlMul(x: number, y: number): [number, number] {
  const p = x * y;
  const [xh, xl] = split(x);
  const [yh, yl] = split(y);
  return [p, ((xh * yh - p) + xh * yl + xl * yh) + xl * yl];
}
function dlFastSum(a: number, b: number): [number, number] {
  const x = a + b;
  return [x, b - (x - a)];
}
const F64 = new DataView(new ArrayBuffer(8));

/**
 * Python 3.12 `math.hypot(a, b)`, bit for bit: a port of CPython's vector_norm (Modules/mathmodule.c), lossless
 * scaling and squaring, then one differential correction. V8's Math.hypot differs in the last bit for about a
 * third of inputs, which can move the launch ray of tools/layout.py first_hit onto another tile.
 * Checked against Python on 250,000 pairs (test/py.test.ts keeps a sample).
 */
export function pyHypot(a: number, b: number): number {
  const max = Math.max(Math.abs(a), Math.abs(b));
  if (max === Infinity) return max;
  if (Number.isNaN(a) || Number.isNaN(b)) return NaN;
  if (max === 0) return 0;
  F64.setFloat64(0, max);
  const be = (F64.getUint16(0) >> 4) & 0x7ff;
  if (be === 0) return Math.hypot(a, b); // subnormal: not reachable for launch vectors
  const scale = 2 ** -(be - 1022); // frexp exponent
  let csum = 1.0;
  let f1 = 0;
  let f2 = 0;
  for (const v of [a, b]) {
    const x = v * scale;
    const pr = dlMul(x, x);
    const sm = dlFastSum(csum, pr[0]);
    csum = sm[0];
    f1 += pr[1];
    f2 += sm[1];
  }
  let h = Math.sqrt(csum - 1.0 + (f1 + f2));
  const pr = dlMul(-h, h);
  const sm = dlFastSum(csum, pr[0]);
  csum = sm[0];
  f1 += pr[1];
  f2 += sm[1];
  const x = csum - 1.0 + (f1 + f2);
  h += x / (2.0 * h);
  return h / scale;
}

/** The exact decimal digits of |v| (finite, < 1e21): integer digits and the fraction (up to 100 digits). */
function exactDigits(a: number): { int: string; frac: string } {
  const s = a.toFixed(100); // the exact expansion for these magnitudes
  const dot = s.indexOf(".");
  return { int: s.slice(0, dot), frac: s.slice(dot + 1).replace(/0+$/, "") };
}

/** Round a digit string (no point) to its first `keep` digits, half to even on the exact remainder. */
function roundDigits(d: string, keep: number): string {
  if (keep >= d.length) return d.padEnd(keep, "0");
  if (keep < 0) return "";
  const head = d.slice(0, keep);
  const first = d.charCodeAt(keep) - 48;
  const tail = /[1-9]/.test(d.slice(keep + 1));
  const last = keep ? d.charCodeAt(keep - 1) - 48 : 0;
  const up = first > 5 || (first === 5 && (tail || last % 2 === 1));
  if (!up) return head;
  const arr = head.split("").map(Number);
  let i = arr.length - 1;
  while (i >= 0 && arr[i] === 9) arr[i--] = 0;
  if (i < 0) arr.unshift(1);
  else arr[i]++;
  return arr.join("");
}

/** Python `f"{v:.{nd}f}"` (correctly rounded, ties to even on the exact binary value). */
export function pyFmtF(v: number, nd: number): string {
  if (!Number.isFinite(v)) return Number.isNaN(v) ? "nan" : v > 0 ? "inf" : "-inf";
  const neg = v < 0 || Object.is(v, -0);
  const a = Math.abs(v);
  if (a >= 1e21) return v.toFixed(nd);
  const { int, frac } = exactDigits(a);
  const r = roundDigits(int + frac.padEnd(nd, "0"), int.length + nd);
  const il = r.length - nd;
  const txt = nd ? `${r.slice(0, il) || "0"}.${r.slice(il)}` : r || "0";
  return (neg ? "-" : "") + txt.replace(/^0+(?=\d)/, "");
}

/** Python `f"{v:.{p}g}"` (default precision 6). */
export function pyFmtG(v: number, p = 6): string {
  if (!Number.isFinite(v)) return Number.isNaN(v) ? "nan" : v > 0 ? "inf" : "-inf";
  if (p === 0) p = 1;
  const neg = v < 0 || Object.is(v, -0);
  const a = Math.abs(v);
  if (a === 0) return neg ? "-0" : "0";
  let { int, frac } = exactDigits(a);
  if (int === "0") int = "";
  const all = int + frac;
  const lead = all.search(/[1-9]/);
  let exp = int.length - 1 - lead; // decimal exponent of the leading digit
  let sig = roundDigits(all.slice(lead), p);
  if (sig.length > p) { // carried into a new digit (9.99 -> 10.0)
    sig = sig.slice(0, p);
    exp += 1;
  }
  let out: string;
  if (exp >= -4 && exp < p) {
    if (exp >= 0) {
      const ip = sig.slice(0, exp + 1).padEnd(exp + 1, "0");
      const fp = sig.slice(exp + 1);
      out = fp ? `${ip}.${fp}` : ip;
    } else {
      out = `0.${"0".repeat(-exp - 1)}${sig}`;
    }
    if (out.includes(".")) out = out.replace(/0+$/, "").replace(/\.$/, "");
  } else {
    let m = sig.length > 1 ? `${sig[0]}.${sig.slice(1)}` : sig;
    if (m.includes(".")) m = m.replace(/0+$/, "").replace(/\.$/, "");
    out = `${m}e${exp < 0 ? "-" : "+"}${String(Math.abs(exp)).padStart(2, "0")}`;
  }
  return (neg ? "-" : "") + out;
}

/** Python `str(x)` / `repr(x)` of a float that came from a float literal or argument (1.0, 0.5, 1e-05). */
export function pyFloatStr(x: number): string {
  if (Number.isInteger(x) && Math.abs(x) < 1e16) return `${x}.0`;
  const s = String(x);
  return s.replace(/e([+-])(\d)$/, "e$10$2");
}

/** Python `str(v)` for JSON-like scalars (None, True, ints, strings). */
export function pyStr(v: unknown): string {
  if (v === null || v === undefined) return "None";
  if (v === true) return "True";
  if (v === false) return "False";
  return String(v);
}

/**
 * Python 3.12 `sum(xs)` of floats (start 0): the first item is added to the int 0, then CPython's float loop adds the
 * rest with Neumaier's compensated summation and adds the compensation at the end.
 */
export function pySum(xs: readonly number[]): number {
  if (!xs.length) return 0;
  let f = 0 + xs[0];
  let c = 0.0;
  for (let i = 1; i < xs.length; i++) {
    const x = xs[i];
    const t = f + x;
    if (Math.abs(f) >= Math.abs(x)) c += (f - t) + x;
    else c += (x - t) + f;
    f = t;
  }
  if (c && Number.isFinite(c)) f += c;
  return f;
}
