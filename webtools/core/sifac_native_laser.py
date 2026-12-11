"""Prepare the PS4 SIFAC stage laser's source data for a native scene.

The mesh uses the source beam's local coordinate system (+Z forward), index
order and UVs. A renderer supplies the live emitter transform, converts basis
and UV orientation together, and chooses a separately verified material.
"""

import hashlib
import math
import struct

from . import sifac_stage_cues, sifac_stage_lighting, sifac_stage_program, sifac_stage_source


_TEXTURE = "laserbeam1.btx"
_GRID_INDICES = (1, 0, 4, 4, 0, 3, 3, 0, 5, 5, 0, 2, 4, 3, 7, 7, 3, 6, 6, 3, 8, 8, 3, 5)
_RAY_INDICES = _GRID_INDICES + tuple(index + 9 for index in _GRID_INDICES)
_FPS = 60
_LASER_PALETTE = "s_imageColorLaserbeam"
_RGBA = struct.Struct("4B")
_PALETTE_LENGTH = 23


def read_texture(archive):
    """Decode the selected local common/common_tex PAC without saving source media."""
    native, _, btx, _ = sifac_stage_source.decoder_modules()
    files = sifac_stage_source._arc(archive, native)
    if "common_tex.pac" in files:
        files = sifac_stage_source._arc(files["common_tex.pac"], native)
    return decode_texture(files.get(_TEXTURE, b""), decoder=btx)


def decode_texture(raw, *, decoder=None):
    if decoder is None:
        _, _, decoder, _ = sifac_stage_source.decoder_modules()
    if len(raw) < 64 or raw[:4] != b"btx\0" or raw[16] or raw[18] or raw[23]:
        raise ValueError("The original laserbeam1.btx is missing or has an unsupported texture format.")
    width, height = struct.unpack_from("<HH", raw, 8)
    offset, = struct.unpack_from("<I", raw, 24)
    if not (0 < width <= 2048 and 0 < height <= 2048 and 48 <= offset <= len(raw)
            and offset + width * height * 4 == len(raw)):
        raise ValueError("The original laserbeam1.btx has incomplete pixels.")
    texture = decoder.decode_btx(raw)
    if texture.name != "laserbeam1" or len(texture.rgba) != width * height * 4:
        raise ValueError("The original laserbeam1.btx has a different identity.")
    return {"name": texture.name, "width": width, "height": height, "rgba": texture.rgba,
            "sourceSha256": hashlib.sha256(raw).hexdigest(), "rgbaSha256": hashlib.sha256(texture.rgba).hexdigest()}


def _engine_joints(hierarchy):
    """Return the stage joints as (name, Unity path) pairs in depth-first pre-order of the hierarchy.

    This order is a reconstruction of the engine's joint order, and it is exact only for the match sets that
    ``_attachment_joints`` takes from it on the 30 PS4 stages, not for the whole joint list.

    The kind-2 laser loader 0x22c2e0 (and the kind-3 light loader 0x22c470) walks the stage model's joint
    array model+0x1c0 (count u16 at model+0x1c8, stride 0xf0) from index 0 upwards. That array is indexed by
    the BML NODE ordinal (a DRAW's u16 node selects [model+0x1c0] + node * 0xf0 at 0x460518), so the engine
    order is the NODE table order. The hierarchy does not carry the NODE ordinal (Elichika's stage writer
    refuses any other joint attribute). ``sifac_native_stage.build_hierarchy`` lists the joints breadth-first
    and keeps siblings in NODE order, so its depth-first pre-order is the NODE order only where the table is
    written subtree by subtree. Over the whole joint list that fails on st003, st011, st014, st015 and st105,
    which interleave extra roots elsewhere in their tables. It holds for every kind-2 and kind-3 prefix match
    set of the 30 stages, which the stage census test checks against the stored NODE tables; the breadth-first
    list order does not (st001 record 33, st002 record 40, st101 record 20, st111 record 70). A stage outside
    those 30 can get a different '#n' order than the engine's.
    """
    nodes = hierarchy["nodes"]
    paths, children, roots = [], [[] for _ in nodes], []
    for index, node in enumerate(nodes):
        name, parent = node["name"], node.get("parent")
        if (not isinstance(name, str) or not name or "/" in name or "\\" in name
                or parent is not None and (type(parent) is not int or not 0 <= parent < index)):
            raise ValueError("The stage laser emitter hierarchy is invalid.")
        paths.append(name if parent is None else paths[parent] + "/" + name)
        (roots if parent is None else children[parent]).append(index)
    order, pending = [], roots[::-1]
    while pending:
        index = pending.pop()
        order.append(index)
        pending.extend(children[index][::-1])
    return [(nodes[index]["name"], paths[index]) for index in order]


def _attachment_joints(attachment, joints):
    """The joints a kind-2 laser or kind-3 light attachment binds, in the order of ``joints``.

    The loaders compare strncmp(joint name, attachment, strlen(attachment)) == 0 (0x22c363 for lasers,
    0x22c513 for lights) for every joint and create one emitter or light per match, so the attachment is a
    name prefix: st015 record 3 'locate_ef_laser_' binds locate_ef_laser_001, 002, 004 and 003. No match
    creates nothing and is not an error (0x22e550 then loops over an empty emitter list).
    """
    return [(name, path) for name, path in joints if name.startswith(attachment)]


def _emitter_name(label, ordinal, count):
    """Name the emitter of one matched joint: the lane label for a single match (the names every exact match
    already had), else '<label>#<n>' with n counting the lane's matches from 1 in ``_engine_joints`` order."""
    return label if count == 1 else f"{label}#{ordinal + 1}"


def parse_laser_color_palette(character_params):
    """Decode the original laser-specific RGBA8 palette, in source index order."""
    section = sifac_stage_lighting._sections(character_params, (_LASER_PALETTE,)).get(_LASER_PALETTE)
    if section is None or len(section) != _PALETTE_LENGTH * _RGBA.size:
        raise ValueError("Invalid SIFAC character laser color palette.")
    return [list(rgba) for rgba in _RGBA.iter_unpack(section)]


def compile_schedule(timeline, gimmicks, lasers, hierarchy, *, audio_lead, tempos, duration,
                     character_params=None, controller_palette=None):
    """Resolve the ordinary BTL cue spans onto their named Unity stage rig paths.

    Load the stage mesh and its held transforms first. Each emitter's disjoint
    half-open spans are seconds on the soundtrack clock. ``phase`` restores
    elapsed time across a retrigger, including an editor seek into that span.
    Supply original character parameters and both controller indices to resolve
    selector-1, apply-mode-2 laser colors. Calls without them retain the
    authored LSB colors.

    A laser attachment is a joint name prefix (``_attachment_joints``): a lane gets one emitter per matching
    joint, in the joint order ``_engine_joints`` reconstructs (the engine's NODE order on the 30 PS4 stages),
    all with the lane's preset and spans. A lane with one match keeps the lane label as its emitter name;
    several matches are named '<label>#1', '<label>#2', ... A lane whose attachment matches no joint gets no
    emitter, as in the engine.
    """
    palette = None
    if character_params is not None or controller_palette is not None:
        if character_params is None or not isinstance(controller_palette, (list, tuple)) or (
                len(controller_palette) != 2 or any(type(index) is not int for index in controller_palette)):
            raise ValueError("Supply original SIFAC character parameters and two laser palette indices.")
        palette = parse_laser_color_palette(character_params)
    source = sifac_stage_cues.parse_gimmick_data(gimmicks)
    records = {row["index"]: row for row in sifac_stage_lighting.parse_stage_laser_data(lasers)["records"]}
    lanes = sifac_stage_program.compile_cues(timeline, source, audio_lead=audio_lead, tempos=tempos,
                                            source_id="laser", duration=duration)
    joints = _engine_joints(hierarchy)
    emitters, presets, palette_presets = [], {}, {}
    next_preset = max(records, default=-1) + 1
    for lane in lanes:
        events = [row for row in lane["events"] if "laserIndex" in row["values"] and row["duration"] > 0]
        if not events:
            continue
        identity = events[0]["values"]["laserIndex"]
        matches = _attachment_joints(events[0]["stageSourceCue"]["attachment"], joints)
        if not matches:
            continue
        target = identity
        color_source = {}
        if palette is not None:
            selector = events[0]["stageSourceCue"]["laserPalette"]
            if any(event["stageSourceCue"]["laserPalette"] != selector for event in events[1:]):
                raise ValueError(f"Laser {lane['label']} changes its source palette within a single lane.")
            if (selector["selectorMode"], selector["applyMode"]) != (1, 2):
                raise ValueError(f"Laser {lane['label']} needs a verified source palette selector and apply mode.")
            slot = selector["controllerSlot"]
            index = controller_palette[slot]
            if not 0 <= index < len(palette):
                index = 0  # The source getter falls back to the first palette entry.
            rgba = palette[index]
            key = identity, tuple(rgba)
            if key not in palette_presets:
                if identity in presets:
                    target = next_preset
                    next_preset += 1
                palette_presets[key] = target
            target = palette_presets[key]
            color_source = {"sourcePreset": identity, "sourcePaletteIndex": index}
        if target not in presets:
            record = records.get(identity, {})
            if ("beam" not in record or record["words"][13:16] != [0, 0, 0x42B40000]
                    or record["words"][18] != 0x43B40000):
                raise ValueError(f"The stage uses an unsupported laser preset {identity}.")
            midpoint, = struct.unpack("<f", struct.pack("<I", record["words"][12]))
            if not 0 < midpoint < 1:
                raise ValueError(f"The stage uses an unsupported laser midpoint in preset {identity}.")
            preset = {**record["beam"], "midpoint": midpoint}
            if palette is not None:
                preset.update(color=rgba, farAlpha=rgba[3])
            presets[target] = preset
        for ordinal, (_, path) in enumerate(matches):
            emitters.append({"name": _emitter_name(lane["label"], ordinal, len(matches)), "path": path,
                             "preset": target, **color_source,
                             "spans": [{"start": event["start"], "end": event["start"] + event["duration"],
                                        "phase": event["values"]["clipIn"]} for event in events]})
    return {"fps": _FPS, "presets": presets, "emitters": emitters}


def emitter_tick(emitter, time):
    """Read one active source fixture tick from the saved presentation clock."""
    for span in emitter["spans"]:
        if span["start"] <= time < span["end"]:
            return math.floor((time - span["start"] + span["phase"]) * _FPS + 1e-8)
    return None


def ray_mesh(endpoint, *, near_width, far_width, near_color, far_alpha, midpoint):
    """Build the two native crossed grids, 18 vertices and 48 indices per ray."""
    middle_width = near_width + (far_width - near_width) * midpoint
    source_alpha = near_color[3]
    positions, uv, colors = [], [], []
    for axis in (1, 0):
        for v, width, alpha in ((0, near_width, source_alpha),
                                (midpoint, middle_width, int(source_alpha + (far_alpha - source_alpha) * midpoint)),
                                (1, far_width, far_alpha)):
            for u, side in ((.5, 0), (0, 1), (1, -1)):
                position = [v * value for value in endpoint]
                position[axis] += side * width
                positions.append(position)
                uv.append([u, v])
                colors.append([*near_color[:3], alpha])
    return {"positions": positions, "uv0": uv, "colors": colors, "indices": list(_RAY_INDICES)}


def sample_preset(preset, tick):
    """Sample an ordinary fixed-spread LSB preset in its emitter's +Z beam frame."""
    interval = preset["visibleInterval"]
    if interval and tick % (2 * interval) >= interval:
        return []
    count = preset["rayCount"]
    tilt = math.radians(preset["tilt"])
    length = preset["length"]
    radius, end = math.sin(tilt) * length, math.cos(tilt) * length
    meshes = []
    for index in range(count):
        angle = math.radians(135 + tick * preset["rotation"] + index * (preset["spread"] / count))
        endpoint = (radius * math.cos(angle), radius * math.sin(angle), end)
        meshes.append(ray_mesh(endpoint, near_width=preset["nearWidth"], far_width=preset["farWidth"],
                               near_color=preset["color"], far_alpha=preset["farAlpha"], midpoint=preset["midpoint"]))
    return meshes
