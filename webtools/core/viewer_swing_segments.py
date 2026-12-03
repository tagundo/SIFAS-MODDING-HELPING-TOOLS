"""Subdivide authored skirt/cape SwingBones without changing the rest pose."""
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

import numpy as np

from . import viewer_physics as physics


def _cloth(name):
    name = name.casefold()
    if "skirt" in name:
        return "skirt"
    if any(word in name for word in ("cape", "cloak", "mantle")):
        return "cape"
    return None


def _upper_links(records):
    by_id = {row["id"]: row for row in records}
    for row in records:
        sim = row.get("simulation", {})
        group = _cloth(row["name"])
        if not group or not row["enabled"] or not sim.get("manager") or "childOffset" not in sim:
            continue
        parent = by_id.get(sim.get("parent"), {})
        child_name = by_id.get(sim.get("child"), {}).get("name", "")
        if _cloth(parent.get("name", "")) == group or "_SwingSplit" in child_name:
            continue
        if sim.get("childOffset") and np.linalg.norm(sim["childOffset"]) > 1e-5:
            yield row, group


def choices(records, managers):
    groups = {}
    hips = {row["id"] for row in records if row["kind"] == "collider" and row["enabled"] and row["name"] == "Hips"}
    hip_managers = {row["id"] for row in managers if sum(p in hips for p in row.get("colliders") or []) == 1}
    for row, group in _upper_links(records):
        key = row["sourceIndex"], group
        choice = groups.setdefault(key, {"source": key[0], "group": group, "links": 0, "hip": group == "skirt"})
        choice["links"] += 1
        choice["hip"] &= row["simulation"]["manager"] in hip_managers
    return list(groups.values())


def validate(value):
    if (not isinstance(value, dict) or set(value) != {"source", "group", "segments", "radius", "hip"}
            or type(value["source"]) is not int or value["source"] < 0
            or value["group"] not in ("skirt", "cape")
            or type(value["segments"]) is not int or value["segments"] not in (2, 3)
            or type(value["radius"]) is not int or value["radius"] not in (50, 75, 100)
            or type(value["hip"]) is not bool or (value["hip"] and value["group"] != "skirt")):
        raise ValueError("Choose a valid skirt or cape subdivision.")
    return value


def _pid(pointer):
    if not isinstance(pointer, dict) or pointer.get("m_FileID", 0) != 0 or type(pointer.get("m_PathID")) is not int:
        raise ValueError("A swing link points outside its original costume.")
    return pointer["m_PathID"]


def _ptr(pid):
    return {"m_FileID": 0, "m_PathID": pid}


def _xyz(vector):
    return dict(zip("xyz", map(float, vector)))


@dataclass
class _Link:
    owner: int
    child: int
    delta: np.ndarray
    bodies: list
    transforms: list
    components: list
    names: list


def _skin_weights(weights, indices, points, bindings, packed):
    """Spend available slots on garment weights only; preserve other influences."""
    affected = np.any((weights > 0) & np.isin(indices, list(bindings)), axis=1)
    for vertex in np.flatnonzero(affected):
        slots = [k for k, (joint, weight) in enumerate(zip(indices[vertex], weights[vertex]))
                 if weight == 0 or int(joint) in bindings]
        shares = defaultdict(float)
        for k in slots:
            weight, joint = weights[vertex, k], int(indices[vertex, k])
            if weight <= 0:
                continue
            chain, projection, delta = bindings[joint]
            coordinate = np.clip((projection @ points[vertex])[:3] @ delta / (delta @ delta), 0, 1) * len(chain)
            a = min(int(coordinate), len(chain) - 1)
            b = min(a + 1, len(chain) - 1)
            mix = min(coordinate - a, 1)
            shares[chain[a]] += weight * (1 - mix)
            shares[chain[b]] += weight * mix
        kept = sorted(((joint, weight) for joint, weight in shares.items() if weight > 0),
                      key=lambda row: (-row[1], row[0]))[:len(slots)]
        total = float(sum(weights[vertex, k] for k in slots))
        values = np.array([weight for _, weight in kept])
        values *= total / values.sum()
        if packed:
            steps = values * 255
            integers = np.floor(steps).astype(int)
            remainder = round(total * 255) - int(integers.sum())
            integers[np.argsort(-(steps - integers), kind="stable")[:remainder]] += 1
            values = integers / 255
        for k, (joint, weight) in zip(slots, [(joint, value) for (joint, _), value in zip(kept, values)] +
                                      [(0, 0.)] * (len(slots) - len(kept))):
            indices[vertex, k], weights[vertex, k] = joint, weight
    return int(affected.sum())


def _bone_hash(path, original, reference, hash_of):
    # Some exported meshes hash the path relative to their skeleton root.
    old_parts, new_parts = original.split("/"), path.split("/")
    new_offset = 0
    for offset, name in enumerate(old_parts):
        try:
            new_offset = new_parts.index(name, new_offset)
        except ValueError:
            break
        if hash_of("/".join(old_parts[offset:])) == reference:
            return hash_of("/".join(new_parts[new_offset:]))
        new_offset += 1
    return hash_of(path)


def _refine_skin(file, links, transform_rows, names):
    import costume_part_transplant as part

    def path(pid, refined):
        chain, seen = [], set()
        while pid in names:
            if pid in seen:
                raise ValueError("The costume's swing hierarchy is circular.")
            seen.add(pid)
            chain.append(names[pid])
            if refined and pid in child_parents:
                chain.extend(reversed(child_parents[pid]))
            pid = _pid(transform_rows[pid]["m_Father"])
        return "/".join(reversed(chain))

    by_owner = {link.owner: link for link in links.values()}
    child_parents = {link.child: link.names for link in links.values()}
    palettes = defaultdict(list)
    for obj in file.objects.values():
        if obj.type.name == "SkinnedMeshRenderer":
            tree = obj.read_typetree()
            if tree.get("m_Bones") and tree.get("m_Mesh", {}).get("m_FileID", 0) == 0:
                palettes[tree["m_Mesh"]["m_PathID"]].append((obj, tree))
    count = 0
    # Compute all skinning edits before publishing any new Transform.
    staged = []
    for mesh_id, renderers in palettes.items():
        bone_lists = [[_pid(pointer) for pointer in tree["m_Bones"]] for _, tree in renderers]
        palette = bone_lists[0]
        affected_paths = {pid for bones in bone_lists for pid in bones if path(pid, False) != path(pid, True)}
        if not any(set(bones) & (by_owner.keys() | affected_paths) for bones in bone_lists):
            continue
        if any(bones != palette for bones in bone_lists):
            raise ValueError("One mesh is shared by renderers with different bone lists.")
        mesh = file.objects[mesh_id]
        tree = mesh.read_typetree()
        binds = tree["m_BindPose"]
        hashes = tree.get("m_BoneNameHashes", [])
        if len(binds) != len(palette) or (hashes and len(hashes) != len(palette)):
            raise ValueError("The costume's skinning palette and bind poses do not match.")
        new_hashes = list(hashes)
        for ordinal, pid in enumerate(palette):
            if hashes and pid in affected_paths:
                new_hashes[ordinal] = _bone_hash(path(pid, True), path(pid, False), hashes[ordinal], part._bone_name_hash)
        root_hash = tree.get("m_RootBoneNameHash")
        root = renderers[0][1].get("m_RootBone")
        if root_hash and root and not root["m_FileID"] and all(row.get("m_RootBone") == root for _, row in renderers):
            root_id = root["m_PathID"]
            before, after = path(root_id, False), path(root_id, True)
            if before != after:
                tree["m_RootBoneNameHash"] = _bone_hash(after, before, root_hash, part._bone_name_hash)
        if not set(palette) & by_owner.keys():
            if hashes:
                tree["m_BoneNameHashes"] = new_hashes
                staged.append((mesh, tree, renderers, palette))
            continue
        if tree.get("m_MeshCompression") or tree.get("m_StreamData", {}).get("size"):
            raise ValueError("This costume uses a compressed or streamed skinned mesh.")
        vc, channels, strides, starts, _ = part.stream_layout(tree)
        raw = np.frombuffer(bytearray(tree["m_VertexData"]["m_DataSize"]), np.uint8)
        weights, indices = part.get_skin(raw, tree, channels, strides, starts, vc)
        positions = part.read_attr(raw, part.ATTR_POS, channels, strides, starts, vc)
        if weights is None or positions is None or weights.shape != (vc, 4) or indices.shape != (vc, 4):
            raise ValueError("The costume needs four-weight Unity skinning for subdivision.")
        if not np.isfinite(weights).all() or not np.isfinite(positions).all() or np.any(weights < 0):
            raise ValueError("The costume has invalid skinned vertex data.")
        if np.any((weights > 0) & ((indices < 0) | (indices >= len(palette)))):
            raise ValueError("A skinned vertex refers to a missing bone.")

        changed_palette, targets = list(palette), {}
        for ordinal, pid in enumerate(palette):
            link = by_owner.get(pid)
            if link is None or not np.any((weights > 0) & (indices == ordinal)):
                continue
            old_bind = part.mat_from(binds[ordinal])
            chain = [ordinal]
            for j, (tf, name) in enumerate(zip(link.transforms, link.names), 1):
                t = np.eye(4)
                t[:3, 3] = -link.delta * j / (len(link.transforms) + 1)
                binds.append(part._mat_dict(t @ old_bind))
                chain.append(len(changed_palette))
                changed_palette.append(tf)
                if hashes:
                    base = path(pid, False)
                    new_path = path(pid, True) + "/" + "/".join(link.names[:j])
                    new_hashes.append(_bone_hash(new_path, base, hashes[ordinal], part._bone_name_hash))
            targets[ordinal] = (chain, old_bind, link.delta)
        if len(changed_palette) > part.COMBINE_BONE_MAX:
            raise ValueError("The refined mesh would exceed the game's 256-bone limit.")
        if hashes:
            tree["m_BoneNameHashes"] = new_hashes
        if targets:
            points = np.column_stack((positions, np.ones(vc)))
            uses_channels = len(channels) > part.ATTR_BLENDINDICES and channels[part.ATTR_BLENDINDICES]["dimension"] > 0
            packed = uses_channels and channels[part.ATTR_BLENDWEIGHT]["format"] == 2
            count += _skin_weights(weights, indices, points, targets, packed)
            if uses_channels:
                part.write_attr(raw, weights, part.ATTR_BLENDWEIGHT, channels, strides, starts, vc)
                part.write_attr(raw, indices, part.ATTR_BLENDINDICES, channels, strides, starts, vc)
                tree["m_VertexData"]["m_DataSize"] = raw.tobytes()
            else:
                for vertex, row in enumerate(tree["m_Skin"]):
                    for k in range(4):
                        row[f"weight[{k}]"] = float(weights[vertex, k])
                        row[f"boneIndex[{k}]"] = int(indices[vertex, k])
        staged.append((mesh, tree, renderers, changed_palette))
    if not count:
        raise ValueError("No skinned cloth vertices use these swing joints.")
    for mesh, tree, renderers, palette in staged:
        mesh.save_typetree(tree)
        for obj, render_tree in renderers:
            if len(render_tree["m_Bones"]) != len(palette):
                render_tree["m_Bones"] = [_ptr(pid) for pid in palette]
                obj.save_typetree(render_tree)
    return count


def _refine_manager(info, ident, rows, settings):
    import costume_part_transplant as part

    _, serial, manager_id = map(int, ident.split(":"))
    manager = info["objects"][serial, manager_id]
    file = manager.assets_file
    manager_tree = manager.read_typetree()
    groups = {key: [_pid(p) for p in physics._field(manager_tree, key) or []] for key in ("bones", "lodBones")}
    ordered = groups["bones"] + groups["lodBones"]
    if len(ordered) != len(set(ordered)):
        raise ValueError("The same swing component occurs twice in its manager.")
    names = {key[1]: value for key, value in info["names"].items() if key[0] == serial}
    transforms = {key[1]: value for key, value in info["transforms"].items() if key[0] == serial}
    go_lookup = {_pid(tree["m_GameObject"]): pid for pid, tree in transforms.items()}
    used = set(file.objects)
    pieces = settings["segments"]
    ids = iter(part._rand_pids((pieces - 1) * 3 * len(rows), used))
    links = {}
    for row in rows:
        owner = int(row["transformId"])
        comp = int(row["componentId"])
        tree = file.objects[comp].read_typetree()
        child = _pid(physics._field(tree, "child"))
        if _pid(transforms[child]["m_Father"]) != owner or sum(_pid(p) == child for p in transforms[owner]["m_Children"]) != 1:
            raise ValueError("The selected swing endpoint is not a direct child.")
        delta = np.asarray(physics._vector(transforms[child]["m_LocalPosition"]), dtype=float)
        new_names = [f"{names[owner]}_SwingSplit{step}" for step in range(1, pieces)]
        links[comp] = _Link(owner, child, delta,
                            [next(ids) for _ in new_names], [next(ids) for _ in new_names],
                            [next(ids) for _ in new_names], new_names)
    if len(ordered) + sum(len(link.components) for link in links.values()) > physics.MAX_COMPONENTS:
        raise ValueError("Too many swing components would be added.")
    vertices = _refine_skin(file, links, transforms, names)

    colliders = [_pid(p) for p in physics._field(manager_tree, "colliders") or []]
    hip = None
    if settings["hip"]:
        candidates = []
        for index, collider in enumerate(colliders):
            if not collider:
                continue
            collider_tree = file.objects[collider].read_typetree()
            owner_go = _pid(physics._field(collider_tree, "m_GameObject"))
            if physics._field(collider_tree, "m_Enabled") and names.get(go_lookup.get(owner_go)) == "Hips":
                candidates.append((index, collider))
        if len(candidates) != 1 or candidates[0][0] >= 32:
            raise ValueError("This skirt has no usable Hips collider in its swing manager.")
        hip = candidates[0]

    new_order = []
    for key, components in groups.items():
        expanded = [value for pid in components for value in ([pid] + links[pid].components if pid in links else [pid])]
        if physics._field(manager_tree, key) is not None:
            physics._set(manager_tree, key, [_ptr(pid) for pid in expanded])
        new_order.extend(expanded)
    index_of = {pid: index for index, pid in enumerate(new_order)}

    def old_target(tree, field):
        value = physics._field(tree, field)
        if type(value) is not int or not -1 <= value < len(ordered):
            raise ValueError("The original swing indices are unsupported.")
        return ordered[value] if value >= 0 else None

    for comp in ordered:
        obj = file.objects[comp]
        original = obj.read_typetree()
        parent, child, sibling = (old_target(original, field) for field in ("parentIndex", "childIndex", "siblingIndex"))
        if parent in links:
            parent = links[parent].components[-1]
        if comp not in links:
            tree = deepcopy(original)
            for field, value in (("parentIndex", parent), ("childIndex", child)):
                physics._set(tree, field, index_of.get(value, -1))
            if sibling in links:
                sibling = links[sibling].components[-1]
                if physics._field(tree, "sibling") is not None:
                    physics._set(tree, "sibling", _ptr(sibling))
            physics._set(tree, "siblingIndex", index_of.get(sibling, -1))
            if original != tree:
                obj.save_typetree(tree)
            continue
        link = links[comp]
        source_tf = transforms[link.owner]
        source_go = file.objects[_pid(source_tf["m_GameObject"])]
        chain = [comp] + link.components
        tf_chain = [link.owner] + link.transforms + [link.child]
        segment_position = _xyz(link.delta / pieces)
        updated_parent = deepcopy(source_tf)
        updated_parent["m_Children"] = [_ptr(link.transforms[0]) if _pid(p) == link.child else p for p in source_tf["m_Children"]]
        file.objects[link.owner].save_typetree(updated_parent)
        endpoint = deepcopy(transforms[link.child])
        endpoint.update(m_Father=_ptr(link.transforms[-1]), m_LocalPosition=segment_position)
        file.objects[link.child].save_typetree(endpoint)

        for level, pid in enumerate(chain):
            tree = deepcopy(original)
            last = level == pieces - 1
            physics._set(tree, "parentIndex", index_of.get(parent if level == 0 else chain[level - 1], -1))
            physics._set(tree, "childIndex", index_of.get(child if last else chain[level + 1], -1))
            physics._set(tree, "child", _ptr(tf_chain[level + 1]))
            neighbour = links.get(sibling)
            same_row = ([sibling] + neighbour.components)[level] if neighbour else sibling if last else None
            physics._set(tree, "siblingIndex", index_of.get(same_row, -1))
            if physics._field(tree, "sibling") is not None:
                physics._set(tree, "sibling", _ptr(same_row or 0))
            physics._set(tree, "stiffnessForce", physics._field(original, "stiffnessForce") / pieces)
            force = physics._vector(physics._field(original, "externalForce"))
            if force is not None:
                physics._set(tree, "externalForce", _xyz(np.array(force) / pieces))
            for field in ("lowRotationLimit", "highRotationLimit"):
                physics._set(tree, field, _xyz(np.array(physics._vector(physics._field(original, field))) / pieces))
            if not last:
                physics._set(tree, "radius", physics._field(original, "radius") * settings["radius"] / 100)
            if hip and not last:
                slot, collider = hip
                references = physics._field(tree, "colliders")
                collider_ids = physics._field(tree, "colliderIds")
                bits = physics._field(tree, "colliderBits")
                if not isinstance(references, list) or not isinstance(collider_ids, list) or type(bits) is not int:
                    raise ValueError("This skirt does not expose all three collider references.")
                if collider not in [_pid(p) for p in references]:
                    physics._set(tree, "colliders", references + [_ptr(collider)])
                if part.SWING_COLLIDER_ID["Hips"] not in collider_ids:
                    physics._set(tree, "colliderIds", collider_ids + [part.SWING_COLLIDER_ID["Hips"]])
                new_bits = bits | (1 << slot)
                if new_bits >= 1 << 31:
                    new_bits -= 1 << 32
                physics._set(tree, "colliderBits", new_bits)
            if level == 0:
                obj.save_typetree(tree)
                continue
            go, transform, name = link.bodies[level - 1], link.transforms[level - 1], link.names[level - 1]
            go_tree = source_go.read_typetree()
            go_tree.update(m_Name=name, m_Component=[{"component": _ptr(transform)}, {"component": _ptr(pid)}])
            part._make_object(file, source_go, go, go_tree)
            tf = deepcopy(source_tf)
            tf.update(m_GameObject=_ptr(go), m_Father=_ptr(tf_chain[level - 1]), m_Children=[_ptr(tf_chain[level + 1])],
                      m_LocalPosition=segment_position, m_LocalScale={"x": 1., "y": 1., "z": 1.},
                      m_LocalRotation={"x": 0., "y": 0., "z": 0., "w": 1.})
            if "m_LocalEulerAnglesHint" in tf:
                tf["m_LocalEulerAnglesHint"] = _xyz((0, 0, 0))
            part._make_object(file, file.objects[link.owner], transform, tf)
            physics._set(tree, "m_GameObject", _ptr(go))
            if physics._field(tree, "skirtSafeEnable") is not None:
                physics._set(tree, "skirtSafeEnable", False)
            part._make_object(file, obj, pid, tree)
    manager.save_typetree(manager_tree)
    return links, vertices


def refine(raw, settings):
    from .model_edits import _inspect

    validate(settings)
    info = _inspect(raw, saved_scaling=False)
    records = physics.inspect_info(info, settings["source"], [])
    managers = defaultdict(list)
    for row, group in _upper_links(records):
        if group == settings["group"]:
            managers[row["simulation"]["manager"]].append(row)
    if not managers:
        raise ValueError("No original upper skirt or cape swing links are available to split.")
    links, vertices = {}, 0
    for ident, rows in managers.items():
        plans, changed = _refine_manager(info, ident, rows, settings)
        links[ident] = plans
        vertices += changed
        # The next manager must read the preceding manager's mesh/palette changes.
        blob = info["env"].file.save(packer="original")
        info = _inspect(blob, saved_scaling=False)
    after = physics.inspect_info(info, settings["source"], [])
    count = sum(map(len, links.values()))
    added = count * (settings["segments"] - 1)
    if sum(record["kind"] == "bone" for record in after) != sum(record["kind"] == "bone" for record in records) + added:
        raise ValueError("The refined swing chain failed reload validation.")
    by_id = {row["id"]: row for row in after}
    for manager, plans in links.items():
        prefix = manager.rsplit(":", 1)[0]
        for root, link in plans.items():
            for parent, child in zip([root] + link.components, link.components):
                parent_sim = by_id[f"{prefix}:{parent}"]["simulation"]
                child_sim = by_id[f"{prefix}:{child}"]["simulation"]
                if parent_sim.get("child") != f"{prefix}:{child}" or child_sim.get("parent") != f"{prefix}:{parent}":
                    raise ValueError("The refined swing chain failed reload validation.")
    return blob, {"swingLinks": count, "addedBones": added, "weightedVertices": vertices}
