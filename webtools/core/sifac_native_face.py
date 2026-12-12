"""Decode SIFAC facial sources without substituting another rig's eye shapes."""

import math
from struct import Struct

from . import sifac_performer_lanes, sifac_stage_lighting, sifac_stage_timeline


_PRESET_SYMBOL = "s_facial_preset_datas"
_LAYER_SYMBOL = "s_facial_anim_datas"
_EYE_SYMBOL = "s_eye_control_data"
_PRESET = Struct("<II64s")
_LAYER = Struct("<4I")
_COMPONENT = Struct("<If")
_EYE = Struct("<QQ4f")
_SCORE_HEADER = Struct("<4s7I")
_SCORE_ROW = Struct("<HH7I")
_SCORE_TABLE = 64
_CHUNK = Struct("<4sII")
_ANIMATION = Struct("<4sff")
_ANIMATION_TABLE = Struct("<QH6x")
_ANIMATION_TRACK = Struct("<QQIHH")
_ANIMATION_CHANNEL = Struct("<QQII")
_ANIMATION_FRAME = Struct("<3f")
_ANIMATION_WEIGHT = Struct("<f")
_MAX_BYTES = 2 * 1024 * 1024
_MAX_PRESETS = 4096
_MAX_ANIMATION_KEYS = 24_000
# Character command payloads, as the eboot character listener 0x9c050 reads them (jump table 0x5e81e4).
# op 17 turns the fixed additive facial layer 1400 (the looping teary-eye clip) on and off; its float is that
#   layer's playback rate, not a strength (0xb9cb0 -> 0x2c4e0 stores it at layer +0x68; all 390 source
#   commands hold 1.0). The end event removes the layer (0xb9cd0).
# op 21 byte 1 and the low byte of op 22's second word are gaze speed codes, not facial IDs. 101 selects a
#   smoothing factor of 1.0 per update, 99 selects 0.08 and any other value 0.34 (op 21: 0x9c477 -> flags
#   0x100/0x200 -> 0x29c80, applied only when the gaze turns on; op 22: 0x9c263 -> 0xb9c80 -> 0x29d10,
#   applied at every op 22 start). The source data holds only 99, 100 and 101 in both places.
# op 21 lookTarget is the looked-at performer's facial track ID for lookType 1 (0x9c634 -> 0x1eae0).
_COMMANDS = {
    10: (Struct("<IBBBBf"), ("presetId", "controlId", "transitionIn", "transitionOut", "reserved", "playbackRate")),
    17: (Struct("<f"), ("playbackRate",)),
    21: (Struct("<BBBBI"), ("lookType", "speed", "lookParamX", "lookParamY", "lookTarget")),
    22: (Struct("<II"), ("eyeControlValue", "speed")),
    49: (Struct("<14f12s"), ()),
}
TEARY_FACIAL_ID = 1400
GAZE_SPEEDS = {101: 1., 99: .08}
DEFAULT_GAZE_SPEED = .34


def gaze_speed(code):
    """Per-update gaze smoothing factor for an op 21 or op 22 speed code (eboot 0x29c80, 0x29d10)."""
    return GAZE_SPEEDS.get(code & 0xff, DEFAULT_GAZE_SPEED)


def _face_section(raw, name):
    if not isinstance(raw, bytes) or not 12 <= len(raw) <= _MAX_BYTES:
        raise ValueError("Choose a bounded SIFAC facial data file.")
    try:
        section = sifac_stage_lighting._sections(raw, {name}).get(name)
    except ValueError as error:
        raise ValueError(f"Invalid SIFAC facial data for {name}.") from error
    if section is None:
        raise ValueError(f"SIFAC facial data is missing {name}.")
    return section


def read_presets(raw):
    """Read facial animation IDs and component weights for each source preset."""
    table = _face_section(raw, _PRESET_SYMBOL)
    if len(table) % _PRESET.size or not 0 < len(table) // _PRESET.size <= _MAX_PRESETS:
        raise ValueError("Invalid SIFAC facial preset record table.")
    presets = {}
    for preset_id, count, data in _PRESET.iter_unpack(table):
        if count > 8 or preset_id in presets:
            raise ValueError("Invalid or duplicate SIFAC facial preset.")
        components = []
        for facial_id, weight in _COMPONENT.iter_unpack(data[:count * _COMPONENT.size]):
            if not math.isfinite(weight):
                raise ValueError("A SIFAC facial preset contains a non-finite weight.")
            components.append({"facialId": facial_id, "weight": weight})
        presets[preset_id] = components
    return presets


def read_facial_layers(raw):
    """Read the facial layer records of facial_datas.bin, keyed by facial ID (preset component + 1000).

    Each record is <facialId, type, suppressMask, flags> (loader eboot 0x121cb). The type is the layer role:
    0 mouth/base face, 1 blink, 3 overlay, 4 teary. suppressMask bit N mutes layers of type N while this
    layer is active (0x2c200), so mask bit 1 (value 2) stops the blink timer. Flag 0x4 skips the fade-out,
    0x8 the fade-in, 0x10 exempts the layer from suppression and 0x20 loops it.
    """
    table = _face_section(raw, _LAYER_SYMBOL)
    if len(table) % _LAYER.size or not 0 < len(table) // _LAYER.size <= _MAX_PRESETS:
        raise ValueError("Invalid SIFAC facial layer record table.")
    layers = {}
    for facial_id, kind, mask, flags in _LAYER.iter_unpack(table):
        if facial_id in layers:
            raise ValueError("Duplicate SIFAC facial layer.")
        layers[facial_id] = {"type": kind, "suppressMask": mask, "flags": flags}
    return layers


def _name(raw, offset, *, label):
    if not 12 <= offset < len(raw):
        raise ValueError(f"SIFAC {label} contains an invalid name.")
    end = raw.find(b"\0", offset, offset + 256)
    if end <= offset:
        raise ValueError(f"SIFAC {label} contains an invalid name.")
    try:
        return raw[offset:end].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"SIFAC {label} contains an invalid name.") from error


def read_eye_calibration(raw):
    """Read source eye bind names, signed angle limits in radians, and rotation scale."""
    section = _face_section(raw, _EYE_SYMBOL)
    if len(section) != _EYE.size:
        raise ValueError("Invalid SIFAC eye calibration record.")
    left, right, up, down, yaw, scale = _EYE.unpack(section)
    if not all(math.isfinite(value) for value in (up, down, yaw, scale)):
        raise ValueError("Invalid SIFAC eye calibration value.")
    return {"leftEyeBone": _name(raw, left, label="eye bone"), "rightEyeBone": _name(raw, right, label="eye bone"),
            "maximumUpRadians": up, "maximumDownRadians": down, "maximumYawRadians": yaw, "rotationScale": scale}


def read_score(raw, *, performer_id):
    """Read performer SCD notes on the original tick grid, before any audio lead."""
    _, lane = sifac_performer_lanes.performer_lanes(performer_id)
    if not isinstance(raw, bytes) or not _SCORE_TABLE <= len(raw) <= _MAX_BYTES:
        raise ValueError("Choose a bounded SIFAC facial score.")
    magic, size, count, tempo, ppqn, _, _, channel = _SCORE_HEADER.unpack_from(raw)
    if (magic != b"Scor" or size != len(raw) or not count or _SCORE_TABLE + count * _SCORE_ROW.size != size
            or not tempo or not ppqn):
        raise ValueError("Invalid SIFAC facial score header.")
    events = []
    rows = memoryview(raw)[_SCORE_TABLE + _SCORE_ROW.size:]
    for index, row in enumerate(_SCORE_ROW.iter_unpack(rows), 1):
        event_id, flags, tick, note, velocity, duration, target, argument1, argument2 = row
        if sifac_performer_lanes.score_target_lane(target) == lane:
            events.append({"index": index, "eventId": event_id, "flags": flags, "tick": tick, "presetId": note,
                           "velocity": velocity, "durationTicks": duration, "target": target,
                           "argument1": argument1, "argument2": argument2})
    return {"channel": channel, "tempoMicroseconds": tempo, "pulsesPerQuarterNote": ppqn, "events": events}


def _decode_command(row):
    opcode = row["opcode"]
    format_fields = _COMMANDS.get(opcode)
    if format_fields is None:
        return row
    layout, fields = format_fields
    payload = bytes.fromhex(row["payload"])
    if len(payload) != layout.size:
        raise ValueError(f"Invalid SIFAC facial timeline command {opcode}.")
    parts = layout.unpack(payload)
    if any(isinstance(value, float) and not math.isfinite(value) for value in parts):
        raise ValueError(f"Non-finite SIFAC facial timeline command {opcode}.")
    values = dict(zip(fields, parts))
    if opcode == 22:
        values["eyeControlNormalizedValue"] = values["eyeControlValue"] / 100.
    if opcode == 49:
        values = {"eyeConfigValues": list(parts[:-1]), "eyeConfigTail": parts[-1].hex()}
    return {**row, "values": values}


def read_performer_timeline(raw, *, performer_id):
    """Read facial, gaze, and eye control commands while retaining source frames and bytes."""
    track_id, _ = sifac_performer_lanes.performer_lanes(performer_id)
    tracks = sifac_stage_timeline.read_timeline(raw)
    personal = [track for track in tracks if track["kind"] == 1 and track["id"] == track_id]
    if len(personal) != 1:
        raise ValueError("The SIFAC facial timeline needs one track for the selected performer.")
    track, = personal
    return {**track, "events": [_decode_command(row) for row in track["events"]]}


def _animation_chunks(raw):
    chunks = {}
    data = []
    offset, count = 0, 0
    while offset < len(raw):
        count += 1
        if offset + _CHUNK.size > len(raw) or count > 4096:
            raise ValueError("Invalid SIFAC facial animation chunk table.")
        tag, size, flags = _CHUNK.unpack_from(raw, offset)
        alignment = (flags >> 16) or 1
        if alignment > 4096 or alignment & (alignment - 1):
            raise ValueError("Invalid SIFAC facial animation chunk alignment.")
        start = (offset + _CHUNK.size + alignment - 1) & -alignment
        end = start + size
        offset = (end + 3) & ~3
        if offset > len(raw):
            raise ValueError("Truncated SIFAC facial animation chunk.")
        if tag == b"DATA":
            data.append((start, end))
        elif tag in (b"ANHD", b"ANMS"):
            if tag in chunks:
                raise ValueError("Duplicate SIFAC facial animation chunk.")
            chunks[tag] = memoryview(raw)[start:end]
        elif tag == bytes(4):
            if size or offset != len(raw):
                raise ValueError("Invalid SIFAC facial animation terminator.")
            break
    return chunks, data


def _animation_data(raw, chunks, start, size):
    if not any(begin <= start <= end and start + size <= end for begin, end in chunks):
        raise ValueError("Invalid SIFAC facial animation data pointer.")
    return memoryview(raw)[start:start + size]


def read_morph_animation(raw):
    """Read scalar ANMS curves even when ANSK precedes them in the same BMA."""
    if not isinstance(raw, bytes) or not 24 <= len(raw) <= _MAX_BYTES or raw[:4] != b"ANHD":
        raise ValueError("Choose a bounded SIFAC facial BMA animation.")
    chunks, data = _animation_chunks(raw)
    header = chunks.get(b"ANHD")
    animation = chunks.get(b"ANMS")
    if (header is None or len(header) != _ANIMATION.size
            or animation is None or len(animation) != _ANIMATION_TABLE.size):
        raise ValueError("The SIFAC facial animation needs an ANHD and an ANMS chunk.")
    version, rate, end_frame = _ANIMATION.unpack(header)
    if not (math.isfinite(rate) and 0 < rate <= 1000 and math.isfinite(end_frame) and end_frame >= 0):
        raise ValueError("Invalid SIFAC facial animation frame range.")
    table, count = _ANIMATION_TABLE.unpack(animation)
    if not 0 < count <= 1024:
        raise ValueError("Invalid SIFAC facial animation track count.")
    tracks = _animation_data(raw, data, table, count * _ANIMATION_TRACK.size)

    result, total_keys = [], 0
    for name, table, track_hash, count, facial_index in _ANIMATION_TRACK.iter_unpack(tracks):
        target = _name(raw, name, label="facial animation track")
        if not 0 < count <= 32:
            raise ValueError("Invalid SIFAC facial animation channel count.")
        channels = _animation_data(raw, data, table, count * _ANIMATION_CHANNEL.size)
        curves = []
        for frames, weights, size, kind in _ANIMATION_CHANNEL.iter_unpack(channels):
            total_keys += size
            if kind != 12 or not size or total_keys > _MAX_ANIMATION_KEYS:
                raise ValueError("Unsupported SIFAC facial morph channel.")
            ticks = _animation_data(raw, data, frames, size * _ANIMATION_FRAME.size)
            values = _animation_data(raw, data, weights, size * _ANIMATION_WEIGHT.size)
            keys, previous = [], -1.
            for (frame, a, b), (weight,) in zip(_ANIMATION_FRAME.iter_unpack(ticks), _ANIMATION_WEIGHT.iter_unpack(values)):
                if not all(math.isfinite(value) for value in (frame, a, b, weight)) or not 0 <= frame <= end_frame or frame < previous:
                    raise ValueError("Invalid SIFAC facial morph key.")
                keys.append({"frame": frame, "frameMetadata": [a, b], "weight": weight})
                previous = frame
            curves.append(keys)
        result.append({"target": target, "targetHash": track_hash, "facialIndex": facial_index, "curves": curves})
    try:
        return {"version": version.decode("ascii"), "fps": rate, "endFrame": end_frame, "tracks": result}
    except UnicodeDecodeError as error:
        raise ValueError("Invalid SIFAC facial animation version.") from error
