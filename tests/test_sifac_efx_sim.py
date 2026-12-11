"""The offline particle simulator (webtools/core/sifac_efx_sim.py).

The always-run tests use synthetic .efx files. With SIFAC_TEST_EBOOT and unicorn, synthetic effects
run through the eboot's own emitter and particle code (tests/sifac_efx_sim_unicorn.py) and are
compared with the simulator bit for bit, frame by frame. With SIFAC_TEST_EFFECT_PAC_DIR as well,
the original cracker (ef_005_cracker) is compared the same way. Game data is only read at test time.
"""

import os
from pathlib import Path
import struct
import unittest

from webtools.core import sifac_efx_sim as sim
from webtools.core import sifac_efx_v0805 as efx
from webtools.core import sifac_ps4_easing as easing

try:
    from tests import sifac_eboot_unicorn as emu
    from tests import sifac_efx_sim_unicorn as rt
except ImportError:                                  # run from tests/
    import sifac_eboot_unicorn as emu
    import sifac_efx_sim_unicorn as rt


_EBOOT = os.environ.get("SIFAC_TEST_EBOOT")
_EFFECTS = os.environ.get("SIFAC_TEST_EFFECT_PAC_DIR")
_HAVE_EBOOT = bool(_EBOOT) and Path(_EBOOT or ".").is_file() and emu.available()
_HAVE_EFFECTS = bool(_EFFECTS) and (Path(_EFFECTS or ".") / "ef.pac").is_file()


# ---------------------------------------------------------------------- synthetic files
def _range(base, var=0.0, flags=0, low=0.0, high=0.0):
    """A 0x18-byte range: base, var, seed (0: the shared stream), flags, min, max."""
    return ("<ffIIff", base, var, 0, flags, low, high)


def _curve(channel, keys, mode=0, length=0.0):
    header = bytearray(efx.CURVE_HEADER_SIZE)
    struct.pack_into("<IBB", header, 0, efx.CURVE_MARKER, 1, 0)       # byte 4: enabled
    struct.pack_into("<IIf", header, 0x0C, channel, mode, length)
    struct.pack_into("<I", header, 0x20, 8)
    struct.pack_into("<I", header, 0x30, len(keys))
    return bytes(header) + b"".join(struct.pack("<IffI", efx.KEY_MARKER, t, v, e) for t, v, e in keys)


def _instance(name="unit", curves=(), **fields):
    """A point-emitter instance. ``fields``: r<record offset in hex>=(struct format, values...)."""
    raw = bytearray(efx.INSTANCE_SIZE)
    raw[0] = 1
    raw[0x28:0x28 + len(name)] = name.encode()
    struct.pack_into("<II", raw, 0xA8, len(curves), 0)
    values = {
        0xB0: _range(1.0),                          # emitter life 1 frame: a t = 0 burst
        0xF8: _range(3.0),                          # particles per emission
        0x16C: ("<3f", 0.0, 0.0, 1.0),              # emit direction
        0x448: _range(5.0),                         # particle life (frames)
        0x1438: ("<I", 3),                          # rotation block flags
        0x1590: _range(60.0),                       # speed
        0x15C0: ("<3f", 1.0, 1.0, 1.0),             # per-axis direction scale
        0x15CC: ("<ff", -100000.0, 100000.0),       # speed clamp
        0x15D8: ("<I", 1),
    }
    for key, value in fields.items():
        values[int(key[1:], 16)] = value
    for offset, (fmt, *args) in values.items():
        struct.pack_into(fmt, raw, offset, *args)
    return bytes(raw) + b"".join(curves)


def _effect(*instances):
    root = bytearray(efx.ROOT_SIZE)
    struct.pack_into("<II", root, 0xA8, 0, len(instances))
    struct.pack_into("<I", root, 0xD4, 60)
    body = bytes(root) + b"".join(instances)
    table = bytes(efx.RESOURCE_TABLE_SIZE)
    return struct.pack("<IIII", efx.MAGIC, 7, 0x10 + len(body) + len(table), 9) + body + table


_BURST = _effect(_instance())
_INFINITE = dict(rb0=_range(0.0), re0=_range(30.0), rf8=_range(30.0), r448=_range(100.0))
_RICH = _effect(_instance(
    r154=_range(20.0, 50.0, 1), rf8=_range(6.0), r448=_range(12.0, 40.0, 1 | 2, 1.0),
    r1590=_range(30.0, 50.0, 1), r15a8=_range(5.0, 50.0, 1),
    r13e8=("<5I", 7, 3, 0, 1, 2),                                   # decay, gravity, wind
    r1234=_range(1.0), r124c=_range(0.0), r1264=_range(-0.05, 20.0, 1),
    r1280=("<3f", 0.0, -1.0, 0.0), r128c=_range(2.0, 20.0, 1),
    r12a8=("<3f", 1.0, 0.0, 0.0), r12b4=("<f", 3.0),
    r1438=("<I", 0x1038003),                                        # spin from slots, three coins
    r143c=_range(180.0, 100.0, 1), r1454=_range(90.0, 100.0, 1), r146c=_range(45.0, 100.0, 1),
    r1484=_range(50.0, 20.0), r149c=_range(50.0, 20.0), r14b4=_range(50.0, 20.0),
    curves=(_curve(0x107, ((0.0, 1.0, 0), (1.0, 0.5, 0))),
            _curve(0x10B, ((0.0, 1.0, 0), (1.0, 0.0, 0))),
            _curve(0x300, ((0.0, 1.0, 0), (1.0, 0.0, 0))))))
_STOPS = _effect(_instance("forever", **dict(_INFINITE, r448=_range(0.0))),       # infinite-life particles
                 _instance("mode2", r24=("<I", 2), **_INFINITE),                  # stop mode 2: kill
                 _instance("runs on", r448=_range(30.0)))                         # finite: runs on
_RATE = _effect(_instance(rb0=_range(0.0), re0=_range(8.0, 50.0, 1), rf8=_range(5.0, 40.0, 1),
                          r110=_range(2.0), r448=_range(6.0)))


class StreamAndRangeTest(unittest.TestCase):
    def test_generator(self):
        s = sim.Stream(1)
        n = s.next15()
        self.assertEqual(s.state, (0x343FD + 0x269EC3) & 0xFFFFFFFF)
        self.assertEqual(n, (s.state >> 16) & 0x7FFF)
        u = sim.Stream(1).unit()
        self.assertEqual(u, n / 32768)
        self.assertEqual(sim.Stream(1).signed(), sim.add(sim.add(u, u), -1.0))
        s = sim.Stream(12345)
        draws = [s.signed() for _ in range(1000)]
        self.assertTrue(all(-1.0 <= r < 1.0 for r in draws))
        self.assertEqual(s.draws, 1000)

    def test_slot_value(self):
        self.assertEqual(sim.slot_value(5.0, 0.0, 2 | 4, 10.0, 1.0, 0.5), 5.0)    # var 0: no clamps
        self.assertEqual(sim.slot_value(5.0, 2.0, 0, 0.0, 0.0, -0.5), 4.0)
        self.assertEqual(sim.slot_value(30.0, 50.0, 1, 0.0, 0.0, -0.5),
                         sim.add(sim.mul(sim.mul(sim.mul(50.0, -0.5), 30.0), sim.PERCENT), 30.0))
        self.assertEqual(sim.slot_value(1.0, 10.0, 2, 0.5, 0.0, -1.0), 0.5)
        self.assertEqual(sim.slot_value(1.0, 10.0, 4, 0.0, 2.0, 1.0), 2.0)

    def test_fast_pow(self):
        base = sim.f(0.95)
        self.assertEqual(sim._fast_pow(base, 0.0), 1.0)
        self.assertEqual(sim._fast_pow(base, 1.0), base)
        self.assertEqual(sim._fast_pow(base, 2.0), sim.mul(base, base))
        self.assertEqual(sim._fast_pow(base, -1.0), sim.div(1.0, base))
        self.assertAlmostEqual(sim._fast_pow(base, 0.5), 0.95 ** 0.5, delta=0.01)   # an approximation


class SimulatorTest(unittest.TestCase):
    def test_one_frame_emitter_is_a_t0_burst(self):
        effect = sim.Effect(_BURST, seed=7)
        em = effect.emitters[0]
        effect.play()
        effect.tick()
        self.assertEqual(len(em.particles), 3)
        self.assertEqual(em.state, 2)                       # emitting ended on the first tick
        self.assertEqual([p.pos for p in em.particles], [[0.0, 0.0, 0.0]] * 3)   # dt = 0: no motion yet
        effect.tick()
        squares = sim.mul(60.0, 60.0)
        speed = sim.mul(squares, sim.div(1.0, sim.sqrt(squares)))               # |v|^2 / |v| (0x4db26c)
        step = sim.mul(sim.mul(speed, 1.0), sim.DT2)
        self.assertEqual([p.pos for p in em.particles], [[0.0, 0.0, step]] * 3)
        for _ in range(3):
            effect.tick()
        self.assertEqual(len(em.particles), 3)
        effect.tick()                                       # age 5 = life: released
        self.assertEqual(em.particles, [])
        self.assertEqual(effect.live, [])
        self.assertFalse(effect.removed)
        effect.tick()
        self.assertEqual(em.state, 3)
        self.assertTrue(effect.removed)

    def test_retrigger_does_not_respawn_a_live_instance(self):
        effect = sim.Effect(_effect(_instance(**_INFINITE)), seed=7)
        em = effect.emitters[0]
        effect.play()
        for _ in range(5):
            effect.tick()
        before = (effect.stream.state, len(em.particles), em.age, em.accum, em.cycle)
        effect.play()                                       # 0x4d6bc7: +0x5f8 set, ignored
        self.assertEqual((effect.stream.state, len(em.particles), em.age, em.accum, em.cycle), before)
        burst = sim.Effect(_BURST, seed=7)
        burst.play()
        burst.tick()
        burst.play()                                        # emitting has ended: a full restart
        self.assertEqual(burst.emitters[0].particles, [])
        self.assertEqual(burst.live, [])
        burst.tick()
        self.assertEqual(len(burst.emitters[0].particles), 3)
        self.assertEqual(len(burst.live), 3)

    def test_rate_and_window_end(self):
        effect = sim.Effect(_effect(_instance(**_INFINITE)), seed=3)
        em = effect.emitters[0]
        effect.play()
        effect.tick()
        self.assertEqual(em.rate, sim.add(sim.div(30.0, 31.0), sim.RATE_EPS))
        self.assertEqual(len(em.particles), 1)              # accum starts at ceil(rate) - rate
        for _ in range(9):
            effect.tick()
        alive = len(em.particles)
        self.assertGreater(alive, 5)
        effect.stop()
        effect.tick()
        self.assertEqual(len(em.particles), alive)          # no spawns after the window end
        self.assertEqual(effect.alpha, sim.add(1.0, sim.mul(-1.0, sim.div(1.0, 30.0))))
        for _ in range(28):
            effect.tick()
        self.assertFalse(effect.removed)
        effect.tick()
        self.assertEqual(effect.alpha, 0.0)
        self.assertTrue(effect.removed)

    def test_window_end_kills_infinite_particles_and_mode_2(self):
        effect = sim.Effect(_STOPS, seed=4)
        effect.play()
        for _ in range(5):
            effect.tick()
        self.assertTrue(all(em.particles for em in effect.emitters))
        effect.stop()
        effect.tick()
        self.assertEqual([len(em.particles) for em in effect.emitters], [0, 0, 3])

    def test_simulate_is_deterministic(self):
        a = sim.simulate(_RICH, seed=5, frames=20)
        self.assertEqual(a, sim.simulate(_RICH, seed=5, frames=20))
        self.assertNotEqual(a, sim.simulate(_RICH, seed=6, frames=20))
        self.assertTrue(any(snap.alpha is not None and snap.alpha < 1.0 for _, snaps in a for snap in snaps))

    def test_unsupported_paths_name_their_branch(self):
        for fields in (dict(r17c=("<I", 1)),                # box emitter
                       dict(r8=("<I", 5)),                  # private stream seed
                       dict(r13e8=("<3I", 8, 1, 3)),        # spin modifier
                       dict(r4ac=("<I", 1))):               # speed death
            with self.assertRaises(sim.Unsupported) as caught:
                sim.Effect(_effect(_instance(**fields)), seed=1)
            self.assertIn("0x4", str(caught.exception))


# ---------------------------------------------------------------------- the eboot's own code
def _same(a, b):
    return struct.pack("<f", a) == struct.pack("<f", b)


def _compare(test, data, *, seed, frames, stop_frame=None, replay_frame=None):
    machine = rt.EfxRuntime(Path(_EBOOT).read_bytes(), data, seed=seed, particles=512,
                            sincosf=easing.msun_sincosf)
    mine = sim.Effect(data, seed=seed)
    machine.start()
    mine.play()
    fl = lambda address: struct.unpack("<f", machine.machine.read(address, 4))[0]
    for frame in range(-1, frames):
        if frame == stop_frame:
            machine.stop()
            mine.stop()
        if frame == replay_frame:
            for emitter in machine.emitters:
                machine._vcall(emitter, 0x40, machine.ctx, 0)
            mine.play()
        if frame >= 0:
            machine.tick()
            mine.tick()
        at = "frame %d" % frame
        test.assertEqual(machine.u32(machine.rng), mine.stream.state, at + " generator")
        for e, (emitter, em) in enumerate(zip(machine.emitters, mine.emitters)):
            test.assertEqual(machine.state(emitter), em.state, "%s emitter %d state" % (at, e))
            for offset, name in ((0x58, "delay"), (0x5C, "life"), (0x60, "age"), (0x64, "rem"), (0x6C, "norm"),
                                 (0x4B0, "cycle"), (0x4B4, "wait"), (0x514, "count"), (0x518, "rate"),
                                 (0x520, "accum")):
                test.assertTrue(_same(fl(emitter + offset), getattr(em, name)),
                                "%s emitter %d %s: %r vs %r" % (at, e, name, fl(emitter + offset), getattr(em, name)))
            particles = machine.particles(emitter)
            test.assertEqual(len(particles), len(em.particles), "%s emitter %d particle count" % (at, e))
            for i, (address, p) in enumerate(zip(particles, em.particles)):
                where = "%s emitter %d particle %d" % (at, e, i)
                test.assertEqual(machine.state(address), p.state, where + " state")
                pairs = [(0x5C, p.life, "life"), (0x60, p.age, "age"), (0x64, p.rem, "rem"), (0x6C, p.norm, "norm"),
                         (0x490, p.speed, "speed"), (0x28C, p.roll_rate, "roll rate"), (0x4A0, p.mult, "mult")]
                pairs += [(0xB4 + 4 * k, p.pos[k], "pos") for k in range(3)]
                pairs += [(0xC0 + 4 * k, p.dir[k], "dir") for k in range(3)]
                pairs += [(0x1FC + 4 * k, p.angle[k], "angle") for k in range(3)]
                if p.alpha is not None:
                    pairs.append((0x2D0, p.alpha, "alpha"))
                for offset, value, name in pairs:
                    test.assertTrue(_same(fl(address + offset), value),
                                    "%s %s: %r vs %r" % (where, name, fl(address + offset), value))
    return mine


@unittest.skipUnless(_HAVE_EBOOT, "SIFAC_TEST_EBOOT and unicorn are required")
class EbootDifferentialTest(unittest.TestCase):
    def test_vtables_name_the_transcribed_functions(self):
        eboot = Path(_EBOOT).read_bytes()
        word = lambda va: struct.unpack_from("<Q", eboot, rt.RELRO_FILE + va - rt.RELRO_VA)[0]
        self.assertEqual([word(rt.EMITTER_VTABLE + s) for s in (0x10, 0x20, 0x40, 0x50)],
                         [rt.INIT, rt.TICK, rt.PLAY, rt.STOP])
        self.assertEqual(word(rt.PARTICLE_VTABLE + 0x20), rt.UPDATE)

    def test_burst_life_and_release(self):
        mine = _compare(self, _BURST, seed=11, frames=8)
        self.assertTrue(mine.removed)

    def test_cone_radial_rotation_curves_decay_gravity_wind(self):
        mine = _compare(self, _RICH, seed=12345, frames=20)
        self.assertGreater(mine.stream.draws, 6 * 10)

    def test_rate_cycle_wait_retrigger_and_window_end(self):
        _compare(self, _RATE, seed=99, frames=30, replay_frame=6, stop_frame=14)


    def test_window_end_stop_modes(self):
        mine = _compare(self, _STOPS, seed=4, frames=12, stop_frame=5)
        self.assertEqual([len(em.particles) for em in mine.emitters], [0, 0, 3])


def _original(name):
    with efx.EffectPacs.open(_EFFECTS) as pacs:
        return next(bytes(f.data) for f in pacs.files() if f.archive.name == name)


@unittest.skipUnless(_HAVE_EFFECTS, "SIFAC_TEST_EFFECT_PAC_DIR is required")
class OriginalCensusTest(unittest.TestCase):
    def test_every_original_effect_is_simulated_or_refused_with_an_address(self):
        supported = []
        with efx.EffectPacs.open(_EFFECTS) as pacs:
            for f in pacs.files():
                try:
                    sim.Effect(bytes(f.data), seed=1)
                except sim.Unsupported as refusal:
                    self.assertRegex(str(refusal), r"0x[0-9a-f]{6}", f.archive.name)
                else:
                    supported.append(f.archive.name)
        self.assertIn("ef_005_cracker.efxa", supported)
        for name in supported:
            effect = sim.Effect(_original(name), seed=3)
            effect.play()
            for _ in range(30):
                effect.tick()


@unittest.skipUnless(_HAVE_EBOOT and _HAVE_EFFECTS,
                     "SIFAC_TEST_EBOOT, unicorn and SIFAC_TEST_EFFECT_PAC_DIR are required")
class OriginalDifferentialTest(unittest.TestCase):
    def test_cracker_matches_the_eboot(self):
        mine = _compare(self, _original("ef_005_cracker.efxa"), seed=540, frames=40)
        self.assertEqual([len(em.particles) for em in mine.emitters], [30, 10])

    def test_other_supported_effects_match_the_eboot(self):
        for name in ("ef_016_starcracker.efxa", "ef_140_mon.efxa"):
            with self.subTest(name):
                _compare(self, _original(name), seed=77, frames=20, stop_frame=12)
