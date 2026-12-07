from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import database
from app.capture_pipeline import CapturePipeline
from app.decode_retry_executor import DecodeRetryExecutor
from app.decoder_pipeline import DecoderPipeline
from app.decoder_registry import DecoderDefinition, DecoderRegistry
from app.iq_storage import IQStorage


class TestDecodeDispatchRecovery(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATABASE_PATH", root / "test.db"))
        database.initialize_database()
        now = datetime.now(timezone.utc)
        self.session = {
            "start_at": now.isoformat(),
            "end_at": (now + timedelta(minutes=5)).isoformat(),
            "center_frequency_hz": 145_800_000,
            "low_hz": 145_800_000,
            "high_hz": 145_900_000,
            "bandwidth_hz": 2_000_000,
        }
        self.storage = IQStorage(root / "iq", min_free_bytes=0)
        self.registry = DecoderRegistry()
        self.decoder_calls = []

        def decode(chunks, context):
            self.assertTrue(b"".join(chunks))
            self.decoder_calls.append(context["frequency_hz"])
            return {"message_content": "verified frame", "payload_hex": "01"}

        self.registry.register(DecoderDefinition(
            name="test-decoder", protocols={"AX25"}, modulations={"GMSK"},
            available=True, decoder=decode, metadata={"version": "1"},
        ))
        self.decoder = DecoderPipeline(registry=self.registry, iq_storage=self.storage)
        self.pipeline = CapturePipeline(iq_storage=self.storage, decoder_pipeline=self.decoder)
        transmitters = [
            {"frequency_type": "exact", "low_hz": freq, "high_hz": freq,
             "mode": "GMSK", "framing": "AX.25", "baudrate": 9600}
            for freq in (145_800_000, 145_900_000)
        ]
        self.metadata = {
            "tasks": [{"norad_id": 12345, "satellite_name": "Test",
                       "transmitters": transmitters}],
        }

    def interrupt_capture(self, key, *, after_first_job=False, planned=False):
        database.create_capture_session(self.session, key)
        if planned:
            segment = self.pipeline.segment_manager.create_next_segment(
                key, metadata={
                    **self.metadata,
                    "planned_start_at": self.session["start_at"],
                    "planned_end_at": self.session["end_at"],
                    "duration_seconds": 0.01,
                },
            )
            capture = lambda: self.pipeline.process_due_segments(key)
        else:
            capture = lambda: self.pipeline.capture_segment(
                key, 0.01, session_metadata=self.metadata,
            )

        if after_first_job:
            real = self.decoder.process_recording
            count = 0

            def interrupt_second(*args, **kwargs):
                nonlocal count
                count += 1
                if count == 2:
                    raise KeyboardInterrupt
                return real(*args, **kwargs)

            fault = patch.object(self.decoder, "process_recording", side_effect=interrupt_second)
        else:
            fault = patch.object(self.pipeline, "_decode_recording", side_effect=KeyboardInterrupt)

        with fault, self.assertRaises(KeyboardInterrupt):
            capture()

        segment, = database.get_capture_segments(key)
        self.assertEqual(segment["status"], "completed")
        self.assertTrue(segment["metadata"]["decode_dispatch_pending"])
        return segment

    def test_worker_recovers_both_signals_after_commit_before_dispatch(self):
        segment = self.interrupt_capture("before")
        segment_id = segment["id"]
        self.assertEqual(database.get_decode_jobs_for_segment(segment_id), [])

        restarted = CapturePipeline(iq_storage=self.storage, decoder_pipeline=self.decoder)
        executor = DecodeRetryExecutor(
            self.decoder, recover_dispatches=restarted.recover_pending_decode_dispatches,
        )
        self.assertEqual(executor.execute_once()["decoded"], 2)
        self.assertEqual(executor.execute_once()["selected"], 0)
        self.assertCountEqual(self.decoder_calls, [145_800_000, 145_900_000])
        self.assertEqual(len(database.get_messages()), 2)
        self.assertEqual(database.get_pending_decode_dispatches(), [])

    def test_planned_capture_recovers_missing_second_signal_without_redecoding_first(self):
        segment = self.interrupt_capture("between", after_first_job=True, planned=True)
        existing, = database.get_decode_jobs_for_segment(segment["id"])
        self.assertEqual(existing["status"], "decoded")

        self.pipeline.recover_pending_decode_dispatches()
        self.pipeline.recover_pending_decode_dispatches()
        jobs = database.get_decode_jobs_for_segment(segment["id"])
        self.assertCountEqual([job["status"] for job in jobs], ["decoded", "pending"])

        self.assertEqual(DecodeRetryExecutor(self.decoder).execute_once()["decoded"], 1)
        self.assertCountEqual(self.decoder_calls, [145_800_000, 145_900_000])

    def test_missing_iq_defers_dispatch_without_clearing_it(self):
        segment = self.interrupt_capture("missing")
        Path(segment["iq_file_path"]).unlink()
        with self.assertLogs("app.capture_pipeline", level="WARNING"):
            self.pipeline.recover_pending_decode_dispatches()
        saved = database.get_capture_segment(segment["id"])
        self.assertTrue(saved["metadata"]["decode_dispatch_pending"])
        self.assertIn("decode_dispatch_error", saved["metadata"])
        self.assertEqual(database.get_pending_decode_dispatches(), [])
        self.assertEqual(database.get_decode_jobs_for_segment(segment["id"]), [])

    def test_stalled_decoder_cannot_write_after_new_attempt_claims_the_job(self):
        segment = self.interrupt_capture("stale")
        self.pipeline.recover_pending_decode_dispatches()
        job = database.get_decode_jobs_for_segment(segment["id"])[0]
        job_id = job["id"]

        def stale_decode(chunks, context):
            now = datetime.now(timezone.utc)
            with database.get_connection() as connection:
                connection.execute(
                    "UPDATE decode_jobs SET started_at = ? WHERE id = ?",
                    ((now - timedelta(hours=1)).isoformat(), job_id),
                )
            self.assertEqual(database.recover_stale_decode_jobs(now=now), 1)
            with database.get_connection() as connection:
                connection.execute(
                    "UPDATE decode_jobs SET next_retry_at = ? WHERE id = ?",
                    ((now - timedelta(seconds=1)).isoformat(), job_id),
                )
            self.assertEqual(database.claim_decode_job(job_id), 2)
            self.assertFalse(database.finish_decode_job(job_id, "decoded", expected_attempt=1))
            return {"message_content": "stale frame", "payload_hex": "ff"}

        self.registry.get("test-decoder").decoder = stale_decode
        with self.assertRaises(database.DecodeClaimLostError):
            self.decoder.retry_decode_job(job_id)

        current = database.get_decode_job(job_id)
        self.assertEqual(current["status"], "processing")
        self.assertEqual(current["attempt_count"], 2)
        self.assertEqual(database.get_messages(), [])
        self.assertTrue(database.finish_decode_job(job_id, "decoded", expected_attempt=2))
