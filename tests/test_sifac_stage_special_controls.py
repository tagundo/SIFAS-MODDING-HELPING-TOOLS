"""Synthetic source cues and BTL events for stage spotlight and monitor controls."""

from collections import Counter
import os
from pathlib import Path
import re
from struct import pack, pack_into
import unittest
import zipfile

from tests.test_sifac_stage_cues import _gimmicks
from webtools.core import sifac_stage_cues, sifac_stage_source, sifac_stage_special_controls as controls


def _spotlight():
    raw = _gimmicks()
    pack_into("<I", raw, 64 + 0x20, 3)
    pack_into("<3f4BI", raw, 64 + 0x44, 22., 35., .75, 128, 0, 1, 2, 0xFFFFFFFF)
    return sifac_stage_cues.parse_gimmick_data(raw)[0]


def _monitor_timeline(events, opcode=114):
    track = pack("<4I", 4, 1, len(events), 0)
    references = b"".join(pack("<2I", 1, index * 20) for index in range(len(events)))
    commands = b"".join(pack("<IIHHIHh", frame, 4, opcode, 4, 0, condition, selector)
                        for frame, condition, selector in events)
    return pack("<4s5I", b"BTL\0", 1, len(events), len(events), 0, 0) + track + references + commands


class StageSpecialControlTests(unittest.TestCase):
    def test_spotlight_uses_selector_distance_angle_and_byte_alpha(self):
        self.assertEqual(_spotlight()["spotlight"],
                         {"fallbackDistance": 22., "angleDegrees": 35., "projectionValue": .75,
                          "baseColorRgba8": [255, 255, 255, 128], "projectionFlag": 0,
                          "rendererMode": 0, "alternateTargetSelector": 2, "additionalWord": 0xFFFFFFFF})

    def test_spotlight_prefix_matches_anchors_and_native_material_suffix(self):
        effect = _spotlight()
        effect["attachment"] = "fixture_spotlight_gimmick_1"
        nodes = ["fixture_spotlight_gimmick_10", "unrelated_spotlight_gimmick_12", "fixture_spotlight_gimmick_11"]
        matches = controls.spotlight_bindings(effect, nodes, ["spotlight_gimmick_11"])
        self.assertEqual(matches, [{"anchor": "fixture_spotlight_gimmick_10", "material": None},
                                   {"anchor": "fixture_spotlight_gimmick_11", "material": "spotlight_gimmick_11"}])

    def test_spotlight_reactivation_keeps_source_clip_phase_and_model_binding(self):
        effect = _spotlight()
        events = [{"id": "a", "start": 10., "duration": 5., "stageSourceCue": effect,
                   "values": {"sourceCueOrder": [1, 0]}},
                  {"id": "b", "start": 17., "duration": 4., "stageSourceCue": effect,
                   "values": {"sourceCueOrder": [2, 0]}}]
        payload = controls.compile_spotlight_cues([{"events": events}], ["fixture_anchor_1"], [], ["fixture_move"])
        self.assertEqual([(row["start"], row["clipIn"], row["motion"]) for row in payload],
                         [(10., 0., "fixture_move"), (17., 5., "fixture_move")])
        self.assertEqual(payload[1]["bindings"], [{"anchor": "fixture_anchor_1", "material": None}])

    def test_monitor_keeps_game_state_condition_and_maps_native_selectors(self):
        raw = _monitor_timeline([(0, 0, 3), (60, 0, 0), (120, 1, 1), (180, 0, 2), (240, 0, 9), (300, 0, -1),
                                 (360, 2, 2), (420, 4, 2)])
        rows = controls.read_monitor_commands(raw)
        self.assertEqual([row["mode"] for row in rows],
                         ["logo", "original", "rendererTexture", "movie", "logo", None, "movie", "movie"])
        self.assertEqual([row["selector"] for row in rows], [3, 0, 1, 2, 9, -1, 2, 2])
        self.assertEqual([rows[0]["logoIndex"], rows[4]["logoIndex"]], [0, 6])
        self.assertEqual([row["condition"] for row in rows],
                         ["normal", "normal", "state4", "normal", "normal", "normal", "state4", "state4"])
        self.assertEqual([row["appliesInNormalPlay"] for row in rows], [True, True, False, True, True, True, False, False])
        self.assertEqual([rows[6]["conditionValue"], rows[7]["conditionValue"]], [2, 4])
        self.assertNotIn("enabled", rows[0])

    def test_brightness_command_clamps_only_the_fade(self):
        # Opcode 115 payload is u32 100 in the songs; the game reads the low signed word.
        events = [(0, 100, 0), (30, 1, 0), (60, 50, 0), (90, 0, 0), (120, 0xFFFF, 0)]
        rows = controls.read_monitor_commands(_monitor_timeline(events, opcode=115))
        self.assertEqual([row["value"] for row in rows], [100, 1, 50, 0, -1])
        self.assertEqual([row["brightness"] for row in rows], [1.0, 0.0, 49 / 99, 0.0, 0.0])
        self.assertEqual({(row["condition"], row["conditionValue"], row["sourceOpcode"]) for row in rows},
                         {("brightness", 2, 115)})
        self.assertEqual([row["appliesAtOnce"] for row in rows], [True, False, False, False, False])
        self.assertEqual((rows[1]["startFrame"], rows[1]["lengthFrames"]), (30, 4))
        self.assertEqual((rows[1]["startSeconds"], rows[1]["lengthSeconds"]), (0.5, 4 / 60))
        self.assertEqual([row["fadeBrightness"] for row in rows], [1.0, 0.0, 49 / 99, 0.0, 0.0])
        # The at-once path (start 0, eboot 0xbddbd) stores (value - 1) / 99 without clamping.
        at_once = controls.read_monitor_commands(_monitor_timeline([(0, 0xFFFF, 0), (0, 200, 0)], opcode=115))
        self.assertEqual([row["brightness"] for row in at_once], [-2 / 99, 199 / 99])
        self.assertEqual([row["fadeBrightness"] for row in at_once], [0.0, 1.0])
        mixed = controls.read_monitor_commands(_monitor_timeline([(0, 0, 2)]))
        self.assertNotIn("brightness", mixed[0])
        self.assertEqual(mixed[0]["mode"], "movie")

    def test_invalid_spotlight_float_and_truncated_monitor_payload_are_rejected(self):
        raw = _gimmicks()
        pack_into("<I", raw, 64 + 0x20, 3)
        pack_into("<f", raw, 64 + 0x48, float("nan"))
        with self.assertRaisesRegex(ValueError, "spotlight parameters"):
            sifac_stage_cues.parse_gimmick_data(raw)
        monitor = bytearray(_monitor_timeline([(0, 1, 2)]))
        pack_into("<H", monitor, 24 + 16 + 8 + 10, 3)
        with self.assertRaisesRegex(ValueError, "monitor command payload"):
            controls.read_monitor_commands(bytes(monitor))
        pack_into("<H", monitor, 24 + 16 + 8 + 8, 115)
        with self.assertRaisesRegex(ValueError, "brightness payload"):
            controls.read_monitor_commands(bytes(monitor))


_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")


@unittest.skipUnless(_SONGS and Path(_SONGS).is_file(),
                     "Set SIFAC_TEST_SONG_ZIP to the song pack zip and SIFAC_TOOLS_DIR to the decoders.")
class OriginalSongBrightnessTests(unittest.TestCase):
    def test_all_stage_timelines_brightness_commands(self):
        native = sifac_stage_source.decoder_modules()[0]
        found, songs = Counter(), 0
        with zipfile.ZipFile(_SONGS) as archive:
            for name in archive.namelist():
                match = re.fullmatch(r"live/(\d{4})/\1\.pac", name)
                if match is None:
                    continue
                live = sifac_stage_source._arc(archive.read(name), native)
                timeline = sifac_stage_source._arc(live["timeline.pac"], native)
                raw = timeline.get(f"scene_stage_{match.group(1)}_00.btlb")
                if raw is None:
                    continue
                songs += 1
                for row in controls.read_monitor_commands(raw):
                    if row.get("sourceOpcode") == 115:
                        found[(row["value"], row["brightness"], row["appliesAtOnce"])] += 1
                        self.assertTrue(6 <= row["lengthFrames"] <= 9, name)
        self.assertEqual(songs, 126)
        self.assertEqual(found, {(100, 1.0, True): 12})
