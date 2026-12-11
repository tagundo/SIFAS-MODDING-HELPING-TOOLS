"""Authored and original SIFAC scene timelines for the DOF command reader."""
from collections import Counter
import os
from pathlib import Path
from struct import pack
import unittest
import zipfile

from webtools.core import sifac_stage_dof, sifac_stage_source


def timeline(events, kind=0):
    commands = [pack("<IIHHI", frame, duration, opcode, len(payload), 0) + payload
                for frame, duration, opcode, payload in events]
    offsets = [sum(len(command) for command in commands[:index]) for index in range(len(commands))]
    references = b"".join(pack("<II", 1, offset) for offset in offsets)
    tracks = pack("<4I", kind, 1, len(commands), 0)
    return pack("<4s5I", b"BTL\0", 1, len(commands), len(commands), 1, 0) + tracks + references + b"".join(commands)


class DofCommandTests(unittest.TestCase):
    def test_reads_named_fields_in_track_order(self):
        raw = timeline([(0, 1, 112, pack("<B3xf", 1, 2.0)),
                        (1447, 1, 105, pack("<ffffi", 2.5, 6.5, 0.75, 0, 0)),
                        (1447, 1, 107, pack("<ffffi", 0, 0, 0, 0.5, 2)),
                        (1500, 1, 103, b"\0" * 4),
                        (3051, 1, 106, pack("<iffffffi", 9, 1.0, 4.0, 1.0, -1.0, 0, 0, 0)),
                        (3200, 1, 110, pack("<f", 0.25)),
                        (749, 10, 135, b""), (1349, 10, 136, b"")])
        result = sifac_stage_dof.read_dof(raw, fps=60)
        reset, far, near, member, fade = result["dof"]
        self.assertEqual(reset, {"index": 0, "sourceFrame": 0, "sourceDuration": 1, "seconds": 0, "opcode": 112,
                                 "command": "reset", "flag": 1, "value": 2.0})
        self.assertEqual((far["command"], far["targetChr"], far["farStart"], far["farEnd"], far["farRate"]),
                         ("far", 0, 2.5, 6.5, 0.75))
        self.assertEqual(far["seconds"], 1447 / 60)
        self.assertEqual((near["command"], near["nearStart"], near["time"], near["curve"]), ("near", 0, 0.5, 2))
        self.assertEqual({key: member[key] for key in ("targetChr", "farStartOffset", "farEndOffset", "farRate",
                                                        "nearOffset", "nearRate", "time", "curve")},
                         {"targetChr": 9, "farStartOffset": 1.0, "farEndOffset": 4.0, "farRate": 1.0,
                          "nearOffset": -1.0, "nearRate": 0, "time": 0, "curve": 0})
        self.assertEqual((fade["command"], fade["time"], fade["far"], fade["near"]), ("fade", 0.25, True, False))
        self.assertEqual([(flag["sourceFrame"], flag["set"]) for flag in result["cameraFlag"]],
                         [(749, True), (1349, False)])

    def test_rejects_unexpected_payloads_and_tracks(self):
        with self.assertRaisesRegex(ValueError, "command 105 has an unexpected payload size"):
            sifac_stage_dof.read_dof(timeline([(0, 1, 105, pack("<ffff", 1, 2, 3, 4))]), fps=60)
        with self.assertRaisesRegex(ValueError, "command 109 has an invalid number"):
            sifac_stage_dof.read_dof(timeline([(0, 1, 109, pack("<f", float("nan")))]), fps=60)
        with self.assertRaisesRegex(ValueError, "camera flag command 135"):
            sifac_stage_dof.read_dof(timeline([(0, 1, 135, b"\0" * 4)]), fps=60)
        with self.assertRaisesRegex(ValueError, "one kind-0 track"):
            sifac_stage_dof.read_dof(timeline([(0, 1, 109, pack("<f", 1))], kind=6), fps=60)
        with self.assertRaisesRegex(ValueError, "frame rate"):
            sifac_stage_dof.read_dof(timeline([(0, 1, 109, pack("<f", 1))]), fps=0)


_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")


@unittest.skipUnless(_SONGS and Path(_SONGS).is_file(),
                     "Set SIFAC_TEST_SONG_ZIP to the song pack zip and SIFAC_TOOLS_DIR to the decoders.")
class OriginalSongTests(unittest.TestCase):
    def test_0540_and_0550_command_counts(self):
        native = sifac_stage_source.decoder_modules()[0]
        expected = {"0540": {105: 27, 106: 8, 107: 19, 109: 10, 112: 23, 135: 2, 136: 1},
                    "0550": {105: 3, 107: 3, 109: 2, 112: 5, 135: 2, 136: 1}}
        with zipfile.ZipFile(_SONGS) as songs:
            for song, counts in expected.items():
                live = sifac_stage_source._arc(songs.read(f"live/{song}/{song}.pac"), native)
                scene = sifac_stage_source._arc(live["timeline.pac"], native)[f"scene_{song}_000_default.btlb"]
                result = sifac_stage_dof.read_dof(scene, fps=60)
                found = Counter(event["opcode"] for event in result["dof"] + result["cameraFlag"])
                self.assertEqual(found, counts, song)
                if song == "0540":
                    first = {command["opcode"]: command for command in reversed(result["dof"])}
        self.assertEqual((first[112]["flag"], first[112]["value"]), (1, 2.0))
        self.assertEqual([round(first[105][key], 4) for key in ("farStart", "farEnd", "farRate", "time")],
                         [2.46, 6.46, 0.7, 0])
        self.assertEqual((first[106]["targetChr"], first[106]["farEndOffset"], first[106]["nearOffset"]),
                         (9, 4.0, -1.0))


if __name__ == "__main__":
    unittest.main()
