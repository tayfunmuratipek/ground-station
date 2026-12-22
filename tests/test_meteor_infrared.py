import unittest

import numpy as np
from PIL import Image

from app.meteor_infrared import enhance_infrared


class MeteorInfraredTests(unittest.TestCase):

    def setUp(self):
        row = np.linspace(37, 87, 1568).astype(np.uint8)
        self.native = np.tile(row, (64, 1))

    def test_valid_infrared(self):
        image, stats = enhance_infrared(
            Image.fromarray(self.native)
        )

        self.assertEqual(image.size, (1568, 64))
        self.assertEqual(image.mode, "L")
        self.assertEqual(stats["channel"], 4)
        self.assertEqual(stats["coverage"], 1.0)
        self.assertFalse(stats["calibrated"])
        self.assertFalse(stats["geometric_correction"])
        self.assertTrue(np.all(np.asarray(image) > 0))

    def test_missing_tiles_preserved(self):
        self.native[0:8, 0:112] = 0

        image, stats = enhance_infrared(
            Image.fromarray(self.native)
        )

        result = np.asarray(image)

        self.assertTrue(np.all(result[0:8, 0:112] == 0))
        self.assertTrue(np.all(result[8:, :] > 0))
        self.assertEqual(stats["total_tiles"], 112)
        self.assertEqual(stats["filled_tiles"], 111)

    def test_zero_pixel_inside_received_tile(self):
        self.native[4, 20] = 0

        image, stats = enhance_infrared(
            Image.fromarray(self.native)
        )

        self.assertEqual(stats["coverage"], 1.0)
        self.assertGreater(np.asarray(image)[4, 20], 0)

    def test_all_black_rejected(self):
        with self.assertRaises(ValueError):
            enhance_infrared(
                Image.new("L", (1568, 64), 0)
            )

    def test_constant_channel_rejected(self):
        with self.assertRaises(ValueError):
            enhance_infrared(
                Image.new("L", (1568, 64), 60)
            )

    def test_sensor_noise_rejected(self):
        rng = np.random.default_rng(42)

        noise = np.clip(
            np.rint(rng.normal(12.25, 1.1, (64, 1568))),
            0, 255
        ).astype(np.uint8)

        with self.assertRaises(ValueError):
            enhance_infrared(Image.fromarray(noise))

    def test_invalid_width_rejected(self):
        with self.assertRaises(ValueError):
            enhance_infrared(
                Image.new("L", (1567, 64), 60)
            )

    def test_invalid_height_rejected(self):
        with self.assertRaises(ValueError):
            enhance_infrared(
                Image.new("L", (1568, 63), 60)
            )

    def test_rgb_rejected(self):
        with self.assertRaises(ValueError):
            enhance_infrared(
                Image.new("RGB", (1568, 64))
            )

    def test_16bit_rejected(self):
        with self.assertRaises(ValueError):
            enhance_infrared(
                Image.new("I;16", (1568, 64))
            )

    def test_deterministic_output(self):
        source = Image.fromarray(self.native)

        first, stats1 = enhance_infrared(source)
        second, stats2 = enhance_infrared(source)

        self.assertEqual(first.tobytes(), second.tobytes())
        self.assertEqual(stats1, stats2)

    def test_source_unchanged(self):
        source = Image.fromarray(self.native)
        original = source.tobytes()

        enhance_infrared(source)

        self.assertEqual(source.tobytes(), original)


if __name__ == "__main__":
    unittest.main()
