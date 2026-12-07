"""Build fixed-source-tick trajectories for the registered 0540 cracker effect."""

from dataclasses import dataclass
from math import ceil, cos, isfinite, sin, sqrt

from .sifac_stage_efx import _float32, _require, atlas_frame, read_registered_cracker


_Vector3 = tuple[float, float, float]
_DEGREES_TO_RADIANS = 0.01745329424738884
_FULL_TURN = 6.2831854820251465
_SECONDS_PER_TICK = _float32(1 / 60)
_DIRECTION_EPSILON = _float32(1e-5)


@dataclass(frozen=True)
class CrackerAnchor:
    """Origin and launch basis in source-world coordinates."""

    origin: _Vector3
    right: _Vector3
    up: _Vector3
    forward: _Vector3


@dataclass(frozen=True)
class CrackerSample:
    position: _Vector3
    roll_radians: float
    alpha: float


@dataclass(frozen=True)
class CrackerParticle:
    lifetime_ticks: float
    samples: tuple[CrackerSample, ...]


@dataclass(frozen=True)
class CrackerEmitter:
    name: str
    tint: tuple[float, float, float, float]
    particles: tuple[CrackerParticle, ...]
    atlas_frames: tuple[int, ...]


class _SourceRandom:
    def __init__(self, seed):
        _require(isinstance(seed, int) and 0 <= seed <= 0xFFFFFFFF, "Invalid SIFAC cracker seed.")
        self.state = seed

    def next(self):
        self.state = (self.state * 0x343FD + 0x269EC3) & 0xFFFFFFFF
        return (self.state >> 16) & 0x7FFF

    def sample(self, distribution):
        base, variation = distribution["base"], distribution["variation"]
        if not variation:
            return base
        signed_sample = self.next() / 16384 - 1
        delta = _float32(variation * signed_sample)
        if distribution["percent"]:
            delta = _float32(_float32(base * delta) * _float32(.01))
        return _float32(base + delta)


def _linear_keys(curve):
    keys = curve["keys"]
    # The original easing selector reads the right-hand key's flags after locating a segment.
    _require(curve["mode"] == 8 and keys[0]["time"] == 0 and keys[-1]["time"] == 1
             and all(key["flags"] == 0 for key in keys[1:]), "Unsupported SIFAC cracker curve interpolation.")
    return keys


def _curve_value(keys, age):
    for left, right in zip(keys, keys[1:]):
        if age < right["time"]:
            interval = _float32(right["time"] - left["time"])
            proportion = _float32(_float32(age - left["time"]) / interval)
            change = _float32(right["value"] - left["value"])
            return _float32(left["value"] + _float32(change * proportion))
    return keys[-1]["value"]


def _launch(anchor, aperture, azimuth, speed):
    radial = _float32(sin(aperture))
    forward = _float32(cos(aperture))
    right = _float32(radial * _float32(sin(azimuth)))
    up = _float32(-radial * _float32(cos(azimuth)))
    direction = tuple(_float32(
        _float32(_float32(right * x) + _float32(up * y)) + _float32(forward * z)
    ) for x, y, z in zip(anchor.right, anchor.up, anchor.forward))
    return tuple(_float32(axis * speed) for axis in _unit(direction, _length(direction)))


def _length(vector):
    x, y, z = (_float32(value * value) for value in vector)
    return _float32(sqrt(_float32(_float32(x + y) + z)))


def _unit(vector, length):
    _require(length > 0, "Invalid SIFAC cracker direction.")
    reciprocal = _float32(1 / length)
    return tuple(_float32(axis * reciprocal) for axis in vector)


def _gravity(emitter, random):
    acceleration = random.sample(emitter["gravity"]["force"])
    step = _float32(acceleration * _SECONDS_PER_TICK)
    direction = emitter["gravity"]["direction"]
    return tuple(_float32(axis * step) for axis in _unit(direction, _length(direction)))


def _wind(emitter):
    wind = emitter["wind"]
    if not wind:
        return (0., 0., 0.)
    step = _float32(wind["positionDrift"] * _SECONDS_PER_TICK)
    direction = wind["direction"]
    return tuple(_float32(axis * step) for axis in _unit(direction, _length(direction)))


def _particle(emitter, anchor, random, alpha_keys, roll_keys, wind):
    draw = emitter["billboard"]
    lifetime = max(1., random.sample(emitter["lifetimeTicks"]))
    aperture = _float32(random.sample(emitter["apertureDegrees"]) * _DEGREES_TO_RADIANS)
    azimuth = _float32(random.next() / 32768 * _FULL_TURN)
    velocity = _launch(anchor, aperture, azimuth, random.sample(emitter["forwardSpeed"]))
    speed = _length(velocity)
    direction = _unit(velocity, speed)
    gravity_step = _gravity(emitter, random)
    roll = _float32(random.sample(draw["initialRollDegrees"]) * _DEGREES_TO_RADIANS)
    roll_speed = _float32(random.sample(draw["rollSpeedDegreesPerSecond"]) * _DEGREES_TO_RADIANS)
    if draw["randomizeRollDirection"] and random.next() & 1:
        roll_speed = -roll_speed
    position = tuple(map(_float32, anchor.origin))
    samples = [CrackerSample(position, roll, alpha_keys[0]["value"])]
    decay = emitter["speedDecayPerTick"]
    minimum, maximum = emitter["speedLimits"]
    roll_offset = 0.
    for tick in range(1, ceil(lifetime)):
        age = _float32(tick / lifetime)
        # The source applies drag to the magnitude, gravity to velocity, then combines
        # the axis-weighted displacement and the separate direct wind displacement.
        speed = _float32(speed * decay)
        velocity = tuple(_float32(_float32(axis * speed) + gravity)
                         for axis, gravity in zip(direction, gravity_step))
        speed = _length(velocity)
        if speed > _DIRECTION_EPSILON:
            direction = _unit(velocity, speed)
        speed = min(max(minimum, speed), maximum)
        movement = _float32(speed * _SECONDS_PER_TICK)
        position = tuple(_float32(prior + _float32(drift + _float32(_float32(axis * scale) * movement)))
                         for prior, drift, axis, scale in zip(position, wind, direction, emitter["velocityScale"]))
        roll_rate = _float32(_curve_value(roll_keys, age) * _SECONDS_PER_TICK)
        roll_offset = _float32(roll_offset + _float32(roll_speed * roll_rate))
        samples.append(CrackerSample(position, _float32(roll + roll_offset), _curve_value(alpha_keys, age)))
    return CrackerParticle(lifetime, tuple(samples))


def compile_registered_cracker_motion(data, anchor, *, seed):
    """Return source-world positions, billboard roll and alpha on integer 60 Hz ticks.

    The declared seed reproduces the authored distributions for this conversion. The source's
    shared game RNG also serves other effects, so the seeded output is independent of live play.
    """
    return sample_registered_cracker_motion(read_registered_cracker(data), anchor, seed=seed)


def sample_registered_cracker_motion(effect, anchor, *, seed):
    """Sample an already decoded registered effect on one authored attachment."""
    random = _SourceRandom(seed)
    _require(all(len(axis) == 3 and all(isfinite(value) for value in axis)
                 for axis in (anchor.origin, anchor.right, anchor.up, anchor.forward)),
             "Invalid SIFAC cracker anchor.")
    result = []
    for emitter in effect["emitters"]:
        _require(emitter["count"] <= 40 and emitter["lifetimeTicks"]["maximum"] <= 600
                 and 0 < emitter["forwardSpeed"]["minimum"]
                 and emitter["speedLimits"][0] <= 0 < emitter["speedLimits"][1],
                 "The SIFAC cracker motion exceeds the registered effect limits.")
        alpha_keys = _linear_keys(emitter["curves"]["alpha"])
        roll_keys = _linear_keys(emitter["curves"]["rotationvelocity"])
        wind = _wind(emitter)
        particles = tuple(_particle(emitter, anchor, random, alpha_keys, roll_keys, wind)
                          for _ in range(emitter["count"]))
        frame_count = max(len(particle.samples) for particle in particles)
        frames = tuple(atlas_frame(emitter["atlas"], tick)["index"] for tick in range(frame_count))
        result.append(CrackerEmitter(emitter["name"], tuple(emitter["billboard"]["tint"]), particles, frames))
    return tuple(result)
