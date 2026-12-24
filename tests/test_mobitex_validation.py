import unittest

from app.mobitex_validation import inspect_frame, filter_messages
from app.message_verification import classify


def frame(blocks=20, mask=0):
    return (
        bytes([0xEB, blocks])
        + bytes(blocks * 18)
        + b"\xaa"
        + mask.to_bytes(4, "little")
        + b"\xbb"
    )


def message(payload):
    return {
        "norad_id": 46493,
        "protocol": "MOBITEX",
        "payload_hex": payload.hex(),
        "decode_status": "decoded",
        "metadata": {},
    }


class MobitexValidationTests(unittest.TestCase):

    def test_all_blocks_valid(self):
        counts = {}
        result = filter_messages([message(frame())], counts)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0]["metadata"]["crc_valid"])
        self.assertEqual(counts["mobitex_crc_valid"], 1)

    def test_all_blocks_failed(self):
        counts = {}
        result = filter_messages(
            [message(frame(mask=0xFFFFF))], counts
        )
        self.assertEqual(result, [])
        self.assertEqual(counts["mobitex_all_blocks_failed"], 1)

    def test_partial_frame_not_public(self):
        counts = {}
        result = filter_messages(
            [message(frame(mask=0x00001))], counts
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["decode_status"], "partial")
        self.assertFalse(result[0]["metadata"]["crc_valid"])
        self.assertEqual(
            result[0]["metadata"]["mobitex_analysis"]["valid_blocks"],
            19,
        )
        self.assertEqual(
            classify(result[0])["publication_status"],
            "technical_only",
        )

    def test_invalid_length(self):
        self.assertIsNone(inspect_frame(frame()[:-1]))

    def test_invalid_marker(self):
        self.assertIsNone(inspect_frame(frame()[:-1] + b"\x00"))

    def test_invalid_mask(self):
        self.assertIsNone(inspect_frame(frame(mask=1 << 20)))

    def test_invalid_block_count(self):
        self.assertIsNone(inspect_frame(frame(blocks=21)))

    def test_single_block(self):
        self.assertEqual(inspect_frame(frame(blocks=1))["valid_blocks"], 1)

    def test_mask_endianness(self):
        result = inspect_frame(frame(mask=0x80000))
        self.assertEqual(result["failed_blocks"], 1)
        self.assertNotIn(19, result["valid_block_indices"])

    def test_invalid_hex(self):
        counts = {}
        item = message(b"")
        item["payload_hex"] = "invalid"
        self.assertEqual(filter_messages([item], counts), [])
        self.assertEqual(counts["mobitex_invalid_structure"], 1)


if __name__ == "__main__":
    unittest.main()
