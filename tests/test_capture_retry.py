import tempfile
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import database


class TestCaptureRetry(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "retry_test.db"

        self.patcher = patch.object(
            database, "DATABASE_PATH", self.db_path
        )
        self.patcher.start()
        database.initialize_database()

        now = datetime.now(timezone.utc)

        self.session = {
            "start_at": (now - timedelta(minutes=1)).isoformat(),
            "end_at": (now + timedelta(minutes=10)).isoformat(),
            "center_frequency_hz": 145800000,
            "low_hz": 145800000,
            "high_hz": 145800000,
            "bandwidth_hz": 2000000,
            "task_count": 1,
            "satellite_count": 1,
            "tasks": [],
        }

        self.session_key = "retry-test-session"
        database.create_capture_session(
            self.session, self.session_key
        )
        database.update_capture_session_status(
            self.session_key, "capturing"
        )
        database.update_capture_session_status(
            self.session_key, "failed", error="Test failure"
        )

    def tearDown(self):
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_retry_is_scheduled_and_claimed(self):
        self.assertTrue(
            database.schedule_capture_retry(self.session_key)
        )

        stored = database.get_capture_session(self.session_key)
        self.assertIsNotNone(stored["next_retry_at"])

        retry_at = datetime.fromisoformat(
            stored["next_retry_at"]
        )

        retryable = database.get_retryable_capture_sessions(
            now=retry_at + timedelta(seconds=1)
        )
        self.assertEqual(len(retryable), 1)

        claim_time = retry_at + timedelta(seconds=1)

        self.assertTrue(
            database.claim_capture_retry(
                self.session_key, now=claim_time
            )
        )
        self.assertFalse(
            database.claim_capture_retry(
                self.session_key, now=claim_time
            )
        )

        stored = database.get_capture_session(self.session_key)
        self.assertEqual(stored["status"], "planned")
        self.assertEqual(stored["attempts"], 1)
        self.assertIsNone(stored["next_retry_at"])

    def test_retry_is_rejected_after_max_attempts(self):
        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE capture_sessions
                SET attempts = max_attempts
                WHERE session_key = ?
                """,
                (self.session_key,),
            )
            connection.commit()

        self.assertFalse(
            database.schedule_capture_retry(self.session_key)
        )

    def test_retry_is_rejected_after_session_expiry(self):
        expired = (
            datetime.now(timezone.utc) - timedelta(minutes=1)
        ).isoformat()

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE capture_sessions
                SET planned_end_at = ?
                WHERE session_key = ?
                """,
                (expired, self.session_key),
            )
            connection.commit()

        self.assertFalse(
            database.schedule_capture_retry(self.session_key)
        )

    def test_retry_cannot_be_scheduled_twice(self):
        self.assertTrue(
            database.schedule_capture_retry(self.session_key)
        )
        self.assertFalse(
            database.schedule_capture_retry(self.session_key)
        )

    def test_first_retry_delay_is_30_seconds(self):
        before = datetime.now(timezone.utc)

        self.assertTrue(
            database.schedule_capture_retry(self.session_key)
        )

        stored = database.get_capture_session(self.session_key)
        retry_at = datetime.fromisoformat(stored["next_retry_at"])
        delay = (retry_at - before).total_seconds()

        self.assertGreaterEqual(delay, 29)
        self.assertLessEqual(delay, 31)

    def test_second_retry_delay_is_120_seconds(self):
        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE capture_sessions
                SET attempts = 2
                WHERE session_key = ?
                """,
                (self.session_key,),
            )
            connection.commit()

        before = datetime.now(timezone.utc)

        self.assertTrue(
            database.schedule_capture_retry(self.session_key)
        )

        stored = database.get_capture_session(self.session_key)
        retry_at = datetime.fromisoformat(stored["next_retry_at"])
        delay = (retry_at - before).total_seconds()

        self.assertGreaterEqual(delay, 119)
        self.assertLessEqual(delay, 121)

    def test_retry_cannot_be_claimed_before_retry_time(self):
        self.assertTrue(
            database.schedule_capture_retry(self.session_key)
        )
        self.assertFalse(
            database.claim_capture_retry(
                self.session_key,
                now=datetime.now(timezone.utc),
            )
        )

if __name__ == "__main__":
    unittest.main()
