"""The SIFAC per-draw face culling (eboot 0x4700f0 / 0x47b380): BML MESH payload byte +0x5e, by DRAW (A12a, C16)."""

import hashlib
import json
import os
from pathlib import Path
from struct import pack, pack_into
import unittest

from webtools.core import sifac_stage_cull as cull
from webtools.core import sifac_stage_source as source


def _bml(materials, meshes, draws, *, mesh_size=0x60, align=4):
    """materials: names; meshes: MESH payload byte +0x5e values; draws: (node, mesh, material) as u16 at +0/+4/+8.

    The names live in a leading chunk the reader skips; DRAW words are u32 with an explicit zero upper half.
    """
    text, refs = bytearray(), {}

    def string(value):
        if value not in refs:
            refs[value] = 40 + len(text)
            text.extend(value.encode() + b"\0")
        return refs[value]

    chunks = [(b"MATE", pack("<Q", string(name)) + bytes(0x30)) for name in materials]
    for value in meshes:
        payload = bytearray(mesh_size)
        if mesh_size > 0x5e:
            payload[0x5e] = value
        chunks.append((b"MESH", payload))
    chunks += [(b"DRAW", pack("<3I", *draw)) for draw in draws]
    data = bytearray(b"BML\0\x10\0\0\0" + bytes(20)) + pack("<4sII", b"TEXT", len(text), 4 << 16) + text
    data += bytes(-len(data) % 4)
    for tag, payload in chunks:
        data += pack("<4sII", tag, len(payload), align << 16)
        data += bytes(-len(data) % align) + payload
        data += bytes(-len(data) % 4)
    return bytes(data)


class ReadDrawCullTests(unittest.TestCase):
    def test_mesh_byte_selects_back_or_no_culling(self):
        out = cull.read_draw_cull(_bml(["m0", "m1"], [0, 1], [(0, 0, 0), (0, 1, 1)]))
        self.assertEqual({name: row["cull"] for name, row in out["materials"].items()}, {"m0": "back", "m1": "none"})
        self.assertEqual(out["materials"]["m1"], {"cull": "none", "mesh5e": 1, "draws": 1})
        self.assertEqual([(row["draw"], row["mesh"], row["material"], row["mesh5e"], row["cull"]) for row in out["draws"]],
                         [(0, 0, "m0", 0, "back"), (1, 1, "m1", 1, "none")])
        self.assertEqual((out["meshes"], out["rule"]), (2, cull.RULE))

    def test_any_nonzero_byte_draws_both_faces(self):
        out = cull.read_draw_cull(_bml(["a", "b"], [2, 0xff], [(0, 0, 0), (0, 1, 1)]))
        self.assertEqual([row["cull"] for row in out["materials"].values()], ["none", "none"])
        self.assertEqual((cull.cull_of(0), cull.cull_of(1), cull.cull_of(0x80)), ("back", "none", "none"))

    def test_draw_order_not_material_order_picks_the_mesh(self):
        # draw 0 uses mesh 1 (+0x5e 1) with material 1; draw 1 uses mesh 0 (+0x5e 0) with material 0
        out = cull.read_draw_cull(_bml(["m0", "m1"], [0, 1], [(0, 1, 1), (0, 0, 0)]))
        self.assertEqual({name: row["cull"] for name, row in out["materials"].items()}, {"m0": "back", "m1": "none"})

    def test_several_draws_of_one_material_agree(self):
        out = cull.read_draw_cull(_bml(["m"], [1, 1, 1], [(0, 0, 0), (0, 1, 0), (0, 2, 0)]))
        self.assertEqual(out["materials"], {"m": {"cull": "none", "mesh5e": 1, "draws": 3}})

    def test_mixed_values_on_one_material_are_kept_per_value(self):
        # The cull is the draw's MESH byte (DRAW +4), so one MATE record can be drawn culled and unculled (st019).
        out = cull.read_draw_cull(_bml(["m0", "m1"], [0, 1, 0], [(0, 0, 0), (0, 1, 0), (0, 2, 1)]))
        self.assertEqual(out["materials"]["m0"], {"draws": 2, "meshVariants": [
            {"mesh5e": 0, "cull": "back", "draws": [0]}, {"mesh5e": 1, "cull": "none", "draws": [1]}]})
        self.assertEqual(out["materials"]["m1"], {"cull": "back", "mesh5e": 0, "draws": 1})
        self.assertEqual([(row["draw"], row["mesh"], row["cull"]) for row in out["draws"]],
                         [(0, 0, "back"), (1, 1, "none"), (2, 2, "back")])
        # two non-zero values are both "no culling", but each stored value keeps its own draws
        out = cull.read_draw_cull(_bml(["m0"], [2, 1, 2], [(0, 0, 0), (0, 1, 0), (0, 2, 0)]))
        self.assertEqual(out["materials"]["m0"], {"draws": 3, "meshVariants": [
            {"mesh5e": 1, "cull": "none", "draws": [1]}, {"mesh5e": 2, "cull": "none", "draws": [0, 2]}]})

    def test_invalid_records_are_refused(self):
        for bml in (_bml(["m"], [0], [(0, 1, 0)]), _bml(["m"], [0], [(0, 0, 1)]),
                    _bml(["m"], [0], [(0, 0, 0)], mesh_size=0x5e),
                    b"BML\0\x11\0\0\0" + bytes(20)):
            with self.assertRaises(ValueError):
                cull.read_draw_cull(bml)

    def test_aligned_payloads(self):
        out = cull.read_draw_cull(_bml(["m0", "m1"], [0, 1], [(0, 0, 0), (0, 1, 1)], align=16))
        self.assertEqual([row["cull"] for row in out["materials"].values()], ["back", "none"])


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_REFERENCE = os.environ.get("SIFAC_TEST_DRAW_CULL_REFERENCE")
ST011_PAC = "8b105f8f7206e80c0ae8c38cb7bb1b81648e012c36113017eb05d08f58803f60"


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class St011CullTests(unittest.TestCase):
    """R18 D1c uv C16: 86 MESH / 86 DRAW; 39 draws not culled (syanderia_mt 7, candle_mt 7, candleflare_mt 25)."""

    @classmethod
    def setUpClass(cls):
        members = source.read_model_members(Path(_PACS) / "st011.pac", expected_sha256=ST011_PAC)
        assert hashlib.sha256(members["bml"]).hexdigest().startswith("47b1a160d7b606f2")
        cls.out = cull.read_draw_cull(members["bml"])

    def test_counts(self):
        out = self.out
        self.assertEqual((out["meshes"], len(out["draws"])), (86, 86))
        none = {name: row["draws"] for name, row in out["materials"].items() if row["cull"] == "none"}
        self.assertEqual(none, {"candle_mt": 7, "candleflare_mt": 25, "syanderia_mt": 7})
        self.assertEqual(sum(row["cull"] == "none" for row in out["draws"]), 39)
        back = {name: row["draws"] for name, row in out["materials"].items() if row["cull"] == "back"}
        self.assertEqual((len(back), sum(back.values()), back["godray01_mt"]), (24, 47, 24))
        self.assertEqual({row["mesh5e"] for row in out["materials"].values()}, {0, 1})

    @unittest.skipUnless(_REFERENCE, "Set SIFAC_TEST_DRAW_CULL_REFERENCE to the R18 D1c uv draw_cull.json.")
    def test_equals_the_trace_table(self):
        reference = json.loads(Path(_REFERENCE).read_text())
        self.assertEqual([(row["draw"], row["mesh"], row["material"], row["mesh5e"], row["cull"]) for row in self.out["draws"]],
                         [(row["draw"], row["mesh"], row["material"], row["b5e"], row["cull"]) for row in reference["draws"]])


class RepeatedMateNameTests(unittest.TestCase):
    """st102-st104 repeat MATE names; DRAW +0x08 is the MATE index, so each record keeps its own draws."""

    def test_agreeing_records_are_one_material(self):
        out = cull.read_draw_cull(_bml(["m", "n", "m"], [1, 1, 0], [(0, 0, 2), (0, 2, 1), (0, 1, 0)]))
        self.assertEqual(out["materials"]["m"], {"cull": cull.cull_of(1), "mesh5e": 1, "draws": 2,
                                                 "bmlRecords": [{"mate": 0, "draws": [2]}, {"mate": 2, "draws": [0]}]})
        self.assertEqual(out["materials"]["n"], {"cull": cull.cull_of(0), "mesh5e": 0, "draws": 1})

    def test_differing_records_are_kept_apart(self):
        out = cull.read_draw_cull(_bml(["m", "m", "m"], [0, 1], [(0, 0, 0), (0, 1, 1), (0, 1, 1)]))
        self.assertEqual(out["materials"]["m"], {"draws": 3, "bmlVariants": [
            {"mate": 0, "draws": [0], "cull": cull.cull_of(0), "mesh5e": 0},
            {"mate": 1, "draws": [1, 2], "cull": cull.cull_of(1), "mesh5e": 1},
            {"mate": 2, "draws": []}]})

    def test_mixed_values_within_one_record_are_kept_in_its_variant(self):
        out = cull.read_draw_cull(_bml(["m", "m"], [0, 1, 1], [(0, 0, 0), (0, 1, 0), (0, 2, 1)]))
        self.assertEqual(out["materials"]["m"], {"draws": 3, "bmlVariants": [
            {"mate": 0, "draws": [0, 1], "meshVariants": [{"mesh5e": 0, "cull": "back", "draws": [0]},
                                                          {"mesh5e": 1, "cull": "none", "draws": [1]}]},
            {"mate": 1, "draws": [2], "cull": "none", "mesh5e": 1}]})

if __name__ == "__main__":
    unittest.main()
