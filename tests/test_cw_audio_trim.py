import unittest
import numpy as np

from app.cw_recovery import (
    trim_morse_audio,
    recovered_audio,
)


class MorseAudioTrimTests(unittest.TestCase):

    def setUp(self):
        self.rate = 8000
        self.audio = np.arange(60 * self.rate)

    def test_two_seconds_context(self):
        result = trim_morse_audio(
            self.audio, self.rate,
            {"start_seconds": 25, "end_seconds": 35}
        )
        np.testing.assert_array_equal(
            result,
            self.audio[23*self.rate:37*self.rate]
        )

    def test_adaptive_coordinates(self):
        result = trim_morse_audio(
            self.audio, self.rate,
            {"start_seconds": 30, "end_seconds": 40},
            origin_seconds=20
        )
        np.testing.assert_array_equal(
            result,
            self.audio[8*self.rate:22*self.rate]
        )

    def test_recording_boundaries(self):
        for start, end, first, last in [
            (0.5, 10, 0, 12),
            (50, 59, 48, 60),
        ]:
            with self.subTest(start=start, end=end):
                result = trim_morse_audio(
                    self.audio, self.rate,
                    {
                        "start_seconds": start,
                        "end_seconds": end
                    }
                )
                np.testing.assert_array_equal(
                    result,
                    self.audio[first*self.rate:last*self.rate]
                )

    def test_invalid_timing(self):
        for start, end in [
            (30, 20),
            (-1, 10),
            (10, 70),
            (float("nan"), 20),
            (10, float("inf")),
        ]:
            with self.subTest(start=start, end=end):
                self.assertIs(
                    trim_morse_audio(
                        self.audio, self.rate,
                        {
                            "start_seconds": start,
                            "end_seconds": end
                        }
                    ),
                    self.audio
                )

    def test_missing_timing(self):
        self.assertIs(
            trim_morse_audio(self.audio, self.rate, {}),
            self.audio
        )

    def test_static_audio_integration(self):
        rate = self.rate
        t = np.arange(60 * rate) / rate

        iq = (
            np.exp(2j*np.pi*300*t)
            * ((t >= 25) & (t < 35))
        ).astype(np.complex64)

        audio = recovered_audio(
            iq, rate,
            {
                "recovery_method": "static_carrier",
                "carrier_offset_hz": 300,
                "bandwidth_hz": 100,
                "start_seconds": 25,
                "end_seconds": 35,
            }
        )

        self.assertEqual(len(audio), 14 * rate)
        self.assertEqual(audio.dtype, np.dtype("<i2"))

    def test_adaptive_audio_integration(self):
        rate = self.rate
        t = np.arange(60 * rate) / rate

        iq = (
            np.exp(2j*np.pi*300*t)
            * ((t >= 25) & (t < 35))
        ).astype(np.complex64)

        audio = recovered_audio(
            iq, rate,
            {
                "recovery_method": "adaptive_carrier",
                "burst_start_sample": 24 * rate,
                "burst_end_sample": 36 * rate,
                "tracking_times": [0.0, 12.0],
                "tracking_frequencies": [300.0, 300.0],
                "tracking_bandwidth_hz": 150,
                "carrier_offset_hz": 700,
                "bandwidth_hz": 100,
                "start_seconds": 25,
                "end_seconds": 35,
            }
        )

        self.assertEqual(len(audio), 14 * rate)
        self.assertEqual(audio.dtype, np.dtype("<i2"))


if __name__ == "__main__":
    unittest.main()
