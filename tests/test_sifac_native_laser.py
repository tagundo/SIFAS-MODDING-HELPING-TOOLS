"""Authored inputs for native SIFAC ray topology, texture and stage cues."""

from copy import deepcopy
import hashlib
import math
import struct
import unittest

from test_sifac_stage_cues import _gimmicks
from test_sifac_stage_lighting import _blbn
from test_sifac_stage_program import _timeline
from webtools.core import sifac_native_laser as laser, sifac_stage_source


def _pac(name, tag, content):
    data = bytearray(136)
    struct.pack_into("<4sHHI", data, 0, b"ARC\0", 0x100, 1, 1)
    struct.pack_into("<I", data, 48, 128)
    struct.pack_into("<4s", data, 64, tag)
    struct.pack_into("<H", data, 78, len(name) + 1)
    data[84:84 + len(name)] = name
    struct.pack_into("<II", data, 128, len(content), 8)
    return bytes(data) + content


def _btx():
    data = bytearray(64)
    struct.pack_into("<4sIHH", data, 0, b"btx\0", 0x102, 2, 2)
    struct.pack_into("<IIII", data, 24, 64, 255, 16, 48)
    data[48:58] = b"laserbeam1"
    return bytes(data) + bytes((3, 2, 1, 4, 7, 6, 5, 8, 11, 10, 9, 12, 15, 14, 13, 16))


def _sources():
    gimmicks = _gimmicks()
    struct.pack_into("<i", gimmicks, 64 + 12, -1)
    struct.pack_into("<i", gimmicks, 64 + 0x40, 0)
    record = struct.pack("<ffIfffIIIfIIfffffffff", 10, 1, 4, 20, .125, .25, 5,
                         0xAF9B9BFF, 0x65000000, 50, 0, 0, .5, 0, 0, 90, 0, 0, 360, 0, 1)
    lsb, _ = _blbn({"s_laser_datas": record})
    timeline = _timeline([[(0, 600, 0), (120, 0, 0)], [(0, 600, 3)]])
    rig = {"nodes": [{"name": "Stage"}, {"name": "LaserBox", "parent": 0},
                     {"name": "fixture_anchor", "parent": 1}]}
    return timeline, bytes(gimmicks), bytes(lsb), rig


class NativeLaserTests(unittest.TestCase):
    def test_crossed_grid_uses_native_triangles_uv_and_interpolated_widths(self):
        ray = laser.ray_mesh((4, 8, 20), near_width=1, far_width=3, near_color=[91, 33, 17, 220],
                             far_alpha=100, midpoint=.25)
        self.assertEqual(ray["positions"], [
            [0, 0, 0], [0, 1, 0], [0, -1, 0], [1, 2, 5], [1, 3.5, 5], [1, .5, 5],
            [4, 8, 20], [4, 11, 20], [4, 5, 20], [0, 0, 0], [1, 0, 0], [-1, 0, 0],
            [1, 2, 5], [2.5, 2, 5], [-.5, 2, 5], [4, 8, 20], [7, 8, 20], [1, 8, 20],
        ])
        self.assertEqual(ray["uv0"], [[u, v] for v in (0, .25, 1) for u in (.5, 0, 1)] * 2)
        self.assertEqual(ray["colors"], [[91, 33, 17, alpha] for alpha in (220, 220, 220, 190, 190, 190,
                                                                        100, 100, 100)] * 2)
        first = [1, 0, 4, 4, 0, 3, 3, 0, 5, 5, 0, 2, 4, 3, 7, 7, 3, 6, 6, 3, 8, 8, 3, 5]
        self.assertEqual(ray["indices"], first + [index + 9 for index in first])

    def test_original_schedule_resolves_rig_paths_and_source_blink_phase(self):
        schedule = laser.compile_schedule(*_sources(), audio_lead=2400, tempos=[(0, 300000)], duration=10)
        emitter, = schedule["emitters"]
        first, second = emitter["spans"]
        self.assertEqual(emitter["path"], "Stage/LaserBox/fixture_anchor")
        self.assertEqual((schedule["fps"], emitter["preset"]), (60, 0))
        self.assertEqual(first, {"start": 0, "end": 4.4, "phase": 0})
        self.assertEqual(second["phase"], 4.4)
        self.assertAlmostEqual(second["end"], 4.434)
        self.assertEqual(laser.emitter_tick(emitter, 4.4), 264)
        self.assertIsNone(laser.emitter_tick(emitter, 4.5))
        preset = schedule["presets"][0]
        self.assertEqual((preset["color"], preset["farAlpha"], preset["midpoint"]), ([255, 155, 155, 175], 101, .5))
        visible = laser.sample_preset(preset, 4)
        self.assertEqual(len(visible), 4)
        self.assertEqual(laser.sample_preset(preset, 5), [])
        self.assertEqual(len(laser.sample_preset(preset, 10)), 4)
        first_tip = visible[0]["positions"][6]
        self.assertAlmostEqual(math.sqrt(sum(lane ** 2 for lane in first_tip)), 50)
        self.assertAlmostEqual(math.degrees(math.atan2(first_tip[1], first_tip[0])), 139)

    def test_source_palette_resolves_each_controller_slot_and_both_endpoint_alphas(self):
        timeline, gimmicks, lsb, rig = _sources()
        gimmicks = bytearray(gimmicks)
        struct.pack_into("<BB", gimmicks, 64 + 0x30, 1, 2)
        struct.pack_into("<iii", gimmicks, 176 + 4, 0, 0, -1)
        struct.pack_into("<I", gimmicks, 176 + 0x20, 2)
        struct.pack_into("<BB", gimmicks, 176 + 0x30, 1, 2)
        struct.pack_into("<Qi", gimmicks, 176 + 0x38, 319, 0)
        rig["nodes"].append({"name": "fixture_move", "parent": 1})
        neutral, selected = (255, 255, 255, 255), (230, 0, 0, 111)
        palette, _ = _blbn({"s_imageColorLaserbeam": bytes(neutral + (0, 0, 0, 0) * 5 + selected) + bytes(64)})
        sources = (timeline, bytes(gimmicks), lsb, rig)
        options = {"audio_lead": 2400, "tempos": [(0, 300000)], "duration": 10}

        authored = laser.compile_schedule(*sources, **options)
        compiled = laser.compile_schedule(*sources, **options, character_params=bytes(palette),
                                          controller_palette=(6, -1))
        neutral_emitter, selected_emitter = compiled["emitters"]
        self.assertEqual([row["sourcePreset"] for row in compiled["emitters"]], [0, 0])
        self.assertEqual([row["sourcePaletteIndex"] for row in compiled["emitters"]], [0, 6])
        for emitter, baseline, rgba in zip(compiled["emitters"], authored["emitters"], (neutral, selected), strict=True):
            self.assertEqual(emitter["path"], baseline["path"])
            self.assertEqual(emitter["spans"], baseline["spans"])
            preset = compiled["presets"][emitter["preset"]]
            self.assertEqual((preset["color"], preset["farAlpha"]), (list(rgba), rgba[3]))
            sample = laser.sample_preset(preset, 4)[0]
            original = laser.sample_preset(authored["presets"][baseline["preset"]], 4)[0]
            self.assertEqual(sample["positions"], original["positions"])
            self.assertEqual(sample["indices"], original["indices"])
            self.assertEqual(sample["uv0"], original["uv0"])
            self.assertEqual(sample["colors"], [list(rgba)] * 18)
        self.assertNotEqual(neutral_emitter["preset"], selected_emitter["preset"])

    def test_rejects_incomplete_or_unverified_source_palette_input(self):
        valid, _ = _blbn({"s_imageColorLaserbeam": bytes(23 * 4)})
        invalid, _ = _blbn({"s_imageColorLaserbeam": bytes(22 * 4)})
        options = {"audio_lead": 2400, "tempos": [(0, 300000)], "duration": 10}
        with self.assertRaisesRegex(ValueError, "two laser palette indices"):
            laser.compile_schedule(*_sources(), **options, character_params=bytes(valid))
        with self.assertRaisesRegex(ValueError, "verified source palette selector"):
            laser.compile_schedule(*_sources(), **options, character_params=bytes(valid), controller_palette=(0, 0))
        timeline, gimmicks, lsb, rig = _sources()
        gimmicks = bytearray(gimmicks)
        struct.pack_into("<BB", gimmicks, 64 + 0x30, 1, 3)
        with self.assertRaisesRegex(ValueError, "verified source palette selector and apply mode"):
            laser.compile_schedule(timeline, bytes(gimmicks), lsb, rig, **options,
                                   character_params=bytes(valid), controller_palette=(0, 0))
        with self.assertRaisesRegex(ValueError, "Invalid SIFAC character laser color palette"):
            laser.parse_laser_color_palette(bytes(invalid))

    def test_rejects_ambiguous_emitter_or_nonstandard_lsb(self):
        timeline, gimmicks, lsb, rig = _sources()
        repeated = deepcopy(rig)
        repeated["nodes"].append({"name": "fixture_anchor", "parent": 0})
        options = {"audio_lead": 2400, "tempos": [(0, 300000)], "duration": 10}
        with self.assertRaisesRegex(ValueError, "one laser emitter"):
            laser.compile_schedule(timeline, gimmicks, lsb, repeated, **options)
        invalid, _ = _blbn({"s_laser_datas": bytes(84)})
        with self.assertRaisesRegex(ValueError, "unsupported laser preset"):
            laser.compile_schedule(timeline, gimmicks, bytes(invalid), rig, **options)

    def test_reads_exact_btx_rgba_from_nested_common_texture_pac(self):
        try:
            sifac_stage_source.decoder_modules()
        except ValueError as error:
            self.skipTest(str(error))
        raw = _btx()
        inner = _pac(b"laserbeam1", b"tex\0", raw)
        outer = _pac(b"common_tex", b"texs", inner)
        result = laser.read_texture(outer)
        self.assertEqual((result["name"], result["width"], result["height"]), ("laserbeam1", 2, 2))
        self.assertEqual(result["rgba"], bytes(range(1, 17)))
        self.assertEqual(result["sourceSha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["rgbaSha256"], hashlib.sha256(bytes(range(1, 17))).hexdigest())
        with self.assertRaisesRegex(ValueError, "incomplete pixels"):
            laser.read_texture(_pac(b"laserbeam1", b"tex\0", raw[:-1]))


if __name__ == "__main__":
    unittest.main()
