"""The BC7 reserved-mode rule of SIFAC cube textures (A12b, R18 compose finding F1): byte 0 == 0 -> RGBA (0, 0, 0, 0)."""

from hashlib import sha256
import os
from pathlib import Path
import random
from struct import pack_into
import unittest

from webtools.core import sifac_stage_cube
from webtools.core import sifac_stage_source as source


def cube_fixture(blocks_by_level, side=8, name=b"fixture_cube"):
    """A BTX cube whose faces repeat ``blocks_by_level`` (one bytes object per mip, already block-sized)."""
    header = bytearray(64)
    header[:4] = b"btx\0"
    pack_into("<HH", header, 8, side, side)
    header[16], header[18], header[23] = 13, side.bit_length() - 1, 1
    pack_into("<I8xI", header, 24, 64, 40)
    header[40:40 + len(name) + 1] = name + b"\0"
    face = b"".join(blocks_by_level)
    return bytes(header) + face * 6


def valid_block(rng):
    block = bytearray(rng.randbytes(16))
    if block[0] == 0:
        block[0] = 1 << rng.randrange(8)
    return bytes(block)


class ReservedModeTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(0xA12B)

    def level_blocks(self, side, reserved=()):
        count = ((side + 3) // 4) ** 2
        return b"".join((b"\0" + self.rng.randbytes(15)) if index in reserved else valid_block(self.rng)
                        for index in range(count))

    def test_default_is_the_previous_pillow_decode(self):
        data = cube_fixture([self.level_blocks(8, {1}), self.level_blocks(4), bytes(16), bytes(16)])
        cube = sifac_stage_cube.decode_btx_cube(data)
        self.assertEqual(cube.bc7_reserved, "pillow")
        self.assertEqual(cube, sifac_stage_cube.StageCube(cube.name, cube.size, cube.payload))
        self.assertEqual(cube.rgba(), cube.rgba(bc7_reserved="pillow"))
        side, rgba = cube.rgba()
        # Pillow: a reserved block is opaque black
        self.assertEqual(rgba[(8 * 8 + 4 * 4) * 4:(8 * 8 + 4 * 4 + 1) * 4], bytes((0, 0, 0, 255)))

    def test_zero_and_any_tail_reserved_blocks_decode_to_transparent_black(self):
        for tail in (bytes(15), bytes(range(1, 16)), b"\xff" * 15, self.rng.randbytes(15)):
            block = b"\0" + tail
            with self.subTest(tail=tail.hex()):
                self.assertEqual(sifac_stage_cube.reserved_block_indices(block), [0])
                pillow = sifac_stage_cube.zero_reserved_blocks(bytes((0, 0, 0, 255)) * 16, block, 4)
                self.assertEqual(pillow, bytes(64))

    def test_zero_rule_changes_only_reserved_texels_cropped_to_the_level(self):
        # mip 0: 8x8 with block 1 (x 4..7, y 0..3) reserved; mip 1: 4x4 valid; mip 2: 2x2 reserved; mip 3: 1x1 reserved
        levels = [self.level_blocks(8, {1}), self.level_blocks(4), b"\0" + self.rng.randbytes(15), bytes(16)]
        data = cube_fixture(levels)
        pillow = sifac_stage_cube.decode_btx_cube(data)
        zero = sifac_stage_cube.decode_btx_cube(data, bc7_reserved="zero")
        self.assertEqual(zero.bc7_reserved, "zero")
        self.assertEqual(zero.rgba(), pillow.rgba(bc7_reserved="zero"))
        (side, a), (_, b) = pillow.rgba(), zero.rgba()
        self.assertEqual((side, len(a), len(b)), (8, (64 + 16 + 4 + 1) * 4 * 6, (64 + 16 + 4 + 1) * 4 * 6))
        expected = set()
        for face in range(6):
            base = face * (64 + 16 + 4 + 1)
            expected |= {base + y * 8 + x for y in range(4) for x in range(4, 8)}
            expected |= {base + 64 + 16 + index for index in range(4)}
            expected.add(base + 64 + 16 + 4)
        changed = {index for index in range(len(a) // 4) if a[index * 4:index * 4 + 4] != b[index * 4:index * 4 + 4]}
        self.assertEqual(changed, expected)
        self.assertTrue(all(b[index * 4:index * 4 + 4] == bytes(4) for index in expected))
        self.assertEqual(zero.reserved_blocks(), [{"face": face, "mip": mip, "side": size, "blocks": 1}
                                                  for face in range(6) for mip, size in ((0, 8), (2, 2), (3, 1))])
        # the BC7 payload itself is untouched
        self.assertEqual(zero.bc7(), pillow.bc7())
        self.assertEqual(zero.rgba(max_size=4)[1], b"".join(
            b[(face * 85 + 64) * 4:(face + 1) * 85 * 4] for face in range(6)))

    def test_valid_blocks_are_identical_to_pillow(self):
        for side in (8, 4, 2, 1):
            data = cube_fixture([self.level_blocks(side >> mip) for mip in range(side.bit_length())], side=side)
            cube = sifac_stage_cube.decode_btx_cube(data)
            self.assertEqual(cube.reserved_blocks(), [])
            self.assertEqual(cube.rgba(bc7_reserved="zero"), cube.rgba())

    def test_unknown_rules_are_refused(self):
        data = cube_fixture([self.level_blocks(8), self.level_blocks(4), bytes(16), bytes(16)])
        with self.assertRaisesRegex(ValueError, "reserved-mode decode rule"):
            sifac_stage_cube.decode_btx_cube(data, bc7_reserved="texture2ddecoder")
        with self.assertRaisesRegex(ValueError, "reserved-mode decode rule"):
            sifac_stage_cube.decode_btx_cube(data).rgba(bc7_reserved="")
        with self.assertRaisesRegex(ValueError, "reserved-mode decode rule"):
            sifac_stage_cube.StageCube("x", 8, memoryview(data), "one")


_PACS = os.environ.get("SIFAC_TEST_STAGE_PAC_DIR")
ST011_PAC = "8b105f8f7206e80c0ae8c38cb7bb1b81648e012c36113017eb05d08f58803f60"
ST011_CUBE = "5351d038"


@unittest.skipUnless(_PACS, "Set SIFAC_TEST_STAGE_PAC_DIR and SIFAC_TOOLS_DIR.")
class St011CubeTests(unittest.TestCase):
    """R18 compose F1 / D1c uv D: the st011 cube has exactly 12 reserved blocks, mips 9 (2x2) and 10 (1x1) of all faces."""

    @classmethod
    def setUpClass(cls):
        raw, _ = source._read_pac(Path(_PACS) / "st011.pac", ST011_PAC)
        native, *_ = source.decoder_modules()
        files = source._texture_files(source._arc(raw, native), native)
        cls.btx = files["cubemap"]
        cls.pillow = sifac_stage_cube.decode_btx_cube(cls.btx, expected_name="cubemap")
        cls.zero = sifac_stage_cube.decode_btx_cube(cls.btx, expected_name="cubemap", bc7_reserved="zero")

    def test_source(self):
        self.assertTrue(sha256(self.btx).hexdigest().startswith(ST011_CUBE))
        self.assertEqual((self.zero.size, self.zero.mip_count), (1024, 11))
        self.assertEqual(self.zero.reserved_blocks(), [{"face": face, "mip": mip, "side": 1024 >> mip, "blocks": 1}
                                                       for face in range(6) for mip in (9, 10)])

    def test_only_mips_9_and_10_alpha_changes(self):
        (_, a), (_, b) = self.pillow.rgba(), self.zero.rgba()
        self.assertEqual(len(a), len(b))
        levels = [1024 >> mip for mip in range(11)]
        stride = sum(side * side * 4 for side in levels)
        top = sum(side * side * 4 for side in levels[:9])
        changed_faces = 0
        for face in range(6):
            start = face * stride
            # top mip and mips 0-8 byte-identical
            self.assertEqual(a[start:start + top], b[start:start + top])
            low_a, low_b = a[start + top:start + stride], b[start + top:start + stride]
            self.assertEqual(len(low_a), (4 + 1) * 4)
            self.assertEqual(low_a, bytes((0, 0, 0, 255)) * 5)
            self.assertEqual(low_b, bytes(20))
            changed_faces += 1
        self.assertEqual(changed_faces, 6)
        # RGB of every texel is unchanged; only the 30 alpha bytes of the 12 face-mips differ
        self.assertEqual(sum(1 for x, y in zip(memoryview(a)[3::4], memoryview(b)[3::4]) if x != y), 30)
        self.assertEqual(bytes(memoryview(a)[0::4]), bytes(memoryview(b)[0::4]))
        self.assertEqual(bytes(memoryview(a)[1::4]), bytes(memoryview(b)[1::4]))
        self.assertEqual(bytes(memoryview(a)[2::4]), bytes(memoryview(b)[2::4]))

    def test_load_native_threads_the_rule(self):
        stage = source.load_native(Path(_PACS) / "st011.pac", expected_sha256=ST011_PAC, skinned_draws=True,
                                   bc7_reserved="zero")
        cube = stage["cubeTextures"]["cubemap"]
        self.assertEqual((cube.bc7_reserved, cube.rgba()), ("zero", self.zero.rgba()))


if __name__ == "__main__":
    unittest.main()
