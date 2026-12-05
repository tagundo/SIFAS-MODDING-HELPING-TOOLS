"""Synthetic spotlight motion tracks on the native stage clock."""

from math import hypot
from struct import pack, pack_into
import unittest

from tests.test_sifac_stage_material_curves import _chunk
from tests.test_sifac_stage_special_controls import _spotlight
from webtools.core import sifac_native_stage, sifac_stage_spotlight_motion as motion


def _rotation_take(flags=0):
    source = bytearray()
    _chunk(source, b"ANHD", pack("<4sff", b"019\0", 2, 4))
    header = _chunk(source, b"ANSK", bytes(16))
    name = _chunk(source, b"DATA", b"FixturePivot\0")
    frames = _chunk(source, b"DATA", pack("<fIIfII", 0, 16, flags, 4, 0, 0))
    values = _chunk(source, b"DATA", pack("<8f", 0, 0, 0, 1, .8, 0, 0, .6))
    channels = _chunk(source, b"DATA", pack("<QQII", frames, values, 2, 3))
    tracks = _chunk(source, b"DATA", pack("<QQIHH", name, channels, 0x1234, 1, 0))
    pack_into("<QHH", source, header, tracks, 1, 1)
    _chunk(source, b"\0" * 4, b"")
    return source, frames


def _stage_and_cues(windows, flags=0):
    take = motion.read_bma_rotations(_rotation_take(flags)[0])
    take["rotations"]["UnrelatedPivot"] = take["rotations"]["FixturePivot"]
    nodes = [{"name": name, "parent": parent, "rotation": (0., 0., 0., 1.)}
             for name, parent in (("StageRoot", None), ("FixturePivot", 0), ("fixture_anchor_1", 1),
                                  ("UnrelatedPivot", 0))]
    stage = {"hierarchy": {"nodes": nodes}, "motionTakes": [], "materialTakes": [],
             "sourceMaterialEmission": {}, "sourceSpotlightRotations": {"fixture_move": take}}
    cue = _spotlight()
    events = [{"id": str(index), "start": start, "duration": duration, "stageSourceCue": cue, "values": {}}
              for index, (start, duration) in enumerate(windows)]
    return stage, [{"events": events}]


class StageSpotlightMotionTests(unittest.TestCase):
    def test_raw_quaternions_use_float_frames_and_relative_key_offsets(self):
        source, frames = _rotation_take(0x100)
        pack_into("<f", source, frames + 12, 3.75)
        take = motion.read_bma_rotations(source)
        self.assertEqual((take["fps"], take["endFrame"]), (2, 4))
        start, end = take["rotations"]["FixturePivot"]
        self.assertEqual((start[0], start[2], end), (0, 0x100, (3.75, (0, 0, 0, 1), 0)))
        self.assertAlmostEqual(start[1][0], .8)
        for edit, value in ((0, pack("<f", float("nan"))), (4, pack("<I", 32))):
            with self.subTest(edit=edit):
                broken = source.copy()
                broken[frames + edit:frames + edit + 4] = value
                with self.assertRaisesRegex(ValueError, "key reference"):
                    motion.read_bma_rotations(broken)

    def test_native_clip_loops_freezes_and_restarts_within_its_attachment_chain(self):
        stage, cues = _stage_and_cues([(1., 2.5), (4.5, 1.)])
        curves = sifac_native_stage.build_motion_curves(stage, cues, 6.)
        self.assertEqual({curve["path"] for curve in curves}, {"StageRoot/FixturePivot"})
        self.assertEqual([curve["property"] for curve in curves], ["localRotation." + axis for axis in "xyzw"])
        x = {key[0]: key for key in curves[0]["keys"]}
        self.assertEqual((x[0.][1], x[0.][-1]), (0., True))
        self.assertAlmostEqual(x[1.][1], -.8)
        before_loop = motion._previous_f32(3.)
        self.assertEqual((x[before_loop][1], x[before_loop][-1]), (0., True))
        self.assertAlmostEqual(x[3.][1], -.8)
        self.assertEqual(x[3.5][1], x[4.5][1])
        self.assertTrue(x[3.5][-1])
        self.assertAlmostEqual(x[3.5][1], -.6 / hypot(.6, .7))

    def test_first_frame_and_unknown_sample_modes(self):
        stage, cues = _stage_and_cues([(0., 1.)])
        first = sifac_native_stage.build_motion_curves(stage, cues, 1.)[0]["keys"][0]
        self.assertEqual(first[0], 0.)
        self.assertAlmostEqual(first[1], -.8)
        stage, cues = _stage_and_cues([(0., 1.)], flags=2)
        with self.assertRaisesRegex(ValueError, "unsupported rotation interpolation"):
            sifac_native_stage.build_motion_curves(stage, cues, 1.)
