import unittest
from unittest.mock import patch

import numpy as np
from scipy.signal import butter, sosfiltfilt

from app.audio_analysis import analyze_recording


class AudioRecordingTests(unittest.TestCase):

    def test_narrowband_noise_rejected(self):
        for bandwidth in (50, 100, 250):
            for seed in range(10):
                with self.subTest(bandwidth=bandwidth, seed=seed):
                    rng = np.random.default_rng(seed)
                    noise = rng.normal(0, 1, 8000 * 12)

                    filtered = sosfiltfilt(
                        butter(
                            4,
                            [
                                1800 - bandwidth / 2,
                                1800 + bandwidth / 2,
                            ],
                            btype="bandpass",
                            fs=8000,
                            output="sos",
                        ),
                        noise,
                    )

                    result = analyze_recording(filtered)

                    self.assertFalse(result["publish_candidate"])
                    self.assertFalse(result["verified"])

    def test_morse_priority(self):
        recovery = {
            "text": "AC5650DF",
            "morse": ".- -.-. ..... -.... ..... ----- -.. ..-.",
            "verified": False,
            "partial": True,
        }

        t = np.arange(8000 * 5) / 8000
        y = np.sin(2 * np.pi * 700 * t)

        with patch(
            "app.cw_recovery.recover",
            return_value=recovery,
        ), patch("app.audio_analysis.analyze") as fallback:

            result = analyze_recording(y)

            fallback.assert_not_called()

        self.assertEqual(
            result["classification"], "morse_candidate"
        )
        self.assertTrue(result["publish_candidate"])
        self.assertFalse(result["verified"])
        self.assertEqual(result["cw_recovery"], recovery)

    def test_silence_rejected(self):
        result = analyze_recording(np.zeros(8000 * 5))
        self.assertFalse(result["publish_candidate"])

    def test_invalid_sample_rate(self):
        result = analyze_recording(np.ones(16000), 16000)
        self.assertEqual(result["classification"], "invalid")
        self.assertFalse(result["publish_candidate"])

    def test_oversized_recording(self):
        result = analyze_recording(np.zeros(8000 * 121))
        self.assertEqual(result["classification"], "invalid")
        self.assertFalse(result["publish_candidate"])


if __name__ == "__main__":
    unittest.main()
