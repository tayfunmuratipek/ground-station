import unittest

from app.connecta_telemetry import parse


class ConnectaTelemetryTests(unittest.TestCase):

    def test_subtype_one(self):
        data = bytearray(77)
        data[:18] = bytes.fromhex(
            "010087046900010301000000000000005D00"
        )
        data[18:22] = bytes.fromhex("BFC2256B")

        result = parse(data)

        self.assertEqual(result["sequence_candidate"], 105)
        self.assertEqual(result["subtype_candidate"], 1)
        self.assertEqual(result["identifier_raw"], 93)
        self.assertEqual(
            result["timestamp_candidate"],
            "2026-12-18T23:33:19+00:00"
        )
        self.assertEqual(
            result["interpretation_status"], "experimental"
        )

    def test_subtype_zero(self):
        data = bytearray(77)
        data[:18] = bytes.fromhex(
            "010087046D00010300000000000000005000"
        )
        data[46:54] = bytes.fromhex("E5C2256B11B8256B")

        result = parse(data)

        self.assertEqual(result["sequence_candidate"], 109)
        self.assertEqual(
            result["event_timestamp_candidate"],
            "2026-12-18T22:47:45+00:00"
        )

    def test_invalid_length(self):
        self.assertIsNone(parse(bytes(76)))

    def test_invalid_header(self):
        self.assertIsNone(parse(bytes(77)))

    def test_invalid_subtype(self):
        data = bytearray(77)
        data[:9] = bytes.fromhex("010087046900010309")
        self.assertIsNone(parse(data))
