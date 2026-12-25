"""Tests for locally supported residual carrier refinement."""

import unittest
import numpy as np

from app.cw_carrier_tracking import refine_residual_track


class CarrierRefinementTests(unittest.TestCase):

    def setUp(self):
        self.track = {
            "offset_hz": -1100.0,
            "drift_hz_s": 2.0,
        }

    def refine(self, times, residual):
        offsets = -1100 + 2 * times + residual

        return refine_residual_track(
            times,
            offsets,
            60,
            self.track,
        )

    def test_constant_linear_track(self):
        times = np.arange(0, 60, 0.05)
        result = self.refine(times, 0)

        np.testing.assert_allclose(
            result["corrections"],
            0,
            atol=1e-8,
        )

        self.assertFalse(result["verified"])

    def test_local_frequency_variation(self):
        times = np.arange(0, 60, 0.05)
        residual = 20 * np.sin(times / 5)

        result = self.refine(times, residual)

        expected = 20 * np.sin(result["times"] / 5)

        mask = (
            (result["times"] >= 3)
            & (result["times"] <= 57)
        )

        error = (
            result["corrections"][mask]
            - expected[mask]
        )

        self.assertLess(
            np.sqrt(np.mean(error ** 2)),
            5,
        )

    def test_long_signal_gap(self):
        times = np.concatenate((
            np.arange(0, 10, 0.05),
            np.arange(50, 60, 0.05),
        ))

        result = self.refine(times, 30)

        gap = (
            (result["times"] >= 20)
            & (result["times"] <= 40)
        )

        np.testing.assert_allclose(
            result["corrections"][gap],
            0,
            atol=1e-8,
        )

    def test_reject_large_frequency_outliers(self):
        times = np.arange(0, 60, 0.05)
        result = self.refine(times, 500)

        self.assertEqual(
            result["local_observations"], 0
        )

        np.testing.assert_allclose(
            result["corrections"], 0
        )

    def test_insufficient_observations(self):
        times = np.array([1.0, 2.0, 3.0])
        result = self.refine(times, 30)

        self.assertEqual(
            result["local_observations"], 0
        )

        np.testing.assert_allclose(
            result["corrections"], 0
        )

    def test_correction_bounds(self):
        times = np.arange(0, 60, 0.05)
        result = self.refine(times, 74)

        self.assertLessEqual(
            np.max(np.abs(result["corrections"])),
            75,
        )

    def test_invalid_duration(self):
        with self.assertRaises(ValueError):
            refine_residual_track(
                np.array([1.0]),
                np.array([-1100.0]),
                -1,
                self.track,
            )


if __name__ == "__main__":
    unittest.main()
