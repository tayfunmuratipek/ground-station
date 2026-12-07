import tempfile
import unittest
import sqlite3

from app.decoder_context import build_decoder_contexts
from pathlib import Path
from unittest.mock import patch

from app import database
from app.capture_pipeline import CapturePipeline
from app.decoder_pipeline import DecoderPipeline
from app.decoder_registry import (
    DecoderDefinition,
    DecoderRegistry,
)
from app.gr_satellites_decoder import GrSatellitesDecoder
from app.iq_storage import IQStorage
class FailingEndToEndIQStorage(IQStorage):

    def write_recording(self, *args, **kwargs):
        raise RuntimeError("Synthetic end-to-end storage failure")

class TestCaptureEndToEnd(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.root / "groundstation.db",
        )
        self.database_patch.start()

        database.initialize_database()

        self.session_key = "e2e-simulated-session"

        database.create_capture_session(
            {
                "start_at": "2026-12-05T10:00:00+00:00",
                "end_at": "2026-12-05T11:00:00+00:00",
                "center_frequency_hz": 145800000,
                "low_hz": 145800000,
                "high_hz": 145800000,
                "bandwidth_hz": 2000000,
                "task_count": 1,
                "satellite_count": 1,
                "score": 100,
                "tasks": [],
            },
            self.session_key,
        )

        self.storage = IQStorage(
            base_dir=self.root / "raw",
            max_storage_bytes=10 * 1024 * 1024,
            min_free_bytes=0,
            chunk_size=1024,
        )

        self.registry = DecoderRegistry()

        self.registry.register(
            DecoderDefinition(
                name="e2e-test-decoder",
                protocols={"AX25"},
                modulations={"GMSK"},
                description="End-to-end integration test decoder",
                available=True,
                decoder=self.decode_iq,
                metadata={"version": "1.0"},
            )
        )

        self.decoder_pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=self.storage,
        )

        self.capture_pipeline = CapturePipeline(
            iq_storage=self.storage,
            decoder_pipeline=self.decoder_pipeline,
        )

    @staticmethod
    def decode_iq(chunks, context):
        iq_data = b"".join(chunks)

        if not iq_data:
            return []

        return [
            {
                "message_content": "First end-to-end message",
                "message_type": "telemetry",
                "payload_hex": "01020304",
            },
            {
                "message_content": "Second end-to-end message",
                "message_type": "telemetry",
                "payload_hex": "05060708",
            },
        ]

    def tearDown(self):
        self.database_patch.stop()
        self.temp_dir.cleanup()

    def test_nusat_dispatch_channelizes_samples_and_persists_decoder_frame(self):
        def run_decoder(**options):
            self.assertEqual(options["norad_id"], 41557)
            self.assertEqual(options["sample_rate_hz"], 192_000)
            self.assertEqual(options["input_path"].stat().st_size, 1920 * 4)
            options["kiss_path"].write_bytes(b"\xc0\x00\x01\x02\x03\xc0")

        decoder = GrSatellitesDecoder(
            doppler_at=lambda *_: {"doppler_shift_hz": 1000},
        )
        self.registry.register(DecoderDefinition(
            name="gr-satellites", available=True, decoder=decoder,
            fallback=True, supported_norad_ids={41557},
        ))
        with patch.object(decoder, "_run_gr_satellites", side_effect=run_decoder):
            result = self.capture_pipeline.capture_segment(
                self.session_key,
                duration_seconds=0.01,
                source_options={
                    "sample_rate_hz": 384_000,
                    "center_frequency_hz": 436_405_000,
                    "tone_frequency_hz": 41_000,
                },
                session_metadata={"transmitters": [{
                    "norad_id": 41557, "satellite_name": "NuSat 1",
                    "frequency_type": "exact",
                    "low_hz": 436_445_000, "high_hz": 436_445_000,
                    "modulation": "FSK", "framing": "NuSat", "baudrate": 40_000,
                }]},
            )

        self.assertEqual(result["decoding"][0]["status"], "decoded", result["decoding"])
        jobs = database.get_decode_jobs_for_segment(result["segment"]["id"])
        self.assertEqual([job["status"] for job in jobs], ["decoded"])
        messages = database.get_messages(norad_id=41557)
        self.assertEqual([message["payload_hex"] for message in messages], ["010203"])
        self.assertEqual(messages[0]["frequency_hz"], 436_445_000)
        self.assertEqual(messages[0]["raw_file_path"], str(result["recording"]["iq_file_path"]))

    def test_missing_decoder_context_records_terminal_skip_reason(self):
        result = self.capture_pipeline.capture_segment(
            self.session_key,
            duration_seconds=0.01,
            session_metadata={"transmitters": [{"norad_id": 41557}]},
        )

        self.assertEqual(result["decoding"][0]["status"], "unsupported")
        segment_id = result["segment"]["id"]
        segment = database.get_capture_segment(segment_id)
        self.assertIn("decode_dispatch_skipped_reason", segment["metadata"])
        self.assertNotIn("decode_dispatch_pending", segment["metadata"])
        self.assertEqual(database.get_decode_jobs_for_segment(segment_id), [])

    def test_simulated_iq_is_captured_verified_decoded_and_saved(self):
        result = self.capture_pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
            source_options={
                "sample_rate_hz": 48000,
                "tone_frequency_hz": 6000,
                "chunk_samples": 512,
                "norad_id": 12345,
                "satellite_name": "E2E Test Satellite",
            },
            session_metadata={
                "tasks": [
                    {
                        "norad_id": 12345,
                        "satellite_name": "E2E Test Satellite",
                        "transmitters": [
                            {
                                "frequency_type": "exact",
                                "low_hz": 145800000,
                                "high_hz": 145800000,
                                "mode": "GMSK",
                                "framing": "AX.25",
                                "baudrate": 9600,
                            }
                        ],
                    }
                ],
            },
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["segment"]["status"], "completed")

        recording = result["recording"]

        self.assertTrue(
            Path(recording["iq_file_path"]).is_file()
        )
        self.assertEqual(len(recording["sha256"]), 64)

        verified = self.storage.read_recording(
            recording["iq_file_path"]
        )

        self.assertEqual(
            verified["sha256"],
            recording["sha256"],
        )

        self.assertEqual(len(result["decoding"]), 1)
        self.assertEqual(
            result["decoding"][0]["status"],
            "decoded",
        )
        self.assertEqual(
            result["decoding"][0]["messages_saved"],
            2,
        )

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT
                    satellite_name,
                    norad_id,
                    decoder,
                    decoder_version,
                    message_content,
                    capture_session_key,
                    capture_segment_id,
                    raw_file_path,
                    dedupe_key
                FROM messages
                WHERE capture_session_key = ?
                ORDER BY id
                """,
                (self.session_key,),
            ).fetchall()

        self.assertEqual(len(rows), 2)

        self.assertEqual(
            [row["message_content"] for row in rows],
            [
                "First end-to-end message",
                "Second end-to-end message",
            ],
        )

        for row in rows:
            self.assertEqual(row["norad_id"], 12345)
            self.assertEqual(
                row["satellite_name"],
                "E2E Test Satellite",
            )
            self.assertEqual(row["decoder"], "e2e-test-decoder")
            self.assertEqual(row["decoder_version"], "1.0")
            self.assertEqual(
                row["capture_session_key"],
                self.session_key,
            )
            self.assertEqual(
                row["capture_segment_id"],
                result["segment"]["id"],
            )
            self.assertEqual(
                row["raw_file_path"],
                recording["iq_file_path"],
            )
            self.assertTrue(row["dedupe_key"])

        self.assertEqual(
            len({row["dedupe_key"] for row in rows}),
            2,
        )
        jobs = database.get_decode_jobs_for_segment(
            result["segment"]["id"]
        )

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["capture_session_key"], self.session_key)
        self.assertEqual(jobs[0]["norad_id"], 12345)
        self.assertEqual(jobs[0]["decoder_name"], "e2e-test-decoder")
        self.assertEqual(jobs[0]["decoder_version"], "1.0")
        self.assertEqual(jobs[0]["status"], "decoded")
        self.assertEqual(jobs[0]["attempt_count"], 1)
        self.assertIsNone(jobs[0]["last_error"])

    def test_partial_decode_failure_preserves_capture_and_retry_completes_messages(self):
        save_calls = 0

        def failing_once_saver(message):
            nonlocal save_calls
            save_calls += 1

            if save_calls == 2:
                raise sqlite3.OperationalError(
                    "Synthetic end-to-end database failure"
                )

            return database.save_message(message)

        self.decoder_pipeline.message_saver = failing_once_saver

        session_metadata = {
            "tasks": [{
                "norad_id": 12345,
                "satellite_name": "E2E Test Satellite",
                "transmitters": [{
                    "frequency_type": "exact",
                    "low_hz": 145800000,
                    "high_hz": 145800000,
                    "mode": "GMSK",
                    "framing": "AX.25",
                    "baudrate": 9600,
                }],
            }],
        }

        result = self.capture_pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=0.1,
            source_options={
                "sample_rate_hz": 48000,
                "tone_frequency_hz": 6000,
                "chunk_samples": 512,
                "norad_id": 12345,
                "satellite_name": "E2E Test Satellite",
            },
            session_metadata=session_metadata,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["segment"]["status"], "completed")
        self.assertEqual(len(result["decoding"]), 1)
        self.assertEqual(result["decoding"][0]["status"], "failed")
        self.assertIn(
            "Synthetic end-to-end database failure",
            result["decoding"][0]["error"],
        )

        recording_path = result["recording"]["iq_file_path"]
        self.assertTrue(Path(recording_path).is_file())

        transmitter = {
            **session_metadata["tasks"][0]["transmitters"][0],
            "norad_id": 12345,
            "satellite_name": "E2E Test Satellite",
        }

        context = build_decoder_contexts({
            "transmitters": [transmitter],
        })[0]

        context["capture_session_key"] = self.session_key
        context["capture_segment_id"] = result["segment"]["id"]
        failed_jobs = database.get_decode_jobs_for_segment(
            result["segment"]["id"]
        )

        self.assertEqual(len(failed_jobs), 1)
        self.assertEqual(failed_jobs[0]["status"], "failed")
        self.assertEqual(failed_jobs[0]["attempt_count"], 1)
        self.assertIsNotNone(failed_jobs[0]["next_retry_at"])

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET next_retry_at = ?
                WHERE id = ?
                  AND status = 'failed'
                """,
                (
                    "2000-01-01T00:00:00+00:00",
                    failed_jobs[0]["id"],
                ),
            )
        retry_result = self.decoder_pipeline.process_recording(
            recording_path,
            context,
            chunk_size=1024,
            track_decode_job=True,
        )

        self.assertEqual(retry_result["status"], "decoded")
        self.assertEqual(retry_result["messages_saved"], 2)
        jobs = database.get_decode_jobs_for_segment(
            result["segment"]["id"]
        )

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["status"], "decoded")
        self.assertEqual(jobs[0]["attempt_count"], 2)
        self.assertIsNone(jobs[0]["last_error"])

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT message_content, dedupe_key
                FROM messages
                WHERE capture_segment_id = ?
                ORDER BY id
                """,
                (result["segment"]["id"],),
            ).fetchall()

        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [row["message_content"] for row in rows],
            [
                "First end-to-end message",
                "Second end-to-end message",
            ],
        )
        self.assertEqual(
            len({row["dedupe_key"] for row in rows}),
            2,
        )

    def test_completed_capture_survives_pipeline_restart_without_recapture(self):
        transmitter = {
            "norad_id": 12345,
            "satellite_name": "TEST-SATELLITE",
            "frequency_type": "exact",
            "low_hz": 145800000,
            "high_hz": 145800000,
            "mode": "GMSK",
            "modulation": "GMSK",
            "framing": "AX.25",
            "baudrate": 9600,
        }

        capture_result = self.capture_pipeline.capture_segment(
            session_key=self.session_key,
            duration_seconds=1,
            session_metadata={
                "transmitters": [transmitter],
                "tasks": [],
            },
        )

        self.assertEqual(capture_result["status"], "completed")
        self.assertEqual(
            len(capture_result["decoding"]),
            1,
            repr(capture_result["decoding"]),
        )
        self.assertEqual(
            capture_result["decoding"][0]["status"],
            "decoded",
            repr(capture_result["decoding"]),
        )
        self.assertEqual(
            capture_result["decoding"][0]["messages_saved"],
            2,
            repr(capture_result["decoding"]),
        )
        segment_id = capture_result["segment"]["id"]
        recording_path = capture_result["recording"]["iq_file_path"]

        self.assertTrue(Path(recording_path).exists())

        # Simulate application restart: create fresh manager and pipeline.
        restarted_manager = type(self.capture_pipeline.segment_manager)()

        def unexpected_source(**kwargs):
            raise AssertionError(
                "A completed segment must not be captured again"
            )

        restarted_pipeline = CapturePipeline(
            segment_manager=restarted_manager,
            iq_storage=self.storage,
            source_factory=unexpected_source,
            decoder_pipeline=self.decoder_pipeline,
        )

        restarted_segments = restarted_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(restarted_segments), 1)
        self.assertEqual(restarted_segments[0]["id"], segment_id)
        self.assertEqual(restarted_segments[0]["status"], "completed")
        self.assertEqual(
            restarted_segments[0]["iq_file_path"],
            recording_path,
        )

        restart_result = restarted_pipeline.process_planned_segments(
            self.session_key
        )

        self.assertEqual(
            restart_result["segments_processed"],
            0,
        )
        self.assertEqual(restart_result["results"], [])

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT message_content, dedupe_key
                FROM messages
                WHERE capture_session_key = ?
                ORDER BY id
                """,
                (self.session_key,),
            ).fetchall()

        self.assertEqual(len(rows), 2)
        self.assertEqual(
            len({row["dedupe_key"] for row in rows}),
            2,
        )

    def test_storage_failure_is_persisted_in_sqlite(self):
        failing_storage = FailingEndToEndIQStorage(
            base_dir=self.root / "failed-raw",
            max_storage_bytes=10 * 1024 * 1024,
            min_free_bytes=0,
            chunk_size=1024,
        )

        pipeline = CapturePipeline(
            iq_storage=failing_storage,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "Synthetic end-to-end storage failure",
        ):
            pipeline.capture_segment(
                session_key=self.session_key,
                duration_seconds=0.1,
                source_options={
                    "sample_rate_hz": 48000,
                    "tone_frequency_hz": 6000,
                    "chunk_samples": 512,
                    "norad_id": 12345,
                    "satellite_name": "E2E Test Satellite",
                },
            )

        segments = pipeline.segment_manager.get_segments(
            self.session_key
        )

        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0]["status"], "failed")
        self.assertEqual(
            segments[0]["error_message"],
            "Synthetic end-to-end storage failure",
        )

        with database.get_connection() as connection:
            row = connection.execute(
                """
                SELECT status, error_message
                FROM capture_segments
                WHERE id = ?
                """,
                (segments[0]["id"],),
            ).fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(
            row["error_message"],
            "Synthetic end-to-end storage failure",
        )

if __name__ == "__main__":
    unittest.main()
