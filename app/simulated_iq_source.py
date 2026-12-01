import math
from typing import Iterator


class SimulatedIQSource:
    """
    Generate deterministic synthetic IQ samples for pipeline testing.

    Output format:
        ci8_interleaved

    Each complex sample contains two signed 8-bit values:
        I, Q, I, Q, ...
    """

    def __init__(
        self,
        sample_rate_hz=48_000,
        tone_frequency_hz=6_000,
        amplitude=100,
        chunk_samples=4096,
        norad_id=999999,
        satellite_name="SIMULATED-SATELLITE",
        center_frequency_hz=145_000_000,
        device_name="Simulated IQ Source",
        phase_offset=0.0,
    ):
        self.sample_rate_hz = int(sample_rate_hz)
        self.tone_frequency_hz = float(tone_frequency_hz)
        self.amplitude = int(amplitude)
        self.chunk_samples = int(chunk_samples)
        self.norad_id = int(norad_id)
        self.satellite_name = str(satellite_name)
        self.center_frequency_hz = float(center_frequency_hz)
        self.device_name = str(device_name)
        self.phase_offset = float(phase_offset)

        if self.sample_rate_hz <= 0:
            raise ValueError("sample_rate_hz must be positive")

        if not 0 < abs(self.tone_frequency_hz) < (
            self.sample_rate_hz / 2
        ):
            raise ValueError(
                "tone_frequency_hz must be inside the Nyquist range"
            )

        if not 0 < self.amplitude <= 127:
            raise ValueError("amplitude must be between 1 and 127")

        if self.chunk_samples <= 0:
            raise ValueError("chunk_samples must be positive")

        if self.norad_id <= 0:
            raise ValueError("norad_id must be positive")

        if self.center_frequency_hz <= 0:
            raise ValueError("center_frequency_hz must be positive")

    def get_metadata(self):
        return {
            "norad_id": self.norad_id,
            "satellite_name": self.satellite_name,
            "center_frequency_hz": self.center_frequency_hz,
            "sample_rate_hz": self.sample_rate_hz,
            "sample_format": "ci8_interleaved",
            "device_name": self.device_name,
            "source_type": "simulated",
            "tone_frequency_hz": self.tone_frequency_hz,
            "amplitude": self.amplitude,
        }

    def read_chunks(
        self,
        duration_seconds=1.0,
    ) -> Iterator[bytes]:
        """
        Yield interleaved signed 8-bit I/Q samples.

        The generated signal is deterministic. Repeated calls with
        identical parameters produce identical byte sequences.
        """
        duration_seconds = float(duration_seconds)

        if not math.isfinite(duration_seconds):
            raise ValueError("duration_seconds must be finite")

        if duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")

        total_samples = int(
            self.sample_rate_hz * duration_seconds
        )

        if total_samples <= 0:
            raise ValueError("duration_seconds produces no samples")

        phase_step = (
            2.0
            * math.pi
            * self.tone_frequency_hz
            / self.sample_rate_hz
        )

        generated = 0

        while generated < total_samples:
            count = min(
                self.chunk_samples,
                total_samples - generated,
            )

            output = bytearray(count * 2)

            for index in range(count):
                sample_index = generated + index
                phase = (
                    self.phase_offset
                    + phase_step * sample_index
                )

                i_value = round(
                    self.amplitude * math.cos(phase)
                )
                q_value = round(
                    self.amplitude * math.sin(phase)
                )

                output[index * 2] = i_value & 0xFF
                output[index * 2 + 1] = q_value & 0xFF

            yield bytes(output)
            generated += count
