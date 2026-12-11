"""Read native spotlight descriptors and monitor commands from SIFAC stage sources."""

from math import isfinite
from struct import Struct

from .sifac_stage_timeline import read_timeline


_SPOTLIGHT = Struct("<3f4BI")
_MONITOR_COMMAND = Struct("<Hh")
# Opcode 114 is monitor event type 7 (eboot 0xbdc20): the first word is a game-state condition,
# the selector indexes the jump table at 0x5e9220.
_MONITOR_CONDITIONS = ("normal", "state4", "brightness")
_MONITOR_MODES = ("original", "rendererTexture", "movie")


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


def read_monitor_commands(raw):
    """Preserve authored monitor events, including unknown conditions and selectors.

    Condition 0 applies in normal play (game state other than 4), 1 only in game state 4, 2 is the
    brightness fade path (its selector is kept raw) and larger values are ignored by the game.
    Selector 0 is the material's own texture, 1 a renderer texture, 2 the song's monitor movie and
    3..9 the logo texture monitor_logo_NN with NN = selector - 3; other selectors are ignored.
    """
    commands = []
    for track in read_timeline(raw):
        if track["kind"] != 4:
            continue
        for event in track["events"]:
            if event["opcode"] != 114:
                continue
            payload = bytes.fromhex(event["payload"])
            if len(payload) != _MONITOR_COMMAND.size:
                raise ValueError("Invalid SIFAC monitor command payload.")
            condition, selector = _MONITOR_COMMAND.unpack(payload)
            row = {"sourceTrack": track["id"], "sourceFrame": event["sourceFrame"],
                   "sourceDuration": event["sourceDuration"], "sourceIndex": event["index"],
                   "condition": _MONITOR_CONDITIONS[condition] if condition < 3 else None,
                   "conditionValue": condition, "appliesInNormalPlay": condition == 0,
                   "selector": selector, "mode": None}
            if condition < 2 and 0 <= selector <= 9:
                if selector < 3:
                    row["mode"] = _MONITOR_MODES[selector]
                else:
                    row.update(mode="logo", logoIndex=selector - 3)
            commands.append(row)
    return sorted(commands, key=lambda row: (row["sourceFrame"], row["sourceIndex"]))
