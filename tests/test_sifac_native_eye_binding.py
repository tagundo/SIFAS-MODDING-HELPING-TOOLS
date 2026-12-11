"""Authored blink and gaze commands bound to synthetic native member lanes."""

import math
import unittest

from webtools.core import sifac_native_eye_binding as eyes


def _event(identity, opcode, frame, duration, **values):
    return {"index": identity, "opcode": opcode, "sourceFrame": frame, "sourceDuration": duration, "values": values}


def _lane(kind, native_class, fields, count=2):
    binding = "/EntryPoint/Live/Members/Member1"
    events = [{"id": f"native:{index}", "start": float(index), "duration": 1.,
               "editableValues": [*eyes._TIMING, *fields], "values": {"playableClass": native_class, **fields}}
              for index in range(count)]
    return {"kind": kind, "binding": binding, "muted": False, "events": events}


class SifacEyeBindingTests(unittest.TestCase):
    def test_emits_latest_active_gaze_with_unsupported_lower_diagonal_gap(self):
        timeline = {"events": [
            _event(0, 21, 30, 120, lookType=0, lookParamX=0),
            _event(1, 21, 60, 30, lookType=2, lookParamX=6),
            _event(2, 21, 90, 15, lookType=2, lookParamX=7),
            _event(3, 21, 120, 15, lookType=2, lookParamX=5),
        ]}
        cues, coverage = eyes.gaze_cues(timeline, audio_lead=1000, duration=3.4)
        self.assertEqual([(c["start"], c["stop"], c["target"]) for c in cues],
                         [(1.5, 2, 21), (2, 2.5, 34), (2.5, 2.75, 36), (2.75, 3, 21), (3.25, 3.4, 21)])
        self.assertEqual(coverage, {"sourceCommands": 4, "boundCommands": 3, "nativeIntervals": 5,
                                    "neutralCommands": 0, "unsupportedCommands": 1})

    def test_uses_source_angle_ordinals_and_keeps_look_targets_separate(self):
        timeline = {"events": [
            _event(index, 21, index * 60, 60, lookType=2, lookParamX=index, lookParamY=6, lookTarget=2)
            for index in range(8)
        ] + [_event(8, 21, 480, 60, lookType=1, lookParamX=7, lookParamY=0, lookTarget=2)]}
        cues, coverage = eyes.gaze_cues(timeline, audio_lead=0, duration=9.)
        self.assertEqual([(c["sourceEvent"], c["target"]) for c in cues],
                         [(0, 31), (1, 35), (2, 33), (4, 32), (6, 34), (7, 36)])
        self.assertEqual(coverage, {"sourceCommands": 9, "boundCommands": 6, "nativeIntervals": 6,
                                    "neutralCommands": 0, "unsupportedCommands": 3})

    def test_ordinary_blink_preserves_source_clock_and_linear_key_weights(self):
        shape = {"fps": 60, "endFrame": 6, "tracks": [{"curves": [[{"frame": 0, "weight": 0.},
                 {"frame": 2, "weight": 1.}, {"frame": 4, "weight": .75}, {"frame": 6, "weight": 0.}]]}]}
        presets = {37: [{"facialId": 100, "weight": .75}], 38: [{"facialId": 115, "weight": 1.}]}
        values = {"controlId": 100, "transitionIn": 0, "transitionOut": 2, "playbackRate": .5}
        timeline = {"events": [
            _event(0, 10, 15, 45, presetId=37, **values),
            _event(1, 10, 60, 45, presetId=37, **values),
            _event(2, 10, 66, 12, presetId=38, **values),
            _event(3, 10, 90, 10, presetId=37, **values),
        ]}
        [cue], coverage = eyes.blink_cues(timeline, presets, shape, audio_lead=1000, duration=4.)
        self.assertEqual((cue["start"], cue["stop"], cue["weight"]), (1.25, 1.45, .75))
        self.assertEqual(coverage, {"sourceEyelidCommands": 4, "otherEyelidCommands": 1,
                                    "unsupportedBlinkCommands": 2, "boundBlinkCommands": 1})
        curve = eyes._mix_curve(cue["curve"])
        self.assertEqual([(k["time"], k["value"]) for k in curve], [(0, 0), (1 / 3, 1), (2 / 3, .75), (1, 0)])
        for a, b in zip(curve, curve[1:]):
            slope = (b["value"] - a["value"]) / (b["time"] - a["time"])
            self.assertEqual(a["outSlope"], slope)
            self.assertEqual(b["inSlope"], slope)

    def test_native_slot_reuse_clears_donor_eye_and_gaze(self):
        original = _lane("eyes", "MemberEyeClip", {"index": 5, "weight": 1.})
        revised = eyes._bind([original], "eyes", [{"start": 5., "stop": 5.25, "weight": .5}], 1)
        first, spare = revised["events"]
        self.assertEqual([e["id"] for e in revised["events"]], [e["id"] for e in original["events"]])
        self.assertEqual((first["start"], first["duration"], first["values"]["index"], first["values"]["weight"],
                          first["values"]["blendIn"]), (5., .25, 1, .5, .25))
        self.assertEqual((spare["duration"], spare["values"]["weight"]), (0, 0))
        self.assertEqual(original["events"][0]["values"]["index"], 5)
        gaze = _lane("gaze", "MemberGazeClip", {"target": 22, "weightForDirection": 1.})
        first, spare = eyes._bind([gaze], "gaze", [{"start": 4., "stop": 5., "target": 21}], 1)["events"]
        self.assertEqual(first["values"]["target"], 21)
        self.assertEqual((spare["duration"], spare["values"]["weightForDirection"]), (0, 0))
        with self.assertRaisesRegex(ValueError, "enough existing slots"):
            eyes._bind([gaze], "gaze", [{"start": 4., "stop": 5., "target": 21}] * 3, 1)


def _look(identity, frame, duration, look_type, direction=0, *, speed=100, target=0):
    return _event(identity, 21, frame, duration, lookType=look_type, speed=speed, lookParamX=direction,
                  lookParamY=0, lookTarget=target)


def _control(identity, frame, duration, value, *, speed=100):
    return _event(identity, 22, frame, duration, eyeControlValue=value, speed=speed,
                  eyeControlNormalizedValue=value / 100)


def _closure(weight, threshold=eyes.SIFAS_EYE_CLOSE_THRESHOLD):
    """SIFAS lid closure w * H(w) of a time-synced Close clip, H linear from (threshold, 0) to (1, 1)."""
    return weight * max(0., (weight - threshold) / (1 - threshold))


def _evaluate(keys, time):
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if t0 <= time <= t1:
            return v0 if t1 == t0 else v0 + (v1 - v0) * (time - t0) / (t1 - t0)
    raise AssertionError(time)


class GazeOptionTests(unittest.TestCase):
    def test_every_option_off_keeps_the_original_cues(self):
        timeline = {"events": [_look(0, 30, 120, 0), _look(1, 60, 30, 2, 6), _control(2, 40, 50, 40),
                               _look(3, 120, 15, 2, 5), _look(4, 200, 20, 1, target=3)]}
        clock = {"audio_lead": 1000, "duration": 9.}
        cues, coverage = eyes.gaze_cues(timeline, **clock)
        self.assertEqual(cues, eyes.gaze_cues(timeline, weights=False, member_targets=None, lower_diagonals=False,
                                              speed=False, source_timing=False, **clock)[0])
        self.assertEqual(set(cues[0]), {"sourceEvent", "start", "stop", "target"})
        self.assertEqual(set(coverage), {"sourceCommands", "boundCommands", "nativeIntervals", "neutralCommands",
                                         "unsupportedCommands"})

    def test_op22_scales_the_gaze_and_clamps_at_one(self):
        timeline = {"events": [_look(0, 0, 120, 0), _control(1, 30, 30, 40), _control(2, 90, 60, 250)]}
        cues, coverage = eyes.gaze_cues(timeline, audio_lead=0, duration=9., weights=True)
        self.assertEqual([(c["start"], c["stop"], c["target"], c["weightForDirection"]) for c in cues],
                         [(0, .5, 21, 1.), (.5, 1, 21, .4), (1, 2, 21, 1.)])  # 250 clamps to 1.0 and merges
        self.assertEqual(coverage["weightCommands"], 2)
        # Without the option op 22 is ignored, as before.
        self.assertEqual([(c["start"], c["stop"]) for c in eyes.gaze_cues(timeline, audio_lead=0, duration=9.)[0]],
                         [(0, 2)])

    def test_member_gaze_needs_an_explicit_slot_map(self):
        timeline = {"id": 4, "events": [_look(0, 0, 60, 1, target=2), _look(1, 60, 60, 1, target=4),
                                        _look(2, 120, 60, 1, target=7)]}
        clock = {"audio_lead": 0, "duration": 9.}
        self.assertEqual(eyes.gaze_cues(timeline, **clock)[1]["unsupportedCommands"], 3)
        cues, coverage = eyes.gaze_cues(timeline, member_targets={2: 5, 4: 1}, **clock)
        # Track 4 is the performer itself; target 7 is not in the map.
        self.assertEqual([(c["sourceEvent"], c["target"]) for c in cues], [(0, 5)])
        self.assertEqual((coverage["memberCommands"], coverage["unsupportedCommands"]), (1, 2))
        for bad in ({}, {0: 1}, {12: 1}, {2: 0}, {2: 13}, {2: 21}, {True: 1}, {2: 1.}, [(2, 1)]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Member1 to Member12"):
                eyes.gaze_cues(timeline, member_targets=bad, **clock)

    def test_look_targets_are_chara_track_ids_resolved_through_the_cast(self):
        # Song 0230 has cast [9, 7] (chara 9 in slot 1, chara 7 in slot 2); its op 21 rows target 7 and 9, the
        # charas' facial track IDs, not slots 1 and 2.
        members = eyes.cast_look_targets([9, 7], {1: 1, 2: 2})
        self.assertEqual(members, {9: 1, 7: 2})
        first = {"id": 9, "events": [_look(0, 0, 60, 1, target=7), _look(1, 60, 60, 1, target=9),
                                     _look(2, 120, 60, 1, target=0), _look(3, 180, 60, 1, target=2)]}
        cues, coverage = eyes.gaze_cues(first, audio_lead=0, duration=9., member_targets=members)
        # 9 is the performer's own track and 0 falls back to it (0x9c64a); 2 is not in this cast.
        self.assertEqual([(c["sourceEvent"], c["target"]) for c in cues], [(0, 2)])
        self.assertEqual((coverage["memberCommands"], coverage["unsupportedCommands"]), (1, 3))
        # Aqours and Saint Snow: charas 11 to 19 are tracks 1 to 9, charas 21 and 22 are tracks 10 and 11. The
        # slot map is the caller's; a slot left out stays unmapped.
        self.assertEqual(eyes.cast_look_targets([21, 11, 22], {1: 3, 3: 1}), {10: 3, 11: 1})
        for cast, slots in (([], {}), ([9, 9], {1: 1}), ([1, 11], {1: 1}), ([10], {1: 1}), ([9, 7], {3: 1}),
                            ([9, 7], {1: 13}), ([9, 7], {True: 1}), ([9, 7], [(1, 1)]), ((9,) * 13, {})):
            with self.subTest(cast=cast, slots=slots), self.assertRaises(ValueError):
                eyes.cast_look_targets(cast, slots)

    def test_lower_diagonals_become_two_overlapping_direction_clips(self):
        timeline = {"events": [_look(0, 0, 60, 2, 3), _look(1, 60, 60, 2, 5), _look(2, 120, 60, 2, 4)]}
        cues, coverage = eyes.gaze_cues(timeline, audio_lead=0, duration=9., lower_diagonals=True)
        self.assertEqual([(c["start"], c["stop"], c["target"]) for c in cues],
                         [(0, 1, 33), (0, 1, 32), (1, 2, 32), (1, 2, 34), (2, 3, 32)])
        self.assertEqual((coverage["nativeIntervals"], coverage["nativeClips"], coverage["lowerDiagonalCommands"]),
                         (3, 5, 2))
        self.assertTrue(all(c["weightForDirection"] == 1. for c in cues))

    def test_source_timing_uses_the_lane_end_slot_and_ends_180_ms_early(self):
        # A long command with a nested one: the nested start overwrites the lane's end slot (0x9c46d), so the gaze
        # turns off at the nested end; the legacy reading resumes the long command instead.
        timeline = {"events": [_look(0, 0, 300, 0), _look(1, 60, 60, 2, 6)]}
        legacy, _ = eyes.gaze_cues(timeline, audio_lead=0, duration=9.)
        self.assertEqual([(c["start"], c["stop"], c["target"]) for c in legacy], [(0, 1, 21), (1, 2, 34), (2, 5, 21)])
        timed, _ = eyes.gaze_cues(timeline, audio_lead=0, duration=9., source_timing=True)
        self.assertEqual([(c["start"], c["target"]) for c in timed], [(0, 21), (1, 34)])
        self.assertAlmostEqual(timed[1]["stop"], 2 - .18, places=12)
        self.assertEqual(eyes.SOURCE_END_ADVANCE_FRAMES, 10.8)
        # A command shorter than the advance never shows.
        self.assertEqual(eyes.gaze_cues({"events": [_look(0, 0, 10, 0)]}, audio_lead=0, duration=9.,
                                        source_timing=True)[0], [])

    def test_speed_codes_map_to_settle_times(self):
        self.assertEqual([eyes.settle_frames(speed) for speed in (1., .34, .08)], [0, 12, 56])
        for speed, frames in ((.34, 12), (.08, 56)):
            residual = (1 - speed) ** frames
            self.assertLessEqual(residual, eyes.GAZE_SETTLE_RESIDUAL)
            self.assertGreater((1 - speed) ** (frames - 1), eyes.GAZE_SETTLE_RESIDUAL)

    def test_speed_eases_from_off_and_crossfades_touching_changes(self):
        timeline = {"events": [_look(0, 0, 60, 0, speed=99), _look(1, 60, 60, 2, 6, speed=101),
                               _look(2, 240, 60, 2, 2, speed=100)]}
        cues, coverage = eyes.gaze_cues(timeline, audio_lead=0, duration=9., speed=True)
        first, second, third = cues
        # Off -> on: the first command's code 99 sets 0.08 (56 frames); the touching second command keeps it
        # (the eboot applies the code only when the gaze turns on, 0x29cb0) and crossfades.
        self.assertEqual(first["timing"], {"easeIn": 56 / 60, "blendOut": 56 / 60})
        self.assertEqual(second["timing"]["blendIn"], 56 / 60)
        self.assertAlmostEqual(first["stop"], 1 + 56 / 60)
        # The gaze end returns at 0.34 (12 frames), then the third command (code 100) starts at 0.34.
        self.assertEqual(second["timing"]["easeOut"], 12 / 60)
        self.assertAlmostEqual(second["stop"], 2 + 12 / 60)
        self.assertEqual(third["timing"], {"easeIn": 12 / 60, "easeOut": 12 / 60})
        self.assertEqual(coverage["crossfades"], 1)
        # The crossfade curves are complementary at every 60 Hz update before the settle: (1 - k)^n out,
        # 1 - (1 - k)^n in.
        for (x_out, v_out), (x_in, v_in) in zip(first["mixOutCurve"][:-1], second["mixInCurve"][:-1]):
            self.assertEqual(x_out, x_in)
            self.assertAlmostEqual(v_out + v_in, 1., places=12)
        self.assertEqual(len(second["mixInCurve"]), 57)
        self.assertAlmostEqual(second["mixInCurve"][1][1], .08)
        # At the settle the outgoing clip ends at its last sample, and the incoming curve ends at exactly 1.0,
        # which Unity holds after the mix-in (a last key of 1 - 0.92^56 = 0.9906 would stay below full weight).
        self.assertEqual(first["mixOutCurve"][-1][0], 1.)
        self.assertAlmostEqual(first["mixOutCurve"][-1][1], (1 - .08) ** 56, places=12)
        self.assertLessEqual(first["mixOutCurve"][-1][1], eyes.GAZE_SETTLE_RESIDUAL)
        self.assertAlmostEqual(first["stop"], second["start"] + second["timing"]["blendIn"])
        self.assertEqual(second["mixInCurve"][-1], (1., 1.))
        self.assertLess(second["mixInCurve"][-2][1], 1 - eyes.GAZE_SETTLE_RESIDUAL)
        for cue in cues:
            self.assertEqual(cue.get("mixInCurve", [(1., 1.)])[-1], (1., 1.))

    def test_speed_follows_op22_codes_and_short_intervals(self):
        # op 22 sets the speed at every start (0xb9c80 -> 0x29d10): code 101 makes the next change instant.
        timeline = {"events": [_look(0, 0, 30, 0, speed=100), _control(1, 20, 100, 100, speed=101),
                               _look(2, 30, 3, 2, 6, speed=99)]}
        cues, coverage = eyes.gaze_cues(timeline, audio_lead=0, duration=9., speed=True)
        self.assertEqual(cues[0]["timing"]["easeIn"], 12 / 60)
        self.assertNotIn("blendIn", cues[1].get("timing", {}))
        self.assertEqual(coverage["crossfades"], 0)
        # A crossfade never outlasts the incoming interval.
        timeline = {"events": [_look(0, 0, 30, 0, speed=99), _look(1, 30, 3, 2, 6)]}
        first, second = eyes.gaze_cues(timeline, audio_lead=0, duration=9., speed=True)[0]
        self.assertAlmostEqual(first["timing"]["blendOut"], 3 / 60)
        self.assertEqual(second["timing"]["blendIn"], first["timing"]["blendOut"])
        # Cut short, the rising curve still ends at full weight as the outgoing clip ends.
        self.assertEqual(second["mixInCurve"][-1], (1., 1.))
        self.assertAlmostEqual(second["mixInCurve"][-2][1], 1 - .92 ** 2)

    def test_speed_never_crossfades_past_two_target_slots(self):
        timeline = {"events": [_look(0, 0, 60, 2, 3, speed=99), _look(1, 60, 60, 2, 6), _look(2, 120, 60, 2, 4)]}
        cues, coverage = eyes.gaze_cues(timeline, audio_lead=0, duration=9., speed=True, lower_diagonals=True)
        # {33, 32} -> {34} needs three slots: hard cut. {34} -> {32} fits: crossfade.
        self.assertEqual((coverage["hardCuts"], coverage["crossfades"]), (1, 1))
        self.assertTrue(all("blendOut" not in c.get("timing", {}) for c in cues[:2]))
        self.assertEqual(cues[0]["timing"], cues[1]["timing"])
        for cue in cues:
            active = [other for other in cues if other["start"] < cue["stop"] and cue["start"] < other["stop"]]
            self.assertLessEqual(len({other["target"] for other in active
                                      if other["start"] <= cue["start"] < other["stop"]}), 2)

    def test_bind_applies_weights_and_timing_to_the_one_gaze_lane(self):
        gaze = _lane("gaze", "MemberGazeClip", {"target": 22, "weightForDirection": 1.}, count=3)
        cues = [{"start": 1., "stop": 2., "target": 33, "weightForDirection": .4,
                 "timing": {"easeIn": .2, "blendOut": .1}}, {"start": 1., "stop": 2., "target": 32}]
        first, second, spare = eyes._bind([gaze], "gaze", cues, 1)["events"]
        self.assertEqual((first["values"]["weightForDirection"], first["values"]["easeIn"],
                          first["values"]["blendOut"], first["values"]["blendIn"]), (.4, .2, .1, -1.))
        self.assertEqual((second["values"]["weightForDirection"], second["values"]["easeIn"]), (1., 0.))
        with self.assertRaisesRegex(ValueError, "one active gaze lane"):
            eyes._bind([gaze, {**gaze, "id": "second"}], "gaze", cues, 1)


class BlinkOptionTests(unittest.TestCase):
    def test_threshold_curve_reproduces_partial_closures(self):
        self.assertEqual(eyes.sifas_threshold_weight(0.), 0.)
        self.assertAlmostEqual(eyes.sifas_threshold_weight(1.), 1.)
        self.assertAlmostEqual(eyes.sifas_threshold_weight(1e-12), eyes.SIFAS_EYE_CLOSE_THRESHOLD)
        for closure in (.01, .25, .5, .75, .99):
            self.assertAlmostEqual(_closure(eyes.sifas_threshold_weight(closure)), closure, places=12)
        curve = [(0., 0.), (.2, .5), (.4, 1.), (.6, .7407410144805908), (.8, .25925999879837036), (1., 0.)]
        for weight in (1., .75, .5):
            keys = eyes.sifas_threshold_curve(curve, weight)
            self.assertEqual((keys[0], keys[-1]), ((0., 0.), (1., 0.)))
            self.assertTrue(all(a[0] < b[0] for a, b in zip(keys, keys[1:])))
            error = max(abs(_closure(_evaluate(keys, step / 10000)) - weight * _evaluate(curve, step / 10000))
                        for step in range(10001))
            self.assertLess(error, .003, weight)
            # The source mix (weight on the clip, curve as the mixer curve) never opens the lid past 0.9167.
            legacy = max(_closure(weight * _evaluate(curve, step / 1000)) for step in range(1001))
            if weight < eyes.SIFAS_EYE_CLOSE_THRESHOLD:
                self.assertEqual(legacy, 0.)
        cue = {"start": 1., "stop": 1.2, "weight": .75, "curve": curve}
        folded, = eyes.sifas_threshold_blinks([cue])
        self.assertEqual((folded["weight"], folded["curve"]), (1., eyes.sifas_threshold_curve(curve, .75)))
        self.assertEqual(cue["weight"], .75)

    def test_interval_rule_and_random_draw(self):
        # 0x2b760 with max 300, min 60: clamp(240 - previous + 240 r, 60, 300).
        self.assertEqual(eyes.next_blink_interval(300., 0.), 60.)
        self.assertEqual(eyes.next_blink_interval(300., .75), 120.)
        self.assertEqual(eyes.next_blink_interval(60., .5), 300.)
        self.assertEqual(eyes.next_blink_interval(100., .25), 200.)
        draw = eyes._Xorshift128(7)
        values = [draw.draw() for _ in range(2000)]
        self.assertTrue(all(0 <= value < 1 and value * 65536 == int(value * 65536) for value in values))
        self.assertEqual(values[:5], [eyes._Xorshift128(7).draw()] + values[1:5])
        # Marsaglia's xor128 from his published seeds gives 3701687786, 458299110, 2500872618, 3633119408; the
        # draw is the high 16 bits of each word over 65536 (0x2b7f7 shr 0x10, 0x2b7fe * 2^-16).
        state = eyes._Xorshift128(7)
        state.state = [123456789, 362436069, 521288629, 88675123]
        self.assertEqual([state.draw() for _ in range(4)],
                         [(word >> 16) / 65536 for word in (3701687786, 458299110, 2500872618, 3633119408)])
        self.assertEqual(state.state[-1], 3633119408)

    SHAPE = {"fps": 60, "endFrame": 12, "tracks": [{"curves": [[{"frame": 0, "weight": 0.},
             {"frame": 6, "weight": 1.}, {"frame": 12, "weight": 0.}]]}]}

    def _timer(self, events, **options):
        presets = {1: [{"facialId": 110, "weight": 1.}], 2: [{"facialId": 104, "weight": 1.}],
                   3: [{"facialId": 50, "weight": 1.}], 4: [{"facialId": 100, "weight": 1.}]}
        layers = {1110: {"type": 3, "suppressMask": 2, "flags": 2}, 1104: {"type": 3, "suppressMask": 0, "flags": 2},
                  1050: {"type": 3, "suppressMask": 2, "flags": 12}, 1100: {"type": 1, "suppressMask": 0, "flags": 2}}
        clock = {"audio_lead": 0, "duration": 30., "dt_per_frame": 1., "enable_frame": 0, "seed": 3, **options}
        return eyes.timer_blink_cues({"events": events}, presets, layers, self.SHAPE, **clock)

    def test_timer_starts_after_300_and_restarts_after_each_suppression(self):
        cues, coverage = self._timer([])
        frames = [round(cue["start"] * 60) for cue in cues]
        self.assertEqual(frames[0], 299)  # elapsed reaches 300 on the 300th update (frame 299)
        draw = eyes._Xorshift128(3)
        interval, expected = 300., [299]
        for _ in frames[1:]:
            interval = eyes.next_blink_interval(interval, draw.draw())
            expected.append(expected[-1] + math.ceil(interval))
        self.assertEqual(frames, expected)
        for cue in cues[:-1]:
            self.assertAlmostEqual(cue["stop"] - cue["start"], 12 / 60 / .8)  # the blink morph at rate 0.8
        self.assertEqual({cue["index"] for cue in cues}, {1})
        # op 20 from frame 100 for 400 frames: off until 489.2 (180 ms early), so the timer restarts at frame 490.
        cues, coverage = self._timer([_event(0, 20, 100, 400)])
        self.assertEqual(round(cues[0]["start"] * 60), 490 + 299)
        self.assertEqual(coverage["disabledWindows"], 1)
        # A suppressing layer (1110) does the same, and lasts through its fade-out (transOut / dt frames).
        values = {"controlId": 100, "transitionIn": 0, "transitionOut": 20, "playbackRate": 1., "reserved": 0}
        cues, coverage = self._timer([_event(0, 10, 100, 400, presetId=1, **values)])
        self.assertEqual(round(cues[0]["start"] * 60), 510 + 299)
        self.assertEqual(coverage["suppressingWindows"], 1)
        # Flag 0x4 (1050) skips the fade.
        cues, _ = self._timer([_event(0, 10, 100, 400, presetId=3, **values)])
        self.assertEqual(round(cues[0]["start"] * 60), 490 + 299)

    def test_timer_dt_is_required_and_scales_interval_fades_and_blink_alike(self):
        with self.assertRaisesRegex(TypeError, "dt_per_frame"):
            eyes.timer_blink_cues({"events": []}, {}, {}, {}, audio_lead=0, duration=3., enable_frame=0, seed=1)
        with self.assertRaisesRegex(TypeError, "enable_frame"):
            eyes.timer_blink_cues({"events": []}, {}, {}, {}, audio_lead=0, duration=3., dt_per_frame=1., seed=1)
        cues, _ = self._timer([], dt_per_frame=1000 / 60)  # if dt were milliseconds
        self.assertEqual(round(cues[0]["start"] * 60), 17)
        # The member update passes one dt to the timer, the fades and the layer playback (0x2b8b6-0x2b9d8), so
        # at two units per frame the interval, the suppressing fade-out and the blink all take half as long.
        values = {"controlId": 100, "transitionIn": 0, "transitionOut": 20, "playbackRate": 1., "reserved": 0}
        for dt in (1., 2.):
            cues, _ = self._timer([_event(0, 10, 100, 400, presetId=1, **values)], dt_per_frame=dt)
            # Off until 489.2 + 20 / dt (the fade); the first interval then takes 300 / dt frames.
            self.assertEqual(round(cues[0]["start"] * 60), 490 + 20 / dt + 300 / dt - 1)
            self.assertAlmostEqual(cues[0]["stop"] - cues[0]["start"], 12 / 60 / .8 / dt)
            self.assertEqual(cues[0]["curve"], eyes._blink_curve(self.SHAPE))
        for bad in (0, -1, float("nan"), "1"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "units per 60 Hz frame"):
                self._timer([], dt_per_frame=bad)

    def test_timer_blink_variants_and_cuts(self):
        values = {"controlId": 100, "transitionIn": 0, "transitionOut": 0, "playbackRate": 1., "reserved": 0}
        # 1104 (right smile wink) active at the first blink: the eboot picks 1305, unmapped by default.
        events = [_event(0, 10, 250, 100, presetId=2, **values)]
        cues, coverage = self._timer(events)
        self.assertNotIn(299, [round(cue["start"] * 60) for cue in cues])
        self.assertEqual(coverage["skippedBlinkLayers"], 1)
        cues, _ = self._timer(events, layer_indices={1100: 1, 1305: 13})
        self.assertEqual([(round(c["start"] * 60), c["index"], c["facialId"]) for c in cues[:2]][0], (299, 13, 1305))
        # A suppressing layer starting mid-blink removes the blink at once (0x2c24b).
        cues, coverage = self._timer([_event(0, 10, 304, 100, presetId=1, **values)])
        self.assertAlmostEqual(cues[0]["stop"], 304 / 60)
        self.assertEqual(coverage["truncatedBlinks"], 1)
        # 5 of 15 blink frames played: the curve is cut at 1/3 and rescaled, ending part-way up (2/3 closed).
        (t0, v0), (t1, v1) = cues[0]["curve"]
        self.assertEqual((t0, v0, t1), (0., 0., 1.))
        self.assertAlmostEqual(v1, 2 / 3)

    def test_op20_start_removes_a_playing_timer_blink_and_releases_its_layer(self):
        # op 20 at frame 304 turns the enabled timer off while the first blink (frames 299 to 314) plays, and
        # 0x2c2b0 unlinks every type 1 layer at once.
        cues, coverage = self._timer([_event(0, 20, 304, 100)])
        first = cues[0]
        self.assertEqual((first["start"], first["stop"], first["release"]), (299 / 60, 304 / 60, 304 / 60))
        (t0, v0), (t1, v1) = first["curve"]
        self.assertEqual((t0, v0, t1), (0., 0., 1.))
        self.assertAlmostEqual(v1, 2 / 3)
        self.assertEqual((coverage["op20CutBlinks"], coverage["truncatedBlinks"]), (1, 1))
        # The window ends at 393.2 (180 ms early), and the elapsed time restarts from 0 after it.
        self.assertGreaterEqual(round(cues[1]["start"] * 60), 394 + eyes.BLINK_TIMER_MIN_INTERVAL - 1)
        # A blink layer stays held after the blink until the next timer blink replaces it ...
        cues, coverage = self._timer([])
        self.assertEqual([cue["release"] for cue in cues[:-1]], [cue["start"] for cue in cues[1:]])
        self.assertEqual((cues[-1]["release"], coverage["op20CutBlinks"]), (30., 0))
        # ... or an op 10 end of a preset with its facial ID fades it out earlier (0x2d710): 320 + 30 - 10.8.
        values = {"controlId": 100, "transitionIn": 0, "transitionOut": 0, "playbackRate": 1., "reserved": 0}
        cues, _ = self._timer([_event(0, 10, 320, 30, presetId=4, **values)])
        self.assertEqual((cues[0]["stop"], cues[0]["release"]), (314 / 60, 340 / 60))

    def test_merge_follows_the_blink_layer_rules(self):
        curve = [(0., 0.), (.5, 1.), (1., 0.)]

        def timer(start, stop, release, layer=1100):
            return {"start": start, "stop": stop, "weight": 1., "index": 1, "facialId": layer, "curve": curve,
                    "release": release}

        def authored(start, stop):
            return {"start": start, "stop": stop, "weight": .5, "curve": curve}

        def spans(merged):
            return [(cue["start"], cue["stop"], cue.get("facialId")) for cue in merged]

        # A timer blink removes the blink layers before it adds its own (0x2bb83), so it cuts a playing blink.
        merged = eyes.merge_blink_cues([authored(1., 1.4)], [timer(1.2, 1.45, 2.)])
        self.assertEqual(spans(merged), [(1., 1.2, None), (1.2, 1.45, 1100)])
        self.assertEqual(merged[0]["curve"], [(0., 0.), (1., 1.)])
        # An authored blink that starts while the timer's 1100 layer is held is not restarted (0x2c660 returns
        # the held layer), whether the timer blink still plays or has ended; after the release it plays.
        merged = eyes.merge_blink_cues([authored(1.1, 1.5), authored(1.6, 2.), authored(2., 2.4)],
                                       [timer(1., 1.25, 2.)])
        self.assertEqual(spans(merged), [(1., 1.25, 1100), (2., 2.4, None)])
        # Released early (an op 10 end fades it out, +0x6c == 2), the layer restarts as the authored blink.
        merged = eyes.merge_blink_cues([authored(1.1, 1.5)], [timer(1., 1.25, 1.05)])
        self.assertEqual(spans(merged), [(1., 1.1, 1100), (1.1, 1.5, None)])
        # 1304 and 1305 are other layers: an authored blink plays beside them, and they still cut it.
        merged = eyes.merge_blink_cues([authored(1.1, 1.5)], [timer(1., 1.25, 2., 1304)])
        self.assertEqual(spans(merged), [(1., 1.25, 1304), (1.1, 1.5, None)])
        merged = eyes.merge_blink_cues([authored(1., 1.4)], [timer(1.2, 1.45, 2., 1305)])
        self.assertEqual(spans(merged), [(1., 1.2, None), (1.2, 1.45, 1305)])


if __name__ == "__main__":
    unittest.main()
