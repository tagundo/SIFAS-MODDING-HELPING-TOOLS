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

    def test_loop_mode_2_finish_cycle_hold_lanes(self):
        """DECISIONS 2.2 (D3) on the 0510 group 3/4 cells: loop in the window, finish the cycle, hold; the anim time
        carries across activations (a re-trigger continues it, a finished cycle restarts at the cycle start)."""
        source = _timeline([[(225, 1012, 3), (3318, 900, 3), (4218, 2588, 3), (4218, 2588, 4)]])
        cues = [{"name": "Min", "kind": 1, "index": None, "attachment": None, "clip": "min",
                 "unknownIds": [-1, 3, -1], "loopMode": 2},
                {"name": "Max", "kind": 1, "index": None, "attachment": None, "clip": "max",
                 "unknownIds": [-1, 4, -1], "loopMode": 2}]
        common = {"audio_lead": 3750, "tempos": [(0, 468750)], "source_id": "fixture", "duration": 97.5,
                  "take_names": ["min", "max"]}
        default = compile_cues(source, cues, **common)
        self.assertFalse(any("animationTake" in row["values"] for lane in default for row in lane["events"]))
        self.assertEqual(compile_cues(source, cues, **common, loop2="lane"), default)
        lanes = compile_cues(source, cues, **common, loop2="finish_cycle_hold", take_lengths={"min": 12.5, "max": 10.})
        table = [[(round(row["start"], 9), round(row["start"] + row["duration"], 9), row["values"]["clipIn"],
                   round(row["values"]["cycleFinish"], 9), round(row["values"]["windowStop"], 9))
                  for row in lane["events"]] for lane in lanes]
        self.assertEqual(table, [[(7.5, 32.5, 0., 32.5, 24.4), (59.05, 74.05, 0., 84.05, 74.084),
                                  (74.05, 97.5, 2.5, 121.55, 117.217)],
                                 [(74.05, 97.5, 0., 124.05, 117.217)]])
        for lane, old in zip(lanes, default):
            for row, before in zip(lane["events"], old["events"]):
                values = row["values"]
                self.assertEqual((values["animationTake"], values["repeat"], values["loop2"], values["fadeOutFrames"]),
                                 (row["stageSourceCue"]["clip"], True, "finish_cycle_hold", 8))
                added = ("animationTake", "repeat", "clipIn", "loop2", "cycleFinish", "windowStop",
                         "windowMilliseconds", "fadeOutFrames")
                self.assertEqual({key: value for key, value in values.items() if key not in added}, before["values"])

    def test_loop_mode_2_retrigger_while_finishing_and_after_finish(self):
        # 1 s take; lead 2400 ms. A: onset 3.4, window 1.534 -> finishes at 5.4 (t = 2.0 s).
        # B: 5.2 (still finishing) -> phase 1.8 mod 1 = 0.8. C: after B finished -> cycle start.
        source = _timeline([[(60, 90, 2), (168, 30, 2), (600, 30, 2)]])
        cues = [{"name": "Flag", "kind": 1, "index": None, "attachment": None, "clip": "flag",
                 "unknownIds": [0, 2, -1], "loopMode": 2}]
        lane, = compile_cues(source, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture", duration=30,
                             take_names=["flag"], loop2="finish_cycle_hold", take_lengths={"flag": 1.})
        rows = [(round(row["start"], 9), round(row["start"] + row["duration"], 9), round(row["values"]["clipIn"], 9))
                for row in lane["events"]]
        # B: phase 0.8, window 0.534 -> t 1.334 -> finishes at 5.2 + 1.2 = 6.4; C at 12.4 starts at the cycle start
        self.assertEqual(rows, [(3.4, 5.2, 0.), (5.2, 6.4, .8), (12.4, 13.4, 0.)])
        self.assertEqual(round(lane["events"][0]["values"]["cycleFinish"], 9), 5.4)
        boundary = _timeline([[(60, 88, 2)]])  # window 1466 + 34 ms on a 0.75 s take: expiry on a cycle boundary
        with self.assertRaisesRegex(ValueError, "cycle boundary"):
            compile_cues(boundary, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture", duration=30,
                         take_names=["flag"], loop2="finish_cycle_hold", take_lengths={"flag": .75})
        with self.assertRaisesRegex(ValueError, "loop-mode 2 lane rule"):
            compile_cues(boundary, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture", duration=30,
                         take_names=["flag"], loop2="repeat", take_lengths={"flag": 1.})
        with self.assertRaisesRegex(ValueError, "length of every stage take"):
            compile_cues(boundary, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture", duration=30,
                         take_names=["flag"], loop2="finish_cycle_hold")

    def test_source_score_uses_channel_one_lead_and_integrated_tempo(self):
        data = bytes(32) + struct.pack("<HH7I", 1, 2, 0, 300000, 0, 0, 0, 0, 0)
        data += struct.pack("<HH7I", 2, 2, 480, 600000, 0, 0, 0, 0, 0)
        header = struct.pack("<4s7I", b"Scor", 32 + len(data), 2, 300000, 480, 2400, 2000, 1)
        self.assertEqual(_read_score(header + data), (2400, ((0.0, 300000), (300000.0, 600000))))


if __name__ == "__main__":
    unittest.main()
