import unittest

from app.orbcomm_decoder import orbcomm_frequency


class OrbcommChannelMappingTests(unittest.TestCase):

    def test_existing_channels(self):
        cases = [
            (41179, 137288000, 137287500),
            (41179, 137740000, 137740000),
            (41182, 137288000, 137287500),
            (41189, 137663000, 137662500),
            (41189, 137800000, 137800000),
        ]

        for norad, frequency, expected in cases:
            with self.subTest(norad=norad, frequency=frequency):
                self.assertEqual(
                    orbcomm_frequency(norad, frequency),
                    expected,
                )

    def test_added_channels(self):
        cases = [
            (40086, 137250000, 137250000),
            (41183, 137288000, 137287500),
            (41184, 137663000, 137662500),
            (41184, 137800000, 137800000),
            (41185, 137663000, 137662500),
            (41185, 137800000, 137800000),
            (41187, 137460000, 137460000),
            (41187, 137713000, 137712500),
            (41188, 137460000, 137460000),
            (41188, 137713000, 137712500),
        ]

        for norad, frequency, expected in cases:
            with self.subTest(norad=norad, frequency=frequency):
                self.assertEqual(
                    orbcomm_frequency(norad, frequency),
                    expected,
                )

    def test_unknown_satellite(self):
        self.assertIsNone(
            orbcomm_frequency(25544, 137800000)
        )

    def test_unrelated_frequency(self):
        self.assertIsNone(
            orbcomm_frequency(41184, 437500000)
        )

    def test_nominal_frequency(self):
        self.assertEqual(
            orbcomm_frequency(41187, 137712500),
            137712500,
        )


if __name__ == "__main__":
    unittest.main()
