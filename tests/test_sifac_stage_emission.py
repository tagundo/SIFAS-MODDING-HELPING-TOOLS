"""Authored source records for stage emission and scoped score cue operations."""

from struct import pack, pack_into, unpack
from types import SimpleNamespace
import unittest

from webtools.core import sifac_stage_emission as emission
from webtools.core.sifac_stage_source import _stage_textures


def _bml():
    data = bytearray(pack("<4sII16x", b"BML\0", 16, 0))
    data += pack("<4sIIQQ4B4x4B", b"MATE", 28, 0, 80, 0,
                 0, 64, 128, 192, 3, 5, 7, 11)
    data += pack("<4sII", b"DATA", 8, 0) + b"lamp\0\0\0\0"
    return bytes(data)


def _bml_records(mates, draws):
    """MATE records (name, emission, modifier[, texture]) and DRAW records naming a MATE index, like the st102 lights."""
    pool = 28 + 40 * len(mates) + 28 * len(draws) + 12
    offsets, names = {}, b""
    for name in dict.fromkeys(string for name, _, _, *texture in mates for string in (name, *texture)):
        offsets[name] = pool + len(names)
        names += name.encode() + b"\0"
    data = bytearray(pack("<4sII16x", b"BML\0", 16, 0))
    for name, color, modifier, *texture in mates:
        data += pack("<4sIIQQ4B4x4B", b"MATE", 28, 0, offsets[name], offsets[texture[0]] if texture else 0,
                     *color, *modifier)
    for mate in draws:
        data += pack("<4sII4I", b"DRAW", 16, 0, 0, 0, mate, 0)
    return bytes(data + pack("<4sII", b"DATA", len(names), 0) + names)


def _mad():
    material, shader, prop, names = 60, 156, 252, 316
    data = bytearray(names)
    data[:8] = b"mad\x00200\0"
    pack_into("<H", data, 10, 1)
    pack_into("<I", data, 24, material)
    pack_into("<HH", data, 42, 2, 2)
    pack_into("<II", data, 52, shader, prop)
    pack_into("<I", data, material + 4, names)
    pack_into("<HB", data, material + 0x24, 0, 2)
    pack_into("<Ih", data, shader + 4, names + 5, 0)
    pack_into("<h", data, shader + 16, -1)
    pack_into("<I", data, shader + 48 + 4, names + 12)
    pack_into("<h", data, shader + 48 + 16, 0)
    data[shader + 48 + 20] = 2  # fragment program
    data[shader + 48 + 21] = 2
    pack_into("<I", data, prop, names + 18)
    pack_into("<4f", data, prop + 16, 3.5, .25, 2., .75)
    pack_into("<I", data, prop + 32, names + 33)
    pack_into("<4f", data, prop + 32 + 16, 42., 42., 42., 42.)
    return bytes(data + b"lamp\0vertex\0pixel\0gEmissionColor\0gEnvironmentColor\0")


def _specular_sources():
    bml = bytearray(_bml())
    pack_into("<I", bml, 32, 40)
    pack_into("<Q", bml, 40, 92)
    bml[68:68] = pack("<4B4xf", 128, 64, 255, 17, 42.5)

    mad = bytearray(_mad())
    names = mad[316:]
    extra_names = b"vSpecularParamFs\0fixture_surface.tga\0tSpecularMap\0"
    del mad[316:]
    mad += bytes(32 + 48) + names + extra_names
    pack_into("<HHH", mad, 40, 1, 2, 3)
    pack_into("<I", mad, 48, 348)
    pack_into("<I", mad, 64, 396)
    pack_into("<I", mad, 160, 396 + 5)
    pack_into("<I", mad, 208, 396 + 12)
    pack_into("<h", mad, 156 + 48 + 18, 0)
    pack_into("<BB", mad, 156 + 48 + 21, 3, 1)
    pack_into("<I", mad, 252, 396 + 18)
    pack_into("<I", mad, 284, 396 + 33)
    pack_into("<I", mad, 316, 396 + len(names))
    pack_into("<4f", mad, 332, 2.5, .25, 8., 19.5)
    pack_into("<4I", mad, 348, 123, 396 + len(names) + 17, 456, 396 + len(names) + 37)
    return bytes(bml), bytes(mad)


def _palette():
    name = b"s_imageColorEmission\0"
    colors = [[1., 1., 1., 1.], [.25, .5, .75, .125]] + [[0., 0., 0., 0.]] * 21
    values = b"".join(pack("<4f", *row) for row in colors)
    data = bytearray(pack("<4sII", b"BLBN", 0, 0x40000))
    data += pack("<4sIIQQII", b"SYM\0", 24, 0x40000, 60, 440, 0, len(values))
    data += pack("<4sII", b"DATA", len(values), 0x40000) + values
    data += pack("<4sII", b"DATA", len(name), 0x40000) + name
    return bytes(data), colors


def _cue(event_id, start, mode, selector, group_id):
    return {"id": event_id, "start": start, "duration": 4.,
            "values": {"animationTake": "moving lamp", "repeat": True, "clipIn": 1.25},
            "stageSourceCue": {"kind": 1, "loopMode": 3, "unknownIds": [group_id, 0, -1],
                               "materialPalette": {"selectorMode": selector, "applyMode": mode}}}


class StageEmissionTests(unittest.TestCase):
    def test_keeps_packed_vertex_emission_modifier_and_hdr_shader_uniform_separate(self):
        self.assertEqual(emission.read_model_materials(_bml(), _mad()), {"lamp": {
            "vEmissionRgba8": [0, 64, 128, 192],
            "vEmissionRgba": list(unpack("<4f", pack("<4f", 0, 64 / 255, 128 / 255, 192 / 255))),
            "vModifierRgba8": [3, 5, 7, 11],
            "vModifierRgba": list(unpack("<4f", pack("<4f", 3 / 255, 5 / 255, 7 / 255, 11 / 255))),
            "madPrograms": [{"shader": "vertex", "kind": "vertex"}, {"shader": "pixel", "kind": "fragment"}],
            "gEmissionByShader": [{"shader": "pixel", "rgba": [3.5, .25, 2., .75]}],
            "gEnvironmentByShader": [{"shader": "pixel", "rgba": [42., 42., 42., 42.]}],
        }})

    def test_palette_preserves_source_width_order_and_floats(self):
        binary, colors = _palette()
        self.assertEqual(emission.parse_image_color_palette(binary), colors)
        with self.assertRaisesRegex(ValueError, "image color palette"):
            emission.parse_image_color_palette(binary[:-5])

    def test_shader_specular_params_and_texture_resolve_by_material_and_shader(self):
        material = emission.read_model_materials(*_specular_sources())["lamp"]
        self.assertEqual(material["bmlSpecular"], {
            "rgb": list(unpack("<3f", pack("<3f", 128 / 255, 64 / 255, 1.))),
            "exponent": 42.5,
        })
        self.assertEqual(material["madSpecularByShader"], [
            {"shader": "pixel", "rgb": [2.5, .25, 8.], "exponent": 19.5},
        ])
        self.assertEqual(material["specularMapByShader"], [{"shader": "pixel", "texture": "fixture_surface.tga"}])

    def test_native_specular_texture_alias_uses_shared_bounded_reader(self):
        texture = SimpleNamespace(rgba=b"\x80\x40\x20\xff", width=1, height=1, cube=False)
        model = SimpleNamespace(materials=[], embedded_textures={"fixture_surface": texture})
        png = SimpleNamespace(encode_png=lambda *values: values)
        images, _, notes = _stage_textures({}, model, None, png)
        self.assertEqual(images, {})
        images, _, notes = _stage_textures({}, model, None, png,
                                          specular_slots=("Fixture_Surface.TGA", "missing"))
        self.assertEqual(images["Fixture_Surface.TGA"], (texture.rgba, 1, 1))
        self.assertEqual(notes, ["Missing or unsupported specular texture bindings: missing"])

    def test_score_events_keep_code_10_and_scope_packed_palette_to_bound_materials(self):
        direct = {"code": 10, "frames": [0., 30., 36.], "values": [[.125, 0., 4.], [3., -.5, 2.], [0., 1., 0.]],
                  "frameExtras": [[0, 0], [12, 2], [24, 0]]}
        modifier = {"code": 9, "frames": [0.], "values": [[1., 1., 1.]]}
        take = {"name": "moving lamp", "fps": 60, "endFrame": 60, "tracks": [
            {"material": "lamp", "channels": [direct, modifier]},
            {"material": "lamp other", "channels": [modifier]},
            {"material": "Lamp", "channels": [direct]},
        ]}
        materials = {"lamp": {}, "lamp other": {}, "elsewhere": {}}
        lanes = [{"events": [_cue("dynamic", 5., 2, 1, -1), _cue("neutral", 1., 0, 0, 0),
                             _cue("packed", 9., 1, 1, 0)]}]
        _, colors = _palette()
        program = emission.compile_program(materials, [take], lanes, palette=colors, controller_palette=[4, 1])
        self.assertEqual([row["id"] for row in program["events"]], ["neutral", "dynamic", "packed"])
        neutral, dynamic, packed = program["events"]
        self.assertEqual(neutral["multiplyEmission"], ["lamp"])
        self.assertEqual(neutral["replaceModifier"], [])
        self.assertEqual(dynamic["multiplyEmission"], ["lamp"])
        self.assertEqual(dynamic["replaceModifier"], ["lamp", "lamp other"])
        self.assertEqual(dynamic["paletteIndex"], 1)
        self.assertEqual(dynamic["paletteModifierRgba8"], [64, 128, 191, 32])
        self.assertEqual(dynamic["clipIn"], 1.25)
        self.assertEqual(packed["multiplyEmission"], [])
        self.assertEqual(packed["paletteIndex"], 4)
        self.assertEqual(list(program["takes"]["moving lamp"]["bindings"]), ["lamp", "lamp other"])
        self.assertEqual(program["takes"]["moving lamp"]["bindings"]["lamp"]["emissionRgb"], [direct])

        unresolved = emission.compile_program(materials, [take], lanes, palette=colors)["events"][1]
        self.assertEqual(unresolved["paletteControllerSlot"], 1)
        self.assertIsNone(unresolved["paletteIndex"])
        self.assertIsNone(unresolved["paletteModifierRgba8"])

    def test_repeated_bml_names_keep_identical_records_once_and_differing_records_per_draw(self):
        lamp, bulb, other = ("lamp", (1, 2, 3, 255), (9, 9, 9, 9)), ("bulb", (10, 20, 30, 255), (5, 5, 5, 5)), \
            ("bulb", (40, 50, 60, 255), (5, 5, 5, 5))
        data = _bml_records([lamp, bulb, lamp, other], [1, 0, 3, 1, 2])
        single = emission._read_bml_materials(_bml_records([lamp], []))["lamp"]
        bulb_values, other_values = (emission._read_bml_materials(_bml_records([row], []))["bulb"]
                                     for row in (bulb, other))
        materials = emission._read_bml_materials(data)
        reason = emission.PROGRAM_LESS_RECORD_REASON
        self.assertEqual(materials["lamp"], {**single, "bmlRecords": [{"mate": 0, "draws": [1]},
                                                                      {"mate": 2, "draws": [4]}],
                                             "repeatedName": {"owner": {"mate": 0, "draws": [1]}, "programLessRecords": [
                                                 {"mate": 2, "draws": [4], "reason": reason}]}})
        self.assertEqual(materials["bulb"], {
            "vModifierRgba8": [5, 5, 5, 5], "vModifierRgba": bulb_values["vModifierRgba"],
            "bmlVariants": [{"mate": 1, "draws": [0, 3], **bulb_values}, {"mate": 3, "draws": [2], **other_values}],
            "repeatedName": {"owner": {"mate": 1, "draws": [0, 3]},
                             "programLessRecords": [{"mate": 3, "draws": [2], "reason": reason}]}})

        # The ANMT match loop binds the first record of a repeated name (REPEATED_MATE_RULE).
        take = {"name": "lights", "fps": 60, "endFrame": 60,
                "tracks": [{"material": "lamp", "channels": [{"code": 9, "frames": [0.], "values": [[1., 1., 1.]]}]}]}
        for name, owner in (("lamp", {"mate": 0, "draws": [1]}), ("bulb", {"mate": 1, "draws": [0, 3]})):
            take["tracks"][0]["material"] = name
            binding = emission._emission_takes(materials, [take])["lights"]["bindings"][name]
            self.assertEqual(binding, {"channels": [9], "curves": take["tracks"][0]["channels"], "emissionRgb": [],
                                       "ownerRecord": owner})
        take["tracks"][0]["material"] = "lamp"
        self.assertNotIn("ownerRecord", emission._emission_takes({"lamp": single}, [take])["lights"]["bindings"]["lamp"])

    def test_later_records_of_a_repeated_name_get_the_constructor_default_render_state(self):
        bulb = ("bulb", (10, 20, 30, 255), (5, 5, 5, 5))
        mad = bytearray(_mad())
        mad[316:320] = b"bulb"  # The fixture MAD row names "lamp"; rename it to the repeated name.
        materials = emission.read_model_materials(_bml_records([bulb, bulb, bulb], [0, 1, 2]), bytes(mad))
        source = materials["bulb"]
        self.assertEqual(source["repeatedName"]["owner"], {"mate": 0, "draws": [0]})
        later = source["repeatedName"]["programLessRecords"]
        self.assertEqual([row["mate"] for row in later], [1, 2])
        for row in later:
            self.assertEqual(row["renderState"], emission.default_render_state(0, 0))
            state = emission.decode_mad_render_state(row["renderState"])
            self.assertEqual((state["programLess"], state["blendPreset"], state["blend"]["enabled"], state["lit"],
                              state["fog"], state["alphaTest"], state["priority"], state["list"],
                              state["undecodedFlags"]),
                             (True, 1, False, True, False, {"enabled": False, "compare": 6, "reference": 127}, 0x80, 1,
                              0))
        # The MAD programs and uniforms are the name's (the first record's) only.
        self.assertEqual(source["madPrograms"], [{"shader": "vertex", "kind": "vertex"},
                                                 {"shader": "pixel", "kind": "fragment"}])

    def test_mad_modifier_override_replaces_the_mate_modifier_of_the_first_record(self):
        def mad(name, flags, floats):
            data = bytearray(_mad())
            data[316:320] = name
            pack_into("<I", data, 60 + 8, flags)
            pack_into("<4f", data, 60 + 0x3c, *floats)
            return bytes(data)

        floats = (1., .5, -3., 2.)
        packed = [emission._packed_component(value) for value in floats]
        self.assertEqual(packed, [255, 128, 0, 255])
        lamp = emission.read_model_materials(_bml(), mad(b"lamp", 0x200, floats))["lamp"]
        self.assertEqual(lamp["vModifierRgba8"], packed)
        self.assertEqual(lamp["vModifierRgba"], list(unpack("<4f", pack("<4f", *(value / 255 for value in packed)))))
        self.assertEqual(lamp["madModifierOverride"], {"rgba": list(floats), "bmlRgba8": [3, 5, 7, 11]})
        self.assertEqual(lamp["vEmissionRgba8"], [0, 64, 128, 192])
        # Without the bit the floats are ignored and the MATE modifier stays.
        plain = emission.read_model_materials(_bml(), mad(b"lamp", 0, floats))["lamp"]
        self.assertEqual((plain["vModifierRgba8"], "madModifierOverride" in plain), ([3, 5, 7, 11], False))
        # The st009 'Brown' case: (1, 1, 1, 1) over MATE (94, 43, 15, 255) gives white.
        brown = ("lamp", (0, 0, 0, 255), (94, 43, 15, 255))
        white = emission.read_model_materials(_bml_records([brown], [0]), mad(b"lamp", 0x200, (1., 1., 1., 1.)))
        self.assertEqual(white["lamp"]["vModifierRgba8"], [255, 255, 255, 255])
        self.assertEqual(white["lamp"]["vModifierRgba"], [1., 1., 1., 1.])
        # A repeated name: only the first record gets the MAD row, so the records now differ.
        repeated = emission.read_model_materials(_bml_records([brown, brown], [0, 1]),
                                                 mad(b"lamp", 0x200, (1., 1., 1., 1.)))["lamp"]
        self.assertEqual([row["vModifierRgba8"] for row in repeated["bmlVariants"]], [[255] * 4, [94, 43, 15, 255]])
        self.assertNotIn("vModifierRgba8", repeated)
        self.assertNotIn("madModifierOverride", repeated["bmlVariants"][1])

    def test_repeated_bml_names_compare_their_texture_strings_including_empty_ones(self):
        lamp = ("lamp", (1, 2, 3, 255), (9, 9, 9, 9), "")
        same = emission._read_bml_materials(_bml_records([lamp, lamp], [1, 0]))["lamp"]
        self.assertEqual(same["bmlRecords"], [{"mate": 0, "draws": [1]}, {"mate": 1, "draws": [0]}])
        other = emission._read_bml_materials(_bml_records([lamp, (*lamp[:3], "lens.tga")], [0, 1]))["lamp"]
        self.assertEqual([row["mate"] for row in other["bmlVariants"]], [0, 1])
        self.assertEqual(other["vEmissionRgba8"], [1, 2, 3, 255])

    def test_mad_material_without_a_bml_record_is_kept_with_a_note_and_left_unbound(self):
        materials = emission.read_model_materials(_bml_records([("bulb", (0, 0, 0, 0), (0, 0, 0, 0))], [0]), _mad())
        self.assertEqual(materials["lamp"], {
            "madPrograms": [{"shader": "vertex", "kind": "vertex"}, {"shader": "pixel", "kind": "fragment"}],
            "gEmissionByShader": [{"shader": "pixel", "rgba": [3.5, .25, 2., .75]}],
            "gEnvironmentByShader": [{"shader": "pixel", "rgba": [42., 42., 42., 42.]}],
            "bmlRecords": [], "note": "This MAD material has no BML MATE record, so no stage draw uses it."})
        self.assertNotIn("bmlRecords", materials["bulb"])
        take = {"name": "lights", "fps": 60, "endFrame": 60,
                "tracks": [{"material": "lamp", "channels": [{"code": 9, "frames": [0.], "values": [[1., 1., 1.]]}]}]}
        self.assertEqual(emission._emission_takes(materials, [take])["lights"]["bindings"], {})

    def test_rejects_malformed_model_and_shader_references(self):
        with self.assertRaisesRegex(ValueError, "BML material source"):
            emission.read_model_materials(b"BML\0")
        mad = bytearray(_mad())
        pack_into("<h", mad, 156 + 48 + 16, 1)
        with self.assertRaisesRegex(ValueError, "shader property range"):
            emission.read_model_materials(_bml(), bytes(mad))
