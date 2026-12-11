"""Synthetic spotlight motion tracks on the native stage clock."""

from math import hypot
import os
from pathlib import Path
from struct import pack, pack_into
import unittest

from tests.test_sifac_stage_material_curves import _chunk
from tests.test_sifac_stage_special_controls import _spotlight
from webtools.core import sifac_native_stage, sifac_stage_source, sifac_stage_spotlight_motion as motion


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


def _zero_length_take(frame=0., end=0.):
    """One key per channel and an ANHD end of 0, as st012 spotlight_01."""
    source = bytearray()
    _chunk(source, b"ANHD", pack("<4sff", b"012\0", 60, end))
    header = _chunk(source, b"ANSK", bytes(16))
    name = _chunk(source, b"DATA", b"FixturePivot\0")
    frames = _chunk(source, b"DATA", pack("<fII", frame, 0, 0))
    values = _chunk(source, b"DATA", pack("<4f", .8, 0, 0, .6))
    channels = _chunk(source, b"DATA", pack("<QQII", frames, values, 1, 3))
    tracks = _chunk(source, b"DATA", pack("<QQIHH", name, channels, 0x1234, 1, 0))
    pack_into("<QHH", source, header, tracks, 1, 1)
    _chunk(source, b"\0" * 4, b"")
    return source


def _stage_and_cues(windows, flags=0, source=None):
    take = motion.read_bma_rotations(_rotation_take(flags)[0] if source is None else source)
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

    def test_zero_length_clip_steps_to_and_holds_its_frame_zero_pose(self):
        # The player clamps a zero-length clip's time to 0 with no division
        # (0x466190), so a looping cue shows the one-key pose and holds it.
        self.assertEqual(motion.read_bma_rotations(_zero_length_take())["endFrame"], 0.)
        self.assertEqual(motion._windows(1., 3., .5, 0., True), [(1., 3., 0.)])
        stage, cues = _stage_and_cues([(1., 2.)], source=_zero_length_take())
        curves = sifac_native_stage.build_motion_curves(stage, cues, 6.)
        self.assertEqual({curve["path"] for curve in curves}, {"StageRoot/FixturePivot"})
        x, _, _, w = ([key[:2] + [key[-1]] for key in curve["keys"]] for curve in curves)
        self.assertEqual([key[0] for key in x], [0., 1., 3.])
        self.assertEqual((x[0][1], x[0][2]), (0., True))
        for key in x[1:]:
            self.assertAlmostEqual(key[1], -.8)
        for key in w[1:]:
            self.assertAlmostEqual(key[1], .6)

    def test_zero_length_clip_keeps_its_key_and_timing_limits(self):
        with self.assertRaisesRegex(ValueError, "key reference"):
            motion.read_bma_rotations(_zero_length_take(frame=1.))
        with self.assertRaisesRegex(ValueError, "timing"):
            motion.read_bma_rotations(_zero_length_take(end=-1.))


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class SourceZeroLengthSpotlightTests(unittest.TestCase):
    """st012 spotlight_01: ANHD end 0, 17 one-key tracks, cues 40/41 (kind 3, loopMode 1)."""

    def test_st012_cue_40_steps_the_spot_heads_to_the_frame_zero_pose(self):
        stage = sifac_stage_source.load_native(Path(_PACS) / "st012.pac")
        take = stage["sourceSpotlightRotations"]["spotlight_01"]
        self.assertEqual((take["endFrame"], len(take["rotations"])), (0., 17))
        self.assertTrue(all(len(keys) == 1 and keys[0][0] == 0. for keys in take["rotations"].values()))
        cues = {cue["id"]: cue for cue in stage["sourceCues"]}
        self.assertEqual({cue: (cues[cue]["kind"], cues[cue]["clip"], cues[cue]["loopMode"]) for cue in (40, 41)},
                         {40: (3, "spotlight_01", 1), 41: (3, "spotlight_01", 1)})
        events = [{"id": "0", "start": 1., "duration": 2., "stageSourceCue": cues[40], "values": {}}]
        curves = sifac_native_stage.build_motion_curves(stage, [{"events": events}], 6.)
        self.assertEqual(sorted({curve["path"].rsplit("/", 1)[-1] for curve in curves}),
                         [f"spot_head00{index}" for index in range(1, 6)])
        for curve in curves:
            rest, *held = curve["keys"]
            self.assertEqual((rest[0], rest[-1], [key[0] for key in held]), (0., True, [1., 3.]))
            self.assertEqual(held[0][1], held[1][1])
