
import unittest

from datetime import datetime, timezone

from app.message_archive import (
    MessageRecord,
    MessageValidationError,
    normalize_message,
    normalize_payload_hex,
    normalize_timestamp,
)


class TestMessageArchive(unittest.TestCase):

    def test_normalize_basic_message(self):
        message = {
            "captured_at": "2026-11-30T12:00:00Z",
            "norad_id": 25544,
            "satellite_name": "ISS",
            "frequency_hz": 145800000,
            "protocol": "AX.25",
            "decoder": "test-decoder",
            "message_content": "Hello World",
        }

        result = normalize_message(message)

        self.assertEqual(result["norad_id"], 25544)
        self.assertEqual(result["satellite_name"], "ISS")
        self.assertEqual(result["frequency_hz"], 145800000.0)
        self.assertEqual(result["decode_status"], "decoded")
        self.assertEqual(
            result["captured_at"],
            "2026-11-30T12:00:00+00:00",
        )

    def test_normalize_message_record(self):
        record = MessageRecord(
            captured_at=datetime(
                2026, 11, 30, 12, 0,
                tzinfo=timezone.utc,
            ),
            norad_id=25544,
            satellite_name="ISS",
        )

        result = normalize_message(record)

        self.assertEqual(result["norad_id"], 25544)
        self.assertEqual(result["decode_status"], "decoded")

    def test_payload_bytes_to_hex(self):
        self.assertEqual(
            normalize_payload_hex(b"\x01\xab\xff"),
            "01ABFF",
        )

    def test_payload_hex_normalization(self):
        self.assertEqual(
            normalize_payload_hex("01 ab\nff"),
            "01ABFF",
        )

    def test_empty_payload(self):
        self.assertEqual(normalize_payload_hex(None), None)

    def test_odd_length_payload_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_payload_hex("ABC")

    def test_invalid_payload_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_payload_hex("GG11")

    def test_naive_timestamp_becomes_utc(self):
        result = normalize_timestamp(
            "2026-11-30T12:00:00"
        )

        self.assertEqual(
            result,
            "2026-11-30T12:00:00+00:00",
        )

    def test_non_utc_timestamp_converted(self):
        result = normalize_timestamp(
            "2026-11-30T13:00:00+01:00"
        )

        self.assertEqual(
            result,
            "2026-11-30T12:00:00+00:00",
        )

    def test_missing_timestamp_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "norad_id": 25544,
            })

    def test_satellite_identity_required(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
            })

    def test_invalid_norad_id_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": -1,
            })

    def test_satellite_name_only_allowed(self):
        result = normalize_message({
            "captured_at": "2026-11-30T12:00:00Z",
            "satellite_name": "Unknown Satellite",
        })

        self.assertIsNone(result["norad_id"])

    def test_invalid_frequency_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": 25544,
                "frequency_hz": 0,
            })

    def test_invalid_signal_strength_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": 25544,
                "signal_strength_db": "invalid",
            })

    def test_invalid_decode_status_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": 25544,
                "decode_status": "unknown",
            })

    def test_supported_decode_statuses(self):
        for status in ("decoded", "partial", "failed", "unsupported"):
            result = normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": 25544,
                "decode_status": status,
            })

            self.assertEqual(result["decode_status"], status)

    def test_metadata_must_be_dictionary(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": 25544,
                "metadata": "invalid",
            })

    def test_metadata_must_be_json_compatible(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": 25544,
                "metadata": {"invalid": object()},
            })

    def test_unknown_fields_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_message({
                "captured_at": "2026-11-30T12:00:00Z",
                "norad_id": 25544,
                "unknown_field": "value",
            })

    def test_non_dictionary_rejected(self):
        with self.assertRaises(MessageValidationError):
            normalize_message("invalid")


if __name__ == "__main__":
    unittest.main()
