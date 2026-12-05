"""Read original SIFAC accessories as native model data and source dynamics metadata."""

from hashlib import sha256
import math
from struct import Struct

import numpy as np

from . import sifac_native_stage as stage, sifac_prop_source, sifac_stage_lighting


_MAX_DYNAMICS_BYTES = 1024 * 1024
_MAX_DYNAMICS_ITEMS = 512
_DIRECT = {0, 5, 8, 10}
_GROUPED = {1, 2, 3, 4, 9, 12, 0x101}
_U32 = Struct("<I")
_U64 = Struct("<Q")
_F32 = Struct("<f")
_BMD_TABLES = Struct("<4s4xHh12xI12x4h3I")
_BMD_MATERIAL = Struct("<4xI28xHB57x")
_BMD_SHADER = Struct("<4xI40x")


def _value(layout, raw, offset):
    if not 0 <= offset <= len(raw) - layout.size:
        raise ValueError("A SIFAC accessory dynamics record is truncated.")
    return layout.unpack_from(raw, offset)[0]


def _count(raw, offset):
    count = _value(_U32, raw, offset)
    if count > _MAX_DYNAMICS_ITEMS:
        raise ValueError("The SIFAC accessory dynamics exceed the metadata limit.")
    return count


def _name(raw, starts, ends, offset):
    limit = min(sifac_stage_lighting._data_end(starts, ends, offset), offset + 160)
    end = raw.find(b"\0", offset, limit)
    if end <= offset:
        raise ValueError("A SIFAC accessory dynamics name is invalid.")
    return raw[offset:end].decode("utf-8")


def _table(starts, ends, offset, count, stride):
    if offset + count * stride > sifac_stage_lighting._data_end(starts, ends, offset):
        raise ValueError("A SIFAC accessory dynamics table crosses its source block.")


def _spring_profile(raw, levels):
    # The source merges specific fields through unit, chain and point records.
    # Negative velocity/rest coefficients and ±90° limit sentinels inherit.
    def nested(offset, inherit):
        value = _value(_F32, raw, levels[0] + offset)
        for address in levels[1:]:
            override = _value(_F32, raw, address + offset)
            if not math.isfinite(override):
                raise ValueError("A source accessory spring override is not finite.")
            if inherit(override):
                value = override
        if not math.isfinite(value):
            raise ValueError("A source accessory spring coefficient is not finite.")
        return value

    return {
        "velocityRetention": nested(0x04, lambda value: value >= 0),
        "restPull": nested(0x0C, lambda value: value >= 0),
        "minDegrees": [nested(offset, lambda value: value > -90) for offset in (0x40, 0x44, 0x48)],
        "maxDegrees": [nested(offset, lambda value: value < 90) for offset in (0x4C, 0x50, 0x54)],
    }


def dynamics_metadata(raw, *, spring_profile=False):
    """Return source chain topology and optionally verified spring controls."""
    if not isinstance(raw, bytes) or len(raw) > _MAX_DYNAMICS_BYTES:
        raise ValueError("The SIFAC accessory dynamics source exceeds the metadata limit.")
    symbols, starts, ends = sifac_stage_lighting._read_directory(raw)
    named = [(_name(raw, starts, ends, name), offset, size) for offset, name, _, size in symbols]
    entries = {offset: size for _, offset, size in named}
    roots = [offset for name, offset, size in named if name == "s_dynamics_data" and size >= 12]
    if len(roots) != 1:
        raise ValueError("The SIFAC accessory has no unique dynamics table.")
    root = roots[0]
    _table(starts, ends, root, 1, 12)
    units = _value(_U64, raw, root)
    unit_count = _count(raw, root + 8)
    if unit_count == 0:
        return []
    _table(starts, ends, units, unit_count, 8)
    groups, point_count = [], 0
    for index in range(unit_count):
        at = _value(_U64, raw, units + index * 8)
        size = entries.get(at, 0)
        _table(starts, ends, at, 1, max(16, size))
        unit = _value(_U32, raw, at)
        kind, flags = unit & 0xFFFFFF, unit >> 24
        name = _name(raw, starts, ends, _value(_U64, raw, at + 8))
        descriptors, chains, profiles = [], [], []
        if size >= 0x120 and kind in (_DIRECT | _GROUPED):
            data, count = _value(_U64, raw, at + 16), _count(raw, at + 24)
            if count and kind in _GROUPED:
                _table(starts, ends, data, count, 0x110)
                descriptors = [(_value(_U64, raw, descriptor), _count(raw, descriptor + 8), descriptor + 0x0C)
                               for descriptor in range(data, data + count * 0x110, 0x110)]
            elif count:
                descriptors = [(data, count, None)]
        for points, count, parameters in descriptors:
            point_count += count
            if point_count > _MAX_DYNAMICS_ITEMS:
                raise ValueError("The SIFAC accessory dynamics exceed the metadata limit.")
            _table(starts, ends, points, count, 0x108)
            offsets = range(points, points + count * 0x108, 0x108)
            chains.append([_name(raw, starts, ends, _value(_U64, raw, point)) for point in offsets])
            if spring_profile and kind in (0, 1):
                inherited = (at + 0x1C,) if parameters is None else (at + 0x1C, parameters)
                profiles.append([_spring_profile(raw, (*inherited, point + 8)) for point in offsets])
        group = {"name": name, "type": kind, "flags": flags, "chains": chains}
        if spring_profile and kind in (0, 1):
            group["springProfile"] = profiles
        groups.append(group)
    return groups


def _fur_materials(raw):
    """Read the original BMD pass selectors for the shell vertex declarations."""
    if raw[:8] != b"mad\x00200\x00":
        return {}
    if len(raw) < _BMD_TABLES.size:
        raise ValueError("A SIFAC accessory material table is truncated.")
    _, _, materials, material_at, _, shaders, _, _, _, shader_at, _ = _BMD_TABLES.unpack_from(raw)
    if (not 0 <= materials <= 1024 or not 0 <= shaders <= 2048
            or material_at + materials * _BMD_MATERIAL.size > len(raw)
            or shader_at + shaders * _BMD_SHADER.size > len(raw)):
        raise ValueError("A SIFAC accessory has invalid material pass bindings.")

    def label(offset):
        end = raw.find(b"\0", offset, min(len(raw), offset + 161))
        if end <= offset:
            raise ValueError("A SIFAC accessory material pass has an invalid name.")
        return raw[offset:end].decode("utf-8")

    names = [label(_BMD_SHADER.unpack_from(raw, shader_at + index * _BMD_SHADER.size)[0]) for index in range(shaders)]
    result = {}
    for index in range(materials):
        name, first, count = _BMD_MATERIAL.unpack_from(raw, material_at + index * _BMD_MATERIAL.size)
        if count != 2:
            continue
        if first + 2 > len(names):
            raise ValueError("A SIFAC accessory material references a missing pass.")
        passes = names[first:first + 2]
        if passes[0] in ("fur_simple-0", "fur_simple-1"):
            key = label(name)
            if key in result:
                raise ValueError("A SIFAC fur material has ambiguous pass bindings.")
            result[key] = tuple(passes)
    return result


def _fur_channel(mesh):
    # The decoded 0x60-byte skinned float UV/tangent layout of this shader
    # adds one float TEXCOORD2 immediately after the authored binormal.
    if (mesh.stride, mesh.buff_flag, mesh.uv_flag, mesh.tb_flag) != (0x64, 1, 1, 0x25):
        raise ValueError("The SIFAC fur draw has an unsupported shell vertex layout.")
    if not 0 < mesh.vert_count <= stage._MAX_VERTICES or len(mesh.vert_buff) != mesh.vert_count * mesh.stride:
        raise ValueError("The SIFAC fur shell vertex channel is truncated.")
    values = np.ndarray((mesh.vert_count,), dtype="<f4", buffer=mesh.vert_buff, offset=0x60, strides=(mesh.stride,))
    if not np.isfinite(values).all() or ((values < 0) | (values > 1)).any():
        raise ValueError("The SIFAC fur shell vertex channel is invalid.")
    return np.column_stack((values, np.zeros_like(values))).tolist()


def _read_bind_pose(bmarc, raw, name):
    """Retain the exact source skin matrices and authored shell coordinates."""
    palettes, fur_materials, fur_shells = {}, {}, {}

    class Archive(bmarc._Arc):
        def _read_bmd(self, reader):
            fur_materials.update(_fur_materials(reader.data))
            super()._read_bmd(reader)

        def _build_submesh(self, mesh, node_index, material_index):
            draw = super()._build_submesh(mesh, node_index, material_index)
            if draw is not None and getattr(mesh, "buff_flag", 0) & 1:
                slot = mesh.bone_map_idx
                if not 0 <= slot < min(len(self.bone_maps), len(self.mtx_palettes)):
                    raise ValueError("A SIFAC accessory skinned draw has no authored MTXP palette.")
                bones, matrices = self.bone_maps[slot], self.mtx_palettes[slot]
                if not bones or len(bones) != len(matrices) or len(set(bones)) != len(bones):
                    raise ValueError("A SIFAC accessory has ambiguous authored bind matrices.")
                palettes[id(draw)] = dict(zip(bones, matrices))
            if draw is not None and draw.material_name in fur_materials:
                fur_shells[id(draw)] = _fur_channel(mesh)
            return draw

    result = bmarc.ParsedArchive(name=name)
    parser = Archive(name, result)
    parser.read(bmarc.BinaryReader(raw[8:]))
    if parser.has_model:
        result.model = parser.build_model()
    result.animations = parser.animations
    result.hand_bind_palettes = palettes
    result.hand_fur_shells = fur_shells
    result.hand_fur_materials = fur_materials
    return result


def _skin(mesh, node, indices, world, palette_matrices):
    if len(mesh.skin) != len(mesh.positions):
        raise ValueError("A native hand accessory's skin does not match its vertices.")
    palette, rows = set(), []
    for influences in mesh.skin:
        joined = {}
        for bone, weight in influences:
            if bone not in indices or not math.isfinite(weight) or weight < 0:
                raise ValueError("A native hand accessory has invalid bone weights.")
            if weight:
                joined[bone] = joined.get(bone, 0.) + weight
        total = sum(joined.values())
        if not 1 <= len(joined) <= 4 or not math.isfinite(total) or total <= 0:
            raise ValueError("A native hand accessory needs one to four weighted joints per vertex.")
        palette.update(joined)
        rows.append([(bone, weight / total) for bone, weight in sorted(joined.items())])
    bones = sorted(palette, key=indices.__getitem__)
    offsets = {bone: index for index, bone in enumerate(bones)}
    if palette_matrices is None:
        matrices = [stage.geometry._inverse(world[bone]) for bone in bones]
    else:
        if set(bones) - palette_matrices.keys():
            raise ValueError("A native hand accessory's source MTXP palette is missing a weighted joint.")
        unbake = stage.geometry._inverse(stage.geometry._matrix(mesh.bind_transform))
        # Noesis stores model-space vertices after P. Original MTXP acts on
        # the unbaked mesh, so a Unity bind matrix applies M * inverse(P).
        matrices = [stage.geometry._matrix(palette_matrices[bone]) @ unbake for bone in bones]
    inverse_binds = [stage._TO_UNITY @ matrix @ stage._TO_UNITY for matrix in matrices]
    return {"node": node, "bones": [indices[bone] for bone in bones],
            "bindPoses": [{f"e{r}{c}": float(matrix[r, c]) for r in range(4) for c in range(4)} for matrix in inverse_binds],
            "joints": [[offsets[bone] for bone, _ in row] + [0] * (4 - len(row)) for row in rows],
            "weights": [[weight for _, weight in row] + [0.] * (4 - len(row)) for row in rows]}


def build_accessory(model, images, dynamics=(), *, bind_palettes=None, fur_shells=None):
    """Prepare baked bind-space triangles, original skin weights, and joint hierarchy."""
    dynamics = list(dynamics)
    draws = [mesh for mesh in model.submeshes if len(mesh.positions) and len(mesh.triangles)]
    vertices = sum(len(mesh.positions) for mesh in draws)
    if not draws or len(draws) > stage._MAX_DRAWS or vertices > stage._MAX_VERTICES:
        raise ValueError("The native hand accessory has no visible mesh or exceeds the geometry limit.")
    nodes, indices, world = stage._joints(model.bones)
    if len(nodes) + len(draws) > stage._MAX_NODES:
        raise ValueError("The native hand accessory exceeds the joint limit.")
    material_indices, materials, textures, unresolved = stage._materials(draws, model.materials, images)
    names = {node["name"] for node in nodes}
    identity = np.eye(4)
    skins, authored_draws = [], 0
    bind_palettes = bind_palettes or {}
    fur_shells = fur_shells or {}
    fur_draws = 0
    for index, mesh in enumerate(draws):
        if getattr(mesh, "morphs", ()):
            raise ValueError("The native hand accessory contains unsupported morph targets.")
        name = _draw_name(getattr(mesh, "name", ""), index, names)
        names.add(name)
        if len(mesh.skin):
            palette = bind_palettes.get(id(mesh))
            authored_draws += palette is not None
            skins.append(_skin(mesh, len(nodes), indices, world, palette))
        draw = stage._draw(mesh, identity, material_indices[mesh.material_name])
        shell = fur_shells.get(id(mesh))
        if shell is not None:
            if len(shell) != len(mesh.positions):
                raise ValueError("The SIFAC fur shell channel does not match the mesh.")
            draw["uv2"] = shell
            fur_draws += 1
        nodes.append({"name": name, "parent": None, **stage.geometry._trs(identity), "submeshes": [draw]})
    constraints = {name for group in dynamics for chain in group["chains"] for name in chain}
    resolved = {bone.index for bone in model.bones if bone.name in constraints}
    dynamic_vertices = sum(any(bone in resolved and weight > 0 for bone, weight in row)
                           for mesh in draws for row in mesh.skin)
    return {"hierarchy": {"nodes": nodes, "materials": materials, "skins": skins}, "textures": textures,
            "dynamics": {"groups": dynamics, "unmappedBones": sorted(constraints - {bone.name for bone in model.bones})},
            "coverage": {"draws": len(draws), "skinnedDraws": len(skins), "authoredInverseBindDraws": authored_draws, "vertices": vertices,
                         "poseJoints": len(indices), "verticesWithDynamicsBindings": dynamic_vertices, "furShellDraws": fur_draws,
                         "unresolvedDiffuseTextures": unresolved, "dynamicsApplied": False}}


def _draw_name(name, index, used):
    if (isinstance(name, str) and 0 < len(name) <= 64 and name.isprintable() and name not in used
            and name not in {".", ".."} and "/" not in name and "\\" not in name):
        return name
    name = f"AccessoryDraw{index}"
    while name in used:
        name += "_"
    return name


def load_accessory(path, *, texture_root=None, dynamics_path=None, expected_sha256=None,
                   expected_textures=None, expected_dynamics_sha256=None):
    """Normalize original local source data in memory for an explicit native hand binding."""
    parsed, images, source, notes = sifac_prop_source.read_source(
        path, texture_root=texture_root, expected_sha256=expected_sha256, expected_textures=expected_textures,
        parse_bmarc=_read_bind_pose)
    groups = ()
    if dynamics_path is not None:
        path = sifac_prop_source._local_path(dynamics_path)
        raw = sifac_prop_source._read(path, _MAX_DYNAMICS_BYTES)
        digest = sha256(raw).hexdigest()
        if expected_dynamics_sha256 is not None and digest != expected_dynamics_sha256:
            raise ValueError("The SIFAC hand prop dynamics have changed since this project was saved.")
        groups = dynamics_metadata(raw)
        source.update(dynamicsPath=str(path), dynamicsSha256=digest)
    elif expected_dynamics_sha256 is not None:
        raise ValueError("Choose the original SIFAC accessory dynamics source.")
    result = build_accessory(parsed.model, images, groups, bind_palettes=parsed.hand_bind_palettes, fur_shells=parsed.hand_fur_shells)
    if parsed.hand_fur_shells:
        result["sourceFurPasses"] = parsed.hand_fur_materials
        notes.append("Original SIFAC fur shell coordinates were retained. Native rendering requires the source fur shader.")
    result["propSource"] = source
    result["coverage"].update(sourceAnimationClips=len(parsed.animations), pending=notes)
    return result
