import tempfile
import unittest
from pathlib import Path

import cbor2
from PIL import Image, ImageChops

from app.meteor_products import (
    merge_channels,
    generate,
    RGB_PRODUCTS,
    MERGED_PRODUCT,
    SCAN_INTERVAL,
)


class MeteorProductsTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)
        self.src = self.root / "source"
        self.src.mkdir()
        self.dst = self.root / "output"

        self.metadata = {
            "instrument": "msu_mr",
            "images": [],
        }

        self.t0 = 1797867021.149061

    def channel(self, ch, slots, tiles):
        name = f"MSU-MR-{ch}.png"

        image = Image.new("L", (1568, len(slots)*8))

        for row, column, value in tiles:
            x = column * 112
            y = row * 8

            image.paste(
                value,
                (x, y, x+112, y+8),
            )

        image.save(self.src / name)

        self.metadata["images"].append({
            "name": str(ch),
            "file": name,
            "timestamps": [
                -1.0 if slot is None
                else self.t0 + slot*SCAN_INTERVAL
                for slot in slots
            ],
        })

        self.write_metadata()

    def write_metadata(self):
        (self.src / "product.cbor").write_bytes(
            cbor2.dumps(self.metadata)
        )

    def fixture(self):
        self.channel(1, [1, 2], [
            (0, 0, 80),
            (1, 1, 90),
        ])

        self.channel(2, [0, 1, 2], [
            (0, 0, 120),
            (1, 0, 200),
            (1, 1, 130),
        ])

        self.channel(3, [1, 2, 3], [
            (0, 1, 220),
            (2, 2, 160),
        ])

    def rgb(self, name, black=False):
        image = Image.new("RGB", (2800, 16))

        if not black:
            image.paste(
                (100, 160, 220),
                (0, 0, 1400, 8),
            )

            image.paste(
                (180, 90, 40),
                (1400, 8, 2800, 16),
            )

        image.save(self.src / name)

    def test_timestamp_alignment(self):
        self.fixture()

        image, stats = merge_channels(self.src)

        self.assertEqual(image.size, (1568, 32))
        self.assertEqual(stats["valid_timestamps"], 4)
        self.assertEqual(image.getpixel((0, 0)), 120)
        self.assertEqual(image.getpixel((0, 8)), 80)
        self.assertEqual(image.getpixel((112, 8)), 130)
        self.assertEqual(image.getpixel((112, 16)), 90)
        self.assertEqual(image.getpixel((224, 24)), 160)

    def test_reference_priority(self):
        self.fixture()

        image, stats = merge_channels(self.src)

        self.assertEqual(image.getpixel((0, 8)), 80)
        self.assertEqual(image.getpixel((112, 8)), 130)

        self.assertEqual(
            stats["channel_tiles"],
            {1: 2, 2: 2, 3: 1},
        )

    def test_missing_scan_preserved(self):
        self.channel(1, [0, None, 2], [
            (0, 0, 100),
            (2, 0, 150),
        ])

        image, stats = merge_channels(self.src)

        self.assertEqual(image.height, 24)
        self.assertIsNone(
            image.crop((0, 8, 1568, 16)).getbbox()
        )
        self.assertEqual(stats["filled_tiles"], 2)

    def test_duplicate_timestamp_rejected(self):
        self.channel(1, [0, 0], [(0, 0, 100)])

        with self.assertRaises(ValueError):
            merge_channels(self.src)

    def test_incompatible_timing_rejected(self):
        self.channel(1, [0, 1], [(0, 0, 100)])

        self.metadata["images"][0]["timestamps"][1] += 0.3
        self.write_metadata()

        with self.assertRaises(ValueError):
            merge_channels(self.src)

    def test_empty_composite_rejected(self):
        self.channel(1, [0], [])

        with self.assertRaises(ValueError):
            merge_channels(self.src)

    def test_invalid_instrument_rejected(self):
        self.fixture()

        self.metadata["instrument"] = "unknown"
        self.write_metadata()

        with self.assertRaises(ValueError):
            merge_channels(self.src)

    def test_only_approved_products(self):
        self.fixture()

        for name in RGB_PRODUCTS:
            self.rgb(name)

            self.rgb(
                name.replace("_corrected", "")
            )

        self.rgb("msu_mr_rgb_MSA.png", black=True)
        self.rgb("invalid_projected.png")

        products, _ = generate(self.src, self.dst)

        expected = {
            MERGED_PRODUCT,
            *(
                name for name in RGB_PRODUCTS
                if name != "msu_mr_rgb_MCIR_corrected.png"
            ),
        }

        self.assertEqual(set(products), expected)

        self.assertEqual(
            {p.name for p in self.dst.glob("*.png")},
            expected,
        )

    def test_black_rgb_rejected(self):
        self.fixture()

        self.rgb(RGB_PRODUCTS[0], black=True)
        self.rgb(RGB_PRODUCTS[1])

        products, _ = generate(self.src, self.dst)

        self.assertNotIn(RGB_PRODUCTS[0], products)
        self.assertIn(RGB_PRODUCTS[1], products)

    def test_mcir_valid_channel4(self):
        import numpy as np

        self.fixture()
        self.channel(4, [0, 1, 2], [])
        a = np.tile(
            np.linspace(40, 210, 1568).astype("uint8"),
            (24, 1),
        )
        Image.fromarray(a).save(self.src / "MSU-MR-4.png")

        name = "msu_mr_rgb_MCIR_corrected.png"
        self.rgb(name)

        products, stats = generate(self.src, self.dst)

        self.assertEqual(
            stats["channel_quality"]["4"]["status"],
            "candidate",
        )
        self.assertIn(name, products)
        self.assertTrue((self.dst / name).is_file())

    def test_mcir_missing_channel4(self):
        self.fixture()

        name = "msu_mr_rgb_MCIR_corrected.png"
        self.rgb(name)

        products, _ = generate(self.src, self.dst)

        self.assertNotIn(name, products)
        self.assertFalse((self.dst / name).exists())

    def test_mcir_noise_channel4(self):
        import numpy as np

        self.fixture()
        self.channel(4, [0, 1, 2], [])

        rng = np.random.default_rng(42)
        a = rng.integers(
            4, 12, size=(24, 1568), dtype=np.uint8
        )
        Image.fromarray(a).save(self.src / "MSU-MR-4.png")

        name = "msu_mr_rgb_MCIR_corrected.png"
        self.rgb(name)

        products, stats = generate(self.src, self.dst)

        self.assertEqual(
            stats["channel_quality"]["4"]["status"],
            "noise",
        )
        self.assertNotIn(name, products)
        self.assertFalse((self.dst / name).exists())

    def test_mcir_empty_channel4(self):
        self.fixture()
        self.channel(4, [0, 1, 2], [])

        name = "msu_mr_rgb_MCIR_corrected.png"
        self.rgb(name)

        products, stats = generate(self.src, self.dst)

        self.assertEqual(
            stats["channel_quality"]["4"]["status"],
            "unknown",
        )
        self.assertNotIn(name, products)

    def test_lossless_rotation(self):
        self.fixture()

        for name in RGB_PRODUCTS:
            self.rgb(name)

        normal = self.root / "normal"
        rotated = self.root / "rotated"

        products, _ = generate(
            self.src, normal, rotate_180=False
        )

        generate(
            self.src, rotated, rotate_180=True
        )

        for name in products:
            with Image.open(normal / name) as original:
                with Image.open(rotated / name) as result:
                    restored = result.transpose(
                        Image.Transpose.ROTATE_180
                    )

                    self.assertIsNone(
                        ImageChops.difference(
                            original, restored
                        ).getbbox()
                    )

    def test_orbit_fallback_rotates_every_product_when_embedded_orbit_missing(self):
        self.fixture()
        for name in RGB_PRODUCTS:
            self.rgb(name)
        normal = self.root / "normal"
        fallback = self.root / "fallback"
        names, _ = generate(self.src, normal, rotate_180=False)
        rotated, stats = generate(
            self.src, fallback, fallback_direction="ascending"
        )
        self.assertEqual(names, rotated)
        self.assertEqual(stats["orbital_direction"], "ascending")
        self.assertEqual(stats["rotation_degrees"], 180)
        for name in names:
            with Image.open(normal / name) as original, Image.open(fallback / name) as result:
                self.assertIsNone(ImageChops.difference(
                    original.transpose(Image.Transpose.ROTATE_180), result
                ).getbbox())


if __name__ == "__main__":
    unittest.main()
