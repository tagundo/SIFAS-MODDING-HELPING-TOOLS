"""Compile source spotlight joint motion for the ordinary native stage clock."""

from bisect import bisect_right
from collections import defaultdict
from math import ceil, floor, hypot, isfinite
from struct import Struct, unpack_from

from . import sifac_stage_material_curves as bma, sifac_stage_special_controls as effects


_QUATERNION = Struct("<4f")
_FLOAT = Struct("<f")
_WORD = Struct("<I")
_KEY_LIMIT = 100_000
MAX_CHANNEL_KEYS = 0xffff
MAX_CHANNEL_KEYS_RULE = (
    "the original's key locator (eboot 0x4f0090) keeps its left/right key cursors as 16-bit indices (0x4f0128 movzx "
    "eax, word [rdi+0x22]; 0x4f0136 movzx esi, cx; 0x4f015b/0x4f0176/0x4f01a4 word stores); its forward scan "
    "leaves only when the 16-bit cursor + 1 exceeds count - 1 (0x4f0130..0x4f013c), so with 65536 keys the cursor "
    "wraps to 0 and the scan never ends once the time reaches the last key: one channel holds at most 65535 keys; "
    "the skeletal evaluator 0x474620 reaches the keys only through it (0x4746ea), and no locator, "
    "evaluator or player (0x466190) code counts the keys of a take (traced for Elichika 2eb5d8df), so a take has no "
    "key budget beyond the 8 MiB BMA member cap; Elichika stage_scene_takes.read_take_channels (a7ca337a) still "
    "allows 65536 keys and needs the same bound")


def read_bma_rotations(data):
    """Read ANSK quaternion keys, including the source interpolation flags.

    Key limit (``MAX_CHANNEL_KEYS_RULE``): only a rotation channel with more than 65535 keys is refused; a take has
    no key budget of its own. A joint whose rotation is bound twice in one take is refused on its own.
    """
    if not 24 <= len(data) <= bma._MAX_BYTES or data[:8] != b"ANHD\x0c\0\0\0":
        raise ValueError("Invalid SIFAC BMA spotlight animation source.")
    fps, end = unpack_from("<2f", data, 16)
    # An end of 0 is an ordinary zero-length clip: the player clamps its time
    # to the length with no division (advance 0x466190), so it holds frame 0.
    if not 0 < fps <= 1000 or not isfinite(end) or end < 0:
        raise ValueError("Invalid SIFAC BMA spotlight animation timing.")
    header, chunks = bma._read_chunks(data, b"ANSK")
    if header is None:
        return None
    table, track_count, channel_count = header
    if track_count > bma._MAX_TRACKS or channel_count > bma._MAX_CHANNELS:
        raise ValueError("SIFAC spotlight animation exceeds the channel limit.")

    source = memoryview(data)
    tracks = bma._payload(source, chunks, table, track_count * bma._TRACK.size) if track_count else b""
    rotations = {}
    for name, channel_offset, _, count, _ in bma._TRACK.iter_unpack(tracks):
        channel_count -= count
        if channel_count < 0:
            raise ValueError("Invalid SIFAC spotlight animation channel count.")
        joint = bma._read_name(source, chunks, name)
        channels = bma._payload(source, chunks, channel_offset, count * bma._CHANNEL.size) if count else b""
        for frame_offset, value_offset, count, code in bma._CHANNEL.iter_unpack(channels):
            if code != 3 or not count:
                continue
            if joint in rotations:
                raise ValueError(f"The SIFAC spotlight take binds the rotation of joint '{joint}' twice; how the "
                                 "original resolves two bindings is not settled.")
            if count > MAX_CHANNEL_KEYS:
                raise ValueError(f"A SIFAC spotlight rotation channel has {count} keys, more than the "
                                 f"{MAX_CHANNEL_KEYS} that the original's 16-bit key cursor addresses.")
            frames = bma._payload(source, chunks, frame_offset, count * bma._FRAME.size)
            values = bma._payload(source, chunks, value_offset)
            keys, previous = [], -1.
            for frame, offset, flags in bma._FRAME.iter_unpack(frames):
                if (not isfinite(frame) or not 0 <= frame <= end or frame <= previous or offset % 4
                        or offset + _QUATERNION.size > len(values)):
                    raise ValueError("Invalid SIFAC spotlight rotation key reference.")
                quaternion = _QUATERNION.unpack_from(values, offset)
                if not all(map(isfinite, quaternion)) or hypot(*quaternion) <= 1e-10:
                    raise ValueError("Invalid SIFAC spotlight quaternion.")
                keys.append((frame, quaternion, flags))
                previous = frame
            rotations[joint] = keys
    if channel_count:
        raise ValueError("Invalid SIFAC spotlight animation channel count.")
    return {"fps": fps, "endFrame": end, "rotations": rotations}


def _continuous(quaternion, prior):
    length = hypot(*quaternion)
    sign = -1 if sum(a * b for a, b in zip(quaternion, prior)) < 0 else 1
    return tuple(sign * axis / length for axis in quaternion)


# Rotation key modes (byte +8 of a key frame) the engine samples like mode 0 (r21 A12/A13, eboot 0x474620: the only
# mode test is cmp byte [rax+8], 2 at 0x47482c, so modes 0, 1 and 3 are bit-identical; a LEFT key of mode 2 holds:
# no source rotation key uses mode 2 and these linear keys cannot express the step, so it stays refused).
# The port samples shortest-path nlerp; the engine blends nlerp and slerp by |dot|, which differs by up to 0.79 deg
# on st019 019_move_head_001 (one key pair 120 frames and 85.7 deg apart) and by 0 on the st019 sakura clips.
_LINEAR_KEY_MODES = (0, 1, 3)


def _key_values(keys, basis, fps, rest):
    times, rotations = [], []
    prior = rest
    for index, (frame, source, flags) in enumerate(keys):
        if index < len(keys) - 1 and flags & 255 not in _LINEAR_KEY_MODES:
            raise ValueError("SIFAC spotlight uses an unsupported rotation interpolation mode.")
        prior = _continuous(tuple(axis * sign for axis, sign in zip(source, basis)), prior)
        times.append(frame / fps)
        rotations.append(prior)
    return times, rotations


def _sample(times, values, phase):
    left = bisect_right(times, phase) - 1
    if left < 0 or left == len(times) - 1:
        return values[max(0, left)]
    first, second = values[left:left + 2]
    weight = (phase - times[left]) / (times[left + 1] - times[left])
    # A cue boundary can fall between authored quaternion keys.
    return _continuous(tuple(a + (b - a) * weight for a, b in zip(first, second)), first)


def _windows(first, last, clip_in, clip_length, repeat):
    if clip_length <= 0:
        # The original clamps a zero-length clip's time to 0 (min(t - L, L) when
        # looping, L otherwise; 0x4661d3..0x466209): one constant frame-0 pose.
        return [(first, last, 0.)]
    if not repeat:
        return [(first, last, clip_in)]
    end = clip_in + (last - first)
    cycles = ceil(end / clip_length) - floor(clip_in / clip_length)
    if cycles > _KEY_LIMIT:
        raise ValueError("SIFAC spotlight rotation has too many loop cycles.")
    origin = first - clip_in
    return [(max(first, origin + cycle * clip_length), min(last, origin + (cycle + 1) * clip_length),
             max(clip_in - cycle * clip_length, 0.))
            for cycle in range(floor(clip_in / clip_length), ceil(end / clip_length))]


def _f32(value):
    return _FLOAT.unpack(_FLOAT.pack(value))[0]


def _previous_f32(value):
    bits, = _WORD.unpack(_FLOAT.pack(value))
    return _FLOAT.unpack(_WORD.pack(bits - 1))[0]


def _same_rotation(left, right):
    return all(abs(a - b) <= 1e-7 for a, b in zip(left, right))


def _append_window(points, first, last, phase, times, values):
    sampled = _continuous(_sample(times, values, phase), points[-1][1])
    stamp = _f32(first)
    if _f32(points[-1][0]) == stamp:
        if _same_rotation(points[-1][1], sampled):
            points[-1] = (first, sampled, False)
        else:
            # Preserve both sides of a loop seam on Unity's float32 clock.
            before = _previous_f32(stamp) if len(points) > 1 else 0.
            if len(points) > 1 and before > _f32(points[-2][0]):
                points[-1] = (before, points[-1][1], True)
            else:
                points.pop()
            points.append((first, sampled, False))
    else:
        # Deactivating a looping skeletal take holds its last pose until the next cue.
        time, value, _ = points[-1]
        points[-1] = (time, value, True)
        points.append((first, sampled, False))

    end_phase = phase + (last - first)
    for index in range(bisect_right(times, phase), bisect_right(times, end_phase)):
        local = times[index]
        time = min(last, first + local - phase)
        if _f32(time) > _f32(points[-1][0]):
            points.append((time, _continuous(values[index], points[-1][1]), False))
    if _f32(last) > _f32(points[-1][0]):
        points.append((last, _continuous(_sample(times, values, end_phase), points[-1][1]), False))


def _curves(path, points):
    result = []
    for index, axis in enumerate("xyzw"):
        slopes = [0. if hold else (right[index] - left[index]) / (end - start)
                  for (start, left, hold), (end, right, _) in zip(points, points[1:])]
        keys = [[time, value[index], slopes[i - 1] if i else 0.,
                 slopes[i] if i < len(slopes) else 0., hold]
                for i, (time, value, hold) in enumerate(points)]
        result.append({"path": path, "property": "localRotation." + axis, "keys": keys})
    return result


def _targets(anchors, nodes):
    index, repeated = {}, set()
    for i, node in enumerate(nodes):
        if node["name"] in index:
            repeated.add(node["name"])
        index[node["name"]] = i
    names = set()
    for binding in anchors:
        current = index.get(binding["anchor"])
        while current is not None:
            node = nodes[current]
            if node["name"] in repeated:
                raise ValueError("SIFAC spotlight rotation names a repeated stage joint.")
            names.add(node["name"])
            current = node["parent"]
    return names


def build_rotation_curves(stage, cue_tracks, duration, path_by_name, basis, *, bindings="engine"):
    """Return authored active emitter rotations as stock Unity motion sidecar curves.

    ``bindings`` (default ``"engine"``, ``sifac_native_stage.SAME_JOINT_RULE``, unverified by research r20): every
    spotlight take here is a looping main without an ANMT block, which stays attached (frozen) after its window, so
    the rotation of a joint follows the most recently attached window; a window of another record that starts while
    one is still running takes the joint over from its start (cues starting at one time: source order).
    ``"previous"`` refuses such an overlap, as before.
    """
    if bindings not in ("engine", "previous"):
        raise ValueError("Choose a supported SIFAC same-joint binding rule.")
    sources = stage.get("sourceSpotlightRotations", {})
    if not sources:
        return []
    nodes = stage["hierarchy"]["nodes"]
    rest = {node["name"]: node["rotation"] for node in nodes}
    windows = effects.compile_spotlight_cues(cue_tracks, rest, stage["sourceMaterialEmission"], sources)
    material_takes = {take["name"] for take in stage.get("materialTakes", [])}
    poses = defaultdict(list)
    for window in windows:
        take = sources.get(window["motion"])
        first, last = window["start"], min(duration, window["start"] + window["duration"])
        if take is None or last <= first:
            continue
        if not window["repeat"] or window["motion"] in material_takes:
            raise ValueError("SIFAC spotlight rotation needs the source clip's removal behavior.")
        if "kind3Clip" in window:
            raise ValueError("SIFAC spotlight rotation of an engine-rate kind-3 cue runs at 2x and then follows its "
                             "cue fade, which this rotation sampler does not model.")
        for name in _targets(window["bindings"], nodes) & take["rotations"].keys():
            poses[name].append((window, take, first, last))

    curves, key_count = [], 0
    for name, spans in sorted(poses.items()):
        if bindings == "engine":  # the last attached window owns the rotation (SAME_JOINT_RULE)
            spans = [(window, take, first, min(last, spans[index + 1][2]) if index + 1 < len(spans) else last)
                     for index, (window, take, first, last) in enumerate(spans)]
            spans = [span for span in spans if span[3] > span[2]]
        points = [(0., rest[name], True)]
        end = 0.
        for window, take, first, last in spans:
            if _f32(first) < _f32(end):
                raise ValueError("SIFAC spotlight stage joint needs concurrent rotation blending.")
            end = last
            length = take["endFrame"] / take["fps"]
            times, values = _key_values(take["rotations"][name], basis, take["fps"], rest[name])
            if all(_same_rotation(value, points[-1][1]) for value in values):
                continue
            for start, stop, phase in _windows(first, last, window["clipIn"], length, window["repeat"]):
                if stop > start:
                    _append_window(points, start, stop, phase, times, values)
                if (len(points) * 4 + key_count) > _KEY_LIMIT:
                    raise ValueError("The native stage exceeds the spotlight rotation key limit.")
        if len(points) > 1:
            key_count += len(points) * 4
            curves.extend(_curves(path_by_name[name], points))
    return curves
