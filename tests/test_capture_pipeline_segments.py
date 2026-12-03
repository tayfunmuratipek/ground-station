from datetime import datetime
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from app import database
from app.capture_pipeline import CapturePipeline
from app.capture_segment_manager import CaptureSegmentManager
from app.iq_storage import IQStorage


class FailingIQSource:
    def __init__(self, **kwargs):
        self.metadata = {
            "norad_id": 26931,
            "satellite_name": "PCSAT",
            "center_frequency_hz": 145_800_000,
            "sample_rate_hz": 4_800,
            "sample_format": "ci8_interleaved",
            "device_name": "Failing IQ Source",
            "source_type": "simulated",
        }

    def get_metadata(self):
        return self.metadata

    def read_chunks(self, duration_seconds=1.0):
        raise RuntimeError("Simulated IQ source failure")


class TestCapturePipelineSegments(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.root / "capture_test.db",
        )
        self.database_patch.start()

        database.initialize_database()

        self.session_key = "planned-segment-pipeline-test"

        database.create_capture_session(
            {
                "start_at": "2026-12-03T10:00:00+00:00",
                "end_at": "2026-12-03T10:02:00+00:00",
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

        self.manager = CaptureSegmentManager()

        self.storage = IQStorage(
            base_dir=self.root / "raw",
            max_storage_bytes=10 * 1024 * 1024,
            min_free_bytes=0,
            chunk_size=4096,
        )

        self.pipeline = CapturePipeline(
            segment_manager=self.manager,
            iq_storage=self.storage,
        )

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def create_planned_segment(self, segment_index):
        start_minute = segment_index - 1

        planned_start = (
            f"2026-12-03T10:{start_minute:02d}:00+00:00"
        )

        planned_end = (
            f"2026-12-03T10:{start_minute:02d}:01+00:00"
        )

        metadata = {
            "segment_index": segment_index,
            "planned_start_at": planned_start,
            "planned_end_at": planned_end,
            "duration_seconds": 0.05,
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
            "bandwidth_hz": 2_000_000,
            "capture_mode": "dry_run",
            "tasks": [
                {
                    "task_key": "pcsat-test-task",
                    "norad_id": 26931,
                    "satellite_name": "PCSAT",
                    "transmitters": [],
                }
            ],
            "transmitters": [
                {
                    "norad_id": 26931,
                    "satellite_name": "PCSAT",
                    "nominal_frequency_hz": 145_827_000.0,
                    "correction_frequency_hz": 145_829_963.6,
                    "doppler_shift_hz": 2963.6,
                    "tracking_status": "tracked",
                    "doppler_timestamp": planned_start,
                }
            ],
        }

        return self.manager.create_next_segment(
            session_key=self.session_key,
            center_frequency_hz=145_800_000,
            metadata=metadata,
            segment_index=segment_index,
        )

    def test_processes_existing_segments_in_index_order(self):
        second = self.create_planned_segment(2)
        first = self.create_planned_segment(1)

        result = self.pipeline.process_planned_segments(
            session_key=self.session_key,
            source_options={
                "sample_rate_hz": 4_800,
                "tone_frequency_hz": 600,
                "chunk_samples": 128,
            },
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["segments_processed"], 2)

        processed_indexes = [
            item["segment"]["segment_index"]
            for item in result["results"]
        ]

        self.assertEqual(processed_indexes, [1, 2])

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(len(segments), 2)
        self.assertEqual(
            [segment["status"] for segment in segments],
            ["completed", "completed"],
        )

        self.assertEqual(
            {segment["id"] for segment in segments},
            {first["id"], second["id"]},
        )

        for item in result["results"]:
            recording = item["recording"]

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

    def test_preserves_planned_frequency_and_doppler_metadata(self):
        self.create_planned_segment(1)

        result = self.pipeline.process_planned_segments(
            session_key=self.session_key,
            source_options={
                "sample_rate_hz": 4_800,
                "tone_frequency_hz": 600,
                "chunk_samples": 128,
            },
        )

        recording_metadata = result["results"][0][
            "recording"
        ]["metadata"]

        self.assertEqual(
            recording_metadata["center_frequency_hz"],
            145_800_000,
        )

        self.assertEqual(
            recording_metadata["norad_id"],
            26931,
        )

        self.assertEqual(
            recording_metadata["satellite_name"],
            "PCSAT",
        )

        transmitter = recording_metadata["transmitters"][0]

        self.assertEqual(
            transmitter["doppler_shift_hz"],
            2963.6,
        )

        self.assertEqual(
            transmitter["correction_frequency_hz"],
            145_829_963.6,
        )

        self.assertEqual(
            recording_metadata["session"]["planned_start_at"],
            "2026-12-03T10:00:00+00:00",
        )

    def test_completed_segments_are_not_recorded_again(self):
        self.create_planned_segment(1)

        first_result = self.pipeline.process_planned_segments(
            session_key=self.session_key,
            source_options={
                "sample_rate_hz": 4_800,
                "tone_frequency_hz": 600,
                "chunk_samples": 128,
            },
        )

        self.assertEqual(
            first_result["segments_processed"],
            1,
        )

        first_recording_path = first_result["results"][0][
            "recording"
        ]["iq_file_path"]

        second_result = self.pipeline.process_planned_segments(
            session_key=self.session_key,
            source_options={
                "sample_rate_hz": 4_800,
                "tone_frequency_hz": 600,
                "chunk_samples": 128,
            },
        )

        self.assertEqual(
            second_result["segments_processed"],
            0,
        )

        self.assertEqual(
            len(self.manager.get_segments(self.session_key)),
            1,
        )

        self.assertTrue(Path(first_recording_path).is_file())

        iq_files = list(
            (self.root / "raw").rglob("*.iq")
        )

        self.assertEqual(len(iq_files), 1)

    def test_source_failure_marks_segment_failed(self):
        self.create_planned_segment(1)

        pipeline = CapturePipeline(
            segment_manager=self.manager,
            iq_storage=self.storage,
            source_factory=FailingIQSource,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "Simulated IQ source failure",
        ):
            pipeline.process_planned_segments(
                session_key=self.session_key,
            )

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "failed")
        self.assertIn(
            "Simulated IQ source failure",
            segments[0]["error_message"],
        )


    def test_processes_only_segment_inside_current_time_window(self):
        self.create_planned_segment(1)
        self.create_planned_segment(2)

        first_result = self.pipeline.process_due_segments(
            session_key=self.session_key,
            now=datetime.fromisoformat(
                "2026-12-03T10:00:00+00:00"
            ),
            source_options={
                "sample_rate_hz": 4_800,
                "tone_frequency_hz": 600,
                "chunk_samples": 128,
            },
        )

        self.assertEqual(
            first_result["segments_processed"],
            1,
        )
        self.assertEqual(
            first_result["segments_waiting"],
            1,
        )
        self.assertEqual(
            first_result["segments_expired"],
            0,
        )

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(segments[0]["status"], "completed")
        self.assertEqual(segments[1]["status"], "planned")

        second_result = self.pipeline.process_due_segments(
            session_key=self.session_key,
            now=datetime.fromisoformat(
                "2026-12-03T10:01:00+00:00"
            ),
            source_options={
                "sample_rate_hz": 4_800,
                "tone_frequency_hz": 600,
                "chunk_samples": 128,
            },
        )

        self.assertEqual(
            second_result["segments_processed"],
            1,
        )

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(
            [segment["status"] for segment in segments],
            ["completed", "completed"],
        )

    def test_expired_segments_are_not_recorded(self):
        self.create_planned_segment(1)

        result = self.pipeline.process_due_segments(
            session_key=self.session_key,
            now=datetime.fromisoformat(
                "2026-12-03T10:02:00+00:00"
            ),
        )

        self.assertEqual(
            result["segments_processed"],
            0,
        )
        self.assertEqual(
            result["segments_expired"],
            1,
        )

        segments = self.manager.get_segments(self.session_key)

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "cancelled")
        self.assertEqual(
            segments[0]["error_message"],
            "Capture segment time window expired before recording.",
        )

        iq_files = list(
            (self.root / "raw").rglob("*.iq")
        )

        self.assertEqual(len(iq_files), 0)

if __name__ == "__main__":
    unittest.main()
