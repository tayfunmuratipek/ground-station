
import sys
import tempfile
import unittest

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from app import database
from app.capture_executor import CaptureExecutor
from app.capture_pipeline import CapturePipeline
from app.capture_segment_manager import CaptureSegmentManager
from app.capture_segment_planner import CaptureSegmentPlanner
from app.iq_storage import IQStorage
from app.main import live_capture_source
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

    def test_live_session_skips_only_window_without_tasks(self):
        def run_test(temp_dir):
            baseline, manager, storage = self.make_executor(temp_dir)
            session = self.make_session()
            start = datetime.fromisoformat(session["start_at"])
            session["end_at"] = (start + timedelta(minutes=3)).isoformat()
            first_task = session["tasks"][0]
            first_task["set_at"] = (start + timedelta(seconds=30)).isoformat()
            session["tasks"].append({
                **first_task, "norad_id": 10002,
                "rise_at": (start + timedelta(minutes=2)).isoformat(),
                "set_at": session["end_at"],
            })
            plan = {"status": "planned", "candidate_count": 2, "session": session}
            executor = CaptureExecutor(
                planner=Mock(build_plan=Mock(return_value=plan)),
                segment_manager=manager, dry_run=False, pipeline=baseline.pipeline,
            )
            first = executor.execute_once(now=start)
            segments = manager.get_segments(first["session_key"])
            self.assertEqual([item["status"] for item in segments],
                             ["completed", "cancelled", "planned"])
            self.assertIn("No listening task", segments[1]["error_message"])
            self.assertIsNone(segments[1]["iq_file_path"])

            last = executor.execute_once(now=start + timedelta(minutes=2))
            self.assertEqual(last["status"], "completed", last)
            self.assertEqual(last["segments_completed"], 2)

        self.run_with_database(run_test)

    def test_live_executor_reads_v4l_adapter_and_leaves_dry_run_sessions_alone(self):
        def run_test(temp_dir):
            baseline, manager, storage = self.make_executor(temp_dir)
            session = self.make_session()
            self.assertTrue(database.create_capture_session(session, "legacy-dry-run"))
            self.assertTrue(database.update_capture_session_status("legacy-dry-run", "waiting"))

            executable = Path(temp_dir) / "fake-rtl_sdr"
            executable.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                "assert sys.argv[sys.argv.index('-d') + 1] == '1'\n"
                "assert sys.argv[sys.argv.index('-f') + 1] == '145800000'\n"
                "assert sys.argv[sys.argv.index('-s') + 1] == '1000'\n"
                "count = int(sys.argv[sys.argv.index('-n') + 1])\n"
                "assert count == 100\n"
                "sys.stdout.buffer.write(bytes([0, 255]) * count)\n"
            )
            executable.chmod(0o700)
            source_factory = live_capture_source({
                "capture_mode": "live", "enabled": True,
                "executable": str(executable), "device_index": 1, "sample_rate_hz": 1000,
            })
            planner_result = baseline.planner.build_plan()
            planner_result["session"]["tasks"][0]["transmitters"] = [{
                "frequency_type": "exact",
                "low_hz": 145_800_000,
                "high_hz": 145_800_000,
                "modulation": "AFSK",
                "framing": "AX.25",
            }]
            decoder = Mock()
            executor = CaptureExecutor(
                planner=Mock(build_plan=Mock(return_value=planner_result)), segment_manager=manager,
                dry_run=False, pipeline=CapturePipeline(
                    segment_manager=manager, iq_storage=storage,
                    source_factory=source_factory, decoder_pipeline=decoder,
                ),
            )

            at = datetime.fromisoformat("2026-12-03T10:00:59.900+00:00")
            result = executor.execute_once(now=at)
            self.assertEqual(result["mode"], "live")
            self.assertEqual(result["status"], "capturing", result)
            self.assertEqual(database.get_capture_session("legacy-dry-run")["status"], "waiting")

            live_session = database.get_capture_session(result["session_key"])
            self.assertEqual(live_session["metadata"]["capture_mode"], "live")
            self.assertTrue(live_session["metadata"]["balance_live_segments"])
            segment = manager.get_segments(result["session_key"])[0]
            recording = storage.read_recording(segment["iq_file_path"])
            self.assertEqual(segment["status"], "completed")
            self.assertTrue(segment["metadata"]["decode_dispatch_pending"])
            decoder.process_recording.assert_not_called()
            self.assertEqual(recording["metadata"]["source_type"], "rtl_sdr")
            self.assertEqual(Path(recording["iq_file_path"]).read_bytes(), bytes([128, 127]) * 100)

            executable.write_text(f"#!{sys.executable}\nraise SystemExit(4)\n")
            later = datetime.fromisoformat("2026-12-03T10:01:00+00:00")
            failure = executor.execute_once(now=later)
            self.assertEqual(failure["status"], "failed")
            self.assertTrue(failure["retry_scheduled"])
            self.assertIn("exited with status 4", failure["error"])
            segments = manager.get_segments(result["session_key"])
            self.assertEqual([item["status"] for item in segments], ["completed", "failed"])

        self.run_with_database(run_test)

    def test_delayed_live_segments_recover_after_restart_without_recapturing_verified_iq(self):
        def run_test(temp_dir):
            baseline, manager, storage = self.make_executor(temp_dir)
            plan = baseline.planner.build_plan()
            plan["session"]["tasks"][0]["transmitters"] = [{
                "frequency_type": "exact",
                "low_hz": 145_800_000,
                "high_hz": 145_800_000,
                "modulation": "AFSK",
                "framing": "AX.25",
            }]
            source = Path(temp_dir) / "restart-rtl_sdr"
            source.write_text(
                f"#!{sys.executable}\n"
                "import sys, time\n"
                "time.sleep(0.01)\n"
                "count = int(sys.argv[sys.argv.index('-n') + 1])\n"
                "sys.stdout.buffer.write(bytes([127, 128]) * count)\n"
            )
            source.chmod(0o700)
            source_factory = live_capture_source({
                "capture_mode": "live", "enabled": True,
                "executable": str(source), "sample_rate_hz": 1000,
            })

            def new_executor():
                new_manager = CaptureSegmentManager()
                return CaptureExecutor(
                    planner=Mock(build_plan=Mock(return_value=plan)),
                    segment_manager=new_manager, dry_run=False,
                    pipeline=CapturePipeline(
                        segment_manager=new_manager, iq_storage=storage,
                        source_factory=source_factory, decoder_pipeline=Mock(),
                    ),
                )

            start = datetime.fromisoformat(plan["session"]["start_at"])
            first = new_executor().execute_once(now=start + timedelta(seconds=5))
            session_key = first["session_key"]
            first_segment, second_segment = manager.get_segments(session_key)
            self.assertEqual(first_segment["status"], "completed")
            self.assertEqual(first_segment["file_size_bytes"], 110_000)
            self.assertTrue(first_segment["metadata"]["decode_dispatch_pending"])

            interrupted_at = start + timedelta(seconds=61)
            self.assertTrue(manager.start_segment(
                second_segment["id"], started_at=interrupted_at.isoformat(),
            ))
            restart_at = interrupted_at + timedelta(seconds=1)
            restarted = new_executor()
            self.assertEqual(restarted.pipeline.recover_interrupted_recordings(), 0)
            self.assertEqual(database.recover_interrupted_capture_sessions(now=restart_at), 1)
            self.assertEqual(database.recover_interrupted_capture_sessions(now=restart_at), 0)

            retry_at = datetime.fromisoformat(database.get_capture_session(session_key)["next_retry_at"])
            self.assertEqual(retry_at, start + timedelta(seconds=92))
            finished = restarted.execute_once(now=retry_at)
            self.assertEqual(finished["status"], "completed", finished)
            first_after, second_after = manager.get_segments(session_key)
            self.assertEqual(first_after["iq_file_path"], first_segment["iq_file_path"])
            self.assertEqual(second_after["file_size_bytes"], 56_000)
            self.assertTrue(second_after["metadata"]["decode_dispatch_pending"])
            self.assertEqual(len(list(storage.base_dir.rglob("*.iq"))), 2)
            for segment in (first_after, second_after):
                self.assertEqual(
                    storage.read_recording(segment["iq_file_path"])["sha256"],
                    segment["metadata"]["iq_sha256"],
                )

        self.run_with_database(run_test)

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
