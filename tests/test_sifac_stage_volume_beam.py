"""Synthetic depth and shape checks for the registered shaft renderer input."""

from math import radians
from struct import pack, unpack
import unittest

from webtools.core import sifac_stage_volume_beam as beam


_CUE = {"rendererMode": 1, "alternateTargetSelector": 0, "fallbackDistance": 6.,
        "angleDegrees": 60., "projectionValue": 2., "additionalWord": 0}


class StageVolumeBeamTests(unittest.TestCase):
    def test_source_length_angle_and_radius_are_separate_controls(self):
        shaft = beam.registered_shaft(_CUE)
        self.assertEqual(shaft["radialCoefficients"], [1., -1., 7.])
        self.assertEqual(shaft["outerHalfAngle"], radians(30.))
        self.assertEqual(shaft["angularExponent"], 2.)
        corners = beam.billboard_corners(shaft, (1., 2., -4.), (1., 0., 0.))
        self.assertEqual(corners, [(x, 2. + side * shaft["halfWidth"], -4.)
                                   for x in (1., 7.) for side in (-1., 1.)])
        self.assertEqual(beam.billboard_corners(shaft, (0., 0., -4.), (0., 0., -1.)), [])

    def test_billboard_uses_lit_cone_rgb_and_independent_camera_depth_alpha(self):
        shaft = beam.registered_shaft(_CUE)
        inputs = {"origin": (-4., 0., -20.), "forward": (1., 0., 0.), "view_position": (2.5, 0., -20.),
                  "vertex_color": (1., .5, 1., .8), "light_rgb": (.5, 1., .5),
                  "light_intensity": 2., "alpha_multiplier": .5}
        result = beam.sample_billboard(shaft, scene_z=-20.5, **inputs)
        self.assertEqual(result, [.5, .5, .5, .2])
        self.assertEqual(beam.sample_billboard(shaft, scene_z=-19., **inputs), [.5, .5, .5, 0.])
        outside = beam.sample_billboard(shaft, scene_z=-20.5, **{**inputs, "view_position": (-4., 3., -20.)})
        self.assertEqual(outside, [0., 0., 0., .2])

    def test_unsupported_modes_are_distinct_from_bad_registered_dimensions(self):
        self.assertIsNone(beam.registered_shaft({**_CUE, "rendererMode": 0}))
        self.assertIsNone(beam.registered_shaft({**_CUE, "alternateTargetSelector": 4}))
        self.assertIsNone(beam.registered_shaft({**_CUE, "fallbackDistance": 0}))
        self.assertIsNone(beam.registered_shaft({**_CUE, "angleDegrees": 180}))
        with self.assertRaisesRegex(ValueError, "spotlight dimensions"):
            beam.registered_shaft({**_CUE, "projectionValue": float("nan")})

    def test_only_positive_authored_core_size_enables_the_white_core_pass(self):
        inputs = {"origin": (1., 1., -4.), "view_position": (1., 2., -4.),
                  "vertex_color": (1., .5, 1., .8), "light_rgb": (.5, 1., .5),
                  "light_intensity": 2., "alpha_multiplier": .5}
        self.assertIsNone(beam.sample_core(beam.registered_shaft(_CUE)["core"], **inputs))
        size_word, = unpack("<I", pack("<f", 2.))
        core = beam.registered_shaft({**_CUE, "additionalWord": size_word})["core"]
        self.assertEqual(core["textureRgba"], [1., 1., 1., 1.])
        self.assertEqual(beam.sample_core(core, **inputs), [.25, .25, .25, .4])
        self.assertEqual(beam.sample_core(core, **{**inputs, "view_position": (1., 4., -4.)}), [0., 0., 0., .4])
