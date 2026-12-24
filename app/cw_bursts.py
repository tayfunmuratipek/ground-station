"""Detect independent CW activity intervals."""

import numpy as np
from scipy.signal import stft


def detect_audio_bursts(
    audio,
    rate=8000,
    minimum_gap=3.0,
    minimum_duration=0.5,
):
    y = np.asarray(audio, dtype=np.float64)

    if (
        y.ndim != 1
        or rate < 4000
        or len(y) < rate * 2
        or not np.isfinite(y).all()
    ):
        return []

    f, times, z = stft(
        y,
        fs=rate,
        nperseg=1024,
        noverlap=896,
        nfft=4096,
    )

    power = np.abs(z) ** 2

    carrier = np.max(
        power[(f >= 680) & (f <= 720)],
        axis=0,
    )

    noise = np.median(
        power[
            ((f >= 600) & (f <= 650))
            | ((f >= 750) & (f <= 800))
        ],
        axis=0,
    )

    contrast = 10 * np.log10(
        (carrier + 1e-20) / (noise + 1e-20)
    )

    reference = np.percentile(carrier, 99)

    if reference <= 0:
        return []

    active = (
        (contrast >= 12)
        & (carrier >= reference * 0.06)
    )

    edges = np.diff(
        np.r_[False, active, False].astype(np.int8)
    )

    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1)

    hop = 128 / rate
    duration = len(y) / rate
    intervals = []

    for a, b in zip(starts, ends):
        if (b - a) * hop < 0.048:
            continue

        start = max(0, times[a] - hop / 2)
        end = min(duration, times[b - 1] + hop / 2)

        if (
            intervals
            and start - intervals[-1][1] < minimum_gap
        ):
            intervals[-1][1] = end
        else:
            intervals.append([start, end])

    return [
        (float(a), float(b))
        for a, b in intervals
        if b - a >= minimum_duration
    ]



def burst_timestamp(start, offset_seconds):
    from datetime import datetime, timedelta

    base = (
        start if isinstance(start, datetime)
        else datetime.fromisoformat(str(start).replace("Z", "+00:00"))
    )

    return (
        base + timedelta(seconds=float(offset_seconds))
    ).isoformat()
