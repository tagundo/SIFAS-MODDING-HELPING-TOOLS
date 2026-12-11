"""Bind SIFAC lyrics timeline phonemes to an existing SIFAS member lane."""

from hashlib import sha256
import math
from struct import Struct

from . import sifac_performer_lanes, sifac_stage_timeline


_EVENT = Struct("<Ii")
# SIFAC _a, _i, _i_small, _u, _e, _o, _n to SIFAS MemberLipSyncClip.AnimationIndex.
# Both source I shapes represent the same vowel. The optional I2 slot can have no clip, as in ch0009.
_PHONEMES = {1: ("A", 1), 2: ("I", 2), 3: ("I", 2), 4: ("U", 3), 5: ("E", 4), 6: ("O", 5), 7: ("N", 6)}
_TIMING = {"clipIn": 0., "timeScale": 1., "easeIn": 0., "easeOut": 0., "blendIn": -1., "blendOut": -1.,
           "preExtrapolationMode": 0, "postExtrapolationMode": 0, "preExtrapolationTime": 0., "postExtrapolationTime": 0.}
_EASE_FIELDS = ("easeIn", "easeOut")
_JOIN_FIELDS = ("easeInStart", "easeOutEnd")
_JOIN_PLAN = "sifac-lip-plan/3"
# The game plays the lyrics timeline 180 ms ahead of the song clock: the character listener stores 0xb4 at +0x8c
# (eboot 0x9b164) and seeks its +0x388 player to t + 0xb4 ms (0x9b35d, 0x9b3c2) while +0x360 gets t (R9: the
# +0x388 player is the op 5 lyrics timeline). So each phoneme starts and ends 180 ms before its frame time.
SOURCE_PHONEME_LEAD_MS = 180


def _default_lane(performer_id):
    return sifac_performer_lanes.performer_lanes(performer_id)[1]


def _personal_lane(performer_id, lyrics_lane):
    lane = _default_lane(performer_id) if lyrics_lane is None else lyrics_lane
    if type(lane) is not int or not 2 <= lane <= 100:
        raise ValueError("Choose a SIFAC personal lyrics lane from 2 to 100.")
    return lane


def lyrics(raw, *, performer_id, audio_lead, duration, lyrics_lane=None, phoneme_lead_ms=0):
    """Place the original selected phoneme intervals on the original sound clock.

    ``phoneme_lead_ms`` (default 0, the unchanged clock) moves every phoneme earlier by that many milliseconds;
    SOURCE_PHONEME_LEAD_MS (180) is the game's own lead. A cue moved before the soundtrack start begins at 0.
    """
    _default_lane(performer_id)
    if (type(audio_lead) is not int or not 0 <= audio_lead <= 3_600_000 or
            type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 3600):
        raise ValueError("Choose the SIFAC singer, score lead, and soundtrack duration.")
    if type(phoneme_lead_ms) is not int or not 0 <= phoneme_lead_ms <= 1000:
        raise ValueError("Choose a phoneme lead from 0 to 1000 ms.")
    lane = _personal_lane(performer_id, lyrics_lane)
    tracks = sifac_stage_timeline.read_timeline(raw)
    personal = [row for row in tracks if row["kind"] == 15 and row["id"] == lane]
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
        start = (audio_lead - phoneme_lead_ms) / 1000 + row["sourceFrame"] / 60
        stop = min(duration, start + row["sourceDuration"] / 60)
        start = max(0., start) if phoneme_lead_ms else start
        if stop > start:
            label, index = _PHONEMES[shape]
            cues.append({"start": start, "duration": stop - start, "label": label, "index": index,
                         "sourceShape": shape, "sourceFrame": row["sourceFrame"],
                         "sourceDurationFrames": row["sourceDuration"]})
    if not cues:
        raise ValueError("The selected performer has no phoneme cues during this MV.")
    return cues


def _clip_weight(weight):
    if type(weight) not in (int, float) or not 0 <= weight <= 1:
        raise ValueError("The native lip-sync clip weight must be a number from 0 to 1.")
    return float(weight)


def _cue_envelope(cue, duration):
    if not any(field in cue for field in _EASE_FIELDS):
        return {}
    incoming, outgoing = (cue.get(field, 0.) for field in _EASE_FIELDS)
    if (type(duration) not in (int, float) or not 0 < duration <= 3600
            or any(type(value) not in (int, float) or not 0 <= value <= duration + 1e-12
                   for value in (incoming, outgoing)) or incoming + outgoing > duration + 1e-12):
        raise ValueError("The native lip-sync ease durations must fit inside the source cue.")
    # A duration computed as stop minus start can lose a few bits at later song times.
    incoming = min(float(incoming), duration)
    return {"easeIn": incoming, "easeOut": min(float(outgoing), max(0., duration - incoming))}


def _join_endpoints(row, envelope):
    endpoints = {}
    for field, ease in zip(_JOIN_FIELDS, _EASE_FIELDS):
        if field not in row:
            continue
        value = row[field]
        if type(value) not in (int, float) or not 0 <= value <= 1 or envelope.get(ease, 0.) <= 0:
            raise ValueError("A lip-sync join endpoint must be between zero and one and have a positive ease duration.")
        endpoints[field] = float(value)
    return endpoints


def _validate_cue_joins(cues):
    message = "Lip-sync joins must pair both endpoints of touching cues with the same original mouth shape."
    if cues and ("easeInStart" in cues[0] or "easeOutEnd" in cues[-1]):
        raise ValueError(message)
    for left, right in zip(cues, cues[1:]):
        outgoing, incoming = "easeOutEnd" in left, "easeInStart" in right
        if not (outgoing or incoming):
            continue
        if (not outgoing or not incoming or left["sourceShape"] != right["sourceShape"]
                or left["index"] != right["index"]
                or min(left["sourceDurationFrames"], right["sourceDurationFrames"], left["duration"], right["duration"]) <= 0
                or left["sourceFrame"] + left["sourceDurationFrames"] != right["sourceFrame"]
                or not math.isclose(left["start"] + left["duration"], right["start"], rel_tol=0., abs_tol=1e-12)):
            raise ValueError(message)


def apply_calibrated_plan(cues, plan, *, lyrics_raw, performer_id, audio_lead, duration, lyrics_lane=None):
    """Verify a Noesis calibration against the original cues before using its weights and eases."""
    if not isinstance(plan, dict) or plan.get("schema") not in ("sifac-lip-plan/1", "sifac-lip-plan/2", _JOIN_PLAN):
        raise ValueError("Choose a supported SIFAC lip-sync calibration plan.")
    _default_lane(performer_id)
    if (not isinstance(lyrics_raw, bytes) or plan.get("lyricsSha256") != sha256(lyrics_raw).hexdigest()
            or type(plan.get("performerId")) is not int or plan["performerId"] != performer_id
            or type(plan.get("audioLeadMs")) is not int or plan["audioLeadMs"] != audio_lead
            or type(plan.get("durationSeconds")) not in (int, float) or plan["durationSeconds"] != duration
            or not 0 < plan["durationSeconds"] <= 3600):
        raise ValueError("The lip-sync plan does not match the selected lyrics, performer, score lead, and duration.")
    lane = _personal_lane(performer_id, lyrics_lane)
    plan_lane = plan.get("lyricsLane", _default_lane(performer_id))
    if type(plan_lane) is not int or plan_lane != lane:
        raise ValueError("The lip-sync plan does not match the selected personal lyrics lane.")

    calibration = plan.get("calibration")
    if not isinstance(calibration, dict):
        raise ValueError("The lip-sync plan needs calibration provenance.")
    digest, songs = calibration.get("sha256"), calibration.get("songs")
    if (not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest)
            or not isinstance(songs, list) or not songs
            or any(not isinstance(song, str) or len(song) != 4 or not song.isascii() or not song.isdecimal()
                   for song in songs)):
        raise ValueError("The lip-sync plan needs a calibration digest and original song IDs.")

    weights = plan.get("cueWeights")
    if not isinstance(weights, list) or len(weights) != len(cues):
        raise ValueError("The lip-sync plan must include one weight for every source cue.")
    schema = plan["schema"]
    calibrated = []
    for cue, row in zip(cues, weights):
        if not isinstance(row, dict) or any(type(row.get(field)) is not int or row[field] != cue.get(field)
                                             for field in ("sourceShape", "sourceFrame", "sourceDurationFrames")):
            raise ValueError("The lip-sync plan does not match the original cue order and source frames.")
        if schema != _JOIN_PLAN and any(field in row for field in _JOIN_FIELDS):
            raise ValueError("Lip-sync joins require a version 3 calibration plan.")
        envelope = _cue_envelope(row, cue["duration"]) if schema != "sifac-lip-plan/1" else {}
        endpoints = _join_endpoints(row, envelope) if schema == _JOIN_PLAN else {}
        calibrated.append({**cue, "weight": _clip_weight(row.get("weight")), **envelope, **endpoints})
    if schema == _JOIN_PLAN:
        _validate_cue_joins(calibrated)
    return calibrated


def bind_native_track(tracks, cues, *, member_slot):
    """Apply cues and optional clip weights/eases using the native track's own playables."""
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
            values.update(index=cue["index"], weight=_clip_weight(cue.get("weight", 1.)),
                          **_cue_envelope(cue, cue["duration"]))
            events.append({**event, **{key: cue[key] for key in ("start", "duration", "label")}, "values": values})
        else:
            events.append({**event, "start": 0., "duration": 0., "values": {**values, "weight": 0.}})
    return {**track, "muted": False, "events": events}


def export_native_track(raw, name, parsed, cues, *, member_slot):
    """Bind and serialize the existing member lane, including explicitly authored ease curves."""
    from . import mv_studio_timeline

    bound = bind_native_track(parsed["tracks"], cues, member_slot=member_slot)
    tracks = [bound if track["id"] == bound["id"] else track for track in parsed["tracks"]]
    slots = [(bound["id"], index, cue.get("easeInStart", 0.), cue.get("easeOutEnd", 0.))
             for index, cue in enumerate(cues) if any(field in cue for field in _EASE_FIELDS)]
    tracks = mv_studio_timeline.prepare_tracks(raw, name, tracks, parsed["tracks"])
    raw = mv_studio_timeline._rewrite_timeline(raw, parsed, {**parsed, "tracks": tracks}, lip_curve_slots=slots)
    return raw, bound
