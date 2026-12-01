import struct
from typing import Iterable, Iterator


class IQFormatConversionError(ValueError):
    """Raised when IQ sample format conversion fails."""


class IQFormatConverter:
    """
    Convert raw interleaved signed 8-bit IQ samples to signed
    16-bit little-endian interleaved IQ samples.

    Input:
        ci8_interleaved

    Output:
        int16_interleaved_le

    Each input I/Q component is multiplied by 256 to preserve
    its normalized amplitude when converted to int16.
    """

    INPUT_FORMAT = "ci8_interleaved"
    OUTPUT_FORMAT = "int16_interleaved_le"

    @staticmethod
    def _validate_chunk(chunk):
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise IQFormatConversionError(
                "IQ chunk must be bytes-like"
            )

        if len(chunk) % 2:
            raise IQFormatConversionError(
                "IQ chunk must contain complete I/Q pairs"
            )

    @classmethod
    def convert_chunk(cls, chunk):
        """
        Convert one interleaved signed 8-bit IQ chunk.

        The input byte sequence is interpreted as signed int8
        values in I, Q, I, Q order.
        """
        cls._validate_chunk(chunk)

        output = bytearray(len(chunk) * 2)

        for index, value in enumerate(chunk):
            signed_value = value if value < 128 else value - 256
            converted_value = signed_value * 256

            struct.pack_into(
                "<h",
                output,
                index * 2,
                converted_value,
            )

        return bytes(output)

    @classmethod
    def convert_chunks(
        cls,
        chunks: Iterable[bytes],
    ) -> Iterator[bytes]:
        """
        Convert an iterable of IQ chunks without loading the
        complete recording into memory.
        """
        for chunk in chunks:
            cls._validate_chunk(chunk)

            if chunk:
                yield cls.convert_chunk(chunk)

    @classmethod
    def convert_file(
        cls,
        input_path,
        output_path,
        chunk_size=4 * 1024 * 1024,
    ):
        """
        Convert a ci8_interleaved file into int16 interleaved
        little-endian format using bounded memory.
        """
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")

        if chunk_size % 2:
            raise ValueError(
                "chunk_size must be even to preserve I/Q pairs"
            )

        total_input_bytes = 0
        total_output_bytes = 0

        with open(input_path, "rb") as source:
            with open(output_path, "xb") as destination:
                while True:
                    chunk = source.read(chunk_size)

                    if not chunk:
                        break

                    converted = cls.convert_chunk(chunk)
                    destination.write(converted)

                    total_input_bytes += len(chunk)
                    total_output_bytes += len(converted)

        return {
            "input_path": str(input_path),
            "output_path": str(output_path),
            "input_format": cls.INPUT_FORMAT,
            "output_format": cls.OUTPUT_FORMAT,
            "input_bytes": total_input_bytes,
            "output_bytes": total_output_bytes,
            "samples": total_input_bytes // 2,
        }
