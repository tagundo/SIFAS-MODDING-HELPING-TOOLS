"""Read the declared inputs of PS4 SIFAC shader programs from the shader archive (shader/ps4/sh_custom.pac).

The archive is a tree of ARC containers (layout of tools/sifac_native.parse_arc; sh_custom.pac d96d2034...:
ll3model -> ll3model.pac -> BlShaderArchive -> BlShaderGroup). A program is one BlShaderGroup entry (type 'SHG')
named like its MAD shader row (for example ll3model-10000000); its children are one SARC and one SHP per variant.
Each SHP holds an 'OrbShdr' metadata block (R18 D1c c19, st011/d1/d1c/c19/scripts/orb.py):
  +0x1c u32 buffer count, +0x24 u32 constant count, +0x28 u32 sampler count, records from +0x38:
  buffers 0x18 B each, constants 0x24 B each (relative name pointer at +0x1c), samplers 0x10 B each
  (API slot at +0x08, relative name pointer at +0x0c); a relative pointer is relative to its own address.
read_program_inputs returns, per program, how many of its variants declare each sampler and constant: a program
that declares no tEnvMap in any variant cannot sample an environment cube, whatever the MAD binds to it.
Read only; nothing is executed.
"""

from hashlib import sha256
from struct import unpack_from


ENV_SAMPLER = "tEnvMap"
ENV_CONSTANT = "gEnvironmentColor"
_ARC = b"ARC\0"
_ORB = b"OrbShdr"
_MAX_ARCHIVE_BYTES = 256 << 20
_MAX_ENTRIES = 1 << 16
_MAX_DEPTH = 4
_MAX_RECORDS = 4096
_MAX_NAME = 256


def _align(value, size=0x20):
    return (value + size - 1) // size * size


def _name(data, offset):
    stop = data.find(b"\0", offset, min(len(data), offset + _MAX_NAME))
    if not 0 <= offset < stop:
        raise ValueError("Invalid SIFAC shader archive name.")
    return data[offset:stop].decode("latin1")


def _entries(data, base):
    """(type, name, name record offset, hash, data offset, size) of one ARC level; offsets are absolute."""
    if len(data) < 0x30 or data[:4] != _ARC:
        raise ValueError("Invalid SIFAC shader archive container.")
    count, = unpack_from("<I", data, 8)
    if count > _MAX_ENTRIES or 0x30 + 4 * count > len(data):
        raise ValueError("Invalid SIFAC shader archive entry count.")
    offsets = unpack_from(f"<{count}I", data, 0x30)
    pos = _align(0x30 + 4 * count)
    out = []
    for offset in offsets:
        if pos + 20 > len(data) or offset + 8 > len(data):
            raise ValueError("Invalid SIFAC shader archive entry table.")
        tag = data[pos:pos + 4].split(b"\0", 1)[0].decode("latin1")
        _, _, digest, _, name_size, _ = unpack_from("<HHIHHI", data, pos + 4)
        name = data[pos + 20:pos + 20 + name_size].split(b"\0", 1)[0].decode("latin1")
        record = pos
        pos = _align(pos + 20 + name_size)
        size, local = unpack_from("<II", data, offset)
        start = offset + local
        if not 0 <= start <= start + size <= len(data):
            raise ValueError("Invalid SIFAC shader archive entry bounds.")
        out.append((tag, name, base + record, digest, base + start, size))
    return out


def _groups(data, base=0, depth=0, found=None):
    found = {} if found is None else found
    for tag, name, record, digest, start, size in _entries(data, base):
        blob = data[start - base:start - base + size]
        if tag == "SHG":
            found.setdefault(name, []).append((record, digest, start, blob))
        elif blob[:4] == _ARC and depth < _MAX_DEPTH:
            _groups(blob, start, depth + 1, found)
    return found


def _declared(shp):
    """(sampler names, constant names) of one SHP's OrbShdr block."""
    at = shp.find(_ORB)
    if at < 0 or at + 0x38 > len(shp):
        raise ValueError("A SIFAC shader program variant has no OrbShdr block.")
    buffers, = unpack_from("<I", shp, at + 0x1c)
    constants, samplers = unpack_from("<II", shp, at + 0x24)
    if max(buffers, constants, samplers) > _MAX_RECORDS:
        raise ValueError("Invalid SIFAC shader program metadata counts.")
    pos = at + 0x38 + 0x18 * buffers
    names = {"constants": [], "samplers": []}
    for kind, count, width, pointer in (("constants", constants, 0x24, 0x1c), ("samplers", samplers, 0x10, 0x0c)):
        for _ in range(count):
            if pos + width > len(shp):
                raise ValueError("Invalid SIFAC shader program metadata bounds.")
            names[kind].append(_name(shp, pos + pointer + unpack_from("<I", shp, pos + pointer)[0]))
            pos += width
    return names["samplers"], names["constants"]


def read_program_inputs(data: bytes, programs) -> dict:
    """Per program name: its archive anchors and, for every declared sampler and constant, the number of variants
    (SHP children) that declare it. Each program must occur exactly once in the archive."""
    if not 0 < len(data) <= _MAX_ARCHIVE_BYTES:
        raise ValueError("The SIFAC shader archive exceeds the import limit.")
    groups = _groups(data)
    out = {}
    for program in sorted(set(programs)):
        hits = groups.get(program, [])
        if len(hits) != 1:
            raise ValueError(f"The SIFAC shader archive holds {len(hits)} programs named {program}.")
        record, digest, start, blob = hits[0]
        samplers, constants, variants = {}, {}, 0
        for tag, _, _, _, child, size in _entries(blob, start):
            if tag != "SHP":
                continue
            variants += 1
            declared = _declared(blob[child - start:child - start + size])
            for table, names in ((samplers, declared[0]), (constants, declared[1])):
                for name in set(names):
                    table[name] = table.get(name, 0) + 1
        if not variants:
            raise ValueError(f"The SIFAC shader program {program} has no variants.")
        out[program] = {"nameRecord": record, "hash": digest, "data": start, "size": len(blob),
                        "sha256": sha256(blob).hexdigest(), "variants": variants,
                        "samplers": dict(sorted(samplers.items())), "constants": dict(sorted(constants.items()))}
    return out
