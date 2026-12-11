"""Read the SIFAC flare cues and their stage environment colours.

The game's kind-0 track listener (0xc1c50) handles opcode 100 in a scene
timeline such as scene_NNNN_000_default.btlb. The first cue with a given key
(payload word 0) creates a flare from all eleven payload words (0xc2268,
constructor 0x83930); a later cue with the same key only sets that flare's
enable flag (0xc1d17 -> 0x244480) and its other words are ignored.

Despite the name the flare is not a lens flare: it is a textured quad locked to
the camera (placement 0x83e10, draw 0x83fa0) with no light source, no
occlusion test and no depth test or write.

The payload fields are named after the flare's own debug menu (builder 0x84090,
labels from 0x5e6dba). The listener copies them into the constructor's
parameter block (0xc2281..0xc22b8, 0xc242e):

- ``key`` (int32): the flare's id within the scene.
- ``textureNo`` (int32): index into the resource table (resourceMgr +0xa0,
  read at 0x83a31); label "textureNo:" printed with %d.
- ``intensity`` (float): the draw multiplies intensity * fade by the colour
  A byte looked up in a float table at 0xe8bcb4 (draw 0x83fce..0x83ff3), so
  alpha = intensity * fade * A / 255. That table is not in the eboot file:
  the "/ 255" is read from the static initializer 0x42a970, which fills it
  with i / 255.0f for i = 0..255 (0x42aa20..0x42aa6d); no test runs that code.
- ``posX`` and ``posY`` (float): the quad's centre on screen; labels "posX"
  and "posY" printed with %5.2f, sliders -10..10 in steps of 0.05 (0x8414a).
  The placement scales posX by 8/9 (16/9 * 0.5) and posY by 0.5 at the depth
  where the screen is 1 high (0x83e9d..0x83f0a), so posY +1 and -1 are the top
  and bottom edges and posX +1 and -1 the right and left edges of a 16:9 screen.
- ``rotZ`` (float, degrees): label "rotZ" printed with %5.1f, slider -360..360
  (0x8423f); the constructor stores rotZ * 0.0174533 radians (0x83a54).
- ``sizeW`` and ``sizeH`` (float): labels "size W" and "H"; the constructor
  stores scale * sizeW and scale * sizeH (0x83a6f..0x83a87) and the quad spans
  plus and minus those around its centre (0x84960).
- ``blend`` (int32): label "blend" with the names normal, mul, add and sub
  (BLEND_NAMES); the draw maps it through the byte table 0x5e6d84 to the
  engine blend presets 0, 4, 2 and 3 (BLEND_PRESETS, 0x8402d).
- ``scale`` (float): label "Scale".
- ``fadeIn`` (float): fade-in time passed to 0x83c10 (0xc242e); 0 shows the
  flare at full strength at once. The update 0x83cd0 adds the frame's dt to
  the elapsed time (0x83cf5); the dt unit is not traced here. Every shipped
  value is 0.

Which cue of a key comes first is the order in which the timeline player
hands the cues to the listener (listener_events): by source frame, then by
track in file order (the loader 0x4ac660 keeps it; seek 0x4acb00 and advance
0x4acbd0 walk the tracks in order), then by the track's reference order
(0x4ab630 builds the entries in that order; 0x4ac330 and 0x503ee0 walk them).

The census of the 130 original song pacs (research r12) found opcode 100 254
times in 127 songs, every cue at frame 0, with exactly the two parameter sets
in SHIPPED_FLARE_PARAMETERS (read-only). Opcode 101 (key, fade-out time;
0xc1d3c -> 0x83c60) appears in no shipped song; sifac_source_op_census reports
it.

The colour comes from s_camera_stage_env_datas in camera_env_datas.bin: the row
of the stage's environment, then its entry with the flare's key. A missing
environment gives no colour and the game draws opaque white; a missing key
gives the row's first entry. The environment is word 1 of the chosen stage's
s_stage_datas row in stage_datas.bin. The song does not choose the stage.
"""

import math
from collections.abc import Mapping
from struct import Struct, error as StructError
from types import MappingProxyType

from . import sifac_stage_lighting
from .sifac_stage_timeline import read_timeline


_FLARE_OPCODE = 100
_FLARE_TRACK_KIND = 0
_FLARE_PAYLOAD = Struct("<iiffffffiff")  # key, then FLARE_FIELDS
FLARE_FIELDS = ("textureNo", "intensity", "posX", "posY", "rotZ", "sizeW", "sizeH", "blend", "scale", "fadeIn")
_INT_FIELDS = ("textureNo", "blend")
BLEND_NAMES = ("normal", "mul", "add", "sub")  # debug menu names, 0x5e6e62..
BLEND_PRESETS = (0, 4, 2, 3)  # engine blend preset per blend value, byte table 0x5e6d84
_F32 = Struct("<f")


def _f32(value):
    return _F32.unpack(_F32.pack(value))[0]


# The two parameter sets of every opcode 100 cue in the original songs, by key (research r12 census).
SHIPPED_FLARE_PARAMETERS = MappingProxyType({
    0: MappingProxyType({"textureNo": 2, "intensity": _f32(0.35), "posX": 0.0, "posY": _f32(1.1), "rotZ": 0.0,
                         "sizeW": 1.0, "sizeH": _f32(0.35), "blend": 2, "scale": 1.0, "fadeIn": 0.0}),
    1: MappingProxyType({"textureNo": 2, "intensity": _f32(0.15), "posX": 0.0, "posY": _f32(-1.1), "rotZ": 0.0,
                         "sizeW": 1.0, "sizeH": _f32(0.35), "blend": 0, "scale": 1.0, "fadeIn": 0.0}),
})
_STAGE_SYMBOL = "s_stage_datas"
_STAGE_ROW = Struct("<II320x")  # stage id, environment id
_ENV_SYMBOL = "s_camera_stage_env_datas"
_ENV_ROW = Struct("<IIQ64x")  # environment id, entry count, entry pointer
_COLOR_ENTRY = Struct("<i4B")  # key, R, G, B, A
_MAX_COLOR_ENTRIES = 256
_WHITE = (255, 255, 255, 255)


def unpack_flare_payload(payload: bytes) -> tuple[int, dict]:
    """Split one opcode 100 payload into its key and named fields.

    Raises ValueError unless the payload is 44 bytes. Float fields are returned
    as read, so they may be non-finite."""
    if len(payload) != _FLARE_PAYLOAD.size:
        raise ValueError("Invalid SIFAC flare cue.")
    key, *values = _FLARE_PAYLOAD.unpack(payload)
    return key, dict(zip(FLARE_FIELDS, values))


def pack_flare_payload(key: int, fields) -> bytes:
    """Build the 44-byte opcode 100 payload of a key and its named fields.

    ``fields`` maps exactly the names in FLARE_FIELDS to numbers; ``key``,
    ``textureNo`` and ``blend`` are int32. Raises ValueError otherwise, or when
    a float does not fit in float32."""
    if not isinstance(fields, Mapping) or set(fields) != set(FLARE_FIELDS):
        raise ValueError("Give every SIFAC flare field by name.")
    try:
        return _FLARE_PAYLOAD.pack(key, *(fields[name] for name in FLARE_FIELDS))
    except (StructError, OverflowError, TypeError):
        raise ValueError("Invalid SIFAC flare field value.") from None


def listener_events(timeline: bytes, opcodes) -> list[dict]:
    """Return the kind-0 events with these opcodes in the order the game hands them to the listener.

    Each event is read_timeline's record plus ``track`` (the track index). The
    timeline player fires an entry once the clock reaches its frame; one frame's
    entries go out track by track in file order and, within a track, in
    reference order (see the module notes). This is a stable sort by source frame
    of read_timeline's order, which is the player's order when the clock reaches
    the frames one at a time; frame 0, where every original cue is, has a seek
    of its own (the stage init 0xbf605 seeks to 0.0 first, and 0x503ee0 fires
    exactly that frame). Two limits: a clock jump over
    several frames fires each track's due entries before the next track's, and
    0x4ac330 stops at a track's first entry that is not yet due, so a reference
    listed after a later one waits for it (no original timeline has one).
    """
    events = [dict(event, track=track["index"]) for track in read_timeline(timeline)
              if track["kind"] == _FLARE_TRACK_KIND for event in track["events"] if event["opcode"] in opcodes]
    events.sort(key=lambda event: event["sourceFrame"])
    return events


def parse_flare_events(timeline: bytes) -> list[dict]:
    """Return the flare cues of a scene timeline in the game's order (listener_events).

    ``action`` is "create" for the first cue of a key, which carries the payload
    fields, and "enable" for a later cue of that key, whose other words the game
    ignores.
    """
    flares, created = [], set()
    for event in listener_events(timeline, (_FLARE_OPCODE,)):
        key, fields = unpack_flare_payload(bytes.fromhex(event["payload"]))
        flare = {"track": event["track"], "event": event["index"], "sourceFrame": event["sourceFrame"],
                 "sourceDuration": event["sourceDuration"], "key": key}
        if key in created:
            flare["action"] = "enable"
        else:
            if not all(math.isfinite(value) for name, value in fields.items() if name not in _INT_FIELDS):
                raise ValueError("Invalid SIFAC flare cue.")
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
