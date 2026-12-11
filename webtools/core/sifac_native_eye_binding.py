"""Retarget verified eyelid closure and gaze intents to SIFAS member lanes."""

from bisect import bisect_right
from collections import Counter
from hashlib import sha256
from heapq import heappop, heappush
import math

from . import mv_studio_timeline, sifac_performer_lanes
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
# A gaze ease stops at this residual of the exponential approach and then settles at once: a rising mix curve
# ends with an exact 1.0 key, because Unity holds the mix-in curve's value at 1 for the rest of the clip; a
# falling mix curve ends with its clip.
GAZE_SETTLE_RESIDUAL = .01

# SIFAS LiveFacial eye_001 (Close) and eye_005 (Close_Smile) are time-synced to the mixer weight w and hold 0
# until w = 0.9167, then rise to 100 at w = 1 (r12 sifasface C7, every member's clip). The lid therefore only
# moves for w >= 0.9167.
SIFAS_EYE_CLOSE_THRESHOLD = .9167

# SIFAC blink timer (0x2bb00): it runs only while blinks are enabled (+0x1e55, 0 at init and set when the member
# is set up, 0x2c2b0 from 0xb842f) and no active layer has suppressMask bit 1 (+0x1e38 & 2); otherwise it resets
# the elapsed time to 0. elapsed += dt; when elapsed >= interval it removes the blink layers 1100/1304/1305, adds
# 1305 if 1102 or 1104 is active, else 1304 if 1103 or 1105 is active, else 1100, at full weight and rate 0.8
# (0x2bf0d), and draws the next interval (0x2b760). The first interval is 300 (0x5e4250 = {0, 300, 300, 60}).
# op 20 (empty payload) turns the timer off for its window: its start calls listener vtable +0x28 (0xb8df0) with
# 1 (0x9c3ef, after the +0xc4 end slot store) and its end with 0 (0x9b91c); the functor 0xb9c60 calls 0x2c2b0 with
# enable = (argument == 0). When that turns an enabled timer off, 0x2c2b0 also unlinks every type 1 layer
# (0x2c2de-0x2c383: [+0x10] == 1, no 0x10 exemption check), so an op 20 start removes a playing blink, whoever
# added it. A suppressing layer's start does the same (0x2c200 -> 0x2c3a0, which skips 0x10-flagged layers; the
# blink layers have no 0x10 flag).
# A blink layer stays in the layer list after its morph ends (state 1 makes no transition, 0x2c100 -> 0x2c17a)
# until one of those removes it, the next timer blink replaces it, or an op 10 end fades out its facial ID
# (functor 0xb9bb0 -> 0x2d710). While it is held, an op 10 start of the same facial ID does not restart it: the
# layer add 0x2c660 returns a held layer unless it is fading out (+0x6c == 2, 0x2c74e), and the op 10 start
# (functor 0xb9b20 -> 0x2cf70) then only rewrites that layer's target weight (+0x50) and rate (+0x68).
# The member update passes one dt to the timer (0x2bb00), the layer fades (0x2c020: +0x54 += dt toward the
# transition length at +0x58) and the layer playback (0x2c100 -> 0x246b0: time += dt * rate), 0x2b8b6-0x2b9d8.
BLINK_TIMER_FIRST_INTERVAL = 300.
BLINK_TIMER_MAX_INTERVAL = 300.
BLINK_TIMER_MIN_INTERVAL = 60.
BLINK_TIMER_RATE = .8
_BLINK_LAYERS = (1100, 1304, 1305)
_WINK_BLINKS = ((1102, 1305), (1104, 1305), (1103, 1304), (1105, 1304))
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


def cast_look_targets(cast, slot_members):
    """gaze_cues ``member_targets`` for a song: {looked-at chara's facial track ID: SIFAS MemberN}.

    ``cast`` lists the song's chara IDs by formation slot (s_music_datas +0x1C, slot 1 first). ``slot_members``
    is the caller's {formation slot: SIFAS MemberN} map; whether MemberN is formation slot N is unverified, so
    it is not assumed. Slots missing from ``slot_members`` stay unmapped.
    """
    if not isinstance(cast, (list, tuple)) or not 0 < len(cast) <= 12 or len(set(cast)) != len(cast):
        raise ValueError("Choose the song cast: up to 12 distinct SIFAC chara IDs by formation slot.")
    tracks = [sifac_performer_lanes.performer_lanes(chara)[0] for chara in cast]
    if len(set(tracks)) != len(tracks):
        raise ValueError("Two charas of the cast share a facial track ID.")
    if (not isinstance(slot_members, dict)
            or any(type(slot) is not int or not 1 <= slot <= len(cast) or type(member) is not int
                   or member not in _MEMBER_TARGETS for slot, member in slot_members.items())):
        raise ValueError("Map formation slots of the cast to SIFAS Member1 to Member12 targets.")
    return {tracks[slot - 1]: member for slot, member in slot_members.items()}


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
    """Normalized mix curve keys of the exponential approach sampled at each 60 Hz update.

    A rising curve ends with an exact 1.0 key (the settle snap): Unity evaluates the mix-in curve at the clamped
    fraction 1 after the mix-in, so a last key of 1 - (1 - speed)^n would hold below full weight. A falling curve
    keeps its last sample, because its clip ends there.
    """
    count = int(length * _FPS + 1e-9)
    times = [frame / _FPS for frame in range(count + 1)]
    if length - times[-1] > 1e-9:
        times.append(length)
    else:
        times[-1] = length
    remaining = [(1 - speed) ** (time * _FPS) for time in times]
    if not falling:
        remaining[-1] = 0.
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
      the looked-at chara's facial track ID (its lane - 1, sifac_performer_lanes), not a formation slot: 0x9c634
      passes it to 0x1eae0, which turns a track ID into the chara ID for the song's group. So the map is keyed
      by track ID and has to go through the song cast to reach the looked-at performer's formation slot;
      cast_look_targets builds it from the cast and an explicit {formation slot: MemberN} map, because whether
      SIFAS MemberN is formation slot N is unverified. Unmapped targets and the performer's own track stay
      unsupported, and so does look target 0: 0x1eae0 returns 0 for it and the eboot retries with the
      performer's own track (0x9c64a-0x9c657), so it is a look at itself.
    - ``lower_diagonals``: directions 3 and 5 become two overlapping SIFAS clips (Left + Down, Down + Right).
      SIFAS keeps at most two gaze targets per member per frame, so such a pair is never crossfaded.
    - ``speed``: approximate the source exponential gaze smoothing (cur += (target - cur) * speed per update,
      0x2a8f4; 1.0, 0.08 or 0.34 from the speed codes) with Timeline eases and crossfades whose mix curves sample
      that approach at 60 Hz until GAZE_SETTLE_RESIDUAL remains, which then settles at once (a rising curve ends
      with an exact 1.0 key, a falling one with its clip). A gaze change between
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


class _Xorshift128:
    """The eboot's shared xorshift128 draw (0x2b7d3): 16 high bits of the new word over 65536."""

    def __init__(self, seed):
        if type(seed) is not int:
            raise ValueError("Choose an integer blink timer seed.")
        digest = sha256(b"sifac-blink-timer\0" + str(seed).encode("ascii")).digest()
        self.state = [int.from_bytes(digest[index:index + 4], "little") for index in range(0, 16, 4)]
        if not any(self.state):
            self.state[0] = 1

    def draw(self):
        x, y, z, w = self.state
        t = (x ^ (x << 11)) & 0xffffffff
        word = w ^ (w >> 19) ^ t ^ (t >> 8)
        self.state = [y, z, w, word]
        return (word >> 16) / 65536


def next_blink_interval(previous, draw):
    """0x2b760: clamp(min + (max + min) / 2 - previous + (max - min) * r, min, max), r in [0, 1)."""
    low, high = BLINK_TIMER_MIN_INTERVAL, BLINK_TIMER_MAX_INTERVAL
    value = low + (high + low) / 2 - previous + (high - low) * draw
    return high if high < value else max(low, value)


def _truncate_curve(curve, fraction):
    if fraction >= 1:
        return curve
    kept = [(time / fraction, value) for time, value in curve if time < fraction]
    for (t0, v0), (t1, v1) in zip(curve, curve[1:]):
        if t0 < fraction <= t1:
            kept.append((1., v0 + (v1 - v0) * (fraction - t0) / (t1 - t0)))
            break
    return kept


def _layer_windows(timeline, presets, layers, dt_per_frame, wanted):
    """Source frames [first, last) while an op 10 preset holds a facial layer for which wanted(id) is true."""
    windows = []
    for row in timeline["events"]:
        if row["opcode"] != 10:
            continue
        values = row["values"]
        if values["presetId"] not in presets:
            raise ValueError("The SIFAC facial timeline references an unknown preset.")
        identities = [component["facialId"] + 1000 for component in presets[values["presetId"]]]
        if any(identity not in layers for identity in identities):
            raise ValueError("A SIFAC facial preset uses a layer without a facial record.")
        chosen = [identity for identity in identities if wanted(identity)]
        if not chosen:
            continue
        # The end fires 180 ms early (R9); the layer stays active while it fades out over transOut, unless its
        # record has flag 0x4 (no fade-out).
        fade = 0. if all(layers[identity]["flags"] & 4 for identity in chosen) else values["transitionOut"] / dt_per_frame
        first = row["sourceFrame"]
        last = first + row["sourceDuration"] - SOURCE_END_ADVANCE_FRAMES + fade
        if last > first:
            windows.append((first, last, chosen))
    return windows


def _op10_end_frames(timeline, presets, facial_id):
    """Sorted frames at which an op 10 end fades out ``facial_id`` (0xb9bb0 -> 0x2d710; it fires 180 ms early, R9)."""
    frames = []
    for row in timeline["events"]:
        if row["opcode"] == 10 and any(component["facialId"] + 1000 == facial_id
                                       for component in presets[row["values"]["presetId"]]):
            first = row["sourceFrame"]
            frames.append(max(first, math.ceil(first + row["sourceDuration"] - SOURCE_END_ADVANCE_FRAMES)))
    return sorted(frames)


def timer_blink_cues(timeline, presets, layers, animation, *, audio_lead, duration, dt_per_frame, enable_frame,
                     seed, layer_indices=None):
    """Synthesize the SIFAC automatic blinks, which SIFAS live members do not have (r12 sifasface C8).

    The timer follows 0x2bb00 / 0x2b760 (constants above): one update per 60 Hz source frame from
    ``enable_frame`` (when the member is set up; its time relative to the timeline is not known), each adding
    ``dt_per_frame`` timer units. The dt unit is unproven (60 Hz frames make the 60..300 intervals 1..5 s), so the
    caller must state it. The eboot advances the layer fades and the layer playback by the same dt, so
    ``dt_per_frame`` scales all three alike: a fade lasts transitionOut / dt_per_frame frames and a blink
    endFrame / fps / 0.8 / dt_per_frame seconds (transitionOut and the 60 fps morph read as 60 Hz frames at dt 1).
    Blinks are off inside op 20 windows (source end slots, ends 180 ms early) and while an op 10 preset holds a
    layer with suppressMask bit 1 (facial_datas.bin: 1050, 1101, 1110-1115, 1120-1125); both reset the elapsed time
    to 0, so the interval restarts after each one. The start of either also removes a playing blink at once: a
    suppressing start always (0x2c3a0), an op 20 start when it turns the timer off (0x2c2b0), as it does whenever
    a timer blink is playing. Each blink is the ordinary blink morph played at rate 0.8 and full weight; a newer
    blink cuts the previous one. The source draws r from a global xorshift128 shared with other game systems, so
    only its distribution is reproduced; ``seed`` makes the sequence repeatable. ``layer_indices`` maps the chosen
    layer (1100, 1304 or 1305) to a SIFAS eye index; the default maps only 1100 to Close, and blinks on unmapped
    layers are counted and skipped.

    Each cue's ``release`` is the time at which the source drops the blink's layer, which stays held after the
    blink: the next timer blink, a removal, the next op 10 end of a preset with that facial ID, or the soundtrack
    end. merge_blink_cues needs it. Not modelled: an op 10 end that fades out a timer blink while it still plays
    (the blink keeps its full length).
    """
    lead = _clock(audio_lead, duration)
    if type(dt_per_frame) not in (int, float) or not math.isfinite(dt_per_frame) or not 0 < dt_per_frame <= 1000:
        raise ValueError("State the SIFAC blink timer units per 60 Hz frame.")
    if type(enable_frame) not in (int, float) or not math.isfinite(enable_frame) or abs(enable_frame) > 3600 * _FPS:
        raise ValueError("State the source frame at which the SIFAC member blink timer is enabled.")
    layer_indices = {1100: _CLOSED_LIDS} if layer_indices is None else layer_indices
    if (not isinstance(layer_indices, dict) or not set(layer_indices) <= set(_BLINK_LAYERS)
            or any(type(index) is not int or not 1 <= index <= 999 for index in layer_indices.values())):
        raise ValueError("Map SIFAC blink layers 1100, 1304 and 1305 to SIFAS eye indices.")
    curve = _blink_curve(animation)
    length = animation["endFrame"] / animation["fps"] / BLINK_TIMER_RATE / dt_per_frame
    draw = _Xorshift128(seed)

    disabled = list(_source_windows([row for row in timeline["events"] if row["opcode"] == 20],
                                    SOURCE_END_ADVANCE_FRAMES))
    suppressing = _layer_windows(timeline, presets, layers, dt_per_frame,
                                 lambda identity: layers[identity]["suppressMask"] & 2)
    winks = _layer_windows(timeline, presets, layers, dt_per_frame,
                           lambda identity: identity in dict(_WINK_BLINKS))
    first_frame = math.ceil(enable_frame)
    last_frame = math.ceil((duration - lead) * _FPS)
    span = max(0, last_frame - first_frame)
    off = bytearray(span)
    muted = bytearray(span)
    for windows, marks in (([(a, b) for _, a, b in disabled], off), ([(a, b) for a, b, _ in suppressing], muted)):
        for a, b in windows:
            for frame in range(max(first_frame, math.ceil(a)), min(last_frame, math.ceil(b))):
                marks[frame - first_frame] = 1

    fired, elapsed, interval = [], 0., BLINK_TIMER_FIRST_INTERVAL
    for frame in range(first_frame, last_frame):
        if off[frame - first_frame] or muted[frame - first_frame]:
            elapsed = 0.
            continue
        elapsed += dt_per_frame
        if elapsed < interval:
            continue
        active = {identity for a, b, chosen in winks if a <= frame < b for identity in chosen}
        layer = next((blink for wink, blink in _WINK_BLINKS if wink in active), 1100)
        fired.append((frame, layer))
        interval = next_blink_interval(interval, draw.draw())
        elapsed = 0.

    cues, coverage = [], Counter(timerBlinks=0, skippedBlinkLayers=0, truncatedBlinks=0, op20CutBlinks=0)
    # Removals after the timer was enabled: an op 20 start that turns it off and a suppressing layer's start.
    op20_starts = [first_frame + index for index in range(1, span) if off[index] and not off[index - 1]]
    mute_starts = [first_frame + index for index in range(1, span) if muted[index] and not muted[index - 1]]
    removals = sorted(op20_starts + mute_starts)
    op20_starts = set(op20_starts)
    ends = {layer: _op10_end_frames(timeline, presets, layer) for layer in _BLINK_LAYERS}
    for position, (frame, layer) in enumerate(fired):
        start = lead + frame / _FPS
        following = fired[position + 1][0] if position + 1 < len(fired) else math.inf
        removal = next(iter(removals[bisect_right(removals, frame):]), math.inf)
        faded = next(iter(ends[layer][bisect_right(ends[layer], frame):]), math.inf)
        stop = min(duration, start + length, lead + min(following, removal) / _FPS)
        release = min(duration, lead + min(following, removal, faded) / _FPS)
        if layer not in layer_indices:
            coverage["skippedBlinkLayers"] += 1
            continue
        if start < 0 or stop <= start:
            continue
        truncated = stop < start + length
        coverage["truncatedBlinks"] += truncated
        coverage["op20CutBlinks"] += (truncated and removal < following and removal in op20_starts
                                      and stop == lead + removal / _FPS)
        coverage["timerBlinks"] += 1
        cues.append({"start": start, "stop": stop, "weight": 1., "index": layer_indices[layer], "facialId": layer,
                     "curve": _truncate_curve(curve, (stop - start) / length) if truncated else curve,
                     "release": release})
    coverage.update(disabledWindows=len(disabled), suppressingWindows=len(suppressing))
    return cues, dict(coverage)


def merge_blink_cues(authored, timer):
    """One eye lane from the blink_cues and timer_blink_cues cues of one performer and clock.

    - A timer blink cuts any blink still playing: the timer removes 1100, 1304 and 1305 before it adds its own
      layer (0x2bb83, the timer's own path).
    - An authored blink (op 10, layer 1100) that starts while a timer blink's 1100 layer is held, from that
      blink's start until its ``release``, is dropped: the layer add 0x2c660 returns the held layer without
      restarting it (only a layer fading out, +0x6c == 2, restarts, 0x2c74e), and the op 10 start 0x2cf70 then
      only rewrites its target weight (+0x50, which the timer layer's zero-length fade never applies) and its rate
      (+0x68). Not modelled: the rest of a timer blink still playing then runs at the authored rate.
    - Any other authored blink restarts or replaces a playing 1100 blink, so it cuts it, and plays beside a
      1304 or 1305 blink, which is another layer.

    Also not modelled: an op 20 or suppressing start that removes a playing authored blink (timer_blink_cues
    applies those removals to its own blinks only), and a timer blink on an unmapped layer, which cuts a playing
    authored blink in the source but has no cue here.
    """
    held = [(cue["start"], cue["release"]) for cue in timer if cue["facialId"] == 1100]
    kept = [cue for cue in authored if not any(start <= cue["start"] < release for start, release in held)]
    cues = sorted([*kept, *timer], key=lambda cue: cue["start"])
    merged = []
    for position, cue in enumerate(cues):
        stop = None
        for later in cues[position + 1:]:
            if later["start"] >= cue["stop"]:
                break
            if "facialId" in later or cue.get("facialId", 1100) == 1100:
                stop = later["start"]
                break
        if stop is not None:
            if stop <= cue["start"]:
                continue
            fraction = (stop - cue["start"]) / (cue["stop"] - cue["start"])
            cue = {**cue, "stop": stop, "curve": _truncate_curve(cue["curve"], fraction)}
        merged.append(cue)
    return merged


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
            values.update(index=cue.get("index", _CLOSED_LIDS), weight=cue["weight"], blendIn=duration)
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


def sifas_threshold_weight(closure, threshold=SIFAS_EYE_CLOSE_THRESHOLD):
    """Mixer weight w at which a SIFAS Close clip shows the lid closure ``closure`` (0 to 1).

    The eye mixer plays the clip at time length * w with input weight w (ProcessFrameDefault 0x27c5174), so the
    lid is w * H(w), with H = 0 below the threshold and rising to 1 at w = 1. H is taken as linear between its two
    keys (0.9167, 0) and (1, 100); the shape between them is not decoded. Solving w * (w - a) / (1 - a) = c gives
    w = (a + sqrt(a^2 + 4c(1 - a))) / 2. An open lid uses weight 0 rather than the threshold, so the clip does not
    hold weight while the eye is open.
    """
    if closure <= 0:
        return 0.
    return (threshold + math.sqrt(threshold * threshold + 4 * min(closure, 1.) * (1 - threshold))) / 2


_THRESHOLD_STEPS = 8
_THRESHOLD_ONSET = 1e-4


def sifas_threshold_curve(curve, weight, threshold=SIFAS_EYE_CLOSE_THRESHOLD):
    """Mix curve keys whose SIFAS lid closure follows weight * curve(t) for a time-synced Close clip.

    Each linear source segment is split in eight; where the source leaves or reaches an open lid, a key 1e-4 of
    the clip length away jumps across the dead zone below the threshold. Between keys the mixer weight is linear,
    so the closure differs from the source by a small curvature error (see the tests for the bound).
    """
    points = []
    for (t0, v0), (t1, v1) in zip(curve, curve[1:]):
        points.extend((t0 + (t1 - t0) * step / _THRESHOLD_STEPS, v0 + (v1 - v0) * step / _THRESHOLD_STEPS)
                      for step in range(_THRESHOLD_STEPS))
    points.append(curve[-1])
    keys = []
    for (ta, va), (tb, vb) in zip(points, points[1:]):
        keys.append((ta, sifas_threshold_weight(weight * va, threshold)))
        gap = min(_THRESHOLD_ONSET, (tb - ta) / 4)
        if va <= 0 < vb:
            keys.append((ta + gap, sifas_threshold_weight(weight * (va + (vb - va) * gap / (tb - ta)), threshold)))
        elif vb <= 0 < va:
            keys.append((tb - gap, sifas_threshold_weight(weight * (vb + (va - vb) * gap / (tb - ta)), threshold)))
    keys.append((points[-1][0], sifas_threshold_weight(weight * points[-1][1], threshold)))
    return keys


def sifas_threshold_blinks(blinks, threshold=SIFAS_EYE_CLOSE_THRESHOLD):
    """Fold each cue's weight into a threshold-aware mix curve and play the clip itself at weight 1."""
    return [{**cue, "weight": 1., "curve": sifas_threshold_curve(cue["curve"], cue["weight"], threshold)}
            for cue in blinks]


def patch_timeline(raw, name, *, blinks, gaze, member_slot, blink_mix="source"):
    """Replace native eye/gaze lanes and serialize ordinary blink mixer curves.

    ``blink_mix`` "source" (default) writes the SIFAC blink curve as the mixer curve and the source weight as the
    clip weight. "sifas_threshold" uses sifas_threshold_blinks, so partial closures pass the SIFAS 0.9167 dead
    zone. Gaze cues with mixInCurve / mixOutCurve (gaze_cues speed option) get those Timeline mix curves.
    """
    if type(member_slot) is not int or not 1 <= member_slot <= 12 or not (blinks or gaze):
        raise ValueError("Choose a native performer and at least one supported eye or gaze cue.")
    if blink_mix not in ("source", "sifas_threshold"):
        raise ValueError("Choose the source or the SIFAS threshold blink mix.")
    if blink_mix == "sifas_threshold":
        blinks = sifas_threshold_blinks(blinks)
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
