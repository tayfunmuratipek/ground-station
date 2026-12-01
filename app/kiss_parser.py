from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator, Optional


FEND = 0xC0
FESC = 0xDB
TFEND = 0xDC
TFESC = 0xDD

TIMESTAMP_COMMAND = 0x09


class KISSParserError(ValueError):
    """Raised when KISS frame parsing fails."""


@dataclass(frozen=True)
class KISSFrame:
    command: int
    payload: bytes
    captured_at: Optional[str] = None


class KISSParser:
    """
    Incremental KISS parser supporting standard data frames
    and gr-satellites timestamp control frames.

    Input can arrive in arbitrary chunks. The parser retains
    incomplete frames between calls.
    """

    def __init__(self, max_frame_size=1024 * 1024):
        if not isinstance(max_frame_size, int) or max_frame_size <= 0:
            raise ValueError("max_frame_size must be a positive integer")

        self.max_frame_size = max_frame_size
        self._buffer = bytearray()
        self._inside_frame = False
        self._escaped = False
        self._pending_timestamp = None

    @staticmethod
    def _timestamp_from_payload(payload):
        if len(payload) != 8:
            return None

        timestamp_ms = int.from_bytes(payload, "big", signed=False)

        try:
            timestamp = datetime.fromtimestamp(
                timestamp_ms / 1000,
                tz=timezone.utc,
            )
        except (OverflowError, OSError, ValueError):
            return None

        return timestamp.isoformat()

    def _decode_frame(self, raw_frame):
        if not raw_frame:
            return None

        command_byte = raw_frame[0]
        command = command_byte & 0x0F
        port = (command_byte >> 4) & 0x0F
        payload = bytes(raw_frame[1:])

        if command == TIMESTAMP_COMMAND and port == 0:
            timestamp = self._timestamp_from_payload(payload)

            if timestamp is not None:
                self._pending_timestamp = timestamp

            return None

        captured_at = self._pending_timestamp
        self._pending_timestamp = None

        return KISSFrame(
            command=command,
            payload=payload,
            captured_at=captured_at,
        )

    def feed(self, data) -> Iterator[KISSFrame]:
        """
        Feed arbitrary bytes and yield complete KISS frames.

        The timestamp control frame is consumed internally and
        associated with the next data frame.
        """
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise KISSParserError("Input must be bytes-like")

        for value in data:
            if value == FEND:
                if self._inside_frame and self._buffer:
                    frame = self._decode_frame(self._buffer)

                    if frame is not None:
                        yield frame

                self._buffer.clear()
                self._inside_frame = True
                self._escaped = False
                continue

            if not self._inside_frame:
                continue

            if self._escaped:
                if value == TFEND:
                    decoded = FEND
                elif value == TFESC:
                    decoded = FESC
                else:
                    self._buffer.clear()
                    self._escaped = False
                    self._inside_frame = False
                    continue

                self._escaped = False
                self._buffer.append(decoded)

            elif value == FESC:
                self._escaped = True

            else:
                self._buffer.append(value)

            if len(self._buffer) > self.max_frame_size:
                self._buffer.clear()
                self._escaped = False
                self._inside_frame = False

    def reset(self):
        """Discard incomplete frame and pending timestamp state."""
        self._buffer.clear()
        self._inside_frame = False
        self._escaped = False
        self._pending_timestamp = None

    @staticmethod
    def parse_file(file_path, chunk_size=64 * 1024):
        """
        Parse a KISS file incrementally.

        Yields KISSFrame instances without loading the complete
        file into memory.
        """
        if not isinstance(chunk_size, int) or chunk_size <= 0:
            raise ValueError("chunk_size must be a positive integer")

        parser = KISSParser()

        with open(file_path, "rb") as source:
            while True:
                chunk = source.read(chunk_size)

                if not chunk:
                    break

                yield from parser.feed(chunk)
