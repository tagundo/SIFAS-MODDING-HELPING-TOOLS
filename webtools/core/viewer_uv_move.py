"""Enlarge selected source triangles in unused space on their UV0 textures."""
from contextlib import ExitStack
from copy import deepcopy
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zlib

import numpy as np
from PIL import Image, ImageFilter

from graft_atlas_geometry import flatten_material_groups
from graft_texture_atlas import (_MEMBER_EXTERNAL, AtlasCompatibilityError, MaterialSource, UVTransform, _indices,
                                 _mip_images, _decode_default, _pairs, _pointer_identity, _texture_key, _verify_member)
from graft_uv_reuse import _reserved_texels, _triangle_texels
from . import waifu2x_cpu
from .model_materials import member_inputs

SLOTS = ("_MainTex", "_RimlightTex", "_MatcapMaskTex")
SCALES = (2, 3, 4)
UV_MODES = ("original", "waifu2x")
EDGE_TRANSITION_TEXELS = 4
MEMBER_SHADER = "UV enlargement requires the verified AS/Member shader."
UNVERIFIED_SHADER = ("This material uses a shader stored in the costume file, so UV enlargement cannot tell which of "
                     "its textures it reads.")
VERTEX_LAYOUT = "UV enlargement cannot read this mesh's vertex layout."
SHARED_MATCAP = "This material's MatCap uses one of its UV textures, so UV enlargement would change the MatCap shading."
SHARED_SURFACE = "Another part of the costume draws one of these UV textures in a way UV enlargement cannot protect."
SHARED_HEAD = "The head and the body share one of these UV textures, so UV enlargement cannot protect the head."
SHARED_REFERENCE = ("A script or animation in the costume refers to a material that reads one of these UV textures, "
                    "so UV enlargement cannot protect it.")
SHARED_MESH = "Another part of the costume also uses this mesh, so UV enlargement would change how that part looks."
SHARED_OBJECT = ("Another object in the costume, such as a projector, sprite, light or script, uses the selected "
                 "material or one of these UV textures directly, so UV enlargement cannot protect it.")
SWITCHED_MATERIAL = ("A script or animation in the costume can change this part's material, so UV enlargement cannot "
                     "tell which textures it draws.")
SHARED_UI = ("A UI element in the costume draws the selected material or a material that reads one of these UV "
             "textures, so UV enlargement cannot protect it.")
ANIMATED_UV = ("An animation in the costume moves the texture coordinates of a part that draws one of these UV "
               "textures, so UV enlargement cannot protect it.")
BODY_PART_MANAGER = ("LLAS.Components.Members", "BodyPartManager", "Assembly-CSharp")
# Components a MeshRenderer's GameObject may list for its MeshFilter mesh to
# be all it draws. A TextMesh, for one, inserts its glyph quads instead.
MESH_FILTER_PARTS = {"Transform", "RectTransform", "MeshRenderer", "MeshFilter"}
# Objects that run code with what they hold: a script, and a PlayableDirector,
# whose exposed references feed a timeline's script playables.
SCRIPTED = ("MonoBehaviour", "PlayableDirector")
# Largest UV0 coordinate of a protected surface. The GPU interpolates UVs in
# float32, whose spacing up to 2 is at most twice that at UV 1, so the
# footprint model holds as well as for the kept faces. Farther out it does
# not: at 1e20 every pixel reads frac(u) = 0, and the rasterizer cannot even
# represent the texel range.
UV_FOOTPRINT_LIMIT = 2.
# Byte size of each Mesh vertex format number. Unity 2017.1-2018.4 number the
# formats with Color at 2 (UnityPy's VertexFormat2017); 2019.1 and later drop
# it. SIFAS bundles are Unity 2018.4.
FORMAT_BYTES_2017 = (4, 2, 1, 1, 1, 2, 2, 1, 1, 2, 2, 4, 4)
FORMAT_BYTES_2019 = (4, 2, 1, 1, 2, 2, 1, 1, 2, 2, 4, 4)
# Texture slots of AS/Member besides SLOTS, for animated material properties.
MEMBER_TEXTURES = ("_MatcapTex", "_EmissiveTex", "_EmissiveScrollTex", "_CheekTex")
# A legacy AnimationClip curve on a material's texture scale and offset.
UV_TRANSFORM_CURVE = re.compile(r"material\..+_ST(\.[xyzwrgba])?")
# Mecanim's binding type for a renderer's material property. Its attribute
# holds the property name's CRC32 in the low 28 bits.
MATERIAL_BINDING = 22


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


def _plain(env):
    return (env.get("m_Scale", {"x": 1., "y": 1.}) == {"x": 1., "y": 1.}
            and env.get("m_Offset", {"x": 0., "y": 0.}) == {"x": 0., "y": 0.})


def _saved_transform(tree):
    """Whether a material saves a value named like a texture transform (<name>_ST) outside m_TexEnvs.

    The shader's <slot>_ST uniform normally comes from the texture entry's
    scale and offset. Whether such a stray value replaces it is not known, so
    the texture entry alone is not trusted then.
    """
    for key, entries in tree.get("m_SavedProperties", {}).items():
        if key == "m_TexEnvs" or not isinstance(entries, (list, tuple)):
            continue
        for entry in entries:
            if isinstance(entry, dict):
                entry = (entry.get("first"),)
            if isinstance(entry, (list, tuple)) and entry and str(entry[0]).endswith("_ST"):
                return True
    return False


def _tex_entries(tree):
    """Every m_TexEnvs entry in order. _pairs keeps only the last of a repeated name."""
    return [(entry[0], entry[1]) if isinstance(entry, (list, tuple)) else (entry["first"], entry["second"])
            for entry in tree.get("m_SavedProperties", {}).get("m_TexEnvs", [])]


def _member_shader(material, tree):
    """Whether the material uses the game's own AS/Member shader, named by its external identity.

    _verify_member also accepts a Shader object in the costume file named
    AS/Member. Its programs are the costume's own and can sample any slot, so
    the member_inputs table says nothing about it.
    """
    try:
        source = MaterialSource(str(tree.get("m_Name", "Material")), tree, {}, material)
        return _pointer_identity(source, tree.get("m_Shader", {})) == _MEMBER_EXTERNAL
    except (AtlasCompatibilityError, TypeError, ValueError):
        return False


def _inputs(material, tree):
    """Slots the material's shader samples, or None when any slot may be sampled."""
    if not _member_shader(material, tree):
        return None
    return set(member_inputs(str(tree.get("m_ShaderKeywords", "")).split()))


def _deref(owner, pointer):
    """The object a pointer in owner's serialized file names, or None."""
    from UnityPy.classes import PPtr
    if not isinstance(pointer, dict) or not pointer.get("m_PathID"):
        return None
    try:
        return PPtr(m_FileID=pointer["m_FileID"], m_PathID=pointer["m_PathID"], assetsfile=owner.assets_file).deref()
    except (TypeError, ValueError, KeyError, FileNotFoundError, IndexError):
        return None


def _components(game):
    """The components a GameObject lists, dereferenced from its own file (None where unresolved)."""
    result = []
    for entry in game.read_typetree().get("m_Component", []):
        reference = entry.get("component", entry.get("second")) if isinstance(entry, dict) else entry[-1]
        result.append(_deref(game, reference))
    return result


def _neighbours(owner, tree, trees):
    """The components on a component's GameObject: those it lists and any other object that names it."""
    from graft_game_compat import _refers_to
    game = _deref(owner, tree.get("m_GameObject"))
    if game is None or game.type.name != "GameObject":
        return []
    return ([component for component in _components(game) if component is not None]
            + [obj for obj, other in trees if obj.type.name != "GameObject"
               and _refers_to(obj, other.get("m_GameObject"), game)])


def _script_origin(owner, tree):
    """(namespace, assembly without .dll) of a MonoBehaviour's script, or None when it cannot be read."""
    for script in _owner_script(owner, tree).values():
        if script.type.name == "MonoScript":
            metadata = script.read_typetree()
            return str(metadata.get("m_Namespace", "")), str(metadata.get("m_AssemblyName", "")).removesuffix(".dll")
    return None


def _ui_graphic(owner, tree, trees):
    """Whether a MonoBehaviour is a UI graphic, which draws its material on a canvas quad.

    Its script is in UnityEngine.UI, or its GameObject has a CanvasRenderer.
    A script that cannot be identified is not a UI graphic by itself.
    """
    origin = _script_origin(owner, tree)
    if origin is not None and origin[1] == "UnityEngine.UI":
        return True
    return any(obj.type.name == "CanvasRenderer" for obj in _neighbours(owner, tree, trees))


def _renderer_script(owner, tree, trees):
    """Whether a MonoBehaviour can draw a material it holds with a renderer.

    TextMeshPro gives its m_sharedMaterial to the renderer on its GameObject
    and draws its glyph quads with it; any script beside a renderer can do
    the same with that renderer.
    """
    origin = _script_origin(owner, tree)
    if origin is not None and (origin[0] == "TMPro" or origin[1] == "Unity.TextMeshPro"):
        return True
    return any(obj.type.name.endswith("Renderer") for obj in _neighbours(owner, tree, trees))


def _material_can_change(trees, renderer):
    """Whether something besides the renderer's own material list can give it another material.

    Any component that holds the renderer can. A script that holds its
    GameObject or Transform can call GetComponent<Renderer>() and do the
    same, or change its property block or texture transform.
    """
    from graft_game_compat import _pointers, _refers_to
    own = renderer.read_typetree()
    game = _deref(renderer, own.get("m_GameObject"))
    reach = []
    if game is not None and game.type.name == "GameObject":
        reach = [game] + [obj for obj in _neighbours(renderer, own, trees) if obj.type.name in ("Transform", "RectTransform")]
    for owner, tree in trees:
        if owner is renderer or owner.type.name == "GameObject":
            continue
        pointers = list(_pointers(tree))
        if any(_refers_to(owner, pointer, renderer) for pointer in pointers):
            return True
        if owner.type.name in SCRIPTED and any(_refers_to(owner, pointer, target)
                                               for pointer in pointers for target in reach):
            return True
    return False


def _animation_paths(trees, renderer):
    """Every animation path that can name the renderer's GameObject, or None when its hierarchy is unclear.

    A clip's path is relative to the GameObject that plays it, so it can be
    the name chain below any ancestor, or empty for the GameObject itself.
    """
    games, fathers = {}, {}
    for obj, tree in trees:
        if obj.assets_file is not renderer.assets_file:
            continue
        if obj.type.name == "GameObject":
            games[obj.path_id] = str(tree.get("m_Name", ""))
        elif obj.type.name in ("Transform", "RectTransform"):
            pointer = tree.get("m_GameObject", {})
            father = tree.get("m_Father", {})
            if pointer.get("m_FileID", 0) or father.get("m_FileID", 0):
                return None
            fathers[obj.path_id] = (pointer.get("m_PathID"), father.get("m_PathID", 0))
    transforms = {game: path_id for path_id, (game, _) in fathers.items()}
    if len(transforms) != len(fathers):
        return None  # A GameObject with two transforms.
    pointer = renderer.read_typetree().get("m_GameObject", {})
    if pointer.get("m_FileID", 0) or not pointer.get("m_PathID"):
        return None
    game, names = pointer["m_PathID"], []
    while True:
        if game not in games or game not in transforms or len(names) > len(games):
            return None
        names.append(games[game])
        father = fathers[transforms[game]][1]
        if not father:
            break
        if father not in fathers:
            return None
        game = fathers[father][0]
    return {""} | {"/".join(reversed(names[:depth])) for depth in range(1, len(names) + 1)}


def _uv_animated(trees, renderers):
    """Whether an AnimationClip in the bundle can animate a *_ST texture transform on one of these renderers.

    Legacy float curves name the property; Mecanim bindings carry its CRC32.
    A material property this bundle never names may be a texture transform.
    """
    clips = [tree for obj, tree in trees if obj.type.name == "AnimationClip"]
    if not clips:
        return False
    textures, values = set(SLOTS) | set(MEMBER_TEXTURES), set()
    for obj, tree in trees:
        if obj.type.name == "Material":
            textures.update(str(name) for name, _ in _tex_entries(tree))
            saved = tree.get("m_SavedProperties", {})
            for key in ("m_Floats", "m_Colors"):
                values.update(str(entry[0] if isinstance(entry, (list, tuple)) else entry.get("first"))
                              for entry in saved.get(key, []))
    crc = lambda name: zlib.crc32(name.encode()) & 0x0FFFFFFF  # noqa: E731
    transforms = {crc(name + "_ST") for name in textures}
    others = {crc(name) for name in values | textures} - transforms
    paths = [_animation_paths(trees, renderer) for renderer in renderers]
    names = None if any(item is None for item in paths) else set().union(*paths)
    hashes = None if names is None else {zlib.crc32(name.encode()) for name in names}
    for clip in clips:
        for key in ("m_FloatCurves", "m_EditorCurves"):
            for curve in clip.get(key) or []:
                if (isinstance(curve, dict) and UV_TRANSFORM_CURVE.fullmatch(str(curve.get("attribute", "")))
                        and (names is None or curve.get("path") in names)):
                    return True
        for binding in (clip.get("m_ClipBindingConstant") or {}).get("genericBindings", []):
            if (isinstance(binding, dict) and binding.get("customType") == MATERIAL_BINDING
                    and (int(binding.get("attribute", 0)) & 0x0FFFFFFF) not in others
                    and (hashes is None or binding.get("path") in hashes)):
                return True
    return False


def _streams(count, channels, sizes, data_size):
    """(strides, starts) of the vertex streams with these format sizes, or None when the channels do not fit them.

    Every channel needs a known format, every stream its channels packed one
    after another as Unity writes them, and the vertex data every stream.
    """
    streams = {}
    for channel in channels:
        dimension = channel.get("dimension", 0)
        if not dimension:
            continue
        fmt, stream = channel.get("format"), channel.get("stream")
        if (type(fmt) is not int or not 0 <= fmt < len(sizes) or type(dimension) is not int or not 1 <= dimension <= 4
                or type(stream) is not int or not 0 <= stream < 4):
            return None
        streams.setdefault(stream, []).append((channel.get("offset"), dimension * sizes[fmt]))
    strides, starts, used, end = {}, {}, 0, 0
    for stream in sorted(streams):
        stride = 0
        for offset, size in sorted(streams[stream]):
            if offset != stride:
                return None
            stride += size
        starts[stream], strides[stream] = end, stride
        used = end + count * stride
        end = (used + 15) & ~15
    if streams and not used <= data_size <= end:
        return None
    return strides, starts


def _vertex_layout(obj, tree):
    """(count, channels, strides, starts, sizes) with the vertex format sizes of the mesh's Unity version.

    ValueError unless the file is little-endian Unity 2018 or later (earlier
    versions number the channels differently) and the channels fit those
    sizes (see _streams). When the other numbering fits the data too but puts
    a stream elsewhere, the declared version alone decides where UV0 is, so
    the layout is refused as well.
    """
    assets = obj.assets_file
    version = tuple(getattr(assets, "version", ()) or ())
    header = getattr(assets, "header", None)
    if not version or version[0] < 2018 or getattr(header, "endian", "<") != "<":
        raise ValueError(VERTEX_LAYOUT)
    sizes, other = FORMAT_BYTES_2017, FORMAT_BYTES_2019
    if version[0] >= 2019:
        sizes, other = other, sizes
    data = tree.get("m_VertexData", {})
    count, channels = data.get("m_VertexCount", 0), data.get("m_Channels", [])
    data_size = len(bytes(data.get("m_DataSize", b"")))
    layout = _streams(count, channels, sizes, data_size)
    if layout is None:
        raise ValueError(VERTEX_LAYOUT)
    alternative = _streams(count, channels, other, data_size)
    if alternative is not None and alternative != layout:
        raise ValueError(VERTEX_LAYOUT)
    return count, channels, *layout, sizes


def _footprint(mesh):
    """UV0 and every triangle of a mesh, read with its own Unity version's vertex format sizes.

    ValueError when that cannot be done exactly: a streamed or compressed
    mesh, an unknown layout, UV0 that is not Float32 or Float16, or a
    triangle with a UV0 coordinate beyond UV_FOOTPRINT_LIMIT.
    """
    from costume_part_transplant import ATTR_UV0, submesh_triangles
    tree = mesh.read_typetree()
    if tree.get("m_StreamData", {}).get("size", 0):
        raise ValueError(VERTEX_LAYOUT)
    if any(isinstance(value, dict) and value.get("m_NumItems", 0) for value in tree.get("m_CompressedMesh", {}).values()):
        raise ValueError(VERTEX_LAYOUT)
    count, channels, strides, starts, _ = _vertex_layout(mesh, tree)
    faces = np.concatenate(submesh_triangles(tree) or [np.empty((0, 3), np.int64)])
    if len(faces) and (faces.min() < 0 or faces.max() >= count):
        raise ValueError(VERTEX_LAYOUT)
    channel = channels[ATTR_UV0] if ATTR_UV0 < len(channels) else {}
    if not channel.get("dimension", 0):
        if len(faces):
            raise ValueError(VERTEX_LAYOUT)
        return np.zeros((count, 2)), faces
    if channel.get("format") not in (0, 1) or channel["dimension"] < 2:
        raise ValueError(VERTEX_LAYOUT)
    width = 4 if channel["format"] == 0 else 2
    stream, offset = channel["stream"], channel["offset"]
    raw = np.frombuffer(bytes(tree["m_VertexData"]["m_DataSize"]), np.uint8)
    block = raw[starts[stream]:starts[stream] + count * strides[stream]].reshape(count, strides[stream])
    uv = block[:, offset:offset + 2 * width].copy().view("<f4" if width == 4 else "<f2").reshape(count, 2)
    uv = uv.astype(np.float64)
    if not np.isfinite(uv).all() or (len(faces) and np.abs(uv[faces.ravel()]).max() > UV_FOOTPRINT_LIMIT):
        raise ValueError(VERTEX_LAYOUT)
    return uv, faces


def _owner_script(owner, tree):
    """{path ID: MonoScript} for a MonoBehaviour's m_Script, dereferenced from the owner's own file.

    graft_game_compat looks a script up by path ID in the objects it is given.
    A component in another serialized file of the bundle names a script of
    its own file, which the costume file's objects do not hold.
    """
    from UnityPy.classes import PPtr
    pointer = tree.get("m_Script")
    try:
        script = PPtr(m_FileID=pointer["m_FileID"], m_PathID=pointer["m_PathID"], assetsfile=owner.assets_file).deref()
    except (TypeError, ValueError, KeyError, FileNotFoundError, IndexError):
        return {}
    return {pointer["m_PathID"]: script} if script is not None else {}


def _pptr_animation(tree):
    """Whether an AnimationClip sets object references, such as a renderer's materials."""
    constant = tree.get("m_ClipBindingConstant") or {}
    return bool(tree.get("m_PPtrCurves") or constant.get("pptrCurveMapping")
                or any(isinstance(binding, dict) and binding.get("isPPtrCurve")
                       for binding in constant.get("genericBindings", [])))


def _binders(local, trees, material):
    """Objects (with their trees) that can draw or assign a material, by the graft's sharing rule.

    The two verified lighting controllers only set uniforms on the materials
    they list. The second value says what still lists an unbound material.
    ``trees`` covers every serialized file of the opened bundle; another
    bundle that names the material cannot be seen from here.
    """
    from graft_game_compat import _MATERIAL_CONTROLLERS, _pointers, _refers_to, _script_class
    result, listed = [], "unreferenced"
    for owner, tree in trees:
        if owner is material:
            continue
        if (owner.type.name == "MonoBehaviour"
                and _script_class(_owner_script(owner, tree), owner, tree) in _MATERIAL_CONTROLLERS):
            if any(_refers_to(owner, pointer, material) for pointer in _pointers(tree.get("materials"))):
                listed = "lightingOnly"
            tree = {key: value for key, value in tree.items() if key != "materials"}
        if any(_refers_to(owner, pointer, material) for pointer in _pointers(tree)):
            result.append((owner, tree))
    # SIFAS loads a costume bundle's member prefab by name. A container entry
    # for anything else only makes it loadable; nothing draws it from there.
    for owner in local.values():
        if owner.type.name == "AssetBundle" and not result and listed == "unreferenced":
            entries = [entry[1] if isinstance(entry, (list, tuple)) else entry.get("second", {})
                       for entry in owner.read_typetree().get("m_Container", [])]
            if any(_refers_to(owner, entry.get("asset"), material) for entry in entries):
                listed = "containerOnly"
    return result, listed


def _filter_mesh(local, trees, renderer, tree):
    """m_Mesh of the one MeshFilter on a MeshRenderer's GameObject, {} for none, or None when unclear.

    The GameObject's component list says what it holds. A MeshFilter object
    that names the GameObject outside that list, a second MeshFilter, a
    renderer missing from the list, or any component besides the transform,
    the renderer and the MeshFilter leaves the drawn mesh unknown: a MeshRenderer
    also draws what a TextMesh or a script inserts.
    """
    from graft_game_compat import _refers_to
    pointer = tree.get("m_GameObject", {})
    game = local.get(pointer.get("m_PathID")) if pointer.get("m_FileID", 0) == 0 else None
    if game is None or game.type.name != "GameObject":
        return None
    listed = []
    for entry in game.read_typetree().get("m_Component", []):
        reference = entry.get("component", entry.get("second")) if isinstance(entry, dict) else entry[-1]
        if not isinstance(reference, dict) or not reference.get("m_PathID"):
            continue
        component = local.get(reference["m_PathID"]) if reference.get("m_FileID", 0) == 0 else None
        if component is None or component.type.name not in MESH_FILTER_PARTS:
            return None
        listed.append(component)
    filters = [obj for obj in listed if obj.type.name == "MeshFilter"]
    claims = [obj for obj, other in trees
              if obj.type.name == "MeshFilter" and _refers_to(obj, other.get("m_GameObject"), game)]
    if (not any(obj is renderer for obj in listed) or len(filters) > 1
            or any(obj.type.name == "MeshRenderer" and obj is not renderer for obj in listed)
            or {id(obj) for obj in claims} != {id(obj) for obj in filters}):
        return None
    return filters[0].read_typetree().get("m_Mesh", {}) if filters else {}


def _drawn_mesh(local, trees, renderer, mesh):
    """The local Mesh whose own UV0 is all this renderer samples.

    None when it draws no mesh; False when that cannot be known here.
    """
    from graft_game_compat import head_material_binding
    if renderer.type.name not in ("SkinnedMeshRenderer", "MeshRenderer") or local.get(renderer.path_id) is not renderer:
        return False  # Another serialized file looks its mesh up there.
    # A component that holds the renderer, or a script that holds its
    # GameObject or Transform, can give it another material or mesh.
    if _material_can_change(trees, renderer):
        return False
    tree = renderer.read_typetree()
    # Additional vertex streams override or add to the mesh's own vertex
    # attributes, UV0 included.
    if any(isinstance(value, dict) and value.get("m_PathID") for key, value in tree.items() if "VertexStream" in key):
        return False
    if renderer.type.name == "SkinnedMeshRenderer":
        pointer = tree.get("m_Mesh", {})
    else:
        pointer = _filter_mesh(local, trees, renderer, tree)
        if pointer is None:
            return False
    # The moved mesh changes under a renderer that shares it. A merged head
    # draws BodyPartManager.headMaterial and facial meshes from other bundles.
    try:
        if head_material_binding(local, renderer):
            return False
    except ValueError:
        return False  # Below headAll, with a headMaterial outside the costume.
    if not pointer.get("m_PathID"):
        return None
    drawn = local.get(pointer["m_PathID"]) if pointer.get("m_FileID", 0) == 0 else None
    if drawn is None or drawn.type.name != "Mesh" or drawn is mesh:
        return False
    return drawn


def _head(binders, material):
    """Whether the client draws this material as the head (headMaterial, or a merged head's renderer).

    Scripts and hierarchies are read from each owner's own serialized file.
    """
    from graft_game_compat import _refers_to, _script_identity, head_material_binding
    for owner, tree in binders:
        if owner.type.name == "MonoBehaviour":
            if (_script_identity(_owner_script(owner, tree), owner, tree) == BODY_PART_MANAGER
                    and _refers_to(owner, tree.get("headMaterial"), material)):
                return True
        elif owner.type.name in ("SkinnedMeshRenderer", "MeshRenderer"):
            try:
                if head_material_binding(owner.assets_file.objects, owner):
                    return True
            except ValueError:
                return True  # Below headAll, with a headMaterial outside the costume.
    return False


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
    from graft_game_compat import _pointers, _reference_trees, _refers_to, head_material_binding
    local = {obj.path_id: obj for (index, _), obj in objects.items() if index == file}
    if head_material_binding(local, renderer):
        raise ValueError("Open a Body or accessory texture for UV enlargement.")
    # Objects in another serialized file of this bundle can name these assets
    # through external pointers.
    trees = _reference_trees(local) + _reference_trees({key: obj for key, obj in objects.items() if key[0] != file})
    # The moved UVs change every other renderer or component that uses this mesh.
    if any(owner is not renderer and any(_refers_to(owner, pointer, mesh) for pointer in _pointers(tree))
           for owner, tree in trees):
        raise ValueError(SHARED_MESH)
    tree = material.read_typetree()
    try:
        _verify_member(MaterialSource(str(tree.get("m_Name", "Material")), tree, local, material))
    except AtlasCompatibilityError as error:
        raise AtlasCompatibilityError(MEMBER_SHADER) from error
    keywords = str(tree.get("m_ShaderKeywords", "")).split()
    if "_CHEEK_ON" in keywords or "_EMISSIVE_ON" in keywords:
        raise ValueError("UV enlargement cannot preserve this material's cheek or emissive mapping.")
    envs = _pairs(tree, "m_TexEnvs")
    if len(_tex_entries(tree)) != len(envs):
        # A repeated slot name leaves open which texture the client draws.
        raise ValueError("UV enlargement requires one local SIFAS material.")
    maps, map_slots = {}, {}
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
        if not _plain(env) or _saved_transform(tree):
            raise ValueError("UV enlargement requires material textures with ordinary UV scale and offset.")
        touched_slots.add(slot)
        maps.setdefault(obj.path_id, (slot, obj, _texture_key(obj)))
        map_slots.setdefault(obj.path_id, set()).add(slot)
    main = envs.get("_MainTex", {}).get("m_Texture", {})
    if (not maps or main.get("m_PathID") not in maps or texture != dict(identity, id=str(main["m_PathID"]))):
        raise ValueError("Select faces on this material's original main texture.")
    # The member_inputs table describes the game's own AS/Member shader only.
    # With a shader stored in the costume, any slot may be sampled.
    sampled = set(member_inputs(keywords)) if _member_shader(material, tree) else None
    # Maps that only a slot this shader never samples reads (a MatCap mask
    # without _MATCAP_ON). Rewriting them is optional for the Body itself.
    optional = {path_id for path_id, slots in map_slots.items() if sampled is not None and not slots & sampled}

    def hits(owner, entries):
        # Any pointer that resolves to a map, also through an external entry
        # that names this file. Every entry counts when a slot name repeats.
        return [(slot, env) for slot, env in entries
                if any(_refers_to(owner, env.get("m_Texture"), item[1]) for item in maps.values())]

    # Slots the shader never reads for these keywords cannot show the moved
    # texels. A MatCap is looked up by view normal across its whole texture.
    reads = [slot for slot, _ in hits(material, _tex_entries(tree)) if slot not in touched_slots]
    if reads and sampled is None:
        raise ValueError(UNVERIFIED_SHADER)
    if any(slot in sampled for slot in reads):
        raise ValueError(SHARED_MATCAP)
    # Whatever else draws the selected material shows the moved texels: a
    # renderer of any kind, the merged head through BodyPartManager.headMaterial,
    # an animation that assigns it, or any other built-in object such as a
    # projector. A script that only holds it is left as before.
    holders = [(owner, other) for owner, other in _binders(local, trees, material)[0] if owner is not renderer]
    if any(owner.type.name.endswith("Renderer") for owner, _ in holders):
        raise ValueError("The selected material is shared by another renderer.")
    if _head(holders, material):
        raise ValueError(SHARED_HEAD)
    if any(owner.type.name == "AnimationClip" for owner, _ in holders):
        raise ValueError(SHARED_REFERENCE)
    if any(owner.type.name != "MonoBehaviour" for owner, _ in holders):
        raise ValueError(SHARED_OBJECT)
    # A UI graphic draws its material on a canvas quad that spans the texture.
    if any(_ui_graphic(owner, other, trees) for owner, other in holders):
        raise ValueError(SHARED_UI)
    # TextMeshPro, or any script beside a renderer, can draw it with that renderer.
    if any(_renderer_script(owner, other, trees) for owner, other in holders):
        raise ValueError(SHARED_OBJECT)
    # The selected renderer must keep drawing the material whose maps are
    # rewritten. A component that holds it, a script that holds its
    # GameObject or Transform, or an animation that sets object references
    # (a material swap), can give it another material.
    if _material_can_change(trees, renderer):
        raise ValueError(SWITCHED_MATERIAL)
    if any(owner.type.name == "AnimationClip" and _pptr_animation(other) for owner, other in trees):
        raise ValueError(SWITCHED_MATERIAL)
    others = [(obj, other) for obj, other in trees if obj.type.name == "Material" and obj is not material]
    binders_of = {}

    def binders(obj):
        if id(obj) not in binders_of:
            binders_of[id(obj)] = _binders(local, trees, obj)
        return binders_of[id(obj)]

    # A float curve on a material's texture scale or offset moves where a
    # renderer's faces sample, so kept faces or another part that draws these
    # maps could reach the moved texels.
    drawing = [renderer] + [owner for obj, other in others if hits(obj, _tex_entries(other))
                            for owner, _ in binders(obj)[0] if owner.type.name.endswith("Renderer")]
    if _uv_animated(trees, drawing):
        raise ValueError(ANIMATED_UV)
    # Anything but a material that points at a map reads it directly: a
    # sprite, a light cookie, a font page or a script's texture field. A
    # Shader binds a texture to its materials through m_NonModifiableTextures;
    # one that cannot be read may name any map.
    direct = [(obj, [pointer for pointer in _pointers(other) if pointer.get("m_PathID") in maps])
              for obj, other in trees if obj.type.name != "Material"]
    for obj in objects.values():
        if obj.type.name == "Shader":
            try:
                direct.append((obj, [pointer for pointer in _pointers(obj.read_typetree())
                                     if pointer.get("m_PathID") in maps]))
            except Exception:  # noqa: BLE001 - unreadable shader data
                direct.append((obj, None))
    animated = any(obj.type.name == "AnimationClip" for obj in objects.values())

    def classify():
        reserved, report, refused = {}, {"ignoredMaterials": [], "protectedMaterials": [], "skippedSlots": []}, []
        for obj, other in others:
            entries = _tex_entries(other)
            shared = hits(obj, entries)
            if not shared:
                continue
            drawers, listed = binders(obj)
            inputs = _inputs(obj, other) if local.get(obj.path_id) is obj else None
            shared = [(slot, env) for slot, env in shared if inputs is None or slot in inputs]
            name = str(other.get("m_Name", obj.path_id))
            if not drawers or not shared:
                # Nothing draws this material, or its shader never reads these
                # slots: the rewritten texels cannot change how it looks.
                report["ignoredMaterials"].append({"name": name, "reason": listed if not drawers else "unsampled"})
                continue
            # Another drawn AS/Member surface samples these textures by plain UV0
            # (its other sampled slots too: they share one UV transform). Its
            # footprint is reserved like the kept faces and stays unchanged.
            surfaces = None
            if (inputs is not None and not animated and all(slot in SLOTS for slot, _ in shared)
                    and all(_plain(env) for slot, env in entries if slot in inputs) and not _saved_transform(other)):
                drawn = [_drawn_mesh(local, trees, owner, mesh) for owner, _ in drawers]
                if all(item is not False for item in drawn):
                    try:
                        surfaces = [_footprint(item) for item in drawn if item is not None]
                    except ValueError:
                        pass  # The mesh's UV0 cannot be read exactly.
            textures = {env["m_Texture"]["m_PathID"] for _, env in shared}
            if surfaces is None:
                if _head(drawers, obj):
                    message = SHARED_HEAD
                elif any(owner.type.name.endswith("Renderer") for owner, _ in drawers):
                    message = SHARED_SURFACE
                elif any(owner.type.name == "MonoBehaviour" and _ui_graphic(owner, tree, trees)
                         for owner, tree in drawers):
                    message = SHARED_UI
                else:
                    message = SHARED_REFERENCE
                refused.append((message, textures))
                continue
            for path_id in textures:
                reserved.setdefault(path_id, []).extend(surfaces)
            report["protectedMaterials"].append(name)
        for obj, pointers in direct:
            textures = {item[1].path_id for item in maps.values()
                        if pointers is None or any(_refers_to(obj, pointer, item[1]) for pointer in pointers)}
            if textures:
                refused.append((SHARED_OBJECT, textures))
        return reserved, report, refused

    reserved, report, refused = classify()
    if refused and all(textures <= optional for _, textures in refused):
        # Only maps the Body never samples stand in the way. Leave them as
        # they are for the surfaces that draw them instead of rewriting them.
        skipped = set().union(*(textures for _, textures in refused))
        slots = sorted(slot for path_id in skipped for slot in map_slots[path_id])
        for path_id in skipped:
            del maps[path_id]
        reserved, report, refused = classify()
        report["skippedSlots"] = slots
    if refused:
        raise ValueError(next((message for message, textures in refused if not textures <= optional), refused[0][0]))
    return list(maps.values()), reserved, report


def _placement(uv, selected, kept, maps, scale, budget, reserved=None):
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
    for _, obj, key in maps:
        w, h, _, _, _, sampler, _ = key
        mask = _triangle_texels(uv, kept, w, h, sampler[0] != 0, sampler[-2:], budget)
        # Other drawn surfaces that sample this texture keep their texels too.
        mask |= _reserved_texels({"surfaces": (reserved or {}).get(obj.path_id, ())}, w, h,
                                 sampler[0] != 0, sampler[-2:], budget)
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


def _patch_level(image, source, uv, moved, selected, kept, transform, sampler, budget, detail, color, *, preserve_edges,
                 smooth_edges, reserved=()):
    width, height = image.size
    old = np.asarray(image)
    footprint = _triangle_texels(moved, selected, width, height, sampler[0] != 0, sampler[-2:], budget)
    occupied = _triangle_texels(uv, kept, width, height, sampler[0] != 0, sampler[-2:], budget)
    occupied |= _reserved_texels({"surfaces": reserved}, width, height, sampler[0] != 0, sampler[-2:], budget)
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
    # The atlas flattener copies vertex rows with costume_part_transplant's
    # format sizes, which are Unity 2019's. Refuse a layout it would misread.
    from costume_part_transplant import FMT_BYTES
    _, channels, _, _, sizes = _vertex_layout(mesh, tree)
    if any(channel.get("dimension") and FMT_BYTES.get(channel["format"]) != sizes[channel["format"]]
           for channel in channels):
        raise ValueError(VERTEX_LAYOUT)
    maps, reserved, report = _materials(record, operation["texture"])
    max_bytes = sum(item[2][0] * item[2][1] * 4 for item in maps)
    if max_bytes > 128 * 1024 * 1024:
        raise ValueError("The texture maps exceed the UV enlargement memory limit.")
    selected_mask = np.zeros(len(faces), bool)
    selected_mask[operation["faces"]] = True
    faces = np.asarray(faces, dtype=np.int64)
    kept, selected = faces[~selected_mask], faces[selected_mask]
    budget = [100_000_000]
    transform = _placement(uv, selected, kept, maps, operation["scale"], budget, reserved)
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
                                              smooth_edges=smooth_edges, reserved=reserved.get(obj.path_id, ()))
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
            "updatedSlots": written, "sharedMipTexels": shared_mips, **report}
