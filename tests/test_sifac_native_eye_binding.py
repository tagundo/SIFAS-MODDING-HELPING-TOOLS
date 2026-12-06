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


if __name__ == "__main__":
    unittest.main()
