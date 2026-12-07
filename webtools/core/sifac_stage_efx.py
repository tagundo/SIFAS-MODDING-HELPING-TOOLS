"""Read verified SIFAC EFX particle settings and the registered cracker effect."""

from math import isfinite
from struct import pack, unpack_from


_VERSION = 0x05080201
_EFFECT_HEADER = 0x1D0
_INSTANCE_SIZE = 0x1880
_CURVE_HEADER = 0x40
_KEY_SIZE = 0x10
_RESOURCE_TABLE = 0x50
_RESOURCE_SIZE = 0x230
_MAX_BYTES = 1 << 20
_TICKS_PER_SECOND = 60
_PARTICLE_BLEND_OFFSET = 0x588
# The original PS4 EFX renderer uses this emitter word to select the GCN
# blend table. Presets 0 and 2 share source-alpha RGB and separate alpha.
_PARTICLE_BLEND_RGB_DEST = {0: "OneMinusSrcAlpha", 2: "One"}
# Names from the original EFX parameter table (SELF VA 0xc19060).
_CURVES = {0x10B: "rotationvelocity", 0x300: "alpha"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _uint(raw, offset):
    return unpack_from("<I", raw, offset)[0]


def read_particle_blend(raw, *, supported_presets=(0,)):
    """Decode the blend of an emitter record for a renderer that supports it."""
    _require(isinstance(raw, (bytes, bytearray, memoryview)) and len(raw) >= _PARTICLE_BLEND_OFFSET + 4,
             "Truncated SIFAC EFX particle blend field.")
    preset = _uint(raw, _PARTICLE_BLEND_OFFSET)
    _require(preset in _PARTICLE_BLEND_RGB_DEST and preset in supported_presets,
             f"Unsupported SIFAC EFX particle blend preset {preset}.")
    return preset, {"operation": "Add", "rgb": ["SrcAlpha", _PARTICLE_BLEND_RGB_DEST[preset]],
                    "alpha": ["OneMinusDstAlpha", "One"]}


def _float32(value):
    return unpack_from("<f", pack("<f", value))[0]


def _finite(raw, offset):
    value, = unpack_from("<f", raw, offset)
    _require(isfinite(value), "The SIFAC EFX contains a non-finite value.")
    return value


def _name(raw, first, last):
    value = bytes(raw[first:last]).partition(b"\0")
    _require(value[1] and value[0] and all(32 < byte < 127 for byte in value[0]),
             "The SIFAC EFX has an invalid resource or instance name.")
    return value[0].decode("ascii")


def _curves(raw, cursor, count):
    curves = {}
    for _ in range(count):
        _require(cursor + _CURVE_HEADER <= len(raw), "Truncated SIFAC EFX curve header.")
        marker, version, _, channel = unpack_from("<4I", raw, cursor)
        key_count = _uint(raw, cursor + 0x30)
        _require(marker == 0xBEEF3333 and version == 1 and channel in _CURVES
                 and _CURVES[channel] not in curves and 1 <= key_count <= 256,
                 "Unsupported SIFAC EFX curve.")
        mode = _uint(raw, cursor + 0x20)
        cursor += _CURVE_HEADER
        _require(cursor + key_count * _KEY_SIZE <= len(raw), "Truncated SIFAC EFX curve keys.")
        keys, previous = [], -1.
        for _ in range(key_count):
            marker = _uint(raw, cursor)
            time, value = (_finite(raw, cursor + lane) for lane in (4, 8))
            _require(marker == 0xBEEF4444 and 0 <= time <= 1 and previous < time,
                     "Invalid SIFAC EFX curve key.")
            keys.append({"time": time, "value": value, "flags": _uint(raw, cursor + 12)})
            previous = time
            cursor += _KEY_SIZE
        curves[_CURVES[channel]] = {"mode": mode, "keys": keys}
    return curves, cursor


def _range(raw, base, variance, *, percent=False, minimum=None):
    value, variation = _finite(raw, base), _finite(raw, variance)
    _require(value >= 0 and variation >= 0, "The SIFAC EFX has an invalid particle range.")
    offset = value * variation / 100 if percent else variation
    low, high = value - offset, value + offset
    if minimum is not None:
        low, high = max(minimum, low), max(minimum, high)
    return {"base": value, "variation": variation, "percent": percent, "minimum": low, "maximum": high}


def _texture_slot(raw):
    slots = []
    for slot in range(10):
        offset = 0x598 + slot * 0x134
        resource, flags = unpack_from("<iI", raw, offset + 4)
        if resource >= 0 and flags & 1:
            slots.append((offset, resource))
    _require(len(slots) == 1, "The SIFAC cracker needs a single active texture slot.")
    offset, resource = slots[0]
    columns, rows, mode, rate = unpack_from("<4I", raw, offset + 0x14)
    _require((columns, rows) == (4, 4) and mode == 2 and 0 < rate <= 60
             and _uint(raw, offset + 0x2C) == 0, "Unsupported SIFAC cracker texture animation.")
    return resource, {"columns": columns, "rows": rows, "framesPerSecond": rate}


def _billboard(raw):
    roll_flags = _uint(raw, 0x1438)
    _require((_uint(raw, 4) & 0x03000000) == 0x01000000
             and (_uint(raw, 0x464), _uint(raw, 0x478)) == (3, 3)
             and _uint(raw, 0x15DC) == 0
             and (_uint(raw, 0x528), _uint(raw, 0x52C), _uint(raw, 0x530)) == (0, 0x8000, 0)
             and _finite(raw, 0x4EC) == 1 and _finite(raw, 0x4F0) == 0
             and roll_flags in (3, 0x38003) and _uint(raw, 0x1478) == 1 and _uint(raw, 0x14C0) == 0
             and all(_finite(raw, offset) == 0 for offset in (0x1518, 0x1530, 0x1548, 0x1560)),
             "Unsupported SIFAC cracker billboard settings.")
    scale = _finite(raw, 0x155C)
    size = [_float32(_finite(raw, offset) * scale) for offset in (0x1514, 0x152C, 0x1544)]
    tint = [_finite(raw, offset) for offset in (0x4D4, 0x4D8, 0x4DC, 0x4EC)]
    _require(all(value > 0 for value in size), "Invalid SIFAC cracker billboard dimensions.")
    _require(all(0 <= value <= 1 for value in tint), "Invalid SIFAC cracker billboard color.")
    _, blend = read_particle_blend(raw)
    return {
        # The authored pivot override bit is clear, so these use the native centered default.
        "alignment": "camera", "size": size, "pivot": [0.5, 0.5], "tint": tint,
        "initialRollDegrees": _range(raw, 0x146C, 0x1470, percent=True),
        "rollSpeedDegreesPerSecond": _range(raw, 0x14B4, 0x14B8),
        "randomizeRollDirection": bool(roll_flags & 0x20000),
        "blend": blend,
        "depthTest": "LEqual", "depthWrite": False, "cull": "Off",
    }


def atlas_frame(atlas, elapsed_ticks):
    """Return the original zero-based atlas frame for the emitter's 60 Hz clock."""
    _require(isfinite(elapsed_ticks) and 0 <= elapsed_ticks <= (1 << 31),
             "Invalid SIFAC cracker emitter time.")
    frame = int(_float32(_float32(atlas["framesPerSecond"] * _float32(elapsed_ticks))
                         * _float32(1 / _TICKS_PER_SECOND)))
    columns = atlas["columns"]
    frame %= columns * atlas["rows"]
    row, column = divmod(frame, columns)
    return {"index": frame, "column": column, "row": row}


def _instance(raw):
    # The stock point emitter has one update, no delay, and no burst-count variation.
    count = _finite(raw, 0xF8)
    modifiers = _uint(raw, 0x13E8)
    _require(raw[0] == 1 and _uint(raw, 0xA8) == len(_CURVES) and _uint(raw, 0xAC) == 0
             and _finite(raw, 0xB0) == 1 and _finite(raw, 0xC8) == _finite(raw, 0xE0) == 0
             and 0 < count <= 256 and count == int(count) and _finite(raw, 0xFC) == _finite(raw, 0x100) == 0
             and _uint(raw, 0x104) == 2 and _uint(raw, 0x17C) == 0
             and [_finite(raw, offset) for offset in (0x16C, 0x170, 0x174)] == [0., 0., 1.]
             and _uint(raw, 0x454) == 2 and _uint(raw, 0x460) == 0
             and _uint(raw, 0x1298) == 1 and modifiers in (3, 7)
             and _uint(raw, 0x159C) == 1 and _uint(raw, 0x15B4) in (0, 1),
             "Unsupported SIFAC cracker instance settings.")
    resource, atlas = _texture_slot(raw)
    decay = _finite(raw, 0x1234) + _finite(raw, 0x1264)
    _require(0 < decay <= 1, "The SIFAC cracker has invalid speed decay.")
    wind = None
    if modifiers & 4:
        _require(not (raw[0x12A5] & 1) and _uint(raw, 0x12B8) == 0, "Unsupported SIFAC cracker wind settings.")
        wind = {"direction": [_finite(raw, offset) for offset in (0x12A8, 0x12AC, 0x12B0)],
                "positionDrift": _finite(raw, 0x12B4)}
    return {
        "name": _name(raw, 0x28, 0xA8), "count": int(count), "spawnShape": "point",
        "lifetimeTicks": _range(raw, 0x448, 0x44C, minimum=1),
        "apertureDegrees": _range(raw, 0x154, 0x158),
        "forwardSpeed": _range(raw, 0x1590, 0x1594, percent=True),
        "radialSpeed": _range(raw, 0x15A8, 0x15AC, percent=bool(_uint(raw, 0x15B4) & 1)),
        "velocityScale": [_finite(raw, offset) for offset in (0x15C0, 0x15C4, 0x15C8)],
        "speedDecayPerTick": _float32(decay),
        "speedLimits": [_finite(raw, offset) for offset in (0x15CC, 0x15D0)],
        "gravity": {"direction": [_finite(raw, offset) for offset in (0x1280, 0x1284, 0x1288)],
                    "force": _range(raw, 0x128C, 0x1290, percent=True)},
        "wind": wind, "textureIndex": resource, "atlas": atlas, "billboard": _billboard(raw),
    }


def read_registered_cracker(data):
    """Decode source values and authored curve knots for the ordinary 0540 effect."""
    _require(isinstance(data, (bytes, bytearray, memoryview)) and _EFFECT_HEADER <= len(data) <= _MAX_BYTES,
             "Invalid SIFAC EFX size.")
    raw = memoryview(data)
    _require(_uint(raw, 0) == _VERSION and _uint(raw, 8) == len(raw)
             and _uint(raw, 0xB8) == 0 and _uint(raw, 0xBC) == 2 and _uint(raw, 0xE4) == _TICKS_PER_SECOND,
             "Unsupported SIFAC cracker effect header.")
    cursor, emitters = _EFFECT_HEADER, []
    for _ in range(2):
        end = cursor + _INSTANCE_SIZE
        _require(end <= len(raw), "Truncated SIFAC EFX instance.")
        emitter = _instance(raw[cursor:end])
        emitter["curves"], cursor = _curves(raw, end, len(_CURVES))
        emitters.append(emitter)
    _require(cursor + _RESOURCE_TABLE + 2 * _RESOURCE_SIZE == len(raw)
             and unpack_from("<2I", raw, cursor) == (2, 0), "Invalid SIFAC EFX resource table.")
    cursor += _RESOURCE_TABLE
    textures = []
    for _ in range(2):
        _require(_uint(raw, cursor) == 0xBEEF5555, "Invalid SIFAC EFX texture resource.")
        textures.append(_name(raw, cursor + 4, cursor + 0x104))
        cursor += _RESOURCE_SIZE
    _require([row["name"] for row in emitters] == ["cracker_01", "cracker_02"]
             and textures == ["ef_00_colchip", "ef_00_kamihubuki01_alp"]
             and all(row["textureIndex"] == 1 for row in emitters),
             "The SIFAC EFX does not match the registered cracker effect.")
    return {"ticksPerSecond": _TICKS_PER_SECOND, "emitters": emitters, "textures": textures}
