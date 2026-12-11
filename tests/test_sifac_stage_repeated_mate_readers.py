"""Repeated BML MATE names (st102-st104) in the UV and cull readers, run over every original stage PAC."""
import os
from pathlib import Path
from struct import unpack_from
import unittest

from webtools.core import sifac_stage_cull as cull
from webtools.core import sifac_stage_emission as emission
from webtools.core import sifac_stage_source as source
from webtools.core import sifac_stage_uv as uv

_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_TOOLS = os.environ.get("SIFAC_TOOLS_DIR")
# Draws of one MATE record with different MESH +0x5e values (house_b, house_c1): not a repeated-name case.
_CULL_MIXED = {"st019"}


def _mates_and_draws(bml):
    mates, draws = [], []
    for tag, start, size in cull._chunks(bml):
        if tag == b"MATE":
            mates.append((emission._name(bml, unpack_from("<Q", bml, start)[0]), start))
        elif tag == b"DRAW":
            draws.append(unpack_from("<I", bml, start + 8)[0])
    return mates, draws


def _uses(entry):
    return entry.get("bmlRecords") or entry.get("bmlVariants")


@unittest.skipUnless(_PACS and _TOOLS, "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class AllStagesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stages = {path.stem: source.read_model_members(path) for path in sorted(Path(_PACS).glob("st*.pac"))}
        cls.layout = {stage: _mates_and_draws(members["bml"]) for stage, members in cls.stages.items()}
        cls.repeated = {}
        for stage, (mates, _) in cls.layout.items():
            names = [name for name, _ in mates]
            found = sorted({name for name in names if names.count(name) > 1})
            if found:
                cls.repeated[stage] = found

    def test_thirty_stages_and_the_repeated_names(self):
        self.assertEqual(len(self.stages), 30)
        self.assertEqual(self.repeated, {stage: ["light_bulb", "move_head_01"] for stage in ("st102", "st103", "st104")})

    def _expected(self, stage, name):
        mates, draws = self.layout[stage]
        return [{"mate": index, "draws": [draw for draw, mate in enumerate(draws) if mate == index]}
                for index, (other, _) in enumerate(mates) if other == name]

    def test_uv_reads_every_stage_and_keeps_every_record(self):
        for stage, members in self.stages.items():
            with self.subTest(stage=stage):
                out = uv.read_mate_uv(members["bml"])["materials"]
                mates, _ = self.layout[stage]
                self.assertEqual(sorted(out), sorted({name for name, _ in mates}))
                emitted = emission.read_model_materials(members["bml"], members["mad"])
                for name, entry in out.items():
                    if name in self.repeated.get(stage, ()):
                        uses = _uses(entry)
                        self.assertEqual([{"mate": row["mate"], "draws": row["draws"]} for row in uses],
                                         self._expected(stage, name))
                        self.assertEqual([row["payload"] for row in uses], [mates[row["mate"]][1] for row in uses])
                        self.assertEqual([{"mate": row["mate"], "draws": row["draws"]} for row in _uses(emitted[name])],
                                         self._expected(stage, name))
                    else:
                        self.assertIsNone(_uses(entry))
                        self.assertIn((name, entry["payload"]), mates)
        # light_bulb differs only in the +0x10 colour and move_head_01 is byte-identical: one UV entry each.
        for stage in self.repeated:
            out = uv.read_mate_uv(self.stages[stage]["bml"])["materials"]
            self.assertEqual([len(out[name].get("bmlRecords", ())) for name in self.repeated[stage]], [2, 2])
            self.assertTrue(all("payload" not in out[name] for name in self.repeated[stage]))

    def test_cull_reads_every_stage_but_the_mixed_record(self):
        for stage, members in self.stages.items():
            with self.subTest(stage=stage):
                if stage in _CULL_MIXED:
                    with self.assertRaisesRegex(ValueError, "house_b, house_c1"):
                        cull.read_draw_cull(members["bml"])
                    self.assertNotIn(stage, self.repeated)
                    continue
                out = cull.read_draw_cull(members["bml"])["materials"]
                for name in self.repeated.get(stage, ()):
                    # Both records of each repeated name are drawn and agree on MESH +0x5e in the source.
                    self.assertEqual(out[name]["bmlRecords"], self._expected(stage, name))
                    self.assertTrue(all(row["draws"] for row in out[name]["bmlRecords"]))
                    self.assertEqual(out[name]["draws"], sum(len(row["draws"]) for row in out[name]["bmlRecords"]))
                for name, entry in out.items():
                    if name not in self.repeated.get(stage, ()):
                        self.assertIsNone(_uses(entry))


if __name__ == "__main__":
    unittest.main()
