"""Synthetic BLBN stage light and laser tables."""

import json
from struct import pack, pack_into
import unittest

from webtools.core.sifac_stage_lighting import parse_stage_laser_data, parse_stage_light_data


def _chunk(data, tag, body, alignment=4):
    data.extend(pack("<4sII", tag, len(body), alignment << 16))
    data.extend(bytes(-len(data) % alignment))
    start = len(data)
    data.extend(body)
    data.extend(bytes(-len(data) % 4))
    return start


def _blbn(sections):
    data = bytearray()
    _chunk(data, b"BLBN", b"")
    directory = [_chunk(data, b"SYM\0", bytes(24)) for _ in sections]
    payload = _chunk(data, b"DATA", b"".join(sections.values()), alignment=8)
    for symbol, (name, body) in zip(directory, sections.items()):
        name_offset = _chunk(data, b"DATA", name.encode() + b"\0")
        pack_into("<QQII", data, symbol, payload, name_offset, 0, len(body))
        payload += len(body)
    _chunk(data, b"\0" * 4, b"")
    return data, directory


class SifacStageLightingTests(unittest.TestCase):
    def test_reads_light_records_and_sections_in_a_shared_data_chunk(self):
        data, _ = _blbn({"s_light_datas": pack("<26I", *range(26)),
                         "fogData": pack("<3I", 0xFFFFFFFF, 0x3F800000, 13),
                         "dofData": pack("<2I", 5, 6),
                         "unrecognized_section": bytes(4)})
        lights = parse_stage_light_data(bytes(data))
        self.assertEqual(lights, {"section": "s_light_datas", "recordBytes": 52,
                                  "records": [{"index": 0, "words": list(range(13))},
                                              {"index": 1, "words": list(range(13, 26))}],
                                  "sections": {"fogData": {"words": [0xFFFFFFFF, 0x3F800000, 13]},
                                               "dofData": {"words": [5, 6]}}})
        self.assertEqual(json.loads(json.dumps(lights, allow_nan=False)), lights)

    def test_reads_laser_records_with_stable_source_indices(self):
        data, _ = _blbn({"s_laser_datas": pack("<42I", *range(42))})
        lasers = parse_stage_laser_data(bytes(data))
        self.assertEqual(lasers, {"section": "s_laser_datas", "recordBytes": 84,
                                  "records": [{"index": 0, "words": list(range(21))},
                                              {"index": 1, "words": list(range(21, 42))}]})

    def test_rejects_out_of_chunk_references_and_truncated_names(self):
        data, (symbol,) = _blbn({"s_laser_datas": bytes(84)})
        pack_into("<Q", data, symbol, 12)
        with self.assertRaisesRegex(ValueError, "data reference"):
            parse_stage_laser_data(bytes(data))
        data, (symbol,) = _blbn({"s_laser_datas": bytes(84)})
        pack_into("<Q", data, symbol + 8, len(data) - 1)
        with self.assertRaisesRegex(ValueError, "data reference"):
            parse_stage_laser_data(bytes(data))

    def test_rejects_partial_records_and_invalid_chunk_alignment(self):
        data, _ = _blbn({"s_light_datas": bytes(51)})
        with self.assertRaisesRegex(ValueError, "record table"):
            parse_stage_light_data(bytes(data))
        data, _ = _blbn({"s_laser_datas": bytes(84)})
        pack_into("<I", data, 8, 3 << 16)
        with self.assertRaisesRegex(ValueError, "chunk alignment"):
            parse_stage_laser_data(bytes(data))

    def test_rejects_a_section_crossing_its_data_chunk(self):
        data, (symbol,) = _blbn({"s_laser_datas": bytes(84)})
        pack_into("<I", data, symbol + 20, 168)
        with self.assertRaisesRegex(ValueError, "section"):
            parse_stage_laser_data(bytes(data))
