"""Compile one original SIFAC .efx v0805 effect into Unity 2018.4 Shuriken module descriptions.

This is step 3 of the particle plan (Shuriken base tier, design D1 with the judge's corrections).
``compile_effect`` takes an ``sifac_efx_v0805.Effect`` and returns a JSON-ready dict: one entry per
instance node with the ParticleSystem modules (main, emission, shape, velocity / limit velocity, force,
noise, collision, size / colour / rotation over lifetime, texture sheet, sub-emitter candidates), the
renderer and the material on the stock ``AS/General/Transparent`` shader, texture references, and a
per-node ledger. Nothing here writes Unity objects, decodes textures or meshes, or knows about cues.

Units in the output: seconds, radians, Unity blend / compare / cull enums, and source lengths times
``unit_scale`` (the carrier decides the PS4-to-SIFAS unit scale and axis convention). Curves are
Unity AnimationCurve keys {time, value, inSlope, outSlope} over normalized particle lifetime; an
infinite slope (a stepped key) is written as the string "Infinity" so the result stays strict JSON.

Ledger classes, per item and per node (a node takes its worst item):

- ``exact``: the source distribution is reproduced. Never sample-exact: 310 of 319 stage nodes draw
  from the game's shared RNG (0x4d7d54), so only distributions are defined. An exact item may name
  Unity behaviours it relies on (``UNITY_ASSUMPTIONS``): those come from ModTools' reading of
  libunity or from Unity documentation, not from this client's binary, and stay to be read (judge
  plan step 1).
- ``approximate``: expressible, with the error or the unread source rule stated.
- ``impossible``: not expressible with stock Shuriken on the stock AS/General/Transparent shader:
  UV curves, ring/tube meshes, alpha test, model animation, RevSub blends, per-particle curves on an
  absolute time base under a random lifetime.

Window-end fade and the respawn guard are cue-level rules. They are returned as ``cue_rules``
metadata for the cue compiler and are not applied to any module here.

Source semantics and their eboot evidence (CUSA24620; VAs = file offset - 0x59f0) are cited where
they are used. Record offsets are instance-record offsets (the node object is record + 0x100).
Values the source multiplies by runtime state that is not traced (root +0x318 on lifetimes, emitter
+0x504 on speeds, emitter +0x51c on counts, the fps factor) are taken as 1 for these 60 fps effects.
"""
import math
import struct

import numpy as np

from . import sifac_efx_v0805 as efx
from . import sifac_ps4_easing as easing


FORMAT = "sifac-efx-shuriken/1"
EXACT, APPROXIMATE, IMPOSSIBLE = "exact", "approximate", "impossible"
CLASSES = (EXACT, APPROXIMATE, IMPOSSIBLE)
_RANK = {name: rank for rank, name in enumerate(CLASSES)}
F = np.float32
FPS = 60.0
UNITY_GRAVITY = 9.81                    # GL APK Physics gravity (0, -9.81, 0) (D1 evidence)
STEPPED = "Infinity"
JUMP_EPSILON = 1e-5                     # normalized time a value jump is spread over
GRADIENT_KEYS = 8                       # Unity Gradient colour / alpha key limit
GRADIENT_TOLERANCE = 0.5 / 255          # below half a Color32 step counts as exact
CURVE_TOLERANCE = 1e-5                  # relative error that still counts as exact for a curve
SAMPLES = 2049
INFINITE_DURATION = 3600.0              # looping duration for infinite emitters (one t=0 burst per hour)
ENDLESS_LIFETIME = 3600.0               # Shuriken lifetime (s) standing in for an endless particle (life <= 0)
MAX_PERIODS = 64                        # most repeats of a time-mode-2 curve unrolled into one key list
UNITY_MIN_DURATION = 0.05               # Unity clamps ParticleSystem.main.duration to >= 0.05 s
_INF = float("inf")

UNITY_ASSUMPTIONS = {
    "U1": "LimitVelocity with limit 0 damps v by (1 - dampen)^(30 * dt) (ModTools' libunity reading).",
    "U2": "Cone emit-from-edge (radiusThickness 0) gives every direction the cone angle; Cone base "
          "sampling with angle 0 is area-uniform over the disc / annulus (not read in libunity).",
    "U3": "Rate emission starts its accumulator at 0 and a t=0 burst fires on the first update.",
    "U4": "MinMaxCurve curves evaluate as cubic Hermite AnimationCurves; a stepped key holds its value.",
    "U5": "MinMaxGradient TwoColors lerps with one random value; RandomColor samples the gradient once.",
    "U6": "TwoConstants values are drawn once per particle at birth, independently per property.",
    "U7": "Gradients interpolate linearly in gamma space (the GL client is Gamma) into Color32.",
    "U8": "VelocityOverLifetime speedModifier scales the movement only, not the stored velocity.",
    "U9": "A stretched billboard is size.x wide and lengthScale * size.y + velocityScale * |v| long.",
    "U10": "Local render alignment draws the quad in the system's local XY plane.",
    "U11": "Rotation sign and units: a positive source angle or spin (deg, deg/s, as ModTools' 0540 cracker "
           "reader reads them) turns the same way as a positive Shuriken rotation once the carrier's axis "
           "conversion is applied. Neither the eboot draw path nor libunity was read for this.",
    "U12": "A negative start size mirrors the particle in Shuriken as a negative source width / height / depth "
           "mirrors it in the source draw path. Neither side was read.",
}

CUE_RULES = {
    "window_end": {
        "rule": "At window end the effect stops infinite-life emitters (finite ones run on), fades the "
                "effect colour alpha linearly from its value to 0 over 30 source frames, then removes "
                "the effect. An effect that never started is dropped at once.",
        "fade_frames": 30,
        "fade_seconds": 0.5,
        "fade_ease": "linear (ease id 0)",
        "target": "effect colour alpha byte +0x6f (255 * t); animate _TintColor.a per renderer",
        "visible_for_blend_presets": [0, 2, 3],
        "unread_for_blend_presets": [1, 4, 5],
        "evidence": ["0x22ec6c loads 30.0f (0x5f998c) and calls effect vt+0x20 = 0x41d4d0",
                     "0x41d4d0 -> emitter stop 0x4d6e20 (infinite emitters stop, finite run on)",
                     "0x41d750..0x41d8dd: 30-frame linear fade of +0x6f, then state 4 (removed)",
                     "effect vtable 0xa31af8 identified by code locality (an inference)"],
        "unread": "How root +0xb4 reaches the vertex colour; whether a retrigger extends the window.",
    },
    "respawn_guard": {
        "rule": "A new firing of a row is skipped while the previous firing's first handle is alive. A "
                "stop clears the handle list, so a new firing can overlap the previous 30-frame fade: "
                "use two alternating instances per (row, node) where firings are under 30 frames apart.",
        "evidence": ["0x22e007 respawn guard", "stop clears the handle list (judge B6)"],
    },
    "window": "effMs + 34 ms, then the 30-frame stop (judge plan step 4)",
}


# ---------------------------------------------------------------------- record fields
def _u32(raw, at):
    return struct.unpack_from("<I", raw, at)[0]


def _f32(raw, at):
    return F(struct.unpack_from("<f", raw, at)[0])


def _vec(raw, at):
    return tuple(_f32(raw, at + 4 * i) for i in range(3))


def _range(raw, at):
    base, var, raw_8, flags, minimum, maximum = struct.unpack_from("<ffIIff", raw, at)
    return efx.Range(F(base), F(var), raw_8, flags, F(minimum), F(maximum))


class _Span:
    """The values a ``Range`` roll can produce (0x4d9239): lo..hi before the clamps, min..max after."""

    def __init__(self, value):
        self.range = value
        base, var = float(value.base), float(value.var)
        spread = abs(var) if not value.flags & 1 else abs(base * var * 0.01)
        self.random = var != 0.0
        self.base = base
        self.lo, self.hi = base - spread, base + spread
        lo, hi, self.clamped = self.lo, self.hi, False
        # A var equal to 0 returns base before the clamps (vucomiss; jne/jnp at 0x4d924b..0x4d9252).
        if var != 0.0 and value.flags & 2 and float(value.minimum) > lo:     # min clamp first (0x4d92ad)
            lo, hi, self.clamped = float(value.minimum), max(hi, float(value.minimum)), True
        if var != 0.0 and value.flags & 4 and float(value.maximum) < hi:     # then max (0x4d92c5)
            lo, hi, self.clamped = min(lo, float(value.maximum)), float(value.maximum), True
        self.min, self.max = lo, hi

    @property
    def mean(self):
        return 0.5 * (self.min + self.max)

    def curve(self, scale=1.0):
        """A Unity MinMaxCurve (Constant or TwoConstants) of the post-clamp interval times ``scale``."""
        if not self.random or self.min == self.max:
            return {"mode": "Constant", "constant": _num(self.min * scale)}
        a, b = sorted((self.min * scale, self.max * scale))
        return {"mode": "TwoConstants", "min": _num(a), "max": _num(b)}


def _num(value):
    value = float(value)
    return STEPPED if value == _INF else -1e30 if value == -_INF else value


# ---------------------------------------------------------------------- ledger
class Ledger:
    """Per-node items: {module, class, reason[, error][, assumes]}."""

    def __init__(self):
        self.items = []

    def add(self, module, cls, reason, *, error=None, assumes=()):
        item = {"module": module, "class": cls, "reason": reason}
        if error is not None:
            item["error"] = error
        if assumes:
            item["assumes"] = sorted(set(assumes))
        self.items.append(item)

    def node_class(self):
        return max((item["class"] for item in self.items), key=_RANK.get, default=EXACT)


# ---------------------------------------------------------------------- curves
_POLY_EASES = {
    # ease id -> (breakpoints in f, w(f), dw/df) in float64; exact cubic or lower polynomials per piece.
    4: ((), lambda f: f * f, lambda f: 2 * f),
    5: ((), lambda f: 1 - (1 - f) ** 2, lambda f: 2 * (1 - f)),
    6: ((0.5,), lambda f: 2 * f * f if f < 0.5 else 1 - 2 * (1 - f) ** 2,
        lambda f: 4 * f if f < 0.5 else 4 * (1 - f)),
    7: ((), lambda f: f ** 3, lambda f: 3 * f * f),
    8: ((), lambda f: 1 - (1 - f) ** 3, lambda f: 3 * (1 - f) ** 2),
    9: ((0.5,), lambda f: 4 * f ** 3 if f < 0.5 else 1 - 4 * (1 - f) ** 3,
        lambda f: 12 * f * f if f < 0.5 else 12 * (1 - f) ** 2),
}
_BACK_A, _BACK_B = float(F(2.701580047607422)), float(F(-1.7015800476074219))     # 0x5e3bdc / 0x5e3be0
_POLY_EASES[22] = ((), lambda f: f * f * (_BACK_A * f + _BACK_B), lambda f: 3 * _BACK_A * f * f + 2 * _BACK_B * f)
_POLY_EASES[23] = ((), lambda f: 1 - (1 - f) ** 2 * (_BACK_A * (1 - f) + _BACK_B),
                   lambda f: 3 * _BACK_A * (1 - f) ** 2 + 2 * _BACK_B * (1 - f))


def _back_inout(f):
    if f < 0.5:
        tt = 2 * f
        return tt * tt * (_BACK_A * tt + _BACK_B) * 0.5
    a = 2 - 2 * f
    return 1 - a * a * (_BACK_A * a + _BACK_B) * 0.5


def _back_inout_slope(f):
    if f < 0.5:
        tt = 2 * f
        return 3 * _BACK_A * tt * tt + 2 * _BACK_B * tt
    a = 2 - 2 * f
    return 3 * _BACK_A * a * a + 2 * _BACK_B * a


_POLY_EASES[24] = ((0.5,), _back_inout, _back_inout_slope)
# Grid sizes tried for the eases without a polynomial form (sine, expo, bounce, circ, elastic). The
# sine eases read a 256-entry table linearly (0x49cf70), so they are piecewise linear in 64 (in / out)
# or 128 (inout) pieces. Expo's bit-trick power (0x49d260) gives 2^k / (1 - frac/2) between integer
# exponents, a hyperbola per piece, and expo_in is exactly 0 at f = 0 against 2^-10 just after it; no
# cubic grid is exact there, so expo segments compile with their measured error.
_GRIDS = (8, 10, 16, 20, 32, 40, 64, 80, 128, 160, 256)


def _ease_kind(ease):
    if ease == 25:
        return "step"
    if ease < 1 or ease > 25:
        return "linear"
    if ease in _POLY_EASES:
        return "poly"
    return "sampled"


def _segment_pieces(t0, t1, v0, v1, ease, *, libc=None):
    """Hermite pieces (a, b, va, vb, sa, sb) or ('hold', a, b, va) for one rising efx segment."""
    t0, t1, v0, v1 = float(t0), float(t1), float(v0), float(v1)
    span, delta = t1 - t0, v1 - v0
    kind = _ease_kind(ease)
    if kind == "linear":
        slope = delta / span
        return [(t0, t1, v0, v1, slope, slope)], None
    if kind == "step":
        return [("hold", t0, t1, v0)], None
    if kind == "poly":
        breaks, w, dw = _POLY_EASES[ease]
        knots = (0.0,) + breaks + (1.0,)
        # every polynomial ease here is C1 at its breakpoints, so one value and slope per knot suffice
        return [(t0 + fa * span, t0 + fb * span, v0 + delta * w(fa), v0 + delta * w(fb),
                 delta * dw(fa) / span, delta * dw(fb) / span) for fa, fb in zip(knots, knots[1:])], None
    grid, error = None, None
    exact_f = lambda f: float(easing.ease(F(f), ease, libc_5ddd90=libc))
    for n in _GRIDS:
        fs = [k / n for k in range(n + 1)]
        ws = [exact_f(f) for f in fs]
        worst = _grid_error(exact_f, fs, ws)
        if grid is None or worst < error:
            grid, error = (fs, ws), worst
        if worst <= 1e-6:
            break
    fs, ws = grid
    pieces = []
    for (fa, wa), (fb, wb) in zip(zip(fs, ws), list(zip(fs, ws))[1:]):
        slope = delta * (wb - wa) / ((fb - fa) * span)
        pieces.append((t0 + fa * span, t0 + fb * span, v0 + delta * wa, v0 + delta * wb, slope, slope))
    return pieces, error * abs(delta)


def _grid_error(exact_f, fs, ws, per=8):
    worst = 0.0
    for (fa, wa), (fb, wb) in zip(zip(fs, ws), list(zip(fs, ws))[1:]):
        for k in range(1, per):
            f = fa + (fb - fa) * k / per
            worst = max(worst, abs(exact_f(f) - (wa + (wb - wa) * k / per)))
    return worst


def efx_pieces(keys, *, libc=None):
    """The source curve 0x4bccb0 as pieces over curve time tau in [0, 1].

    Returns (pieces, notes, sampled_error): pieces are Hermite tuples (a, b, va, vb, sa, sb) or holds
    ('hold', a, b, va); jumps appear as consecutive pieces whose values differ at a shared time.
    """
    keys = tuple(keys)
    notes, sampled = [], 0.0
    if not keys:
        raise ValueError("A curve without keys cannot be compiled (0x4bccb0 reads outside it).")
    if len(keys) == 1:
        notes.append("one-key curve: 0x4bccb0 reads past the key vector for 0 < t < 1; held constant")
        return [("hold", 0.0, 1.0, float(keys[0].value))], notes, 0.0
    pieces = []
    first = float(keys[0].time)
    if first > 0.0:
        pieces.append(("hold", 0.0, min(first, 1.0), float(keys[0].value)))
    for start, end in zip(keys, keys[1:]):
        t0, t1 = float(start.time), float(end.time)
        if t1 <= t0 or t0 >= 1.0:
            if t1 < t0:
                notes.append("falling key times %.6g -> %.6g are compiled as a jump" % (t0, t1))
            continue
        seg, error = _segment_pieces(t0, t1, start.value, end.value, end.ease, libc=libc)
        if t1 > 1.0:
            seg = _clip_pieces(seg, 1.0)
        pieces.extend(seg)
        if error:
            sampled = max(sampled, error)
    last = float(keys[-1].time)
    if last < 1.0:
        if len(keys) >= 3:
            notes.append("0x4bccb0 reads past the last key for %.6g <= t < 1; the last value is held" % last)
        pieces.append(("hold", max(last, 0.0), 1.0, float(keys[-1].value)))
    if not pieces:
        pieces.append(("hold", 0.0, 1.0, float(keys[-1].value)))
    return pieces, notes, sampled


def _clip_pieces(pieces, end):
    out = []
    for piece in pieces:
        if piece[0] == "hold":
            _, a, b, v = piece
            if a < end:
                out.append(("hold", a, min(b, end), v))
            continue
        a, b, va, vb, sa, sb = piece
        if a >= end:
            continue
        if b > end:
            vb = _hermite_piece(piece, end)
            sb = _hermite_slope(piece, end)
            b = end
        out.append((a, b, va, vb, sa, sb))
    return out


def _hermite_piece(piece, x):
    a, b, va, vb, sa, sb = piece
    h = b - a
    t = (x - a) / h
    t2, t3 = t * t, t * t * t
    return ((2 * t3 - 3 * t2 + 1) * va + (t3 - 2 * t2 + t) * sa * h + (-2 * t3 + 3 * t2) * vb
            + (t3 - t2) * sb * h)


def _hermite_slope(piece, x):
    a, b, va, vb, sa, sb = piece
    h = b - a
    t = (x - a) / h
    return ((6 * t * t - 6 * t) * va / h + (3 * t * t - 4 * t + 1) * sa + (-6 * t * t + 6 * t) * vb / h
            + (3 * t * t - 2 * t) * sb)


def _map_pieces(pieces, scale, offset=0.0):
    """Pieces over tau mapped to u = offset + tau * scale (slopes divide by scale)."""
    out = []
    for piece in pieces:
        if piece[0] == "hold":
            _, a, b, v = piece
            out.append(("hold", offset + a * scale, offset + b * scale, v))
        else:
            a, b, va, vb, sa, sb = piece
            out.append((offset + a * scale, offset + b * scale, va, vb, sa / scale, sb / scale))
    return out


def _key(time, value, in_slope, out_slope):
    return {"time": float(time), "value": float(value),
            "inSlope": in_slope if in_slope == STEPPED else float(in_slope),
            "outSlope": out_slope if out_slope == STEPPED else float(out_slope)}


def pieces_to_keys(pieces, *, multiplier=1.0, end=1.0):
    """Unity keys from pieces over [0, end]; returns (keys, jumps).

    A hold becomes a stepped key (outSlope Infinity) that holds until the next key, so a step ease
    needs no extra key. A value jump after a Hermite piece is spread over ``JUMP_EPSILON * end``.
    """
    keys, jumps, open_hold = [], 0, None
    for piece in pieces:
        hold = piece[0] == "hold"
        if hold:
            _, a, b, va = piece
            vb, sa, sb = va, 0.0, 0.0
        else:
            a, b, va, vb, sa, sb = piece
        if b <= a:
            continue
        va, vb, sa, sb = va * multiplier, vb * multiplier, sa * multiplier, sb * multiplier
        if keys and open_hold is None and abs(keys[-1]["time"] - a) < 1e-12:
            previous = keys[-1]
            if abs(previous["value"] - va) > 1e-7 * max(1.0, abs(va)):
                previous["outSlope"] = STEPPED
                jumps += 1
                a = min(a + JUMP_EPSILON * end, 0.5 * (a + b))
                keys.append(_key(a, va, 0.0, STEPPED if hold else sa))
            else:
                previous["outSlope"] = STEPPED if hold else sa
        else:
            keys.append(_key(a, va, 0.0 if hold else sa, STEPPED if hold else sa))
        if hold:
            open_hold = (b, va)
        else:
            keys.append(_key(b, vb, sb, sb))
            open_hold = None
    if open_hold is not None:
        keys.append(_key(open_hold[0], open_hold[1], 0.0, 0.0))
    return keys, jumps


def evaluate_keys(keys, t):
    """Unity AnimationCurve evaluation (clamped ends, cubic Hermite, stepped on an infinite slope)."""
    if not keys:
        return 0.0
    if t <= keys[0]["time"]:
        return keys[0]["value"]
    if t >= keys[-1]["time"]:
        return keys[-1]["value"]
    low, high = 0, len(keys) - 1
    while high - low > 1:
        middle = (low + high) // 2
        if keys[middle]["time"] <= t:
            low = middle
        else:
            high = middle
    k0, k1 = keys[low], keys[high]
    if k0["outSlope"] == STEPPED or k1["inSlope"] == STEPPED:
        return k0["value"]
    return _hermite_piece((k0["time"], k1["time"], k0["value"], k1["value"], k0["outSlope"], k1["inSlope"]), t)


class CurveFit:
    """A source curve compiled over normalized particle life (or curve time for emitter channels)."""

    def __init__(self, keys, jumps, error, notes, values):
        self.keys, self.jumps, self.error, self.notes, self.values = keys, jumps, error, notes, values

    @property
    def peak(self):
        return max(abs(v) for v in self.values)

    def exact(self):
        return self.error <= CURVE_TOLERANCE * max(1.0, self.peak) and not self.jumps

    def describe(self):
        text = "max error %.3g (peak %.3g)" % (self.error, self.peak)
        if self.jumps:
            text += "; %d value jump(s) spread over %.0e of the curve time" % (self.jumps, JUMP_EPSILON)
        return text


def fit_curve(curve, *, life=None, length_scale=1.0, libc=None, endless=False):
    """Compile an efx curve over normalized particle life u.

    ``life`` is the constant particle life in frames; it is needed for time modes 1 and 2 (raises
    ``ValueError`` without it). ``endless`` marks a particle whose source life is <= 0: time mode 0
    then reads curve time 0 for ever (0x4c1ddb), and ``life`` is the stand-in Shuriken life used for
    modes 1 and 2. The error is measured against ``sifac_efx_v0805.evaluate_curve`` on a dense grid,
    so every exactness claim is checked, not asserted.
    """
    mode, length = curve.time_mode, float(curve.length)
    pieces, notes, _ = efx_pieces(curve.keys, libc=libc)
    truth_life = life
    if mode == 0 and endless:
        mapped, truth_life = [("hold", 0.0, 1.0, _value_at(curve, 0.0, libc))], 0.0
        notes = notes + ["an endless particle (life <= 0) reads curve time 0 in mode 0 (0x4c1ddb)"]
    elif mode == 0:
        mapped = pieces
    elif mode in (1, 2) and length <= 0:
        # checked before the life: a length <= 0 gives curve time 0 whatever the life (0x4c1e25..0x4c1e32,
        # 0x4c1e05..0x4c1e12), so the curve is a constant even under a random lifetime
        mapped, notes = [("hold", 0.0, 1.0, _value_at(curve, 0.0, libc))], notes + [
            "curve length <= 0 gives curve time 0 (0x4c1ddb)"]
    elif mode in (1, 2):
        if life is None:
            raise ValueError("Time mode %d needs a constant particle life." % mode)
        if mode == 1:
            scale = length / float(life)
            mapped = _map_pieces(pieces, scale)
            if scale < 1.0:
                mapped.append(("hold", scale, 1.0, _value_at(curve, 1.0, libc)))
            mapped = _clip_pieces(mapped, 1.0)
        else:
            scale = length / float(life)
            mapped, start, periods = [], 0.0, 0
            while start < 1.0 and periods < MAX_PERIODS:
                mapped.extend(_map_pieces(pieces, scale, start))
                start, periods = start + scale, periods + 1
            if start < 1.0:
                mapped.append(("hold", start, 1.0, _value_at(curve, 1.0, libc)))
                notes = notes + ["a repeating curve is unrolled for %d of its %d periods, then held" % (
                    MAX_PERIODS, math.ceil(1.0 / scale))]
            mapped = _clip_pieces(mapped, 1.0)
    else:
        mapped, notes = [("hold", 0.0, 1.0, _value_at(curve, 0.0, libc))], notes + [
            "time mode %d gives curve time 0" % mode]
    keys, jumps = pieces_to_keys(mapped, multiplier=length_scale)
    grid = np.linspace(0.0, 1.0, SAMPLES)
    truth = [length_scale * _source_value(curve, u, truth_life, libc) for u in grid]
    got = [evaluate_keys(keys, float(u)) for u in grid]
    error = max(abs(a - b) for a, b in zip(truth, got))
    return CurveFit(keys, jumps, float(error), notes, truth)


def _value_at(curve, tau, libc):
    return float(efx.evaluate_curve(curve.keys, F(tau), libc_5ddd90=libc)) if len(curve.keys) > 1 else \
        float(curve.keys[0].value)


def _source_value(curve, u, life, libc):
    if len(curve.keys) == 1:
        return float(curve.keys[0].value)
    life_frames = 1.0 if life is None else float(life)
    tau = efx.curve_time(curve.time_mode, F(u * life_frames), F(life_frames), curve.length)
    return _evaluate_held(curve, tau, libc)


def _evaluate_held(curve, tau, libc):
    try:
        return float(efx.evaluate_curve(curve.keys, F(tau), libc_5ddd90=libc))
    except easing.UnprovenLibcError:
        raise
    except ValueError:
        return float(curve.keys[-1].value)          # the eboot reads past the keys; held (noted)


def _raw_curve_values(curve, libc):
    """(values on the SAMPLES grid of raw curve time tau, notes): 0x4bccb0 called with tau directly.

    Raises ValueError (or UnprovenLibcError) when the curve has no keys or needs the libc stand-in.
    """
    _, notes, _ = efx_pieces(curve.keys, libc=libc)
    if len(curve.keys) == 1:
        return [float(curve.keys[0].value)] * SAMPLES, notes
    return [_evaluate_held(curve, float(tau), libc) for tau in np.linspace(0.0, 1.0, SAMPLES)], notes


def fit_gradient(channels, *, max_keys=GRADIENT_KEYS):
    """Greedy linear fit of sampled channels (lists over the SAMPLES grid) with one shared key set.

    Returns (times, max error). Starts from the union of the exact breakpoints when that fits.
    """
    grid = np.linspace(0.0, 1.0, SAMPLES)
    arrays = [np.asarray(c, dtype=float) for c in channels]
    knots = [0, SAMPLES - 1]

    def error_of(indices):
        indices = sorted(set(indices))
        worst, where = 0.0, None
        for array in arrays:
            approx = np.interp(grid, grid[indices], array[indices])
            delta = np.abs(approx - array)
            k = int(np.argmax(delta))
            if delta[k] > worst:
                worst, where = float(delta[k]), k
        return worst, where

    worst, where = error_of(knots)
    while worst > 1e-9 and len(knots) < max_keys:
        knots.append(where)
        worst, where = error_of(knots)
    return [float(grid[i]) for i in sorted(set(knots))], worst


# ---------------------------------------------------------------------- per-node compile
_UV_CHANNELS = frozenset(range(0x200, 0x20A))
_COLOUR_RGB = {0x302: 0, 0x303: 1, 0x304: 2}
_NODE_TRANSFORM = frozenset(range(0x400, 0x40D))
_EMITTER_CHANNELS = frozenset(range(0x000, 0x007))
_BLENDS = {
    # rec 0x588 -> preset table 0x92d180 (R11 C1, confirmed) -> (_BlendSrc, _BlendDst) of AS/General/Transparent
    0: (5, 10), 1: (1, 0), 2: (5, 1), 4: (2, 0), 5: (1, 5), 7: (1, 1), 9: (5, 10), 10: (1, 1), 11: (4, 1),
    12: (1, 10), 13: (1, 0),
}
_REVSUB = {3: "dst - src * SrcAlpha", 6: "dst * SrcAlpha - src", 8: "dst - src"}
_BM_BLENDS = frozenset((4, 5))


class _Node:
    def __init__(self, node, index, parent, effect, unit_scale, libc):
        self.node, self.raw, self.index, self.parent = node, node.raw, index, parent
        self.effect, self.unit, self.libc = effect, float(unit_scale), libc
        self.ledger = Ledger()
        self.curves = {}
        for curve in node.curves:
            self.curves.setdefault(curve.channel, curve)
        self.duplicate_channels = len(self.curves) != len(node.curves)

    # -- helpers
    def u(self, at):
        return _u32(self.raw, at)

    def f(self, at):
        return float(_f32(self.raw, at))

    def span(self, at):
        return _Span(_range(self.raw, at))

    def add(self, *args, **kwargs):
        self.ledger.add(*args, **kwargs)

    # -- main pieces
    def compile(self):
        raw = self.raw
        self.draw = self.u(0x464)
        self.sub = self.u(0x478)
        self.life = self.span(0x448)
        self.endless = self.life.max <= 0           # every roll <= 0: an endless particle (0x4d9303)
        self.constant_life = ENDLESS_LIFETIME * FPS if self.endless else None if self.life.random \
            else self.life.min
        out = {
            "node": {"index": self.index, "parent": self.parent, "name": self.node.name,
                     "offset": self.node.offset, "draw_mode": self.draw, "draw_sub": self.sub,
                     "emitter_shape": self.u(0x17C), "blend_preset": self.u(0x588),
                     "children": len(self.node.children)},
        }
        main = self._main()
        emission, emitter = self._emission()
        main.update(emitter.pop("main"))
        out["emitter"] = emitter
        out["main"] = main
        out["emission"] = emission
        out["shape"] = self._shape()
        out.update(self._motion(main))
        out.update(self._appearance(main))
        out["renderer"] = self._renderer()
        out["material"] = self._material()
        out["textures"] = self._textures(out)
        out["subEmitters"] = self._sub_emitters()
        self._channels()
        self._flags()
        self._hierarchy()
        main["maxParticles"] = self._max_particles(emission)
        out["ledger"] = {"class": self.ledger.node_class(), "items": self.ledger.items}
        return out

    def _flags(self):
        flags = self.u(4)
        known = 0x1000000 | 0x2000000 | 0x80000
        if flags & ~known:
            self.add("record", APPROXIMATE, "rec+4 bits 0x%x are not interpreted (masked-copy page bits; "
                     "0x100 is tested at 0x4c5355, meaning unread)" % (flags & ~known))
        if self.u(0x1854) & 0x20:
            self.add("material", APPROXIMATE, "rec 0x1854 bit 5 (labelled fog) is set; its effect is unread")
        if self.f(0x480):
            self.add("material", APPROXIMATE, "polygon offset rec 0x480 = %g is not carried" % self.f(0x480))
        if self.duplicate_channels:
            self.add("curves", APPROXIMATE, "a channel has more than one curve; only the first is compiled")

    def _main(self):
        life = self.life
        main = {"startLifetime": life.curve(1.0 / FPS), "playOnAwake": True, "autoRandomSeed": False,
                "randomSeed": None, "cullingMode": 3}
        if self.endless:
            main["startLifetime"] = {"mode": "Constant", "constant": ENDLESS_LIFETIME}
            main["endlessParticles"] = True
            self.add("main", APPROXIMATE, "particle life <= 0 means an endless particle (0x4d92e8..0x4d932c); "
                     "Shuriken needs a finite lifetime, so %g s stands in and the cue-level window-end stop "
                     "removes the particles" % ENDLESS_LIFETIME)
        elif life.min <= 0:
            self.add("main", APPROXIMATE, "part of the lifetime range is <= 0 (endless particles, 0x4d9303)")
        if life.clamped:
            self.add("main", APPROXIMATE, "lifetime clamp binds (range %g..%g clamped to %g..%g): a point mass "
                     "at the bound" % (life.lo, life.hi, life.min, life.max))
        # simulation space: rec 0x460 in {1,2} keeps the local position, else the emitter matrix is applied
        # at spawn (0x4d8e55..0x4d8ef1, R11 C8 confirmed) -> world simulation.
        space = self.u(0x460)
        main["simulationSpace"] = "Local" if space in (1, 2) else "World"
        # parent scale: rec 0x15d4 == 0 and space in {0,2,3} -> particle sizes / motion take the emitter scale
        # (update 0x4dd120); otherwise only the spawn position takes it (0x4d8e33).
        main["scalingMode"] = "Hierarchy" if self.u(0x15D4) == 0 and space in (0, 2, 3) else "Shape"
        speed = self.span(0x1590)
        main["startSpeed"] = speed.curve(FPS * self.unit)
        low, high = self.f(0x15CC), self.f(0x15D0)
        if speed.clamped:
            self.add("main", APPROXIMATE, "initial speed clamp binds (rec 0x1590 flags)")
        if speed.min < low or speed.max > high:
            self.add("main", APPROXIMATE, "speed clamp rec 0x15cc/0x15d0 = [%g, %g] binds on the initial speed "
                     "(0x4dd120 clamps every frame)" % (low, high))
        return main

    # -- emission (judge B2: 0x4d7700 init, 0x4d58c0 tick)
    def _emission(self):
        life = self.span(0xB0)
        delay = self.span(0xC8)
        count = self.span(0xF8)
        duration = self.span(0xE0)
        wait = self.span(0x110)
        if life.max <= 0:
            kind = "infinite"
        elif life.max <= 1:
            kind = "one_frame"
        else:
            kind = "finite"
        if life.random and (life.min <= 0 < life.max or life.min <= 1 < life.max):
            self.add("emission", APPROXIMATE, "emitter life range %g..%g crosses the infinite / one-frame / "
                     "finite classes (0x4d7700)" % (life.min, life.max))
        elif life.random and kind == "finite":
            self.add("emission", APPROXIMATE, "random emitter life %g..%g frames; the mean is used as the "
                     "duration" % (life.min, life.max))
        rate = self._rate(count.base if not count.random else count.mean,
                          duration.base if not duration.random else duration.mean)
        burst = math.ceil(float(rate))
        emission = {"enabled": True}
        main = {"startDelay": delay.curve(1.0 / FPS)}
        if delay.random:
            self.add("emission", EXACT, "random start delay (rec 0xc8) as TwoConstants", assumes=("U6",))
        bursts = [{"time": 0.0, "count": burst, "cycleCount": 1, "repeatInterval": 0.01,
                   "probability": 1.0}] if burst else []
        if kind == "one_frame":
            emission.update({"rateOverTime": {"mode": "Constant", "constant": 0.0}, "bursts": bursts})
            main.update({"duration": UNITY_MIN_DURATION, "looping": False})
        else:
            emission.update({"rateOverTime": {"mode": "Constant", "constant": float(rate) * FPS}, "bursts": bursts})
            if kind == "infinite":
                main.update({"duration": INFINITE_DURATION, "looping": True})
            else:
                frames = life.base if not life.random else life.mean
                seconds = float(frames) / FPS
                main.update({"duration": max(seconds, UNITY_MIN_DURATION), "looping": False})
                if seconds < UNITY_MIN_DURATION and rate > 0:
                    self.add("emission", APPROXIMATE, "emitter life %g frames is below Unity's minimum duration "
                             "of %g s" % (frames, UNITY_MIN_DURATION))
        emission["sourceRatePerFrame"] = float(rate)
        # Source (0x4d5e2b..0x4d5fda): rate R = count/(dur+1)+1e-6, or count when dur <= 0. The first tick
        # seeds acc = ceil(R) - R (vroundss up, 0x4d5ea9), adds R (0x4d5f9b) and spawns floor(acc) (0x4d5fcc):
        # ceil(R) on tick 0, then floor of the accumulated R on every later tick, ceil(R) + floor(k*R) in
        # all after tick k. A t=0 burst of ceil(R) plus rateOverTime 60R whose accumulator starts at 0 (U3)
        # has spawned ceil(R) + floor((k+1)*R) after its update k: the rate runs one tick ahead. No burst
        # count matches both sequences, so continuous emitters are approximate by that tick.
        rule = ("first tick spawns ceil(R) = %d (acc = ceil(R) - R at 0x4d5ea9, + R at 0x4d5f9b), later ticks "
                "spawn floor(acc) (0x4d5fcc); R = count/(dur+1)+1e-6 or count when dur <= 0 "
                "(0x4d5e2b..0x4d5e49) = %r" % (burst, float(rate)))
        ticks = int(math.ceil(life.max)) + 1 if kind == "finite" else 0     # the unread last tick included
        if kind == "one_frame" or float(rate) == 0.0:
            self.add("emission", EXACT, "%s emitter: %s; a t=0 burst of %d" % (kind.replace("_", "-"), rule, burst),
                     assumes=("U3",))
        elif kind == "finite" and source_spawns(rate, ticks)[-1] == burst and float(rate) * ticks < 1.0 - 1e-6:
            self.add("emission", EXACT, "finite emitter: %s. Over its %d ticks the rate never reaches one more "
                     "particle in the source or in Unity, so only the t=0 burst of %d is emitted" % (
                         rule, ticks, burst), assumes=("U3",))
        else:
            self.add("emission", APPROXIMATE, "%s emitter: %s. A t=0 burst of ceil(R) plus rateOverTime 60R runs "
                     "one tick ahead: after tick k the source has spawned ceil(R) + floor(k*R), Unity "
                     "ceil(R) + floor((k+1)*R), so every rate particle is born 1/60 s early%s" % (
                         kind, rule, "; the last tick of a finite life is not read (+-1 frame of emission)"
                         if kind == "finite" else ""),
                     error="one tick (1/60 s) early per rate-emitted particle", assumes=("U3",))
        if count.random or duration.random:
            self.add("emission", APPROXIMATE, "count (rec 0xf8) or duration (rec 0xe0) is re-rolled every cycle "
                     "(0x4d5bcd); the mean rate %g/frame is used (count %g..%g, duration %g..%g)" % (
                         float(rate), count.min, count.max, duration.min, duration.max))
        if count.clamped or duration.clamped:
            self.add("emission", APPROXIMATE, "a count or duration clamp binds")
        if wait.max > 0:
            self.add("emission", APPROXIMATE, "emit wait rec 0x110 = %g..%g frames after each spawn is not "
                     "expressible" % (wait.min, wait.max))
        if self.u(0x498):
            self.add("emission", APPROXIMATE, "rate scaled by emitter movement (rec 0x498..0x4a8, 0x4d5ee1); "
                     "Unity rateOverDistance is a different law and is not used")
        if self.u(0x4AC):
            self.add("main", APPROXIMATE, "particles die when nearly stopped (rec 0x4ac/0x4b0, 0x4dd120)")
        emitter = {"class": kind, "stopsAtWindowEnd": kind == "infinite", "main": main,
                   "durationSeconds": main["duration"],
                   "sourceSeed": {"rec_0x8": self.u(0x8), "rec_0x100": count.range.raw_8, "rec_0x178": self.u(0x178)}}
        if self.u(0x8) or self.u(0x178) or count.range.raw_8:
            emitter["sourceSeed"]["note"] = "the node has its own seed fields (0x4d52b0..0x4d541a)"
        return emission, emitter

    @staticmethod
    def _rate(count, duration):
        count, duration = F(count), F(duration)
        if duration > F(0):
            return F(F(count / F(duration + F(1.0))) + F(9.999999974752427e-07))
        return count

    def _max_particles(self, emission):
        life = ENDLESS_LIFETIME * FPS if self.endless else max(self.life.max, 0.0)
        bursts = sum(b["count"] for b in emission.get("bursts", []))
        rate = emission["sourceRatePerFrame"] if emission["rateOverTime"]["constant"] else 0.0
        count = math.ceil(rate * life) + bursts + 1
        return max(1, min(int(count), 100000))

    # -- shape and direction
    def _shape(self):
        shape = self.u(0x17C)
        cone = self.span(0x154)                  # base 0x154, var 0x158, flags 0x160, clamps 0x164/0x168 (R11 C9)
        radius = self.f(0x184) * self.unit
        hollow = self.f(0x1A4) / 100.0
        tilt_none = not cone.random and cone.min == 0
        if shape == 0:
            if tilt_none:
                self.add("shape", EXACT, "point emitter, direction emitter +Z (third rotation row, 0x4daf9c..0x4db024)")
                return {"enabled": True, "shapeType": "Cone", "angle": 0.0, "radius": 0.0001,
                        "radiusThickness": 0.0, "arc": 2 * math.pi}
            return self._cone_shape(cone)
        if shape == 3:
            size = tuple(self.f(0x188 + 4 * i) * self.unit for i in range(3))
            out = {"enabled": True, "shapeType": "Box", "scale": list(size), "boxThickness": [0.0, 0.0, 0.0]}
            if hollow == 0.0:
                out["emitFrom"] = "Volume"
            else:
                out["emitFrom"] = "Shell"
                self.add("shape", APPROXIMATE, "box hollow %g%%: the source picks a face axis by int(3u) and an "
                         "offset 0.5*(h+(1-h)u) (0x4d80f4); Unity's shell thickness is a different law" %
                         (hollow * 100))
            if tilt_none:
                self.add("shape", EXACT, "box volume, uniform (0x4d80f4); direction +Z as Unity's Box")
            else:
                self.add("shape", APPROXIMATE, "box with a direction cone %s: Unity's Box emits along +Z only; "
                         "randomDirectionAmount is a different law" % self._cone_text(cone))
                out["randomDirectionAmount"] = min(1.0, max(abs(cone.min), abs(cone.max)) / 180.0)
            return out
        if shape == 1:
            plane = self.u(0x180)
            arc0, arc1 = self.f(0x194), self.f(0x198)
            # r = R*sqrt(h + (1-h)u) (0x4d7e6b..0x4d7f83): the inner radius is R*sqrt(h), and Unity's annulus
            # of thickness t starts at R*(1-t), so t = 1 - sqrt(h)
            out = {"enabled": True, "shapeType": "Cone", "angle": 0.0, "radius": radius,
                   "radiusThickness": 1.0 - math.sqrt(min(max(hollow, 0.0), 1.0)), "arc": math.radians(abs(arc1 - arc0)),
                   "rotation": [0.0, 0.0, math.radians(min(arc0, arc1))], "sourcePlane": {0: "YZ", 1: "XZ", 2: "XY"}.get(plane)}
            if not 0.0 <= hollow <= 1.0:
                self.add("shape", APPROXIMATE, "disc hollow %g%% is outside 0..100 (the source takes sqrt of "
                         "h + (1-h)u as is); clamped" % (hollow * 100))
            if plane == 2 and tilt_none:
                self.add("shape", EXACT, "disc / arc in XY, r = R*sqrt(h+(1-h)u) (0x4d7e96), direction +Z: a "
                         "Cone of angle 0 on the same disc, radiusThickness 1 - sqrt(h)", assumes=("U2",))
            elif tilt_none:
                self.add("shape", APPROXIMATE, "disc in the %s plane with direction +Z: Shuriken rotates the "
                         "direction with the shape, so the disc and +Z cannot both be kept" % out["sourcePlane"])
            else:
                self.add("shape", APPROXIMATE, "disc with a direction cone %s (shape and direction are "
                         "independent in the source, coupled in Shuriken)" % self._cone_text(cone))
            return out
        if shape == 2:
            polar0, polar1 = self.f(0x19C), self.f(0x1A0)
            out = {"enabled": True, "shapeType": "Sphere" if polar1 - polar0 >= 180 else "Hemisphere",
                   "radius": radius, "radiusThickness": 1.0 - hollow,
                   "sourcePolarBand": [polar0, polar1], "sourceAzimuth": [self.f(0x194), self.f(0x198)]}
            self.add("shape", APPROXIMATE, "sphere zone (0x4d7faf): positions on a polar band [%g, %g] deg with "
                     "the direction from the cone %s, independent of the position; Shuriken's sphere emits "
                     "radially, and its radius law is linear in radiusThickness, not sqrt" % (
                         polar0, polar1, self._cone_text(cone)))
            return out
        if shape == 8:
            self.add("shape", APPROXIMATE, "s_SphereTbl preset points (0x4d8521; entry clamp(rec 0x1b0, 4, 64), "
                     "order rec 0x1b8): needs a Mesh shape built from the eboot table, and Unity's vertex order "
                     "differs from the source order")
            return {"enabled": True, "shapeType": "Mesh", "meshSource": "s_SphereTbl",
                    "tableEntry": max(4, min(64, self.u(0x1B0))), "order": self.u(0x1B8),
                    "radius": radius, "hollowPercent": hollow * 100}
        self.add("shape", APPROXIMATE, "emitter shape %d is not used by the stage effects and is not read" % shape)
        return {"enabled": False, "sourceShape": shape}

    @staticmethod
    def _cone_text(cone):
        if cone.random:
            return "of %g..%g deg" % (cone.min, cone.max)
        return "of %g deg" % cone.min

    def _cone_shape(self, cone):
        """Point emitter with a random tilt (R11 C9: tilt = range rec 0x154 deg, azimuth 2*pi*u)."""
        if not cone.random:
            tilt = abs(cone.min) % 360.0
            tilt = 360.0 - tilt if tilt > 180 else tilt
            if tilt <= 90.0:
                self.add("shape", EXACT, "fixed tilt %g deg, uniform azimuth: a Cone of that angle emitting "
                         "from its edge" % tilt, assumes=("U2",))
                return {"enabled": True, "shapeType": "Cone", "angle": math.radians(tilt), "radius": 0.0001,
                        "radiusThickness": 0.0, "arc": 2 * math.pi}
            self.add("shape", APPROXIMATE, "fixed tilt %g deg exceeds the 90 deg Cone limit" % tilt)
            return {"enabled": True, "shapeType": "Cone", "angle": math.radians(90.0), "radius": 0.0001,
                    "radiusThickness": 0.0, "arc": 2 * math.pi, "sourceTilt": tilt}
        lo, hi = cone.min, cone.max
        top = min(90.0, max(abs(lo), abs(hi)))
        # source tilt is uniform in angle over [lo, hi] (folded at 0); a Cone filling its base disc puts
        # the tilt at angle * sqrt(u) in this reading, so the KS distance of the two tilt laws is reported.
        ks = _tilt_ks(lo, hi, top)
        self.add("shape", APPROXIMATE, "random tilt %g..%g deg uniform in angle; a Cone of %g deg samples "
                 "tilt ~ sqrt(u) (KS %.3f)%s" % (lo, hi, top, ks, "; tilts above 90 deg are lost"
                                                  if max(abs(lo), abs(hi)) > 90 else ""),
                 error="KS %.3f" % ks, assumes=("U2",))
        return {"enabled": True, "shapeType": "Cone", "angle": math.radians(top), "radius": 0.0001,
                "radiusThickness": 1.0, "arc": 2 * math.pi, "sourceTilt": [lo, hi]}

    # -- motion modules
    def _motion(self, main):
        out = {}
        mods = self._modifiers()
        unit = self.unit
        # radial speed rec 0x15a8 added once at spawn along (pos - emitter pos) (0x4db02c..0x4db1a2)
        radial = self.span(0x15A8)
        if (radial.min or radial.max) and self.u(0x17C) != 0:
            self.add("velocity", APPROXIMATE, "radial spawn speed %g..%g/frame (rec 0x15a8, added once at spawn, "
                     "0x4db0f4) is not Unity's per-frame radial velocity" % (radial.min, radial.max))
            out["velocityOverLifetime"] = {"enabled": True, "space": "Local",
                                           "radial": radial.curve(FPS * unit)}
        axis = tuple(self.f(0x15C0 + 4 * i) for i in range(3))
        if axis != (1.0, 1.0, 1.0):
            self.add("velocity", APPROXIMATE, "per-axis velocity scale %s (rec 0x15c0, 0x4dac90) has no Shuriken "
                     "module" % (axis,))
        # velocityscale curve (channel 0x107) multiplies the displacement only (0x4dd120)
        scale_curve = self.curves.get(0x107)
        if scale_curve is not None:
            fit = self._fit(scale_curve, "velocityscale")
            if fit is not None:
                vol = out.setdefault("velocityOverLifetime", {"enabled": True, "space": "Local"})
                vol["speedModifier"] = {"mode": "Curve", "multiplier": 1.0, "curve": fit.keys}
                self._curve_item("velocity", "velocityscale", fit, ("U8", "U4"))
        if "decay" in mods:
            out["limitVelocityOverLifetime"] = self._decay(mods)
        if "gravity" in mods:
            self._gravity(main, out, mods)
        if "wind" in mods:
            self._wind(out, mods)
        if "rand" in mods:
            period = self.f(0x138C)
            force = self.span(0x1390)
            amp = tuple(self.f(0x1380 + 4 * i) for i in range(3))
            out["noise"] = {"enabled": True, "separateAxes": True,
                            "strength": [abs(force.mean) * a * unit for a in amp],
                            "frequency": FPS / period if period > 0 else 1.0, "scrollSpeed": 0.0,
                            "damping": True, "octaveCount": 1, "quality": "High"}
            self.add("noise", APPROXIMATE, "rand modifier: Catmull-Rom wander through a new random key every "
                     "%g frames (0x4c2140, R11 C14) mapped to Noise; the spectrum and amplitude law differ" % period)
        if "mod4" in mods:
            self._collision(out)
        if "spin" in mods:
            out.setdefault("velocityOverLifetime", {"enabled": True, "space": "Local"})["orbital"] = {
                "axis": ("X", "Y", "Z")[min(self.u(0x12CC) & 0xFFFF, 2)], "sourceAngularVelocity": self.f(0x12E4)}
            self.add("velocity", APPROXIMATE, "spin modifier (0x4c0030, R11 C15 medium-low): orbit about axis rec "
                     "0x12cc with radius falloff; angle units unread; mapped to orbital velocity")
        for name in ("homing", "quake", "wrap_box"):
            if name in mods:
                self.add("modifier", APPROXIMATE, "%s modifier is not used by the stage effects and is not mapped"
                         % name)
        return out

    def _modifiers(self):
        flags = self.u(0x13E8)
        if flags >> len(efx.MODIFIERS):
            self.add("modifier", APPROXIMATE, "unproven modifier bits 0x%x" % flags)
        return {name for bit, name in enumerate(efx.MODIFIERS) if flags >> bit & 1}

    def _decay(self, mods):
        factor, add, extra = self.span(0x1234), self.span(0x124C), self.span(0x1264)
        k = factor.mean * (1.0 + extra.mean)
        limit = {"enabled": True, "limit": {"mode": "Constant", "constant": 0.0}, "separateAxes": False,
                 "dampen": max(0.0, min(1.0, 1.0 - k * k)), "sourceFactorPerFrame": k}
        if factor.random or extra.random:
            self.add("limitVelocity", APPROXIMATE, "random decay factor per particle (k = f*(1+e) with f %g..%g, "
                     "e %g..%g, 0x4bf750); the mean k = %g is used" % (factor.min, factor.max, extra.min,
                                                                      extra.max, k))
        elif add.min or add.max:
            self.add("limitVelocity", APPROXIMATE, "decay additive term a = %g..%g (v = v*k + a, 0x4bf940) is "
                     "not in LimitVelocity" % (add.min, add.max))
        else:
            self.add("limitVelocity", EXACT, "speed *= k^dt with k = %g (0x4bf940) as dampen 1-k^2" % k,
                     assumes=("U1",))
        if "wind" in mods:
            self.add("limitVelocity", APPROXIMATE, "wind is added to the position, outside the decayed speed "
                     "(0x4bfde0); Unity's dampen would also act on it")
        return limit

    def _gravity(self, main, out, mods):
        direction = tuple(float(v) for v in _vec(self.raw, 0x1280))
        force = self.span(0x128C)
        accumulate = bool(self.raw[0x127D] & 1)
        if accumulate:
            vector = direction                                  # not normalized (0x4bfd3d)
        else:
            length = math.sqrt(sum(v * v for v in direction))
            vector = tuple(v / length for v in direction) if length else (0.0, 0.0, 0.0)
        scale = FPS * FPS * self.unit
        curve = self.curves.get(0x118)
        on_y = vector[0] == 0.0 and vector[2] == 0.0
        if curve is None and on_y:
            lo, hi = sorted((-force.min * vector[1] * scale / UNITY_GRAVITY,
                             -force.max * vector[1] * scale / UNITY_GRAVITY))
            main["gravityModifier"] = ({"mode": "Constant", "constant": lo} if lo == hi else
                                       {"mode": "TwoConstants", "min": lo, "max": hi})
            self.add("force", EXACT, "%s gravity along %s, force %s/frame^2 (0x4bfc30) as gravityModifier with "
                     "g = 9.81" % ("accumulate" if accumulate else "steer", vector, self._span_text(force)),
                     assumes=("U6",) if force.random else ())
        else:
            fol = {"enabled": True, "space": "World" if main["simulationSpace"] == "World" else "Local",
                   "x": {"mode": "Constant", "constant": 0.0}, "y": {"mode": "Constant", "constant": 0.0},
                   "z": {"mode": "Constant", "constant": 0.0}}
            if curve is not None:
                fit = self._fit(curve, "gravity_force", length_scale=scale)
                if fit is not None:
                    for axis, v in zip("xyz", vector):
                        fol[axis] = {"mode": "Curve", "multiplier": v, "curve": fit.keys}
                    self._curve_item("force", "gravity_force", fit, ("U4",))
                    if force.random:
                        self.add("force", APPROXIMATE, "gravity_force curve with a random force range")
            else:
                for axis, v in zip("xyz", vector):
                    fol[axis] = {"mode": "Constant", "constant": float(force.mean * v * scale)}
                if force.random:
                    self.add("force", APPROXIMATE, "random gravity force off the Y axis: ForceOverLifetime would "
                             "draw each axis independently; the mean is used")
                else:
                    self.add("force", EXACT, "gravity along %s as a constant ForceOverLifetime" % (vector,))
            out["forceOverLifetime"] = fol
        if "decay" in mods:
            self.add("force", APPROXIMATE, "%s gravity with decay: the source decays the speed before adding "
                     "gravity%s; Unity damps the total velocity" % (
                         "accumulate" if accumulate else "steer",
                         " and keeps the accumulated drop outside the speed (0x4bfd3d)" if accumulate else ""))
        if main["simulationSpace"] == "Local":
            self.add("force", APPROXIMATE, "gravity acts in the emitter's space in the source (local simulation); "
                     "Unity gravity is world -Y")

    @staticmethod
    def _span_text(span):
        return "%g" % span.min if not span.random else "%g..%g" % (span.min, span.max)

    def _wind(self, out, mods):
        direction = tuple(float(v) for v in _vec(self.raw, 0x12A8))
        length = math.sqrt(sum(v * v for v in direction))
        unit = tuple(v / length for v in direction) if length else (0.0, 0.0, 0.0)
        force = self.f(0x12B4)
        vol = out.setdefault("velocityOverLifetime", {"enabled": True, "space": "Local"})
        vol["space"] = "World" if self.u(0x460) not in (1, 2) else "Local"
        curve = self.curves.get(0x119)
        if curve is not None:
            fit = self._fit(curve, "wind_force", length_scale=FPS * self.unit)
            if fit is not None:
                for axis, v in zip("xyz", unit):
                    vol[axis] = {"mode": "Curve", "multiplier": v, "curve": fit.keys}
                self._curve_item("velocity", "wind_force", fit, ("U4",))
        else:
            for axis, v in zip("xyz", unit):
                vol[axis] = {"mode": "Constant", "constant": force * v * FPS * self.unit}
            self.add("velocity", EXACT, "wind %g/frame along %s added to the position (0x4bfde0) as a constant "
                     "linear velocity" % (force, unit))
        if self.raw[0x12A5] & 1 or self.u(0x12B8):
            self.add("velocity", APPROXIMATE, "wind target rec 0x12a5 bit 0 / mode rec 0x12b8 adds the emitter "
                     "wind vector (0x4bfef5)")

    def _collision(self, out):
        flags = self.u(0x12FC)
        angles = tuple(self.f(0x130C + 4 * i) for i in range(3))
        point = tuple(self.f(0x1300 + 4 * i) * self.unit for i in range(3))
        kill = bool(flags & 0x400)
        out["collision"] = {"enabled": True, "type": "Planes", "sourcePlanePoint": list(point),
                            "sourcePlaneAnglesDeg": list(angles), "sourceFlags": flags,
                            "bounce": self.f(0x1318), "dampen": 1.0 - self.f(0x131C),
                            "lifetimeLoss": 1.0 if kill else 0.0,
                            "planeSpace": "Emitter" if flags & 0x200 else "World"}
        self.add("collision", APPROXIMATE, "plane collision (0x4c0fd0, R11 C13): %s; the plane needs a carrier "
                 "Transform and Unity's collision radius / bounce laws differ" % (
                     "kill on hit" if kill else "bounce n=%g t=%g" % (self.f(0x1318), self.f(0x131C))))

    # -- appearance: size, rotation, colour
    def _appearance(self, main):
        out = {}
        self._size(main, out)
        self._rotation(main, out)
        self._colour(main, out)
        return out

    def _fit(self, curve, label, length_scale=1.0):
        if curve.time_mode in (1, 2) and self.constant_life is not None and self.constant_life <= 0:
            self.add("curves", APPROXIMATE, "%s time mode %d with a particle life <= 0" % (label, curve.time_mode))
            return None
        try:
            return fit_curve(curve, life=self.constant_life, length_scale=length_scale, libc=self.libc,
                             endless=self.endless)
        # UnprovenLibcError subclasses ValueError (sifac_ps4_easing), so it has to be caught first
        except easing.UnprovenLibcError as error:
            self.add("curves", APPROXIMATE, "%s uses an elastic ease whose libc import 0x5ddd90 is unproven; "
                     "the curve is not compiled (%s)" % (label, error))
        except ValueError as error:
            if not curve.keys:
                self.add("curves", APPROXIMATE, "%s: %s" % (label, error))
            else:
                self.add("curves", IMPOSSIBLE, "%s time mode %d under a random lifetime (%g..%g frames; curve "
                         "length %g frames): %s" % (label, curve.time_mode, self.life.min, self.life.max,
                                                    float(curve.length), error))
        return None

    def _curve_item(self, module, label, fit, assumes):
        if fit.exact():
            self.add(module, EXACT, "%s curve as Hermite keys (%d keys; %s)" % (label, len(fit.keys),
                                                                               fit.describe()), assumes=assumes)
        else:
            self.add(module, APPROXIMATE, "%s curve: %s" % (label, fit.describe()), error=fit.error,
                     assumes=assumes)
        for note in fit.notes:
            self.add(module, APPROXIMATE, "%s: %s" % (label, note))

    def _size(self, main, out):
        """Size = (width, height, depth) * scale (0x4cc760). Each factor is a range rolled once per particle;
        a curve on its channel replaces the range base every frame and the stored roll is re-applied, so a
        percentage range stays a multiplier while an absolute one adds to the curve."""
        names = {"x": "width", "y": "height", "z": "depth"}
        spans = {"x": self.span(0x1514), "y": self.span(0x152C), "z": self.span(0x1544)}
        curves = {"x": self.curves.get(0x101), "y": self.curves.get(0x102), "z": self.curves.get(0x103)}
        scale_span, scale_curve = self.span(0x155C), self.curves.get(0x100)
        for name, span in [(names[a], spans[a]) for a in "xyz"] + [("scale", scale_span)]:
            if span.clamped:
                self.add("size", APPROXIMATE, "%s size clamp binds" % name)
        random_axes = [a for a in "xy" if spans[a].random]
        if scale_span.random and scale_curve is not None and not scale_span.range.flags & 1:
            self.add("size", APPROXIMATE, "an absolute random scale range adds to the scale curve (curve + var*r); "
                     "Shuriken multiplies a random start size by the curve")
        negative = [names[a] for a in "xyz" if spans[a].min < 0 or spans[a].max < 0] + (
            ["scale"] if scale_span.min < 0 or scale_span.max < 0 else [])
        if negative:
            self.add("size", EXACT, "negative %s kept as is: a mirrored particle" % ", ".join(negative),
                     assumes=("U12",))
        if all(curves[a] is None for a in "xyz") and scale_curve is None:
            main["startSize3D"] = True
            for axis in "xyz":
                main["startSize" + axis.upper()] = _product_span(spans[axis], scale_span, self.unit)
            if len(random_axes) + scale_span.random > 1:
                self.add("size", APPROXIMATE, "independent random draws for %s (separate rolls at 0x4da861.."
                         "0x4da9f6); Unity's 3D start size and a shared scale cannot keep them independent" %
                         ", ".join([names[a] for a in random_axes] + (["scale"] if scale_span.random else [])))
            elif random_axes or scale_span.random:
                self.add("size", EXACT, "one random size factor as TwoConstants", assumes=("U6",))
            return
        fits = {a: self._fit(curves[a], names[a], length_scale=self.unit) for a in "xyz" if curves[a] is not None}
        scale_fit = self._fit(scale_curve, "scale") if scale_curve is not None else None
        if any(f is None for f in fits.values()) or (scale_curve is not None and scale_fit is None):
            return
        sol = {"enabled": True, "separateAxes": True}
        for axis in "xyz":
            fit = fits.get(axis)
            base = spans[axis].base * self.unit
            if fit is not None and scale_fit is not None:
                values = [a * b for a, b in zip(fit.values, scale_fit.values)]
                times, error = fit_gradient([values], max_keys=64)
                sol[axis] = {"mode": "Curve", "multiplier": 1.0, "curve": _linear_keys(times, values)}
                self.add("size", APPROXIMATE if error > CURVE_TOLERANCE * max(1.0, max(map(abs, values))) else EXACT,
                         "%s x scale is a product of two curves: %d linear keys, max error %.3g" % (
                             names[axis], len(times), error), error=error)
            elif fit is not None:
                sol[axis] = {"mode": "Curve", "multiplier": float(scale_span.base), "curve": fit.keys}
                self._curve_item("size", names[axis], fit, ("U4",))
            elif scale_fit is not None:
                sol[axis] = {"mode": "Curve", "multiplier": base, "curve": scale_fit.keys}
            else:
                sol[axis] = {"mode": "Constant", "constant": base * float(scale_span.base)}
            if spans[axis].random and axis in "xy":
                if fit is not None and not spans[axis].range.flags & 1:
                    self.add("size", APPROXIMATE, "an absolute random %s range adds to its curve (curve + var*r)"
                             % names[axis])
        if scale_fit is not None and not fits:
            self._curve_item("size", "scale", scale_fit, ("U4",))
        negative_curves = [label for label, fit in [(names[a], fits.get(a)) for a in "xyz"] + [("scale", scale_fit)]
                           if fit is not None and min(fit.values) < 0]
        if negative_curves:
            self.add("size", EXACT, "negative values on the %s curve(s) kept as is: a mirrored particle" %
                     ", ".join(negative_curves), assumes=("U12",))
        out["sizeOverLifetime"] = sol
        main["startSize3D"] = False
        main["startSize"] = self._multiplier_span(scale_span)
        if random_axes:
            self.add("size", APPROXIMATE, "random %s with size curves: Shuriken has one uniform random start "
                     "size, so per-axis rolls are lost" % ", ".join(names[a] for a in random_axes))

    @staticmethod
    def _multiplier_span(span):
        if not span.random:
            return {"mode": "Constant", "constant": 1.0}
        base = span.base or 1.0
        return {"mode": "TwoConstants", "min": span.min / base, "max": span.max / base}

    def _rotation(self, main, out):
        """Rotation per axis (spawn 0x4d9e2f..0x4da555; r15 = particle + 0x170):

        - start angle ranges rec 0x143c / 0x1454 / 0x146c (X / Y / Z, deg) -> p+0x1fc / 0x200 / 0x204
          (0x4d9e2f, 0x4d9fda, 0x4da15c), all three times the deg-to-rad constant 0x636a20 (0x4da23f);
        - spin ranges rec 0x1484 / 0x149c / 0x14b4 -> p+0x208 / 0x220 / 0x238 (0x4da2f8, 0x4da38e,
          0x4da421), rolled lazily like every range (base, stored roll, flags);
        - rec 0x1438 bits 0x8000 / 0x10000 / 0x20000 negate the X / Y / Z spin with probability 1/2
          (u > 0.5 at 0x636a14; 0x4da484..0x4da555);
        - channels 0x108 / 0x109 / 0x10a (rotationvelocity_x/y/z) replace the spin bases p+0x208 / 0x220 /
          0x238 every frame (jump table 0x638e50 from 0x4dd664; 0x4dd72e, 0x4dd74f, 0x4dd770); 0x10b
          writes the separate scalar p+0x28c (0x4dd791), taken as a multiplier of the spin as ModTools'
          0540 cracker reader takes it.

        Spin units (deg/s) and the sign convention come from that reader, not the eboot (U11). The
        order in which the source composes the X / Y / Z angles is unread, so any X or Y rotation is
        mapped to Shuriken's 3D start rotation and separate-axes rotation over lifetime as approximate.
        """
        deg = math.pi / 180.0
        starts = {axis: self.span(rec) for axis, rec in zip("xyz", (0x143C, 0x1454, 0x146C))}
        spins = {axis: self.span(rec) for axis, rec in zip("xyz", (0x1484, 0x149C, 0x14B4))}
        base_curves = {axis: self.curves.get(ch) for axis, ch in zip("xyz", (0x108, 0x109, 0x10A))}
        multiplier = self.curves.get(0x10B)
        angle_curves = [ch for ch in (0x115, 0x116, 0x117) if ch in self.curves]
        flags = self.u(0x1438)
        moving = {a: bool(spins[a].min or spins[a].max) or base_curves[a] is not None for a in "xyz"}
        tilted = {a: bool(starts[a].min or starts[a].max) for a in "xyz"}
        three_d = any(moving[a] or tilted[a] for a in "xy")
        used = any(moving.values()) or any(tilted.values()) or multiplier is not None or bool(angle_curves)
        if three_d:
            main["startRotation3D"] = True
            for axis in "xyz":
                main["startRotation" + axis.upper()] = starts[axis].curve(deg)
        else:
            main["startRotation"] = starts["z"].curve(deg)
        if not used:
            return
        unread = flags & ~0x38003
        if unread:
            self.add("rotation", APPROXIMATE, "rotation flag bits 0x%x (rec 0x1438 = 0x%x) are unread (0x3 is the "
                     "flag set the 0540 cracker reader accepts; 0x38000 are the random spin signs)" % (unread, flags))
        for axis, bit, where in (("x", 0x8000, "0x4da494..0x4da4cb"), ("y", 0x10000, "0x4da4d6..0x4da510"),
                                 ("z", 0x20000, "0x4da51b..0x4da555")):
            if flags & bit and (moving[axis] or multiplier is not None and axis == "z"):
                self.add("rotation", APPROXIMATE, "random %s spin sign (rec 0x1438 bit 0x%x, %s): the spin is negated "
                         "for half the particles; Shuriken has no random sign" % (axis.upper(), bit, where))
        multiplier_fit = self._fit(multiplier, "rotationvelocity") if multiplier is not None else None
        if multiplier_fit is not None:
            self._curve_item("rotation", "rotationvelocity", multiplier_fit, ("U4", "U11"))
            if three_d:
                self.add("rotation", APPROXIMATE, "rotationvelocity (0x10b, the scalar p+0x28c) is taken to scale "
                         "every spin axis; which axes it scales is unread")
        rol = {"enabled": True, "separateAxes": three_d}
        for axis in ("xyz" if three_d else "z"):
            rol[axis] = self._spin_axis(axis, spins[axis], base_curves[axis], multiplier_fit)
        if three_d:
            self.add("rotation", APPROXIMATE, "3D rotation: start X %s / Y %s / Z %s deg (rec 0x143c at 0x4d9e2f, "
                     "rec 0x1454 at 0x4d9fda, rec 0x146c at 0x4da15c) and spin X %s / Y %s / Z %s (rec 0x1484 at "
                     "0x4da2f8, rec 0x149c at 0x4da38e, rec 0x14b4 at 0x4da421)%s as startRotation3D and a "
                     "separate-axes rotationOverLifetime; the order in which the source composes the three angles "
                     "and how draw mode %d applies X / Y are unread" % (
                         self._span_text(starts["x"]), self._span_text(starts["y"]), self._span_text(starts["z"]),
                         self._span_text(spins["x"]), self._span_text(spins["y"]), self._span_text(spins["z"]),
                         "".join(" with the %s curve" % efx.CHANNELS[ch] for ch in (0x108, 0x109)
                                 if ch in self.curves), self.draw), assumes=("U6", "U11"))
        elif not unread and base_curves["z"] is None and multiplier is None:
            self.add("rotation", EXACT, "start roll and constant spin speed", assumes=("U6", "U11"))
        for channel in angle_curves:
            self.add("rotation", APPROXIMATE, "%s curve (an absolute angle; 0x%x derives a spin from its per-frame "
                     "change) is not mapped" % (efx.CHANNELS[channel],
                                                {0x115: 0x4dd866, 0x116: 0x4dd8ab, 0x117: 0x4dd8f0}[channel]))
        out["rotationOverLifetime"] = rol

    def _spin_axis(self, axis, spin, base_curve, multiplier_fit):
        """The Shuriken spin of one axis: the range, or the 0x108..0x10a curve that replaces its base,
        times the rotationvelocity multiplier curve when there is one."""
        deg = math.pi / 180.0
        label = efx.CHANNELS[0x108 + "xyz".index(axis)]
        fit = self._fit(base_curve, label, length_scale=deg) if base_curve is not None else None
        if fit is None:
            if multiplier_fit is None:
                return spin.curve(deg)
            if spin.random:
                self.add("rotation", APPROXIMATE, "random %s spin speed times the rotationvelocity curve: Shuriken "
                         "has no random multiplier on a single curve; the mean is used" % axis.upper())
            return {"mode": "Curve", "multiplier": float(spin.mean) * deg, "curve": multiplier_fit.keys}
        if multiplier_fit is not None:
            values = [a * b for a, b in zip(fit.values, multiplier_fit.values)]
            times, error = fit_gradient([values], max_keys=64)
            exact = error <= CURVE_TOLERANCE * max(1.0, max(map(abs, values)))
            self.add("rotation", EXACT if exact else APPROXIMATE, "%s x rotationvelocity is a product of two "
                     "curves: %d linear keys, max error %.3g" % (label, len(times), error),
                     error=None if exact else error, assumes=("U4", "U11"))
            value = {"mode": "Curve", "multiplier": 1.0, "curve": _linear_keys(times, values)}
        else:
            self._curve_item("rotation", label, fit, ("U4", "U11"))
            value = {"mode": "Curve", "multiplier": 1.0, "curve": fit.keys}
        if spin.random:
            self.add("rotation", APPROXIMATE, "the %s spin range (rec 0x%x) rolls on top of its %s curve (%s); "
                     "Shuriken has no per-particle roll on one curve, so the roll is dropped" % (
                         axis.upper(), {"x": 0x1484, "y": 0x149C, "z": 0x14B4}[axis], label,
                         "a percentage multiplier" if spin.range.flags & 1 else "an absolute addend"))
        return value

    def _colour(self, main, out):
        """Base RGB rec 0x4d4/0x4d8/0x4dc and alpha range rec 0x4ec (spawn 0x4d9551..0x4d966c). The alpha
        curve writes the alpha range base p+0x2d0 (spawn stores rec 0x4ec there at 0x4d9575, the 0x300
        channel writes it per frame), so it replaces the base; for RGB curves that is assumed."""
        rgb = [self.f(0x4D4 + 4 * i) for i in range(3)]
        rgb2 = [self.f(0x4E0 + 4 * i) for i in range(3)]
        alpha = self.span(0x4EC)
        mode, second = self.u(0x528), self.u(0x530)
        curves = {ch: self.curves[ch] for ch in range(0x300, 0x30C) if ch in self.curves}
        if alpha.clamped:
            self.add("colour", APPROXIMATE, "alpha clamp binds")
        if second:
            self.add("colour", APPROXIMATE, "second colour block (rec 0x530 = %d, mode rec 0x534 = %d, 0x4d98cd) "
                     "is unread" % (second, self.u(0x534)))
        if mode in (1, 3) or mode > 4:
            self.add("colour", APPROXIMATE, "colour mode rec 0x528 = %d is not interpreted (mode 1 copies both "
                     "colours at 0x4d987e; mode 3 has no spawn branch)" % mode)
        for channel in (0x301, 0x305, 0x306, 0x307, 0x308, 0x309, 0x30A, 0x30B):
            if channel in curves:
                self.add("colour", APPROXIMATE, "%s curve semantics are unread; %s" % (
                    efx.CHANNELS[channel], "folded into RGB as a multiplier" if channel in (0x301, 0x305, 0x306)
                    else "ignored"))
        rgb_curves = {i: curves[ch] for ch, i in _COLOUR_RGB.items() if ch in curves}
        multipliers = [curves[ch] for ch in (0x301, 0x305, 0x306) if ch in curves]
        alpha_curve = curves.get(0x300)
        start = {"mode": "Color", "color": rgb + [1.0]}
        base_rgb = rgb
        if mode == 4:
            # One random u = r/32768 in [0, 1) at spawn, passed straight to the curve evaluator 0x4bccb0 for
            # every color_r/g/b curve (0x4d99a9..0x4d99dc): no curve_time, so the time mode, the length and
            # the particle life play no part.
            try:
                raw = {i: _raw_curve_values(c, self.libc) for i, c in rgb_curves.items()}
            except ValueError as error:          # UnprovenLibcError included
                self.add("colour", APPROXIMATE, "colour mode 4: a color_r/g/b curve cannot be evaluated (%s); "
                         "the base colour is used" % error)
                raw = None
            if raw is not None:
                channels = [raw[i][0] if i in raw else [rgb[i]] * SAMPLES for i in range(3)]
                times, error = fit_gradient(channels)
                start = {"mode": "RandomColor", "gradient": _gradient(times, channels, [1.0] * SAMPLES)}
                self.add("colour", APPROXIMATE if error > GRADIENT_TOLERANCE else EXACT,
                         "colour mode 4: RGB of the color_r/g/b curves at one raw curve time u in [0, 1) drawn at "
                         "spawn (0x4d99a9..0x4d99dc, whatever the time mode) as a RandomColor gradient (%d keys, "
                         "max error %.3g)" % (len(times), error), assumes=("U5",))
                for i, (_, notes) in sorted(raw.items()):
                    for note in notes:
                        self.add("colour", APPROXIMATE, "%s: %s" % (efx.CHANNELS[0x302 + i], note))
            if rgb_curves:
                self.add("colour", APPROXIMATE, "colour mode 4 is taken as spawn-only: whether the per-frame "
                         "update also applies color_r/g/b over age is unread (0x4dd120 colour block)")
            rgb_curves, base_rgb = {}, [1.0, 1.0, 1.0]
        elif mode == 2:
            start = {"mode": "TwoColors", "min": rgb + [1.0], "max": rgb2 + [1.0]}
            self.add("colour", EXACT, "colour mode 2: one random lerp between the rec 0x4d4 and rec 0x4e0 colours "
                     "(0x4d9a27)", assumes=("U5",))
            base_rgb = [1.0, 1.0, 1.0]
            if rgb_curves:
                self.add("colour", APPROXIMATE, "random two-colour start with RGB curves: composition unread")
        # lifetime channels
        fits = {i: self._fit(c, efx.CHANNELS[0x302 + i]) for i, c in rgb_curves.items()}
        alpha_fit = self._fit(alpha_curve, "alpha") if alpha_curve is not None else None
        multiplier_fits = [self._fit(c, efx.CHANNELS[c.channel]) for c in multipliers]
        if any(f is None for f in fits.values()) or (alpha_curve is not None and alpha_fit is None) or \
                any(f is None for f in multiplier_fits):
            main["startColor"] = start           # the failed curve is ledgered by _fit
            return
        lifetime = bool(fits or multiplier_fits or alpha_fit)
        alpha_random = alpha.random and not (alpha_fit is not None and not alpha.range.flags & 1)
        if alpha.random and not alpha_random:
            self.add("colour", APPROXIMATE, "an absolute random alpha range adds to the alpha curve (curve + "
                     "var*r); Shuriken multiplies")
        if not lifetime:
            if start["mode"] == "Color":
                start["color"][3] = alpha.min
                if alpha.random:
                    start = {"mode": "TwoColors", "min": rgb + [alpha.min], "max": rgb + [alpha.max]}
                    self.add("colour", EXACT, "constant colour with a random alpha as TwoColors", assumes=("U5",))
            elif start["mode"] == "TwoColors":
                start["min"][3] = start["max"][3] = alpha.min
                if alpha.random:
                    self.add("colour", APPROXIMATE, "random alpha with a random two-colour start: Unity draws one "
                             "random value for both")
            else:
                for key in start["gradient"]["alphaKeys"]:
                    key["alpha"] = alpha.min
                if alpha.random:
                    self.add("colour", APPROXIMATE, "random alpha with a random-colour start")
            main["startColor"] = start
            self._hdr(base_rgb + [alpha.max], min(base_rgb + [alpha.min]))
            return
        channels = []
        for i in range(3):
            values = fits[i].values if i in fits else [base_rgb[i]] * SAMPLES
            for m in multiplier_fits:
                values = [v * w for v, w in zip(values, m.values)]
            channels.append(values)
        alphas = alpha_fit.values if alpha_fit is not None else [alpha.base] * SAMPLES
        times, error = fit_gradient(channels)
        alpha_times, alpha_error = fit_gradient([alphas])
        out["colorOverLifetime"] = {"enabled": True, "color": {"mode": "Gradient", "gradient": _gradient(
            times, channels, alphas, alpha_times)}}
        if start["mode"] == "Color":
            start = {"mode": "Color", "color": [1.0, 1.0, 1.0, 1.0]}
        if alpha_random:
            scale = alpha.base or 1.0
            if start["mode"] == "Color":
                start = {"mode": "TwoColors", "min": [1.0, 1.0, 1.0, alpha.min / scale],
                         "max": [1.0, 1.0, 1.0, alpha.max / scale]}
                self.add("colour", EXACT, "random alpha as a TwoColors multiplier on the alpha gradient",
                         assumes=("U5",))
            else:
                self.add("colour", APPROXIMATE, "random alpha with a random colour start")
        main["startColor"] = start
        if fits or multiplier_fits:
            self.add("colour", EXACT if error <= GRADIENT_TOLERANCE else APPROXIMATE,
                     "colour over lifetime as a %d-key linear Gradient (max error %.3g)" % (len(times), error),
                     error=None if error <= GRADIENT_TOLERANCE else error, assumes=("U7",))
        if alpha_fit is not None:
            self.add("colour", EXACT if alpha_error <= GRADIENT_TOLERANCE else APPROXIMATE,
                     "alpha over lifetime as a %d-key linear Gradient (max error %.3g)" % (
                         len(alpha_times), alpha_error),
                     error=None if alpha_error <= GRADIENT_TOLERANCE else alpha_error, assumes=("U7",))
        for fit in list(fits.values()) + multiplier_fits + ([alpha_fit] if alpha_fit else []):
            for note in fit.notes:
                self.add("colour", APPROXIMATE, note)
        if fits and any(abs(base_rgb[i] - 1.0) > 1e-6 for i in fits):
            self.add("colour", APPROXIMATE, "an RGB curve on a non-white base colour %s: replace or multiply is "
                     "unread (replace assumed, as alpha and size curves replace their range base)" % (base_rgb,))
        self._hdr([max(c) for c in channels] + [max(alphas)], min(min(c) for c in channels + [alphas]))

    def _hdr(self, highs, low):
        if max(highs) > 1.0 + 1e-6:
            self.add("colour", APPROXIMATE, "colour above 1.0 (max %.3g) clamps in Color32 vertex colour" %
                     max(highs))
        if low < -1e-6:
            self.add("colour", APPROXIMATE, "negative colour (min %.3g) clamps to 0" % low)

    # -- renderer and material
    def _renderer(self):
        draw, sub = self.draw, self.sub
        if draw == 0:
            if self.node.children:
                self.add("renderer", APPROXIMATE, "null spawner (draw mode 0, 0x50dc00): whether its %d children "
                         "spawn per particle (SubEmitters) or once per emitter is unread (judge plan step 1)"
                         % len(self.node.children))
            else:
                self.add("renderer", EXACT, "null node draws nothing")
            return {"enabled": False, "renderMode": "None"}
        if draw == 1:
            self.add("renderer", IMPOSSIBLE, "ring / tube mesh (0x511a20) with ring_* curves: no Shuriken render "
                     "mode; stays on the server-baked ring path")
            return {"enabled": False, "renderMode": "RingTube", "segments": self.u(0x16A4), "rings": self.u(0x16A8)}
        if draw == 5:
            out = {"enabled": True, "renderMode": "Mesh", "meshSource": [r.name for r in self.effect.resources
                                                                         if r.kind == "model"]}
            if 0x10C in self.curves:
                self.add("renderer", IMPOSSIBLE, "model particle with model animation (modelanimprog, 0x4cc580)")
            else:
                self.add("renderer", APPROXIMATE, "model particle (0x50b490) as Mesh render mode: the mesh is not "
                         "converted here and the model material's depth / cull path is unread (R11)")
            return out
        if draw == 6:
            self.add("renderer", APPROXIMATE, "draw mode 6 (0x516480, not analysed; likely a trail) mapped to the "
                     "Trail module")
            return {"enabled": True, "renderMode": "Billboard", "trails": {"enabled": True}}
        if draw in (3, 4) and sub != 1:
            if draw == 3:
                self.add("renderer", EXACT, "camera-facing billboard (draw 3, rec 0x478 != 1)")
                return {"enabled": True, "renderMode": "Billboard", "alignment": "View"}
            return self._stretch()
        if draw == 2 or (draw in (3, 4) and sub == 1):
            plane = self.u(0x468)
            out = {"enabled": True, "renderMode": "Billboard", "alignment": "Local",
                   "sourcePlane": {0: "YZ", 1: "XZ", 2: "XY"}.get(plane)}
            if draw != 2:
                self.add("renderer", APPROXIMATE, "oriented quad with the camera rotation applied (draw %d, rec "
                         "0x478 == 1, 0x5106c1)" % draw)
            elif plane == 2:
                self.add("renderer", EXACT, "oriented quad in the particle XY plane (0x510450) as Local alignment",
                         assumes=("U10",))
            else:
                out["renderMode"] = "HorizontalBillboard" if plane == 1 else "Billboard"
                self.add("renderer", APPROXIMATE, "oriented quad in the %s plane: Unity's horizontal billboard lies "
                         "in world XZ, not the particle's plane" % out["sourcePlane"])
            return out
        self.add("renderer", APPROXIMATE, "draw mode %d is not read" % draw)
        return {"enabled": False, "renderMode": "Unknown"}

    def _stretch(self):
        by_speed = bool(self.u(4) & 0x80000)
        low, high = self.f(0x160C), self.f(0x1610)
        out = {"enabled": True, "renderMode": "Stretch", "cameraVelocityScale": 0.0}
        if by_speed:
            out.update({"lengthScale": 0.0, "velocityScale": 1.0 / FPS})
            self.add("renderer", EXACT if low <= 0 else APPROXIMATE,
                     "stretched billboard, length = height * |delta| * scalebymovement / dt (rec+4 bit 19, "
                     "0x50ed1c..0x50ed37) as velocityScale%s" % (
                         "" if low <= 0 else "; minimum length %g (rec 0x160c) is not expressible" % low),
                     assumes=("U9",))
            self.add("renderer", APPROXIMATE, "velocityScale multiplies |v| by a constant; the source multiplies "
                     "it by the particle height, so the length is exact only for a constant height")
        else:
            out.update({"lengthScale": 1.0, "velocityScale": 0.0})
            self.add("renderer", EXACT if low <= 0 else APPROXIMATE,
                     "stretched billboard, length = particle height (rec+4 bit 19 clear, 0x50ebb7)%s" % (
                         "" if low <= 0 else "; minimum length %g (rec 0x160c) is not expressible" % low),
                     assumes=("U9",))
        if self.u(0x15D8) != 1:
            self.add("renderer", APPROXIMATE, "stretch direction from the rotation angles (rec 0x15d8 = %d, "
                     "0x4e2890), not the velocity" % self.u(0x15D8))
        if high < 1e4:
            self.add("renderer", APPROXIMATE, "maximum stretch length %g (rec 0x1610)" % high)
        return out

    def _material(self):
        preset = self.u(0x588)
        out = {"shader": "AS/General/Transparent", "keywords": ["_VERTEX_COLOR_ON"], "renderQueue": 3000,
               "_TintColor": [1.0, 1.0, 1.0, 1.0], "blendPreset": preset}
        depth = self.u(4)
        out["_ZTestMode"] = 4 if depth & 0x1000000 else 8          # LEqual / Always (0x511568..0x511579)
        out["_ZWriteParam"] = 1 if depth & 0x2000000 else 0       # 0x511580..0x51158d
        cull = self.u(0x15DC)
        out["_CullMode"] = {2: 2, 3: 1}.get(cull, 0)              # table 0x637064 -> 0x63e038; front face CW
        if cull in (2, 3):
            self.add("material", APPROXIMATE, "culling rec 0x15dc = %d (front face CW) depends on the axis "
                     "conversion the carrier applies" % cull)
        if preset in _BLENDS:
            out["_BlendSrc"], out["_BlendDst"] = _BLENDS[preset]
            if preset in _BM_BLENDS:
                self.add("material", APPROXIMATE, "blend %d selects the '_bm' effect pixel shader (0x4cfdea), whose "
                         "output is unread; the blend factors match" % preset)
            else:
                self.add("material", EXACT, "blend preset %d (0x92d180) as _BlendSrc %d / _BlendDst %d" % (
                    preset, out["_BlendSrc"], out["_BlendDst"]))
        elif preset in _REVSUB:
            out["_BlendSrc"], out["_BlendDst"] = (5, 1) if preset == 3 else (1, 1)
            self.add("material", IMPOSSIBLE, "blend %d needs BlendOp RevSub (%s); AS/General/Transparent has a fixed "
                     "Add" % (preset, _REVSUB[preset]))
        else:
            self.add("material", IMPOSSIBLE, "blend preset %d is past the end of the preset table (0..13)" % preset)
        if self.u(0x1854) & 8:
            self.add("material", IMPOSSIBLE, "alpha test (rec 0x1854 bit 3, func %d ref %d in the effect pixel "
                     "shader, R11 C4) has no cutoff in the stock shader" % (self.raw[0x17D8], self.raw[0x17D9]))
        return out

    def _textures(self, out):
        slots = self.node.texture_slots()
        result = []
        for slot, index in slots:
            base = efx.TEXTURE_SLOT_BASE + slot * efx.TEXTURE_SLOT_SIZE
            columns, rows, mode, rate = struct.unpack_from("<4I", self.raw, base + 0x14)
            resource = self.effect.resources[index] if 0 <= index < len(self.effect.resources) else None
            result.append({"slot": slot, "resource": index, "name": resource.name if resource else None,
                           "columns": columns, "rows": rows, "animationMode": mode, "rate": rate})
        if len(slots) > 1:
            self.add("texture", APPROXIMATE, "%d active texture slots; the stock shader samples one" % len(slots))
        if slots:
            first = result[0]
            tiles = first["columns"] * first["rows"]
            if tiles > 1:
                tsa = {"enabled": True, "numTilesX": first["columns"], "numTilesY": first["rows"],
                       "sourceMode": first["animationMode"], "sourceRate": first["rate"]}
                if first["animationMode"] == 2:
                    tsa.update({"timeMode": "FPS", "fps": first["rate"]})
                    self.add("texture", APPROXIMATE, "flipbook mode 2 at %d fps runs on the emitter's 60 Hz clock "
                             "(ModTools' cracker reader); Unity's FPS mode runs on particle age" % first["rate"])
                else:
                    self.add("texture", APPROXIMATE, "flipbook mode %d over %dx%d tiles is unread" % (
                        first["animationMode"], first["columns"], first["rows"]))
                out["textureSheetAnimation"] = tsa
        if any(ch in self.curves for ch in _UV_CHANNELS):
            names = sorted(efx.CHANNELS[ch] for ch in self.curves if ch in _UV_CHANNELS)
            self.add("texture", IMPOSSIBLE, "UV curves %s: no per-particle UV offset / scale / rotation in "
                     "Shuriken on the stock shader" % ", ".join(names))
        return result

    def _hierarchy(self):
        if self.parent is not None:
            self.add("hierarchy", APPROXIMATE, "child of node %d: the source ticks child emitters from each parent "
                     "particle (0x4bce10 / 0x4d4a60 in 0x4dd120); whether that makes them per-particle "
                     "SubEmitters or one emitter per node is unread (judge plan step 1)" % self.parent)
        if self.node.children and self.draw != 0:
            self.add("hierarchy", APPROXIMATE, "drawing node with %d child emitter(s): child spawning rule unread"
                     % len(self.node.children))

    def _sub_emitters(self):
        if not self.node.children:
            return None
        return {"candidates": [], "trigger": "Birth", "status": "unverified: per-particle vs once per emitter"}

    def _channels(self):
        for channel in _UV_CHANNELS:
            curve = self.curves.get(channel)
            if curve is not None and _absolute_time(curve) and self.life.random:
                self.add("curves", IMPOSSIBLE, "%s time mode %d under a random lifetime" % (
                    efx.CHANNELS[channel], curve.time_mode))
        handled = set(_UV_CHANNELS) | set(range(0x300, 0x30C)) | {0x100, 0x101, 0x102, 0x103, 0x107, 0x10B, 0x10C,
                                                                    0x118, 0x119, 0x108, 0x109, 0x10A, 0x115,
                                                                    0x116, 0x117}
        ring = set(range(0x10D, 0x114))
        for channel, curve in self.curves.items():
            name = efx.CHANNELS.get(channel, "0x%x" % channel)
            if channel in handled:
                continue
            if channel in ring:
                if self.draw != 1:
                    self.add("curves", APPROXIMATE, "%s curve outside a ring node is ignored" % name)
                continue
            if channel in _EMITTER_CHANNELS or channel in _NODE_TRANSFORM:
                continue
            if _absolute_time(curve) and self.life.random:
                self.add("curves", IMPOSSIBLE, "%s time mode %d under a random lifetime (%g..%g frames)" % (
                    name, curve.time_mode, self.life.min, self.life.max))
            self.add("curves", APPROXIMATE, "%s curve is not mapped" % name)


def source_spawns(rate, ticks):
    """Running particle totals of the source emitter after each of ``ticks`` ticks, in f32 with a frame
    factor of 1: tick 0 seeds acc = ceil(R) - R (0x4d5ea9), every tick adds R (0x4d5f9b) and spawns
    floor(acc) once acc >= 1 (0x4d5fb5..0x4d5fda)."""
    rate, one = F(rate), F(1.0)
    acc, total, out = F(math.ceil(float(rate))) - rate, 0, []
    for _ in range(ticks):
        acc = F(acc + max(rate, F(0.0)))
        if acc >= one:
            n = math.floor(float(acc))
            acc = F(acc - F(n))
            total += n
        out.append(total)
    return out


def _absolute_time(curve):
    """Time mode 1 / 2 with a length > 0: curve time on an absolute age base (0x4c1ddb..0x4c1e34)."""
    return curve.time_mode in (1, 2) and float(curve.length) > 0


def _tilt_ks(lo, hi, top):
    """KS distance between the source tilt law (uniform in angle on [lo, hi], folded to [0, 180]) and a
    Cone of angle ``top`` read as tilt = top * sqrt(u)."""
    source = np.linspace(lo, hi, 4097)
    source = np.abs(np.mod(source + 180.0, 360.0) - 180.0)
    grid = np.linspace(0.0, 180.0, 1801)
    source_cdf = np.searchsorted(np.sort(source), grid, side="right") / source.size
    cone_cdf = np.clip((grid / top) ** 2, 0.0, 1.0) if top > 0 else np.ones_like(grid)
    return float(np.max(np.abs(source_cdf - cone_cdf)))


def _product_span(span, scale, unit):
    if not span.random and not scale.random:
        return {"mode": "Constant", "constant": span.min * scale.min * unit}
    values = sorted(a * b * unit for a in (span.min, span.max) for b in (scale.min, scale.max))
    return {"mode": "TwoConstants", "min": values[0], "max": values[-1]}


def _linear_keys(times, values):
    grid = np.linspace(0.0, 1.0, SAMPLES)
    sampled = np.interp(times, grid, values)
    keys = []
    for i, (t, v) in enumerate(zip(times, sampled)):
        left = (v - sampled[i - 1]) / (t - times[i - 1]) if i else None
        right = (sampled[i + 1] - v) / (times[i + 1] - t) if i + 1 < len(times) else None
        keys.append({"time": float(t), "value": float(v), "inSlope": float(left if left is not None else right or 0),
                     "outSlope": float(right if right is not None else left or 0)})
    return keys


def _gradient(times, channels, alphas, alpha_times=None):
    grid = np.linspace(0.0, 1.0, SAMPLES)
    colour = [{"time": float(t), "color": [float(np.clip(np.interp(t, grid, c), 0.0, 1.0)) for c in channels]}
              for t in times]
    alpha_times = alpha_times or [0.0, 1.0]
    alpha = [{"time": float(t), "alpha": float(np.clip(np.interp(t, grid, alphas), 0.0, 1.0))} for t in alpha_times]
    return {"mode": "Blend", "colorKeys": colour, "alphaKeys": alpha}


# ---------------------------------------------------------------------- emitter-level curves
def _emitter_curves(node, emitter, ledger, libc=None):
    """Group 0 (emission) and group 4 (node transform) curves, as carrier / emission metadata in seconds.

    A curve that cannot be compiled (an elastic ease without the libc stand-in, or no keys) is ledgered
    on the node and returned with ``compiled`` False; it never aborts the effect.
    """
    out = []
    for curve in node.curves:
        group = curve.channel >> 8
        if group not in (0, 4):
            continue
        name = curve.channel_name or "0x%x" % curve.channel
        mode, length = curve.time_mode, float(curve.length)
        entry = {"channel": name, "timeMode": mode}
        try:
            pieces, notes, _ = efx_pieces(curve.keys, libc=libc)
        except easing.UnprovenLibcError as error:
            entry.update({"compiled": False, "notes": [str(error)]})
            out.append(entry)
            ledger.add("carrier" if group == 4 else "emission", APPROXIMATE, "%s curve uses an elastic ease whose "
                       "libc import 0x5ddd90 is unproven; it is not compiled (%s)" % (name, error))
            continue
        except ValueError as error:
            entry.update({"compiled": False, "notes": [str(error)]})
            out.append(entry)
            ledger.add("carrier" if group == 4 else "emission", APPROXIMATE, "%s: %s" % (name, error))
            continue
        entry["compiled"] = True
        if mode == 1 and length > 0:
            keys, jumps = pieces_to_keys(_map_pieces(pieces, length / FPS), end=length / FPS)
            entry.update({"keysSeconds": keys, "loop": False, "holdAfter": True})
        elif mode == 2 and length > 0:
            keys, jumps = pieces_to_keys(_map_pieces(pieces, length / FPS), end=length / FPS)
            entry.update({"keysSeconds": keys, "loop": True})
        elif mode == 0 and emitter["class"] == "finite":
            seconds = emitter["durationSeconds"]
            keys, jumps = pieces_to_keys(_map_pieces(pieces, seconds), end=seconds)
            entry.update({"keysSeconds": keys, "loop": False})
        else:
            first = float(curve.keys[0].value)
            entry.update({"constant": first})
            jumps = 0
            notes = notes + ["curve time is 0 (emitter life is not > 0 or the length is not > 0)"]
        entry["notes"] = notes
        if jumps:
            entry["notes"].append("%d value jump(s) spread over %.0e s" % (jumps, JUMP_EPSILON))
        out.append(entry)
        if group == 4:
            ledger.add("carrier", APPROXIMATE, "node transform curve %s for the carrier clip; its time base is "
                       "taken as the emitter's age (not read)" % name)
        elif curve.channel == 0x000:
            ledger.add("emission", APPROXIMATE, "ejection curve over emitter time: taken to replace the count base "
                       "(as range-base curves do at 0x4cc760; not read for 0x000)")
        else:
            ledger.add("emission", APPROXIMATE, "emitter channel %s is not mapped (only the cone base update at "
                       "0x4d7cad is cited)" % name)
    return out


# ---------------------------------------------------------------------- effect
def compile_effect(effect, *, name=None, unit_scale=1.0, libc_5ddd90=None):
    """Compile a decoded ``sifac_efx_v0805.Effect`` into Shuriken module descriptions plus a ledger.

    Every instance node becomes one system in file (pre)order; ``node.parent`` is the index of the
    enclosing instance (None for root children; groups are transparent). ``unit_scale`` multiplies
    every source length. ``libc_5ddd90`` is the stand-in for the elastic eases' unproven libc import.
    """
    if effect.root.fields["source_fps"] != 60:
        raise ValueError("Only 60 fps effects are compiled (the load-time 60/fps rescale is proven for two "
                         "fields only).")
    systems = []

    def visit(node, parent):
        for child in node.children:
            if child.kind == "group":
                visit(child, parent)
                continue
            index = len(systems)
            compiled = _Node(child, index, parent, effect, unit_scale, libc_5ddd90)
            system = compiled.compile()
            system["emitterCurves"] = _emitter_curves(child, system["emitter"], compiled.ledger, libc_5ddd90)
            system["ledger"]["class"] = compiled.ledger.node_class()
            systems.append(system)
            visit(child, index)
            if system["subEmitters"] is not None:
                system["subEmitters"]["candidates"] = [s["node"]["index"] for s in systems
                                                       if s["node"]["parent"] == index]
    visit(effect.root, None)
    counts = {cls: 0 for cls in CLASSES}
    for system in systems:
        counts[system["ledger"]["class"]] += 1
    return {
        "format": FORMAT,
        "effect": name,
        "unitScale": float(unit_scale),
        "systems": systems,
        "classCounts": counts,
        "resources": [{"index": r.index, "kind": r.kind, "name": r.name} for r in effect.resources],
        "cueRules": CUE_RULES,
        "unityAssumptions": UNITY_ASSUMPTIONS,
    }


def ledger_rows(result):
    """(effect, node index, node name, class, reasons) for every system of a compiled effect."""
    return [(result["effect"], s["node"]["index"], s["node"]["name"], s["ledger"]["class"],
             tuple(item["reason"] for item in s["ledger"]["items"] if item["class"] == s["ledger"]["class"]))
            for s in result["systems"]]
