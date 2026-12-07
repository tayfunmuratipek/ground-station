"""Receive IQ through the RTL-SDR Blog V4L-compatible rtl_sdr executable."""

import math
import os
import selectors
import subprocess
import tempfile
import time
from typing import Iterator


class RtlSdrCaptureError(RuntimeError):
    """The receiver did not produce a complete capture."""


class RtlSdrIQSource:
    # rtl_sdr stores the requested number of bytes in a uint32_t.
    MAX_COMPLEX_SAMPLES = (2**32 - 1) // 2
    UNSIGNED_TO_SIGNED = bytes(value ^ 0x80 for value in range(256))

    def __init__(
        self,
        *,
        center_frequency_hz,
        sample_rate_hz=2_000_000,
        device_index=0,
        gain_db=None,
        ppm=0,
        chunk_samples=32_768,
        startup_grace_seconds=5,
        executable="rtl_sdr",
        stop_event=None,
        norad_id=None,
        satellite_name=None,
        device_name="RTL-SDR Blog V4L",
    ):
        self.center_frequency_hz = round(float(center_frequency_hz))
        self.sample_rate_hz = int(sample_rate_hz)
        self.device_index = int(device_index)
        self.gain_db = float(gain_db) if gain_db is not None else None
        self.ppm = int(ppm)
        self.chunk_samples = int(chunk_samples)
        self.startup_grace_seconds = float(startup_grace_seconds)
        self.executable = os.fspath(executable)
        self.stop_event = stop_event
        self.norad_id = norad_id
        self.satellite_name = satellite_name
        self.device_name = device_name

        if not 0 < self.center_frequency_hz < 2**32 or not 0 < self.sample_rate_hz < 2**32:
            raise ValueError("Center frequency and sample rate must fit positive uint32 values")
        if self.device_index < 0 or self.chunk_samples <= 0:
            raise ValueError("Device index must be nonnegative and chunk size must be positive")
        if self.gain_db is not None and (not math.isfinite(self.gain_db) or self.gain_db <= 0):
            raise ValueError("Manual gain must be positive and finite; omit it for auto gain")
        if not math.isfinite(self.startup_grace_seconds) or self.startup_grace_seconds < 0:
            raise ValueError("Startup grace must be finite and nonnegative")

    def get_metadata(self):
        return {
            "norad_id": self.norad_id,
            "satellite_name": self.satellite_name,
            "center_frequency_hz": self.center_frequency_hz,
            "sample_rate_hz": self.sample_rate_hz,
            "sample_format": "ci8_interleaved",
            "device_name": self.device_name,
            "source_type": "rtl_sdr",
        }

    def _command(self, sample_count):
        command = [
            self.executable,
            "-d", str(self.device_index),
            "-f", str(self.center_frequency_hz),
            "-s", str(self.sample_rate_hz),
            "-p", str(self.ppm),
            "-n", str(sample_count),
        ]
        if self.gain_db is not None:
            command.extend(("-g", str(self.gain_db)))
        return [*command, "-"]

    def _check_stopped(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise RtlSdrCaptureError("RTL-SDR capture cancelled")

    @staticmethod
    def _terminate(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def read_chunks(self, duration_seconds=1.0) -> Iterator[bytes]:
        duration = float(duration_seconds)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Capture duration must be finite and positive")
        requested_samples = self.sample_rate_hz * duration
        if not 1 <= requested_samples <= self.MAX_COMPLEX_SAMPLES:
            raise ValueError("Capture sample count is outside rtl_sdr limits")

        sample_count = int(requested_samples)
        remaining = sample_count * 2
        deadline = time.monotonic() + duration + self.startup_grace_seconds
        self._check_stopped()

        with tempfile.TemporaryFile() as diagnostics, selectors.DefaultSelector() as selector:
            try:
                process = subprocess.Popen(
                    self._command(sample_count),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=diagnostics,
                    bufsize=0,
                )
            except OSError as exc:
                raise RtlSdrCaptureError(f"Unable to start rtl_sdr: {exc}") from exc

            try:
                selector.register(process.stdout, selectors.EVENT_READ)
                pending = b""
                while True:
                    self._check_stopped()
                    budget = deadline - time.monotonic()
                    if budget <= 0:
                        raise RtlSdrCaptureError("RTL-SDR capture timed out")
                    if not selector.select(timeout=min(0.2, budget)):
                        continue
                    data = os.read(process.stdout.fileno(), min(self.chunk_samples * 2, remaining + 1))
                    if not data:
                        break
                    if len(data) > remaining:
                        raise RtlSdrCaptureError("rtl_sdr produced more IQ bytes than requested")
                    remaining -= len(data)
                    data = pending + data
                    paired_length = len(data) & ~1
                    pending = data[paired_length:]
                    if paired_length:
                        yield data[:paired_length].translate(self.UNSIGNED_TO_SIGNED)

                try:
                    returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired as exc:
                    raise RtlSdrCaptureError("RTL-SDR capture timed out") from exc
                self._check_stopped()
                if returncode:
                    diagnostics.seek(max(0, diagnostics.tell() - 2048))
                    detail = diagnostics.read(2048).decode(errors="replace").strip()
                    raise RtlSdrCaptureError(f"rtl_sdr exited with status {returncode}: {detail}")
                if remaining:
                    raise RtlSdrCaptureError(f"RTL-SDR capture ended {remaining} bytes short")
            finally:
                process.stdout.close()
                self._terminate(process)
