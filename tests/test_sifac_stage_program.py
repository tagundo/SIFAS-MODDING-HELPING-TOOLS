"""Authored source timing and grouped SIFAC stage command fixtures."""
import struct
import unittest

from webtools.core.sifac_stage_program import _read_score, compile_cues


def _timeline(rows):
    tracks, references, commands = [], [], []
    first = 0
    for index, events in enumerate(rows, 1):
        tracks.append(struct.pack("<4I", 3, index, len(events) * 2, first * 16))
        for frame, duration, group in events:
            pos = len(commands) * 20
            references.append(struct.pack("<4I", 1, pos, 0, pos))
            commands.append(struct.pack("<IIHHII", frame, duration, 299, 4, 0, group))
        first += len(events)
    return (struct.pack("<4s5I", b"BTL\0", len(tracks), 2 * first, first, 0, 0)
            + b"".join(tracks + references + commands))


class SifacStageProgramTests(unittest.TestCase):
    def test_ordinary_cue_timing_and_loop_phase(self):
        source = _timeline([[(0, 600, 2), (120, 0, 2), (180, 60, 3)], [(0, 600, 4)]])
        cues = [{"name": "Scroll", "kind": 1, "index": None, "attachment": None, "clip": "Source take",
                 "unknownIds": [0, 2, -1], "loopMode": 1},
                {"name": "Laser", "kind": 2, "index": 5, "attachment": "Lamp", "clip": None,
                 "unknownIds": [0, 3, -1], "loopMode": 1},
                {"name": "Alternate", "kind": 1, "index": None, "attachment": None, "clip": "Source take",
                 "unknownIds": [0, 4, -1], "loopMode": 1}]
        track, laser = compile_cues(source, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture",
                                    duration=10, take_names=["Source take"])
        first, second = track["events"]
        self.assertEqual((first["start"], first["duration"]), (0, 4.4))
        self.assertEqual(second["start"], 4.4)
        self.assertAlmostEqual(second["duration"], .034)
        self.assertEqual(second["values"]["clipIn"], 4.4)
        self.assertTrue(second["values"]["repeat"])
        self.assertEqual(laser["events"][0]["values"]["laserIndex"], 5)
        self.assertAlmostEqual(laser["events"][0]["start"], 5.4)

    def test_source_score_uses_channel_one_lead_and_integrated_tempo(self):
        data = bytes(32) + struct.pack("<HH7I", 1, 2, 0, 300000, 0, 0, 0, 0, 0)
        data += struct.pack("<HH7I", 2, 2, 480, 600000, 0, 0, 0, 0, 0)
        header = struct.pack("<4s7I", b"Scor", 32 + len(data), 2, 300000, 480, 2400, 2000, 1)
        self.assertEqual(_read_score(header + data), (2400, ((0.0, 300000), (300000.0, 600000))))


if __name__ == "__main__":
    unittest.main()
