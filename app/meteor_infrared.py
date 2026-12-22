"""Contrast-enhanced uncalibrated Meteor MSU-MR channel 4."""

import numpy as np
from PIL import Image

from app.meteor_quality import assess_channel


def enhance_infrared(image):
    if (
        image.mode != "L"
        or image.width != 1568
        or image.height < 8
        or image.height % 8
        or image.width * image.height > 32_000_000
    ):
        raise ValueError("Invalid Meteor infrared geometry")

    quality = assess_channel(image)

    if quality["status"] != "candidate":
        raise ValueError("Insufficient infrared image quality")

    native = np.asarray(image)
    h, w = native.shape

    tiles = native.reshape(h // 8, 8, 14, 112)
    received = tiles.any(axis=(1, 3))

    mask = np.repeat(
        np.repeat(received, 8, axis=0),
        112,
        axis=1,
    )

    pixels = native[mask]

    if pixels.size < 100:
        raise ValueError("Insufficient infrared pixels")

    pmin, pmax = np.percentile(pixels, [0.5, 99.5])

    if pmax <= pmin:
        raise ValueError("Insufficient infrared contrast")

    normalized = np.clip(
        (native.astype(np.float32) - pmin)
        / (pmax - pmin),
        0,
        1,
    )

    enhanced = 1 + 254 * ((1 - normalized) ** 1.2)

    result = np.zeros(native.shape, dtype=np.uint8)
    result[mask] = np.rint(enhanced[mask]).astype(np.uint8)

    stats = {
        "algorithm": "meteor_infrared_v1",
        "channel": 4,
        "wavelength_um": 3.9,
        "calibrated": False,
        "mask_method": "nonzero_native_tile",
        "geometric_correction": False,
        "percentile_low": 0.5,
        "percentile_high": 99.5,
        "gamma": 1.2,
        "contrast_min": float(pmin),
        "contrast_max": float(pmax),
        "total_tiles": int(received.size),
        "filled_tiles": int(received.sum()),
        "coverage": float(received.mean()),
        "channel_quality": quality,
    }

    return Image.fromarray(result), stats
