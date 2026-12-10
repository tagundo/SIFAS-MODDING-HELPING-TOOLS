"""Read and schedule the source color inputs used by PS4 SIFAC stage materials."""

from math import isfinite
from struct import Struct, unpack_from

from .sifac_stage_lighting import _sections


_CHUNK = Struct("<4sII")
_FLOAT = Struct("<f")
_RGBA = Struct("<4f")
_IMAGE_COLOR_PALETTE = "s_imageColorEmission"
_SHADER_COLORS = {"gEmissionColor": "gEmissionByShader", "gEnvironmentColor": "gEnvironmentByShader"}
_SPECULAR_PARAM = "vSpecularParamFs"
_SPECULAR_MAP = "tSpecularMap"
_MAX_MATERIALS = 4096
_MAX_NAME_BYTES = 256
_MAX_MODEL_BYTES = 128 * 1024 * 1024
_MAX_MAD_BYTES = 8 * 1024 * 1024


def _name(data, offset):
    end = data.find(b"\0", offset, offset + _MAX_NAME_BYTES)
    if not 0 < offset < end:
        raise ValueError("Invalid SIFAC material name reference.")
    return data[offset:end].decode("utf-8")


def _float32(value):
    return _FLOAT.unpack(_FLOAT.pack(value))[0]


def _read_bml_materials(data):
    if not 28 <= len(data) <= _MAX_MODEL_BYTES or data[:8] != b"BML\0\x10\0\0\0":
        raise ValueError("Invalid SIFAC stage BML material source.")
    materials = {}
    offset = 28
    while offset + _CHUNK.size <= len(data):
        tag, size, _ = _CHUNK.unpack_from(data, offset)
        start = offset + _CHUNK.size
        end = start + size
        if end > len(data):
            raise ValueError("Invalid SIFAC stage BML chunk length.")
        if tag == b"MATE":
            if size < 28 or len(materials) >= _MAX_MATERIALS:
                raise ValueError("Invalid SIFAC stage BML material record.")
            name = _name(data, unpack_from("<Q", data, start)[0])
            if name in materials:
                raise ValueError("Duplicate SIFAC stage BML material name.")
            # The native MATE constructor converts +0x10 through its byte
            # color table. The draw binder uses the packed +0x18 separately.
            emission = list(data[start + 0x10:start + 0x14])
            modifier = list(data[start + 0x18:start + 0x1c])
            materials[name] = {"vEmissionRgba8": emission,
                               "vEmissionRgba": [_float32(channel / 255) for channel in emission],
                               "vModifierRgba8": modifier,
                               "vModifierRgba": [_float32(channel / 255) for channel in modifier]}
            if size >= 0x28:
                # The BML-backed vSpecularParam is separate from the MAD
                # pixel uniform vSpecularParamFs. The fourth byte is skipped.
                rgb = [_float32(channel / 255) for channel in data[start + 0x1c:start + 0x1f]]
                exponent, = _FLOAT.unpack_from(data, start + 0x24)
                if not isfinite(exponent):
                    raise ValueError("Invalid SIFAC BML material specular exponent.")
                materials[name]["bmlSpecular"] = {"rgb": rgb, "exponent": exponent}
            if size >= 0x38:
                uv = unpack_from("<4f", data, start + 0x28)
                if not all(map(isfinite, uv)):
                    raise ValueError("Invalid SIFAC stage material UV transform.")
                materials[name].update(uvOffset=list(uv[:2]), uvScale=list(uv[2:]))
        offset = (end + 3) & ~3
    return materials


def _read_mad_materials(data):
    if not 60 <= len(data) <= _MAX_MAD_BYTES or data[:8] != b"mad\x00200\0":
        raise ValueError("Invalid SIFAC stage MAD material source.")
    material_count, = unpack_from("<H", data, 10)
    material_offset, = unpack_from("<I", data, 24)
    texture_count, shader_count, property_count = unpack_from("<HHH", data, 40)
    texture_offset, shader_offset, property_offset = unpack_from("<III", data, 48)
    for count, offset, width in ((material_count, material_offset, 0x60), (shader_count, shader_offset, 0x30),
                                 (property_count, property_offset, 0x20), (texture_count, texture_offset, 0x30)):
        if count and (offset < 60 or offset + count * width > len(data)):
            raise ValueError("Invalid SIFAC stage MAD table bounds.")
    if material_count > _MAX_MATERIALS:
        raise ValueError("Too many SIFAC stage MAD materials.")

    shaders = []
    for index in range(shader_count):
        row = shader_offset + index * 0x30
        shader_name = _name(data, unpack_from("<I", data, row + 4)[0])
        first, first_texture = unpack_from("<hh", data, row + 16)
        count, textures = unpack_from("<BB", data, row + 21)
        if count and (first < 0 or first + count > property_count):
            raise ValueError("Invalid SIFAC stage MAD shader property range.")
        if textures and (first_texture < 0 or first_texture + textures > texture_count):
            raise ValueError("Invalid SIFAC stage MAD shader texture range.")
        slots = {}
        for prop in range(first, first + count):
            record = property_offset + prop * 0x20
            name = _name(data, unpack_from("<I", data, record)[0])
            if name != _SPECULAR_PARAM and name not in _SHADER_COLORS:
                continue
            rgba = _RGBA.unpack_from(data, record + 16)
            if not all(map(isfinite, rgba)):
                raise ValueError("Invalid SIFAC stage MAD shader material uniform.")
            if name == _SPECULAR_PARAM:
                key, value = "madSpecularByShader", {"rgb": list(rgba[:3]), "exponent": rgba[3]}
            else:
                key, value = _SHADER_COLORS[name], {"rgba": list(rgba)}
            if key in slots:
                raise ValueError("Duplicate SIFAC stage MAD shader color uniform.")
            slots[key] = {"shader": shader_name, **value}
        for texture in range(first_texture, first_texture + textures):
            record = texture_offset + texture * 0x30
            filename_hash, filename, _, slot_name = unpack_from("<4I", data, record)
            if not filename_hash or _name(data, slot_name) != _SPECULAR_MAP:
                continue
            if "specularMapByShader" in slots:
                raise ValueError("Duplicate SIFAC stage MAD shader specular map.")
            slots["specularMapByShader"] = {"shader": shader_name, "texture": _name(data, filename)}
        shaders.append(slots)

    materials = {}
    for index in range(material_count):
        row = material_offset + index * 0x60
        name = _name(data, unpack_from("<I", data, row + 4)[0])
        first, count = unpack_from("<HB", data, row + 0x24)
        if (count and first + count > shader_count) or name in materials:
            raise ValueError("Invalid SIFAC stage MAD material shader range.")
        slots = {}
        for shader in shaders[first:first + count]:
            for key, entry in shader.items():
                slots.setdefault(key, []).append(entry)
        materials[name] = slots
    return materials


def read_mad_render_states(data: bytes) -> dict:
    """Return each MAD material row's stored render words and its shader program count.

    Rows are 0x60 bytes. +0x08 holds the flag word (w2) and +0x0c the render bits (w3). +0x1c (w7) is
    the draw descriptor; its byte 0 is reported as ``priority`` and byte 1 as ``blendPreset``, the
    row index of the renderer's blend table. +0x24/+0x26 is the shader program range; a material
    whose range is empty binds no program. The words are reported exactly as stored: the flag and
    render bits are not interpreted here.
    """
    if not 60 <= len(data) <= _MAX_MAD_BYTES or data[:8] != b"mad\x00200\0":
        raise ValueError("Invalid SIFAC stage MAD material source.")
    material_count, = unpack_from("<H", data, 10)
    material_offset, = unpack_from("<I", data, 24)
    shader_count, = unpack_from("<H", data, 42)
    if material_count > _MAX_MATERIALS:
        raise ValueError("Too many SIFAC stage MAD materials.")
    if material_count and (material_offset < 60 or material_offset + material_count * 0x60 > len(data)):
        raise ValueError("Invalid SIFAC stage MAD table bounds.")
    states = {}
    for index in range(material_count):
        row = material_offset + index * 0x60
        name = _name(data, unpack_from("<I", data, row + 4)[0])
        flags, render_bits, _, _, _, descriptor = unpack_from("<6I", data, row + 8)
        first, count = unpack_from("<HB", data, row + 0x24)
        if (count and first + count > shader_count) or name in states:
            raise ValueError("Invalid SIFAC stage MAD material shader range.")
        descriptor_bytes = list(descriptor.to_bytes(4, "little"))
        states[name] = {"index": index, "programs": count, "flags": flags, "renderBits": render_bits,
                        "descriptor": descriptor_bytes, "priority": descriptor_bytes[0],
                        "blendPreset": descriptor_bytes[1]}
    return states


def read_model_materials(bml_bytes: bytes, mad_bytes: bytes | None = None) -> dict:
    """Map exact BML material names to authored material inputs and shader slots."""
    materials = _read_bml_materials(bml_bytes)
    if mad_bytes is not None:
        for name, uniforms in _read_mad_materials(mad_bytes).items():
            if name in materials:
                materials[name].update(uniforms)
    return materials


def parse_image_color_palette(character_params_bytes: bytes) -> list[list[float]]:
    """Read the original common character-image emission palette in source order."""
    try:
        data = _sections(character_params_bytes, (_IMAGE_COLOR_PALETTE,))[_IMAGE_COLOR_PALETTE]
        if len(data) == 23 * _RGBA.size:
            colors = [list(rgba) for rgba in _RGBA.iter_unpack(data)]
            if all(isfinite(channel) for rgba in colors for channel in rgba):
                return colors
    except (KeyError, ValueError) as error:
        raise ValueError("Invalid SIFAC character image color palette.") from error
    raise ValueError("Invalid SIFAC character image color palette.")


def _palette_index(mode, scene_mode):
    if scene_mode in (1, 2):
        if 11 <= mode <= 19:
            return mode
        return mode + 1 if mode in (20, 21) else 0
    if scene_mode == 0:
        return mode - 10 if 11 <= mode <= 19 else 0
    return None if 11 <= mode <= 21 else 0


def _packed_component(channel):
    # The native float-to-byte conversion multiplies by 255/256 and
    # adds 32768 in float32 before extracting the low eight mantissa bits.
    scaled = _float32(max(0., min(1., channel)) * (255 / 256))
    return _FLOAT.pack(32768. + scaled)[0]


def _emission_takes(materials, takes):
    result = {}
    for take in takes:
        name = take["name"]
        if name in result:
            raise ValueError("Duplicate SIFAC stage material take.")
        bindings = {}
        for track in take["tracks"]:
            material = track["material"]
            if material not in materials:
                continue
            binding = bindings.setdefault(material, {"channels": [], "curves": [], "emissionRgb": []})
            for channel in track["channels"]:
                binding["channels"].append(channel["code"])
                if channel["frames"]:
                    if channel["code"] in (4, 5, 6, 9, 10):
                        binding["curves"].append(channel)
                    if channel["code"] == 10:
                        binding["emissionRgb"].append(channel)
        result[name] = {"fps": take["fps"], "endFrame": take["endFrame"], "bindings": bindings}
    return result


def compile_program(materials, material_takes, cue_tracks, *, palette=(), controller_palette=None, scene_mode=None):
    """Attach authored color curves and exact per-material GMK operations to score events.

    A controller-dependent palette stays unresolved until the caller supplies
    the source controller's two selectors. ANMT RGB preserves the current
    vertex-emission W. Palette multiplication, packed modifier replacement,
    and static shader uniforms remain separate source operations.
    """
    takes = _emission_takes(materials, material_takes)
    events = []
    for lane in cue_tracks:
        for event in lane["events"]:
            values = event["values"]
            name = values.get("animationTake")
            if name not in takes or event["duration"] <= 0:
                continue
            cue = event["stageSourceCue"]
            palette_mode = cue.get("materialPalette")
            if cue["kind"] != 1 or palette_mode is None:
                continue
            selector, mode = (palette_mode[key] for key in ("selectorMode", "applyMode"))
            bindings = takes[name]["bindings"]
            animated = [material for material, binding in bindings.items() if binding["emissionRgb"]]
            replace = [material for material, binding in bindings.items() if binding["channels"]] if mode in (1, 2) else []
            if not replace and not any(binding["curves"] for binding in bindings.values()):
                continue
            index = _palette_index(selector, scene_mode)
            controller_slot = None
            if selector == 1:
                controller_slot = 0 if cue["unknownIds"][0] == 0 else 1
                index = controller_palette[controller_slot] if controller_palette is not None else None
            if palette and index is not None and not 0 <= index < len(palette):
                index = 0  # The original getter falls back to entry zero.
            rgba = list(palette[index]) if palette and index is not None else None
            packed = [_packed_component(channel) for channel in rgba] if replace and rgba is not None else None
            events.append({"id": event["id"], "start": event["start"], "duration": event["duration"],
                           "take": name, "clipIn": values["clipIn"], "repeat": values["repeat"],
                           "sourceOrder": values.get("sourceCueOrder", [len(events), 0]),
                           "loopMode": cue["loopMode"],
                           "paletteSelectorMode": selector, "paletteApplyMode": mode,
                           "paletteControllerSlot": controller_slot, "paletteIndex": index, "paletteRgba": rgba,
                           "multiplyEmission": animated if mode in (0, 2) else [],
                           "replaceModifier": replace, "paletteModifierRgba8": packed})
    active = {event["take"] for event in events}
    return {"materials": materials, "takes": {name: take for name, take in takes.items() if name in active},
            "events": sorted(events, key=lambda event: (event["start"], event["sourceOrder"]))}
