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
from webtools.core.sifac_stage_engine_rules import engine_expiry_update
from webtools.core import (sifac_native_laser as laser, sifac_native_stage, sifac_stage_cues, sifac_stage_lighting,
                           sifac_stage_node_fade, sifac_stage_program, sifac_stage_source,
                           sifac_stage_special_controls)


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


def _lsb(*intervals):
    records = b"".join(struct.pack("<ffIfffIIIfIIfffffffff", 10, 1, 4, 20, .125, .25, interval,
                                   0xAF9B9BFF, 0x65000000, 50, 0, 0, .5, 0, 0, 90, 0, 0, 360, 0, 1)
                       for interval in intervals)
    lsb, _ = _blbn({"s_laser_datas": records})
    return bytes(lsb)


def _sources(rows=None, interval=5):
    gimmicks = _gimmicks()
    struct.pack_into("<i", gimmicks, 64 + 12, -1)
    struct.pack_into("<i", gimmicks, 64 + 0x40, 0)
    timeline = _timeline(rows or [[(0, 600, 0), (120, 0, 0)], [(0, 600, 3)]])
    rig = {"nodes": [{"name": "Stage"}, {"name": "LaserBox", "parent": 0},
                     {"name": "fixture_anchor", "parent": 1}]}
    return timeline, bytes(gimmicks), _lsb(interval), rig


def _second_laser(gimmicks, *, group, index):
    """Turn the second synthetic gimmick record into a kind-2 laser of ``group`` at 'fixture_move'."""
    gimmicks = bytearray(gimmicks)
    struct.pack_into("<iii", gimmicks, 176 + 4, 0, group, -1)
    struct.pack_into("<I", gimmicks, 176 + 0x20, 2)
    struct.pack_into("<Qi", gimmicks, 176 + 0x38, 319, index)
    return bytes(gimmicks)


_OPTIONS = {"audio_lead": 2400, "tempos": [(0, 300000)], "duration": 30}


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


def _lane_spans(sources, **options):
    """The spans compile_cues gives the synthetic laser lane under ``options`` (LASER_CUE_RULE's reference)."""
    timeline, gimmicks, _, _ = sources
    cue_options = {key: options[key] for key in ("clock", "dispatch_phase_ms", "frame0", "ending", "appeal_frame")
                   if key in options}
    lanes = sifac_stage_program.compile_cues(timeline, sifac_stage_cues.parse_gimmick_data(gimmicks),
                                             audio_lead=2400, tempos=[(0, 300000)], source_id="laser", duration=30,
                                             **cue_options)
    return [{"start": row["start"], "end": row["start"] + row["duration"], "phase": row["values"]["clipIn"]}
            for lane in lanes for row in lane["events"] if "laserIndex" in row["values"] and row["duration"] > 0]


class LaserEngineRuleTests(unittest.TestCase):
    """The opt-in engine rules of compile_schedule (LASER_CUE_RULE, LASER_BLINK_RULE, LASER_INVALID_PRESET_RULE)."""

    ROWS = [[(61, 600, 0), (301, 60, 0)], [(241, 120, 0)]]

    def test_defaults_are_the_previous_schedule(self):
        sources = _sources()
        explicit = {"clock": "nominal", "dispatch_phase_ms": 0, "frame0": "audio_start", "ending": None,
                    "appeal_frame": None, "blink": "preset", "invalid_preset": "refuse"}
        schedule = laser.compile_schedule(*sources, **_OPTIONS)
        self.assertEqual(laser.compile_schedule(*sources, **_OPTIONS, **explicit), schedule)
        self.assertEqual(set(schedule), {"fps", "presets", "emitters"})
        self.assertEqual(schedule["emitters"][0]["spans"], [{"start": 0, "end": 4.4, "phase": 0},
                                                            {"start": 4.4, "end": 4.4 + .034, "phase": 4.4}])
        with self.assertRaisesRegex(ValueError, "laser blink rule"):
            laser.compile_schedule(*sources, **_OPTIONS, blink="row")
        with self.assertRaisesRegex(ValueError, "invalid laser preset rule"):
            laser.compile_schedule(*sources, **_OPTIONS, invalid_preset="skip")
        with self.assertRaisesRegex(ValueError, "dispatch phase"):
            laser.compile_schedule(*sources, **_OPTIONS, dispatch_phase_ms=5)
        with self.assertRaisesRegex(ValueError, "appeal note frame"):
            laser.compile_schedule(*sources, **_OPTIONS, ending="success")
        self.assertEqual(laser.ENGINE_LASER_OPTIONS, {"clock": "btl_fire", "frame0": "btl_window", "blink": "engine",
                                                      "invalid_preset": "keep_previous"})

    def test_cue_options_give_the_scene_cue_onsets_windows_and_ending(self):
        """LASER_CUE_RULE: the laser lane is compile_cues' lane under the same clock, frame-0 and ending options."""
        sources = _sources(self.ROWS)
        cases = ({}, {"clock": "btl_fire"}, {"clock": "btl_fire", "dispatch_phase_ms": 7},
                 {"ending": "success", "appeal_frame": 200}, {"ending": "fail", "appeal_frame": 200},
                 {"clock": "btl_fire", "frame0": "btl_window", "ending": "success", "appeal_frame": 200})
        spans = {}
        for options in cases:
            with self.subTest(options=options):
                emitter, = laser.compile_schedule(*sources, **_OPTIONS, **options)["emitters"]
                self.assertEqual(emitter["spans"], _lane_spans(sources, **options))
                spans[tuple(sorted(options.items()))] = emitter["spans"]
        nominal, btl = spans[()], spans[(("clock", "btl_fire"),)]
        # Frame 61: 2.4 + 61 / 60 s on the nominal clock, 2.4 s + btl_fire_milliseconds(61) = 1017 ms on the BTL clock.
        self.assertAlmostEqual(nominal[0]["start"], 2.4 + 61 / 60, places=12)
        self.assertEqual(sifac_stage_program.btl_fire_milliseconds(61), 1017)
        self.assertEqual(btl[0]["start"], (2400 + 1017) / 1000)
        self.assertEqual(spans[(("clock", "btl_fire"), ("dispatch_phase_ms", 7))][0]["start"], (2400 + 1024) / 1000)
        # The success ending runs (3, 1) up to the switch frame 241 (the first event at or after F69 = 200), then
        # only (3, 2): the (3, 2) cue at 241 replaces the (3, 1) cue at 301.
        success = spans[(("appeal_frame", 200), ("ending", "success"))]
        self.assertEqual([round(span["start"], 6) for span in nominal],
                         [round(2.4 + 61 / 60, 6), round(2.4 + 301 / 60, 6)])
        self.assertEqual([round(span["start"], 6) for span in success],
                         [round(2.4 + 61 / 60, 6), round(2.4 + 241 / 60, 6)])
        self.assertAlmostEqual(success[1]["end"] - success[1]["start"], 2.034, places=12)
        self.assertEqual(spans[(("appeal_frame", 200), ("ending", "fail"))], nominal)

    def test_blink_interval_override(self):
        self.assertEqual([laser.laser_blink_interval(5, override) for override in (-1, 0, 20, -7)], [5, 0, 20, 5])
        self.assertEqual(laser.laser_blink_interval(0), 0)
        self.assertEqual(laser.laser_blink_interval(1, -1), 1)
        for row, override in ((-1, -1), (1.0, -1), (5, 1 << 31), (5, None)):
            with self.subTest(row=row, override=override), self.assertRaises(ValueError):
                laser.laser_blink_interval(row, override)

    def test_first_fire_is_steady_then_the_row_value_and_the_counter_carries(self):
        """LASER_BLINK_RULE: P = 0 for the first op299 fire of a record, the row value (5) after it; the counter is
        the 60 Hz frames the lane was enabled before (a re-fire's update offset, or the expiry update + 1). The
        span's phase (the ray turn's fixture time) stays the previous accumulated lane time."""
        rows = [[(60, 600, 0), (240, 120, 0), (600, 6, 0)]]
        sources = _sources(rows)
        schedule = laser.compile_schedule(*sources, **_OPTIONS, blink="engine")
        emitter, = schedule["emitters"]
        self.assertEqual(schedule["blink"], "engine")
        self.assertEqual(schedule["presets"][0]["visibleInterval"], 5)  # the preset keeps the row value
        first, second, third = emitter["spans"]
        self.assertEqual([span["visibleInterval"] for span in emitter["spans"]], [0, 5, 5])
        # 1: 3.4 s, cut by the re-fire 180 updates later. 2: 6.4 s, window 2034 ms, expiry update ceil(122.04) - 1 =
        # 122, so 123 frames. 3: 12.4 s.
        self.assertEqual([round(span["blinkPhase"] * 60, 9) for span in emitter["spans"]], [0, 180, 303])
        self.assertEqual(engine_expiry_update(2034), 122)
        # Start, end and phase are the previous spans; blink='engine' only adds the blink fields.
        self.assertEqual([{key: span[key] for key in ("start", "end", "phase")} for span in emitter["spans"]],
                         _lane_spans(sources))
        self.assertEqual([set(span) for span in emitter["spans"]],
                         [{"start", "end", "phase", "visibleInterval", "blinkPhase"}] * 3)
        preset = schedule["presets"][0]
        # The first span is steady where the row value would hide the beam (tick 5).
        self.assertEqual(laser.emitter_blink_tick(emitter, first["start"] + 5.5 / 60), 5)
        self.assertEqual(len(laser.sample_preset(preset, 5, interval=laser.span_interval(emitter, preset, first))), 4)
        self.assertEqual(laser.sample_preset(preset, 5), [])
        # The third span starts at counter 303: shown for 303, 304, hidden from 305 (303 mod 10 = 3). Its rays turn
        # on the fixture tick, 302 at the first frame (phase 3.0 + 2.034 s = 302.04 frames).
        times = [third["start"] + (frame + .5) / 60 for frame in range(3)]
        ticks = [laser.emitter_blink_tick(emitter, time) for time in times]
        self.assertEqual(ticks, [303, 304, 305])
        self.assertEqual([laser.emitter_tick(emitter, time) for time in times], [302, 303, 304])
        interval = laser.span_interval(emitter, preset, third)
        shown = [bool(laser.sample_preset(preset, laser.emitter_tick(emitter, time), interval=interval, blink_tick=tick))
                 for time, tick in zip(times, ticks)]
        self.assertEqual(shown, [True, True, False])
        turned = laser.sample_preset(preset, 302, interval=interval, blink_tick=303)
        self.assertEqual(turned, laser.sample_preset(preset, 302, interval=0))
        self.assertIs(laser.emitter_span(emitter, second["start"]), second)
        # The default keeps the row value on every span and blinks on the fixture tick.
        default, = laser.compile_schedule(*sources, **_OPTIONS)["emitters"]
        self.assertEqual([set(span) for span in default["spans"]], [{"start", "end", "phase"}] * 3)
        self.assertAlmostEqual(default["spans"][1]["phase"], 3.0, places=12)
        self.assertEqual(laser.emitter_blink_tick(default, times[0]), laser.emitter_tick(default, times[0]))

    def test_a_zero_length_first_fire_still_spends_the_steady_start(self):
        """Two fires in one update: the first plays steady for no frame, the second (stop(g, 1) of the running
        gimmick restores g+0x224 = -1) uses the row value from counter 0."""
        sources = _sources([[(60, 120, 0), (60, 120, 0)]])
        emitter, = laser.compile_schedule(*sources, **_OPTIONS, blink="engine")["emitters"]
        span, = emitter["spans"]
        self.assertEqual((span["phase"], span["blinkPhase"], span["visibleInterval"]), (0, 0, 5))

    def test_a_blinking_fire_after_a_frame0_fire_is_refused(self):
        """The counter at the audio start includes the untraced pre-roll frames (FRAME0_RULE)."""
        with self.assertRaisesRegex(ValueError, "pre-roll"):
            laser.compile_schedule(*_sources(), **_OPTIONS, blink="engine")
        with self.assertRaisesRegex(ValueError, "pre-roll"):
            laser.compile_schedule(*_sources(), **_OPTIONS, **laser.ENGINE_LASER_OPTIONS)
        # A steady row (value 0) needs no counter.
        emitter, = laser.compile_schedule(*_sources(interval=0), **_OPTIONS, blink="engine")["emitters"]
        self.assertEqual([(span["phase"], span["blinkPhase"], span["visibleInterval"]) for span in emitter["spans"]],
                         [(0, 0, 0), (4.4, 4.4, 0)])

    def test_invalid_preset_keeps_the_previous_laser_start(self):
        """LASER_INVALID_PRESET_RULE (CB10): a start with preset -1 or past the table keeps the static block of the
        previous laser start, its blink count included; 'refuse' (default) keeps the previous behaviour."""
        timeline, gimmicks, lsb, rig = _sources([[(60, 120, 0), (180, 120, 3), (300, 120, 0), (420, 120, 3)]])
        rig["nodes"].append({"name": "fixture_move", "parent": 1})
        for index in (-1, 7):
            with self.subTest(index=index):
                sources = (timeline, _second_laser(gimmicks, group=3, index=index), lsb, rig)
                if index == -1:
                    default = laser.compile_schedule(*sources, **_OPTIONS)
                    self.assertEqual([row["name"] for row in default["emitters"]], ["fixture_effect"])
                else:
                    with self.assertRaisesRegex(ValueError, "unsupported laser preset 7"):
                        laser.compile_schedule(*sources, **_OPTIONS)
                kept = laser.compile_schedule(*sources, **_OPTIONS, invalid_preset="keep_previous")
                self.assertEqual([(row["name"], row["preset"]) for row in kept["emitters"]],
                                 [("fixture_effect", 0), ("unknown_kind", 0)])
                self.assertNotIn("visibleInterval", kept["emitters"][1]["spans"][0])
                # The seconds phase of the previous schedule: the accumulated lane time (the first 2034 ms window).
                self.assertAlmostEqual(kept["emitters"][1]["spans"][1]["phase"], 2.034, places=12)
                engine = laser.compile_schedule(*sources, **_OPTIONS, blink="engine", invalid_preset="keep_previous")
                own, other = engine["emitters"]
                # The record's own fires: steady, then the row value. The invalid starts keep the block of the start
                # before them: the steady first fire, then the row value.
                self.assertEqual([span["visibleInterval"] for span in own["spans"]], [0, 5])
                self.assertEqual([span["visibleInterval"] for span in other["spans"]], [0, 5])
                self.assertEqual([round(span["blinkPhase"] * 60, 9) for span in other["spans"]], [0, 123])
                self.assertAlmostEqual(other["spans"][1]["phase"], 2.034, places=12)
        sources = (_timeline([[(60, 120, 3), (180, 120, 0)]]), _second_laser(gimmicks, group=3, index=-1), lsb, rig)
        with self.assertRaisesRegex(ValueError, "before any laser"):
            laser.compile_schedule(*sources, **_OPTIONS, invalid_preset="keep_previous")
        palette, _ = _blbn({"s_imageColorLaserbeam": bytes(23 * 4)})
        selected = bytearray(_second_laser(gimmicks, group=3, index=-1))
        for offset in (64, 176):  # verified selector 1 / apply mode 2 on both records
            struct.pack_into("<BB", selected, offset + 0x30, 1, 2)
        sources = (timeline, bytes(selected), lsb, rig)
        self.assertEqual(len(laser.compile_schedule(*sources, **_OPTIONS, character_params=bytes(palette),
                                                    controller_palette=(0, 0))["emitters"]), 1)
        with self.assertRaisesRegex(ValueError, "palette selector"):
            laser.compile_schedule(*sources, **_OPTIONS, invalid_preset="keep_previous",
                                   character_params=bytes(palette), controller_palette=(0, 0))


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
            timeline, lead, tempos, *_ = real.song_inputs(archive, "0510")
        schedule = laser.compile_schedule(timeline, controls["gimmick_data.gmk"], controls["laser_data.lsb"],
                                          stage["hierarchy"], audio_lead=lead, tempos=tempos, duration=3600)
        self.assertEqual([(row["name"], row["path"].rsplit("/", 1)[1], row["preset"]) for row in schedule["emitters"]],
                         [(f"{record['name']}#{n}", f"locate_ef_laser_00{joint}", 4)
                          for n, joint in enumerate((1, 2, 4, 3), 1)])
        self.assertEqual(len({row["path"] for row in schedule["emitters"]}), 4)
        self.assertEqual(list(schedule["presets"]), [4])


_REBUILD = {"0510": "st011", "0540": "st004", "0550": "st001", "0340": "st019"}


def _spans(schedule):
    return {row["name"]: [(round(span["start"], 4), round(span["end"] - span["start"], 4),
                           round(span["phase"] * 60, 6), span.get("visibleInterval")) for span in row["spans"]]
            for row in schedule["emitters"]}


@unittest.skipUnless(_REAL, "Set SIFAC_TEST_SONG_ARCHIVE, SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalLaserEngineRuleTests(unittest.TestCase):
    """The 4 rebuild songs (0510 st011, 0540 st004, 0550 st001, 0340 st019) under the laser engine rules."""

    @classmethod
    def setUpClass(cls):
        try:
            from tests import sifac_unit_real_data as real
        except ImportError:  # pragma: no cover - run from the tests folder
            import sifac_unit_real_data as real
        native = sifac_stage_source.decoder_modules()[0]
        cls.inputs = {}
        with zipfile.ZipFile(_SONGS) as archive:
            for song, stage in _REBUILD.items():
                timeline, lead, tempos, *_ = real.song_inputs(archive, song)
                live = sifac_stage_source._arc(archive.read(f"live/{song}/{song}.pac"), native)
                appeal, = set(sifac_stage_program.chart_appeal_frames(
                    sifac_stage_source._arc(live["score.pac"], native)).values())
                controls, _ = _stage_controls(stage)
                hierarchy = sifac_stage_source.load_native(Path(_STAGES) / f"{stage}.pac",
                                                           skinned_draws=True)["hierarchy"]
                cls.inputs[song] = ((timeline, controls["gimmick_data.gmk"], controls["laser_data.lsb"], hierarchy),
                                    {"audio_lead": lead, "tempos": tempos, "duration": 3600}, appeal)

    def schedule(self, song, **options):
        sources, timing, appeal = self.inputs[song]
        if options.pop("success", False):
            options.update(ending="success", appeal_frame=appeal)
        return laser.compile_schedule(*sources, **timing, **options)

    def test_success_ending_moves_only_the_last_0340_floor1_window(self):
        """D01: the (3, 2) group-0 cue after the switch frame 6256 lasts 1336 frames, not the (3, 1) 1325, so the
        last laserbeam_floor1 window ends 22.3 s after its onset instead of 22.117 s (E3's measurement); no other
        laser lane of the 4 songs changes."""
        for song in _REBUILD:
            with self.subTest(song=song):
                default, success = _spans(self.schedule(song)), _spans(self.schedule(song, success=True))
                if song != "0340":
                    self.assertEqual(success, default)
                    continue
                for name, spans in default.items():
                    if name.startswith("laserbeam_floor1#"):
                        self.assertEqual(spans[-1][1], 22.117)
                        self.assertEqual(success[name][-1][1], 22.3)
                        self.assertEqual(success[name][:-1], spans[:-1])
                        self.assertEqual(success[name][-1][0], spans[-1][0])
                    else:
                        self.assertEqual(success[name], spans)
        # On the BTL fire clock the same window is 22.299 s (onset and end on the BTL millisecond grid).
        btl = _spans(self.schedule("0340", success=True, clock="btl_fire", frame0="btl_window"))
        self.assertEqual(btl["laserbeam_floor1#1"][-1][1], 22.299)

    def test_engine_blink_of_the_rebuild_songs(self):
        """r18 section 5(b) item 2 as approved: 0540 (st004 preset 4, row value 1) strobes from its second fire,
        0550 (st001 preset 4, row value 5) blinks 5 on / 5 off from its second fire and keeps preset 5 (row 0)
        steady, 0340 (st019 presets 1 and 2, row 0) and 0510 (st011, no laser) do not change."""
        expected = {
            "0540": {"laserbeamA1": [0, 1], "laserbeamA2": [0, 1]},
            "0550": {"laserbeamA1": [0, 5, 5], "laserbeamA2": [0, 5, 5], "laserbeamD1": [0, 0, 0, 0],
                     "laserbeamD2": [0, 0, 0, 0]},
        }
        counters = {"0540": {"laserbeamA1": [0, 1438]}, "0550": {"laserbeamA1": [0, 880, 2638],
                                                                "laserbeamD1": [0, 442, 445, 448]}}
        for song in _REBUILD:
            with self.subTest(song=song):
                default = self.schedule(song)
                engine = self.schedule(song, success=True, **laser.ENGINE_LASER_OPTIONS)
                self.assertEqual(engine["presets"], default["presets"])
                self.assertEqual(engine["blink"], "engine")
                intervals = {row["name"]: [span["visibleInterval"] for span in row["spans"]]
                             for row in engine["emitters"]}
                if song == "0510":
                    self.assertEqual(engine["emitters"], [])
                elif song == "0340":
                    self.assertEqual(len(intervals), 12)
                    self.assertEqual({value for row in intervals.values() for value in row}, {0})
                    self.assertEqual({row["preset"]: engine["presets"][row["preset"]]["visibleInterval"]
                                      for row in engine["emitters"]}, {1: 0, 2: 0})
                else:
                    self.assertEqual(intervals, expected[song])
                    blink_phases = {row["name"]: [round(span["blinkPhase"] * 60, 6) for span in row["spans"]]
                                    for row in engine["emitters"]}
                    for name, counter in counters[song].items():
                        self.assertEqual(blink_phases[name], counter)
                # The blink rule only adds the blink fields: start, end and phase are those of the same clock.
                plain = self.schedule(song, success=True, **{**laser.ENGINE_LASER_OPTIONS, "blink": "preset"})
                self.assertEqual([[{key: span[key] for key in ("start", "end", "phase")} for span in row["spans"]]
                                  for row in engine["emitters"]], [row["spans"] for row in plain["emitters"]])
                # Without the clock options the spans are the default ones.
                nominal = self.schedule(song, blink="engine", invalid_preset="keep_previous")
                for row, base in zip(nominal["emitters"], default["emitters"], strict=True):
                    self.assertEqual([{key: span[key] for key in ("start", "end", "phase")} for span in row["spans"]],
                                     base["spans"])
        # 0540 laserbeamA1 second fire: shown on even counters, hidden on odd ones (n = 1).
        emitter = next(row for row in self.schedule("0540", **laser.ENGINE_LASER_OPTIONS)["emitters"]
                       if row["name"] == "laserbeamA1")
        preset = self.schedule("0540")["presets"][emitter["preset"]]
        span = emitter["spans"][1]
        times = [span["start"] + (frame + .5) / 60 for frame in range(4)]
        shown = [bool(laser.sample_preset(preset, laser.emitter_tick(emitter, time),
                                          interval=laser.span_interval(emitter, preset, span),
                                          blink_tick=laser.emitter_blink_tick(emitter, time))) for time in times]
        self.assertEqual(shown, [True, False, True, False])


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

    def test_op299_laser_records_have_valid_presets_and_the_r18_blink_rows(self):
        """Every op299 lane laser record (kind 2, record +0x0c == -1, group 0..6) of the 30 stages has an
        attachment and a valid standard preset, so LASER_INVALID_PRESET_RULE (CB10) changes no PS4 song; the rows
        with a non-zero blink value (row +0x18) are r18's Q2c list (st001/st017 preset 4 n = 5; st002/st003 preset 5,
        st004/st006/st013/st015 preset 4 and st005/st007/st009 presets 4 and 5, n = 1; st101's preset 2 is a typed
        op 2xx record, not an op299 lane)."""
        native = sifac_stage_source.decoder_modules()[0]
        blinking, count = {}, 0
        for path in sorted(Path(_STAGES).glob("st*.pac")):
            raw, _ = sifac_stage_source._read_pac(path, None)
            controls = sifac_stage_source._arc(sifac_stage_source._arc(raw, native)["data.pac"], native)
            table = (sifac_stage_lighting.parse_stage_laser_data(controls["laser_data.lsb"])["records"]
                     if "laser_data.lsb" in controls else [])
            for row in sifac_stage_cues.parse_gimmick_data(controls["gimmick_data.gmk"]):
                if row["kind"] != 2 or row["unknownIds"][2] != -1 or not 0 <= row["unknownIds"][1] <= 6:
                    continue
                count += 1
                self.assertTrue(row["attachment"], (path.stem, row["id"]))
                self.assertIsNotNone(row["index"], (path.stem, row["id"]))
                self.assertTrue(0 <= row["index"] < len(table) and "beam" in table[row["index"]], (path.stem, row["id"]))
                interval = table[row["index"]]["beam"]["visibleInterval"]
                if interval:
                    blinking.setdefault(path.stem, {})[row["index"]] = interval
        self.assertEqual(count, 38)
        self.assertEqual(blinking, {"st001": {4: 5}, "st002": {5: 1}, "st003": {5: 1}, "st004": {4: 1},
                                    "st005": {4: 1, 5: 1}, "st006": {4: 1}, "st007": {4: 1, 5: 1},
                                    "st009": {4: 1, 5: 1}, "st013": {4: 1}, "st015": {4: 1}, "st017": {4: 5}})


if __name__ == "__main__":
    unittest.main()
