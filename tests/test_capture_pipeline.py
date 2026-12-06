import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from app import database
from app.capture_pipeline import CapturePipeline
from app.iq_storage import IQStorage
from app.runtime_planner import RuntimePlanner
from datetime import datetime, timezone, timedelta

class FailingIQStorage:
    def write_recording(self, *args, **kwargs):
        raise RuntimeError("Simulated storage failure")

class CorruptingIQStorage:
    def __init__(self, storage):
        self.storage = storage

    def write_recording(self, *args, **kwargs):
        recording = self.storage.write_recording(*args, **kwargs)

        path = Path(recording["iq_file_path"])
        original = path.read_bytes()

        corrupted = (
            b"X" + original[1:]
            if original
            else b"X"
        )

        path.write_bytes(corrupted)

        return recording

    def read_recording(self, *args, **kwargs):
        return self.storage.read_recording(*args, **kwargs)

class FailingIQSource:
    def __init__(self, **kwargs):
        self.metadata = {
            "norad_id": 999999,
            "satellite_name": "FAILING-SATELLITE",
            "center_frequency_hz": 145_000_000,
            "sample_rate_hz": 48_000,
            "sample_format": "ci8_interleaved",
            "device_name": "Failing IQ Source",
            "source_type": "simulated",
        }

    def get_metadata(self):
        return self.metadata

    def read_chunks(self, duration_seconds=1.0):
        raise RuntimeError("Simulated IQ source failure")

class TestCapturePipeline(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

        self.database_path = self.root / "capture_test.db"
        self.storage_path = self.root / "raw"

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.database_path,
        )
        self.database_patch.start()

        database.initialize_database()

        self.session_key = "capture-pipeline-test"

        database.create_capture_session(
            {
                "start_at": "2026-12-03T08:00:00+00:00",
                "end_at": "2026-12-03T09:00:00+00:00",
                "center_frequency_hz": 145_800_000,
                "low_hz": 145_800_000,
                "high_hz": 145_800_000,
                "bandwidth_hz": 2_000_000,
                "task_count": 1,
                "satellite_count": 1,
                "score": 100,
                "tasks": [],
            },
            self.session_key,
        )

        self.storage = IQStorage(
            base_dir=self.storage_path,
            max_storage_bytes=10 * 1024 * 1024,
            min_free_bytes=0,
            chunk_size=4096,
        )

        self.pipeline = CapturePipeline(
            iq_storage=self.storage,
        )

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_capture_segment_completes_and_verifies_recording(self):
        result = self.pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
            source_options={
                "sample_rate_hz": 48_000,
                "tone_frequency_hz": 6_000,
                "chunk_samples": 512,
            },
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            result["segment"]["status"],
            "completed",
        )

        recording = result["recording"]

        self.assertTrue(
            Path(recording["iq_file_path"]).is_file()
        )
        self.assertGreater(
            recording["file_size_bytes"],
            0,
        )
        self.assertEqual(
            len(recording["sha256"]),
            64,
        )

        verified = self.storage.read_recording(
            recording["iq_file_path"]
        )

        self.assertEqual(
            verified["sha256"],
            recording["sha256"],
        )

        segments = self.pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "completed")
        self.assertEqual(
            segments[0]["metadata"]["source_type"],
            "simulated",
        )
        self.assertEqual(
            segments[0]["metadata"]["sample_format"],
            "ci8_interleaved",
        )
        self.assertEqual(
            segments[0]["metadata"]["norad_id"],
            999999,
        )
        self.assertEqual(
            segments[0]["metadata"]["satellite_name"],
            "SIMULATED-SATELLITE",
        )
        self.assertEqual(
            segments[0]["iq_file_path"],
            recording["iq_file_path"],
        )
        self.assertEqual(
            segments[0]["metadata"]["iq_sha256"],
            recording["sha256"],
        )
        self.assertEqual(
            segments[0]["metadata"]["iq_metadata_file_path"],
            recording["metadata_file_path"],
        )
        self.assertTrue(
            segments[0]["metadata"]["iq_verified"],
        )

    def test_session_metadata_is_preserved_in_segment_and_recording(self):
        session_metadata = {
            "start_at": "2026-12-03T10:00:00+00:00",
            "end_at": "2026-12-03T10:05:00+00:00",
            "center_frequency_hz": 145_800_000,
            "bandwidth_hz": 2_000_000,
            "tasks": [
                {
                    "task_key": "test-task-1",
                    "norad_id": 26931,
                    "satellite_name": "PCSAT",
                    "rise_at": "2026-12-03T10:00:00+00:00",
                    "set_at": "2026-12-03T10:05:00+00:00",
                    "transmitters": [
                        {
                            "nominal_frequency_hz": 145827000.0,
                            "correction_frequency_hz": 145829963.6,
                            "doppler_shift_hz": 2963.6,
                            "tracking_status": "tracked",
                            "doppler_timestamp": "2026-12-03T10:00:00+00:00",
                        }
                    ],
                }
            ],
        }

        result = self.pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
            source_options={"sample_rate_hz": 48_000},
            session_metadata=session_metadata,
        )

        segment_metadata = result["segment"]["metadata"]
        recording_metadata = result["recording"]["metadata"]

        self.assertEqual(
            segment_metadata["session"]["center_frequency_hz"],
            145_800_000,
        )
        self.assertEqual(
            segment_metadata["tasks"],
            session_metadata["tasks"],
        )
        self.assertEqual(
            recording_metadata["session"],
            segment_metadata["session"],
        )
        self.assertEqual(
            recording_metadata["tasks"],
            session_metadata["tasks"],
        )
        self.assertEqual(
            recording_metadata["norad_id"],
            999999,
        )

    def test_invalid_session_metadata_tasks_type_is_rejected(self):
        with self.assertRaisesRegex(
            TypeError,
            "tasks must be a list",
        ):
            self.pipeline.capture_segment(
                session_key=self.session_key,
                duration_seconds=0.1,
                session_metadata={"tasks": {}},
            )

        segments = self.pipeline.segment_manager.get_segments(
            self.session_key
        )
        self.assertEqual(segments, [])



    def test_storage_failure_marks_segment_failed(self):
        pipeline = CapturePipeline(
            iq_storage=FailingIQStorage(),
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "Simulated storage failure",
        ):
            pipeline.capture_segment(
                session_key=self.session_key,
                duration_seconds=0.1,
            )

        segments = pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "failed")
        self.assertEqual(
            segments[0]["error_message"],
            "Simulated storage failure",
        )

    def test_multiple_segments_use_incrementing_indexes(self):
        first = self.pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
        )

        second = self.pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
        )

        segments = self.pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 2)
        self.assertEqual(
            [segment["segment_index"] for segment in segments],
            [1, 2],
        )

        self.assertEqual(first["segment"]["status"], "completed")
        self.assertEqual(second["segment"]["status"], "completed")

        first_path = first["recording"]["iq_file_path"]
        second_path = second["recording"]["iq_file_path"]

        self.assertNotEqual(first_path, second_path)
        self.assertTrue(Path(first_path).is_file())
        self.assertTrue(Path(second_path).is_file())

    def test_checksum_failure_marks_segment_failed(self):
        corrupting_storage = CorruptingIQStorage(self.storage)

        pipeline = CapturePipeline(
            iq_storage=corrupting_storage,
        )

        with self.assertRaisesRegex(
            Exception,
            "SHA-256 checksum does not match",
        ):
            pipeline.capture_segment(
                session_key=self.session_key,
                duration_seconds=0.1,
            )

        segments = pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)

        segment = segments[0]

        self.assertEqual(segment["status"], "failed")
        self.assertIn(
            "SHA-256 checksum does not match",
            segment["error_message"],
        )

        self.assertIsNotNone(segment["iq_file_path"])
        self.assertTrue(Path(segment["iq_file_path"]).is_file())
        self.assertGreater(segment["file_size_bytes"], 0)

        self.assertIsInstance(segment["metadata"], dict)
        self.assertEqual(
            len(segment["metadata"]["iq_sha256"]),
            64,
        )
        self.assertTrue(
            segment["metadata"]["iq_metadata_file_path"]
        )
        self.assertFalse(segment["metadata"]["iq_verified"])

    def test_source_failure_marks_segment_failed(self):
        pipeline = CapturePipeline(
            iq_storage=self.storage,
            source_factory=FailingIQSource,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "Simulated IQ source failure",
        ):
            pipeline.capture_segment(
                session_key=self.session_key,
                duration_seconds=0.1,
            )

        segments = pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "failed")
        self.assertEqual(
            segments[0]["error_message"],
            "Simulated IQ source failure",
        )

    def test_missing_session_does_not_create_segment(self):
        with self.assertRaisesRegex(
            ValueError,
            "Capture session does not exist",
        ):
            self.pipeline.capture_segment(
                session_key="non-existent-session",
                duration_seconds=0.1,
            )

        segments = self.pipeline.segment_manager.get_segments(
            "non-existent-session"
        )

        self.assertEqual(segments, [])

    def test_start_failure_marks_segment_failed(self):
        with patch.object(
            self.pipeline.segment_manager,
            "start_segment",
            return_value=False,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Unable to start capture segment",
            ):
                self.pipeline.capture_segment(
                    session_key=self.session_key,
                    duration_seconds=0.1,
                )

        segments = self.pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "failed")
        self.assertIn(
            "Unable to start capture segment",
            segments[0]["error_message"],
        )

    def test_start_exception_marks_segment_failed(self):
        with patch.object(
            self.pipeline.segment_manager,
            "start_segment",
            side_effect=RuntimeError("Simulated start failure"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Simulated start failure",
            ):
                self.pipeline.capture_segment(
                    session_key=self.session_key,
                    duration_seconds=0.1,
                )

        segments = self.pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "failed")
        self.assertEqual(
            segments[0]["error_message"],
            "Simulated start failure",
        )

    def test_completion_failure_marks_segment_failed(self):
        with patch.object(
            self.pipeline.segment_manager,
            "complete_segment",
            return_value=False,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Unable to complete capture segment",
            ):
                self.pipeline.capture_segment(
                    session_key=self.session_key,
                    duration_seconds=0.1,
                )

        segments = self.pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "failed")
        self.assertIn(
            "Unable to complete capture segment",
            segments[0]["error_message"],
        )


    @patch("app.runtime_planner.get_listening_tasks_in_window")
    def test_runtime_planner_metadata_reaches_iq_recording(
        self,
        mock_get_tasks,
    ):
        now = datetime(
            2026, 12, 3, 8, 0, 0,
            tzinfo=timezone.utc,
        )

        tasks = [
            {
                "task_key": "integration-task-1",
                "norad_id": 26931,
                "satellite_name": "PCSAT",
                "rise_at": now.isoformat(),
                "set_at": (
                    now + timedelta(seconds=300)
                ).isoformat(),
                "low_hz": 145_827_000,
                "high_hz": 145_827_000,
                "center_frequency_hz": 145_827_000,
                "max_elevation_deg": 45,
                "modes": ["AFSK"],
                "transmitters": [{
                    "source": "satnogs",
                    "frequency_type": "exact",
                    "low_hz": 145_827_000,
                    "high_hz": 145_827_000,
                    "nominal_frequency_hz": 145_827_000.0,
                    "correction_frequency_hz": 145_829_963.6,
                    "doppler_shift_hz": 2963.6,
                    "tracking_status": "tracked",
                    "doppler_timestamp": now.isoformat(),
                }],
            },
            {
                "task_key": "integration-task-2",
                "norad_id": 25544,
                "satellite_name": "ISS",
                "rise_at": (
                    now + timedelta(seconds=360)
                ).isoformat(),
                "set_at": (
                    now + timedelta(seconds=660)
                ).isoformat(),
                "low_hz": 145_900_000,
                "high_hz": 145_900_000,
                "center_frequency_hz": 145_900_000,
                "max_elevation_deg": 40,
                "modes": ["GMSK"],
                "transmitters": [{
                    "source": "satnogs",
                    "frequency_type": "range",
                    "low_hz": 145_900_000,
                    "high_hz": 146_000_000,
                    "tracking_status": "not_trackable",
                    "tracking_reason": "Frequency record is not an exact carrier.",
                    "correction_frequency_hz": None,
                }],
            },
        ]

        mock_get_tasks.return_value = tasks

        planner = RuntimePlanner(
            bandwidth_hz=2_000_000,
            lookahead_seconds=1000,
        )

        plan = planner.build_plan(now=now)

        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["session"]["task_count"], 2)

        segment_plan = self.pipeline.plan_session(
            plan["session"]
        )

        self.assertEqual(
            segment_plan["segment_duration_seconds"],
            60,
        )

        self.assertEqual(
            segment_plan["segment_count"],
            11,
        )

        planned_segments = segment_plan["segments"]

        self.assertEqual(
            planned_segments[0]["tasks"][0]["satellite_name"],
            "PCSAT",
        )

        self.assertEqual(
            planned_segments[4]["tasks"][0]["satellite_name"],
            "PCSAT",
        )

        self.assertEqual(
            planned_segments[5]["tasks"],
            [],
        )

        self.assertEqual(
            planned_segments[6]["tasks"][0]["satellite_name"],
            "ISS",
        )

        self.assertEqual(
            planned_segments[10]["tasks"][0]["satellite_name"],
            "ISS",
        )

        result = self.pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
            session_metadata=plan["session"],
        )

        segment_metadata = result["segment"]["metadata"]
        recording_metadata = result["recording"]["metadata"]

        self.assertEqual(
            segment_metadata["tasks"],
            plan["session"]["tasks"],
        )
        self.assertEqual(
            recording_metadata["tasks"],
            plan["session"]["tasks"],
        )
        self.assertEqual(
            recording_metadata["session"],
            {
                key: value
                for key, value in plan["session"].items()
                if key != "tasks"
            },
        )

        transmitters = [
            task["transmitters"][0]
            for task in recording_metadata["tasks"]
        ]

        self.assertEqual(
            transmitters[0]["tracking_status"],
            "tracked",
        )
        self.assertEqual(
            transmitters[0]["correction_frequency_hz"],
            145_829_963.6,
        )
        self.assertEqual(
            transmitters[1]["tracking_status"],
            "not_trackable",
        )
        self.assertIsNone(
            transmitters[1]["correction_frequency_hz"]
        )

    def test_plan_session_returns_segment_plan(self):
        session = {
            "start_at": "2026-12-03T08:00:00+00:00",
            "end_at": "2026-12-03T08:02:10+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 144800000,
            "high_hz": 146800000,
            "bandwidth_hz": 2000000,
            "tasks": [],
        }

        result = self.pipeline.plan_session(session)

        self.assertEqual(result["segment_count"], 3)
        self.assertEqual(
            [item["duration_seconds"] for item in result["segments"]],
            [60.0, 60.0, 10.0],
        )

    def test_plan_session_preserves_task_metadata(self):
        task = {
            "norad_id": 25544,
            "satellite_name": "ISS",
            "rise_at": "2026-12-03T08:00:30+00:00",
            "set_at": "2026-12-03T08:01:30+00:00",
            "transmitters": [
                {
                    "frequency_hz": 145800000,
                    "mode": "FM",
                }
            ],
        }

        session = {
            "start_at": "2026-12-03T08:00:00+00:00",
            "end_at": "2026-12-03T08:02:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 144800000,
            "high_hz": 146800000,
            "bandwidth_hz": 2000000,
            "tasks": [task],
        }

        result = self.pipeline.plan_session(session)

        self.assertEqual(
            result["segments"][0]["tasks"],
            [task],
        )
        self.assertEqual(
            result["segments"][1]["tasks"],
            [task],
        )

    def test_plan_session_does_not_create_database_segments(self):
        session = {
            "start_at": "2026-12-03T08:00:00+00:00",
            "end_at": "2026-12-03T08:01:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 144800000,
            "high_hz": 146800000,
            "bandwidth_hz": 2000000,
            "tasks": [],
        }

        self.pipeline.plan_session(session)

        segments = self.pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(segments, [])

    def test_late_segment_capture_is_limited_to_remaining_window(self):
        class DurationTrackingSource:
            captured_duration = None

            def __init__(self, **kwargs):
                self.metadata = {
                    "norad_id": 999999,
                    "satellite_name": "TEST-SATELLITE",
                    "center_frequency_hz": 145_800_000,
                    "sample_rate_hz": 48_000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Duration Tracking Source",
                    "source_type": "simulated",
                }

            def get_metadata(self):
                return self.metadata

            def read_chunks(self, duration_seconds=1.0):
                DurationTrackingSource.captured_duration = (
                    duration_seconds
                )
                return iter([b"\x00\x01" * 100])

        pipeline = CapturePipeline(
            iq_storage=self.storage,
            source_factory=DurationTrackingSource,
        )

        segment = pipeline.segment_manager.create_next_segment(
            session_key=self.session_key,
            metadata={
                "duration_seconds": 60,
                "planned_start_at": "2026-12-03T08:00:00+00:00",
                "planned_end_at": "2026-12-03T08:01:00+00:00",
                "capture_mode": "scheduled",
            },
            segment_index=1,
        )

        result = pipeline.process_due_segments(
            session_key=self.session_key,
            now=datetime(
                2026, 12, 3, 8, 0, 20,
                tzinfo=timezone.utc,
            ),
        )

        self.assertEqual(result["segments_processed"], 1)
        self.assertEqual(
            DurationTrackingSource.captured_duration,
            40,
        )
        self.assertEqual(
            result["results"][0]["segment"]["status"],
            "completed",
        )

    def test_expired_segment_is_cancelled_not_left_planned(self):
        segment = self.pipeline.segment_manager.create_next_segment(
            session_key=self.session_key,
            metadata={
                "duration_seconds": 60,
                "planned_start_at": "2026-12-03T08:00:00+00:00",
                "planned_end_at": "2026-12-03T08:01:00+00:00",
                "capture_mode": "scheduled",
            },
            segment_index=1,
        )

        result = self.pipeline.process_due_segments(
            session_key=self.session_key,
            now=datetime(
                2026, 12, 3, 8, 1, 5,
                tzinfo=timezone.utc,
            ),
        )

        stored_segment = self.pipeline.segment_manager.get_segments(
            self.session_key
        )[0]

        self.assertEqual(result["segments_expired"], 1)
        self.assertEqual(stored_segment["status"], "cancelled")
        self.assertEqual(
            stored_segment["error_message"],
            "Capture segment time window expired before recording.",
        )

    def test_completed_recording_is_sent_to_decoder(self):
        decoder = Mock()
        decoder.process_recording.return_value = {
            "status": "decoded",
            "messages_saved": 1,
        }

        pipeline = CapturePipeline(
            iq_storage=self.storage,
            decoder_pipeline=decoder,
        )

        result = pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
            session_metadata={
                "tasks": [{
                    "norad_id": 12345,
                    "satellite_name": "Test Satellite",
                    "transmitters": [{
                        "frequency_type": "exact",
                        "low_hz": 145_800_000,
                        "high_hz": 145_800_000,
                        "mode": "GMSK",
                        "framing": "AX.25",
                        "baudrate": 9600,
                    }],
                }],
            },
        )

        decoder.process_recording.assert_called_once()

        call_args = decoder.process_recording.call_args

        self.assertEqual(
            call_args.kwargs["iq_file_path"],
            result["recording"]["iq_file_path"],
        )
        self.assertEqual(
            call_args.kwargs["context"]["norad_id"],
            12345,
        )
        self.assertEqual(
            result["decoding"][0]["status"],
            "decoded",
        )

    def test_decoder_failure_does_not_fail_completed_recording(self):
        decoder = Mock()
        decoder.process_recording.side_effect = RuntimeError(
            "Simulated decoder failure"
        )

        pipeline = CapturePipeline(
            iq_storage=self.storage,
            decoder_pipeline=decoder,
        )

        result = pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
            session_metadata={
                "tasks": [{
                    "norad_id": 12345,
                    "satellite_name": "Test Satellite",
                    "transmitters": [{
                        "frequency_type": "exact",
                        "low_hz": 145_800_000,
                        "high_hz": 145_800_000,
                        "mode": "GMSK",
                        "framing": "AX.25",
                        "baudrate": 9600,
                    }],
                }],
            },
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            result["segment"]["status"],
            "completed",
        )
        self.assertEqual(
            result["decoding"][0]["status"],
            "failed",
        )
        self.assertIn(
            "Simulated decoder failure",
            result["decoding"][0]["error"],
        )

        segments = pipeline.segment_manager.get_segments(
            self.session_key
        )
        self.assertEqual(segments[0]["status"], "completed")

if __name__ == "__main__":
    unittest.main()
