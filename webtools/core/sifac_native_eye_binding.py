"""Retarget verified eyelid closure and gaze intents to SIFAS member lanes."""

from collections import Counter
from heapq import heappop, heappush
import math

from . import mv_studio_timeline


_FPS = 60
_ORDINARY_BLINK = 100  # SIFAC facial_100_blink
_CLOSED_LIDS = 1       # SIFAS LiveFacial_eye_001
_CAMERA = 21
# SIFAC fixed look ordinals begin at Up and proceed through UpperLeft.
# SIFAS has no dedicated fixed pose for either lower diagonal (3 or 5).
_DIRECTIONS = {0: 31, 1: 35, 2: 33, 4: 32, 6: 34, 7: 36}
_TIMING = {"clipIn": 0., "timeScale": 1., "easeIn": 0., "easeOut": 0., "blendIn": -1., "blendOut": -1.,
           "preExtrapolationMode": 0, "postExtrapolationMode": 0, "preExtrapolationTime": 0., "postExtrapolationTime": 0.}


def _clock(audio_lead, duration):
    if (type(audio_lead) is not int or not 0 <= audio_lead <= 3_600_000 or type(duration) not in (int, float)
            or not math.isfinite(duration) or not 0 < duration <= 3600):
        raise ValueError("Choose a valid SIFAC score lead and soundtrack duration.")
    return audio_lead / 1000


def _active_gaze(commands):
    """Resolve overlap using the last active source command at each boundary."""
    starts, boundaries = {}, set()
    for row in commands:
        frame = row["sourceFrame"]
        end = frame + row["sourceDuration"]
        if end > frame:
            starts.setdefault(frame, []).append(row)
            boundaries.update((frame, end))
    active = []
    knots = sorted(boundaries)
    for start, end in zip(knots, knots[1:]):
        for row in starts.get(start, ()):
            heappush(active, (-start, -row["index"], start + row["sourceDuration"], row))
        while active and active[0][2] <= start:
            heappop(active)
        if active:
            yield active[0][3], start, end


def gaze_cues(timeline, *, audio_lead, duration):
    """Map source camera and supported fixed directions to native gaze targets.

    Transition response and actual eye orientation use the SIFAS character rig.
    An unsupported command still takes precedence over an older active command.
    """
    lead = _clock(audio_lead, duration)
    commands = [row for row in timeline["events"] if row["opcode"] == 21]
    cues, seen, unsupported = [], set(), set()
    for row, first, last in _active_gaze(commands):
        start, stop = lead + first / _FPS, min(duration, lead + last / _FPS)
        if start >= stop:
            continue
        values = row["values"]
        mode, direction = values["lookType"], values["lookParamX"]
        source = row["index"]
        target = _CAMERA if mode == 0 else _DIRECTIONS.get(direction) if mode == 2 else None
        if target is None:
            unsupported.add(source)
            continue
        seen.add(source)
        if cues and cues[-1]["sourceEvent"] == source and cues[-1]["stop"] == start:
            cues[-1]["stop"] = stop
        else:
            cues.append({"sourceEvent": source, "start": start, "stop": stop, "target": target})
    return cues, {"sourceCommands": len(commands), "boundCommands": len(seen), "nativeIntervals": len(cues),
                  "neutralCommands": 0, "unsupportedCommands": len(unsupported)}


def _blink_curve(animation):
    tracks = animation["tracks"]
    if len(tracks) != 1 or len(tracks[0]["curves"]) != 1 or animation["endFrame"] <= 0:
        raise ValueError("Choose the scalar ordinary blink morph animation.")
    keys, = tracks[0]["curves"]
    frames = [key["frame"] for key in keys]
    weights = [key["weight"] for key in keys]
    if (len(keys) < 3 or frames[0] != 0 or frames[-1] != animation["endFrame"]
            or any(a >= b for a, b in zip(frames, frames[1:])) or weights[0] != 0 or weights[-1] != 0
            or max(weights) != 1 or min(weights) < 0):
        raise ValueError("Ordinary blink needs a bounded open–closed–open scalar curve.")
    return [(frame / frames[-1], weight) for frame, weight in zip(frames, weights)]


def blink_cues(timeline, presets, animation, *, audio_lead, duration):
    """Bind full ordinary source blinks whose authored envelope leaves the curve intact."""
    lead = _clock(audio_lead, duration)
    curve = _blink_curve(animation)
    eyelids = []
    for row in sorted(timeline["events"], key=lambda event: (event["sourceFrame"], event["index"])):
        if row["opcode"] != 10:
            continue
        values = row["values"]
        if values["presetId"] not in presets:
            raise ValueError("The SIFAC facial timeline references an unknown preset.")
        components = [component for component in presets[values["presetId"]]
                      if 100 <= component["facialId"] <= 125 or component["facialId"] in (304, 305)]
        if components:
            eyelids.append((row, components))

    cues = []
    coverage = Counter(sourceEyelidCommands=len(eyelids), otherEyelidCommands=0, unsupportedBlinkCommands=0)
    for index, (row, components) in enumerate(eyelids):
        ordinary = [component for component in components if component["facialId"] == _ORDINARY_BLINK]
        if not ordinary:
            coverage["otherEyelidCommands"] += 1
            continue
        values = row["values"]
        rate = values["playbackRate"]
        if (len(components) != 1 or values["controlId"] != 100 or values["transitionIn"] or rate <= 0
                or not 0 < ordinary[0]["weight"] <= 1):
            coverage["unsupportedBlinkCommands"] += 1
            continue
        length = animation["endFrame"] / animation["fps"] / rate
        start = lead + row["sourceFrame"] / _FPS
        stop = start + length
        uninterrupted = (row["sourceDuration"] - values["transitionOut"]) / _FPS
        if index + 1 < len(eyelids):
            next_frame = eyelids[index + 1][0]["sourceFrame"]
            uninterrupted = min(uninterrupted, (next_frame - row["sourceFrame"]) / _FPS)
        if stop > duration or length > uninterrupted:
            coverage["unsupportedBlinkCommands"] += 1
            continue
        cues.append({"start": start, "stop": stop, "weight": ordinary[0]["weight"], "curve": curve})
    coverage["boundBlinkCommands"] = len(cues)
    return cues, dict(coverage)


def _bind(tracks, kind, cues, member_slot):
    binding = f"/EntryPoint/Live/Members/Member{member_slot}"
    matches = [row for row in tracks if row["kind"] == kind and row.get("binding") == binding]
    if len(matches) != 1 or matches[0]["muted"] or len(matches[0]["events"]) < len(cues):
        raise ValueError(f"The native member needs one active {kind} lane with enough existing slots.")
    track, = matches
    blink = kind == "eyes"
    expected_class = "MemberEyeClip" if blink else "MemberGazeClip"
    fields = {"index", "weight"} if blink else {"target", "weightForDirection"}
    events = []
    for index, event in enumerate(track["events"]):
        if (event["values"].get("playableClass") != expected_class
                or not (fields | _TIMING.keys()).issubset(event["editableValues"])):
            raise ValueError(f"The native {kind} lane has an incompatible clip.")
        values = {**event["values"], **_TIMING}
        if index >= len(cues):
            values["weight" if blink else "weightForDirection"] = 0.
            events.append({**event, "start": 0., "duration": 0., "values": values})
            continue
        cue = cues[index]
        duration = cue["stop"] - cue["start"]
        if blink:
            values.update(index=_CLOSED_LIDS, weight=cue["weight"], blendIn=duration)
        else:
            values.update(target=cue["target"], weightForDirection=1.)
        events.append({**event, "start": cue["start"], "duration": duration, "values": values})
    return {**track, "events": events}


def _mix_curve(curve):
    slopes = [(v1 - v0) / (t1 - t0) for (t0, v0), (t1, v1) in zip(curve, curve[1:])]
    return [{"time": time, "value": weight, "inSlope": incoming, "outSlope": outgoing,
             "tangentMode": 0, "weightedMode": 0, "inWeight": 1 / 3, "outWeight": 1 / 3}
            for (time, weight), incoming, outgoing in zip(curve, [0.] + slopes, slopes + [0.])]


def patch_timeline(raw, name, *, blinks, gaze, member_slot):
    """Replace native eye/gaze lanes and serialize ordinary blink mixer curves."""
    if type(member_slot) is not int or not 1 <= member_slot <= 12 or not (blinks or gaze):
        raise ValueError("Choose a native performer and at least one supported eye or gaze cue.")
    parsed = mv_studio_timeline.parse_timeline(raw, name)
    tracks = parsed["tracks"]
    eye = _bind(tracks, "eyes", blinks, member_slot)
    look = _bind(tracks, "gaze", gaze, member_slot)
    replacements = {track["id"]: track for track in (eye, look)}
    exported = mv_studio_timeline.export_timeline(raw, name, [replacements.get(track["id"], track) for track in tracks])
    if not blinks:
        return exported

    import UnityPy
    environment = UnityPy.load(exported)
    identity = int(eye["id"].rsplit(":", 1)[1])
    track, = [obj for obj in environment.objects if obj.path_id == identity]
    tree = track.read_typetree(check_read=True)
    for cue, clip in zip(blinks, tree["m_Clips"]):
        clip["m_BlendInCurveMode"] = 1  # Unity Timeline manual blend curve
        clip["m_MixInCurve"]["m_Curve"] = _mix_curve(cue["curve"])
    track.save_typetree(tree)
    return environment.file.save(packer="lz4")
