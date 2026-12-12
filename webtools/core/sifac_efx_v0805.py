"""The original SIFAC PS4 particle effects (.efx v0805), read from the game's own data.

Sources are the PS4 eboot (CUSA24620; addresses are VAs = file offset - 0x59f0)
and the original ``ef.pac`` / ``ef2.pac`` / stage PACs. Only what R8 section 1
marks as confirmed is named or evaluated here. Every other byte stays raw:
``Effect.to_bytes()`` rebuilds the input exactly.

File layout (root reader 0x4ce930, common node reader 0x4cd5b0, node factory
0x4cd990, resource reader 0x51ee70):

- +0x00 u32 magic 0x05080201 and +0x08 u32 total size. The other header words
  are kept raw.
- +0x10 holds the root record (0x1c0 bytes).
- The node tree follows in preorder: each node's record, then its curves, then
  its children. Node type 1 is an instance (0x1880 bytes) and type 3 a group
  (0x2c0 bytes).
- A curve is a 0x40-byte header (marker 0xbeef3333), then ``key_count`` keys of
  0x10 bytes each: {0xbeef4444, f32 time, f32 value, u32 ease}.
- A 0x50-byte resource table (u32 texture_count, u32 model_count, the rest raw)
  follows. Then come 0x230-byte resource records: marker 0xbeef5555 for a
  texture or 0xffffffff for a model, the name, the source path, and the rest raw.
- The file ends exactly after the last resource.

Evaluated in exact f32, as the eboot does it:

- ``evaluate_curve`` is 0x4bccb0, using the easing library 0x23ae0
  (``sifac_ps4_easing``).
- ``curve_time`` is the time base of 0x4c1ddb..0x4c1e3f.
- ``roll_range`` is the range roll at 0x4d9239..0x4d92e0. ``Lcg`` is its state
  update (0x4d925d) and bit extract (bextr control 0xf10, 0x4d8f1f).

The effect number is the u16 at ARC entry +4. Lookup 0x6eff0 truncates the
number to 16 bits and searches ``ef.pac`` first, then ``ef2.pac``. A stage
names its effects in ``gimmick_data.gmk``: row +0x58 of ``s_gimmick_datas``
for kinds 4 (a stage node) and 6 (the monitors).

Not interpreted, so raw values only:

- Draw modes, blend modes (rec 0x588 is returned as stored) and every GPU state.
- Emitter shape numbers.
- Instance bytes whose meaning R8 does not confirm.
- The runtime blocks that the authoring tool saved, which the game recomputes
  at load.
- The load-time 60/fps rescale (0x4c450a.., proven only for rec 0x1360 and
  0x138c). Records are returned as stored, with the root's ``source_fps``.
"""
import mmap
from pathlib import Path
import struct
from typing import NamedTuple

import numpy as np

from . import sifac_ps4_easing as easing


F = np.float32
MAGIC = 0x05080201
ROOT_SIZE, INSTANCE_SIZE, GROUP_SIZE = 0x1C0, 0x1880, 0x2C0
CURVE_HEADER_SIZE, KEY_SIZE, RESOURCE_TABLE_SIZE, RESOURCE_SIZE = 0x40, 0x10, 0x50, 0x230
CURVE_MARKER, KEY_MARKER, TEXTURE_MARKER, MODEL_MARKER = 0xBEEF3333, 0xBEEF4444, 0xBEEF5555, 0xFFFFFFFF
NODE_TYPES = {1: ("instance", INSTANCE_SIZE), 3: ("group", GROUP_SIZE)}
RESOURCE_KINDS = {TEXTURE_MARKER: "texture", MODEL_MARKER: "model"}
_MAX_DEPTH = 64

# The eboot's curve channel table 0xc19060: 78 entries; channel = group << 8 | index (0x4cd5b0).
CHANNELS = {
    0x000: "ejection", 0x001: "angle", 0x002: "ejectionscale", 0x003: "scalecoef", 0x004: "velcoef",
    0x005: "radiantcoef", 0x006: "rotvelcoef",
    0x100: "scale", 0x101: "width", 0x102: "height", 0x103: "depth", 0x104: "velocityscale_x",
    0x105: "velocityscale_y", 0x106: "velocityscale_z", 0x107: "velocityscale", 0x108: "rotationvelocity_x",
    0x109: "rotationvelocity_y", 0x10A: "rotationvelocity_z", 0x10B: "rotationvelocity", 0x10C: "modelanimprog",
    0x10D: "ring_r0", 0x10E: "ring_r1", 0x10F: "ring_h0", 0x110: "ring_h1", 0x111: "ring_alpha0",
    0x112: "ring_alpha1", 0x113: "ring_alpha2", 0x114: "scalebymovement", 0x115: "rotationangle_x",
    0x116: "rotationangle_y", 0x117: "rotationangle_z", 0x118: "gravity_force", 0x119: "wind_force",
    0x11A: "spin_anglevelocity", 0x11B: "spinouter", 0x11C: "homing_force", 0x11D: "quakeforce",
    0x11E: "quakeinterp", 0x11F: "randforce", 0x120: "litintensity", 0x121: "litrange", 0x122: "litspotangle",
    0x123: "meltspread",
    0x200: "velocity_u", 0x201: "velocity_v", 0x202: "uvrotate", 0x203: "uvrotatevelocity", 0x204: "uofs",
    0x205: "vofs", 0x206: "uscl", 0x207: "vscl", 0x208: "texextend0", 0x209: "texextendrnd",
    0x300: "alpha", 0x301: "color", 0x302: "color_r", 0x303: "color_g", 0x304: "color_b", 0x305: "colorscale",
    0x306: "luminancescale", 0x307: "interpcolor", 0x308: "interpcolor_r", 0x309: "interpcolor_g",
    0x30A: "interpcolor_b", 0x30B: "hue_offset",
    0x400: "position", 0x401: "rotation", 0x402: "scale", 0x403: "position_x", 0x404: "position_y",
    0x405: "position_z", 0x406: "rotation_x", 0x407: "rotation_y", 0x408: "rotation_z", 0x409: "scale_x",
    0x40A: "scale_y", 0x40B: "scale_z", 0x40C: "constraintanimprog",
}
# Instance rec 0x13e8 bit k -> modifier vtable 0xc15c20 + 0x30 * k (post-load 0x4c43a6).
MODIFIERS = ("decay", "gravity", "wind", "spin", "mod4", "homing", "quake", "rand", "wrap_box")
TIME_MODES = {0: "age/life", 1: "age/length", 2: "fmod(age, length)/length"}


class Range(NamedTuple):
    """A 0x18-byte range value: {f32 base, f32 var, u32 +8 (raw), u32 flags, f32 min, f32 max}.

    flags bit0 = var is a percentage of base, bit1 = clamp to min, bit2 = clamp to max.
    """
    base: np.float32
    var: np.float32
    raw_8: int
    flags: int
    minimum: np.float32
    maximum: np.float32


class Key(NamedTuple):
    time: np.float32
    value: np.float32
    ease: int


def _f32(data, offset, count=1):
    return np.frombuffer(data, "<f4", count, offset)


def _read(kind, data, offset):
    if kind == "u8":
        return data[offset]
    if kind == "u32":
        return struct.unpack_from("<I", data, offset)[0]
    if kind == "i32":
        return struct.unpack_from("<i", data, offset)[0]
    if kind == "f32":
        return _f32(data, offset)[0]
    if kind == "f32x3":
        return tuple(_f32(data, offset, 3))
    if kind == "range":
        base, var, raw_8, flags, minimum, maximum = struct.unpack_from("<4s4sII4s4s", data, offset)
        return Range(_f32(base, 0)[0], _f32(var, 0)[0], raw_8, flags, _f32(minimum, 0)[0], _f32(maximum, 0)[0])
    if kind.startswith("str"):
        size = int(kind[3:], 16)
        return bytes(data[offset:offset + size]).split(b"\0", 1)[0].decode("cp932")
    raise ValueError(kind)


# (record offset, type, name). Only the fields R8 1.1 / 1.8 / 1.10 confirm; the evidence is cited per row.
_COMMON_FIELDS = (
    (0x00, "u8", "node_type"),                  # factory 0x4cd990
    (0x28, "str80", "name"),                    # record copied to obj+0x100
    (0xA8, "u32", "curve_count"),               # common reader 0x4cd5b0
    (0xAC, "u32", "child_count"),               # common reader 0x4cd5b0
)
ROOT_FIELDS = _COMMON_FIELDS + (
    (0xD4, "u32", "source_fps"),                # 0x4c450a: rescale when != 60
)
GROUP_FIELDS = _COMMON_FIELDS
INSTANCE_FIELDS = _COMMON_FIELDS + (
    (0xE0, "range", "emit_duration_frames"),    # tick 0x4d58c0 -> emitter +0x4b0
    (0xF8, "range", "particles_per_emission"),  # tick 0x4d58c0 -> +0x514
    (0x110, "range", "emit_wait_frames"),       # tick 0x4d58c0 -> emitter +0x4b4
    (0x17C, "u32", "emitter_shape"),            # spawn 0x4d7cf0 switch (jump table 0x638da8)
    (0x184, "f32", "shape_radius"),
    (0x188, "f32x3", "shape_box_size"),
    (0x194, "f32", "shape_angle_min_deg"),      # spawn * 0.0174533
    (0x198, "f32", "shape_angle_max_deg"),
    (0x448, "range", "particle_lifetime_frames"),   # spawn 0x4d9239: rolled, * root +0x318
    (0x4CC, "f32", "fade_in_frames"),
    (0x588, "u32", "blend_mode"),               # raw; not interpreted here
    (0x127C, "u32", "gravity_flags"),
    (0x1280, "f32x3", "gravity_dir"),
    (0x128C, "range", "gravity_force"),         # gravity init 0x4bfb70
    (0x12A8, "f32x3", "wind_dir"),
    (0x12B4, "f32", "wind_force"),
    (0x13E8, "u32", "modifier_flags"),          # post-load 0x4c43a6
    (0x1590, "range", "initial_speed"),         # spawn 0x4dab77
)
TEXTURE_SLOTS, TEXTURE_SLOT_BASE, TEXTURE_SLOT_SIZE = 10, 0x598, 0x134


class Curve:
    """One curve: the raw 0x40-byte header, its confirmed fields and its keys."""

    __slots__ = ("offset", "header", "keys")

    def __init__(self, offset, header, keys):
        self.offset, self.header, self.keys = offset, header, keys

    @property
    def channel(self):
        return struct.unpack_from("<I", self.header, 0x0C)[0]        # curve obj +0x1c

    @property
    def channel_name(self):
        return CHANNELS.get(self.channel)

    @property
    def time_mode(self):
        return struct.unpack_from("<I", self.header, 0x10)[0]        # curve obj +0x20

    @property
    def length(self):
        return _f32(self.header, 0x14)[0]                            # curve obj +0x24

    def evaluate(self, t, **kwargs):
        return evaluate_curve(self.keys, t, **kwargs)

    def to_bytes(self):
        out = bytearray(self.header)
        for key in self.keys:
            out += struct.pack("<I", KEY_MARKER) + F(key.time).tobytes() + F(key.value).tobytes()
            out += struct.pack("<I", key.ease)
        return bytes(out)


class Node:
    """The root, an instance or a group: the raw record, its confirmed fields, curves and children."""

    __slots__ = ("offset", "kind", "raw", "fields", "curves", "children")

    def __init__(self, offset, kind, raw, curves=(), children=()):
        self.offset, self.kind, self.raw = offset, kind, raw
        table = {"root": ROOT_FIELDS, "instance": INSTANCE_FIELDS, "group": GROUP_FIELDS}[kind]
        self.fields = {name: _read(type_, raw, at) for at, type_, name in table}
        self.curves, self.children = list(curves), list(children)

    @property
    def name(self):
        return self.fields["name"]

    def modifiers(self):
        """The modifier names of rec 0x13e8, in bit order. Bits 9.. are unproven and refused."""
        flags = self.fields["modifier_flags"]
        if flags >> len(MODIFIERS):
            raise ValueError("This instance sets modifier bits whose meaning is not proven (0x%x)." % flags)
        return tuple(name for bit, name in enumerate(MODIFIERS) if flags >> bit & 1)

    def texture_slots(self):
        """(slot, resource index) of the active texture slots: index >= 0 (0x4c420e) and flag bit0 (0x4c4217)."""
        out = []
        for slot in range(TEXTURE_SLOTS):
            base = TEXTURE_SLOT_BASE + slot * TEXTURE_SLOT_SIZE
            index, flags = struct.unpack_from("<iI", self.raw, base + 4)
            if index >= 0 and flags & 1:
                out.append((slot, index))
        return out

    def walk(self):
        """This node and every node below it, in file (pre)order."""
        yield self
        for child in self.children:
            yield from child.walk()

    def to_bytes(self):
        return self.raw + b"".join(c.to_bytes() for c in self.curves) + b"".join(
            c.to_bytes() for c in self.children)


class Resource(NamedTuple):
    index: int
    kind: str
    name: str
    source_path: str
    raw: bytes


class Effect(NamedTuple):
    header: bytes                 # 0x10 bytes: magic, raw u32, size, raw u32
    root: Node
    resource_table: bytes         # raw 0x50 bytes
    resources: tuple

    @property
    def texture_count(self):
        return struct.unpack_from("<I", self.resource_table, 0)[0]

    @property
    def model_count(self):
        return struct.unpack_from("<I", self.resource_table, 4)[0]

    def nodes(self):
        return self.root.walk()

    def stats(self):
        counts = {"root": 1, "instance": 0, "group": 0, "curve": 0, "key": 0, "texture": 0, "model": 0}
        for node in self.nodes():
            if node.kind != "root":
                counts[node.kind] += 1
            counts["curve"] += len(node.curves)
            counts["key"] += sum(len(c.keys) for c in node.curves)
        for resource in self.resources:
            counts[resource.kind] += 1
        return counts

    def to_bytes(self):
        return self.header + self.root.to_bytes() + self.resource_table + b"".join(r.raw for r in self.resources)


# ---------------------------------------------------------------------- decoding
def decode(data):
    """Decode one .efx v0805 file. ``ValueError`` unless it parses to its exact end."""
    data = bytes(data)
    if len(data) < 0x10 + ROOT_SIZE or struct.unpack_from("<I", data, 0)[0] != MAGIC:
        raise ValueError("This is not a SIFAC .efx v0805 file (magic 0x05080201).")
    if struct.unpack_from("<I", data, 8)[0] != len(data):
        raise ValueError("The .efx size field does not match the file size.")

    def take(at, size, what):
        if at + size > len(data):
            raise ValueError("The .efx file ends inside a %s at 0x%x." % (what, at))
        return data[at:at + size]

    def curves(at, count):
        out = []
        for _ in range(count):
            header = take(at, CURVE_HEADER_SIZE, "curve header")
            if struct.unpack_from("<I", header, 0)[0] != CURVE_MARKER:
                raise ValueError("Missing curve marker 0xbeef3333 at 0x%x." % at)
            key_count = struct.unpack_from("<I", header, 0x30)[0]
            start = at
            at += CURVE_HEADER_SIZE
            keys = []
            for _ in range(key_count):
                raw = take(at, KEY_SIZE, "curve key")
                if struct.unpack_from("<I", raw, 0)[0] != KEY_MARKER:
                    raise ValueError("Missing key marker 0xbeef4444 at 0x%x." % at)
                time, value = _f32(raw, 4, 2)
                keys.append(Key(time, value, struct.unpack_from("<I", raw, 12)[0]))
                at += KEY_SIZE
            out.append(Curve(start, header, tuple(keys)))
        return at, out

    def node(at, kind, size, depth):
        if depth > _MAX_DEPTH:
            raise ValueError("The .efx node tree is deeper than %d levels." % _MAX_DEPTH)
        raw = take(at, size, kind + " record")
        result = Node(at, kind, raw)
        at, result.curves = curves(at + size, result.fields["curve_count"])
        for _ in range(result.fields["child_count"]):
            type_ = take(at, 1, "node")[0]
            if type_ not in NODE_TYPES:
                raise ValueError("Unknown .efx node type %d at 0x%x." % (type_, at))
            at, child = node(at, *NODE_TYPES[type_], depth + 1)
            result.children.append(child)
        return at, result

    at, root = node(0x10, "root", ROOT_SIZE, 0)
    table = take(at, RESOURCE_TABLE_SIZE, "resource table")
    at += RESOURCE_TABLE_SIZE
    textures, models = struct.unpack_from("<II", table, 0)
    resources = []
    for index in range(textures + models):
        raw = take(at, RESOURCE_SIZE, "resource")
        marker = struct.unpack_from("<I", raw, 0)[0]
        if marker not in RESOURCE_KINDS:
            raise ValueError("Unknown .efx resource marker 0x%08x at 0x%x." % (marker, at))
        resources.append(Resource(index, RESOURCE_KINDS[marker], _read("str104", raw, 4),
                                  _read("str104", raw, 0x108), raw))
        at += RESOURCE_SIZE
    if at != len(data):
        raise ValueError("The .efx file has %d bytes after its last resource." % (len(data) - at))
    return Effect(data[:0x10], root, table, tuple(resources))


# ---------------------------------------------------------------------- evaluation (exact f32)
_ZERO, _ONE = F(0.0), F(1.0)
_RAND_SCALE = F(3.0517578125e-05)       # 0x636a10 (0x38000000)
_MINUS_ONE = F(-1.0)                    # 0x636a38
_PERCENT = F(0.009999999776482582)      # 0x636a3c (0x3c23d70a)


def evaluate_curve(keys, t, *, table=None, libc_5ddd90=None):
    """0x4bccb0(curve, t): the value of a key list at t, in exact f32.

    ``keys`` are ``Key``s, i.e. (time, value, ease) in file order. The eboot reads past the key vector
    when it has no keys, when it has one key and 0 < t < 1 (or t is NaN), and when the search ends
    on the last key (t at or past the last key's time but below 1). Those cases raise ``ValueError``.
    Elastic eases (19..21) need ``libc_5ddd90`` (see ``sifac_ps4_easing.ease``).
    """
    keys = tuple(keys)
    count = len(keys)
    if not count:
        raise ValueError("0x4bccb0 reads outside a curve without keys.")
    t = F(t)
    if _ZERO >= t:                                      # 0x4bccc0 (NaN falls through)
        return F(keys[0].value)
    if t >= _ONE:                                       # 0x4bccd5
        return F(keys[count - 1].value)
    index = 1                                           # fewer than 3 keys: the first segment
    if count >= 3:
        low, high = 1, count
        while True:                                     # 0x4bcd08
            middle = (low + high) // 2
            if t >= F(keys[middle].time):
                low = middle + 1
            else:
                high = middle
            if low >= high:
                break
        index = low
    if index >= count:
        raise ValueError("0x4bccb0 reads past the last key at t=%r." % float(t))
    start, end = keys[index - 1], keys[index]
    t0, t1, v0, v1 = F(start.time), F(end.time), F(start.value), F(end.value)
    with np.errstate(all="ignore"):
        if t1 > t0:                                     # 0x4bcd4c
            if t0 >= t:
                weight = _ZERO
            elif t >= t1:
                weight = _ONE
            else:
                weight = easing.ease(F(F(t - t0) / F(t1 - t0)), end.ease, table=table, libc_5ddd90=libc_5ddd90)
        elif t0 > t1:                                   # 0x4bcd98: a falling segment
            if t >= t0:
                weight = _ZERO
            elif t1 >= t:
                weight = _ONE
            else:
                x = F(_ONE - F(F(t - t0) / F(t1 - t0)))
                weight = easing.ease(x, end.ease, table=table, libc_5ddd90=libc_5ddd90)
        else:                                           # equal or NaN times
            weight = _ONE
        return easing.addss(v0, easing.mulss(F(v1 - v0), weight))     # 0x4bcdf7


def curve_time(mode, age, life, length):
    """The curve time of 0x4c1ddb..0x4c1e3f (mode = curve header +0x10, length = header +0x14).

    Mode 0 is age / life and mode 1 is age / length. Mode 2 is fmod(age, length) / length; the PLT
    import 0x5dfc80 is used as fmodf (R8 1.6), and fmodf is exact, so ``numpy.fmod`` gives the same
    bits for a finite age (a NaN or infinite age gives a NaN whose bits the PS4 libc decides; they are
    not proven). Each mode gives 0 when its divisor is not > 0, and any other mode gives 0. The evaluator
    clamps t itself. Proven at the quake modifier 0x4c1d20, where age is the modifier's accumulated
    time (state +0x20) and life is rec 0x1360. R8 1.6 gives the same three formulas for the particle
    curves (age = particle +0x60).
    """
    age, life, length = F(age), F(life), F(length)
    with np.errstate(all="ignore"):
        if mode == 2:
            return F(F(np.fmod(age, length)) / length) if length > _ZERO else _ZERO
        if mode == 1:
            return F(age / length) if length > _ZERO else _ZERO
        if mode == 0:
            return F(age / life) if life > _ZERO else _ZERO
    return _ZERO


class Lcg:
    """The particle random generator: state = state * 0x343fd + 0x269ec3, r = bits 16..30 of state."""

    def __init__(self, state):
        self.state = state & 0xFFFFFFFF

    def next15(self):
        self.state = (self.state * 0x343FD + 0x269EC3) & 0xFFFFFFFF      # 0x4d925d
        return (self.state >> 16) & 0x7FFF                                # bextr 0xf10


def roll_range(value, lcg):
    """0x4d9239..0x4d92e0: one roll of a ``Range`` in exact f32.

    A var that compares equal to 0 returns base and leaves the generator alone. Otherwise
    r = 2 * n * 2^-15 - 1 with n = ``lcg.next15()``, and the result is
    base + var * r (bit0: base + base * (var * r) * 0.01). Then come the min (bit1) and max (bit2)
    clamps. The lifetime caller multiplies the result by root +0x318, a runtime value not modeled here.
    The seed is runtime state, so the caller supplies the generator.
    """
    base, var = F(value.base), F(value.var)
    if var == _ZERO:                                     # vucomiss; jne / jnp
        return base
    with np.errstate(all="ignore"):
        r = F(F(lcg.next15()) * _RAND_SCALE)
        r = F(F(r + r) + _MINUS_ONE)
        spread = F(var * r)
        if value.flags & 1:
            spread = F(easing.mulss(base, spread) * _PERCENT)        # 0x4d929d: base * spread
        result = easing.addss(base, spread)                         # 0x4d92a9
    if value.flags & 2 and F(value.minimum) > result:
        result = F(value.minimum)
    if value.flags & 4 and result > F(value.maximum):
        result = F(value.maximum)
    return result


# ---------------------------------------------------------------------- ARC containers
class ArcEntry(NamedTuple):
    """One ARC entry: type tag, the u16 at +4 (the effect number of an ef.pac entry), the u16 at +6,
    the hash, the name and the absolute data range; ``children`` when the data is an ARC itself."""
    index: int
    type: str
    number: int
    ordinal: int
    hash: int
    name: str
    offset: int
    size: int
    children: tuple


_ARC = b"ARC\0"
_MAX_ARC_ENTRIES = 100000
_MAX_ARC_DEPTH = 4


def _align(value):
    return (value + 0x1F) // 0x20 * 0x20


def read_arc(data, base=0, end=None, *, depth=0):
    """The entries of the ARC at data[base:end] and of every ARC nested in them.

    Layout: 'ARC\\0', u32 file count at +8, u32 offsets from +0x30. Then the entry table, padded to
    0x20: char[4] type, u16 number, u16 ordinal, u32 hash, u16, u16 name size, u32, name, padded to
    0x20. At each offset is (u32 size, u32 data offset from there).
    """
    end = len(data) if end is None else end
    if end - base < 0x30 or bytes(data[base:base + 4]) != _ARC:
        if bytes(data[base:base + 4]) == b"cmp\0":
            raise ValueError("This SIFAC PAC is compressed; decompress it first.")
        raise ValueError("Invalid SIFAC ARC container.")
    files = struct.unpack_from("<I", data, base + 8)[0]
    if files > _MAX_ARC_ENTRIES or base + 0x30 + 4 * files > end:
        raise ValueError("Invalid SIFAC ARC entry count.")
    offsets = struct.unpack_from("<%dI" % files, data, base + 0x30)
    position = _align(0x30 + 4 * files)
    out = []
    for index, relative in enumerate(offsets):
        record = base + relative
        if base + position + 20 > end or record + 8 > end:
            raise ValueError("Invalid SIFAC ARC entry table.")
        tag = bytes(data[base + position:base + position + 4]).split(b"\0", 1)[0].decode("ascii")
        number, ordinal, digest, _, name_size, _ = struct.unpack_from("<HHIHHI", data, base + position + 4)
        name_at = base + position + 20
        if name_at + name_size > end:
            raise ValueError("Invalid SIFAC ARC entry name.")
        name = bytes(data[name_at:name_at + name_size]).split(b"\0", 1)[0].decode("utf-8")
        position = _align(position + 20 + name_size)
        size, local = struct.unpack_from("<II", data, record)
        start = record + local
        if start + size > end:
            raise ValueError("Invalid SIFAC ARC entry bounds.")
        children = ()
        if size >= 0x30 and bytes(data[start:start + 4]) == _ARC and depth < _MAX_ARC_DEPTH:
            children = read_arc(data, start, start + size, depth=depth + 1)
        out.append(ArcEntry(index, tag, number, ordinal, digest, name, start, size, children))
    return tuple(out)


def _map(path):
    with open(path, "rb") as handle:
        return mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)


class EffectFile(NamedTuple):
    pac: str             # "ef.pac" or "ef2.pac"
    number: int          # the u16 at the archive entry +4
    archive: ArcEntry    # the <name>.efxa entry
    entry: ArcEntry      # its efx entry
    data: bytes

    def decode(self):
        return decode(self.data)


class EffectPacs:
    """ef.pac and ef2.pac, searched in that order like 0x6eff0 (ef.pac = mgr +0x28, ef2.pac = mgr +0x38).

    A number is matched against the top-level entries of type 'efx' (R8 1.2). The data is the single
    'efx' entry inside that <name>.efxa archive. A number that two entries of one PAC share is refused,
    because 0x411d50's choice between them is not traced.
    """

    NAMES = ("ef.pac", "ef2.pac")

    def __init__(self, ef_pac, ef2_pac):
        self._data = {"ef.pac": ef_pac, "ef2.pac": ef2_pac}
        self._entries = {name: read_arc(data) for name, data in self._data.items()}

    @classmethod
    def open(cls, directory):
        directory = Path(directory)
        return cls(*(_map(directory / name) for name in cls.NAMES))

    def close(self):
        for data in self._data.values():
            if isinstance(data, mmap.mmap):
                data.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _file(self, pac, archive):
        inner = [entry for entry in archive.children if entry.type == "efx"]
        if len(inner) != 1:
            raise ValueError("%s entry %s does not hold exactly one .efx file." % (pac, archive.name))
        entry = inner[0]
        return EffectFile(pac, archive.number, archive, entry, bytes(self._data[pac][entry.offset:entry.offset
                                                                                  + entry.size]))

    def files(self):
        """Every effect, ef.pac first, in archive order."""
        for pac in self.NAMES:
            for archive in self._entries[pac]:
                if archive.type == "efx":
                    yield self._file(pac, archive)

    def find(self, number):
        """The effect 0x6eff0 loads for ``number`` (truncated to u16), or None."""
        number &= 0xFFFF
        for pac in self.NAMES:
            found = [a for a in self._entries[pac] if a.type == "efx" and a.number == number]
            if len(found) > 1:
                raise ValueError("%s has %d entries numbered %d." % (pac, len(found), number))
            if found:
                return self._file(pac, found[0])
        return None


# ---------------------------------------------------------------------- stage -> effect table
_SYMBOL = b"SYM\0\x18\0\0\0"
_SYMBOL_FIELDS = struct.Struct("<QQ4xI")
_GIMMICK_TABLE = b"s_gimmick_datas\0"
GIMMICK_ROW_SIZE = 0x70
EFFECT_KINDS = {4: "node", 6: "monitor"}
_MAX_GMK_SIZE = 1 << 20


class StageEffectCall(NamedTuple):
    """One effect call of a stage: a s_gimmick_datas row of kind 4 or 6 (jump table 0x5f9a60).

    Kind 4 attaches the effect to the stage node whose name equals ``attachment`` (0x22e710), or to
    no node (0xffff) without one. Kind 6 spawns it for each monitor object (0x22e052 -> 0x23dee0).
    The runtime override by a global number (0x23e190) is not modeled. ``effect`` is the row's raw
    u32 at +0x58; 0x6eff0 uses ``effect & 0xffff``.
    """
    stage: str
    ordinal: int
    gimmick_id: int
    name: str
    kind: int
    attachment: str
    effect: int


def _gmk_name(data, offset):
    if not offset:
        return None
    if 12 <= offset < len(data):
        end = data.find(b"\0", offset, offset + 256)
        if end > offset:
            return data[offset:end].decode("utf-8")
    raise ValueError("Invalid SIFAC stage gimmick string pointer.")


def gimmick_effect_calls(gmk, stage=None):
    """The kind 4 / kind 6 rows of a decoded gimmick_data.gmk (BLBN) in table order."""
    gmk = bytes(gmk)
    if not 12 <= len(gmk) <= _MAX_GMK_SIZE or gmk[:4] != b"BLBN":
        raise ValueError("Invalid SIFAC stage gimmick file.")
    table = None
    symbol = gmk.find(_SYMBOL, 12)
    while 0 <= symbol <= len(gmk) - 36:
        if symbol % 4 == 0:
            start, name, size = _SYMBOL_FIELDS.unpack_from(gmk, symbol + 12)
            if gmk[name:name + len(_GIMMICK_TABLE)] == _GIMMICK_TABLE:
                if table is not None or start < 12 or start + size > len(gmk) or size % GIMMICK_ROW_SIZE:
                    raise ValueError("Invalid SIFAC stage gimmick table.")
                table = (start, size // GIMMICK_ROW_SIZE)
        symbol = gmk.find(_SYMBOL, symbol + len(_SYMBOL))
    if table is None:
        raise ValueError("SIFAC stage gimmick table is missing.")
    calls = []
    for ordinal in range(table[1]):
        row = table[0] + ordinal * GIMMICK_ROW_SIZE
        kind = struct.unpack_from("<I", gmk, row + 0x20)[0]
        if kind not in EFFECT_KINDS:
            continue
        name, attachment = (struct.unpack_from("<Q", gmk, row + at)[0] for at in (0x18, 0x38))
        calls.append(StageEffectCall(stage, ordinal, struct.unpack_from("<I", gmk, row)[0], _gmk_name(gmk, name),
                                     kind, _gmk_name(gmk, attachment), struct.unpack_from("<I", gmk, row + 0x58)[0]))
    return tuple(calls)


def stage_gimmick_data(stage_pac):
    """The bytes of the single gimmick_data.gmk entry in an (uncompressed) stage PAC."""
    found = []

    def visit(entries):
        for entry in entries:
            if entry.type == "gmk" and entry.name == "gimmick_data.gmk":
                found.append(entry)
            visit(entry.children)
    visit(read_arc(stage_pac))
    if len(found) != 1:
        raise ValueError("The stage PAC holds %d gimmick_data.gmk entries." % len(found))
    return bytes(stage_pac[found[0].offset:found[0].offset + found[0].size])


def stage_effect_table(stage_dir):
    """{stage name: StageEffectCall tuple} for every stNNN.pac in ``stage_dir``."""
    table = {}
    for path in sorted(Path(stage_dir).glob("st*.pac")):
        data = _map(path)
        try:
            table[path.stem] = gimmick_effect_calls(stage_gimmick_data(data), path.stem)
        finally:
            data.close()
    return table
