"""Read the descriptors in a SIFAC stage's decoded gimmick_data.gmk."""

from struct import Struct

from .sifac_stage_special_controls import decode_spotlight_fields


_SYMBOL = b"SYM\0\x18\0\0\0"
_TABLE = b"s_gimmick_datas\0"
_SYMBOL_FIELDS = Struct("<QQ4xI")
# ID, three selector words, name, kind, clip, palette modes, attachment, index and loop mode.
_GIMMICK = Struct("<Iiii8xQI4xQBB6xQi36xI4x")
_MAX_SIZE = 1024 * 1024
_MAX_NAME_LENGTH = 256
LOOP_MODE_RULE = (
    "loopMode is the record's u32 at +0x68 read the way the engine reads it: play 0x22de20 takes only its low byte "
    "and keeps it when < 4, otherwise 0 (0x22de64..0x22de72: cmp al, 4; cmovb; movzx -> g+0x250, the take loop "
    "flag of start 0x22e380). A record whose u32 differs from that value also carries it as loopModeRaw "
    "(185 of the 768 records of the 30 stages, e.g. st019 Street_lamp 256 -> 0, sakura_default 257 -> 1)")


def engine_loop_mode(raw):
    """The loop mode the engine uses for a record's raw u32 ``loopMode`` field (``LOOP_MODE_RULE``)."""
    low = raw & 0xFF
    return low if low < 4 else 0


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
    ``loopMode`` follows ``LOOP_MODE_RULE``; ``loopModeRaw`` keeps a raw value that differs from it.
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
            "loopMode": engine_loop_mode(loop_mode),
            "unknownIds": [id_a, id_b, id_c],
        }
        if loop_mode != effect["loopMode"]:
            effect["loopModeRaw"] = loop_mode
        if kind == 1:
            effect["materialPalette"] = {"selectorMode": selector, "applyMode": apply}
        elif kind == 2:
            effect["laserPalette"] = {"selectorMode": selector, "applyMode": apply,
                                      "controllerSlot": int(id_a != 0)}
        elif kind == 3:
            start = ordinal * _GIMMICK.size
            effect["spotlight"] = decode_spotlight_fields(table[start:start + _GIMMICK.size])
        effects.append(effect)
    return effects
