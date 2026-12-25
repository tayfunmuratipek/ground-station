import tempfile
import unittest

from datetime import datetime, timedelta
from pathlib import Path

from app.iq_decode_windows import (
    IQDecodeWindow,
    plan_windows,
    read_window_chunks,
    window_recording,
)


class IQDecodeWindowTests(unittest.TestCase):

    def recording(self, duration=1200, rate=8000):
        return {
            "iq_file_path": "/unused/capture.iq",
            "file_size_bytes": duration * rate * 2,
            "sha256": "original-checksum",
            "metadata": {
                "sample_format": "ci8_interleaved",
                "sample_rate_hz": rate,
                "started_at": "2026-12-25T16:00:00+00:00",
                "center_frequency_hz": 437505000,
            },
        }

    def test_cw_remains_continuous(self):
        windows = plan_windows(
            self.recording(), "CW", "cw"
        )
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].duration_seconds, 1200)

    def test_lrpt_remains_continuous(self):
        windows = plan_windows(
            self.recording(), "LRPT", "satdump"
        )
        self.assertEqual(len(windows), 1)

    def test_satdump_remains_continuous(self):
        windows = plan_windows(
            self.recording(), "UNKNOWN", "satdump"
        )
        self.assertEqual(len(windows), 1)

    def test_other_decoders_are_bounded(self):
        for protocol, decoder in [
            ("AX25", "gr-satellites"),
            ("LORA", "lora"),
            ("ORBCOMM", "orbcomm"),
            ("AX25", "direwolf"),
        ]:
            with self.subTest(decoder=decoder):
                windows = plan_windows(
                    self.recording(), protocol, decoder
                )

                self.assertEqual(len(windows), 20)
                self.assertTrue(all(
                    w.duration_seconds == 60
                    for w in windows
                ))

    def test_short_recording_unchanged(self):
        windows = plan_windows(
            self.recording(25), "AX25", "gr-satellites"
        )
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0].duration_seconds, 25)

    def test_final_partial_window(self):
        windows = plan_windows(
            self.recording(130), "AX25", "gr-satellites"
        )
        self.assertEqual(
            [w.duration_seconds for w in windows],
            [60, 60, 10],
        )

    def test_all_samples_covered_exactly_once(self):
        recording = self.recording(137)

        windows = plan_windows(
            recording, "LORA", "lora"
        )

        self.assertEqual(windows[0].start_sample, 0)

        for first, second in zip(windows, windows[1:]):
            self.assertEqual(
                first.end_sample, second.start_sample
            )

        self.assertEqual(
            sum(w.byte_count for w in windows),
            recording["file_size_bytes"],
        )

    def test_window_timestamp(self):
        recording = self.recording()

        window = plan_windows(
            recording, "AX25", "gr-satellites"
        )[2]

        result = window_recording(recording, window)

        original = datetime.fromisoformat(
            recording["metadata"]["started_at"]
        )

        self.assertEqual(
            datetime.fromisoformat(
                result["metadata"]["started_at"]
            ),
            original + timedelta(seconds=120),
        )

        self.assertEqual(
            datetime.fromisoformat(
                result["metadata"]["ended_at"]
            ),
            original + timedelta(seconds=180),
        )

        self.assertNotIn("sha256", result)
        self.assertIn("sha256", recording)

    def test_read_exact_byte_range(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.iq"
            original = bytes(range(200))
            path.write_bytes(original)

            recording = self.recording(10, rate=10)
            recording["iq_file_path"] = str(path)

            window = IQDecodeWindow(2, 20, 45, 10)

            chunks = list(read_window_chunks(
                recording, window, chunk_size=11
            ))

            self.assertEqual(
                b"".join(chunks), original[40:90]
            )

            self.assertTrue(all(
                len(chunk) % 2 == 0
                for chunk in chunks
            ))

            self.assertEqual(path.read_bytes(), original)

    def test_reject_out_of_bounds_window(self):
        recording = self.recording(10, rate=10)
        window = IQDecodeWindow(1, 90, 110, 10)

        with self.assertRaises(ValueError):
            list(read_window_chunks(recording, window))

    def test_reject_incomplete_iq_pair(self):
        recording = self.recording()
        recording["file_size_bytes"] += 1

        with self.assertRaises(ValueError):
            plan_windows(recording, "CW", "cw")

    def test_reject_changed_file_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.iq"
            path.write_bytes(bytes(100))

            recording = self.recording(10, rate=10)
            recording["iq_file_path"] = str(path)

            window = IQDecodeWindow(1, 0, 20, 10)

            with self.assertRaises(IOError):
                list(read_window_chunks(recording, window))


if __name__ == "__main__":
    unittest.main()
