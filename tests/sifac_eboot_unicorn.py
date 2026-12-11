"""Run functions of the SIFAC PS4 eboot under unicorn for differential tests.

The eboot image (file offset 0x59f0 = VA 0) is mapped as is. Unicorn 2.1.4
(QEMU 5) computes the three-operand VEX forms with VEX.vvvv ignored and does not
decode vblendvps or vpermilps, so every VEX instruction reachable from the
listed entry points is replaced by int3 and executed by ``VexUnit`` below,
which follows the Intel SDM rules (NaN selection, minss/maxss operand order,
cvttss2si indefinite value, default NaN 0xffc00000). Reachable code is found
by recursive descent from the entry points (jump tables of the
``cmp; ja; lea; movsxd; add; jmp reg`` form included); a block hook stops the
run if any code outside that set executes, so an unpatched VEX instruction can
never run silently. Calls to functions that are not listed stop the run too.
A snippet inside a larger function can be made runnable with ``Machine.cover``
and run with ``Machine.run`` (its VEX instructions, BMI1 ``bextr`` included,
go through ``VexUnit`` as well).

VEX.128 results zero bits 255:128 of the YMM register; of the 256-bit forms only
the moves are supported. Engine and libc functions are Python stubs
(``Machine.stub``). The MXCSR is the unicorn default (round to nearest, no
FTZ/DAZ).

This file is a helper for tests (pytest does not collect it).
"""
import math
import struct

import numpy as np

try:
    import capstone
    from capstone import x86_const as CX
    import unicorn
    from unicorn import x86_const as UX
except ImportError:                                  # the tests skip without them
    capstone = unicorn = None


IMAGE_OFFSET = 0x59F0
IMAGE_END = 0x1000000
SCRATCH = 0x10000000
HEAP = 0x20000000
HEAP_SIZE = 0x800000
STACK = 0x30000000
STACK_SIZE = 0x100000
STUBS = 0x40000000
RETURN = STUBS + 0xFF00
F = np.float32
_U32 = struct.Struct("<I")
_U64 = struct.Struct("<Q")
_LANES = struct.Struct("<4I")
_DEFAULT_NAN32 = 0xFFC00000
_DEFAULT_NAN64 = 0xFFF8000000000000


class EmulationError(RuntimeError):
    """The emulated code left the modeled set or used an unsupported instruction."""


def available():
    return unicorn is not None and capstone is not None


# ---------------------------------------------------------------------- f32 / f64 helpers
def _fv(bits):
    return np.uint32(bits).view(np.float32)


def _fb(value):
    return int(np.float32(value).view(np.uint32))


def _nan32(bits):
    return (bits & 0x7F800000) == 0x7F800000 and bits & 0x7FFFFF


def _nan64(bits):
    return (bits & 0x7FF0000000000000) == 0x7FF0000000000000 and bits & 0xFFFFFFFFFFFFF


def _binary32(op, a, b):
    """SSE scalar/packed binary op: src1 NaN wins (quieted), then src2; invalid -> default NaN."""
    if _nan32(a):
        return a | 0x400000
    if _nan32(b):
        return b | 0x400000
    with np.errstate(all="ignore"):
        result = _fb(op(_fv(a), _fv(b)))
    return _DEFAULT_NAN32 if _nan32(result) else result


def _binary64(op, a, b):
    if _nan64(a):
        return a | 0x8000000000000
    if _nan64(b):
        return b | 0x8000000000000
    with np.errstate(all="ignore"):
        result = int(np.float64(op(np.uint64(a).view(np.float64), np.uint64(b).view(np.float64))).view(np.uint64))
    return _DEFAULT_NAN64 if _nan64(result) else result


def _add(a, b):
    return a + b


def _sub(a, b):
    return a - b


def _mul(a, b):
    return a * b


def _DIV(a, b):
    return a / b


def _min32(a, b):
    """minss: the second operand unless the first is strictly smaller (NaN or equal -> second)."""
    if _nan32(a) or _nan32(b):
        return b
    return a if _fv(a) < _fv(b) else b


def _max32(a, b):
    if _nan32(a) or _nan32(b):
        return b
    return a if _fv(a) > _fv(b) else b


def _sqrt32(b):
    if _nan32(b):
        return b | 0x400000
    value = _fv(b)
    if value < 0:
        return _DEFAULT_NAN32
    with np.errstate(all="ignore"):
        return _fb(np.sqrt(value))


def _cvtt32(bits, width):
    indefinite = 1 << (width - 1)
    if _nan32(bits):
        return indefinite
    value = float(_fv(bits))
    if math.isinf(value):
        return indefinite
    whole = math.trunc(value)
    if not -(1 << (width - 1)) <= whole < (1 << (width - 1)):
        return indefinite
    return whole & ((1 << width) - 1)


def _cvtsd2ss(bits):
    if _nan64(bits):
        return ((bits >> 32) & 0x80000000) | 0x7FC00000 | ((bits >> 29) & 0x3FFFFF)
    with np.errstate(all="ignore"):
        return _fb(np.uint64(bits).view(np.float64).astype(np.float32))


def _signed(value, width):
    value &= (1 << width) - 1
    return value - (1 << width) if value >> (width - 1) else value


# ---------------------------------------------------------------------- operand descriptors
class _Op:
    __slots__ = ("kind", "reg", "wide", "size", "base", "index", "scale", "disp", "imm")

    def __init__(self, kind, size, reg=None, base=None, index=None, scale=1, disp=0, imm=None, wide=None):
        self.kind, self.size, self.reg, self.wide = kind, size, reg, wide
        self.base, self.index, self.scale, self.disp, self.imm = base, index, scale, disp, imm


_GPR64 = {}
if unicorn is not None:
    for _name in ("rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp", "rsp", "r8", "r9", "r10", "r11", "r12",
                  "r13", "r14", "r15"):
        _GPR64[_name] = getattr(UX, "UC_X86_REG_" + _name.upper())
    _GPR32 = {"eax": "rax", "ebx": "rbx", "ecx": "rcx", "edx": "rdx", "esi": "rsi", "edi": "rdi", "ebp": "rbp",
              "esp": "rsp", **{f"r{n}d": f"r{n}" for n in range(8, 16)}}
    _XMM = {f"xmm{n}": getattr(UX, f"UC_X86_REG_XMM{n}") for n in range(16)}
    _YMM = {f"ymm{n}": getattr(UX, f"UC_X86_REG_YMM{n}") for n in range(16)}
_MOVES = frozenset(("vmovups", "vmovaps", "vmovdqu", "vmovdqa"))
# 256-bit forms the particle code (0x4bde10, 0x4dd120, 0x4d7cf0 ...) uses besides the moves.
_WIDE = _MOVES | frozenset(("vinsertf128", "vextractf128", "vcmptrueps", "vbroadcastsd", "vblendps", "vsubps",
                            "vpermilps", "vmulps", "vaddsubps", "vaddps", "vxorps"))
_LANES8 = struct.Struct("<8I")


class VexUnit:
    """Executes one decoded VEX instruction on the unicorn state."""

    def __init__(self, uc):
        self.uc = uc

    # -- operand decoding (once per address) -------------------------------------------
    @staticmethod
    def decode(ins):
        ops = []
        for op in ins.operands:
            if op.type == CX.X86_OP_REG:
                name = ins.reg_name(op.reg)
                if name in _XMM:
                    ops.append(_Op("x", 16, reg=_XMM[name], wide=_YMM["y" + name[1:]]))
                elif name in _YMM:
                    if ins.mnemonic not in _WIDE:
                        raise EmulationError(f"unsupported 256-bit {ins.mnemonic} at {ins.address:#x}")
                    ops.append(_Op("y", 32, reg=_YMM[name]))
                elif name in _GPR64:
                    ops.append(_Op("r", 8, reg=_GPR64[name]))
                elif name in _GPR32:
                    ops.append(_Op("r", 4, reg=_GPR64[_GPR32[name]]))
                else:
                    raise EmulationError(f"unsupported register {name} at {ins.address:#x}")
            elif op.type == CX.X86_OP_MEM:
                mem = op.mem
                if mem.segment:
                    raise EmulationError(f"segment memory operand at {ins.address:#x}")
                if mem.base == CX.X86_REG_RIP:
                    ops.append(_Op("m", op.size, disp=(ins.address + ins.size + mem.disp) & (2**64 - 1)))
                    continue
                base = _GPR64[ins.reg_name(mem.base)] if mem.base else None
                index = _GPR64[ins.reg_name(mem.index)] if mem.index else None
                ops.append(_Op("m", op.size, base=base, index=index, scale=mem.scale, disp=mem.disp))
            elif op.type == CX.X86_OP_IMM:
                ops.append(_Op("i", op.size, imm=op.imm))
            else:
                raise EmulationError(f"unsupported operand at {ins.address:#x}")
        return ops

    # -- state access ---------------------------------------------------------------------
    def address(self, op):
        address = op.disp
        if op.base is not None:
            address += self.uc.reg_read(op.base)
        if op.index is not None:
            address += self.uc.reg_read(op.index) * op.scale
        return address & (2**64 - 1)

    def read(self, op, size=None):
        """Little-endian bytes of the operand (``size`` bytes for memory)."""
        if op.kind == "x":
            return self.uc.reg_read(op.reg).to_bytes(16, "little")
        if op.kind == "y":
            return self.uc.reg_read(op.reg).to_bytes(32, "little")
        if op.kind == "m":
            return bytes(self.uc.mem_read(self.address(op), size or op.size))
        if op.kind == "r":
            return (self.uc.reg_read(op.reg) & ((1 << (8 * op.size)) - 1)).to_bytes(op.size, "little")
        raise EmulationError("immediate read as data")

    def lanes(self, op, aligned=False):
        if op.kind == "m" and aligned and self.address(op) % 16:
            raise EmulationError("misaligned 16-byte access")
        return list(_LANES.unpack(self.read(op, 16)))

    def scalar(self, op):
        return _U32.unpack(self.read(op, 4)[:4])[0]

    def lanes8(self, op):
        """Eight dword lanes of a YMM register or a 32-byte memory operand."""
        return list(_LANES8.unpack(self.read(op, 32)[:32]))

    def put_lanes8(self, op, lanes):
        self.uc.reg_write(op.reg, int.from_bytes(_LANES8.pack(*lanes), "little"))

    @staticmethod
    def _wide(ops):
        return any(op.kind == "y" for op in ops)

    def put_lanes(self, op, lanes):
        """A VEX.128 destination: the lanes, and zero in bits 255:128 of the YMM register."""
        self.uc.reg_write(op.wide, int.from_bytes(_LANES.pack(*lanes), "little"))

    def put_gpr(self, op, value):
        self.uc.reg_write(op.reg, value & ((1 << (8 * op.size)) - 1))       # 32-bit writes zero-extend

    def write(self, op, data):
        if op.kind == "m":
            self.uc.mem_write(self.address(op), data)
        elif op.kind == "x":
            self.uc.reg_write(op.wide, int.from_bytes(data[:16].ljust(16, b"\0"), "little"))
        elif op.kind == "y":
            self.uc.reg_write(op.reg, int.from_bytes(data[:32], "little"))
        elif op.kind == "r":
            self.put_gpr(op, int.from_bytes(data, "little"))
        else:
            raise EmulationError("write to an immediate")

    # -- execution ---------------------------------------------------------------------
    def execute(self, mnemonic, ops, address):
        handler = getattr(self, "_" + mnemonic, None)
        if handler is None:
            raise EmulationError(f"unsupported VEX instruction {mnemonic} at {address:#x}")
        handler(ops)

    def _vzeroupper(self, ops):
        pass

    def _move128(self, ops, aligned):
        dst, src = ops
        size = 32 if "y" in (dst.kind, src.kind) else 16
        for op in ops:
            if op.kind == "m" and aligned and self.address(op) % size:
                raise EmulationError("misaligned aligned move")
        self.write(dst, self.read(src, size)[:size])

    def _vmovups(self, ops):
        self._move128(ops, False)

    def _vmovdqu(self, ops):
        self._move128(ops, False)

    def _vmovaps(self, ops):
        self._move128(ops, True)

    def _vmovdqa(self, ops):
        self._move128(ops, True)

    def _vmovss(self, ops):
        if len(ops) == 3:
            dst, a, b = ops
            lanes = self.lanes(a)
            lanes[0] = self.lanes(b)[0]
            self.put_lanes(dst, lanes)
        elif ops[0].kind == "m":
            self.write(ops[0], self.read(ops[1])[:4])
        else:
            self.put_lanes(ops[0], [self.scalar(ops[1]), 0, 0, 0])

    def _vmovsd(self, ops):
        if len(ops) == 3:
            dst, a, b = ops
            self.write(dst, self.read(b)[:8] + self.read(a)[8:16])
        elif ops[0].kind == "m":
            self.write(ops[0], self.read(ops[1])[:8])
        else:
            self.write(ops[0], self.read(ops[1], 8)[:8] + b"\0" * 8)

    def _vmovd(self, ops):
        dst, src = ops
        if dst.kind == "x":
            self.write(dst, self.read(src, 4)[:4] + b"\0" * 12)
        else:
            self.write(dst, self.read(src)[:4])

    def _vmovq(self, ops):
        dst, src = ops
        if dst.kind == "x":
            self.write(dst, self.read(src, 8)[:8] + b"\0" * 8)
        else:
            self.write(dst, self.read(src)[:8])

    def _bitwise(self, ops, fn):
        dst, a, b = ops
        x = int.from_bytes(self.read(a, 16), "little")
        y = int.from_bytes(self.read(b, 16), "little")
        self.write(dst, (fn(x, y) & (2**128 - 1)).to_bytes(16, "little"))

    def _vxorps(self, ops):
        if self._wide(ops):
            dst, a, b = ops
            x = int.from_bytes(self.read(a, 32), "little") ^ int.from_bytes(self.read(b, 32), "little")
            self.write(dst, x.to_bytes(32, "little"))
            return
        self._bitwise(ops, lambda x, y: x ^ y)

    def _vpxor(self, ops):
        self._bitwise(ops, lambda x, y: x ^ y)

    def _vandps(self, ops):
        self._bitwise(ops, lambda x, y: x & y)

    def _vandnps(self, ops):
        self._bitwise(ops, lambda x, y: ~x & y)

    def _vorps(self, ops):
        self._bitwise(ops, lambda x, y: x | y)

    def _vpor(self, ops):
        self._bitwise(ops, lambda x, y: x | y)

    def _scalar_binary(self, ops, fn):
        dst, a, b = ops
        lanes = self.lanes(a)
        lanes[0] = fn(lanes[0], self.scalar(b))
        self.put_lanes(dst, lanes)

    def _vaddss(self, ops):
        self._scalar_binary(ops, lambda x, y: _binary32(_add, x, y))

    def _vsubss(self, ops):
        self._scalar_binary(ops, lambda x, y: _binary32(_sub, x, y))

    def _vmulss(self, ops):
        self._scalar_binary(ops, lambda x, y: _binary32(_mul, x, y))

    def _vdivss(self, ops):
        self._scalar_binary(ops, lambda x, y: _binary32(_DIV, x, y))

    def _vminss(self, ops):
        self._scalar_binary(ops, _min32)

    def _vmaxss(self, ops):
        self._scalar_binary(ops, _max32)

    def _vsqrtss(self, ops):
        self._scalar_binary(ops, lambda x, y: _sqrt32(y))

    def _vcmpltss(self, ops):
        self._scalar_binary(ops, lambda x, y: 0xFFFFFFFF if not (_nan32(x) or _nan32(y)) and _fv(x) < _fv(y)
                            else 0)

    def _vcmpless(self, ops):
        self._scalar_binary(ops, lambda x, y: 0xFFFFFFFF if not (_nan32(x) or _nan32(y)) and _fv(x) <= _fv(y)
                            else 0)

    def _packed(self, ops, fn):
        dst, a, b = ops
        if self._wide(ops):
            x, y = self.lanes8(a), self.lanes8(b)
            self.put_lanes8(dst, [fn(x[i], y[i]) for i in range(8)])
            return
        x, y = self.lanes(a), self.lanes(b)
        self.put_lanes(dst, [fn(x[i], y[i]) for i in range(4)])

    def _vaddsubps(self, ops):
        dst, a, b = ops
        n = 8 if self._wide(ops) else 4
        x, y = (self.lanes8(a), self.lanes8(b)) if n == 8 else (self.lanes(a), self.lanes(b))
        out = [_binary32(_add if i & 1 else _sub, x[i], y[i]) for i in range(n)]
        (self.put_lanes8 if n == 8 else self.put_lanes)(dst, out)

    def _vaddps(self, ops):
        self._packed(ops, lambda x, y: _binary32(_add, x, y))

    def _vsubps(self, ops):
        self._packed(ops, lambda x, y: _binary32(_sub, x, y))

    def _vmulps(self, ops):
        self._packed(ops, lambda x, y: _binary32(_mul, x, y))

    def _vhaddps(self, ops):
        dst, a, b = ops
        x, y = self.lanes(a), self.lanes(b)
        self.put_lanes(dst, [_binary32(_add, x[0], x[1]), _binary32(_add, x[2], x[3]),
                             _binary32(_add, y[0], y[1]), _binary32(_add, y[2], y[3])])

    def _vucomiss(self, ops):
        a, b = self.scalar(ops[0]), self.scalar(ops[1])
        flags = self.uc.reg_read(UX.UC_X86_REG_EFLAGS) & ~0x8D5            # OF SF ZF AF PF CF
        if _nan32(a) or _nan32(b):
            flags |= 0x45
        elif _fv(a) < _fv(b):
            flags |= 0x01
        elif _fv(a) == _fv(b):
            flags |= 0x40
        self.uc.reg_write(UX.UC_X86_REG_EFLAGS, flags)

    def _vcomiss(self, ops):
        self._vucomiss(ops)

    def _vcvttss2si(self, ops):
        dst, src = ops
        self.put_gpr(dst, _cvtt32(self.scalar(src), 8 * dst.size))

    def _vcvtsi2ss(self, ops):
        dst, a, b = ops
        size = b.size
        value = _signed(int.from_bytes(self.read(b, size)[:size], "little"), 8 * size)
        lanes = self.lanes(a)
        lanes[0] = _fb(np.int64(value).astype(np.float32))
        self.put_lanes(dst, lanes)

    def _vcvtsi2sd(self, ops):
        dst, a, b = ops
        size = b.size
        value = _signed(int.from_bytes(self.read(b, size)[:size], "little"), 8 * size)
        self.write(dst, struct.pack("<d", float(value)) + self.read(a)[8:16])

    def _vcvtsd2ss(self, ops):
        dst, a, b = ops
        lanes = self.lanes(a)
        lanes[0] = _cvtsd2ss(_U64.unpack(self.read(b, 8)[:8])[0])
        self.put_lanes(dst, lanes)

    def _scalar64(self, ops, op):
        dst, a, b = ops
        x = _U64.unpack(self.read(a)[:8])[0]
        y = _U64.unpack(self.read(b, 8)[:8])[0]
        self.write(dst, _U64.pack(_binary64(op, x, y)) + self.read(a)[8:16])

    def _vmulsd(self, ops):
        self._scalar64(ops, _mul)

    def _vaddsd(self, ops):
        self._scalar64(ops, _add)

    def _vsubsd(self, ops):
        self._scalar64(ops, _sub)

    def _vdivsd(self, ops):
        self._scalar64(ops, _DIV)

    def _vmovshdup(self, ops):
        x = self.lanes(ops[1])
        self.put_lanes(ops[0], [x[1], x[1], x[3], x[3]])

    def _vmovsldup(self, ops):
        x = self.lanes(ops[1])
        self.put_lanes(ops[0], [x[0], x[0], x[2], x[2]])

    def _vmovlhps(self, ops):
        dst, a, b = ops
        x, y = self.lanes(a), self.lanes(b)
        self.put_lanes(dst, [x[0], x[1], y[0], y[1]])

    def _vmovhlps(self, ops):
        dst, a, b = ops
        x, y = self.lanes(a), self.lanes(b)
        self.put_lanes(dst, [y[2], y[3], x[2], x[3]])

    def _vmovhps(self, ops):
        if len(ops) == 3:
            dst, a, m = ops
            self.write(dst, self.read(a)[:8] + self.read(m, 8)[:8])
        else:
            self.write(ops[0], self.read(ops[1])[8:16])

    def _vmovlps(self, ops):
        if len(ops) == 3:
            dst, a, m = ops
            self.write(dst, self.read(m, 8)[:8] + self.read(a)[8:16])
        else:
            self.write(ops[0], self.read(ops[1])[:8])

    def _vinsertps(self, ops):
        dst, a, b, imm = ops
        control = imm.imm & 0xFF
        lanes = self.lanes(a)
        value = self.lanes(b)[(control >> 6) & 3] if b.kind == "x" else self.scalar(b)
        lanes[(control >> 4) & 3] = value
        for i in range(4):
            if control >> i & 1:
                lanes[i] = 0
        self.put_lanes(dst, lanes)

    def _vextractps(self, ops):
        dst, src, imm = ops
        value = self.lanes(src)[imm.imm & 3]
        if dst.kind == "r":
            self.uc.reg_write(dst.reg, value)                               # zero-extended
        else:
            self.write(dst, _U32.pack(value))

    def _vblendps(self, ops):
        dst, a, b, imm = ops
        if self._wide(ops):
            x, y = self.lanes8(a), self.lanes8(b)
            self.put_lanes8(dst, [y[i] if imm.imm >> i & 1 else x[i] for i in range(8)])
            return
        x, y = self.lanes(a), self.lanes(b)
        self.put_lanes(dst, [y[i] if imm.imm >> i & 1 else x[i] for i in range(4)])

    def _vblendvps(self, ops):
        dst, a, b, mask = ops
        x, y, m = self.lanes(a), self.lanes(b), self.lanes(mask)
        self.put_lanes(dst, [y[i] if m[i] >> 31 else x[i] for i in range(4)])

    def _vpermilps(self, ops):
        dst, src, control = ops
        if self._wide(ops):
            if control.kind != "i":
                raise EmulationError("256-bit vpermilps with a register control")
            x = self.lanes8(src)
            self.put_lanes8(dst, [x[4 * (i // 4) + ((control.imm >> (2 * (i % 4))) & 3)] for i in range(8)])
            return
        x = self.lanes(src)
        if control.kind == "i":
            self.put_lanes(dst, [x[(control.imm >> (2 * i)) & 3] for i in range(4)])
        else:
            c = self.lanes(control)
            self.put_lanes(dst, [x[c[i] & 3] for i in range(4)])

    def _vshufps(self, ops):
        dst, a, b, imm = ops
        x, y, c = self.lanes(a), self.lanes(b), imm.imm
        self.put_lanes(dst, [x[c & 3], x[(c >> 2) & 3], y[(c >> 4) & 3], y[(c >> 6) & 3]])

    def _vunpcklps(self, ops):
        dst, a, b = ops
        x, y = self.lanes(a), self.lanes(b)
        self.put_lanes(dst, [x[0], y[0], x[1], y[1]])

    def _vunpckhps(self, ops):
        dst, a, b = ops
        x, y = self.lanes(a), self.lanes(b)
        self.put_lanes(dst, [x[2], y[2], x[3], y[3]])

    def _vbroadcastss(self, ops):
        value = self.scalar(ops[1])
        self.put_lanes(ops[0], [value] * 4)

    # -- 256-bit lane moves and the integer shuffles of the particle code ------------------------
    def _vinsertf128(self, ops):
        dst, a, b, imm = ops
        lanes = self.lanes8(a)
        lanes[4 * (imm.imm & 1):4 * (imm.imm & 1) + 4] = self.lanes(b)
        self.put_lanes8(dst, lanes)

    def _vextractf128(self, ops):
        dst, src, imm = ops
        half = self.lanes8(src)[4 * (imm.imm & 1):4 * (imm.imm & 1) + 4]
        if dst.kind == "m":
            self.write(dst, _LANES.pack(*half))
        else:
            self.put_lanes(dst, half)

    def _vcmptrueps(self, ops):
        if self._wide(ops):
            self.put_lanes8(ops[0], [0xFFFFFFFF] * 8)
        else:
            self.put_lanes(ops[0], [0xFFFFFFFF] * 4)

    def _vbroadcastsd(self, ops):
        value = self.read(ops[1], 8)[:8]
        self.write(ops[0], value * 4)

    def _vmovddup(self, ops):
        value = self.read(ops[1], 8)[:8]
        self.write(ops[0], value * 2)

    def _vmovapd(self, ops):
        self._move128(ops, True)

    def _vpermilpd(self, ops):
        dst, src, control = ops
        if control.kind != "i":
            raise EmulationError("vpermilpd with a register control")
        q = [self.read(src, 16)[0:8], self.read(src, 16)[8:16]]
        self.write(dst, q[control.imm & 1] + q[(control.imm >> 1) & 1])

    def _vpaddq(self, ops):
        dst, a, b = ops
        x = struct.unpack("<2Q", self.read(a, 16)[:16])
        y = struct.unpack("<2Q", self.read(b, 16)[:16])
        self.write(dst, struct.pack("<2Q", *((x[i] + y[i]) & (2**64 - 1) for i in range(2))))

    def _vpshufd(self, ops):
        dst, src, imm = ops
        x = self.lanes(src)
        self.put_lanes(dst, [x[(imm.imm >> (2 * i)) & 3] for i in range(4)])

    def _vpmovzxdq(self, ops):
        dst, src = ops
        x = _LANES.unpack(self.read(src, 16)[:16]) if src.kind != "m" else struct.unpack("<2I", self.read(src, 8))
        self.put_lanes(dst, [x[0], 0, x[1], 0])

    def _vpextrd(self, ops):
        dst, src, imm = ops
        value = self.lanes(src)[imm.imm & 3]
        if dst.kind == "r":
            self.put_gpr(dst, value)
        else:
            self.write(dst, _U32.pack(value))

    def _vpalignr(self, ops):
        dst, a, b, imm = ops
        joined = self.read(b, 16)[:16] + self.read(a, 16)[:16]
        shift = imm.imm & 0xFF
        self.write(dst, (joined[shift:] + b"\0" * 32)[:16])

    def _vcmpneqss(self, ops):
        self._scalar_binary(ops, lambda x, y: 0xFFFFFFFF if _nan32(x) or _nan32(y) or _fv(x) != _fv(y) else 0)

    def _vroundss(self, ops):
        dst, a, b, imm = ops
        mode = 0 if imm.imm & 4 else imm.imm & 3              # bit 2: MXCSR (round to nearest)
        x = self.scalar(b)
        if _nan32(x):
            value = x | 0x400000
        else:
            f = float(_fv(x))
            if mode == 0:
                r = float(np.rint(np.float64(f)))
            elif mode == 1:
                r = float(np.floor(f))
            elif mode == 2:
                r = float(np.ceil(f))
            else:
                r = float(np.trunc(f))
            value = _fb(F(np.copysign(r, f)))
        lanes = self.lanes(a)
        lanes[0] = value
        self.put_lanes(dst, lanes)

    def _bextr(self, ops):                               # BMI1 (VEX-encoded general-purpose op)
        dst, src, control = ops
        width = 8 * dst.size
        value = int.from_bytes(self.read(src, dst.size)[:dst.size], "little")
        control = int.from_bytes(self.read(control)[:dst.size], "little")
        start, length = control & 0xFF, control >> 8 & 0xFF
        result = 0 if start >= width else (value >> start) & ((1 << min(length, width)) - 1)
        self.put_gpr(dst, result)
        flags = self.uc.reg_read(UX.UC_X86_REG_EFLAGS) & ~0x8D5            # CF = OF = 0
        self.uc.reg_write(UX.UC_X86_REG_EFLAGS, flags | (0x40 if result == 0 else 0))


# ---------------------------------------------------------------------- the machine
def _is_vex(raw):
    index = 0
    while index < len(raw) and raw[index] in (0x66, 0xF2, 0xF3, 0x2E, 0x3E, 0x26, 0x64, 0x65, 0x36, 0x67, 0xF0):
        index += 1
    return index < len(raw) and raw[index] in (0xC4, 0xC5)


class Machine:
    """The eboot image in unicorn, with the code reachable from ``functions`` made runnable."""

    def __init__(self, eboot, functions, *, stubs=None):
        if not available():
            raise EmulationError("unicorn and capstone are required")
        if not isinstance(eboot, bytes) or len(eboot) < IMAGE_OFFSET + 0x1000:
            raise ValueError("Choose the SIFAC eboot.bin.")
        self.image = eboot[IMAGE_OFFSET:IMAGE_OFFSET + IMAGE_END]
        self.uc = uc = unicorn.Uc(unicorn.UC_ARCH_X86, unicorn.UC_MODE_64)
        uc.mem_map(0x1000, IMAGE_END - 0x1000, unicorn.UC_PROT_ALL)
        uc.mem_write(0x1000, self.image[0x1000:])
        uc.mem_map(SCRATCH, 0x200000, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
        uc.mem_map(HEAP, HEAP_SIZE, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
        uc.mem_map(STACK, STACK_SIZE, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
        uc.mem_map(STUBS, 0x10000, unicorn.UC_PROT_ALL)
        uc.mem_write(STUBS, b"\xCC" * 0x10000)
        self.heap = HEAP
        self.vex = VexUnit(uc)
        self.md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
        self.md.detail = True
        self.stubs = {}                    # address -> callable(machine)
        self.vex_ops = {}                  # address -> (mnemonic, ops, size)
        self.code = set()                  # every instruction address that may run
        self.error = None
        self.next_stub = STUBS
        self.vex_executed = 0
        for address, function in (stubs or {}).items():
            self.stub(address, function)
        self._discover(functions)
        uc.hook_add(unicorn.UC_HOOK_INTR, self._interrupt)
        uc.hook_add(unicorn.UC_HOOK_BLOCK, self._block)
        uc.hook_add(unicorn.UC_HOOK_MEM_UNMAPPED | unicorn.UC_HOOK_MEM_PROT, self._fault)
        uc.hook_add(unicorn.UC_HOOK_INSN_INVALID, self._invalid)

    # -- discovery ---------------------------------------------------------------------------
    def _decode(self, address):
        raw = self.image[address:address + 16]
        ins = next(self.md.disasm(raw, address), None)
        if ins is None:
            raise EmulationError(f"cannot decode the eboot at {address:#x}")
        return ins

    def _jump_table(self, run, ins):
        previous = run[-8:-1]
        lea = [p for p in previous if p.mnemonic == "lea" and p.operands[1].mem.base == CX.X86_REG_RIP]
        bound = [p for p in previous if p.mnemonic == "cmp" and p.operands[1].type == CX.X86_OP_IMM]
        if len(lea) != 1 or len(bound) != 1:
            raise EmulationError(f"unresolved indirect jump at {ins.address:#x}")
        table = lea[0].address + lea[0].size + lea[0].operands[1].mem.disp
        return [(table + struct.unpack_from("<i", self.image, table + 4 * i)[0]) & (2**64 - 1)
                for i in range(bound[0].operands[1].imm + 1)]

    def _discover(self, functions):
        allowed = set(functions)
        work, seen, traps = list(functions), {}, set()
        while work:
            address = work.pop()
            run = []
            while address not in seen:
                ins = self._decode(address)
                seen[address] = ins
                run.append(ins)
                mnemonic = ins.mnemonic
                if mnemonic.startswith("j") or mnemonic == "call":
                    operand = ins.operands[0]
                    if operand.type == CX.X86_OP_IMM:
                        target = operand.imm
                        if mnemonic != "call":
                            work.append(target)
                        elif target in self.stubs:
                            pass
                        elif target in allowed:
                            work.append(target)
                        else:
                            traps.add(target)
                    elif mnemonic == "jmp":
                        work.extend(self._jump_table(run, ins))
                    if mnemonic == "jmp":
                        break
                if mnemonic in ("ret", "ud2", "hlt", "int3"):
                    break
                address += ins.size
        for address, ins in seen.items():
            raw = self.image[address:address + ins.size]
            if _is_vex(raw):
                self.vex_ops[address] = (ins.mnemonic, VexUnit.decode(ins), ins.size)
                self.uc.mem_write(address, b"\xCC")
        self.code = set(seen)
        for target in traps - set(self.stubs):
            self.stub(target, self._trap(target))

    @staticmethod
    def _trap(target):
        def trap(machine):
            raise EmulationError(f"the eboot called the unmodeled function {target:#x}")
        return trap

    # -- stubs ---------------------------------------------------------------------------------
    def stub(self, address, function):
        """Replace the function at ``address`` by ``function(machine)``.

        A ret follows, unless the function returns an address to jump to instead.
        """
        self.stubs[address] = function
        self.uc.mem_write(address, b"\xCC")

    def new_stub(self, function):
        """A callable address in the stub page (for vtables)."""
        address = self.next_stub
        self.next_stub += 16
        self.stubs[address] = function
        return address

    # -- hooks ---------------------------------------------------------------------------------
    def _fail(self, error):
        if self.error is None:
            self.error = error
        self.uc.emu_stop()

    def _interrupt(self, uc, number, _):
        try:
            rip = uc.reg_read(UX.UC_X86_REG_RIP)
            if number != 3:
                raise EmulationError(f"interrupt {number} at {rip:#x}")
            address = rip - 1
            vex = self.vex_ops.get(address)
            if vex is not None:
                mnemonic, ops, size = vex
                self.vex.execute(mnemonic, ops, address)
                self.vex_executed += 1
                uc.reg_write(UX.UC_X86_REG_RIP, address + size)
                return
            function = self.stubs.get(address)
            if function is None:
                raise EmulationError(f"int3 at {address:#x}")
            target = function(self)
            if target is not None:                       # a tail jump: the callee returns for us
                uc.reg_write(UX.UC_X86_REG_RIP, target)
                return
            rsp = uc.reg_read(UX.UC_X86_REG_RSP)
            uc.reg_write(UX.UC_X86_REG_RIP, _U64.unpack(bytes(uc.mem_read(rsp, 8)))[0])
            uc.reg_write(UX.UC_X86_REG_RSP, rsp + 8)
        except Exception as error:                      # noqa: BLE001 - reported after emu_start
            self._fail(error)

    def _block(self, uc, address, size, _):
        if address < IMAGE_END and address not in self.code and address not in self.stubs:
            self._fail(EmulationError(f"unmodeled eboot code at {address:#x}"))

    def _fault(self, uc, access, address, size, value, _):
        self._fail(EmulationError(f"memory fault at {address:#x} (rip {uc.reg_read(UX.UC_X86_REG_RIP):#x})"))
        return False

    def _invalid(self, uc):
        self._fail(EmulationError(f"invalid instruction at {uc.reg_read(UX.UC_X86_REG_RIP):#x}"))
        return False

    # -- memory and calls ----------------------------------------------------------------------
    def alloc(self, size, align=16):
        address = (self.heap + align - 1) & -align
        if address + size > HEAP + HEAP_SIZE:
            raise EmulationError("the emulated heap is full")
        self.heap = address + size
        return address

    def write(self, address, data):
        self.uc.mem_write(address, bytes(data))

    def read(self, address, size):
        return bytes(self.uc.mem_read(address, size))

    def u64(self, address):
        return _U64.unpack(self.read(address, 8))[0]

    def arg(self, index):
        return self.uc.reg_read((UX.UC_X86_REG_RDI, UX.UC_X86_REG_RSI, UX.UC_X86_REG_RDX, UX.UC_X86_REG_RCX,
                                 UX.UC_X86_REG_R8, UX.UC_X86_REG_R9)[index])

    def farg(self, index):
        return _fv(self.uc.reg_read(getattr(UX, f"UC_X86_REG_XMM{index}")) & 0xFFFFFFFF)

    def set_return(self, value=None, fvalue=None):
        if value is not None:
            self.uc.reg_write(UX.UC_X86_REG_RAX, value & (2**64 - 1))
        if fvalue is not None:
            self.uc.reg_write(UX.UC_X86_REG_XMM0, _fb(fvalue))

    def call(self, address, *args, floats=(), timeout=120):
        """Call ``address`` with SysV integer and float arguments; return (rax, xmm0 lane 0 as f32).

        ``EmulationError`` when the call does not return within ``timeout`` seconds. (An
        instruction count limit does not work here: unicorn restarts it whenever a hook
        moves RIP, which every patched instruction does.)
        """
        uc = self.uc
        for register, value in zip((UX.UC_X86_REG_RDI, UX.UC_X86_REG_RSI, UX.UC_X86_REG_RDX,
                                    UX.UC_X86_REG_RCX, UX.UC_X86_REG_R8, UX.UC_X86_REG_R9), args):
            uc.reg_write(register, value & (2**64 - 1))
        for index, value in enumerate(floats):
            uc.reg_write(getattr(UX, f"UC_X86_REG_XMM{index}"), _fb(value))
        rsp = STACK + STACK_SIZE - 0x100 - 8
        uc.mem_write(rsp, _U64.pack(RETURN))
        uc.reg_write(UX.UC_X86_REG_RSP, rsp)
        self.error = None
        try:
            uc.emu_start(address, RETURN, timeout=int(timeout * 1_000_000))
        except unicorn.UcError as error:
            raise (self.error or EmulationError(f"unicorn stopped: {error}")) from error
        if self.error is not None:
            raise self.error
        if uc.reg_read(UX.UC_X86_REG_RIP) != RETURN:
            raise EmulationError(f"the call to {address:#x} stopped at {uc.reg_read(UX.UC_X86_REG_RIP):#x}")
        return uc.reg_read(UX.UC_X86_REG_RAX), _fv(uc.reg_read(UX.UC_X86_REG_XMM0) & 0xFFFFFFFF)

    def cover(self, start, stop):
        """Make the code from ``start`` up to ``stop`` (a snippet inside a larger function) runnable.

        The instructions are decoded linearly; ``stop`` itself is never executed (``run`` stops there).
        """
        address = start
        while address < stop:
            ins = self._decode(address)
            if _is_vex(self.image[address:address + ins.size]):
                self.vex_ops[address] = (ins.mnemonic, VexUnit.decode(ins), ins.size)
                self.uc.mem_write(address, b"\xCC")
            self.code.add(address)
            address += ins.size
        if address != stop:
            raise EmulationError(f"{stop:#x} is not an instruction boundary after {start:#x}")
        self.code.add(stop)

    def run(self, start, stop, registers=(), timeout=10):
        """Run covered code from ``start`` until RIP reaches ``stop``; ``registers`` = (unicorn id, value)."""
        uc = self.uc
        for register, value in registers:
            uc.reg_write(register, value)
        self.error = None
        try:
            uc.emu_start(start, stop, timeout=int(timeout * 1_000_000))
        except unicorn.UcError as error:
            raise (self.error or EmulationError(f"unicorn stopped: {error}")) from error
        if self.error is not None:
            raise self.error
        if uc.reg_read(UX.UC_X86_REG_RIP) != stop:
            raise EmulationError(f"the run from {start:#x} stopped at {uc.reg_read(UX.UC_X86_REG_RIP):#x}")


# ---------------------------------------------------------------------- SIFAC functions
EASE = 0x23AE0
POW_APPROX = 0x49D260
COSINE = 0x49CF70                  # (float *x)
SINE = 0x49CE10                    # (float *x)
TRIG_TABLE = 0xE9D238
STACK_GUARD_GOT = 0xC21288
PLT_GUARD_ACQUIRE = 0x5DDCA0
PLT_GUARD_RELEASE = 0x5DDCB0
PLT_STACK_CHK_FAIL = 0x5DDCC0
PLT_SINCOSF = 0x5DDDD0
PLT_LIBC_5DDD90 = 0x5DDD90
EASING_FUNCTIONS = (EASE, POW_APPROX, COSINE, SINE)


def _libc_stubs(sincosf, libc_5ddd90):
    def acquire(machine):
        machine.set_return(1)

    def release(machine):
        machine.write(machine.arg(0), b"\x01")

    def stack_check(machine):
        raise EmulationError("__stack_chk_fail")

    def sincos(machine):
        s, c = sincosf(machine.farg(0))
        machine.write(machine.arg(0), struct.pack("<f", s))
        machine.write(machine.arg(1), struct.pack("<f", c))

    def libc(machine):
        if libc_5ddd90 is None:
            raise EmulationError("the eboot called the libc import 0x5ddd90 (no stand-in given)")
        machine.set_return(fvalue=libc_5ddd90(machine.farg(0)))

    return {PLT_GUARD_ACQUIRE: acquire, PLT_GUARD_RELEASE: release, PLT_STACK_CHK_FAIL: stack_check,
            PLT_SINCOSF: sincos, PLT_LIBC_5DDD90: libc}


def easing_machine(eboot, *, sincosf, libc_5ddd90=None, functions=EASING_FUNCTIONS):
    machine = Machine(eboot, functions, stubs=_libc_stubs(sincosf, libc_5ddd90))
    machine.write(STACK_GUARD_GOT, _U64.pack(SCRATCH))
    machine.write(SCRATCH, _U64.pack(0x1122334455667788))
    return machine


# ---------------------------------------------------------------------- .efx curves and ranges
CURVE_EVALUATE = 0x4BCCB0
RANGE_ROLL = (0x4D9239, 0x4D92E0)        # the lifetime roll inside the particle spawn 0x4d7cf0
_MAX_KEYS = 64


class EfxMachine:
    """The curve evaluator 0x4bccb0 and the range roll snippet of the particle spawn."""

    def __init__(self, eboot, *, sincosf, libc_5ddd90=None):
        self.machine = machine = easing_machine(eboot, sincosf=sincosf, libc_5ddd90=libc_5ddd90,
                                                functions=EASING_FUNCTIONS + (CURVE_EVALUATE,))
        machine.cover(*RANGE_ROLL)
        self.curve = machine.alloc(0x60)
        self.keys = machine.alloc(0x10 * (_MAX_KEYS + 1))
        self.instance = machine.alloc(0x600)            # instance object: rec 0x448 sits at +0x548
        self.state = machine.alloc(16)

    def evaluate(self, keys, t):
        """0x4bccb0 on a curve object whose key vector (+0x48 begin, +0x50 end) holds ``keys``."""
        if len(keys) > _MAX_KEYS:
            raise ValueError("too many keys")
        machine = self.machine
        raw = b"".join(struct.pack("<I", 0xBEEF4444) + F(k.time).tobytes() + F(k.value).tobytes()
                       + struct.pack("<I", k.ease) for k in keys)
        machine.write(self.keys, raw + b"\0" * 0x10)
        machine.write(self.curve + 0x48, _U64.pack(self.keys) + _U64.pack(self.keys + len(raw)))
        return machine.call(CURVE_EVALUATE, self.curve, floats=(t,))[1]

    def roll(self, range_bytes, state):
        """The snippet 0x4d9239..0x4d92e0 on the 0x18-byte range ``range_bytes``; (xmm0, new state).

        The registers the spawn function set up before it: r9 = the instance object, xmm14 = 0
        (0x4d8e19), ebx = 0xf10 (0x4d8f1f) and [rsp + 0x38] = the address of the generator state.
        """
        machine = self.machine
        machine.write(self.instance + 0x548, range_bytes)
        machine.write(self.state, struct.pack("<I", state & 0xFFFFFFFF))
        rsp = STACK + STACK_SIZE - 0x200
        machine.write(rsp + 0x38, _U64.pack(self.state))
        machine.run(RANGE_ROLL[0], RANGE_ROLL[1], ((UX.UC_X86_REG_RSP, rsp), (UX.UC_X86_REG_R9, self.instance),
                                                   (UX.UC_X86_REG_RBX, 0xF10), (UX.UC_X86_REG_YMM14, 0)))
        xmm0 = _fv(machine.uc.reg_read(UX.UC_X86_REG_XMM0) & 0xFFFFFFFF)
        return xmm0, struct.unpack("<I", machine.read(self.state, 4))[0]


# ---------------------------------------------------------------------- the stage DoF object
PARAMS_POINTER = 0xE03B90
CAMERA_ENV_P = 0xE40138
FREE = 0x49EB70
DOF_FUNCTIONS = EASING_FUNCTIONS + (
    0xBFD80,                       # per-frame update
    0xC1C50, 0xC2540, 0xC2560,     # listener, its thunk, the second slot (ret)
    0xC1810,                       # far setter
    0x80B90, 0x80BC0,              # enable, submit
    0x23B9E0,                      # &camera_env P
    0x4AC660, 0x4AB630, 0x4AC500, 0x4AC9F0,     # timeline load, track load, clear, set listener
    0x4ACB00, 0x4ACBD0, 0x4AC0B0, 0x4AC330, 0x503EE0, 0x4AC230,   # seek, advance, query, dispatch
)


class DofMachine:
    """The stage DoF object, its timeline player and the engine reads it makes, in unicorn."""

    GUARD = SCRATCH
    PARAMS = SCRATCH + 0x1000                  # *(0xe03b90); the DoF block is at +0x348
    THIS = SCRATCH + 0x4000                    # the DoF object
    MESSAGE = SCRATCH + 0x6000
    ENTRY = SCRATCH + 0x6100
    HEADER = SCRATCH + 0x6200
    CAMERA = SCRATCH + 0x7000                  # +0x3d4 position, +0x420 fov
    MEMBERS = SCRATCH + 0x8000                 # one 0x100 object per member id 1..63; +0x88 -> MODEL2
    MODEL2 = SCRATCH + 0xC000                  # +0x418a bone index (word)
    MODEL = SCRATCH + 0xD000                   # autofocus model: +0x1c0 -> NODES
    NODES = SCRATCH + 0xE000                   # node 0: +0x28 matrix index, +0x58 -> HOLDER
    HOLDER = SCRATCH + 0xF000                  # +0x40 -> MATRICES
    MATRICES = SCRATCH + 0x10000               # matrix 0: +0x30 translation
    INTEREST = SCRATCH + 0x11000               # the non-null +0xf40
    LISTENER_TABLE = SCRATCH + 0x12000
    PLAYER = SCRATCH + 0x13000
    ALLOCATOR = SCRATCH + 0x14000
    ALLOCATOR_TABLE = SCRATCH + 0x14100
    BLOCKS = ((0xE00, "near_base"), (0xE40, "far_base"), (0xE80, "near_cmd"), (0xEC0, "far_cmd"))

    def __init__(self, eboot, *, sincosf, libc_5ddd90=None):
        stubs = _libc_stubs(sincosf, libc_5ddd90)
        stubs.update({0xB9740: self._member, 0x31500: self._bone, 0xB6C20: self._camera_index,
                      0xB6C80: self._camera, FREE: lambda machine: None})
        self.inputs = None
        self.looked_up = None
        self.m = m = Machine(eboot, DOF_FUNCTIONS, stubs=stubs)
        m.write(STACK_GUARD_GOT, _U64.pack(self.GUARD))
        m.write(self.GUARD, _U64.pack(0x1122334455667788))
        m.write(PARAMS_POINTER, _U64.pack(self.PARAMS))
        for member in range(1, 64):
            m.write(self.MEMBERS + member * 0x100 + 0x88, _U64.pack(self.MODEL2))
        m.write(self.MODEL + 0x1C0, _U64.pack(self.NODES))
        m.write(self.NODES + 0x58, _U64.pack(self.HOLDER))
        m.write(self.HOLDER + 0x40, _U64.pack(self.MATRICES))
        m.write(self.LISTENER_TABLE, _U64.pack(m.new_stub(self._listen)) + _U64.pack(0xC2560))
        self.flare_events = []
        m.write(self.ALLOCATOR, _U64.pack(self.ALLOCATOR_TABLE))
        alloc = m.new_stub(self._alloc)
        release = m.new_stub(self._unexpected_release)
        m.write(self.ALLOCATOR_TABLE, b"".join(_U64.pack(release) for _ in range(16)))
        m.write(self.ALLOCATOR_TABLE + 0x10, _U64.pack(alloc))

    # -- engine stubs --------------------------------------------------------------------
    def _need(self, name):
        value = None if self.inputs is None else getattr(self.inputs, name)
        if value is None:
            raise EmulationError(f"the eboot read {name}, which the test did not give")
        return value

    def _member(self, machine):
        member = _signed(machine.arg(1), 32)
        bones = self._need("member_bones")
        if member in bones and not 1 <= member < 64:
            raise EmulationError("member ids of the emulated stage are 1..63")
        self.looked_up = member if member in bones else None
        machine.set_return(0 if self.looked_up is None else self.MEMBERS + member * 0x100)

    def _bone(self, machine):
        if self.looked_up is None:
            raise EmulationError("bone read without a resolved member")
        out = machine.arg(0)
        bone = self._need("member_bones")[self.looked_up]
        machine.write(out, struct.pack("<4f", *(F(v) for v in bone), 0.0))
        machine.set_return(out)

    def _listen(self, machine):
        """Slot 0 of the listener at this + 8: the flare ops 100/101 stay out of the emulation.

        Their handlers (0xc1cb4, 0xc1d3c) find or create a flare object in the map at
        this + 0xd98 and call the flare code; they do not write the DoF fields
        (this + 0xdd0 .. 0xf54). Every other opcode goes to the real thunk 0xc2540.
        """
        message = machine.arg(1)
        opcode = struct.unpack("<I", machine.read(message + 0x10, 4))[0]
        if opcode in (100, 101):
            self.flare_events.append(opcode)
            return None
        return 0xC2540

    def _camera_index(self, machine):
        machine.set_return(0)

    def _camera(self, machine):
        position = self._need("camera_position")
        fov = self.inputs.camera_fov
        machine.write(self.CAMERA + 0x3D4, struct.pack("<4f", *(F(v) for v in position), 0.0))
        machine.write(self.CAMERA + 0x420, struct.pack("<f", F(0.0 if fov is None else fov)))
        machine.set_return(self.CAMERA)

    def _alloc(self, machine):
        machine.set_return(machine.alloc(machine.arg(1), max(8, machine.arg(2))))

    @staticmethod
    def _unexpected_release(machine):
        raise EmulationError("the timeline released memory through the allocator")

    # -- state ---------------------------------------------------------------------------
    def put_state(self, sim):
        """Write a ``DofSimulator``'s fields into the DoF object (and its params block)."""
        m, this = self.m, self.THIS
        m.write(this, b"\0" * 0x1000)
        m.write(this + 8, _U64.pack(self.LISTENER_TABLE))
        m.write(this + 0x28, _U64.pack(SCRATCH + 0x20000))
        m.write(this + 0x30, _U64.pack(SCRATCH + 0x21000))
        m.write(this + 0xDD0, struct.pack("<6f", *sim.out))
        m.write(this + 0xDE8, struct.pack("<6f", *sim.defaults))
        for offset, name in self.BLOCKS:
            b = getattr(sim, name)
            m.write(this + offset, struct.pack("<14fiBB2x", *b.start, *b.cur, *b.tgt, b.elapsed, b.time, b.curve,
                                               b.changed, b.force))
        m.write(this + 0xF00, struct.pack("<i", sim.member))
        m.write(this + 0xF08, struct.pack("<4f", *sim.offset_far, *sim.offset_near))
        m.write(this + 0xF38, _U64.pack(self.MODEL))
        m.write(this + 0xF48, struct.pack("<f", sim.autofocus_k))
        m.write(this + 0xF4E, bytes([sim.autofocus, sim.near_mode, sim.far_mode, sim.camera_flag]))
        m.write(self.PARAMS, b"\0" * 0x1000)
        m.write(self.PARAMS + 0x368, struct.pack("<6f", *sim.params))
        m.write(self.PARAMS + 0x382, bytes([sim.enable]))

    def state(self):
        """The fields of ``DofSimulator.snapshot`` read from the emulated object."""
        raw = self.m.read(self.THIS, 0x1000)
        state = {"out": struct.unpack_from("<6I", raw, 0xDD0)}
        for offset, name in self.BLOCKS:
            state[name] = struct.unpack_from("<14IiBB", raw, offset)
        state["member"] = struct.unpack_from("<i", raw, 0xF00)[0]
        state["offsets"] = struct.unpack_from("<4I", raw, 0xF08)
        state["autofocus_k"] = struct.unpack_from("<I", raw, 0xF48)[0]
        state["flags"] = tuple(raw[0xF4E:0xF52])
        state["params"] = struct.unpack("<6I", self.m.read(self.PARAMS + 0x368, 24))
        state["enable"] = self.m.read(self.PARAMS + 0x382, 1)[0]
        return state

    def set_inputs(self, inputs, env_p=None):
        """Place a frame's ``FrameInputs`` where the eboot reads them."""
        self.inputs = inputs
        if env_p is not None:
            self.m.write(CAMERA_ENV_P, struct.pack("<12f", *(F(v) for v in env_p)))
        interest = None if inputs is None else inputs.interest_position
        self.m.write(self.THIS + 0xF40, _U64.pack(0 if interest is None else self.INTEREST))
        if interest is not None:
            self.m.write(self.MATRICES + 0x30, struct.pack("<3f", *(F(v) for v in interest)))

    # -- calls ---------------------------------------------------------------------------
    def command(self, opcode, payload):
        """Call the listener 0xc1c50 with one event."""
        m = self.m
        m.write(self.HEADER, struct.pack("<IIHHI", 0, 1, opcode, len(payload), 0) + payload)
        m.write(self.ENTRY, _U64.pack(self.HEADER))
        m.write(self.MESSAGE, b"\0" * 0x20)
        m.write(self.MESSAGE + 8, _U64.pack(self.ENTRY))
        m.write(self.MESSAGE + 0x10, struct.pack("<I", opcode))
        m.call(0xC1C50, self.THIS, self.MESSAGE)

    def update(self, dt):
        self.m.call(0xBFD80, self.THIS, floats=(dt,))

    def load_timeline(self, raw, mask=1):
        """0x4ac660(player, raw, mask) then 0x4ac9f0(player, this + 8)."""
        m = self.m
        m.write(self.PLAYER, _U64.pack(self.ALLOCATOR) + b"\0" * 0xF8)
        data = m.alloc(len(raw), 16)
        m.write(data, raw)
        loaded, _ = m.call(0x4AC660, self.PLAYER, data, mask)
        if loaded & 0xFF != 1:
            raise EmulationError("the eboot did not load the timeline")
        m.call(0x4AC9F0, self.PLAYER, self.THIS + 8)

    def seek(self, mode, time):
        self.m.call(0x4ACB00, self.PLAYER, mode, floats=(time,))

    def advance(self, time):
        self.m.call(0x4ACBD0, self.PLAYER, floats=(time,))

    def tracks(self):
        """(prev bits, cur bits, index, stopped) of every track."""
        m = self.m
        base, count = m.u64(self.PLAYER + 0x10), struct.unpack("<I", m.read(self.PLAYER + 0x18, 4))[0]
        out = []
        for index in range(count):
            raw = m.read(base + index * 0xB0, 0xB0)
            out.append((struct.unpack_from("<I", raw, 0x58)[0], struct.unpack_from("<I", raw, 0x5C)[0],
                        struct.unpack_from("<i", raw, 0x40)[0], raw[0x60]))
        return out
