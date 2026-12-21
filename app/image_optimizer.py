"""Adaptive image encoding without modifying source files."""

import io
import math

from PIL import Image, ImageOps

IMAGE_LIMIT = 4 * 1024**2
MAX_PIXELS = 32_000_000


def optimize_image(data, limit=IMAGE_LIMIT):
    """Return a valid image within the requested byte budget."""

    if type(limit) is not int or limit < 1024:
        raise ValueError("Invalid image budget")

    with Image.open(io.BytesIO(data)) as source:
        if source.width * source.height > MAX_PIXELS:
            raise ValueError("Image exceeds safe pixel count")

        if getattr(source, "n_frames", 1) != 1:
            raise ValueError("Animated image is not supported")

        source.verify()

    with Image.open(io.BytesIO(data)) as source:
        source.load()

        if source.format in ("PNG", "JPEG") and len(data) <= limit:
            return data

        image = ImageOps.exif_transpose(source)

        transparent = (
            "A" in image.getbands()
            or "transparency" in image.info
        )

        if transparent:
            image = image.convert("RGBA")
        elif image.mode not in ("L", "RGB", "I;16"):
            image = image.convert("RGB")

        original = image.copy()

    width, height = original.size

    while True:
        output = io.BytesIO()

        image.save(
            output,
            format="PNG",
            optimize=True,
            compress_level=9,
        )

        encoded = output.getvalue()

        if len(encoded) <= limit:
            return encoded

        if width == 1 and height == 1:
            raise ValueError("Unable to satisfy image budget")

        scale = min(
            0.90,
            math.sqrt(limit / len(encoded)) * 0.95,
        )

        new_width = max(1, int(width * scale))
        new_height = max(1, int(height * scale))

        if (new_width, new_height) == (width, height):
            new_width = max(1, width - 1)
            new_height = max(1, height - 1)

        width, height = new_width, new_height

        image = original.resize(
            (width, height),
            Image.Resampling.LANCZOS,
        )
