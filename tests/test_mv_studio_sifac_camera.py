"""Synthetic BSCAM camera cuts on the ordinary MV editor project schema."""

import importlib.util
import math
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from webtools.core import mv_studio, mv_studio_sifac_camera, mv_studio_timeline, sifac_stage_source


def synthesize(*, end=8, fps=60, translation=(), rotation=(), fov=()):
    formats = ("<II3f", "<II4f", "<II3f", "<IIf")
    channels = (translation, rotation, (), fov)
    offsets, body = [], bytearray()
    for fmt, channel in zip(formats, channels):
        offsets.append(116 + len(body) if channel else 0)
        for row in channel:
            body.extend(struct.pack(fmt, *row))
    header = struct.pack("<4sII4sff4i10fI4Q", b"BSCM", 0, 0, b"101\0", fps, end, *map(len, channels),
                         0, 0, 0, 0, 0, 0, 1, 1, 1, 40, 0, *offsets)

    def decoder(_data, _name):
        return SimpleNamespace(camera=SimpleNamespace(
            fps=fps, end_frame=end, base_pos=(0, 0, 0), base_rot=(0, 0, 0, 1), base_fov=40,
            translation=[(row[0], row[2:]) for row in translation],
            rotation=[(row[0], row[2:]) for row in rotation], fov=[(row[0], row[2]) for row in fov],
            translation_holds={row[0] for row in translation if row[1] == 2},
            rotation_holds={row[0] for row in rotation if row[1] == 2},
            fov_holds={row[0] for row in fov if row[1] == 2},
        ))

    return header + body, decoder


def sample_source():
    return synthesize(translation=((0, 0, 0, 0, 4), (2, 2, 2, 0, 4), (4, 0, 8, 0, 4), (8, 0, 12, 0, 4)),
                      rotation=((0, 0, 0, 0, 0, 1), (8, 0, 0, 1, 0, 0)),
                      fov=((0, 0, 40), (3, 2, 45), (6, 0, 60), (8, 0, 64)))


def convert(raw, parser, **options):
    arguments = dict(track_id="camera-synthetic", name="Synthetic camera", timeline_start=3,
                     source_axes="unity-left-handed-y-up", source_forward="negative-z",
                     meters_per_unit=1.0, source_fov="vertical-degrees")
    return mv_studio_sifac_camera.build_track(raw, parse_bscam=parser, **(arguments | options))


class SifacCameraTrackTests(unittest.TestCase):
    def test_independent_source_holds_become_hard_cuts(self):
        data, parser = sample_source()
        track = convert(data, parser)
        first, second, third = track["events"]
        poses = [event["values"]["keyframes"] for event in track["events"]]
        a, b, c = poses
        self.assertEqual([event["start"] for event in track["events"]], [3, 3 + 4 / 60, 3 + 6 / 60])
        self.assertAlmostEqual(third["start"] + third["duration"], 3 + 8 / 60)
        self.assertEqual([len(frames) for frames in poses], [5, 3, 3])
        self.assertEqual([frame["position"][0] for frame in a], [0, 1, 2, 2, 2])
        self.assertEqual(b[0]["position"][0], 8)
        self.assertEqual(a[-1]["fov"], b[0]["fov"])
        self.assertEqual(a[-1]["rotation"], b[0]["rotation"])
        self.assertEqual(b[-1]["fov"], 45)
        self.assertEqual(c[0]["fov"], 60)
        self.assertEqual(b[-1]["position"], c[0]["position"])
        self.assertEqual(c[-1]["time"], third["duration"])
        self.assertEqual(first["start"] + first["duration"], second["start"])
        self.assertEqual(second["start"] + second["duration"], third["start"])
        self.assertEqual(track["kind"], "camera")
        self.assertNotIn("binding", track)
        project = mv_studio._blank("Synthetic camera")
        project.update(duration=4, tracks=[track])
        self.assertTrue(mv_studio._document(project))

    def test_lens_and_basis_conversion_follow_explicit_conventions(self):
        data, parser = synthesize(end=1, translation=((0, 0, 1, 2, 3),), fov=((0, 0, 90),))
        track = convert(data, parser, source_axes="right-handed-y-up", source_forward="positive-z",
                        meters_per_unit=0.5, source_fov="horizontal-degrees", source_aspect=2)
        frame = track["events"][0]["values"]["keyframes"][0]
        self.assertEqual(frame["position"], [-0.5, 1, 1.5])
        self.assertEqual(frame["rotation"], [0, 1, 0, 0])
        self.assertAlmostEqual(frame["fov"], math.degrees(2 * math.atan(0.5)))

    def test_reference_viewer_basis_matches_the_rotated_stage_in_three(self):
        x, y, z, w = (0.5, 0.5, 0.5, 0.5)
        data, parser = synthesize(end=1, translation=((0, 0, 1, 2, 3),), rotation=((0, 0, x, y, z, w),))
        track = convert(data, parser, source_axes="right-handed-y-up-reflect-z")
        frame = track["events"][0]["values"]["keyframes"][0]
        self.assertEqual(frame["position"], [1, 2, -3])
        self.assertEqual(frame["rotation"], [-z, w, -x, y])
        # poseCamera reflects X into Three. Up to quaternion sign, this is
        # the raw right-handed camera with the same 180° Y parent as the stage.
        a, b, c, d = frame["rotation"]
        self.assertEqual([-a, b, c, -d], [z, w, -x, -y])
        self.assertEqual(frame["fov"], 40)

    def test_sparse_rotation_uses_the_reference_viewers_spherical_sampling(self):
        data, parser = synthesize(end=4, rotation=((0, 0, 0, 0, 0, 1), (4, 0, 0, 1, 0, 0)))
        frames = convert(data, parser)["events"][0]["values"]["keyframes"]
        self.assertAlmostEqual(frames[1]["rotation"][1], math.sin(math.pi / 8))
        self.assertAlmostEqual(frames[1]["rotation"][3], math.cos(math.pi / 8))

    def test_final_frame_cut_keeps_incoming_pose(self):
        data, parser = synthesize(end=2, fov=((0, 2, 25), (2, 0, 65)))
        outgoing, incoming = convert(data, parser)["events"]
        self.assertEqual(outgoing["values"]["keyframes"][-1]["fov"], 25)
        self.assertEqual(incoming["start"], outgoing["start"] + outgoing["duration"])
        self.assertEqual(incoming["duration"], 0)
        self.assertEqual(incoming["values"]["keyframes"][0]["fov"], 65)

    def test_source_offset_and_fractional_audio_end_keep_original_speed(self):
        data, parser = sample_source()
        first, second = convert(data, parser, source_start_frame=2, playback_duration=3.5 / 60)["events"]
        self.assertEqual(first["start"], 3)
        self.assertAlmostEqual(second["start"], 3 + 2 / 60)
        self.assertAlmostEqual(second["start"] + second["duration"], 3 + 3.5 / 60)
        self.assertEqual(first["values"]["keyframes"][0]["position"][0], 2)
        self.assertEqual(second["values"]["keyframes"][0]["position"][0], 8)
        self.assertEqual(second["values"]["keyframes"][-1]["position"][0], 9.5)

    def test_camera_import_records_source_origin_for_dance_import(self):
        data, parser = sample_source()
        modules = None, SimpleNamespace(parse_bscam=parser), None, None
        with TemporaryDirectory() as directory, patch.object(sifac_stage_source, "decoder_modules", return_value=modules):
            path = Path(directory) / "authored.bscam"
            path.write_bytes(data)
            result = mv_studio._asset(path, "camera", camera_timing={"start": 0, "sourceStartFrame": 2})
        self.assertEqual(result["asset"]["sourceTiming"], {"start": 0, "sourceStartFrame": 2})
        self.assertEqual(result["cameraTrack"]["events"][0]["values"]["keyframes"][0]["position"][0], 2)

    def test_native_camera_import_reuses_main_camera_slots_and_preserves_cuts(self):
        data, parser = sample_source()
        modules = None, SimpleNamespace(parse_bscam=parser), None, None
        track_id = "camera-donor"
        values = {key: 0 for key in mv_studio_timeline._TIMING_NATIVE}
        values.update(timeScale=1, blendIn=-1, blendOut=-1, postExtrapolationTime=1 / 60,
                      m_Position=dict.fromkeys("xyz", 0), m_EulerAngles=dict.fromkeys("xyz", 0),
                      m_RemoveStartOffset=0, asset="native:123", playableClass="AnimationPlayableAsset",
                      keyframes=[{"time": 0}, {"time": 1 / 60}])
        template = {"id": track_id + ":0", "label": "Donor", "start": 0, "duration": 1 / 60,
                    "values": values, "editableValues": [*mv_studio_timeline._TIMING_NATIVE, "keyframes"]}
        native = {"id": track_id, "kind": "camera", "nativeClass": "AnimationTrack",
                  "binding": "/EntryPoint/Live/Cameras/MainCamera", "events": [template]}
        with TemporaryDirectory() as directory, \
                patch.object(sifac_stage_source, "decoder_modules", return_value=modules), \
                patch.object(mv_studio, "_native", return_value=b"native"), \
                patch.object(mv_studio_timeline, "parse_timeline", return_value={"tracks": [native]}):
            path = Path(directory) / "authored.bscam"
            path.write_bytes(data)
            result = mv_studio._asset(path, "camera", camera_timing={"nativeToken": "native", "duration": 7.5 / 60})
        replacement = result["cameraTrack"]
        self.assertEqual(native["binding"], replacement["binding"])
        pairs = list(mv_studio_timeline._event_pairs(native, replacement["events"]))
        self.assertEqual([before["values"]["asset"] for before, after in pairs], ["native:123"] * 3)
        first, second, third = replacement["events"]
        self.assertEqual([event["id"] for event in replacement["events"]],
                         [track_id + ":0", track_id + ":u1", track_id + ":u2"])
        self.assertEqual((first["values"]["keyframes"][-1]["position"][0],
                          second["values"]["keyframes"][0]["position"][0]), (2, 8))
        self.assertEqual((second["values"]["keyframes"][-1]["fov"],
                          third["values"]["keyframes"][0]["fov"]), (45, 60))
        self.assertAlmostEqual(third["start"] + third["duration"], 7 / 60)
        self.assertEqual(template["values"]["postExtrapolationTime"], 1 / 60)
        self.assertEqual(first["values"]["postExtrapolationTime"], 0)

    def test_invalid_inputs_fail_before_returning_a_track(self):
        data, parser = sample_source()
        with self.assertRaisesRegex(ValueError, "invalid channel table"):
            convert(data[:-1], parser)
        with self.assertRaisesRegex(ValueError, "timeline limit"):
            convert(data, parser, timeline_start=3600)
        with self.assertRaisesRegex(ValueError, "aspect ratio"):
            convert(data, parser, source_fov="horizontal-degrees")
        data, parser = synthesize(fov=((2, 0, 20), (1, 0, 40)))
        with self.assertRaisesRegex(ValueError, "invalid or missing channel keys"):
            convert(data, parser)

    @unittest.skipUnless(importlib.util.find_spec("sifac_bmarc"), "requires Noesis-llsifac on PYTHONPATH")
    def test_actual_noesis_parser_decodes_the_same_synthetic_fixture(self):
        from sifac_bmarc import parse_bscam

        data, parser = sample_source()
        self.assertEqual(convert(data, parse_bscam), convert(data, parser))


if __name__ == "__main__":
    unittest.main()
