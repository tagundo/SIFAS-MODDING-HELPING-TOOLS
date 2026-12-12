"""Compile verified PS4 SIFAC stage group commands on the soundtrack clock."""
from fractions import Fraction
from math import floor, isfinite
import re
from struct import Struct

from . import sifac_stage_source, sifac_stage_timeline
# ENGINE_TAKE_ADVANCE_RULE is re-exported next to this module's other rule texts.
from .sifac_stage_engine_rules import (ENGINE_TAKE_ADVANCE_RULE, engine_expiry_update,  # noqa: F401
                                       engine_take_advance, takes_engine_advance)


_SCORE_HEADER = Struct("<4s7I")
_SCORE_RECORD = Struct("<HH7I")
_SCORE_ROW = Struct("<HHiI")  # the first 12 bytes of a score row: ?, kind, tick (signed, as 0x38e030 reads it), value
_F32 = Struct("<f")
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
CLIP_LOOKUP_DEFAULT_RULE = (
    "clip_lookup defaults to 'engine' (research r18 CB1, CB3; approved): the engine resolves a record's clip by "
    "strstr over the motion archive entries in archive order (CLIP_LOOKUP_RULE), so compile_cues needs "
    "motion_entries whenever it has take_names; clip_lookup='exact' (clip in take_names) is the previous "
    "behaviour. The default changes the take of a record only where the clip names no take exactly but is a "
    "substring of an entry: st003 delfin, st019 move_spotlight, st101 Starglow01, st108 arch_light (r18 CB3). Of "
    "the rebuild songs only 0340 uses one of these stages (st019): its move_spotlight record (cue ordinal 7, kind 1, "
    "clip '019_move_head_' -> 019_move_head_001) has unknownIds [-1, -1, -1], so it is no op299 lane record (group "
    "-1) and no op 2xx type selects it (type -1), and 0340's lanes do not change")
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
    "of the expiry update (lane frame ceil(W x 60) - 1, below), values.fadeClipIn[j - 1] the take time "
    "(seconds) at fadeStart + j / 60 for j = 1..fadeOutFrames (ANSK-only: 1 - j/8 frames, then the two advances of "
    "that update, each t + 1 frame wrapped (loop mode != 0, the controller loop flag g+0x250) or clamped at the take "
    "end L when t <= L <= t + 1 (0x466190), so only a take shorter than 3 frames differs from 3 - j/8, and a time "
    "already past L (st012 spotLight_01, L = 0) is not wrapped; 0 at j = 8) and values.fadeStop the stop. The lane "
    "duration stays the window; the next activation of the same cue cuts the fade. An ANSK-only re-trigger after "
    "the expiry update and before the stop (inside the fade) is refused; one dispatched by the expiry update "
    "re-arms the window before it expires (F1: dispatch, then stage update) and carries the run. Which of the three a "
    "re-trigger is (by the expiry update, inside the fade, after the stop) is decided by its 60 Hz update offset "
    "from the previous dispatch (_update_offset: the time difference x 60 rounded to the nearest update), not by "
    "comparing times: with clock='btl_fire' an onset is on the ms grid while the expiry and fade frames are on the "
    "1/60 s grid of the earlier dispatch (a cue at frame 61 with dur 120 has W = 2033 ms and expiry update 121; a "
    "re-trigger at frame 182 is dispatched 121 updates later, by the expiry update, although its 3034 ms onset is "
    "0.33 ms after 1017 + 121000/60 ms), and a frame-0 activation starts at the audio start, off the grid of the "
    "later dispatches (there the rounding is a model choice). Expiry frame "
    "(research r18 F4, confirmed; r20 A5 K3): the dispatch (Live bucket 0) and the gimmick's first window "
    "decrement (Stage bucket 1) run in the same frame, so the window W expires at lane frame ceil(W x 60) - 1 "
    "counted from the dispatch "
    "frame (compile_unit_cues' _kind3_updates already uses it; the previous ceil(W x 60) was one frame late); when W "
    "x 60 is an integer the real 16666/16667 us dt can move it by one frame (not modelled). The expiry update still "
    "advances an ANSK-only clip (r20 K3: t = 6 on the expiry frame of a 3-frame window, then 2.875)")
KIND3_LIGHT_RULE = (
    "kind-3 light values (kind3='fade_driven'; research r18 Q4, confirmed): play 0x22df79 writes every light at once "
    "with no model check: blink mode 0 and fade-in 0 (every op299 record: constructor constants, only op 212 "
    "changes them) set the fade value g+0x238 = 1.0, intensity obj+0x320 = 1.0 and switch the lights on "
    "(0x235bd0(obj, 1)). Each stage update (0x22db00, kind 3) sets on = g+0x238 > 0.0 and obj+0x320 = g+0x238. The "
    "window expiry update (lane frame ceil(W x 60) - 1, KIND3_FADE_RULE) enters state 3, after which the value "
    "falls 1/8 per frame (fadeOut 8 frames): 1 - j/8 at expiry frame + j, 0 at + 8, where the gimmick stops; stop "
    "turns the lights off (0x22eb38..0x22eb76). Every kind-3 activation (with or without a take) gains "
    "values.lightPlayValue (1.0), values.fadeValueKeys ([soundtrack seconds, value] on every lane frame from the "
    "expiry frame to the stop, after a key at the onset; linear between keys, as compile_unit_cues), "
    "values.fadeStartFrame (the expiry frame count) and values.lightsOffAt (the stop). A re-activation of the same "
    "cue (stop(1), then play: on again at 1.0) cuts the keys at its onset with a key holding the value of its 60 Hz "
    "update (the lane frame of _update_offset, as KIND3_FADE_RULE; interpolated between frame keys) and replaces "
    "lightsOffAt with values.lightsEndRule = 'restarted'; one dispatched by the expiry update keeps 1.0")
CLOCK_RULES = ("nominal", "btl_fire")
DISPATCH_PHASE_LIMIT_MS = 17
WINDOW_PAD_MS = 34
BTL_FIRE_RULE = (
    "BTL to audio time (research r18 F2 confirmed, F6 as corrected by its verifier): the scene BTL clock follows the "
    "audio position; a START ref at frame F fires at the first update whose clock ms now_ms (truncated toward zero) "
    "gives f32(f32(f32(now_ms) / 1000) x 60) >= F (0xc3a50, 0x4ac330). The smallest such now_ms is "
    "btl_fire_milliseconds(F) = ceil(F x 1000 / 60) + {0, 1} (+1 for 276 of the frames 1..36000), and in audio time "
    "the command is dispatched at chartLead (audio_lead) + that ms + a dispatch phase of 0..17 ms (where the update "
    "falls inside the clock step). The phase is not known offline: clock='btl_fire' models it as one constant "
    "dispatch_phase_ms for every event, default 0 - a model choice, not a measured value. The window is then measured "
    "on the BTL clock as the op299 twin of the op 2xx handler (0xbc1c4..0xbc272; compile_unit_cues WINDOW_RULE): "
    "startMs = 0xc3a70(F), effMs = 0xc3a70(dur) = trunc(f32(f32(dur) / 60) x 1000) when dur is above the short-cue "
    "threshold, else 0 (1 ms below dur x 1000 // 60 for some durations, e.g. 489), now = the dispatch ms; window = "
    "effMs if startMs >= now else max(1, startMs + effMs - now), and it ends at now + window + 34 ms (a long cue "
    "ends at startMs + effMs + 34 whatever the phase, a short cue 34 or 35 ms after its dispatch, r18 F3). "
    "clock='nominal' (default) keeps the previous onset audio_lead + F / 60 and window effMs + 34 from the onset. "
    "Not modelled: the BTL clock's lead over the audio at the song start (about 31 ms, decaying 1 ms per frame, F6) "
    "and the lag after a dropped frame (F2)")
FRAME0_RULES = ("audio_start", "btl_window")
FRAME0_RULE = (
    "frame-0 scene commands (research r18 F7 confirmed, F9 confirmed): the scene BTL's frame-0 START refs "
    "(op299/op 2xx) fire once, in the pre-roll (state 8: 0x990e0 -> 0x4acb00 / 0x4ac0b0 with t = 0 dispatches them "
    "and moves the track cursor +0x40 past them); the play-start seek (0x99120, a no-op) and the first play update "
    "fire nothing again, and the scene track is never reset. So every frame-0 op299 command gives one activation. "
    "At the audio start the re-arm 0xbbc30 replays every still-active gimmick with stop(g, 0) and play(W' = "
    "(stored - now) x 1000 + 34000 us, hold 0), stored = effMs, so the frame-0 window ends at BTL ms effMs + 34: "
    "audio_lead + effMs + 34 ms after the audio start (compile_unit_cues' convention). frame0='btl_window' starts "
    "the activation at the audio start (0) and ends its window there; frame0='audio_start' (default) keeps the "
    "previous window effMs + 34 from the audio start. Not modelled: the BTL clock leads the audio by about 16 ms at "
    "the re-arm (the F9 verifier puts the end at audio_lead + effMs + 34 - 16 ms), and the take phase at the audio "
    "start: a loop-mode 0 take restarts at t = 0 at the re-arm, while a loop-mode 1-3 take carries its pre-roll "
    "advance, whose length is not traced (r20 P8 unverified: at least about 120 updates; r20 lists the phases of "
    "0550 Lightbar and 0340 sakura_default as unverified), so its clipIn stays the pre-roll start (0, plus the take "
    "advance). A frame-0 cue whose effMs is 0 would not be re-armed (stored <= 0) and is refused (no song has one: "
    "frame-0 op299 durations are 388..8458 frames, r18 F10)")
LEAD_IN_MEMBER_RULE = (
    "member BTL frame-0 re-fire (research r18 F11, confirmed; recorded here, not compiled by this module): the "
    "member (character) BTL runs two tracks in 0x9b3a0, +0x388 180 ms ahead (t = max(0, (now + 180) / 1000 x 60), "
    "skipped while now_ms < 0) and +0x360 at now. State 8 (0x9b200) resets both (0x4aca20, the only reset) and seeks "
    "+0x360 to t = 0 with sil = 0, so frame-0 member START refs fire in the pre-roll. For the 24 lead-in songs (music "
    "row leadIn > 0) play start calls 0x9b330 with the unclamped negative ms leadIn - chartLead, which resets the "
    "+0x360 cursor to 0 and fires nothing, so the first play update fires the frame-0 member START refs a second "
    "time, at the audio start; songs without a lead-in skip that seek (0x907e6 jle) and fire them once. The scene "
    "BTL is never reset (FRAME0_RULE), so its frame-0 commands fire once in every song. 0540 and 0550 are not "
    "lead-in songs")
TAKE_ADVANCE_RULES = ("none", "engine")
TAKE_FREEZE_RULE = (
    "frozen loop-mode 1/3 takes (take_advance='engine'; research r20 A5 as checked by its verifier, V5/V6/anmt1_v: "
    "for kind 1/2 with loop mode 1 or 3 the window expiry update does not advance the take, and stop(1) then freezes "
    "it (no ANMT block: speed 0, still attached) or detaches it, keeping (loop 1) or resetting (loop 3) its channels; "
    "the frozen t is 2 x the count of updates before the expiry, e.g. t = 2, 4, frozen 4, replay 6, 8): the window W "
    "(values.windowMilliseconds, from the dispatch) expires at lane frame kx = ceil(W x 60) - 1 (r18 F4, as "
    "KIND3_FADE_RULE) and only lane frames 0..kx - 1 advance, so the take shows clipIn + speed x k / 60 at lane frame "
    "k < kx and the pose of lane frame kx - 1 from then on. values.freezeStart = onset + (kx - 1) / 60 (soundtrack "
    "seconds) and values.freezeClipIn = clipIn + speed x (kx - 1) / 60 (take seconds, not wrapped, like clipIn) are "
    "the frozen time and take time, held to the lane end (sifac_stage_material_motion follows them, so a "
    "removal_hold carry keeps the frozen value). Without them the continuous lane ran the take to clipIn + speed x "
    "W, 2 to 4 clip frames past the frozen pose once the take advance is counted. An activation of the same cue "
    "dispatched by the expiry update (60 Hz update offset <= kx, _update_offset) re-arms the window first, so the "
    "take never freezes and freezeStart / freezeClipIn are removed (windowMilliseconds and windowStop stay); a "
    "cap at the duration at or before freezeStart leaves them out too. "
    "The next activation's carried clipIn stays speed x the accumulated lane time + the advance (r20 claim 8: within "
    "0-0.2 clip frames of the engine's frozen t + 2 for the 4 rebuild songs and up to 2.16 frames for 0550 Lightbar, "
    "whose windows are whole frames; left as r20 recommends). Not verified: kind 4 (its take activations follow the "
    "kind-1 path here; the verifier ran kinds 1/2)")
ENDING_RULES = (None, "success", "fail")
APPEAL_NOTE_TYPE = 69
ENDING_RULE = (
    "success ending (research r20 P1-P6; user decision D01: bake the success branch): the op299 handler 0xbc150 and "
    "the op 2xx handler 0xbc2e0 share a sticky latch byte at listener +0x1d. While it is 0 every dispatched op299 / "
    "op 201-208, 210, 212 START event (any track) recomputes it as [[ctx+0x60]+0x2c] != 0 (set when the chart's ch5 "
    "appeal note of type 69 is processed, P3) and the appeal counter >= CommonParam+0x1a0 = 9 (P2, P4); once set it "
    "stays set for the play. A track-1 event runs only while the latch is 0, a track-2 event only once it is 1, so "
    "one play runs (3, 1) until the switch and then exactly one ending. The ch5 scd row fires in the same update "
    "before that frame's scene BTL events (P5), so the switch frame is the first op299 / op 2xx event frame >= F69 "
    "(ending_switch_frame), F69 = the type-69 note frame (appeal_note_frame: ch1 tempo rows in FILE order, "
    "usPerTick = f32(f32(tempo) / f32(ppqn)), segment start us accumulated as int(f32(f32(usPerTick x f32(dt)) + "
    "f32(previous))) (0x38dbf0, traced by the r20 verifier), ms = trunc(((tick - seg.tick) x usPerTick + "
    "seg.startUs) / 1000 + 0.5) (0x38e030), frame = floor(f32(f32(f32(ms) / 1000) x 60)) (0xc39f0)). "
    "ending='success': the scene takes are one timeline, the (3, 1) events before the switch frame plus ONLY the "
    "(3, 2) events from it on (never both tracks after the switch); with no event at or after F69 the latch never "
    "recomputes and the whole song is (3, 1). ending='fail': (3, 1) for the whole song (the latch never sets). "
    "ending=None (default): the previous output, (3, 1) for the whole song without the ending values. Not "
    "modelled: with a multi-frame clock step, events just before F69 in the same update also see the note (P5 "
    "verifier caveat); the appeal counter itself (SIFAS has none; the success branch is baked)")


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


def _f32(value):
    return _F32.unpack(_F32.pack(value))[0]


def btl_frame_milliseconds(frames):
    """0xc3a70: trunc(f32(f32(frames) / 60) x 1000), the handlers' frames -> ms (``BTL_FIRE_RULE``)."""
    return int(_f32(_f32(_f32(float(frames)) / 60.0) * 1000.0))


def _btl_fires(milliseconds, frame):
    return _f32(_f32(_f32(float(milliseconds)) / 1000.0) * 60.0) >= frame


def btl_fire_milliseconds(frame):
    """The smallest BTL clock ms at which a START ref of ``frame`` fires (``BTL_FIRE_RULE``, 0xc3a50 / 0x4ac330)."""
    if type(frame) is not int or not 0 <= frame <= 3600 * _FPS:
        raise ValueError("Choose a SIFAC BTL frame from 0 to 216000.")
    milliseconds = -(-frame * 1000 // _FPS)
    while milliseconds > 0 and _btl_fires(milliseconds - 1, frame):
        milliseconds -= 1
    while not _btl_fires(milliseconds, frame):
        milliseconds += 1
    return milliseconds


def btl_window(frame, effective_ms, dispatch_ms):
    """(window ms from the dispatch without the 34 ms pad, absolute BTL end ms) of an op299 command of ``frame``
    dispatched at BTL ``dispatch_ms`` (``BTL_FIRE_RULE``)."""
    start_ms = btl_frame_milliseconds(frame)
    window = effective_ms if start_ms >= dispatch_ms else max(1, start_ms + effective_ms - dispatch_ms)
    return window, dispatch_ms + window + WINDOW_PAD_MS


def _score_rows(data, channel):
    """(ppqn, rows) of a score SCD of ``channel``; rows are (kind, tick, value) in file order."""
    if not 64 <= len(data) <= _SCORE_LIMIT or data[:4] != b"Scor":
        raise ValueError(f"Choose the SIFAC chart's original channel {channel} score.")
    _, length, count, _, division, _, _, stored = _SCORE_HEADER.unpack_from(data)
    end = 64 + count * _SCORE_RECORD.size
    if length != len(data) or end > length or stored != channel or not division:
        raise ValueError(f"Invalid SIFAC channel {channel} score.")
    rows = [_SCORE_ROW.unpack_from(data, offset)[1:] for offset in range(64, end, _SCORE_RECORD.size)]
    return division, rows


def _tempo_segments(division, rows):
    """The clock tempo segments of 0x38dbf0 (``ENDING_RULE``): (tick, end tick or 0 = open, start us, us per tick),
    from the tempo rows (kind 2) in file order."""
    tempos = [(tick, value) for kind, tick, value in rows if kind == 2]
    if not tempos:
        raise ValueError("The SIFAC chart's channel 1 score has no tempo row.")
    segments, start = [], 0
    for index, (tick, tempo) in enumerate(tempos):
        per_tick = _f32(_f32(float(tempo)) / _f32(float(division)))
        if index + 1 < len(tempos):
            following = tempos[index + 1][0]
            segments.append((tick, following, start, per_tick))
            start = int(_f32(_f32(per_tick * _f32(float(following - tick))) + _f32(float(start))))
        else:
            segments.append((tick, 0, start, per_tick))
    return segments


def _tick_milliseconds(segments, tick):
    """0x38e030: trunc(((tick - seg.tick) x usPerTick + seg.startUs) / 1000 + 0.5) for the first segment whose range
    holds the tick (a negative tick looks up tick 0; no match: the first segment)."""
    lookup = max(tick, 0)
    segment = next((row for row in segments if row[0] <= lookup and (row[1] == 0 or lookup < row[1])), segments[0])
    return int(((tick - segment[0]) * segment[3] + segment[2]) / 1000.0 + 0.5)


def appeal_note_frame(ch1, ch5):
    """F69: the 60 Hz frame at which the chart's ch5 appeal note of type 69 fires (``ENDING_RULE``), from the raw
    channel 1 and channel 5 score SCDs of one chart difficulty."""
    division, rows = _score_rows(ch1, 1)
    _, notes = _score_rows(ch5, 5)
    ticks = [tick for kind, tick, value in notes if kind != 2 and value == APPEAL_NOTE_TYPE]
    if len(ticks) != 1:
        raise ValueError("The SIFAC chart's channel 5 score needs exactly one appeal note of type 69.")
    milliseconds = _tick_milliseconds(_tempo_segments(division, rows), ticks[0])
    return floor(_f32(_f32(_f32(float(milliseconds)) / 1000.0) * 60.0))


_CHART_PAIR = re.compile(r"score_[0-9]+_([0-9]+)_.+_ch([15])\.scd\Z", re.IGNORECASE)


def chart_appeal_frames(members):
    """{difficulty: F69} of a song's score members ({member name: raw or 'cmp' bytes}, e.g. its score.pac)."""
    native = None
    charts = {}
    for name, data in members.items():
        match = _CHART_PAIR.fullmatch(name)
        if match is None:
            continue
        if data.startswith(b"cmp\0"):
            native = native or sifac_stage_source.decoder_modules()[0]
            data = sifac_stage_source._decompress(data, native)
        channels = charts.setdefault(match.group(1), {})
        if int(match.group(2)) in channels:
            raise ValueError("The SIFAC score PAC holds two charts of one difficulty and channel.")
        channels[int(match.group(2))] = data
    frames = {difficulty: appeal_note_frame(channels[1], channels[5])
              for difficulty, channels in sorted(charts.items()) if channels.keys() == {1, 5}}
    if not frames:
        raise ValueError("The SIFAC score PAC has no chart with channel 1 and channel 5 scores.")
    return frames


def score_appeal_frame(path, *, difficulty=None):
    """F69 (``ENDING_RULE``) from a song's score PAC: the shared value of every difficulty, or the value of
    ``difficulty`` ('00', '01', ...), which is needed when the difficulties differ (0200, 0500, 1180, 1390)."""
    if path.suffix.casefold() != ".pac":
        raise ValueError("Choose the SIFAC song score PAC.")
    with path.open("rb") as file:
        raw = file.read(sifac_stage_source.MAX_SOURCE_BYTES + 1)
    if not 0 < len(raw) <= sifac_stage_source.MAX_SOURCE_BYTES:
        raise ValueError("The SIFAC song score exceeds the import limit.")
    native, *_ = sifac_stage_source.decoder_modules()
    frames = chart_appeal_frames(sifac_stage_source._arc(raw, native))
    if difficulty is not None:
        if difficulty not in frames:
            raise ValueError("The SIFAC score PAC has no chart of that difficulty.")
        return frames[difficulty]
    if len(set(frames.values())) != 1:
        raise ValueError("The appeal note frame differs between this song's difficulties; choose one.")
    return next(iter(frames.values()))


_LATCH_OPCODES = frozenset((201, 202, 203, 204, 205, 206, 207, 208, 210, 212, 299))


def ending_switch_frame(raw, appeal_frame):
    """The first scene BTL frame >= ``appeal_frame`` (F69) with an op299 / op 201-208, 210, 212 START event on any
    track, where the success latch is recomputed (``ENDING_RULE``); None when there is none. ``raw`` is the BTL
    bytes or its ``read_timeline`` tracks."""
    if type(appeal_frame) is not int or appeal_frame < 0:
        raise ValueError("Choose the SIFAC appeal note frame (F69).")
    timeline = sifac_stage_timeline.read_timeline(raw) if isinstance(raw, (bytes, bytearray, memoryview)) else raw
    frames = [event["sourceFrame"] for track in timeline for event in track["events"]
              if event["opcode"] in _LATCH_OPCODES and event["sourceFrame"] >= appeal_frame]
    return min(frames, default=None)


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


# The approved engine rules of research r18 / r20 for compile_cues, as keyword options (the caller adds the data they
# need: motion_entries for the clip lookup, take_lengths for loop0/loop2, anmt_takes/take_fps/take_end_frames for
# kind3, appeal_frame for the ending). Not defaults, so a caller's output only changes when it opts in.
ENGINE_SCENE_OPTIONS = {"rate": "engine_double", "clip_lookup": "engine", "clock": "btl_fire",
                        "frame0": "btl_window", "take_advance": "engine"}


def compile_cues(raw, cues, *, audio_lead, tempos, source_id, duration, take_names=(), loop0="window",
                 loop2="lane", take_lengths=None, rate="unit", clip_lookup="engine", motion_entries=None,
                 kind3="none", anmt_takes=None, take_fps=None, take_end_frames=None, clock="nominal",
                 dispatch_phase_ms=0, frame0="audio_start", take_advance="none", ending=None, appeal_frame=None):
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

    ``clip_lookup`` (default ``"engine"``, ``CLIP_LOOKUP_DEFAULT_RULE``) resolves a clip with
    ``resolve_engine_clip`` (``CLIP_LOOKUP_RULE``) against ``motion_entries``, the motion archive entries in archive
    order (their names or the ``sifac_stage_source.read_motion_entries`` rows, ``motion_entry_names``), which it
    needs whenever ``take_names`` is not empty; ``"exact"`` is the previous behaviour (``clip in take_names``).
    ``take_names`` keeps its meaning (the takes the caller can play).

    ``kind3`` (default ``"none"``; only with ``rate="engine_double"``): ``"fade_driven"`` gives kind-3 records whose
    clip resolves to a take the activations of ``KIND3_FADE_RULE``. It needs ``anmt_takes`` (the take names with an
    ANMT block), ``take_fps`` ({take name: ANHD frames per second}) and ``take_end_frames`` ({take name: ANHD end
    frame}, which the controller advance wraps or clamps against). Every kind-3 activation also gains the light
    values of ``KIND3_LIGHT_RULE``.

    ``clock`` (default ``"nominal"`` = the previous onsets and windows): ``"btl_fire"`` applies ``BTL_FIRE_RULE``
    with the constant ``dispatch_phase_ms`` (0..17, default 0; only with ``"btl_fire"``). ``frame0`` (default
    ``"audio_start"``): ``"btl_window"`` applies ``FRAME0_RULE`` to frame-0 commands. ``LEAD_IN_MEMBER_RULE``
    records the member BTL's frame-0 re-fire, which this scene compiler does not apply.

    ``take_advance`` (default ``"none"``; only with ``rate="engine_double"``): ``"engine"`` applies
    ``ENGINE_TAKE_ADVANCE_RULE`` (``sifac_stage_engine_rules``): every take activation that gets the advance carries
    ``takeAdvance`` (take seconds, 2 x g+0x228 / 60 with g+0x228 = 1.0 for every op299 record, ENGINE_RATE_RULE)
    added to its clipIn on top of the carried phase (loop modes 1/3: speed x the accumulated lane time + the advance;
    loop mode 0: the advance; loop mode 2: the advance at a fresh start or after the previous run reached its clip
    end, else the carried phase alone, which already holds the first activation's advance, and the cycle finish
    counts it; kind-3 ANSK-only clips: the advance at a fresh start, the carried time otherwise); a loop0='clip_end'
    lane ends at max(window, onset + (take length - advance) / speed). Kind-3 ANMT clips and lasers get no advance.
    A loop-mode 1/3 take activation also gains ``windowMilliseconds``, ``windowStop``, ``freezeStart`` and
    ``freezeClipIn`` (``TAKE_FREEZE_RULE``) while its window expires inside its lane.

    ``ending`` (default None = the previous output): ``"success"`` / ``"fail"`` apply ``ENDING_RULE``;
    ``"success"`` needs ``appeal_frame`` (F69, ``appeal_note_frame`` / ``score_appeal_frame``). Their activations
    gain ``sourceTrack`` ([3, 1] or [3, 2]), ``ending`` and ``endingSwitchFrame``.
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
    if clock not in CLOCK_RULES:
        raise ValueError("Choose a supported SIFAC BTL clock rule.")
    if type(dispatch_phase_ms) is not int or not 0 <= dispatch_phase_ms <= DISPATCH_PHASE_LIMIT_MS or (
            dispatch_phase_ms and clock != "btl_fire"):
        raise ValueError("Choose a SIFAC dispatch phase of 0 to 17 ms (only with the BTL fire clock).")
    if frame0 not in FRAME0_RULES:
        raise ValueError("Choose a supported SIFAC frame-0 window rule.")
    if take_advance not in TAKE_ADVANCE_RULES or (take_advance != "none" and rate != "engine_double"):
        raise ValueError("Choose a supported SIFAC take advance rule (the engine advance needs the engine take rate).")
    if ending not in ENDING_RULES:
        raise ValueError("Choose a supported SIFAC ending rule.")
    if appeal_frame is not None and (ending is None or type(appeal_frame) is not int or appeal_frame < 0):
        raise ValueError("Choose the SIFAC appeal note frame (F69) with an ending rule.")
    if ending == "success" and appeal_frame is None:
        raise ValueError("The SIFAC success ending needs the appeal note frame (F69).")
    take_names = set(take_names)
    if clip_lookup == "engine" and (take_names or motion_entries is not None):
        if motion_entries is None:
            raise ValueError("The engine clip lookup (the default) needs the stage's motion archive entry names in "
                             "archive order (motion_entries, sifac_stage_source.read_motion_entries); pass "
                             "clip_lookup='exact' for the previous exact-name lookup.")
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
    commands = [(event, 1) for event in programs[0]["events"]]
    switch = None
    if ending is not None:
        endings = [track for track in timeline if track["kind"] == 3 and track["id"] == 2]
        if len(endings) > 1:
            raise ValueError("The selected SIFAC timeline has more than one success stage cue track.")
        if appeal_frame is not None:
            switch = ending_switch_frame(timeline, appeal_frame)
        if ending == "success" and switch is not None:
            commands = [(event, 1) for event, _ in commands if event["sourceFrame"] < switch]
            commands += [(event, 2) for track in endings for event in track["events"] if event["sourceFrame"] >= switch]
    groups = {}
    for ordinal, cue in enumerate(cues):
        identifiers = cue["unknownIds"]
        if identifiers[2] == -1 and 0 <= identifiers[1] <= 6:
            groups.setdefault(identifiers[1], []).append((ordinal, cue))
    if loop0 != "window" or loop2 != "lane":
        if take_lengths is None:
            raise ValueError("The source lane rules need the length of every stage take.")
    engine = rate == "engine_double"

    lanes, active, phases, anim, fades, lights, freezes = {}, {}, {}, {}, {}, {}, {}
    if kind3 != "none":
        anmt_takes = set(anmt_takes)
    take_kinds = (1, 4) if engine else (1,)
    speed = Fraction(ENGINE_SPEED) if engine else Fraction(1)
    # ENGINE_TAKE_ADVANCE_RULE: g+0x228 is 1.0 for every op299 record (ENGINE_RATE_RULE); every stage take is 60 fps.
    advance = engine_take_advance(1.0) if take_advance == "engine" else Fraction(0)

    def take_of(cue):
        if clip_lookup == "exact":
            return cue["clip"] if cue["clip"] in take_names else None
        if not take_names:
            return None
        entry = resolve_engine_clip(cue["clip"], motion_entries, kind=cue["kind"])
        return _take_name(entry) if entry is not None and _take_name(entry) in take_names else None

    def length_of(take, types=(int, float)):
        length = take_lengths.get(take)
        if type(length) not in types or not 0 < length <= 3600:
            raise ValueError("The source lane rules need the length of every stage take.")
        return length

    threshold = short_cue_threshold(tempos)
    for event, track_id in sorted(commands, key=lambda row: (row[0]["sourceFrame"], row[0]["index"])):
        if event["opcode"] != 299 or len(event["payload"]) != 8:
            continue
        group = int.from_bytes(bytes.fromhex(event["payload"]), "little")
        frame = event["sourceFrame"]
        source_duration = event["sourceDuration"]
        if clock == "btl_fire":
            active_ms = btl_frame_milliseconds(source_duration) if source_duration > threshold else 0
        else:
            active_ms = source_duration * 1000 // _FPS if source_duration > threshold else 0
        if not frame:
            onset, exact_onset = 0, Fraction(0)
            if frame0 == "btl_window":  # FRAME0_RULE: re-armed at the audio start, ends at BTL ms effMs + 34
                if not active_ms:
                    raise ValueError("A frame-0 SIFAC stage cue without a window is not re-armed at the audio "
                                     "start, which the frame-0 rule does not model.")
                window_ms = audio_lead + active_ms + WINDOW_PAD_MS
            else:
                window_ms = active_ms + WINDOW_PAD_MS
        elif clock == "btl_fire":
            dispatch_ms = btl_fire_milliseconds(frame) + dispatch_phase_ms
            onset = (audio_lead + dispatch_ms) / 1000
            exact_onset = Fraction(audio_lead + dispatch_ms, 1000)
            window_ms = btl_window(frame, active_ms, dispatch_ms)[1] - dispatch_ms
        else:
            onset = audio_lead / 1000 + frame / _FPS
            exact_onset = Fraction(audio_lead) / 1000 + Fraction(frame, _FPS)
            window_ms = active_ms + WINDOW_PAD_MS
        if onset >= duration:
            break
        window_stop = onset + window_ms / 1000
        stop = min(duration, window_stop)
        for ordinal, cue in groups.get(group, ()):
            lane = lanes.setdefault(ordinal, {"id": f"{source_id}:{ordinal}", "kind": "stage", "label": cue["name"],
                                               "sourceFormat": "sifac-stage-program", "events": []})
            previous = active.get(ordinal)
            if previous and previous["start"] + previous["duration"] > onset:
                previous["duration"] = onset - previous["start"]
                if "fadeClipIn" in previous["values"] and (
                        _update_offset(fades[ordinal][0], exact_onset) <= fades[ordinal][2]):
                    for key in ("fadeStart", "fadeClipIn", "fadeStop"):  # stop(1) by the expiry update: no fade
                        del previous["values"][key]
                if "freezeStart" in previous["values"] and (
                        _update_offset(freezes[ordinal][0], exact_onset) <= freezes[ordinal][1]):
                    for key in ("freezeStart", "freezeClipIn"):  # TAKE_FREEZE_RULE: re-armed before the expiry
                        del previous["values"][key]
            if previous and ordinal in lights:
                _cut_light_keys(previous["values"], lights.pop(ordinal), exact_onset)
            if previous:
                phases[ordinal] = phases.get(ordinal, 0) + previous["duration"]
            values = {"opcode": 299, "payload": event["payload"], "sourceFrame": frame,
                      "sourceDuration": source_duration, "gimmickGroup": group, "sourceCueKind": cue["kind"],
                      "sourceCueOrder": [event["index"], ordinal]}
            if ending is not None:
                values.update(sourceTrack=[3, track_id], ending=ending, endingSwitchFrame=switch)
            mode = cue.get("loopMode")
            kind = cue["kind"]
            take = take_of(cue) if kind in take_kinds or kind == 3 else None
            lane_stop = stop
            if kind in take_kinds and take is not None and mode in (0, 1, 3):
                if engine:
                    carried = speed * Fraction(phases.get(ordinal, 0)) + advance
                    values.update(animationTake=take, repeat=mode != 0,
                                  clipIn=float(carried) if mode
                                  else float(advance) if take_advance != "none" else 0, speed=ENGINE_SPEED)
                    if take_advance != "none":
                        values["takeAdvance"] = float(advance)
                    if take_advance != "none" and mode:  # TAKE_FREEZE_RULE
                        expiry = engine_expiry_update(window_ms)
                        if expiry < 1:
                            raise ValueError("A SIFAC stage cue window expires on its dispatch update, which the "
                                             "take freeze rule does not model.")
                        freeze_start = onset + (expiry - 1) / _FPS
                        values.update(windowMilliseconds=window_ms, windowStop=window_stop)
                        if freeze_start < stop:
                            values.update(freezeStart=freeze_start,
                                          freezeClipIn=float(carried + speed * Fraction(expiry - 1, _FPS)))
                            freezes[ordinal] = exact_onset, expiry
                else:
                    values.update(animationTake=take, repeat=mode != 0, clipIn=phases.get(ordinal, 0) if mode else 0)
                if mode == 0 and loop0 == "clip_end":
                    length = length_of(take)
                    played = max(0., length - float(advance))
                    lane_stop = min(duration, max(window_stop, onset + (played / ENGINE_SPEED if engine else length)))
                    values.update(laneEnd="clip_end", windowStop=window_stop, windowMilliseconds=window_ms,
                                  fadeOutFrames=FADE_OUT_FRAMES)
            elif kind in take_kinds and take is not None and mode == 2 and loop2 == "finish_cycle_hold":
                length = Fraction(length_of(take, (int, float, Fraction)))
                window = Fraction(window_ms, 1000)
                state = anim.get(ordinal)  # (onset, take time at the onset, uncut finish) of the previous activation
                if engine:  # take time runs at `speed` per soundtrack second
                    if state is None or exact_onset > state[2]:
                        # A fresh start, or a re-fire after the previous run reached its clip end and detached: the
                        # take starts at 0 and the dispatch frame's two advances show it at the take advance.
                        phase = advance
                    else:
                        # A re-fire while attached (stop(1), then play keep t; r20 A5): the run carries. Its phase
                        # already holds the advance of its first activation, so none is added again.
                        phase = (state[1] + speed * (exact_onset - state[0])) % length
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
                values.update(animationTake=take, repeat=True, clipIn=float(phase % length), loop2="finish_cycle_hold",
                              cycleFinish=onset + float(finish - exact_onset),
                              windowStop=window_stop, windowMilliseconds=window_ms,
                              fadeOutFrames=FADE_OUT_FRAMES)
                if engine:
                    values["speed"] = ENGINE_SPEED
                if take_advance != "none":
                    values["takeAdvance"] = float(advance)
            elif kind == 2 and cue["attachment"] and cue["index"] is not None:
                values.update(laserIndex=cue["index"], clipIn=phases.get(ordinal, 0))
            elif kind == 3 and engine and take is not None:
                if kind3 == "none":
                    values["kind3Clip"] = "not_modelled"
                else:
                    anmt = take in anmt_takes
                    values.update(_kind3_values(take, mode, ordinal, onset, exact_onset, window_ms, fades,
                                                anmt=anmt, fps=take_fps.get(take), end=take_end_frames.get(take),
                                                advance=advance))
                    if take_advance != "none" and takes_engine_advance(kind, anmt=anmt):
                        values["takeAdvance"] = float(advance)
            if kind == 3 and kind3 != "none":
                lights[ordinal] = _kind3_light_values(values, onset, exact_onset, window_ms)
            activation = {"id": f"{lane['id']}:{event['index']}", "label": cue["name"], "start": onset,
                          "duration": lane_stop - onset, "stageSourceCue": cue, "values": values}
            lane["events"].append(activation)
            active[ordinal] = activation
    if not lanes:
        raise _no_cue_outcome(timeline, programs[0], cues, groups, audio_lead=audio_lead, duration=duration)
    return list(lanes.values())


def _kind3_light_values(values, onset, exact_onset, window_ms):
    """Write the ``KIND3_LIGHT_RULE`` values of one kind-3 activation; return its exact keys for a later cut."""
    expiry = engine_expiry_update(window_ms)
    keys = [(exact_onset, Fraction(1))] + [
        (exact_onset + Fraction(expiry + step, _FPS), 1 - Fraction(step, FADE_OUT_FRAMES))
        for step in range(FADE_OUT_FRAMES + 1)]
    if keys[1][0] == keys[0][0]:
        keys.pop(0)
    values.update(lightPlayValue=1.0, fadeStartFrame=expiry,
                  fadeValueKeys=[[onset + float(time - exact_onset), float(value)] for time, value in keys],
                  lightsOffAt=onset + (expiry + FADE_OUT_FRAMES) / _FPS)
    return keys, onset, exact_onset


def _update_offset(earlier, later):
    """The 60 Hz updates from a dispatch at exact soundtrack time ``earlier`` to one at ``later`` (Fractions), rounded
    to the nearest update (KIND3_FADE_RULE): a clock='btl_fire' onset is on the ms grid, up to 2 ms off the 1/60 s
    grid of an earlier dispatch, so its update is decided by the offset, never by comparing times."""
    return round((later - earlier) * _FPS)


def _cut_light_keys(values, light, cut):
    """Cut the light keys of an activation at the exact onset ``cut`` of the next one of the same cue (stop(1),
    then play: the lights stay on at 1.0). The cut key holds the value of the cut's 60 Hz update (``_update_offset``
    lane frames after the activation's dispatch) and sits at ``cut``."""
    keys, onset, exact_onset = light
    frame = exact_onset + Fraction(_update_offset(exact_onset, cut), _FPS)
    if frame >= keys[-1][0]:
        return
    kept = [key for key in keys if key[0] < frame]
    following = next(key for key in keys if key[0] >= frame)
    if following[0] == frame:
        value = following[1]
    else:
        (left, low), (right, high) = kept[-1], following
        value = low + (high - low) * (frame - left) / (right - left)
    kept = [key for key in kept if key[0] < cut] + [(cut, value)]
    values["fadeValueKeys"] = [[onset + float(time - exact_onset), float(value)] for time, value in kept]
    del values["lightsOffAt"]
    values["lightsEndRule"] = "restarted"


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


def _kind3_values(take, mode, ordinal, onset, exact_onset, window_ms, fades, *, anmt, fps, end,
                  advance=Fraction(0)):
    """The ``KIND3_FADE_RULE`` values of one kind-3 activation; ``fades`` keeps (start, clip time, expiry update,
    stop update) per cue, exact, the updates counted from the dispatch. ``advance`` (``ENGINE_TAKE_ADVANCE_RULE``,
    take seconds) starts a fresh ANSK-only run; a carried time already holds it, and an ANMT clip never gets it."""
    if type(fps) not in (int, float) or not isfinite(fps) or not 0 < fps <= 1000:
        raise ValueError("The kind-3 fade-driven clips need the frame rate of every stage take.")
    if type(end) not in (int, float) or not isfinite(end) or not 0 <= end <= 3600 * 1000:
        raise ValueError("The kind-3 fade-driven clips need the end frame of every stage take.")
    fps, end = Fraction(fps), Fraction(end)
    window = Fraction(window_ms, 1000)
    expiry = engine_expiry_update(window_ms)  # counted from the dispatch frame (ENGINE_EXPIRY_RULE, r18 F4)
    count = FADE_OUT_FRAMES
    if anmt:
        clip_in, run_speed = 1 / fps, Fraction(0)
        fade = [(1 - Fraction(j, count)) / fps for j in range(1, count + 1)]
    else:
        run_speed = Fraction(ENGINE_SPEED)
        state = fades.get(ordinal)
        offset = None if state is None else _update_offset(state[0], exact_onset)
        if mode == 0 or state is None or offset >= state[3]:
            clip_in = Fraction(advance)
        elif offset <= state[2]:  # dispatched before (or in) the expiry update: the run goes on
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
    fades[ordinal] = exact_onset, clip_in, expiry, expiry + count
    return {"animationTake": take, "repeat": mode != 0, "clipIn": float(clip_in), "speed": float(run_speed),
            "kind3Clip": "fade" if anmt else "run_then_fade", "windowStop": onset + window_ms / 1000,
            "windowMilliseconds": window_ms, "fadeOutFrames": count,
            "fadeStart": onset + expiry / _FPS, "fadeClipIn": [float(value) for value in fade],
            "fadeStop": onset + (expiry + count) / _FPS}
