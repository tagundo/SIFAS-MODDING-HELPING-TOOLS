"""The declared inputs of PS4 SIFAC shader programs in sh_custom.pac (R18c: environment cube source rule)."""

import hashlib
import os
from pathlib import Path
from struct import pack
import unittest

from webtools.core import sifac_shader_archive as archive


def _pad(data, size=0x20):
    return data + bytes(-len(data) % size)


def _arc(entries, name=b"test"):
    """entries: (tag, name, payload). Layout of tools/sifac_native.parse_arc."""
    head = bytearray(b"ARC\0" + pack("<HHII", 0x100, len(entries), len(entries), 0) + name.ljust(0x20, b"\0"))
    head += bytes(4 * len(entries))
    head = bytearray(_pad(bytes(head)))
    for index, (tag, item, _) in enumerate(entries):
        encoded = item.encode() + b"\0"
        head += _pad(tag.ljust(4, b"\0") + pack("<HHIHHI", 0, index, 0x1000 + index, 0, len(encoded), 0) + encoded)
    offsets = []
    for _, _, payload in entries:
        offsets.append(len(head))
        head += _pad(pack("<II", len(payload), 0x80) + bytes(0x78) + payload)
    for index, offset in enumerate(offsets):
        head[0x30 + 4 * index:0x34 + 4 * index] = pack("<I", offset)
    return bytes(head)


def _shp(samplers, constants, key=0):
    """One SHP with an OrbShdr block: no buffers, the given constants and samplers (names after the records)."""
    head = pack("<II", key, 0) + bytes(0x38)
    orb = bytearray(b"OrbShdr\0" + bytes(0x30))
    orb[0x1c:0x20] = pack("<I", 0)
    orb[0x24:0x2c] = pack("<II", len(constants), len(samplers))
    records = bytearray(0x24 * len(constants) + 0x10 * len(samplers))
    names = bytearray()
    base = len(head) + 0x38
    fixups = []
    for i, name in enumerate(constants):
        fixups.append((0x24 * i + 0x1c, name))
    for i, (name, slot) in enumerate(samplers):
        at = 0x24 * len(constants) + 0x10 * i
        records[at + 8:at + 12] = pack("<I", slot)
        fixups.append((at + 0x0c, name))
    for at, name in fixups:
        target = base + len(records) + len(names)
        records[at:at + 4] = pack("<I", target - (base + at))
        names += name.encode() + b"\0"
    return head + bytes(orb) + bytes(records) + bytes(names)


def _program(variants):
    return _arc([(b"SARC", "sarc", bytes(16))] + [(b"SHP", "v", _shp(*v, key=i)) for i, v in enumerate(variants)])


def _pac(groups):
    inner = _arc([(b"SHG", name, _program(variants)) for name, variants in groups], b"BlShaderArchive")
    return _arc([(b"bin", "ll3model", _arc([(b"bin", "ll3model", inner)], b"ll3model.pac"))], b"sh_custom")


ENV = ([("tColorMap0", 0), ("tEnvMap", 5)], ["gEmissionColor", "gEnvironmentColor"])
PLAIN = ([("tColorMap0", 0), ("tSpecularMap", 2)], ["gEmissionColor"])


class ReadProgramInputsTests(unittest.TestCase):
    def test_counts_variants_per_declared_input(self):
        data = _pac([("ll3model-00003000", [ENV, ENV]), ("ll3model-10000000", [PLAIN, PLAIN, PLAIN])])
        out = archive.read_program_inputs(data, ["ll3model-10000000", "ll3model-00003000"])
        self.assertEqual(out["ll3model-00003000"]["variants"], 2)
        self.assertEqual(out["ll3model-00003000"]["samplers"], {"tColorMap0": 2, "tEnvMap": 2})
        self.assertEqual(out["ll3model-00003000"]["constants"], {"gEmissionColor": 2, "gEnvironmentColor": 2})
        self.assertEqual(out["ll3model-10000000"]["variants"], 3)
        self.assertNotIn(archive.ENV_SAMPLER, out["ll3model-10000000"]["samplers"])
        self.assertNotIn(archive.ENV_CONSTANT, out["ll3model-10000000"]["constants"])

    def test_partial_declaration_is_counted(self):
        out = archive.read_program_inputs(_pac([("p", [ENV, PLAIN])]), ["p"])
        self.assertEqual(out["p"]["samplers"]["tEnvMap"], 1)
        self.assertEqual(out["p"]["variants"], 2)

    def test_anchors_point_into_the_archive(self):
        data = _pac([("a", [PLAIN]), ("b", [ENV])])
        row = archive.read_program_inputs(data, ["b"])["b"]
        blob = data[row["data"]:row["data"] + row["size"]]
        self.assertTrue(blob.startswith(b"ARC\0"))
        self.assertEqual(row["sha256"], hashlib.sha256(blob).hexdigest())
        self.assertEqual(data[row["nameRecord"]:row["nameRecord"] + 3], b"SHG")

    def test_missing_or_duplicate_program_is_refused(self):
        with self.assertRaises(ValueError):
            archive.read_program_inputs(_pac([("a", [PLAIN])]), ["b"])
        with self.assertRaises(ValueError):
            archive.read_program_inputs(_pac([("a", [PLAIN]), ("a", [ENV])]), ["a"])

    def test_not_an_archive_is_refused(self):
        with self.assertRaises(ValueError):
            archive.read_program_inputs(b"XYZ\0" + bytes(64), ["a"])

    @unittest.skipUnless(os.environ.get("SIFAC_TEST_SH_CUSTOM_PAC"), "sh_custom.pac not set")
    def test_st011_programs(self):
        # shader/ps4/sh_custom.pac d96d2034...: st011 syanderia_mt binds ll3model-10000000, dairiseki_mt -00003000
        data = Path(os.environ["SIFAC_TEST_SH_CUSTOM_PAC"]).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(),
                         "d96d2034123726698dfd9d1e3fe690837a0bf39a0a4b344c8f2268b6cfe83ad1")
        out = archive.read_program_inputs(data, ["ll3model-10000000", "ll3model-00003000", "ll3model-00000010"])
        self.assertEqual((out["ll3model-10000000"]["nameRecord"], out["ll3model-10000000"]["hash"],
                          out["ll3model-10000000"]["data"], out["ll3model-10000000"]["variants"]),
                         (0x843c0, 0x4e7616a4, 0x2df8800, 32))
        self.assertNotIn("tEnvMap", out["ll3model-10000000"]["samplers"])
        self.assertNotIn("gEnvironmentColor", out["ll3model-10000000"]["constants"])
        self.assertEqual(out["ll3model-00003000"]["samplers"]["tEnvMap"], 32)
        self.assertEqual(out["ll3model-00003000"]["constants"]["gEnvironmentColor"], 32)
        self.assertEqual(out["ll3model-00000010"]["samplers"]["tMaskMap"], 32)


if __name__ == "__main__":
    unittest.main()
