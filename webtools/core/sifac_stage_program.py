"""Compile verified PS4 SIFAC stage group commands on the soundtrack clock."""
from fractions import Fraction
from math import ceil, isfinite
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
# record also sets the take speed (+0x228); every op 2xx command first resets speed and fades with stop(1)
# (0x22ea00) of the records it selects. Those are the records whose type (+0x0c) is the command's type
# (UNIT_COMMAND_RULE: every type is >= 0), never a laned (op 299 group, type -1) record, so the source lane modes do
# not depend on a timeline's op 2xx commands (the dispatch is checked under unicorn in EbootUnitCommandTests).
FADE_OUT_FRAMES = 8
UNIT_COMMAND_RULE = (
    "op 2xx unit stage commands (eboot): the stage listener sends ops 201-298 on track id 1/2 to handler 0xbc2e0 "
    "(0xbc2ff..0xbc30a), whose jump table 0x5e907c (ops 201-212) computes the gimmick type T from the payload "
    "(event record +0x10 = payload byte 0) and calls the manager 0x239be0 (0xbc674), which stop(1)s (0x22ea00) and "
    "restarts only the gimmicks with obj+0xe4 == T (0x239c76; obj+0xe4 is record +0x0c, copied at 0x22bf99): 201 "
    "T = p0 if p0 <= 6 (0xbc43f); 202 T = p0 + 60, p0 1..11 (0xbc479); 203 T = 8 (0xbc4c3); 204 T = p4 + 44, p4 "
    "1..11 (0xbc4db); 205 T = 10 (0xbc516); 206 T = 33 (0xbc53a); 207 T = p0 + 11, p0 1..5 (0xbc552); 208 T = 11 "
    "(0xbc5ab); 210 T = 17 + p1 + 4 p0, p0 <= 1, p1 <= 3 (0xbc5dc); 212 T = 25 + p1 + 4 p0, p0 <= 1, p1 <= 3 "
    "(0xbc621); 209 and 211 do nothing (0xbc679); out-of-range payloads select nothing. Every T is >= 0, so a record "
    "with +0x0c == -1 (unknownIds[2], every op 299 group record) is never selected")
UNIT_LATCH_RULE = (
    "op 2xx latch (eboot 0xbc310..0xbc371): the handler keeps a byte at listener +0x1d; while it is 0 each command "
    "recomputes it from the play state (0xbc321..0xbc349: flag +0x2c of context +0x60, then context +0x28 -> +0xa4 >= "
    "context +8 -> +0x1a0; not traced further) and once set the handler never clears it. A command on track id 1 runs "
    "only while the latch is 0, one on track id 2 only once it is set, and one on any other track id never runs "
    "(0xbc34d..0xbc371). So one play runs the track 1 commands until the latch sets and the track 2 commands after "
    "it, which depends on the play; the counts of a timeline are kept per latch track")
UNIT_OPCODES = (201, 202, 203, 204, 205, 206, 207, 208, 210, 212)
UNIT_TRACKS = (1, 2)
NO_CUE_REASONS = ("no_soundtrack", "bad_duration", "no_ordinary_track", "unit_stage_commands", "no_op299",
                  "no_op299_record", "past_duration")


class NoStageCues(ValueError):
    """compile_cues compiled no lane; ``reason`` (one of ``NO_CUE_REASONS``) and ``details`` say why, for a ledger.

    - ``no_soundtrack``: no tempo map (the caller has no channel 1 score for the song).
    - ``bad_duration``: a tempo map, but the duration is not above 0 and up to 3600 s (a caller argument error).
    - ``no_ordinary_track``: the timeline has no single (3, 1) stage cue track.
    - ``unit_stage_commands``: op 2xx commands select type records of this stage (``UNIT_COMMAND_RULE``): an
      Aqours / Saint Snow stage (st101-st112), which needs the separate unit stage command compiler.
    - ``no_op299``: the (3, 1) track has no op 299 command and no op 2xx command selects a record of this stage.
    - ``no_op299_record``: op 299 commands exist, but no laned record (unknownIds[2] == -1, group 0..6) has their
      group, so the original plays nothing for them (a mu's song timeline on st101-st112; 1290 on st008/st011/st013).
    - ``past_duration``: every op 299 command that selects a record starts at or after the duration.
    """

    def __init__(self, reason, message, **details):
        if reason not in NO_CUE_REASONS:
            raise ValueError(f"Unknown SIFAC stage cue outcome {reason!r}.")
        super().__init__(message)
        self.reason = reason
        self.details = details


def unit_command_type(opcode, payload):
    """The gimmick type (record +0x0c) an op 2xx command selects (``UNIT_COMMAND_RULE``), or None when it selects
    none (not a type-selecting op, a short payload or an out-of-range value). ``payload`` is the event payload
    (hex string or bytes) starting at event record +0x10."""
    data = bytes.fromhex(payload) if isinstance(payload, str) else bytes(payload)
    if opcode not in UNIT_OPCODES or len(data) < (5 if opcode == 204 else 2 if opcode in (210, 212) else 1):
        return None
    p0 = data[0]
    if opcode == 201:
        return p0 if p0 <= 6 else None
    if opcode == 202:
        return p0 + 60 if 1 <= p0 <= 11 else None
    if opcode == 204:
        return data[4] + 44 if 1 <= data[4] <= 11 else None
    if opcode == 207:
        return p0 + 11 if 1 <= p0 <= 5 else None
    if opcode in (210, 212):
        p1 = data[1]
        return (17 if opcode == 210 else 25) + p1 + 4 * p0 if p0 <= 1 and p1 <= 3 else None
    return {203: 8, 205: 10, 206: 33, 208: 11}[opcode]


def unit_command_runs(track_id, latched):
    """True when the op 2xx handler runs a command of track ``track_id`` with the latch in state ``latched``
    (``UNIT_LATCH_RULE``)."""
    return track_id == (2 if latched else 1)


def unit_command_reach(timeline, cues):
    """{(latch track id, opcode, type): count} of the op 2xx commands on track id 1 or 2 of ``timeline``
    (``read_timeline`` tracks; ``UNIT_LATCH_RULE``: other track ids never run) that select at least one of ``cues``
    (``UNIT_COMMAND_RULE``: record +0x0c == type)."""
    types = {cue["unknownIds"][2] for cue in cues}
    reach = {}
    for track in timeline:
        if track["id"] not in UNIT_TRACKS:
            continue
        for event in track["events"]:
            gimmick_type = unit_command_type(event["opcode"], event["payload"])
            if gimmick_type is not None and gimmick_type in types:
                key = track["id"], event["opcode"], gimmick_type
                reach[key] = reach.get(key, 0) + 1
    return reach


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


RATE_RULES = ("unit", "engine_double")
ENGINE_SPEED = 2.0
ENGINE_RATE_RULE = (
    "engine_double (eboot 0x237900, research r11 C3): every attached gimmick controller whose gimmick state is "
    "non-zero advances twice per stage update, once in the gimmick update (0x22ccb0, 0x22ce11..0x22ce2d) and once "
    "through the stage model's attached-controller list (0x23cb90 -> 0x4649f0, 0x464a67..0x464a78); the dedup push "
    "0x466dd0 prevents a third. Each advance is t' = g+0x228 x dt + t (controller 0x466190; t and the take end are "
    "ANHD frames, dt one 60 Hz frame), so the take plays at 2 x g+0x228 x dt (every stage motion entry of the 30 "
    "stages is 60 fps, so that is 2 x g+0x228 take seconds per second). g+0x228 is 1.0 (constructor constant "
    "0x5f9940) and only the op 201/210/212 handlers change it (0xbc6cc, 0xbc89e, 0xbcaf1). Those handlers reach a "
    "gimmick only through the manager 0x239be0, which selects by obj+0xe4 = record +0x0c == the op's type "
    "(0x239c72), and every op 2xx type is a zero-extended payload byte or a constant >= 0 (0xbc43f..0xbc62b; research "
    "r11 ops2xx C1/C2/C5), while an op299 group record has record +0x0c == -1 (unknownIds[2]). So no op 2xx changes "
    "g+0x228 of a gimmick these cues play (also by census: no record of the 30 stages has both), and a timeline "
    "with op 201/210/212 compiles like one without them. "
    "values.speed = 2 x g+0x228 = 2.0 is the take-time rate of every take activation (kind-1 main clips, ANSK-only "
    "or ANMT+ANSK, whose ANMT material curves share the controller, and kind-4 main clips that resolve to a take), "
    "and values.clipIn is take time: 2 x the accumulated active wall time for loop modes 1/3. With loop0='clip_end' a "
    "loop-mode 0 lane ends at max(window expiry, onset + take length / 2); with loop2='finish_cycle_hold' the phase "
    "advances 2 x wall time, the window covers 2 x window of take time and the uncut finish is onset + "
    "((cycles + 1) x length - phase) / 2. Kind-2 laser activations are unchanged: their clipIn is the elapsed time of "
    "the LSB laser fixture (sifac_native_laser.emitter_tick, started by play 0x22df6c -> 0x22e550), not a motion "
    "clip; the kind-2/3 sub-clips '%s01'..'%s03' attach only through 0x22f0f0 from the op 2xx handlers "
    "(0xbca4b/0xbcc2a) and the stage table walk 0x23bb6e -> 0x239b30, never from op299 (0xbc150 -> 0x23a100 -> "
    "0x239900). The absolute 2x assumes the scheduler 0x242bc0 divides dt by N = 1 in normal play (not re-verified)")
CLIP_LOOKUP_RULES = ("exact", "engine")
CLIP_LOOKUP_RULE = (
    "engine clip lookup (0x23a950, research r11 C5): the record's clip resolves to the FIRST motion archive entry, "
    "in archive order, whose name contains the clip string (strstr, PLT 0x5ddf80 -> NID viiwFMaNamA); a kind-3 "
    "record first tries '<clip>04' (format '%s%02d' with 4, 0x239408..0x23943e, only when strlen(clip) <= 0x3c) and "
    "falls back to the clip. The take is the resolved entry's name without '.bmarc' and must be one of take_names. "
    "Substring-only resolutions: st003 delfin, st019 move_spotlight ('019_move_head_' -> 019_move_head_001), st101 "
    "Starglow01, st108 arch_light")
KIND3_RULES = ("none", "fade_driven")
KIND3_FADE_RULE = (
    "kind-3 clip time (eboot 0x22cf80 state 1, 0x22d4a0 state 3, play 0x22df79..0x22e26e, ease 0x23ae0): play sets "
    "the fade value g+0x238 to 1.0 at once (fade-in g+0x22c = 0 and blink mode g+0x21c = 0 from the constructor "
    "constant 0x5f9940; only op 212 changes them) and, when the clip has an ANMT block (g+0x256), the controller "
    "speed to 0 and its time to g+0x238; state 1 rewrites that time from g+0x238 (= 1.0) every update. At window "
    "expiry a kind-3 gimmick enters state 3 (0x22d2cb): g+0x238 falls linearly (ease mode g+0x248 = 0) from 1.0 to "
    "0 over g+0x230 = 8 frames, written to the controller time every update (also without ANMT), and the gimmick "
    "stops when the fade ends (stop(1): a looping ANSK-only clip freezes at time 0 attached, any other detaches). "
    "Times are ANHD frames. values.kind3Clip = 'fade' (ANMT: speed 0, clipIn = 1 frame) or 'run_then_fade' "
    "(ANSK-only: the take runs at values.speed from clipIn while the window is open; clipIn is 0 for loop mode 0 and "
    "after a completed fade, else the carried take time); values.fadeStart is the soundtrack time of the lane frame "
    "of the expiry update (the first 60 Hz lane frame at or after windowStop), values.fadeClipIn[j - 1] the take time "
    "(seconds) at fadeStart + j / 60 for j = 1..fadeOutFrames (ANSK-only: 1 - j/8 frames, then the two advances of "
    "that update, each t + 1 frame wrapped (loop mode != 0, the controller loop flag g+0x250) or clamped at the take "
    "end L when t <= L <= t + 1 (0x466190), so only a take shorter than 3 frames differs from 3 - j/8, and a time "
    "already past L (st012 spotLight_01, L = 0) is not wrapped; 0 at j = 8) and values.fadeStop the stop. The lane "
    "duration stays the window; the next activation of the same cue cuts the fade. An ANSK-only re-trigger inside a "
    "fade is refused (the frame order of op dispatch and stage update is not modelled)")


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


def motion_entry_names(entries):
    """The motion archive entry names, in archive order, of ``entries``: names, or the rows of
    ``sifac_stage_source.read_motion_entries`` (``{"name", ...}``). Anything else is refused, so a row is never
    matched as a dict (``name in row`` would test its keys and silently resolve nothing)."""
    if entries is None or isinstance(entries, (str, bytes, set, frozenset, dict)):
        raise ValueError("The engine clip lookup needs the stage's motion archive entry names in archive order.")
    names = []
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else entry
        if type(name) is not str:
            raise ValueError("The engine clip lookup needs the stage's motion archive entry names in archive order.")
        names.append(name)
    return names


def resolve_engine_clip(clip, entries, *, kind):
    """The motion archive entry name the engine plays for a record's clip string (``CLIP_LOOKUP_RULE``), or None.

    ``entries`` are the stage's motion archive entries in archive order: their names, or the rows of
    ``sifac_stage_source.read_motion_entries`` (``motion_entry_names``).
    """
    entries = motion_entry_names(entries)
    if not clip:
        return None
    for name in ([clip + "04"] if kind == 3 and len(clip.encode("utf-8")) <= 0x3C else []) + [clip]:
        found = next((entry for entry in entries if name in entry), None)
        if found is not None:
            return found
    return None


ENGINE_CLIP_RATES = ("double", "fade", "double_then_fade", "no_controller")


def engine_clip_rate(cue, entries):
    """Classify one gimmick record's main clip by the engine rule (research r11 C2-C4).

    ``entries`` are ``sifac_stage_source.read_motion_entries`` rows. A record has a main controller only when its clip
    resolves and its kind is not 2 (0x238410/0x2393a0). ``"double"``: the clip advances at 2 x g+0x228 (every kind but
    3). Kind 3: ``"fade"`` when the clip has an ANMT block (its time is the fade value) and ``"double_then_fade"`` for
    an ANSK-only clip (2x in state 1, fade value in state 3).
    """
    entries = list(entries)
    if not all(isinstance(row, dict) and "chunks" in row for row in entries):
        raise ValueError("The engine clip rate needs the stage's motion archive rows (read_motion_entries).")
    if not cue.get("clip") or cue["kind"] == 2:
        return "no_controller"
    rows = {row["name"]: row for row in entries}
    entry = resolve_engine_clip(cue["clip"], entries, kind=cue["kind"])
    if entry is None:
        return "no_controller"
    if cue["kind"] != 3:
        return "double"
    return "fade" if "ANMT" in rows[entry]["chunks"] else "double_then_fade"


def _take_name(entry):
    return entry[:-len(".bmarc")] if entry.casefold().endswith(".bmarc") else entry


def compile_cues(raw, cues, *, audio_lead, tempos, source_id, duration, take_names=(), loop0="window",
                 loop2="lane", take_lengths=None, rate="unit", clip_lookup="exact", motion_entries=None,
                 kind3="none", anmt_takes=None, take_fps=None, take_end_frames=None):
    """Return group activations for a linear replay of the ordinary PS4 stage track.

    ``loop0`` (default ``"window"`` = the previous behaviour, where a loop-mode 0 lane ends at its window):
    ``"clip_end"`` applies ``L0_CLIP_END_RULE`` to loop-mode 0 take activations and needs ``take_lengths``
    ({take name: seconds}). Their values gain ``laneEnd``, ``windowStop``, ``windowMilliseconds`` and
    ``fadeOutFrames``; nothing else changes.

    ``loop2`` (default ``"lane"`` = the previous behaviour, where a loop-mode 2 cue gets no take):
    ``"finish_cycle_hold"`` applies ``L2_FINISH_RULE`` to loop-mode 2 take cues (exact arithmetic on the score
    clock) and also needs ``take_lengths``. Their values gain ``animationTake``, ``repeat`` (True), ``clipIn``,
    ``loop2``, ``cycleFinish``, ``windowStop``, ``windowMilliseconds`` and ``fadeOutFrames``.

    ``rate`` (default ``"unit"`` = the previous behaviour, where a take plays at the soundtrack rate):
    ``"engine_double"`` applies ``ENGINE_RATE_RULE``: every take activation gains ``speed`` (2.0, take time per
    soundtrack second), its ``clipIn`` and the loop0/loop2 lane ends are in take time at that rate, kind-4 records
    whose clip resolves to a take get take activations like kind 1; op 201/210/212 never reach these records.
    Kind-3 activations whose clip resolves to a take gain ``kind3Clip`` (``"not_modelled"`` unless ``kind3``).

    The source lane rules (``loop0``/``loop2``) compile a timeline with op 2xx commands like one without them: no op
    2xx command selects a laned record (``UNIT_COMMAND_RULE``: every type is >= 0, a laned record's is -1). When no
    lane compiles, ``NoStageCues`` (a ValueError) carries the reason.

    ``clip_lookup`` (default ``"exact"`` = the previous behaviour, ``clip in take_names``): ``"engine"`` resolves a
    clip with ``resolve_engine_clip`` (``CLIP_LOOKUP_RULE``) against ``motion_entries``, the motion archive entries
    in archive order (their names or the ``sifac_stage_source.read_motion_entries`` rows, ``motion_entry_names``);
    ``take_names`` keeps its meaning (the takes the caller can play).

    ``kind3`` (default ``"none"``; only with ``rate="engine_double"``): ``"fade_driven"`` gives kind-3 records whose
    clip resolves to a take the activations of ``KIND3_FADE_RULE``. It needs ``anmt_takes`` (the take names with an
    ANMT block), ``take_fps`` ({take name: ANHD frames per second}) and ``take_end_frames`` ({take name: ANHD end
    frame}, which the controller advance wraps or clamps against).
    """
    if not tempos:
        raise NoStageCues("no_soundtrack", "Import the SIFAC soundtrack before building its stage cue program.")
    if not 0 < duration <= 3600:
        raise NoStageCues("bad_duration", "Choose a SIFAC stage cue program duration above 0 and up to 3600 "
                          "seconds.", duration=duration)
    if loop0 not in LOOP0_RULES:
        raise ValueError("Choose a supported SIFAC loop-mode 0 lane rule.")
    if loop2 not in LOOP2_RULES:
        raise ValueError("Choose a supported SIFAC loop-mode 2 lane rule.")
    if rate not in RATE_RULES:
        raise ValueError("Choose a supported SIFAC gimmick take rate rule.")
    if clip_lookup not in CLIP_LOOKUP_RULES:
        raise ValueError("Choose a supported SIFAC gimmick clip lookup rule.")
    if kind3 not in KIND3_RULES:
        raise ValueError("Choose a supported SIFAC kind-3 clip rule.")
    if clip_lookup == "engine":
        motion_entries = motion_entry_names(motion_entries)
    if kind3 != "none" and (rate != "engine_double" or anmt_takes is None or take_fps is None
                            or take_end_frames is None):
        raise ValueError("The kind-3 fade-driven clips need the engine take rate, the ANMT takes and the take frame "
                         "rates.")
    timeline = sifac_stage_timeline.read_timeline(raw)
    programs = [track for track in timeline if track["kind"] == 3 and track["id"] == 1]
    if len(programs) != 1:
        raise NoStageCues("no_ordinary_track",
                          "The selected SIFAC timeline does not contain one ordinary stage cue track.",
                          tracks=len(programs))
    groups = {}
    for ordinal, cue in enumerate(cues):
        identifiers = cue["unknownIds"]
        if identifiers[2] == -1 and 0 <= identifiers[1] <= 6:
            groups.setdefault(identifiers[1], []).append((ordinal, cue))
    if loop0 != "window" or loop2 != "lane":
        if take_lengths is None:
            raise ValueError("The source lane rules need the length of every stage take.")
    engine = rate == "engine_double"

    lanes, active, phases, anim, fades = {}, {}, {}, {}, {}
    take_names = set(take_names)
    if kind3 != "none":
        anmt_takes = set(anmt_takes)
    take_kinds = (1, 4) if engine else (1,)
    speed = Fraction(ENGINE_SPEED) if engine else Fraction(1)

    def take_of(cue):
        if clip_lookup == "exact":
            return cue["clip"] if cue["clip"] in take_names else None
        entry = resolve_engine_clip(cue["clip"], motion_entries, kind=cue["kind"])
        return _take_name(entry) if entry is not None and _take_name(entry) in take_names else None

    def length_of(take, types=(int, float)):
        length = take_lengths.get(take)
        if type(length) not in types or not 0 < length <= 3600:
            raise ValueError("The source lane rules need the length of every stage take.")
        return length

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
                if "fadeClipIn" in previous["values"] and fades[ordinal][2] > exact_onset:
                    for key in ("fadeStart", "fadeClipIn", "fadeStop"):  # stop(1) inside the window: no fade
                        del previous["values"][key]
            if previous:
                phases[ordinal] = phases.get(ordinal, 0) + previous["duration"]
            values = {"opcode": 299, "payload": event["payload"], "sourceFrame": frame,
                      "sourceDuration": source_duration, "gimmickGroup": group, "sourceCueKind": cue["kind"],
                      "sourceCueOrder": [event["index"], ordinal]}
            mode = cue.get("loopMode")
            kind = cue["kind"]
            take = take_of(cue) if kind in take_kinds or kind == 3 else None
            lane_stop = stop
            if kind in take_kinds and take is not None and mode in (0, 1, 3):
                if engine:
                    values.update(animationTake=take, repeat=mode != 0,
                                  clipIn=float(speed) * phases.get(ordinal, 0) if mode else 0, speed=ENGINE_SPEED)
                else:
                    values.update(animationTake=take, repeat=mode != 0, clipIn=phases.get(ordinal, 0) if mode else 0)
                if mode == 0 and loop0 == "clip_end":
                    length = length_of(take)
                    window_stop = onset + (active_ms + 34) / 1000
                    lane_stop = min(duration, max(window_stop, onset + (length / ENGINE_SPEED if engine else length)))
                    values.update(laneEnd="clip_end", windowStop=window_stop, windowMilliseconds=active_ms + 34,
                                  fadeOutFrames=FADE_OUT_FRAMES)
            elif kind in take_kinds and take is not None and mode == 2 and loop2 == "finish_cycle_hold":
                length = Fraction(length_of(take, (int, float, Fraction)))
                window = Fraction(active_ms + 34, 1000)
                state = anim.get(ordinal)  # (onset, phase, uncut finish) of the previous activation, exact
                if engine:  # take time runs at `speed` per soundtrack second
                    phase = (state[1] + speed * (min(exact_onset, state[2]) - state[0])) % length if state else Fraction(0)
                    cycles, rest = divmod(phase + speed * window, length)
                else:
                    phase = (state[1] + min(exact_onset, state[2]) - state[0]) % length if state else Fraction(0)
                    cycles, rest = divmod(phase + window, length)
                if not rest:
                    raise ValueError("A loop-mode 2 stage cue window ends exactly on a take cycle boundary, which "
                                     "the source lane rule does not settle.")
                if engine:
                    finish = exact_onset + ((cycles + 1) * length - phase) / speed
                else:
                    finish = exact_onset + (cycles + 1) * length - phase
                anim[ordinal] = exact_onset, phase, finish
                lane_stop = min(duration, onset + float(finish - exact_onset))
                values.update(animationTake=take, repeat=True, clipIn=float(phase), loop2="finish_cycle_hold",
                              cycleFinish=onset + float(finish - exact_onset),
                              windowStop=onset + (active_ms + 34) / 1000, windowMilliseconds=active_ms + 34,
                              fadeOutFrames=FADE_OUT_FRAMES)
                if engine:
                    values["speed"] = ENGINE_SPEED
            elif kind == 2 and cue["attachment"] and cue["index"] is not None:
                values.update(laserIndex=cue["index"], clipIn=phases.get(ordinal, 0))
            elif kind == 3 and engine and take is not None:
                if kind3 == "none":
                    values["kind3Clip"] = "not_modelled"
                else:
                    values.update(_kind3_values(take, mode, ordinal, onset, exact_onset, active_ms, fades,
                                                anmt=take in anmt_takes, fps=take_fps.get(take),
                                                end=take_end_frames.get(take)))
            activation = {"id": f"{lane['id']}:{event['index']}", "label": cue["name"], "start": onset,
                          "duration": lane_stop - onset, "stageSourceCue": cue, "values": values}
            lane["events"].append(activation)
            active[ordinal] = activation
    if not lanes:
        raise _no_cue_outcome(timeline, programs[0], cues, groups, audio_lead=audio_lead, duration=duration)
    return list(lanes.values())


def _no_cue_outcome(timeline, program, cues, groups, *, audio_lead, duration):
    """The ``NoStageCues`` of a timeline that compiled no lane."""
    reach = unit_command_reach(timeline, [cue for cue in cues if cue["unknownIds"][2] != -1])
    commands = [event for event in program["events"] if event["opcode"] == 299 and len(event["payload"]) == 8]
    selected = [event for event in commands if int.from_bytes(bytes.fromhex(event["payload"]), "little") in groups]
    unit = {}
    for track in timeline:
        if track["id"] not in UNIT_TRACKS:
            continue
        for event in track["events"]:
            if event["opcode"] in UNIT_OPCODES:
                counts = unit.setdefault(track["id"], {})
                counts[event["opcode"]] = counts.get(event["opcode"], 0) + 1
    details = {"op299Commands": len(commands), "op299Selecting": len(selected), "laneGroups": sorted(groups),
               "unitCommands": {track_id: dict(sorted(counts.items())) for track_id, counts in sorted(unit.items())},
               "unitReach": [[track_id, opcode, gimmick_type, count]
                             for (track_id, opcode, gimmick_type), count in sorted(reach.items())]}
    prefix = "The stage source has no cue for this song's ordinary stage commands: "
    if reach:
        return NoStageCues("unit_stage_commands", prefix + "its op 2xx unit commands drive this stage's typed gimmicks "
                           "(an Aqours / Saint Snow stage), which need the unit stage command compiler.", **details)
    if not commands:
        return NoStageCues("no_op299", prefix + "the ordinary track has no op 299 command.", **details)
    if not selected:
        return NoStageCues("no_op299_record", prefix + "no laned record of this stage has the groups of its op 299 "
                           "commands, so the original plays nothing for them.", **details)
    first = min((audio_lead / 1000 + event["sourceFrame"] / _FPS) if event["sourceFrame"] else 0 for event in selected)
    return NoStageCues("past_duration", prefix + f"its first selecting op 299 command starts at {first:.3f} s, not "
                       f"before the duration {duration:.3f} s.", firstOnset=first, **details)


def _controller_advance(time, step, end, loop):
    """One controller advance (eboot 0x466190, speed != 0): t' = t + speed x dt; when t <= L <= t' it wraps to
    min(t' - L, L) (loop) or clamps to L; when t' <= 0 <= t it wraps to max(t' + L, 0) (loop) or clamps to 0. ANHD
    frames, exact (the fade values and the step are dyadic)."""
    advanced = time + step
    if advanced != time and end >= time and advanced >= end:
        return min(advanced - end, end) if loop else end
    if advanced != time and time >= 0 and advanced <= 0:
        return max(advanced + end, 0) if loop else Fraction(0)
    return advanced


def _kind3_values(take, mode, ordinal, onset, exact_onset, active_ms, fades, *, anmt, fps, end):
    """The ``KIND3_FADE_RULE`` values of one kind-3 activation; ``fades`` keeps (start, clip time, window stop,
    fade stop) per cue, exact."""
    if type(fps) not in (int, float) or not isfinite(fps) or not 0 < fps <= 1000:
        raise ValueError("The kind-3 fade-driven clips need the frame rate of every stage take.")
    if type(end) not in (int, float) or not isfinite(end) or not 0 <= end <= 3600 * 1000:
        raise ValueError("The kind-3 fade-driven clips need the end frame of every stage take.")
    fps, end = Fraction(fps), Fraction(end)
    window = Fraction(active_ms + 34, 1000)
    expiry = ceil(window * _FPS)  # the first 60 Hz lane frame at or after the window expiry
    count = FADE_OUT_FRAMES
    if anmt:
        clip_in, run_speed = 1 / fps, Fraction(0)
        fade = [(1 - Fraction(j, count)) / fps for j in range(1, count + 1)]
    else:
        run_speed = Fraction(ENGINE_SPEED)
        state = fades.get(ordinal)
        if mode == 0 or state is None or exact_onset >= state[3]:
            clip_in = Fraction(0)
        elif exact_onset < state[2]:
            clip_in = state[1] + run_speed * (exact_onset - state[0])
        else:
            raise ValueError("A kind-3 stage cue with an ANSK-only clip re-triggers inside its fade-out, which the "
                             "kind-3 clip rule does not model.")
        fade = []
        for j in range(1, count):
            time = 1 - Fraction(j, count)  # the fade value written to the controller time, then the two advances
            for _ in range(int(run_speed)):
                time = _controller_advance(time, Fraction(1), end, mode != 0)
            fade.append(time / fps)
        fade.append(Fraction(0))
    fade_start = exact_onset + Fraction(expiry, _FPS)
    fades[ordinal] = exact_onset, clip_in, exact_onset + window, fade_start + Fraction(count, _FPS)
    return {"animationTake": take, "repeat": mode != 0, "clipIn": float(clip_in), "speed": float(run_speed),
            "kind3Clip": "fade" if anmt else "run_then_fade", "windowStop": onset + (active_ms + 34) / 1000,
            "windowMilliseconds": active_ms + 34, "fadeOutFrames": count,
            "fadeStart": onset + expiry / _FPS, "fadeClipIn": [float(value) for value in fade],
            "fadeStop": onset + (expiry + count) / _FPS}
