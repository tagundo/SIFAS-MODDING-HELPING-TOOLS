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
from .sifac_stage_emission import _MAX_MODEL_BYTES, _float32, _name


RULE = ("SIFAC MATE texcoord transform (R18 D1c c19, sh_custom.pac d96d2034 ll3model-000/-030 and the builtin "
        "programs): tc.x = scl.x*(u + ofs.x), tc.y = scl.y*(v + ofs.y - 1) + 1 with ofs = MATE +0x28, "
        "scl = MATE +0x30 (vTexCoordOfs / vTexCoordScl set 0, eboot 0x46ecc0 -> 0x482780 / 0x4827a0); the fragment "
        "samples tColorMap0 (slot 0, the MATE stage-0 texture) at tc.xy. Port (V flipped on mesh and texture): "
        "_MainTex m_Scale = (scl.x, scl.y), m_Offset = (f32(ofs.x*scl.x) + 0.0, f32(-ofs.y*scl.y) + 0.0)")
WRAP_RULE = ("SIFAC MATE wrap (R18 D1c uv / c19): MATE +0x40 (U) / +0x41 (V) index eboot table 0x92d160 = "
             "(0, 2, 2, 0, 1, 3, 6, 0) -> GCN sampler CLAMP_X / CLAMP_Y (0x484504..0x484524); index 0 -> SQ_TEX_WRAP "
             "= Repeat, 1 and 2 -> SQ_TEX_CLAMP_LAST_TEXEL = Clamp, 4 -> SQ_TEX_MIRROR = Mirror; other indices refused")
WRAP_TABLE = (0, 2, 2, 0, 1, 3, 6, 0)
GNM_CLAMP = {0: "SQ_TEX_WRAP", 1: "SQ_TEX_MIRROR", 2: "SQ_TEX_CLAMP_LAST_TEXEL", 3: "SQ_TEX_MIRROR_ONCE_LAST_TEXEL",
             6: "SQ_TEX_CLAMP_BORDER"}
# Unity TextureWrapMode: Repeat 0, Clamp 1, Mirror 2.
UNITY_WRAP = {"Repeat": 0, "Clamp": 1, "Mirror": 2}
_MATE_WRAP = {0: "Repeat", 1: "Clamp", 2: "Clamp", 4: "Mirror"}
_OFFSET, _SCALE, _WRAP = 0x28, 0x30, 0x40
_PAIR = Struct("<2f")
_MAX_RECORDS = 1 << 16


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


def read_mate_uv(data: bytes) -> dict:
    """Return the texcoord transform and wrap of every MATE record of a stage BML, by material name.

    ``materials``: name -> {"payload" (BML offset), "uvOffset", "uvScale", "wrap" ([U, V] MATE indices)}. Refuses a
    record too short to hold the wrap bytes and a non-finite value.

    DRAW records name their MATE by index (+0x08). A name held by several MATE records (st102-st104) lists them in
    source order as {"mate" (MATE index), "payload", "draws" (indices of the DRAW records that use it)}: records whose
    transform and wrap bytes are identical keep those values and ``bmlRecords`` (no top-level ``payload``); records that differ
    keep only the values they share and ``bmlVariants`` (each with its own values), so no record is dropped.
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
    materials = {}
    for name, rows in records.items():
        if len(rows) == 1:
            materials[name] = rows[0][2]
            continue
        uses = [{"mate": index, "payload": row["payload"],
                 "draws": [draw for draw, mate in enumerate(draws) if mate == index]} for index, _, row in rows]
        if len({identity for _, identity, _ in rows}) == 1:
            # Each record keeps its own BML offset (light_bulb differs at +0x10), so no one payload stands for the name.
            materials[name] = {**{key: value for key, value in rows[0][2].items() if key != "payload"},
                               "bmlRecords": uses}
            continue
        values = [{key: value for key, value in row.items() if key != "payload"} for *_, row in rows]
        identities = [(identity[:8], identity[8:16], identity[16:]) for _, identity, _ in rows]
        shared = {key: values[0][key] for at, key in enumerate(("uvOffset", "uvScale", "wrap"))
                  if all(other[at] == identities[0][at] for other in identities)}
        materials[name] = {**shared, "bmlVariants": [{**use, **value} for use, value in zip(uses, values)]}
    return {"rule": RULE, "wrapRule": WRAP_RULE, "materials": materials}
