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


def _many_key_take(counts, joints=None):
    """One ANSK rotation channel per joint, ``counts[i]`` keys each (frames 0, 1, 2, ...), all on one quaternion."""
    joints = joints or [f"Pivot{index}" for index in range(len(counts))]
    source = bytearray()
    _chunk(source, b"ANHD", pack("<4sff", b"019\0", 60, max(counts)))
    header = _chunk(source, b"ANSK", bytes(16))
    values = _chunk(source, b"DATA", pack("<4f", .8, 0, 0, .6))
    rows = []
    for joint, count in zip(joints, counts):
        name = _chunk(source, b"DATA", joint.encode() + b"\0")
        frames = _chunk(source, b"DATA", b"".join(pack("<fII", frame, 0, 0) for frame in range(count)))
        channels = _chunk(source, b"DATA", pack("<QQII", frames, values, count, 3))
        rows.append(pack("<QQIHH", name, channels, 0x1234, 1, 0))
    tracks = _chunk(source, b"DATA", b"".join(rows))
    pack_into("<QHH", source, header, tracks, len(rows), len(rows))
    _chunk(source, b"\0" * 4, b"")
    return bytes(source)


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

    def test_an_overlapping_window_takes_the_joint_over_from_its_start(self):
        """sifac_native_stage.SAME_JOINT_RULE (unverified by research r20): a looping spotlight main stays attached
        (frozen) after its window, so the most recently attached window owns the rotation; the previous rule refuses
        the overlap. The 2 s take makes the cut window's phase (3 s) equal the uncut one's (1 s) modulo its length."""
        stage, overlap = _stage_and_cues([(1., 3.), (2., 1.)])
        with self.assertRaisesRegex(ValueError, "concurrent rotation blending"):
            sifac_native_stage.build_motion_curves(stage, overlap, 6., bindings="previous")
        _, sequential = _stage_and_cues([(1., 1.), (2., 1.)])
        self.assertEqual(sifac_native_stage.build_motion_curves(stage, overlap, 6.),
                         sifac_native_stage.build_motion_curves(stage, sequential, 6.))
        with self.assertRaisesRegex(ValueError, "same-joint binding rule"):
            motion.build_rotation_curves(stage, overlap, 6., {}, (1, 1, 1, 1), bindings="last")

    def test_first_frame_and_unknown_sample_modes(self):
        stage, cues = _stage_and_cues([(0., 1.)])
        first = sifac_native_stage.build_motion_curves(stage, cues, 1.)[0]["keys"][0]
        self.assertEqual(first[0], 0.)
        self.assertAlmostEqual(first[1], -.8)
        for flags in (2, 4, 0x1ff):
            stage, cues = _stage_and_cues([(0., 1.)], flags=flags)
            with self.assertRaisesRegex(ValueError, "unsupported rotation interpolation"):
                sifac_native_stage.build_motion_curves(stage, cues, 1.)

    def test_modes_one_and_three_sample_like_mode_zero(self):
        # r21 A12: the engine's only mode test is a left key of mode 2 (hold); 0, 1 and 3 are bit-identical.
        stage, cues = _stage_and_cues([(1., 2.5), (4.5, 1.)])
        expected = sifac_native_stage.build_motion_curves(stage, cues, 6.)
        for flags in (1, 3, 0x101, 0x303):
            stage, cues = _stage_and_cues([(1., 2.5), (4.5, 1.)], flags=flags)
            self.assertEqual(sifac_native_stage.build_motion_curves(stage, cues, 6.), expected, flags)
        keys = [(0., (0., 0., 0., 1.), 1), (4., (.8, 0., 0., .6), 2)]
        self.assertEqual(motion._key_values(keys, (1, 1, 1, 1), 2, (0., 0., 0., 1.)),
                         motion._key_values([(f, q, 0) for f, q, _ in keys], (1, 1, 1, 1), 2, (0., 0., 0., 1.)))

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

    def test_key_limit_is_per_channel_like_the_original_16_bit_cursor(self):
        """MAX_CHANNEL_KEYS_RULE: a take with 80000 keys over two channels reads (it used to hit the 64000-key
        material preview budget); a channel with 65535 keys reads; a channel with 65536 keys is refused, because
        the original's key locator never leaves its forward scan there (16-bit cursor + 1 wraps to 0 at 0x4f0136
        while count - 1 = 65535 at 0x4f0139); a joint bound twice has its own message."""
        self.assertEqual(motion.MAX_CHANNEL_KEYS, 65535)
        take = motion.read_bma_rotations(_many_key_take([40_000, 40_000]))
        self.assertEqual({joint: len(keys) for joint, keys in take["rotations"].items()},
                         {"Pivot0": 40_000, "Pivot1": 40_000})
        self.assertEqual(len(motion.read_bma_rotations(_many_key_take([65_535]))["rotations"]["Pivot0"]), 65_535)
        with self.assertRaisesRegex(ValueError, "65536 keys, more than the 65535"):
            motion.read_bma_rotations(_many_key_take([65_536]))
        with self.assertRaisesRegex(ValueError, "binds the rotation of joint 'Pivot' twice"):
            motion.read_bma_rotations(_many_key_take([2, 2], joints=["Pivot", "Pivot"]))

    def test_key_limit_matches_the_original_locator_forward_scan(self):
        """A literal model of the forward scan 0x4f0117..0x4f0165 (cursor at [rdi+0x22] = count - 1 as the
        binary-search end path 0x4f0166/0x4f01a4 stores it, time past every key): it reaches the clamp exit
        0x4f016e for every count up to MAX_CHANNEL_KEYS and spins for one key more."""
        def scan_exits(count, steps=200_000):
            last, eax = count - 1, count - 1          # 0x4f012c dec r8d; 0x4f0128 movzx eax, word [rdi+0x22]
            for _ in range(steps):
                ecx = eax + 1                         # 0x4f0130 lea ecx, [rax+1]
                esi = ecx & 0xffff                    # 0x4f0136 movzx esi, cx
                if last < esi:                        # 0x4f0139 cmp r8d, esi; jb 0x4f016e
                    return True
                eax = ecx                             # 0x4f0153; t >= key[esi] keeps looping (0x4f0155)
            return False
        self.assertTrue(all(scan_exits(count) for count in (1, 2, 1000, motion.MAX_CHANNEL_KEYS)))
        self.assertFalse(scan_exits(motion.MAX_CHANNEL_KEYS + 1))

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


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class SourceRotationKeyModeTests(unittest.TestCase):
    def test_st019_mode_one_rotation_channels_are_accepted(self):
        """r21 A13: mode-1 inner rotation keys exist only on st019 (sakura wood_all_001 5489, wood_all_002 3590,
        head_001 20, head_002 22); every rotation channel of those clips now samples like mode 0."""
        members = sifac_stage_source.read_motion_members(Path(_PACS) / "st019.pac")
        inner, channels = {}, {}
        for clip in ("019_move_wood_all_001", "019_move_wood_all_002", "019_move_head_001", "019_move_head_002"):
            take = motion.read_bma_rotations(members[f"motion.pac/{clip}.bmarc"])
            inner[clip] = sum(flags & 255 == 1 for keys in take["rotations"].values() for *_, flags in keys[:-1])
            for keys in take["rotations"].values():
                times, values = motion._key_values(keys, (1, 1, 1, 1), take["fps"], (0., 0., 0., 1.))
                self.assertEqual(len(times), len(keys))
                zero = [(frame, quaternion, 0) for frame, quaternion, _ in keys]
                self.assertEqual((times, values), motion._key_values(zero, (1, 1, 1, 1), take["fps"], (0., 0., 0., 1.)))
            # The channels the old mode-0-only rule refused.
            channels[clip] = sum(any(flags & 255 for *_, flags in keys[:-1]) for keys in take["rotations"].values())
        self.assertEqual(inner, {"019_move_wood_all_001": 5489, "019_move_wood_all_002": 3590,
                                 "019_move_head_001": 20, "019_move_head_002": 22})
        self.assertEqual(channels, {"019_move_wood_all_001": 30, "019_move_wood_all_002": 30,
                                    "019_move_head_001": 10, "019_move_head_002": 11})


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class SourceRotationKeyLimitTests(unittest.TestCase):
    def test_every_stage_rotation_take_reads_under_the_per_channel_bound(self):
        """All 703 ANHD members of the 30 stage motion archives: the per-channel bound changes no result (at most
        6973 rotation keys in one channel, st102 102_bg_ship_003; at most 57316 in one take, st002 balloon). The one
        refusal, st101 101_kaidan_01, binds a joint twice and keeps its own message."""
        native = sifac_stage_source.decoder_modules()[0]
        members, refused, most = 0, {}, (0, 0)
        stages = sorted(Path(_PACS).glob("st*.pac"))
        self.assertEqual(len(stages), 30)
        for pac in stages:
            raw, _ = sifac_stage_source._read_pac(pac, None)
            data = sifac_stage_source._arc(raw, native).get("motion.pac", b"")
            if data.startswith(b"cmp\0"):
                data = sifac_stage_source._decompress(data, native)
            for name, offset, size in native.parse_arc(data):
                if not name.casefold().endswith(".bmarc"):
                    continue
                for member in sifac_stage_source._bmarc_members(data[offset:offset + size], native):
                    if not member.startswith(b"ANHD"):
                        continue
                    members += 1
                    try:
                        take = motion.read_bma_rotations(member)
                    except ValueError as error:
                        refused[f"{pac.stem}/{name}"] = str(error)
                        continue
                    counts = [len(keys) for keys in (take or {"rotations": {}})["rotations"].values()]
                    most = max(most[0], max(counts, default=0)), max(most[1], sum(counts))
        self.assertEqual(members, 703)
        self.assertEqual(most, (6973, 57316))
        self.assertEqual(list(refused), ["st101/101_kaidan_01.bmarc"])
        self.assertIn("binds the rotation of joint 'LiveStage_root' twice", refused["st101/101_kaidan_01.bmarc"])
