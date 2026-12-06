import sqlite3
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

    def test_expired_failed_segments_are_cancelled_when_no_retryable_segments_remain(self):
        now = datetime.now(timezone.utc)
        expired_end = now - timedelta(minutes=1)

        metadata = (
            '{"planned_end_at": "'
            + expired_end.isoformat()
            + '"}'
        )

        with database.get_connection() as connection:
            connection.execute("""
                INSERT INTO capture_segments (
                    capture_session_key,
                    segment_index,
                    status,
                    error_message,
                    metadata
                )
                VALUES (?, 1, 'failed', ?, ?)
            """, (
                self.session_key,
                "Simulated capture failure",
                metadata,
            ))
            connection.commit()

        self.assertTrue(
            database.schedule_capture_retry(
                self.session_key,
                now=now,
            )
        )

        stored = database.get_capture_session(self.session_key)
        retry_at = datetime.fromisoformat(
            stored["next_retry_at"]
        )

        claim_time = retry_at + timedelta(seconds=1)

        self.assertFalse(
            database.claim_capture_retry(
                self.session_key,
                now=claim_time,
            )
        )

        stored = database.get_capture_session(self.session_key)
        self.assertEqual(stored["status"], "failed")

        segments = database.get_capture_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "cancelled")
        self.assertIsNotNone(segments[0]["ended_at"])
        self.assertEqual(
            segments[0]["error_message"],
            "Capture segment time window expired before retry could start.",
        )
        self.assertIsNone(stored["next_retry_at"])

        self.assertEqual(
            database.get_retryable_capture_sessions(
                now=claim_time,
            ),
            [],
        )

        self.assertFalse(
            database.claim_capture_retry(
                self.session_key,
                now=claim_time,
            )
        )

        self.assertEqual(
            database.get_capture_segments(
                self.session_key,
            ),
            segments,
        )

    def test_claim_retry_resets_failed_segments_only(self):
        now = datetime.now(timezone.utc)
        planned_end = now + timedelta(minutes=10)

        failed_metadata = (
            '{"planned_end_at": "'
            + planned_end.isoformat()
            + '"}'
        )

        completed_metadata = failed_metadata

        with database.get_connection() as connection:
            connection.execute("""
                INSERT INTO capture_segments (
                    capture_session_key,
                    segment_index,
                    status,
                    started_at,
                    ended_at,
                    iq_file_path,
                    file_size_bytes,
                    error_message,
                    metadata
                )
                VALUES (?, 1, 'failed', ?, ?, ?, ?, ?, ?)
            """, (
                self.session_key,
                now.isoformat(),
                now.isoformat(),
                "/tmp/failed.iq",
                1024,
                "Simulated capture failure",
                failed_metadata,
            ))

            connection.execute("""
                INSERT INTO capture_segments (
                    capture_session_key,
                    segment_index,
                    status,
                    started_at,
                    ended_at,
                    iq_file_path,
                    file_size_bytes,
                    metadata
                )
                VALUES (?, 2, 'completed', ?, ?, ?, ?, ?)
            """, (
                self.session_key,
                now.isoformat(),
                now.isoformat(),
                "/tmp/completed.iq",
                2048,
                completed_metadata,
            ))

            connection.commit()

        self.assertTrue(
            database.schedule_capture_retry(self.session_key)
        )

        stored = database.get_capture_session(self.session_key)
        retry_at = datetime.fromisoformat(
            stored["next_retry_at"]
        )

        self.assertTrue(
            database.claim_capture_retry(
                self.session_key,
                now=retry_at + timedelta(seconds=1),
            )
        )

        segments = database.get_capture_segments(
            self.session_key
        )

        failed_segment = segments[0]
        completed_segment = segments[1]

        self.assertEqual(failed_segment["status"], "planned")
        self.assertIsNone(failed_segment["started_at"])
        self.assertIsNone(failed_segment["ended_at"])
        self.assertIsNone(failed_segment["iq_file_path"])
        self.assertIsNone(failed_segment["file_size_bytes"])
        self.assertIsNone(failed_segment["error_message"])

        self.assertEqual(completed_segment["status"], "completed")
        self.assertEqual(
            completed_segment["iq_file_path"],
            "/tmp/completed.iq",
        )
        self.assertEqual(
            completed_segment["file_size_bytes"],
            2048,
        )

    def _assert_schedule_retry_boundary(
        self,
        remaining_seconds,
        expect_retry,
    ):
        now = datetime.now(timezone.utc)

        planned_end = now + timedelta(
            seconds=remaining_seconds,
        )

        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET planned_end_at = ?
                WHERE session_key = ?
            """, (
                planned_end.isoformat(),
                self.session_key,
            ))

        before = database.get_capture_session(
            self.session_key,
        )

        self.assertEqual(before["status"], "failed")
        self.assertEqual(before["attempts"], 1)
        self.assertIsNone(before["next_retry_at"])

        scheduled = database.schedule_capture_retry(
            self.session_key,
            now=now,
        )

        after = database.get_capture_session(
            self.session_key,
        )

        self.assertEqual(scheduled, expect_retry)
        self.assertEqual(after["status"], "failed")
        self.assertEqual(after["attempts"], 1)

        if expect_retry:
            expected_retry = (
                now + timedelta(seconds=30)
            ).isoformat()

            self.assertEqual(
                after["next_retry_at"],
                expected_retry,
            )

        else:
            self.assertIsNone(after["next_retry_at"])
            self.assertEqual(before, after)

    def test_schedule_retry_before_session_end(self):
        self._assert_schedule_retry_boundary(
            remaining_seconds=31,
            expect_retry=True,
        )

    def test_schedule_retry_exactly_at_session_end(self):
        self._assert_schedule_retry_boundary(
            remaining_seconds=30,
            expect_retry=False,
        )

    def test_schedule_retry_after_session_end(self):
        self._assert_schedule_retry_boundary(
            remaining_seconds=29,
            expect_retry=False,
        )

    def test_expired_failed_segment_does_not_block_future_planned_segment(self):
        now = datetime.now(timezone.utc)

        expired_end = (
            now - timedelta(seconds=10)
        ).isoformat()

        future_end = (
            now + timedelta(minutes=5)
        ).isoformat()

        with database.get_connection() as connection:
            for index, status, planned_end in (
                (1, "failed", expired_end),
                (2, "planned", future_end),
                (3, "completed", expired_end),
            ):
                metadata = (
                    '{"planned_end_at": "'
                    + planned_end
                    + '"}'
                )

                connection.execute("""
                    INSERT INTO capture_segments (
                        capture_session_key,
                        segment_index,
                        status,
                        metadata
                    )
                    VALUES (?, ?, ?, ?)
                """, (
                    self.session_key,
                    index,
                    status,
                    metadata,
                ))

        before = database.get_capture_segments(
            self.session_key,
        )

        self.assertTrue(
            database.schedule_capture_retry(
                self.session_key,
                now=now,
            )
        )

        session = database.get_capture_session(
            self.session_key,
        )

        retry_at = datetime.fromisoformat(
            session["next_retry_at"]
        )

        claim_time = retry_at + timedelta(seconds=1)

        self.assertTrue(
            database.claim_capture_retry(
                self.session_key,
                now=claim_time,
            )
        )

        session_after = database.get_capture_session(
            self.session_key,
        )

        after = database.get_capture_segments(
            self.session_key,
        )

        self.assertEqual(
            session_after["status"],
            "planned",
        )

        self.assertEqual(
            session_after["attempts"],
            1,
        )

        self.assertIsNone(
            session_after["next_retry_at"]
        )

        self.assertEqual(len(after), 3)

        self.assertEqual(
            after[0]["status"],
            "cancelled",
        )

        self.assertIsNotNone(after[0]["ended_at"])

        self.assertEqual(
            after[1]["status"],
            "planned",
        )

        self.assertEqual(before[1], after[1])

        self.assertEqual(
            after[2]["status"],
            "completed",
        )

        self.assertEqual(before[2], after[2])

        self.assertFalse(
            database.claim_capture_retry(
                self.session_key,
                now=claim_time,
            )
        )

    def test_claim_retry_rolls_back_on_segment_update_error(self):
        now = datetime.now(timezone.utc)

        planned_end = (
            now + timedelta(minutes=5)
        ).isoformat()

        metadata = (
            '{"planned_end_at": "'
            + planned_end
            + '"}'
        )

        with database.get_connection() as connection:
            connection.execute("""
                INSERT INTO capture_segments (
                    capture_session_key,
                    segment_index,
                    status,
                    metadata
                )
                VALUES (?, 1, 'failed', ?)
            """, (
                self.session_key,
                metadata,
            ))

        self.assertTrue(
            database.schedule_capture_retry(
                self.session_key,
                now=now,
            )
        )

        session_before = database.get_capture_session(
            self.session_key,
        )

        segments_before = database.get_capture_segments(
            self.session_key,
        )

        claim_time = datetime.fromisoformat(
            session_before["next_retry_at"]
        ) + timedelta(seconds=1)

        with database.get_connection() as connection:
            connection.execute("""
                CREATE TRIGGER reject_retry_segment_update
                BEFORE UPDATE OF status ON capture_segments
                WHEN OLD.status = 'failed'
                 AND NEW.status = 'planned'
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated retry database error'
                    );
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            database.claim_capture_retry(
                self.session_key,
                now=claim_time,
            )

        session_after = database.get_capture_session(
            self.session_key,
        )

        segments_after = database.get_capture_segments(
            self.session_key,
        )

        self.assertEqual(session_before, session_after)
        self.assertEqual(segments_before, segments_after)

        self.assertEqual(session_after["status"], "failed")
        self.assertIsNotNone(session_after["next_retry_at"])
        self.assertEqual(segments_after[0]["status"], "failed")

if __name__ == "__main__":
    unittest.main()
