import io
import random
import unittest

from PIL import Image

from app.image_optimizer import (
    IMAGE_LIMIT,
    optimize_image,
)


def encode(image, fmt="PNG", **kwargs):
    output = io.BytesIO()
    image.save(output, format=fmt, **kwargs)
    return output.getvalue()


class ImageOptimizerTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        rng = random.Random(42)

        cls.large = encode(
            Image.frombytes(
                "RGB",
                (2400, 1600),
                rng.randbytes(2400 * 1600 * 3),
            )
        )

    def test_small_png_unchanged(self):
        data = encode(Image.new("RGB", (320, 240), "blue"))
        self.assertEqual(optimize_image(data), data)

    def test_small_jpeg_unchanged(self):
        data = encode(
            Image.new("RGB", (320, 240), "blue"),
            "JPEG",
        )
        self.assertEqual(optimize_image(data), data)

    def test_large_png_downscaled(self):
        self.assertGreater(len(self.large), IMAGE_LIMIT)

        result = optimize_image(self.large)

        self.assertLessEqual(len(result), IMAGE_LIMIT)

        with Image.open(io.BytesIO(result)) as image:
            image.load()
            self.assertLess(image.width, 2400)
            self.assertAlmostEqual(
                image.width / image.height,
                2400 / 1600,
                places=2,
            )

    def test_lossless_compression_first(self):
        image = Image.new("RGB", (1600, 1200), "blue")
        data = encode(image, compress_level=0)

        self.assertGreater(len(data), IMAGE_LIMIT)

        result = optimize_image(data)

        with Image.open(io.BytesIO(result)) as decoded:
            self.assertEqual(decoded.size, image.size)
            self.assertEqual(decoded.tobytes(), image.tobytes())

        self.assertLessEqual(len(result), IMAGE_LIMIT)

    def test_transparency_preserved(self):
        image = Image.new("RGBA", (1600, 1200), (255, 0, 0, 64))
        data = encode(image, compress_level=0)

        result = optimize_image(data)

        with Image.open(io.BytesIO(result)) as decoded:
            self.assertEqual(decoded.mode, "RGBA")
            self.assertEqual(decoded.getpixel((0, 0))[3], 64)

    def test_invalid_image_rejected(self):
        with self.assertRaises((OSError, ValueError)):
            optimize_image(b"invalid image")

    def test_invalid_budget_rejected(self):
        with self.assertRaises(ValueError):
            optimize_image(self.large, limit=0)

    def test_tiff_conversion(self):
        image = Image.new("RGB", (320, 240), "green")
        data = encode(image, "TIFF")

        result = optimize_image(data)

        with Image.open(io.BytesIO(result)) as decoded:
            self.assertEqual(decoded.format, "PNG")
            self.assertEqual(decoded.size, image.size)
            self.assertEqual(decoded.tobytes(), image.tobytes())

    def test_optimization_is_idempotent(self):
        result = optimize_image(self.large)
        self.assertEqual(optimize_image(result), result)


if __name__ == "__main__":
    unittest.main()
