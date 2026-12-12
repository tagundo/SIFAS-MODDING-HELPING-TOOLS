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
# The SIFAS client (Unity 2018.4) skins at most four bone weights per vertex.
_MAX_INFLUENCES = 4
_WEIGHT_SUM_TOLERANCE = 1e-6
# A source sum further than this from 1 is not float rounding (st003 kamome: at most 6.6e-5); it stays an error,
# because the engine uses the weights as stored and never renormalizes them.
_SOURCE_SUM_TOLERANCE = 1e-3
# BML MESH weight_count (+0x5d) -> the weight/index pairs the PS4 engine skins with (variant table at VA
# 0x92d0d0): 2-4 read Weights0/Indices0.xyzw, 5-6 also Weights1/Indices1.xy. 0 and 7+ set no skin bit, and 1 is
# one palette index without a weight, so neither is a blended skin.
ENGINE_SKIN_PAIRS = {2: 4, 3: 4, 4: 4, 5: 6, 6: 6}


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
    (``_owner``) and its errors. Otherwise one ``{joint: weight}`` per vertex (a repeated joint adds up, as in
    the SIFAC hand accessory path), checked and fitted to the Unity skin by ``_unity_weights``.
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
    return rows


def _unity_weights(rows, weight_count, unread):
    """Each vertex's sorted (joint, weight) influences for the four-bone Unity skin, and the reduction record.

    ``weight_count`` is the draw's BML MESH weight count; ``unread`` counts vertices whose decoded influences
    include a slot the engine does not read (Weights1.zw of a five- or six-pair draw). A vertex needs one to
    ``ENGINE_SKIN_PAIRS[weight_count]`` weighted joints whose source weights sum to 1 within float rounding.
    A vertex with at most four joints and a sum within 1e-6 is kept exactly as authored (st011, st014, st015,
    st105). Port reduction (maintainer decision 2026-12-11; not a source rule, the engine skins all its pairs
    as stored): a vertex with more than four joints keeps the four largest weights (larger weight first, then
    the lower joint index) renormalized to sum 1 (st003 kamome), and a vertex whose source sum is off by more
    than 1e-6 is renormalized. The record is None when no vertex changed.
    """
    pairs = ENGINE_SKIN_PAIRS.get(weight_count)
    if pairs is None:
        raise ValueError(f"A native stage skinned draw has BML weight count {weight_count}, "
                         "which the engine does not blend-skin.")
    if unread:
        raise ValueError("A native stage skinned draw has decoded joint weights the engine does not read.")
    fitted, reduced, renormalized, dropped = [], 0, 0, 0.
    for row in rows:
        total = math.fsum(row.values())
        if not 1 <= len(row) <= pairs or abs(total - 1.) > _SOURCE_SUM_TOLERANCE:
            raise ValueError(f"The native stage skinned-draw adapter needs 1 to {pairs} weighted joints per vertex "
                             "whose weights sum to 1.")
        if len(row) <= _MAX_INFLUENCES and abs(total - 1.) <= _WEIGHT_SUM_TOLERANCE:
            fitted.append(sorted(row.items()))
            continue
        ordered = geometry.strongest_influences(row, len(row))
        kept = ordered[:_MAX_INFLUENCES]
        if len(ordered) > _MAX_INFLUENCES:
            reduced += 1
            dropped = max(dropped, ordered[_MAX_INFLUENCES][1])
        else:
            renormalized += 1
        scale = math.fsum(weight for _, weight in kept)
        fitted.append(sorted((joint, weight / scale) for joint, weight in kept))
    record = None
    if reduced or renormalized:
        record = {"weightCount": weight_count, "vertices": len(rows),
                  "maxSourceInfluences": max(len(row) for row in rows), "reducedVertices": reduced,
                  "renormalizedOnlyVertices": renormalized, "maxDroppedWeight": dropped}
    return fitted, record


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
    a draw over several joints whose vertices each have weighted joints with source weights summing to 1
    becomes a ``skinnedDraws`` row on its own identity root node (A1): bind-space geometry, its weighted joints,
    the authored MTXP inverse binds from ``bind_palettes`` ({id(draw): (draw, {joint: MTXP matrix}, BML weight
    count, vertices with unread decoded weights)}) and the authored weights (one full-weight joint per vertex in
    st011; two blended joints per vertex in the st014, st015 and st105 flags), fitted to four bones per vertex
    by ``_unity_weights`` (st003 kamome: up to five). Each draw that port reduction changed is listed in
    ``skinWeightReductions``, which is present only when it is not empty.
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
            if entry is None or len(entry) != 4 or entry[0] is not mesh or entry[1] is None:
                raise ValueError("A native stage skinned draw needs one unambiguous authored MTXP palette.")
            joints, record = _unity_weights(joints, entry[2], entry[3])
            skinned.append((mesh, joints, entry[1], record))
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
    rows, reductions = [], []
    for index, (mesh, joints, palette, record) in enumerate(skinned):
        names = {node["name"] for node in nodes}
        name = next((name for name in (f"StageSkin{index}", *(f"StageSkin{index}_{i}" for i in range(1, _MAX_NODES)))
                     if name not in names), None)
        if name is None or len(nodes) >= _MAX_NODES:
            raise ValueError("The native stage exceeds the joint limit.")
        rows.append(_skinned_draw(mesh, joints, joint_indices, palette, material_indices[mesh.material_name],
                                  len(nodes)))
        if record is not None:
            reductions.append({"draw": getattr(mesh, "name", None), "carrier": name,
                               "material": mesh.material_name, **record})
        nodes.append({"name": name, "parent": None, **geometry._trs(np.eye(4))})
    hierarchy = {"nodes": nodes, "materials": materials}
    coverage = {"joints": len(model.bones), "draws": len(meshes), "vertices": count,
                "triangles": sum(len(mesh.triangles) for mesh in meshes), "diffuseTextures": len(textures),
                "unresolvedDiffuseTextures": unresolved}
    if not skinned_draws:
        return {"hierarchy": hierarchy, "textures": textures, "coverage": coverage}
    coverage["skinnedDraws"] = len(rows)
    return {"hierarchy": hierarchy, "textures": textures, "coverage": coverage, "skinnedDraws": rows,
            **({"skinWeightReductions": reductions} if reductions else {})}


def reduction_note(record):
    """The port note for one ``skinWeightReductions`` record."""
    return (f"Port reduction, not a source rule: skinned draw {record['draw']} ({record['material']}, BML weight "
            f"count {record['weightCount']}, up to {record['maxSourceInfluences']} joints per vertex) keeps the "
            f"{_MAX_INFLUENCES} largest joint weights for the {_MAX_INFLUENCES}-bone Unity skin, renormalized to "
            f"sum 1, on {record['reducedVertices']} of {record['vertices']} vertices (largest dropped weight "
            f"{record['maxDroppedWeight']:.6g}); {record['renormalizedOnlyVertices']} more vertices are only "
            f"renormalized (source sum off by more than {_WEIGHT_SUM_TOLERANCE:g}).")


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


HOLD_RULE = (
    "engine removal of a loop-mode 1 or 2 cue (eboot): at window expiry a looping non-kind-3 gimmick whose loop byte "
    "is not 2 calls stop(1) (0x22d2e0..0x22d364 -> 0x22ea00) and a loop byte 2 finishes its cycle with the loop flag "
    "cleared first (0x22d2ef); stop(1) freezes an attached looping clip without an ANMT block (0x22ea57..0x22ea95: "
    "controller speed 0) and detaches any other clip (0x22ea72 -> 0x464740), which calls each bound track's reset "
    "hook (vtable +0x28, 0x4647f0..0x4647ff) with the controller's reset flag (+0x58, set at 0x4663ef from the "
    "creation argument 0x23a875), and that flag is (loop byte == 0 or == 3) (0x23947c..0x23949a). The ANSK hook "
    "(vtable 0xc13b48 +0x28 = 0x474fe0) and the ANMT hook (vtable 0xc13980 +0x28 = 0x46f8e0; tag ANMT at 0x46674b, "
    "constructor call 0x46678e -> 0x46fcf0, vtable store 0x46fd01) both return without a write when the flag is 0 "
    "(test dl, dl; je), and the model update (0x4649f0, traced for Elichika 2eb5d8df) only applies attached clips, "
    "so a loop-mode 1 or 2 take keeps its last applied pose after removal. A constant non-rest take whose every "
    "activation has loop mode 1 or 2 therefore steps from rest to its pose at its first activation and holds it "
    "(Elichika stage_scene_takes.held_constant_takes compiles the same takes, since 2eb5d8df)")


def motion_take_channels(takes):
    """{take name: sorted (joint, property) channels the take binds}, for every take of ``takes``.

    ``sifac_stage_source.load_native`` stores it for the whole stage as ``stage["motionTakeChannels"]``, so a caller
    that hands ``build_motion_curves`` a stage with only some of its ``motionTakes`` (Elichika ``compile_takes``
    passes ``{**stage, "motionTakes": ordinary}``) still has the channels of the takes it took out.
    """
    return {take.name: sorted({(track.bone_name, prop) for track in take.tracks
                               for prop in _NATIVE_PROPERTIES if getattr(track, prop)}) for take in takes}


def held_constant_takes(stage, cue_tracks, duration):
    """The constant takes that ``HOLD_RULE`` holds, as in Elichika ``stage_scene_takes.held_constant_takes``.

    A take qualifies when it is activated (an event with a positive duration that starts before ``duration``), every
    activation has loop mode 1 or 2, it names no repeated joint, its keys are constant, one of its channels differs
    from the rest pose (``_same_pose``) and no other activated take binds one of its channels.

    Caller contract: "another activated take" counts every take of ``stage["motionTakeChannels"]`` (the whole stage,
    from ``load_native``) as well as of ``stage["motionTakes"]``, so the answer does not depend on which takes a caller
    left in ``motionTakes``; a constant take that shares a channel with a take the caller took out (a time-varying
    take that Elichika compiles itself) is not held. A hand-built stage without ``motionTakeChannels`` must list
    every activated motion take in ``motionTakes``.
    """
    nodes = stage["hierarchy"]["nodes"]
    repeated = repeated_names(nodes)
    joints = {node["name"]: node for node in nodes if node["name"] not in repeated}
    takes = {take.name: take for take in stage["motionTakes"]}
    channels_of = {**stage.get("motionTakeChannels", {}), **motion_take_channels(takes.values())}
    modes, bound = defaultdict(set), defaultdict(set)
    for lane in cue_tracks:
        for event in lane["events"]:
            name = event["values"].get("animationTake")
            if name in channels_of and event["duration"] > 0 and event["start"] < duration:
                for channel in channels_of[name]:
                    bound[tuple(channel)].add(name)
                if name in takes:
                    modes[name].add(event["stageSourceCue"].get("loopMode"))
    held = set()
    for name, loop_modes in sorted(modes.items()):
        take = takes[name]
        if not loop_modes <= {1, 2} or any(track.bone_name in repeated for track in take.tracks):
            continue
        try:
            channels = _constant_channels(take, joints)
        except ValueError:
            continue  # a time-varying take is not a constant take
        moved = any(not _same_pose(value, joints[joint][prop]) for (joint, prop), value in channels.items())
        if moved and all(bound[channel] == {name} for channel in channels):
            held.add(name)
    return held


BINDING_RULES = ("engine", "previous")
SAME_JOINT_RULE = (
    "same-joint bindings (research r18 CB11-CB15, CB15 as corrected by its verifier; approved). RESEARCH r20 COULD "
    "NOT RE-VERIFY THIS RULE: it lists the overlap rule ('translation and scale averaged, rotation from the last "
    "clip') as unverified because the pose code was not traced again, and the order of cues dispatched in the same "
    "frame is unverified too; it only shows where cues overlap. Every gimmick clip attaches to the stage model with "
    "priority 0 at the end of the attach list (0x464680 -> 0x466dd0; CB11), the apply 0x466a90 evaluates the list "
    "in a stable priority order, so in attach order (CB12), each binding with weight 1.0. Per joint channel (CB13): "
    "translation and scale are the weighted mean of every attached binding that has a track for it (0x474620 lists, "
    "resolver 0x4ed270: two weight-1 bindings give the arithmetic mean); rotation is blended in place with weight "
    "1, so the binding applied last, the most recently attached one, wins. Lane end (CB15 corrected, 0x22d2c2.."
    "0x22d2f3, stop 0x22ea00): a loop-mode 1/3 main without an ANMT block stops at window expiry and stays attached "
    "with speed 0 ('freeze', still bound); any other main is detached (loop mode 0 and 2 after playing out: a "
    "loop-mode 0 main on a lane without laneEnd, a compile_cues(loop0='window') lane that ends at the window, "
    "detaches at max(lane end, onset + (take length - clipIn) / speed), cut by the next activation of its cue and "
    "the duration; a loop0='clip_end' lane already ends there). The "
    "detach (0x464740) calls each binding's reset hook 0x474fe0 with the flag anim+0x58 = (loop byte 0 or 3) for a "
    "main clip (1 for sub clips and kind-3 '<clip>04', not compiled here; CB14): with the flag the joint channels the "
    "binding has tracks for return to the BML rest pose ('rest'), without it they keep their last resolved pose "
    "('keep'); the still-attached bindings rewrite the channel on the next evaluate. A re-activation of the same cue "
    "(op299: stop(1), then play) first applies its lane-end rule, then attaches it again; a frozen looping main is "
    "detached and re-attached, so it moves to the end of the list (CB15 b). Cues starting at one soundtrack time "
    "attach in source order (BTL event index, then record ordinal: the type manager walks records in ascending index, "
    "CB15 c; the order of different events of one frame is the unverified part). The pose of a channel is therefore: "
    "the mean (T/S) or the last binding (R) of the attached list when it is not empty; else the rest pose when a "
    "'rest' detach emptied it, otherwise the last pose. bindings='engine' (default) applies it to the constant takes "
    "this sampler compiles; bindings='previous' keeps the previous rule (averaged T/S, concurrent differing "
    "rotations refused, removal only by HOLD_RULE or a loop-mode 0/3 ANMT take, anything else refused). A channel "
    "that a 'freeze' or 'keep' binding shares with an activated take this sampler does not compile (Elichika "
    "compile_takes' time-varying takes) is refused, as the previous rule refused it; a spotlight rotation and an "
    "ordinary rotation on one joint are still refused (their blend needs both samplers)")


def _lane_end_rule(loop_mode, anmt):
    """``SAME_JOINT_RULE``: what a gimmick main does to its bindings at its lane end ('freeze', 'rest' or 'keep')."""
    if loop_mode not in (0, 1, 2, 3):
        return None
    if loop_mode in (1, 3) and not anmt:
        return "freeze"
    return "rest" if loop_mode in (0, 3) else "keep"


def _loop0_detach(event, take, later, duration):
    """``SAME_JOINT_RULE``: when a loop-mode 0 main on a lane without ``laneEnd`` (compile_cues(loop0='window'),
    which ends at the window) detaches: max(lane end, onset + (take length - clipIn) / speed), cut by the next
    activation of its cue (``later``, the lane's following events) and the duration."""
    try:
        fps, end_frame = float(take.fps), float(take.end_frame)
    except (AttributeError, TypeError, ValueError):
        fps = end_frame = math.nan
    if not 0 < fps <= 1000 or not math.isfinite(end_frame) or end_frame < 0:
        raise ValueError(f"Stage take '{take.name}' needs its length for the loop-mode 0 detach.")
    values = event["values"]
    played = max(0., end_frame / fps - values.get("clipIn", 0)) / values.get("speed", 1)
    following = later[0]["start"] if later else duration
    return min(duration, following, max(event["start"] + event["duration"], event["start"] + played))


def _engine_channel_poses(spans, rest, rotation, duration):
    """``SAME_JOINT_RULE`` poses [(stamp, pose)] of one joint channel from its spans
    (start, stop, value, identity, order, end rule)."""
    changes = defaultdict(lambda: ([], []))
    changes[0.]
    for start, stop, value, identity, order, end in spans:
        changes[start][1].append((order, identity, value))
        if stop < duration:
            changes[stop][0].append((identity, end))
    attached, pose, poses = [], rest, []  # attached: [identity, value] in attach order
    for stamp in sorted(changes):
        ends, attaches = changes[stamp]
        reset = False
        for identity, end in ends:
            index = next((i for i, row in enumerate(attached) if row[0] == identity), None)
            if index is None or end == "freeze":
                continue
            del attached[index]
            reset = reset or end == "rest"
        for _, identity, value in sorted(attaches, key=lambda row: row[0]):
            attached[:] = [row for row in attached if row[0] != identity]  # a frozen main re-attaches at the end
            attached.append([identity, value])
        if attached:
            values = [row[1] for row in attached]
            pose = values[-1] if rotation else [math.fsum(axes) / len(values) for axes in zip(*values)]
        elif reset:
            pose = rest
        if not poses or not _same_pose(pose, poses[-1][1]):
            poses.append((stamp, pose))
    return poses


def _append_pose_curves(curves, path, property_name, rest, poses):
    native_property, _ = _NATIVE_PROPERTIES[property_name]
    for axis, name in enumerate("xyzw"[:len(rest)]):
        if property_name == "rotation" or any(abs(pose[axis] - rest[axis]) > _TRANSFORM_PRECISION for _, pose in poses):
            curves.append({"path": path, "property": native_property + "." + name,
                           "keys": [[stamp, pose[axis], 0., 0., True] for stamp, pose in poses]})


def build_motion_curves(stage, cue_tracks, duration, *, bindings="engine"):
    """Compile source stage transforms on the soundtrack clock.

    Native GMK clips start at unit weight. Overlapping translation and scale
    samples are averaged, and mode 3 restores the BML rest pose on removal
    for takes with an ANMT block. Spotlight loops retain their authored rotations.

    Only takes with constant transforms are sampled; a take whose keys vary over
    time is refused. Since ``sifac_stage_cues.LOOP_MODE_RULE`` a record with a high
    loop-mode byte gets its take, so the default cues of 0340 on st019 reach this
    refusal (sakura_default, raw 257 -> 1, take 019_move_wood_all_002) where they
    used to give no take; such takes need a time-varying sampler.

    ``bindings`` (default ``"engine"``): ``SAME_JOINT_RULE`` (approved r18 CB13-CB15; r20 could not re-verify it).
    ``"previous"`` is the previous rule: ``HOLD_RULE``: a constant take whose pose differs from rest and whose every
    activation has loop mode 1 or 2 is held from its first activation on and never
    restored (``held_constant_takes``), when it names no repeated joint and no
    other activated take binds one of its channels, counting the takes of
    ``stage["motionTakeChannels"]`` that a caller left out of ``motionTakes``.
    Any other non-restoring constant take is refused there.
    """
    if type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 900:
        raise ValueError("Choose a native stage playback duration up to 900 seconds.")
    if bindings not in BINDING_RULES:
        raise ValueError("Choose a supported SIFAC same-joint binding rule.")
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
    engine = bindings == "engine"
    held = set() if engine else held_constant_takes(stage, cue_tracks, duration)
    active = defaultdict(list)
    cached = {}
    outside = defaultdict(set)  # SAME_JOINT_RULE: channels of activated takes this sampler does not compile
    for lane_index, lane in enumerate(cue_tracks):
        for event_index, event in enumerate(lane["events"]):
            take = event["values"].get("animationTake")
            if (engine and take not in takes and take in stage.get("motionTakeChannels", {})
                    and event["duration"] > 0 and event["start"] < duration):
                for channel in stage["motionTakeChannels"][take]:
                    outside[tuple(channel)].add(take)
            if take not in takes or event["duration"] <= 0 or event["start"] >= duration:
                continue
            if "kind3Clip" in event["values"]:
                # compile_cues(kind3="fade_driven"): the clip time is the cue fade value, not a free-running take.
                raise ValueError(f"Stage take '{take}' is a fade-driven kind-3 clip, which these transform curves do "
                                 "not sample.")
            if take not in cached:
                if any(track.bone_name in repeated for track in takes[take].tracks):
                    raise ValueError(f"Stage take '{take}' names a repeated stage joint.")
                cached[take] = _constant_channels(takes[take], joints)
            stop = min(duration, event["start"] + event["duration"])
            if engine:
                mode = event["stageSourceCue"].get("loopMode")
                end = _lane_end_rule(mode, take in material_names)
                if mode == 0 and event["values"].get("laneEnd") != "clip_end":
                    stop = _loop0_detach(event, takes[take], lane["events"][event_index + 1:], duration)
                order = tuple(event["values"].get("sourceCueOrder", (event_index, lane_index)))
                for channel, value in cached[take].items():
                    active[channel].append((event["start"], stop, value, (lane_index, take), order, end))
                continue
            # True: rest on removal; "hold": the HOLD_RULE pose stays; False: refused below.
            restore = "hold" if take in held else (
                event["stageSourceCue"].get("loopMode") in (0, 3) and take in material_names)
            for channel, value in cached[take].items():
                active[channel].append((event["start"], stop, value, restore))

    curves = []
    for (joint, property_name), spans in active.items():
        rest = joints[joint][property_name]
        if all(_same_pose(span[2], rest) for span in spans):
            continue
        if engine:
            if any(span[5] is None for span in spans) or (
                    outside.get((joint, property_name)) and any(span[5] != "rest" for span in spans)):
                raise ValueError(f"Stage joint '{joint}' needs the source clip's removal behavior.")
            poses = _engine_channel_poses(spans, rest, property_name == "rotation", duration)
            _append_pose_curves(curves, path_by_name[joint], property_name, rest, poses)
            continue
        changes = defaultdict(list, {0.: []})
        for identifier, (first, last, value, restore) in enumerate(spans):
            if not restore:
                raise ValueError(f"Stage joint '{joint}' needs the source clip's removal behavior.")
            changes[first].append((identifier, value))
            if last < duration and restore != "hold":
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
        _append_pose_curves(curves, path_by_name[joint], property_name, rest, poses)
    spotlight = sifac_stage_spotlight_motion.build_rotation_curves(
        stage, cue_tracks, duration, path_by_name, _NATIVE_PROPERTIES["rotation"][1],
        **({} if engine else {"bindings": "previous"}))
    ordinary_bindings = {(curve["path"], curve["property"]) for curve in curves}
    if any((curve["path"], curve["property"]) in ordinary_bindings for curve in spotlight):
        raise ValueError("The native stage needs concurrent spotlight and ordinary rotation blending.")
    curves.extend(spotlight)
    if sum(len(curve["keys"]) for curve in curves) > 100_000:
        raise ValueError("The native stage exceeds the transform key limit.")
    return curves
