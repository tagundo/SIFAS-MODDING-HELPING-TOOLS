"""Synthetic BLBN stage light and laser tables."""

import json
import os
from pathlib import Path
from struct import pack, pack_into
import unittest

from webtools.core import sifac_stage_emission, sifac_stage_lighting, sifac_stage_source
from webtools.core.sifac_stage_lighting import effective_color, parse_stage_laser_data, parse_stage_light_data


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
                                "color": [17, 34, 51, 204], "color2": [170, 187, 204, 255],
                                "effectiveColor": [16, 33, 50, 204]})
        self.assertEqual(local, {"kind": "point", "groupMask": 5,
                                 "color": fill["color"], "color2": fill["color2"],
                                 "effectiveColor": fill["effectiveColor"],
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

    def test_effective_color_is_the_f32_lerp_of_the_lut(self):
        """ANALYSIS2 5.2 light-6: trunc(f32(LUT[w11] + B * (LUT[w2] - LUT[w11])) * 255), LUT[i] = f32(i) / 255."""
        self.assertEqual(effective_color([200, 200, 210, 255], [60, 60, 70, 255]), [200, 200, 209, 255])
        self.assertEqual(effective_color([60, 60, 60, 255], [20, 20, 20, 255]), [59, 59, 59, 255])
        self.assertEqual(effective_color([20, 20, 35, 255], [160, 160, 170, 255]), [19, 19, 34, 255])
        self.assertEqual(effective_color([210, 210, 210, 255], [80, 80, 80, 255]), [209, 209, 209, 255])
        self.assertEqual(effective_color([40, 40, 40, 255], [40, 40, 40, 255]), [40, 40, 40, 255])
        # Brightness 0 gives color2 (the eboot fades from w11 at B = 0 to w2 at B = 1).
        self.assertEqual(effective_color([200, 0, 7, 255], [10, 20, 30, 40], 0.0), [10, 20, 30, 40])
        for value in range(256):
            self.assertIn(effective_color([value], [value])[0], (value, value - 1))


def _state(flags=0, bits=0, values=0, preset=1, programs=2):
    return sifac_stage_emission.decode_mad_render_state({
        "flags": flags, "renderBits": bits, "renderValues": values, "descriptor": [128, preset, 127, 6],
        "programs": programs, "group": 0, "headerFlagMask": 0, "headerFlagValue": 0})


class PointLightRouteTests(unittest.TestCase):
    """r21 E8-E10: no point-light cap; prepass draws take every active group light, forward and unlit draws none."""

    def test_route_by_program_and_render_state(self):
        route = sifac_stage_lighting.point_light_route
        opaque_lit, blended_lit, unlit = _state(), _state(flags=2, preset=0), _state(bits=0x10, values=0)
        self.assertEqual((opaque_lit["lit"], opaque_lit["blend"]["enabled"]), (True, False))
        self.assertEqual((blended_lit["lit"], blended_lit["blend"]["enabled"]), (True, True))
        self.assertFalse(unlit["lit"])
        self.assertEqual(route("ll3model-00000000", opaque_lit), "prepass")
        self.assertEqual(route("ll3model-00003000", blended_lit), "forward")
        self.assertEqual(route("ll3model-00000000", unlit), "unlit")
        self.assertEqual(route("sea-1011", opaque_lit), "prepass")
        for program in ("water-00", "water-01", "water-11"):
            self.assertEqual(route(program, opaque_lit), "forward")
            self.assertEqual(route(program, blended_lit), "forward")
        for program in (None, "sea-1000", "fur_simple-10000", "ll3model_nofog-000", "other-00"):
            self.assertIsNone(route(program, opaque_lit), program)
        self.assertIsNone(route("ll3model-00000000", _state(flags=2, preset=14)))

    def test_unlit_draws_take_no_point_light(self):
        """Lighting flag off clears variant key bit 4: ll3model, ll3model_nofog, fur_simple and the program-less builtin
        read no point light; ll3monitor reads no light at all, whatever the flag (POINT_LIGHT_RULE)."""
        route = sifac_stage_lighting.point_light_route
        unlit, opaque_lit = _state(bits=0x10, values=0), _state()
        for program in ("ll3model-00000000", "ll3model_nofog-000", "fur_simple-10000"):
            self.assertEqual(route(program, unlit), "unlit", program)
        # The blend preset does not matter once bit 4 is clear, even outside the preset table.
        self.assertEqual(route("ll3model-00003000", _state(flags=2, bits=0x10, values=0, preset=14)), "unlit")
        for state in (unlit, opaque_lit, _state(flags=2, preset=0)):
            self.assertEqual(route("ll3monitor", state), "unlit")
        builtin_unlit, builtin_lit = _state(bits=0x10, values=0, programs=0), _state(programs=0)
        self.assertEqual((builtin_unlit["programLess"], builtin_unlit["lit"]), (True, False))
        self.assertEqual(route(None, builtin_unlit), "unlit")
        self.assertIsNone(route(None, builtin_lit))
        # A row with programs but no pixel program is not the builtin.
        self.assertIsNone(route(None, unlit))
        # Water and sea read their lights whatever the flag.
        self.assertEqual((route("water-00", unlit), route("sea-1011", unlit)), ("forward", "prepass"))
        self.assertIsNone(route("sea-1000", unlit))

    def test_prepass_draws_take_every_active_group_light_without_a_cap(self):
        point = pack("<III8fII", 1, 2, 0xffffffff, 0, 0, 2, 3, 4, 5, 6, 1., 0, 0)
        rows = [point] * 5 + [pack("<III8fII", 0, 2, 0xffffffff, 0, 0, 2, 3, 4, 5, 6, 1., 0, 0),  # group 0
                              pack("<III8fII", 1, 2, 0xffffffff, 0, 0, 2, 3, 4, 5, 0, 1., 0, 0),  # rangeMax 0
                              pack("<III8fII", 1, 2, 0xffffffff, 0, 0, 2, 3, 4, 5, 6, 0., 0, 0),  # a = 0
                              pack("<III8fII", 2, 1, 0xffffffff, *([0] * 8), 0, 0)]                # ambient
        source, _ = _blbn({"s_light_datas": b"".join(rows)})
        records = parse_stage_light_data(bytes(source))["records"]
        lights = sifac_stage_lighting.draw_point_lights(records, "prepass")
        self.assertEqual(len(lights), 5)
        self.assertEqual(lights, [records[index]["light"] for index in range(5)])
        self.assertEqual(sifac_stage_lighting.draw_point_lights(records, "forward"), [])
        self.assertEqual(sifac_stage_lighting.draw_point_lights(records, "unlit"), [])
        with self.assertRaisesRegex(ValueError, "not decoded"):
            sifac_stage_lighting.draw_point_lights(records, None)


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalStagePointLightTests(unittest.TestCase):
    def test_prepass_point_lights_per_stage(self):
        """r21 E9: every stage point light is in group 1; only st009 has more than 2 (5, all a = 1.0)."""
        native = sifac_stage_source.decoder_modules()[0]
        counts, groups = {}, set()
        for path in sorted(Path(_PACS).glob("st*.pac")):
            packs = sifac_stage_source._arc(sifac_stage_source._read_pac(path, None)[0], native)
            records = parse_stage_light_data(sifac_stage_source._arc(packs["data.pac"], native)["light_data.lgt"])[
                "records"]
            groups |= {record["light"]["groupMask"] for record in records
                       if record.get("light", {}).get("kind") == "point"}
            lights = sifac_stage_lighting.draw_point_lights(records, "prepass")
            if lights:
                counts[path.stem] = len(lights)
            if path.stem == "st009":
                self.assertEqual({light["attenuation"] for light in lights}, {1.0})
        self.assertEqual(groups, {1})
        self.assertEqual({stage: count for stage, count in counts.items() if count > 2}, {"st009": 5})
        self.assertEqual((counts["st011"], counts["st001"], "st004" in counts, "st019" in counts), (2, 1, False, False))

    def test_point_light_route_of_every_stage_draw(self):
        """Every drawn material of the 4 rebuild stages (st001, st004, st011, st019) has a decoded point-light route;
        the draws still undecoded on the 30 stages are the lit program-less builtin, lit fur_simple and sea-1000."""
        undecoded, routes = {}, {}
        for path in sorted(Path(_PACS).glob("st*.pac")):
            members = sifac_stage_source.read_model_members(path)
            materials = sifac_stage_emission.read_model_materials(members["bml"], members["mad"])
            states = sifac_stage_emission.read_mad_render_states(members["mad"])
            for name, material in sorted(materials.items()):
                if material.get("bmlRecords") == []:
                    continue  # MAD-only: no draw.
                fragments = [row["shader"] for row in material.get("madPrograms", ()) if row["kind"] == "fragment"]
                self.assertLessEqual(len(fragments), 1, (path.stem, name))
                draws = [(name, fragments[0] if fragments else None,
                          sifac_stage_emission.decode_mad_render_state(states[name]))]
                draws += [(f"{name}#{row['mate']}", None, sifac_stage_emission.decode_mad_render_state(row["renderState"]))
                          for row in material.get("repeatedName", {}).get("programLessRecords", ())]
                for draw, program, state in draws:
                    route = sifac_stage_lighting.point_light_route(program, state)
                    routes.setdefault(path.stem, {})[draw] = route
                    if route is None:
                        undecoded.setdefault(path.stem, []).append((draw, program, state["lit"]))
        for stage in ("st001", "st004", "st011", "st019"):
            self.assertNotIn(stage, undecoded)
        # The unlit draws that had no route before: program-less unlit (builtin), ll3monitor (lit or not) and unlit
        # ll3model_nofog.
        unlit = (("st001", "mon_dotmask_mt"), ("st001", "monitor_001"), ("st004", "mon_dotmask_mt"),
                 ("st004", "monitor_001"), ("st011", "candleflare_mt"), ("st011", "godray01_mt"),
                 ("st011", "shadow_mt"), ("st011", "stendgrass_ray_mt"), ("st019", "tree_1"), ("st019", "tree_2"),
                 ("st019", "tree_4"), ("st101", "monitor_001_floor"), ("st112", "build_window"), ("st112", "monitor"))
        self.assertEqual([routes[stage][name] for stage, name in unlit], ["unlit"] * len(unlit))
        self.assertEqual(undecoded, {
            "st007": [("s07_shibafu_mt", "fur_simple-10000", True)],
            "st008": [("s08_BGyuka_mt", "fur_simple-10000", True)],
            "st017": [("Material__373", None, True)],
            "st018": [("water2_mt", None, True), ("water_mt", None, True)],
            "st102": [("light_bulb#63", None, True), ("move_head_01#64", None, True)],
            "st103": [("light_bulb#59", None, True), ("move_head_01#60", None, True)],
            "st104": [("light_bulb#60", None, True), ("move_head_01#61", None, True)],
            "st106": [("waterlight_mt", "sea-1000", True)],
            "st109": [("water2_mt", None, True), ("water_mt", None, True)],
            "st111": [("trs", None, True)]})


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalStageLightTests(unittest.TestCase):
    def test_effective_colors_and_one_group_1_ambient_on_every_stage(self):
        """164 lights: 22 lose 1 in a channel at brightness 1 (light-6). Each stage has exactly one ambient in
        group 1 (record 0), the only ambient a stage model draw (mask model+0x1bc = 1) takes (light-8)."""
        native = sifac_stage_source.decoder_modules()[0]
        lights, lowered, ambients = 0, {}, {}
        for path in sorted(Path(_PACS).glob("st*.pac")):
            packs = sifac_stage_source._arc(sifac_stage_source._read_pac(path, None)[0], native)
            data = sifac_stage_source._arc(packs["data.pac"], native)
            records = parse_stage_light_data(data["light_data.lgt"])["records"]
            for record in records:
                light = record.get("light")
                if light is None:
                    continue
                lights += 1
                if light["effectiveColor"] != light["color"]:
                    lowered[(path.stem, record["index"])] = [a - b for a, b in zip(light["color"],
                                                                                     light["effectiveColor"])]
            ambients[path.stem] = [record["index"] for record in records
                                   if record.get("light", {}).get("kind") == "ambient" and record["light"]["groupMask"] & 1]
        self.assertEqual((len(ambients), lights, len(lowered)), (30, 164, 22))
        self.assertEqual({value for diff in lowered.values() for value in diff}, {0, 1})
        self.assertEqual(lowered[("st005", 0)], [1, 1, 1, 0])
        self.assertEqual(lowered[("st015", 0)], [1, 1, 1, 0])
        self.assertEqual(ambients, {stage: [0] for stage in ambients})
