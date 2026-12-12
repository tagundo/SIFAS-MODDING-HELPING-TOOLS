"""Prepare the PS4 SIFAC stage laser's source data for a native scene.

The mesh uses the source beam's local coordinate system (+Z forward), index
order and UVs. A renderer supplies the live emitter transform, converts basis
and UV orientation together, and chooses a separately verified material.
"""

from fractions import Fraction
import hashlib
import math
import struct

from . import sifac_stage_cues, sifac_stage_lighting, sifac_stage_program, sifac_stage_source
from .sifac_stage_engine_rules import engine_expiry_update


_TEXTURE = "laserbeam1.btx"
_GRID_INDICES = (1, 0, 4, 4, 0, 3, 3, 0, 5, 5, 0, 2, 4, 3, 7, 7, 3, 6, 6, 3, 8, 8, 3, 5)
_RAY_INDICES = _GRID_INDICES + tuple(index + 9 for index in _GRID_INDICES)
_FPS = 60
_LASER_PALETTE = "s_imageColorLaserbeam"
_RGBA = struct.Struct("4B")
_PALETTE_LENGTH = 23

LASER_CUE_RULE = (
    "laser lanes on the scene cue clock (approved r18 section 5(b); D01 success ending): compile_schedule passes "
    "clock, dispatch_phase_ms, frame0, ending and appeal_frame to sifac_stage_program.compile_cues unchanged, so a "
    "kind-2 lane gets the onsets and windows of BTL_FIRE_RULE / FRAME0_RULE (btl_fire_milliseconds, btl_window, "
    "WINDOW_PAD_MS) and the (3, 1) / (3, 2) lanes of ENDING_RULE (ending_switch_frame), exactly as the scene takes "
    "do; no formula is repeated here. The rate and take-advance rules do not touch a laser: its clipIn is the LSB "
    "fixture time, not a clip (ENGINE_RATE_RULE, ENGINE_TAKE_ADVANCE_RULE). Defaults (nominal clock, frame-0 window "
    "from the audio start, no ending) keep the previous schedule")
BLINK_RULES = ("preset", "engine")
LASER_BLINK_RULE = (
    "laser blink (research r18 Q2a/Q2b and the Q2c correction, r20 C6 confirmed; approved for the 4-song rebuild, "
    "r18 section 5(b) item 2): a laser object hides its beam when P > 0 and (counter mod 2P) >= P (phase 2 "
    "0x230f40, 0x230f5c..0x230f9a), else shows it. P = laser obj+0x250, set at play from the static preset block "
    "0xe40070 (+0x18 at 0xe40088; 0x231230, 0x2312e3); 0x22e550 copies the LSB preset row there (row +0x18 = row "
    "word 6, standard_beam 'visibleInterval') and overwrites +0x18 with g+0x224 when g+0x224 >= 0 (0x22e5c5..0x22e5d0) "
    "(laser_blink_interval). The kind-2 loader sets g+0x224 = 0, op299 (0xbc150) runs stop(g, 1) and then play, "
    "stop(g, 1) of a running gimmick restores g+0x224 = -1, and a stop of a gimmick that is not running returns at "
    "once, so the first op299 fire of a record shows a steady beam (P = 0) and every later fire uses the row value "
    "(r18 Q2c correction); op 210 writes g+0x224 = p[0xc] (st1xx unit gimmicks only, never an op299 lane record). "
    "The counter obj+0x254 starts at 0 (ctor 0x2307e0) and goes up by one per frame while the laser task is enabled "
    "(phase 1 0x230e90, inc at 0x230ee3); no cue start resets it, so the blink phase carries across activations. "
    "blink='engine': every span gains visibleInterval (its P; the preset keeps the row value) and blinkPhase = "
    "counter / 60, where counter is the 60 Hz frames the lane's earlier activations kept the task enabled: an "
    "activation stopped by its window counts engine_expiry_update(W) + 1 frames (the span shows the expiry update, "
    "as the window span always did), one re-fired before that counts the 60 Hz update offset of the re-fire "
    "(KIND3_FADE_RULE's _update_offset), a zero-length one 0; so emitter_blink_tick gives the counter on every 60 Hz "
    "frame of a span. The counter is the blink's own clock (inside 0x22b000-0x23d000 its only reader is the blink "
    "test at 0x230f6c), so the span's phase, the fixture time that turns the rays (sample_preset's tick), stays the "
    "previous accumulated lane time; the engine clock of the ray turn was not traced. "
    "Not proven (r20 C6 verifier): the 60 Hz tick (flip pacing not traced), the bucket order of the laser "
    "task (the dispatch frame may already read counter + 1, and the expiry update may neither draw nor count), and "
    "writes to the counter outside 0x22b000-0x23d000. The counter at the audio start of a frame-0 fire includes the "
    "pre-roll frames, whose number is not traced (FRAME0_RULE), so a lane with a frame-0 activation and a later "
    "blinking one (P > 0) is refused")
INVALID_PRESET_RULES = ("refuse", "keep_previous")
LASER_INVALID_PRESET_RULE = (
    "invalid laser preset (research r18 CB10, section 5(a)): 0x22e550 copies a preset row into the static block "
    "0xe40070 only for a valid preset number (0 <= index < the LSB record count); for an invalid one (-1 or past "
    "the table) the block keeps the row of the previous laser start of the song, any record, including the blink "
    "interval that start wrote (+0x18), and no g+0x224 override is applied. invalid_preset='keep_previous' gives "
    "such an activation the preset and visibleInterval of the previous kind-2 start in dispatch order (zero-length "
    "starts and lanes without a bound joint included); it is refused when no laser started before it, with a "
    "controller palette (whose selector would apply to another record's row; not traced) and when one lane's "
    "activations resolve to different presets (one emitter preset per lane). 'refuse' (default) is the previous "
    "behaviour: an index of -1 gives no laser and an index past the table is refused. No op299 lane record of the "
    "30 PS4 stages has an invalid index (stage census), so this changes no PS4 song")
ENGINE_LASER_OPTIONS = {"clock": "btl_fire", "frame0": "btl_window", "blink": "engine",
                        "invalid_preset": "keep_previous"}


def laser_blink_interval(row_interval, override=-1):
    """The blink count P of a laser started from a valid preset row (``LASER_BLINK_RULE``): the gimmick's
    g+0x224 (op 210 p[0xc], 0 for the first op299 fire, -1 otherwise) when it is >= 0, else the row value (LSB row
    +0x18, ``standard_beam`` 'visibleInterval'). P = 0 is a steady beam."""
    if type(row_interval) is not int or not 0 <= row_interval <= 0xFFFFFFFF:
        raise ValueError("Invalid SIFAC laser preset blink interval.")
    if type(override) is not int or not -0x80000000 <= override <= 0x7FFFFFFF:
        raise ValueError("Invalid SIFAC laser blink interval override.")
    return override if override >= 0 else row_interval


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


def _is_laser_start(event):
    """A kind-2 activation the laser loader binds: a kind-2 record with an attachment (compile_cues gives the ones
    with a preset number ``laserIndex``; index -1 reaches the loader too, LASER_INVALID_PRESET_RULE)."""
    cue = event["stageSourceCue"]
    return cue["kind"] == 2 and bool(cue["attachment"])


def _enabled_frames(event, following):
    """The 60 Hz frames one laser activation keeps the laser task enabled (``LASER_BLINK_RULE``): the update offset
    of the lane's next activation when that comes first, else the window's expiry update + 1."""
    frames = None
    if following is None or following["start"] > event["start"] + event["duration"] + 1e-9:
        # Stopped by its window: duration is the window W (integer milliseconds) or the cap at the song duration.
        frames = engine_expiry_update(round(event["duration"] * 1000)) + 1 if event["duration"] > 0 else 0
    if following is not None:
        offset = sifac_stage_program._update_offset(Fraction(event["start"]), Fraction(following["start"]))
        frames = offset if frames is None else min(frames, offset)
    return max(0, frames)


def _laser_starts(lanes, records, *, blink, invalid_preset):
    """{id(activation): (preset number, blink count P)} for every laser start, in dispatch order
    (``LASER_BLINK_RULE``, ``LASER_INVALID_PRESET_RULE``); P is the row value under blink='preset'. An invalid
    preset number maps to None under invalid_preset='refuse'."""
    starts = [(event["values"]["sourceFrame"], *event["values"]["sourceCueOrder"], event)
              for lane in lanes for event in lane["events"] if _is_laser_start(event)]
    starts.sort(key=lambda row: row[:3])
    block, fired, resolved = None, set(), {}
    for _, _, ordinal, event in starts:
        index = event["stageSourceCue"]["index"]
        # g+0x224: 0 from the loader until the first stop(g, 1) of the running gimmick, which the second fire makes.
        override = -1 if ordinal in fired else 0
        fired.add(ordinal)
        if index is not None and 0 <= index < len(records):
            row = records[index].get("beam", {}).get("visibleInterval", records[index]["words"][6])
            block = index, laser_blink_interval(row, override if blink == "engine" else -1)
            resolved[id(event)] = block
        elif invalid_preset == "keep_previous":
            if block is None:
                raise ValueError(f"Laser {event['stageSourceCue']['name']} starts with an invalid preset number before "
                                 "any laser of the song started, so the static preset block it keeps is not known "
                                 "(LASER_INVALID_PRESET_RULE).")
            resolved[id(event)] = block
        else:  # the previous behaviour: index -1 gives no laser, another invalid number is an unsupported preset
            resolved[id(event)] = None if index is None else (index, 0)
    return resolved


def compile_schedule(timeline, gimmicks, lasers, hierarchy, *, audio_lead, tempos, duration,
                     character_params=None, controller_palette=None, clock="nominal", dispatch_phase_ms=0,
                     frame0="audio_start", ending=None, appeal_frame=None, blink="preset", invalid_preset="refuse"):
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

    Engine rules (opt-in; the defaults keep the previous schedule; ``ENGINE_LASER_OPTIONS`` plus the caller's
    ``ending`` and ``appeal_frame``): ``clock``, ``dispatch_phase_ms``, ``frame0``, ``ending`` and ``appeal_frame``
    go to ``compile_cues`` as for the scene takes (``LASER_CUE_RULE``). ``blink='engine'`` applies
    ``LASER_BLINK_RULE``: every span gains ``visibleInterval`` (0 = steady) and ``blinkPhase`` (the blink counter /
    60; ``phase``, the ray turn's fixture time, is unchanged); the schedule gains ``blink: 'engine'``, and a
    consumer must read the span's interval (``span_interval``) instead of the preset's and pass the blink tick
    (``emitter_blink_tick``) to ``sample_preset``. ``invalid_preset='keep_previous'`` applies
    ``LASER_INVALID_PRESET_RULE`` (CB10).
    """
    if blink not in BLINK_RULES:
        raise ValueError("Choose a supported SIFAC laser blink rule.")
    if invalid_preset not in INVALID_PRESET_RULES:
        raise ValueError("Choose a supported SIFAC invalid laser preset rule.")
    palette = None
    if character_params is not None or controller_palette is not None:
        if character_params is None or not isinstance(controller_palette, (list, tuple)) or (
                len(controller_palette) != 2 or any(type(index) is not int for index in controller_palette)):
            raise ValueError("Supply original SIFAC character parameters and two laser palette indices.")
        palette = parse_laser_color_palette(character_params)
    source = sifac_stage_cues.parse_gimmick_data(gimmicks)
    table = sifac_stage_lighting.parse_stage_laser_data(lasers)["records"]
    records = {row["index"]: row for row in table}
    lanes = sifac_stage_program.compile_cues(timeline, source, audio_lead=audio_lead, tempos=tempos,
                                            source_id="laser", duration=duration, clock=clock,
                                            dispatch_phase_ms=dispatch_phase_ms, frame0=frame0, ending=ending,
                                            appeal_frame=appeal_frame)
    engine = blink == "engine" or invalid_preset == "keep_previous"
    starts = _laser_starts(lanes, table, blink=blink, invalid_preset=invalid_preset) if engine else {}
    joints = _engine_joints(hierarchy)
    emitters, presets, palette_presets = [], {}, {}
    next_preset = max(records, default=-1) + 1
    for lane in lanes:
        if engine:
            fires = [row for row in lane["events"] if _is_laser_start(row) and starts[id(row)] is not None]
            events = [row for row in fires if row["duration"] > 0]
        else:
            events = [row for row in lane["events"] if "laserIndex" in row["values"] and row["duration"] > 0]
        if not events:
            continue
        identity = starts[id(events[0])][0] if engine else events[0]["values"]["laserIndex"]
        matches = _attachment_joints(events[0]["stageSourceCue"]["attachment"], joints)
        if not matches:
            continue
        if engine and any(starts[id(event)][0] != identity for event in events):
            raise ValueError(f"Laser {lane['label']} keeps different preset rows across its activations "
                             "(LASER_INVALID_PRESET_RULE), which one emitter preset cannot carry.")
        if engine and palette is not None and any(starts[id(event)][0] != event["stageSourceCue"]["index"]
                                                  for event in events):
            raise ValueError(f"Laser {lane['label']} keeps another laser's preset row (LASER_INVALID_PRESET_RULE), "
                             "and how its own palette selector applies to that row is not traced.")
        if engine:  # compile_cues gives no clipIn to a preset -1 start: the same accumulated lane time
            elapsed = dict(zip(map(id, lane["events"]),
                               [sum(row["duration"] for row in lane["events"][:position])
                                for position in range(len(lane["events"]))]))
        spans = [{"start": event["start"], "end": event["start"] + event["duration"],
                  "phase": event["values"]["clipIn"] if "clipIn" in event["values"] else elapsed[id(event)]}
                 for event in events]
        if blink == "engine":
            spans = [{**span, **blinks} for span, blinks in zip(spans, _engine_blinks(lane, fires, starts), strict=True)]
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
                             "preset": target, **color_source, "spans": [dict(span) for span in spans]})
    schedule = {"fps": _FPS, "presets": presets, "emitters": emitters}
    if blink == "engine":
        schedule["blink"] = "engine"
    return schedule


def _engine_blinks(lane, fires, starts):
    """The blink fields of one lane's spans under ``LASER_BLINK_RULE``: each activation's blink count and the
    counter it starts at (blinkPhase = counter / 60), one entry per activation with a duration. ``fires`` are the
    lane's laser starts in dispatch order, zero-length ones included."""
    blinks, counter, frame0 = [], 0, False
    for position, event in enumerate(fires):
        interval = starts[id(event)][1]
        if event["duration"] > 0:
            if frame0 and interval:
                raise ValueError(f"Laser {lane['label']} blinks after a frame-0 activation, whose blink counter at "
                                 "the audio start includes the untraced pre-roll frames (LASER_BLINK_RULE).")
            blinks.append({"visibleInterval": interval, "blinkPhase": counter / _FPS})
        frame0 = frame0 or event["values"]["sourceFrame"] == 0
        counter += _enabled_frames(event, fires[position + 1] if position + 1 < len(fires) else None)
    return blinks


def span_interval(emitter, preset, span):
    """The blink count of one span: its own ``visibleInterval`` (blink='engine') or the preset's."""
    return span.get("visibleInterval", preset["visibleInterval"])


def emitter_span(emitter, time):
    """The span of ``emitter`` active at soundtrack ``time``, or None."""
    for span in emitter["spans"]:
        if span["start"] <= time < span["end"]:
            return span
    return None


def emitter_tick(emitter, time):
    """Read one active source fixture tick from the saved presentation clock."""
    span = emitter_span(emitter, time)
    if span is None:
        return None
    return math.floor((time - span["start"] + span["phase"]) * _FPS + 1e-8)


def emitter_blink_tick(emitter, time):
    """The blink counter at soundtrack ``time`` (``LASER_BLINK_RULE``): from the span's ``blinkPhase`` under
    blink='engine', else the fixture tick (``emitter_tick``), which the previous schedule blinks on."""
    span = emitter_span(emitter, time)
    if span is None:
        return None
    phase = span.get("blinkPhase", span["phase"])
    return math.floor((time - span["start"] + phase) * _FPS + 1e-8)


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


def sample_preset(preset, tick, *, interval=None, blink_tick=None):
    """Sample an ordinary fixed-spread LSB preset in its emitter's +Z beam frame. ``interval`` (a span's
    ``visibleInterval``, ``span_interval``) replaces the preset's blink count and ``blink_tick`` (the blink counter,
    ``emitter_blink_tick``) the fixture tick in the blink test; the rays always turn on ``tick``."""
    if interval is None:
        interval = preset["visibleInterval"]
    if blink_tick is None:
        blink_tick = tick
    if interval and blink_tick % (2 * interval) >= interval:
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
