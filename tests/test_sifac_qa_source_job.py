"""Authored fixture checks for optional original particle source staging."""

from hashlib import sha256
from pathlib import Path
from struct import pack_into
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import sifac_qa_source_job as source


class ParticleSourceTests(unittest.TestCase):
    def test_particle_sectors_preserve_default_capture_end(self):
        windows = sorted((*source._BASE_WINDOWS, *source._PARTICLE_WINDOWS))
        self.assertEqual(windows[-1], source._BASE_WINDOWS[-1])
        self.assertTrue(all(end <= start for (_, end), (start, _) in zip(windows, windows[1:])))

    def test_particle_selection_preserves_only_the_nested_effect_and_two_textures(self):
        archives = {}

        def archive(tag, members):
            data = bytearray(b"ARC\0" + bytes(44))
            pack_into("<I", data, 8, len(members))
            data[16] = tag
            entries = []
            for name, payload in members.items():
                entries.append(SimpleNamespace(name=name, offset=len(data), size=len(payload)))
                data.extend(payload)
            archives[tag] = entries
            return bytes(data)

        effect = b"authored test particle program"
        textures = {name: name.encode() for name in source._PARTICLE_FILES if name.endswith(".btx")}
        nested = archive(1, {source._CRACKER_EFFECT: effect})
        definitions = archive(2, {source._CRACKER_ARCHIVE: nested, "extra.efxa": b"unrelated"})
        common = archive(3, {**textures, "extra.btx": b"unrelated"})
        decoder = SimpleNamespace(parse_arc=lambda data: archives[data[16]])
        with TemporaryDirectory() as work:
            path = Path(work)
            (path / "effect").mkdir()
            (path / source._PARTICLE_DEFINITIONS).write_bytes(definitions)
            (path / source._PARTICLE_TEXTURES).write_bytes(common)
            with self.assertRaisesRegex(ValueError, "cracker archive identity differs"):
                source._particle_members(path, decoder)
            with patch.object(source, "_CRACKER_ARCHIVE_IDENTITY", (len(nested), sha256(nested).hexdigest())):
                self.assertEqual(source._particle_members(path, decoder), {source._CRACKER_EFFECT: effect, **textures})


if __name__ == "__main__":
    unittest.main()
