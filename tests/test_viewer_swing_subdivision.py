"""Regression for a real serialized swing chain and its skinning palette."""
import unittest

import numpy as np

import costume_part_transplant as part
from generate_viewer_physics_fixture import fixture_bytes
from webtools.core import model_edits, viewer_physics, viewer_swing_segments


class SwingSubdivisionTests(unittest.TestCase):
    def test_new_chain_preserves_mesh_topology_and_non_cloth_influences(self):
        source = model_edits._inspect(fixture_bytes(native=True), saved_scaling=False)
        objects = source["objects"]
        garment = objects[0, 200].read_typetree()
        garment["m_Name"] = "SkirtA1_Dyna"
        objects[0, 200].save_typetree(garment)
        renderer = objects[0, 12].read_typetree()
        renderer["m_Bones"][2]["m_PathID"] = 201
        objects[0, 12].save_typetree(renderer)
        original = objects[0, 1].read_typetree()
        refined, result = viewer_swing_segments.refine(source["env"].file.save(packer="original"), {
            "source": 0, "group": "skirt", "segments": 3, "radius": 50, "hip": False,
        })
        self.assertEqual(result, {"swingLinks": 1, "addedBones": 2, "weightedVertices": 2})
        saved = model_edits._inspect(refined, saved_scaling=False)
        mesh = saved["objects"][0, 1].read_typetree()
        palette = saved["objects"][0, 12].read_typetree()["m_Bones"]
        self.assertEqual(len(palette), len(mesh["m_BindPose"]))
        self.assertEqual(palette[:3], renderer["m_Bones"])
        self.assertEqual(mesh["m_IndexBuffer"], original["m_IndexBuffer"])
        self.assertEqual(mesh["m_SubMeshes"], original["m_SubMeshes"])

        def skin(tree):
            count, channels, strides, starts, _ = part.stream_layout(tree)
            raw = np.frombuffer(tree["m_VertexData"]["m_DataSize"], dtype=np.uint8)
            return part.get_skin(raw, tree, channels, strides, starts, count)

        old_weights, old_indices = skin(original)
        weights, indices = skin(mesh)
        np.testing.assert_array_equal(weights[:4], old_weights[:4])
        np.testing.assert_array_equal(indices[:4], old_indices[:4])
        np.testing.assert_allclose(weights.sum(axis=1), old_weights.sum(axis=1), atol=1e-7, rtol=0)
        self.assertEqual(indices[4, 0], 4)
        self.assertEqual(indices[5, 0], 2)

        by_id = {row["id"]: row for row in viewer_physics.inspect_info(saved, 0, [])}
        root = by_id["0:0:221"]["simulation"]
        middle = by_id[root["child"]]["simulation"]
        tip = by_id[middle["child"]]["simulation"]
        for segment in (root, middle, tip):
            self.assertAlmostEqual(segment["childOffset"][0], -.08 / 3)
        self.assertAlmostEqual(root["radius"], .01)
        self.assertAlmostEqual(tip["radius"], .02)
        self.assertFalse(viewer_swing_segments.choices(list(by_id.values()), []))
