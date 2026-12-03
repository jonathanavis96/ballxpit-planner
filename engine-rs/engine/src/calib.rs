//! Calibrated forecast bands: where the simulator's spread is known to be too narrow against the game.
//!
//! Gold (sim-trace, 3 Dec 2026): over five memory-traced harvests the game's gold had z-scores -2.88, +0.89, -0.67,
//! +0.34 and +4.37 against 64-seed simulated ensembles, and the simulator's p10-p90 band covered 2 of 5. So its gold
//! spread is about 2.5x too narrow; stone, wood and wheat match. Until the bit-exact f32 work closes the gap, every
//! gold forecast shown (the search's plan summary, Buy next, the website) uses this band: the ensemble's median, and
//! p10 / p90 at GOLD_SPREAD_FACTOR x the ensemble's standard deviation around it (normal quantiles, never below 0),
//! labelled "calibrated". tools/layout.py GOLD_SPREAD_FACTOR is the same number (its selftest checks).

/// How much wider than the simulator's the gold spread is (sim-trace's 5 traced harvests, 3 Dec 2026).
pub const GOLD_SPREAD_FACTOR: f64 = 2.7;
/// The standard normal's 90 % quantile: p10 / p90 = median -/+ Z90 x sd.
pub const Z90: f64 = 1.2815515655446004;
/// The label shown next to a calibrated band.
pub const LABEL: &str = "calibrated";

/// A calibrated band: `median`, `p10`, `p90`, plus the simulator's own `sim_p10` / `sim_p90` and `sd`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Band {
    pub median: f64,
    pub mean: f64,
    pub p10: f64,
    pub p90: f64,
    pub sim_p10: f64,
    pub sim_p90: f64,
    pub sd: f64,
}

fn quantile(v: &[f64], p: f64) -> f64 {
    if v.is_empty() {
        return 0.0;
    }
    let h = (v.len() - 1) as f64 * p;
    let lo = h.floor() as usize;
    let hi = (lo + 1).min(v.len() - 1);
    v[lo] + (v[hi] - v[lo]) * (h - lo as f64)
}

/// The calibrated gold band of an ensemble's per-run gold (as harvest_sim.quantile: linear between order statistics).
pub fn gold_band(runs: &[f64]) -> Band {
    let mut v = runs.to_vec();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let n = v.len().max(1) as f64;
    let mean = v.iter().sum::<f64>() / n;
    let sd = (v.iter().map(|x| (x - mean) * (x - mean)).sum::<f64>() / n).sqrt();
    let median = quantile(&v, 0.5);
    let w = Z90 * GOLD_SPREAD_FACTOR * sd;
    Band { median, mean, p10: (median - w).max(0.0), p90: median + w, sim_p10: quantile(&v, 0.1), sim_p90: quantile(&v, 0.9), sd }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn band_is_wider_and_never_negative() {
        let b = gold_band(&[10.0, 12.0, 14.0, 16.0, 18.0]);
        assert_eq!(b.median, 14.0);
        assert!((b.sd - 8f64.sqrt()).abs() < 1e-12);
        assert!((b.p90 - (14.0 + Z90 * 2.7 * 8f64.sqrt())).abs() < 1e-12);
        assert!(b.p10 >= 0.0 && b.p90 - b.p10 > b.sim_p90 - b.sim_p10);
        assert_eq!(gold_band(&[0.0, 0.0, 30.0]).p10, 0.0);
    }
}
