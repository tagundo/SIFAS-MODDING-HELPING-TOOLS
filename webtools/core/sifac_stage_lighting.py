"""Read original SIFAC stage LGT and LSB tables from decoded BLBN files."""

from bisect import bisect_right
import math
from struct import Struct, iter_unpack


_CHUNK = Struct("<4sII")
_SYMBOL = Struct("<QQII")
_LIGHT_SYMBOL = "s_light_datas"
_LASER_SYMBOL = "s_laser_datas"
_LIGHT_SECTIONS = ("fogData", "colorCorrectionData", "diffusionData", "dofData")
_LIGHT_RECORD = Struct("<13I")  # 0x34 bytes
_LASER_RECORD = Struct("<21I")  # 0x54 bytes
_MAX_BYTES = 1024 * 1024
_MAX_CHUNKS = 4096
_MAX_RECORDS = 1024
_MAX_AUX_WORDS = 1024
_MAX_NAME_BYTES = 256


def _read_directory(data):
    if not _CHUNK.size <= len(data) <= _MAX_BYTES or data[:8] != b"BLBN\0\0\0\0":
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
        if end > len(data) or chunks > _MAX_CHUNKS:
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


def _sections(data, wanted):
    symbols, starts, ends = _read_directory(data)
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
    """Return light records and named auxiliary sections as little-endian words."""
    sections = _sections(data, (_LIGHT_SYMBOL, *_LIGHT_SECTIONS))
    lights = _records(sections, _LIGHT_SYMBOL, _LIGHT_RECORD)
    controls = {}
    for name in _LIGHT_SECTIONS:
        if name in sections:
            section = sections[name]
            if len(section) % 4 or len(section) // 4 > _MAX_AUX_WORDS:
                raise ValueError(f"Invalid SIFAC {name} section size.")
            controls[name] = {"words": [word for (word,) in iter_unpack("<I", section)]}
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
