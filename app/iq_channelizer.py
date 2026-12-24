"""Extract a channel from a stored signed 8-bit IQ recording."""

import argparse
from itertools import chain
import json
import math
from pathlib import Path

import numpy as np
from scipy import fft as scipy_fft

from app.iq_storage import IQStorage


class DopplerTrack:
    """Piecewise-linear observed-minus-nominal shifts in Hz, relative to IQ start."""

    def __init__(self, points):
        self.points = np.asarray(points, dtype=np.float64)
        if (
            self.points.ndim != 2 or self.points.shape[1] != 2
            or len(self.points) < 2 or not np.isfinite(self.points).all()
        ):
            raise ValueError("Doppler track needs at least two finite [seconds, shift_hz] pairs")
        self.seconds, self.shifts = self.points.T
        intervals = np.diff(self.seconds)
        if self.seconds[0] != 0 or np.any(intervals <= 0):
            raise ValueError("Doppler track must start at zero and increase in time")
        self.slopes = np.diff(self.shifts) / intervals
        self.cycles = np.concatenate(([0.0], np.cumsum(
            (self.shifts[:-1] + self.shifts[1:]) * intervals / 2,
        )))

    def require_coverage(self, last_sample_seconds):
        if last_sample_seconds > self.seconds[-1]:
            raise ValueError("Doppler track does not cover the complete IQ recording")

    def phase_cycles(self, seconds):
        self.require_coverage(seconds[-1])
        # Most streaming blocks fall within a single five-second track
        # interval. Avoid building a per-sample lookup table in that case.
        first = np.searchsorted(self.seconds[1:-1], seconds[0], side="right")
        if seconds[-1] < self.seconds[first+1]:
            elapsed = seconds-self.seconds[first]
            return (self.cycles[first] + self.shifts[first]*elapsed
                    + 0.5*self.slopes[first]*elapsed*elapsed)
        segment = np.searchsorted(self.seconds[1:-1], seconds, side="right")
        elapsed = seconds - self.seconds[segment]
        return self.cycles[segment] + elapsed * (
            self.shifts[segment] + 0.5 * self.slopes[segment] * elapsed
        )


class IQChannelizer:
    """Mix a channel to baseband, low-pass filter it, and decimate it."""

    def __init__(self, sample_rate_hz, offset_hz, bandwidth_hz, decimation, doppler_track=None, *, output_gain=1.0):
        self.sample_rate_hz = int(sample_rate_hz)
        self.decimation = int(decimation)
        if (
            self.decimation <= 0 or self.decimation != decimation
            or self.sample_rate_hz <= 0 or self.sample_rate_hz % self.decimation
        ):
            raise ValueError("Decimation must divide the input sample rate")
        self.output_rate_hz = self.sample_rate_hz // self.decimation
        self.output_gain = (
            None if output_gain is None else float(output_gain)
        )
        if self.output_gain is not None and (
            not math.isfinite(self.output_gain)
            or self.output_gain <= 0
        ):
            raise ValueError("Output gain must be finite and positive")

        self.offset_hz = float(offset_hz)
        self.bandwidth_hz = float(bandwidth_hz)
        self.doppler_track = DopplerTrack(doppler_track) if doppler_track is not None else None
        maximum_offset = abs(self.offset_hz)
        if self.doppler_track is not None:
            maximum_offset = float(np.max(np.abs(self.offset_hz + self.doppler_track.shifts)))
        pass_edge = self.bandwidth_hz / 2
        stop_edge = min(self.output_rate_hz / 2, self.sample_rate_hz / 2 - maximum_offset)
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

    def quantize(self, components):
        components = np.asarray(components, dtype=np.float32)
        if self.output_gain is None:
            return components.astype("<f4", copy=False).tobytes()

        return np.clip(
            np.rint(components * self.output_gain),
            -128, 127,
        ).astype(np.int8).tobytes()

    def convert_chunks(self, chunks):
        # Include the 321-tap LRPT and 1381-tap 9k6 CCSDS filters.
        # The native loop accepts arbitrary lengths. Bound cost per input.
        if (self.sample_rate_hz >= 1_000_000 and self.decimation >= 8
                and len(self.taps) <= self.decimation * 36):
            from app.iq_fast import library, convert
            lib = library()
            if lib is not None:
                yield from convert(self, chunks, lib)
                return
        yield from self._fft_chunks(chunks)

    def _fft_chunks(self, chunks):
        history = np.zeros(len(self.taps) - 1, dtype=np.complex64)
        indices = np.empty(0, dtype=np.int64)
        processed = 0
        cycles_per_sample = self.offset_hz / self.sample_rate_hz
        fft_size = 0

        # The final zero block compensates the FIR group delay. Output sample
        # zero therefore retains the original recording's start time.
        for chunk in chain(chunks, (None,)):
            if chunk is None:
                samples = np.zeros(self.delay, dtype=np.complex64)
            else:
                values = np.frombuffer(chunk, dtype=np.int8).reshape(-1, 2)
                if not len(values):
                    continue
                samples = np.empty(len(values), dtype=np.complex128)
                samples.real = values[:, 0]
                samples.imag = values[:, 1]
                if len(indices) != len(samples):
                    indices = np.arange(len(samples))
                phase = (processed * cycles_per_sample) % 1 + cycles_per_sample * indices
                if self.doppler_track is not None:
                    seconds = (processed + indices) / self.sample_rate_hz
                    phase += self.doppler_track.phase_cycles(seconds)
                # Wrap negative and positive cycles without per-sample fmod.
                phase -= np.floor(phase)
                phase *= -2 * np.pi
                rotor = np.empty_like(samples)
                np.cos(phase, out=rotor.real)
                np.sin(phase, out=rotor.imag)
                samples *= rotor

            block = np.concatenate((history, samples), dtype=np.complex64)
            required_size = 1 << (len(block) - 1).bit_length()
            if fft_size != required_size:
                fft_size = required_size
                response = scipy_fft.fft(
                    self.taps.astype(np.complex64),
                    n=fft_size,
                    workers=1,
                )
            spectrum = scipy_fft.fft(block, n=fft_size, workers=1)
            spectrum *= response
            filtered = scipy_fft.ifft(spectrum, workers=1, overwrite_x=True)
            first = max(self.delay - processed, (self.delay - processed) % self.decimation)
            selected = filtered[len(history) + first:len(block):self.decimation]
            if len(selected):
                output = np.column_stack(
                    (selected.real, selected.imag)
                )
                yield self.quantize(output)

            history = block[-len(history):].copy()
            processed += len(samples)


def extract_recording_channel(
    storage, iq_path, *, frequency_hz, bandwidth_hz, decimation, norad_id, satellite_name,
    doppler_track=None,
):
    """Write a derived, checksummed IQ recording without touching its parent."""
    recording = storage.read_recording(iq_path)
    source = recording["metadata"]
    if source["sample_format"] != "ci8_interleaved":
        raise ValueError("Channel extraction requires ci8_interleaved IQ")

    frequency_hz = float(frequency_hz)
    channelizer = IQChannelizer(
        source["sample_rate_hz"], frequency_hz - source["center_frequency_hz"],
        bandwidth_hz, decimation, doppler_track=doppler_track,
    )
    if channelizer.doppler_track is not None:
        last_sample_seconds = (recording["file_size_bytes"] // 2 - 1) / source["sample_rate_hz"]
        channelizer.doppler_track.require_coverage(last_sample_seconds)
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
    if channelizer.doppler_track is not None:
        metadata["applied_doppler_track"] = channelizer.doppler_track.points.tolist()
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
    parser.add_argument(
        "--doppler-track", type=Path,
        help="JSON array of [seconds from IQ start, observed minus nominal frequency in Hz]",
    )
    args = parser.parse_args()
    doppler_track = None
    if args.doppler_track is not None:
        with args.doppler_track.open(encoding="utf-8") as track_file:
            doppler_track = json.load(track_file)
        if not isinstance(doppler_track, list):
            parser.error("--doppler-track must contain a JSON array")
    result = extract_recording_channel(
        IQStorage(base_dir=args.storage_dir), args.iq_path,
        frequency_hz=args.frequency_hz, bandwidth_hz=args.bandwidth_hz,
        decimation=args.decimation, norad_id=args.norad_id, satellite_name=args.satellite_name,
        doppler_track=doppler_track,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
