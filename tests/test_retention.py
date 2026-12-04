
import contextlib
import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import database, retention


class RetentionTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "retention_test.db"

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.database_path,
        )
        self.database_patch.start()
        database.initialize_database()

        self.now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
        self.old = self.now - timedelta(days=40)
        self.fresh = self.now - timedelta(days=2)

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def _insert_session(
        self,
        session_key,
        status="completed",
        *,
        iq_file_path=None,
        attempts=0,
        max_attempts=3,
        next_retry_at=None,
        updated_at=None,
    ):
        updated_at = updated_at or self.old
        planned_start = self.old
        planned_end = self.old + timedelta(minutes=10)

        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO capture_sessions (
                    session_key, status,
                    planned_start_at, planned_end_at,
                    center_frequency_hz, low_hz, high_hz,
                    bandwidth_hz, iq_file_path,
                    created_at, updated_at, ended_at,
                    attempts, max_attempts, next_retry_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_key,
                    status,
                    planned_start.isoformat(),
                    planned_end.isoformat(),
                    145800000,
                    145700000,
                    145900000,
                    200000,
                    iq_file_path,
                    self.old.isoformat(),
                    updated_at.isoformat(),
                    updated_at.isoformat(),
                    attempts,
                    max_attempts,
                    next_retry_at,
                ),
            )

    def _insert_segment(self, session_key, iq_file_path=None):
        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO capture_segments (
                    capture_session_key, iq_file_path
                )
                VALUES (?, ?)
                """,
                (session_key, iq_file_path),
            )

    def _insert_listening_task(self, task_key, status, set_at):
        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO listening_tasks (
                    task_key, norad_id, satellite_name,
                    rise_at, set_at, low_hz, high_hz,
                    center_frequency_hz, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_key,
                    25544,
                    "ISS",
                    (self.old - timedelta(minutes=10)).isoformat(),
                    set_at.isoformat(),
                    145700000,
                    145900000,
                    145800000,
                    status,
                ),
            )

    def _counts(self):
        with database.get_connection() as connection:
            return {
                "sessions": connection.execute(
                    "SELECT COUNT(*) FROM capture_sessions"
                ).fetchone()[0],
                "segments": connection.execute(
                    "SELECT COUNT(*) FROM capture_segments"
                ).fetchone()[0],
                "messages": connection.execute(
                    "SELECT COUNT(*) FROM messages"
                ).fetchone()[0],
                "tasks": connection.execute(
                    "SELECT COUNT(*) FROM listening_tasks"
                ).fetchone()[0],
                "passes": connection.execute(
                    "SELECT COUNT(*) FROM satellite_passes"
                ).fetchone()[0],
            }

    def test_dry_run_reports_candidates_without_deleting_records(self):
        self._insert_session("safe_session")
        self._insert_segment("safe_session")
        self._insert_listening_task("old_completed", "completed", self.old)

        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO satellite_passes (
                    norad_id, satellite_name, rise_at, set_at,
                    max_elevation_deg, sources
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    25544, "ISS",
                    self.old.isoformat(),
                    self.old.isoformat(),
                    45, "[]",
                ),
            )

        before = self._counts()

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(
                now=self.now,
                delete=False,
            )

        after = self._counts()

        self.assertEqual(before, after)
        self.assertEqual(report["capture_sessions"]["safe_candidates"], 1)
        self.assertEqual(report["capture_segments"]["safe_candidates"], 1)
        self.assertEqual(report["listening_tasks"]["total_candidates"], 1)
        self.assertEqual(report["satellite_passes"]["total_candidates"], 1)
        self.assertEqual(report["mode"], "DRY RUN - READ ONLY")

    def test_delete_removes_only_safe_terminal_sessions_and_segments(self):
        self._insert_session("safe_completed")
        self._insert_segment("safe_completed")

        self._insert_session(
            "safe_failed",
            status="failed",
            attempts=3,
            max_attempts=3,
        )

        self._insert_session(
            "session_iq",
            iq_file_path="/iq/session.cu8",
        )

        self._insert_session("segment_iq")
        self._insert_segment("segment_iq", "/iq/segment.cu8")

        self._insert_session("message_link")
        self._insert_segment("message_link")

        self._insert_session(
            "retry_pending",
            status="failed",
            attempts=1,
            next_retry_at=(self.now - timedelta(days=1)).isoformat(),
        )

        self._insert_session("active", status="capturing")
        self._insert_session("fresh", updated_at=self.fresh)

        with database.get_connection() as connection:
            segment_id = connection.execute(
                """
                SELECT id FROM capture_segments
                WHERE capture_session_key = ?
                """,
                ("message_link",),
            ).fetchone()["id"]

            connection.execute(
                """
                INSERT INTO messages (
                    captured_at, capture_segment_id
                )
                VALUES (?, ?)
                """,
                (self.old.isoformat(), segment_id),
            )

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        with database.get_connection() as connection:
            remaining = {
                row["session_key"]
                for row in connection.execute(
                    "SELECT session_key FROM capture_sessions"
                ).fetchall()
            }

            remaining_segments = {
                row["capture_session_key"]
                for row in connection.execute(
                    "SELECT capture_session_key FROM capture_segments"
                ).fetchall()
            }

        self.assertEqual(
            remaining,
            {
                "session_iq",
                "segment_iq",
                "message_link",
                "retry_pending",
                "active",
                "fresh",
            },
        )

        self.assertEqual(
            remaining_segments,
            {"segment_iq", "message_link"},
        )

        self.assertEqual(report["deleted"]["capture_sessions"], 2)
        self.assertEqual(report["deleted"]["capture_segments"], 1)
        self.assertEqual(report["capture_sessions"]["protected"], 3)

    def test_old_pass_with_pending_task_is_protected(self):
        pass_rise = self.old - timedelta(minutes=10)
        pass_set = self.old

        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO satellite_passes (
                    norad_id,
                    satellite_name,
                    rise_at,
                    set_at,
                    max_elevation_deg
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    25544,
                    "ISS",
                    pass_rise.isoformat(),
                    pass_set.isoformat(),
                    45.0,
                ),
            )

        self._insert_listening_task(
            "pending_pass",
            "pending",
            self.old,
        )

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE listening_tasks
                SET rise_at = ?, set_at = ?
                WHERE task_key = ?
                """,
                (
                    pass_rise.isoformat(),
                    pass_set.isoformat(),
                    "pending_pass",
                ),
            )

        report = retention.run_retention_report(now=self.now, delete=True)

        with database.get_connection() as connection:
            remaining = connection.execute(
                "SELECT COUNT(*) FROM satellite_passes"
            ).fetchone()[0]

        self.assertEqual(remaining, 1)
        self.assertEqual(report["satellite_passes"]["protected"], 1)
        self.assertEqual(report["satellite_passes"]["total_candidates"], 0)
        self.assertEqual(report["deleted"]["satellite_passes"], 0)

    def test_old_pass_with_active_task_is_protected(self):
        pass_rise = self.old - timedelta(minutes=10)
        pass_set = self.old

        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO satellite_passes (
                    norad_id,
                    satellite_name,
                    rise_at,
                    set_at,
                    max_elevation_deg
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    25544,
                    "ISS",
                    pass_rise.isoformat(),
                    pass_set.isoformat(),
                    45.0,
                ),
            )

        self._insert_listening_task(
            "active_pass",
            "active",
            self.old,
        )

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE listening_tasks
                SET rise_at = ?, set_at = ?
                WHERE task_key = ?
                """,
                (
                    pass_rise.isoformat(),
                    pass_set.isoformat(),
                    "active_pass",
                ),
            )

        report = retention.run_retention_report(now=self.now, delete=True)

        with database.get_connection() as connection:
            remaining = connection.execute(
                "SELECT COUNT(*) FROM satellite_passes"
            ).fetchone()[0]

        self.assertEqual(remaining, 1)
        self.assertEqual(report["satellite_passes"]["protected"], 1)
        self.assertEqual(report["satellite_passes"]["total_candidates"], 0)
        self.assertEqual(report["deleted"]["satellite_passes"], 0)

    def test_messages_and_iq_files_are_never_deleted(self):
        self._insert_session(
            "session_iq",
            iq_file_path="/iq/keep.cu8",
        )
        self._insert_session("message_session")

        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO messages (
                    captured_at, capture_session_key, raw_file_path
                )
                VALUES (?, ?, ?)
                """,
                (
                    self.old.isoformat(),
                    "message_session",
                    "/iq/message.cu8",
                ),
            )

        with contextlib.redirect_stdout(io.StringIO()):
            retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        counts = self._counts()

        self.assertEqual(counts["sessions"], 2)
        self.assertEqual(counts["messages"], 1)

    def test_expired_pending_task_linked_to_active_session_is_protected(self):
        self._insert_listening_task(
            "protected_pending",
            "pending",
            self.old,
        )
        self._insert_listening_task(
            "expired_pending",
            "pending",
            self.old,
        )
        self._insert_session(
            "active_session",
            status="capturing",
        )

        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_sessions
                SET
                    planned_end_at = ?,
                    metadata = ?
                WHERE session_key = ?
            """, (
                (self.now + timedelta(minutes=10)).isoformat(),
                '{"tasks": [{"task_key": "protected_pending"}]}',
                "active_session",
            ))

        skipped = database.skip_expired_listening_tasks(
            now=self.now,
        )

        with database.get_connection() as connection:
            statuses = {
                row["task_key"]: row["status"]
                for row in connection.execute("""
                    SELECT task_key, status
                    FROM listening_tasks
                """).fetchall()
            }

        self.assertEqual(skipped, 1)
        self.assertEqual(statuses["protected_pending"], "pending")
        self.assertEqual(statuses["expired_pending"], "skipped")

    def test_terminal_listening_tasks_are_deleted_but_pending_and_active_remain(self):
        self._insert_listening_task("completed", "completed", self.old)
        self._insert_listening_task("failed", "failed", self.old)
        self._insert_listening_task("skipped", "skipped", self.old)
        self._insert_listening_task("pending", "pending", self.old)
        self._insert_listening_task("active", "active", self.old)
        self._insert_listening_task(
            "fresh_completed",
            "completed",
            self.fresh,
        )

        with contextlib.redirect_stdout(io.StringIO()):
            retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        with database.get_connection() as connection:
            remaining = {
                row["task_key"]
                for row in connection.execute(
                    "SELECT task_key FROM listening_tasks"
                ).fetchall()
            }

        self.assertEqual(
            remaining,
            {"pending", "active", "fresh_completed"},
        )


if __name__ == "__main__":
    unittest.main()
