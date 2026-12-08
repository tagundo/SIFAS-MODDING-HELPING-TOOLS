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


def _joint_paths(hierarchy):
    paths = []
    names = {}
    for index, node in enumerate(hierarchy["nodes"]):
        name, parent = node["name"], node.get("parent")
        if (not isinstance(name, str) or not name or "/" in name or "\\" in name
                or parent is not None and (type(parent) is not int or not 0 <= parent < index)):
            raise ValueError("The stage laser emitter hierarchy is invalid.")
        path = name if parent is None else paths[parent] + "/" + name
        paths.append(path)
        names.setdefault(name, []).append(path)
    return names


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
    paths = _joint_paths(hierarchy)
    emitters, presets, palette_presets = [], {}, {}
    next_preset = max(records, default=-1) + 1
    for lane in lanes:
        events = [row for row in lane["events"] if "laserIndex" in row["values"] and row["duration"] > 0]
        if not events:
            continue
        identity = events[0]["values"]["laserIndex"]
        attachment = events[0]["stageSourceCue"]["attachment"]
        matches = paths.get(attachment, [])
        if len(matches) != 1:
            raise ValueError(f"The stage needs one laser emitter named {attachment}.")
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
        emitters.append({"name": lane["label"], "path": matches[0], "preset": target, **color_source,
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
