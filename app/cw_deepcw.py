"""DeepCW narrow recovery from recording-wide Doppler-corrected IQ."""

from pathlib import Path
from math import gcd

import numpy as np
from scipy.signal import butter, sosfiltfilt, resample_poly

from app.cw_adaptive_v2 import correct_carrier
from app.cw_carrier_tracking import (
    observe_residual_carrier,
    estimate_residual_track,
)

VERSION = "0.1.0"
UPSTREAM_COMMIT = "a0ec8524a6594ce563fe20bfad0f62eaf938e523"

RATE = 8000
MAX_DURATION = 1200
AUDIO_FREQUENCY = 800
BANDWIDTH = 100

MODEL_DIR = Path(__file__).resolve().parent / "vendor/deepcw"


def prepare_audio(corrected):
    """Use the same audio preparation as the successful Pi benchmark."""

    sos = butter(
        4,
        BANDWIDTH / 2,
        fs=RATE,
        output="sos",
    )

    filtered = sosfiltfilt(sos, corrected)

    seconds = np.arange(len(filtered)) / RATE

    audio = np.real(
        filtered * np.exp(
            2j * np.pi * AUDIO_FREQUENCY * seconds
        )
    )

    scale = max(
        float(np.percentile(np.abs(audio), 99.9)),
        1e-20,
    )

    return np.clip(
        audio / scale * 28000,
        -32767,
        32767,
    ).astype("<i2")


def decode_audio(audio):
    """Reuse the upstream offline decoder without changing its algorithm."""

    from app.vendor.deepcw.engine import (
        Decoder,
        load_metadata,
        resample_linear,
    )

    metadata = load_metadata(
        MODEL_DIR / "model_narrow.onnx.json"
    )

    samples = resample_linear(
        audio.astype(np.float32) / 32768.0,
        RATE,
        int(metadata["sample_rate"]),
    )

    decoder = Decoder(
        MODEL_DIR / "model_narrow.onnx",
        metadata,
    )

    decoder.finalize(samples)

    return decoder.transcript.strip()


def recover_deepcw(iq, rate):
    """Return an unverified recording-wide candidate and received audio."""

    iq = np.asarray(iq, dtype=np.complex64)

    if (
        iq.ndim != 1
        or not 4000 <= rate <= 48000
        or not rate * 2 <= len(iq) <= rate * MAX_DURATION
        or not np.isfinite(iq).all()
    ):
        return None

    if rate != RATE:
        divisor = gcd(rate, RATE)

        iq = resample_poly(
            iq,
            RATE // divisor,
            rate // divisor,
        ).astype(np.complex64)

    duration = len(iq) / RATE

    times, offsets = observe_residual_carrier(iq, RATE)

    track = estimate_residual_track(
        times,
        offsets,
        duration,
    )

    if track is None:
        return None

    grid = np.array([0.0, duration])

    frequencies = (
        track["offset_hz"]
        + track["drift_hz_s"] * grid
    )

    corrected = correct_carrier(
        iq, RATE, grid, frequencies
    )

    audio = prepare_audio(corrected)

    text = decode_audio(audio)

    if not text:
        return None

    recovery = {
        "text": text,
        "decoder_version": VERSION,
        "model": "DeepCW-narrow",
        "model_revision": UPSTREAM_COMMIT,
        "recovery_method": "deepcw_narrow",
        "tracking_method": "linear",
        "carrier_track": track,
        "bandwidth_hz": BANDWIDTH,
        "audio_frequency_hz": AUDIO_FREQUENCY,
        "recording_duration_seconds": duration,
        "characters": [],
        "agreement_sufficient": False,
        "decoder_agreement": False,
        "verified": False,
        "partial": True,
    }

    return recovery, audio
