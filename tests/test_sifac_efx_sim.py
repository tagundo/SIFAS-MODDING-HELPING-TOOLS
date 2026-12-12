"""The offline particle simulator (webtools/core/sifac_efx_sim.py).

The always-run tests use synthetic .efx files; some of their expectations are values captured from
the eboot's own code (the GOLDEN_* constants) or the MSVC rand sequence, not the simulator's
arithmetic. With SIFAC_TEST_EBOOT and unicorn, synthetic effects run through the eboot's own
effect, emitter and particle code (tests/sifac_efx_sim_unicorn.py) and are compared with the
simulator bit for bit, frame by frame. With SIFAC_TEST_EFFECT_PAC_DIR as well, the supported
original effects are compared the same way. Game data is only read at test time.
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
        0x20: ("<I", 1),                            # played when the effect plays (0 = when it stops)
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
_FINITE = dict(rb0=_range(6.0), re0=_range(30.0), rf8=_range(30.0), r448=_range(4.0))   # emits 6 frames
_AT_STOP = _effect(_instance("at play", **_INFINITE),
                   _instance("at stop, infinite", r20=("<I", 0), **_INFINITE),
                   _instance("at stop, finite", r20=("<I", 0), **_FINITE))
# Colour (rec 0x4d4.. and the alpha slot 0x4ec) and the scale slots (rec 0x155c uniform, 0x1514 /
# 0x152c / 0x1544 per axis) with curves 0x100..0x103 and 0x300 on some of them.
_SIZED = _effect(_instance(
    "sized", r4d4=("<3f", 1.0, 0.75, 0.5), r4ec=_range(0.8, 0.0, 6, 0.0, 1.0),
    r155c=_range(0.2), r1514=_range(0.2), r152c=_range(0.3), r1544=_range(1.0),
    r154=_range(10.0, 50.0, 1), r448=_range(9.0),
    curves=(_curve(0x100, ((0.0, 0.5, 0), (1.0, 2.0, 0))),
            _curve(0x102, ((0.0, 1.0, 0), (0.5, 3.0, 0), (1.0, 0.25, 0))),
            _curve(0x300, ((0.0, 1.0, 0), (1.0, 0.0, 0))))),
    _instance("plain", r4d4=("<3f", 0.25, 0.5, 1.0), r4ec=_range(0.6), r155c=_range(1.5),
              r1514=_range(2.0), r152c=_range(4.0), r1544=_range(0.5), **_INFINITE))
_IDENTITY = dict(r38c=("<I", 7), r30c=_range(1.0), r324=_range(1.0), r33c=_range(1.0))


# The MSVC rand() sequence for srand(1): state * 214013 + 2531011, bits 16..30.
MSVC_RAND_SEED_1 = (41, 18467, 6334, 26500, 19169, 15724, 11478, 29358, 26962, 24464)

# Captured from the eboot's own code (EfxRuntime) for _RICH, seed 12345: after update 10, the
# generator state and the bits of the first three particles' positions; and for _INFINITE with
# seed 3, the effect stopped before update 5, the alpha byte +0x6f after updates 5..40 and the
# state +0x80 after each.
GOLDEN_RICH_10 = (0x7CC16B19, [[0x3D0FFA36, 0x3F4495C8, 0x40604A54], [0x3F8F32E8, 0x3E720039, 0x3FC5A7F3],
                                [0x3ECCFBC6, 0x3E967224, 0x3FCAFA2A]])
GOLDEN_FADE = [(246, 2), (238, 2), (229, 2), (221, 2), (212, 2), (204, 2), (195, 2), (187, 2), (178, 2), (169, 2),
               (161, 2), (153, 2), (144, 2), (135, 2), (127, 2), (118, 2), (110, 2), (101, 2), (93, 2), (84, 2),
               (76, 2), (67, 2), (59, 2), (50, 2), (42, 2), (33, 2), (25, 2), (16, 2), (8, 2), (0, 4), (0, 5),
               (0, 6), (0, 6), (0, 6), (0, 6), (0, 6)]


class StreamAndRangeTest(unittest.TestCase):
    def test_generator(self):
        s = sim.Stream(1)
        self.assertEqual([s.next15() for _ in MSVC_RAND_SEED_1], list(MSVC_RAND_SEED_1))
        s = sim.Stream(1)
        n = s.next15()
        self.assertEqual(s.state, (0x343FD + 0x269EC3) & 0xFFFFFFFF)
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
        self.assertFalse(effect.finished)
        effect.tick()
        self.assertEqual(em.state, 3)
        self.assertEqual(effect.state, 4)                   # 0x41ea6f: every emitter in state 3
        self.assertTrue(effect.finished)
        effect.tick()
        effect.tick()
        self.assertEqual(effect.state, 6)

    def test_retrigger_does_not_respawn_a_live_instance(self):
        effect = sim.Effect(_effect(_instance(**_INFINITE)), seed=7)
        em = effect.emitters[0]
        effect.play()
        for _ in range(5):
            effect.tick()
        before = (effect.stream.state, len(em.particles), em.age, em.accum, em.cycle)
        em.play()                                           # 0x4d6bc7: +0x5f8 set, ignored
        effect.play()                                       # 0x41d14b: the effect is not in state 0
        self.assertEqual((effect.stream.state, len(em.particles), em.age, em.accum, em.cycle), before)
        burst = sim.Effect(_BURST, seed=7)
        burst.play()
        burst.tick()
        burst.emitters[0].play()                            # emitting has ended: a full restart
        self.assertEqual(burst.emitters[0].particles, [])
        self.assertEqual(burst.live, [])
        burst.tick()
        self.assertEqual(len(burst.emitters[0].particles), 3)
        self.assertEqual(len(burst.live), 3)

    def test_a_stopped_infinite_emitter_is_not_played_again(self):
        effect = sim.Effect(_effect(_instance(**_INFINITE), _instance(**_FINITE)), seed=7)
        infinite, finite = effect.emitters
        effect.play()
        for _ in range(3):
            effect.tick()
        for em in effect.emitters:
            em.stop()
        effect.tick()
        for em in effect.emitters:
            em.play()                                       # 0x4d6bd5: +0x601 bit 0 = +0x600 & 0x100
        self.assertEqual((infinite.f5f8, infinite.f510), (0, 0))
        self.assertEqual(finite.f5f8, 1)                    # still running on: 0x4d6bc7 ignores the play
        for _ in range(6):
            effect.tick()
        self.assertEqual(finite.f5f8, 0)
        finite.play()                                       # a finite life slot: restarted (0x4d74a0)
        self.assertEqual((finite.f5f8, finite.f510, finite.f600), (1, 2, 0))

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
        self.assertEqual(effect.state, 2)
        effect.tick()
        self.assertEqual(len(em.particles), alive)          # no spawns after the window end
        self.assertEqual(effect.alpha, sim.sub(1.0, sim.div(1.0, 30.0)))
        self.assertEqual(effect.alpha_byte, 246)            # 255 * 29 / 30 = 246.5, truncated
        effect.stop()                                       # 0x41d4f8: a second stop does nothing
        self.assertEqual((effect.state, effect.fade_t), (2, 1.0))
        for _ in range(28):
            effect.tick()
        self.assertFalse(effect.finished)
        effect.tick()
        self.assertEqual((effect.alpha, effect.alpha_byte, effect.state), (0.0, 0, 4))
        self.assertTrue(effect.finished)

    def test_effect_states(self):
        early = sim.Effect(_BURST, seed=1)
        early.stop()                                        # 0x41d4ef: state 0 -> 3
        early.play()                                        # not state 0: nothing
        self.assertEqual((early.state, early.emitters[0].state), (3, 0))
        cut = sim.Effect(_BURST, seed=1)
        cut.play()
        cut.stop(0.0)                                       # no fade: state 3
        self.assertEqual((cut.state, cut.alpha, cut.alpha_byte), (3, 1.0, 0xFF))
        empty = sim.Effect(_effect(), seed=1)               # no emitters (as ef_089_cybermon_off)
        empty.play()
        states = []
        for _ in range(4):
            empty.tick()
            states.append(empty.state)
        self.assertEqual(states, [4, 5, 6, 6])
        fading = sim.Effect(_BURST, seed=1)                 # every emitter ends during the fade
        fading.play()
        fading.tick()
        fading.stop()
        frozen = None
        while fading.state == 2:
            fading.tick()
            frozen = (fading.alpha, fading.alpha_byte) if fading.state == 2 else frozen
        self.assertEqual(fading.state, 4)
        self.assertLess(fading.fade_t, 30.0)                # 0x41d750 is skipped once the tick sets 4
        self.assertEqual((fading.alpha, fading.alpha_byte), frozen)

    def test_window_end_kills_infinite_particles_and_mode_2(self):
        effect = sim.Effect(_STOPS, seed=4)
        effect.play()
        for _ in range(5):
            effect.tick()
        self.assertTrue(all(em.particles for em in effect.emitters))
        effect.stop()
        effect.tick()
        self.assertEqual([len(em.particles) for em in effect.emitters], [0, 0, 3])

    def test_play_at_stop(self):
        effect = sim.Effect(_AT_STOP, seed=2)
        effect.play()
        self.assertEqual([em.state for em in effect.emitters], [1, 0, 0])
        effect.stop()
        # 0x41d569 plays the record +0x20 = 0 emitters right after stopping them: the infinite one
        # is refused by 0x4d6bd5, the finite one starts
        self.assertEqual([em.state for em in effect.emitters], [1, 0, 1])

    def test_simulate_is_deterministic(self):
        a = sim.simulate(_RICH, seed=5, frames=20)
        self.assertEqual(a, sim.simulate(_RICH, seed=5, frames=20))
        self.assertNotEqual(a, sim.simulate(_RICH, seed=6, frames=20))
        self.assertTrue(any(snap.alpha is not None and snap.alpha < 1.0 for frame in a for snap in frame.particles))
        self.assertTrue(all(frame.render is None for frame in a))

    def test_simulate_keeps_the_whole_fade(self):
        frames = sim.simulate(_effect(_instance(**_INFINITE)), seed=3, frames=100, stop_frame=10)
        self.assertEqual(len(frames), 10 + 30)
        self.assertEqual([f.state for f in frames], [1] * 10 + [2] * 29 + [4])
        self.assertEqual(frames[-1].alpha_byte, 0)

    def test_render_is_opt_in(self):
        plain = sim.simulate(_SIZED, seed=8, frames=12)
        drawn = sim.simulate(_SIZED, seed=8, frames=12, render=True)
        self.assertEqual([f._replace(render=None) for f in drawn], plain)
        sized = [r for r in drawn[3].render if r.emitter == 0]
        self.assertTrue(sized and all(len(r.size) == 3 and len(r.colour) == 4 for r in sized))
        plain = [r for r in drawn[3].render if r.emitter == 1]
        self.assertEqual({r.size for r in plain}, {(sim.mul(1.5, 2.0), sim.mul(1.5, 4.0), sim.mul(1.5, 0.5))})
        self.assertEqual({r.colour for r in plain}, {(0.25, 0.5, 1.0, sim.f(0.6))})

    def test_unsupported_paths_name_their_branch(self):
        group = bytearray(efx.GROUP_SIZE)
        group[0] = 3                                        # a group node at the top level
        refused = [_effect(_instance(**fields)) for fields in (
            dict(r17c=("<I", 1)),                           # box emitter
            dict(r8=("<I", 5)),                             # private stream seed
            dict(r13e8=("<3I", 8, 1, 3)),                   # spin modifier
            dict(r4ac=("<I", 1)),                           # speed death
            dict(r38c=("<I", 1), r27c=_range(5.0)),         # a local position
            dict(r38c=("<I", 4), r30c=_range(1.0, 10.0), r324=_range(1.0), r33c=_range(1.0)),
            dict(r37c=("<I", 2)),                           # rotation from the effect quaternion
            dict(r384=("<I", 2)),                           # bone / camera placement
            dict(r388=("<I", 1)),                           # the position follows the camera
            dict(r3a4=("<iI", 0, 1)),                       # attached to a model
            dict(curves=(_curve(0x107, ((0.0, 1.0, 0),)),)),
            dict(curves=(_curve(0x107, ((0.0, 1.0, 0), (0.5, 0.0, 0), (0.75, 1.0, 0))),)),
            dict(curves=(_curve(0x300, ((0.0, 1.0, 0), (1.0, 0.0, 20))),)))]
        for data in refused + [_effect(bytes(group))]:
            with self.assertRaises(sim.Unsupported) as caught:
                sim.Effect(data, seed=1)
            self.assertRegex(str(caught.exception), r"\(0x[0-9a-f]{5,6}\)")
        tinted = _effect(_instance(r52c=("<I", 0x2000)))
        sim.Effect(tinted, seed=1)                          # the parent colour only matters to render
        with self.assertRaisesRegex(sim.Unsupported, r"0x4def6f"):
            sim.Effect(tinted, seed=1, render=True)

    def test_golden_values_from_the_eboot(self):
        effect = sim.Effect(_RICH, seed=12345)
        effect.play()
        for _ in range(11):
            effect.tick()
        state, positions = GOLDEN_RICH_10
        self.assertEqual(effect.stream.state, state)
        mine = [p for em in effect.emitters for p in em.particles][:3]
        self.assertEqual([[struct.unpack("<I", struct.pack("<f", v))[0] for v in p.pos] for p in mine], positions)
        effect = sim.Effect(_effect(_instance(**_INFINITE)), seed=3)
        effect.play()
        series = []
        for frame in range(41):
            if frame == 5:
                effect.stop()
            effect.tick()
            if frame >= 5:
                series.append((effect.alpha_byte, effect.state))
        self.assertEqual(series, GOLDEN_FADE)


# ---------------------------------------------------------------------- the eboot's own code
def _same(a, b):
    return struct.pack("<f", a) == struct.pack("<f", b)


def _compare(test, data, *, seed, frames, events=None, level="effect", render=False, play=True):
    """Run ``data`` in the eboot and in the simulator and compare after every update.

    ``level`` "effect": the effect object's play / stop / update (0x41d140 / 0x41d4d0 / 0x41d700);
    "emitter": the emitters' own play / stop / tick, as the old window end called them.
    ``events``: {frame: [action]} before that frame's update (frame -1: before any), an action is
    "play", "stop" or ("stop", duration)."""
    machine = rt.EfxRuntime(Path(_EBOOT).read_bytes(), data, seed=seed, particles=512,
                            sincosf=easing.msun_sincosf)
    mine = sim.Effect(data, seed=seed, render=render)
    effect = level == "effect"
    machine.create()
    if play:
        if effect:
            machine.effect_play()
            mine.play()
        else:
            machine.play()
            for em in mine.emitters:
                em.play()
    fl = lambda address: struct.unpack("<f", machine.machine.read(address, 4))[0]
    for frame in range(-1, frames):
        for action in (events or {}).get(frame, ()):
            name, *arg = (action,) if isinstance(action, str) else action
            if name == "play" and effect:
                machine.effect_play()
                mine.play()
            elif name == "play":
                machine.play()
                for em in mine.emitters:
                    em.play()
            elif effect:
                machine.effect_stop(*arg)
                mine.stop(*arg)
            else:
                machine.stop()
                for em in mine.emitters:
                    em.stop()
        if frame >= 0:
            if effect:
                machine.effect_update()
                mine.tick()
            else:
                machine.tick()
                mine.tick_emitters()
        at = "frame %d" % frame
        test.assertEqual(machine.u32(machine.rng), mine.stream.state, at + " generator")
        if effect:
            state, value, byte, t = machine.effect_fields()
            test.assertEqual((state, byte), (mine.state, mine.alpha_byte), at + " effect state, alpha byte")
            test.assertTrue(_same(value, mine.alpha) and _same(t, mine.fade_t),
                            "%s effect alpha %r / %r, t %r / %r" % (at, value, mine.alpha, t, mine.fade_t))
        for e, (emitter, em) in enumerate(zip(machine.emitters, mine.emitters)):
            test.assertEqual(machine.state(emitter), em.state, "%s emitter %d state" % (at, e))
            for offset, name in ((0x58, "delay"), (0x5C, "life"), (0x60, "age"), (0x64, "rem"), (0x6C, "norm"),
                                 (0x4B0, "cycle"), (0x4B4, "wait"), (0x514, "count"), (0x518, "rate"),
                                 (0x520, "accum")):
                test.assertTrue(_same(fl(emitter + offset), getattr(em, name)),
                                "%s emitter %d %s: %r vs %r" % (at, e, name, fl(emitter + offset), getattr(em, name)))
            flags = machine.machine.read(emitter + 0x5F8, 3) + machine.machine.read(emitter + 0x601, 1)
            test.assertEqual(tuple(flags), (em.f5f8, em.f5f9, em.f5fa, (em.f600 >> 8) & 0xFF),
                             "%s emitter %d +0x5f8 / +0x5f9 / +0x5fa / +0x601" % (at, e))
            test.assertEqual(machine.u32(emitter + 0x510), em.f510, "%s emitter %d +0x510" % (at, e))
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
                if render:
                    pairs += [(0x150 + 4 * k, p.size[k], "size") for k in range(3)]
                    pairs += [(0x2FC + 4 * k, p.colour[k], "colour") for k in range(4)]
                for offset, value, name in pairs:
                    test.assertTrue(_same(fl(address + offset), value),
                                    "%s %s: %r vs %r" % (where, name, fl(address + offset), value))
    return mine, machine


@unittest.skipUnless(_HAVE_EBOOT, "SIFAC_TEST_EBOOT and unicorn are required")
class EbootDifferentialTest(unittest.TestCase):
    def test_vtables_name_the_transcribed_functions(self):
        eboot = Path(_EBOOT).read_bytes()
        word = lambda va: struct.unpack_from("<Q", eboot, rt.RELRO_FILE + va - rt.RELRO_VA)[0]
        self.assertEqual([word(rt.EMITTER_VTABLE + s) for s in (0x10, 0x20, 0x40, 0x50)],
                         [rt.INIT, rt.TICK, rt.PLAY, rt.STOP])
        self.assertEqual(word(rt.PARTICLE_VTABLE + 0x20), rt.UPDATE)
        # the effect object: play, stop, is_finished, update (0x41d6a0 jumps to 0x41d700)
        self.assertEqual([word(rt.EFFECT_VTABLE + s) for s in (0x10, 0x20, 0x38, 0x40)],
                         [rt.EFFECT_PLAY, rt.EFFECT_STOP, 0x41D690, 0x41D6A0])
        code = eboot[emu.IMAGE_OFFSET:]
        self.assertEqual(code[0x41D6A0:0x41D6A5], b"\xe9" + struct.pack("<i", rt.EFFECT_UPDATE - 0x41D6A5))
        table = [rt.EFFECT_STATES + struct.unpack_from("<i", code, rt.EFFECT_STATES + 4 * i)[0] for i in range(5)]
        self.assertEqual(table, [0x41D72A, 0x41D740, 0x41D72A, rt.STATE_4, rt.STATE_5])     # states 1..5
        self.assertEqual(code[0x41D73B:0x41D740], b"\xe9" + struct.pack("<i", 0x41D8F0 - 0x41D740))  # jmp tick
        self.assertEqual(code[0x41D74B:0x41D750], b"\xe8" + struct.pack("<i", 0x41D8F0 - 0x41D750))  # call tick
        self.assertEqual(struct.unpack_from("<f", code, 0x5F998C)[0], sim.STOP_FADE)          # window end
        self.assertEqual(struct.unpack_from("<f", code, 0x636300)[0], sim.ALPHA_SCALE)

    def test_burst_life_and_release(self):
        mine, machine = _compare(self, _BURST, seed=11, frames=10)
        self.assertEqual(mine.state, 6)
        self.assertEqual(machine.releases, 1)               # state 4 called root vt+0x60 once

    def test_cone_radial_rotation_curves_decay_gravity_wind(self):
        mine, _ = _compare(self, _RICH, seed=12345, frames=20)
        self.assertGreater(mine.stream.draws, 6 * 10)

    def test_rate_cycle_wait_retrigger_and_window_end(self):
        _compare(self, _RATE, seed=99, frames=30, events={6: ["play"], 14: ["stop"]}, level="emitter")
        _compare(self, _RATE, seed=99, frames=30, events={6: ["play"], 14: ["stop"], 16: ["stop"]})

    def test_play_after_stop(self):
        # 0x4d6bd5 reads the stop flag +0x600 & 0x100 as byte +0x601 bit 0
        data = _effect(_instance("infinite", **_INFINITE), _instance("finite", **_FINITE))
        _compare(self, data, seed=21, frames=16, events={3: ["stop"], 5: ["play"], 9: ["play"]}, level="emitter")

    def test_effect_fade_states_and_early_stops(self):
        _compare(self, _effect(_instance(**_INFINITE)), seed=3, frames=42, events={5: ["stop"], 9: ["stop"]})
        _compare(self, _BURST, seed=5, frames=12, events={1: ["stop"]})        # done during the fade
        _compare(self, _BURST, seed=5, frames=6, events={-1: ["stop", "play"]}, play=False)
        _compare(self, _BURST, seed=5, frames=10, events={2: [("stop", 0.0)]})
        _compare(self, _effect(), seed=5, frames=5)                             # no emitters

    def test_play_at_stop(self):
        _compare(self, _AT_STOP, seed=2, frames=16, events={4: ["stop"]})

    def test_window_end_stop_modes(self):
        mine, _ = _compare(self, _STOPS, seed=4, frames=12, events={5: ["stop"]})
        self.assertEqual([len(em.particles) for em in mine.emitters], [0, 0, 3])

    def test_identity_local_transforms(self):
        R = _range
        cone = dict(_INFINITE, r154=R(20.0, 50.0, 1))
        for name, fields in (("flags clear", {}), ("identity slots", _IDENTITY),
                             ("position modes", dict(_IDENTITY, r378=("<I", 2))),
                             ("position mode 4, rotation 4, scale 4", dict(_IDENTITY, r378=("<3I", 4, 4, 4))),
                             ("rotation 0, scale 0", dict(r37c=("<2I", 0, 0))),
                             ("negative zero slots", dict(r38c=("<I", 3), r27c=R(-0.0), r2c4=R(-0.0))),
                             ("zero emit direction", dict(r16c=("<3f", 0.0, 0.0, 0.0)))):
            with self.subTest(name):
                _compare(self, _effect(_instance(**dict(cone, **fields))), seed=31, frames=8)

    def test_refused_local_transforms_take_code_the_harness_does_not_model(self):
        for fields, called in ((dict(r384=("<I", 2)), "0x442ed0"),        # camera placement 0x4d3851
                               (dict(r37c=("<I", 2)), "0x5dddb0")):       # the effect quaternion
            data = _effect(_instance(**dict(_INFINITE, **fields)))
            with self.assertRaises(sim.Unsupported):
                sim.Effect(data, seed=1)
            machine = rt.EfxRuntime(Path(_EBOOT).read_bytes(), data, seed=1, particles=64,
                                    sincosf=easing.msun_sincosf)
            machine.create()
            machine.effect_play()
            with self.assertRaisesRegex(emu.EmulationError, called):
                for _ in range(3):
                    machine.effect_update()

    def test_render_size_and_colour(self):
        _compare(self, _SIZED, seed=8, frames=14, render=True, events={9: ["stop"]})

    def test_golden_values_are_the_eboot_s(self):
        machine = rt.EfxRuntime(Path(_EBOOT).read_bytes(), _RICH, seed=12345, particles=512,
                                sincosf=easing.msun_sincosf)
        machine.create()
        machine.effect_play()
        for _ in range(11):
            machine.effect_update()
        particles = [p for e in machine.emitters for p in machine.particles(e)][:3]
        self.assertEqual((machine.u32(machine.rng), [[machine.u32(p + 0xB4 + 4 * k) for k in range(3)]
                                                     for p in particles]), GOLDEN_RICH_10)
        machine = rt.EfxRuntime(Path(_EBOOT).read_bytes(), _effect(_instance(**_INFINITE)), seed=3,
                                particles=512, sincosf=easing.msun_sincosf)
        machine.create()
        machine.effect_play()
        series = []
        for frame in range(41):
            if frame == 5:
                machine.effect_stop()
            machine.effect_update()
            if frame >= 5:
                state, _, byte, _ = machine.effect_fields()
                series.append((byte, state))
        self.assertEqual(series, GOLDEN_FADE)


def _original(name):
    with efx.EffectPacs.open(_EFFECTS) as pacs:
        return next(bytes(f.data) for f in pacs.files() if f.archive.name == name)


SUPPORTED = ["ef_005_cracker.efxa", "ef_016_starcracker.efxa", "ef_089_cybermon_off.efxa", "ef_140_mon.efxa"]


@unittest.skipUnless(_HAVE_EFFECTS, "SIFAC_TEST_EFFECT_PAC_DIR is required")
class OriginalCensusTest(unittest.TestCase):
    def test_every_original_effect_is_simulated_or_refused_with_an_address(self):
        supported = []
        with efx.EffectPacs.open(_EFFECTS) as pacs:
            for f in pacs.files():
                try:
                    sim.Effect(bytes(f.data), seed=1, render=True)
                except sim.Unsupported as refusal:
                    self.assertRegex(str(refusal), r"\(0x[0-9a-f]{5,6}\)", f.archive.name)
                else:
                    supported.append(f.archive.name)
        self.assertEqual(sorted(supported), SUPPORTED)
        for name in supported:
            frames = sim.simulate(_original(name), seed=3, frames=60, stop_frame=20, render=True)
            self.assertTrue(frames[-1].state == 4 or len(frames) == 60)


@unittest.skipUnless(_HAVE_EBOOT and _HAVE_EFFECTS,
                     "SIFAC_TEST_EBOOT, unicorn and SIFAC_TEST_EFFECT_PAC_DIR are required")
class OriginalDifferentialTest(unittest.TestCase):
    def test_cracker_matches_the_eboot(self):
        mine, _ = _compare(self, _original("ef_005_cracker.efxa"), seed=540, frames=40, render=True)
        self.assertEqual([len(em.particles) for em in mine.emitters], [30, 10])

    def test_other_supported_effects_match_the_eboot(self):
        for name, frames in (("ef_016_starcracker.efxa", 46), ("ef_140_mon.efxa", 46), ("ef_089_cybermon_off.efxa", 4)):
            with self.subTest(name):
                mine, _ = _compare(self, _original(name), seed=77, frames=frames, events={12: ["stop"]}, render=True)
                self.assertTrue(mine.finished)
