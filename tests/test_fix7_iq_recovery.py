from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import database
from app.capture_executor import CaptureExecutor
from app.capture_pipeline import CapturePipeline
from app.iq_storage import IQStorage, IQStorageError
from app.simulated_iq_source import SimulatedIQSource


class EmptyIQSource(SimulatedIQSource):
    def read_chunks(self, duration_seconds=1.0):
        yield b""


class TestFix7IQRecovery(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "test.db"))
        database.initialize_database()
        self.now = datetime.now(timezone.utc)
        self.storage = IQStorage(root / "iq", min_free_bytes=0)
        self.pipeline = CapturePipeline(iq_storage=self.storage)
        self.session = {
            "start_at": self.now.isoformat(),
            "end_at": (self.now + timedelta(minutes=5)).isoformat(),
            "center_frequency_hz": 145_800_000,
            "low_hz": 145_800_000,
            "high_hz": 145_800_000,
            "bandwidth_hz": 2_000_000,
            "tasks": [],
        }

    def capture_entry(self, session_key, planned):
        database.create_capture_session(self.session, session_key)
        database.update_capture_session_status(session_key, "capturing")
        if not planned:
            return lambda: self.pipeline.capture_segment(session_key, 0.01)

        self.pipeline.segment_manager.create_next_segment(
            session_key,
            metadata={
                "planned_start_at": self.session["start_at"],
                "planned_end_at": self.session["end_at"],
                "duration_seconds": 0.01,
            },
        )
        return lambda: self.pipeline.process_due_segments(session_key, now=self.now)

    def test_post_write_failure_keeps_evidence_in_both_entry_points(self):
        for planned in (False, True):
            for verification in (False, True):
                with self.subTest(planned=planned, verification=verification):
                    key = f"capture-{planned}-{verification}"
                    capture = self.capture_entry(key, planned)
                    target = self.pipeline.segment_manager if verification else self.storage
                    method = "complete_segment" if verification else "read_recording"
                    with patch.object(target, method, side_effect=OSError("test I/O")):
                        with self.assertRaisesRegex(OSError, "test I/O"):
                            capture()
                    segment, = database.get_capture_segments(key)
                    self.assertEqual(segment["status"], "failed")
                    self.assertIs(segment["metadata"]["iq_verified"], verification)
                    recording = self.storage.read_recording(segment["iq_file_path"])
                    self.assertEqual(segment["file_size_bytes"], recording["file_size_bytes"])
                    self.assertEqual(segment["metadata"]["iq_sha256"], recording["sha256"])
                    self.assertEqual(
                        segment["metadata"]["iq_metadata_file_path"],
                        recording["metadata_file_path"],
                    )

    def test_claim_loser_preserves_the_winners_recording(self):
        self.capture_entry("claim", planned=True)
        stale_segment, = database.get_capture_segments("claim")
        self.pipeline.segment_manager.start_segment(
            stale_segment["id"], recording_id="winner",
        )
        with self.assertRaisesRegex(RuntimeError, "Unable to start capture segment"):
            self.pipeline._capture_existing_segment("claim", stale_segment)
        actual = database.get_capture_segment(stale_segment["id"])
        self.assertEqual(actual["status"], "recording")
        self.assertEqual(actual["metadata"]["recording_id"], "winner")

    def test_failure_update_preserves_original_exception(self):
        capture = self.capture_entry("db-unavailable", planned=False)
        with patch.object(self.storage, "read_recording", side_effect=ValueError("verification")), \
             patch.object(self.pipeline.segment_manager, "fail_segment", side_effect=OSError("DB unavailable")), \
             self.assertLogs("app.capture_pipeline", level="ERROR") as logs:
            with self.assertRaisesRegex(ValueError, "verification"):
                capture()
        self.assertIn("DB unavailable", logs.output[0])
        self.assertIn("verification", logs.output[0])

    def test_failed_read_after_commit_preserves_completed_record(self):
        capture = self.capture_entry("commit", planned=False)
        with patch(
            "app.capture_segment_manager.get_capture_segment",
            wraps=database.get_capture_segment,
        ) as read:
            def read_segment(segment_id):
                row = database.get_capture_segment(segment_id)
                if row["status"] == "completed":
                    raise OSError("read after commit")
                return row

            read.side_effect = read_segment
            with self.assertRaisesRegex(OSError, "read after commit"):
                capture()

        segment, = database.get_capture_segments("commit")
        self.assertEqual(segment["status"], "completed")
        self.assertTrue(segment["metadata"]["iq_verified"])

    def test_restart_relinks_recording_and_retry_preserves_previous_iq(self):
        capture = self.capture_entry("restart", planned=True)
        with patch.object(self.storage, "read_recording", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                capture()

        segment, = database.get_capture_segments("restart")
        self.assertEqual(segment["status"], "recording")
        self.assertIsNone(segment["iq_file_path"])
        self.assertEqual(self.pipeline.recover_interrupted_recordings(), 1)
        self.assertEqual(database.recover_interrupted_capture_sessions(now=self.now), 1)
        self.assertEqual(self.pipeline.recover_interrupted_recordings(), 0)
        self.assertEqual(database.recover_interrupted_capture_sessions(now=self.now), 0)

        segment, = database.get_capture_segments("restart")
        self.assertEqual(segment["status"], "failed")
        self.assertTrue(segment["metadata"]["iq_verified"])
        self.assertTrue(Path(segment["iq_file_path"]).is_file())
        retry_at = datetime.fromisoformat(database.get_capture_session("restart")["next_retry_at"])
        self.assertTrue(database.claim_capture_retry("restart", now=retry_at))
        reset, = database.get_capture_segments("restart")
        self.assertIsNone(reset["iq_file_path"])
        history, = reset["metadata"]["previous_iq_attempts"]
        self.assertEqual(history["iq_file_path"], segment["iq_file_path"])
        self.assertEqual(history["iq_sha256"], segment["metadata"]["iq_sha256"])


    def prepare_interrupted_retry(self, key):
        self.capture_entry(key, planned=True)

        segment, = database.get_capture_segments(key)

        self.pipeline.segment_manager.start_segment(
            segment["id"],
            started_at=self.now.isoformat(),
            sample_rate_hz=2000000,
            center_frequency_hz=145800000,
            device_name="Synthetic SDR",
            gain_db=30.0,
            recording_id="original-recording",
        )

        self.assertEqual(
            database.recover_interrupted_capture_sessions(
                now=self.now + timedelta(seconds=1)
            ),
            1,
        )

        failed = database.get_capture_segment(segment["id"])

        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(failed["iq_file_path"])

        retry_at = datetime.fromisoformat(
            database.get_capture_session(key)["next_retry_at"]
        )

        self.assertTrue(
            database.claim_capture_retry(key, now=retry_at)
        )

        reset = database.get_capture_segment(segment["id"])

        return failed, reset, retry_at

    def test_retry_preserves_identity_without_iq_path(self):
        failed, reset, _ = self.prepare_interrupted_retry(
            "null-iq-identity"
        )

        history, = reset["metadata"]["previous_iq_attempts"]

        self.assertEqual(
            history["recording_id"],
            "original-recording",
        )

        self.assertIsNone(history["iq_file_path"])
        self.assertEqual(reset["status"], "planned")

    def test_retry_preserves_original_recording_times(self):
        failed, reset, _ = self.prepare_interrupted_retry(
            "null-iq-times"
        )

        history, = reset["metadata"]["previous_iq_attempts"]

        self.assertEqual(history["started_at"], failed["started_at"])
        self.assertEqual(history["ended_at"], failed["ended_at"])

        self.assertIsNone(reset["started_at"])
        self.assertIsNone(reset["ended_at"])

    def test_retry_preserves_original_rf_parameters(self):
        failed, reset, _ = self.prepare_interrupted_retry(
            "null-iq-rf"
        )

        history, = reset["metadata"]["previous_iq_attempts"]

        for field in (
            "sample_rate_hz",
            "center_frequency_hz",
            "device_name",
            "gain_db",
            "error_message",
        ):
            self.assertEqual(history[field], failed[field])

    def test_retry_clears_previous_recording_ownership(self):
        _, reset, _ = self.prepare_interrupted_retry(
            "null-iq-ownership"
        )

        for field in (
            "recording_id",
            "iq_sha256",
            "iq_metadata_file_path",
            "iq_verified",
            "decode_dispatch_pending",
        ):
            self.assertNotIn(field, reset["metadata"])

    def test_new_recording_preserves_previous_identity(self):
        _, reset, retry_at = self.prepare_interrupted_retry(
            "null-iq-new-recording"
        )

        original_history = reset["metadata"]["previous_iq_attempts"]

        started = self.pipeline.segment_manager.start_segment(
            reset["id"],
            started_at=retry_at.isoformat(),
            recording_id="second-recording",
        )

        self.assertTrue(started)

        actual = database.get_capture_segment(reset["id"])

        self.assertEqual(
            actual["metadata"]["recording_id"],
            "second-recording",
        )

        self.assertEqual(
            actual["metadata"]["previous_iq_attempts"],
            original_history,
        )

    def test_retry_claim_is_idempotent_for_history(self):
        _, reset, retry_at = self.prepare_interrupted_retry(
            "null-iq-idempotent"
        )

        self.assertFalse(
            database.claim_capture_retry(
                "null-iq-idempotent",
                now=retry_at,
            )
        )

        actual = database.get_capture_segment(reset["id"])

        self.assertEqual(
            len(actual["metadata"]["previous_iq_attempts"]),
            1,
        )

    def test_old_recording_cannot_fail_new_recording(self):
        _, reset, retry_at = self.prepare_interrupted_retry(
            "null-iq-stale-owner"
        )

        self.pipeline.segment_manager.start_segment(
            reset["id"],
            started_at=retry_at.isoformat(),
            recording_id="second-recording",
        )

        result = self.pipeline.segment_manager.fail_segment(
            reset["id"],
            error="Stale recording failure",
            recording_id="original-recording",
        )

        self.assertFalse(result)

        actual = database.get_capture_segment(reset["id"])

        self.assertEqual(actual["status"], "recording")

        self.assertEqual(
            actual["metadata"]["recording_id"],
            "second-recording",
        )

    def test_empty_iq_is_rejected_by_both_capture_entry_points(self):
        self.pipeline.source_factory = EmptyIQSource
        for planned in (False, True):
            with self.subTest(planned=planned):
                key = f"empty-{planned}"
                capture = self.capture_entry(key, planned)
                with self.assertRaisesRegex(IQStorageError, "contains no samples"):
                    capture()
                segment, = database.get_capture_segments(key)
                self.assertEqual(segment["status"], "failed")
                self.assertFalse(segment["metadata"]["iq_verified"])
                self.assertEqual(database.get_decode_jobs_for_segment(segment["id"]), [])
        self.assertEqual(list(self.storage.base_dir.rglob("*.iq")), [])

    def test_ci8_requires_complete_pairs_across_chunk_boundaries(self):
        metadata = SimulatedIQSource().get_metadata()
        with self.assertRaisesRegex(IQStorageError, "incomplete I/Q pair"):
            self.storage.write_recording([b"\x00"], metadata)
        recording = self.storage.write_recording([b"\x00", b"\x01"], metadata)
        self.assertEqual(self.storage.read_recording(recording["iq_file_path"])["file_size_bytes"], 2)

    def test_dry_run_avoids_source_storage_and_decode(self):
        self.capture_entry("dry", planned=True)
        executor = CaptureExecutor(pipeline=self.pipeline)
        with patch.object(self.pipeline, "source_factory") as source, \
             patch.object(self.storage, "write_recording") as storage, \
             patch.object(self.pipeline, "_decode_recording") as decoder:
            result = executor._process_dry_run_segments("dry", self.now + timedelta(minutes=6))
        self.assertEqual(result["segments_processed"], 1)
        source.assert_not_called()
        storage.assert_not_called()
        decoder.assert_not_called()
        segment, = database.get_capture_segments("dry")
        self.assertIsNone(segment["iq_file_path"])

    def test_interruption_between_renames_retains_unverified_evidence(self):
        capture = self.capture_entry("rename", planned=True)
        from os import replace

        def interrupt_metadata_rename(source, target):
            if target.suffix == ".json":
                raise KeyboardInterrupt
            return replace(source, target)

        with patch("app.iq_storage.os.replace", side_effect=interrupt_metadata_rename):
            with self.assertRaises(KeyboardInterrupt):
                capture()

        self.assertEqual(self.pipeline.recover_interrupted_recordings(), 1)
        segment, = database.get_capture_segments("rename")
        self.assertEqual(segment["status"], "failed")
        self.assertFalse(segment["metadata"]["iq_verified"])
        self.assertTrue(Path(segment["iq_file_path"]).is_file())
        self.assertTrue(segment["metadata"]["iq_metadata_file_path"].endswith(".json.partial"))
        self.assertTrue(segment["metadata"]["iq_sha256"])
        self.assertEqual(self.pipeline.recover_interrupted_recordings(), 0)
