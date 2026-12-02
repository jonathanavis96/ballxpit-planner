import os

import dnfile
import sys
import json


def serstr(b, i):
    n = b[i]
    i += 1
    if n == 0xFF:
        return None, i
    if n & 0x80:
        n = ((n & 0x3F) << 8) | b[i]
        i += 1
    return b[i : i + n].decode(), i + n


# Cpp2IL output (git-ignored): data/raw/cpp2il under this repository, or $BALLXPIT_CPP2IL
CPP2IL = os.environ.get("BALLXPIT_CPP2IL") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "raw", "cpp2il")


def parse(asm):
    pe = dnfile.dnPE(os.path.join(CPP2IL, "dll_addr", asm + ".dll"))
    md = pe.net.mdtables
    # method -> type
    tds = md.TypeDef.rows
    meth_owner = {}
    for ti, t in enumerate(tds):
        t.MethodList[0].row_index if t.MethodList else None
        for m in t.MethodList:
            meth_owner[m.row_index] = t
    out = {}
    for r in md.CustomAttribute.rows:
        par = r.Parent
        if par.table is None or par.table.name != "MethodDef":
            continue
        ctor = r.Type.row
        try:
            ctor.Class.row.TypeName if hasattr(ctor, "Class") else ctor.Name
        except Exception:
            pass
        b = (
            bytes(r.Value.value)
            if hasattr(r.Value, "value")
            else bytes(r.Value.raw_data)
        )
        if b"RVA" not in b:
            continue
        i = 2
        nargs = int.from_bytes(b[i : i + 2], "little")
        i += 2
        d = {}
        for _ in range(nargs):
            i += 2
            k, i = serstr(b, i)
            v, i = serstr(b, i)
            d[k] = v
        m = par.row
        t = meth_owner.get(par.row_index)
        ns = str(t.TypeNamespace) if t and t.TypeNamespace else ""
        name = (
            (ns + "." if ns else "")
            + (str(t.TypeName) if t else "?")
            + "::"
            + str(m.Name)
        )
        if "RVA" in d:
            out[int(d["RVA"], 16)] = name
    return out


allm = {}
for asm in sys.argv[1:]:
    allm.update(parse(asm))
json.dump(
    {hex(k): v for k, v in sorted(allm.items())},
    open(os.path.join(CPP2IL, "addrmap.json"), "w"),
    indent=0,
)
print(len(allm))
inv = {v: k for k, v in allm.items()}
for n in [
    "BuildingInfo::GetStatBonusAmt",
    "BuildingInfo::ApplyDescParams",
    "BuildingInst::GetRange",
]:
    print(n, hex(inv.get(n, 0)))
