import unittest
import tempfile
import sqlite3
from app import database
from pathlib import Path
from app.gr_satellites_decoder import register_gr_satellites_decoder
from app.iq_storage import IQStorage
from unittest.mock import patch
from app.decoder_pipeline import DecoderPipeline
from app.decoder_registry import (
    DecoderDefinition,
    DecoderRegistry,
)


class TestDecoderPipeline(unittest.TestCase):

    def setUp(self):
        self.saved_messages = []

        def save_message(message):
            self.saved_messages.append(message)
            return len(self.saved_messages)

        self.save_message = save_message
        self.registry = DecoderRegistry()

        self.context = {
            "norad_id": 25544,
            "satellite_name": "ISS",
            "frequency_hz": 145800000,
            "modulation": "AFSK",
            "protocol": "AX25",
            "raw_file_path": "/tmp/test.iq",
            "capture_session_key": "test-session",
            "capture_segment_id": 42,
        }

    def register_decoder(self, decoder):
        self.registry.register(
            DecoderDefinition(
                name="test-decoder",
                protocols={"AX25"},
                modulations={"AFSK"},
                description="Synthetic test decoder",
                available=True,
                decoder=decoder,
                metadata={"version": "1.0"},
            )
        )

    def make_pipeline(self):
        return DecoderPipeline(
            registry=self.registry,
            message_saver=self.save_message,
        )

    def test_successful_decode(self):
        def decoder(iq_data, context):
            self.assertEqual(iq_data, b"\x01\x02\x03")
            return {
                "message_content": "Synthetic test message",
                "message_type": "test",
                "payload_hex": "010203",
            }

        self.register_decoder(decoder)

        result = self.make_pipeline().process(
            b"\x01\x02\x03",
            self.context,
        )

        self.assertEqual(result["status"], "decoded")
        self.assertEqual(result["messages_saved"], 1)
        self.assertEqual(len(self.saved_messages), 1)
        self.assertEqual(
            self.saved_messages[0]["message_content"],
            "Synthetic test message",
        )
        self.assertEqual(
            self.saved_messages[0]["decoder"],
            "test-decoder",
        )
        self.assertEqual(
            self.saved_messages[0]["capture_session_key"],
            "test-session",
        )
        self.assertEqual(
            self.saved_messages[0]["capture_segment_id"],
            42,
        )

    def test_reprocessing_same_segment_generates_same_dedupe_key(self):
        def decoder(iq_data, context):
            return {"message_content": "Repeated message"}

        self.register_decoder(decoder)
        pipeline = self.make_pipeline()

        first = pipeline.process(b"\x01\x02", self.context)
        first_key = self.saved_messages[0]["dedupe_key"]

        second = pipeline.process(b"\x01\x02", self.context)
        second_key = self.saved_messages[1]["dedupe_key"]

        self.assertEqual(first["status"], "decoded")
        self.assertEqual(second["status"], "decoded")
        self.assertEqual(first_key, second_key)
        self.assertIsNotNone(first_key)

    def test_different_outputs_have_different_dedupe_keys(self):
        def decoder(iq_data, context):
            return [
                {"message_content": "Message one"},
                {"message_content": "Message two"},
            ]

        self.register_decoder(decoder)

        self.make_pipeline().process(b"\x01\x02", self.context)

        first_key = self.saved_messages[0]["dedupe_key"]
        second_key = self.saved_messages[1]["dedupe_key"]

        self.assertIsNotNone(first_key)
        self.assertIsNotNone(second_key)
        self.assertNotEqual(first_key, second_key)

    def test_dedupe_key_is_none_without_segment_id(self):
        def decoder(iq_data, context):
            return {"message_content": "Message without segment"}

        self.register_decoder(decoder)
        context = dict(self.context)
        context.pop("capture_segment_id")

        self.make_pipeline().process(b"\x01\x02", context)

        self.assertIsNone(self.saved_messages[0]["dedupe_key"])

    def test_multiple_decoded_messages(self):
        def decoder(iq_data, context):
            return [
                {"message_content": "Message one"},
                {"message_content": "Message two"},
            ]

        self.register_decoder(decoder)

        result = self.make_pipeline().process(
            b"\x01\x02",
            self.context,
        )

        self.assertEqual(result["status"], "decoded")
        self.assertEqual(result["messages_saved"], 2)
        self.assertEqual(len(self.saved_messages), 2)

    def test_installed_gr_satellites_profile_is_selected(self):
        registry = DecoderRegistry()
        register_gr_satellites_decoder(registry)

        definition = registry.get("gr-satellites")

        self.assertIsNotNone(definition)
        self.assertTrue(definition.available)
        self.assertIn(22825, definition.supported_norad_ids)

        decoder_called = []

        def synthetic_decoder(iq_data, context):
            decoder_called.append(context["norad_id"])
            return {
                "message_content": "Profile selection verified",
                "message_type": "test",
            }

        definition.decoder = synthetic_decoder

        context = dict(self.context)
        context["norad_id"] = 22825
        context["satellite_name"] = "Test Satellite"

        result = DecoderPipeline(
            registry=registry,
            message_saver=self.save_message,
        ).process(b"\x01\x02", context)

        self.assertEqual(result["status"], "decoded")
        self.assertEqual(result["decoder"], "gr-satellites")
        self.assertEqual(decoder_called, [22825])

    def test_installed_gr_satellites_rejects_iss(self):
        registry = DecoderRegistry()
        register_gr_satellites_decoder(registry)

        definition = registry.get("gr-satellites")

        self.assertIsNotNone(definition)
        self.assertTrue(definition.available)
        self.assertNotIn(25544, definition.supported_norad_ids)

        result = DecoderPipeline(
            registry=registry,
            message_saver=self.save_message,
        ).process(b"\x01\x02", self.context)

        self.assertEqual(result["status"], "unsupported")
        self.assertIsNone(result["decoder"])
        self.assertEqual(
            self.saved_messages[0]["decode_status"],
            "unsupported",
        )

    def test_no_compatible_decoder(self):
        result = self.make_pipeline().process(
            b"\x01\x02",
            self.context,
        )

        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["messages_saved"], 1)
        self.assertEqual(
            self.saved_messages[0]["decode_status"],
            "unsupported",
        )
        self.assertEqual(
            self.saved_messages[0]["capture_session_key"],
            "test-session",
        )
        self.assertEqual(
            self.saved_messages[0]["capture_segment_id"],
            42,
        )

    def test_fallback_rejects_unsupported_norad_id(self):
        self.registry.register(
            DecoderDefinition(
                name="restricted-fallback",
                description="Fallback for a different satellite",
                available=True,
                decoder=lambda iq_data, context: {
                    "message_content": "Should not be decoded",
                },
                fallback=True,
                supported_norad_ids={43466},
            )
        )

        result = self.make_pipeline().process(
            b"\x01\x02",
            self.context,
        )

        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(result["decoder"], None)
        self.assertEqual(
            self.saved_messages[0]["decode_status"],
            "unsupported",
        )

    def test_decoder_exception(self):
        def decoder(iq_data, context):
            raise RuntimeError("Synthetic decoder failure")

        self.register_decoder(decoder)

        result = self.make_pipeline().process(
            b"\x01\x02",
            self.context,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 1)
        self.assertIn(
            "Synthetic decoder failure",
            result["error"],
        )

    def test_decoder_returns_no_messages(self):
        def decoder(iq_data, context):
            return None

        self.register_decoder(decoder)

        result = self.make_pipeline().process(
            b"\x01\x02",
            self.context,
        )

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["messages_saved"], 1)

    def test_invalid_decoder_output(self):
        def decoder(iq_data, context):
            return [123]

        self.register_decoder(decoder)

        result = self.make_pipeline().process(
            b"\x01\x02",
            self.context,
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 1)

    def test_invalid_iq_data(self):
        with self.assertRaises(TypeError):
            self.make_pipeline().process(
                "not bytes",
                self.context,
            )

    def test_empty_iq_data(self):
        with self.assertRaises(ValueError):
            self.make_pipeline().process(
                b"",
                self.context,
            )

    def test_missing_context_field(self):
        invalid_context = dict(self.context)
        invalid_context.pop("protocol")

        with self.assertRaises(ValueError):
            self.make_pipeline().process(
                b"\x01\x02",
                invalid_context,
            )

    def test_invalid_frequency(self):
        invalid_context = dict(self.context)
        invalid_context["frequency_hz"] = 0

        with self.assertRaises(ValueError):
            self.make_pipeline().process(
                b"\x01\x02",
                invalid_context,
            )

    def test_streaming_recording_decode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=temp_dir,
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
                chunk_size=4,
            )

            metadata = {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            }

            data = bytes(range(20))
            recording = storage.write_recording(
                data,
                metadata,
                recording_id="stream001",
            )

            received_chunks = []

            def decoder(iq_chunks, context):
                self.assertEqual(context["input_mode"], "stream")

                for chunk in iq_chunks:
                    received_chunks.append(chunk)

                self.assertEqual(b"".join(received_chunks), data)

                return {
                    "message_content": "Streaming decode successful",
                    "message_type": "test",
                }

            self.register_decoder(decoder)

            pipeline = DecoderPipeline(
                registry=self.registry,
                message_saver=self.save_message,
                iq_storage=storage,
            )

            result = pipeline.process_recording(
                recording["iq_file_path"],
                self.context,
                chunk_size=4,
            )

            self.assertEqual(result["status"], "decoded")
            self.assertEqual(result["messages_saved"], 1)
            self.assertEqual(
                self.saved_messages[0]["capture_session_key"],
                "test-session",
            )
            self.assertEqual(
                self.saved_messages[0]["capture_segment_id"],
                42,
            )
            self.assertEqual(
                [len(chunk) for chunk in received_chunks],
                [4, 4, 4, 4, 4],
            )

    def test_streaming_reprocessing_same_segment_generates_same_dedupe_key(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=temp_dir,
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
                chunk_size=4,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="dedupe001",
            )

            def decoder(iq_chunks, context):
                list(iq_chunks)
                return {"message_content": "Repeated message"}

            self.register_decoder(decoder)

            pipeline = DecoderPipeline(
                registry=self.registry,
                message_saver=self.save_message,
                iq_storage=storage,
            )

            first = pipeline.process_recording(
                recording["iq_file_path"],
                self.context,
                chunk_size=4,
            )
            second = pipeline.process_recording(
                recording["iq_file_path"],
                self.context,
                chunk_size=4,
            )

            self.assertEqual(first["status"], "decoded")
            self.assertEqual(second["status"], "decoded")
            self.assertEqual(
                self.saved_messages[0]["dedupe_key"],
                self.saved_messages[1]["dedupe_key"],
            )
            self.assertIsNotNone(
                self.saved_messages[0]["dedupe_key"]
            )

    def test_streaming_different_outputs_have_different_dedupe_keys(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=temp_dir,
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
                chunk_size=4,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="dedupe002",
            )

            def decoder(iq_chunks, context):
                list(iq_chunks)
                return [
                    {"message_content": "Message one"},
                    {"message_content": "Message two"},
                ]

            self.register_decoder(decoder)

            pipeline = DecoderPipeline(
                registry=self.registry,
                message_saver=self.save_message,
                iq_storage=storage,
            )

            result = pipeline.process_recording(
                recording["iq_file_path"],
                self.context,
                chunk_size=4,
            )

            self.assertEqual(result["status"], "decoded")
            self.assertEqual(len(self.saved_messages), 2)
            self.assertNotEqual(
                self.saved_messages[0]["dedupe_key"],
                self.saved_messages[1]["dedupe_key"],
            )

    def test_streaming_recording_without_storage(self):
        pipeline = self.make_pipeline()

        with self.assertRaises(Exception):
            pipeline.process_recording(
                "/tmp/missing.iq",
                self.context,
            )

    def test_streaming_recording_without_decoder(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=temp_dir,
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="unsupported001",
            )

            pipeline = DecoderPipeline(
                registry=self.registry,
                message_saver=self.save_message,
                iq_storage=storage,
            )

            result = pipeline.process_recording(
                recording["iq_file_path"],
                self.context,
            )

            self.assertEqual(result["status"], "unsupported")
            self.assertEqual(result["messages_saved"], 1)

    def test_streaming_recording_rejects_unsupported_norad_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=temp_dir,
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="restricted001",
            )

            self.registry.register(
                DecoderDefinition(
                    name="restricted-fallback",
                    description="Fallback for a different satellite",
                    available=True,
                    decoder=lambda iq_chunks, context: {
                        "message_content": "Should not be decoded",
                    },
                    fallback=True,
                    supported_norad_ids={43466},
                )
            )

            pipeline = DecoderPipeline(
                registry=self.registry,
                message_saver=self.save_message,
                iq_storage=storage,
            )

            result = pipeline.process_recording(
                recording["iq_file_path"],
                self.context,
            )

            self.assertEqual(result["status"], "unsupported")
            self.assertIsNone(result["decoder"])
            self.assertEqual(
                self.saved_messages[0]["decode_status"],
                "unsupported",
            )

    def test_streaming_recording_file_metadata(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=temp_dir,
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="metadata001",
            )

            def decoder(iq_chunks, context):
                self.assertEqual(
                    context["iq_recording"]["file_size_bytes"],
                    4,
                )
                self.assertEqual(
                    context["raw_file_path"],
                    recording["iq_file_path"],
                )
                list(iq_chunks)
                return {"message_content": "Metadata verified"}

            self.register_decoder(decoder)

            pipeline = DecoderPipeline(
                registry=self.registry,
                message_saver=self.save_message,
                iq_storage=storage,
            )

            result = pipeline.process_recording(
                recording["iq_file_path"],
                self.context,
            )

            self.assertEqual(result["status"], "decoded")

class TestDecoderPipelineDatabaseIntegration(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = (
            Path(self.temp_dir.name) / "decoder_integration.db"
        )

        self.database_patch = patch.object(
            database,
            "DATABASE_PATH",
            self.database_path,
        )
        self.database_patch.start()

        self.addCleanup(self.database_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

        database.initialize_database()

        self.registry = DecoderRegistry()
        self.context = {
            "norad_id": 25544,
            "satellite_name": "ISS",
            "frequency_hz": 145800000,
            "modulation": "AFSK",
            "protocol": "AX25",
            "raw_file_path": "/tmp/integration-test.iq",
            "capture_session_key": "integration-session",
            "capture_segment_id": 987,
        }

    def register_decoder(self, decoder):
        self.registry.register(
            DecoderDefinition(
                name="integration-decoder",
                protocols={"AX25"},
                modulations={"AFSK"},
                description="Database integration test decoder",
                available=True,
                decoder=decoder,
                metadata={"version": "1.0"},
            )
        )

    def make_pipeline(self):
        return DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
        )

    def _create_decode_job_capture(self):
        session_key = "decode-job-integration-session"
        session = {
            "start_at": "2030-01-01T10:00:00+00:00",
            "end_at": "2030-01-01T10:10:00+00:00",
            "center_frequency_hz": 145800000,
            "low_hz": 145800000,
            "high_hz": 145800000,
            "bandwidth_hz": 2000000,
        }
        database.create_capture_session(session, session_key)
        segment_id = database.create_capture_segment(
            session_key,
            segment_index=1,
            sample_rate_hz=48000,
            center_frequency_hz=145800000,
        )
        context = dict(self.context)
        context["capture_session_key"] = session_key
        context["capture_segment_id"] = segment_id
        return context, session_key, segment_id

    def test_unsupported_recording_does_not_create_decode_job(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        storage = IQStorage(
            base_dir=Path(self.temp_dir.name) / "raw",
            max_storage_bytes=1024 * 1024,
            min_free_bytes=0,
            chunk_size=4,
        )
        recording = storage.write_recording(
            b"\\x01\\x02\\x03\\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="decode-job-unsupported",
        )

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=storage,
        )

        result = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )

        jobs = database.get_decode_jobs_for_segment(segment_id)
        session_after = database.get_capture_session(session_key)
        segment_after = database.get_capture_segment(segment_id)

        self.assertEqual(result["status"], "unsupported")
        self.assertEqual(jobs, [])
        self.assertEqual(session_after["status"], "planned")
        self.assertEqual(segment_after["status"], "planned")

    def test_partial_decode_job_is_not_retried(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        storage = IQStorage(
            base_dir=Path(self.temp_dir.name) / "raw",
            max_storage_bytes=1024 * 1024,
            min_free_bytes=0,
            chunk_size=4,
        )
        recording = storage.write_recording(
            b"\\x01\\x02\\x03\\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="decode-job-partial",
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(1)
            list(chunks)
            return []

        self.register_decoder(decoder)
        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=storage,
        )

        first = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )
        second = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )

        jobs = database.get_decode_jobs_for_segment(segment_id)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(second["status"], "partial")
        self.assertTrue(second["already_processed"])
        self.assertEqual(len(decoder_calls), 1)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["status"], "partial")
        self.assertEqual(jobs[0]["attempt_count"], 1)

    def test_database_write_error_fails_job_and_allows_retry(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        storage = IQStorage(
            base_dir=Path(self.temp_dir.name) / "raw",
            max_storage_bytes=1024 * 1024,
            min_free_bytes=0,
            chunk_size=4,
        )
        recording = storage.write_recording(
            b"\\x01\\x02\\x03\\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="decode-job-db-error",
        )

        self.register_decoder(
            lambda chunks, decoder_context: (
                list(chunks)
                and {
                    "message_content": "Database retry success",
                    "message_type": "test",
                }
            )
        )

        saver_calls = []

        def failing_then_successful_saver(message):
            saver_calls.append(1)
            if len(saver_calls) == 1:
                raise RuntimeError("Simulated database write failure")
            return database.save_message(message)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=failing_then_successful_saver,
            iq_storage=storage,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "Simulated database write failure",
        ):
            pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
                track_decode_job=True,
            )

        jobs_after_failure = database.get_decode_jobs_for_segment(
            segment_id
        )
        self.assertEqual(len(jobs_after_failure), 1)
        self.assertEqual(jobs_after_failure[0]["status"], "failed")
        self.assertEqual(jobs_after_failure[0]["attempt_count"], 1)

        result = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )

        jobs_after_retry = database.get_decode_jobs_for_segment(
            segment_id
        )
        self.assertEqual(result["status"], "decoded")
        self.assertEqual(len(jobs_after_retry), 1)
        self.assertEqual(jobs_after_retry[0]["status"], "decoded")
        self.assertEqual(jobs_after_retry[0]["attempt_count"], 2)
        self.assertEqual(
            jobs_after_failure[0]["id"],
            jobs_after_retry[0]["id"],
        )
        self.assertEqual(len(saver_calls), 2)

    def test_failed_decode_job_retries_same_row_and_succeeds(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        storage = IQStorage(
            base_dir=Path(self.temp_dir.name) / "raw",
            max_storage_bytes=1024 * 1024,
            min_free_bytes=0,
            chunk_size=4,
        )
        recording = storage.write_recording(
            b"\\x01\\x02\\x03\\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="decode-job-retry",
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(1)
            list(chunks)
            if len(decoder_calls) == 1:
                raise RuntimeError("Temporary decoder failure")
            return {
                "message_content": "Recovered after retry",
                "message_type": "test",
            }

        self.register_decoder(decoder)
        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=storage,
        )

        first = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )
        jobs_after_failure = database.get_decode_jobs_for_segment(
            segment_id
        )

        second = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )
        jobs_after_success = database.get_decode_jobs_for_segment(
            segment_id
        )

        self.assertEqual(first["status"], "failed")
        self.assertEqual(len(jobs_after_failure), 1)
        self.assertEqual(jobs_after_failure[0]["status"], "failed")
        self.assertEqual(jobs_after_failure[0]["attempt_count"], 1)

        self.assertEqual(second["status"], "decoded")
        self.assertEqual(len(jobs_after_success), 1)
        self.assertEqual(jobs_after_success[0]["status"], "decoded")
        self.assertEqual(jobs_after_success[0]["attempt_count"], 2)
        self.assertEqual(len(decoder_calls), 2)
        self.assertEqual(
            jobs_after_failure[0]["id"],
            jobs_after_success[0]["id"],
        )

    def test_completed_decode_job_is_not_processed_again(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        storage = IQStorage(
            base_dir=Path(self.temp_dir.name) / "raw",
            max_storage_bytes=1024 * 1024,
            min_free_bytes=0,
            chunk_size=4,
        )
        recording = storage.write_recording(
            b"\\x01\\x02\\x03\\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="decode-job-no-repeat",
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(1)
            return list(chunks) and {
                "message_content": "Do not decode twice",
                "message_type": "test",
            }

        self.register_decoder(decoder)
        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=storage,
        )

        first = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )
        second = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )

        jobs = database.get_decode_jobs_for_segment(segment_id)
        self.assertEqual(first["status"], "decoded")
        self.assertEqual(second["status"], "decoded")
        self.assertTrue(second["already_processed"])
        self.assertEqual(len(decoder_calls), 1)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["status"], "decoded")
        self.assertEqual(jobs[0]["attempt_count"], 1)

    def test_streaming_decode_creates_and_completes_decode_job(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        storage = IQStorage(
            base_dir=Path(self.temp_dir.name) / "raw",
            max_storage_bytes=1024 * 1024,
            min_free_bytes=0,
            chunk_size=4,
        )
        recording = storage.write_recording(
            b"\\x01\\x02\\x03\\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="decode-job-success",
        )

        self.register_decoder(
            lambda chunks, decoder_context: (
                list(chunks)
                and {
                    "message_content": "Decode job success",
                    "message_type": "test",
                    "payload_hex": "010203",
                }
            )
        )
        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=storage,
        )

        result = pipeline.process_recording(
            recording["iq_file_path"],
            context,
            chunk_size=4,
            track_decode_job=True,
        )

        jobs = database.get_decode_jobs_for_segment(segment_id)
        self.assertEqual(result["status"], "decoded")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["status"], "decoded")
        self.assertEqual(jobs[0]["attempt_count"], 1)
        self.assertEqual(jobs[0]["decoder_name"], "integration-decoder")
        self.assertEqual(jobs[0]["decoder_version"], "1.0")

        session_after = database.get_capture_session(session_key)
        segment_after = database.get_capture_segment(segment_id)
        self.assertEqual(session_after["status"], "planned")
        self.assertEqual(segment_after["status"], "planned")

    def test_reprocessing_segment_creates_only_one_database_row(self):
        def decoder(iq_data, context):
            return {
                "message_content": "Integration repeated message",
                "message_type": "test",
                "payload_hex": "010203",
            }

        self.register_decoder(decoder)
        pipeline = self.make_pipeline()

        first = pipeline.process(b"\x01\x02\x03", self.context)
        second = pipeline.process(b"\x01\x02\x03", self.context)

        self.assertEqual(first["status"], "decoded")
        self.assertEqual(second["status"], "decoded")
        self.assertEqual(first["message_ids"], second["message_ids"])

        with database.get_connection() as connection:
            count = connection.execute(
                """
                SELECT COUNT(*)
                FROM messages
                WHERE dedupe_key IS NOT NULL
                """
            ).fetchone()[0]

        self.assertEqual(count, 1)

    def test_new_decoder_version_creates_new_database_row(self):
        def decoder(iq_data, context):
            return {
                "message_content": "Versioned decoder message",
                "message_type": "test",
                "payload_hex": "010203",
            }

        first_registry = DecoderRegistry()
        first_registry.register(
            DecoderDefinition(
                name="integration-decoder",
                protocols={"AX25"},
                modulations={"AFSK"},
                description="Decoder version test",
                available=True,
                decoder=decoder,
                metadata={"version": "1.0"},
            )
        )

        second_registry = DecoderRegistry()
        second_registry.register(
            DecoderDefinition(
                name="integration-decoder",
                protocols={"AX25"},
                modulations={"AFSK"},
                description="Decoder version test",
                available=True,
                decoder=decoder,
                metadata={"version": "2.0"},
            )
        )

        first_pipeline = DecoderPipeline(
            registry=first_registry,
            message_saver=database.save_message,
        )
        second_pipeline = DecoderPipeline(
            registry=second_registry,
            message_saver=database.save_message,
        )

        first = first_pipeline.process(
            b"\x01\x02\x03",
            self.context,
        )
        second = second_pipeline.process(
            b"\x01\x02\x03",
            self.context,
        )

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT decoder_version, dedupe_key
                FROM messages
                WHERE dedupe_key IS NOT NULL
                ORDER BY id
                """
            ).fetchall()

        self.assertEqual(first["status"], "decoded")
        self.assertEqual(second["status"], "decoded")
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [row["decoder_version"] for row in rows],
            ["1.0", "2.0"],
        )
        self.assertNotEqual(
            rows[0]["dedupe_key"],
            rows[1]["dedupe_key"],
        )

    def test_retry_after_partial_database_failure_does_not_duplicate_messages(self):
        def decoder(iq_data, context):
            return [
                {
                    "message_content": "First retry message",
                    "message_type": "test",
                },
                {
                    "message_content": "Second retry message",
                    "message_type": "test",
                },
            ]

        self.register_decoder(decoder)

        save_calls = 0

        def failing_once_saver(message):
            nonlocal save_calls
            save_calls += 1

            if save_calls == 2:
                raise sqlite3.OperationalError(
                    "Synthetic temporary database failure"
                )

            return database.save_message(message)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=failing_once_saver,
        )

        with self.assertRaisesRegex(
            sqlite3.OperationalError,
            "Synthetic temporary database failure",
        ):
            pipeline.process(b"\x01\x02\x03", self.context)

        result = pipeline.process(b"\x01\x02\x03", self.context)

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT message_content, dedupe_key
                FROM messages
                ORDER BY id
                """
            ).fetchall()

        self.assertEqual(result["status"], "decoded")
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [row["message_content"] for row in rows],
            ["First retry message", "Second retry message"],
        )
        self.assertEqual(
            len({row["dedupe_key"] for row in rows}),
            2,
        )

    def test_database_write_failure_propagates_after_first_saved_message(self):
        def decoder(iq_data, context):
            return [
                {
                    "message_content": "First saved message",
                    "message_type": "test",
                },
                {
                    "message_content": "Second message fails",
                    "message_type": "test",
                },
            ]

        self.register_decoder(decoder)

        save_calls = 0

        def failing_saver(message):
            nonlocal save_calls
            save_calls += 1

            if save_calls == 2:
                raise sqlite3.OperationalError(
                    "Synthetic database write failure"
                )

            return database.save_message(message)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=failing_saver,
        )

        with self.assertRaisesRegex(
            sqlite3.OperationalError,
            "Synthetic database write failure",
        ):
            pipeline.process(b"\x01\x02\x03", self.context)

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT message_content, dedupe_key
                FROM messages
                ORDER BY id
                """
            ).fetchall()

        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0]["message_content"],
            "First saved message",
        )
        self.assertIsNotNone(rows[0]["dedupe_key"])

    def test_invalid_output_preserves_valid_messages_and_saves_partial_status(self):
        def decoder(iq_data, context):
            return [
                {
                    "message_content": "Valid message one",
                    "message_type": "test",
                },
                "invalid decoder output",
                {
                    "message_content": "Valid message two",
                    "message_type": "test",
                },
            ]

        self.register_decoder(decoder)
        result = self.make_pipeline().process(
            b"\x01\x02\x03",
            self.context,
        )

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["messages_saved"], 3)
        self.assertEqual(len(result["errors"]), 1)

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT message_content, decode_status, dedupe_key
                FROM messages
                ORDER BY id
                """
            ).fetchall()

        self.assertEqual(len(rows), 3)

        decoded_rows = [
            row for row in rows
            if row["dedupe_key"] is not None
        ]
        status_rows = [
            row for row in rows
            if row["dedupe_key"] is None
        ]

        self.assertEqual(len(decoded_rows), 2)
        self.assertEqual(len(status_rows), 1)

        self.assertEqual(
            {row["message_content"] for row in decoded_rows},
            {"Valid message one", "Valid message two"},
        )
        self.assertEqual(
            status_rows[0]["decode_status"],
            "partial",
        )

    def test_different_outputs_are_both_saved_to_database(self):
        def decoder(iq_data, context):
            return [
                {
                    "message_content": "Integration message one",
                    "message_type": "test",
                    "payload_hex": "010203",
                },
                {
                    "message_content": "Integration message two",
                    "message_type": "test",
                    "payload_hex": "040506",
                },
            ]

        self.register_decoder(decoder)

        result = self.make_pipeline().process(
            b"\x01\x02\x03",
            self.context,
        )

        self.assertEqual(result["status"], "decoded")
        self.assertEqual(len(result["message_ids"]), 2)

        with database.get_connection() as connection:
            rows = connection.execute(
                """
                SELECT id, message_content, dedupe_key
                FROM messages
                WHERE dedupe_key IS NOT NULL
                ORDER BY id
                """
            ).fetchall()

        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["dedupe_key"], rows[1]["dedupe_key"])
        self.assertEqual(
            {row["message_content"] for row in rows},
            {
                "Integration message one",
                "Integration message two",
            },
        )

    def test_reprocessing_same_recording_creates_only_one_database_row(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=Path(temp_dir) / "raw",
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
                chunk_size=4,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="db-stream-dedupe",
            )

            registry = DecoderRegistry()
            registry.register(
                DecoderDefinition(
                    name="test-stream-decoder",
                    protocols={"AX25"},
                    modulations={"AFSK"},
                    description="Database integration test",
                    available=True,
                    decoder=lambda chunks, context: (
                        list(chunks)
                        and {"message_content": "Repeated stream message"}
                    ),
                    metadata={"version": "1.0"},
                )
            )

            pipeline = DecoderPipeline(
                registry=registry,
                message_saver=database.save_message,
                iq_storage=storage,
            )

            context = {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "frequency_hz": 145800000,
                "modulation": "AFSK",
                "protocol": "AX25",
                "capture_session_key": "stream-test-session",
                "capture_segment_id": 501,
            }

            first = pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
            )
            second = pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
            )

            with database.get_connection() as connection:
                rows = connection.execute(
                    "SELECT id, message_content FROM messages"
                ).fetchall()

            self.assertEqual(first["status"], "decoded")
            self.assertEqual(second["status"], "decoded")
            self.assertEqual(len(rows), 1)
            self.assertEqual(first["message_ids"], second["message_ids"])
            self.assertEqual(
                rows[0]["message_content"],
                "Repeated stream message",
            )

    def test_streaming_retry_after_partial_database_failure_does_not_duplicate_messages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=Path(temp_dir) / "raw",
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
                chunk_size=4,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="db-stream-retry",
            )

            registry = DecoderRegistry()
            registry.register(
                DecoderDefinition(
                    name="test-stream-retry-decoder",
                    protocols={"AX25"},
                    modulations={"AFSK"},
                    description="Streaming retry test",
                    available=True,
                    decoder=lambda chunks, context: (
                        list(chunks)
                        and [
                            {
                                "message_content": "First stream retry message",
                                "message_type": "test",
                            },
                            {
                                "message_content": "Second stream retry message",
                                "message_type": "test",
                            },
                        ]
                    ),
                    metadata={"version": "1.0"},
                )
            )

            save_calls = 0

            def failing_once_saver(message):
                nonlocal save_calls
                save_calls += 1

                if save_calls == 2:
                    raise sqlite3.OperationalError(
                        "Synthetic temporary streaming database failure"
                    )

                return database.save_message(message)

            pipeline = DecoderPipeline(
                registry=registry,
                message_saver=failing_once_saver,
                iq_storage=storage,
            )

            context = {
                **self.context,
                "capture_session_key": "stream-retry-session",
                "capture_segment_id": 505,
            }

            with self.assertRaisesRegex(
                sqlite3.OperationalError,
                "Synthetic temporary streaming database failure",
            ):
                pipeline.process_recording(
                    recording["iq_file_path"],
                    context,
                    chunk_size=4,
                )

            result = pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
            )

            with database.get_connection() as connection:
                rows = connection.execute(
                    """
                    SELECT message_content, dedupe_key
                    FROM messages
                    ORDER BY id
                    """
                ).fetchall()

            self.assertEqual(result["status"], "decoded")
            self.assertEqual(len(rows), 2)
            self.assertEqual(
                [row["message_content"] for row in rows],
                [
                    "First stream retry message",
                    "Second stream retry message",
                ],
            )
            self.assertEqual(
                len({row["dedupe_key"] for row in rows}),
                2,
            )

    def test_streaming_database_write_failure_propagates_after_first_saved_message(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=Path(temp_dir) / "raw",
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
                chunk_size=4,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="db-stream-write-failure",
            )

            registry = DecoderRegistry()
            registry.register(
                DecoderDefinition(
                    name="test-stream-failure-decoder",
                    protocols={"AX25"},
                    modulations={"AFSK"},
                    description="Streaming database failure test",
                    available=True,
                    decoder=lambda chunks, context: (
                        list(chunks)
                        and [
                            {"message_content": "First stream message"},
                            {"message_content": "Second stream message"},
                        ]
                    ),
                    metadata={"version": "1.0"},
                )
            )

            save_calls = 0

            def failing_saver(message):
                nonlocal save_calls
                save_calls += 1

                if save_calls == 2:
                    raise sqlite3.OperationalError(
                        "Synthetic streaming database failure"
                    )

                return database.save_message(message)

            pipeline = DecoderPipeline(
                registry=registry,
                message_saver=failing_saver,
                iq_storage=storage,
            )

            context = {
                **self.context,
                "capture_session_key": "stream-failure-session",
                "capture_segment_id": 504,
            }

            with self.assertRaisesRegex(
                sqlite3.OperationalError,
                "Synthetic streaming database failure",
            ):
                pipeline.process_recording(
                    recording["iq_file_path"],
                    context,
                    chunk_size=4,
                )

            with database.get_connection() as connection:
                rows = connection.execute(
                    """
                    SELECT message_content, dedupe_key
                    FROM messages
                    ORDER BY id
                    """
                ).fetchall()

            self.assertEqual(len(rows), 1)
            self.assertEqual(
                rows[0]["message_content"],
                "First stream message",
            )
            self.assertIsNotNone(rows[0]["dedupe_key"])

    def test_streaming_recording_saves_different_outputs_separately(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=Path(temp_dir) / "raw",
                max_storage_bytes=1024 * 1024,
                min_free_bytes=0,
                chunk_size=4,
            )

            recording = storage.write_recording(
                b"\x01\x02\x03\x04",
                {
                    "norad_id": 25544,
                    "satellite_name": "ISS",
                    "center_frequency_hz": 145800000,
                    "sample_rate_hz": 48000,
                    "sample_format": "ci8_interleaved",
                    "device_name": "Test Source",
                },
                recording_id="db-stream-multiple",
            )

            registry = DecoderRegistry()
            registry.register(
                DecoderDefinition(
                    name="test-stream-decoder",
                    protocols={"AX25"},
                    modulations={"AFSK"},
                    description="Database integration test",
                    available=True,
                    decoder=lambda chunks, context: (
                        list(chunks)
                        and [
                            {"message_content": "Stream message one"},
                            {"message_content": "Stream message two"},
                        ]
                    ),
                    metadata={"version": "1.0"},
                )
            )

            pipeline = DecoderPipeline(
                registry=registry,
                message_saver=database.save_message,
                iq_storage=storage,
            )

            context = {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "frequency_hz": 145800000,
                "modulation": "AFSK",
                "protocol": "AX25",
                "capture_session_key": "stream-test-session",
                "capture_segment_id": 502,
            }

            result = pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
            )

            with database.get_connection() as connection:
                rows = connection.execute(
                    """
                    SELECT message_content, dedupe_key
                    FROM messages
                    ORDER BY id
                    """
                ).fetchall()

            self.assertEqual(result["status"], "decoded")
            self.assertEqual(len(rows), 2)
            self.assertEqual(
                [row["message_content"] for row in rows],
                ["Stream message one", "Stream message two"],
            )
            self.assertNotEqual(
                rows[0]["dedupe_key"],
                rows[1]["dedupe_key"],
            )

if __name__ == "__main__":
    unittest.main()
