"""SIFAC unit stage commands op 201-212 (research r11 ops2xx, r13 clock_fade / colorflag / stagepick): authored
fixtures, the original-song vectors and the original-data regressions."""
from collections import Counter
from fractions import Fraction
import math
import os
from pathlib import Path
import re
from struct import pack, pack_into, unpack
import unittest
import zipfile

from webtools.core import sifac_stage_unit_program as unit
from webtools.core.sifac_stage_unit_program import (blink_on, colour_clamp_of, colour_code, compile_unit_cues,
                                                    decode_unit_command, frames_to_milliseconds, kind3_fade_timeline,
                                                    palette_index, read_unit_fields, short_cue_threshold, stage_group,
                                                    stage_lanes, unit_cues, window_milliseconds)

try:
    from tests import sifac_unit_real_data as real
except ImportError:  # pragma: no cover - run from the tests folder
    import sifac_unit_real_data as real


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


def _btl(events, tracks):
    """events: (frame, duration, opcode, payload); tracks: (kind, id, [event positions]) with start and end refs."""
    offsets, blob = [], b""
    for frame, duration, opcode, payload in events:
        offsets.append(len(blob))
        blob += pack("<IIHHI", frame, duration, opcode, len(payload), 0) + payload
    table, references = [], []
    for kind, track_id, members in tracks:
        table.append(pack("<4I", kind, track_id, 2 * len(members), 8 * len(references)))
        for member in members:
            references += [pack("<2I", 1, offsets[member]), pack("<2I", 0, offsets[member])]
    return (pack("<4s5I", b"BTL\0", len(tracks), len(references), len(events), 0, 0)
            + b"".join(table) + b"".join(references) + blob)


def _branch(events_31, events_32=()):
    events = list(events_31) + list(events_32)
    tracks = [(3, 1, list(range(len(events_31))))]
    if events_32:
        tracks.append((3, 2, list(range(len(events_31), len(events)))))
    return _btl(events, tracks)


def _cue(name, unit_type, *, kind=1, sub_a=0, sub_b=0, colour=1, efx=0, lock=0, loop=1, clip=None,
         attachment=None, preset=-1):
    return {"id": 1, "name": name, "kind": kind, "clip": clip, "attachment": attachment,
            "index": None if preset == -1 else preset, "loopMode": loop, "unknownIds": [0, -1, unit_type],
            "unitFields": {"id": 1, "unitType": unit_type, "subA": sub_a, "subB": sub_b, "kind": kind,
                           "colourCode": colour, "laserPreset": preset, "efxId": efx, "loopByte": loop & 0xFF,
                           "colourLock": lock}}


def p201(unit_type, selector, colour, speed):
    return pack("<BBBxf", unit_type, selector, colour, speed)


def p_group(group):
    return bytes([group, 0, 0, 0])


def p_efx_sel(efx, selector, colour):  # 203, 204 (selector = group), 208
    return pack("<iBBxx", efx, selector, colour)


def p_efx(efx, colour):  # 205, 206
    return pack("<iBxxx", efx, colour)


def p210(a, b, sub_animation, speed, preset, interval, pattern, colours):
    return pack("<BBBxfii", a, b, sub_animation, speed, preset, interval) + bytes([pattern] + list(colours))


def p212(a, b, sub_animation, speed, mode, beat, period, fade_in, fade_out, pattern, colours):
    return (pack("<BBBxfBBxxibbB", a, b, sub_animation, speed, mode, beat, period, fade_in, fade_out, pattern)
            + bytes(colours) + b"\0\0")


COMMON = {"audio_lead": 2000, "tempos": [(0, 500000)], "source_id": "fx", "duration": 300}


def _acts(lanes):
    return [event for lane in lanes if lane["kind"] == "stage" for event in lane["events"]]


def _ledger(lanes):
    return [event["values"]["outcome"]["type"] for lane in lanes if lane["kind"] == "ledger"
            for event in lane["events"]]


class DecodeTests(unittest.TestCase):
    def test_types_and_fields_of_every_op(self):
        self.assertEqual(decode_unit_command(201, p201(5, 3, 14, .5)),
                         {"opcode": 201, "type": 5, "selectorB": 3, "colour": 14, "speed": .5})
        self.assertIsNone(decode_unit_command(201, p201(7, 0, 0, 1))["type"])
        self.assertEqual([decode_unit_command(202, p_group(g))["type"] for g in (0, 1, 11, 12)], [None, 61, 71, None])
        self.assertEqual([decode_unit_command(207, p_group(g))["type"] for g in (0, 1, 5, 6)], [None, 12, 16, None])
        self.assertEqual(decode_unit_command(203, p_efx_sel(205, 2, 13)),
                         {"opcode": 203, "type": 8, "efx": 205, "selectorA": 2, "colour": 13})
        self.assertEqual(decode_unit_command(208, p_efx_sel(-1, 4, 0))["type"], 11)
        self.assertEqual([decode_unit_command(204, p_efx_sel(0, g, 0))["type"] for g in (0, 1, 11, 12)],
                         [None, 45, 55, None])
        self.assertEqual(decode_unit_command(205, p_efx(1, 12)), {"opcode": 205, "type": 10, "efx": 1, "colour": 12})
        self.assertEqual(decode_unit_command(206, p_efx(0, 12))["type"], 33)
        laser = decode_unit_command(210, p210(1, 3, 2, .25, 4, -1, 4, range(11, 22)))
        self.assertEqual({key: laser[key] for key in ("type", "subAnimation", "speed", "laserPreset", "laserInterval",
                                                      "pattern", "colours")},
                         {"type": 24, "subAnimation": 2, "speed": .25, "laserPreset": 4, "laserInterval": -1,
                          "pattern": 4, "colours": list(range(11, 22))})
        spot = decode_unit_command(212, p212(0, 2, 1, .3, 3, 2, -1, -1, 5, 6, range(11, 22)))
        self.assertEqual({key: spot[key] for key in ("type", "blinkMode", "beatSelect", "period", "fadeIn", "fadeOut",
                                                     "pattern", "colours")},
                         {"type": 27, "blinkMode": 3, "beatSelect": 2, "period": -1, "fadeIn": -1, "fadeOut": 5,
                          "pattern": 6, "colours": list(range(11, 22))})
        for a, b in ((2, 0), (0, 4)):
            self.assertIsNone(decode_unit_command(210, p210(a, b, 0, 1, 0, -1, 1, [0] * 11))["type"])
            self.assertIsNone(decode_unit_command(212, p212(a, b, 0, 1, 0, 0, 0, 0, 0, 1, [0] * 11))["type"])
        self.assertEqual(decode_unit_command(209, b"anything"),
                         {"opcode": 209, "type": None, "noOp": True, "payloadSize": 8})
        self.assertEqual(decode_unit_command(211, b"")["payloadSize"], 0)

    def test_refuses_malformed_payloads(self):
        for opcode, size in unit.PAYLOAD_SIZES.items():
            for wrong in (size - 1, size + 1, 0):
                with self.assertRaisesRegex(ValueError, "Invalid SIFAC op %d payload" % opcode):
                    decode_unit_command(opcode, bytes(wrong))
        with self.assertRaisesRegex(ValueError, "Not a SIFAC unit"):
            decode_unit_command(299, bytes(8))
        raw = _branch([(60, 120, 201, p201(0, 0, 0, 1)), (90, 120, 212, bytes(31))])
        with self.assertRaisesRegex(ValueError, "op 212 payload"):
            compile_unit_cues(raw, [_cue("A", 0)], **COMMON)

    def test_colour_setter(self):
        clamp = {"locked": False, "clamp": None}
        self.assertEqual(colour_code(5, locked=True, clamp=None), (None, None))
        self.assertEqual([colour_code(code, **clamp)[0] for code in (0, 1, 2, 10, 11, 19, 22, 255)],
                         [0, 1, 0, 0, 11, 19, 0, 0])
        self.assertEqual(colour_code(20, **clamp), (None, {"type": "colour_clamp_unproven", "code": 20, "narrow": 0,
                                                            "wide": 20}))
        self.assertEqual([colour_code(21, locked=False, clamp=c)[0] for c in (19, 21)], [0, 21])


class WindowTests(unittest.TestCase):
    def test_threshold_f32_milliseconds_and_short_cue(self):
        self.assertEqual(short_cue_threshold([(0, 500000)]), 7)
        self.assertEqual(short_cue_threshold([(0, 352941), (2_000_000, 400000)]), 5)
        with self.assertRaisesRegex(ValueError, "first 16th note"):
            short_cue_threshold([(0, 500000), (100_000, 400000)])
        self.assertEqual(frames_to_milliseconds(1926), 32099)  # 1926 * 1000 // 60 is 32100
        self.assertEqual(frames_to_milliseconds(1356), 22600)
        raw = _branch([(600, 7, 201, p201(0, 0, 0, 1)), (1200, 8, 201, p201(0, 0, 0, 1)),
                       (1800, 1926, 201, p201(0, 0, 0, 1))])
        short, long_, f32 = _acts(compile_unit_cues(raw, [_cue("A", 0)], **COMMON))
        self.assertEqual((short["values"]["shortCue"], short["values"]["windowMilliseconds"]), (True, 34))
        self.assertAlmostEqual(short["duration"], .034)
        self.assertEqual((long_["values"]["shortCue"], long_["values"]["windowMilliseconds"]), (False, 133 + 34))
        self.assertAlmostEqual(f32["values"]["windowStop"], 2 + (30000 + 32099 + 34) / 1000)

    def test_frame_zero_window_is_absolute_on_the_timeline_clock(self):
        raw = _branch([(0, 600, 201, p201(0, 0, 0, 1))])
        event, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **COMMON))
        self.assertEqual(event["start"], 0)
        self.assertAlmostEqual(event["duration"], 2 + 10.034)

    def test_capped_at_duration_and_after_end_is_recorded(self):
        raw = _branch([(600, 1200, 201, p201(0, 0, 0, 1)), (60 * 400, 60, 201, p201(0, 0, 0, 1))])
        lanes = compile_unit_cues(raw, [_cue("A", 0)], **{**COMMON, "duration": 15})
        event, = _acts(lanes)
        self.assertAlmostEqual(event["start"] + event["duration"], 15)
        self.assertEqual(_ledger(lanes), ["after_soundtrack_end"])


class BranchTests(unittest.TestCase):
    raw = _branch([(0, 300, 201, p201(0, 0, 11, 1)), (600, 300, 201, p201(0, 0, 12, 1)),
                   (1200, 300, 201, p201(0, 0, 13, 1))],
                  [(600, 300, 201, p201(0, 0, 14, 1)), (1200, 300, 201, p201(0, 0, 15, 1))])

    def colours(self, lanes):
        return [(e["values"]["track"][1], e["values"]["colourCode"]) for e in _acts(lanes)]

    def test_latch_off_replays_track_one(self):
        lanes = compile_unit_cues(self.raw, [_cue("A", 0)], **COMMON)
        self.assertEqual(self.colours(lanes), [(1, 11), (1, 12), (1, 13)])
        self.assertEqual(_ledger(lanes), ["branch_not_selected"] * 2)

    def test_latch_on_switches_at_the_first_success_frame(self):
        lanes = compile_unit_cues(self.raw, [_cue("A", 0)], **COMMON, track="success_latch_on")
        self.assertEqual(self.colours(lanes), [(1, 11), (2, 14), (2, 15)])
        self.assertEqual(_ledger(lanes), ["skipped_after_latch"] * 2)

    def test_explicit_latch_frame(self):
        lanes = compile_unit_cues(self.raw, [_cue("A", 0)], **COMMON, track="success_latch_on", latch_frame=1200)
        self.assertEqual(self.colours(lanes), [(1, 11), (1, 12), (2, 15)])
        self.assertEqual(sorted(_ledger(lanes)), ["branch_before_latch", "skipped_after_latch"])

    def test_refusals(self):
        cues = [_cue("A", 0)]
        with self.assertRaisesRegex(ValueError, "latch frame"):
            compile_unit_cues(self.raw, cues, **COMMON, latch_frame=600)
        with self.assertRaisesRegex(ValueError, "branch"):
            compile_unit_cues(self.raw, cues, **COMMON, track=(3, 2))
        only_one = _branch([(0, 300, 201, p201(0, 0, 11, 1))])
        with self.assertRaisesRegex(ValueError, r"branch track \(3,2\)"):
            compile_unit_cues(only_one, cues, **COMMON, track="success_latch_on")
        other = _btl([(0, 300, 201, p201(0, 0, 11, 1))], [(3, 2, [0])])
        with self.assertRaisesRegex(ValueError, r"branch track \(3,1\)"):
            compile_unit_cues(other, cues, **COMMON)
        with self.assertRaisesRegex(ValueError, "no unit stage commands"):
            compile_unit_cues(_branch([(0, 300, 299, bytes(8))]), cues, **COMMON)
        with self.assertRaisesRegex(ValueError, "unit fields"):
            compile_unit_cues(self.raw, [{**cues[0], "unitFields": None}], **COMMON)
        with self.assertRaisesRegex(ValueError, "no gimmick"):
            compile_unit_cues(self.raw, [_cue("B", 3)], **COMMON)

    def test_other_tracks_no_ops_and_out_of_range_are_recorded(self):
        raw = _btl([(0, 300, 201, p201(0, 0, 11, 1)), (60, 30, 209, b""), (90, 30, 201, p201(9, 0, 0, 1)),
                    (120, 30, 207, p_group(4)), (150, 30, 201, p201(0, 0, 0, 1))],
                   [(3, 1, [0, 1, 2, 3]), (7, 1, [4])])
        lanes = compile_unit_cues(raw, [_cue("A", 0)], **COMMON)
        self.assertEqual(len(_acts(lanes)), 1)
        self.assertEqual(sorted(_ledger(lanes)), ["listener_no_op", "no_stage_target", "not_a_stage_branch_track",
                                                  "type_out_of_range"])
        self.assertEqual(lanes[-1]["kind"], "ledger")
        self.assertEqual(lanes[-1]["sourceFormat"], "sifac-stage-unit-ledger")


class ManagerTests(unittest.TestCase):
    def test_op201_selector_restart_and_deselect(self):
        cues = [_cue("all", 5, sub_b=0), _cue("three", 5, sub_b=3, colour=1), _cue("four", 5, sub_b=4),
                _cue("locked", 5, sub_b=3, lock=1, colour=11), _cue("other", 6)]
        raw = _branch([(600, 600, 201, p201(5, 4, 12, .5)), (720, 600, 201, p201(5, 3, 0, 1.5)),
                       (900, 600, 201, p201(5, 9, 13, 1))])
        lanes = compile_unit_cues(raw, cues, **COMMON)
        rows = {lane["label"]: lane["events"] for lane in lanes if lane["kind"] == "stage"}
        self.assertEqual(set(rows), {"all", "three", "four", "locked"})
        first, second, third = rows["all"]
        self.assertEqual([e["values"]["endRule"] for e in rows["all"]],
                         ["stopped_by_restart", "stopped_by_restart", "window"])
        self.assertAlmostEqual(first["duration"], 2)
        self.assertEqual((first["values"]["gimmickSpeed"], first["values"]["colourCode"]), (.5, 12))
        four, = rows["four"]
        self.assertEqual(four["values"]["endRule"], "stopped_by_deselect")
        self.assertAlmostEqual(four["duration"], 2)
        three, = rows["three"]
        self.assertEqual((three["values"]["colourCode"], three["values"]["gimmickSpeed"]), (0, 1.5))
        self.assertEqual(three["values"]["endRule"], "stopped_by_deselect")
        locked, = rows["locked"]
        self.assertEqual((locked["values"]["colourCode"], locked["values"]["colourLocked"]), (11, True))
        self.assertEqual(third["values"]["sourceCueOrder"], [2, 0])

    def test_no_member_selected_still_stops_running_members(self):
        cues = [_cue("one", 0, sub_b=1), _cue("two", 0, sub_b=2)]
        raw = _branch([(600, 600, 201, p201(0, 1, 0, 1)), (660, 600, 201, p201(0, 3, 0, 1))])
        lanes = compile_unit_cues(raw, cues, **COMMON)
        event, = _acts(lanes)
        self.assertEqual(event["values"]["endRule"], "stopped_by_deselect")
        self.assertAlmostEqual(event["duration"], 1)
        self.assertEqual(lanes[-1]["events"][0]["values"]["outcome"], {"type": "no_member_selected", "members": [0, 1]})

    def test_efx_ops_selectors_and_defaults(self):
        cues = [_cue("monitor1", 11, kind=6, sub_a=1, efx=180, colour=0),
                _cue("monitor2", 11, kind=6, sub_a=2, efx=181),
                _cue("fog", 8, kind=4, sub_a=5, efx=205), _cue("fogAll", 8, kind=1, sub_a=0, efx=0),
                _cue("confetti", 10, kind=4, efx=203), _cue("sparkle", 33, kind=4, efx=7), _cue("g45", 45, kind=4)]
        raw = _branch([(600, 60, 208, p_efx_sel(184, 1, 0)), (700, 60, 203, p_efx_sel(205, 5, 12)),
                       (800, 60, 205, p_efx(0, 20)), (900, 60, 206, p_efx(9, 11)),
                       (1000, 60, 204, p_efx_sel(3, 1, 15))])
        lanes = compile_unit_cues(raw, cues, **COMMON, colour_clamp=21)
        values = {e["label"]: e["values"] for e in _acts(lanes)}
        self.assertNotIn("monitor2", values)
        self.assertEqual((values["monitor1"]["efxId"], values["monitor1"]["colourCode"]), (184, 0))
        self.assertEqual((values["fog"]["efxId"], values["fog"]["colourCode"]), (205, 12))
        self.assertEqual(values["fogAll"]["outcomes"],
                         [{"type": "efx_override_without_spawn", "efxId": 205, "kind": 1}])
        self.assertEqual((values["confetti"]["efxId"], values["confetti"]["colourCode"]), (203, 20))
        self.assertEqual((values["sparkle"]["efxId"], values["sparkle"]["colourCode"]), (9, 11))
        self.assertEqual((values["g45"]["efxId"], values["g45"]["colourCode"]), (3, 15))
        for row in values.values():
            self.assertEqual(row["gimmickSpeed"], 1.0)

    def test_group_restart_ops_use_record_defaults(self):
        cues = [_cue("a", 14, colour=16, clip="take", loop=1), _cue("b", 61, kind=4, efx=3)]
        raw = _branch([(600, 60, 207, p_group(3)), (700, 60, 202, p_group(1))])
        a, b = _acts(compile_unit_cues(raw, cues, **COMMON, take_names=["take"]))
        self.assertEqual((a["values"]["colourCode"], a["values"]["gimmickSpeed"], a["values"]["animationTake"]),
                         (16, 1.0, "take"))
        self.assertEqual((b["values"]["opcode"], b["values"]["colourCode"]), (202, 1))
        self.assertNotIn("efxId", b["values"])

    def test_unresolved_wide_colour_is_typed(self):
        raw = _branch([(600, 60, 201, p201(0, 0, 21, 1))])
        event, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **COMMON))
        self.assertIsNone(event["values"]["colourCode"])
        self.assertEqual(event["values"]["outcomes"], [{"type": "colour_clamp_unproven", "code": 21, "narrow": 0,
                                                         "wide": 21, "field": "colourCode"}])


class LaserTests(unittest.TestCase):
    def test_ray_patterns_count_preset_and_outcomes(self):
        colours = list(range(11, 22))
        expected = {1: [11] * 11, 2: colours, 7: colours, 3: [11, 11, 11, 12, 12, 12, 13, 13, 13, 14, 14],
                    4: [11, 12, 13] * 3 + [11, 12], 5: [11] * 4 + [12] * 4 + [13] * 3, 6: [11, 12] * 5 + [11]}
        counts = {1: 9, 2: 9, 3: 9, 4: 9, 5: 8, 6: 8, 7: 11}
        cues = [_cue("beam", 19, kind=2, sub_a=1, attachment="anchor", preset=2), _cue("noanchor", 19, kind=2),
                _cue("locked", 19, kind=2, attachment="anchor2", lock=1, preset=1)]
        for pattern, rays in expected.items():
            raw = _branch([(600, 60, 210, p210(0, 2, 0, .5, 4, -1, pattern, colours))])
            beam, noanchor, locked = _acts(compile_unit_cues(raw, cues, **COMMON, laser_presets=40, colour_clamp=21))
            self.assertEqual(beam["values"]["rayColourCodes"], rays)
            self.assertEqual(beam["values"]["rayCount"], counts[pattern])
            self.assertEqual((beam["values"]["laserIndex"], beam["values"]["laserPreset"],
                              beam["values"]["gimmickSpeed"], beam["values"]["laserIntervalOverride"]),
                             (4, 4, .5, None))
            self.assertEqual(beam["values"]["outcomes"], [])
            self.assertEqual(noanchor["values"]["outcomes"], [{"type": "laser_without_attachment"}])
            self.assertEqual(locked["values"]["rayColourCodes"], [0] * 11)
            self.assertIs(locked["values"]["colourLocked"], True)
            self.assertNotIn("colourLocked", beam["values"])
        raw = _branch([(600, 60, 210, p210(0, 2, 2, 1, -1, 19, 1, colours)),
                       (700, 60, 210, p210(0, 2, 0, 1, 40, -1, 1, [21] * 11))])
        first, second = [e for e in _acts(compile_unit_cues(raw, cues[:1], **COMMON, laser_presets=40))]
        self.assertNotIn("laserIndex", first["values"])
        self.assertEqual(first["values"]["laserIntervalOverride"], 19)
        self.assertEqual([o["type"] for o in first["values"]["outcomes"]],
                         ["laser_interval_override_unproven", "sub_animation_unresolved", "laser_preset_stale"])
        self.assertEqual([o["type"] for o in second["values"]["outcomes"]],
                         ["colour_clamp_unproven"] * 11 + ["laser_preset_stale"])
        self.assertEqual(second["values"]["rayColourCodes"], [None] * 11)

    def test_laser_clip_in_is_wall_time(self):
        raw = _branch([(600, 120, 210, p210(0, 0, 0, .5, 1, -1, 1, [11] * 11)),
                       (900, 120, 210, p210(0, 0, 0, .5, 1, -1, 1, [11] * 11))])
        first, second = _acts(compile_unit_cues(raw, [_cue("beam", 17, kind=2, attachment="a")], **COMMON))
        self.assertEqual(first["values"]["clipIn"], 0)
        self.assertAlmostEqual(second["values"]["clipIn"], first["duration"])


class SpotlightTests(unittest.TestCase):
    def spots(self, pattern, *, count=12):
        cues = [_cue(f"s{a}", 25, kind=3, sub_a=a) for a in range(count + 1)]
        raw = _branch([(600, 600, 212, p212(0, 0, 0, 1, 0, 0, 0, -1, -1, pattern, range(11, 22)))])
        return [e["values"]["colourCode"] for e in _acts(compile_unit_cues(raw, cues, **COMMON, colour_clamp=21))]

    def test_colour_by_pattern_and_sub_a(self):
        sub_a_zero = 11
        self.assertEqual(self.spots(1), [11] * 13)
        self.assertEqual(self.spots(3), [11] * 13)
        self.assertEqual(self.spots(2), [sub_a_zero] + list(range(11, 22)) + [11])  # subA 12: k = 11 > 10
        self.assertEqual(self.spots(7), [sub_a_zero] + list(range(11, 22)) + [11])
        self.assertEqual(self.spots(4), [sub_a_zero] + [11, 12, 13] * 4)
        self.assertEqual(self.spots(6), [sub_a_zero] + [11, 12] * 6)

    def test_fades_period_mode_and_kind3_outcome(self):
        cues = [_cue("spot", 26, kind=3, sub_a=1)]
        tempos = [(0, 352941), (40_000_000, 500000)]
        raw = _branch([(600, 600, 212, p212(0, 1, 2, .3, 1, 1, -1, -1, -1, 1, [13] * 11)),
                       (1200, 600, 212, p212(0, 1, 0, 1, 2, 0, 22, 7, 5, 1, [13] * 11)),
                       (1800, 600, 212, p212(0, 1, 0, 1, 4, 2, -1, 2, 2, 1, [13] * 11)),
                       (3000, 600, 212, p212(0, 1, 0, 1, 3, 0, -1, 0, 0, 1, [13] * 11))])
        first, second, third, fourth = [e["values"] for e in _acts(compile_unit_cues(raw, cues, **{**COMMON,
                                                                                                    "tempos": tempos}))]
        self.assertEqual({k: first[k] for k in ("fadeInFrames", "fadeOutFrames", "blinkPeriodFrames", "blinkMode",
                                                "blinkPeriodSource", "subAnimation", "gimmickSpeed", "expiry")},
                         {"fadeInFrames": 0.0, "fadeOutFrames": 8.0, "blinkPeriodFrames": 42, "blinkMode": 1,
                          "blinkPeriodSource": "bpm", "subAnimation": 2, "gimmickSpeed": _f32(.3),
                          "expiry": "fade_out_state3"})
        self.assertEqual(first["outcomes"], [{"type": "sub_animation_unresolved", "slot": 2},
                                             {"type": "kind3_clip_time_fade_driven"}])
        self.assertEqual((second["fadeInFrames"], second["fadeOutFrames"], second["blinkPeriodFrames"],
                          second["blinkPeriodSource"], second["blinkMode"]), (7.0, 5.0, 22, "explicit", 2))
        self.assertEqual((third["blinkPeriodFrames"], third["blinkMode"]), (round(14400 / (60 / .352941)), 0))
        self.assertEqual(fourth["blinkPeriodFrames"], 30)  # 3600 / 120 BPM after the tempo change
        self.assertEqual(second["outcomes"], [{"type": "kind3_clip_time_fade_driven"}])

    def test_blink_states(self):
        runs = lambda mode, period, sub_a: [blink_on(mode, period, sub_a, t) for t in (0, 41, 42, 83, 84)]
        self.assertEqual(runs(1, 42, 1), [True, True, False, False, True])
        self.assertEqual(runs(2, 42, 1), [False, False, True, True, False])
        self.assertEqual(runs(2, 42, 2), [True, True, False, False, True])
        self.assertEqual([blink_on(3, 22, 2, t) for t in (0, 43, 44)], [False, False, True])
        self.assertEqual([blink_on(m, 0, 1, 5) for m in (0, 1)], [True, False])


class TakeTests(unittest.TestCase):
    def test_clip_in_follows_gimmick_speed_and_loop_low_byte(self):
        cues = [_cue("loop", 0, clip="t", loop=0x103), _cue("once", 1, clip="t", loop=0),
                _cue("l2", 2, clip="t", loop=2),
                _cue("missing", 3, clip="gone")]
        raw = _branch([(600, 120, 201, p201(0, 0, 0, .5)), (900, 120, 201, p201(0, 0, 0, 2)),
                       (600, 120, 201, p201(1, 0, 0, .5)), (900, 120, 201, p201(1, 0, 0, 2)),
                       (600, 60, 201, p201(2, 0, 0, 1)), (600, 60, 201, p201(3, 0, 0, 1))])
        lanes = compile_unit_cues(raw, cues, **COMMON, take_names=["t"])
        rows = {lane["label"]: [e["values"] for e in lane["events"]] for lane in lanes if lane["kind"] == "stage"}
        self.assertEqual([(v["repeat"], v["expiry"]) for v in rows["loop"]], [(True, "stop")] * 2)
        self.assertEqual(rows["loop"][0]["clipIn"], 0)
        self.assertAlmostEqual(rows["loop"][1]["clipIn"], 2.034 * .5)
        self.assertEqual([(v["repeat"], v["clipIn"], v["expiry"]) for v in rows["once"]],
                         [(False, 0, "fade_out_state2")] * 2)
        self.assertNotIn("animationTake", rows["l2"][0])
        self.assertEqual(rows["l2"][0]["outcomes"], [{"type": "loop_mode_2_take_lane_only"}])
        self.assertEqual(rows["missing"][0]["outcomes"], [{"type": "take_not_available", "clip": "gone"}])


def _gimmick_table():
    data = bytearray(304)
    data[:4] = b"BLBN"
    pack_into("<4sIIQQII", data, 12, b"SYM\0", 24, 0x40000, 64, 288, 0, 224)
    data.extend(b"spot\0beam\0")
    data[288:304] = b"s_gimmick_datas\0"
    pack_into("<IiiiHH", data, 64, 3, 0, -1, 25, 2, 0)
    pack_into("<QI", data, 64 + 0x18, 304, 3)
    pack_into("<B", data, 64 + 0x30, 13)
    pack_into("<i", data, 64 + 0x40, -1)
    pack_into("<i", data, 64 + 0x58, 0)
    pack_into("<BBBB", data, 64 + 0x68, 1, 1, 1, 0)
    pack_into("<IiiiHH", data, 176, 4, 1, 2, -1, 0, 5)
    pack_into("<QI", data, 176 + 0x18, 309, 2)
    pack_into("<i", data, 176 + 0x40, 7)
    pack_into("<i", data, 176 + 0x58, 180)
    return data


class UnitFieldTests(unittest.TestCase):
    def test_reads_unit_fields_next_to_the_descriptors(self):
        data = bytes(_gimmick_table())
        self.assertEqual(read_unit_fields(data), [
            {"id": 3, "unitType": 25, "subA": 2, "subB": 0, "kind": 3, "colourCode": 13, "laserPreset": -1,
             "efxId": 0, "loopByte": 1, "colourLock": 1},
            {"id": 4, "unitType": -1, "subA": 0, "subB": 5, "kind": 2, "colourCode": 0, "laserPreset": 7,
             "efxId": 180, "loopByte": 0, "colourLock": 0}])
        spot, beam = unit_cues(data)
        self.assertEqual((spot["name"], spot["unitFields"]["subA"], beam["unitFields"]["efxId"]), ("spot", 2, 180))

    def test_rejects_a_partial_table(self):
        data = _gimmick_table()
        pack_into("<I", data, 44, 223)
        with self.assertRaisesRegex(ValueError, "Invalid .* table"):
            read_unit_fields(bytes(data))


SPOT_TAKES = {"take_names": ["spot_04", "spot_01", "spot_02", "ansk_", "ansk_01", "beam_01"], "anmt_takes": ["spot_04"],
              "take_fps": {name: 60.0 for name in ("spot_04", "spot_01", "spot_02", "ansk_", "ansk_01", "beam_01")},
              "take_end_frames": {"spot_04": 2.0, "spot_01": 240.0, "spot_02": 240.0, "ansk_": 240.0, "ansk_01": 240.0,
                                  "beam_01": 240.0}}
ENGINE = {"rate": "engine_double", "kind3": "fade_driven", **SPOT_TAKES}


def _value(keys, time):
    """The value of [time, value] keys (linear between keys) at a lane time inside them."""
    if len(keys) == 1 and abs(keys[0][0] - time) < 1e-9:
        return keys[0][1]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if t0 - 1e-9 <= time <= t1 + 1e-9:
            return v0 if t1 == t0 else v0 + (v1 - v0) * (time - t0) / (t1 - t0)
    raise AssertionError(f"{time} is outside the keys")


def _spot(**options):
    return _cue("spot", 25, kind=3, sub_a=1, clip="spot_", loop=0, **options)


class DispatchWindowTests(unittest.TestCase):
    """r13 K11 as corrected by its verifier: short cues, late dispatch and the dispatch bound."""

    TV5 = {**COMMON, "tempos": [(0, 425531)]}  # threshold 6, like song 1030

    def test_late_short_cue_ends_one_ms_plus_pad_after_dispatch(self):
        self.assertEqual(window_milliseconds(78450, 0, 78460), (1, 78495))
        self.assertEqual(window_milliseconds(78450, 0, 78450), (0, 78484))
        self.assertEqual(window_milliseconds(78450, 10000, 78460), (9990, 88484))
        self.assertEqual(window_milliseconds(78450, 10000, 78440), (10000, 88474))
        raw = _branch([(4707, 6, 201, p201(0, 0, 0, 1))])
        default, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **self.TV5))
        late, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **self.TV5, dispatch_delay_ms=10))
        self.assertEqual(frames_to_milliseconds(4707), 78450)
        self.assertAlmostEqual(default["values"]["windowStop"], 2 + 78.484)
        self.assertEqual((default["values"]["windowMilliseconds"], default["values"]["dispatchDelayMilliseconds"]),
                         (34, 0))
        self.assertAlmostEqual(late["values"]["windowStop"], 2 + 78.495)
        self.assertEqual(late["values"]["windowMilliseconds"], 35)
        for event in (default, late):
            low, high = event["values"]["windowStopRange"]
            self.assertAlmostEqual(low, 2 + (78450 - 17 + 34) / 1000)
            self.assertAlmostEqual(high, 2 + (78450 + 17 + 1 + 34) / 1000)

    def test_late_long_cue_keeps_its_absolute_end(self):
        raw = _branch([(4707, 600, 201, p201(0, 0, 0, 1))])
        default, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **self.TV5))
        late, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **self.TV5, dispatch_delay_ms=10))
        early, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **self.TV5, dispatch_delay_ms=-5))
        self.assertAlmostEqual(default["values"]["windowStop"], 2 + 88.484)
        self.assertAlmostEqual(late["values"]["windowStop"], 2 + 88.484)
        self.assertEqual(late["values"]["windowMilliseconds"], 9990 + 34)
        self.assertAlmostEqual(early["values"]["windowStop"], 2 + 88.479)
        self.assertEqual([round(t, 6) for t in default["values"]["windowStopRange"]], [90.467, 90.484])

    def test_dispatch_options_are_checked(self):
        raw = _branch([(600, 60, 201, p201(0, 0, 0, 1))])
        for delay in (18, -18, 1.0, True):
            with self.assertRaisesRegex(ValueError, "dispatch delay of -17..17"):
                compile_unit_cues(raw, [_cue("A", 0)], **COMMON, dispatch_delay_ms=delay)
        with self.assertRaisesRegex(ValueError, "first-update order"):
            compile_unit_cues(raw, [_cue("A", 0)], **COMMON, first_update="before")


class ColourTests(unittest.TestCase):
    """r13 colorflag C1-C5 and C8: the setter limit and the palette index follow the stage group."""

    def test_setter_and_palette_vectors_of_every_group(self):
        mapped = {0: {1: "controller", **{code: code - 10 for code in range(11, 20)}},
                  1: {1: "controller", **{code: code for code in range(11, 20)}, 20: 21, 21: 22}}
        mapped[2] = mapped[1]
        self.assertEqual([colour_clamp_of(group) for group in (0, 1, 2)], [19, 21, 21])
        for group in (0, 1, 2):
            for code in list(range(26)) + [255]:
                stored, outcome = colour_code(code, locked=False, clamp=colour_clamp_of(group))
                kept = code == 1 or 11 <= code <= colour_clamp_of(group)
                self.assertEqual((stored, outcome), (code if kept else 0, None))
                self.assertEqual(palette_index(stored, group), mapped[group].get(code, 0), (group, code))
        with self.assertRaisesRegex(ValueError, "stage group"):
            palette_index(11, 3)

    def test_stage_group_sets_the_clamp_and_the_palette(self):
        raw = _branch([(600, 60, 201, p201(0, 0, 20, 1)), (700, 60, 201, p201(0, 0, 1, 1))])
        cues = [_cue("A", 0)]
        group1 = [e["values"] for e in _acts(compile_unit_cues(raw, cues, **COMMON, stage_group=1))]
        self.assertEqual([(v["colourCode"], v["paletteIndex"], v["outcomes"]) for v in group1],
                         [(20, 21, []), (1, "controller", [])])
        group0 = [e["values"] for e in _acts(compile_unit_cues(raw, cues, **COMMON, stage_group=0))]
        self.assertEqual([(v["colourCode"], v["paletteIndex"]) for v in group0], [(0, 0), (1, "controller")])
        default = [e["values"] for e in _acts(compile_unit_cues(raw, cues, **COMMON))]
        self.assertNotIn("paletteIndex", default[0])
        self.assertEqual(default[0]["outcomes"][0]["type"], "colour_clamp_unproven")
        laser = _branch([(600, 60, 210, p210(0, 2, 0, 1, 1, -1, 2, range(11, 22)))])
        beam, = _acts(compile_unit_cues(laser, [_cue("beam", 19, kind=2, attachment="a", preset=1)], **COMMON,
                                        stage_group=2))
        self.assertEqual(beam["values"]["rayPaletteIndices"], list(range(11, 20)) + [21, 22])
        self.assertEqual(beam["values"]["paletteIndex"], "controller")
        locked, = _acts(compile_unit_cues(laser, [_cue("beam", 19, kind=2, attachment="a", lock=1, colour=13)],
                                          **COMMON, stage_group=1))
        self.assertEqual((locked["values"]["colourLocked"], locked["values"]["paletteIndex"],
                          locked["values"]["rayPaletteIndices"]), (True, 13, [0] * 11))

    def test_colour_options_are_checked(self):
        raw = _branch([(600, 60, 201, p201(0, 0, 20, 1))])
        for clamp in (21.0, 19.0, True, 20):
            with self.assertRaisesRegex(ValueError, "colour clamp \\(the int"):
                compile_unit_cues(raw, [_cue("A", 0)], **COMMON, colour_clamp=clamp)
        for group in (3, -1, 1.0, True, "1"):
            with self.assertRaisesRegex(ValueError, "stage group"):
                compile_unit_cues(raw, [_cue("A", 0)], **COMMON, stage_group=group)
        with self.assertRaisesRegex(ValueError, "contradicts"):
            compile_unit_cues(raw, [_cue("A", 0)], **COMMON, stage_group=1, colour_clamp=19)
        event, = _acts(compile_unit_cues(raw, [_cue("A", 0)], **COMMON, stage_group=0, colour_clamp=19))
        self.assertEqual(event["values"]["colourCode"], 0)

    def test_stage_group_of_a_stage(self):
        self.assertEqual([stage_group(stage) for stage in ("st001", "st009", "st011", "st019", "st101", "st102", 112,
                                                            "st301", 312)], [0, 0, 0, 0, 1, 1, 1, 2, 2])
        for stage in ("st010", "st020", "st113", "st300", 10, "102", "stage102", True, None):
            with self.assertRaisesRegex(ValueError, "stage id"):
                stage_group(stage)


class TempoSourceTests(unittest.TestCase):
    def test_auto_periods_name_their_tempo_and_disagreeing_maps_are_typed(self):
        raw = _branch([(600, 600, 212, p212(0, 0, 0, 1, 1, 0, -1, 0, -1, 1, [11] * 11)),
                       (1800, 600, 212, p212(0, 0, 0, 1, 1, 0, 20, 0, -1, 1, [11] * 11))])
        auto, explicit = [e["values"] for e in _acts(compile_unit_cues(raw, [_spot()], **COMMON))]
        self.assertEqual((auto["blinkTempoMicroseconds"], auto["blinkTempoSource"], auto["blinkPeriodFrames"]),
                         (500000, "tempos", 30))
        self.assertNotIn("blinkTempoSource", explicit)
        named, explicit = [e["values"] for e in _acts(compile_unit_cues(
            raw, [_spot()], **COMMON, tempo_source="score_x_00_a_ch1.scd", tempo_maps_agree=False))]
        self.assertIn({"type": "blink_period_tempo_map_disagrees", "tempoMicroseconds": 500000,
                       "tempoSource": "score_x_00_a_ch1.scd"}, named["outcomes"])
        self.assertNotIn("blink_period_tempo_map_disagrees", [o["type"] for o in explicit["outcomes"]])
        agreed, _ = [e["values"] for e in _acts(compile_unit_cues(raw, [_spot()], **COMMON, tempo_maps_agree=True))]
        self.assertNotIn("blink_period_tempo_map_disagrees", [o["type"] for o in agreed["outcomes"]])
        for value in ("no", 0):
            with self.assertRaisesRegex(ValueError, "tempo maps agree"):
                compile_unit_cues(raw, [_spot()], **COMMON, tempo_maps_agree=value)
        with self.assertRaisesRegex(ValueError, "tempo source with a string"):
            compile_unit_cues(raw, [_spot()], **COMMON, tempo_source=1)


class LedgerTests(unittest.TestCase):
    def test_stage_lanes_drop_the_ledger_and_no_ops_record_their_size(self):
        raw = _branch([(0, 300, 201, p201(0, 0, 11, 1)), (60, 30, 209, b"\1\2\3"), (90, 30, 211, b"")])
        lanes = compile_unit_cues(raw, [_cue("A", 0)], **COMMON)
        self.assertEqual([lane["kind"] for lane in lanes], ["stage", "ledger"])
        self.assertEqual([lane["kind"] for lane in stage_lanes(lanes)], ["stage"])
        self.assertEqual([(e["values"]["opcode"], e["values"]["payloadSize"]) for e in lanes[-1]["events"]],
                         [(209, 3), (211, 0)])

    def test_default_options_add_no_r13_values(self):
        raw = _branch([(600, 60, 201, p201(0, 0, 12, .5)), (700, 120, 212, p212(0, 0, 2, 1, 0, 0, 0, -1, -1, 1,
                                                                                 [11] * 11)),
                       (800, 60, 210, p210(0, 2, 1, 1, 1, -1, 2, range(11, 22)))])
        cues = [_cue("take", 0, clip="t"), _spot(), _cue("beam", 19, kind=2, attachment="a", clip="beam_", preset=1)]
        for event in _acts(compile_unit_cues(raw, cues, **COMMON, take_names=["t", "spot_04", "spot_02"])):
            self.assertFalse({"paletteIndex", "speed", "fadeValueKeys", "subAnimationTake", "kind3Clip",
                              "rayPaletteIndices"} & set(event["values"]), event["label"])


class EngineRateTests(unittest.TestCase):
    """r13 K4 through sifac_stage_program.ENGINE_RATE_RULE."""

    def test_take_time_runs_at_twice_the_gimmick_speed(self):
        cues = [_cue("loop", 0, clip="t", loop=0x103), _cue("fx", 1, kind=4, clip="t", loop=1)]
        raw = _branch([(600, 120, 201, p201(0, 0, 0, .5)), (900, 120, 201, p201(0, 0, 0, 2)),
                       (600, 120, 201, p201(1, 0, 0, 1))])
        unit_rate = {lane["label"]: [e["values"] for e in lane["events"]]
                     for lane in stage_lanes(compile_unit_cues(raw, cues, **COMMON, take_names=["t"]))}
        engine = {lane["label"]: [e["values"] for e in lane["events"]]
                  for lane in stage_lanes(compile_unit_cues(raw, cues, **COMMON, take_names=["t"],
                                                            rate="engine_double"))}
        self.assertNotIn("animationTake", unit_rate["fx"][0])
        self.assertEqual([(v["speed"], v["clipIn"]) for v in engine["loop"]][0], (1.0, 0))
        self.assertEqual(engine["loop"][1]["speed"], 4.0)
        self.assertAlmostEqual(engine["loop"][1]["clipIn"], 2 * unit_rate["loop"][1]["clipIn"])
        self.assertAlmostEqual(engine["loop"][1]["clipIn"], 2 * 2.034 * .5)
        self.assertEqual((engine["fx"][0]["animationTake"], engine["fx"][0]["speed"]), ("t", 2.0))
        with self.assertRaisesRegex(ValueError, "take rate rule"):
            compile_unit_cues(raw, cues, **COMMON, rate="double")

    def test_engine_clip_lookup_resolves_substrings_in_archive_order(self):
        raw = _branch([(600, 120, 201, p201(0, 0, 0, 1))])
        cues = [_cue("glow", 0, clip="101_starglow", loop=1)]
        names = {"take_names": ["101_starglow_01"]}
        exact, = _acts(compile_unit_cues(raw, cues, **COMMON, **names))
        self.assertEqual(exact["values"]["outcomes"], [{"type": "take_not_available", "clip": "101_starglow"}])
        engine, = _acts(compile_unit_cues(raw, cues, **COMMON, **names, clip_lookup="engine",
                                          motion_entries=["101_flare.bmarc", "101_starglow_01.bmarc"]))
        self.assertEqual((engine["values"]["animationTake"], engine["values"]["outcomes"]), ("101_starglow_01", []))
        with self.assertRaisesRegex(ValueError, "motion archive"):
            compile_unit_cues(raw, cues, **COMMON, **names, clip_lookup="engine")


class Kind3FadeTests(unittest.TestCase):
    """r13 K5 (fade step), K6 (corrected), K7, K8, K9, K10 and the K13 worked examples B, C and E."""

    def one(self, rows, cue=None, **options):
        lanes = compile_unit_cues(_branch(rows), [cue or _spot()], **{**COMMON, **options}, **ENGINE)
        return [e["values"] for e in _acts(lanes)]

    def assert_frames(self, values, dispatch, expected):
        for frame, value in expected.items():
            self.assertAlmostEqual(_value(values["fadeValueKeys"], dispatch + frame / 60), value, msg=frame)

    def test_example_b_blink_mode_1_with_fade_in_and_fade_out(self):
        values, = self.one([(900, 580, 212, p212(0, 0, 0, 1, 1, 0, 17, 7, 5, 1, [13] * 11))],
                           tempos=[(0, 292682)], first_update="dispatch_frame")  # the K13 examples' order
        dispatch = 2 + 900 / 60
        self.assert_frames(values, dispatch, {0: 0, 1: 1 / 7, 6: 6 / 7, 7: 1, 16: 1, 17: .8, 20: .2, 21: 0, 33: 0,
                                              34: 1 / 7, 40: 1, 50: 1, 51: .8, 577: 0, 580: 3 / 7, 581: 4 / 7,
                                              582: .8, 585: .2, 586: 0})
        self.assertEqual((values["windowMilliseconds"], values["fadeStartFrame"], values["fadeEndRule"]),
                         (9700, 581, "fade_complete"))
        self.assertAlmostEqual(values["fadeStart"], dispatch + 581 / 60)
        self.assertAlmostEqual(values["fadeStop"], dispatch + 586 / 60)
        # earliest: dispatched 17 ms early, stop update 586 in the dispatch frame; latest: 16 ms late (window
        # 9684 ms, stop update 586), first update one frame later
        self.assertEqual([round(t - dispatch, 9) for t in values["fadeStopRange"]],
                         [round(586 / 60 - .017, 9), round(587 / 60 + .016, 9)])
        self.assertEqual((values["kind3Clip"], values["animationTake"], values["speed"]), ("fade", "spot_04", 0.0))
        self.assertAlmostEqual(_value(values["clipTimeKeys"], dispatch + 581 / 60), 4 / 7 / 60)
        self.assertEqual(values["outcomes"], [])

    def test_example_c_default_fades(self):
        values, = self.one([(230, 60, 212, p212(0, 0, 0, .5, 0, 0, 0, -1, -1, 1, [11] * 11))],
                           first_update="dispatch_frame")
        dispatch = 2 + 230 / 60
        self.assert_frames(values, dispatch, {0: 1, 30: 1, 62: 1, 63: 7 / 8, 66: .5, 69: 1 / 8, 70: 0})
        self.assertEqual((values["fadeInFrames"], values["fadeOutFrames"], values["fadeStartFrame"]), (0.0, 8.0, 62))
        self.assertAlmostEqual(values["fadeStop"], dispatch + 70 / 60)
        self.assertAlmostEqual(values["clipIn"], 1 / 60)

    def test_example_e_fade_in_restarts_from_the_first_step(self):
        values, = self.one([(600, 120, 212, p212(0, 0, 0, 1, 0, 0, 17, 7, 5, 1, [11] * 11))],
                           first_update="dispatch_frame")
        self.assert_frames(values, 2 + 10, {k: Fraction(1, 7) + Fraction(6, 7) * Fraction(min(k, 7), 7)
                                            for k in range(10)})

    def test_default_next_frame_order_moves_every_update_one_lane_frame_later(self):
        c, = self.one([(230, 60, 212, p212(0, 0, 0, .5, 0, 0, 0, -1, -1, 1, [11] * 11))])
        dispatch = 2 + 230 / 60
        self.assert_frames(c, dispatch, {0: 1, 63: 1, 64: 7 / 8, 71: 0})
        # compile_cues' KIND3_FADE_RULE: the fade starts on lane frame ceil(W * 60) of the 1034 ms window
        self.assertEqual(c["fadeStartFrame"], math.ceil(Fraction(1034, 1000) * 60))
        self.assertEqual(c, self.one([(230, 60, 212, p212(0, 0, 0, .5, 0, 0, 0, -1, -1, 1, [11] * 11))],
                                     first_update="next_frame")[0])
        b, = self.one([(900, 580, 212, p212(0, 0, 0, 1, 1, 0, 17, 7, 5, 1, [13] * 11))], tempos=[(0, 292682)])
        self.assert_frames(b, 2 + 15, {0: 0, 1: 0, 2: 1 / 7, 8: 1, 18: .8})

    def test_fade_follows_the_dispatch_moment_of_a_late_or_early_long_cue(self):
        """Handler 0xbc3e4..0xbc40b: a late long cue keeps its absolute window end, an early one ends earlier;
        the kind-3 updates run from the same dispatch moment, so the fade starts at the window end."""
        row = (900, 580, 212, p212(0, 0, 0, 1, 1, 0, 17, 7, 5, 1, [13] * 11))  # K13 example B
        nominal = 2 + 900 / 60
        for order, shift in (("dispatch_frame", 0), ("next_frame", 1)):
            for delay in (-17, -5, 0, 10, 16, 17):
                v, = self.one([row], tempos=[(0, 292682)], first_update=order, dispatch_delay_ms=delay)
                moment = nominal + delay / 1000
                low, high = v["windowStop"] - (1 - shift) / 60, v["windowStop"] + shift / 60
                self.assertTrue(low - 1e-9 <= v["fadeStart"] < high - 1e-9, (order, delay))
                self.assertAlmostEqual(v["fadeStart"], moment + v["fadeStartFrame"] / 60)
                self.assertAlmostEqual(v["fadeStop"], v["fadeStart"] + 5 / 60)
                self.assertAlmostEqual(v["fadeValueKeys"][0][0], moment)
                self.assertAlmostEqual(v["clipTimeKeys"][0][0], moment)
                self.assertTrue(v["fadeStopRange"][0] - 1e-9 <= v["fadeStop"] <= v["fadeStopRange"][1] + 1e-9)
        late, = self.one([row], tempos=[(0, 292682)], first_update="dispatch_frame", dispatch_delay_ms=17)
        early, = self.one([row], tempos=[(0, 292682)], first_update="dispatch_frame", dispatch_delay_ms=-17)
        self.assertAlmostEqual(late["windowStop"], nominal + 9.7)
        self.assertAlmostEqual(late["fadeStart"], 2 + (900 + 580) / 60 + .017)  # about lane frame 901 + 580
        self.assertAlmostEqual(early["windowStop"], nominal + 9.683)
        self.assertAlmostEqual(early["fadeStart"], 2 + (900 + 581) / 60 - .017)

    def test_fade_stop_range_bounds_every_dispatch_delay_of_a_short_cue(self):
        """A short cue's window follows the dispatch (34 ms from now, 35 ms when late); its fade stops follow it and
        fadeStopRange is their hull over the delays -17..17 ms and both first-update orders."""
        rows = [(600, 3, 212, p212(0, 0, 2, 1, 0, 0, 0, -1, -1, 1, [11] * 11))]  # dur 3 <= threshold 7
        nominal = 2 + 600 / 60
        stops, ranges = [], set()
        for order, shift in (("dispatch_frame", 0), ("next_frame", 1)):
            for delay in range(-17, 18):
                v, = self.one(rows, first_update=order, dispatch_delay_ms=delay, sub_animation="engine")
                self.assertEqual((v["shortCue"], v["windowMilliseconds"]), (True, 34 if delay <= 0 else 35))
                self.assertAlmostEqual(v["windowStop"], nominal + (delay + v["windowMilliseconds"]) / 1000)
                low, high = v["windowStop"] - (1 - shift) / 60, v["windowStop"] + shift / 60
                self.assertTrue(low - 1e-9 <= v["fadeStart"] < high - 1e-9, (order, delay))
                self.assertAlmostEqual(v["fadeStop"], nominal + delay / 1000 + (10 + shift) / 60)
                self.assertAlmostEqual(v["subAnimationStop"], v["fadeStop"])
                stops.append(v["fadeStop"])
                ranges.add(tuple(v["fadeStopRange"]))
        (low, high), = ranges
        self.assertAlmostEqual(low, min(stops))
        self.assertAlmostEqual(high, max(stops))
        self.assertAlmostEqual(low, nominal - .017 + 10 / 60)
        self.assertAlmostEqual(high, nominal + .017 + 11 / 60)

    def test_a_later_command_cuts_the_fade(self):
        rows = [(230, 60, 212, p212(0, 0, 0, .5, 0, 0, 0, -1, -1, 1, [11] * 11)),
                (295, 60, 212, p212(0, 0, 0, .5, 0, 0, 0, -1, -1, 1, [11] * 11))]
        # state 3 from update 63 (next_frame); 10 ms late, the window keeps its end and is 1024 ms: update 62
        for delay, value in ((0, 7 / 8), (10, 6 / 8)):
            first, second = self.one(rows, dispatch_delay_ms=delay)
            dispatch = 2 + 230 / 60 + delay / 1000
            self.assertEqual(first["fadeEndRule"], "stopped_by_restart")
            self.assertAlmostEqual(first["fadeCut"], 2 + 295 / 60 + delay / 1000)  # the later dispatch moment
            self.assertAlmostEqual(first["fadeValueKeys"][-1][0], dispatch + 64 / 60)
            self.assertAlmostEqual(first["fadeValueKeys"][-1][1], value)
            self.assertEqual((first["endRule"], second["fadeEndRule"]), ("window", "fade_complete"))
        first, _ = self.one(rows, first_update="dispatch_frame")
        self.assertAlmostEqual(first["fadeValueKeys"][-1][1], .75)

    def test_timeline_edges(self):
        play, keys, expiry, stop = kind3_fade_timeline(1_034_000, fade_in=0, fade_out=0, blink_mode=0, period=0,
                                                       sub_a=0)
        self.assertEqual((play, expiry, stop), (1, 62, 63))
        self.assertEqual(keys, [(0, 1), (61, 1), (62, 0), (63, 0)])
        _, keys, _, _ = kind3_fade_timeline(1_034_000, fade_in=0, fade_out=8, blink_mode=3, period=10, sub_a=2)
        self.assertEqual(keys[:3], [(0, 0), (18, 0), (19, 1)])  # on once n x subA <= int(clk) = u + 1
        _, keys, _, _ = kind3_fade_timeline(1_034_000, fade_in=0, fade_out=0, blink_mode=2, period=10, sub_a=1)
        self.assertEqual(keys[:4], [(0, 0), (8, 0), (9, 1), (18, 1)])  # mode 1 phase XOR subA parity
        _, keys, _, _ = kind3_fade_timeline(1_034_000, fade_in=4, fade_out=8, blink_mode=1, period=0, sub_a=1)
        self.assertEqual(keys, [(0, 0), (70, 0)])  # a blink mode without a period stays dark until the stop
        with self.assertRaisesRegex(ValueError, "whole 60 Hz frames"):
            kind3_fade_timeline(1_034_000, fade_in=.5, fade_out=8, blink_mode=0, period=0, sub_a=0)

    def test_ansk_only_clip_runs_at_twice_the_speed_then_follows_the_fade(self):
        cue = _cue("ansk", 25, kind=3, sub_a=1, clip="ansk_", loop=1)
        first, second = self.one([(600, 600, 212, p212(0, 0, 0, 1, 0, 0, 0, -1, -1, 1, [11] * 11)),
                                  (900, 600, 212, p212(0, 0, 0, .5, 0, 0, 0, -1, -1, 1, [11] * 11))], cue=cue)
        self.assertEqual((first["kind3Clip"], first["speed"], first["clipIn"]), ("run_then_fade", 2.0, 0.0))
        self.assertEqual((second["speed"], second["animationTake"]), (1.0, "ansk_"))
        self.assertAlmostEqual(second["clipIn"], 2 * 1 * 5)  # 300 frames at 2 x speed 1.0
        self.assertEqual(len(second["fadeClipIn"]), 8)
        for j, time in enumerate(second["fadeClipIn"][:7], 1):
            self.assertAlmostEqual(time, (1 - j / 8 + 2 * .5) / 60)
        self.assertEqual(second["fadeClipIn"][7], 0.0)
        _, after = self.one([(600, 60, 212, p212(0, 0, 0, 1, 0, 0, 0, -1, -1, 1, [11] * 11)),
                             (700, 60, 212, p212(0, 0, 0, 1, 0, 0, 0, -1, -1, 1, [11] * 11))], cue=cue)
        self.assertEqual(after["clipIn"], 0.0)
        with self.assertRaisesRegex(ValueError, "inside its fade-out"):
            self.one([(600, 60, 212, p212(0, 0, 0, 1, 0, 0, 0, -1, -1, 1, [11] * 11)),
                      (665, 60, 212, p212(0, 0, 0, 1, 0, 0, 0, -1, -1, 1, [11] * 11))], cue=cue)

    def test_the_rule_needs_the_engine_rate_and_its_inputs(self):
        raw = _branch([(600, 60, 212, p212(0, 0, 0, 1, 0, 0, 0, -1, -1, 1, [11] * 11))])
        with self.assertRaisesRegex(ValueError, "need the engine take rate"):
            compile_unit_cues(raw, [_spot()], **COMMON, **{**ENGINE, "rate": "unit"})
        with self.assertRaisesRegex(ValueError, "need the engine take rate"):
            compile_unit_cues(raw, [_spot()], **COMMON, **{**ENGINE, "take_fps": None})
        with self.assertRaisesRegex(ValueError, "frame rate of every stage take"):
            compile_unit_cues(raw, [_spot()], **COMMON, **{**ENGINE, "take_fps": {}})
        without_take, = _acts(compile_unit_cues(raw, [_cue("dark", 25, kind=3, clip=None)], **COMMON, **ENGINE))
        self.assertEqual((without_take["values"]["outcomes"], without_take["values"]["fadeValueKeys"][0][1]), ([], 1.0))
        self.assertNotIn("kind3Clip", without_take["values"])


class SubAnimationTests(unittest.TestCase):
    """r13 K14: '<clip>01/02' plays from 0, looping, at 2 x speed and stops with the gimmick."""

    def test_kind3_sub_take_stops_with_the_fade(self):
        raw = _branch([(230, 60, 212, p212(0, 0, 2, .5, 0, 0, 0, -1, -1, 1, [11] * 11))])
        engine, = _acts(compile_unit_cues(raw, [_spot()], **COMMON, **ENGINE, sub_animation="engine"))
        v = engine["values"]
        self.assertEqual((v["subAnimationTake"], v["subAnimationSlot"], v["subAnimationRepeat"],
                          v["subAnimationClipIn"], v["subAnimationSpeed"]), ("spot_02", 2, True, 0.0, 1.0))
        self.assertAlmostEqual(v["subAnimationStop"], v["fadeStop"])
        self.assertAlmostEqual(v["subAnimationStop"], 2 + 230 / 60 + 71 / 60)  # default first update: next frame
        unit_rate, = _acts(compile_unit_cues(raw, [_spot()], **COMMON, take_names=["spot_02"],
                                             sub_animation="engine"))
        self.assertEqual((unit_rate["values"]["subAnimationSpeed"], unit_rate["values"]["outcomes"]),
                         (.5, [{"type": "kind3_clip_time_fade_driven"}]))
        self.assertAlmostEqual(unit_rate["values"]["subAnimationStop"], v["fadeStop"])
        self.assertNotIn("fadeValueKeys", unit_rate["values"])

    def test_laser_sub_take_stops_at_the_window_or_the_next_command(self):
        beam = _cue("beam", 17, kind=2, attachment="a", clip="beam_", preset=1)
        raw = _branch([(600, 120, 210, p210(0, 0, 1, 1, 1, -1, 1, [11] * 11)),
                       (650, 120, 210, p210(0, 0, 1, 1, 1, -1, 1, [11] * 11))])
        first, second = _acts(compile_unit_cues(raw, [beam], **COMMON, take_names=["beam_01"],
                                                rate="engine_double", sub_animation="engine"))
        self.assertAlmostEqual(first["values"]["subAnimationStop"], 2 + 650 / 60)
        self.assertAlmostEqual(second["values"]["subAnimationStop"], second["values"]["windowStop"])
        self.assertEqual(second["values"]["subAnimationSpeed"], 2.0)

    def test_outcomes_when_no_sub_take_plays(self):
        raw = _branch([(600, 120, 210, p210(0, 0, 2, 1, 1, -1, 1, [11] * 11))])
        cases = {"noclip": (_cue("noclip", 17, kind=2, attachment="a", preset=1), "sub_animation_without_clip"),
                 "missing": (_cue("missing", 17, kind=2, attachment="a", clip="gone_", preset=1),
                             "sub_animation_take_not_available"),
                 "model": (_cue("model", 17, kind=1), "sub_animation_no_slot")}
        for label, (cue, outcome) in cases.items():
            event, = _acts(compile_unit_cues(raw, [cue], **COMMON, sub_animation="engine"))
            self.assertIn(outcome, [o["type"] for o in event["values"]["outcomes"]], label)
            self.assertNotIn("subAnimationTake", event["values"])
        with self.assertRaisesRegex(ValueError, "sub-animation rule"):
            compile_unit_cues(raw, [cases["noclip"][0]], **COMMON, sub_animation="on")

    def test_engine_no_ops_are_marked_and_never_substituted(self):
        """ENGINE_NO_OP_RULE (research r18 CB4, CB5): a null sub slot is a silent no-op in the engine."""
        raw = _branch([(600, 120, 210, p210(0, 0, 2, 1, 1, -1, 1, [11] * 11))])
        floor = _cue("floor", 17, kind=2, attachment="a", clip="108_laser_floor_", preset=1)
        entries = ["108_laser_floor_A_01.bmarc", "108_laser_floor_A_02.bmarc"]
        takes = ["108_laser_floor_A_01", "108_laser_floor_A_02"]

        def outcomes(cue, **options):
            event, = _acts(compile_unit_cues(raw, [cue], **COMMON, sub_animation="engine", **options))
            self.assertNotIn("subAnimationTake", event["values"])
            return [outcome for outcome in event["values"]["outcomes"] if outcome["type"].startswith("sub_")]

        self.assertEqual(outcomes(floor, take_names=takes, clip_lookup="engine", motion_entries=entries),
                         [{"type": "sub_animation_take_not_available", "slot": 2, "clip": "108_laser_floor_02",
                           "engineNoOp": True}])
        # With the exact lookup a missing take is not an engine fact (a substring entry may still play).
        self.assertEqual(outcomes(floor, take_names=takes),
                         [{"type": "sub_animation_take_not_available", "slot": 2, "clip": "108_laser_floor_02"}])
        self.assertEqual(outcomes(_cue("model", 17, kind=1, clip="111_spot_jimen_glow")),
                         [{"type": "sub_animation_no_slot", "slot": 2, "kind": 1, "engineNoOp": True}])
        self.assertEqual(outcomes(_cue("noclip", 17, kind=2, attachment="a", preset=1)),
                         [{"type": "sub_animation_without_clip", "slot": 2, "engineNoOp": True}])
        for fragment in ("r18 CB4, CB5", "no substitute clip", "st108 record 12", "st111/st112 record 17"):
            self.assertIn(fragment, unit.ENGINE_NO_OP_RULE)


def _file(variable):
    path = os.environ.get(variable)
    return Path(path) if path and Path(path).is_file() else None


def _folder(variable):
    path = os.environ.get(variable)
    return Path(path) if path and Path(path).is_dir() else None


_SONGS = _file("SIFAC_TEST_SONG_ARCHIVE")
_STAGES = _folder("SIFAC_TEST_STAGE_PAC_DIR")
_REAL = bool(_SONGS and _STAGES and os.environ.get("SIFAC_TOOLS_DIR"))
_REAL_REASON = "Set SIFAC_TEST_SONG_ARCHIVE, SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR."
_INPUTS = {}


def _song(song):
    if song not in _INPUTS:
        with zipfile.ZipFile(_SONGS) as archive:
            _INPUTS[song] = real.song_inputs(archive, song)
    return _INPUTS[song]


def _songs():
    """The songs of the song ZIP with unit stage commands (56 of 130; 0010-0720, 1130 and 1140 have none)."""
    if "songs" not in _INPUTS:
        from webtools.core import sifac_stage_timeline
        with zipfile.ZipFile(_SONGS) as archive:
            names = sorted(name.split("/")[1] for name in archive.namelist()
                           if re.fullmatch(r"live/(\d{4})/\1\.pac", name))
        _INPUTS["songs"] = [song for song in names if any(
            event["opcode"] in unit.UNIT_OPCODES for row in sifac_stage_timeline.read_timeline(_song(song)[0])
            for event in row["events"])]
    return _INPUTS["songs"]


def _stage(stage):
    key = "stage", stage
    if key not in _INPUTS:
        _INPUTS[key] = real.stage_inputs(_STAGES / f"{stage}.pac")
    return _INPUTS[key]


def _compile(song, stage, track="success_latch_off", **options):
    raw, lead, tempos, _, _ = _song(song)
    cues, stage_options, _ = _stage(stage)
    return compile_unit_cues(raw, cues, audio_lead=lead, tempos=tempos, source_id=song, duration=3600, track=track,
                             **stage_options, **options)


@unittest.skipUnless(_REAL, _REAL_REASON)
class OriginalVectorTests(unittest.TestCase):
    """r11 test vectors TV1-TV7 (song, timeline event) on the default stage st102 (r13 stagepick S3, S10)."""

    def at(self, song, index, track="success_latch_off"):
        lanes = _compile(song, real.DEFAULT_STAGE, track)
        return _song(song)[1], {e["label"]: e for e in _acts(lanes) if e["values"]["sourceCueOrder"][0] == index}

    def test_tv1_op212_blink_mode_1_period_from_bpm(self):
        lead, rows = self.at("1110", 194)
        self.assertEqual(sorted(rows), [f"spotlightFront_head_0{n}_2" for n in range(1, 7)])
        for row in rows.values():
            v = row["values"]
            self.assertEqual((v["opcode"], v["unitType"], v["track"], v["sourceFrame"], v["sourceDuration"]),
                             (212, 25, [3, 1], 1441, 1356))
            self.assertEqual({k: v[k] for k in ("colourCode", "gimmickSpeed", "fadeInFrames", "fadeOutFrames",
                                                "blinkPeriodFrames", "blinkMode", "subAnimation", "shortCue",
                                                "windowMilliseconds")},
                             {"colourCode": 13, "gimmickSpeed": _f32(.3), "fadeInFrames": 0.0, "fadeOutFrames": 8.0,
                              "blinkPeriodFrames": 42, "blinkMode": 1, "subAnimation": 2, "shortCue": False,
                              "windowMilliseconds": 22634})
            self.assertAlmostEqual(v["windowStop"], lead / 1000 + (24016 + 22600 + 34) / 1000)
            self.assertEqual([blink_on(1, 42, v["blinkSubA"], t) for t in (0, 41, 42, 83, 84)],
                             [True, True, False, False, True])

    def test_tv2_op210_laser_on_the_success_branch(self):
        _, rows = self.at("1090", 588, "success_latch_on")
        self.assertEqual(sorted(rows), ["laserbeam_floor_3"])
        v = rows["laserbeam_floor_3"]["values"]
        self.assertEqual((v["track"], v["unitType"], v["gimmickSpeed"], v["laserIndex"], v["laserIntervalOverride"],
                          v["rayCount"], v["subAnimation"], v["windowMilliseconds"]),
                         ([3, 2], 19, .5, 4, None, 9, 2, 14450))
        self.assertEqual(v["rayColourCodes"], [14, 12, 18] * 3 + [14, 12])
        lanes = _compile("1090", real.DEFAULT_STAGE)
        self.assertIn({"type": "branch_not_selected"}, [e["values"]["outcome"] for e in lanes[-1]["events"]
                                                         if e["id"].startswith("1090:ledger:588:")])

    def test_tv3_op208_monitor_slot_and_efx_override(self):
        _, rows = self.at("1310", 1)
        self.assertEqual(sorted(rows), ["monitor_01"])
        row = rows["monitor_01"]
        self.assertEqual((row["values"]["unitType"], row["values"]["efxId"], row["values"]["colourCode"],
                          row["values"]["windowMilliseconds"], row["stageSourceCue"]["unitFields"]["subA"],
                          row["values"]["outcomes"]), (11, 184, 0, 47700, 1, []))

    def test_tv4_op201_sub_b_selector_and_speed(self):
        _, rows = self.at("1060", 20)
        self.assertEqual(sorted(rows), ["decoration_line_02", "floor_color_03"])
        for row in rows.values():
            self.assertEqual((row["values"]["gimmickSpeed"], row["values"]["colourCode"],
                              row["values"]["windowMilliseconds"]), (.5, 0, 25034))
        _, twins = self.at("1060", 811, "success_latch_on")
        self.assertEqual(sorted((label, row["values"]["colourCode"]) for label, row in twins.items()),
                         [("decoration_line_02", 1), ("floor_color_03", 1)])

    def test_tv5_op212_short_cue(self):
        lead, rows = self.at("1030", 59)
        self.assertEqual(len(rows), 6)
        for row in rows.values():
            v = row["values"]
            self.assertEqual((v["shortCue"], v["windowMilliseconds"], v["colourCode"], v["gimmickSpeed"],
                              v["blinkMode"], v["blinkPeriodFrames"], v["fadeOutFrames"]),
                             (True, 34, 0, _f32(.8), 0, 51, 8.0))
            self.assertAlmostEqual(row["duration"], .034)
            self.assertAlmostEqual(v["windowStop"], lead / 1000 + 78.484)  # the DispatchWindowTests song timing

    def test_tv6_op212_blink_mode_2_by_sub_a_parity(self):
        _, rows = self.at("1350", 110)
        starts = {row["stageSourceCue"]["unitFields"]["subA"]: blink_on(row["values"]["blinkMode"],
                                                                         row["values"]["blinkPeriodFrames"],
                                                                         row["values"]["blinkSubA"], 0)
                  for row in rows.values()}
        self.assertEqual(starts, {1: False, 2: True, 3: False, 4: True, 5: False, 6: True})
        self.assertEqual({row["values"]["blinkPeriodSource"] for row in rows.values()}, {"explicit"})

    def test_tv7_op212_colour_pattern_4(self):
        _, rows = self.at("1260", 265)
        colours = {row["stageSourceCue"]["unitFields"]["subA"]: row["values"]["colourCode"] for row in rows.values()}
        self.assertEqual(colours, {1: 19, 2: 16, 3: 17, 4: 19, 5: 16, 6: 17})


def _delivers_wide_colour(values):
    """r13 colorflag C9/C10: an unlocked unit command that stores colour code 20 or 21 (a lit laser ray counts)."""
    if values.get("colourLocked"):
        return False
    rays = values.get("rayColourCodes")
    return values.get("colourCode") in (20, 21) or bool(rays) and any(code in (20, 21)
                                                                      for code in rays[:values["rayCount"]])


@unittest.skipUnless(_REAL, _REAL_REASON)
class OriginalRegressionTests(unittest.TestCase):
    """Every song of the song ZIP against the original stage PACs."""

    def outcomes(self, stage, track="success_latch_off", **options):
        counts, clips = Counter(), Counter()
        for song in _songs():
            try:
                lanes = _compile(song, stage, track, **options)
            except ValueError as error:
                self.assertEqual((song, track, str(error)), ("9999", "success_latch_on",
                                 "The SIFAC timeline has no success-branch unit command to set the latch frame."))
                continue
            for event in _acts(lanes):
                for outcome in event["values"]["outcomes"]:
                    counts[outcome["type"]] += 1
                    if outcome["type"] == "take_not_available":
                        clips[outcome["clip"]] += 1
        return counts, clips

    def test_case_preserved_take_names_leave_no_false_take_not_available(self):
        _, clips = self.outcomes(real.DEFAULT_STAGE)
        self.assertEqual(clips, Counter())
        _, exact = self.outcomes("st101")
        self.assertEqual(set(exact), {"101_starglow"})  # the engine finds 101_starglow_01 by substring
        _, _, engine = _stage("st101")
        counts, clips = self.outcomes("st101", clip_lookup="engine", motion_entries=engine["motion_entries"])
        self.assertEqual(clips, Counter())
        self.assertEqual(counts["loop_mode_2_take_lane_only"], exact["101_starglow"])  # its loop mode is 2

    def test_engine_no_op_sub_animations(self):
        """ENGINE_NO_OP_RULE on the original data with the r13 rules, both latch tracks: st108 record 12 (cue
        ordinal 7) gives 115 + 53 take_not_available outcomes, st111/st112 record 17 15 no_slot outcomes each (r18
        CB4, CB5); every sub-animation outcome (also sub_animation_without_clip: kind-2/3 records without a clip,
        e.g. st111 ordinals 7-10 and 41, st112 ordinal 1) is an engine no-op and none of them plays a sub take."""
        expected = {"st108": ({("sub_animation_take_not_available", "108_laser_floor_01"): 115,
                               ("sub_animation_take_not_available", "108_laser_floor_02"): 53}, {7}),
                    "st111": ({("sub_animation_no_slot", None): 15}, {11}),
                    "st112": ({("sub_animation_no_slot", None): 15}, {2})}
        without_clip = {"st108": 0, "st111": 448 + 160 + 169 + 168 + 15, "st112": 15}
        for stage, (counts, ordinals) in expected.items():
            with self.subTest(stage=stage):
                _, _, engine = _stage(stage)
                found, cue_ordinals, marked = Counter(), set(), True
                for song in _songs():
                    for track in unit.TRACKS:
                        try:
                            lanes = _compile(song, stage, track, **real.r13_options(engine))
                        except ValueError:
                            continue
                        for event in _acts(lanes):
                            for outcome in event["values"]["outcomes"]:
                                if outcome["type"].startswith("sub_animation_"):
                                    found[outcome["type"], outcome.get("clip")] += 1
                                    if outcome["type"] != "sub_animation_without_clip":
                                        cue_ordinals.add(event["id"].split(":")[1])
                                    marked = marked and outcome.get("engineNoOp") is True
                                    self.assertNotIn("subAnimationTake", event["values"])
                self.assertEqual(found.pop(("sub_animation_without_clip", None), 0), without_clip[stage])
                self.assertEqual(found, counts)
                self.assertEqual({int(ordinal) for ordinal in cue_ordinals}, ordinals)
                self.assertTrue(marked)

    def test_wide_colour_regression_over_every_stage(self):
        """r13 colorflag C9/C10: unit commands that deliver colour code 20/21 on some stage of group 1."""
        expected = {"1380": 85, "1900": 330, "1910": 113, "1930": 167, "1940": 139}
        found = {}
        for song in _songs():
            events = set()
            for stage in real.STAGES:
                cues, options, engine = _stage(stage)
                for track in unit.TRACKS:
                    try:
                        lanes = _compile(song, stage, track, stage_group=engine["stage_group"])
                    except ValueError:
                        continue
                    events |= {(e["values"]["sourceCueOrder"][0], e["values"]["track"][1]) for e in _acts(lanes)
                               if _delivers_wide_colour(e["values"])}
            found[song] = len(events)
            if events:
                self.assertEqual({track for _, track in events}, {1}, song)
        self.assertEqual({song: count for song, count in found.items() if count}, expected)
        self.assertEqual(len(found), 56)

    def test_tempo_maps_of_the_songs(self):
        disagree = sorted(song for song in _songs() if _song(song)[4] is False)
        self.assertEqual(disagree, ["1310", "1380", "1390", "1460", "1920", "1940"])
        self.assertTrue(re.fullmatch(r"score_1310_00_.+_ch1\.scd", _song("1310")[3]))

    def test_r13_rules_resolve_every_take_on_the_default_stage(self):
        _, _, engine = _stage(real.DEFAULT_STAGE)
        self.assertEqual(engine["stage_group"], 1)
        counts, superseded = Counter(), 0
        for song in _songs():
            _, _, _, source, agree = _song(song)
            lanes = _compile(song, real.DEFAULT_STAGE, **real.r13_options(engine), tempo_source=source,
                             tempo_maps_agree=agree)
            for event in _acts(lanes):
                counts.update(outcome["type"] for outcome in event["values"]["outcomes"])
                if event["values"]["sourceCueKind"] == 3 and "kind3Clip" in event["values"]:
                    self.assertEqual(event["values"]["kind3Clip"], "fade")
                    keys = event["values"]["fadeValueKeys"]
                    if keys:
                        self.assertLessEqual(keys[-1][0], event["values"]["fadeStop"] + 1e-9)
                    else:  # restarted in its own dispatch frame: the play never reached an update
                        self.assertEqual(event["values"]["fadeEndRule"], "stopped_by_restart")
                        self.assertLess(abs(event["values"]["fadeCut"] - event["start"]), 1 / 60)
                        superseded += 1
        self.assertEqual(set(counts), {"blink_period_tempo_map_disagrees", "laser_interval_override_unproven",
                                       "sub_animation_without_clip"})
        self.assertEqual((counts["laser_interval_override_unproven"], counts["sub_animation_without_clip"],
                          counts["blink_period_tempo_map_disagrees"]), (245, 54, 2787))
        self.assertEqual(superseded, 60)


if __name__ == "__main__":
    unittest.main()
