"""The generic SIFAC stage import keeps a MAD environment cube only where the bound pixel program samples tEnvMap."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest import mock

from webtools.core import sifac_shader_archive as archive
from webtools.core import sifac_stage_source as source


def _rows(*programs):
    return {"gEmissionByShader": [{"shader": name, "rgba": [0, 0, 0, 1]} for name in programs],
            "gEnvironmentByShader": [{"shader": name, "rgba": [1, 1, 1, 1]} for name in programs]}


class ProgramRuleTests(unittest.TestCase):
    def test_digit_four_of_an_ll3model_name_decides(self):
        self.assertIs(source.environment_program_samples(_rows("ll3model-00003000")), True)
        self.assertIs(source.environment_program_samples(_rows("ll3model-00001010")), True)
        self.assertIs(source.environment_program_samples(_rows("ll3model-10000000")), False)
        self.assertIs(source.environment_program_samples(_rows("ll3model-00000010")), False)
        self.assertIs(source.environment_program_samples(_rows("ll3model-00003000", "ll3model-10003000")), True)

    def test_unknown_programs_are_not_guessed(self):
        for slots in (_rows("water-02"), _rows("sea-1001"), _rows("ll3model_nofog-00000000"), _rows("ll3model-000"),
                      _rows("ll3model-0000300"), _rows("ll3model-00003000", "ll3model-10000000"),
                      _rows("ll3model-10000000", "water-01"), _rows("sea-1000", "water-01"), {},
                      {"madSpecularByShader": [{"shader": "x"}]}):
            self.assertIsNone(source.environment_program_samples(slots), slots)

    def test_archive_checked_programs(self):
        self.assertIs(source.environment_program_samples(_rows("sea-1000")), False)
        for program in ("sea-1011", "water-00", "water-01", "water-11"):
            self.assertIs(source.environment_program_samples(_rows(program)), True, program)
        self.assertIs(source.environment_program_samples(_rows("sea-1000", "ll3model-10000000")), False)


class StageModelGateTests(unittest.TestCase):
    def test_environment_texture_follows_the_bound_program(self):
        materials = [NS(name="sample", env_tex="cubemap", specular_tex=""),
                     NS(name="no_sample", env_tex="cubemap", specular_tex="Spec"),
                     NS(name="water", env_tex="sky", specular_tex=""),
                     NS(name="no_rows", env_tex="sky", specular_tex=""),
                     NS(name="plain", env_tex="", specular_tex="")]
        colors = {"sample": _rows("ll3model-00003000"), "no_sample": _rows("ll3model-10000000"),
                  "water": _rows("water-02"), "no_rows": {}, "plain": _rows("ll3model-00000000")}

        def parse(data, name, bmarc, *, native, material_colors, bind_palettes):
            material_colors.update({key: dict(value) for key, value in colors.items()})
            return NS(model=NS(materials=materials, has_geometry=lambda: True))

        out, notes = {}, []
        with mock.patch.object(source, "_arc", return_value={"stage.bmarc": b""}), \
                mock.patch.object(source, "_parse_bmarc", side_effect=parse):
            source._stage_model({"model.pac": b""}, None, None, material_colors=out, notes=notes)
        self.assertEqual({name: slots.get("environmentTexture") for name, slots in out.items()},
                         {"sample": "cubemap", "no_sample": None, "water": "sky", "no_rows": "sky", "plain": None})
        self.assertEqual(out["no_sample"]["specularTexture"], "spec")
        self.assertEqual(notes, [
            "Environment cubes dropped because the bound pixel program does not sample tEnvMap: no_sample",
            "Environment cubes kept as bound because the bound pixel program could not be checked: no_rows, water"])


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
_SH_CUSTOM = os.environ.get("SIFAC_TEST_SH_CUSTOM_PAC")
_SH_CUSTOM_SHA256 = "d96d2034123726698dfd9d1e3fe690837a0bf39a0a4b344c8f2268b6cfe83ad1"
# Per original stage PAC: (materials whose cube is dropped, materials kept without a checked pixel program).
_GATED = {
    "st003": (["sand_stage_mt"], []),
    "st004": (["metal1_mt"], []),
    "st005": (["Darkwall_mt", "LaserBox_mt", "rogo_circle_mt"], []),
    "st009": (["st09_yuka_mt"], []),
    "st011": (["stndgrass_mt", "syanderia_mt"], []),
    "st013": (["building_mt", "stage_glow_top_mt"], []),
    "st018": (["ocean"], []),
    "st102": (["st_stairs_001", "truss_plane"], []),
    "st103": (["st_stairs_001", "truss_01", "truss_joint_01", "truss_parts", "window"], []),
    "st104": (["sky", "st_stairs_001", "window"], []),
    "st106": (["traspole_mt", "waterlight_mt"], []),
    "st109": (["grass2_mt"], []),
}


def _stage_programs(path):
    native, bmarc, *_ = source.decoder_modules()
    raw, _ = source._read_pac(path, None)
    colors, notes = {}, []
    model = source._stage_model(source._arc(raw, native), native, bmarc, material_colors=colors, notes=notes)
    bound = {row["shader"] for material in model.materials if material.env_tex and material.name in colors
             for key in source._PROGRAM_ROWS for row in colors[material.name].get(key, [])}
    return colors, notes, bound


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR (and SIFAC_TOOLS_DIR) to the original stage PAC folder.")
class OriginalStageGateTests(unittest.TestCase):
    def test_dropped_and_unknown_cubes_per_stage(self):
        seen = {}
        for path in sorted(Path(_PACS).glob("st*.pac")):
            _, notes, _ = _stage_programs(path)
            dropped, unknown = [], []
            for note in notes:
                head, names = note.split(": ", 1)
                (dropped if head.startswith("Environment cubes dropped") else unknown).extend(names.split(", "))
            if dropped or unknown:
                seen[path.stem] = (dropped, unknown)
        self.assertEqual(seen, _GATED)

    @unittest.skipUnless(_SH_CUSTOM, "sh_custom.pac not set")
    def test_name_rule_matches_the_archive_for_every_bound_program(self):
        data = Path(_SH_CUSTOM).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), _SH_CUSTOM_SHA256)
        bound = set()
        for path in sorted(Path(_PACS).glob("st*.pac")):
            bound |= _stage_programs(path)[2]
        self.assertTrue(any(source._LL3MODEL_PROGRAM.fullmatch(program) for program in bound))
        inputs = archive.read_program_inputs(data, bound)
        for program in sorted(bound):
            samples = source.environment_program_samples(_rows(program))
            if samples is not None:
                self.assertEqual(inputs[program]["samplers"].get(archive.ENV_SAMPLER, 0),
                                 inputs[program]["variants"] if samples else 0, program)


@unittest.skipUnless(_SH_CUSTOM, "sh_custom.pac not set")
class ArchiveRuleTests(unittest.TestCase):
    def test_every_ll3model_program_obeys_the_name_rule(self):
        data = Path(_SH_CUSTOM).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), _SH_CUSTOM_SHA256)
        names = [name for name in archive._groups(data) if source._LL3MODEL_PROGRAM.fullmatch(name)]
        self.assertEqual(len(names), 768)
        for program, found in archive.read_program_inputs(data, names).items():
            samples = source.environment_program_samples(_rows(program))
            self.assertEqual(found["samplers"].get(archive.ENV_SAMPLER, 0), found["variants"] if samples else 0,
                             program)


if __name__ == "__main__":
    unittest.main()
