"""Read raw material animation tracks from a decoded SIFAC BMA member."""

from math import isfinite
from struct import Struct, unpack_from


_CHUNK = Struct("<4sII")
_ANMT = Struct("<QHH4x")
_TRACK = Struct("<QQIHH")
_CHANNEL = Struct("<QQII")
_FRAME = Struct("<fII")
_SCALAR = Struct("<f")
_VECTOR = Struct("<3f")
_KNOWN_VALUES = {4: _SCALAR, 5: _SCALAR, 6: _SCALAR, 9: _VECTOR, 10: _VECTOR}

_MAX_BYTES = 8 * 1024 * 1024
_MAX_CHUNKS = 24_000
_MAX_TRACKS = 512
_MAX_CHANNELS = 4_096
_MAX_KEYS = 64_000
_MAX_UNKNOWN_VALUE_BYTES = 64
_MAX_NAME_BYTES = 256


def _read_chunks(data, header_tag=b"ANMT"):
    data_chunks = {}
    track_header = None
    offset = 0
    count = 0
    while offset < len(data):
        remaining = len(data) - offset
        if remaining < _CHUNK.size:
            if any(data[offset:]):
                raise ValueError("Invalid SIFAC BMA chunk padding.")
            break

        tag, size, _ = _CHUNK.unpack_from(data, offset)
        start = offset + _CHUNK.size
        end = start + size
        count += 1
        if end > len(data) or count > _MAX_CHUNKS:
            raise ValueError("Invalid SIFAC BMA chunk bounds.")
        if tag == b"\0" * 4:
            if size or any(data[end:]):
                raise ValueError("Invalid SIFAC BMA chunk terminator.")
            break
        if tag == b"DATA":
            data_chunks[start] = size
        elif tag == header_tag:
            if track_header is not None or size != _ANMT.size:
                raise ValueError("Invalid SIFAC BMA track header.")
            track_header = _ANMT.unpack_from(data, start)
        offset = (end + 3) & ~3
    return track_header, data_chunks


def _payload(data, chunks, offset, expected_size=None):
    size = chunks.get(offset)
    if size is None or (expected_size is not None and size != expected_size):
        raise ValueError("Invalid SIFAC BMA material data reference.")
    return data[offset:offset + size]


def _read_name(data, chunks, offset):
    size = chunks.get(offset, 0)
    if not 1 < size <= _MAX_NAME_BYTES:
        raise ValueError("Invalid SIFAC BMA material name.")
    raw = bytes(data[offset:offset + size])
    end = raw.find(b"\0")
    if end <= 0:
        raise ValueError("Invalid SIFAC BMA material name.")
    return raw[:end].decode("utf-8")


def _read_channel(data, chunks, frame_offset, value_offset, count, code):
    value_type = _KNOWN_VALUES.get(code)
    value_key = "values" if value_type else "rawValues"
    channel = {"code": code, "frames": [], value_key: []}
    if not count:
        return channel

    frame_data = _payload(data, chunks, frame_offset, count * _FRAME.size)
    frames = list(_FRAME.iter_unpack(frame_data))
    if any(not isfinite(frame) for frame, _, _ in frames):
        raise ValueError("Non-finite SIFAC BMA material frame.")
    channel["frames"] = [frame for frame, _, _ in frames]
    if any(word_a or word_b for _, word_a, word_b in frames):
        channel["frameExtras"] = [[word_a, word_b] for _, word_a, word_b in frames]

    if value_type:
        values = _payload(data, chunks, value_offset)
        if any(offset % 4 or offset + value_type.size > len(values) for _, offset, _ in frames):
            raise ValueError("Invalid SIFAC BMA material value data reference.")
        value_rows = [list(value_type.unpack_from(values, offset)) for _, offset, _ in frames]
        if any(not isfinite(value) for row in value_rows for value in row):
            raise ValueError("Non-finite SIFAC BMA material value.")
        channel["values"] = value_rows
    else:
        raw = _payload(data, chunks, value_offset)
        width, remainder = divmod(len(raw), count)
        if remainder or not 0 < width <= _MAX_UNKNOWN_VALUE_BYTES:
            raise ValueError("Invalid SIFAC BMA unknown material value size.")
        channel["rawValues"] = [raw[start:start + width].hex() for start in range(0, len(raw), width)]
    return channel


def parse_bma_material_curves(data: bytes) -> dict | None:
    """Return ANMT material tracks, or None for a BMA without an ANMT chunk.

    Preserve frame numbers, raw channel codes, exact material binding names,
    opaque frame words and unrecognized value bytes. Rendering semantics and
    cue scheduling are outside this format reader.
    """
    if not 24 <= len(data) <= _MAX_BYTES or data[:8] != b"ANHD\x0c\0\0\0":
        raise ValueError("Invalid SIFAC BMA material animation source.")
    fps, end_frame = unpack_from("<ff", data, 16)
    if not 0 < fps <= 1_000 or not isfinite(end_frame) or end_frame < 0:
        raise ValueError("Invalid SIFAC BMA material animation timing.")

    header, chunks = _read_chunks(data)
    if header is None:
        return None
    table, track_count, channel_count = header
    if track_count > _MAX_TRACKS or channel_count > _MAX_CHANNELS:
        raise ValueError("SIFAC BMA material table exceeds preview limits.")
    view = memoryview(data)
    tracks = []
    remaining_keys = _MAX_KEYS
    remaining_channels = channel_count
    track_data = _payload(view, chunks, table, track_count * _TRACK.size) if track_count else b""
    for name, channels, material_hash, count, _ in _TRACK.iter_unpack(track_data):
        remaining_channels -= count
        if remaining_channels < 0:
            raise ValueError("Invalid SIFAC BMA material channel count.")
        channel_data = _payload(view, chunks, channels, count * _CHANNEL.size) if count else b""
        material = _read_name(view, chunks, name)
        curves = []
        for frame_offset, value_offset, keys, code in _CHANNEL.iter_unpack(channel_data):
            remaining_keys -= keys
            if remaining_keys < 0:
                raise ValueError("SIFAC BMA material keys exceed preview limits.")
            curves.append(_read_channel(view, chunks, frame_offset, value_offset, keys, code))
        tracks.append({"material": material, "materialHash": material_hash, "channels": curves})
    if remaining_channels:
        raise ValueError("Invalid SIFAC BMA material channel count.")
    return {"fps": fps, "endFrame": end_frame, "tracks": tracks}
