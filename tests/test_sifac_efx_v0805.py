"""The SIFAC .efx v0805 decoder, curve evaluator, range roll and stage effect table.

The always-run tests use synthetic files. With SIFAC_TEST_EFFECT_PAC_DIR (the
directory holding the original ef.pac and ef2.pac), every original effect must
decode to its exact end and rebuild byte for byte. With SIFAC_TEST_STAGE_PAC_DIR
as well (the original stNNN.pac files), the stage effect table is checked
against R8 sections 1.4 and 1.5. With SIFAC_TEST_EBOOT and unicorn, the eboot's
0x4bccb0 and its range roll run under emulation and are compared bit for bit.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import random
import struct
import unittest

import numpy as np

from webtools.core import sifac_efx_v0805 as efx
from webtools.core import sifac_ps4_easing as easing

try:
    from tests import sifac_eboot_unicorn as emu
except ImportError:                                  # run from tests/
    import sifac_eboot_unicorn as emu


F = np.float32
NAN = easing.f32_from_bits(0x7FC00000)
_EBOOT = os.environ.get("SIFAC_TEST_EBOOT")
_EFFECTS = os.environ.get("SIFAC_TEST_EFFECT_PAC_DIR")
_STAGES = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_HAVE_EFFECTS = bool(_EFFECTS) and (Path(_EFFECTS or ".") / "ef.pac").is_file()
_HAVE_STAGES = bool(_STAGES) and Path(_STAGES or ".").is_dir()
# sha256 of the canonical JSON of the 253 stage effect calls (R8 1.4) of the 30 original stages.
_STAGE_TABLE_SHA256 = "96127af6b5f742bee047105394cc2f8bb0ef544ff64c2aadb97d8a093865a64c"


# ---------------------------------------------------------------------- synthetic files
def _record(size, node_type, name, curves, children, poke=()):
    raw = bytearray(size)
    raw[0] = node_type
    encoded = name.encode("cp932")
    raw[0x28:0x28 + len(encoded)] = encoded
    struct.pack_into("<II", raw, 0xA8, curves, children)
    for offset, fmt, *values in poke:
        struct.pack_into(fmt, raw, offset, *values)
    return bytes(raw)


def _curve(channel, mode, length, keys, marker=efx.CURVE_MARKER, key_marker=efx.KEY_MARKER):
    header = bytearray(efx.CURVE_HEADER_SIZE)
    struct.pack_into("<IBB", header, 0, marker, 1, 0)
    struct.pack_into("<IIf", header, 0x0C, channel, mode, length)
    struct.pack_into("<I", header, 0x20, 8)
    struct.pack_into("<I", header, 0x30, len(keys))
    return bytes(header) + b"".join(struct.pack("<IffI", key_marker, t, v, e) for t, v, e in keys)


def _resource(marker, name, path):
    raw = bytearray(efx.RESOURCE_SIZE)
    struct.pack_into("<I", raw, 0, marker)
    raw[4:4 + len(name)] = name.encode()
    raw[0x108:0x108 + len(path)] = path.encode()
    return bytes(raw)


def _file(body, textures=(), models=(), extra=b""):
    table = bytearray(efx.RESOURCE_TABLE_SIZE)
    struct.pack_into("<II", table, 0, len(textures), len(models))
    tail = bytes(table) + b"".join(textures) + b"".join(models) + extra
    size = 0x10 + len(body) + len(tail)
    return struct.pack("<IIII", efx.MAGIC, 7, size, 9) + body + tail


_INSTANCE_POKE = (
    (0xE0, "<ffIIff", 10.0, 2.0, 0, 0, 0.0, 0.0),
    (0x17C, "<I", 3),
    (0x184, "<f", 2.5),
    (0x188, "<3f", 1.0, 2.0, 3.0),
    (0x194, "<ff", 10.0, 30.0),
    (0x448, "<ffIIff", 60.0, 50.0, 7, 1 | 2, 45.0, 0.0),
    (0x464, "<I", 3),                                # draw mode: not a named field, kept raw
    (0x588, "<I", 2),
    (0x1000, "<I", 0xDEADBEEF),                      # an unknown byte range
    (0x13E8, "<I", 0b101),
    (0x598 + 0 * 0x134 + 4, "<iI", 0, 1),
    (0x598 + 1 * 0x134 + 4, "<iI", 1, 0),
    (0x598 + 2 * 0x134 + 4, "<iI", -1, 1),
    (0x598 + 3 * 0x134 + 4, "<iI", 1, 3),
)


def _synthetic():
    root = _record(efx.ROOT_SIZE, 0, "root", 1, 2, ((0xD4, "<I", 60),))
    root_curve = _curve(0x300, 0, 0.0, ((0.0, 0.0, 0), (0.5, 1.0, 4), (1.0, 0.0, 0)))
    instance = _record(efx.INSTANCE_SIZE, 1, "\u82b1\u706b", 1, 1, _INSTANCE_POKE)
    instance_curve = _curve(0x101, 2, 30.0, ((0.0, 1.0, 0), (1.0, 2.0, 0)))
    group = _record(efx.GROUP_SIZE, 3, "inner", 0, 0)
    group2 = _record(efx.GROUP_SIZE, 3, "second", 0, 0)
    body = root + root_curve + instance + instance_curve + group + group2
    return _file(body, [_resource(efx.TEXTURE_MARKER, "tex_a", "C:/a.tga")],
                 [_resource(efx.MODEL_MARKER, "mdl_b", "C:/b.DAE")])


class DecodeTests(unittest.TestCase):
    def test_tree_fields_and_round_trip(self):
        data = _synthetic()
        effect = efx.decode(data)
        self.assertEqual(effect.to_bytes(), data)
        self.assertEqual(effect.stats(), {"root": 1, "instance": 1, "group": 2, "curve": 2, "key": 5,
                                          "texture": 1, "model": 1})
        self.assertEqual([n.kind for n in effect.nodes()], ["root", "instance", "group", "group"])
        self.assertEqual([n.name for n in effect.nodes()], ["root", "\u82b1\u706b", "inner", "second"])
        root, instance = effect.root, effect.root.children[0]
        self.assertEqual(root.fields["source_fps"], 60)
        self.assertEqual(instance.offset, 0x10 + efx.ROOT_SIZE + 0x40 + 3 * 0x10)
        fields = instance.fields
        self.assertEqual(fields["emit_duration_frames"], efx.Range(10.0, 2.0, 0, 0, 0.0, 0.0))
        self.assertEqual(fields["particle_lifetime_frames"], efx.Range(60.0, 50.0, 7, 3, 45.0, 0.0))
        self.assertEqual((fields["emitter_shape"], fields["shape_radius"], fields["shape_box_size"]),
                         (3, 2.5, (1.0, 2.0, 3.0)))
        self.assertEqual((fields["shape_angle_min_deg"], fields["shape_angle_max_deg"]), (10.0, 30.0))
        self.assertEqual(fields["blend_mode"], 2)
        self.assertEqual(instance.modifiers(), ("decay", "wind"))
        self.assertEqual(instance.texture_slots(), [(0, 0), (3, 1)])
        self.assertNotIn("draw_mode", fields)
        self.assertEqual(struct.unpack_from("<I", instance.raw, 0x464)[0], 3)
        self.assertEqual(struct.unpack_from("<I", instance.raw, 0x1000)[0], 0xDEADBEEF)
        curve = instance.curves[0]
        self.assertEqual((curve.channel, curve.channel_name, curve.time_mode, curve.length), (0x101, "width", 2, 30.0))
        self.assertEqual(root.curves[0].evaluate(0.25), 0.25)           # quad_in(0.5) on the first segment
        self.assertEqual([(r.kind, r.name, r.source_path) for r in effect.resources],
                         [("texture", "tex_a", "C:/a.tga"), ("model", "mdl_b", "C:/b.DAE")])
        self.assertEqual((effect.texture_count, effect.model_count), (1, 1))
        self.assertEqual(effect.header, data[:16])

    def test_channel_table(self):
        self.assertEqual(len(efx.CHANNELS), 78)
        self.assertEqual(len(set(efx.CHANNELS.values())), 77)       # "scale" is 0x100 and 0x402

    def _refused(self, data, message):
        with self.assertRaisesRegex(ValueError, message):
            efx.decode(data)

    def test_refusals(self):
        data = _synthetic()
        self._refused(b"\0" * 4 + data[4:], "magic")
        self._refused(data + b"\0", "size field")
        longer = _file(_synthetic()[0x10:-(efx.RESOURCE_TABLE_SIZE + 2 * efx.RESOURCE_SIZE)],
                       [_resource(efx.TEXTURE_MARKER, "t", "p")], [_resource(efx.MODEL_MARKER, "m", "p")], b"\0")
        self._refused(longer, "after its last resource")
        short = bytearray(data[:-efx.RESOURCE_SIZE])
        struct.pack_into("<I", short, 8, len(short))
        self._refused(bytes(short), "ends inside a resource")
        root = _record(efx.ROOT_SIZE, 0, "r", 1, 0)
        self._refused(_file(root + _curve(0, 0, 0.0, (), marker=0)), "curve marker")
        self._refused(_file(root + _curve(0, 0, 0.0, ((0.0, 0.0, 0),), key_marker=0)), "key marker")
        child = _record(efx.GROUP_SIZE, 2, "g", 0, 0)
        self._refused(_file(_record(efx.ROOT_SIZE, 0, "r", 0, 1) + child), "node type 2")
        self._refused(_file(_record(efx.ROOT_SIZE, 0, "r", 0, 0), [_resource(0x1234, "x", "y")]), "resource marker")

    def test_unproven_modifier_bits(self):
        instance = _record(efx.INSTANCE_SIZE, 1, "i", 0, 0, ((0x13E8, "<I", 1 << 9),))
        node = efx.decode(_file(_record(efx.ROOT_SIZE, 0, "r", 0, 1) + instance)).root.children[0]
        with self.assertRaisesRegex(ValueError, "not proven"):
            node.modifiers()


# ---------------------------------------------------------------------- curves
def _keys(*rows):
    return tuple(efx.Key(F(t), F(v), e) for t, v, e in rows)


def _linear_reference(keys, t):
    """Linear keys with rising times from 0 to 1, by a linear scan and double arithmetic."""
    t = float(F(t))
    if t <= 0:
        return F(keys[0].value)
    if t >= 1:
        return F(keys[-1].value)
    k = next(i for i in range(1, len(keys)) if t < float(keys[i].time))
    t0, t1, v0, v1 = (float(x) for x in (keys[k - 1].time, keys[k].time, keys[k - 1].value, keys[k].value))
    weight = F(F(t - t0) / F(t1 - t0)) if t > t0 else F(0)
    return F(v0 + float(F(float(F(v1 - v0)) * float(weight))))


class CurveTests(unittest.TestCase):
    def test_endpoints(self):
        keys = _keys((0.0, 3.0, 0), (0.5, 5.0, 0), (1.0, 7.0, 0))
        for t, value in ((-1.0, 3.0), (0.0, 3.0), (-0.0, 3.0), (1.0, 7.0), (5.0, 7.0), (math.inf, 7.0)):
            self.assertEqual(efx.evaluate_curve(keys, t), value, t)

    def test_segments_and_end_key_ease(self):
        keys = _keys((0.0, 0.0, 9), (0.5, 10.0, 0), (1.0, 20.0, 4))
        self.assertEqual(efx.evaluate_curve(keys, 0.25), 5.0)          # linear: the end key's ease 0
        self.assertEqual(efx.evaluate_curve(keys, 0.75), 12.5)         # quad_in: 10 + 10 * 0.5^2
        self.assertEqual(efx.evaluate_curve(keys, 0.5), 10.0)
        two = _keys((0.0, 0.0, 0), (1.0, 1.0, 4))
        self.assertEqual(efx.evaluate_curve(two, 0.5), 0.25)

    def test_binary_search_against_a_linear_scan(self):
        rng = random.Random(1211)
        for _ in range(400):
            n = rng.randint(2, 12)
            times = sorted({F(rng.random()) for _ in range(n - 2)} - {F(0), F(1)})
            keys = _keys(*[(t, rng.uniform(-100, 100), 0) for t in [0.0] + times + [1.0]])
            for t in [rng.random() for _ in range(20)] + [float(k.time) for k in keys]:
                self.assertEqual(efx.evaluate_curve(keys, t), _linear_reference(keys, t), (keys, t))

    def test_falling_equal_and_nan_segments(self):
        falling = _keys((0.75, 0.0, 0), (0.25, 8.0, 0))
        self.assertEqual(efx.evaluate_curve(falling, 0.5), 4.0)
        self.assertEqual(efx.evaluate_curve(falling, 0.8), 0.0)
        self.assertEqual(efx.evaluate_curve(falling, 0.1), 8.0)
        self.assertEqual(efx.evaluate_curve(_keys((0.5, 1.0, 0), (0.5, 3.0, 0)), 0.3), 3.0)
        self.assertEqual(efx.evaluate_curve(_keys((0.0, 1.0, 0), (NAN, 3.0, 0)), 0.3), 3.0)
        three = _keys((0.0, 1.0, 0), (0.5, 2.0, 0), (1.0, 3.0, 0))
        self.assertTrue(math.isnan(efx.evaluate_curve(three, NAN)))

    def test_out_of_bounds_reads_are_refused(self):
        with self.assertRaisesRegex(ValueError, "without keys"):
            efx.evaluate_curve((), 0.0)
        one = _keys((0.0, 4.0, 0))
        self.assertEqual(efx.evaluate_curve(one, 0.0), 4.0)
        self.assertEqual(efx.evaluate_curve(one, 1.0), 4.0)
        with self.assertRaisesRegex(ValueError, "past the last key"):
            efx.evaluate_curve(one, 0.5)
        with self.assertRaisesRegex(ValueError, "past the last key"):
            efx.evaluate_curve(_keys((0.0, 0.0, 0), (0.5, 1.0, 0), (0.6, 2.0, 0)), 0.7)

    def test_elastic_needs_the_libc_stand_in(self):
        keys = _keys((0.0, 0.0, 0), (1.0, 1.0, 19))
        with self.assertRaises(easing.UnprovenLibcError):
            efx.evaluate_curve(keys, 0.5)
        value = efx.evaluate_curve(keys, 0.5, libc_5ddd90=lambda x: F(2.0) ** F(x))
        self.assertEqual(value, easing.ease(0.5, 19, libc_5ddd90=lambda x: F(2.0) ** F(x)))


class TimeTests(unittest.TestCase):
    def test_modes(self):
        self.assertEqual(efx.curve_time(0, 30, 60, 0), 0.5)
        self.assertEqual(efx.curve_time(0, 30, 0, 60), 0.0)
        self.assertEqual(efx.curve_time(0, 30, -1, 60), 0.0)
        self.assertEqual(efx.curve_time(1, 15, 0, 60), 0.25)
        self.assertEqual(efx.curve_time(1, 15, 60, 0), 0.0)
        self.assertEqual(efx.curve_time(2, 75, 0, 60), 0.25)
        self.assertEqual(efx.curve_time(2, -15, 0, 60), -0.25)          # C fmod keeps the sign of age
        self.assertEqual(efx.curve_time(2, F(0.7), 0, F(0.2)), F(np.fmod(F(0.7), F(0.2))) / F(0.2))
        self.assertEqual(efx.curve_time(2, 75, 0, NAN), 0.0)
        self.assertTrue(math.isnan(efx.curve_time(2, math.inf, 0, 60)))
        for mode in (3, 8, 0xFFFFFFFF):
            self.assertEqual(efx.curve_time(mode, 30, 60, 60), 0.0)


# ---------------------------------------------------------------------- ranges
def _roll_reference(value, n):
    """The roll in double arithmetic with one f32 rounding per eboot step (exact for + - * /)."""
    def r32(x):
        return float(F(x))
    base, var = float(value.base), float(value.var)
    if var == 0:
        return F(base)
    r = r32(r32(r32(n * 2.0 ** -15) * 2) - 1)
    spread = r32(var * r)
    if value.flags & 1:
        spread = r32(r32(base * spread) * float(F(0.01)))
    result = r32(base + spread)
    if value.flags & 2 and float(value.minimum) > result:
        result = float(value.minimum)
    if value.flags & 4 and result > float(value.maximum):
        result = float(value.maximum)
    return F(result)


def _range(base, var, flags=0, minimum=0.0, maximum=0.0, raw_8=0):
    return efx.Range(F(base), F(var), raw_8, flags, F(minimum), F(maximum))


class RangeTests(unittest.TestCase):
    def test_generator_is_the_msvc_sequence(self):
        lcg = efx.Lcg(1)
        self.assertEqual([lcg.next15() for _ in range(5)], [41, 18467, 6334, 26500, 19169])

    def test_zero_var_keeps_the_generator(self):
        for var in (0.0, -0.0):
            lcg = efx.Lcg(5)
            self.assertEqual(efx.roll_range(_range(7.5, var, 7, 100, -100), lcg), 7.5)
            self.assertEqual(lcg.state, 5)

    def test_values(self):
        self.assertEqual(efx.roll_range(_range(10, 2), efx.Lcg(1)), 8.0050048828125)
        self.assertEqual(efx.roll_range(_range(10, 2, 2, minimum=9), efx.Lcg(1)), 9.0)
        self.assertEqual(efx.roll_range(_range(10, 2, 4, maximum=8), efx.Lcg(1)), 8.0)
        self.assertEqual(efx.roll_range(_range(200, 10, 1), efx.Lcg(1)), _roll_reference(_range(200, 10, 1), 41))
        lcg = efx.Lcg(1)
        efx.roll_range(_range(1, 1), lcg)
        self.assertEqual(lcg.state, (0x343FD + 0x269EC3) & 0xFFFFFFFF)

    def test_against_double_arithmetic(self):
        rng = random.Random(7)
        for _ in range(3000):
            value = _range(rng.uniform(-500, 500), rng.choice([rng.uniform(-50, 50), 0.0, 1e-3]), rng.randrange(8),
                           rng.uniform(-500, 500), rng.uniform(-500, 500))
            seed = rng.getrandbits(32)
            expected = _roll_reference(value, (((seed * 0x343FD + 0x269EC3) & 0xFFFFFFFF) >> 16) & 0x7FFF)
            self.assertEqual(efx.roll_range(value, efx.Lcg(seed)), expected, (value, seed))


# ---------------------------------------------------------------------- archives and stages
def _arc(entries, label=b"x.pac"):
    """entries: (type, number, ordinal, name, data)."""
    count = len(entries)
    table = bytearray()
    for tag, number, ordinal, name, _ in entries:
        encoded = name.encode() + b"\0"
        row = tag.encode().ljust(4, b"\0") + struct.pack("<HHIHHI", number, ordinal, 0x1234, 0, len(encoded), 0)
        row += encoded
        table += row + b"\0" * (-len(row) % 0x20)
    head = 0x30 + 4 * count
    head += -head % 0x20
    position = head + len(table)
    offsets, blobs = [], bytearray()
    for *_, data in entries:
        record = position + len(blobs)
        offsets.append(record)
        blob = struct.pack("<II", len(data), 0x20) + b"\0" * 0x18 + data
        blobs += blob + b"\0" * (-len(blob) % 0x20)
    out = bytearray(b"ARC\0" + b"\0" * 4 + struct.pack("<I", count) + b"\0" * 4 + label.ljust(0x20, b"\0"))
    out += struct.pack("<%dI" % count, *offsets)
    out += b"\0" * (head - len(out))
    return bytes(out + table + blobs)


def _efxa(name, number, data, extra=()):
    return ("efx", number, 0, name + ".efxa", _arc([("efx", 0, 0, name, data)] + list(extra)))


def _gmk(rows, tables=1):
    """rows: (id, name, kind, attachment, effect)."""
    strings, names = bytearray(), {}
    base = 0x100
    for text in [r[1] for r in rows] + [r[3] for r in rows if r[3]] + ["s_gimmick_datas"]:
        if text not in names:
            names[text] = base + len(strings)
            strings += text.encode() + b"\0"
    table_at = base + len(strings)
    table_at += -table_at % 8
    data = bytearray(table_at + efx.GIMMICK_ROW_SIZE * len(rows))
    data[:4] = b"BLBN"
    data[base:base + len(strings)] = strings
    for i, (gid, name, kind, attachment, effect) in enumerate(rows):
        row = table_at + i * efx.GIMMICK_ROW_SIZE
        struct.pack_into("<I", data, row, gid)
        struct.pack_into("<QI", data, row + 0x18, names[name], kind)
        struct.pack_into("<Q", data, row + 0x38, names[attachment] if attachment else 0)
        struct.pack_into("<I", data, row + 0x58, effect)
    for k in range(tables):
        struct.pack_into("<8s4sQQ4xI", data, 0x20 + 0x28 * k, b"SYM\0\x18\0\0\0", b"\0" * 4, table_at,
                         names["s_gimmick_datas"], efx.GIMMICK_ROW_SIZE * len(rows))
    return bytes(data)


class ArchiveTests(unittest.TestCase):
    def test_lookup_order_and_truncation(self):
        a, b, c = (_file(_record(efx.ROOT_SIZE, 0, name, 0, 0)) for name in ("a", "b", "c"))
        ef = _arc([_efxa("ef_001_a", 1, a), _efxa("ef_005_b", 5, b, [("tex", 0, 1, "t", b"bitmap")])])
        ef2 = _arc([_efxa("ef_812_c", 812, c), _efxa("ef_005_d", 5, c)])
        pacs = efx.EffectPacs(ef, ef2)
        self.assertEqual([(f.pac, f.number, f.entry.name) for f in pacs.files()],
                         [("ef.pac", 1, "ef_001_a"), ("ef.pac", 5, "ef_005_b"), ("ef2.pac", 812, "ef_812_c"),
                          ("ef2.pac", 5, "ef_005_d")])
        found = pacs.find(5)
        self.assertEqual((found.pac, found.archive.name, found.data), ("ef.pac", "ef_005_b.efxa", b))
        self.assertEqual(pacs.find(812 + 0x10000).pac, "ef2.pac")
        self.assertIsNone(pacs.find(2))
        self.assertEqual(found.decode().to_bytes(), b)
        duplicate = efx.EffectPacs(_arc([_efxa("x", 3, a), _efxa("y", 3, a)]), ef2)
        with self.assertRaisesRegex(ValueError, "entries numbered 3"):
            duplicate.find(3)

    def test_arc_refusals(self):
        with self.assertRaisesRegex(ValueError, "compressed"):
            efx.read_arc(b"cmp\0" + b"\0" * 60)
        with self.assertRaisesRegex(ValueError, "Invalid SIFAC ARC container"):
            efx.read_arc(b"\0" * 64)
        broken = bytearray(_arc([("efx", 1, 0, "a", b"data")]))
        struct.pack_into("<I", broken, 0x30, len(broken) - 4)
        with self.assertRaisesRegex(ValueError, "entry"):
            efx.read_arc(bytes(broken))

    def test_gimmick_rows(self):
        gmk = _gmk([(70, "fireFlower", 4, "locate_ef_Fireflower", 5), (80, "kamihubuki", 4, None, 6),
                    (90, "monitor", 6, "mon_001", 87), (91, "palette", 1, None, 44), (92, "laser", 5, None, 9)])
        calls = efx.gimmick_effect_calls(gmk, "st999")
        self.assertEqual(calls, (efx.StageEffectCall("st999", 0, 70, "fireFlower", 4, "locate_ef_Fireflower", 5),
                                 efx.StageEffectCall("st999", 1, 80, "kamihubuki", 4, None, 6),
                                 efx.StageEffectCall("st999", 2, 90, "monitor", 6, "mon_001", 87)))
        stage = _arc([("mdls", 0, 0, "model.pac", _arc([])),
                      ("dats", 0, 1, "data.pac", _arc([("gmk", 0, 0, "gimmick_data.gmk", gmk)]))])
        self.assertEqual(efx.stage_gimmick_data(stage), gmk)
        with self.assertRaisesRegex(ValueError, "0 gimmick_data.gmk"):
            efx.stage_gimmick_data(_arc([("dats", 0, 0, "data.pac", _arc([]))]))

    def test_gimmick_refusals(self):
        rows = [(1, "a", 4, None, 1)]
        with self.assertRaisesRegex(ValueError, "Invalid SIFAC stage gimmick file"):
            efx.gimmick_effect_calls(b"XXXX" + _gmk(rows)[4:])
        with self.assertRaisesRegex(ValueError, "table"):
            efx.gimmick_effect_calls(_gmk(rows, tables=2))
        with self.assertRaisesRegex(ValueError, "missing"):
            efx.gimmick_effect_calls(_gmk(rows, tables=0))
        bad = bytearray(_gmk(rows))
        table_at = struct.unpack_from("<Q", bad, 0x20 + 12)[0]
        struct.pack_into("<Q", bad, table_at + 0x18, len(bad) + 5)
        with self.assertRaisesRegex(ValueError, "string pointer"):
            efx.gimmick_effect_calls(bytes(bad))


# ---------------------------------------------------------------------- the original data
@unittest.skipUnless(_HAVE_EFFECTS, "Set SIFAC_TEST_EFFECT_PAC_DIR to the folder with the original ef.pac and ef2.pac.")
class OriginalEffectTests(unittest.TestCase):
    def test_every_effect_parses_to_its_end(self):
        totals, fps, numbers = {}, {}, {}
        with efx.EffectPacs.open(_EFFECTS) as pacs:
            for effect_file in pacs.files():
                effect = effect_file.decode()
                self.assertEqual(effect.to_bytes(), effect_file.data, effect_file.entry.name)
                for key, value in effect.stats().items():
                    totals[key] = totals.get(key, 0) + value
                source_fps = effect.root.fields["source_fps"]
                fps[source_fps] = fps.get(source_fps, 0) + 1
                numbers.setdefault(effect_file.pac, []).append(effect_file.number)
                self.assertEqual(int(effect_file.entry.name.split("_")[1]), effect_file.number)
                for node in effect.nodes():
                    if node.kind == "instance":
                        node.modifiers()
                        for _, index in node.texture_slots():
                            self.assertLess(index, len(effect.resources))
                    for curve in node.curves:
                        self.assertIn(curve.channel, efx.CHANNELS)
                        self.assertIn(curve.time_mode, efx.TIME_MODES)
        self.assertEqual(totals, {"root": 330, "instance": 2857, "group": 8, "curve": 6018, "key": 24001,
                                  "texture": 1337, "model": 67})
        self.assertEqual(fps, {60: 328, 30: 2})
        self.assertEqual((len(numbers["ef.pac"]), len(set(numbers["ef.pac"]))), (329, 329))
        self.assertEqual(numbers["ef2.pac"], [812])


def _canonical(table):
    rows = [list(call) for calls in table.values() for call in calls]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@unittest.skipUnless(_HAVE_EFFECTS and _HAVE_STAGES,
                     "Set SIFAC_TEST_EFFECT_PAC_DIR and SIFAC_TEST_STAGE_PAC_DIR to the original PAC folders.")
class OriginalStageTests(unittest.TestCase):
    def test_stage_effect_table(self):
        table = efx.stage_effect_table(_STAGES)
        calls = [call for rows in table.values() for call in rows]
        self.assertEqual(len(table), 30)
        self.assertEqual(len(calls), 253)
        self.assertEqual(sum(c.kind == 4 for c in calls), 129)
        self.assertEqual(sum(c.kind == 6 for c in calls), 124)
        self.assertEqual(_canonical(table), _STAGE_TABLE_SHA256)
        self.assertEqual(table["st001"][0], efx.StageEffectCall("st001", 17, 70, "fireFlower", 4,
                                                                "locate_ef_Fireflower", 5))
        numbers = sorted({c.effect & 0xFFFF for c in calls})
        self.assertEqual(len(numbers), 68)
        shapes, blends, modifiers, modes, eases, models = {}, {}, {}, {}, set(), []
        instances = 0
        with efx.EffectPacs.open(_EFFECTS) as pacs:
            for number in numbers:
                found = pacs.find(number)
                self.assertEqual(found.pac, "ef.pac")
                effect = found.decode()
                self.assertEqual(effect.root.fields["source_fps"], 60)
                self.assertEqual(effect.stats()["group"], 0)
                if effect.model_count:
                    models.append(found.archive.name[:6])
                for node in effect.nodes():
                    if node.kind == "instance":
                        instances += 1
                        shape, blend = node.fields["emitter_shape"], node.fields["blend_mode"]
                        shapes[shape] = shapes.get(shape, 0) + 1
                        blends[blend] = blends.get(blend, 0) + 1
                        for name in node.modifiers():
                            modifiers[name] = modifiers.get(name, 0) + 1
                    for curve in node.curves:
                        modes[curve.time_mode] = modes.get(curve.time_mode, 0) + 1
                        eases.update(key.ease for key in curve.keys)
        # R8 1.5 (draw modes are not decoded here).
        self.assertEqual(instances, 319)
        self.assertEqual(shapes, {0: 175, 3: 105, 1: 23, 2: 15, 8: 1})
        self.assertEqual(blends, {0: 243, 2: 59, 5: 11, 4: 3, 1: 2, 3: 1})
        self.assertEqual(modifiers, {"decay": 83, "gravity": 74, "rand": 51, "wind": 36, "mod4": 25, "spin": 4})
        self.assertEqual(modes, {0: 557, 2: 59, 1: 30})
        self.assertEqual(len(eases), 17)
        self.assertEqual(models, ["ef_001", "ef_007", "ef_008", "ef_009", "ef_010", "ef_017", "ef_027", "ef_037",
                                  "ef_039"])


# ---------------------------------------------------------------------- the eboot itself
def _exp2(x):
    """A stand-in for the libc import 0x5ddd90 (its identity is not proven); both sides use it."""
    return F(2.0) ** F(x)


def _same(a, b):
    return easing.f32_bits(a) == easing.f32_bits(b)


@unittest.skipUnless(_EBOOT and Path(_EBOOT).is_file() and emu.available(),
                     "Set SIFAC_TEST_EBOOT to the CUSA24620 eboot.bin and install unicorn and capstone.")
class EbootEmulationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.machine = emu.EfxMachine(Path(_EBOOT).read_bytes(), sincosf=easing.msun_sincosf, libc_5ddd90=_exp2)

    def _compare_curve(self, keys, t):
        try:
            expected = efx.evaluate_curve(keys, t, libc_5ddd90=_exp2)
        except ValueError:
            return False                                         # the eboot would read out of bounds
        got = self.machine.evaluate(keys, F(t))
        self.assertTrue(_same(got, expected), (keys, t, got, expected))
        return True

    def test_curve_evaluator_random(self):
        rng = random.Random(4)
        eases = [i for i in range(27)] + [0xFFFFFFFF, 100]
        compared = 0
        for case in range(300):
            n = rng.randint(1, 9)
            times = [F(rng.random()) for _ in range(n)]
            if case % 3:
                times = sorted(times)
                times[0], times[-1] = F(0), F(1)
            if case % 7 == 0 and n > 1:
                times[1] = times[0]
            keys = tuple(efx.Key(time, F(rng.uniform(-10, 10)), rng.choice(eases)) for time in times)
            grid = [-0.25, 0.0, 1.0, 1.5, float(NAN)] + [rng.random() for _ in range(6)] + [float(k) for k in times]
            compared += sum(self._compare_curve(keys, t) for t in grid)
        self.assertGreater(compared, 2000)

    @unittest.skipUnless(_HAVE_EFFECTS, "Set SIFAC_TEST_EFFECT_PAC_DIR for the original curves.")
    def test_curve_evaluator_on_original_curves(self):
        rng = random.Random(330)
        compared = 0
        with efx.EffectPacs.open(_EFFECTS) as pacs:
            for effect_file in pacs.files():
                for node in effect_file.decode().nodes():
                    for curve in node.curves:
                        keys = curve.keys
                        grid = [0.5, rng.random()] + [(float(keys[k - 1].time) + float(keys[k].time)) / 2
                                                       for k in range(1, min(len(keys), 4))]
                        compared += sum(self._compare_curve(keys, t) for t in grid)
        self.assertGreater(compared, 20000)

    def test_range_roll_random(self):
        rng = random.Random(9)
        specials = [0.0, -0.0, float(NAN), math.inf, 1e-30, 3.0]
        for _ in range(3000):
            value = _range(rng.choice([rng.uniform(-500, 500)] * 3 + specials),
                           rng.choice([rng.uniform(-50, 50)] * 3 + specials), rng.randrange(8),
                           rng.uniform(-500, 500), rng.uniform(-500, 500), rng.getrandbits(32))
            self._compare_roll(value, rng.getrandbits(32))

    def test_distinct_nan_payloads(self):
        """Two different NaNs in one add or multiply: SSE returns the first operand's NaN."""
        rng = random.Random(12)
        nans = [easing.f32_from_bits(b) for b in (0x7FC00000, 0xFFC00000, 0x7FC12345, 0x7F800001, 0xFFA00002)]

        def value(lo, hi):
            return rng.choice(nans) if rng.random() < 0.5 else F(rng.uniform(lo, hi))

        curves = 0
        for _ in range(200):
            times = sorted(F(rng.random()) for _ in range(rng.randint(2, 5)))
            times[0], times[-1] = F(0), F(1)
            keys = tuple(efx.Key(t, value(-5, 5), rng.choice([0, 1, 4, 25])) for t in times)
            curves += sum(self._compare_curve(keys, t) for t in (rng.random(), rng.choice(nans), 0.5))
        self.assertGreater(curves, 500)
        for _ in range(1000):
            self._compare_roll(_range(value(-50, 50), value(-5, 5), rng.randrange(8), rng.uniform(-50, 0),
                                      rng.uniform(0, 50)), rng.getrandbits(32))

    @unittest.skipUnless(_HAVE_EFFECTS, "Set SIFAC_TEST_EFFECT_PAC_DIR for the original ranges.")
    def test_range_roll_on_original_ranges(self):
        compared = 0
        with efx.EffectPacs.open(_EFFECTS) as pacs:
            for effect_file in pacs.files():
                for node in effect_file.decode().nodes():
                    for value in node.fields.values():
                        if isinstance(value, efx.Range):
                            self._compare_roll(value, 0x12345 + compared)
                            compared += 1
        self.assertGreater(compared, 10000)

    def _compare_roll(self, value, seed):
        raw = (F(value.base).tobytes() + F(value.var).tobytes() + struct.pack("<II", value.raw_8, value.flags)
               + F(value.minimum).tobytes() + F(value.maximum).tobytes())
        lcg = efx.Lcg(seed)
        expected = efx.roll_range(value, lcg)
        got, state = self.machine.roll(raw, seed)
        self.assertTrue(_same(got, expected), (value, seed, got, expected))
        self.assertEqual(state, lcg.state)


if __name__ == "__main__":
    unittest.main()
