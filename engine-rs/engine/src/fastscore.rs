//! layout.FastScore (web/engine/src/fastscore.ts): total_score kept up to date move by move. Equal to
//! `total_score` after every move: it feeds the same per-source hit sets, reached and built sets to `evaluate`.

use crate::bits::{and_into, clear_bit, nwords, set_bit, Mask};
use crate::decode::TILE;
use crate::economy::{dead_penalty, dead_tiles, evaluate, on, prepare_values, site_job_penalty, site_penalty, Model, PreparedValues, StockParam};
use crate::harvest::Ensemble;
use crate::geometry::{bounces, first_hit, in_range, range_world, tkey, tx, ty, Bld, Occ, Tiles};
use crate::py::py_round_to;
use crate::score::{lane_weight, model_of, sources, structure_value, values, ScoreCtx, Src, MOVE_COST, STAGE2_WEIGHT};
use crate::reuse::{Cells as CellSet, HarvestStats, StageHarvest};
use crate::search::Scorer;
use crate::sim::{harvest_fn, sim_mode, wheat_penalty};
use crate::town::Launch;
use rustc_hash::FxHashMap;
use std::rc::Rc;

/// harvest_fn's callback (sim.rs): stock params to the simulated harvest.
type HarvestFn<'a> = Box<dyn FnMut(&[StockParam]) -> Rc<Ensemble> + 'a>;

pub struct FastScore<'a> {
    pub supported: bool,
    /// Stage 0's simulated harvest: of the last full evaluation, and of the last accepted state (the bounce repair).
    hv0: Option<Rc<Ensemble>>,
    hv_acc: Option<Rc<Ensemble>>,
    /// ... and its tiles breaking the resource-tile rule (layout.FastScore _dead0 / dead_acc: the search's clean bests).
    dead0: Option<usize>,
    pub dead_acc: Option<usize>,
    v_bp: f64,
    ctx: &'a ScoreCtx,
    tiles: &'a Tiles,
    gx0: i64,
    gy0: i64,
    wd: i64,
    is_tile: Vec<u8>,
    cell_y: Vec<i64>,
    entry_row: Vec<i32>,
    entry_x: Vec<i64>,
    ray_lx: Vec<i32>,
    col_rays: FxHashMap<i64, Rc<Vec<Vec<i32>>>>,
    cell_cache: FxHashMap<(usize, i64, i64, i64), Option<Rc<CellSet>>>,
    planned: Vec<bool>,
    has2: bool,
    bounce: Vec<bool>,
    lane: Vec<bool>,
    built: [Mask; 2],
    src: Vec<Src>,
    m: Rc<Model>,
    v: PreparedValues,
    lane_w: [f64; 2],
    own_src: Vec<Vec<usize>>,
    dep_src: Vec<Vec<usize>>,
    dyadic: bool,
    kind: Vec<i64>,
    n_kinds: i64,
    tix: Vec<usize>,
    pair: FxHashMap<i64, bool>,
    base_keys: FxHashMap<i64, Vec<i64>>,
    stages_of: Vec<Vec<usize>>,
    walls_of: [Vec<usize>; 2],
    reach_of: [Vec<usize>; 2],
    lane_of: [Vec<usize>; 2],
    src_k: [Vec<usize>; 2],
    src_filt: [Vec<bool>; 2],
    cm: Vec<Rc<CellSet>>,
    mv: Vec<bool>,
    pub n_moved: i64,
    om: [Vec<i32>; 2],
    bm: [Vec<i32>; 2],
    lm: [Vec<i32>; 2],
    lane_cells: [i64; 2],
    hit: Vec<Mask>,
    field_st: Vec<i32>,
    dil_st: Vec<i32>,
    stamp: i32,
    queue: Vec<i32>,
    hk: Vec<Mask>,
    reached: Mask,
    sim: bool,
    pub launch: Launch,
    /// The buildings (model_of reads their identity, level and state only) and the staffed buildings `m` was built for.
    mb: Vec<Bld>,
    presence: String,
    /// Per stage: the simulated harvest reused run by run (reuse.rs); None: harvest_fn as before.
    pub sh: Option<Vec<StageHarvest>>,
    /// The layout has a Gatherer's Hut: the run cache scores it, but the search's screen stays off (can_screen).
    hut: bool,
}

impl<'a> FastScore<'a> {
    pub fn new(ctx: &'a ScoreCtx, l: &[Bld], tiles: &'a Tiles, base: &[Bld], launch: Launch) -> FastScore<'a> {
        let gd = &*ctx.gd;
        let n = l.len();
        let nwd = nwords(n);
        let mut ids = std::collections::HashSet::new();
        for b in l {
            ids.insert(b.id);
        }
        let mut seen = rustc_hash::FxHashSet::default();
        let mut ok = ids.len() == n;
        for b in l {
            for (a, c) in &gd.footprint(&b.ty, b.rot).cells {
                let k = tkey(b.x + a, b.y + c);
                if seen.contains(&k) || !tiles.contains(&k) {
                    ok = false;
                }
                seen.insert(k);
            }
        }
        let mut fs = FastScore {
            supported: ok,
            hv0: None,
            hv_acc: None,
            dead0: None,
            dead_acc: None,
            v_bp: f64::NAN,
            ctx,
            tiles,
            gx0: 0,
            gy0: 0,
            wd: 0,
            is_tile: vec![],
            cell_y: vec![],
            entry_row: vec![],
            entry_x: vec![],
            ray_lx: vec![],
            col_rays: FxHashMap::default(),
            cell_cache: FxHashMap::default(),
            planned: vec![],
            has2: false,
            bounce: vec![],
            lane: vec![],
            built: [vec![], vec![]],
            src: vec![],
            m: Rc::new(crate::economy::build_model(gd, &[], &ctx.town, &ctx.opts, &Default::default(), vec![])),
            v: prepare_values(&Default::default()),
            lane_w: [0.0; 2],
            own_src: vec![],
            dep_src: vec![],
            dyadic: false,
            kind: vec![],
            n_kinds: 0,
            tix: vec![],
            pair: FxHashMap::default(),
            base_keys: FxHashMap::default(),
            stages_of: vec![],
            walls_of: [vec![], vec![]],
            reach_of: [vec![], vec![]],
            lane_of: [vec![], vec![]],
            src_k: [vec![], vec![]],
            src_filt: [vec![], vec![]],
            cm: vec![],
            mv: vec![],
            n_moved: 0,
            om: [vec![], vec![]],
            bm: [vec![], vec![]],
            lm: [vec![], vec![]],
            lane_cells: [0, 0],
            hit: vec![],
            field_st: vec![],
            dil_st: vec![],
            stamp: 0,
            queue: vec![],
            hk: vec![],
            reached: vec![],
            sim: sim_mode(ctx),
            launch,
            mb: vec![],
            presence: String::new(),
            sh: None,
            hut: false,
        };
        if !ok {
            return fs;
        }
        let (mut minx, mut miny, mut maxx, mut maxy) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
        for &k in tiles {
            minx = minx.min(tx(k));
            maxx = maxx.max(tx(k));
            miny = miny.min(ty(k));
            maxy = maxy.max(ty(k));
        }
        fs.gx0 = minx - 1;
        fs.gy0 = miny - 1;
        fs.wd = maxx - fs.gx0 + 2;
        let hd = maxy - fs.gy0 + 2;
        let size = (fs.wd * hd) as usize;
        fs.is_tile = vec![0; size];
        for &k in tiles {
            let p = fs.idx(tx(k), ty(k));
            fs.is_tile[p] = 1;
        }
        fs.cell_y = (0..size as i64).map(|p| p.div_euclid(fs.wd) + fs.gy0).collect();
        for x in minx..=maxx {
            if tiles.contains(&tkey(x, miny)) {
                fs.entry_row.push(fs.idx(x, miny) as i32);
                fs.entry_x.push(x);
            }
        }
        fs.ray_lx = fs.ray(ctx.launch.x);
        let ro: Vec<&crate::gamedata::Roles> = l.iter().map(|b| gd.roles(&b.ty)).collect();
        fs.planned = l.iter().map(|b| b.planned).collect();
        fs.has2 = fs.planned.iter().any(|p| *p);
        fs.bounce = l.iter().map(|b| bounces(gd, &b.ty)).collect();
        fs.lane = ro.iter().map(|r| r.launch).collect();
        let wall: Vec<bool> = (0..n).map(|i| ro[i].has_resource && fs.bounce[i]).collect();
        let mut b0 = vec![0u32; nwd];
        let mut b1 = vec![0u32; nwd];
        for i in 0..n {
            if !fs.planned[i] {
                set_bit(&mut b0, i);
            }
            set_bit(&mut b1, i);
        }
        fs.src = sources(gd, l);
        fs.m = model_of(ctx, l, Some(&fs.src), &fs.launch);
        fs.presence = crate::staffing::presence(ctx, &fs.launch);
        fs.mb = l.to_vec();
        fs.v = prepare_values(&values(ctx).0);
        fs.v_bp = values(ctx).0.get("bp").copied().unwrap_or(f64::NAN);
        fs.lane_w = [lane_weight(ctx, l, &b0), lane_weight(ctx, l, &b1)];
        fs.built = [b0, b1];
        fs.own_src = vec![vec![]; n];
        fs.dep_src = vec![vec![]; n];
        for (k, s) in fs.src.iter().enumerate() {
            fs.own_src[s.i].push(k);
            for j in 0..n {
                if j != s.i && crate::bits::bit(&s.cand, j) {
                    fs.dep_src[j].push(k);
                }
            }
        }
        fs.dyadic = l.iter().all(|b| gd.def(&b.ty).range.is_none() || (range_world(gd, b) * 64.0).fract() == 0.0);
        let mut kind_of: FxHashMap<(String, i64), i64> = FxHashMap::default();
        fs.kind = l
            .iter()
            .map(|b| {
                let key = (b.ty.clone(), b.lvl);
                let nk = kind_of.len() as i64;
                *kind_of.entry(key).or_insert(nk)
            })
            .collect();
        fs.n_kinds = kind_of.len() as i64;
        fs.tix = l.iter().map(|b| gd.tix(&b.ty).unwrap()).collect();
        for b in base {
            fs.base_keys.insert(b.id, fs.sorted_keys(&b.ty, b.x, b.y, b.rot));
        }
        fs.stages_of = (0..n).map(|i| (0..2).filter(|&st| crate::bits::bit(&fs.built[st], i)).collect()).collect();
        let per = |pred: &dyn Fn(usize) -> bool, built: &[Mask; 2]| -> [Vec<usize>; 2] {
            [0, 1].map(|st| (0..n).filter(|&i| crate::bits::bit(&built[st], i) && pred(i)).collect())
        };
        fs.walls_of = per(&|i| wall[i], &fs.built);
        let mm = fs.m.clone();
        fs.reach_of = per(&|i| mm.b[i].tile.is_some() || crate::bits::bit(&mm.bp_mask, i), &fs.built);
        let lane = fs.lane.clone();
        fs.lane_of = per(&|i| lane[i], &fs.built);
        for st in 0..2 {
            for (k, s) in fs.src.iter().enumerate() {
                if crate::bits::bit(&fs.built[st], s.i) {
                    fs.src_k[st].push(k);
                    fs.src_filt[st].push(s.filt);
                }
            }
        }
        let empty = Rc::new(CellSet { grid: vec![], keys: vec![] });
        fs.cm = vec![empty; n];
        fs.mv = vec![false; n];
        fs.om = [vec![0; size], vec![0; size]];
        fs.bm = [vec![0; size], vec![0; size]];
        fs.lm = [vec![0; size], vec![0; size]];
        fs.hit = vec![vec![0u32; nwd]; fs.src.len()];
        fs.hk = vec![vec![0u32; nwd]; fs.src.len()];
        fs.reached = vec![0u32; nwd];
        fs.field_st = vec![0; size];
        fs.dil_st = vec![0; size];
        fs.queue = vec![0; size];
        let all: Vec<usize> = (0..n).collect();
        fs.update_impl(l, &all);
        // a Gatherer's Hut's runs join the cached harvest too (StageHarvest::evaluate: its proxies first, on a mini pack
        // of the layout's pack); the screen stays off for such a town (can_screen), as when it went through harvest_fn
        fs.hut = crate::gatherer::has_hut(l);
        if fs.sim && ctx.reuse {
            let mut v = vec![StageHarvest::new(ctx, l, tiles, &fs.built[0])];
            if fs.has2 {
                v.push(StageHarvest::new(ctx, l, tiles, &fs.built[1]));
            }
            fs.sh = Some(v);
        }
        fs
    }

    /// Simulate with a ray per frame (no harvest::free_flight), for the parity fixture that compares which runs are
    /// reused: the flight cast marks a few more cells as read, so it reuses a little less.
    pub fn no_fly(&mut self) {
        for h in self.sh.iter_mut().flatten() {
            h.scratch.no_fly = true;
        }
    }

    /// Simulated runs asked for and reused so far, over both stages.
    pub fn stats(&self) -> HarvestStats {
        let mut out = HarvestStats::default();
        for h in self.sh.iter().flatten() {
            out.runs += h.stats.runs;
            out.reused += h.stats.reused;
            out.evals += h.stats.evals;
        }
        out
    }

    #[inline]
    fn idx(&self, x: i64, y: i64) -> usize {
        ((y - self.gy0) * self.wd + (x - self.gx0)) as usize
    }

    fn cells(&mut self, tix: usize, x: i64, y: i64, rot: i64) -> Rc<CellSet> {
        let key = (tix, x, y, rot);
        if let Some(c) = self.cell_cache.get(&key) {
            return c.clone().unwrap_or_else(|| panic!("FastScore: building leaves the owned tiles"));
        }
        let fp = &self.ctx.gd.def_ix(tix).fp[rot.rem_euclid(4) as usize].cells;
        let mut grid = Vec::with_capacity(fp.len());
        let mut keys = Vec::with_capacity(fp.len());
        let mut ok = true;
        for (a, c) in fp {
            let cx = x + a;
            let cy = y + c;
            if !self.tiles.contains(&tkey(cx, cy)) {
                ok = false;
                break;
            }
            grid.push(self.idx(cx, cy) as i32);
            keys.push(tkey(cx, cy));
        }
        let c = if ok {
            keys.sort();
            Some(Rc::new(CellSet { grid, keys }))
        } else {
            None
        };
        self.cell_cache.insert(key, c.clone());
        c.unwrap_or_else(|| panic!("FastScore: building leaves the owned tiles"))
    }

    fn sorted_keys(&self, t: &str, x: i64, y: i64, rot: i64) -> Vec<i64> {
        let mut v: Vec<i64> = self.ctx.gd.footprint(t, rot).cells.iter().map(|(a, c)| tkey(x + a, y + c)).collect();
        v.sort();
        v
    }

    fn ray(&self, x0: f64) -> Vec<i32> {
        let occ = Occ::default();
        let rh = first_hit(&self.ctx.gd, &[], &occ, self.tiles, x0, self.ctx.launch.aim);
        rh.path.iter().map(|&(x, y)| self.idx(x, y) as i32).collect()
    }

    fn col_ray(&mut self, col: i64) -> Rc<Vec<Vec<i32>>> {
        if let Some(r) = self.col_rays.get(&col) {
            return r.clone();
        }
        let r = Rc::new([-0.3, 0.0, 0.3].iter().map(|f| self.ray(py_round_to((col as f64 + f) * TILE, 3))).collect::<Vec<_>>());
        self.col_rays.insert(col, r.clone());
        r
    }

    fn hits_lane(&self, ray: &[i32], st: usize) -> bool {
        let bm = &self.bm[st];
        for &q in ray {
            if bm[q as usize] != 0 {
                return self.lm[st][q as usize] > 0;
            }
        }
        false
    }

    fn in_range_ij(&mut self, l: &[Bld], i: usize, j: usize) -> bool {
        let s = &l[i];
        let t = &l[j];
        if !self.dyadic {
            return in_range(&self.ctx.gd, s, t);
        }
        let key = ((((self.kind[i] * 4 + s.rot) * self.n_kinds + self.kind[j]) * 4 + t.rot) * 2048 + (t.x - s.x + 1024)) * 2048
            + (t.y - s.y + 1024);
        if let Some(v) = self.pair.get(&key) {
            return *v;
        }
        let v = in_range(&self.ctx.gd, s, t);
        self.pair.insert(key, v);
        v
    }

    fn update_impl(&mut self, l: &[Bld], idxs: &[usize]) {
        for pass in 0..2 {
            for &i in idxs {
                if pass == 1 {
                    let b = &l[i];
                    self.cm[i] = self.cells(self.tix[i], b.x, b.y, b.rot);
                }
                let c = self.cm[i].clone();
                let d: i32 = if pass == 1 { 1 } else { -1 };
                for si in 0..self.stages_of[i].len() {
                    let st = self.stages_of[i][si];
                    for &q in &c.grid {
                        let q = q as usize;
                        self.om[st][q] += d;
                        if self.bounce[i] {
                            self.bm[st][q] += d;
                        }
                        if self.lane[i] {
                            self.lm[st][q] += d;
                        }
                    }
                    if self.lane[i] {
                        self.lane_cells[st] += d as i64 * c.grid.len() as i64;
                    }
                }
            }
        }
        for &i in idxs {
            let b = &l[i];
            if self.planned[i] {
                continue;
            }
            let mut mv = false;
            if let Some(bk) = self.base_keys.get(&b.id) {
                let ck = &self.cm[i].keys;
                mv = ck != bk;
            }
            self.n_moved += mv as i64 - self.mv[i] as i64;
            self.mv[i] = mv;
        }
        for &i in idxs {
            for oi in 0..self.own_src[i].len() {
                let k = self.own_src[i][oi];
                let cand = self.src[k].cand.clone();
                let mut h = std::mem::take(&mut self.hit[k]);
                h.iter_mut().for_each(|w| *w = 0);
                for (w, &word) in cand.iter().enumerate() {
                    let mut x = word;
                    while x != 0 {
                        let tz = x.trailing_zeros();
                        let j = w * 32 + tz as usize;
                        if self.in_range_ij(l, i, j) {
                            h[w] |= 1 << tz;
                        }
                        x &= x - 1;
                    }
                }
                self.hit[k] = h;
            }
            for di in 0..self.dep_src[i].len() {
                let k = self.dep_src[i][di];
                let si = self.src[k].i;
                if self.in_range_ij(l, si, i) {
                    set_bit(&mut self.hit[k], i);
                } else {
                    clear_bit(&mut self.hit[k], i);
                }
            }
        }
    }

    /// raw_score of one stage (0: built buildings only, 1: planned ones built too).
    fn raw(&mut self, l: &[Bld], st: usize, subset: Option<&[usize]>) -> f64 {
        self.stamp += 1;
        let stamp = self.stamp;
        let wd = self.wd as usize;
        let mut qn = 0usize;
        let mut entry = false;
        {
            let bm = &self.bm[st];
            let is_tile = &self.is_tile;
            let fs = &mut self.field_st;
            let q = &mut self.queue;
            for &p in &self.entry_row {
                let p = p as usize;
                if bm[p] == 0 {
                    entry = true;
                    fs[p] = stamp;
                    q[qn] = p as i32;
                    qn += 1;
                }
            }
            let mut h = 0;
            while h < qn {
                let p = q[h] as usize;
                for nb in [p + 1, p - 1, p + wd, p - wd] {
                    if fs[nb] != stamp && is_tile[nb] != 0 && bm[nb] == 0 {
                        fs[nb] = stamp;
                        q[qn] = nb as i32;
                        qn += 1;
                    }
                }
                h += 1;
            }
        }
        let mut empty = 0i64;
        {
            let om = &self.om[st];
            let ds = &mut self.dil_st;
            for h in 0..qn {
                let p = self.queue[h] as usize;
                if om[p] == 0 {
                    empty += 1;
                }
                ds[p + 1] = stamp;
                ds[p - 1] = stamp;
                ds[p + wd] = stamp;
                ds[p - wd] = stamp;
            }
        }
        let mut first = false;
        let mut reach = false;
        if self.lane_cells[st] != 0 {
            first = self.hits_lane(&self.ray_lx, st);
            let mut e = 0;
            while e < self.entry_row.len() && !reach {
                if self.bm[st][self.entry_row[e] as usize] != 0 {
                    e += 1;
                    continue;
                }
                let rays = self.col_ray(self.entry_x[e]);
                for r in rays.iter() {
                    if self.hits_lane(r, st) {
                        reach = true;
                        break;
                    }
                }
                e += 1;
            }
        }
        let mut walls = 0i64;
        for &i in &self.walls_of[st] {
            if self.cm[i].grid.iter().any(|&c| self.dil_st[c as usize] == stamp) {
                walls += 1;
            }
        }
        self.reached.iter_mut().for_each(|w| *w = 0);
        for &i in &self.reach_of[st] {
            if self.cm[i].grid.iter().any(|&c| self.field_st[c as usize] == stamp || self.dil_st[c as usize] == stamp) {
                self.reached[i >> 5] |= 1 << (i & 31);
            }
        }
        let mut row0 = 0i64;
        for &i in &self.lane_of[st] {
            for &c in &self.cm[i].grid {
                if self.cell_y[c as usize] == 0 {
                    row0 = 1;
                }
            }
        }
        for a in 0..self.src_k[st].len() {
            let k = self.src_k[st][a];
            if self.src_filt[st][a] {
                let (hit, built) = (&self.hit[k], &self.built[st]);
                let mut out = std::mem::take(&mut self.hk[k]);
                and_into(&mut out, hit, built);
                self.hk[k] = out;
            } else {
                let src = self.hit[k].clone();
                self.hk[k].copy_from_slice(&src);
            }
        }
        let ctx = self.ctx;
        let built = self.built[st].clone();
        let launch = self.launch.clone();
        let (value, info) = if let Some(sh) = self.sh.as_mut() {
            let peers: Vec<Rc<crate::reuse::Rec>> = if st == 1 { sh[0].last.iter().cloned().collect() } else { vec![] };
            let h = &mut sh[st];
            let (tiles, cm) = (self.tiles, &self.cm);
            // None: a Gatherer's Hut needs this layout's own Field (gatherer::proxies_on), so this harvest is harvest_fn's
            let (bm, ln) = (&built, &launch);
            let mut fb: Option<HarvestFn<'_>> = None;
            let mut hf = |p: &[StockParam]| match h.evaluate(ctx, l, tiles, cm, ln, p, subset, &peers) {
                Some(e) => e,
                None => fb.get_or_insert_with(|| harvest_fn(ctx, l, tiles, bm, ln).expect("the run cache runs in sim mode"))(p),
            };
            evaluate(&self.m, &self.src_k[st], &self.hk, &self.reached, &built, Some(&self.v), false, false, Some(&mut hf))
        } else {
            match harvest_fn(ctx, l, self.tiles, &built, &launch) {
                Some(mut hf) => evaluate(&self.m, &self.src_k[st], &self.hk, &self.reached, &built, Some(&self.v), false, false, Some(&mut *hf)),
                None => evaluate(&self.m, &self.src_k[st], &self.hk, &self.reached, &built, Some(&self.v), false, false, None),
            }
        };
        let hv = info.harvest.as_deref();
        if st == 0 && subset.is_none() {
            self.hv0 = info.harvest.clone();
            self.dead0 = Some(dead_tiles(&self.m, &self.src_k[st], &self.hk, &built, hv, &self.reached).len());
        }
        let bs = hv.map(|h| &h.bounces[..]);
        let sv = structure_value(entry as i64 as f64, reach as i64 as f64, first as i64 as f64, row0 as f64, walls as f64, empty as f64, self.lane_w[st], self.sim);
        // the same operations in the same order as relations(): value = val + sv - pen
        let mut pen = wheat_penalty(ctx, l, &built, bs);
        pen += site_penalty(&self.m, &built, hv.map(|h| &h.bp_by[..]), hv.map(|h| h.bp_own()));
        pen += dead_penalty(&self.m, &self.src_k[st], &self.hk, &built, hv, &self.reached);
        if on(self.m.opts.site_job_penalty) {
            pen += site_job_penalty(&self.m, &self.src_k[st], &self.hk, &built, &info, &self.reached);
        }
        if self.m.opts.cover_slot_share > 0.0 {
            pen += crate::rules::cover_slot_penalty(&ctx.gd, &self.m.opts, l, &built, self.tiles, hv, &self.v).0;
        }
        if self.m.opts.rules_on() {
            let m = self.m.clone();
            let (om, is_tile, wd) = (&self.om[st], &self.is_tile, self.wd as usize);
            let mut frag = || frag_grid(om, is_tile, wd);
            if let Some((rp, _)) = crate::rules::rule_terms(&m, &self.src_k[st], &self.hk, &built, hv, &mut frag, self.v_bp) {
                pen += rp;
            }
        }
        value.unwrap() + sv - pen
    }
}

/// layout.FastScore._frag: frag_cells on the cell grid (free owned cells no all-free 2 x 2 block covers; the grid's
/// edge columns and rows are padding, so a block never wraps a row).
fn frag_grid(om: &[i32], is_tile: &[u8], wd: usize) -> i64 {
    let n = om.len();
    let free = |p: usize| p < n && is_tile[p] != 0 && om[p] == 0;
    let block = |p: usize| free(p) && free(p + 1) && free(p + wd) && free(p + wd + 1);
    let mut c = 0;
    for p in 0..n {
        if !free(p) {
            continue;
        }
        let cov = block(p) || (p >= 1 && block(p - 1)) || (p >= wd && block(p - wd)) || (p > wd && block(p - wd - 1));
        if !cov {
            c += 1;
        }
    }
    c
}

impl<'a> Scorer for FastScore<'a> {
    fn check(&mut self, l: &[Bld], base: &[Bld], launch: Option<&crate::town::Launch>) -> Option<f64> {
        let ln = launch.cloned().unwrap_or_else(|| self.launch.clone());
        Some(crate::sim::with_runs(self.ctx, Some(crate::sim::CHECK_RUNS), None, || {
            crate::score::total_score(self.ctx, l, self.tiles, base, &ln).0
        }))
    }
    fn set_draw(&mut self, k: u32) -> bool {
        self.ctx.draw.set(k);
        self.ctx.det()
    }
    fn set_clock(&mut self, k: f64) -> bool {
        // the context's clock and its harvest cache; this scorer's own run cache is for the old clock, so the search
        // makes a new scorer after this (search.rs, the clock_until switch)
        self.ctx.clock_scale.set(k);
        self.ctx.hcache.borrow_mut().clear();
        true
    }
    fn update(&mut self, l: &[Bld], idxs: &[usize]) {
        self.update_impl(l, idxs);
    }
    fn traps(&mut self, l: &[Bld], launch: Option<&Launch>) -> bool {
        crate::pocket::guard_traps(self.ctx, l, self.tiles, launch)
    }
    fn wedge_t100(&mut self, l: &[Bld], launch: &Launch, secs: f64) -> Option<(f64, f64)> {
        Some(crate::layout::wedge_times(self.ctx, l, self.tiles, launch, secs))
    }
    fn path_info(&mut self, l: &[Bld], launch: Option<&Launch>) -> Option<crate::sim::PathInfo> {
        crate::sim::path_info(self.ctx, l, self.tiles, launch.unwrap_or(&self.launch))
    }
    fn held_swaps(&mut self, l: &[Bld], launch: Option<&Launch>) -> Option<Vec<(usize, usize)>> {
        crate::held::held_swaps(self.ctx, l, self.tiles, launch.unwrap_or(&self.launch))
    }
    fn total(&mut self, l: &[Bld], subset: Option<&[usize]>) -> f64 {
        let mut s = self.raw(l, 0, subset) - MOVE_COST * self.n_moved as f64;
        if self.has2 {
            s += STAGE2_WEIGHT * self.raw(l, 1, subset);
        }
        s
    }
    fn accepted_harvest(&self) -> Option<Rc<Ensemble>> {
        self.hv_acc.clone()
    }
    fn accepted_dead(&self) -> Option<usize> {
        self.dead_acc
    }
    fn accept(&mut self) {
        self.hv_acc = self.hv0.clone();
        self.dead_acc = self.dead0;
        for h in self.sh.iter_mut().flatten() {
            h.accept();
        }
    }
    fn can_screen(&self) -> bool {
        self.sh.is_some() && !self.hut
    }
    fn harvest_stats(&self) -> Option<HarvestStats> {
        Some(self.stats())
    }
    fn set_launch(&mut self, l: &Launch) {
        self.launch = l.clone();
        let p = crate::staffing::presence(self.ctx, l);
        if p != self.presence {
            self.m = model_of(self.ctx, &self.mb, Some(&self.src), l);
            self.presence = p;
        }
    }
}
