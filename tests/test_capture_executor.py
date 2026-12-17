import unittest

from app.capture_executor import CaptureExecutor


class TestCaptureExecutor(unittest.TestCase):

    def test_execute_once_reconciles_after_execution(self):
        from datetime import datetime, timezone
        from unittest.mock import Mock, patch

        now = datetime.now(timezone.utc)

        executor = CaptureExecutor(dry_run=True)

        reconciliation = {
            "retries_cleared": 1,
            "segments_cancelled": 2,
            "segments_failed": 3,
        }

        calls = Mock()

        with patch.object(
            executor,
            "_execute_once",
            return_value={"status": "idle"},
        ) as execution, patch(
            "app.capture_executor.reconcile_capture_segments",
            return_value=reconciliation,
        ) as reconcile:

            calls.attach_mock(execution, "execution")
            calls.attach_mock(reconcile, "reconcile")

            result = executor.execute_once(now=now)

            from unittest.mock import call

            self.assertEqual(
                calls.mock_calls,
                [
                    call.execution(now=now, use_wall_clock=False),
                    call.reconcile(now=now),
                ],
            )

        self.assertEqual(result["status"], "idle")
        self.assertEqual(
            result["reconciliation"],
            reconciliation,
        )

    def test_execute_once_skips_reconciliation_on_error(self):
        from datetime import datetime, timezone
        from unittest.mock import patch

        now = datetime.now(timezone.utc)

        executor = CaptureExecutor(dry_run=True)

        with patch.object(
            executor,
            "_execute_once",
            side_effect=RuntimeError(
                "Simulated executor error"
            ),
        ), patch(
            "app.capture_executor.reconcile_capture_segments",
        ) as reconcile:

            with self.assertRaisesRegex(
                RuntimeError,
                "Simulated executor error",
            ):
                executor.execute_once(now=now)

            reconcile.assert_not_called()

    def make_session(self, transmitters):
        return {
            "start_at": "2026-12-01T12:00:00+00:00",
            "end_at": "2026-12-01T12:10:00+00:00",
            "center_frequency_hz": 145_800_000,
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
            "tasks": [
                {
                    "norad_id": 10001,
                    "rise_at": "2026-12-01T12:00:00+00:00",
                    "set_at": "2026-12-01T12:10:00+00:00",
                    "low_hz": 145_800_000,
                    "high_hz": 145_800_000,
                    "transmitters": transmitters,
                }
            ],
        }

    def test_session_key_is_stable_for_identical_transmitters(self):
        transmitters = [
            {
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
                "transmitter_name": "TX-1",
            }
        ]

        first_key = CaptureExecutor._create_session_key(
            self.make_session(transmitters)
        )
        second_key = CaptureExecutor._create_session_key(
            self.make_session(transmitters)
        )

        self.assertEqual(first_key, second_key)

    def test_session_key_changes_when_transmitters_change(self):
        first_transmitters = [
            {
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
                "transmitter_name": "TX-1",
                "correction_frequency_hz": 145_800_125.5,
                "radial_velocity_m_s": -258.0,
                "tuning_frequency_hz": 145_800_125.5,
            }
        ]
        second_transmitters = [
            {
                "modulation": "BPSK",
                "baudrate": 4800,
                "framing": "AX.25",
                "transmitter_name": "TX-2",
                "correction_frequency_hz": 145_799_149.75,
                "radial_velocity_m_s": 1750.0,
                "tuning_frequency_hz": 145_799_149.75,
            }
        ]

        first_key = CaptureExecutor._create_session_key(
            self.make_session(first_transmitters)
        )
        second_key = CaptureExecutor._create_session_key(
            self.make_session(second_transmitters)
        )

        self.assertNotEqual(first_key, second_key)


    def test_session_key_ignores_dynamic_doppler_updates(self):
        first_transmitters = [
            {
                "source": "gr_satellites",
                "modulation": "GMSK",
                "baudrate": 9600,
                "transmitter_name": "Telemetry",
                "doppler_shift_hz": 125.5,
                "observed_frequency_hz": 145_800_125.5,
                "doppler_timestamp": "2026-12-03T10:00:00+00:00",
                "tracking_status": "tracked",
            }
        ]

        second_transmitters = [
            {
                "source": "gr_satellites",
                "modulation": "GMSK",
                "baudrate": 9600,
                "transmitter_name": "Telemetry",
                "doppler_shift_hz": -850.25,
                "observed_frequency_hz": 145_799_149.75,
                "doppler_timestamp": "2026-12-03T10:00:10+00:00",
                "tracking_status": "tracked",
            }
        ]

        first_key = CaptureExecutor._create_session_key(
            self.make_session(first_transmitters)
        )
        second_key = CaptureExecutor._create_session_key(
            self.make_session(second_transmitters)
        )

        self.assertEqual(first_key, second_key)

    def test_execute_once_persists_transmitter_metadata(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone
        from unittest.mock import patch

        from app import database

        transmitters = [
            {
                "source": "gr_satellites",
                "modulation": "GMSK",
                "baudrate": 9600,
                "framing": "AX.25",
                "transmitter_name": "Telemetry",
            }
        ]

        session = self.make_session(transmitters)
        session.update({
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
        })

        class FakePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "planned",
                    "candidate_count": 1,
                    "session": session,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )

                result = executor.execute_once(
                    now=datetime(
                        2026, 12, 1, 12, 5,
                        tzinfo=timezone.utc,
                    )
                )

                self.assertEqual(result["status"], "capturing")
                self.assertTrue(result["database_created"])

                stored = database.get_capture_session(
                    result["session_key"]
                )

                self.assertIsNotNone(stored)
                self.assertEqual(
                    stored["metadata"]["tasks"][0]["transmitters"],
                    transmitters,
                )
                self.assertEqual(
                    stored["metadata"]["score"],
                    100,
                )

    def test_expired_new_session_does_not_create_database_record(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone
        from unittest.mock import patch
        from app import database

        session = self.make_session([])
        session["bandwidth_hz"] = 2_000_000

        class FakePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "planned",
                    "candidate_count": 1,
                    "session": session,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )

                result = executor.execute_once(
                    now=datetime(
                        2026, 12, 2, 12, 0,
                        tzinfo=timezone.utc,
                    )
                )

                self.assertEqual(result["status"], "expired")
                self.assertFalse(
                    result.get("database_created", False)
                )

                with database.get_connection() as connection:
                    session_count = connection.execute("""
                        SELECT COUNT(*)
                        FROM capture_sessions
                    """).fetchone()[0]

                    segment_count = connection.execute("""
                        SELECT COUNT(*)
                        FROM capture_segments
                    """).fetchone()[0]

                self.assertEqual(session_count, 0)
                self.assertEqual(segment_count, 0)

    def test_declined_session_creation_is_deferred(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone
        from unittest.mock import patch
        from app import database

        session = self.make_session([])
        session.update({
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
        })

        class FakePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "planned",
                    "candidate_count": 1,
                    "session": session,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )

                with patch(
                    "app.capture_executor.create_capture_session",
                    return_value=False,
                ) as create_session:

                    result = executor.execute_once(
                        now=datetime(
                            2026, 12, 1, 12, 5,
                            tzinfo=timezone.utc,
                        )
                    )

                    create_session.assert_called_once_with(
                        session,
                        result["session_key"],
                    )

                self.assertEqual(result["status"], "deferred")
                self.assertFalse(result["database_created"])
                self.assertFalse(result["segment_plan_created"])
                self.assertEqual(result["segments_created"], 0)

                self.assertIsNone(
                    database.get_capture_session(
                        result["session_key"]
                    )
                )

                with database.get_connection() as connection:
                    session_count = connection.execute("""
                        SELECT COUNT(*) FROM capture_sessions
                    """).fetchone()[0]

                    segment_count = connection.execute("""
                        SELECT COUNT(*) FROM capture_segments
                    """).fetchone()[0]

                self.assertEqual(session_count, 0)
                self.assertEqual(segment_count, 0)

    def test_invalid_time_range_does_not_create_database_record(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from app import database
        from datetime import datetime, timezone

        session = self.make_session([])
        session["start_at"] = "2026-12-02T10:00:00+00:00"
        session["end_at"] = "2026-12-02T10:00:00+00:00"

        class FakePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "planned",
                    "candidate_count": 1,
                    "session": session,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )

                result = executor.execute_once(
                    now=datetime(
                        2026, 12, 2, 12, 0,
                        tzinfo=timezone.utc,
                    )
                )

                self.assertEqual(result["status"], "invalid")
                self.assertFalse(result["database_created"])
                self.assertIsNone(result["session_key"])

    def test_dry_run_does_not_activate_listening_tasks(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timezone
        from unittest.mock import patch
        from app import database

        task_key = "dry-run-active-protection"

        session = self.make_session([])
        session["tasks"][0]["task_key"] = task_key
        session.update({
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
        })

        class FakePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "planned",
                    "candidate_count": 1,
                    "session": session,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                with database.get_connection() as connection:
                    connection.execute("""
                        INSERT INTO listening_tasks (
                            task_key,
                            norad_id,
                            satellite_name,
                            rise_at,
                            set_at,
                            low_hz,
                            high_hz,
                            center_frequency_hz
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        task_key,
                        10001,
                        "Test Satellite",
                        "2026-12-01T12:00:00+00:00",
                        "2026-12-01T12:10:00+00:00",
                        145800000,
                        145800000,
                        145800000,
                    ))

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )

                result = executor.execute_once(
                    now=datetime(
                        2026, 12, 1, 12, 5,
                        tzinfo=timezone.utc,
                    )
                )

                self.assertEqual(result["status"], "capturing")

                with database.get_connection() as connection:
                    row = connection.execute("""
                        SELECT status, attempts, started_at
                        FROM listening_tasks
                        WHERE task_key = ?
                    """, (task_key,)).fetchone()

                self.assertEqual(row["status"], "pending")
                self.assertEqual(row["attempts"], 0)
                self.assertIsNone(row["started_at"])

    def test_execute_once_retries_due_session_without_new_plan(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from app import database

        now = datetime.now(timezone.utc)
        retry_time = now + timedelta(seconds=31)

        session = self.make_session([])
        session.update({
            "start_at": (now - timedelta(minutes=1)).isoformat(),
            "end_at": (now + timedelta(minutes=10)).isoformat(),
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
        })
        session["tasks"][0]["rise_at"] = session["start_at"]
        session["tasks"][0]["set_at"] = session["end_at"]

        class EmptyPlanner:
            def build_plan(self, now=None):
                return {
                    "status": "idle",
                    "candidate_count": 0,
                    "session": None,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                session_key = "independent-retry-session"

                database.create_capture_session(
                    session,
                    session_key,
                )
                database.update_capture_session_status(
                    session_key,
                    "capturing",
                )
                database.update_capture_session_status(
                    session_key,
                    "failed",
                    error="Initial capture failure",
                )

                self.assertTrue(
                    database.schedule_capture_retry(
                        session_key,
                        now=now,
                    )
                )

                executor = CaptureExecutor(
                    planner=EmptyPlanner(),
                    dry_run=True,
                )

                result = executor.execute_once(now=retry_time)

                self.assertEqual(
                    result["session_key"],
                    session_key,
                )
                self.assertTrue(result["retry_claimed"])
                self.assertEqual(result["status"], "capturing")

                stored = database.get_capture_session(session_key)
                self.assertEqual(stored["status"], "capturing")
                self.assertEqual(stored["attempts"], 2)
                self.assertIsNone(stored["next_retry_at"])

    def test_due_retry_has_priority_over_new_planner_session(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from app import database

        now = datetime.now(timezone.utc)
        retry_time = now + timedelta(seconds=31)

        session = self.make_session([])
        session.update({
            "start_at": (now - timedelta(minutes=1)).isoformat(),
            "end_at": (now + timedelta(minutes=10)).isoformat(),
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
        })
        session["tasks"][0]["rise_at"] = session["start_at"]
        session["tasks"][0]["set_at"] = session["end_at"]

        new_session = self.make_session([])
        new_session["start_at"] = (
            now - timedelta(minutes=1)
        ).isoformat()
        new_session["end_at"] = (
            now + timedelta(minutes=10)
        ).isoformat()
        new_session.update({
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
        })
        new_session["tasks"][0]["norad_id"] = 99999
        new_session["tasks"][0]["rise_at"] = new_session["start_at"]
        new_session["tasks"][0]["set_at"] = new_session["end_at"]

        class NewSessionPlanner:
            def build_plan(self, now=None):
                return {
                    "status": "ready",
                    "candidate_count": 1,
                    "session": new_session,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                session_key = "priority-retry-session"

                database.create_capture_session(
                    session,
                    session_key,
                )
                database.update_capture_session_status(
                    session_key,
                    "capturing",
                )
                database.update_capture_session_status(
                    session_key,
                    "failed",
                    error="Initial capture failure",
                )

                self.assertTrue(
                    database.schedule_capture_retry(
                        session_key,
                        now=now,
                    )
                )

                executor = CaptureExecutor(
                    planner=NewSessionPlanner(),
                    dry_run=True,
                )

                with patch.object(
                    executor.planner, "build_plan", side_effect=RuntimeError("planner unavailable"),
                ) as planner:
                    result = executor.execute_once(now=retry_time)
                planner.assert_not_called()
                self.assertEqual(result["plan_status"], "not_run")

                self.assertEqual(
                    result["session_key"],
                    session_key,
                )
                self.assertTrue(result["retry_claimed"])
                self.assertEqual(result["status"], "capturing")

                stored = database.get_capture_session(session_key)
                self.assertEqual(stored["status"], "capturing")
                self.assertEqual(stored["attempts"], 2)

    def _assert_capture_finalization(self, delay_seconds):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timedelta
        from unittest.mock import patch
        from app import database

        session = self.make_session([])
        session["bandwidth_hz"] = 2_000_000
        session["tasks"] = []
        session["task_count"] = 0
        session["satellite_count"] = 0

        class IdlePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "idle",
                    "candidate_count": 0,
                    "session": None,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                session_key = "capture-finalization-test"

                database.create_capture_session(
                    session,
                    session_key,
                )

                database.update_capture_session_status(
                    session_key,
                    "capturing",
                )

                executor = CaptureExecutor(
                    planner=IdlePlanner(),
                    dry_run=True,
                )

                end_at = datetime.fromisoformat(
                    session["end_at"]
                )

                now = end_at + timedelta(
                    seconds=delay_seconds,
                )

                with patch.object(
                    executor.planner, "build_plan", side_effect=RuntimeError("planner unavailable"),
                ) as planner:
                    result = executor.execute_once(now=now)
                planner.assert_not_called()
                self.assertEqual(result["plan_status"], "not_run")

                self.assertEqual(
                    result["session_key"],
                    session_key,
                )
                self.assertTrue(
                    result["resuming_existing_session"]
                )
                self.assertEqual(
                    result["status"],
                    "completed",
                )
                self.assertEqual(
                    result["database_status"],
                    "completed",
                )

                stored = database.get_capture_session(
                    session_key,
                )

                self.assertEqual(
                    stored["status"],
                    "completed",
                )
                self.assertIsNotNone(stored["ended_at"])

                segments = executor.segment_manager.get_segments(
                    session_key,
                )

                self.assertGreater(len(segments), 0)

                for segment in segments:
                    self.assertEqual(
                        segment["status"],
                        "completed",
                    )

                repeated = executor.execute_once(now=now)

                self.assertEqual(
                    repeated["status"],
                    "idle",
                )

    def test_capturing_session_finalizes_at_end_time(self):
        self._assert_capture_finalization(
            delay_seconds=0,
        )

    def test_overdue_capturing_session_finalizes(self):
        self._assert_capture_finalization(
            delay_seconds=300,
        )

    def test_overdue_capture_with_incomplete_segments_fails(self):
        import tempfile
        from pathlib import Path
        from datetime import datetime, timedelta
        from unittest.mock import patch
        from app import database

        session = self.make_session([])
        session.update({
            "bandwidth_hz": 2_000_000,
            "tasks": [],
            "task_count": 0,
            "satellite_count": 0,
        })

        class IdlePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "idle",
                    "candidate_count": 0,
                    "session": None,
                }

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()

                session_key = "incomplete-capture-test"

                database.create_capture_session(
                    session,
                    session_key,
                )

                database.update_capture_session_status(
                    session_key,
                    "capturing",
                )

                executor = CaptureExecutor(
                    planner=IdlePlanner(),
                    dry_run=True,
                )

                now = datetime.fromisoformat(
                    session["end_at"]
                ) + timedelta(seconds=300)

                with patch.object(
                    executor,
                    "_process_dry_run_segments",
                    return_value={
                        "mode": "dry_run",
                        "segments_processed": 0,
                    },
                ):
                    result = executor.execute_once(now=now)

                self.assertEqual(result["status"], "failed")
                self.assertEqual(
                    result["database_status"],
                    "failed",
                )

                stored = database.get_capture_session(
                    session_key,
                )

                self.assertEqual(stored["status"], "failed")
                self.assertIsNotNone(stored["ended_at"])

                segments = executor.segment_manager.get_segments(
                    session_key,
                )

                self.assertGreater(len(segments), 0)

                for segment in segments:
                    self.assertEqual(
                        segment["status"],
                        "cancelled",
                    )

if __name__ == "__main__":
    unittest.main()
