
import tempfile
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import database
from app.capture_executor import CaptureExecutor
from app.capture_pipeline import CapturePipeline
from app.capture_segment_manager import CaptureSegmentManager
from app.capture_segment_planner import CaptureSegmentPlanner
from app.iq_storage import IQStorage
from app.simulated_iq_source import SimulatedIQSource


class TestCaptureExecutorPipeline(unittest.TestCase):

    def make_session(self):
        return {
            "start_at": "2026-12-03T10:00:00+00:00",
            "end_at": "2026-12-03T10:02:00+00:00",
            "center_frequency_hz": 145_800_000,
            "low_hz": 144_800_000,
            "high_hz": 146_800_000,
            "bandwidth_hz": 2_000_000,
            "task_count": 1,
            "satellite_count": 1,
            "score": 100,
            "tasks": [
                {
                    "norad_id": 10001,
                    "satellite_name": "Test Satellite",
                    "rise_at": "2026-12-03T10:00:00+00:00",
                    "set_at": "2026-12-03T10:02:00+00:00",
                    "low_hz": 144_800_000,
                    "high_hz": 146_800_000,
                    "transmitters": [],
                }
            ],
        }

    def make_executor(self, temp_dir):
        session = self.make_session()

        class FakePlanner:
            def build_plan(self, now=None):
                return {
                    "status": "planned",
                    "candidate_count": 1,
                    "session": session,
                }

        manager = CaptureSegmentManager()

        storage = IQStorage(
            base_dir=Path(temp_dir) / "raw",
            max_storage_bytes=100_000_000,
            min_free_bytes=0,
        )

        def source_factory(**options):
            return SimulatedIQSource(
                sample_rate_hz=1_000,
                tone_frequency_hz=100,
                chunk_samples=128,
                **options,
            )

        pipeline = CapturePipeline(
            segment_manager=manager,
            iq_storage=storage,
            source_factory=source_factory,
        )

        executor = CaptureExecutor(
            planner=FakePlanner(),
            segment_planner=CaptureSegmentPlanner(
                segment_duration_seconds=60,
            ),
            segment_manager=manager,
            dry_run=True,
            pipeline=pipeline,
        )

        return executor, manager, storage

    def run_with_database(self, test_function):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "capture_test.db"

            with patch.object(
                database,
                "DATABASE_PATH",
                database_path,
            ):
                database.initialize_database()
                test_function(temp_dir)

    def test_future_active_and_completed_segments(self):

        def run_test(temp_dir):
            executor, manager, storage = self.make_executor(
                temp_dir
            )

            waiting = executor.execute_once(
                now=datetime(
                    2026, 12, 3, 9, 59, 0,
                    tzinfo=timezone.utc,
                )
            )

            self.assertEqual(waiting["status"], "waiting")

            session_key = waiting["session_key"]
            segments = manager.get_segments(session_key)

            self.assertEqual(len(segments), 2)
            self.assertEqual(
                [segment["status"] for segment in segments],
                ["planned", "planned"],
            )
            self.assertEqual(
                list(storage.base_dir.rglob("*.iq")),
                [],
            )

            active = executor.execute_once(
                now=datetime(
                    2026, 12, 3, 10, 0, 30,
                    tzinfo=timezone.utc,
                )
            )

            self.assertEqual(active["status"], "capturing")
            self.assertEqual(active["segments_completed"], 0)
            self.assertEqual(active["segments_pending"], 2)
            segments = manager.get_segments(session_key)
            self.assertEqual(
                [segment["status"] for segment in segments],
                ["planned", "planned"],
            )
            self.assertEqual(
                len(list(storage.base_dir.rglob("*.iq"))),
                0,
            )

            completed = executor.execute_once(
                now=datetime(
                    2026, 12, 3, 10, 2, 1,
                    tzinfo=timezone.utc,
                )
            )

            self.assertEqual(completed["status"], "completed")
            self.assertEqual(
                completed["database_status"],
                "completed",
            )

            segments = manager.get_segments(session_key)

            self.assertEqual(
                [segment["status"] for segment in segments],
                ["completed", "completed"],
            )

            stored_session = database.get_capture_session(
                session_key
            )

            self.assertEqual(
                stored_session["status"],
                "completed",
            )

            self.assertEqual(
                len(list(storage.base_dir.rglob("*.iq"))),
                0,
            )

        self.run_with_database(run_test)

    def test_expired_session_cancels_remaining_segments(self):

        def run_test(temp_dir):
            executor, manager, storage = self.make_executor(
                temp_dir
            )

            active = executor.execute_once(
                now=datetime(
                    2026, 12, 3, 10, 0, 30,
                    tzinfo=timezone.utc,
                )
            )

            self.assertEqual(active["status"], "capturing")

            session_key = active["session_key"]

            segments = manager.get_segments(session_key)

            self.assertEqual(
                [segment["status"] for segment in segments],
                ["planned", "planned"],
            )

            with patch.object(
                executor,
                "_process_dry_run_segments",
                return_value={
                    "mode": "dry_run",
                    "segments_processed": 0,
                },
            ):
                expired = executor.execute_once(
                    now=datetime(
                        2026, 12, 3, 10, 2, 1,
                        tzinfo=timezone.utc,
                    )
                )
            self.assertEqual(expired["status"], "failed")
            self.assertEqual(
                expired["database_status"],
                "failed",
            )

            segments = manager.get_segments(session_key)

            self.assertEqual(
                [segment["status"] for segment in segments],
                ["cancelled", "cancelled"],
            )

            stored_session = database.get_capture_session(
                session_key
            )

            self.assertEqual(
                stored_session["status"],
                "failed",
            )

            self.assertEqual(
                len(list(storage.base_dir.rglob("*.iq"))),
                0,
            )

        self.run_with_database(run_test)

    def test_executor_schedules_and_claims_retry_after_pipeline_exception(self):

        def run_test(temp_dir):
            executor, manager, storage = self.make_executor(
                temp_dir
            )

            original_process = (
                executor._process_dry_run_segments
            )

            first_attempt_at = datetime(
                2026, 12, 3, 10, 0, 1,
                tzinfo=timezone.utc,
            )

            with patch.object(
                executor,
                "_process_dry_run_segments",
                side_effect=[
                    RuntimeError("Simulated dry-run failure"),
                    original_process,
                ],
            ) as dry_run_mock:

                failed = executor.execute_once(
                    now=first_attempt_at
                )

                self.assertEqual(failed["status"], "failed")
                self.assertTrue(failed["retry_scheduled"])
                session_key = failed["session_key"]

                stored = database.get_capture_session(
                    session_key
                )

                self.assertEqual(stored["status"], "failed")
                self.assertIsNotNone(stored["next_retry_at"])
                self.assertEqual(stored["attempts"], 1)

                retry_at = datetime.fromisoformat(
                    stored["next_retry_at"]
                )

                self.assertEqual(
                    retry_at,
                    first_attempt_at + timedelta(seconds=30),
                )

                retry_result = executor.execute_once(
                    now=retry_at + timedelta(seconds=1)
                )

                self.assertTrue(
                    retry_result["retry_claimed"]
                )

                self.assertEqual(
                    retry_result["database_status"],
                    "capturing",
                )

                self.assertEqual(
                    retry_result["status"],
                    "capturing",
                )

                stored = database.get_capture_session(
                    session_key
                )

                self.assertEqual(stored["status"], "capturing")
                self.assertEqual(stored["attempts"], 2)
                self.assertIsNone(stored["next_retry_at"])
                self.assertEqual(dry_run_mock.call_count, 2)

        self.run_with_database(run_test)

if __name__ == "__main__":
    unittest.main()
