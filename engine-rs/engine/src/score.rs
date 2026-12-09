//! Layout scoring of tools/layout.py (web/engine/src/score.ts): `sources`, `relations`, `total_score`, `values`,
//! `build_start`, over a ScoreCtx (layout.py's SAVE, CONF and caches).

use crate::bits::{bit, bits_of, nwords, set_bit, Mask};
use crate::decode::{default_launch, TILE};
use crate::economy::{
    build_model, derive_values, evaluate, harvests_per_hour_of_cycle, needs_bp, on, opts_with, prepare_values, rates_per_hour, res_name, EconInfo, EconOptsPartial,
    dead_penalty, dead_tiles, site_job_penalty, site_jobless, site_penalty, site_shortfall, Goal, HarvestModel, Model, RuleOpts,
    SrcKind, Values, ValuesWhy, RES,
};
use crate::gamedata::{GameData, HarvKind};
use crate::geometry::{
    bounces, cells_of, exposed, first_hit, occupancy, owned_tiles, place_free, playfield, tkey, town_from_save, tx, Bld, Hit, Tiles,
};
use crate::harvest::{AimMode, Dist, Ensemble, FieldOpts, DEFAULT_FPS, DEFAULT_FRAME_DOUBLE, DEFAULT_FRAME_JITTER, DEFAULT_FRAME_TRIPLE};
use crate::py::{py_round_to, py_sum};
use crate::sim::{harvest_fn, sim_mode, wheat_penalty, wheat_untouched, with_aim, AimSpecOverride};
use crate::town::{truthy, Launch, Plan, Town};
use indexmap::IndexMap;
use rustc_hash::FxHashMap;
use serde_json::{json, Value};
use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;
use std::rc::Rc;
use std::sync::Arc;

pub const W_HAS_ENTRY: f64 = 5.0;
pub const W_LAUNCH_REACH: f64 = 2.0;
pub const W_LAUNCH_FIRST: f64 = 1.5;
pub const W_LAUNCH_ROW0: f64 = 0.5;
pub const W_WALL_EXPOSED: f64 = 0.2;
pub const W_EMPTY_IN_FIELD: f64 = -0.05;
pub const MOVE_COST: f64 = 0.2;
pub const STAGE2_WEIGHT: f64 = 0.5;
/// At most this many staffed towns (ScoreCtx.town_of: one whole town per staffing) are kept per context; past it
/// they are all dropped.
const STAFF_TOWNS_MAX: usize = 16;

pub type Metrics = IndexMap<String, Value>;

/// The save and the scoring configuration (layout.py's SAVE, CONF and caches).
pub struct ScoreCtx {
    pub gd: Arc<GameData>,
    pub town: Arc<Town>,
    pub launch: Launch,
    pub save_launch: Launch,
    pub opts: EconOptsPartial,
    pub values: Values,
    pub aim: Cell<AimMode>,
    /// A TIMED SEARCH'S SETUP LIMIT (search::now_ms; infinity: none): past it the wedge pocket scan (zones::pocket_start)
    /// takes the best it has found and the start's harvester fix (reach::fix_start) moves nothing more. Set by
    /// layout::search with a wall time only, so a search of a fixed number of moves is unchanged.
    pub setup_until_ms: Cell<f64>,
    pub aim_deg: Cell<Option<f64>>,
    pub aim_x: Cell<Option<f64>>,
    pub aim_dist: Cell<Option<Dist>>,
    pub staff: RefCell<BTreeMap<i64, String>>,
    pub wheat_touch: f64,
    /// The player's frame rate and frame time spread: every simulated harvest steps once per frame of 1 / fps
    /// (TimeMgr.MyUpdate; notes/frame-rate.md). DEFAULT_FPS / DEFAULT_FRAME_JITTER only when nothing is known.
    pub fps: f64,
    /// Every frame exactly this long (seconds) in place of 1 / fps: the harvest runs under a fixed frame time
    /// (Unity's Time.captureDeltaTime, helper/fixeddt.py), so the plan is scored at the frame length it is harvested at.
    pub frame_dt: Option<f64>,
    pub frame_jitter: f64,
    /// The share of doubled and tripled frames (missed vsyncs; helper status frame_rate.double / triple).
    pub frame_double: f64,
    pub frame_triple: f64,
    pub model_cache: RefCell<FxHashMap<String, Rc<Model>>>,
    pub values_cache: RefCell<Option<Arc<(Values, ValuesWhy)>>>,
    pub hcache: RefCell<FxHashMap<Vec<u8>, Rc<Ensemble>>>,
    /// Reuse simulated runs run by run in FastScore (default true; layout.py --no-reuse).
    pub reuse: bool,
    /// Screen search trials on a few runs first (default true where the score has >= 6 runs; --no-screen).
    pub screen: bool,
    /// Screen pixels per tile in the harvest view (the aim report's cursor error; layout.PX_PER_TILE).
    pub px_per_tile: Option<f64>,
    /// The search's pocket guard (layout.py CONF opts pocket_guard; opt-in, --pocket-guard): a new best that traps
    /// workers in more than pocket::GUARD_MAX_TRAPPED of the 12 runs is not recorded (pocket::guard_traps). Default false.
    pub pocket_guard: bool,
    /// SHORT CLOCK (optimal, 7 Dec): the search's harvests run on this share of the game's harvest clock (1: all of
    /// it). 6 Dec: "imagine if I had even less time, how would you achieve everything still?" On his 7 Dec
    /// town the full-clock search's pick gathered 99 % of the stone only in the harvest's last seconds and only on its
    /// one path (45 % at 40 s of 83; the same layout with any other path: 53 %). A harvest on the game's clock is the
    /// short-clock harvest and then more of the same flight, so what a layout gathers on the short clock it gathers on
    /// the real one too: the short-clock score is a floor, and the pick is still made on the real clock (layout.py).
    /// A Cell: a search that starts on the short clock goes on on the game's own (search.rs AnnealOpts.clock_until,
    /// Scorer::set_clock).
    pub clock_scale: Cell<f64>,
    /// EARLY BUILD POINTS (fp-a, 7 Dec; layout.py --bp-until): the harvest runs on the whole clock as ever, but the build
    /// points a site is given after this share of that clock are not counted in what the score reads (RunResult.bp), so a
    /// layout that gives its sites their points late scores as not finishing them; resources, gold and the rest still count
    /// the whole clock. Accounting only: the flight is the same. On his 7 Dec town the search's pick gave its last point at
    /// 76 s of 80 and the live harvest on that day's stock finished 5 of 6 sites (notes/wedge-pocket.md). 1 (the default):
    /// every point counts. Set by `bxp anneal` for a seed's search only (opts bp_until); the final pick, `bxp rescore` and
    /// every report score the true run.
    pub bp_until: f64,
    /// --wedge (prototype, wedge.rs): the harvests move the balls in f32 as the game does (exact_f32) and count the hits
    /// inside wedges, which the inert-bounce rule then leaves out; best_launch also tries the slots' entry launches.
    /// Default false.
    pub wedge: bool,
    /// The player walks the launcher to the plan's launch because nothing writes it into the save (the site's "move them
    /// by hand" path, layout.py --walk-to-launch): hand aim keeps the launch x within sim::WALK_X. Default false: the
    /// helper and the site's new save write LastHarvestX, the game puts the launcher there at the harvest's start and
    /// only a walked step clamps it (notes/harvest-aim.md "What a player can reach"), so hand aim uses the whole row.
    pub walk_to_launch: bool,
    /// EDGE RULE (seeds::EDGE_HARD; ScoreOpts edgeHard): every search move that would put one more pierced slab or tree on
    /// a wall-side cell is undone (search.rs AnnealOpts.edge_hard); one-run scoring only.
    pub edge_hard: bool,
    /// EDGE RULE DEPTH (seeds::edge_depth_for; ScoreOpts edgeDepth): how many cells from a wall the rule and the
    /// edge-safe start reach; 1, or seeds::EDGE_DEEP from Fast harvest's frame time.
    pub edge_depth: i64,
    /// NO RESOURCE TILE INSIDE THE BUILDING CLUSTER (enclosed.rs RULE; ScoreOpts enclosedRule): every seed's start is
    /// cleared of them (enclosed::clear_start) and every search move that would close one more in is undone (search.rs
    /// AnnealOpts.enclosed). Every search, whatever the aim.
    pub enclosed: bool,
    /// EVERY HARVESTER NEXT TO ITS RESOURCE (reach.rs RULE; ScoreOpts reachRule): every seed's start puts its stranded
    /// harvesters beside their resource (reach::fix_start) and every search move that would strand one more is undone
    /// (search.rs AnnealOpts.reach). Every search, whatever the aim.
    pub reach: bool,
    /// THE RING RULE (reach.rs RING; ScoreOpts ringRule), with the reach rule: no tile of wheat, wood or stone in the range
    /// of a harvester of another of them; every seed's start trades them out (reach::fix_ring) and every search move that
    /// would add one is undone (search.rs, reach::ring_delta).
    pub ring: bool,
    /// THE RING RULE'S SPACING (reach.rs SPACE; ScoreOpts ringSpace), with the ring rule: two harvesters of the same type
    /// share no ring cell; every seed's start moves them apart (reach::fix_start) and every search move that would share
    /// one more is undone (search.rs, reach::shared_delta).
    pub ring_space: bool,
    /// The town as it stands may be the search's pick (ScoreOpts keepCurrent; default true).
    pub keep_current: bool,
    /// layout.checking(): every score is the independent check's (this many simulated harvests, seed CHECK_SEED,
    /// launches not stratified); None: the score's own runs (score.ts checkRuns).
    pub check_runs: Cell<Option<usize>>,
    /// (harvest_runs, scripted_runs) in place of the options' for a while (buy_next.runs_as; sim::with_runs).
    pub runs_override: Cell<Option<(usize, usize)>>,
    /// Gatherer's Huts (gatherer.rs): each hut's direction in degrees by building id (layout.py CONF opts hut_aim;
    /// else the save's LauncherAimDir, else gatherer::best_aim), and the aim mode its runs are spread by (CONF opts
    /// hut_aim_mode; default human).
    pub hut_aim: BTreeMap<i64, f64>,
    pub hut_mode: AimMode,
    pub hut_aim_cache: RefCell<FxHashMap<Vec<u8>, (f64, f64)>>,
    /// The trap check (EconOpts trap_bounces) applies to the check's harvests too (keep::assess's pick score, as
    /// layout.assess's check_pick: the check without a trapped worker's lift). Default false.
    pub check_trap: Cell<bool>,
    /// Deterministic (one-run) scoring: one harvest per score, at the exact aim, in the game's f32 physics, every frame
    /// 1 / fps long, each tile's stock at its median, gold by its expected value. Only in scripted aim (det()); human aim and
    /// every check (check_runs) are spread over their launches as ever. For a harvest launched with a fixed frame time.
    pub deterministic: bool,
    /// town_of's towns by staffing.
    pub staff_towns: RefCell<FxHashMap<String, Arc<Town>>>,
    /// One-run scoring's draw: each tile's median stock (0), or the stock of draw k (a later harvest's: the tiles hold
    /// something else then, which is another path). The aim is the plan's own in all of them: the helper launches exactly it.
    pub draw: Cell<u32>,
    /// One-run scoring's stock (opts launch_stock {building id: units}): the stock projected for the coming harvest
    /// (layout.py project_stock), in place of the median for the tiles it names. The harvest follows the layout's write
    /// by seconds, so the stock does not depend on the layout searched. Only with det() and draw 0.
    pub launch_stock: Option<std::sync::Arc<FxHashMap<i64, i32>>>,
    /// The town ticking during the one exact run (Director 4 Dec 07:0x: the score is the harvest the game plays): each
    /// tile's and idle harvester's timer at the launch {building id: CurTaskSecs}, projected with the stock. With it,
    /// det() and draw 0, harvest_fn runs the harvest with Pack.tick (regrowth and the idle harvesters on the world
    /// clock during the flight). None: the stock changes only by the workers.
    pub tick_timers: Option<std::sync::Arc<FxHashMap<i64, i32>>>,
}

#[derive(Clone, Debug, Default)]
pub struct CtxOpts {
    pub launch: Option<Launch>,
    pub save_launch: Option<Launch>,
    pub lookahead_levels: Option<f64>,
    pub harvests_per_hour: Option<f64>,
    /// The player's harvest cycle in seconds (the scripted helper loop's measured cycle): when given, harvests per hour
    /// = economy::harvests_per_hour_of_cycle (3600 / max(600, cycle), BuildingMgr.GetHarvestRefreshLen) and
    /// harvests_per_hour is ignored; else harvests_per_hour (measured from the player's saves) as before.
    pub harvest_cycle_s: Option<f64>,
    /// economy.GOALS: what the player is saving for (layout.py --goal) and its value multiplier (--goal-weight).
    pub goal: Option<Goal>,
    pub goal_weight: Option<f64>,
    /// Build first (layout.py --site-min-bp): build points each build site should get per harvest (0: off).
    pub site_min_bp: Option<f64>,
    pub values: Option<Values>,
    pub harvest_model: Option<HarvestModel>,
    pub harvest_runs: Option<usize>,
    pub aim: Option<AimMode>,
    pub aim_deg: Option<f64>,
    pub aim_x_tiles: Option<f64>,
    pub aim_dist: Option<Dist>,
    pub staff: Option<BTreeMap<i64, String>>,
    pub wheat_touch: Option<f64>,
    /// The tile rule's settings, the rules of 3 Dec and the Market (economy.DEFAULT_OPTS keys; layout.py's CONF opts).
    pub rules: RuleOpts,
    /// The player's frame rate (helper status `fps`; default DEFAULT_FPS) and frame time spread (default
    /// DEFAULT_FRAME_JITTER).
    pub fps: Option<f64>,
    /// A fixed frame time (ScoreCtx.frame_dt); with it, set frame_jitter / frame_double / frame_triple to 0.
    pub frame_dt: Option<f64>,
    pub frame_jitter: Option<f64>,
    pub frame_double: Option<f64>,
    pub frame_triple: Option<f64>,
}

/// The shares of frames lasting 2x and 3x the frame time: each in [0, 1) and together below 1, else the measured
/// defaults for both.
fn frame_shares(o: &CtxOpts) -> (f64, f64) {
    let d = o.frame_double.filter(|q| (0.0..1.0).contains(q)).unwrap_or(DEFAULT_FRAME_DOUBLE);
    let t = o.frame_triple.filter(|q| (0.0..1.0).contains(q)).unwrap_or(DEFAULT_FRAME_TRIPLE);
    if d + t < 1.0 { (d, t) } else { (DEFAULT_FRAME_DOUBLE, DEFAULT_FRAME_TRIPLE) }
}

/// The frame time a context scores at: the one asked for, else in helper (scripted) aim the fixed frame time of the
/// player's frame rate (harvest::fixed_frame_dt; the helper fixes Unity's captureDeltaTime for every scripted harvest,
/// on by default in every helper since 4 Dec). Hand aim: None (1 / fps with its jitter).
pub fn frame_dt_of(o: &CtxOpts) -> Option<f64> {
    o.frame_dt.filter(|d| d.is_finite() && *d > 0.0).or_else(|| {
        if o.aim == Some(AimMode::Scripted) {
            crate::harvest::fixed_frame_dt(o.fps.filter(|f| f.is_finite() && *f > 0.0).unwrap_or(DEFAULT_FPS))
        } else {
            None
        }
    })
}

/// One-run scoring by default (ScoreCtx.deterministic; det() needs the scripted aim too): helper aim = ONE exact run at
/// the planned aim, the check included (4 Dec); 8 or 64 runs only for hand aim.
pub fn one_run_default(o: &CtxOpts) -> bool {
    o.aim == Some(AimMode::Scripted) && frame_dt_of(o).is_some()
}

pub fn make_ctx(gd: Arc<GameData>, town: Arc<Town>, o: &CtxOpts) -> ScoreCtx {
    let opts = EconOptsPartial {
        lookahead_levels: o.lookahead_levels,
        harvests_per_hour: o.harvest_cycle_s.and_then(harvests_per_hour_of_cycle).or(o.harvests_per_hour),
        harvest_model: o.harvest_model,
        harvest_runs: o.harvest_runs.filter(|r| *r > 0),
        goal: o.goal,
        goal_weight: o.goal_weight,
        site_min_bp: o.site_min_bp,
        rules: o.rules.clone(),
    };
    let launch = o.launch.clone().or_else(|| o.save_launch.clone()).or_else(|| town.last_harvest.clone()).unwrap_or_else(default_launch);
    let save_launch =
        o.save_launch.clone().or_else(|| town.last_harvest.clone()).or_else(|| o.launch.clone()).unwrap_or_else(default_launch);
    ScoreCtx {
        gd,
        town,
        launch,
        save_launch,
        opts,
        values: o.values.clone().unwrap_or_default(),
        aim: Cell::new(o.aim.unwrap_or(AimMode::Human)),
        setup_until_ms: Cell::new(f64::INFINITY),
        aim_deg: Cell::new(o.aim_deg),
        aim_x: Cell::new(o.aim_x_tiles.map(|t| t * TILE)),
        aim_dist: Cell::new(o.aim_dist),
        staff: RefCell::new(o.staff.clone().unwrap_or_default()),
        wheat_touch: o.wheat_touch.unwrap_or(0.0),
        fps: o.fps.filter(|f| f.is_finite() && *f > 0.0).unwrap_or(DEFAULT_FPS),
        frame_dt: frame_dt_of(o),
        frame_jitter: o.frame_jitter.filter(|j| j.is_finite() && *j >= 0.0).unwrap_or(DEFAULT_FRAME_JITTER),
        frame_double: frame_shares(o).0,
        frame_triple: frame_shares(o).1,
        model_cache: RefCell::new(FxHashMap::default()),
        values_cache: RefCell::new(None),
        hcache: RefCell::new(FxHashMap::default()),
        reuse: true,
        screen: true,
        px_per_tile: None,
        pocket_guard: false,
        clock_scale: Cell::new(1.0),
        bp_until: 1.0,
        wedge: false,
        walk_to_launch: false,
        edge_hard: crate::seeds::EDGE_HARD,
        edge_depth: crate::seeds::edge_depth_for(frame_dt_of(o)),
        enclosed: crate::enclosed::RULE,
        reach: crate::reach::RULE,
        ring: crate::reach::RING,
        ring_space: crate::reach::SPACE,
        keep_current: true,
        check_runs: Cell::new(None),
        runs_override: Cell::new(None),
        hut_aim: BTreeMap::new(),
        hut_mode: AimMode::Human,
        hut_aim_cache: RefCell::new(FxHashMap::default()),
        check_trap: Cell::new(false),
        // helper aim (4 Dec: "anything that's asking for 64 or 8 when you're using the auto is wrong"): a scripted
        // harvest at a fixed frame time is one exact run, so every context built for one scores on it (Buy next, re-roll,
        // staffing, the CLI's scores); a caller that must spread its runs (layout.py --one-run off) clears it
        deterministic: one_run_default(o),
        staff_towns: Default::default(),
        draw: Cell::new(0),
        launch_stock: None,
        tick_timers: None,
    }
}

impl ScoreCtx {
    /// Past the setup limit of a timed search (setup_until_ms).
    pub fn setup_late(&self) -> bool {
        let d = self.setup_until_ms.get();
        d.is_finite() && crate::search::now_ms() >= d
    }

    /// Deterministic scoring is on, the aim is scripted and this is not the independent check (check_runs: the check
    /// always has its several runs, whatever the search scores on).
    pub fn det(&self) -> bool {
        // helper aim (4 Dec): nothing uses several runs, the check included: every score, check and staffing
        // choice is the one exact run at the planned aim. Hand aim keeps its runs and its 64-run check.
        self.deterministic && self.aim.get() == AimMode::Scripted
    }

    /// The town as `launch`'s staffing has it (Launch.staff; the save's own without one).
    pub fn town_of(&self, launch: &Launch) -> Arc<Town> {
        let Some(st) = launch.staff.as_ref().filter(|s| !s.is_empty()) else { return self.town.clone() };
        let key = crate::staffing::sig(launch);
        if let Some(t) = self.staff_towns.borrow().get(&key) {
            return t.clone();
        }
        let t = Arc::new(self.town.with_staff(st));
        let mut c = self.staff_towns.borrow_mut();
        // a whole town per staffing: the search's staffing moves try a new one most moves, so 513 of them per seed
        // grew a 13-seed search past 6 GB in 19 min (4 Dec); a town is a pure function of its key, so a small cache only
        // costs a rebuild, never a different score
        if c.len() >= STAFF_TOWNS_MAX {
            c.clear();
        }
        c.insert(key, t.clone());
        t
    }

    /// The context's own staff (planned and unstaffed mines), less the buildings `launch`'s staffing names.
    pub fn staff_of(&self, launch: &Launch) -> BTreeMap<i64, String> {
        let mut s = self.staff.borrow().clone();
        if let Some(st) = &launch.staff {
            s.retain(|id, _| !st.contains_key(id));
        }
        s
    }

    pub fn field_opts_of(&self, launch: &Launch) -> FieldOpts {
        FieldOpts { staff: Some(self.staff_of(launch)), ..self.field_opts() }
    }

    /// The harvest field options every score and search harvest uses: the staff, the frame rate and its spread.
    pub fn field_opts(&self) -> FieldOpts {
        FieldOpts {
            staff: Some(self.staff.borrow().clone()),
            fps: Some(self.fps),
            frame_dt: self.frame_dt,
            frame_jitter: Some(if self.det() { 0.0 } else { self.frame_jitter }),
            frame_double: Some(if self.det() { 0.0 } else { self.frame_double }),
            frame_triple: Some(if self.det() { 0.0 } else { self.frame_triple }),
            expected: self.det(),
            draw: if self.det() { self.draw.get() } else { 0 },
            exact_f32: self.wedge || self.det(), // one run is the game's own run: its f32 physics
            wedge: self.wedge,
            clock_scale: Some(self.clock_scale.get()),
            bp_until: Some(self.bp_until),
            ..Default::default()
        }
    }

    pub fn clear_caches(&self) {
        self.model_cache.borrow_mut().clear();
        *self.values_cache.borrow_mut() = None;
        self.hcache.borrow_mut().clear();
    }
}

#[derive(Clone, Debug)]
pub struct Src {
    pub i: usize,
    pub kind: SrcKind,
    pub cand: Mask,
    pub filt: bool,
}

/// layout.sources: every source of an in-range relation, in index order.
pub fn sources(gd: &GameData, l: &[Bld]) -> Vec<Src> {
    let ro: Vec<&crate::gamedata::Roles> = l.iter().map(|b| gd.roles(&b.ty)).collect();
    let n = l.len();
    let nw = nwords(n);
    let mk = |pred: &dyn Fn(usize) -> bool| -> Mask {
        let mut m = vec![0u32; nw];
        for j in 0..n {
            if pred(j) {
                set_bit(&mut m, j);
            }
        }
        m
    };
    let res_of = |j: usize| ro[j].resource.clone();
    let mut out = Vec::new();
    for (i, r) in ro.iter().enumerate() {
        if let Some((res, kind)) = &r.harvest {
            let res = Some(res.clone());
            out.push(Src {
                i,
                kind: if *kind == HarvKind::Workstation { SrcKind::Ws } else { SrcKind::House },
                cand: mk(&|j| res_of(j) == res),
                filt: true,
            });
        }
        if r.has_regrow {
            let rg = r.regrow.clone();
            out.push(Src { i, kind: SrcKind::Regrow, cand: mk(&|j| res_of(j) == rg), filt: true });
        }
        if let Some(a) = r.aura {
            let (cand, filt) = match a {
                crate::gamedata::Aura::House => (mk(&|j| ro[j].cat.as_deref() == Some("kHousing") && j != i), false),
                crate::gamedata::Aura::Stat => (mk(&|j| ro[j].stat), false),
                crate::gamedata::Aura::Any => (mk(&|j| j != i && !ro[j].has_resource), true),
                crate::gamedata::Aura::Scaffold => (mk(&|j| needs_bp(&l[j].state)), true),
            };
            out.push(Src { i, kind: SrcKind::aura(a), cand, filt });
        }
    }
    out
}

/// economy.build_model for layout L, cached on the buildings' identity, type, level, state and planned flag.
pub fn model(ctx: &ScoreCtx, l: &[Bld], src: Option<&[Src]>) -> Rc<Model> {
    model_of(ctx, l, src, &ctx.save_launch)
}

/// `model` with the town as `launch`'s staffing has it: a mine nobody works is a wall. The model only asks whether a
/// building has a worker, so the key holds the buildings the staffing leaves empty or newly staffs.
pub fn model_of(ctx: &ScoreCtx, l: &[Bld], src: Option<&[Src]>, launch: &Launch) -> Rc<Model> {
    let mut key = format!("m{}:", crate::staffing::presence(ctx, launch));
    for (q, b) in l.iter().enumerate() {
        if q > 0 {
            key.push(';');
        }
        key.push_str(&format!("{},{},{},{},{}", b.id, b.ty, b.lvl, b.state, b.planned as u8));
    }
    if let Some(m) = ctx.model_cache.borrow().get(&key) {
        return m.clone();
    }
    let owned;
    let s = match src {
        Some(s) => s,
        None => {
            owned = sources(&ctx.gd, l);
            &owned
        }
    };
    let m = Rc::new(build_model(&ctx.gd, l, &ctx.town_of(launch), &ctx.opts, &ctx.staff_of(launch), s.iter().map(|x| (x.i, x.kind)).collect()));
    let mut c = ctx.model_cache.borrow_mut();
    if c.len() > 64 {
        c.clear();
    }
    c.insert(key, m.clone());
    m
}

/// Weight of the launch-lane ability: the best launch-lane house built in this stage.
pub fn lane_weight(ctx: &ScoreCtx, l: &[Bld], built: &[u32]) -> f64 {
    let mut w = 0.0f64;
    let m = model(ctx, l, None);
    for (i, b) in l.iter().enumerate() {
        if bit(built, i) && ctx.gd.roles(&b.ty).launch {
            w = w.max(m.b[i].launch_w.unwrap_or(0.0));
        }
    }
    w
}

/// Structural terms of the reach proxy; 0 with the simulated harvest.
#[allow(clippy::too_many_arguments)]
pub fn structure_value(entry: f64, reach: f64, first: f64, row0: f64, walls: f64, empty: f64, lane_w: f64, sim: bool) -> f64 {
    if sim {
        return 0.0;
    }
    W_HAS_ENTRY * entry + lane_w * (W_LAUNCH_REACH * reach + W_LAUNCH_FIRST * first + W_LAUNCH_ROW0 * row0)
        + W_WALL_EXPOSED * walls
        + W_EMPTY_IN_FIELD * empty
}

/// layout.values(): values derived from the save's own town, with overrides; cached.
pub fn values(ctx: &ScoreCtx) -> Arc<(Values, ValuesWhy)> {
    if let Some(v) = ctx.values_cache.borrow().as_ref() {
        return v.clone();
    }
    let base = town_from_save(&ctx.town, &[]);
    let tiles = owned_tiles(&ctx.town, &[]);
    let sl = ctx.save_launch.clone();
    // The table is cached for the context's life, so it must not depend on who asks first: asked first from inside the
    // independent check (sim::with_runs, CHECK_RUNS harvests) it was derived from 64 hand-aim harvests of the save's
    // town, asked first by the search from 12, and a scarce resource's price differed by half between the two (stone
    // 160 or 297 on an 8 Dec town with 0.5 or 1.0 stone an hour by hand): the same layout then scored 3,150 or 5,400
    // by the order of two calls. Always the search's own runs.
    //
    // Helper aim (ctx.deterministic: the context was made for the scripted aim; 9 Dec, the maintainer: "we have exact for the
    // helper"): the income is the ONE EXACT RUN of the save's town at its own launch, the run every score of the search
    // is (det(), draw 0), not 12 hand-aim harvests spread over a player's aim. Hand aim keeps its 12 runs. Whatever
    // aim, draw, check or clock share the caller is in, the table is the same.
    let check = ctx.check_runs.replace(None);
    let clock = ctx.clock_scale.replace(1.0); // on the game's clock, whatever share a round's context harvests on
    let r = if ctx.deterministic {
        let draw = ctx.draw.replace(0);
        let r = with_aim(ctx, AimMode::Scripted, None, || relations(ctx, &base, &tiles, false, VArg::None, &sl, false));
        ctx.draw.set(draw);
        r
    } else {
        with_aim(ctx, AimMode::Human, Some(AimSpecOverride { deg: Some(None), x: Some(None), dist: Some(None) }), || {
            relations(ctx, &base, &tiles, false, VArg::None, &sl, false)
        })
    };
    ctx.check_runs.set(check);
    ctx.clock_scale.set(clock);
    let rates = rates_per_hour(&r.economy, r.model.opts.harvests_per_hour);
    let v = Arc::new(derive_values(&ctx.gd, &ctx.town, &rates, &r.model.opts, &ctx.values));
    *ctx.values_cache.borrow_mut() = Some(v.clone());
    v
}

pub enum VArg<'a> {
    Derived,
    None,
    Given(&'a Values),
}

pub struct Rel {
    pub reach: IndexMap<i64, Vec<i64>>,
    pub metrics: Metrics,
    pub value: f64,
    pub economy: EconInfo,
    pub model: Rc<Model>,
    pub active: Vec<(usize, Mask)>,
    pub harvest: Option<Rc<Ensemble>>,
    /// Stage tiles breaking the resource-tile rule (economy::dead_tiles), counted even when its penalty is off
    /// (layout.dead_rows; keep::assess); None without a harvest.
    pub dead_n: Option<usize>,
    /// The buildings some harvester or wall bounce reaches (economy's `reached` mask: site_future, dead_tiles).
    pub reached: Vec<u32>,
}

fn n(v: i64) -> Value {
    Value::from(v)
}

/// layout.relations: everything the score and the overlays need about one stage of a layout.
pub fn relations(ctx: &ScoreCtx, layout: &[Bld], tiles: &Tiles, build_all: bool, v: VArg, launch: &Launch, no_harvest: bool) -> Rel {
    let gd = &*ctx.gd;
    let nb = layout.len();
    let nw = nwords(nb);
    let is_built = |b: &Bld| build_all || !b.planned;
    let mut bmask = vec![0u32; nw];
    for (i, b) in layout.iter().enumerate() {
        if is_built(b) {
            set_bit(&mut bmask, i);
        }
    }
    let occ = occupancy(gd, layout, build_all);
    let res_tiles: Vec<usize> = (0..nb).filter(|&i| is_built(&layout[i]) && gd.roles(&layout[i].ty).has_resource).collect();
    let houses: Vec<usize> = (0..nb).filter(|&i| gd.roles(&layout[i].ty).cat.as_deref() == Some("kHousing")).collect();
    let mut reach: IndexMap<i64, Vec<i64>> = IndexMap::new();
    let mut ws_cov: crate::geometry::FxIndexSet<i64> = Default::default();
    let mut house_cov: crate::geometry::FxIndexSet<i64> = Default::default();
    let mut regrow_cov: crate::geometry::FxIndexSet<i64> = Default::default();
    let mut m: Metrics = IndexMap::new();
    let mut aura: [i64; 4] = [0; 4];
    let src = sources(gd, layout);
    let mm = model_of(ctx, layout, Some(&src), launch);
    let mut active: Vec<(usize, Mask)> = Vec::new();
    for (k, s) in src.iter().enumerate() {
        if !bit(&bmask, s.i) {
            continue;
        }
        let sb = &layout[s.i];
        let mut h = vec![0u32; nw];
        let rr = crate::geometry::range_world(gd, sb);
        for j in 0..nb {
            if bit(&s.cand, j) && crate::geometry::in_range_r(gd, sb, &layout[j], rr) {
                set_bit(&mut h, j);
            }
        }
        if s.filt {
            for w in 0..nw {
                h[w] &= bmask[w];
            }
        }
        let hit: Vec<i64> = bits_of(&h).iter().map(|&j| layout[j].id).collect();
        active.push((k, h));
        let seen = reach.entry(sb.id).or_default();
        for &x in &hit {
            if !seen.contains(&x) {
                seen.push(x);
            }
        }
        match s.kind {
            SrcKind::Ws => hit.iter().for_each(|x| {
                ws_cov.insert(*x);
            }),
            SrcKind::House => hit.iter().for_each(|x| {
                house_cov.insert(*x);
            }),
            SrcKind::Regrow => hit.iter().for_each(|x| {
                regrow_cov.insert(*x);
            }),
            SrcKind::AuraHouse => aura[0] = aura[0].max(hit.len() as i64),
            SrcKind::AuraStat => aura[1] = aura[1].max(hit.len() as i64),
            SrcKind::AuraAny => aura[2] = aura[2].max(hit.len() as i64),
            SrcKind::AuraScaffold => aura[3] = aura[3].max(hit.len() as i64),
        }
    }
    m.insert("aura_house".into(), n(aura[0]));
    m.insert("aura_stat".into(), n(aura[1]));
    m.insert("aura_any".into(), n(aura[2]));
    m.insert("aura_scaffold".into(), n(aura[3]));
    m.insert("ws_cover".into(), n(ws_cov.len() as i64));
    m.insert("house_cover".into(), n(house_cov.len() as i64));
    m.insert("house_extra".into(), n(house_cov.iter().filter(|x| !ws_cov.contains(*x)).count() as i64));
    m.insert(
        "regrow_cover".into(),
        n(regrow_cov.iter().filter(|x| ws_cov.contains(*x) || house_cov.contains(*x)).count() as i64),
    );
    let (field, entry) = playfield(gd, layout, &occ, tiles);
    let has_entry = if entry.is_empty() { 0 } else { 1 };
    m.insert("has_entry".into(), n(has_entry));
    let mut entry_cols: Vec<i64> = entry.iter().map(|&k| tx(k)).collect();
    entry_cols.sort();
    m.insert("entry_cols".into(), json!(entry_cols));
    let lane: Vec<usize> = (0..nb).filter(|&i| gd.roles(&layout[i].ty).launch && is_built(&layout[i])).collect();
    let lx = launch.x;
    let aim = launch.aim;
    let fh = first_hit(gd, layout, &occ, tiles, lx, aim).hit;
    m.insert(
        "first_hit".into(),
        match fh {
            Hit::None => Value::Null,
            Hit::Edge => Value::from("edge"),
            Hit::B(i) => Value::from(format!("{}#{}", gd.def(&layout[i].ty).name.clone().unwrap_or_default(), layout[i].id)),
        },
    );
    let launch_first = matches!(fh, Hit::B(i) if lane.contains(&i)) as i64;
    m.insert("launch_first".into(), n(launch_first));
    let mut launch_x: Option<f64> = None;
    if !lane.is_empty() {
        let mut xs: Vec<f64> = Vec::new();
        for &c in &entry_cols {
            for f in [-0.3, 0.0, 0.3] {
                let x = py_round_to((c as f64 + f) * TILE, 3);
                if !xs.contains(&x) {
                    xs.push(x);
                }
            }
        }
        xs.sort_by(|a, b| (a - lx).abs().partial_cmp(&(b - lx).abs()).unwrap_or(std::cmp::Ordering::Equal));
        for x in xs {
            if let Hit::B(i) = first_hit(gd, layout, &occ, tiles, x, aim).hit {
                if lane.contains(&i) {
                    launch_x = Some(x);
                    break;
                }
            }
        }
    }
    m.insert("launch_x".into(), launch_x.map(Value::from).unwrap_or(Value::Null));
    let launch_reach = launch_x.is_some() as i64;
    m.insert("launch_reach".into(), n(launch_reach));
    let launch_row0 = lane.iter().any(|&i| cells_of(gd, &layout[i]).iter().any(|c| c.1 == 0)) as i64;
    m.insert("launch_row0".into(), n(launch_row0));
    let walls: Vec<usize> = res_tiles.iter().copied().filter(|&i| bounces(gd, &layout[i].ty)).collect();
    let scaff: Vec<usize> = (0..nb).filter(|&i| is_built(&layout[i]) && needs_bp(&layout[i].state)).collect();
    let wall_exposed = walls.iter().filter(|&&i| exposed(gd, &layout[i], &field) != 0).count() as i64;
    m.insert("wall_exposed".into(), n(wall_exposed));
    m.insert("n_walls".into(), n(walls.len() as i64));
    m.insert("scaffold_exposed".into(), n(scaff.iter().filter(|&&i| exposed(gd, &layout[i], &field) != 0).count() as i64));
    m.insert("n_scaffolds".into(), n(scaff.len() as i64));
    let empty_in = field.iter().filter(|c| !occ.contains_key(*c)).count() as i64;
    m.insert("empty_in_field".into(), n(empty_in));
    m.insert("field_cells".into(), n(field.len() as i64));
    m.insert("empty_total".into(), n(tiles.len() as i64 - occ.len() as i64));
    let res_of = |i: usize| gd.roles(&layout[i].ty).resource.clone().unwrap_or_default();
    let mut rs: Vec<String> = res_tiles.iter().map(|&i| res_of(i)).collect();
    rs.sort();
    rs.dedup();
    let mut n_res = serde_json::Map::new();
    let mut ws_by = serde_json::Map::new();
    for r in &rs {
        n_res.insert(r.clone(), n(res_tiles.iter().filter(|&&t| res_of(t) == *r).count() as i64));
        ws_by.insert(
            r.clone(),
            n(res_tiles.iter().filter(|&&t| ws_cov.contains(&layout[t].id) && res_of(t) == *r).count() as i64),
        );
    }
    m.insert("n_res".into(), Value::Object(n_res));
    m.insert("ws_cover_by_res".into(), Value::Object(ws_by));
    let has_aura_house = houses.iter().any(|&h| gd.roles(&layout[h].ty).aura == Some(crate::gamedata::Aura::House));
    m.insert("n_houses".into(), n(if has_aura_house { houses.len() as i64 - 1 } else { 0 }));
    let mut reached = vec![0u32; nw];
    for (i, b) in layout.iter().enumerate() {
        if !bit(&bmask, i) {
            continue;
        }
        for (cx, cy) in cells_of(gd, b) {
            if field.contains(&tkey(cx, cy))
                || field.contains(&tkey(cx + 1, cy))
                || field.contains(&tkey(cx - 1, cy))
                || field.contains(&tkey(cx, cy + 1))
                || field.contains(&tkey(cx, cy - 1))
            {
                set_bit(&mut reached, i);
                break;
            }
        }
    }
    let lane_w = lane_weight(ctx, layout, &bmask);
    let vrc;
    let vv: Option<&Values> = match v {
        VArg::Derived => {
            vrc = values(ctx);
            Some(&vrc.0)
        }
        VArg::None => None,
        VArg::Given(x) => Some(x),
    };
    let ks: Vec<usize> = active.iter().map(|(k, _)| *k).collect();
    let mut hk: Vec<Mask> = vec![Vec::new(); src.len()];
    for (k, h) in &active {
        hk[*k] = h.clone();
    }
    let pv = vv.map(prepare_values);
    let (val, info) = if no_harvest {
        evaluate(&mm, &ks, &hk, &reached, &bmask, pv.as_ref(), true, true, None)
    } else {
        match harvest_fn(ctx, layout, tiles, &bmask, launch) {
            Some(mut hf) => evaluate(&mm, &ks, &hk, &reached, &bmask, pv.as_ref(), true, true, Some(&mut *hf)),
            None => evaluate(&mm, &ks, &hk, &reached, &bmask, pv.as_ref(), true, true, None),
        }
    };
    let hv = info.harvest.clone();
    if let Some(h) = &hv {
        m.insert("wheat_untouched".into(), n(wheat_untouched(layout, &bmask, Some(&h.bounces)) as i64));
        let mut keys: Vec<&String> = h.collected.keys().collect();
        keys.sort();
        let mut hm = serde_json::Map::new();
        for r in keys {
            let nm = match r.as_str() {
                "kGold" | "kWheat" | "kWood" | "kStone" | "kGem" => res_name(r).to_string(),
                _ => r.clone(),
            };
            hm.insert(nm, Value::from(py_round_to(h.collected[r], 2)));
        }
        hm.insert("gold".into(), Value::from(py_round_to(h.gold, 2)));
        hm.insert("build_pts".into(), Value::from(py_round_to(h.bp, 2)));
        m.insert("harvest".into(), Value::Object(hm));
        m.insert(
            "launch_used".into(),
            json!([py_round_to(launch.x, 3), [py_round_to(launch.aim[0], 4), py_round_to(launch.aim[1], 4)]]),
        );
    }
    let hph = mm.opts.harvests_per_hour;
    let rates = rates_per_hour(&info, hph);
    for (r, key) in [("kWheat", "wheat_h"), ("kWood", "wood_h"), ("kStone", "stone_h"), ("kGold", "gold_h")] {
        m.insert(key.into(), Value::from(py_round_to(rates[r], 2)));
    }
    m.insert("xp_h".into(), Value::from(py_round_to(info.xp_h, 2)));
    m.insert("bp_h".into(), Value::from(py_round_to(info.bp_h, 2)));
    let mut sf = serde_json::Map::new();
    for (r, &u) in RES.iter().zip(info.site_h.iter()) {
        if u != 0.0 {
            sf.insert(res_name(r).to_string(), Value::from(py_round_to(u, 2)));
        }
    }
    m.insert("site_future_h".into(), Value::Object(sf));
    m.insert("lane_weight".into(), Value::from(lane_w));
    let mut value = f64::NAN;
    let mut dead_n: Option<usize> = None;
    if let (Some(val), Some(vv)) = (val, vv) {
        let sv = structure_value(
            has_entry as f64,
            launch_reach as f64,
            launch_first as f64,
            launch_row0 as f64,
            wall_exposed as f64,
            empty_in as f64,
            lane_w,
            sim_mode(ctx),
        );
        let prod = py_sum(&RES.iter().map(|r| vv.get(*r).copied().unwrap_or(0.0) * rates[*r]).collect::<Vec<_>>());
        let g = |k: &str| vv.get(k).copied().unwrap_or(f64::NAN);
        m.insert("v_production".into(), Value::from(py_round_to(prod, 3)));
        m.insert("v_xp".into(), Value::from(py_round_to(g("xp") * info.xp_h, 3)));
        m.insert("v_bp".into(), Value::from(py_round_to(g("bp") * info.bp_h + g("stat") * info.stat, 3)));
        let sfv = py_sum(&RES.iter().zip(info.site_h.iter()).map(|(r, u)| vv.get(*r).copied().unwrap_or(0.0) * u).collect::<Vec<_>>());
        m.insert("v_site_future".into(), Value::from(py_round_to(sfv, 3)));
        m.insert("v_structure".into(), Value::from(py_round_to(sv, 3)));
        let mut pen = wheat_penalty(ctx, layout, &bmask, hv.as_ref().map(|h| &h.bounces[..]));
        m.insert("v_wheat_penalty".into(), Value::from(py_round_to(-pen, 3)));
        if mm.opts.site_min_bp != 0.0 && !mm.opts.site_min_bp.is_nan() {
            let bpb = hv.as_ref().map(|h| &h.bp_by[..]);
            let own = hv.as_ref().map(|h| h.bp_own());
            let sp = site_penalty(&mm, &bmask, bpb, own);
            m.insert("sites_short".into(), Value::from(site_shortfall(&mm, &bmask, bpb).1));
            m.insert("bp_short".into(), Value::from(py_round_to(crate::economy::bp_short(&mm, &bmask, own), 1)));
            m.insert("v_site_penalty".into(), Value::from(py_round_to(-sp, 3)));
            pen += sp;
        }
        if mm.opts.dead_penalty != 0.0 && !mm.opts.dead_penalty.is_nan() {
            let dead = dead_tiles(&mm, &ks, &hk, &bmask, hv.as_deref(), &reached);
            let dp = dead_penalty(&mm, &ks, &hk, &bmask, hv.as_deref(), &reached);
            m.insert("dead_tiles".into(), Value::from(dead.len()));
            dead_n = Some(dead.len());
            m.insert("dead".into(), Value::from(dead.iter().map(|(t, _)| layout[*t].id).collect::<Vec<_>>()));
            m.insert("v_dead_penalty".into(), Value::from(py_round_to(-dp, 3)));
            pen += dp;
        }
        if on(mm.opts.site_job_penalty) {
            let jp = site_job_penalty(&mm, &ks, &hk, &bmask, &info, &reached);
            let jl = site_jobless(&mm, &ks, &hk, &bmask, &info, &reached);
            m.insert("sites_jobless".into(), Value::from(jl.iter().map(|&i| layout[i].id).collect::<Vec<_>>()));
            m.insert("v_site_job_penalty".into(), Value::from(py_round_to(-jp, 3)));
            pen += jp;
        }
        let (cp, nslots) = crate::rules::cover_slot_penalty(&ctx.gd, &mm.opts, layout, &bmask, tiles, hv.as_deref(), &crate::economy::prepare_values(vv));
        if mm.opts.cover_slot_share > 0.0 {
            m.insert("cover_slots".into(), Value::from(nslots));
            m.insert("v_cover_slots".into(), Value::from(py_round_to(-cp, 3)));
            pen += cp;
        }
        if let Some(h) = hv.as_ref().filter(|h| h.trapped > 0) {
            m.insert("trapped_runs".into(), Value::from(h.trapped));
        }
        if let Some((rp, parts)) =
            crate::rules::rule_terms(&mm, &ks, &hk, &bmask, hv.as_deref(), &mut || crate::rules::frag_cells(&occ, tiles), g("bp"))
        {
            m.insert("fort_potential".into(), Value::from(py_round_to(parts.fort_potential, 2)));
            m.insert("fort_sites_out".into(), Value::from(parts.fort_sites_out.iter().map(|&i| layout[i].id).collect::<Vec<_>>()));
            m.insert("inert_bounces".into(), Value::from(py_round_to(parts.inert_bounces, 2)));
            m.insert("frag_cells".into(), Value::from(parts.frag_cells));
            m.insert(
                "v_rules".into(),
                json!({"fort_out": py_round_to(parts.fort_out, 3), "fort_hub": py_round_to(parts.fort_hub, 3),
                       "inert": py_round_to(parts.inert, 3), "frag": py_round_to(parts.frag, 3)}),
            );
            pen += rp;
        }
        if dead_n.is_none() && hv.is_some() {
            dead_n = Some(dead_tiles(&mm, &ks, &hk, &bmask, hv.as_deref(), &reached).len());
        }
        value = val + sv - pen;
        m.insert("value".into(), Value::from(value));
    }
    Rel { reach, metrics: m, value, economy: info, model: mm, active, harvest: hv, dead_n, reached }
}

/// Buildings (not planned) whose cells differ from the base's.
pub fn moved(gd: &GameData, layout: &[Bld], base: &[Bld]) -> Vec<usize> {
    let bp: FxHashMap<i64, Vec<i64>> = base.iter().map(|b| (b.id, cell_key(gd, b))).collect();
    (0..layout.len())
        .filter(|&i| {
            let b = &layout[i];
            !b.planned && bp.get(&b.id).map(|k| *k != cell_key(gd, b)).unwrap_or(false)
        })
        .collect()
}

pub fn cell_key(gd: &GameData, b: &Bld) -> Vec<i64> {
    let mut v: Vec<i64> = cells_of(gd, b).iter().map(|&(x, y)| tkey(x, y)).collect();
    v.sort();
    v
}

/// layout.total_score: (score, stage-1 relations, stage-2 relations or None).
pub fn total_score(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch) -> (f64, Rel, Option<Rel>) {
    let r1 = relations(ctx, l, tiles, false, VArg::Derived, launch, false);
    let mut s = r1.value - MOVE_COST * moved(&ctx.gd, l, base).len() as f64;
    let mut r2 = None;
    if l.iter().any(|b| b.planned) {
        let r = relations(ctx, l, tiles, true, VArg::Derived, launch, false);
        s += STAGE2_WEIGHT * r.value;
        r2 = Some(r);
    }
    (s, r1, r2)
}

#[derive(Clone, Debug, Default)]
pub struct StartOpts {
    pub scaffold: Vec<i64>,
    pub start_from: Option<Plan>,
    pub extra_chunks: Vec<(i64, i64)>,
    pub no_reserve: bool,
    pub planned: Vec<String>,
}

pub struct Start {
    pub base: Vec<Bld>,
    pub start: Vec<Bld>,
    pub tiles: Tiles,
    pub late: Vec<String>,
    pub notes: Vec<String>,
}

/// layout.build_start: base town, start layout (planned first at 2000 + k, reserved house blueprints from 1000).
pub fn build_start(ctx: &ScoreCtx, o: &StartOpts) -> Result<Start, String> {
    let gd = &*ctx.gd;
    let mut base = town_from_save(&ctx.town, &o.scaffold);
    if let Some(sf) = &o.start_from {
        let fin: FxHashMap<i64, [i64; 3]> = sf.final_.iter().filter(|f| !f.planned).map(|f| (f.id, f.pos)).collect();
        for b in base.iter_mut() {
            if let Some(p) = fin.get(&b.id) {
                b.x = p[0];
                b.y = p[1];
                b.rot = p[2];
            }
        }
    }
    let tiles = owned_tiles(&ctx.town, &o.extra_chunks);
    let mut l = base.clone();
    let mut notes = Vec::new();
    let plan: Vec<&String> = o.planned.iter().filter(|t| !t.is_empty()).collect();
    for t in &plan {
        if !gd.buildings.contains_key(*t) {
            return Err(format!("unknown building type {}", t));
        }
    }
    let mut late = Vec::new();
    for (k, t) in plan.iter().enumerate() {
        match place_free(gd, &l, &tiles, t, 2000 + k as i64) {
            None => late.push(t.to_string()),
            Some(b) => l.push(b),
        }
    }
    let mut nid = 1000;
    if !o.no_reserve {
        let built: std::collections::HashSet<&str> = base.iter().map(|b| b.ty.as_str()).collect();
        for bp in &ctx.town.blueprints {
            let t = bp.ty.as_str();
            if truthy(&bp.has)
                && gd.buildings.contains_key(t)
                && !built.contains(t)
                && gd.def(t).cat.as_deref() == Some("kHousing")
                && !gd.footprint(t, 0).cells.is_empty()
            {
                let b = place_free(gd, &l, &tiles, t, nid);
                nid += 1;
                match b {
                    None => notes.push(format!("note: no free room to reserve {}", gd.def(t).name.clone().unwrap_or_default())),
                    Some(b) => l.push(b),
                }
            }
        }
    }
    Ok(Start { base, start: l, tiles, late, notes })
}

/// summary_md's labels for the metric table (layout.py LABELS).
pub const LABELS: [(&str, &str); 24] = [
    ("wheat_h", "Wheat per hour (idle harvesters + harvests, tools/economy.py)"),
    ("wood_h", "Wood per hour"),
    ("stone_h", "Stone per hour"),
    ("gold_h", "Gold per hour from the town"),
    ("xp_h", "Bonus XP per hour from active XP auras"),
    ("bp_h", "Build points per hour on scaffolds the workers reach"),
    ("harvest", "Per simulated harvest (tools/harvest_sim.py): units collected, gold, build points"),
    ("launch_used", "Launch used: x (world), aim"),
    ("ws_cover", "Resource tiles reached by a workstation (Farm, Lumberyard, ...)"),
    ("ws_cover_by_res", "... by resource"),
    ("aura_house", "Houses in range of the house-XP aura (Veteran's Hut)"),
    ("n_houses", "... out of (other houses, incl. reserved)"),
    ("regrow_cover", "Harvested tiles under a regrowth booster (Villa)"),
    ("house_cover", "Tiles reached by harvesting houses (Cozy Home, Single Family Home)"),
    ("house_extra", "... of which no workstation reaches (extra yield)"),
    ("first_hit", "First building hit at the save's launch x and aim"),
    ("launch_x", "Launch x (world) closest to the save's that hits the launch-lane house first"),
    ("scaffold_exposed", "Scaffolds with a side on the harvest area"),
    ("n_scaffolds", "... out of"),
    ("wall_exposed", "Bouncing resource tiles with a side on the harvest area"),
    ("n_walls", "... out of"),
    ("empty_in_field", "Empty tiles inside the harvest area"),
    ("dead_tiles", "Resource tiles breaking the rule (out of their harvester's range, or not drained and bounced below the threshold)"),
    ("field_cells", "Harvest-area cells (wheat + empty, reachable from row 0)"),
];

pub fn sim_opts(ctx: &ScoreCtx) -> crate::economy::EconOpts {
    opts_with(&ctx.opts)
}

/// What the search's repair move watches (layout.repair_pairs, layout.bounce_tiles, economy dead_min_hit).
pub struct RepairInfo {
    /// (tile, its harvesters ascending) for every wheat field, forest and boulder built whose resource has a harvester.
    pub pairs: Vec<(usize, Vec<usize>)>,
    /// Tiles built whose resource has no harvester (only the harvest's bounces take from them); empty without a
    /// simulated harvest.
    pub btiles: Vec<usize>,
    /// Share of the simulated harvests each of those must be hit in.
    pub thr_hit: f64,
    /// Bounces a harvest a tile out of its harvesters' range needs on average to pass on the bounce path
    /// (economy dead_min_bounces): one that has them and thr_hit is not repaired.
    pub thr_b: f64,
}

/// layout.repair_pairs and layout.bounce_tiles for l (planned buildings excluded).
pub fn repair_info(ctx: &ScoreCtx, l: &[Bld]) -> RepairInfo {
    let m = model(ctx, l, None);
    let mut harv: IndexMap<i32, Vec<usize>> = IndexMap::new();
    // bounce_tiles' harvesters (layout.harvesters_by_res): staffed ones only, so a tile whose only harvester is a
    // scaffold is in both lists (the range repair moves it in range, the bounce repair next to a hot building)
    let mut staffed: Vec<i32> = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if let Some(h) = m.b[i].harv {
            let secs = h.2.map(|s| s != 0.0).unwrap_or(false);
            // a Farm or Lumberyard scaffold too, which harvests once built (harv_built; layout.repair_pairs)
            if !b.planned && ctx.gd.roles(&b.ty).harvest.is_some() && (h.3 > 0.0 || m.b[i].harv_built.is_some()) && secs {
                harv.entry(h.0).or_default().push(i);
            }
            if !b.planned && ctx.gd.roles(&b.ty).harvest.is_some() && h.3 > 0.0 && secs && !staffed.contains(&h.0) {
                staffed.push(h.0);
            }
        }
    }
    let sim = sim_mode(ctx);
    let (mut pairs, mut btiles) = (Vec::new(), Vec::new());
    for (t, b) in l.iter().enumerate() {
        let r = ctx.gd.roles(&b.ty).resource.clone();
        let r = match r.as_deref() {
            Some(r @ ("kWheat" | "kWood" | "kStone")) if !b.planned => r.to_string(),
            _ => continue,
        };
        let ri = crate::economy::RES.iter().position(|x| *x == r).unwrap() as i32;
        if let Some(hs) = harv.get(&ri) {
            pairs.push((t, hs.clone()));
        }
        if sim && !staffed.contains(&ri) {
            btiles.push(t);
        }
    }
    RepairInfo { pairs, btiles, thr_hit: m.opts.dead_min_hit, thr_b: m.opts.dead_min_bounces }
}
