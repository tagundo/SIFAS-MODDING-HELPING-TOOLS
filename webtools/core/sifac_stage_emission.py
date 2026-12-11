"""Read and schedule the source color inputs used by PS4 SIFAC stage materials."""

from math import isfinite
import re
from struct import Struct, unpack_from

from .sifac_stage_lighting import _sections


_CHUNK = Struct("<4sII")
_FLOAT = Struct("<f")
_RGBA = Struct("<4f")
_IMAGE_COLOR_PALETTE = "s_imageColorEmission"
_SHADER_COLORS = {"gEmissionColor": "gEmissionByShader", "gEnvironmentColor": "gEnvironmentByShader",
                  "gRimLightParameter": "gRimLightByShader"}
_SPECULAR_PARAM = "vSpecularParamFs"
_SPECULAR_MAP = "tSpecularMap"
_MAX_MATERIALS = 4096
_MAX_NAME_BYTES = 256
_MAX_MODEL_BYTES = 128 * 1024 * 1024
_MAX_MAD_BYTES = 8 * 1024 * 1024
_MAD_ONLY_NOTE = "This MAD material has no BML MATE record, so no stage draw uses it."
# MAD shader row byte +20 (sifac_shader_table.KIND): 0 vertex program, 2 fragment program.
_PROGRAM_KINDS = {0: "vertex", 2: "fragment"}
_PROGRAM_FAMILY = re.compile(r"(ll3model_nofog|ll3model|ll3monitor|fur_simple|water|sea)(?:-[0-9]+)?")

MODIFIER_OVERRIDE_FLAG = 0x200
MODIFIER_OVERRIDE_RULE = (
    "SIFAC MAD w2 0x200 (r21 M1-M3; eboot 4a4205fe model loader 0x45e900, MAD row loop 0x461a0f..0x462d24, its only "
    "0x200 test at 0x461dee/0x461df1): the row's four f32 at +0x3c, +0x40, +0x44, +0x48 are packed to RGBA8, R in the "
    "low byte, each byte x > 1.0 ? 0xff : low8(f32(f32(max(0, x) * 0.99609375) + 32768.0)) (0x461dfc..0x461ecd, the "
    "_packed_component formula), and stored at M+0x58 = vModifierColor, after the BML MATE +0x18 value the MATE fill "
    "wrote there (0x460ad2/0x460ad8; the order rests on static control flow: the MAD loop is entered only after the "
    "MATE fill and has no edge back to it). The path writes no blend, cull, depth, alpha-test, sort or list field "
    "(proven for the loader loop; later readers of the row word were not searched). Source data: every 0x200 row "
    "(st004, st005, st009, st019, st109) stores (1, 1, 1, 1), so only st009 'Brown' changes (MATE 94,43,15,255 -> "
    "255,255,255,255)")

REPEATED_MATE_RULE = (
    "SIFAC repeated BML MATE names (r21 M5-M7; st102-st104 light_bulb and move_head_01): every MATE record becomes its "
    "own engine material with its own draws, emission, modifier, UV and wrap (0x460772..0x460ace, no name merge; DRAW "
    "binds its MATE index, 0x46051d..0x460539). The MAD row search (0x461b00..0x461b2a), the ANMT take binding "
    "(0x46fec0..0x46ff12) and the name lookup 0x464420 stop at the FIRST record with the name, so the first record "
    "owns the name, the MAD settings (programs, textures, properties, render state) and the takes. A later record "
    "keeps the material constructor defaults (0x4607f2..0x460a08): no program (builtin path 0x46cd45), render flags = "
    "the model default (0x1a, fog from the MAD header block), blend preset 1 (off), alpha test off, priority 0x80, "
    "list 1, no MAD textures or properties. With the lighting flag of the model default set, that builtin is the lit "
    "program-less shader, which is not decoded. Not traced: the BML path taken when model flag 0x10 is set "
    "(0x46077b -> 0x45fdd0)")
PROGRAM_LESS_RECORD_REASON = ("a later record of a repeated MATE name has no program: it draws with the engine's "
                              "program-less lit builtin shader (default lit shader), which is not decoded")


def _name(data, offset):
    end = data.find(b"\0", offset, offset + _MAX_NAME_BYTES)
    if not 0 < offset < end:
        raise ValueError("Invalid SIFAC material name reference.")
    return data[offset:end].decode("utf-8")


def _float32(value):
    return _FLOAT.unpack(_FLOAT.pack(value))[0]


def _read_bml_record(data, start, size):
    # The native MATE constructor converts +0x10 through its byte
    # color table. The draw binder uses the packed +0x18 separately.
    emission = list(data[start + 0x10:start + 0x14])
    modifier = list(data[start + 0x18:start + 0x1c])
    material = {"vEmissionRgba8": emission,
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
        material["bmlSpecular"] = {"rgb": rgb, "exponent": exponent}
    if size >= 0x38:
        uv = unpack_from("<4f", data, start + 0x28)
        if not all(map(isfinite, uv)):
            raise ValueError("Invalid SIFAC stage material UV transform.")
        material.update(uvOffset=list(uv[:2]), uvScale=list(uv[2:]))
    return material


def _mate_identity(data, start, end):
    # Everything after the name, with the texture string resolved instead of its pool offset.
    # Stage MATE records may name an empty texture string.
    texture, = unpack_from("<Q", data, start + 8)
    stop = data.find(b"\0", texture, texture + _MAX_NAME_BYTES) if texture else 0
    if texture and stop < 0:
        raise ValueError("Invalid SIFAC material name reference.")
    return data[texture:stop], data[start + 0x10:end]


def _override_modifier(record, rgba):
    # MODIFIER_OVERRIDE_RULE: the MAD row replaces the MATE +0x18 bytes the record was read with.
    packed = [_packed_component(channel) for channel in rgba]
    record["madModifierOverride"] = {"rgba": list(rgba), "bmlRgba8": record["vModifierRgba8"]}
    record["vModifierRgba8"] = packed
    record["vModifierRgba"] = [_float32(channel / 255) for channel in packed]


def _read_bml_materials(data, modifier_overrides=None):
    """Read the BML MATE records by name.

    DRAW records name their MATE by index (+0x08). A name held by several MATE records lists them in source order:
    identical records (texture and every byte after it) keep one set of values and ``bmlRecords`` [{"mate", "draws"}];
    differing records keep only the values they share and ``bmlVariants`` [{"mate", "draws", values...}]. ``mate``
    is the MATE index and ``draws`` the indices of the DRAW records that use it. Such a name also gets
    ``repeatedName`` (``REPEATED_MATE_RULE``): {"owner": the first record {"mate", "draws"}, "programLessRecords":
    the later records, each {"mate", "draws", "reason"}}.

    ``modifier_overrides`` ({name: four f32}, MAD rows with w2 0x200): the first record of the name takes the packed
    override as its modifier (``MODIFIER_OVERRIDE_RULE``) and keeps the MATE bytes in ``madModifierOverride``.
    """
    if not 28 <= len(data) <= _MAX_MODEL_BYTES or data[:8] != b"BML\0\x10\0\0\0":
        raise ValueError("Invalid SIFAC stage BML material source.")
    records, draws, count = {}, [], 0
    offset = 28
    while offset + _CHUNK.size <= len(data):
        tag, size, _ = _CHUNK.unpack_from(data, offset)
        start = offset + _CHUNK.size
        end = start + size
        if end > len(data):
            raise ValueError("Invalid SIFAC stage BML chunk length.")
        if tag == b"MATE":
            if size < 28 or count >= _MAX_MATERIALS:
                raise ValueError("Invalid SIFAC stage BML material record.")
            name = _name(data, unpack_from("<Q", data, start)[0])
            records.setdefault(name, []).append((count, start, end, _read_bml_record(data, start, size)))
            count += 1
        elif tag == b"DRAW":
            # A short record keeps its place so later DRAW indices stay exact.
            draws.append(unpack_from("<I", data, start + 8)[0] if size >= 12 else None)
        offset = (end + 3) & ~3
    for name, rgba in (modifier_overrides or {}).items():
        if name in records:
            _override_modifier(records[name][0][3], rgba)  # Only the first record gets the MAD row.
    materials = {}
    for name, rows in records.items():
        if len(rows) == 1:
            materials[name] = rows[0][3]
            continue
        uses = [{"mate": index, "draws": [draw for draw, mate in enumerate(draws) if mate == index]}
                for index, *_ in rows]
        repeated = {"owner": dict(uses[0]),
                    "programLessRecords": [{**use, "reason": PROGRAM_LESS_RECORD_REASON} for use in uses[1:]]}
        if (len({_mate_identity(data, start, end) for _, start, end, _ in rows}) == 1
                and all(row[3] == rows[0][3] for row in rows)):
            materials[name] = {**rows[0][3], "bmlRecords": uses, "repeatedName": repeated}
            continue
        first, *others = (row[3] for row in rows)
        shared = {key: value for key, value in first.items() if all(other.get(key) == value for other in others)}
        materials[name] = {**shared, "bmlVariants": [{**use, **row[3]} for use, row in zip(uses, rows)],
                           "repeatedName": repeated}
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
        kind, count, textures = unpack_from("<BBB", data, row + 20)
        if count and (first < 0 or first + count > property_count):
            raise ValueError("Invalid SIFAC stage MAD shader property range.")
        if textures and (first_texture < 0 or first_texture + textures > texture_count):
            raise ValueError("Invalid SIFAC stage MAD shader texture range.")
        slots = {"madPrograms": {"shader": shader_name, "kind": _PROGRAM_KINDS.get(kind, kind)}}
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
        named = []
        for texture in range(first_texture, first_texture + textures):
            record = texture_offset + texture * 0x30
            filename_hash, filename, _, slot_name = unpack_from("<4I", data, record)
            if not filename_hash:
                continue  # A row without a file name binds nothing (eboot 0x46262f).
            slot = _name(data, slot_name)
            named.append({"shader": shader_name, "slot": slot, "texture": _name(data, filename)})
            if slot != _SPECULAR_MAP:
                continue
            if "specularMapByShader" in slots:
                raise ValueError("Duplicate SIFAC stage MAD shader specular map.")
            slots["specularMapByShader"] = {"shader": shader_name, "texture": _name(data, filename)}
        shaders.append((slots, named))

    materials = {}
    for index in range(material_count):
        row = material_offset + index * 0x60
        name = _name(data, unpack_from("<I", data, row + 4)[0])
        first, count = unpack_from("<HB", data, row + 0x24)
        if (count and first + count > shader_count) or name in materials:
            raise ValueError("Invalid SIFAC stage MAD material shader range.")
        slots = {}
        for shader, named in shaders[first:first + count]:
            for key, entry in shader.items():
                slots.setdefault(key, []).append(entry)
            if named:
                slots.setdefault("madTextures", []).extend(named)
        materials[name] = slots
    return materials


def read_mad_programs(data: bytes) -> dict:
    """Return each MAD material's bound programs in row order: name -> [{"shader", "kind"}] ("vertex"/"fragment",
    or the stored byte when it is neither); [] for a program-less row."""
    return {name: slots.get("madPrograms", []) for name, slots in _read_mad_materials(data).items()}


def program_family(program):
    """The program family of a MAD program name (ll3model, ll3model_nofog, ll3monitor, fur_simple, water, sea), or
    None for a name outside these families."""
    match = _PROGRAM_FAMILY.fullmatch(program or "")
    return match.group(1) if match else None


def default_render_state(header_mask: int, header_value: int) -> dict:
    """The render words of a material that no MAD row reaches (a later record of a repeated MATE name), in the
    ``read_mad_render_states`` shape: the material constructor defaults (eboot 0x4607f2..0x460a08: no program, w2 / w3
    / w4 = 0, blend preset byte 1, alpha-test bytes compare 6 / reference 127, priority 0x80, group 0) with the
    model's MAD header flag block. ``index`` is None: no MAD row."""
    return {"index": None, "programs": 0, "flags": 0, "renderBits": 0, "renderValues": 0, "group": 0,
            "descriptor": [_DEFAULT_PRIORITY, 1, 127, 6], "priority": _DEFAULT_PRIORITY, "blendPreset": 1,
            "headerFlagMask": header_mask, "headerFlagValue": header_value}


def read_mad_header_flags(data: bytes) -> tuple:
    """Return the (mask, value) words of the MAD header flag block, exactly as stored.

    The header u32 +0x10 is the block offset from the MAD start; the block holds the mask at +4 and the value at +8
    (eboot 0x461534..0x461546, read at 0x461610 and 0x4633dc..0x463435). Offset 0 means no block: the loader skips
    it (0x46153f cmove, 0x46160a), so (0, 0) is returned.
    """
    if not 60 <= len(data) <= _MAX_MAD_BYTES or data[:8] != b"mad\x00200\0":
        raise ValueError("Invalid SIFAC stage MAD material source.")
    block, = unpack_from("<I", data, 0x10)
    if not block:
        return 0, 0
    if block < 60 or block + 12 > len(data):
        raise ValueError("Invalid SIFAC stage MAD header flag block.")
    return unpack_from("<II", data, block + 4)


def read_mad_render_states(data: bytes) -> dict:
    """Return each MAD material row's stored render words and its shader program count.

    Rows are 0x60 bytes. +0x08 holds the flag word (w2), +0x0c the render-bit mask (w3) and +0x10 the
    render-bit values (w4, ``renderValues``). +0x1c (w7) is the draw descriptor; its byte 0 is reported
    as ``priority`` and byte 1 as ``blendPreset`` exactly as stored (``decode_mad_render_state`` applies
    the w2 gates). +0x24/+0x26 is the shader program range; a material whose range is empty binds no
    program. +0x28 is the draw-group byte (``group``). The words are reported exactly as stored: the
    flag and render bits are not interpreted here.

    Every row also carries the model-wide MAD header flag block (``read_mad_header_flags``) as
    ``headerFlagMask`` / ``headerFlagValue``: it sets the model default that a row without its own bit keeps
    (``decode_mad_render_state``).
    """
    header_mask, header_value = read_mad_header_flags(data)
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
        flags, render_bits, render_values, _, _, descriptor = unpack_from("<6I", data, row + 8)
        first, count = unpack_from("<HB", data, row + 0x24)
        if (count and first + count > shader_count) or name in states:
            raise ValueError("Invalid SIFAC stage MAD material shader range.")
        descriptor_bytes = list(descriptor.to_bytes(4, "little"))
        states[name] = {"index": index, "programs": count, "flags": flags, "renderBits": render_bits,
                        "renderValues": render_values, "group": data[row + 0x28],
                        "descriptor": descriptor_bytes, "priority": descriptor_bytes[0],
                        "blendPreset": descriptor_bytes[1], "headerFlagMask": header_mask,
                        "headerFlagValue": header_value}
        if flags & MODIFIER_OVERRIDE_FLAG:
            override = list(_RGBA.unpack_from(data, row + 0x3c))
            if any(channel != channel for channel in override):
                # The engine packs NaN to 0x00 where _packed_component gives 0xff; no source row holds one.
                raise ValueError("A SIFAC stage MAD modifier override is NaN.")
            states[name]["modifierOverride"] = override
    return states


# Fixed-function render state of a MAD material row, as the PS4 renderer applies it (eboot.bin sha256
# 4a4205fe...3c92; the anchors below are its virtual addresses, recorded in the R18 D1 DECISIONS sections 1 and 5).
# Blend table at 0x92d180 (reader 0x47b140): (colour combine, source, destination, alpha combine, source,
# destination, blending enabled), in the GCN CB_BLEND encodings named by MAD_BLEND_COMBINE/MAD_BLEND_FACTOR.
# Row 1 disables blending (0x3e8f90: ENABLE = preset != 1).
MAD_BLEND_PRESETS = (
    (0, 4, 5, 0, 7, 1, True),
    (0, 1, 0, 0, 1, 0, False),
    (0, 4, 1, 0, 7, 1, True),
    (4, 4, 1, 0, 7, 1, True),
    (0, 8, 0, 0, 7, 1, True),
    (0, 1, 4, 0, 7, 1, True),
    (4, 1, 4, 0, 7, 1, True),
    (0, 1, 1, 0, 7, 1, True),
    (4, 1, 1, 0, 7, 1, True),
    (0, 4, 5, 0, 7, 1, True),
    (0, 1, 1, 0, 1, 1, True),
    (0, 9, 1, 0, 7, 1, True),
    (0, 1, 5, 0, 7, 1, True),
    (0, 1, 0, 0, 7, 1, True),
)
MAD_BLEND_COMBINE = {0: "add", 1: "subtract", 2: "min", 3: "max", 4: "reverseSubtract"}
MAD_BLEND_FACTOR = {0: "zero", 1: "one", 2: "srcColor", 3: "oneMinusSrcColor", 4: "srcAlpha",
                    5: "oneMinusSrcAlpha", 6: "dstAlpha", 7: "oneMinusDstAlpha", 8: "dstColor",
                    9: "oneMinusDstColor"}
# Alpha-test function codes of the builtin fragment program (fsh key 0x100): keep the fragment when
# int(saturate(alpha) * 255.5) <compare> reference.
MAD_ALPHA_TEST_COMPARE = ("never", "always", "equal", "notEqual", "less", "lessEqual", "greater", "greaterEqual")
# Render flag word: model default 0x1a (0x45d48c, mask 0 at 0x45d55d; the node default is the same with mask 0).
_DEFAULT_RENDER_FLAGS = 0x1a
# MAD header flag block bit 0x40 -> model default bit 0x04 (fog) = value & 0x40 (0x4616ad -> 0x46341d..0x463435).
_HEADER_FOG = 0x40


def model_render_flags(header_mask: int, header_value: int) -> int:
    """The model default render flags (model+0x740) of a stage MAD: 0x1a, with fog (0x04) set from the header flag
    block when its mask has 0x40 (then fog = value & 0x40). Only the eboot sandbox code writes model+0x740 again
    (0x464950), so a stage model keeps this value; a row without its own w3 bit uses it (0x46c220..0x46c25f)."""
    flags = _DEFAULT_RENDER_FLAGS
    if header_mask & _HEADER_FOG:
        flags = flags | 0x04 if header_value & _HEADER_FOG else flags & ~0x04
    return flags
# w3/w4 bit -> render flag (0x461ca9, 0x461cdc, 0x461d0f, 0x461bce, 0x461c02).
_RENDER_BITS = ((0x01, 0x04), (0x02, 0x08), (0x04, 0x10), (0x08, 0x20), (0x10, 0x02))
# 0x200 sets no render state: it selects the MAD modifier override (MODIFIER_OVERRIDE_RULE, read_model_materials).
_DECODED_FLAGS = 0x01 | 0x02 | 0x04 | 0x08 | 0x20 | MODIFIER_OVERRIDE_FLAG
_DEFAULT_PRIORITY = 0x80


def decode_mad_render_state(state: dict) -> dict:
    """Decode a ``read_mad_render_states`` row into the renderer's fixed-function state.

    - Render flags F = (D & ~mask) | (value & mask), mask/value from the w3/w4 bits (merge 0x46c22c):
      0x04 fog, 0x08 depth test (ZFUNC LEQUAL, 0x46cad2), 0x10 depth write, 0x02 lighting. D is the model
      default ``model_render_flags``: 0x1a, with fog on when the MAD header flag block has mask and value 0x40
      (st004, st005, st007, st018, st102, st103, st104, st107, st112). ``headerFlagMask`` / ``headerFlagValue``
      are required: a state without them is refused, since its fog default is unknown.
    - Blend preset = w7 byte 1 only when w2 & 0x02 (0x461d59); otherwise row 1 (blending off, 0x460827).
      ``blend`` is None for a preset outside the 14-row table.
    - Alpha test enabled = (w4 >> 3) & 1 when w3 & 0x08 (0x461c3b); compare/reference = w7 bytes 3/2 when
      w2 & 0x0c, else 6 (greater) / 127 (0x461d36). The test also enables alpha-to-mask (0x46ca3b).
    - Draw list = the group byte (+0x28) when w2 & 0x01 and it is 2 or 3, else list 1 (0x461b49..0x461b7b).
    - Sort priority = w7 byte 0 when w2 & 0x20, else 0x80 (0x461c1c, 0x4608af). The list-1 sort key is
      (priority << 8) | node byte, ascending and stable (0x4ec02c).
    - Shadow receive = !(w4 & 0x40) when w3 & 0x40, else None (not set by the row; 0x461dc8).
    - w2 0x200 sets none of these: it only replaces the material modifier colour with the row's four floats
      (``MODIFIER_OVERRIDE_RULE``; ``read_model_materials`` applies it), so it is decoded here with no effect.
    ``undecodedFlags`` lists the w2 bits these rules do not cover (for example 0x400).
    """
    flags, bits, values = state["flags"], state["renderBits"], state["renderValues"]
    priority, preset, reference, compare = state["descriptor"]
    if "headerFlagMask" not in state or "headerFlagValue" not in state:
        raise ValueError("The SIFAC MAD render state lacks the MAD header flag block (read it with "
                         "read_mad_render_states): its fog default is unknown.")
    default = model_render_flags(state["headerFlagMask"], state["headerFlagValue"])
    mask = value = 0
    for word_bit, flag in _RENDER_BITS:
        if bits & word_bit:
            mask |= flag
            if values & word_bit:
                value |= flag
    if flags & 0x02:
        mask |= 0x40
        if preset != 1:
            value |= 0x40
    else:
        preset = 1
    render = (default & ~mask) | (value & mask)
    row = MAD_BLEND_PRESETS[preset] if preset < len(MAD_BLEND_PRESETS) else None
    blend = None if row is None else {
        "enabled": row[6],
        "colour": [MAD_BLEND_COMBINE[row[0]], MAD_BLEND_FACTOR[row[1]], MAD_BLEND_FACTOR[row[2]]],
        "alpha": [MAD_BLEND_COMBINE[row[3]], MAD_BLEND_FACTOR[row[4]], MAD_BLEND_FACTOR[row[5]]]}
    test = bool(values & 0x08) if bits & 0x08 else False
    if not flags & 0x0c:
        compare, reference = 6, 127
    group = state["group"]
    return {"list": group if flags & 0x01 and group in (2, 3) else 1, "programLess": not state["programs"],
            "blendPreset": preset, "blend": blend, "renderFlags": render, "fog": bool(render & 0x04),
            "lit": bool(render & 0x02), "depthTest": bool(render & 0x08), "depthWrite": bool(render & 0x10),
            "alphaTest": {"enabled": test, "compare": compare, "reference": reference}, "alphaToMask": test,
            "priority": priority if flags & 0x20 else _DEFAULT_PRIORITY,
            "shadowReceive": None if not bits & 0x40 else not values & 0x40,
            "undecodedFlags": flags & ~_DECODED_FLAGS}


def read_model_materials(bml_bytes: bytes, mad_bytes: bytes | None = None) -> dict:
    """Map exact BML material names to authored material inputs and shader slots.

    Duplicate BML names are kept as ``_read_bml_materials`` describes. A MAD material with no BML MATE record of
    its name keeps its shader slots with ``bmlRecords`` [] and a ``note``: no DRAW record can use it.

    The MAD slots of a name: ``madPrograms`` [{"shader", "kind"}] (absent for a program-less row), the colour rows
    ``gEmissionByShader`` / ``gEnvironmentByShader`` / ``gRimLightByShader`` [{"shader", "rgba"}],
    ``madSpecularByShader``, ``specularMapByShader`` and ``madTextures`` (every named texture row, [{"shader", "slot",
    "texture"}]); a slot without rows is absent. They belong to the first record of a repeated name only
    (``REPEATED_MATE_RULE``): each of its ``repeatedName`` ``programLessRecords`` also gets ``renderState``
    (``default_render_state``, decode it with ``decode_mad_render_state``).

    A MAD row with w2 0x200 replaces the modifier of the first record of its name (``MODIFIER_OVERRIDE_RULE``):
    ``vModifierRgba8`` / ``vModifierRgba`` are the packed override and ``madModifierOverride`` keeps {"rgba" (the
    row floats), "bmlRgba8" (the MATE +0x18 bytes it replaced)}.
    """
    overrides = {}
    if mad_bytes is not None:
        overrides = {name: state["modifierOverride"] for name, state in read_mad_render_states(mad_bytes).items()
                     if "modifierOverride" in state}
    materials = _read_bml_materials(bml_bytes, overrides)
    if mad_bytes is not None:
        default = default_render_state(*read_mad_header_flags(mad_bytes))
        for material in materials.values():
            for record in material.get("repeatedName", {}).get("programLessRecords", ()):
                record["renderState"] = dict(default)
        for name, uniforms in _read_mad_materials(mad_bytes).items():
            if name in materials:
                materials[name].update(uniforms)
            else:
                materials[name] = {**uniforms, "bmlRecords": [], "note": _MAD_ONLY_NOTE}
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
            source = materials.get(material)
            if source is None or source.get("bmlRecords") == []:
                continue  # Unknown and MAD-only names have no stage draw.
            binding = bindings.setdefault(material, {"channels": [], "curves": [], "emissionRgb": []})
            if "repeatedName" in source:
                # The ANMT match loop binds the first record only (REPEATED_MATE_RULE): only its draws animate.
                binding["ownerRecord"] = dict(source["repeatedName"]["owner"])
            for channel in track["channels"]:
                binding["channels"].append(channel["code"])
                if channel["frames"]:
                    if channel["code"] in (4, 5, 6, 9, 10):
                        binding["curves"].append(channel)
                    if channel["code"] == 10:
                        binding["emissionRgb"].append(channel)
        result[name] = {"fps": take["fps"], "endFrame": take["endFrame"], "bindings": bindings}
    return result


# compile_cues source lane rule values (loop0="clip_end" / loop2="finish_cycle_hold"), the engine take rate
# (rate="engine_double": speed) and the take advance and freeze (take_advance="engine": takeAdvance, freezeStart,
# freezeClipIn), passed through unchanged.
_SOURCE_LANE_VALUES = ("laneEnd", "loop2", "windowStop", "windowMilliseconds", "fadeOutFrames", "cycleFinish",
                       "speed", "takeAdvance", "freezeStart", "freezeClipIn")


def compile_program(materials, material_takes, cue_tracks, *, palette=(), controller_palette=None, scene_mode=None):
    """Attach authored color curves and exact per-material GMK operations to score events.

    A controller-dependent palette stays unresolved until the caller supplies
    the source controller's two selectors. ANMT RGB preserves the current
    vertex-emission W. Palette multiplication, packed modifier replacement,
    and static shader uniforms remain separate source operations.

    An event of a kind-3/4 record whose take has emission bindings and that comes from
    ``compile_cues(rate="engine_double")`` (it carries ``speed`` or ``kind3Clip``) is refused: PS4 animates those
    materials (a kind-3 ANMT clip time is the cue fade value), and this program compiles kind-1 records only.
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
            if cue["kind"] != 1 and ("kind3Clip" in values or "speed" in values):
                # compile_cues(rate="engine_double") gives kind-3/4 records takes; an ANMT block in them animates
                # materials on PS4, which this program does not compile, so it refuses instead of dropping them.
                raise ValueError(f"Stage take '{name}' animates materials from a kind-{cue['kind']} gimmick at the "
                                 "engine take rate, which the material program does not compile.")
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
                           "replaceModifier": replace, "paletteModifierRgba8": packed,
                           **{key: values[key] for key in _SOURCE_LANE_VALUES if key in values}})
    active = {event["take"] for event in events}
    return {"materials": materials, "takes": {name: take for name, take in takes.items() if name in active},
            "events": sorted(events, key=lambda event: (event["start"], event["sourceOrder"]))}
