"""The easing library of the SIFAC PS4 eboot (CUSA24620), in exact float32.

Every arithmetic step below is one IEEE binary32 operation in the same order as
the eboot's SSE code; ``numpy.float32`` scalars round after each step exactly
like ``addss``/``mulss``/``divss``/``sqrtss``. The one difference is which NaN an
add or a multiply of two NaNs returns (numpy: the second operand, SSE: the
first); ``addss``/``mulss`` below give the SSE result where two different NaNs
can meet (the easing curves never combine two, so they use plain numpy). NaN
bits assume an x86-64 host (default NaN 0xffc00000). Addresses are eboot virtual
addresses (file offset - 0x59f0). The DoF transitions (``sifac_stage_dof_schedule``)
and the ``.efx`` curves (``sifac_efx_v0805``) share these functions.

Proven from the eboot code, and checked against the eboot's own machine code by
``tests/test_sifac_ps4_easing.py`` (unicorn emulation, when the eboot is given):

- ``ease`` = 0x23ae0(t, id): t <= 0 gives 0, t >= 1 gives 1, ids 1..25 go through
  the jump table 0x5e3c68, every other id (0, 26.., negative) returns t. A NaN t
  passes both range checks (unordered compares) and reaches the formula.
- ``pow_approx`` = 0x49d260(x, y), the eboot's own bit-trick power used by the
  expo curves (10..12).
- ``TrigTable`` = the lazily built 257-entry table behind 0x49cf70 (cosine) and
  0x49ce10 (sine): ``n = trunc(x * 683565248)``, entry ``(n >> 24) & 255``,
  ``frac = n & 0xffffff``, linear interpolation in f32.

Not proven, therefore explicit:

- The table is built with the PS4 libc ``sincosf`` (PLT 0x5dddd0), whose output
  bits are not available. FreeBSD msun ``sinf``/``cosf`` (what the PS4 libc
  derives from) give the correctly rounded value for all 258 table angles, so
  the default table uses them; ``TrigTable(sincosf=...)`` takes another source.
- The elastic curves (19..21) call the PS4 libc import at PLT 0x5ddd90 (one f32
  argument, used like ``exp2f``). Its identity and output bits are not proven,
  so ``ease`` refuses those ids unless the caller passes ``libc_5ddd90``.

Curve names follow R8 section 1.6: 1..24 are sine, quad, cubic, expo, bounce,
circ, elastic and back, each as in, out, inout; 25 holds the start value.
"""
import math
import struct

import numpy as np


F = np.float32
_ONE = F(1.0)
_ZERO = F(0.0)
_HALF = F(0.5)
_NEG_ONE = F(-1.0)
_HALF_PI = F(1.5707963705062866)    # 0x5e3c24 (0x3fc90fdb)
_TRIG_SCALE = F(683565248.0)        # 0x636774 (0x4e22f983)
_FRAC_SCALE = F(2.0 ** -24)         # 0x636778 (0x33800000)
_POW_BIAS = F(1065353216.0)         # 0x636784 (0x4e7e0000)
_TABLE_STEP = 0.00390625            # double constants of the table build (0x49cead/0x49ceb5)
_TABLE_TWO_PI = 6.2831854820251465
# Constants of 0x23ae0 (0x5e3bd0..0x5e3c24), by value.
_BACK_A = F(2.701580047607422)      # 0x5e3bdc
_BACK_B = F(-1.7015800476074219)    # 0x5e3be0
_TEN = F(10.0)                      # 0x5e3be4
_ELASTIC_SHIFT = F(-0.07500000298023224)   # 0x5e3be8
_PI = F(3.1415927410125732)         # 0x5e3bec
_ELASTIC_PERIOD = F(0.30000001192092896)   # 0x5e3bf0
_NEG_HALF = F(-0.5)                 # 0x5e3bf4
_TWO = F(2.0)                       # 0x5e3c20
_BOUNCE_K = F(7.5625)               # 0x5e3c1c
# Bounce pieces: (upper bound, shift, constant) as the code tests them in order.
_B1 = F(0.3636363744735718)         # 0x5e3bf8
_B2 = F(0.7272727489471436)         # 0x5e3bfc
_B3 = F(0.9090909361839294)         # 0x5e3c00
_S2, _C2 = F(-0.5454545617103577), F(0.75)        # 0x5e3c14 / 0x5e3c18
_S3, _C3 = F(-0.8181818127632141), F(0.9375)      # 0x5e3c0c / 0x5e3c10
_S4, _C4 = F(-0.9545454382896423), F(0.984375)    # 0x5e3c04 / 0x5e3c08

EASE_NAMES = {
    0: "linear", 1: "sine_in", 2: "sine_out", 3: "sine_inout", 4: "quad_in", 5: "quad_out", 6: "quad_inout",
    7: "cubic_in", 8: "cubic_out", 9: "cubic_inout", 10: "expo_in", 11: "expo_out", 12: "expo_inout",
    13: "bounce_in", 14: "bounce_out", 15: "bounce_inout", 16: "circ_in", 17: "circ_out", 18: "circ_inout",
    19: "elastic_in", 20: "elastic_out", 21: "elastic_inout", 22: "back_in", 23: "back_out", 24: "back_inout",
    25: "step_hold",
}
LIBC_EASES = frozenset((19, 20, 21))


class UnprovenLibcError(ValueError):
    """An ease needs a PS4 libc result that is not available from the source."""


def f32_bits(value):
    """The binary32 bit pattern of ``value``."""
    return struct.unpack("<I", struct.pack("<f", F(value)))[0]


def f32_from_bits(bits):
    return np.frombuffer(struct.pack("<I", bits & 0xFFFFFFFF), "<f4")[0]


def quiet_nan(value):
    """A NaN as SSE returns it from an operand: the quiet bit (22) set, the rest kept."""
    return f32_from_bits(f32_bits(value) | 0x400000)


def addss(a, b):
    """``addss a, b``: when both operands are NaN, SSE returns the first one (quieted).

    numpy's scalar ``+`` (like its ``*``) returns the second there, so the eboot's
    adds of two values that may both be NaN go through this helper.
    """
    if a != a and b != b:
        return quiet_nan(a)
    return F(F(a) + F(b))


def mulss(a, b):
    """``mulss a, b``: the first NaN operand wins, as in ``addss``."""
    if a != a and b != b:
        return quiet_nan(a)
    return F(F(a) * F(b))


def int32(value):
    """Reinterpret the low 32 bits of an integer as a signed int32."""
    value &= 0xFFFFFFFF
    return value - (1 << 32) if value & 0x80000000 else value


def cvttss2si32(value):
    """``cvttss2si r32``: truncate; NaN or out of range gives -2^31."""
    value = float(value)
    if not math.isfinite(value) or not -2147483648 <= math.trunc(value) <= 2147483647:
        return -2147483648
    return math.trunc(value)


def cvttss2si64(value):
    """``cvttss2si r64``: truncate; NaN or out of range gives -2^63."""
    value = float(value)
    if not math.isfinite(value) or not -9223372036854775808 <= math.trunc(value) <= 9223372036854775807:
        return -9223372036854775808
    return math.trunc(value)


# ---------------------------------------------------------------------- sincosf
# FreeBSD msun sinf/cosf (k_sinf.c, k_cosf.c, s_sinf.c, s_cosf.c) for |x| <= 9pi/4,
# which covers every table angle (0 .. 257/256 * 2pi).
_COS_C0 = float.fromhex("-0x1ffffffd0c5e81p-54")
_COS_C1 = float.fromhex("0x155553e1053a42p-57")
_COS_C2 = float.fromhex("-0x16c087e80f1e27p-62")
_COS_C3 = float.fromhex("0x199342e0ee5069p-68")
_SIN_S1 = float.fromhex("-0x15555554cbac77p-55")
_SIN_S2 = float.fromhex("0x111110896efbb2p-59")
_SIN_S3 = float.fromhex("-0x1a00f9e2cae774p-65")
_SIN_S4 = float.fromhex("0x16cd878c3b46a7p-71")
_PIO2 = [k * (math.pi / 2) for k in range(5)]


def _kcos(x):
    z = x * x
    w = z * z
    r = _COS_C2 + z * _COS_C3
    return F(((1.0 + z * _COS_C0) + w * _COS_C1) + (w * z) * r)


def _ksin(x):
    z = x * x
    w = z * z
    r = _SIN_S3 + z * _SIN_S4
    s = z * x
    return F((x + s * (_SIN_S1 + z * _SIN_S2)) + s * w * r)


def msun_cosf(value):
    x = float(F(value))
    hx = struct.unpack("<i", struct.pack("<f", x))[0]
    ix = hx & 0x7FFFFFFF
    if ix <= 0x3F490FDA:
        if ix < 0x39800000 and int(x) == 0:
            return _ONE
        return _kcos(x)
    if ix <= 0x407B53D1:
        if ix > 0x4016CBE3:
            return -_kcos(x + (-_PIO2[2] if hx > 0 else _PIO2[2]))
        return _ksin(_PIO2[1] - x) if hx > 0 else _ksin(x + _PIO2[1])
    if ix <= 0x40E231D5:
        if ix > 0x40AFEDDF:
            return _kcos(x + (-_PIO2[4] if hx > 0 else _PIO2[4]))
        return _ksin(x - _PIO2[3]) if hx > 0 else _ksin(-_PIO2[3] - x)
    raise ValueError("msun_cosf here covers |x| <= 9pi/4 only.")


def msun_sinf(value):
    x = float(F(value))
    hx = struct.unpack("<i", struct.pack("<f", x))[0]
    ix = hx & 0x7FFFFFFF
    if ix <= 0x3F490FDA:
        if ix < 0x39800000 and int(x) == 0:
            return F(x)
        return _ksin(x)
    if ix <= 0x407B53D1:
        if ix <= 0x4016CBE3:
            return _kcos(x - _PIO2[1]) if hx > 0 else -_kcos(x + _PIO2[1])
        return _ksin((_PIO2[2] if hx > 0 else -_PIO2[2]) - x)
    if ix <= 0x40E231D5:
        if ix <= 0x40AFEDDF:
            return -_kcos(x - _PIO2[3]) if hx > 0 else _kcos(x + _PIO2[3])
        return _ksin(x + (-_PIO2[4] if hx > 0 else _PIO2[4]))
    raise ValueError("msun_sinf here covers |x| <= 9pi/4 only.")


def msun_sincosf(value):
    return msun_sinf(value), msun_cosf(value)


def table_angle(index):
    """Angle ``index`` of the table build: (float)((double)index * (1/256) * 2pi_f32)."""
    return F((float(index) * _TABLE_STEP) * _TABLE_TWO_PI)


# ---------------------------------------------------------------------- 0x49cf70 / 0x49ce10
class TrigTable:
    """The 257 entries (sin, dsin, cos, dcos) at 0xe9d238, built at first use."""

    def __init__(self, sincosf=None):
        sincosf = sincosf or msun_sincosf
        self.sincosf = sincosf
        entries = []
        for index in range(257):
            s0, c0 = (F(v) for v in sincosf(table_angle(index)))
            s1, c1 = (F(v) for v in sincosf(table_angle(index + 1)))
            entries.append((s0, F(s1 - s0), c0, F(c1 - c0)))
        self.entries = tuple(entries)

    def _lookup(self, x):
        n = cvttss2si64(F(F(x) * _TRIG_SCALE)) & 0xFFFFFFFFFFFFFFFF
        return (n >> 24) & 0xFF, F(n & 0xFFFFFF)

    def cos(self, x):
        """0x49cf70(&x): c + (dc * frac) * 2^-24."""
        with np.errstate(all="ignore"):
            index, frac = self._lookup(x)
            _, _, c, dc = self.entries[index]
            return F(c + F(F(dc * frac) * _FRAC_SCALE))

    def sin(self, x):
        """0x49ce10(&x): s + (ds * frac) * 2^-24 (same lookup, sine lanes)."""
        with np.errstate(all="ignore"):
            index, frac = self._lookup(x)
            s, ds, _, _ = self.entries[index]
            return F(s + F(F(ds * frac) * _FRAC_SCALE))

    def raw_bytes(self):
        """The table as the eboot stores it (257 x 16 bytes)."""
        return b"".join(struct.pack("<4f", *entry) for entry in self.entries)


_DEFAULT_TABLE = None


def trig_table():
    """The default table (msun sincosf); see the module notes."""
    global _DEFAULT_TABLE
    if _DEFAULT_TABLE is None:
        _DEFAULT_TABLE = TrigTable()
    return _DEFAULT_TABLE


# ---------------------------------------------------------------------- 0x49d260
def pow_approx(x, y):
    """0x49d260(x, y): x**int(|y|) by squaring times a bit-trick 2**(frac*log2 x).

    The eboot loops forever when int(|y|) is out of int32 range or y is NaN; this
    raises instead.
    """
    with np.errstate(all="ignore"):
        return _pow_approx(F(x), F(y))


def _pow_approx(x, y):
    k = F(int32(f32_bits(x) + 0xC0800000))              # vmovd ; add ; vcvtsi2ss
    a = F(-y) if y < _ZERO else y                       # vcmpltss + vblendvps
    n = cvttss2si32(a)
    frac = F(F(a - F(n)) * k)
    m = cvttss2si32(F(frac + _POW_BIAS))
    acc = _ONE
    base = x
    if n < 0:
        raise ValueError("0x49d260 does not terminate for this exponent.")
    while n:
        if n & 1:
            acc = F(base * acc)
        base = F(base * base)
        n >>= 1
    result = F(acc * f32_from_bits(m))
    if _ZERO > y:
        result = F(_ONE / result)
    return result


# ---------------------------------------------------------------------- 0x23ae0
def _bounce_core(x):
    """The shared bounce piece: pick (shift, constant) by x, then c + x'*(x'*7.5625)."""
    if _B1 > x:
        constant = _ZERO
    elif _B2 > x:
        x, constant = F(x + _S2), _C2
    elif _B3 > x:
        x, constant = F(x + _S3), _C3
    else:
        x, constant = F(x + _S4), _C4
    return F(constant + F(x * F(x * _BOUNCE_K)))


def _elastic_wave(x, table, libc):
    """libc(x*10) and sinT(((x - 0.075) * 2) * pi / 0.3), as 19..21 compute them."""
    amplitude = F(libc(F(x * _TEN)))
    angle = F(x + _ELASTIC_SHIFT)
    angle = F(angle + angle)
    angle = F(F(angle * _PI) / _ELASTIC_PERIOD)
    return amplitude, table.sin(angle)


def ease(t, ease_id, *, table=None, libc_5ddd90=None):
    """0x23ae0(t, ease_id) in exact f32."""
    with np.errstate(all="ignore"):
        return _ease(F(t), int(ease_id), table or trig_table(), libc_5ddd90)


def _ease(t, ease_id, table, libc):
    if _ZERO >= t:                       # 0x23b03 (NaN falls through)
        return _ZERO
    if t >= _ONE:                        # 0x23b15
        return _ONE
    case = (ease_id - 1) & 0xFFFFFFFF    # dec edi; cmp edi, 0x18; ja -> linear
    if case > 0x18:
        return t
    eid = case + 1
    if eid == 1:                         # 0x23b32
        return F(_ONE - table.cos(F(t * _HALF_PI)))
    if eid == 2:                         # 0x23b62 -> 0x24384
        c = table.cos(F(F(_ONE - t) * _HALF_PI))
        return F(F(c + _NEG_ONE) + _ONE)
    if eid == 3:                         # 0x23b89
        tt = F(t + t)
        if _HALF > t:
            return F(F(_ONE - table.cos(F(tt * _HALF_PI))) * _HALF)
        c = table.cos(F(F(_ONE - F(tt + _NEG_ONE)) * _HALF_PI))      # 0x2408d
        return F(F(F(F(c + _NEG_ONE) + _ONE) * _HALF) + _HALF)       # 0x2424d
    if eid == 4:                         # 0x23bc2
        return F(t * t)
    if eid == 5:                         # 0x23bcb
        a = F(_ONE - t)
        return F(_ONE - F(a * a))
    if eid == 6:                         # 0x23be4
        tt = F(t + t)
        if _HALF > t:
            return F(F(tt * tt) * _HALF)
        a = F(_ONE - F(tt + _NEG_ONE))   # 0x240c4 -> 0x24296 -> 0x243f4
        return F(F(F(_ONE - F(a * a)) * _HALF) + _HALF)
    if eid == 7:                         # 0x23c0b
        return F(F(t * t) * t)
    if eid == 8:                         # 0x23c18
        a = F(_ONE - t)
        return F(_ONE - F(a * F(a * a)))
    if eid == 9:                         # 0x23c35
        tt = F(t + t)
        if _HALF > t:
            return F(F(tt * F(tt * tt)) * _HALF)
        a = F(_ONE - F(tt + _NEG_ONE))   # 0x240e1
        return F(F(F(_ONE - F(a * F(a * a))) * _HALF) + _HALF)
    if eid == 10:                        # 0x23c60
        if t == _ZERO:
            return _ZERO
        return pow_approx(_TWO, F(F(t + _NEG_ONE) * _TEN))
    if eid == 11:                        # 0x23ca0
        u = F(_ONE - t)
        p = _ZERO if u == _ZERO else pow_approx(_TWO, F(F(u + _NEG_ONE) * _TEN))
        return F(_ONE - p)
    if eid == 12:                        # 0x23ce6
        tt = F(t + t)
        if _HALF > t:
            if tt == _ZERO:
                return _ZERO
            return F(pow_approx(_TWO, F(F(tt + _NEG_ONE) * _TEN)) * _HALF)
        u = F(_ONE - F(tt + _NEG_ONE))   # 0x24102
        p = _ZERO if u == _ZERO else pow_approx(_TWO, F(F(u + _NEG_ONE) * _TEN))
        return F(F(F(_ONE - p) * _HALF) + _HALF)
    if eid == 13:                        # 0x23d36 -> 0x2434b
        return F(_ONE - _bounce_core(F(_ONE - t)))
    if eid == 14:                        # 0x23d7f -> 0x24374 -> 0x24384
        b = _bounce_core(F(F(t + _NEG_ONE) + _ONE))
        return F(F(b + _NEG_ONE) + _ONE)
    if eid == 15:                        # 0x23dcc
        tt = F(t + t)
        if _HALF > t:                    # -> 0x243a6
            return F(F(_ONE - _bounce_core(F(_ONE - tt))) * _HALF)
        x = F(F(F(tt + _NEG_ONE) + _NEG_ONE) + _ONE)                  # 0x24160 -> 0x243d4
        b = F(F(_bounce_core(x) + _NEG_ONE) + _ONE)
        return F(F(b * _HALF) + _HALF)
    if eid == 16:                        # 0x23e2b
        return F(_ONE - np.sqrt(F(_ONE - F(t * t))))
    if eid == 17:                        # 0x23e48 -> 0x243f8
        a = F(_ONE - t)
        s = np.sqrt(F(_ONE - F(a * a)))
        return F(F(s + _NEG_ONE) + _ONE)
    if eid == 18:                        # 0x23e6d
        tt = F(t + t)
        if _HALF > t:                    # -> 0x23e97
            return F(F(_ONE - np.sqrt(F(_ONE - F(tt * tt)))) * _HALF)
        a = F(_ONE - F(tt + _NEG_ONE))   # 0x241b5 -> 0x243f4
        s = F(F(np.sqrt(F(_ONE - F(a * a))) + _NEG_ONE) + _ONE)
        return F(F(s * _HALF) + _HALF)
    if eid in LIBC_EASES:
        if libc is None:
            raise UnprovenLibcError(
                f"Ease {eid} ({EASE_NAMES[eid]}) calls the PS4 libc import at PLT 0x5ddd90, whose results "
                "are not available from the source; pass libc_5ddd90 to evaluate it.")
        if eid == 19:                    # 0x23ea8
            amplitude, wave = _elastic_wave(F(t + _NEG_ONE), table, libc)
            return F(-F(wave * amplitude))
        if eid == 20:                    # 0x23f08
            amplitude, wave = _elastic_wave(F(F(_ONE - t) + _NEG_ONE), table, libc)
            return F(F(F(wave * amplitude) + _ZERO) + _ONE)
        tt = F(t + t)                    # 0x23f7c
        x = F(tt + _NEG_ONE)
        if _HALF > t:
            amplitude, wave = _elastic_wave(x, table, libc)
            return F(F(wave * amplitude) * _NEG_HALF)
        amplitude, wave = _elastic_wave(F(F(_ONE - x) + _NEG_ONE), table, libc)  # 0x241e6
        v = F(F(F(wave * amplitude) + _ZERO) + _ONE)
        return F(F(v * _HALF) + _HALF)
    if eid == 22:                        # 0x23ff2
        return F(F(t * t) * F(F(t * _BACK_A) + _BACK_B))
    if eid == 23:                        # 0x2400f
        a = F(_ONE - t)
        return F(_ONE - F(F(a * a) * F(F(a * _BACK_A) + _BACK_B)))
    if eid == 24:                        # 0x2403c
        tt = F(t + t)
        if _HALF > t:
            return F(F(F(tt * tt) * F(F(tt * _BACK_A) + _BACK_B)) * _HALF)
        a = F(_ONE - F(tt + _NEG_ONE))   # 0x2426a -> 0x24296 -> 0x243f4
        v = F(_ONE - F(F(a * a) * F(F(a * _BACK_A) + _BACK_B)))
        return F(F(v * _HALF) + _HALF)
    # 25 (0x24077): cmpltss t, 1 ; andnps -> 0 while t < 1 (NaN gives 1).
    return _ZERO if t < _ONE else _ONE
