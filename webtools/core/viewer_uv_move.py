"""Enlarge selected source triangles in unused space on their UV0 textures."""
from contextlib import ExitStack
from copy import deepcopy
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageFilter

from graft_atlas_geometry import flatten_material_groups
from graft_texture_atlas import MaterialSource, UVTransform, _indices, _mip_images, _decode_default, _pairs, _texture_key, _verify_member
from graft_uv_reuse import _triangle_texels
from . import waifu2x_cpu

SLOTS = ("_MainTex", "_RimlightTex", "_MatcapMaskTex")
SCALES = (2, 3, 4)
UV_MODES = ("original", "waifu2x")
EDGE_TRANSITION_TEXELS = 4


def waifu_binary():
    return shutil.which(os.environ.get("ELICHIKA_WAIFU2X_BIN") or "waifu2x-ncnn-vulkan")


def waifu_available():
    return waifu2x_cpu.available() or bool(waifu_binary())


def _waifu(image, *, timeout=120):
    bundled = waifu2x_cpu.available()
    binary = waifu_binary() if not bundled or os.environ.get("ELICHIKA_WAIFU2X_BIN") else None
    if not binary:
        if bundled:
            return waifu2x_cpu.upscale(image, timeout=timeout)
        raise ValueError("Local Waifu2x is unavailable.")
    with tempfile.TemporaryDirectory(prefix="elichika-waifu2x-") as directory:
        source, output = Path(directory) / "input.png", Path(directory) / "output.png"
        image.convert("RGB").save(source)
        models = os.environ.get("ELICHIKA_WAIFU2X_MODELS")
        if not models:
            sibling = Path(binary).resolve().parent / "models-cunet"
            models = str(sibling) if sibling.is_dir() else None
        command = [str(Path(binary).resolve()), "-i", str(source), "-o", str(output), "-n", "-1", "-s", "2"]
        if models:
            command.extend(("-m", models))
        try:
            subprocess.run(command, check=True, cwd=Path(binary).resolve().parent,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
            with Image.open(output) as result:
                if result.size != (image.width * 2, image.height * 2):
                    raise ValueError("Local Waifu2x returned an unexpected image size.")
                return result.convert("RGB")
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Local Waifu2x could not upscale the selected texture area.") from error


def _materials(record, texture):
    identity, mesh, _, _, linked, objects, _, _ = record
    file = identity["file"]
    if len(linked) != 1:
        raise ValueError("UV enlargement requires a mesh with one original renderer.")
    renderer = linked[0]
    refs = renderer.read_typetree().get("m_Materials", [])
    if len(refs) != 1 or refs[0].get("m_FileID") != 0:
        raise ValueError("UV enlargement requires one local SIFAS material.")
    material = objects.get((file, str(refs[0].get("m_PathID"))))
    if material is None or material.type.name != "Material":
        raise ValueError("UV enlargement requires one local SIFAS material.")
    # A merged face's companion eye/mouth meshes and the runtime cheek array
    # have separate UV rules and cannot be remapped as a single body mesh.
    from graft_game_compat import head_material_binding
    local = {obj.path_id: obj for (index, _), obj in objects.items() if index == file}
    if head_material_binding(local, renderer):
        raise ValueError("Open a Body or accessory texture for UV enlargement.")
    tree = material.read_typetree()
    _verify_member(MaterialSource(str(tree.get("m_Name", "Material")), tree, local, material))
    keywords = str(tree.get("m_ShaderKeywords", "")).split()
    if "_CHEEK_ON" in keywords or "_EMISSIVE_ON" in keywords:
        raise ValueError("UV enlargement cannot preserve this material's cheek or emissive mapping.")
    envs = _pairs(tree, "m_TexEnvs")
    maps = {}
    touched_slots = set()
    for slot in SLOTS:
        env = envs.get(slot, {})
        ptr = env.get("m_Texture", {})
        if not ptr.get("m_PathID"):
            continue  # Shader constant uses no UVs.
        if ptr.get("m_FileID", 0) != 0:
            raise ValueError("UV enlargement requires local Main, Rimlight and MatCap mask textures.")
        obj = objects.get((file, str(ptr["m_PathID"])))
        if obj is None or obj.type.name != "Texture2D":
            raise ValueError("UV enlargement requires local Main, Rimlight and MatCap mask textures.")
        if (env.get("m_Scale", {"x": 1., "y": 1.}) != {"x": 1., "y": 1.}
                or env.get("m_Offset", {"x": 0., "y": 0.}) != {"x": 0., "y": 0.}):
            raise ValueError("UV enlargement requires material textures with ordinary UV scale and offset.")
        touched_slots.add(slot)
        maps.setdefault(obj.path_id, (slot, obj, _texture_key(obj)))
    main = envs.get("_MainTex", {}).get("m_Texture", {})
    if (not maps or main.get("m_PathID") not in maps or texture != dict(identity, id=str(main["m_PathID"]))):
        raise ValueError("Select faces on this material's original main texture.")
    for obj in objects.values():
        if obj.assets_file is not mesh.assets_file:
            continue
        if obj is not renderer and obj.type.name in ("MeshRenderer", "SkinnedMeshRenderer"):
            if refs[0] in obj.read_typetree().get("m_Materials", []):
                raise ValueError("The selected material is shared by another renderer.")
        if obj.type.name != "Material":
            continue
        inputs = envs if obj is material else _pairs(obj.read_typetree(), "m_TexEnvs")
        for slot, env in inputs.items():
            ptr = env.get("m_Texture", {})
            if ptr.get("m_FileID", 0) == 0 and ptr.get("m_PathID") in maps and (obj is not material or slot not in touched_slots):
                raise ValueError("A UV texture is shared with another material or shader input.")
    return list(maps.values())


def _placement(uv, selected, kept, maps, scale, budget):
    width, height = [max(item[2][axis] for item in maps) for axis in (0, 1)]
    grid_x, grid_y = [math.lcm(*(size // math.gcd(size, item[2][axis]) for item in maps))
                      for axis, size in enumerate((width, height))]
    cols, rows = width // grid_x, height // grid_y
    unit = np.array([cols, rows])
    chosen = uv[np.unique(selected), :2] * scale * unit
    # Reserve each map's contributing sampler texels. Only the footprint, not
    # the reservation rectangle, receives copied pixels.
    start = np.floor(chosen.min(axis=0)).astype(int) - 1
    end = np.ceil(chosen.max(axis=0)).astype(int) + 1
    span_x, span_y = end - start
    if span_x > cols or span_y > rows:
        raise ValueError("The enlarged selection is too large. Choose a smaller selection or scale.")
    occupied = np.zeros((rows, cols), bool)
    for _, _, key in maps:
        w, h, _, _, _, sampler, _ = key
        mask = _triangle_texels(uv, kept, w, h, sampler[0] != 0, sampler[-2:], budget)
        occupied |= mask[::-1].reshape(rows, h // rows, cols, w // cols).any(axis=(1, 3))
    table = np.zeros((rows + 1, cols + 1), dtype=np.int32)
    table[1:, 1:] = occupied
    table.cumsum(axis=0, out=table)
    table.cumsum(axis=1, out=table)
    counts = table[span_y:, span_x:] - table[:-span_y, span_x:] - table[span_y:, :-span_x] + table[:-span_y, :-span_x]
    # Prefer offsets divisible by coarse texel sizes, then bottom-left.
    for step in (16, 8, 4, 2, 1):
        x0, y0 = start % step
        candidates = counts[y0::step, x0::step] == 0
        possible = candidates.any(axis=1)
        if possible.any():
            row = int(np.argmax(possible))
            col = int(np.argmax(candidates[row]))
            offset = (np.array([x0 + col * step, y0 + row * step]) - start) / unit
            return UVTransform((scale, scale), tuple(offset))
    raise ValueError("No common empty area fits these UV maps. Choose a smaller selection or scale.")


def _sample(original, x, y, sampler):
    """Evaluate the original mip in Unity's texel-centre coordinates."""
    h, w = original.shape[:2]
    wx, wy = sampler[-2:]
    if sampler[0] == 0:
        return original[h - 1 - _indices(np.floor(y + .5), h, wy), _indices(np.floor(x + .5), w, wx)]
    x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
    dx, dy = (x - x0)[:, None], (y - y0)[:, None]
    a, b = _indices(x0, w, wx), _indices(x0 + 1, w, wx)
    c, d = h - 1 - _indices(y0, h, wy), h - 1 - _indices(y0 + 1, h, wy)
    lower = original[c, a] * (1 - dx) + original[c, b] * dx
    upper = original[d, a] * (1 - dx) + original[d, b] * dx
    return np.rint(lower * (1 - dy) + upper * dy).astype(np.uint8)


def waifu_luma_detail(detail):
    with detail.filter(ImageFilter.GaussianBlur(1)) as smoothed:
        gray = np.asarray(detail.convert("L"))
        soft = np.asarray(smoothed.convert("L"))
        residual = np.subtract(gray, soft, dtype=np.int16)
    return np.clip(residual, -12, 12, out=residual)


def _detail_source(image, uv, selected):
    width, height = image.size
    points = uv[np.unique(selected), :2] * (width, height)
    x0, y0 = np.maximum(0, np.floor(points.min(axis=0)).astype(int) - 2)
    x1, y1 = np.minimum((width, height), np.ceil(points.max(axis=0)).astype(int) + 2)
    with image.crop((x0, height - y1, x1, height - y0)) as crop:
        detail = _waifu(crop)
    with detail:
        return waifu_luma_detail(detail), x0, y0


def _detail_values(values, original, x, y, guide, sampler, color):
    residual, left, bottom = guide
    gx = np.floor((x + .5 - left) * 2).astype(int)
    gy = residual.shape[0] - 1 - np.floor((y + .5 - bottom) * 2).astype(int)
    strength = residual[np.clip(gy, 0, residual.shape[0] - 1), np.clip(gx, 0, residual.shape[1] - 1)]
    rgb = values[:, :3].astype(np.int16)
    ox, oy = np.floor(x).astype(int), np.floor(y).astype(int)
    h, w = original.shape[:2]
    xs = [_indices(ox + i, w, sampler[-2]) for i in (0, 1)]
    ys = [h - 1 - _indices(oy + i, h, sampler[-1]) for i in (0, 1)]
    neighbors = np.stack([original[v, u, :3] for v in ys for u in xs]).astype(np.int16)
    low = np.minimum(neighbors.min(axis=0) - rgb, 0)
    high = np.maximum(neighbors.max(axis=0) - rgb, 0)
    if color:
        # One brightness adjustment preserves all RGB channel differences.
        amount = np.clip(strength, low.max(axis=1), high.min(axis=1))[:, None]
    else:
        # Rim and MatCap masks carry independent signals. Channels that were
        # constant in the source neighborhood get no added texture.
        amount = np.clip(strength[:, None], low, high)
    return rgb + amount


def _source_mips(levels, level, scale, filter_mode):
    # A larger UV footprint increases the hardware LOD by log2(scale). Fill
    # that destination mip from the original LOD it represents on the model.
    lod = max(0., level - math.log2(scale))
    if filter_mode != 2 or lod.is_integer():
        return [(np.asarray(levels[round(lod)]), 1.)]
    base = math.floor(lod)
    weight = lod - base
    return [(np.asarray(levels[base]), 1. - weight), (np.asarray(levels[base + 1]), weight)]


def _edge_strengths(footprint, smooth_edges):
    with Image.fromarray(footprint.astype(np.uint8)) as mask:
        layer = mask.filter(ImageFilter.MinFilter(5))
    try:
        if not smooth_edges:
            return np.asarray(layer) != 0
        # Keep the existing two-texel protected edge. Each successive erosion
        # adds a step of strength further inward without changing the samples.
        strengths = np.array(layer)
        for _ in range(EDGE_TRANSITION_TEXELS - 1):
            smaller = layer.filter(ImageFilter.MinFilter(3))
            layer.close()
            layer = smaller
            strengths += np.asarray(layer)
        return strengths
    finally:
        layer.close()


def _patch_level(image, source, uv, moved, selected, kept, transform, sampler, budget, detail, color, *, preserve_edges, smooth_edges):
    width, height = image.size
    old = np.asarray(image)
    footprint = _triangle_texels(moved, selected, width, height, sampler[0] != 0, sampler[-2:], budget)
    occupied = _triangle_texels(uv, kept, width, height, sampler[0] != 0, sampler[-2:], budget)
    # Coarsest mips can contain texels common to both regions. Preserve the
    # content the rest of the model already samples at those levels.
    shared = int(np.count_nonzero(footprint & occupied))
    footprint &= ~occupied
    result = old.copy()
    strengths = None
    if detail is not None:
        strengths = _edge_strengths(footprint, smooth_edges) if preserve_edges else footprint
    for start in range(0, height, 64):
        rows, cols = np.nonzero(footprint[start:start + 64])
        if not len(cols):
            continue
        rows += start
        u = ((cols + .5) / width - transform.offset[0]) / transform.scale[0]
        v = ((height - rows - .5) / height - transform.offset[1]) / transform.scale[1]
        samples = [(_sample(level, u * level.shape[1] - .5, v * level.shape[0] - .5, sampler), weight)
                   for level, weight in source]
        values = samples[0][0] if len(samples) == 1 else np.rint(sum(pixels * weight for pixels, weight in samples)).astype(np.uint8)
        if strengths is not None:
            weights = strengths[rows, cols]
            enhance = weights > 0
            base = values[enhance]
            rgb = _detail_values(base, old, u[enhance] * width - .5, v[enhance] * height - .5, detail, sampler, color)
            if smooth_edges:
                base_rgb = base[:, :3].astype(np.int16)
                delta = rgb - base_rgb
                rgb = base_rgb + np.rint(delta * weights[enhance, None] / EDGE_TRANSITION_TEXELS)
            values[enhance, :3] = rgb
        result[rows, cols] = values
    return result, shared


def apply(record, operation):
    from . import viewer_mesh_tools
    _, mesh, original_tree, _, _, _, _, _ = record
    tree = deepcopy(original_tree)
    count = tree["m_VertexData"]["m_VertexCount"]
    faces, spans, width = viewer_mesh_tools._triangles(tree, count)
    if len(spans) != 1 or not operation["faces"] or operation["faces"][-1] >= len(faces):
        raise ValueError("Select valid faces on a single-submesh original model.")
    _, uv, _, _ = viewer_mesh_tools._arrays(mesh, tree)
    if uv is None or np.any(uv < 0) or np.any(uv > 1):
        raise ValueError("UV enlargement requires UV coordinates inside the original texture.")
    maps = _materials(record, operation["texture"])
    max_bytes = sum(item[2][0] * item[2][1] * 4 for item in maps)
    if max_bytes > 128 * 1024 * 1024:
        raise ValueError("The texture maps exceed the UV enlargement memory limit.")
    selected_mask = np.zeros(len(faces), bool)
    selected_mask[operation["faces"]] = True
    faces = np.asarray(faces, dtype=np.int64)
    kept, selected = faces[~selected_mask], faces[selected_mask]
    budget = [100_000_000]
    transform = _placement(uv, selected, kept, maps, operation["scale"], budget)
    channel = tree["m_VertexData"]["m_Channels"][4]
    moved = transform.remap_uv(uv).astype(np.float16 if channel["format"] == 1 else np.float32).astype(np.float64)
    # The atlas flattener duplicates rows shared by kept and moved triangles,
    # including skin and morph data. Restore the original face order afterward.
    template = tree["m_SubMeshes"][0]
    dtype = "<u4" if width == 4 else "<u2"
    groups = [kept, selected]
    if any(group.size and group.max() > np.iinfo(dtype).max for group in groups):
        dtype = "<u4"
        width = 4
        tree["m_IndexFormat"] = 1
    tree["m_IndexBuffer"] = np.concatenate(groups).astype(dtype).tobytes()
    tree["m_SubMeshes"] = [dict(template, firstByte=0, indexCount=kept.size, baseVertex=0),
                          dict(template, firstByte=kept.size * width, indexCount=selected.size, baseVertex=0)]
    result = flatten_material_groups(tree, (UVTransform(), transform), max_vertices=viewer_mesh_tools.MAX_MESH_VERTICES)
    out_dtype = "<u4" if tree["m_IndexFormat"] == 1 else "<u2"
    reordered = np.frombuffer(tree["m_IndexBuffer"], dtype=out_dtype).reshape(-1, 3)
    ordered = np.empty_like(reordered)
    ordered[~selected_mask], ordered[selected_mask] = reordered[:len(kept)], reordered[len(kept):]
    tree["m_IndexBuffer"] = ordered.tobytes()

    written, shared_mips = [], 0
    preserve_edges = operation.get("preserveEdges", True)
    smooth_edges = preserve_edges and operation.get("smoothEdges", False)
    for slot, obj, key in maps:
        sampler = key[5]
        payload = bytearray()
        with ExitStack() as images:
            levels = [images.enter_context(image) for image in _mip_images(obj, _decode_default)]
            for level, image in enumerate(levels):
                detail = _detail_source(image, uv, selected) if level == 0 and operation["upscale"] == "waifu2x" else None
                source = _source_mips(levels, level, operation["scale"], sampler[0])
                pixels, shared = _patch_level(image, source, uv, moved, selected, kept, transform, sampler,
                                              budget, detail, slot == "_MainTex", preserve_edges=preserve_edges,
                                              smooth_edges=smooth_edges)
                if not level and shared:
                    raise ValueError("The enlarged selection overlaps another face at the requested texture resolution.")
                shared_mips += shared
                payload.extend(pixels[::-1].tobytes())
        texture = obj.read_typetree()
        texture.update(m_TextureFormat=4, m_CompleteImageSize=len(payload), **{"image data": bytes(payload)})
        if "m_StreamData" in texture:
            texture["m_StreamData"] = {"offset": 0, "size": 0, "path": ""}
        if "m_StreamingMipmaps" in texture:
            texture["m_StreamingMipmaps"] = False
        obj.save_typetree(texture)
        written.append(slot)
    mesh.save_typetree(tree)
    return {**result, "source_submeshes": 1, "movedFaces": len(selected), "texture": operation["texture"],
            "updatedSlots": written, "sharedMipTexels": shared_mips}
