"""Compile the PS4 SIFAC unit stage commands op 201-212 (Aqours / Saint Snow songs) on the soundtrack clock.

``compile_cues`` (sifac_stage_program) replays op 299, which addresses gimmick records by group (record +0x08). The
unit commands op 201-212 address records by type (record +0x0c, ``unknownIds[2]``) instead, so this module compiles
them separately and returns lanes in the shape ``compile_cues`` returns. Evidence: PS4 eboot CUSA24620 (VA) and the
census of the 130 original scene_stage timelines and 30 stage PACs (research r11 ops2xx, claims C1-C20, all confirmed
by the verifier).
"""
from bisect import bisect_right
import math
from struct import Struct, pack, unpack, unpack_from

from . import sifac_stage_cues, sifac_stage_source, sifac_stage_timeline


_FPS = 60
UNIT_OPCODES = tuple(range(201, 213))
NO_OP_OPCODES = (209, 211)
# Payload sizes; the census of 20532 events never deviates from them (r11 C2).
PAYLOAD_SIZES = {201: 8, 202: 4, 203: 8, 204: 8, 205: 8, 206: 8, 207: 4, 208: 8, 210: 28, 212: 32}
DEFAULT_FADE_OUT_FRAMES = 8.0
WINDOW_PAD_MILLISECONDS = 34
TRACKS = ("success_latch_off", "success_latch_on")
COLOUR_CLAMPS = (None, 19, 21)

DISPATCH_RULE = (
    "dispatch (r11 C1): the stage listener 0x99650 (jump table 0x5e7cd0) broadcasts op 201-208/210/212 as message "
    "0x49 to handler 0xbc2e0 (jump table 0x5e907c: 201 0xbc438, 202 0xbc472, 203 0xbc4b0, 204 0xbc4d4, 205 0xbc503, "
    "206 0xbc527, 207 0xbc54b, 208 0xbc598, 210 0xbc5d5, 212 0xbc61a); op 209/211 fall to the listener default "
    "0x99dc1 (no effect). Types: 201 p[0] (bc443 cmp esi,6; ja exit), 202 p[0]+60 (p[0] 1..11, bc47d..bc483), "
    "203 8, 204 p[4]+44 (p[4] 1..11, bc4df..bc4e5), 205 10, 206 33, 207 p[0]+11 (p[0] 1..5, bc552..bc564), 208 11, "
    "210 17+b+4a and 212 25+b+4a (a=p[0]<=1, b=p[1]<=3, bc5e0..bc5f2 / bc625..bc633); out of range -> handler exit")
BRANCH_RULE = (
    "branch latch (r11 C4, 0xbc310..0xbc371): byte listener+0x1d is sticky; while 0 each op 2xx recomputes it "
    "(R9: ch5 note 69 reached and skill counter >= 9). Track id 1 events run only while it is 0, track id 2 events "
    "only once it is 1, other track ids never. success_latch_off replays track (3,1) for the whole song (the latch "
    "never sets); success_latch_on replays (3,1) before latch_frame and (3,2) from it (default: the first op 2xx "
    "frame on (3,2), which matches note 69 within one frame in 58 of 74 songs per R9). SIFAS has no live latch")
WINDOW_RULE = (
    "window (r11 C3, 0xbc390..0xbc410, 0xbc585 add edx,0x84d0): threshold = one 16th note at the first tempo "
    "(first tempo * 60 // 4_000_000 frames; equal to the eboot 0x38df00/0xc39f0 value for all 56 op 2xx songs), "
    "effMs = trunc(f32(f32(dur) / 60) * 1000) (0xc3a70) when dur > threshold, else 0; startMs is the same f32 "
    "conversion of the frame; the gimmick window is effMs * 1000 + 34000 us from dispatch, so it expires at "
    "audio_lead + startMs + effMs + 34 ms on the soundtrack clock (the late-dispatch branch max(1, ...) reaches the "
    "same absolute end). A short cue is a 34 ms window. BTL end references are ignored: 0x99f50 acts on op 70 only "
    "(C14)")
MANAGER_RULE = (
    "manager 0x239be0 (r11 C5): for every record whose type (obj+0xe4 = record +0x0c) equals the op's type, "
    "0x22ea00(g, 1) first stops a running gimmick and restores the pristine record (+0x228 speed 1.0, +0x22c fade-in "
    "0, +0x230 fade-out 8.0, +0x224 -1, ray colours 0); the op's apply functor then selects or rejects it and "
    "writes its fields; a selected record restarts (0x239900 -> play 0x22de20) with the window and gets the post "
    "functor. A running activation of every record of the type is therefore cut at the onset (values.endRule "
    "'stopped_by_restart' / 'stopped_by_deselect'); only selected records get a new activation")
COLOUR_RULE = (
    "colour setters 0x22f470 / ray 0x22f510 (r11 C10): a record with lock byte +0x6a == 1 ignores the write; code 1 "
    "(controller member) is kept, 11..19 are kept (11..21 when [[g+0x20]+0x108] != 0, a flag whose meaning is "
    "unproven), anything else becomes 0 (white). colour_clamp=None leaves codes 20/21 unresolved (typed outcome "
    "'colour_clamp_unproven'); 19 or 21 picks a reading explicitly")
EXPIRY_RULE = (
    "expiry 0x22d29b (r11 C9): at window end a kind-3 gimmick fades out over fadeOutFrames (state 3); a gimmick "
    "with a main take (clip, kind != 2) that does not loop (loop mode 0) or has loop mode 2 fades out in state 2; "
    "any other gimmick stops at once. The lane ends at the window like compile_cues' default; values.expiry names "
    "the case. Whether the clip resolves to a take is approximated by 'has a clip'")
SPEED_RULE = (
    "gimmick speed g+0x228 (op 201 0xbc6cc, op 210 0xbc89e, op 212 0xbcaf1; every other op leaves the 1.0 that the "
    "reset restores) is carried as values.gimmickSpeed. The engine's 2x controller advance (research r11 gimmick2x "
    "C3) is NOT applied here. values.clipIn of a take activation is sum(previous duration x previous gimmickSpeed) "
    "(take seconds at engine factor 1; a consumer that applies an engine factor scales clipIn and gimmickSpeed "
    "alike). A laser activation's clipIn is the accumulated wall time, as in compile_cues")
OUTCOME_TYPES = {
    # activation values.outcomes
    "kind3_clip_time_fade_driven": "kind-3 clip time follows the fade value g+0x238 (KIND3_OUTCOME); not modelled",
    "colour_clamp_unproven": "colour code 20/21 kept or zeroed by an unproven flag (COLOUR_RULE); colourCode None",
    "sub_animation_unresolved": "op 210/212 start sub-animation slot p[2] (0x22f0f0); the slot clips are not traced",
    "laser_interval_override_unproven": "op 210 p[0xc] >= 0 overrides laser preset row +0x18 (meaning unproven)",
    "laser_preset_stale": "the laser preset index is -1 or outside the stage table; 0x22e550 reuses a stale row",
    "laser_without_attachment": "a kind-2 record without an attachment name",
    "efx_override_without_spawn": "an efx override on a record of kind other than 4/6 never reaches 0x6eff0 (C11)",
    "loop_mode_2_take_lane_only": "a loop-mode 2 take gets no take values (compile_cues 'lane' rule)",
    "take_not_available": "the record's clip is not one of take_names",
    # ledger lane values.outcome
    "branch_not_selected": "a (3,2) command while the success latch stays off",
    "skipped_after_latch": "a (3,1) command at or after the latch frame",
    "branch_before_latch": "a (3,2) command before the latch frame",
    "not_a_stage_branch_track": "a command on a track other than (3,1)/(3,2)",
    "listener_no_op": "op 209/211 (listener default 0x99dc1)",
    "type_out_of_range": "the handler exits on an out-of-range type field (DISPATCH_RULE)",
    "after_soundtrack_end": "the onset is at or after the soundtrack duration",
    "no_stage_target": "no record of the stage has the command's type",
    "no_member_selected": "every record of the type fails the selector: running ones stop, none restarts",
}
KIND3_OUTCOME = (
    "kind-3 clip time is driven by the fade value g+0x238 (research r11 gimmick2x C2), which this compiler does not "
    "model; the activation carries the window, fades and blink fields only")


# --- copied helpers ---------------------------------------------------------------------------------------------
# COPIED (dedupe after fix1211-rate lands): sifac_stage_cues.engine_loop_mode on branch fix1211-rate
# (4a53a84 "Read the gimmick loop mode as the engine does: low byte, >= 4 -> 0"). At this module's base 130f3f5
# parse_gimmick_data still returns the raw u32 at record +0x68; the engine reads only its low byte (0x22de64..0x22de72).
def _engine_loop_mode(raw):
    low = raw & 0xFF
    return low if low < 4 else 0


# COPIED (dedupe after fix1211-rate lands): sifac_stage_program.short_cue_threshold on branch fix1211-rate
# (e8c108a "Take the op299 short-cue threshold from the song's first tempo"), plus a refusal when a tempo change lies
# inside the first 16th note, where the first-tempo form would no longer equal the eboot's absolute-tick value.
def short_cue_threshold(tempos):
    """The op 2xx short-cue threshold in 60 Hz frames (``WINDOW_RULE``): one 16th note at the first tempo."""
    first = tempos[0][1]
    if len(tempos) > 1 and tempos[1][0] < first / 4:
        raise ValueError("The SIFAC song changes tempo inside its first 16th note, which the unit command window rule "
                         "does not model.")
    return first * _FPS // 4_000_000


# COPIED (dedupe with sifac_stage_cues.parse_gimmick_data, which keeps this lookup inline): find the
# s_gimmick_datas table of a decoded gimmick_data.gmk through its SYM records.
_SYMBOL = b"SYM\0\x18\0\0\0"
_TABLE = b"s_gimmick_datas\0"
_SYMBOL_FIELDS = Struct("<QQ4xI")
_ROW_SIZE = 0x70
_MAX_GMK_SIZE = 1024 * 1024


def _gimmick_table(data):
    if not 12 <= len(data) <= _MAX_GMK_SIZE or data[:4] != b"BLBN":
        raise ValueError("Invalid SIFAC stage gimmick file.")
    table = None
    symbol = data.find(_SYMBOL, 12)
    while 0 <= symbol <= len(data) - 36:
        if symbol % 4 == 0:
            start, name_offset, size = _SYMBOL_FIELDS.unpack_from(data, symbol + 12)
            if data[name_offset:name_offset + len(_TABLE)] == _TABLE:
                if table is not None or start < 12 or start + size > len(data) or size % _ROW_SIZE:
                    raise ValueError("Invalid SIFAC stage gimmick table.")
                table = memoryview(data)[start:start + size]
        symbol = data.find(_SYMBOL, symbol + len(_SYMBOL))
    if table is None:
        raise ValueError("SIFAC stage gimmick table is missing.")
    return table
# --- end of copied helpers --------------------------------------------------------------------------------------


# Record fields the unit commands read (record -> gimmick object +0xd8, eboot 0x22bf99): +0x00 id, +0x0c type
# (obj+0xe4, compared at 0x239c76), +0x10 u16 subA (obj+0xe8, selector of 203/208, colour index of 212),
# +0x12 u16 subB (obj+0xea, selector of 201), +0x20 kind, +0x30 colour code (obj+0x108), +0x40 laser preset index
# (obj+0x118), +0x58 efx id (obj+0x130), +0x68 loop byte (obj+0x140), +0x6a colour lock (obj+0x142).
_UNIT_ROW = Struct("<I8xiHH")


def read_unit_fields(data):
    """Return, for every s_gimmick_datas record in source order, the fields the unit commands read."""
    table = _gimmick_table(data)
    rows = []
    for start in range(0, len(table), _ROW_SIZE):
        row = table[start:start + _ROW_SIZE]
        record_id, unit_type, sub_a, sub_b = _UNIT_ROW.unpack_from(row)
        rows.append({"id": record_id, "unitType": unit_type, "subA": sub_a, "subB": sub_b,
                     "kind": unpack_from("<I", row, 0x20)[0], "colourCode": row[0x30],
                     "laserPreset": unpack_from("<i", row, 0x40)[0], "efxId": unpack_from("<i", row, 0x58)[0],
                     "loopByte": row[0x68], "colourLock": row[0x6a]})
    return rows


def unit_cues(data):
    """``sifac_stage_cues.parse_gimmick_data`` rows of a decoded gimmick_data.gmk, each with ``unitFields``."""
    cues = sifac_stage_cues.parse_gimmick_data(data)
    fields = read_unit_fields(data)
    if len(cues) != len(fields) or any(cue["id"] != row["id"] or cue["unknownIds"][2] != row["unitType"]
                                       or cue["kind"] != row["kind"] for cue, row in zip(cues, fields)):
        raise ValueError("Invalid SIFAC stage gimmick table.")
    return [{**cue, "unitFields": row} for cue, row in zip(cues, fields)]


def read_stage_unit_cues(path, *, expected_sha256=None):
    """The ``unit_cues`` of an original SIFAC stage PAC (like ``sifac_stage_source.read_cues``)."""
    if path.suffix.casefold() != ".pac":
        raise ValueError("Choose the original SIFAC stage PAC.")
    raw, _ = sifac_stage_source._read_pac(path, expected_sha256)
    native, *_ = sifac_stage_source.decoder_modules()
    try:
        controls = sifac_stage_source._arc(sifac_stage_source._arc(raw, native)["data.pac"], native)
        data = controls["gimmick_data.gmk"]
    except (KeyError, IndexError) as error:
        raise ValueError("The SIFAC stage PAC is missing its original cue table.") from error
    return unit_cues(data)


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


def frames_to_milliseconds(frames):
    """0xc3a70: trunc(f32(f32(frames) / 60) * 1000)."""
    return int(_f32(_f32(_f32(float(frames)) / 60.0) * 1000.0))


def decode_unit_command(opcode, payload):
    """Decode one op 201-212 payload as the eboot handler 0xbc2e0 and its functors read it.

    Returns a dict with ``type`` (None when the handler exits for an out-of-range field, or for the listener no-ops
    209/211) and the op's fields. A payload whose size is not the op's fixed size is refused.
    """
    if opcode not in UNIT_OPCODES:
        raise ValueError("Not a SIFAC unit stage command (op 201-212).")
    if opcode in NO_OP_OPCODES:
        return {"opcode": opcode, "type": None, "noOp": True}
    payload = bytes(payload)
    if len(payload) != PAYLOAD_SIZES[opcode]:
        raise ValueError("Invalid SIFAC op %d payload: %d bytes, expected %d." % (
            opcode, len(payload), PAYLOAD_SIZES[opcode]))
    p = payload
    command = {"opcode": opcode}
    if opcode == 201:  # 0xbc438; functor 0xbc6a0
        command.update(type=p[0] if p[0] <= 6 else None, selectorB=p[1], colour=p[2],
                       speed=unpack_from("<f", p, 4)[0])
    elif opcode in (202, 207):  # 0xbc472 / 0xbc54b; functor 0xbc6f0 (no writes)
        low, high, base = (1, 11, 60) if opcode == 202 else (1, 5, 11)
        command.update(group=p[0], type=p[0] + base if low <= p[0] <= high else None)
    elif opcode in (203, 208):  # 0xbc4b0 / 0xbc598; functors 0xbc700 / 0xbc820
        command.update(type=8 if opcode == 203 else 11, efx=unpack_from("<i", p, 0)[0], selectorA=p[4],
                       colour=p[5])
    elif opcode == 204:  # 0xbc4d4; functor 0xbc760
        command.update(group=p[4], type=p[4] + 44 if 1 <= p[4] <= 11 else None, efx=unpack_from("<i", p, 0)[0],
                       colour=p[5])
    elif opcode in (205, 206):  # 0xbc503 / 0xbc527; functors 0xbc7a0 / 0xbc7e0
        command.update(type=10 if opcode == 205 else 33, efx=unpack_from("<i", p, 0)[0], colour=p[4])
    else:  # 210 0xbc5d5 (functors 0xbc880 / 0xbc9e0), 212 0xbc61a (0xbca60 / 0xbcbf0)
        a, b = p[0], p[1]
        base = 17 if opcode == 210 else 25
        command.update(a=a, b=b, type=base + b + 4 * a if a <= 1 and b <= 3 else None, subAnimation=p[2],
                       speed=unpack_from("<f", p, 4)[0])
        if opcode == 210:
            command.update(laserPreset=unpack_from("<i", p, 8)[0], laserInterval=unpack_from("<i", p, 12)[0],
                           pattern=p[16], colours=list(p[17:28]))
        else:
            command.update(blinkMode=p[8], beatSelect=p[9], period=unpack_from("<i", p, 12)[0],
                           fadeIn=unpack_from("<b", p, 16)[0], fadeOut=unpack_from("<b", p, 17)[0], pattern=p[18],
                           colours=list(p[19:30]))
    return command


def colour_code(code, *, locked, clamp):
    """The colour setter 0x22f470 (``COLOUR_RULE``): returns (code written or None when locked, outcome or None)."""
    if locked:
        return None, None
    if code == 1 or 11 <= code <= 19:
        return code, None
    if code in (20, 21):
        if clamp is None:
            return None, {"type": "colour_clamp_unproven", "code": code, "narrow": 0, "wide": code}
        return (code if clamp == 21 else 0), None
    return 0, None


def _ray_index(pattern, ray):
    """0xbc8e9..0xbc96a: the colour slot of ray 0..10 for an op 210 pattern (None = slot 0 default)."""
    return {2: ray, 7: ray, 3: ray // 3, 4: ray % 3, 5: ray >> 2, 6: ray & 1}.get(pattern)


def _spot_index(pattern, sub_a):
    """0xbca74..0xbcadb: the colour slot of an op 212 record (0 when subA is 0, the pattern has no case or k > 10)."""
    if not sub_a or pattern not in (2, 4, 6, 7):
        return 0
    i = sub_a - 1
    k = {2: i, 7: i, 4: i % 3, 6: i & 1}[pattern]
    return k if k <= 10 else 0


def blink_period(command, tempo):
    """op 212 period (0xbcb1c..0xbcb64): p[0xc] when >= 0, else round(K / BPM) with K = 3600, 7200 (p[9] == 1) or
    14400 (p[9] == 2) and BPM = 60 / (us per quarter * 1e-6) at dispatch (0x38df80); round is C round()."""
    if command["period"] >= 0:
        return command["period"], "explicit"
    constant = 7200.0 if command["beatSelect"] == 1 else 14400.0 if command["beatSelect"] == 2 else 3600.0
    value = constant / (60.0 / (tempo * 1e-6))
    return int(math.floor(value + 0.5)), "bpm"


def blink_on(mode, period, sub_a, frame):
    """Kind-3 blink state at an integer 60 Hz frame after the start (0x22d0be..0x22d1b8, r11 C9)."""
    if period <= 0:
        return mode == 0
    phase = frame % (2 * period) < period
    if mode == 1:
        return phase
    if mode == 2:
        return phase ^ bool(sub_a & 1)
    if mode == 3:
        return period * sub_a <= frame
    return True


def apply_unit_command(command, cue, *, tempo, colour_clamp=None):
    """Return (selected, writes, outcomes) of one op on one record of its type, from the pristine record state."""
    fields = cue["unitFields"]
    opcode = command["opcode"]
    locked = fields["colourLock"] == 1
    writes = {"gimmickSpeed": 1.0, "colourCode": fields["colourCode"], "fadeInFrames": 0.0,
              "fadeOutFrames": DEFAULT_FADE_OUT_FRAMES}
    outcomes = []

    def colour(code):
        value, outcome = colour_code(code, locked=locked, clamp=colour_clamp)
        if outcome:
            outcomes.append({**outcome, "field": "colourCode"})
            writes["colourCode"] = None
        elif value is not None:
            writes["colourCode"] = value
        else:
            writes["colourLocked"] = True

    if opcode == 201:
        if fields["subB"] and fields["subB"] != command["selectorB"]:
            return False, {}, []
        writes["gimmickSpeed"] = command["speed"]
        colour(command["colour"])
    elif opcode in (203, 208):
        if fields["subA"] and fields["subA"] != command["selectorA"]:
            return False, {}, []
    if opcode in (203, 204, 205, 206, 208):
        writes["efxId"] = command["efx"] if command["efx"] > 0 else fields["efxId"]
        if command["efx"] > 0 and fields["kind"] not in (4, 6):
            outcomes.append({"type": "efx_override_without_spawn", "efxId": command["efx"], "kind": fields["kind"]})
        colour(command["colour"])
    elif opcode == 210:
        writes["gimmickSpeed"] = command["speed"]
        writes["laserPreset"] = command["laserPreset"]
        writes["laserIntervalOverride"] = command["laserInterval"] if command["laserInterval"] >= 0 else None
        rays = []
        for ray in range(11):
            k = _ray_index(command["pattern"], ray)
            value, outcome = colour_code(command["colours"][0 if k is None else k], locked=locked,
                                         clamp=colour_clamp)
            if outcome:
                outcomes.append({**outcome, "field": "rayColourCodes", "ray": ray})
            rays.append(0 if locked else value)
        writes["rayColourCodes"] = rays
        writes["rayCount"] = 8 if command["pattern"] in (5, 6) else 11 if command["pattern"] == 7 else 9
        writes["subAnimation"] = command["subAnimation"]
        if command["laserInterval"] >= 0:
            outcomes.append({"type": "laser_interval_override_unproven", "value": command["laserInterval"]})
    elif opcode == 212:
        colour(command["colours"][_spot_index(command["pattern"], fields["subA"])])
        writes["gimmickSpeed"] = command["speed"]
        writes["fadeInFrames"] = max(0.0, float(command["fadeIn"]))
        writes["fadeOutFrames"] = float(command["fadeOut"]) if command["fadeOut"] >= 0 else DEFAULT_FADE_OUT_FRAMES
        writes["blinkPeriodFrames"], writes["blinkPeriodSource"] = blink_period(command, tempo)
        writes["blinkMode"] = command["blinkMode"] if 1 <= command["blinkMode"] <= 3 else 0
        writes["blinkSubA"] = fields["subA"]
        writes["subAnimation"] = command["subAnimation"]
    if writes.get("subAnimation"):
        outcomes.append({"type": "sub_animation_unresolved", "slot": writes["subAnimation"]})
    return True, writes, outcomes


def _check_cues(cues):
    for cue in cues:
        if cue["unknownIds"][2] == -1:
            continue
        fields = cue.get("unitFields")
        if (not isinstance(fields, dict) or fields.get("unitType") != cue["unknownIds"][2]
                or any(type(fields.get(key)) is not int for key in (
                    "subA", "subB", "kind", "colourCode", "laserPreset", "efxId", "loopByte", "colourLock"))):
            raise ValueError("The unit stage commands need the gimmick unit fields "
                             "(sifac_stage_unit_program.unit_cues).")


def compile_unit_cues(raw, cues, *, audio_lead, tempos, source_id, duration, take_names=(),
                      track="success_latch_off", latch_frame=None, colour_clamp=None, laser_presets=None):
    """Return record activations for a linear replay of the unit stage commands op 201-212.

    ``cues`` are ``unit_cues`` rows (``parse_gimmick_data`` rows with ``unitFields``); ``raw`` is the scene_stage
    timeline; ``audio_lead`` and ``tempos`` come from the song's channel 1 score, as for ``compile_cues``.

    ``track``: ``"success_latch_off"`` (default) replays track (3,1); ``"success_latch_on"`` replays (3,1) before
    ``latch_frame`` and (3,2) from it (``BRANCH_RULE``). ``colour_clamp`` resolves codes 20/21 (``COLOUR_RULE``).
    ``laser_presets`` (optional) is the stage's laser preset count; an op 210 preset outside it is a typed outcome.

    Lanes have the ``compile_cues`` shape (``{"id", "kind": "stage", "label", "sourceFormat", "events"}``); kind-1
    take activations carry ``animationTake``, ``repeat`` and ``clipIn``, kind-2 laser activations ``laserIndex``
    and ``clipIn``. Every activation's values also carry the op fields (``gimmickSpeed``, ``colourCode``,
    ``fadeInFrames``, ``fadeOutFrames``, op-specific fields), the window (``windowStop``, ``windowMilliseconds``,
    ``shortCue``), ``expiry``, ``endRule`` and a list of typed ``outcomes`` for what is not realized. Commands that
    produce no activation are recorded as events of a final ``"kind": "ledger"`` lane, each with a typed
    ``values.outcome``. Outcome types: ``OUTCOME_TYPES``.

    Lane times follow ``compile_cues``: onset = audio_lead + frame / 60 (0 for frame 0); the lane ends at the
    window (``WINDOW_RULE``, absolute on the BTL clock, so a frame-0 window also covers the audio lead), capped at
    ``duration`` and cut by the next command of the record's type (``MANAGER_RULE``).
    """
    if not 0 < duration <= 3600 or not tempos:
        raise ValueError("Import the SIFAC soundtrack before building its stage cue program.")
    if track not in TRACKS:
        raise ValueError("Choose a supported SIFAC success-latch branch.")
    if colour_clamp not in COLOUR_CLAMPS:
        raise ValueError("Choose a supported SIFAC colour clamp.")
    if latch_frame is not None and (track != "success_latch_on" or type(latch_frame) is not int or latch_frame < 0):
        raise ValueError("A latch frame needs the success-latch-on branch and a frame >= 0.")
    if laser_presets is not None and (type(laser_presets) is not int or laser_presets < 0):
        raise ValueError("Choose a valid SIFAC laser preset count.")
    _check_cues(cues)
    timeline = sifac_stage_timeline.read_timeline(raw)
    for track_id in (1, 2) if track == "success_latch_on" else (1,):
        if sum(row["kind"] == 3 and row["id"] == track_id for row in timeline) != 1:
            raise ValueError("The selected SIFAC timeline does not contain one stage branch track (3,%d)." % track_id)

    entries = []
    for row in timeline:
        for event in row["events"]:
            if event["opcode"] in UNIT_OPCODES:
                command = decode_unit_command(event["opcode"], bytes.fromhex(event["payload"]))
                entries.append((event, (row["kind"], row["id"]), command))
    if not entries:
        raise ValueError("The SIFAC timeline has no unit stage commands (op 201-212).")
    if track == "success_latch_on" and latch_frame is None:
        frames = [event["sourceFrame"] for event, where, _ in entries if where == (3, 2)]
        if not frames:
            raise ValueError("The SIFAC timeline has no success-branch unit command to set the latch frame.")
        latch_frame = min(frames)
    threshold = short_cue_threshold(tempos)

    groups = {}
    for ordinal, cue in enumerate(cues):
        if cue["unknownIds"][2] != -1:
            groups.setdefault(cue["unknownIds"][2], []).append((ordinal, cue))
    lanes, active, take_phase, wall_phase, ledger, used = {}, {}, {}, {}, [], set()
    take_names = set(take_names)
    tempo_times = [time for time, _ in tempos]

    def record(event, where, command, outcome):
        ledger.append({"id": f"{source_id}:ledger:{event['index']}:{where[0]}.{where[1]}", "label":
                       f"SIFAC {event['opcode']}", "start": (audio_lead / 1000 + event["sourceFrame"] / _FPS
                                                              if event["sourceFrame"] else 0), "duration": 0,
                       "values": {"opcode": event["opcode"], "payload": event["payload"],
                                  "sourceFrame": event["sourceFrame"], "sourceDuration": event["sourceDuration"],
                                  "track": list(where), "unitType": command.get("type"), "outcome": outcome}})

    for event, where, command in sorted(entries, key=lambda item: (item[0]["sourceFrame"], item[0]["index"],
                                                                     item[1])):
        frame = event["sourceFrame"]
        if where not in ((3, 1), (3, 2)):
            record(event, where, command, {"type": "not_a_stage_branch_track"})
            continue
        if track == "success_latch_off" and where == (3, 2):
            record(event, where, command, {"type": "branch_not_selected"})
            continue
        if track == "success_latch_on" and (where == (3, 1)) == (frame >= latch_frame):
            record(event, where, command, {"type": "skipped_after_latch" if where == (3, 1) else
                                           "branch_before_latch", "latchFrame": latch_frame})
            continue
        if command.get("noOp"):
            record(event, where, command, {"type": "listener_no_op"})
            continue
        if command["type"] is None:
            record(event, where, command, {"type": "type_out_of_range"})
            continue
        onset = (audio_lead / 1000 + frame / _FPS) if frame else 0
        if onset >= duration:
            record(event, where, command, {"type": "after_soundtrack_end"})
            continue
        members = groups.get(command["type"], ())
        if not members:
            record(event, where, command, {"type": "no_stage_target"})
            continue
        source_duration = event["sourceDuration"]
        start_ms = frames_to_milliseconds(frame)
        effective_ms = frames_to_milliseconds(source_duration) if source_duration > threshold else 0
        window_stop = audio_lead / 1000 + (start_ms + effective_ms + WINDOW_PAD_MILLISECONDS) / 1000
        tempo = tempos[bisect_right(tempo_times, frame * 1_000_000 / _FPS) - 1][1]
        selected = []
        for ordinal, cue in members:
            chosen, writes, outcomes = apply_unit_command(command, cue, tempo=tempo, colour_clamp=colour_clamp)
            previous = active.get(ordinal)
            if previous and previous["start"] + previous["duration"] > onset:
                previous["duration"] = onset - previous["start"]
                previous["values"]["endRule"] = "stopped_by_restart" if chosen else "stopped_by_deselect"
            if chosen:
                selected.append((ordinal, cue, writes, outcomes))
        if not selected:
            record(event, where, command, {"type": "no_member_selected",
                                           "members": [ordinal for ordinal, _ in members]})
            continue
        for ordinal, cue, writes, outcomes in selected:
            lane = lanes.setdefault(ordinal, {"id": f"{source_id}:{ordinal}", "kind": "stage", "label": cue["name"],
                                              "sourceFormat": "sifac-stage-program", "events": []})
            previous = active.get(ordinal)
            if previous:
                take_phase[ordinal] = (take_phase.get(ordinal, 0)
                                       + previous["duration"] * previous["values"]["gimmickSpeed"])
                wall_phase[ordinal] = wall_phase.get(ordinal, 0) + previous["duration"]
            kind = cue["kind"]
            mode = _engine_loop_mode(cue["loopMode"])
            if kind == 3:
                expiry = "fade_out_state3"
            elif cue["clip"] and kind != 2 and mode in (0, 2):
                expiry = "fade_out_state2"
            else:
                expiry = "stop"
            values = {"opcode": event["opcode"], "payload": event["payload"], "sourceFrame": frame,
                      "sourceDuration": source_duration, "unitType": command["type"], "track": list(where),
                      "sourceCueKind": kind, "sourceCueOrder": [event["index"], ordinal], **writes,
                      "windowStop": window_stop, "windowMilliseconds": effective_ms + WINDOW_PAD_MILLISECONDS,
                      "shortCue": source_duration <= threshold, "expiry": expiry, "endRule": "window",
                      "outcomes": list(outcomes)}
            if kind == 1 and cue["clip"] in take_names and mode in (0, 1, 3):
                values.update(animationTake=cue["clip"], repeat=mode != 0,
                              clipIn=take_phase.get(ordinal, 0) if mode else 0)
            elif kind == 1 and cue["clip"] in take_names:
                values["outcomes"].append({"type": "loop_mode_2_take_lane_only"})
            elif kind == 1 and cue["clip"]:
                values["outcomes"].append({"type": "take_not_available", "clip": cue["clip"]})
            elif kind == 2 and not cue["attachment"]:
                values["outcomes"].append({"type": "laser_without_attachment"})
            elif kind == 2:
                preset = writes.get("laserPreset", cue["unitFields"]["laserPreset"])
                if preset < 0 or laser_presets is not None and preset >= laser_presets:
                    values["outcomes"].append({"type": "laser_preset_stale", "laserPreset": preset})
                else:
                    values.update(laserIndex=preset, clipIn=wall_phase.get(ordinal, 0))
            elif kind == 3:
                values["outcomes"].append({"type": "kind3_clip_time_fade_driven"})
            identity = f"{lane['id']}:{event['index']}"
            if identity in used:
                identity += f":{where[1]}"
            used.add(identity)
            activation = {"id": identity, "label": cue["name"], "start": onset,
                          "duration": min(duration, window_stop) - onset, "stageSourceCue": cue, "values": values}
            lane["events"].append(activation)
            active[ordinal] = activation
    if not lanes:
        raise ValueError("The stage source has no gimmick for this song's unit stage commands (op 201-212).")
    result = list(lanes.values())
    if ledger:
        result.append({"id": f"{source_id}:ledger", "kind": "ledger", "label": "SIFAC unit commands not realized",
                       "sourceFormat": "sifac-stage-unit-ledger", "events": ledger})
    return result
