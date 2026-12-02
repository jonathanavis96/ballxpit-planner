"""Emulate BuildingInfo.ApplyDescParams for every building and level, capturing the {[param]} values the
game would put into each description (the numbers players see). Writes data/desc_params.json.

Fakes: InfoDB.I (via native_values.Game), MetaSaveData.I.Chars (all chars at a chosen level), and
BuildingMgr.I.BuildingsByType (empty lists: no other buildings exist), so town-dependent values
(trophy bonuses, counts of nearby buildings) come out as their "empty town" value and are flagged.
"""
import json
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
from native_values import Game, ROOT  # noqa: E402
from enums import BUILDING_TYPE, CHAR_TYPE, STAT  # noqa: E402

META = os.path.join(ROOT, "data/raw/game/global-metadata.dat")
SLOT_BUILDING_MGR = 0x18324CF28
SLOT_META_SAVE = 0x183233FE8
EXTRA_SINGLETON_SLOTS = [0x18321D1B0]
SCALING = ["F", "E", "D", "C", "B", "A", "S"]  # placeholder names for StatScaling ints, see notes


class Literals:
    def __init__(self):
        d = open(META, "rb").read()
        self.d = d
        _, _, self.off, self.size, self.doff, _ = struct.unpack_from("<2I4i", d, 0)

    def get(self, i):
        ln, di = struct.unpack_from("<Ii", self.d, self.off + 8 * i)
        return self.d[self.doff + di:self.doff + di + ln].decode("utf-8", "replace")


def net_format(v, fmt):
    """Approximate .NET numeric ToString(format) for the formats this game uses."""
    if not fmt:
        r = repr(float(v)) if isinstance(v, float) else str(v)
        return r[:-2] if r.endswith(".0") else r
    m = re.fullmatch(r"0(?:\.(0*)(#*))?", fmt)
    if m:
        req, opt = len(m.group(1) or ""), len(m.group(2) or "")
        s = f"{v:.{req + opt}f}"
        if opt:
            s = s.rstrip("0") if "." in s else s
            ip, _, fp = s.partition(".")
            fp = fp.ljust(req, "0")
            s = ip + ("." + fp if fp else "")
        return s
    m = re.fullmatch(r"[FfNn](\d*)", fmt)
    if m:
        n = int(m.group(1) or 2)
        return f"{v:,.{n}f}" if fmt[0] in "Nn" else f"{v:.{n}f}"
    if fmt in ("P0", "p0"):
        return f"{v * 100:.0f}%"
    return f"{v}|{fmt}"


class DescEmu:
    def __init__(self, char_lvl=1):
        self.g = g = Game()
        self.e = e = g.e
        self.lit = Literals()
        self.strs = {}
        self.captured = []
        self.notes = set()
        self._fake_building_mgr()
        for slot in EXTRA_SINGLETON_SLOTS:  # managers whose methods we stub; they only need to be non-null
            self._singleton(slot, e.alloc(0x400))
        self.set_char_lvl(char_lvl)
        stub_all = self.stub_all
        stub_all("I2.Loc.LocalizationParamsManager::SetParameterValue", self._set_param)
        stub_all("I2.Loc.LocUtl::SetParameterValue", self._set_param_int)
        stub_all("System.Int32::ToString", self._int_tostring)
        stub_all("System.Single::ToString", self._float_tostring)
        stub_all("ColorMgr::GetUIColorTag", lambda e: e.arg(2))
        stub_all("IconMgr::GetStatIconTag", lambda e: self.mkstr(f"<icon {self.enum(STAT, e.arg(1))}>"))
        stub_all("UpgradeMgr::GetStatLabelSlug", lambda e: self.mkstr(f"<stat {self.enum(STAT, e.arg(1))}>"))
        stub_all("UpgradeMgr::GetStatEffectsSlug", lambda e: self.mkstr(f"<effects {self.enum(STAT, e.arg(1))}>"))
        stub_all("UpgradeMgr::GetStatPropLabelSlug", lambda e: self.mkstr(f"<statprop {e.arg(1) & 0xFFFFFFFF}>"))
        stub_all("StatUtl::GetScalingStr", lambda e: self.mkstr(f"<scaling {e.arg(0) & 0xFFFFFFFF}>"))
        stub_all("StatUtl::FormatPct", lambda e: self.mkstr((self.rstr(e.arg(0)) or "?") + "%"))
        stub_all("BuildingMgr::GetLevelCompletionBonusAmt", self._completion)

    def stub_all(self, name, fn):
        for a, n in self.e.names.items():
            if n == name:
                self.e.stub_addr(a, fn)

    @staticmethod
    def enum(tbl, v):
        v &= 0xFFFFFFFF
        return tbl[v] if v < len(tbl) else v

    def _fake_building_mgr(self):
        e, g = self.e, self.g
        lists = []
        for _ in BUILDING_TYPE:
            lst = e.alloc(0x20)
            e.w64(lst + 0x10, g.ptr_array([]))
            e.w32(lst + 0x18, 0)
            lists.append(lst)
        inst = e.alloc(0x200)
        e.w64(inst + 0x90, g.ptr_array(lists))
        self._singleton(SLOT_BUILDING_MGR, inst)

    def set_char_lvl(self, lvl):
        e, g = self.e, self.g
        chars = []
        for i in range(len(CHAR_TYPE)):
            c = e.alloc(0x60)
            e.w32(c + 0x10, i)
            e.w32(c + 0x28, lvl)
            chars.append(c)
        inst = e.alloc(0x200)
        e.w64(inst + 0xA8, g.ptr_array(chars))
        self._singleton(SLOT_META_SAVE, inst)

    def _singleton(self, slot, inst):
        e = self.e
        statics = e.alloc(0x40)
        e.w64(statics, inst)
        klass = e.alloc(0x200)
        e.w64(klass + 0xB8, statics)
        e.w32(klass + 0xE4, 1)
        e.w64(slot, klass)

    # strings
    def mkstr(self, s):
        e = self.e
        a = e.alloc(0x18 + 2 * len(s))
        e.w32(a + 0x10, len(s))
        e.uc.mem_write(a + 0x14, s.encode("utf-16-le"))
        self.strs[a] = s
        return a

    def rstr(self, p):
        if p in self.strs:
            return self.strs[p]
        if p and p < (1 << 32) and (p & 1) and (p >> 29) == 5:
            return self.lit.get((p & 0x1FFFFFFF) >> 1)
        return None if not p else f"<?{p:#x}>"

    def _set_param(self, e):
        self.captured.append((self.rstr(e.arg(1)), self.rstr(e.arg(2))))
        return 0

    def _set_param_int(self, e):
        v = e.arg(2) & 0xFFFFFFFF
        self.captured.append((self.rstr(e.arg(1)), str(v - (1 << 32) if v >= 1 << 31 else v)))
        return 0

    def _fmt_arg(self, e):
        f = e.arg(1)
        s = self.rstr(f) if f else None
        return s if s and not s.startswith("<?") else None

    def _int_tostring(self, e):
        v = e.r32(e.arg(0))
        return self.mkstr(net_format(v, self._fmt_arg(e)))

    def _float_tostring(self, e):
        v = struct.unpack("<f", e.uc.mem_read(e.arg(0), 4))[0]
        return self.mkstr(net_format(round(v, 6), self._fmt_arg(e)))

    def _completion(self, e):
        self.notes.add("level_completion_bonus_is_save_dependent")
        return 0.0

    def run(self, tid, lvl, is_upgrade):
        self.captured = []
        info = self.g.infos[tid]
        lp = self.e.alloc(0x100)
        try:
            self.e.call("BuildingInfo::ApplyDescParams", info, lp, lvl, 1 if is_upgrade else 0)
            err = None
        except Exception as ex:  # noqa: BLE001
            err = str(ex)[:160]
        return dict(self.captured), err


def main():
    B = json.load(open(os.path.join(ROOT, "data/buildings.json")))
    out = {}
    for char_lvl in (1, 9):
        d = DescEmu(char_lvl)
        for t, b in B.items():
            rec = out.setdefault(t, {})
            for lvl in range(0, 6):
                for up in (False, True):
                    params, err = d.run(b["type_id"], lvl, up)
                    key = f"lvl{lvl}{'_upg' if up else ''}" + ("" if char_lvl == 1 else f"_charlvl{char_lvl}")
                    if err:
                        params["_error"] = err
                    rec[key] = params
        out.setdefault("_notes", sorted(d.notes))
    # compact: drop charlvl9 entries identical to charlvl1
    for t, rec in out.items():
        if t.startswith("_"):
            continue
        for k in [k for k in rec if k.endswith("_charlvl9")]:
            if rec[k] == rec.get(k.replace("_charlvl9", "")):
                del rec[k]
    json.dump(out, open(os.path.join(ROOT, "data/desc_params.json"), "w"), indent=1)
    errs = sum(1 for t, r in out.items() if not t.startswith("_") for v in r.values() if "_error" in v)
    print("buildings", len(out) - 1, "entries with errors", errs)


if __name__ == "__main__":
    main()
