import tempfile
import unittest
from pathlib import Path

from app.kiss_parser import (
    FEND,
    FESC,
    TFEND,
    TFESC,
    KISSFrame,
    KISSParser,
    KISSParserError,
)


class TestKISSParser(unittest.TestCase):

    def setUp(self):
        self.parser = KISSParser()

    @staticmethod
    def make_frame(command, payload):
        encoded = bytearray([command])

        for value in payload:
            if value == FEND:
                encoded.extend([FESC, TFEND])
            elif value == FESC:
                encoded.extend([FESC, TFESC])
            else:
                encoded.append(value)

        return bytes([FEND]) + bytes(encoded) + bytes([FEND])

    def test_basic_data_frame(self):
        frame = self.make_frame(0x00, b"\x01\x02\x03")

        result = list(self.parser.feed(frame))

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].command, 0)
        self.assertEqual(result[0].payload, b"\x01\x02\x03")

    def test_nonzero_command(self):
        frame = self.make_frame(0x02, b"\xAA\xBB")

        result = list(self.parser.feed(frame))

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].command, 2)
        self.assertEqual(result[0].payload, b"\xAA\xBB")

    def test_port_and_command_fields(self):
        frame = self.make_frame(0x21, b"\x10")

        result = list(self.parser.feed(frame))

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].command, 1)
        self.assertEqual(result[0].payload, b"\x10")

    def test_fend_escape(self):
        frame = self.make_frame(0x00, bytes([FEND]))

        result = list(self.parser.feed(frame))

        self.assertEqual(result[0].payload, bytes([FEND]))

    def test_fesc_escape(self):
        frame = self.make_frame(0x00, bytes([FESC]))

        result = list(self.parser.feed(frame))

        self.assertEqual(result[0].payload, bytes([FESC]))

    def test_multiple_frames(self):
        first = self.make_frame(0x00, b"\x01")
        second = self.make_frame(0x00, b"\x02")

        result = list(self.parser.feed(first + second))

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].payload, b"\x01")
        self.assertEqual(result[1].payload, b"\x02")

    def test_frame_split_across_chunks(self):
        frame = self.make_frame(0x00, b"\x01\x02\x03")

        first = list(self.parser.feed(frame[:3]))
        second = list(self.parser.feed(frame[3:]))

        self.assertEqual(first, [])
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0].payload, b"\x01\x02\x03")

    def test_escape_split_across_chunks(self):
        frame = self.make_frame(0x00, bytes([FESC]))

        split_index = frame.index(bytes([FESC])) + 1

        first = list(self.parser.feed(frame[:split_index]))
        second = list(self.parser.feed(frame[split_index:]))

        self.assertEqual(first, [])
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0].payload, bytes([FESC]))

    def test_timestamp_control_frame(self):
        timestamp_ms = 1_700_000_000_000
        timestamp_payload = timestamp_ms.to_bytes(8, "big")

        timestamp_frame = self.make_frame(
            0x09,
            timestamp_payload,
        )
        data_frame = self.make_frame(0x00, b"\xAA\xBB")

        result = list(
            self.parser.feed(timestamp_frame + data_frame)
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].payload, b"\xAA\xBB")
        self.assertEqual(
            result[0].captured_at,
            "2023-11-14T22:13:20+00:00",
        )

    def test_invalid_timestamp_length_is_ignored(self):
        timestamp_frame = self.make_frame(0x09, b"\x01\x02")
        data_frame = self.make_frame(0x00, b"\xAA")

        result = list(
            self.parser.feed(timestamp_frame + data_frame)
        )

        self.assertEqual(len(result), 1)
        self.assertIsNone(result[0].captured_at)

    def test_timestamp_without_data_frame(self):
        timestamp_frame = self.make_frame(
            0x09,
            (1_700_000_000_000).to_bytes(8, "big"),
        )

        result = list(self.parser.feed(timestamp_frame))

        self.assertEqual(result, [])

    def test_invalid_escape_discards_frame(self):
        malformed = bytes([
            FEND,
            0x00,
            FESC,
            0x01,
            FEND,
        ])

        result = list(self.parser.feed(malformed))

        self.assertEqual(result, [])

    def test_data_outside_frame_is_ignored(self):
        result = list(
            self.parser.feed(b"\x01\x02\x03")
        )

        self.assertEqual(result, [])

    def test_empty_frame_is_ignored(self):
        result = list(
            self.parser.feed(bytes([FEND, FEND]))
        )

        self.assertEqual(result, [])

    def test_oversized_frame_is_discarded(self):
        parser = KISSParser(max_frame_size=4)

        frame = self.make_frame(
            0x00,
            b"\x01\x02\x03\x04\x05",
        )

        result = list(parser.feed(frame))

        self.assertEqual(result, [])

    def test_non_bytes_input_rejected(self):
        with self.assertRaises(KISSParserError):
            list(self.parser.feed([1, 2, 3]))

    def test_reset_discards_pending_state(self):
        frame = self.make_frame(0x00, b"\x01\x02")

        self.parser.feed(frame[:3])
        self.parser.reset()

        result = list(self.parser.feed(frame[3:]))

        self.assertEqual(result, [])

    def test_parse_file_incrementally(self):
        first = self.make_frame(0x00, b"\x01\x02")
        second = self.make_frame(0x00, b"\x03\x04")

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "capture.kiss"
            path.write_bytes(first + second)

            result = list(
                KISSParser.parse_file(
                    path,
                    chunk_size=3,
                )
            )

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].payload, b"\x01\x02")
        self.assertEqual(result[1].payload, b"\x03\x04")

    def test_invalid_file_chunk_size(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "capture.kiss"
            path.write_bytes(b"")

            with self.assertRaises(ValueError):
                list(
                    KISSParser.parse_file(
                        path,
                        chunk_size=0,
                    )
                )


if __name__ == "__main__":
    unittest.main()
