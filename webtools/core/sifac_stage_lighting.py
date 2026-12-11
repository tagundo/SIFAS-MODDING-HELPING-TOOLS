"""Read original SIFAC stage LGT and LSB tables from decoded BLBN files."""

from bisect import bisect_right
import math
import re
from struct import Struct, iter_unpack


_CHUNK = Struct("<4sII")
_SYMBOL = Struct("<QQII")
_LIGHT_SYMBOL = "s_light_datas"
_LASER_SYMBOL = "s_laser_datas"
_LIGHT_SECTIONS = ("fogData", "colorCorrectionData", "diffusionData", "dofData")
_LIGHT_RECORD = Struct("<13I")  # 0x34 bytes
_LASER_RECORD = Struct("<21I")  # 0x54 bytes
_LIGHT_KINDS = ("directional", "ambient", "point", "spot")
_MAX_BYTES = 1024 * 1024
_MAX_CHUNKS = 4096
_MAX_RECORDS = 1024
_MAX_AUX_WORDS = 1024
_MAX_NAME_BYTES = 256


def _read_directory(data, max_bytes=_MAX_BYTES, max_chunks=_MAX_CHUNKS):
    if not _CHUNK.size <= len(data) <= max_bytes or data[:8] != b"BLBN\0\0\0\0":
        raise ValueError("Invalid SIFAC stage light or laser source.")

    symbols = []
    starts, ends = [], []
    offset, chunks = 0, 0
    while offset + _CHUNK.size <= len(data):
        tag, size, flags = _CHUNK.unpack_from(data, offset)
        alignment = (flags >> 16) or 1
        if alignment > 4096 or alignment & (alignment - 1):
            raise ValueError("Invalid SIFAC light or laser chunk alignment.")
        start = (offset + _CHUNK.size + alignment - 1) & -alignment
        end = start + size
        chunks += 1
        if end > len(data) or chunks > max_chunks:
            raise ValueError("Invalid SIFAC light or laser chunk bounds.")
        if tag == b"\0" * 4:
            if size:
                raise ValueError("Invalid SIFAC light or laser terminator.")
            offset = end
            break
        if tag == b"SYM\0":
            if size != _SYMBOL.size:
                raise ValueError("Invalid SIFAC light or laser symbol.")
            symbols.append(_SYMBOL.unpack_from(data, start))
        elif tag == b"DATA":
            starts.append(start)
            ends.append(end)
        offset = (end + 3) & ~3
    if any(data[offset:]):
        raise ValueError("Invalid SIFAC light or laser chunk padding.")
    return symbols, starts, ends


def _data_end(starts, ends, offset):
    index = bisect_right(starts, offset) - 1
    if index < 0 or offset > ends[index]:
        raise ValueError("Invalid SIFAC light or laser data reference.")
    return ends[index]


def _sections(data, wanted, max_bytes=_MAX_BYTES, max_chunks=_MAX_CHUNKS):
    symbols, starts, ends = _read_directory(data, max_bytes, max_chunks)
    sections = {}
    for offset, name_offset, _, size in symbols:
        name_limit = min(_data_end(starts, ends, name_offset), name_offset + _MAX_NAME_BYTES)
        name_end = data.find(b"\0", name_offset, name_limit)
        if name_end <= name_offset:
            raise ValueError("Invalid SIFAC light or laser symbol name.")
        name = data[name_offset:name_end].decode("utf-8")
        if name not in wanted:
            continue
        if name in sections or offset + size > _data_end(starts, ends, offset):
            raise ValueError("Invalid SIFAC light or laser section.")
        sections[name] = memoryview(data)[offset:offset + size]
    return sections


def _records(data, name, layout):
    section = data.get(name)
    if section is None or len(section) % layout.size or len(section) // layout.size > _MAX_RECORDS:
        raise ValueError(f"Invalid SIFAC {name} record table.")
    return {"section": name, "recordBytes": layout.size,
            "records": [{"index": index, "words": list(words)}
                        for index, words in enumerate(layout.iter_unpack(section))]}


def parse_stage_light_data(data: bytes) -> dict:
    """Return source words and the verified fields of the native light records."""
    sections = _sections(data, (_LIGHT_SYMBOL, *_LIGHT_SECTIONS))
    lights = _records(sections, _LIGHT_SYMBOL, _LIGHT_RECORD)
    for record in lights["records"]:
        light = _light_fields(record["words"])
        if light is not None:
            record["light"] = light
    controls = {}
    for name in _LIGHT_SECTIONS:
        if name in sections:
            section = sections[name]
            if len(section) % 4 or len(section) // 4 > _MAX_AUX_WORDS:
                raise ValueError(f"Invalid SIFAC {name} section size.")
            words = [word for (word,) in iter_unpack("<I", section)]
            controls[name] = {"words": words, **_light_section_fields(name, words)}
    lights["sections"] = controls
    return lights


def parse_stage_laser_data(data: bytes) -> dict:
    """Return laser records in the order indexed by stage gimmick descriptors."""
    table = _records(_sections(data, (_LASER_SYMBOL,)), _LASER_SYMBOL, _LASER_RECORD)
    for record in table["records"]:
        beam = standard_beam(record["words"])
        if beam is not None:
            record["beam"] = beam
    return table


_FLOAT = Struct("<f")
_WORD = Struct("<I")


def _float_words(words):
    values = [_FLOAT.unpack(_WORD.pack(word))[0] for word in words]
    return values if all(math.isfinite(value) for value in values) else None


def _f32(value):
    return _FLOAT.unpack(_FLOAT.pack(value))[0]


# Colour LUT at 0xE8BCB4 (built at 0x42a970..0x42aa6d): LUT[i] = f32(i) / 255 in f32. A double quotient rounded
# once to f32 equals the f32 division (53 >= 2 * 24 + 2 bits), and so does every single f32 step below.
_COLOR_LUT = tuple(_f32(i / 255.0) for i in range(256))
STAGE_BRIGHTNESS = 1.0


def effective_color(color, color2, brightness=STAGE_BRIGHTNESS):
    """The colour bytes the game gives an engine light (GfxScene per-frame push 0x86820, 0x868dc..0x869af).

    Per byte, in f32: s = LUT[color2] + B * (LUT[color] - LUT[color2]); byte = trunc(s * 255.0) & 0xff
    (vcvttss2si, movzx); the light then holds LUT[byte]. B is the stage brightness GfxScene+0x148, 1 unless an
    op 60 changes it (sifac_stage_timeline.check_stage_brightness rejects that). At B = 1 the f32 rounding still
    makes 22 of the 164 stage light colours 1 lower in a channel (st005 #0 ambient 60 -> 59). All four bytes are
    computed; the alpha byte is never uploaded to a shader constant.
    """
    brightness = _f32(brightness)
    out = []
    for value, base in zip(color, color2):
        delta = _f32(_COLOR_LUT[value] - _COLOR_LUT[base])
        mixed = _f32(_COLOR_LUT[base] + _f32(brightness * delta))
        out.append(int(_f32(mixed * 255.0)) & 0xff)
    return out


def _light_fields(words):
    group, kind, color = words[:3]
    if kind >= len(_LIGHT_KINDS):
        return None
    # The two authored colors are passed independently to every light kind.
    light = {"kind": _LIGHT_KINDS[kind], "groupMask": group,
             "color": list(_WORD.pack(color)), "color2": list(_WORD.pack(words[11]))}
    light["effectiveColor"] = effective_color(light["color"], light["color2"])
    if kind == 0:
        angles = _float_words(words[3:5])
        if angles is None:
            return None
        yaw, pitch = (math.radians(angle) for angle in angles)
        # GfxScene rotates native +Z around X (pitch), then around Y (yaw).
        direction = [math.cos(pitch) * math.sin(yaw), -math.sin(pitch), math.cos(pitch) * math.cos(yaw)]
        light.update(yawDegrees=angles[0], pitchDegrees=angles[1], direction=direction)
    elif kind == 2:
        point = _float_words(words[5:11])
        if point is None:
            return None
        light.update(position=point[:3], rangeMin=point[3], rangeMax=point[4], attenuation=point[5])
    return light


def _light_section_fields(name, words):
    if name == "fogData" and len(words) == 5:
        values = _float_words(words[2:])
        if values is not None:
            return {"nearColor": list(_WORD.pack(words[0])), "farColor": list(_WORD.pack(words[1])),
                    "near": values[0], "far": values[1], "intensity": values[2]}
    elif name == "colorCorrectionData" and len(words) == 5:
        values = _float_words(words)
        if values is not None:
            return {"values": values, "enabled": any(value != 1.0 for value in values)}
    elif name == "dofData" and len(words) == 6:
        values = _float_words(words)
        if values is not None:
            keys = ("nearStart", "nearEnd", "nearRate", "farStart", "farEnd", "farRate")
            return dict(zip(keys, values))
    return {}


def standard_beam(words):
    """Decode the fixed-spread, full-length beam mode used by the PS4 stage."""
    if (words[10] or words[11] or words[16] or words[17] or words[19]
            or words[20] != 0x3F800000):
        return None
    floats = [_FLOAT.unpack(_WORD.pack(word))[0] for word in words]
    tilt, rotation, _, spread, near, far = floats[:6]
    count, interval, rgba = words[2] & 0xFFFF, words[6], words[7]
    length = floats[9]
    if (not 0 < count <= 128 or not all(math.isfinite(value) for value in (tilt, rotation, spread, near, far, length))
            or not 0 <= near <= 10 or not 0 <= far <= 10 or not 0 < length <= 1000):
        return None
    return {"rayCount": count, "tilt": tilt, "rotation": rotation, "spread": spread,
            "nearWidth": near, "farWidth": far, "length": length, "visibleInterval": interval,
            "color": [(rgba >> (byte * 8)) & 255 for byte in range(4)], "farAlpha": words[8] >> 24}


POINT_LIGHT_RULE = (
    "SIFAC stage point lights by draw path (r21 E8-E10). Forward path (water-00/01/11 and blended lit ll3model "
    "variants): SetLights 0x482880 packs up to 4 lights, and record +0x48/+0x4c are zeroed (0x482a06), so the spot "
    "block the 1.0472 word enables computes NaN, clamped to 0 (DX10_CLAMP): the forward point term is 0 and these "
    "draws get no point light. Prepass path (opaque lit ll3model, prepass key bit 9, and sea-1011): the prepass gather "
    "(0x457e00, mask 0xffffffff, max 0x7fffffff, flags 0x207) has no count cap, no per-draw selection and no "
    "distance sort; it renders every light that is active (+0xac & 1, intensity +0xd0 > 0, rangeMax +0x7c > 0; "
    "0x4859f0), inside the camera frustum (+0xb0 == 0, sphere test 0x4577e0) and in a non-zero group (gather loop "
    "0x487527). In all 30 stages every point light is in group 1; only st009 has more than 2 (5). Inferences, not "
    "traced: a light with distance exponent a = 0 adds nothing on the prepass path either (inherited from the forward "
    "formula; the prepass point programs are not in the supplied archives) and is skipped; skipping the frustum test "
    "changes nothing, because a culled light's sphere covers no visible pixel; which LGT fields feed the engine's "
    "enable (+0xac), intensity (+0xd0) and range (+0x7c) words is not traced, so every point light in a non-zero "
    "group with LGT rangeMax > 0 counts as active; prepass key bit 9 for opaque lit "
    "ll3model draws is inferred (ANALYSIS2 7.1). The per-pixel prepass point formula is not known. Unlit path (no "
    "point light, exact): the lighting flag off (F & 2 = 0) clears variant key bit 4 in the shared key builder "
    "0x4eef60 ([rdi+0x6e0] && [rdi+0x6e4]); in sh_custom.pac d96d2034 every ll3model, ll3model_nofog and fur_simple "
    "variant with bit 4 clear reads vAmbientColor only (no vPointLights, no tLightPrepass*), and the program-less "
    "builtin unlit fsh (0x1, 0x101, 0x800001) has no light term (st011 DECISIONS 1.1/1.2: rgb = (sat(T*C) + E.rgb) * "
    "E.a); ll3monitor reads no light input in any of its 4 variants, whatever the flag. Not decoded (None): the lit "
    "program-less builtin, lit ll3model_nofog and fur_simple draws, sea-1000 and any other program")
# Pixel programs whose point-light path does not depend on the MAD lighting flag (POINT_LIGHT_RULE).
_POINT_LIGHT_PROGRAMS = {"water-00": "forward", "water-01": "forward", "water-11": "forward", "sea-1011": "prepass",
                         "ll3monitor": "unlit"}
# Program families whose variants with key bit 4 clear (lighting flag off) read no point light (POINT_LIGHT_RULE).
_FLAG_UNLIT_PROGRAM = re.compile(r"(?:ll3model|ll3model_nofog|fur_simple)-[0-9]+")


def point_light_route(fragment_program, render_state):
    """The point-light path of a draw (``POINT_LIGHT_RULE``): "prepass" (every active group light), "forward" (none:
    the forward point term is 0), "unlit" (none: a draw without the lighting flag on ll3model, ll3model_nofog,
    fur_simple or the program-less builtin, and every ll3monitor draw) or None when the path is not decoded (the lit
    program-less builtin, lit ll3model_nofog / fur_simple, another program, or a lit ll3model blend preset outside
    the table).

    ``fragment_program`` is the draw's MAD pixel program name, None for a program-less draw. ``render_state`` is
    ``sifac_stage_emission.decode_mad_render_state`` of the draw's MAD row (or of the constructor default of a later
    record of a repeated MATE name); a draw with no fragment program and ``programLess`` False is not decoded.
    """
    if fragment_program in _POINT_LIGHT_PROGRAMS:
        return _POINT_LIGHT_PROGRAMS[fragment_program]
    if fragment_program is None:
        return "unlit" if render_state["programLess"] and not render_state["lit"] else None
    if _FLAG_UNLIT_PROGRAM.fullmatch(fragment_program) and not render_state["lit"]:
        return "unlit"
    if not fragment_program.startswith("ll3model-") or render_state["blend"] is None:
        return None
    return "forward" if render_state["blend"]["enabled"] else "prepass"


def draw_point_lights(records, route):
    """The parsed LGT point lights a draw on ``route`` receives, in source order (``POINT_LIGHT_RULE``): for
    "prepass" every point light with a non-zero group, rangeMax > 0 and distance exponent a != 0; [] for "forward"
    and "unlit". A route of None is refused."""
    if route is None:
        raise ValueError("The point-light path of this SIFAC draw is not decoded.")
    if route != "prepass":
        return []
    return [record["light"] for record in records if record.get("light", {}).get("kind") == "point"
            and record["light"]["groupMask"] != 0 and record["light"]["rangeMax"] > 0
            and record["light"]["attenuation"] != 0]
