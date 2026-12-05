"""Authored binary fixtures for moving SIFAC source cues onto the editor grid."""
from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest

from webtools.core import mv_studio, sifac_stage_timeline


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


if __name__ == "__main__":
    unittest.main()
