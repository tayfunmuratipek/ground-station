
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import database
from app.capture_segment_manager import CaptureSegmentManager


class CaptureSegmentManagerTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = (
            Path(self.temp_dir.name) / "test_groundstation.db"
        )

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.database_path,
        )
        self.database_patch.start()

        database.initialize_database()

        self.manager = CaptureSegmentManager()
        self.session_key = "test-manager-session"

        session = {
            "start_at": "2030-01-01T10:00:00+00:00",
            "end_at": "2030-01-01T11:00:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145000000,
            "high_hz": 146000000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [],
        }

        database.create_capture_session(
            session,
            self.session_key,
        )

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_create_next_segment_starts_at_index_one(self):
        segment = self.manager.create_next_segment(
            self.session_key,
            sample_rate_hz=2048000,
            center_frequency_hz=145800000,
            device_name="RTL-SDR Blog V4L",
            gain_db=30.0,
        )

        self.assertEqual(segment["segment_index"], 1)
        self.assertEqual(segment["status"], "planned")
        self.assertEqual(segment["sample_rate_hz"], 2048000)
        self.assertEqual(segment["center_frequency_hz"], 145800000)

    def test_create_next_segment_increments_index(self):
        first = self.manager.create_next_segment(
            self.session_key,
        )
        second = self.manager.create_next_segment(
            self.session_key,
        )

        self.assertEqual(first["segment_index"], 1)
        self.assertEqual(second["segment_index"], 2)

    def test_start_segment(self):
        segment = self.manager.create_next_segment(
            self.session_key,
        )

        started = self.manager.start_segment(
            segment["id"],
            started_at="2030-01-01T10:00:00+00:00",
        )

        self.assertEqual(started["status"], "recording")
        self.assertEqual(
            started["started_at"],
            "2030-01-01T10:00:00+00:00",
        )

    def test_complete_segment(self):
        segment = self.manager.create_next_segment(
            self.session_key,
        )

        self.manager.start_segment(segment["id"])

        completed = self.manager.complete_segment(
            segment["id"],
            ended_at="2030-01-01T10:05:00+00:00",
            iq_file_path="/recordings/test-segment.iq",
            file_size_bytes=1024000,
        )

        self.assertEqual(completed["status"], "completed")
        self.assertEqual(
            completed["iq_file_path"],
            "/recordings/test-segment.iq",
        )
        self.assertEqual(completed["file_size_bytes"], 1024000)

    def test_fail_segment(self):
        segment = self.manager.create_next_segment(
            self.session_key,
        )

        self.manager.start_segment(segment["id"])

        failed = self.manager.fail_segment(
            segment["id"],
            error="Synthetic SDR failure",
        )

        self.assertEqual(failed["status"], "failed")
        self.assertEqual(
            failed["error_message"],
            "Synthetic SDR failure",
        )

    def test_terminal_segment_cannot_be_started_again(self):
        segment = self.manager.create_next_segment(
            self.session_key,
        )

        self.manager.start_segment(segment["id"])
        self.manager.complete_segment(segment["id"])

        with self.assertRaises(ValueError):
            self.manager.start_segment(segment["id"])

    def test_get_segments(self):
        self.manager.create_next_segment(self.session_key)
        self.manager.create_next_segment(self.session_key)

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(len(segments), 2)
        self.assertEqual(
            [segment["segment_index"] for segment in segments],
            [1, 2],
        )

    def test_create_segment_requires_session_key(self):
        with self.assertRaises(ValueError):
            self.manager.create_next_segment("")

    def test_create_segment_rejects_unknown_session(self):
        with self.assertRaises(ValueError):
            self.manager.create_next_segment(
                "unknown-session",
            )

    def test_create_segment_rejects_failed_session(self):
        database.update_capture_session_status(
            self.session_key,
            "failed",
            error="Synthetic failure",
        )

        with self.assertRaises(ValueError):
            self.manager.create_next_segment(
                self.session_key,
            )

    def test_create_segment_rejects_completed_session(self):
        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )
        database.update_capture_session_status(
            self.session_key,
            "completed",
        )

        with self.assertRaises(ValueError):
            self.manager.create_next_segment(
                self.session_key,
            )

    def test_create_segment_rejects_cancelled_session(self):
        database.update_capture_session_status(
            self.session_key,
            "cancelled",
        )

        with self.assertRaises(ValueError):
            self.manager.create_next_segment(
                self.session_key,
            )

    def test_create_segment_rejects_expired_session(self):
        database.update_capture_session_status(
            self.session_key,
            "expired",
        )

        with self.assertRaises(ValueError):
            self.manager.create_next_segment(
                self.session_key,
            )

    def test_failed_segment_is_preserved_when_retrying(self):
        first = self.manager.create_next_segment(
            self.session_key,
        )

        self.manager.start_segment(first["id"])

        failed = self.manager.fail_segment(
            first["id"],
            error="Synthetic SDR failure",
            iq_file_path="/recordings/partial-segment-1.iq",
            file_size_bytes=512000,
        )

        second = self.manager.create_next_segment(
            self.session_key,
        )

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(len(segments), 2)
        self.assertEqual(first["segment_index"], 1)
        self.assertEqual(second["segment_index"], 2)

        self.assertEqual(failed["status"], "failed")
        self.assertEqual(
            segments[0]["iq_file_path"],
            "/recordings/partial-segment-1.iq",
        )
        self.assertEqual(segments[0]["file_size_bytes"], 512000)
        self.assertEqual(segments[1]["status"], "planned")

    def test_planned_segment_cannot_be_completed_directly(self):
        segment = self.manager.create_next_segment(
            self.session_key,
        )

        with self.assertRaises(ValueError):
            self.manager.complete_segment(segment["id"])

    def test_create_segment_accepts_waiting_session(self):
        updated = database.update_capture_session_status(
            self.session_key,
            "waiting",
        )

        self.assertTrue(updated)

        segment = self.manager.create_next_segment(
            self.session_key,
        )

        self.assertEqual(segment["status"], "planned")

if __name__ == "__main__":
    unittest.main()
