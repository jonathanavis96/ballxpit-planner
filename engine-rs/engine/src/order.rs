//! The order of moves the game can follow from one layout to another (tools/layout.py `sequence` and `replay_check`; up
//! to 4 Dec the website's lib/sequence.ts). Each placement lands on owned tiles free at that moment (a building's own old
//! cells count as free: it is picked up first); when every move left is blocked (a cycle), a blocker is parked and moved
//! again later. Three orders are tried in turn, inside one time limit: layout.py's deterministic one; one that tries
//! every blocker and spot and keeps the pair that frees the most moves; seeded random ones, the shortest kept. Every
//! order is replay-checked before it is returned. When none is found, the order that overlaps least (`overlap_order`).

use crate::gamedata::GameData;
use crate::geometry::{tx, ty, Bld, Tiles};
use crate::rng::Rng;
use crate::search::now_ms;
use crate::town::Layout;
use rustc_hash::FxHashSet;
use serde::Serialize;

/// One move: building `id` from (x, y, rot) to (x, y, rot); parking: out of the way for now, moved again later.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct MoveStep {
    pub step: usize,
    pub id: i64,
    pub from: [i64; 3],
    pub to: [i64; 3],
    pub turns: i64,
    pub parking: bool,
}

#[derive(Clone, Debug, Serialize)]
pub struct MoveOrder {
    /// the game can follow it; false: it is the order that overlaps least
    pub ok: bool,
    pub steps: Vec<MoveStep>,
    pub error: Option<String>,
    /// no order the game can follow has fewer moves (it meets the lower bound, `fewest`)
    pub shortest: bool,
}

type Pos = (i64, i64, i64);

const PARK_ROWS: [i64; 3] = [11, 10, 9];
/// Rounds of one attempt (layout.py's guard) and random attempts.
const ROUNDS: usize = 500;
const TRIES: u32 = 3000;
/// Random orders found before the shortest is taken.
const ENOUGH: usize = 40;

/// What does not change during the attempts: footprints, the owned tiles as a grid, the start and the goals.
struct Plan {
    n: usize,
    ids: Vec<i64>,
    /// [building][rot]: its cells
    fp: Vec<[Vec<(i64, i64)>; 4]>,
    /// [building][rot]: which rotations have the same cells
    alike: Vec<[[bool; 4]; 4]>,
    start: Vec<Pos>,
    goal: Vec<Pos>,
    x0: i64,
    y0: i64,
    w: i64,
    h: i64,
    own: Vec<bool>,
    /// where a building may be parked, in layout.py's order
    spots: Vec<(i64, i64)>,
}

impl Plan {
    fn new(gd: &GameData, base: &[Bld], tiles: &Tiles, target: &Layout) -> Plan {
        let mut b: Vec<&Bld> = base.iter().filter(|b| !b.planned).collect();
        b.sort_by_key(|b| b.id);
        let norm = |(x, y, r): Pos| (x, y, r.rem_euclid(4));
        let fp: Vec<[Vec<(i64, i64)>; 4]> = b.iter().map(|b| std::array::from_fn(|r| gd.footprint(&b.ty, r as i64).cells.clone())).collect();
        let alike = fp
            .iter()
            .map(|f| {
                let set: Vec<FxHashSet<(i64, i64)>> = f.iter().map(|c| c.iter().copied().collect()).collect();
                std::array::from_fn(|r| std::array::from_fn(|q| set[r] == set[q]))
            })
            .collect();
        let start: Vec<Pos> = b.iter().map(|b| norm((b.x, b.y, b.rot))).collect();
        // a building the layout does not name stays where it is (parked on the way, it comes back)
        let goal: Vec<Pos> = b.iter().zip(&start).map(|(b, &s)| target.get(&b.id).map(|&p| norm(p)).unwrap_or(s)).collect();
        // a grid over the tiles and every cell a building stands on now or at the end
        let (mut x0, mut y0, mut x1, mut y1) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
        let mut see = |x: i64, y: i64| {
            x0 = x0.min(x);
            y0 = y0.min(y);
            x1 = x1.max(x);
            y1 = y1.max(y);
        };
        for &t in tiles {
            see(tx(t), ty(t));
        }
        for i in 0..b.len() {
            for p in [start[i], goal[i]] {
                for &(a, c) in &fp[i][p.2 as usize] {
                    see(p.0 + a, p.1 + c);
                }
            }
        }
        if x0 > x1 {
            (x0, y0, x1, y1) = (0, 0, 0, 0);
        }
        let (w, h) = (x1 - x0 + 1, y1 - y0 + 1);
        let mut own = vec![false; (w * h) as usize];
        let (mut xs, mut ys) = (Vec::new(), Vec::new());
        for &t in tiles {
            own[((ty(t) - y0) * w + tx(t) - x0) as usize] = true;
            xs.push(tx(t));
            ys.push(ty(t));
        }
        xs.sort_unstable();
        xs.dedup();
        ys.sort_unstable_by(|a, b| b.cmp(a));
        ys.dedup();
        let mut seen = FxHashSet::default();
        let spots = PARK_ROWS.iter().chain(ys.iter()).flat_map(|&y| xs.iter().map(move |&x| (x, y))).filter(|s| seen.insert(*s)).collect();
        Plan { n: b.len(), ids: b.iter().map(|b| b.id).collect(), fp, alike, start, goal, x0, y0, w, h, own, spots }
    }

    /// The grid cell of (x, y), None off the grid.
    fn at(&self, x: i64, y: i64) -> Option<usize> {
        let (a, b) = (x - self.x0, y - self.y0);
        (a >= 0 && b >= 0 && a < self.w && b < self.h).then(|| (b * self.w + a) as usize)
    }

    fn cells(&self, i: usize, p: Pos) -> impl Iterator<Item = (i64, i64)> + '_ {
        self.fp[i][p.2 as usize].iter().map(move |&(a, c)| (p.0 + a, p.1 + c))
    }

    /// The building covers the same cells at p and q.
    fn same(&self, i: usize, p: Pos, q: Pos) -> bool {
        let a: FxHashSet<_> = self.cells(i, p).collect();
        let b: FxHashSet<_> = self.cells(i, q).collect();
        a == b
    }

    /// The rotation with the goal's cells that takes the fewest turns from `from`.
    fn min_rot(&self, i: usize, goal: i64, from: i64) -> i64 {
        (0..4).filter(|&r| self.alike[i][r as usize][goal as usize]).min_by_key(|r| (r - from).rem_euclid(4)).unwrap_or(goal)
    }

    /// Can a building stand there, with nothing on it but itself?
    fn fits(&self, occ: &[i32], i: usize, p: Pos) -> bool {
        self.cells(i, p).all(|(x, y)| match self.at(x, y) {
            Some(k) => self.own[k] && (occ[k] < 0 || occ[k] == i as i32),
            None => false,
        })
    }
}

/// How blockers and spots are chosen.
enum How<'a> {
    Plain,
    Lookahead,
    Random(&'a mut Rng),
}

struct Run<'p> {
    p: &'p Plan,
    cur: Vec<Pos>,
    occ: Vec<i32>,
    steps: Vec<MoveStep>,
}

impl Run<'_> {
    fn lift(&mut self, i: usize) {
        for (x, y) in self.p.cells(i, self.cur[i]) {
            if let Some(k) = self.p.at(x, y) {
                if self.occ[k] == i as i32 {
                    self.occ[k] = -1;
                }
            }
        }
    }
    fn put(&mut self, i: usize, to: Pos) {
        self.cur[i] = to;
        for (x, y) in self.p.cells(i, to) {
            if let Some(k) = self.p.at(x, y) {
                self.occ[k] = i as i32;
            }
        }
    }
    fn place(&mut self, i: usize, to: Pos, parking: bool) {
        let f = self.cur[i];
        self.steps.push(MoveStep { step: self.steps.len() + 1, id: self.p.ids[i], from: [f.0, f.1, f.2], to: [to.0, to.1, to.2], turns: (to.2 - f.2).rem_euclid(4), parking });
        self.lift(i);
        self.put(i, to);
    }
    /// The goal with the rotation that takes the fewest turns.
    fn target(&self, i: usize) -> Pos {
        let g = self.p.goal[i];
        (g.0, g.1, self.p.min_rot(i, g.2, self.cur[i].2))
    }
}

/// One attempt; Err: why it found no order.
fn attempt(p: &Plan, mut how: How, end: f64) -> Result<Vec<MoveStep>, &'static str> {
    let mut r = Run { p, cur: p.start.clone(), occ: vec![-1; (p.w * p.h) as usize], steps: Vec::new() };
    for i in 0..p.n {
        r.put(i, p.start[i]);
    }
    let mut todo: Vec<usize> = (0..p.n).filter(|&i| !p.same(i, p.start[i], p.goal[i])).collect();
    let mut visited: FxHashSet<Vec<Pos>> = FxHashSet::default();
    let mut rounds = 0;
    while !todo.is_empty() && rounds < ROUNDS {
        rounds += 1;
        if now_ms() > end {
            return Err("no order found in the time allowed");
        }
        let before = todo.len();
        todo.retain(|&i| {
            let t = r.target(i);
            let ok = p.fits(&r.occ, i, t);
            if ok {
                r.place(i, t, false);
            }
            !ok
        });
        if todo.len() < before {
            continue;
        }
        // every move left is blocked: who stands in the way, and of how many cells (in the order met)
        let mut need: Vec<(usize, usize)> = Vec::new();
        let mut reserved = vec![false; r.occ.len()];
        for &i in &todo {
            for (x, y) in p.cells(i, p.goal[i]) {
                if let Some(k) = p.at(x, y) {
                    reserved[k] = true;
                    let o = r.occ[k];
                    if o >= 0 && o != i as i32 {
                        match need.iter_mut().find(|e| e.0 == o as usize) {
                            Some(e) => e.1 += 1,
                            None => need.push((o as usize, 1)),
                        }
                    }
                }
            }
        }
        if need.is_empty() {
            break;
        }
        let pick: Option<(usize, Pos)> = match &mut how {
            How::Lookahead => {
                // every blocker and spot: the pair after which the most moves fit, never back to a state already seen
                visited.insert(r.cur.clone());
                let mut best: Option<(i64, usize, Pos)> = None;
                for &(b, _) in &need {
                    if now_ms() > end {
                        return Err("no order found in the time allowed");
                    }
                    let was = r.cur[b];
                    for &(x, y) in &p.spots {
                        for rot in 0..4 {
                            let to = (x, y, rot);
                            if !p.fits(&r.occ, b, to) {
                                continue;
                            }
                            r.lift(b);
                            r.put(b, to);
                            let mut score = -(p.cells(b, to).filter(|&(x, y)| p.at(x, y).map(|k| reserved[k]).unwrap_or(false)).count() as i64);
                            for &i in &todo {
                                if i != b && p.fits(&r.occ, i, r.target(i)) {
                                    score += 10;
                                }
                            }
                            // (a state seen before is only looked up when it would win)
                            if best.map(|q| score > q.0).unwrap_or(true) && score >= 0 && !visited.contains(&r.cur) {
                                best = Some((score, b, to));
                            }
                            r.lift(b);
                            r.put(b, was);
                        }
                    }
                }
                best.map(|(_, b, to)| (b, to))
            }
            How::Plain => {
                let mut b = need[0];
                for &c in &need[1..] {
                    let key = |e: (usize, usize)| (todo.contains(&e.0), e.1);
                    if key(c) > key(b) {
                        b = c;
                    }
                }
                let b = b.0;
                let rots: Vec<i64> = std::iter::once(r.cur[b].2).chain((0..4).filter(|q| *q != r.cur[b].2)).collect();
                let clear = |to: Pos| p.cells(b, to).all(|(x, y)| p.at(x, y).map(|k| !reserved[k]).unwrap_or(true));
                [true, false].into_iter().find_map(|strict| {
                    p.spots.iter().flat_map(|&(x, y)| rots.iter().map(move |&q| (x, y, q))).find(|&to| p.fits(&r.occ, b, to) && (!strict || clear(to))).map(|to| (b, to))
                })
            }
            How::Random(rnd) => {
                need.sort_unstable_by_key(|e| p.ids[e.0]);
                let b = rnd.choice(&need).0;
                let clear = |to: Pos| p.cells(b, to).all(|(x, y)| p.at(x, y).map(|k| !reserved[k]).unwrap_or(true));
                let free: Vec<Pos> = p.spots.iter().flat_map(|&(x, y)| (0..4).map(move |q| (x, y, q))).filter(|&to| p.fits(&r.occ, b, to)).collect();
                let strict: Vec<Pos> = free.iter().copied().filter(|&to| clear(to)).collect();
                let from = if strict.is_empty() { &free } else { &strict };
                if from.is_empty() {
                    None
                } else {
                    Some((b, *rnd.choice(from)))
                }
            }
        };
        let Some((b, to)) = pick else { return Err("no free parking spot") };
        r.place(b, to, true);
        if matches!(how, How::Lookahead) {
            visited.insert(r.cur.clone());
        }
        // a building that was not to move has to come back
        if !todo.contains(&b) {
            todo.push(b);
        }
    }
    if !todo.is_empty() {
        return Err("could not order the moves");
    }
    replay(p, &r.steps).map(|_| r.steps)
}

/// Every placement on free owned tiles, and the end state the goal.
fn replay(p: &Plan, steps: &[MoveStep]) -> Result<(), &'static str> {
    let mut r = Run { p, cur: p.start.clone(), occ: vec![-1; (p.w * p.h) as usize], steps: Vec::new() };
    for i in 0..p.n {
        r.put(i, p.start[i]);
    }
    for s in steps {
        let i = p.ids.binary_search(&s.id).map_err(|_| "replay check failed")?;
        let (f, t) = ((s.from[0], s.from[1], s.from[2]), (s.to[0], s.to[1], s.to[2]));
        if r.cur[i] != f || !p.fits(&r.occ, i, t) {
            return Err("replay check failed");
        }
        r.lift(i);
        r.put(i, t);
    }
    let ok = (0..p.n).all(|i| p.same(i, r.cur[i], p.goal[i]));
    if ok { Ok(()) } else { Err("replay check failed") }
}

/// Each moved building once, from where it stands to where it goes, each landing on as few occupied cells as possible:
/// moves in it can overlap.
fn overlap_order(p: &Plan) -> Vec<MoveStep> {
    let mut r = Run { p, cur: p.start.clone(), occ: vec![-1; (p.w * p.h) as usize], steps: Vec::new() };
    for i in 0..p.n {
        r.put(i, p.start[i]);
    }
    let mut todo: Vec<usize> = (0..p.n).filter(|&i| p.goal[i] != p.start[i]).collect();
    while !todo.is_empty() {
        let hits = |i: usize| p.cells(i, p.goal[i]).filter(|&(x, y)| p.at(x, y).map(|k| r.occ[k] >= 0 && r.occ[k] != i as i32).unwrap_or(false)).count();
        let k = (0..todo.len()).min_by_key(|&k| hits(todo[k])).unwrap();
        let i = todo.remove(k);
        r.place(i, p.goal[i], false);
        // what it landed on is still there: cells the two share stay the first one's
        for &j in &todo {
            for (x, y) in p.cells(j, r.cur[j]) {
                if let Some(c) = p.at(x, y) {
                    if r.occ[c] < 0 {
                        r.occ[c] = j as i32;
                    }
                }
            }
        }
    }
    r.steps
}

/// Of the time limit, the share spent looking for a shorter order once one is found (the page waits on it).
const SHORTER_SHARE: f64 = 0.4;

/// The fewest moves any order can have: one for each building that changes cells, and one more for each cycle of them
/// that block each other (a group where each one's new place covers where another of the group stands: whichever of the
/// group reaches its place first needs another of it gone, and that one cannot have gone to its own place yet, so it
/// was parked). An order this short is the shortest.
fn fewest(p: &Plan) -> usize {
    let mv: Vec<usize> = (0..p.n).filter(|&i| !p.same(i, p.start[i], p.goal[i])).collect();
    // who stands where at the start
    let mut at = vec![-1i32; (p.w * p.h) as usize];
    for &i in &mv {
        for (x, y) in p.cells(i, p.start[i]) {
            if let Some(k) = p.at(x, y) {
                at[k] = i as i32;
            }
        }
    }
    let ix: Vec<i32> = {
        let mut v = vec![-1i32; p.n];
        for (k, &i) in mv.iter().enumerate() {
            v[i] = k as i32;
        }
        v
    };
    // i -> j: i's new place covers where j stands
    let adj: Vec<Vec<usize>> = mv
        .iter()
        .map(|&i| {
            let mut out: Vec<usize> = p.cells(i, p.goal[i]).filter_map(|(x, y)| p.at(x, y)).filter_map(|k| (at[k] >= 0 && at[k] != i as i32).then(|| ix[at[k] as usize] as usize)).collect();
            out.sort_unstable();
            out.dedup();
            out
        })
        .collect();
    mv.len() + cycles(&adj)
}

/// The strongly connected groups of more than one (Tarjan's, without recursion).
fn cycles(adj: &[Vec<usize>]) -> usize {
    let n = adj.len();
    let (mut index, mut low, mut on) = (vec![usize::MAX; n], vec![0; n], vec![false; n]);
    let (mut stack, mut next, mut count) = (Vec::new(), 0, 0);
    for s in 0..n {
        if index[s] != usize::MAX {
            continue;
        }
        let mut work: Vec<(usize, usize)> = vec![(s, 0)];
        index[s] = next;
        low[s] = next;
        next += 1;
        stack.push(s);
        on[s] = true;
        while let Some(&mut (v, ref mut e)) = work.last_mut() {
            if *e < adj[v].len() {
                let w = adj[v][*e];
                *e += 1;
                if index[w] == usize::MAX {
                    index[w] = next;
                    low[w] = next;
                    next += 1;
                    stack.push(w);
                    on[w] = true;
                    work.push((w, 0));
                } else if on[w] {
                    low[v] = low[v].min(index[w]);
                }
            } else {
                work.pop();
                if let Some(&(u, _)) = work.last() {
                    low[u] = low[u].min(low[v]);
                }
                if low[v] == index[v] {
                    let mut size = 0;
                    while let Some(w) = stack.pop() {
                        on[w] = false;
                        size += 1;
                        if w == v {
                            break;
                        }
                    }
                    if size > 1 {
                        count += 1;
                    }
                }
            }
        }
    }
    count
}

/// The moves from `base` to `target` in an order the game can follow, the shortest found within `budget_ms`: layout.py's
/// order, the lookahead one (half the limit at most) and seeded random ones, the fewest moves kept (no search once an
/// order moves each building once: none is shorter; once one is found, the search for a shorter one ends at
/// SHORTER_SHARE of the limit). Else the order that overlaps least, with ok false and why.
pub fn move_order(gd: &GameData, base: &[Bld], tiles: &Tiles, target: &Layout, budget_ms: f64) -> MoveOrder {
    let t0 = now_ms();
    let end = t0 + budget_ms;
    let p = Plan::new(gd, base, tiles, target);
    let floor = fewest(&p);
    let mut best: Option<Vec<MoveStep>> = None;
    let keep = |best: &mut Option<Vec<MoveStep>>, s: Vec<MoveStep>| {
        if best.as_ref().map(|b| s.len() < b.len()).unwrap_or(true) {
            *best = Some(s);
        }
    };
    let short = |best: &Option<Vec<MoveStep>>| best.as_ref().map(|b| b.len() <= floor).unwrap_or(false);
    // once an order is found, a shorter one is looked for until here
    let cut = |best: &Option<Vec<MoveStep>>| if best.is_some() { end.min(t0 + budget_ms * SHORTER_SHARE) } else { end };
    let mut why = "could not order the moves";
    match attempt(&p, How::Plain, end) {
        Ok(s) => keep(&mut best, s),
        Err(e) => why = e,
    }
    if !short(&best) {
        match attempt(&p, How::Lookahead, cut(&best).min(t0 + budget_ms / 2.0)) {
            Ok(s) => keep(&mut best, s),
            Err(e) => why = e,
        }
    }
    let mut found = 0;
    for k in 0..TRIES {
        if found >= ENOUGH || short(&best) || now_ms() >= cut(&best) {
            break;
        }
        if let Ok(s) = attempt(&p, How::Random(&mut Rng::new(k)), cut(&best)) {
            found += 1;
            keep(&mut best, s);
        }
    }
    match best {
        Some(mut steps) => {
            for (k, s) in steps.iter_mut().enumerate() {
                s.step = k + 1;
            }
            let shortest = steps.len() <= floor;
            MoveOrder { ok: true, steps, error: None, shortest }
        }
        None => MoveOrder { ok: false, steps: overlap_order(&p), error: Some(why.to_string()), shortest: false },
    }
}

/// One purchase's moves in the game's order (Buy next's "In the game, in this order"; until 4 Dec the website's
/// lib/buyActions.ts orderMoves): from the town before the purchase to the town after it. What the purchase removes is
/// dismantled first, so its cells are free; land it buys is bought first, so its tiles count; the buildings standing
/// elsewhere after it are the moves, ordered and replay-checked by `move_order` (parking a blocker when they block each
/// other). A building the purchase adds is built after the moves, on cells the town after it has free.
pub fn step_order(gd: &GameData, before: &crate::town::Town, after: &crate::town::Town, budget_ms: f64) -> MoveOrder {
    let kept: std::collections::HashSet<i64> = after.buildings.iter().map(|b| b.id).collect();
    let base: Vec<Bld> = crate::geometry::town_from_save(before, &[]).into_iter().filter(|b| kept.contains(&b.id)).collect();
    let tiles = crate::geometry::owned_tiles(after, &[]);
    let at: std::collections::HashMap<i64, (i64, i64, i64)> = base.iter().map(|b| (b.id, (b.x, b.y, b.rot))).collect();
    let target: Layout = crate::geometry::town_from_save(after, &[])
        .into_iter()
        .filter(|b| at.get(&b.id).map(|p| *p != (b.x, b.y, b.rot)).unwrap_or(false))
        .map(|b| (b.id, (b.x, b.y, b.rot)))
        .collect();
    move_order(gd, &base, &tiles, &target, budget_ms)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geometry::{owned_tiles, town_from_save};
    use crate::town::Town;

    fn town() -> Option<(GameData, Vec<Bld>, Tiles)> {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/engine/fixtures/town.yankai");
        if !gp.exists() || !sp.exists() {
            return None;
        }
        let gd = GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap();
        let (v, _) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "town").unwrap();
        let t = Town::from_value(v).unwrap();
        Some((gd, town_from_save(&t, &[]), owned_tiles(&t, &[])))
    }

    /// Every building trades places with the next of its own shape: one long cycle a shape, nothing can go first.
    fn cycles(gd: &GameData, base: &[Bld]) -> Layout {
        let mut groups: std::collections::BTreeMap<Vec<(i64, i64)>, Vec<&Bld>> = Default::default();
        for b in base {
            groups.entry(gd.footprint(&b.ty, b.rot).cells.clone()).or_default().push(b);
        }
        let mut out = Layout::new();
        for g in groups.values() {
            for (i, b) in g.iter().enumerate() {
                let t = g[(i + 1) % g.len()];
                out.insert(b.id, (t.x, t.y, b.rot));
            }
        }
        out
    }

    #[test]
    fn nothing_to_move_is_no_steps() {
        let Some((gd, base, tiles)) = town() else { return };
        let same: Layout = base.iter().map(|b| (b.id, (b.x, b.y, b.rot))).collect();
        let o = move_order(&gd, &base, &tiles, &same, 1000.0);
        assert!(o.ok && o.steps.is_empty() && o.shortest);
    }

    /// Two buildings of one shape swapped: one is parked, and the order replays.
    #[test]
    fn a_swap_parks_one() {
        let Some((gd, base, tiles)) = town() else { return };
        let (a, b) = base
            .iter()
            .enumerate()
            .find_map(|(i, a)| base[i + 1..].iter().find(|b| gd.footprint(&a.ty, a.rot).cells == gd.footprint(&b.ty, b.rot).cells).map(|b| (a, b)))
            .unwrap();
        let mut t: Layout = base.iter().map(|b| (b.id, (b.x, b.y, b.rot))).collect();
        t.insert(a.id, (b.x, b.y, a.rot));
        t.insert(b.id, (a.x, a.y, b.rot));
        let o = move_order(&gd, &base, &tiles, &t, 5000.0);
        assert!(o.ok, "{:?}", o.error);
        assert_eq!(o.steps.len(), 3);
        assert_eq!(fewest(&Plan::new(&gd, &base, &tiles, &t)), 3, "a swap is a cycle of two: one parking");
        assert!(o.shortest);
        assert!(o.steps[0].parking && !o.steps[1].parking && !o.steps[2].parking);
        assert!(replay(&Plan::new(&gd, &base, &tiles, &t), &o.steps).is_ok());
    }

    /// The whole town in cycles: an order or the overlap order, inside the time limit (4 Dec: minutes, with none).
    #[test]
    fn ends_on_its_time_limit() {
        let Some((gd, base, tiles)) = town() else { return };
        let t = cycles(&gd, &base);
        let t0 = now_ms();
        let o = move_order(&gd, &base, &tiles, &t, 600.0);
        assert!(now_ms() - t0 < 600.0 + 2500.0, "took {} ms", now_ms() - t0); // loose: a loaded machine
        assert!(!o.steps.is_empty());
        if o.ok {
            let p = Plan::new(&gd, &base, &tiles, &t);
            assert!(replay(&p, &o.steps).is_ok());
            assert!(o.steps.len() >= fewest(&p));
            assert!(o.steps.iter().enumerate().all(|(k, s)| s.step == k + 1));
        }
        // never longer than layout.py's own order, when that one is found
        if let Ok(plain) = attempt(&Plan::new(&gd, &base, &tiles, &t), How::Plain, now_ms() + 5000.0) {
            eprintln!("cycles: {} moves (layout.py's order {}, fewest possible {})", o.steps.len(), plain.len(), fewest(&Plan::new(&gd, &base, &tiles, &t)));
            assert!(!o.ok || o.steps.len() <= plain.len(), "{} moves, layout.py's order {}", o.steps.len(), plain.len());
        }
        // and with no time at all: every moved building once
        let z = move_order(&gd, &base, &tiles, &t, -1.0);
        assert!(!z.ok && z.error.is_some() && z.steps.iter().all(|s| !s.parking));
        let mut ids: Vec<i64> = z.steps.iter().map(|s| s.id).collect();
        ids.sort_unstable();
        ids.dedup();
        assert_eq!(ids.len(), z.steps.len());
    }
}
