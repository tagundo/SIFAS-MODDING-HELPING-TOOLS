"""Compile verified PS4 SIFAC stage group commands on the soundtrack clock."""
from bisect import bisect_right
import re
from struct import Struct

from . import sifac_stage_source, sifac_stage_timeline


_SCORE_HEADER = Struct("<4s7I")
_SCORE_RECORD = Struct("<HH7I")
_SCORE_LIMIT = 2 * 1024 * 1024
_CHART_MEMBER = re.compile(r"score_[0-9]+_[0-9]+_.+_ch1\.scd\Z", re.IGNORECASE)
_FPS = 60


def _read_score(data):
    if not 64 <= len(data) <= _SCORE_LIMIT or data[:4] != b"Scor":
        raise ValueError("Choose the SIFAC song's original channel 1 score.")
    _, length, count, tempo, division, lead, _, channel = _SCORE_HEADER.unpack_from(data)
    end = 64 + count * _SCORE_RECORD.size
    if length != len(data) or end > length or channel != 1 or not tempo or not division or lead > 3600_000:
        raise ValueError("Invalid SIFAC song score timing.")
    changes = {0: tempo}
    for _, kind, tick, value, *_ in _SCORE_RECORD.iter_unpack(memoryview(data)[64:end]):
        if kind == 2:
            if not 0 < value <= 60_000_000:
                raise ValueError("Invalid SIFAC song tempo.")
            changes[tick] = value
    time, previous, tempo = 0, 0, changes[0]
    timing = []
    for tick, next_tempo in sorted(changes.items()):
        time += (tick - previous) * tempo / division
        timing.append((time, next_tempo))
        previous, tempo = tick, next_tempo
    return lead, tuple(timing)


def score_clock(path):
    if path.suffix.casefold() not in {".pac", ".scd"}:
        raise ValueError("Choose the SIFAC song score SCD or score PAC.")
    limit = sifac_stage_source.MAX_SOURCE_BYTES if path.suffix.casefold() == ".pac" else _SCORE_LIMIT
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError("The SIFAC song score exceeds the import limit.")
    if path.suffix.casefold() == ".scd":
        return _read_score(raw)
    native, *_ = sifac_stage_source.decoder_modules()
    clocks = {_read_score(sifac_stage_source._decompress(data, native) if data.startswith(b"cmp\0") else data)
              for name, data in sifac_stage_source._arc(raw, native).items() if _CHART_MEMBER.fullmatch(name)}
    if len(clocks) != 1:
        raise ValueError("Choose a channel 1 score for this song. The PAC does not contain a single shared timing grid.")
    return clocks.pop()


def compile_cues(raw, cues, *, audio_lead, tempos, source_id, duration, take_names=()):
    """Return group activations for a linear replay of the ordinary PS4 stage track."""
    if not 0 < duration <= 3600 or not tempos:
        raise ValueError("Import the SIFAC soundtrack before building its stage cue program.")
    programs = [track for track in sifac_stage_timeline.read_timeline(raw) if track["kind"] == 3 and track["id"] == 1]
    if len(programs) != 1:
        raise ValueError("The selected SIFAC timeline does not contain one ordinary stage cue track.")

    groups = {}
    for ordinal, cue in enumerate(cues):
        identifiers = cue["unknownIds"]
        if identifiers[2] == -1 and 0 <= identifiers[1] <= 6:
            groups.setdefault(identifiers[1], []).append((ordinal, cue))

    lanes, active, phases = {}, {}, {}
    take_names = set(take_names)
    tempo_times = [time for time, _ in tempos]
    for event in sorted(programs[0]["events"], key=lambda event: (event["sourceFrame"], event["index"])):
        if event["opcode"] != 299 or len(event["payload"]) != 8:
            continue
        group = int.from_bytes(bytes.fromhex(event["payload"]), "little")
        frame = event["sourceFrame"]
        source_duration = event["sourceDuration"]
        onset = (audio_lead / 1000 + frame / _FPS) if frame else 0
        if onset >= duration:
            break
        beat = tempos[bisect_right(tempo_times, frame * 1_000_000 / _FPS) - 1][1]
        threshold = beat * _FPS // 4_000_000
        active_ms = source_duration * 1000 // _FPS if source_duration > threshold else 0
        stop = min(duration, onset + (active_ms + 34) / 1000)
        for ordinal, cue in groups.get(group, ()):
            lane = lanes.setdefault(ordinal, {"id": f"{source_id}:{ordinal}", "kind": "stage", "label": cue["name"],
                                               "sourceFormat": "sifac-stage-program", "events": []})
            previous = active.get(ordinal)
            if previous and previous["start"] + previous["duration"] > onset:
                previous["duration"] = onset - previous["start"]
            if previous:
                phases[ordinal] = phases.get(ordinal, 0) + previous["duration"]
            values = {"opcode": 299, "payload": event["payload"], "sourceFrame": frame,
                      "sourceDuration": source_duration, "gimmickGroup": group, "sourceCueKind": cue["kind"],
                      "sourceCueOrder": [event["index"], ordinal]}
            mode = cue.get("loopMode")
            if cue["kind"] == 1 and cue["clip"] in take_names and mode in (0, 1, 3):
                values.update(animationTake=cue["clip"], repeat=mode != 0, clipIn=phases.get(ordinal, 0) if mode else 0)
            elif cue["kind"] == 2 and cue["attachment"] and cue["index"] is not None:
                values.update(laserIndex=cue["index"], clipIn=phases.get(ordinal, 0))
            activation = {"id": f"{lane['id']}:{event['index']}", "label": cue["name"], "start": onset,
                          "duration": stop - onset, "stageSourceCue": cue, "values": values}
            lane["events"].append(activation)
            active[ordinal] = activation
    if not lanes:
        raise ValueError("The stage source has no cue for this song's ordinary stage commands.")
    return list(lanes.values())
