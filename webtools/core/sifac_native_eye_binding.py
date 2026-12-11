"""Retarget verified eyelid closure and gaze intents to SIFAS member lanes."""

from collections import Counter
from heapq import heappop, heappush
import math

from . import mv_studio_timeline
from .sifac_native_face import gaze_speed


_FPS = 60
_ORDINARY_BLINK = 100  # SIFAC facial_100_blink
_CLOSED_LIDS = 1       # SIFAS LiveFacial_eye_001
_CAMERA = 21
# SIFAC fixed look ordinals begin at Up and proceed through UpperLeft.
# SIFAS has no dedicated fixed pose for either lower diagonal (3 or 5).
_DIRECTIONS = {0: 31, 1: 35, 2: 33, 4: 32, 6: 34, 7: 36}

# Opt-in source rules. Nothing below changes the output unless its option is chosen.
#
# Character command ends fire 180 ms early: the listener stores 0xb4 at +0x8c (eboot 0x9b164) and its per-lane
# end check compares the end frame with frames(now + [+0x8c]) (0x9b7df, 0xc3a50 = ms * 60 / 1000). Each lane
# keeps one end slot per command kind, overwritten by every start: op 21 at +0xc0 (0x9c46d), op 20 at +0xc4
# (0x9c3b7), op 22 at +0xc8 (0x9c259). So the last started command of a kind ends the window, at its own end.
SOURCE_END_ADVANCE_FRAMES = 180 * _FPS / 1000
# SIFAS GazingTarget Member1..12 is the stage member array index + 1 (LiveMemberEyeContact.Initialize).
_MEMBER_TARGETS = range(1, 13)
# SIFAC lower diagonals as two SIFAS direction clips. The ring table at eboot 0x5e41f0 gives every diagonal a
# full unit on both axes, like the cardinals, so each clip keeps the full weight. 3 lies between 2 (Left) and
# 4 (Down), 5 between 4 (Down) and 6 (Right), under the ordinal-to-side assumption of _DIRECTIONS.
_LOWER_DIAGONALS = {3: (33, 32), 5: (32, 34)}
# SIFAS keeps two gaze TimelineClipData per member (ctor 0x2999154 allocates 2); a third target is dropped.
_GAZE_TARGET_SLOTS = 2
# The gaze turns off with the 0.34 factor (0x29cca -> 0x29cd2), and an op 22 end sets weight 1.0 with speed
# code 0 (0x9b9a4 -> 0xb8f50 -> 0xb9c80 -> 0x29d10), which is 0.34 as well.
_RETURN_SPEED = gaze_speed(0)
# A gaze ease stops at this residual of the exponential approach and then settles at once.
GAZE_SETTLE_RESIDUAL = .01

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


def _source_windows(commands, advance):
    """Resolve windows as the eboot does: each start takes the lane's end slot, and the end fires early."""
    rows = sorted(commands, key=lambda row: (row["sourceFrame"], row["index"]))
    for position, row in enumerate(rows):
        first = row["sourceFrame"]
        last = first + row["sourceDuration"] - advance
        if position + 1 < len(rows):
            last = min(last, rows[position + 1]["sourceFrame"])
        if last > first:
            yield row, first, last


def _windows(commands, source_timing):
    if source_timing:
        return list(_source_windows(commands, SOURCE_END_ADVANCE_FRAMES))
    return list(_active_gaze(commands))


def _member_targets(member_targets):
    if member_targets is None:
        return None
    if (not isinstance(member_targets, dict) or not member_targets
            or any(type(key) is not int or not 1 <= key <= 11 or type(value) is not int or value not in _MEMBER_TARGETS
                   for key, value in member_targets.items())):
        raise ValueError("Map each SIFAC look target (facial track ID 1 to 11) to a SIFAS Member1 to Member12 target.")
    return dict(member_targets)


def _spans(segments):
    """Merge touching (row, first, last) segments into on-spans of the command kind."""
    spans = []
    for row, first, last in segments:
        if spans and spans[-1][1] == first:
            spans[-1][1] = last
        else:
            spans.append([first, last])
    return spans


def _speed_events(gaze_segments, control_segments):
    """(frame, order, speed) changes of the source gaze smoothing factor."""
    events = []
    for first, last in _spans(gaze_segments):
        events.append((last, 0, -1, _RETURN_SPEED))
    for row, first, last in gaze_segments:
        if not any(prior_last == first for _, _, prior_last in gaze_segments) and first == row["sourceFrame"]:
            events.append((first, 1, row["index"], gaze_speed(row["values"]["speed"])))
    for first, last in _spans(control_segments):
        events.append((last, 0, -1, _RETURN_SPEED))
    for row, first, last in control_segments:
        if first == row["sourceFrame"]:
            events.append((first, 1, row["index"], gaze_speed(row["values"]["speed"])))
    return sorted(events, key=lambda event: event[:3])


def _speed_at(events, frame):
    speed = _RETURN_SPEED
    for when, _, _, value in events:
        if when > frame:
            break
        speed = value
    return speed


def settle_frames(speed):
    """60 Hz updates for cur += (target - cur) * speed to come within GAZE_SETTLE_RESIDUAL of the target."""
    if speed >= 1:
        return 0
    return math.ceil(math.log(GAZE_SETTLE_RESIDUAL) / math.log(1 - speed))


def _approach_curve(speed, length, *, falling):
    """Normalized mix curve keys of the exponential approach sampled at each 60 Hz update."""
    count = int(length * _FPS + 1e-9)
    times = [frame / _FPS for frame in range(count + 1)]
    if length - times[-1] > 1e-9:
        times.append(length)
    else:
        times[-1] = length
    remaining = [(1 - speed) ** (time * _FPS) for time in times]
    return [(time / length, rest if falling else 1 - rest) for time, rest in zip(times, remaining)]


def _apply_speed(intervals, events, duration):
    coverage = Counter(crossfades=0, hardCuts=0, easedStarts=0, easedReturns=0)
    for position, interval in enumerate(intervals):
        previous = intervals[position - 1] if position else None
        speed = _speed_at(events, interval["first"])
        frames = settle_frames(speed)
        if previous is not None and previous["last"] == interval["first"]:
            if not frames:
                continue
            if len(set(previous["targets"]) | set(interval["targets"])) > _GAZE_TARGET_SLOTS:
                coverage["hardCuts"] += 1
                continue
            length = min(frames / _FPS, interval["stop"] - interval["start"])
            previous["timing"]["blendOut"] = length
            previous["mixOutCurve"] = _approach_curve(speed, length, falling=True)
            previous["stop"] += length
            interval["timing"]["blendIn"] = length
            interval["mixInCurve"] = _approach_curve(speed, length, falling=False)
            coverage["crossfades"] += 1
            continue
        if previous is not None:
            _ease_out(previous, events, interval["start"], coverage)
        if frames:
            length = min(frames / _FPS, interval["stop"] - interval["start"])
            interval["timing"]["easeIn"] = length
            interval["mixInCurve"] = _approach_curve(speed, length, falling=False)
            coverage["easedStarts"] += 1
    if intervals:
        _ease_out(intervals[-1], events, duration, coverage)
    return coverage


def _ease_out(interval, events, limit, coverage):
    speed = _speed_at(events, interval["last"])
    length = min(settle_frames(speed) / _FPS, limit - interval["stop"])
    if length > 0:
        interval["timing"]["easeOut"] = length
        interval["mixOutCurve"] = _approach_curve(speed, length, falling=True)
        interval["stop"] += length
        coverage["easedReturns"] += 1


def gaze_cues(timeline, *, audio_lead, duration, weights=False, member_targets=None, lower_diagonals=False,
              speed=False, source_timing=False):
    """Map source camera and supported fixed directions to native gaze targets.

    Transition response and actual eye orientation use the SIFAS character rig.
    An unsupported command still takes precedence over an older active command.

    Every option is off by default and leaves the output unchanged when off:

    - ``weights``: op 22 scales the gaze to min(value / 100, 1) as ``weightForDirection`` (the eboot multiplies the
      eye angle by value / 100, 0xb9c80 -> eye +0x60; SIFAS caps a target's rate at 1.0, so values above 100 are
      clamped). Outside op 22 windows the weight is 1.0, as at an op 22 end.
    - ``member_targets``: {SIFAC look target: SIFAS GazingTarget MemberN} for op 21 lookType 1. The look target is
      the looked-at performer's facial track ID (lane - 1; 0x9c634 -> 0x1eae0). Whether SIFAS MemberN is formation
      slot N is unverified, so the caller states the map. Unmapped targets and the performer's own track stay
      unsupported.
    - ``lower_diagonals``: directions 3 and 5 become two overlapping SIFAS clips (Left + Down, Down + Right).
      SIFAS keeps at most two gaze targets per member per frame, so such a pair is never crossfaded.
    - ``speed``: approximate the source exponential gaze smoothing (cur += (target - cur) * speed per update,
      0x2a8f4; 1.0, 0.08 or 0.34 from the speed codes) with Timeline eases and crossfades whose mix curves sample
      that approach at 60 Hz until GAZE_SETTLE_RESIDUAL remains, which then settles at once. A gaze change between
      touching intervals becomes a crossfade when both sides fit in two target slots, otherwise a hard cut. The
      approach after a gaze or op 22 end uses 0.34. Unproven: one update per 60 Hz frame, and that SIFAS direction
      clips respond linearly to the clip weight like the SIFAC eye angle.
    - ``source_timing``: resolve overlapping op 21 / op 22 commands with the source end slots and fire their ends
      180 ms early (SOURCE_END_ADVANCE_FRAMES).
    """
    lead = _clock(audio_lead, duration)
    member_targets = _member_targets(member_targets)
    extended = weights or member_targets is not None or lower_diagonals or speed or source_timing
    commands = [row for row in timeline["events"] if row["opcode"] == 21]
    controls = [row for row in timeline["events"] if row["opcode"] == 22] if weights or speed else []
    segments = _windows(commands, source_timing)
    control_segments = _windows(controls, source_timing)
    own_track = timeline.get("id")
    intervals, seen, unsupported = [], set(), set()
    extra = Counter()
    for row, first, last in segments:
        if weights:
            knots = sorted({first, last} | {point for _, a, b in control_segments for point in (a, b)
                                             if first < point < last})
            pieces = []
            for a, b in zip(knots, knots[1:]):
                value = next((control["values"]["eyeControlValue"] for control, c0, c1 in control_segments
                              if c0 <= a < c1), None)
                pieces.append((a, b, 1. if value is None else min(value / 100, 1.)))
        else:
            pieces = [(first, last, None)]
        for piece_first, piece_last, weight in pieces:
            start, stop = lead + piece_first / _FPS, min(duration, lead + piece_last / _FPS)
            if start >= stop:
                continue
            values = row["values"]
            mode, direction = values["lookType"], values["lookParamX"]
            source = row["index"]
            if mode == 0:
                targets = (_CAMERA,)
            elif mode == 2 and direction in _DIRECTIONS:
                targets = (_DIRECTIONS[direction],)
            elif mode == 2 and lower_diagonals and direction in _LOWER_DIAGONALS:
                targets = _LOWER_DIAGONALS[direction]
                extra["lowerDiagonalCommands"] += source not in seen
            elif mode == 1 and member_targets is not None and values["lookTarget"] != own_track \
                    and values["lookTarget"] in member_targets:
                targets = (member_targets[values["lookTarget"]],)
                extra["memberCommands"] += source not in seen
            else:
                targets = None
            if targets is None:
                unsupported.add(source)
                continue
            seen.add(source)
            if (intervals and intervals[-1]["sourceEvent"] == source and intervals[-1]["stop"] == start
                    and intervals[-1]["weight"] == weight):
                intervals[-1]["stop"] = stop
                intervals[-1]["last"] = piece_last
            else:
                intervals.append({"sourceEvent": source, "start": start, "stop": stop, "targets": targets,
                                  "weight": weight, "first": piece_first, "last": piece_last, "timing": {}})
    coverage = {"sourceCommands": len(commands), "boundCommands": len(seen), "nativeIntervals": len(intervals),
                "neutralCommands": 0, "unsupportedCommands": len(unsupported)}
    if not extended:
        return [{"sourceEvent": interval["sourceEvent"], "start": interval["start"], "stop": interval["stop"],
                 "target": interval["targets"][0]} for interval in intervals], coverage

    if speed:
        extra.update(_apply_speed(intervals, _speed_events(segments, control_segments), duration))
    cues = []
    for interval in intervals:
        for target in interval["targets"]:
            cue = {"sourceEvent": interval["sourceEvent"], "start": interval["start"], "stop": interval["stop"],
                   "target": target, "weightForDirection": 1. if interval["weight"] is None else interval["weight"]}
            if interval["timing"]:
                cue["timing"] = dict(interval["timing"])
            for field in ("mixInCurve", "mixOutCurve"):
                if field in interval:
                    cue[field] = interval[field]
            cues.append(cue)
    coverage.update({"nativeClips": len(cues), "lowerDiagonalCommands": extra["lowerDiagonalCommands"],
                     "memberCommands": extra["memberCommands"], "weightCommands": len(controls) if weights else 0})
    if speed:
        coverage.update({key: extra[key] for key in ("crossfades", "hardCuts", "easedStarts", "easedReturns")})
    return cues, coverage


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
            values.update(target=cue["target"], weightForDirection=cue.get("weightForDirection", 1.))
            values.update(cue.get("timing", {}))
        events.append({**event, "start": cue["start"], "duration": duration, "values": values})
    return {**track, "events": events}


def _mix_curve(curve):
    slopes = [(v1 - v0) / (t1 - t0) for (t0, v0), (t1, v1) in zip(curve, curve[1:])]
    return [{"time": time, "value": weight, "inSlope": incoming, "outSlope": outgoing,
             "tangentMode": 0, "weightedMode": 0, "inWeight": 1 / 3, "outWeight": 1 / 3}
            for (time, weight), incoming, outgoing in zip(curve, [0.] + slopes, slopes + [0.])]


def patch_timeline(raw, name, *, blinks, gaze, member_slot):
    """Replace native eye/gaze lanes and serialize ordinary blink mixer curves.

    Gaze cues with mixInCurve / mixOutCurve (gaze_cues speed option) get those Timeline mix curves.
    """
    if type(member_slot) is not int or not 1 <= member_slot <= 12 or not (blinks or gaze):
        raise ValueError("Choose a native performer and at least one supported eye or gaze cue.")
    parsed = mv_studio_timeline.parse_timeline(raw, name)
    tracks = parsed["tracks"]
    eye = _bind(tracks, "eyes", blinks, member_slot)
    look = _bind(tracks, "gaze", gaze, member_slot)
    replacements = {track["id"]: track for track in (eye, look)}
    exported = mv_studio_timeline.export_timeline(raw, name, [replacements.get(track["id"], track) for track in tracks])
    curved_gaze = any("mixInCurve" in cue or "mixOutCurve" in cue for cue in gaze)
    if not blinks and not curved_gaze:
        return exported

    import UnityPy
    environment = UnityPy.load(exported)
    if blinks:
        identity = int(eye["id"].rsplit(":", 1)[1])
        track, = [obj for obj in environment.objects if obj.path_id == identity]
        tree = track.read_typetree(check_read=True)
        for cue, clip in zip(blinks, tree["m_Clips"]):
            clip["m_BlendInCurveMode"] = 1  # Unity Timeline manual blend curve
            clip["m_MixInCurve"]["m_Curve"] = _mix_curve(cue["curve"])
        track.save_typetree(tree)
    if curved_gaze:
        identity = int(look["id"].rsplit(":", 1)[1])
        track, = [obj for obj in environment.objects if obj.path_id == identity]
        tree = track.read_typetree(check_read=True)
        for cue, clip in zip(gaze, tree["m_Clips"]):
            for field, mode, curve in (("mixInCurve", "m_BlendInCurveMode", "m_MixInCurve"),
                                       ("mixOutCurve", "m_BlendOutCurveMode", "m_MixOutCurve")):
                if field in cue:
                    clip[mode] = 1
                    clip[curve]["m_Curve"] = _mix_curve(cue[field])
        track.save_typetree(tree)
    return environment.file.save(packer="lz4")
