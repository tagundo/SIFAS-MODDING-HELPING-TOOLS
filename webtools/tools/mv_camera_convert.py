"""Convert user-authored Noesis-llsifac camera JSON into MV Studio camera JSON.

Run from the ModTools checkout, for example:

    python -m webtools.tools.mv_camera_convert source.json shot.json \
        --source-axes unity-left-handed-y-up --source-forward positive-z \
        --meters-per-unit 1 --source-fov vertical-degrees

The upstream format records Y-up and XYZW quaternions, but omits the camera's
local viewing direction, length scale and FOV axis. Select those conventions
for your source. Use the timestamps in the export, including an off-grid
endpoint. Noesis exports holds as repeated samples without cut markers. The
converter preserves those samples; the shot importer interpolates between them
when the input and native sampling grids differ.
"""

import argparse
import json
import math
from pathlib import Path

from webtools.core.mv_studio_camera_import import (
    MAX_FILE_BYTES, _CONVENTIONS, _MAX_CAMERA_FRAMES, _MAX_SECONDS, _number,
    _read_frames, _reverse_facing, _unique_object, _vector,
)


_AXES = ("unity-left-handed-y-up", "right-handed-y-up")
_FORWARD = ("positive-z", "negative-z")
_FOV = ("vertical-degrees", "horizontal-degrees")
_SOURCE_FIELDS = {"format", "name", "fps", "frame_count", "up_axis", "frames"}
_SOURCE_FRAME_FIELDS = {"t", "pos", "rot", "fov"}


def convert(raw: bytes, *, source_axes: str, source_forward: str, meters_per_unit: float,
            source_fov: str, source_aspect: float | None = None) -> bytes:
    if source_axes not in _AXES or source_forward not in _FORWARD or source_fov not in _FOV:
        raise ValueError("Choose the camera source axes, forward direction and field-of-view convention.")
    scale = _number(meters_per_unit, 0, 1_000_000, "meter scale")
    if scale == 0:
        raise ValueError("The number of meters per source unit must be positive.")
    if source_fov == "horizontal-degrees":
        aspect = _number(source_aspect, 0, 100, "source width-to-height aspect ratio")
        if aspect == 0:
            raise ValueError("The source width-to-height aspect ratio must be positive.")
    elif source_aspect is not None:
        raise ValueError("Only horizontal fields of view require a source aspect ratio.")

    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_FILE_BYTES:
        raise ValueError("Choose a Noesis camera JSON file up to 16 MiB.")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError("The Noesis camera track is not valid UTF-8 JSON.") from error
    if (not isinstance(doc, dict) or doc.keys() != _SOURCE_FIELDS or doc["format"] != "sifac-camera/1"
            or doc["up_axis"] != "y" or not isinstance(doc["name"], str)):
        raise ValueError("Choose a Y-up Noesis camera export in sifac-camera/1 format.")
    if _number(doc["fps"], 0, 1000, "source frame rate") == 0:
        raise ValueError("The Noesis camera frame rate must be positive.")
    frames = doc["frames"]
    if (not isinstance(frames, list) or type(doc["frame_count"]) is not int
            or len(frames) != doc["frame_count"] or not 2 <= len(frames) <= _MAX_CAMERA_FRAMES):
        raise ValueError(f"The declared Noesis frame count must match 2–{_MAX_CAMERA_FRAMES} samples.")

    converted = []
    for frame in frames:
        if not isinstance(frame, dict) or frame.keys() != _SOURCE_FRAME_FIELDS:
            raise ValueError("Each Noesis camera sample needs t, pos, rot, and fov.")
        stamp = _number(frame["t"], 0, _MAX_SECONDS, "sample time")
        position = [axis * scale for axis in _vector(frame["pos"], 3, 1_000_000_000_000, "position")]
        rotation = _vector(frame["rot"], 4, 1_000_000, "rotation")
        fov = _number(frame["fov"], 0.01, 179.99, "field of view")
        if source_axes == "right-handed-y-up":
            # Mirror X to enter Unity space, including the quaternion's axial-vector signs.
            position[0] = -position[0]
            rotation[1] = -rotation[1]
            rotation[2] = -rotation[2]
        if source_forward == "negative-z":
            rotation = _reverse_facing(rotation)
        if source_fov == "horizontal-degrees":
            fov = math.degrees(2 * math.atan(math.tan(math.radians(fov) / 2) / aspect))
        converted.append({"time": stamp, "position": position, "rotation": rotation, "fov": fov})

    output = json.dumps({**_CONVENTIONS, "frames": converted}, allow_nan=False, separators=(",", ":")).encode()
    _read_frames(output)  # Validate the exact bytes accepted by the shot importer before writing a file.
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description="Convert your Noesis sifac-camera/1 JSON to MV Studio camera JSON.")
    parser.add_argument("source", type=Path, help="Noesis camera JSON input")
    parser.add_argument("output", type=Path, help="New MV Studio camera JSON file")
    parser.add_argument("--source-axes", choices=_AXES, required=True, help="Handedness of your Y-up source")
    parser.add_argument("--source-forward", choices=_FORWARD, required=True, help="View direction at identity rotation")
    parser.add_argument("--meters-per-unit", type=float, required=True, help="Meters represented by one source position unit")
    parser.add_argument("--source-fov", choices=_FOV, required=True, help="Lens axis of the source angles")
    parser.add_argument("--source-aspect", type=float, help="Source width divided by height, required for horizontal FOV")
    args = parser.parse_args(argv)
    try:
        with args.source.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        converted = convert(data, source_axes=args.source_axes, source_forward=args.source_forward,
                            meters_per_unit=args.meters_per_unit, source_fov=args.source_fov,
                            source_aspect=args.source_aspect)
        with args.output.open("xb") as stream:
            stream.write(converted)
    except (OSError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
