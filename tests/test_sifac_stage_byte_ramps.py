"""Byte-quantized packed-colour ramps (code 6/9): one held byte per 60 fps lane frame."""

from fractions import Fraction
import math
import os
from pathlib import Path
from struct import pack, unpack
import unittest

from webtools.core import sifac_stage_source as source
from webtools.core.sifac_stage_emission import compile_program
from webtools.core.sifac_stage_material_motion import (byte_ramp_channels, compile_native_material_curves,
                                                       source_lane_fades)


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


def _clip_end(event, window_ms):
    """A compile_cues(loop0="clip_end") event: ``duration`` is the lane end, ``window_ms`` the uncut window."""
    return {**event, "values": {**event["values"], "laneEnd": "clip_end", "windowMilliseconds": window_ms,
                                "windowStop": event["start"] + window_ms / 1000, "fadeOutFrames": 8}}


def _fade(byte, step, count=8):
    """Independent float32 evaluation of the eboot cue fade multiply (0x22dd5a..0x22dd78)."""
    import numpy as np

    weight = np.float32(1) - np.float32(step) / np.float32(count)
    return math.trunc(float(np.float32(np.float32(np.float32(byte) / np.float32(255.)) * weight) * np.float32(255.)))


_LONG_RAMP = {"code": 6, "frames": [0., 30., 90., 120.], "values": [[255.], [100.3], [240.9], [17.]]}
_UV = {"code": 4, "frames": [0., 120.], "values": [[0.], [-1.]]}
_ONE_KEY = {"code": 6, "frames": [0.], "values": [[255.]]}


class SourceLaneEndTests(unittest.TestCase):
    """A3-lanes: material channels follow the DECISIONS 2.3 lane ends and the B1 cue fade (60 Hz frames)."""

    def lane_bytes(self, keys, start, frames):
        return [round(_unity(keys, f32(start + frame / 60)) * 255) for frame in range(frames)]

    def test_the_eboot_fade_bytes(self):
        self.assertEqual([_fade(255, step) for step in range(9)], [255, 223, 191, 159, 127, 95, 63, 31, 0])
        current, compounded = 255, []
        for step in range(9):
            current = _fade(current, step)
            compounded.append(current)
        self.assertEqual(compounded, [255, 223, 167, 104, 52, 19, 4, 0, 0])

    def test_clip_end_plays_to_the_take_end_and_holds_the_last_frame(self):
        # 2 s take, lane 1.0 -> 4.0 s (window 3.5 s: no fade inside the lane).
        event = _clip_end(_event("ray", 1., 3., 0), 3534)
        curves = _curves([_take("ray", [_LONG_RAMP, _UV], end_frame=120.)], [event], 6., byte_quantized_ramps=True,
                         source_lane_ends=True)
        alpha = self.lane_bytes(curves["_TintColor.a"], 1., 180)
        self.assertEqual(alpha[:120], [_reference_byte(_LONG_RAMP, 0, 60., Fraction(frame, 60)) for frame in range(120)])
        self.assertEqual(set(alpha[120:]), {17})  # the take-end byte, held to the lane end
        self.assertEqual(_unity(curves["_TintColor.a"], f32(4.)), 1.)  # then the material rests
        uv = curves["_MainTex.offset.x"]
        self.assertEqual([round(key[0], 9) for key in uv], [0., 1., 3., 4., 6.])
        self.assertEqual([key[1] for key in uv], [0., 0., -1., 0., 0.])  # play to -1.0, hold to 4.0, rest
        self.assertEqual(uv[2][3], 0.)
        default = _curves([_take("ray", [_LONG_RAMP, _UV], end_frame=120.)], [_event("ray", 1., 3., 0)], 6.,
                          byte_quantized_ramps=True)
        self.assertEqual(self.lane_bytes(default["_TintColor.a"], 1., 180)[120:], [255] * 60)  # before: rest

    def test_a_keyed_mod_alpha_is_multiplied_then_returns_to_the_clip(self):
        # Window 1034 ms: k_exp = ceil(62.04) = 63; j = 0..8 at lane frames 63..71, the clip byte from frame 72.
        event = _clip_end(_event("ray", 1., 2., 0), 1034)
        keys = _curves([_take("ray", [_LONG_RAMP], end_frame=120.)], [event], 4., byte_quantized_ramps=True,
                       source_lane_ends=True)["_TintColor.a"]
        clip = [_reference_byte(_LONG_RAMP, 0, 60., Fraction(frame, 60)) for frame in range(120)]
        expected = [_fade(byte, frame - 63) if 63 <= frame <= 71 else byte for frame, byte in enumerate(clip)]
        self.assertEqual(self.lane_bytes(keys, 1., 120), expected)
        self.assertEqual(expected[71], 0)
        self.assertNotEqual(expected[63:72], clip[63:72])
        self.assertEqual(expected[72:], clip[72:])

    def test_a_one_key_mod_alpha_compounds_to_zero_and_holds(self):
        uv = {"code": 4, "frames": [0., 120.], "values": [[0.], [-1.]]}
        event = _clip_end(_event("ray", 1., 2., 0), 1034)
        curves = _curves([_take("ray", [_ONE_KEY, uv], end_frame=120.)], [event], 4., byte_quantized_ramps=True,
                         source_lane_ends=True)
        alpha = self.lane_bytes(curves["_TintColor.a"], 1., 120)
        self.assertEqual(alpha, [255] * 63 + [255, 223, 167, 104, 52, 19, 4, 0, 0] + [0] * 48)
        self.assertEqual(_unity(curves["_TintColor.a"], f32(3.)), 1.)  # stop(1) restores the material
        self.assertEqual(_unity(curves["_TintColor.a"], f32(.5)), 1.)
        without = _curves([_take("ray", [_ONE_KEY, uv], end_frame=120.)], [_event("ray", 1., 2., 0)], 4.,
                          byte_quantized_ramps=True)
        self.assertNotIn("_TintColor.a", without)  # a rest-valued constant: no curve before
        cut = _clip_end(_event("ray", 1., 1., 0), 1034)  # lane cut (re-trigger) before expiry: no fade
        self.assertNotIn("_TintColor.a", _curves([_take("ray", [_ONE_KEY], end_frame=120.)], [cut], 4.,
                                                 byte_quantized_ramps=True, source_lane_ends=True))

    def test_lists_the_fades(self):
        program = _program([_take("ray", [_ONE_KEY], end_frame=120.)], [_clip_end(_event("ray", 1., 2., 0), 1034)])
        row, = source_lane_fades(program, duration=4.)
        self.assertEqual({key: row[key] for key in ("event", "material", "fadeOutFrames", "sourceKeys", "form")},
                         {"event": "ray:0", "material": "ray", "fadeOutFrames": 8, "sourceKeys": 1,
                          "form": "compounding, then held"})
        self.assertEqual((row["fadeStart"], row["laneStop"]), (1. + 63 / 60, 3.))

    def test_refusals_and_the_unchanged_default(self):
        takes = [_take("ray", [_LONG_RAMP], end_frame=120.)]
        lanes = [_clip_end(_event("ray", 1., 2., 0), 1034)]
        with self.assertRaisesRegex(ValueError, "need byte-quantized ramps"):
            _curves(takes, lanes, 4., source_lane_ends=True)
        with self.assertRaisesRegex(ValueError, "compile its material curves with source_lane_ends"):
            _curves(takes, lanes, 4., byte_quantized_ramps=True)
        looped = [{**_event("ray", 1., 2., 0, repeat=True), "values": {
            **_event("ray", 1., 2., 0, repeat=True)["values"], "loop2": "finish_cycle_hold", "windowStop": 2.,
            "windowMilliseconds": 1000, "cycleFinish": 3., "fadeOutFrames": 8}}]
        with self.assertRaisesRegex(ValueError, "only loop-mode 0"):
            _curves(takes, looped, 4., byte_quantized_ramps=True, source_lane_ends=True)
        dim = {"code": 6, "frames": [0.], "values": [[128.]]}
        with self.assertRaisesRegex(ValueError, "fade start is ambiguous"):
            _curves([_take("ray", [dim], end_frame=120.)], lanes, 4., byte_quantized_ramps=True, source_lane_ends=True)
        replaced = {**lanes[0], "stageSourceCue": {**lanes[0]["stageSourceCue"],
                                                   "materialPalette": {"selectorMode": 1, "applyMode": 1}}}
        with self.assertRaisesRegex(ValueError, "palette-replaced modifier"):
            _curves(takes, [replaced], 4., byte_quantized_ramps=True, source_lane_ends=True)
        plain = [_event("ray", 1., 2., 0), _event("ray", 3., .5, 1, clip_in=.2, repeat=True)]
        self.assertEqual(_curves(takes, plain, 4., byte_quantized_ramps=True),
                         _curves(takes, plain, 4., byte_quantized_ramps=True, source_lane_ends=True))
        self.assertEqual(_program(takes, plain), _program(takes, plain))
        self.assertFalse(any("laneEnd" in event for event in _program(takes, plain)["events"]))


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
