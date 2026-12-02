"""Tiny Unicorn harness for calling pure-ish IL2CPP game functions in GameAssembly.dll (x64, Windows ABI).

- Maps the PE image at its preferred base; unmapped reads/writes map a zero page on demand, so
  il2cpp lazy-init checks (metadata usage slots, class->cctor_finished) read zeros.
- il2cpp runtime init helpers are stubbed to return immediately.
- Method addresses come from data/raw/cpp2il/addrmap.json (Cpp2IL attributeinjector dump).
- Callers can stub any method by name with a Python function.
"""
import json
import os
import struct

import pefile
from unicorn import Uc, UcError, UC_ARCH_X86, UC_MODE_64, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
from unicorn.x86_const import (UC_X86_REG_RAX, UC_X86_REG_RCX, UC_X86_REG_RDX, UC_X86_REG_R8, UC_X86_REG_R9,
                               UC_X86_REG_RSP, UC_X86_REG_RIP, UC_X86_REG_XMM0, UC_X86_REG_XMM1,
                               UC_X86_REG_XMM2, UC_X86_REG_XMM3)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = 0x180000000
STACK, STACK_SZ = 0x70000000, 0x100000
HEAP, HEAP_SZ = 0x60000000, 0x4000000
STOP = 0x50000000
RUNTIME_NOPS = [0x1802B54C0, 0x1802B57A0]  # il2cpp_codegen_initialize_runtime_metadata, il2cpp_runtime_class_init


class EmuError(Exception):
    pass


class Emu:
    def __init__(self, dll=None, addrmap=None):
        dll = dll or os.path.join(ROOT, "data/raw/game/GameAssembly.dll")
        addrmap = addrmap or os.path.join(ROOT, "data/raw/cpp2il/addrmap.json")
        pe = pefile.PE(dll, fast_load=True)
        self.uc = uc = Uc(UC_ARCH_X86, UC_MODE_64)
        size = (pe.OPTIONAL_HEADER.SizeOfImage + 0xFFF) & ~0xFFF
        uc.mem_map(BASE, size)
        uc.mem_write(BASE, pe.header)
        for s in pe.sections:
            data = s.get_data()
            uc.mem_write(BASE + s.VirtualAddress, data[:max(s.Misc_VirtualSize, len(data))])
        self.image_end = BASE + size
        self.pristine_data = {}
        uc.mem_map(STACK, STACK_SZ)
        uc.mem_map(HEAP, HEAP_SZ)
        uc.mem_map(STOP, 0x1000)
        uc.mem_write(STOP, b"\xf4")
        self.heap = HEAP
        self.names = {int(k, 16) + BASE: v for k, v in json.load(open(addrmap)).items()}
        self.addr = {}
        for a, n in self.names.items():
            self.addr.setdefault(n, a)
        self.stubs = {}
        self.extra_pages = 0
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        for a in RUNTIME_NOPS:
            self.stub_addr(a, lambda e: 0)

    # ---- memory helpers
    def _on_unmapped(self, uc, access, address, size, value, data):
        if self.extra_pages > 4000 or address < 0x10000:
            return False
        page = address & ~0xFFF
        uc.mem_map(page, 0x1000)
        self.extra_pages += 1
        return True

    def alloc(self, n, align=16):
        self.heap = (self.heap + align - 1) & ~(align - 1)
        a = self.heap
        self.heap += n
        self.uc.mem_write(a, b"\0" * n)
        return a

    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<i", v))

    def wf(self, a, v):
        self.uc.mem_write(a, struct.pack("<f", v))

    def w64(self, a, v):
        self.uc.mem_write(a, struct.pack("<Q", v))

    def r32(self, a):
        return struct.unpack("<i", self.uc.mem_read(a, 4))[0]

    def r64(self, a):
        return struct.unpack("<Q", self.uc.mem_read(a, 8))[0]

    def int_array(self, vals):
        """il2cpp Int32[]: klass, monitor, bounds, max_length(+0x18), data(+0x20)."""
        a = self.alloc(0x20 + 4 * len(vals))
        self.w64(a + 0x18, len(vals))
        for i, v in enumerate(vals):
            self.w32(a + 0x20 + 4 * i, v)
        return a

    def read_int_array(self, a):
        if not a:
            return None
        n = self.r64(a + 0x18)
        if n > 64:
            return None
        return [self.r32(a + 0x20 + 4 * i) for i in range(n)]

    # ---- stubs
    def stub_addr(self, addr, fn):
        self.stubs[addr] = fn
        self.uc.hook_add(UC_HOOK_CODE, self._on_stub, begin=addr, end=addr)

    def stub(self, name, fn):
        self.stub_addr(self.addr[name], fn)

    def _on_stub(self, uc, address, size, data):
        fn = self.stubs.get(address)
        if fn is None:
            return
        ret = fn(self)
        if isinstance(ret, float):
            uc.reg_write(UC_X86_REG_XMM0, struct.unpack("<I", struct.pack("<f", ret))[0])
        elif ret is not None:
            uc.reg_write(UC_X86_REG_RAX, ret & 0xFFFFFFFFFFFFFFFF)
        rsp = uc.reg_read(UC_X86_REG_RSP)
        uc.reg_write(UC_X86_REG_RIP, self.r64(rsp))
        uc.reg_write(UC_X86_REG_RSP, rsp + 8)

    def arg(self, i):
        return self.uc.reg_read([UC_X86_REG_RCX, UC_X86_REG_RDX, UC_X86_REG_R8, UC_X86_REG_R9][i])

    def farg(self, i):
        v = self.uc.reg_read([UC_X86_REG_XMM0, UC_X86_REG_XMM1, UC_X86_REG_XMM2, UC_X86_REG_XMM3][i])
        return struct.unpack("<f", struct.pack("<I", v & 0xFFFFFFFF))[0]

    # ---- calls
    def call(self, target, *args, fargs=(), ret="int", max_insns=200000):
        addr = target if isinstance(target, int) else self.addr[target]
        uc = self.uc
        regs = [UC_X86_REG_RCX, UC_X86_REG_RDX, UC_X86_REG_R8, UC_X86_REG_R9]
        fregs = [UC_X86_REG_XMM0, UC_X86_REG_XMM1, UC_X86_REG_XMM2, UC_X86_REG_XMM3]
        for i, a in enumerate(args):
            uc.reg_write(regs[i], a & 0xFFFFFFFFFFFFFFFF)
        for i, f in fargs:
            uc.reg_write(fregs[i], struct.unpack("<I", struct.pack("<f", f))[0])
        sp = STACK + STACK_SZ - 0x1000
        sp -= 8
        self.w64(sp, STOP)
        uc.reg_write(UC_X86_REG_RSP, sp)
        uc.reg_write(UC_X86_REG_RAX, 0)
        try:
            uc.emu_start(addr, STOP, count=max_insns)
        except UcError as e:
            rip = uc.reg_read(UC_X86_REG_RIP)
            raise EmuError(f"{e} at {rip:#x} ({self.nearest(rip)})") from None
        rip = uc.reg_read(UC_X86_REG_RIP)
        if rip != STOP:
            raise EmuError(f"did not return (rip={rip:#x} {self.nearest(rip)})")
        if ret == "float":
            v = uc.reg_read(UC_X86_REG_XMM0) & 0xFFFFFFFF
            return struct.unpack("<f", struct.pack("<I", v))[0]
        v = uc.reg_read(UC_X86_REG_RAX)
        if ret == "bool":
            return bool(v & 0xFF)
        if ret == "int":
            return struct.unpack("<i", struct.pack("<I", v & 0xFFFFFFFF))[0]
        return v

    def nearest(self, a):
        best = max((k for k in self.names if k <= a), default=None)
        return f"{self.names[best]}+{a - best:#x}" if best else "?"
