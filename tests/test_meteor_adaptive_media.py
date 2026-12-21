import base64
import hashlib
import io
import random
import tempfile
import unittest

from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.meteor_media import (
    APPROVED_PRODUCTS,
    METEOR_IMAGE_LIMIT,
    collect_meteor,
    verified_composite,
)


class MeteorAdaptiveMediaTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.name = (
            "msu_mr_rgb_AVHRR_3a21_False_Color_corrected.png"
        )

        rng = random.Random(42)

        image = Image.frombytes(
            "RGB",
            (2800, 1800),
            rng.randbytes(2800 * 1800 * 3),
        )

        output = io.BytesIO()
        image.save(output, format="PNG")
        cls.large = output.getvalue()

        output = io.BytesIO()
        image.resize((2800, 128)).save(output, format="PNG")
        cls.small = output.getvalue()

        assert len(cls.large) > METEOR_IMAGE_LIMIT
        assert len(cls.small) < METEOR_IMAGE_LIMIT

    def collect_image(self, source):

        def generate(directory, output):
            (output / self.name).write_bytes(source)
            return [self.name], {}

        with tempfile.TemporaryDirectory() as temp:
            with patch(
                "app.meteor_products.generate",
                side_effect=generate,
            ):
                products = collect_meteor(
                    Path(temp),
                    "2026-12-21T15:30:21+00:00",
                    vcid5_blocks=1294,
                )

        self.assertEqual(len(products), 1)

        product = products[0]
        meta = product["metadata"]

        data = base64.b64decode(
            meta["satellite_media"],
            validate=True,
        )

        self.assertEqual(
            product["message_content"],
            f"Image {hashlib.sha256(data).hexdigest()}",
        )

        self.assertTrue(verified_composite(data, meta))

        return data, meta

    def test_large_meteor_image_optimized(self):
        data, meta = self.collect_image(self.large)

        self.assertLessEqual(len(data), METEOR_IMAGE_LIMIT)

        info = meta["image_optimization"]

        self.assertEqual(info["original_width"], 2800)
        self.assertEqual(info["original_height"], 1800)
        self.assertEqual(
            info["original_size_bytes"],
            len(self.large),
        )

        with Image.open(io.BytesIO(data)) as image:
            image.load()

            self.assertEqual(image.mode, "RGB")
            self.assertEqual(
                image.size,
                (info["width"], info["height"]),
            )

            self.assertAlmostEqual(
                image.width / image.height,
                2800 / 1800,
                places=2,
            )

            print(
                f"\nMETEOR: {len(self.large)/1024**2:.2f} MiB"
                f" -> {len(data)/1024**2:.2f} MiB"
                f" | 2800x1800 -> "
                f"{image.width}x{image.height}"
            )

    def test_composite_hash_integrity(self):
        data, meta = self.collect_image(self.large)
        info = meta["image_optimization"]

        self.assertEqual(
            info["original_sha256"],
            hashlib.sha256(self.large).hexdigest(),
        )
        self.assertEqual(
            info["optimized_sha256"],
            hashlib.sha256(data).hexdigest(),
        )

        for key in ("original_sha256", "optimized_sha256"):
            wrong = deepcopy(meta)
            wrong["image_optimization"][key] = "invalid"
            self.assertFalse(verified_composite(data, wrong))

            wrong = deepcopy(meta)
            wrong["image_optimization"].pop(key)
            self.assertFalse(verified_composite(data, wrong))

        wrong = deepcopy(meta)
        wrong["image_optimization"]["optimized_sha256"] = "0" * 64
        self.assertFalse(verified_composite(data, wrong))

    def test_large_native_meteor_integrity(self):
        from app.meteor_media import optimize_native_image
        from app.live_media import verified_native_product

        rng = random.Random(43)
        image = Image.frombytes(
            "L", (1568, 8192),
            rng.randbytes(1568 * 8192),
        )

        output = io.BytesIO()
        image.save(output, format="PNG")
        original = output.getvalue()

        self.assertGreater(len(original), METEOR_IMAGE_LIMIT)

        data, info = optimize_native_image(original)

        self.assertLessEqual(len(data), METEOR_IMAGE_LIMIT)
        self.assertIsNotNone(info)

        self.assertEqual(
            info["original_sha256"],
            hashlib.sha256(original).hexdigest(),
        )
        self.assertEqual(
            info["optimized_sha256"],
            hashlib.sha256(data).hexdigest(),
        )

        meta = {
            "vcid5_blocks": 1294,
            "image_product": {
                "kind": "msu_mr",
                "channel": 1,
            },
            "image_optimization": info,
        }

        self.assertTrue(verified_native_product(data, meta))

        for key, value in (
            ("original_sha256", "invalid"),
            ("optimized_sha256", "0" * 64),
            ("original_width", 999),
            ("width", 1),
            ("height", 1),
        ):
            with self.subTest(key=key):
                wrong = deepcopy(meta)
                wrong["image_optimization"][key] = value
                self.assertFalse(
                    verified_native_product(data, wrong)
                )

        wrong = deepcopy(meta)
        wrong.pop("image_optimization")
        self.assertFalse(verified_native_product(data, wrong))

        print(
            f"Native METEOR: {len(original)/1024**2:.2f} MiB"
            f" -> {len(data)/1024**2:.2f} MiB"
        )

    def test_small_meteor_image_byte_identical(self):
        data, meta = self.collect_image(self.small)

        self.assertEqual(data, self.small)
        self.assertNotIn("image_optimization", meta)

    def test_invalid_optimization_metadata_rejected(self):
        data, meta = self.collect_image(self.large)

        for key, value in (
            ("original_width", 999),
            ("original_height", 0),
            ("width", 1),
            ("height", 1),
            ("original_size_bytes", 1024),
            ("algorithm", "unknown"),
        ):
            with self.subTest(key=key):
                wrong = deepcopy(meta)
                wrong["image_optimization"][key] = value

                self.assertFalse(
                    verified_composite(data, wrong)
                )

        wrong = deepcopy(meta)
        wrong.pop("image_optimization")

        self.assertFalse(
            verified_composite(data, wrong)
        )


if __name__ == "__main__":
    unittest.main()
