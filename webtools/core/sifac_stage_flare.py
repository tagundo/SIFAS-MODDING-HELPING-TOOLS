"""Read the SIFAC lens flare cues and their stage environment colours.

The game's kind-0 track listener handles opcode 100 in a scene timeline such as
scene_NNNN_000_default.btlb. The first cue with a given key (payload word 0)
creates a flare from all eleven payload words; a later cue with the same key
only sets that flare's enable flag. Opcode 101 passes one float to the same
flares; no shipped song uses it, so it is not read here.

Only the key and the colour are understood. The other payload words keep the
neutral names p1..p10 with the types found in the game code: p1 and p8 are
integers, p2, p4, p6, p7, p9 and p10 are floats, and p3 and p5 are only copied,
so they stay raw 32-bit words. Their meanings are unknown.

The colour comes from s_camera_stage_env_datas in camera_env_datas.bin: the row
of the stage's environment, then its entry with the flare's key. A missing
environment gives no colour and the game draws opaque white; a missing key
gives the row's first entry. The environment is word 1 of the chosen stage's
s_stage_datas row in stage_datas.bin. The song does not choose the stage.
"""

import math
from struct import Struct

from . import sifac_stage_lighting
from .sifac_stage_timeline import read_timeline


_FLARE_OPCODE = 100
_FLARE_TRACK_KIND = 0
_FLARE_PAYLOAD = Struct("<iifIfIffiff")  # key, p1..p10
_FLARE_FIELDS = ("p1", "p2", "p3", "p4", "p5", "p6", "p7", "p8", "p9", "p10")
_FLOAT_FIELDS = ("p2", "p4", "p6", "p7", "p9", "p10")
_STAGE_SYMBOL = "s_stage_datas"
_STAGE_ROW = Struct("<II320x")  # stage id, environment id
_ENV_SYMBOL = "s_camera_stage_env_datas"
_ENV_ROW = Struct("<IIQ64x")  # environment id, entry count, entry pointer
_COLOR_ENTRY = Struct("<i4B")  # key, R, G, B, A
_MAX_COLOR_ENTRIES = 256
_WHITE = (255, 255, 255, 255)


def parse_flare_events(timeline: bytes) -> list[dict]:
    """Return the lens flare cues of a scene timeline in playback order.

    ``action`` is "create" for the first cue of a key, which carries the payload
    fields, and "enable" for a later cue of that key, whose other words the game
    ignores. Playback order is source frame, then track and reference order; no
    shipped song repeats a key, so the order of equal frames is unverified.
    """
    cues = [(track["index"], event) for track in read_timeline(timeline) if track["kind"] == _FLARE_TRACK_KIND
            for event in track["events"] if event["opcode"] == _FLARE_OPCODE]
    cues.sort(key=lambda cue: cue[1]["sourceFrame"])
    flares, created = [], set()
    for track, event in cues:
        payload = bytes.fromhex(event["payload"])
        if len(payload) != _FLARE_PAYLOAD.size:
            raise ValueError("Invalid SIFAC lens flare cue.")
        key, *values = _FLARE_PAYLOAD.unpack(payload)
        flare = {"track": track, "event": event["index"], "sourceFrame": event["sourceFrame"],
                 "sourceDuration": event["sourceDuration"], "key": key}
        if key in created:
            flare["action"] = "enable"
        else:
            fields = dict(zip(_FLARE_FIELDS, values))
            if not all(math.isfinite(fields[name]) for name in _FLOAT_FIELDS):
                raise ValueError("Invalid SIFAC lens flare cue.")
            flare.update(action="create", fields=fields)
            created.add(key)
        flares.append(flare)
    return flares


def _read_section(data, name, message):
    try:
        section = sifac_stage_lighting._sections(data, (name,)).get(name)
        _, starts, ends = sifac_stage_lighting._read_directory(data)
    except ValueError:
        raise ValueError(message) from None
    if section is None:
        raise ValueError(message)
    return section, starts, ends


def parse_stage_environments(stage_datas: bytes) -> dict[int, int]:
    """Map each stage id in s_stage_datas to its environment id."""
    message = "Invalid SIFAC stage data table."
    section, _, _ = _read_section(stage_datas, _STAGE_SYMBOL, message)
    if not section or len(section) % _STAGE_ROW.size:
        raise ValueError(message)
    environments = {}
    for stage_id, environment in _STAGE_ROW.iter_unpack(section):
        if stage_id in environments:
            raise ValueError(message)
        environments[stage_id] = environment
    return environments


def parse_environment_colors(camera_env_datas: bytes) -> list[dict]:
    """Return the s_camera_stage_env_datas rows in source order.

    Each colour entry is a key and RGBA8 bytes. The flare lookup reads nothing
    else from a row.
    """
    message = "Invalid SIFAC camera environment colour table."
    section, starts, ends = _read_section(camera_env_datas, _ENV_SYMBOL, message)
    if len(section) % _ENV_ROW.size:
        raise ValueError(message)
    rows = []
    for environment, count, pointer in _ENV_ROW.iter_unpack(section):
        try:
            end = sifac_stage_lighting._data_end(starts, ends, pointer)
        except ValueError:
            raise ValueError(message) from None
        if not 0 < count <= _MAX_COLOR_ENTRIES or pointer + count * _COLOR_ENTRY.size > end:
            raise ValueError(message)
        entries = camera_env_datas[pointer:pointer + count * _COLOR_ENTRY.size]
        rows.append({"envId": environment, "colors": [{"key": key, "rgba": list(rgba)}
                                                      for key, *rgba in _COLOR_ENTRY.iter_unpack(entries)]})
    return rows


def flare_color(rows: list[dict], environment: int, key: int) -> dict:
    """Pick one flare colour with the game's fallbacks; ``source`` says which applied."""
    for row in rows:
        if row["envId"] == environment:
            for entry in row["colors"]:
                if entry["key"] == key:
                    return {"rgba": list(entry["rgba"]), "source": "key"}
            return {"rgba": list(row["colors"][0]["rgba"]), "source": "firstEntry"}
    return {"rgba": list(_WHITE), "source": "white"}


def resolve_flare_colors(stage_id: int, keys, *, stage_datas: bytes, camera_env_datas: bytes) -> dict:
    """Return each flare key's colour on the stage the caller chose."""
    keys = list(keys)
    if type(stage_id) is not int or any(type(key) is not int for key in keys):
        raise ValueError("Choose a SIFAC stage and flare keys by their numeric ids.")
    environment = parse_stage_environments(stage_datas).get(stage_id)
    if environment is None:
        raise ValueError("The chosen SIFAC stage is not in the original stage data.")
    rows = parse_environment_colors(camera_env_datas)
    return {"stageId": stage_id, "envId": environment,
            "colors": [{"key": key, **flare_color(rows, environment, key)} for key in keys]}
