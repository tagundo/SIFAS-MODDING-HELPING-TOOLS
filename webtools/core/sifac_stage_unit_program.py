"""Compile the PS4 SIFAC unit stage commands op 201-212 (Aqours / Saint Snow songs) on the soundtrack clock.

``compile_cues`` (sifac_stage_program) replays op 299, which addresses gimmick records by group (record +0x08). The
unit commands op 201-212 address records by type (record +0x0c, ``unknownIds[2]``) instead, so this module compiles
them separately and returns lanes in the shape ``compile_cues`` returns. Evidence: PS4 eboot CUSA24620 (VA) and the
census of the 130 original scene_stage timelines and 30 stage PACs (research r11 ops2xx, claims C1-C20, all confirmed
by the verifier; research r13 clock_fade K1-K15, colorflag C1-C12 and stagepick S1-S12 with their verifier
corrections; research r18 F1-F5, Q1, Q3 and r20 A1-A6, C7, P5 with their verifier corrections). Every r13 rule
that changes the previous output is opt-in (``stage_group``, ``rate``, ``clip_lookup``, ``kind3``,
``sub_animation``, ``dispatch_delay_ms``), and so is the r18/r20 take advance (``take_advance``). Two r18/r20 rules
changed defaults: ``first_update`` is ``"dispatch_frame"`` (r18 F4), and an op 212 auto blink period needs the chart
channel 1 tempo map (``chart_tempo_map``, r20 C7; a command that needs it is refused without it).
"""
from bisect import bisect_right
from fractions import Fraction
import math
from struct import Struct, pack, unpack, unpack_from

from . import sifac_stage_cues, sifac_stage_source, sifac_stage_timeline
from . import sifac_stage_program
from .sifac_stage_emission import _palette_index
from .sifac_stage_engine_rules import (engine_expiry_update, engine_take_advance, engine_take_advance_frames,
                                       takes_engine_advance)
from .sifac_stage_program import (CLIP_LOOKUP_RULES, ENGINE_SPEED, KIND3_RULES, RATE_RULES, _controller_advance,
                                  _take_name, motion_entry_names, resolve_engine_clip)


_FPS = 60
UNIT_OPCODES = tuple(range(201, 213))
NO_OP_OPCODES = (209, 211)
# Payload sizes; the census of 20532 events never deviates from them (r11 C2). Op 209/211 have no handler and no
# defined size (census count 0); decode_unit_command records their size as payloadSize.
PAYLOAD_SIZES = {201: 8, 202: 4, 203: 8, 204: 8, 205: 8, 206: 8, 207: 4, 208: 8, 210: 28, 212: 32}
DEFAULT_FADE_OUT_FRAMES = 8.0
WINDOW_PAD_MILLISECONDS = 34
DISPATCH_DELAY_MILLISECONDS = (0, 19)  # the dispatch lateness bound (r18 F3), inclusive
HOLD_FLAG = 0  # HOLD_RULE
TRACKS = ("success_latch_off", "success_latch_on")
COLOUR_CLAMPS = (None, 19, 21)
STAGE_GROUPS = (0, 1, 2)
FIRST_UPDATES = ("dispatch_frame", "next_frame")
SUB_ANIMATION_RULES = ("unresolved", "engine")
TAKE_ADVANCE_RULES = ("none", "engine")  # TAKE_ADVANCE_RULE
BLINK_CONSTANTS = {1: 7200.0, 2: 14400.0}  # K by beat select p[9] (0x5e90f0..0x5e9100); any other value: 3600.0
CHART_TEMPO_SOURCE = "chart_ch1"
_MAX_TEMPO_ROWS = 100_000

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
    "window (r11 C3; research r13 clock_fade K11 as corrected by its verifier; handler 0xbc390..0xbc410 and the op299 "
    "twin 0xbc1c4..0xbc272): threshold = one 16th note at the first tempo (sifac_stage_program.short_cue_threshold, "
    "equal to the eboot 0x38df00/0xc39f0 value for all 56 op 2xx songs; a tempo change inside the first 16th note is "
    "refused). effMs = trunc(f32(f32(dur) / 60) * 1000) (0xc3a70) when dur > threshold, else 0 (a short cue still "
    "gets the 34 ms pad; it is not 'no expiry'); startMs is the same conversion of the frame and now the song clock "
    "in ms at dispatch ([[r12+0x30]+8] at 0xbc3ed/0xbc3f2 in 0xbc2e0; the op299 twin reads [[r15+0x30]+8] at "
    "0xbc21c), written by the time object update 0xc3967. If startMs >= now the window is effMs, otherwise (late "
    "dispatch, 0xbc3e4..0xbc40b) max(1, startMs + effMs - now); the gimmick window is window * 1000 + 34000 us from "
    "now (imul 0x3e8; add 0x84d0). So it ends at startMs + effMs + 34 ms when the command is dispatched at startMs, "
    "at that same absolute end for a long cue dispatched late by less than effMs, and at now + 1 + 34 ms for a late "
    "short cue, provided the hold flag is 0 (HOLD_RULE). BTL end references are ignored: 0x99f50 acts on op 70 only "
    "(C14)")
DISPATCH_MODEL_RULE = (
    "dispatch model (offline; research r18 F1-F4, each confirmed by its verifier). Frame order (F1): within one "
    "main-loop iteration (app frame 0xad90) the update dispatcher 0x43bcd0 runs phase-major, and in phase 1 the "
    "Live task (bucket 0; its play state 13 0x90870 runs the BTL update 0x991b0, which delivers the op 2xx starts "
    "through the listener 0x99650 to the handler 0xbc2e0) runs before the Stage task (bucket 1; 0x2378e0 -> "
    "0x237900 -> 0x22ccb0 for every gimmick), then draw 0x43bdf0 and flip. Clock (F2): the BTL clock follows the "
    "audio position in steps of 15.666..17.666 ms (a deviation over 1 s snaps it), and a command of frame F fires "
    "in the first update whose clock frames trunc(t) >= F. Lateness (F3): there the song clock reads now = startMs "
    "+ L with L = now - startMs in [0, 19] ms, never negative (exact f32 brute force over F = 1..36000 and clock "
    "simulation; L = 0 in about 1.6% of simulated dispatches; a clock snap makes L unbounded, not modelled). now is "
    "not known offline: dispatch_delay_ms = L is a parameter in 0..19 (default 0, the previous output: every window "
    "ends at audio_lead + startMs + effMs + 34 ms); values.dispatchDelayMilliseconds is the delay used. The dispatch "
    "moment is audio_lead + frame / 60 + dispatch_delay_ms / 1000 s, when the song clock reads now (startMs "
    "truncates frame / 60 s to whole ms, so windowStop can lie up to 1 ms before the moment plus the window). The "
    "window is measured from that moment, and so is every kind-3 value: the updates run at the moment plus whole "
    "60 Hz frames, so fadeStart, fadeStop, fadeValueKeys, clipTimeKeys and the kind-3 subAnimationStop move with "
    "the delay, values.fadeStartFrame counts updates from the moment, and a later command of the record's type cuts "
    "at its own dispatch moment. Lane onsets and the lane cut stay on the nominal frame time (the compile_cues "
    "shape). values.windowStopRange is [earliest, latest] window end over the integer delays 0..19 ms (a long cue "
    "ends at startMs + effMs + 34 ms for every delay below effMs; a short cue 34 ms after the dispatch at L = 0 and "
    "35 ms after it at L >= 1) and values.fadeStopRange [earliest, latest] fade stop over the same delays in the "
    "chosen first_update order, each anchored at its own dispatch moment. The ranges are bounds, not measurements. "
    "first_update (F4): 'dispatch_frame' (default) runs the gimmick's first state-1 update (window countdown and "
    "clip advance) in the dispatch iteration, because the dispatch (bucket 0) precedes 0x237900 (bucket 1) in the "
    "same phase-1 pass, so the window expires at update ceil(W * 60) - 1 counted from the dispatch frame (the "
    "assumption of the r13 K11/K13 worked examples); 'next_frame' (kept as an option) runs it one 60 Hz frame later, "
    "the ceil(W * 60) convention compile_cues' KIND3_FADE_RULE used before r18 F4, which F4 found one frame late. It moves only "
    "the kind-3 values. When W * 60 is a whole number (a window of win + 34 ms with win = 16 mod 50) the real dt of "
    "16666/16667 us can move the expiry by one update (F4 verifier); the keys use the ideal dt")
HOLD_RULE = (
    "hold flag (modelled as 0, HOLD_FLAG; research r18 Q1a-Q1c confirmed and Q1d as corrected by its verifier, F7 "
    "and F9 confirmed): the handler passes byte listener+0x1c (0xbc468, 0xbc4a2, 0xbc57c, 0xbc5cb, 0xbc65f) as r8 "
    "to the manager 0x239be0 (0x239c22), which hands it to 0x239900 (0x239ce5); after play 0x239900 calls "
    "0x22f4e0(g, hold) (0x23994f), which sets g+0x255. The state-1 window check skips expiry (state 3, state 2 or "
    "stop) while g+0x255 != 0 (0x22d2b5), so a held gimmick runs past its window until a stop clears the flag "
    "(0x22ee5e). Of the call sites of 0x239900 only the op 2xx manager (0x239cf1) can pass 1 (Q1b). listener+0x1c is "
    "set to 1 by 0xbbc20 in Live state 1 (0xba9d3) and on the pre-roll state 4 -> 5 (0xbaa99), and cleared, with the "
    "latch byte +0x1d, only by the re-arm 0xbbc30 that the play-start message 13 runs (0xbad30, jump table 0x5e8fd8) "
    "before the first per-frame BTL update (0x991b0 runs only inside 0x90870, Live state 13; Q1a, Q1c). So every op "
    "2xx dispatched during play gets hold 0, and hold 1 reaches only op 2xx fired before play starts: the scene "
    "frame-0 starts, which fire once in the pre-roll (F7), and on the 24 lead-in songs the play-start seek "
    "0x906e0 -> 0x99120, which in normal mode seeks to frame 0 because every chart ch1 lead exceeds the lead-in "
    "offset (Q1d correction; frame-0 op 2xx of those songs only on 1320 and 1330). The re-arm 0xbbc30 then stops "
    "(stop(g, 0), which clears g+0x255) and replays every type whose stored S - now > 0 with play(g, (S - now) x 1000 "
    "+ 34000 us, hold 0), S = effMs for a frame-0 start (F9), so a frame-0 window ends at BTL ms effMs + 34, the "
    "frame-0 window of this module, and no gimmick stays held in normal mode. values.holdFlag is HOLD_FLAG (0) on "
    "every activation, and every window, expiry, fade and sub-animation value uses it. Not modelled: mode 3 (a +30 s "
    "seek with no retail producer found, r20), and a frame-0 short cue (effMs 0 stores S = 0, which the re-arm's "
    "S > 0 test skips): none of the 56 op 2xx songs has one (every frame-0 op 2xx lasts at least 15 frames, above "
    "the songs' short-cue thresholds of at most 12 frames, data census 2026-12-11; r18 F10 verifier). r20 could not "
    "reproduce the pre-roll length or the frame-0 hold and re-arm sequence (unverified there)")
MANAGER_RULE = (
    "manager 0x239be0 (r11 C5; r13 clock_fade K5 as corrected by its verifier): for every record whose type "
    "(obj+0xe4 = record +0x0c) equals the op's type it calls stop 0x22ea00(g, 1) (0x239c88). Only if the gimmick "
    "is running (state g+0x18 != 0; with state 0 stop returns at once, 0x22ea1f je 0x22ee66) does stop end it and "
    "restore the record copy (+0x68.. -> +0xd8..), speed +0x228 1.0, fade-in +0x22c 0, fade-out +0x230 8.0, "
    "+0x224 -1, +0x160 and +0x167 0 (0x22eddb..0x22ee4c) and clear the hold +0x255; it does not restore the blink "
    "mode +0x21c or the fade fields. A record that is not running is either unplayed (the loader 0x22c130 state: "
    "the record copy, speed 1.0, fade-in 0, fade-out 8.0, mode 0, but +0x224 0, not -1) or was stopped by an expiry, "
    "which always calls stop(g, 1) while it runs (0x22d35b, 0x22d48f, 0x22d5fa) and so left the restored state. "
    "apply_unit_command therefore starts every member from those defaults; the +0x224 difference reaches no value "
    "here, because only op 210 addresses the typed kind-2 records of st101-st112 (types 17..24) and it always writes "
    "+0x224, and op 212 always writes the mode and +0x224. The op's apply functor then selects or rejects the record "
    "and writes its fields; a selected record restarts (0x239900 -> play 0x22de20) with the window and the hold flag "
    "(HOLD_RULE) and gets the post functor. A running activation of every record of the type is therefore cut at "
    "the onset (values.endRule 'stopped_by_restart' / 'stopped_by_deselect'); only selected records get a new "
    "activation. The re-arm 0xbbc30 (HOLD_RULE) stops with stop(g, 0), which keeps the fields; it is not modelled")
STAGE_GROUP_RULE = (
    "stage group (r13 colorflag C1, C2; stagepick S5, S10, S11): the colour flag [[g+0x20]+0x108] is the loaded "
    "stage's s_stage_datas row +0x28, copied to stage+0xe0 by SetStage 0x237750 and not written afterwards in the "
    "stage/gimmick code. Rows: st001-st009 and st011-st019 0, st101-st112 1, st301-st312 2 (st3xx load the st1xx "
    "PACs). Only st101-st112 carry op 2xx types, and Aqours and Saint Snow songs are offered st101-st112 (default "
    "st102, S3)")
COLOUR_RULE = (
    "colour setters 0x22f470 / ray 0x22f510 (r11 C10; r13 colorflag C3): a record with lock byte +0x6a == 1 ignores "
    "the write (values.colourLocked; its rays stay at the 0 that stop 0x22ea00 restores); code 1 (controller member) "
    "is kept; otherwise codes 11..limit are kept and anything else becomes 0 (white), limit = 19 + 2 * (stage group "
    "!= 0). stage_group sets the limit (STAGE_GROUP_RULE); without it colour_clamp (the int 19 or 21) picks it, and "
    "with neither codes 20/21 stay unresolved (typed outcome 'colour_clamp_unproven', colourCode None)")
PALETTE_RULE = (
    "palette index (r13 colorflag C4, C5, C8; start 0x22defc..0x22e124, update 0x22cd0f..0x22cdf5, rays "
    "0x22d98d..0x22d9ed, particle 0x22f648..0x22f806): code 1 (or the follow-controller override g+0x150 > 0, which "
    "no op 2xx sets, C11) takes the controller member's chara id ('controller'); with stage group 1/2 codes 11..19 "
    "keep their value and 20 -> 21 (Sarah), 21 -> 22 (Leah); with group 0 codes 11..19 -> 1..9; anything else -> 0, "
    "the white entry of every palette. The index is the SIFAC chara id of the name table 0xc001f0 (C5). With "
    "stage_group, values.paletteIndex (and rayPaletteIndices for op 210) carry it "
    "(sifac_stage_emission._palette_index is the same mapping)")
EXPIRY_RULE = (
    "expiry 0x22d29b (r11 C9): at window end, if the hold flag g+0x255 is 0 (0x22d2b5; HOLD_RULE: 0 for every "
    "command dispatched during play), a kind-3 gimmick fades out over fadeOutFrames (state 3); a gimmick "
    "with a main take (clip, kind != 2) that does not loop (loop mode 0) or has loop mode 2 fades out in state 2; "
    "any other gimmick stops at once. The lane ends at the window like compile_cues' default; values.expiry names "
    "the case. Whether the clip resolves to a take is approximated by 'has a clip'")
SPEED_RULE = (
    "gimmick speed g+0x228 (op 201 0xbc6cc, op 210 0xbc89e, op 212 0xbcaf1; every other op leaves the 1.0 that the "
    "reset restores) is carried as values.gimmickSpeed. rate='unit' (default, the previous output): a take "
    "activation's clipIn is sum(previous duration x previous gimmickSpeed), take seconds at engine factor 1. "
    "rate='engine_double' applies sifac_stage_program.ENGINE_RATE_RULE (research r13 clock_fade K4: every attached "
    "main or sub clip advances 2 x g+0x228 x dt per stage update, 120 x speed clip frames per real second, also "
    "across dropped frames because dt is measured): a take activation gains values.speed = 2 x gimmickSpeed (take "
    "seconds per soundtrack second) and its clipIn is 2 x sum(previous duration x previous gimmickSpeed); kind-4 "
    "records whose clip resolves get take activations like kind 1, as in compile_cues. A laser activation's clipIn "
    "is the accumulated wall time in both rules (the LSB fixture time, not a motion clip). take_advance='engine' "
    "(needs rate='engine_double' and first_update='dispatch_frame') applies "
    "sifac_stage_engine_rules.ENGINE_TAKE_ADVANCE_RULE (TAKE_ADVANCE_RULE)")
TAKE_ADVANCE_RULE = (
    "take advance of op 2xx-started takes (take_advance='engine'; the shared ENGINE_TAKE_ADVANCE_RULE, the same "
    "constant and helper as the op 299 compiler): the manager restarts a selected record through 0x239900 -> play "
    "0x22de20 like op 299 does, so its takes get the same dispatch-frame advance. A take activation's clipIn is the "
    "carried phase (0 for loop mode 0) plus engine_take_advance(gimmickSpeed) take seconds (2 x gimmickSpeed frames "
    "at 60 fps, the ENGINE_RATE_RULE frame rate of every stage take); a kind-3 ANSK-only take ('run_then_fade') "
    "gains it at its own take frame rate, while the carry into the next activation stays the frozen time without "
    "it; a sub-animation take gains engine_take_advance(gimmickSpeed) as subAnimationClipIn. A kind-3 ANMT take "
    "('fade': its time is the fade value) and a laser activation (LSB fixture time) gain nothing. The values "
    "carry takeAdvanceFrames (2 x gimmickSpeed) where the advance applies. Re-activation (r20 A5 as corrected by "
    "its verifier, which reproduced the manager path 0x239c88 -> 0x239cf1): a loop-mode 1/3 take resumes from the "
    "time it froze at. A command cut by the next one of its type froze after its whole updates, which is the wall "
    "time the carry already uses; an uncut window froze at its expiry update, which does not advance (verified for "
    "kinds 1 and 2; kind 4 is assumed alike), so take_advance='engine' carries ceil(W x 60) - 1 updates x 2 x "
    "gimmickSpeed for it (W = windowMilliseconds, from the dispatch moment; ideal dt, so a W x 60 within one "
    "16666/16667 us step of a whole number can differ by one update) instead of the window's wall time. Loop mode "
    "2, which r20 corrected (it runs on at 2x to the clip end), stays lane only (loop_mode_2_take_lane_only). A "
    "frame-0 window counts from the audio-start re-arm (HOLD_RULE). The pre-roll run before it and the re-arm's "
    "restart (r18 F7/F9; not reproduced in r20, pre-roll length unknown) are not modelled: a frame-0 take runs "
    "from lane time 0 with the lead, as the lane onset rule has it, and its uncut carry is the lane's lead-in "
    "(audio_lead) plus the window's updates")
KIND3_RULE = (
    "kind-3 fade value and clip time (kind3='fade_driven', with rate='engine_double'; research r13 clock_fade K5 "
    "(fade step), K6 (as corrected by its verifier), K7, K8, K9, K10; eboot play 0x22df79..0x22e26e, state 1 "
    "0x22cf80..0x22d2cb, state 3 0x22d4a0..0x22d605). Fade lengths come only from op 212 (0xbca60): fadeIn = "
    "max(0, i8 p[0x10]) (0x22f400), fadeOut = i8 p[0x11] if >= 0 else 8.0 (0x22f420); every other op keeps fadeIn 0 "
    "and fadeOut 8 that stop(g,1) restores. Play sets value = from = to = 0 and length 0; with blink mode 0 it sets "
    "to = 1 and length = fadeIn (value 1 at once when fadeIn is 0). Each state-1 update, at dt = 1 60 Hz frame: "
    "(1) fade step e = min(e + 1, L), value = from + (to - from) x e / L (linear: every start path sets curve 0, "
    "0x23ae0); (2) blink clock += 1 and, for period n > 0, mode 1 is on when int(clk) mod 2n < n, mode 2 is that "
    "XOR (subA & 1), mode 3 is on when n x subA <= int(clk), any other mode is on; on the first update, or when the "
    "state changes, an on edge restarts the fade from the current value to 1 over fadeIn and an off edge from the "
    "old 'to' to 0 over fadeOut (length 0: the target at once); with n <= 0 only the first update applies the "
    "initial state (on for mode 0, off otherwise); (3) window expiry (window us minus dt us per update reaches <= "
    "0): state 3 with from = old 'to', to = 0, length fadeOut (0: value 0 at once). State 3 steps the fade and stops "
    "the gimmick once e >= L. values.fadeValueKeys are [soundtrack seconds, value] keys on the lane frame grid with "
    "linear interpolation between keys; the light objects get on = value > 0 and intensity obj+0x320 = value (K9; "
    "phase C writes them only when the gimmick has a model g+0x170, which this compiler does not check). Clip time: "
    "a resolved '<clip>04' with ANMT (every op 2xx kind-3 record of st101-st112 whose clip resolves) has t = value "
    "(speed 0; values.clipTimeKeys, take seconds); an ANSK-only clip runs at 2 x gimmickSpeed in state 1 from "
    "clipIn (0 for loop mode 0 and after a completed fade, else the carried time; a re-trigger inside the fade is "
    "refused as in compile_cues) and in state 3 is the fade value followed by the two advances of the update "
    "(0x466190; values.fadeClipIn). Every kind-3 time is anchored at the dispatch moment (DISPATCH_MODEL_RULE): "
    "values.fadeStartFrame is the 60 Hz update count from it to the expiry update (the lane frame when the delay is "
    "0), fadeStart that update's time, fadeStop the stop, fadeStopRange [earliest, latest] over the dispatch delays "
    "0..19 ms in the chosen first_update order. A later command of the record's type cuts the keys "
    "(values.fadeEndRule). The window check "
    "runs only while the hold flag is 0 (HOLD_RULE). The real f32 dt of 16666/16667 us can move an edge by one "
    "update (K8, K13 verifier); the keys use the ideal dt")
SUB_ANIMATION_RULE = (
    "sub-animation (sub_animation='engine'; research r13 clock_fade K14): kind-2/3 records ((kind & ~1) == 2, "
    "0x238575) load '<clip>01'..'<clip>03' into sub slots 1..3 (format '%s%02d' 0x5f9f43). The op 210/212 post "
    "functors (0xbc9e0 / 0xbcbf0) detach slots 1 and 2 and attach slot p[2] when it is non-zero; attach 0x22f0f0 "
    "sets speed g+0x228, loop and t = 0. The slot advances 2 x speed x dt while the gimmick runs and stop detaches "
    "it, so the take '<clip>0N' plays from 0, looping, at values.subAnimationSpeed (2 x gimmickSpeed with "
    "rate='engine_double', gimmickSpeed with rate='unit') until values.subAnimationStop: the window end for kind 2 "
    "(lasers stop at expiry), the end of the fade-out for kind 3, or an earlier command of the record's type. Songs "
    "use slots 1 and 2 only. The sub-clip name is resolved like a main clip (clip_lookup; the engine's sub-clip "
    "lookup itself was not traced)")
ENGINE_NO_OP_RULE = (
    "engine no-ops (research r18 CB4, CB5, confirmed; approved): a sub-animation command whose slot the engine "
    "never filled does nothing (attach 0x22f0f0 returns at 0x22f144 on a null slot); the outcome gains engineNoOp "
    "True and stays in the ledger of the activation, and no substitute clip is ever chosen. sub_animation_no_slot: "
    "a record of kind 1/4/6 loads no sub clips (sub loader gated at 0x238575: (kind & ~1) == 2), e.g. st111/st112 "
    "record 17 (kind 1, '111_spot_jimen_glow', type 29; 15 outcomes per stage, CB5). sub_animation_without_clip: "
    "no clip name, so no '<clip>0N' to load. sub_animation_take_not_available with clip_lookup='engine' when no "
    "motion archive entry contains '<clip>0N' (the engine's strstr lookup finds nothing, CB1), e.g. st108 record 12 "
    "(kind 2, '108_laser_floor_' -> '108_laser_floor_01'/'_02'; the archive holds only '108_laser_floor_A_01'/'_A_02', "
    "which no lookup produces; 168 outcomes, CB4). With clip_lookup='exact' a missing take is not marked: a "
    "substring entry may still play in the engine")
BLINK_TEMPO_RULE = (
    "auto blink period (op 212 p[0xc] < 0; r11, r13 K7, research r18 Q3 confirmed, r20 C7 confirmed and P5 "
    "confirmed): period = trunc(round(K / X)) (0xbcb18..0xbcb64, stored to g+0x224 by 0x22f440), K = 3600, 7200 "
    "(p[9] == 1) or 14400 (p[9] == 2) (0x5e90f0..0x5e9100), round = libc round (PLT 0x5ddf90, NID nlaojL9hDtA), X "
    "= clock(Live+0x2e8)+0x30, which the clock update 0xc3930 writes every frame before the BTL update (0x90910, "
    "then 0x991b0 at 0x90999) as 0x38df30(map, now) = 60.0 / (tempo * 1e-6) of the map entry with start <= now and "
    "(end == 0 or end > now), the first entry when none matches, now clamped to >= 0 (a lead-in clock uses the "
    "entry at 0). The map is the CHART channel 1 score ('score_%04d_%02d' + '_ch1', 0xa8760 -> 0x8f6ef -> "
    "Live+0x1d40 -> 0xc38c0), never the scene score ('score_scene_%04d_%02d' cannot match), so X is the BPM of the "
    "chart's tempo section at the dispatch time, not at the first tempo and not at the event frame. The segment "
    "builder 0x38dbf0 takes the tempo rows in FILE order, unsorted (P5 verifier): usPerTick = f32(f32(tempo) / "
    "f32(ppqn)), and each next row's start = cvttss2si(f32(f32(usPerTick x f32(tick - previous tick)) + "
    "f32(previous start))) microseconds (chart_tempo_segments). Input: chart_tempo_map ({'ppqn', 'rows': [(tick, "
    "us per quarter), ...] in file order}, read_chart_tempo_map), with now = startMs + dispatch_delay_ms on the BTL "
    "clock (DISPATCH_MODEL_RULE; lateness 0 by default like every other value). An op 212 with p[0xc] < 0 is "
    "refused without chart_tempo_map; `tempos` (the timing map, maybe a scene score) is never used for it. Vectors: "
    "1390 gives 20/40/79 (its scene map would give 23/45/91), 1920 gives 45/90 before 12.000 s (tick 7680) and "
    "19/38/76 after. values.blinkTempoMicroseconds is the tempo used, blinkTempoMilliseconds the clock time, "
    "blinkTempoSource names the chart (tempo_source, default 'chart_ch1'), and blinkPeriodRange is [min, max] "
    "period over the dispatch delays 0..19 ms (a bound, not a measurement). Tempo-boundary songs (r20 side finding): "
    "1290 (4 events at frame 972 = 16200 ms, 16.2 ms before its boundary at 16216.2 ms; they are K7200 events, so 97 "
    "at lateness 0..16 ms and 40 from 17 ms, where a K3600 event would give 49/20), 1380 (5 events at exactly 12000 "
    "ms, which take the new tempo at every lateness), 1430, 1470 and 1530 have auto-period events near a tempo "
    "boundary, where the real lateness 0..19 ms can move the period across it; they are modelled at the chosen "
    "lateness like the rest. In this model only 1290's 4 events change period within 0..19 ms (on both branch "
    "tracks; data census 2026-12-11): the 1430, 1470 and 1530 events lie 7..49 ms from a boundary without a "
    "change, and a clock snap (unbounded lateness, DISPATCH_MODEL_RULE) is not modelled. Not traced: the unit of "
    "the map entries' start/end fields (this module compares now x 1000 with the start microseconds; a millisecond "
    "field would differ only for now within 1 ms of a boundary), "
    "and the tick-0 = clock-0 alignment (r20 C7 verifier, medium); the chart's first row must be at tick 0 (every "
    "song's is), and rows that go back in tick are refused because the conversion of a negative tick step is not "
    "traced (no op2xx song has one; equal ticks, as in 1470 and 1510, keep file order and the last row of the tick "
    "wins). "
    "The second field of the score name selects the played chart (difficulty); the chart ch1 maps of 1310, 1460 "
    "and 1940 differ between difficulties, so their periods depend on the chart the caller passed: "
    "tempo_maps_agree=False adds the typed outcome 'blink_period_tempo_map_disagrees'")
LEDGER_RULE = (
    "Commands that produce no activation are the events of a final lane with kind 'ledger' (sourceFormat "
    "'sifac-stage-unit-ledger', duration 0, values.outcome typed, values.payloadSize the payload bytes). It is not "
    "a stage lane: a consumer that merges these lanes with compile_cues lanes keeps stage_lanes(lanes)")
OUTCOME_TYPES = {
    # activation values.outcomes
    "kind3_clip_time_fade_driven": "kind-3 clip time follows the fade value g+0x238; kind3='none' does not model it",
    "colour_clamp_unproven": "colour code 20/21 with neither stage_group nor colour_clamp (COLOUR_RULE); None",
    "sub_animation_unresolved": "op 210/212 sub-animation slot p[2]; sub_animation='unresolved' does not model it",
    "sub_animation_without_clip": "a sub-animation slot on a record without a clip name (no '<clip>0N' to load)",
    "sub_animation_no_slot": "a sub-animation slot on a record of a kind other than 2/3, which loads no sub clips",
    "sub_animation_take_not_available": "the sub-animation take '<clip>0N' does not resolve to one of take_names",
    "blink_period_tempo_map_disagrees": "an auto blink period of a song whose chart ch1 tempo maps differ by chart",
    "laser_interval_override_unproven": "op 210 p[0xc] >= 0 overrides laser preset row +0x18 (meaning unproven)",
    "laser_preset_stale": "the laser preset index is -1 or outside the stage table; 0x22e550 reuses a stale row",
    "laser_without_attachment": "a kind-2 record without an attachment name",
    "efx_override_without_spawn": "an efx override on a record of kind other than 4/6 never reaches 0x6eff0 (C11)",
    "loop_mode_2_take_lane_only": "a loop-mode 2 take gets no take values (compile_cues 'lane' rule)",
    "take_not_available": "the record's clip does not resolve to one of take_names",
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
    "kind-3 clip time is driven by the fade value g+0x238 (KIND3_RULE); with kind3='none' the activation carries the "
    "window, fades and blink fields only")


# --- copied helper ----------------------------------------------------------------------------------------------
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
# --- end of copied helper ---------------------------------------------------------------------------------------


def short_cue_threshold(tempos):
    """The op 2xx short-cue threshold in 60 Hz frames (``WINDOW_RULE``): ``sifac_stage_program.short_cue_threshold``
    (one 16th note at the first tempo), refused when a tempo change lies inside that first 16th note, where the
    first-tempo form would no longer equal the eboot's absolute-tick value."""
    first = tempos[0][1]
    if len(tempos) > 1 and tempos[1][0] < first / 4:
        raise ValueError("The SIFAC song changes tempo inside its first 16th note, which the unit command window rule "
                         "does not model.")
    return sifac_stage_program.short_cue_threshold(tempos)


def stage_group(stage):
    """The s_stage_datas group of a SIFAC stage id or 'stNNN' name (``STAGE_GROUP_RULE``)."""
    if isinstance(stage, str):
        if len(stage) != 5 or stage[:2].casefold() != "st" or not stage[2:].isdigit():
            raise ValueError("Choose a SIFAC stage id.")
        stage = int(stage[2:])
    if type(stage) is int:
        if 1 <= stage <= 19 and stage != 10:
            return 0
        if 101 <= stage <= 112:
            return 1
        if 301 <= stage <= 312:
            return 2
    raise ValueError("Choose a SIFAC stage id.")


def stage_lanes(lanes):
    """The stage lanes of ``compile_unit_cues`` output without the ledger lane (``LEDGER_RULE``)."""
    return [lane for lane in lanes if lane["kind"] != "ledger"]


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


def window_milliseconds(start_ms, effective_ms, now_ms):
    """Handler 0xbc3e4..0xbc40b (``WINDOW_RULE``): (window ms from now without the 34 ms pad, absolute end ms)."""
    window = effective_ms if start_ms >= now_ms else max(1, start_ms + effective_ms - now_ms)
    return window, now_ms + window + WINDOW_PAD_MILLISECONDS


def decode_unit_command(opcode, payload):
    """Decode one op 201-212 payload as the eboot handler 0xbc2e0 and its functors read it.

    Returns a dict with ``type`` (None when the handler exits for an out-of-range field, or for the listener no-ops
    209/211, which also carry their ``payloadSize``) and the op's fields. A payload whose size is not the op's fixed
    size is refused.
    """
    if opcode not in UNIT_OPCODES:
        raise ValueError("Not a SIFAC unit stage command (op 201-212).")
    if opcode in NO_OP_OPCODES:
        return {"opcode": opcode, "type": None, "noOp": True, "payloadSize": len(bytes(payload))}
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
    """The colour setter 0x22f470 (``COLOUR_RULE``): returns (code written or None when locked, outcome or None).
    ``clamp`` is the setter limit 19 or 21, or None when it is not known."""
    if locked:
        return None, None
    if code == 1 or 11 <= code <= 19:
        return code, None
    if code in (20, 21):
        if clamp is None:
            return None, {"type": "colour_clamp_unproven", "code": code, "narrow": 0, "wide": code}
        return (code if clamp == 21 else 0), None
    return 0, None


def colour_clamp_of(group):
    """The setter limit of a stage group (``COLOUR_RULE``): 21 for group 1/2, 19 for group 0."""
    return 19 + 2 * (group != 0)


def palette_index(code, group):
    """The palette index of a stored colour code on a stage group (``PALETTE_RULE``); 'controller' for code 1."""
    if type(group) is not int or group not in STAGE_GROUPS:
        raise ValueError("Choose a SIFAC stage group (0, 1 or 2).")
    if code is None:
        return None
    if code == 1:
        return "controller"
    return _palette_index(code, group)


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


def read_chart_tempo_map(data):
    """The ``chart_tempo_map`` of a decoded chart channel 1 score ('score_<song>_<chart>_<name>_ch1.scd', not the
    scene score): ``{"ppqn", "rows"}`` with the tempo rows (kind 2) as (tick, us per quarter) in FILE order
    (``BLINK_TEMPO_RULE``; 0x38dbf0 does not sort them)."""
    header, record = sifac_stage_program._SCORE_HEADER, sifac_stage_program._SCORE_RECORD
    if not 64 <= len(data) <= sifac_stage_program._SCORE_LIMIT or bytes(data[:4]) != b"Scor":
        raise ValueError("Choose the SIFAC song's original chart channel 1 score.")
    _, length, count, tempo, division, _, _, channel = header.unpack_from(data)
    end = 64 + count * record.size
    if length != len(data) or end > length or channel != 1 or not tempo or not division:
        raise ValueError("Invalid SIFAC chart channel 1 score timing.")
    rows = [(tick, value) for _, kind, tick, value, *_ in record.iter_unpack(memoryview(data)[64:end]) if kind == 2]
    chart_tempo_segments({"ppqn": division, "rows": rows})  # refuses an unusable map at once
    return {"ppqn": division, "rows": rows}


def chart_tempo_segments(chart_tempo_map):
    """The clock map entries (start us, end us, us per quarter) of a ``chart_tempo_map`` as 0x38dbf0 builds them
    (``BLINK_TEMPO_RULE``): rows in file order, usPerTick = f32(f32(tempo) / f32(ppqn)), each next start =
    cvttss2si(f32(f32(usPerTick x f32(tick delta)) + f32(start))); an entry's end is the next entry's start and the
    last one's is 0 (open)."""
    if not isinstance(chart_tempo_map, dict) or "ppqn" not in chart_tempo_map or "rows" not in chart_tempo_map:
        raise ValueError("The chart tempo map needs the score's ppqn and its tempo rows in file order.")
    ppqn, rows = chart_tempo_map["ppqn"], chart_tempo_map["rows"]
    if type(ppqn) is not int or not 0 < ppqn <= 0xFFFFFFFF or not isinstance(rows, (list, tuple)):
        raise ValueError("The chart tempo map needs the score's ppqn and its tempo rows in file order.")
    if not 0 < len(rows) <= _MAX_TEMPO_ROWS or any(
            not isinstance(row, (list, tuple)) or len(row) != 2 or type(row[0]) is not int or type(row[1]) is not int
            or not 0 <= row[0] <= 0xFFFFFFFF or not 0 < row[1] <= 60_000_000 for row in rows):
        raise ValueError("Invalid SIFAC chart tempo rows: (tick, us per quarter) pairs in file order.")
    if rows[0][0] != 0:
        raise ValueError("The SIFAC chart tempo map does not start at tick 0, which the auto blink rule does not "
                         "model.")
    if any(next_row[0] < row[0] for row, next_row in zip(rows, rows[1:])):
        raise ValueError("The SIFAC chart tempo rows go back in tick; 0x38dbf0 keeps file order, but its handling "
                         "of a negative tick step is not traced, so this map is refused.")
    starts = [0]
    for (tick, tempo), (next_tick, _) in zip(rows, rows[1:]):
        per_tick = _f32(_f32(float(tempo)) / _f32(float(ppqn)))
        start = _f32(_f32(per_tick * _f32(float(next_tick - tick))) + _f32(float(starts[-1])))
        if not -2 ** 31 < start < 2 ** 31:
            raise ValueError("The SIFAC chart tempo map exceeds the song clock range.")
        starts.append(int(start))  # cvttss2si truncates toward zero
    return [(start, starts[index + 1] if index + 1 < len(rows) else 0, tempo)
            for index, (start, (_, tempo)) in enumerate(zip(starts, rows))]


def chart_tempo_at(segments, now_ms):
    """The tempo (us per quarter) of the clock map entry at song clock ``now_ms`` (0x38df30, ``BLINK_TEMPO_RULE``):
    now clamped to >= 0, the first entry with start <= now and (end == 0 or end > now), else the first entry."""
    now = max(now_ms, 0) * 1000
    for start, end, tempo in segments:
        if start <= now and (end == 0 or end > now):
            return tempo
    return segments[0][2]


def blink_period(command, tempo):
    """op 212 period (0xbcb18..0xbcb64, ``BLINK_TEMPO_RULE``): p[0xc] when >= 0, else round(K / X) with K = 3600,
    7200 (p[9] == 1) or 14400 (p[9] == 2) and X = 60 / (us per quarter * 1e-6), the BPM of the chart channel 1
    map entry at dispatch (``chart_tempo_at``; 0x38df30); round is C round(). An auto period without the chart
    tempo (``tempo`` None) is refused."""
    if command["period"] >= 0:
        return command["period"], "explicit"
    if tempo is None:
        raise ValueError("An op 212 auto blink period needs the chart channel 1 tempo map (chart_tempo_map); the "
                         "scene tempo map and the timing tempos are not used for it.")
    constant = BLINK_CONSTANTS.get(command["beatSelect"], 3600.0)
    value = constant / (60.0 / (tempo * 1e-6))
    return int(math.floor(value + 0.5)), "bpm"


def blink_on(mode, period, sub_a, clock):
    """Kind-3 blink state for an integer blink clock (0x22d0be..0x22d1b8, r13 K8). At the ideal dt the clock is
    u + 1 at state-1 update u (the clock gains dt before the test)."""
    if period <= 0:
        return mode == 0
    phase = clock % (2 * period) < period
    if mode == 1:
        return phase
    if mode == 2:
        return phase ^ bool(sub_a & 1)
    if mode == 3:
        return period * sub_a <= clock
    return True


def kind3_fade_timeline(window_us, *, fade_in, fade_out, blink_mode, period, sub_a):
    """The kind-3 fade value g+0x238 of one activation (``KIND3_RULE``) at the ideal dt of one 60 Hz frame.

    Returns ``(play, keys, expiry, stop)``: ``play`` is the value play 0x22df79 sets, ``keys`` are (update, value)
    pairs (update 0 = the first state-1 update) with linear interpolation between them, ``expiry`` the update that
    enters state 3 and ``stop`` the update whose state-3 handler stops the gimmick. Values are exact Fractions.
    """
    fade_in, fade_out = Fraction(fade_in), Fraction(fade_out)
    if fade_in < 0 or fade_out < 0 or fade_in.denominator != 1 or fade_out.denominator != 1:
        raise ValueError("The kind-3 fade lengths are whole 60 Hz frames >= 0.")
    if type(window_us) is not int or window_us <= 0:
        raise ValueError("The kind-3 fade needs a positive window.")
    expiry, stop = _kind3_updates(window_us, fade_out)
    # segments: (start update, from, to, length, value at the start update)
    if blink_mode == 0:
        play = Fraction(1) if fade_in == 0 else Fraction(0)
        segments = [(-1, Fraction(0), Fraction(1), fade_in, play)]
    else:
        play = Fraction(0)
        segments = [(-1, Fraction(0), Fraction(0), Fraction(0), play)]

    def value_at(segment, update):
        start, low, high, length, first = segment
        if update == start:
            return first
        if length == 0:
            return high
        return low + (high - low) * min(Fraction(update - start), length) / length

    def restart(update, on, *, expire=False):
        segment = segments[-1]
        current = value_at(segment, update)
        if expire or not on:
            low, high, length = segment[2], Fraction(0), fade_out
        else:
            low, high, length = current, Fraction(1), fade_in
        segments.append((update, low, high, length, high if length == 0 else current))

    if period <= 0:
        restart(0, blink_mode == 0)
    else:
        state = None
        candidates = {0}
        if blink_mode in (1, 2):
            candidates.update(range(period - 1, expiry + 1, period))
        elif blink_mode == 3:
            candidates.add(max(0, period * sub_a - 1))
        for update in sorted(candidate for candidate in candidates if candidate <= expiry):
            on = blink_on(blink_mode, period, sub_a, update + 1)
            if on != state:
                restart(update, on)
                state = on
    restart(expiry, False, expire=True)
    points = {0, stop}
    for index, (start, _, _, length, _) in enumerate(segments):
        end = segments[index + 1][0] - 1 if index + 1 < len(segments) else stop
        for update in (start, start + 1, start + int(length), end):
            if 0 <= update <= stop and update <= max(end, start):
                points.add(update)

    starts = [row[0] for row in segments]

    def value(update):
        return value_at(segments[bisect_right(starts, update) - 1], update)

    keys = [(update, value(update)) for update in sorted(points)]
    return play, _collinear_free(keys), expiry, stop


def _kind3_updates(window_us, fade_out):
    """(expiry update, stop update) of a kind-3 activation (``KIND3_RULE``): the window us minus one ideal dt per
    update reaches <= 0 at update ceil(window * 60 / 1e6) - 1 (r13 K11); the state-3 handler stops the gimmick
    fadeOut updates later (the next update when fadeOut is 0)."""
    expiry = engine_expiry_update(Fraction(window_us) / 1000)  # sifac_stage_engine_rules.ENGINE_EXPIRY_RULE
    return expiry, expiry + (int(fade_out) if fade_out else 1)


def _collinear_free(keys):
    """Drop the keys that lie on the straight line through their neighbours (exact Fractions)."""
    result = []
    for key in keys:
        while len(result) >= 2:
            (x0, y0), (x1, y1) = result[-2], result[-1]
            if (y1 - y0) * (key[0] - x0) == (key[1] - y0) * (x1 - x0):
                result.pop()
            else:
                break
        result.append(key)
    return result


def _trim_keys(keys, frame):
    """The keys before lane frame ``frame`` (exclusive), with an interpolated key at frame - 1."""
    kept = [key for key in keys if key[0] < frame]
    if not kept or frame - 1 <= kept[-1][0]:
        return kept
    after = next(key for key in keys if key[0] >= frame)
    (x0, y0), (x1, y1) = kept[-1], after
    return kept + [(frame - 1, y0 + (y1 - y0) * Fraction(frame - 1 - x0, x1 - x0))]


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
        if locked:
            writes["colourLocked"] = True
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


def _check_options(*, track, latch_frame, colour_clamp, laser_presets, stage_group, dispatch_delay_ms, first_update,
                   rate, clip_lookup, kind3, sub_animation, tempo_source, tempo_maps_agree, anmt_takes, take_fps,
                   take_end_frames, take_advance):
    if track not in TRACKS:
        raise ValueError("Choose a supported SIFAC success-latch branch.")
    if colour_clamp is not None and (type(colour_clamp) is not int or colour_clamp not in COLOUR_CLAMPS):
        raise ValueError("Choose a supported SIFAC colour clamp (the int 19 or 21).")
    if stage_group is not None and (type(stage_group) is not int or stage_group not in STAGE_GROUPS):
        raise ValueError("Choose a SIFAC stage group (0, 1 or 2).")
    if None not in (stage_group, colour_clamp) and colour_clamp != colour_clamp_of(stage_group):
        raise ValueError("The colour clamp contradicts the stage group's setter limit.")
    if latch_frame is not None and (track != "success_latch_on" or type(latch_frame) is not int or latch_frame < 0):
        raise ValueError("A latch frame needs the success-latch-on branch and a frame >= 0.")
    if laser_presets is not None and (type(laser_presets) is not int or laser_presets < 0):
        raise ValueError("Choose a valid SIFAC laser preset count.")
    low, high = DISPATCH_DELAY_MILLISECONDS
    if type(dispatch_delay_ms) is not int or not low <= dispatch_delay_ms <= high:
        raise ValueError("Choose a dispatch delay of 0..19 ms (the dispatch lateness is never negative).")
    if first_update not in FIRST_UPDATES:
        raise ValueError("Choose a supported SIFAC first-update order.")
    if rate not in RATE_RULES:
        raise ValueError("Choose a supported SIFAC gimmick take rate rule.")
    if clip_lookup not in CLIP_LOOKUP_RULES:
        raise ValueError("Choose a supported SIFAC gimmick clip lookup rule.")
    if kind3 not in KIND3_RULES:
        raise ValueError("Choose a supported SIFAC kind-3 clip rule.")
    if sub_animation not in SUB_ANIMATION_RULES:
        raise ValueError("Choose a supported SIFAC sub-animation rule.")
    if tempo_source is not None and type(tempo_source) is not str:
        raise ValueError("Name the tempo source with a string.")
    if tempo_maps_agree is not None and type(tempo_maps_agree) is not bool:
        raise ValueError("Say whether the song's chart channel 1 tempo maps agree with True, False or None.")
    if kind3 != "none" and (rate != "engine_double" or anmt_takes is None or not isinstance(take_fps, dict)
                            or not isinstance(take_end_frames, dict)):
        raise ValueError("The kind-3 fade-driven clips need the engine take rate, the ANMT takes and the take frame "
                         "rates.")
    if take_advance not in TAKE_ADVANCE_RULES:
        raise ValueError("Choose a supported SIFAC take advance rule.")
    if take_advance != "none" and (rate != "engine_double" or first_update != "dispatch_frame"):
        raise ValueError("The engine take advance needs the engine take rate and the dispatch-frame first update.")


def _fps_of(take_fps, take):
    fps = take_fps.get(take)
    if type(fps) not in (int, float) or not math.isfinite(fps) or not 0 < fps <= 1000:
        raise ValueError("The kind-3 fade-driven clips need the frame rate of every stage take.")
    return Fraction(fps)


def _end_of(take_end_frames, take):
    end = take_end_frames.get(take)
    if type(end) not in (int, float) or not math.isfinite(end) or not 0 <= end <= 3600 * 1000:
        raise ValueError("The kind-3 fade-driven clips need the end frame of every stage take.")
    return Fraction(end)


def _key_value(keys, frame):
    """The value of piecewise-linear (frame, value) keys at an integer frame inside them."""
    index = bisect_right([key[0] for key in keys], frame) - 1
    x0, y0 = keys[index]
    if x0 == frame or index + 1 == len(keys):
        return y0
    x1, y1 = keys[index + 1]
    return y0 + (y1 - y0) * Fraction(frame - x0, x1 - x0)


def _kind3_life(values, writes, cue, take, mode, ordinal, nominal, delay, window_ms, windows, *, first_update, kind3,
                anmt, take_fps, take_end_frames, runs, advance):
    """The kind-3 timing of one activation (``KIND3_RULE``): writes the fade values unless kind3 is 'none' and
    returns the life record (stop time, update keys) that a later command of the record's type may cut.

    ``nominal`` is the BTL time of the command's frame; the updates run at the dispatch moment ``nominal + delay``
    plus whole 60 Hz frames, the moment from which ``window_ms`` is measured (``DISPATCH_MODEL_RULE``). ``windows``
    maps every dispatch delay of the bound to its window, for ``fadeStopRange``. ``advance`` applies
    ``TAKE_ADVANCE_RULE`` to an ANSK-only take.
    """
    shift = 0 if first_update == "dispatch_frame" else 1
    dispatch = nominal + Fraction(delay, 1000)
    # Only op 212 writes the blink mode +0x21c (0x22f460) and, as the period, +0x224 (0x22f440, which op 210 also
    # writes); stop(g,1) never restores the mode (r13 K5 verifier), but the op 212 types 25..32 are reached by no
    # other op (DISPATCH_RULE), so every other op plays a record whose mode is the constructor's 0
    blink_mode, period = writes.get("blinkMode", 0), writes.get("blinkPeriodFrames", -1)
    fade_in, fade_out = writes["fadeInFrames"], writes["fadeOutFrames"]
    timing = {"fade_in": fade_in, "fade_out": fade_out, "blink_mode": blink_mode, "period": period,
              "sub_a": cue["unitFields"]["subA"]}
    play, updates, expiry, stop = kind3_fade_timeline((window_ms + WINDOW_PAD_MILLISECONDS) * 1000, **timing)
    keys = _collinear_free([(0, play)] + [(update + 1, value) for update, value in updates]) if shift else updates
    stop_times = []
    for other_delay, (window, _) in windows.items():  # each delay's updates run from its own dispatch moment
        _, other = _kind3_updates((window + WINDOW_PAD_MILLISECONDS) * 1000, fade_out)
        stop_times.append(nominal + Fraction(other_delay, 1000) + Fraction(other + shift, _FPS))
    life = {"dispatch": dispatch, "stop": dispatch + Fraction(stop + shift, _FPS), "values": values, "kind": 3}
    if kind3 == "none":
        return life
    life["keys"] = keys
    values.update(fadeStartFrame=expiry + shift, fadeStart=float(dispatch + Fraction(expiry + shift, _FPS)),
                  fadeStop=float(life["stop"]), fadeStopRange=[float(min(stop_times)), float(max(stop_times))])
    if take is None:
        if cue["clip"]:
            values["outcomes"].append({"type": "take_not_available", "clip": cue["clip"]})
        return life
    fps = _fps_of(take_fps, take)
    if anmt:
        life["fps"] = fps
        values.update(animationTake=take, repeat=mode != 0, kind3Clip="fade", speed=0.0,
                      clipIn=float(keys[0][1] / fps))
        return life
    end = _end_of(take_end_frames, take)
    speed = Fraction(values["gimmickSpeed"])
    previous = runs.get(ordinal)
    if mode == 0 or previous is None:
        clip_in = Fraction(0)
    elif previous["cut"] is None:  # every same-type command cuts a running record, so this one had finished
        clip_in = Fraction(0)
    elif previous["cut"] < previous["expiry"]:
        clip_in = previous["clipIn"] + (ENGINE_SPEED * previous["speed"] * _FPS
                                          * (previous["cut"] - previous["dispatch"]))  # ANHD frames
    else:
        raise ValueError("A kind-3 stage cue with an ANSK-only clip re-triggers inside its fade-out, which the "
                         "kind-3 clip rule does not model.")
    fade = []
    for update in range(expiry + 1, stop + 1):
        time = _key_value(updates, update)  # ANHD frames: the clip time is the fade value
        if update == stop:
            time = Fraction(0)  # the stop update writes value 0 and freezes the clip (K10 verifier)
        else:
            for _ in range(2):  # the gimmick advance and the model advance of that update (r13 K4)
                time = _controller_advance(time, speed, end, mode != 0)
        fade.append(float(time / fps))
    # the carry keeps the frozen time; the advance of this dispatch frame only moves this activation's start
    runs[ordinal] = {"dispatch": dispatch, "clipIn": clip_in, "speed": speed, "cut": None,
                     "expiry": dispatch + Fraction(expiry + shift, _FPS), "stop": life["stop"]}
    start = clip_in / fps
    if advance and takes_engine_advance(3, anmt=anmt):
        start += engine_take_advance(speed, fps=fps)
        values["takeAdvanceFrames"] = float(engine_take_advance_frames(speed))
    values.update(animationTake=take, repeat=mode != 0, kind3Clip="run_then_fade",
                  speed=float(ENGINE_SPEED * speed), clipIn=float(start), fadeClipIn=fade)
    return life


def _sub_animation(values, writes, cue, kind, resolve, factor, *, advance, engine_entries=None):
    """The ``SUB_ANIMATION_RULE`` values of one op 210/212 activation; True when a sub take plays. ``advance``
    applies ``TAKE_ADVANCE_RULE``: attach 0x22f0f0 sets t = 0 and the dispatch-frame update advances the slot twice
    (research r20 A4). ``engine_entries`` (the motion archive entry names with clip_lookup='engine') marks a sub
    clip that no entry contains as an engine no-op (``ENGINE_NO_OP_RULE``)."""
    slot = writes["subAnimation"]
    if kind not in (2, 3) or slot > 3:
        values["outcomes"].append({"type": "sub_animation_no_slot", "slot": slot, "kind": kind, "engineNoOp": True})
        return False
    if not cue["clip"]:
        values["outcomes"].append({"type": "sub_animation_without_clip", "slot": slot, "engineNoOp": True})
        return False
    name = "%s%02d" % (cue["clip"], slot)
    take = resolve(name, 1)
    if take is None:
        outcome = {"type": "sub_animation_take_not_available", "slot": slot, "clip": name}
        if engine_entries is not None and resolve_engine_clip(name, engine_entries, kind=1) is None:
            outcome["engineNoOp"] = True
        values["outcomes"].append(outcome)
        return False
    values.update(subAnimationTake=take, subAnimationSlot=slot, subAnimationRepeat=True, subAnimationClipIn=0.0,
                  subAnimationSpeed=factor * values["gimmickSpeed"])
    if advance:
        values.update(subAnimationClipIn=float(engine_take_advance(values["gimmickSpeed"])),
                      subAnimationAdvanceFrames=float(engine_take_advance_frames(values["gimmickSpeed"])))
    return True


def _finish_life(life, cut=None):
    """Write the values a cut can shorten: the kind-3 keys and the sub-animation stop."""
    values, dispatch = life["values"], life["dispatch"]
    end = life["stop"] if cut is None else cut[0]
    if "keys" in life:
        keys = life["keys"]
        if cut is not None:
            keys = _trim_keys(keys, int((cut[0] - dispatch) * _FPS))
            values["fadeCut"] = float(cut[0])
        values["fadeEndRule"] = "fade_complete" if cut is None else cut[1]
        values["fadeValueKeys"] = [[float(dispatch + Fraction(frame, _FPS)), float(value)] for frame, value in keys]
        if "fps" in life:
            values["clipTimeKeys"] = [[float(dispatch + Fraction(frame, _FPS)), float(value / life["fps"])]
                                      for frame, value in keys]
    if "subAnimationTake" in values:
        values["subAnimationStop"] = float(end)


def compile_unit_cues(raw, cues, *, audio_lead, tempos, source_id, duration, take_names=(),
                      track="success_latch_off", latch_frame=None, colour_clamp=None, laser_presets=None,
                      stage_group=None, dispatch_delay_ms=0, first_update="dispatch_frame", rate="unit",
                      clip_lookup="exact", motion_entries=None, kind3="none", anmt_takes=None, take_fps=None,
                      take_end_frames=None, sub_animation="unresolved", tempo_source=None, tempo_maps_agree=None,
                      chart_tempo_map=None, take_advance="none"):
    """Return record activations for a linear replay of the unit stage commands op 201-212.

    ``cues`` are ``unit_cues`` rows (``parse_gimmick_data`` rows with ``unitFields``); ``raw`` is the scene_stage
    timeline; ``audio_lead`` and ``tempos`` come from the song's channel 1 score, as for ``compile_cues`` (``tempos``
    sets the short-cue threshold only).

    ``track``: ``"success_latch_off"`` (default) replays track (3,1); ``"success_latch_on"`` replays (3,1) before
    ``latch_frame`` and (3,2) from it (``BRANCH_RULE``). ``laser_presets`` (optional) is the stage's laser preset
    count; an op 210 preset outside it is a typed outcome.

    ``chart_tempo_map`` (``read_chart_tempo_map``: the CHART channel 1 score's ppqn and tempo rows in file order) is
    the map of the op 212 auto blink period (``BLINK_TEMPO_RULE``); an op 212 with an auto period (p[0xc] < 0) is
    refused without it, and neither ``tempos`` nor a scene score stands in for it. ``tempo_source`` names it in
    ``blinkTempoSource`` (default ``"chart_ch1"``); ``tempo_maps_agree=False`` says the song's charts disagree.

    ``first_update`` (default ``"dispatch_frame"``, research r18 F4; ``"next_frame"`` kept as an option, the
    convention of compile_cues' kind-3 fade that r18 found one frame late; it moves only the kind-3 values) and
    ``dispatch_delay_ms`` (0..19, the dispatch lateness of r18 F3, default 0): the dispatch model (``WINDOW_RULE``,
    ``DISPATCH_MODEL_RULE``). The hold flag is 0 (``HOLD_RULE``).

    Options whose defaults keep the previous output:

    - ``stage_group`` (0/1/2, see ``stage_group()``): the setter limit and the palette index (``COLOUR_RULE``,
      ``PALETTE_RULE``); ``colour_clamp`` (the int 19 or 21) sets only the limit and must agree with the group.
    - ``rate`` (``"unit"`` / ``"engine_double"``, ``SPEED_RULE``) and ``clip_lookup`` (``"exact"`` / ``"engine"``
      with ``motion_entries``, as for ``compile_cues``; ``take_names`` are the takes the caller can play).
    - ``kind3="fade_driven"`` (``KIND3_RULE``; needs ``rate="engine_double"``, ``anmt_takes``, ``take_fps`` and
      ``take_end_frames`` as for ``compile_cues``) and ``sub_animation="engine"`` (``SUB_ANIMATION_RULE``).
    - ``take_advance="engine"`` (``TAKE_ADVANCE_RULE``, the shared
      ``sifac_stage_engine_rules.ENGINE_TAKE_ADVANCE_RULE``; needs ``rate="engine_double"`` and
      ``first_update="dispatch_frame"``).

    Lanes have the ``compile_cues`` shape (``{"id", "kind": "stage", "label", "sourceFormat", "events"}``); kind-1
    take activations carry ``animationTake``, ``repeat`` and ``clipIn``, kind-2 laser activations ``laserIndex``
    and ``clipIn``. Every activation's values also carry the op fields (``gimmickSpeed``, ``colourCode``,
    ``fadeInFrames``, ``fadeOutFrames``, op-specific fields), the window (``windowStop``, ``windowStopRange``,
    ``windowMilliseconds``, ``dispatchDelayMilliseconds``, ``shortCue``), ``holdFlag``, ``expiry``, ``endRule`` and
    a list of typed ``outcomes`` for what is not realized. Commands that produce no activation are recorded as
    events of a final ``"kind": "ledger"`` lane (``LEDGER_RULE``; ``stage_lanes`` drops it). Outcome types:
    ``OUTCOME_TYPES``.

    Lane times follow ``compile_cues``: onset = audio_lead + frame / 60 (0 for frame 0); the lane ends at the
    window (absolute on the BTL clock, so a frame-0 window also covers the audio lead), capped at ``duration`` and
    cut by the next command of the record's type (``MANAGER_RULE``). Kind-3 key times are on the BTL clock too, from
    the dispatch moment (the frame time plus ``dispatch_delay_ms``).
    """
    if not 0 < duration <= 3600 or not tempos:
        raise ValueError("Import the SIFAC soundtrack before building its stage cue program.")
    _check_options(track=track, latch_frame=latch_frame, colour_clamp=colour_clamp, laser_presets=laser_presets,
                   stage_group=stage_group, dispatch_delay_ms=dispatch_delay_ms, first_update=first_update,
                   rate=rate, clip_lookup=clip_lookup, kind3=kind3, sub_animation=sub_animation,
                   tempo_source=tempo_source, tempo_maps_agree=tempo_maps_agree, anmt_takes=anmt_takes,
                   take_fps=take_fps, take_end_frames=take_end_frames, take_advance=take_advance)
    segments = chart_tempo_segments(chart_tempo_map) if chart_tempo_map is not None else None
    if stage_group is not None:
        colour_clamp = colour_clamp_of(stage_group)
    if clip_lookup == "engine":
        motion_entries = motion_entry_names(motion_entries)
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
    lives, runs = {}, {}
    take_names = set(take_names)
    anmt_takes = set(anmt_takes or ())
    engine = rate == "engine_double"
    advance = take_advance == "engine"
    factor = ENGINE_SPEED if engine else 1.0
    take_kinds = (1, 4) if engine else (1,)
    delays = range(DISPATCH_DELAY_MILLISECONDS[0], DISPATCH_DELAY_MILLISECONDS[1] + 1)
    source = tempo_source or CHART_TEMPO_SOURCE

    def resolve(name, kind):
        if not name:
            return None
        if clip_lookup == "engine":
            entry = resolve_engine_clip(name, motion_entries, kind=kind)
            take = _take_name(entry) if entry is not None else None
            return take if take in take_names else None
        for candidate in ([name + "04"] if kind == 3 else []) + [name]:
            if candidate in take_names:
                return candidate
        return None

    def record(event, where, command, outcome):
        ledger.append({"id": f"{source_id}:ledger:{event['index']}:{where[0]}.{where[1]}", "label":
                       f"SIFAC {event['opcode']}", "start": (audio_lead / 1000 + event["sourceFrame"] / _FPS
                                                              if event["sourceFrame"] else 0), "duration": 0,
                       "values": {"opcode": event["opcode"], "payload": event["payload"],
                                  "payloadSize": len(event["payload"]) // 2,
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
        nominal = Fraction(audio_lead) / 1000 + Fraction(frame, _FPS)  # the BTL time of the frame, also for frame 0
        dispatch = nominal + Fraction(dispatch_delay_ms, 1000)  # the dispatch moment (DISPATCH_MODEL_RULE)
        source_duration = event["sourceDuration"]
        start_ms = frames_to_milliseconds(frame)
        effective_ms = frames_to_milliseconds(source_duration) if source_duration > threshold else 0
        window_ms, end_ms = window_milliseconds(start_ms, effective_ms, start_ms + dispatch_delay_ms)
        windows = {delay: window_milliseconds(start_ms, effective_ms, start_ms + delay) for delay in delays}
        window_stop = audio_lead / 1000 + end_ms / 1000
        window_range = [audio_lead / 1000 + min(end for _, end in windows.values()) / 1000,
                        audio_lead / 1000 + max(end for _, end in windows.values()) / 1000]
        now_ms = start_ms + dispatch_delay_ms  # the song clock at the dispatch (BLINK_TEMPO_RULE)
        tempo = chart_tempo_at(segments, now_ms) if segments else None
        selected = []
        for ordinal, cue in members:
            chosen, writes, outcomes = apply_unit_command(command, cue, tempo=tempo, colour_clamp=colour_clamp)
            rule = "stopped_by_restart" if chosen else "stopped_by_deselect"
            previous = active.get(ordinal)
            if previous and previous["start"] + previous["duration"] > onset:
                previous["duration"] = onset - previous["start"]
                previous["values"]["endRule"] = rule
            life = lives.pop(ordinal, None)
            if life is not None:
                _finish_life(life, (dispatch, rule) if life["stop"] > dispatch else None)
            run = runs.get(ordinal)
            if run is not None and run["cut"] is None and run["stop"] > dispatch:
                run["cut"] = dispatch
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
                span = previous["duration"]
                if advance and previous["values"]["endRule"] == "window":
                    # TAKE_ADVANCE_RULE (r20 A5): an uncut window freezes the take at its expiry update, which does
                    # not advance, so it ran ceil(W x 60) - 1 updates from its dispatch frame; a frame-0 lane also
                    # ran through the lead-in before the audio-start re-arm
                    updates = _kind3_updates(previous["values"]["windowMilliseconds"] * 1000, 0)[0]
                    span = float(Fraction(updates, _FPS) + (Fraction(audio_lead) / 1000
                                                            if previous["values"]["sourceFrame"] == 0 else 0))
                take_phase[ordinal] = take_phase.get(ordinal, 0) + span * previous["values"]["gimmickSpeed"]
                wall_phase[ordinal] = wall_phase.get(ordinal, 0) + previous["duration"]
            kind = cue["kind"]
            mode = sifac_stage_cues.engine_loop_mode(cue["loopMode"])
            if kind == 3:
                expiry = "fade_out_state3"
            elif cue["clip"] and kind != 2 and mode in (0, 2):
                expiry = "fade_out_state2"
            else:
                expiry = "stop"
            values = {"opcode": event["opcode"], "payload": event["payload"], "sourceFrame": frame,
                      "sourceDuration": source_duration, "unitType": command["type"], "track": list(where),
                      "sourceCueKind": kind, "sourceCueOrder": [event["index"], ordinal], **writes,
                      "windowStop": window_stop, "windowStopRange": window_range,
                      "windowMilliseconds": window_ms + WINDOW_PAD_MILLISECONDS,
                      "dispatchDelayMilliseconds": dispatch_delay_ms, "holdFlag": HOLD_FLAG,
                      "shortCue": source_duration <= threshold, "expiry": expiry, "endRule": "window",
                      "outcomes": list(outcomes)}
            if writes.get("subAnimation") and sub_animation == "unresolved":
                values["outcomes"].append({"type": "sub_animation_unresolved", "slot": writes["subAnimation"]})
            if values.get("blinkPeriodSource") == "bpm":
                periods = [blink_period(command, chart_tempo_at(segments, start_ms + delay))[0] for delay in delays]
                values.update(blinkTempoMicroseconds=tempo, blinkTempoMilliseconds=now_ms, blinkTempoSource=source,
                              blinkPeriodRange=[min(periods), max(periods)])
                if tempo_maps_agree is False:
                    values["outcomes"].append({"type": "blink_period_tempo_map_disagrees", "tempoMicroseconds": tempo,
                                               "tempoSource": source})
            if stage_group is not None:
                values["paletteIndex"] = palette_index(values["colourCode"], stage_group)
                if "rayColourCodes" in values:
                    values["rayPaletteIndices"] = [palette_index(code, stage_group)
                                                   for code in values["rayColourCodes"]]
            take = resolve(cue["clip"], kind) if kind in take_kinds or kind == 3 else None
            if kind in take_kinds and take is not None and mode in (0, 1, 3):
                values.update(animationTake=take, repeat=mode != 0,
                              clipIn=factor * take_phase.get(ordinal, 0) if mode else 0)
                if engine:
                    values["speed"] = factor * values["gimmickSpeed"]
                if advance:  # TAKE_ADVANCE_RULE: on top of the carried phase (frozen at expiry, r20 A5)
                    values["clipIn"] += float(engine_take_advance(values["gimmickSpeed"]))
                    values["takeAdvanceFrames"] = float(engine_take_advance_frames(values["gimmickSpeed"]))
            elif kind in take_kinds and take is not None:
                values["outcomes"].append({"type": "loop_mode_2_take_lane_only"})
            elif kind in take_kinds and cue["clip"]:
                values["outcomes"].append({"type": "take_not_available", "clip": cue["clip"]})
            elif kind == 2 and not cue["attachment"]:
                values["outcomes"].append({"type": "laser_without_attachment"})
            elif kind == 2:
                preset = writes.get("laserPreset", cue["unitFields"]["laserPreset"])
                if preset < 0 or laser_presets is not None and preset >= laser_presets:
                    values["outcomes"].append({"type": "laser_preset_stale", "laserPreset": preset})
                else:
                    values.update(laserIndex=preset, clipIn=wall_phase.get(ordinal, 0))
            elif kind == 3 and kind3 == "none":
                values["outcomes"].append({"type": "kind3_clip_time_fade_driven"})
            sub = bool(writes.get("subAnimation")) and sub_animation == "engine" and _sub_animation(
                values, writes, cue, kind, resolve, factor, advance=advance,
                engine_entries=motion_entries if clip_lookup == "engine" else None)
            life = None
            if kind == 3 and (kind3 != "none" or sub):
                life = _kind3_life(values, writes, cue, take, mode, ordinal, nominal, dispatch_delay_ms, window_ms,
                                   windows, first_update=first_update, kind3=kind3, anmt=take in anmt_takes,
                                   take_fps=take_fps, take_end_frames=take_end_frames, runs=runs, advance=advance)
            elif sub:  # kind 2: a laser stops at its window expiry
                life = {"dispatch": dispatch, "stop": Fraction(audio_lead) / 1000 + Fraction(end_ms, 1000),
                        "values": values}
            if life is not None:
                lives[ordinal] = life
            identity = f"{lane['id']}:{event['index']}"
            if identity in used:
                identity += f":{where[1]}"
            used.add(identity)
            activation = {"id": identity, "label": cue["name"], "start": onset,
                          "duration": min(duration, window_stop) - onset, "stageSourceCue": cue, "values": values}
            lane["events"].append(activation)
            active[ordinal] = activation
    for life in lives.values():
        _finish_life(life)
    if not lanes:
        raise ValueError("The stage source has no gimmick for this song's unit stage commands (op 201-212).")
    result = list(lanes.values())
    if ledger:
        result.append({"id": f"{source_id}:ledger", "kind": "ledger", "label": "SIFAC unit commands not realized",
                       "sourceFormat": "sifac-stage-unit-ledger", "events": ledger})
    return result
