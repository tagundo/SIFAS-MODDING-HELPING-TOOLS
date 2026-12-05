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


if __name__ == "__main__":
    unittest.main()
