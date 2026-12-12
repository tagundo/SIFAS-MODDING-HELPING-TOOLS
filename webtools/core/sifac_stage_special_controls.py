"""Read native spotlight descriptors and monitor commands from SIFAC stage sources."""

from math import isfinite
from struct import Struct

from .sifac_stage_timeline import read_timeline
from .sifac_stage_volume_beam import registered_shaft


_SPOTLIGHT = Struct("<3f4BI")
_MONITOR_COMMAND = Struct("<Hh")
# Opcode 114 is monitor event type 7 (eboot 0xbdc20): the listener sets the event's game-state
# condition to (first word != 0) ("0x999fe cmp word ptr [rax + 0x10], 0 ; 0x99a15 setne sil"), so
# 0 applies in normal play and any other value only in game state 4; the selector indexes the jump
# table at 0x5e9220.
_MONITOR_MODES = ("original", "rendererTexture", "movie")
# Opcode 115 is the same type-7 event with condition 2 (eboot 0x99b45 "movabs rsi, 0x200000007"); its
# value is the signed word at payload +0 and its start and length are the command's own frame and
# duration. Handler 0xbdc6d: brightness = (value - 1) / 99.0 (float at 0x5e91c0); only the fade path
# clamps it to 0..1 (0xbdd0f vmaxss / vblendvps with 1.0); the at-once path 0xbddbd stores it as is.
_BRIGHTNESS_COMMAND = Struct("<h2x")
# The monitor controller collects the stage materials whose names start with the 8 bytes 'monitor_'
# (strncmp at 0xbd77b..0xbd78c), so 'monitor', 'monitor02' and 'mon_002' are not monitor materials, and saves
# each one's MAD gEmissionColor (lookup 0xbd7cb). SetMonitorMode 0xbd1c0 writes that saved value back in modes
# 0-2 (0xbd2c0..0xbd2ed), writes gEmissionColor = (0, 0, 0, 1) in mode 3, the logo (0xbd460..0xbd473: the vector
# at 0xe9c0e0, copied from rodata 0x633100 at 0x42abc4), and writes nothing in higher modes (0xbd2af).
MONITOR_MATERIAL_PREFIX = "monitor_"
LOGO_EMISSION_COLOR = (0.0, 0.0, 0.0, 1.0)
# gProgramEmissionParam has no source: no MAD property names it and neither the name nor its hash is in the
# eboot, so it keeps the zero fill of an absent material parameter (0x49385b). ll3monitor multiplies its whole
# emission sum by gProgramEmissionParam.x, so the ll3monitor emission term is 0 whatever gEmissionColor holds.
# ll3model multiplies it by gProgramParam.x, which is 1 on a stage (ANALYSIS2 2.1).
PROGRAM_EMISSION_PARAM = (0.0, 0.0, 0.0, 0.0)
_MONITOR_PROGRAM = "ll3monitor"
_MODE_EMISSION = {"original": "mad", "rendererTexture": "mad", "movie": "mad", "logo": "logo"}


def is_monitor_material(name):
    """True for the materials the monitor controller drives: names starting with the 8 bytes 'monitor_'."""
    return name.startswith(MONITOR_MATERIAL_PREFIX)


def monitor_emission(material, program, mad_emission_color, mode=None):
    """The emission inputs of one stage material, given its fragment program name, its MAD gEmissionColor
    (RGBA) and the monitor mode in effect (None before any monitor command, else a read_monitor_commands mode).

    Returns gEmissionColor (the MAD value, or (0, 0, 0, 1) for a 'monitor_' material in logo mode) and
    emissionFactor, the factor the program puts on its whole emission sum: 0 for ll3monitor
    (gProgramEmissionParam.x), 1 otherwise (gProgramParam.x on a stage).
    """
    if mode is not None and mode not in _MODE_EMISSION:
        raise ValueError("Choose a SIFAC monitor mode from read_monitor_commands.")
    color = [float(value) for value in mad_emission_color]
    if len(color) != 4 or not all(map(isfinite, color)):
        raise ValueError("Invalid SIFAC MAD gEmissionColor.")
    source = "MAD"
    if is_monitor_material(material) and _MODE_EMISSION.get(mode) == "logo":
        color, source = list(LOGO_EMISSION_COLOR), "logo mode (0xbd473)"
    monitor_program = program.startswith(_MONITOR_PROGRAM)
    return {"material": material, "program": program, "monitorMaterial": is_monitor_material(material),
            "gEmissionColor": color, "gEmissionColorFrom": source,
            "emissionFactor": PROGRAM_EMISSION_PARAM[0] if monitor_program else 1.0,
            "emissionFactorFrom": ("gProgramEmissionParam.x (no source, 0)" if monitor_program
                                   else "gProgramParam.x (1 on a stage)")}


def decode_spotlight_fields(row):
    """Read the verified VolumeLight controls from one GMK kind 3 row."""
    if len(row) != 0x70:
        raise ValueError("Invalid SIFAC spotlight record size.")
    distance, angle, projection_value, alpha, projection_mode, renderer_mode, target, extra = (
        _SPOTLIGHT.unpack_from(row, 0x44)
    )
    if not all(map(isfinite, (distance, angle, projection_value))):
        raise ValueError("Invalid SIFAC spotlight parameters.")
    return {"fallbackDistance": distance, "angleDegrees": angle, "baseColorRgba8": [255, 255, 255, alpha],
            "projectionValue": projection_value, "projectionFlag": projection_mode,
            "rendererMode": 0 if renderer_mode == 1 else 1, "alternateTargetSelector": target,
            "additionalWord": extra}


def spotlight_bindings(effect, node_names, material_names):
    """Resolve the GMK prefix to the same stage attachment rows as the original.

    The kind-3 loader 0x22c470 walks the stage joints in NODE table order and creates one light for every joint
    whose name starts with the attachment (strncmp with the attachment's length, 0x22c513), so pass
    ``node_names`` in NODE order (``load_native`` passes ``model.bones``). No match creates no light. The
    material is looked up from the joint name's 'spotlight_gimmick' suffix (strstr 0x22c53f); the engine takes
    the first stage material whose name starts with that suffix (0x22c580). On all 30 PS4 stages that is the
    material this exact-name lookup returns (with ``load_native``'s source material names).
    """
    prefix = effect.get("attachment")
    if effect.get("kind") != 3 or not prefix:
        return []
    material_names = set(material_names)
    bindings = []
    for name in node_names:
        if name.startswith(prefix):
            material_index = name.find("spotlight_gimmick")
            material = name[material_index:] if material_index >= 0 else None
            bindings.append({"anchor": name, "material": material if material in material_names else None})
    return bindings


SPOTLIGHT_LIGHT_RULE = (
    "kind-3 spotlight light track (research r13 K5/K7/K9/K10, r18 Q4 = sifac_stage_program.KIND3_LIGHT_RULE; "
    "approved r13 7(b) item 2 for the 4-song rebuild: lights on, 8-frame fade-out, phase reset after the fade-out): "
    "play switches every light of the record on at once at the fade value 1.0 (op299 records: fade-in 0, blink mode "
    "0), each stage update sets on = value > 0 and intensity = value, the window W (duration + 34 ms) expires on "
    "lane frame ceil(W x 60) - 1, the value then falls 1/8 per frame to 0 and the gimmick stops (lights off); a "
    "re-fire of the same cue cuts the fade and switches the lights on at 1.0 again. compile_spotlight_cues("
    "light_values=True) reads these values from compile_cues(kind3='fade_driven') activations: each cue gains "
    "lightPlayValue, lightKeys (fadeValueKeys: [soundtrack seconds, value], linear between keys), lightsOffAt or "
    "lightsEndRule 'restarted', and lightStop (lightsOffAt, or the re-fire's onset, the last key); a cue with an "
    "engine kind-3 clip (kind3Clip) takes clipIn and clipSpeed from KIND3_FADE_RULE, whose clipIn is 0 (plus the take "
    "advance) after a completed fade-out: the phase reset. compile_shaft_windows(light='kind3') ends each window at "
    "min(lightStop, duration) instead of the cue window and gives it intensityKeys, the light keys clipped to the "
    "window (a key interpolated at a cut), which multiply baseLightIntensity")


def compile_spotlight_cues(cue_tracks, node_names, material_names, take_names, *, shafts=False,
                           light_values=False):
    """Join ordinary score windows to exact stage spotlight attachments and takes.

    ``shafts`` (default off): every cue gains ``registeredShaft``, ``sifac_stage_volume_beam.registered_shaft`` of
    its spotlight fields (None when the record is no registered shaft), for ``compile_shaft_windows``.
    ``light_values`` (default off): ``SPOTLIGHT_LIGHT_RULE``; needs cue tracks compiled with
    ``compile_cues(kind3='fade_driven')`` and refuses a kind-3 activation without its light values."""
    node_names = tuple(node_names)
    material_names = set(material_names)
    take_names = set(take_names)
    result = []
    for lane in cue_tracks:
        phase = 0.
        for event in lane["events"]:
            effect = event.get("stageSourceCue", {})
            if effect.get("kind") != 3 or "spotlight" not in effect:
                continue
            duration = event["duration"]
            if duration <= 0:
                continue
            motion = effect.get("clip")
            repeat = effect.get("loopMode") in (1, 3)
            cue = {"id": event["id"], "start": event["start"], "duration": duration,
                   "effect": effect["name"], "parameters": effect["spotlight"],
                   "bindings": spotlight_bindings(effect, node_names, material_names),
                   "motion": motion if motion in take_names else None,
                   "repeat": repeat, "clipIn": phase if repeat else 0.,
                   "sourceOrder": event["values"].get("sourceCueOrder", [len(result), 0]),
                   # compile_cues(rate="engine_double") marks the kind-3 clip time it does not replay at 1x.
                   **({"kind3Clip": event["values"]["kind3Clip"]} if "kind3Clip" in event["values"] else {})}
            if shafts:
                cue["registeredShaft"] = registered_shaft(effect["spotlight"])
            if light_values:
                cue.update(_light_values(event))
            result.append(cue)
            phase += duration
    return sorted(result, key=lambda event: (event["start"], event["sourceOrder"]))


def _light_values(event):
    """The ``SPOTLIGHT_LIGHT_RULE`` fields of one kind-3 activation."""
    values = event["values"]
    keys = values.get("fadeValueKeys")
    if ("lightPlayValue" not in values or not keys
            or ("lightsOffAt" in values) == (values.get("lightsEndRule") == "restarted")):
        raise ValueError("The SIFAC spotlight light track needs the kind-3 light values of every activation "
                         "(compile_cues with kind3='fade_driven', KIND3_LIGHT_RULE).")
    if any(not all(map(isfinite, key)) for key in keys) or any(
            later[0] < earlier[0] for earlier, later in zip(keys, keys[1:])) or keys[0][0] != event["start"]:
        raise ValueError("Invalid SIFAC kind-3 light keys.")
    light = {"lightPlayValue": values["lightPlayValue"], "lightKeys": [list(key) for key in keys]}
    if "lightsOffAt" in values:
        light.update(lightsOffAt=values["lightsOffAt"], lightStop=values["lightsOffAt"])
    else:
        light.update(lightsEndRule="restarted", lightStop=keys[-1][0])
    if "kind3Clip" in values and "clipIn" in values:  # KIND3_FADE_RULE: the engine clip phase, reset after a fade
        light.update(clipIn=values["clipIn"], clipSpeed=values["speed"])
    return light


SHAFT_LIGHT_RULES = ("window", "kind3")


def _clipped_keys(keys, first, last):
    """The linear keys inside [first, last], with interpolated keys at a cut boundary."""
    def value_at(time):
        if time <= keys[0][0]:
            return keys[0][1]
        for (left, low), (right, high) in zip(keys, keys[1:]):
            if left <= time <= right:
                return low if right == left else low + (high - low) * (time - left) / (right - left)
        return keys[-1][1]

    inside = [[time, value] for time, value in keys if first < time < last]
    return [[first, value_at(first)], *inside, [last, value_at(last)]]


def compile_shaft_windows(spotlight_cues, path_by_name, duration, *, light="window"):
    """Resolve registered shaft emitters to rig paths and half-open score windows.

    Needs ``compile_spotlight_cues(shafts=True)`` cues. ``light`` (default ``"window"``: the cue window at a constant
    baseLightIntensity, as before): ``"kind3"`` applies ``SPOTLIGHT_LIGHT_RULE`` (cues from
    ``compile_spotlight_cues(shafts=True, light_values=True)``): the window runs to the light stop and gains
    ``intensityKeys`` ([seconds, value] linear keys from 1.0 at the start through the 8-frame fade) and
    ``lightRule`` 'kind3'."""
    if not isfinite(duration) or duration <= 0:
        raise ValueError("Invalid SIFAC shaft playback duration.")
    if light not in SHAFT_LIGHT_RULES:
        raise ValueError("Choose a supported SIFAC shaft light rule.")
    windows = []
    for cue in spotlight_cues:
        shaft = cue["registeredShaft"]
        stop = cue["start"] + cue["duration"]
        if light == "kind3":
            if "lightStop" not in cue:
                raise ValueError("The kind-3 shaft light rule needs compile_spotlight_cues(light_values=True).")
            stop = cue["lightStop"]
        first, last = max(0., cue["start"]), min(duration, stop)
        if shaft is None or last <= first or not cue["bindings"]:
            continue
        try:
            targets = [path_by_name[binding["anchor"]] for binding in cue["bindings"]]
        except KeyError as error:
            raise ValueError(f"SIFAC shaft anchor is absent from the rig: {error.args[0]}") from error
        window = {"start": first, "end": last, "targets": targets, "shaft": shaft,
                  "baseLightRgba": [1., 1., 1., 1.], "baseLightIntensity": 1.}
        if light == "kind3":
            window.update(intensityKeys=_clipped_keys(cue["lightKeys"], first, last), lightRule="kind3")
        windows.append(window)
    return windows


def _brightness_command(track, event, fps):
    payload = bytes.fromhex(event["payload"])
    if len(payload) != _BRIGHTNESS_COMMAND.size:
        raise ValueError("Invalid SIFAC monitor brightness payload.")
    value, = _BRIGHTNESS_COMMAND.unpack(payload)
    start, length = event["sourceFrame"], event["sourceDuration"]
    raw = (value - 1) / 99.
    faded = min(max(raw, 0.), 1.)
    return {"sourceTrack": track["id"], "sourceFrame": start, "sourceDuration": length,
            "sourceIndex": event["index"], "sourceOpcode": 115, "condition": "brightness",
            "conditionValue": 2, "appliesInNormalPlay": True, "selector": value, "mode": None,
            "value": value, "brightness": raw if start == 0 else faded, "rawBrightness": raw,
            "fadeBrightness": faded,
            "startFrame": start, "lengthFrames": length, "startSeconds": start / fps,
            "lengthSeconds": length / fps, "appliesAtOnce": start == 0}


def read_monitor_commands(raw, fps=60):
    """Preserve authored monitor events, including unknown conditions and selectors.

    An opcode 114 first word of 0 applies in normal play (game state other than 4); any other value
    becomes condition 1 (eboot 0x99a15 setne) and applies only in game state 4. conditionValue keeps
    the authored word.
    Selector 0 is the material's own texture, 1 a renderer texture, 2 the song's monitor movie and
    3..9 the logo texture monitor_logo_NN with NN = selector - 3; other selectors are ignored.
    A row with a mode also says what the command does to the gEmissionColor of the 'monitor_' materials
    (is_monitor_material): gEmissionColorSource "mad" writes back the material's own MAD value (modes 0-2),
    "logo" writes gEmissionColor = LOGO_EMISSION_COLOR (0, 0, 0, 1). monitor_emission gives the result per
    material, including the zero ll3monitor emission term.

    Opcode 115 rows are brightness fades (condition 2, no game-state gate): the game fades from the
    current brightness to fadeBrightness = clamp((value - 1) / 99, 0, 1) over lengthFrames source
    frames, and applies rawBrightness = (value - 1) / 99 at once, unclamped, when startFrame is 0
    (also when the song is already past start + length or the length is at most a quarter of an
    engine counter read through 0x38df00, which this reader cannot know). brightness is the value
    the game writes when only startFrame decides. Source frames are 60 per second: the game turns
    its millisecond clock into frames with / 1000 * 60 (0xc3a50, floats at 0x5e9610).
    """
    if not fps > 0:
        raise ValueError("Choose a positive SIFAC timeline frame rate.")
    commands = []
    for track in read_timeline(raw):
        if track["kind"] != 4:
            continue
        for event in track["events"]:
            if event["opcode"] == 115:
                commands.append(_brightness_command(track, event, fps))
                continue
            if event["opcode"] != 114:
                continue
            payload = bytes.fromhex(event["payload"])
            if len(payload) != _MONITOR_COMMAND.size:
                raise ValueError("Invalid SIFAC monitor command payload.")
            condition, selector = _MONITOR_COMMAND.unpack(payload)
            row = {"sourceTrack": track["id"], "sourceFrame": event["sourceFrame"],
                   "sourceDuration": event["sourceDuration"], "sourceIndex": event["index"],
                   "condition": "normal" if condition == 0 else "state4",
                   "conditionValue": condition, "appliesInNormalPlay": condition == 0,
                   "selector": selector, "mode": None}
            if 0 <= selector <= 9:
                if selector < 3:
                    row["mode"] = _MONITOR_MODES[selector]
                else:
                    row.update(mode="logo", logoIndex=selector - 3, gEmissionColor=list(LOGO_EMISSION_COLOR))
                row["gEmissionColorSource"] = _MODE_EMISSION[row["mode"]]
            commands.append(row)
    return sorted(commands, key=lambda row: (row["sourceFrame"], row["sourceIndex"]))
