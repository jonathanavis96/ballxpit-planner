//! The game-data bundle (web/app/src/data/gamedata.json, written by tools/build_web_data.py), typed, with each
//! building type's roles (layout.roles), footprints per rotation and distinct rotations computed once at load.

use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use serde_json::Value;

pub type ResourceMap = IndexMap<String, f64>;

/// number | number[] (a constant or one value per stored level).
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(untagged)]
pub enum NumOrList {
    Num(f64),
    List(Vec<f64>),
}

impl NumOrList {
    /// economy.ts `at`: list -> v[min(i, len - 1)], number -> itself.
    pub fn at(&self, i: i64) -> Option<f64> {
        match self {
            NumOrList::Num(v) => Some(*v),
            NumOrList::List(l) => {
                if l.is_empty() {
                    return None;
                }
                let k = (i.min(l.len() as i64 - 1)).max(0) as usize;
                Some(l[k])
            }
        }
    }
    /// upgrades.ts `at`: list -> v[i] when 0 <= i < len, else None.
    pub fn at_exact(&self, i: i64) -> Option<f64> {
        match self {
            NumOrList::Num(v) => Some(*v),
            NumOrList::List(l) => {
                if i >= 0 && (i as usize) < l.len() {
                    Some(l[i as usize])
                } else {
                    None
                }
            }
        }
    }
    pub fn is_list(&self) -> bool {
        matches!(self, NumOrList::List(_))
    }
}

pub fn at(v: &Option<NumOrList>, i: i64) -> Option<f64> {
    v.as_ref().and_then(|x| x.at(i))
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(untagged)]
pub enum BoolOrList {
    Bool(bool),
    List(Vec<bool>),
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Level {
    pub params: IndexMap<String, String>,
    pub text: Vec<String>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct BuildingDefRaw {
    pub name: Option<String>,
    pub cat: Option<String>,
    pub in_game: Option<bool>,
    pub tile_size: Option<[i64; 2]>,
    pub inner_grid: Option<Vec<Vec<Value>>>,
    pub collider: Option<i64>,
    pub range: Option<NumOrList>,
    #[serde(default)]
    pub flags: Vec<String>,
    pub resource: Option<String>,
    pub workstation: Option<String>,
    pub fertilizer_tgt: Option<String>,
    pub stat_bonus: Option<String>,
    pub stat_scaling: Option<String>,
    #[serde(default)]
    pub ability_text: String,
    pub scaffold_bounces: Option<f64>,
    #[serde(default)]
    pub build_cost: ResourceMap,
    #[serde(default)]
    pub base_upgrade_cost: ResourceMap,
    pub upgrade_cost: Option<Vec<ResourceMap>>,
    pub can_upgrade: Option<BoolOrList>,
    pub upgrade_pts: Option<NumOrList>,
    pub max_per_town: Option<i64>,
    pub task_secs: Option<NumOrList>,
    pub capacity: Option<NumOrList>,
    pub bonus_amt: Option<NumOrList>,
    pub bounce_limit: Option<NumOrList>,
    pub upgrade_desc: Option<String>,
    pub houses_char: Option<String>,
    #[serde(default)]
    pub levels: Vec<Level>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HarvKind {
    Workstation,
    House,
}
impl HarvKind {
    pub fn as_str(self) -> &'static str {
        match self {
            HarvKind::Workstation => "workstation",
            HarvKind::House => "house",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Aura {
    House,
    Stat,
    Any,
    Scaffold,
}
impl Aura {
    pub fn as_str(self) -> &'static str {
        match self {
            Aura::House => "house",
            Aura::Stat => "stat",
            Aura::Any => "any",
            Aura::Scaffold => "scaffold",
        }
    }
}

/// layout.roles(t).
#[derive(Clone, Debug, Default)]
pub struct Roles {
    pub cat: Option<String>,
    /// Key "resource" present (resource tile); its value may be None.
    pub has_resource: bool,
    pub resource: Option<String>,
    pub harvest: Option<(String, HarvKind)>,
    /// Key "regrow" present; its value may be None.
    pub has_regrow: bool,
    pub regrow: Option<String>,
    pub aura: Option<Aura>,
    pub launch: bool,
    pub stat: bool,
}

impl Roles {
    pub fn to_json(&self) -> Value {
        let mut m = serde_json::Map::new();
        m.insert("cat".into(), self.cat.clone().map(Value::from).unwrap_or(Value::Null));
        m.insert("stat".into(), Value::Bool(self.stat));
        if self.has_resource {
            m.insert("resource".into(), self.resource.clone().map(Value::from).unwrap_or(Value::Null));
        }
        if let Some((r, k)) = &self.harvest {
            m.insert("harvest".into(), Value::from(vec![r.clone(), k.as_str().to_string()]));
        }
        if self.has_regrow {
            m.insert("regrow".into(), self.regrow.clone().map(Value::from).unwrap_or(Value::Null));
        }
        if let Some(a) = self.aura {
            m.insert("aura".into(), Value::from(a.as_str()));
        }
        if self.launch {
            m.insert("launch".into(), Value::Bool(true));
        }
        Value::Object(m)
    }
}

#[derive(Clone, Debug)]
pub struct Footprint {
    pub cells: Vec<(i64, i64)>,
    pub w: i64,
    pub h: i64,
}

#[derive(Clone, Debug)]
pub struct BuildingDef {
    pub raw: BuildingDefRaw,
    pub key: String,
    pub grid: Option<Vec<Vec<bool>>>,
    pub fp: [Footprint; 4],
    pub roles: Roles,
    pub distinct: Vec<i64>,
}

impl std::ops::Deref for BuildingDef {
    type Target = BuildingDefRaw;
    fn deref(&self) -> &BuildingDefRaw {
        &self.raw
    }
}

#[derive(Clone, Debug, Deserialize)]
pub struct CharacterDef {
    pub name: Option<String>,
    pub in_game: Option<bool>,
    pub house: Option<String>,
    pub dlc: Option<i64>,
    pub harvest_upgrade_levels: Option<Vec<i64>>,
    /// XP from each stored level to the next (index = stored level; the game's CharInfo table).
    #[serde(default)]
    pub xp_to_next: Option<Vec<f64>>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Rules {
    pub tile: f64,
    pub chunk: [i64; 2],
    pub chunks: [i64; 2],
    pub house_ability_levels: Vec<i64>,
    pub max_char_level: i64,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Enums {
    pub building_type: Vec<String>,
    pub char_type: Vec<String>,
    pub level_type: Vec<String>,
    pub resources: Vec<String>,
    pub harvest_upgrade: Vec<String>,
    pub building_cat: Vec<String>,
    pub stat: Vec<String>,
    pub building_state: Vec<String>,
    pub char_state: Vec<String>,
    #[serde(default)]
    pub base_tile: Vec<String>,
}

#[derive(Debug, Deserialize)]
struct GameDataRaw {
    game: String,
    game_version: String,
    #[serde(default)]
    generated_by: String,
    #[serde(default)]
    notes: String,
    rules: Rules,
    enums: Enums,
    buildings: IndexMap<String, BuildingDefRaw>,
    characters: IndexMap<String, CharacterDef>,
    #[serde(default)]
    harvest_upgrades: IndexMap<String, Value>,
}

#[derive(Debug)]
pub struct GameData {
    pub game: String,
    pub game_version: String,
    pub generated_by: String,
    pub notes: String,
    pub rules: Rules,
    pub enums: Enums,
    pub buildings: IndexMap<String, BuildingDef>,
    pub characters: IndexMap<String, CharacterDef>,
    pub harvest_upgrades: IndexMap<String, Value>,
}

/// decode_save.footprint_cells: local occupied cells, bottom-left origin, y up, rotated clockwise; sorted.
pub fn footprint_cells(grid: Option<&Vec<Vec<bool>>>, w0: i64, h0: i64, rot: i64) -> Vec<(i64, i64)> {
    let mut cells: Vec<(i64, i64)> = Vec::new();
    match grid {
        Some(g) if !g.is_empty() => {
            for x in 0..w0 {
                for y in 0..h0 {
                    let on = g.get(x as usize).and_then(|c| c.get(y as usize)).copied().unwrap_or(false);
                    if on {
                        cells.push((x, h0 - 1 - y));
                    }
                }
            }
        }
        _ => {
            for x in 0..w0 {
                for y in 0..h0 {
                    cells.push((x, y));
                }
            }
        }
    }
    let (mut w, mut h) = (w0, h0);
    let r = rot.rem_euclid(4);
    for _ in 0..r {
        let ww = w;
        cells = cells.into_iter().map(|(x, y)| (y, ww - 1 - x)).collect();
        std::mem::swap(&mut w, &mut h);
    }
    cells.sort();
    cells
}

fn truthy_json(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|x| x != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

const NOUNS: [(&str, &str); 4] =
    [("wheat field", "kWheat"), ("forest", "kWood"), ("boulder", "kStone"), ("crystal monolith", "kGem")];

/// /harvest [^\n]*from (adjacent|nearby)/
fn harvest_from(txt: &str) -> bool {
    let mut start = 0;
    while let Some(p) = txt[start..].find("harvest ") {
        let i = start + p + "harvest ".len();
        let end = txt[i..].find('\n').map(|q| i + q).unwrap_or(txt.len());
        let seg = &txt[i..end];
        if seg.contains("from adjacent") || seg.contains("from nearby") {
            return true;
        }
        start = start + p + 1;
    }
    false
}

/// /nearby (wheat field|forest|boulder|crystal monolith)s? regrow/ -> the resource of the first match.
fn regrow_noun(txt: &str) -> Option<&'static str> {
    let mut start = 0;
    while let Some(p) = txt[start..].find("nearby ") {
        let i = start + p + "nearby ".len();
        let rest = &txt[i..];
        for (noun, res) in NOUNS {
            if let Some(r2) = rest.strip_prefix(noun) {
                if r2.starts_with("s regrow") || r2.starts_with(" regrow") {
                    return Some(res);
                }
            }
        }
        start = start + p + 1;
    }
    None
}

impl GameData {
    pub fn from_json_str(s: &str) -> Result<GameData, String> {
        let v: Value = serde_json::from_str(s).map_err(|e| e.to_string())?;
        Self::from_value(v)
    }

    pub fn from_value(v: Value) -> Result<GameData, String> {
        if !v.is_object() || v.get("buildings").is_none() || v.get("enums").is_none() {
            return Err("not a BALL x PIT game-data bundle (web/app/src/data/gamedata.json)".into());
        }
        let raw: GameDataRaw = serde_json::from_value(v).map_err(|e| format!("game data: {}", e))?;
        let mut buildings = IndexMap::new();
        for (k, b) in raw.buildings.iter() {
            let grid = b.inner_grid.as_ref().map(|g| g.iter().map(|col| col.iter().map(truthy_json).collect()).collect());
            let [w0, h0] = b.tile_size.unwrap_or([1, 1]);
            let fp: [Footprint; 4] = std::array::from_fn(|r| {
                let cells = footprint_cells(grid.as_ref(), w0, h0, r as i64);
                if r % 2 == 1 {
                    Footprint { cells, w: h0, h: w0 }
                } else {
                    Footprint { cells, w: w0, h: h0 }
                }
            });
            let mut distinct = Vec::new();
            let mut seen: Vec<&Vec<(i64, i64)>> = Vec::new();
            for r in 0..4 {
                if !seen.contains(&&fp[r].cells) {
                    seen.push(&fp[r].cells);
                    distinct.push(r as i64);
                }
            }
            buildings.insert(
                k.clone(),
                BuildingDef { raw: b.clone(), key: k.clone(), grid, fp, roles: Roles::default(), distinct },
            );
        }
        // roles need other types' resources (fertilizer targets)
        let keys: Vec<String> = buildings.keys().cloned().collect();
        for k in keys {
            let r = compute_roles(&buildings, &k);
            buildings.get_mut(&k).unwrap().roles = r;
        }
        Ok(GameData {
            game: raw.game,
            game_version: raw.game_version,
            generated_by: raw.generated_by,
            notes: raw.notes,
            rules: raw.rules,
            enums: raw.enums,
            buildings,
            characters: raw.characters,
            harvest_upgrades: raw.harvest_upgrades,
        })
    }

    #[inline]
    pub fn def(&self, t: &str) -> &BuildingDef {
        self.buildings.get(t).unwrap_or_else(|| panic!("unknown building type {}", t))
    }
    #[inline]
    pub fn bdef(&self, t: &str) -> Option<&BuildingDef> {
        self.buildings.get(t)
    }
    #[inline]
    pub fn tix(&self, t: &str) -> Option<usize> {
        self.buildings.get_index_of(t)
    }
    #[inline]
    pub fn def_ix(&self, i: usize) -> &BuildingDef {
        &self.buildings[i]
    }
    pub fn roles(&self, t: &str) -> &Roles {
        &self.def(t).roles
    }
    pub fn footprint(&self, t: &str, rot: i64) -> &Footprint {
        &self.def(t).fp[rot.rem_euclid(4) as usize]
    }
    pub fn name_of(&self, t: &str) -> String {
        self.bdef(t).and_then(|d| d.name.clone()).unwrap_or_else(|| t.to_string())
    }
}

fn compute_roles(all: &IndexMap<String, BuildingDef>, t: &str) -> Roles {
    let rec = &all[t];
    let flags = &rec.flags;
    let txt = rec.ability_text.to_lowercase();
    let mut r = Roles { cat: rec.cat.clone(), ..Default::default() };
    if flags.iter().any(|f| f == "IsResource") {
        r.has_resource = true;
        r.resource = rec.resource.clone();
    }
    let ws = rec.workstation.clone().filter(|s| !s.is_empty());
    match ws {
        Some(w) if flags.iter().any(|f| f == "IsIdleHarvester") => r.harvest = Some((w, HarvKind::Workstation)),
        Some(w) if rec.cat.as_deref() == Some("kHousing") && harvest_from(&txt) => r.harvest = Some((w, HarvKind::House)),
        _ => {}
    }
    if let Some(res) = regrow_noun(&txt) {
        r.has_regrow = true;
        r.regrow = Some(res.to_string());
    }
    if flags.iter().any(|f| f == "IsFertilizer") {
        if let Some(ft) = rec.fertilizer_tgt.as_ref().filter(|s| !s.is_empty()) {
            r.has_regrow = true;
            r.regrow = all.get(ft).and_then(|d| d.resource.clone());
        }
    }
    if txt.contains("residents of nearby houses") {
        r.aura = Some(Aura::House);
    } else if txt.contains("nearby stat bonus buildings") {
        r.aura = Some(Aura::Stat);
    } else if txt.contains("for each nearby building") {
        r.aura = Some(Aura::Any);
    } else if txt.contains("nearby scaffolds") {
        r.aura = Some(Aura::Scaffold);
    }
    if txt.contains("workers that bounce on this building") || txt.contains("harvest clock") {
        r.launch = true;
    }
    r.stat = rec.stat_bonus.as_deref().map(|s| !s.is_empty()).unwrap_or(false)
        || rec.stat_scaling.as_deref().map(|s| !s.is_empty()).unwrap_or(false);
    r
}
