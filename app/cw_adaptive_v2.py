"""Recording-wide adaptive CW recovery from Doppler-corrected IQ."""

import numpy as np

from scipy.integrate import cumulative_trapezoid
from scipy.signal import resample_poly
from math import gcd

from app import cw_soft_decision as soft
from app.cw_carrier_tracking import (
    observe_residual_carrier,
    estimate_residual_track,
    refine_residual_track,
)

VERSION = "0.1.0"
RATE = 8000
MAX_DURATION = 1200
BANDWIDTHS = (25, 30, 35, 40)


def correct_carrier(iq, rate, times, frequencies):
    """Apply a continuous oscillator across the entire recording."""

    output = np.empty(len(iq), dtype=np.complex64)
    phase = 0.0
    previous_frequency = None
    block_size = rate * 10

    for start in range(0, len(iq), block_size):
        block = iq[start:start + block_size]

        seconds = (
            start + np.arange(len(block), dtype=np.float64)
        ) / rate

        frequency = np.interp(
            seconds, times, frequencies
        )

        if previous_frequency is not None:
            phase += (
                np.pi
                * (previous_frequency + frequency[0])
                / rate
            )

        phases = phase + 2 * np.pi * cumulative_trapezoid(
            frequency,
            dx=1 / rate,
            initial=0,
        )

        output[start:start + len(block)] = (
            block * np.exp(-1j * phases)
        )

        phase = float(phases[-1] % (2 * np.pi))
        previous_frequency = float(frequency[-1])

    return output


def decode_variant(iq, duration):
    features = {
        bandwidth: soft.raw_features(iq, bandwidth)
        for bandwidth in BANDWIDTHS
    }

    return {
        "V5": soft.recover_normalized(
            features, "adaptive_db", duration
        ),
        "V6": soft.recover_v6(
            features, duration
        ),
    }


def candidates_agree(variant):
    """Require matching text, Morse symbols and character timing."""

    v5 = variant.get("V5")
    v6 = variant.get("V6")

    if not v5 or not v6:
        return False

    text = v5["text"]

    if (
        text != v6["text"]
        or "?" in text
        or len(text.replace(" ", "")) < 5
        or len(set(text.replace(" ", ""))) < 3
    ):
        return False

    a = v5["characters"]
    b = v6["characters"]

    if not a or len(a) != len(b):
        return False

    for first, second in zip(a, b):
        if (
            first["character"] != second["character"]
            or first["morse"] != second["morse"]
            or first.get("boundary")
            or second.get("boundary")
        ):
            return False

        start = max(first["start"], second["start"])
        end = min(first["end"], second["end"])

        union = (
            max(first["end"], second["end"])
            - min(first["start"], second["start"])
        )

        if union <= 0 or max(0, end - start) / union < 0.60:
            return False

    return True


def recover_adaptive(iq, rate):
    """Recover candidates without asserting verified telemetry."""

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
        times, offsets, duration
    )

    if track is None:
        return None

    grid = np.array([0.0, duration])

    frequencies = (
        track["offset_hz"]
        + track["drift_hz_s"] * grid
    )

    variants = {}

    def run_variant(name, t, f):
        corrected = correct_carrier(
            iq, RATE, t, f
        )

        decoded = decode_variant(
            corrected, duration
        )

        variants[name] = {
            **decoded,
            "agreement": candidates_agree(decoded),
            "tracking_times": t.tolist(),
            "tracking_frequencies": f.tolist(),
        }

    run_variant("linear", grid, frequencies)

    if not variants["linear"]["agreement"]:
        refined = refine_residual_track(
            times, offsets, duration, track
        )

        if (
            refined["local_observations"] >= 2
            and np.max(np.abs(refined["corrections"])) >= 1
        ):
            run_variant(
                "refined",
                refined["times"],
                refined["frequencies"],
            )

    selected = None

    for name, variant in variants.items():
        if variant["agreement"]:
            selected = {
                "method": name,
                "candidate": variant["V6"],
            }
            break

    return {
        "decoder_version": VERSION,
        "recovery_method": "adaptive_soft_decision",
        "recording_duration_seconds": duration,
        "carrier_track": track,
        "variants": variants,
        "selected": selected,
        "decoder_agreement": selected is not None,
        "verified": False,
        "partial": True,
    }



def selected_recovery(adaptive_result):
    """Convert an agreed V5/V6 candidate into a CW audio recovery."""

    if not adaptive_result:
        return None

    selected = adaptive_result.get("selected")

    if not selected or not adaptive_result.get("decoder_agreement"):
        return None

    variant = adaptive_result["variants"][selected["method"]]

    if not candidates_agree(variant):
        return None

    candidate = variant["V6"]
    characters = []

    for item in candidate["characters"]:
        characters.append({
            "character": item["character"],
            "morse": item["morse"],
            "start_seconds": float(item["start"]),
            "end_seconds": float(item["end"]),
        })

    if not characters:
        return None

    start = characters[0]["start_seconds"]
    end = characters[-1]["end_seconds"]
    duration = adaptive_result["recording_duration_seconds"]

    if not 0 <= start < end <= duration:
        return None

    bandwidth = float(candidate["bandwidth"])

    if bandwidth not in BANDWIDTHS:
        return None

    return {
        "text": candidate["text"],
        "morse": " ".join(
            item["morse"] for item in characters
        ),
        "characters": characters,
        "start_seconds": start,
        "end_seconds": end,
        "bandwidth_hz": bandwidth,
        "wpm": candidate["wpm"],
        "score": candidate["score"],
        "tracking_times": variant["tracking_times"],
        "tracking_frequencies": variant["tracking_frequencies"],
        "recovery_method": "adaptive_soft_decision",
        "tracking_method": selected["method"],
        "decoder_version": VERSION,
        "decoder_agreement": True,
        "agreement_sufficient": False,
        "verified": False,
        "partial": True,
    }
