"""Author a BC7 BTX cube and verify its face order and exact lower mips."""

from struct import pack_into
import unittest

from webtools.core import sifac_stage_cube


def solid_bc7(red, green, blue):
    # Mode 6, one subset, equal 7-bit endpoints with both P-bits set, zero indices.
    block, offset = 0x40, 7
    for channel in (red, green, blue, 255):
        for _ in range(2):
            block |= (channel >> 1) << offset
            offset += 7
    return (block | (3 << offset)).to_bytes(16, "little")


def fixture():
    header = bytearray(64)
    header[:4] = b"btx\0"
    pack_into("<HH", header, 8, 8, 8)
    header[16], header[18], header[23] = 13, 3, 1
    pack_into("<I8xI", header, 24, 64, 40)
    header[40:53] = b"fixture_cube\0"
    faces = [b"".join(solid_bc7(face * 32 + 1, color, 17) for color in (1, 33, 65, 97, 129, 161, 193))
             for face in range(6)]
    return bytes(header) + b"".join(faces), faces


class SifacStageCubeTests(unittest.TestCase):
    def test_preserves_face_major_chain_and_authored_blocks(self):
        data, faces = fixture()
        cube = sifac_stage_cube.decode_btx_cube(data, expected_name="Fixture_Cube")
        self.assertEqual((cube.name, cube.mip_count, cube.size), ("fixture_cube", 4, 8))
        self.assertEqual(cube.bc7(), (8, b"".join(faces)))
        self.assertEqual(cube.bc7(max_size=5), (4, b"".join(face[64:] for face in faces)))
        self.assertEqual(cube.bc7(max_size=1), (1, b"".join(face[-16:] for face in faces)))

    def test_rgba_preserves_rows_faces_and_subblock_mips(self):
        data, _ = fixture()
        cube = sifac_stage_cube.decode_btx_cube(data)
        size, rgba = cube.rgba()
        stride = (64 + 16 + 4 + 1) * 4
        self.assertEqual((size, len(rgba)), (8, stride * 6))
        for face in range(6):
            offset = stride * face
            def pixel(x, y):
                index = offset + (y * 8 + x) * 4
                return rgba[index:index + 4]
            for x, y, color in ((0, 0, 1), (7, 0, 33), (0, 7, 65), (7, 7, 97)):
                self.assertEqual(pixel(x, y), bytes((face * 32 + 1, color, 17, 255)))
            for position, count, color in ((64, 16, 129), (80, 4, 161), (84, 1, 193)):
                start = offset + position * 4
                self.assertEqual(rgba[start:start + count * 4], bytes((face * 32 + 1, color, 17, 255)) * count)
        self.assertEqual(cube.rgba(max_size=2), (2, b"".join(
            rgba[face * stride + 320:(face + 1) * stride] for face in range(6))))

    def test_rejects_unverified_layout_names_and_offsets(self):
        data, _ = fixture()
        with self.assertRaisesRegex(ValueError, "name does not match"):
            sifac_stage_cube.decode_btx_cube(data, expected_name="other_cube")
        cases = [(data[:-1], "payload length"), (data + b"\0", "payload length"), (data[:39], "truncated")]
        for offset, value, message in ((8, 7, "square BC7"), (16, 12, "square BC7"), (18, 2, "incomplete mip chain"),
                                       (23, 0, "square BC7"), (24, 63, "payload length"),
                                       (36, 8, "invalid offsets"), (40, ord("/"), "invalid name")):
            changed = bytearray(data)
            changed[offset] = value
            cases.append((bytes(changed), message))
        for changed, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                sifac_stage_cube.decode_btx_cube(changed)
        with self.assertRaisesRegex(ValueError, "preview size"):
            sifac_stage_cube.decode_btx_cube(data).rgba(max_size=0)


if __name__ == "__main__":
    unittest.main()
