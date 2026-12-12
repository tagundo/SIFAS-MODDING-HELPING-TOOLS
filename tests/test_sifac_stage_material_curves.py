"""Synthetic BMA chunks with material channels and opaque source data."""

import json
from struct import pack, pack_into
import unittest

from webtools.core.sifac_stage_material_curves import parse_bma_material_curves


def _chunk(data, tag, payload):
    start = len(data) + 12
    data.extend(pack("<4sII", tag, len(payload), 0x40000))
    data.extend(payload)
    data.extend(bytes(-len(data) % 4))
    return start


def _bma():
    data = bytearray()
    _chunk(data, b"ANHD", pack("<4sff", b"019\0", 60, 10))
    _chunk(data, b"ANSK", bytes(16))
    header = _chunk(data, b"ANMT", bytes(16))
    name = _chunk(data, b"DATA", b"Fixture Material\0")
    frames = _chunk(data, b"DATA", pack("<fIIfII", 0, 12, 2, 8.5, 0, 0))
    scalar_frames = _chunk(data, b"DATA", pack("<fIIfII", 0, 0, 0, 8.5, 4, 0))
    unknown_frames = _chunk(data, b"DATA", pack("<fIIfII", 0, 0, 0, 8.5, 3, 0))
    vectors = _chunk(data, b"DATA", pack("<6f", 0.25, 0.5, 0.75, 1, 0.5, 0.25))
    scalars = _chunk(data, b"DATA", pack("<2f", 0, 1))
    unknown = _chunk(data, b"DATA", bytes.fromhex("abcdef9876aa"))
    channels = _chunk(data, b"DATA", b"".join(pack("<QQII", keys, values, 2, code) for keys, values, code in
                                              ((frames, vectors, 10), (scalar_frames, scalars, 5),
                                               (unknown_frames, unknown, 81))))
    tracks = _chunk(data, b"DATA", pack("<QQIHH", name, channels, 0x10203040, 3, 0))
    pack_into("<QHH", data, header, tracks, 1, 3)
    _chunk(data, b"\0" * 4, b"")
    return data, {"header": header, "frames": frames, "vectors": vectors,
                  "scalars": scalars, "channels": channels}


class SifacStageMaterialTests(unittest.TestCase):
    def test_preserves_exact_binding_and_raw_material_keys(self):
        data, _ = _bma()
        output = parse_bma_material_curves(bytes(data))
        self.assertEqual((output["fps"], output["endFrame"]), (60, 10))
        track, = output["tracks"]
        self.assertEqual((track["material"], track["materialHash"]), ("Fixture Material", 0x10203040))
        self.assertEqual(track["channels"], [
            {"code": 10, "frames": [0, 8.5], "values": [[1, 0.5, 0.25], [0.25, 0.5, 0.75]],
             "frameExtras": [[12, 2], [0, 0]]},
            {"code": 5, "frames": [0, 8.5], "values": [[0], [1]], "frameExtras": [[0, 0], [4, 0]]},
            {"code": 81, "frames": [0, 8.5], "rawValues": ["abcdef", "9876aa"],
             "frameExtras": [[0, 0], [3, 0]]},
        ])
        self.assertEqual(json.loads(json.dumps(output, allow_nan=False)), output)

    def test_anmt_text_inside_data_is_not_a_chunk(self):
        data = bytearray()
        _chunk(data, b"ANHD", pack("<4sff", b"019\0", 60, 0))
        _chunk(data, b"DATA", b"ANMT" + bytes(20))
        self.assertIsNone(parse_bma_material_curves(bytes(data)))

    def test_rejects_non_payload_pointers_and_size_mismatches(self):
        for target in ("header", "scalars"):
            with self.subTest(target=target):
                data, offsets = _bma()
                pack_into("<Q", data, offsets["channels"], offsets[target])
                with self.assertRaisesRegex(ValueError, "data reference"):
                    parse_bma_material_curves(bytes(data))

    def test_rejects_nonfinite_keys_and_malformed_channel_count(self):
        for target in ("frames", "vectors"):
            with self.subTest(target=target):
                data, offsets = _bma()
                pack_into("<f", data, offsets[target], float("nan"))
                with self.assertRaisesRegex(ValueError, "Non-finite"):
                    parse_bma_material_curves(bytes(data))
        data, offsets = _bma()
        pack_into("<H", data, offsets["header"] + 10, 2)
        with self.assertRaisesRegex(ValueError, "channel count"):
            parse_bma_material_curves(bytes(data))

    def test_rejects_keys_beyond_the_preview_budget(self):
        data, offsets = _bma()
        pack_into("<I", data, offsets["channels"] + 16, 0xFFFFFFFF)
        with self.assertRaisesRegex(ValueError, "keys exceed preview limits"):
            parse_bma_material_curves(bytes(data))
