"""Receive IQ through the RTL-SDR Blog V4L-compatible rtl_sdr executable."""

from datetime import datetime, timezone
import logging
import math
import os
import selectors
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Iterator


logger = logging.getLogger(__name__)


class RtlSdrCaptureError(RuntimeError):
    """The receiver did not produce a complete capture."""


class RtlSdrNoSamplesError(RtlSdrCaptureError):
    """The receiver did not deliver any IQ within its startup window."""


class RtlSdrIQSource:
    # rtl_sdr stores the requested number of bytes in a uint32_t.
    MAX_COMPLEX_SAMPLES = (2**32 - 1) // 2
    FIRST_IQ_TIMEOUT_SECONDS = 3
    USB_READY_TIMEOUT_SECONDS = 5
    UNSIGNED_TO_SIGNED = bytes(value ^ 0x80 for value in range(256))

    def __init__(
        self,
        *,
        center_frequency_hz,
        sample_rate_hz=1_024_000,
        device_index=0,
        gain_db=None,
        meteor_gain_db=None,
        ppm=0,
        chunk_samples=131_072,
        startup_grace_seconds=5,
        executable="rtl_sdr",
        usb_power_recovery=False,
        stop_event=None,
        norad_id=None,
        satellite_name=None,
        device_name="RTL-SDR Blog V4L",
    ):
        self.center_frequency_hz = round(float(center_frequency_hz))
        self.sample_rate_hz = int(sample_rate_hz)
        self.device_index = int(device_index)
        if (meteor_gain_db is not None and norad_id in (57166, 59051)
                and 137000000 <= self.center_frequency_hz <= 138000000):
            gain_db = None if meteor_gain_db == "auto" else meteor_gain_db
        self.gain_db = float(gain_db) if gain_db is not None else None
        self.ppm = int(ppm)
        self.chunk_samples = int(chunk_samples)
        self.startup_grace_seconds = float(startup_grace_seconds)
        self.executable = os.fspath(executable)
        self.usb_power_recovery = usb_power_recovery
        self.retry_started_at = None
        self.first_iq_at = None
        self.first_iq_latency_ms = None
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
            "requested_gain_db": self.gain_db,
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

    @staticmethod
    def _diagnostic_tail(diagnostics):
        fd = diagnostics.fileno()
        size = os.fstat(fd).st_size
        tail = os.pread(fd, 2048, max(0, size - 2048)).decode(errors="replace").strip()
        return f": {tail}" if tail else ""

    @staticmethod
    def _usb_receiver_path(devices=Path("/sys/bus/usb/devices")):
        """Find the RTL-SDR on a Pi 4 bus that contains no other peripherals."""
        receivers = []
        for vendor_path in sorted(devices.glob("*/idVendor")):
            device = vendor_path.parent
            vendor = vendor_path.read_text().strip()
            product = (device / "idProduct").read_text().strip()
            if vendor == "1d6b" and device.name.startswith("usb"):
                continue
            if (vendor, product, device.name) == ("2109", "3431", "1-1"):
                continue
            if (vendor, product) == ("0bda", "2838") and device.name.startswith("1-1."):
                receivers.append(device)
            else:
                raise RtlSdrCaptureError(f"USB power recovery blocked: another USB device is attached at {device.name}")
        if len(receivers) != 1:
            raise RtlSdrCaptureError("USB power recovery requires exactly one RTL-SDR on the Pi 4 USB hub")
        return receivers[0]

    def _cycle_usb_power(self):
        try:
            receiver = self._usb_receiver_path()
            self._check_stopped()
            subprocess.run(
                ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "start",
                 "ground-station-sdr-usb-cycle.service"],
                check=True, capture_output=True, text=True, timeout=30,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
            raise RtlSdrCaptureError(f"RTL-SDR USB power recovery failed: {detail}") from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RtlSdrCaptureError(f"RTL-SDR USB power recovery failed: {exc}") from exc

        deadline = time.monotonic() + self.USB_READY_TIMEOUT_SECONDS
        while not (receiver / "idProduct").exists():
            self._check_stopped()
            if time.monotonic() >= deadline:
                raise RtlSdrCaptureError("RTL-SDR did not reappear after the USB power cycle")
            time.sleep(0.2)
        self._check_stopped()

    def read_chunks(self, duration_seconds=1.0) -> Iterator[bytes]:
        duration = float(duration_seconds)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("Capture duration must be finite and positive")
        requested_samples = self.sample_rate_hz * duration
        if not 1 <= requested_samples <= self.MAX_COMPLEX_SAMPLES:
            raise ValueError("Capture sample count is outside rtl_sdr limits")

        self.retry_started_at = None
        self.first_iq_at = None
        self.first_iq_latency_ms = None
        capture_end = time.monotonic() + duration
        try:
            yield from self._read_attempt(int(requested_samples), duration)
        except RtlSdrNoSamplesError as exc:
            self._check_stopped()
            logger.warning("%s; cycling USB power once before retrying", exc)
            self._cycle_usb_power()
            remaining = capture_end - time.monotonic()
            sample_count = int(self.sample_rate_hz * remaining)
            if sample_count < 1:
                raise RtlSdrCaptureError("RTL-SDR recovered but the segment window has ended") from exc
            self.retry_started_at = datetime.now(timezone.utc)
            logger.info("RTL-SDR USB power restored; retrying with %.2f seconds remaining", remaining)
            yield from self._read_attempt(sample_count, remaining)

    def _read_attempt(self, sample_count, duration):
        total_bytes = sample_count * 2
        remaining = total_bytes
        chunk_bytes = self.chunk_samples * 2
        started = time.monotonic()
        deadline = started + duration + self.startup_grace_seconds
        first_iq_deadline = started + self.FIRST_IQ_TIMEOUT_SECONDS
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
                pending = bytearray()
                while True:
                    self._check_stopped()
                    now = time.monotonic()
                    awaiting_first_iq = self.usb_power_recovery and remaining == total_bytes
                    if awaiting_first_iq and now >= first_iq_deadline:
                        raise RtlSdrNoSamplesError(
                            f"RTL-SDR produced 0 bytes within {self.FIRST_IQ_TIMEOUT_SECONDS} seconds"
                            f" (elapsed_ms={round((now - started) * 1000)}, "
                            f"center_hz={self.center_frequency_hz}, "
                            f"attempt={'usb_retry' if self.retry_started_at else 'initial'})"
                            f"{self._diagnostic_tail(diagnostics)}"
                        )
                    budget = deadline - now
                    if awaiting_first_iq:
                        budget = min(budget, first_iq_deadline - now)
                    if budget <= 0:
                        raise RtlSdrCaptureError(
                            f"RTL-SDR capture timed out after {total_bytes - remaining}/{total_bytes} bytes"
                            f"{self._diagnostic_tail(diagnostics)}"
                        )
                    if not selector.select(timeout=min(0.2, budget)):
                        continue
                    data = os.read(process.stdout.fileno(), min(chunk_bytes - len(pending), remaining + 1))
                    if not data:
                        break
                    if len(data) > remaining:
                        raise RtlSdrCaptureError("rtl_sdr produced more IQ bytes than requested")
                    if self.first_iq_at is None:
                        self.first_iq_at = datetime.now(timezone.utc)
                        self.first_iq_latency_ms = round(
                            (time.monotonic() - started) * 1000
                        )
                        logger.info(
                            "RTL-SDR first IQ byte after %d ms center_hz=%d "
                            "sample_rate_hz=%d attempt=%s",
                            self.first_iq_latency_ms,
                            self.center_frequency_hz,
                            self.sample_rate_hz,
                            "usb_retry" if self.retry_started_at else "initial",
                        )
                    remaining -= len(data)
                    # A pipe can return small reads. Batch them before yielding
                    # so disk and capacity checks do not run for every pipe read.
                    pending.extend(data)
                    if len(pending) == chunk_bytes:
                        yield bytes(pending).translate(self.UNSIGNED_TO_SIGNED)
                        pending.clear()

                try:
                    returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired as exc:
                    raise RtlSdrCaptureError(
                        f"RTL-SDR capture timed out waiting for exit after {total_bytes - remaining}/{total_bytes} bytes"
                        f"{self._diagnostic_tail(diagnostics)}"
                    ) from exc
                self._check_stopped()
                if returncode:
                    diagnostics.seek(max(0, diagnostics.tell() - 2048))
                    detail = diagnostics.read(2048).decode(errors="replace").strip()
                    if (remaining == total_bytes and self.usb_power_recovery
                            and "usb_open error -3" in detail):
                        raise RtlSdrNoSamplesError(
                            f"RTL-SDR could not open USB device before receiving IQ: {detail}"
                        )
                    raise RtlSdrCaptureError(f"rtl_sdr exited with status {returncode}: {detail}")
                if remaining:
                    raise RtlSdrCaptureError(f"RTL-SDR capture ended {remaining} bytes short")
                if pending:
                    yield bytes(pending).translate(self.UNSIGNED_TO_SIGNED)
            finally:
                process.stdout.close()
                self._terminate(process)
