//! The game's aim preview (BallPreview.SetAimDirWorker) for any launch in one town, for the helper's harvest: step 1b
//! logs whether the game would draw it red (nothing is refused for that), and the aim check compares the preview on screen with the predicted one
//! (tools/harvest_aim.py read_bent). Port of harvest_sim.preview_polyline; the helper runs only this one (`bxp preview`).

use crate::fdlibm;
use crate::geometry::{cells_of, owned_tiles, town_from_save};
use crate::harvest::{alive_of, crew_from_save, pack, raycast_pack, stock_from_save, Field, FieldOpts, Pack, SKIN, TILE, WALL};
use crate::rules::preview_red;
use crate::town::Town;
use crate::GameData;

/// BallPreview.GetRCHit: Physics2D.RaycastNonAlloc over 99 world units.
pub const PREVIEW_RANGE: f64 = 99.0;
/// No second hit: the BounceLine is 2 units of the reflected direction.
pub const PREVIEW_NO_HIT: f64 = 2.0;
/// A red preview's BounceLine: 1 unit of the reflected direction.
pub const PREVIEW_RED_STUB: f64 = 1.0;

/// One preview: the line's points (world), what each end hit (layout index, WALL, BOTTOM), the face normals.
#[derive(Clone, Debug, PartialEq)]
pub struct Preview {
    pub pts: Vec<(f64, f64)>,
    pub shapes: Vec<i32>,
    pub normals: Vec<(f64, f64)>,
    /// The game draws the preview red (nothing here refuses a launch for it).
    pub red: bool,
    /// The BounceLine runs below the bottom face into the pit, where the model has no collider: where it ends is not
    /// known, only its direction (3 Dec 07:00: 2 units past the grid edge; 07:22: 0.5 before it). None when red or
    /// without a second hit.
    pub open_end: Option<bool>,
}

/// A saved town as the launch's first worker meets it: every resource tile holding what the save records.
pub struct PreviewTown {
    pack: Pack,
    alive: Vec<u8>,
    /// Every cell of every building and resource tile (harvest_aim.card_cells: where the game shows a hover card).
    pub cells: Vec<(i64, i64)>,
    /// `type#id` per layout index (Preview.shapes).
    pub names: Vec<String>,
}

impl PreviewTown {
    pub fn new(gd: &GameData, town: &Town) -> PreviewTown {
        let l = town_from_save(town, &[]);
        let tiles = owned_tiles(town, &[]);
        let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
        let opts = FieldOpts { staff: Some(Default::default()), ..Default::default() };
        let field = Field::new(gd, &l, &tiles, town, Some(stage), &opts);
        let crew = crew_from_save(town, &[], None);
        let pack = pack(&field, &crew[..crew.len().min(1)], Some(&stock_from_save(&l, town)), 0.0, 1.0);
        let mut cells: Vec<(i64, i64)> = l.iter().flat_map(|b| cells_of(gd, b)).collect();
        cells.sort_unstable();
        cells.dedup();
        let names = l.iter().map(|b| format!("{}#{}", b.ty, b.id)).collect();
        PreviewTown { alive: alive_of(&pack), pack, cells, names }
    }

    /// The preview of a launch from x (world) at angle_deg: StartLine from the launcher to the first raycast hit,
    /// BounceLine from there along the reflection to the second (none: 2 units). A first hit below y -0.5 on a face
    /// looking straight down turns it red and leaves a 1-unit stub.
    pub fn preview(&self, x: f64, angle_deg: f64) -> Preview {
        let (p, alive) = (&self.pack, &self.alive);
        let (ax, ay) = (fdlibm::cos(fdlibm::radians(angle_deg)), fdlibm::sin(fdlibm::radians(angle_deg)));
        let an = (ax * ax + ay * ay).sqrt();
        let (dx, dy) = (ax / an, ay / an);
        let y = p.player_y;
        let mut out = Preview { pts: vec![(x, y)], shapes: vec![], normals: vec![], red: false, open_end: None };
        let Some((th, nx, ny, s)) = raycast_pack(p, alive, x, y, dx, dy, PREVIEW_RANGE) else {
            out.pts.push((x + dx * PREVIEW_RANGE, y + dy * PREVIEW_RANGE));
            return out;
        };
        let (hx, hy) = (x + dx * th, y + dy * th);
        out.pts.push((hx, hy));
        out.shapes.push(s);
        out.normals.push((nx, ny));
        let d2 = dx * nx + dy * ny;
        let (rx, ry) = (dx - 2.0 * d2 * nx, dy - 2.0 * d2 * ny);
        let rn = (rx * rx + ry * ry).sqrt();
        let (rx, ry) = (rx / rn, ry / rn);
        if preview_red(hy, nx, ny) {
            out.red = true;
            out.pts.push((hx + rx * PREVIEW_RED_STUB, hy + ry * PREVIEW_RED_STUB));
            return out;
        }
        match raycast_pack(p, alive, hx + rx * SKIN, hy + ry * SKIN, rx, ry, PREVIEW_RANGE) {
            // down into the pit (a ray started inside the BottomCollider ignores it): drawn to the edge of the model's
            // grid and marked open, as the game's line ends where the pit's cliffs or props stop it
            None if ry < 0.0 => {
                let t = ((p.gy0 as f64 - 0.5) * TILE - hy) / ry;
                out.pts.push((hx + rx * t, hy + ry * t));
                out.shapes.push(WALL);
                out.normals.push((0.0, 1.0));
                out.open_end = Some(true);
            }
            None => out.pts.push((hx + rx * PREVIEW_NO_HIT, hy + ry * PREVIEW_NO_HIT)),
            Some((t2, n2x, n2y, s2)) => {
                let (ex, ey) = (hx + rx * (t2 + SKIN), hy + ry * (t2 + SKIN));
                out.pts.push((ex, ey));
                out.shapes.push(s2);
                out.normals.push((n2x, n2y));
                out.open_end = Some(false); // the scene's walls and the buildings are real colliders
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn town(save: &str) -> PreviewTown {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let read = |p: &str| std::fs::read_to_string(root.join(p)).unwrap();
        let gd = GameData::from_json_str(&read("web/app/src/data/gamedata.json")).unwrap();
        let town = Town::from_value(serde_json::from_str(&read(&format!("data/fixtures/save-2dec-{save}.json"))).unwrap()).unwrap();
        PreviewTown::new(&gd, &town)
    }

    #[test]
    fn red_and_white_launches() {
        // harvest_aim.py's 2 December fixture: x 16.93 at 20 degrees is red in this town
        let t = town("pre-harvest5");
        let r = t.preview(16.93, 20.0);
        assert!(r.red && r.pts.len() == 3 && r.open_end.is_none());
        let (a, b) = (r.pts[1], r.pts[2]);
        assert!((((b.0 - a.0).powi(2) + (b.1 - a.1).powi(2)).sqrt() - PREVIEW_RED_STUB).abs() < 1e-9);
        let w = t.preview(16.93, 90.0);
        assert!(!w.red && w.pts.len() == 3 && w.shapes.len() == w.normals.len());
        assert!(!t.cells.is_empty() && t.cells.windows(2).all(|c| c[0] < c[1]));
    }

    #[test]
    fn bounce_into_the_pit_is_open_ended() {
        // a ray started inside the BottomCollider ignores it: the line runs to the grid's edge, its end unknown
        let o = town("pre-harvest6").preview(19.5, 20.0);
        assert!(!o.red && o.pts.len() == 3 && o.shapes[1] == WALL);
        assert_eq!(o.open_end, Some(true));
        assert!((o.pts[2].1 + 1.5 * TILE).abs() < 1e-9, "{:?}", o.pts);
    }
}
