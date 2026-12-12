"""Exercise the Noesis public JSON bridge with synthetic camera tracks."""

import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from test_mv_studio_camera_bake import quaternion_camera
from test_mv_studio_camera_import import synthetic_shot
from webtools.core.mv_studio_camera_import import replace_shot_keyframes
from webtools.tools.mv_camera_convert import convert


_UNITY = {"source_axes": "unity-left-handed-y-up", "source_forward": "positive-z",
          "meters_per_unit": 1, "source_fov": "vertical-degrees"}


def source():
    held = {"pos": [1, 2, 3], "rot": [0, 0, 0, 1], "fov": 60}
    return {"format": "sifac-camera/1", "name": "Synthetic rail", "fps": 4, "frame_count": 3, "up_axis": "y",
            "frames": [{"t": 0, **held}, {"t": 0.25, **held},
                       {"t": 0.45, "pos": [4, 5, 6], "rot": [0, 0.5, 0, math.sqrt(3) / 2], "fov": 60}]}


def encode(track):
    return json.dumps(track).encode()


class NoesisCameraConversionTests(unittest.TestCase):
    def test_preserves_held_samples_and_off_grid_endpoint(self):
        output = convert(encode(source()), **_UNITY)
        result = json.loads(output)
        self.assertEqual(result["format"], "mv-camera-track/1")
        frames = result["frames"]
        self.assertEqual([point["time"] for point in frames], [0, 0.25, 0.45])
        for field in ("position", "rotation", "fov"):
            self.assertEqual(frames[0][field], frames[1][field])
        shot = synthetic_shot(quaternion_camera(10, rate=20), 10)
        imported = replace_shot_keyframes(output, shot)
        self.assertEqual(imported[0]["rotation"], [0, 1, 0, 0])
        self.assertEqual(imported[5]["position"], [1, 2, 3])
        self.assertEqual(imported[-1]["position"], [4, 5, 6])

    def test_explicit_mirror_negative_forward_scale_and_horizontal_lens(self):
        track = source()
        track["frames"][-1]["rot"] = [0.2, 0.3, 0.4, 0.5]
        doc = json.loads(convert(encode(track), source_axes="right-handed-y-up", source_forward="negative-z",
                                 meters_per_unit=0.01, source_fov="horizontal-degrees", source_aspect=2))
        first, _, last = doc["frames"]
        self.assertEqual(first["position"], [-0.01, 0.02, 0.03])
        self.assertEqual(first["rotation"], [0, 1, 0, 0])
        self.assertEqual(last["rotation"], [0.4, 0.5, 0.2, 0.3])
        self.assertAlmostEqual(first["fov"], math.degrees(2 * math.atan(math.tan(math.pi / 6) / 2)))

    def test_rejects_incomplete_source_or_unknown_dimensions(self):
        for field, value in (("up_axis", "z"), ("fps", 0), ("frame_count", 4)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                track = source()
                track[field] = value
                convert(encode(track), **_UNITY)
        with self.assertRaisesRegex(ValueError, "aspect ratio"):
            convert(encode(source()), **{**_UNITY, "source_fov": "horizontal-degrees"})
        with self.assertRaisesRegex(ValueError, "must be positive"):
            convert(encode(source()), **{**_UNITY, "meters_per_unit": 0})
        track = source()
        track["frames"][-1]["t"] = 0.25
        with self.assertRaisesRegex(ValueError, "increase strictly"):
            convert(encode(track), **_UNITY)

    def test_module_command_writes_new_track_without_overwriting(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary)
            input_file, output = base / "camera.json", base / "shot.json"
            input_file.write_bytes(encode(source()))
            command = [sys.executable, "-m", "webtools.tools.mv_camera_convert", str(input_file), str(output),
                       "--source-axes", "unity-left-handed-y-up", "--source-forward", "positive-z",
                       "--meters-per-unit", "1", "--source-fov", "vertical-degrees"]
            subprocess.run(command, check=True, capture_output=True)
            expected = output.read_bytes()
            self.assertEqual(json.loads(expected)["format"], "mv-camera-track/1")
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)
            self.assertEqual(output.read_bytes(), expected)
            self.assertEqual(input_file.read_bytes(), encode(source()))


if __name__ == "__main__":
    unittest.main()
