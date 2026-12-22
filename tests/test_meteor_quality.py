import unittest

import numpy as np
from PIL import Image

from app.meteor_quality import assess_channel


class MeteorQualityTests(unittest.TestCase):

    def test_sensor_noise(self):
        rng = np.random.default_rng(42)
        a = np.clip(
            np.rint(rng.normal(12.25, 1.1, (128, 1568))),
            1, 254
        ).astype(np.uint8)

        self.assertEqual(
            assess_channel(Image.fromarray(a))["status"],
            "noise"
        )

    def test_noise_with_missing_tiles(self):
        rng = np.random.default_rng(42)
        a = np.clip(
            np.rint(rng.normal(12.25, 1.1, (128, 1568))),
            1, 254
        ).astype(np.uint8)

        a[:, :784] = 0

        self.assertEqual(
            assess_channel(Image.fromarray(a))["status"],
            "noise"
        )

    def test_structured_infrared(self):
        x = np.linspace(0, 8 * np.pi, 1568)
        row = 62 + 13 * np.sin(x)
        a = np.tile(row, (128, 1)).astype(np.uint8)

        self.assertEqual(
            assess_channel(Image.fromarray(a))["status"],
            "candidate"
        )

    def test_dark_but_structured_image(self):
        row = np.linspace(5, 18, 1568)
        a = np.tile(row, (128, 1)).astype(np.uint8)

        self.assertEqual(
            assess_channel(Image.fromarray(a))["status"],
            "candidate"
        )

    def test_daylight_image(self):
        row = np.linspace(30, 220, 1568)
        a = np.tile(row, (128, 1)).astype(np.uint8)

        self.assertEqual(
            assess_channel(Image.fromarray(a))["status"],
            "candidate"
        )

    def test_black_image_unknown(self):
        image = Image.new("L", (1568, 128), 0)

        self.assertEqual(
            assess_channel(image)["status"],
            "unknown"
        )

    def test_rgb_not_assessed(self):
        image = Image.new("RGB", (1568, 128))

        self.assertEqual(
            assess_channel(image)["status"],
            "unknown"
        )

    def test_16bit_not_assessed(self):
        image = Image.new("I;16", (1568, 128))

        self.assertEqual(
            assess_channel(image)["status"],
            "unknown"
        )


if __name__ == "__main__":
    unittest.main()
