"""A saved UV copy keeps the other faces, material inputs and original file."""
from copy import deepcopy
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
import UnityPy

import costume_part_transplant as part
from test_graft_uv_texture_upscale import native_fixture
from test_graft_uv_reuse import linear_sample
from webtools.core import model_edits, model_viewer, viewer_mesh_tools, viewer_uv_move


def fixture():
    env, _, mesh, mat = native_fixture(128, 64, (10, 30, 80, 255), (60, 15, 0, 255))
    tree = mesh.read_typetree()
    count, channels, strides, starts, _ = part.stream_layout(tree)
    data = np.frombuffer(bytearray(tree["m_VertexData"]["m_DataSize"]), np.uint8)
    uv = np.tile([(0.125, .125), (.25, .125), (.125, .25)], (count // 3, 1))
    part.write_attr(data, uv, part.ATTR_UV0, channels, strides, starts, count)
    tree["m_VertexData"]["m_DataSize"] = data.tobytes()
    # Face 1 shares a vertex with face 0; face 2 overlaps it in UV space.
    tree["m_IndexBuffer"] = np.array([0, 1, 2, 0, 4, 5, 6, 7, 8], dtype="<u2").tobytes()
    tree["m_SubMeshes"][0].update(firstByte=0, indexCount=9, baseVertex=0, firstVertex=0, vertexCount=9)
    mesh.save_typetree(tree)
    material = mat.read_typetree()
    material["m_ShaderKeywords"] += " _MATCAP_ON"
    main, rim = map(lambda p: p[1], material["m_SavedProperties"]["m_TexEnvs"][:2])
    for slot, template, path_id, first in (("_MainTex", main, 14, 70), ("_RimlightTex", rim, 10000, 110),
                                           ("_MatcapMaskTex", rim, 10001, 30), ("_MatcapTex", main, 10002, 170)):
        env_copy = deepcopy(template)
        pixels = next(obj for obj in env.objects if obj.path_id == template["m_Texture"]["m_PathID"])
        tex = pixels.read_typetree()
        size = tex["m_Width"]
        tex["m_Name"] = slot
        image = np.zeros((size, size, 4), dtype=np.uint8)
        image[..., :3] = [first, first + 1, first + 2]
        image[..., 3] = 255
        image[size // 8:size // 4, size // 8:size // 4, :3] = [first + 20, first + 21, first + 22]
        tex["image data"] = image.tobytes()
        if path_id == pixels.path_id:
            tex["m_TextureSettings"]["m_FilterMode"] = 1
            pixels.save_typetree(tex)
        else:
            part._make_object(mat.assets_file, pixels, path_id, tex)
            env_copy["m_Texture"]["m_PathID"] = path_id
            material["m_SavedProperties"]["m_TexEnvs"].append((slot, env_copy))
    mat.save_typetree(material)
    return env.file.save(packer="lz4"), mesh.path_id, main["m_Texture"]["m_PathID"]


class UVMoveTests(unittest.TestCase):
    def test_bundled_waifu2x_matches_the_reference_without_an_executable(self):
        y, x, c = np.indices((53, 57, 3))
        pixels = ((y * 11 + x * 7 + c * 59 + ((x + y) % 5) * 23) % 256).astype(np.uint8)
        with patch.dict("os.environ", {"ELICHIKA_WAIFU2X_BIN": ""}), patch.object(viewer_uv_move, "waifu_binary", return_value=None):
            self.assertTrue(viewer_uv_move.waifu_available())
            result = np.asarray(viewer_uv_move._waifu(Image.fromarray(pixels)), dtype=np.int16)
        self.assertEqual(result.shape, (106, 114, 3))
        # Pixels from the upstream ncnn model, including both tile boundaries.
        points = [(0, 0), (5, 12), (20, 31), (55, 72), (94, 95), (95, 96), (96, 95), (97, 97), (105, 113)]
        expected = [(0, 61, 119), (124, 185, 255), (233, 4, 61), (92, 158, 214), (176, 240, 18),
                    (76, 133, 214), (78, 138, 217), (134, 176, 174), (4, 63, 127)]
        np.testing.assert_allclose(result[tuple(zip(*points))], expected, atol=2, rtol=0)

    def test_export_moves_one_overlapping_face_onto_all_uv_maps(self):
        raw, mesh_id, tex_id = fixture()
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "costume.unity"
            path.write_bytes(raw)
            prepared = model_viewer.prepare([str(path)], rigged=True,
                face_context={"enabled": False, "allow_download": False})
            token = secrets.token_hex(16)
            model_edits.register_session(token, [str(path)], prepared["rig"])
            ident = {"source": 0, "file": 0, "id": str(mesh_id)}
            texture = dict(ident, id=str(tex_id))
            state = {"version": 1, "meshes": [{"mesh": ident, "uvMove":
                     {"texture": texture, "faces": [1], "scale": 3, "upscale": "original"}}]}
            for key in ("preserveEdges", "smoothEdges"):
                invalid_move = dict(state["meshes"][0]["uvMove"], **{key: "false"})
                with self.assertRaisesRegex(ValueError, "Invalid UV enlargement selection"):
                    viewer_mesh_tools.export(token, dict(state, meshes=[{"mesh": ident, "uvMove": invalid_move}]), Path(root) / "copies")
            saved = viewer_mesh_tools.export(token, state, Path(root) / "copies")
            self.assertEqual(path.read_bytes(), raw)
            change = saved["summary"][0]
            self.assertEqual(change["movedFaces"], 1)
            self.assertEqual(change["split_vertices"], 1)
            self.assertEqual(change["updatedSlots"], ["_MainTex", "_RimlightTex", "_MatcapMaskTex"])
            _, before = viewer_mesh_tools._mesh_records(raw, 0)
            _, after = viewer_mesh_tools._mesh_records(Path(saved["preview_paths"][0]).read_bytes(), 0)
            old, new = before[0], after[0]
            old_faces = viewer_mesh_tools._triangles(old[2], old[2]["m_VertexData"]["m_VertexCount"])[0]
            new_faces = viewer_mesh_tools._triangles(new[2], new[2]["m_VertexData"]["m_VertexCount"])[0]
            pos, uv, *_ = viewer_mesh_tools._arrays(new[1], new[2])
            _, old_uv, *_ = viewer_mesh_tools._arrays(old[1], old[2])
            np.testing.assert_array_equal(uv[new_faces[0]], old_uv[old_faces[0]])
            np.testing.assert_array_equal(uv[new_faces[2]], old_uv[old_faces[2]])
            np.testing.assert_array_equal(pos[new_faces[1][0]], pos[new_faces[0][0]])
            np.testing.assert_allclose(np.ptp(uv[new_faces[1]], axis=0), .375)
            self.assertEqual(new[5][(0, "10002")].get_raw_data(), old[5][(0, "10002")].get_raw_data())
            old_xy, new_xy = old_uv[old_faces[0]].mean(axis=0), uv[new_faces[1]].mean(axis=0)
            for name, obj, _ in viewer_uv_move._materials(new, texture):
                new_image = obj.read().image
                old_image = old[5][(0, str(obj.path_id))].read().image
                def sample(image, uv):
                    return image.getpixel((int(uv[0] * image.width), image.height - 1 - int(uv[1] * image.height)))
                self.assertEqual(sample(new_image, new_xy), sample(old_image, old_xy), name)
                self.assertEqual(sample(new_image, old_xy), sample(old_image, old_xy), name)
                self.assertNotEqual(sample(old_image, new_xy), sample(new_image, new_xy), name)
                old_pixels, new_pixels = np.asarray(old_image), np.asarray(new_image)
                old_triangle, new_triangle = old_uv[old_faces[1]], uv[new_faces[1]]
                for first, second in ((0, 1), (1, 2), (2, 0)):
                    for weight in np.linspace(0, 1, 11):
                        source = old_triangle[first] * weight + old_triangle[second] * (1 - weight)
                        moved = new_triangle[first] * weight + new_triangle[second] * (1 - weight)
                        np.testing.assert_allclose(linear_sample(new_pixels, moved), linear_sample(old_pixels, source),
                                                   atol=1, err_msg=name)

    def test_waifu_uses_all_three_sources_and_keeps_constant_map_colors(self):
        raw, mesh_id, tex_id = fixture()
        _, records = viewer_mesh_tools._mesh_records(raw, 0)
        record = records[0]
        ident = record[0]
        seen = []
        def fake_waifu(image):
            seen.append(image.size)
            return Image.new("RGB", (image.width * 2, image.height * 2), (255, 0, 230))
        operation = {"texture": dict(ident, id=str(tex_id)), "faces": [1], "scale": 3, "upscale": "original"}
        _, original_records = viewer_mesh_tools._mesh_records(raw, 0)
        viewer_uv_move.apply(original_records[0], operation)
        with patch.object(viewer_uv_move, "_waifu", side_effect=fake_waifu):
            result = viewer_uv_move.apply(record, dict(operation, upscale="waifu2x"))
        self.assertEqual(len(seen), 3)
        self.assertEqual(result["updatedSlots"], list(viewer_uv_move.SLOTS))
        for _, obj, _ in viewer_uv_move._materials(record, operation["texture"]):
            reference = original_records[0][5][(0, str(obj.path_id))]
            self.assertEqual(obj.read().image.tobytes(), reference.read().image.tobytes())

    def test_waifu_edge_option_extends_detail_to_moved_edges_on_all_maps(self):
        raw, _, tex_id = fixture()

        def move(upscale, **options):
            env, records = viewer_mesh_tools._mesh_records(raw, 0)
            record = records[0]
            texture = dict(record[0], id=str(tex_id))
            guide = (np.full((256, 256), 12, dtype=np.int16), 0, 0)
            with patch.object(viewer_uv_move, "_detail_source", return_value=guide):
                viewer_uv_move.apply(record, {"texture": texture, "faces": [1], "scale": 3, "upscale": upscale, **options})
            _, saved = viewer_mesh_tools._mesh_records(env.file.save(packer="original"), 0)
            return saved[0], {name: np.asarray(obj.read().image) for name, obj, _ in viewer_uv_move._materials(saved[0], texture)}

        record, original = move("original")
        _, protected = move("waifu2x")
        _, enhanced = move("waifu2x", preserveEdges=False)
        mesh = record[1]
        tree = mesh.read_typetree()
        faces, _, _ = viewer_mesh_tools._triangles(tree, tree["m_VertexData"]["m_VertexCount"])
        _, uv, _, _ = viewer_mesh_tools._arrays(mesh, tree)
        triangle = uv[faces[1]]
        edges = [(1 - weight) * triangle[first] + weight * triangle[second]
                 for first, second in ((0, 1), (1, 2), (2, 0)) for weight in np.linspace(0, 1, 21)]
        for slot in viewer_uv_move.SLOTS:
            base_samples = [linear_sample(original[slot], point) for point in edges]
            np.testing.assert_allclose([linear_sample(protected[slot], point) for point in edges], base_samples, err_msg=slot)
            self.assertTrue(any(np.any(linear_sample(enhanced[slot], point)[:3] > base[:3])
                                for point, base in zip(edges, base_samples)), slot)
            np.testing.assert_array_equal(enhanced[slot][..., 3], original[slot][..., 3], err_msg=slot)

    def test_smooth_edge_ramps_only_the_bounded_rgb_detail(self):
        original = np.empty((64, 64, 4), dtype=np.uint8)
        original[..., :3] = [40, 70, 100]
        original[..., 3] = np.arange(64) * 3
        uv = np.array([[.125, .125], [.375, .125], [.375, .375], [.125, .375]])
        selected = [[0, 1, 2], [0, 2, 3]]
        transform = viewer_uv_move.UVTransform((2, 2), (.1875, .1875))
        moved = transform.remap_uv(uv)

        def render(detail, smooth_edges):
            with Image.fromarray(original) as image:
                result, _ = viewer_uv_move._patch_level(image, [(original, 1)], uv, moved, selected, [],
                    transform, (1, 1, 0, 0, 0), [1_000_000], detail, True,
                    preserve_edges=True, smooth_edges=smooth_edges)
            return result

        guide = (np.zeros((1, 1)), 0, 0)
        with patch.object(viewer_uv_move, "_detail_values", side_effect=lambda values, *_: values[:, :3] + 12):
            base = render(None, False)
            hard = render(guide, False)
            smooth = render(guide, True)
        row = 20  # Well inside the enlarged square in Y.
        start = int(np.flatnonzero(base[row, :, 3] != original[row, :, 3])[0])
        expected = np.array([0, 0, 3, 6, 9, 12, 12])
        np.testing.assert_array_equal(smooth[row, start:start + 7, :3] - base[row, start:start + 7, :3],
                                      np.repeat(expected[:, None], 3, axis=1))
        np.testing.assert_array_equal(hard[row, start:start + 7, 0] - base[row, start:start + 7, 0],
                                      [0, 0, 12, 12, 12, 12, 12])
        np.testing.assert_array_equal(smooth[..., 3], base[..., 3])
        np.testing.assert_array_equal(smooth[:3], original[:3])


if __name__ == "__main__":
    unittest.main()
