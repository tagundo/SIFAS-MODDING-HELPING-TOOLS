"""Authored binary fixtures for moving SIFAC source cues onto the editor grid."""
from collections import Counter
import os
from pathlib import Path
import re
from struct import pack, pack_into, unpack_from
from tempfile import TemporaryDirectory
import unittest
import zipfile

from webtools.core import mv_studio, sifac_stage_source, sifac_stage_timeline


def _brightness_timeline(events, mark=1):
    """One kind 7 track of op 60 events (frame, value) with a u32 payload, as in the songs."""
    commands = b"".join(pack("<IIHHIi", frame, 6, 60, 4, 0, value) for frame, value in events)
    references = b"".join(pack("<2I", mark, index * 20) for index in range(len(events)))
    track = pack("<4I", 7, 1, len(events), 0)
    return pack("<4s5I", b"BTL\0", 1, len(events), len(events), 0, 0) + track + references + commands


def timeline():
    commands = [pack("<IIHHI", 10, 30, 50, 4, 892) + pack("<HH", 2, 7),
                pack("<IIHHI", 45, 0, 317, 0, 0)]
    references = b"".join(pack("<II", mark, position) for mark, position in
                          ((1, 0), (0, 0), (1, len(commands[0])), (0, len(commands[0])), (1, 0), (0, 0)))
    tracks = pack("<8I", 6, 1, 4, 0, 9, 4, 2, 32)
    return pack("<4s5I", b"BTL\0", 2, 6, 2, 1, 0) + tracks + references + b"".join(commands) + b"fixture\0"


class StageTimelineTests(unittest.TestCase):
    def test_source_offsets_stop_references_and_zero_length_commands(self):
        tracks = sifac_stage_timeline.build_tracks(timeline(), track_id="authored", first_frame=20, fps=60)
        first, point = tracks[0]["events"]
        self.assertEqual(tracks[0]["sourceTrack"], {"index": 0, "kind": 6, "id": 1})
        self.assertEqual(len(tracks[1]["events"]), 1)
        self.assertEqual(first["start"], 0)
        self.assertEqual(first["duration"], 20 / 60)
        self.assertEqual(first["values"], {"sourceFrame": 10, "sourceDuration": 30, "opcode": 50,
                                         "flags": 892, "payload": "02000700"})
        self.assertEqual(point["start"], 25 / 60)
        self.assertEqual(point["duration"], 0)
        self.assertNotEqual(first["id"], tracks[1]["events"][0]["id"])

    def test_http_asset_shape_retains_original_stage_time_reference(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "authored.btlb"
            path.write_bytes(timeline())
            result = mv_studio._asset(path, "stageTimeline", stage_timing={"firstFrame": 45, "fps": 60})
        self.assertEqual(result["asset"]["sourceTiming"], {"firstFrame": 45, "fps": 60})
        self.assertEqual(len(result["asset"]["sha256"]), 64)
        self.assertEqual(len(result["stageTracks"]), 1)
        self.assertEqual(result["stageTracks"][0]["events"][0]["start"], 0)

    def test_rejects_malformed_reference_and_duration(self):
        raw = bytearray(timeline())
        pack_into("<I", raw, 60, 1)
        with self.assertRaisesRegex(ValueError, "unknown event"):
            sifac_stage_timeline.read_timeline(bytes(raw))
        with self.assertRaisesRegex(ValueError, "frame rate"):
            sifac_stage_timeline.build_tracks(timeline(), track_id="authored", first_frame=0, fps=0)
        with self.assertRaisesRegex(ValueError, "no events"):
            sifac_stage_timeline.build_tracks(timeline(), track_id="authored", first_frame=46, fps=60)

    def test_stage_brightness_gate_accepts_only_value_100(self):
        """ANALYSIS2 2.1 / A7: op 60 sets the stage brightness B = (value - 1) / 99; the port draws B = 1. B starts at
        1.0, so value 100 keeps B = 1 at any frame (applied at once or faded from 1.0). The gate is
        check_stage_brightness; read_timeline reads every op 60 event."""
        raw = _brightness_timeline([(0, 100), (0, 100)])
        tracks = sifac_stage_timeline.read_timeline(raw)
        self.assertEqual([event["opcode"] for event in tracks[0]["events"]], [60, 60])
        self.assertEqual(sifac_stage_timeline.check_stage_brightness(raw), 2)
        self.assertEqual(sifac_stage_timeline.check_stage_brightness(_brightness_timeline([(3, 100)])), 1)
        self.assertEqual(sifac_stage_timeline.check_stage_brightness(_brightness_timeline([(0, 100), (120, 100)])), 2)
        for events, text in (([(0, 99)], "to 99 at frame 0"), ([(3, 101)], "to 101 at frame 3"),
                             ([(0, 100), (120, 1)], "to 1 at frame 120")):
            with self.subTest(events=events):
                raw = _brightness_timeline(events)
                self.assertEqual(len(sifac_stage_timeline.read_timeline(raw)[0]["events"]), len(events))
                with self.assertRaisesRegex(ValueError, text):
                    sifac_stage_timeline.check_stage_brightness(raw)
        # An event no track references is never played, so it is not gated.
        self.assertEqual(sifac_stage_timeline.check_stage_brightness(_brightness_timeline([(30, 1)], mark=0)), 0)
        short = bytearray(_brightness_timeline([(0, 100)]))
        pack_into("<H", short, 24 + 16 + 8 + 10, 1)
        with self.assertRaisesRegex(ValueError, "brightness .op 60. payload"):
            sifac_stage_timeline.check_stage_brightness(bytes(short[:-3]))


_SONGS = os.environ.get("SIFAC_TEST_SONG_ZIP")


@unittest.skipUnless(_SONGS and Path(_SONGS).is_file() and os.environ.get("SIFAC_TOOLS_DIR"),
                     "Set SIFAC_TEST_SONG_ZIP to the song pack zip and SIFAC_TOOLS_DIR to the decoders.")
class OriginalSongBrightnessGateTests(unittest.TestCase):
    def test_op_60_of_every_song_timeline(self):
        """95 scene_stage timelines carry op 60, all value 100 on kind 7 tracks; 0410 and 0440 start it at frame 3
        (a fade from the initial 1.0 to 1), which keeps B = 1, so the gate passes every song. read_timeline reads all
        518 timelines."""
        native = sifac_stage_source.decoder_modules()[0]
        found, rejected, files = Counter(), {}, 0
        with zipfile.ZipFile(_SONGS) as archive:
            for name in archive.namelist():
                match = re.fullmatch(r"live/(\d{4})/\1\.pac", name)
                if match is None:
                    continue
                live = sifac_stage_source._arc(archive.read(name), native)
                for file, raw in sifac_stage_source._arc(live["timeline.pac"], native).items():
                    if not file.endswith(".btlb"):
                        continue
                    files += 1
                    tracks = sifac_stage_timeline.read_timeline(raw)
                    try:
                        sifac_stage_timeline.check_stage_brightness(raw)
                    except ValueError as error:
                        rejected[file] = str(error)
                    for track in tracks:
                        for event in track["events"]:
                            if event["opcode"] == 60:
                                value, = unpack_from("<h", bytes.fromhex(event["payload"]))
                                found[(file.startswith("scene_stage_"), track["kind"], value, event["sourceFrame"])] += 1
        self.assertEqual(files, 518)
        self.assertEqual(found, {(True, 7, 100, 0): 93, (True, 7, 100, 3): 2})
        self.assertEqual(rejected, {})


if __name__ == "__main__":
    unittest.main()
