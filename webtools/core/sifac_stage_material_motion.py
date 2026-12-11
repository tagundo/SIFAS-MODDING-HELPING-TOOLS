"""Project an ordinary SIFAC stage color program onto native material curves."""

from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
from math import ceil, floor, isclose, isfinite, trunc
from struct import Struct


_FLOAT = Struct("<f")
_WORD = Struct("<I")
_KEY_LIMIT = 100_000
_SEGMENT_LIMIT = 100_000
_LANE_FRAME_RATE = 60  # A byte ramp is evaluated once per 60 fps lane frame.
BYTE_RAMP_RULE = ("per 60 fps lane frame k: (trunc(lerp(source keys at clipIn + k/60 s)) & 255) / 255, "
                   "held (step) until frame k + 1; a frame repeating the previous value adds no key")
SOURCE_LANE_RULE = (
    "source_lane_ends (DECISIONS 2.3, B1: 60 Hz frames): a compile_cues(loop0='clip_end') loop-mode 0 event plays "
    "every channel to the take end and holds its last frame to the lane end, after which the material rests "
    "(stop(1)); if the window expires inside the lane, Mod.a (code 6) at lane frame k_exp + j (k_exp = the first "
    "lane frame at or after expiry, j = 0..F, F = fadeOutFrames) becomes trunc(f32(f32(f32(b)/255)*w)*255) with "
    "w = f32(1 - f32(j/F)) (eboot 0x22d2fa..0x22d45b, 0x22dd5a..0x22dd78): b is the clip byte of that frame for a "
    "track with >= 2 keys (which returns to the clip byte from j = F + 1), and the previous result for a track with "
    "fewer keys (compounding from the material byte, then held to the lane end)")
ACTIVATION_SPEED_RULE = (
    "activation_speed (compile_cues(rate='engine_double'), ENGINE_RATE_RULE): an event's ANMT channels share the "
    "gimmick controller with its ANSK, so the take time at soundtrack time t is clipIn + speed x (t - start): every "
    "curve segment, 60 fps byte-ramp frame (take position clipIn + speed x k / 60), take end (start + (take length - "
    "clipIn) / speed) and cue-fade byte (take position clipIn + speed x k / 60) follows the event's speed")
TAKE_ADVANCE_LANE_RULE = (
    "take advance (compile_cues(take_advance='engine'), sifac_stage_engine_rules.ENGINE_TAKE_ADVANCE_RULE): a "
    "loop-mode 0 clip_end event starts at clipIn = values.takeAdvance (the 2 clip frames the take has advanced when "
    "it is first drawn) instead of 0; its channels, its take end (start + (take length - clipIn) / speed), its "
    "end-frame hold and its cue-fade bytes follow that start. Any other non-zero clipIn of a clip_end event is "
    "still refused")
TAKE_FREEZE_LANE_RULE = (
    "frozen take (compile_cues(take_advance='engine'), sifac_stage_program.TAKE_FREEZE_RULE, research r20 A5): a "
    "loop-mode 1/3 event whose window expires inside its lane carries freezeStart (soundtrack seconds, onset + (kx - "
    "1) / 60) and freezeClipIn (clipIn + speed x (kx - 1) / 60, kx = the expiry update); its channels follow the take "
    "until freezeStart and hold the value at freezeClipIn from there to the lane end (a byte ramp keeps the byte of "
    "lane frame kx - 1 from that frame on), so a removal_hold carry keeps the frozen value, not the value of the "
    "continuous take at the lane end (2 to 4 clip frames later)")
CUE_FADE_EXPIRY_RULES = ("next_frame", "dispatch_frame")
CUE_FADE_EXPIRY_RULE = (
    "cue_fade_expiry (research r18 F4, confirmed): the dispatch (Live bucket 0) and the gimmick's first window "
    "decrement (Stage bucket 1, state-1 handler 0x22cf80, W -= dt at 0x22d29b..0x22d2af, no first-update skip) run "
    "in the same frame, so the window W expires at the update of lane frame ceil(W x 60) - 1 counted from the "
    "dispatch frame, and the Mod.a cue fade of SOURCE_LANE_RULE starts there (k_exp = ceil(W x 60) - 1). "
    "'dispatch_frame' applies it; 'next_frame' (default) keeps the previous k_exp = ceil(W x 60), one frame late. "
    "compile_cues' kind-3 fade (KIND3_FADE_RULE) already uses the dispatch frame. When W x 60 is an integer the real "
    "16666/16667 us dt can move the expiry by one frame (not modelled)")


def _cue_fade_frame(window_milliseconds, expiry):
    """k_exp of ``SOURCE_LANE_RULE`` under ``CUE_FADE_EXPIRY_RULE``."""
    frame = ceil(Fraction(window_milliseconds * _LANE_FRAME_RATE, 1000))
    return frame - 1 if expiry == "dispatch_frame" else frame


# The compile_native_material_curves options that go with sifac_stage_program.ENGINE_SCENE_OPTIONS (the approved
# r18 / r20 engine rules): activation_speed for the engine take rate and the r18 F4 cue fade expiry. source_lane_ends
# (with byte_quantized_ramps) goes with compile_cues(loop0="clip_end"), and removal_hold is the caller's choice
# (default off; on for 0550), so neither is in it. Not defaults, so a caller's output only changes when it opts in.
ENGINE_MATERIAL_OPTIONS = {"activation_speed": True, "cue_fade_expiry": "dispatch_frame"}


REMOVAL_HOLD_RULE = (
    "removal_hold (eboot): a loop-mode 1 gimmick reaches stop(1) at window expiry (0x22d2e0: controller loop flag set "
    "and loop byte != 2 -> 0x22d358 -> 0x22ea00) and loop byte 2 after its last cycle; stop(1) detaches a clip with "
    "an ANMT block (g+0x256 != 0: 0x22ea5d..0x22ea72 -> 0x464740), and the detach calls the ANMT track's reset hook "
    "(vtable 0xc13980 +0x28 = 0x46f8e0, via 0x4647f0..0x4647ff) with the controller flag (+0x58) = (loop byte == 0 "
    "or == 3) (0x23947c..0x23949a). With flag 0 the hook returns at once (0x46f8ef test dl, dl; je 0x46fa70); with "
    "flag 1 it copies the material's base values back per channel code (fields +0x28/+0x2c, +0x38, +0x58..+0x6c). So a "
    "loop-mode 1/2 event's ANMT channels keep their last value until another event writes them, while a loop-mode "
    "0/3 event restores rest. compile: when no event is active, a property holds the value its last active event had "
    "when it ended if that event has loop mode 1/2, else it rests; two events with different rules ending at one "
    "stamp are refused. Not traced: that nothing else rewrites a material from its base values every frame (the "
    "reset hook would be needless then), whether the palette factor folded into an emission value persists, and how "
    "a palette-replaced modifier (replaceModifier) is removed (refused on loop-mode 1/2 events); the held value is "
    "the value at the event end, not at the last 60 Hz update before it. Loop byte 2 (L2_FINISH_RULE of "
    "sifac_stage_program: 0x22d2e6 cmp [g+0x250], 2 -> 0x22d2ef clears the controller loop flag, state 2): the take "
    "keeps playing past the window until the cycle running at window expiry ends and clamps at the take end, so its "
    "event runs on to that cycle end (cut by the next event of the same take, as compile_cues cuts a "
    "finish_cycle_hold lane) and the held value is the take-end value; a window that ends exactly on a cycle "
    "boundary is refused, as compile_cues refuses it")
_HOLD_LOOP_MODES = (1, 2)


def _finish_cycle(event, take_duration, speed, next_start, duration):
    """``REMOVAL_HOLD_RULE`` for a loop-mode 2 event: the event with its duration run on to the end of the cycle that
    is running at window expiry (a one-shot event to its take end), cut at ``next_start`` and ``duration``."""
    length, phase = Fraction(take_duration), Fraction(event["clipIn"])
    played = phase + Fraction(speed) * Fraction(event["duration"])
    if event["repeat"]:
        cycles, rest = divmod(played, length)
        if not rest:
            raise ValueError("A loop-mode 2 SIFAC material cue window ends exactly on a take cycle boundary, which "
                             "the removal rule does not settle.")
        finish = (cycles + 1) * length
    elif played < length:
        finish = length
    else:
        return event  # the one-shot take already clamped at its end inside the window
    stop = min(event["start"] + float((finish - phase) / Fraction(speed)), duration,
               next_start if next_start is not None else duration)
    return {**event, "duration": max(event["duration"], stop - event["start"])}
_PROPERTIES = {
    4: ("_MainTex.offset.x",),
    5: ("_MainTex.offset.y",),
    6: ("_TintColor.a",),
    9: ("_TintColor.r", "_TintColor.g", "_TintColor.b"),
    10: ("_EmissiveColor.r", "_EmissiveColor.g", "_EmissiveColor.b"),
}
_AXES = "rgba"


def _float32(value):
    return _FLOAT.unpack(_FLOAT.pack(value))[0]


def _previous_float32(value):
    bits, = _WORD.unpack(_FLOAT.pack(value))
    return _FLOAT.unpack(_WORD.pack(bits - 1))[0]


def _shader_emission(material):
    uniforms = {tuple(row["rgba"]) for row in material.get("gEmissionByShader", [])}
    if len(uniforms) > 1:
        raise ValueError("SIFAC stage material uses multiple distinct shader emission colors.")
    return next(iter(uniforms), (0., 0., 0., 0.))


def _vertex_emission(material):
    shader = _shader_emission(material)
    return [material["vEmissionRgba"][axis] + shader[axis] * shader[3] / 10 for axis in range(3)]


def _rest_value(material, name):
    if name.startswith("_EmissiveColor."):
        return _vertex_emission(material)[_AXES.index(name[-1])]
    if name.startswith("_TintColor."):
        return material["vModifierRgba"][_AXES.index(name[-1])]
    uv = material["uvOffset"]
    return uv[0] if name[-1] == "x" else -uv[1]


def _channel_values(material, name, channel, event):
    code = channel["code"]
    axis = _PROPERTIES[code].index(name)
    values = [row[axis] for row in channel["values"]]
    if code in (4, 5):
        if any(abs(value) > 64 for value in values):
            raise ValueError("SIFAC animated UV offsets need wrapping outside the verified range.")
        return values if code == 4 else [-value for value in values]
    if code in (6, 9):
        return [(trunc(value) & 255) / 255 for value in values]
    palette = event["paletteRgba"] if event["paletteApplyMode"] in (0, 2) else (1., 1., 1., 1.)
    shader = _shader_emission(material)
    return [value * palette[axis] + shader[axis] * shader[3] / 10 for value in values]


def _local_segments(channel, values, fps, duration, *, byte_ramps=False):
    """Return the take-local rows, or None for a packed byte ramp when ``byte_ramps`` allows lane frames."""
    times = [frame / fps for frame in channel["frames"]]
    extras = channel.get("frameExtras")
    modes = [word & 255 for _, word in extras] if extras else [0] * len(times)
    if (not times or not isfinite(duration) or duration <= 0 or len(values) != len(times)
            or not all(isfinite(value) for value in (*times, *values))
            or times[0] < 0 or any(right <= left for left, right in zip(times, times[1:]))
            or any(mode not in (0, 2) for mode in modes[:-1])):
        raise ValueError("SIFAC stage uses unsupported material key timing or interpolation.")
    rows = [(0., times[0], values[0], values[0])]
    for index, (start, stop) in enumerate(zip(times, times[1:])):
        first, last = values[index:index + 2]
        if channel["code"] in (6, 9) and modes[index] != 2 and first != last:
            if byte_ramps:
                return None
            raise ValueError("SIFAC stage uses an animated packed-color ramp requiring byte quantization.")
        rows.append((start, stop, first, first if modes[index] == 2 else last))
    rows.append((times[-1], duration, values[-1], values[-1]))
    return [row for row in rows if row[0] < row[1] and row[0] < duration]


def _placed_segments(local, event, take_duration, duration, speed=1):
    start = event["start"]
    stop = min(duration, start + event["duration"])
    phase = event["clipIn"]
    if not 0 <= phase <= 3600 or not isfinite(take_duration) or take_duration <= 0:
        raise ValueError("Invalid SIFAC native material clip phase.")
    if speed != 1:
        yield from _sped_segments(local, start, stop, phase, take_duration, event["repeat"], speed)
        return
    if event["repeat"]:
        first_cycle = floor(phase / take_duration)
        last_cycle = ceil((phase + stop - start) / take_duration)
    else:
        first_cycle, last_cycle = 0, 1
    if (last_cycle - first_cycle) * len(local) > _SEGMENT_LIMIT:
        raise ValueError("The native stage exceeds the material segment limit.")
    for cycle in range(first_cycle, last_cycle):
        origin = start + cycle * take_duration - phase
        for local_first, local_last, first, last in local:
            begin = max(start, origin + local_first)
            end = min(stop, origin + min(local_last, take_duration))
            if end <= begin:
                continue
            slope = (last - first) / (local_last - local_first)
            yield (begin, end, first + slope * (begin - origin - local_first), slope)


def _sped_segments(local, start, stop, phase, take_duration, repeat, speed):
    """``_placed_segments`` for a take whose time is phase + speed x (t - start) (``ACTIVATION_SPEED_RULE``)."""
    if repeat:
        first_cycle = floor(phase / take_duration)
        last_cycle = ceil((phase + speed * (stop - start)) / take_duration)
    else:
        first_cycle, last_cycle = 0, 1
    if (last_cycle - first_cycle) * len(local) > _SEGMENT_LIMIT:
        raise ValueError("The native stage exceeds the material segment limit.")
    for cycle in range(first_cycle, last_cycle):
        origin = start + (cycle * take_duration - phase) / speed
        for local_first, local_last, first, last in local:
            begin = max(start, origin + local_first / speed)
            end = min(stop, origin + min(local_last, take_duration) / speed)
            if end <= begin:
                continue
            slope = (last - first) / (local_last - local_first)
            yield (begin, end, first + slope * (speed * (begin - origin) - local_first), slope * speed)


def _packed_byte(frames, values, modes, position):
    """The stored byte of a packed channel at a take frame position, in exact arithmetic."""
    index = bisect_right(frames, position) - 1
    if index < 0:
        value = values[0]
    elif index + 1 == len(frames) or modes[index] == 2:
        value = values[index]
    else:
        first, last = values[index:index + 2]
        value = first + (last - first) * (position - frames[index]) / (frames[index + 1] - frames[index])
    return trunc(value) & 255


def _byte_ramp_pieces(channel, axis, event, take, duration, *, hold_end=False, speed=1, freeze=None):
    """Hold the byte of every 60 fps lane frame of one cue (see ``BYTE_RAMP_RULE``); ``hold_end`` keeps the take-end
    byte of a one-shot event to its lane end instead of ending with the take; from lane frame ``freeze`` on every
    frame keeps that frame's byte (``TAKE_FREEZE_LANE_RULE``)."""
    start, phase = event["start"], event["clipIn"]
    stop = min(duration, start + event["duration"])
    take_duration = take["endFrame"] / take["fps"]
    if not 0 <= phase <= 3600 or not isfinite(take_duration) or take_duration <= 0:
        raise ValueError("Invalid SIFAC native material clip phase.")
    frames = [Fraction(frame) for frame in channel["frames"]]
    values = [Fraction(row[axis]) for row in channel["values"]]
    extras = channel.get("frameExtras")
    modes = [word & 255 for _, word in extras] if extras else [0] * len(frames)
    rate = Fraction(take["fps"])
    period = Fraction(take["endFrame"]) / rate
    pieces = []
    for frame in range(ceil(max(0., stop - start) * _LANE_FRAME_RATE) + 1):
        begin = start + frame / _LANE_FRAME_RATE
        if begin >= stop:
            break
        played = frame if freeze is None else min(frame, freeze)
        local = Fraction(phase) + (Fraction(played, _LANE_FRAME_RATE) * Fraction(speed) if speed != 1
                                   else Fraction(played, _LANE_FRAME_RATE))
        if event["repeat"]:
            local %= period
        elif local >= period:
            if not hold_end:
                break
            local = period
        value = _packed_byte(frames, values, modes, local * rate) / 255
        end = min(stop, start + (frame + 1) / _LANE_FRAME_RATE)
        if pieces and pieces[-1][2] == value:
            pieces[-1] = (pieces[-1][0], end, value, 0.)
        else:
            pieces.append((begin, end, value, 0.))
    return pieces


def _fade_byte(byte, step, count):
    """The eboot cue fade of one Mod.a byte (0x22dd5a..0x22dd78) at fade frame ``step`` of ``count``."""
    weight = _float32(1. - _float32(_float32(step) / _float32(count)))
    return trunc(_float32(_float32(_float32(byte / 255.) * weight) * 255.))


def _end_hold(channel, values, fps, event, take_duration, duration, speed=1):
    """The last-frame hold of a one-shot clip_end event from its take end to its lane end."""
    stop = min(duration, event["start"] + event["duration"])
    played = take_duration - event["clipIn"] if event["clipIn"] else take_duration  # TAKE_ADVANCE_LANE_RULE
    begin = event["start"] + (played / speed if speed != 1 else played)
    if channel["frames"][-1] / fps > take_duration:
        raise ValueError("SIFAC stage material keys run past the take end.")
    return [(begin, stop, values[-1], 0.)] if stop > begin else []


def _faded_alpha_pieces(channel, event, take, duration, rest, speed=1, expiry="next_frame"):
    """Mod.a (code 6) of one clip_end event whose window expires inside its lane (see ``SOURCE_LANE_RULE``)."""
    start = event["start"]
    stop = min(duration, start + event["duration"])
    count = event["fadeOutFrames"]
    if type(count) is not int or not 0 < count <= 255:
        raise ValueError("Invalid SIFAC cue fade length.")
    first_fade = _cue_fade_frame(event["windowMilliseconds"], expiry)
    frames = [Fraction(frame) for frame in channel["frames"]]
    values = [Fraction(row[0]) for row in channel["values"]]
    extras = channel.get("frameExtras")
    modes = [word & 255 for _, word in extras] if extras else [0] * len(frames)
    rate = Fraction(take["fps"])
    period = Fraction(take["endFrame"]) / rate
    keyed = len(frames) >= 2
    if not keyed and abs(_packed_byte(frames, values, modes, 0) / 255 - rest) > 1e-7:
        raise ValueError("A one-key SIFAC Mod.a track differs from its material byte, so the cue fade start is "
                         "ambiguous.")
    pieces, current = [], None
    for frame in range(ceil(max(0., stop - start) * _LANE_FRAME_RATE) + 1):
        begin = start + frame / _LANE_FRAME_RATE
        if begin >= stop:
            break
        position = Fraction(frame, _LANE_FRAME_RATE) * Fraction(speed) if speed != 1 else Fraction(frame, _LANE_FRAME_RATE)
        if event["clipIn"]:  # TAKE_ADVANCE_LANE_RULE: the take starts at its advance
            position += Fraction(event["clipIn"])
        byte = _packed_byte(frames, values, modes, min(position, period) * rate)
        step = frame - first_fade
        if keyed and 0 <= step <= count:
            byte = _fade_byte(byte, step, count)
        elif not keyed and step >= 0:
            if step <= count:
                current = _fade_byte(byte if current is None else current, step, count)
            byte = current
        value = byte / 255
        end = min(stop, start + (frame + 1) / _LANE_FRAME_RATE)
        if pieces and pieces[-1][2] == value:
            pieces[-1] = (pieces[-1][0], end, value, 0.)
        else:
            pieces.append((begin, end, value, 0.))
    return pieces


def _freeze_frame(event, duration):
    """The lane frame from which an event holds its frozen take time (``TAKE_FREEZE_LANE_RULE``), or None."""
    if "freezeStart" not in event:
        return None
    start, freeze = event["start"], event["freezeStart"]
    frame = round((freeze - start) * _LANE_FRAME_RATE)
    clip_in = event["clipIn"] + event.get("speed", 1) * frame / _LANE_FRAME_RATE
    if (type(freeze) not in (int, float) or not isfinite(freeze) or event["repeat"] is not True or frame < 1
            or not isclose(freeze, start + frame / _LANE_FRAME_RATE, rel_tol=0., abs_tol=1e-9)
            or not isclose(event.get("freezeClipIn", float("nan")), clip_in, rel_tol=0., abs_tol=1e-9)):
        raise ValueError("Invalid SIFAC frozen take time.")
    return frame if freeze < min(duration, start + event["duration"]) else None


def _frozen_pieces(pieces, freeze, stop):
    """Segment pieces cut at ``freeze`` and the value there held to ``stop`` (``TAKE_FREEZE_LANE_RULE``)."""
    kept = [piece for piece in pieces if piece[0] < freeze]
    if not kept:
        raise ValueError("Invalid SIFAC frozen take time.")
    begin, end, value, slope = kept[-1]
    kept[-1] = (begin, min(end, freeze), value, slope)
    held = value + slope * (min(end, freeze) - begin)
    return [*kept, (freeze, stop, held, 0.)]


def _fades(event, duration):
    """True when a clip_end event's window expires inside its lane (the cue fade runs)."""
    return (event.get("laneEnd") == "clip_end"
            and event["windowStop"] < min(duration, event["start"] + event["duration"]))


def source_lane_fades(program, *, duration, cue_fade_expiry="next_frame"):
    """List the cue fades of Mod.a (code 6) that ``source_lane_ends`` applies (receipt and ledger)."""
    if cue_fade_expiry not in CUE_FADE_EXPIRY_RULES:
        raise ValueError("Choose a supported SIFAC cue fade expiry rule.")
    rows = []
    for event in program["events"]:
        if not _fades(event, duration):
            continue
        first_fade = _cue_fade_frame(event["windowMilliseconds"], cue_fade_expiry)
        for material, binding in sorted(program["takes"][event["take"]]["bindings"].items()):
            for channel in binding["curves"]:
                if channel["code"] == 6:
                    rows.append({"event": event["id"], "take": event["take"], "material": material,
                                 "windowStop": event["windowStop"],
                                 "fadeStart": event["start"] + first_fade / _LANE_FRAME_RATE,
                                 "laneStop": min(duration, event["start"] + event["duration"]),
                                 "fadeOutFrames": event["fadeOutFrames"],
                                 "sourceKeys": len(channel["frames"]),
                                 "form": "clip byte x w" if len(channel["frames"]) >= 2 else "compounding, then held"})
    return rows


def byte_ramp_channels(program):
    """List the cued packed-colour channels (code 6/9) that ramp between two distinct stored bytes."""
    rows = []
    for name, take in sorted(program["takes"].items()):
        for material, binding in sorted(take["bindings"].items()):
            events = [event["id"] for event in program["events"]
                      if event["take"] == name and material not in event["replaceModifier"]]
            for channel in binding["curves"]:
                if channel["code"] not in (6, 9):
                    continue
                extras = channel.get("frameExtras")
                modes = [word & 255 for _, word in extras] if extras else [0] * len(channel["frames"])
                for axis, prop in enumerate(_PROPERTIES[channel["code"]]):
                    stored = [trunc(row[axis]) & 255 for row in channel["values"]]
                    ramps = sum(mode != 2 and first != last for mode, first, last in zip(modes, stored, stored[1:]))
                    if ramps:
                        rows.append({"take": name, "material": material, "code": channel["code"], "property": prop,
                                     "sourceKeys": len(stored), "rampSegments": ramps, "events": events})
    return rows


def _event_properties(event, take):
    replaced = set(event["replaceModifier"])
    if (event["multiplyEmission"] or replaced) and event["paletteRgba"] is None:
        raise ValueError("The SIFAC stage cue needs its source character palette and selector.")
    for material, binding in take["bindings"].items():
        if material in replaced:
            for axis, channel in enumerate(event["paletteModifierRgba8"]):
                yield material, "_TintColor." + _AXES[axis], None, _float32(channel / 255)
        for channel in binding["curves"]:
            code = channel["code"]
            if material in replaced and code in (6, 9):
                continue
            for prop in _PROPERTIES[code]:
                yield material, prop, channel, None


def _merge_similar(intervals, row):
    start, stop, value, slope = row
    if intervals:
        prior_start, prior_stop, prior_value, prior_slope = intervals[-1]
        prior_end = prior_value + prior_slope * (prior_stop - prior_start)
        if isclose(prior_end, value, abs_tol=1e-9) and isclose(prior_slope, slope, abs_tol=1e-9):
            intervals[-1] = (prior_start, stop, prior_value, prior_slope)
            return
    intervals.append(row)


def _merge_segments(segments, rest, duration, holds=None):
    """``holds`` (``REMOVAL_HOLD_RULE``, None = the previous behaviour, rest whenever no segment is active): one bool
    per segment, True when its event keeps its last value on removal."""
    points = defaultdict(list, {0.: [], _float32(duration): []})
    for identifier, (start, stop, value, slope, priority) in enumerate(segments):
        first, last = _float32(start), _float32(stop)
        if first < last:
            points[first].append((identifier, (priority, value, slope, first)))
            points[last].append((identifier, None))
    intervals, active = [], {}
    carry = rest
    stamps = sorted(points)
    for start, stop in zip(stamps, stamps[1:]):
        ended = []
        for identifier, sample in points[start]:
            if sample is None:
                if active.pop(identifier, None) is not None:
                    ended.append(identifier)
            else:
                active[identifier] = sample
        if active:
            _, value, slope, first = max(active.values(), key=lambda row: row[0])
            _merge_similar(intervals, (start, stop, value + slope * (start - first), slope))
            continue
        if holds is not None and ended:
            rules = {holds[identifier] for identifier in ended}
            if len(rules) > 1:
                raise ValueError("A SIFAC material property loses a holding and a restoring cue at one time, whose "
                                 "order the removal rule does not settle.")
            if rules == {True}:
                prior_start, prior_stop, prior_value, prior_slope = intervals[-1]
                carry = prior_value + prior_slope * (prior_stop - prior_start)
            else:
                carry = rest
        _merge_similar(intervals, (start, stop, carry if holds is not None else rest, 0.))
    return intervals


def _native_keys(intervals):
    keys = []
    inbound = 0.
    for index, (start, stop, value, slope) in enumerate(intervals):
        keys.append([start, value, inbound, slope, False])
        inbound = slope
        end_value = value + slope * (stop - start)
        if index + 1 == len(intervals):
            keys.append([stop, end_value, slope, 0., False])
            continue
        following_value = intervals[index + 1][2]
        if isclose(end_value, following_value, abs_tol=1e-7):
            continue
        left = _previous_float32(stop)
        if slope and left > start:
            keys.append([left, value + slope * (left - start), slope, 0., True])
        else:
            keys[-1][4] = True
        inbound = 0.
    return keys


def compile_native_material_curves(program, *, duration, byte_quantized_ramps=False, source_lane_ends=False,
                                   activation_speed=False, removal_hold=False, cue_fade_expiry="next_frame"):
    """Return score-clock keys for the verified Unity stage material adapter.

    ``byte_quantized_ramps`` (default off = the previous behaviour, which rejects such a ramp): a packed colour
    channel (code 6/9) that interpolates between two distinct stored bytes is evaluated at every 60 fps lane
    frame as ``(trunc(lerp(source)) & 255) / 255`` and held (step) until the next frame. Every other channel,
    and every channel without such a ramp, compiles exactly as before.

    ``source_lane_ends`` (default off = the previous behaviour, which refuses events of the source lane rules;
    only with ``byte_quantized_ramps``): ``SOURCE_LANE_RULE`` for the loop-mode 0 events of
    ``compile_cues(loop0="clip_end")`` lanes. Other events compile exactly as before; loop-mode 2 material takes
    are refused. A clip_end event of ``compile_cues(take_advance="engine")`` starts at its ``takeAdvance``
    (``TAKE_ADVANCE_LANE_RULE``).

    ``activation_speed`` (default off = the previous behaviour, which refuses events that carry a take ``speed``):
    ``ACTIVATION_SPEED_RULE`` for the events of ``compile_cues(rate="engine_double")`` lanes; an event without a
    speed compiles exactly as before.

    ``removal_hold`` (default off = the previous behaviour, where a property rests whenever no event is active):
    ``REMOVAL_HOLD_RULE``; a property keeps the end value of a loop-mode 1/2 event until another event writes it; a
    loop-mode 2 event first plays on to the end of its running cycle and holds the take-end value.

    ``cue_fade_expiry`` (default ``"next_frame"`` = the previous fade start): ``"dispatch_frame"`` applies
    ``CUE_FADE_EXPIRY_RULE`` (r18 F4) to the ``source_lane_ends`` cue fade. ``ENGINE_MATERIAL_OPTIONS`` are the
    options that go with ``sifac_stage_program.ENGINE_SCENE_OPTIONS``.

    An event with ``freezeStart`` (``compile_cues(take_advance="engine")`` loop-mode 1/3 lanes) holds its frozen take
    time from there to its lane end (``TAKE_FREEZE_LANE_RULE``).
    """
    if not 0 < duration <= 3600:
        raise ValueError("Invalid SIFAC native material program duration.")
    if cue_fade_expiry not in CUE_FADE_EXPIRY_RULES:
        raise ValueError("Choose a supported SIFAC cue fade expiry rule.")
    if source_lane_ends and not byte_quantized_ramps:
        raise ValueError("The SIFAC source lane ends need byte-quantized ramps.")
    materials = program["materials"]
    curves = defaultdict(list)
    holds = defaultdict(list)
    segment_count = 0
    for priority, event in enumerate(program["events"]):
        if event["start"] >= duration:
            continue
        take = program["takes"][event["take"]]
        fps = take["fps"]
        if not 0 < fps <= 1000:
            raise ValueError("Invalid SIFAC material take frame rate.")
        take_duration = take["endFrame"] / fps
        speed = event.get("speed", 1)
        if "speed" in event:
            if not activation_speed:
                raise ValueError("The SIFAC stage program carries engine take speeds; compile its material curves "
                                 "with activation_speed.")
            if type(speed) not in (int, float) or not isfinite(speed) or not 0 < speed <= 16:
                raise ValueError("Invalid SIFAC native material take speed.")
        sped = {"speed": speed} if speed != 1 else {}
        clip_end = event.get("laneEnd") == "clip_end"
        if "laneEnd" in event or "loop2" in event:
            if not source_lane_ends:
                raise ValueError("The SIFAC stage program uses source lane rules; compile its material curves with "
                                 "source_lane_ends.")
            if (not clip_end or "loop2" in event or event["repeat"]
                    or event["clipIn"] != event.get("takeAdvance", 0)):
                raise ValueError("The source lane rules support only loop-mode 0 SIFAC material takes.")
        fading = _fades(event, duration)
        if fading and event["replaceModifier"]:
            raise ValueError("A SIFAC cue fade over a palette-replaced modifier is not supported.")
        hold = removal_hold and event.get("loopMode") in _HOLD_LOOP_MODES
        if hold and event["replaceModifier"]:
            raise ValueError("The removal of a palette-replaced modifier on a loop-mode 1/2 SIFAC cue is not traced.")
        if hold and event["loopMode"] == 2:
            next_start = next((later["start"] for later in program["events"][priority + 1:]
                               if later["take"] == event["take"] and later["start"] > event["start"]), None)
            event = _finish_cycle(event, take_duration, speed, next_start, duration)
        freeze = _freeze_frame(event, duration)
        frozen = {} if freeze is None else {"freeze": freeze}
        for name, prop, channel, constant in _event_properties(event, take):
            if channel is None:
                pieces = [(event["start"], min(duration, event["start"] + event["duration"]), constant, 0.)]
            elif fading and channel["code"] == 6:
                pieces = _faded_alpha_pieces(channel, event, take, duration, _rest_value(materials[name], prop),
                                             **sped, expiry=cue_fade_expiry)
            else:
                values = _channel_values(materials[name], prop, channel, event)
                if byte_quantized_ramps:
                    local = _local_segments(channel, values, fps, take_duration, byte_ramps=True)
                else:  # the previous call, unchanged (callers may wrap _local_segments)
                    local = _local_segments(channel, values, fps, take_duration)
                if local is None:
                    pieces = _byte_ramp_pieces(channel, _PROPERTIES[channel["code"]].index(prop), event, take,
                                               duration, **({"hold_end": True} if clip_end else {}), **sped, **frozen)
                else:
                    pieces = _placed_segments(local, event, take_duration, duration, **sped)
                    if frozen:
                        pieces = _frozen_pieces(list(pieces), event["freezeStart"],
                                                min(duration, event["start"] + event["duration"]))
                    if clip_end:
                        pieces = [*pieces, *_end_hold(channel, values, fps, event, take_duration, duration, **sped)]
            target = curves[name, prop]
            for piece in pieces:
                segment_count += 1
                if segment_count > _SEGMENT_LIMIT:
                    raise ValueError("The native stage exceeds the material segment limit.")
                target.append((*piece, priority))
                holds[name, prop].append(hold)

    native, total_keys = [], 0
    for (name, prop), pieces in sorted(curves.items()):
        rest = _rest_value(materials[name], prop)
        if removal_hold:
            intervals = _merge_segments(pieces, rest, duration, holds[name, prop])
        else:  # the previous call, unchanged
            intervals = _merge_segments(pieces, rest, duration)
        if not intervals or all(value == rest and not slope for _, _, value, slope in intervals):
            continue
        keys = _native_keys(intervals)
        total_keys += len(keys)
        if total_keys > _KEY_LIMIT:
            raise ValueError("The native stage exceeds the material key limit.")
        native.append({"material": name, "property": prop, "keys": keys})
    return native
