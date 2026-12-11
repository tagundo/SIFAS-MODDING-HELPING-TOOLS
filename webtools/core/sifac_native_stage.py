"""Prepare decoded SIFAC rigid stage draws for a Unity stage hierarchy in memory."""

from collections import defaultdict, deque
import math

import numpy as np

from . import sifac_stage_geometry as geometry
from . import sifac_stage_spotlight_motion


_TO_UNITY = np.diag([1., 1., -1., 1.])
_MAX_NODES = 512
_MAX_TEXTURES = 64
_MAX_DRAWS = 512
_MAX_VERTICES = 1_000_000
_MAX_INFLUENCES = 4
_WEIGHT_SUM_TOLERANCE = 1e-6


def _joint_name(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 160
            or any(char in "/\\" or ord(char) < 32 for char in value)):
        raise ValueError("A native stage joint has an invalid name.")
    return value


def _joints(bones):
    if len(bones) > _MAX_NODES:
        raise ValueError("The native stage exceeds the joint limit.")
    # The original resolves parents and draws by NODE index, so only the index
    # and the Unity path (parent, name) must be unique. A repeated name is
    # looked up first-match in NODE order (FindNodeIndex 0x464360).
    lookup = {bone.index: bone for bone in bones}
    siblings = {(bone.parent_index, _joint_name(bone.name)) for bone in bones}
    if len(lookup) != len(bones) or len(siblings) != len(bones):
        raise ValueError("The native stage contains ambiguous joint identities.")
    children = {index: [] for index in lookup}
    queue = deque()
    for index, bone in lookup.items():
        if bone.parent_index == -1:
            queue.append(index)
        elif bone.parent_index in children:
            children[bone.parent_index].append(index)
        else:
            raise ValueError("A native stage joint has a missing parent.")
    nodes, indices, world = [], {}, {}
    while queue:
        index = queue.popleft()
        bone = lookup[index]
        local = geometry._matrix(bone.local_matrix)
        parent = indices.get(bone.parent_index)
        world[index] = local if parent is None else world[bone.parent_index] @ local
        indices[index] = len(nodes)
        nodes.append({"name": bone.name, "parent": parent, **geometry._trs(_TO_UNITY @ local @ _TO_UNITY)})
        queue.extend(children[index])
    if len(nodes) != len(bones):
        raise ValueError("The native stage joint hierarchy contains a cycle.")
    return nodes, indices, world


def repeated_names(nodes):
    """Return the names shared by several joints.

    The decoder keeps the source name on the first NODE of a repeated name,
    which is the node the original's first-match lookups bind; every later copy
    becomes a decoder-only '<name>_dup' that no source track can address, so
    a lookup of such a shared decoded name is refused instead of guessed.
    """
    seen, repeated = set(), set()
    for node in nodes:
        (repeated if node["name"] in seen else seen).add(node["name"])
    return repeated


def _owner(mesh, joint_indices):
    if not len(mesh.skin):
        return None
    if len(mesh.skin) != len(mesh.positions):
        raise ValueError("A native stage draw's joint weights do not match its vertices.")
    owner = None
    for influences in mesh.skin:
        positive = set()
        for joint, weight in influences:
            if joint not in joint_indices or not math.isfinite(weight) or weight < 0:
                raise ValueError("A native stage draw has invalid joint weights.")
            if weight > 0:
                positive.add(joint)
        if len(positive) != 1 or (owner is not None and owner not in positive):
            raise ValueError("The native stage adapter needs draws rigidly bound to one joint.")
        owner = positive.pop()
    return owner


def _skinned_joints(mesh, joint_indices):
    """Each vertex's authored (joint, weight) influences for a draw that binds several joints.

    None for static and rigid draws, and for invalid weights, which keep the unchanged rigid path
    (``_owner``) and its errors. Each vertex needs one to four weighted joints (a repeated joint adds up, as in
    the SIFAC hand accessory path) whose authored weights already sum to 1; they are kept as authored, never
    renormalized or pruned. A one-joint vertex is the single full-weight row of the original adapter.
    """
    if not len(mesh.skin) or len(mesh.skin) != len(mesh.positions):
        return None
    rows = []
    for influences in mesh.skin:
        joined = {}
        for joint, weight in influences:
            if joint not in joint_indices or not math.isfinite(weight) or weight < 0:
                return None
            if weight > 0:
                joined[joint] = joined.get(joint, 0.) + weight
        rows.append(joined)
    if len({joint for row in rows for joint in row}) < 2:
        return None
    if any(not 1 <= len(row) <= _MAX_INFLUENCES or abs(math.fsum(row.values()) - 1.) > _WEIGHT_SUM_TOLERANCE
           for row in rows):
        raise ValueError("The native stage skinned-draw adapter needs one to four weighted joints per vertex "
                         "whose weights sum to 1.")
    return [sorted(row.items()) for row in rows]


def _skinned_draw(mesh, joints, joint_indices, palette, material, node):
    """A skinned draw on an identity carrier node: bind-space geometry, the BML inverse binds and authored weights.

    Noesis stores the vertices after its pre-transform P (``bind_transform``). The authored MTXP matrix M of
    each joint acts on the unbaked vertices, so the Unity bind pose is M * inverse(P) in the Unity basis.
    """
    bones = sorted({joint for row in joints for joint, _ in row}, key=joint_indices.__getitem__)
    if set(bones) - palette.keys():
        raise ValueError("A native stage skinned draw's MTXP palette is missing a weighted joint.")
    unbake = geometry._inverse(geometry._matrix(mesh.bind_transform))
    binds = [_TO_UNITY @ (geometry._matrix(palette[bone]) @ unbake) @ _TO_UNITY for bone in bones]
    if not all(np.isfinite(bind).all() and np.allclose(bind[3], [0, 0, 0, 1], atol=1e-6, rtol=0) for bind in binds):
        raise ValueError("A native stage skinned draw has an invalid MTXP bind matrix.")
    offsets = {bone: index for index, bone in enumerate(bones)}
    return {"node": node, "submesh": _draw(mesh, np.eye(4), material),
            "bones": [joint_indices[bone] for bone in bones],
            "bindPoses": [{f"e{r}{c}": float(bind[r, c]) for r in range(4) for c in range(4)} for bind in binds],
            "joints": [[offsets[joint] for joint, _ in row] + [0] * (4 - len(row)) for row in joints],
            "weights": [[float(weight) for _, weight in row] + [0.] * (4 - len(row)) for row in joints]}


def _unit(vectors):
    return vectors / np.linalg.norm(vectors, axis=1)[:, None]


def _tangents(mesh, normals, inverse):
    count = len(normals)
    linear = inverse[:3, :3].T @ _TO_UNITY[:3, :3]
    tangents = geometry._rows(mesh.tangents, count, 3) @ linear
    binormals = geometry._rows(mesh.binormals, count, 3) @ linear
    tangents -= normals * np.sum(tangents * normals, axis=1, keepdims=True)
    missing = np.linalg.norm(tangents, axis=1) < 1e-10
    if missing.any():
        axes = np.eye(3)[np.argmin(np.abs(normals[missing]), axis=1)]
        tangents[missing] = np.cross(axes, normals[missing])
    tangents = _unit(tangents)
    # PNG UV conversion reverses V, hence the bitangent in Unity is -B.
    handedness = np.where(np.sum(np.cross(normals, tangents) * -binormals, axis=1) < 0, -1, 1)
    return np.column_stack((tangents, handedness)).tolist()


def _draw(mesh, matrix, material):
    count = len(mesh.positions)
    inverse = geometry._inverse(matrix)
    positions = geometry._rows(mesh.positions, count, 3)
    positions = (positions - matrix[:3, 3]) @ inverse[:3, :3].T
    faces = np.asarray(mesh.triangles, dtype=np.int64)
    if faces.shape != (len(mesh.triangles), 3) or (faces < 0).any() or (faces >= count).any():
        raise ValueError("A native stage triangle references a missing vertex.")
    axes = _TO_UNITY[:3, :3]
    draw = {"material": material, "positions": (positions @ axes).tolist(),
            # Noesis reverses the stored Blade indices for its target basis.
            # Reflecting Z for Unity restores the stored order once.
            "triangles": faces[:, (0, 2, 1)].tolist()}
    if len(mesh.normals):
        # The decoder baked directions using the bind's linear transform.
        # Undo that exact operation before passing native local-space normals.
        local = geometry._rows(mesh.normals, count, 3) @ inverse[:3, :3].T
        normals = _unit(geometry._normals(local, positions, faces) @ axes)
        draw["normals"] = normals.tolist()
        if len(getattr(mesh, "tangents", ())) and len(getattr(mesh, "binormals", ())):
            draw["tangents"] = _tangents(mesh, normals, inverse)
    for label, values in (("uv0", mesh.uvs), ("uv1", mesh.uvs2)):
        if len(values):
            uv = geometry._rows(values, count, 2)
            uv[:, 1] = 1 - uv[:, 1]
            draw[label] = uv.tolist()
    if len(mesh.colors):
        colors = geometry._rows(mesh.colors, count, 4)
        if ((colors < 0) | (colors > 255)).any():
            raise ValueError("A native stage draw has an invalid vertex color.")
        draw["colors"] = (colors / 255).tolist()
    return draw


def _materials(meshes, materials, images):
    sources = {}
    for material in materials:
        # A repeated BML MATE name is one table entry when the fields this table reads agree.
        known = sources.setdefault(material.name, material)
        if (tuple(known.ambient), known.diffuse_tex) != (tuple(material.ambient), material.diffuse_tex):
            raise ValueError("The native stage has ambiguous material identities.")
    indices, texture_indices, table, textures, unresolved = {}, {}, [], [], set()
    for name in dict.fromkeys(mesh.material_name for mesh in meshes):
        material = sources.get(name)
        color = tuple(material.ambient) if material is not None else (1., 1., 1., 1.)
        if len(color) != 4 or not all(math.isfinite(value) and 0 <= value <= 1 for value in color):
            raise ValueError("A native stage material has an invalid ambient color.")
        texture = material.diffuse_tex if material is not None else None
        image = images.get(texture)
        if image is not None and texture not in texture_indices:
            if not isinstance(image, bytes) or not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("A native stage material has an invalid diffuse PNG.")
            texture_indices[texture] = len(textures)
            textures.append(image)
        if texture and image is None:
            unresolved.add(texture)
        indices[name] = len(table)
        table.append({"name": name or "Default", "texture": texture_indices.get(texture), "color": list(color)})
    if len(textures) > _MAX_TEXTURES:
        raise ValueError("The native stage exceeds the diffuse texture limit.")
    return indices, table, textures, sorted(unresolved)


def build_hierarchy(model, images, *, skinned_draws=False, bind_palettes=None):
    """Return a native hierarchy and ordered PNG bytes from an already decoded model.

    Rigid draws attach to their real transform, with original joint and material
    identity. Static geometry without weights stays on a stage root. Images are
    already decoded by the source reader and stay in memory.

    ``skinned_draws`` (default off = the previous behaviour, which rejects a draw bound to several joints):
    a draw over several joints whose vertices each have one to four weighted joints with authored weights
    summing to 1 becomes a ``skinnedDraws`` row on its own identity root node (A1): bind-space geometry, its
    weighted joints, the authored MTXP inverse binds from ``bind_palettes`` ({id(draw): (draw, {joint: MTXP
    matrix})}) and the authored weights (one full-weight joint per vertex in st011; two blended joints per
    vertex in the st014, st015 and st105 flags).
    Rigid and static draws keep the unchanged path, including its rigid-binding check.
    """
    meshes = [mesh for mesh in model.submeshes if len(mesh.positions) and len(mesh.triangles)]
    if not meshes:
        raise ValueError("The native stage has no visible triangle draws.")
    count = sum(len(mesh.positions) for mesh in meshes)
    if len(meshes) > _MAX_DRAWS or count > _MAX_VERTICES:
        raise ValueError("The native stage exceeds the geometry limit.")
    nodes, joint_indices, world = _joints(model.bones)
    material_indices, materials, textures, unresolved = _materials(meshes, model.materials, images)
    static, skinned = [], []
    for mesh in meshes:
        joints = _skinned_joints(mesh, joint_indices) if skinned_draws else None
        if joints is not None:
            entry = (bind_palettes or {}).get(id(mesh))
            if entry is None or entry[0] is not mesh or entry[1] is None:
                raise ValueError("A native stage skinned draw needs one unambiguous authored MTXP palette.")
            skinned.append((mesh, joints, entry[1]))
            continue
        owner = _owner(mesh, joint_indices)
        draw = _draw(mesh, world[owner] if owner is not None else np.eye(4), material_indices[mesh.material_name])
        if owner is None:
            static.append(draw)
        else:
            nodes[joint_indices[owner]].setdefault("submeshes", []).append(draw)
    if static:
        names = {node["name"] for node in nodes}
        name = next((name for name in ("StageGeometry", *(f"StageGeometry_{i}" for i in range(1, _MAX_NODES)))
                     if name not in names), None)
        if name is None or len(nodes) >= _MAX_NODES:
            raise ValueError("The native stage exceeds the joint limit.")
        nodes.append({"name": name, "parent": None, **geometry._trs(np.eye(4)), "submeshes": static})
    rows = []
    for index, (mesh, joints, palette) in enumerate(skinned):
        names = {node["name"] for node in nodes}
        name = next((name for name in (f"StageSkin{index}", *(f"StageSkin{index}_{i}" for i in range(1, _MAX_NODES)))
                     if name not in names), None)
        if name is None or len(nodes) >= _MAX_NODES:
            raise ValueError("The native stage exceeds the joint limit.")
        rows.append(_skinned_draw(mesh, joints, joint_indices, palette, material_indices[mesh.material_name],
                                  len(nodes)))
        nodes.append({"name": name, "parent": None, **geometry._trs(np.eye(4))})
    hierarchy = {"nodes": nodes, "materials": materials}
    coverage = {"joints": len(model.bones), "draws": len(meshes), "vertices": count,
                "triangles": sum(len(mesh.triangles) for mesh in meshes), "diffuseTextures": len(textures),
                "unresolvedDiffuseTextures": unresolved}
    if not skinned_draws:
        return {"hierarchy": hierarchy, "textures": textures, "coverage": coverage}
    coverage["skinnedDraws"] = len(rows)
    return {"hierarchy": hierarchy, "textures": textures, "coverage": coverage, "skinnedDraws": rows}


_NATIVE_PROPERTIES = {
    "translation": ("localPosition", (1, 1, -1)),
    "rotation": ("localRotation", (-1, -1, 1, 1)),
    "scale": ("localScale", (1, 1, 1)),
}
_TRANSFORM_PRECISION = 1e-5


def _same_pose(left, right):
    return all(abs(a - b) <= _TRANSFORM_PRECISION for a, b in zip(left, right))


def _constant_channels(take, joints):
    channels = {}
    for track in take.tracks:
        if track.bone_name not in joints:
            continue
        for name, (_, basis) in _NATIVE_PROPERTIES.items():
            keys = getattr(track, name)
            if not keys:
                continue
            value = tuple(keys[0][1])
            if (len(value) != len(basis) or not all(map(math.isfinite, value))
                    or any(tuple(key) != value for _, key in keys[1:])):
                raise ValueError(f"Stage take '{take.name}' needs time-varying transform sampling.")
            converted = tuple(axis * sign for axis, sign in zip(value, basis))
            if name == "rotation":
                rest = joints[track.bone_name][name]
                length = math.hypot(*converted)
                if length < 1e-10:
                    raise ValueError("A stage take has a zero quaternion.")
                sign = -1 if sum(a * b for a, b in zip(converted, rest)) < 0 else 1
                converted = tuple(sign * axis / length for axis in converted)
            channel = track.bone_name, name
            if channel in channels:
                raise ValueError("A stage take binds one joint property more than once.")
            channels[channel] = converted
    return channels


def build_motion_curves(stage, cue_tracks, duration):
    """Compile source stage transforms on the soundtrack clock.

    Native GMK clips start at unit weight. Overlapping translation and scale
    samples are averaged, and mode 3 restores the BML rest pose on removal
    for takes with an ANMT block. Spotlight loops retain their authored rotations.
    """
    if type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 900:
        raise ValueError("Choose a native stage playback duration up to 900 seconds.")
    nodes = stage["hierarchy"]["nodes"]
    repeated = repeated_names(nodes)
    joints = {node["name"]: node for node in nodes if node["name"] not in repeated}
    paths, path_by_name = [], {}
    for node in nodes:
        index, name = node["parent"], node["name"]
        path = name if index is None else paths[index] + "/" + name
        paths.append(path)
        if name not in repeated:
            path_by_name[name] = path

    takes = {take.name: take for take in stage["motionTakes"]}
    material_names = {take["name"] for take in stage["materialTakes"]}
    active = defaultdict(list)
    cached = {}
    for lane in cue_tracks:
        for event in lane["events"]:
            take = event["values"].get("animationTake")
            if take not in takes or event["duration"] <= 0 or event["start"] >= duration:
                continue
            if take not in cached:
                if any(track.bone_name in repeated for track in takes[take].tracks):
                    raise ValueError(f"Stage take '{take}' names a repeated stage joint.")
                cached[take] = _constant_channels(takes[take], joints)
            restore = event["stageSourceCue"].get("loopMode") in (0, 3) and take in material_names
            stop = min(duration, event["start"] + event["duration"])
            for channel, value in cached[take].items():
                active[channel].append((event["start"], stop, value, restore))

    curves = []
    for (joint, property_name), spans in active.items():
        rest = joints[joint][property_name]
        if all(_same_pose(value, rest) for _, _, value, _ in spans):
            continue
        changes = defaultdict(list, {0.: []})
        for identifier, (first, last, value, restore) in enumerate(spans):
            if not restore:
                raise ValueError(f"Stage joint '{joint}' needs the source clip's removal behavior.")
            changes[first].append((identifier, value))
            if last < duration:
                changes[last].append((identifier, None))
        current, poses = {}, []
        for stamp, edited in sorted(changes.items()):
            for identifier, value in edited:
                if value is None:
                    del current[identifier]
                else:
                    current[identifier] = value
            if not current:
                pose = rest
            elif property_name == "rotation":
                pose = next(iter(current.values()))
                if not all(_same_pose(pose, row) for row in current.values()):
                    raise ValueError(f"Stage joint '{joint}' needs concurrent quaternion blending.")
            else:
                pose = [math.fsum(axes) / len(current) for axes in zip(*current.values())]
            if not poses or not _same_pose(pose, poses[-1][1]):
                poses.append((stamp, pose))
        native_property, _ = _NATIVE_PROPERTIES[property_name]
        for axis, name in enumerate("xyzw"[:len(rest)]):
            if property_name == "rotation" or any(abs(pose[axis] - rest[axis]) > _TRANSFORM_PRECISION for _, pose in poses):
                curves.append({"path": path_by_name[joint], "property": native_property + "." + name,
                               "keys": [[stamp, pose[axis], 0., 0., True] for stamp, pose in poses]})
    spotlight = sifac_stage_spotlight_motion.build_rotation_curves(
        stage, cue_tracks, duration, path_by_name, _NATIVE_PROPERTIES["rotation"][1])
    ordinary_bindings = {(curve["path"], curve["property"]) for curve in curves}
    if any((curve["path"], curve["property"]) in ordinary_bindings for curve in spotlight):
        raise ValueError("The native stage needs concurrent spotlight and ordinary rotation blending.")
    curves.extend(spotlight)
    if sum(len(curve["keys"]) for curve in curves) > 100_000:
        raise ValueError("The native stage exceeds the transform key limit.")
    return curves
