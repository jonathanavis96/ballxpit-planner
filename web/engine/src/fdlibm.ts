/**
 * sin, cos and atan2 from fdlibm (as in V8's src/base/ieee754.cc), a line-for-line twin of tools/fdlibm.py.
 *
 * The harvest simulator is chaotic: a launch 1 ulp off bounces elsewhere after a few dozen bounces. Math.sin / cos /
 * atan2 differ between JavaScript engines and from glibc in the last bit for a few per cent of arguments, so the
 * launches every evaluation simulates are computed here instead, with + - * / only: the same bits in Python, Node and
 * every browser. Arguments up to 2^19 * pi/2.
 */
const F64 = new Float64Array(1);
const U32 = new Uint32Array(F64.buffer);
const LITTLE = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;
const HI = LITTLE ? 1 : 0;
const LO = LITTLE ? 0 : 1;

function hi(x: number): number {
  F64[0] = x;
  return U32[HI] | 0;
}
function lo(x: number): number {
  F64[0] = x;
  return U32[LO] >>> 0;
}
function fromHi(h: number): number {
  U32[HI] = h >>> 0;
  U32[LO] = 0;
  return F64[0];
}

const NPIO2_HW = [0x3FF921FB, 0x400921FB, 0x4012D97C, 0x401921FB, 0x401F6A7A, 0x4022D97C, 0x4025FDBB, 0x402921FB,
  0x402C463A, 0x402F6A7A, 0x4031475C, 0x4032D97C, 0x40346B9C, 0x4035FDBB, 0x40378FDB, 0x403921FB,
  0x403AB41B, 0x403C463A, 0x403DD85A, 0x403F6A7A, 0x40407E4C, 0x4041475C, 0x4042106C, 0x4042D97C,
  0x4043A28C, 0x40446B9C, 0x404534AC, 0x4045FDBB, 0x4046C6CB, 0x40478FDB, 0x404858EB, 0x404921FB];
const INVPIO2 = 6.36619772367581382433e-01;
const PIO2_1 = 1.57079632673412561417e+00;
const PIO2_1T = 6.07710050650619224932e-11;
const PIO2_2 = 6.07710050630396597660e-11;
const PIO2_2T = 2.02226624879595063154e-21;
const PIO2_3 = 2.02226624871116645580e-21;
const PIO2_3T = 8.47842766036889956997e-32;

let Y0 = 0;
let Y1 = 0;

/** __ieee754_rem_pio2: returns n, sets Y0 + Y1 = x - n pi/2. */
function remPio2(x: number): number {
  const hx = hi(x);
  const ix = hx & 0x7FFFFFFF;
  if (ix <= 0x3FE921FB) {
    Y0 = x; Y1 = 0;
    return 0;
  }
  if (ix < 0x4002D97C) {
    if (hx > 0) {
      let z = x - PIO2_1;
      if (ix !== 0x3FF921FB) {
        Y0 = z - PIO2_1T; Y1 = (z - Y0) - PIO2_1T;
      } else {
        z -= PIO2_2;
        Y0 = z - PIO2_2T; Y1 = (z - Y0) - PIO2_2T;
      }
      return 1;
    }
    let z = x + PIO2_1;
    if (ix !== 0x3FF921FB) {
      Y0 = z + PIO2_1T; Y1 = (z - Y0) + PIO2_1T;
    } else {
      z += PIO2_2;
      Y0 = z + PIO2_2T; Y1 = (z - Y0) + PIO2_2T;
    }
    return -1;
  }
  if (ix <= 0x413921FB) {
    let t = Math.abs(x);
    const n = Math.trunc(t * INVPIO2 + 0.5);
    const fn = n;
    let r = t - fn * PIO2_1;
    let w = fn * PIO2_1T;
    let y0: number;
    if (n < 32 && ix !== NPIO2_HW[n - 1]) {
      y0 = r - w;
    } else {
      const j = ix >> 20;
      y0 = r - w;
      let i = j - ((hi(y0) >> 20) & 0x7FF);
      if (i > 16) {
        t = r;
        w = fn * PIO2_2;
        r = t - w;
        w = fn * PIO2_2T - ((t - r) - w);
        y0 = r - w;
        i = j - ((hi(y0) >> 20) & 0x7FF);
        if (i > 49) {
          t = r;
          w = fn * PIO2_3;
          r = t - w;
          w = fn * PIO2_3T - ((t - r) - w);
          y0 = r - w;
        }
      }
    }
    const y1 = (r - y0) - w;
    if (hx < 0) {
      Y0 = -y0; Y1 = -y1;
      return -n;
    }
    Y0 = y0; Y1 = y1;
    return n;
  }
  throw new Error("fdlibm: argument too large for this port");
}

const C1 = 4.16666666666666019037e-02, C2 = -1.38888888888741095749e-03, C3 = 2.48015872894767294178e-05;
const C4 = -2.75573143513906633035e-07, C5 = 2.08757232129817482790e-09, C6 = -1.13596475577881948265e-11;
const S1 = -1.66666666666666324348e-01, S2 = 8.33333333332248946124e-03, S3 = -1.98412698298579493134e-04;
const S4 = 2.75573137070700676789e-06, S5 = -2.50507602534068634195e-08, S6 = 1.58969099521155010221e-10;

function kcos(x: number, y: number): number {
  const ix = hi(x) & 0x7FFFFFFF;
  if (ix < 0x3E400000) return 1.0;
  const z = x * x;
  const r = z * (C1 + z * (C2 + z * (C3 + z * (C4 + z * (C5 + z * C6)))));
  if (ix < 0x3FD33333) return 1.0 - (0.5 * z - (z * r - x * y));
  const qx = ix > 0x3FE90000 ? 0.28125 : fromHi(ix - 0x00200000);
  const iz = 0.5 * z - qx;
  const a = 1.0 - qx;
  return a - (iz - (z * r - x * y));
}

function ksin(x: number, y: number, iy: number): number {
  const ix = hi(x) & 0x7FFFFFFF;
  if (ix < 0x3E400000) return x;
  const z = x * x;
  const v = z * x;
  const r = S2 + z * (S3 + z * (S4 + z * (S5 + z * S6)));
  if (iy === 0) return x + v * (S1 + z * r);
  return x - ((z * (0.5 * y - v * r) - y) - v * S1);
}

export function cos(x: number): number {
  const ix = hi(x) & 0x7FFFFFFF;
  if (ix <= 0x3FE921FB) return kcos(x, 0.0);
  if (ix >= 0x7FF00000) return x - x;
  const n = remPio2(x) & 3;
  if (n === 0) return kcos(Y0, Y1);
  if (n === 1) return -ksin(Y0, Y1, 1);
  if (n === 2) return -kcos(Y0, Y1);
  return ksin(Y0, Y1, 1);
}

export function sin(x: number): number {
  const ix = hi(x) & 0x7FFFFFFF;
  if (ix <= 0x3FE921FB) return ksin(x, 0.0, 0);
  if (ix >= 0x7FF00000) return x - x;
  const n = remPio2(x) & 3;
  if (n === 0) return ksin(Y0, Y1, 1);
  if (n === 1) return kcos(Y0, Y1);
  if (n === 2) return -ksin(Y0, Y1, 1);
  return -kcos(Y0, Y1);
}

const ATANHI = [4.63647609000806093515e-01, 7.85398163397448278999e-01, 9.82793723247329054082e-01, 1.57079632679489655800e+00];
const ATANLO = [2.26987774529616870924e-17, 3.06161699786838301793e-17, 1.39033110312309984516e-17, 6.12323399573676603587e-17];
const AT = [3.33333333333329318027e-01, -1.99999999998764832476e-01, 1.42857142725034663711e-01,
  -1.11111104054623557880e-01, 9.09088713343650656196e-02, -7.69187620504482999495e-02,
  6.66107313738753120669e-02, -5.83357013379057348645e-02, 4.97687799461593236017e-02,
  -3.65315727442169155270e-02, 1.62858201153657823623e-02];

export function atan(x: number): number {
  const hx = hi(x);
  const ix = hx & 0x7FFFFFFF;
  let id: number;
  if (ix >= 0x44100000) {
    if (x !== x) return x + x;
    return hx > 0 ? ATANHI[3] + ATANLO[3] : -ATANHI[3] - ATANLO[3];
  }
  if (ix < 0x3FDC0000) {
    if (ix < 0x3E400000) return x;
    id = -1;
  } else {
    x = Math.abs(x);
    if (ix < 0x3FF30000) {
      if (ix < 0x3FE60000) {
        id = 0;
        x = (2.0 * x - 1.0) / (2.0 + x);
      } else {
        id = 1;
        x = (x - 1.0) / (x + 1.0);
      }
    } else if (ix < 0x40038000) {
      id = 2;
      x = (x - 1.5) / (1.0 + 1.5 * x);
    } else {
      id = 3;
      x = -1.0 / x;
    }
  }
  let z = x * x;
  const w = z * z;
  const s1 = z * (AT[0] + w * (AT[2] + w * (AT[4] + w * (AT[6] + w * (AT[8] + w * AT[10])))));
  const s2 = w * (AT[1] + w * (AT[3] + w * (AT[5] + w * (AT[7] + w * AT[9]))));
  if (id < 0) return x - x * (s1 + s2);
  z = ATANHI[id] - ((x * (s1 + s2) - ATANLO[id]) - x);
  return hx < 0 ? -z : z;
}

const PI_O_4 = 7.8539816339744827900E-01;
const PI_O_2 = 1.5707963267948965580E+00;
const PI = 3.1415926535897931160E+00;
const PI_LO = 1.2246467991473531772E-16;

export function atan2(y: number, x: number): number {
  if (x !== x || y !== y) return x + y;
  const hx = hi(x), lx = lo(x), hy = hi(y), ly = lo(y);
  const ix = hx & 0x7FFFFFFF, iy = hy & 0x7FFFFFFF;
  if (hx - 0x3FF00000 === 0 && lx === 0) return atan(y);
  let m = ((hy >> 31) & 1) | ((hx >> 30) & 2);
  if ((iy | ly) === 0) {
    if (m === 0 || m === 1) return y;
    return m === 2 ? PI : -PI;
  }
  if ((ix | lx) === 0) return hy < 0 ? -PI_O_2 : PI_O_2;
  if (ix === 0x7FF00000) {
    if (iy === 0x7FF00000) return [PI_O_4, -PI_O_4, 3.0 * PI_O_4, -3.0 * PI_O_4][m];
    return [0.0, -0.0, PI, -PI][m];
  }
  if (iy === 0x7FF00000) return hy < 0 ? -PI_O_2 : PI_O_2;
  const k = (iy - ix) >> 20;
  let z: number;
  if (k > 60) {
    z = PI_O_2 + 0.5 * PI_LO;
    m &= 1;
  } else if (hx < 0 && k < -60) {
    z = 0.0;
  } else {
    z = atan(Math.abs(y / x));
  }
  if (m === 0) return z;
  if (m === 1) return -z;
  if (m === 2) return PI - (z - PI_LO);
  return (z - PI_LO) - PI;
}

const D2R = Math.PI / 180.0;
const R2D = 180.0 / Math.PI;
/** math.radians (CPython: d * (pi / 180)). */
export const radians = (d: number): number => d * D2R;
/** math.degrees (CPython: r * (180 / pi)). */
export const degrees = (r: number): number => r * R2D;
