"""Project an ordinary SIFAC stage color program onto native material curves."""

from collections import defaultdict
from math import ceil, floor, isclose, isfinite, trunc
from struct import Struct


_FLOAT = Struct("<f")
_WORD = Struct("<I")
_KEY_LIMIT = 100_000
_SEGMENT_LIMIT = 100_000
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


def _local_segments(channel, values, fps, duration):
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
            raise ValueError("SIFAC stage uses an animated packed-color ramp requiring byte quantization.")
        rows.append((start, stop, first, first if modes[index] == 2 else last))
    rows.append((times[-1], duration, values[-1], values[-1]))
    return [row for row in rows if row[0] < row[1] and row[0] < duration]


def _placed_segments(local, event, take_duration, duration):
    start = event["start"]
    stop = min(duration, start + event["duration"])
    phase = event["clipIn"]
    if not 0 <= phase <= 3600 or not isfinite(take_duration) or take_duration <= 0:
        raise ValueError("Invalid SIFAC native material clip phase.")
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


def _event_properties(event, take):
    replaced = set(event["replaceModifier"])
    if ((event["multiplyEmission"] or replaced) and event["paletteIndex"] != 0
            and event["paletteRgba"] is None):
        raise ValueError("The SIFAC stage cue needs its source character palette and selector.")
    if event["paletteIndex"] == 0 and event["paletteRgba"] is None:
        raise ValueError("The SIFAC stage cue needs its source character palette.")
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


def _merge_segments(segments, rest, duration):
    points = defaultdict(list, {0.: [], _float32(duration): []})
    for identifier, (start, stop, value, slope, priority) in enumerate(segments):
        first, last = _float32(start), _float32(stop)
        if first < last:
            points[first].append((identifier, (priority, value, slope, first)))
            points[last].append((identifier, None))
    intervals, active = [], {}
    stamps = sorted(points)
    for start, stop in zip(stamps, stamps[1:]):
        for identifier, sample in points[start]:
            if sample is None:
                active.pop(identifier, None)
            else:
                active[identifier] = sample
        if active:
            _, value, slope, first = max(active.values(), key=lambda row: row[0])
            _merge_similar(intervals, (start, stop, value + slope * (start - first), slope))
        else:
            _merge_similar(intervals, (start, stop, rest, 0.))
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


def compile_native_material_curves(program, *, duration):
    """Return score-clock keys for the verified Unity stage material adapter."""
    if not 0 < duration <= 3600:
        raise ValueError("Invalid SIFAC native material program duration.")
    materials = program["materials"]
    curves = defaultdict(list)
    segment_count = 0
    for priority, event in enumerate(program["events"]):
        if event["start"] >= duration:
            continue
        take = program["takes"][event["take"]]
        fps = take["fps"]
        if not 0 < fps <= 1000:
            raise ValueError("Invalid SIFAC material take frame rate.")
        take_duration = take["endFrame"] / fps
        for name, prop, channel, constant in _event_properties(event, take):
            if channel is None:
                pieces = [(event["start"], min(duration, event["start"] + event["duration"]), constant, 0.)]
            else:
                values = _channel_values(materials[name], prop, channel, event)
                local = _local_segments(channel, values, fps, take_duration)
                pieces = _placed_segments(local, event, take_duration, duration)
            target = curves[name, prop]
            for piece in pieces:
                segment_count += 1
                if segment_count > _SEGMENT_LIMIT:
                    raise ValueError("The native stage exceeds the material segment limit.")
                target.append((*piece, priority))

    native, total_keys = [], 0
    for (name, prop), pieces in sorted(curves.items()):
        rest = _rest_value(materials[name], prop)
        intervals = _merge_segments(pieces, rest, duration)
        if not intervals or all(value == rest and not slope for _, _, value, slope in intervals):
            continue
        keys = _native_keys(intervals)
        total_keys += len(keys)
        if total_keys > _KEY_LIMIT:
            raise ValueError("The native stage exceeds the material key limit.")
        native.append({"material": name, "property": prop, "keys": keys})
    return native
