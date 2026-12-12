"""Local upscaling for one unpremultiplied RGBA texture layer."""
from threading import Lock

import numpy as np
from PIL import Image

from .viewer_uv_move import _waifu, waifu_available, waifu_luma_detail


MAX_EDGE = 4096
MAX_SOURCE_EDGE = 8192
MAX_BYTES = MAX_EDGE * MAX_EDGE * 4
RESIZE_SLOT = Lock()
ENLARGEMENT_REQUIRED = "Waifu2x needs a larger texture without shrinking either side."


def validate_sizes(source, target):
    if (any(not 1 <= length <= MAX_SOURCE_EDGE for length in source)
            or source[0] * source[1] * 4 > MAX_BYTES
            or any(not 1 <= length <= MAX_EDGE or length & (length - 1) for length in target)):
        raise ValueError("Choose power-of-two texture dimensions up to 4096 pixels per side.")
    if source == target or any(after < before for before, after in zip(source, target)):
        raise ValueError(ENLARGEMENT_REQUIRED)


def _sample_axis(old, new):
    positions = (np.arange(new) + .5) * old / new
    low = np.floor(positions - .5).astype(np.intp)
    return (np.clip(low, 0, old - 1), np.clip(low + 1, 0, old - 1),
            positions.astype(np.intp))


def upscale_rgba(raw, source, target):
    """Apply only local Waifu2x luminance detail. Alpha uses original samples."""
    validate_sizes(source, target)
    if len(raw) != source[0] * source[1] * 4:
        raise ValueError("The texture upload was interrupted.")
    width, height = target
    pixels = np.frombuffer(raw, dtype=np.uint8).reshape(source[1], source[0], 4)
    if not pixels[:, :, 3].any():
        # Transparent layers still carry hidden RGB. They do not need inference.
        x = _sample_axis(source[0], width)[2]
        y = _sample_axis(source[1], height)[2]
        return memoryview(pixels[y[:, None], x]).cast("B")

    guide_size = tuple(min(before, (after + 1) // 2) for before, after in zip(source, target))
    with Image.frombytes("RGBA", source, raw) as image, image.convert("RGB") as rgb:
        with rgb.resize(guide_size, Image.Resampling.BOX) as guide, _waifu(guide, timeout=600) as generated:
            detail = waifu_luma_detail(generated)
        detail += 128
        with Image.fromarray(detail.astype(np.uint8)) as residual, residual.resize(target, Image.Resampling.BILINEAR) as scaled:
            strength = np.asarray(scaled)
        del detail
        with rgb.resize(target, Image.Resampling.BILINEAR) as resized:
            base = np.asarray(resized)
    x0, x1, nearest_x = _sample_axis(source[0], width)
    y0, y1, nearest_y = _sample_axis(source[1], height)
    output = np.empty((height, width, 4), dtype=np.uint8)
    for start in range(0, height, 32):
        band = slice(start, start + 32)
        original = pixels[nearest_y[band, None], nearest_x]
        rgb = base[band].astype(np.int16)
        neighbors = [pixels[y[band, None], x] for y in (y0, y1) for x in (x0, x1)]
        low = np.minimum.reduce(neighbors)
        high = np.maximum.reduce(neighbors)
        lower = np.minimum(0, low[:, :, :3].astype(np.int16) - rgb).max(axis=-1)
        upper = np.maximum(0, high[:, :, :3].astype(np.int16) - rgb).min(axis=-1)
        delta = np.clip(strength[band].astype(np.int16) - 128, lower, upper)
        # Do not mix hidden texture colors into any visible edge pixel.
        fully_visible = low[:, :, 3] > 0
        output[band, :, :3] = np.where(fully_visible[:, :, None], rgb + delta[:, :, None], original[:, :, :3])
        output[band, :, 3] = original[:, :, 3]
    return memoryview(output).cast("B")
