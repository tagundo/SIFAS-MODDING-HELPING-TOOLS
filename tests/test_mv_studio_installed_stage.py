from contextlib import closing
from hashlib import sha256
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path

from webtools.core import mv_studio_installed_stage as stage


def _curve(path, lane, keys):
    name = path.encode("utf-8")
    return struct.pack("<HBI", len(name), lane, len(keys)) + name + b"".join(
        struct.pack("<ffffB", *key) for key in keys)


def _motion(*curves, magic=b"MVSTG01\0", materials=(), flags=b"", beams=b""):
    header = struct.pack("<8sIfIHH", magic, 9300001, 2., len(curves), 12, 5)
    if magic != b"MVSTG01\0":
        header += struct.pack("<I", len(materials)) + flags
    return header + b"bg0006_01_s1model" + b"".join((*curves, *materials)) + beams


class InstalledStageMotionTest(unittest.TestCase):
    def setUp(self):
        self.keys = [(0., 0., 0., 1., 1), (2., 3., 4., 0., 0)]
        self.transform = _curve("bml_axisNode/Glow_Floor", 2, self.keys)

    def decode(self, payload):
        return stage.decode(payload, 9300001, "bg0006_01_s1", "model")

    def read(self, root):
        return stage.read(root, 9300001, "bg0006_01_s1", "model", live=93000)

    def write_receipt(self, root, value=None, *, legacy=False, live=93000):
        catalog = Path(root) / "assets/db/gl/masterdata.db"
        catalog.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(catalog)) as database, database:
            database.execute("CREATE TABLE IF NOT EXISTS _elichika_mv_song_pack_receipt "
                             "(live_id INTEGER PRIMARY KEY, digest TEXT NOT NULL)")
            database.execute("INSERT INTO _elichika_mv_song_pack_receipt VALUES (?,?)", (live, "catalog-digest"))
            if not legacy:
                database.execute("ALTER TABLE _elichika_mv_song_pack_receipt ADD COLUMN stage_motion_sha256 TEXT")
                database.execute("UPDATE _elichika_mv_song_pack_receipt SET stage_motion_sha256=? WHERE live_id=?",
                                 (value, live))

    def write_packet(self, root, payload, *, digest=None):
        folder = Path(root) / "native-stage-motion"
        path = folder / "9300001.bin" if digest is None else folder / "9300001" / f"{digest}.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    def test_existing_legacy_packet_keeps_native_key_bytes(self):
        motion = self.decode(_motion(self.transform))
        (path, lane, keys), = motion["transformCurves"]
        self.assertEqual((path, lane), ("bml_axisNode/Glow_Floor", 2))
        self.assertEqual(list(struct.iter_unpack("<ffffB", keys)), self.keys)

    def test_depth_shader_channels_do_not_become_fake_web_transform_targets(self):
        material = _curve("Shaft", 10, self.keys)
        beam = b"Rig/BeamMesh"
        emitter = struct.pack("<HBHH7f", len(beam), 2, 0, 1, 1., 3., .5, .1, .3, 0., 9.) + beam
        span = struct.pack("<ddd", .5, 1.5, 0.)
        packet = _motion(self.transform, magic=b"MVSTG04\0", materials=(material,), flags=b"\3",
                         beams=struct.pack("<H", 1) + emitter + span)
        result = self.decode(packet)
        self.assertEqual(len(result["transformCurves"]), 1)
        self.assertEqual((result["materialCurves"], result["beams"], result["cameraDepth"]), (1, 1, True))

    def test_rejects_duplicate_targets_invalid_time_truncated_and_foreign_packets(self):
        payload = _motion(self.transform)
        bad_time = _curve("Rig/Glow", 2, [(0., 1., 0., 0., 0), (0., 2., 0., 0., 0)])
        for invalid in (_motion(self.transform, self.transform), _motion(bad_time), payload[:-1], payload + b"x"):
            with self.assertRaises(ValueError):
                self.decode(invalid)
        with self.assertRaises(ValueError):
            stage.decode(payload, 9300001, "different", "model")
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(self.read(root))
            self.write_packet(root, payload)
            self.assertEqual(self.read(root)["duration"], 2.)

    def test_older_or_unrelated_receipts_keep_the_legacy_path(self):
        for receipt in ({"legacy": True}, {"value": None}, {"value": "", "live": 93001}):
            with self.subTest(receipt=receipt), tempfile.TemporaryDirectory() as root:
                self.write_packet(root, _motion(self.transform))
                self.write_receipt(root, **receipt)
                self.assertEqual(self.read(root)["duration"], 2.)

    def test_receipt_selects_verified_packet_and_preserves_legacy_bytes(self):
        legacy = _motion(self.transform)
        updated = _motion(_curve("OtherNode", 2, self.keys))
        digest = sha256(updated).hexdigest()
        with tempfile.TemporaryDirectory() as root:
            legacy_path = self.write_packet(root, legacy)
            self.write_receipt(root, digest)
            with self.assertRaisesRegex(ValueError, "installed stage motion"):
                self.read(root)
            path = self.write_packet(root, updated, digest=digest)
            self.assertEqual(self.read(root)["hash"], digest)
            self.assertEqual(legacy_path.read_bytes(), legacy)
            path.write_bytes(legacy)
            with self.assertRaisesRegex(ValueError, "installed stage motion"):
                self.read(root)

    def test_standalone_receipt_disables_stale_motion_and_invalid_path_is_rejected(self):
        for digest in ("", "../legacy.bin", "A" * 64):
            with self.subTest(digest=digest), tempfile.TemporaryDirectory() as root:
                self.write_packet(root, _motion(self.transform))
                self.write_receipt(root, digest)
                if digest == "":
                    self.assertIsNone(self.read(root))
                else:
                    with self.assertRaisesRegex(ValueError, "installed stage motion"):
                        self.read(root)
