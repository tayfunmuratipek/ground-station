import json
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
        context["frequency_hz"] = 436795000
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
                data_formats={"AX25"},
                supported_symbol_rates={1200},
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

    def test_recording_decode_job_persists_retry_context(self):
        import json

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
            b"\x01\x02\x03\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="decode-job-context",
        )

        def decoder(chunks, decoder_context):
            list(chunks)
            raise RuntimeError("Synthetic decoder failure")

        self.registry.register(
            DecoderDefinition(
                name="integration-decoder",
                protocols={"AX25"},
                modulations={"AFSK"},
                data_formats={"ci8_interleaved"},
                supported_symbol_rates={1200},
                description="Retry context integration test",
                available=True,
                decoder=decoder,
                metadata={"version": "1.0"},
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
            data_formats=["ci8_interleaved"],
            symbol_rate=1200,
            chunk_size=4,
            track_decode_job=True,
        )

        self.assertEqual(result["status"], "failed")

        jobs = database.get_decode_jobs_for_segment(
            segment_id
        )

        self.assertEqual(len(jobs), 1)

        job = jobs[0]

        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 1)
        self.assertEqual(job["norad_id"], 25544)
        self.assertEqual(
            job["decoder_name"],
            "integration-decoder",
        )
        self.assertEqual(job["decoder_version"], "1.0")
        self.assertEqual(
            job["capture_session_key"],
            session_key,
        )
        self.assertEqual(
            job["capture_segment_id"],
            segment_id,
        )

        saved_context = json.loads(job["decode_context"])

        expected_context = pipeline._normalize_context(
            context
        )

        expected_context["raw_file_path"] = (
            recording["iq_file_path"]
        )

        self.assertEqual(
            saved_context,
            {
                "iq_file_path": str(
                    recording["iq_file_path"]
                ),
                "iq_sha256": recording["sha256"],
                "context": expected_context,
                "data_formats": ["ci8_interleaved"],
                "symbol_rate": 1200,
                "chunk_size": 4,
            },
        )

        self.assertIsNotNone(job["next_retry_at"])

        database.initialize_database()

        self.assertEqual(
            database.get_decode_job(job["id"]),
            job,
        )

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
                    jobs_after_failure[0]["id"],
                ),
            )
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
                    jobs_after_failure[0]["id"],
                ),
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

    def test_retry_decode_job_recovers_unavailable_decoder(self):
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
            b"\x01\x02\x03\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="unavailable-decoder-retry",
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(b"".join(chunks))

            return {
                "message_content": "Decoder recovered",
                "message_type": "test",
            }

        self.register_decoder(decoder)

        definition = self.registry.get(
            "integration-decoder"
        )

        self.assertIsNotNone(definition)
        definition.available = False

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=storage,
        )

        normalized_context = pipeline._normalize_context(
            context
        )

        normalized_context["raw_file_path"] = (
            recording["iq_file_path"]
        )

        job_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key=session_key,
            norad_id=25544,
            decoder_name=definition.name,
            decoder_version=str(
                definition.metadata.get("version")
                or "unknown"
            ),
            decode_context={
                "iq_file_path": recording["iq_file_path"],
                "context": normalized_context,
                "data_formats": [],
                "symbol_rate": None,
                "chunk_size": 4,
            },
        )

        original_job = database.get_decode_job(job_id)

        result = pipeline.retry_decode_job(job_id)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 0)

        self.assertEqual(
            result["error"],
            "Original decoder is unavailable",
        )

        self.assertEqual(decoder_calls, [])

        failed_job = database.get_decode_job(job_id)

        self.assertEqual(failed_job["attempt_count"], 1)
        self.assertIsNotNone(failed_job["next_retry_at"])

        definition.available = True

        early = pipeline.retry_decode_job(job_id)

        self.assertTrue(early["already_processed"])
        self.assertEqual(decoder_calls, [])

        self.assertEqual(
            database.get_decode_job(job_id),
            failed_job,
        )

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET next_retry_at = ?
                WHERE id = ?
                  AND status = 'failed'
                """,
                ("2000-01-01T00:00:00+00:00", job_id),
            )

        result = pipeline.retry_decode_job(job_id)

        self.assertEqual(
            result["status"],
            "decoded",
            repr(result),
        )

        self.assertEqual(result["messages_saved"], 1)

        self.assertEqual(
            decoder_calls,
            [b"\x01\x02\x03\x04"],
        )

        final_job = database.get_decode_job(job_id)

        self.assertEqual(final_job["id"], job_id)
        self.assertEqual(final_job["status"], "decoded")
        self.assertEqual(final_job["attempt_count"], 2)
        self.assertIsNone(final_job["next_retry_at"])
        self.assertIsNone(final_job["last_error"])

        self.assertEqual(
            final_job["decode_context"],
            original_job["decode_context"],
        )

        self.assertEqual(
            len(
                database.get_decode_jobs_for_segment(
                    segment_id
                )
            ),
            1,
        )

    def test_retry_decode_job_unavailable_storage_uses_backoff(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(True)
            raise AssertionError(
                "Decoder must not run without IQ storage"
            )

        self.register_decoder(decoder)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
        )

        normalized_context = pipeline._normalize_context(
            context
        )

        normalized_context["raw_file_path"] = "/tmp/test.iq"

        job_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key=session_key,
            norad_id=25544,
            decoder_name="integration-decoder",
            decoder_version="1.0",
            decode_context={
                "iq_file_path": "/tmp/test.iq",
                "context": normalized_context,
                "data_formats": [],
                "symbol_rate": None,
                "chunk_size": 4,
            },
        )

        original_job = database.get_decode_job(job_id)

        for attempt, expected_delay in (
            (1, 60),
            (2, 300),
            (3, None),
        ):
            if attempt > 1:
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
                            job_id,
                        ),
                    )

            result = pipeline.retry_decode_job(job_id)

            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["messages_saved"], 0)

            self.assertEqual(
                result["error"],
                "IQ storage is unavailable",
            )

            job = database.get_decode_job(job_id)

            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["attempt_count"], attempt)

            self.assertEqual(
                job["decode_context"],
                original_job["decode_context"],
            )

            if expected_delay is None:
                self.assertIsNone(job["next_retry_at"])
            else:
                from datetime import datetime

                retry_at = datetime.fromisoformat(
                    job["next_retry_at"]
                )

                completed_at = datetime.fromisoformat(
                    job["completed_at"]
                )

                self.assertEqual(
                    (retry_at - completed_at).total_seconds(),
                    expected_delay,
                )

            self.assertFalse(
                database.start_decode_job(job_id)
            )

        self.assertEqual(decoder_calls, [])

        final_job = database.get_decode_job(job_id)

        self.assertEqual(final_job["attempt_count"], 3)
        self.assertIsNone(final_job["next_retry_at"])

        repeated = pipeline.retry_decode_job(job_id)

        self.assertTrue(repeated["already_processed"])

        self.assertEqual(
            database.get_decode_job(job_id),
            final_job,
        )

        self.assertEqual(
            len(
                database.get_decode_jobs_for_segment(
                    segment_id
                )
            ),
            1,
        )

    def test_retry_decode_job_missing_decoder_is_terminal(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        decoder_calls = []

        def alternative_decoder(chunks, decoder_context):
            decoder_calls.append(True)
            raise AssertionError(
                "Alternative decoder must not run"
            )

        self.register_decoder(alternative_decoder)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
        )

        normalized_context = pipeline._normalize_context(
            context
        )

        normalized_context["raw_file_path"] = "/tmp/test.iq"

        job_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key=session_key,
            norad_id=25544,
            decoder_name="missing-original-decoder",
            decoder_version="1.0",
            decode_context={
                "iq_file_path": "/tmp/test.iq",
                "context": normalized_context,
                "data_formats": [],
                "symbol_rate": None,
                "chunk_size": 4,
            },
        )

        original_job = database.get_decode_job(job_id)

        result = pipeline.retry_decode_job(job_id)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 0)

        self.assertEqual(
            result["error"],
            "Original decoder is not registered",
        )

        self.assertEqual(decoder_calls, [])

        final_job = database.get_decode_job(job_id)

        self.assertEqual(final_job["status"], "failed")
        self.assertEqual(final_job["attempt_count"], 1)
        self.assertIsNone(final_job["next_retry_at"])

        self.assertEqual(
            final_job["decoder_name"],
            original_job["decoder_name"],
        )

        self.assertEqual(
            final_job["decode_context"],
            original_job["decode_context"],
        )

        self.assertEqual(
            final_job["last_error"],
            result["error"],
        )

        self.assertFalse(
            database.start_decode_job(job_id)
        )

        repeated = pipeline.retry_decode_job(job_id)

        self.assertTrue(repeated["already_processed"])
        self.assertEqual(decoder_calls, [])

        self.assertEqual(
            database.get_decode_job(job_id),
            final_job,
        )

        self.assertEqual(
            len(
                database.get_decode_jobs_for_segment(
                    segment_id
                )
            ),
            1,
        )

    def test_retry_decode_job_rejects_decoder_version_mismatch(self):
        import json

        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(True)
            raise AssertionError(
                "Decoder must not run with a different version"
            )

        self.register_decoder(decoder)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
        )

        normalized_context = pipeline._normalize_context(
            context
        )

        normalized_context["raw_file_path"] = "/tmp/test.iq"

        saved_context = {
            "iq_file_path": "/tmp/test.iq",
            "context": normalized_context,
            "data_formats": [],
            "symbol_rate": None,
            "chunk_size": 4,
        }

        job_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key=session_key,
            norad_id=25544,
            decoder_name="integration-decoder",
            decoder_version="0.9",
            decode_context=saved_context,
        )

        original_job = database.get_decode_job(job_id)

        result = pipeline.retry_decode_job(job_id)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 0)

        self.assertEqual(
            result["error"],
            "Original decoder version does not match",
        )

        self.assertEqual(decoder_calls, [])

        final_job = database.get_decode_job(job_id)

        self.assertEqual(final_job["status"], "failed")
        self.assertEqual(final_job["attempt_count"], 1)
        self.assertIsNone(final_job["next_retry_at"])

        self.assertEqual(
            final_job["decoder_version"],
            "0.9",
        )

        self.assertEqual(
            final_job["decode_context"],
            original_job["decode_context"],
        )

        self.assertEqual(
            json.loads(final_job["decode_context"]),
            saved_context,
        )

        self.assertEqual(
            final_job["last_error"],
            result["error"],
        )

        self.assertFalse(
            database.start_decode_job(job_id)
        )

        repeated = pipeline.retry_decode_job(job_id)

        self.assertTrue(repeated["already_processed"])
        self.assertEqual(decoder_calls, [])

        self.assertEqual(
            database.get_decode_job(job_id),
            final_job,
        )

        self.assertEqual(
            len(
                database.get_decode_jobs_for_segment(
                    segment_id
                )
            ),
            1,
        )

    def test_retry_decode_job_rejects_corrupted_context(self):
        import json

        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(True)
            raise AssertionError(
                "Decoder must not run with corrupted context"
            )

        self.register_decoder(decoder)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
        )

        normalized_context = pipeline._normalize_context(
            context
        )

        normalized_context["raw_file_path"] = "/tmp/test.iq"

        valid_context = {
            "iq_file_path": "/tmp/test.iq",
            "context": normalized_context,
            "data_formats": [],
            "symbol_rate": None,
            "chunk_size": 4,
        }

        cases = [
            ("Malformed JSON", "{invalid-json"),
        ]

        for field, value in (
            ("norad_id", 99999),
            ("capture_segment_id", segment_id + 999),
            ("capture_session_key", "incorrect-session"),
            ("raw_file_path", "/tmp/different.iq"),
        ):
            corrupted = {
                **valid_context,
                "context": {
                    **normalized_context,
                    field: value,
                },
            }

            cases.append(
                (field, json.dumps(corrupted))
            )

        for index, (label, stored_context) in enumerate(cases):
            with self.subTest(case=label):
                job_id = database.create_decode_job(
                    capture_segment_id=segment_id,
                    capture_session_key=session_key,
                    norad_id=25544,
                    decoder_name="integration-decoder",
                    decoder_version=f"test-{index}",
                )

                with database.get_connection() as connection:
                    connection.execute(
                        """
                        UPDATE decode_jobs
                        SET decode_context = ?
                        WHERE id = ?
                        """,
                        (stored_context, job_id),
                    )

                result = pipeline.retry_decode_job(job_id)

                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["messages_saved"], 0)

                self.assertIn(
                    "Invalid stored decode context",
                    result["error"],
                )

                job = database.get_decode_job(job_id)

                self.assertEqual(job["status"], "failed")
                self.assertEqual(job["attempt_count"], 1)
                self.assertIsNone(job["next_retry_at"])

                self.assertEqual(
                    job["decode_context"],
                    stored_context,
                )

                self.assertEqual(
                    job["last_error"],
                    result["error"],
                )

                self.assertFalse(
                    database.start_decode_job(job_id)
                )

        self.assertEqual(decoder_calls, [])

        self.assertEqual(
            len(
                database.get_decode_jobs_for_segment(
                    segment_id
                )
            ),
            len(cases),
        )

    def test_retry_decode_job_empty_context_is_terminal(self):
        context, session_key, segment_id = (
            self._create_decode_job_capture()
        )

        job_id = database.create_decode_job(
            capture_segment_id=segment_id,
            capture_session_key=session_key,
            norad_id=25544,
            decoder_name="integration-decoder",
            decoder_version="1.0",
            decode_context={},
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(True)
            raise AssertionError(
                "Decoder must not run with invalid context"
            )

        self.register_decoder(decoder)

        pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
        )

        result = pipeline.retry_decode_job(job_id)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 0)

        self.assertIn(
            "Invalid stored decode context",
            result["error"],
        )

        self.assertEqual(decoder_calls, [])

        job = database.get_decode_job(job_id)

        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 1)
        self.assertIsNone(job["next_retry_at"])
        self.assertEqual(job["decode_context"], "{}")
        self.assertEqual(job["last_error"], result["error"])

        retryable_ids = {
            row["id"]
            for row in database.get_retryable_decode_jobs(
                now="2099-01-01T00:00:00+00:00"
            )
        }

        self.assertNotIn(job_id, retryable_ids)

        repeated = pipeline.retry_decode_job(job_id)

        self.assertTrue(repeated["already_processed"])
        self.assertEqual(decoder_calls, [])

        self.assertEqual(
            database.get_decode_job(job_id),
            job,
        )

        self.assertEqual(
            len(
                database.get_decode_jobs_for_segment(
                    segment_id
                )
            ),
            1,
        )

    def test_retry_decode_job_missing_iq_is_terminal(self):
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
            b"\x01\x02\x03\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="missing-iq-retry",
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(b"".join(chunks))
            raise RuntimeError("Temporary decoder failure")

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

        self.assertEqual(first["status"], "failed")

        jobs = database.get_decode_jobs_for_segment(
            segment_id
        )

        self.assertEqual(len(jobs), 1)

        original_job = jobs[0]
        job_id = original_job["id"]

        self.assertEqual(original_job["attempt_count"], 1)
        self.assertIsNotNone(original_job["next_retry_at"])

        iq_path = Path(recording["iq_file_path"])

        self.assertTrue(iq_path.is_file())
        iq_path.unlink()
        self.assertFalse(iq_path.exists())

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET next_retry_at = ?
                WHERE id = ?
                  AND status = 'failed'
                """,
                ("2000-01-01T00:00:00+00:00", job_id),
            )

        result = pipeline.retry_decode_job(job_id)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 0)

        self.assertIn(
            "Original IQ recording cannot be read",
            result["error"],
        )

        self.assertEqual(len(decoder_calls), 1)

        final_job = database.get_decode_job(job_id)

        self.assertEqual(final_job["status"], "failed")
        self.assertEqual(final_job["attempt_count"], 2)
        self.assertIsNone(final_job["next_retry_at"])

        self.assertEqual(
            final_job["decode_context"],
            original_job["decode_context"],
        )

        self.assertEqual(
            final_job["last_error"],
            result["error"],
        )

        retryable_ids = {
            row["id"]
            for row in database.get_retryable_decode_jobs(
                now="2099-01-01T00:00:00+00:00"
            )
        }

        self.assertNotIn(job_id, retryable_ids)

        repeated = pipeline.retry_decode_job(job_id)

        self.assertTrue(repeated["already_processed"])
        self.assertEqual(len(decoder_calls), 1)

        self.assertEqual(
            database.get_decode_job(job_id),
            final_job,
        )

        self.assertEqual(
            len(
                database.get_decode_jobs_for_segment(
                    segment_id
                )
            ),
            1,
        )

        self.assertFalse(iq_path.exists())

    def _prepare_retry_regression(self):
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
            b"\x01\x02\x03\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="retry-regression",
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(b"".join(chunks))

            if len(decoder_calls) == 1:
                raise RuntimeError("Temporary decoder failure")

            return {
                "message_content": "Recovered message",
                "message_type": "test",
            }

        self.register_decoder(decoder)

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

        self.assertEqual(result["status"], "failed")

        jobs = database.get_decode_jobs_for_segment(
            segment_id
        )

        self.assertEqual(len(jobs), 1)

        job = jobs[0]

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET next_retry_at = ?
                WHERE id = ?
                  AND status = 'failed'
                """,
                ("2000-01-01T00:00:00+00:00", job["id"]),
            )

        return (
            pipeline,
            recording,
            context,
            job,
            decoder_calls,
        )

    def test_different_signals_create_independent_jobs_and_messages(self):
        pipeline, recording, context, job, decoder_calls = (
            self._prepare_retry_regression()
        )

        first_result = pipeline.retry_decode_job(job["id"])

        self.assertEqual(first_result["status"], "decoded")

        second_context = {
            **context,
            "frequency_hz": 145810000,
        }

        second_result = pipeline.process_recording(
            recording["iq_file_path"],
            second_context,
            chunk_size=4,
            track_decode_job=True,
        )

        self.assertEqual(second_result["status"], "decoded")

        jobs = database.get_decode_jobs_for_segment(
            context["capture_segment_id"]
        )

        self.assertEqual(len(jobs), 2)

        self.assertEqual(
            len({item["signal_key"] for item in jobs}),
            2,
        )

        self.assertTrue(
            all(item["status"] == "decoded" for item in jobs)
        )

        self.assertEqual(len(decoder_calls), 3)

        with database.get_connection() as connection:
            messages = connection.execute(
                """
                SELECT frequency_hz, dedupe_key
                FROM messages
                WHERE capture_segment_id = ?
                  AND dedupe_key IS NOT NULL
                ORDER BY frequency_hz
                """,
                (context["capture_segment_id"],),
            ).fetchall()

        self.assertEqual(len(messages), 2)

        self.assertEqual(
            [row["frequency_hz"] for row in messages],
            [145800000, 145810000],
        )

        self.assertNotEqual(
            messages[0]["dedupe_key"],
            messages[1]["dedupe_key"],
        )

    def test_same_signal_does_not_duplicate_jobs_or_messages(self):
        pipeline, recording, context, job, decoder_calls = (
            self._prepare_retry_regression()
        )

        first_result = pipeline.retry_decode_job(job["id"])

        self.assertEqual(first_result["status"], "decoded")

        repeated_context = {
            **context,
            "transmitter_name": "Updated transmitter label",
        }

        second_result = pipeline.process_recording(
            recording["iq_file_path"],
            repeated_context,
            chunk_size=4,
            track_decode_job=True,
        )

        self.assertEqual(second_result["status"], "decoded")
        self.assertTrue(second_result["already_processed"])
        self.assertEqual(second_result["messages_saved"], 0)

        self.assertEqual(len(decoder_calls), 2)

        jobs = database.get_decode_jobs_for_segment(
            context["capture_segment_id"]
        )

        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["id"], job["id"])
        self.assertEqual(jobs[0]["attempt_count"], 2)

        with database.get_connection() as connection:
            message_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM messages
                WHERE capture_segment_id = ?
                  AND dedupe_key IS NOT NULL
                """,
                (context["capture_segment_id"],),
            ).fetchone()[0]

        self.assertEqual(message_count, 1)

    def test_context_signal_parameters_survive_retry(self):
        from app.signal_identity import build_signal_key

        pipeline, recording, context, job, decoder_calls = (
            self._prepare_retry_regression()
        )

        signal_context = {
            **context,
            "frequency_hz": 145810000,
            "data_formats": ["AX25"],
            "symbol_rate": 1200,
        }

        received_contexts = []

        def decoder(chunks, decoder_context):
            received_contexts.append({
                "data_formats": decoder_context["data_formats"],
                "symbol_rate": decoder_context["symbol_rate"],
            })

            b"".join(chunks)

            if len(received_contexts) == 1:
                raise RuntimeError("Temporary signal failure")

            return {
                "message_content": "Signal recovered",
                "message_type": "test",
            }

        definition = self.registry.get("integration-decoder")

        with patch.object(
            definition,
            "decoder",
            side_effect=decoder,
        ):
            first_result = pipeline.process_recording(
                recording["iq_file_path"],
                signal_context,
                chunk_size=4,
                track_decode_job=True,
            )

            self.assertEqual(first_result["status"], "failed")

            jobs = database.get_decode_jobs_for_segment(
                context["capture_segment_id"]
            )

            expected_key = build_signal_key(signal_context)

            matching_jobs = [
                item
                for item in jobs
                if item["signal_key"] == expected_key
            ]

            self.assertEqual(len(matching_jobs), 1)

            signal_job = matching_jobs[0]

            saved = json.loads(signal_job["decode_context"])

            self.assertEqual(saved["data_formats"], ["AX25"])
            self.assertEqual(saved["symbol_rate"], 1200)

            with database.get_connection() as connection:
                connection.execute(
                    """
                    UPDATE decode_jobs
                    SET next_retry_at = ?
                    WHERE id = ?
                    """,
                    (
                        "2000-01-01T00:00:00+00:00",
                        signal_job["id"],
                    ),
                )

            retry_result = pipeline.retry_decode_job(
                signal_job["id"]
            )

        self.assertEqual(retry_result["status"], "decoded")

        self.assertEqual(
            received_contexts,
            [
                {
                    "data_formats": ["AX25"],
                    "symbol_rate": 1200,
                },
                {
                    "data_formats": ["AX25"],
                    "symbol_rate": 1200,
                },
            ],
        )

        final_job = database.get_decode_job(signal_job["id"])

        self.assertEqual(final_job["signal_key"], expected_key)
        self.assertEqual(final_job["attempt_count"], 2)

    def test_retry_rejects_modified_signal_identity(self):
        pipeline, recording, context, job, decoder_calls = (
            self._prepare_retry_regression()
        )

        saved = json.loads(job["decode_context"])

        saved["context"]["frequency_hz"] = 145810000

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET decode_context = ?
                WHERE id = ?
                """,
                (json.dumps(saved), job["id"]),
            )

        result = pipeline.retry_decode_job(job["id"])

        self.assertEqual(result["status"], "failed")

        self.assertIn(
            "Stored signal identity does not match decode job",
            result["error"],
        )

        final_job = database.get_decode_job(job["id"])

        self.assertEqual(final_job["status"], "failed")
        self.assertEqual(final_job["attempt_count"], 2)
        self.assertIsNone(final_job["next_retry_at"])

        self.assertEqual(
            final_job["signal_key"],
            job["signal_key"],
        )

        self.assertEqual(len(decoder_calls), 1)

    def test_retry_decode_job_rejects_changed_iq_checksum(self):
        from unittest.mock import patch

        (
            pipeline,
            recording,
            context,
            original_job,
            decoder_calls,
        ) = self._prepare_retry_regression()

        changed_recording = {
            **recording,
            "sha256": "0" * 64,
        }

        self.assertNotEqual(
            recording["sha256"],
            changed_recording["sha256"],
        )

        with patch.object(
            pipeline.iq_storage,
            "read_recording",
            return_value=changed_recording,
        ):
            result = pipeline.retry_decode_job(
                original_job["id"]
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["messages_saved"], 0)

        self.assertEqual(
            result["error"],
            "Original IQ recording SHA-256 does not match",
        )

        self.assertEqual(len(decoder_calls), 1)

        job = database.get_decode_job(original_job["id"])

        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 2)
        self.assertIsNone(job["next_retry_at"])

        self.assertEqual(
            job["decode_context"],
            original_job["decode_context"],
        )

        self.assertFalse(
            database.start_decode_job(job["id"])
        )

    def test_recording_retry_does_not_select_another_decoder(self):
        from unittest.mock import patch

        (
            pipeline,
            recording,
            context,
            original_job,
            decoder_calls,
        ) = self._prepare_retry_regression()

        alternative_calls = []

        def alternative_decoder(chunks, decoder_context):
            alternative_calls.append(True)
            raise AssertionError(
                "Alternative decoder must not run"
            )

        alternative = DecoderDefinition(
            name="alternative-decoder",
            protocols={"AX25"},
            modulations={"AFSK"},
            description="Alternative retry regression decoder",
            available=True,
            decoder=alternative_decoder,
            metadata={"version": "2.0"},
        )

        self.registry.register(alternative)

        with patch.object(
            self.registry,
            "find_compatible",
            return_value=[alternative],
        ) as selection:
            result = pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
                track_decode_job=True,
            )

        selection.assert_not_called()

        self.assertEqual(
            result["status"],
            "decoded",
            repr(result),
        )

        self.assertEqual(alternative_calls, [])

        self.assertEqual(
            decoder_calls,
            [
                b"\x01\x02\x03\x04",
                b"\x01\x02\x03\x04",
            ],
        )

        jobs = database.get_decode_jobs_for_segment(
            original_job["capture_segment_id"]
        )

        self.assertEqual(len(jobs), 1)

        job = jobs[0]

        self.assertEqual(job["id"], original_job["id"])
        self.assertEqual(job["status"], "decoded")
        self.assertEqual(job["attempt_count"], 2)

        for field in (
            "decoder_name",
            "decoder_version",
            "decode_context",
        ):
            self.assertEqual(
                job[field],
                original_job[field],
            )

    def test_retry_decode_job_recovers_unexpected_registry_error(self):
        from datetime import datetime
        from unittest.mock import patch

        (
            pipeline,
            recording,
            context,
            original_job,
            decoder_calls,
        ) = self._prepare_retry_regression()

        with patch.object(
            self.registry,
            "get",
            side_effect=RuntimeError(
                "Unexpected registry failure"
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Unexpected registry failure",
            ):
                pipeline.retry_decode_job(
                    original_job["id"]
                )

        job = database.get_decode_job(original_job["id"])

        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 2)

        self.assertEqual(
            job["last_error"],
            "Unexpected registry failure",
        )

        self.assertIsNotNone(job["next_retry_at"])

        retry_at = datetime.fromisoformat(
            job["next_retry_at"]
        )

        completed_at = datetime.fromisoformat(
            job["completed_at"]
        )

        self.assertEqual(
            (retry_at - completed_at).total_seconds(),
            300,
        )

        self.assertEqual(
            job["decode_context"],
            original_job["decode_context"],
        )

        self.assertEqual(len(decoder_calls), 1)

        self.assertFalse(
            database.start_decode_job(job["id"])
        )

    def test_retry_decode_job_uses_original_recording_and_context(self):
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
            b"\x01\x02\x03\x04",
            {
                "norad_id": 25544,
                "satellite_name": "ISS",
                "center_frequency_hz": 145800000,
                "sample_rate_hz": 48000,
                "sample_format": "ci8_interleaved",
                "device_name": "Test Source",
            },
            recording_id="original-recording-retry",
        )

        decoder_calls = []

        def decoder(chunks, decoder_context):
            decoder_calls.append(
                (
                    b"".join(chunks),
                    dict(decoder_context),
                )
            )

            if len(decoder_calls) == 1:
                raise RuntimeError("Temporary decoder failure")

            return {
                "message_content": "Recovered using original context",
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

        self.assertEqual(first["status"], "failed")

        jobs = database.get_decode_jobs_for_segment(
            segment_id
        )

        self.assertEqual(len(jobs), 1)

        original_job = jobs[0]
        job_id = original_job["id"]

        self.assertEqual(original_job["attempt_count"], 1)
        self.assertIsNotNone(original_job["next_retry_at"])

        early_retry = pipeline.retry_decode_job(job_id)

        self.assertTrue(early_retry["already_processed"])
        self.assertEqual(len(decoder_calls), 1)

        self.assertEqual(
            database.get_decode_job(job_id),
            original_job,
        )

        with database.get_connection() as connection:
            connection.execute(
                """
                UPDATE decode_jobs
                SET next_retry_at = ?
                WHERE id = ?
                  AND status = 'failed'
                """,
                ("2000-01-01T00:00:00+00:00", job_id),
            )

        restarted_pipeline = DecoderPipeline(
            registry=self.registry,
            message_saver=database.save_message,
            iq_storage=storage,
        )

        result = restarted_pipeline.retry_decode_job(job_id)

        self.assertEqual(
            result["status"],
            "decoded",
            repr(result),
        )

        self.assertEqual(result["messages_saved"], 1)
        self.assertEqual(len(decoder_calls), 2)
        self.assertEqual(decoder_calls[0], decoder_calls[1])

        jobs_after_retry = (
            database.get_decode_jobs_for_segment(segment_id)
        )

        self.assertEqual(len(jobs_after_retry), 1)

        final_job = jobs_after_retry[0]

        self.assertEqual(final_job["id"], job_id)
        self.assertEqual(final_job["status"], "decoded")
        self.assertEqual(final_job["attempt_count"], 2)
        self.assertIsNone(final_job["next_retry_at"])
        self.assertIsNone(final_job["last_error"])

        for field in (
            "capture_session_key",
            "capture_segment_id",
            "norad_id",
            "decoder_name",
            "decoder_version",
            "decode_context",
            "created_at",
        ):
            self.assertEqual(
                final_job[field],
                original_job[field],
            )

        repeated = restarted_pipeline.retry_decode_job(
            job_id
        )

        self.assertTrue(repeated["already_processed"])
        self.assertEqual(len(decoder_calls), 2)

        self.assertEqual(
            database.get_decode_job(job_id),
            final_job,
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

    def _kiss_test_message(self, timestamp, payload="aabb"):
        return {
            **self.context,
            "decoder": "gr-satellites",
            "decoder_version": "unknown",
            "message_type": "kiss_frame",
            "decode_status": "decoded",
            "payload_hex": payload,
            "captured_at": timestamp,
            "metadata": {"decoder_output_format": "kiss"},
        }

    def _kiss_test_identity(self, signal="test-signal"):
        return [
            self.context.get("capture_session_key"),
            self.context["capture_segment_id"],
            self.context["norad_id"],
            signal,
            "gr-satellites",
            "unknown",
        ]

    def _save_test_kiss(self, message, identity, occurrences):
        return self.make_pipeline()._save_decoded_message(
            message,
            message["captured_at"],
            identity,
            occurrences,
            frozenset(),
        )

    def test_kiss_partial_retry_preserves_ids(self):
        from collections import Counter

        identity = self._kiss_test_identity()

        def run(payloads, second):
            occurrences = Counter()
            return [
                self._save_test_kiss(
                    self._kiss_test_message(
                        f"2026-12-07T10:00:{second:02d}Z",
                        payload,
                    ),
                    identity, occurrences,
                )
                for payload in payloads
            ]

        first = run(["aabb", "ccdd"], 1)
        second = run(["ccdd", "aabb", "eeff"], 5)
        third = run(["eeff", "ccdd", "aabb"], 9)

        self.assertEqual(second[:2], first[::-1])
        self.assertEqual(third, [second[2], second[0], second[1]])
        self.assertEqual(len(database.get_messages()), 3)

    def test_kiss_legacy_multiple_occurrences_preserve_ids(self):
        from collections import Counter
        from app.message_archive import normalize_message

        identity = self._kiss_test_identity()
        pipeline = self.make_pipeline()
        original_ids = []

        for second in (1, 2, 3):
            old = normalize_message(self._kiss_test_message(
                f"2026-12-07T10:00:{second:02d}Z"
            ))

            old["dedupe_key"] = pipeline._hash_message_identity([
                "frame-v2", *identity,
                old["message_type"], old["payload_hex"],
                None, old["captured_at"], 0,
            ])

            original_ids.append(database.save_message(old))

        occurrences = Counter()
        new_ids = [
            self._save_test_kiss(
                self._kiss_test_message(
                    f"2026-12-07T10:00:{second:02d}Z"
                ),
                identity, occurrences,
            )
            for second in (4, 5, 6)
        ]

        self.assertEqual(new_ids, original_ids)
        self.assertEqual(len(database.get_messages()), 3)

    def test_kiss_legacy_other_signal_is_not_adopted(self):
        from collections import Counter
        from app.message_archive import normalize_message

        pipeline = self.make_pipeline()
        old = normalize_message(self._kiss_test_message(
            "2026-12-07T10:00:00Z"
        ))

        old["dedupe_key"] = pipeline._hash_message_identity([
            "frame-v2",
            *self._kiss_test_identity("signal-a"),
            old["message_type"], old["payload_hex"],
            None, old["captured_at"], 0,
        ])

        original_id = database.save_message(old)

        new_id = self._save_test_kiss(
            self._kiss_test_message("2026-12-07T10:00:03Z"),
            self._kiss_test_identity("signal-b"),
            Counter(),
        )

        self.assertNotEqual(original_id, new_id)
        self.assertEqual(len(database.get_messages()), 2)

    def test_kiss_concurrent_writes(self):
        from collections import Counter
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        identity = self._kiss_test_identity()
        barrier = Barrier(3, timeout=10)

        def worker(index):
            barrier.wait()
            return self._save_test_kiss(
                self._kiss_test_message(
                    f"2026-12-07T10:00:{index:02d}Z"
                ),
                identity, Counter(),
            )

        with ThreadPoolExecutor(max_workers=3) as executor:
            ids = list(executor.map(worker, range(3)))

        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(database.get_messages()), 1)

    def test_kiss_concurrent_legacy_adoption(self):
        from collections import Counter
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from app.message_archive import normalize_message

        identity = self._kiss_test_identity()
        pipeline = self.make_pipeline()

        old = normalize_message(self._kiss_test_message(
            "2026-12-07T10:00:00Z"
        ))

        old["dedupe_key"] = pipeline._hash_message_identity([
            "frame-v2", *identity,
            old["message_type"], old["payload_hex"],
            None, old["captured_at"], 0,
        ])

        original_id = database.save_message(old)
        barrier = Barrier(3, timeout=10)

        def worker(index):
            barrier.wait()
            return self._save_test_kiss(
                self._kiss_test_message(
                    f"2026-12-07T10:01:{index:02d}Z"
                ),
                identity, Counter(),
            )

        with ThreadPoolExecutor(max_workers=3) as executor:
            ids = list(executor.map(worker, range(3)))

        self.assertEqual(ids, [original_id] * 3)
        self.assertEqual(len(database.get_messages()), 1)

    def test_kiss_streaming_timestamp_drift(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = IQStorage(
                base_dir=Path(temp_dir) / "raw",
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
                recording_id="kiss-stream-drift",
            )

            calls = 0

            def decoder(chunks, context):
                nonlocal calls
                list(chunks)
                calls += 1

                return [
                    {
                        "message_type": "kiss_frame",
                        "decode_status": "decoded",
                        "payload_hex": payload,
                        "captured_at": (
                            f"2026-12-07T10:00:{calls * 10 + index:02d}Z"
                        ),
                        "metadata": {
                            "decoder_output_format": "kiss"
                        },
                    }
                    for index, payload in enumerate(
                        ["aabb", "aabb", "ccdd"]
                    )
                ]

            registry = DecoderRegistry()
            registry.register(
                DecoderDefinition(
                    name="gr-satellites",
                    protocols={"AX25"},
                    modulations={"AFSK"},
                    description="Synthetic KISS streaming test",
                    available=True,
                    decoder=decoder,
                    metadata={"version": "unknown"},
                )
            )

            pipeline = DecoderPipeline(
                registry=registry,
                message_saver=database.save_message,
                iq_storage=storage,
            )

            context = {
                **self.context,
                "capture_session_key": "kiss-stream-session",
                "capture_segment_id": 506,
            }

            def snapshot():
                with database.get_connection() as connection:
                    return [
                        tuple(row)
                        for row in connection.execute(
                            "SELECT id, payload_hex, dedupe_key "
                            "FROM messages ORDER BY id"
                        ).fetchall()
                    ]

            first = pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
            )

            original = snapshot()

            second = pipeline.process_recording(
                recording["iq_file_path"],
                context,
                chunk_size=4,
            )

            self.assertEqual(first["status"], "decoded")
            self.assertEqual(second["status"], "decoded")
            self.assertEqual(calls, 2)
            self.assertEqual(len(original), 3)
            self.assertEqual(snapshot(), original)
            self.assertEqual(
                len({row[2] for row in original}), 3
            )
            self.assertEqual(
                [row[1].lower() for row in original],
                ["aabb", "aabb", "ccdd"],
            )

    def test_kiss_marked_duplicate_is_not_adopted(self):
        from collections import Counter
        from app.message_archive import normalize_message

        identity = self._kiss_test_identity()
        pipeline = self.make_pipeline()
        original_ids = []

        for second in (1, 2):
            old = normalize_message(self._kiss_test_message(
                f"2026-12-07T10:00:{second:02d}Z"
            ))

            old["dedupe_key"] = pipeline._hash_message_identity([
                "frame-v2", *identity,
                old["message_type"], old["payload_hex"],
                None, old["captured_at"], 0,
            ])

            if original_ids:
                old["metadata"]["duplicate_reception"] = {
                    "original_message_id": original_ids[0],
                    "reason": "kiss_reprocessing_timestamp_drift",
                }

            original_ids.append(database.save_message(old))

        occurrences = Counter()

        first = self._save_test_kiss(
            self._kiss_test_message("2026-12-07T10:00:03Z"),
            identity, occurrences,
        )

        second = self._save_test_kiss(
            self._kiss_test_message("2026-12-07T10:00:04Z"),
            identity, occurrences,
        )

        self.assertEqual(first, original_ids[0])
        self.assertNotIn(second, original_ids)
        self.assertEqual(len(database.get_messages()), 3)

    def test_kiss_marked_v1_duplicate_is_not_adopted(self):
        from collections import Counter
        from app.message_archive import normalize_message

        identity = self._kiss_test_identity()
        pipeline = self.make_pipeline()

        original = normalize_message(self._kiss_test_message(
            "2026-12-07T10:00:00Z"
        ))
        original["dedupe_key"] = pipeline._hash_message_identity([
            "frame-v2", *identity,
            original["message_type"], original["payload_hex"],
            None, original["captured_at"], 0,
        ])
        original_id = database.save_message(original)

        old = normalize_message(self._kiss_test_message(
            "2026-12-07T10:00:01Z"
        ))
        old["dedupe_key"] = pipeline._hash_message_identity([
            *identity, 1,
        ])
        old["metadata"]["duplicate_reception"] = {
            "original_message_id": original_id,
            "reason": "kiss_reprocessing_timestamp_drift",
        }

        duplicate_id = database.save_message(old)

        occurrences = Counter()

        first = self._save_test_kiss(
            self._kiss_test_message("2026-12-07T10:00:02Z"),
            identity, occurrences,
        )
        self.assertEqual(first, original_id)

        message = self._kiss_test_message(
            "2026-12-07T10:00:01Z"
        )

        second = pipeline._save_decoded_message(
            message,
            message["captured_at"],
            identity,
            occurrences,
            frozenset({old["dedupe_key"]}),
        )

        self.assertNotIn(second, [original_id, duplicate_id])
        self.assertEqual(len(database.get_messages()), 3)

    def test_kiss_marked_rows_preserve_occurrence_search_bound(self):
        from collections import Counter
        from app.message_archive import normalize_message

        identity = self._kiss_test_identity()
        pipeline = self.make_pipeline()
        ids = []

        for occurrence in range(3):
            old = normalize_message(self._kiss_test_message(
                "2026-12-07T10:00:00Z"
            ))

            old["dedupe_key"] = pipeline._hash_message_identity([
                "frame-v2", *identity,
                old["message_type"], old["payload_hex"],
                None, old["captured_at"], occurrence,
            ])

            if occurrence == 1:
                old["metadata"]["duplicate_reception"] = {
                    "original_message_id": ids[0],
                    "reason": "kiss_reprocessing_timestamp_drift",
                }

            ids.append(database.save_message(old))

        occurrences = Counter()

        result = [
            self._save_test_kiss(
                self._kiss_test_message(
                    "2026-12-07T10:00:05Z"
                ),
                identity, occurrences,
            )
            for _ in range(2)
        ]

        self.assertEqual(result, [ids[0], ids[2]])
        self.assertEqual(len(database.get_messages()), 3)

    def test_kiss_timestamp_drift_reuses_message_id(self):
        from collections import Counter

        identity = self._kiss_test_identity()

        first = self._save_test_kiss(
            self._kiss_test_message("2026-12-07T10:00:00Z"),
            identity, Counter(),
        )
        second = self._save_test_kiss(
            self._kiss_test_message("2026-12-07T10:00:03Z"),
            identity, Counter(),
        )

        self.assertEqual(first, second)
        self.assertEqual(len(database.get_messages()), 1)

    def test_kiss_real_repetitions_are_preserved(self):
        from collections import Counter

        identity = self._kiss_test_identity()

        def run(seconds):
            occurrences = Counter()
            return [
                self._save_test_kiss(
                    self._kiss_test_message(
                        f"2026-12-07T10:00:{second:02d}Z"
                    ),
                    identity, occurrences,
                )
                for second in seconds
            ]

        first = run([1, 2, 3])
        second = run([4, 5, 6])

        self.assertEqual(len(set(first)), 3)
        self.assertEqual(first, second)
        self.assertEqual(len(database.get_messages()), 3)

    def test_kiss_different_signals_remain_independent(self):
        from collections import Counter

        message = self._kiss_test_message(
            "2026-12-07T10:00:00Z"
        )

        first = self._save_test_kiss(
            message, self._kiss_test_identity("signal-a"), Counter(),
        )
        second = self._save_test_kiss(
            message, self._kiss_test_identity("signal-b"), Counter(),
        )

        self.assertNotEqual(first, second)
        self.assertEqual(len(database.get_messages()), 2)

    def test_kiss_new_payload_is_saved(self):
        from collections import Counter

        identity = self._kiss_test_identity()
        occurrences = Counter()

        first = self._save_test_kiss(
            self._kiss_test_message(
                "2026-12-07T10:00:00Z", "aabb"
            ),
            identity, occurrences,
        )
        second = self._save_test_kiss(
            self._kiss_test_message(
                "2026-12-07T10:00:00Z", "ccdd"
            ),
            identity, occurrences,
        )

        self.assertNotEqual(first, second)
        self.assertEqual(len(database.get_messages()), 2)

    def test_kiss_legacy_frame_reuses_original_id(self):
        from collections import Counter
        from app.message_archive import normalize_message

        identity = self._kiss_test_identity()
        pipeline = self.make_pipeline()

        old = normalize_message(self._kiss_test_message(
            "2026-12-07T10:00:00Z"
        ))

        old["dedupe_key"] = pipeline._hash_message_identity([
            "frame-v2",
            *identity,
            old["message_type"],
            old["payload_hex"],
            None,
            old["captured_at"],
            0,
        ])

        original_id = database.save_message(old)

        new_id = self._save_test_kiss(
            self._kiss_test_message("2026-12-07T10:00:03Z"),
            identity, Counter(),
        )

        self.assertEqual(original_id, new_id)
        self.assertEqual(len(database.get_messages()), 1)

    def test_reordered_frames_reuse_ids_and_keep_real_repetitions(self):
        first_frame = {"payload_hex": "aabb", "captured_at": "2026-12-07T10:00:00Z"}
        repeated_later = {**first_frame, "captured_at": "2026-12-07T10:00:01Z"}
        outputs = [first_frame, {"payload_hex": "ccdd"}, repeated_later, first_frame]
        self.register_decoder(lambda *_: outputs)
        pipeline = self.make_pipeline()
        first = pipeline.process(b"sample", self.context)["message_ids"]
        outputs[:] = [outputs[1], repeated_later, first_frame, first_frame]
        second = pipeline.process(b"sample", self.context)["message_ids"]

        self.assertEqual(len(set(first)), 4)
        self.assertEqual(second, [first[1], first[2], first[0], first[3]])
        self.assertEqual(len(database.get_messages()), 4)

    def test_reordered_frames_adopt_legacy_rows_by_payload(self):
        outputs = [{"message_content": "First"}, {"message_content": "Second"}]
        self.register_decoder(lambda *_: outputs)
        pipeline = self.make_pipeline()
        definition = self.registry.get("integration-decoder")
        identity = pipeline._message_identity(self.context, definition)
        old_ids = [
            database.save_message({
                **self.context, **frame,
                "decoder": definition.name, "decoder_version": "1.0",
                "captured_at": "2026-12-07T10:00:00Z",
                "dedupe_key": pipeline._hash_message_identity([*identity, index]),
            })
            for index, frame in enumerate(outputs)
        ]

        outputs.reverse()
        first = pipeline.process(b"sample", self.context)
        second = pipeline.process(b"sample", self.context)
        self.assertEqual(first["message_ids"], old_ids[::-1])
        self.assertEqual(second["message_ids"], old_ids[::-1])
        self.assertEqual(len(database.get_messages()), 2)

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
