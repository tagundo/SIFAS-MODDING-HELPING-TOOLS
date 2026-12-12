"""Authored source timing and grouped SIFAC stage command fixtures."""
from collections import Counter
import os
from pathlib import Path
import struct
import unittest

from webtools.core import sifac_stage_program
from webtools.core.sifac_stage_program import _read_score, compile_cues

try:
    from tests import sifac_eboot_unicorn as emu
except ImportError:  # run from the tests folder
    import sifac_eboot_unicorn as emu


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
                                    duration=10, take_names=["Source take"], motion_entries=["Source take"])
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
                  "take_names": ["Ray take", "Scroll take"], "motion_entries": ["Ray take", "Scroll take"]}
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
                  "take_names": ["Ray take"], "motion_entries": ["Ray take"]}
        source = _timeline([[(60, 120, 2)]])
        with self.assertRaisesRegex(ValueError, "loop-mode 0 lane rule"):
            compile_cues(source, cues, **common, loop0="hold")
        with self.assertRaisesRegex(ValueError, "length of every stage take"):
            compile_cues(source, cues, **common, loop0="clip_end")
        with self.assertRaisesRegex(ValueError, "length of every stage take"):
            compile_cues(source, cues, **common, loop0="clip_end", take_lengths={})
        # op 212 (payload p0 = 0, p1 = 0: type 25) sets speed and fade lengths only of type-25 records; a laned
        # record has type -1 (UNIT_COMMAND_RULE), so the source lane rules compile it like a timeline without it.
        speed = _timeline([[(60, 120, 2), (90, 0, 0, 212)]])
        lanes = {"loop0": "clip_end", "take_lengths": {"Ray take": 5.}}
        self.assertEqual(compile_cues(speed, cues, **common, **lanes),
                         compile_cues(_timeline([[(60, 120, 2)]]), cues, **common, **lanes))

    def test_loop_mode_2_finish_cycle_hold_lanes(self):
        """DECISIONS 2.2 (D3) on the 0510 group 3/4 cells: loop in the window, finish the cycle, hold; the anim time
        carries across activations (a re-trigger continues it, a finished cycle restarts at the cycle start)."""
        source = _timeline([[(225, 1012, 3), (3318, 900, 3), (4218, 2588, 3), (4218, 2588, 4)]])
        cues = [{"name": "Min", "kind": 1, "index": None, "attachment": None, "clip": "min",
                 "unknownIds": [-1, 3, -1], "loopMode": 2},
                {"name": "Max", "kind": 1, "index": None, "attachment": None, "clip": "max",
                 "unknownIds": [-1, 4, -1], "loopMode": 2}]
        common = {"audio_lead": 3750, "tempos": [(0, 468750)], "source_id": "fixture", "duration": 97.5,
                  "take_names": ["min", "max"], "motion_entries": ["min", "max"]}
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
                             take_names=["flag"], motion_entries=["flag"], loop2="finish_cycle_hold",
                             take_lengths={"flag": 1.})
        rows = [(round(row["start"], 9), round(row["start"] + row["duration"], 9), round(row["values"]["clipIn"], 9))
                for row in lane["events"]]
        # B: phase 0.8, window 0.534 -> t 1.334 -> finishes at 5.2 + 1.2 = 6.4; C at 12.4 starts at the cycle start
        self.assertEqual(rows, [(3.4, 5.2, 0.), (5.2, 6.4, .8), (12.4, 13.4, 0.)])
        self.assertEqual(round(lane["events"][0]["values"]["cycleFinish"], 9), 5.4)
        boundary = _timeline([[(60, 88, 2)]])  # window 1466 + 34 ms on a 0.75 s take: expiry on a cycle boundary
        with self.assertRaisesRegex(ValueError, "cycle boundary"):
            compile_cues(boundary, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture", duration=30,
                         take_names=["flag"], motion_entries=["flag"], loop2="finish_cycle_hold",
                         take_lengths={"flag": .75})
        with self.assertRaisesRegex(ValueError, "loop-mode 2 lane rule"):
            compile_cues(boundary, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture", duration=30,
                         take_names=["flag"], motion_entries=["flag"], loop2="repeat", take_lengths={"flag": 1.})
        with self.assertRaisesRegex(ValueError, "length of every stage take"):
            compile_cues(boundary, cues, audio_lead=2400, tempos=[(0, 300000)], source_id="fixture", duration=30,
                         take_names=["flag"], motion_entries=["flag"], loop2="finish_cycle_hold")

    def test_source_score_uses_channel_one_lead_and_integrated_tempo(self):
        data = bytes(32) + struct.pack("<HH7I", 1, 2, 0, 300000, 0, 0, 0, 0, 0)
        data += struct.pack("<HH7I", 2, 2, 480, 600000, 0, 0, 0, 0, 0)
        header = struct.pack("<4s7I", b"Scor", 32 + len(data), 2, 300000, 480, 2400, 2000, 1)
        self.assertEqual(_read_score(header + data), (2400, ((0.0, 300000), (300000.0, 600000))))


class ShortCueThresholdTests(unittest.TestCase):
    """SHORT_CUE_RULE: one 16th note at the song's FIRST tempo; later tempo changes never move the threshold."""

    CUES = [{"name": "Glow", "kind": 1, "index": None, "attachment": None, "clip": "glow",
             "unknownIds": [0, 2, -1], "loopMode": 1}]

    def windows(self, rows, tempos):
        lane, = compile_cues(_timeline([rows]), self.CUES, audio_lead=0, tempos=tempos, source_id="fixture",
                             duration=600, take_names=["glow"], motion_entries=["glow"])
        return [round(row["duration"], 9) for row in lane["events"]]

    def test_a_later_tempo_change_does_not_move_the_threshold(self):
        # 300000 us -> 4 frames; after 60 s the tempo halves (local threshold 2) or doubles (local threshold 9).
        self.assertEqual(sifac_stage_program.short_cue_threshold([(0, 300000), (60_000_000, 150000)]), 4)
        rows = [(60, 3, 2), (600, 5, 2), (4200, 3, 2), (4800, 5, 2)]
        # Before the change both rules agree (3 -> 0 ms, 5 -> 83 ms); after it the local rule would keep 3 frames
        # (3 > 2: 50 ms) where the engine gives 0.
        self.assertEqual(self.windows(rows, [(0, 300000), (60_000_000, 150000)]), [.034, .117, .034, .117])
        # A slower second tempo (local threshold 9) would zero the 5-frame cue; the engine keeps 83 ms.
        self.assertEqual(self.windows(rows, [(0, 300000), (60_000_000, 600000)]), [.034, .117, .034, .117])
        self.assertEqual(sifac_stage_program.short_cue_threshold([(0, 600000), (60_000_000, 300000)]), 9)
        self.assertEqual(self.windows([(4200, 5, 2)], [(0, 600000), (60_000_000, 300000)]), [.034])

    def test_single_tempo_songs_and_the_0340_tempo_rows_are_unchanged(self):
        """0510 (468750, threshold 7), 0540 (300000, 4), 0550 (458015, 6) and 0340 ((0, 600000), (17280, 600000),
        (18240, 315789): threshold 9, local 4 after the change; its durations are 303..4058 frames)."""
        for tempo, threshold in ((468750, 7), (300000, 4), (458015, 6)):
            with self.subTest(tempo=tempo):
                self.assertEqual(sifac_stage_program.short_cue_threshold([(0, tempo)]), threshold)
                durations = [0, threshold - 1, threshold, threshold + 1, 440, 2588]
                rows = [(60 + 600 * index, length, 2) for index, length in enumerate(durations)]
                expected = [round(((length * 1000 // 60 if length > threshold else 0) + 34) / 1000, 9)
                            for length in durations]
                self.assertEqual(self.windows(rows, [(0, tempo)]), expected)
        tempos = [(0, 600000), (17280 * 600000 / 480, 600000), (18240 * 600000 / 480, 315789)]
        self.assertEqual(sifac_stage_program.short_cue_threshold(tempos), 9)
        durations = [303, 4058, 600]
        rows = [(60, 303, 2), (6000, 4058, 2), (20000, 600, 2)]
        self.assertEqual(self.windows(rows, tempos),
                         [round((length * 1000 // 60 + 34) / 1000, 9) for length in durations])


def _cue(group, gimmick_type=-1, name="Glow"):
    return {"name": name, "kind": 1, "index": None, "attachment": None, "clip": "glow",
            "unknownIds": [0, group, gimmick_type], "loopMode": 1}


class UnitCommandTests(unittest.TestCase):
    """UNIT_COMMAND_RULE: the type each op 2xx command selects (jump table 0x5e907c); -1 (op299 records) never."""

    def test_unit_command_types(self):
        cases = {(201, "06"): 6, (201, "07"): None, (202, "01"): 61, (202, "0b"): 71, (202, "00"): None,
                 (202, "0c"): None, (203, "ff"): 8, (204, "0000000001"): 45, (204, "000000000b"): 55,
                 (204, "000000000c"): None, (204, "00000000"): None, (205, "00"): 10, (206, "00"): 33,
                 (207, "01"): 12, (207, "05"): 16, (207, "06"): None, (208, "00"): 11, (209, "00"): None,
                 (211, "00"): None, (210, "0000"): 17, (210, "0103"): 24, (210, "0200"): None, (210, "0004"): None,
                 (212, "0000"): 25, (212, "0103"): 32, (212, "02"): None, (212, "0200"): None, (299, "02000000"): None,
                 (213, "00"): None, (201, ""): None}
        for (opcode, payload), expected in cases.items():
            with self.subTest(opcode=opcode, payload=payload):
                self.assertEqual(sifac_stage_program.unit_command_type(opcode, payload), expected)
                self.assertEqual(sifac_stage_program.unit_command_type(opcode, bytes.fromhex(payload)), expected)
        self.assertEqual(sifac_stage_program.UNIT_OPCODES, (201, 202, 203, 204, 205, 206, 207, 208, 210, 212))

    def test_unit_command_reach_counts_commands_that_select_a_record(self):
        from webtools.core import sifac_stage_timeline
        timeline = sifac_stage_timeline.read_timeline(
            _timeline([[(60, 0, 0, 212), (90, 0, 0, 212), (120, 0, 6, 201), (150, 0, 2)], [(30, 0, 1, 212)]]))
        self.assertEqual(sifac_stage_program.unit_command_reach(timeline, [_cue(-1, 25), _cue(-1, 29), _cue(2)]),
                         {(1, 212, 25): 2, (2, 212, 29): 1})
        self.assertEqual(sifac_stage_program.unit_command_reach(timeline, [_cue(2)]), {})
        # UNIT_LATCH_RULE: a command on track id 3 never runs.
        third = sifac_stage_timeline.read_timeline(_timeline([[(60, 0, 2)], [(90, 0, 0, 212)], [(30, 0, 1, 212)]]))
        self.assertEqual(sifac_stage_program.unit_command_reach(third, [_cue(-1, 25), _cue(-1, 29)]),
                         {(2, 212, 25): 1})
        self.assertEqual([(track_id, latched) for track_id in (0, 1, 2, 3) for latched in (False, True)
                          if sifac_stage_program.unit_command_runs(track_id, latched)], [(1, False), (2, True)])


class NoStageCueOutcomeTests(unittest.TestCase):
    """compile_cues raises NoStageCues (a ValueError) with the reason a caller ledgers."""

    COMMON = {"audio_lead": 2400, "tempos": [(0, 300000)], "source_id": "fixture", "duration": 10,
              "take_names": ["glow"], "motion_entries": ["glow"]}

    def outcome(self, rows, cues, **options):
        with self.assertRaises(sifac_stage_program.NoStageCues) as caught:
            compile_cues(_timeline(rows), cues, **{**self.COMMON, **options})
        self.assertIsInstance(caught.exception, ValueError)
        self.assertIn(caught.exception.reason, sifac_stage_program.NO_CUE_REASONS)
        return caught.exception

    def test_reasons(self):
        error = self.outcome([[(60, 120, 2)]], [_cue(2)], tempos=[])
        self.assertEqual((error.reason, error.details), ("no_soundtrack", {}))
        for duration in (0, -1, 3600.5, 5000, float("nan")):
            with self.subTest(duration=duration):
                error = self.outcome([[(60, 120, 2)]], [_cue(2)], duration=duration)
                self.assertEqual(error.reason, "bad_duration")
                self.assertIs(error.details["duration"], duration)
        error = self.outcome([[(60, 120, 2)]], [_cue(2)], duration=5000, tempos=[])
        self.assertEqual(error.reason, "no_soundtrack")
        error = self.outcome([], [_cue(2)])
        self.assertEqual((error.reason, error.details), ("no_ordinary_track", {"tracks": 0}))
        # An Aqours / Saint Snow stage: typed records, driven by op 2xx commands, and no op299 group record.
        error = self.outcome([[(60, 0, 0, 212), (90, 0, 1, 201)]], [_cue(7, 25), _cue(-1, 1)])
        self.assertEqual((error.reason, error.details),
                         ("unit_stage_commands", {"op299Commands": 0, "op299Selecting": 0, "laneGroups": [],
                                                  "unitCommands": {1: {201: 1, 212: 1}},
                                                  "unitReach": [[1, 201, 1, 1], [1, 212, 25, 1]]}))
        # Per latch track (UNIT_LATCH_RULE): one play runs track 1 or track 2 commands, never both at one time.
        error = self.outcome([[(60, 0, 0, 212)], [(90, 0, 1, 201), (95, 0, 0, 212)], [(99, 0, 0, 212)]],
                             [_cue(7, 25), _cue(-1, 1)])
        self.assertEqual((error.reason, error.details["unitCommands"], error.details["unitReach"]),
                         ("unit_stage_commands", {1: {212: 1}, 2: {201: 1, 212: 1}},
                          [[1, 212, 25, 1], [2, 201, 1, 1], [2, 212, 25, 1]]))
        self.assertRegex(str(error), r"^The stage source has no cue for this song's ordinary stage commands: .*"
                                     r"unit stage command compiler")
        error = self.outcome([[(60, 0, 0, 212)]], [_cue(2)])
        self.assertEqual((error.reason, error.details["unitCommands"], error.details["laneGroups"]),
                         ("no_op299", {1: {212: 1}}, [2]))
        error = self.outcome([[(60, 120, 5), (90, 120, 5)]], [_cue(2)])
        self.assertEqual((error.reason, error.details["op299Commands"], error.details["op299Selecting"]),
                         ("no_op299_record", 2, 0))
        error = self.outcome([[(600, 120, 2), (60, 120, 5)]], [_cue(2)], duration=12)
        self.assertEqual((error.reason, error.details["op299Selecting"]), ("past_duration", 1))
        self.assertAlmostEqual(error.details["firstOnset"], 12.4)
        with self.assertRaisesRegex(ValueError, "Unknown SIFAC stage cue outcome"):
            sifac_stage_program.NoStageCues("other", "message")

    def test_op299_commands_outrank_unit_commands_that_select_nothing_here(self):
        # A unit command whose type no record of the stage has does not make the stage a unit stage.
        error = self.outcome([[(60, 0, 0, 212), (90, 120, 5)]], [_cue(2), _cue(-1, 3)])
        self.assertEqual((error.reason, error.details["unitReach"]), ("no_op299_record", []))


_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")
_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_SONGS and _PACS and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SONG_ZIP, SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class SourceUnitCommandTests(unittest.TestCase):
    """Every song stage timeline (126 scene_stage btlb, 121 with a channel 1 score) x the 30 stages."""

    @classmethod
    def setUpClass(cls):
        import zipfile
        from webtools.core import sifac_stage_source
        native = sifac_stage_source.decoder_modules()[0]
        cls.stages = {path.stem: path for path in sorted(Path(_PACS).glob("st*.pac"))}
        cls.cues = {stage: sifac_stage_source.read_cues(path, expected_sha256=None)
                    for stage, path in cls.stages.items()}
        cls.songs = {}
        with zipfile.ZipFile(_SONGS) as archive:
            for name in sorted(archive.namelist()):
                parts = name.split("/")
                if len(parts) != 3 or parts[0] != "live" or parts[2] != parts[1] + ".pac":
                    continue
                live = sifac_stage_source._arc(archive.read(name), native)
                timeline = sifac_stage_source._arc(live["timeline.pac"], native).get(
                    f"scene_stage_{parts[1]}_00.btlb") if "timeline.pac" in live else None
                if timeline is None:
                    continue
                clocks = {sifac_stage_program._read_score(
                    sifac_stage_source._decompress(data, native) if data.startswith(b"cmp\0") else data)
                    for member, data in sifac_stage_source._arc(live.get("score.pac", b""), native).items()
                    if sifac_stage_program._CHART_MEMBER.fullmatch(member)} if "score.pac" in live else set()
                cls.songs[parts[1]] = timeline, clocks.pop() if len(clocks) == 1 else None

    def test_op_2xx_commands_sit_on_the_two_latch_tracks(self):
        """Real data for UNIT_LATCH_RULE and the lane-rule change: every op 2xx command of every song is on track
        (3, 1) or (3, 2) (52 songs each), and 1290 is the one song with both op 299 and op 212. That no op 2xx command
        selects a laned record is not a data fact: UNIT_COMMAND_RULE gives no negative type (EbootUnitCommandTests)."""
        from webtools.core import sifac_stage_timeline
        self.assertEqual(len(self.cues), 30)
        self.assertEqual((len(self.songs), sum(clock is not None for _, clock in self.songs.values())), (126, 121))
        songs_per_op, songs_per_track, both = Counter(), Counter(), []
        for song, (raw, _) in self.songs.items():
            timeline = sifac_stage_timeline.read_timeline(raw)
            opcodes = {event["opcode"] for track in timeline for event in track["events"]}
            songs_per_op.update(opcode for opcode in opcodes if 201 <= opcode <= 298)
            songs_per_track.update({(track["kind"], track["id"]) for track in timeline for event in track["events"]
                                    if 201 <= event["opcode"] <= 298})
            if {212, 299} <= opcodes:
                both.append(song)
        self.assertEqual(songs_per_op, {201: 52, 202: 2, 203: 21, 205: 29, 207: 52, 208: 52, 210: 49, 212: 52})
        self.assertEqual(songs_per_track, {(3, 1): 52, (3, 2): 52})
        self.assertEqual(both, ["1290"])

    def test_no_cue_outcome_census(self):
        """Per song, the outcomes on the 18 mu's stages (st001-st019) and the 12 Aqours / Saint Snow stages
        (st101-st112), default rules, duration 3600 s: 72 songs compile on every mu's stage and select no record of
        an Aqours stage; 48 have no op 299 command and drive every Aqours stage with op 2xx commands; 1290 (op 299
        and op 2xx) compiles on 15 mu's stages (no op299 record on st008/st011/st013). The 5 song archives without a
        channel 1 score (0200, 0570, 1310, 1460, 1940) give no clock."""
        census = Counter()
        for song, (raw, clock) in self.songs.items():
            if clock is None:
                census["no_clock"] += 1
                continue
            outcomes = {}
            for stage, cues in self.cues.items():
                try:
                    compile_cues(raw, cues, audio_lead=clock[0], tempos=clock[1], source_id=stage, duration=3600)
                    outcomes[stage] = "lanes"
                except sifac_stage_program.NoStageCues as error:
                    outcomes[stage] = error.reason
            census[tuple(sorted({outcomes[stage] for stage in self.cues if stage < "st100"})),
                   tuple(sorted({outcomes[stage] for stage in self.cues if stage > "st100"}))] += 1
        self.assertEqual(census, {(("lanes",), ("no_op299_record",)): 72,
                                  (("no_op299",), ("unit_stage_commands",)): 48,
                                  (("lanes", "no_op299_record"), ("unit_stage_commands",)): 1, "no_clock": 5})

    def test_1290_compiles_under_the_source_lane_rules(self):
        """1290 carries op 212 next to its op 299 commands; the source lane rules used to refuse it for that alone.
        Its op 212 commands select only typed records, so the lanes equal the default ones plus the lane values."""
        from webtools.core import sifac_stage_source
        raw, (lead, tempos) = self.songs["1290"]
        compiled = 0
        for stage, cues in self.cues.items():
            entries = sifac_stage_source.read_motion_entries(self.stages[stage])
            lengths = {row["name"][:-len(".bmarc")]: row["endFrame"] / row["fps"] for row in entries
                       if row["name"].endswith(".bmarc") and row["fps"] and row["endFrame"]}
            common = {"audio_lead": lead, "tempos": tempos, "source_id": stage, "duration": 3600,
                      "take_names": sorted(lengths), "motion_entries": entries}
            try:
                default = compile_cues(raw, cues, **common)
            except sifac_stage_program.NoStageCues:
                continue
            lanes = compile_cues(raw, cues, **common, loop0="clip_end", loop2="finish_cycle_hold",
                                 take_lengths=lengths)
            self.assertEqual([[row["start"] for row in lane["events"]] for lane in lanes],
                             [[row["start"] for row in lane["events"]] for lane in default])
            compiled += 1
        self.assertEqual(compiled, 15)  # st008, st011 and st013 have no record of its op 299 groups


_EBOOT = os.environ.get("SIFAC_TEST_EBOOT")


@unittest.skipUnless(_EBOOT and Path(_EBOOT).is_file() and emu.available(),
                     "Set SIFAC_TEST_EBOOT to the SIFAC eboot.bin (needs unicorn and capstone).")
class EbootUnitCommandTests(unittest.TestCase):
    """The op 2xx handler 0xbc2e0 run under unicorn: its dispatch 0xbc410..0xbc674 (jump table 0x5e907c) against
    unit_command_type, and its latch gate 0xbc310..0xbc377 against unit_command_runs."""

    DISPATCH, CALL, SKIP, LATCH, LATCH_END = 0xbc410, 0xbc674, 0xbc679, 0xbc310, 0xbc377

    @classmethod
    def setUpClass(cls):
        cls.machine = machine = emu.Machine(Path(_EBOOT).read_bytes(), ())
        machine.cover(cls.DISPATCH, cls.CALL)
        machine.cover(cls.LATCH, cls.LATCH_END)
        cls.state = {}

        def skip(_):  # 0xbc679: the handler's exit; resume at the stop address with the outcome noted
            cls.state["skipped"] = True
            return cls.state["resume"]

        machine.stub(cls.SKIP, skip)
        cls.listener, cls.record, cls.record_slot, cls.event, cls.frame = (
            machine.alloc(size) for size in (0x400, 0x100, 16, 0x40, 0x100))
        cls.context, cls.flags, cls.left, cls.right, cls.track, cls.track_row = (
            machine.alloc(size) for size in (0x100, 0x100, 0x200, 0x200, 0x20, 0x20))
        machine.write(cls.record_slot, struct.pack("<Q", cls.record))
        for offset, target in ((0x60, cls.flags), (0x28, cls.left), (8, cls.right)):
            machine.write(cls.context + offset, struct.pack("<Q", target))
        machine.write(cls.track, struct.pack("<Q", 0) + struct.pack("<Q", cls.track_row))

    def _run(self, start, stop, registers):
        self.state.clear()
        self.state["resume"] = stop
        self.machine.run(start, stop, registers)
        return not self.state.get("skipped")

    def selected_type(self, opcode, payload):
        from unicorn import x86_const as UX
        machine = self.machine
        machine.write(self.record, bytes(0x100))
        machine.write(self.record + 0x10, payload)  # read_timeline payload = event record + 0x10
        machine.write(self.event, struct.pack("<QQII", self.track, self.record_slot, opcode, 0))
        called = self._run(self.DISPATCH, self.CALL, [(UX.UC_X86_REG_RBX, self.event),
                                                      (UX.UC_X86_REG_R15, self.listener),
                                                      (UX.UC_X86_REG_R12, self.frame),
                                                      (UX.UC_X86_REG_RBP, self.frame + 0x80),
                                                      (UX.UC_X86_REG_RAX, 0), (UX.UC_X86_REG_R13, 0)])
        return machine.uc.reg_read(UX.UC_X86_REG_RSI) & 0xffffffff if called else None

    def test_unit_command_type_is_the_type_the_handler_passes_to_the_manager(self):
        """Every op 195..299 with every first payload byte (204: byte 4; 210/212: also every byte 1 for p0 0..2):
        the esi of the manager call 0xbc674 (record +0x0c is compared with it at 0x239c76), or no call at all."""
        checked = 0
        for opcode in range(195, 300):
            payloads = [bytes([0, 0, 0, 0, value]) if opcode == 204 else bytes([value, 0, 0, 0, 0])
                        for value in range(256)]
            if opcode in (210, 212):
                payloads += [bytes([p0, p1, 0, 0, 0]) for p0 in (0, 1, 2) for p1 in range(256)]
            for payload in payloads:
                expected = sifac_stage_program.unit_command_type(opcode, payload)
                if self.selected_type(opcode, payload) != expected:
                    self.fail(f"op {opcode} payload {payload.hex()}: eboot {self.selected_type(opcode, payload)}, "
                              f"unit_command_type {expected}")
                checked += 1
                self.assertTrue(expected is None or expected >= 0)
        self.assertEqual(checked, 105 * 256 + 2 * 768)

    def test_track_1_runs_until_the_latch_sets_and_track_2_after(self):
        """0xbc310..0xbc371: the latch byte (listener +0x1d) is recomputed only while 0 (flag +0x2c and the +0xa4 >=
        +0x1a0 compare) and gates track id 1 (latch 0) and track id 2 (latch set); other track ids never run."""
        from unicorn import x86_const as UX
        machine = self.machine
        machine.write(self.event, struct.pack("<Q", self.track))
        for latched, flag, (left, right), track_id in (
                (latched, flag, pair, track_id) for latched in (0, 1) for flag in (0, 1)
                for pair in ((5, 6), (6, 6), (7, 6)) for track_id in range(4)):
            machine.write(self.listener + 0x1d, bytes([latched]))
            machine.write(self.flags + 0x2c, bytes([flag]))
            machine.write(self.left + 0xa4, struct.pack("<i", left))
            machine.write(self.right + 0x1a0, struct.pack("<i", right))
            machine.write(self.track_row + 4, struct.pack("<I", track_id))
            ran = self._run(self.LATCH, self.LATCH_END, [(UX.UC_X86_REG_RDI, self.listener),
                                                         (UX.UC_X86_REG_RSI, self.event),
                                                         (UX.UC_X86_REG_RDX, self.context)])
            latch = machine.read(self.listener + 0x1d, 1)[0]
            with self.subTest(latched=latched, flag=flag, left=left, track_id=track_id):
                self.assertEqual(latch, 1 if latched else int(flag == 1 and left >= right))
                self.assertEqual(ran, sifac_stage_program.unit_command_runs(track_id, latch == 1))


if __name__ == "__main__":
    unittest.main()
