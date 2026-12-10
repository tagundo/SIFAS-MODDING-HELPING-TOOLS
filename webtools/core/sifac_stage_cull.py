"""Read the SIFAC renderer's per-draw face culling from source BML bytes (R18 adapter A12a, gap C16).

Read-only. The rule is the eboot's (R18 D1c uv trace, eboot 4a4205fe; anchors as VA):

- BML load builds one mesh record per MESH chunk, in chunk order (0x460cb1 call 0x4700f0; the index is the MESH
  chunk counter [rsp+0x10], incremented at 0x460cd6). The record byte +0x1d is set to (MESH payload byte +0x5e == 0)
  (0x470119 ``80 7a 5e 00``, 0x470128 ``0f 94 47 1d``).
- A DRAW payload names its mesh with the u16 at +4 (0x46053e, stride 0x140, draw+0x20) and its material with the
  u16 at +8 (0x46051d, stride 0x220, draw+0x18); the materials are the MATE chunks in chunk order.
- The renderer reads the mesh record byte +0x1d (0x46cb25 / 0x46cb2c) and selects the rasterizer cull mode with
  table 0x63e038 = (0, 2, 1, 0) (0x47b380 -> 0x3e9090, PA_SU_SC_MODE_CNTL bits 0-1; front face CW at 0x3e90a0):
  MESH +0x5e == 0 -> CULL_BACK, any other value -> no culling.

A Unity material carries one cull state, so ``read_draw_cull`` requires one MESH +0x5e value for every draw of a
material and refuses a material whose draws mix values.
"""

from collections import defaultdict
from struct import Struct, unpack_from

from .sifac_stage_emission import _MAX_MODEL_BYTES, _name


RULE = ("SIFAC per-draw cull (eboot 0x4700f0 / 0x47b380, R18 D1c uv C16): mesh record +0x1d = (BML MESH payload "
        "byte +0x5e == 0); DRAW u16 +4 = MESH ordinal, u16 +8 = MATE ordinal; table 0x63e038 (0, 2, 1, 0): "
        "+0x5e == 0 -> Back, otherwise no culling")
BACK, NONE = "back", "none"
_CHUNK = Struct("<4sII")
_MESH_FLAG = 0x5e
_MAX_RECORDS = 1 << 16


def cull_of(value):
    """The rasterizer cull mode of a MESH payload byte +0x5e."""
    return BACK if value == 0 else NONE


def _chunks(data):
    offset = 28
    while offset + _CHUNK.size <= len(data):
        tag, size, flags = _CHUNK.unpack_from(data, offset)
        if tag == b"\0\0\0\0":
            break
        align = flags >> 16
        if flags & 0x100 or align & (align - 1):
            raise ValueError("Unsupported SIFAC stage BML chunk layout.")
        start = (offset + _CHUNK.size + max(align, 1) - 1) & -max(align, 1)
        end = start + size
        if end > len(data):
            raise ValueError("Invalid SIFAC stage BML chunk length.")
        yield tag, start, size
        offset = (end + 3) & ~3


def read_draw_cull(data: bytes) -> dict:
    """Return the source cull of every DRAW and of every drawn material of a BML.

    ``draws``: one row per DRAW chunk (draw ordinal, mesh ordinal, material name, MESH +0x5e byte, cull).
    ``materials``: name -> {"cull", "mesh5e" (the one byte value), "draws"}; refuses a material whose draws
    carry different MESH +0x5e values.
    """
    if not 28 <= len(data) <= _MAX_MODEL_BYTES or data[:8] != b"BML\0\x10\0\0\0":
        raise ValueError("Invalid SIFAC stage BML cull source.")
    materials, meshes, draws = [], [], []
    for tag, start, size in _chunks(data):
        if tag == b"MATE":
            if size < 8:
                raise ValueError("Invalid SIFAC stage BML material record.")
            materials.append(_name(data, unpack_from("<Q", data, start)[0]))
        elif tag == b"MESH":
            if size <= _MESH_FLAG:
                raise ValueError("Invalid SIFAC stage BML mesh record.")
            meshes.append(data[start + _MESH_FLAG])
        elif tag == b"DRAW":
            if size < 12:
                raise ValueError("Invalid SIFAC stage BML draw record.")
            draws.append((unpack_from("<H", data, start + 4)[0], unpack_from("<H", data, start + 8)[0]))
        if max(len(materials), len(meshes), len(draws)) > _MAX_RECORDS:
            raise ValueError("The SIFAC stage BML has too many records.")
    if len(set(materials)) != len(materials):
        raise ValueError("Duplicate SIFAC stage BML material name.")
    if any(mesh >= len(meshes) or material >= len(materials) for mesh, material in draws):
        raise ValueError("A SIFAC stage BML draw has an invalid mesh or material index.")
    rows, values = [], defaultdict(list)
    for index, (mesh, material) in enumerate(draws):
        name, value = materials[material], meshes[mesh]
        rows.append({"draw": index, "mesh": mesh, "material": name, "mesh5e": value, "cull": cull_of(value)})
        values[name].append(value)
    mixed = sorted(name for name, seen in values.items() if len(set(seen)) != 1)
    if mixed:
        raise ValueError("SIFAC stage materials draw with different MESH +0x5e cull values: " + ", ".join(mixed) + ".")
    return {"rule": RULE, "meshes": len(meshes), "draws": rows,
            "materials": {name: {"cull": cull_of(seen[0]), "mesh5e": seen[0], "draws": len(seen)}
                          for name, seen in sorted(values.items())}}
