import json
import struct
import unittest
from unittest.mock import patch

from app.sakhacube_telemetry import (
    parse,
    parse_body,
    NORAD_ID,
    GAMMA_BODY_SIZE,
)
from app.frame_tools import enrich


def gamma_body():
    data = bytearray(GAMMA_BODY_SIZE)

    data[0] = 1
    struct.pack_into("<I", data, 1, 10000)
    data[5:8] = (450).to_bytes(3, "little")
    data[8:11] = (500).to_bytes(3, "little")
    data[11] = 8

    for index, value in enumerate(
        (10, 20, 30, 40, 50, 60, 100, 140)
    ):
        offset = 12 + index * 3
        data[offset:offset + 3] = value.to_bytes(3, "little")

    struct.pack_into("<hhhh", data, 36, 245, 260, 185, 310)
    struct.pack_into("<I", data, 80, 9000)

    return data


def address(text, last):
    return bytes(
        ord(c) << 1 for c in text.ljust(6)
    ) + bytes([0x61 if last else 0x60])


def usp_packet(body, msgid=0x1033, sender=28):
    return struct.pack(
        "<HHHH", msgid, sender, 0, len(body)
    ) + bytes(body)


def frame(body=None, msgid=0x1033, sender=28):
    if body is None:
        body = gamma_body()

    return (
        address("BEACON", False)
        + address("RS18S", True)
        + b"\x03\xf0"
        + usp_packet(body, msgid, sender)
    )


def fields(result):
    return {
        item["name"]: item
        for item in result["numeric_fields"]
    }


class SakhacubeTelemetryTests(unittest.TestCase):

    def test_valid_packet(self):
        result = parse(frame())
        self.assertEqual(result["decoder"], "sakhacube_gamma")
        self.assertEqual(result["application_bytes"], 149)

    def test_gamma_counts(self):
        self.assertEqual(fields(parse(frame()))["counts"]["value"], 450)

    def test_count_rate(self):
        self.assertEqual(
            fields(parse(frame()))["gamma_count_rate_candidate"]["value"],
            50.0
        )

    def test_eight_bands(self):
        values = fields(parse(frame()))
        expected = (10, 20, 30, 40, 50, 60, 100, 140)

        for index, value in enumerate(expected):
            self.assertEqual(
                values[f"band_{index}_counts"]["value"], value
            )

    def test_temperature_conversion(self):
        values = fields(parse(frame()))
        self.assertAlmostEqual(values["sipm_temperature"]["value"], 18.5)

    def test_negative_temperature(self):
        data = gamma_body()
        struct.pack_into("<h", data, 40, -125)
        self.assertAlmostEqual(
            fields(parse(frame(data)))["sipm_temperature"]["value"],
            -12.5
        )

    def test_invalid_band_count(self):
        data = gamma_body()
        data[11] = 9
        self.assertIsNone(parse(frame(data)))

    def test_inactive_bands(self):
        data = gamma_body()
        data[11] = 3
        values = fields(parse(frame(data)))
        self.assertTrue(values["band_2_counts"]["band_active"])
        self.assertFalse(values["band_3_counts"]["band_active"])

    def test_truncated_body(self):
        self.assertIsNone(parse_body(bytes(gamma_body()[:-1])))

    def test_oversized_body(self):
        self.assertIsNone(parse_body(bytes(gamma_body()) + b"\x00"))

    def test_truncated_frame(self):
        self.assertIsNone(parse(frame()[:-1]))

    def test_wrong_message_id(self):
        self.assertIsNone(parse(frame(msgid=0x1034)))

    def test_wrong_sender(self):
        self.assertIsNone(parse(frame(sender=29)))

    def test_wrong_ax25_control(self):
        data = bytearray(frame())
        data[14] = 0
        self.assertIsNone(parse(bytes(data)))

    def test_invalid_address(self):
        data = bytearray(frame())
        data[0] |= 1
        self.assertIsNone(parse(bytes(data)))

    def test_invalid_address_extension(self):
        data = bytearray(frame())
        data[6] |= 1
        self.assertIsNone(parse(bytes(data)))

    def test_multiple_gamma_packets(self):
        data = frame() + usp_packet(gamma_body())
        self.assertIsNone(parse(data))

    def test_other_usp_packet(self):
        data = frame() + usp_packet(b"abc", msgid=0x9999)
        self.assertIsNotNone(parse(data))

    def test_trailing_incomplete_packet(self):
        self.assertIsNone(parse(frame() + b"\x01"))

    def test_quality_flags(self):
        for flag, reason in (
            (0x08, "saturated"),
            (0x10, "drift_step"),
            (0x20, "diag_mode"),
            (0x40, "frozen"),
            (0x80, "hv_trip"),
        ):
            with self.subTest(reason=reason):
                data = gamma_body()
                data[0] |= flag
                result = parse(frame(data))

                self.assertIn(reason, result["quality_reasons"])
                self.assertEqual(
                    result["measurement_quality"], "questionable"
                )
                self.assertNotIn(
                    "gamma_count_rate_candidate", fields(result)
                )

    def test_not_sensing(self):
        data = gamma_body()
        data[0] = 0
        result = parse(frame(data))
        self.assertIn("not_sensing", result["quality_reasons"])
        self.assertNotIn("gamma_count_rate_candidate", fields(result))

    def test_invalid_measurement_duration(self):
        for duration in (0, 10001):
            with self.subTest(duration=duration):
                data = gamma_body()
                struct.pack_into("<I", data, 80, duration)
                result = parse(frame(data))
                self.assertIn(
                    "invalid_measurement_duration",
                    result["quality_reasons"]
                )
                self.assertNotIn(
                    "gamma_count_rate_candidate", fields(result)
                )

    def test_zero_counts(self):
        data = gamma_body()
        data[5:8] = bytes(3)
        result = parse(frame(data))
        self.assertEqual(
            fields(result)["gamma_count_rate_candidate"]["value"], 0
        )

    def test_no_invented_scientific_verification(self):
        result = parse(frame())
        self.assertFalse(result["science_payload_verified"])
        self.assertEqual(result["interpretation_status"], "experimental")
        self.assertEqual(result["measurement_time_status"], "unverified")
        json.dumps(result, allow_nan=False)

    @patch("app.frame_tools.load_catalog", return_value={})
    @patch("app.frame_tools.subprocess.run")
    def test_integration(self, run, catalog):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        message = {
            "payload_hex": frame().hex(),
            "metadata": {},
            "decode_status": "decoded",
        }

        enrich([message], None, NORAD_ID)

        result = message["metadata"]["application_telemetry"]
        self.assertEqual(result["decoder"], "sakhacube_gamma")

    @patch("app.frame_tools.load_catalog", return_value={})
    @patch("app.frame_tools.subprocess.run")
    def test_reject_failed_integrity(self, run, catalog):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        for key in ("crc_valid", "crc_ok", "verified"):
            for value in (False, 0):
                with self.subTest(key=key, value=value):
                    message = {
                        "payload_hex": frame().hex(),
                        "metadata": {key: value},
                        "decode_status": "decoded",
                    }

                    enrich([message], None, NORAD_ID)

                    self.assertNotIn(
                        "application_telemetry", message["metadata"]
                    )

    @patch("app.frame_tools.load_catalog", return_value={})
    @patch("app.frame_tools.subprocess.run")
    def test_unrelated_satellite(self, run, catalog):
        run.return_value.stdout = "[{}]"
        run.return_value.stderr = ""

        message = {
            "payload_hex": frame().hex(),
            "metadata": {},
            "decode_status": "decoded",
        }

        enrich([message], None, 99999)
        self.assertNotIn("application_telemetry", message["metadata"])


if __name__ == "__main__":
    unittest.main()
