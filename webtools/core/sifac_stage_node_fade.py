"""Simulate the SIFAC renderer's near-camera node-alpha fade from source bytes (R18 adapter A11, gap C14).

Read-only. The rule is the eboot's (R18 D1c c14 trace, eboot 4a4205fe; anchors as VA):

- MAD node table: u16 count at +8, u32 offset at +0x14, rows of 0x60 bytes: name hash +0, name +4, flags w2 +8,
  w3 +0xc, w4 +0x10, far f32 +0x14, near f32 +0x18 (0x461534..0x461980). A row applies to the BML NODE with its
  name (hash, then strcmp: 0x46181e, 0x461832) and, for w2 & 0xc, to the FIRST draw entry of that node
  (0x4618c6..0x46191f; no entry: the row sets nothing). w2 & 8 sets entry+0x68 = far and node flag 0x400
  (0x46193e..0x46194a); w2 & 4 sets entry+0x6c = near and node flag 0x800 (0x46195a..0x461966).
- 0x46bd50 runs once per rendered frame for every draw entry of the stage model (render visits each per-frame
  model group once, visited bit 0x40 at 0x448270; 0x45bed0 -> 0x46bd50). With the 0x800 flag:
      d2 = f32((dx*dx + dy*dy) + (dz*dz + 0)),   d = entry+0x80 - camera+0x3d4        (0x46c048..0x46c06c)
      near*near > d2:  a = max(a - 16, 0)                                              (0x46c070, 0x46c07b..0x46c0a3)
      otherwise:       a = min(a + 16, 255) when a != 255                              (0x46c0af..0x46c0d9)
  a is byte 3 of node+0x44 (255 at load: [0xe8bc90] = 0xffffffff, 0x42a9bf / 0x45ff31). The rate is int16
  model+0x324 = 16, written only by the model constructor (0x45d10d); it has no time input. The alpha shown at
  rendered frame n is the value after the n-th step (the same frame's camera, 0x489087 -> 0x43f970 before the
  traversal). a == 0 also flags the entry undrawn (entry+0xac |= 4, 0x46c0a9; skipped at 0x45c850).
- entry+0x80 = node world matrix x local sphere centre; the local centre is zeroed (0x4604a8, 0x46059d) and only
  replaced by the NODE descriptor sphere when descriptor byte +0x66 > 0 (0x46146d). This module supports the
  exact world origin only: a node whose descriptor byte +0x66 is 0 and whose NODE chain has zero translations
  (the world centre is then exactly (0, 0, 0) whatever the rotations and scales). Anything else is refused.
- camera+0x3d4 = BSCM channel-0 position (0x441ef0 -> 0x4426e8; float32 lerp p = t*b + (1-t)*a at 0x4427d1..
  0x442839, held when the key mode byte is 2). No root matrix (player+0x60 & 1 is never set on the live path).

Not modelled here (separate gaps): the far fade (w2 & 8, refused), and the frustum cull of the radius-0 point at the
node origin that 0x46bd50 also applies (entry+0xac = 1, 0x46bfbb).
"""

from fractions import Fraction
import math
from struct import Struct, unpack_from

import numpy as np

from .sifac_stage_emission import _MAX_MAD_BYTES, _MAX_MODEL_BYTES, _name


RULE = ("SIFAC near-camera node fade (eboot 0x46bd50, R18 D1c c14): per rendered 60 Hz frame, "
        "d2 = f32((dx*dx + dy*dy) + (dz*dz + 0)) with d = node world origin - BSCM channel-0 camera position; "
        "if f32(near*near) > d2: a = max(a - 16, 0) else a = min(a + 16, 255); a = 255 at load; "
        "near = MAD node row +0x18 when w2 & 4, applied to the node's first draw entry")
RATE = 16
INITIAL_ALPHA = 255
NEAR_FLAG, FAR_FLAG = 0x04, 0x08
_MAX_NODE_ROWS = 4096
_MAX_NODES = 4096
_MAX_CAMERA_KEYS = 1 << 20
_CHUNK = Struct("<4sII")
_CAMERA_KEY = Struct("<II3f")
_F32 = np.float32


def _string(data, offset, *, empty=False):
    if empty and 0 < offset < len(data) and data[offset] == 0:
        return ""
    return _name(data, offset)


def read_mad_node_rows(data: bytes) -> dict:
    """Return the MAD node rows keyed by name: flags (w2), render words (w3/w4), far and near, as stored."""
    if not 60 <= len(data) <= _MAX_MAD_BYTES or data[:8] != b"mad\x00200\0":
        raise ValueError("Invalid SIFAC stage MAD node source.")
    count, = unpack_from("<H", data, 8)
    offset, = unpack_from("<I", data, 0x14)
    if count > _MAX_NODE_ROWS or count and (offset < 60 or offset + count * 0x60 > len(data)):
        raise ValueError("Invalid SIFAC stage MAD node table bounds.")
    rows = {}
    for index in range(count):
        row = offset + index * 0x60
        name_hash, name_offset, flags, render_bits, render_values = unpack_from("<5I", data, row)
        far, near = unpack_from("<2f", data, row + 0x14)
        name = _name(data, name_offset)
        if name in rows:
            raise ValueError("Duplicate SIFAC stage MAD node row.")
        rows[name] = {"index": index, "nameHash": name_hash, "flags": flags, "renderBits": render_bits,
                      "renderValues": render_values, "far": far, "near": near}
    return rows


def read_bml_nodes(data: bytes) -> dict:
    """Return the BML NODE descriptors (in NODE order), the MATE names and the DRAW records (node, mesh, material)."""
    if not 28 <= len(data) <= _MAX_MODEL_BYTES or data[:8] != b"BML\0\x10\0\0\0":
        raise ValueError("Invalid SIFAC stage BML node source.")
    nodes, materials, draws = [], [], []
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
        if tag == b"NODE":
            if size < 0x68 or len(nodes) >= _MAX_NODES:
                raise ValueError("Invalid SIFAC stage BML node record.")
            translation = unpack_from("<3f", data, start + 0x10)
            if not all(map(math.isfinite, translation)):
                raise ValueError("Invalid SIFAC stage BML node translation.")
            nodes.append({"name": _string(data, unpack_from("<Q", data, start)[0]),
                          "parent": _string(data, unpack_from("<Q", data, start + 8)[0], empty=True),
                          "parentIndex": unpack_from("<H", data, start + 0x60)[0],
                          "translation": list(translation), "sphereSource": data[start + 0x66]})
        elif tag == b"MATE":
            if size < 8:
                raise ValueError("Invalid SIFAC stage BML material record.")
            materials.append(_name(data, unpack_from("<Q", data, start)[0]))
        elif tag == b"DRAW":
            if size < 12:
                raise ValueError("Invalid SIFAC stage BML draw record.")
            draws.append(dict(zip(("node", "mesh", "material"), unpack_from("<3I", data, start))))
        offset = (end + 3) & ~3
    if any(draw["node"] >= len(nodes) or draw["material"] >= len(materials) for draw in draws):
        raise ValueError("A SIFAC stage BML draw has an invalid node or material index.")
    return {"nodes": nodes, "materials": materials, "draws": draws}


def _world_origin(nodes, index):
    """The exact world origin of a node (see the module notes), with its NODE chain; refuses anything else.

    The chain follows the parent index (u16 +0x60, 0xffff at a root), which must agree with the parent name (+8).
    """
    name = nodes[index]["name"]
    if nodes[index]["sphereSource"]:
        raise ValueError(f"The near-fade node '{name}' takes its sphere centre from its descriptor (byte +0x66 > 0); "
                         "only the zeroed local centre is supported.")
    chain, seen = [], set()
    while True:
        node = nodes[index]
        if any(value != 0 for value in node["translation"]):
            raise ValueError(f"The near-fade node chain of '{name}' has a non-zero translation at '{node['name']}'; "
                             "only the exact world origin is supported.")
        chain.append(node["name"])
        seen.add(index)
        parent = node["parentIndex"]
        if parent == 0xFFFF and not node["parent"]:
            return [0.0, 0.0, 0.0], chain
        if parent >= len(nodes) or parent in seen or nodes[parent]["name"] != node["parent"]:
            raise ValueError(f"The near-fade node chain of '{name}' has an inconsistent parent at '{node['name']}'.")
        index = parent


def near_fade_nodes(bml: bytes, mad: bytes) -> dict:
    """Return the BML nodes whose MAD row gives their draw entry the near fade, and the rows that apply to nothing.

    Each row: node, nodeIndex, drawEntry (DRAW ordinal), material (MATE name), near, origin, chain, row words.
    Refused (not traced): a far fade (w2 & 8) on a drawn node, a near/far node with several draw entries (only the
    first gets the distance, every entry steps the shared node alpha), and a node centre other than the origin.
    """
    model = read_bml_nodes(bml)
    rows = read_mad_node_rows(mad)
    nodes, draws = model["nodes"], model["draws"]
    by_name = {}
    for index, node in enumerate(nodes):
        by_name.setdefault(node["name"], []).append(index)
    faded, inert = [], []
    for name, row in rows.items():
        if not row["flags"] & (NEAR_FLAG | FAR_FLAG):
            continue
        matches = by_name.get(name, [])
        if not matches:
            inert.append({"row": name, "reason": "no BML NODE has this name; the row applies to nothing (0x461800)"})
            continue
        if len(matches) != 1:
            raise ValueError(f"The MAD node row '{name}' matches several BML nodes.")
        index, = matches
        entries = [ordinal for ordinal, draw in enumerate(draws) if draw["node"] == index]
        if not entries:
            inert.append({"row": name, "reason": "the node has no draw entry; the row sets no distance (0x46190e)"})
            continue
        if row["flags"] & FAR_FLAG:
            raise ValueError(f"The MAD node row '{name}' sets a far fade (w2 & 8), which is not traced.")
        if len(entries) != 1:
            raise ValueError(f"The near-fade node '{name}' has {len(entries)} draw entries; only one is supported.")
        if not math.isfinite(row["near"]):
            raise ValueError(f"The MAD node row '{name}' has an invalid near distance.")
        origin, chain = _world_origin(nodes, index)
        draw = draws[entries[0]]
        faded.append({"node": name, "nodeIndex": index, "drawEntry": entries[0],
                      "material": model["materials"][draw["material"]], "near": row["near"], "origin": origin,
                      "chain": chain, "row": {key: row[key] for key in ("index", "flags", "renderBits", "renderValues",
                                                                         "far", "near")}})
    return {"nodes": faded, "inert": inert}


def read_bscm_positions(data: bytes) -> list:
    """Return the BSCM channel-0 (camera position) keys as (frame, mode, x, y, z)."""
    if len(data) < 0x74 or data[:4] != b"BSCM":
        raise ValueError("Invalid SIFAC BSCM camera.")
    if data[9] & 1 or unpack_from("<H", data, 10)[0] != 4:
        raise ValueError("Unsupported SIFAC BSCM camera layout.")
    fps, = unpack_from("<f", data, 16)
    if fps != 60:
        raise ValueError("The SIFAC BSCM camera is not keyed at 60 frames per second.")
    count, = unpack_from("<I", data, 24)
    offset, = unpack_from("<Q", data, 84)
    if not 0 < count <= _MAX_CAMERA_KEYS or offset < 0x74 or offset + count * _CAMERA_KEY.size > len(data):
        raise ValueError("Invalid SIFAC BSCM camera position channel.")
    keys = [_CAMERA_KEY.unpack_from(data, offset + index * _CAMERA_KEY.size) for index in range(count)]
    if any(not all(map(math.isfinite, key[2:])) for key in keys) or any(
            left[0] >= right[0] for left, right in zip(keys, keys[1:])):
        raise ValueError("Invalid SIFAC BSCM camera position keys.")
    return keys


def sample_position(keys, frame):
    """The engine's float32 channel-0 sample at ``frame`` (0x441ef0 lookup, 0x4427d1 lerp, mode 2 holds)."""
    t = _F32(frame)
    if t <= _F32(keys[0][0]):
        return tuple(_F32(value) for value in keys[0][2:])
    low, high = 0, len(keys) - 1
    if t >= _F32(keys[high][0]):
        return tuple(_F32(value) for value in keys[high][2:])
    while high - low > 1:
        middle = (low + high) // 2
        if _F32(keys[middle][0]) <= t:
            low = middle
        else:
            high = middle
    left, right = keys[low], keys[high]
    if _F32(left[0]) == t or left[1] & 0xff == 2:
        return tuple(_F32(value) for value in left[2:])
    weight = _F32(_F32(t - _F32(left[0])) / _F32(right[0] - left[0]))
    return tuple(_F32(_F32(weight * _F32(b)) + _F32(_F32(_F32(1) - weight) * _F32(a)))
                 for a, b in zip(left[2:], right[2:]))


def squared_distances(origin, positions):
    """d2 = f32((dx*dx + dy*dy) + (dz*dz + 0)) per position, d = origin - position, in float32 per operation."""
    points = np.asarray(positions, dtype=_F32).reshape(-1, 3)
    d = np.asarray(origin, dtype=_F32)[None, :] - points
    squares = d * d
    return (squares[:, 0] + squares[:, 1]) + (squares[:, 2] + _F32(0))


def step_alpha(alpha, inside):
    """One 0x46bd50 step of the node alpha byte."""
    if inside:
        return max(alpha - RATE, 0)
    return alpha if alpha == 255 else min(alpha + RATE, 255)


def simulate(near, distances, initial=INITIAL_ALPHA):
    """The alpha after each rendered frame, for float32 squared distances (``squared_distances``)."""
    near2 = _F32(_F32(near) * _F32(near))
    alpha, sequence = initial, []
    for inside in (near2 > np.asarray(distances, dtype=_F32)).tolist():
        alpha = step_alpha(alpha, inside)
        sequence.append(alpha)
    return sequence


def linear_keys(sequence):
    """(frame, alpha) keys at every slope change; linear interpolation between them is exact at every frame."""
    if not sequence:
        raise ValueError("An empty node alpha sequence has no keys.")
    last = len(sequence) - 1
    frames = [0] + [i for i in range(1, last) if sequence[i] - sequence[i - 1] != sequence[i + 1] - sequence[i]]
    frames += [last] if last else []
    for start, stop in zip(frames, frames[1:]):
        for frame in range(start, stop + 1):
            if sequence[start] * (stop - start) + (sequence[stop] - sequence[start]) * (frame - start) != \
                    sequence[frame] * (stop - start):
                raise AssertionError("The linear node alpha keys do not reproduce every frame.")
    return [[frame, sequence[frame]] for frame in frames]


def song_frames(duration):
    """Song frames 0..N at 60 Hz inside [0, duration] (exact for the binary duration)."""
    if not (math.isfinite(duration) and 0 < duration <= 3600):
        raise ValueError("Choose the measured soundtrack duration.")
    return int(Fraction(duration) * 60) + 1


def compile_near_fades(bml: bytes, mad: bytes, camera: bytes, *, camera_start_frame: int, frames: int) -> dict:
    """Simulate every near-fade node on the MV camera: song frame n uses camera frame ``camera_start_frame + n``.

    The alpha entering song frame 0 is 255 only when no earlier camera frame (0 .. start - 1, the frames a
    pre-roll could render) is inside any near distance; otherwise it depends on what the engine rendered before
    the song, which is not traced, so the call is refused. The camera must have a key at or after the last song
    frame (no clamped tail).
    """
    if type(camera_start_frame) is not int or camera_start_frame < 0 or type(frames) is not int or frames <= 0:
        raise ValueError("Choose the MV camera start frame and a positive song frame count.")
    found = near_fade_nodes(bml, mad)
    keys = read_bscm_positions(camera)
    last = camera_start_frame + frames - 1
    if last > keys[-1][0]:
        raise ValueError("The MV camera ends before the last song frame.")
    positions = [sample_position(keys, camera_start_frame + n) for n in range(frames)]
    preroll = [sample_position(keys, frame) for frame in range(camera_start_frame)]
    nodes = []
    for row in found["nodes"]:
        near2 = _F32(_F32(row["near"]) * _F32(row["near"]))
        distances = squared_distances(row["origin"], positions)
        early = squared_distances(row["origin"], preroll) if preroll else np.zeros(0, dtype=_F32)
        if (near2 > early).any():
            raise ValueError(f"The MV camera is inside the near distance of '{row['node']}' before song frame 0; "
                             "the alpha at song frame 0 is not decidable.")
        sequence = simulate(row["near"], distances)
        margin = float(np.abs(distances.astype(np.float64) - float(near2)).min())
        keys_ = linear_keys(sequence)
        nodes.append({**row, "alpha": sequence, "linearKeys": keys_,
                      "framesBelow255": sum(value < 255 for value in sequence),
                      "framesZero": sum(value == 0 for value in sequence),
                      "framesInside": int((near2 > distances).sum()),
                      "minimumDistance": float(np.sqrt(distances.astype(np.float64).min())),
                      "minimumDistanceFrame": int(np.argmin(distances)),
                      "minimumMargin": margin,
                      "prerollMinimumDistance": (float(np.sqrt(early.astype(np.float64).min())) if len(early) else None)})
    return {"rule": RULE, "rate": RATE, "initialAlpha": INITIAL_ALPHA, "cameraStartFrame": camera_start_frame,
            "frames": frames, "cameraKeys": len(keys), "nodes": nodes, "inert": found["inert"]}
