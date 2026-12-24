import unittest
import numpy as np

from app.audio_analysis import analyze


class AudioAnalysisTests(unittest.TestCase):

    def setUp(self):
        self.rate = 8000
        self.t = np.arange(self.rate * 12) / self.rate
        self.rng = np.random.default_rng(42)

    def test_silence(self):
        result = analyze(np.zeros(len(self.t)))
        self.assertEqual(result["classification"], "silence")
        self.assertFalse(result["publish_candidate"])

    def test_invalid(self):
        self.assertFalse(
            analyze(np.array([np.nan]))["publish_candidate"]
        )

    def test_white_noise(self):
        for seed in range(20):
            y = np.random.default_rng(seed).normal(
                0, 1, len(self.t)
            )
            result = analyze(y)
            self.assertFalse(
                result["publish_candidate"],
                (seed, result),
            )

    def test_continuous_carrier(self):
        y = np.sin(2 * np.pi * 1000 * self.t)
        result = analyze(y)
        self.assertEqual(
            result["classification"],
            "continuous_carrier",
        )
        self.assertFalse(result["publish_candidate"])

    def test_impulsive_noise(self):
        y = self.rng.normal(0, 0.1, len(self.t))
        y[::4000] += 10
        self.assertFalse(analyze(y)["publish_candidate"])

    def test_modulated_signal(self):
        frequencies = np.where(
            (self.t * 5).astype(int) % 2,
            1200, 2200,
        )
        phase = 2 * np.pi * np.cumsum(
            frequencies
        ) / self.rate

        gate = (
            (self.t > 2)
            & (self.t < 10)
        )

        y = (
            gate * np.sin(phase)
            + self.rng.normal(0, 0.04, len(self.t))
        )

        result = analyze(y)
        self.assertTrue(result["publish_candidate"], result)
        self.assertFalse(result["verified"])


if __name__ == "__main__":
    unittest.main()
