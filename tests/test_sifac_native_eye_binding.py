"""Authored blink and gaze commands bound to synthetic native member lanes."""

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
        # The crossfade curves are complementary at every 60 Hz update: (1 - k)^n out, 1 - (1 - k)^n in.
        for (x_out, v_out), (x_in, v_in) in zip(first["mixOutCurve"], second["mixInCurve"]):
            self.assertEqual(x_out, x_in)
            self.assertAlmostEqual(v_out + v_in, 1., places=12)
        self.assertEqual(len(second["mixInCurve"]), 57)
        self.assertAlmostEqual(second["mixInCurve"][1][1], .08)
        self.assertLessEqual(1 - second["mixInCurve"][-1][1], eyes.GAZE_SETTLE_RESIDUAL)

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
        self.assertEqual(second["mixInCurve"][-1][0], 1.)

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


if __name__ == "__main__":
    unittest.main()
