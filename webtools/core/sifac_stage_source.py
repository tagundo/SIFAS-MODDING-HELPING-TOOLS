"""Read original SIFAC stage PAC files for the 3D MV workbench."""
from functools import lru_cache
import hashlib
from importlib import import_module
from io import BytesIO
import json
import lzma
import os
from pathlib import Path
import re
import struct
import sys
import zlib

from PIL import Image

from . import (model_viewer, sifac_song_movie, sifac_stage_cues, sifac_stage_emission, sifac_stage_geometry,
               sifac_stage_lighting, sifac_stage_material_curves, sifac_stage_special_controls,
               sifac_stage_spotlight_motion)


MAX_SOURCE_BYTES = 96 * 1024 * 1024
_MAX_DECODED_BYTES = 128 * 1024 * 1024
_MAX_ENTRIES = 4096
_MAX_TEXTURE_PIXELS = 16_777_216
_CONTROL_NOTES = {
    ".gmk": "The source score enables material and laser cues. SIFAC spotlight and particle bindings are pending.",
    ".lsb": "The preview reads the original laser geometry and timing. The original laser shader is pending.",
    ".lgt": "SIFAC show lighting and post-processing (LGT) are not applied.",
}
_MATERIAL_CHANNELS = {4, 5, 6, 9}
# A MAD material binds a vertex and a pixel program; its gEmissionColor/gEnvironmentColor rows belong to the pixel
# program. An ll3model pixel program declares the environment cube sampler tEnvMap exactly when digit 4 (0-based) of
# its eight-digit name is not 0 (checked on all 768 ll3model fragment programs of shader/ps4/sh_custom.pac
# d96d2034...): st011 syanderia_mt binds ll3model-10000000, which never reads tEnvMap; dairiseki_mt binds
# ll3model-00003000, which does.
_LL3MODEL_PROGRAM = re.compile(r"ll3model-([0-9]{8})")
# The other pixel programs that original stages bind with a MAD environment cube, and whether they declare tEnvMap
# (in all of their variants: True, in none: False), read from the same sh_custom.pac with
# sifac_shader_archive.read_program_inputs: st106 waterlight_mt binds sea-1000, which declares no tEnvMap.
_ARCHIVE_ENV_PROGRAMS = {"sea-1000": False, "sea-1011": True, "water-00": True, "water-01": True, "water-11": True}
_PROGRAM_ROWS = ("gEmissionByShader", "gEnvironmentByShader")

UNBOUND_TEXTURE_RULE = (
    "SIFAC named program texture without a file (r21 M8, M9): the program sampler loop (eboot 0x4624fa..0x462c10) "
    "looks a named texture row up through 0x46e6e0 -> 0x4999c0 -> 0x499fb0 (the registered textures, then the "
    "archives, both limited to the model's id list); a miss skips the bind (0x4626d3 -> 0x462a34), the same end "
    "state as a row without a file name, with no substitute texture and no error, whatever the slot (tSpecularMap, "
    "tMaskMap, tNormalMap, tLightMap, ...). Such a row is unbound like an absent name: its specular and environment "
    "bindings are dropped and it is listed in unboundTextures")
UNBOUND_TEXTURE_CONFIDENCE = "medium"
UNBOUND_TEXTURE_REASON = (
    "named program texture found in none of this stage PAC's texture.pac, gimmick_tex.pac or model textures: "
    "unbound like an absent name; confidence medium because stage/stage_common.pac (eboot pack table 0xc0bb30) was "
    "not checked")

ENVIRONMENT_RULE = (
    "SIFAC environment texture kind and water/sea environment term (r21 E1-E5). A tEnvMap texture is a cube only "
    "when its BTX header byte 0x17 == 1 (eboot 0x4e8152..0x4e8165: flag 0x80 -> GNM type 0xb, else 2D type 9). "
    "water-00 adds F * (env.rgb * gEnvironmentColor.xyz) * L with F = (1 - max(0, N.V))^5 * (1 - rim.w) + rim.w "
    "(rim = gRimLightParameter) and L = saturate(ambient + directional + point); water-01 and water-11 also multiply "
    "by tMaskMap.r; gEnvironmentColor.w is not read. sea-1011 uses the light-prepass diffuse and box projection "
    "(vCubePos / vCubeSize); sea-1000 has no tEnvMap. Port actions: a cube binds (sea-1011 is ledgered: box "
    "projection and prepass not realized); a 2D texture whose one level is a single texel value is that constant, "
    "with CONSTANT_ENVIRONMENT_PREMISES; any other 2D texture is dropped and ledgered; no texture with "
    "gEnvironmentColor.xyz = 0 is dropped exactly (the term is 0 for any finite sample); no texture with another "
    "gEnvironmentColor is open")
CONSTANT_ENVIRONMENT_PREMISES = (
    "the sampler words of the tEnvMap row (b1a..b1d) do not select a border-colour clamp, which would return the "
    "border colour instead of the texel: their meaning is unproven",
    "a 2D texture under the program's cube-addressed sample returns an in-range texel: a GPU (ISA) behaviour that "
    "was not emulated")
# Water/sea pixel programs that sample tEnvMap: (tMaskMap.r factor, light prepass).
_WATER_ENVIRONMENT = {"water-00": (False, False), "water-01": (True, False), "water-11": (True, False),
                      "sea-1011": (False, True)}
_ENV_SLOT = "tEnvMap"


@lru_cache(maxsize=1)
def decoder_modules():
    """Load the separately installed noesis-llsifac Python decoder."""
    directory = os.environ.get("SIFAC_TOOLS_DIR")
    path = str(Path(directory).expanduser().resolve()) if directory else None
    added = path is not None and path not in sys.path
    if added:
        sys.path.insert(0, path)
    try:
        return tuple(import_module(name) for name in
                     ("sifac_native", "sifac_bmarc", "sifac_btx", "sifac_png"))
    except ImportError as error:
        raise ValueError("SIFAC PAC import needs the noesis-llsifac decoders. "
                         "Set SIFAC_TOOLS_DIR to the installed tools directory.") from error
    finally:
        if added:
            sys.path.remove(path)


def _compression_header(data):
    if len(data) < 16:
        raise ValueError("Truncated SIFAC compression header.")
    packed, size = struct.unpack_from("<II", data, 8)
    if not 0 < packed <= len(data) - 16 or not 0 < size <= _MAX_DECODED_BYTES:
        raise ValueError("Invalid SIFAC archive compression size.")
    codec = data[4:8].lower()
    if codec == b"lzma":
        if packed < 5 or struct.unpack_from("<I", data, 17)[0] > _MAX_DECODED_BYTES:
            raise ValueError("Invalid SIFAC archive compression dictionary.")
    elif codec != b"zlib":
        raise ValueError("Unsupported SIFAC archive compression.")
    return codec, packed, size


def _decompress(data, native):
    codec, packed, size = _compression_header(data)
    if codec == b"lzma":
        decoded = native.decompress_cmp(data)
    else:
        decoded = zlib.decompressobj().decompress(data[16:16 + packed], size + 1)
    if len(decoded) != size:
        raise ValueError("The SIFAC archive's decompressed length does not match its header.")
    return decoded


def _arc(data, native):
    if data.startswith(b"cmp\0"):
        data = _decompress(data, native)
    if len(data) < 48 or not data.startswith(b"ARC\0"):
        raise ValueError("This file is not a SIFAC PAC archive.")
    count = struct.unpack_from("<I", data, 8)[0]
    if count > _MAX_ENTRIES or 48 + 4 * count > len(data):
        raise ValueError("Invalid SIFAC archive entry count.")
    entries = {}
    total = 0
    for name, offset, size in native.parse_arc(data):
        key = name.casefold()
        if key in entries or not 0 <= offset <= len(data) or not 0 <= size <= len(data) - offset:
            raise ValueError("The SIFAC archive contains invalid or duplicate entries.")
        total += size
        if total > _MAX_DECODED_BYTES:
            raise ValueError("The SIFAC archive entry data exceeds the preview limit.")
        entries[key] = data[offset:offset + size]
    return entries


def _texture_name(name):
    return Path(name.replace("\\", "/")).stem.casefold()


def _parse_with_palettes(data, name, bmarc, palettes):
    """``bmarc.parse_bmarc`` that also keeps each skinned draw's authored MTXP palette.

    ``palettes[id(draw)] = (draw, {joint: MTXP matrix}, BML weight count, unread)``; None in place of the
    mapping when the draw's bone map and palette are absent or ambiguous. The decoder reads all four
    Weights1 pairs of a draw with more than four weights, while the engine skins weight count 5-6 with only
    Weights1.xy; ``unread`` counts the vertices with a nonzero Weights1.zw there (0 in every original stage).
    """
    class Archive(bmarc._Arc):
        def _build_submesh(self, mesh, node_index, material_index):
            draw = super()._build_submesh(mesh, node_index, material_index)
            if draw is not None and getattr(mesh, "buff_flag", 0) & 1:
                slot, mapping = mesh.bone_map_idx, None
                if 0 <= slot < min(len(self.bone_maps), len(self.mtx_palettes)):
                    bones, matrices = self.bone_maps[slot], self.mtx_palettes[slot]
                    if bones and len(bones) == len(matrices) and len(set(bones)) == len(bones):
                        mapping = dict(zip(bones, matrices))
                count, unread = getattr(mesh, "weight_count", None), 0
                if count in (5, 6):
                    unread = sum(struct.unpack_from("<2f", mesh.vert_buff, vertex * mesh.stride + 0x28) != (0., 0.)
                                 for vertex in range(mesh.vert_count))
                palettes[id(draw)] = draw, mapping, count, unread
            return draw

    if not bmarc.is_bmarc(data):
        raise ValueError("Invalid SIFAC model or motion archive.")
    result = bmarc.ParsedArchive(name=name)
    parser = Archive(name, result)
    parser.read(bmarc.BinaryReader(data[0x08:]))
    if parser.has_model:
        result.model = parser.build_model()
    result.animations = parser.animations
    return result


def _parse_bmarc(data, name, bmarc, material_curves=None, native=None, *, material_colors=None,
                 spotlight_rotations=None, bind_palettes=None):
    if len(data) < 56 or not data.startswith(b"BMAR104\0ARC\0"):
        raise ValueError("Invalid SIFAC model or motion archive.")
    count = struct.unpack_from("<I", data, 16)[0]
    if count > _MAX_ENTRIES or 56 + 4 * count > len(data):
        raise ValueError("Invalid SIFAC model or motion entry count.")
    decoded_size = 0
    color_members = {}
    capture = any(collector is not None for collector in (material_curves, material_colors, spotlight_rotations))
    for (offset,) in struct.iter_unpack("<I", data[56:56 + 4 * count]):
        offset += 8
        size, start, compressed = struct.unpack_from("<IHB", data, offset)
        start += offset
        if size > len(data) - start:
            raise ValueError("Invalid SIFAC model or motion entry length.")
        member = data[start:start + size] if capture else None
        if compressed and data[start:start + 4] == b"cmp\0":
            _, _, size = _compression_header(data[start:start + size])
        decoded_size += size
        if decoded_size > _MAX_DECODED_BYTES:
            raise ValueError("The SIFAC model or motion exceeds the expanded size limit.")
        if member and compressed and member.startswith(b"cmp\0"):
            member = _decompress(member, native)
        if member and member.startswith(b"ANHD"):
            if material_curves is not None:
                curves = sifac_stage_material_curves.parse_bma_material_curves(member)
                if curves is not None:
                    material_curves.append(curves)
            if spotlight_rotations is not None:
                rotations = sifac_stage_spotlight_motion.read_bma_rotations(member)
                if rotations is not None:
                    spotlight_rotations.append(rotations)
        if material_colors is not None and member and member[:4] in (b"BML\0", b"mad\0"):
            if member[:4] in color_members:
                raise ValueError("A SIFAC stage model contains duplicate material source members.")
            color_members[member[:4]] = member
    if b"BML\0" in color_members:
        material_colors.update(sifac_stage_emission.read_model_materials(
            color_members[b"BML\0"], color_members.get(b"mad\0")))
    if bind_palettes is not None:
        return _parse_with_palettes(data, name, bmarc, bind_palettes)
    return bmarc.parse_bmarc(data, name)


def _decode_texture(raw, width, height, btx, png):
    if len(raw) < 40 or not raw.startswith(b"btx\0"):
        raise ValueError("Invalid SIFAC stage texture header.")
    if raw[23]:
        return None
    if raw[16] != 13:
        tex = btx.decode_btx(raw)
        return png.encode_png(tex.rgba, tex.width, tex.height)
    # BTX stores standard BC7 blocks. A DDS DX10 header lets Pillow decode them.
    length = ((width + 3) // 4) * ((height + 3) // 4) * 16
    offset = struct.unpack_from("<I", raw, 24)[0]
    if not 40 <= offset <= len(raw) - length:
        raise ValueError("Truncated SIFAC BC7 stage texture.")
    header = b"DDS " + struct.pack("<31I", 124, 0x81007, height, width, length, 0, 1, *([0] * 11),
                                   32, 4, int.from_bytes(b"DX10", "little"), 0, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0)
    header += struct.pack("<5I", 98, 3, 0, 1, 0)  # BC7_UNORM, 2D, one array entry
    with Image.open(BytesIO(header + raw[offset:offset + length]), formats=["DDS"]) as image:
        output = BytesIO()
        image.save(output, format="PNG", compress_level=1)
        return output.getvalue()


def _texture_files(packs, native):
    files = {}
    for pack in ("texture.pac", "gimmick_tex.pac"):
        if pack in packs:
            files.update({_texture_name(name): raw for name, raw in _arc(packs[pack], native).items()
                          if name.endswith(".btx")})
    return files


def _texture_kind(key, files, embedded):
    """"cube", "2d" or "missing" for a texture key (``ENVIRONMENT_RULE``: a cube only when BTX byte 0x17 == 1)."""
    if key in embedded:
        return "cube" if embedded[key].cube else "2d"
    if key not in files:
        return "missing"
    raw = files[key]
    if len(raw) < 40 or not raw.startswith(b"btx\0"):
        raise ValueError("Invalid SIFAC stage texture header.")
    return "cube" if raw[0x17] == 1 else "2d"


def _single_texel(key, files, btx, png):
    """The RGBA8 value of a 2D stage texture whose every stored texel of every stored level is that one value, else
    None. BTX byte 18 counts the levels after the first; a BC7 texture must hold exactly those levels and each is
    decoded; another format counts only with one level. A model-embedded texture is not checked (None)."""
    if key not in files:
        return None
    raw = files[key]
    width, height = struct.unpack_from("<HH", raw, 8)
    if not 0 < width * height <= _MAX_TEXTURE_PIXELS:
        raise ValueError("The SIFAC stage textures exceed the preview limit.")
    if raw[16] != 13:
        if raw[18]:
            return None
        with Image.open(BytesIO(_decode_texture(raw, width, height, btx, png)), formats=["PNG"]) as image:
            levels = [image.convert("RGBA").tobytes()]
    else:
        offset = struct.unpack_from("<I", raw, 24)[0]
        sizes = [(max(1, width >> level), max(1, height >> level)) for level in range(raw[18] + 1)]
        lengths = [((w + 3) // 4) * ((h + 3) // 4) * 16 for w, h in sizes]
        if not 40 <= offset or offset + sum(lengths) != len(raw):
            return None
        levels = []
        for (w, h), length in zip(sizes, lengths):
            # The decoder Pillow uses for DXGI_FORMAT_BC7_UNORM, as the cube and 2D BC7 paths.
            with Image.frombytes("RGBA", (((w + 3) // 4) * 4, ((h + 3) // 4) * 4), raw[offset:offset + length],
                                 "bcn", (7, "BC7")) as image:
                levels.append(image.crop((0, 0, w, h)).tobytes())
            offset += length
    texels = {level[at:at + 4] for level in levels for at in range(0, len(level), 4)}
    return list(texels.pop()) if len(texels) == 1 else None


def _unbind_missing_textures(material_colors, files, embedded):
    """Apply ``UNBOUND_TEXTURE_RULE`` to the stage materials (in place) and return the unbound rows.

    Every named MAD program texture (``madTextures``) whose file is in neither the stage texture packs nor the model
    goes to the material's ``unboundTextures`` [{"shader", "slot", "texture", "confidence", "reason"}]; its
    ``specularTexture``, ``specularMapByShader`` and ``environmentTexture`` bindings are dropped, as for an absent
    name. ``madTextures`` keeps the stored rows.
    """
    rows = []
    for name, source in sorted(material_colors.items()):
        if source.get("bmlRecords") == []:
            continue  # MAD-only: no draw.
        missing = [row for row in source.get("madTextures", ())
                   if _texture_name(row["texture"]) not in files and _texture_name(row["texture"]) not in embedded]
        if not missing:
            continue
        keys = {_texture_name(row["texture"]) for row in missing}
        source["unboundTextures"] = [{**row, "confidence": UNBOUND_TEXTURE_CONFIDENCE,
                                      "reason": UNBOUND_TEXTURE_REASON} for row in missing]
        for key in ("specularTexture", "environmentTexture"):
            if key in source and _texture_name(source[key]) in keys:
                del source[key]
        if "specularMapByShader" in source:
            kept = [row for row in source["specularMapByShader"] if _texture_name(row["texture"]) not in keys]
            if kept:
                source["specularMapByShader"] = kept
            else:
                del source["specularMapByShader"]
        rows.extend({"material": name, **row} for row in source["unboundTextures"])
    return rows


def _environment_plan(source, files, embedded, btx, png):
    """The environment term of a stage material (``ENVIRONMENT_RULE``), or None when its pixel program is not a
    water/sea program that samples tEnvMap and it binds no ll3model environment texture.

    {"program", "family", "texture" (the MAD tEnvMap name or None), "textureKind" ("cube", "2d", "missing" or None),
    "environmentColor" / "rimLight" (the program's gEnvironmentColor / gRimLightParameter rgba or None), "action"
    ("bind", "constant", "drop" or "open"), "exact" (the action reproduces the source term; None when the r21 rules do
    not cover the program), "reason", "premises"}; water/sea programs add "rimFresnelF0" (rim.w), "maskFactor" and
    "lightPrepass"; "constant" adds "constantRgba8" and "constantRgba".
    """
    fragments = [row["shader"] for row in source.get("madPrograms", ()) if row["kind"] == "fragment"]
    if len(fragments) != 1 or source.get("bmlRecords") == []:
        return None
    program = fragments[0]
    family = sifac_stage_emission.program_family(program)
    texture = next((row["texture"] for row in source.get("madTextures", ())
                    if row["shader"] == program and row["slot"] == _ENV_SLOT), None)
    water = program in _WATER_ENVIRONMENT
    if not water and (family != "ll3model" or texture is None or environment_program_samples(source) is not True):
        return None
    key = _texture_name(texture) if texture is not None else None
    kind = None if key is None else _texture_kind(key, files, embedded)
    colors = {}
    for slot, field in (("gEnvironmentByShader", "environmentColor"), ("gRimLightByShader", "rimLight")):
        rows = [row["rgba"] for row in source.get(slot, ()) if row["shader"] == program]
        colors[field] = rows[0] if len(rows) == 1 else None
    plan = {"program": program, "family": family, "texture": texture, "textureKind": kind, **colors,
            "premises": []}
    if not water:
        if kind == "cube":
            plan.update(action="bind", exact=None, reason="ll3model environment cube (outside the r21 water rules)")
        else:
            plan.update(action="drop", exact=False,
                        reason=f"ll3model environment texture is {kind}: the 2D or missing environment reflection "
                               "(coverage env_2d_reflection) is not realized")
        return plan
    mask, prepass = _WATER_ENVIRONMENT[program]
    rim, env = colors["rimLight"], colors["environmentColor"]
    plan.update(rimFresnelF0=rim[3] if rim is not None else None, maskFactor=mask, lightPrepass=prepass)
    if env is None or rim is None:
        plan.update(action="open", exact=False,
                    reason="the program has no single gEnvironmentColor or gRimLightParameter row")
    elif kind == "cube" and prepass:
        plan.update(action="drop", exact=False,
                    reason="sea-1011 box projection (vCubePos / vCubeSize) and light-prepass diffuse are not realized")
    elif kind == "cube":
        plan.update(action="bind", exact=True, reason="environment cube")
    elif kind == "2d":
        texel = _single_texel(key, files, btx, png)
        if texel is None:
            plan.update(action="drop", exact=False,
                        reason="a 2D texture with more than one texel value under the cube-addressed sample: what the "
                               "GPU returns is unproven")
        else:
            plan.update(action="constant", exact=False, constantRgba8=texel,
                        constantRgba=[sifac_stage_emission._float32(value / 255) for value in texel],
                        reason="a 2D texture of one texel value under the cube-addressed sample",
                        premises=list(CONSTANT_ENVIRONMENT_PREMISES))
    elif all(value == 0 for value in env[:3]):
        plan.update(action="drop", exact=True,
                    reason="no environment texture and gEnvironmentColor.xyz = 0: the term is 0 for any finite sample")
    else:
        plan.update(action="open", exact=False,
                    reason="no environment texture and gEnvironmentColor.xyz is not 0: the value the unbound sampler "
                           "returns is open")
    return plan


def _stage_textures(files, model, btx, png, *, specular_slots=(), effect_slots=(), unbound=()):
    """Decode the textures the stage draws. ``unbound`` (texture keys, ``UNBOUND_TEXTURE_RULE``): normal-map names
    that stay unbound and are not reported as missing."""
    unbound = set(unbound)
    slots = {material.diffuse_tex for material in model.materials if material.diffuse_tex}
    slots.update(material.normal_tex for material in model.materials
                 if material.normal_tex and _texture_name(material.normal_tex) not in unbound)
    specular_slots = set(specular_slots)
    images, notes, decoded = {}, [], {}
    embedded = {_texture_name(name): image for name, image in model.embedded_textures.items()}
    total_pixels = 0
    for name in sorted(slots.union(specular_slots, effect_slots)):
        key = _texture_name(name)
        if key not in decoded:
            tex = model.embedded_textures.get(name) or embedded.get(key)
            if tex is not None and not tex.cube:
                total_pixels += tex.width * tex.height
                if not 0 < tex.width * tex.height <= _MAX_TEXTURE_PIXELS or total_pixels > 4 * _MAX_TEXTURE_PIXELS:
                    raise ValueError("The SIFAC stage textures exceed the preview limit.")
                decoded[key] = png.encode_png(tex.rgba, tex.width, tex.height)
            elif key in files:
                raw = files[key]
                width, height = struct.unpack_from("<HH", raw, 8)
                total_pixels += width * height
                if not 0 < width * height <= _MAX_TEXTURE_PIXELS or total_pixels > 4 * _MAX_TEXTURE_PIXELS:
                    raise ValueError("The SIFAC stage textures exceed the preview limit.")
                decoded[key] = _decode_texture(raw, width, height, btx, png)
            else:
                decoded[key] = None
        if decoded[key] is not None:
            images[name] = decoded[key]
    unresolved = slots - images.keys()
    if unresolved:
        notes.append("Missing or unsupported base/normal texture bindings: " + ", ".join(sorted(unresolved)[:20]))
    missing_specular = specular_slots - images.keys()
    if missing_specular:
        notes.append("Missing or unsupported specular texture bindings: " + ", ".join(sorted(missing_specular)[:20]))
    if any(m.specular_tex or m.env_tex or m.light_tex for m in model.materials):
        notes.append("Original SIFAC material shaders, reflections and light-map bindings are not applied.")
    return images, len(files), notes


def _stage_motions(motions, native, bmarc, *, spotlight_clips=()):
    clips, material_takes = [], []
    spotlight_rotations = {}
    spotlight_names = {name.casefold(): name for name in spotlight_clips}
    for name, data in motions.items():
        material = []
        spotlight_name = spotlight_names.get(Path(name).stem.casefold())
        rotations = [] if spotlight_name is not None else None
        animations = _parse_bmarc(data, name, bmarc, material, native, spotlight_rotations=rotations).animations
        clips.extend(animations)
        if len(material) == 1 and len(animations) <= 1:
            take_name = animations[0].name if animations else Path(name).stem
            material_takes.append({**material[0], "name": take_name})
        if rotations:
            if len(rotations) != 1 or spotlight_name in spotlight_rotations:
                raise ValueError("A SIFAC spotlight clip contains ambiguous rotation takes.")
            spotlight_rotations[spotlight_name] = rotations[0]
    return clips, material_takes, spotlight_rotations


def _read_pac(path, expected_sha256):
    with path.open("rb") as stream:
        raw = stream.read(MAX_SOURCE_BYTES + 1)
    if not 0 < len(raw) <= MAX_SOURCE_BYTES:
        raise ValueError("The SIFAC stage source exceeds the import limit.")
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("The SIFAC stage PAC has changed since this project was saved.")
    return raw, digest


def read_cues(path, *, expected_sha256):
    if path.suffix.casefold() != ".pac":
        raise ValueError("Choose the original SIFAC stage PAC.")
    raw, _ = _read_pac(path, expected_sha256)
    native, *_ = decoder_modules()
    try:
        controls = _arc(_arc(raw, native)["data.pac"], native)
        return sifac_stage_cues.parse_gimmick_data(controls["gimmick_data.gmk"])
    except (KeyError, IndexError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC stage PAC is missing its original cue table.") from error


def read_common_material_palette(path):
    """Read the original common PAC's character-image colors for stage cues."""
    if path.suffix.casefold() != ".pac":
        raise ValueError("Choose the original SIFAC common PAC.")
    raw, _ = _read_pac(path, None)
    native, *_ = decoder_modules()
    try:
        common = _arc(raw, native)
        params = _arc(common["character_common.pac"], native)["character_params.bin"]
        if params.startswith(b"cmp\0"):
            params = _decompress(params, native)
        return sifac_stage_emission.parse_image_color_palette(params)
    except (KeyError, IndexError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC common PAC is missing its character image color palette.") from error


def read_common_song_movie(path, music_id, stage_id=None):
    """Read the original common PAC's monitor movie for a song and, for a chosen stage, its strip letter."""
    if path.suffix.casefold() != ".pac":
        raise ValueError("Choose the original SIFAC common PAC.")
    raw, _ = _read_pac(path, None)
    native, *_ = decoder_modules()
    tables = []
    try:
        common = _arc(raw, native)
        for pack, name in (("live_common.pac", "live_datas.bin"), ("stage_common.pac", "stage_datas.bin")):
            table = _arc(common[pack], native)[name]
            tables.append(_decompress(table, native) if table.startswith(b"cmp\0") else table)
    except (KeyError, IndexError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC common PAC is missing its live or stage data table.") from error
    movie = sifac_song_movie.read_song_movie(tables[0], music_id)
    if stage_id is not None:
        movie["strip"] = sifac_song_movie.read_stage_movie_strip(tables[1], stage_id)
    return movie


def environment_program_samples(slots):
    """Whether the pixel program(s) of a MAD material's color rows sample tEnvMap.

    Returns True or False, or None when no program is recorded, a program is neither an ll3model-DDDDDDDD name nor
    one of the archive-checked programs, or the bound programs disagree (the caller then keeps the MAD cube binding
    as before).
    """
    answers = set()
    for program in {row["shader"] for key in _PROGRAM_ROWS for row in slots.get(key, [])}:
        match = _LL3MODEL_PROGRAM.fullmatch(program)
        if match is not None:
            answers.add(match.group(1)[4] != "0")
        elif program in _ARCHIVE_ENV_PROGRAMS:
            answers.add(_ARCHIVE_ENV_PROGRAMS[program])
        else:
            return None
    return answers.pop() if len(answers) == 1 else None


def _stage_model(packs, native, bmarc, *, material_colors=None, bind_palettes=None, notes=None):
    if "model.pac" not in packs:
        raise ValueError("Choose a SIFAC stage PAC containing model.pac.")
    models = []
    for name, data in _arc(packs["model.pac"], native).items():
        if not name.endswith(".bmarc"):
            continue
        colors = {} if material_colors is not None else None
        palettes = {} if bind_palettes is not None else None
        model = _parse_bmarc(data, name, bmarc, native=native, material_colors=colors, bind_palettes=palettes).model
        if model is not None and model.has_geometry():
            models.append((model, colors, palettes))
    if len(models) != 1:
        raise ValueError("The SIFAC stage PAC must contain one visible stage model.")
    model, colors, palettes = models[0]
    if bind_palettes is not None:
        bind_palettes.update(palettes)
    if material_colors is not None:
        dropped, unknown = set(), set()
        for material in model.materials:
            if material.name not in colors:
                continue
            if material.env_tex:
                samples = environment_program_samples(colors[material.name])
                if samples is False:
                    dropped.add(material.name)
                else:
                    if samples is None:
                        unknown.add(material.name)
                    colors[material.name]["environmentTexture"] = material.env_tex
            if material.specular_tex:
                colors[material.name]["specularTexture"] = _texture_name(material.specular_tex)
        material_colors.update(colors)
        if notes is not None and dropped:
            notes.append("Environment cubes dropped because the bound pixel program does not sample "
                         "tEnvMap: " + ", ".join(sorted(dropped)))
        if notes is not None and unknown:
            notes.append("Environment cubes kept as bound because the bound pixel program could not be "
                         "checked: " + ", ".join(sorted(unknown)))
    return model


def _bmarc_members(data, native):
    """Yield the decoded members of a model or motion archive, in entry order."""
    if len(data) < 56 or not data.startswith(b"BMAR104\0ARC\0"):
        raise ValueError("Invalid SIFAC model or motion archive.")
    count = struct.unpack_from("<I", data, 16)[0]
    if count > _MAX_ENTRIES or 56 + 4 * count > len(data):
        raise ValueError("Invalid SIFAC model or motion entry count.")
    for (offset,) in struct.iter_unpack("<I", data[56:56 + 4 * count]):
        offset += 8
        size, start, compressed = struct.unpack_from("<IHB", data, offset)
        start += offset
        if size > len(data) - start:
            raise ValueError("Invalid SIFAC model or motion entry length.")
        member = data[start:start + size]
        if compressed and member.startswith(b"cmp\0"):
            member = _decompress(member, native)
        yield member


def _bmarc_member(data, native, tag):
    """Return the one decoded member of a model archive that starts with ``tag``, or None."""
    found = [member for member in _bmarc_members(data, native) if member.startswith(tag)]
    if len(found) > 1:
        raise ValueError("A SIFAC stage model contains duplicate material source members.")
    return found[0] if found else None


def read_material_render_states(path, *, expected_sha256=None):
    """Read the stored MAD render words of the PAC's visible stage model, keyed by material name."""
    raw, _ = _read_pac(path, expected_sha256)
    native, bmarc, *_ = decoder_modules()
    try:
        packs = _arc(raw, native)
        if "model.pac" not in packs:
            raise ValueError("Choose a SIFAC stage PAC containing model.pac.")
        models = []
        for name, data in _arc(packs["model.pac"], native).items():
            if not name.endswith(".bmarc"):
                continue
            model = _parse_bmarc(data, name, bmarc, native=native).model
            if model is not None and model.has_geometry():
                models.append(_bmarc_member(data, native, b"mad\0"))
        if len(models) != 1:
            raise ValueError("The SIFAC stage PAC must contain one visible stage model.")
        return {} if models[0] is None else sifac_stage_emission.read_mad_render_states(models[0])
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC stage PAC contains invalid or truncated data.") from error


def read_model_members(path, *, expected_sha256=None):
    """Return the decoded BML and MAD members of the PAC's visible stage model (MAD None when absent)."""
    raw, digest = _read_pac(path, expected_sha256)
    native, bmarc, *_ = decoder_modules()
    try:
        packs = _arc(raw, native)
        if "model.pac" not in packs:
            raise ValueError("Choose a SIFAC stage PAC containing model.pac.")
        models = []
        for name, data in _arc(packs["model.pac"], native).items():
            if not name.endswith(".bmarc"):
                continue
            model = _parse_bmarc(data, name, bmarc, native=native).model
            if model is not None and model.has_geometry():
                models.append((name, _bmarc_member(data, native, b"BML\0"), _bmarc_member(data, native, b"mad\0")))
        if len(models) != 1 or models[0][1] is None:
            raise ValueError("The SIFAC stage PAC must contain one visible stage model.")
        name, bml, mad = models[0]
        return {"sha256": digest, "model": name, "bml": bml, "mad": mad}
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC stage PAC contains invalid or truncated data.") from error


def read_motion_members(path, *, expected_sha256=None):
    """Return every decoded BMA member (ANHD) of the PAC's motion.pac and model.pac archives.

    Keys are "<pack>/<archive>" ("#<n>" added for a second BMA member of one archive). Which of these motions the
    stage plays, and on which clock, is not decided here: a caller that needs a static node uses all of them.
    """
    raw, _ = _read_pac(path, expected_sha256)
    native, *_ = decoder_modules()
    try:
        packs = _arc(raw, native)
        if "model.pac" not in packs:
            raise ValueError("Choose a SIFAC stage PAC containing model.pac.")
        found = {}
        for pack, archives in (("motion.pac", _motion_files(packs, native)),
                               ("model.pac", _arc(packs["model.pac"], native))):
            for name, data in sorted(archives.items()):
                if not name.endswith(".bmarc"):
                    continue
                members = [member for member in _bmarc_members(data, native) if member.startswith(b"ANHD")]
                for index, member in enumerate(members):
                    found[f"{pack}/{name}" + (f"#{index}" if index else "")] = member
        return found
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC stage PAC contains invalid or truncated data.") from error


_MOTION_CHUNKS = (b"ANSK", b"ANMT", b"ANVS", b"ANMS")


def _anhd_summary(member):
    """(sorted motion chunk tags, fps, end frame) of one decoded ANHD member."""
    tags, offset = set(), 0
    while offset + 12 <= len(member):
        tag, size, _ = struct.unpack_from("<4sII", member, offset)
        start = offset + 12
        if tag == b"\0" * 4:
            break
        if start + size > len(member):
            raise ValueError("Invalid SIFAC BMA chunk bounds.")
        if tag in _MOTION_CHUNKS:
            tags.add(tag.decode("ascii"))
        offset = (start + size + 3) & ~3
    fps, end = struct.unpack_from("<2f", member, 16)
    return sorted(tags), fps, end


def read_motion_entries(path, *, expected_sha256=None):
    """Return the stage's motion.pac entries in archive order with their case-preserved names.

    Each row is ``{"name", "chunks", "fps", "endFrame"}``: ``chunks`` are the motion chunk tags (ANSK, ANMT, ANVS,
    ANMS) of the entry's ANHD members, ``fps``/``endFrame`` those of its first ANHD member (None without one). The
    engine resolves a gimmick clip against these names in this order
    (``sifac_stage_program.resolve_engine_clip``).
    """
    raw, _ = _read_pac(path, expected_sha256)
    native, *_ = decoder_modules()
    try:
        packs = _arc(raw, native)
        data = packs.get("motion.pac", b"")
        if data.startswith(b"cmp\0"):
            data = _decompress(data, native)
        rows = []
        for name, offset, size in (native.parse_arc(data) if data else ()):
            if not 0 <= offset <= len(data) or not 0 <= size <= len(data) - offset or len(rows) >= _MAX_ENTRIES:
                raise ValueError("The SIFAC archive contains invalid or duplicate entries.")
            entry = data[offset:offset + size]
            chunks, fps, end = set(), None, None
            if name.casefold().endswith(".bmarc"):
                for member in _bmarc_members(entry, native):
                    if member.startswith(b"ANHD"):
                        tags, member_fps, member_end = _anhd_summary(member)
                        chunks.update(tags)
                        if fps is None:
                            fps, end = member_fps, member_end
            rows.append({"name": name, "chunks": sorted(chunks), "fps": fps, "endFrame": end})
        return rows
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC stage PAC contains invalid or truncated data.") from error


def _motion_files(packs, native):
    entries = _arc(packs["motion.pac"], native) if "motion.pac" in packs else {}
    return {name: data for name, data in entries.items() if name.endswith(".bmarc")}


def _stage_controls(packs, native, pending):
    controls = _arc(packs["data.pac"], native) if "data.pac" in packs else {}
    cues = sifac_stage_cues.parse_gimmick_data(controls["gimmick_data.gmk"]) if "gimmick_data.gmk" in controls else []
    lighting = {}
    for name, key, parser in (("light_data.lgt", "light", sifac_stage_lighting.parse_stage_light_data),
                              ("laser_data.lsb", "laser", sifac_stage_lighting.parse_stage_laser_data)):
        if name in controls:
            try:
                lighting[key] = parser(controls[name])
            except ValueError as error:
                pending.append(str(error))
    return controls, cues, lighting


def load_native(path, *, expected_sha256=None, skinned_draws=False, bc7_reserved="pillow"):
    """Read the original PAC into a rigid Unity hierarchy and source take data.

    ``skinned_draws`` (default off = the previous behaviour): also read the authored MTXP palettes and return
    draws bound to several joints with weights per vertex summing to 1 as ``skinnedDraws``
    (``sifac_native_stage.build_hierarchy``, A1), fitted to four bones per vertex; each port reduction is
    listed in ``skinWeightReductions`` and in ``notes``.

    ``bc7_reserved`` (default ``"pillow"`` = the previous behaviour; A12b): the reserved-mode BC7 block rule of the
    returned ``cubeTextures`` (``sifac_stage_cube``: ``"zero"`` decodes such blocks to RGBA (0, 0, 0, 0)).

    ``unboundTextures``: the named program textures with no file (``UNBOUND_TEXTURE_RULE``), each {"material",
    "shader", "slot", "texture", "confidence", "reason"}; their material keeps them in ``unboundTextures`` and loses
    the matching specular / environment bindings. ``environmentPlans``: name -> the material's ``environment``
    (``_environment_plan``, ``ENVIRONMENT_RULE``). Only BTX cubes (header byte 0x17 == 1) are decoded into
    ``cubeTextures``; a 2D environment texture is described by its plan instead.
    """
    from . import sifac_native_stage, sifac_stage_cube

    raw, digest = _read_pac(path, expected_sha256)
    native, bmarc, btx, png = decoder_modules()
    try:
        packs = _arc(raw, native)
        notes = []
        _, cues, lighting = _stage_controls(packs, native, notes)
        material_colors = {}
        palettes = {} if skinned_draws else None
        model = _stage_model(packs, native, bmarc, material_colors=material_colors, notes=notes,
                             **({"bind_palettes": palettes} if skinned_draws else {}))
        files = _texture_files(packs, native)
        embedded = {_texture_name(name): texture for name, texture in model.embedded_textures.items()}
        unbound = _unbind_missing_textures(material_colors, files, embedded)
        unbound_keys = {_texture_name(row["texture"]) for row in unbound}
        spotlight_slots = ("spotlight",) if "spotlight" in files and any(cue["kind"] == 3 for cue in cues) else ()
        specular_slots = {material.specular_tex for material in model.materials
                          if material.specular_tex and _texture_name(material.specular_tex) not in unbound_keys}
        specular_slots.update(binding["texture"] for material in material_colors.values()
                              for binding in material.get("specularMapByShader", []))
        images, _, texture_notes = _stage_textures(files, model, btx, png, specular_slots=specular_slots,
                                                  effect_slots=spotlight_slots, unbound=unbound_keys)
        notes[:0] = texture_notes
        if unbound:
            notes.append("Named program textures not in the stage PAC stay unbound (confidence medium: "
                         "stage_common.pac not checked): " + ", ".join(
                             f"{row['material']} {row['slot']} {row['texture']}" for row in unbound))
        environment = {}
        for name, source in sorted(material_colors.items()):
            plan = _environment_plan(source, files, embedded, btx, png)
            if plan is not None:
                source["environment"] = environment[name] = plan
        ledgered = [f"{name} ({plan['action']}: {plan['reason']})" for name, plan in environment.items()
                    if plan["exact"] is False]
        if ledgered:
            notes.append("Environment terms not realized exactly: " + "; ".join(ledgered))
        repeated = [f"{name} (MATE " + ", ".join(str(row["mate"]) for row in source["repeatedName"]["programLessRecords"])
                    + ")" for name, source in sorted(material_colors.items()) if "repeatedName" in source]
        if repeated:
            notes.append("Repeated MATE names: the first record owns the name, its MAD settings and takes; the later "
                         "records draw with the program-less lit builtin shader, which is not decoded: "
                         + ", ".join(repeated))
        specular = {_texture_name(name): images[name] for name in sorted(specular_slots) if name in images}
        cubes = {}
        for name in sorted({_texture_name(material.env_tex) for material in model.materials if material.env_tex and (
                material.name not in material_colors or "environmentTexture" in material_colors[material.name])}):
            if name in files and _texture_kind(name, files, {}) == "cube":
                try:
                    cubes[name] = sifac_stage_cube.decode_btx_cube(
                        files[name], expected_name=name,
                        **({"bc7_reserved": bc7_reserved} if bc7_reserved != "pillow" else {}))
                except ValueError as error:
                    notes.append(str(error))
        spotlight_clips = {cue["clip"] for cue in cues if cue["kind"] == 3 and cue["clip"]}
        motions, material_takes, spotlight_rotations = _stage_motions(
            _motion_files(packs, native), native, bmarc, spotlight_clips=spotlight_clips)
        stage = sifac_native_stage.build_hierarchy(
            model, images, **({"skinned_draws": True, "bind_palettes": palettes} if skinned_draws else {}))
        notes.extend(map(sifac_native_stage.reduction_note, stage.get("skinWeightReductions", ())))
        node_names = [bone.name for bone in model.bones]
        spotlights = [{"sourceOrdinal": index, "id": cue["id"],
                       "bindings": sifac_stage_special_controls.spotlight_bindings(cue, node_names, material_colors)}
                      for index, cue in enumerate(cues) if cue["kind"] == 3]
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC stage PAC contains invalid or truncated data.") from error
    except btx.bcn.UnsupportedTextureFormat as error:
        raise ValueError(str(error)) from error
    return {**stage, "sha256": digest, "motionTakes": motions, "materialTakes": material_takes,
            "motionTakeChannels": sifac_native_stage.motion_take_channels(motions), "sourceCues": cues, "sourceLighting": lighting, "sourceMaterialEmission": material_colors,
            "cubeTextures": cubes, "specularTextures": specular, "unboundTextures": unbound,
            "environmentPlans": environment,
            "sourceSpotlights": spotlights, "sourceSpotlightRotations": spotlight_rotations,
            "spotlightTexture": images.get("spotlight") if spotlight_slots else None,
            "notes": notes}


def load_preview(path, *, expected_sha256=None):
    raw, digest = _read_pac(path, expected_sha256)
    native, bmarc, btx, png = decoder_modules()
    try:
        packs = _arc(raw, native)
        model = _stage_model(packs, native, bmarc)
        images, texture_count, pending = _stage_textures(_texture_files(packs, native), model, btx, png)
        motions = _motion_files(packs, native)
        clips, material_takes, _ = _stage_motions(motions, native, bmarc)
        payload = sifac_stage_geometry.build_preview(model, images, clips, stage_basis=True)
        controls, cues, lighting = _stage_controls(packs, native, pending)
        pending.extend(_CONTROL_NOTES[suffix] for suffix in _CONTROL_NOTES
                       if any(name.endswith(suffix) for name in controls))
    except (IndexError, KeyError, struct.error, lzma.LZMAError, zlib.error) as error:
        raise ValueError("The SIFAC stage PAC contains invalid or truncated data.") from error
    except btx.bcn.UnsupportedTextureFormat as error:
        raise ValueError(str(error)) from error
    json_length = struct.unpack_from("<I", payload, 12)[0]
    document = json.loads(payload[20:20 + json_length])
    animations = document.get("animations", [])
    durations = {take["name"]: max(document["accessors"][sampler["input"]]["max"][0] for sampler in take["samplers"])
                 for take in animations}
    if len(durations) != len(animations):
        raise ValueError("The SIFAC stage contains duplicate animation names.")
    material_names = {material.name for material in model.materials}
    material_tracks = [track for clip in material_takes for track in clip["tracks"]]
    material_channels = [channel for track in material_tracks for channel in track["channels"]]
    playable_channels = 0
    for take in material_takes:
        bound = [channel for track in take["tracks"] if track["material"] in material_names for channel in track["channels"]
                 if channel["code"] in _MATERIAL_CHANNELS and channel["frames"]
                 and all(not (word & 255) or (word & 255) == 2 for _, word in channel.get("frameExtras", [])[:-1])]
        if bound:
            playable_channels += len(bound)
            durations[take["name"]] = max(durations.get(take["name"], 0), take["endFrame"] / take["fps"])
    takes = [{"name": name, "duration": duration} for name, duration in durations.items() if duration > 0]
    if len(takes) < len(motions):
        pending.append(f"{len(motions) - len(takes)} SIFAC motion files have no playable preview channels.")
    if playable_channels < len(material_channels):
        pending.append("Some SIFAC material animation channels have no verified preview binding.")
    token = model_viewer.cache_preview(payload)
    return {"glb": f"/api/viewer/model/{token}.glb", "takeOptions": takes,
            "stageSource": {"kind": "sifac-pac", "path": str(path), "sha256": digest},
            "sourceCoverage": {"modelDraws": len(document["meshes"]), "textures": texture_count,
                               "previewTextures": len(document.get("images", [])),
                               "motionFiles": len(motions), "motionClips": len(takes),
                               "materialClips": len(material_takes), "materialTracks": len(material_tracks),
                               "matchedMaterialTracks": sum(track["material"] in material_names for track in material_tracks),
                               "materialChannels": len(material_channels),
                               "previewMaterialChannels": playable_channels,
                               "materialKeys": sum(len(channel["frames"]) for channel in material_channels),
                               "lightPresets": len(lighting.get("light", {}).get("records", ())),
                               "laserPresets": len(lighting.get("laser", {}).get("records", ())),
                               "pending": pending},
            "sourceCues": cues,
            "sourceLighting": lighting,
            "sourceMaterialTakes": material_takes,
            **({"animationDuration": takes[0]["duration"]} if takes else {})}
