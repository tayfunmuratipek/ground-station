import tempfile
from datetime import datetime, timedelta, timezone
import unittest

from pathlib import Path
from unittest.mock import patch

from app import database
from app.capture_segment_manager import CaptureSegmentManager


class TestCaptureSegmentManager(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "capture_test.db"

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.database_path,
        )
        self.database_patch.start()

        database.initialize_database()

        self.manager = CaptureSegmentManager()
        self.session_key = "test-capture-session"

        database.create_capture_session(
            {
                "start_at": "2026-12-03T10:00:00+00:00",
                "end_at": "2026-12-03T10:10:00+00:00",
                "center_frequency_hz": 145800000,
                "bandwidth_hz": 2_000_000,
                "low_hz": 145800000,
                "high_hz": 145800000,
                "tasks": [],
            },
            self.session_key,
        )

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_create_next_segment(self):
        segment = self.manager.create_next_segment(
            session_key=self.session_key,
            sample_rate_hz=48000,
            center_frequency_hz=145800000,
            device_name="Simulated IQ Source",
            gain_db=0,
            metadata={"source_type": "simulated"},
        )

        self.assertIsNotNone(segment)
        self.assertEqual(segment["segment_index"], 1)
        self.assertEqual(segment["status"], "planned")
        self.assertEqual(segment["sample_rate_hz"], 48000)
        self.assertEqual(
            segment["center_frequency_hz"],
            145800000,
        )
        self.assertEqual(
            segment["metadata"]["source_type"],
            "simulated",
        )

    def test_segment_indexes_increase(self):
        first = self.manager.create_next_segment(self.session_key)
        second = self.manager.create_next_segment(self.session_key)
        third = self.manager.create_next_segment(self.session_key)

        self.assertEqual(first["segment_index"], 1)
        self.assertEqual(second["segment_index"], 2)
        self.assertEqual(third["segment_index"], 3)

    def test_start_segment(self):
        segment = self.manager.create_next_segment(self.session_key)

        started = self.manager.start_segment(
            segment["id"],
            started_at="2026-12-03T10:00:00+00:00",
            sample_rate_hz=48000,
            center_frequency_hz=145800000,
            device_name="Simulated IQ Source",
            gain_db=0,
        )

        self.assertEqual(started["status"], "recording")
        self.assertEqual(
            started["started_at"],
            "2026-12-03T10:00:00+00:00",
        )
        self.assertEqual(started["sample_rate_hz"], 48000)

    def test_complete_segment(self):
        segment = self.manager.create_next_segment(self.session_key)

        self.manager.start_segment(segment["id"])

        completed = self.manager.complete_segment(
            segment["id"],
            ended_at=(
                datetime.now(timezone.utc) + timedelta(minutes=1)
            ).isoformat(),
            iq_file_path="/tmp/test-recording.iq",
            file_size_bytes=96000,
        )

        self.assertEqual(completed["status"], "completed")
        self.assertEqual(
            completed["iq_file_path"],
            "/tmp/test-recording.iq",
        )
        self.assertEqual(completed["file_size_bytes"], 96000)

    def test_completion_updates_reserved_start_to_first_iq(self):
        segment = self.manager.create_next_segment(self.session_key)
        self.manager.start_segment(
            segment["id"], started_at="2026-12-03T10:00:00+00:00",
        )
        completed = self.manager.complete_segment(
            segment["id"], started_at="2026-12-03T10:00:04+00:00",
        )
        self.assertEqual(completed["started_at"], "2026-12-03T10:00:04+00:00")

    def test_fail_segment(self):
        segment = self.manager.create_next_segment(self.session_key)

        self.manager.start_segment(segment["id"])

        failed = self.manager.fail_segment(
            segment["id"],
            error="Simulated recording failure",
            ended_at=(
                datetime.now(timezone.utc) + timedelta(minutes=1)
            ).isoformat(),
        )

        self.assertEqual(failed["status"], "failed")
        self.assertEqual(
            failed["error_message"],
            "Simulated recording failure",
        )

    def test_get_segments_returns_ordered_segments(self):
        self.manager.create_next_segment(self.session_key)
        self.manager.create_next_segment(self.session_key)
        self.manager.create_next_segment(self.session_key)

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(
            [segment["segment_index"] for segment in segments],
            [1, 2, 3],
        )

    def test_missing_session_key(self):
        with self.assertRaises(ValueError):
            self.manager.create_next_segment("")

    def test_invalid_session_rejected(self):
        with self.assertRaises(ValueError):
            self.manager.create_next_segment(
                "nonexistent-session",
            )

    def test_missing_segment_returns_false(self):
        self.assertFalse(
            self.manager.start_segment(999999)
        )

        self.assertFalse(
            self.manager.complete_segment(999999)
        )

        self.assertFalse(
            self.manager.fail_segment(
                999999,
                error="Missing segment",
            )
        )


if __name__ == "__main__":
    unittest.main()
