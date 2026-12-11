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

    def test_spotlight_binds_one_light_per_prefix_joint_in_node_order_and_none_without_a_match(self):
        effect = _spotlight()
        effect["attachment"] = "locate_ef_spotlight_gimmick_0"
        nodes = ["locate_ef_spotlight_gimmick_024", "locate_ef_spotlight_gimmick_001", "locate_ef_spotlight_gimmick_0",
                 "Locate_ef_spotlight_gimmick_002", "locate_ef_spotlight_gimmick_1"]
        self.assertEqual([row["anchor"] for row in controls.spotlight_bindings(effect, nodes, [])],
                         ["locate_ef_spotlight_gimmick_024", "locate_ef_spotlight_gimmick_001",
                          "locate_ef_spotlight_gimmick_0"])
        effect["attachment"] = "gk_deco_circle_lens"  # st102 record 1: no stage joint carries it
        self.assertEqual(controls.spotlight_bindings(effect, nodes, []), [])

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
        # SetMonitorMode 0xbd1c0: modes 0-2 write back the MAD gEmissionColor, the logo writes (0, 0, 0, 1).
        self.assertEqual([row.get("gEmissionColorSource") for row in rows],
                         ["logo", "mad", "mad", "mad", "logo", None, "mad", "mad"])
        self.assertEqual([row.get("gEmissionColor") for row in rows],
                         [[0., 0., 0., 1.], None, None, None, [0., 0., 0., 1.], None, None, None])

    def test_monitor_emission_logo_colour_and_zero_ll3monitor_term(self):
        mad = [.2, .4, .6, .5]
        # 'monitor_' is matched as an 8-byte prefix (0xbd77b): 'monitor', 'monitor02' and 'mon_002' are not driven.
        self.assertEqual([controls.is_monitor_material(name) for name in
                          ("monitor_001", "monitor_001_floor", "monitor", "monitor02", "mon_002", "mon_dotmask_mt")],
                         [True, True, False, False, False, False])
        rows = {(material, program, mode): controls.monitor_emission(material, program, mad, mode)
                for material in ("monitor_001", "monitor") for program in ("ll3model-00000000", "ll3monitor")
                for mode in (None, "original", "movie", "logo")}
        for (material, program, mode), row in rows.items():
            with self.subTest(material=material, program=program, mode=mode):
                logo = material == "monitor_001" and mode == "logo"
                self.assertEqual(row["gEmissionColor"], [0., 0., 0., 1.] if logo else mad)
                self.assertEqual(row["gEmissionColorFrom"], "logo mode (0xbd473)" if logo else "MAD")
                # gProgramEmissionParam has no source: the ll3monitor emission sum is multiplied by 0.
                self.assertEqual(row["emissionFactor"], 0. if program == "ll3monitor" else 1.)
        self.assertEqual(controls.PROGRAM_EMISSION_PARAM, (0., 0., 0., 0.))
        with self.assertRaisesRegex(ValueError, "monitor mode"):
            controls.monitor_emission("monitor_001", "ll3monitor", mad, "state4")
        with self.assertRaisesRegex(ValueError, "gEmissionColor"):
            controls.monitor_emission("monitor_001", "ll3monitor", mad[:3])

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
                # 0410 and 0440 (op 60 at frame 3) are read too: the stage brightness gate is not part of
                # read_timeline (sifac_stage_timeline.check_stage_brightness, A7).
                for row in controls.read_monitor_commands(raw):
                    if row.get("sourceOpcode") == 115:
                        found[(row["value"], row["brightness"], row["appliesAtOnce"])] += 1
                        self.assertTrue(6 <= row["lengthFrames"] <= 9, name)
        self.assertEqual(songs, 126)
        self.assertEqual(found, {(100, 1.0, True): 12})


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalStageMonitorMaterialTests(unittest.TestCase):
    def test_monitor_materials_and_zero_ll3monitor_emission_on_all_stages(self):
        """ANALYSIS2 3.1: 8 ll3monitor materials (6 'monitor_', 'monitor', 'mon_002') draw no emission; 14 more
        'monitor_' materials use ll3model-00000000 and are the ones the logo mode visibly changes."""
        from webtools.core import sifac_shader_table
        found = Counter()
        for path in sorted(Path(_PACS).glob("st*.pac")):
            mad = sifac_shader_table.read_mad(sifac_stage_source.read_model_members(path)["mad"])
            for material in mad["materials"]:
                for index in material["shaders"]:
                    shader = mad["shaders"][index]
                    if shader["kind"] != 2:
                        continue
                    color = next((prop["v"] for prop in shader["props"] if prop["name"] == "gEmissionColor"), [0.] * 4)
                    row = controls.monitor_emission(material["name"], shader["name"], color, "logo")
                    if row["monitorMaterial"] or row["emissionFactor"] == 0:
                        found[(path.stem, material["name"], shader["name"], row["emissionFactor"],
                               row["gEmissionColorFrom"])] += 1
        monitor = {key[:3] for key in found if key[2] == "ll3monitor"}
        self.assertEqual(monitor, {("st001", "monitor_001", "ll3monitor"), ("st004", "monitor_001", "ll3monitor"),
                                   ("st005", "monitor_001", "ll3monitor"), ("st006", "monitor_001_mt", "ll3monitor"),
                                   ("st007", "monitor_001", "ll3monitor"),
                                   ("st101", "monitor_001_floor", "ll3monitor"),
                                   ("st017", "mon_002", "ll3monitor"), ("st112", "monitor", "ll3monitor")})
        self.assertTrue(all(key[3] == 0. for key in found if key[2] == "ll3monitor"))
        ll3model = sorted(key[:2] for key in found if key[2] != "ll3monitor")
        self.assertEqual(ll3model, [("st018", "monitor_%03d" % n) for n in range(1, 13)]
                         + [("st101", "monitor_001"), ("st101", "monitor_004")])
        self.assertEqual({key[2:] for key in found if key[2] != "ll3monitor"}, {("ll3model-00000000", 1., "logo mode (0xbd473)")})
        # In logo mode every 'monitor_' material gets (0, 0, 0, 1); 'monitor' and 'mon_002' keep their MAD value.
        self.assertEqual({key[1]: key[4] for key in found if key[2] == "ll3monitor" and not key[1].startswith("monitor_")},
                         {"mon_002": "MAD", "monitor": "MAD"})
