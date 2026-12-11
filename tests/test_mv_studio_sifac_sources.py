"""A saved stage project binds transient previews back to its source files."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from webtools.core import mv_studio, sifac_stage_source


class SifacSourceProjectTests(unittest.TestCase):
    def test_stage_archive_reopens_original_and_restores_selected_motion(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"SUKUSTA_DIR": directory}):
            path = Path(directory) / "synthetic-stage.pac"
            path.write_bytes(b"synthetic source")

            def load(selected, *, expected_sha256=None):
                digest = hashlib.sha256(selected.read_bytes()).hexdigest()
                if expected_sha256 is not None and digest != expected_sha256:
                    raise ValueError("The SIFAC stage PAC has changed since this project was saved.")
                return {"glb": "/api/viewer/model/" + ("b" if expected_sha256 else "a") * 32 + ".glb",
                        "stageSource": {"kind": "sifac-pac", "path": str(selected), "sha256": digest},
                        "takeOptions": [{"name": "A", "duration": 2}, {"name": "B", "duration": 4}],
                        "animationDuration": 2, "sourceCoverage": {"pending": []}}

            with patch.object(sifac_stage_source, "load_preview", side_effect=load):
                project = mv_studio.open_project(str(path))
                project["stage"].update(animationTake="B", animationDuration=4)
                project["duration"] = 4
                saved = mv_studio.save(project)["path"]
                with zipfile.ZipFile(saved) as archive:
                    self.assertEqual(archive.namelist(), ["project.json"])
                    document = json.loads(archive.read("project.json"))
                self.assertNotIn("glb", document["stage"])
                self.assertNotIn("previewUrl", document["assets"][0])
                result = mv_studio.open_project(saved)
                self.assertEqual(result["stage"]["animationTake"], "B")
                self.assertEqual(result["stage"]["animationDuration"], 4)
                self.assertEqual(result["stage"]["glb"], result["assets"][0]["previewUrl"])
                self.assertNotEqual(result["stage"]["glb"], project["stage"]["glb"])
                path.write_bytes(b"different synthetic source")
                with self.assertRaisesRegex(ValueError, "changed since"):
                    mv_studio.open_project(saved)

    def test_stage_program_resolves_clips_by_the_engine_lookup(self):
        """compile_cues' default engine clip lookup (CLIP_LOOKUP_DEFAULT_RULE) needs the stage's motion entries in
        archive order: _stage_program reads them from the stage PAC with the project's digest and passes them on, so
        a clip that names no take exactly ('move_head_', as st019) resolves to the first entry containing it."""
        from test_sifac_stage_program import _timeline
        from webtools.core import sifac_stage_program

        cues = [{"name": "Head", "kind": 1, "index": None, "attachment": None, "clip": "move_head_",
                 "unknownIds": [-1, 2, -1], "loopMode": 1}]
        entries = [{"name": "move_wood_001.bmarc", "chunks": ["ANSK"], "fps": 60., "endFrame": 60.},
                   {"name": "move_head_001.bmarc", "chunks": ["ANSK"], "fps": 60., "endFrame": 60.},
                   {"name": "move_head_002.bmarc", "chunks": ["ANSK"], "fps": 60., "endFrame": 60.}]
        digest = "a" * 64
        reads = []

        def reader(rows):
            def read(path, *, expected_sha256=None):
                reads.append((path.name, expected_sha256))
                return rows
            return read

        with TemporaryDirectory() as directory, patch.dict(os.environ, {"SUKUSTA_DIR": directory}):
            stage, score = Path(directory) / "st019.pac", Path(directory) / "score.pac"
            stage.write_bytes(b"synthetic stage")
            score.write_bytes(b"synthetic score")
            options = {"scorePath": str(score), "stagePath": str(stage), "stageSha256": digest,
                       "takeNames": ["move_head_001", "move_head_002"], "duration": 30}
            with patch.object(sifac_stage_program, "score_clock", return_value=(2400, ((0., 300000),))), \
                    patch.object(sifac_stage_source, "read_cues", side_effect=reader(cues)), \
                    patch.object(sifac_stage_source, "read_motion_entries", side_effect=reader(entries)):
                row = {"id": "program"}
                lanes = mv_studio._stage_program(_timeline([[(60, 120, 2)]]), row, options)
        self.assertEqual(reads, [("st019.pac", digest), ("st019.pac", digest)])
        event, = lanes[0]["events"]
        self.assertEqual(event["values"]["animationTake"], "move_head_001")
        self.assertEqual(row["stageProgram"], {"audioLeadMillis": 2400, "cueActivations": 1, "animationActivations": 1})


if __name__ == "__main__":
    unittest.main()
