"""Tests for SIFAC stage descriptors using authored binary records."""

import os
from pathlib import Path
from struct import pack_into
import unittest

from webtools.core import sifac_stage_cues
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


class LoopModeLowByteTests(unittest.TestCase):
    """LOOP_MODE_RULE: the engine keeps the low byte of the u32 at +0x68 when < 4, otherwise 0 (0x22de64..0x22de72)."""

    def test_the_engine_reads_the_low_byte_and_keeps_the_raw_value_when_it_differs(self):
        for raw, mode in ((0, 0), (1, 1), (2, 2), (3, 3), (4, 0), (0xFF, 0), (256, 0), (257, 1), (258, 2),
                          (259, 3), (0x104, 0), (768, 0), (65539, 3), (65793, 1)):
            with self.subTest(raw=raw):
                data = _gimmicks()
                pack_into("<I", data, 64 + 0x68, raw)
                row = parse_gimmick_data(bytes(data))[0]
                self.assertEqual(row["loopMode"], mode)
                self.assertEqual(sifac_stage_cues.engine_loop_mode(raw), mode)
                if raw == mode:
                    self.assertNotIn("loopModeRaw", row)
                else:
                    self.assertEqual(row["loopModeRaw"], raw)
        # A record whose raw value is already the engine value keeps the previous output exactly.
        self.assertNotIn("loopModeRaw", parse_gimmick_data(bytes(_gimmicks()))[0])


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalLoopModeTests(unittest.TestCase):
    def test_st019_street_lamp_and_sakura_default_use_the_low_byte(self):
        from webtools.core import sifac_stage_source
        rows = {row["name"]: row for row in sifac_stage_source.read_cues(Path(_PACS) / "st019.pac",
                                                                        expected_sha256=None)}
        self.assertEqual({name: (rows[name]["loopMode"], rows[name]["loopModeRaw"])
                          for name in ("Street_lamp", "sakura_default")},
                         {"Street_lamp": (0, 256), "sakura_default": (1, 257)})

    def test_185_of_768_records_carry_a_high_byte(self):
        from webtools.core import sifac_stage_source
        raw = total = 0
        for path in sorted(Path(_PACS).glob("st*.pac")):
            for row in sifac_stage_source.read_cues(path, expected_sha256=None):
                total += 1
                raw += "loopModeRaw" in row
                self.assertIn(row["loopMode"], (0, 1, 2, 3))
        self.assertEqual((raw, total), (185, 768))

    def test_st019_sakura_default_now_reaches_the_constant_take_sampler_and_is_refused(self):
        """Known consequence of LOOP_MODE_RULE on the default path: sakura_default (raw 257 -> 1) now gets its take
        019_move_wood_all_002, whose transform keys vary over time, so build_motion_curves refuses it instead of
        returning no curve (raw 257 matched no loop mode before). A caller routes such takes to a time-varying
        sampler (Elichika stage_scene_takes). Street_lamp (raw 256 -> 0) gets a constant take and compiles."""
        from tests.test_sifac_stage_engine_rate import _timeline
        from webtools.core import sifac_native_stage, sifac_stage_program, sifac_stage_source
        stage = sifac_stage_source.load_native(Path(_PACS) / "st019.pac")
        stage = {**stage, "sourceSpotlightRotations": {}}
        takes = {take.name for take in stage["motionTakes"]} | {take["name"] for take in stage["materialTakes"]}
        lanes = {}
        for name in ("Street_lamp", "sakura_default"):
            cues = [cue for cue in stage["sourceCues"] if cue["name"] == name]
            lanes[name] = sifac_stage_program.compile_cues(
                _timeline([[(60, 120, cues[0]["unknownIds"][1])]]), cues, audio_lead=0, tempos=[(0, 600000)],
                source_id="fixture", duration=10, take_names=takes,
                motion_entries=sifac_stage_source.read_motion_entries(Path(_PACS) / "st019.pac"))
        self.assertEqual({name: [row["values"].get("animationTake") for lane in rows for row in lane["events"]]
                          for name, rows in lanes.items()},
                         {"Street_lamp": ["019_move_lamppost_001"], "sakura_default": ["019_move_wood_all_002"]})
        self.assertEqual(sifac_native_stage.build_motion_curves(stage, lanes["Street_lamp"], 10), [])
        with self.assertRaisesRegex(ValueError, "'019_move_wood_all_002' needs time-varying transform sampling"):
            sifac_native_stage.build_motion_curves(stage, lanes["sakura_default"], 10)
