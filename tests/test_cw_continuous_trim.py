import unittest

import numpy as np

from app.cw_continuous import trim_continuous_audio


class ContinuousCWTrimTests(unittest.TestCase):

    RATE = 8000

    def test_twenty_minute_recording(self):
        rate = self.RATE

        audio = np.zeros(
            rate * 1200, dtype=np.int16
        )

        audio[rate * 300:rate * 340] = 1000
        audio[rate * 860:rate * 900] = 2000

        result = {
            "start_seconds": 300,
            "end_seconds": 900,
        }

        trimmed, metadata = trim_continuous_audio(
            audio, rate, result
        )

        self.assertEqual(len(trimmed), rate * 604)

        self.assertEqual(
            metadata["audio_start_seconds"], 298
        )

        self.assertEqual(
            metadata["audio_end_seconds"], 902
        )

        self.assertTrue(metadata["audio_trimmed"])

        np.testing.assert_array_equal(
            trimmed,
            audio[rate * 298:rate * 902],
        )

        self.assertEqual(
            np.count_nonzero(trimmed),
            np.count_nonzero(audio),
        )

    def test_internal_silence_preserved(self):
        rate = self.RATE

        audio = np.zeros(
            rate * 60, dtype=np.int16
        )

        audio[rate * 10:rate * 15] = 1000
        audio[rate * 40:rate * 45] = 2000

        trimmed, metadata = trim_continuous_audio(
            audio, rate, {
                "start_seconds": 10,
                "end_seconds": 45,
            }
        )

        self.assertEqual(len(trimmed), rate * 39)

        np.testing.assert_array_equal(
            trimmed,
            audio[rate * 8:rate * 47],
        )

        self.assertFalse(
            trimmed[rate * 7:rate * 32].any()
        )

    def test_recording_boundaries(self):
        rate = self.RATE
        audio = np.ones(rate * 10, dtype=np.int16)

        trimmed, metadata = trim_continuous_audio(
            audio, rate, {
                "start_seconds": 0.5,
                "end_seconds": 9.5,
            }
        )

        self.assertEqual(len(trimmed), len(audio))
        self.assertFalse(metadata["audio_trimmed"])

    def test_invalid_boundaries_preserve_audio(self):
        rate = self.RATE
        audio = np.ones(rate * 10, dtype=np.int16)

        for result in (
            {},
            {"start_seconds": 8, "end_seconds": 2},
            {"start_seconds": -1, "end_seconds": 8},
            {"start_seconds": 2, "end_seconds": 11},
            {"start_seconds": float("nan"), "end_seconds": 8},
        ):
            with self.subTest(result=result):
                trimmed, metadata = trim_continuous_audio(
                    audio, rate, result
                )

                np.testing.assert_array_equal(
                    trimmed, audio
                )

                self.assertFalse(
                    metadata["audio_trimmed"]
                )


if __name__ == "__main__":
    unittest.main()
