"""Inputs and a reference sampler for a depth-aware stage spotlight shaft.

Ported unchanged from the ModTools source-stage branch (commits e562fea and 4a86130), which Elichika's registered
shaft path (stage_shaft_scene) was written against. The record fields it reads are the source VolumeLight controls
(``sifac_stage_special_controls.decode_spotlight_fields``); its renderer constants (radialCoefficients, the
depthFadeDistance of 1, innerHalfAngle 0 and the 0.001 exponent floor) carry no eboot reference in those commits or
in research r18/r20/r21, so they are the port's reference renderer, not a traced engine rule.
"""

from math import cos, hypot, isfinite, radians, tan
from struct import pack, unpack


def registered_shaft(parameters):
    """Resolve the beam geometry and uniforms derived from a static source ray.

    The rigid stage basis converts the original emitter-local forward +Z to
    Unity -Z. Frame rendering also needs the emitter pose, color, and depth.
    """
    if parameters["rendererMode"] != 1 or parameters["alternateTargetSelector"]:
        return None
    distance, angle, projection = (parameters[key] for key in ("fallbackDistance", "angleDegrees", "projectionValue"))
    if not all(map(isfinite, (distance, angle, projection))):
        raise ValueError("Invalid SIFAC registered spotlight dimensions.")
    if not (0 < distance <= 10000 and 0 <= angle < 180):
        return None
    outer = radians(angle) / 2
    core_size, = unpack("<f", pack("<I", parameters["additionalWord"]))
    core = None
    if isfinite(core_size) and 0 < core_size <= 10000:
        falloff_size = max(.0001, core_size)
        core = {"size": core_size, "radialCoefficients": [1., -1. / falloff_size, 1.],
                "radialPower": 2., "textureRgba": [1., 1., 1., 1.]}
    return {"axis": [0., 0., -1.], "length": distance, "halfWidth": distance * tan(outer),
            "innerHalfAngle": 0., "outerHalfAngle": outer, "angularExponent": max(.001, projection),
            "radialCoefficients": [1., -1., distance + 1.], "depthFadeDistance": 1., "core": core}


def _saturate(value):
    return max(0., min(1., value))


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _radial(distance, coefficients):
    exponent, gain, bias = coefficients
    return _saturate(max(distance, .0001) ** exponent * gain + bias)


def billboard_corners(shaft, origin, forward):
    """Build the two width-offset pairs in eye space for the depth-aware pass."""
    extent = shaft["length"]
    far = tuple(a + extent * b for a, b in zip(origin, forward))
    length_on_screen = hypot(*forward[:2])
    if not length_on_screen:
        return []
    x, y = (v * shaft["halfWidth"] / length_on_screen for v in (-forward[1], forward[0]))
    return [(point[0] + sign * x, point[1] + sign * y, point[2])
            for point in (origin, far) for sign in (-1., 1.)]


def sample_billboard(shaft, *, origin, forward, view_position, scene_z, vertex_color, light_rgb,
                     light_intensity, alpha_multiplier):
    """Evaluate the registered shaft billboard in view space before blending.

    ``forward`` is a unit vector. ``scene_z`` is reconstructed from the current
    camera depth buffer, using negative Z in front of the camera. Colors and
    intensity come from the current emitter and draw, in shader units.
    """
    to_light = tuple(a - b for a, b in zip(origin, view_position))
    ray_length = hypot(*to_light)
    radial = _radial(ray_length, shaft["radialCoefficients"])
    inner, outer = shaft["innerHalfAngle"], shaft["outerHalfAngle"]
    angular = 1.
    if outer > 0:
        cos_inner, cos_outer = cos(inner), cos(outer)
        if ray_length and cos_inner > cos_outer:
            cone = (-_dot(forward, to_light) / ray_length - cos_outer) / (cos_inner - cos_outer)
            angular = _saturate(cone) ** shaft["angularExponent"]
    direction_length = hypot(*view_position)
    facing = _saturate(4 - 4 * abs(_dot(forward, view_position) / direction_length)) if direction_length else 0.
    factor = light_intensity * radial * angular * facing
    softness = shaft["depthFadeDistance"]
    z = view_position[2]
    alpha = vertex_color[3] * alpha_multiplier * _saturate(-z / softness) * _saturate((z - scene_z) / softness)
    return [vertex * light * factor for vertex, light in zip(vertex_color[:3], light_rgb)] + [alpha]


def sample_core(core, *, origin, view_position, vertex_color, light_rgb, light_intensity, alpha_multiplier):
    """Evaluate the optional registered core with its builtin white texture."""
    if core is None:
        return None
    distance = hypot(*(a - b for a, b in zip(origin, view_position)))
    factor = light_intensity * _radial(distance, core["radialCoefficients"]) ** core["radialPower"]
    return [vertex * light * factor for vertex, light in zip(vertex_color[:3], light_rgb)] + [
        vertex_color[3] * alpha_multiplier]
