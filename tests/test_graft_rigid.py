"""Rigid accessory grafts using original synthetic Unity types and meshes."""
from copy import copy
from pathlib import Path
import tempfile
import unittest

import numpy as np
import UnityPy

import costume_part_transplant as cpt
from test_graft_game_compat import fixture
from test_graft_shared_assets import pointer
from viewer_scene_fixture import _copy_typetree


STATIC_RENDERER = 12003
LOCAL_POSITION = np.array([.03, .11, -.06])
LOCAL_ROTATION = [0., 0., .382683432365, .923879532511]


def rigid_fixture(*, attached=True, reflected=False, name="Neutral ornament", parent_bone="Head"):
    donor, body, _, material = fixture((255, 0, 0, 255))
    sf = body.assets_file
    static = UnityPy.load(str(Path(__file__).parent / "fixtures/viewer_textured_triangle.unity"))
    templates = {obj.type.name: obj for obj in static.objects}
    anchor = next(obj for obj in donor.objects
                  if obj.type.name == "GameObject" and obj.read_typetree()["m_Name"] == parent_bone)
    game, transform, renderer, mesh_filter, mesh = range(12001, 12006)
    anchor_transform = sf.objects[anchor.read_typetree()["m_Component"][0]["component"]["m_PathID"]]

    def add(kind, path_id, **fields):
        reference = templates[kind]
        template = copy(reference)
        template.type_id = len(sf.types)
        serialized = copy(reference.serialized_type)
        serialized.node = _copy_typetree(reference._get_typetree_node())
        for index, part in enumerate(serialized.node.traverse()):
            for field in ("m_TypeFlags", "m_MetaFlag", "m_RefTypeHash"):
                if getattr(part, field, None) is None:
                    setattr(part, field, 0)
            if part.m_Index is None:
                part.m_Index = index
        template.serialized_type = serialized
        sf.types.append(serialized)
        tree = reference.read_typetree()
        tree.update(**fields)
        return cpt._make_object(sf, template, path_id, tree)

    add("GameObject", game, m_Name=name, m_Component=[
        {"component": pointer(path_id)} for path_id in (transform, renderer, mesh_filter)])
    add("Transform", transform, m_GameObject=pointer(game), m_Children=[],
        m_Father=pointer(anchor_transform.path_id if attached else 0),
        m_LocalPosition=dict(zip("xyz", LOCAL_POSITION)),
        m_LocalRotation=dict(zip("xyzw", LOCAL_ROTATION)),
        m_LocalScale={"x": -1. if reflected else 1., "y": 1., "z": 1.})
    add("MeshRenderer", renderer, m_GameObject=pointer(game), m_Materials=[pointer(material.path_id)])
    add("MeshFilter", mesh_filter, m_GameObject=pointer(game), m_Mesh=pointer(mesh))
    add("Mesh", mesh, m_Name=name)
    if attached:
        tree = anchor_transform.read_typetree()
        tree["m_Children"].append(pointer(transform))
        anchor_transform.save_typetree(tree)
    return UnityPy.load(donor.file.save(packer="original"))


class RigidGraftTests(unittest.TestCase):
    def test_rotated_mirrored_static_part_serializes_in_first_slot(self):
        donor = rigid_fixture(reflected=True)
        target, renderer, old_mesh, original_material = fixture((0, 0, 255, 255))
        geometry = cpt.rigid_donor_geometry(donor, STATIC_RENDERER)
        self.assertEqual((geometry["name"], geometry["anchor"]), ("Neutral ornament", "Head"))
        self.assertEqual(geometry["triangles"].shape, (1, 3))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            donor_path, target_path, output = [root / name for name in ("donor.unity", "target.unity", "graft.unity")]
            donor_path.write_bytes(donor.file.save(packer="original"))
            target_path.write_bytes(target.file.save(packer="original"))
            cpt.transplant_part(str(donor_path), str(target_path), str(output), donor_renderer=STATIC_RENDERER,
                                target_renderer=renderer.path_id, triangle_indices=[0], verbose=False)
            self.assertTrue(cpt.validate(str(output), verbose=False))
            result = UnityPy.load(str(output))
        by_id = {obj.path_id: obj for obj in result.objects}
        original_renderer = renderer.read_typetree()
        updated = by_id[renderer.path_id].read_typetree()
        self.assertEqual(updated["m_Materials"], [pointer(original_material.path_id)])
        self.assertEqual(updated["m_Bones"], original_renderer["m_Bones"])
        mesh = by_id[updated["m_Mesh"]["m_PathID"]].read_typetree()
        old_count = old_mesh.read_typetree()["m_VertexData"]["m_VertexCount"]
        old_faces = sum(map(len, cpt.submesh_triangles(old_mesh.read_typetree())))
        self.assertEqual(len(mesh["m_SubMeshes"]), 1)
        faces, = cpt.submesh_triangles(mesh)
        self.assertEqual(len(faces), old_faces + 1)
        np.testing.assert_array_equal(faces[-1] - old_count, geometry["triangles"][0, [0, 2, 1]])
        count, channels, strides, starts, _ = cpt.stream_layout(mesh)
        raw = np.frombuffer(bytes(mesh["m_VertexData"]["m_DataSize"]), np.uint8)
        weights, indices = cpt.get_skin(raw, mesh, channels, strides, starts, count)
        head = cpt._smr_bone_names(by_id, updated).index("Head")
        np.testing.assert_array_equal(weights[old_count:], np.tile([1., 0., 0., 0.], (3, 1)))
        np.testing.assert_array_equal(indices[old_count:, 0], np.full(3, head))
        positions = cpt.read_attr(raw, cpt.ATTR_POS, channels, strides, starts, count)[old_count:]
        matrix = cpt.mat_from(mesh["m_BindPose"][head])
        local = np.c_[positions, np.ones(3)] @ matrix.T
        authored = np.c_[geometry["positions"], np.ones(3)]
        rotation = cpt._trs(LOCAL_POSITION, LOCAL_ROTATION, [-1., 1., 1.])
        np.testing.assert_allclose(local, authored @ rotation.T, atol=1e-6)

    def test_other_rigid_accessories_use_the_nearest_unique_wearer_bone(self):
        donor = rigid_fixture(name="Arbitrary ornament", parent_bone="LeftForeArm")
        geometry = cpt.rigid_donor_geometry(donor, STATIC_RENDERER)
        target, renderer, mesh, _ = fixture()
        renderer_tree, mesh_tree = renderer.read_typetree(), mesh.read_typetree()
        index, name, _, appended = cpt._rigid_target_attachment(geometry, renderer, renderer_tree, mesh_tree)
        self.assertEqual((geometry["anchor"], name), ("LeftForeArm", "LeftForeArm"))
        self.assertEqual(cpt._smr_bone_names(cpt._index(target)[1], renderer_tree)[index], name)
        self.assertIsNone(appended)
        renderer_tree["m_Bones"].append(renderer_tree["m_Bones"][index])
        mesh_tree["m_BindPose"].append(mesh_tree["m_BindPose"][index])
        with self.assertRaisesRegex(ValueError, "ambiguous bones.*LeftForeArm"):
            cpt._rigid_target_attachment(geometry, renderer, renderer_tree, mesh_tree)

    def test_unattached_and_external_mesh_rigid_candidates_are_refused(self):
        with self.assertRaisesRegex(ValueError, "outside.*skinned bone hierarchy"):
            cpt.rigid_donor_geometry(rigid_fixture(attached=False), STATIC_RENDERER)
        donor = rigid_fixture()
        component = next(obj for obj in donor.objects if obj.path_id == STATIC_RENDERER + 1)
        tree = component.read_typetree()
        tree["m_Mesh"]["m_FileID"] = 1
        component.save_typetree(tree)
        donor = UnityPy.load(donor.file.save(packer="original"))
        with self.assertRaisesRegex(ValueError, "MeshFilter.*no local mesh"):
            cpt.rigid_donor_geometry(donor, STATIC_RENDERER)

    def test_invalid_face_id_does_not_replace_existing_output(self):
        donor, (target, _, _, _) = rigid_fixture(), fixture()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a, b, output = [root / name for name in ("donor.unity", "target.unity", "graft.unity")]
            a.write_bytes(donor.file.save(packer="original"))
            b.write_bytes(target.file.save(packer="original"))
            output.write_bytes(b"existing output")
            with self.assertRaisesRegex(ValueError, "triangles are invalid"):
                cpt.transplant_part(str(a), str(b), str(output), donor_renderer=STATIC_RENDERER,
                                    triangle_indices=[1], verbose=False)
            self.assertEqual(output.read_bytes(), b"existing output")


if __name__ == "__main__":
    unittest.main()
