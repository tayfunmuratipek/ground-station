import unittest

from app.connecta_telemetry import parse
from app.public_metadata import public_analysis


class ConnectaV030Tests(unittest.TestCase):

    def test_real_text_message(self):
        text = "ISTIKBAL GOKLERDEDIR! MUSTAFA KEMAL ATATURK"
        body = text.encode("ascii") + bytes([0])

        result = parse(body)

        self.assertEqual(result["decoded_text"], text)
        self.assertEqual(result["packet_type"], "CONNECTA-TEXT")
        self.assertEqual(result["decoder_version"], "0.3.0")
        self.assertFalse(result["science_payload_verified"])

    def test_text_without_null(self):
        result = parse(b"HELLO FROM SPACE")
        self.assertEqual(
            result["decoded_text"], "HELLO FROM SPACE"
        )

    def test_binary_not_text(self):
        self.assertIsNone(
            parse(b"HELLO" + bytes([1, 255]) + b"WORLD")
        )

    def test_internal_null_rejected(self):
        self.assertIsNone(
            parse(b"HELLO" + bytes([0]) + b"WORLD")
        )

    def test_numeric_only_rejected(self):
        self.assertIsNone(parse(b"1234567890"))

    def test_uptime(self):
        data = bytearray(77)
        data[:18] = bytes.fromhex(
            "010087046900010301000000000000005D00"
        )

        data[18:22] = (1797636799).to_bytes(4, "little")
        data[22:26] = (14356988).to_bytes(4, "little")

        result = parse(data)

        self.assertEqual(
            result["uptime_seconds_candidate"], 14356988
        )

        self.assertEqual(
            result["boot_timestamp_candidate"],
            "2026-07-05T19:30:11+00:00"
        )

    def test_public_text_metadata(self):
        result = parse(b"HELLO FROM SPACE")

        public = public_analysis({
            "application_telemetry": result
        })["application_telemetry"]

        self.assertEqual(
            public["decoded_text"], "HELLO FROM SPACE"
        )

    def test_no_false_crc_claim(self):
        result = parse(b"HELLO FROM SPACE")
        self.assertNotIn("crc_valid", result)


if __name__ == "__main__":
    unittest.main()
