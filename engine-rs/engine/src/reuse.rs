//! layout.StageHarvest (web/engine/src/reuse.ts): the simulated harvest of one stage of a FastScore layout, reused
//! run by run (2 Dec).
//!
//! A run's result depends only on what it reads: the grid cells its raycasts examine, the grid cells its wheat pickup
//! looks up, and the state of the buildings found there (harvest::Seen). A run of an earlier evaluation is reused as it
//! is when the launch, worker order, aim spread, staff and run count are the same; no building whose cells changed (old
//! or new cells; for a wheat field the cells whose pickup lookup lists it) is in the cells the run examined or looked
//! up; every building it read holds the same stock at the start of this run; and, if a scaffold moved, the run bounced
//! on no Iron Fortress. Then every operation of the run is the same, so the means (aggregate_runs, in run order) are
//! bit-identical to a fresh ensemble_stock. The other stage's last evaluation (the same state, the planned buildings'
//! cells counted as changed) is a source of runs too. `subset` evaluates only some of the runs (the search's screen).

use crate::bits::bit;
use crate::economy::{needs_bp, StockParam};
use crate::geometry::{bounces, Bld, Tiles};
use crate::harvest::{
    aggregate_runs_trap, run_full, town_bonuses, Effect, Ensemble, Field, LaunchXY, Pack, PackBuilder, RunCore,
    RunScratch, Seen, StockDraws,
};
use crate::score::ScoreCtx;
use crate::sim::{aim_spec_of, score_launches, score_runs, stage_crew};
use crate::town::Launch;
use rustc_hash::FxHashMap;
use std::rc::Rc;

/// At most this many pack builders (one per staffing and worker order) are kept; past it they are all dropped.
const BUILDERS_MAX: usize = 16;

/// A building's cells (FastScore's cell lists): grid indices in the pack grid frame, footprint order, and the sorted
/// tile keys.
pub struct Cells {
    pub grid: Vec<i32>,
    pub keys: Vec<i64>,
}

pub struct Entry {
    pub r: RunCore,
    pub seen: Seen,
}

pub struct Rec {
    key: Vec<u8>,
    cm: Vec<Rc<Cells>>,
    inst: Rc<Vec<u8>>,
    wpos: FxHashMap<usize, Bld>,
    /// grid cells the Guild Hall's / Ball House's circle reaches outside their footprints (PackBuilder::overlay_of).
    ovc: FxHashMap<usize, Rc<Vec<usize>>>,
    /// grid cells a box's collider covers that its InnerGrid leaves out (PackBuilder::box_cells): the cell's owner or,
    /// over another building's cell, its hit credit (Pack.cred) follow the box, and FastScore's cell lists omit them.
    bxc: FxHashMap<usize, Rc<Vec<usize>>>,
    held: Vec<Option<Rc<Vec<i32>>>>,
    runs: Vec<Option<Rc<Entry>>>,
    complete: bool,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct HarvestStats {
    pub runs: u64,
    pub reused: u64,
    pub evals: u64,
}

fn same_cells(a: &Rc<Cells>, b: &Rc<Cells>) -> bool {
    Rc::ptr_eq(a, b) || a.keys == b.keys
}

fn push_f(k: &mut Vec<u8>, v: f64) {
    k.extend_from_slice(&v.to_bits().to_le_bytes());
}
fn push_s(k: &mut Vec<u8>, s: &str) {
    k.extend_from_slice(&(s.len() as u64).to_le_bytes());
    k.extend_from_slice(s.as_bytes());
}

pub struct StageHarvest {
    pub n: usize,
    pub in_stage: Rc<Vec<u8>>,
    bmask: Vec<u32>,
    pub stats: HarvestStats,
    pub last: Option<Rc<Rec>>,
    pub ref_: Option<Rc<Rec>>,
    pub last_hv: Option<Rc<Ensemble>>,
    ce: f64,
    sm: f64,
    builders: FxHashMap<String, PackBuilder>,
    draws: StockDraws,
    wheat_all: Vec<bool>,
    bp_any: Vec<bool>,
    launch_cache: FxHashMap<Vec<u8>, Rc<Vec<LaunchXY>>>,
    field: Field,
    staff_key: String,
    res: Vec<Option<String>>,
    res_idx: Vec<usize>,
    forts: Vec<usize>,
    has_bp: Vec<bool>,
    pub scratch: RunScratch,
    /// The town ticking in the one exact run (ScoreCtx.tick_timers): the layout indices of the buildings that tick tiles in
    /// flight, idle harvesters and regrowth boosters (their positions are in the run key: one that moves takes from or
    /// speeds up other tiles in flight).
    tick_harv: Option<Vec<usize>>,
}

fn staff_key(ctx: &ScoreCtx, launch: &Launch) -> String {
    let mut k: String = ctx.staff.borrow().iter().map(|(k, v)| format!("{}={};", k, v)).collect();
    k.push_str(&crate::staffing::sig(launch));
    k
}

impl StageHarvest {
    pub fn new(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, bmask: &[u32]) -> StageHarvest {
        let n = l.len();
        let in_stage: Vec<u8> = (0..n).map(|i| bit(bmask, i) as u8).collect();
        let stage: Vec<bool> = in_stage.iter().map(|&v| v != 0).collect();
        let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
        let wheat_all = l.iter().map(|b| !bounces(&ctx.gd, &b.ty)).collect();
        let bp_any = l.iter().map(|b| needs_bp(&b.state)).collect();
        let field = Field::new(&ctx.gd, l, tiles, &ctx.town, Some(stage), &ctx.field_opts());
        let mut h = StageHarvest {
            n,
            in_stage: Rc::new(in_stage),
            bmask: bmask.to_vec(),
            stats: HarvestStats::default(),
            last: None,
            ref_: None,
            last_hv: None,
            ce,
            sm,
            builders: FxHashMap::default(),
            draws: {
                let mut d = StockDraws::new(0);
                d.median = ctx.det();
                d
            },
            wheat_all,
            bp_any,
            launch_cache: FxHashMap::default(),
            field,
            staff_key: staff_key(ctx, &ctx.save_launch),
            res: vec![],
            res_idx: vec![],
            forts: vec![],
            has_bp: vec![],
            scratch: RunScratch::default(),
            tick_harv: None,
        };
        if ctx.tick_timers.is_some() && ctx.det() {
            // every building that can tick a tile in flight, by type (towntick::idle_plan's sources): the idle
            // harvesters (Ws, House) and the regrowth boosters (Regrow). Moving one changes which tiles it takes from or
            // how fast they regrow, wherever the run looked (Codex review of #188)
            use crate::economy::SrcKind;
            h.tick_harv = Some(
                crate::score::sources(&ctx.gd, l).iter().filter(|s| matches!(s.kind, SrcKind::Ws | SrcKind::House | SrcKind::Regrow)).map(|s| s.i).collect(),
            );
        }
        h.derive();
        h
    }

    fn derive(&mut self) {
        let f = &self.field;
        self.res = f.res.clone();
        self.res_idx = (0..self.n).filter(|&i| f.res[i].is_some()).collect();
        let is_fort = |e: &Option<Effect>| matches!(e, Some(Effect::Fort { .. }));
        self.forts = (0..self.n).filter(|&i| is_fort(&f.effect[i]) || is_fort(&f.effect1[i])).collect();
        self.has_bp = f.bp_state.iter().map(|&v| v != 0).collect();
    }

    fn setup(&mut self, ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, key: String, launch: &Launch) {
        let stage: Vec<bool> = self.in_stage.iter().map(|&v| v != 0).collect();
        self.field = Field::new(&ctx.gd, l, tiles, &ctx.town_of(launch), Some(stage), &ctx.field_opts_of(launch));
        self.derive();
        self.staff_key = key;
    }

    fn builder_key(&mut self, ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> String {
        let staff = staff_key(ctx, launch);
        let key = format!("{}|{}", staff, launch.order.as_deref().unwrap_or(&[]).join(","));
        if !self.builders.contains_key(&key) {
            if staff != self.staff_key {
                self.setup(ctx, l, tiles, staff, launch);
            }
            let crew = stage_crew(ctx, l, &self.bmask, launch);
            let b = PackBuilder::new(&ctx.gd, &self.field, l, &crew, self.ce, self.sm);
            // one builder (a pack and its position memos) per staffing and worker order: the search's staffing and
            // order moves make a new key most moves, so these grew a 13-seed search to 10 GB in 346 s (4 Dec, heaptrack);
            // a builder is a pure function of its key, so dropping them costs only a rebuild, never a different score
            if self.builders.len() >= BUILDERS_MAX {
                self.builders.clear();
            }
            self.builders.insert(key.clone(), b);
        }
        key
    }

    #[allow(clippy::too_many_arguments)]
    pub fn evaluate(
        &mut self,
        ctx: &ScoreCtx,
        l: &[Bld],
        tiles: &Tiles,
        cm: &[Rc<Cells>],
        launch: &Launch,
        params0: &[StockParam],
        subset: Option<&[usize]>,
        peers: &[Rc<Rec>],
    ) -> Rc<Ensemble> {
        let params1 = crate::sim::launch_params(ctx, l, params0);
        let params: &[StockParam] = &params1;
        let gd = &*ctx.gd;
        let runs = score_runs(ctx);
        let draw = if ctx.det() { ctx.draw.get() } else { 0 };
        debug_assert_eq!(self.draws.median, ctx.det(), "a StageHarvest is built for one aim mode");
        let sp = aim_spec_of(ctx, None);
        let bkey = self.builder_key(ctx, l, tiles, launch);
        let mut key: Vec<u8> = Vec::with_capacity(256);
        {
            let p0 = &self.builders[&bkey].p0;
            push_f(&mut key, launch.x);
            push_f(&mut key, launch.aim[0]);
            push_f(&mut key, launch.aim[1]);
            push_s(&mut key, &launch.order.as_deref().unwrap_or(&[]).join(","));
            if ctx.aim.get() == crate::harvest::AimMode::Scripted {
                push_s(&mut key, "exact");
            } else {
                push_f(&mut key, sp.deg);
                push_f(&mut key, sp.x);
                push_s(&mut key, sp.dist.as_str());
            }
            push_s(&mut key, &staff_key(ctx, launch));
            key.extend_from_slice(&(runs as u64).to_le_bytes());
            push_s(&mut key, ctx.aim.get().as_str());
            push_s(&mut key, &p0.chars.join(","));
            push_f(&mut key, p0.clock0);
            for &w in &p0.w_speed {
                push_f(&mut key, w);
            }
        }
        let tick = self.tick_harv.is_some() && draw == 0 && ctx.check_runs.get().filter(|c| *c > 0).is_none();
        if tick {
            push_s(&mut key, "tick");
            for &i in self.tick_harv.as_ref().unwrap() {
                for v in [l[i].x, l[i].y, l[i].rot, self.in_stage[i] as i64] {
                    key.extend_from_slice(&v.to_le_bytes());
                }
            }
        }
        let lk = match self.launch_cache.get(&key) {
            Some(v) => v.clone(),
            None => {
                if self.launch_cache.len() > 256 {
                    self.launch_cache.clear();
                }
                let v = Rc::new(score_launches(ctx, launch, Some(runs)));
                self.launch_cache.insert(key.clone(), v.clone());
                v
            }
        };
        let ks: Vec<usize> = match subset {
            None => (0..runs).collect(),
            Some(s) => s.iter().copied().filter(|&k| k < runs).collect(),
        };
        let bld = self.builders.get_mut(&bkey).unwrap();
        let mut wpos: FxHashMap<usize, Bld> = FxHashMap::default();
        for i in 0..self.n {
            if self.in_stage[i] != 0 && self.wheat_all[i] {
                wpos.insert(i, l[i].clone());
            }
        }
        let mut ovc: FxHashMap<usize, Rc<Vec<usize>>> = FxHashMap::default();
        for q in 0..bld.ovb.len() {
            let i = bld.ovb[q];
            if self.in_stage[i] != 0 {
                ovc.insert(i, bld.overlay_of(gd, &l[i]));
            }
        }
        let mut bxc: FxHashMap<usize, Rc<Vec<usize>>> = FxHashMap::default();
        for q in 0..bld.boxb.len() {
            let i = bld.boxb[q];
            if self.in_stage[i] != 0 {
                bxc.insert(i, bld.box_cells(gd, &l[i]));
            }
        }
        let mut nw = Rec {
            key: key.clone(),
            cm: cm.to_vec(),
            inst: self.in_stage.clone(),
            wpos,
            ovc,
            bxc,
            held: vec![None; runs],
            runs: vec![None; runs],
            complete: false,
        };
        struct Cand {
            rec: Rc<Rec>,
            ray: Vec<usize>,
            pick: Vec<usize>,
            fort: bool,
        }
        let mut cands: Vec<Cand> = Vec::new();
        let srcs: Vec<Rc<Rec>> = [self.last.clone(), self.ref_.clone()].into_iter().flatten().chain(peers.iter().cloned()).collect();
        for rec in srcs {
            if rec.key != key || cands.iter().any(|c| Rc::ptr_eq(&c.rec, &rec)) {
                continue;
            }
            let mut ray: Vec<usize> = Vec::new();
            let mut pick: Vec<usize> = Vec::new();
            let mut moved_bp = false;
            for i in 0..self.n {
                let a = self.in_stage[i] != 0;
                let b = rec.inst[i] != 0;
                if !(a || b) || (a && b && same_cells(&cm[i], &rec.cm[i])) {
                    continue;
                }
                if self.wheat_all[i] {
                    if a {
                        pick.extend(bld.wheat_cells_of(gd, &l[i]).iter());
                    }
                    if b {
                        pick.extend(bld.wheat_cells_of(gd, &rec.wpos[&i]).iter());
                    }
                } else {
                    if a {
                        ray.extend(cm[i].grid.iter().map(|&c| c as usize));
                        if let Some(o) = nw.ovc.get(&i) {
                            ray.extend(o.iter());
                        }
                        if let Some(o) = nw.bxc.get(&i) {
                            ray.extend(o.iter());
                        }
                    }
                    if b {
                        ray.extend(rec.cm[i].grid.iter().map(|&c| c as usize));
                        if let Some(o) = rec.ovc.get(&i) {
                            ray.extend(o.iter());
                        }
                        if let Some(o) = rec.bxc.get(&i) {
                            ray.extend(o.iter());
                        }
                    }
                }
                moved_bp = moved_bp || self.has_bp[i] || self.bp_any[i];
            }
            let fort = moved_bp && !self.forts.is_empty();
            cands.push(Cand { rec, ray, pick, fort });
        }
        let mut p: Option<Pack> = None;
        let mut results: Vec<Rc<Entry>> = Vec::with_capacity(ks.len());
        self.stats.evals += 1;
        let p0_held = bld.p0.held.clone();
        for &k in &ks {
            let held = Rc::new(self.draws.held(params, if draw > 0 { crate::harvest::DRAW0 + draw as usize } else { k }, &p0_held));
            let mut got: Option<Rc<Entry>> = None;
            'cand: for c in &cands {
                let e = match &c.rec.runs[k] {
                    Some(e) => e,
                    None => continue,
                };
                if c.ray.iter().any(|&q| e.seen.ray[q] != 0) || c.pick.iter().any(|&q| e.seen.pick[q] != 0) {
                    continue;
                }
                if c.fort && self.forts.iter().any(|&f| e.r.bounces[f] != 0) {
                    continue;
                }
                let hd = c.rec.held[k].as_ref().unwrap();
                for &i in &self.res_idx {
                    if hd[i] != held[i] && e.seen.shape[i] != 0 {
                        continue 'cand;
                    }
                }
                got = Some(e.clone());
                break;
            }
            self.stats.runs += 1;
            let got = match got {
                Some(e) => {
                    self.stats.reused += 1;
                    e
                }
                None => {
                    if p.is_none() {
                        let mut pk = bld.build(gd, l);
                        if tick {
                            let st: Vec<bool> = self.in_stage.iter().map(|&v| v != 0).collect();
                            let plan = crate::towntick::idle_plan(gd, l, &ctx.town, Some(&st), &ctx.staff.borrow());
                            let tt = ctx.tick_timers.as_ref().unwrap();
                            let timer: Vec<i32> = l.iter().map(|b| tt.get(&b.id).copied().unwrap_or(0)).collect();
                            pk.tick = Some(std::sync::Arc::new(crate::harvest::TickPack { plan, timer, phase: None, prev_dt: pk.dt }));
                        }
                        p = Some(pk);
                    }
                    let pk = p.as_ref().unwrap();
                    let (lx, [ax, ay]) = lk[k];
                    let mut seen = Seen::new(pk);
                    let r = run_full(pk, lx, ax, ay, k as u64, false, Some(&held), &mut self.scratch, Some(&mut seen), None);
                    Rc::new(Entry { r: RunCore::of(r), seen })
                }
            };
            nw.runs[k] = Some(got.clone());
            nw.held[k] = Some(held);
            results.push(got);
        }
        nw.complete = nw.runs.iter().all(|e| e.is_some());
        self.last = Some(Rc::new(nw));
        let rule = if ctx.check_runs.get().filter(|c| *c > 0).is_some() { None } else { crate::sim::trap_rule(ctx, &self.res) };
        let refs: Vec<&RunCore> = results.iter().map(|e| &e.r).collect();
        let hv = Rc::new(aggregate_runs_trap(&self.res, self.n, &refs, rule.as_ref()));
        self.last_hv = Some(hv.clone());
        hv
    }

    /// The last evaluation is the search's current state now: keep it as the reference.
    pub fn accept(&mut self) {
        if let Some(l) = &self.last {
            if l.complete {
                self.ref_ = Some(l.clone());
            }
        }
    }
}
