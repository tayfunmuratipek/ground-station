import unittest

import numpy as np

from app.science_beacon import analyze_beacon
from app.decoder_registry import DecoderRegistry
from app.special_decoders import register_special


RATE = 32000
TARGET = 400900000
CENTER = TARGET - 2000
DURATION = 16
SLOPE = -83.0
BIAS = -92.0

TRACK = [
    [0.0, 1000.0],
    [DURATION, 1000.0 + SLOPE * DURATION],
]


def synthetic_iq(mode, seed=44349):
    rng = np.random.default_rng(seed)
    t = np.arange(RATE * DURATION) / RATE

    noise = (
        rng.normal(0, 4, len(t))
        + 1j * rng.normal(0, 4, len(t))
    )

    initial = TARGET - CENTER + 1000 + BIAS

    if mode == "moving":
        phase = 2 * np.pi * (
            initial * t + 0.5 * SLOPE * t**2
        )
        signal = 20 * np.exp(1j * phase)

    elif mode == "fixed":
        signal = 30 * np.exp(
            2j * np.pi * initial * t
        )

    elif mode == "wrong_doppler":
        phase = 2 * np.pi * (
            initial * t - 0.5 * SLOPE * t**2
        )
        signal = 30 * np.exp(1j * phase)

    elif mode == "interference":
        phase = 2 * np.pi * (
            initial * t + 0.5 * SLOPE * t**2
        )
        signal = (
            12 * np.exp(1j * phase)
            + 45 * np.exp(2j * np.pi * 4200 * t)
        )

    elif mode == "noise":
        signal = 0

    else:
        raise ValueError(mode)

    z = noise + signal

    raw = np.column_stack(
        (z.real, z.imag)
    )

    return np.clip(
        np.rint(raw), -128, 127
    ).astype(np.int8).tobytes()


def analyze(mode, seed=44349, chunk_size=24577):
    raw = synthetic_iq(mode, seed)

    chunks = (
        raw[i:i + chunk_size]
        for i in range(0, len(raw), chunk_size)
    )

    return analyze_beacon(
        chunks, RATE, CENTER, TARGET, TRACK
    )


class ScienceBeaconTests(unittest.TestCase):

    def test_moving_beacon(self):
        result = analyze("moving")

        self.assertIsNotNone(result)
        self.assertGreater(
            result["coverage_percent"], 90
        )
        self.assertAlmostEqual(
            result["frequency_bias_hz"],
            BIAS,
            delta=5
        )
        self.assertAlmostEqual(
            result["observed_slope_hz_s"],
            SLOPE,
            delta=1
        )
        self.assertLess(
            result["doppler_residual_rms_hz"], 5
        )
        self.assertFalse(result["calibrated_power"])
        self.assertFalse(
            result["ionospheric_scintillation_verified"]
        )

        print("\nMOVING BEACON:")
        for key, value in result.items():
            if key != "time_series":
                print(f"  {key}: {value}")

    def test_fixed_carrier_rejected(self):
        self.assertIsNone(analyze("fixed"))

    def test_wrong_doppler_rejected(self):
        self.assertIsNone(analyze("wrong_doppler"))

    def test_noise_rejected(self):
        for seed in range(10):
            with self.subTest(seed=seed):
                self.assertIsNone(
                    analyze("noise", seed)
                )

    def test_stronger_interference(self):
        result = analyze("interference")

        self.assertIsNotNone(result)
        self.assertAlmostEqual(
            result["frequency_bias_hz"],
            BIAS,
            delta=5
        )
        self.assertAlmostEqual(
            result["observed_slope_hz_s"],
            SLOPE,
            delta=1
        )

    def test_chunk_boundary_independence(self):
        first = analyze("moving", chunk_size=8192)
        second = analyze("moving", chunk_size=24577)

        self.assertIsNotNone(first)
        self.assertEqual(first, second)

    def test_invalid_doppler_track(self):
        with self.assertRaises(ValueError):
            analyze_beacon(
                [], RATE, CENTER, TARGET,
                [[0, 100], [0, 200]]
            )

    def test_short_recording_rejected(self):
        self.assertIsNone(
            analyze_beacon(
                [bytes(4096)],
                RATE, CENTER, TARGET, TRACK
            )
        )

    def test_decoder_routing(self):
        registry = DecoderRegistry()

        register_special(
            registry,
            doppler_at=lambda *args: {
                "doppler_shift_hz": 0
            }
        )

        cases = [
            (44349, 400900000, "science_beacon"),
            (44349, 145900000, "cw"),
            (44909, 435605000, "cw"),
            (68796, 436830000, "cw"),
            (12345, 400900000, "cw"),
        ]

        for norad, frequency, expected in cases:
            with self.subTest(
                norad=norad, frequency=frequency
            ):
                matches = registry.find_compatible(
                    protocols=["CW"],
                    modulations=["CW"],
                    data_formats=["CW"],
                    norad_id=norad,
                    frequency_hz=frequency,
                )

                self.assertEqual(
                    [item.name for item in matches],
                    [expected]
                )


if __name__ == "__main__":
    unittest.main()
