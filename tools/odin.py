"""Minimal reader for Sirenix Odin Serializer *binary* format (as used by BALL x PIT saves).

Produces a plain Python tree:
  reference/struct node -> dict with "$type" (type name or None), "$id" (reference id, ref nodes only),
                           named children by name, unnamed children appended to "$items",
                           an inner array -> "$array"
  array -> list
  primitive array -> list of numbers (decoded from the owning node's type name)
  internal reference -> {"$ref": id}
"""
import struct

ENTRY = {
    1: "NamedStartOfReferenceNode", 2: "UnnamedStartOfReferenceNode",
    3: "NamedStartOfStructNode", 4: "UnnamedStartOfStructNode",
    5: "EndOfNode", 6: "StartOfArray", 7: "EndOfArray", 8: "PrimitiveArray",
    9: "NamedInternalReference", 10: "UnnamedInternalReference",
    11: "NamedExternalReferenceByIndex", 12: "UnnamedExternalReferenceByIndex",
    13: "NamedExternalReferenceByGuid", 14: "UnnamedExternalReferenceByGuid",
    15: "NamedSByte", 16: "UnnamedSByte", 17: "NamedByte", 18: "UnnamedByte",
    19: "NamedShort", 20: "UnnamedShort", 21: "NamedUShort", 22: "UnnamedUShort",
    23: "NamedInt", 24: "UnnamedInt", 25: "NamedUInt", 26: "UnnamedUInt",
    27: "NamedLong", 28: "UnnamedLong", 29: "NamedULong", 30: "UnnamedULong",
    31: "NamedFloat", 32: "UnnamedFloat", 33: "NamedDouble", 34: "UnnamedDouble",
    35: "NamedDecimal", 36: "UnnamedDecimal", 37: "NamedChar", 38: "UnnamedChar",
    39: "NamedString", 40: "UnnamedString", 41: "NamedGuid", 42: "UnnamedGuid",
    43: "NamedBoolean", 44: "UnnamedBoolean", 45: "NamedNull", 46: "UnnamedNull",
    47: "TypeName", 48: "TypeID", 49: "EndOfStream",
    50: "NamedExternalReferenceByString", 51: "UnnamedExternalReferenceByString",
}

SCALAR = {  # entry id (named form) -> struct fmt
    15: "<b", 17: "<B", 19: "<h", 21: "<H", 23: "<i", 25: "<I", 27: "<q", 29: "<Q",
    31: "<f", 33: "<d",
}

PRIM_FMT = {  # element type -> struct char
    "System.Int32": "i", "System.UInt32": "I", "System.Int16": "h", "System.UInt16": "H",
    "System.Int64": "q", "System.UInt64": "Q", "System.Single": "f", "System.Double": "d",
    "System.Byte": "B", "System.SByte": "b", "System.Boolean": "?", "System.Char": "H",
}


class OdinReader:
    def __init__(self, data: bytes):
        self.d = data
        self.p = 0
        self.types = {}

    def u8(self):
        v = self.d[self.p]
        self.p += 1
        return v

    def unpack(self, fmt):
        v = struct.unpack_from(fmt, self.d, self.p)[0]
        self.p += struct.calcsize(fmt)
        return v

    def string(self):
        flag = self.u8()
        n = self.unpack("<i")
        if flag == 0:
            s = self.d[self.p:self.p + n].decode("latin-1")
            self.p += n
        else:
            s = self.d[self.p:self.p + 2 * n].decode("utf-16-le")
            self.p += 2 * n
        return s

    def type_entry(self):
        t = self.u8()
        if t == 46:  # UnnamedNull
            return None
        if t == 48:
            return self.types.get(self.unpack("<i"))
        if t == 47:
            tid = self.unpack("<i")
            name = self.string()
            self.types[tid] = name
            return name
        raise ValueError(f"bad type entry {t} at {self.p - 1}")

    def read_value(self, t):
        """Read one entry whose type byte t was already consumed. Returns (name, value, kind)."""
        named = t % 2 == 1 if t <= 46 else t == 50
        if t in (1, 2, 3, 4):
            name = self.string() if t in (1, 3) else None
            typ = self.type_entry()
            node = {"$type": typ}
            if t in (1, 2):
                node["$id"] = self.unpack("<i")
            self.read_node_body(node)
            return name, node
        if t == 6:
            return None, self.read_array_body()
        if t == 8:
            n = self.unpack("<i")
            size = self.unpack("<i")
            raw = self.d[self.p:self.p + n * size]
            self.p += n * size
            return None, ("$prim", n, size, raw)
        name = self.string() if named else None
        base = t if named else t - 1
        if base in SCALAR:
            return name, self.unpack(SCALAR[base])
        if base in (9, 11):
            return name, {"$ref" if base == 9 else "$extref": self.unpack("<i")}
        if base == 13:
            g = self.d[self.p:self.p + 16]
            self.p += 16
            return name, {"$extguid": g.hex()}
        if base == 35:
            g = self.d[self.p:self.p + 16]
            self.p += 16
            return name, {"$decimal": g.hex()}
        if base == 37:
            return name, chr(self.unpack("<H"))
        if base == 39:
            return name, self.string()
        if base == 41:
            g = self.d[self.p:self.p + 16]
            self.p += 16
            return name, {"$guid": g.hex()}
        if base == 43:
            return name, bool(self.u8())
        if base == 45:
            return name, None
        if t in (50, 51):
            name = self.string() if t == 50 else None
            return name, {"$extstr": self.string()}
        raise ValueError(f"unknown entry {t} ({ENTRY.get(t)}) at {self.p - 1}")

    def read_node_body(self, node):
        while True:
            t = self.u8()
            if t == 5:
                return
            if t == 49:
                raise ValueError("EndOfStream inside node")
            name, val = self.read_value(t)
            if isinstance(val, tuple) and val and val[0] == "$prim":
                val = self.decode_prim(node.get("$type"), val)
                node["$array"] = val
            elif t == 6:
                node["$array"] = val
            elif name is None:
                node.setdefault("$items", []).append(val)
            else:
                node[name] = val

    def decode_prim(self, typ, val):
        _, n, size, raw = val
        el = (typ or "").split(",")[0].strip()
        el = el[:-2] if el.endswith("[]") else el
        fmt = PRIM_FMT.get(el)
        if fmt is None or struct.calcsize(fmt) != size:
            fmt = {1: "B", 2: "h", 4: "i", 8: "q"}.get(size)
            if fmt is None:
                return {"$raw": raw.hex(), "n": n, "size": size}
        return list(struct.unpack("<" + fmt * n, raw))

    def read_array_body(self):
        self.unpack("<q")  # declared length
        out, ranks = [], None
        while True:
            t = self.u8()
            if t == 7:
                break
            name, val = self.read_value(t)
            if isinstance(val, tuple) and val and val[0] == "$prim":
                val = self.decode_prim(None, val)
            if name == "ranks":  # multi-dimensional array: "3|3"
                ranks = [int(x) for x in val.split("|")]
                continue
            out.append(val)
        if ranks and len(ranks) == 2:
            w = ranks[1]
            return [out[i * w:(i + 1) * w] for i in range(ranks[0])]
        return out

    def read_root(self):
        t = self.u8()
        name, val = self.read_value(t)
        return val


    def read_root_fields(self):
        """SerializedBytes of an Odin Serialized* Unity object: a flat run of named entries."""
        out = {}
        while self.p < len(self.d):
            t = self.u8()
            if t == 49:
                break
            name, val = self.read_value(t)
            if isinstance(val, tuple) and val and val[0] == "$prim":
                val = self.decode_prim(None, val)
            out[name] = val
        return out


def load(path):
    with open(path, "rb") as f:
        return OdinReader(f.read()).read_root()
