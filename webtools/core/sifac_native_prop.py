"""Read original SIFAC accessories as native model data and source dynamics metadata."""

from hashlib import sha256
import math
from pathlib import Path
from struct import Struct

import numpy as np

from . import sifac_native_stage as stage, sifac_prop_source, sifac_stage_lighting, sifac_stage_source


_MAX_DYNAMICS_BYTES = 1024 * 1024
_MAX_DYNAMICS_ITEMS = 512
_DIRECT = {0, 5, 8, 10}
_GROUPED = {1, 2, 3, 4, 9, 12, 0x101}
_U32 = Struct("<I")
_U64 = Struct("<Q")
_BMD_TABLES = Struct("<4s4xHh12xI12x4h3I")
_BMD_MATERIAL = Struct("<4xI28xHB57x")
_BMD_SHADER = Struct("<4xI8xhhBBB25x")
_BMD_TEXTURE = Struct("<4I32x")
_BMD_VALUE = Struct("<IIH6x4f")
_TEXTURE_SIZE = Struct("<HH")
_FUR_TEXTURE_LAYOUTS = {
    0: ("BGRA8", 1, 4), 1: ("BGR8", 1, 3), 2: ("B5G6R5", 1, 2), 3: ("B5G5R5A1", 1, 2),
    4: ("B4G4R4A4", 1, 2), 7: ("BC1", 4, 8), 8: ("BC2", 4, 16), 9: ("BC3", 4, 16),
    10: ("BC4", 4, 8), 11: ("BC5", 4, 16), 12: ("BC6H", 4, 16), 13: ("BC7", 4, 16), 16: ("R8", 1, 1),
}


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


def dynamics_metadata(raw):
    """Return source chain topology, without trying to simulate spring dynamics."""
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
        descriptors, chains = [], []
        if size >= 0x120 and kind in (_DIRECT | _GROUPED):
            data, count = _value(_U64, raw, at + 16), _count(raw, at + 24)
            if count and kind in _GROUPED:
                _table(starts, ends, data, count, 0x110)
                descriptors = [(_value(_U64, raw, data + i * 0x110), _count(raw, data + i * 0x110 + 8))
                               for i in range(count)]
            elif count:
                descriptors = [(data, count)]
        for points, count in descriptors:
            point_count += count
            if point_count > _MAX_DYNAMICS_ITEMS:
                raise ValueError("The SIFAC accessory dynamics exceed the metadata limit.")
            _table(starts, ends, points, count, 0x108)
            chains.append([_name(raw, starts, ends, _value(_U64, raw, points + i * 0x108)) for i in range(count)])
        groups.append({"name": name, "type": kind, "flags": flags, "chains": chains})
    return groups


def _fur_materials(raw):
    """Read the original BMD pass selectors for the shell vertex declarations."""
    if raw[:8] != b"mad\x00200\x00":
        return {}
    if len(raw) < _BMD_TABLES.size:
        raise ValueError("A SIFAC accessory material table is truncated.")
    _, _, materials, material_at, textures, shaders, values, _, texture_at, shader_at, value_at = _BMD_TABLES.unpack_from(raw)
    for count, offset, layout in ((materials, material_at, _BMD_MATERIAL), (shaders, shader_at, _BMD_SHADER),
                                  (textures, texture_at, _BMD_TEXTURE), (values, value_at, _BMD_VALUE)):
        if not 0 <= count <= 2048 or offset + count * layout.size > len(raw):
            raise ValueError("A SIFAC accessory has invalid material pass bindings.")

    def label(offset):
        end = raw.find(b"\0", offset, min(len(raw), offset + 161))
        if end <= offset:
            raise ValueError("A SIFAC accessory material pass has an invalid name.")
        return raw[offset:end].decode("utf-8")

    records = [_BMD_SHADER.unpack_from(raw, shader_at + index * _BMD_SHADER.size) for index in range(shaders)]

    def read_pass(record):
        name, first_value, first_texture, mode, value_count, texture_count = record
        if ((value_count and not 0 <= first_value <= values - value_count)
                or (texture_count and not 0 <= first_texture <= textures - texture_count)):
            raise ValueError("A SIFAC accessory fur pass references a missing authored input.")
        uniforms, bindings = [], []
        for index in range(first_value, first_value + value_count):
            offset, flags, size, *lanes = _BMD_VALUE.unpack_from(raw, value_at + index * _BMD_VALUE.size)
            if size != 16 or not all(math.isfinite(lane) for lane in lanes):
                raise ValueError("A SIFAC accessory fur uniform is not a finite vec4.")
            uniforms.append({"name": label(offset), "sourceFlags": flags, "value": lanes})
        for index in range(first_texture, first_texture + texture_count):
            identity, offset, _, sampler = _BMD_TEXTURE.unpack_from(raw, texture_at + index * _BMD_TEXTURE.size)
            bindings.append({"sampler": label(sampler), "sourceName": label(offset) if identity else None})
        return {"shader": label(name), "sourceMode": mode, "uniforms": uniforms, "textures": bindings}

    result = {}
    for index in range(materials):
        name, first, count = _BMD_MATERIAL.unpack_from(raw, material_at + index * _BMD_MATERIAL.size)
        if count != 2:
            continue
        if first + 2 > len(records):
            raise ValueError("A SIFAC accessory material references a missing pass.")
        passes = records[first:first + 2]
        if label(passes[0][0]) in ("fur_simple-0", "fur_simple-1"):
            key = label(name)
            if key in result:
                raise ValueError("A SIFAC fur material has ambiguous pass bindings.")
            result[key] = [read_pass(record) for record in passes]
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


def _fur_texture(raw):
    if len(raw) < 40 or raw[:4] != b"btx\0" or raw[23]:
        raise ValueError("A SIFAC fur input must be a valid 2D BTX texture.")
    width, height = _TEXTURE_SIZE.unpack_from(raw, 8)
    sifac_prop_source._add_pixels(0, width, height)
    layout = _FUR_TEXTURE_LAYOUTS.get(raw[16])
    additional_levels = raw[18]
    offset = _value(_U32, raw, 24)
    if layout is None or additional_levels >= max(width, height).bit_length() or not 40 <= offset < len(raw):
        raise ValueError("A SIFAC fur texture has an unsupported source mip layout.")
    format_name, block, block_bytes = layout
    mips = []
    for level in range(additional_levels + 1):
        w, h = max(1, width >> level), max(1, height >> level)
        size = ((w + block - 1) // block) * ((h + block - 1) // block) * block_bytes
        mips.append({"width": w, "height": h, "offset": offset, "bytes": size})
        offset += size
    if offset != len(raw):
        raise ValueError("A SIFAC fur texture differs from its authored mip bounds.")
    return {"sha256": sha256(raw).hexdigest(), "format": format_name, "mips": mips}


def _fur_inputs(parsed, source, hierarchy):
    by_material = {material.name: material for material in parsed.model.materials}
    materials = []
    for index, material in enumerate(hierarchy["materials"]):
        name = material["name"]
        passes = parsed.hand_fur_materials.get(name)
        if passes is None:
            continue
        diffuse = by_material[name].diffuse_tex
        encoded = []
        for shader in passes:
            slots = [{**binding, "texture": sifac_stage_source._texture_name(binding["sourceName"])
                      if binding["sourceName"] else None} for binding in shader["textures"]]
            encoded.append({**shader, "textures": slots})
        sources = {"diffuse": sifac_prop_source._binding_name(diffuse) if diffuse else None, "passes": encoded}
        draws = [idx for idx, node in enumerate(hierarchy["nodes"])
                 if any(draw["material"] == index and "uv2" in draw for draw in node.get("submeshes", []))]
        if draws:
            materials.append({"material": index, "name": name, "drawNodes": draws, "shellCoordinate": {"uvSet": 2, "component": 0},
                              **sources})

    wanted = {material["diffuse"] for material in materials if material["diffuse"]}
    wanted.update(binding["texture"] for material in materials for shader in material["passes"]
                  for binding in shader["textures"] if binding["texture"])
    native, _, _, _ = sifac_stage_source.decoder_modules()
    texture_root = Path(source["textureRoot"]) if "textureRoot" in source else None
    meta, raw_inputs = {}, {}
    for name, raw in sifac_prop_source._texture_data(Path(source["path"]).parent, texture_root, wanted, native):
        details = _fur_texture(raw)
        if source["textureSha256"].get(name, details["sha256"]) != details["sha256"]:
            raise ValueError("A SIFAC fur texture changed during source preparation.")
        meta[name] = details
        raw_inputs[name] = raw
    return {"materials": materials, "textures": meta, "missingTextures": sorted(wanted - meta.keys()),
            "nativeShaderApplied": False}, raw_inputs


def load_accessory(path, *, texture_root=None, dynamics_path=None, expected_sha256=None,
                   expected_textures=None, expected_dynamics_sha256=None, expected_fur_textures=None):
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
        result["sourceFurPasses"] = {name: tuple(shader["shader"] for shader in passes)
                                     for name, passes in parsed.hand_fur_materials.items()}
        result["sourceFur"], result["sourceFurTextureData"] = _fur_inputs(parsed, source, result["hierarchy"])
        notes.append("Original SIFAC fur shell coordinates were retained. Native rendering requires the source fur shader.")
        if missing := result["sourceFur"]["missingTextures"]:
            notes.append("Unresolved original SIFAC fur inputs: " + ", ".join(missing))
    textures = result.get("sourceFur", {}).get("textures", {})
    if expected_fur_textures is not None and expected_fur_textures != {name: row["sha256"] for name, row in textures.items()}:
        raise ValueError("The SIFAC hand prop fur textures have changed since this project was saved.")
    result["propSource"] = source
    result["coverage"].update(sourceAnimationClips=len(parsed.animations), pending=notes)
    return result
