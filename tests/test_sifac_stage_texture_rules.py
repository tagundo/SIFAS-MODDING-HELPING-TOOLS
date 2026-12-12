"""r21 stage texture rules: named program textures without a file stay unbound (M8/M9), the BTX cube flag and the
water/sea environment term (E1-E6), and float32 vertex UVs (E11-E14)."""

from functools import lru_cache
import os
from pathlib import Path
from struct import pack, pack_into, unpack
from types import SimpleNamespace as NS
import unittest

from webtools.core import sifac_stage_emission as emission
from webtools.core import sifac_stage_source as source


def _bc7_mode6(endpoint0, endpoint1, pbits, indices):
    """One BC7 mode-6 block: 7-bit RGBA endpoints, one p-bit each, 16 four-bit indices (the anchor keeps three)."""
    value, bits = 0, 0
    fields = [(1 << 6, 7)] + [(endpoint[channel], 7) for channel in range(4) for endpoint in (endpoint0, endpoint1)]
    fields += [(pbits[0], 1), (pbits[1], 1), (indices[0], 3)] + [(index, 4) for index in indices[1:]]
    for field, width in fields:
        value |= (field & ((1 << width) - 1)) << bits
        bits += width
    return value.to_bytes(16, "little")


WHITE = _bc7_mode6([127] * 4, [127] * 4, (1, 1), [0] * 16)
RAMP = _bc7_mode6([0] * 4, [127] * 4, (0, 1), list(range(8)) * 2)


def _btx(side, levels, *, cube=0):
    """A BC7 BTX: ``levels`` lists the 16-byte block of each stored level (each level filled with that block)."""
    data = bytearray(64)
    data[:4] = b"btx\0"
    pack_into("<HH", data, 8, side, side)
    data[16], data[18], data[23] = 13, len(levels) - 1, cube
    pack_into("<I", data, 24, 64)
    for level, block in enumerate(levels):
        width = max(1, side >> level)
        data += block * (((width + 3) // 4) ** 2)
    return bytes(data)


def _water(program, env, *, texture=None, rim=(0., 1., 0., 0.), extra=()):
    rows = [{"shader": program, "slot": "tNormalMap", "texture": "bump.tga"}, *extra]
    if texture is not None:
        rows.append({"shader": program, "slot": "tEnvMap", "texture": texture})
    return {"madPrograms": [{"shader": program.split("-")[0], "kind": "vertex"}, {"shader": program, "kind": "fragment"}],
            "madTextures": rows, "gEmissionByShader": [{"shader": program, "rgba": [0., 0., 0., 1.]}],
            "gEnvironmentByShader": [{"shader": program, "rgba": list(env)}],
            "gRimLightByShader": [{"shader": program, "rgba": list(rim)}]}


class TextureKindTests(unittest.TestCase):
    def test_a_cube_only_with_header_byte_0x17_equal_to_1(self):
        files = {"sky": _btx(4, [WHITE], cube=1), "flat": _btx(4, [WHITE]), "odd": _btx(4, [WHITE], cube=2)}
        embedded = {"inner": NS(cube=False), "box": NS(cube=True)}
        self.assertEqual({key: source._texture_kind(key, files, embedded)
                          for key in ("sky", "flat", "odd", "inner", "box", "none")},
                         {"sky": "cube", "flat": "2d", "odd": "2d", "inner": "2d", "box": "cube", "none": "missing"})

    def test_single_texel_checks_every_stored_level(self):
        files = {"white": _btx(8, [WHITE, WHITE]), "mixed_mip": _btx(8, [WHITE, RAMP]), "ramp": _btx(4, [RAMP]),
                 "short": _btx(8, [WHITE, WHITE])[:-1]}
        found = {key: source._single_texel(key, files, None, None) for key in files}
        self.assertEqual(found, {"white": [255, 255, 255, 255], "mixed_mip": None, "ramp": None, "short": None})
        self.assertIsNone(source._single_texel("absent", files, None, None))


class UnboundTextureTests(unittest.TestCase):
    """r21 M8/M9: a named program texture with no file is unbound, like a row without a name, in every slot."""

    def test_missing_names_are_unbound_in_every_slot(self):
        rows = [{"shader": "ll3model-00000000", "slot": slot, "texture": texture}
                for slot, texture in (("tSpecularMap", "glow.tga"), ("tNormalMap", "floor_bmp.tga"),
                                      ("tMaskMap", "glow.tga"), ("tLightMap", "map_1.tga"), ("tEnvMap", "sky.tga"))]
        colors = {"stage_mt": {"madTextures": rows, "specularTexture": "glow", "environmentTexture": "sky.tga",
                               "specularMapByShader": [{"shader": "ll3model-00000000", "texture": "glow.tga"}]},
                  "kept_mt": {"madTextures": [{"shader": "p", "slot": "tSpecularMap", "texture": "Spec.TGA"}],
                              "specularTexture": "spec",
                              "specularMapByShader": [{"shader": "p", "texture": "Spec.TGA"}]},
                  "mad_only": {"madTextures": rows, "bmlRecords": []}}
        files = {"spec": b"", "sky": b""}
        unbound = source._unbind_missing_textures(colors, files, {"map_1": NS(cube=False)})
        missing = [(row["slot"], row["texture"]) for row in unbound]
        self.assertEqual(missing, [("tSpecularMap", "glow.tga"), ("tNormalMap", "floor_bmp.tga"),
                                   ("tMaskMap", "glow.tga")])
        self.assertEqual({row["material"] for row in unbound}, {"stage_mt"})
        self.assertEqual({(row["confidence"], row["reason"]) for row in unbound},
                         {("medium", source.UNBOUND_TEXTURE_REASON)})
        stage = colors["stage_mt"]
        self.assertEqual(stage["unboundTextures"], [{key: value for key, value in row.items() if key != "material"}
                                                    for row in unbound])
        # Dropped like an absent name; the stored MAD rows stay.
        self.assertNotIn("specularTexture", stage)
        self.assertNotIn("specularMapByShader", stage)
        self.assertEqual(stage["environmentTexture"], "sky.tga")
        self.assertEqual(stage["madTextures"], rows)
        self.assertEqual((colors["kept_mt"]["specularTexture"], len(colors["kept_mt"]["specularMapByShader"])),
                         ("spec", 1))
        self.assertNotIn("unboundTextures", colors["kept_mt"])
        self.assertNotIn("unboundTextures", colors["mad_only"])

    def test_unbound_normal_maps_are_not_reported_missing(self):
        png = NS(encode_png=lambda *values: values)
        blank = {"diffuse_tex": "", "specular_tex": "", "env_tex": "", "light_tex": ""}
        model = NS(materials=[NS(**blank, normal_tex="floor_bmp.tga"), NS(**blank, normal_tex="gone")],
                   embedded_textures={})
        _, _, notes = source._stage_textures({}, model, None, png, unbound={"floor_bmp"})
        self.assertEqual(notes, ["Missing or unsupported base/normal texture bindings: gone"])


class EnvironmentPlanTests(unittest.TestCase):
    """r21 E1-E6 per material: cubes bind, sea-1011 is ledgered, a one-value 2D texture is a constant with two
    premises, other 2D textures are dropped, and a fileless term is exact only with gEnvironmentColor.xyz = 0."""

    files = {"cubemap": _btx(4, [WHITE], cube=1), "colchip_white": _btx(8, [WHITE, WHITE]), "see_mask": _btx(4, [RAMP])}

    def plan(self, material):
        return source._environment_plan(material, self.files, {}, None, None)

    def test_water_and_sea_actions(self):
        cube = self.plan(_water("water-01", (1., 1., 1., 10.), texture="cubemap.dds", rim=(0., .2, 0., 0.)))
        self.assertEqual({key: cube[key] for key in ("program", "family", "texture", "textureKind", "environmentColor",
                                                      "rimFresnelF0", "maskFactor", "lightPrepass", "action", "exact",
                                                      "premises")},
                         {"program": "water-01", "family": "water", "texture": "cubemap.dds", "textureKind": "cube",
                          "environmentColor": [1., 1., 1., 10.], "rimFresnelF0": 0., "maskFactor": True,
                          "lightPrepass": False, "action": "bind", "exact": True, "premises": []})
        self.assertEqual(cube["rimLight"], [0., .2, 0., 0.])
        sea = self.plan(_water("sea-1011", (.5, .5, .5, 15.), texture="cubemap.dds", rim=(10., .5, 0., 0.)))
        self.assertEqual((sea["action"], sea["exact"], sea["lightPrepass"], sea["maskFactor"]),
                         ("drop", False, True, False))
        self.assertIn("box projection", sea["reason"])
        white = self.plan(_water("water-00", (1., 0., 0., 0.), texture="colchip_white.tga"))
        self.assertEqual((white["action"], white["exact"], white["textureKind"], white["constantRgba8"],
                          white["constantRgba"], white["premises"]),
                         ("constant", False, "2d", [255] * 4, [1.] * 4, list(source.CONSTANT_ENVIRONMENT_PREMISES)))
        mask = self.plan(_water("water-11", (1., 1., 1., 15.), texture="see_mask.tga"))
        self.assertEqual((mask["action"], mask["exact"], mask["textureKind"]), ("drop", False, "2d"))
        zero = self.plan(_water("water-00", (0., 0., 0., 15.)))
        self.assertEqual((zero["action"], zero["exact"], zero["texture"], zero["textureKind"]), ("drop", True, None, None))
        red = self.plan(_water("water-00", (1., 0., 0., 0.)))
        self.assertEqual((red["action"], red["exact"]), ("open", False))
        # A named file that is not in the stage counts as no texture (UNBOUND_TEXTURE_RULE).
        gone = self.plan(_water("water-00", (0., 0., 0., 15.), texture="gone.tga"))
        self.assertEqual((gone["textureKind"], gone["action"], gone["exact"]), ("missing", "drop", True))
        rimless = _water("water-01", (1., 1., 1., 10.), texture="cubemap.dds")
        del rimless["gRimLightByShader"]
        self.assertEqual(self.plan(rimless)["action"], "open")

    def test_other_programs(self):
        self.assertIsNone(self.plan(_water("sea-1000", (.5, .5, .5, 15.), texture="cubemap.dds")))
        lit = _water("ll3model-00003000", (.4, .4, .4, 15.), texture="cubemap.dds")
        lit["madPrograms"][0]["shader"] = "ll3model-000"
        self.assertEqual((self.plan(lit)["action"], self.plan(lit)["exact"]), ("bind", None))
        self.assertNotIn("rimFresnelF0", self.plan(lit))
        flat = _water("ll3model-10002000", (.2, .2, .2, 0.), texture="see_mask.tga")
        self.assertEqual((self.plan(flat)["action"], self.plan(flat)["exact"]), ("drop", False))
        self.assertIsNone(self.plan(_water("ll3model-10000000", (1., 1., 1., 1.), texture="cubemap.dds")))
        self.assertIsNone(self.plan(_water("ll3model-00003000", (1., 1., 1., 1.))))
        self.assertIsNone(self.plan({**_water("water-00", (0., 0., 0., 0.)), "bmlRecords": []}))


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")


@lru_cache(maxsize=None)
def _stage(name):
    return source.load_native(Path(_PACS) / f"{name}.pac", skinned_draws=True)


@unittest.skipUnless(_PACS and os.environ.get("SIFAC_TOOLS_DIR"), "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class OriginalStageTextureRuleTests(unittest.TestCase):
    def test_named_textures_without_a_file(self):
        """r21 M8: the 11 named program texture rows missing from their stage, all treated as unbound."""
        found = {}
        for name in ("st009", "st102", "st107", "st112"):
            stage = _stage(name)
            found[name] = [(row["material"], row["slot"], row["texture"]) for row in stage["unboundTextures"]]
            self.assertEqual({row["confidence"] for row in stage["unboundTextures"]}, {"medium"})
        self.assertEqual(found, {
            "st009": [("st09_dot_mt", "tSpecularMap", "colchip_white.tga"),
                      ("st09_kaidan_mt", "tLightMap", "st09_hodou_msk.tga")],
            "st102": [("decoration_circle", "tLightMap", "tx_light_map_1.tga"),
                      ("truss_01", "tLightMap", "tx_light_map_2.tga"),
                      ("truss_joint_01", "tLightMap", "tx_light_map_3.tga"),
                      ("truss_parts", "tLightMap", "tx_light_map_4.tga")],
            "st107": [("stage_mt", "tSpecularMap", "s107_stage_glw.tga"), ("stage_mt", "tNormalMap", "floor_bmp.tga"),
                      ("stage_mt", "tMaskMap", "s107_stage_glw.tga")],
            "st112": [("road_mt", "tSpecularMap", "fractal_01.tga"), ("road_mt", "tNormalMap", "fractal_01.tga")]})
        for name, material in (("st009", "st09_dot_mt"), ("st107", "stage_mt"), ("st112", "road_mt")):
            colors = _stage(name)["sourceMaterialEmission"][material]
            self.assertNotIn("specularTexture", colors)
            self.assertNotIn("specularMapByShader", colors)
            self.assertFalse(any(note.startswith("Missing or unsupported") for note in _stage(name)["notes"]), name)
        for name in ("st001", "st004", "st011", "st019"):
            self.assertEqual(_stage(name)["unboundTextures"], [], name)

    def test_water_and_sea_environment_plans(self):
        """r21 E2-E6 and the one fileless case they do not cover (st109 kawazoko_mt, gEnvironmentColor (1, 0, 0))."""
        plans = {}
        for name in ("st003", "st006", "st018", "st106", "st109", "st110"):
            for material, plan in _stage(name)["environmentPlans"].items():
                if plan["family"] in ("water", "sea"):
                    plans[f"{name}/{material}"] = (plan["program"], plan["textureKind"], plan["action"], plan["exact"])
        self.assertEqual(plans, {
            "st003/ocean": ("water-01", "cube", "bind", True), "st003/ocean2": ("water-01", "cube", "bind", True),
            "st006/water01_mt": ("water-11", "2d", "drop", False),
            "st006/water02_mt": ("water-01", "cube", "bind", True),
            "st006/water03_mt": ("water-00", None, "drop", True),
            "st018/river_bottom": ("water-00", "2d", "constant", False),
            "st106/sea_mt": ("sea-1011", "cube", "drop", False),
            "st109/kawazoko_mt": ("water-00", None, "open", False),
            "st110/water_mt": ("water-11", "cube", "bind", True)})
        river = _stage("st018")["environmentPlans"]["river_bottom"]
        self.assertEqual((river["constantRgba8"], river["environmentColor"], river["rimFresnelF0"], river["premises"]),
                         ([255] * 4, [1., 0., 0., 0.], 0., list(source.CONSTANT_ENVIRONMENT_PREMISES)))
        self.assertEqual({plan["rimFresnelF0"] for name in ("st003", "st006", "st018", "st106", "st109", "st110")
                          for plan in _stage(name)["environmentPlans"].values() if plan["family"] in ("water", "sea")},
                         {0.})
        # Only BTX cubes are decoded; the 2D environment textures no longer produce cube errors.
        for name in ("st002", "st004", "st006", "st018"):
            self.assertNotIn("Choose a square BC7 SIFAC cube texture.", _stage(name)["notes"], name)
        self.assertEqual(sorted(_stage("st006")["cubeTextures"]), ["cubemap"])

    def test_repeated_mate_names_mark_their_program_less_records(self):
        """r21 M5-M7: st102-st104 light_bulb and move_head_01."""
        expected = {"st102": {"light_bulb": (62, [63]), "move_head_01": (49, [64])},
                    "st103": {"light_bulb": (58, [59]), "move_head_01": (45, [60])},
                    "st104": {"light_bulb": (59, [60]), "move_head_01": (46, [61])}}
        for name, materials in expected.items():
            colors = _stage(name)["sourceMaterialEmission"]
            found = {material: (source_["repeatedName"]["owner"]["mate"],
                                [row["mate"] for row in source_["repeatedName"]["programLessRecords"]])
                     for material, source_ in colors.items() if "repeatedName" in source_}
            self.assertEqual(found, materials, name)
            for material in materials:
                for row in colors[material]["repeatedName"]["programLessRecords"]:
                    state = emission.decode_mad_render_state(row["renderState"])
                    self.assertEqual((state["programLess"], state["renderFlags"], state["blendPreset"],
                                      state["alphaTest"]["enabled"], state["priority"], state["list"]),
                                     (True, 0x1e, 1, False, 0x80, 1))
                    self.assertEqual(row["reason"], emission.PROGRAM_LESS_RECORD_REASON)
            self.assertTrue(any(note.startswith("Repeated MATE names") for note in _stage(name)["notes"]))

    def test_modifier_override(self):
        """r21 M3: only st009 'Brown' changes (MATE 94, 43, 15, 255 -> white)."""
        changed = {}
        for name in ("st004", "st005", "st009", "st019", "st109"):
            for material, colors in _stage(name)["sourceMaterialEmission"].items():
                override = colors.get("madModifierOverride")
                if override is not None:
                    self.assertEqual(override["rgba"], [1., 1., 1., 1.])
                    if override["bmlRgba8"] != colors["vModifierRgba8"]:
                        changed[f"{name}/{material}"] = (override["bmlRgba8"], colors["vModifierRgba8"])
        self.assertEqual(changed, {"st009/Brown": ([94, 43, 15, 255], [255, 255, 255, 255])})

    def test_vertex_uvs_stay_float32_and_unedited(self):
        """r21 E12/E13: st005 Trus_mesh has 26 uv0 rows up to about 5.8e12, st002 five wall draws 242 uv1 rows over
        1000; both reach the hierarchy as their float32 values (V flipped), with no refusal."""
        def rows(name, label, limit):
            found = []
            for node in _stage(name)["hierarchy"]["nodes"]:
                for draw in node.get("submeshes", ()):
                    big = [(u, 1 - v) for u, v in draw.get(label, ()) if max(abs(u), abs(1 - v)) > limit]
                    if big:
                        found.append(big)
            return found

        def f32(value):
            return unpack("<f", pack("<f", value))[0]

        trus = rows("st005", "uv0", 1e5)
        self.assertEqual([len(values) for values in trus], [26])
        self.assertEqual(max(max(abs(u), abs(v)) for u, v in trus[0]), 5767820214272.0)
        walls = rows("st002", "uv1", 1000)
        self.assertEqual([len(values) for values in walls], [58, 50, 100, 22, 12])
        self.assertEqual(max(max(abs(u), abs(v)) for values in walls for u, v in values), 67038.921875)
        for u, v in [row for values in trus + walls for row in values]:
            self.assertEqual((f32(u), f32(v)), (u, v))


if __name__ == "__main__":
    unittest.main()
