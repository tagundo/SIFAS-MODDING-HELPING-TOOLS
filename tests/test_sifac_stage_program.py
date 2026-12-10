"""Authored source timing and grouped SIFAC stage command fixtures."""
import struct
import unittest

from webtools.core import sifac_stage_program
from webtools.core.sifac_stage_program import _read_score, compile_cues


def _timeline(rows):
    tracks, references, commands = [], [], []
    first = 0
    for index, events in enumerate(rows, 1):
        tracks.append(struct.pack("<4I", 3, index, len(events) * 2, first * 16))
        for frame, duration, group, *opcode in events:
            pos = len(commands) * 20
            references.append(struct.pack("<4I", 1, pos, 0, pos))
            commands.append(struct.pack("<IIHHII", frame, duration, *(opcode or [299]), 4, 0, group))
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

    def test_loop_mode_0_clip_end_lanes(self):
        """DECISIONS 2.3: a loop-mode 0 take lane ends at max(window expiry, onset + take length), capped at the
        duration and cut by the next activation; nothing else changes."""
        rows = [[(60, 120, 2), (600, 600, 2), (1380, 60, 2), (1500, 60, 2)]]
        source = _timeline(rows)
        cues = [{"name": "Ray", "kind": 1, "index": None, "attachment": None, "clip": "Ray take",
                 "unknownIds": [0, 2, -1], "loopMode": 0},
                {"name": "Scroll", "kind": 1, "index": None, "attachment": None, "clip": "Scroll take",
                 "unknownIds": [0, 2, -1], "loopMode": 1}]
        common = {"audio_lead": 2400, "tempos": [(0, 300000)], "source_id": "fixture", "duration": 30,
                  "take_names": ["Ray take", "Scroll take"]}
        window, = compile_cues(source, cues, **common)[:1]
        default = compile_cues(source, cues, **common)
        self.assertEqual(compile_cues(source, cues, **common, loop0="window"), default)
        lanes = compile_cues(source, cues, **common, loop0="clip_end", take_lengths={"Ray take": 5., "Scroll take": 1.})
        ray, scroll = lanes
        self.assertEqual(scroll, default[1])  # loop mode 1: unchanged
        onsets = [2.4 + frame / 60 for frame, _, _ in rows[0]]
        windows = [onset + (duration * 1000 // 60 + 34) / 1000 for onset, (_, duration, _) in zip(onsets, rows[0])]
        expected = [max(windows[0], onsets[0] + 5), windows[1], onsets[3], 30]  # take end / window / cut / duration
        self.assertEqual([round(row["start"], 9) for row in ray["events"]], [round(onset, 9) for onset in onsets])
        self.assertEqual([round(row["start"] + row["duration"], 9) for row in ray["events"]],
                         [round(stop, 9) for stop in expected])
        self.assertEqual([round(stop, 9) for stop in expected], [8.4, 22.434, 27.4, 30])
        for row, old, stop, ms in zip(ray["events"], window["events"], windows, (2034, 10034, 1034, 1034)):
            values = row["values"]
            self.assertEqual({key: values[key] for key in ("laneEnd", "windowMilliseconds", "fadeOutFrames")},
                             {"laneEnd": "clip_end", "windowMilliseconds": ms, "fadeOutFrames": 8})
            self.assertAlmostEqual(values["windowStop"], stop, places=12)
            self.assertEqual({key: value for key, value in values.items()
                              if key not in ("laneEnd", "windowStop", "windowMilliseconds", "fadeOutFrames")},
                             old["values"])
            self.assertFalse(values["repeat"])
            self.assertEqual(values["clipIn"], 0)
        self.assertFalse(any("laneEnd" in row["values"] for lane in default for row in lane["events"]))
        self.assertEqual(sifac_stage_program.FADE_OUT_FRAMES, 8)

    def test_loop_mode_0_clip_end_refusals(self):
        cues = [{"name": "Ray", "kind": 1, "index": None, "attachment": None, "clip": "Ray take",
                 "unknownIds": [0, 2, -1], "loopMode": 0}]
        common = {"audio_lead": 2400, "tempos": [(0, 300000)], "source_id": "fixture", "duration": 30,
                  "take_names": ["Ray take"]}
        source = _timeline([[(60, 120, 2)]])
        with self.assertRaisesRegex(ValueError, "loop-mode 0 lane rule"):
            compile_cues(source, cues, **common, loop0="hold")
        with self.assertRaisesRegex(ValueError, "length of every stage take"):
            compile_cues(source, cues, **common, loop0="clip_end")
        with self.assertRaisesRegex(ValueError, "length of every stage take"):
            compile_cues(source, cues, **common, loop0="clip_end", take_lengths={})
        speed = _timeline([[(60, 120, 2), (90, 0, 2, 212)]])  # op 212 sets the gimmick speed and fade length
        compile_cues(speed, cues, **common)  # the default rule ignores it, as before
        with self.assertRaisesRegex(ValueError, "op 212"):
            compile_cues(speed, cues, **common, loop0="clip_end", take_lengths={"Ray take": 5.})

    def test_source_score_uses_channel_one_lead_and_integrated_tempo(self):
        data = bytes(32) + struct.pack("<HH7I", 1, 2, 0, 300000, 0, 0, 0, 0, 0)
        data += struct.pack("<HH7I", 2, 2, 480, 600000, 0, 0, 0, 0, 0)
        header = struct.pack("<4s7I", b"Scor", 32 + len(data), 2, 300000, 480, 2400, 2000, 1)
        self.assertEqual(_read_score(header + data), (2400, ((0.0, 300000), (300000.0, 600000))))


if __name__ == "__main__":
    unittest.main()
