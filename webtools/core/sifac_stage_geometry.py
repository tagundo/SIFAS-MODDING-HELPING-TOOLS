"""Encode a parsed stage scene as a self-contained, in-memory GLB preview.

The parser's DRAW vertices and normals are already in world space at bind time.
Its NODE matrices use row vectors, while glTF uses column vectors. Keep the
parser's Y-up basis and published triangle winding, and apply the bind only
when converting those vertices back into the owning joint's local space.
"""

from collections import deque
from io import BytesIO
import math

import numpy as np
from PIL import Image

from .model_rig import _quat
from .model_viewer import _Glb


_MAX_NODES = 4096
_MAX_VERTICES = 1_000_000
_MAX_CLIP_SECONDS = 3600


def _name(value):
    return value[:160] if isinstance(value, str) else ""


def _matrix(source):
    value = np.asarray(source.m, dtype=float).T
    if (value.shape != (4, 4) or not np.isfinite(value).all()
            or not np.allclose(value[3], [0, 0, 0, 1], atol=1e-6, rtol=0)):
        raise ValueError("A stage joint has an invalid transform.")
    return value


def _trs(local):
    axes = local[:3, :3]
    scale = np.linalg.norm(axes, axis=0)
    present = scale > 1e-10
    orientation = np.divide(axes, scale, out=np.zeros_like(axes), where=present)
    if present.all():
        if np.linalg.det(orientation) < 0:
            orientation[:, 0] *= -1
            scale[0] *= -1
    else:
        # A hidden node may have a zero rest scale. Complete its rotation
        # using the remaining basis axes without inventing a nonzero scale.
        left, _, right = np.linalg.svd(orientation)
        if np.linalg.det(left @ right) < 0:
            left[:, -1] *= -1
        orientation = left @ right
    if (not np.allclose(orientation.T @ orientation, np.eye(3), atol=1e-4, rtol=0)
            or not np.allclose(orientation * scale, axes, atol=1e-5, rtol=1e-5)):
        raise ValueError("A stage joint has unsupported transform shear.")
    return {"translation": local[:3, 3].tolist(), "rotation": _quat(orientation, np), "scale": scale.tolist()}


def _skeleton(glb, bones):
    nodes, lookup, names = glb.doc["nodes"], {}, {}
    if len(bones) > _MAX_NODES:
        raise ValueError("The stage has too many joints.")
    local = []
    siblings, repeated = set(), set()
    for bone in bones:
        if bone.index in lookup or (bone.parent_index, bone.name) in siblings:
            raise ValueError("The stage has ambiguous joint identities.")
        siblings.add((bone.parent_index, bone.name))
        # Draws and parents bind by NODE index; a repeated decoded name (a
        # decoder-only '<name>_dup' copy) is not addressable by a source track.
        if bone.name in names:
            repeated.add(bone.name)
        lookup[bone.index] = names[bone.name] = len(nodes)
        transform = _matrix(bone.local_matrix)
        local.append(transform)
        nodes.append({"name": _name(bone.name), **_trs(transform)})

    roots = glb.doc["scenes"][0]["nodes"]
    for bone in bones:
        index = lookup[bone.index]
        if bone.parent_index == -1:
            roots.append(index)
        elif bone.parent_index not in lookup:
            raise ValueError("A stage joint references a missing parent.")
        else:
            nodes[lookup[bone.parent_index]].setdefault("children", []).append(index)

    world = {root: local[root] for root in roots}
    pending = deque(roots)
    while pending:
        parent = pending.popleft()
        for child in nodes[parent].get("children", ()):
            world[child] = world[parent] @ local[child]
            pending.append(child)
    if len(world) != len(bones):
        raise ValueError("The stage joint hierarchy has a cycle.")
    if len(roots) > 1:
        # glTF requires a common ancestor for the joints of any one skin.
        nodes.append({"children": roots[:]})
        roots[:] = [len(nodes) - 1]
    return lookup, {name: None if name in repeated else index for name, index in names.items()}, world


def _rows(values, length, width):
    rows = np.asarray([tuple(row) for row in values], dtype=float)
    if rows.shape != (length, width) or not np.isfinite(rows).all():
        raise ValueError("The stage contains invalid geometry or animation values.")
    return rows


def _normals(values, positions, faces):
    if not len(values):
        return None
    normals = _rows(values, len(positions), 3)
    zero = np.linalg.norm(normals, axis=1) < 1e-10
    if zero.any():
        weighted = np.cross(positions[faces[:, 1]] - positions[faces[:, 0]],
                            positions[faces[:, 2]] - positions[faces[:, 0]])
        fallback = np.zeros_like(normals)
        for axis in range(3):
            np.add.at(fallback, faces[:, axis], weighted)
        normals[zero] = fallback[zero]
        normals[np.linalg.norm(normals, axis=1) < 1e-10] = [0, 1, 0]
    return normals


def strongest_influences(merged, limit=4):
    """The ``limit`` largest ``{joint: weight}`` influences: larger weight first, then the lower joint key."""
    return sorted(merged.items(), key=lambda item: (-item[1], item[0]))[:limit]


def _weights(entries, nodes):
    merged = {}
    for source, amount in entries:
        if source not in nodes or not math.isfinite(amount) or amount < 0:
            raise ValueError("A stage vertex has an invalid joint weight.")
        if amount > 0:
            node = nodes[source]
            merged[node] = merged.get(node, 0) + amount
    influences = strongest_influences(merged)
    total = sum(weight for _, weight in influences)
    if not math.isfinite(total) or total <= 0:
        raise ValueError("A skinned stage vertex has no valid owner.")
    return [(node, weight / total) for node, weight in influences]


def _inverse(world):
    try:
        return np.linalg.inv(world)
    except np.linalg.LinAlgError as error:
        raise ValueError("A stage mesh uses a non-invertible bind transform.") from error


def _skin(glb, weights, world, skins):
    palette = tuple(sorted({node for row in weights for node, _ in row}))
    remap = {node: index for index, node in enumerate(palette)}
    if palette not in skins:
        # World-space bind vertices and an identity mesh node require the
        # inverse of each joint's world matrix. glTF stores it column-major.
        matrices = np.asarray([_inverse(world[node]).T.flatten() for node in palette])
        skins[palette] = len(glb.doc.setdefault("skins", []))
        glb.doc["skins"].append({"joints": list(palette),
                                 "inverseBindMatrices": glb.attribute(matrices, "MAT4", target=None)})
    joints = np.zeros((len(weights), 4), dtype=np.uint16)
    values = np.zeros((len(weights), 4), dtype=np.float32)
    for index, influences in enumerate(weights):
        for column, (node, weight) in enumerate(influences):
            joints[index, column] = remap[node]
            values[index, column] = weight
    return {"JOINTS_0": glb.attribute(joints, "VEC4", 5123), "WEIGHTS_0": glb.attribute(values, "VEC4")}, skins[palette]


def _geometry(glb, mesh, bones, world, skins):
    size = len(mesh.positions)
    positions = _rows(mesh.positions, size, 3)
    faces = np.asarray(mesh.triangles, dtype=np.int64)
    if faces.shape != (len(mesh.triangles), 3) or (faces < 0).any() or (faces >= size).any():
        raise ValueError("A stage triangle references an invalid vertex.")
    normals = _normals(mesh.normals, positions, faces)
    attributes, skin, parent = {}, None, None
    if bones and len(mesh.skin):
        if len(mesh.skin) != size:
            raise ValueError("The stage skin does not match its vertex count.")
        first = mesh.skin[0]
        if (len(first) == 1 and first[0][0] in bones
                and all(len(row) == 1 and row[0][0] == first[0][0] and math.isfinite(row[0][1]) and row[0][1] > 0
                        for row in mesh.skin)):
            parent = bones[first[0][0]]
            bind = world[parent]
            positions = (positions - bind[:3, 3]) @ _inverse(bind)[:3, :3].T
            if normals is not None:
                normals = normals @ bind[:3, :3]
        else:
            weights = [_weights(row, bones) for row in mesh.skin]
            attributes, skin = _skin(glb, weights, world, skins)

    attributes["POSITION"] = glb.attribute(positions, "VEC3", bounds=True)
    if normals is not None:
        attributes["NORMAL"] = glb.attribute(normals / np.linalg.norm(normals, axis=1)[:, None], "VEC3")
    if len(mesh.uvs):
        # Both the source UVs and glTF images use a top-left origin.
        attributes["TEXCOORD_0"] = glb.attribute(_rows(mesh.uvs, size, 2), "VEC2")
    if len(mesh.uvs2):
        attributes["TEXCOORD_1"] = glb.attribute(_rows(mesh.uvs2, size, 2), "VEC2")
    if len(mesh.colors):
        colors = _rows(mesh.colors, size, 4)
        if ((colors < 0) | (colors > 255)).any():
            raise ValueError("A stage vertex has an invalid color.")
        attributes["COLOR_0"] = glb.attribute(colors / 255, "VEC4")
    indices = glb.attribute(faces.reshape(-1), "SCALAR", 5123 if size <= 65536 else 5125)
    return {"attributes": attributes, "indices": indices}, skin, parent


def _material(glb, source, images, textures, has_uv):
    pbr = {"metallicFactor": 0, "roughnessFactor": .82}
    material = {"pbrMetallicRoughness": pbr}
    if source is None:
        return material
    material["name"] = _name(source.name)

    def texture(name):
        if not has_uv or not name or name not in images:
            return None, False
        if name not in textures:
            png = images[name]
            with Image.open(BytesIO(png), formats=["PNG"]) as decoded:
                if decoded.width * decoded.height > 16_777_216:
                    raise ValueError("A stage texture exceeds the preview size.")
                alpha = "A" in decoded.getbands() or "transparency" in decoded.info
                alpha = alpha and decoded.convert("RGBA").getchannel("A").getextrema()[0] < 255
            index = len(glb.doc["images"])
            textures[name] = index, alpha
            glb.doc["images"].append({"bufferView": glb.view(png), "mimeType": "image/png", "name": _name(name)})
            glb.doc["textures"].append({"source": index})
        return textures[name]

    diffuse, alpha = texture(source.diffuse_tex)
    if diffuse is None:
        color = [float(value) for value in source.ambient[:3]]
        if len(color) == 3 and all(math.isfinite(value) for value in color):
            pbr["baseColorFactor"] = [*(max(0., min(1., value)) for value in color), 1]
    else:
        pbr["baseColorTexture"] = {"index": diffuse}
        if alpha:
            material["alphaMode"] = "BLEND"
    normal, _ = texture(source.normal_tex)
    if normal is not None:
        material["normalTexture"] = {"index": normal}
    return material


def _animations(glb, clips, names):
    animations = []
    for clip in clips:
        fps = float(clip.fps)
        if not 0 < fps <= 1000:
            raise ValueError("A stage animation has an invalid frame rate.")

        tracks = {}
        last = max(0, clip.end_frame)
        for track in clip.tracks:
            if track.bone_name not in names:
                continue
            node = names[track.bone_name]
            if node is None:
                raise ValueError("A stage animation names a repeated stage joint.")
            for path in ("translation", "rotation", "scale"):
                for frame, value in getattr(track, path):
                    if not math.isfinite(frame) or frame < 0:
                        raise ValueError("A stage animation has an invalid frame.")
                    tracks.setdefault((node, path), {})[frame] = value
                    last = max(last, frame)
        if not tracks:
            continue
        if not 0 <= last / fps <= _MAX_CLIP_SECONDS or len(tracks) > _MAX_NODES:
            raise ValueError("A stage animation exceeds the preview limits.")

        outputs, channels, clocks = [], [], {}
        for (node, path), values in tracks.items():
            first = min(values)
            end = max(values)
            values.setdefault(0, values[first])
            values.setdefault(last, values[end])
            stamps = tuple(sorted(values))
            width = 4 if path == "rotation" else 3
            samples = _rows([values[frame] for frame in stamps], len(stamps), width)
            if path == "rotation":
                lengths = np.linalg.norm(samples, axis=1)
                if (lengths < 1e-10).any():
                    raise ValueError("A stage animation has an invalid rotation.")
                samples /= lengths[:, None]
                for index in range(1, len(samples)):
                    if np.dot(samples[index - 1], samples[index]) < 0:
                        samples[index] *= -1
            if stamps not in clocks:
                seconds = np.asarray(stamps, dtype=np.float32) / fps
                if (np.diff(seconds) <= 0).any():
                    raise ValueError("Stage key frames are too close together.")
                clocks[stamps] = glb.attribute(seconds.reshape(-1, 1), "SCALAR", bounds=True, target=None)
            channels.append({"sampler": len(outputs), "target": {"node": node, "path": path}})
            outputs.append({"input": clocks[stamps], "output": glb.attribute(samples, f"VEC{width}", target=None),
                            "interpolation": "LINEAR"})
        animations.append({"name": _name(clip.name), "samplers": outputs, "channels": channels})
    if animations:
        glb.doc["animations"] = animations


def build_preview(model, images, clips, *, stage_basis=False):
    """Return GLB bytes for a parsed stage and its clips. All media stays embedded."""
    meshes = [mesh for mesh in model.submeshes if len(mesh.positions) and len(mesh.triangles)]
    if not meshes:
        raise ValueError("The selected stage has no triangle geometry.")
    if (len(meshes) > _MAX_NODES or sum(len(mesh.positions) for mesh in meshes) > _MAX_VERTICES
            or len(clips) > 256):
        raise ValueError("The selected stage exceeds the preview size.")
    glb = _Glb()
    glb.doc["scenes"][0]["name"] = _name(model.name)
    bones, names, world = _skeleton(glb, model.bones)
    source_materials = {material.name: material for material in model.materials}
    indices, skins, textures = {}, {}, {}
    nodes = glb.doc["nodes"]
    for mesh in meshes:
        primitive, skin, parent = _geometry(glb, mesh, bones, world, skins)
        material_key = mesh.material_name, "TEXCOORD_0" in primitive["attributes"]
        if material_key not in indices:
            indices[material_key] = len(glb.doc["materials"])
            material, has_uv = material_key
            glb.doc["materials"].append(_material(glb, source_materials.get(material), images, textures, has_uv))
        primitive["material"] = indices[material_key]
        name = _name(mesh.name)
        node = {"name": name, "mesh": len(glb.doc["meshes"])}
        glb.doc["meshes"].append({"name": name, "primitives": [primitive]})
        if skin is not None:
            node.update(skin=skin, extras={"mvStageSkin": True})
        children = glb.doc["scenes"][0]["nodes"] if parent is None else nodes[parent].setdefault("children", [])
        children.append(len(nodes))
        nodes.append(node)
    _animations(glb, clips, names)
    if stage_basis:
        scene = glb.doc["scenes"][0]
        # Blade to Unity reflects Z; the Elichika viewer then reflects X.
        root = {"name": "Stage", "rotation": [0, 1, 0, 0], "children": scene["nodes"]}
        scene["nodes"] = [len(nodes)]
        nodes.append(root)
    return glb.finish()
