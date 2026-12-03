//! Bit sets over building indices (Python ints in tools/layout.py), as u32 words like web/engine/src/bits.ts.

pub type Mask = Vec<u32>;

#[inline]
pub fn nwords(n: usize) -> usize {
    ((n + 31) >> 5).max(1)
}
#[inline]
pub fn bit(m: &[u32], i: usize) -> bool {
    (m[i >> 5] >> (i & 31)) & 1 == 1
}
#[inline]
pub fn set_bit(m: &mut [u32], i: usize) {
    m[i >> 5] |= 1 << (i & 31);
}
#[inline]
pub fn clear_bit(m: &mut [u32], i: usize) {
    m[i >> 5] &= !(1 << (i & 31));
}
#[inline]
pub fn popcount(m: &[u32]) -> u32 {
    m.iter().map(|w| w.count_ones()).sum()
}
#[inline]
pub fn popcount_and(a: &[u32], b: &[u32]) -> u32 {
    a.iter().zip(b).map(|(x, y)| (x & y).count_ones()).sum()
}
pub fn and_into(out: &mut [u32], a: &[u32], b: &[u32]) {
    for w in 0..out.len() {
        out[w] = a[w] & b[w];
    }
}
pub fn bits_of(m: &[u32]) -> Vec<usize> {
    let mut out = Vec::new();
    for (w, &word) in m.iter().enumerate() {
        let mut x = word;
        while x != 0 {
            let tz = x.trailing_zeros() as usize;
            out.push(w * 32 + tz);
            x &= x - 1;
        }
    }
    out
}
pub fn mask_of(n: usize, pred: impl Fn(usize) -> bool) -> Mask {
    let mut m = vec![0u32; nwords(n)];
    for i in 0..n {
        if pred(i) {
            set_bit(&mut m, i);
        }
    }
    m
}
#[inline]
pub fn any_bit(m: &[u32]) -> bool {
    m.iter().any(|&w| w != 0)
}
