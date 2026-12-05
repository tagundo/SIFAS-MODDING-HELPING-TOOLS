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
        words = list(range(26))
        words[1] = 44
        data, _ = _blbn({"s_light_datas": pack("<26I", *words),
                         "fogData": pack("<3I", 0xFFFFFFFF, 0x3F800000, 13),
                         "dofData": pack("<2I", 5, 6),
                         "unrecognized_section": bytes(4)})
        lights = parse_stage_light_data(bytes(data))
        self.assertEqual(lights, {"section": "s_light_datas", "recordBytes": 52,
                                  "records": [{"index": 0, "words": words[:13]},
                                              {"index": 1, "words": words[13:]}],
                                  "sections": {"fogData": {"words": [0xFFFFFFFF, 0x3F800000, 13]},
                                               "dofData": {"words": [5, 6]}}})
        self.assertEqual(json.loads(json.dumps(lights, allow_nan=False)), lights)

    def test_decodes_directional_ambient_and_point_lights(self):
        color, color2 = 0xCC332211, 0xFFCCBBAA
        directional = pack("<III8fII", 1, 0, color, 90, 30, *([0] * 6), color2, 0)
        ambient = pack("<III8fII", 2, 1, color, *([0] * 8), color2, 0)
        point = pack("<III8fII", 5, 2, color, 0, 0, 2, 3, 4, 5, 6, 0.25, color2, 0)
        source, _ = _blbn({"s_light_datas": directional + ambient + point})
        light, fill, local = [record["light"] for record in parse_stage_light_data(bytes(source))["records"]]
        self.assertEqual((light["kind"], light["groupMask"], light["yawDegrees"], light["pitchDegrees"]),
                         ("directional", 1, 90, 30))
        for component, expected in zip(light["direction"], (0.86602540378, -0.5, 0)):
            self.assertAlmostEqual(component, expected)
        self.assertEqual(fill, {"kind": "ambient", "groupMask": 2,
                                "color": [17, 34, 51, 204], "color2": [170, 187, 204, 255]})
        self.assertEqual(local, {"kind": "point", "groupMask": 5,
                                 "color": fill["color"], "color2": fill["color2"],
                                 "position": [2, 3, 4], "rangeMin": 5, "rangeMax": 6, "attenuation": 0.25})

    def test_decodes_verified_fog_and_post_processing_fields(self):
        source, _ = _blbn({"s_light_datas": b"", "fogData": pack("<IIfff", 0x12010203, 0xEF040506, 7, 9, .25),
                           "colorCorrectionData": pack("<5f", 1, 1, 1, 1, 1),
                           "dofData": pack("<6f", 3, 6, 0.5, 13, 27, 1)})
        sections = parse_stage_light_data(bytes(source))["sections"]
        self.assertEqual({key: value for key, value in sections["fogData"].items() if key != "words"},
                         {"nearColor": [3, 2, 1, 18], "farColor": [6, 5, 4, 239],
                          "near": 7, "far": 9, "intensity": 0.25})
        self.assertFalse(sections["colorCorrectionData"]["enabled"])
        self.assertEqual({key: value for key, value in sections["dofData"].items() if key != "words"},
                         {"nearStart": 3, "nearEnd": 6, "nearRate": 0.5,
                          "farStart": 13, "farEnd": 27, "farRate": 1})

    def test_keeps_nonfinite_source_words_without_exposing_nonfinite_json(self):
        directional = pack("<III8fII", 1, 0, 0, float("nan"), *([0] * 7), 0, 0)
        source, _ = _blbn({"s_light_datas": directional,
                           "fogData": pack("<IIfff", 0, 0, 3, float("inf"), 1)})
        output = parse_stage_light_data(bytes(source))
        self.assertNotIn("light", output["records"][0])
        self.assertNotIn("far", output["sections"]["fogData"])
        json.dumps(output, allow_nan=False)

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
