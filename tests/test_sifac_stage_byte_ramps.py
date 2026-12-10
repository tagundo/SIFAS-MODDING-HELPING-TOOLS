"""Byte-quantized packed-colour ramps (code 6/9): one held byte per 60 fps lane frame."""

from fractions import Fraction
import math
import os
from pathlib import Path
from struct import pack, unpack
import unittest

from webtools.core import sifac_stage_source as source
from webtools.core.sifac_stage_emission import compile_program
from webtools.core.sifac_stage_material_motion import byte_ramp_channels, compile_native_material_curves


_MATERIALS = {"ray": {"vEmissionRgba": [0., 0., 0., 1.], "vModifierRgba": [1., 1., 1., 1.],
                      "gEmissionByShader": [], "uvOffset": [0., 0.]}}


def f32(value):
    return unpack("<f", pack("<f", value))[0]


def _take(name, channels, *, fps=60., end_frame=12.):
    return {"name": name, "fps": fps, "endFrame": end_frame, "tracks": [{"material": "ray", "channels": channels}]}


def _event(name, start, duration, order, *, clip_in=0., repeat=False):
    return {"id": f"{name}:{order}", "start": start, "duration": duration,
            "values": {"animationTake": name, "clipIn": clip_in, "repeat": repeat, "sourceCueOrder": [order, 0]},
            "stageSourceCue": {"kind": 1, "loopMode": 3 if repeat else 0, "unknownIds": [-1, 0, -1],
                               "materialPalette": {"selectorMode": 1, "applyMode": 0}}}


def _program(takes, events):
    return compile_program(_MATERIALS, takes, [{"events": events}], palette=[[1., 1., 1., 1.]],
                           controller_palette=[0, 0])


def _curves(takes, events, duration, **options):
    return {curve["property"]: curve["keys"]
            for curve in compile_native_material_curves(_program(takes, events), duration=duration, **options)}


def _reference_byte(channel, axis, fps, seconds):
    """Independent evaluator: exact linear interpolation of the stored keys, then the stored-byte rule."""
    position = Fraction(seconds) * Fraction(fps)
    frames = [Fraction(frame) for frame in channel["frames"]]
    values = [Fraction(row[axis]) for row in channel["values"]]
    modes = [word & 255 for _, word in channel.get("frameExtras", [])] or [0] * len(frames)
    value = values[0] if position < frames[0] else values[-1]
    for index in range(len(frames) - 1):
        if frames[index] <= position < frames[index + 1]:
            if modes[index] == 2:
                value = values[index]
            else:
                share = (position - frames[index]) / (frames[index + 1] - frames[index])
                value = values[index] * (1 - share) + values[index + 1] * share
    return math.trunc(value) & 255


def _unity(keys, stamp):
    """Unity value of held keys at a float32 clip time (last key at or before it)."""
    value = keys[0][1]
    for key in keys:
        if f32(key[0]) <= stamp:
            value = key[1]
    return f32(value)


_RAMP = {"code": 6, "frames": [0., 2., 4., 6., 9., 12.],
         # 0.25 -> 1.75 is exactly 1.0 at frame 1 and 1.75 -> 2.25 exactly 2.0 at frame 3 (truncation must not
         # lower them); 200.7 -> 3.3 falls over 3 frames; 3.3 -> 3.3 holds.
         "values": [[.25], [1.75], [2.25], [200.7], [3.3], [3.3]]}


class ByteRampTests(unittest.TestCase):
    def check_lane_frames(self, keys, channel, event, fps, take_frames, rest=1.):
        start, clip_in = event["start"], event["values"]["clipIn"]
        period = Fraction(take_frames) / Fraction(fps)
        frames = math.ceil(event["duration"] * 60)
        for frame in range(frames):
            local = Fraction(clip_in) + Fraction(frame, 60)
            if event["values"]["repeat"]:
                local %= period
            elif local >= period:
                break
            expected = _reference_byte(channel, 0, fps, local)
            for stamp in (f32(start + frame / 60), f32(start + (frame + .5) / 60)):
                if stamp >= f32(start + event["duration"]):
                    continue
                value = _unity(keys, stamp)
                self.assertEqual(value, f32(expected / 255), (frame, stamp))
                self.assertEqual(round(value * 255), expected)
                self.assertLess(abs(value * 255 - expected), 1e-4)

    def test_default_still_rejects_the_ramp(self):
        with self.assertRaisesRegex(ValueError, "requiring byte quantization"):
            _curves([_take("ray", [_RAMP])], [_event("ray", 1., 1., 0)], 3.)

    def test_every_lane_frame_holds_the_truncated_byte(self):
        keys = _curves([_take("ray", [_RAMP])], [_event("ray", 1., 1., 0)], 3., byte_quantized_ramps=True)["_TintColor.a"]
        self.check_lane_frames(keys, _RAMP, _event("ray", 1., 1., 0), 60., 12.)
        # Lane frames 0..11 hold 0 1 1 2 2 101 200 134 69 3 3 3; the rest alpha (255) is before and after.
        self.assertEqual([(round((key[0] - 1) * 60), round(key[1] * 255)) for key in keys[1:-1]],
                         [(0, 0), (1, 1), (3, 2), (5, 101), (6, 200), (7, 134), (8, 69), (9, 3), (12, 255)])
        self.assertEqual((keys[0][:2], keys[-1][:2]), ([0., 1.], [3., 1.]))
        self.assertTrue(all(key[0] == f32(key[0]) for key in keys))
        self.assertTrue(all(key[2] == key[3] == 0. for key in keys))
        # Step tangents: every key followed by a different value holds; only the final constant span is linear.
        self.assertTrue(all(key[4] for key, following in zip(keys, keys[1:]) if following[1] != key[1]))
        self.assertEqual(keys[-2][1], keys[-1][1])
        self.assertTrue(all(left[1] != right[1] for left, right in zip(keys, keys[1:-1])))
        # After the one-shot take (12 frames = 0.2 s) the rest modifier alpha returns, as before.
        self.assertEqual(_unity(keys, f32(1.25)), 1.)
        self.assertEqual(_unity(keys, f32(.5)), 1.)

    def test_a_frame_that_repeats_the_previous_byte_adds_no_key(self):
        flat = {"code": 6, "frames": [0., 60.], "values": [[10.], [12.]]}
        keys = _curves([_take("ray", [flat], end_frame=60.)], [_event("ray", 2., 1., 0)], 4.,
                       byte_quantized_ramps=True)["_TintColor.a"]
        self.assertEqual([(round(key[0] * 60), round(key[1] * 255)) for key in keys],
                         [(0, 255), (120, 10), (150, 11), (180, 255), (240, 255)])

    def test_repeat_phase_and_a_30_fps_take_use_lane_frames(self):
        channel = {"code": 6, "frames": [0., 3., 6.], "values": [[0.], [255.], [0.]]}
        event = _event("ray", .5, 1.3, 0, clip_in=.1, repeat=True)
        keys = _curves([_take("ray", [channel], fps=30., end_frame=6.)], [event], 2.,
                       byte_quantized_ramps=True)["_TintColor.a"]
        self.check_lane_frames(keys, channel, event, 30., 6.)

    def test_rgb_ramp_is_quantized_per_axis(self):
        rgb = {"code": 9, "frames": [0., 4.], "values": [[0., 255., 7.5], [255., 0., 7.9]]}
        curves = _curves([_take("ray", [rgb], end_frame=4.)], [_event("ray", 0., 1., 0)], 1.,
                         byte_quantized_ramps=True)
        self.assertEqual(sorted(curves), ["_TintColor.b", "_TintColor.g", "_TintColor.r"])
        for axis, prop in enumerate(("_TintColor.r", "_TintColor.g", "_TintColor.b")):
            for frame in range(4):
                expected = _reference_byte(rgb, axis, 60., Fraction(frame, 60))
                self.assertEqual(_unity(curves[prop], f32(frame / 60)), f32(expected / 255))
        self.assertEqual([round(key[1] * 255) for key in curves["_TintColor.r"]], [0, 63, 127, 191, 255, 255])
        # 7.5 -> 7.9 never leaves byte 7, so blue keeps the previous piecewise-constant compile.
        self.assertEqual([round(key[1] * 255) for key in curves["_TintColor.b"]], [7, 255, 255])

    def test_later_score_cue_still_wins_over_a_byte_ramp(self):
        held = {"code": 6, "frames": [0.], "values": [[128.]]}
        takes = [_take("ray", [_RAMP]), _take("held", [held], end_frame=60.)]
        events = [_event("ray", 0., 1., 0), _event("held", .05, .05, 1)]
        keys = _curves(takes, events, 1., byte_quantized_ramps=True)["_TintColor.a"]
        self.assertEqual(_unity(keys, f32(.06)), f32(128 / 255))
        # 0.11 s lies in lane frame 6 (0.1 s): the frame value, not a value interpolated at 0.11 s.
        self.assertEqual(_unity(keys, f32(.11)), f32(_reference_byte(_RAMP, 0, 60., Fraction(6, 60)) / 255))
        self.assertEqual(_unity(keys, f32(.11)), f32(200 / 255))

    def test_option_changes_nothing_that_compiled_before(self):
        step = {"code": 6, "frames": [0., 2., 4.], "values": [[10.], [200.], [3.]],
                "frameExtras": [[0, 2], [4, 2], [8, 0]]}
        same_byte = {"code": 6, "frames": [0., 4.], "values": [[3.2], [3.9]]}
        emissive = {"code": 10, "frames": [0., 4.], "values": [[.2, 0., 0.], [2.2, 0., 0.]]}
        uv = {"code": 4, "frames": [0., 2., 4.], "values": [[0.], [.75], [1.]]}
        for channels in ([step], [same_byte], [emissive, uv], [step, emissive]):
            takes = [_take("ray", channels, end_frame=4.)]
            for events in ([_event("ray", .5, 1., 0)], [_event("ray", 0., 2., 0, clip_in=.03, repeat=True)]):
                self.assertEqual(_curves(takes, events, 2.5), _curves(takes, events, 2.5, byte_quantized_ramps=True))

    def test_default_keeps_the_previous_local_segments_call(self):
        from unittest.mock import patch
        from webtools.core import sifac_stage_material_motion as motion

        original, calls = motion._local_segments, []

        def wrapper(channel, values, fps, duration):  # e.g. the pipeline's diagnostic probe has this signature
            calls.append(fps)
            return original(channel, values, fps, duration)

        step = {"code": 6, "frames": [0., 2.], "values": [[10.], [200.]], "frameExtras": [[0, 2], [4, 0]]}
        takes, events = [_take("ray", [step], end_frame=4.)], [_event("ray", .5, 1., 0)]
        expected = _curves(takes, events, 2.)
        with patch.object(motion, "_local_segments", wrapper):
            self.assertEqual(_curves(takes, events, 2.), expected)
        self.assertEqual(calls, [60.])

    def test_every_byte_survives_the_float32_unity_value(self):
        for byte in range(256):
            value = f32(byte / 255)
            self.assertEqual(round(value * 255), byte)
            self.assertLess(abs(value * 255 - byte), 1e-4)

    def test_lists_the_ramped_channels(self):
        program = _program([_take("ray", [_RAMP, {"code": 9, "frames": [0.], "values": [[255., 255., 255.]]}])],
                           [_event("ray", 1., 1., 0)])
        self.assertEqual(byte_ramp_channels(program), [
            {"take": "ray", "material": "ray", "code": 6, "property": "_TintColor.a", "sourceKeys": 6,
             "rampSegments": 4, "events": ["ray:0"]}])


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceByteRampTests(unittest.TestCase):
    def test_st011_grass_ray_alpha_every_frame_of_the_take(self):
        raw, _ = source._read_pac(Path(_PACS) / "st011.pac", None)
        native, bmarc, _, _ = source.decoder_modules()
        packs = source._arc(raw, native)
        colors = {}
        source._stage_model(packs, native, bmarc, material_colors=colors)
        _, takes, _ = source._stage_motions(source._motion_files(packs, native), native, bmarc)
        take, = [take for take in takes if take["name"] == "grass_ray"]
        channel, = [channel for track in take["tracks"] if track["material"] == "stendgrass_ray_mt"
                    for channel in track["channels"] if channel["code"] == 6]
        self.assertEqual((take["fps"], take["endFrame"], len(channel["frames"])), (60., 1200., 118))
        event = {"id": "grass_ray:0", "start": 7.5, "duration": 20., "values": {
            "animationTake": "grass_ray", "clipIn": 0, "repeat": False, "sourceCueOrder": [0, 0]},
            "stageSourceCue": {"kind": 1, "loopMode": 0, "unknownIds": [-1, 3, -1],
                               "materialPalette": {"selectorMode": 1, "applyMode": 0}}}
        program = compile_program(colors, takes, [{"events": [event]}], palette=[[1., 1., 1., 1.]],
                                  controller_palette=[0, 0])
        with self.assertRaisesRegex(ValueError, "requiring byte quantization"):
            compile_native_material_curves(program, duration=97.5)
        curves = compile_native_material_curves(program, duration=97.5, byte_quantized_ramps=True)
        keys, = [curve["keys"] for curve in curves
                 if (curve["material"], curve["property"]) == ("stendgrass_ray_mt", "_TintColor.a")]
        expected = [_reference_byte(channel, 0, 60., Fraction(frame, 60)) for frame in range(1200)]
        self.assertEqual((expected[0], max(expected), expected.index(255), expected[1190]), (0, 255, 80, 0))
        for frame, byte in enumerate(expected):
            self.assertEqual(_unity(keys, f32(7.5 + frame / 60)), f32(byte / 255), frame)
        changes = sum(left != right for left, right in zip(expected, expected[1:]))
        rest = round(colors["stendgrass_ray_mt"]["vModifierRgba"][3] * 255)
        # One key per byte change inside the take, plus the take onset and its end (rest), plus 0 and 97.5 s.
        self.assertEqual(len(keys), changes + 2 + (expected[0] != rest) + (expected[-1] != rest))


if __name__ == "__main__":
    unittest.main()
