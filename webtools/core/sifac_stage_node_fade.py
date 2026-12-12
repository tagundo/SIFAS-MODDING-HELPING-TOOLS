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
- entry+0x80 = the draw's bounding-sphere centre in stage space. Its only writer is 0x46d910 (0x46d96c/77/7c), run
  by 0x464b20 after the hierarchy update 0x4ed870 in the model update 0x464d20 (sphere loop gated on model+0x16d &
  0x48, which stage models pass: 0x23c7b2 ORs 0x14c00 into +0x16c). In float32:
      centre = ((cx*W0 + cy*W1) + cz*W2) + W3        (W rows 0..3 = the node world matrix, row-vector form)
  c = NODE+0x4c, +0x50, +0x54 when NODE byte +0x66 != 0 or the NODE type byte +0x64 is 2 or 4 (0x460247..0x460255
  force the flag; copy 0x46146d..0x461480); otherwise c = 0 (entry constructor 0x4604a8, 0x46059d), and the centre
  is world row 3.
- W = L x W_parent, each row ((x*P0 + y*P1) + z*P2) + w*P3 in float32 (0x4ed870, node index order, parent u16
  NODE+0x60). A stage model's root matrix is the identity (0x23c7fd load, 0x23cca0 per frame). The local L
  (0x4ed3c0): row 3 = (NODE+0x10, +0x14, +0x18, 1); rows 0..2 from sincosf of NODE+0x28/+0x2c/+0x30 (radians):
      r0 = (cy*cz, cy*sz, -sy)
      r1 = (sy*(sx*cz) - cx*sz, cx*cz + sy*(sx*sz), sx*cy)
      r2 = (sx*sz + sy*(cx*cz), sy*(cx*sz) - sx*cz, cx*cy)
  then row i *= NODE scale s_i (+0x1c, +0x20, +0x24) only when some |s - 1| >= 1e-5. A node that a motion track
  drives is rebuilt from its track quaternion instead: 0x474620 normalises it (n2 = w*w + (z*z + (x*x + y*y)),
  q *= 1/sqrt(n2)) and 0x231610 builds the rows (``_quaternion_rows``), with the same scale gate. Static nodes keep
  their load-time centre (0x464d20 recomputes only when a local matrix changed).
- camera+0x3d4 = BSCM channel-0 position (0x441ef0 -> 0x4426e8; float32 lerp p = t*b + (1-t)*a at 0x4427d1..
  0x442839, held when the key mode byte is 2). No root matrix (player+0x60 & 1 is never set on the live path).

Unresolved centres: a NODE chain with a time-varying motion track (the stage motion clock and the 0x474620 key
sampling are not traced: st002's 20 animated balloons) or a constant track that differs from the NODE pose.
``near_fade_nodes`` lists such a node under 'unresolved' with the reason and still returns the other nodes (st002:
the static balloon_pole004 and balloon_star004); ``compile_near_fades`` refuses the stage while any node is
unresolved (whether a stage may be ported without some of its near-fade nodes is a maintainer decision). Also
refused: a decision closer to the near distance than the node's centre tolerance (``compile_near_fades``; PS4
sincosf and the constant-track sampling are not proven bit-exact here). Structural refusals: an inconsistent
parent, a parent after its child (0x4ed870 runs in node order), and a chain node type outside 0, 1, 2, 7 (flag
0x100: its world matrix is built outside 0x4ed870, not decoded).

Not modelled here (separate gaps): the far fade (w2 & 8, refused; 0x46bffd reads the same centre), and the frustum
cull that 0x46bd50 also applies (entry+0xac = 1, 0x46bfbb) to the box around this centre with radius NODE+0x58 x the
largest world row length (0x46da0b, 0x46da1e).
"""

from fractions import Fraction
import math
from struct import Struct, unpack_from

import numpy as np

from . import sifac_stage_material_curves as bma
from .sifac_stage_emission import _MAX_MAD_BYTES, _MAX_MODEL_BYTES, _name


RULE = ("SIFAC near-camera node fade (eboot 0x46bd50, R18 D1c c14): per rendered 60 Hz frame, "
        "d2 = f32((dx*dx + dy*dy) + (dz*dz + 0)) with d = draw sphere centre - BSCM channel-0 camera position; "
        "if f32(near*near) > d2: a = max(a - 16, 0) else a = min(a + 16, 255); a = 255 at load; "
        "near = MAD node row +0x18 when w2 & 4, applied to the node's first draw entry; "
        "centre = f32 ((cx*W0 + cy*W1) + cz*W2) + W3 (0x46d910), W = node world matrix (0x4ed870, root identity), "
        "c = NODE+0x4c when NODE+0x66 != 0 or NODE type +0x64 is 2 or 4, else 0 (0x460247, 0x46146d)")
RATE = 16
INITIAL_ALPHA = 255
NEAR_FLAG, FAR_FLAG = 0x04, 0x08
# Centre tolerance of a node = SINCOS_ULPS x (its centre shift for one ulp in every sincosf result, summed) + its
# pose deviation + DISTANCE_ROUNDING; a frame whose |sqrt(d2) - near| is not above it is refused (PS4 libm parity
# is not proven).
SINCOS_ULPS = 4
DISTANCE_ROUNDING = 1e-6
# A constant rotation track equals the NODE pose when its 0x231610 rows are within this of the euler rows.
POSE_TOLERANCE = 1e-6
_SPHERE_TYPES = (2, 4)            # 0x460247..0x460255: these types force the descriptor sphere
_HIERARCHY_TYPES = (0, 1, 2, 7)   # 0x4601fc/0x46023f: other types get node flag 0x100, skipped by 0x4ed870
_TRACK_VALUES = {0: Struct("<3f"), 2: Struct("<3f"), 3: Struct("<4f")}   # ANSK translation, scale, quaternion
_TRACK_NAMES = {0: "translation", 2: "scale", 3: "rotation"}
_MAX_NODE_ROWS = 4096
_MAX_NODES = 4096
_MAX_CAMERA_KEYS = 1 << 20
_MAX_TRACK_KEYS = 1 << 20
_CHUNK = Struct("<4sII")
_CAMERA_KEY = Struct("<II3f")
_F32 = np.float32
_ONE, _SCALE_EPSILON = _F32(1), _F32(1e-5)   # 0x636aec 1.0, 0x636af4 1e-5 (0x5f9b0c, 0x5f9b14 in 0x231610)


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
    """Return the BML NODE descriptors (in NODE order), the MATE names and the DRAW records (node, mesh, material).

    A NODE carries its name (+0), parent name (+8), translation (+0x10), scale (+0x1c), euler rotation in radians
    (+0x28), bounding-sphere centre (+0x4c), parent index (u16 +0x60), type (byte +0x64) and sphere flag (byte
    +0x66), as stored (float32 values as Python floats).
    """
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
            translation, scale, rotation = (unpack_from("<3f", data, start + at) for at in (0x10, 0x1c, 0x28))
            centre = unpack_from("<3f", data, start + 0x4c)
            if not all(map(math.isfinite, translation)):
                raise ValueError("Invalid SIFAC stage BML node translation.")
            if not all(map(math.isfinite, scale + rotation + centre)):
                raise ValueError("Invalid SIFAC stage BML node transform or sphere.")
            nodes.append({"name": _string(data, unpack_from("<Q", data, start)[0]),
                          "parent": _string(data, unpack_from("<Q", data, start + 8)[0], empty=True),
                          "parentIndex": unpack_from("<H", data, start + 0x60)[0],
                          "translation": list(translation), "scale": list(scale), "rotation": list(rotation),
                          "sphereCentre": list(centre), "type": data[start + 0x64],
                          "sphereSource": data[start + 0x66]})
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


def read_bma_joint_tracks(data: bytes, joints) -> dict | None:
    """Return the ANSK channels of the named joints in a decoded BMA member, or None without an ANSK chunk.

    ``{joint: {code: [(frame, values), ...]}}`` with the channel codes as stored (0 translation, 2 scale, 3 rotation
    quaternion x, y, z, w; any other code keeps its key frames with values None). Values are float32 as stored.
    """
    if not 24 <= len(data) <= bma._MAX_BYTES or data[:8] != b"ANHD\x0c\0\0\0":
        raise ValueError("Invalid SIFAC BMA joint animation source.")
    header, chunks = bma._read_chunks(data, b"ANSK")
    if header is None:
        return None
    table, track_count, channel_count = header
    if track_count > bma._MAX_TRACKS or channel_count > bma._MAX_CHANNELS:
        raise ValueError("SIFAC joint animation exceeds the channel limit.")
    view = memoryview(data)
    tracks = bma._payload(view, chunks, table, track_count * bma._TRACK.size) if track_count else b""
    found, seen, remaining = {}, set(), _MAX_TRACK_KEYS
    for name, channel_offset, _, count, _ in bma._TRACK.iter_unpack(tracks):
        channel_count -= count
        if channel_count < 0:
            raise ValueError("Invalid SIFAC joint animation channel count.")
        joint = bma._read_name(view, chunks, name)
        if joint in seen:
            raise ValueError("A SIFAC joint animation names one joint twice.")
        seen.add(joint)
        if joint not in joints:
            continue
        channels = {}
        payload = bma._payload(view, chunks, channel_offset, count * bma._CHANNEL.size) if count else b""
        for frame_offset, value_offset, keys, code in bma._CHANNEL.iter_unpack(payload):
            remaining -= keys
            if code in channels or remaining < 0:
                raise ValueError("Duplicate or excessive SIFAC joint animation channels.")
            channels[code] = []
            if not keys:
                continue
            frames = bma._payload(view, chunks, frame_offset, keys * bma._FRAME.size)
            value = _TRACK_VALUES.get(code)
            values = bma._payload(view, chunks, value_offset) if value else b""
            for frame, offset, _ in bma._FRAME.iter_unpack(frames):
                if value is None:
                    sample = None
                elif offset % 4 or offset + value.size > len(values):
                    raise ValueError("Invalid SIFAC joint animation key reference.")
                else:
                    sample = value.unpack_from(values, offset)
                if not math.isfinite(frame) or sample is not None and not all(map(math.isfinite, sample)):
                    raise ValueError("Non-finite SIFAC joint animation key.")
                channels[code].append((frame, sample))
        found[joint] = channels
    if channel_count:
        raise ValueError("Invalid SIFAC joint animation channel count.")
    return found


def _sincos(angle):
    value = float(_F32(angle))
    return _F32(math.sin(value)), _F32(math.cos(value))


def _euler_rows(rotation, sincos=None):
    """0x4ed3c0 static rows (sincosf of NODE+0x28/+0x2c/+0x30), float32 in the eboot's association."""
    (sx, cx), (sy, cy), (sz, cz) = sincos or [_sincos(angle) for angle in rotation]
    return [[cy * cz, cy * sz, -sy],
            [sy * (sx * cz) - cx * sz, cx * cz + sy * (sx * sz), sx * cy],
            [sx * sz + sy * (cx * cz), sy * (cx * sz) - sx * cz, cx * cy]]


def _quaternion_rows(quaternion):
    """0x474620 normalisation (0x474edf..0x474f2c) and the 0x231610 rows of a track quaternion (x, y, z, w)."""
    x, y, z, w = (_F32(value) for value in quaternion)
    length = np.sqrt(w * w + (z * z + (x * x + y * y)))
    inverse = _ONE / length if length > 0 else _F32(0)
    x, y, z, w = x * inverse, y * inverse, z * inverse, w * inverse
    xy, xz, yz, yw, xw, zw = x * y, x * z, y * z, y * w, x * w, z * w
    yy_zz, xx_zz, xx_yy = y * y + z * z, x * x + z * z, x * x + y * y
    return [[_ONE - (yy_zz + yy_zz), (xy + zw) + (xy + zw), (xz - yw) + (xz - yw)],
            [(xy - zw) + (xy - zw), _ONE - (xx_zz + xx_zz), (yz + xw) + (yz + xw)],
            [(xz + yw) + (xz + yw), (yz - xw) + (yz - xw), _ONE - (xx_yy + xx_yy)]]


def _local(node, quaternion=None, sincos=None):
    """The node's local matrix: rotation rows, scaled only when some |s - 1| >= 1e-5, row 3 = (T, 1)."""
    rows = _euler_rows(node["rotation"], sincos) if quaternion is None else _quaternion_rows(quaternion)
    scale = [_F32(value) for value in node["scale"]]
    if any(not abs(value - _ONE) < _SCALE_EPSILON for value in scale):
        rows = [[entry * factor for entry in row] for row, factor in zip(rows, scale)]
    return np.array([[*row, 0] for row in rows] + [[*node["translation"], 1]], dtype=_F32)


def _row_times(vector, matrix):
    """((x*M0 + y*M1) + z*M2) + w*M3 per float32 lane (0x4ed938..0x4eda1b)."""
    x, y, z, w = (_F32(value) for value in vector)
    return ((matrix[0] * x + matrix[1] * y) + matrix[2] * z) + matrix[3] * w


def _centre(nodes, chain, local_centre, quaternions, sincos=None):
    """f32 ((cx*W0 + cy*W1) + cz*W2) + W3 for the chain (node first), W = L x W_parent from the identity root."""
    world = np.identity(4, dtype=_F32)
    for index in reversed(chain):
        local = _local(nodes[index], quaternions.get(index), (sincos or {}).get(index))
        world = np.array([_row_times(row, world) for row in local], dtype=_F32)
    cx, cy, cz = (_F32(value) for value in local_centre)
    return ((world[0] * cx + world[1] * cy) + world[2] * cz) + world[3]


def _sincos_shift(nodes, chain, local_centre):
    """Sum over every sincosf result of the euler-built chain of the largest centre shift for one ulp up or down."""
    base = _centre(nodes, chain, local_centre, {}).astype(np.float64)
    total = 0.0
    for index in chain:
        pairs = [_sincos(angle) for angle in nodes[index]["rotation"]]
        for axis in range(3):
            for which in range(2):
                shifts = []
                for direction in (np.inf, -np.inf):
                    moved = [list(pair) for pair in pairs]
                    moved[axis][which] = np.nextafter(moved[axis][which], _F32(direction))
                    centre = _centre(nodes, chain, local_centre, {}, {index: [tuple(pair) for pair in moved]})
                    shifts.append(float(np.linalg.norm(centre.astype(np.float64) - base)))
                total += max(shifts)
    return total


def _chain(nodes, index):
    """The NODE chain from the node to its root (u16 +0x60, 0xffff at a root, agreeing with the parent name +8)."""
    name, chain = nodes[index]["name"], []
    while True:
        node = nodes[index]
        if node["type"] not in _HIERARCHY_TYPES:
            raise ValueError(f"The near-fade node chain of '{name}' has type {node['type']} at '{node['name']}'; its "
                             "world matrix is built outside 0x4ed870 (node flag 0x100), which is not traced.")
        chain.append(index)
        parent = node["parentIndex"]
        if parent == 0xFFFF and not node["parent"]:
            return chain
        if parent >= len(nodes) or parent in chain or nodes[parent]["name"] != node["parent"]:
            raise ValueError(f"The near-fade node chain of '{name}' has an inconsistent parent at '{node['name']}'.")
        if parent > index:
            raise ValueError(f"The near-fade node chain of '{name}' has a parent after its child at '{node['name']}'; "
                             "0x4ed870 builds the world matrices in node order.")
        index = parent


class UnresolvedCentre(ValueError):
    """The centre of one near-fade node is not decidable from the traced rules (a motion track on its chain)."""


def _pose_tracks(nodes, chain, name, tracks):
    """The constant track quaternions per chain node and motion.

    Refuses first any time-varying (or untraced) channel on the chain, then any constant channel that differs from
    the NODE pose: translation and scale exactly, rotation by POSE_TOLERANCE on the rows (UnresolvedCentre).
    """
    channels = [(index, motion, code, keys)
                for index in chain for motion, codes in tracks.get(nodes[index]["name"], ())
                for code, keys in sorted(codes.items()) if keys]
    for index, motion, code, keys in channels:
        kind, where = _TRACK_NAMES.get(code, f"code-{code}"), f"'{nodes[index]['name']}' ({motion})"
        if code not in _TRACK_VALUES:
            raise UnresolvedCentre(f"The near-fade node chain of '{name}' has an untraced {kind} track at {where}.")
        if len({values for _, values in keys}) != 1:
            raise UnresolvedCentre(f"The near-fade node chain of '{name}' has a time-varying {kind} track at {where}. "
                                   "Its centre moves with the stage motion clock and the 0x474620 key sampling, which "
                                   "are not traced: the rule for this node is unresolved.")
    found = []
    for index, motion, code, keys in channels:
        node, value = nodes[index], keys[0][1]
        kind = _TRACK_NAMES[code]
        if code == 3:
            rows = np.array(_quaternion_rows(value), dtype=np.float64)
            matches = np.abs(rows - np.array(_euler_rows(node["rotation"]), dtype=np.float64)).max() <= POSE_TOLERANCE
            found.append((motion, index, value))
        else:
            matches = list(value) == node[kind]
        if not matches:
            raise UnresolvedCentre(f"The near-fade node chain of '{name}' has a constant {kind} track at "
                                   f"'{node['name']}' ({motion}) that differs from the NODE pose; which stage motions "
                                   "play is not traced.")
    return found


def _sphere_centre(nodes, index, tracks):
    """The draw sphere centre of a node (see the module notes) and its record fields."""
    node = nodes[index]
    chain = _chain(nodes, index)
    uses_sphere = node["sphereSource"] != 0 or node["type"] in _SPHERE_TYPES
    local_centre = node["sphereCentre"] if uses_sphere else [0.0, 0.0, 0.0]
    posed = _pose_tracks(nodes, chain, node["name"], tracks)
    applied = {}
    for _, track_index, quaternion in posed:
        applied.setdefault(track_index, quaternion)
    centre = _centre(nodes, chain, local_centre, applied)
    others = [_centre(nodes, chain, local_centre, {})] if applied else []
    for motion in sorted({motion for motion, _, _ in posed}):
        others.append(_centre(nodes, chain, local_centre, {track_index: quaternion for label, track_index, quaternion
                                                           in posed if label == motion}))
    deviation = max((float(np.linalg.norm(other.astype(np.float64) - centre.astype(np.float64))) for other in others),
                    default=0.0)
    return {"centre": [float(value) for value in centre[:3]], "localCentre": [float(value) for value in local_centre],
            "chain": [nodes[link]["name"] for link in chain],
            "poseTracks": [{"node": nodes[track_index]["name"], "motion": motion} for motion, track_index, _ in posed],
            "poseDeviation": deviation, "sincosUlpShift": _sincos_shift(nodes, chain, local_centre)}


def _motion_tracks(motions, names):
    """{joint: [(motion, channels), ...]} for the named joints, motions in name order."""
    tracks = {}
    for motion, data in sorted(motions.items()) if names else ():
        for joint, channels in (read_bma_joint_tracks(data, names) or {}).items():
            tracks.setdefault(joint, []).append((motion, channels))
    return tracks


def near_fade_nodes(bml: bytes, mad: bytes, *, motions) -> dict:
    """Return the BML nodes whose MAD row gives their draw entry the near fade, the rows that apply to nothing and
    the near-fade nodes whose centre is unresolved.

    ``motions`` maps a name to each decoded BMA member the stage may play (``sifac_stage_source.read_motion_members``).
    Each row: node, nodeIndex, drawEntry (DRAW ordinal), material (MATE name), near, centre (the entry+0x80 sphere
    centre), localCentre (c), chain, poseTracks (constant tracks equal to the NODE pose; such a node is built from
    its track quaternion), poseDeviation (metres between the centre with and without those tracks), sincosUlpShift
    (metres the centre can move for one ulp in every sincosf result of the euler-built chain), row words.
    'unresolved': {node, nodeIndex, reason} per node whose chain has a time-varying motion track or a constant track
    that differs from its pose (UnresolvedCentre); the other nodes are still returned.
    Refused (not traced): a far fade (w2 & 8) on a drawn node, a near/far node with several draw entries (only the
    first gets the distance, every entry steps the shared node alpha), and the structural centre cases in the module
    notes.
    """
    model = read_bml_nodes(bml)
    rows = read_mad_node_rows(mad)
    nodes, draws = model["nodes"], model["draws"]
    by_name = {}
    for index, node in enumerate(nodes):
        by_name.setdefault(node["name"], []).append(index)
    linked = set()   # the nodes whose motion tracks matter: every flagged node and its parents
    for name, row in rows.items():
        index = by_name[name][0] if row["flags"] & (NEAR_FLAG | FAR_FLAG) and len(by_name.get(name, ())) == 1 else None
        while index is not None and index < len(nodes) and index not in linked:
            linked.add(index)
            index = nodes[index]["parentIndex"]
    tracks = _motion_tracks(motions, {nodes[index]["name"] for index in linked})
    faded, inert, unresolved = [], [], []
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
        try:
            sphere = _sphere_centre(nodes, index, tracks)
        except UnresolvedCentre as error:
            unresolved.append({"node": name, "nodeIndex": index, "reason": str(error)})
            continue
        draw = draws[entries[0]]
        faded.append({"node": name, "nodeIndex": index, "drawEntry": entries[0],
                      "material": model["materials"][draw["material"]], "near": row["near"], **sphere,
                      "row": {key: row[key] for key in ("index", "flags", "renderBits", "renderValues", "far",
                                                        "near")}})
    return {"nodes": faded, "inert": inert, "unresolved": unresolved}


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


def squared_distances(centre, positions):
    """d2 = f32((dx*dx + dy*dy) + (dz*dz + 0)) per position, d = centre - position, in float32 per operation."""
    points = np.asarray(positions, dtype=_F32).reshape(-1, 3)
    d = np.asarray(centre, dtype=_F32)[None, :] - points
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


def _distance_margins(near2, distances):
    """|sqrt(d2) - sqrt(f32 near^2)| per frame, in metres (float64 of the float32 values)."""
    return np.abs(np.sqrt(np.asarray(distances, dtype=np.float64)) - math.sqrt(float(near2)))


def compile_near_fades(bml: bytes, mad: bytes, camera: bytes, *, motions, camera_start_frame: int,
                       frames: int) -> dict:
    """Simulate every near-fade node on the MV camera: song frame n uses camera frame ``camera_start_frame + n``.

    ``motions`` as for ``near_fade_nodes``. A stage with any unresolved near-fade node (``near_fade_nodes``
    'unresolved') is refused as a whole: porting it without those nodes is a maintainer decision. The alpha entering song frame 0 is 255 only when no earlier camera frame
    (0 .. start - 1, the frames a pre-roll could render) is inside any near distance; otherwise it depends on what
    the engine rendered before the song, which is not traced, so the call is refused. It is also refused when any
    of those frames or a song frame is not farther from the near distance than the node's centre tolerance
    (SINCOS_ULPS x sincosUlpShift + poseDeviation + DISTANCE_ROUNDING), where a centre that far off could flip the
    decision. The camera must have a key at or after the last song frame (no clamped tail).
    """
    if type(camera_start_frame) is not int or camera_start_frame < 0 or type(frames) is not int or frames <= 0:
        raise ValueError("Choose the MV camera start frame and a positive song frame count.")
    found = near_fade_nodes(bml, mad, motions=motions)
    if found["unresolved"]:
        first = found["unresolved"][0]
        raise ValueError(f"{len(found['unresolved'])} near-fade node(s) of the stage have an unresolved centre, so the "
                         f"stage is refused as a whole. First: {first['reason']}")
    keys = read_bscm_positions(camera)
    last = camera_start_frame + frames - 1
    if last > keys[-1][0]:
        raise ValueError("The MV camera ends before the last song frame.")
    positions = [sample_position(keys, camera_start_frame + n) for n in range(frames)]
    preroll = [sample_position(keys, frame) for frame in range(camera_start_frame)]
    nodes = []
    for row in found["nodes"]:
        near2 = _F32(_F32(row["near"]) * _F32(row["near"]))
        distances = squared_distances(row["centre"], positions)
        early = squared_distances(row["centre"], preroll) if preroll else np.zeros(0, dtype=_F32)
        if (near2 > early).any():
            raise ValueError(f"The MV camera is inside the near distance of '{row['node']}' before song frame 0; "
                             "the alpha at song frame 0 is not decidable.")
        tolerance = SINCOS_ULPS * row["sincosUlpShift"] + row["poseDeviation"] + DISTANCE_ROUNDING
        margins = _distance_margins(near2, np.concatenate([early, distances]))
        if margins.min() <= tolerance:
            frame = int(np.argmin(margins)) - len(early)
            raise ValueError(f"The MV camera passes within {margins.min():.3g} m of the near distance of "
                             f"'{row['node']}' at song frame {frame}; the decision is closer than the centre "
                             f"tolerance {tolerance:.3g} m.")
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
                      "minimumDistanceMargin": float(margins.min()), "centreTolerance": tolerance,
                      "prerollMinimumDistance": (float(np.sqrt(early.astype(np.float64).min())) if len(early) else None)})
    return {"rule": RULE, "rate": RATE, "initialAlpha": INITIAL_ALPHA, "cameraStartFrame": camera_start_frame,
            "frames": frames, "cameraKeys": len(keys), "nodes": nodes, "inert": found["inert"]}
