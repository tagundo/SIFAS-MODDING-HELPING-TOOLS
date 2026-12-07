"""Read the descriptors in a SIFAC stage's decoded gimmick_data.gmk."""

from struct import Struct, unpack_from

from .sifac_stage_special_controls import decode_spotlight_fields


_SYMBOL = b"SYM\0\x18\0\0\0"
_TABLE = b"s_gimmick_datas\0"
_SYMBOL_FIELDS = Struct("<QQ4xI")
# ID, three selector words, name, kind, clip, palette modes, attachment, index and loop mode.
_GIMMICK = Struct("<Iiii8xQI4xQBB6xQi36xI4x")
_MAX_SIZE = 1024 * 1024
_MAX_NAME_LENGTH = 256


def _read_name(data, offset):
    if not offset:
        return None
    if 12 <= offset < len(data):
        end = data.find(b"\0", offset, offset + _MAX_NAME_LENGTH)
        if end > offset:
            return data[offset:end].decode("utf-8")
    raise ValueError("Invalid SIFAC stage gimmick string pointer.")


def parse_gimmick_data(data: bytes) -> list[dict]:
    """Return descriptors in source order, preserving unknown numeric values.

    Clip and attachment names are references into stage resources. A missing
    index is encoded as -1. The table contains no timing or song cue mapping.
    """
    if not 12 <= len(data) <= _MAX_SIZE or data[:4] != b"BLBN":
        raise ValueError("Invalid SIFAC stage gimmick file.")

    table = None
    symbol = data.find(_SYMBOL, 12)
    while 0 <= symbol <= len(data) - 36:
        if symbol % 4 == 0:
            start, name_offset, size = _SYMBOL_FIELDS.unpack_from(data, symbol + 12)
            if data[name_offset:name_offset + len(_TABLE)] == _TABLE:
                if (table is not None or start < 12 or start + size > len(data)
                        or size % _GIMMICK.size):
                    raise ValueError("Invalid SIFAC stage gimmick table.")
                table = memoryview(data)[start:start + size]
        symbol = data.find(_SYMBOL, symbol + len(_SYMBOL))
    if table is None:
        raise ValueError("SIFAC stage gimmick table is missing.")

    effects = []
    for ordinal, row in enumerate(_GIMMICK.iter_unpack(table)):
        effect_id, id_a, id_b, id_c, name, kind, clip, selector, apply, attachment, index, loop_mode = row
        if not name:
            raise ValueError("SIFAC stage gimmick descriptor is missing its name.")
        effect = {
            "id": effect_id,
            "name": _read_name(data, name),
            "kind": kind,
            "clip": _read_name(data, clip),
            "attachment": _read_name(data, attachment),
            "index": None if index == -1 else index,
            "loopMode": loop_mode,
            "unknownIds": [id_a, id_b, id_c],
        }
        if kind == 1:
            effect["materialPalette"] = {"selectorMode": selector, "applyMode": apply}
        elif kind == 3:
            start = ordinal * _GIMMICK.size
            effect["spotlight"] = decode_spotlight_fields(table[start:start + _GIMMICK.size])
        elif kind in (4, 6):
            # The effect manager reads a uint16 registry slot here. It is unrelated to
            # the descriptor index used for lasers and spotlight resources.
            resource, = unpack_from("<H", table, ordinal * _GIMMICK.size + 0x58)
            effect["particleEffect"] = {"resourceIndex": None if resource == 0xFFFF else resource}
            if kind == 4:
                effect["particleEffect"]["paletteSelector"] = selector
        effects.append(effect)
    return effects
