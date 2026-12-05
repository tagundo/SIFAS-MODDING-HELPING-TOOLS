"""In-memory hand prop import tests with authored geometry and local files."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from webtools.core import model_viewer, sifac_prop_source, sifac_stage_source


def _marker():
    material = SimpleNamespace(name="paint", diffuse_tex="Paint", normal_tex="", specular_tex="", env_tex="",
                               light_tex="", ambient=(.2, .8, .7, 1))
    mesh = SimpleNamespace(name="Marker", material_name="paint", positions=[(0, 0, 0), (.08, 0, 0), (0, .1, 0)],
                           triangles=[(0, 1, 2)], normals=[(0, 0, 1)] * 3, skin=[],
                           uvs=[(0, 0), (1, 0), (0, 1)], uvs2=[], colors=[])
    return SimpleNamespace(name="Original marker", materials=[material], bones=[], submeshes=[mesh],
                           embedded_textures={}, has_geometry=lambda: True)


def _btx(red=24):
    data = bytearray(44)
    data[:4] = b"btx\0"
    struct.pack_into("<HH", data, 8, 1, 1)
    struct.pack_into("<II", data, 24, 40, 0)
    data[40:] = bytes((red, 130, 230, 255))
    return bytes(data)


def _texture(raw):
    width, height = struct.unpack_from("<HH", raw, 8)
    offset = struct.unpack_from("<I", raw, 24)[0]
    return SimpleNamespace(width=width, height=height, rgba=raw[offset:])


def _png(rgba, width, height):
    output = BytesIO()
    Image.frombytes("RGBA", (width, height), rgba).save(output, format="PNG")
    return output.getvalue()


class SifacHandPropTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.library = self.directory / "library"
        self.library.mkdir()
        self.enterContext(patch.dict("os.environ", {"SUKUSTA_DIR": str(self.library)}))
        self.source = self.library / "marker.bmarc"
        self.source.write_bytes(b"BMAR104\0ARC\0" + bytes(44))
        self.model = _marker()

        def parse_bmarc(raw, name):
            self.assertEqual(raw, self.source.read_bytes())
            self.assertEqual(name, self.source.stem)
            return SimpleNamespace(model=self.model, animations=[])

        def parse_arc(raw):
            yield "textures/Paint.btx", 52, len(raw) - 52

        parser = SimpleNamespace(parse_bmarc=parse_bmarc)
        native = SimpleNamespace(parse_arc=parse_arc)
        btx = SimpleNamespace(decode_btx=_texture, bcn=SimpleNamespace(UnsupportedTextureFormat=NotImplementedError))
        png = SimpleNamespace(encode_png=_png)
        self.enterContext(patch.object(sifac_stage_source, "decoder_modules", return_value=(native, parser, btx, png)))

    def test_resolves_sibling_texture_and_caches_a_glb_without_files(self):
        texture = self.library / "painT.BTX"
        texture.write_bytes(_btx())
        before = set(self.library.iterdir())
        preview = sifac_prop_source.load_preview(self.source)
        token = Path(preview["glb"]).stem
        payload = model_viewer.get_model(token)
        size = struct.unpack_from("<I", payload, 12)[0]
        document = json.loads(payload[20:20 + size])
        self.assertEqual(document["meshes"][0]["name"], "Marker")
        self.assertEqual(document["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"], {"index": 0})
        image_view = document["bufferViews"][document["images"][0]["bufferView"]]
        start = 28 + size + image_view["byteOffset"]
        with Image.open(BytesIO(payload[start:start + image_view["byteLength"]])) as image:
            self.assertEqual(image.getpixel((0, 0)), (24, 130, 230, 255))
        self.assertEqual(set(self.library.iterdir()), before)
        self.assertEqual(preview["propSource"], {"kind": "sifac-prop-bmarc", "path": str(self.source),
                                               "sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
                                               "textureSha256": {"paint": hashlib.sha256(_btx()).hexdigest()}})

    def test_reopens_from_texture_folder_and_detects_source_changes(self):
        texture_root = self.library / "maps"
        texture_root.mkdir()
        self.model.materials[0].diffuse_tex = "Paint.V1"
        texture = texture_root / "paint.v1.btx"
        texture.write_bytes(_btx())
        source = sifac_prop_source.load_preview(self.source, texture_root=texture_root)["propSource"]
        self.assertEqual(set(source["textureSha256"]), {"paint.v1"})
        options = dict(texture_root=source["textureRoot"], expected_sha256=source["sha256"],
                       expected_textures=source["textureSha256"])
        self.assertEqual(sifac_prop_source.load_preview(self.source, **options)["propSource"], source)
        texture.write_bytes(_btx(red=30))
        with self.assertRaisesRegex(ValueError, "textures have changed"):
            sifac_prop_source.load_preview(self.source, **options)
        self.source.write_bytes(self.source.read_bytes() + b"\0")
        with self.assertRaisesRegex(ValueError, "BMARC has changed"):
            sifac_prop_source.load_preview(self.source, **options)

    def test_reads_texture_pac_and_reports_missing_material_binding(self):
        texture_root = self.library / "maps.pac"
        header = bytearray(52)
        header[:4] = b"ARC\0"
        struct.pack_into("<I", header, 8, 1)
        texture_root.write_bytes(header + _btx())
        result = sifac_prop_source.load_preview(self.source, texture_root=texture_root)
        self.assertEqual(result["sourceCoverage"]["previewTextures"], 1)
        result = sifac_prop_source.load_preview(self.source)
        self.assertEqual(result["sourceCoverage"]["previewTextures"], 0)
        self.assertIn("Paint", result["sourceCoverage"]["pending"][0])

    def test_does_not_follow_texture_symlinks_or_traverse_outside_the_library(self):
        outside = self.directory / "paint.btx"
        outside.write_bytes(_btx())
        with self.assertRaises(PermissionError):
            sifac_prop_source.load_preview(self.source, texture_root=outside.parent)
        (self.library / "paint.btx").symlink_to(outside)
        with self.assertRaises(PermissionError):
            sifac_prop_source.load_preview(self.source)

    def test_rejects_invalid_sources_or_referenced_texture_dimensions(self):
        raw = bytearray(_btx())
        struct.pack_into("<HH", raw, 8, 65535, 65535)
        (self.library / "paint.btx").write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "textures exceed"):
            sifac_prop_source.load_preview(self.source)
        self.source.write_bytes(b"BMAR104\0ARC\0")
        with self.assertRaisesRegex(ValueError, "Invalid SIFAC"):
            sifac_prop_source.load_preview(self.source)
