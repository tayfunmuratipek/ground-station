"""Extract a fixed-frequency channel from a stored signed 8-bit IQ recording."""

import argparse
from itertools import chain
import json
import math
from pathlib import Path

import numpy as np

from app.iq_storage import IQStorage


class IQChannelizer:
    """Mix a channel to baseband, low-pass filter it, and decimate it."""

    def __init__(self, sample_rate_hz, offset_hz, bandwidth_hz, decimation):
        self.sample_rate_hz = int(sample_rate_hz)
        self.decimation = int(decimation)
        if (
            self.decimation <= 0 or self.decimation != decimation
            or self.sample_rate_hz <= 0 or self.sample_rate_hz % self.decimation
        ):
            raise ValueError("Decimation must divide the input sample rate")
        self.output_rate_hz = self.sample_rate_hz // self.decimation
        self.offset_hz = float(offset_hz)
        self.bandwidth_hz = float(bandwidth_hz)
        pass_edge = self.bandwidth_hz / 2
        stop_edge = min(self.output_rate_hz / 2, self.sample_rate_hz / 2 - abs(self.offset_hz))
        if not math.isfinite(self.offset_hz) or not 0 < pass_edge < stop_edge:
            raise ValueError("Channel and filter transition must fit the input and output bands")

        transition = stop_edge - pass_edge
        half_length = math.ceil(2 * self.sample_rate_hz / transition)
        if half_length > 16_384:
            raise ValueError("Filter transition is too narrow for this channelizer")
        self.delay = half_length
        cutoff = (pass_edge + stop_edge) / self.sample_rate_hz
        offsets = np.arange(-half_length, half_length + 1)
        taps = cutoff * np.sinc(cutoff * offsets) * np.hamming(len(offsets))
        self.taps = taps / taps.sum()

    def convert_chunks(self, chunks):
        history = np.zeros(len(self.taps) - 1, dtype=np.complex128)
        processed = 0
        cycles_per_sample = self.offset_hz / self.sample_rate_hz
        fft_size = 0

        # The final zero block compensates the FIR group delay. Output sample
        # zero therefore retains the original recording's start time.
        for chunk in chain(chunks, (None,)):
            if chunk is None:
                samples = np.zeros(self.delay, dtype=np.complex128)
            else:
                values = np.frombuffer(chunk, dtype=np.int8).reshape(-1, 2)
                if not len(values):
                    continue
                samples = values[:, 0] + 1j * values[:, 1]
                phase = (processed * cycles_per_sample) % 1
                phase += cycles_per_sample * np.arange(len(samples))
                samples *= np.exp(-2j * np.pi * phase)

            block = np.concatenate((history, samples))
            required_size = 1 << (len(block) - 1).bit_length()
            if fft_size != required_size:
                fft_size = required_size
                response = np.fft.fft(self.taps, n=fft_size)
            filtered = np.fft.ifft(np.fft.fft(block, n=fft_size) * response)
            first = max(self.delay - processed, (self.delay - processed) % self.decimation)
            selected = filtered[len(history) + first:len(block):self.decimation]
            if len(selected):
                output = np.empty((len(selected), 2), dtype=np.int8)
                output[:, 0] = np.clip(np.rint(selected.real), -128, 127)
                output[:, 1] = np.clip(np.rint(selected.imag), -128, 127)
                yield output.tobytes()

            history = block[-len(history):]
            processed += len(samples)


def extract_recording_channel(
    storage, iq_path, *, frequency_hz, bandwidth_hz, decimation, norad_id, satellite_name,
):
    """Write a derived, checksummed IQ recording without touching its parent."""
    recording = storage.read_recording(iq_path)
    source = recording["metadata"]
    if source["sample_format"] != "ci8_interleaved":
        raise ValueError("Channel extraction requires ci8_interleaved IQ")

    frequency_hz = float(frequency_hz)
    channelizer = IQChannelizer(
        source["sample_rate_hz"], frequency_hz - source["center_frequency_hz"],
        bandwidth_hz, decimation,
    )
    metadata = {
        "norad_id": norad_id,
        "satellite_name": satellite_name,
        "center_frequency_hz": frequency_hz,
        "sample_rate_hz": channelizer.output_rate_hz,
        "sample_format": "ci8_interleaved",
        "device_name": source["device_name"],
        "source_type": "channelized",
        "channel_bandwidth_hz": channelizer.bandwidth_hz,
        "parent_iq_sha256": recording["sha256"],
    }
    chunks = storage.read_recording_chunks(recording["iq_file_path"], chunk_size=65_536)
    output_chunks = channelizer.convert_chunks(chunks)
    try:
        return storage.write_recording(output_chunks, metadata, started_at=source["started_at"])
    finally:
        output_chunks.close()
        chunks.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iq_path", type=Path)
    parser.add_argument("--storage-dir", type=Path, default=Path("/var/lib/ground-station/raw"))
    parser.add_argument("--frequency-hz", type=float, required=True)
    parser.add_argument("--bandwidth-hz", type=float, required=True)
    parser.add_argument("--decimation", type=int, required=True)
    parser.add_argument("--norad-id", type=int, required=True)
    parser.add_argument("--satellite-name", required=True)
    args = parser.parse_args()
    result = extract_recording_channel(
        IQStorage(base_dir=args.storage_dir), args.iq_path,
        frequency_hz=args.frequency_hz, bandwidth_hz=args.bandwidth_hz,
        decimation=args.decimation, norad_id=args.norad_id, satellite_name=args.satellite_name,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
