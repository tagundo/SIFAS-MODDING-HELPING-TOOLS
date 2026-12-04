"""Import original synthetic camera samples through the native camera writer."""

from copy import deepcopy
import json
import math
import unittest
from unittest.mock import patch

from test_mv_studio_camera_bake import points, quaternion_camera, saved
from webtools.core import mv_studio_camera_import as importer
from webtools.core import mv_studio_timeline as studio


def synthetic_shot(tree, frame_count):
    duration = (frame_count - 1) / tree["m_SampleRate"]
    return {"duration": duration, "editableValues": ["keyframes"],
            "values": {"playableClass": "AnimationPlayableAsset", "keyframes": points(tree, duration)}}


def source(duration):
    return {
        "format": "mv-camera-track/1", "coordinateSystem": "unity-left-handed-y-up-z-forward",
        "timeUnit": "seconds", "positionUnit": "meters", "rotationFormat": "quaternion-xyzw",
        "fovUnit": "vertical-degrees", "frames": [
            {"time": 0, "position": [-1, 2, -3], "rotation": [0, 0, 0, 2], "fov": 40},
            {"time": duration, "position": [5, 4, 3], "rotation": [0, -math.sqrt(3), 0, -1], "fov": 52},
        ],
    }


def encode(track):
    return json.dumps(track).encode()


class CameraTrackImportTests(unittest.TestCase):
    def test_import_preserves_exact_native_grid_and_writes_a_shot(self):
        tree = quaternion_camera(5, rate=29.970001220703125)
        shot = synthetic_shot(tree, 5)
        baseline = deepcopy(shot)
        points_before = shot["values"]["keyframes"]
        frames = importer.replace_shot_keyframes(encode(source(round(shot["duration"], 6))), shot)

        self.assertEqual(shot, baseline)
        self.assertEqual([point["time"] for point in frames], [point["time"] for point in points_before])
        self.assertEqual(frames[0]["position"], [-1, 2, -3])
        self.assertEqual(frames[-1]["position"], [5, 4, 3])
        middle = frames[2]
        self.assertAlmostEqual(middle["position"][0], 2, places=4)
        self.assertAlmostEqual(middle["position"][1], 3, places=4)
        self.assertAlmostEqual(middle["position"][2], 0, places=4)
        self.assertAlmostEqual(middle["rotation"][1], math.sqrt(3) / 2, places=4)
        self.assertAlmostEqual(middle["rotation"][3], -0.5, places=4)
        self.assertAlmostEqual(middle["fov"], 46, places=4)

        revised = deepcopy(shot)
        revised["values"]["keyframes"] = frames
        studio._write_camera(tree, {}, shot, revised)
        parsed = points(saved(tree), shot["duration"])
        self.assertEqual([frame["time"] for frame in parsed], [frame["time"] for frame in frames])
        for expected, actual in zip(frames, parsed):
            self.assertAlmostEqual(expected["fov"], actual["fov"], places=5)
            for expected_axis, actual_axis in zip(expected["position"], actual["position"]):
                self.assertAlmostEqual(expected_axis, actual_axis, places=6)
            self.assertAlmostEqual(abs(sum(a * b for a, b in zip(expected["rotation"], actual["rotation"]))), 1)

    def test_explicit_fit_preserves_endpoints_and_irregular_source_timing(self):
        shot = synthetic_shot(quaternion_camera(5, rate=4.0), 5)
        track = source(2)
        track["frames"].insert(1, {"time": 0.5, "position": [10, 10, -10], "rotation": [0, 0, 0, -1], "fov": 60})
        with self.assertRaisesRegex(ValueError, "duration differs"):
            importer.replace_shot_keyframes(encode(track), shot)

        result = importer.replace_shot_keyframes(encode(track), shot, fit_to_shot=True)
        self.assertEqual([point["time"] for point in result], [0, 0.25, 0.5, 0.75, 1])
        self.assertEqual(result[1]["position"], [10, 10, -10])
        self.assertEqual(result[1]["rotation"], [0, 1, 0, 0])
        self.assertEqual(result[1]["fov"], 60)
        self.assertAlmostEqual(result[2]["fov"], 60 + (52 - 60) / 3)
        self.assertEqual(result[-1]["fov"], 52)

    def test_native_rig_faces_where_the_authored_camera_looks(self):
        tree = quaternion_camera(5, rate=4.0)
        shot = synthetic_shot(tree, 5)
        track = source(1)
        pitch = math.radians(30)
        track["frames"][1]["rotation"] = [math.sin(pitch / 2), 0, 0, math.cos(pitch / 2)]
        frames = importer.replace_shot_keyframes(encode(track), shot)
        revised = deepcopy(shot)
        revised["values"]["keyframes"] = frames
        studio._write_camera(tree, {}, shot, revised)
        stored_frames = points(saved(tree), shot["duration"])

        def native_forward(rotation):
            x, y, z, w = rotation
            return [-2 * (x * z + y * w), -2 * (y * z - x * w), 2 * (x * x + y * y) - 1]

        self.assertEqual(native_forward(stored_frames[0]["rotation"]), [0, 0, 1])
        pitched = native_forward(stored_frames[-1]["rotation"])
        self.assertAlmostEqual(pitched[0], 0)
        self.assertAlmostEqual(pitched[1], -math.sin(pitch))
        self.assertAlmostEqual(pitched[2], math.cos(pitch))

    def test_rejects_ambiguous_coordinates_and_invalid_samples(self):
        shot = synthetic_shot(quaternion_camera(5, rate=4.0), 5)
        vectors = ({"time": 0}, {"time": float("nan")}, {"position": [0, 1]}, {"position": [0, 1, 10**500]},
                   {"rotation": [0, 0, 0, 0]}, {"fov": True}, {"fov": 180}, {"fov": float("inf")})
        for override in vectors:
            with self.subTest(override=override), self.assertRaises(ValueError):
                track = source(1)
                track["frames"][1].update(override)
                importer.replace_shot_keyframes(encode(track), shot)
        track = source(1)
        track["coordinateSystem"] = "y-up"
        with self.assertRaisesRegex(ValueError, "axes"):
            importer.replace_shot_keyframes(encode(track), shot)
        repeated_field = encode(source(1)).replace(b'"fov": 52', b'"fov": 60, "fov": 52')
        with self.assertRaisesRegex(ValueError, "repeats"):
            importer.replace_shot_keyframes(repeated_field, shot)
        for raw in (b"\xff", b"[" * 4096):
            with self.subTest(raw=raw[:16]), self.assertRaisesRegex(ValueError, "UTF-8 JSON"):
                importer.replace_shot_keyframes(raw, shot)

    def test_rejects_unsupported_shots_and_bounds_file_size(self):
        shot = synthetic_shot(quaternion_camera(5, rate=4.0), 5)
        raw = encode(source(1))
        for field, value in (("clipIn", 0.1), ("timeScale", 2), ("playableClass", "AnimationClip")):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "editable native camera shot"):
                changed = deepcopy(shot)
                changed["values"][field] = value
                importer.replace_shot_keyframes(raw, changed)
        shot["values"]["keyframes"][2]["time"] = 0.25
        with self.assertRaisesRegex(ValueError, "invalid native sample grid"):
            importer.replace_shot_keyframes(raw, shot)
        fresh = synthetic_shot(quaternion_camera(5, rate=4.0), 5)
        with patch.object(importer, "MAX_FILE_BYTES", len(raw) - 1), self.assertRaisesRegex(ValueError, "16 MiB"):
            importer.replace_shot_keyframes(raw, fresh)


if __name__ == "__main__":
    unittest.main()
