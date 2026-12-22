"""Regression tests for approved METEOR media collection."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.meteor_media import (
    APPROVED_PRODUCTS,
    METEOR_IMAGE_LIMIT,
    collect_meteor,
    product_metadata,
    verified_composite,
)


class MeteorMediaTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.start = "2026-12-21T15:30:21+00:00"

    def image(self, name, black=False):
        spec = APPROVED_PRODUCTS[name]

        image = Image.new(
            spec["mode"],
            (spec["width"], 16),
        )

        if not black:
            for x in range(image.width):
                value = 32 + x % 192

                color = (
                    value if spec["mode"] == "L"
                    else (value, value, value)
                )

                for y in range(image.height):
                    image.putpixel((x, y), color)

        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()

    def metadata(self, name):
        return {
            "vcid5_blocks": 100,
            "image_product": product_metadata(name),
        }

    def test_all_approved_products(self):
        for name in APPROVED_PRODUCTS:
            with self.subTest(name=name):
                self.assertTrue(
                    verified_composite(
                        self.image(name),
                        self.metadata(name),
                    )
                )

    def test_black_products_rejected(self):
        for name in APPROVED_PRODUCTS:
            with self.subTest(name=name):
                self.assertFalse(
                    verified_composite(
                        self.image(name, black=True),
                        self.metadata(name),
                    )
                )

    def test_missing_cadu_evidence(self):
        name = next(iter(APPROVED_PRODUCTS))

        self.assertFalse(
            verified_composite(
                self.image(name),
                dict(self.metadata(name), vcid5_blocks=0),
            )
        )

    def test_unapproved_products(self):
        for name in (
            "MSU-MR-1.png",
            "projected.png",
            "map.png",
            "msu_mr_rgb_AVHRR_221_False_Color.png",
        ):
            self.assertIsNone(product_metadata(name))

    def test_oversized_product(self):
        name = next(iter(APPROVED_PRODUCTS))

        self.assertFalse(
            verified_composite(
                b"x" * (METEOR_IMAGE_LIMIT + 1),
                self.metadata(name),
            )
        )

    def test_invalid_png(self):
        name = next(iter(APPROVED_PRODUCTS))

        self.assertFalse(
            verified_composite(
                b"invalid image content",
                self.metadata(name),
            )
        )

    def test_legacy_fallback_preserved(self):
        legacy = [{"metadata": {"legacy": True}}]

        with patch(
            "app.meteor_products.generate",
            return_value=([], {}),
        ), patch(
            "app.live_media.collect",
            return_value=legacy,
        ) as fallback:

            result = collect_meteor(
                self.root,
                self.start,
                vcid5_blocks=100,
            )

            self.assertEqual(result, legacy)

            fallback.assert_called_once_with(
                self.root,
                self.start,
                weather=True,
            )

    def test_generation_failure_preserves_fallback(self):
        legacy = [{"metadata": {"legacy": True}}]

        with patch(
            "app.meteor_products.generate",
            side_effect=ValueError("test failure"),
        ), patch(
            "app.live_media.collect",
            return_value=legacy,
        ):
            self.assertEqual(
                collect_meteor(
                    self.root,
                    self.start,
                    vcid5_blocks=100,
                ),
                legacy,
            )

    def test_collection_without_cadu(self):
        with patch("app.meteor_products.generate") as generate:
            self.assertEqual(
                collect_meteor(
                    self.root,
                    self.start,
                    vcid5_blocks=0,
                ),
                [],
            )

            generate.assert_not_called()

    def test_only_approved_images_collected(self):
        def generate(directory, output):
            names = list(APPROVED_PRODUCTS)

            for name in names:
                (output / name).write_bytes(
                    self.image(name)
                )

            (output / "projected.png").write_bytes(
                self.image(names[0])
            )

            return names + ["projected.png"], {
                "rotation_degrees": 180,
            }

        with patch(
            "app.meteor_products.generate",
            side_effect=generate,
        ), patch("app.live_media.collect") as fallback:

            products = collect_meteor(
                self.root,
                self.start,
                vcid5_blocks=100,
            )

            self.assertEqual(len(products), len(APPROVED_PRODUCTS))
            fallback.assert_not_called()

            self.assertEqual(
                [
                    p["metadata"]["image_product"]
                    for p in products
                ],
                [
                    product_metadata(name)
                    for name in APPROVED_PRODUCTS
                ],
            )


if __name__ == "__main__":
    unittest.main()
