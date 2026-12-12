"""Read the installed original-engine stage transform sidecar for Web Studio."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from struct import Struct


_MAX_BYTES = 5 << 20
_HEADER = Struct("<8sIfIHH")
_CURVE = Struct("<HBI")
_KEY = Struct("<ffffB")
_BEAM = Struct("<HBHH7f")
_NAME = re.compile(r"[A-Za-z0-9_-]+")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VERSIONS = (b"MVSTG01\0", b"MVSTG02\0", b"MVSTG03\0", b"MVSTG04\0")
_INVALID = "The installed stage motion is invalid or belongs to another stage."


def _require(condition):
    if not condition:
        raise ValueError(_INVALID)


class _Reader:
    def __init__(self, data):
        self.data = memoryview(data)
        self.offset = 0

    def take(self, length):
        end = self.offset + length
        _require(end <= len(self.data))
        part, self.offset = self.data[self.offset:end], end
        return part

    def unpack(self, format_):
        return format_.unpack(self.take(format_.size))

    def text(self, length, limit):
        _require(0 < length <= limit)
        return self.take(length).tobytes().decode("utf-8")


def _transform_path(path):
    return path.isprintable() and "\\" not in path and all(
        part not in {"", ".", ".."} for part in path.split("/"))


def _curves(reader, count, *, duration, properties, available, materials=False):
    result, seen = [], set()
    for _ in range(count):
        length, lane, keys = reader.unpack(_CURVE)
        _require(lane < properties and 0 < keys <= available)
        path = reader.text(length, 512)
        _require((len(path) <= 128 and path.isprintable() if materials else _transform_path(path))
                 and (path, lane) not in seen)
        seen.add((path, lane))
        data = reader.take(keys * _KEY.size)
        last = -1.
        for time, value, left, right, hold in _KEY.iter_unpack(data):
            _require(last < time <= duration and time >= 0 and abs(value) <= 10000
                     and abs(left) <= 1e8 and abs(right) <= 1e8 and hold in (0, 1))
            last = time
        available -= keys
        if not materials:
            result.append((path, lane, data))
    return result, available


def _verify_beams(reader, duration):
    spans_format = Struct("<ddd")
    count = int.from_bytes(reader.take(2), "little")
    _require(0 < count <= 8)
    paths = set()
    for _ in range(count):
        length, rays, _, spans, radius, depth, midpoint, near, far, rotation, spread = reader.unpack(_BEAM)
        _require(0 < rays <= 14 and 0 < spans <= 256 and abs(radius) <= 10000 and 0 < depth <= 10000
                 and 0 < midpoint < 1 and 0 <= near <= 10000 and 0 <= far <= 10000
                 and abs(rotation) <= 720 and abs(spread) <= 720)
        path = reader.text(length, 512)
        _require(_transform_path(path) and path.split("/")[-1] == "BeamMesh" and path not in paths)
        paths.add(path)
        last = 0.
        for start, stop, phase in spans_format.iter_unpack(reader.take(spans * spans_format.size)):
            _require(last <= start < stop <= duration + .0001 and phase >= 0 and stop - start + phase <= 900)
            last = stop
    return count


def decode(data, asset, scene, model):
    _require(0 < len(data) <= _MAX_BYTES)
    reader = _Reader(data)
    magic, native_asset, duration, transforms, scene_length, model_length = reader.unpack(_HEADER)
    _require(magic in _VERSIONS and native_asset == asset and 0 < duration <= 900)
    version = _VERSIONS.index(magic) + 1
    materials = int.from_bytes(reader.take(4), "little") if version >= 2 else 0
    flags = int.from_bytes(reader.take(1), "little") if version == 4 else 0
    _require(version != 4 or flags in (1, 3))
    lasers = version == 3 or bool(flags & 2)
    _require(transforms + materials <= 5120 and (version != 2 or materials) and (lasers or transforms + materials > 0))
    native_scene = reader.text(scene_length, 24)
    native_model = reader.text(model_length, 63)
    _require(native_scene == scene and native_model == model and _NAME.fullmatch(native_scene) and _NAME.fullmatch(native_model))
    curves, available = _curves(reader, transforms, duration=duration, properties=10, available=100000)
    _curves(reader, materials, duration=duration, properties=11 if flags else 10, available=available, materials=True)
    beams = _verify_beams(reader, duration) if lasers else 0
    _require(reader.offset == len(data))
    return {"hash": sha256(data).hexdigest(), "duration": duration, "transformCurves": curves,
            "materialCurves": materials, "beams": beams, "cameraDepth": bool(flags & 1)}


def _motion_digest(root, live):
    if live is None:
        return None
    _require(type(live) is int and 0 < live < (1 << 31))
    catalog = (root / "assets/db/gl/masterdata.db").absolute()
    if not catalog.exists():
        return None
    try:
        with closing(sqlite3.connect(catalog.as_uri() + "?mode=ro", uri=True)) as database:
            columns = database.execute("PRAGMA table_info(_elichika_mv_song_pack_receipt)")
            if not any(column[1] == "stage_motion_sha256" for column in columns):
                return None
            row = database.execute("SELECT stage_motion_sha256 FROM _elichika_mv_song_pack_receipt WHERE live_id=?",
                                   (live,)).fetchone()
    except sqlite3.Error as error:
        raise ValueError(_INVALID) from error
    digest = row[0] if row is not None else None
    _require(digest is None or isinstance(digest, str) and (digest == "" or _DIGEST.fullmatch(digest)))
    return digest


def read(root, asset, scene, model, *, live=None):
    """Read the catalog's packet, using the fixed path for older installations."""
    _require(type(asset) is int and 0 < asset < (1 << 31))
    root = Path(root)
    digest = _motion_digest(root, live)
    if digest == "":
        return None
    folder = root / "native-stage-motion"
    if digest is None:
        path = folder / f"{asset}.bin"
    else:
        path = folder / str(asset) / f"{digest}.bin"
        _require(not path.parent.is_symlink())
    _require(not folder.is_symlink() and not path.is_symlink())
    if not path.exists():
        _require(digest is None)
        return None
    _require(path.is_file())
    try:
        with path.open("rb") as source:
            data = source.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        _require(digest is None)
        return None
    motion = decode(data, asset, scene, model)
    _require(digest is None or motion["hash"] == digest)
    return motion
