"""Retarget parsed BMA motion onto an existing glTF rig without generating media.

Anatomical alignment here is between the two skeletons. It does not define the
conversion for stage geometry, cameras, or source world positions elsewhere.
"""
from collections import Counter, deque
from itertools import permutations, product
import math

import numpy as np


_MAX_NODES = 4096
_MAX_SAMPLES = 2_000_000
_BATCH = 256
_LEFT_TOE = {"LeftToeBase": "LeftToebase_"}
_ROLLS = (("LeftArmRoll", "LeftArm", -.5), ("RightArmRoll", "RightArm", -.5),
          ("LeftForeArmRoll", "LeftHand", .5), ("RightForeArmRoll", "RightHand", .5))
_AXES = ("translation", "rotation", "scale")


def _order(parents):
    children = {node: [] for node in parents}
    queue = deque()
    for node, parent in parents.items():
        if parent is None:
            queue.append(node)
        elif parent not in children:
            raise ValueError("An actor joint has a missing parent.")
        else:
            children[parent].append(node)
    order = []
    while queue:
        node = queue.popleft()
        order.append(node)
        queue.extend(children[node])
    if len(order) != len(parents):
        raise ValueError("The actor hierarchy contains a cycle.")
    return order


def _rotation(matrix):
    left, _, right = np.linalg.svd(matrix)
    left[..., :, -1] *= np.where(np.linalg.det(left @ right) < 0, -1, 1)[..., None]
    return left @ right


def _basis(quaternion):
    q = np.asarray(quaternion, dtype=float)
    length = np.linalg.norm(q, axis=-1, keepdims=True)
    if not np.isfinite(length).all() or (length < 1e-10).any():
        raise ValueError("An actor joint has an invalid quaternion.")
    x, y, z, w = np.moveaxis(q / length, -1, 0)
    rows = [1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w),
            2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w),
            2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]
    return np.stack(rows, axis=-1).reshape(*q.shape[:-1], 3, 3)


def _quaternions(matrices):
    """Convert a batch of proper rotations into xyzw with a stable dominant axis."""
    diag = np.diagonal(matrices, axis1=1, axis2=2)
    trace = diag.sum(axis=1)
    weight = np.column_stack((1 + 2*diag - trace[:, None], 1 + trace))
    dominant = np.argmax(weight, axis=1)
    result = np.zeros((len(matrices), 4))
    for i in range(4):
        take = dominant == i
        m = matrices[take]
        s = 2 * np.sqrt(weight[take, i])
        result[take, i] = s / 4
        if i == 3:
            result[take, :3] = np.column_stack((m[:, 2, 1] - m[:, 1, 2], m[:, 0, 2] - m[:, 2, 0],
                                               m[:, 1, 0] - m[:, 0, 1])) / s[:, None]
        else:
            j, k = (i + 1) % 3, (i + 2) % 3
            result[take, j] = (m[:, j, i] + m[:, i, j]) / s
            result[take, k] = (m[:, k, i] + m[:, i, k]) / s
            result[take, 3] = (m[:, k, j] - m[:, j, k]) / s
    return result


def _continuous(quaternions):
    flip = np.sum(quaternions[1:] * quaternions[:-1], axis=1) < 0
    quaternions[1:] *= np.cumprod(np.where(flip, -1, 1))[:, None]
    return quaternions


def _affine(matrix):
    if (matrix.shape != (4, 4) or not np.isfinite(matrix).all()
            or not np.allclose(matrix[3], [0, 0, 0, 1], atol=1e-7)
            or abs(np.linalg.det(matrix[:3, :3])) < 1e-10):
        raise ValueError("An actor joint has an invalid rest transform.")
    return matrix


def _target_rest(node):
    if "matrix" in node:
        return _affine(np.asarray(node["matrix"], dtype=float).reshape(4, 4).T)
    matrix = np.eye(4)
    matrix[:3, :3] = _basis(node.get("rotation", (0, 0, 0, 1))) * node.get("scale", (1, 1, 1))
    matrix[:3, 3] = node.get("translation", (0, 0, 0))
    return _affine(matrix)


def _names(rows):
    counts = Counter(name for name, _ in rows)
    return {name: node for name, node in rows if name and counts[name] == 1}


def _world(local, order, parents):
    result = {}
    for node in order:
        parent = parents[node]
        result[node] = result[parent] @ local[node] if parent is not None else local[node]
    return result


def _rest(model, target_nodes, target_bones):
    if not 0 < len(model.bones) <= _MAX_NODES or not 0 < len(target_nodes) <= _MAX_NODES:
        raise ValueError("The actor skeleton exceeds the preview limits.")
    source_parent = {bone.index: None if bone.parent_index == -1 else bone.parent_index for bone in model.bones}
    source_names = _names([(bone.name, bone.index) for bone in model.bones])
    if len(source_parent) != len(model.bones):
        raise ValueError("The source actor repeats a joint index.")
    source_local = {bone.index: _affine(np.asarray(bone.local_matrix.m, dtype=float).T) for bone in model.bones}
    target_parent = dict.fromkeys(range(len(target_nodes)))
    for i, node in enumerate(target_nodes):
        for child in node.get("children", ()):
            if type(child) is not int or child not in target_parent or target_parent[child] is not None:
                raise ValueError("The destination actor has an invalid hierarchy.")
            target_parent[child] = i
    candidates = [(bone["name"], bone.get("gltfNode", bone.get("node"))) for bone in target_bones]
    if any(type(node) is not int or node not in target_parent for _, node in candidates):
        raise ValueError("The destination rig references a missing glTF node.")
    target_names = _names(candidates)
    source_order = _order(source_parent)
    affected, parents = set(target_names.values()), set(target_names.values())
    while parents:
        parents = {target_parent[node] for node in parents} - affected - {None}
        affected.update(parents)
    target_parent = {node: parent for node, parent in target_parent.items() if node in affected}
    target_order = _order(target_parent)
    target_local = {node: _target_rest(target_nodes[node]) for node in target_parent}
    return ((source_names, source_local, source_parent, source_order),
            (target_names, target_local, target_parent, target_order))


def _unit(vector):
    length = np.linalg.norm(vector)
    if length < 1e-8:
        raise ValueError("The actor needs distinct body landmarks for orientation.")
    return vector / length


def _body_frame(names, rest):
    def point(name):
        if name not in names:
            raise ValueError("The actor needs body landmarks or an explicit orientation.")
        return rest[names[name]][:3, 3]
    up = _unit(point("Head") - point("Hips"))
    side = point("RightUpLeg") - point("LeftUpLeg")
    side = _unit(side - up * np.dot(side, up))
    facing = point("RightToeBase") - point("RightFoot")
    facing = _unit(facing - up * np.dot(facing, up))
    side = _unit(side - facing * np.dot(side, facing))
    return np.column_stack((side, up, facing))


def _orientation(source_names, source_world, target_names, target_world, supplied):
    if supplied is not None:
        axis = np.asarray(supplied, dtype=float)
        if (axis.shape != (3, 3) or not np.isfinite(axis).all()
                or not np.allclose(axis.T @ axis, np.eye(3), atol=1e-6)):
            raise ValueError("The actor orientation must be an orthogonal 3×3 basis.")
        left, _, right = np.linalg.svd(axis)
        return left @ right
    source = _body_frame(source_names, source_world)
    target = _body_frame(target_names, target_world)
    estimated = target @ np.linalg.inv(source)
    axes = (np.eye(3)[list(order)] * np.array(signs)[:, None]
            for order in permutations(range(3)) for signs in product((-1, 1), repeat=3))
    axis = min(axes, key=lambda choice: np.linalg.norm(estimated - choice))
    if np.linalg.norm(estimated - axis) > .35:
        raise ValueError("The actor's inferred orientation needs an explicit basis.")
    return axis


def _aim_rest(a, b):
    a, b = _unit(a), _unit(b)
    x, y, z = np.cross(a, b)
    c = np.clip(a @ b, -1, 1)
    if c < -1 + 1e-8:
        axis = _unit(np.cross(a, np.eye(3)[np.argmin(np.abs(a))]))
        return 2 * np.outer(axis, axis) - np.eye(3)
    skew = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + skew + skew @ skew / (1 + c)


def _tracks(clip, names):
    result = {}
    seen = set()
    total = 0
    for track in clip.tracks:
        name = track.bone_name
        if name in seen:
            raise ValueError("The animation repeats a source joint.")
        seen.add(name)
        if name not in names:
            continue
        record = {}
        for path in _AXES:
            keys = getattr(track, path)
            if not keys:
                continue
            total += len(keys)
            if total > _MAX_SAMPLES:
                raise ValueError("The source animation exceeds the preview keyframe limit.")
            by_frame = dict(keys)
            frames = sorted(by_frame)
            values = np.asarray([tuple(by_frame[frame]) for frame in frames], dtype=float)
            width = 4 if path == "rotation" else 3
            if (not np.isfinite(frames).all() or frames[0] < 0
                    or values.shape != (len(frames), width) or not np.isfinite(values).all()):
                raise ValueError("The source animation contains invalid keys.")
            if path == "rotation":
                norm = np.linalg.norm(values, axis=1, keepdims=True)
                if (norm < 1e-10).any():
                    raise ValueError("The source animation contains a zero quaternion.")
                values = _continuous(values / norm)
            record[path] = (np.asarray(frames), values)
        if record:
            result[names[name]] = record
    return result, seen


def _sample(keys, frames, angular=False):
    times, values = keys
    if len(times) == 1:
        return np.broadcast_to(values[0], (len(frames), values.shape[1]))
    if not angular:
        return np.column_stack([np.interp(frames, times, column) for column in values.T])
    at = frames.clip(times[0], times[-1])
    end = np.searchsorted(times, at, side="right").clip(1, len(times)-1)
    step = ((at - times[end-1]) / (times[end] - times[end-1]))[:, None]
    a, b = values[end-1], values[end]
    dot = np.sum(a*b, axis=1, keepdims=True).clip(-1, 1)
    angle = np.arccos(dot)
    close = dot > .9995
    sine = np.where(close, 1, np.sin(angle))
    exact = (np.sin((1-step)*angle)*a + np.sin(step*angle)*b) / sine
    result = np.where(close, (1-step)*a + step*b, exact)
    return result / np.linalg.norm(result, axis=1, keepdims=True)


def _source_batch(frames, local, parents, order, tracks):
    posed = {}
    for node in order:
        parent = parents[node]
        rest = local[node]
        record = tracks.get(node)
        if record:
            matrix = np.broadcast_to(rest, (len(frames), 4, 4)).copy()
            if "translation" in record:
                matrix[:, :3, 3] = _sample(record["translation"], frames)
            if "rotation" in record or "scale" in record:
                transform = rest[:3, :3]
                basis = (_basis(_sample(record["rotation"], frames, True)) if "rotation" in record
                         else _rotation(transform))
                # A reflected rest uses a signed scale with the same proper rotation.
                scale = (_sample(record["scale"], frames) if "scale" in record
                         else np.diag(_rotation(transform).T @ transform))
                matrix[:, :3, :3] = basis * scale[:, None, :] if scale.ndim == 2 else basis * scale
        else:
            matrix = rest
        posed[node] = posed[parent] @ matrix if parent is not None else matrix
    return posed


def _scale_channels(mapped, tracks, frames, slocal, target_nodes, conventions):
    channels, affine = [], []
    for node, source in mapped.items():
        record = tracks[source].get("scale")
        if record is None:
            continue
        source_rest = slocal[source][:3, :3]
        source_scale = np.diag(_rotation(source_rest).T @ source_rest)
        ratios = _sample(record, frames) / source_scale
        if not np.isfinite(ratios).all() or np.max(np.abs(ratios)) > np.finfo(np.float32).max:
            raise ValueError("The actor motion contains an unsupported scale.")
        if np.allclose(ratios, 1, atol=1e-7, rtol=0):
            continue
        target_scale = np.asarray(target_nodes[node].get("scale", (1, 1, 1)), dtype=float)
        convention = conventions[node]
        oriented = (convention.T * ratios[:, None, :]) @ convention
        diagonal = np.diagonal(oriented, axis1=1, axis2=2)
        off_axis = oriented - np.eye(3) * diagonal[:, None, :]
        if np.max(np.abs(off_axis)) <= 1e-7:
            channels.append({"node": node, "path": "scale", "values": (target_scale * diagonal).astype(np.float32)})
        else:
            # A reflection of the scale axes commutes with diagonal scale. Use a
            # proper rotation to encode the same affine map as glTF quaternions.
            if np.linalg.det(convention) < 0:
                convention = convention.copy()
                convention[0] *= -1
            affine.append({"node": node, "basis": convention, "restScale": target_scale,
                           "values": ratios.astype(np.float32)})
    return channels, affine


def apply_affine_scales(document, keys):
    """Insert neutral-at-bind scale nodes in a private destination glTF document.

    A joint with authored scale D retains its local TRS. Children and skin
    matrices use its new descendant, whose relative product is
    D⁻¹ · Cᵀ · animatedScale · C · D. Existing skin palette slots, joint inverse
    bind matrices, pose bindings, and other animations retain their meaning.
    """
    affine = keys.get("affineScales", ())
    if not affine:
        return keys
    nodes = document["nodes"]
    if len(nodes) + 3 * len(affine) > _MAX_NODES:
        raise ValueError("The actor scale nodes exceed the preview hierarchy limit.")
    channels, skins = list(keys["channels"]), document.get("skins", ())
    replacements = {}
    for entry in affine:
        joint, axis, rest = entry["node"], entry["basis"], entry["restScale"]
        first, oriented, tail = range(len(nodes), len(nodes) + 3)
        rotations = _quaternions(np.stack((axis.T, axis))).tolist()
        nodes.extend(({"scale": (1 / rest).tolist(), "children": [oriented]},
                      {"rotation": rotations[0], "children": [tail]},
                      {"rotation": rotations[1], "scale": rest.tolist(),
                       "children": nodes[joint].get("children", [])}))
        nodes[joint]["children"] = [first]
        replacements[joint] = tail
        channels.append({"node": oriented, "path": "scale", "values": entry["values"]})
    for skin in skins:
        skin["joints"] = [replacements.get(joint, joint) for joint in skin["joints"]]
    result = {**keys, "channels": channels}
    del result["affineScales"]
    return result


def _ancestors(node, parents):
    parent = parents[node]
    while parent is not None:
        yield parent
        parent = parents[parent]


def build_keys(model, clip, target_nodes, target_bones, *, first_frame, last_frame,
               source_to_target=None, aliases=None):
    """Return destination glTF channels over an inclusive, explicit source frame range.

    ``source_to_target`` is an optional orthogonal map from SIFAC rest-world into
    destination glTF rest-world. ``aliases`` maps a destination bone name to a
    source name. Each result channel uses the common zero-based seconds array.
    Only the pelvis trajectory drives translation, preserving destination limb
    lengths. Apply ``apply_affine_scales`` to the destination glTF before
    appending the channels to retain source scale when its axes differ.
    """
    fps = float(clip.fps)
    if (type(first_frame) is not int or type(last_frame) is not int
            or not 0 <= first_frame < last_frame <= clip.end_frame or not math.isfinite(fps) or not 1 <= fps <= 240):
        raise ValueError("Choose a valid source animation frame range and rate.")
    if (last_frame-first_frame) / fps > 3600:
        raise ValueError("The actor motion exceeds the preview duration limit.")
    source, target = _rest(model, target_nodes, target_bones)
    snames, slocal, sparents, sorder = source
    tnames, tlocal, tparents, torder = target
    sworld, tworld = _world(slocal, sorder, sparents), _world(tlocal, torder, tparents)
    srot = {node: _rotation(world[:3, :3]) for node, world in sworld.items()}
    trot = {node: _rotation(world[:3, :3]) for node, world in tworld.items()}
    axis = _orientation(snames, sworld, tnames, tworld, source_to_target)
    tracks, source_track_names = _tracks(clip, snames)
    aliases = aliases or {}
    mapped, names = {}, {}
    for name, target_node in tnames.items():
        source_name = aliases.get(name, name if name in snames else _LEFT_TOE.get(name, name))
        source_node = snames.get(source_name)
        if source_node in tracks:
            mapped[target_node] = source_node
            names[target_node] = name
    if not mapped:
        raise ValueError("The destination actor has no matching motion joints.")
    if len(set(mapped.values())) != len(mapped):
        raise ValueError("A source motion joint maps to multiple destination joints.")
    roots = (snames.get("Hips"), snames.get("Head"), tnames.get("Hips"), tnames.get("Head"),
             tnames.get("Hips_Position"))
    root = None
    if all(node is not None for node in roots):
        hip, head, target_hip, target_head, root = roots
        if root not in _ancestors(target_hip, tparents):
            raise ValueError("The destination pelvis must descend from Hips_Position.")
        source_size = np.linalg.norm(sworld[head][:3, 3] - sworld[hip][:3, 3])
        target_size = np.linalg.norm(tworld[target_head][:3, 3] - tworld[target_hip][:3, 3])
        if min(source_size, target_size) < 1e-8:
            raise ValueError("The actor has coincident hips and head landmarks.")
        root_ratio = target_size / source_size
        root_parent = tparents[root]
        root_to_local = np.linalg.inv(tworld[root_parent][:3, :3]) if root_parent is not None else np.eye(3)
    driven_parents = {parent for node in mapped for parent in _ancestors(node, tparents)}
    roll_channels = [(tnames[name], tnames[driver], factor) for name, driver, factor in _ROLLS
                     if name in tnames and tnames.get(driver) in mapped
                     and tnames[name] not in mapped and tnames[name] not in driven_parents]
    if any("matrix" in target_nodes[node] for node in set(mapped) | {row[0] for row in roll_channels} | ({root} if root is not None else set())):
        raise ValueError("Animated destination joints need explicit glTF TRS transforms.")
    conventions = {}
    for node, src in mapped.items():
        children = [child for child in mapped if tparents[child] == node]
        align = np.eye(3)
        if children:
            child = max(children, key=lambda item: np.linalg.norm(tworld[item][:3, 3] - tworld[node][:3, 3]))
            a = axis @ (sworld[mapped[child]][:3, 3] - sworld[src][:3, 3])
            b = tworld[child][:3, 3] - tworld[node][:3, 3]
            if min(np.linalg.norm(a), np.linalg.norm(b)) >= 1e-8:
                align = _aim_rest(a, b)
        conventions[node] = (align @ axis @ srot[src]).T @ trot[node]
    frames = np.arange(first_frame, last_frame+1)
    scale_nodes = {node for node, src in mapped.items() if "scale" in tracks[src]}
    if len(frames) * (len(mapped) + len(scale_nodes) + len(roll_channels) + 1) > _MAX_SAMPLES:
        raise ValueError("The actor motion exceeds the preview keyframe limit.")
    rotations = {node: np.empty((len(frames), 4), dtype=np.float64) for node in mapped}
    translation = np.empty((len(frames), 3)) if root is not None else None
    absolute = {node for node, name in names.items() if "Arm" in name or "Hand" in name}
    for begin in range(0, len(frames), _BATCH):
        slots = slice(begin, begin + _BATCH)
        batch = frames[slots]
        worlds = _source_batch(batch, slocal, sparents, sorder, tracks)
        target_rotations = {}
        for node in torder:
            parent = tparents[node]
            parent_rot = target_rotations.get(parent, np.eye(3))
            transposed_parent = np.swapaxes(parent_rot, -2, -1)
            if node not in mapped:
                target_rotations[node] = parent_rot @ trot[parent].T @ trot[node] if parent is not None else trot[node]
                continue
            src = mapped[node]
            animated_world = _rotation(np.broadcast_to(worlds[src], (len(batch), 4, 4))[:, :3, :3])
            if node in absolute:
                dest = axis @ animated_world @ conventions[node]
            else:
                dest = axis @ animated_world @ srot[src].T @ axis.T @ trot[node]
            rotations[node][slots] = _quaternions(transposed_parent @ dest)
            target_rotations[node] = dest
        if translation is not None:
            pelvis = np.broadcast_to(worlds[hip], (len(batch), 4, 4))[:, :3, 3]
            if begin == 0:
                reference = pelvis[0].copy()
            translation[slots] = ((pelvis - reference) @ (root_to_local @ axis).T * root_ratio + tlocal[root][:3, 3])
    channels = [{"node": node, "path": "rotation", "values": _continuous(rows).astype(np.float32)}
                for node, rows in rotations.items()]
    for node, driver, factor in roll_channels:
        delta = _rotation(tlocal[driver][:3, :3]).T @ _basis(rotations[driver])
        twist = _continuous(_quaternions(delta))
        angle = np.unwrap(2 * np.arctan2(twist[:, 0], twist[:, 3]))
        angle -= 2 * np.pi * round(angle[0] / (2 * np.pi))
        half_angle = factor * angle / 2
        q = np.column_stack((np.sin(half_angle), np.zeros((len(frames), 2)), np.cos(half_angle)))
        q = _quaternions(_rotation(tlocal[node][:3, :3]) @ _basis(q))
        channels.append({"node": node, "path": "rotation", "values": _continuous(q).astype(np.float32)})
    scale_channels, affine_scales = _scale_channels(mapped, tracks, frames, slocal, target_nodes, conventions)
    channels.extend(scale_channels)
    if translation is not None:
        channels.append({"node": root, "path": "translation", "values": translation.astype(np.float32)})
    by_source = {node: name for name, node in snames.items()}
    return {"times": ((frames - first_frame) / fps).astype(np.float32), "channels": channels,
            "basis": axis.tolist(), "firstFrame": first_frame, "lastFrame": last_frame, "affineScales": affine_scales,
            "coverage": {"mappedJoints": len(mapped), "rootMotion": root is not None, "rollJoints": len(roll_channels),
                         "unmappedTracks": sorted(source_track_names - {by_source[node] for node in mapped.values()}),
                         "exactAffineScaleJoints": sorted(names[entry["node"]] for entry in affine_scales)}}
