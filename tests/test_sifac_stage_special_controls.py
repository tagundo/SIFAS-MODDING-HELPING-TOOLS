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
    commands = b"".join(pack("<IIHHIHh", frame, 4, 114, 4, 0, enabled, selector)
                        for frame, enabled, selector in events)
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

    def test_registered_shaft_windows_use_rig_paths_and_clip_to_score(self):
        effect = _spotlight()
        effect["spotlight"].update(rendererMode=1, alternateTargetSelector=0)
        events = [{"id": str(start), "start": start, "duration": 5., "stageSourceCue": effect, "values": {}}
                  for start in (1., 6., 15.)]
        cues = controls.compile_spotlight_cues([{"events": events}], ["fixture_anchor_1"], [], [])
        paths = {"fixture_anchor_1": "root/light/fixture_anchor_1"}
        windows = controls.compile_shaft_windows(cues, paths, 8.)
        self.assertEqual([(window["start"], window["end"]) for window in windows], [(1., 6.), (6., 8.)])
        self.assertEqual(windows[0]["targets"], ["root/light/fixture_anchor_1"])
        self.assertEqual(windows[0]["baseLightRgba"], [1., 1., 1., 1.])
        self.assertEqual(windows[0]["baseLightIntensity"], 1.)
        self.assertEqual(windows[0]["shaft"]["length"], 22.)
        with self.assertRaisesRegex(ValueError, "fixture_anchor_1"):
            controls.compile_shaft_windows(cues, {}, 8.)

    def test_monitor_preserves_disabled_entries_and_maps_only_native_modes(self):
        raw = _monitor_timeline([(0, 0, 3), (60, 1, 0), (120, 1, 1), (180, 4, 2), (240, 1, 9), (300, 1, -1)])
        rows = controls.read_monitor_commands(raw)
        self.assertEqual([row["mode"] for row in rows], [None, "original", "movie", "renderTarget", "logo", None])
        self.assertEqual([row["selector"] for row in rows], [3, 0, 1, 2, 9, -1])
        self.assertEqual(rows[4]["logoIndex"], 6)
        self.assertFalse(rows[0]["enabled"])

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
