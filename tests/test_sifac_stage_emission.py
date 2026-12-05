"""Authored source records for stage emission and scoped score cue operations."""

from struct import pack, pack_into, unpack
import unittest

from webtools.core import sifac_stage_emission as emission


def _bml():
    data = bytearray(pack("<4sII16x", b"BML\0", 16, 0))
    data += pack("<4sIIQQ4B4x4B", b"MATE", 28, 0, 80, 0,
                 0, 64, 128, 192, 3, 5, 7, 11)
    data += pack("<4sII", b"DATA", 8, 0) + b"lamp\0\0\0\0"
    return bytes(data)


def _mad():
    material, shader, prop, names = 60, 156, 252, 316
    data = bytearray(names)
    data[:8] = b"mad\x00200\0"
    pack_into("<H", data, 10, 1)
    pack_into("<I", data, 24, material)
    pack_into("<HH", data, 42, 2, 2)
    pack_into("<II", data, 52, shader, prop)
    pack_into("<I", data, material + 4, names)
    pack_into("<HB", data, material + 0x24, 0, 2)
    pack_into("<Ih", data, shader + 4, names + 5, 0)
    pack_into("<h", data, shader + 16, -1)
    pack_into("<I", data, shader + 48 + 4, names + 12)
    pack_into("<h", data, shader + 48 + 16, 0)
    data[shader + 48 + 21] = 2
    pack_into("<I", data, prop, names + 18)
    pack_into("<4f", data, prop + 16, 3.5, .25, 2., .75)
    pack_into("<I", data, prop + 32, names + 33)
    pack_into("<4f", data, prop + 32 + 16, 42., 42., 42., 42.)
    return bytes(data + b"lamp\0vertex\0pixel\0gEmissionColor\0gEnvironmentColor\0")


def _palette():
    name = b"s_imageColorEmission\0"
    colors = [[1., 1., 1., 1.], [.25, .5, .75, .125]] + [[0., 0., 0., 0.]] * 21
    values = b"".join(pack("<4f", *row) for row in colors)
    data = bytearray(pack("<4sII", b"BLBN", 0, 0x40000))
    data += pack("<4sIIQQII", b"SYM\0", 24, 0x40000, 60, 440, 0, len(values))
    data += pack("<4sII", b"DATA", len(values), 0x40000) + values
    data += pack("<4sII", b"DATA", len(name), 0x40000) + name
    return bytes(data), colors


def _cue(event_id, start, mode, selector, group_id):
    return {"id": event_id, "start": start, "duration": 4.,
            "values": {"animationTake": "moving lamp", "repeat": True, "clipIn": 1.25},
            "stageSourceCue": {"kind": 1, "loopMode": 3, "unknownIds": [group_id, 0, -1],
                               "materialPalette": {"selectorMode": selector, "applyMode": mode}}}


class StageEmissionTests(unittest.TestCase):
    def test_keeps_packed_vertex_emission_modifier_and_hdr_shader_uniform_separate(self):
        self.assertEqual(emission.read_model_materials(_bml(), _mad()), {"lamp": {
            "vEmissionRgba8": [0, 64, 128, 192],
            "vEmissionRgba": list(unpack("<4f", pack("<4f", 0, 64 / 255, 128 / 255, 192 / 255))),
            "vModifierRgba8": [3, 5, 7, 11],
            "vModifierRgba": list(unpack("<4f", pack("<4f", 3 / 255, 5 / 255, 7 / 255, 11 / 255))),
            "gEmissionByShader": [{"shader": "pixel", "rgba": [3.5, .25, 2., .75]}],
            "gEnvironmentByShader": [{"shader": "pixel", "rgba": [42., 42., 42., 42.]}],
        }})

    def test_palette_preserves_source_width_order_and_floats(self):
        binary, colors = _palette()
        self.assertEqual(emission.parse_image_color_palette(binary), colors)
        with self.assertRaisesRegex(ValueError, "image color palette"):
            emission.parse_image_color_palette(binary[:-5])

    def test_score_events_keep_code_10_and_scope_packed_palette_to_bound_materials(self):
        direct = {"code": 10, "frames": [0., 30., 36.], "values": [[.125, 0., 4.], [3., -.5, 2.], [0., 1., 0.]],
                  "frameExtras": [[0, 0], [12, 2], [24, 0]]}
        modifier = {"code": 9, "frames": [0.], "values": [[1., 1., 1.]]}
        take = {"name": "moving lamp", "fps": 60, "endFrame": 60, "tracks": [
            {"material": "lamp", "channels": [direct, modifier]},
            {"material": "lamp other", "channels": [modifier]},
            {"material": "Lamp", "channels": [direct]},
        ]}
        materials = {"lamp": {}, "lamp other": {}, "elsewhere": {}}
        lanes = [{"events": [_cue("dynamic", 5., 2, 1, -1), _cue("neutral", 1., 0, 0, 0),
                             _cue("packed", 9., 1, 1, 0)]}]
        _, colors = _palette()
        program = emission.compile_program(materials, [take], lanes, palette=colors, controller_palette=[4, 1])
        self.assertEqual([row["id"] for row in program["events"]], ["neutral", "dynamic", "packed"])
        neutral, dynamic, packed = program["events"]
        self.assertEqual(neutral["multiplyEmission"], ["lamp"])
        self.assertEqual(neutral["replaceModifier"], [])
        self.assertEqual(dynamic["multiplyEmission"], ["lamp"])
        self.assertEqual(dynamic["replaceModifier"], ["lamp", "lamp other"])
        self.assertEqual(dynamic["paletteIndex"], 1)
        self.assertEqual(dynamic["paletteModifierRgba8"], [64, 128, 191, 32])
        self.assertEqual(dynamic["clipIn"], 1.25)
        self.assertEqual(packed["multiplyEmission"], [])
        self.assertEqual(packed["paletteIndex"], 4)
        self.assertEqual(list(program["takes"]["moving lamp"]["bindings"]), ["lamp", "lamp other"])
        self.assertEqual(program["takes"]["moving lamp"]["bindings"]["lamp"]["emissionRgb"], [direct])

        unresolved = emission.compile_program(materials, [take], lanes, palette=colors)["events"][1]
        self.assertEqual(unresolved["paletteControllerSlot"], 1)
        self.assertIsNone(unresolved["paletteIndex"])
        self.assertIsNone(unresolved["paletteModifierRgba8"])

    def test_rejects_malformed_model_and_shader_references(self):
        with self.assertRaisesRegex(ValueError, "BML material source"):
            emission.read_model_materials(b"BML\0")
        mad = bytearray(_mad())
        pack_into("<h", mad, 156 + 48 + 16, 1)
        with self.assertRaisesRegex(ValueError, "shader property range"):
            emission.read_model_materials(_bml(), bytes(mad))
