"""Conservative analysis of received audio."""

import numpy as np
from scipy.signal import stft

VERSION = "0.2.0"


def analyze(samples, rate=8000):
    y = np.asarray(samples, dtype=np.float64)

    def rejected(kind):
        return {
            "classification": kind,
            "publish_candidate": False,
            "verified": False,
            "version": VERSION,
        }

    if (
        y.ndim != 1
        or rate != 8000
        or len(y) < rate * 2
        or not np.isfinite(y).all()
    ):
        return rejected("invalid")

    y = y - np.median(y)

    if np.max(np.abs(y)) < 1e-8:
        return rejected("silence")

    y /= np.max(np.abs(y))

    f, t, z = stft(
        y,
        fs=rate,
        nperseg=512,
        noverlap=256,
    )

    band = (f >= 250) & (f <= 3400)
    power = np.abs(z[band]) ** 2 + 1e-20

    energy = power.sum(axis=0)
    flatness = (
        np.exp(np.log(power).mean(axis=0))
        / power.mean(axis=0)
    )

    concentration = power.max(axis=0) / energy

    floor = max(np.percentile(energy, 20), 1e-20)

    activity_db = float(
        10 * np.log10(np.percentile(energy, 90) / floor)
    )

    active = energy > max(
        floor * 2,
        np.max(energy) * 0.01,
    )

    structured = (
        (flatness < 0.35)
        & active
    )

    structured_seconds = float(
        np.sum(structured) * 256 / rate
    )

    tonal = concentration > 0.45

    dominant = f[band][np.argmax(power, axis=0)]

    active_tones = dominant[active & tonal]

    tone_span = (
        float(
            np.percentile(active_tones, 90)
            - np.percentile(active_tones, 10)
        )
        if len(active_tones) >= 5 else 0.0
    )

    from app.content import voice_candidate

    speech = bool(voice_candidate(y))
    active_power = power[:, active]
    broadband_fraction = 0.0
    if active_power.shape[1]:
        cumulative = np.cumsum(active_power, axis=0)
        cumulative /= cumulative[-1, :]
        low = np.argmax(cumulative >= .05, axis=0)
        high = np.argmax(cumulative >= .95, axis=0)
        widths = f[band][high] - f[band][low]
        broadband_fraction = float(np.mean(widths >= 300))
    speech = speech and broadband_fraction >= .30

    result = {
        "version": VERSION,
        "verified": False,
        "publish_candidate": False,
        "classification": "noise",
        "duration_seconds": round(len(y) / rate, 3),
        "activity_contrast_db": round(activity_db, 2),
        "median_spectral_flatness": round(
            float(np.median(flatness)), 4
        ),
        "structured_seconds": round(
            structured_seconds, 3
        ),
        "tone_span_hz": round(tone_span, 2),
        "voice_candidate": speech, "broadband_fraction": round(broadband_fraction, 4),
    }

    if (
        np.mean(tonal) > 0.85
        and np.std(dominant) < 30
        and activity_db < 3
    ):
        result["classification"] = "continuous_carrier"

    elif structured_seconds >= 1.0:

        if speech and activity_db >= 5:
            result["classification"] = "speech_candidate"
            result["publish_candidate"] = True

        elif tone_span >= 100:
            result["classification"] = "modulated_signal_candidate"
            result["publish_candidate"] = True

        else:
            result["classification"] = "unidentified_signal"

    return result


def analyze_recording(samples, rate=8000):
    """Classify received audio, prioritizing Morse recovery."""
    from scipy.signal import hilbert
    from app.cw_recovery import recover

    y = np.asarray(samples, dtype=np.float32)

    if (
        y.ndim != 1
        or rate != 8000
        or len(y) < rate * 2
        or len(y) > rate * 120
        or not np.isfinite(y).all()
    ):
        return {
            "classification": "invalid",
            "publish_candidate": False,
            "verified": False,
            "version": VERSION,
        }

    y = y - np.mean(y)

    if np.max(np.abs(y)) > 1e-8:
        morse = recover(
            hilbert(y).astype(np.complex64),
            rate,
        )

        if morse is not None:
            return {
                "classification": "morse_candidate",
                "publish_candidate": True,
                "verified": False,
                "version": VERSION,
                "duration_seconds": len(y) / rate,
                "cw_recovery": morse,
            }

    return analyze(y, rate)



def analyze_recordings(samples, rate=8000):
    """Return independent Morse bursts or ordinary audio analysis."""
    from scipy.signal import hilbert
    from app.cw_recovery import recover_all

    y = np.asarray(samples, dtype=np.float32)

    if (
        y.ndim != 1
        or rate != 8000
        or not rate * 2 <= len(y) <= rate * 120
        or not np.isfinite(y).all()
    ):
        return [{
            "classification": "invalid",
            "publish_candidate": False,
            "verified": False,
            "version": VERSION,
        }]

    y = y - np.mean(y)

    if np.max(np.abs(y)) > 1e-8:
        results = recover_all(
            hilbert(y).astype(np.complex64), rate
        )

        if results:
            return [{
                "classification": "morse_candidate",
                "publish_candidate": True,
                "verified": False,
                "version": VERSION,
                "duration_seconds": (
                    result["end_seconds"]
                    - result["start_seconds"]
                ),
                "cw_recovery": result,
            } for result in results]

    return [analyze(y, rate)]
