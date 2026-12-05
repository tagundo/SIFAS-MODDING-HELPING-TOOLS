"""Check exact native inverse binds and declared dynamics with authored inputs."""

import struct
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Object
import unittest
from unittest.mock import patch

import numpy as np

from webtools.core import sifac_native_prop, sifac_stage_source


def _row_matrix(column_matrix):
    return Object(m=np.asarray(column_matrix).T.tolist())


def _model():
    identity = np.eye(4)
    joint = identity.copy()
    joint[:3, 3] = [.5, 0, .75]
    pre = identity.copy()
    pre[2, 3] = 2.
    position = np.array([[0, 0, 2], [1, 0, 2], [0, 1, 2.]])
    mesh = Object(name="AuthoredRibbon", material_name="clay", positions=position, bind_transform=_row_matrix(pre),
                  triangles=[(0, 1, 2)], normals=[], tangents=[], binormals=[], uvs=[], uvs2=[], colors=[],
                  skin=[[(9, 1.)], [(9, .5), (5, .25), (5, .25)], [(5, 1.)]])
    model = Object(bones=[Object(index=5, name="Handle", parent_index=-1, local_matrix=_row_matrix(identity)),
                          Object(index=9, name="Ribbon", parent_index=5, local_matrix=_row_matrix(joint))],
                   submeshes=[mesh], materials=[Object(name="clay", ambient=(1, 1, 1, 1), diffuse_tex=None)])
    return model, mesh, pre


def _fixture_dynamics():
    chunk = struct.Struct("<4sII")
    body_offset = 2 * chunk.size
    body = bytearray(0x540)
    symbol_offset, units, unit_offset, points, names = 0x20, 0x40, 0x60, 0x180, 0x420
    root_name = b"s_dynamics_data\0"
    unit_name = b"ribbon\0"
    bone_names = b"Ribbon\0Extra\0"
    body[names:names + len(root_name + unit_name + bone_names)] = root_name + unit_name + bone_names
    base = lambda offset: body_offset + offset
    struct.pack_into("<QI", body, symbol_offset, base(units), 1)
    struct.pack_into("<Q", body, units, base(unit_offset))
    struct.pack_into("<I4xQQI", body, unit_offset, 0x80000000, base(names + len(root_name)), base(points), 2)
    struct.pack_into("<Q", body, points, base(names + len(root_name + unit_name)))
    struct.pack_into("<Q", body, points + 0x108, base(names + len(root_name + unit_name) + len(b"Ribbon\0")))
    symbols = [(base(symbol_offset), base(names), 0, 12), (base(unit_offset), base(names + len(root_name)), 0, 0x120)]
    return (chunk.pack(b"BLBN", 0, 0) + chunk.pack(b"DATA", len(body), 0) + bytes(body)
            + b"".join(chunk.pack(b"SYM\0", 24, 0) + struct.pack("<QQII", *symbol) for symbol in symbols)
            + chunk.pack(b"\0" * 4, 0, 0))


def _fur_material_table():
    bmd = bytearray(480)

    def label(name):
        offset = len(bmd)
        bmd.extend(name.encode() + b"\0")
        return offset

    struct.pack_into("<4s4xHh12xI12x4h3I", bmd, 0, b"mad\0", 0, 1, 64, 2, 2, 2, 0, 256, 160, 352)
    bmd[4:8] = b"200\0"
    struct.pack_into("<4xI28xHB57x", bmd, 64, label("clay"), 0, 2)
    struct.pack_into("<4xI8xhhBBB25x", bmd, 160, label("fur_simple-0"), 0, -1, 0, 1, 0)
    struct.pack_into("<4xI8xhhBBB25x", bmd, 208, label("fur_simple-10101"), 1, 0, 2, 1, 2)
    struct.pack_into("<4I32x", bmd, 256, 1, label("noise.tga"), 0, label("tFurMap0"))
    struct.pack_into("<4I32x", bmd, 304, 2, label("lookup.tga"), 0, label("tCellLookAt"))
    struct.pack_into("<IIH6x4f", bmd, 352, label("vFurParameter"), 0, 16, .0234375, 4., 0., 0.)
    struct.pack_into("<IIH6x4f", bmd, 384, label("vFsFurParamter"), 0, 16, 1., 0., 5., 0.)
    return bytes(bmd)


def _btx(format_code, payload, additional_levels=0):
    raw = bytearray(64)
    raw[:4] = b"btx\0"
    struct.pack_into("<HH", raw, 8, 8, 8)
    raw[16] = format_code
    raw[18] = additional_levels
    struct.pack_into("<I", raw, 24, len(raw))
    return bytes(raw) + payload


class NativePropSourceTests(unittest.TestCase):
    def test_authored_fur_pass_retains_shell_coordinate_as_unflipped_texcoord2(self):
        shaders = sifac_native_prop._fur_materials(_fur_material_table())["clay"]
        self.assertEqual([shader["shader"] for shader in shaders], ["fur_simple-0", "fur_simple-10101"])
        self.assertEqual(shaders[0]["uniforms"][0]["value"], [.0234375, 4., 0., 0.])
        self.assertEqual(shaders[1]["textures"][1], {"sampler": "tCellLookAt", "sourceName": "lookup.tga"})
        verts = bytearray(3 * 0x64)
        for vertex, value in enumerate((0., .75, 1.)):
            struct.pack_into("<f", verts, vertex * 0x64 + 0x60, value)
        raw = Object(stride=0x64, buff_flag=1, uv_flag=1, tb_flag=0x25, vert_count=3, vert_buff=bytes(verts))
        lane = sifac_native_prop._fur_channel(raw)
        model, mesh, _ = _model()
        imported = sifac_native_prop.build_accessory(model, {}, fur_shells={id(mesh): lane})
        draw = imported["hierarchy"]["nodes"][2]["submeshes"][0]
        self.assertEqual(draw["uv2"], [[0., 0.], [.75, 0.], [1., 0.]])
        self.assertEqual(imported["coverage"]["furShellDraws"], 1)
        raw.stride = 0x60
        with self.assertRaisesRegex(ValueError, "shell vertex layout"):
            sifac_native_prop._fur_channel(raw)

    def test_fur_inputs_preserve_authored_mips_and_bindings_with_shared_texture_pack(self):
        model, _, _ = _model()
        model.materials[0].diffuse_tex = "clay"
        fur = sifac_native_prop._fur_materials(_fur_material_table())
        parsed = Object(model=model, hand_fur_materials=fur)
        hierarchy = {"materials": [{"name": "clay"}], "nodes": [{"submeshes": [{"material": 0, "uv2": [[0, 0]]}]}]}
        clay = _btx(1, bytes(192))
        noise = _btx(13, bytes(64 + 16 + 16), 2)
        lookup = _btx(1, bytes(192))
        header = b"ARC\0" + bytes(4) + struct.pack("<I", 1) + bytes(36)
        native = Object(parse_arc=lambda data: [("lookup.btx", 48, len(data) - 48)])
        with TemporaryDirectory() as directory, patch.dict("os.environ", {"SUKUSTA_DIR": directory}):
            root = Path(directory)
            (root / "clay.btx").write_bytes(clay)
            (root / "noise.btx").write_bytes(noise)
            source = {"path": str(root / "authored.bmarc"), "textureSha256": {"clay": sha256(clay).hexdigest()}}
            archive = root / "shared.pac"
            archive.write_bytes(header + lookup)
            with patch.object(sifac_stage_source, "decoder_modules", return_value=(native, None, None, None)):
                missing, _ = sifac_native_prop._fur_inputs(parsed, source, hierarchy)
                self.assertEqual(missing["missingTextures"], ["lookup"])
                report, payloads = sifac_native_prop._fur_inputs(parsed, {**source, "textureRoot": str(archive)}, hierarchy)
            self.assertEqual(report["missingTextures"], [])
            self.assertEqual(report["materials"][0]["drawNodes"], [0])
            self.assertEqual(report["materials"][0]["shellCoordinate"], {"uvSet": 2, "component": 0})
            self.assertEqual([row["texture"] for row in report["materials"][0]["passes"][1]["textures"]], ["noise", "lookup"])
            self.assertEqual(payloads["lookup"], lookup)
            self.assertEqual(payloads["noise"], noise)
            self.assertEqual(report["textures"]["noise"]["mips"][2], {"width": 2, "height": 2, "offset": 144, "bytes": 16})
            self.assertFalse(report["nativeShaderApplied"])
            with self.assertRaisesRegex(ValueError, "mip bounds"):
                sifac_native_prop._fur_texture(noise[:-1])

    def test_preserves_individual_authored_bind_matrices(self):
        model, mesh, pre = _model()
        source = {5: pre.copy(), 9: np.diag([1., .5, 1., 1.])}
        source[9][:3, 3] = [-.3, .7, .9]
        result = sifac_native_prop.build_accessory(
            model, {}, bind_palettes={id(mesh): {index: _row_matrix(matrix) for index, matrix in source.items()}})
        skin = result["hierarchy"]["skins"][0]
        self.assertEqual((skin["node"], skin["bones"]), (2, [0, 1]))
        self.assertEqual(skin["joints"], [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 0, 0]])
        self.assertEqual(skin["weights"], [[1., 0., 0., 0.], [.5, .5, 0., 0.], [1., 0., 0., 0.]])
        basis = np.diag([1., 1., -1., 1.])
        for i, joint in enumerate((5, 9)):
            binds = skin["bindPoses"][i]
            actual = np.array([[binds[f"e{r}{c}"] for c in range(4)] for r in range(4)])
            np.testing.assert_allclose(actual, basis @ source[joint] @ np.linalg.inv(pre) @ basis)
        draw = result["hierarchy"]["nodes"][2]["submeshes"][0]
        self.assertEqual(draw["positions"], [[0, 0, -2], [1, 0, -2], [0, 1, -2]])
        self.assertEqual(draw["triangles"], [[0, 2, 1]])
        self.assertEqual(result["coverage"]["authoredInverseBindDraws"], 1)

    def test_keeps_chain_assignments_separate_from_playback(self):
        model, _, _ = _model()
        groups = sifac_native_prop.dynamics_metadata(_fixture_dynamics())
        self.assertEqual(groups, [{"name": "ribbon", "type": 0, "flags": 128, "chains": [["Ribbon", "Extra"]]}])
        result = sifac_native_prop.build_accessory(model, {}, groups)
        self.assertEqual(result["dynamics"]["unmappedBones"], ["Extra"])
        self.assertEqual(result["coverage"]["verticesWithDynamicsBindings"], 2)
        self.assertFalse(result["coverage"]["dynamicsApplied"])
        with self.assertRaises(ValueError):
            sifac_native_prop.dynamics_metadata(_fixture_dynamics()[:250])

    def test_rejects_a_source_palette_missing_a_weighted_joint(self):
        model, mesh, pre = _model()
        with self.assertRaisesRegex(ValueError, "missing a weighted joint"):
            sifac_native_prop.build_accessory(model, {}, bind_palettes={id(mesh): {5: _row_matrix(pre)}})
