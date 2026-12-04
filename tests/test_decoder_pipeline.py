import unittest
import tempfile
from pathlib import Path
from app.gr_satellites_decoder import register_gr_satellites_decoder
from app.iq_storage import IQStorage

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

if __name__ == "__main__":
    unittest.main()
