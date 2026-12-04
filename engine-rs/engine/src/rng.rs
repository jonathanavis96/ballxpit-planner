//! The engine's seeded PRNG (web/engine/src/rng.ts): Python's `random.Random(seed)`, exactly. MT19937 seeded with
//! init_by_array over the 32-bit words of |seed|, and CPython's draw algorithms (random() from two 32-bit outputs,
//! randint and choice through _randbelow, sample(range(n), 2) by the pool method). The same sequence as the
//! TypeScript engine and tools/layout.py, so a search with the same seed and budget follows the same trajectory in
//! Python, Node, a browser and here.

const N: usize = 624;
const M: usize = 397;

#[derive(Clone, Debug)]
pub struct Rng {
    mt: [u32; N],
    mti: usize,
}

impl Rng {
    /// random.Random(seed).
    pub fn new(seed: u32) -> Self {
        Self::from_u64(seed as u64)
    }

    /// random.Random(seed) for a seed up to 2^64 - 1.
    pub fn from_u64(seed: u64) -> Self {
        let mut key = Vec::with_capacity(2);
        let mut n = seed;
        while n > 0 {
            key.push(n as u32);
            n >>= 32;
        }
        if key.is_empty() {
            key.push(0);
        }
        let mut r = Rng { mt: [0; N], mti: N };
        r.init_by_array(&key);
        r
    }

    /// From a JS number seed (rng.ts: |trunc(seed)|; not finite: 0).
    pub fn from_f64(seed: f64) -> Self {
        let s = if seed.is_finite() { seed.trunc().abs() as u64 } else { 0 };
        Self::from_u64(s)
    }

    fn init_genrand(&mut self, s: u32) {
        self.mt[0] = s;
        for i in 1..N {
            let p = self.mt[i - 1] ^ (self.mt[i - 1] >> 30);
            self.mt[i] = 1812433253u32.wrapping_mul(p).wrapping_add(i as u32);
        }
        self.mti = N;
    }

    fn init_by_array(&mut self, key: &[u32]) {
        self.init_genrand(19650218);
        let (mut i, mut j) = (1usize, 0usize);
        for _ in 0..N.max(key.len()) {
            let p = self.mt[i - 1] ^ (self.mt[i - 1] >> 30);
            self.mt[i] = (self.mt[i] ^ p.wrapping_mul(1664525)).wrapping_add(key[j]).wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= N {
                self.mt[0] = self.mt[N - 1];
                i = 1;
            }
            if j >= key.len() {
                j = 0;
            }
        }
        for _ in 0..N - 1 {
            let p = self.mt[i - 1] ^ (self.mt[i - 1] >> 30);
            self.mt[i] = (self.mt[i] ^ p.wrapping_mul(1566083941)).wrapping_sub(i as u32);
            i += 1;
            if i >= N {
                self.mt[0] = self.mt[N - 1];
                i = 1;
            }
        }
        self.mt[0] = 0x8000_0000;
    }

    /// Next 32-bit unsigned integer (genrand_uint32).
    #[inline]
    pub fn next_u32(&mut self) -> u32 {
        if self.mti >= N {
            let mag = |y: u32| if y & 1 != 0 { 0x9908_b0df } else { 0 };
            for kk in 0..N - M {
                let y = (self.mt[kk] & 0x8000_0000) | (self.mt[kk + 1] & 0x7fff_ffff);
                self.mt[kk] = self.mt[kk + M] ^ (y >> 1) ^ mag(y);
            }
            for kk in N - M..N - 1 {
                let y = (self.mt[kk] & 0x8000_0000) | (self.mt[kk + 1] & 0x7fff_ffff);
                self.mt[kk] = self.mt[kk + M - N] ^ (y >> 1) ^ mag(y);
            }
            let y = (self.mt[N - 1] & 0x8000_0000) | (self.mt[0] & 0x7fff_ffff);
            self.mt[N - 1] = self.mt[M - 1] ^ (y >> 1) ^ mag(y);
            self.mti = 0;
        }
        let mut y = self.mt[self.mti];
        self.mti += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c_5680;
        y ^= (y << 15) & 0xefc6_0000;
        y ^= y >> 18;
        y
    }

    /// Uniform float in [0, 1) with 53 random bits (Python's random()).
    #[inline]
    pub fn random(&mut self) -> f64 {
        let a = (self.next_u32() >> 5) as f64;
        let b = (self.next_u32() >> 6) as f64;
        (a * 67108864.0 + b) / 9007199254740992.0
    }

    /// getrandbits(k) for 1 <= k <= 32.
    #[inline]
    pub fn getrandbits(&mut self, k: u32) -> u32 {
        self.next_u32() >> (32 - k)
    }

    /// Python's _randbelow(n) for 1 <= n <= 2^32.
    #[inline]
    pub fn randbelow(&mut self, n: u64) -> u64 {
        assert!(n >= 1 && n <= 1 << 32, "randbelow: n out of range");
        let k = 64 - n.leading_zeros();
        let k = k.min(32);
        loop {
            let r = if n == 1 << 32 { self.next_u32() as u64 } else { self.getrandbits(k) as u64 };
            if r < n {
                return r;
            }
        }
    }

    /// Integer in [lo, hi], both inclusive (Python's randint).
    #[inline]
    pub fn randint(&mut self, lo: i64, hi: i64) -> i64 {
        lo + self.randbelow((hi - lo + 1) as u64) as i64
    }

    /// An index below n (Python's _randbelow, as choice draws it).
    #[inline]
    pub fn index(&mut self, n: usize) -> usize {
        self.randbelow(n as u64) as usize
    }

    /// Python's choice(seq).
    pub fn choice<'a, T>(&mut self, a: &'a [T]) -> &'a T {
        let i = self.index(a.len());
        &a[i]
    }

    /// Python's uniform(a, b).
    #[inline]
    pub fn uniform(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.random()
    }

    /// Python's sample(range(n), n): a permutation of 0..n as CPython draws it (the pool method while n fits its set
    /// size, 21 + 4 ** ceil(log(3n, 4)) for n > 5, else the selected-set method).
    pub fn sample_all(&mut self, n: usize) -> Vec<usize> {
        let mut setsize = 21usize;
        if n > 5 {
            setsize += 4usize.pow((((n * 3) as f64).ln() / 4f64.ln()).ceil() as u32);
        }
        let mut out = Vec::with_capacity(n);
        if n <= setsize {
            let mut pool: Vec<usize> = (0..n).collect();
            for i in 0..n {
                let j = self.index(n - i);
                out.push(pool[j]);
                pool[j] = pool[n - i - 1];
            }
        } else {
            let mut seen = vec![false; n];
            for _ in 0..n {
                let mut j = self.index(n);
                while seen[j] {
                    j = self.index(n);
                }
                seen[j] = true;
                out.push(j);
            }
        }
        out
    }

    /// Python's sample(range(n), 2): two distinct indices as CPython draws them (pool method up to n = 21).
    pub fn sample2(&mut self, n: usize) -> (usize, usize) {
        assert!(n >= 2, "sample larger than population");
        let j0 = self.index(n);
        if n <= 21 {
            let j1 = self.index(n - 1);
            return (j0, if j1 == j0 { n - 1 } else { j1 });
        }
        let mut j1 = self.index(n);
        while j1 == j0 {
            j1 = self.index(n);
        }
        (j0, j1)
    }
}

#[cfg(test)]
mod tests {
    use super::Rng;

    #[test]
    fn matches_python_random() {
        // python3: r = random.Random(1); [r.getrandbits(32), r.random(), r.randint(-4, 4), r.choice([1..7]),
        // r.uniform(-6, 6), *r.sample(range(7), 2), *r.sample(range(30), 2), r.randint(0, 1000000)];
        // random.Random(5000000000).random(); random.Random(0).random()
        let mut r = Rng::new(1);
        assert_eq!(r.next_u32(), 577090037);
        assert_eq!(r.random(), 0.5692038748222122);
        assert_eq!(r.randint(-4, 4), -3);
        assert_eq!(*r.choice(&[1, 2, 3, 4, 5, 6, 7]), 3);
        assert_eq!(r.uniform(-6.0, 6.0), -4.584975555947267);
        assert_eq!(r.sample2(7), (6, 3));
        assert_eq!(r.sample2(30), (15, 20));
        assert_eq!(r.randint(0, 1000000), 398055);
        assert_eq!(Rng::from_u64(5000000000).random(), 0.08666010167354754);
        assert_eq!(Rng::new(0).random(), 0.8444218515250481);
        assert_eq!(Rng::from_f64(-1.7).random(), Rng::new(1).random());
    }
}
