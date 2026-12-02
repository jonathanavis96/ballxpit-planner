"""Read BALL x PIT ScriptableObjects / MonoBehaviours from the IL2CPP build with UnityPy.

Type trees are generated from Cpp2IL dummy DLLs (data/raw/cpp2il/dll) via TypeTreeGeneratorAPI, then
patched for Sirenix Odin: Serialized* classes get their hidden `serializationData` field inserted
after m_Name, and fields Unity cannot serialize (multi-dim arrays) are dropped (Odin stores them in
serializationData.SerializedBytes, which tools/odin.py decodes).

Needs a venv with UnityPy and TypeTreeGeneratorAPI (see notes/game-data.md).
"""
import json
import os
import struct
import sys

import UnityPy
from UnityPy.helpers.TypeTreeGenerator import TypeTreeGenerator
from UnityPy.helpers.TypeTreeNode import TypeTreeNode

sys.path.insert(0, os.path.dirname(__file__))
import odin  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAME = os.path.join(ROOT, "data/raw/game")
DLLS = os.path.join(ROOT, "data/raw/cpp2il/dll")
UNITY_VER = "6000.0.62f1"

ODIN_ONLY = {"InnerGrid", "ChantPatterns", "ChantPatterns2", "ChantPatterns3", "ChantPatternsBoss"}
SERIALIZED_BASES = {"BuildingInfo", "CharInfo", "InfoDB", "UpgradeInfo", "HeroInfo", "PassiveInfo",
                    "GridPieceInfo", "PetInfo"}


def _ser_data_nodes(level):
    L = level
    A = 0x4000
    out = [
        (L, "SerializationData", "serializationData", 0),
        (L + 1, "int", "SerializedFormat", 0),
        (L + 1, "vector", "SerializedBytes", A), (L + 2, "Array", "Array", A),
        (L + 3, "int", "size", 0), (L + 3, "UInt8", "data", 0),
        (L + 1, "vector", "ReferencedUnityObjects", 0), (L + 2, "Array", "Array", A),
        (L + 3, "int", "size", 0), (L + 3, "PPtr<Object>", "data", 0),
        (L + 4, "int", "m_FileID", 0), (L + 4, "SInt64", "m_PathID", 0),
        (L + 1, "string", "SerializedBytesString", 0), (L + 2, "Array", "Array", A),
        (L + 3, "int", "size", 0), (L + 3, "char", "data", 0),
        (L + 1, "PPtr<Object>", "Prefab", 0), (L + 2, "int", "m_FileID", 0), (L + 2, "SInt64", "m_PathID", 0),
        (L + 1, "vector", "PrefabModificationsReferencedUnityObjects", 0), (L + 2, "Array", "Array", A),
        (L + 3, "int", "size", 0), (L + 3, "PPtr<Object>", "data", 0),
        (L + 4, "int", "m_FileID", 0), (L + 4, "SInt64", "m_PathID", 0),
        (L + 1, "vector", "PrefabModifications", 0), (L + 2, "Array", "Array", A),
        (L + 3, "int", "size", 0), (L + 3, "string", "data", 0), (L + 4, "Array", "Array", A),
        (L + 5, "int", "size", 0), (L + 5, "char", "data", 0),
        (L + 1, "vector", "SerializationNodes", 0), (L + 2, "Array", "Array", A),
        (L + 3, "int", "size", 0), (L + 3, "SerializationNode", "data", 0),
        (L + 4, "string", "Name", 0), (L + 5, "Array", "Array", A), (L + 6, "int", "size", 0),
        (L + 6, "char", "data", 0),
        (L + 4, "UInt8", "Entry", A),
        (L + 4, "string", "Data", 0), (L + 5, "Array", "Array", A), (L + 6, "int", "size", 0),
        (L + 6, "char", "data", 0),
    ]
    return [{"m_Level": a, "m_Type": b, "m_Name": c, "m_MetaFlag": d} for a, b, c, d in out]


class Assets:
    def __init__(self, files=("sharedassets1.assets", "globalgamemanagers.assets", "resources.assets")):
        self.env = UnityPy.load(*[os.path.join(GAME, f) for f in files])
        self.gen = TypeTreeGenerator(UNITY_VER)
        self.gen.load_local_dll_folder(DLLS)
        self.files = {n.split("/")[-1]: f for n, f in self.env.files.items()}
        self._nodes = {}

    def script_names(self, f):
        """pathID map for MonoScripts referenced by file f (fileID -> {pathID: class})."""
        out = {}
        for i, ext in enumerate(f.externals, start=1):
            ef = self.files.get(ext.path.split("/")[-1])
            if ef is None:
                continue
            out[i] = {pid: o.read().m_ClassName for pid, o in ef.objects.items() if o.type.name == "MonoScript"}
        out[0] = {pid: o.read().m_ClassName for pid, o in f.objects.items() if o.type.name == "MonoScript"}
        return out

    def nodes(self, cls, assembly="Assembly-CSharp", only_odin=False):
        key = (cls, only_odin)
        if key in self._nodes:
            return self._nodes[key]
        raw = json.loads(self.gen.get_nodes_as_json(assembly, cls))
        if only_odin:  # header + serializationData only (for classes whose Unity fields don't parse)
            i = next(i for i, n in enumerate(raw) if n["m_Level"] == 1 and n["m_Name"] == "m_Name")
            raw = raw[:i + 1] + [n for n in raw[i + 1:i + 4] if n["m_Level"] > 1]
        out, skip_level = [], None
        for n in raw:
            if skip_level is not None:
                if n["m_Level"] > skip_level:
                    continue
                skip_level = None
            if n["m_Level"] == 1 and n["m_Name"] in ODIN_ONLY:
                skip_level = 1
                continue
            out.append(n)
        if cls in SERIALIZED_BASES:
            idx = next(i for i, n in enumerate(out) if n["m_Level"] == 1 and n["m_Name"] == "m_Name")
            j = idx + 1
            while j < len(out) and out[j]["m_Level"] > 1:
                j += 1
            out[j:j] = _ser_data_nodes(1)
        node = TypeTreeNode.from_list([
            TypeTreeNode(n["m_Level"], n["m_Type"], n["m_Name"], 0, 0, m_MetaFlag=n["m_MetaFlag"]) for n in out
        ])
        self._nodes[key] = node
        return node

    def objects_of(self, cls, fname="sharedassets1.assets"):
        f = self.files[fname]
        scripts = self.script_names(f)
        for pid, o in f.objects.items():
            if o.type.name != "MonoBehaviour":
                continue
            fid, spid = struct.unpack_from("<iq", o.get_raw_data(), 16)
            if scripts.get(fid, {}).get(spid) == cls.split('.')[-1]:
                yield pid, o

    def read_all(self, cls, fname="sharedassets1.assets", assembly="Assembly-CSharp", only_odin=False):
        nodes = self.nodes(cls, assembly, only_odin)
        out = []
        for pid, o in self.objects_of(cls, fname):
            d = o.read_typetree(nodes, check_read=not only_odin)
            sd = d.get("serializationData")
            if sd and sd.get("SerializedBytes"):
                d["odin"] = odin.OdinReader(bytes(sd["SerializedBytes"])).read_root_fields()
            d["_pathID"] = pid
            out.append(d)
        return out


def read_i2_terms(raw):
    """Parse an I2 Localization LanguageSourceAsset's raw bytes -> (languages, {term: [texts]})."""
    p = 0

    def i32():
        nonlocal p
        v = struct.unpack_from("<i", raw, p)[0]
        p += 4
        return v

    def s():
        nonlocal p
        n = i32()
        v = raw[p:p + n].decode("utf-8", "replace")
        p = (p + n + 3) & ~3
        return v

    name_len = struct.unpack_from("<i", raw, 0x1C)[0]
    p = ((0x20 + name_len + 3) & ~3) + 12
    terms = {}
    for _ in range(i32()):
        term = s()
        i32()  # TermType
        langs = [s() for _ in range(i32())]
        nf = i32()
        p = (p + nf + 3) & ~3  # Flags
        for _ in range(i32()):  # Languages_Touch
            s()
        terms[term] = langs
    p += 4  # CaseInsensitiveTerms + pad
    i32()  # OnMissingTranslation
    s()  # mTerm_AppName
    languages = []
    for _ in range(i32()):
        languages.append(s())
        s()  # code
        p += 4  # flags
    return languages, terms


def english_terms(assets):
    out = {}
    for _pid, o in assets.objects_of("I2.Loc.LanguageSourceAsset", "resources.assets"):
        langs, terms = read_i2_terms(o.get_raw_data())
        en = langs.index("English") if "English" in langs else 0
        for k, v in terms.items():
            out[k] = v[en] if en < len(v) else ""
    return out
