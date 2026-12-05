"""Open original SIFAC accessory sources as in-memory hand prop previews."""

import hashlib
import json
import lzma
from pathlib import Path
import struct
from types import SimpleNamespace
import zlib

from webtools import filebrowser

from . import model_viewer, sifac_stage_geometry, sifac_stage_source


_MAX_TEXTURE_BYTES = 80 * 1024 * 1024


def _local_path(value):
    chosen = Path(value).expanduser()
    path = chosen.resolve()
    if chosen.is_symlink() or not filebrowser.is_within_allowed(path):
        raise PermissionError("The SIFAC hand prop source is outside the allowed folders.")
    return path


def _read(path, limit):
    if not path.is_file():
        raise ValueError("Choose an existing SIFAC source file.")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError("The SIFAC hand prop source is empty or exceeds the import limit.")
    return raw


def _texture_files(directory, wanted):
    files = {}
    for index, file in enumerate(directory.iterdir()):
        if index >= sifac_stage_source._MAX_ENTRIES:
            raise ValueError("The SIFAC hand prop texture folder contains too many files.")
        key = sifac_stage_source._texture_name(file.name)
        if file.suffix.casefold() != ".btx" or key not in wanted:
            continue
        path = _local_path(file)
        if path.parent != directory or key in files:
            raise ValueError("The SIFAC hand prop has ambiguous texture files.")
        files[key] = path
    return files


def _texture_data(directory, texture_root, wanted, native):
    if not wanted:
        return
    files = _texture_files(directory, wanted)
    packed = {}
    remaining = wanted - files.keys()
    if remaining and texture_root is not None and texture_root != directory:
        if texture_root.is_dir():
            files.update(_texture_files(texture_root, remaining))
        else:
            raw = _read(texture_root, sifac_stage_source.MAX_SOURCE_BYTES)
            for name, data in sifac_stage_source._arc(raw, native).items():
                key = sifac_stage_source._texture_name(name)
                if name.endswith(".btx") and key in remaining:
                    if key in packed:
                        raise ValueError("The SIFAC hand prop texture archive has ambiguous entries.")
                    packed[key] = data
    budget = _MAX_TEXTURE_BYTES
    for key, path in sorted(files.items()):
        raw = _read(path, budget)
        budget -= len(raw)
        yield key, raw
    for key, raw in sorted(packed.items()):
        budget -= len(raw)
        if budget < 0:
            raise ValueError("The SIFAC hand prop textures exceed the preview limit.")
        yield key, raw


def _add_pixels(total, width, height):
    pixels = width * height
    limit = sifac_stage_source._MAX_TEXTURE_PIXELS
    if not 0 < pixels <= limit or total + pixels > 2 * limit:
        raise ValueError("The SIFAC hand prop textures exceed the preview limit.")
    return total + pixels


def _binding_name(name):
    # The decoder already strips a texture extension from material and embedded names.
    return Path(name.replace("\\", "/")).name.casefold()


def _images(model, directory, texture_root, native, btx, png):
    slots = {name for material in model.materials for name in (material.diffuse_tex, material.normal_tex) if name}
    needed = {_binding_name(name) for name in slots}
    images, hashes, total_pixels = {}, {}, 0
    for name, image in model.embedded_textures.items():
        key = _binding_name(name)
        if key in needed and not image.cube:
            total_pixels = _add_pixels(total_pixels, image.width, image.height)
            images[key] = png.encode_png(image.rgba, image.width, image.height)
    for key, raw in _texture_data(directory, texture_root, needed - images.keys(), native):
        if len(raw) < 40 or not raw.startswith(b"btx\0"):
            raise ValueError("Invalid SIFAC hand prop texture header.")
        hashes[key] = hashlib.sha256(raw).hexdigest()
        width, height = struct.unpack_from("<HH", raw, 8)
        total_pixels = _add_pixels(total_pixels, width, height)
        try:
            data = sifac_stage_source._decode_texture(raw, width, height, btx, png)
        except btx.bcn.UnsupportedTextureFormat:
            data = None
        if data is not None:
            images[key] = data
    bound = {name: images[_binding_name(name)] for name in slots if _binding_name(name) in images}
    pending = []
    if slots - bound.keys():
        pending.append("Missing or unsupported base/normal texture bindings: " + ", ".join(sorted(slots - bound.keys())[:20]))
    if any(m.specular_tex or m.env_tex or m.light_tex for m in model.materials):
        pending.append("Original SIFAC material shaders, reflections and light-map bindings are not applied.")
    return bound, hashes, pending


def read_source(path, *, texture_root=None, expected_sha256=None, expected_textures=None, parse_bmarc=None):
    """Read a local BMARC and its referenced BTX files without building preview media."""
    path = _local_path(path)
    if path.suffix.casefold() != ".bmarc":
        raise ValueError("Choose a SIFAC hand prop BMARC.")
    if texture_root is not None:
        texture_root = _local_path(texture_root)
        if not texture_root.is_dir() and (texture_root.suffix.casefold() != ".pac" or not texture_root.is_file()):
            raise ValueError("Choose an existing BTX folder or SIFAC texture PAC.")
    raw = _read(path, sifac_stage_source.MAX_SOURCE_BYTES)
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("The SIFAC hand prop BMARC has changed since this project was saved.")

    native, bmarc, btx, png = sifac_stage_source.decoder_modules()
    decoder = bmarc if parse_bmarc is None else SimpleNamespace(parse_bmarc=lambda raw, name: parse_bmarc(bmarc, raw, name))
    try:
        parsed = sifac_stage_source._parse_bmarc(raw, path.stem, decoder)
        if parsed.model is None or not parsed.model.has_geometry():
            raise ValueError("The SIFAC hand prop BMARC contains no visible geometry.")
        images, hashes, pending = _images(parsed.model, path.parent, texture_root, native, btx, png)
        if expected_textures is not None and hashes != expected_textures:
            raise ValueError("The SIFAC hand prop textures have changed since this project was saved.")
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC hand prop source contains invalid or truncated data.") from error
    source = {"kind": "sifac-prop-bmarc", "path": str(path), "sha256": digest, "textureSha256": hashes}
    if texture_root is not None:
        source["textureRoot"] = str(texture_root)
    return parsed, images, source, pending


def load_preview(path, *, texture_root=None, expected_sha256=None, expected_textures=None):
    """Read one local BMARC and its referenced BTX files into the existing preview cache."""
    parsed, images, source, pending = read_source(path, texture_root=texture_root, expected_sha256=expected_sha256,
                                                 expected_textures=expected_textures)
    payload = sifac_stage_geometry.build_preview(parsed.model, images, [])
    if parsed.animations:
        pending.append("The hand prop holds its bind pose while following the selected performer bone.")
    json_length = struct.unpack_from("<I", payload, 12)[0]
    document = json.loads(payload[20:20 + json_length])
    token = model_viewer.cache_preview(payload)
    return {"glb": f"/api/viewer/model/{token}.glb", "propSource": source,
            "sourceCoverage": {"modelDraws": len(document["meshes"]), "textures": len(source["textureSha256"]),
                               "previewTextures": len(document.get("images", [])), "pending": pending}}
