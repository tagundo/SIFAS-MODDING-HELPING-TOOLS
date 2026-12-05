"""Read BC7 cube textures in the verified SIFAC BTX face and mip layout."""

from dataclasses import dataclass
from struct import Struct

from PIL import Image


_HEADER = Struct("<4s4xHH4xBxB4xBI8xI")
_BC7 = 0x0D
_MAX_SIDE = 1024
_MAX_NAME_BYTES = 160


def _block_bytes(side):
    return ((side + 3) // 4) ** 2 * 16


@dataclass(frozen=True)
class StageCube:
    """A complete authored chain, face-major +X, -X, +Y, -Y, +Z, -Z.

    Rows are kept in storage order for a WebGL cube upload with flipY disabled.
    This describes texture coordinates; the material supplies the sampling basis.
    """

    name: str
    size: int
    payload: memoryview

    @property
    def mip_count(self):
        return self.size.bit_length()

    def _selected_faces(self, max_size):
        if max_size is not None and (type(max_size) is not int or max_size < 1):
            raise ValueError("Choose a valid SIFAC cube preview size.")
        levels = tuple((self.size >> mip, _block_bytes(self.size >> mip)) for mip in range(self.mip_count))
        skip = next(index for index, (side, _) in enumerate(levels) if max_size is None or side <= max_size)
        stride = sum(length for _, length in levels)
        start = sum(length for _, length in levels[:skip])
        return levels[skip:], tuple(self.payload[face * stride + start:(face + 1) * stride] for face in range(6))

    def bc7(self, *, max_size=None):
        """Return (base side, BC7 bytes), optionally dropping high-resolution mips."""
        levels, faces = self._selected_faces(max_size)
        return levels[0][0], b"".join(faces)

    def rgba(self, *, max_size=None):
        """Return (base side, RGBA8 bytes) with authored mips and no color conversion."""
        levels, faces = self._selected_faces(max_size)
        data = bytearray()
        for face in faces:
            offset = 0
            for side, length in levels:
                # This is the decoder Pillow uses for DXGI_FORMAT_BC7_UNORM DDS.
                with Image.frombytes("RGBA", (side, side), face[offset:offset + length], "bcn", (7, "BC7")) as image:
                    data.extend(image.tobytes())
                offset += length
        return levels[0][0], bytes(data)


def decode_btx_cube(raw, *, expected_name=None):
    """Validate an archive member, including its optional external name binding."""
    if not isinstance(raw, bytes) or len(raw) < _HEADER.size:
        raise ValueError("A SIFAC cube texture header is truncated.")
    magic, width, height, format_id, extra_mips, cube, data_offset, name_offset = _HEADER.unpack_from(raw)
    if (magic != b"btx\0" or format_id != _BC7 or cube != 1 or width != height
            or not 1 <= width <= _MAX_SIDE or width & (width - 1)):
        raise ValueError("Choose a square BC7 SIFAC cube texture.")
    if extra_mips != width.bit_length() - 1:
        raise ValueError("The SIFAC cube texture has an incomplete mip chain.")
    stride = sum(_block_bytes(width >> mip) for mip in range(extra_mips + 1))
    if not _HEADER.size <= name_offset < data_offset or data_offset + 6 * stride != len(raw):
        raise ValueError("The SIFAC cube texture has invalid offsets or payload length.")
    terminator = raw.find(b"\0", name_offset, min(data_offset, name_offset + _MAX_NAME_BYTES + 1))
    if terminator <= name_offset:
        raise ValueError("The SIFAC cube texture has an invalid name.")
    try:
        name = raw[name_offset:terminator].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("The SIFAC cube texture has an invalid name.") from error
    if not name.isprintable() or name in {".", ".."} or "/" in name or "\\" in name:
        raise ValueError("The SIFAC cube texture has an invalid name.")
    if expected_name is not None and (not isinstance(expected_name, str) or expected_name.casefold() != name.casefold()):
        raise ValueError("The SIFAC cube texture name does not match its material binding.")
    return StageCube(name, width, memoryview(raw)[data_offset:])
