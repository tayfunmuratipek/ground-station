"""Regression tests for residual CW carrier estimation."""

import unittest
import numpy as np

from app.cw_carrier_tracking import estimate_residual_track


class CarrierTrackingTests(unittest.TestCase):

    def check_track(
        self,
        offset,
        drift,
        duration=60,
        intervals=None,
        seed=123456,
    ):
        rng = np.random.default_rng(seed)

        times = np.arange(0, duration, 0.1)

        if intervals is not None:
            mask = np.zeros(len(times), dtype=bool)

            for start, end in intervals:
                mask |= (times >= start) & (times < end)

            times = times[mask]

        frequencies = (
            offset
            + drift * times
            + rng.normal(0, 5, len(times))
        )

        noise_times = rng.uniform(
            0, duration, 150
        )

        noise_frequencies = rng.uniform(
            -2400, 2400, 150
        )

        times = np.concatenate(
            (times, noise_times)
        )

        frequencies = np.concatenate(
            (frequencies, noise_frequencies)
        )

        result = estimate_residual_track(
            times,
            frequencies,
            duration,
        )

        self.assertIsNotNone(result)
        self.assertFalse(result["verified"])

        self.assertAlmostEqual(
            result["offset_hz"],
            offset,
            delta=15,
        )

        self.assertAlmostEqual(
            result["drift_hz_s"],
            drift,
            delta=0.5,
        )

        self.assertLess(
            result["residual_rms_hz"],
            15,
        )

    def test_constant_carrier(self):
        self.check_track(-1100, 0)

    def test_positive_drift(self):
        self.check_track(-1500, 7.5)

    def test_negative_drift(self):
        self.check_track(1300, -8)

    def test_separated_signal_intervals(self):
        self.check_track(
            -1500,
            7.5,
            intervals=[
                (5, 15),
                (40, 55),
            ],
        )

    def test_late_signal(self):
        self.check_track(
            -1100,
            -0.4,
            intervals=[(40, 60)],
        )

    def test_noise_only(self):
        for seed in (1001, 2002, 3003):
            with self.subTest(seed=seed):
                rng = np.random.default_rng(seed)

                result = estimate_residual_track(
                    rng.uniform(0, 60, 600),
                    rng.uniform(-2500, 2500, 600),
                    60,
                )

                self.assertIsNone(result)

    def test_insufficient_observations(self):
        self.assertIsNone(
            estimate_residual_track(
                np.arange(20),
                np.full(20, -1100.0),
                60,
            )
        )

    def test_invalid_input(self):
        for duration in (0, -1, np.nan, np.inf):
            with self.subTest(duration=duration):
                self.assertIsNone(
                    estimate_residual_track(
                        np.arange(100),
                        np.full(100, -1100.0),
                        duration,
                    )
                )

    def test_mismatched_arrays(self):
        self.assertIsNone(
            estimate_residual_track(
                np.arange(100),
                np.arange(99),
                60,
            )
        )


if __name__ == "__main__":
    unittest.main()
