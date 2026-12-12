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

The cull is per draw (its MESH), not per MATE: the 16-byte DRAW payload holds no cull field, and st019's MATE records
house_b and house_c1 are drawn through MESH records with +0x5e 0 and 1. A Unity material carries one cull state, so
``read_draw_cull`` keeps one value for a material only when all its draws agree; a MATE record whose draws differ lists
them per value (``meshVariants``) instead, so a consumer can split it and no draw is dropped.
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


def _record_cull(seen):
    """The cull of one MATE record's (draw, MESH +0x5e) pairs: one value, or ``meshVariants`` when they differ."""
    by_value = defaultdict(list)
    for draw, value in seen:
        by_value[value].append(draw)
    if len(by_value) == 1:
        value, = by_value
        return {"cull": cull_of(value), "mesh5e": value}
    return {"meshVariants": [{"mesh5e": value, "cull": cull_of(value), "draws": draws}
                             for value, draws in sorted(by_value.items())]}


def read_draw_cull(data: bytes) -> dict:
    """Return the source cull of every DRAW and of every drawn material of a BML.

    ``draws``: one row per DRAW chunk (draw ordinal, mesh ordinal, material name, MESH +0x5e byte, cull).
    ``materials``: name -> {"cull", "mesh5e" (the one byte value), "draws"}. A MATE record whose draws carry
    different MESH +0x5e values (st019 house_b, house_c1) keeps only the draw count and ``meshVariants``: one
    {"mesh5e", "cull", "draws" (DRAW indices)} per value, in value order.

    A name held by several MATE records (st102-st104; DRAW +0x08 is the MATE index) lists them in source order as
    {"mate", "draws" (DRAW indices)}: when every drawn record has the same single MESH +0x5e value the name keeps that
    value and ``bmlRecords``; otherwise it keeps only the draw count and ``bmlVariants`` (each drawn record with its
    own "cull" and "mesh5e", or its own ``meshVariants`` when its draws differ), so no record is dropped.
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
    if any(mesh >= len(meshes) or material >= len(materials) for mesh, material in draws):
        raise ValueError("A SIFAC stage BML draw has an invalid mesh or material index.")
    rows, values, mates = [], defaultdict(lambda: defaultdict(list)), defaultdict(list)
    for index, name in enumerate(materials):
        mates[name].append(index)
    for index, (mesh, material) in enumerate(draws):
        name, value = materials[material], meshes[mesh]
        rows.append({"draw": index, "mesh": mesh, "material": name, "mesh5e": value, "cull": cull_of(value)})
        values[name][material].append((index, value))
    out = {}
    for name, by_mate in sorted(values.items()):
        cull = {mate: _record_cull(seen) for mate, seen in by_mate.items()}
        entry = {"draws": sum(map(len, by_mate.values()))}
        single = {value.get("mesh5e") for value in cull.values()}
        if len(single) == 1 and None not in single:
            entry = {**next(iter(cull.values())), **entry}
        elif len(mates[name]) == 1:
            entry.update(next(iter(cull.values())))
        if len(mates[name]) > 1:
            uses = [{"mate": mate, "draws": [draw for draw, _ in by_mate.get(mate, ())]} for mate in mates[name]]
            if "mesh5e" in entry:
                entry["bmlRecords"] = uses
            else:
                entry["bmlVariants"] = [{**use, **cull.get(use["mate"], {})} for use in uses]
        out[name] = entry
    return {"rule": RULE, "meshes": len(meshes), "draws": rows, "materials": out}
