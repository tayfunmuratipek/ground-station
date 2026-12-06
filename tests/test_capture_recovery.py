import sqlite3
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

    def test_expired_recovery_cancels_planned_segments(self):
        expired_session = dict(self.session)
        expired_session["end_at"] = (
            self.now - timedelta(minutes=1)
        ).isoformat()

        session_key = "expired-planned-segment-session"

        database.create_capture_session(
            expired_session,
            session_key,
        )

        database.update_capture_session_status(
            session_key,
            "capturing",
        )

        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
            metadata={
                "planned_start_at": expired_session["start_at"],
                "planned_end_at": expired_session["end_at"],
            },
        )

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        session = database.get_capture_session(session_key)
        segment = database.get_capture_segment(segment_id)

        self.assertEqual(recovered, 1)
        self.assertEqual(session["status"], "failed")
        self.assertIsNone(session["next_retry_at"])
        self.assertEqual(segment["status"], "cancelled")
        self.assertIsNotNone(segment["ended_at"])

    def test_exhausted_recovery_cancels_planned_segments(self):
        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET attempts = max_attempts
                WHERE session_key = ?
            """, (self.session_key,))

        segment_id = database.create_capture_segment(
            self.session_key,
            segment_index=1,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        session = database.get_capture_session(
            self.session_key,
        )

        segment = database.get_capture_segment(segment_id)

        self.assertEqual(recovered, 1)
        self.assertEqual(session["status"], "failed")
        self.assertIsNone(session["next_retry_at"])
        self.assertEqual(segment["status"], "cancelled")
        self.assertIsNotNone(segment["ended_at"])

    def test_retryable_recovery_preserves_planned_segments(self):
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

        segment_before = database.get_capture_segment(
            segment_id,
        )

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        session = database.get_capture_session(
            self.session_key,
        )

        segment_after = database.get_capture_segment(
            segment_id,
        )

        self.assertEqual(recovered, 1)
        self.assertEqual(session["status"], "failed")
        self.assertIsNotNone(session["next_retry_at"])
        self.assertEqual(segment_after["status"], "planned")
        self.assertEqual(segment_before, segment_after)

    def test_terminal_recovery_preserves_completed_segments(self):
        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET attempts = max_attempts
                WHERE session_key = ?
            """, (self.session_key,))

        completed_id = database.create_capture_segment(
            self.session_key,
            segment_index=1,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        planned_id = database.create_capture_segment(
            self.session_key,
            segment_index=2,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        database.update_capture_segment_status(
            completed_id,
            "recording",
        )

        database.update_capture_segment_status(
            completed_id,
            "completed",
        )

        completed_before = database.get_capture_segment(
            completed_id,
        )

        first_recovery = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        second_recovery = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        completed_after = database.get_capture_segment(
            completed_id,
        )

        planned_after = database.get_capture_segment(
            planned_id,
        )

        self.assertEqual(first_recovery, 1)
        self.assertEqual(second_recovery, 0)
        self.assertEqual(completed_before, completed_after)
        self.assertEqual(completed_after["status"], "completed")
        self.assertEqual(planned_after["status"], "cancelled")

    def _assert_recovery_retry_boundary(
        self,
        remaining_seconds,
        expect_retry,
    ):
        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET planned_end_at = ?
                WHERE session_key = ?
            """, (
                (
                    self.now + timedelta(
                        seconds=remaining_seconds,
                    )
                ).isoformat(),
                self.session_key,
            ))

        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        segment_id = database.create_capture_segment(
            self.session_key,
            segment_index=1,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": (
                    self.now + timedelta(
                        seconds=remaining_seconds,
                    )
                ).isoformat(),
            },
        )

        before = database.get_capture_session(
            self.session_key,
        )

        self.assertEqual(before["attempts"], 1)

        recovered = database.recover_interrupted_capture_sessions(
            now=self.now,
        )

        session = database.get_capture_session(
            self.session_key,
        )

        segment = database.get_capture_segment(
            segment_id,
        )

        self.assertEqual(recovered, 1)
        self.assertEqual(session["status"], "failed")
        self.assertEqual(session["attempts"], 1)

        if expect_retry:
            expected_retry = (
                self.now + timedelta(seconds=30)
            ).isoformat()

            self.assertEqual(
                session["next_retry_at"],
                expected_retry,
            )

            self.assertEqual(
                segment["status"],
                "planned",
            )

            self.assertIsNone(segment["ended_at"])

        else:
            self.assertIsNone(session["next_retry_at"])

            self.assertEqual(
                segment["status"],
                "cancelled",
            )

            self.assertIsNotNone(segment["ended_at"])

    def test_recovery_retry_before_session_end(self):
        self._assert_recovery_retry_boundary(
            remaining_seconds=31,
            expect_retry=True,
        )

    def test_recovery_retry_exactly_at_session_end(self):
        self._assert_recovery_retry_boundary(
            remaining_seconds=30,
            expect_retry=False,
        )

    def test_recovery_retry_after_session_end(self):
        self._assert_recovery_retry_boundary(
            remaining_seconds=29,
            expect_retry=False,
        )

    def test_recovery_rolls_back_on_session_update_error(self):
        database.update_capture_session_status(
            self.session_key,
            "capturing",
        )

        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET attempts = max_attempts
                WHERE session_key = ?
            """, (self.session_key,))

        planned_id = database.create_capture_segment(
            self.session_key,
            segment_index=1,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        recording_id = database.create_capture_segment(
            self.session_key,
            segment_index=2,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
            },
        )

        database.update_capture_segment_status(
            recording_id,
            "recording",
        )

        session_before = database.get_capture_session(
            self.session_key,
        )

        planned_before = database.get_capture_segment(
            planned_id,
        )

        recording_before = database.get_capture_segment(
            recording_id,
        )

        with database.get_connection() as connection:
            connection.execute("""
                CREATE TRIGGER reject_recovery_update
                BEFORE UPDATE OF status ON capture_sessions
                WHEN OLD.status = 'capturing'
                 AND NEW.status = 'failed'
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated recovery database error'
                    );
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            database.recover_interrupted_capture_sessions(
                now=self.now,
            )

        session_after = database.get_capture_session(
            self.session_key,
        )

        planned_after = database.get_capture_segment(
            planned_id,
        )

        recording_after = database.get_capture_segment(
            recording_id,
        )

        self.assertEqual(session_before, session_after)
        self.assertEqual(planned_before, planned_after)
        self.assertEqual(recording_before, recording_after)

        self.assertEqual(session_after["status"], "capturing")
        self.assertEqual(planned_after["status"], "planned")
        self.assertEqual(recording_after["status"], "recording")

    def _create_reconciliation_fixture(
        self,
        status,
        retry_at=None,
        exhausted=False,
        expired=False,
    ):
        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET status = 'planned',
                    next_retry_at = NULL,
                    attempts = 0,
                    started_at = NULL,
                    ended_at = NULL,
                    planned_end_at = ?
                WHERE session_key = ?
            """, (
                self.session["end_at"],
                self.session_key,
            ))
        segment_ids = {}

        for index, segment_status in enumerate(
            ("planned", "recording", "completed"),
            start=1,
        ):
            segment_id = database.create_capture_segment(
                self.session_key,
                segment_index=index,
                metadata={
                    "planned_start_at": self.session["start_at"],
                    "planned_end_at": self.session["end_at"],
                },
            )

            if segment_status in ("recording", "completed"):
                database.update_capture_segment_status(
                    segment_id,
                    "recording",
                    started_at=self.now.isoformat(),
                )

            if segment_status == "completed":
                database.update_capture_segment_status(
                    segment_id,
                    "completed",
                    ended_at=self.now.isoformat(),
                )

            segment_ids[segment_status] = segment_id

        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET status = ?,
                    next_retry_at = ?,
                    attempts = CASE
                        WHEN ? THEN max_attempts
                        ELSE 1
                    END,
                    planned_end_at = ?
                WHERE session_key = ?
            """, (
                status,
                retry_at,
                int(exhausted),
                (
                    self.now - timedelta(seconds=1)
                ).isoformat()
                if expired
                else self.session["end_at"],
                self.session_key,
            ))

        return segment_ids

    def test_reconciliation_closes_terminal_session_segments(self):
        for status in ("failed", "cancelled", "expired"):
            with self.subTest(status=status):
                ids = self._create_reconciliation_fixture(
                    status,
                )

                completed_before = database.get_capture_segment(
                    ids["completed"],
                )

                result = database.reconcile_capture_segments(
                    now=self.now,
                )

                self.assertEqual(result, {
                    "retries_cleared": 0,
                    "segments_cancelled": 1,
                    "segments_failed": 1,
                })

                planned = database.get_capture_segment(
                    ids["planned"],
                )

                recording = database.get_capture_segment(
                    ids["recording"],
                )

                completed = database.get_capture_segment(
                    ids["completed"],
                )

                self.assertEqual(planned["status"], "cancelled")
                self.assertEqual(recording["status"], "failed")
                self.assertIsNotNone(planned["ended_at"])
                self.assertIsNotNone(recording["ended_at"])
                self.assertEqual(completed_before, completed)

                self.assertEqual(
                    database.get_capture_session(
                        self.session_key,
                    )["status"],
                    status,
                )

                repeated = database.reconcile_capture_segments(
                    now=self.now,
                )

                self.assertEqual(repeated, {
                    "retries_cleared": 0,
                    "segments_cancelled": 0,
                    "segments_failed": 0,
                })

                with database.get_connection() as connection:
                    connection.execute("""
                        DELETE FROM capture_segments
                        WHERE capture_session_key = ?
                    """, (self.session_key,))

    def test_reconciliation_preserves_valid_retry(self):
        retry_at = (
            self.now + timedelta(seconds=30)
        ).isoformat()

        ids = self._create_reconciliation_fixture(
            "failed",
            retry_at=retry_at,
        )

        planned_before = database.get_capture_segment(
            ids["planned"],
        )

        completed_before = database.get_capture_segment(
            ids["completed"],
        )

        result = database.reconcile_capture_segments(
            now=self.now,
        )

        self.assertEqual(result, {
            "retries_cleared": 0,
            "segments_cancelled": 0,
            "segments_failed": 1,
        })

        self.assertEqual(
            database.get_capture_session(
                self.session_key,
            )["next_retry_at"],
            retry_at,
        )

        self.assertEqual(
            database.get_capture_segment(ids["planned"]),
            planned_before,
        )

        self.assertEqual(
            database.get_capture_segment(ids["completed"]),
            completed_before,
        )

        self.assertEqual(
            database.get_capture_segment(
                ids["recording"],
            )["status"],
            "failed",
        )

    def test_reconciliation_clears_invalid_retries(self):
        valid_retry = (
            self.now + timedelta(seconds=30)
        ).isoformat()

        for retry_at, exhausted, expired in (
            (valid_retry, True, False),
            (valid_retry, False, True),
            (self.session["end_at"], False, False),
            (
                (
                    self.now + timedelta(hours=1)
                ).isoformat(),
                False,
                False,
            ),
        ):
            with self.subTest(
                retry_at=retry_at,
                exhausted=exhausted,
                expired=expired,
            ):
                ids = self._create_reconciliation_fixture(
                    "failed",
                    retry_at=retry_at,
                    exhausted=exhausted,
                    expired=expired,
                )

                completed_before = database.get_capture_segment(
                    ids["completed"],
                )

                result = database.reconcile_capture_segments(
                    now=self.now,
                )

                self.assertEqual(result, {
                    "retries_cleared": 1,
                    "segments_cancelled": 1,
                    "segments_failed": 1,
                })

                self.assertIsNone(
                    database.get_capture_session(
                        self.session_key,
                    )["next_retry_at"]
                )

                self.assertEqual(
                    database.get_capture_segment(
                        ids["planned"],
                    )["status"],
                    "cancelled",
                )

                self.assertEqual(
                    database.get_capture_segment(
                        ids["recording"],
                    )["status"],
                    "failed",
                )

                self.assertEqual(
                    database.get_capture_segment(
                        ids["completed"],
                    ),
                    completed_before,
                )

                with database.get_connection() as connection:
                    connection.execute("""
                        DELETE FROM capture_segments
                        WHERE capture_session_key = ?
                    """, (self.session_key,))

    def test_reconciliation_preserves_active_sessions(self):
        for status in ("planned", "waiting", "capturing"):
            with self.subTest(status=status):
                self._create_reconciliation_fixture(status)

                session_before = database.get_capture_session(
                    self.session_key,
                )

                segments_before = database.get_capture_segments(
                    self.session_key,
                )

                result = database.reconcile_capture_segments(
                    now=self.now,
                )

                self.assertEqual(result, {
                    "retries_cleared": 0,
                    "segments_cancelled": 0,
                    "segments_failed": 0,
                })

                self.assertEqual(
                    database.get_capture_session(
                        self.session_key,
                    ),
                    session_before,
                )

                self.assertEqual(
                    database.get_capture_segments(
                        self.session_key,
                    ),
                    segments_before,
                )

                with database.get_connection() as connection:
                    connection.execute("""
                        DELETE FROM capture_segments
                        WHERE capture_session_key = ?
                    """, (self.session_key,))

    def test_reconciliation_rolls_back_all_changes_on_error(self):
        retry_at = (
            self.now + timedelta(seconds=30)
        ).isoformat()

        self._create_reconciliation_fixture(
            "failed",
            retry_at=retry_at,
            exhausted=True,
        )

        session_before = database.get_capture_session(
            self.session_key,
        )

        segments_before = database.get_capture_segments(
            self.session_key,
        )

        self.assertIsNotNone(
            session_before["next_retry_at"]
        )

        self.assertEqual(
            [segment["status"] for segment in segments_before],
            ["planned", "recording", "completed"],
        )

        with database.get_connection() as connection:
            connection.execute("""
                CREATE TRIGGER reject_reconciliation_update
                BEFORE UPDATE OF status ON capture_segments
                WHEN OLD.status = 'recording'
                 AND NEW.status = 'failed'
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated reconciliation database error'
                    );
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            database.reconcile_capture_segments(
                now=self.now,
            )

        session_after = database.get_capture_session(
            self.session_key,
        )

        segments_after = database.get_capture_segments(
            self.session_key,
        )

        self.assertEqual(session_before, session_after)
        self.assertEqual(segments_before, segments_after)

if __name__ == "__main__":
    unittest.main()
