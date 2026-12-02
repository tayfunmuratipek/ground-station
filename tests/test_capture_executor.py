import unittest

from app.capture_executor import CaptureExecutor


class TestCaptureExecutor(unittest.TestCase):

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
            }
        ]
        second_transmitters = [
            {
                "modulation": "BPSK",
                "baudrate": 4800,
                "framing": "AX.25",
                "transmitter_name": "TX-2",
            }
        ]

        first_key = CaptureExecutor._create_session_key(
            self.make_session(first_transmitters)
        )
        second_key = CaptureExecutor._create_session_key(
            self.make_session(second_transmitters)
        )

        self.assertNotEqual(first_key, second_key)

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

                self.assertEqual(result["status"], "ready")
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


    def test_dry_run_does_not_claim_capture_retry(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import patch
        from app import database

        now = datetime.now(timezone.utc)
        session = self.make_session([])
        session["start_at"] = (now - timedelta(minutes=1)).isoformat()
        session["end_at"] = (now + timedelta(minutes=10)).isoformat()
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
            db_path = Path(temp_dir) / "retry_test.db"
            with patch.object(database, "DATABASE_PATH", db_path):
                database.initialize_database()
                key = CaptureExecutor._create_session_key(session)
                database.create_capture_session(session, key)
                database.update_capture_session_status(key, "capturing")
                database.update_capture_session_status(
                    key, "failed", error="Test failure"
                )

                with database.get_connection() as connection:
                    connection.execute(
                        """
                        UPDATE capture_sessions
                        SET next_retry_at = ?
                        WHERE session_key = ?
                        """,
                        ((now - timedelta(seconds=1)).isoformat(), key),
                    )
                    connection.commit()

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )
                with patch(
                    "app.capture_executor.claim_capture_retry"
                ) as claim:
                    executor.execute_once(now=now)
                    claim.assert_not_called()

                stored = database.get_capture_session(key)
                self.assertEqual(stored["status"], "failed")

    def test_expired_session_is_persisted_in_database(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import patch
        from app import database

        now = datetime.now(timezone.utc)
        session = self.make_session([])
        session["start_at"] = (
            now - timedelta(minutes=20)
        ).isoformat()
        session["end_at"] = (
            now - timedelta(minutes=5)
        ).isoformat()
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
            db_path = Path(temp_dir) / "expiry_test.db"

            with patch.object(database, "DATABASE_PATH", db_path):
                database.initialize_database()

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )
                result = executor.execute_once(now=now)

                self.assertEqual(result["status"], "expired")
                self.assertEqual(
                    result["database_status"],
                    "expired",
                )

                stored = database.get_capture_session(
                    result["session_key"]
                )
                self.assertEqual(stored["status"], "expired")
                self.assertIsNotNone(stored["ended_at"])

    def test_expired_session_is_not_updated_twice(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from unittest.mock import patch
        from app import database

        now = datetime.now(timezone.utc)
        session = self.make_session([])
        session["start_at"] = (
            now - timedelta(minutes=20)
        ).isoformat()
        session["end_at"] = (
            now - timedelta(minutes=5)
        ).isoformat()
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
            db_path = Path(temp_dir) / "expiry_repeat_test.db"

            with patch.object(database, "DATABASE_PATH", db_path):
                database.initialize_database()

                executor = CaptureExecutor(
                    planner=FakePlanner(),
                    dry_run=True,
                )

                first_result = executor.execute_once(now=now)
                stored_before = database.get_capture_session(
                    first_result["session_key"]
                )

                second_result = executor.execute_once(now=now)
                stored_after = database.get_capture_session(
                    second_result["session_key"]
                )

                self.assertEqual(second_result["status"], "expired")
                self.assertEqual(stored_after["status"], "expired")
                self.assertEqual(
                    stored_after["ended_at"],
                    stored_before["ended_at"],
                )

if __name__ == "__main__":
    unittest.main()
