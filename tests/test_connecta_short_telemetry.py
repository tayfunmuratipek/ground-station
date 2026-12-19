import unittest

from app.connecta_telemetry import parse
from app.public_metadata import public_analysis


SAMPLES = {
    2644: "0101" + "00"*15 + "C06B",
    2651: "0101" + "00"*15 + "4D5D",
    2656: "0101" + "00"*15 + "B16B",

    2647: (
        "0101000000000078F2F9D6D9FDF103"
        "FF0955010F0001015738"
    ),

    2653: (
        "0101000000000078F2F9D5D9FDF103"
        "FF0955010F000101A352"
    ),

    2661: (
        "010113000000000078F1F8D4D7FBF002"
        "FF0955010F000101F68B"
    ),

    2642: (
        "01010000002A0002000000000000000000"
        "1E5C64911382141A5C64DB"
        "00000000000B0B0C0B1ACAEC"
    ),

    2649: (
        "01010000002B0002000000000000000000"
        "1E5C6491137E141A5C64DB"
        "00000000000B0B0B0B1A7321"
    ),
}


class ConnectaShortTests(unittest.TestCase):

    def test_all_eight_samples(self):
        for mid, raw in SAMPLES.items():
            with self.subTest(message=mid):
                data = bytes.fromhex(raw)
                result = parse(data)
                self.assertIsNotNone(result)
                self.assertEqual(
                    result["application_bytes"], len(data)
                )
                self.assertEqual(
                    result["interpretation_status"],
                    "experimental"
                )

    def test_short_final_value(self):
        result = parse(bytes.fromhex(SAMPLES[2644]))
        self.assertEqual(
            result["numeric_fields"][-1]["value"], 27584
        )

    def test_signed_values(self):
        result = parse(bytes.fromhex(SAMPLES[2647]))
        self.assertEqual(
            [f["value"] for f in result["numeric_fields"][:7]],
            [-14, -7, -42, -39, -3, -15, 3]
        )

    def test_extended_header(self):
        result = parse(bytes.fromhex(SAMPLES[2661]))
        self.assertEqual(
            result["numeric_fields"][0]["value"], 19
        )
        self.assertEqual(
            [f["value"] for f in result["numeric_fields"][1:8]],
            [-15, -8, -44, -41, -5, -16, 2]
        )

    def test_sequence_candidates(self):
        for mid, expected in ((2642, 42), (2649, 43)):
            result = parse(bytes.fromhex(SAMPLES[mid]))
            self.assertEqual(
                result["sequence_candidate"], expected
            )

    def test_invalid_headers(self):
        for length in (19, 25, 26, 40):
            self.assertIsNone(parse(bytes(length)))

    def test_invalid_short_structure(self):
        data = bytearray.fromhex(SAMPLES[2644])
        data[8] = 1
        self.assertIsNone(parse(data))

    def test_invalid_sensor_structure(self):
        data = bytearray.fromhex(SAMPLES[2647])
        data[17] = 0
        self.assertIsNone(parse(data))

    def test_invalid_extended_structure(self):
        data = bytearray.fromhex(SAMPLES[2661])
        data[2] = 0
        self.assertIsNone(parse(data))

    def test_public_metadata(self):
        result = parse(bytes.fromhex(SAMPLES[2647]))
        public = public_analysis({
            "application_telemetry": result
        })["application_telemetry"]

        self.assertEqual(
            public["numeric_fields"],
            result["numeric_fields"]
        )

    def test_no_false_crc_claim(self):
        for raw in SAMPLES.values():
            result = parse(bytes.fromhex(raw))
            self.assertNotIn("crc_valid", result)


if __name__ == "__main__":
    unittest.main()
