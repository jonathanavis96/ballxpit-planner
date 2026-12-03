//! Sirenix Odin binary reader (tools/odin.py, web/engine/src/odin.ts): the same plain tree.
//!   reference/struct node -> object with "$type", "$id" (reference nodes), named children, unnamed children in
//!                            "$items", an inner array -> "$array"
//!   array                 -> array (2-D with "ranks" -> rows); primitive array -> numbers by the owner's type name
//!   internal reference    -> {"$ref": id}; external -> {"$extref"} / {"$extguid"} / {"$extstr"}
//! With `record_offsets`, each node keeps the file offset and entry type of its named fixed-size values.

use std::collections::HashMap;

#[derive(Clone, Debug, PartialEq)]
pub enum OV {
    Null,
    Bool(bool),
    Int(i64),
    UInt(u64),
    Float(f64),
    Str(String),
    Node(Box<Node>),
    Arr(Vec<OV>),
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Node {
    /// Fields in insertion order (a repeated name keeps its first position and takes the last value).
    pub fields: Vec<(String, OV)>,
    pub offsets: Option<HashMap<String, (usize, u8)>>,
    /// With `record_offsets`: offset and entry type of each unnamed fixed-size value by its index in "$items"
    /// (save_layout.py "$ioff"), e.g. the x and y of a UnityEngine.Vector2.
    pub item_offsets: Option<HashMap<usize, (usize, u8)>>,
}

impl Node {
    pub fn get(&self, k: &str) -> Option<&OV> {
        self.fields.iter().find(|(n, _)| n == k).map(|(_, v)| v)
    }
    pub fn has(&self, k: &str) -> bool {
        self.fields.iter().any(|(n, _)| n == k)
    }
    pub fn set(&mut self, k: &str, v: OV) {
        if let Some(e) = self.fields.iter_mut().find(|(n, _)| n == k) {
            e.1 = v;
        } else {
            self.fields.push((k.to_string(), v));
        }
    }
    pub fn offset(&self, k: &str) -> Option<(usize, u8)> {
        self.offsets.as_ref().and_then(|m| m.get(k).copied())
    }
    pub fn item_offset(&self, i: usize) -> Option<(usize, u8)> {
        self.item_offsets.as_ref().and_then(|m| m.get(&i).copied())
    }
}

impl OV {
    pub fn node(&self) -> Option<&Node> {
        if let OV::Node(n) = self {
            Some(n)
        } else {
            None
        }
    }
    pub fn get(&self, k: &str) -> Option<&OV> {
        self.node().and_then(|n| n.get(k))
    }
    pub fn as_f64(&self) -> Option<f64> {
        match self {
            OV::Int(i) => Some(*i as f64),
            OV::UInt(u) => Some(*u as f64),
            OV::Float(f) => Some(*f),
            OV::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
            _ => None,
        }
    }
    pub fn as_i64(&self) -> Option<i64> {
        match self {
            OV::Int(i) => Some(*i),
            OV::UInt(u) => Some(*u as i64),
            OV::Float(f) if f.fract() == 0.0 => Some(*f as i64),
            OV::Bool(b) => Some(*b as i64),
            _ => None,
        }
    }
    pub fn is_dict(&self) -> bool {
        matches!(self, OV::Node(_))
    }
    /// Python `arr(x)`: a node's "$array", else the value itself.
    pub fn arr(&self) -> &OV {
        if let OV::Node(n) = self {
            if let Some(a) = n.get("$array") {
                return a;
            }
        }
        self
    }
    pub fn as_list(&self) -> Option<&Vec<OV>> {
        if let OV::Arr(a) = self {
            Some(a)
        } else {
            None
        }
    }
    /// Python truthiness.
    pub fn truthy(&self) -> bool {
        match self {
            OV::Null => false,
            OV::Bool(b) => *b,
            OV::Int(i) => *i != 0,
            OV::UInt(u) => *u != 0,
            OV::Float(f) => *f != 0.0,
            OV::Str(s) => !s.is_empty(),
            OV::Node(n) => !n.fields.is_empty(),
            OV::Arr(a) => !a.is_empty(),
        }
    }

    /// The tree as JSON (what odin.py's tree serialises to).
    pub fn to_json(&self) -> serde_json::Value {
        use serde_json::Value;
        match self {
            OV::Null => Value::Null,
            OV::Bool(b) => Value::Bool(*b),
            OV::Int(i) => Value::from(*i),
            OV::UInt(u) => Value::from(*u),
            OV::Float(f) => Value::from(*f),
            OV::Str(s) => Value::from(s.clone()),
            OV::Arr(a) => Value::Array(a.iter().map(|x| x.to_json()).collect()),
            OV::Node(n) => {
                let mut m = serde_json::Map::new();
                for (k, v) in &n.fields {
                    m.insert(k.clone(), v.to_json());
                }
                Value::Object(m)
            }
        }
    }
}

#[derive(Debug, Clone)]
pub struct OdinError(pub String);
impl std::fmt::Display for OdinError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

fn entry_name(t: u8) -> &'static str {
    const N: [&str; 52] = [
        "None", "NamedStartOfReferenceNode", "UnnamedStartOfReferenceNode", "NamedStartOfStructNode",
        "UnnamedStartOfStructNode", "EndOfNode", "StartOfArray", "EndOfArray", "PrimitiveArray",
        "NamedInternalReference", "UnnamedInternalReference", "NamedExternalReferenceByIndex",
        "UnnamedExternalReferenceByIndex", "NamedExternalReferenceByGuid", "UnnamedExternalReferenceByGuid",
        "NamedSByte", "UnnamedSByte", "NamedByte", "UnnamedByte", "NamedShort", "UnnamedShort", "NamedUShort",
        "UnnamedUShort", "NamedInt", "UnnamedInt", "NamedUInt", "UnnamedUInt", "NamedLong", "UnnamedLong",
        "NamedULong", "UnnamedULong", "NamedFloat", "UnnamedFloat", "NamedDouble", "UnnamedDouble", "NamedDecimal",
        "UnnamedDecimal", "NamedChar", "UnnamedChar", "NamedString", "UnnamedString", "NamedGuid", "UnnamedGuid",
        "NamedBoolean", "UnnamedBoolean", "NamedNull", "UnnamedNull", "TypeName", "TypeID", "EndOfStream",
        "NamedExternalReferenceByString", "UnnamedExternalReferenceByString",
    ];
    N.get(t as usize).copied().filter(|_| t != 0).unwrap_or("None")
}

/// Named scalar entry -> byte size (save_layout.py SCALAR_SIZE).
pub fn scalar_size(t: u8) -> Option<usize> {
    match t {
        15 | 17 | 43 => Some(1),
        19 | 21 => Some(2),
        23 | 25 | 31 => Some(4),
        27 | 29 | 33 => Some(8),
        _ => None,
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Prim {
    I8,
    U8,
    I16,
    U16,
    I32,
    U32,
    I64,
    U64,
    F32,
    F64,
    Bool,
}
impl Prim {
    fn size(self) -> usize {
        match self {
            Prim::I8 | Prim::U8 | Prim::Bool => 1,
            Prim::I16 | Prim::U16 => 2,
            Prim::I32 | Prim::U32 | Prim::F32 => 4,
            Prim::I64 | Prim::U64 | Prim::F64 => 8,
        }
    }
}
fn prim_fmt(s: &str) -> Option<Prim> {
    Some(match s {
        "System.Int32" => Prim::I32,
        "System.UInt32" => Prim::U32,
        "System.Int16" => Prim::I16,
        "System.UInt16" => Prim::U16,
        "System.Int64" => Prim::I64,
        "System.UInt64" => Prim::U64,
        "System.Single" => Prim::F32,
        "System.Double" => Prim::F64,
        "System.Byte" => Prim::U8,
        "System.SByte" => Prim::I8,
        "System.Boolean" => Prim::Bool,
        "System.Char" => Prim::U16,
        _ => return None,
    })
}
fn size_fmt(n: usize) -> Option<Prim> {
    match n {
        1 => Some(Prim::U8),
        2 => Some(Prim::I16),
        4 => Some(Prim::I32),
        8 => Some(Prim::I64),
        _ => None,
    }
}

fn read_prim(d: &[u8], p: usize, k: Prim) -> OV {
    let b = |n: usize| -> &[u8] { &d[p..p + n] };
    match k {
        Prim::I8 => OV::Int(d[p] as i8 as i64),
        Prim::U8 => OV::Int(d[p] as i64),
        Prim::I16 => OV::Int(i16::from_le_bytes(b(2).try_into().unwrap()) as i64),
        Prim::U16 => OV::Int(u16::from_le_bytes(b(2).try_into().unwrap()) as i64),
        Prim::I32 => OV::Int(i32::from_le_bytes(b(4).try_into().unwrap()) as i64),
        Prim::U32 => OV::Int(u32::from_le_bytes(b(4).try_into().unwrap()) as i64),
        Prim::I64 => OV::Int(i64::from_le_bytes(b(8).try_into().unwrap())),
        Prim::U64 => OV::UInt(u64::from_le_bytes(b(8).try_into().unwrap())),
        Prim::F32 => OV::Float(f32::from_le_bytes(b(4).try_into().unwrap()) as f64),
        Prim::F64 => OV::Float(f64::from_le_bytes(b(8).try_into().unwrap())),
        Prim::Bool => OV::Bool(d[p] != 0),
    }
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{:02x}", x)).collect()
}

enum Val {
    V(OV),
    Prim { n: usize, size: usize, start: usize },
}

pub struct OdinReader<'a> {
    d: &'a [u8],
    pub p: usize,
    types: HashMap<i32, String>,
    record_offsets: bool,
}

type R<T> = Result<T, OdinError>;

impl<'a> OdinReader<'a> {
    pub fn new(d: &'a [u8], record_offsets: bool) -> Self {
        OdinReader { d, p: 0, types: HashMap::new(), record_offsets }
    }
    fn need(&self, n: usize) -> R<()> {
        if self.p + n > self.d.len() {
            Err(OdinError(format!("unexpected end of data at {}", self.p)))
        } else {
            Ok(())
        }
    }
    fn u8(&mut self) -> R<u8> {
        self.need(1)?;
        let v = self.d[self.p];
        self.p += 1;
        Ok(v)
    }
    fn i32(&mut self) -> R<i32> {
        self.need(4)?;
        let v = i32::from_le_bytes(self.d[self.p..self.p + 4].try_into().unwrap());
        self.p += 4;
        Ok(v)
    }
    fn scalar(&mut self, k: Prim) -> R<OV> {
        self.need(k.size())?;
        let p = self.p;
        self.p += k.size();
        Ok(read_prim(self.d, p, k))
    }
    /// Like a Python slice: short at the end of the data.
    fn bytes(&mut self, n: usize) -> &'a [u8] {
        let s = self.p.min(self.d.len());
        let e = (self.p + n).min(self.d.len());
        self.p += n;
        &self.d[s..e]
    }
    fn string(&mut self) -> R<String> {
        let flag = self.u8()?;
        let n = self.i32()?;
        if n < 0 {
            return Err(OdinError(format!("negative string length at {}", self.p - 4)));
        }
        if flag == 0 {
            let b = self.bytes(n as usize);
            return Ok(b.iter().map(|&c| c as char).collect());
        }
        let b = self.bytes(2 * n as usize);
        if b.len() % 2 == 1 {
            return Err(OdinError("truncated UTF-16 string".into()));
        }
        let codes: Vec<u16> = b.chunks(2).map(|c| c[0] as u16 | ((c[1] as u16) << 8)).collect();
        Ok(String::from_utf16_lossy(&codes))
    }
    fn type_entry(&mut self) -> R<Option<String>> {
        let t = self.u8()?;
        match t {
            46 => Ok(None),
            48 => {
                let id = self.i32()?;
                Ok(self.types.get(&id).cloned())
            }
            47 => {
                let tid = self.i32()?;
                let name = self.string()?;
                self.types.insert(tid, name.clone());
                Ok(Some(name))
            }
            _ => Err(OdinError(format!("bad type entry {} at {}", t, self.p - 1))),
        }
    }

    fn read_value(&mut self, t: u8) -> R<(Option<String>, Val)> {
        let named = if t <= 46 { t % 2 == 1 } else { t == 50 };
        if (1..=4).contains(&t) {
            let name = if t == 1 || t == 3 { Some(self.string()?) } else { None };
            let typ = self.type_entry()?;
            let mut node = Node::default();
            node.fields.push(("$type".into(), typ.map(OV::Str).unwrap_or(OV::Null)));
            if t == 1 || t == 2 {
                let id = self.i32()?;
                node.fields.push(("$id".into(), OV::Int(id as i64)));
            }
            self.read_node_body(&mut node)?;
            return Ok((name, Val::V(OV::Node(Box::new(node)))));
        }
        if t == 6 {
            return Ok((None, Val::V(self.read_array_body()?)));
        }
        if t == 8 {
            let n = self.i32()?;
            let size = self.i32()?;
            let start = self.p;
            if n < 0 || size < 0 {
                return Err(OdinError(format!("bad primitive array at {}", start)));
            }
            self.p += n as usize * size as usize;
            return Ok((None, Val::Prim { n: n as usize, size: size as usize, start }));
        }
        if t == 50 || t == 51 {
            let name = if t == 50 { Some(self.string()?) } else { None };
            let s = self.string()?;
            let mut node = Node::default();
            node.fields.push(("$extstr".into(), OV::Str(s)));
            return Ok((name, Val::V(OV::Node(Box::new(node)))));
        }
        if !(1..=46).contains(&t) {
            return Err(OdinError(format!("unknown entry {} ({}) at {}", t, entry_name(t), self.p - 1)));
        }
        let name = if named { Some(self.string()?) } else { None };
        let base = if named { t } else { t - 1 };
        let one = |k: &str, v: OV| {
            let mut node = Node::default();
            node.fields.push((k.to_string(), v));
            OV::Node(Box::new(node))
        };
        let v = match base {
            15 => self.scalar(Prim::I8)?,
            17 => self.scalar(Prim::U8)?,
            19 => self.scalar(Prim::I16)?,
            21 => self.scalar(Prim::U16)?,
            23 => self.scalar(Prim::I32)?,
            25 => self.scalar(Prim::U32)?,
            27 => self.scalar(Prim::I64)?,
            29 => self.scalar(Prim::U64)?,
            31 => self.scalar(Prim::F32)?,
            33 => self.scalar(Prim::F64)?,
            9 => one("$ref", OV::Int(self.i32()? as i64)),
            11 => one("$extref", OV::Int(self.i32()? as i64)),
            13 => {
                self.need(16)?;
                one("$extguid", OV::Str(hex(self.bytes(16))))
            }
            35 => {
                self.need(16)?;
                one("$decimal", OV::Str(hex(self.bytes(16))))
            }
            37 => {
                let c = self.scalar(Prim::U16)?.as_i64().unwrap() as u32;
                OV::Str(char::from_u32(c).map(|c| c.to_string()).unwrap_or_else(|| "\u{fffd}".into()))
            }
            39 => OV::Str(self.string()?),
            41 => {
                self.need(16)?;
                one("$guid", OV::Str(hex(self.bytes(16))))
            }
            43 => OV::Bool(self.u8()? != 0),
            45 => OV::Null,
            _ => return Err(OdinError(format!("unknown entry {} ({}) at {}", t, entry_name(t), self.p - 1))),
        };
        Ok((name, Val::V(v)))
    }

    fn read_node_body(&mut self, node: &mut Node) -> R<()> {
        loop {
            let t = self.u8()?;
            if t == 5 {
                return Ok(());
            }
            if t == 49 {
                return Err(OdinError("EndOfStream inside node".into()));
            }
            let (name, val) = self.read_value(t)?;
            if self.record_offsets {
                if let (Some(nm), Some(sz)) = (&name, scalar_size(t)) {
                    node.offsets.get_or_insert_with(HashMap::new).insert(nm.clone(), (self.p - sz, t));
                }
                if name.is_none() && t > 0 && t <= 44 && t % 2 == 0 {
                    if let Some(sz) = scalar_size(t - 1) {
                        let i = match node.get("$items") {
                            Some(OV::Arr(a)) => a.len(),
                            _ => 0,
                        };
                        node.item_offsets.get_or_insert_with(HashMap::new).insert(i, (self.p - sz, t));
                    }
                }
            }
            match val {
                Val::Prim { n, size, start } => {
                    let typ = match node.get("$type") {
                        Some(OV::Str(s)) => Some(s.clone()),
                        _ => None,
                    };
                    let v = self.decode_prim(typ.as_deref(), n, size, start)?;
                    node.set("$array", v);
                }
                Val::V(v) => {
                    if t == 6 {
                        node.set("$array", v);
                    } else if let Some(nm) = name {
                        node.set(&nm, v);
                    } else {
                        match node.fields.iter_mut().find(|(k, _)| k == "$items") {
                            Some((_, OV::Arr(a))) => a.push(v),
                            _ => node.set("$items", OV::Arr(vec![v])),
                        }
                    }
                }
            }
        }
    }

    fn decode_prim(&self, typ: Option<&str>, n: usize, size: usize, start: usize) -> R<OV> {
        let mut el = typ.unwrap_or("").split(',').next().unwrap_or("").trim().to_string();
        if el.ends_with("[]") {
            el.truncate(el.len() - 2);
        }
        let mut kind = prim_fmt(&el);
        if kind.map(|k| k.size() != size).unwrap_or(true) {
            kind = size_fmt(size);
            if kind.is_none() {
                let e = (start + n * size).min(self.d.len());
                let s = start.min(self.d.len());
                let mut node = Node::default();
                node.fields.push(("$raw".into(), OV::Str(hex(&self.d[s..e]))));
                node.fields.push(("n".into(), OV::Int(n as i64)));
                node.fields.push(("size".into(), OV::Int(size as i64)));
                return Ok(OV::Node(Box::new(node)));
            }
        }
        let kind = kind.unwrap();
        if start + n * size > self.d.len() {
            return Err(OdinError(format!("truncated primitive array at {}", start)));
        }
        Ok(OV::Arr((0..n).map(|i| read_prim(self.d, start + i * size, kind)).collect()))
    }

    fn read_array_body(&mut self) -> R<OV> {
        self.need(8)?;
        self.p += 8;
        let mut out = Vec::new();
        let mut ranks: Option<Vec<i64>> = None;
        loop {
            let t = self.u8()?;
            if t == 7 {
                break;
            }
            let (name, val) = self.read_value(t)?;
            let v = match val {
                Val::Prim { n, size, start } => self.decode_prim(None, n, size, start)?,
                Val::V(v) => v,
            };
            if name.as_deref() == Some("ranks") {
                let s = match &v {
                    OV::Str(s) => s.clone(),
                    other => format!("{:?}", other),
                };
                ranks = Some(s.split('|').map(|x| x.trim().parse::<i64>().unwrap_or(0)).collect());
                continue;
            }
            out.push(v);
        }
        if let Some(r) = ranks {
            if r.len() == 2 {
                let w = r[1].max(0) as usize;
                let mut rows = Vec::new();
                for i in 0..r[0].max(0) as usize {
                    let s = (i * w).min(out.len());
                    let e = ((i + 1) * w).min(out.len());
                    rows.push(OV::Arr(out[s..e].to_vec()));
                }
                return Ok(OV::Arr(rows));
            }
        }
        Ok(OV::Arr(out))
    }

    pub fn read_root(&mut self) -> R<OV> {
        let t = self.u8()?;
        let (_, v) = self.read_value(t)?;
        match v {
            Val::Prim { n, size, start } => self.decode_prim(None, n, size, start),
            Val::V(v) => Ok(v),
        }
    }
}

/// Parse a whole save into the plain tree (odin.load).
pub fn parse_odin(data: &[u8], record_offsets: bool) -> Result<OV, OdinError> {
    OdinReader::new(data, record_offsets).read_root()
}
