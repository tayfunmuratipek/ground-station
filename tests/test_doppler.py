import unittest

from app.doppler import (
    SPEED_OF_LIGHT_M_S,
    calculate_radial_velocity,
    calculate_doppler,
    calculate_doppler_from_state,
)


class TestDoppler(unittest.TestCase):

    def test_radial_velocity_approaching(self):
        velocity = calculate_radial_velocity(
            (1000, 0, 0),
            (-7500, 0, 0),
        )

        self.assertAlmostEqual(velocity, -7500.0)

    def test_radial_velocity_receding(self):
        velocity = calculate_radial_velocity(
            (1000, 0, 0),
            (7500, 0, 0),
        )

        self.assertAlmostEqual(velocity, 7500.0)

    def test_radial_velocity_perpendicular(self):
        velocity = calculate_radial_velocity(
            (1000, 0, 0),
            (0, 7500, 0),
        )

        self.assertAlmostEqual(velocity, 0.0)

    def test_radial_velocity_diagonal(self):
        velocity = calculate_radial_velocity(
            (1000, 1000, 0),
            (100, 100, 0),
        )

        self.assertAlmostEqual(velocity, 141.4213562373)

    def test_zero_position_vector_raises(self):
        with self.assertRaises(ValueError):
            calculate_radial_velocity(
                (0, 0, 0),
                (100, 0, 0),
            )

    def test_invalid_vector_length_raises(self):
        with self.assertRaises(ValueError):
            calculate_radial_velocity(
                (1000, 0),
                (100, 0, 0),
            )

    def test_non_finite_vector_raises(self):
        with self.assertRaises(ValueError):
            calculate_radial_velocity(
                (1000, float("nan"), 0),
                (100, 0, 0),
            )

    def test_approaching_satellite_increases_observed_frequency(self):
        result = calculate_doppler(
            145_800_000,
            -7500,
        )

        self.assertGreater(
            result["observed_frequency_hz"],
            145_800_000,
        )

        self.assertGreater(
            result["doppler_shift_hz"],
            0,
        )

        self.assertEqual(
            result["correction_frequency_hz"],
            result["observed_frequency_hz"],
        )

    def test_receding_satellite_decreases_observed_frequency(self):
        result = calculate_doppler(
            145_800_000,
            7500,
        )

        self.assertLess(
            result["observed_frequency_hz"],
            145_800_000,
        )

        self.assertLess(
            result["doppler_shift_hz"],
            0,
        )

    def test_zero_radial_velocity_has_no_shift(self):
        result = calculate_doppler(
            145_800_000,
            0,
        )

        self.assertEqual(result["doppler_shift_hz"], 0)
        self.assertEqual(result["observed_frequency_hz"], 145_800_000)

    def test_invalid_frequency_raises(self):
        for frequency in (0, -1, float("inf"), float("nan")):
            with self.subTest(frequency=frequency):
                with self.assertRaises(ValueError):
                    calculate_doppler(frequency, 100)

    def test_invalid_radial_velocity_raises(self):
        for velocity in (
            float("inf"),
            float("nan"),
            SPEED_OF_LIGHT_M_S,
            -SPEED_OF_LIGHT_M_S,
        ):
            with self.subTest(velocity=velocity):
                with self.assertRaises(ValueError):
                    calculate_doppler(145_800_000, velocity)

    def test_combined_doppler_calculation(self):
        result = calculate_doppler_from_state(
            position_m=(1_000_000, 0, 0),
            velocity_m_s=(-7500, 0, 0),
            transmit_frequency_hz=145_800_000,
        )

        self.assertAlmostEqual(
            result["radial_velocity_m_s"],
            -7500,
        )

        self.assertGreater(
            result["correction_frequency_hz"],
            145_800_000,
        )

    def test_invalid_vector_values_raise(self):
        with self.assertRaises(ValueError):
            calculate_radial_velocity(
                (1000, "invalid", 0),
                (100, 0, 0),
            )


if __name__ == "__main__":
    unittest.main()
