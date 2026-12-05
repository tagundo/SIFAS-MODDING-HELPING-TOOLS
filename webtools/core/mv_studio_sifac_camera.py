"""Adapt a BSCAM source to an editable or native MV camera track."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
import math
import struct

from .mv_studio_camera_import import MAX_FILE_BYTES, _dot, _number, _reverse_facing, _slerp, _vector
from .mv_studio_timeline import _MAX_CAMERA_FRAMES, _MAX_SECONDS, _camera_rotation


_HEADER = struct.Struct("<4sII4sff4i10fI4Q")


def _preflight(raw):
    if not isinstance(raw, bytes) or not _HEADER.size <= len(raw) <= MAX_FILE_BYTES:
        raise ValueError("Choose a BSCAM camera file up to 16 MiB.")
    magic, _, _, _, fps, end, *fields = _HEADER.unpack_from(raw)
    if magic != b"BSCM" or not 0 < fps <= 1000 or not 0 <= end < _MAX_CAMERA_FRAMES or not end.is_integer():
        raise ValueError("The BSCAM camera has an invalid header or timing.")
    counts = fields[:4]
    if counts[2] != 0:
        raise ValueError("Animated BSCAM camera scale is unsupported.")
    spans = []
    for count, offset, width in zip(counts, fields[-4:], (20, 24, 20, 12)):
        if not 0 <= count <= end + 1 or count and not _HEADER.size <= offset <= len(raw) - count * width:
            raise ValueError("The BSCAM camera has an invalid channel table.")
        if count:
            spans.append((offset, offset + count * width))
    ordered = sorted(spans)
    if any(left[1] > right[0] for left, right in zip(ordered, ordered[1:])):
        raise ValueError("The BSCAM camera channel tables overlap.")
    return fps, int(end), counts


def _linear(left, right, fraction):
    return [a + (b - a) * fraction for a, b in zip(left, right)]


def _rotation(left, right, fraction):
    # The reference viewer samples BSCAM rotations with a shortest-arc slerp.
    if _dot(left, right) < 0:
        right = [-axis for axis in right]
    return _slerp(left, right, fraction)


@dataclass(frozen=True)
class _Channel:
    times: tuple
    values: tuple
    holds: frozenset

    def sample(self, frame, interpolate, *, before_cut=False):
        right = bisect_left(self.times, frame) if before_cut else bisect_right(self.times, frame)
        if right == 0:
            return self.values[0].copy()
        left = right - 1
        if right == len(self.times) or self.times[left] == frame or self.times[left] in self.holds:
            return self.values[left].copy()
        fraction = (frame - self.times[left]) / (self.times[right] - self.times[left])
        return interpolate(self.values[left], self.values[right], fraction)

    def cut_frames(self):
        return {right for left, right in zip(self.times, self.times[1:]) if left in self.holds}


def _channel(keys, base, holds, count, end, convert):
    times = tuple(frame for frame, _ in keys)
    holds = frozenset(holds)
    if (len(times) != count or any(not 0 <= frame <= end for frame in times)
            or any(left >= right for left, right in zip(times, times[1:])) or not holds.issubset(times)):
        raise ValueError("The BSCAM camera has invalid or missing channel keys.")
    values = tuple(convert(value) for _, value in keys) if keys else (convert(base),)
    return _Channel(times, values, holds)


def build_track(raw: bytes, *, parse_bscam, track_id: str, name: str, timeline_start: float,
                source_axes: str, source_forward: str, meters_per_unit: float,
                source_fov: str, source_aspect: float | None = None, source_start_frame: int = 0,
                playback_duration: float | None = None) -> dict:
    """Build an editable camera track with hard cuts on the source frame grid.

    Pass ``sifac_bmarc.parse_bscam`` from Noesis-llsifac with hold support. Source
    coordinates and the insertion time come from the caller. This function does
    not align the camera with audio or a dance take, or write project files.
    """
    if not isinstance(track_id, str) or not track_id or not isinstance(name, str) or not name:
        raise ValueError("Choose a camera track name and identity.")
    if (source_axes not in {"unity-left-handed-y-up", "right-handed-y-up", "right-handed-y-up-reflect-z"}
            or source_forward not in {"positive-z", "negative-z"}
            or source_fov not in {"vertical-degrees", "horizontal-degrees"}):
        raise ValueError("Choose the camera source axes, forward direction and field-of-view convention.")
    scale = _number(meters_per_unit, 0, 1_000_000, "meter scale")
    if not scale:
        raise ValueError("The number of meters per source unit must be positive.")
    if source_fov == "horizontal-degrees":
        source_aspect = _number(source_aspect, 0, 100, "source width-to-height aspect ratio")
        if not source_aspect:
            raise ValueError("The source width-to-height aspect ratio must be positive.")
    elif source_aspect is not None:
        raise ValueError("Only horizontal fields of view require a source aspect ratio.")

    fps, end, counts = _preflight(raw)
    start = _number(timeline_start, 0, _MAX_SECONDS, "timeline start")
    if type(source_start_frame) is not int or not 0 <= source_start_frame < end:
        raise ValueError("Choose a source start frame before the end of the BSCAM camera.")
    stop = end if playback_duration is None else min(
        end, source_start_frame + fps * _number(playback_duration, 0.001, _MAX_SECONDS, "playback duration"))
    if start + (stop - source_start_frame) / fps > _MAX_SECONDS:
        raise ValueError("The BSCAM camera extends past the MV editor's timeline limit.")
    camera = parse_bscam(raw, name).camera
    if (getattr(camera, "fps", None) != fps or getattr(camera, "end_frame", None) != end
            or not all(hasattr(camera, field) for field in ("translation_holds", "rotation_holds", "fov_holds"))):
        raise ValueError("Choose a Noesis BSCAM decoder that retains outgoing hold keys.")

    reflect_x = source_axes == "right-handed-y-up"
    reflect_z = source_axes == "right-handed-y-up-reflect-z"

    def position(value):
        values = [axis * scale for axis in _vector(list(value), 3, 1_000_000_000_000, "position")]
        if reflect_x:
            values[0] = -values[0]
        elif reflect_z:
            values[2] = -values[2]
        return _vector(values, 3, 1_000_000, "position")

    def rotation(value):
        x, y, z, w = _vector(list(value), 4, 1_000_000, "rotation")
        if math.hypot(x, y, z, w) < 1e-10:
            raise ValueError("The camera rotation quaternion must be nonzero.")
        if reflect_x:
            values = [x, -y, -z, w]
        elif reflect_z:
            values = [-x, -y, z, w]
        else:
            values = [x, y, z, w]
        # The editor stores a -Z camera in Unity coordinates. A reflection
        # about Z also changes which local axis the source camera looks down.
        if (source_forward == "positive-z") != reflect_z:
            values = _reverse_facing(values)
        return _camera_rotation(values)

    def field_of_view(value):
        angle = _number(value, 0.01, 179.99, "field of view")
        if source_aspect is not None:
            angle = math.degrees(2 * math.atan(math.tan(math.radians(angle) / 2) / source_aspect))
        return [_number(angle, 0.01, 179.99, "field of view")]

    translation = _channel(camera.translation, camera.base_pos, camera.translation_holds, counts[0], end, position)
    orientation = _channel(camera.rotation, camera.base_rot, camera.rotation_holds, counts[1], end, rotation)
    lens = _channel(camera.fov, camera.base_fov, camera.fov_holds, counts[3], end, field_of_view)
    cuts = {frame for frame in translation.cut_frames() | orientation.cut_frames() | lens.cut_frames()
            if source_start_frame < frame <= stop}
    if math.ceil(stop) - source_start_frame + 1 + len(cuts) > _MAX_CAMERA_FRAMES or len(cuts) >= 12_000:
        raise ValueError("The BSCAM camera has too many samples or cuts for the MV editor.")

    boundaries = [source_start_frame, *sorted(cuts), stop]
    events = []
    for number, (first, last) in enumerate(zip(boundaries, boundaries[1:]), 1):
        shot_start = start + (first - source_start_frame) / fps
        duration = (start + (last - source_start_frame) / fps) - shot_start
        frames = []
        for frame in (*range(first, math.ceil(last)), last):
            # At a shared boundary the editor selects the incoming shot. The
            # outgoing shot still needs its left-hand limit to prevent blending.
            before_cut = first < frame == last and frame in cuts
            frames.append({
                "time": duration if frame == last else (frame - first) / fps,
                "position": translation.sample(frame, _linear, before_cut=before_cut),
                "rotation": orientation.sample(frame, _rotation, before_cut=before_cut),
                "fov": lens.sample(frame, _linear, before_cut=before_cut)[0],
            })
        events.append({"id": f"{track_id}:{number}", "label": f"{name} {number}", "start": shot_start,
                       "duration": duration, "values": {"keyframes": frames}, "editableValues": ["keyframes"]})
    return {"id": track_id, "kind": "camera", "label": name, "events": events}


def bind_native_track(raw, tracks, source):
    """Replace the native MainCamera shots with the source's complete 60 Hz frames."""
    rate, _, _ = _preflight(raw)
    if rate != 60:
        raise ValueError("Import a 60 Hz BSCAM source for the native MV camera.")
    main = [track for track in tracks if track["kind"] == "camera"
            and track.get("binding", "").endswith("/Cameras/MainCamera")]
    if len(main) != 1:
        raise ValueError("This native timeline needs one bound main camera track.")
    track, = main
    timing = {"clipIn": 0., "timeScale": 1., "easeIn": 0., "easeOut": 0.,
              "blendIn": -1., "blendOut": -1., "preExtrapolationMode": 0,
              "postExtrapolationMode": 0, "preExtrapolationTime": 0., "postExtrapolationTime": 0.}
    origin = dict.fromkeys("xyz", 0.)
    template = next((event for event in track["events"]
                     if {"keyframes", *timing} <= set(event["editableValues"])
                     and event["values"].get("playableClass") == "AnimationPlayableAsset"
                     and event["values"]["clipIn"] == 0 and event["values"]["timeScale"] == 1
                     and len(event["values"]["keyframes"]) > 1
                     and event["values"]["keyframes"][1]["time"] == 1 / rate
                     and event["values"].get("m_Position") == origin
                     and event["values"].get("m_EulerAngles") == origin
                     and event["values"].get("m_RemoveStartOffset") == 0), None)
    if template is None:
        raise ValueError("The native main camera has no editable, untrimmed 60 Hz shot.")

    events = []
    # When a soundtrack stops between frames, retain the last complete source
    # frame. Each earlier boundary is a cut and must remain on the source grid.
    start = source["events"][0]["start"]
    for index, shot in enumerate(source["events"]):
        frame_count = math.floor(shot["duration"] * rate + 1e-7)
        if not frame_count:
            continue
        duration = frame_count / rate
        relative_start = round((shot["start"] - start) * rate)
        points = shot["values"]["keyframes"][:frame_count + 1]
        if (len(points) != frame_count + 1
                or any(abs(point["time"] * rate - i) > 1e-6 for i, point in enumerate(points))
                or index < len(source["events"]) - 1 and abs(shot["duration"] * rate - frame_count) > 1e-6):
            raise ValueError("The BSCAM shots do not match the native camera frame grid.")
        values = {**template["values"], **timing,
                  "keyframes": [{**point, "time": min(duration, i / rate)} for i, point in enumerate(points)]}
        event = {**template, "label": shot["label"], "start": start + relative_start / rate,
                 "duration": duration, "values": values}
        if events:
            event.update(id=f"{track['id']}:u{len(events)}", sourceEvent=template["id"])
            event["editableValues"] = [key for key in event["editableValues"] if key in timing or key == "keyframes"]
        events.append(event)
    if not events:
        raise ValueError("The native camera needs at least one complete source frame.")
    return {**track, "events": events}
