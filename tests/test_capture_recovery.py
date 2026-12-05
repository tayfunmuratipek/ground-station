import tempfile
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import database


class TestCaptureRecovery(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = (
            Path(self.temp_dir.name) / "recovery_test.db"
        )

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.database_path,
        )
        self.database_patch.start()

        database.initialize_database()

        self.now = datetime(
            2026, 12, 5, 15, 0, 0,
            tzinfo=timezone.utc,
        )

        self.session_key = "interrupted-capture-session"

        self.session = {
            "start_at": (
                self.now - timedelta(minutes=2)
            ).isoformat(),
            "end_at": (
                self.now + timedelta(minutes=10)
            ).isoformat(),
            "center_frequency_hz": 145800000,
            "low_hz": 145800000,
            "high_hz": 145800000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [],
        }

        database.create_capture_session(
            self.session,
            self.session_key,
        )

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_interrupted_recording_is_failed_and_retry_is_scheduled(self):
        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        segment_id = database.create_capture_segment(
            self.session_key,
            segment_index=1,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        database.update_capture_segment_status(
            segment_id,
            "recording",
        )

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        self.assertEqual(recovered, 1)

        session = database.get_capture_session(
            self.session_key
        )
        segment = database.get_capture_segment(
            segment_id
        )

        self.assertEqual(session["status"], "failed")
        self.assertIsNotNone(session["next_retry_at"])

        self.assertEqual(segment["status"], "failed")
        self.assertIn(
            "restart",
            segment["error_message"].lower(),
        )

    def test_recovery_preserves_completed_segments_and_is_idempotent(self):
        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        recording_segment_id = database.create_capture_segment(
            self.session_key,
            segment_index=1,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        completed_segment_id = database.create_capture_segment(
            self.session_key,
            segment_index=2,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        database.update_capture_segment_status(
            recording_segment_id,
            "recording",
        )

        database.update_capture_segment_status(
            completed_segment_id,
            "recording",
        )

        database.update_capture_segment_status(
            completed_segment_id,
            "completed",
        )

        first_recovery = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        second_recovery = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        recording_segment = database.get_capture_segment(
            recording_segment_id,
        )

        completed_segment = database.get_capture_segment(
            completed_segment_id,
        )

        self.assertEqual(first_recovery, 1)
        self.assertEqual(second_recovery, 0)
        self.assertEqual(recording_segment["status"], "failed")
        self.assertEqual(completed_segment["status"], "completed")
        self.assertEqual(
            database.get_capture_session(self.session_key)["status"],
            "failed",
        )

    def test_expired_interrupted_session_is_not_scheduled_for_retry(self):
        expired_session = dict(self.session)
        expired_session["end_at"] = (
            self.now - timedelta(minutes=1)
        ).isoformat()

        expired_session_key = "expired-interrupted-session"

        database.create_capture_session(
            expired_session,
            expired_session_key,
        )

        database.update_capture_session_status(
            expired_session_key,
            "capturing",
        )

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        session = database.get_capture_session(
            expired_session_key,
        )

        self.assertEqual(recovered, 1)
        self.assertEqual(session["status"], "failed")
        self.assertIsNone(session["next_retry_at"])

    def test_max_attempts_reached_does_not_schedule_another_retry(self):
        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE capture_sessions
                SET max_attempts = 1
                WHERE session_key = ?
                """,
                (self.session_key,),
            )

        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        session_before_recovery = database.get_capture_session(
            self.session_key,
        )

        self.assertEqual(session_before_recovery["attempts"], 1)
        self.assertEqual(session_before_recovery["max_attempts"], 1)

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        session_after_recovery = database.get_capture_session(
            self.session_key,
        )

        self.assertEqual(recovered, 1)
        self.assertEqual(session_after_recovery["status"], "failed")
        self.assertIsNone(session_after_recovery["next_retry_at"])
        self.assertEqual(session_after_recovery["attempts"], 1)

    def test_max_attempts_reached_does_not_schedule_retry(self):
        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE capture_sessions
                SET attempts = max_attempts
                WHERE session_key = ?
                """,
                (self.session_key,),
            )

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        session = database.get_capture_session(self.session_key)

        self.assertEqual(recovered, 1)
        self.assertEqual(session["status"], "failed")
        self.assertIsNone(session["next_retry_at"])

if __name__ == "__main__":
    unittest.main()
