"""CPU inference for the bundled Waifu2x UpConv7 2× RGB model."""

from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
import time

import numpy as np
from PIL import Image


WEIGHTS = files(__package__).joinpath("resources/waifu2x/scale2.0x_model.bin")
WEIGHTS_SHA256 = "27d880903ff81390a3b4a900b67af3381c465279e34297546c9a58781855f7ef"
CHANNELS = (3, 16, 32, 64, 128, 128, 256, 3)
PADDING = 7
TILE = 48


def available():
    return WEIGHTS.is_file()


@lru_cache(maxsize=1)
def _model():
    data = WEIGHTS.read_bytes()
    if sha256(data).hexdigest() != WEIGHTS_SHA256:
        raise ValueError("Local Waifu2x model files are invalid.")
    layers = []
    offset = 0
    for inputs, outputs in zip(CHANNELS, CHANNELS[1:]):
        kernel = 4 if outputs == 3 else 3
        count = inputs * outputs * kernel * kernel
        # This ncnn model stores a float16 tag, aligned weights and float32 bias.
        weights = np.frombuffer(data, "<f2", count=count, offset=offset + 4).astype(np.float32)
        offset += 4 + (count * 2 + 3) // 4 * 4
        bias = np.frombuffer(data, "<f4", count=outputs, offset=offset).astype(np.float32)
        offset += outputs * 4
        if kernel == 4:
            weights = weights.reshape(outputs, inputs, kernel, kernel).transpose(1, 2, 3, 0)
            weights = weights.reshape(inputs, kernel * kernel * outputs)
        else:
            weights = weights.reshape(outputs, -1).T
        layers.append((np.ascontiguousarray(weights), bias))
    return layers


def _run_tile(pixels, layers):
    values = pixels.astype(np.float32) / np.float32(255)
    for weights, bias in layers[:-1]:
        windows = np.lib.stride_tricks.sliding_window_view(values, (3, 3), axis=(0, 1))
        columns = np.ascontiguousarray(windows).reshape(-1, weights.shape[0])
        values = (columns @ weights).reshape(*windows.shape[:2], bias.size)
        values += bias
        np.multiply(values, np.float32(0.1), out=values, where=values < 0)
    weights, bias = layers[-1]
    height, width = values.shape[:2]
    patches = (values @ weights).reshape(height, width, 4, 4, 3)
    upscaled = np.empty((2 * height + 2, 2 * width + 2, 3), dtype=np.float32)
    upscaled[:] = bias
    for y in range(4):
        for x in range(4):
            upscaled[y:y + 2 * height:2, x:x + 2 * width:2] += patches[:, :, y, x, :]
    return np.clip(upscaled[3:-3, 3:-3] * 255 + 0.5, 0, 255).astype(np.uint8)


def upscale(image, *, timeout=120):
    layers = _model()
    width, height = image.size
    output = np.empty((height * 2, width * 2, 3), dtype=np.uint8)
    deadline = time.monotonic() + timeout
    with image.convert("RGB") as rgb:
        pixels = np.asarray(rgb)
        for top in range(0, height, TILE):
            bottom = min(top + TILE, height)
            rows = np.clip(np.arange(top - PADDING, bottom + PADDING), 0, height - 1)
            for left in range(0, width, TILE):
                if time.monotonic() >= deadline:
                    raise ValueError("Local Waifu2x could not upscale the selected texture area.")
                right = min(left + TILE, width)
                columns = np.clip(np.arange(left - PADDING, right + PADDING), 0, width - 1)
                tile = pixels[rows[:, None], columns]
                output[2 * top:2 * bottom, 2 * left:2 * right] = _run_tile(tile, layers)
    return Image.fromarray(output)
