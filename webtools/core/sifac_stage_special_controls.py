"""Read native spotlight descriptors and monitor commands from SIFAC stage sources."""

from math import isfinite
from struct import Struct

from .sifac_stage_timeline import read_timeline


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
    """Resolve the GMK prefix to the same stage attachment rows as the original."""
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


def compile_spotlight_cues(cue_tracks, node_names, material_names, take_names):
    """Join ordinary score windows to exact stage spotlight attachments and takes."""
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
            result.append({"id": event["id"], "start": event["start"], "duration": duration,
                           "effect": effect["name"], "parameters": effect["spotlight"],
                           "bindings": spotlight_bindings(effect, node_names, material_names),
                           "motion": motion if motion in take_names else None,
                           "repeat": repeat, "clipIn": phase if repeat else 0.,
                           "sourceOrder": event["values"].get("sourceCueOrder", [len(result), 0])})
            phase += duration
    return sorted(result, key=lambda event: (event["start"], event["sourceOrder"]))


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
                    row.update(mode="logo", logoIndex=selector - 3)
            commands.append(row)
    return sorted(commands, key=lambda row: (row["sourceFrame"], row["sourceIndex"]))
