"""The .efx v0805 -> Shuriken module compiler (particle plan step 3).

The always-run tests build synthetic effects and check each module mapping and its ledger class.
With SIFAC_TEST_EFFECT_PAC_DIR (the original ef.pac / ef2.pac directory) and SIFAC_TEST_STAGE_PAC_DIR
(the original stNNN.pac files), every effect the 30 stages call is compiled: every node must get a
ledger class, the counts by class are pinned, and so are the class and one reason of a sample of
nodes that covers each class and each mapping fixed after review.
"""
import json
import math
import os
from pathlib import Path
import struct
import unittest

import numpy as np

from webtools.core import sifac_efx_to_shuriken as sh
from webtools.core import sifac_efx_v0805 as efx


F = np.float32
_EFFECTS = os.environ.get("SIFAC_TEST_EFFECT_PAC_DIR")
_STAGES = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_HAVE_DATA = bool(_EFFECTS) and (Path(_EFFECTS or ".") / "ef.pac").is_file() and bool(_STAGES) and \
    Path(_STAGES or ".").is_dir()


# ---------------------------------------------------------------------- synthetic effects
def _record(size, node_type, name, curves, children, poke=()):
    raw = bytearray(size)
    raw[0] = node_type
    raw[0x28:0x28 + len(name)] = name.encode()
    struct.pack_into("<II", raw, 0xA8, curves, children)
    for offset, fmt, *values in poke:
        struct.pack_into(fmt, raw, offset, *values)
    return bytes(raw)


def _curve(channel, mode, length, keys):
    header = bytearray(efx.CURVE_HEADER_SIZE)
    struct.pack_into("<IBB", header, 0, efx.CURVE_MARKER, 1, 0)
    struct.pack_into("<IIf", header, 0x0C, channel, mode, length)
    struct.pack_into("<I", header, 0x20, 8)
    struct.pack_into("<I", header, 0x30, len(keys))
    return bytes(header) + b"".join(struct.pack("<IffI", efx.KEY_MARKER, t, v, e) for t, v, e in keys)


def _resource(marker, name):
    raw = bytearray(efx.RESOURCE_SIZE)
    struct.pack_into("<I", raw, 0, marker)
    raw[4:4 + len(name)] = name.encode()
    return bytes(raw)


def _rng(at, base, var=0.0, flags=0, minimum=0.0, maximum=0.0):
    return (at, "<ffIIff", base, var, 0, flags, minimum, maximum)


# A plain finite emitter: 120-frame emitter life, 6 particles over 11 frames, 60-frame particles,
# a camera billboard with blend preset 2, depth test on, one texture.
_BASE = (
    _rng(0xB0, 120.0), _rng(0xF8, 6.0), _rng(0xE0, 11.0), _rng(0x448, 60.0),
    (4, "<I", 0x1000000), (0x464, "<I", 3), (0x478, "<I", 3), (0x468, "<I", 2), (0x588, "<I", 2),
    (0x15C0, "<3f", 1.0, 1.0, 1.0), (0x15D0, "<f", 1e9), (0x1610, "<f", 1e9), (0x15D8, "<I", 1),
    (0x4D4, "<3f", 1.0, 1.0, 1.0), _rng(0x4EC, 1.0), _rng(0x1514, 1.0), _rng(0x152C, 1.0),
    _rng(0x1544, 1.0), _rng(0x155C, 1.0), (0x1438, "<I", 3),
    (efx.TEXTURE_SLOT_BASE + 4, "<iI", 0, 1),
)


def _instance(poke=(), curves=(), children=(), name="node"):
    record = _record(efx.INSTANCE_SIZE, 1, name, len(curves), len(children), _BASE + tuple(poke))
    return record + b"".join(_curve(*c) for c in curves) + b"".join(children)


def _effect(*instances, fps=60, models=0):
    body = _record(efx.ROOT_SIZE, 0, "root", 0, len(instances), ((0xD4, "<I", fps),)) + b"".join(instances)
    table = bytearray(efx.RESOURCE_TABLE_SIZE)
    struct.pack_into("<II", table, 0, 1, models)
    tail = bytes(table) + _resource(efx.TEXTURE_MARKER, "tex") + \
        b"".join(_resource(efx.MODEL_MARKER, "mdl%d" % i) for i in range(models))
    return efx.decode(struct.pack("<IIII", efx.MAGIC, 7, 0x10 + len(body) + len(tail), 9) + body + tail)


def _system(poke=(), curves=(), **kwargs):
    result = sh.compile_effect(_effect(_instance(poke, curves)), **kwargs)
    return result["systems"][0]


def _items(system, module=None, cls=None):
    return [i for i in system["ledger"]["items"]
            if (module is None or i["module"] == module) and (cls is None or i["class"] == cls)]


def _reasons(system, module=None, cls=None):
    return " | ".join(i["reason"] for i in _items(system, module, cls))


# ---------------------------------------------------------------------- emission
class EmissionTests(unittest.TestCase):
    def test_finite_rate_and_first_tick_burst(self):
        system = _system()
        rate = F(F(F(6.0) / F(12.0)) + F(9.999999974752427e-07))   # count / (dur + 1) + 1e-6 (0x4d5e2b..)
        self.assertEqual(system["emission"]["sourceRatePerFrame"], float(rate))
        self.assertAlmostEqual(system["emission"]["rateOverTime"]["constant"], float(rate) * 60.0)
        self.assertEqual(system["emission"]["bursts"][0]["count"], 1)       # ceil(0.500001)
        self.assertEqual((system["main"]["duration"], system["main"]["looping"]), (2.0, False))
        self.assertEqual(system["emitter"]["class"], "finite")
        self.assertIn("finite emitter", _reasons(system, "emission", sh.APPROXIMATE))

    def test_continuous_emission_is_one_tick_ahead_in_unity(self):
        # source: tick 0 spawns ceil(R) (0x4d5ea9 / 0x4d5f9b), tick k adds R and spawns the floor (0x4d5fcc)
        def source(rate, ticks):
            acc, total, out = math.ceil(rate) - rate, 0, []
            for _ in range(ticks):
                acc += rate
                n = math.floor(acc)
                acc -= n
                total += n
                out.append(total)
            return out

        def unity(rate, ticks):          # t=0 burst of ceil(R) + rate accumulator from 0 (U3)
            return [math.ceil(rate) + math.floor((k + 1) * rate) for k in range(ticks)]

        rate = 5.000001
        self.assertEqual(source(rate, 3), [6, 11, 16])
        self.assertEqual(sh.source_spawns(F(5.0) + F(1e-6), 3), [6, 11, 16])
        self.assertEqual(unity(rate, 3), [11, 16, 21])
        for kind, poke in (("infinite", (_rng(0xB0, 0.0),)), ("finite", ())):
            with self.subTest(kind):
                system = _system(poke)
                item = [i for i in _items(system, "emission") if "%s emitter" % kind in i["reason"]][0]
                self.assertEqual(item["class"], sh.APPROXIMATE)
                self.assertIn("one tick", item["reason"])
                self.assertIn("one tick", item["error"])
                self.assertNotIn(sh.EXACT, [i["class"] for i in _items(system, "emission")])
        one_frame = _system((_rng(0xB0, 1.0), _rng(0xF8, 5.0), _rng(0xE0, 0.0)))
        self.assertIn("one-frame emitter", _reasons(one_frame, "emission", sh.EXACT))
        # a finite emitter whose rate never adds a particle: 1 over 999 frames (R = 0.001000001), life 120
        burst_only = _system((_rng(0xF8, 1.0), _rng(0xE0, 999.0)))
        self.assertEqual(burst_only["emission"]["bursts"][0]["count"], 1)
        self.assertIn("never reaches one more particle", _reasons(burst_only, "emission", sh.EXACT))
        self.assertNotIn("emission", [i["module"] for i in _items(burst_only, cls=sh.APPROXIMATE)])

    def test_epsilon_makes_an_integer_rate_spawn_one_more_on_the_first_tick(self):
        system = _system((_rng(0xF8, 2.0), _rng(0xE0, 1.0)))        # 2 / 2 + 1e-6 -> ceil 2, not 1
        self.assertEqual(system["emission"]["bursts"][0]["count"], 2)

    def test_one_frame_emitter_is_a_t0_burst(self):
        system = _system((_rng(0xB0, 1.0), _rng(0xF8, 5.0), _rng(0xE0, 0.0)))
        self.assertEqual(system["emission"]["rateOverTime"]["constant"], 0.0)
        self.assertEqual(system["emission"]["bursts"], [{"time": 0.0, "count": 5, "cycleCount": 1,
                                                         "repeatInterval": 0.01, "probability": 1.0}])
        self.assertEqual((system["main"]["duration"], system["main"]["looping"]), (sh.UNITY_MIN_DURATION, False))
        self.assertEqual(system["emitter"]["class"], "one_frame")

    def test_infinite_emitter_loops_and_stops_at_window_end(self):
        system = _system((_rng(0xB0, 0.0),))
        self.assertEqual((system["main"]["duration"], system["main"]["looping"]), (sh.INFINITE_DURATION, True))
        self.assertTrue(system["emitter"]["stopsAtWindowEnd"])

    def test_random_count_is_approximate(self):
        system = _system((_rng(0xF8, 6.0, 2.0),))
        self.assertIn("re-rolled every cycle", _reasons(system, "emission", sh.APPROXIMATE))

    def test_start_delay(self):
        system = _system((_rng(0xC8, 30.0),))
        self.assertEqual(system["main"]["startDelay"], {"mode": "Constant", "constant": 0.5})


# ---------------------------------------------------------------------- main
class MainTests(unittest.TestCase):
    def test_lifetime_seconds_and_percentage_range(self):
        self.assertEqual(_system()["main"]["startLifetime"], {"mode": "Constant", "constant": 1.0})
        system = _system((_rng(0x448, 60.0, 50.0, 1),))
        self.assertEqual(system["main"]["startLifetime"], {"mode": "TwoConstants", "min": 0.5, "max": 1.5})

    def test_binding_clamp_is_approximate(self):
        system = _system((_rng(0x448, 60.0, 30.0, 2, 45.0),))
        self.assertEqual(system["main"]["startLifetime"], {"mode": "TwoConstants", "min": 0.75, "max": 1.5})
        self.assertIn("lifetime clamp binds", _reasons(system, "main", sh.APPROXIMATE))

    def test_zero_var_skips_the_clamps(self):
        # 0x4d924b: a var equal to 0 returns base before the clamps, so 0 clamped to 1..1 stays 0 (endless)
        system = _system((_rng(0x448, 0.0, 0.0, 6, 1.0, 1.0),))
        self.assertEqual(system["main"]["startLifetime"], {"mode": "Constant", "constant": sh.ENDLESS_LIFETIME})
        self.assertTrue(system["main"]["endlessParticles"])
        self.assertIn("endless particle", _reasons(system, "main", sh.APPROXIMATE))
        self.assertNotIn("clamp", _reasons(system, "main"))

    def test_space_speed_and_scaling(self):
        system = _system((_rng(0x1590, 2.0), (0x460, "<I", 1)), unit_scale=0.01)
        self.assertEqual(system["main"]["simulationSpace"], "Local")
        self.assertAlmostEqual(system["main"]["startSpeed"]["constant"], 2.0 * 60 * 0.01)
        self.assertEqual(_system()["main"]["simulationSpace"], "World")
        self.assertEqual(_system((_rng(0x1590, 2.0),))["main"]["scalingMode"], "Hierarchy")


# ---------------------------------------------------------------------- shape
class ShapeTests(unittest.TestCase):
    def test_point_emitter(self):
        system = _system()
        self.assertEqual(system["shape"]["shapeType"], "Cone")
        self.assertEqual(system["shape"]["angle"], 0.0)
        self.assertIn("point emitter", _reasons(system, "shape", sh.EXACT))

    def test_fixed_tilt_is_a_cone_edge(self):
        system = _system((_rng(0x154, 30.0),))
        self.assertAlmostEqual(system["shape"]["angle"], math.radians(30.0))
        self.assertEqual(system["shape"]["radiusThickness"], 0.0)
        self.assertEqual(_items(system, "shape")[0]["assumes"], ["U2"])

    def test_random_tilt_reports_the_ks_distance(self):
        system = _system((_rng(0x154, 5.0, 5.0),))
        item = _items(system, "shape", sh.APPROXIMATE)[0]
        self.assertTrue(item["error"].startswith("KS "))
        self.assertAlmostEqual(sh._tilt_ks(0.0, 10.0, 10.0), 0.25, places=3)   # u - u^2 peaks at 1/4

    def test_hollow_disc_inner_radius_is_r_sqrt_h(self):
        # r = R*sqrt(h + (1-h)u) (0x4d7e6b..0x4d7f83): inner radius R*sqrt(h) = R*(1 - radiusThickness)
        disc = _system(((0x17C, "<I", 1), (0x180, "<I", 2), (0x184, "<f", 4.0), (0x198, "<f", 360.0),
                        (0x1A4, "<f", 50.0)))
        inner = disc["shape"]["radius"] * (1.0 - disc["shape"]["radiusThickness"])
        self.assertAlmostEqual(inner, 4.0 * math.sqrt(0.5))
        self.assertIn("disc / arc in XY", _reasons(disc, "shape", sh.EXACT))

    def test_box_disc_and_sphere(self):
        box = _system(((0x17C, "<I", 3), (0x188, "<3f", 1.0, 2.0, 3.0)))
        self.assertEqual((box["shape"]["shapeType"], box["shape"]["scale"]), ("Box", [1.0, 2.0, 3.0]))
        self.assertIn("box volume", _reasons(box, "shape", sh.EXACT))
        disc = _system(((0x17C, "<I", 1), (0x180, "<I", 2), (0x184, "<f", 4.0), (0x198, "<f", 360.0)))
        self.assertEqual((disc["shape"]["radius"], disc["shape"]["angle"]), (4.0, 0.0))
        self.assertEqual(disc["shape"]["radiusThickness"], 1.0)
        self.assertAlmostEqual(disc["shape"]["arc"], 2 * math.pi)
        self.assertIn("disc / arc in XY", _reasons(disc, "shape", sh.EXACT))
        sphere = _system(((0x17C, "<I", 2), (0x1A0, "<f", 180.0)))
        self.assertEqual(sphere["shape"]["shapeType"], "Sphere")
        self.assertIn("sphere zone", _reasons(sphere, "shape", sh.APPROXIMATE))


# ---------------------------------------------------------------------- motion
class MotionTests(unittest.TestCase):
    def test_decay_is_dampen(self):
        system = _system(((0x13E8, "<I", 1), _rng(0x1234, 0.9)))
        limit = system["limitVelocityOverLifetime"]
        self.assertAlmostEqual(limit["dampen"], 1.0 - 0.9 ** 2, places=6)
        self.assertEqual(limit["limit"]["constant"], 0.0)
        self.assertEqual(_items(system, "limitVelocity", sh.EXACT)[0]["assumes"], ["U1"])

    def test_gravity_on_y_is_a_gravity_modifier(self):
        system = _system(((0x13E8, "<I", 2), (0x127D, "<B", 1), (0x1280, "<3f", 0.0, -1.0, 0.0),
                          _rng(0x128C, 0.5)), unit_scale=0.01)
        self.assertAlmostEqual(system["main"]["gravityModifier"]["constant"], 0.5 * 3600 * 0.01 / sh.UNITY_GRAVITY)
        self.assertNotIn("forceOverLifetime", system)
        self.assertIn("accumulate gravity", _reasons(system, "force", sh.EXACT))

    def test_gravity_off_axis_is_a_force(self):
        system = _system(((0x13E8, "<I", 2), (0x1280, "<3f", 3.0, 0.0, 4.0), _rng(0x128C, 1.0)))
        force = system["forceOverLifetime"]
        self.assertAlmostEqual(force["x"]["constant"], 0.6 * 3600)
        self.assertAlmostEqual(force["z"]["constant"], 0.8 * 3600)
        self.assertIn("constant ForceOverLifetime", _reasons(system, "force", sh.EXACT))

    def test_gravity_with_decay_is_approximate(self):
        system = _system(((0x13E8, "<I", 3), _rng(0x1234, 0.9), (0x1280, "<3f", 0.0, -1.0, 0.0),
                          _rng(0x128C, 1.0)))
        self.assertIn("gravity with decay", _reasons(system, "force", sh.APPROXIMATE))

    def test_wind_is_a_linear_velocity(self):
        system = _system(((0x13E8, "<I", 4), (0x12A8, "<3f", 0.0, 2.0, 0.0), (0x12B4, "<f", 0.5)))
        vol = system["velocityOverLifetime"]
        self.assertEqual((vol["x"]["constant"], vol["y"]["constant"]), (0.0, 30.0))
        self.assertIn("wind 0.5/frame", _reasons(system, "velocity", sh.EXACT))

    def test_rand_and_plane_collision_are_approximate(self):
        system = _system(((0x13E8, "<I", (1 << 7) | (1 << 4)), (0x138C, "<f", 10.0), (0x12FC, "<I", 0x400)))
        self.assertEqual(system["noise"]["frequency"], 6.0)
        self.assertEqual(system["collision"]["lifetimeLoss"], 1.0)
        self.assertIn("rand modifier", _reasons(system, "noise", sh.APPROXIMATE))
        self.assertIn("kill on hit", _reasons(system, "collision", sh.APPROXIMATE))


# ---------------------------------------------------------------------- curves and easing
def _efx_curve(keys, mode=0, length=0.0, channel=0x100):
    return efx.decode(_curve_effect(channel, mode, length, keys)).root.children[0].curves[0]


def _curve_effect(channel, mode, length, keys):
    return _effect(_instance(curves=((channel, mode, length, keys),))).to_bytes()


class CurveTests(unittest.TestCase):
    def test_every_deterministic_stage_ease_is_exact(self):
        # 0 linear, 1-3 sine (256-entry table), 4-9 polynomial, 22-24 back
        for ease in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 22, 23, 24):
            with self.subTest(ease=ease):
                fit = sh.fit_curve(_efx_curve(((0.0, 0.2, ease), (0.6, 1.4, ease), (1.0, 0.5, 0))))
                self.assertTrue(fit.exact(), fit.describe())
                self.assertLess(fit.error, 1e-5)

    def test_expo_eases_are_measured_not_exact(self):
        # 0x49d260 gives 2^k / (1 - frac/2) per piece; expo_in is 0 at f = 0 and 2^-10 just after
        for ease in (10, 11, 12):
            with self.subTest(ease=ease):
                fit = sh.fit_curve(_efx_curve(((0.0, 0.2, 0), (1.0, 1.4, ease))))
                self.assertFalse(fit.exact())
                self.assertLess(fit.error, 2e-3)

    def test_step_hold_is_a_stepped_key(self):
        fit = sh.fit_curve(_efx_curve(((0.0, 1.0, 0), (0.5, 3.0, 25), (1.0, 3.0, 0))))
        self.assertTrue(any(k["outSlope"] == sh.STEPPED for k in fit.keys))
        self.assertEqual(sh.evaluate_keys(fit.keys, 0.25), 1.0)
        self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.75), 3.0)
        json.dumps(fit.keys, allow_nan=False)

    def test_time_mode_1_holds_after_the_curve_length(self):
        fit = sh.fit_curve(_efx_curve(((0.0, 0.0, 0), (1.0, 1.0, 0)), mode=1, length=30.0), life=60.0)
        self.assertTrue(fit.exact(), fit.describe())
        self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.25), 0.5)
        self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.75), 1.0)

    def test_time_mode_2_repeats(self):
        fit = sh.fit_curve(_efx_curve(((0.0, 0.0, 0), (1.0, 1.0, 0)), mode=2, length=30.0), life=60.0)
        self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.25), 0.5)
        self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.75), 0.5, places=4)   # the wrap is spread
        self.assertEqual(fit.jumps, 1)                       # the wrap at u = 0.5
        self.assertFalse(fit.exact())

    def test_time_mode_1_needs_a_constant_life(self):
        with self.assertRaisesRegex(ValueError, "constant particle life"):
            sh.fit_curve(_efx_curve(((0.0, 0.0, 0), (1.0, 1.0, 0)), mode=1, length=30.0))
        system = _system((_rng(0x448, 60.0, 10.0),), curves=((0x300, 1, 30.0, ((0.0, 1.0, 0), (1.0, 0.0, 0))),))
        self.assertIn("alpha time mode 1 under a random lifetime", _reasons(system, "curves", sh.IMPOSSIBLE))
        self.assertEqual(system["ledger"]["class"], sh.IMPOSSIBLE)

    def test_length_zero_curve_is_a_constant_even_under_a_random_life(self):
        # 0x4c1e25..0x4c1e32: a length <= 0 gives curve time 0 before any life is read
        for mode in (1, 2):
            with self.subTest(mode=mode):
                fit = sh.fit_curve(_efx_curve(((0.0, 0.7, 0), (1.0, 0.2, 0)), mode=mode, length=0.0))
                self.assertEqual(fit.error, 0.0)
                self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.8), 0.7, places=6)
                system = _system((_rng(0x448, 60.0, 10.0),),
                                 curves=((0x300, mode, 0.0, ((0.0, 0.7, 0), (1.0, 0.2, 0))),))
                self.assertNotEqual(system["ledger"]["class"], sh.IMPOSSIBLE, _reasons(system))
                alphas = [k["alpha"] for k in system["colorOverLifetime"]["color"]["gradient"]["alphaKeys"]]
                self.assertTrue(all(abs(a - 0.7) < 1e-6 for a in alphas), alphas)
                unmapped = _system((_rng(0x448, 60.0, 10.0),),
                                   curves=((0x11B, mode, 0.0, ((0.0, 0.7, 0), (1.0, 0.2, 0))),))
                self.assertNotIn("random lifetime", _reasons(unmapped))

    def test_other_time_modes_hold_the_value_at_curve_time_zero(self):
        fit = sh.fit_curve(_efx_curve(((0.0, 0.7, 0), (1.0, 0.2, 0)), mode=5, length=30.0), life=60.0)
        self.assertEqual(fit.error, 0.0)
        self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.5), 0.7, places=6)

    def test_elastic_particle_curve_is_approximate_with_its_true_reason(self):
        # UnprovenLibcError subclasses ValueError; it must not read as a random-lifetime refusal
        system = _system(curves=((0x100, 0, 0.0, ((0.0, 0.0, 0), (1.0, 2.0, 19))),))
        self.assertEqual(system["ledger"]["class"], sh.APPROXIMATE, _reasons(system))
        self.assertIn("elastic ease", _reasons(system, "curves", sh.APPROXIMATE))
        self.assertNotIn("random lifetime", _reasons(system))
        stand_in = _system(curves=((0x100, 0, 0.0, ((0.0, 0.0, 0), (1.0, 2.0, 19))),),
                           libc_5ddd90=lambda x: F(math.pow(2.0, float(x))))
        self.assertEqual(stand_in["sizeOverLifetime"]["x"]["mode"], "Curve")

    def test_emitter_curve_failures_are_ledgered_not_raised(self):
        # channel 0x000 (ejection) and 0x400 (node transform) with an elastic ease, and with no keys
        for channel in (0x000, 0x400):
            with self.subTest(channel=channel):
                system = _system(curves=((channel, 1, 30.0, ((0.0, 0.0, 0), (1.0, 1.0, 19))),))
                entry = system["emitterCurves"][0]
                self.assertFalse(entry["compiled"])
                self.assertIn("elastic ease", _reasons(system, cls=sh.APPROXIMATE))
                empty = _system(curves=((channel, 1, 30.0, ()),))
                self.assertFalse(empty["emitterCurves"][0]["compiled"])
                self.assertIn("without keys", _reasons(empty, cls=sh.APPROXIMATE))
        plain = _system(curves=((0x000, 1, 30.0, ((0.0, 0.0, 0), (1.0, 1.0, 0))),))
        self.assertTrue(plain["emitterCurves"][0]["compiled"])

    def test_endless_particle_reads_curve_time_zero(self):
        fit = sh.fit_curve(_efx_curve(((0.0, 0.3, 0), (1.0, 1.0, 0))), life=sh.ENDLESS_LIFETIME * 60, endless=True)
        self.assertEqual(fit.error, 0.0)
        self.assertAlmostEqual(sh.evaluate_keys(fit.keys, 0.9), 0.3, places=6)

    def test_gradient_fit(self):
        grid = np.linspace(0.0, 1.0, sh.SAMPLES)
        times, error = sh.fit_gradient([list(0.2 + 0.6 * grid)])
        self.assertEqual(times, [0.0, 1.0])
        self.assertLess(error, 1e-12)
        times, error = sh.fit_gradient([list(np.minimum(grid * 2, 1.0))])
        self.assertEqual(len(times), 3)
        self.assertLess(error, 1e-9)


# ---------------------------------------------------------------------- size, rotation, colour
class AppearanceTests(unittest.TestCase):
    def test_constant_size_is_3d_start_size(self):
        system = _system((_rng(0x1514, 2.0), _rng(0x155C, 1.5)), unit_scale=0.5)
        self.assertTrue(system["main"]["startSize3D"])
        self.assertEqual(system["main"]["startSizeX"], {"mode": "Constant", "constant": 1.5})

    def test_negative_size_names_its_unproven_assumption(self):
        system = _system((_rng(0x1514, -700.0),))
        self.assertEqual(system["main"]["startSizeX"], {"mode": "Constant", "constant": -700.0})
        item = [i for i in _items(system, "size") if "negative width" in i["reason"]][0]
        self.assertEqual(item["assumes"], ["U12"])
        curved = _system(curves=((0x101, 0, 0.0, ((0.0, -1.0, 0), (1.0, 2.0, 0))),))
        self.assertIn("negative values on the width curve", _reasons(curved, "size"))
        self.assertNotIn("negative", _reasons(_system()))

    def test_scale_curve_is_size_over_lifetime(self):
        system = _system(curves=((0x100, 0, 0.0, ((0.0, 0.0, 4), (1.0, 2.0, 0))),))
        sol = system["sizeOverLifetime"]
        self.assertTrue(sol["separateAxes"])
        self.assertEqual(sol["x"]["mode"], "Curve")
        self.assertIn("scale curve as Hermite keys", _reasons(system, "size", sh.EXACT))

    def test_rotation_verified_record(self):
        system = _system((_rng(0x146C, 90.0), _rng(0x14B4, 180.0)))
        self.assertAlmostEqual(system["main"]["startRotation"]["constant"], math.pi / 2)
        self.assertAlmostEqual(system["rotationOverLifetime"]["z"]["constant"], math.pi)
        self.assertIn("start roll and constant spin speed", _reasons(system, "rotation", sh.EXACT))
        self.assertNotIn("rotation", [i["module"] for i in _items(system, cls=sh.APPROXIMATE)])
        self.assertEqual(_items(system, "rotation", sh.EXACT)[0]["assumes"], ["U11", "U6"])
        percent = _system((_rng(0x146C, 90.0, 10.0, 1), (0x1438, "<I", 0x20003)))    # rec 0x1478 = range flags
        self.assertEqual(percent["main"]["startRotation"]["mode"], "TwoConstants")
        self.assertAlmostEqual(percent["main"]["startRotation"]["max"], math.radians(99.0))
        self.assertNotIn("spin sign", _reasons(percent))          # a zero spin has no sign to flip
        signed = _system((_rng(0x14B4, 180.0), (0x1438, "<I", 0x20003)))
        self.assertIn("random Z spin sign (rec 0x1438 bit 0x20000", _reasons(signed, "rotation", sh.APPROXIMATE))
        unread = _system((_rng(0x146C, 90.0), (0x1438, "<I", 0x7)))
        self.assertIn("bits 0x4", _reasons(unread, "rotation", sh.APPROXIMATE))

    def test_x_and_y_rotation_are_mapped_as_3d_rotation(self):
        # rec 0x143c -> +0x8c (0x4d9e2f), rec 0x1454 -> +0x90 (0x4d9fda); spin rec 0x1484 / 0x149c
        system = _system((_rng(0x143C, 90.0), _rng(0x1484, 900.0)))
        main, rol = system["main"], system["rotationOverLifetime"]
        self.assertTrue(main["startRotation3D"])
        self.assertAlmostEqual(main["startRotationX"]["constant"], math.pi / 2)
        self.assertEqual((main["startRotationY"]["constant"], main["startRotationZ"]["constant"]), (0.0, 0.0))
        self.assertNotIn("startRotation", main)
        self.assertTrue(rol["separateAxes"])
        self.assertAlmostEqual(rol["x"]["constant"], math.radians(900.0))
        self.assertEqual((rol["y"]["constant"], rol["z"]["constant"]), (0.0, 0.0))
        self.assertEqual(system["ledger"]["class"], sh.APPROXIMATE)
        reasons = _reasons(system, "rotation", sh.APPROXIMATE)
        self.assertIn("rec 0x143c at 0x4d9e2f", reasons)
        self.assertIn("rec 0x1484 at 0x4da2f8", reasons)
        self.assertNotIn("start roll and constant spin speed", _reasons(system))
        random_y = _system((_rng(0x1454, 0.0, 360.0), _rng(0x149C, 0.0, 900.0), (0x1438, "<I", 0x10003)))
        self.assertEqual(random_y["main"]["startRotationY"]["mode"], "TwoConstants")
        self.assertAlmostEqual(random_y["main"]["startRotationY"]["max"], 2 * math.pi)
        self.assertEqual(random_y["rotationOverLifetime"]["y"]["mode"], "TwoConstants")
        self.assertIn("random Y spin sign (rec 0x1438 bit 0x10000", _reasons(random_y, "rotation", sh.APPROXIMATE))
        x_sign = _system((_rng(0x1484, 90.0), (0x1438, "<I", 0x8003)))
        self.assertIn("random X spin sign (rec 0x1438 bit 0x8000", _reasons(x_sign, "rotation", sh.APPROXIMATE))

    def test_rotationvelocity_z_is_the_z_spin_curve(self):
        # 0x10a writes p+0x238, the Z spin base the spawn fills from rec 0x14b4 (jump table 0x638e50)
        ramp = ((0.0, 0.0, 0), (1.0, 360.0, 0))
        system = _system(curves=((0x10A, 0, 0.0, ramp),))
        z = system["rotationOverLifetime"]["z"]
        self.assertEqual((z["mode"], z["multiplier"]), ("Curve", 1.0))
        self.assertAlmostEqual(sh.evaluate_keys(z["curve"], 0.5), math.pi)
        self.assertNotIn("not mapped", _reasons(system))
        self.assertIn("rotationvelocity_z curve as Hermite keys", _reasons(system, "rotation", sh.EXACT))
        self.assertFalse(system["rotationOverLifetime"]["separateAxes"])
        both = _system(curves=((0x10A, 0, 0.0, ramp), (0x10B, 0, 0.0, ((0.0, 2.0, 0), (1.0, 2.0, 0)))))
        self.assertAlmostEqual(sh.evaluate_keys(both["rotationOverLifetime"]["z"]["curve"], 0.5), 2 * math.pi, places=5)
        self.assertIn("product of two curves", _reasons(both, "rotation", sh.EXACT))
        rolled = _system((_rng(0x14B4, 0.0, 30.0),), curves=((0x10A, 0, 0.0, ramp),))
        self.assertIn("rolls on top of its rotationvelocity_z curve", _reasons(rolled, "rotation", sh.APPROXIMATE))
        x_curve = _system(curves=((0x108, 0, 0.0, ramp),))
        self.assertEqual(x_curve["rotationOverLifetime"]["x"]["mode"], "Curve")
        self.assertIn("with the rotationvelocity_x curve", _reasons(x_curve, "rotation", sh.APPROXIMATE))

    def test_colour_mode_2_and_random_alpha(self):
        system = _system(((0x528, "<I", 2), (0x4E0, "<3f", 0.0, 0.5, 1.0), _rng(0x4EC, 0.5, 0.25)))
        start = system["main"]["startColor"]
        self.assertEqual(start["mode"], "TwoColors")
        self.assertEqual(start["max"][:3], [0.0, 0.5, 1.0])
        self.assertIn("colour mode 2", _reasons(system, "colour", sh.EXACT))
        self.assertIn("random alpha with a random two-colour start", _reasons(system, "colour", sh.APPROXIMATE))

    def test_colour_mode_4_reads_the_curves_at_a_raw_u(self):
        # 0x4d99a9..0x4d99dc: u = r/32768 goes straight to 0x4bccb0, whatever the time mode or the life
        ramp = ((0.0, 0.0, 0), (1.0, 1.0, 0))
        cases = {
            "mode 1 under a constant life": ((), ((0x302, 1, 30.0, ramp),)),
            "mode 1 with length 0 under a random life": ((_rng(0x448, 240.0, 144.0),), ((0x303, 1, 0.0, ramp),)),
            "mode 0 on an endless particle": ((_rng(0x448, 0.0),), ((0x304, 0, 0.0, ramp),)),
        }
        for label, (poke, curves) in cases.items():
            with self.subTest(label):
                system = _system(((0x528, "<I", 4),) + poke, curves=curves)
                channel = curves[0][0] - 0x302
                start = system["main"]["startColor"]
                self.assertEqual(start["mode"], "RandomColor")
                keys = start["gradient"]["colorKeys"]
                self.assertEqual([k["time"] for k in keys], [0.0, 1.0])
                self.assertEqual([k["color"][channel] for k in keys], [0.0, 1.0])
                self.assertIn("raw curve time u", _reasons(system, "colour", sh.EXACT))
                self.assertNotEqual(system["ledger"]["class"], sh.IMPOSSIBLE)

    def test_alpha_curve_is_a_gradient(self):
        system = _system((_rng(0x4EC, 1.0, 0.5),), curves=((0x300, 0, 0.0, ((0.0, 1.0, 0), (1.0, 0.0, 0))),))
        gradient = system["colorOverLifetime"]["color"]["gradient"]
        self.assertEqual([k["alpha"] for k in gradient["alphaKeys"]], [1.0, 0.0])
        self.assertIn("alpha over lifetime as a 2-key", _reasons(system, "colour", sh.EXACT))
        self.assertIn("adds to the alpha curve", _reasons(system, "colour", sh.APPROXIMATE))


# ---------------------------------------------------------------------- renderer and material
class RendererTests(unittest.TestCase):
    def _draw(self, draw, sub=3, plane=2, extra=(), curves=(), models=0):
        effect = _effect(_instance(((0x464, "<I", draw), (0x478, "<I", sub), (0x468, "<I", plane)) + tuple(extra),
                                   curves), models=models)
        return sh.compile_effect(effect)["systems"][0]

    def test_draw_modes(self):
        self.assertEqual(self._draw(3)["renderer"]["alignment"], "View")
        self.assertIn("camera-facing billboard", _reasons(self._draw(3), "renderer", sh.EXACT))
        local = self._draw(2)
        self.assertEqual((local["renderer"]["renderMode"], local["renderer"]["alignment"]), ("Billboard", "Local"))
        self.assertEqual(_items(local, "renderer", sh.EXACT)[0]["assumes"], ["U10"])
        self.assertEqual(self._draw(2, plane=1)["renderer"]["renderMode"], "HorizontalBillboard")
        self.assertIn("camera rotation applied", _reasons(self._draw(3, sub=1), "renderer", sh.APPROXIMATE))
        self.assertEqual(self._draw(0)["renderer"]["renderMode"], "None")
        self.assertIn("Trail", _reasons(self._draw(6), "renderer", sh.APPROXIMATE))

    def test_stretch_modes(self):
        by_height = self._draw(4)
        self.assertEqual((by_height["renderer"]["lengthScale"], by_height["renderer"]["velocityScale"]), (1.0, 0.0))
        by_speed = self._draw(4, extra=((4, "<I", 0x1080000),))
        self.assertAlmostEqual(by_speed["renderer"]["velocityScale"], 1 / 60.0)
        self.assertIn("velocityScale multiplies", _reasons(by_speed, "renderer", sh.APPROXIMATE))

    def test_impossible_renderers(self):
        ring = self._draw(1)
        self.assertEqual(ring["ledger"]["class"], sh.IMPOSSIBLE)
        self.assertIn("ring / tube", _reasons(ring, "renderer", sh.IMPOSSIBLE))
        mesh = self._draw(5, models=1)
        self.assertEqual((mesh["renderer"]["renderMode"], mesh["renderer"]["meshSource"]), ("Mesh", ["mdl0"]))
        self.assertEqual(mesh["ledger"]["class"], sh.APPROXIMATE)
        animated = self._draw(5, models=1, curves=((0x10C, 0, 0.0, ((0.0, 0.0, 0), (1.0, 1.0, 0))),))
        self.assertEqual(animated["ledger"]["class"], sh.IMPOSSIBLE)

    def test_blend_table(self):
        expected = {0: (5, 10), 1: (1, 0), 2: (5, 1), 4: (2, 0), 5: (1, 5), 7: (1, 1), 9: (5, 10), 10: (1, 1),
                    11: (4, 1), 12: (1, 10), 13: (1, 0)}
        for preset in range(15):
            with self.subTest(preset=preset):
                system = _system(((0x588, "<I", preset),))
                material = system["material"]
                if preset in expected:
                    self.assertEqual((material["_BlendSrc"], material["_BlendDst"]), expected[preset])
                    self.assertNotIn(sh.IMPOSSIBLE, [i["class"] for i in _items(system, "material")])
                else:
                    self.assertEqual(_items(system, "material")[-1]["class"], sh.IMPOSSIBLE)
        self.assertIn("'_bm'", _reasons(_system(((0x588, "<I", 4),)), "material", sh.APPROXIMATE))

    def test_depth_cull_and_alpha_test(self):
        material = _system(((4, "<I", 0x3000000), (0x15DC, "<I", 2)))["material"]
        self.assertEqual((material["_ZTestMode"], material["_ZWriteParam"], material["_CullMode"]), (4, 1, 2))
        self.assertEqual(_system(((4, "<I", 0),))["material"]["_ZTestMode"], 8)
        alpha_test = _system(((0x1854, "<I", 8), (0x17D8, "<BB", 6, 4)))
        self.assertIn("alpha test", _reasons(alpha_test, "material", sh.IMPOSSIBLE))

    def test_textures_and_uv_curves(self):
        system = _system(((efx.TEXTURE_SLOT_BASE + 0x14, "<4I", 2, 2, 2, 30),))
        self.assertEqual(system["textures"][0]["name"], "tex")
        self.assertEqual(system["textureSheetAnimation"]["fps"], 30)
        uv = _system(curves=((0x202, 0, 0.0, ((0.0, 0.0, 0), (1.0, 1.0, 0))),))
        self.assertIn("UV curves", _reasons(uv, "texture", sh.IMPOSSIBLE))


# ---------------------------------------------------------------------- effect level
class EffectTests(unittest.TestCase):
    def test_hierarchy_cue_rules_and_strict_json(self):
        child = _instance(name="child")
        group = _record(efx.GROUP_SIZE, 3, "g", 0, 1) + child
        effect = _effect(_instance(((0x464, "<I", 0),), children=(group,), name="parent"))
        result = sh.compile_effect(effect, name="ef_test")
        self.assertEqual([s["node"]["parent"] for s in result["systems"]], [None, 0])
        self.assertEqual(result["systems"][0]["subEmitters"]["candidates"], [1])
        self.assertIn("child of node 0", _reasons(result["systems"][1], "hierarchy"))
        self.assertEqual(result["cueRules"]["window_end"]["fade_frames"], 30)
        self.assertIn("respawn_guard", result["cueRules"])
        self.assertEqual(sorted(result["unityAssumptions"]), sorted("U%d" % i for i in range(1, 13)))
        self.assertEqual(sum(result["classCounts"].values()), 2)
        text = json.dumps(result, allow_nan=False, sort_keys=True)
        self.assertEqual(text, json.dumps(sh.compile_effect(effect, name="ef_test"), allow_nan=False,
                                          sort_keys=True))
        self.assertNotIn("fade", json.dumps(result["systems"]))        # cue rules are metadata only
        self.assertEqual(len(sh.ledger_rows(result)), 2)

    def test_only_60_fps_effects(self):
        with self.assertRaisesRegex(ValueError, "60 fps"):
            sh.compile_effect(_effect(_instance(), fps=30))


# ---------------------------------------------------------------------- original data
@unittest.skipUnless(_HAVE_DATA, "set SIFAC_TEST_EFFECT_PAC_DIR and SIFAC_TEST_STAGE_PAC_DIR")
class StageEffectTests(unittest.TestCase):
    # node classes over the 319 instances of the 68 stage effects. D1 counted 38 impossible; its 38th
    # (a colour-mode-4 node whose color_g curve is time mode 1 with length 0) is a constant (0x4c1ddb).
    # 30 continuous emitters whose rate adds particles are approximate by one tick (0x4d5ea9 / 0x4d5fcc).
    CLASS_COUNTS = {"exact": 3, "approximate": 279, "impossible": 37}

    # (effect number, node index) -> (node class, a ledger reason fragment with that item's class)
    NODE_PINS = {
        (38, 0): (sh.APPROXIMATE, sh.APPROXIMATE, "raw curve time u"),      # colour mode 4, length-0 color_g
        (147, 0): (sh.EXACT, sh.EXACT, "one-frame emitter"),
        (147, 3): (sh.EXACT, None, None),
        (147, 4): (sh.EXACT, None, None),
        (185, 1): (sh.APPROXIMATE, sh.APPROXIMATE, "every rate particle is born 1/60 s early"),
        (185, 10): (sh.APPROXIMATE, sh.EXACT, "negative width kept as is"),
        (132, 9): (sh.APPROXIMATE, sh.APPROXIMATE, "finite emitter"),
        (7, 4): (sh.APPROXIMATE, sh.APPROXIMATE, "rec 0x143c at 0x4d9e2f"),
        (5, 0): (sh.APPROXIMATE, sh.APPROXIMATE, "3D rotation"),
        (1, 0): (sh.APPROXIMATE, sh.APPROXIMATE, "random Z spin sign"),
        (180, 0): (sh.APPROXIMATE, sh.APPROXIMATE, "rotationvelocity_z curve: max error"),
        (133, 13): (sh.IMPOSSIBLE, sh.IMPOSSIBLE, "ring / tube"),
        (12, 0): (sh.IMPOSSIBLE, sh.IMPOSSIBLE, "alpha test"),
        (144, 4): (sh.IMPOSSIBLE, sh.IMPOSSIBLE, "UV curves"),
        (180, 14): (sh.IMPOSSIBLE, sh.IMPOSSIBLE, "RevSub"),
        (7, 5): (sh.IMPOSSIBLE, sh.IMPOSSIBLE, "model animation"),
    }

    def test_every_stage_node_gets_a_class(self):
        table = efx.stage_effect_table(_STAGES)
        numbers = sorted({call.effect & 0xFFFF for rows in table.values() for call in rows})
        self.assertEqual(len(numbers), 68)
        counts = {cls: 0 for cls in sh.CLASSES}
        nodes, pinned = 0, set()
        with efx.EffectPacs.open(_EFFECTS) as pacs:
            for number in numbers:
                found = pacs.find(number)
                result = sh.compile_effect(found.decode(), name=found.archive.name)
                json.dumps(result, allow_nan=False)
                for system in result["systems"]:
                    nodes += 1
                    pin = self.NODE_PINS.get((number, system["node"]["index"]))
                    if pin is not None:
                        pinned.add((number, system["node"]["index"]))
                        cls, item_cls, fragment = pin
                        with self.subTest(effect=number, node=system["node"]["index"]):
                            self.assertEqual(system["ledger"]["class"], cls, _reasons(system))
                            if fragment:
                                self.assertIn(fragment, _reasons(system, cls=item_cls))
                    self.assertIn(system["ledger"]["class"], sh.CLASSES)
                    self.assertTrue(system["ledger"]["items"])
                    for item in system["ledger"]["items"]:
                        self.assertIn(item["class"], sh.CLASSES)
                        self.assertTrue(item["reason"])
                    counts[system["ledger"]["class"]] += 1
                self.assertEqual(result["classCounts"], {c: sum(s["ledger"]["class"] == c for s in result["systems"])
                                                         for c in sh.CLASSES})
        self.assertEqual(nodes, 319)
        self.assertEqual(pinned, set(self.NODE_PINS))
        self.assertEqual(counts, self.CLASS_COUNTS)


if __name__ == "__main__":
    unittest.main()
