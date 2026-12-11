"""The SIFAC MATE texcoord transform and wrap (R18 D1c c19, sh_custom.pac ll3model-000): read from BML, Unity form."""

import hashlib
import os
from pathlib import Path
import random
from struct import pack, pack_into, unpack
import unittest

from webtools.core import sifac_stage_emission as emission
from webtools.core import sifac_stage_source as source
from webtools.core import sifac_stage_uv as uv


def _f32(value):
    return unpack("<f", pack("<f", value))[0]


def _bml(mates, *, size=0x48, align=4):
    """mates: (name, offset, scale, wrap) rows. Names live in a leading chunk the reader skips."""
    text, refs = bytearray(), {}
    for name, *_ in mates:
        if name not in refs:
            refs[name] = 40 + len(text)
            text.extend(name.encode() + b"\0")
    data = bytearray(b"BML\0\x10\0\0\0" + bytes(20)) + pack("<4sII", b"TEXT", len(text), 4 << 16) + text
    data += bytes(-len(data) % 4)
    for name, offset, scale, wrap in mates:
        payload = bytearray(size)
        payload[0:8] = pack("<Q", refs[name])
        payload[0x10:0x1c] = bytes((5, 5, 5, 255, 0x96, 0x96, 0x96, 0xff, 255, 255, 255, 255))
        if size >= 0x38:
            payload[0x28:0x38] = pack("<4f", *offset, *scale)
        if size >= 0x42:
            payload[0x40:0x42] = bytes(wrap)
        data += pack("<4sII", b"MATE", len(payload), align << 16)
        data += bytes(-len(data) % align) + payload
        data += bytes(-len(data) % 4)
    return bytes(data)


def source_tc(u, v, ofs, scl):
    """sh_custom.pac ll3model-000 key 0 (0x5c2b2c0..0x5c2b304): v_add, v_add -1, v_add, v_mad, v_mul (float32)."""
    v15 = _f32(_f32(ofs[1] + v) - 1.0)
    v16 = _f32(ofs[0] + u)
    return _f32(scl[0] * v16), _f32(_f32(scl[1] * v15) + 1.0)


class MainTexStTests(unittest.TestCase):
    def test_unit_values(self):
        out = uv.main_tex_st([0.25, 0.1], [3.0, 3.0])
        self.assertEqual(out["scale"], [3.0, 3.0])
        self.assertEqual(out["offset"], [0.75, _f32(-(_f32(0.1) * 3.0))])
        self.assertAlmostEqual(out["offset"][1], -0.3, places=6)

    def test_negative_zero_is_normalized(self):
        out = uv.main_tex_st([-0.0, 0.0], [3.0, 3.0])
        self.assertEqual(out, {"scale": [3.0, 3.0], "offset": [0.0, 0.0]})
        self.assertEqual([str(v) for v in out["offset"]], ["0.0", "0.0"])
        self.assertTrue(uv.is_identity(uv.main_tex_st([-0.0, -0.0], [1.0, 1.0])))
        self.assertFalse(uv.is_identity(out))

    def test_identity_and_offset_only(self):
        self.assertTrue(uv.is_identity(uv.main_tex_st([0.0, 0.0], [1, 1])))
        self.assertEqual(uv.main_tex_st([0.5, 0.25], [1.0, 1.0]), {"scale": [1.0, 1.0], "offset": [0.5, -0.25]})

    def test_float32_products(self):
        out = uv.main_tex_st([0.1, 0.7], [1.5, 2.5])
        self.assertEqual(out["offset"], [_f32(_f32(0.1) * 1.5), _f32(-(_f32(0.7) * 2.5))])

    def test_refusals(self):
        for offset, scale in (([float("nan"), 0.0], [1.0, 1.0]), ([0.0, 0.0], [float("inf"), 1.0]),
                              ([0.0], [1.0, 1.0]), ([0.0, 0.0], [1.0, 1.0, 1.0]), ([True, 0.0], [1.0, 1.0]),
                              (["0", 0.0], [1.0, 1.0])):
            with self.assertRaises(ValueError):
                uv.main_tex_st(offset, scale)
        with self.assertRaisesRegex(ValueError, "overflows"):
            uv.main_tex_st([3e38, 0.0], [3e38, 1.0])

    def test_unity_sample_on_the_flipped_mesh_equals_the_source_formula(self):
        """(c) The port mesh stores v_m = 1 - v and the textures bottom-up, so Unity's t equals 1 - tc.y."""
        rng = random.Random(19)
        for _ in range(2000):
            ofs = [_f32(rng.uniform(-2, 2)), _f32(rng.uniform(-2, 2))]
            scl = [_f32(rng.uniform(-4, 4)), _f32(rng.uniform(-4, 4))]
            u, v = _f32(rng.uniform(-1, 2)), _f32(rng.uniform(-1, 2))
            st = uv.main_tex_st(ofs, scl)
            s = u * st["scale"][0] + st["offset"][0]
            t = (1.0 - v) * st["scale"][1] + st["offset"][1]
            tc = source_tc(u, v, ofs, scl)
            self.assertAlmostEqual(s, tc[0], delta=1e-5)
            self.assertAlmostEqual(t, 1.0 - tc[1], delta=1e-5)

    def test_yuka_side_aka_vertex_values(self):
        st = uv.main_tex_st([-0.0, 0.0], [3.0, 3.0])
        for u, v in ((0.0, 0.0), (1.2812540531158447, 1.0), (0.640625, 0.5)):
            tc = source_tc(u, v, [-0.0, 0.0], [3.0, 3.0])
            self.assertAlmostEqual(_f32(u * st["scale"][0] + st["offset"][0]), tc[0], delta=1e-6)
            self.assertAlmostEqual(_f32((1.0 - v) * st["scale"][1] + st["offset"][1]), 1.0 - tc[1], delta=1e-6)


class WrapTests(unittest.TestCase):
    def test_decoded_indices(self):
        self.assertEqual(uv.unity_wrap(0), {"index": 0, "gnm": "SQ_TEX_WRAP", "unity": "Repeat", "unityWrapMode": 0})
        self.assertEqual([uv.unity_wrap(i)["unity"] for i in (1, 2, 4)], ["Clamp", "Clamp", "Mirror"])
        self.assertEqual([uv.unity_wrap(i)["gnm"] for i in (1, 2, 4)],
                         ["SQ_TEX_CLAMP_LAST_TEXEL", "SQ_TEX_CLAMP_LAST_TEXEL", "SQ_TEX_MIRROR"])
        self.assertEqual([uv.unity_wrap(i)["unityWrapMode"] for i in (0, 1, 4)], [0, 1, 2])

    def test_other_indices_are_refused(self):
        for index in (3, 5, 6, 7, 8, 255, -1, True, 0.0, "0"):
            with self.assertRaisesRegex(ValueError, "no decoded Unity equivalent"):
                uv.unity_wrap(index)

    def test_table_is_the_eboot_table(self):
        self.assertEqual(uv.WRAP_TABLE, (0, 2, 2, 0, 1, 3, 6, 0))
        self.assertIn("0x92d160", uv.WRAP_RULE)


class ReadMateUvTests(unittest.TestCase):
    def test_fields(self):
        out = uv.read_mate_uv(_bml([("a", (-0.0, 0.0), (3.0, 3.0), (0, 0)), ("b", (0.5, 0.25), (1.0, 2.0), (1, 4))]))
        self.assertEqual((out["rule"], out["wrapRule"]), (uv.RULE, uv.WRAP_RULE))
        rows = out["materials"]
        self.assertEqual(list(rows), ["a", "b"])
        self.assertEqual({k: rows["a"][k] for k in ("uvOffset", "uvScale", "wrap")},
                         {"uvOffset": [-0.0, 0.0], "uvScale": [3.0, 3.0], "wrap": [0, 0]})
        self.assertEqual(str(rows["a"]["uvOffset"][0]), "-0.0")
        self.assertEqual(rows["b"]["wrap"], [1, 4])

    def test_agrees_with_the_emission_reader(self):
        data = _bml([("a", (-0.0, 0.0), (3.0, 3.0), (0, 0)), ("b", (0.5, 0.25), (1.0, 2.0), (2, 0))])
        mine = uv.read_mate_uv(data)["materials"]
        theirs = emission._read_bml_materials(data)
        for name in mine:
            self.assertEqual((mine[name]["uvOffset"], mine[name]["uvScale"]),
                             (theirs[name]["uvOffset"], theirs[name]["uvScale"]))

    def test_aligned_payloads(self):
        out = uv.read_mate_uv(_bml([("a", (0.0, 0.0), (3.0, 1.0), (0, 2))], align=16))
        self.assertEqual(out["materials"]["a"]["uvScale"], [3.0, 1.0])
        self.assertEqual(out["materials"]["a"]["wrap"], [0, 2])

    def test_refusals(self):
        for data in (_bml([("a", (0, 0), (1, 1), (0, 0))], size=0x40), _bml([("a", (0, 0), (1, 1), (0, 0))], size=0x38),
                     _bml([("a", (float("nan"), 0), (1, 1), (0, 0))]), b"BML\0\x11\0\0\0" + bytes(20)):
            with self.assertRaises(ValueError):
                uv.read_mate_uv(data)


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
ST011_PAC = "8b105f8f7206e80c0ae8c38cb7bb1b81648e012c36113017eb05d08f58803f60"


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class St011UvTests(unittest.TestCase):
    """R18 D1c c19: 27 MATE records of 0x48 bytes; only yuka_side_aka (payload 0x3a28) has a non-identity transform,
    offset (-0.0, 0.0), scale (3, 3); every wrap is (0, 0) = Repeat."""

    @classmethod
    def setUpClass(cls):
        members = source.read_model_members(Path(_PACS) / "st011.pac", expected_sha256=ST011_PAC)
        assert hashlib.sha256(members["bml"]).hexdigest().startswith("47b1a160d7b606f2")
        cls.bml = members["bml"]
        cls.out = uv.read_mate_uv(cls.bml)

    def test_records(self):
        rows = self.out["materials"]
        self.assertEqual(len(rows), 27)
        st = {name: uv.main_tex_st(row["uvOffset"], row["uvScale"]) for name, row in rows.items()}
        self.assertEqual([name for name, value in st.items() if not uv.is_identity(value)], ["yuka_side_aka"])
        self.assertEqual(st["yuka_side_aka"], {"scale": [3.0, 3.0], "offset": [0.0, 0.0]})
        self.assertEqual(rows["yuka_side_aka"]["payload"], 0x3a28)
        self.assertEqual([str(v) for v in rows["yuka_side_aka"]["uvOffset"]], ["-0.0", "0.0"])
        self.assertEqual({tuple(row["wrap"]) for row in rows.values()}, {(0, 0)})
        self.assertEqual({uv.unity_wrap(row["wrap"][0])["unity"] for row in rows.values()}, {"Repeat"})

    def test_agrees_with_the_emission_reader(self):
        theirs = emission._read_bml_materials(self.bml)
        self.assertEqual(theirs.keys(), self.out["materials"].keys())
        for name, row in self.out["materials"].items():
            self.assertEqual((row["uvOffset"], row["uvScale"]), (theirs[name]["uvOffset"], theirs[name]["uvScale"]))


def _with_draws(data, mates):
    """Append one DRAW chunk per MATE index (DRAW +0x08 names the MATE record)."""
    for mate in mates:
        data += pack("<4sII", b"DRAW", 12, 4 << 16) + pack("<3I", 0, 0, mate)
    return data


class RepeatedMateNameTests(unittest.TestCase):
    """st102-st104 repeat MATE names; every record stays reachable by MATE index with the draws that use it."""

    def test_records_with_identical_uv_bytes_are_one_material(self):
        data = bytearray(_bml([("a", (0, 0), (1, 1), (0, 0)), ("b", (0, 0), (2, 2), (0, 0)),
                               ("a", (0, 0), (1, 1), (0, 0))]))
        first, second = (row["payload"] for row in uv.read_mate_uv(bytes(data))["materials"]["a"]["bmlRecords"])
        data[second + 0x10] = 9  # a colour byte this reader does not return (the light_bulb case)
        out = uv.read_mate_uv(_with_draws(bytes(data), [2, 0, 1, 2]))["materials"]
        a = out["a"]
        self.assertEqual((a["uvOffset"], a["uvScale"], a["wrap"]), ([0.0, 0.0], [1.0, 1.0], [0, 0]))
        self.assertEqual([(row["mate"], row["draws"]) for row in a["bmlRecords"]], [(0, [1]), (2, [0, 3])])
        self.assertNotIn("payload", a)
        self.assertEqual(first, a["bmlRecords"][0]["payload"])
        self.assertEqual(second, a["bmlRecords"][1]["payload"])
        self.assertNotIn("bmlRecords", out["b"])

    def test_differing_records_are_kept_apart(self):
        a = uv.read_mate_uv(_with_draws(_bml([("a", (0, 0), (1, 1), (0, 0)), ("a", (0.5, 0), (1, 1), (0, 2))]),
                                        [1, 0]))["materials"]["a"]
        self.assertEqual(a["uvScale"], [1.0, 1.0])
        for key in ("uvOffset", "wrap", "payload", "bmlRecords"):
            self.assertNotIn(key, a)
        self.assertEqual([(row["mate"], row["draws"], row["uvOffset"], row["wrap"]) for row in a["bmlVariants"]],
                         [(0, [1], [0.0, 0.0], [0, 0]), (1, [0], [0.5, 0.0], [0, 2])])

    def test_signed_zero_is_a_difference(self):
        a = uv.read_mate_uv(_bml([("a", (0.0, 0), (1, 1), (0, 0)), ("a", (-0.0, 0), (1, 1), (0, 0))]))["materials"]["a"]
        self.assertNotIn("uvOffset", a)
        self.assertEqual([str(row["uvOffset"][0]) for row in a["bmlVariants"]], ["0.0", "-0.0"])
        self.assertEqual([row["draws"] for row in a["bmlVariants"]], [[], []])


def _mad_programs(materials):
    """A MAD of materials [(name, [(program, kind byte)])]: each material binds its own program rows."""
    shaders = [program for _, programs in materials for program in programs]
    material, shader = 60, 60 + 0x60 * len(materials)
    names = shader + 0x30 * len(shaders)
    data = bytearray(names)
    data[:8] = b"mad\x00200\0"
    pack_into("<H", data, 10, len(materials))
    pack_into("<I", data, 24, material)
    pack_into("<HHH", data, 40, 0, len(shaders), 0)
    pack_into("<III", data, 48, 0, shader, 0)
    text, first = bytearray(), 0
    for index, (name, programs) in enumerate(materials):
        pack_into("<I", data, material + 0x60 * index + 4, names + len(text))
        pack_into("<HB", data, material + 0x60 * index + 0x24, first, len(programs))
        text += name.encode() + b"\0"
        first += len(programs)
    for index, (program, kind) in enumerate(shaders):
        pack_into("<I", data, shader + 0x30 * index + 4, names + len(text))
        data[shader + 0x30 * index + 20] = kind
        text += program.encode() + b"\0"
    return bytes(data + text)


class ProgramUvTests(unittest.TestCase):
    """r21 M10/M11: which MATE texcoord components each vertex program applies (UV_PROGRAM_RULE)."""

    def test_components_per_vertex_program(self):
        rows = {program: uv.program_uv_components(program) for program in (
            "ll3model-000", "ll3model-130", "ll3model_nofog-00", "ll3monitor", "water", "sea", "fur_simple-0")}
        self.assertEqual({program: (row["family"], row["offset"], row["scale"], row["decoded"])
                          for program, row in rows.items()},
                         {"ll3model-000": ("ll3model", True, True, True), "ll3model-130": ("ll3model", True, True, True),
                          "ll3model_nofog-00": ("ll3model_nofog", True, True, True),
                          "ll3monitor": ("ll3monitor", True, False, True), "water": ("water", True, False, True),
                          "sea": ("sea", True, False, True), "fur_simple-0": ("fur_simple", False, False, True)})
        self.assertEqual(uv.program_uv_components(None), {"vertexProgram": None, "family": "builtin", "offset": True,
                                                          "scale": True, "decoded": False})
        for program in ("ll3model", "ll3model-002", "water-00", "toon-000", "fur_simple-1", ""):
            with self.assertRaisesRegex(ValueError, "not decoded"):
                uv.program_uv_components(program)

    def test_ignored_components_become_the_identity(self):
        fur = uv.program_uv([-0.0, 0.0], [8.0, 8.0], "fur_simple-0")
        self.assertEqual((fur["uvOffset"], fur["uvScale"], fur["ignored"]), ([0.0, 0.0], [1.0, 1.0], ["scale"]))
        self.assertTrue(uv.is_identity(uv.main_tex_st(fur["uvOffset"], fur["uvScale"])))
        monitor = uv.program_uv([-1.0, 1.0], [2.0, 1.0], "ll3monitor")
        self.assertEqual((monitor["uvOffset"], monitor["uvScale"], monitor["ignored"]),
                         ([-1.0, 1.0], [1.0, 1.0], ["scale"]))
        model = uv.program_uv([0.5, 0.25], [3.0, 2.0], "ll3model-030")
        self.assertEqual((model["uvOffset"], model["uvScale"], model["ignored"]), ([0.5, 0.25], [3.0, 2.0], []))
        builtin = uv.program_uv([0.5, 0.25], [3.0, 2.0], None)
        self.assertEqual((builtin["uvOffset"], builtin["uvScale"], builtin["decoded"]), ([0.5, 0.25], [3.0, 2.0], False))
        # tc = uv + ofs is the RULE formula with scale (1, 1).
        for u, v in ((0.25, 0.75), (-3.5, 12.0)):
            self.assertEqual(source_tc(u, v, (-1.0, 1.0), (1.0, 1.0)), (_f32(u - 1.0), _f32(v + 1.0)))

    def test_read_mate_uv_takes_the_vertex_program_of_the_mad_row(self):
        data = _with_draws(_bml([("floor", (0, 0), (8, 8), (0, 0)), ("screen", (-1, 1), (1, 1), (0, 0)),
                                 ("bulb", (0, 0), (2, 2), (0, 0)), ("bulb", (0, 0), (2, 2), (0, 0)),
                                 ("plain", (0, 0), (4, 4), (0, 0))]), [0, 1, 2, 3, 4])
        mad = _mad_programs([("floor", [("fur_simple-0", 0), ("fur_simple-10000", 2)]),
                             ("screen", [("ll3monitor", 0), ("ll3monitor", 2)]),
                             ("bulb", [("ll3model-000", 0), ("ll3model-00000000", 2)]), ("plain", [])])
        self.assertNotIn("programRule", uv.read_mate_uv(data))
        out = uv.read_mate_uv(data, mad)
        self.assertEqual(out["programRule"], uv.UV_PROGRAM_RULE)
        rows = out["materials"]
        self.assertEqual((rows["floor"]["programUv"]["uvScale"], rows["floor"]["programUv"]["ignored"]),
                         ([1.0, 1.0], ["scale"]))
        self.assertEqual(rows["screen"]["programUv"]["family"], "ll3monitor")
        self.assertEqual(rows["plain"]["programUv"]["family"], "builtin")
        self.assertNotIn("programUv", rows["bulb"])
        self.assertEqual([(row["mate"], row["programUv"]["vertexProgram"]) for row in rows["bulb"]["bmlRecords"]],
                         [(2, "ll3model-000"), (3, None)])
        with self.assertRaisesRegex(ValueError, "several vertex programs"):
            uv.read_mate_uv(data, _mad_programs([("floor", [("ll3model-000", 0), ("ll3model-010", 0)])]))


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class StageProgramUvTests(unittest.TestCase):
    def test_only_st008_s08_bgyuka_mt_has_a_non_identity_component_its_program_ignores(self):
        """r21 M10: every bound vertex program of the 30 stages is decoded; the one ignored non-identity MATE
        component is st008 s08_BGyuka_mt's scale (8, 8) under fur_simple-0, so its UVs stay as stored."""
        ignored, families = [], set()
        stages = sorted(Path(_PACS).glob("st*.pac"))
        self.assertEqual(len(stages), 30)
        for pac in stages:
            members = source.read_model_members(pac)
            for name, row in uv.read_mate_uv(members["bml"], members["mad"])["materials"].items():
                for record in [row] if "programUv" in row else row.get("bmlRecords", row.get("bmlVariants")):
                    found = record["programUv"]
                    families.add(found["family"])
                    if found["ignored"]:
                        ignored.append((pac.stem, name, found["vertexProgram"], found["ignored"]))
        self.assertEqual(ignored, [("st008", "s08_BGyuka_mt", "fur_simple-0", ["scale"])])
        self.assertEqual(families, {"ll3model", "ll3model_nofog", "ll3monitor", "water", "sea", "fur_simple",
                                    "builtin"})


if __name__ == "__main__":
    unittest.main()
