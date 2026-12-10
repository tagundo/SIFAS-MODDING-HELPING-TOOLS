"""MAD render words and shader program ranges, read as stored (program-less blend presets)."""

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


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceStageRenderStateTests(unittest.TestCase):
    def program_less(self, name):
        states = source.read_material_render_states(Path(_PACS) / name)
        return {material: state["blendPreset"] for material, state in states.items() if not state["programs"]}

    def test_program_less_materials_and_presets(self):
        self.assertEqual(self.program_less("st011.pac"), {"candleflare_mt": 2, "godray01_mt": 2, "shadow_mt": 1,
                                                          "stendgrass_ray_mt": 2})
        self.assertEqual(self.program_less("st013.pac"), {})
        self.assertEqual(self.program_less("st001.pac"), {"mon_dotmask_mt": 3})
        self.assertEqual(self.program_less("st004.pac"), {"mon_dotmask_mt": 3})
        self.assertEqual(self.program_less("st019.pac"), {"tree_1": 1, "tree_2": 1, "tree_4": 1})


if __name__ == "__main__":
    unittest.main()
