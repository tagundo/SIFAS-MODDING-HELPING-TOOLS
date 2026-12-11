"""Report the SIFAC camera-listener ops of a song that the SIFAS port does not reproduce (report only).

The kind-0 track listener of a scene timeline (0xc1c50, jump table over ops
100-136) handles, besides depth of field:

- op 100 creates a flare (0xc2268) or re-enables one with the same key; see
  sifac_stage_flare for the fields.
- op 101 fades a flare out: payload key, then a float time (0xc1d3c -> 0x83c60);
  a time of 0 or less deactivates it at once (0x244490).
- op 130 sets the near clip plane of cameras 0 and 1 to its float (event
  +0x10, 0xc21ad -> 0xb6e70; 0 or less gives 0.1); op 131 resets both to 0.1
  (0xc21da). The default is 0.1 (scene init 0x857d0).
- op 135 and op 136 set and clear the stage flag +0xf51 (0xc221f, 0xc222b),
  which locks the player's camera mode to the director camera. The flag starts
  at 1 (constructor 0xbef33), so the first op 135 of a song changes nothing.

census_source_ops reads every kind-0 track of the given timelines and returns
typed findings. It never refuses a song and never raises on a timeline's
content; a timeline that cannot be read becomes a ``timelineUnreadable``
finding. It raises ValueError only for invalid arguments.

Finding kinds (``status`` in brackets):

- flareFadeOut [warning]: an op 101. No original song has one.
- flareUnknownParameters [warning]: an op 100 that creates a flare whose
  payload differs from both SHIPPED_FLARE_PARAMETERS sets (or has the wrong
  size).
- flareNotAtFrameZero [warning]: an op 100 after frame 0. Every original cue
  is at frame 0.
- flare [notImplemented, or approximate with flare_carrier="stock"]: one per
  created flare. The stock SIFAS LiveFlareTrack is a post-process radial mask,
  so it only approximates the two camera-locked texture bands.
- flareColorFallback [warning]: with a stage chosen, a flare key whose colour
  is not the environment's own entry for that key: the row's first entry (env
  10, 19 and 20 have no key 1: stage 19 key 1 gets 808080) or opaque white
  (no environment row: stage 112 and 312).
- nearClipValue [warning]: an op 130 whose value is not the float32 0.01 that
  every original op 130 holds.
- nearClipUnpaired [warning]: an op 130 window that no op 131 closes.
- nearClipWindow [notImplemented]: each op 130 -> op 131 window; SIFAS changes
  the near plane only through Camera.nearClipPlane and the port does not
  animate it. A window starts at its first op 130 (a later op 130 before the
  op 131 is checked for its value only); an op 131 with no open window
  restores the default and is not reported.
- cameraModeLock [notApplicable]: every op 135 and op 136; SIFAS has only the
  director camera, which is SIFAC's locked state.
- timelineUnreadable [warning]: a timeline read_timeline rejects.

Census of the 130 original song pacs (research r12): op 100 254 times in 127
songs, all at frame 0, in the two shipped sets; op 101 never; op 130 and op 131
5 times each in 1120, 1310, 1510 and 1550, every value 0.01; op 135 253 and
op 136 127 times, each in 126 songs.

Events of one timeline are taken in source-frame order, then track and event
order; the game's order for equal frames is unverified, and no original song
has two of these ops on one frame.
"""

from collections.abc import Mapping
from struct import Struct

from . import sifac_stage_flare
from .sifac_stage_timeline import read_timeline


OPCODES = (100, 101, 130, 131, 135, 136)
_TRACK_KIND = 0
_FLARE, _FLARE_FADE, _NEAR_SET, _NEAR_RESET, _LOCK, _UNLOCK = OPCODES
_F32 = Struct("<f")
_KEY_TIME = Struct("<if")
SHIPPED_NEAR_CLIP = bytes.fromhex("0ad7233c")  # float32 0.01
DEFAULT_NEAR_CLIP = _F32.unpack(_F32.pack(0.1))[0]
_SHIPPED_FLARES = {key: sifac_stage_flare.pack_flare_payload(key, fields)
                   for key, fields in sifac_stage_flare.SHIPPED_FLARE_PARAMETERS.items()}

WARNING = "warning"
NOT_IMPLEMENTED = "notImplemented"
NOT_APPLICABLE = "notApplicable"
APPROXIMATE = "approximate"
_FLARE_CARRIERS = {None: NOT_IMPLEMENTED, "stock": APPROXIMATE}

_NOTES = {
    "flareFadeOut": "op 101 fades the flare out (0x83c60); no original song uses it and the port has no fade-out.",
    "flareUnknownParameters": "The flare payload is neither shipped set; the port is built for those two.",
    "flareNotAtFrameZero": "Every original flare starts at frame 0; this one starts later.",
    "flareNotImplemented": "The port draws no flare for this source record.",
    "flareApproximate": "The stock LiveFlareTrack is a post-process radial mask; SIFAC draws a camera-locked "
                        "texture band (additive or alpha), so the port only approximates it.",
    "flareColorFallback": "The game falls back for this key on this stage's environment (0x23b970).",
    "nearClipValue": "Every original op 130 sets near 0.01.",
    "nearClipUnpaired": "No op 131 resets near to 0.1 after this op 130; the near plane stays set.",
    "nearClipWindow": "The near plane changes inside this window; the port keeps the default near.",
    "cameraModeLock": "Locks or unlocks the player camera mode; SIFAS has only the director camera.",
    "timelineUnreadable": "read_timeline rejects this timeline, so its ops are not counted.",
}


def _f32(payload):
    return _F32.unpack_from(payload)[0] if len(payload) >= _F32.size else None


def _items(timelines):
    pairs = list(timelines.items() if isinstance(timelines, Mapping) else timelines)
    for pair in pairs:
        if (not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], str)
                or not isinstance(pair[1], (bytes, bytearray))):
            raise ValueError("Give the SIFAC timelines as names and bytes.")
    return [(name, bytes(raw)) for name, raw in pairs]


def _finding(kind, status, file, event=None, note=None, **detail):
    out = {"kind": kind, "status": status, "file": file}
    if event is not None:
        out.update(track=event["track"], event=event["index"], opcode=event["opcode"],
                   sourceFrame=event["sourceFrame"])
    out.update(detail)
    out["note"] = _NOTES[note or kind]
    return out


def _events(raw):
    """The kind-0 events of the census ops in source-frame, track and event order."""
    events = [dict(event, track=track["index"]) for track in read_timeline(raw) if track["kind"] == _TRACK_KIND
              for event in track["events"] if event["opcode"] in OPCODES]
    return sorted(events, key=lambda event: (event["sourceFrame"], event["track"], event["index"]))


def _timeline_findings(name, raw, flare_status, counts, keys):
    findings = []
    try:
        events = _events(raw)
    except ValueError as error:
        return [_finding("timelineUnreadable", WARNING, name, error=str(error))]
    created, window = set(), None
    for event in events:
        op = event["opcode"]
        counts[op] += 1
        payload = bytes.fromhex(event["payload"])
        if op == _FLARE:
            if event["sourceFrame"] != 0:
                findings.append(_finding("flareNotAtFrameZero", WARNING, name, event))
            key = int.from_bytes(payload[:4], "little", signed=True) if len(payload) >= 4 else None
            if key in created:
                continue
            created.add(key)
            if key is not None:
                keys.append(key)
            if payload != _SHIPPED_FLARES.get(key):
                detail = {"payload": payload.hex()}
                if len(payload) == len(_SHIPPED_FLARES[0]):
                    detail["fields"] = sifac_stage_flare.unpack_flare_payload(payload)[1]
                findings.append(_finding("flareUnknownParameters", WARNING, name, event, key=key, **detail))
            findings.append(_finding("flare", flare_status, name, event, key=key,
                                     note="flareApproximate" if flare_status == APPROXIMATE
                                     else "flareNotImplemented"))
        elif op == _FLARE_FADE:
            detail = dict(zip(("key", "fadeOut"), _KEY_TIME.unpack_from(payload))) if len(payload) >= 8 else {}
            findings.append(_finding("flareFadeOut", WARNING, name, event, payload=payload.hex(), **detail))
        elif op == _NEAR_SET:
            value = _f32(payload)
            if payload[:4] != SHIPPED_NEAR_CLIP:
                effective = DEFAULT_NEAR_CLIP if value is not None and value <= 0 else value
                findings.append(_finding("nearClipValue", WARNING, name, event, value=value,
                                         effectiveNear=effective, payload=payload.hex()))
            if window is None:
                window = {"event": event, "value": value}
        elif op == _NEAR_RESET:
            if window is not None:
                findings.append(_finding("nearClipWindow", NOT_IMPLEMENTED, name, window["event"],
                                         startFrame=window["event"]["sourceFrame"], endFrame=event["sourceFrame"],
                                         value=window["value"]))
                window = None
        else:
            findings.append(_finding("cameraModeLock", NOT_APPLICABLE, name, event, locked=op == _LOCK))
    if window is not None:
        findings.append(_finding("nearClipUnpaired", WARNING, name, window["event"], value=window["value"]))
        findings.append(_finding("nearClipWindow", NOT_IMPLEMENTED, name, window["event"],
                                 startFrame=window["event"]["sourceFrame"], endFrame=None, value=window["value"]))
    return findings


def census_source_ops(timelines, *, stage_id=None, stage_datas=None, camera_env_datas=None,
                      flare_carrier=None) -> dict:
    """Count and classify the ops 100, 101, 130, 131, 135 and 136 of one song.

    ``timelines`` maps each timeline's name to its bytes (a mapping, or name and
    bytes pairs), for example every .btlb of the song's timeline.pac. The flare
    colour check runs only when ``stage_id`` is given, and then needs
    ``stage_datas`` (stage_datas.bin) and ``camera_env_datas``
    (camera_env_datas.bin). ``flare_carrier`` states how the port draws the
    flares: None (not at all) or "stock" (the stock LiveFlareTrack).

    Returns ``opCounts`` (op -> kind-0 events read), ``flareKeys`` (created keys
    in playback order), ``colorChecked`` and ``findings``.
    """
    if flare_carrier not in _FLARE_CARRIERS:
        raise ValueError('Choose the flare carrier None or "stock".')
    if stage_id is not None and (stage_datas is None or camera_env_datas is None):
        raise ValueError("Give stage_datas and camera_env_datas with the SIFAC stage.")
    counts = dict.fromkeys(OPCODES, 0)
    keys, findings = [], []
    for name, raw in _items(timelines):
        findings += _timeline_findings(name, raw, _FLARE_CARRIERS[flare_carrier], counts, keys)
    if stage_id is not None and keys:
        unique = list(dict.fromkeys(keys))
        resolved = sifac_stage_flare.resolve_flare_colors(stage_id, unique, stage_datas=stage_datas,
                                                          camera_env_datas=camera_env_datas)
        for color in resolved["colors"]:
            if color["source"] != "key":
                findings.append({"kind": "flareColorFallback", "status": WARNING, "stageId": stage_id,
                                 "envId": resolved["envId"], "key": color["key"], "source": color["source"],
                                 "rgba": color["rgba"], "note": _NOTES["flareColorFallback"]})
    return {"opCounts": counts, "flareKeys": keys, "colorChecked": stage_id is not None, "findings": findings}
