"""What the player's displays are, for the panel test's report (helper/paneltest.py): every active display path as
Windows' display configuration knows it (QueryDisplayConfig): the monitor's name, how it is connected (HDMI, DisplayPort,
the laptop's own panel, a USB / DisplayLink-type indirect display, Miracast, a virtual display), its refresh rate, HDR, and
the graphics adapter driving it (EnumDisplayDevices), plus every graphics adapter. Read-only; no names of the player's.

How a monitor is connected is what decides whether a window left out of screen captures (WDA_EXCLUDEFROMCAPTURE) can reach
it: Microsoft documents only that such a window "is displayed only on a monitor"; an indirect display (a driver that is
handed the desktop's picture, as DisplayLink's) is the one kind this cannot be taken for granted on.
"""
import ctypes
import sys

# DISPLAYCONFIG_VIDEO_OUTPUT_TECHNOLOGY (wingdi.h)
TECH = {0xFFFFFFFF: "other", 0: "VGA", 1: "S-Video", 2: "composite", 3: "component", 4: "DVI", 5: "HDMI",
        6: "built-in (LVDS)", 8: "D-JPN", 9: "SDI", 10: "DisplayPort", 11: "built-in (eDP)", 12: "UDI",
        13: "built-in (UDI)", 14: "SDTV dongle", 15: "Miracast (wireless)", 16: "indirect wired (USB / DisplayLink type)",
        17: "indirect virtual (software display)", 18: "DisplayPort over USB-C / Thunderbolt", 0x80000000: "built-in"}
INDIRECT = {15, 16, 17}   # displays fed a picture by a driver or the network, not scanned out by a graphics adapter


def tech_name(v):
    return TECH.get(v & 0xFFFFFFFF, f"unknown ({v & 0xFFFFFFFF:#x})")


def is_indirect(v):
    return (v & 0xFFFFFFFF) in INDIRECT


class _LUID(ctypes.Structure):
    _fields_ = [("lo", ctypes.c_uint32), ("hi", ctypes.c_int32)]


class _SRC(ctypes.Structure):
    _fields_ = [("adapter", _LUID), ("id", ctypes.c_uint32), ("mode", ctypes.c_uint32), ("flags", ctypes.c_uint32)]


class _TGT(ctypes.Structure):
    _fields_ = [("adapter", _LUID), ("id", ctypes.c_uint32), ("mode", ctypes.c_uint32), ("tech", ctypes.c_uint32),
                ("rotation", ctypes.c_uint32), ("scaling", ctypes.c_uint32), ("num", ctypes.c_uint32),
                ("den", ctypes.c_uint32), ("scan", ctypes.c_uint32), ("available", ctypes.c_int32),
                ("flags", ctypes.c_uint32)]


class _PATH(ctypes.Structure):
    _fields_ = [("src", _SRC), ("tgt", _TGT), ("flags", ctypes.c_uint32)]


class _MODE(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("id", ctypes.c_uint32), ("adapter", _LUID), ("raw", ctypes.c_ubyte * 48)]


class _HDR(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("size", ctypes.c_uint32), ("adapter", _LUID), ("id", ctypes.c_uint32)]


class _SRCNAME(ctypes.Structure):
    _fields_ = [("h", _HDR), ("gdi", ctypes.c_wchar * 32)]


class _TGTNAME(ctypes.Structure):
    _fields_ = [("h", _HDR), ("flags", ctypes.c_uint32), ("tech", ctypes.c_uint32), ("edid_maker", ctypes.c_uint16),
                ("edid_product", ctypes.c_uint16), ("connector", ctypes.c_uint32), ("name", ctypes.c_wchar * 64),
                ("path", ctypes.c_wchar * 128)]


class _COLOR(ctypes.Structure):
    _fields_ = [("h", _HDR), ("value", ctypes.c_uint32), ("encoding", ctypes.c_uint32), ("bits", ctypes.c_uint32)]


class _DD(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32), ("name", ctypes.c_wchar * 32), ("string", ctypes.c_wchar * 128),
                ("flags", ctypes.c_uint32), ("id", ctypes.c_wchar * 128), ("key", ctypes.c_wchar * 128)]


assert ctypes.sizeof(_PATH) == 72 and ctypes.sizeof(_MODE) == 64
assert ctypes.sizeof(ctypes.c_wchar) != 2 or ctypes.sizeof(_TGTNAME) == 420   # wingdi.h's size (WCHAR: 2 bytes)


def adapters(u=None):
    """[{"gdi": "\\\\.\\DISPLAY1", "adapter": "NVIDIA ...", "attached": bool, "primary": bool}], one per display output of
    every graphics adapter (EnumDisplayDevicesW), and the monitors on it."""
    u = u or ctypes.WinDLL("user32")
    out, i = [], 0
    while i < 64:
        d = _DD()
        d.cb = ctypes.sizeof(d)
        if not u.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
            break
        mons, j = [], 0
        while j < 8:
            m = _DD()
            m.cb = ctypes.sizeof(m)
            if not u.EnumDisplayDevicesW(d.name, j, ctypes.byref(m), 0):
                break
            mons.append(m.string)
            j += 1
        out.append({"gdi": d.name, "adapter": d.string, "attached": bool(d.flags & 1), "primary": bool(d.flags & 4),
                    "monitors": mons})
        i += 1
    return out


def paths(u=None):
    """[{"gdi", "monitor", "connection", "indirect", "hz", "hdr", "adapter"}], one per active display (QueryDisplayConfig
    with QDC_ONLY_ACTIVE_PATHS); [] where Windows has no display configuration API."""
    u = u or ctypes.WinDLL("user32")
    if not hasattr(u, "QueryDisplayConfig"):
        return []
    np_, nm = ctypes.c_uint32(0), ctypes.c_uint32(0)
    for _ in range(3):   # the sizes can change between the two calls (a display plugged in): asked again
        if u.GetDisplayConfigBufferSizes(2, ctypes.byref(np_), ctypes.byref(nm)) != 0:
            return []
        ps, ms = (_PATH * max(1, np_.value))(), (_MODE * max(1, nm.value))()
        rc = u.QueryDisplayConfig(2, ctypes.byref(np_), ps, ctypes.byref(nm), ms, None)
        if rc == 0:
            break
        if rc != 122:   # ERROR_INSUFFICIENT_BUFFER
            return []
    else:
        return []
    names = {a["gdi"]: a["adapter"] for a in adapters(u)}
    out = []
    for p in ps[:np_.value]:
        src = _SRCNAME()
        src.h.type, src.h.size, src.h.adapter, src.h.id = 1, ctypes.sizeof(src), p.src.adapter, p.src.id
        tgt = _TGTNAME()
        tgt.h.type, tgt.h.size, tgt.h.adapter, tgt.h.id = 2, ctypes.sizeof(tgt), p.tgt.adapter, p.tgt.id
        col = _COLOR()
        col.h.type, col.h.size, col.h.adapter, col.h.id = 9, ctypes.sizeof(col), p.tgt.adapter, p.tgt.id
        gdi = src.gdi if u.DisplayConfigGetDeviceInfo(ctypes.byref(src)) == 0 else None
        named = u.DisplayConfigGetDeviceInfo(ctypes.byref(tgt)) == 0
        tech = tgt.tech if named else p.tgt.tech
        hdr = None
        if u.DisplayConfigGetDeviceInfo(ctypes.byref(col)) == 0:
            hdr = "on" if col.value & 2 else "off (can)" if col.value & 1 else "no"
        out.append({"gdi": gdi, "monitor": (tgt.name or None) if named else None, "connection": tech_name(tech),
                    "indirect": is_indirect(tech), "hz": round(p.tgt.num / p.tgt.den, 1) if p.tgt.den else None,
                    "hdr": hdr, "adapter": names.get(gdi)})
    return out


def report():
    """{"displays": paths(), "adapters": the distinct graphics adapters' names, "windows": the Windows build}, or
    {"error": ...}: the panel test's report never fails for want of it."""
    if sys.platform != "win32":
        return {"error": "not Windows"}
    try:
        u = ctypes.WinDLL("user32")
        ad = adapters(u)
        return {"displays": paths(u), "adapters": sorted({a["adapter"] for a in ad if a["adapter"]}),
                "windows": sys.getwindowsversion().build}
    except Exception as e:   # a report, never in the way
        return {"error": f"{type(e).__name__}: {e}"}


def lines(rep):
    """Plain lines for the job log, one per display."""
    if rep.get("error"):
        return [f"displays: unknown ({rep['error']})"]
    out = [f"display {d.get('gdi') or '?'}: {d.get('monitor') or 'a monitor'}, {d.get('connection')}, "
           f"{d.get('hz') or '?'} Hz, HDR {d.get('hdr') or '?'}, on {d.get('adapter') or '?'}"
           for d in rep.get("displays") or []]
    return out + [f"graphics: {', '.join(rep.get('adapters') or []) or '?'}; Windows build {rep.get('windows')}"]
