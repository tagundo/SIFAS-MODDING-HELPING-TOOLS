"""The SIFAC PS4 easing library against values from the eboot's own machine code.

The always-run tests compare with bit patterns the eboot produced (its code run
natively on an x86-64 host with AVX, the table built with the msun sincosf). With
SIFAC_TEST_EBOOT set and unicorn installed, the eboot functions are emulated and
compared bit for bit on a wider grid.
"""
import hashlib
import math
import os
from pathlib import Path
import struct
import unittest

import numpy as np

from webtools.core import sifac_ps4_easing as easing

try:
    from tests import sifac_eboot_unicorn as emu
except ImportError:                                  # run from tests/
    import sifac_eboot_unicorn as emu


F = np.float32
NAN = easing.f32_from_bits(0x7FC00000)
_EBOOT = os.environ.get("SIFAC_TEST_EBOOT")
# The grid below run through the eboot's 0x23ae0 / 0x49d260 and its table at 0xe9d238.
_EASE_GRID_SHA256 = "32e6fe60f623b3ac78f9a6440101504f2be3cab5649a16362bae5c302c1a1b35"
_POW_GRID_SHA256 = "ae831117389cda5963520a783e3b983e0273c3b6f851abf299fd7ad4606778e5"
_TABLE_SHA256 = "8928ea80e2e7371cf7317b9ee07f9a4a803b39042d76d598bf5da3694bd8772e"
_NON_LIBC_IDS = [ease_id for ease_id in range(27) if ease_id not in easing.LIBC_EASES]


def _exp2(x):
    """A stand-in for the libc import 0x5ddd90 (its identity is not proven); both sides use it."""
    return F(2.0) ** F(x)


def _ease_grid():
    return [F(i) / F(1000) for i in range(-10, 1011)]


class EaseTests(unittest.TestCase):
    def test_eboot_spot_values(self):
        spots = {(1, 0.5): 0x3E95F61A, (3, 0.25): 0x3E15F61A, (10, 0.5): 0x3D000000, (14, 0.9): 0x3F7CF5C2,
                 (16, 0.6): 0x3E4CCCCC, (24, 0.3): 0xBC6DCB1A, (25, 0.5): 0}
        for (ease_id, t), bits in spots.items():
            self.assertEqual(easing.f32_bits(easing.ease(t, ease_id)), bits, (ease_id, t))

    def test_eboot_grid_hash(self):
        digest = hashlib.sha256()
        for ease_id in _NON_LIBC_IDS:
            for t in _ease_grid():
                digest.update(struct.pack("<I", easing.f32_bits(easing.ease(t, ease_id))))
        self.assertEqual(digest.hexdigest(), _EASE_GRID_SHA256)

    def test_endpoints_and_linear_ids(self):
        for ease_id in list(range(27)) + [-1, 100]:
            self.assertEqual(easing.ease(0.0, ease_id), 0.0)
            self.assertEqual(easing.ease(-2.5, ease_id), 0.0)
            self.assertEqual(easing.ease(1.0, ease_id), 1.0)
            self.assertEqual(easing.ease(float("inf"), ease_id), 1.0)
        for ease_id in (0, 26, 27, -1, 100):
            for t in (F(1e-40), F(0.3), F(0.999)):
                self.assertEqual(easing.f32_bits(easing.ease(t, ease_id)), easing.f32_bits(t))

    def test_nan_reaches_the_formula(self):
        self.assertEqual(easing.f32_bits(easing.ease(NAN, 0)), 0x7FC00000)
        self.assertTrue(math.isnan(easing.ease(NAN, 4)))
        for ease_id in (10, 11, 12):                  # the eboot's pow loop never ends here
            with self.assertRaisesRegex(ValueError, "does not terminate"):
                easing.ease(NAN, ease_id)

    def test_elastic_needs_the_libc_import(self):
        for ease_id in sorted(easing.LIBC_EASES):
            with self.assertRaisesRegex(easing.UnprovenLibcError, "0x5ddd90"):
                easing.ease(0.5, ease_id)
            self.assertTrue(math.isfinite(easing.ease(0.5, ease_id, libc_5ddd90=_exp2)))

    def test_pow_approx(self):
        self.assertEqual(easing.f32_bits(easing.pow_approx(2.0, 0.5)), 0x3FC00000)
        self.assertEqual(easing.f32_bits(easing.pow_approx(2.0, -3.5)), 0x3DAAAAAB)
        self.assertEqual(easing.f32_bits(easing.pow_approx(10.0, 2.25)), 0x43354000)
        digest = hashlib.sha256()
        for x in range(1, 25):
            for y in range(-24, 25):
                digest.update(struct.pack("<I", easing.f32_bits(easing.pow_approx(F(x) / F(8), F(y) / F(4)))))
        self.assertEqual(digest.hexdigest(), _POW_GRID_SHA256)
        for y in (NAN, F(3e9), F(-3e9)):
            with self.assertRaisesRegex(ValueError, "does not terminate"):
                easing.pow_approx(2.0, y)

    def test_trig_table(self):
        table = easing.trig_table()
        self.assertEqual(len(table.raw_bytes()), 257 * 16)
        self.assertEqual(hashlib.sha256(table.raw_bytes()).hexdigest(), _TABLE_SHA256)
        for index in range(258):                       # msun gives the correctly rounded value here
            angle = easing.table_angle(index)
            self.assertEqual(easing.msun_sinf(angle), F(math.sin(float(angle))), index)
            self.assertEqual(easing.msun_cosf(angle), F(math.cos(float(angle))), index)
        self.assertEqual(table.cos(F(0.0)), 1.0)
        self.assertEqual(table.sin(F(0.0)), 0.0)
        other = easing.TrigTable(sincosf=lambda x: (F(math.sin(float(x))), F(math.cos(float(x)))))
        self.assertEqual(other.raw_bytes(), table.raw_bytes())

    def test_two_nan_operands_return_the_first(self):
        a, b = easing.f32_from_bits(0x7FC12345), easing.f32_from_bits(0xFFC00000)
        signaling = easing.f32_from_bits(0x7F800001)
        for helper in (easing.addss, easing.mulss):
            self.assertEqual(easing.f32_bits(helper(a, b)), 0x7FC12345)
            self.assertEqual(easing.f32_bits(helper(b, a)), 0xFFC00000)
            self.assertEqual(easing.f32_bits(helper(signaling, a)), 0x7FC00001)       # quieted
            self.assertEqual(easing.f32_bits(helper(F(2.0), a)), 0x7FC12345)
        self.assertEqual(easing.f32_bits(easing.addss(F(0.1), F(0.2))), easing.f32_bits(F(F(0.1) + F(0.2))))
        self.assertEqual(easing.f32_bits(easing.mulss(F(0.1), F(3.0))), easing.f32_bits(F(F(0.1) * F(3.0))))

    def test_truncation_matches_cvttss2si(self):
        self.assertEqual(easing.cvttss2si32(F(-2.75)), -2)
        self.assertEqual(easing.cvttss2si32(NAN), -2**31)
        self.assertEqual(easing.cvttss2si32(F(3e9)), -2**31)
        self.assertEqual(easing.cvttss2si64(F("inf")), -2**63)
        self.assertEqual(easing.cvttss2si64(F(3e9)), 3000000000)


@unittest.skipUnless(_EBOOT and Path(_EBOOT).is_file() and emu.available(),
                     "Set SIFAC_TEST_EBOOT to the CUSA24620 eboot.bin and install unicorn and capstone.")
class EbootEmulationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.machine = emu.easing_machine(Path(_EBOOT).read_bytes(), sincosf=easing.msun_sincosf,
                                         libc_5ddd90=_exp2)

    def ease(self, t, ease_id):
        return self.machine.call(emu.EASE, ease_id, floats=(t,))[1]

    def test_every_ease_id(self):
        rng = np.random.default_rng(1)
        ts = list(np.linspace(-0.1, 1.1, 121, dtype=np.float32)) + list(rng.random(60, dtype=np.float32))
        ts += [NAN, easing.f32_from_bits(0xFFC00001), F("inf"), F(1e-40), F(0.5)]
        for ease_id in list(range(27)) + [-1, 100]:
            for t in ts:
                if ease_id in (10, 11, 12) and math.isnan(t):
                    with self.assertRaises(emu.EmulationError):
                        self.machine.call(emu.EASE, ease_id, floats=(t,), timeout=1)
                    with self.assertRaises(ValueError):
                        easing.ease(t, ease_id)
                    continue
                expected = easing.ease(t, ease_id, libc_5ddd90=_exp2)
                self.assertEqual(easing.f32_bits(self.ease(t, ease_id)), easing.f32_bits(expected),
                                 (ease_id, float(t)))

    def test_grid_hash_is_the_eboot_result(self):
        digest = hashlib.sha256()
        for ease_id in _NON_LIBC_IDS:
            for t in _ease_grid():
                digest.update(struct.pack("<I", easing.f32_bits(self.ease(t, ease_id))))
        self.assertEqual(digest.hexdigest(), _EASE_GRID_SHA256)

    def test_pow_approx(self):
        rng = np.random.default_rng(2)
        for x in [F(v) for v in rng.uniform(-3, 3, 60)] + [F(0.0), F(0.5), F(2.0), F(1e-30)]:
            for y in [F(v) for v in rng.uniform(-8, 8, 4)] + [F(0.0), F(1.0), F(-1.0), F(3.0)]:
                got = self.machine.call(emu.POW_APPROX, floats=(x, y))[1]
                self.assertEqual(easing.f32_bits(got), easing.f32_bits(easing.pow_approx(x, y)), (x, y))

    def test_table_and_lookups(self):
        self.machine.call(emu.COSINE, emu.SCRATCH + 0x100)         # builds the table on first use
        self.assertEqual(self.machine.read(emu.TRIG_TABLE, 257 * 16), easing.trig_table().raw_bytes())
        rng = np.random.default_rng(3)
        values = [F(v) for v in rng.uniform(-20, 20, 150)] + [F(0.0), F(-0.0), F(1e10), F(-1e10), F(3e38)]
        for function, name in ((emu.COSINE, "cos"), (emu.SINE, "sin")):
            for x in values:
                self.machine.write(emu.SCRATCH + 0x100, struct.pack("<f", x))
                got = self.machine.call(function, emu.SCRATCH + 0x100)[1]
                expected = getattr(easing.trig_table(), name)(x)
                self.assertEqual(easing.f32_bits(got), easing.f32_bits(expected), (name, float(x)))


if __name__ == "__main__":
    unittest.main()
