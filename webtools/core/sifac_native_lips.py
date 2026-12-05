"""Bind SIFAC lyrics timeline phonemes to an existing SIFAS member lane."""

import math
from struct import Struct

from . import sifac_stage_timeline


_EVENT = Struct("<Ii")
# SIFAC _a, _i, _i_small, _u, _e, _o, _n to SIFAS MemberLipSyncClip.AnimationIndex.
# Both source I shapes represent the same vowel. The optional I2 slot can have no clip, as in ch0009.
_PHONEMES = {1: ("A", 1), 2: ("I", 2), 3: ("I", 2), 4: ("U", 3), 5: ("E", 4), 6: ("O", 5), 7: ("N", 6)}
_TIMING = {"clipIn": 0., "timeScale": 1., "easeIn": 0., "easeOut": 0., "blendIn": -1., "blendOut": -1.,
           "preExtrapolationMode": 0, "postExtrapolationMode": 0, "preExtrapolationTime": 0., "postExtrapolationTime": 0.}


def lyrics(raw, *, performer_id, audio_lead, duration):
    """Place the original selected phoneme intervals on the original sound clock."""
    if (type(performer_id) is not int or not 1 <= performer_id <= 99 or
            type(audio_lead) is not int or not 0 <= audio_lead <= 3_600_000 or
            type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 3600):
        raise ValueError("Choose the SIFAC singer, score lead, and soundtrack duration.")
    tracks = sifac_stage_timeline.read_timeline(raw)
    personal = [row for row in tracks if row["kind"] == 15 and row["id"] == performer_id + 1]
    if len(personal) != 1:
        raise ValueError("The SIFAC lyrics timeline needs one track for the selected performer.")
    personal_commands = [row for row in personal[0]["events"] if row["opcode"] == 5]
    commands = personal_commands.copy()
    # Track 1 supplies common phonemes in gaps in a character's own lane.
    for track in tracks:
        if track["kind"] != 15 or track["id"] != 1:
            continue
        for row in track["events"]:
            start, stop = row["sourceFrame"], row["sourceFrame"] + row["sourceDuration"]
            if row["opcode"] == 5 and not any(start < cue["sourceFrame"] + cue["sourceDuration"]
                                              and cue["sourceFrame"] < stop for cue in personal_commands):
                commands.append(row)

    cues = []
    for row in sorted(commands, key=lambda row: (row["sourceFrame"], row["index"])):
        payload = bytes.fromhex(row["payload"])
        if len(payload) != _EVENT.size:
            raise ValueError("The SIFAC lyrics timeline has an invalid phoneme command.")
        shape, _ = _EVENT.unpack(payload)
        if shape not in _PHONEMES:
            raise ValueError(f"SIFAC mouth pose {shape} has no native mapping.")
        start = audio_lead / 1000 + row["sourceFrame"] / 60
        stop = min(duration, start + row["sourceDuration"] / 60)
        if stop > start:
            label, index = _PHONEMES[shape]
            cues.append({"start": start, "duration": stop - start, "label": label, "index": index})
    if not cues:
        raise ValueError("The selected performer has no phoneme cues during this MV.")
    return cues


def bind_native_track(tracks, cues, *, member_slot):
    """Apply cue timings on a native MemberLipSyncTrack using its own playable assets."""
    binding = f"/EntryPoint/Live/Members/Member{member_slot}"
    matches = [track for track in tracks if track["kind"] == "mouth" and track.get("binding") == binding]
    if len(matches) != 1:
        raise ValueError("The native timeline needs one lip-sync track bound to the selected member.")
    track, = matches
    slots = track["events"]
    if len(slots) < len(cues):
        raise ValueError("The native lip-sync track needs enough clip slots for every source phoneme.")
    events = []
    for position, event in enumerate(slots):
        if (event["values"].get("playableClass") != "MemberLipSyncClip"
                or not {*_TIMING, "paramName", "index", "weight"}.issubset(event["editableValues"])):
            raise ValueError("The native lip-sync track has an incompatible clip.")
        values = {**event["values"], **_TIMING, "paramName": "a"}
        if position < len(cues):
            cue = cues[position]
            values.update(index=cue["index"], weight=1.)
            events.append({**event, **{key: cue[key] for key in ("start", "duration", "label")}, "values": values})
        else:
            events.append({**event, "start": 0., "duration": 0., "values": {**values, "weight": 0.}})
    return {**track, "muted": False, "events": events}
