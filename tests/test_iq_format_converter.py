import struct
import tempfile
import unittest
from pathlib import Path

from app.iq_format_converter import (
    IQFormatConverter,
    IQFormatConversionError,
)


class TestIQFormatConverter(unittest.TestCase):

    def test_positive_and_negative_samples(self):
        source = bytes([100, 50, 156, 206])

        converted = IQFormatConverter.convert_chunk(source)

        values = struct.unpack("<4h", converted)

        self.assertEqual(
            values,
            (25600, 12800, -25600, -12800),
        )

    def test_zero_samples(self):
        source = bytes([0, 0, 0, 0])

        converted = IQFormatConverter.convert_chunk(source)

        self.assertEqual(
            struct.unpack("<4h", converted),
            (0, 0, 0, 0),
        )

    def test_full_signed_range(self):
        source = bytes([0, 127, 128, 255])

        converted = IQFormatConverter.convert_chunk(source)

        self.assertEqual(
            struct.unpack("<4h", converted),
            (0, 32512, -32768, -256),
        )

    def test_output_size_is_double(self):
        source = bytes([1, 2, 3, 4, 5, 6])

        converted = IQFormatConverter.convert_chunk(source)

        self.assertEqual(len(converted), len(source) * 2)

    def test_empty_chunk(self):
        converted = IQFormatConverter.convert_chunk(b"")

        self.assertEqual(converted, b"")

    def test_odd_input_length_rejected(self):
        with self.assertRaises(IQFormatConversionError):
            IQFormatConverter.convert_chunk(bytes([1, 2, 3]))

    def test_non_bytes_input_rejected(self):
        with self.assertRaises(IQFormatConversionError):
            IQFormatConverter.convert_chunk([1, 2, 3, 4])

    def test_chunk_iterator(self):
        chunks = [
            bytes([100, 50]),
            bytes([156, 206]),
        ]

        converted = list(
            IQFormatConverter.convert_chunks(chunks)
        )

        self.assertEqual(len(converted), 2)

        self.assertEqual(
            struct.unpack("<2h", converted[0]),
            (25600, 12800),
        )

        self.assertEqual(
            struct.unpack("<2h", converted[1]),
            (-25600, -12800),
        )

    def test_file_conversion(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.iq"
            output_path = Path(temp_dir) / "converted.iq"

            source = bytes([100, 50, 156, 206])
            source_path.write_bytes(source)

            result = IQFormatConverter.convert_file(
                source_path,
                output_path,
                chunk_size=2,
            )

            self.assertEqual(source_path.read_bytes(), source)

            converted = output_path.read_bytes()

            self.assertEqual(
                struct.unpack("<4h", converted),
                (25600, 12800, -25600, -12800),
            )

            self.assertEqual(result["input_bytes"], 4)
            self.assertEqual(result["output_bytes"], 8)
            self.assertEqual(result["samples"], 2)

    def test_existing_output_file_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.iq"
            output_path = Path(temp_dir) / "converted.iq"

            source_path.write_bytes(bytes([1, 2]))
            output_path.write_bytes(b"existing")

            with self.assertRaises(FileExistsError):
                IQFormatConverter.convert_file(
                    source_path,
                    output_path,
                )

            self.assertEqual(
                output_path.read_bytes(),
                b"existing",
            )

    def test_odd_file_chunk_size_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.iq"
            output_path = Path(temp_dir) / "converted.iq"

            source_path.write_bytes(bytes([1, 2]))

            with self.assertRaises(ValueError):
                IQFormatConverter.convert_file(
                    source_path,
                    output_path,
                    chunk_size=3,
                )

    def test_invalid_chunk_size_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = Path(temp_dir) / "source.iq"
            output_path = Path(temp_dir) / "converted.iq"

            source_path.write_bytes(bytes([1, 2]))

            with self.assertRaises(ValueError):
                IQFormatConverter.convert_file(
                    source_path,
                    output_path,
                    chunk_size=0,
                )


if __name__ == "__main__":
    unittest.main()
