//! Python behaviour the ported tools rely on (web/engine/src/py.ts): round() ties to even, round(x, n) on the exact
//! binary value, CPython 3.12 math.hypot bit for bit, f"{x:.Nf}" / {x:g} formatting, Python 3.12 sum() of floats.

/// Python 3 `round(v)`: nearest integer, ties to even.
#[inline]
pub fn py_round(v: f64) -> f64 {
    v.round_ties_even()
}

/// The exact decimal expansion of |a| (finite, < 1e21, >= 2^-40 or 0): integer digits and fraction digits
/// (trailing zeros kept, 100 fraction digits).
fn exact_fixed(a: f64) -> String {
    // Rust's `{:.100}` is exact for these magnitudes (at most 92 fractional binary digits), like toFixed(100).
    format!("{:.100}", a)
}

/// Python 3 `round(v, nd)` for nd >= 0: correctly rounded decimal, ties to even on the exact binary value.
pub fn py_round_to(v: f64, nd: usize) -> f64 {
    if !v.is_finite() || v == 0.0 {
        return v;
    }
    let a = v.abs();
    if a >= 1e21 || a < 2f64.powi(-40) || nd > 20 {
        return format!("{:.*}", nd.min(100), v).parse().unwrap();
    }
    let s = exact_fixed(a);
    let dot = s.find('.').unwrap();
    let head = &s[..dot + 1 + nd];
    let rest = &s[dot + 1 + nd..];
    let rb = rest.as_bytes();
    let first = (rb[0] - b'0') as i32;
    let tail = rb[1..].iter().any(|&c| c != b'0');
    let hb = head.as_bytes();
    let last_digit = (hb[hb.len() - 1 - if nd == 0 { 1 } else { 0 }] - b'0') as i32;
    let up = first > 5 || (first == 5 && (tail || last_digit % 2 == 1));
    let mut digits: Vec<u8> = head.bytes().filter(|&c| c != b'.').map(|c| c - b'0').collect();
    if up {
        let mut i = digits.len() as isize - 1;
        while i >= 0 && digits[i as usize] == 9 {
            digits[i as usize] = 0;
            i -= 1;
        }
        if i < 0 {
            digits.insert(0, 1);
        } else {
            digits[i as usize] += 1;
        }
    }
    let ds: String = digits.iter().map(|d| (b'0' + d) as char).collect();
    let int_len = ds.len() - nd;
    let txt = if nd > 0 { format!("{}.{}", &ds[..int_len], &ds[int_len..]) } else { ds };
    let r: f64 = txt.parse().unwrap();
    if v < 0.0 {
        -r
    } else {
        r
    }
}

/// Python `x % m` for a positive modulus.
#[inline]
pub fn py_mod(x: i64, m: i64) -> i64 {
    x.rem_euclid(m)
}

/// Python repr of a tuple of ints: `(3, 4)`, `(3,)`.
pub fn py_tuple(v: &[i64]) -> String {
    if v.len() == 1 {
        format!("({},)", v[0])
    } else {
        format!("({})", v.iter().map(|x| x.to_string()).collect::<Vec<_>>().join(", "))
    }
}

/// Python repr of a list of ints.
pub fn py_list(v: &[i64]) -> String {
    format!("[{}]", v.iter().map(|x| x.to_string()).collect::<Vec<_>>().join(", "))
}

const SPLIT: f64 = 134217729.0;
#[inline]
fn split(x: f64) -> (f64, f64) {
    let t = x * SPLIT;
    let hi = t - (t - x);
    (hi, x - hi)
}
#[inline]
fn dl_mul(x: f64, y: f64) -> (f64, f64) {
    let p = x * y;
    let (xh, xl) = split(x);
    let (yh, yl) = split(y);
    (p, ((xh * yh - p) + xh * yl + xl * yh) + xl * yl)
}
#[inline]
fn dl_fast_sum(a: f64, b: f64) -> (f64, f64) {
    let x = a + b;
    (x, b - (x - a))
}

/// Python 3.12 `math.hypot(a, b)`, bit for bit (CPython's vector_norm).
pub fn py_hypot(a: f64, b: f64) -> f64 {
    let max = a.abs().max(b.abs());
    if max == f64::INFINITY {
        return max;
    }
    if a.is_nan() || b.is_nan() {
        return f64::NAN;
    }
    if max == 0.0 {
        return 0.0;
    }
    let be = ((max.to_bits() >> 52) & 0x7ff) as i32;
    if be == 0 {
        return a.hypot(b);
    }
    let scale = 2f64.powi(-(be - 1022));
    let mut csum = 1.0;
    let mut f1 = 0.0;
    let mut f2 = 0.0;
    for v in [a, b] {
        let x = v * scale;
        let pr = dl_mul(x, x);
        let sm = dl_fast_sum(csum, pr.0);
        csum = sm.0;
        f1 += pr.1;
        f2 += sm.1;
    }
    let mut h = (csum - 1.0 + (f1 + f2)).sqrt();
    let pr = dl_mul(-h, h);
    let sm = dl_fast_sum(csum, pr.0);
    csum = sm.0;
    f1 += pr.1;
    f2 += sm.1;
    let x = csum - 1.0 + (f1 + f2);
    h += x / (2.0 * h);
    h / scale
}

/// Exact decimal digits of |v| (finite, < 1e21): integer digits and the fraction without trailing zeros.
fn exact_digits(a: f64) -> (String, String) {
    let s = exact_fixed(a);
    let dot = s.find('.').unwrap();
    let int = s[..dot].to_string();
    let frac = s[dot + 1..].trim_end_matches('0').to_string();
    (int, frac)
}

/// Round a digit string to its first `keep` digits, half to even on the exact remainder.
fn round_digits(d: &str, keep: isize) -> String {
    let db = d.as_bytes();
    if keep >= db.len() as isize {
        let mut s = d.to_string();
        while (s.len() as isize) < keep {
            s.push('0');
        }
        return s;
    }
    if keep < 0 {
        return String::new();
    }
    let keep = keep as usize;
    let head = &d[..keep];
    let first = (db[keep] - b'0') as i32;
    let tail = db[keep + 1..].iter().any(|&c| c != b'0');
    let last = if keep > 0 { (db[keep - 1] - b'0') as i32 } else { 0 };
    let up = first > 5 || (first == 5 && (tail || last % 2 == 1));
    if !up {
        return head.to_string();
    }
    let mut arr: Vec<u8> = head.bytes().map(|c| c - b'0').collect();
    let mut i = arr.len() as isize - 1;
    while i >= 0 && arr[i as usize] == 9 {
        arr[i as usize] = 0;
        i -= 1;
    }
    if i < 0 {
        arr.insert(0, 1);
    } else {
        arr[i as usize] += 1;
    }
    arr.iter().map(|d| (b'0' + d) as char).collect()
}

fn special(v: f64) -> Option<String> {
    if v.is_nan() {
        Some("nan".into())
    } else if v.is_infinite() {
        Some(if v > 0.0 { "inf".into() } else { "-inf".into() })
    } else {
        None
    }
}

/// Python `f"{v:.{nd}f}"`.
pub fn py_fmt_f(v: f64, nd: usize) -> String {
    if let Some(s) = special(v) {
        return s;
    }
    let neg = v.is_sign_negative();
    let a = v.abs();
    if a >= 1e21 {
        return format!("{:.*}", nd, v);
    }
    let (int, frac) = exact_digits(a);
    let mut fr = frac.clone();
    while fr.len() < nd {
        fr.push('0');
    }
    let r = round_digits(&(int.clone() + &fr), (int.len() + nd) as isize);
    let il = r.len() as isize - nd as isize;
    let txt = if nd > 0 {
        let ip = if il > 0 { &r[..il as usize] } else { "" };
        let ip = if ip.is_empty() { "0" } else { ip };
        format!("{}.{}", ip, &r[il.max(0) as usize..])
    } else if r.is_empty() {
        "0".to_string()
    } else {
        r
    };
    // strip leading zeros before a digit
    let t = txt.as_bytes();
    let mut k = 0;
    while k + 1 < t.len() && t[k] == b'0' && t[k + 1].is_ascii_digit() {
        k += 1;
    }
    format!("{}{}", if neg { "-" } else { "" }, &txt[k..])
}

/// Python `f"{v:.{p}g}"` (default precision 6).
pub fn py_fmt_g(v: f64, p: usize) -> String {
    if let Some(s) = special(v) {
        return s;
    }
    let p = if p == 0 { 1 } else { p };
    let neg = v.is_sign_negative();
    let a = v.abs();
    if a == 0.0 {
        return if neg { "-0".into() } else { "0".into() };
    }
    let (mut int, frac) = exact_digits(a);
    if int == "0" {
        int.clear();
    }
    let all = int.clone() + &frac;
    let lead = all.bytes().position(|c| (b'1'..=b'9').contains(&c)).unwrap();
    let mut exp = int.len() as isize - 1 - lead as isize;
    let mut sig = round_digits(&all[lead..], p as isize);
    if sig.len() > p {
        sig.truncate(p);
        exp += 1;
    }
    let strip = |s: String| -> String {
        if s.contains('.') {
            s.trim_end_matches('0').trim_end_matches('.').to_string()
        } else {
            s
        }
    };
    let out = if exp >= -4 && exp < p as isize {
        let o = if exp >= 0 {
            let e1 = (exp + 1) as usize;
            let mut ip: String = sig.chars().take(e1).collect();
            while ip.len() < e1 {
                ip.push('0');
            }
            let fp: String = sig.chars().skip(e1).collect();
            if fp.is_empty() {
                ip
            } else {
                format!("{}.{}", ip, fp)
            }
        } else {
            format!("0.{}{}", "0".repeat((-exp - 1) as usize), sig)
        };
        strip(o)
    } else {
        let m = if sig.len() > 1 { format!("{}.{}", &sig[..1], &sig[1..]) } else { sig.clone() };
        let m = strip(m);
        format!("{}e{}{:02}", m, if exp < 0 { "-" } else { "+" }, exp.abs())
    };
    format!("{}{}", if neg { "-" } else { "" }, out)
}

/// Python `repr(x)` of a float.
pub fn py_float_repr(x: f64) -> String {
    if let Some(s) = special(x) {
        return s;
    }
    if x == 0.0 {
        return if x.is_sign_negative() { "-0.0".into() } else { "0.0".into() };
    }
    // shortest round-trip digits
    let e = format!("{:e}", x); // e.g. "-1.5e-5", "1e21"
    let (mant, exp) = e.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let neg = mant.starts_with('-');
    let mant = mant.trim_start_matches('-');
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let sign = if neg { "-" } else { "" };
    if (-4..16).contains(&exp) {
        let n = digits.len() as i32;
        let s = if exp >= 0 {
            let ip = exp + 1;
            if n <= ip {
                format!("{}{}.0", digits, "0".repeat((ip - n) as usize))
            } else {
                format!("{}.{}", &digits[..ip as usize], &digits[ip as usize..])
            }
        } else {
            format!("0.{}{}", "0".repeat((-exp - 1) as usize), digits)
        };
        format!("{}{}", sign, s)
    } else {
        let m = if digits.len() > 1 { format!("{}.{}", &digits[..1], &digits[1..]) } else { digits.clone() };
        format!("{}{}e{}{:02}", sign, m, if exp < 0 { "-" } else { "+" }, exp.abs())
    }
}

/// Python `str(x)` of a float that came from a float literal (pyFloatStr in py.ts): ints as "1.0".
pub fn py_float_str(x: f64) -> String {
    py_float_repr(x)
}

/// JavaScript `String(x)` of a number.
pub fn js_num(x: f64) -> String {
    if x.is_nan() {
        return "NaN".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "Infinity".into() } else { "-Infinity".into() };
    }
    if x == 0.0 {
        return "0".into();
    }
    let e = format!("{:e}", x);
    let (mant, exp) = e.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let neg = mant.starts_with('-');
    let mant = mant.trim_start_matches('-');
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let sign = if neg { "-" } else { "" };
    let k = digits.len() as i32;
    let n = exp + 1;
    let s = if k <= n && n <= 21 {
        format!("{}{}", digits, "0".repeat((n - k) as usize))
    } else if 0 < n && n <= 21 {
        format!("{}.{}", &digits[..n as usize], &digits[n as usize..])
    } else if -6 < n && n <= 0 {
        format!("0.{}{}", "0".repeat((-n) as usize), digits)
    } else {
        let m = if k > 1 { format!("{}.{}", &digits[..1], &digits[1..]) } else { digits.clone() };
        format!("{}e{}{}", m, if n - 1 < 0 { "-" } else { "+" }, (n - 1).abs())
    };
    format!("{}{}", sign, s)
}

/// Python 3.12 `sum(xs)` of floats (Neumaier-compensated).
pub fn py_sum(xs: &[f64]) -> f64 {
    if xs.is_empty() {
        return 0.0;
    }
    let mut f = 0.0 + xs[0];
    let mut c = 0.0;
    for &x in &xs[1..] {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

/// Incremental Python sum() (same result as py_sum over the pushed values).
#[derive(Clone, Copy, Default)]
pub struct PySum {
    f: f64,
    c: f64,
    n: usize,
}
impl PySum {
    pub fn new() -> Self {
        Self::default()
    }
    #[inline]
    pub fn add(&mut self, x: f64) {
        if self.n == 0 {
            self.f = 0.0 + x;
        } else {
            let t = self.f + x;
            if self.f.abs() >= x.abs() {
                self.c += (self.f - t) + x;
            } else {
                self.c += (x - t) + self.f;
            }
            self.f = t;
        }
        self.n += 1;
    }
    pub fn get(&self) -> f64 {
        if self.n == 0 {
            return 0.0;
        }
        if self.c != 0.0 && self.c.is_finite() {
            self.f + self.c
        } else {
            self.f
        }
    }
}

/// Left-pad / right-pad helpers (JS padStart / padEnd, by chars).
pub fn lpad(s: &str, n: usize) -> String {
    let len = s.chars().count();
    if len >= n {
        s.to_string()
    } else {
        format!("{}{}", " ".repeat(n - len), s)
    }
}
pub fn rpad(s: &str, n: usize) -> String {
    let len = s.chars().count();
    if len >= n {
        s.to_string()
    } else {
        format!("{}{}", s, " ".repeat(n - len))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture(name: &str) -> serde_json::Value {
        let p = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/");
        serde_json::from_str(&std::fs::read_to_string(format!("{}{}", p, name)).unwrap()).unwrap()
    }

    #[test]
    fn round_ties_even() {
        let v: Vec<f64> = [0.5, 1.5, 2.5, -0.5, -1.5, -2.5, 2.4999, 2.5001].iter().map(|&x| py_round(x)).collect();
        assert_eq!(v, vec![0.0, 2.0, 2.0, -0.0, -2.0, -2.0, 2.0, 3.0]);
        assert_eq!(py_round_to(0.0625, 3), 0.062);
        assert_eq!(py_round_to(0.1875, 3), 0.188);
        assert_eq!(py_round_to(2.675, 2), 2.67);
        assert_eq!(py_round_to((7.0 - 0.3) * 1.125, 3), 7.538);
        assert_eq!(py_round_to((11.0 - 0.3) * 1.125, 3), 12.037);
    }

    #[test]
    fn round_fixture() {
        let fx = fixture("round.json");
        let mut bad = 0;
        for c in fx["cases"].as_array().unwrap() {
            let x = c[0].as_f64().unwrap();
            let nd = c[1].as_u64().unwrap() as usize;
            let want = c[2].as_f64().unwrap();
            if py_round_to(x, nd) != want {
                bad += 1;
            }
        }
        assert_eq!(bad, 0);
    }

    #[test]
    fn hypot_fixture() {
        let fx = fixture("hypot.json");
        let mut bad = 0;
        for p in fx["pairs"].as_array().unwrap() {
            let (a, b, h) = (p[0].as_f64().unwrap(), p[1].as_f64().unwrap(), p[2].as_f64().unwrap());
            if py_hypot(a, b).to_bits() != h.to_bits() {
                bad += 1;
            }
        }
        assert_eq!(bad, 0);
        assert_eq!(py_hypot(0.9053872227668762, 0.42458686232566833), 1.0000000134045366);
    }

    #[test]
    fn fmt_fixture() {
        let fx = fixture("pyfmt.json");
        let mut bad = vec![];
        for r in fx.as_array().unwrap() {
            let x = r[0].as_f64().unwrap();
            let got = [py_fmt_f(x, 0), py_fmt_f(x, 1), py_fmt_f(x, 2), py_fmt_f(x, 3), py_fmt_g(x, 6), py_fmt_g(x, 3)];
            let want: Vec<String> = (1..7).map(|i| r[i].as_str().unwrap().to_string()).collect();
            if got.to_vec() != want {
                bad.push((x, got, want));
            }
        }
        assert!(bad.is_empty(), "{:?}", &bad[..bad.len().min(5)]);
    }

    #[test]
    fn reprs() {
        assert_eq!(py_float_repr(0.5), "0.5");
        assert_eq!(py_float_repr(1.0), "1.0");
        assert_eq!(py_float_repr(1e-05), "1e-05");
        assert_eq!(py_float_repr(1e16), "1e+16");
        assert_eq!(py_float_repr(123456789012345.0), "123456789012345.0");
        assert_eq!(js_num(21.0), "21");
        assert_eq!(js_num(0.3375), "0.3375");
        assert_eq!(js_num(1e21), "1e+21");
        assert_eq!(js_num(1e-7), "1e-7");
        assert_eq!(js_num(-12.037), "-12.037");
    }
}
