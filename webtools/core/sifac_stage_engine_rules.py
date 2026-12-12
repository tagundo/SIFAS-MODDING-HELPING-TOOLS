"""SIFAC engine rules shared by the scene (``sifac_stage_program.compile_cues``) and unit
(``sifac_stage_unit_program.compile_unit_cues``) stage compilers. Both compilers start gimmick takes and count
gimmick windows the same way in the engine, so each rule, its constant and its helper live here once."""
from fractions import Fraction
from math import ceil, isfinite


# Clip frames a gimmick take has already advanced when it is first drawn (research r18 F5, confirmed at runtime by
# the r20 emulation A1-A6 of the eboot code).
ENGINE_TAKE_ADVANCE_FRAMES = 2
ENGINE_TAKE_ADVANCE_RULE = (
    "take advance (research r18 F5; r20 A1-A6, unicorn runs of the eboot code 0x239900 -> 0x22de20 -> 0x22e380, "
    "0x237900, 0x22ccb0, 0x23cb90 -> 0x4649f0, 0x466190; approved for the 4-song rebuild on 2026-12-11): a take "
    "started by play has t = 0 and is attached at once; "
    "the stage update of the same frame (F1: BTL dispatch, then stage update, then draw) advances it twice, once in "
    "the gimmick update (0x22ccb0 -> controller vtable +0x10 = 0x466190) and once through the model's attached list "
    "(0x23cb90 -> 0x4649f0), each by g+0x228 x dt (speed, default 1.0; dt one 60 Hz frame), so the first drawn pose "
    "is t = 2 x speed clip frames (2 at speed 1) and t = 0 is never drawn; then t grows by 2 x speed per frame "
    "(ENGINE_RATE_RULE). The advance is ENGINE_TAKE_ADVANCE_FRAMES x speed x dt clip frames on the frame the cue "
    "starts, on top of the carried phase (never in place of it). It applies to the gimmick MAIN clip and to every "
    "active SUB clip (r20 A4: sub slot 1 at t = 2 with the main). Re-activation (r20 A5): loop mode 0 restarts at "
    "0 each fire (first pose 2); loop modes 1/3 resume from the stopped time (first pose stopped + 2; the window "
    "expiry update does not advance, so the stopped time is 2 x speed x (ceil(W / dt) - 1), engine_expiry_update); "
    "loop mode 2 (corrected "
    "in r20) keeps advancing at 2x after the window until the clip end, and a re-fire after that end starts from 0 "
    "(first pose 2), a re-fire before it continues the phase; kind 3 also advances on the window's expiry frame "
    "(state 3) and then shows fade value + 2 (r20 A5 K3). EXCLUDED: kind-3 ANMT clips driven by the fade value "
    "('<clip>04', r20 A6: speed 0, t = the value each frame, no advance; first value 1.0 for fade-in 0, 1/Fi for "
    "fade-in Fi (0.25 for 4); blink modes 2/3 with start index 1 show t = 0 for the first two frames, start index 0 "
    "starts at 1.0, blink mode 1 starts at 1.0) and the stage's base animation W+0x30 on the same model, which only "
    "the attached-list pass advances (1x, r20 A3); laser fixture time is no clip and gets none either. With the "
    "real 16666/16667 us clock the advance is 0.99996 or "
    "1.00002 x speed per step (r20 A2); the ideal dt is used. A full attach list (0x466dd0 refuses silently) would "
    "drop the second advance, but no stage can fill its 64 slots (static peak 61 on st102, r20 C1-C3). A "
    "non-looping take shorter than the advance clamps at its end (0x466190); engine_take_advance does not clamp. "
    "The dispatch lateness L (0..19 ms, r18 F3) is modelled as 0: a late dispatch shortens the window from its "
    "start, so an uncut window freezes 1 update earlier at L = 1..16 ms and 2 earlier at L = 17..19 ms (r20 A9 as "
    "corrected by its verifier: 0550 kaidan04 port - engine 0.04 / 2.04 / 4.04 clip frames), and a port with L = 0 "
    "usually leads the carried phase by about 2 clip frames; left as is and ledgered (choosing an L would be a "
    "guessed value). The carry after an uncut loop-1/3 window is not yet one rule in the two compilers: "
    "compile_unit_cues carries the frozen time (2 x speed x engine_expiry_update(W), its TAKE_ADVANCE_RULE), "
    "compile_cues keeps 2 x speed x the lane time W (its TAKE_FREEZE_RULE, as r20's port note on A9 recommended; "
    "its lane-end freeze uses engine_expiry_update), which leads the frozen time by 2 x (W x 60 - "
    "engine_expiry_update(W)) clip frames, more than 0 and at most 2. Not traced: whether the draw pass "
    "re-evaluates the pose (r20 section 5), the scheduler frame-skip N = 1 and the 60 Hz clock (assumed)")
ENGINE_EXPIRY_RULE = (
    "window expiry update (research r18 F4, confirmed; r20 A5 as checked by its verifier, V6): the dispatch (Live "
    "bucket 0) and the gimmick's first window decrement (Stage bucket 1) run in the same frame, and each stage "
    "update subtracts one dt from the window W, so the window expires on update ceil(W x 60) - 1 counted from the "
    "dispatch update 0 (engine_expiry_update). A kind-1/2 loop-mode 1/3 take advances on updates 0..expiry - 1 "
    "only (V6: the frozen count is the number of updates k with W - (d_0 + ... + d_k) > 0); a kind-3 take also "
    "advances on the "
    "expiry update (state 3, r20 A5 K3). The ideal dt is used: when W x 60 is a whole number the real 16666/16667 "
    "us dt can move the expiry by one update (not modelled)")


def engine_take_advance_frames(speed=1.0):
    """The clip frames (ANHD frames) a gimmick main or sub take has advanced when it is first drawn
    (``ENGINE_TAKE_ADVANCE_RULE``): ``ENGINE_TAKE_ADVANCE_FRAMES`` x the gimmick speed g+0x228 x one 60 Hz frame.
    Exact (a Fraction; a float speed is taken at its exact binary value)."""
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


def engine_expiry_update(window_ms):
    """The stage update, counted from the dispatch update 0, on which a gimmick window of ``window_ms``
    milliseconds expires (``ENGINE_EXPIRY_RULE``): ceil(W x 60 / 1000) - 1, exact (a float W is taken at its exact
    binary value)."""
    if type(window_ms) not in (int, float, Fraction) or not isfinite(window_ms):
        raise ValueError("Choose a finite SIFAC gimmick window in milliseconds.")
    return ceil(Fraction(window_ms) * 60 / 1000) - 1
