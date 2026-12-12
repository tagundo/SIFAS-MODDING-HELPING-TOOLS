"""A saved UV copy keeps the other faces, material inputs and original file."""
from copy import copy, deepcopy
from pathlib import Path
import re
import secrets
import tempfile
import zlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
import UnityPy
from UnityPy.enums import ClassIDType
from UnityPy.files.SerializedFile import FileIdentifier
from UnityPy.helpers.Tpk import get_typetree_node

import costume_part_transplant as part
import graft_texture_atlas
from test_graft_shared_assets import add_component
from test_graft_uv_texture_upscale import native_fixture
from test_graft_uv_reuse import linear_sample
from viewer_scene_fixture import _copy_typetree, _defaults
from webtools.core import model_edits, model_viewer, viewer_mesh_tools, viewer_uv_move


# The game's AS/Member shader, named by its external identity like every
# SIFAS costume does. External entry 1 of the fixture file; the fixture's own
# Shader object named AS/Member stays as a stand-in stored in the costume.
MEMBER_SHADER = graft_texture_atlas._MEMBER_EXTERNAL
LOCAL_SHADER = 18


def fixture():
    env, _, mesh, mat = native_fixture(128, 64, (10, 30, 80, 255), (60, 15, 0, 255))
    assert not mat.assets_file.externals
    mat.assets_file.externals.append(archive_external(MEMBER_SHADER[0]))
    tree = mesh.read_typetree()
    count, channels, strides, starts, _ = part.stream_layout(tree)
    data = np.frombuffer(bytearray(tree["m_VertexData"]["m_DataSize"]), np.uint8)
    uv = np.tile([(0.125, .125), (.25, .125), (.125, .25)], (count // 3, 1))
    part.write_attr(data, uv, part.ATTR_UV0, channels, strides, starts, count)
    tree["m_VertexData"]["m_DataSize"] = data.tobytes()
    # Face 1 shares a vertex with face 0; face 2 overlaps it in UV space.
    tree["m_IndexBuffer"] = np.array([0, 1, 2, 0, 4, 5, 6, 7, 8], dtype="<u2").tobytes()
    tree["m_SubMeshes"][0].update(firstByte=0, indexCount=9, baseVertex=0, firstVertex=0, vertexCount=9)
    mesh.save_typetree(tree)
    material = mat.read_typetree()
    assert material["m_Shader"] == pointer(LOCAL_SHADER)
    material["m_Shader"] = pointer(MEMBER_SHADER[1], 1)
    material["m_ShaderKeywords"] += " _MATCAP_ON"
    main, rim = map(lambda p: p[1], material["m_SavedProperties"]["m_TexEnvs"][:2])
    for slot, template, path_id, first in (("_MainTex", main, 14, 70), ("_RimlightTex", rim, 10000, 110),
                                           ("_MatcapMaskTex", rim, 10001, 30), ("_MatcapTex", main, 10002, 170)):
        env_copy = deepcopy(template)
        pixels = next(obj for obj in env.objects if obj.path_id == template["m_Texture"]["m_PathID"])
        tex = pixels.read_typetree()
        size = tex["m_Width"]
        tex["m_Name"] = slot
        image = np.zeros((size, size, 4), dtype=np.uint8)
        image[..., :3] = [first, first + 1, first + 2]
        image[..., 3] = 255
        image[size // 8:size // 4, size // 8:size // 4, :3] = [first + 20, first + 21, first + 22]
        tex["image data"] = image.tobytes()
        if path_id == pixels.path_id:
            tex["m_TextureSettings"]["m_FilterMode"] = 1
            pixels.save_typetree(tex)
        else:
            part._make_object(mat.assets_file, pixels, path_id, tex)
            env_copy["m_Texture"]["m_PathID"] = path_id
            material["m_SavedProperties"]["m_TexEnvs"].append((slot, env_copy))
    mat.save_typetree(material)
    return env.file.save(packer="lz4"), mesh.path_id, main["m_Texture"]["m_PathID"]


def edited(raw, *changes):
    env = UnityPy.load(raw)
    objects = {obj.path_id: obj for obj in env.objects}
    renderer = next(obj for obj in env.objects if obj.type.name == "SkinnedMeshRenderer")
    tree = renderer.read_typetree()
    body = (renderer, objects[tree["m_Mesh"]["m_PathID"]], objects[tree["m_Materials"][0]["m_PathID"]])
    for change in changes:
        change(objects, *body)
        objects = {obj.path_id: obj for obj in env.objects}
    return env.file.save(packer="original")


def slot(name, path_id, scale=1., file_id=0):
    return name, {"m_Texture": {"m_FileID": file_id, "m_PathID": path_id},
                  "m_Scale": {"x": scale, "y": scale}, "m_Offset": {"x": 0., "y": 0.}}


def retextured(material, keywords, slots):
    tree = material.read_typetree()
    if keywords is not None:
        tree["m_ShaderKeywords"] = keywords
    tree["m_SavedProperties"]["m_TexEnvs"] = list(dict(tree["m_SavedProperties"]["m_TexEnvs"] + list(slots)).items())
    return tree


def body_material(keywords=None, *slots):
    def change(objects, renderer, mesh, material):
        material.save_typetree(retextured(material, keywords, slots))
    return change


def material_copy(path_id, keywords=None, *slots):
    """Another material whose texture slots start as the Body's own."""
    def change(objects, renderer, mesh, material):
        tree = dict(retextured(material, keywords, slots), m_Name="copy")
        part._make_object(material.assets_file, material, path_id, tree)
    return change


SECOND_UV = np.array([(.3125, .0625), (.9375, .0625), (.3125, .6875)])


def second_surface(material_id):
    """A second SkinnedMeshRenderer whose own mesh samples SECOND_UV."""
    def change(objects, renderer, mesh, material):
        tree = mesh.read_typetree()
        count, channels, strides, starts, _ = part.stream_layout(tree)
        data = np.frombuffer(bytearray(tree["m_VertexData"]["m_DataSize"]), np.uint8)
        part.write_attr(data, np.tile(SECOND_UV, (count // 3, 1)), part.ATTR_UV0, channels, strides, starts, count)
        tree.update(m_Name="second", m_VertexData=dict(tree["m_VertexData"], m_DataSize=data.tobytes()))
        part._make_object(mesh.assets_file, mesh, 20001, tree)
        smr = renderer.read_typetree()
        smr.update(m_Mesh={"m_FileID": 0, "m_PathID": 20001}, m_Materials=[{"m_FileID": 0, "m_PathID": material_id}])
        part._make_object(renderer.assets_file, renderer, 20002, smr)
    return change


def unknown_shader(material_id):
    def change(objects, *_):
        tree = objects[material_id].read_typetree()
        tree["m_Shader"] = {"m_FileID": 0, "m_PathID": 0}
        objects[material_id].save_typetree(tree)
    return change


def script_binding(path_id):
    """A component that is neither a renderer nor a lighting controller points at the object."""
    def change(objects, *_):
        script = next(obj for obj in objects.values() if obj.type.name == "MonoBehaviour")
        tree = script.read_typetree()
        tree["scaleValues"][0]["target"] = {"m_FileID": 0, "m_PathID": path_id}
        script.save_typetree(tree)
    return change


def selected_mesh_user(objects, renderer, mesh, material):
    script_binding(mesh.path_id)(objects)


def container_entry(path_id):
    """The AssetBundle also lists the object by its own asset path."""
    def change(objects, *_):
        bundle = next(obj for obj in objects.values() if obj.type.name == "AssetBundle")
        tree = bundle.read_typetree()
        tree["m_Container"].append(("assets/fixtures/leftover.mat",
                                    {"preloadIndex": 0, "preloadSize": 0, "asset": {"m_FileID": 0, "m_PathID": path_id}}))
        bundle.save_typetree(tree)
    return change


def pointer(path_id, file_id=0):
    return {"m_FileID": file_id, "m_PathID": path_id}


def archive_external(name):
    """An external entry that names a serialized file of the same bundle."""
    external = FileIdentifier.__new__(FileIdentifier)
    external.temp_empty, external.guid, external.type = "", bytes(16), 0
    external.path = f"archive:/{name.lower()}/{name.lower()}"
    return external


def self_external(objects, renderer, mesh, material):
    """External entry 2 (after the shader bundle) names the costume's own serialized file."""
    sf = material.assets_file
    sf.externals.append(archive_external(next(key for key, value in sf.parent.files.items() if value is sf)))


def repeated_slots(path_id, *slots, first=False):
    """Repeat slot names the material already lists, before or after its own entries."""
    def change(objects, *_):
        tree = objects[path_id].read_typetree()
        entries = tree["m_SavedProperties"]["m_TexEnvs"]
        tree["m_SavedProperties"]["m_TexEnvs"] = list(slots) + entries if first else entries + list(slots)
        objects[path_id].save_typetree(tree)
    return change


def uv_mesh(path_id, uv):
    """A copy of the Body mesh, under its own path ID, whose UV0 is uv repeated."""
    def change(objects, renderer, mesh, material):
        tree = mesh.read_typetree()
        count, channels, strides, starts, _ = part.stream_layout(tree)
        data = np.frombuffer(bytearray(tree["m_VertexData"]["m_DataSize"]), np.uint8)
        values = np.tile(uv, (count // len(uv) + 1, 1))[:count]
        part.write_attr(data, values, part.ATTR_UV0, channels, strides, starts, count)
        tree.update(m_Name=f"mesh{path_id}", m_VertexData=dict(tree["m_VertexData"], m_DataSize=data.tobytes()))
        part._make_object(mesh.assets_file, mesh, path_id, tree)
    return change


def add_typed(sf, kind, path_id, **fields):
    """Add an object of a class the fixture lacks, with Unity's own type tree for it."""
    existing = next((obj for obj in sf.objects.values() if obj.type.name == kind), None)
    types = UnityPy.load(str(Path(__file__).parent / "fixtures/viewer_textured_triangle.unity"))
    reference = next(obj for obj in types.objects if obj.type.name == kind)
    tree = reference.read_typetree()
    tree.update(**fields)
    if existing is not None:
        return part._make_object(sf, existing, path_id, tree)
    template = copy(reference)
    template.type_id = len(sf.types)
    serialized = copy(reference.serialized_type)
    serialized.node = _copy_typetree(reference._get_typetree_node())
    for index, node in enumerate(serialized.node.traverse()):
        for field in ("m_TypeFlags", "m_MetaFlag", "m_RefTypeHash"):
            if getattr(node, field, None) is None:
                setattr(node, field, 0)
        if node.m_Index is None:
            node.m_Index = index
    template.serialized_type = serialized
    sf.types.append(serialized)
    return part._make_object(sf, template, path_id, tree)


POINT_IN_KEPT_FACE = np.array([(.15, .15)])


def builtin_defaults(node):
    """Default values for a type tree node; a pair is written as a tuple."""
    if node.m_Type in ("string", "TypelessData") or not node.m_Children or node.m_Children[0].m_Type == "Array":
        return _defaults(node)
    if node.m_Type == "pair":
        return tuple(builtin_defaults(child) for child in node.m_Children)
    return {child.m_Name: builtin_defaults(child) for child in node.m_Children}


def add_builtin(sf, class_id, path_id, edit=None, **fields):
    """Add a built-in Unity object of a class the fixture lacks, with Unity's own type tree for its version.

    edit(tree) can change nested fields before the object is written.
    """
    node = _copy_typetree(get_typetree_node(class_id, sf.version))
    for index, item in enumerate(node.traverse()):
        for field in ("m_TypeFlags", "m_MetaFlag", "m_RefTypeHash"):
            if getattr(item, field, None) is None:
                setattr(item, field, 0)
        if item.m_Index is None:
            item.m_Index = index
    template = copy(next(obj for obj in sf.objects.values() if obj.type.name == "Transform"))
    serialized = copy(template.serialized_type)
    serialized.class_id, serialized.node = class_id, node
    serialized.script_type_index, serialized.script_id, serialized.old_type_hash = -1, None, bytes(16)
    sf.types.append(serialized)
    template.type_id, template.serialized_type = len(sf.types) - 1, serialized
    template.class_id, template.type = class_id, ClassIDType(class_id)
    tree = dict(builtin_defaults(node), **fields)
    if edit is not None:
        edit(tree)
    return part._make_object(sf, template, path_id, tree)


def mesh_renderer(material_id, filters, *, streams=0, unlisted=(), text=False):
    """A MeshRenderer and the MeshFilters (with these meshes) its GameObject lists, plus MeshFilter
    objects that name the GameObject without being in its component list. With text, the GameObject
    also lists a TextMesh, whose glyph quad samples a rectangle of the material's _MainTex."""
    def change(objects, renderer, mesh, material):
        sf = renderer.assets_file
        template = objects[renderer.read_typetree()["m_GameObject"]["m_PathID"]]
        components = [20011, *range(20012, 20012 + len(filters))] + ([20018] if text else [])
        part._make_object(sf, template, 20010, dict(template.read_typetree(), m_Name="Shadow",
                          m_Component=[{"component": pointer(path_id)} for path_id in components]))
        add_typed(sf, "MeshRenderer", 20011, m_GameObject=pointer(20010), m_Materials=[pointer(material_id)],
                  m_AdditionalVertexStreams=pointer(streams))
        for index, mesh_id in enumerate(filters):
            add_typed(sf, "MeshFilter", 20012 + index, m_GameObject=pointer(20010), m_Mesh=pointer(mesh_id))
        for index, mesh_id in enumerate(unlisted):
            add_typed(sf, "MeshFilter", 20016 + index, m_GameObject=pointer(20010), m_Mesh=pointer(mesh_id))
        if text:
            # A MeshRenderer also draws the quads a TextMesh inserts; each samples
            # its glyph's CharacterInfo.uv rectangle.
            glyph = {"index": 65, "uv": {"x": .5, "y": .5, "width": .25, "height": .25}, "advance": 1.,
                     "flipped": False, "vert": {"x": 0., "y": 0., "width": 1., "height": -1.}}
            add_builtin(sf, 128, 20019, m_Name="label", m_FontSize=10., m_LineSpacing=10., m_CharacterRects=[glyph])
            add_builtin(sf, 102, 20018, m_GameObject=pointer(20010), m_Text="A", m_CharacterSize=1.,
                        m_Font=pointer(20019))
    return change


def head_material(path_id=None):
    """BodyPartManager.headMaterial names this material (by default the Body's own)."""
    def change(objects, renderer, mesh, material):
        add_component(SimpleNamespace(objects=list(objects.values())), 20030, "BodyPartManager",
                      {"headMaterial": pointer(path_id or material.path_id)}, namespace="LLAS.Components.Members")
    return change


def second_file(raw, material_id, holder="renderer"):
    """The bundle with a second serialized file (a copy of this one) that names this file's material.

    By default the copy's Body renderer draws it. A "head" holder is a
    BodyPartManager whose headMaterial it is, a "lighting" holder a
    LiveCoreMemberAmbient that lists it. Each script is the second file's own.
    """
    first, second = UnityPy.load(raw), UnityPy.load(raw)
    name = next(key for key in first.file.files if not key.endswith(".resS"))
    other = second.file.files[name]
    other.externals.append(archive_external(name))
    external = pointer(material_id, len(other.externals))
    if holder == "head":
        add_component(SimpleNamespace(objects=list(other.objects.values())), 20030, "BodyPartManager",
                      {"headMaterial": external}, namespace="LLAS.Components.Members")
    elif holder == "lighting":
        add_component(SimpleNamespace(objects=list(other.objects.values())), 20030, "LiveCoreMemberAmbient",
                      {"materials": [external]})
    else:
        renderer = next(obj for obj in other.objects.values() if obj.type.name == "SkinnedMeshRenderer")
        tree = renderer.read_typetree()
        tree["m_Materials"] = [external]
        renderer.save_typetree(tree)
    for path_id in [path_id for path_id, obj in other.objects.items() if obj.type.name == "AssetBundle"]:
        del other.objects[path_id]
    first.file.files["CAB-" + "0123456789abcdef" * 2] = other
    other.parent = first.file
    return first.file.save(packer="original")


def builtin(class_id, path_id, edit=None, **fields):
    """Add a built-in Unity object; edit(tree, renderer, material) fills fields that name fixture objects."""
    def change(objects, renderer, mesh, material):
        add_builtin(material.assets_file, class_id, path_id,
                    edit and (lambda tree: edit(tree, renderer, material)), **fields)
    return change


def material_swap(path, class_id, material_id=None):
    """An AnimationClip whose PPtr curve sets a renderer's first material (by default the Body material)."""
    def edit(tree, renderer, material):
        value = pointer(material_id or material.path_id)
        attribute = "m_Materials.Array.data[0]"
        tree["m_PPtrCurves"] = [{"curve": [{"time": 0., "value": value}], "attribute": attribute, "path": path,
                                 "classID": class_id, "script": pointer(0)}]
        binding = {"path": zlib.crc32(path.encode()), "attribute": zlib.crc32(attribute.encode()), "script": pointer(0),
                   "typeID": class_id, "customType": 0, "isPPtrCurve": 1}
        tree["m_ClipBindingConstant"] = {"genericBindings": [binding], "pptrCurveMapping": [value]}
    return builtin(74, 20060, edit, m_Name="swap", m_SampleRate=60.)


def body_record(raw, mesh_id):
    env, records = viewer_mesh_tools._mesh_records(raw, 0)
    return env, next(record for record in records if record[0]["id"] == str(mesh_id) and record[0]["file"] == 0)


def uses_shader(path_id, shader):
    """The material's shader is this pointer (the fixture's local AS/Member stand-in, by default)."""
    def change(objects, *_):
        tree = objects[path_id].read_typetree()
        tree["m_Shader"] = shader
        objects[path_id].save_typetree(tree)
    return change


def body_uses_shader(shader):
    return lambda objects, renderer, mesh, material: uses_shader(material.path_id, shader)(objects)


def shader_binds(path_id):
    """The fixture's Shader object binds _MainTex to this texture through m_NonModifiableTextures."""
    def change(objects, *_):
        tree = objects[LOCAL_SHADER].read_typetree()
        tree["m_NonModifiableTextures"] = [("_MainTex", pointer(path_id))]
        objects[LOCAL_SHADER].save_typetree(tree)
    return change


def uv_transform_curve(path, attribute="material._MainTex_ST.z", mecanim=False):
    """An AnimationClip with a float curve on a renderer's material property, legacy or as a Mecanim binding."""
    def edit(tree, renderer, material):
        if mecanim:
            name, lane = attribute.removeprefix("material.").rsplit(".", 1)
            hashed = (zlib.crc32(name.encode()) & 0x0FFFFFFF) | ("xyzw".index(lane) << 28)
            binding = {"path": zlib.crc32(path.encode()), "attribute": hashed, "script": pointer(0), "typeID": 137,
                       "customType": 22, "isPPtrCurve": 0}
            tree["m_ClipBindingConstant"] = {"genericBindings": [binding], "pptrCurveMapping": []}
            return
        key = {"time": 0., "value": .5, "inSlope": 0., "outSlope": 0., "weightedMode": 0, "inWeight": 1 / 3,
               "outWeight": 1 / 3}
        tree["m_Legacy"] = True
        tree["m_FloatCurves"] = [{"curve": {"m_Curve": [key], "m_PreInfinity": 2, "m_PostInfinity": 2,
                                            "m_RotationOrder": 4},
                                  "attribute": attribute, "path": path, "classID": 137, "script": pointer(0)}]
    return builtin(74, 20080, edit, m_Name="scroll", m_SampleRate=60.)


def ui_component(material_id=None, *, assembly="UnityEngine.UI.dll", namespace="UnityEngine.UI", canvas=False):
    """A MonoBehaviour on the root GameObject whose m_Material is this material (by default the Body's).

    Its script is in this assembly; with canvas, a CanvasRenderer names the same GameObject.
    """
    def change(objects, renderer, mesh, material):
        root = next(obj for obj in objects.values() if obj.type.name == "MonoBehaviour").read_typetree()["m_GameObject"]
        component = add_component(SimpleNamespace(objects=list(objects.values())), 20090, "Image",
                                  {"m_Material": pointer(material_id or material.path_id)}, namespace=namespace)
        script = component.assets_file.objects[20091]
        script.save_typetree(dict(script.read_typetree(), m_AssemblyName=assembly))
        if canvas:
            add_builtin(component.assets_file, 222, 20092, m_GameObject=root)
    return change


def own_game_object(renderer_id, name):
    """Move a renderer onto a new GameObject of this name below the root."""
    def change(objects, renderer, mesh, material):
        moved = objects[renderer_id]
        tree = moved.read_typetree()
        game, transform = objects[tree["m_GameObject"]["m_PathID"]], objects[renderer.read_typetree()["m_GameObject"]["m_PathID"]]
        transform = next(obj for obj in objects.values() if obj.type.name == "Transform"
                         and obj.read_typetree()["m_GameObject"]["m_PathID"] == transform.path_id)
        part._make_object(game.assets_file, game, 20100, dict(game.read_typetree(), m_Name=name,
                          m_Component=[{"component": pointer(20101)}, {"component": pointer(renderer_id)}]))
        part._make_object(transform.assets_file, transform, 20101, dict(transform.read_typetree(),
                          m_GameObject=pointer(20100), m_Children=[]))
        moved.save_typetree(dict(tree, m_GameObject=pointer(20100)))
    return change


def as_unity_2018(objects, renderer, mesh, material):
    """The costume file as Unity 2018.4 writes it, like every SIFAS bundle.

    Its vertex formats use the 2017-2018 numbering: the fixture's UInt32 bone
    indices (2019 format 10) are format 11 there.
    """
    material.assets_file.set_version("2018.4.23f1")
    tree = mesh.read_typetree()
    tree["m_VertexData"]["m_Channels"][13]["format"] = 11
    mesh.save_typetree(tree)


def unity_2018_version(objects, renderer, mesh, material):
    material.assets_file.set_version("2018.4.23f1")


# Rows 13-15 hold the drawn triangle; rows 9-11 a tiny one far away, which a
# reader that takes the 2018 SNorm16 UV1 for 1-byte UInt8 finds there instead.
STREAMS_UV = np.full((16, 2), .02)
STREAMS_UV[9:12] = [(.02, .02), (.03, .02), (.02, .03)]
STREAMS_UV[13:16] = SECOND_UV


def streams_tree(template, uv1_format=6, uv0_format=0):
    """A 16-vertex mesh tree: stream 0 holds position and a 4-byte UV1, stream 1 holds UV0 (STREAMS_UV).

    UV1 format 6 is SNorm16 x2 in Unity 2017-2018 (4 bytes); format 0 is one Float.
    """
    count = len(STREAMS_UV)
    first = np.zeros((count, 16), np.uint8)
    first[:, :12] = (np.arange(count * 3, dtype="<f4") * .01).view(np.uint8).reshape(count, 12)
    first[:, 12:] = np.frombuffer(np.array([1000, -1000] * count, "<i2").tobytes(), np.uint8).reshape(count, 4)
    second = STREAMS_UV.astype("<f4" if uv0_format == 0 else "<f2").view(np.uint8).reshape(count, -1)
    channels = [{"stream": 0, "offset": 0, "format": 0, "dimension": 0} for _ in range(14)]
    channels[0] = {"stream": 0, "offset": 0, "format": 0, "dimension": 3}
    channels[5] = {"stream": 0, "offset": 12, "format": uv1_format, "dimension": 2 if uv1_format == 6 else 1}
    channels[4] = {"stream": 1, "offset": 0, "format": uv0_format, "dimension": 2}
    tree = deepcopy(template)
    tree["m_VertexData"] = dict(tree["m_VertexData"], m_VertexCount=count, m_Channels=channels,
                                m_DataSize=first.tobytes() + second.tobytes())
    tree["m_SubMeshes"] = [dict(tree["m_SubMeshes"][0], firstByte=0, indexCount=3, baseVertex=0, firstVertex=13,
                                vertexCount=3, topology=0)]
    tree.update(m_Name="streams", m_IndexFormat=0, m_IndexBuffer=np.array([13, 14, 15], "<u2").tobytes())
    return tree


def streams_mesh(path_id):
    def change(objects, renderer, mesh, material):
        part._make_object(mesh.assets_file, mesh, path_id, streams_tree(mesh.read_typetree()))
    return change


def two_numberings_tree(template):
    """STREAMS_UV in stream 1 between two streams whose sizes swap between the 2018 and 2019 numberings.

    Format 4 is 1 byte in Unity 2017-2018 and 2 in 2019; format 6 is 2 bytes
    there and 1 in 2019. Both readings fill the 368 bytes exactly, but UV0
    starts at byte 208 in one and 224 in the other.
    """
    tree = streams_tree(template)
    count = len(STREAMS_UV)
    channels = [{"stream": 0, "offset": 0, "format": 0, "dimension": 0} for _ in range(14)]
    channels[0] = {"stream": 0, "offset": 0, "format": 0, "dimension": 3}
    channels[5] = {"stream": 0, "offset": 12, "format": 4, "dimension": 1}
    channels[4] = {"stream": 1, "offset": 0, "format": 0, "dimension": 2}
    channels[6] = {"stream": 2, "offset": 0, "format": 6, "dimension": 1}
    first = np.zeros((count, 13), np.uint8)
    data = first.tobytes() + STREAMS_UV.astype("<f4").tobytes() + bytes(2 * count)
    assert len(data) == 368
    tree["m_VertexData"] = dict(tree["m_VertexData"], m_Channels=channels, m_DataSize=data)
    return tree


def saved_colour(name, path_id=None):
    """The material (by default the Body's) also saves a colour under this name."""
    def change(objects, renderer, mesh, material):
        target = objects[path_id] if path_id else material
        tree = target.read_typetree()
        saved = tree["m_SavedProperties"]
        saved["m_Colors"] = list(saved["m_Colors"]) + [(name, {"r": 1., "g": 1., "b": .3, "a": .3})]
        target.save_typetree(tree)
    return change


def root_renderer(objects, renderer, mesh, material):
    """A MeshRenderer, drawing nothing, names the root GameObject that the fixture's scripts are on."""
    root = next(obj for obj in objects.values() if obj.type.name == "MonoBehaviour").read_typetree()["m_GameObject"]
    add_typed(material.assets_file, "MeshRenderer", 20093, m_GameObject=root, m_Materials=[])


def mesh_object(tree, version):
    """Just what the footprint reader looks at: the tree and its file's version and byte order."""
    assets = SimpleNamespace(version=version, header=SimpleNamespace(endian="<"))
    return SimpleNamespace(read_typetree=lambda: deepcopy(tree), assets_file=assets)


class UVMoveTests(unittest.TestCase):
    def test_bundled_waifu2x_matches_the_reference_without_an_executable(self):
        y, x, c = np.indices((53, 57, 3))
        pixels = ((y * 11 + x * 7 + c * 59 + ((x + y) % 5) * 23) % 256).astype(np.uint8)
        with patch.dict("os.environ", {"ELICHIKA_WAIFU2X_BIN": ""}), patch.object(viewer_uv_move, "waifu_binary", return_value=None):
            self.assertTrue(viewer_uv_move.waifu_available())
            result = np.asarray(viewer_uv_move._waifu(Image.fromarray(pixels)), dtype=np.int16)
        self.assertEqual(result.shape, (106, 114, 3))
        # Pixels from the upstream ncnn model, including both tile boundaries.
        points = [(0, 0), (5, 12), (20, 31), (55, 72), (94, 95), (95, 96), (96, 95), (97, 97), (105, 113)]
        expected = [(0, 61, 119), (124, 185, 255), (233, 4, 61), (92, 158, 214), (176, 240, 18),
                    (76, 133, 214), (78, 138, 217), (134, 176, 174), (4, 63, 127)]
        np.testing.assert_allclose(result[tuple(zip(*points))], expected, atol=2, rtol=0)

    def test_export_moves_one_overlapping_face_onto_all_uv_maps(self):
        raw, mesh_id, tex_id = fixture()
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "costume.unity"
            path.write_bytes(raw)
            prepared = model_viewer.prepare([str(path)], rigged=True,
                face_context={"enabled": False, "allow_download": False})
            token = secrets.token_hex(16)
            model_edits.register_session(token, [str(path)], prepared["rig"])
            ident = {"source": 0, "file": 0, "id": str(mesh_id)}
            texture = dict(ident, id=str(tex_id))
            state = {"version": 1, "meshes": [{"mesh": ident, "uvMove":
                     {"texture": texture, "faces": [1], "scale": 3, "upscale": "original"}}]}
            for key in ("preserveEdges", "smoothEdges"):
                invalid_move = dict(state["meshes"][0]["uvMove"], **{key: "false"})
                with self.assertRaisesRegex(ValueError, "Invalid UV enlargement selection"):
                    viewer_mesh_tools.export(token, dict(state, meshes=[{"mesh": ident, "uvMove": invalid_move}]), Path(root) / "copies")
            saved = viewer_mesh_tools.export(token, state, Path(root) / "copies")
            self.assertEqual(path.read_bytes(), raw)
            change = saved["summary"][0]
            self.assertEqual(change["movedFaces"], 1)
            self.assertEqual(change["split_vertices"], 1)
            self.assertEqual(change["updatedSlots"], ["_MainTex", "_RimlightTex", "_MatcapMaskTex"])
            _, before = viewer_mesh_tools._mesh_records(raw, 0)
            _, after = viewer_mesh_tools._mesh_records(Path(saved["preview_paths"][0]).read_bytes(), 0)
            old, new = before[0], after[0]
            old_faces = viewer_mesh_tools._triangles(old[2], old[2]["m_VertexData"]["m_VertexCount"])[0]
            new_faces = viewer_mesh_tools._triangles(new[2], new[2]["m_VertexData"]["m_VertexCount"])[0]
            pos, uv, *_ = viewer_mesh_tools._arrays(new[1], new[2])
            _, old_uv, *_ = viewer_mesh_tools._arrays(old[1], old[2])
            np.testing.assert_array_equal(uv[new_faces[0]], old_uv[old_faces[0]])
            np.testing.assert_array_equal(uv[new_faces[2]], old_uv[old_faces[2]])
            np.testing.assert_array_equal(pos[new_faces[1][0]], pos[new_faces[0][0]])
            np.testing.assert_allclose(np.ptp(uv[new_faces[1]], axis=0), .375)
            self.assertEqual(new[5][(0, "10002")].get_raw_data(), old[5][(0, "10002")].get_raw_data())
            old_xy, new_xy = old_uv[old_faces[0]].mean(axis=0), uv[new_faces[1]].mean(axis=0)
            for name, obj, _ in viewer_uv_move._materials(new, texture)[0]:
                new_image = obj.read().image
                old_image = old[5][(0, str(obj.path_id))].read().image
                def sample(image, uv):
                    return image.getpixel((int(uv[0] * image.width), image.height - 1 - int(uv[1] * image.height)))
                self.assertEqual(sample(new_image, new_xy), sample(old_image, old_xy), name)
                self.assertEqual(sample(new_image, old_xy), sample(old_image, old_xy), name)
                self.assertNotEqual(sample(old_image, new_xy), sample(new_image, new_xy), name)
                old_pixels, new_pixels = np.asarray(old_image), np.asarray(new_image)
                old_triangle, new_triangle = old_uv[old_faces[1]], uv[new_faces[1]]
                for first, second in ((0, 1), (1, 2), (2, 0)):
                    for weight in np.linspace(0, 1, 11):
                        source = old_triangle[first] * weight + old_triangle[second] * (1 - weight)
                        moved = new_triangle[first] * weight + new_triangle[second] * (1 - weight)
                        np.testing.assert_allclose(linear_sample(new_pixels, moved), linear_sample(old_pixels, source),
                                                   atol=1, err_msg=name)

    def test_waifu_uses_all_three_sources_and_keeps_constant_map_colors(self):
        raw, mesh_id, tex_id = fixture()
        _, records = viewer_mesh_tools._mesh_records(raw, 0)
        record = records[0]
        ident = record[0]
        seen = []
        def fake_waifu(image):
            seen.append(image.size)
            return Image.new("RGB", (image.width * 2, image.height * 2), (255, 0, 230))
        operation = {"texture": dict(ident, id=str(tex_id)), "faces": [1], "scale": 3, "upscale": "original"}
        _, original_records = viewer_mesh_tools._mesh_records(raw, 0)
        viewer_uv_move.apply(original_records[0], operation)
        with patch.object(viewer_uv_move, "_waifu", side_effect=fake_waifu):
            result = viewer_uv_move.apply(record, dict(operation, upscale="waifu2x"))
        self.assertEqual(len(seen), 3)
        self.assertEqual(result["updatedSlots"], list(viewer_uv_move.SLOTS))
        for _, obj, _ in viewer_uv_move._materials(record, operation["texture"])[0]:
            reference = original_records[0][5][(0, str(obj.path_id))]
            self.assertEqual(obj.read().image.tobytes(), reference.read().image.tobytes())

    def test_waifu_edge_option_extends_detail_to_moved_edges_on_all_maps(self):
        raw, _, tex_id = fixture()

        def move(upscale, **options):
            env, records = viewer_mesh_tools._mesh_records(raw, 0)
            record = records[0]
            texture = dict(record[0], id=str(tex_id))
            guide = (np.full((256, 256), 12, dtype=np.int16), 0, 0)
            with patch.object(viewer_uv_move, "_detail_source", return_value=guide):
                viewer_uv_move.apply(record, {"texture": texture, "faces": [1], "scale": 3, "upscale": upscale, **options})
            _, saved = viewer_mesh_tools._mesh_records(env.file.save(packer="original"), 0)
            return saved[0], {name: np.asarray(obj.read().image) for name, obj, _ in viewer_uv_move._materials(saved[0], texture)[0]}

        record, original = move("original")
        _, protected = move("waifu2x")
        _, enhanced = move("waifu2x", preserveEdges=False)
        mesh = record[1]
        tree = mesh.read_typetree()
        faces, _, _ = viewer_mesh_tools._triangles(tree, tree["m_VertexData"]["m_VertexCount"])
        _, uv, _, _ = viewer_mesh_tools._arrays(mesh, tree)
        triangle = uv[faces[1]]
        edges = [(1 - weight) * triangle[first] + weight * triangle[second]
                 for first, second in ((0, 1), (1, 2), (2, 0)) for weight in np.linspace(0, 1, 21)]
        for slot in viewer_uv_move.SLOTS:
            base_samples = [linear_sample(original[slot], point) for point in edges]
            np.testing.assert_allclose([linear_sample(protected[slot], point) for point in edges], base_samples, err_msg=slot)
            self.assertTrue(any(np.any(linear_sample(enhanced[slot], point)[:3] > base[:3])
                                for point, base in zip(edges, base_samples)), slot)
            np.testing.assert_array_equal(enhanced[slot][..., 3], original[slot][..., 3], err_msg=slot)

    def test_smooth_edge_ramps_only_the_bounded_rgb_detail(self):
        original = np.empty((64, 64, 4), dtype=np.uint8)
        original[..., :3] = [40, 70, 100]
        original[..., 3] = np.arange(64) * 3
        uv = np.array([[.125, .125], [.375, .125], [.375, .375], [.125, .375]])
        selected = [[0, 1, 2], [0, 2, 3]]
        transform = viewer_uv_move.UVTransform((2, 2), (.1875, .1875))
        moved = transform.remap_uv(uv)

        def render(detail, smooth_edges):
            with Image.fromarray(original) as image:
                result, _ = viewer_uv_move._patch_level(image, [(original, 1)], uv, moved, selected, [],
                    transform, (1, 1, 0, 0, 0), [1_000_000], detail, True,
                    preserve_edges=True, smooth_edges=smooth_edges)
            return result

        guide = (np.zeros((1, 1)), 0, 0)
        with patch.object(viewer_uv_move, "_detail_values", side_effect=lambda values, *_: values[:, :3] + 12):
            base = render(None, False)
            hard = render(guide, False)
            smooth = render(guide, True)
        row = 20  # Well inside the enlarged square in Y.
        start = int(np.flatnonzero(base[row, :, 3] != original[row, :, 3])[0])
        expected = np.array([0, 0, 3, 6, 9, 12, 12])
        np.testing.assert_array_equal(smooth[row, start:start + 7, :3] - base[row, start:start + 7, :3],
                                      np.repeat(expected[:, None], 3, axis=1))
        np.testing.assert_array_equal(hard[row, start:start + 7, 0] - base[row, start:start + 7, 0],
                                      [0, 0, 12, 12, 12, 12, 12])
        np.testing.assert_array_equal(smooth[..., 3], base[..., 3])
        np.testing.assert_array_equal(smooth[:3], original[:3])

    def test_unread_and_undrawn_texture_references_do_not_block(self):
        raw, mesh_id, tex_id = fixture()
        cases = {
            "unused material copy": ([material_copy(20000)], {"ignoredMaterials": [{"name": "copy", "reason": "unreferenced"}]}),
            "MatCap slot without _MATCAP_ON": ([body_material("", slot("_MatcapTex", tex_id))], {}),
            "stale slot": ([body_material(None, slot("_BaseMap", tex_id))], {}),
            "drawn copy reads the texture only in unread slots": (
                [material_copy(20000, " _MATCAP_ON", slot("_MainTex", 0), slot("_RimlightTex", 0),
                               slot("_MatcapMaskTex", 0), slot("_BaseMap", tex_id), slot("_EmissiveTex", tex_id)),
                 second_surface(20000)], {"ignoredMaterials": [{"name": "copy", "reason": "unsampled"}]}),
        }
        for name, (changes, report) in cases.items():
            with self.subTest(name):
                _, record = body_record(edited(raw, *changes), mesh_id)
                result = viewer_uv_move.apply(record, {"texture": dict(record[0], id=str(tex_id)), "faces": [1],
                                                       "scale": 3, "upscale": "original"})
                self.assertEqual(result["updatedSlots"], list(viewer_uv_move.SLOTS))
                self.assertEqual(result["ignoredMaterials"], report.get("ignoredMaterials", []))
                self.assertEqual(result["protectedMaterials"], [])

    def test_other_drawn_surface_keeps_every_texel_it_samples(self):
        raw, mesh_id, tex_id = fixture()
        env, plain = body_record(raw, mesh_id)
        operation = {"texture": dict(plain[0], id=str(tex_id)), "faces": [1], "scale": 3, "upscale": "original"}
        viewer_uv_move.apply(plain, operation)
        # Without the second surface the copy lands inside SECOND_UV.
        _, moved = body_record(env.file.save(packer="original"), mesh_id)
        tree = moved[1].read_typetree()
        faces = viewer_mesh_tools._triangles(tree, tree["m_VertexData"]["m_VertexCount"])[0]
        corner = viewer_mesh_tools._arrays(moved[1], tree)[1][faces[1]].min(axis=0)
        self.assertTrue(np.all(corner >= SECOND_UV.min(axis=0)) and np.all(corner <= SECOND_UV.max(axis=0)))

        shared = edited(raw, material_copy(20000), second_surface(20000))
        env, record = body_record(shared, mesh_id)
        result = viewer_uv_move.apply(record, operation)
        self.assertEqual(result["protectedMaterials"], ["copy"])
        _, before = body_record(shared, mesh_id)
        _, after = body_record(env.file.save(packer="original"), mesh_id)
        faces = np.asarray(viewer_mesh_tools._triangles(before[2], before[2]["m_VertexData"]["m_VertexCount"])[0])
        for name, obj, key in viewer_uv_move._materials(after, operation["texture"])[0]:
            width, height, sampler = key[0], key[1], key[5]
            reserved = viewer_uv_move._triangle_texels(np.tile(SECOND_UV, (3, 1)), faces, width, height,
                                                       sampler[0] != 0, sampler[-2:], [10 ** 8])
            old = np.asarray(before[5][(0, str(obj.path_id))].read().image)
            new = np.asarray(obj.read().image)
            self.assertTrue(reserved.any() and np.any(new != old), name)
            np.testing.assert_array_equal(new[reserved], old[reserved], err_msg=name)

    def test_unprotectable_texture_sharing_is_still_refused(self):
        raw, mesh_id, tex_id = fixture()
        surface = second_surface(20000)
        cases = {
            "MatCap samples the main texture": ([body_material(None, slot("_MatcapTex", tex_id))], viewer_uv_move.SHARED_MATCAP),
            "drawn MatCap": ([material_copy(20000, None, slot("_MatcapTex", tex_id)), surface], viewer_uv_move.SHARED_SURFACE),
            "drawn emissive": ([material_copy(20000, " _EMISSIVE_ON", slot("_EmissiveTex", tex_id)), surface],
                               viewer_uv_move.SHARED_SURFACE),
            "scaled UV": ([material_copy(20000, None, slot("_MainTex", tex_id, 2.)), surface], viewer_uv_move.SHARED_SURFACE),
            "unknown shader": ([material_copy(20000), surface, unknown_shader(20000)], viewer_uv_move.SHARED_SURFACE),
            "script binding": ([material_copy(20000), script_binding(20000)], viewer_uv_move.SHARED_REFERENCE),
        }
        for name, (changes, message) in cases.items():
            with self.subTest(name):
                _, record = body_record(edited(raw, *changes), mesh_id)
                with self.assertRaisesRegex(ValueError, "^" + re.escape(message) + "$"):
                    viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))

    def refusal(self, raw, mesh_id, tex_id, message):
        _, record = body_record(raw, mesh_id)
        with self.assertRaisesRegex(ValueError, "^" + re.escape(message) + "$"):
            viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))

    def test_another_user_of_the_selected_mesh_is_refused(self):
        # The moved UVs would change whatever else draws or holds this mesh,
        # whether or not its material shares a texture with the Body.
        raw, mesh_id, tex_id = fixture()
        self.refusal(edited(raw, selected_mesh_user), mesh_id, tex_id, viewer_uv_move.SHARED_MESH)
        self.refusal(edited(raw, material_copy(20000, None, slot("_BaseMap", tex_id)), selected_mesh_user), mesh_id, tex_id,
                     viewer_uv_move.SHARED_MESH)

    def test_renderer_held_by_a_script_is_not_protected(self):
        raw, mesh_id, tex_id = fixture()
        self.refusal(edited(raw, material_copy(20000), second_surface(20000), script_binding(20002)), mesh_id, tex_id,
                     viewer_uv_move.SHARED_SURFACE)

    def test_protection_needs_ordinary_transforms_on_every_sampled_slot(self):
        # Only the copy's rim and mask are Body maps; its scaled main texture
        # is its own, but the shader reads all of them through one UV.
        raw, mesh_id, tex_id = fixture()
        self.refusal(edited(raw, material_copy(20000, None, slot("_MainTex", 10002, 2.)), second_surface(20000)), mesh_id,
                     tex_id, viewer_uv_move.SHARED_SURFACE)

    def test_unsampled_body_mask_is_left_unchanged_for_the_surface_that_draws_it(self):
        raw, mesh_id, tex_id = fixture()
        operation = {"faces": [1], "scale": 3, "upscale": "original"}
        no_matcap = body_material("")
        drawn = [material_copy(20000, " _MATCAP_ON", slot("_MainTex", 0), slot("_RimlightTex", 0), slot("_MatcapMaskTex", 0),
                               slot("_MatcapTex", 10001)), second_surface(20000)]
        protectable = [material_copy(20000, " _MATCAP_ON", slot("_MainTex", 0), slot("_RimlightTex", 0)), second_surface(20000)]
        cases = {
            # Another surface reads the mask texture by view normal: the Body,
            # which never samples its mask, leaves that texture as it is.
            "MatCap elsewhere": ([no_matcap, *drawn], ["_MainTex", "_RimlightTex"], ["_MatcapMaskTex"]),
            # Everything else keeps rewriting the mask as before.
            "no other user": ([no_matcap], list(viewer_uv_move.SLOTS), []),
            "protected plain mask": ([no_matcap, *protectable], list(viewer_uv_move.SLOTS), []),
        }
        for name, (changes, updated, skipped) in cases.items():
            with self.subTest(name):
                source = edited(raw, *changes)
                env, record = body_record(source, mesh_id)
                result = viewer_uv_move.apply(record, dict(operation, texture=dict(record[0], id=str(tex_id))))
                self.assertEqual(result["updatedSlots"], updated)
                self.assertEqual(result["skippedSlots"], skipped)
                _, before = body_record(source, mesh_id)
                _, after = body_record(env.file.save(packer="original"), mesh_id)
                for path_id in (tex_id, 10000, 10001):
                    old, new = (saved[5][(0, str(path_id))].get_raw_data() for saved in (before, after))
                    self.assertEqual(old == new, path_id == 10001 and bool(skipped), path_id)
        self.refusal(edited(raw, *drawn), mesh_id, tex_id, viewer_uv_move.SHARED_SURFACE)

    def test_container_only_material_is_ignored_and_messages_name_what_holds_it(self):
        raw, mesh_id, tex_id = fixture()
        _, record = body_record(edited(raw, material_copy(20000), container_entry(20000)), mesh_id)
        result = viewer_uv_move.apply(record, {"texture": dict(record[0], id=str(tex_id)), "faces": [1], "scale": 3,
                                               "upscale": "original"})
        self.assertEqual(result["ignoredMaterials"], [{"name": "copy", "reason": "containerOnly"}])
        self.assertEqual(result["updatedSlots"], list(viewer_uv_move.SLOTS))
        # Nothing draws a material that only a script holds.
        self.refusal(edited(raw, material_copy(20000), container_entry(20000), script_binding(20000)), mesh_id, tex_id,
                     viewer_uv_move.SHARED_REFERENCE)

    def test_head_material_sharing_names_the_head(self):
        raw, mesh_id, tex_id = fixture()
        import graft_game_compat
        real = graft_game_compat.head_material_binding

        def head(objects, renderer):
            return {"material": None} if renderer.path_id == 20002 else real(objects, renderer)

        def outside(objects, renderer):
            if renderer.path_id == 20002:
                raise ValueError(graft_game_compat.HEAD_MATERIAL_OUTSIDE)
            return real(objects, renderer)
        source = edited(raw, material_copy(20000), second_surface(20000))
        for binding in (head, outside):
            with self.subTest(binding.__name__), patch.object(graft_game_compat, "head_material_binding", side_effect=binding):
                self.refusal(source, mesh_id, tex_id, viewer_uv_move.SHARED_HEAD)

    def assert_surface_kept(self, source, mesh_id, tex_id, uv):
        """The copy is protected: every map texel that a Body-shaped mesh with UV0 uv samples is unchanged."""
        env, record = body_record(source, mesh_id)
        texture = dict(record[0], id=str(tex_id))
        result = viewer_uv_move.apply(record, {"texture": texture, "faces": [1], "scale": 3, "upscale": "original"})
        self.assertEqual(result["protectedMaterials"], ["copy"])
        _, before = body_record(source, mesh_id)
        _, after = body_record(env.file.save(packer="original"), mesh_id)
        faces = np.asarray(viewer_mesh_tools._triangles(before[2], before[2]["m_VertexData"]["m_VertexCount"])[0])
        for name, obj, key in viewer_uv_move._materials(after, texture)[0]:
            width, height, sampler = key[0], key[1], key[5]
            reserved = viewer_uv_move._triangle_texels(np.tile(uv, (3, 1)), faces, width, height,
                                                       sampler[0] != 0, sampler[-2:], [10 ** 8])
            old = np.asarray(before[5][(0, str(obj.path_id))].read().image)
            new = np.asarray(obj.read().image)
            self.assertTrue(reserved.any() and np.any(new != old), name)
            np.testing.assert_array_equal(new[reserved], old[reserved], err_msg=name)

    def test_mesh_renderer_with_additional_vertex_streams_is_not_protected(self):
        # The streams' UV0 replaces the MeshFilter mesh's, so its footprint
        # says nothing about what the renderer samples.
        raw, mesh_id, tex_id = fixture()
        meshes = [material_copy(20000), uv_mesh(20020, POINT_IN_KEPT_FACE), uv_mesh(20021, SECOND_UV)]
        self.assert_surface_kept(edited(raw, *meshes, mesh_renderer(20000, [20021])), mesh_id, tex_id, SECOND_UV)
        self.refusal(edited(raw, *meshes, mesh_renderer(20000, [20020], streams=20021)), mesh_id, tex_id,
                     viewer_uv_move.SHARED_SURFACE)

    def test_mesh_renderer_mesh_comes_from_its_game_objects_component_list(self):
        raw, mesh_id, tex_id = fixture()
        meshes = [material_copy(20000), uv_mesh(20020, POINT_IN_KEPT_FACE), uv_mesh(20021, SECOND_UV)]
        for name, filters, unlisted in (("MeshFilter outside the component list", [20021], [20020]),
                                        ("two MeshFilters", [20021, 20020], [])):
            with self.subTest(name):
                self.refusal(edited(raw, *meshes, mesh_renderer(20000, filters, unlisted=unlisted)), mesh_id, tex_id,
                             viewer_uv_move.SHARED_SURFACE)

    def test_selected_material_drawn_as_the_head_material_is_refused(self):
        # A merged head is drawn with BodyPartManager.headMaterial.
        raw, mesh_id, tex_id = fixture()
        cases = {"the Body material": [head_material()], "a copy": [material_copy(20000), head_material(20000)]}
        for name, changes in cases.items():
            with self.subTest(name):
                self.refusal(edited(raw, *changes), mesh_id, tex_id, viewer_uv_move.SHARED_HEAD)

    def test_renderer_in_another_serialized_file_is_seen(self):
        raw, mesh_id, tex_id = fixture()
        source = edited(raw, material_copy(20000))
        _, record = body_record(source, mesh_id)
        report = viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[2]
        self.assertEqual(report["ignoredMaterials"], [{"name": "copy", "reason": "unreferenced"}])
        self.refusal(second_file(source, 20000), mesh_id, tex_id, viewer_uv_move.SHARED_SURFACE)

    def test_text_mesh_on_a_mesh_renderer_is_not_protected(self):
        # A MeshRenderer also draws the glyph quads of a TextMesh on its
        # GameObject. They have no mesh to reserve, with or without a MeshFilter.
        raw, mesh_id, tex_id = fixture()
        meshes = [material_copy(20000), uv_mesh(20021, SECOND_UV)]
        _, record = body_record(edited(raw, *meshes, mesh_renderer(20000, [])), mesh_id)
        report = viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[2]
        self.assertEqual(report["protectedMaterials"], ["copy"])  # Draws nothing.
        for name, filters in (("no MeshFilter", []), ("with a MeshFilter", [20021])):
            with self.subTest(name):
                self.refusal(edited(raw, *meshes, mesh_renderer(20000, filters, text=True)), mesh_id, tex_id,
                             viewer_uv_move.SHARED_SURFACE)

    def test_scripts_in_another_serialized_file_are_read_from_that_file(self):
        raw, mesh_id, tex_id = fixture()
        copied = edited(raw, material_copy(20000))
        _, record = body_record(raw, mesh_id)
        body = record[4][0].read_typetree()["m_Materials"][0]["m_PathID"]
        # headMaterial in another file names the Body material or a copy of it.
        for name, source, material_id in (("Body", raw, body), ("Body, with a leftover copy", copied, body),
                                          ("copy", copied, 20000)):
            with self.subTest(name):
                self.refusal(second_file(source, material_id, "head"), mesh_id, tex_id, viewer_uv_move.SHARED_HEAD)
        # A lighting controller there only sets uniforms on the copy it lists.
        _, record = body_record(second_file(copied, 20000, "lighting"), mesh_id)
        report = viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[2]
        self.assertEqual(report["ignoredMaterials"], [{"name": "copy", "reason": "lightingOnly"}])

    def test_anything_else_holding_the_selected_material_is_refused(self):
        raw, mesh_id, tex_id = fixture()
        projector = builtin(119, 20050,
                            lambda tree, renderer, material: tree.update(m_Material=pointer(material.path_id)),
                            m_Enabled=True, m_FarClipPlane=100., m_FieldOfView=60., m_AspectRatio=1.)
        cases = {
            # Every receiver in its frustum is drawn again with the material.
            "projector": ([projector], viewer_uv_move.SHARED_OBJECT),
            # Unity's material swap animation, on another renderer.
            "animation": ([material_swap("Shadow", 23)], viewer_uv_move.SHARED_REFERENCE),
        }
        for name, (changes, message) in cases.items():
            with self.subTest(name):
                self.refusal(edited(raw, *changes), mesh_id, tex_id, message)

    def test_selected_renderer_whose_material_can_change_is_refused(self):
        # The alternative material reads no Body map, so the moved faces would
        # sample its unchanged maps at their new UVs.
        raw, mesh_id, tex_id = fixture()
        alternative = material_copy(20000, None, slot("_MainTex", 10002), slot("_RimlightTex", 0),
                                    slot("_MatcapMaskTex", 0))
        _, record = body_record(edited(raw, alternative), mesh_id)
        self.assertEqual(viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[2]["ignoredMaterials"], [])
        cases = {"animation": material_swap("", 137, 20000),
                 "script": lambda objects, renderer, mesh, material: script_binding(renderer.path_id)(objects)}
        for name, change in cases.items():
            with self.subTest(name):
                self.refusal(edited(raw, alternative, change), mesh_id, tex_id, viewer_uv_move.SWITCHED_MATERIAL)

    def test_objects_that_read_a_map_directly_are_refused(self):
        raw, mesh_id, tex_id = fixture()

        def sprite(tree, renderer, material):
            tree["m_RD"]["texture"] = pointer(tex_id)
            tree["m_RD"]["textureRect"] = tree["m_Rect"] = {"x": 32., "y": 32., "width": 16., "height": 16.}
        cases = {
            "sprite": builtin(213, 20070, sprite, m_Name="badge", m_PixelsToUnits=100.),
            "light cookie": builtin(108, 20071, m_Enabled=True, m_Cookie=pointer(tex_id)),
            "font page": builtin(128, 20072, m_Name="label", m_Texture=pointer(10000)),
            "script texture field": script_binding(tex_id),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.refusal(edited(raw, change), mesh_id, tex_id, viewer_uv_move.SHARED_OBJECT)

    def test_unsampled_mask_read_directly_keeps_its_bytes(self):
        # Without _MATCAP_ON the Body never samples its mask, so a light that
        # projects the mask texture keeps seeing it as it was.
        raw, mesh_id, tex_id = fixture()
        source = edited(raw, body_material(""), builtin(108, 20071, m_Enabled=True, m_Cookie=pointer(10001)))
        env, record = body_record(source, mesh_id)
        result = viewer_uv_move.apply(record, {"texture": dict(record[0], id=str(tex_id)), "faces": [1], "scale": 3,
                                               "upscale": "original"})
        self.assertEqual(result["updatedSlots"], ["_MainTex", "_RimlightTex"])
        self.assertEqual(result["skippedSlots"], ["_MatcapMaskTex"])
        _, before = body_record(source, mesh_id)
        _, after = body_record(env.file.save(packer="original"), mesh_id)
        self.assertEqual(before[5][(0, "10001")].get_raw_data(), after[5][(0, "10001")].get_raw_data())
        self.refusal(edited(raw, body_material(""), builtin(108, 20071, m_Enabled=True, m_Cookie=pointer(10000))),
                     mesh_id, tex_id, viewer_uv_move.SHARED_OBJECT)

    def test_maps_named_through_an_external_entry_for_this_file_are_protected(self):
        raw, mesh_id, tex_id = fixture()
        through_self = [slot(name, path_id, file_id=2) for name, path_id in
                        (("_MainTex", tex_id), ("_RimlightTex", 10000), ("_MatcapMaskTex", 10001))]
        source = edited(raw, self_external, material_copy(20000, None, *through_self), second_surface(20000))
        self.assert_surface_kept(source, mesh_id, tex_id, SECOND_UV)

    def test_every_entry_of_a_repeated_slot_name_counts(self):
        raw, mesh_id, tex_id = fixture()
        # The copy's first entries are the Body maps; later ones name nothing.
        blank = [slot(name, 0) for name in ("_MainTex", "_RimlightTex", "_MatcapMaskTex")]
        source = edited(edited(raw, material_copy(20000)), repeated_slots(20000, *blank), second_surface(20000))
        self.assert_surface_kept(source, mesh_id, tex_id, SECOND_UV)
        # Which of the Body's own repeated entries the client draws is unknown.
        self.refusal(edited(raw, lambda objects, renderer, mesh, material:
                            repeated_slots(material.path_id, slot("_MainTex", 10002), first=True)(objects)),
                     mesh_id, tex_id, "UV enlargement requires one local SIFAS material.")

    def test_footprint_uses_the_vertex_format_sizes_of_the_files_unity_version(self):
        # Unity 2018 numbers SNorm16 as format 6 (2 bytes); 2019 numbers UInt8
        # there. Read with 2019 sizes, stream 1 would start 32 bytes early.
        raw, mesh_id, _ = fixture()
        _, record = body_record(raw, mesh_id)
        tree = streams_tree(record[2])
        uv, faces = viewer_uv_move._footprint(mesh_object(tree, (2018, 4, 23, 3, 1)))
        np.testing.assert_array_equal(faces, [[13, 14, 15]])
        np.testing.assert_allclose(uv[faces[0]], SECOND_UV, rtol=0, atol=1e-7)
        np.testing.assert_allclose(viewer_uv_move._footprint(mesh_object(streams_tree(record[2], 0), (2019, 4)))[0],
                                   STREAMS_UV, rtol=0, atol=1e-7)
        np.testing.assert_allclose(viewer_uv_move._footprint(mesh_object(streams_tree(record[2], 0, 1), (2018, 4)))[0],
                                   STREAMS_UV.astype(np.float16), rtol=0, atol=0)
        # Whatever cannot be read exactly is not guessed.
        gap = deepcopy(tree)
        gap["m_VertexData"]["m_Channels"][5]["offset"] = 14
        unknown = streams_tree(record[2], 12)
        normalized = deepcopy(tree)
        normalized["m_VertexData"]["m_Channels"][4]["format"] = 5
        cases = {"before Unity 2018": (tree, (2017, 4)), "unknown 2019 format": (unknown, (2019, 4)),
                 "2018 layout read as 2019": (tree, (2019, 4)), "gap between channels": (gap, (2018, 4)),
                 "UNorm16 UV0": (normalized, (2018, 4)), "unknown version": (tree, ())}
        for name, (item, version) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "^" + re.escape(viewer_uv_move.VERTEX_LAYOUT)):
                viewer_uv_move._footprint(mesh_object(item, version))

    def test_unity_2018_surface_keeps_the_texels_its_own_uv0_samples(self):
        # The protected MeshRenderer's mesh stores UV1 as 2018 SNorm16 before
        # UV0's stream. Its footprint is SECOND_UV, where the copy would land.
        raw, mesh_id, tex_id = fixture()
        source = edited(raw, as_unity_2018, material_copy(20000), streams_mesh(20021), mesh_renderer(20000, [20021]))
        env, record = body_record(source, mesh_id)
        self.assertEqual(str(record[1].assets_file.unity_version), "2018.4.23f1")
        texture = dict(record[0], id=str(tex_id))
        result = viewer_uv_move.apply(record, {"texture": texture, "faces": [1], "scale": 3, "upscale": "original"})
        self.assertEqual(result["protectedMaterials"], ["copy"])
        _, before = body_record(source, mesh_id)
        _, after = body_record(env.file.save(packer="original"), mesh_id)
        for name, obj, key in viewer_uv_move._materials(after, texture)[0]:
            width, height, sampler = key[0], key[1], key[5]
            reserved = viewer_uv_move._triangle_texels(SECOND_UV, [[0, 1, 2]], width, height, sampler[0] != 0,
                                                       sampler[-2:], [10 ** 8])
            old = np.asarray(before[5][(0, str(obj.path_id))].read().image)
            new = np.asarray(obj.read().image)
            self.assertTrue(reserved.any() and np.any(new != old), name)
            np.testing.assert_array_equal(new[reserved], old[reserved], err_msg=name)

    def test_selected_mesh_with_a_layout_the_flattener_would_misread_is_refused(self):
        # In a 2018 file, format 10 is SInt16 (2 bytes); the flattener's table,
        # Unity 2019's, reads 4.
        raw, mesh_id, tex_id = fixture()
        _, record = body_record(edited(raw, unity_2018_version), mesh_id)
        with self.assertRaisesRegex(ValueError, "^" + re.escape(viewer_uv_move.VERTEX_LAYOUT) + "$"):
            viewer_uv_move.apply(record, {"texture": dict(record[0], id=str(tex_id)), "faces": [1], "scale": 3,
                                          "upscale": "original"})

    def test_shader_that_binds_a_map_is_refused(self):
        # m_NonModifiableTextures gives every material of the shader this
        # texture, whatever the material's own slots name.
        raw, mesh_id, tex_id = fixture()
        self.refusal(edited(raw, shader_binds(tex_id)), mesh_id, tex_id, viewer_uv_move.SHARED_OBJECT)
        self.refusal(edited(edited(raw, material_copy(20000)), uses_shader(20000, pointer(LOCAL_SHADER)), shader_binds(10000)),
                     mesh_id, tex_id, viewer_uv_move.SHARED_OBJECT)
        # A shader that names no map stands in the way of nothing.
        _, record = body_record(edited(raw, shader_binds(10002)), mesh_id)
        self.assertEqual(viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[2]["ignoredMaterials"], [])

    def test_member_inputs_hold_only_for_the_games_own_shader(self):
        # The fixture's Shader object is named AS/Member, but its programs are
        # the costume's own: any of its slots may be sampled.
        raw, mesh_id, tex_id = fixture()
        local = pointer(LOCAL_SHADER)
        unread = edited(raw, material_copy(20000, " _MATCAP_ON", slot("_MainTex", 0), slot("_RimlightTex", 0),
                                           slot("_MatcapMaskTex", 0), slot("_BaseMap", tex_id)), second_surface(20000))
        self.assertEqual(self.report(unread, mesh_id, tex_id)["ignoredMaterials"], [{"name": "copy", "reason": "unsampled"}])
        self.refusal(edited(unread, uses_shader(20000, local)), mesh_id, tex_id, viewer_uv_move.SHARED_SURFACE)
        plain = edited(raw, material_copy(20000), second_surface(20000))
        self.assertEqual(self.report(plain, mesh_id, tex_id)["protectedMaterials"], ["copy"])
        self.refusal(edited(plain, uses_shader(20000, local)), mesh_id, tex_id, viewer_uv_move.SHARED_SURFACE)
        # The Body itself: a stale slot naming its main texture, and a mask
        # that a light projects, are no longer known to be unread.
        stale = edited(raw, body_material(None, slot("_BaseMap", tex_id)))
        self.assertEqual(self.report(stale, mesh_id, tex_id)["ignoredMaterials"], [])
        self.refusal(edited(stale, body_uses_shader(local)), mesh_id, tex_id, viewer_uv_move.UNVERIFIED_SHADER)
        cookie = edited(raw, body_material(""), builtin(108, 20071, m_Enabled=True, m_Cookie=pointer(10001)))
        self.assertEqual(self.report(cookie, mesh_id, tex_id)["skippedSlots"], ["_MatcapMaskTex"])
        self.refusal(edited(cookie, body_uses_shader(local)), mesh_id, tex_id, viewer_uv_move.SHARED_OBJECT)
        # On its own it is accepted as before.
        _, record = body_record(edited(raw, body_uses_shader(local)), mesh_id)
        self.assertEqual(len(viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[0]), 3)
        # Any other shader is not AS/Member at all; the message needs no material name.
        self.refusal(edited(raw, body_uses_shader(pointer(0))), mesh_id, tex_id, viewer_uv_move.MEMBER_SHADER)

    def test_animated_texture_transform_on_a_drawing_renderer_is_refused(self):
        # A float curve on the Body's _MainTex_ST shifts where its kept faces
        # sample, so they could reach the moved texels.
        raw, mesh_id, tex_id = fixture()
        for name, curve in {"legacy, played by the root": uv_transform_curve("NeutralRibbon"),
                            "legacy, played by the Body itself": uv_transform_curve(""),
                            "legacy, rim mask": uv_transform_curve("NeutralRibbon", "material._RimlightTex_ST.x"),
                            "Mecanim binding": uv_transform_curve("NeutralRibbon", mecanim=True),
                            "Mecanim, unknown property": uv_transform_curve("NeutralRibbon", "material._Unknown.x",
                                                                            mecanim=True)}.items():
            with self.subTest(name):
                self.refusal(edited(raw, curve), mesh_id, tex_id, viewer_uv_move.ANIMATED_UV)
        # The renderer of a drawn copy is animated instead. With any clip in
        # the bundle that surface is not protected anyway.
        skirt = edited(edited(raw, material_copy(20000), second_surface(20000)), own_game_object(20002, "Skirt"))
        self.refusal(edited(skirt, uv_transform_curve("Skirt")), mesh_id, tex_id, viewer_uv_move.ANIMATED_UV)
        self.refusal(edited(skirt, uv_transform_curve("Move")), mesh_id, tex_id, viewer_uv_move.SHARED_SURFACE)
        for name, curve in {"another part": uv_transform_curve("Move"),
                            "a colour": uv_transform_curve("NeutralRibbon", "material._RimlightColor.r"),
                            "a known colour, Mecanim": uv_transform_curve("NeutralRibbon", "material._RimlightColor.x",
                                                                          mecanim=True)}.items():
            with self.subTest(name):
                self.assertEqual(self.report(edited(raw, curve), mesh_id, tex_id)["ignoredMaterials"], [])

    def test_ui_graphic_drawing_a_material_with_these_maps_is_refused(self):
        raw, mesh_id, tex_id = fixture()
        cases = {"UnityEngine.UI script": [ui_component()],
                 "CanvasRenderer on its GameObject": [ui_component(assembly="Assembly-CSharp.dll",
                                                                   namespace="Costume", canvas=True)],
                 "a copy that reads these maps": [material_copy(20000), ui_component(20000)]}
        for name, changes in cases.items():
            with self.subTest(name):
                self.refusal(edited(raw, *changes), mesh_id, tex_id, viewer_uv_move.SHARED_UI)
        # A script that cannot be identified and only holds the material is left as before.
        _, record = body_record(edited(raw, ui_component(assembly="Assembly-CSharp.dll", namespace="Costume")), mesh_id)
        self.assertEqual(len(viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[0]), 3)

    def test_script_that_can_draw_the_selected_material_with_a_renderer_is_refused(self):
        # TextMeshPro gives its material to the renderer on its GameObject and
        # draws glyph quads with it; any script beside a renderer can do the same.
        raw, mesh_id, tex_id = fixture()
        script = ui_component(assembly="Assembly-CSharp.dll", namespace="Costume")
        cases = {"TextMeshPro": [ui_component(assembly="Unity.TextMeshPro.dll", namespace="TMPro")],
                 "script beside a renderer": [script, root_renderer]}
        for name, changes in cases.items():
            with self.subTest(name):
                self.refusal(edited(raw, *changes), mesh_id, tex_id, viewer_uv_move.SHARED_OBJECT)
        # The renderer alone changes nothing.
        _, record = body_record(edited(raw, root_renderer), mesh_id)
        self.assertEqual(len(viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[0]), 3)

    def test_script_that_holds_a_renderers_game_object_or_transform(self):
        # It can look the renderer up and give it another material, property
        # block or texture transform.
        raw, mesh_id, tex_id = fixture()
        skirt = edited(edited(raw, material_copy(20000), second_surface(20000)), own_game_object(20002, "Skirt"))
        self.assertEqual(self.report(skirt, mesh_id, tex_id)["protectedMaterials"], ["copy"])
        for name, path_id in (("GameObject", 20100), ("Transform", 20101)):
            with self.subTest(name):
                self.refusal(edited(skirt, script_binding(path_id)), mesh_id, tex_id, viewer_uv_move.SHARED_SURFACE)
        _, record = body_record(raw, mesh_id)
        game = record[4][0].read_typetree()["m_GameObject"]["m_PathID"]
        transform = next(obj.path_id for obj in record[5].values() if obj.type.name == "Transform"
                         and obj.read_typetree()["m_GameObject"]["m_PathID"] == game)
        for name, path_id in (("Body GameObject", game), ("Body Transform", transform)):
            with self.subTest(name):
                self.refusal(edited(raw, script_binding(path_id)), mesh_id, tex_id, viewer_uv_move.SWITCHED_MATERIAL)

    def test_far_uv_on_a_protected_surface_is_not_protected(self):
        # The rasterizer cannot represent a texel range at u = 1e20, where the
        # GPU reads frac(u) = 0, and float32 interpolation loses texels far out.
        raw, mesh_id, tex_id = fixture()
        near = edited(raw, material_copy(20000), uv_mesh(20021, [*SECOND_UV[:2], (-2., 2.)]),
                      mesh_renderer(20000, [20021]))
        self.assertEqual(self.report(near, mesh_id, tex_id)["protectedMaterials"], ["copy"])
        for far in (2.5, 1e10, 1e20):
            with self.subTest(far):
                source = edited(raw, material_copy(20000), uv_mesh(20021, [*SECOND_UV[:2], (far, .5)]),
                                mesh_renderer(20000, [20021]))
                self.refusal(source, mesh_id, tex_id, viewer_uv_move.SHARED_SURFACE)
        # A vertex no triangle uses does not count.
        _, record = body_record(raw, mesh_id)
        tree = streams_tree(record[2])
        data = bytearray(tree["m_VertexData"]["m_DataSize"])
        data[256:264] = np.array([1e20, .5], "<f4").tobytes()
        tree["m_VertexData"]["m_DataSize"] = bytes(data)
        uv, faces = viewer_uv_move._footprint(mesh_object(tree, (2018, 4)))
        self.assertEqual(uv[0, 0], np.float32(1e20))
        np.testing.assert_allclose(uv[faces[0]], SECOND_UV, rtol=0, atol=1e-7)

    def test_stray_texture_transform_value_is_not_trusted(self):
        raw, mesh_id, tex_id = fixture()
        copied = edited(raw, material_copy(20000))
        self.refusal(edited(copied, saved_colour("_MainTex_ST", 20000), second_surface(20000)), mesh_id, tex_id,
                     viewer_uv_move.SHARED_SURFACE)
        self.refusal(edited(raw, saved_colour("_MainTex_ST")), mesh_id, tex_id,
                     "UV enlargement requires material textures with ordinary UV scale and offset.")
        # Any other saved value is no texture transform.
        hdr = edited(copied, saved_colour("_MainTex_HDR", 20000), second_surface(20000))
        self.assertEqual(self.report(hdr, mesh_id, tex_id)["protectedMaterials"], ["copy"])

    def test_layout_that_both_numberings_fit_is_refused(self):
        # Only the declared Unity version would decide where UV0 is.
        raw, mesh_id, _ = fixture()
        _, record = body_record(raw, mesh_id)
        tree = two_numberings_tree(record[2])
        message = "^" + re.escape(viewer_uv_move.VERTEX_LAYOUT)
        for version in ((2018, 4), (2019, 4)):
            with self.subTest(version), self.assertRaisesRegex(ValueError, message):
                viewer_uv_move._footprint(mesh_object(tree, version))
        # The same channels with one size in both numberings read as before.
        same = deepcopy(tree)
        same["m_VertexData"]["m_Channels"][5]["format"] = same["m_VertexData"]["m_Channels"][6]["format"] = 2
        same["m_VertexData"]["m_DataSize"] = tree["m_VertexData"]["m_DataSize"][:352]
        for version in ((2018, 4), (2019, 4)):
            with self.subTest(version):
                uv, faces = viewer_uv_move._footprint(mesh_object(same, version))
                np.testing.assert_allclose(uv[faces[0]], SECOND_UV, rtol=0, atol=1e-7)

    def report(self, raw, mesh_id, tex_id):
        _, record = body_record(raw, mesh_id)
        return viewer_uv_move._materials(record, dict(record[0], id=str(tex_id)))[2]

    def test_reserved_surfaces_keep_their_texels_on_coarse_mips(self):
        original = np.zeros((16, 16, 4), dtype=np.uint8)
        original[..., 3] = 255
        source = np.full((16, 16, 4), 200, dtype=np.uint8)
        uv = np.array([[.125, .125], [.375, .125], [.375, .375], [.125, .375]])
        transform = viewer_uv_move.UVTransform((2, 2), (.1875, .1875))
        other = (np.array([[.5, .5], [.75, .5], [.5, .75]]), np.array([[0, 1, 2]]))
        with Image.fromarray(original) as image:
            result, shared = viewer_uv_move._patch_level(image, [(source, 1)], uv, transform.remap_uv(uv), [[0, 1, 2], [0, 2, 3]],
                [], transform, (1, 1, 0, 0, 0), [1_000_000], None, True, preserve_edges=True, smooth_edges=False,
                reserved=[other])
        kept = viewer_uv_move._triangle_texels(*other, 16, 16, True, (0, 0), [1_000_000])
        self.assertTrue(shared and kept.any())
        np.testing.assert_array_equal(result[kept], original[kept])
        self.assertTrue(np.any(result[~kept] != original[~kept]))


if __name__ == "__main__":
    unittest.main()
