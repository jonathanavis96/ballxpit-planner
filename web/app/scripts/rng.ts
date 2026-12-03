/**
 * The engine's one seeded PRNG: Python's `random.Random(seed)`, exactly. It is the Mersenne Twister (MT19937) seeded
 * with init_by_array over the 32-bit words of |seed| (CPython's random_seed), and its draws are CPython's own
 * algorithms: random() from two 32-bit outputs (genrand_res53), randint and choice through _randbelow (getrandbits
 * with rejection), and sample(range(n), 2) by the pool method. So a search with the same seed and iteration budget
 * makes the same draws as tools/layout.py and follows the same trajectory move for move (tools/parity_check.py
 * `search` checks it), and gives the same layout in a browser, a Web Worker, Node and the Rust engine (engine-rs/engine/src/rng.rs).
 *
 * Until 2 Dec it was xoshiro128**, whose stream differs from Python's, so a seed meant a different search on the site
 * than on the PC. On data/save.json (1,500 trial moves) seeds 1-4 then averaged 731.90 against 788.14 in layout.py,
 * which failed parity's search check; over seeds 1-72 the means were 757.83 and 759.15 (within noise), and on the
 * same stream the two loops give bit-identical results: the gap was the luck of those four seeds' draws.
 */
const N = 624;
const M = 397;

export class Rng {
  private mt = new Uint32Array(N);
  private mti = N;

  /** random.Random(seed) for an integer seed (a non-integer is truncated; Python seeds by |seed|). */
  constructor(seed: number) {
    let n = Number.isFinite(seed) ? Math.abs(Math.trunc(seed)) : 0;
    const key: number[] = [];
    while (n > 0) {
      key.push(n % 4294967296);
      n = Math.floor(n / 4294967296);
    }
    if (!key.length) key.push(0);
    this.initByArray(key);
  }

  private initGenrand(s: number): void {
    const mt = this.mt;
    mt[0] = s >>> 0;
    for (let i = 1; i < N; i++) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = (Math.imul(1812433253, p) + i) >>> 0;
    }
    this.mti = N;
  }

  private initByArray(key: number[]): void {
    const mt = this.mt;
    this.initGenrand(19650218);
    let i = 1;
    let j = 0;
    for (let k = Math.max(N, key.length); k > 0; k--) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = ((mt[i] ^ Math.imul(p, 1664525)) + key[j] + j) >>> 0;
      i++;
      j++;
      if (i >= N) {
        mt[0] = mt[N - 1];
        i = 1;
      }
      if (j >= key.length) j = 0;
    }
    for (let k = N - 1; k > 0; k--) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = ((mt[i] ^ Math.imul(p, 1566083941)) - i) >>> 0;
      i++;
      if (i >= N) {
        mt[0] = mt[N - 1];
        i = 1;
      }
    }
    mt[0] = 0x80000000;
  }

  /** Next 32-bit unsigned integer (genrand_uint32). */
  nextU32(): number {
    const mt = this.mt;
    if (this.mti >= N) {
      let kk = 0;
      let y: number;
      for (; kk < N - M; kk++) {
        y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
        mt[kk] = mt[kk + M] ^ (y >>> 1) ^ (y & 1 ? 0x9908b0df : 0);
      }
      for (; kk < N - 1; kk++) {
        y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
        mt[kk] = mt[kk + (M - N)] ^ (y >>> 1) ^ (y & 1 ? 0x9908b0df : 0);
      }
      y = (mt[N - 1] & 0x80000000) | (mt[0] & 0x7fffffff);
      mt[N - 1] = mt[M - 1] ^ (y >>> 1) ^ (y & 1 ? 0x9908b0df : 0);
      this.mti = 0;
    }
    let y = mt[this.mti++];
    y ^= y >>> 11;
    y ^= (y << 7) & 0x9d2c5680;
    y ^= (y << 15) & 0xefc60000;
    y ^= y >>> 18;
    return y >>> 0;
  }

  /** Uniform float in [0, 1) with 53 random bits (Python's random()). */
  random(): number {
    const a = this.nextU32() >>> 5;
    const b = this.nextU32() >>> 6;
    return (a * 67108864 + b) / 2 ** 53;
  }

  /** getrandbits(k) for 1 <= k <= 32. */
  getrandbits(k: number): number {
    return this.nextU32() >>> (32 - k);
  }

  /** Python's _randbelow(n) for 1 <= n <= 2^32: k = n.bit_length() bits, drawn again until below n. */
  randbelow(n: number): number {
    const k = n > 0xffffffff ? 33 : 32 - Math.clz32(n);
    if (k > 32) throw new Error("randbelow: n above 2^32");
    let r = this.getrandbits(k);
    while (r >= n) r = this.getrandbits(k);
    return r;
  }

  /** Integer in [lo, hi], both inclusive (Python's randint). */
  randint(lo: number, hi: number): number {
    return lo + this.randbelow(hi - lo + 1);
  }

  /** Python's choice(seq). */
  choice<T>(a: readonly T[]): T {
    if (!a.length) throw new Error("choice from an empty sequence");
    return a[this.randbelow(a.length)];
  }

  /** Python's uniform(a, b). */
  uniform(a: number, b: number): number {
    return a + (b - a) * this.random();
  }

  /** Python's sample(range(n), 2): two distinct indices, drawn as CPython draws them (pool method up to n = 21). */
  sample2(n: number): [number, number] {
    if (n < 2) throw new Error("sample larger than population");
    if (n <= 21) {
      const j0 = this.randbelow(n);
      let j1 = this.randbelow(n - 1);
      if (j1 === j0) j1 = n - 1; // pool[j0] was replaced by pool[n - 1]
      return [j0, j1];
    }
    const j0 = this.randbelow(n);
    let j1 = this.randbelow(n);
    while (j1 === j0) j1 = this.randbelow(n);
    return [j0, j1];
  }
}
