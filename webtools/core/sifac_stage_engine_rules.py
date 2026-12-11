"""SIFAC engine rules shared by the scene (``sifac_stage_program.compile_cues``) and unit
(``sifac_stage_unit_program.compile_unit_cues``) stage compilers."""
from fractions import Fraction
from math import isfinite


# Clip frames a gimmick take has already advanced when it is first drawn (research r18 F5, confirmed at runtime by
# the r20 emulation A1-A6 of the eboot code).
ENGINE_TAKE_ADVANCE_FRAMES = 2
ENGINE_TAKE_ADVANCE_RULE = (
    "take advance (research r18 F5; r20 A1-A6, unicorn runs of the eboot code 0x239900 -> 0x22de20 -> 0x22e380, "
    "0x237900, 0x22ccb0, 0x23cb90 -> 0x4649f0, 0x466190): a take started by play has t = 0 and is attached at once; "
    "the stage update of the same frame (F1: BTL dispatch, then stage update, then draw) advances it twice, once in "
    "the gimmick update (0x22ccb0 -> controller vtable +0x10 = 0x466190) and once through the model's attached list "
    "(0x23cb90 -> 0x4649f0), each by g+0x228 x dt (speed, default 1.0; dt one 60 Hz frame), so the first drawn pose "
    "is t = 2 x speed clip frames (2 at speed 1) and t = 0 is never drawn; then t grows by 2 x speed per frame "
    "(ENGINE_RATE_RULE). The advance is ENGINE_TAKE_ADVANCE_FRAMES x speed x dt clip frames on the frame the cue "
    "starts, on top of the carried phase (never in place of it). It applies to the gimmick MAIN clip and to every "
    "active SUB clip (r20 A4: sub slot 1 at t = 2 with the main). Re-activation (r20 A5): loop mode 0 restarts at "
    "0 each fire (first pose 2); loop modes 1/3 resume from the stopped time (first pose stopped + 2; the window "
    "expiry update does not advance, so the stopped time is 2 x speed x (ceil(W / dt) - 1)); loop mode 2 (corrected "
    "in r20) keeps advancing at 2x after the window until the clip end, and a re-fire after that end starts from 0 "
    "(first pose 2), a re-fire before it continues the phase; kind 3 also advances on the window's expiry frame "
    "(state 3) and then shows fade value + 2 (r20 A5 K3). EXCLUDED: kind-3 ANMT clips driven by the fade value "
    "('<clip>04', r20 A6: speed 0, t = the value each frame, no advance; first value 1.0 for fade-in 0, 1/Fi for "
    "fade-in Fi (0.25 for 4); blink modes 2/3 with start index 1 show t = 0 for the first two frames, start index 0 "
    "starts at 1.0, blink mode 1 starts at 1.0) and the stage's base animation W+0x30 on the same model, which only "
    "the attached-list pass advances (1x, r20 A3). With the real 16666/16667 us clock the advance is 0.99996 or "
    "1.00002 x speed per step (r20 A2); the ideal dt is used. Not traced: whether the draw pass re-evaluates the "
    "pose (r20 section 5)")


def engine_take_advance_frames(speed=1.0):
    """The clip frames (ANHD frames) a gimmick main or sub take has advanced when it is first drawn
    (``ENGINE_TAKE_ADVANCE_RULE``): ``ENGINE_TAKE_ADVANCE_FRAMES`` x the gimmick speed g+0x228 x one 60 Hz frame.
    Exact (a Fraction)."""
    if type(speed) not in (int, float, Fraction) or not isfinite(speed) or not 0 <= speed <= 16:
        raise ValueError("Choose a SIFAC gimmick speed from 0 to 16.")
    return ENGINE_TAKE_ADVANCE_FRAMES * Fraction(speed)


def engine_take_advance(speed=1.0, *, fps=60):
    """The take time in seconds (``engine_take_advance_frames`` / the take's ANHD ``fps``; every stage motion entry
    of the 30 stages is 60 fps) that a gimmick main or sub take has advanced when it is first drawn. Exact."""
    if type(fps) not in (int, float, Fraction) or not isfinite(fps) or not 0 < fps <= 1000:
        raise ValueError("Choose a SIFAC take frame rate above 0 and up to 1000.")
    return engine_take_advance_frames(speed) / Fraction(fps)


def takes_engine_advance(kind, *, anmt):
    """True when a gimmick's MAIN clip controller gets the take advance: every main clip except a kind-3 clip with
    an ANMT block, whose time is the fade value (``ENGINE_TAKE_ADVANCE_RULE``). Active sub clips always get it
    (r20 A4)."""
    return not (kind == 3 and anmt)
