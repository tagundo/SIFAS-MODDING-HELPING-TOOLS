"""The SIFAC near-camera node-alpha fade (eboot 0x46bd50), simulated from MAD node rows, BML nodes and the BSCM camera."""

import hashlib
import math
import os
from pathlib import Path
from struct import pack, pack_into
import unittest
import zipfile

import numpy as np

from tests.test_sifac_stage_material_curves import _chunk
from webtools.core import sifac_shader_table
from webtools.core import sifac_stage_node_fade as fade
from webtools.core import sifac_stage_source as source


def _mad(rows):
    """rows: (name, w2, w3, w4, far, near)."""
    table = 60
    names = table + 0x60 * len(rows)
    data = bytearray(names)
    data[:8] = b"mad\x00200\0"
    pack_into("<H", data, 8, len(rows))
    pack_into("<I", data, 0x14, table)
    text = bytearray()
    for index, (name, w2, w3, w4, far, near) in enumerate(rows):
        row = table + index * 0x60
        pack_into("<5I2f", data, row, 0x1234 + index, names + len(text), w2, w3, w4, far, near)
        text += name.encode() + b"\0"
    return bytes(data + text)


def _node(name, parent="", parent_index=0xFFFF, translation=(0, 0, 0), sphere=0, *, scale=(1, 1, 1),
          rotation=(0, 0, 0), centre=(0, 0, 0), kind=0):
    """One NODE descriptor; ``kind`` is the type byte +0x64, ``sphere`` the flag byte +0x66."""
    return {"name": name, "parent": parent, "parentIndex": parent_index, "translation": translation, "scale": scale,
            "rotation": rotation, "centre": centre, "type": kind, "sphere": sphere}


def _bml(nodes, materials, draws):
    """nodes: ``_node`` dicts; draws: (node, mesh, material).

    The names live in a leading chunk the reader skips; the record chunks follow it.
    """
    text, refs = bytearray(), {}

    def string(value):
        if value not in refs:
            refs[value] = 40 + len(text)
            text.extend(value.encode() + b"\0")
        return refs[value]

    chunks = []
    for node in nodes:
        payload = bytearray(0x68)
        pack_into("<QQ9f", payload, 0, string(node["name"]), string(node["parent"]), *node["translation"],
                  *node["scale"], *node["rotation"])
        pack_into("<3f", payload, 0x4c, *node["centre"])
        pack_into("<H", payload, 0x60, node["parentIndex"])
        payload[0x64], payload[0x66] = node["type"], node["sphere"]
        chunks.append((b"NODE", payload))
    chunks += [(b"MATE", pack("<Q", string(name)) + bytes(0x30)) for name in materials]
    chunks += [(b"DRAW", pack("<3I", *draw)) for draw in draws]
    data = bytearray(b"BML\0\x10\0\0\0" + bytes(20)) + pack("<4sII", b"TEXT", len(text), 4 << 16) + text
    data += bytes(-len(data) % 4)
    for tag, payload in chunks:
        data += pack("<4sII", tag, len(payload), 4 << 16) + payload
    return bytes(data)


def _take(tracks, end=10.0):
    """A BMA member with one ANSK track per joint: tracks = {joint: {code: [(frame, values), ...]}}."""
    source = bytearray()
    _chunk(source, b"ANHD", pack("<4sff", b"012\0", 60, end))
    header = _chunk(source, b"ANSK", bytes(16))
    rows, total = bytearray(), 0
    for joint, channels in tracks.items():
        name = _chunk(source, b"DATA", joint.encode() + b"\0")
        table = bytearray()
        for code, keys in channels.items():
            width = 4 * len(keys[0][1])
            frames = _chunk(source, b"DATA", b"".join(pack("<fII", frame, index * width, 0)
                                                      for index, (frame, _) in enumerate(keys)))
            values = _chunk(source, b"DATA", b"".join(pack(f"<{len(value)}f", *value) for _, value in keys))
            table += pack("<QQII", frames, values, len(keys), code)
        rows += pack("<QQIHH", name, _chunk(source, b"DATA", bytes(table)), 0x1234, len(channels), 0)
        total += len(channels)
    pack_into("<QHH", source, header, _chunk(source, b"DATA", bytes(rows)), len(tracks), total)
    _chunk(source, b"\0" * 4, b"")
    return bytes(source)


def _bscm(keys):
    """keys: (frame, mode, x, y, z) for the position channel."""
    data = bytearray(0x74)
    data[:4] = b"BSCM"
    pack_into("<H", data, 10, 4)
    pack_into("<ff", data, 16, 60.0, float(keys[-1][0] + 1))
    pack_into("<I", data, 24, len(keys))
    pack_into("<Q", data, 84, 0x74)
    return bytes(data) + b"".join(pack("<II3f", *key) for key in keys)


ROOT = _node("bml_axisNode")
MESH = _node("stage_mesh", "bml_axisNode", 0)


def _ray(name, translation=(0, 0, 0), sphere=0, parent=("stage_mesh", 1), **fields):
    return _node(name, parent[0], parent[1], translation, sphere, **fields)


def _stage(extra_nodes=(), extra_draws=()):
    nodes = [ROOT, MESH, _ray("Godray_01"), _ray("Godray_02"), *extra_nodes]
    draws = [(1, 0, 0), (2, 1, 1), (3, 2, 1), *extra_draws]
    return _bml(nodes, ["floor_mt", "godray01_mt"], draws)


NEAR = [("Godray_01", 4, 0, 1, 0.0, 5.0), ("Godray_02", 4, 0, 1, 0.0, 2.5), ("floor", 0, 0, 0, 0.0, 9.0)]
F = np.float32
POSE_Z = float(F(0.5))   # a rotation about z whose quaternion is (0, 0, sin z/2, cos z/2)
POSE_Q = (0.0, 0.0, float(F(np.sin(0.25))), float(F(np.cos(0.25))))


def _one(nodes, motions=None, rows=NEAR[:1]):
    """The near-fade record of the last node, drawn once."""
    found = fade.near_fade_nodes(_bml(nodes, ["m"], [(len(nodes) - 1, 0, 0)]), _mad(rows), motions=motions or {})
    return found["nodes"][0]


class SourceReaderTests(unittest.TestCase):
    def test_mad_node_rows_as_stored(self):
        rows = fade.read_mad_node_rows(_mad(NEAR))
        self.assertEqual(list(rows), ["Godray_01", "Godray_02", "floor"])
        self.assertEqual(rows["Godray_02"], {"index": 1, "nameHash": 0x1235, "flags": 4, "renderBits": 0,
                                             "renderValues": 1, "far": 0.0, "near": 2.5})

    def test_mad_node_rows_reject_malformed_tables(self):
        good = _mad(NEAR)
        for data in (b"mad\x00199\0" + good[8:], good[:59], _mad([NEAR[0], NEAR[0]])):
            with self.assertRaises(ValueError):
                fade.read_mad_node_rows(data)
        truncated = bytearray(good)
        pack_into("<H", truncated, 8, 40)
        with self.assertRaisesRegex(ValueError, "table bounds"):
            fade.read_mad_node_rows(bytes(truncated))

    def test_bml_nodes_materials_and_draws(self):
        model = fade.read_bml_nodes(_stage(extra_nodes=[_ray("Godray_03", (1, 2, 3), 1, scale=(2, 1, .5),
                                                             rotation=(.25, -.5, 1), centre=(4, 5, 6), kind=2)]))
        self.assertEqual([node["name"] for node in model["nodes"]], ["bml_axisNode", "stage_mesh", "Godray_01",
                                                                    "Godray_02", "Godray_03"])
        self.assertEqual(model["nodes"][0], {"name": "bml_axisNode", "parent": "", "parentIndex": 0xFFFF,
                                             "translation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0],
                                             "rotation": [0.0, 0.0, 0.0], "sphereCentre": [0.0, 0.0, 0.0],
                                             "type": 0, "sphereSource": 0})
        self.assertEqual(model["nodes"][4], {"name": "Godray_03", "parent": "stage_mesh", "parentIndex": 1,
                                             "translation": [1.0, 2.0, 3.0], "scale": [2.0, 1.0, 0.5],
                                             "rotation": [0.25, -0.5, 1.0], "sphereCentre": [4.0, 5.0, 6.0],
                                             "type": 2, "sphereSource": 1})
        self.assertEqual(model["nodes"][2]["parent"], "stage_mesh")
        self.assertEqual(model["materials"], ["floor_mt", "godray01_mt"])
        self.assertEqual(model["draws"][1], {"node": 2, "mesh": 1, "material": 1})

    def test_bml_rejects_bad_draw_indices_and_swapped_chunks(self):
        with self.assertRaisesRegex(ValueError, "draw"):
            fade.read_bml_nodes(_bml([ROOT], ["a"], [(1, 0, 0)]))
        swapped = bytearray(_stage())
        swapped[28 + 9] |= 1
        with self.assertRaisesRegex(ValueError, "layout"):
            fade.read_bml_nodes(bytes(swapped))
        with self.assertRaises(ValueError):
            fade.read_bml_nodes(b"BML\0\x11\0\0\0" + _stage()[8:])
        with self.assertRaisesRegex(ValueError, "transform or sphere"):
            fade.read_bml_nodes(_bml([_node("a", rotation=(0, float("nan"), 0))], ["m"], []))

    def test_joint_tracks_as_stored(self):
        take = _take({"a": {0: [(0, (1, 2, 3))], 3: [(0, (0, 0, 0, 1)), (4, POSE_Q)]}, "b": {2: [(0, (1, 1, 1))]}})
        tracks = fade.read_bma_joint_tracks(take, {"a", "z"})
        self.assertEqual(tracks, {"a": {0: [(0.0, (1.0, 2.0, 3.0))], 3: [(0.0, (0.0, 0.0, 0.0, 1.0)),
                                                                          (4.0, POSE_Q)]}})
        self.assertEqual(fade.read_bma_joint_tracks(take, set()), {})
        no_ansk = bytearray()
        _chunk(no_ansk, b"ANHD", pack("<4sff", b"012\0", 60, 0))
        _chunk(no_ansk, b"\0" * 4, b"")
        self.assertIsNone(fade.read_bma_joint_tracks(bytes(no_ansk), {"a"}))
        twice = bytearray(_take({"a": {0: [(0, (0, 0, 0))]}, "b": {0: [(0, (0, 0, 0))]}}))
        twice[twice.index(b"b\0")] = ord("a")
        with self.assertRaisesRegex(ValueError, "one joint twice"):
            fade.read_bma_joint_tracks(bytes(twice), {"a"})
        with self.assertRaises(ValueError):
            fade.read_bma_joint_tracks(b"ANHX" + take[4:], {"a"})


class NearFadeNodeTests(unittest.TestCase):
    def test_flagged_drawn_nodes_with_rows_and_material(self):
        found = fade.near_fade_nodes(_stage(), _mad(NEAR), motions={})
        self.assertEqual([row["node"] for row in found["nodes"]], ["Godray_01", "Godray_02"])
        first = found["nodes"][0]
        self.assertEqual((first["nodeIndex"], first["drawEntry"], first["material"], first["near"], first["centre"],
                          first["localCentre"], first["poseTracks"], first["poseDeviation"]),
                         (2, 1, "godray01_mt", 5.0, [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [], 0.0))
        self.assertEqual(first["chain"], ["Godray_01", "stage_mesh", "bml_axisNode"])
        self.assertNotIn("origin", first)
        self.assertEqual((found["inert"], found["unresolved"]), ([], []))

    def test_rows_without_a_node_or_draw_apply_to_nothing(self):
        bml = _stage(extra_nodes=[_ray("Godray_03")])
        found = fade.near_fade_nodes(bml, _mad(NEAR + [("Godray_03", 4, 0, 1, 0.0, 5.0),
                                                       ("Godray_99", 4, 0, 1, 0.0, 5.0)]), motions={})
        self.assertEqual([row["row"] for row in found["inert"]], ["Godray_03", "Godray_99"])
        self.assertEqual(len(found["nodes"]), 2)

    def test_sphere_centre_rule(self):
        """c = NODE+0x4c when +0x66 != 0 or the type is 2 (or 4); else 0 and the centre is world row 3."""
        root, mesh = _node("bml_axisNode", translation=(10, 0, 0)), _node("stage_mesh", "bml_axisNode", 0, (0, 5, 0))
        for kind, sphere, centre in ((2, 0, [11.0, 7.0, 4.0]), (0, 0, [10.0, 5.0, 1.0]), (0, 1, [11.0, 7.0, 4.0]),
                                     (1, 0, [10.0, 5.0, 1.0]), (7, 0, [10.0, 5.0, 1.0])):
            with self.subTest(kind=kind, sphere=sphere):
                row = _one([root, mesh, _ray("Godray_01", (0, 0, 1), sphere, centre=(1, 2, 3), kind=kind)])
                self.assertEqual(row["centre"], centre)
                self.assertEqual(row["localCentre"], [1.0, 2.0, 3.0] if centre[0] == 11 else [0.0, 0.0, 0.0])
        with self.assertRaisesRegex(ValueError, "type 4 at 'Godray_01'.*0x100"):
            _one([root, mesh, _ray("Godray_01", centre=(1, 2, 3), kind=4)])

    def test_world_matrix_in_float32_eboot_order(self):
        """st012-like: the root turns -pi/2 about x; the centre is ((x*R0 + y*R1) + z*R2) + R3 per f32 lane."""
        angle = -1.5707963705062866
        row = _one([_node("bml_axisNode", rotation=(angle, 0, 0)),
                    _ray("Godray_01", (7, 3, .5), parent=("bml_axisNode", 0), kind=2)])
        sx, cx = F(math.sin(angle)), F(math.cos(angle))
        r1, r2 = np.array([0, cx, sx, 0], F), np.array([0, -sx, cx, 0], F)
        lanes = ((np.array([1, 0, -F(0), 0], F) * F(7) + r1 * F(3)) + r2 * F(.5)) + np.array([0, 0, 0, 1], F)
        self.assertEqual(row["centre"], [float(value) for value in lanes[:3]])
        np.testing.assert_allclose(row["centre"], [7, .5, -3], atol=1e-6)

    def test_scale_only_beyond_1e5(self):
        for scale, centre in (((2, 2, 2), [2.0, 0.0, 0.0]), ((1.000005, 1.000005, 1.000005), [1.0, 0.0, 0.0]),
                              ((1, 1, 1.00002), [1.0, 0.0, 0.0])):
            with self.subTest(scale=scale):
                row = _one([_node("bml_axisNode", scale=scale), _ray("Godray_01", parent=("bml_axisNode", 0),
                                                                     centre=(1, 0, 0), kind=2)])
                self.assertEqual(row["centre"], centre)
        # Row 2 is scaled by 1.00002 (> 1e-5) once any component passes the gate: c.z would see it.
        row = _one([_node("bml_axisNode", scale=(1, 1, 1.00002)), _ray("Godray_01", parent=("bml_axisNode", 0),
                                                                        centre=(0, 0, 1), kind=2)])
        self.assertEqual(row["centre"], [0.0, 0.0, float(F(1.00002))])

    def test_translations_and_quaternion_conventions(self):
        row = _one([ROOT, MESH, _ray("Godray_01", (0, 0, 2), rotation=(0, 0, POSE_Z), centre=(1, 0, 0), kind=2)])
        np.testing.assert_allclose(row["centre"], [np.cos(POSE_Z), np.sin(POSE_Z), 2], atol=1e-6)
        for rotation in ((.3, 0, 0), (0, -.7, 0), (0, 0, 1.1), (.3, -.7, 1.1)):
            euler = np.array(fade._euler_rows(rotation), dtype=np.float64)
            x, y, z = (np.array(m) for m in ([[1, 0, 0], [0, np.cos(rotation[0]), np.sin(rotation[0])],
                                              [0, -np.sin(rotation[0]), np.cos(rotation[0])]],
                                             [[np.cos(rotation[1]), 0, -np.sin(rotation[1])], [0, 1, 0],
                                              [np.sin(rotation[1]), 0, np.cos(rotation[1])]],
                                             [[np.cos(rotation[2]), np.sin(rotation[2]), 0],
                                              [-np.sin(rotation[2]), np.cos(rotation[2]), 0], [0, 0, 1]]))
            np.testing.assert_allclose(euler, x @ y @ z, atol=1e-6)   # Rx*Ry*Rz, row-vector form
        np.testing.assert_allclose(np.array(fade._quaternion_rows(POSE_Q), dtype=np.float64),
                                   np.array(fade._euler_rows((0, 0, POSE_Z)), dtype=np.float64), atol=1e-6)

    def test_untraced_cases_are_refused(self):
        cases = {
            "far fade": (_stage(), [("Godray_01", 0xC, 0, 1, 40.0, 5.0)]),
            "draw entries": (_stage(extra_draws=[(2, 3, 0)]), NEAR),
            "inconsistent parent": (_bml([ROOT, MESH, _ray("Godray_01", parent=("bml_axisNode", 1))], ["m"],
                                         [(2, 0, 0)]), NEAR[:1]),
            "several BML nodes": (_bml([ROOT, MESH, _ray("Godray_01"), _ray("Godray_01")], ["m"], [(2, 0, 0)]),
                                  NEAR[:1]),
            "type 6 at 'stage_mesh'": (_bml([ROOT, _node("stage_mesh", "bml_axisNode", 0, kind=6), _ray("Godray_01")],
                                            ["m"], [(2, 0, 0)]), NEAR[:1]),
            "parent after its child": (_bml([ROOT, _ray("Godray_01", parent=("stage_mesh", 2)),
                                             _node("stage_mesh", "bml_axisNode", 0)], ["m"], [(1, 0, 0)]), NEAR[:1]),
        }
        for message, (bml, rows) in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                fade.near_fade_nodes(bml, _mad(rows), motions={})

    def test_motion_tracks(self):
        nodes = [ROOT, MESH, _ray("Godray_01", (0, 0, 2), rotation=(0, 0, POSE_Z), centre=(1, 0, 0), kind=2)]
        pose = {0: [(0, (0, 0, 2))], 2: [(0, (1, 1, 1))], 3: [(0, POSE_Q)]}
        moving = {3: [(0, POSE_Q), (5, (0, 0, 0, 1))]}
        refused = {
            r"time-varying rotation track at 'Godray_01' \(take\).*not traced: the rule for this node is unresolved":
                {"Godray_01": {**pose, **moving}},
            "time-varying translation track at 'stage_mesh'": {"stage_mesh": {0: [(0, (0, 0, 0)), (1, (0, 0, 0)),
                                                                                    (2, (0, 1, 0))]}},
            "constant translation track at 'Godray_01' \\(take\\) that differs from the NODE pose":
                {"Godray_01": {**pose, 0: [(0, (0, 0, 2.5))]}},
            "constant scale track at 'Godray_01'": {"Godray_01": {**pose, 2: [(0, (1, 1, 2))]}},
            "constant rotation track at 'stage_mesh'": {"stage_mesh": {3: [(0, POSE_Q)]}},
            "untraced code-1 track at 'Godray_01'": {"Godray_01": {1: [(0, (0, 0, 0))]}},
            # The time-varying check runs before the pose check (st002 balloons: drifted T, moving rotation).
            "time-varying rotation track at 'Godray_01'": {"Godray_01": {0: [(0, (0, 0, 1))], **moving}},
        }
        bml = _bml(nodes, ["m"], [(len(nodes) - 1, 0, 0)])
        for message, tracks in refused.items():
            with self.subTest(message):
                # The node is listed as unresolved (not returned); compiling the stage refuses it as a whole.
                found = fade.near_fade_nodes(bml, _mad(NEAR[:1]), motions={"take": _take(tracks)})
                self.assertEqual(found["nodes"], [])
                (row,) = found["unresolved"]
                self.assertEqual((row["node"], row["nodeIndex"]), ("Godray_01", 2))
                self.assertRegex(row["reason"], message)
                with self.assertRaisesRegex(ValueError, "1 near-fade node.s. of the stage have an unresolved centre, "
                                                        "so the stage is refused as a whole. First: .*" + message):
                    fade.compile_near_fades(bml, _mad(NEAR[:1]), CompileTests.camera(80),
                                            motions={"take": _take(tracks)}, camera_start_frame=5, frames=60)
        # Constant tracks equal to the pose are accepted; the tracked nodes are built from their quaternions
        # (0x231610), within about 1e-7 of the euler pose. A moving track on another node does not matter.
        static = _one(nodes)
        row = _one(nodes, {"take": _take({"Godray_01": pose, "stage_mesh": {3: [(0, (0, 0, 0, 1))] * 3},
                                          "unrelated": moving}),
                           "other": _take({"stage_mesh": {0: [(0, (0, 0, 0))], 3: [(0, (0, 0, 0, 1))]}})})
        self.assertEqual(row["poseTracks"], [{"node": "Godray_01", "motion": "take"},
                                             {"node": "stage_mesh", "motion": "other"},
                                             {"node": "stage_mesh", "motion": "take"}])
        self.assertEqual(static["poseTracks"], [])
        self.assertLess(row["poseDeviation"], 1e-6)
        np.testing.assert_allclose(row["centre"], static["centre"], atol=1e-6)
class CameraTests(unittest.TestCase):
    KEYS = [(0, 0, 0.0, 0.0, 10.0), (10, 0, 10.0, -5.0, 0.0), (20, 2, 1.0, 2.0, 3.0), (30, 0, 7.0, 8.0, 9.0)]

    def test_position_channel_and_float32_lerp(self):
        keys = fade.read_bscm_positions(_bscm(self.KEYS))
        self.assertEqual([key[:2] for key in keys], [(0, 0), (10, 0), (20, 2), (30, 0)])
        f = np.float32
        weight = f(f(3) / f(10))
        expected = tuple(f(f(weight * f(b)) + f(f(f(1) - weight) * f(a))) for a, b in ((0, 10), (0, -5), (10, 0)))
        self.assertEqual(fade.sample_position(keys, 3), expected)
        self.assertEqual(fade.sample_position(keys, 10), (10.0, -5.0, 0.0))
        self.assertEqual(fade.sample_position(keys, 25), (1.0, 2.0, 3.0))  # mode 2 holds the step
        self.assertEqual(fade.sample_position(keys, 99), (7.0, 8.0, 9.0))

    def test_rejects_other_layouts(self):
        good = _bscm(self.KEYS)
        for data in (b"BSCX" + good[4:], good[:9] + b"\1" + good[10:], good[:16] + pack("<f", 30.0) + good[20:],
                     _bscm([self.KEYS[1], self.KEYS[0]]), good[:-4]):
            with self.assertRaises(ValueError):
                fade.read_bscm_positions(data)


class RuleTests(unittest.TestCase):
    def test_step_is_strict_and_clamped(self):
        self.assertEqual(fade.squared_distances((0, 0, 0), [(3, 4, 0)]).tolist(), [25.0])
        self.assertEqual(fade.simulate(5.0, [25.0]), [255])  # f32(near^2) > d2 is strict
        self.assertEqual(fade.simulate(5.0, [24.999998]), [239])
        self.assertEqual(fade.simulate(5.0, [0.0] * 17 + [99.0] * 17),
                         [255 - 16 * i for i in range(1, 16)] + [0, 0] + [16 * i for i in range(1, 16)] + [255, 255])
        self.assertEqual(fade.step_alpha(250, False), 255)
        self.assertEqual(fade.step_alpha(255, False), 255)
        self.assertEqual(fade.step_alpha(7, True), 0)

    def test_linear_keys_reproduce_every_frame(self):
        sequence = fade.simulate(5.0, [99.0] * 4 + [0.0] * 20 + [99.0] * 3 + [0.0] * 2 + [99.0] * 30)
        keys = fade.linear_keys(sequence)
        self.assertEqual(keys[:4], [[0, 255], [3, 255], [18, 15], [19, 0]])
        rebuilt = np.interp(range(len(sequence)), [k for k, _ in keys], [v for _, v in keys])
        self.assertEqual(rebuilt.tolist(), [float(value) for value in sequence])
        self.assertEqual(fade.linear_keys([255]), [[0, 255]])

    def test_song_frames(self):
        self.assertEqual(fade.song_frames(97.5), 5851)
        self.assertEqual(fade.song_frames(1 / 60 + 1e-9), 2)
        with self.assertRaises(ValueError):
            fade.song_frames(0)


class CompileTests(unittest.TestCase):
    @staticmethod
    def camera(frames, offset=.25):
        # x walks from -20 to +20 (plus ``offset``) through the origin from camera frame 10 to 50, then stays at 30.
        return _bscm([(0, 0, -20.0 + offset, 0.0, 0.0), (10, 0, -20.0 + offset, 0.0, 0.0),
                      (50, 0, 20.0 + offset, 0.0, 0.0), (frames, 0, 30.0, 0.0, 0.0)])

    def test_matches_the_scalar_simulation(self):
        out = fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), motions={}, camera_start_frame=5,
                                      frames=60)
        self.assertEqual((out["rate"], out["initialAlpha"], out["cameraStartFrame"], out["frames"]), (16, 255, 5, 60))
        keys = fade.read_bscm_positions(self.camera(80))
        for row, near in zip(out["nodes"], (5.0, 2.5)):
            inside = [fade._F32(near) * fade._F32(near) > fade.squared_distances(
                (0, 0, 0), [fade.sample_position(keys, 5 + n)])[0] for n in range(60)]
            alpha, expected = 255, []
            for flag in inside:
                alpha = fade.step_alpha(alpha, flag)
                expected.append(alpha)
            self.assertEqual(row["alpha"], expected)
            self.assertLess(min(expected), 255)
            self.assertEqual(row["framesInside"], sum(inside))
            self.assertEqual((row["centre"], row["sincosUlpShift"], row["centreTolerance"]),
                             ([0.0, 0.0, 0.0], 0.0, fade.DISTANCE_ROUNDING))
            self.assertAlmostEqual(row["minimumDistanceMargin"], .25, places=6)
        self.assertEqual(out["nodes"][0]["minimumDistance"], 0.25)

    def test_refuses_undecidable_start_and_short_camera(self):
        with self.assertRaisesRegex(ValueError, "before song frame 0"):
            fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), motions={}, camera_start_frame=40,
                                    frames=20)
        with self.assertRaisesRegex(ValueError, "ends before"):
            fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), motions={}, camera_start_frame=5,
                                    frames=77)
        with self.assertRaises(ValueError):
            fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), motions={}, camera_start_frame=5.0,
                                    frames=10)

    def test_refuses_decisions_within_the_centre_tolerance(self):
        # The camera stands exactly on the 5 m boundary at camera frame 25 (x = -5).
        with self.assertRaisesRegex(ValueError, "Godray_01' at song frame 20; the decision is closer than"):
            fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80, 0.0), motions={}, camera_start_frame=5,
                                    frames=60)
        # A pre-roll frame on the boundary (camera frame 25 of a song starting at 26) is refused as well.
        with self.assertRaisesRegex(ValueError, "at song frame -1;"):
            fade.compile_near_fades(_stage(), _mad(NEAR[:1]), self.camera(80, 0.0), motions={}, camera_start_frame=26,
                                    frames=10)


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_CAMERA = os.environ.get("SIFAC_TEST_MV_CAMERA")
_SONGS = os.environ.get("SIFAC_TEST_SONG_ARCHIVE")
ST011_PAC = "8b105f8f7206e80c0ae8c38cb7bb1b81648e012c36113017eb05d08f58803f60"
DARING_CAMERA = "db334de8b9fd5a8b354eb5eb6847f153bf8a4b4b6fee6b97b55c8e8cfe0f2e12"
# The verifier's independent float32 centres (analysis-1211 verify1/nf/vsurvey.py, eboot operation order).
VERIFIED_CENTRES = {
    "Godray_01": [7.483360290527344, 5.825521469116211, -13.89568042755127],
    "Godray_13": [7.563441276550293, 5.815704345703125, 8.656119346618652],
    "stageball": [7.161913871765137, 0.39468643069267273, -2.9923648834228516],
    "stageball001": [7.171082019805908, 0.39468738436698914, 2.9447851181030273],
    "stageball007": [2.9462039470672607, 0.3946857452392578, -7.178010940551758],
    "balloon_pole004": [12.0, 1.8166530132293701, 3.6121456623077393],
    "balloon_star004": [12.0, 3.9984028339385986, 3.61214542388916],
}


def _daring_camera():
    """camera_anim_0510_00_main.bscam: SIFAC_TEST_MV_CAMERA, or live/0510/0510.pac in SIFAC_TEST_SONG_ARCHIVE."""
    if _CAMERA:
        return Path(_CAMERA).read_bytes()
    with zipfile.ZipFile(_SONGS) as archive:
        pac = archive.read("live/0510/0510.pac")

    def walk(entries):
        for entry in entries:
            if entry["name"] == "camera_anim_0510_00_main.bscam":
                return pac[entry["offset"]:entry["offset"] + entry["size"]]
            found = walk(entry.get("children", []))
            if found is not None:
                return found
    return walk(sifac_shader_table._arc_tree(pac))


def _source(stage, expected_sha256=None):
    path = Path(_PACS) / f"{stage}.pac"
    return (source.read_model_members(path, expected_sha256=expected_sha256),
            source.read_motion_members(path, expected_sha256=expected_sha256))


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class SourceCentreTests(unittest.TestCase):
    """The entry+0x80 centres of the 54 MAD near rows (st002 22, st011 24, st012 8; all type 2, +0x66 = 0)."""

    def nodes(self, stage, expected_sha256=None):
        members, motions = _source(stage, expected_sha256)
        return members, motions, fade.near_fade_nodes(members["bml"], members["mad"], motions=motions)

    def test_st011_godrays_use_the_descriptor_sphere(self):
        _, _, found = self.nodes("st011", ST011_PAC)
        rows = {row["node"]: row for row in found["nodes"]}
        self.assertEqual(list(rows), [f"Godray_{index:02d}" for index in range(1, 25)])
        self.assertEqual(found["inert"], [])
        for name in ("Godray_01", "Godray_13"):
            self.assertEqual(rows[name]["centre"], VERIFIED_CENTRES[name])
        for value, expected in zip(rows["Godray_01"]["centre"], (7.4834, 5.8255, -13.8957)):
            self.assertAlmostEqual(value, expected, places=4)
        distances = [math.dist(row["centre"], (0, 0, 0)) for row in rows.values()]
        self.assertEqual((round(min(distances), 1), round(max(distances), 1)), (9.1, 16.8))   # R18c used 0
        for row in rows.values():
            self.assertEqual((row["chain"][1:], row["poseDeviation"], row["near"]),
                             (["st011_grandcastle_mesh", "bml_axisNode"], 0.0, 5.0))
            self.assertNotEqual(row["localCentre"], [0.0, 0.0, 0.0])
            # st011_grandcastle_mesh has a constant identity track (pose) in all eight st011 motions.
            self.assertEqual([track["node"] for track in row["poseTracks"]], ["st011_grandcastle_mesh"] * 8)

    def test_st012_stageballs_are_world_row_3(self):
        _, motions, found = self.nodes("st012")
        rows = {row["node"]: row for row in found["nodes"]}
        self.assertEqual(len(rows), 8)
        for name in ("stageball", "stageball001", "stageball007"):
            self.assertEqual(rows[name]["centre"], VERIFIED_CENTRES[name])
        for value, expected in zip(rows["stageball"]["centre"], (7.1619, 0.3947, -2.9924)):
            self.assertAlmostEqual(value, expected, places=4)
        self.assertTrue(all(row["localCentre"] == [0.0, 0.0, 0.0] and row["poseTracks"] == []
                            and row["chain"][1:] == ["bml_axisNode"] for row in rows.values()))
        self.assertEqual(len(motions), 5)

    def test_st002_static_nodes_and_unresolved_balloons(self):
        """20 balloons have rotation tracks that vary (002_taiikukan_balloon_move): unresolved, listed per node. The
        pole and the star hold one-key tracks equal to their pose, so their centres are static and returned."""
        members, motions, found = self.nodes("st002")
        rows = [name for name, row in fade.read_mad_node_rows(members["mad"]).items() if row["flags"] & 0xC]
        self.assertEqual((len(rows), len(found["unresolved"]), found["inert"]), (22, 20, []))
        for row in found["unresolved"]:
            self.assertRegex(row["reason"], f"time-varying rotation track at '{row['node']}' "
                                            r"\(motion.pac/002_taiikukan_balloon_move.bmarc\).*unresolved")
        self.assertIn("balloon_052", [row["node"] for row in found["unresolved"]])
        centres = {row["node"]: row for row in found["nodes"]}
        self.assertEqual(sorted(centres), ["balloon_pole004", "balloon_star004"])
        for name, row in centres.items():
            self.assertEqual(row["centre"], VERIFIED_CENTRES[name])
            self.assertIn({"node": name, "motion": "motion.pac/002_taiikukan_balloon_move.bmarc"}, row["poseTracks"])


@unittest.skipUnless(_PACS and (_CAMERA or _SONGS),
                     "Set SIFAC_TEST_STAGE_PAC_DIR, SIFAC_TOOLS_DIR and SIFAC_TEST_SONG_ARCHIVE (or "
                     "SIFAC_TEST_MV_CAMERA = camera_anim_0510_00_main.bscam).")
class St011DaringTests(unittest.TestCase):
    """The 24 st011 godrays on the Daring!! MV camera (camera frame 256 + n, n = 0..5850), centred on their spheres."""

    FADING = {"Godray_13": 23, "Godray_14": 27, "Godray_15": 178, "Godray_16": 155, "Godray_17": 61,
              "Godray_18": 21, "Godray_20": 79}

    @classmethod
    def setUpClass(cls):
        members, motions = _source("st011", ST011_PAC)
        camera = _daring_camera()
        assert hashlib.sha256(camera).hexdigest() == DARING_CAMERA
        cls.members = members
        cls.out = fade.compile_near_fades(members["bml"], members["mad"], camera, motions=motions,
                                          camera_start_frame=256, frames=fade.song_frames(97.5))

    def test_members(self):
        self.assertEqual(self.members["model"], "011_grandcastle.bmarc")
        self.assertEqual(hashlib.sha256(self.members["bml"]).hexdigest()[:16], "47b1a160d7b606f2")
        self.assertEqual(hashlib.sha256(self.members["mad"]).hexdigest()[:16], "be06346c4dc2f247")

    def test_godray_alpha(self):
        """17 godrays never fade; 7 drop below 255 briefly (R18c's origin bake had all 24 at 3071 frames)."""
        nodes = {row["node"]: row for row in self.out["nodes"]}
        self.assertEqual(list(nodes), [f"Godray_{index:02d}" for index in range(1, 25)])
        self.assertEqual(self.out["inert"], [])
        below = {name: row["framesBelow255"] for name, row in nodes.items() if row["framesBelow255"]}
        self.assertEqual(below, self.FADING)
        for name, row in nodes.items():
            self.assertEqual((row["material"], row["near"], row["row"]["flags"]), ("godray01_mt", 5.0, 4))
            self.assertGreater(row["prerollMinimumDistance"], 5.0)
            self.assertGreater(row["minimumDistanceMargin"], row["centreTolerance"])
            if name not in self.FADING:
                self.assertEqual((set(row["alpha"]), row["linearKeys"]), ({255}, [[0, 255], [5850, 255]]))
        self.assertEqual({name: (nodes[name]["framesInside"], nodes[name]["framesZero"]) for name in self.FADING},
                         {"Godray_13": (12, 0), "Godray_14": (14, 0), "Godray_15": (148, 118), "Godray_16": (125, 95),
                          "Godray_17": (46, 31), "Godray_18": (11, 0), "Godray_20": (64, 49)})
        self.assertEqual(nodes["Godray_01"]["centre"], VERIFIED_CENTRES["Godray_01"])
        self.assertAlmostEqual(nodes["Godray_16"]["minimumDistance"], 1.9211, places=4)


if __name__ == "__main__":
    unittest.main()
