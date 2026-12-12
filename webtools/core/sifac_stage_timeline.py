"""Read the timing and original commands in a SIFAC stage timeline."""
import math
from struct import Struct


MAX_FILE_BYTES = 2 * 1024 * 1024
_HEADER = Struct("<4s5I")
_TRACK = Struct("<4I")
_REFERENCE = Struct("<2I")
_EVENT = Struct("<IIHHI")
_MAX_TRACKS = 128
_MAX_EVENTS = 12_000
_MAX_REFERENCES = 32_000
_MAX_SECONDS = 3600
# Op 60 sets the stage brightness B (GfxScene+0x148): listener 0x99650 -> event type 6 -> 0xc0e80 with value =
# the payload s16 (event +0x10) and target (value - 1) / 99, applied at once when the frame is 0 and faded
# otherwise. B scales gProgramParam.x (x = I + (1 - I) * B, 0x875d0) and every light colour
# (w11 + B * (w2 - w11), 0x868dc). B starts at 1.0 (+0xf18/+0xf1c/+0xf20 = 0x3f800000 at 0xbf789..0xbf7a8 and
# again at 0xc0a0d..0xc0a1d), and a fade goes from the current value to clamp(B, 0, 1). The port draws B = 1,
# which every op 60 of value 100 keeps at any frame (check_stage_brightness).
STAGE_BRIGHTNESS_OPCODE = 60
_STAGE_BRIGHTNESS = Struct("<h")


def check_stage_brightness(raw):
    """The stage brightness gate of the stage port (ANALYSIS2 2.1, A7): reject a referenced op 60 event whose value
    is not 100, because the port draws the stage at brightness B = 1 (gProgramParam (1, 1, 0, 0) and the B = 1
    light colours). Value 100 targets B = 1; B starts at 1.0, so the event holds B = 1 whether it is applied at once
    (frame 0) or faded from the current 1.0 (scene_stage 0410 / 0440 start it at frame 3). Returns the number of
    op 60 events checked.

    Call it where a song's stage is drawn by the port. ``read_timeline`` does not apply it."""
    checked = 0
    for track in read_timeline(raw):
        for event in track["events"]:
            if event["opcode"] != STAGE_BRIGHTNESS_OPCODE:
                continue
            payload = bytes.fromhex(event["payload"])
            if len(payload) < _STAGE_BRIGHTNESS.size:
                raise ValueError("Invalid SIFAC stage brightness (op 60) payload.")
            value, = _STAGE_BRIGHTNESS.unpack_from(payload)
            if value != 100:
                raise ValueError("The SIFAC timeline sets the stage brightness (op 60) to %d at frame %d; only value "
                                 "100 (brightness 1) is ported." % (value, event["sourceFrame"]))
            checked += 1
    return checked


def read_timeline(raw):
    """Read the start references and payloads without interpreting commands (the stage brightness gate is
    ``check_stage_brightness``)."""
    if not isinstance(raw, bytes) or not _HEADER.size <= len(raw) <= MAX_FILE_BYTES:
        raise ValueError("Choose a SIFAC stage timeline up to 2 MiB.")
    magic, track_count, reference_count, event_count, _, _ = _HEADER.unpack_from(raw)
    if (magic != b"BTL\0" or track_count > _MAX_TRACKS or reference_count > _MAX_REFERENCES
            or event_count > _MAX_EVENTS):
        raise ValueError("Invalid SIFAC timeline header.")
    refs_start = _HEADER.size + track_count * _TRACK.size
    events_start = refs_start + reference_count * _REFERENCE.size
    if events_start + event_count * _EVENT.size > len(raw):
        raise ValueError("Truncated SIFAC timeline tables.")

    events, position = {}, events_start
    for index in range(event_count):
        if position + _EVENT.size > len(raw):
            raise ValueError("Truncated SIFAC timeline event.")
        frame, duration, opcode, size, flags = _EVENT.unpack_from(raw, position)
        start = position + _EVENT.size
        if start + size > len(raw):
            raise ValueError("Truncated SIFAC timeline event payload.")
        events[position - events_start] = {"index": index, "sourceFrame": frame, "sourceDuration": duration,
                                         "opcode": opcode, "flags": flags, "payload": raw[start:start + size].hex()}
        position = start + size

    view = memoryview(raw)
    tracks, memberships = [], 0
    for index, (kind, source_id, count, offset) in enumerate(_TRACK.iter_unpack(view[_HEADER.size:refs_start])):
        size = count * _REFERENCE.size
        memberships += count
        if offset % _REFERENCE.size or offset + size > events_start - refs_start or memberships > _MAX_REFERENCES:
            raise ValueError("Invalid SIFAC timeline track references.")
        first = refs_start + offset
        selected, seen = [], set()
        for mark, relative in _REFERENCE.iter_unpack(view[first:first + size]):
            if relative not in events:
                raise ValueError("A SIFAC timeline track references an unknown event.")
            if mark and relative not in seen:
                selected.append(events[relative])
                seen.add(relative)
        tracks.append({"index": index, "id": source_id, "kind": kind, "events": selected})
    return tracks


def build_tracks(raw, *, track_id, first_frame, fps):
    """Place the source frame grid on the project's timeline at an explicit origin."""
    if (type(fps) not in (int, float) or not math.isfinite(fps) or not 0 < fps <= 1000
            or type(first_frame) is not int or not 0 <= first_frame <= _MAX_SECONDS * fps):
        raise ValueError("Choose a valid source frame and frame rate for the SIFAC timeline.")
    tracks = []
    for track in read_timeline(raw):
        events = []
        identity = f"{track_id}:{track['index']}"
        for command in track["events"]:
            source_frame = command["sourceFrame"]
            source_duration = command["sourceDuration"]
            end = source_frame + source_duration
            if end < first_frame or source_duration and end == first_frame:
                continue
            start = max(source_frame, first_frame)
            if (end - first_frame) / fps > _MAX_SECONDS:
                raise ValueError("The SIFAC stage timeline exceeds the editor duration limit.")
            events.append({"id": f"{identity}:{command['index']}", "label": f"SIFAC {command['opcode']}",
                           "start": (start - first_frame) / fps, "duration": (end - start) / fps,
                           "values": {key: value for key, value in command.items() if key != "index"}})
        if events:
            label = f"SIFAC {track['kind']} / {track['id']}"
            tracks.append({"id": identity, "label": label, "kind": "stage", "sourceFormat": "sifac-btlb",
                           "sourceTrack": {key: track[key] for key in ("index", "kind", "id")}, "events": events})
    if not tracks:
        raise ValueError("The selected SIFAC timeline has no events in the requested frame range.")
    if sum(len(track["events"]) for track in tracks) > _MAX_EVENTS:
        raise ValueError("The SIFAC stage timeline contains too many referenced events.")
    return tracks
