"""Bounded decoder windows over an immutable IQ recording."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path


DEFAULT_WINDOW_SECONDS = 60
DEFAULT_OVERLAP_SECONDS = 5


@dataclass(frozen=True)
class IQDecodeWindow:
    index: int
    start_sample: int
    end_sample: int
    sample_rate: int

    @property
    def sample_count(self):
        return self.end_sample - self.start_sample

    @property
    def duration_seconds(self):
        return self.sample_count / self.sample_rate

    @property
    def byte_offset(self):
        return self.start_sample * 2

    @property
    def byte_count(self):
        return self.sample_count * 2

    @property
    def start_seconds(self):
        return self.start_sample / self.sample_rate


def plan_windows(
    recording,
    protocol,
    decoder_name,
    *,
    window_seconds=DEFAULT_WINDOW_SECONDS,
    overlap_seconds=0,
):
    metadata = recording["metadata"]

    if metadata["sample_format"] != "ci8_interleaved":
        raise ValueError("Unsupported IQ sample format")

    rate = int(metadata["sample_rate_hz"])
    size = int(recording["file_size_bytes"])

    if rate <= 0 or size <= 0 or size % 2:
        raise ValueError("Invalid IQ recording dimensions")

    if window_seconds <= 0:
        raise ValueError("Window duration must be positive")

    total_samples = size // 2

    protocol = str(protocol).strip().upper()
    decoder_name = str(decoder_name).strip().lower()

    continuous = (
        protocol in {"CW", "LRPT"}
        or decoder_name == "satdump"
    )

    if continuous:
        return [
            IQDecodeWindow(1, 0, total_samples, rate)
        ]

    window_samples = int(rate * window_seconds)

    if window_samples <= 0:
        raise ValueError("Window contains no samples")

    if not 0 <= overlap_seconds < window_seconds:
        raise ValueError("Invalid decode window overlap")

    overlap_samples = int(rate * overlap_seconds)
    step_samples = window_samples - overlap_samples

    if step_samples <= 0:
        raise ValueError("Invalid decode window step")

    windows = []
    start = 0

    while start < total_samples:
        end = min(start + window_samples, total_samples)

        windows.append(
            IQDecodeWindow(
                len(windows) + 1,
                start,
                end,
                rate,
            )
        )

        if end == total_samples:
            break

        start += step_samples

    return windows


def window_recording(recording, window):
    metadata = dict(recording["metadata"])

    started = datetime.fromisoformat(metadata["started_at"])

    window_start = started + timedelta(
        seconds=window.start_seconds
    )

    window_end = started + timedelta(
        seconds=window.end_sample / window.sample_rate
    )

    metadata.update({
        "started_at": window_start.isoformat(),
        "ended_at": window_end.isoformat(),
        "duration_seconds": window.duration_seconds,
        "file_size_bytes": window.byte_count,
    })

    result = dict(recording)

    # The original checksum describes the entire recording,
    # not this logical window.
    result.pop("sha256", None)
    metadata.pop("sha256", None)

    result.update({
        "metadata": metadata,
        "file_size_bytes": window.byte_count,
        "decode_window": {
            "index": window.index,
            "start_sample": window.start_sample,
            "end_sample": window.end_sample,
            "byte_offset": window.byte_offset,
            "byte_count": window.byte_count,
            "original_file_size_bytes": recording[
                "file_size_bytes"
            ],
        },
    })

    return result


def read_window_chunks(
    recording,
    window,
    *,
    chunk_size=4 * 1024 * 1024,
):
    chunk_size = int(chunk_size)

    if chunk_size < 2:
        raise ValueError("Chunk size must be at least two bytes")

    chunk_size -= chunk_size % 2

    path = Path(recording["iq_file_path"])
    expected_size = int(recording["file_size_bytes"])

    if (
        window.start_sample < 0
        or window.sample_count <= 0
        or window.byte_offset + window.byte_count > expected_size
    ):
        raise ValueError("Window exceeds recording bounds")

    with path.open("rb") as stream:
        import os

        if os.fstat(stream.fileno()).st_size != expected_size:
            raise IOError("Original IQ recording size changed")

        stream.seek(window.byte_offset)

        remaining = window.byte_count

        while remaining:
            requested = min(chunk_size, remaining)
            data = stream.read(requested)

            if len(data) != requested:
                raise IOError("Incomplete IQ window read")

            remaining -= len(data)
            yield data
