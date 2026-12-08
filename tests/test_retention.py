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

    def test_only_old_fileless_dry_run_segments_are_deleted(self):
        self._insert_session("dry_run")
        self._insert_segment("dry_run")
        self._insert_session("dry_run_with_file")
        self._insert_segment("dry_run_with_file", iq_file_path="/keep.iq")
        with database.get_connection() as connection:
            connection.execute("""
                UPDATE capture_segments
                SET status = 'completed', metadata = '{"capture_mode":"dry_run"}'
            """)

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(now=self.now, delete=True)
        self.assertEqual(report["deleted"]["capture_sessions"], 1)
        self.assertEqual(report["deleted"]["capture_segments"], 1)
        self.assertIsNone(database.get_capture_session("dry_run"))
        self.assertIsNotNone(database.get_capture_session("dry_run_with_file"))

    def test_completed_and_recording_segments_are_protected(self):
        for status in ("completed", "recording"):
            with self.subTest(status=status):
                session_key = f"protected_{status}"

                self._insert_session(
                    session_key,
                    status="expired",
                )
                self._insert_segment(session_key)

                with database.get_connection() as connection:
                    connection.execute(
                        """
                        UPDATE capture_segments
                        SET status = ?
                        WHERE capture_session_key = ?
                        """,
                        (status, session_key),
                    )

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        self.assertEqual(report["capture_sessions"]["protected"], 2)
        self.assertEqual(report["capture_sessions"]["safe_candidates"], 0)
        self.assertEqual(report["deleted"]["capture_sessions"], 0)
        self.assertEqual(report["deleted"]["capture_segments"], 0)
        self.assertEqual(self._counts()["sessions"], 2)
        self.assertEqual(self._counts()["segments"], 2)

    def test_sessions_with_decode_jobs_are_protected(self):
        statuses = (
            "pending",
            "processing",
            "decoded",
            "partial",
            "failed",
            "unsupported",
        )

        for status in statuses:
            session_key = f"decode_{status}"

            self._insert_session(
                session_key,
                status="expired",
            )
            self._insert_segment(session_key)

            with database.get_connection() as connection:
                segment_id = connection.execute(
                    """
                    SELECT id
                    FROM capture_segments
                    WHERE capture_session_key = ?
                    """,
                    (session_key,),
                ).fetchone()["id"]

                connection.execute(
                    """
                    INSERT INTO decode_jobs (
                        capture_segment_id,
                        capture_session_key,
                        norad_id,
                        decoder_name,
                        decoder_version,
                        status
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        segment_id,
                        session_key,
                        25544,
                        "test_decoder",
                        "1.0",
                        status,
                    ),
                )

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        self.assertEqual(report["capture_sessions"]["protected"], 6)
        self.assertEqual(report["capture_sessions"]["safe_candidates"], 0)
        self.assertEqual(report["deleted"]["capture_sessions"], 0)
        self.assertEqual(report["deleted"]["capture_segments"], 0)
        self.assertEqual(self._counts()["sessions"], 6)
        self.assertEqual(self._counts()["segments"], 6)

        with database.get_connection() as connection:
            remaining = {
                row["status"]
                for row in connection.execute(
                    "SELECT status FROM decode_jobs"
                ).fetchall()
            }

        self.assertEqual(remaining, set(statuses))

    def test_failed_session_retention_respects_retry_and_time_window(self):
        self._insert_session(
            "failed_no_retry",
            status="failed",
            attempts=1,
            max_attempts=3,
        )

        self._insert_session(
            "failed_exhausted",
            status="failed",
            attempts=3,
            max_attempts=3,
        )

        self._insert_session(
            "failed_retry_pending",
            status="failed",
            attempts=1,
            max_attempts=3,
            next_retry_at=self.now.isoformat(),
        )

        self._insert_session(
            "failed_future_window",
            status="failed",
            attempts=1,
            max_attempts=3,
        )

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE capture_sessions
                SET planned_end_at = ?
                WHERE session_key = ?
                """,
                (
                    (self.now + timedelta(minutes=10)).isoformat(),
                    "failed_future_window",
                ),
            )

        before = self._counts()

        with contextlib.redirect_stdout(io.StringIO()):
            dry_run = retention.run_retention_report(
                now=self.now,
                delete=False,
            )

        self.assertEqual(self._counts(), before)
        self.assertEqual(
            dry_run["capture_sessions"]["old_terminal"], 2
        )
        self.assertEqual(
            dry_run["capture_sessions"]["safe_candidates"], 2
        )

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        self.assertEqual(
            report["deleted"]["capture_sessions"], 2
        )

        with database.get_connection() as connection:
            remaining = {
                row["session_key"]
                for row in connection.execute(
                    "SELECT session_key FROM capture_sessions"
                ).fetchall()
            }

        self.assertEqual(
            remaining,
            {
                "failed_retry_pending",
                "failed_future_window",
            },
        )

    def test_retention_rolls_back_all_deletions_on_error(self):
        import sqlite3

        self._insert_session(
            "rollback_session",
            status="expired",
        )
        self._insert_segment("rollback_session")

        self._insert_listening_task(
            "rollback_task",
            "completed",
            self.old,
        )

        with database.get_connection() as connection:
            connection.execute(
                """
                INSERT INTO satellite_passes (
                    norad_id,
                    satellite_name,
                    rise_at,
                    set_at,
                    max_elevation_deg,
                    sources
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    25544,
                    "ISS",
                    (self.old - timedelta(minutes=10)).isoformat(),
                    self.old.isoformat(),
                    45,
                    "[]",
                ),
            )

            connection.execute(
                """
                CREATE TRIGGER test_retention_delete_failure
                BEFORE DELETE ON capture_sessions
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated retention failure'
                    );
                END
                """
            )

        before = self._counts()

        with contextlib.redirect_stdout(io.StringIO()):
            dry_run = retention.run_retention_report(
                now=self.now,
                delete=False,
            )

        self.assertEqual(
            dry_run["listening_tasks"]["total_candidates"], 1
        )
        self.assertEqual(
            dry_run["satellite_passes"]["total_candidates"], 1
        )
        self.assertEqual(
            dry_run["capture_segments"]["safe_candidates"], 1
        )
        self.assertEqual(
            dry_run["capture_sessions"]["safe_candidates"], 1
        )

        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(
                sqlite3.IntegrityError,
                "Simulated retention failure",
            ):
                retention.run_retention_report(
                    now=self.now,
                    delete=True,
                )

        self.assertEqual(self._counts(), before)

        with database.get_connection() as connection:
            connection.execute(
                "DROP TRIGGER test_retention_delete_failure"
            )

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        for table in (
            "listening_tasks",
            "satellite_passes",
            "capture_segments",
            "capture_sessions",
        ):
            self.assertEqual(report["deleted"][table], 1)

        self.assertEqual(
            self._counts(),
            {
                "sessions": 0,
                "segments": 0,
                "messages": 0,
                "tasks": 0,
                "passes": 0,
            },
        )

    def test_capture_retention_age_boundaries(self):
        policies = (
            ("expired", 1),
            ("cancelled", 1),
            ("failed", 7),
            ("completed", 30),
        )

        expected_remaining = set()

        for status, days in policies:
            cutoff = self.now - timedelta(days=days)

            cases = (
                ("older", cutoff - timedelta(seconds=1)),
                ("boundary", cutoff),
                ("newer", cutoff + timedelta(seconds=1)),
            )

            for label, ended_at in cases:
                session_key = f"{status}_{label}"

                self._insert_session(
                    session_key,
                    status=status,
                    attempts=1,
                    max_attempts=3,
                    updated_at=ended_at,
                )

                self._insert_segment(session_key)

                if label != "older":
                    expected_remaining.add(session_key)

        before = self._counts()

        self.assertEqual(before["sessions"], 12)
        self.assertEqual(before["segments"], 12)

        with contextlib.redirect_stdout(io.StringIO()):
            dry_run = retention.run_retention_report(
                now=self.now,
                delete=False,
            )

        self.assertEqual(self._counts(), before)

        self.assertEqual(
            dry_run["capture_sessions"]["old_terminal"], 4
        )
        self.assertEqual(
            dry_run["capture_sessions"]["protected"], 0
        )
        self.assertEqual(
            dry_run["capture_sessions"]["safe_candidates"], 4
        )
        self.assertEqual(
            dry_run["capture_segments"]["safe_candidates"], 4
        )

        with contextlib.redirect_stdout(io.StringIO()):
            report = retention.run_retention_report(
                now=self.now,
                delete=True,
            )

        self.assertEqual(
            report["deleted"]["capture_sessions"], 4
        )
        self.assertEqual(
            report["deleted"]["capture_segments"], 4
        )

        with database.get_connection() as connection:
            remaining_sessions = {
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
            remaining_sessions,
            expected_remaining,
        )
        self.assertEqual(
            remaining_segments,
            expected_remaining,
        )
        self.assertEqual(self._counts()["sessions"], 8)
        self.assertEqual(self._counts()["segments"], 8)

    def test_incremental_vacuum_skips_small_freelist(self):
        with database.get_connection() as connection:
            page_size = connection.execute(
                "PRAGMA page_size"
            ).fetchone()[0]

            free_pages = connection.execute(
                "PRAGMA freelist_count"
            ).fetchone()[0]

        self.assertLess(
            free_pages * page_size,
            16 * 1024 * 1024,
        )

        before = self.database_path.stat().st_size

        reclaimed = retention._reclaim_free_database_pages()

        self.assertEqual(reclaimed, 0)
        self.assertEqual(
            self.database_path.stat().st_size,
            before,
        )

    def test_incremental_vacuum_reclaims_bounded_pages(self):
        with database.get_connection() as connection:
            connection.execute("PRAGMA auto_vacuum = INCREMENTAL")
            connection.execute("VACUUM")
            self.assertEqual(
                connection.execute(
                    "PRAGMA auto_vacuum"
                ).fetchone()[0],
                2,
            )

            connection.execute(
                "CREATE TABLE vacuum_test (payload BLOB)"
            )

            connection.execute(
                """
                INSERT INTO vacuum_test (payload)
                VALUES (zeroblob(40 * 1024 * 1024))
                """
            )

            connection.execute("DROP TABLE vacuum_test")

        with database.get_connection() as connection:
            page_size = connection.execute(
                "PRAGMA page_size"
            ).fetchone()[0]

            before_pages = connection.execute(
                "PRAGMA page_count"
            ).fetchone()[0]

            before_free = connection.execute(
                "PRAGMA freelist_count"
            ).fetchone()[0]

        self.assertGreater(before_free, 4096)
        self.assertGreaterEqual(
            before_free * page_size,
            16 * 1024 * 1024,
        )

        self._insert_session("vacuum_protected")

        before_counts = self._counts()

        reclaimed = retention._reclaim_free_database_pages()

        with database.get_connection() as connection:
            after_pages = connection.execute(
                "PRAGMA page_count"
            ).fetchone()[0]

            after_free = connection.execute(
                "PRAGMA freelist_count"
            ).fetchone()[0]

            integrity = connection.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]

            violations = connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

        self.assertGreater(reclaimed, 0)
        self.assertGreater(after_free, 0)
        self.assertGreater(before_free, after_free)
        self.assertLessEqual(
            before_free - after_free,
            4096,
        )

        self.assertEqual(
            reclaimed,
            (before_pages - after_pages) * page_size,
        )

        self.assertEqual(self._counts(), before_counts)
        self.assertEqual(integrity, "ok")
        self.assertEqual(violations, [])

    def test_dry_run_never_reclaims_database_pages(self):
        self._insert_session("dry_run_session")

        before = self._counts()

        with patch.object(
            retention,
            "_reclaim_free_database_pages",
        ) as reclaim:
            with contextlib.redirect_stdout(io.StringIO()):
                retention.run_retention_report(
                    now=self.now,
                    delete=False,
                )

            reclaim.assert_not_called()

        self.assertEqual(self._counts(), before)

    def test_vacuum_failure_does_not_undo_retention(self):
        self._insert_session("vacuum_failure_session")
        self._insert_segment("vacuum_failure_session")

        with patch.object(
            retention,
            "_reclaim_free_database_pages",
            side_effect=RuntimeError(
                "Simulated vacuum failure"
            ),
        ) as reclaim:
            with self.assertLogs(
                retention.logger.name,
                level="ERROR",
            ) as logs:
                with contextlib.redirect_stdout(io.StringIO()):
                    report = retention.run_retention_report(
                        now=self.now,
                        delete=True,
                    )

            reclaim.assert_called_once_with()

        self.assertTrue(
            any(
                "Incremental vacuum failed after retention"
                in message
                for message in logs.output
            )
        )

        self.assertEqual(
            report["deleted"]["capture_sessions"], 1
        )
        self.assertEqual(
            report["deleted"]["capture_segments"], 1
        )
        self.assertEqual(self._counts()["sessions"], 0)
        self.assertEqual(self._counts()["segments"], 0)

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

    def test_capture_finalization_after_set_completes_reserved_task(self):
        self._insert_listening_task("reserved", "pending", self.old)
        self._insert_session("late", status="capturing")
        tasks = [{"task_key": "reserved"}]
        with database.get_connection() as db:
            db.execute("UPDATE capture_sessions SET metadata = ? WHERE session_key = 'late'",
                       ('{"tasks":[{"task_key":"reserved"}]}',))
        database.skip_expired_listening_tasks(self.now)
        database.complete_capture_session_with_tasks("late", tasks)
        with database.get_connection() as db:
            self.assertEqual(db.execute("SELECT status FROM listening_tasks").fetchone()[0],
                             "completed")

    def test_expired_unowned_active_task_becomes_failed(self):
        self._insert_listening_task("orphan", "active", self.old)
        database.skip_expired_listening_tasks(self.now)
        with database.get_connection() as db:
            self.assertEqual(db.execute("SELECT status FROM listening_tasks").fetchone()[0],
                             "failed")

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
