"""Read native spotlight descriptors and monitor commands from SIFAC stage sources."""

from math import isfinite
from struct import Struct

from .sifac_stage_volume_beam import registered_shaft
from .sifac_stage_timeline import read_timeline


_SPOTLIGHT = Struct("<3f4BI")
_MONITOR_COMMAND = Struct("<Hh")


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
                           "registeredShaft": registered_shaft(effect["spotlight"]),
                           "bindings": spotlight_bindings(effect, node_names, material_names),
                           "motion": motion if motion in take_names else None,
                           "repeat": repeat, "clipIn": phase if repeat else 0.,
                           "sourceOrder": event["values"].get("sourceCueOrder", [len(result), 0])})
            phase += duration
    return sorted(result, key=lambda event: (event["start"], event["sourceOrder"]))


def compile_shaft_windows(spotlight_cues, path_by_name, duration):
    """Resolve registered shaft emitters to rig paths and half-open score windows."""
    if not isfinite(duration) or duration <= 0:
        raise ValueError("Invalid SIFAC shaft playback duration.")
    windows = []
    for cue in spotlight_cues:
        shaft = cue["registeredShaft"]
        first, last = max(0., cue["start"]), min(duration, cue["start"] + cue["duration"])
        if shaft is None or last <= first or not cue["bindings"]:
            continue
        try:
            targets = [path_by_name[binding["anchor"]] for binding in cue["bindings"]]
        except KeyError as error:
            raise ValueError(f"SIFAC shaft anchor is absent from the rig: {error.args[0]}") from error
        windows.append({"start": first, "end": last, "targets": targets, "shaft": shaft,
                        "baseLightRgba": [1., 1., 1., 1.], "baseLightIntensity": 1.})
    return windows


def read_monitor_commands(raw):
    """Preserve authored monitor events, including disabled and unknown selectors."""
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
            enabled, selector = _MONITOR_COMMAND.unpack(payload)
            row = {"sourceTrack": track["id"], "sourceFrame": event["sourceFrame"],
                   "sourceDuration": event["sourceDuration"], "sourceIndex": event["index"],
                   "enabled": bool(enabled), "selector": selector, "mode": None}
            if enabled and 0 <= selector <= 9:
                if selector < 3:
                    row["mode"] = ("original", "movie", "renderTarget")[selector]
                else:
                    row.update(mode="logo", logoIndex=selector - 3)
            commands.append(row)
    return sorted(commands, key=lambda row: (row["sourceFrame"], row["sourceIndex"]))
