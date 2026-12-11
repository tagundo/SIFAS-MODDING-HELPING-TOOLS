"""SIFAC chara to facial track and lyrics lane (eboot 0x5e80d0 per-lane chara table)."""

import unittest

from webtools.core import sifac_performer_lanes


# Written out from the eboot table rather than derived from the module: lane L in 2..12 names chara
# table[group][L]; the facial track ID is L - 1.
_GROUP_LANES = {0: (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 0),
                1: (0, 0, 11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22)}
_EXPECTED = {chara: (lane - 1, lane) for table in _GROUP_LANES.values()
             for lane, chara in enumerate(table) if chara}


class PerformerLaneTests(unittest.TestCase):
    def test_every_chara_maps_to_its_table_lane(self):
        self.assertEqual(len(_EXPECTED), 20)
        for chara, expected in _EXPECTED.items():
            with self.subTest(chara=chara):
                self.assertEqual(sifac_performer_lanes.performer_lanes(chara), expected)

    def test_mus_charas_keep_the_track_equals_chara_rule(self):
        for chara in range(1, 10):
            with self.subTest(chara=chara):
                self.assertEqual(sifac_performer_lanes.performer_lanes(chara), (chara, chara + 1))

    def test_charas_without_a_lane_are_refused(self):
        for chara in (0, 10, 20, 23, 99, -1, True, 1., "1", None):
            with self.subTest(chara=chara), self.assertRaisesRegex(ValueError, "chara ID with its own timeline lane"):
                sifac_performer_lanes.performer_lanes(chara)


if __name__ == "__main__":
    unittest.main()
