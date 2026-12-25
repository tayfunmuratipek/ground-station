import unittest

from app.iq_decode_windows import plan_windows


class IQDecodeOverlapTests(unittest.TestCase):

    def recording(self, duration=1200, rate=8000):
        return {
            "file_size_bytes": duration * rate * 2,
            "metadata": {
                "sample_format": "ci8_interleaved",
                "sample_rate_hz": rate,
            },
        }

    def windows(self, duration, protocol="AX25",
                decoder="gr-satellites", overlap=5):
        return plan_windows(
            self.recording(duration),
            protocol,
            decoder,
            overlap_seconds=overlap,
        )

    def test_five_second_overlap(self):
        windows = self.windows(130)

        self.assertEqual(
            [w.start_seconds for w in windows],
            [0, 55, 110],
        )

        self.assertEqual(
            [w.duration_seconds for w in windows],
            [60, 60, 20],
        )

    def test_no_missing_samples(self):
        windows = self.windows(1200)

        self.assertEqual(windows[0].start_sample, 0)
        self.assertEqual(windows[-1].end_sample, 1200 * 8000)

        for first, second in zip(windows, windows[1:]):
            self.assertEqual(
                first.end_sample - second.start_sample,
                5 * 8000,
            )

    def test_maximum_window_duration(self):
        windows = self.windows(1200)

        self.assertTrue(all(
            w.duration_seconds <= 60
            for w in windows
        ))

    def test_no_redundant_tail_window(self):
        windows = self.windows(115)

        self.assertEqual(len(windows), 2)
        self.assertEqual(windows[-1].duration_seconds, 60)

    def test_short_recording_unchanged(self):
        windows = self.windows(25)

        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].duration_seconds, 25)

    def test_exact_sixty_seconds(self):
        windows = self.windows(60)

        self.assertEqual(len(windows), 1)

    def test_cw_remains_continuous(self):
        windows = self.windows(1200, "CW", "cw")

        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].duration_seconds, 1200)

    def test_meteor_remains_continuous(self):
        windows = self.windows(1200, "LRPT", "satdump")

        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].duration_seconds, 1200)

    def test_zero_overlap_preserves_previous_behavior(self):
        windows = self.windows(130, overlap=0)

        self.assertEqual(
            [w.duration_seconds for w in windows],
            [60, 60, 10],
        )

    def test_invalid_overlap(self):
        for overlap in (-1, 60, 65):
            with self.subTest(overlap=overlap):
                with self.assertRaises(ValueError):
                    self.windows(130, overlap=overlap)


if __name__ == "__main__":
    unittest.main()
