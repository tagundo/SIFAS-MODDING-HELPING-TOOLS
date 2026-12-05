"""Native stage adapter regression tests using authored geometry only."""

from io import BytesIO
from types import SimpleNamespace as NS
import unittest

import numpy as np
from PIL import Image

from webtools.core import model_edits, sifac_native_stage


def _transform(translation, rotation, scale=(1, 1, 1)):
    matrix = np.eye(4)
    matrix[:3, :3] = model_edits._quat_matrix(rotation) * scale
    matrix[:3, 3] = translation
    return matrix


def _fixture():
    root = _transform((2, 3, -4), (0, .7071067811865476, 0, .7071067811865476), (2, .8, 1))
    joint = _transform((1, 2, 3), (0, 0, .7071067811865476, .7071067811865476), (.7, 1.2, 2))
    bind = root @ joint
    bones = [NS(index=8, parent_index=2, name="MovingPanel", local_matrix=NS(m=joint.T)),
             NS(index=2, parent_index=-1, name="Root", local_matrix=NS(m=root.T))]
    diagonal = np.sqrt(.5)
    origin = np.asarray((.1, .2, .3))
    tangent = np.asarray((1., 0., 0.))
    binormal = np.asarray((0., diagonal, -diagonal))
    normal = np.cross(tangent, binormal)
    positions = np.asarray([origin, origin + 2 * tangent, origin + .4 * binormal])

    def bake_direction(direction):
        baked = bind[:3, :3] @ direction
        return [tuple(baked / np.linalg.norm(baked))] * 3

    draw = NS(positions=positions @ bind[:3, :3].T + bind[:3, 3], triangles=[(0, 1, 2)],
              skin=[[(8, 1)]] * 3, material_name="Panel", normals=bake_direction(normal),
              tangents=bake_direction(tangent), binormals=bake_direction(binormal),
              colors=[(128, 0, 255, 64)] * 3, uvs=[(.2, .3), (.8, .3), (.2, .7)],
              uvs2=[(.1, .3), (.4, .3), (.1, .8)])
    source = NS(name="Panel", diffuse_tex="Paint", ambient=(.4, .6, .8, .9))
    output = BytesIO()
    Image.new("RGBA", (1, 1), (127, 223, 255, 128)).save(output, format="PNG")
    return NS(bones=bones, materials=[source], submeshes=[draw]), output.getvalue(), positions, normal, bind


class NativeSifacStageTests(unittest.TestCase):
    def test_rigid_draw_recovers_local_space_and_converts_exactly_once(self):
        model, png, positions, normal, bind = _fixture()
        result = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        nodes = result["hierarchy"]["nodes"]
        self.assertEqual([(node["name"], node["parent"]) for node in nodes], [("Root", None), ("MovingPanel", 0)])
        local = nodes[1]["submeshes"][0]
        np.testing.assert_allclose(local["positions"], positions * [1, 1, -1], atol=1e-12)
        np.testing.assert_allclose(local["normals"], [normal * [1, 1, -1]] * 3, atol=1e-12)
        np.testing.assert_allclose(local["tangents"], [[1, 0, 0, 1]] * 3, atol=1e-12)
        self.assertEqual(local["triangles"], [[0, 2, 1]])
        np.testing.assert_allclose(local["uv0"], [[.2, .7], [.8, .7], [.2, .3]])
        np.testing.assert_allclose(local["uv1"], [[.1, .7], [.4, .7], [.1, .2]])
        np.testing.assert_allclose(local["colors"], np.array([[128, 0, 255, 64]] * 3) / 255)
        unity = [_transform(node["translation"], node["rotation"], node["scale"]) for node in nodes]
        world = unity[0] @ unity[1]
        axis = np.diag([1, 1, -1, 1])
        np.testing.assert_allclose(world, axis @ bind @ axis, atol=1e-12)
        world_vertices = np.asarray(local["positions"]) @ world[:3, :3].T + world[:3, 3]
        np.testing.assert_allclose(world_vertices, model.submeshes[0].positions * [1, 1, -1], atol=1e-12)

    def test_preserves_material_identity_with_shared_png_and_untextured_draw(self):
        model, png, _, _, _ = _fixture()
        original = model.submeshes[0]
        model.submeshes += [NS(**{**vars(original), "material_name": "PanelShadow"}),
                            NS(**{**vars(original), "material_name": "TintOnly", "skin": []})]
        model.materials += [NS(name="PanelShadow", diffuse_tex="Paint", ambient=(.4, .4, .4, 1.)),
                            NS(name="TintOnly", diffuse_tex="", ambient=(.2, .4, 1., .9))]
        result = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        self.assertEqual(result["textures"], [png])
        self.assertEqual(result["hierarchy"]["materials"], [
            {"name": "Panel", "texture": 0, "color": [.4, .6, .8, .9]},
            {"name": "PanelShadow", "texture": 0, "color": [.4, .4, .4, 1.]},
            {"name": "TintOnly", "texture": None, "color": [.2, .4, 1., .9]},
        ])
        nodes = result["hierarchy"]["nodes"]
        self.assertEqual([draw["material"] for draw in nodes[1]["submeshes"]], [0, 1])
        self.assertIsNone(nodes[2]["parent"])
        self.assertEqual(nodes[2]["submeshes"][0]["material"], 2)
        self.assertEqual(result["coverage"]["draws"], 3)

    def test_rejects_blended_skin_and_ambiguous_hierarchy(self):
        model, png, _, _, _ = _fixture()
        model.submeshes[0].skin[1] = [(8, .5), (2, .5)]
        with self.assertRaisesRegex(ValueError, "rigidly bound"):
            sifac_native_stage.build_hierarchy(model, {"Paint": png})
        model.bones[1].parent_index = 8
        with self.assertRaisesRegex(ValueError, "cycle"):
            sifac_native_stage.build_hierarchy(model, {"Paint": png})

    def test_unresolved_diffuse_reports_tint_fallback(self):
        model, _, _, _, _ = _fixture()
        result = sifac_native_stage.build_hierarchy(model, {})
        self.assertEqual(result["coverage"]["unresolvedDiffuseTextures"], ["Paint"])
        self.assertIsNone(result["hierarchy"]["materials"][0]["texture"])
        self.assertEqual(result["textures"], [])

    def test_transform_cues_blend_equal_weights_then_restore_bind_pose(self):
        model, png, _, _, _ = _fixture()
        stage = sifac_native_stage.build_hierarchy(model, {"Paint": png})
        stage["motionTakes"] = [
            NS(name=name, tracks=[NS(bone_name="MovingPanel", translation=[(0, (1, 2, z))], rotation=[], scale=[])])
            for name, z in (("Traverse", 5), ("Return", 3))]
        stage["materialTakes"] = [{"name": "Traverse"}, {"name": "Return"}]
        motions = sifac_native_stage.build_motion_curves(stage, [{"events": [
            {"start": 1., "duration": 1., "values": {"animationTake": "Traverse"}, "stageSourceCue": {"loopMode": 3}},
            {"start": 2., "duration": 2.034 - 2., "values": {"animationTake": "Traverse"}, "stageSourceCue": {"loopMode": 3}},
            {"start": 2., "duration": 1., "values": {"animationTake": "Return"}, "stageSourceCue": {"loopMode": 3}},
        ]}], 4)
        self.assertEqual(motions, [{"path": "Root/MovingPanel", "property": "localPosition.z",
                                    "keys": [[0., -3., 0., 0., True], [1., -5., 0., 0., True],
                                             [2., -4., 0., 0., True], [2.034, -3., 0., 0., True]]}])
