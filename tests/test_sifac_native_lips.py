"""Authored BTLB input for importing native lip-sync cues."""

from struct import pack
import unittest

from webtools.core import sifac_native_lips as lips


class NativeSifacLipsTests(unittest.TestCase):
    def test_personal_phonemes_take_precedence_and_keep_their_source_frames(self):
        tracks = pack("<8I", 15, 1, 2, 0, 15, 10, 2, 16)
        refs = pack("<8I", 1, 0, 1, 24, 1, 48, 1, 72)
        rows = b"".join(pack("<IIHHIIi", start, span, 5, 8, 0, shape, -1) for start, span, shape in (
            (0, 30, 1), (32, 10, 6), (30, 12, 2), (42, 120, 3)))
        data = pack("<4s5I", b"BTL\0", 2, 4, 4, 0, 0) + tracks + refs + rows
        cues = lips.lyrics(data, performer_id=9, audio_lead=2400, duration=4.)
        self.assertEqual([(cue["label"], cue["index"]) for cue in cues], [("A", 1), ("I", 2), ("I2", 14)])
        self.assertEqual([round(cue["start"], 6) for cue in cues], [2.4, 2.9, 3.1])
        self.assertEqual([round(cue["duration"], 6) for cue in cues], [.5, .2, .9])
