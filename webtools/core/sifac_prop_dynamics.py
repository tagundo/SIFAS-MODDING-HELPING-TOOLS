"""Bake constrained prop ribbon motion from a source socket and DYN chain data."""

from dataclasses import dataclass
import math

import numpy as np

from . import sifac_actor_motion as actor, sifac_native_prop


SAMPLE_RATE = 60
_SUBSTEPS = 4
_MAX_TICKS = SAMPLE_RATE * 360
_MAX_JOINTS = 128
_GRAVITY_STEP = np.array([0., -9.80665 / (SAMPLE_RATE * _SUBSTEPS)**2, 0.])
_REFLECT_ROTATION = np.array([-1., -1., 1., 1.])
# An exporter stability limit, separate from the original authored bend limits.
# It bounds local segment tip speed through projections at sudden parent turns.
_MAX_LOCAL_TURN = math.radians(480 / (SAMPLE_RATE * _SUBSTEPS))
_MAX_LOCAL_TURN_COS = math.cos(_MAX_LOCAL_TURN)


@dataclass(frozen=True)
class Segment:
    axis: np.ndarray
    length: float
    retention: float
    rest_pull: float
    swing_cos: float
    swing_sin: float


def sample_socket(model, clip, socket, ticks):
    """Sample the original socket in stage space, including the motion preroll."""
    if type(ticks) is not int or not 2 <= ticks <= _MAX_TICKS or ticks - 1 > clip.end_frame:
        raise ValueError("The prop socket sample range is outside the source motion.")
    by_index = {bone.index: bone for bone in model.bones}
    matches = [bone for bone in model.bones if bone.name == socket]
    if len(matches) != 1 or len(by_index) != len(model.bones):
        raise ValueError("The original prop socket is missing or ambiguous.")
    node = matches[0]
    parents, local, names = {}, {}, {}
    while node is not None:
        if node.index in parents or node.name in names or (node.parent_index != -1 and node.parent_index not in by_index):
            raise ValueError("The original socket has an invalid parent hierarchy.")
        parents[node.index] = node.parent_index if node.parent_index != -1 else None
        local[node.index] = actor._affine(np.asarray(node.local_matrix.m, dtype=float).T)
        names[node.name] = node.index
        node = by_index.get(node.parent_index)
    tracks, _ = actor._tracks(clip, names)
    pose = actor._source_batch(np.arange(ticks), local, parents, actor._order(parents), tracks)[matches[0].index].copy()
    # The attachment inherits source position and orientation. Keep the rigid
    # accessory dimensions in meters even when performer scale channels vary.
    pose[:, :3, :3] = actor._rotation(pose[:, :3, :3])
    return pose


def _segments(groups, parents, offsets):
    segments = {}
    for group in sorted(groups, key=lambda item: item["type"]):
        chains, profiles = group["chains"], group.get("springProfile")
        if group["type"] not in (0, 1) or not chains or not profiles:
            raise ValueError("The source accessory contains an unsupported spring group.")
        for chain, parameters in zip(chains, profiles, strict=True):
            if len(chain) < 2 or len(chain) != len(parameters):
                raise ValueError("Each source spring chain needs an authored endpoint.")
            for i, (joint, child) in enumerate(zip(chain, chain[1:])):
                if joint not in parents or parents.get(child) != joint:
                    raise ValueError("The source spring chain does not follow the accessory hierarchy.")
                if joint in segments:
                    # A grouped chain can share a controller already driven by
                    # the preceding root chain. Its first endpoint stays shared.
                    if i == 0 and group["type"] == 1:
                        continue
                    raise ValueError("A source accessory joint has competing spring endpoints.")
                settings = parameters[i]
                velocity, pull = settings["velocityRetention"], settings["restPull"]
                lower, upper = settings["minDegrees"], settings["maxDegrees"]
                if not (0 <= velocity < 1 and 0 <= pull <= 1 and len(lower) == len(upper) == 3
                        and all(-90 <= low <= 0 <= high <= 90 for low, high in zip(lower, upper, strict=True))):
                    raise ValueError("The accessory uses unsupported spring coefficients or angular limits.")
                # The solver uses an isotropic cone inside the authored signed
                # limits. The PS4 solver's asymmetric bend and collisions are
                # not implemented by this deterministic baker.
                limit = math.radians(min(*(-value for value in lower), *upper))
                length = float(np.linalg.norm(offsets[child]))
                if not 1e-5 <= length <= 1.0:
                    raise ValueError("An accessory spring segment has an invalid rest length.")
                # Preserve source damping over one 60 Hz frame. A spherical
                # spring impulse scales with the squared integration interval.
                retention = velocity ** (1 / _SUBSTEPS)
                rest_pull = 1 if pull == 1 else pull / _SUBSTEPS**2
                segments[joint] = Segment(offsets[child] / length, length, retention, rest_pull,
                                          math.cos(limit), math.sin(limit))
    if not 1 <= len(segments) <= _MAX_JOINTS:
        raise ValueError("The source accessory has no supported spring segments.")
    return segments


def _clamp_direction(direction, axis, cosine, sine):
    dot = float(direction @ axis)
    if dot >= cosine:
        return direction
    tangent = direction - dot * axis
    length = float(np.linalg.norm(tangent))
    if length < 1e-10:
        tangent = np.eye(3)[np.argmin(np.abs(axis))]
        tangent = tangent - (tangent @ axis) * axis
        length = float(np.linalg.norm(tangent))
    return cosine * axis + (sine / length) * tangent


def _step(segment, rest, anchor, state):
    rest_axis = rest @ segment.axis
    if state is None or segment.rest_pull == 1:
        return rest_axis, (anchor, np.zeros(3), rest_axis, np.zeros(3), segment.axis)
    old_anchor, old_step, old_direction, velocity, old_local = state
    anchor_step = anchor - old_anchor
    # A moving pivot contributes its second difference as an inertial force.
    # Tangential integration has no division by a predicted tip-anchor length.
    force = (_GRAVITY_STEP - (anchor_step - old_step)) / segment.length
    motion = segment.retention * velocity + force + segment.rest_pull * (rest_axis - old_direction)
    tangent = motion - (motion @ old_direction) * old_direction
    direction = old_direction + tangent
    direction /= np.linalg.norm(direction)
    local = _clamp_direction(rest.T @ direction, segment.axis, segment.swing_cos, segment.swing_sin)
    local = _clamp_direction(local, old_local, _MAX_LOCAL_TURN_COS, math.sin(_MAX_LOCAL_TURN))
    direction = rest @ local
    # Record only the angular displacement that survived the constraints.
    velocity = direction - old_direction
    velocity -= (velocity @ direction) * direction
    return direction, (anchor, anchor_step, direction, velocity, local)


def bake_ribbon_motion(model, dynamics, socket_frames, *, first_frame=0):
    """Return Unity XYZW tracks relative to the imported prop root.

    The source socket frames use the original Y-up coordinate system. The
    first frame is the beginning of simulation, while first_frame controls
    where emitted rows begin. Each segment preserves its authored bind length.
    """
    socket_frames = np.asarray(socket_frames, dtype=float)
    ticks = len(socket_frames)
    if (type(first_frame) is not int or not 0 <= first_frame <= ticks - 2 or ticks > _MAX_TICKS
            or socket_frames.shape != (ticks, 4, 4) or not np.isfinite(socket_frames).all()
            or not np.allclose(socket_frames[:, 3], [0, 0, 0, 1], atol=1e-6)):
        raise ValueError("Expected a bounded list of rigid source socket frames.")
    driver = socket_frames[:, :3, :3]
    if not np.allclose(driver.transpose(0, 2, 1) @ driver, np.eye(3), atol=1e-5) or (np.linalg.det(driver) < 0).any():
        raise ValueError("Source socket frames must have proper unit-scale rotation.")
    if not 1 <= len(model.bones) <= _MAX_JOINTS:
        raise ValueError("The source accessory has an invalid joint count.")
    by_index = {bone.index: bone.name for bone in model.bones}
    if len(by_index) != len(model.bones) or len(set(by_index.values())) != len(by_index):
        raise ValueError("The source accessory has ambiguous transform names.")
    parents, offsets, rotations = {}, {}, {}
    for bone in model.bones:
        parents[bone.name] = None if bone.parent_index == -1 else by_index[bone.parent_index]
        transform = actor._affine(np.asarray(bone.local_matrix.m, dtype=float).T)
        rotation = transform[:3, :3]
        if not np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-5) or np.linalg.det(rotation) < 0:
            raise ValueError("The ribbon baker needs a unit-scale original accessory hierarchy.")
        offsets[bone.name], rotations[bone.name] = transform[:3, 3], actor._rotation(rotation)

    order = actor._order(parents)
    segments = _segments(sifac_native_prop.dynamics_metadata(dynamics, spring_profile=True), parents, offsets)
    paths = {}
    for name in order:
        parent = parents[name]
        paths[name] = name if parent is None else f"{paths[parent]}/{name}"

    required = set(segments)
    for name in segments:
        while parents[name] is not None:
            name = parents[name]
            required.add(name)
    order = [name for name in order if name in required]
    sampled = {name: np.empty((ticks - first_frame, 3, 3)) for name in segments}
    states = {}
    length_error = 0.
    grid = np.arange(ticks)
    dense_grid = np.arange((ticks - 1) * _SUBSTEPS + 1) / _SUBSTEPS
    socket_rotation = actor._basis(actor._sample((grid, actor._continuous(actor._quaternions(driver))), dense_grid,
                                                 angular=True))
    socket_position = actor._sample((grid, socket_frames[:, :3, 3]), dense_grid)
    for step, (rotation, position) in enumerate(zip(socket_rotation, socket_position, strict=True)):
        stage = {None: (rotation, position)}
        for name in order:
            parent_rotation, parent_position = stage[parents[name]]
            anchor = parent_position + parent_rotation @ offsets[name]
            rest = parent_rotation @ rotations[name]
            segment = segments.get(name)
            if segment is None:
                stage[name] = rest, anchor
                continue
            axis = rest @ segment.axis
            direction, states[name] = _step(segment, rest, anchor, states.get(name))
            target = anchor + direction * segment.length
            length_error = max(length_error, abs(float(np.linalg.norm(target - anchor)) - segment.length))
            absolute = actor._aim_rest(axis, direction) @ rest
            stage[name] = absolute, anchor
            if step % _SUBSTEPS == 0 and step >= first_frame * _SUBSTEPS:
                sampled[name][step // _SUBSTEPS - first_frame] = parent_rotation.T @ absolute

    result = {}
    for name, matrices in sampled.items():
        result[paths[name]] = actor._continuous(actor._quaternions(matrices) * _REFLECT_ROTATION).astype(np.float32)
    return {"rotationTracks": result, "frames": ticks - first_frame, "prerollFrames": first_frame,
            "sampleRate": SAMPLE_RATE, "maxSegmentLengthErrorMeters": length_error}
