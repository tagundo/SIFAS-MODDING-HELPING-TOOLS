"""Deterministic offline simulator of one SIFAC v0805 effect instance (``.efxa``), in exact f32.

This is a line-by-line transcription of the eboot's effect and particle code for the paths it
supports. Every step names its eboot address. ``tests/test_sifac_efx_sim.py`` runs the same effect
through the eboot's own code (``tests/sifac_efx_sim_unicorn.py``) and compares the state field by
field.

Transcribed and differentially tested:
  * the effect object: play 0x41d140 (state 0 only; the top-level emitters whose record +0x20 is
    1), stop 0x41d4d0 (state 1 only, state 0 -> 3: stop every emitter, play the record +0x20 = 0
    ones, then the fade of the effect alpha +0x98 over the given duration, state 2), and the update
    0x41d700 by state (jump table 0x638540): the tick 0x41d8f0 (the emitters, then state 4 once
    every top-level emitter is in state 3, 0x41ea43), the fade 0x41d750 (alpha byte +0x6f), the
    state 4 -> 5 -> 6 steps 0x41d7d7 / 0x41d80f; finished = is_finished 0x41d690 (state 4..6);
  * emitter start 0x4d74a0 (life, delay, count slot, constants, emit direction, +0x540 roll),
    play 0x4d6bc0 (a playing emitter is not restarted: the retrigger guard at 0x4d6bc7; a stopped
    one whose life slot base is 0 is not played again, 0x4d6bd5), stop 0x4d6e20 (rdx = 0:
    infinite emitters stop emitting, finite ones run on; each particle's stop 0x4e0920 kills
    infinite-life particles; record +0x24 mode 1 / 2 stops / kills), tick 0x4d58c0 (delay, age,
    life, the emission cycle, rate, accumulator, spawn count, wait),
  * spawn 0x4d7cf0 for the point emitter (shape 0), with the cone / azimuth quaternion,
    the lifetime roll, the rotation block, the speed roll, the radial term and the modifier inits,
  * modifiers decay (0x4bf750 / 0x4bf940), gravity (0x4bfb70 / 0x4bfc30), wind (0x4bfdc0 / 0x4bfde0),
  * particle update 0x4dd120: state machine, life, the group-1 curves of jump table 0x638e50 that
    feed motion and rotation, the group-3 alpha curve 0x300, the rotation block 0x4dfd66..0x4e000f,
    motion 0x4e0351..0x4e0635 and death 0x4dd216..0x4dd57c,
  * opt-in (``render=True``): the particle colour +0x2fc..+0x308 (0x4def51: the spawn colour
    0x4d963f..0x4d965a with the alpha slot fed by curve 0x300, 0x4decae) and size +0x150..+0x158
    (0x4dfcea: 0x4cc760 on the scale slots +0x188 / +0x1a0 / +0x1b8 / +0x1d0, which spawn sets
    from record 0x155c / 0x1514 / 0x152c / 0x1544 and curves 0x100..0x103 overwrite). These are
    the values the particle holds after its update; how the draw combines them with the effect
    colour (+0x68.., the alpha byte +0x6f) is not traced here.

Not the eboot (stated, not hidden):
  * the shared generator's state when an effect starts is runtime state: the caller gives a seed
    (0x41d140 copies the root's generator from a global when root +0x360 is 0; not modelled);
  * the frame clock is dt = 1 frame and dt2 = 1/60 s, the effect transform is the identity; the
    effect tick's other work (colour, clock clamp, the skip paths 0x41de6d / 0x41deda / 0x41e42a)
    is not modelled; the visibility mask root +0x31c (vt+0x28, 0x4d4b90) is taken as all set;
  * the effect alpha byte starts at 0xff: the colour global 0xe8bc90 that the constructor 0x41eaa0
    copies is 0xffffffff after the static initializer 0x42a970 (0x42a9bf);
  * bss globals 0xeae294.. hold what the static initializer 0x49d2e0 stores (zero, one, the axes).

Anything outside the supported paths raises ``Unsupported`` with the branch address that decided it,
when the ``Effect`` is built. That includes the emitter's own local transform (record 0x27c..0x3a8,
emitter +0xb0; 0x4d1d90 / 0x4d2410 / 0x4d2920) unless it is the identity, since the simulator takes
the emitter matrix as the identity. Of the 330 original effects, 4 are supported at the time of
writing (ef_005_cracker, ef_016_starcracker, ef_089_cybermon_off, ef_140_mon); the emitter shapes
of jump table 0x638da8 are the largest gap.
"""

import math
import struct
from typing import NamedTuple

import numpy as np

from webtools.core import sifac_efx_v0805 as efx
from webtools.core import sifac_ps4_easing as easing

INSTANCE = 0x100            # instance object offset of record byte 0 (record copied to obj+0x100)
_F = np.float32


class Unsupported(ValueError):
    """The effect takes an eboot path this simulator does not transcribe (the message names it)."""


def f(x):
    """Round a Python float to f32 (one IEEE operation in double then rounded is exact for
    + - * / sqrt of f32 operands: double has more than 2 * 24 + 2 bits)."""
    with np.errstate(all="ignore"):
        return float(_F(x))


def from_bits(u):
    return struct.unpack("<f", struct.pack("<I", u & 0xFFFFFFFF))[0]


def add(a, b): return f(a + b)
def sub(a, b): return f(a - b)
def mul(a, b): return f(a * b)


def div(a, b):
    with np.errstate(all="ignore"):
        return float(_F(a) / _F(b))


def sqrt(a):
    with np.errstate(all="ignore"):
        return float(np.sqrt(_F(a)))


def minss(a, b):            # vminss a, b: a < b ? a : b
    return a if a < b else b


def maxss(a, b):            # vmaxss a, b: a > b ? a : b
    return a if a > b else b


def cvtt(a):                # vcvttss2si: truncate, out of range -> 0x80000000
    if not math.isfinite(a) or not -2147483648.0 <= a < 2147483648.0:
        return -2147483648
    return int(a)


def floor32(a):
    with np.errstate(all="ignore"):
        return float(np.floor(_F(a)))


def ceil32(a):
    with np.errstate(all="ignore"):
        return float(np.ceil(_F(a)))


RAND_SCALE = 3.0517578125e-05           # 0x636a10 (2^-15)
PERCENT = from_bits(0x3C23D70A)         # 0x636a3c
DEG = from_bits(0x3C8EFA36)             # 0x636a20 (0.0174532942)
TWO_PI = from_bits(0x40C90FDB)          # 0x636a40
HALF = 0.5
EPS5 = from_bits(0x3727C5AC)            # 0x636a48 (1e-5)
RATE_EPS = from_bits(0x358637BD)        # 0x6369d0 (1e-6)
DT2 = from_bits(0x3C888889)             # 1/60: the harness clock, also 0x636a44


class Stream:
    """The particle generator: state = state * 0x343fd + 0x269ec3; a draw is bits 16..30."""

    def __init__(self, state):
        self.state = state & 0xFFFFFFFF
        self.draws = 0

    def next15(self):
        self.state = (self.state * 0x343FD + 0x269EC3) & 0xFFFFFFFF
        self.draws += 1
        return (self.state >> 16) & 0x7FFF

    def signed(self):
        """r = 2 * n * 2^-15 - 1 (vcvtsi2ss; vmulss 0x38000000; vaddss r, r; vaddss -1)."""
        r = f(self.next15() * RAND_SCALE)
        return add(add(r, r), -1.0)

    def unit(self):
        """n * 2^-15 in [0, 1) (0x4d9060, 0x4da4bd)."""
        return f(self.next15() * RAND_SCALE)


def slot_value(base, var, flags, low, high, r):
    """The range expression shared by every slot and roll (e.g. 0x4d76fd..0x4d774f).

    var == 0 returns base and skips the clamps (vucomiss; jne / jnp)."""
    if var == 0.0:
        return base
    spread = mul(var, r)
    if flags & 1:
        spread = mul(mul(spread, base), PERCENT)
    value = add(spread, base)
    if flags & 2 and low > value:
        value = low
    if flags & 4 and value > high:
        value = high
    return value


class Record:
    """Instance record access by INSTANCE offset (record offset + 0x100), as the eboot reads it."""

    def __init__(self, node):
        self.node, self.raw = node, bytes(node.raw)

    def f(self, offset):
        return struct.unpack_from("<f", self.raw, offset - INSTANCE)[0]

    def u(self, offset):
        return struct.unpack_from("<I", self.raw, offset - INSTANCE)[0]

    def i(self, offset):
        return struct.unpack_from("<i", self.raw, offset - INSTANCE)[0]

    def b(self, offset):
        return self.raw[offset - INSTANCE]

    def range(self, offset):
        """(base, var, flags, low, high) of the 0x18-byte range at ``offset``."""
        return self.f(offset), self.f(offset + 4), self.u(offset + 0xC), self.f(offset + 0x10), self.f(offset + 0x14)

    def roll(self, offset, stream, base=None):
        b, var, flags, low, high = self.range(offset)
        if base is not None:
            b = base
        if var == 0.0:
            return b
        return slot_value(b, var, flags, low, high, stream.signed())


# Seed fields read by init 0x4d52b0 (instance offsets). Any nonzero seed gives the emitter a
# private stream; only the shared stream is transcribed.
SEED_FIELDS = (0x108, 0x200, 0x1B8, 0x1D0, 0x1E8, 0x278, 0x25C, 0x1664, 0x161C, 0x1634, 0x164C,
               0x1544, 0x155C, 0x1574, 0x158C, 0x15A4, 0x15BC, 0x15D4, 0x15EC, 0x1604)
SUPPORTED_MODIFIERS = {0: "decay", 1: "gravity", 2: "wind"}


# The emitter's local transform groups (instance offsets of the record slots), enabled by bit 0 / 1 /
# 2 of record 0x38c (0x4d24e1), and the slot value that keeps the transform the identity.
TRANSFORM_GROUPS = ((1, "position", (0x37C, 0x394, 0x3AC), 0.0),
                    (2, "rotation", (0x3C4, 0x3DC, 0x3F4), 0.0),
                    (4, "scale", (0x40C, 0x424, 0x43C), 1.0))


def check_supported(record, *, render=False):
    """Raise ``Unsupported`` for the record fields that take paths outside this transcription."""
    rec = record

    def need(condition, address, what):
        if not condition:
            raise Unsupported("%s (%s): %s" % (record.node.name, address, what))

    for offset in SEED_FIELDS:
        need(rec.u(offset) == 0, "0x4d52b0", "seed field %#x is set (private stream)" % (offset - INSTANCE))
    need(rec.b(0x101) == 0, "0x4d5ff6", "record byte 1 is set")
    need(rec.u(0x27C) == 0, "0x4d7e52", "emitter shape %d" % rec.u(0x27C))
    need(rec.u(0x560) == 0, "0x4d8e55", "position mode rec 0x460 = %d" % rec.u(0x560))
    need(rec.u(0x564) in (0, 2, 3), "0x4dba0d", "draw mode rec 0x464 = %d" % rec.u(0x564))
    need(rec.u(0x1954) == 0, "0x4db5c7", "rec 0x1854 is set")
    need(rec.u(0x598) == 0, "0x4d5be1", "emit by movement (rec 0x498)")
    need(not rec.f(0x5CC) > 0.0, "0x4d5c3b", "emitter fade-in (rec 0x4cc)")
    need(not rec.f(0x5D0) > 0.0, "0x4d6e6f", "emitter fade-out (rec 0x4d0)")
    need(not rec.f(0x228) > 0.0, "0x4d6c76", "rec 0x128 > 0")
    need(rec.b(0x14E9) & 1 == 0, "0x4d64d8", "rec 0x13e9 bit 0")
    need(rec.u(0x690) == 0 and rec.u(0x694) == 0, "0x4d9361", "flip modes rec 0x590 / 0x594")
    need(rec.u(0x12A0) <= 1, "0x4d93cb", "more than one texture layer")
    for offset in (0x5F0, 0x614, 0x654, 0x670):
        need(rec.f(offset) == 0.0, "0x4d958d", "render slot var at rec %#x" % (offset - INSTANCE))
    need(rec.u(0x628) not in (1, 2, 4), "0x4d9867", "render colour mode rec 0x528")
    need(not rec.f(0x1700) > 0.0, "0x4d9c98", "rec 0x1600 > 0")
    need(rec.b(0x105) & 1 == 0, "0x4dae78", "rec flag byte 5 bit 0")
    need(rec.u(0x5AC) == 0, "0x4e063d", "speed death (rec 0x4ac)")
    flags = rec.u(0x1538)
    need(flags & 2, "0x4d9cdc", "rotation block without flag 2")
    need(not flags & 4, "0x4daa76", "rotation block flag 4")
    need(flags & 1, "0x4da829", "rotation block without flag 1")
    need(rec.u(0x16D4) != 2, "0x4daa9e", "rec 0x15d4 == 2")
    need(rec.u(0x16D8) == 1, "0x4db365", "rec 0x15d8 != 1")
    need(rec.f(0x2A8) == 0.0, "0x4d7ab3", "emitter +0x540 roll (rec 0x1a8)")
    need(not rec.u(0x104) & 0x600, "0x4d77e2", "life / delay as a share of the parent (rec 4 & 0x600)")
    need(rec.f(0x214) == 0.0, "0x4d6087", "random emission wait (rec 0x110 var)")
    for offset in (0x1618, 0x1630, 0x1648, 0x1660):
        need(rec.f(offset) == 0.0, "0x4da875", "rotation / scale slot var at rec %#x" % (offset - INSTANCE))
    mods = rec.u(0x14E8)
    if mods:
        for i in range(rec.u(0x14EC)):
            k = rec.u(0x14F0 + 4 * i)
            need(k in SUPPORTED_MODIFIERS, "0x4db310", "modifier %d" % k)
            if k == 1:
                need(rec.b(0x137D) & 1 == 0, "0x4bfc3b", "accumulated gravity (rec 0x127d)")
    # The local transform (emitter +0xb0): init 0x4d52b0 rolls the enabled groups' slots (0x4d1d90),
    # start 0x4d74a0 recomputes them (0x4d2410) and the tick composes them with the effect transform
    # (0x4d2920). The simulator takes the result as the identity, which needs identity slots (var 0:
    # no draw), a rotation mode that reads no effect quaternion, and no camera, bone or model input.
    transform = rec.u(0x48C)
    for bit, name, slots, identity in TRANSFORM_GROUPS:
        if transform & bit:
            for offset in slots:
                need(rec.f(offset + 4) == 0.0 and rec.f(offset) == identity, "0x4d24e1",
                     "local %s slot rec %#x is not the identity" % (name, offset - INSTANCE))
    need(rec.u(0x47C) in (0, 1, 4), "0x4d2a76", "local rotation mode rec 0x37c = %d" % rec.u(0x47C))
    need(rec.u(0x484) == 0, "0x4d2f96", "rec 0x384 = %d: bone (0x4d2f96) or camera (0x4d3824) placement"
         % rec.u(0x484))
    need(rec.u(0x488) != 1 or rec.u(0x478) == 4, "0x4d298d", "the position follows the camera (rec 0x388 = 1)")
    need(rec.i(0x4A4) < 0 or not rec.u(0x4A8) & 1, "0x4d2e7c", "attached to a model (rec 0x3a4 / 0x3a8)")
    for curve in record.node.curves:
        group = curve.channel >> 8
        need(group in (1, 3), "0x4cd5b0", "curve group %d (channel %#x)" % (group, curve.channel))
        if group == 3:
            need(curve.channel == 0x300, "0x4deca5", "group-3 channel %#x" % curve.channel)
        else:
            need(not 0x115 <= curve.channel <= 0x117, "0x4dd866", "rotation-angle curve %#x" % curve.channel)
            need(curve.channel <= 0x123, "0x4dd687", "channel %#x" % curve.channel)
        if curve.header[4]:
            _check_curve(curve, need)
    need(not record.node.children, "0x4dbde7", "child emitters")
    if render:
        need(not rec.u(0x62C) & 0x6000, "0x4def6f",
             "colour times the parent colour at context +0x20 (rec 0x52c & 0x6000)")


def _check_curve(curve, need):
    """The curve evaluator 0x4bccb0 reads outside the key vector (``efx.evaluate_curve`` raises) with
    fewer than 2 keys, or with 3 or more whose last time is below 1 (the search at 0x4bcd08 passes
    the last key). Eases 19..21 call the libc import 0x5ddd90 (0x23ae0), whose code is not proven."""
    keys, channel = curve.keys, curve.channel
    need(len(keys) >= 2, "0x4bccb0", "curve %#x has %d key(s)" % (channel, len(keys)))
    need(len(keys) < 3 or not keys[-1].time < 1.0, "0x4bcd08", "curve %#x ends at t = %r < 1"
         % (channel, keys[-1].time if keys else None))
    for key in keys[1:]:
        need(key.ease not in easing.LIBC_EASES, "0x23ae0", "curve %#x ease %d calls the libc import 0x5ddd90"
             % (channel, key.ease))


class Modifier:
    def __init__(self, kind, particle):
        self.kind, self.p = kind, particle
        self.a = self.b = self.c = 0.0          # +0x20 / +0x24 / +0x28


class Particle:
    __slots__ = ("emitter", "state", "dt", "dt2", "life", "age", "rem", "rem_prev", "norm", "frames",
                 "infinite", "pos", "dir", "speed", "cdir", "mult", "step", "acc", "ext", "flags180",
                 "angle0", "angle_curve", "angle_acc", "angle", "rot_base", "rot_r", "flip", "roll_rate",
                 "rot_scale", "f48c", "alpha", "mods", "curve_values", "index", "matrix", "flags168",
                 "rgba", "colour", "scale_slots", "f1f8", "size")

    def __init__(self, emitter):
        self.emitter = emitter
        self.state = 0
        self.dt = self.dt2 = self.age = 0.0
        self.life = self.rem = self.rem_prev = self.norm = 0.0
        self.frames = 0
        self.infinite = True
        self.pos = [0.0, 0.0, 0.0]
        self.dir = [0.0, 0.0, 0.0]
        self.speed = 0.0
        self.cdir = [1.0, 1.0, 1.0]
        self.mult = 1.0                         # +0x4a0
        self.step = [0.0, 0.0, 0.0]             # +0x468
        self.acc = [0.0, 0.0, 0.0]              # +0x474
        self.ext = [0.0, 0.0, 0.0]              # +0x480
        self.flags180 = 0
        self.angle0 = [0.0, 0.0, 0.0]           # +0x274
        self.angle_curve = [0.0, 0.0, 0.0]      # +0x25c
        self.angle_acc = [0.0, 0.0, 0.0]        # +0x250
        self.angle = [0.0, 0.0, 0.0]            # +0x1fc
        self.rot_base = [0.0, 0.0, 0.0]         # +0x208 / +0x220 / +0x238
        self.rot_r = [0.0, 0.0, 0.0]            # +0x20c / +0x224 / +0x23c
        self.flip = [1.0, 1.0, 1.0]             # +0x280..+0x288
        self.roll_rate = 1.0                    # +0x28c (curve 0x10b)
        self.rot_scale = 0.0                    # +0x290
        self.f48c = 1.0                         # +0x48c
        self.alpha = None                       # +0x2d0 (curve 0x300)
        self.mods = []
        self.curve_values = {}
        self.index = 0
        self.matrix = None
        self.flags168 = 0                       # +0x168 (2 = killed by a mode-2 stop)
        # render state, kept only with Effect(render=True)
        self.rgba = None                        # +0x2ec..+0x2f8
        self.colour = None                      # +0x2fc..+0x308
        self.scale_slots = None                 # +0x188 / +0x1a0 / +0x1b8 / +0x1d0 (curves 0x100..0x103)
        self.f1f8 = 1.0                         # +0x1f8 = emitter +0x500 at spawn
        self.size = None                        # +0x150..+0x158


class Emitter:
    def __init__(self, effect, node):
        self.effect, self.node = effect, node
        self.rec = Record(node)
        check_supported(self.rec, render=effect.render)
        self.particles = []
        self.state = 0                  # +0x48
        self.f510 = 0
        self.f5f8 = self.f5f9 = self.f5fa = 0
        self.f600 = 0
        self.f4a8 = 0
        self.spawned = 0                # +0x5f4
        self.f5f0 = 0
        self.curves1 = [c for c in node.curves if c.channel >> 8 == 1 and c.header[4]]
        self.curves3 = [c for c in node.curves if c.channel >> 8 == 3 and c.header[4]]
        self.matrix = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
        self.start()                    # init 0x4d52b0 ends with start 0x4d74a0

    # -- 0x4d74a0 ------------------------------------------------------------------------------
    def start(self):
        rec, k, stream = self.rec, self.effect.k, self.effect.stream
        if self.f5f8:
            self.f5f8, self.f5fa, self.f510 = 0, 1, 0
        for p in self.particles:                                # 0x4d750b: children released
            self.effect.live.remove(p)
        self.particles = []
        self.f600 = 0
        self.f5f9 = self.f5fa = 0
        # life slot (rec 0xb0) and delay slot (rec 0xc8): r drawn only if var != 0
        base, var, flags, low, high = rec.range(0x1B0)
        self.life_r = stream.signed() if var != 0.0 else 0.0     # 0x4d7627
        dbase, dvar, dflags, dlow, dhigh = rec.range(0x1C8)
        self.delay_r = stream.signed() if dvar != 0.0 else 0.0   # 0x4d76b8
        life = slot_value(base, var, flags, low, high, self.life_r)
        frames = mul(k, life)                                   # 0x4d775b
        if 0.0 < life:                                          # 0x4d7773 / 0x4d777c
            frames = 1.0 if life <= 1.0 else frames             # 0x4d775f..0x4d7769
        delay = slot_value(dbase, dvar, dflags, dlow, dhigh, self.delay_r)
        delay = mul(k, delay)                                   # 0x4d77d9 (rec 4 & 0x600 is refused)
        self.dt = 0.0
        self.age = 0.0
        self.delay = delay                                      # +0x58
        self.life = frames                                      # +0x5c
        self.rem = self.rem_prev = self.norm = 0.0
        self.frames = 0
        self.infinite = True
        if frames > 0.0:                                        # 0x4d7842
            self.rem = self.rem_prev = frames
            self.infinite = False
        # count slot (rec 0xf8) 0x4d7887
        self.count_base = rec.f(0x1F8)                          # +0x4e8
        self.count_r = stream.signed() if rec.f(0x1FC) != 0.0 else 0.0     # +0x4ec
        self.count, self.rate, self.count_mult, self.accum = 0.0, 0.0, 1.0, from_bits(0x3F000011)
        self.cycle = self.wait = 0.0                            # +0x4b0 / +0x4b4
        self.f500, self.speed_mult, self.radial_mult, self.f50c = 1.0, 1.0, 1.0, 1.0
        self.cone_base = rec.f(0x254)                           # +0x528
        self.colour = (rec.f(0x23C), rec.f(0x240), rec.f(0x244))   # +0x5d8
        # emit direction rec 0x16c (0x4d796b): normalized, then the quaternion that turns +z to it
        d = [rec.f(0x26C), rec.f(0x270), rec.f(0x274)]
        length = sqrt(add(add(mul(d[0], d[0]), mul(d[1], d[1])), mul(d[2], d[2])))
        inv = div(1.0, length) if length > 0.0 else 0.0
        x, y, z = mul(d[0], inv), mul(inv, d[1]), mul(inv, d[2])
        self.emit_dir = (x, y, z)
        if x == 0.0 and y == 0.0 and z == 1.0:                  # 0x4d79ca: == bss 0xeae2c4 = (0, 0, 1)
            q = (0.0, 0.0, 0.0, 1.0)                            # 0x4d79ee: 0x634bd0
        elif z > from_bits(0x3F7FFF58):
            q = (0.0, 0.0, 0.0, 1.0)
        elif from_bits(0xBF7FFF58) > z:
            q = (0.0, 1.0, 0.0, 0.0)
        else:
            t = add(add(z, z), 2.0)
            s = sqrt(t)
            w = mul(t, HALF)
            inv = div(1.0, s)
            q = (-mul(inv, y), mul(inv, x), 0.0, mul(w, inv))
        self.quat = q                                           # +0x548..+0x554
        self.scale540 = (1.0, 1.0)                              # +0x540 / +0x544
        self.f5f0 = 0
        self.wait_first = 0                                     # +0x524

    # -- 0x4d6bc0 ------------------------------------------------------------------------------
    def play(self):
        if self.f5f8:                       # 0x4d6bc7: a playing emitter is not restarted
            return
        # 0x4d6bd5: byte +0x601 bit 0 is the stop flag +0x600 & 0x100 (set at 0x4d7161, cleared by
        # start at 0x4d75b9): a stopped emitter whose life slot base is 0 (infinite) is not played
        if self.f600 & 0x100 and self.rec.f(0x1B0) == 0.0:
            return
        if self.f510 > 0:
            self.start()
        self.f5f8 = self.f5f9 = 1
        self.f5fa = 0
        self.state = 1
        self.f510 += 1

    # -- 0x4d6e20 with rdx = 0, cl = 1 -----------------------------------------------------------
    def stop(self):
        if not self.f600 & 0x100:           # 0x4d6e43: only the first stop reaches the particles
            # 0x4d6e4e: the emitter fade-out (rec 0x4d0 > 0) is refused by check_supported
            self.f600 |= 0x100              # 0x4d7161
            if self.infinite and self.f5f8:     # 0x4d716d
                self.f5f8, self.f5fa, self.f510 = 0, 1, 0
            for p in self.particles:        # 0x4d6eec: particle vt+0x58 (0x4e0920) with rdx = 0
                _stop_particle(p)
        mode = self.rec.u(0x124)            # [instance +0x18] = record; +0x24 (0x4d6f1f)
        if mode == 1 and self.f5f8:         # 0x4d702d
            self.f5f8, self.f5fa, self.f510 = 0, 1, 0
        elif mode == 2:                     # 0x4d7064
            if self.f5f8:
                self.f5f8, self.f5fa, self.f510 = 0, 1, 0
            for p in self.particles:        # 0x4d70ad (every particle has +0x18 == 2)
                if p.state != 2:
                    _kill(p)

    # -- 0x4d58c0 ------------------------------------------------------------------------------
    def tick(self):
        eff = self.effect
        state = self.state
        if state in (1, 2):
            if not self.f5f9:
                self.state = 3
                return
            if self.f5fa:
                if not self.particles:
                    self.state = 3
                    return
            elif not ((not self.f600 & 0x100 and self.infinite) or self.f5f8):     # 0x4d5bf5
                if not self.particles:
                    self.state = 3
                    return
        elif state == 3:
            return
        dt, k = eff.dt, eff.k
        emitting = self.f5f8
        emit = False
        keep = emitting
        if dt > 0.0 and emitting:
            if self.delay > 0.0:                                # 0x4d5982
                self.delay = sub(self.delay, dt)
                keep = 1
            else:
                self.dt, self.dt2 = dt, eff.dt2                 # 0x4d59ed
                self.age = add(dt, self.age)
                self.frames += 1
                keep = 1
                dead = True
                if 1.0 > self.norm:
                    if not self.infinite:
                        self.rem_prev = self.rem
                        self.rem = sub(self.rem, dt)
                        self.norm = div(sub(self.life, self.rem), self.life)
                    dead = not 1.0 > self.norm
                    if dead:
                        self.norm, self.rem = 1.0, 0.0
                if dead:
                    keep = 0
                    self.state = 2
                if self.f5f0 == 0:                              # 0x4d5c1d
                    self.age = 0.0
                    self.f5f0 = 1
                else:
                    self.f5f0 += 1
                emit = True
        else:
            self.dt = 0.0                                       # 0x4d599b
            if self.f5f9:
                self.age = add(dt, self.age)
                self.frames += 1
        # 0x4d7b30: emitter curves (none are supported, check_supported keeps them out)
        if emit:
            self._emit(dt, k)
        self._update_children()
        self.f5f8 = keep

    def _emit(self, dt, k):
        rec, stream = self.rec, self.effect.stream
        wait = self.wait
        if wait > 0.0:                                          # 0x4d5b54
            self.wait = sub(wait, dt)
            return
        dte = dt
        if 0.0 > wait:
            dte = sub(dt, wait)
            self.wait = 0.0
        if not dte > 0.0:
            return
        if self.life > 0.0:
            dte = minss(self.rem_prev, dte)                     # 0x4d5bbc
        cycle = self.cycle
        if 0.0 >= cycle:                                        # 0x4d5cc9: a new emission cycle
            b, var, flags, low, high = rec.range(0x1F8)
            count = slot_value(self.count_base, var, flags, low, high, self.count_r)
            count = mul(count, self.count_mult)
            self.count = count
            duration = rec.roll(0x1E0, stream)                  # 0x4d5d99
            duration = mul(duration, k)
            self.cycle = duration
            rate = count
            if duration > 0.0:
                rate = add(div(count, add(duration, 1.0)), RATE_EPS)
            self.rate = rate
            if var != 0.0:                                      # 0x4d5e5e
                self.count_r = stream.signed()
            if self.wait_first == 0:
                self.accum = sub(ceil32(rate), mul(dte, rate))  # 0x4d5ea9
            self.wait_first += 1
            if duration > 0.0:
                self.cycle = sub(duration, dt)                  # 0x4d5ed3
        elif cycle > 0.0:
            self.cycle = sub(cycle, dt)
        accum = add(maxss(mul(dte, self.rate), 0.0), self.accum)   # 0x4d5f9b
        self.accum = accum
        if not accum >= 1.0:
            return
        whole = floor32(accum)
        n = cvtt(whole)
        self.accum = sub(accum, whole)
        if n <= 0:
            return
        self.spawn(n)
        base = rec.f(0x210)                                     # 0x4d600b: the wait after a spawn
        if base == 0.0:                                         # (its var is 0: refused at 0x4d6087)
            return
        self.wait = mul(k, base)
        self.wait_first = 0

    # -- 0x4d7cf0 ------------------------------------------------------------------------------
    def spawn(self, n):
        rec, eff = self.rec, self.effect
        stream = eff.stream
        scale = mul(self.scale540[0], self.scale540[1])
        sx, sy, sz = mul(scale, self.colour[0]), mul(scale, self.colour[1]), mul(scale, self.colour[2])
        for _ in range(n):
            if len(eff.live) >= eff.capacity:                   # 0x4d8de6: pool empty
                continue
            p = Particle(self)
            # point emitter: offset 0 (0x4d8c10), times the emitter scale, through the matrix
            off = (mul(0.0, sx), mul(0.0, sy), mul(0.0, sz))
            m = self.matrix
            p.pos = [add(add(add(mul(off[0], m[0][i]), mul(off[1], m[1][i])), mul(off[2], m[2][i])), m[3][i])
                     for i in range(3)]
            q = list(self.quat)
            # cone (rec 0x154 on +0x528) and azimuth: 0x4d8f75..0x4d91db
            b, var, flags, low, high = rec.range(0x254)
            cone = self.cone_base
            if var != 0.0:
                cone = slot_value(cone, var, flags, low, high, stream.signed())
            if cone != 0.0:
                half = mul(mul(cone, DEG), HALF)
                azimuth = mul(mul(stream.unit(), TWO_PI), HALF)
                s1, c1 = easing.msun_sincosf(_F(half))
                s2, c2 = easing.msun_sincosf(_F(azimuth))
                s1, c1, s2, c2 = float(s1), float(c1), float(s2), float(c2)
                x3 = mul(c1, s2)
                a = sub(mul(s1, c2), mul(x3, 0.0))
                d = add(mul(c1, c2), mul(s1, mul(s2, 0.0)))
                c = sub(x3, mul(s1, mul(c2, 0.0)))
                bb = add(mul(mul(c1, c2), 0.0), mul(s1, s2))
                q0, q1, q2, q3 = q
                w = sub(sub(sub(mul(q3, d), mul(q0, a)), mul(q1, bb)), mul(q2, c))
                x = sub(add(add(mul(q0, d), mul(q3, a)), mul(q1, c)), mul(q2, bb))
                yq = add(mul(q2, a), add(mul(q1, d), sub(mul(q3, bb), mul(q0, c))))
                zq = add(mul(q2, d), sub(add(mul(q0, bb), mul(q3, c)), mul(q1, a)))
                q = [x, yq, zq, w]
            # lifetime (rec 0x448) 0x4d9239
            life = mul(rec.roll(0x548, stream), eff.k)
            p.life = life
            p.age = p.dt = 0.0
            p.rem = p.rem_prev = p.norm = 0.0
            p.infinite = True
            if life > 0.0:
                p.rem = p.rem_prev = life
                p.infinite = False
            if eff.render:                                      # 0x4d963f..0x4d965a (alpha slot var 0)
                p.rgba = [rec.f(0x5D4), rec.f(0x5D8), rec.f(0x5DC), rec.f(0x5EC)]
            self._spawn_rotation(p, stream)
            # speed (rec 0x1590) 0x4dab77
            speed = mul(rec.roll(0x1690, stream), self.speed_mult)
            p.speed = speed
            p.cdir = [rec.f(0x16C0), rec.f(0x16C4), rec.f(0x16C8)]
            # the particle matrix from the quaternion 0x4dac28..0x4daf6a
            qx, qy, qz, qw = q
            xy, xz, yz = mul(qx, qy), mul(qx, qz), mul(qy, qz)
            yw, xw, zw = mul(qy, qw), mul(qx, qw), mul(qz, qw)
            yy, zz, xx = mul(qy, qy), mul(qz, qz), mul(qx, qx)
            m00 = sub(1.0, add2(add(yy, zz)))
            m11 = sub(1.0, add2(add(xx, zz)))
            m22 = sub(1.0, add2(add(xx, yy)))
            row0 = [m00, add2(add(xy, zw)), add2(sub(xz, yw)), 0.0]
            row1 = [add2(sub(xy, zw)), m11, add2(add(yz, xw)), 0.0]
            row2 = [add2(add(xz, yw)), add2(sub(yz, xw)), m22, 0.0]
            row3 = [0.0, 0.0, 0.0, 1.0]
            e0, e1, e2, e3 = self.matrix
            out = []
            for r in (row0, row1):
                out.append([add(mul(r[3], e3[i]), add(mul(r[2], e2[i]), add(mul(r[0], e0[i]), mul(r[1], e1[i]))))
                            for i in range(4)])
            out.append([add(mul(e3[i], 0.0), add(mul(row2[2], e2[i]), add(mul(row2[0], e0[i]), mul(row2[1], e1[i]))))
                        for i in range(4)])
            out.append([add(e3[i], add(mul(e2[i], 0.0), add(mul(e0[i], 0.0), mul(e1[i], 0.0)))) for i in range(4)])
            p.matrix = out
            # direction = row0 * 0 + row1 * 0 + row2 (0x4daf9c), normalized, times the speed
            v = [add(out[2][i], add(mul(out[0][i], 0.0), mul(out[1][i], 0.0))) for i in range(3)]
            inv = _inv_length(v)
            p.dir = [mul(speed, mul(v[0], inv)), mul(speed, mul(v[1], inv)), mul(speed, mul(v[2], inv))]
            # the radial term (rec 0x15a8) 0x4db02c
            radial = rec.roll(0x16A8, stream)
            if abs(radial) > EPS5:
                rel = [sub(p.pos[0], m[3][0]), sub(p.pos[1], m[3][1]), sub(p.pos[2], m[3][2])]
                inv = _inv_length(rel)
                radial = mul(radial, self.radial_mult)
                p.dir = [add(mul(mul(rel[i], inv), radial), p.dir[i]) for i in range(3)]
            if p.dir[0] == 0.0 and p.dir[1] == 0.0 and p.dir[2] == 0.0:     # 0x4db1f4 (bss zero)
                p.speed = 0.0
            else:                                                           # 0x4db230
                squares = _squares(p.dir)
                length = sqrt(squares)
                inv = div(1.0, length) if length > 0.0 else 0.0
                p.dir = [mul(p.dir[0], inv), mul(inv, p.dir[1]), mul(inv, p.dir[2])]
                p.speed = mul(squares, inv)                                 # 0x4db26c: |v|^2 / |v|
            # modifier inits 0x4db2a3 (stream = the emitter's stream)
            if rec.u(0x14E8):
                for i in range(rec.u(0x14EC)):
                    kind = rec.u(0x14F0 + 4 * i)
                    mod = Modifier(kind, p)
                    if kind == 0:
                        mod.a = rec.roll(0x1334, stream)
                        mod.b = rec.roll(0x134C, stream)
                        mod.c = rec.roll(0x1364, stream)
                    elif kind == 1:
                        mod.a = 0.0
                        mod.b = rec.roll(0x138C, stream)
                    elif kind == 2:
                        mod.a = rec.f(0x13B4)
                    p.mods.append(mod)
            p.index = self.spawned
            self.spawned += 1
            self.particles.append(p)
            eff.live.append(p)

    def _spawn_rotation(self, p, stream):
        """0x4d9cad..0x4daa4d: initial angles, rotation speed slots and sign coins."""
        rec = self.rec
        flags = rec.u(0x1538)
        angles = [rec.roll(0x153C, stream), rec.roll(0x1554, stream), rec.roll(0x156C, stream)]
        p.angle = [mul(a, DEG) if a != 0.0 else 0.0 for a in angles]                # vcmpneqss / vandps
        p.angle = [a if angles[i] != 0.0 else 0.0 for i, a in enumerate(p.angle)]
        p.angle0 = list(p.angle)
        p.rot_scale = mul(DT2, self.f50c)
        for i, offset in enumerate((0x1584, 0x159C, 0x15B4)):
            p.rot_base[i] = rec.f(offset)
            p.rot_r[i] = stream.signed() if rec.f(offset + 4) != 0.0 else 0.0
        if flags & 0x38000:
            if flags & 0x8000 and stream.unit() > HALF:
                p.flip[0] = -1.0
            if flags & 0x10000 and stream.unit() > HALF:
                p.flip[1] = -1.0
            if flags & 0x20000 and stream.unit() > HALF:
                p.flip[2] = -1.0
        p.flags180 = 0
        if flags & 0x4000000:
            p.flags180 |= 0x4000000
        if flags & 0x1000000:
            p.flags180 |= 0x3000000
        # 0x4da825: flag 1 -> the scale slots at rec 0x1514.. (their var is 0: no draw, 0x4da875)
        if self.effect.render:
            p.scale_slots = [rec.f(0x165C), rec.f(0x1614), rec.f(0x162C), rec.f(0x1644)]   # 0x4da9f6 / 0x4da861..
            p.f1f8 = self.f500                                  # 0x4daa4d

    # -- 0x4d4a60 ------------------------------------------------------------------------------
    def _update_children(self):
        if not self.particles:
            return
        keep = []
        for p in self.particles:
            update_particle(p, self.effect)
            if p.state == 3:
                self.effect.live.remove(p)
            else:
                keep.append(p)
        self.particles = keep


def add2(a):
    return add(a, a)


def _squares(v):
    """vmulps; vhaddps; vhaddps over (x, y, z, 0): (x*x + y*y) + (z*z + 0)."""
    return add(add(mul(v[0], v[0]), mul(v[1], v[1])), add(mul(v[2], v[2]), 0.0))


def _length(v):
    return sqrt(_squares(v))


def _inv_length(v):
    length = _length(v)
    return div(1.0, length) if length > 0.0 else 0.0


# -- 0x4dd120 ------------------------------------------------------------------------------------
def update_particle(p, eff):
    em = p.emitter
    rec = em.rec
    if p.state == 2:
        _finish(p)
        return
    if p.state == 0:
        p.state = 1                                             # 0x4dd176
    elif p.state == 1:
        dt = eff.dt
        p.dt, p.dt2 = dt, eff.dt2
        p.age = add(dt, p.age)
        p.frames += 1
        if 1.0 > p.norm:
            if not p.infinite:
                p.rem_prev = p.rem
                p.rem = sub(p.rem, dt)
                p.norm = div(sub(p.life, p.rem), p.life)
            if not 1.0 > p.norm:
                p.norm, p.rem = 1.0, 0.0
                p.state = 2
        else:
            p.state = 2
        if p.state == 2:
            p.rem = p.rem_prev = 0.0
            p.norm = 1.0
            _finish(p)
            return
    elif p.state == 3:
        return
    # group-1 curves 0x4dd58f (jump table 0x638e50; 0x115..0x117 and > 0x123 are refused)
    for curve in em.curves1:
        t = efx.curve_time(curve.time_mode, p.age, p.life, curve.length)
        value = float(curve.evaluate(t, table=eff.table))
        p.curve_values[curve.channel] = value
        ch = curve.channel - 0x100
        if ch <= 3:
            if eff.render:                                      # 0x4dd66f..0x4dd6e3
                p.scale_slots[ch] = value
        elif 4 <= ch <= 6:
            p.cdir[ch - 4] = value
        elif ch == 7:
            p.mult = value
        elif 8 <= ch <= 10:
            p.rot_base[ch - 8] = value
            p.flags180 |= 0x3000000
        elif ch == 0xB:
            p.roll_rate = value
            p.flags180 |= 0x2000000
    for curve in em.curves3:                                    # 0x4debca (jump table 0x638f08)
        t = efx.curve_time(curve.time_mode, p.age, p.life, curve.length)
        p.alpha = float(curve.evaluate(t, table=eff.table))
        if eff.render:                                          # 0x4decb7..0x4ded24: the alpha slot, var 0
            p.rgba[3] = p.alpha
    if eff.render:
        p.colour = tuple(p.rgba)                                # 0x4def51 (rec 0x52c & 0x6000 refused)
        # 0x4dfcea: 0x4cc760 (var 0: the slot bases; uniform times +0x1f8), then 0x4dfcf7..0x4dfd5c;
        # the emitter scale factor (flag 0x10) is off: the scale is exactly 1 (0x4dab1e / 0x4dfc93)
        uniform, x, y, z = p.scale_slots
        s = mul(uniform, p.f1f8)
        p.size = (mul(s, x), mul(s, y), mul(s, z))
    if not p.dt > 0.0:                                          # 0x4dfd75: no rotation, no motion
        return
    if rec.u(0x1538) & 2:                                       # rotation 0x4dfd7b
        _rotate(p, rec)
    _move(p, eff)


def _rotate(p, rec):
    ebx = p.flags180
    if ebx & 0x1000000:
        speeds = []
        for i, offset in enumerate((0x1584, 0x159C, 0x15B4)):
            b, var, flags, low, high = rec.range(offset)
            speeds.append(slot_value(p.rot_base[i], var, flags, low, high, p.rot_r[i]))
        sx, sy, sz = mul(speeds[0], DEG), mul(speeds[1], DEG), mul(speeds[2], DEG)
        if rec.u(0x1538) & 0x38000:
            sx, sy, sz = mul(sx, p.flip[0]), mul(sy, p.flip[1]), mul(sz, p.flip[2])
    elif ebx & 0x2000000:
        sx = sy = sz = 0.0
    else:
        return
    s = mul(mul(mul(p.roll_rate, p.f48c), p.rot_scale), p.dt)
    p.angle_acc = [add(mul(sx, s), p.angle_acc[0]), add(mul(sy, s), p.angle_acc[1]), add(mul(sz, s), p.angle_acc[2])]
    p.angle = [add(add(p.angle_curve[i], p.angle0[i]), p.angle_acc[i]) for i in range(3)]


def _move(p, eff):
    """0x4e0351..0x4e0635."""
    p.acc = [0.0, 0.0, 0.0]
    for mod in p.mods:                                          # phase A (vt+8)
        if mod.kind == 0:
            _decay(mod, p)
        elif mod.kind == 1:
            _gravity(mod, p)
        elif mod.kind == 2:
            _wind(mod, p, eff)
    speed = p.speed
    if speed == 0.0 and p.acc == [0.0, 0.0, 0.0]:
        return                                                  # 0x4e07f8: no step, no phase B
    rec = p.emitter.rec
    low, high = rec.f(0x16CC), rec.f(0x16D0)
    if low > speed:
        speed = p.speed = low
    if speed > high:
        speed = p.speed = high
    s = mul(mul(speed, p.mult), p.dt2)
    d = [mul(p.dir[i], p.cdir[i]) for i in range(3)]
    p.step = [add(mul(s, d[i]), p.acc[i]) for i in range(3)]
    p.pos = [add(p.step[i], p.pos[i]) for i in range(3)]


def _pow_dt1(base):
    """The inline pow(base, dt) of 0x4bf97a..0x4bfa0d at dt = 1, the only frame step simulated: the
    whole part 1 gives base * 1.0 by squaring, the fraction 0 gives the bits 0x3f800000 = 1.0."""
    return mul(mul(base, 1.0), 1.0)


def _decay(mod, p):
    one_c = add(1.0, mod.c)
    base = mul(mod.a, one_c)
    speed = p.speed
    if base != 1.0:
        speed = mul(_pow_dt1(base), speed)
    if mod.b != 0.0:                                            # 0x4bfa47: dt <= 1 sums b * dt
        speed = add(mul(mod.b, p.dt), speed)
    p.speed = speed


def _gravity(mod, p):
    rec = p.emitter.rec                                         # (accumulated gravity is refused)
    g = [rec.f(0x1380), rec.f(0x1384), rec.f(0x1388)]
    v = [mul(p.speed, p.dir[0]), mul(p.speed, p.dir[1]), mul(p.speed, p.dir[2])]
    inv = _inv_length(g)
    g = [mul(g[0], inv), mul(g[1], inv), mul(g[2], inv)]
    s = mul(mod.b, p.dt2)
    v = [add(v[i], mul(g[i], s)) for i in range(3)]
    length = _length(v)
    p.speed = length
    if length > EPS5:
        inv = div(1.0, length)
        p.dir = [mul(v[0], inv), mul(v[1], inv), mul(v[2], inv)]


def _wind(mod, p, eff):
    rec = p.emitter.rec
    w = mul(mod.a, p.dt2)
    d = [rec.f(0x13A8), rec.f(0x13AC), rec.f(0x13B0)]
    inv = _inv_length(d)
    d = [mul(d[0], inv), mul(d[1], inv), mul(d[2], inv)]
    step = [mul(w, d[0]), mul(w, d[1]), mul(w, d[2])]           # (0x4bff09: flag 0x10 is off, scale 1)
    if rec.b(0x13A5) & 1:
        p.acc = [add(step[i], p.acc[i]) for i in range(3)]
    else:
        p.pos = [add(step[i], p.pos[i]) for i in range(3)]


def _kill(p):
    """0x4d70bb / 0x4e0a5f: remaining = 0, norm = 1, state 2, byte +0x169 |= 2."""
    p.rem = p.rem_prev = 0.0
    p.norm = 1.0
    p.state = 2
    p.flags168 |= 0x200


def _stop_particle(p):
    """Particle vt+0x58 = 0x4e0920 with rdx = 0: an infinite-life particle is killed, unless its
    emitter is fading out ([p +0xa0] = emitter, +0x470 == 2; fades are refused, so never here)."""
    if p.infinite and p.state != 2:     # 0x4e0a4c / 0x4e0a54
        _kill(p)


def _finish(p):
    """State 2 with no live children (0x4dd2b4..0x4dd411): the particle is released (state 3)."""
    p.state = 3


ALPHA_SCALE = 255.0                     # 0x636300
STOP_FADE = 30.0                        # the window end's stop duration (0x22ec6c loads 0x5f998c)


class Effect:
    """One effect object. ``play()`` (0x41d140), ``stop()`` (0x41d4d0) and ``tick()`` (one update
    0x41d700) follow the effect's state +0x80: 0 created, 1 playing, 2 fading out, 3 stopped
    without a fade, 4 done (every top-level emitter in state 3, or the fade at its end), 5, 6.
    ``render=True`` adds the particle colour and size (and refuses what they cannot transcribe)."""

    def __init__(self, data, *, seed, capacity=1 << 30, fps_factor=None, render=False):
        self.effect = efx.decode(data) if isinstance(data, (bytes, bytearray, memoryview)) else data
        root = self.effect.root
        fps = struct.unpack_from("<I", bytes(root.raw), 0xD4)[0]
        if fps != 60:
            raise Unsupported("root (0x4c450a): fps %d rescales the curves" % fps)
        self.k = 1.0 if fps_factor is None else fps_factor       # effect +0x318 = 60 / fps
        self.dt, self.dt2 = 1.0, DT2
        self.stream = Stream(seed)
        self.capacity = capacity
        self.render = render
        self.live = []
        self.table = easing.trig_table()
        self.emitters = []
        for node in root.children:
            if node.kind != "instance":
                raise Unsupported("%s (0x4cd990): a top-level %s node" % (node.name, node.kind))
            self.emitters.append(Emitter(self, node))
        self.frame = 0
        # the effect object as its constructor 0x41eaa0 leaves it
        self.state = 0                  # +0x80
        self.fade_from = 1.0            # +0x94
        self.alpha = 1.0                # +0x98: the effect alpha
        self.fade_to = 1.0              # +0x9c
        self.fade_t = 0.0               # +0xa0
        self.fade_duration = 0.0        # +0xa4
        self.fade_ease = 0              # +0xa8
        self.fade_flags = [1, 1]        # bytes +0xac / +0xad
        self.alpha_byte = 0xFF          # +0x6f: the colour global 0xe8bc90 (0x42a9bf)

    def play(self):
        """0x41d140: from state 0 only; plays the top-level emitters whose record +0x20 is 1."""
        if self.state != 0:
            return
        for em in self.emitters:        # 0x41d211 (vt+0x28 0x4d4b90: the mask is all set)
            if em.rec.u(0x120) == 1:
                em.play()
        self.state = 1                  # 0x41d289

    def stop(self, duration=STOP_FADE):
        """0x41d4d0(duration): state 0 -> 3; from state 1 only, stop every emitter, play the ones
        whose record +0x20 is 0, then fade the effect alpha to 0 over ``duration`` frames (state 2),
        or state 3 when the duration is not > 0. A stop in any other state does nothing."""
        if self.state == 0:
            self.state = 3              # 0x41d4ef
            return
        if self.state != 1:             # 0x41d4f8
            return
        for em in self.emitters:        # 0x41d530: vt+0x50(ctx, 0, 1)
            em.stop()
        for em in self.emitters:        # 0x41d569: vt+0x40(ctx, 0)
            if em.rec.u(0x120) == 0:
                em.play()
        duration = f(duration)
        if duration > 0.0:              # 0x41d59d
            self.fade_from = self.fade_to
            self.fade_to = 0.0
            self.fade_t = 0.0
            self.fade_duration = duration
            self.fade_flags = [1, 1]
            self.fade_ease = 0
            self.state = 2
        else:
            self.state = 3

    def tick(self):
        """One update 0x41d700."""
        state = self.state
        if state in (1, 2, 3):          # 0x41d72a / 0x41d740: the tick 0x41d8f0
            self.tick_emitters()
            if all(em.state == 3 for em in self.emitters):      # 0x41ea43..0x41ea6f
                self.state = 4
            if state == 2:
                self._fade()
        elif state == 4:                # 0x41d7d7 (+0x50 |= 0x10, root +0x4c |= 4, root vt+0x60)
            self.state = 5
        elif state == 5:                # 0x41d80f
            self.state = 6
        self.frame += 1

    def tick_emitters(self):
        """The children's ticks of 0x41d8f0 (0x41e9af..0x41e9d3), in list order."""
        for em in self.emitters:
            em.tick()

    def _fade(self):
        """0x41d750 (the duration is > 0: stop stores no other)."""
        if self.state != 2:
            return
        duration = self.fade_duration
        before = self.fade_t
        t = maxss(minss(add(before, self.dt), duration), 0.0)   # 0x41d77d..0x41d789
        self.fade_t = t
        if before == t and not self.fade_flags[1]:              # 0x41d78d / 0x41d79d
            self.fade_flags[0] = 0
        else:
            if 0.0 >= t:                                        # 0x41d7ba
                u = 0.0
            elif t >= duration:                                 # 0x41d7c4
                u = 1.0
            else:
                u = float(easing.ease(div(t, duration), self.fade_ease, table=self.table))   # 0x23ae0
            self.alpha = add(self.fade_from, mul(u, sub(self.fade_to, self.fade_from)))     # 0x41d883
            self.fade_flags = [1, 0]
        self.alpha_byte = cvtt(mul(self.alpha, ALPHA_SCALE)) & 0xFF                        # 0x41d8b8
        if self.fade_t >= duration:                             # 0x41d8d0
            self.state = 4

    @property
    def finished(self):
        """is_finished 0x41d690: state 4, 5 or 6."""
        return 4 <= self.state <= 6


class Snapshot(NamedTuple):
    emitter: int                # top-level instance index (file order)
    index: int                  # spawn index within the emitter (+0x5f4 at spawn)
    position: tuple             # +0xb4..+0xbc
    angles: tuple               # +0x1fc..+0x204 (radians)
    alpha: object               # +0x2d0: the 0x300 curve value, or None without that curve
    age: float                  # +0x60
    life: float                 # +0x5c


class Render(NamedTuple):
    emitter: int
    index: int
    size: tuple                 # +0x150..+0x158
    colour: tuple               # +0x2fc..+0x308 (r, g, b, a)


class Frame(NamedTuple):
    state: int                  # effect +0x80 after the update
    alpha: float                # effect +0x98
    alpha_byte: int             # effect +0x6f
    particles: list             # [Snapshot]
    render: object              # [Render] with render=True, else None


def snapshot(effect):
    """The live particles after a tick, in emitter and list order."""
    return [Snapshot(e, p.index, tuple(p.pos), tuple(p.angle), p.alpha, p.age, p.life)
            for e, em in enumerate(effect.emitters) for p in em.particles]


def render_snapshot(effect):
    """The live particles' size and colour (``Effect(render=True)`` only)."""
    if not effect.render:
        raise ValueError("the effect was built without render=True")
    return [Render(e, p.index, p.size, p.colour) for e, em in enumerate(effect.emitters) for p in em.particles]


def simulate(data, *, seed, frames, stop_frame=None, render=False):
    """Play ``data`` and return one ``Frame`` per update, ending with the first finished frame
    (state 4: every emitter done, or the end of the fade) or after ``frames`` updates.

    ``stop_frame`` is the window end: before that update, ``stop()`` with the 30-frame fade."""
    effect = Effect(data, seed=seed, render=render)
    effect.play()
    out = []
    for frame in range(frames):
        if stop_frame is not None and frame == stop_frame:
            effect.stop()
        effect.tick()
        out.append(Frame(effect.state, effect.alpha, effect.alpha_byte, snapshot(effect),
                         render_snapshot(effect) if render else None))
        if effect.finished:
            break
    return out
