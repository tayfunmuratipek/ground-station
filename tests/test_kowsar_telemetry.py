import unittest
import struct

from app.kowsar_telemetry import parse


PAYLOAD = bytes.fromhex(
    "54494E594753F2"
    "060660154301B7B1BCBE"
    "060660154302EDAA8CBC"
    "060660154303BF3A053E"
    "06066030430100000000"
    "06066030430200000000"
    "06066031430102000000"
    "06066011430130538346"
    "06066011430130538346"
)


class KowsarTelemetryTests(unittest.TestCase):

    def test_record_counts(self):
        result = parse(PAYLOAD)
        self.assertEqual(result["record_count"], 8)
        self.assertEqual(result["channel_count"], 7)
        self.assertEqual(result["application_bytes"], 87)

    def test_vector_candidates(self):
        records = parse(PAYLOAD)["records"]
        self.assertAlmostEqual(
            records[0]["value_candidate"], -0.3685433567
        )
        self.assertAlmostEqual(
            records[1]["value_candidate"], -0.0171713475
        )
        self.assertAlmostEqual(
            records[2]["value_candidate"], 0.1301069111
        )

    def test_integer_candidate(self):
        record = parse(PAYLOAD)["records"][5]
        self.assertEqual(record["value_candidate"], 2)
        self.assertEqual(
            record["encoding_candidate"], "uint32_le"
        )

    def test_repeated_record(self):
        records = parse(PAYLOAD)["records"]
        self.assertFalse(records[6]["repeated"])
        self.assertTrue(records[7]["repeated"])
        self.assertEqual(
            records[7]["value_candidate"], 16809.59375
        )

    def test_invalid_header(self):
        self.assertIsNone(parse(b"INVALID" + PAYLOAD[7:]))

    def test_truncated_payload(self):
        self.assertIsNone(parse(PAYLOAD[:-1]))

    def test_invalid_record_prefix(self):
        payload = bytearray(PAYLOAD)
        payload[7] = 0xFF
        self.assertIsNone(parse(bytes(payload)))

    def test_nonfinite_float(self):
        payload = bytearray(PAYLOAD)
        payload[13:17] = struct.pack("<f", float("nan"))
        record = parse(bytes(payload))["records"][0]
        self.assertNotIn("value_candidate", record)

    def test_experimental_status(self):
        result = parse(PAYLOAD)
        self.assertEqual(
            result["interpretation_status"], "experimental"
        )


if __name__ == "__main__":
    unittest.main()
