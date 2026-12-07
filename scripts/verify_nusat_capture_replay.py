"""Replay a real NuSat 1 packet recording through a controlled wideband IQ input."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import wave

import numpy as np

from app import database
from app.capture_pipeline import CapturePipeline
from app.decoder_pipeline import DecoderPipeline
from app.decoder_registry import DecoderRegistry
from app.gr_satellites_decoder import register_gr_satellites_decoder
from app.iq_storage import IQStorage
from app.kiss_parser import KISSParser


EXPECTED_WAV_SHA256 = "33d67d7805f2a327bdb10b5a2dd874e03c9d48fcdb4fe6c6b89ea4aca04684f2"
SAMPLE_RATE = 192_000
CARRIER_HZ = 436_445_000
RECEIVER_CENTER_HZ = CARRIER_HZ - 40_000
NORAD_ID = 41557


def read_fixture(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != EXPECTED_WAV_SHA256:
        raise ValueError("NuSat 1 WAV checksum mismatch")
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (2, 2, SAMPLE_RATE):
            raise ValueError("Expected 192 kHz stereo 16-bit IQ WAV")
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape(-1, 2)
    return samples[:, 0] + 1j * samples[:, 1]


def make_wideband(samples):
    # Interpolate by 2 with Fourier-domain zero padding and then add a
    # known carrier offset plus a linear observed-minus-nominal Doppler shift.
    spectrum = np.fft.fft(samples)
    split = (len(spectrum) + 1) // 2
    upsampled = 2 * np.fft.ifft(np.concatenate((
        spectrum[:split], np.zeros(len(spectrum)), spectrum[split:],
    )))
    wide_rate = SAMPLE_RATE * 2
    seconds = np.arange(len(upsampled)) / wide_rate
    duration = len(upsampled) / wide_rate
    phase_cycles = (CARRIER_HZ - RECEIVER_CENTER_HZ + 1_000) * seconds
    phase_cycles -= (1_000 / duration) * seconds**2
    shifted = upsampled * np.exp(2j * np.pi * (phase_cycles % 1))
    shifted *= 110 / np.max(np.abs(shifted))
    packed = np.rint(np.column_stack((shifted.real, shifted.imag))).astype(np.int8)
    return packed.tobytes(), [[0.0, 1_000.0], [duration, -1_000.0]]


class ReplaySource:
    def __init__(self, iq_data):
        self.iq_data = iq_data

    def get_metadata(self):
        return {
            "norad_id": NORAD_ID, "satellite_name": "NuSat 1",
            "center_frequency_hz": RECEIVER_CENTER_HZ,
            "sample_rate_hz": SAMPLE_RATE * 2,
            "sample_format": "ci8_interleaved", "device_name": "NuSat WAV replay",
            "source_type": "test_replay",
        }

    def read_chunks(self, duration_seconds):
        for offset in range(0, len(self.iq_data), 65_536):
            yield self.iq_data[offset:offset + 65_536]


def replay_capture(root, wav_path, executable):
    wide_data, track = make_wideband(read_fixture(wav_path))
    duration, end_shift = track[-1]
    origin = None

    def fixture_doppler(norad_id, frequency_hz, at_time):
        nonlocal origin
        if norad_id != NORAD_ID or frequency_hz != CARRIER_HZ:
            raise ValueError("Unexpected replay transmitter")
        if origin is None:
            origin = at_time
        elapsed = (at_time - origin).total_seconds()
        start_shift = track[0][1]
        return {"doppler_shift_hz": start_shift + (end_shift - start_shift) * elapsed / duration}

    database.configure_database(root / "replay.db")
    database.initialize_database()
    storage = IQStorage(base_dir=root / "iq", min_free_bytes=0)
    registry = DecoderRegistry()
    decoder_name = register_gr_satellites_decoder(
        registry, executable=executable, timeout_seconds=120, doppler_at=fixture_doppler,
    )
    if not registry.get(decoder_name).available:
        raise RuntimeError("The gr-satellites executable and system profiles are required")
    pipeline = CapturePipeline(
        iq_storage=storage,
        source_factory=ReplaySource,
        decoder_pipeline=DecoderPipeline(registry=registry, iq_storage=storage),
    )

    session_key = "nusat-wideband-replay"
    start = datetime.now(timezone.utc)
    database.create_capture_session({
        "start_at": start.isoformat(),
        "end_at": (start + timedelta(seconds=duration)).isoformat(),
        "center_frequency_hz": RECEIVER_CENTER_HZ,
        "low_hz": RECEIVER_CENTER_HZ - SAMPLE_RATE,
        "high_hz": RECEIVER_CENTER_HZ + SAMPLE_RATE,
        "bandwidth_hz": SAMPLE_RATE * 2,
    }, session_key)
    result = pipeline.capture_segment(
        session_key,
        duration_seconds=duration,
        source_options={"iq_data": wide_data},
        session_metadata={"transmitters": [{
            "norad_id": NORAD_ID, "satellite_name": "NuSat 1",
            "low_hz": CARRIER_HZ, "high_hz": CARRIER_HZ,
            "frequency_type": "exact", "modulation": "FSK",
            "framing": "NuSat", "baudrate": 40_000,
        }]},
    )
    decoding = result["decoding"]
    if len(decoding) != 1 or decoding[0]["status"] != "decoded":
        raise RuntimeError(f"Capture decoder did not complete successfully: {decoding}")
    with database.get_connection() as connection:
        jobs = connection.execute(
            "SELECT status FROM decode_jobs WHERE capture_segment_id = ?",
            (result["segment"]["id"],),
        ).fetchall()
    if [job["status"] for job in jobs] != ["decoded"]:
        raise RuntimeError("Expected one completed decode job")
    return {
        bytes.fromhex(message["payload_hex"])
        for message in database.get_messages(norad_id=NORAD_ID)
        if message["decode_status"] == "decoded" and message["payload_hex"]
    }


def reference_payloads(executable, wav_path, kiss_path):
    process = subprocess.run(
        [
            executable, "NuSat 1", "--wavfile", str(wav_path), "--iq",
            "--samp_rate", str(SAMPLE_RATE), "--kiss_out", str(kiss_path),
        ],
        env={**os.environ, "GR_SATELLITES_SUBMIT_TLM": "0"},
        capture_output=True, text=True, timeout=120,
    )
    if process.returncode or not kiss_path.is_file():
        raise RuntimeError(f"Reference decoder failed: {process.stderr[-2000:]}")
    return {
        frame.payload
        for frame in KISSParser.parse_file(kiss_path)
        if frame.command == 0 and frame.payload
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav_path", type=Path)
    args = parser.parse_args()
    executable = shutil.which("gr_satellites")
    if executable is None:
        parser.error("gr_satellites was not found on PATH")

    with tempfile.TemporaryDirectory(prefix="nusat-wideband-") as directory:
        root = Path(directory)
        reference = reference_payloads(executable, args.wav_path, root / "reference.kiss")
        replayed = replay_capture(root, args.wav_path, executable)
        print(f"Reference unique frames: {len(reference)}")
        print(f"SQLite unique frames: {len(replayed)}")
        print(f"Byte-for-byte matches: {len(reference & replayed)}")
        if len(reference) != 11 or replayed != reference:
            raise SystemExit("Expected the same 11 byte-for-byte frames in SQLite")
        print("OK")


if __name__ == "__main__":
    main()
