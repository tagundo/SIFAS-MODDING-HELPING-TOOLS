"""Per-frame SIFAC stage DoF: synthetic timelines, exact keys, and the eboot's own code.

With SIFAC_TEST_EBOOT set and unicorn installed, the listener, the per-frame
update and the timeline player of the eboot run under emulation and every frame's
DoF object, parameter block and track clock is compared bit for bit with
``simulate``. SIFAC_TEST_SONG_ZIP (with SIFAC_TOOLS_DIR) adds the original scene
timelines of 0340, 0010 and 0540 and ``s_camera_common_env_datas``.
"""
import os
from pathlib import Path
from struct import pack
import unittest
import zipfile

import numpy as np

from webtools.core import sifac_ps4_easing as easing
from webtools.core import sifac_stage_dof_schedule as dof
from webtools.core import sifac_stage_source

try:
    from tests import sifac_eboot_unicorn as emu
except ImportError:                                  # run from tests/
    import sifac_eboot_unicorn as emu


F = np.float32
bits = easing.f32_bits
P = [20, 8, 0.7, 0.7, 1, 5, -1, 0.7, 0.7, 1, 5, -1]
DEFAULTS = [1.0, 3.0, 0.5, 10.0, 40.0, 0.25]
_EBOOT = os.environ.get("SIFAC_TEST_EBOOT")
_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")
_HAVE_EBOOT = bool(_EBOOT and Path(_EBOOT).is_file() and emu.available())
_HAVE_SONGS = bool(_SONGS and Path(_SONGS).is_file() and os.environ.get("SIFAC_TOOLS_DIR"))


def timeline(events):
    """One kind-0 track; a start reference at the frame and an end reference after the duration."""
    commands = [pack("<IIHHI", frame, duration, opcode, len(payload), 0) + payload
                for frame, duration, opcode, payload in events]
    offsets = [sum(len(command) for command in commands[:index]) for index in range(len(commands))]
    references = sorted([(frame, 0, 1, offset) for (frame, _, _, _), offset in zip(events, offsets)]
                        + [(frame + duration, 1, 0, offset) for (frame, duration, _, _), offset in zip(events, offsets)])
    refs = b"".join(pack("<II", mark, offset) for _, _, mark, offset in references)
    body = pack("<4I", 0, 1, len(references), 0) + refs + b"".join(commands)
    return pack("<4s5I", b"BTL\0", 1, len(references), len(commands), 1, len(body) + 4) + body


def far(x, y, rate, time=0.0, curve=0):
    return pack("<ffffi", x, y, rate, time, curve)


def near(x, y, rate, time=0.0, curve=0):
    return pack("<ffffi", x, y, rate, time, curve)


def still_inputs(fov=0.5, interest=(0.0, 0.0, 10.0), bones=None):
    def inputs(frame, time):
        return dof.FrameInputs(camera_position=(0.0, 0.0, 0.0), camera_fov=fov, interest_position=interest,
                               member_bones=bones if bones is not None else {})
    return inputs


def run(events, frames=40, **options):
    options.setdefault("defaults", DEFAULTS)
    options.setdefault("init_time", 0.0)
    options.setdefault("camera_times", dof.camera_clock(frames, lead=0.0))
    options.setdefault("env_p", P)
    options.setdefault("inputs", still_inputs())
    return dof.simulate(timeline(events), **options)


def params(record):
    return tuple(bits(v) for v in record.params)


def f32(*values):
    return tuple(bits(F(v)) for v in values)


def mix(f, start, target):
    """A block lane after easing f: f * target + (1 - f) * start, in f32 steps."""
    f = F(f)
    return F(F(f * F(target)) + F(F(F(1.0) - f) * F(start)))


class TimelineTests(unittest.TestCase):
    def test_immediate_far_and_near(self):
        records = run([(0, 1, 105, far(2.5, 6.5, 0.75)), (3, 1, 107, near(0.5, 1.5, 0.25))])
        self.assertEqual(params(records[0]), f32(1, 3, 0.5, 2.5, 6.5, 0.75))
        self.assertEqual(params(records[2]), f32(1, 3, 0.5, 2.5, 6.5, 0.75))
        self.assertEqual(params(records[3]), f32(0.5, 1.5, 0.25, 2.5, 6.5, 0.75))
        self.assertEqual(records[3].enable, 1)
        self.assertTrue(all(record.submitted for record in records))

    def test_transition_reaches_the_target_after_time_frames(self):
        for curve in (0, 1, 3):
            records = run([(10, 1, 105, far(2.0, 4.0, 0.8, 4.0, curve))])
            self.assertEqual(params(records[9]), f32(*DEFAULTS), curve)
            for k in range(1, 5):                      # elapsed k after the update of frame 9 + k
                command = easing.ease(F(F(k) / F(4.0)), curve)      # the command block eases
                base = easing.ease(F(F(k) / F(4.0)), 0)             # the base block is linear
                rate = F(mix(command, 0.0, 0.8) + mix(base, 0.25, 0.0))
                self.assertEqual(params(records[9 + k]),
                                 f32(1, 3, 0.5, mix(command, 2.0, 2.0), mix(command, 4.0, 4.0), rate), (curve, k))
            self.assertEqual(params(records[13]), f32(1, 3, 0.5, 2.0, 4.0, 0.8))
            self.assertEqual(params(records[30]), params(records[13]))

    def test_fade_and_reset_return_to_the_defaults(self):
        records = run([(0, 1, 105, far(2.0, 4.0, 0.8)), (0, 1, 107, near(0.2, 0.4, 0.6)),
                       (5, 1, 109, pack("<f", 0.0)), (8, 1, 105, far(5.0, 6.0, 0.9)), (12, 1, 112, pack("<B3xf", 0, 1.0))])
        self.assertEqual(params(records[4]), f32(0.2, 0.4, 0.6, 2.0, 4.0, 0.8))
        self.assertEqual(params(records[5]), f32(*DEFAULTS))
        self.assertEqual(params(records[8]), f32(1, 3, 0.5, 5.0, 6.0, 0.9))
        self.assertEqual(params(records[12]), f32(*DEFAULTS))

    def test_far_fade_keeps_the_near_command(self):
        records = run([(0, 1, 105, far(2.0, 4.0, 0.8)), (0, 1, 107, near(0.2, 0.4, 0.6)),
                       (2, 1, 110, pack("<f", 0.0)), (4, 1, 111, pack("<f", 0.0))])
        self.assertEqual(params(records[2]), f32(0.2, 0.4, 0.6, 10.0, 40.0, 0.25))
        self.assertEqual(params(records[4]), f32(*DEFAULTS))

    def test_autofocus_follows_the_interest_and_the_fov(self):
        focus = [(0, 1, 112, pack("<B3xf", 1, 1.5))]
        fov = F(F(10.0) / dof._RAD2DEG)
        record = run(focus, inputs=still_inputs(fov=fov))[3]
        degrees = F(fov * dof._RAD2DEG)
        k = F(min(F(1.0), F(F(F(20) - degrees) / F(12))) * F(1.5))
        self.assertEqual(params(record), f32(0, 9.0, min(F(k * F(0.7)), F(1)), 11.0, 15.0, min(F(k * F(0.7)), F(1))))
        wide = run(focus, inputs=still_inputs(fov=F(F(20.0) / dof._RAD2DEG) * F(1.001)))[3]
        self.assertEqual(params(wide), f32(*DEFAULTS))                    # the rates are not zeroed
        hidden = run(focus, inputs=still_inputs(interest=None))
        self.assertFalse(hidden[3].submitted)
        self.assertEqual(params(hidden[3]), f32(*DEFAULTS))

    def test_member_target_follows_the_bone(self):
        member = pack("<iffffffi", 9, 1.0, 4.0, 0.7, -1.0, 0.5, 0.0, 0)
        records = run([(0, 1, 106, member)], inputs=still_inputs(bones={9: (0.0, 0.0, 6.0)}))
        self.assertEqual(params(records[2]), f32(0, 5.0, 0.5, 7.0, 10.0, 0.7))
        missing = run([(0, 1, 106, member)], inputs=still_inputs(bones={}))
        self.assertEqual(params(missing[2]), f32(0, 0, 0.5, 0, 0, 0.7))
        with self.assertRaisesRegex(dof.MissingInputError, "member_bones"):
            run([(0, 1, 106, member)], inputs=None)

    def test_missing_inputs_and_unmodeled_commands(self):
        focus = [(0, 1, 112, pack("<B3xf", 1, 1.0))]
        with self.assertRaisesRegex(dof.MissingInputError, "FrameInputs"):
            run(focus, inputs=None)
        with self.assertRaisesRegex(dof.MissingInputError, "env_p"):
            run(focus, env_p=None)
        with self.assertRaisesRegex(ValueError, "does not model op 130"):
            run([(4, 1, 130, b"\0" * 8)])
        with self.assertRaisesRegex(ValueError, "unexpected payload size"):
            run([(0, 1, 105, pack("<ffff", 1, 2, 3, 4))])
        with self.assertRaisesRegex(ValueError, "six floats"):
            dof.DofSimulator([1, 2, 3])
        records = run([(0, 1, 100, b"\0" * 64), (1, 1, 103, b"\0" * 4)])
        self.assertEqual(params(records[5]), f32(*DEFAULTS))

    def test_rewind_refires_only_the_exact_frame(self):
        events = [(5, 1, 105, far(1.0, 2.0, 0.1)), (15, 1, 105, far(3.0, 4.0, 0.2)),
                  (18, 1, 105, far(5.0, 6.0, 0.3))]
        times = dof.camera_clock(20, lead=0.0) + [F(15), F(16), F(17), F(18), F(19)]
        records = run(events, camera_times=times)
        self.assertEqual(params(records[20])[3:], f32(5, 6, 0.3))
        self.assertEqual([params(record)[3:] for record in records[21:]],
                         [f32(3, 4, 0.2)] * 3 + [f32(5, 6, 0.3)] * 2)
        back = run(events, camera_times=dof.camera_clock(20, lead=0.0) + [F(16)])
        self.assertEqual(params(back[21])[3:], f32(5, 6, 0.3))           # no event at exactly 16

    def test_init_time_and_clock(self):
        records = run([(3, 1, 105, far(2.0, 4.0, 0.8))], init_time=5.0,
                      camera_times=dof.camera_clock(4, lead=5.0))
        self.assertEqual(params(records[0])[3:], f32(2, 4, 0.8))
        self.assertEqual([record.camera_time for record in records], [5.0, 6.0, 7.0, 8.0, 9.0])
        with self.assertRaises(ValueError):
            dof.camera_clock(3, lead=float("nan"))


class KeyTests(unittest.TestCase):
    def test_hold_and_linear_keys_round_trip(self):
        values = [F(1.0)] * 5 + [F(1.0) + F(k) * F(0.25) for k in range(1, 5)] + [F(2.0)] * 3
        keys = dof.reduce_keys(values)
        self.assertEqual([(frame, mode) for frame, _, mode in keys], [(0, "hold"), (4, "linear"), (8, "hold")])
        self.assertEqual([bits(v) for v in dof.expand_keys(keys, len(values))], [bits(v) for v in values])

    def test_eased_values_keep_every_needed_key(self):
        values = [easing.ease(F(F(k) / F(30)), 3) for k in range(31)] + [F(1.0)] * 10
        keys = dof.reduce_keys(values)
        self.assertLess(len(keys), len(values))
        self.assertEqual([bits(v) for v in dof.expand_keys(keys, len(values))], [bits(v) for v in values])
        rng = np.random.default_rng(5)
        noise = [F(v) for v in rng.random(50)]
        self.assertEqual([bits(v) for v in dof.expand_keys(dof.reduce_keys(noise), 50)], [bits(v) for v in noise])

    def test_nan_payloads_round_trip(self):
        p, q = easing.f32_from_bits(0x7FC12345), easing.f32_from_bits(0xFFC00000)
        for values in ([p, q, q], [q, p, F(1.0), F(2.0)], [F(1.0), p, p, q]):
            keys = dof.reduce_keys(values)
            self.assertEqual([bits(v) for v in dof.expand_keys(keys, len(values))], [bits(v) for v in values])

    def test_schedule_keys_cover_every_channel(self):
        records = run([(10, 1, 105, far(2.0, 4.0, 0.8, 8.0, 1))])
        keys = dof.schedule_keys(records)
        self.assertEqual(set(keys), set(dof.CHANNELS))
        rebuilt = dof.expand_keys(keys["farRate"], len(records))
        self.assertEqual([bits(v) for v in rebuilt], [bits(record.channel("farRate")) for record in records])
        self.assertEqual(keys["enable"], [(0, F(1.0), "hold")])

    def test_invalid_keys(self):
        with self.assertRaisesRegex(ValueError, "frame 0"):
            dof.expand_keys([(1, F(0), "hold")], 3)
        with self.assertRaisesRegex(ValueError, "following key"):
            dof.expand_keys([(0, F(0), "linear")], 3)
        with self.assertRaisesRegex(ValueError, "modes"):
            dof.expand_keys([(0, F(0), "cubic")], 3)


class CameraEnvTests(unittest.TestCase):
    def test_reads_the_common_row(self):
        name = b"s_camera_common_env_datas\0"
        floats = pack("<12f", *P)
        data = bytearray(b"BLBN" + b"\0" * 12)
        symbol = len(data)
        data += b"\0" * 36
        start = len(data)
        data += floats
        name_offset = len(data)
        data += name
        data[symbol:symbol + 36] = b"SYM\0\x18\0\0\0" + b"\0" * 4 + pack("<QQ4xI", start, name_offset, 48)
        self.assertEqual(dof.read_camera_env_p(bytes(data)), [F(v) for v in P])
        with self.assertRaisesRegex(ValueError, "camera_env_datas"):
            dof.read_camera_env_p(b"XXXX" + bytes(data[4:]))
        with self.assertRaisesRegex(ValueError, "no s_camera_common_env_datas"):
            dof.read_camera_env_p(bytes(data).replace(b"common", b"commox"))


# ---------------------------------------------------------------------- the eboot
def _song_inputs(frame, time):
    return dof.FrameInputs(
        camera_position=(F(np.sin(frame * 0.01) * 6), F(1.5), F(8 + np.cos(frame * 0.013) * 3)),
        camera_fov=F(0.25 + 0.15 * np.sin(frame * 0.002)),
        interest_position=None if frame % 97 == 5 else (F(0.1), F(1.4), F(0.2 * np.sin(frame * 0.05))),
        member_bones={i: (F(0.3 * i - 1.5), F(1.3), F(0.1 * np.cos(frame * 0.02 + i))) for i in range(1, 13)})


class EbootComparison:
    """simulate() and the emulated eboot on one timeline; returns the frames that differ."""

    def __init__(self, machine):
        self.machine = machine

    def mismatches(self, raw, *, init_time, camera_times, inputs, defaults=DEFAULTS, env_p=P):
        expected = []

        def observe(frame, sim, player):
            expected.append((sim.snapshot(), [(bits(t.prev), bits(t.cur), t.index, int(t.stopped))
                                              for t in player.tracks]))

        dof.simulate(raw, defaults=defaults, init_time=init_time, camera_times=camera_times, env_p=env_p,
                     inputs=inputs, observer=observe)
        m = self.machine
        m.put_state(dof.DofSimulator(defaults, env_p=env_p))
        m.load_timeline(raw)
        bad = []

        def check(frame):
            state, tracks = expected[frame]
            if m.state() != state or m.tracks() != tracks:
                bad.append(frame)

        m.set_inputs(inputs(0, F(init_time)), env_p)
        m.seek(0, F(0.0))
        m.seek(1, F(init_time))
        m.update(F(0.0))
        check(0)
        for frame, time in enumerate(camera_times, 1):
            m.set_inputs(inputs(frame, F(time)))
            m.advance(F(time))
            m.update(F(1.0))
            check(frame)
            if len(bad) > 3:
                break
        return bad


def _exp2(x):
    return F(2.0) ** F(x)


@unittest.skipUnless(_HAVE_EBOOT, "Set SIFAC_TEST_EBOOT to the CUSA24620 eboot.bin and install unicorn and capstone.")
class EbootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.machine = emu.DofMachine(Path(_EBOOT).read_bytes(), sincosf=easing.msun_sincosf, libc_5ddd90=_exp2)

    def test_random_commands_and_frames(self):
        rng = np.random.default_rng(7)

        def rf(lo, hi):
            return F(rng.uniform(lo, hi))

        def rtime():
            choice = rng.random()
            if choice < 0.15:
                return F(0.0)
            if choice < 0.2:
                return F(-int(rng.integers(1, 5)))
            return F(int(rng.integers(1, 31))) if choice < 0.7 else rf(0.1, 40)

        m, steps = self.machine, 0
        for trial in range(15):
            sim = dof.DofSimulator([rf(0, 10), rf(0, 20), rf(0, 1), rf(0, 30), rf(0, 60), rf(0, 1)], env_p=P,
                                   libc_5ddd90=_exp2)
            m.put_state(sim)
            for _ in range(200):
                inputs = dof.FrameInputs(
                    camera_position=tuple(rf(-20, 20) for _ in range(3)), camera_fov=rf(0.05, 0.5),
                    interest_position=tuple(rf(-5, 5) for _ in range(3)) if rng.random() < 0.8 else None,
                    member_bones={i: tuple(rf(-5, 5) for _ in range(3)) for i in range(1, 10)}
                    if rng.random() < 0.5 else {})
                sim.inputs = inputs
                m.set_inputs(inputs, P)
                if rng.random() < 0.45:
                    dt = F(1.0) if rng.random() < 0.7 else (F(0.0) if rng.random() < 0.3 else rf(0.5, 2.5))
                    m.update(dt)
                    sim.update(dt)
                else:
                    op = int(rng.choice([105, 106, 107, 109, 110, 111, 112, 135, 136]))
                    curve = int(rng.integers(0, 28))
                    if op in (105, 107):
                        payload = pack("<ffffi", rf(0, 30), rf(0, 60), rf(-0.2, 1.2), rtime(), curve)
                    elif op == 106:
                        payload = pack("<iffffffi", int(rng.integers(1, 10)), rf(-2, 2), rf(0, 8), rf(0, 1),
                                       rf(-3, 0), rf(0, 1), rtime(), curve)
                    elif op in (109, 110, 111):
                        payload = pack("<f", rtime())
                    elif op == 112:
                        payload = pack("<B3xf", int(rng.random() < 0.5), rf(0, 1.5))
                    else:
                        payload = b""
                    m.command(op, payload)
                    sim.command(op, payload)
                self.assertEqual(m.state(), sim.snapshot(), (trial, steps))
                steps += 1

    def test_special_values(self):
        """NaN (two payloads), infinities, -0 and a denormal as T, dt and payload values.

        They take the unordered branches of the T and elapsed tests and decide the operand
        order of minss/maxss and which NaN an add returns.
        """
        rng = np.random.default_rng(11)
        specials = [easing.f32_from_bits(b) for b in (0x7FC00000, 0x7FC12345, 0x7F800000, 0xFF800000, 0x80000000, 1)]
        times = specials + [F(0.5), F(1.0), F(-0.5), F(3e38)]

        def rf(lo, hi):
            return F(rng.uniform(lo, hi))

        def rval(lo, hi):
            return specials[int(rng.integers(len(specials)))] if rng.random() < 0.15 else rf(lo, hi)

        def rtime():
            return times[int(rng.integers(len(times)))] if rng.random() < 0.6 else F(int(rng.integers(1, 8)))

        m, special_times = self.machine, 0
        for trial in range(8):
            sim = dof.DofSimulator([rf(0, 10), rf(0, 20), rf(0, 1), rf(0, 30), rf(0, 60), rf(0, 1)], env_p=P,
                                   libc_5ddd90=_exp2)
            m.put_state(sim)
            for step in range(150):
                inputs = dof.FrameInputs(
                    camera_position=tuple(rf(-20, 20) for _ in range(3)), camera_fov=rval(0.05, 0.5),
                    interest_position=tuple(rval(-5, 5) for _ in range(3)) if rng.random() < 0.8 else None,
                    member_bones={i: tuple(rval(-5, 5) for _ in range(3)) for i in range(1, 10)}
                    if rng.random() < 0.5 else {})
                sim.inputs = inputs
                m.set_inputs(inputs, P)
                if rng.random() < 0.45:
                    choice = rng.random()
                    dt = F(1.0) if choice < 0.6 else (rtime() if choice < 0.8 else rf(0.5, 2.5))
                    m.update(dt)
                    with np.errstate(all="ignore"):
                        sim.update(dt)
                else:
                    op = int(rng.choice([105, 106, 107, 109, 110, 111, 112]))
                    curve = int(rng.choice([0, 1, 2, 3, 4, 9, 14, 25, 26]))
                    time = rtime()
                    special_times += op != 112 and (not np.isfinite(time) or time == 0)
                    if op in (105, 107):
                        payload = pack("<ffffi", rval(0, 30), rval(0, 60), rval(-0.2, 1.2), time, curve)
                    elif op == 106:
                        payload = pack("<iffffffi", int(rng.integers(1, 10)), rval(-2, 2), rval(0, 8), rval(0, 1),
                                       rval(-3, 0), rval(0, 1), time, curve)
                    elif op in (109, 110, 111):
                        payload = pack("<f", time)
                    else:
                        payload = pack("<B3xf", int(rng.random() < 0.5), rval(0, 1.5))
                    m.command(op, payload)
                    with np.errstate(all="ignore"):
                        sim.command(op, payload)
                self.assertEqual(m.state(), sim.snapshot(), (trial, step))
        self.assertGreater(special_times, 100)

    def test_synthetic_timelines(self):
        compare = EbootComparison(self.machine)
        cases = [
            ([(5, 1, 105, far(1.0, 2.0, 0.1)), (15, 1, 105, far(3.0, 4.0, 0.2, 6.0, 3)),
              (18, 1, 107, near(5.0, 6.0, 0.3, 4.0, 14)), (25, 10, 135, b""), (30, 1, 109, pack("<f", 5.0))],
             0.0, dof.camera_clock(40, lead=0.0) + [F(15), F(16), F(30.5), F(31)]),
            ([(0, 1, 105, far(1.0, 2.0, 0.1, 3.0, 1)), (0, 1, 112, pack("<B3xf", 1, 1.0)),
              (2, 1, 112, pack("<B3xf", 0, 1.0)), (2, 1, 100, b"\0" * 64)],
             7.0, dof.camera_clock(12, lead=7.0)),
        ]
        for events, init_time, times in cases:
            self.assertEqual(compare.mismatches(timeline(events), init_time=init_time, camera_times=times,
                                                inputs=_song_inputs), [])

    @unittest.skipUnless(_HAVE_SONGS, "Set SIFAC_TEST_SONG_ZIP to the song pack zip and SIFAC_TOOLS_DIR.")
    def test_original_songs_every_frame(self):
        native = sifac_stage_source.decoder_modules()[0]
        compare = EbootComparison(self.machine)
        with zipfile.ZipFile(_SONGS) as songs:
            for song, init_time, lead, rewind in (("0340", 0.0, 0.0, False), ("0010", 12.0, 12.0, False),
                                                  ("0540", 0.5, 0.5, True)):
                live = sifac_stage_source._arc(songs.read(f"live/{song}/{song}.pac"), native)
                raw = sifac_stage_source._arc(live["timeline.pac"], native)[f"scene_{song}_000_default.btlb"]
                player = dof.read_timeline_player(raw)
                last = max(entry.frame + entry.duration for track in player.tracks for entry in track.entries)
                times = dof.camera_clock(last + 60, lead=lead)
                if rewind:
                    times = times[:len(times) // 2] + times[len(times) // 2 - 400:]
                self.assertEqual(compare.mismatches(raw, init_time=init_time, camera_times=times,
                                                    inputs=_song_inputs), [], song)
        self.assertIn(100, self.machine.flare_events)


@unittest.skipUnless(_HAVE_SONGS, "Set SIFAC_TEST_SONG_ZIP to the song pack zip and SIFAC_TOOLS_DIR.")
class OriginalSongTests(unittest.TestCase):
    def test_camera_env_and_full_schedules(self):
        native = sifac_stage_source.decoder_modules()[0]
        with zipfile.ZipFile(_SONGS) as songs:
            common = sifac_stage_source._arc(songs.read("live/common/live_common.pac"), native)
            env_p = dof.read_camera_env_p(common["camera_env_datas.bin"])
            self.assertEqual(env_p, [F(v) for v in P])
            for song, counts in (("0540", 7076), ("0340", 7944), ("0010", 8199)):
                live = sifac_stage_source._arc(songs.read(f"live/{song}/{song}.pac"), native)
                raw = sifac_stage_source._arc(live["timeline.pac"], native)[f"scene_{song}_000_default.btlb"]
                records = dof.simulate(raw, defaults=DEFAULTS, init_time=0.0,
                                       camera_times=dof.camera_clock(counts, lead=0.0), env_p=env_p,
                                       inputs=_song_inputs)
                keys = dof.schedule_keys(records)
                for name, channel in keys.items():
                    rebuilt = dof.expand_keys(channel, len(records))
                    self.assertEqual([bits(v) for v in rebuilt], [bits(r.channel(name)) for r in records], song)
            live = sifac_stage_source._arc(songs.read("live/1120/1120.pac"), native)
            raw = sifac_stage_source._arc(live["timeline.pac"], native)["scene_1120_000_default.btlb"]
            with self.assertRaisesRegex(ValueError, "op 130"):
                dof.simulate(raw, defaults=DEFAULTS, init_time=0.0, camera_times=dof.camera_clock(7000, lead=0.0),
                             env_p=env_p, inputs=_song_inputs)


if __name__ == "__main__":
    unittest.main()
