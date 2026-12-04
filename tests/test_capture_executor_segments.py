
import tempfile
import unittest

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app import database
from app.capture_executor import CaptureExecutor


class FakePlanner:
    def __init__(self, session):
        self.session = session

    def build_plan(self, now=None):
        return {
            "status": "planned",
            "candidate_count": 1,
            "session": self.session,
        }


class TestCaptureExecutorSegments(unittest.TestCase):

    def make_session(self, start_at, end_at):
        transmitter = {
            "source": "gr_satellites",
            "transmitter_name": "Telemetry",
            "frequency_type": "exact",
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
            "nominal_frequency_hz": 145_800_000,
            "doppler_shift_hz": 125.5,
            "observed_frequency_hz": 145_800_125.5,
            "correction_frequency_hz": 145_799_874.5,
            "radial_velocity_m_s": 258.0,
            "doppler_timestamp": start_at,
            "tracking_status": "tracked",
            "tracking_reason": None,
        }

        return {
            "start_at": start_at,
            "end_at": end_at,
            "center_frequency_hz": 145_800_000,
            "low_hz": 145_000_000,
            "high_hz": 146_000_000,
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
            "tasks": [
                {
                    "task_key": "segment-test-task",
                    "norad_id": 10001,
                    "satellite_name": "Test Satellite",
                    "rise_at": start_at,
                    "set_at": end_at,
                    "low_hz": 145_000_000,
                    "high_hz": 146_000_000,
                    "transmitters": [transmitter],
                }
            ],
        }

    def run_with_database(
        self,
        session,
        now,
        include_unrelated_task=False,
    ):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        database_path = Path(temp_dir.name) / "capture_test.db"
        database_patch = patch.object(
            database,
            "DATABASE_PATH",
            database_path,
        )
        database_patch.start()
        self.addCleanup(database_patch.stop)
        database.initialize_database()

        task_rows = []

        for task in session.get("tasks", []):
            task_rows.append(task)

        if include_unrelated_task:
            task_rows.append({
                "task_key": "unrelated-test-task",
                "norad_id": 20002,
                "satellite_name": "Unrelated Satellite",
                "rise_at": session["start_at"],
                "set_at": session["end_at"],
                "low_hz": 435_000_000,
                "high_hz": 436_000_000,
                "center_frequency_hz": 435_500_000,
            })

        with database.get_connection() as connection:
            for task in task_rows:
                connection.execute(
                    """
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
                    """,
                    (
                        task["task_key"],
                        task["norad_id"],
                        task["satellite_name"],
                        task["rise_at"],
                        task["set_at"],
                        task["low_hz"],
                        task["high_hz"],
                        task.get(
                            "center_frequency_hz",
                            (
                                task["low_hz"]
                                + task["high_hz"]
                            ) / 2,
                        ),
                    ),
                )

        executor = CaptureExecutor(
            planner=FakePlanner(session),
            dry_run=True,
        )

        with patch.object(
            executor.pipeline,
            "process_due_segments",
        ) as process_due_segments:
            result = executor.execute_once(now=now)
            process_due_segments.assert_not_called()

        return executor, result

    def test_first_execution_creates_segments_and_preserves_doppler(self):
        session = self.make_session(
            "2026-12-01T12:00:00+00:00",
            "2026-12-01T12:02:00+00:00",
        )

        _, result = self.run_with_database(
            session,
            datetime(
                2026, 12, 1, 12, 0, 30,
                tzinfo=timezone.utc,
            ),
        )

        self.assertEqual(result["status"], "capturing")
        self.assertEqual(result["mode"], "dry_run")
        self.assertEqual(result["segment_count"], 2)
        self.assertEqual(result["segments_created"], 2)

        segments = database.get_capture_segments(
            result["session_key"]
        )

        self.assertEqual(len(segments), 2)
        self.assertEqual(
            [segment["segment_index"] for segment in segments],
            [1, 2],
        )

        for segment in segments:
            self.assertIn(
                segment["status"],
                {"planned", "completed"},
            )

            self.assertIsNone(segment.get("iq_file_path"))
            self.assertIsNone(segment.get("file_size_bytes"))

        metadata = segments[0]["metadata"]

        self.assertEqual(
            metadata["capture_mode"],
            "dry_run",
        )

        self.assertEqual(
            metadata["transmitters"][0]["doppler_shift_hz"],
            125.5,
        )

        self.assertEqual(
            metadata["transmitters"][0]["tracking_status"],
            "tracked",
        )

        self.assertEqual(
            metadata["tasks"][0]["transmitters"][0][
                "correction_frequency_hz"
            ],
            145_799_874.5,
        )

    def test_second_execution_does_not_duplicate_segments(self):
        session = self.make_session(
            "2026-12-01T12:00:00+00:00",
            "2026-12-01T12:02:00+00:00",
        )

        executor, first_result = self.run_with_database(
            session,
            datetime(
                2026, 12, 1, 12, 0, 30,
                tzinfo=timezone.utc,
            ),
        )

        first_segments = database.get_capture_segments(
            first_result["session_key"]
        )

        self.assertEqual(len(first_segments), 2)

        second_result = executor.execute_once(
            now=datetime(
                2026, 12, 1, 12, 0, 40,
                tzinfo=timezone.utc,
            )
        )

        second_segments = database.get_capture_segments(
            first_result["session_key"]
        )

        self.assertEqual(second_result["status"], "capturing")
        self.assertEqual(second_result["segments_created"], 0)
        self.assertEqual(len(second_segments), 2)

        self.assertEqual(
            [item["segment_index"] for item in second_segments],
            [1, 2],
        )

    def test_future_session_creates_segments_before_waiting(self):
        session = self.make_session(
            "2026-12-01T12:05:00+00:00",
            "2026-12-01T12:07:00+00:00",
        )

        _, result = self.run_with_database(
            session,
            datetime(
                2026, 12, 1, 12, 4, 0,
                tzinfo=timezone.utc,
            ),
        )

        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["segment_count"], 2)
        self.assertEqual(result["segments_created"], 2)

        stored_session = database.get_capture_session(
            result["session_key"]
        )

        self.assertEqual(stored_session["status"], "waiting")

        segments = database.get_capture_segments(
            result["session_key"]
        )

        self.assertEqual(len(segments), 2)

        for segment in segments:
            self.assertEqual(segment["status"], "planned")

    def test_session_updates_only_linked_task_lifecycle(self):
        session = self.make_session(
            "2026-12-01T12:00:00+00:00",
            "2026-12-01T12:02:00+00:00",
        )

        executor, result = self.run_with_database(
            session,
            datetime(
                2026, 12, 1, 12, 0, 30,
                tzinfo=timezone.utc,
            ),
            include_unrelated_task=True,
        )

        self.assertEqual(result["status"], "capturing")

        with database.get_connection() as connection:
            linked = connection.execute(
                """
                SELECT status
                FROM listening_tasks
                WHERE task_key = ?
                """,
                ("segment-test-task",),
            ).fetchone()

            unrelated = connection.execute(
                """
                SELECT status
                FROM listening_tasks
                WHERE task_key = ?
                """,
                ("unrelated-test-task",),
            ).fetchone()

        self.assertEqual(linked["status"], "pending")
        self.assertEqual(unrelated["status"], "pending")

        segments = database.get_capture_segments(
            result["session_key"]
        )

        for segment in segments:
            if segment["status"] == "planned":
                database.update_capture_segment_status(
                    segment["id"],
                    "recording",
                )
                database.update_capture_segment_status(
                    segment["id"],
                    "completed",
                )

        with patch.object(
            executor.pipeline,
            "process_due_segments",
            return_value={},
        ):
            completed_result = executor.execute_once(
                now=datetime(
                    2026, 12, 1, 12, 1, 50,
                    tzinfo=timezone.utc,
                )
            )

        self.assertEqual(
            completed_result["status"],
            "completed",
        )

        with database.get_connection() as connection:
            linked = connection.execute(
                """
                SELECT status, completed_at
                FROM listening_tasks
                WHERE task_key = ?
                """,
                ("segment-test-task",),
            ).fetchone()

            unrelated = connection.execute(
                """
                SELECT status, completed_at
                FROM listening_tasks
                WHERE task_key = ?
                """,
                ("unrelated-test-task",),
            ).fetchone()

        self.assertEqual(linked["status"], "completed")
        self.assertIsNotNone(linked["completed_at"])
        self.assertEqual(unrelated["status"], "pending")
        self.assertIsNone(unrelated["completed_at"])

if __name__ == "__main__":
    unittest.main()
