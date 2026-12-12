"""Read BC7 cube textures in the verified SIFAC BTX face and mip layout.

``bc7_reserved`` (R18 adapter A12b, R18 compose finding F1; default ``"pillow"`` = the previous behaviour) selects
how a BC7 block whose first byte is 0 decodes. Such a block has no mode bit in its first byte, which is the
reserved BC7 mode; the hardware / D3D rule decodes every texel of it to RGBA (0, 0, 0, 0) (R18 D1c uv trace,
section D). Pillow's decoder gives (0, 0, 0, 255) instead. ``"zero"`` writes (0, 0, 0, 0) for the texels of every
such block, cropped to the level size, after the Pillow decode of each level; every other texel is Pillow's.
"""

from dataclasses import dataclass
from struct import Struct

from PIL import Image


_HEADER = Struct("<4s4xHH4xBxB4xBI8xI")
_BC7 = 0x0D
_MAX_SIDE = 1024
_MAX_NAME_BYTES = 160
BC7_RESERVED_RULES = ("pillow", "zero")
BC7_RESERVED_RULE = ("BC7 reserved mode: a 16-byte block whose byte 0 is 0x00 has no mode bit and decodes to RGBA "
                     "(0, 0, 0, 0) for each of its texels (hardware / D3D rule; R18 D1c uv D, compose finding F1)")


def _block_bytes(side):
    return ((side + 3) // 4) ** 2 * 16


def _require_rule(rule):
    if rule not in BC7_RESERVED_RULES:
        raise ValueError("Choose a supported BC7 reserved-mode decode rule.")


def reserved_block_indices(blocks):
    """The indices of the BC7 blocks (16 bytes each, row-major) whose first byte is 0 (the reserved mode)."""
    return [index for index in range(len(blocks) // 16) if blocks[index * 16] == 0]


def zero_reserved_blocks(rgba, blocks, side):
    """Return ``rgba`` (side x side RGBA8 decoded from ``blocks``) with every reserved-mode block's texels zeroed."""
    reserved = reserved_block_indices(blocks)
    if not reserved:
        return rgba
    data = bytearray(rgba)
    across = (side + 3) // 4
    for index in reserved:
        x0, y0 = index % across * 4, index // across * 4
        width = min(4, side - x0)
        for y in range(y0, min(y0 + 4, side)):
            start = (y * side + x0) * 4
            data[start:start + width * 4] = bytes(width * 4)
    return bytes(data)


@dataclass(frozen=True)
class StageCube:
    """A complete authored chain, face-major +X, -X, +Y, -Y, +Z, -Z.

    Rows are kept in storage order for a WebGL cube upload with flipY disabled.
    This describes texture coordinates; the material supplies the sampling basis.
    """

    name: str
    size: int
    payload: memoryview
    bc7_reserved: str = "pillow"

    def __post_init__(self):
        _require_rule(self.bc7_reserved)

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

    def reserved_blocks(self):
        """Every face mip holding reserved-mode BC7 blocks: [{"face", "mip", "side", "blocks"}] in storage order."""
        levels, faces = self._selected_faces(None)
        rows = []
        for face_index, face in enumerate(faces):
            offset = 0
            for mip, (side, length) in enumerate(levels):
                found = reserved_block_indices(face[offset:offset + length])
                if found:
                    rows.append({"face": face_index, "mip": mip, "side": side, "blocks": len(found)})
                offset += length
        return rows

    def rgba(self, *, max_size=None, bc7_reserved=None):
        """Return (base side, RGBA8 bytes) with authored mips and no color conversion.

        ``bc7_reserved`` (default: the cube's own rule, ``"pillow"`` unless chosen at decode) is the reserved-mode
        block rule of the module notes.
        """
        rule = self.bc7_reserved if bc7_reserved is None else bc7_reserved
        _require_rule(rule)
        levels, faces = self._selected_faces(max_size)
        data = bytearray()
        for face in faces:
            offset = 0
            for side, length in levels:
                blocks = face[offset:offset + length]
                # This is the decoder Pillow uses for DXGI_FORMAT_BC7_UNORM DDS.
                with Image.frombytes("RGBA", (side, side), blocks, "bcn", (7, "BC7")) as image:
                    level = image.tobytes()
                if rule == "zero":
                    level = zero_reserved_blocks(level, blocks, side)
                data.extend(level)
                offset += length
        return levels[0][0], bytes(data)


def decode_btx_cube(raw, *, expected_name=None, bc7_reserved="pillow"):
    """Validate an archive member, including its optional external name binding.

    ``bc7_reserved`` (default ``"pillow"`` = the previous behaviour) is the cube's reserved-mode block rule for
    ``rgba()`` (module notes).
    """
    _require_rule(bc7_reserved)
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
    if bc7_reserved != "pillow":
        return StageCube(name, width, memoryview(raw)[data_offset:], bc7_reserved)
    return StageCube(name, width, memoryview(raw)[data_offset:])
