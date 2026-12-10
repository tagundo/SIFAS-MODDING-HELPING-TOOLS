"""MAD render words and shader program ranges, read as stored, and their decoded renderer state."""

import os
from pathlib import Path
from struct import pack, pack_into
import unittest

from webtools.core import sifac_stage_emission as emission
from webtools.core import sifac_stage_source as source


def _mad(rows, shaders=1):
    """rows: (name, flags, render_bits, descriptor bytes, first program, program count)."""
    material = 60
    shader = material + 0x60 * len(rows)
    names = shader + 0x30 * shaders
    data = bytearray(names)
    data[:8] = b"mad\x00200\0"
    pack_into("<H", data, 10, len(rows))
    pack_into("<I", data, 24, material)
    pack_into("<HHH", data, 40, 0, shaders, 0)
    pack_into("<III", data, 48, 0, shader, 0)
    text = bytearray()
    for index, (name, flags, render_bits, descriptor, first, count) in enumerate(rows):
        row = material + index * 0x60
        pack_into("<I", data, row + 4, names + len(text))
        pack_into("<II", data, row + 8, flags, render_bits)
        pack_into("<I", data, row + 0x10, render_bits ^ 0x17)
        data[row + 0x1c:row + 0x20] = bytes(descriptor)
        pack_into("<HB", data, row + 0x24, first, count)
        text += name.encode() + b"\0"
    for index in range(shaders):
        pack_into("<I", data, shader + 0x30 * index + 4, names + len(text))
        text += b"pixel\0"
    return bytes(data + text)


def _bmarc(*members):
    data = bytearray(56 + 4 * len(members))
    data[:12] = b"BMAR104\0ARC\0"
    pack_into("<I", data, 16, len(members))
    for index, member in enumerate(members):
        position = len(data)
        pack_into("<I", data, 56 + 4 * index, position - 8)
        data += pack("<IHB", len(member), 8, 0) + bytes(1) + member
        data += bytes(-len(data) % 4)
    return bytes(data)


ROWS = [("lamp_mt", 0, 0xe1, (128, 1, 127, 6), 0, 1),
        ("ray_mt", 3, 0xf5, (128, 2, 127, 6), 0xFFFF, 0),
        ("floor_mt", 32, 0xa1, (136, 1, 127, 6), 0, 1)]


class MadRenderStateTests(unittest.TestCase):
    def test_reports_stored_words_descriptor_bytes_and_program_count(self):
        states = emission.read_mad_render_states(_mad(ROWS))
        self.assertEqual(list(states), ["lamp_mt", "ray_mt", "floor_mt"])
        self.assertEqual(states["ray_mt"], {"index": 1, "programs": 0, "flags": 3, "renderBits": 0xf5,
                                            "renderValues": 0xf5 ^ 0x17, "group": 0,
                                            "descriptor": [128, 2, 127, 6], "priority": 128, "blendPreset": 2})
        self.assertEqual(states["lamp_mt"]["programs"], 1)
        self.assertEqual((states["floor_mt"]["priority"], states["floor_mt"]["blendPreset"]), (136, 1))

    def test_material_colors_reader_is_unchanged_by_render_rows(self):
        self.assertEqual(emission._read_mad_materials(_mad(ROWS)), {"lamp_mt": {}, "ray_mt": {}, "floor_mt": {}})

    def test_rejects_malformed_tables(self):
        good = _mad(ROWS)
        for data in (b"mad\x00199\0" + good[8:], good[:60], _mad([("a", 0, 0, (0, 0, 0, 0), 0, 2)]),
                     _mad([("a", 0, 0, (0, 0, 0, 0), 0, 1), ("a", 0, 0, (0, 0, 0, 0), 0, 1)])):
            with self.assertRaises(ValueError):
                emission.read_mad_render_states(data)
        truncated = bytearray(good)
        pack_into("<H", truncated, 10, 400)
        with self.assertRaisesRegex(ValueError, "table bounds"):
            emission.read_mad_render_states(bytes(truncated))


def row(flags, bits, values, descriptor=(128, 1, 127, 6), programs=2, group=0):
    return {"flags": flags, "renderBits": bits, "renderValues": values, "descriptor": list(descriptor),
            "programs": programs, "group": group}


class DecodeRenderStateTests(unittest.TestCase):
    """The renderer's fixed-function state of a MAD row (R18 D1 DECISIONS section 1.3 and section 5)."""

    def test_blend_table_has_fourteen_rows_and_row_one_disables_blending(self):
        self.assertEqual(len(emission.MAD_BLEND_PRESETS), 14)
        self.assertEqual([row[6] for row in emission.MAD_BLEND_PRESETS], [True] + [False] + [True] * 12)
        self.assertEqual(emission.MAD_BLEND_PRESETS[9], emission.MAD_BLEND_PRESETS[0])
        names = [emission.decode_mad_render_state(row(2, 0, 0, (128, preset, 127, 6)))["blend"]
                 for preset in range(14)]
        self.assertEqual(names[0], {"enabled": True, "colour": ["add", "srcAlpha", "oneMinusSrcAlpha"],
                                    "alpha": ["add", "oneMinusDstAlpha", "one"]})
        self.assertEqual(names[1], {"enabled": False, "colour": ["add", "one", "zero"], "alpha": ["add", "one", "zero"]})
        self.assertEqual(names[2]["colour"], ["add", "srcAlpha", "one"])
        self.assertEqual(names[3]["colour"], ["reverseSubtract", "srcAlpha", "one"])
        self.assertEqual(names[4]["colour"], ["add", "dstColor", "zero"])
        self.assertEqual(names[10], {"enabled": True, "colour": ["add", "one", "one"], "alpha": ["add", "one", "one"]})
        self.assertEqual(names[11]["colour"], ["add", "oneMinusDstColor", "one"])
        self.assertEqual(names[13], {"enabled": True, "colour": ["add", "one", "zero"],
                                     "alpha": ["add", "oneMinusDstAlpha", "one"]})
        self.assertIsNone(emission.decode_mad_render_state(row(2, 0, 0, (128, 14, 127, 6)))["blend"])

    def test_preset_only_with_flag_two(self):
        self.assertEqual(emission.decode_mad_render_state(row(0, 0xe1, 0xf6, (128, 2, 127, 6)))["blendPreset"], 1)
        state = emission.decode_mad_render_state(row(2, 0xf1, 0xe6, (128, 0, 127, 6)))
        self.assertEqual((state["blendPreset"], state["renderFlags"], state["lit"]), (0, 0x58, False))
        state = emission.decode_mad_render_state(row(3, 0xf5, 0xe2, (128, 2, 127, 6), programs=0, group=2))
        self.assertEqual((state["list"], state["programLess"], state["blendPreset"], state["renderFlags"],
                          state["depthTest"], state["depthWrite"], state["alphaToMask"]),
                         (2, True, 2, 0x48, True, False, False))

    def test_alpha_test_priority_list_and_shadow_receive(self):
        state = emission.decode_mad_render_state(row(1, 0xf9, 0xee, programs=0))
        self.assertEqual((state["list"], state["renderFlags"], state["alphaTest"], state["alphaToMask"],
                          state["blendPreset"], state["shadowReceive"]),
                         (1, 0x38, {"enabled": True, "compare": 6, "reference": 127}, True, 1, False))
        # Compare/reference come from w7 bytes 3/2 only with w2 & 0x0c.
        self.assertEqual(emission.decode_mad_render_state(row(4, 8, 8, (128, 1, 200, 3)))["alphaTest"],
                         {"enabled": True, "compare": 3, "reference": 200})
        self.assertEqual(emission.decode_mad_render_state(row(0, 8, 8, (128, 1, 200, 3)))["alphaTest"],
                         {"enabled": True, "compare": 6, "reference": 127})
        self.assertFalse(emission.decode_mad_render_state(row(0, 0, 8))["alphaTest"]["enabled"])
        # Priority only with w2 & 0x20; the group byte only with w2 & 0x01 and values 2 or 3.
        self.assertEqual(emission.decode_mad_render_state(row(0x20, 0xa1, 0xb6, (134, 1, 127, 6)))["priority"], 134)
        self.assertEqual(emission.decode_mad_render_state(row(0, 0xa1, 0xb6, (134, 1, 127, 6)))["priority"], 128)
        self.assertEqual(emission.decode_mad_render_state(row(0, 0, 0, group=2))["list"], 1)
        self.assertEqual(emission.decode_mad_render_state(row(1, 0, 0, group=3))["list"], 3)
        self.assertEqual(emission.decode_mad_render_state(row(1, 0, 0, group=1))["list"], 1)
        self.assertIsNone(emission.decode_mad_render_state(row(0, 0xa1, 0xb6))["shadowReceive"])
        self.assertTrue(emission.decode_mad_render_state(row(0, 0x40, 0))["shadowReceive"])
        self.assertEqual(emission.decode_mad_render_state(row(0x621, 0, 0))["undecodedFlags"], 0x600)
        # No w3 bit: the model default 0x1a (lit, depth test and write, no fog).
        state = emission.decode_mad_render_state(row(0, 0, 0xff))
        self.assertEqual((state["renderFlags"], state["fog"], state["lit"], state["depthTest"], state["depthWrite"]),
                         (0x1a, False, True, True, True))


class ModelMemberTests(unittest.TestCase):
    def test_returns_the_single_tagged_member(self):
        mad = _mad(ROWS)
        archive = _bmarc(b"BML\0" + bytes(28), mad, b"ANHD" + bytes(8))
        self.assertEqual(source._bmarc_member(archive, None, b"mad\0"), mad)
        self.assertIsNone(source._bmarc_member(_bmarc(b"BML\0" + bytes(28)), None, b"mad\0"))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            source._bmarc_member(_bmarc(mad, mad), None, b"mad\0")
        with self.assertRaisesRegex(ValueError, "archive"):
            source._bmarc_member(archive[4:], None, b"mad\0")


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
# st011 MAD be06346c: (list, preset, render flags, alpha test enabled, priority).
ST011_STATES = {
    'akanuno_mt': (1, 1, 0x1a, 0, 128),
    'candle_mt': (1, 0, 0x58, 0, 128),
    'candleflare_mt': (2, 2, 0x48, 0, 128),
    'dairiseki_mt': (1, 1, 0x1a, 0, 136),
    'door_mt': (1, 1, 0x1a, 0, 128),
    'flag_mt': (1, 1, 0x1a, 0, 128),
    'godray01_mt': (2, 2, 0x48, 0, 128),
    'gold_mt': (1, 1, 0x1a, 0, 128),
    'hashira_mt': (1, 1, 0x1a, 0, 135),
    'kabe_mt': (1, 1, 0x1a, 0, 136),
    'kabedark_mt': (1, 1, 0x1a, 0, 128),
    'kabelight_mt': (1, 1, 0x1a, 0, 128),
    'kaidan_mark_mt': (1, 1, 0x3a, 1, 128),
    'kaidan_mt': (1, 1, 0x1a, 0, 132),
    'saku_A_mt': (1, 1, 0x1a, 0, 128),
    'saku_mt': (1, 1, 0x1a, 0, 128),
    'sakudark_mt': (1, 1, 0x1a, 0, 128),
    'shadow_mt': (1, 1, 0x38, 1, 128),
    'sky_mt': (1, 1, 0x18, 0, 128),
    'sofaset': (1, 1, 0x1a, 0, 128),
    'stendgrass_ray_mt': (2, 2, 0x48, 0, 128),
    'stndgrass_mt': (1, 1, 0x3a, 1, 128),
    'syanderia_mt': (1, 1, 0x1a, 0, 128),
    'yuka_center_ao': (1, 1, 0x1a, 0, 132),
    'yuka_line_mt': (1, 1, 0x1a, 0, 128),
    'yuka_mark_mt': (1, 1, 0x3a, 1, 128),
    'yuka_side_aka': (1, 1, 0x1a, 0, 134),
}


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceStageRenderStateTests(unittest.TestCase):
    def program_less(self, name):
        states = source.read_material_render_states(Path(_PACS) / name)
        return {material: state["blendPreset"] for material, state in states.items() if not state["programs"]}

    def test_st011_decoded_states(self):
        """(list, preset, render flags, alpha test, priority) for every st011 row (D1 decisions/mat_state.json)."""
        states = source.read_material_render_states(Path(_PACS) / "st011.pac")
        decoded = {name: emission.decode_mad_render_state(state) for name, state in states.items()}
        self.assertEqual({name: (row["list"], row["blendPreset"], row["renderFlags"], int(row["alphaTest"]["enabled"]),
                                 row["priority"]) for name, row in decoded.items()}, ST011_STATES)
        self.assertTrue(all((row["alphaTest"]["compare"], row["alphaTest"]["reference"]) == (6, 127)
                            and not row["undecodedFlags"] and not row["fog"] for row in decoded.values()))
        self.assertEqual(sorted(name for name, row in decoded.items() if row["programLess"]),
                         ["candleflare_mt", "godray01_mt", "shadow_mt", "stendgrass_ray_mt"])

    def test_program_less_materials_and_presets(self):
        self.assertEqual(self.program_less("st011.pac"), {"candleflare_mt": 2, "godray01_mt": 2, "shadow_mt": 1,
                                                          "stendgrass_ray_mt": 2})
        self.assertEqual(self.program_less("st013.pac"), {})
        self.assertEqual(self.program_less("st001.pac"), {"mon_dotmask_mt": 3})
        self.assertEqual(self.program_less("st004.pac"), {"mon_dotmask_mt": 3})
        self.assertEqual(self.program_less("st019.pac"), {"tree_1": 1, "tree_2": 1, "tree_4": 1})


if __name__ == "__main__":
    unittest.main()
