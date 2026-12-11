"""SIFAC unit stage commands op 201-212 (research r11 ops2xx): authored fixtures and the original-song vectors."""
import os
from pathlib import Path
import re
from struct import pack, pack_into, unpack
import unittest
import zipfile

from webtools.core import sifac_stage_unit_program as unit
from webtools.core.sifac_stage_unit_program import (blink_on, colour_code, compile_unit_cues, decode_unit_command,
                                                    frames_to_milliseconds, read_unit_fields, short_cue_threshold,
                                                    unit_cues)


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
        self.assertEqual(decode_unit_command(209, b"anything"), {"opcode": 209, "type": None, "noOp": True})
        self.assertTrue(decode_unit_command(211, b"")["noOp"])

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


def _file(variable):
    path = os.environ.get(variable)
    return Path(path) if path and Path(path).is_file() else None


def _folder(variable):
    path = os.environ.get(variable)
    return Path(path) if path and Path(path).is_dir() else None


_SONGS = _file("SIFAC_TEST_SONG_ARCHIVE")
_STAGES = _folder("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_SONGS and _STAGES and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SONG_ARCHIVE, SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalVectorTests(unittest.TestCase):
    """r11 test vectors TV1-TV7 (song, timeline event, stage). The stage of each song is a test choice."""

    _cache = {}

    @classmethod
    def song(cls, song):
        from webtools.core import sifac_stage_source as source
        from webtools.core.sifac_stage_program import _read_score
        native = source.decoder_modules()[0]
        with zipfile.ZipFile(_SONGS) as archive:
            live = source._arc(archive.read(f"live/{song}/{song}.pac"), native)
        raw = source._arc(live["timeline.pac"], native)[f"scene_stage_{song}_00.btlb"]
        scores = source._arc(live["score.pac"], native)
        name = sorted(key for key in scores if re.fullmatch(rf"score_{song}_00_.+_ch1\.scd", key))[0]
        return raw, _read_score(scores[name])

    @classmethod
    def compile(cls, song, stage, track="success_latch_off"):
        key = song, stage, track
        if key not in cls._cache:
            raw, (lead, tempos) = cls.song(song)
            cues = unit.read_stage_unit_cues(_STAGES / f"{stage}.pac")
            cls._cache[key] = lead, compile_unit_cues(raw, cues, audio_lead=lead, tempos=tempos, source_id=song,
                                                      duration=3600, track=track)
        return cls._cache[key]

    def at(self, song, stage, index, track="success_latch_off"):
        lead, lanes = self.compile(song, stage, track)
        return lead, {e["label"] + ":" + str(e["values"]["sourceCueOrder"][1]): e for e in _acts(lanes)
                      if e["values"]["sourceCueOrder"][0] == index}

    def test_tv1_op212_blink_mode_1_period_from_bpm(self):
        lead, rows = self.at("1110", "st101", 194)
        self.assertEqual(sorted(row["label"] for row in rows.values()), ["spotlight_01_back01", "spotlight_01_back02"])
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
            on = [blink_on(1, 42, v["blinkSubA"], t) for t in (0, 41, 42, 83, 84)]
            self.assertEqual(on, [True, True, False, False, True])

    def test_tv2_op210_laser_on_the_success_branch(self):
        lead, rows = self.at("1090", "st101", 588, "success_latch_on")
        row, = rows.values()
        v = row["values"]
        self.assertEqual((row["label"], v["track"], v["unitType"], v["gimmickSpeed"], v["laserIndex"],
                          v["laserIntervalOverride"], v["rayCount"], v["subAnimation"], v["windowMilliseconds"]),
                         ("laserbeam_01", [3, 2], 19, .5, 4, None, 9, 2, 14450))
        self.assertEqual(v["rayColourCodes"], [14, 12, 18] * 3 + [14, 12])
        _, lanes = self.compile("1090", "st101")
        self.assertIn({"type": "branch_not_selected"}, [e["values"]["outcome"] for e in lanes[-1]["events"]
                                                         if e["id"].startswith("1090:ledger:588:")])

    def test_tv3_op208_monitor_slot_and_efx_override(self):
        _, rows = self.at("1310", "st101", 1)
        self.assertEqual(sorted(row["label"] for row in rows.values()), ["monitor_main", "monitor_side"])
        for row in rows.values():
            v = row["values"]
            self.assertEqual((v["unitType"], v["efxId"], v["colourCode"], v["windowMilliseconds"],
                              row["stageSourceCue"]["unitFields"]["subA"], v["outcomes"]),
                             (11, 184, 0, 47700, 1, []))

    def test_tv4_op201_sub_b_selector_and_speed(self):
        _, rows = self.at("1060", "st102", 20)
        self.assertEqual(sorted(row["label"] for row in rows.values()), ["decoration_line_02", "floor_color_03"])
        for row in rows.values():
            self.assertEqual((row["values"]["gimmickSpeed"], row["values"]["colourCode"],
                              row["values"]["windowMilliseconds"]), (.5, 0, 25034))
        _, twins = self.at("1060", "st102", 811, "success_latch_on")
        self.assertEqual(sorted((row["label"], row["values"]["colourCode"]) for row in twins.values()),
                         [("decoration_line_02", 1), ("floor_color_03", 1)])

    def test_tv5_op212_short_cue(self):
        _, rows = self.at("1030", "st101", 59)
        self.assertEqual(len(rows), 2)
        for row in rows.values():
            v = row["values"]
            self.assertEqual((v["shortCue"], v["windowMilliseconds"], v["colourCode"], v["gimmickSpeed"],
                              v["blinkMode"], v["blinkPeriodFrames"], v["fadeOutFrames"]),
                             (True, 34, 0, _f32(.8), 0, 51, 8.0))
            self.assertAlmostEqual(row["duration"], .034)

    def test_tv6_op212_blink_mode_2_by_sub_a_parity(self):
        _, rows = self.at("1350", "st101", 110)
        starts = {row["stageSourceCue"]["unitFields"]["subA"]: blink_on(row["values"]["blinkMode"],
                                                                         row["values"]["blinkPeriodFrames"],
                                                                         row["values"]["blinkSubA"], 0)
                  for row in rows.values()}
        self.assertEqual(starts, {1: False, 2: True})
        self.assertEqual({row["values"]["blinkPeriodSource"] for row in rows.values()}, {"explicit"})

    def test_tv7_op212_colour_pattern_4(self):
        _, rows = self.at("1260", "st102", 265)
        colours = {row["stageSourceCue"]["unitFields"]["subA"]: row["values"]["colourCode"] for row in rows.values()}
        self.assertEqual(colours, {1: 19, 2: 16, 3: 17, 4: 19, 5: 16, 6: 17})


if __name__ == "__main__":
    unittest.main()
