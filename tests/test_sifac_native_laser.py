"""Authored inputs for native SIFAC ray topology, texture and stage cues."""

import hashlib
import math
import os
from pathlib import Path
import struct
import unittest
import zipfile

from test_sifac_stage_cues import _gimmicks
from test_sifac_stage_lighting import _blbn
from test_sifac_stage_program import _timeline
from webtools.core import (sifac_native_laser as laser, sifac_native_stage, sifac_stage_cues, sifac_stage_node_fade,
                           sifac_stage_source, sifac_stage_special_controls)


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

    def test_exact_single_match_keeps_the_lane_label_as_emitter_name(self):
        schedule = laser.compile_schedule(*_sources(), audio_lead=2400, tempos=[(0, 300000)], duration=10)
        self.assertEqual([(row["name"], row["path"]) for row in schedule["emitters"]],
                         [("fixture_effect", "Stage/LaserBox/fixture_anchor")])
        timeline, gimmicks, lsb, rig = _sources()
        rig["nodes"].append({"name": "other_anchor", "parent": 1})  # not a prefix match: still one emitter
        self.assertEqual(laser.compile_schedule(timeline, gimmicks, lsb, rig, audio_lead=2400, tempos=[(0, 300000)],
                                                duration=10), schedule)

    def test_attachment_is_a_joint_prefix_with_one_emitter_per_joint_in_engine_order(self):
        timeline, gimmicks, lsb, _ = _sources()
        # The st001 record 33 layout, listed breadth first as build_hierarchy does. The NODE table (engine order)
        # is depth first, so the engine order is 001, 004, 003, 002, not the list order 004, 003, 001, 002.
        rig = {"nodes": [{"name": "Stage"}, {"name": "LaserBeam", "parent": 0},
                         {"name": "fixture_anchors", "parent": 0}, {"name": "fixture_ancho", "parent": 0},
                         {"name": "LaserBox_mesh001", "parent": 1}, {"name": "fixture_anchor_004", "parent": 1},
                         {"name": "fixture_anchor_003", "parent": 1}, {"name": "LaserBox_mesh002", "parent": 1},
                         {"name": "fixture_anchor_001", "parent": 4}, {"name": "fixture_anchor_002", "parent": 7}]}
        options = {"audio_lead": 2400, "tempos": [(0, 300000)], "duration": 10}
        single = laser.compile_schedule(*_sources(), **options)
        schedule = laser.compile_schedule(timeline, gimmicks, lsb, rig, **options)
        self.assertEqual([(row["name"], row["path"]) for row in schedule["emitters"]], [
            ("fixture_effect#1", "Stage/LaserBeam/LaserBox_mesh001/fixture_anchor_001"),
            ("fixture_effect#2", "Stage/LaserBeam/fixture_anchor_004"),
            ("fixture_effect#3", "Stage/LaserBeam/fixture_anchor_003"),
            ("fixture_effect#4", "Stage/LaserBeam/LaserBox_mesh002/fixture_anchor_002"),
            ("fixture_effect#5", "Stage/fixture_anchors"),
        ])
        self.assertEqual(schedule["presets"], single["presets"])
        for row in schedule["emitters"]:
            self.assertEqual((row["preset"], row["spans"]), (single["emitters"][0]["preset"],
                                                             single["emitters"][0]["spans"]))

    def test_repeated_joint_names_each_get_an_emitter(self):
        timeline, gimmicks, lsb, rig = _sources()
        rig["nodes"].append({"name": "fixture_anchor", "parent": 0})
        schedule = laser.compile_schedule(timeline, gimmicks, lsb, rig, audio_lead=2400, tempos=[(0, 300000)],
                                          duration=10)
        self.assertEqual([(row["name"], row["path"]) for row in schedule["emitters"]],
                         [("fixture_effect#1", "Stage/LaserBox/fixture_anchor"),
                          ("fixture_effect#2", "Stage/fixture_anchor")])

    def test_attachment_without_a_matching_joint_creates_no_emitter(self):
        timeline, gimmicks, lsb, _ = _sources()
        rig = {"nodes": [{"name": "Stage"}, {"name": "fixture_ancho", "parent": 0},
                         {"name": "Fixture_anchor", "parent": 0}, {"name": "x_fixture_anchor", "parent": 0}]}
        options = {"audio_lead": 2400, "tempos": [(0, 300000)], "duration": 10}
        self.assertEqual(laser.compile_schedule(timeline, gimmicks, lsb, rig, **options),
                         {"fps": 60, "presets": {}, "emitters": []})
        # No emitter needs no preset: an unsupported preset of an unbound lane is not an error either.
        invalid, _ = _blbn({"s_laser_datas": bytes(84)})
        self.assertEqual(laser.compile_schedule(timeline, gimmicks, bytes(invalid), rig, **options)["emitters"], [])

    def test_rejects_nonstandard_lsb(self):
        timeline, gimmicks, _, rig = _sources()
        invalid, _ = _blbn({"s_laser_datas": bytes(84)})
        with self.assertRaisesRegex(ValueError, "unsupported laser preset"):
            laser.compile_schedule(timeline, gimmicks, bytes(invalid), rig, audio_lead=2400, tempos=[(0, 300000)],
                                   duration=10)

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


_SONGS = os.environ.get("SIFAC_TEST_SONG_ARCHIVE")
_STAGES = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_STAGE_DATA = bool(_STAGES and Path(_STAGES).is_dir() and os.environ.get("SIFAC_TOOLS_DIR"))
_REAL = bool(_STAGE_DATA and _SONGS and Path(_SONGS).is_file())


def _stage_controls(name):
    raw, _ = sifac_stage_source._read_pac(Path(_STAGES) / f"{name}.pac", None)
    native, bmarc, *_ = sifac_stage_source.decoder_modules()
    packs = sifac_stage_source._arc(raw, native)
    return sifac_stage_source._arc(packs["data.pac"], native), sifac_stage_source._stage_model(packs, native, bmarc)


@unittest.skipUnless(_REAL, "Set SIFAC_TEST_SONG_ARCHIVE, SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalLaserAttachmentTests(unittest.TestCase):
    def test_st015_record_3_binds_four_emitters_for_0510(self):
        try:
            from tests import sifac_unit_real_data as real
        except ImportError:  # pragma: no cover - run from the tests folder
            import sifac_unit_real_data as real
        controls, _ = _stage_controls("st015")
        record, = [row for row in sifac_stage_cues.parse_gimmick_data(controls["gimmick_data.gmk"]) if row["id"] == 3]
        self.assertEqual((record["kind"], record["attachment"], record["index"]), (2, "locate_ef_laser_", 4))
        stage = sifac_stage_source.load_native(Path(_STAGES) / "st015.pac", skinned_draws=True)
        with zipfile.ZipFile(_SONGS) as archive:
            timeline, lead, tempos, _, _ = real.song_inputs(archive, "0510")
        schedule = laser.compile_schedule(timeline, controls["gimmick_data.gmk"], controls["laser_data.lsb"],
                                          stage["hierarchy"], audio_lead=lead, tempos=tempos, duration=3600)
        self.assertEqual([(row["name"], row["path"].rsplit("/", 1)[1], row["preset"]) for row in schedule["emitters"]],
                         [(f"{record['name']}#{n}", f"locate_ef_laser_00{joint}", 4)
                          for n, joint in enumerate((1, 2, 4, 3), 1)])
        self.assertEqual(len({row["path"] for row in schedule["emitters"]}), 4)
        self.assertEqual(list(schedule["presets"]), [4])


def _stored_nodes(packs, native):
    """The stage model's BML NODE and MATE tables as stored (``read_bml_nodes``), without the decoder's renames."""
    members = [sifac_stage_source._bmarc_member(data, native, b"BML\0")
               for name, data in sifac_stage_source._arc(packs["model.pac"], native).items() if name.endswith(".bmarc")]
    bml, = [member for member in members if member is not None]
    return sifac_stage_node_fade.read_bml_nodes(bml)


@unittest.skipUnless(_STAGE_DATA, "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalStageAttachmentCensusTests(unittest.TestCase):
    def test_laser_and_light_attachments_bind_every_prefix_joint_in_node_order(self):
        """The 30 PS4 stages, against their NODE tables as stored (the engine compares the stored names, before
        the decoder's '<name>_dup' and 'Bip001_' renames): every joint whose stored name starts with a kind-2 or
        kind-3 attachment is bound, in NODE order (strncmp 0x22c363 / 0x22c513).

        Kind 2 goes through compile_schedule's joint order (``_engine_joints`` over the ``build_hierarchy`` nodes,
        port roots included). Kind 3 goes through ``spotlight_bindings`` with ``load_native``'s inputs (the
        ``model.bones`` names and the source material names), and each light's material is the engine's: the
        first MATE whose name starts with the joint name's 'spotlight_gimmick' suffix (0x22c580). The 24 kind-2
        rows that bind more joints than an exact name match are research r18 CB9's (exact match binds none)."""
        native, bmarc, *_ = sifac_stage_source.decoder_modules()
        stages = sorted(Path(_STAGES).glob("st*.pac"))
        self.assertEqual(len(stages), 30)
        more = {}
        for path in stages:
            raw, _ = sifac_stage_source._read_pac(path, None)
            packs = sifac_stage_source._arc(raw, native)
            controls = sifac_stage_source._arc(packs["data.pac"], native)
            colors, palettes = {}, {}
            model = sifac_stage_source._stage_model(packs, native, bmarc, material_colors=colors,
                                                    bind_palettes=palettes)
            stored = _stored_nodes(packs, native)
            names = [node["name"] for node in stored["nodes"]]
            # The decoder keeps every NODE in NODE order, so a joint's index is its NODE ordinal.
            self.assertEqual([bone.index for bone in model.bones], list(range(len(names))), path.stem)
            nodes = sifac_native_stage.build_hierarchy(model, {}, skinned_draws=True,
                                                       bind_palettes=palettes)["hierarchy"]["nodes"]
            _, positions, _ = sifac_native_stage._joints(model.bones)
            unity = []
            for node in nodes:
                unity.append(node["name"] if node["parent"] is None else f"{unity[node['parent']]}/{node['name']}")
            ordinal = {unity[position]: index for index, position in positions.items()}
            joints = laser._engine_joints({"nodes": nodes})
            node_names = [bone.name for bone in model.bones]
            for row in sifac_stage_cues.parse_gimmick_data(controls["gimmick_data.gmk"]):
                attachment = row["attachment"]
                if row["kind"] not in (2, 3) or not attachment:
                    continue
                engine = [index for index, name in enumerate(names) if name.startswith(attachment)]
                if row["kind"] == 3:
                    expected = []
                    for index in engine:
                        suffix = names[index].find("spotlight_gimmick")
                        material = None if suffix < 0 else next(
                            (name for name in stored["materials"] if name.startswith(names[index][suffix:])), None)
                        expected.append({"anchor": node_names[index], "material": material})
                    self.assertEqual(sifac_stage_special_controls.spotlight_bindings(row, node_names, colors),
                                     expected, (path.stem, row["id"]))
                    continue
                found = [ordinal.get(joint) for _, joint in laser._attachment_joints(attachment, joints)]
                self.assertEqual(found, engine, (path.stem, row["id"]))
                exact = names.count(attachment)
                if len(found) > exact:
                    self.assertEqual(exact, 0)
                    more[path.stem, row["id"]] = len(found)
        self.assertEqual(more, {
            ("st001", 33): 4, ("st002", 50): 4, ("st013", 50): 3, ("st013", 51): 4, ("st013", 52): 3,
            ("st013", 53): 4, ("st015", 3): 4, ("st017", 33): 4, ("st017", 34): 2, ("st017", 35): 2,
            ("st017", 36): 2, ("st017", 37): 2, ("st019", 2): 6, ("st019", 3): 6, ("st101", 12): 15,
            ("st101", 13): 15, ("st106", 100): 2, ("st106", 101): 1, ("st106", 102): 1, ("st108", 12): 2,
            ("st110", 12): 4, ("st111", 10): 4, ("st111", 12): 3, ("st111", 14): 3})


if __name__ == "__main__":
    unittest.main()
