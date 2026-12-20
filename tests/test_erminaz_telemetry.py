import json
import math
import struct
import unittest
from unittest.mock import patch

from app.erminaz_telemetry import parse, NORAD_IDS
from app.frame_tools import enrich


def sensor_frame():
    data = bytearray(223)
    struct.pack_into(">HBBH", data, 0, 0x0011, 1, 2, 0x1800)
    struct.pack_into(">HHH", data, 6, 400, 0xC001, 129)
    struct.pack_into(">Q", data, 12, 123456789)
    struct.pack_into(">IIHf", data, 20, 12345, 1000, 42, 0.125)
    struct.pack_into(">f", data, 34, 24.5)
    struct.pack_into(">fff", data, 58, 12.5, -20.0, 35.0)
    struct.pack_into(">hhh", data, 70, 125, -200, 350)
    data[142:219] = bytes([0xE0]) * 77
    return data


def fields(result):
    return {
        item["name"]: item
        for item in result["numeric_fields"]
    }


class ErminazTelemetryTests(unittest.TestCase):

    def test_valid_sensor_packet(self):
        result = parse(bytes(sensor_frame()))
        self.assertEqual(result["packet_type"], "CCSDS_APID_400")
        self.assertEqual(len(result["numeric_fields"]), 38)

    def test_radiation_counts(self):
        result = fields(parse(bytes(sensor_frame())))
        self.assertEqual(result["radiation_counts"]["value"], 42)

    def test_integration_time(self):
        result = fields(parse(bytes(sensor_frame())))
        self.assertEqual(
            result["radiation_integration_time_raw"]["value"], 1000
        )
        self.assertIsNone(
            result["radiation_integration_time_raw"]["unit"]
        )

    def test_raw_doserate(self):
        result = fields(parse(bytes(sensor_frame())))
        self.assertEqual(result["radiation_doserate_raw"]["value"], 0.125)
        self.assertIsNone(result["radiation_doserate_raw"]["unit"])

    def test_magnetic_vector(self):
        result = fields(parse(bytes(sensor_frame())))
        self.assertEqual(result["magnetic_field_x"]["value"], 12.5)
        self.assertEqual(result["magnetic_field_y"]["value"], -20.0)
        self.assertEqual(result["magnetic_field_z"]["value"], 35.0)

    def test_magnetic_magnitude(self):
        result = fields(parse(bytes(sensor_frame())))
        self.assertAlmostEqual(
            result["magnetic_field_magnitude_candidate"]["value"],
            math.sqrt(12.5**2 + 20**2 + 35**2)
        )

    def test_signed_raw_magnetic_values(self):
        result = fields(parse(bytes(sensor_frame())))
        self.assertEqual(result["magnetic_field_raw_y"]["value"], -200)

    def test_short_frame(self):
        self.assertIsNone(parse(bytes(sensor_frame()[:-1])))

    def test_long_frame(self):
        self.assertIsNone(parse(bytes(sensor_frame()) + b"\x00"))

    def test_wrong_apid(self):
        data = sensor_frame()
        struct.pack_into(">H", data, 6, 300)
        self.assertIsNone(parse(bytes(data)))

    def test_wrong_packet_length(self):
        data = sensor_frame()
        struct.pack_into(">H", data, 10, 128)
        self.assertIsNone(parse(bytes(data)))

    def test_fill_packet(self):
        data = sensor_frame()
        struct.pack_into(">I", data, 16, 0xDEADBEAF)
        self.assertIsNone(parse(bytes(data)))

    def test_wrong_header_pointer(self):
        data = sensor_frame()
        struct.pack_into(">H", data, 4, 0x1801)
        self.assertIsNone(parse(bytes(data)))

    def test_wrong_frame_version(self):
        data = sensor_frame()
        struct.pack_into(">H", data, 0, 0x4011)
        self.assertIsNone(parse(bytes(data)))

    def test_missing_ocf(self):
        data = sensor_frame()
        struct.pack_into(">H", data, 0, 0x0010)
        self.assertIsNone(parse(bytes(data)))

    def test_nonfinite_values(self):
        data = sensor_frame()
        struct.pack_into(">f", data, 58, float("nan"))
        result = parse(bytes(data))
        values = fields(result)
        self.assertNotIn("magnetic_field_x", values)
        self.assertNotIn("magnetic_field_magnitude_candidate", values)
        json.dumps(result, allow_nan=False)

    def test_infinite_doserate(self):
        data = sensor_frame()
        struct.pack_into(">f", data, 30, float("inf"))
        result = parse(bytes(data))
        self.assertNotIn("radiation_doserate_raw", fields(result))
        json.dumps(result, allow_nan=False)

    def test_raw_hex_preserved(self):
        result = fields(parse(bytes(sensor_frame())))
        self.assertEqual(result["magnetic_field_raw_y"]["raw_hex"], "FF38")

    def test_no_invented_scientific_verification(self):
        result = parse(bytes(sensor_frame()))
        self.assertFalse(result["science_payload_verified"])
        self.assertEqual(result["interpretation_status"], "experimental")
        self.assertEqual(result["measurement_time_status"], "unverified")
        self.assertEqual(result["calibration_status"], "unverified")

    def test_supported_satellites(self):
        self.assertEqual(
            NORAD_IDS,
            {101098, 101095, 101094}
        )

    @patch("app.frame_tools.load_catalog", return_value={})
    @patch("app.frame_tools.subprocess.run")
    def test_decoder_integration(self, run, catalog):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        for norad in NORAD_IDS:
            with self.subTest(norad=norad):
                message = {
                    "payload_hex": bytes(sensor_frame()).hex(),
                    "metadata": {},
                    "decode_status": "decoded",
                }
                enrich([message], None, norad)
                result = message["metadata"]["application_telemetry"]
                self.assertEqual(result["decoder"], "erminaz_science")
                self.assertFalse(result["science_payload_verified"])

    @patch("app.frame_tools.load_catalog", return_value={})
    @patch("app.frame_tools.subprocess.run")
    def test_unrelated_satellite(self, run, catalog):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""
        message = {
            "payload_hex": bytes(sensor_frame()).hex(),
            "metadata": {},
            "decode_status": "decoded",
        }
        enrich([message], None, 99999)
        self.assertNotIn("application_telemetry", message["metadata"])

    @patch("app.frame_tools.load_catalog", return_value={})
    @patch("app.frame_tools.subprocess.run")
    def test_invalid_payload_integration(self, run, catalog):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""
        message = {
            "payload_hex": "1234",
            "metadata": {},
            "decode_status": "decoded",
        }
        enrich([message], None, 101098)
        self.assertNotIn("application_telemetry", message["metadata"])


if __name__ == "__main__":
    unittest.main()
