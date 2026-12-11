"""Read the SIFAC stage material UV transform and sampler wrap from source BML bytes (R18 adapter A10b, gap C19).

Read-only. The rule is the source's (R18 D1c uv and c19 traces; eboot 4a4205fe, anchors as VA; shader archive
shader/ps4/sh_custom.pac sha256 d96d2034123726698dfd9d1e3fe690837a0bf39a0a4b344c8f2268b6cfe83ad1):

- A MATE payload holds the texcoord offset at +0x28 and the scale at +0x30 (two float32 each; loaded to M+0x28 at
  0x460a14/0x460a19 and to M+0x38 at 0x46081e/0x460822) and the U/V wrap indices at +0x40/+0x41 (0x460aae..0x460abb,
  M+0x108). Every draw uploads them for texcoord set 0 (0x46ecc0: vfunc+0xe0 = 0x482780 -> ctx+0x4b4 vTexCoordOfs,
  vfunc+0xe8 = 0x4827a0 -> ctx+0x534 vTexCoordScl, names 0x63b8a6 / 0x63b8b3) and bind the MATE stage-0 texture to
  sampler slot 0 = tColorMap0 (0x46ee69 -> 0x482740, 0x48e182).
- The vertex programs read set 0 only (.xy) and compute (sh_custom.pac ll3model-000 key 0, 0x5c2b2c0..0x5c2b304,
  the same in all 64 variants of ll3model-000 and ll3model-030 and in all 96 builtin texcoord vertex programs):
  ``tc.x = scl.x * (u + ofs.x)``, ``tc.y = scl.y * (v + ofs.y - 1) + 1``. The fragment programs sample slot 0 at
  ``tc.xy`` unmodified (ll3model-00000000 0x8ad0c, every variant of every st011 program group).
- The sampler wrap comes from table 0x92d160 = (0, 2, 2, 0, 1, 3, 6, 0), indexed by the MATE byte and written to the
  GCN sampler CLAMP_X / CLAMP_Y fields (0x484504..0x484524): SQ_TEX_WRAP = 0, SQ_TEX_MIRROR = 1,
  SQ_TEX_CLAMP_LAST_TEXEL = 2, SQ_TEX_MIRROR_ONCE_LAST_TEXEL = 3, SQ_TEX_CLAMP_BORDER = 6.

The Unity port flips V on the mesh (v_m = 1 - v) and stores textures bottom-up, so the Unity sample of the same
texel is ``1 - tc.y = scl.y * (v_m - ofs.y)``: ``_MainTex`` m_Scale = (scl.x, scl.y) and m_Offset =
(ofs.x * scl.x, -ofs.y * scl.y), each product rounded to float32 and normalized with + 0.0 (-0.0 -> 0.0). The
wrap indices map to Unity only where the hardware mode has an exact Unity equivalent and the c19 build plan names
it: 0 -> Repeat, 1 and 2 -> Clamp (clamp to the last texel), 4 -> Mirror. Every other index is refused.
"""

from math import isfinite
from struct import Struct, unpack_from

from .sifac_stage_cull import _chunks
from .sifac_stage_emission import _MAX_MODEL_BYTES, _float32, _name, program_family, read_mad_programs


RULE = ("SIFAC MATE texcoord transform (R18 D1c c19, sh_custom.pac d96d2034 ll3model-000/-030 and the builtin "
        "programs): tc.x = scl.x*(u + ofs.x), tc.y = scl.y*(v + ofs.y - 1) + 1 with ofs = MATE +0x28, "
        "scl = MATE +0x30 (vTexCoordOfs / vTexCoordScl set 0, eboot 0x46ecc0 -> 0x482780 / 0x4827a0); the fragment "
        "samples tColorMap0 (slot 0, the MATE stage-0 texture) at tc.xy. Port (V flipped on mesh and texture): "
        "_MainTex m_Scale = (scl.x, scl.y), m_Offset = (f32(ofs.x*scl.x) + 0.0, f32(-ofs.y*scl.y) + 0.0)")
WRAP_RULE = ("SIFAC MATE wrap (R18 D1c uv / c19): MATE +0x40 (U) / +0x41 (V) index eboot table 0x92d160 = "
             "(0, 2, 2, 0, 1, 3, 6, 0) -> GCN sampler CLAMP_X / CLAMP_Y (0x484504..0x484524); index 0 -> SQ_TEX_WRAP "
             "= Repeat, 1 and 2 -> SQ_TEX_CLAMP_LAST_TEXEL = Clamp, 4 -> SQ_TEX_MIRROR = Mirror; other indices refused")
UV_PROGRAM_RULE = (
    "SIFAC texcoord transform by vertex program (r21 M10, M11; sh_custom.pac d96d2034 GCN and program constants): "
    "ll3model-000/001/010/020/030/031/100/130 and ll3model_nofog-00 apply offset and scale (RULE); ll3monitor, water "
    "and sea declare only vTexCoordOfs and compute tc = uv + ofs (ll3monitor key 0 0x600a988: v_add_f32 of cb "
    "0x90/0x94, no scale term), the RULE with scale (1, 1); fur_simple-0 declares neither and passes TexCoord0 "
    "through; any other vertex program is refused (not checked). A material without a "
    "program (or a later record of a repeated MATE name) uses the program-less builtin vertex program, whose "
    "metadata (BlShaderArchive 0x63e050) declares both; its code is not decoded, so that entry says decoded False. "
    "A component the program does not read is the identity: st008 s08_BGyuka_mt (fur_simple-0) keeps its UVs and "
    "ignores its MATE scale (8, 8)")
# The vertex programs the 30 stages bind, checked in r21 M10 -> (reads the offset, reads the scale).
_PROGRAM_UV = {**{f"ll3model-{key}": (True, True) for key in ("000", "001", "010", "020", "030", "031", "100", "130")},
               "ll3model_nofog-00": (True, True), "ll3monitor": (True, False), "water": (True, False),
               "sea": (True, False), "fur_simple-0": (False, False)}
VERTEX_UV_RULE = (
    "SIFAC stage vertex UVs (r21 E11-E14): the decoder layout equals the engine's for all 3293 stage meshes; UVs are "
    "float32 in the source and stay float32 end to end, unclamped and unedited. st005 Trus_mesh holds 26 uv0 rows up "
    "to about 5.8e12 (float16 would make them inf) and st002 wall meshes hold uv1 up to about 6.7e4; both are "
    "original data, so a magnitude refusal or a float16 store is wrong. uv1 is never read by the st002 pixel "
    "programs (ll3model-00000000 interpolates TexCoord0.xy only), so it may be kept or dropped")
WRAP_TABLE = (0, 2, 2, 0, 1, 3, 6, 0)
GNM_CLAMP = {0: "SQ_TEX_WRAP", 1: "SQ_TEX_MIRROR", 2: "SQ_TEX_CLAMP_LAST_TEXEL", 3: "SQ_TEX_MIRROR_ONCE_LAST_TEXEL",
             6: "SQ_TEX_CLAMP_BORDER"}
# Unity TextureWrapMode: Repeat 0, Clamp 1, Mirror 2.
UNITY_WRAP = {"Repeat": 0, "Clamp": 1, "Mirror": 2}
_MATE_WRAP = {0: "Repeat", 1: "Clamp", 2: "Clamp", 4: "Mirror"}
_OFFSET, _SCALE, _WRAP = 0x28, 0x30, 0x40
_PAIR = Struct("<2f")
_MAX_RECORDS = 1 << 16
# Per-record values that never stand for a repeated name as a whole.
_RECORD_ONLY = ("payload", "programUv")


def unity_wrap(index):
    """The Unity wrap of a MATE wrap index: {"index", "gnm", "unity", "unityWrapMode"}; refuses undecoded indices."""
    if type(index) is not int or index not in _MATE_WRAP:
        raise ValueError(f"The SIFAC MATE wrap index {index!r} has no decoded Unity equivalent.")
    return {"index": index, "gnm": GNM_CLAMP[WRAP_TABLE[index]], "unity": _MATE_WRAP[index],
            "unityWrapMode": UNITY_WRAP[_MATE_WRAP[index]]}


def main_tex_st(uv_offset, uv_scale):
    """The Unity ``_MainTex`` texture transform of a MATE offset / scale: {"scale": [sx, sy], "offset": [ox, oy]}."""
    values = [*uv_offset, *uv_scale]
    if len(uv_offset) != 2 or len(uv_scale) != 2 or not all(type(v) in (int, float) and isfinite(v) for v in values):
        raise ValueError("The SIFAC MATE texcoord transform needs two finite offsets and two finite scales.")
    try:
        (ox, oy), (sx, sy) = ([_float32(v) for v in pair] for pair in (uv_offset, uv_scale))
        offset = [_float32(ox * sx) + 0.0, _float32(-(oy * sy)) + 0.0]
    except OverflowError:
        offset = [float("inf")]
    if not all(isfinite(v) for v in offset):
        raise ValueError("The SIFAC MATE texcoord transform overflows float32.")
    return {"scale": [sx, sy], "offset": offset}


def is_identity(texenv):
    """Whether a ``main_tex_st`` result leaves the texture coordinate unchanged (scale 1, offset 0)."""
    return texenv["scale"] == [1.0, 1.0] and texenv["offset"] == [0.0, 0.0]


def program_uv_components(vertex_program):
    """Which MATE texcoord components a vertex program applies (``UV_PROGRAM_RULE``): {"vertexProgram", "family",
    "offset", "scale", "decoded"}. ``vertex_program`` None is the program-less builtin (both, decoded False); a program
    the stages do not bind (not checked) is refused."""
    if vertex_program is None:
        return {"vertexProgram": None, "family": "builtin", "offset": True, "scale": True, "decoded": False}
    if vertex_program not in _PROGRAM_UV:
        raise ValueError(f"The texcoord transform of the SIFAC vertex program {vertex_program!r} is not decoded.")
    offset, scale = _PROGRAM_UV[vertex_program]
    return {"vertexProgram": vertex_program, "family": program_family(vertex_program), "offset": offset,
            "scale": scale, "decoded": True}


def program_uv(uv_offset, uv_scale, vertex_program):
    """The MATE offset / scale as the vertex program applies them, for ``main_tex_st``: a component the program does
    not read becomes the identity (offset (0, 0), scale (1, 1)). Returns ``program_uv_components`` plus "uvOffset",
    "uvScale" and "ignored" (the names of the non-identity components the program does not read)."""
    found = program_uv_components(vertex_program)
    offset = [float(value) for value in uv_offset] if found["offset"] else [0.0, 0.0]
    scale = [float(value) for value in uv_scale] if found["scale"] else [1.0, 1.0]
    ignored = [name for name, used, value, identity in (("offset", found["offset"], list(uv_offset), [0, 0]),
                                                        ("scale", found["scale"], list(uv_scale), [1, 1]))
               if not used and value != identity]
    return {**found, "uvOffset": offset, "uvScale": scale, "ignored": ignored}


def _vertex_program(programs):
    vertex = [row["shader"] for row in programs if row["kind"] == "vertex"]
    if len(vertex) > 1:
        raise ValueError("A SIFAC stage MAD material binds several vertex programs.")
    return vertex[0] if vertex else None


def read_mate_uv(data: bytes, mad: bytes | None = None) -> dict:
    """Return the texcoord transform and wrap of every MATE record of a stage BML, by material name.

    ``materials``: name -> {"payload" (BML offset), "uvOffset", "uvScale", "wrap" ([U, V] MATE indices)}. Refuses a
    record too short to hold the wrap bytes and a non-finite value.

    DRAW records name their MATE by index (+0x08). A name held by several MATE records (st102-st104) lists them in
    source order as {"mate" (MATE index), "payload", "draws" (indices of the DRAW records that use it)}: records whose
    transform and wrap bytes are identical keep those values and ``bmlRecords`` (no top-level ``payload``); records that differ
    keep only the values they share and ``bmlVariants`` (each with its own values), so no record is dropped.

    With the model's ``mad`` (default None = the previous output), every record also gets ``programUv``
    (``program_uv`` of its MATE values, ``UV_PROGRAM_RULE``): a single record at the top level, each entry of
    ``bmlRecords`` / ``bmlVariants`` otherwise. The first record of a name binds the MAD row's vertex program; a name
    with no MAD row and the later records of a repeated name have none (the builtin).
    """
    if not 28 <= len(data) <= _MAX_MODEL_BYTES or data[:8] != b"BML\0\x10\0\0\0":
        raise ValueError("Invalid SIFAC stage BML material UV source.")
    records, draws, count = {}, [], 0
    for tag, start, size in _chunks(data):
        if tag == b"DRAW":
            if len(draws) >= _MAX_RECORDS:
                raise ValueError("The SIFAC stage BML has too many records.")
            # A short record keeps its place so later DRAW indices stay exact.
            draws.append(unpack_from("<I", data, start + 8)[0] if size >= 12 else None)
            continue
        if tag != b"MATE":
            continue
        if size < _WRAP + 2 or count >= _MAX_RECORDS:
            raise ValueError("A SIFAC stage BML material record has no texcoord transform and wrap.")
        name = _name(data, unpack_from("<Q", data, start)[0])
        offset, scale = (list(_PAIR.unpack_from(data, start + at)) for at in (_OFFSET, _SCALE))
        if not all(map(isfinite, offset + scale)):
            raise ValueError("Invalid SIFAC stage material UV transform.")
        identity = data[start + _OFFSET:start + _SCALE + _PAIR.size] + data[start + _WRAP:start + _WRAP + 2]
        records.setdefault(name, []).append((count, identity, {
            "payload": start, "uvOffset": offset, "uvScale": scale,
            "wrap": [data[start + _WRAP], data[start + _WRAP + 1]]}))
        count += 1
    programs = None if mad is None else read_mad_programs(mad)
    materials = {}
    for name, rows in records.items():
        if programs is not None:
            vertex = _vertex_program(programs.get(name, ()))
            for at, (_, _, row) in enumerate(rows):
                row["programUv"] = program_uv(row["uvOffset"], row["uvScale"], vertex if at == 0 else None)
        if len(rows) == 1:
            materials[name] = rows[0][2]
            continue
        uses = [{"mate": index, "payload": row["payload"],
                 "draws": [draw for draw, mate in enumerate(draws) if mate == index],
                 **({"programUv": row["programUv"]} if "programUv" in row else {})} for index, _, row in rows]
        if len({identity for _, identity, _ in rows}) == 1:
            # Each record keeps its own BML offset (light_bulb differs at +0x10), so no one payload stands for the name.
            materials[name] = {**{key: value for key, value in rows[0][2].items() if key not in _RECORD_ONLY},
                               "bmlRecords": uses}
            continue
        values = [{key: value for key, value in row.items() if key not in _RECORD_ONLY} for *_, row in rows]
        identities = [(identity[:8], identity[8:16], identity[16:]) for _, identity, _ in rows]
        shared = {key: values[0][key] for at, key in enumerate(("uvOffset", "uvScale", "wrap"))
                  if all(other[at] == identities[0][at] for other in identities)}
        materials[name] = {**shared, "bmlVariants": [{**use, **value} for use, value in zip(uses, values)]}
    return {"rule": RULE, "wrapRule": WRAP_RULE, **({"programRule": UV_PROGRAM_RULE} if mad is not None else {}),
            "materials": materials}
