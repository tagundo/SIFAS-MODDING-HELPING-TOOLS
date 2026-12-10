"""The SIFAC near-camera node-alpha fade (eboot 0x46bd50), simulated from MAD node rows, BML nodes and the BSCM camera."""

import hashlib
import json
import os
from pathlib import Path
from struct import pack, pack_into
import unittest

import numpy as np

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


def _bml(nodes, materials, draws):
    """nodes: (name, parent name, parent index, translation, byte +0x66); draws: (node, mesh, material).

    The names live in a leading chunk the reader skips; the record chunks follow it.
    """
    text, refs = bytearray(), {}

    def string(value):
        if value not in refs:
            refs[value] = 40 + len(text)
            text.extend(value.encode() + b"\0")
        return refs[value]

    chunks = []
    for name, parent, parent_index, translation, sphere in nodes:
        payload = bytearray(0x68)
        pack_into("<QQ3f", payload, 0, string(name), string(parent), *translation)
        pack_into("<H", payload, 0x60, parent_index)
        payload[0x66] = sphere
        chunks.append((b"NODE", payload))
    chunks += [(b"MATE", pack("<Q", string(name)) + bytes(0x30)) for name in materials]
    chunks += [(b"DRAW", pack("<3I", *draw)) for draw in draws]
    data = bytearray(b"BML\0\x10\0\0\0" + bytes(20)) + pack("<4sII", b"TEXT", len(text), 4 << 16) + text
    data += bytes(-len(data) % 4)
    for tag, payload in chunks:
        data += pack("<4sII", tag, len(payload), 4 << 16) + payload
    return bytes(data)


def _bscm(keys):
    """keys: (frame, mode, x, y, z) for the position channel."""
    data = bytearray(0x74)
    data[:4] = b"BSCM"
    pack_into("<H", data, 10, 4)
    pack_into("<ff", data, 16, 60.0, float(keys[-1][0] + 1))
    pack_into("<I", data, 24, len(keys))
    pack_into("<Q", data, 84, 0x74)
    return bytes(data) + b"".join(pack("<II3f", *key) for key in keys)


ROOT = ("bml_axisNode", "", 0xFFFF, (0, 0, 0), 0)
MESH = ("stage_mesh", "bml_axisNode", 0, (0, 0, 0), 0)


def _ray(name, translation=(0, 0, 0), sphere=0, parent=("stage_mesh", 1)):
    return (name, parent[0], parent[1], translation, sphere)


def _stage(extra_nodes=(), extra_draws=()):
    nodes = [ROOT, MESH, _ray("Godray_01"), _ray("Godray_02"), *extra_nodes]
    draws = [(1, 0, 0), (2, 1, 1), (3, 2, 1), *extra_draws]
    return _bml(nodes, ["floor_mt", "godray01_mt"], draws)


NEAR = [("Godray_01", 4, 0, 1, 0.0, 5.0), ("Godray_02", 4, 0, 1, 0.0, 2.5), ("floor", 0, 0, 0, 0.0, 9.0)]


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
        model = fade.read_bml_nodes(_stage())
        self.assertEqual([node["name"] for node in model["nodes"]], ["bml_axisNode", "stage_mesh", "Godray_01",
                                                                    "Godray_02"])
        self.assertEqual(model["nodes"][0], {"name": "bml_axisNode", "parent": "", "parentIndex": 0xFFFF,
                                             "translation": [0.0, 0.0, 0.0], "sphereSource": 0})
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


class NearFadeNodeTests(unittest.TestCase):
    def test_flagged_drawn_nodes_with_rows_and_material(self):
        found = fade.near_fade_nodes(_stage(), _mad(NEAR))
        self.assertEqual([row["node"] for row in found["nodes"]], ["Godray_01", "Godray_02"])
        first = found["nodes"][0]
        self.assertEqual((first["nodeIndex"], first["drawEntry"], first["material"], first["near"], first["origin"]),
                         (2, 1, "godray01_mt", 5.0, [0.0, 0.0, 0.0]))
        self.assertEqual(first["chain"], ["Godray_01", "stage_mesh", "bml_axisNode"])
        self.assertEqual(found["inert"], [])

    def test_rows_without_a_node_or_draw_apply_to_nothing(self):
        bml = _stage(extra_nodes=[_ray("Godray_03")])
        found = fade.near_fade_nodes(bml, _mad(NEAR + [("Godray_03", 4, 0, 1, 0.0, 5.0),
                                                       ("Godray_99", 4, 0, 1, 0.0, 5.0)]))
        self.assertEqual([row["row"] for row in found["inert"]], ["Godray_03", "Godray_99"])
        self.assertEqual(len(found["nodes"]), 2)

    def test_untraced_cases_are_refused(self):
        cases = {
            "far fade": (_stage(), [("Godray_01", 0xC, 0, 1, 40.0, 5.0)]),
            "draw entries": (_stage(extra_draws=[(2, 3, 0)]), NEAR),
            "translation": (_bml([ROOT, ("stage_mesh", "bml_axisNode", 0, (0, 1, 0), 0), _ray("Godray_01")],
                                 ["m"], [(2, 0, 0)]), NEAR[:1]),
            "descriptor": (_bml([ROOT, MESH, _ray("Godray_01", sphere=1)], ["m"], [(2, 0, 0)]), NEAR[:1]),
            "inconsistent parent": (_bml([ROOT, MESH, _ray("Godray_01", parent=("bml_axisNode", 1))], ["m"],
                                         [(2, 0, 0)]), NEAR[:1]),
            "several BML nodes": (_bml([ROOT, MESH, _ray("Godray_01"), _ray("Godray_01")], ["m"], [(2, 0, 0)]),
                                  NEAR[:1]),
        }
        for message, (bml, rows) in cases.items():
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                fade.near_fade_nodes(bml, _mad(rows))

    def test_own_translation_is_refused(self):
        with self.assertRaisesRegex(ValueError, "non-zero translation at 'Godray_01'"):
            fade.near_fade_nodes(_bml([ROOT, MESH, _ray("Godray_01", (0, 0, 2))], ["m"], [(2, 0, 0)]), _mad(NEAR[:1]))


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
    def camera(self, frames):
        # x walks from -20 to +20 through the origin from camera frame 10 to 50, then stays at 30.
        return _bscm([(0, 0, -20.0, 0.0, 0.0), (10, 0, -20.0, 0.0, 0.0), (50, 0, 20.0, 0.0, 0.0),
                      (frames, 0, 30.0, 0.0, 0.0)])

    def test_matches_the_scalar_simulation(self):
        out = fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), camera_start_frame=5, frames=60)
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
        self.assertEqual(out["nodes"][0]["minimumDistance"], 0.0)

    def test_refuses_undecidable_start_and_short_camera(self):
        with self.assertRaisesRegex(ValueError, "before song frame 0"):
            fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), camera_start_frame=40, frames=20)
        with self.assertRaisesRegex(ValueError, "ends before"):
            fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), camera_start_frame=5, frames=77)
        with self.assertRaises(ValueError):
            fade.compile_near_fades(_stage(), _mad(NEAR), self.camera(80), camera_start_frame=5.0, frames=10)


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_CAMERA = os.environ.get("SIFAC_TEST_MV_CAMERA")
_REFERENCE = os.environ.get("SIFAC_TEST_NODE_FADE_REFERENCE")
ST011_PAC = "8b105f8f7206e80c0ae8c38cb7bb1b81648e012c36113017eb05d08f58803f60"
DARING_CAMERA = "db334de8b9fd5a8b354eb5eb6847f153bf8a4b4b6fee6b97b55c8e8cfe0f2e12"


@unittest.skipUnless(_PACS and _CAMERA, "Set SIFAC_TEST_STAGE_PAC_DIR, SIFAC_TOOLS_DIR and SIFAC_TEST_MV_CAMERA "
                                        "(camera_anim_0510_00_main.bscam).")
class St011DaringTests(unittest.TestCase):
    """R18 D1c c14: the 24 st011 godrays on the Daring!! MV camera (camera frame 256 + n, n = 0..5850)."""

    @classmethod
    def setUpClass(cls):
        members = source.read_model_members(Path(_PACS) / "st011.pac", expected_sha256=ST011_PAC)
        camera = Path(_CAMERA).read_bytes()
        assert hashlib.sha256(camera).hexdigest() == DARING_CAMERA
        cls.members = members
        cls.out = fade.compile_near_fades(members["bml"], members["mad"], camera, camera_start_frame=256,
                                          frames=fade.song_frames(97.5))

    def test_members(self):
        self.assertEqual(self.members["model"], "011_grandcastle.bmarc")
        self.assertEqual(hashlib.sha256(self.members["bml"]).hexdigest()[:16], "47b1a160d7b606f2")
        self.assertEqual(hashlib.sha256(self.members["mad"]).hexdigest()[:16], "be06346c4dc2f247")

    def test_godray_alpha(self):
        nodes = self.out["nodes"]
        self.assertEqual([row["node"] for row in nodes], [f"Godray_{index:02d}" for index in range(1, 25)])
        self.assertEqual(self.out["inert"], [])
        for row in nodes:
            self.assertEqual((row["material"], row["near"], row["origin"], row["row"]["flags"]),
                             ("godray01_mt", 5.0, [0.0, 0.0, 0.0], 4))
            self.assertEqual(hashlib.sha256(bytes(row["alpha"])).hexdigest(),
                             "74ba8207945121b3b20c96f58776a7a9c70d40d0914d39faac5cfbe9fb351bd6")
            self.assertEqual(len(row["linearKeys"]), 74)
        first = nodes[0]
        self.assertEqual([first["alpha"][n] for n in (0, 229, 232, 244, 653, 668, 669)], [255, 239, 191, 0, 0, 240, 255])
        self.assertEqual((first["framesBelow255"], first["framesZero"], first["framesInside"],
                          first["minimumDistanceFrame"]), (3071, 2711, 2891, 322))
        self.assertAlmostEqual(first["minimumDistance"], 2.0933, places=4)
        self.assertEqual(first["minimumMargin"], 0.004444122314453125)
        self.assertGreater(first["prerollMinimumDistance"], 9.96)

    @unittest.skipUnless(_REFERENCE, "Set SIFAC_TEST_NODE_FADE_REFERENCE to the R18 D1c c14 alpha.json.")
    def test_equals_the_trace_simulation(self):
        reference = json.loads(Path(_REFERENCE).read_text())
        for row in self.out["nodes"]:
            self.assertEqual(row["alpha"], reference["nodes"][row["node"]]["alpha"])
            self.assertEqual(row["linearKeys"], reference["nodes"][row["node"]]["linear_keys"])


if __name__ == "__main__":
    unittest.main()
