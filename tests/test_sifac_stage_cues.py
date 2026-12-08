"""Tests for SIFAC stage descriptors using authored binary records."""

from struct import pack_into
import unittest

from webtools.core.sifac_stage_cues import parse_gimmick_data


def _gimmicks():
    data = bytearray(304)
    data[:4] = b"BLBN"
    pack_into("<4sIIQQII", data, 12, b"SYM\0", 24, 0x40000, 64, 288, 0, 224)
    data.extend(b"fixture_effect\0fixture_move\0fixture_anchor\0unknown_kind\0")
    data[288:304] = b"s_gimmick_datas\0"

    pack_into("<Iiii", data, 64, 7, -1, 0, 13)
    pack_into("<QI", data, 64 + 0x18, 304, 2)
    pack_into("<Q", data, 64 + 0x28, 319)
    pack_into("<Qi", data, 64 + 0x38, 332, 6)
    pack_into("<I", data, 64 + 0x68, 3)

    pack_into("<Iiii", data, 176, 7, 4, 3, -1)
    pack_into("<QI", data, 176 + 0x18, 347, 200)
    pack_into("<i", data, 176 + 0x40, -1)
    return data


class StageCueTests(unittest.TestCase):
    def test_reads_names_and_keeps_unknown_values_and_duplicate_ids(self):
        self.assertEqual(parse_gimmick_data(bytes(_gimmicks())), [
            {"id": 7, "name": "fixture_effect", "kind": 2, "clip": "fixture_move",
             "attachment": "fixture_anchor", "index": 6, "loopMode": 3, "unknownIds": [-1, 0, 13],
             "laserPalette": {"selectorMode": 0, "applyMode": 0, "controllerSlot": 1}},
            {"id": 7, "name": "unknown_kind", "kind": 200, "clip": None, "attachment": None,
             "index": None, "loopMode": 0, "unknownIds": [4, 3, -1]},
        ])

    def test_reads_material_palette_modes_from_their_separate_bytes(self):
        data = _gimmicks()
        pack_into("<I", data, 64 + 0x20, 1)
        pack_into("<BBH", data, 64 + 0x30, 11, 2, 0x3456)
        self.assertEqual(parse_gimmick_data(bytes(data))[0]["materialPalette"],
                         {"selectorMode": 11, "applyMode": 2})

    def test_reads_laser_palette_modes_and_controller_slot(self):
        data = _gimmicks()
        pack_into("<i", data, 64 + 4, 0)
        pack_into("<BBH", data, 64 + 0x30, 1, 2, 0x3456)
        self.assertEqual(parse_gimmick_data(bytes(data))[0]["laserPalette"],
                         {"selectorMode": 1, "applyMode": 2, "controllerSlot": 0})

    def test_rejects_a_partial_table(self):
        data = _gimmicks()
        pack_into("<I", data, 44, 223)
        with self.assertRaisesRegex(ValueError, "Invalid .* table"):
            parse_gimmick_data(bytes(data))

    def test_rejects_an_out_of_range_string_pointer(self):
        data = _gimmicks()
        pack_into("<Q", data, 64 + 0x28, len(data))
        with self.assertRaisesRegex(ValueError, "string pointer"):
            parse_gimmick_data(bytes(data))

    def test_rejects_unknown_table_symbols(self):
        data = _gimmicks()
        data[288] = ord("x")
        with self.assertRaisesRegex(ValueError, "table is missing"):
            parse_gimmick_data(bytes(data))
