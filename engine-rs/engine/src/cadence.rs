//! layout.harvest_cadence: harvests per hour of play estimated from the save (Buy next's payback hours, the app's
//! harvest rate). Python's rule as of 3 Dec; engine-rs is the reference from here on.

use crate::town::Town;

/// layout.harvest_cadence's estimate: harvests per hour of play, how it was found ("history", "lifetime" or "default")
/// and a sentence saying so.
#[derive(Clone, Debug, serde::Serialize)]
pub struct HarvestCadence {
    pub rate: f64,
    pub from: &'static str,
    pub source: String,
}

fn num_harvests(t: &Town) -> Option<f64> {
    match t.raw.get("num_harvests") {
        None | Some(serde_json::Value::Null) => None,
        Some(v) => Some(v.as_f64().or_else(|| v.as_str().and_then(|s| s.trim().parse().ok())).unwrap_or(0.0)),
    }
}

/// layout.harvest_cadence: from the save's history (the oldest other save of the
/// same game min_gap_h..window_h hours of play before this one, with at least 2 harvests between), else the save's
/// lifetime average (at least 3 harvests), else the default 0.5.
pub fn harvest_cadence(town: &Town, history: &[(&Town, &str)], window_h: f64, min_gap_h: f64) -> HarvestCadence {
    use crate::py::{js_num, py_fmt_f};
    let play_h = |t: &Town| t.stat("PlayTime") / 3600.0;
    let h = play_h(town);
    let n = num_harvests(town).unwrap_or(0.0);
    let mut best: Option<(f64, f64, &str)> = None;
    for (t, label) in history {
        let oh = play_h(t);
        let on = match num_harvests(t) {
            Some(v) => v,
            None => continue,
        };
        if oh == 0.0 || on > n || !(min_gap_h <= h - oh && h - oh <= window_h) || n - on < 2.0 {
            continue;
        }
        if best.map_or(true, |b| oh < b.1) {
            best = Some((on, oh, label));
        }
    }
    if let Some((on, oh, p)) = best {
        return HarvestCadence {
            rate: (n - on) / (h - oh),
            from: "history",
            source: format!(
                "{} harvests in the last {} h of play ({}: {} harvests at {} h; this save: {} at {} h)",
                js_num(n - on), py_fmt_f(h - oh, 1), p, js_num(on), py_fmt_f(oh, 1), js_num(n), py_fmt_f(h, 1)
            ),
        };
    }
    if n >= 3.0 && h > 0.0 {
        return HarvestCadence {
            rate: n / h,
            from: "lifetime",
            source: format!("this save's lifetime average: {} harvests in {} h of play", js_num(n), py_fmt_f(h, 1)),
        };
    }
    let d = DEFAULT_HARVESTS_PER_HOUR;
    HarvestCadence { rate: d, from: "default", source: format!("default {} (the save's history is too short to estimate)", js_num(d)) }
}

/// economy.DEFAULT_OPTS["harvests_per_hour"].
pub const DEFAULT_HARVESTS_PER_HOUR: f64 = 0.5;
