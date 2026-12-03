"""Keep a written body graft within the native combiner's bone hierarchy.

A renderer outside ``BodyPartManager.headAll`` must not skin to bones at or
below it. Move newly added weights on those bones to ``BodyPartManager.head``
with bind poses that preserve the rest-pose skin matrix.
"""
import zlib

import numpy as np

_TOLERANCE = 1e-4


def _load(path):
    import UnityPy
    env = UnityPy.load(str(path))
    return env, {obj.path_id: obj for obj in env.objects}


def _save(env, path):
    env.file.mark_changed()
    with open(path, "wb") as stream:
        stream.write(env.file.save(packer="original"))


def _scripts(objs):
    return {pid: obj.read_typetree().get("m_ClassName") for pid, obj in objs.items() if obj.type.name == "MonoScript"}


def _behaviours(objs, scripts, class_name):
    for obj in objs.values():
        if obj.type.name != "MonoBehaviour":
            continue
        tree = obj.read_typetree()
        if scripts.get(tree.get("m_Script", {}).get("m_PathID")) == class_name:
            yield obj, tree


def _transform_of(objs, game_object):
    tree = objs[game_object].read_typetree() if game_object in objs else {}
    for row in tree.get("m_Component", []):
        pid = row["component"]["m_PathID"]
        if pid in objs and objs[pid].type.name == "Transform":
            return pid
    return None


def head_bone_paths(objs):
    """Transform IDs mapped to paths relative to the game's managed Head_All."""
    scripts = _scripts(objs)
    roots = {
        _transform_of(objs, tree.get("headAll", {}).get("m_PathID"))
        for _, tree in _behaviours(objs, scripts, "BodyPartManager")
    } - {None}
    if not roots:
        return {}
    if len(roots) != 1:
        raise ValueError("The costume has multiple managed head rigs. Choose a single costume bundle.")
    root = roots.pop()
    paths, ids = {root: ()}, {(): root}
    pending = [root]
    while pending:
        parent = pending.pop()
        tree = objs[parent].read_typetree()
        for pointer in tree.get("m_Children", []):
            child = pointer.get("m_PathID")
            if pointer.get("m_FileID", 0) or child not in objs or objs[child].type.name != "Transform":
                continue
            child_tree = objs[child].read_typetree()
            game_object = objs[child_tree["m_GameObject"]["m_PathID"]]
            path = paths[parent] + (game_object.read_typetree()["m_Name"],)
            if child in paths or path in ids:
                raise ValueError(f"The managed head rig contains an ambiguous bone path: {'/'.join(path)}")
            paths[child] = path
            ids[path] = child
            pending.append(child)
    return paths


def head_game_object_paths(objs, paths):
    return {objs[pid].read_typetree()["m_GameObject"]["m_PathID"]: path
            for pid, path in (paths or {}).items()}


def _quaternion(q):
    x, y, z, w = q["x"], q["y"], q["z"], q["w"]
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def _rest_world(transforms, pid):
    matrix = np.eye(4)
    while pid:
        tree = transforms[pid]
        local = np.eye(4)
        scale = tree["m_LocalScale"]
        local[:3, :3] = _quaternion(tree["m_LocalRotation"]) @ np.diag([scale["x"], scale["y"], scale["z"]])
        local[:3, 3] = [tree["m_LocalPosition"][axis] for axis in "xyz"]
        matrix = local @ matrix
        pid = tree["m_Father"]["m_PathID"]
    return matrix


def _ancestors(transforms, pid):
    seen = []
    while pid and pid in transforms and len(seen) < 1000:
        seen.append(pid)
        pid = transforms[pid]["m_Father"]["m_PathID"]
    return seen


def _bindpose(row):
    return np.array([[row[f"e{r}{c}"] for c in range(4)] for r in range(4)], float)


def _bindpose_row(matrix):
    return {f"e{r}{c}": float(matrix[r, c]) for r in range(4) for c in range(4)}


def _path(objs, transforms, pid):
    names = [objs[transforms[p]["m_GameObject"]["m_PathID"]].read_typetree()["m_Name"]
             for p in reversed(_ancestors(transforms, pid))]
    return "/".join(names)


def rebind_head_bones(path, renderer_id, original_bone_count, log=print):
    """Apply rule 1 to one written renderer. Returns the number of vertices moved."""
    import costume_part_transplant as cpt
    env, objs = _load(path)
    scripts = _scripts(objs)
    manager = next((tree for _, tree in _behaviours(objs, scripts, "BodyPartManager")), None)
    renderer = objs.get(int(renderer_id))
    if manager is None or renderer is None:
        return 0
    transforms = {pid: obj.read_typetree() for pid, obj in objs.items() if obj.type.name == "Transform"}
    head_all = _transform_of(objs, manager.get("headAll", {}).get("m_PathID"))
    head = _transform_of(objs, manager.get("head", {}).get("m_PathID"))
    renderer_tree = renderer.read_typetree()
    own = _transform_of(objs, renderer_tree["m_GameObject"]["m_PathID"])
    if head_all is None or head is None or head_all in _ancestors(transforms, own):
        return 0
    bones = [row["m_PathID"] for row in renderer_tree["m_Bones"]]
    face_side = [i for i in range(int(original_bone_count), len(bones)) if head_all in _ancestors(transforms, bones[i])]
    if not face_side:
        return 0
    mesh_id = renderer_tree["m_Mesh"]["m_PathID"]
    sharing = [obj for obj in objs.values() if obj.type.name == "SkinnedMeshRenderer" and obj.path_id != renderer.path_id
               and obj.read_typetree()["m_Mesh"]["m_PathID"] == mesh_id]
    if sharing:
        raise ValueError("The receiving mesh is shared by another renderer; its face-side bones cannot be rebound.")
    mesh = objs[mesh_id]
    tree = mesh.read_typetree()
    poses = [_bindpose(row) for row in tree["m_BindPose"]]
    hashes = list(tree.get("m_BoneNameHashes") or [])
    worlds = {pid: _rest_world(transforms, pid) for pid in set(bones) | {head}}
    target = {}
    for i in face_side:
        skin = worlds[bones[i]] @ poses[i]
        match = next((j for j, bone in enumerate(bones) if bone == head and j not in face_side
                      and np.allclose(worlds[head] @ poses[j], skin, atol=_TOLERANCE)), None)
        if match is None:
            bones.append(head)
            poses.append(np.linalg.inv(worlds[head]) @ skin)
            if hashes:
                hashes.append(zlib.crc32(_path(objs, transforms, head).encode("utf-8")) & 0xFFFFFFFF)
            match = len(bones) - 1
        target[i] = match
    keep = [j for j in range(len(bones)) if j not in target]
    order = {old: new for new, old in enumerate(keep)}
    remap = np.array([order[target.get(j, j)] for j in range(len(bones))], np.int64)

    count, channels, strides, starts, _ = cpt.stream_layout(tree)
    data = bytearray(tree["m_VertexData"]["m_DataSize"])
    u8 = np.frombuffer(data, np.uint8)
    weights = cpt.read_attr(u8, cpt.ATTR_BLENDWEIGHT, channels, strides, starts, count)
    indices = cpt.read_attr(u8, cpt.ATTR_BLENDINDICES, channels, strides, starts, count)
    if weights is None or indices is None:
        raise ValueError("The receiving mesh has no skin weights to rebind.")
    moved = int(((weights > 0) & np.isin(indices, list(target))).any(1).sum())
    indices = remap[np.clip(indices, 0, len(remap) - 1)]
    slots = indices.shape[1]
    for v in np.where([len(set(row[w > 0])) < (w > 0).sum() for row, w in zip(indices, weights)])[0]:
        totals = {}
        for bone, weight in zip(indices[v], weights[v]):
            if weight > 0:
                totals[int(bone)] = totals.get(int(bone), 0.) + float(weight)
        rows = sorted(totals.items(), key=lambda item: -item[1]) + [(0, 0.)] * slots
        indices[v], weights[v] = [b for b, _ in rows[:slots]], [w for _, w in rows[:slots]]
    indices[weights <= 0] = 0
    cpt.write_attr(u8, weights, cpt.ATTR_BLENDWEIGHT, channels, strides, starts, count)
    cpt.write_attr(u8, indices, cpt.ATTR_BLENDINDICES, channels, strides, starts, count)
    tree["m_VertexData"]["m_DataSize"] = bytes(data)
    tree["m_BindPose"] = [_bindpose_row(poses[j]) for j in keep]
    if hashes:
        tree["m_BoneNameHashes"] = [hashes[j] for j in keep]
    mesh.save_typetree(tree)
    renderer_tree["m_Bones"] = [{"m_FileID": 0, "m_PathID": bones[j]} for j in keep]
    if renderer_tree.get("m_RootBone", {}).get("m_PathID") in {bones[i] for i in target}:
        renderer_tree["m_RootBone"] = {"m_FileID": 0, "m_PathID": head}
    renderer.save_typetree(renderer_tree)
    _save(env, path)
    def name(pid):
        return objs[transforms[pid]["m_GameObject"]["m_PathID"]].read_typetree()["m_Name"]

    log(f"[game] the body renderer cannot use face-side bones; bound {moved} vertices from "
        f"{', '.join(name(bones[i]) for i in target)} to Head")
    chains = [_ancestors(transforms, bones[i]) for i in target]
    if any(name(p).endswith("_Dyna") for chain in chains for p in chain[:chain.index(head_all)]):
        log("[warn] those vertices followed swinging hair bones; on the body they follow the head without swinging")
    return moved
