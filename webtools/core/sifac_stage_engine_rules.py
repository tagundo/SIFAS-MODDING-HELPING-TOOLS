"""SIFAC stage engine rules shared by the stage cue compilers.

The op 299 compiler (``sifac_stage_program.compile_cues``) and the op 201-212 unit compiler
(``sifac_stage_unit_program.compile_unit_cues``) start gimmick takes the same way in the engine, so the rule and its
constant live here once and both compilers apply them alike.
"""
from fractions import Fraction
import math


# Clip frames a gimmick take has already advanced when it is first drawn (ENGINE_TAKE_ADVANCE_RULE).
ENGINE_TAKE_ADVANCE_FRAMES = 2
ENGINE_TAKE_ADVANCE_RULE = (
    "event-started take advance (research r18 F5, confirmed by its verifier; research r20 A1-A6, confirmed by "
    "unicorn emulation of play 0x239900 -> 0x22de20 -> 0x22e380 and the stage update 0x237900; approved for the "
    "4-song rebuild on 2026-12-11): a cue is dispatched by the Live task before the Stage task's update in the same "
    "main-loop iteration (r18 F1). Play attaches the take at its start time t0 (0 for loop mode 0, the frozen time "
    "for loop modes 1/3), and that same update advances it twice, once in the gimmick update (0x22ccb0 -> "
    "controller 0x466190) and once through the model's attached-controller list (0x23cb90 -> 0x4649f0), each time by "
    "g+0x228 x dt (dt = the f32 at ctx+4, one 60 Hz frame). The first pose is t0 + 2 x g+0x228 ANHD frames, never "
    "t0, and the take then gains 2 x g+0x228 per frame. A port that starts the take on the dispatch frame time "
    "therefore starts it at t0 + ENGINE_TAKE_ADVANCE_FRAMES x gimmickSpeed frames (engine_take_advance, in take "
    "seconds). It applies to gimmick main takes (loop mode 0: 0 + 2 on every activation; loop modes 1/3: the carried "
    "phase + 2, added on top, never instead of it, r20 A5), to kind-3 takes without ANMT (ANSK-only, speed-driven in "
    "state 1, r20 A6 V7b) and to sub-slot takes '<clip>01/02' (attach 0x22f0f0 sets t = 0, r20 A4). It does not "
    "apply to kind-3 ANMT '<clip>04' takes, whose time is the fade/blink value (speed 0, r20 A6), to laser fixture "
    "time, or to the stage base clip, which runs at 1x (r20 A3). Not proven (r20): that draw uses the pose of the "
    "stage update as it is, the scheduler frame-skip N = 1, and the 60 Hz clock; a full attach list (0x466dd0) "
    "would drop the second advance, but the static peak is 61 of 64 slots (r20 C3). The dispatch lateness L "
    "(0..19 ms, r18 F3) is modelled as 0: a port that starts the take at the nominal frame time leads the engine by "
    "2 x gimmickSpeed x L x 60 / 1000 = 0.12 x L x gimmickSpeed clip frames (about 2 at L = 19 ms and speed 1; r20 "
    "A9 leaves it). A non-looping take shorter than the advance would clamp at its end (0x466190); "
    "engine_take_advance does not clamp")


def engine_take_advance_frames(speed=1.0):
    """The clip frames (ANHD frames) a cue-started gimmick take has already advanced in its dispatch frame
    (``ENGINE_TAKE_ADVANCE_RULE``): ``ENGINE_TAKE_ADVANCE_FRAMES`` x the gimmick speed g+0x228. Exact (a Fraction;
    a float speed is taken at its exact binary value)."""
    if type(speed) not in (int, float, Fraction) or not math.isfinite(speed):
        raise ValueError("The engine take advance needs a finite gimmick speed.")
    return ENGINE_TAKE_ADVANCE_FRAMES * Fraction(speed)


def engine_take_advance(speed=1.0, *, fps=60):
    """The take seconds of ``engine_take_advance_frames`` at the take's ANHD ``fps`` (every stage motion entry of
    the 30 stages is 60 fps, sifac_stage_program.ENGINE_RATE_RULE). Exact (a Fraction)."""
    if type(fps) not in (int, float, Fraction) or not math.isfinite(fps) or not 0 < fps <= 1000:
        raise ValueError("The engine take advance needs a frame rate above 0 and up to 1000.")
    return engine_take_advance_frames(speed) / Fraction(fps)
