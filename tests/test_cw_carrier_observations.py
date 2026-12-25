"""Tests for carrier observations from Doppler-corrected IQ."""

import unittest
import numpy as np

from app.cw_carrier_tracking import (
    observe_residual_carrier,
    estimate_residual_track,
)


class CarrierObservationTests(unittest.TestCase):

    RATE = 8000

    def generate(self, offset, drift, duration=30):
        rng = np.random.default_rng(20261225)

        t = np.arange(
            duration * self.RATE
        ) / self.RATE

        phase = 2 * np.pi * (
            offset * t + 0.5 * drift * t ** 2
        )

        keyed = np.mod(t, 0.6) < 0.3

        noise = (
            rng.normal(size=len(t))
            + 1j * rng.normal(size=len(t))
        ) * 0.1

        return (
            keyed * np.exp(1j * phase) + noise
        ).astype(np.complex64)

    def check_carrier(self, offset, drift):
        iq = self.generate(offset, drift)

        times, frequencies = observe_residual_carrier(
            iq,
            self.RATE,
        )

        self.assertGreater(len(times), 40)
        self.assertTrue(np.all(np.diff(times) > 0))

        track = estimate_residual_track(
            times,
            frequencies,
            len(iq) / self.RATE,
        )

        self.assertIsNotNone(track)

        self.assertAlmostEqual(
            track["offset_hz"],
            offset,
            delta=15,
        )

        self.assertAlmostEqual(
            track["drift_hz_s"],
            drift,
            delta=0.5,
        )

    def test_negative_offset(self):
        self.check_carrier(-1100, 0)

    def test_positive_offset(self):
        self.check_carrier(1200, 0)

    def test_positive_drift(self):
        self.check_carrier(-1500, 7.5)

    def test_negative_drift(self):
        self.check_carrier(1300, -8)

    def test_zero_frequency_carrier(self):
        self.check_carrier(0, 0)

    def test_silence(self):
        times, frequencies = observe_residual_carrier(
            np.zeros(80000, dtype=np.complex64),
            self.RATE,
        )

        self.assertEqual(len(times), 0)
        self.assertEqual(len(frequencies), 0)

    def test_noise_only(self):
        rng = np.random.default_rng(123456)

        iq = (
            rng.normal(size=240000)
            + 1j * rng.normal(size=240000)
        ).astype(np.complex64)

        times, frequencies = observe_residual_carrier(
            iq,
            self.RATE,
        )

        self.assertIsNone(
            estimate_residual_track(
                times,
                frequencies,
                30,
            )
        )

    def test_invalid_input(self):
        times, frequencies = observe_residual_carrier(
            np.zeros(100, dtype=np.complex64),
            self.RATE,
        )

        self.assertEqual(len(times), 0)
        self.assertEqual(len(frequencies), 0)


if __name__ == "__main__":
    unittest.main()
