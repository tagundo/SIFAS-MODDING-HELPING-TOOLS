"""Tests of native material envelopes compiled from synthetic score cues."""

import unittest

from webtools.core.sifac_stage_emission import compile_program
from webtools.core.sifac_stage_material_motion import compile_native_material_curves


_MATERIALS = {"lamp": {"vEmissionRgba": [.1, .2, .3, 1.], "vModifierRgba": [1., 1., 1., 1.],
                      "gEmissionByShader": [{"shader": "test", "rgba": [2., 0., 0., .5]}],
                      "uvOffset": [0., .5]}}
_PALETTE = [[1., 1., 1., 1.], [.5, .25, 1., .5]]


def _take(name, *channels):
    return {"name": name, "fps": 4., "endFrame": 4., "tracks": [{"material": "lamp", "channels": channels}]}


def _event(name, start, duration, order, *, clip_in=0., repeat=True, mode=0):
    return {"id": f"{name}:{order}", "start": start, "duration": duration,
            "values": {"animationTake": name, "clipIn": clip_in, "repeat": repeat, "sourceCueOrder": [order, 0]},
            "stageSourceCue": {"kind": 1, "loopMode": 3 if repeat else 0, "unknownIds": [-1, 0, -1],
                               "materialPalette": {"selectorMode": 1, "applyMode": mode}}}


def _curves(takes, events, duration=4.):
    program = compile_program(_MATERIALS, takes, [{"events": events}], palette=_PALETTE, controller_palette=[0, 1])
    return {curve["property"]: curve["keys"] for curve in compile_native_material_curves(program, duration=duration)}


def _sample(keys, at):
    for left, right in zip(keys, keys[1:]):
        if left[0] <= at < right[0]:
            return left[1] if left[4] else left[1] + left[3] * (at - left[0])
    return keys[-1][1]


class MaterialMotionTests(unittest.TestCase):
    def test_score_order_overrides_same_property_then_reveals_earlier_clip(self):
        ramp = {"code": 10, "frames": [0., 4.], "values": [[.2, 0., 0.], [2.2, 0., 0.]]}
        held = {"code": 10, "frames": [0.], "values": [[4., 0., 0.]]}
        takes = [_take("ramp", ramp), _take("held", held)]
        events = [_event("held", 0., .25, 1), _event("ramp", 0., .75, 0)]
        keys = _curves(takes, events)["_EmissiveColor.r"]
        self.assertAlmostEqual(_sample(keys, .125), 2.1)
        self.assertAlmostEqual(_sample(keys, .25), .45)
        self.assertAlmostEqual(_sample(keys, .5), .7)
        self.assertLess(keys[-3][0], .75)
        self.assertTrue(keys[-3][4])
        self.assertAlmostEqual(_sample(keys, .75), .2)

    def test_partial_repeat_preserves_score_phase_halfway_and_inverts_unity_v(self):
        uv = {"code": 5, "frames": [0., 2., 4.], "values": [[0.], [.75], [1.]],
              "frameExtras": [[0, 0], [4, 2], [8, 0]]}
        keys = _curves([_take("scroll", uv)], [_event("scroll", 1., 1.25, 0, clip_in=.25)])["_MainTex.offset.y"]
        self.assertAlmostEqual(_sample(keys, .2), -.5)
        self.assertAlmostEqual(_sample(keys, 1.), -.375)
        self.assertAlmostEqual(_sample(keys, 1.25), -.75)
        self.assertAlmostEqual(_sample(keys, 1.7), -.75)
        self.assertAlmostEqual(_sample(keys, 1.75), 0.)
        self.assertAlmostEqual(_sample(keys, 2.125), -.5625)
        self.assertAlmostEqual(_sample(keys, 2.25), -.5)

    def test_palette_modifier_replaces_rgba_after_packed_channels_and_keeps_vertex_emission_unscaled(self):
        rgb = {"code": 9, "frames": [0.], "values": [[13.8, 30.9, 236.4]]}
        alpha = {"code": 6, "frames": [0.], "values": [[32.9]]}
        emissive = {"code": 10, "frames": [0.], "values": [[4., 0., 0.]]}
        takes = [_take("paint", rgb, alpha, emissive)]
        plain = _curves(takes, [_event("paint", 1., 1., 0)])
        self.assertAlmostEqual(_sample(plain["_TintColor.r"], 1.5), 13 / 255)
        self.assertAlmostEqual(_sample(plain["_TintColor.a"], 1.5), 32 / 255)
        painted = _curves(takes, [_event("paint", 1., 1., 0, mode=1)])
        self.assertAlmostEqual(_sample(painted["_TintColor.r"], 1.5), 128 / 255)
        self.assertAlmostEqual(_sample(painted["_TintColor.g"], 1.5), 64 / 255)
        self.assertAlmostEqual(_sample(painted["_TintColor.a"], 1.5), 128 / 255)
        self.assertAlmostEqual(_sample(painted["_EmissiveColor.r"], 1.5), 4.1)

    def test_requires_explicit_character_palette_for_a_palette_dependent_cue(self):
        emissive = {"code": 10, "frames": [0.], "values": [[4., 0., 0.]]}
        program = compile_program(_MATERIALS, [_take("paint", emissive)],
                                  [{"events": [_event("paint", 1., 1., 0)]}], palette=_PALETTE)
        with self.assertRaisesRegex(ValueError, "source character palette and selector"):
            compile_native_material_curves(program, duration=3.)

    def test_uv_only_cue_uses_its_authored_values_without_a_palette(self):
        uv = {"code": 4, "frames": [0.], "values": [[.25]]}
        program = compile_program(_MATERIALS, [_take("scroll", uv)],
                                  [{"events": [_event("scroll", 1., 1., 0)]}])
        curve, = compile_native_material_curves(program, duration=3.)
        self.assertEqual(curve["property"], "_MainTex.offset.x")
        self.assertEqual(_sample(curve["keys"], 1.5), .25)
