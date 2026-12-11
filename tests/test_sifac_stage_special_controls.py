"""Synthetic source cues and BTL events for stage spotlight and monitor controls."""

from struct import pack, pack_into
import unittest

from tests.test_sifac_stage_cues import _gimmicks
from webtools.core import sifac_stage_cues, sifac_stage_special_controls as controls


def _spotlight():
    raw = _gimmicks()
    pack_into("<I", raw, 64 + 0x20, 3)
    pack_into("<3f4BI", raw, 64 + 0x44, 22., 35., .75, 128, 0, 1, 2, 0xFFFFFFFF)
    return sifac_stage_cues.parse_gimmick_data(raw)[0]


def _monitor_timeline(events):
    track = pack("<4I", 4, 1, len(events), 0)
    references = b"".join(pack("<2I", 1, index * 20) for index in range(len(events)))
    commands = b"".join(pack("<IIHHIHh", frame, 4, 114, 4, 0, condition, selector)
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
                         ["logo", "original", "rendererTexture", "movie", "logo", None, None, None])
        self.assertEqual([row["selector"] for row in rows], [3, 0, 1, 2, 9, -1, 2, 2])
        self.assertEqual([rows[0]["logoIndex"], rows[4]["logoIndex"]], [0, 6])
        self.assertEqual([row["condition"] for row in rows],
                         ["normal", "normal", "state4", "normal", "normal", "normal", "brightness", None])
        self.assertEqual([row["appliesInNormalPlay"] for row in rows], [True, True, False, True, True, True, False, False])
        self.assertEqual(rows[7]["conditionValue"], 4)
        self.assertNotIn("enabled", rows[0])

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
