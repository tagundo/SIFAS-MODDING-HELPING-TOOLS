"""Compile verified PS4 SIFAC stage group commands on the soundtrack clock."""
from fractions import Fraction
import re
from struct import Struct

from . import sifac_stage_source, sifac_stage_timeline


_SCORE_HEADER = Struct("<4s7I")
_SCORE_RECORD = Struct("<HH7I")
_SCORE_LIMIT = 2 * 1024 * 1024
_CHART_MEMBER = re.compile(r"score_[0-9]+_[0-9]+_.+_ch1\.scd\Z", re.IGNORECASE)
_FPS = 60
# Gimmick cue fade-out length (+0x230): 8.0 60 Hz frames from the gimmick constructors (eboot 0x22ee2b / 0x22ef88;
# unit traced in B1: the fade adds the scheduler frame delta, 0x22d395). Only op 212 records override it
# (jump table 0x5e907c case 0xbc61a -> closure 0xc04150 -> 0xbca60, signed byte at record + 0x21), and the same
# record also sets the take speed (+0x228), so a timeline with op 212 is refused by the source lane modes.
FADE_OUT_FRAMES = 8
_PARAMETER_OPCODE = 212
LOOP0_RULES = ("window", "clip_end")
LOOP2_RULES = ("lane", "finish_cycle_hold")
L2_FINISH_RULE = (
    "loop mode 2 lanes (eboot 0x22d2b5..0x22d48c, DECISIONS 2.1/2.2, D3): the take loops while the window is open "
    "(start() keeps the anim time for loop mode != 0); at window expiry the loop flag is cleared and the current "
    "cycle finishes (state 2 until t >= take length), then the take detaches without a rest reset and its end pose "
    "holds until the next activation. The anim time carries across activations: a re-trigger while attached "
    "(stop(1), then play) continues the phase and re-arms the window; an activation after a finished cycle starts at "
    "the cycle start. values.clipIn is the phase in seconds, values.cycleFinish the uncut lane end and "
    "values.windowStop / windowMilliseconds the window expiry")
SHORT_CUE_RULE = (
    "op299 short-cue threshold (handler 0xbc150): threshold = (int)0xc39f0(timing, ppqn/4), one 16th note measured "
    "from the song start with the tempo map (0x38e030 picks the segment of the absolute tick, so later tempo changes "
    "never move it), as floor(ms / 1000 * 60) 60 Hz frames; a cue whose duration is above it keeps "
    "duration * 1000 // 60 ms, a shorter one gets 0. Every song's first tempo row is at tick 0 and none lies in "
    "(0, ppqn/4], so threshold = first tempo (us per quarter) * 60 // 4_000_000 (the integer form kept from the "
    "local-tempo rule; the engine's rounding to whole ms decides no op299 cue differently in the 130 songs, research "
    "r11 C9). Only 1290 changes: 44 cues of 10/11 frames fall under its first-tempo threshold 12")
L0_CLIP_END_RULE = (
    "loop mode 0 lanes (eboot 0x22d2b5..0x22d48c, DECISIONS 2.3): the take plays from t = 0 until max(window expiry, "
    "onset + take length), capped at the duration and cut by the next activation of the same cue (stop(1), then "
    "restart at t = 0); past the take end the last frame holds; the lane end restores the rest pose and material "
    "(stop(1) resets rest for loop mode 0). values.windowStop / windowMilliseconds is the uncut window expiry and "
    "values.fadeOutFrames the cue fade-out length in 60 Hz frames (constructor default 8; no op 212 record)")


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


def short_cue_threshold(tempos):
    """The op299 short-cue threshold in 60 Hz frames (``SHORT_CUE_RULE``): one 16th note at the first tempo."""
    return tempos[0][1] * _FPS // 4_000_000


def compile_cues(raw, cues, *, audio_lead, tempos, source_id, duration, take_names=(), loop0="window",
                 loop2="lane", take_lengths=None):
    """Return group activations for a linear replay of the ordinary PS4 stage track.

    ``loop0`` (default ``"window"`` = the previous behaviour, where a loop-mode 0 lane ends at its window):
    ``"clip_end"`` applies ``L0_CLIP_END_RULE`` to loop-mode 0 take activations and needs ``take_lengths``
    ({take name: seconds}). Their values gain ``laneEnd``, ``windowStop``, ``windowMilliseconds`` and
    ``fadeOutFrames``; nothing else changes.

    ``loop2`` (default ``"lane"`` = the previous behaviour, where a loop-mode 2 cue gets no take):
    ``"finish_cycle_hold"`` applies ``L2_FINISH_RULE`` to loop-mode 2 take cues (exact arithmetic on the score
    clock) and also needs ``take_lengths``. Their values gain ``animationTake``, ``repeat`` (True), ``clipIn``,
    ``loop2``, ``cycleFinish``, ``windowStop``, ``windowMilliseconds`` and ``fadeOutFrames``.
    """
    if not 0 < duration <= 3600 or not tempos:
        raise ValueError("Import the SIFAC soundtrack before building its stage cue program.")
    if loop0 not in LOOP0_RULES:
        raise ValueError("Choose a supported SIFAC loop-mode 0 lane rule.")
    if loop2 not in LOOP2_RULES:
        raise ValueError("Choose a supported SIFAC loop-mode 2 lane rule.")
    timeline = sifac_stage_timeline.read_timeline(raw)
    programs = [track for track in timeline if track["kind"] == 3 and track["id"] == 1]
    if len(programs) != 1:
        raise ValueError("The selected SIFAC timeline does not contain one ordinary stage cue track.")
    if loop0 != "window" or loop2 != "lane":
        if take_lengths is None:
            raise ValueError("The source lane rules need the length of every stage take.")
        if any(event["opcode"] == _PARAMETER_OPCODE for track in timeline for event in track["events"]):
            raise ValueError("The SIFAC timeline sets gimmick speed or fade lengths (op 212), which the source lane "
                             "rules do not model.")

    groups = {}
    for ordinal, cue in enumerate(cues):
        identifiers = cue["unknownIds"]
        if identifiers[2] == -1 and 0 <= identifiers[1] <= 6:
            groups.setdefault(identifiers[1], []).append((ordinal, cue))

    lanes, active, phases, anim = {}, {}, {}, {}
    take_names = set(take_names)
    threshold = short_cue_threshold(tempos)
    for event in sorted(programs[0]["events"], key=lambda event: (event["sourceFrame"], event["index"])):
        if event["opcode"] != 299 or len(event["payload"]) != 8:
            continue
        group = int.from_bytes(bytes.fromhex(event["payload"]), "little")
        frame = event["sourceFrame"]
        source_duration = event["sourceDuration"]
        onset = (audio_lead / 1000 + frame / _FPS) if frame else 0
        exact_onset = Fraction(audio_lead) / 1000 + Fraction(frame, _FPS) if frame else Fraction(0)
        if onset >= duration:
            break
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
            lane_stop = stop
            if cue["kind"] == 1 and cue["clip"] in take_names and mode in (0, 1, 3):
                values.update(animationTake=cue["clip"], repeat=mode != 0, clipIn=phases.get(ordinal, 0) if mode else 0)
                if mode == 0 and loop0 == "clip_end":
                    length = take_lengths.get(cue["clip"])
                    if type(length) not in (int, float) or not 0 < length <= 3600:
                        raise ValueError("The source lane rules need the length of every stage take.")
                    window_stop = onset + (active_ms + 34) / 1000
                    lane_stop = min(duration, max(window_stop, onset + length))
                    values.update(laneEnd="clip_end", windowStop=window_stop, windowMilliseconds=active_ms + 34,
                                  fadeOutFrames=FADE_OUT_FRAMES)
            elif cue["kind"] == 1 and cue["clip"] in take_names and mode == 2 and loop2 == "finish_cycle_hold":
                length = take_lengths.get(cue["clip"])
                if type(length) not in (int, float, Fraction) or not 0 < length <= 3600:
                    raise ValueError("The source lane rules need the length of every stage take.")
                length = Fraction(length)
                window = Fraction(active_ms + 34, 1000)
                state = anim.get(ordinal)  # (onset, phase, uncut finish) of the previous activation, exact
                phase = (state[1] + min(exact_onset, state[2]) - state[0]) % length if state else Fraction(0)
                cycles, rest = divmod(phase + window, length)
                if not rest:
                    raise ValueError("A loop-mode 2 stage cue window ends exactly on a take cycle boundary, which "
                                     "the source lane rule does not settle.")
                finish = exact_onset + (cycles + 1) * length - phase
                anim[ordinal] = exact_onset, phase, finish
                lane_stop = min(duration, onset + float(finish - exact_onset))
                values.update(animationTake=cue["clip"], repeat=True, clipIn=float(phase), loop2="finish_cycle_hold",
                              cycleFinish=onset + float(finish - exact_onset),
                              windowStop=onset + (active_ms + 34) / 1000, windowMilliseconds=active_ms + 34,
                              fadeOutFrames=FADE_OUT_FRAMES)
            elif cue["kind"] == 2 and cue["attachment"] and cue["index"] is not None:
                values.update(laserIndex=cue["index"], clipIn=phases.get(ordinal, 0))
            activation = {"id": f"{lane['id']}:{event['index']}", "label": cue["name"], "start": onset,
                          "duration": lane_stop - onset, "stageSourceCue": cue, "values": values}
            lane["events"].append(activation)
            active[ordinal] = activation
    if not lanes:
        raise ValueError("The stage source has no cue for this song's ordinary stage commands.")
    return list(lanes.values())
