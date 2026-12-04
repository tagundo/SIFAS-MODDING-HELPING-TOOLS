"""Import a generic camera track into the sample grid of an editable native shot.

The UTF-8 JSON object has the following fields, with exactly these conventions:

    {"format":"mv-camera-track/1",
     "coordinateSystem":"unity-left-handed-y-up-z-forward",
     "timeUnit":"seconds", "positionUnit":"meters",
     "rotationFormat":"quaternion-xyzw", "fovUnit":"vertical-degrees",
     "frames":[{"time":0, "position":[1,2,-3], "rotation":[0,0,0,1], "fov":40},
               {"time":1, "position":[2,2,-3], "rotation":[0,0,0,1], "fov":45}]}

Times are strictly increasing seconds relative to the first frame at zero.
Positions and rotations describe the camera in Unity world coordinates. With
the identity rotation, the camera looks towards +Z and its up axis is +Y.
The returned frames retain the selected shot's native sample times. Fields of
view and positions interpolate linearly, and rotations use the shortest arc.
The native rig looks along its local -Z, so its stored rotation includes a
half turn around local +Y.
"""

import json
import math

from .mv_studio_timeline import _MAX_CAMERA_FRAMES, _MAX_SECONDS, _camera_rotation


MAX_FILE_BYTES = 16 * 1024 * 1024
_CONVENTIONS = {
    "format": "mv-camera-track/1",
    "coordinateSystem": "unity-left-handed-y-up-z-forward",
    "timeUnit": "seconds",
    "positionUnit": "meters",
    "rotationFormat": "quaternion-xyzw",
    "fovUnit": "vertical-degrees",
}
_FRAME_FIELDS = {"time", "position", "rotation", "fov"}
_TIME_TOLERANCE = 0.000001


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("The camera track repeats a JSON field.")
        result[key] = value
    return result


def _number(value, lower, upper, field):
    # The comparisons reject nonfinite floats and integers too large to convert to float.
    if type(value) not in (int, float) or not lower <= value <= upper:
        raise ValueError(f"The camera track has an invalid {field}.")
    return float(value)


def _vector(value, length, bound, field):
    if not isinstance(value, list) or len(value) != length:
        raise ValueError(f"The camera track has an invalid {field}.")
    return [_number(axis, -bound, bound, field) for axis in value]


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _reverse_facing(rotation):
    """Right-multiply an XYZW rotation by a half turn around its local +Y."""
    x, y, z, w = rotation
    return [-z, w, x, -y]


def _read_frames(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_FILE_BYTES:
        raise ValueError("Choose a camera track JSON file up to 16 MiB.")
    try:
        track = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("The camera track is not valid UTF-8 JSON.") from error
    if (not isinstance(track, dict) or track.keys() != _CONVENTIONS.keys() | {"frames"}
            or any(track[key] != value for key, value in _CONVENTIONS.items())):
        raise ValueError("The camera track must declare the supported version, axes, units, and rotation format.")
    source_frames = track["frames"]
    if not isinstance(source_frames, list) or not 2 <= len(source_frames) <= _MAX_CAMERA_FRAMES:
        raise ValueError(f"The camera track needs 2–{_MAX_CAMERA_FRAMES} samples.")

    frames = []
    for source in source_frames:
        if not isinstance(source, dict) or source.keys() != _FRAME_FIELDS:
            raise ValueError("Each camera sample needs a time, position, rotation, and field of view.")
        stamp = _number(source["time"], 0, _MAX_SECONDS, "sample time")
        if (not frames and stamp != 0) or (frames and stamp <= frames[-1]["time"]):
            raise ValueError("Camera sample times must start at zero and increase strictly.")
        position = _vector(source["position"], 3, 1_000_000, "position")
        rotation = _vector(source["rotation"], 4, 1_000_000, "rotation")
        if math.hypot(*rotation) < 1e-10:
            raise ValueError("The camera rotation quaternion must be nonzero.")
        rotation = _camera_rotation(_reverse_facing(rotation))
        if frames and _dot(frames[-1]["rotation"], rotation) < 0:
            rotation = [-axis for axis in rotation]
        fov = _number(source["fov"], 0.01, 179.99, "field of view")
        frames.append({"time": stamp, "position": position, "rotation": rotation, "fov": fov})
    return frames


def _shot_grid(shot):
    if not isinstance(shot, dict):
        raise ValueError("Choose an editable native camera shot.")
    editable = shot.get("editableValues")
    values = shot.get("values")
    if (not isinstance(editable, list) or "keyframes" not in editable or not isinstance(values, dict)
            or values.get("playableClass") != "AnimationPlayableAsset"
            or values.get("clipIn", 0) != 0 or values.get("timeScale", 1) != 1):
        raise ValueError("Choose an editable native camera shot with no source trim or speed change.")
    duration = _number(shot.get("duration"), 0, _MAX_SECONDS, "shot duration")
    baseline = values.get("keyframes")
    if not isinstance(baseline, list) or not 2 <= len(baseline) <= _MAX_CAMERA_FRAMES:
        raise ValueError("The selected camera shot has no native sample grid.")
    times = []
    for point in baseline:
        time = _number(point.get("time") if isinstance(point, dict) else None, 0, duration, "shot sample time")
        if times and time <= times[-1]:
            raise ValueError("The selected camera shot has an invalid native sample grid.")
        times.append(time)
    if times[0] != 0 or times[-1] != duration:
        raise ValueError("The selected camera shot has an incomplete native sample grid.")
    return times


def _lerp(left, right, fraction):
    return left + (right - left) * fraction


def _slerp(left, right, fraction):
    cosine = min(1.0, _dot(left, right))
    if cosine > 0.9995:
        return _camera_rotation([_lerp(a, b, fraction) for a, b in zip(left, right)])
    angle = math.acos(cosine)
    divisor = math.sin(angle)
    first = math.sin((1 - fraction) * angle) / divisor
    second = math.sin(fraction * angle) / divisor
    return _camera_rotation([a * first + b * second for a, b in zip(left, right)])


def replace_shot_keyframes(raw: bytes, shot: dict, *, fit_to_shot: bool = False) -> list[dict]:
    """Return replacement ``values.keyframes`` for a shot from ``parse_timeline``.

    By default the end of the source must match the shot within one microsecond
    (JSON timestamp rounding). With ``fit_to_shot=True`` the full source is
    uniformly retimed to the selected shot's duration. The caller still applies
    the edit and handles undo or native export through the normal editor path.
    """
    if type(fit_to_shot) is not bool:
        raise ValueError("Choose whether to fit the camera track to the shot.")
    times = _shot_grid(shot)
    frames = _read_frames(raw)
    source_end = frames[-1]["time"]
    if not fit_to_shot and abs(source_end - times[-1]) > _TIME_TOLERANCE:
        raise ValueError("The camera track duration differs from the shot. Choose Fit to shot or retime the source.")

    result = []
    frame_index = 0
    for time in times:
        if time == times[-1]:
            result.append({**frames[-1], "time": time})
            break
        source_time = time / times[-1] * source_end if fit_to_shot else min(time, source_end)
        while frame_index + 1 < len(frames) - 1 and frames[frame_index + 1]["time"] < source_time:
            frame_index += 1
        left, right = frames[frame_index:frame_index + 2]
        if source_time == left["time"] or source_time == right["time"]:
            point = left if source_time == left["time"] else right
            result.append({**point, "time": time})
            continue
        fraction = (source_time - left["time"]) / (right["time"] - left["time"])
        position = [_lerp(a, b, fraction) for a, b in zip(left["position"], right["position"])]
        rotation = _slerp(left["rotation"], right["rotation"], fraction)
        result.append({"time": time, "position": position, "rotation": rotation,
                       "fov": _lerp(left["fov"], right["fov"], fraction)})
    return result
